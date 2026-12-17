"""Promoting a harness in one project keeps the sibling projects' personal choice (#6867).

A clone can hold several APM projects (``web/``, ``api/``). A developer's personal
harness, saved once for the clone (``apm targets add cursor --local``), deploys in
each. When the team adopts it in ``web`` (``apm targets add cursor``), only ``web``
stops treating it as personal: ``api``, whose team never adopted it, keeps its
personal copies, and a later install there removes nothing.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5")]

_SKILL = "---\nname: {name}\ndescription: Kit\n---\nUse the kit.\n"


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        result.command,
        result.returncode,
        result.stdout[-4000:],
        result.stderr[-4000:],
    )


def _at(dev: Dev, name: str) -> Dev:
    project = copy.copy(dev)
    project.project = dev.project / name
    return project


def _receipt(dev: Dev) -> dict[str, dict]:
    state = dev.project / ".git" / "apm" / "harness-overlay.json"
    if not state.is_file():
        return {}
    return json.loads(state.read_text("utf-8")).get("receipt", {}).get("files", {})


def _monorepo(world: TeamWorld) -> None:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    for name in ("web", "api"):
        ana.write(f"{name}/packages/{name}-kit/SKILL.md", _SKILL.format(name=f"{name}-kit"))
        ana.write(
            f"{name}/apm.yml",
            f"name: {name}\nversion: 1.0.0\ntargets: [claude]\n"
            f"dependencies:\n  apm:\n    - path: ./packages/{name}-kit\n",
        )
        assert _at(ana, name).apm("install").returncode == 0, name
    ana.commit_push("two projects")


def test_promoting_a_harness_in_one_project_keeps_the_siblings_personal_copies(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    _monorepo(world)
    bob = world.dev("bob", harness="claude")
    web, api = _at(bob, "web"), _at(bob, "api")
    saved = web.apm("targets", "add", "cursor", "--local")
    assert saved.returncode == 0, _args(web, saved)
    for dev in (web, api):
        installed = dev.apm("install")
        assert installed.returncode == 0, _args(dev, installed)
    api_files = sorted(p for p, e in _receipt(bob).items() if p.startswith("api/"))
    assert api_files, _receipt(bob)
    promoted = web.apm("targets", "add", "cursor")
    assert promoted.returncode == 0, _args(web, promoted)
    assert web.apm("install").returncode == 0

    result = api.apm("install")

    args = _args(api, result)
    assert result.returncode == 0, args
    kept = [p for p in api_files if (bob.project / p).is_file()]
    assert kept == api_files, (kept, args)
    still = sorted(p for p in _receipt(bob) if p.startswith("api/"))
    assert still == api_files, (still, args)
    assert b"cursor" not in (bob.project / "api" / "apm.yml").read_bytes(), args
    again = api.apm("install")
    assert again.returncode == 0, _args(api, again)
    assert all((bob.project / p).is_file() for p in api_files), _args(api, again)
