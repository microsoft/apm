import socket, sys, threading, time
log, portfile = sys.argv[1], sys.argv[2]
silent = len(sys.argv) > 3 and sys.argv[3] == "silent"
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", 0)); s.listen(64)
open(portfile, "w").write(str(s.getsockname()[1]))
lock = threading.Lock()
def h(c):
    try:
        c.settimeout(5); d = c.recv(4096).split(b"\r\n", 1)[0].decode("ascii", "replace")
        with lock, open(log, "a") as f: f.write(d + "\n")
        if silent:
            time.sleep(3600); return  # blackhole: never answer
        c.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    except Exception: pass
    finally: c.close()
while True:
    c, _ = s.accept(); threading.Thread(target=h, args=(c,), daemon=True).start()
