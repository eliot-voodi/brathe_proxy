package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"crypto/sha1"
	"crypto/tls"
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"strings"
	"time"
)

const wsGUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

type wsConn struct {
	c        net.Conn
	bufr     *bufio.Reader
	leftover []byte
	closed   bool
}

func (w *wsConn) Read(p []byte) (int, error) {
	if len(w.leftover) > 0 {
		n := copy(p, w.leftover)
		w.leftover = w.leftover[n:]
		return n, nil
	}
	for {
		opcode, payload, err := w.readFrame()
		if err != nil {
			return 0, err
		}
		switch opcode {
		case 0x8:
			return 0, io.EOF
		case 0x9:
			_ = w.writeFrame(0xA, payload)
			continue
		case 0xA:
			continue
		default:
			n := copy(p, payload)
			if n < len(payload) {
				w.leftover = append([]byte(nil), payload[n:]...)
			}
			return n, nil
		}
	}
}

func (w *wsConn) Write(p []byte) (int, error) {
	if err := w.writeFrame(0x2, p); err != nil {
		return 0, err
	}
	return len(p), nil
}

func (w *wsConn) Close() error {
	if w.closed {
		return nil
	}
	w.closed = true
	_ = w.writeFrame(0x8, nil)
	return w.c.Close()
}

func (w *wsConn) LocalAddr() net.Addr                { return w.c.LocalAddr() }
func (w *wsConn) RemoteAddr() net.Addr               { return w.c.RemoteAddr() }
func (w *wsConn) SetDeadline(t time.Time) error      { return w.c.SetDeadline(t) }
func (w *wsConn) SetReadDeadline(t time.Time) error  { return w.c.SetReadDeadline(t) }
func (w *wsConn) SetWriteDeadline(t time.Time) error { return w.c.SetWriteDeadline(t) }

func (w *wsConn) writeFrame(opcode byte, payload []byte) error {
	n := len(payload)
	hdr := make([]byte, 0, 14)
	hdr = append(hdr, 0x80|opcode)
	var maskKey [4]byte
	_, _ = rand.Read(maskKey[:])
	switch {
	case n < 126:
		hdr = append(hdr, 0x80|byte(n))
	case n < 65536:
		hdr = append(hdr, 0x80|126, byte(n>>8), byte(n))
	default:
		var ext [8]byte
		binary.BigEndian.PutUint64(ext[:], uint64(n))
		hdr = append(hdr, 0x80|127)
		hdr = append(hdr, ext[:]...)
	}
	hdr = append(hdr, maskKey[:]...)
	if n > 0 {
		maskXORInPlace(payload, maskKey)
	}
	if _, err := w.c.Write(hdr); err != nil {
		return err
	}
	if n == 0 {
		return nil
	}
	_, err := w.c.Write(payload)
	return err
}

func (w *wsConn) readFrame() (byte, []byte, error) {
	h := make([]byte, 2)
	if _, err := io.ReadFull(w.bufr, h); err != nil {
		return 0, nil, err
	}
	opcode := h[0] & 0x0f
	masked := h[1]&0x80 != 0
	n := int(h[1] & 0x7f)
	switch n {
	case 126:
		ext := make([]byte, 2)
		if _, err := io.ReadFull(w.bufr, ext); err != nil {
			return 0, nil, err
		}
		n = int(binary.BigEndian.Uint16(ext))
	case 127:
		ext := make([]byte, 8)
		if _, err := io.ReadFull(w.bufr, ext); err != nil {
			return 0, nil, err
		}
		n64 := binary.BigEndian.Uint64(ext)
		if n64 > 4<<20 {
			return 0, nil, fmt.Errorf("ws frame too large")
		}
		n = int(n64)
	}
	var maskKey [4]byte
	if masked {
		if _, err := io.ReadFull(w.bufr, maskKey[:]); err != nil {
			return 0, nil, err
		}
	}
	payload := make([]byte, n)
	if n > 0 {
		if _, err := io.ReadFull(w.bufr, payload); err != nil {
			return 0, nil, err
		}
	}
	if masked {
		payload = maskXOR(payload, maskKey)
	}
	return opcode, payload, nil
}

func maskXOR(data []byte, key [4]byte) []byte {
	out := append([]byte(nil), data...)
	maskXORInPlace(out, key)
	return out
}

func maskXORInPlace(data []byte, key [4]byte) {
	for i := range data {
		data[i] ^= key[i&3]
	}
}

var tlsSessions = tls.NewLRUClientSessionCache(128)

func dialTelegramWS(ctx context.Context) (net.Conn, error) {
	if ep, ok := endpointCache.get(); ok {
		c, err := dialOneWS(ctx, ep)
		if err == nil {
			return c, nil
		}
		endpointCache.drop(ep)
	}
	// Последовательный перебор: параллельный штурм одного IP ловит DPI.
	var firstErr error
	for _, ep := range wsCandidates {
		c, used, err := raceDialIPs(ctx, ep, webDialIPs)
		if err == nil {
			endpointCache.put(used)
			log.Printf("ws ok %s %s", used.SNI, used.DialIP)
			return c, nil
		}
		if firstErr == nil {
			firstErr = err
		}
	}
	if firstErr == nil {
		firstErr = fmt.Errorf("no telegram websocket endpoint")
	}
	return nil, firstErr
}

func raceDialIPs(ctx context.Context, ep wsEndpoint, ips []string) (net.Conn, wsEndpoint, error) {
	if len(ips) == 0 {
		c, err := dialOneWS(ctx, ep)
		return c, ep, err
	}
	first := ips[0]
	rest := ips[1:]
	if len(rest) > 2 {
		rest = rest[:2]
	}
	tryFirst, cancelFirst := context.WithTimeout(ctx, 4*time.Second)
	e0 := ep
	e0.DialIP = first
	c0, err0 := dialOneWS(tryFirst, e0)
	cancelFirst()
	if err0 == nil {
		return c0, e0, nil
	}
	ips = rest
	if len(ips) == 0 {
		return nil, ep, err0
	}
	tryCtx, cancel := context.WithTimeout(ctx, 4*time.Second)
	defer cancel()
	type res struct {
		c   net.Conn
		ep  wsEndpoint
		err error
	}
	ch := make(chan res, len(ips))
	for _, ip := range ips {
		e := ep
		e.DialIP = ip
		go func(e wsEndpoint) {
			c, err := dialOneWS(tryCtx, e)
			ch <- res{c: c, ep: e, err: err}
		}(e)
	}
	var firstErr error
	left := len(ips)
	for left > 0 {
		select {
		case r := <-ch:
			left--
			if r.err == nil {
				go func(n int) {
					for n > 0 {
						x := <-ch
						n--
						if x.err == nil && x.c != nil {
							_ = x.c.Close()
						}
					}
				}(left)
				return r.c, r.ep, nil
			}
			if firstErr == nil {
				firstErr = r.err
			}
		case <-tryCtx.Done():
			if firstErr == nil {
				firstErr = tryCtx.Err()
			}
			return nil, ep, firstErr
		}
	}
	if firstErr == nil {
		firstErr = fmt.Errorf("no telegram websocket ip")
	}
	return nil, ep, firstErr
}

func dialOneWS(ctx context.Context, ep wsEndpoint) (net.Conn, error) {
	dialer := &net.Dialer{Timeout: 3 * time.Second, KeepAlive: 30 * time.Second}
	var raw net.Conn
	var err error
	target := net.JoinHostPort(ep.SNI, "443")
	if ep.DialIP != "" {
		target = net.JoinHostPort(ep.DialIP, "443")
	}
	host, _, _ := net.SplitHostPort(target)
	if ip := net.ParseIP(host); ip != nil && (ip.IsLoopback() || ip.IsPrivate() || ip.IsUnspecified() || !isTelegramHost(ip.String())) {
		return nil, fmt.Errorf("refuse non-telegram dial %s", target)
	}
	raw, err = dialer.DialContext(ctx, "tcp4", target)
	if err != nil {
		return nil, err
	}
	if rip, ok := raw.RemoteAddr().(*net.TCPAddr); ok && !isTelegramHost(rip.IP.String()) {
		_ = raw.Close()
		return nil, fmt.Errorf("refuse non-telegram peer %s", rip.IP)
	}
	if tcp, ok := raw.(*net.TCPConn); ok {
		_ = tcp.SetNoDelay(true)
		_ = tcp.SetKeepAlive(true)
		_ = tcp.SetKeepAlivePeriod(30 * time.Second)
	}
	cfg := &tls.Config{
		ServerName:         ep.SNI,
		MinVersion:         tls.VersionTLS12,
		InsecureSkipVerify: false,
		NextProtos:         []string{"http/1.1"},
		ClientSessionCache: tlsSessions,
	}
	tc := tls.Client(raw, cfg)
	if err := tc.HandshakeContext(ctx); err != nil {
		_ = raw.Close()
		return nil, err
	}
	key := make([]byte, 16)
	_, _ = rand.Read(key)
	secKey := base64.StdEncoding.EncodeToString(key)
	req := "GET " + ep.Path + " HTTP/1.1\r\n" +
		"Host: " + ep.Host + "\r\n" +
		"Upgrade: websocket\r\n" +
		"Connection: Upgrade\r\n" +
		"Sec-WebSocket-Key: " + secKey + "\r\n" +
		"Sec-WebSocket-Version: 13\r\n" +
		"Sec-WebSocket-Protocol: binary\r\n" +
		"Origin: https://web.telegram.org\r\n" +
		"\r\n"
	if _, err := tc.Write([]byte(req)); err != nil {
		_ = tc.Close()
		return nil, err
	}
	br := bufio.NewReader(tc)
	resp, err := http.ReadResponse(br, &http.Request{Method: http.MethodGet})
	if err != nil {
		_ = tc.Close()
		return nil, err
	}
	_ = resp.Body.Close()
	if resp.StatusCode != 101 {
		_ = tc.Close()
		return nil, fmt.Errorf("ws %s: HTTP %d", ep.Host, resp.StatusCode)
	}
	accept := resp.Header.Get("Sec-WebSocket-Accept")
	sum := sha1.Sum([]byte(secKey + wsGUID))
	want := base64.StdEncoding.EncodeToString(sum[:])
	if accept != "" && accept != want {
		_ = tc.Close()
		return nil, fmt.Errorf("ws accept mismatch")
	}
	_ = strings.TrimSpace(resp.Header.Get("Sec-WebSocket-Protocol"))
	return &wsConn{c: tc, bufr: br}, nil
}
