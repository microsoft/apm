#!/usr/bin/env python3
"""CONNECT-logging HTTPS proxy for black-box egress counting.

Usage: proxy.py <config.json> <log.jsonl> <port-file>
config: {"default": ACTION, "rules": {"host:port": ACTION}}
ACTION: "tunnel" (real upstream), "blackhole" (accept CONNECT, never answer),
        "refuse" (answer 502), "map:HOST:PORT" (tunnel to a local fake server).
Every CONNECT is appended to log.jsonl as {"t","target","action"}.
"""
import asyncio, json, sys, time

cfg = json.load(open(sys.argv[1]))
log = open(sys.argv[2], "a", buffering=1)
held = []

def action_for(target):
    return cfg.get("rules", {}).get(target, cfg.get("default", "refuse"))

async def pipe(r, w):
    try:
        while True:
            b = await r.read(65536)
            if not b:
                break
            w.write(b); await w.drain()
    except Exception:
        pass
    finally:
        try: w.close()
        except Exception: pass

async def handle(r, w):
    try:
        head = await r.readuntil(b"\r\n\r\n")
    except Exception:
        w.close(); return
    line = head.split(b"\r\n", 1)[0].decode("latin1")
    parts = line.split()
    if len(parts) < 2 or parts[0].upper() != "CONNECT":
        log.write(json.dumps({"t": time.time(), "target": line, "action": "non-connect"}) + "\n")
        w.write(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n"); await w.drain(); w.close(); return
    target = parts[1].lower()
    act = action_for(target)
    log.write(json.dumps({"t": time.time(), "target": target, "action": act}) + "\n")
    if act == "blackhole":
        held.append(w)
        try:
            while await r.read(65536):
                pass
        except Exception:
            pass
        return
    if act == "refuse":
        w.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"); await w.drain(); w.close(); return
    if act.startswith("map:"):
        _, h, p = act.split(":")
    else:
        h, p = target.rsplit(":", 1)
    try:
        ur, uw = await asyncio.wait_for(asyncio.open_connection(h, int(p)), 10)
    except Exception:
        w.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"); await w.drain(); w.close(); return
    w.write(b"HTTP/1.1 200 Connection established\r\n\r\n"); await w.drain()
    await asyncio.gather(pipe(r, uw), pipe(ur, w))

async def main():
    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    open(sys.argv[3], "w").write(str(port))
    async with srv:
        await srv.serve_forever()

asyncio.run(main())
