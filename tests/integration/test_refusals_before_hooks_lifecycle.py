"""Hooks before an install refused from apm.yml (#6448).

A repository declared beside its own subdirectory package (#3699) is refused
before any bundle hook is reconciled: a bundle hook whose approval the user
revoked is still in place after the refusal. Two marketplace declarations
sharing a Git source (#6406) are refused after hook reconciliation, which then
writes nothing: on a fresh project and on one whose bundle hooks are already
reconciled. A control proves the write counter sees writes: a revoked
approval is retired before the refusal, the user's own revocation taking
effect.

Writes are counted at the operating-system boundary (an audit hook on opens
for writing, renames, removals, directory and mode changes) during an
in-process ``apm install``, on paths below the project's ``.github`` folder, where
the local bundle route deploys Copilot hooks (Claude loads a packed bundle natively).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, remote_url, write
from tests.integration.test_local_bundle_hooks_lifecycle import (
    _BASH,
    _EVENT,
    _allow,
    _copilot_entries,
    _packed_bundle,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.component,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-LAW-outcome.status_matches_state", "P-LAW-transaction.refusal_runs_no_user_script"
    ),
]

_SHARED = "review@acme and review@mirror resolve to the same Git source"
_NESTED = "test/mono and its subdirectory package test/mono/packages/x cannot both be declared"
_WRITE_EVENTS = frozenset(
    {
        "os.rename",
        "os.replace",
        "os.remove",
        "os.mkdir",
        "os.rmdir",
        "os.symlink",
        "os.link",
        "os.truncate",
        "os.chmod",
        "os.utime",
        "shutil.copyfile",
        "shutil.rmtree",
        "shutil.move",
    }
)
_COUNTING: dict = {"active": False, "writes": []}


def _record(event: str, path: object) -> None:
    if isinstance(path, (str, bytes, os.PathLike)):
        _COUNTING["writes"].append((event, os.path.abspath(os.fsdecode(path))))


def _count_writes(event: str, args: tuple) -> None:
    if not _COUNTING["active"]:
        return
    if event == "open":
        path, mode, flags = (*args, None, None, None)[:3]
        if (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
            isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)
        ):
            _record(event, path)
    elif event in _WRITE_EVENTS and args:
        _record(event, args[0])


sys.addaudithook(_count_writes)


def _install(project: Path, env: dict[str, str]) -> tuple[object, int]:
    """``apm install`` in process: ``(result, writes below the project's .github)``."""
    from apm_cli.cli import cli

    hooks_root = os.path.abspath(project / ".github") + os.sep
    cwd = os.getcwd()
    os.chdir(project)
    _COUNTING["active"], _COUNTING["writes"] = True, []
    try:
        with (
            patch.dict(os.environ, env, clear=True),
            patch("apm_cli.commands._helpers.check_for_updates", return_value=None),
        ):
            result = CliRunner().invoke(cli, ["install", "--no-policy"])
    finally:
        _COUNTING["active"] = False
        os.chdir(cwd)
    return result, sum(path.startswith(hooks_root) for _event, path in _COUNTING["writes"])


def _one_line(result) -> str:
    return " ".join((result.output or "").split())


def test_nested_declarations_refuse_before_any_hook_is_reconciled(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A reconciliation would retire the hook whose approval the user revoked; it stays."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _producer, bundle, key = _packed_bundle(world, tmp_path)
    project = world.consumer("nested", targets=("copilot",))
    _allow(project, key)
    world.apm(project, "install", str(bundle), "--no-policy")
    world.apm(project, "install", "--no-policy")
    assert _copilot_entries(project) == {_EVENT: [_BASH]}
    lock_before = (project / "apm.lock.yaml").read_bytes()
    manifest = load_yaml(project / "apm.yml")
    manifest["executables"] = {}  # the user revokes the bundle's approval
    manifest.setdefault("dependencies", {})["apm"] = ["test/mono", "test/mono/packages/x"]
    dump_yaml(manifest, project / "apm.yml")

    result, writes = _install(project, world.env)

    assert result.exit_code == 1, _one_line(result)
    assert _NESTED in _one_line(result)
    assert writes == 0
    assert _copilot_entries(project) == {_EVENT: [_BASH]}
    assert (project / "apm.lock.yaml").read_bytes() == lock_before


def _skills_source(world: MarketplacePackWorld) -> str:
    tree = world.isolated.work_root / "skills-src"
    write(tree / "packages" / "review" / "apm.yml", "name: review\nversion: 1.0.0\n")
    write(
        tree / "packages" / "review" / ".apm" / "skills" / "review" / "SKILL.md",
        "---\nname: review\ndescription: r\n---\nbody\n",
    )
    world.publish("skills", tree)
    return remote_url("skills")


def _register_shared_source(world: MarketplacePackWorld, cwd: Path, url: str) -> None:
    """Register catalogs ``acme`` and ``mirror`` that both list one Git source."""
    for name in ("acme", "mirror"):
        folder = world.isolated.work_root / f"catalog-{name}"
        folder.mkdir()
        plugin = {
            "name": "review",
            "source": {"source": "git-subdir", "url": url, "path": "packages/review"},
        }
        (folder / "marketplace.json").write_text(json.dumps({"name": name, "plugins": [plugin]}))
        world.apm(cwd, "marketplace", "add", str(folder), "--name", name)


def _declare_shared_source(consumer: Path) -> None:
    manifest = load_yaml(consumer / "apm.yml")
    manifest.setdefault("dependencies", {})["apm"] = [
        {"name": "review", "marketplace": "acme"},
        {"name": "review", "marketplace": "mirror"},
    ]
    dump_yaml(manifest, consumer / "apm.yml")


def test_shared_source_refusal_writes_no_hook(tmp_path: Path, apm_binary_path: Path) -> None:
    """(i) fresh and (ii) already-reconciled projects: hook reconciliation writes nothing.

    The control proves the counter sees writes: after the user revokes the
    bundle's approval, its hooks are retired before the refusal.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    url = _skills_source(world)
    _producer, bundle, key = _packed_bundle(world, tmp_path)
    projects = {"fresh": world.consumer("fresh", targets=("copilot",))}
    for name in ("reconciled", "revoked"):
        project = world.consumer(name, targets=("copilot",))
        _allow(project, key)
        world.apm(project, "install", str(bundle), "--no-policy")
        world.apm(project, "install", "--no-policy")
        assert _copilot_entries(project) == {_EVENT: [_BASH]}
        projects[name] = project
    _register_shared_source(world, projects["fresh"], url)
    for project in projects.values():
        _declare_shared_source(project)
    manifest = load_yaml(projects["revoked"] / "apm.yml")
    manifest["executables"] = {}  # the user revokes the bundle's approval
    dump_yaml(manifest, projects["revoked"] / "apm.yml")

    measured = {name: _install(project, world.env) for name, project in projects.items()}

    for name, (result, writes) in measured.items():
        assert result.exit_code == 1, (name, _one_line(result))
        assert _SHARED in _one_line(result), name
        assert (writes > 0) is (name == "revoked"), (name, writes)
    assert _copilot_entries(projects["reconciled"]) == {_EVENT: [_BASH]}
    assert _copilot_entries(projects["revoked"]) == {}
