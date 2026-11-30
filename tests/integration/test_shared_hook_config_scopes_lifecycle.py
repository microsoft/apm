"""Two install scopes that share one merged hook config own their entries apart (#5595).

PROMISE: P-LAW-ownership.preserve_unowned -- a project rooted at the home
directory and user scope (``-g``) both merge hooks into
``~/.claude/settings.json``. Uninstall and prune in one scope remove only the
entries that scope's lockfile owns; the other scope's entries, its manifest and
lockfile stay byte-identical, and the shared file is never deleted while the
other scope still has entries in it (source: #5595 apm-scope:v1 record).
CELL: OP=uninstall|prune|install-orphan SRC=local PRIM=hook(merged) SCOPE=project@HOME x user
ORDER=project-first|user-first TGT=claude
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-INV-I1", "P-INV-I5"),
]

_TARGET = "claude"
_ORDERS = ("project-first", "user-first")


def _hook_package(root: Path, name: str) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    command = f"bash ./scripts/{name}.sh"
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\nexit 0\n")


class SharedWorld:
    """pkga declared by the project rooted at HOME, pkgb by user scope."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.world = ReplayWorld.create(tmp_path, apm_binary_path)
        self.home = self.world.isolated.home
        self.user_dir = self.world.isolated.config_root
        self.pkga = self.world.isolated.package_root / "pkga"
        self.pkgb = self.world.isolated.package_root / "pkgb"
        _hook_package(self.pkga, "pkga")
        _hook_package(self.pkgb, "pkgb")
        self._manifest(self.home, "home", self.pkga)
        self._manifest(self.user_dir, "user", self.pkgb)
        root = KNOWN_TARGETS[_TARGET].for_scope(user_scope=True).root_dir
        assert root == KNOWN_TARGETS[_TARGET].root_dir  # the precondition of a shared file
        self.config = self.home / root / _MERGE_HOOK_TARGETS[_TARGET].config_filename
        self.sidecar = self.config.parent / _APM_HOOKS_SIDECAR

    @staticmethod
    def _manifest(directory: Path, name: str, package: Path | None) -> None:
        dependencies = [str(package)] if package else []
        allow = {str(package): {"hooks": True}} if package else {}
        dump_yaml(
            {
                "name": name,
                "version": "1.0.0",
                "targets": [_TARGET],
                "dependencies": {"apm": dependencies},
                "executables": {"allow": allow},
            },
            directory / "apm.yml",
        )

    def drop_from_manifest(self, *, user: bool) -> None:
        if user:
            self._manifest(self.user_dir, "user", None)
        else:
            self._manifest(self.home, "home", None)

    def apm(self, *args: str):
        return self.world.apm(*args, cwd=self.home)

    def install(self, order: str) -> None:
        commands = [("install",), ("install", "-g")]
        for command in reversed(commands) if order == "user-first" else commands:
            self.apm(*command)

    def scope_state(self, *, user: bool) -> dict[str, bytes | None]:
        """Manifest and lockfile bytes of one scope."""
        directory = self.user_dir if user else self.home
        return {
            name: (directory / name).read_bytes() if (directory / name).exists() else None
            for name in ("apm.yml", "apm.lock.yaml")
        }

    def entries(self, name: str) -> list[dict]:
        """The PreToolUse entries in the shared config that run *name*'s script."""
        if not self.config.exists():
            return []
        hooks = json.loads(self.config.read_text(encoding="utf-8")).get("hooks", {})
        return [e for e in hooks.get("PreToolUse", []) if f"{name}.sh" in json.dumps(e)]

    def owned(self, name: str) -> list[dict]:
        """The sidecar ownership rows for *name*'s entries."""
        if not self.sidecar.exists():
            return []
        rows = json.loads(self.sidecar.read_text(encoding="utf-8")).get("PreToolUse", [])
        return [row for row in rows if f"{name}.sh" in json.dumps(row)]


def _assert_other_scope_kept(
    shared: SharedWorld, *, kept: str, before: dict, entries: list, owned: list, user: bool
) -> None:
    assert shared.config.is_file(), "the shared config was deleted"
    assert shared.entries(kept) == entries, "the other scope's hook entry changed"
    assert shared.owned(kept) == owned, "the other scope's ownership record changed"
    assert shared.scope_state(user=user) == before, "the other scope's manifest/lockfile changed"


@pytest.mark.parametrize("order", _ORDERS)
def test_project_uninstall_keeps_user_scope_entries(
    tmp_path: Path, apm_binary_path: Path, order: str
) -> None:
    """apm uninstall pkga at HOME removes pkga's entry; pkgb's entry, record and file stay."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install(order)
    entries, owned = shared.entries("pkgb"), shared.owned("pkgb")
    assert entries and owned and shared.entries("pkga")
    user_before = shared.scope_state(user=True)

    shared.apm("uninstall", str(shared.pkga))

    assert shared.entries("pkga") == [] and shared.owned("pkga") == []
    _assert_other_scope_kept(
        shared, kept="pkgb", before=user_before, entries=entries, owned=owned, user=True
    )
    # The kept record still lets user scope retire its own entry, and then the file goes.
    shared.apm("uninstall", "-g", str(shared.pkgb))
    assert shared.entries("pkgb") == [] and not shared.sidecar.exists()


@pytest.mark.parametrize("order", _ORDERS)
def test_user_uninstall_keeps_project_entries(
    tmp_path: Path, apm_binary_path: Path, order: str
) -> None:
    """apm uninstall -g pkgb removes pkgb's entry; the HOME project's pkga entry stays."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install(order)
    entries, owned = shared.entries("pkga"), shared.owned("pkga")
    assert entries and owned and shared.entries("pkgb")
    project_before = shared.scope_state(user=False)

    shared.apm("uninstall", "-g", str(shared.pkgb))

    assert shared.entries("pkgb") == [] and shared.owned("pkgb") == []
    _assert_other_scope_kept(
        shared, kept="pkga", before=project_before, entries=entries, owned=owned, user=False
    )


@pytest.mark.parametrize("user", [False, True], ids=["project-prune", "user-orphan-install"])
def test_removing_one_scopes_package_keeps_the_other_scope(
    tmp_path: Path, apm_binary_path: Path, user: bool
) -> None:
    """prune at HOME, or install -g after pkgb leaves the user manifest, keeps the other scope."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    gone, kept = ("pkgb", "pkga") if user else ("pkga", "pkgb")
    entries, owned = shared.entries(kept), shared.owned(kept)
    assert entries and owned and shared.entries(gone)
    other_before = shared.scope_state(user=not user)

    shared.drop_from_manifest(user=user)
    if user:
        shared.apm("install", "-g")
    else:
        shared.apm("prune")

    assert shared.entries(gone) == [] and shared.owned(gone) == []
    _assert_other_scope_kept(
        shared, kept=kept, before=other_before, entries=entries, owned=owned, user=not user
    )


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_home_project_refuses_a_linked_shared_config(tmp_path: Path, apm_binary_path: Path) -> None:
    """At a HOME-rooted project a linked shared config is refused; -g's entries stay (A2)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    real = shared.home / "dotfiles" / shared.config.name
    real.parent.mkdir()
    real.write_text("{}\n", encoding="utf-8")
    shared.config.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(real, shared.config)
    pointer = os.readlink(shared.config)
    shared.apm("install", "-g")  # user scope writes through the link (R45)
    assert "pkgb.sh" in real.read_text(encoding="utf-8")
    before, user_before = real.read_bytes(), shared.scope_state(user=True)

    result = shared.world.apm("install", cwd=shared.home, expect=None)

    assert result.returncode != 0, result.stdout + result.stderr
    assert shared.config.is_symlink() and os.readlink(shared.config) == pointer
    assert real.read_bytes() == before, "the linked shared config changed"
    assert shared.scope_state(user=True) == user_before
    assert shared.config.name in " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize("user", [False, True], ids=["project-uninstall", "user-uninstall"])
def test_unreadable_other_scope_lockfile_refuses_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, user: bool
) -> None:
    """When the other scope's lockfile is unreadable, uninstall refuses with nothing changed."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    other_lock = (shared.home if user else shared.user_dir) / "apm.lock.yaml"
    other_lock.write_text("lockfile_version: [unterminated\n", encoding="utf-8")
    hooks_dir = shared.config.parent / "hooks"
    watched = [
        shared.config,
        shared.sidecar,
        *(p for p in sorted(hooks_dir.rglob("*")) if p.is_file()),
        *(d / n for d in (shared.home, shared.user_dir) for n in ("apm.yml", "apm.lock.yaml")),
    ]
    before = {p: p.read_bytes() for p in watched}

    args = ("uninstall", "-g", str(shared.pkgb)) if user else ("uninstall", str(shared.pkga))
    result = shared.world.apm(*args, cwd=shared.home, expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0, output
    assert {p: p.read_bytes() if p.exists() else None for p in watched} == before
    assert str(other_lock) in output and "nothing was changed" in output, output
