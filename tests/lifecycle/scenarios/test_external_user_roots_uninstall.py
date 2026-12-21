"""uninstall -g removes what install -g deployed under a user root outside HOME (#7545).

PROMISE: P-INV-I1 -- for every user-root variable a target honours, with the root
outside ``$HOME``, ``apm uninstall -g <package>`` removes exactly the files
``apm install -g <package>`` deployed there (hook config entries, sidecar, scripts,
skills) and the package's lock entry, leaving files beside them byte-equal; a repeat
changes nothing; ``apm install -g --frozen`` (also under ``CI=true``) and
``apm audit --ci`` then agree (source: #7545 record v2). A lock row naming a file
APM never deploys under that root is still refused.
CELL: OP=install,uninstall,audit SCOPE=user SRC=local PRIM=hook+skill+agent
ROOT={each USER_ROOT_VARIABLES variable outside HOME}, inside control
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.integration.user_root_paths import USER_ROOT_VARIABLES
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.lifecycle import driver, law_c
from tests.lifecycle.scenarios.test_external_user_roots_audit import _outside, _package, _said
from tests.lifecycle.scenarios.test_user_scope import _user_policy_on
from tests.lifecycle.world import World, use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(os.name == "nt", reason="POSIX user roots"),
    pytest.mark.promise("P-INV-I1", "P-INV-I3", "P-INV-I7"),
]

_USER_FILE = "my-notes.txt"


def _manifest(world: World, package: Path, target: str) -> None:
    """A user manifest naming the target and approving the package's hooks, no dependency."""
    (world.apm_home / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: [{target}]\n"
        f"executables:\n  allow:\n    {package}: {{hooks: true}}\n",
        encoding="ascii",
    )


def _root(world: World, target: str, where: str) -> Path:
    if where == "outside":
        return _outside(world, target, target)
    variable = USER_ROOT_VARIABLES[target]
    root = world.home / variable.default_dir
    root.mkdir(parents=True, exist_ok=True)
    world.env.pop(variable.env_var, None)
    return root


def _locked(world: World) -> set[str]:
    lock = load_yaml(world.apm_home / "apm.lock.yaml") or {}
    return {str(dependency.get("name")) for dependency in lock.get("dependencies") or []}


_CELLS = [(target, "outside") for target in sorted(USER_ROOT_VARIABLES)] + [("codex", "inside")]


@pytest.mark.parametrize(("target", "where"), _CELLS, ids=["-".join(cell) for cell in _CELLS])
def test_uninstall_removes_what_install_deployed_under_a_user_root(
    lifecycle_world: World, target: str, where: str
) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    package = _package(world)
    root = _root(world, target, where)
    root.mkdir(parents=True, exist_ok=True)  # an XDG root names a subfolder
    (root / _USER_FILE).write_text("mine\n", encoding="ascii")
    _manifest(world, package, target)
    roots = {"root": root}
    before = law_c.capture(roots)

    installed = driver.run(world, ("install", str(package)), scope="user")
    assert installed.returncode == 0, _said(installed)
    assert law_c.capture(roots) != before, _said(installed)
    assert "p-hooked" in _locked(world), _said(installed)
    removed = driver.run(world, ("uninstall", str(package)), scope="user")

    said = _said(removed)
    assert removed.returncode == 0, said
    assert said.isascii(), said
    assert "does not manage" not in said, said
    assert law_c.capture(roots) == before, said  # exactly the deployed files are gone
    assert (root / _USER_FILE).read_text(encoding="ascii") == "mine\n"
    assert "p-hooked" not in _locked(world), said
    left = [p for p in world.home.rglob("*p-hooked*") if "apm_modules" not in p.parts]
    assert not left, left

    everything = {"home": world.home, "root": root}
    settled = law_c.capture(everything)
    again = driver.run(world, ("uninstall", str(package)), scope="user")
    assert "no changes were made" in _said(again), _said(again)
    assert law_c.capture(everything) == settled, _said(again)
    saved = dict(world.env)
    world.env["CI"] = "true"
    try:
        frozen = driver.run(world, ("install", "--frozen"), scope="user")
    finally:
        world.env.clear()
        world.env.update(saved)
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert frozen.returncode == 0, _said(frozen)
    assert audited.returncode == frozen.returncode, _said(audited)
    assert law_c.capture(everything) == settled, _said(frozen)


def test_a_lock_row_apm_never_deploys_under_a_user_root_is_still_refused(
    lifecycle_world: World,
) -> None:
    """Negative control: the relocated hook scripts folder is contained, nothing wider.
    A row naming a file beside it (not a hook script) still stops uninstall, and the
    stop changes no byte."""
    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    package = _package(world)
    root = _root(world, "codex", "outside")
    stray = root / "notes" / "stray.md"
    stray.parent.mkdir()
    stray.write_text("not APM's\n", encoding="ascii")
    _manifest(world, package, "codex")
    installed = driver.run(world, ("install", str(package)), scope="user")
    assert installed.returncode == 0, _said(installed)
    lock_path = world.apm_home / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    (entry,) = [d for d in lock["dependencies"] if d.get("name") == "p-hooked"]
    entry["deployed_files"] = [*entry.get("deployed_files", []), str(stray)]
    dump_yaml(lock, lock_path)
    everything = {"home": world.home, "root": root}
    before = law_c.capture(everything)

    refused = driver.run(world, ("uninstall", str(package)), scope="user")

    said = _said(refused)
    assert refused.returncode == 1, said
    assert "does not manage" in said and str(stray) in said, said
    assert law_c.capture(everything) == before, said
    assert stray.read_text(encoding="ascii") == "not APM's\n"
