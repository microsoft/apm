import sys, select, fcntl; sys.path.insert(0, "/opt/ver")
import cells
from cells import *
lab = sys.argv[1]; b = bin_for(lab)
found = 0
with link_world() as w:
    w.run(b, "install")
    for d in [x / 2 for x in range(0, 24)] * 4:
        for q in ("apm_modules", ".claude", ".github"):
            w.rm_in(w.proj / q)
        w.rm_in(w.proj / "apm.lock.yaml")
        log = w.root / "st.txt"
        w.own()
        p = subprocess.Popen(["strace", "-f", "-tt", "-qq", "-o", str(log), "-e", "trace=write,exit_group,rt_sigaction,kill,tgkill", "-e", "signal=SIGINT,SIGCHLD",
                              b, "install"], cwd=w.proj, env=w.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=True, user="vscode", group="vscode", extra_groups=[])
        fd = p.stdout.fileno(); fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) | os.O_NONBLOCK)
        buf, sent = b"", None
        while True:
            r, _, _ = select.select([fd], [], [], 0.05)
            if r:
                try:
                    c = os.read(fd, 65536)
                except BlockingIOError:
                    c = b""
                if not c and p.poll() is not None:
                    break
                buf += c
                if sent is None and b"[*] Installed" in buf:
                    time.sleep(d / 1000)
                    pids = [int(x) for x in subprocess.run(["pgrep", "-g", str(p.pid)], capture_output=True, text=True).stdout.split() if int(x) != p.pid]
                    for pid in pids:
                        try: os.kill(pid, signal.SIGINT)
                        except ProcessLookupError: pass
                    sent = (d, pids)
            elif p.poll() is not None:
                break
        p.wait()
        st = log.read_text()
        apm_rc = re.findall(r"\+\+\+ exited with (\d+)", st)
        if sent and "--- SIGINT" in st and apm_rc and apm_rc[-1] == "0":
            found += 1
            tail = [l for l in st.splitlines() if any(k in l for k in ("SIGINT", "exit_group", "rt_sigaction(SIGINT", "Installed", "Aborted", "+++", "SIGCHLD"))]
            print(f"=== {lab} rc=0 after SIGINT, delay {d}ms, pids signalled {sent[1]}")
            print("\n".join(tail[-14:]).replace(str(w.root), "<W>"))
            print("stdout last line:", ([l for l in buf.decode().splitlines() if l.strip()] or [""])[-1])
            if found >= 2:
                break
print(lab, "rc-0-after-SIGINT captured:", found)
