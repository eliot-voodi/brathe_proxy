package main

import (
	"encoding/binary"
	"fmt"
	"io"
	"net"
)

func socks5Handshake(c net.Conn) (host string, port int, err error) {
	hdr := make([]byte, 2)
	if _, err = io.ReadFull(c, hdr); err != nil {
		return "", 0, err
	}
	if hdr[0] != 0x05 {
		return "", 0, fmt.Errorf("socks version %d", hdr[0])
	}
	nmethods := int(hdr[1])
	if nmethods <= 0 || nmethods > 16 {
		return "", 0, fmt.Errorf("socks methods %d", nmethods)
	}
	methods := make([]byte, nmethods)
	if _, err = io.ReadFull(c, methods); err != nil {
		return "", 0, err
	}
	if _, err = c.Write([]byte{0x05, 0x00}); err != nil {
		return "", 0, err
	}

	req := make([]byte, 4)
	if _, err = io.ReadFull(c, req); err != nil {
		return "", 0, err
	}
	if req[0] != 0x05 || req[1] != 0x01 {
		_ = socks5Fail(c, 0x07)
		return "", 0, fmt.Errorf("socks cmd %d", req[1])
	}
	switch req[3] {
	case 0x01:
		addr := make([]byte, 4)
		if _, err = io.ReadFull(c, addr); err != nil {
			return "", 0, err
		}
		host = net.IP(addr).String()
	case 0x04:
		addr := make([]byte, 16)
		if _, err = io.ReadFull(c, addr); err != nil {
			return "", 0, err
		}
		host = net.IP(addr).String()
	case 0x03:
		lb := make([]byte, 1)
		if _, err = io.ReadFull(c, lb); err != nil {
			return "", 0, err
		}
		name := make([]byte, lb[0])
		if _, err = io.ReadFull(c, name); err != nil {
			return "", 0, err
		}
		host = string(name)
	default:
		_ = socks5Fail(c, 0x08)
		return "", 0, fmt.Errorf("socks atyp %d", req[3])
	}
	pb := make([]byte, 2)
	if _, err = io.ReadFull(c, pb); err != nil {
		return "", 0, err
	}
	port = int(binary.BigEndian.Uint16(pb))
	return host, port, nil
}

func socks5OK(c net.Conn) error {
	_, err := c.Write([]byte{0x05, 0x00, 0x00, 0x01, 0, 0, 0, 0, 0, 0})
	return err
}

func socks5Fail(c net.Conn, rep byte) error {
	_, err := c.Write([]byte{0x05, rep, 0x00, 0x01, 0, 0, 0, 0, 0, 0})
	return err
}
