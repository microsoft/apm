"""Fields this APM does not know survive a lockfile rewrite (#5549)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile, installed_apm_version
from apm_cli.deps.lockfile_fields import (
    DEPENDENCY,
    DEPLOYMENT,
    TOP_LEVEL,
    registered_fields,
    unknown_lockfile_fields,
    unregistered_fields,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "req-lk-014",
        "P-COMPAT-audit-ci-refuses-unknown-fields",
        "P-COMPAT-audit-text-escapes-lockfile-keys",
        "P-COMPAT-field-registry",
        "P-COMPAT-noop-never-restamps",
        "P-COMPAT-rewrite-stamps-running-version",
        "P-COMPAT-stale-derived-fields-dropped",
        "P-COMPAT-unknown-fields-preserved",
        "P-COMPAT-vendor-keys-always-kept",
    ),
]

_FILE = ".github/instructions/x.instructions.md"
_COMMIT = "a" * 40
_LOCK = f"""\
lockfile_version: '4'
apm_version: 999.0.0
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
def lock_path(tmp_path: Path) -> Path:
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
    assert data["apm_version"] == installed_apm_version()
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
    # Nested mappings are re-emitted as parsed, so a key added inside one bumps the format.
    nested = {
        TOP_LEVEL: ("mcp_configs",),
        DEPENDENCY: ("carried_licenses", "replacement", "native_plugin"),
    }
    for section, names in nested.items():
        assert {registered_fields(section)[name] for name in names} == {"format-bound"}


def _certify(project: Path) -> None:
    from apm_cli.deps.lockfile_generator import require_certifiable_fields

    require_certifiable_fields(project, command="apm audit --ci")


@pytest.mark.parametrize(
    ("stamp", "writer"),
    [("999.0.0", "it was written by APM 999.0.0, newer than this APM"), (None, "it records")],
    ids=["newer-writer", "own-stamp"],
)
def test_audit_ci_refuses_unknown_fields_whatever_the_stamp(lock_path, monkeypatch, stamp, writer):
    """A rewrite keeps the fields under this APM's stamp; --ci still cannot vouch (D1)."""
    import click

    text = _LOCK if stamp else _LOCK.replace("999.0.0", installed_apm_version())
    lock_path.write_text(text, encoding="utf-8")
    monkeypatch.chdir(lock_path.parent)
    with pytest.raises(click.ClickException) as exc:
        _certify(lock_path.parent)
    message = exc.value.message
    assert message.startswith(f"'apm audit --ci' cannot certify apm.lock.yaml: {writer}")
    assert "dependencies[].future_dep, deployments[].future_row, future_top" in message
    assert lock_path.read_text(encoding="utf-8") == text


def test_audit_ci_certifies_vendor_keys(lock_path):
    text = _LOCK.replace("  future_dep: {enabled: true}\n", "").replace("  future_row: 2\n", "")
    lock_path.write_text(text.replace("future_top: keep\n", ""), encoding="utf-8")
    _certify(lock_path.parent)
    assert "x-vendor: v" in lock_path.read_text(encoding="utf-8")


def test_stale_deployment_fields_drop_when_the_owner_changes(lock_path):
    from dataclasses import replace

    lock = LockFile.read(lock_path)
    key, record = next(iter(lock.deployment_ledger.records.items()))
    moved = replace(record, owners=("other/repo",), active_owner="other/repo")
    lock.deployment_ledger = type(lock.deployment_ledger)(records={key: moved})
    lock.write(lock_path)
    assert "future_row" not in lock_path.read_text(encoding="utf-8")


def test_non_string_unknown_keys_are_kept_and_named(lock_path):
    lock_path.write_text(_LOCK + "7: seven\n", encoding="utf-8")
    lock = LockFile.read(lock_path)
    assert "7" in unknown_lockfile_fields(lock)
    lock.mcp_servers = ["added"]
    lock.write(lock_path)
    assert "7: seven" in lock_path.read_text(encoding="utf-8")


def test_unknown_deployment_kind_still_fails_closed(lock_path):
    from apm_cli.deps.lockfile import LockfileFormatError

    lock_path.write_text(_LOCK.replace("kind: project-relative", "kind: future"), encoding="utf-8")
    with pytest.raises((LockfileFormatError, ValueError)):
        LockFile.read(lock_path)


def test_rebuilt_lock_without_unknown_fields_is_semantically_unchanged(lock_path):
    """Install's pre-write comparison must not restamp a no-op (promise 7)."""
    rebuilt, moved = _rebuilt(), _rebuilt(commit="d" * 40)
    for lock in (rebuilt, moved):
        lock.to_yaml()  # builds the deployment records, as install does before comparing
    assert rebuilt.is_semantically_equivalent(LockFile.read(lock_path))
    assert not moved.is_semantically_equivalent(LockFile.read(lock_path))


@pytest.mark.parametrize(
    ("stamp", "predates"), [(None, True), ("", True), (1.0, False), ("0.36.9", True)]
)
def test_unverifiable_stamp_never_vouches_for_legacy_hashes(stamp, predates):
    from apm_cli.core.legacy_lock_evidence import _predates_receipt_evidence

    assert _predates_receipt_evidence(stamp) is predates


def _vendor_rows() -> str:
    return _LOCK.replace("  future_dep: {enabled: true}\n", "  x-dep: xd\n").replace(
        "  future_row: 2\n", "  x-deploy: xr\n"
    )


def test_per_entry_vendor_keys_are_certifiable(lock_path):
    """req-lk-014: x- keys are vendor extensions at every level, never D1 unknowns."""
    lock_path.write_text(_vendor_rows().replace("future_top: keep\n", ""), encoding="utf-8")
    assert unknown_lockfile_fields(LockFile.read(lock_path)) == []
    _certify(lock_path.parent)
    assert "x-dep: xd" in lock_path.read_text(encoding="utf-8")


def test_stale_rows_drop_unknown_fields_but_keep_vendor_keys(lock_path):
    text = _vendor_rows().replace("  x-dep: xd\n", "  x-dep: xd\n  future_dep: 1\n")
    lock_path.write_text(text.replace("  x-deploy: xr\n", "  x-deploy: xr\n  future_row: 2\n"))
    _rebuilt(commit="d" * 40, content="e").write(lock_path)
    data = _data(lock_path)
    assert data["dependencies"][0]["x-dep"] == "xd"
    assert "future_dep" not in data["dependencies"][0]
    assert data["deployments"][0]["x-deploy"] == "xr"
    assert "future_row" not in data["deployments"][0]


def test_audit_ci_escapes_hostile_unknown_keys(lock_path, capsys):
    """A key a hostile lockfile names cannot inject a line or a workflow command (#5549 s7)."""
    import click

    hostile = '"future\\n::error file=x::owned\\e[31m": 1\n"::warning::y": 2\n'
    lock_path.write_text(_LOCK + hostile, encoding="utf-8")
    with pytest.raises(click.ClickException) as exc:
        _certify(lock_path.parent)
    exc.value.show()
    rendered = capsys.readouterr()
    for text in (exc.value.message, rendered.out + rendered.err):
        assert "\x1b" not in text
        assert not [line for line in text.splitlines() if line.lstrip().startswith("::")], text
    assert "future?::error file=x::owned?[31m" in exc.value.message
