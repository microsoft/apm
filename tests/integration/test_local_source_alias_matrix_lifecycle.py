"""Installed-CLI matrix: a local source reached through any alias spelling survives.

PROMISE: P-LAW-ownership.preserve_unowned -- a locked local dependency whose folder
already sits where a harness reads it (``.claude/skills/review``) deploys onto
itself; whichever spelling declares it, a target switch, an uninstall and a
prune release that folder and never delete it (source: the one canonicalization
owner, integration/protected_sources.py over utils.paths.spelling_key, #6553).
Each op is its own cell run from a fresh claude install, so every command meets
the source while its claims and receipts still exist.
CELL: OP=install(switch)|uninstall|prune SRC=local PRIM=skill SCOPE=project
TGT=claude(->copilot) ALIAS=symlink|chained-symlink|junction|nfc-nfd|absolute|
case|dotdot-reentry|dotdot-inner|trailing-slash|missing-parent

Each alias class names the same physical folder another way. The junction class
runs only on Windows; the normalization and case classes run only where the
filesystem maps both spellings to one entry (macOS, Windows), because elsewhere
the two spellings name two different folders and no alias exists to lose data
through.
"""

from __future__ import annotations

import os
import subprocess
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-INV-I7"),
]

_SOURCE = ".claude/skills/review"
_SKILL = b"---\nname: review\ndescription: Review\n---\nBody\n"


def _evidence(result: CommandResult) -> str:
    return f"command={result.command!r}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): (path.read_bytes() if path.is_file() else None)
        for path in sorted(root.rglob("*"))
    }


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, project: str) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.root = self.isolated.work_root / project
        source = self.root / _SOURCE
        (source / "resources").mkdir(parents=True)
        (source / "SKILL.md").write_bytes(_SKILL)
        (source / "resources" / "notes.txt").write_bytes(b"keep me\n")
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        self.env = self.isolated.subprocess_env()

    def manifest(self, targets: str, *paths: str) -> None:
        # No paths: the declaration is gone while the lockfile still holds it.
        dump_yaml(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": [t.strip() for t in targets.split(",")],
                "dependencies": {"apm": [{"path": p} for p in paths]},
            },
            self.root / "apm.yml",
        )

    def apm(self, *args: str) -> CommandResult:
        policy = ("--no-policy",) if args[0] == "install" else ()
        result = self.runner.run((*args, *policy), cwd=self.root, env=self.env)
        assert result.returncode == 0, _evidence(result)
        return result

    def source(self) -> dict[str, bytes | None]:
        return _tree(self.root / _SOURCE)


def _claims(world: _World) -> list[str]:
    lock = load_yaml(world.root / "apm.lock.yaml")
    return [c for row in lock.get("dependencies", []) for c in row.get("deployed_files", [])]


def _assert_kept(world: _World, result: CommandResult, original: dict) -> None:
    """The command succeeded and left the source folder byte-identical."""
    assert result.returncode == 0, _evidence(result)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == _SKILL, _evidence(result)
    assert world.source() == original, _evidence(result)
    assert f"  - {_SOURCE}/" not in result.stdout.splitlines(), _evidence(result)


def _case_insensitive(directory: Path) -> bool:
    probe = directory / "apm-case-probe"
    probe.write_bytes(b"")
    try:
        return (directory / "APM-CASE-PROBE").exists()
    finally:
        probe.unlink()


def _normalization_insensitive(directory: Path) -> bool:
    nfc = unicodedata.normalize("NFC", "probe-\u00e9")
    probe = directory / nfc
    probe.write_bytes(b"")
    try:
        return (directory / unicodedata.normalize("NFD", nfc)).exists()
    finally:
        probe.unlink()


# Each alias class: (project folder name, setup) -> the spelling apm.yml declares.
# Setup runs after the source exists and before the first install.
_Setup = Callable[["_World"], str]


def _symlink(world: _World) -> str:
    (world.root / "review").symlink_to(world.root / _SOURCE)
    return "./review"


def _chained_symlink(world: _World) -> str:
    (world.root / "hop").symlink_to(world.root / _SOURCE)
    (world.root / "review").symlink_to(world.root / "hop")
    return "./review"


def _junction(world: _World) -> str:
    link = world.root / "review"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(world.root / _SOURCE)],
        check=True,
        capture_output=True,
    )
    return "./review"


def _nfc_nfd(world: _World) -> str:
    if not _normalization_insensitive(world.root):
        pytest.skip("this filesystem keeps NFC and NFD apart: no alias to lose data through")
    # The project folder is NFC on disk; the declaration spells it in NFD.
    return unicodedata.normalize("NFD", (world.root / _SOURCE).as_posix())


def _absolute(world: _World) -> str:
    return (world.root / _SOURCE).as_posix()


def _case(world: _World) -> str:
    if not _case_insensitive(world.root):
        pytest.skip("this filesystem is case-sensitive: no alias to lose data through")
    return "./.Claude/Skills/review"


def _dotdot_reentry(world: _World) -> str:
    return f"../{world.root.name}/{_SOURCE}"


def _dotdot_inner(world: _World) -> str:
    return "./.claude/skills/../skills/review"


def _trailing_slash(world: _World) -> str:
    return f"./{_SOURCE}/"


_ALIASES: dict[str, tuple[str, _Setup]] = {
    "symlink": ("project", _symlink),
    "chained-symlink": ("project", _chained_symlink),
    "junction": ("project", _junction),
    "nfc-nfd": (unicodedata.normalize("NFC", "proj\u00e9t"), _nfc_nfd),
    "absolute": ("project", _absolute),
    "case": ("project", _case),
    "dotdot-reentry": ("project", _dotdot_reentry),
    "dotdot-inner": ("project", _dotdot_inner),
    "trailing-slash": ("project", _trailing_slash),
}
_POSIX_LINKS = {"symlink", "chained-symlink"}
_WINDOWS_ALIASES = {"junction", "case"}
# Aliases that exist only on case- or normalization-insensitive filesystems: the
# macOS lanes select platform_sensitive, so APFS exercises them at release time.
_FOLDING_ALIASES = {"nfc-nfd", "case"}
_OPS = ("switch", "uninstall", "prune")


def _alias_params() -> list:
    params = []
    for name in _ALIASES:
        marks = []
        if name in _WINDOWS_ALIASES:
            # The Windows Compatibility Gate runs these at PR time on NTFS (case-insensitive).
            marks.append(pytest.mark.windows_compat)
        if name in _FOLDING_ALIASES:
            marks.append(pytest.mark.platform_sensitive)
        if name == "junction":
            marks.append(pytest.mark.skipif(os.name != "nt", reason="junctions are Windows-only"))
        if name in _POSIX_LINKS:
            marks.append(
                pytest.mark.skipif(os.name == "nt", reason="symlinks need privilege on Windows")
            )
        params.append(pytest.param(name, id=name, marks=marks))
    return params


def _release(world: _World, op: str, spelling: str, rewrite_lock: Callable | None = None):
    """Run one releasing command straight after the claude install, so its claims and
    receipts still name the in-place source: switch to copilot, uninstall by the declared
    spelling, or prune after dropping the declaration from apm.yml."""
    if rewrite_lock:
        rewrite_lock(world)
    if op == "switch":
        world.manifest("copilot", spelling)
        return world.apm("install")
    if op == "uninstall":
        return world.apm("uninstall", spelling)
    world.manifest("claude")
    return world.apm("prune")


@pytest.mark.parametrize("op", _OPS)
@pytest.mark.parametrize("alias", _alias_params())
def test_a_source_declared_through_an_alias_survives_switch_uninstall_and_prune(
    tmp_path: Path, apm_binary_path: Path, alias: str, op: str
) -> None:
    """Install for claude (the source deploys onto itself), then run ONE releasing op on
    that fresh deployment: the source is byte-identical afterwards."""
    project, setup = _ALIASES[alias]
    world = _World(tmp_path, apm_binary_path, project)
    spelling = setup(world)
    world.manifest("claude", spelling)
    world.apm("install")
    original = world.source()
    assert original.get("SKILL.md") == _SKILL, "the source skill must exist before the op"
    claims = _claims(world)
    assert any(c.startswith(_SOURCE) for c in claims), (
        f"the claude install must claim the in-place source, or the op has nothing to release: {claims}"
    )

    _assert_kept(world, _release(world, op, spelling), original)


def _parent_package(world: _World) -> str:
    """A local package ``pkgs/a`` whose own dependency is the in-place source."""
    parent = world.root / "pkgs" / "a"
    parent.mkdir(parents=True)
    dump_yaml(
        {
            "name": "a",
            "version": "1.0.0",
            "dependencies": {"apm": [{"path": f"../../{_SOURCE}"}]},
        },
        parent / "apm.yml",
    )
    return "./pkgs/a"


def _drop_resolved_by_parent(world: _World) -> None:
    """The source's lock row names a parent the lockfile no longer holds."""
    lock_path = world.root / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    rows = [row for row in lock["dependencies"] if row.get("resolved_by")]
    assert rows, f"the source must lock as a transitive local row: {lock['dependencies']}"
    for row in rows:
        row["resolved_by"] = "./pkgs/missing"
    dump_yaml(lock, lock_path)


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX run covers the lock rewrite")
@pytest.mark.parametrize("op", _OPS)
def test_a_source_whose_locked_parent_is_missing_survives_switch_uninstall_and_prune(
    tmp_path: Path, apm_binary_path: Path, op: str
) -> None:
    """missing-parent: the source arrives transitively through ``pkgs/a``, and its lock
    row's ``resolved_by`` names a parent the lockfile does not hold, so the owner cannot
    canonicalize it and cleanup fails closed: the source survives each op.

    Today the row keeps its claims through every op (it is never retired with an
    unlocked parent), so this cell guards the outcome, not the owner: making
    protected_source() return False leaves it green. The alias cells above go red
    under that mutation for switch, uninstall and prune alike."""
    world = _World(tmp_path, apm_binary_path, "project")
    parent = _parent_package(world)
    world.manifest("claude", parent)
    world.apm("install")
    original = world.source()
    assert original.get("SKILL.md") == _SKILL
    assert any(c.startswith(_SOURCE) for c in _claims(world)), _claims(world)

    _assert_kept(world, _release(world, op, parent, _drop_resolved_by_parent), original)
