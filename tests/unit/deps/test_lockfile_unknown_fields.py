"""Fields this APM does not know survive a lockfile rewrite (#5549)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps import lockfile_generator
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.deps.lockfile_fields import (
    DEPENDENCY,
    DEPLOYMENT,
    TOP_LEVEL,
    registered_fields,
    unknown_lockfile_fields,
    unregistered_fields,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("req-lk-014")]

_FILE = ".github/instructions/x.instructions.md"
_COMMIT = "a" * 40
_LOCK = f"""\
lockfile_version: '4'
apm_version: 9.0.0
dependencies:
- repo_url: owner/repo
  resolved_commit: {_COMMIT}
  deployed_files:
  - {_FILE}
  deployed_file_hashes:
    {_FILE}: sha256:{"c" * 64}
  content_hash: sha256:{"b" * 64}
  future_dep: {{enabled: true}}
deployments:
- kind: project-relative
  target: copilot
  value: {_FILE}
  runtime: null
  scope: project
  owners:
  - owner/repo
  active_owner: owner/repo
  content_hash: sha256:{"c" * 64}
  future_row: 2
future_top: keep
x-vendor: v
"""


@pytest.fixture
def lock_path(tmp_path: Path, monkeypatch) -> Path:
    from apm_cli.deps import lockfile as lockfile_module

    monkeypatch.setattr(lockfile_generator, "running_cli_version", lambda: "0.39.2")
    monkeypatch.setattr(lockfile_module, "installed_apm_version", lambda: "0.39.2")
    monkeypatch.setattr(lockfile_generator, "_warned", {"lockfile", "bundle"})
    path = tmp_path / "apm.lock.yaml"
    path.write_text(_LOCK, encoding="utf-8")
    return path


def _rebuilt(commit: str = _COMMIT, content: str = "b") -> LockFile:
    """A lock rebuilt from resolution, as install builds it: no unknown fields."""
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="owner/repo",
            resolved_commit=commit,
            content_hash=f"sha256:{content * 64}",
            deployed_files=[_FILE],
            deployed_file_hashes={_FILE: f"sha256:{content.replace('b', 'c') * 64}"},
        )
    )
    return lock


def _data(path: Path) -> dict:
    from apm_cli.utils.yaml_io import load_yaml

    return load_yaml(path)


def test_noop_rewrite_keeps_the_file_byte_identical(lock_path):
    LockFile.read(lock_path).write(lock_path)
    _rebuilt().write(lock_path)
    assert lock_path.read_text(encoding="utf-8") == _LOCK


@pytest.mark.parametrize("source", ["read", "rebuilt"])
def test_changed_rewrite_keeps_every_unknown_field(lock_path, source):
    lock = LockFile.read(lock_path) if source == "read" else _rebuilt()
    lock.mcp_servers = ["added"]
    lock.write(lock_path)
    data = _data(lock_path)
    assert data["apm_version"] == "0.39.2"
    assert data["future_top"] == "keep" and data["x-vendor"] == "v"
    assert data["dependencies"][0]["future_dep"] == {"enabled": True}
    assert data["deployments"][0]["future_row"] == 2


def test_moved_commit_drops_stale_fields_and_keeps_vendor_keys(lock_path):
    _rebuilt(commit="d" * 40, content="e").write(lock_path)
    data = _data(lock_path)
    assert "future_dep" not in data["dependencies"][0]
    assert "future_row" not in data["deployments"][0]
    assert "future_top" not in data
    assert data["x-vendor"] == "v"


def test_loaded_row_whose_commit_moved_drops_its_fields(lock_path):
    lock = LockFile.read(lock_path)
    lock.dependencies["owner/repo"].resolved_commit = "d" * 40
    lock.write(lock_path)
    data = _data(lock_path)
    assert "future_dep" not in data["dependencies"][0]
    assert "future_top" not in data
    assert data["deployments"][0]["future_row"] == 2  # its content is unchanged


def test_unknown_fields_are_named_and_vendor_keys_are_not(lock_path):
    assert unknown_lockfile_fields(LockFile.read(lock_path)) == [
        "dependencies[].future_dep",
        "deployments[].future_row",
        "future_top",
    ]


def test_registry_names_unregistered_keys():
    assert unregistered_fields(TOP_LEVEL, ["apm_version", "requires"]) == ["requires"]
    assert registered_fields(DEPENDENCY)["content_hash"] == "format-bound"
    assert registered_fields(DEPLOYMENT)["kind"] == "format-bound"
    assert registered_fields(TOP_LEVEL)["apm_version"] == "additive"


def _certify(project: Path) -> None:
    from apm_cli.deps.lockfile_generator import require_certifiable_fields

    require_certifiable_fields(project, command="apm audit --ci")


def test_audit_ci_refuses_unknown_fields_a_newer_apm_wrote(lock_path, monkeypatch):
    import click

    monkeypatch.chdir(lock_path.parent)
    with pytest.raises(click.ClickException) as exc:
        _certify(lock_path.parent)
    message = exc.value.message
    assert "written by APM 9.0.0, newer than this APM 0.39.2" in message
    assert "dependencies[].future_dep, deployments[].future_row, future_top" in message
    assert lock_path.read_text(encoding="utf-8") == _LOCK


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("apm_version: 9.0.0\n", "apm_version: 0.39.2\n"),
        ("  future_dep: {enabled: true}\n", ""),
    ],
    ids=["same-writer", "newer-writer-no-unknown-row"],
)
def test_audit_ci_certifies_what_it_knows(lock_path, old, new):
    text = _LOCK.replace(old, new)
    if old.startswith("  future_dep"):
        text = text.replace("  future_row: 2\n", "").replace("future_top: keep\n", "")
    lock_path.write_text(text, encoding="utf-8")
    _certify(lock_path.parent)


def test_unknown_deployment_kind_still_fails_closed(lock_path):
    from apm_cli.deps.lockfile import LockfileFormatError

    lock_path.write_text(_LOCK.replace("kind: project-relative", "kind: future"), encoding="utf-8")
    with pytest.raises((LockfileFormatError, ValueError)):
        LockFile.read(lock_path)
