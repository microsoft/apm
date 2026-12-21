"""printed_7387.py <apm> <outdir> shared: printed_7372.py + the last printed step (point CLAUDE_CONFIG_DIR
at a regular folder outside the package) and an `other`-still-works check (Cloud F).

Scenarios (worlds built by the head's own test helpers, so they match the cells):
  edited-home   (a) relocated root under HOME + an edited script: named and KEPT
  bare          (b) the package's own settings.json is `{"hooks": {}}`: never advised for deletion
  same-command  (c) the package runs the same command under another event: a mixed file is left
  shared        QL's shared root: Claude and Copilot on ONE relocated root (a link), two
                bundles, the root's target turned into a package; uninstall one bundle.
Every printed step is executed exactly as printed (files unlinked, folders rmdir'd, handlers
dropped at the printed places). JSON record per scenario on stdout.
"""

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

sys.path.insert(0, os.getcwd())
from tests.integration import test_user_scope_linked_root_uninstall_lifecycle as m  # noqa: E402
from tests.integration._install_audit_replay_kit import ReplayWorld, write  # noqa: E402

apm, out, scenario = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]


def snap(top: Path) -> dict:
    res = {}
    if not top.exists():
        return res
    for p in sorted(top.rglob("*")):
        rel = p.relative_to(top).as_posix()
        if rel.split("/")[0] in ("apm_modules", ".git", ".cache"):
            continue
        if p.is_symlink():
            res[rel] = "link->" + os.readlink(p)
        elif p.is_file():
            res[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:12] + f" {stat.S_IMODE(p.stat().st_mode):o}"
    return res


def delta(a: dict, b: dict) -> dict:
    return {
        "removed": sorted(set(a) - set(b)),
        "added": sorted(set(b) - set(a)),
        "changed": sorted(k for k in set(a) & set(b) if a[k] != b[k]),
    }


rec = {"scenario": scenario, "binary": str(apm)}
if scenario == "shared":
    world = ReplayWorld.create(out, apm)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    policy = write(out / "org-policy.yml", m._POLICY)
    world.apm("config", "set", "policy-source", str(policy))
    real = out / "elsewhere/shared-real"
    real.mkdir(parents=True)
    write(real / "user-own.txt", "mine\n")
    root = home / "shared-link"
    root.symlink_to(real)
    world.env["CLAUDE_CONFIG_DIR"] = str(root)
    world.env["COPILOT_HOME"] = str(root)
    for target, name in (("claude", "scripts"), ("copilot", "other")):
        packed = m._hooked_bundle(world, out, name=name)
        world.apm("install", "-g", "--target", target, str(packed))
    write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    gone = "scripts"
else:
    shape, own, twist, target = {
        "edited-home": ("home", False, "edited", "claude"),
        "bare": ("symroot", True, "bare", "claude"),
        "same-command": ("inline", True, "same-command", "claude"),
    }[scenario]
    world, home, root, real, _pristine = m._root_in_package(
        out, apm, target, shape, own, "echo hi", twist
    )
    if twist == "edited":
        (edited,) = (p for p in real.rglob("start.sh") if m._NAME in p.parts)
        edited.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
        rec["edited"] = str(edited)
    gone = m._NAME

before = {"package": snap(real), "apm_home": snap(home / ".apm")}
argv = ["uninstall", "-g", gone]
result = world.apm(*argv, expect=None)
after = {"package": snap(real), "apm_home": snap(home / ".apm")}
output = " ".join((result.stdout + result.stderr).split())
rec.update(
    argv=["apm", *argv],
    rc=result.returncode,
    stdout=result.stdout,
    stderr=result.stderr,
    before=before,
    uninstall_delta={k: delta(before[k], after[k]) for k in before},
)
found = m._ROOT_PLACED.search(output)
rec["printed_steps_found"] = bool(found)
if found:
    package, link, files, folders, changed, removals, variable = found.groups()
    named = [Path(n) for n in files.split(", ")]
    rec["printed"] = {
        "package": package, "link": link, "delete_files": files.split(", "),
        "delete_folders": folders.split(", ") if folders else [], "keep_changed": changed,
        "remove_handlers": m._REMOVE.findall(removals), "point_var": variable,
    }
    for path in named:
        path.unlink()
    for name in folders.split(", ") if folders else ():
        Path(name).rmdir()
    for config, places in m._REMOVE.findall(removals):
        m._drop_handlers(Path(config), places)
    steps_after = {"package": snap(real), "apm_home": snap(home / ".apm")}
    rec["after_steps_delta_vs_before"] = {k: delta(before[k], steps_after[k]) for k in before}
    rec["after_steps_package"] = steps_after["package"]
    leftover = {}
    for rel in steps_after["package"]:
        p = real / rel
        if p.is_file() and p.suffix == ".json":
            leftover[rel] = p.read_text(errors="replace")
    rec["after_steps_json"] = leftover
if found:
    package, link, files, folders, changed, removals, variable = found.groups()
else:
    variable = None

def other_check(tag):
    import subprocess, yaml
    now = snap(real)
    mine = {k: v for k, v in before["package"].items() if "other" in k}
    lock = yaml.safe_load((home / ".apm/apm.lock.yaml").read_text())
    text = (home / ".apm/apm.lock.yaml").read_text()
    hooks = json.loads((real / "apm-hooks.json").read_text()) if (real / "apm-hooks.json").exists() else {}
    rows = [r for r in hooks.get("local-bundle-hooks", []) if r.get("_apm_source") == "local-bundle::other"]
    cmds = []
    oh = real / "hooks/other-hooks.json"
    if oh.exists():
        def walk(n):
            if isinstance(n, dict):
                for k, v in n.items():
                    if k == "command" and isinstance(v, str): cmds.append(v)
                    else: walk(v)
            elif isinstance(n, list):
                for v in n: walk(v)
        walk(json.loads(oh.read_text()))
    script = real / "hooks/scripts/other/scripts/start.sh"
    ran = subprocess.run([str(script)], capture_output=True, text=True) if script.exists() else None
    rec[tag] = {
        "other_files_before": mine,
        "other_files_now_equal": {k: now.get(k) == v for k, v in mine.items()},
        "lock_mentions_other": text.count("other"),
        "lock_other_lines": [l.strip() for l in text.splitlines() if "other" in l],
        "apm_hooks_other_rows": rows,
        "other_hook_commands": cmds,
        "other_hook_command_targets_exist": {c: Path(c.split()[0]).exists() for c in cmds},
        "other_script_run": None if ran is None else [ran.returncode, ran.stdout.strip()[:80]],
    }

if scenario == "shared":
    if found and variable:
        regular = out / "claude-regular"
        regular.mkdir()
        world.env[variable] = str(regular)
        rec["printed_point_step"] = f"{variable}={regular}"
    other_check("other_after_steps")
    s0 = {"package": snap(real), "apm_home": snap(home / ".apm")}
    fr = world.apm("install", "-g", "--frozen", expect=None)
    s1 = {"package": snap(real), "apm_home": snap(home / ".apm")}
    rec["frozen_after"] = {"argv": "apm install -g --frozen", "rc": fr.returncode,
        "out_tail": (fr.stdout + fr.stderr).strip().splitlines()[-4:],
        "delta": {k: delta(s0[k], s1[k]) for k in s0}}
    other_check("other_after_frozen")
print(json.dumps(rec))
