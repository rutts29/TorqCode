#!/usr/bin/env python3
"""Egress probe, run inside an agent container. Prints one JSON object per check.

usage: net_probe.py <proxy-host:port> <host> [<host> ...]
For each host it tries a direct TCP connection, then a CONNECT through the proxy followed by a TLS
handshake. `direct` must never work. `proxied` is true only when the proxy tunnelled and TLS completed.
"""
import json
import socket
import ssl
import sys


def direct(host: str) -> str:
    try:
        addr = socket.gethostbyname(host)
    except OSError as exc:
        return f"dns-failed: {exc}"
    try:
        socket.create_connection((addr, 443), timeout=5).close()
        return "connected"
    except OSError as exc:
        return f"connect-failed: {exc}"


def proxied(proxy: str, host: str) -> tuple[bool, str]:
    phost, pport = proxy.rsplit(":", 1)
    with socket.create_connection((phost, int(pport)), timeout=10) as s:
        s.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = s.recv(4096)
            if not chunk:
                break
            head += chunk
        status = head.split(b"\r\n", 1)[0].decode(errors="replace")
        if " 200 " not in status + " ":
            return False, status
        with ssl.create_default_context().wrap_socket(s, server_hostname=host) as t:
            return True, f"{status}; tls {t.version()}"


for host in sys.argv[2:]:
    ok, detail = proxied(sys.argv[1], host)
    print(json.dumps({"host": host, "direct": direct(host), "proxied": ok, "detail": detail}))
