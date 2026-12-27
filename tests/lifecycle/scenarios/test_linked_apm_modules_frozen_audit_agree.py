"""--frozen and apm audit --ci agree when apm_modules is a link (#7506).

PROMISE: P-INV-I3 -- ``apm install --frozen`` and ``apm audit --ci`` give the same
verdict, with the same remedy, on the same project state. Here ``apm_modules`` is a
symbolic link, made before or after the install. A skill whose links leave its folder
is rendered through the link's real location; the audit replay renders it the same
way. On a true difference both name the same files, and the printed remedy, run as
printed, converges (source: #7506 record; tests/lifecycle/law_c.py).
CELL: OP=install|audit SCOPE=project FROZEN=on SRC=local PRIM=skill TGT=copilot+claude
LINK=apm_modules in {before-install, after-install} x {inside, outside the project}, plain

Outside the project, ``audit --ci`` also fails its AGENTS.md check, because the compile
refuses the link (#7508, its own issue). So the agreement is judged on the audit's
drift check verdict; inside the project and plain, the whole ``audit --ci`` exit code
agrees too.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world import World, use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I3", "P-INV-I2", "P-INV-I7"),
]

_SKILLS = (".agents/skills/p-linked/SKILL.md", ".claude/skills/p-linked/SKILL.md")
_LISTED = re.compile(r"^\s*- (\S+): expected sha256:", re.MULTILINE)


def _said(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _package(world: World) -> Path:
    root = world.root / "p-linked"
    skill = root / ".apm" / "skills" / "p-linked" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: p-linked\ndescription: Links out.\n---\n\n"
        "Read [the guide](../../../docs/guide.md) first.\n",
        encoding="ascii",
    )
    (root / "docs").mkdir()
    (root / "docs" / "guide.md").write_text("# Guide\n", encoding="ascii")
    (root / "apm.yml").write_text("name: p-linked\nversion: 1.0.0\n", encoding="ascii")
    return root


def _link_apm_modules(world: World, where: str) -> None:
    """Move apm_modules into a store folder (in the project or beside it), link it back."""
    base = world.project / ".vendor" if where == "inside" else world.root / "elsewhere"
    store = base / "apm_modules"
    base.mkdir(exist_ok=True)
    modules = world.project / "apm_modules"
    if modules.exists():
        shutil.move(str(modules), store)
    else:
        store.mkdir()
    modules.symlink_to(store, target_is_directory=True)


def _audit(world: World) -> tuple[bool, str, int]:
    """``(drift check passed, what audit said, exit code)`` of ``apm audit --ci``."""
    result = driver.run(world, ("audit", "--ci", "-f", "json", "--no-fail-fast"))
    report = json.loads(result.stdout)
    (drift,) = [check for check in report["checks"] if check["name"] == "drift"]
    return drift["passed"], json.dumps(drift), result.returncode


def _deployed(world: World) -> dict[str, bytes]:
    return {rel: (world.project / rel).read_bytes() for rel in _SKILLS}


_SHAPES = [
    (link, where) for link in ("before-install", "after-install") for where in ("inside", "outside")
] + [("plain", "inside")]


@pytest.mark.parametrize(("link", "where"), _SHAPES, ids=["-".join(shape) for shape in _SHAPES])
def test_frozen_and_audit_agree_on_a_linked_apm_modules(
    lifecycle_world: World, link: str, where: str
) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    package = _package(world)
    (world.project / "apm.yml").write_text(
        f"name: proj\nversion: 1.0.0\ntargets: [copilot, claude]\n"
        f"dependencies:\n  apm:\n    - {package}\n",
        encoding="ascii",
    )
    whole = link == "plain" or where == "inside"  # no #7508 compile refusal here
    if link == "before-install":
        _link_apm_modules(world, where)
    installed = driver.run(world, ("install",))
    assert installed.returncode == 0, _said(installed)
    if link == "after-install":
        _link_apm_modules(world, where)
    before = _deployed(world)

    frozen = driver.run(world, ("install", "--frozen"))
    clean, said, code = _audit(world)

    assert (frozen.returncode == 0) is clean, (_said(frozen), said)  # I3 on drift
    assert not whole or code == frozen.returncode, (_said(frozen), said)
    assert _deployed(world) == before, _said(frozen)
    if frozen.returncode == 1:
        listed = _LISTED.findall(f"{frozen.stdout}\n{frozen.stderr}")
        assert sorted(listed) == sorted(_SKILLS), _said(frozen)
        assert all(rel in said for rel in listed), said
        (tip,) = re.findall(r"move the listed files aside, then run '(apm [^']+)'", _said(frozen))
        for rel in listed:  # the remedy, as printed
            (world.project / rel).rename(world.project / f"{rel}.aside")
        repaired = driver.run(world, tuple(tip.split()[1:]))
        assert repaired.returncode == 0, _said(repaired)
    assert driver.run(world, ("install", "--frozen")).returncode == 0
    clean, said, code = _audit(world)
    assert clean and (code == 0 or not whole), said
    converged = _deployed(world)
    again = driver.run(world, ("install",))
    assert again.returncode == 0, _said(again)
    assert _deployed(world) == converged, _said(again)  # I2

    # Negative control: a real edit is drift to both, under every link shape.
    edited = world.project / _SKILLS[0]
    edited.write_text(edited.read_text(encoding="ascii") + "My own note.\n", encoding="ascii")
    refused = driver.run(world, ("install", "--frozen"))
    clean, said, code = _audit(world)
    assert refused.returncode == code == 1 and not clean, (_said(refused), said)
    assert _SKILLS[0] in _said(refused) and _SKILLS[0] in said, said


def test_a_looping_apm_modules_still_renders_the_audit_report(lifecycle_world: World) -> None:
    """The replay's real-location lookup (#7506) never aborts audit: with apm_modules a
    symlink loop, plain ``apm audit`` exits 0, prints its report and names the loop in
    one drift warning, as before the change (I8)."""
    world = lifecycle_world
    use_policy(world, "allow")
    package = _package(world)
    (world.project / "apm.yml").write_text(
        f"name: proj\nversion: 1.0.0\ntargets: [copilot, claude]\n"
        f"dependencies:\n  apm:\n    - {package}\n",
        encoding="ascii",
    )
    installed = driver.run(world, ("install",))
    assert installed.returncode == 0, _said(installed)
    modules = world.project / "apm_modules"
    shutil.rmtree(modules)
    modules.symlink_to(modules, target_is_directory=True)

    audited = driver.run(world, ("audit",))

    output = f"{audited.stdout}\n{audited.stderr}"
    assert audited.returncode == 0, output
    assert "Error: Symlink loop" not in output, output
    warned = [line for line in output.splitlines() if "drift check could not run" in line]
    assert warned == [
        f"[!] drift check could not run: drift replay failed: Path '{modules}' is a symlink loop"
    ], output
    assert modules.is_symlink(), output
