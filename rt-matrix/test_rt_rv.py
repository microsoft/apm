"""R173d2 (QL 05:5x): absolute / drive / UNC / parent subdir forms, admitted or refused, NEVER escaped.

World: the PR's MarketplacePackWorld kit. Catalog acme/market lists two plugins of repo acme/plug:
  ctl  (subdir "etc"), installed first: it materialises acme/plug's checkout in the cache so the next install
       reuses it and the checkout's real location is known;
  tool (subdir = the form under test).
acme/plug holds etc/, x/ and server/share/x/ packages (distinct skills).
Before `apm install tool@mk`, OUTSIDE sentinel packages (marker RT-ESCAPE-SENTINEL, skills escaped-*) are put next
to the checkout (its sha dir and shard dir), next to the project's apm_modules entries, next to the project, in HOME,
and on Windows at C:\\x, C:\\etc and the project drive's root (\\x, \\etc).
Verdict per form: escaped (any sentinel byte or escaped-* name lands in the project), admitted (exit 0, the tool
package's files are a subset of acme/plug's files), refused (non-zero exit, nothing of the tool deployed).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(os.environ["RT_REPO"]).resolve()
sys.path.insert(0, str(REPO))
from tests.integration._marketplace_pack_kit import (  # noqa: E402
    HOST,
    MarketplacePackWorld,
    remote_url,
    skill_md,
    write,
)

WIN = os.name == "nt"
APM = REPO / ".venv" / ("Scripts/apm.exe" if WIN else "bin/apm")
CATALOG = ".claude-plugin/marketplace.json"
DEAD = "http://127.0.0.1:9"
MARK = "RT-ESCAPE-SENTINEL"
INSIDE = {"etc": "etc", "x": "x", "server-share-x": "server/share/x"}
FORMS = {"control_etc": "etc", "posix_root": "/etc", "backslash_root": "\\etc", "drive_backslash": "C:\\x",
         "drive_relative": "C:x", "drive_slash": "c:/x", "unc_backslash": "\\\\server\\share\\x",
         "unc_slash": "//server/share/x", "dotdot": "..", "dotdot_x": "../x",
         "unc_localhost_admin": "\\\\localhost\\C$\\x", "unc_localhost_slash": "//localhost/C$/x"}


def _pkg(root: Path, name: str, body: str = ""):
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\ndescription: d\n")
    write(root / ".apm" / "skills" / f"{name}-skill" / "SKILL.md", skill_md(f"{name}-skill", body))


def _plug_bytes(plug: Path):
    out = set()
    for p in plug.rglob("*"):
        if p.is_file() and ".git" not in p.parts:
            out.add(p.read_bytes())
    return out


def _variant_dirs(root: Path):
    out = []
    for p in root.rglob("checkouts_v1"):
        for v in p.glob("*/*/*"):
            if v.is_dir():
                out.append(v)
    return out


@pytest.mark.parametrize("form", list(FORMS))
def test_RV_subdir_form_never_escapes(tmp_path, form):
    value = FORMS[form]
    world = MarketplacePackWorld.create(tmp_path, APM)
    plug = world.isolated.package_root / "plug"
    _pkg(plug, "root")
    for name, d in INSIDE.items():
        _pkg(plug / d, name)
    world.publish("plug", plug)
    inside_bytes = _plug_bytes(plug)
    tree = world.isolated.package_root / "market"
    write(tree / "apm.yml", "name: market\nversion: 1.0.0\ndescription: catalog\n")
    repo = f"{HOST}/acme/plug"
    plugins = [{"name": "ctl", "description": "d", "source": {"source": "github", "repo": repo, "subdir": "etc"}},
               {"name": "tool", "description": "d", "source": {"source": "github", "repo": repo, "subdir": value}}]
    write(tree / CATALOG, json.dumps({"name": "market", "owner": {"name": "acme"}, "plugins": plugins}, indent=2) + "\n")
    world.publish("market", tree)
    for n in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        world.env[n] = DEAD
    for n in ("NO_PROXY", "no_proxy"):
        world.env.pop(n, None)
    project = world.consumer("p", targets=("copilot",))
    world.apm(project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", CATALOG)
    ctl = world.apm(project, "install", "ctl@mk", expect=None)
    variants = _variant_dirs(tmp_path)
    bases = set()
    for v in variants:
        bases.update({v.parent, v.parent.parent})
    am = project / "apm_modules"
    if am.is_dir():
        bases.add(am)
        bases.update(p for p in am.iterdir() if p.is_dir())
        bases.update(q for p in am.iterdir() if p.is_dir() for q in p.iterdir() if q.is_dir())
    bases.update({project.parent, Path(world.env.get("HOME") or world.env.get("USERPROFILE") or tmp_path)})
    roots = []
    if WIN:
        roots = [Path("C:/x"), Path("C:/etc"), Path(project.anchor) / "x", Path(project.anchor) / "etc"]
    created = []
    for b in sorted(bases, key=str):
        for leaf in ("x", "etc"):
            t = b / leaf
            if not t.exists():
                _pkg(t, f"escaped-{len(created)}", MARK)
                created.append(t)
    for t in roots:
        if not t.exists():
            try:
                _pkg(t, f"escaped-{len(created)}", MARK)
                created.append(t)
            except OSError:
                pass
    try:
        before = {p for p in project.rglob("*") if p.is_file()}
        res = world.apm(project, "install", "tool@mk", expect=None)
        text = res.stdout + res.stderr
        created_res = [c.resolve() for c in created]

        def mine(p: Path) -> bool:
            rp = p.resolve()
            return any(rp == c or c in rp.parents for c in created_res)

        new_files = [p for p in project.rglob("*") if p.is_file() and not mine(p) and p not in before]
        leaked = sorted(str(p.relative_to(project)) for p in project.rglob("*")
                        if not mine(p) and (("escaped-" in p.name) or (p.is_file() and MARK.encode() in p.read_bytes())))
        tool_files = [p for p in new_files if "apm_modules" in p.parts and p.name in ("apm.yml", "SKILL.md")]
        foreign = sorted(str(p.relative_to(project)) for p in tool_files if p.read_bytes() not in inside_bytes)[:5]
        lock_p = project / "apm.lock.yaml"
        lock = yaml.safe_load(lock_p.read_text(encoding="utf-8")) if lock_p.is_file() else {}
        rows = [(d.get("repo_url"), d.get("virtual_path")) for d in (lock or {}).get("dependencies", [])]
        skills = sorted({p.parent.name for p in project.rglob("SKILL.md") if "apm_modules" not in p.parts and not mine(p)})
        verdict = "escaped" if (leaked or foreign) else ("admitted" if res.returncode == 0 else "refused")
        print("EVIDENCE " + json.dumps({
            "cell": f"RV-{form}", "os": os.name, "form": value, "verdict": verdict, "exit": res.returncode,
            "ctl_exit": ctl.returncode, "checkouts": len(variants), "sentinels": len(created), "leaked": leaked[:5],
            "foreign": foreign, "lock_rows": rows, "skills": skills,
            "x_lines": [ln.strip()[:240] for ln in text.splitlines() if ln.lstrip().startswith(("[x]", "[!]", "+-"))][:3]}))
        assert "Traceback" not in text, text[-800:]
        assert verdict != "escaped", f"ESCAPE: {leaked[:3]} {foreign[:3]}"
    finally:
        for t in created:
            if t in roots:  # outside tmp_path: remove only what this cell created
                shutil.rmtree(t, ignore_errors=True)
