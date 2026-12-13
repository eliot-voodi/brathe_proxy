// SOCKS5 → Telegram WebSocket egress.
//
// На хостах, где DC Telegram (149.154/91.108 :443) режутся, клиентский
// MTProto всё равно можно вывести через wss://*.web.telegram.org/apiws —
// тот же канал, которым пользуется Telegram Web. Это не VLESS и не чужой
// бинарник: только stdlib, один процесс, без криптографии MTProto
// (её делает telemt). Один WS = одно SOCKS-соединение.
package main

import (
	"context"
	"errors"
	"io"
	"log"
	"net"
	"os"
	"strconv"
	"sync/atomic"
	"time"
)

func getenv(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

func getenvInt(key string, def int) int {
	v := os.Getenv(key)
	if v == "" {
		return def
	}
	n, err := strconv.Atoi(v)
	if err != nil || n <= 0 {
		return def
	}
	return n
}

func main() {
	listen := getenv("TGWS_LISTEN", "0.0.0.0:1080")
	maxConns := getenvInt("TGWS_MAX_CONNS", 4096)
	log.SetFlags(log.LstdFlags | log.Lmicroseconds)
	poolSize := getenvInt("TGWS_POOL", 24)
	ready = newWSPool(poolSize)
	log.Printf("tgws listen %s max_conns=%d pool=%d", listen, maxConns, poolSize)

	ln, err := net.Listen("tcp4", listen)
	if err != nil {
		log.Fatal(err)
	}
	sem := make(chan struct{}, maxConns)
	var live atomic.Int64
	go func() {
		t := time.NewTicker(30 * time.Second)
		defer t.Stop()
		for range t.C {
			log.Printf("tgws live_conns=%d pooled=%d cache=%s", live.Load(), len(ready.ch), endpointCache.snapshot())
		}
	}()
	for {
		c, err := ln.Accept()
		if err != nil {
			log.Printf("accept: %v", err)
			continue
		}
		select {
		case sem <- struct{}{}:
		default:
			_ = c.Close()
			continue
		}
		live.Add(1)
		go func(conn net.Conn) {
			defer func() {
				live.Add(-1)
				<-sem
			}()
			if err := serveSOCKS(conn); err != nil && !errors.Is(err, io.EOF) {
				log.Printf("session: %v", err)
			}
		}(c)
	}
}

func serveSOCKS(c net.Conn) error {
	defer c.Close()
	if tcp, ok := c.(*net.TCPConn); ok {
		_ = tcp.SetNoDelay(true)
		_ = tcp.SetKeepAlive(true)
		_ = tcp.SetKeepAlivePeriod(30 * time.Second)
	}
	_ = c.SetDeadline(time.Now().Add(20 * time.Second))
	host, port, err := socks5Handshake(c)
	if err != nil {
		return err
	}
	_ = c.SetDeadline(time.Time{})
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	up, err := dialUpstream(ctx, host, port)
	cancel()
	if err != nil {
		_ = socks5Fail(c, 0x05) // connection refused
		return err
	}
	defer up.Close()
	if err := socks5OK(c); err != nil {
		return err
	}
	return splice(c, up)
}

func dialUpstream(ctx context.Context, host string, port int) (net.Conn, error) {
	if isTelegramHost(host) {
		return ready.get(ctx)
	}
	d := net.Dialer{Timeout: 8 * time.Second, KeepAlive: 30 * time.Second}
	var nd net.Conn
	var err error
	if ip := net.ParseIP(host); ip != nil {
		nd, err = d.DialContext(ctx, "tcp4", net.JoinHostPort(host, strconv.Itoa(port)))
	} else {
		nd, err = d.DialContext(ctx, "tcp4", net.JoinHostPort(host, strconv.Itoa(port)))
	}
	if err != nil {
		return nil, err
	}
	return nd, nil
}

func splice(a, b net.Conn) error {
	errc := make(chan error, 2)
	copy := func(dst, src net.Conn) {
		buf := make([]byte, 64*1024)
		_, err := io.CopyBuffer(dst, src, buf)
		errc <- err
		_ = dst.SetDeadline(time.Now().Add(3 * time.Second))
	}
	go copy(a, b)
	go copy(b, a)
	err := <-errc
	_ = a.Close()
	_ = b.Close()
	<-errc
	if err != nil && !errors.Is(err, net.ErrClosed) && !errors.Is(err, io.EOF) {
		return err
	}
	return nil
}

var ready *wsPool
