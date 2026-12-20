# Selective CONNECT proxy: logs every request line; blackholes host:port in SILENT, tunnels others to the real host:443.
import socket, sys, threading, time
log, portfile, silent = sys.argv[1], sys.argv[2], set(sys.argv[3].split(","))
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", 0)); s.listen(64)
open(portfile, "w").write(str(s.getsockname()[1]))
lock = threading.Lock()
def pipe(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d: break
            b.sendall(d)
    except Exception: pass
    finally:
        for x in (a, b):
            try: x.shutdown(socket.SHUT_RDWR)
            except Exception: pass
def h(c):
    try:
        c.settimeout(5); buf = b""
        while b"\r\n\r\n" not in buf:
            d = c.recv(4096)
            if not d: return
            buf += d
        line = buf.split(b"\r\n", 1)[0].decode("ascii", "replace")
        target = line.split(" ")[1] if line.startswith("CONNECT ") else ""
        mode = "SILENT" if target in silent else "TUNNEL"
        with lock, open(log, "a") as f: f.write(f"{line} -> {mode}\n")
        if mode == "SILENT":
            time.sleep(3600); return
        host = target.rsplit(":", 1)[0]
        u = socket.create_connection((host, 443), timeout=15); c.settimeout(None); u.settimeout(None)
        c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        t = threading.Thread(target=pipe, args=(u, c), daemon=True); t.start(); pipe(c, u); t.join(5)
    except Exception: pass
    finally: c.close()
while True:
    c, _ = s.accept(); threading.Thread(target=h, args=(c,), daemon=True).start()
