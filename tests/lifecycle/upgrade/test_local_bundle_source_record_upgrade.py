"""Upgrade both ways for the local-bundle record's source path (#7243, #7261).

The release candidate records where a bundle that ships executables was installed
from in ``apm_modules/.local-bundle-pending.json``, an internal record: ``source``,
the resolved path as 1.0.1 writes it, and ``source_typed``, the path as typed;
``apm.yml`` and ``apm.lock.yaml`` are unchanged.

* 1.0.0 reads a record the candidate wrote: its ``apm uninstall <B>`` and
  ``apm approve --pending`` work as before.
* The candidate reads a record 1.0.0 wrote (no source): ``apm uninstall <A>`` of the
  replaced path is refused by content key and names the installed bundle, changing
  nothing; the printed ``apm uninstall nb-inst`` then removes B's hooks.
* The candidate reads a record 1.0.1 wrote (``source`` resolved, no ``source_typed``):
  read-only commands leave it byte-same, ``apm uninstall <A>`` names B by its resolved
  path, and a deny by B's path, an approve by its key and the printed
  ``apm install <bundle>`` round-trip B's hooks.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.lifecycle.scenarios.test_uninstall_replaced_local_bundle import _key, _twin
from tests.lifecycle.upgrade.lane import candidate_engine, producer_engine
from tests.lifecycle.world.builder import WORLD_COLUMNS
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
    pytest.mark.skipif(os.name == "nt", reason="the twin bundles ship a POSIX hook script"),
]

PREVIOUS = "1.0.0"
RESOLVED_ONLY = "1.0.1"  # recorded ``source`` as the resolved path, nothing typed
_RECORD = Path("apm_modules") / ".local-bundle-pending.json"
_HOOKS = Path(".github") / "hooks"


def _setup(tmp_path: Path):
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env(overrides={"COLUMNS": str(WORLD_COLUMNS)})
    maker = SimpleNamespace(root=isolated.work_root, env=env)
    a, b = _twin(maker, "a"), _twin(maker, "b")
    project = isolated.work_root / "consumer"
    project.mkdir()
    manifest = {
        "name": "consumer",
        "version": "1.0.0",
        "targets": ["copilot"],
        "executables": {"allow": {_key(a): {"hooks": True}, _key(b): {"hooks": True}}},
    }
    dump_yaml(manifest, project / "apm.yml")
    typed = (os.path.relpath(a, project), os.path.relpath(b, project))
    return env, project, typed


def _run(engine, env, project: Path, *args: str, rc: int = 0) -> str:
    result = ApmLifecycleRunner(engine.command, timeout_seconds=300).run(args, cwd=project, env=env)
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == rc, f"{engine.label}: apm {' '.join(args)}\n{output}"
    return output


def _state(project: Path) -> dict[str, bytes]:
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def test_1_0_0_reads_a_record_that_names_the_bundle_source(tmp_path: Path) -> None:
    env, project, (typed_a, typed_b) = _setup(tmp_path)
    candidate, previous = candidate_engine(), producer_engine(PREVIOUS)
    _run(candidate, env, project, "install", typed_a)
    _run(candidate, env, project, "install", typed_b)
    entry = json.loads((project / _RECORD).read_text(encoding="utf-8"))["bundles"]["nb-inst"]
    assert entry["source"] == os.path.realpath(project / typed_b), entry
    assert entry["source_typed"] == typed_b, entry

    _run(previous, env, project, "approve", "--pending")
    removed = _run(previous, env, project, "uninstall", typed_b)

    assert "Removed hooks from local bundle 'nb-inst'" in removed, removed
    assert not (project / _HOOKS).exists()


def test_the_candidate_reads_a_1_0_0_record_without_a_source(tmp_path: Path) -> None:
    env, project, (typed_a, typed_b) = _setup(tmp_path)
    candidate, previous = candidate_engine(), producer_engine(PREVIOUS)
    _run(previous, env, project, "install", typed_a)
    _run(previous, env, project, "install", typed_b)
    entry = json.loads((project / _RECORD).read_text(encoding="utf-8"))["bundles"]["nb-inst"]
    assert "source" not in entry, entry
    before = _state(project)

    refused = _run(candidate, env, project, "uninstall", typed_a, rc=1)

    assert (
        f"'{typed_a}' is no longer installed: local bundle 'nb-inst' now holds a different "
        "bundle; no changes were made. Run 'apm uninstall nb-inst' to uninstall the bundle "
        "installed as 'nb-inst' instead." in refused
    ), refused
    assert _state(project) == before
    assert typed_b not in refused
    # The printed hint, executed.
    removed = _run(candidate, env, project, "uninstall", "nb-inst")
    assert "Removed hooks from local bundle 'nb-inst'" in removed, removed
    assert not (project / _HOOKS).exists()


def test_the_candidate_reads_a_1_0_1_record_with_only_the_resolved_source(
    tmp_path: Path,
) -> None:
    env, project, (typed_a, typed_b) = _setup(tmp_path)
    candidate, producer = candidate_engine(), producer_engine(RESOLVED_ONLY)
    _run(producer, env, project, "install", typed_a)
    _run(producer, env, project, "install", typed_b)
    record = project / _RECORD
    entry = json.loads(record.read_text(encoding="utf-8"))["bundles"]["nb-inst"]
    resolved_b = os.path.realpath(project / typed_b)
    assert entry["source"] == resolved_b and "source_typed" not in entry, entry
    written = record.read_bytes()

    for read_only in (("approve", "--list"), ("approve", "--pending"), ("list",)):
        _run(candidate, env, project, *read_only)
        assert record.read_bytes() == written, read_only
    before = _state(project)
    refused = _run(candidate, env, project, "uninstall", typed_a, rc=1)

    assert (
        f"'{typed_a}' is no longer installed: local bundle 'nb-inst' now holds the bundle "
        f"installed from {resolved_b}; no changes were made. Run 'apm uninstall nb-inst' "
        f"to uninstall the bundle installed as 'nb-inst' (from {resolved_b}) instead." in refused
    ), refused
    assert _state(project) == before
    hooks = {k: v for k, v in before.items() if k.startswith(_HOOKS.as_posix())}
    assert hooks, sorted(before)
    key_b = _key(project / typed_b)
    denied = _run(candidate, env, project, "deny", typed_b)
    assert f"Denied {key_b}" in denied, denied
    _run(candidate, env, project, "install")
    assert not list((project / _HOOKS).rglob("*.json"))
    approved = _run(candidate, env, project, "approve", key_b)
    # #7393: the approve step names no template; it asks for the install command used.
    assert "Rerun the same install command you used for each bundle to deploy it." in approved, (
        approved
    )
    _run(candidate, env, project, "install", typed_b)
    after = _state(project)
    assert {k: v for k, v in after.items() if k.startswith(_HOOKS.as_posix())} == hooks
