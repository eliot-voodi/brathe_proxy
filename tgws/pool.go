package main

import (
	"context"
	"net"
	"sync/atomic"
	"time"
)

// Готовые WSS-сессии: медиа в Telegram открывает много коротких DC-коннектов.
// Новый TLS+WS на каждый SOCKS — секунды задержки и обрывы. Пул держит уже
// прожатые рукопожатия.
type agedConn struct {
	net.Conn
	born time.Time
}

type wsPool struct {
	ch       chan net.Conn
	inflight atomic.Int32
}

func newWSPool(size int) *wsPool {
	if size < 4 {
		size = 4
	}
	if size > 64 {
		size = 64
	}
	p := &wsPool{ch: make(chan net.Conn, size)}
	go p.loop()
	return p
}

func unwrap(c net.Conn) net.Conn {
	if a, ok := c.(*agedConn); ok {
		return a.Conn
	}
	return c
}

func fresh(c net.Conn) bool {
	a, ok := c.(*agedConn)
	if !ok {
		return true
	}
	if time.Since(a.born) < 12*time.Second {
		return true
	}
	_ = a.Close()
	return false
}

func (p *wsPool) get(ctx context.Context) (net.Conn, error) {
	for {
		select {
		case c := <-p.ch:
			if !fresh(c) {
				go p.fill()
				continue
			}
			go p.fill()
			return unwrap(c), nil
		default:
		}
		break
	}
	select {
	case c := <-p.ch:
		if !fresh(c) {
			go p.fill()
			return dialTelegramWS(ctx)
		}
		go p.fill()
		return unwrap(c), nil
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-time.After(200 * time.Millisecond):
		return dialTelegramWS(ctx)
	}
}

func (p *wsPool) fill() {
	if int(p.inflight.Load())+len(p.ch) >= cap(p.ch) {
		return
	}
	p.inflight.Add(1)
	defer p.inflight.Add(-1)
	ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
	defer cancel()
	c, err := dialTelegramWS(ctx)
	if err != nil {
		return
	}
	select {
	case p.ch <- &agedConn{Conn: c, born: time.Now()}:
	default:
		_ = c.Close()
	}
}

func (p *wsPool) loop() {
	t := time.NewTicker(400 * time.Millisecond)
	defer t.Stop()
	for range t.C {
		need := cap(p.ch)/2 - len(p.ch)
		if need <= 0 {
			continue
		}
		if need > 4 {
			need = 4
		}
		for i := 0; i < need; i++ {
			go p.fill()
		}
	}
}
