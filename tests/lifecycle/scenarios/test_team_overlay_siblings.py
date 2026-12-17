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


def _personal_cursor(world: TeamWorld) -> tuple[Dev, Dev, Dev]:
    """Bob's clone with cursor saved as personal and deployed in web and api."""
    _monorepo(world)
    bob = world.dev("bob", harness="claude")
    web, api = _at(bob, "web"), _at(bob, "api")
    assert web.apm("targets", "add", "cursor", "--local").returncode == 0
    for dev in (web, api):
        installed = dev.apm("install")
        assert installed.returncode == 0, _args(dev, installed)
    return bob, web, api


def _adopt(dev: Dev) -> None:
    for argv in (("targets", "add", "cursor"), ("install",)):
        result = dev.apm(*argv)
        assert result.returncode == 0, _args(dev, result)


def _lock(dev: Dev) -> str:
    lock = dev.project / "apm.lock.yaml"
    return lock.read_text("utf-8") if lock.is_file() else ""


def test_the_promoting_project_owns_its_copies_once_and_api_keeps_its_choice(
    tmp_path: Path,
) -> None:
    # #6867 controls: in web the personal cursor copies become the team's (locked, out
    # of the receipt, never twice); `--local` in api afterwards keeps cursor personal
    # there and leaves web's promotion as it is.
    from apm_cli.install.overlay_state import read_saved_choice

    bob, web, api = _personal_cursor(TeamWorld(tmp_path))
    _adopt(web)

    web_receipt = [p for p in _receipt(bob) if p.startswith("web/")]
    assert web_receipt == [], web_receipt
    assert _lock(web).count(".agents/skills/web-kit") >= 1, _lock(web)
    assert (bob.project / "web" / ".agents" / "skills" / "web-kit" / "SKILL.md").is_file()
    again = api.apm("targets", "add", "cursor", "--local")
    assert again.returncode == 0, _args(api, again)
    assert "cursor" in (read_saved_choice(api.project) or ()), _args(api, again)
    assert "cursor" not in (read_saved_choice(web.project) or ()), _args(api, again)
    installed = api.apm("install")
    assert installed.returncode == 0, _args(api, installed)
    assert [p for p in _receipt(bob) if p.startswith("api/")], _receipt(bob)
    assert [p for p in _receipt(bob) if p.startswith("web/")] == [], _receipt(bob)


def test_a_later_adoption_in_the_sibling_converges_as_in_the_first(tmp_path: Path) -> None:
    # #6867: api's team adopts cursor after web's did; api's copies become its team's the
    # same way, and no project keeps cursor as personal.
    from apm_cli.install.overlay_state import read_saved_choice

    bob, web, api = _personal_cursor(TeamWorld(tmp_path))
    _adopt(web)
    _adopt(api)

    assert _receipt(bob) == {}, _receipt(bob)
    for dev, name in ((web, "web"), (api, "api")):
        assert "cursor" not in (read_saved_choice(dev.project) or ()), name
        assert f".agents/skills/{name}-kit" in _lock(dev), (name, _lock(dev))
        assert (dev.project / ".agents" / "skills" / f"{name}-kit" / "SKILL.md").is_file()
    converged = api.apm("install")
    assert converged.returncode == 0, _args(api, converged)
    assert "Removed" not in converged.stdout, _args(api, converged)


def test_a_single_project_clone_promotes_as_before(tmp_path: Path) -> None:
    # #6867 control: with one project the promotion takes cursor out of its saved choice,
    # as before; an overlay state written before the per-project list reads unchanged.
    from apm_cli.install.overlay_state import read_saved_choice

    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/kit/SKILL.md", _SKILL.format(name="kit"))
    ana.write(
        "apm.yml",
        "name: one\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("one project")
    bob = world.dev("bob", harness="claude")
    assert bob.apm("targets", "add", "cursor", "--local").returncode == 0
    assert bob.apm("install").returncode == 0
    # An overlay state written before the per-project list reads as it did, unwritten.
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text("utf-8"))
    data.pop("team_held", None)
    state.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    before = state.read_bytes()
    assert read_saved_choice(bob.project) == tuple(dict.fromkeys(data["choice"]))
    assert "cursor" in data["choice"] and state.read_bytes() == before

    _adopt(bob)

    assert "cursor" not in (read_saved_choice(bob.project) or ())
    assert _receipt(bob) == {}, _receipt(bob)
    assert ".agents/skills/kit" in _lock(bob), _lock(bob)
