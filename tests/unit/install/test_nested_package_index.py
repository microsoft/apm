"""The nested-package owner's rules: exact nesting, no reads, both lock vintages (#7330, #7349)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install import nested_packages
from apm_cli.policy.required_graph import LockEvidence
from apm_cli.security.trust import installed_content_matches_lock
from apm_cli.utils.content_hash import compute_package_hash

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-package-content-hash")]


def _row(path: str, **fields: object) -> LockedDependency:
    owner, repo, *rest = path.split("/")
    sub = "/".join(rest) or None
    return LockedDependency(
        repo_url=f"{owner}/{repo}",
        host="github.com",
        virtual_path=sub,
        is_virtual=sub is not None,
        content_hash=fields.pop("content_hash", "sha256:" + "1" * 64),
        **fields,
    )


def _lock(*rows: LockedDependency) -> LockFile:
    lock = LockFile()
    for row in rows:
        lock.add_dependency(row)
    return lock


def test_nesting_compares_path_segments_exactly() -> None:
    """Plugins never holds plugins/sub: on a case-sensitive disk they are two folders."""
    outer, inner = _row("acme/repo/Plugins"), _row("acme/repo/plugins/sub")
    assert nested_packages.locked_nested_dirs(_lock(outer, inner), outer) == frozenset()
    holder = _row("acme/repo/plugins")
    lock = _lock(holder, inner)
    assert nested_packages.locked_nested_dirs(lock, holder) == {"sub/"}
    assert nested_packages.lock_index(lock).outer_of(inner.get_unique_key()) == (
        holder.get_unique_key()
    )


def test_a_flat_lock_is_judged_without_touching_the_disk(monkeypatch) -> None:
    """One in-memory index per lockfile; a flat lock costs no stat, lstat or realpath."""
    lock = _lock(*(_row(f"acme/pkg{n}") for n in range(40)), _row("acme/tools/skills/x"))
    calls: list[str] = []
    for name in ("stat", "lstat", "scandir", "listdir"):
        real = getattr(os, name)
        monkeypatch.setattr(
            os, name, lambda *a, _n=name, _r=real, **k: calls.append(_n) or _r(*a, **k)
        )
    real_realpath = os.path.realpath
    monkeypatch.setattr(
        os.path, "realpath", lambda *a, **k: calls.append("realpath") or real_realpath(*a, **k)
    )

    excluded = {
        row.get_unique_key(): nested_packages.locked_nested_dirs(lock, row)
        for row in lock.dependencies.values()
    }

    assert calls == []
    assert set(excluded.values()) == {frozenset()}
    assert nested_packages.lock_index(lock) is nested_packages.lock_index(lock)


def _nested_tree(modules: Path) -> tuple[Path, str, str]:
    """An installed repository holding its own subfolder package, and both hash rules."""
    outer = modules / "acme" / "repo"
    (outer / "plugins/sub/skills/s").mkdir(parents=True)
    (outer / "apm.yml").write_text("name: repo\nversion: 1.0.0\n", encoding="utf-8")
    (outer / "plugins/sub/skills/s/SKILL.md").write_text("---\nname: s\n---\n", encoding="utf-8")
    (outer / "plugins/sub/.apm-pin").write_text('{"commit": "abc"}\n', encoding="utf-8")
    current = compute_package_hash(outer, exclude={"plugins/sub/"}, framed=True)
    before_fix = compute_package_hash(outer, exclude={"plugins/sub/.apm-pin"}, framed=True)
    assert current != before_fix
    return outer, current, before_fix


def _content_matches(modules: Path, row: LockedDependency, lock: LockFile) -> bool:
    evidence = LockEvidence(modules)
    evidence.bind(lock)
    assert evidence.installed(row)
    return evidence.content_matches(row)


def _approvable(modules: Path, row: LockedDependency, lock: LockFile) -> bool:
    return installed_content_matches_lock(row, modules / "acme" / "repo", lock)


@pytest.mark.parametrize(
    "verdict", [_content_matches, _approvable], ids=["policy-require", "approve"]
)
@pytest.mark.parametrize("vintage", ["before-1.0.1", "current"])
def test_every_verifier_accepts_both_lock_vintages_and_still_catches_a_change(
    tmp_path: Path, verdict, vintage: str
) -> None:
    """dependencies.require and apm approve read a pre-1.0.1 lock as install does (#7349)."""
    modules = tmp_path / "apm_modules"
    outer, current, before_fix = _nested_tree(modules)
    recorded = before_fix if vintage == "before-1.0.1" else current
    # A proxy archive row: content_hash is all the policy evidence has (no commit).
    row = _row("acme/repo", content_hash=recorded, registry_prefix="artifactory/github")
    inner = _row("acme/repo/plugins/sub", depth=2, resolved_by="acme/repo")
    lock = _lock(row, inner)

    assert verdict(modules, row, lock) is True

    (outer / "apm.yml").write_text("name: repo\nversion: 9.9.9\n", encoding="utf-8")
    assert verdict(modules, row, lock) is False
