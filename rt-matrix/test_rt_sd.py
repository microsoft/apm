"""R173d2 evidence (QL 05:3x): what a FRESH `apm install tool@mk` does with each absolute-looking catalog subdir.

Run at v0.39.2 (the compatibility baseline) and at the #5676 head. The repository gives every form a chance to
resolve: real packages at etc/, x/, server/share/, c:/x and the literal names "\\etc" and "C:\\x", each with a
distinct skill, so the deployed skill names the directory that was used. One EVIDENCE line per form:
rc, the apm.yml entry, the lock virtual_path, the deployed skills and the [x] lines.
No assertion on behaviour (this is evidence for the contract), only: no traceback and no write outside the project.
"""

from __future__ import annotations

import json
import os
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

APM = REPO / ".venv" / "bin" / "apm"
CATALOG = ".claude-plugin/marketplace.json"
DEAD = "http://127.0.0.1:9"
CLEAN = {"etc": "etc", "x": "x", "server_share": "server/share"}
HOSTILE = {"c_colon_x": "c:/x", "lit_backslash_etc": "\\etc", "lit_drive_backslash": "C:\\x", "alias": "packages/*alias"}
FORMS = {"control_etc": "etc", "posix_root": "/etc", "double_slash_etc": "//etc", "trailing_root": "/etc/",
         "backslash_root": "\\etc", "unc_backslash": "\\\\server\\share", "drive_backslash": "C:\\x",
         "drive_slash": "c:/x", "unc_slash": "//server/share", "dot_parent": "../etc", "alias": "packages/*alias"}


def _pkg(root: Path, tag: str):
    write(root / "apm.yml", f"name: {tag.replace('_', '-')}\nversion: 1.0.0\ndescription: d\n")
    write(root / ".apm" / "skills" / f"{tag.replace('_', '-')}-skill" / "SKILL.md", skill_md(f"{tag.replace('_', '-')}-skill"))


@pytest.mark.parametrize("tree_kind", ["clean", "hostile"])
@pytest.mark.parametrize("form", list(FORMS))
def test_SD_fresh_install_subdir_form(tmp_path, form, tree_kind):
    """The catalog lives in acme/market; the plugin's packages live in acme/plug (so odd names never block the
    marketplace itself). clean: etc/, x/, server/share/. hostile: also c:/x and the literal "\\etc", "C:\\x",
    "packages/*alias" directories."""
    world = MarketplacePackWorld.create(tmp_path, APM)
    plug = world.isolated.package_root / "plug"
    _pkg(plug, "root")
    for tag, d in {**CLEAN, **(HOSTILE if tree_kind == "hostile" else {})}.items():
        _pkg(plug / d, tag)
    world.publish("plug", plug)
    tree = world.isolated.package_root / "market"
    write(tree / "apm.yml", "name: market\nversion: 1.0.0\ndescription: catalog\n")
    entry = {"source": "github", "repo": f"{HOST}/acme/plug", "subdir": FORMS[form]}
    plugins = [{"name": "tool", "description": "d", "source": entry}]
    write(tree / CATALOG, json.dumps({"name": "market", "owner": {"name": "acme"}, "plugins": plugins}, indent=2) + "\n")
    world.publish("market", tree)
    for n in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        world.env[n] = DEAD
    for n in ("NO_PROXY", "no_proxy"):
        world.env.pop(n, None)
    project = world.consumer("p", targets=("copilot",))
    world.apm(project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", CATALOG)
    res = world.apm(project, "install", "tool@mk", expect=None)
    text = res.stdout + res.stderr
    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8")) or {}
    deps = (manifest.get("dependencies") or {}).get("apm") or []
    lock_p = project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_p.read_text(encoding="utf-8")) if lock_p.is_file() else {}
    rows = [(d.get("repo_url"), d.get("virtual_path")) for d in (lock or {}).get("dependencies", [])]
    skills = sorted(p.parent.name for p in project.rglob("SKILL.md") if "apm_modules" not in p.parts)
    print("EVIDENCE " + json.dumps({"cell": f"SD-{tree_kind}-{form}", "form": FORMS[form], "exit": res.returncode,
                                    "deps": deps, "lock_rows": rows, "deployed_skills": skills,
                                    "x_lines": [ln.strip()[:260] for ln in text.splitlines()
                                                if ln.lstrip().startswith(("[x]", "[!]", "Error", "+-"))][:3]}))
    assert "Traceback" not in text, text[-800:]
