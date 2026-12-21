"""#7517 7b4aabf0, L1 pins (VER 18:xx), --ssh --update, policy-ON, S142 404; head vs ddfbe827 vs main 3b47f627:
P1 host-key x4 deferred; P2 refused + timeout deferred (== ddfbe827); P3 "Permission denied (publickey,password)" reported with ssh-add,
0 :443; P4 GitLab key-accepted access-denied deferred (== ddfbe827) + widening probe: Gitea "User permission denied for reading";
P6 mixed group gitlab shorthand + https sibling probes BOTH transports (ls-remote --heads --exit-code argv). Usage: s7517pins.py <out> label=bin .."""
import hashlib, json, re, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from s7479m import mask
GITLAB_DENIED = ("remote: \nremote: ========================================================================\nremote: \nremote: ERROR: The project you were looking for could not be found or you don't have permission to view it.\nremote: \nremote: ========================================================================\nremote: \nfatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights\nand the repository exists.\n")
GITEA_UNAUTH = "Gitea: Unauthorized\nfatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights\nand the repository exists.\n"
GITEA_DENIED = "Gitea: User permission denied for reading\nfatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights\nand the repository exists.\n"
ONLY = __import__("os").environ.get("PINS_ONLY")
CELLS = [  # name, deps, mode, key, server-stderr, extra_env
    ("P4y-gitea-unauthorized-real-text", ["gitea.example.org/acme/tools"], None, "good", GITEA_UNAUTH),
    ("P1-gitea-hostkey-unknown", ["gitea.example.org/acme/tools"], "hostkey-unknown", "good", None),
    ("P1-gitea-hostkey-changed", ["gitea.example.org/acme/tools"], "hostkey-changed", "good", None),
    ("P1-bitbucket-hostkey-unknown", ["ssh://git@bitbucket.example.com:7999/project/repo.git"], "hostkey-unknown", "good", None),
    ("P1-bitbucket-hostkey-changed", ["ssh://git@bitbucket.example.com:7999/project/repo.git"], "hostkey-changed", "good", None),
    ("P2-gitea-refused", ["gitea.example.org/acme/tools"], "refused", "good", None),
    ("P2-gitlab-refused", ["gitlab.com/acme/tools"], "refused", "good", None),
    ("P2-gitlab-timeout", ["gitlab.com/acme/tools"], "hang", "good", None),
    ("P3-gitlab-denied-publickey-password", ["gitlab.com/acme/tools"], "denied-publickey-password", "good", None),
    ("P3-gitea-denied-publickey-password", ["gitea.example.org/acme/tools"], "denied-publickey-password", "good", None),
    ("P3-gitlab-key-refused-control", ["gitlab.com/acme/tools"], None, "bad", None),
    ("P4-gitlab-key-accepted-access-denied", ["gitlab.com/acme/tools"], None, "good", GITLAB_DENIED),
    ("P4x-gitea-user-permission-denied-widening-probe", ["gitea.example.org/acme/tools"], None, "good", GITEA_DENIED),
    ("P6-mixed-gitlab-ssh-plus-https-sibling", ["gitlab.com/acme/tools", "https://gitlab.com/acme/other.git"], None, "good", None),
]
res = {}
for s in sys.argv[2:]:
    lab, b = s.split("=", 1); w = World(lab + "-pins"); rows = []
    try:
        for name, deps, mode, key, srv in [c for c in CELLS if not ONLY or c[0].startswith(ONLY)]:
            p = w.project(name, deps); env = w.env(name, {"VER_SSH_MODE": mode} if mode else {})
            w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")
            flag = w.sshd_dir / "mode_stderr"
            if srv: flag.write_text(srv)
            try:
                r = w.run(b, ["install", "--ssh", "--update", "--policy", w.policy], p, env, name, key=key, timeout=400)
                trace = (w.root / "cells" / name / "git_trace.log").read_text() if (w.root / "cells" / name / "git_trace.log").exists() else ""
            finally:
                flag.unlink(missing_ok=True)
            t = mask(w.norm(r["stdout"] + "\n" + r["stderr"], b)); lines = [l.strip() for l in t.splitlines() if l.strip()]
            lsr = sorted({re.sub(r"^.*?git(-remote-\w+)? ", "", l.split("trace: built-in: ")[-1])[:160] for l in trace.splitlines() if "built-in: git ls-remote" in l})
            rows.append({"cell": name, "rc": r["rc"], "reported_at_preflight": any("SSH authentication" in l for l in lines),
                         "ssh_add": sum("ssh-add" in l for l in lines), "clone_fail": any("Failed to clone repository" in l for l in lines),
                         "connect_443": [h for h in r["https"] if h.startswith("CONNECT") and "releases/latest" not in h],
                         "ls_remote": lsr, "out": t.strip()[-1600:], "sig": hashlib.sha256((str(r["rc"]) + t).encode()).hexdigest()[:16]})
        res[lab] = rows
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
labs = list(res)
for i, row in enumerate(res[labs[0]]):
    print("#####", row["cell"])
    for lab in labs:
        r = res[lab][i]
        print(f"   {lab:6} rc={r['rc']} preflight-report={r['reported_at_preflight']} ssh-add={r['ssh_add']} clone-fail={r['clone_fail']} :443={len(r['connect_443'])} sig={r['sig']}" + (f" ls-remote={r['ls_remote']}" if "P6" in r["cell"] else ""))
