"""End-to-end tests for ``apm export-patch``.

The core contract is the closed loop:

    edit a deployed managed file
    -> ``apm export-patch``
    -> ``git apply`` the patch in the package source
    -> the package source now carries the edit
    -> a replay against the updated source reports nothing to export

If any link in that chain breaks (reverse mapping, diff shape,
``git apply`` compatibility, header base), the loop does not converge
and the test fails.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
from apm_cli.install.cache_pin import write_marker

_COMMIT = "b" * 40
_SOURCE_REL = ".apm/instructions/std.instructions.md"
_DEPLOYED = ".github/instructions/std.instructions.md"
_ORIGINAL = b'---\napplyTo: "**"\n---\n# Standard\n\nrule one\n'
_EDITED = b'---\napplyTo: "**"\n---\n# Standard\n\nrule one\nrule two\n'


def _run(args: list[str]) -> Any:
    return CliRunner().invoke(cli, args, catch_exceptions=False)


def _write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _make_project_with_remote_dep(tmp_path: Path) -> tuple[Path, Path]:
    """Fabricate a project whose lockfile pins one cached remote package.

    Mirrors the state ``apm install`` leaves behind for a GitHub dep:
    package snapshot under ``apm_modules/<owner>/<repo>`` with a cache-pin
    marker, the deployed file in the project tree, and a lockfile entry
    tracking it.
    """
    project = tmp_path / "proj"
    (project / ".github").mkdir(parents=True)
    (project / "apm.yml").write_bytes(
        yaml.safe_dump({"name": "proj", "version": "1.0.0", "target": "copilot"}).encode()
    )

    pkg_src = project / "apm_modules" / "testorg" / "testpkg"
    _write(pkg_src / "apm.yml", yaml.safe_dump({"name": "testpkg", "version": "1.0.0"}).encode())
    _write(pkg_src / _SOURCE_REL, _ORIGINAL)
    write_marker(pkg_src, _COMMIT)

    _write(project / _DEPLOYED, _ORIGINAL)

    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="testorg/testpkg",
            resolved_commit=_COMMIT,
            resolved_ref="main",
            version="1.0.0",
            deployed_files=[_DEPLOYED],
        )
    )
    lock.write(get_lockfile_path(project))
    return project, pkg_src


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    proj, pkg_src = _make_project_with_remote_dep(tmp_path)
    monkeypatch.chdir(proj)
    return proj, pkg_src


class TestExportPatchE2E:
    def test_clean_project_exports_nothing(self, project) -> None:
        result = _run(["export-patch"])
        assert result.exit_code == 0
        assert "nothing to export" in result.output.lower()
        assert not (project[0] / "patches").exists()

    def test_closed_loop_edit_export_apply_converges(self, project, tmp_path: Path) -> None:
        if shutil.which("git") is None:
            pytest.skip("git not available")
        proj, pkg_src = project

        # 1. A local edit to the deployed managed file.
        (proj / _DEPLOYED).write_bytes(_EDITED)

        # 2. Export it to the default patches/<pkg>@<ref>.patch location.
        lock_path = get_lockfile_path(proj)
        lock_before = lock_path.read_bytes()
        manifest_before = (proj / "apm.yml").read_bytes()
        result = _run(["export-patch"])
        assert result.exit_code == 0, result.output
        patch_file = proj / "patches" / "testorg__testpkg@main.patch"
        assert patch_file.exists()
        # Read-only: the edit, the lockfile and apm.yml are left untouched.
        assert (proj / _DEPLOYED).read_bytes() == _EDITED
        assert lock_path.read_bytes() == lock_before
        assert (proj / "apm.yml").read_bytes() == manifest_before
        patch_text = patch_file.read_text(encoding="utf-8")
        assert "# package: testorg/testpkg" in patch_text
        assert f"# base: commit {_COMMIT} (main)" in patch_text
        assert f"--- a/{_SOURCE_REL}\n" in patch_text

        # 3. Apply the patch in a clone of the package repository.
        upstream = tmp_path / "upstream"
        shutil.copytree(pkg_src, upstream, ignore=shutil.ignore_patterns(".apm-pin"))
        assert _git(upstream, "init", "-q").returncode == 0
        applied = _git(upstream, "apply", str(patch_file))
        assert applied.returncode == 0, applied.stderr

        # 4. The package source now carries the local edit. Compare after
        #    CRLF normalization: git on Windows may rewrite line endings
        #    on apply (core.autocrlf), which drift tolerates by design.
        patched = (upstream / _SOURCE_REL).read_bytes().replace(b"\r\n", b"\n")
        assert patched == _EDITED

        # 5. Convergence: ship the patched source (simulated by updating
        #    the cached snapshot) and the same command finds nothing left
        #    to export.
        (pkg_src / _SOURCE_REL).write_bytes(_EDITED)
        result = _run(["export-patch", "-o", "patches2"])
        assert result.exit_code == 0
        assert "nothing to export" in result.output.lower()
        assert not (proj / "patches2").exists()

    def test_dry_run_writes_nothing(self, project) -> None:
        proj, _pkg_src = project
        (proj / _DEPLOYED).write_bytes(_EDITED)

        result = _run(["export-patch", "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "Dry run" in result.output
        assert not (proj / "patches").exists()

    def test_out_option_overrides_directory(self, project) -> None:
        proj, _pkg_src = project
        (proj / _DEPLOYED).write_bytes(_EDITED)

        result = _run(["export-patch", "-o", "upstream-patches"])
        assert result.exit_code == 0, result.output
        assert (proj / "upstream-patches" / "testorg__testpkg@main.patch").exists()
        assert not (proj / "patches").exists()

    def test_missing_cache_fails_with_guidance(self, project) -> None:
        proj, pkg_src = project
        (proj / _DEPLOYED).write_bytes(_EDITED)
        shutil.rmtree(pkg_src)

        result = _run(["export-patch"])
        assert result.exit_code == 1
        assert "apm install" in result.output

    def test_audit_points_local_edits_at_export_patch(self, project) -> None:
        proj, _pkg_src = project
        (proj / _DEPLOYED).write_bytes(_EDITED)

        result = CliRunner().invoke(cli, ["audit", "--ci", "--no-policy"])
        output = " ".join(result.output.split())
        assert "1 local edit(s) to managed files" in output, result.output
        assert "run 'apm export-patch'" in output


class _StopBeforeDownload(Exception):
    pass


def test_install_points_local_edits_at_export_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real 'apm install' shows the export hint once and keeps the edit (#4360).

    The download phase is stubbed to stop the run right after the hint so
    the test stays hermetic; the edit must survive the aborted install.
    """
    from apm_cli.install.local_edits import local_edit_hint
    from apm_cli.utils.content_hash import compute_file_hash

    proj = tmp_path / "proj"
    (proj / ".github").mkdir(parents=True)
    (proj / "apm.yml").write_bytes(
        yaml.safe_dump(
            {
                "name": "proj",
                "version": "1.0.0",
                "target": "copilot",
                "dependencies": {"apm": ["testorg/testpkg"]},
            }
        ).encode()
    )
    pkg_src = proj / "apm_modules" / "testorg" / "testpkg"
    _write(pkg_src / "apm.yml", yaml.safe_dump({"name": "testpkg", "version": "1.0.0"}).encode())
    _write(pkg_src / _SOURCE_REL, _ORIGINAL)
    write_marker(pkg_src, _COMMIT)
    _write(proj / _DEPLOYED, _ORIGINAL)
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="testorg/testpkg",
            host="github.com",
            resolved_commit=_COMMIT,
            version="1.0.0",
            deployed_files=[_DEPLOYED],
            deployed_file_hashes={_DEPLOYED: compute_file_hash(proj / _DEPLOYED)},
        )
    )
    lock.write(get_lockfile_path(proj))
    (proj / _DEPLOYED).write_bytes(_EDITED)
    monkeypatch.chdir(proj)

    def _stop(ctx) -> None:
        raise _StopBeforeDownload("stop before download")

    monkeypatch.setattr("apm_cli.install.phases.download.run", _stop)
    # Not --frozen: frozen installs refuse drifted deployed files before the
    # hint runs, and that refusal names 'apm export-patch' itself.
    result = CliRunner().invoke(cli, ["install"])

    output = " ".join(result.output.split())
    assert output.count("apm export-patch") == 1, result.output
    # #4360: install keeps the edit, so the hint names no overwrite.
    assert local_edit_hint(1, overwritten=0) in output, result.output
    assert "overwrites" not in output, result.output
    assert (proj / _DEPLOYED).read_bytes() == _EDITED


@pytest.fixture
def keep_project(project: tuple[Path, Path]) -> Path:
    root, _ = project
    with (root / "apm.yml").open("ab") as manifest:
        manifest.write(
            b"# keep this comment\nx-custom: 'keep this quote'\n"
            b"dependencies:\n  apm:\n    - testorg/testpkg#main\n"
        )
    (root / _DEPLOYED).write_bytes(_EDITED)
    return root


@pytest.mark.parametrize("keep", [False, True])
def test_nested_export_refuses_without_waiting_but_preview_stays_available(
    keep_project: Path, monkeypatch: pytest.MonkeyPatch, keep: bool
) -> None:
    from apm_cli.install import locking

    lock = locking.deployment_root_lock()
    attempts = []

    def busy(*, timeout):
        attempts.append(timeout)
        raise locking.Timeout(lock.lock_file)

    monkeypatch.setenv(locking.LIFECYCLE_LOCK_HOLDER_ENV, "12345")
    monkeypatch.setattr(lock, "acquire", busy)
    manifest = keep_project / "apm.yml"
    original = manifest.read_bytes()
    args = ["export-patch", "--keep"] if keep else ["export-patch"]
    result = _run(args)
    assert result.exit_code == 1, result.output
    assert attempts == [0]
    assert "process 12345" in result.output
    assert "run 'apm export-patch' again" in " ".join(result.output.split())

    preview = _run([*args, "--dry-run"])
    assert preview.exit_code == 0, preview.output
    assert attempts == [0]
    assert manifest.read_bytes() == original
    assert not (keep_project / "patches").exists()


def test_keep_registers_once_and_refuses_changed_reexport(keep_project: Path) -> None:
    root = keep_project
    manifest = root / "apm.yml"
    lock = get_lockfile_path(root)
    original_lock = lock.read_bytes()
    args = ["export-patch", "--keep"]
    result = _run(args)
    assert result.exit_code == 0, result.output
    retained = manifest.read_bytes()
    patch = root / "patches/testorg__testpkg@main.patch"
    original_patch = patch.read_bytes()
    assert b"# keep this comment" in retained
    assert b"x-custom: 'keep this quote'" in retained
    assert yaml.safe_load(retained)["patches"] == [
        {"package": "testorg/testpkg", "path": "patches/testorg__testpkg@main.patch"}
    ]
    assert "Already retained" in _run(args).output

    (root / _DEPLOYED).write_bytes(_ORIGINAL)
    result = _run(args)
    assert result.exit_code == 0, result.output
    assert "nothing to export" in result.output.lower()

    (root / _DEPLOYED).write_bytes(_EDITED + b"another edit\n")
    result = _run(args)
    assert result.exit_code == 1, result.output
    assert "already has a different retained patch" in result.output
    plain = _run(["export-patch"])
    assert plain.exit_code == 1, plain.output
    assert "registered in apm.yml" in plain.output
    separate = _run(["export-patch", "--out", "other"])
    assert separate.exit_code == 0, separate.output
    assert (root / "other" / patch.name).read_bytes() != original_patch
    assert manifest.read_bytes() == retained
    assert patch.read_bytes() == original_patch
    assert lock.read_bytes() == original_lock


def test_keep_preview_and_custom_output(keep_project: Path) -> None:
    manifest = keep_project / "apm.yml"
    original = manifest.read_bytes()
    args = ["export-patch", "--keep", "--out", "custom/patches"]
    result = _run([*args, "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "custom/patches/testorg__testpkg@main.patch" in result.output
    assert not (keep_project / "custom").exists()
    assert manifest.read_bytes() == original
    result = _run(args)
    assert result.exit_code == 0, result.output
    assert (keep_project / "custom/patches/testorg__testpkg@main.patch").is_file()


@pytest.mark.parametrize("destination", ["../outside", "apm_modules/patches", ".git/patches"])
def test_keep_rejects_unsafe_output(keep_project: Path, destination: str) -> None:
    manifest = keep_project / "apm.yml"
    original = manifest.read_bytes()
    result = _run(["export-patch", "--keep", "--dry-run", "--out", destination])
    assert result.exit_code == 1, result.output
    assert manifest.read_bytes() == original


@pytest.mark.parametrize("contents", [None, b"patches: [", b"patches: []\npatches: []\n"])
def test_keep_refuses_missing_or_invalid_manifest(
    keep_project: Path, contents: bytes | None
) -> None:
    manifest = keep_project / "apm.yml"
    if contents is None:
        manifest.unlink()
    else:
        manifest.write_bytes(contents)
    result = _run(["export-patch", "--keep"])
    assert result.exit_code == 1, result.output
    assert not (keep_project / "patches").exists()


def test_keep_recovers_after_interrupted_manifest_publication(
    keep_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.commands import _patch_publication

    manifest = keep_project / "apm.yml"
    original = manifest.read_bytes()
    collision = keep_project / "patches/testorg__testpkg@main.patch"
    _write(collision, b"existing patch")
    args = ["export-patch", "--keep"]

    def fail_write(*args: object, **kwargs: object) -> None:
        raise OSError("interrupted manifest publication")

    with monkeypatch.context() as context:
        context.setattr(_patch_publication.PatchPublication, "_commit_manifest", fail_write)
        result = _run(args)
    assert result.exit_code == 1, result.output
    assert "interrupted manifest publication" in result.output
    assert manifest.read_bytes() == original
    assert collision.read_bytes() == b"existing patch"
    artifacts = set(collision.parent.glob("*.patch"))
    assert len(artifacts) == 2

    result = _run(args)
    assert result.exit_code == 0, result.output
    entry = yaml.safe_load(manifest.read_bytes())["patches"][0]
    assert keep_project / entry["path"] in artifacts - {collision}
    assert set(collision.parent.glob("*.patch")) == artifacts


@pytest.mark.parametrize("side", ["before", "after"])
def test_keep_preserves_concurrent_save(keep_project, monkeypatch, side):
    from apm_cli.commands._patch_publication import PatchPublication
    from tests.lifecycle.crash.edit_points import PATCH_WRITE

    manifest = keep_project / "apm.yml"
    original = manifest.read_bytes()
    commit = PatchPublication._commit_manifest
    marker = b"# concurrent save\n"

    def interleave(self, rendered, proposed):
        if side == "before":
            manifest.write_bytes(original + marker)
        commit(self, rendered, proposed)
        if side == "after":
            manifest.write_bytes(manifest.read_bytes() + marker)

    monkeypatch.setattr(PATCH_WRITE.replace(":", "."), interleave)
    result = _run(["export-patch", "--keep"])
    assert result.exit_code == (1 if side == "before" else 0), result.output
    assert manifest.read_bytes().endswith(marker)
    if side == "before":
        assert manifest.read_bytes() == original + marker
        assert "changed during export" in result.output
    else:
        assert yaml.safe_load(manifest.read_bytes())["patches"][0]["package"] == "testorg/testpkg"
