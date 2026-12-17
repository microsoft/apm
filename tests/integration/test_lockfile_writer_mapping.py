"""Component proofs for the lockfile write authority's closed writer set (#4086).

Runs every real lock-writing command in process and records which writer it
declared, whether it opened a write scope (its first staged lockfile write),
and how many times it persisted ``apm.lock.yaml``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.deps.lockfile_write_authority import (
    LockfileWriter,
    LockfileWriterObservation,
    observe_lockfile_writers,
)
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackage, LocalPackageFactory
from tests.utils.lockfile_write_counter import (
    INOTIFY_AVAILABLE,
    LockfileWriteCounter,
    count_lockfile_writes,
)

pytestmark = [pytest.mark.integration, pytest.mark.component, pytest.mark.promise("P-INV-I1")]

_LOCKFILE = "apm.lock.yaml"
_SERVER = {
    "name": "mapping-server",
    "registry": False,
    "transport": "stdio",
    "command": "python",
    "args": ["-m", "mapping_server"],
}
_LSP = {
    "name": "mapping-language",
    "command": "inert-language-server",
    "extensionToLanguage": {".fixture": "fixture"},
}
_SKILL = "---\nname: mapping-skill\ndescription: Writer mapping fixture\n---\n# Skill\n"
_HTTP_MCP = ("--transport", "http", "--url", "https://mcp.example.invalid/mcp")
_NO_POLICY = ("--no-policy", "--trust-transitive-mcp")


@pytest.fixture
def recorder() -> Iterator[LockfileWriterObservation]:
    """Declared writers and opened write scopes, from the authority's public seam (#4473).

    Persisted writes are observed on disk by ``_lock_writes``.
    """
    with observe_lockfile_writers() as observation:
        yield observation


@contextmanager
def _lock_writes(root: Path) -> Iterator[LockfileWriteCounter | None]:
    """Count persisted lockfile writes under *root* where inotify can (Linux)."""
    if not INOTIFY_AVAILABLE:
        yield None
        return
    with count_lockfile_writes(root) as counter:
        yield counter


def _persisted(writes: LockfileWriteCounter | None) -> int | None:
    """Atomic lockfile publications seen; an in-place write fails outright."""
    if writes is None:
        return None
    assert writes.in_place_writes == 0, writes.events
    return writes.writes


@dataclass(frozen=True)
class _World:
    environment: dict[str, str]
    packages: LocalPackageFactory
    leaf: LocalPackage
    project: LocalPackage
    consumer: LocalPackage


def _world(root: Path) -> _World:
    isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
    packages = LocalPackageFactory(isolated.work_root)
    leaf = packages.create("mapping-leaf", targets=("copilot",), mcp_dependencies=(_SERVER,))
    packages.add_skill(leaf, "mapping-skill", _SKILL)
    project = packages.create(
        "mapping-project", targets=("copilot", "claude"), lsp_dependencies=(_LSP,)
    )
    dependencies = LocalPackageFactory(project.root / "packages")
    dependency = dependencies.create("mapping-dep", mcp_dependencies=(_SERVER,))
    dependencies.add_skill(dependency, "mapping-skill", _SKILL)
    packages.replace_apm_dependencies(
        project, ({"path": "./packages/mapping-dep", "alias": dependency.name},)
    )
    consumer = packages.create("mapping-consumer", targets=("copilot",))
    return _World(isolated.subprocess_env(), packages, leaf, project, consumer)


def _invoke(root: Path, environment: dict[str, str], *args: str) -> int:
    previous = Path.cwd()
    os.chdir(root)
    try:
        result = CliRunner().invoke(cli, list(args), env=environment, catch_exceptions=False)
    finally:
        os.chdir(previous)
    return result.exit_code


def _ok(root: Path, environment: dict[str, str], *args: str) -> None:
    assert _invoke(root, environment, *args) == 0, args


def _bundle(world: _World) -> Path:
    _ok(world.leaf.root, world.environment, "install", *_NO_POLICY)
    _ok(world.leaf.root, world.environment, "pack", "-o", "dist")
    (bundle,) = (world.leaf.root / "dist").iterdir()
    return bundle


def _apm_bundle(world: _World) -> Path:
    """An APM-format bundle, the input ``apm unpack`` reads."""
    _ok(world.leaf.root, world.environment, "pack", "--format", "apm", "-o", "dist-apm")
    (bundle,) = (world.leaf.root / "dist-apm").iterdir()
    return bundle


def _writer_steps(
    world: _World, bundle: Path, apm_bundle: Path
) -> list[tuple[tuple[str, ...], Path, LockfileWriter]]:
    root = world.project.root
    # init --discover --apply pins a consented skill folder in place (#6550).
    adopt = world.consumer.root.parent / "mapping-adopt"
    (adopt / ".claude" / "skills" / "mapping-adopt").mkdir(parents=True)
    skill = _SKILL.replace("mapping-skill", "mapping-adopt")
    (adopt / ".claude" / "skills" / "mapping-adopt" / "SKILL.md").write_text(skill, "utf-8")
    return [
        (("install", *_NO_POLICY), root, LockfileWriter.INSTALL),
        (("lock", "--no-policy"), root, LockfileWriter.LOCK),
        (("install", "--mcp", "direct-api", *_HTTP_MCP), root, LockfileWriter.INSTALL_MCP),
        (("mcp", "install", "alias-api", *_HTTP_MCP), root, LockfileWriter.INSTALL_MCP),
        (("deps", "update"), root, LockfileWriter.UPDATE),
        (("update", "--yes"), root, LockfileWriter.UPDATE),
        (("compile",), root, LockfileWriter.COMPILE),
        (("uninstall", "./packages/mapping-dep"), root, LockfileWriter.UNINSTALL),
        (("prune",), root, LockfileWriter.PRUNE),
        (
            ("install", str(bundle), "--no-policy"),
            world.consumer.root,
            LockfileWriter.INSTALL_BUNDLE,
        ),
        (("unpack", str(apm_bundle), "--force"), world.consumer.root, LockfileWriter.UNPACK),
        (("init", "--discover", "--apply", "--yes"), adopt, LockfileWriter.INIT),
        # Removing the last team target migrates to the empty team (req-mf-030 (d)).
        (("targets", "remove", "copilot"), world.consumer.root, LockfileWriter.TARGETS),
    ]


def test_each_lock_writing_command_maps_to_its_registered_writer(
    tmp_path: Path, recorder: LockfileWriterObservation
) -> None:
    world = _world(tmp_path / "mapping")
    steps = _writer_steps(world, _bundle(world), _apm_bundle(world))

    for args, cwd, writer in steps:
        recorder.clear()
        with _lock_writes(cwd) as writes:
            _ok(cwd, world.environment, *args)
        assert (cwd / _LOCKFILE).is_file(), args
        assert recorder.declared == [writer], (args, recorder.declared)
        assert _persisted(writes) in (None, 0, 1), (args, writes)

    assert set(LockfileWriter) == {writer for _args, _cwd, writer in steps}


def test_install_with_mcp_and_lsp_persists_the_lockfile_once(
    tmp_path: Path, recorder: LockfileWriterObservation
) -> None:
    world = _world(tmp_path / "services")
    root = world.project.root

    with _lock_writes(root) as writes:
        _ok(root, world.environment, "install", *_NO_POLICY)

    lock = yaml.safe_load((root / _LOCKFILE).read_text(encoding="utf-8"))
    assert lock.get("mcp_servers") and lock.get("lsp_servers"), lock
    assert recorder.opened == [LockfileWriter.INSTALL]
    assert _persisted(writes) in (None, 1), writes


def test_newer_generator_lockfile_runs_through_every_writer_scope(
    tmp_path: Path, recorder: LockfileWriterObservation
) -> None:
    """A newer-stamped lock in a readable format blocks no writer (#5549).

    Each command exits 0 through its registered writer and persists at most
    once; a write stamps the running APM. The warning is one per process, so
    in-process runs cannot each show it: the installed-CLI tests pin it.
    """
    world = _world(tmp_path / "newer")
    bundle = _bundle(world)
    apm_bundle = _apm_bundle(world)
    _ok(world.project.root, world.environment, "install", *_NO_POLICY)
    world.packages.set_targets(world.project, ("copilot",))

    for args, cwd, writer in _writer_steps(world, bundle, apm_bundle):
        # A write stamps the running APM, so each writer meets a fresh newer stamp.
        path = cwd / _LOCKFILE
        lock = load_yaml(path) if path.exists() else {"lockfile_version": "1", "dependencies": []}
        lock["apm_version"] = "99.0.0"
        dump_yaml(lock, path)
        stamped = path.read_bytes()
        recorder.clear()
        with _lock_writes(cwd) as writes:
            _ok(cwd, world.environment, *args)
        assert recorder.declared == [writer], (args, recorder.declared)
        assert _persisted(writes) in (None, 0, 1), (writer, writes)
        # Durable state: untouched, or rewritten with the running APM's stamp.
        assert path.read_bytes() == stamped or load_yaml(path)["apm_version"] != "99.0.0", writer
