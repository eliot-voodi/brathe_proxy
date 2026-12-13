package main

import (
	"net"
	"strings"
	"sync"
	"time"
)

// Публичные сети Telegram (DC / web). Факт из BGP, не чужой код.
var telegramNets = mustCIDRs(
	"149.154.160.0/20",
	"149.154.164.0/22",
	"149.154.168.0/22",
	"149.154.172.0/22",
	"91.108.4.0/22",
	"91.108.8.0/22",
	"91.108.12.0/22",
	"91.108.16.0/22",
	"91.108.20.0/22",
	"91.108.36.0/23",
	"91.108.56.0/22",
	"95.161.64.0/20",
)

func mustCIDRs(cidrs ...string) []*net.IPNet {
	out := make([]*net.IPNet, 0, len(cidrs))
	for _, c := range cidrs {
		_, n, err := net.ParseCIDR(c)
		if err != nil {
			panic(err)
		}
		out = append(out, n)
	}
	return out
}

func isTelegramHost(host string) bool {
	h := strings.TrimSuffix(strings.ToLower(host), ".")
	if strings.HasSuffix(h, ".telegram.org") || h == "telegram.org" || strings.HasSuffix(h, ".t.me") {
		return true
	}
	ip := net.ParseIP(host)
	if ip == nil {
		return false
	}
	for _, n := range telegramNets {
		if n.Contains(ip) {
			return true
		}
	}
	return false
}

type wsEndpoint struct {
	DialIP string
	SNI    string
	Host   string
	Path   string
}

func (e wsEndpoint) String() string {
	return e.SNI + "|" + e.Host
}

// Кандидаты: на фильтрующих сетях проходит только часть SNI web.telegram.org.
// Список свой, без чужих «дефолтных доменов Cloudflare».
var wsCandidates = []wsEndpoint{
	{SNI: "venus.web.telegram.org", Host: "venus.web.telegram.org", Path: "/apiws"},
	{SNI: "vesta.web.telegram.org", Host: "vesta.web.telegram.org", Path: "/apiws"},
	{SNI: "vesta.web.telegram.org", Host: "kws4.web.telegram.org", Path: "/apiws"},
	{SNI: "venus.web.telegram.org", Host: "kws2.web.telegram.org", Path: "/apiws"},
	{SNI: "flora.web.telegram.org", Host: "flora.web.telegram.org", Path: "/apiws"},
	{SNI: "kws4.web.telegram.org", Host: "kws4.web.telegram.org", Path: "/apiws"},
}

type epCache struct {
	mu      sync.Mutex
	ep      wsEndpoint
	okUntil time.Time
}

func (c *epCache) get() (wsEndpoint, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if time.Now().Before(c.okUntil) && c.ep.SNI != "" {
		return c.ep, true
	}
	return wsEndpoint{}, false
}

func (c *epCache) put(ep wsEndpoint) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.ep = ep
	c.okUntil = time.Now().Add(45 * time.Second)
}

func (c *epCache) drop(ep wsEndpoint) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.ep.String() == ep.String() {
		c.okUntil = time.Time{}
	}
}

func (c *epCache) snapshot() string {
	c.mu.Lock()
	defer c.mu.Unlock()
	if time.Now().After(c.okUntil) || c.ep.SNI == "" {
		return "empty"
	}
	return c.ep.String()
}

var endpointCache epCache
