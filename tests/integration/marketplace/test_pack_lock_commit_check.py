"""``apm pack`` compares each remote Git catalog commit with apm.lock.yaml (#5763).

Hermetic: ``git ls-remote`` and remote metadata are stubbed, the real pack
command, builder, mappers and lockfile reader run in process.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from click.testing import CliRunner

from apm_cli.commands.pack import pack_cmd
from apm_cli.marketplace import builder
from apm_cli.marketplace.ref_resolver import RemoteRef
from apm_cli.utils import git_env
from apm_cli.utils.yaml_io import dump_yaml

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-marketplace.entry_sha_matches_lock"),
    pytest.mark.promise("P-OWN-pack-catalog-lock-commit-check"),
]

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
TAG_OBJECT = "c" * 40
CATALOG = ".claude-plugin/marketplace.json"
STRICT_EXIT = 6


class _Remote:
    """Scripted ``git ls-remote`` answers keyed by repository path."""

    def __init__(self) -> None:
        self.refs: dict[str, list[RemoteRef]] = {}
        self.ref_calls: list[str] = []
        self.metadata_calls: list[str] = []

    def ls_remote(self, url: str, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        path = urlparse(url).path.strip("/").removesuffix(".git")
        self.ref_calls.append(path)
        lines = []
        for ref in self.refs.get(path, []):
            lines.append(f"{ref.sha}\t{ref.name}")
            if ref.peeled_sha:
                lines.append(f"{ref.peeled_sha}\t{ref.name}^{{}}")
        return subprocess.CompletedProcess(["git", "ls-remote"], 0, "\n".join(lines) + "\n", "")


class _Manifest:
    """A remote ``apm.yml`` response body."""

    def raise_for_status(self) -> None:
        return None

    def iter_content(self, chunk_size: int = 0):
        yield b"name: demo\nversion: 1.0.0\ndescription: Remote\n"

    def close(self) -> None:
        return None


@pytest.fixture
def remote(monkeypatch: pytest.MonkeyPatch) -> _Remote:
    state = _Remote()

    def request(session, method, url, **kwargs):
        state.metadata_calls.append(urlparse(url).path)
        return _Manifest()

    monkeypatch.setattr(git_env, "git_remote_refs", state.ls_remote)
    monkeypatch.setattr(builder, "origin_bounded_request", request)
    return state


def _manifest(root: Path, packages: list[dict[str, Any]], **extra: Any) -> None:
    config: dict[str, Any] = {
        "name": "catalog",
        "version": "1.0.0",
        "description": "Catalog",
        **extra,
        "marketplace": {
            "owner": {"name": "Acme"},
            "outputs": {"claude": {}},
            "packages": packages,
        },
    }
    dump_yaml(config, root / "apm.yml")
    plugin = root / "plugins" / "local"
    plugin.mkdir(parents=True, exist_ok=True)
    dump_yaml({"name": "local", "version": "1.0.0", "description": "Local"}, plugin / "apm.yml")


def _lock(root: Path, rows: list[dict[str, Any]], name: str = "apm.lock.yaml") -> None:
    dump_yaml(
        {
            "lockfile_version": "2",
            "generated_at": "2026-01-01T00:00:00+00:00",
            "dependencies": [{"depth": 1, **row} for row in rows],
        },
        root / name,
    )


def _pack(*args: str):
    return CliRunner().invoke(pack_cmd, ["--json", *args])


def _payload(result) -> dict[str, Any]:
    return json.loads(result.stdout)


def _entry(payload: dict[str, Any], name: str = "demo") -> dict[str, Any]:
    entries = {row["package"]: row for row in payload["lock_check"]["entries"]}
    return entries[name]


def _demo(**fields: Any) -> dict[str, Any]:
    return {"name": "demo", "source": "acme/demo", "description": "Demo", **fields}


def _catalog_sha(root: Path) -> str:
    plugin = json.loads((root / CATALOG).read_text(encoding="utf-8"))["plugins"][0]
    return plugin["source"]["sha"]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_HOST", raising=False)
    return tmp_path


def test_mismatch_warns_names_both_commits_and_still_writes(project: Path, remote: _Remote):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_B)]
    _manifest(project, [_demo(ref="v1.0.0")])
    _lock(project, [{"repo_url": "acme/demo", "resolved_commit": COMMIT_A}])

    result = _pack()

    assert result.exit_code == 0, result.output
    payload = _payload(result)
    assert payload["ok"] is True
    row = _entry(payload)
    assert row["status"] == "mismatch"
    assert (row["catalog_commit"], row["lock_commit"]) == (COMMIT_B, COMMIT_A)
    warning = next(w for w in payload["warnings"] if "demo" in w and COMMIT_A in w)
    assert COMMIT_B in warning
    assert f"ref: {COMMIT_A}" in warning
    assert "run 'apm install'" in warning
    # No default refusal and no relock: the catalog carries the resolved commit.
    assert _catalog_sha(project) == COMMIT_B
    assert "a" * 40 in (project / "apm.lock.yaml").read_text(encoding="utf-8")


def test_mismatch_text_output_uses_warning_symbol(project: Path, remote: _Remote):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_B)]
    _manifest(project, [_demo(ref="v1.0.0")])
    _lock(project, [{"repo_url": "acme/demo", "resolved_commit": COMMIT_A}])

    result = CliRunner().invoke(pack_cmd, [])

    assert result.exit_code == 0, result.output
    assert "[!]" in result.output
    assert COMMIT_A in result.output and COMMIT_B in result.output


def test_equal_pin_is_verified_without_warning(project: Path, remote: _Remote):
    _manifest(project, [_demo(ref=COMMIT_A)])
    _lock(project, [{"repo_url": "acme/demo", "resolved_commit": COMMIT_A}])

    result = _pack("--strict-lock")

    assert result.exit_code == 0, result.output
    payload = _payload(result)
    assert _entry(payload)["status"] == "verified"
    assert not [w for w in payload["warnings"] if COMMIT_A in w]


def test_annotated_tag_peels_to_locked_commit(project: Path, remote: _Remote):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", TAG_OBJECT, peeled_sha=COMMIT_A)]
    _manifest(project, [_demo(ref="v1.0.0")])
    _lock(project, [{"repo_url": "acme/demo", "resolved_commit": COMMIT_A}])

    result = _pack("--strict-lock")

    assert result.exit_code == 0, result.output
    row = _entry(_payload(result))
    assert row["status"] == "verified"
    assert row["catalog_commit"] == COMMIT_A


def test_subdirectory_identity_must_match(project: Path, remote: _Remote):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_A)]
    _manifest(project, [_demo(ref="v1.0.0", subdir="plugins/demo")])
    _lock(
        project,
        [
            {"repo_url": "acme/demo", "resolved_commit": COMMIT_B},
            {
                "repo_url": "acme/demo",
                "is_virtual": True,
                "virtual_path": "plugins/demo",
                "resolved_commit": COMMIT_A,
            },
        ],
    )

    result = _pack("--strict-lock")

    assert result.exit_code == 0, result.output
    assert _entry(_payload(result))["status"] == "verified"


def test_nested_group_repo_never_matches_a_virtual_subdirectory_row(project: Path, remote: _Remote):
    # gitlab.com/acme/tools/demo (a repository) and acme/tools + virtual_path demo
    # flatten to the same key; equal commits must still not verify.
    remote.refs["acme/tools/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_A)]
    _manifest(project, [_demo(source="https://gitlab.com/acme/tools/demo", ref="v1.0.0")])
    _lock(
        project,
        [
            {
                "repo_url": "acme/tools",
                "host": "gitlab.com",
                "is_virtual": True,
                "virtual_path": "demo",
                "resolved_commit": COMMIT_A,
            }
        ],
    )

    result = _pack()
    assert result.exit_code == 0, result.output
    assert _entry(_payload(result))["status"] == "no_lock_row"

    strict = _pack("--strict-lock")
    assert strict.exit_code == STRICT_EXIT, strict.output


def test_range_repack_from_a_to_b_warns_and_strict_keeps_old_catalog(
    project: Path, remote: _Remote
):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_A)]
    _manifest(project, [_demo(version="^1.0.0")])
    _lock(project, [{"repo_url": "acme/demo", "resolved_commit": COMMIT_A}])
    first = _pack()
    assert first.exit_code == 0, first.output
    assert _entry(_payload(first))["status"] == "verified"
    assert _catalog_sha(project) == COMMIT_A

    remote.refs["acme/demo"].append(RemoteRef("refs/tags/v1.1.0", COMMIT_B))
    strict = _pack("--strict-lock")
    assert strict.exit_code == STRICT_EXIT, strict.output
    assert _payload(strict)["ok"] is False
    assert _catalog_sha(project) == COMMIT_A

    repack = _pack()
    assert repack.exit_code == 0, repack.output
    row = _entry(_payload(repack))
    assert row["status"] == "mismatch"
    assert (row["lock_commit"], row["catalog_commit"]) == (COMMIT_A, COMMIT_B)
    assert _catalog_sha(project) == COMMIT_B


@pytest.mark.parametrize("lockfile", ["other-row", "no-lockfile"])
def test_catalog_only_listing_is_not_verified_and_fails_only_strict(
    project: Path, remote: _Remote, lockfile: str
):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_A)]
    _manifest(project, [_demo(ref="v1.0.0")])
    if lockfile == "other-row":
        _lock(project, [{"repo_url": "acme/other", "resolved_commit": COMMIT_A}])

    result = _pack()
    assert result.exit_code == 0, result.output
    payload = _payload(result)
    assert _entry(payload)["status"] == "no_lock_row"
    assert payload["lock_check"]["not_verified"] == ["demo"]

    strict = _pack("--strict-lock")
    assert strict.exit_code == STRICT_EXIT, strict.output
    errors = _payload(strict)["errors"]
    assert [e["code"] for e in errors] == ["lock_commit_unverified"]
    assert "demo" in errors[0]["message"]
    assert "run 'apm install'" in errors[0]["message"]


@pytest.mark.parametrize("duplicate", ["different-ports", "same-key"])
def test_ambiguous_rows_never_count_as_match(project: Path, remote: _Remote, duplicate: str):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_A)]
    if duplicate == "different-ports":
        _manifest(project, [_demo(source="ghe.example.com/acme/demo", ref="v1.0.0")])
        rows = [
            {
                "repo_url": "acme/demo",
                "host": "ghe.example.com",
                "port": port,
                "resolved_commit": COMMIT_A,
            }
            for port in (7999, 8443)
        ]
    else:
        # The last row matches the catalog; the reader alone would keep only it.
        _manifest(project, [_demo(ref="v1.0.0")])
        rows = [
            {"repo_url": "acme/demo", "resolved_commit": commit} for commit in (COMMIT_B, COMMIT_A)
        ]
    _lock(project, rows)

    result = _pack()
    assert result.exit_code == 0, result.output
    assert _entry(_payload(result))["status"] == "ambiguous"

    strict = _pack("--strict-lock")
    assert strict.exit_code == STRICT_EXIT, strict.output


def test_non_string_lock_commit_is_not_verified(project: Path, remote: _Remote):
    # An unquoted YAML number passes LockFile.read but is not a commit.
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_A)]
    _manifest(project, [_demo(ref="v1.0.0")])
    _lock(project, [{"repo_url": "acme/demo", "resolved_commit": 1234567}])

    result = _pack()
    assert result.exit_code == 0, result.output
    row = _entry(_payload(result))
    assert row["status"] == "no_lock_commit"
    assert row["lock_commit"] is None

    strict = _pack("--strict-lock")
    assert strict.exit_code == STRICT_EXIT, strict.output


def test_ported_default_host_matches_its_lock_row(
    project: Path, remote: _Remote, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("GITHUB_HOST", "ghe.example.com:8443")
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_A)]
    _manifest(project, [_demo(ref="v1.0.0")])
    _lock(
        project,
        [{"repo_url": "acme/demo", "host": "ghe.example.com", "resolved_commit": COMMIT_A}],
    )

    result = _pack("--strict-lock")

    assert result.exit_code == 0, result.output
    assert _entry(_payload(result))["status"] == "verified"


def test_local_and_archive_only_entries_never_fail(project: Path, remote: _Remote):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_A)]
    _manifest(
        project,
        [
            {"name": "local", "source": "./plugins/local", "description": "Local"},
            _demo(ref="v1.0.0"),
        ],
    )
    _lock(
        project,
        [
            {
                "repo_url": "acme/demo",
                "source": "registry",
                "version": "1.0.0",
                "resolved_url": "https://registry.example.com/acme/demo/1.0.0.tar.gz",
                "resolved_hash": "sha256:" + "d" * 64,
            }
        ],
    )

    result = _pack("--strict-lock")

    assert result.exit_code == 0, result.output
    payload = _payload(result)
    assert _entry(payload, "local")["status"] == "local"
    assert _entry(payload)["status"] == "archive_only"
    assert sorted(payload["lock_check"]["not_verified"]) == ["demo", "local"]


def test_check_uses_no_extra_fetches(project: Path, remote: _Remote):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_B)]
    remote.refs["acme/other"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_A)]
    _manifest(
        project, [_demo(ref="v1.0.0"), _demo(name="other", source="acme/other", ref="v1.0.0")]
    )

    baseline = _pack()
    assert baseline.exit_code == 0, baseline.output
    baseline_bytes = (project / CATALOG).read_bytes()
    baseline_calls = (sorted(remote.ref_calls), sorted(remote.metadata_calls))
    assert baseline_calls[0] == ["acme/demo", "acme/other"]
    assert len(baseline_calls[1]) >= 2

    _lock(project, [{"repo_url": "acme/demo", "resolved_commit": COMMIT_A}])
    remote.ref_calls.clear()
    remote.metadata_calls.clear()
    checked = _pack()

    assert checked.exit_code == 0, checked.output
    assert (sorted(remote.ref_calls), sorted(remote.metadata_calls)) == baseline_calls
    # Ordinary repacks keep their artifacts byte for byte.
    assert (project / CATALOG).read_bytes() == baseline_bytes


def test_preview_and_check_clean_are_preserved(project: Path, remote: _Remote):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_B)]
    _manifest(project, [_demo(ref="v1.0.0")])
    _lock(project, [{"repo_url": "acme/demo", "resolved_commit": COMMIT_A}])

    preview = _pack("--dry-run")
    assert preview.exit_code == 0, preview.output
    assert _entry(_payload(preview))["status"] == "mismatch"
    assert not (project / CATALOG).exists()

    assert _pack().exit_code == 0
    clean = _pack("--check-clean")
    assert clean.exit_code == 0, clean.output
    assert _payload(clean)["drift"]["ok"] is True

    plain_clean = CliRunner().invoke(pack_cmd, ["--check-clean"])
    assert plain_clean.exit_code == 0, plain_clean.output
    assert "[!]" in plain_clean.output
    assert COMMIT_A in plain_clean.output and COMMIT_B in plain_clean.output

    strict_preview = _pack("--dry-run", "--strict-lock")
    assert strict_preview.exit_code == STRICT_EXIT, strict_preview.output


def _stamp(paths: list[Path]) -> dict[Path, tuple[bytes, int]]:
    old = 1_600_000_000_000_000_000
    for path in paths:
        os.utime(path, ns=(old, old))
    return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}


@pytest.mark.parametrize("json_output", [True, False])
def test_strict_failure_leaves_populated_outputs_untouched(
    project: Path, remote: _Remote, json_output: bool
):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_B)]
    _manifest(project, [_demo(ref="v1.0.0")], dependencies={}, targets=["claude"])
    _lock(project, [{"repo_url": "acme/demo", "resolved_commit": COMMIT_A}], name="apm.lock")
    catalog = project / CATALOG
    catalog.parent.mkdir(parents=True)
    catalog.write_text('{"sentinel": "catalog"}\n', encoding="utf-8")
    plugin_manifest = project / ".claude-plugin" / "plugin.json"
    plugin_manifest.write_text('{"sentinel": "plugin"}\n', encoding="utf-8")
    build = project / "build"
    build.mkdir()
    archive = build / "catalog-1.0.0.zip"
    archive.write_bytes(b"sentinel archive bytes")
    bundle_dir = build / "catalog-1.0.0"
    bundle_dir.mkdir()
    bundle_file = bundle_dir / "sentinel.txt"
    bundle_file.write_text("sentinel bundle\n", encoding="utf-8")
    legacy_lock = project / "apm.lock"
    sentinels = [catalog, plugin_manifest, archive, bundle_file, legacy_lock]
    before = _stamp(sentinels)
    before_tree = sorted(p.relative_to(project).as_posix() for p in project.rglob("*"))

    args = ["--strict-lock", "--format", "apm", "--archive", "--force"]
    if json_output:
        args.insert(0, "--json")
    result = CliRunner().invoke(pack_cmd, args)

    assert result.exit_code == STRICT_EXIT, result.output
    if json_output:
        payload = json.loads(result.stdout)
        assert payload.get("schema_version") == 1
        assert payload["ok"] is False
        assert [e["code"] for e in payload["errors"]] == ["lock_commit_mismatch"]
        assert _entry(payload)["status"] == "mismatch"
    else:
        assert COMMIT_A in result.output and COMMIT_B in result.output
    assert not (project / "apm.lock.yaml").exists()
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in sentinels} == before
    assert sorted(p.relative_to(project).as_posix() for p in project.rglob("*")) == before_tree


def test_explicit_marketplace_leaves_remote_catalog_identical(project: Path, remote: _Remote):
    remote.refs["acme/demo"] = [RemoteRef("refs/tags/v1.0.0", COMMIT_B)]
    _manifest(project, [_demo(version="1.0.0")])
    plain = _pack()
    assert plain.exit_code == 0, plain.output
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    explicit = _pack("--marketplace", "all")
    assert explicit.exit_code == 0, explicit.output
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before
