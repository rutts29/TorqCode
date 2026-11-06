#!/usr/bin/env python3
"""Allowlisting forward proxy: CONNECT to listed hosts on 443, everything else refused and logged.

usage: proxy.py <listen-port> <log.jsonl> <allowed-host> [<allowed-host> ...]
It never decrypts anything. One JSON line per request: ts, src (client IP), host, port, verdict
(allowed|blocked), and for allowed tunnels bytes up/down and seconds open. The harness maps src to
an agent afterwards and counts blocked requests per agent.
"""
import asyncio
import json
import sys
import time

BUF = 64 * 1024
log_file = open(sys.argv[2], "a", buffering=1)
ALLOWED = {h.lower() for h in sys.argv[3:]}


def record(**fields) -> None:
    log_file.write(json.dumps({"ts": round(time.time(), 3), **fields}) + "\n")


async def pipe(reader, writer) -> int:
    total = 0
    try:
        while chunk := await reader.read(BUF):
            total += len(chunk)
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except ConnectionError:
            pass
    return total


async def refuse(writer, src, method, target, host, port) -> None:
    record(src=src, method=method, target=target, host=host, port=port, verdict="blocked")
    writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    await writer.drain()
    writer.close()


async def handle(reader, writer) -> None:
    src = writer.get_extra_info("peername")[0]
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
        writer.close()
        return
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split()
    method, target = (parts[0], parts[1]) if len(parts) >= 2 else ("?", lines[0])
    if method != "CONNECT":
        host = next((l.split(":", 1)[1].strip() for l in lines[1:] if l.lower().startswith("host:")), "?")
        await refuse(writer, src, method, target, host, 80)
        return
    host, _, port_s = target.rpartition(":")
    host = host.lower()
    port = int(port_s) if port_s.isdigit() else 0
    if host not in ALLOWED or port != 443:
        await refuse(writer, src, method, target, host, port)
        return
    t0 = time.time()
    try:
        up_r, up_w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=30)
    except (OSError, asyncio.TimeoutError) as exc:
        record(src=src, method=method, target=target, host=host, port=port, verdict="upstream_error", error=str(exc))
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()
        return
    writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
    await writer.drain()
    up, down = await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))
    record(src=src, method=method, target=target, host=host, port=port, verdict="allowed",
           bytes_up=up, bytes_down=down, seconds=round(time.time() - t0, 3))


async def main() -> None:
    server = await asyncio.start_server(handle, "0.0.0.0", int(sys.argv[1]))
    print(f"proxy: listening on {sys.argv[1]}, allowed: {sorted(ALLOWED)}", flush=True)
    async with server:
        await server.serve_forever()


asyncio.run(main())
