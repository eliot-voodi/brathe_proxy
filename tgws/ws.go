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
	masked := maskXOR(payload, maskKey)
	if _, err := w.c.Write(hdr); err != nil {
		return err
	}
	if n == 0 {
		return nil
	}
	_, err := w.c.Write(masked)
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
	out := make([]byte, len(data))
	for i := range data {
		out[i] = data[i] ^ key[i&3]
	}
	return out
}

func dialTelegramWS(ctx context.Context) (net.Conn, error) {
	if ep, ok := endpointCache.get(); ok {
		c, err := dialOneWS(ctx, ep)
		if err == nil {
			return c, nil
		}
		endpointCache.drop(ep)
	}
	type result struct {
		c   net.Conn
		ep  wsEndpoint
		err error
	}
	ctx, cancel := context.WithTimeout(ctx, 6*time.Second)
	defer cancel()
	ch := make(chan result, len(wsCandidates))
	for _, ep := range wsCandidates {
		ep := ep
		go func() {
			c, err := dialOneWS(ctx, ep)
			ch <- result{c: c, ep: ep, err: err}
		}()
	}
	var firstErr error
	pending := len(wsCandidates)
	for pending > 0 {
		select {
		case <-ctx.Done():
			if firstErr != nil {
				return nil, firstErr
			}
			return nil, ctx.Err()
		case r := <-ch:
			pending--
			if r.err != nil {
				if firstErr == nil {
					firstErr = r.err
				}
				continue
			}
			endpointCache.put(r.ep)
			go func(left int) {
				for i := 0; i < left; i++ {
					rr := <-ch
					if rr.err == nil && rr.c != nil {
						_ = rr.c.Close()
					}
				}
			}(pending)
			return r.c, nil
		}
	}
	if firstErr == nil {
		firstErr = fmt.Errorf("no telegram websocket endpoint")
	}
	return nil, firstErr
}

func dialOneWS(ctx context.Context, ep wsEndpoint) (net.Conn, error) {
	dialer := &net.Dialer{Timeout: 3 * time.Second, KeepAlive: 30 * time.Second}
	var raw net.Conn
	var err error
	if ep.DialIP != "" {
		raw, err = dialer.DialContext(ctx, "tcp4", net.JoinHostPort(ep.DialIP, "443"))
	} else {
		raw, err = dialer.DialContext(ctx, "tcp4", net.JoinHostPort(ep.SNI, "443"))
	}
	if err != nil {
		return nil, err
	}
	cfg := &tls.Config{
		ServerName:         ep.SNI,
		MinVersion:         tls.VersionTLS12,
		InsecureSkipVerify: false,
		NextProtos:         []string{"http/1.1"},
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
