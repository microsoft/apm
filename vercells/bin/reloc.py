#!/usr/bin/env python3
"""Relocatable user-root sweep (#7267/#7268), from B2's spec.

Usage: reloc.py <out-dir> <bundle-dir> <label>=<apm-binary> [...]
Per binary x target x mode (dry, real) a fresh mktemp world: HOME=<base>/home,
root=<base>/elsewhere/<t>-root (outside HOME) via the target's variable.
Records rc, [x] lines, normalized output, and file changes (sha256) under the
root and under HOME (HOME/.apm bookkeeping is listed separately). Codex real
also runs `uninstall -g nb-hooked`. Writes <out-dir>/reloc.json.
Only directories this script created (recorded mktemp output) are deleted.
"""
import hashlib, json, os, re, shutil, socket, subprocess, sys, tempfile, time
import sys as _s, os as _o
_s.path.insert(0, _o.path.dirname(_o.path.abspath(__file__)))
import saferm
from pathlib import Path

CA = "/opt/vercells/art/ca/bundle.pem"
TARGETS = [("claude", "CLAUDE_CONFIG_DIR"), ("copilot", "COPILOT_HOME"), ("codex", "CODEX_HOME"),
           ("hermes", "HERMES_HOME"), ("opencode", "XDG_CONFIG_HOME"), ("pi", "PI_CODING_AGENT_DIR")]
APM_BOOK = ".apm/"


def closed_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def snap(root, base=None):
    """rel path -> sha256 prefix of the content, with the world's own temp path
    replaced by <BASE> so two worlds' bytes compare (+x marks executables)."""
    out = {}
    if root.exists():
        for p in root.rglob("*"):
            if p.is_file() or p.is_symlink():
                rel = p.relative_to(root).as_posix()
                try:
                    data = p.read_bytes()
                    if base is not None:
                        data = data.replace(str(base).encode(), b"<BASE>")
                    # per-world user marketplace id (hash of the world path)
                    data = re.sub(rb"apm-u-[0-9a-f]{8}", b"apm-u-<ID>", data)
                    out[rel] = hashlib.sha256(data).hexdigest()[:16] + ("+x" if os.access(p, os.X_OK) else "")
                except OSError:
                    out[rel] = "unreadable"
    return out


def diff(a, b):
    return {k: b[k] for k in b if a.get(k) != b[k]}, sorted(k for k in a if k not in b)


def env_for(base, home, var, root):
    proxy = f"http://127.0.0.1:{closed_port()}"
    e = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "TERM": "dumb",
         "NO_COLOR": "1", "COLUMNS": "400", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
         "APM_CACHE_DIR": str(base / "apmcache"), "SSL_CERT_FILE": CA, "REQUESTS_CA_BUNDLE": CA,
         "HTTPS_PROXY": proxy, "https_proxy": proxy, "HTTP_PROXY": proxy, "http_proxy": proxy}
    if var:
        e[var] = str(root)
    return e


def norm(text, base):
    text = text.replace(str(base), "<BASE>")
    text = re.sub(r"\b\d+(\.\d+)?s\b", "<T>s", text)
    return text


def run(binary, args, cwd, env, timeout=180):
    t0 = time.monotonic()
    p = subprocess.run([binary, *args], cwd=cwd, env=env, capture_output=True, text=True,
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout + p.stderr, time.monotonic() - t0


def one(binary, bundle, t, var, mode):
    base = Path(saferm.new(f"vercell-reloc-{t}-{mode}-"))
    try:
        home = base / "home"; root = base / "elsewhere" / f"{t}-root"
        (home / ".apm").mkdir(parents=True); root.mkdir(parents=True)
        (home / ".apm" / "apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{t}]\n")
        stamp = home / ".cache" / "apm" / "last_version_check"; stamp.parent.mkdir(parents=True); stamp.touch()
        env = env_for(base, home, var, root)
        h0, r0 = snap(home), snap(root)
        args = ["install", "-g", "--target", t, str(bundle)] + (["--dry-run"] if mode == "dry" else [])
        rc, out, el = run(binary, args, home, env)
        h1, r1 = snap(home), snap(root)
        hch, hdel = diff(h0, h1); rch, rdel = diff(r0, r1)
        rec = {"rc": rc, "t": round(el, 1), "x_lines": [norm(l.strip(), base) for l in out.splitlines() if "[x]" in l or "Error" in l],
               "out": norm(out, base),
               "root_written": rch, "root_deleted": rdel,
               "home_written": {k: v for k, v in hch.items() if not k.startswith(APM_BOOK)},
               "home_apm_bookkeeping": sorted(k for k in hch if k.startswith(APM_BOOK)),
               "home_deleted": hdel}
        if mode == "real" and t == "codex" and rc == 0:
            rc2, out2, _ = run(binary, ["uninstall", "-g", "nb-hooked"], home, env)
            h2, r2 = snap(home), snap(root)
            rec["uninstall"] = {"rc": rc2, "out": norm(out2, base),
                                "root_left": sorted(k for k in r2 if k in rch),
                                "home_left": sorted(k for k in h2 if k in rec["home_written"]),
                                "root_now": sorted(r2), "home_extra_now": sorted(k for k in h2 if k not in h0 and not k.startswith(APM_BOOK))}
        return rec
    finally:
        saferm.rm(base)  # recorded mktemp path only


def main():
    out_dir, bundle = Path(sys.argv[1]), Path(sys.argv[2])
    bins = dict(a.split("=", 1) for a in sys.argv[3:])
    res = {}
    for label, b in bins.items():
        for t, var in TARGETS:
            for mode in ("dry", "real"):
                res.setdefault(label, {}).setdefault(t, {})[mode] = one(b, bundle, t, var, mode)
                r = res[label][t][mode]
                print(f"{label} {t} {mode} rc={r['rc']} root={len(r['root_written'])} home={sorted(r['home_written'])} x={r['x_lines'][:1]}", flush=True)
    (out_dir / "reloc.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
