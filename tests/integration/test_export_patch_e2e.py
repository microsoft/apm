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
from apm_cli.integration.targets import KNOWN_TARGETS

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


@pytest.mark.parametrize("allow_unused", [False, True])
@pytest.mark.parametrize("skill_root", [None, ".apm/skills", "skills"])
@pytest.mark.parametrize("addition", [None, "addition", "multiple-hunks"])
def test_retained_patch_preimage_opt_out_cli(
    project, keep_project, allow_unused, skill_root, addition
):
    from apm_cli.commands.export_patch import _unified_diff
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    assert root == keep_project
    key = "testorg/testpkg"
    (root / _DEPLOYED).write_bytes(_ORIGINAL)
    source_relative, deployed_path, expected = _SOURCE_REL, root / _DEPLOYED, _ORIGINAL
    if skill_root:
        source_relative = f"{skill_root}/demo/references/guide.md"
        deployed_path = root / ".agents/skills/demo/references/guide.md"
        expected = b"pristine guide\n"
        if addition == "multiple-hunks":
            expected += b"middle\nlast line\n"
        _write(
            upstream / f"{skill_root}/demo/SKILL.md",
            b"---\nname: demo\ndescription: Guide\n---\nRead the guide.\n",
        )
        _write(upstream / source_relative, expected)
    artifact = "patches/incompatible@main.patch"
    patch = _unified_diff("absent upstream line\n", "change\n", source_relative).encode()
    if addition == "addition":
        patch += b"--- /dev/null\n+++ b/.apm/instructions/new-note.instructions.md\n@@ -0,0 +1 @@\n+new note\n"
    elif addition == "multiple-hunks":
        number = len(expected.splitlines())
        patch += f"@@ -{number} +{number} @@\n".encode()
        patch += b"-" + expected.splitlines()[-1] + b"\n+patched final line\n"
    _write(root / artifact, patch)
    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_bytes())
    data["patches"] = [{"package": key, "path": artifact, "allow_unused": allow_unused}]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    path = get_lockfile_path(root)
    lock = LockFile.read(path)
    lock.set_content_hash_stream(framed=True)
    lock.dependencies[key].content_hash = compute_package_hash(upstream)
    lock.write(path)
    before = path.read_bytes()

    result = _run(["install"])
    assert (result.exit_code == 0) is allow_unused, result.output
    assert (root / _DEPLOYED).read_bytes() == _ORIGINAL
    if not allow_unused:
        assert "preimage does not match" in result.output
        assert path.read_bytes() == before
        return

    assert "retained patch skipped" in result.output
    row = LockFile.read(path).dependencies[key]
    assert row.patch.skipped
    assert not (upstream / ".apm/instructions/new-note.instructions.md").exists()
    assert not list(root.rglob("new-note.instructions.md"))
    assert row.patch.hash == compute_file_hash(root / artifact)
    assert row.content_hash == compute_package_hash(upstream)
    assert deployed_path.read_bytes() == expected
    assert row.deployed_file_hashes[
        deployed_path.relative_to(root).as_posix()
    ] == compute_file_hash(deployed_path)
    committed = path.read_bytes()
    for args in (["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        verified = _run(args)
        assert verified.exit_code == 0, verified.output
        assert path.read_bytes() == committed

    artifact_path = root / artifact
    artifact_path.write_bytes(artifact_path.read_bytes().replace(b"+change", b"+another"))
    for args in (["install"], ["install", "--frozen"], ["audit", "--ci"]):
        result = _run(args)
        assert result.exit_code != 0, result.output
        assert path.read_bytes() == committed
        assert (root / _DEPLOYED).read_bytes() == _ORIGINAL


@pytest.mark.parametrize("target", ["copilot", "claude"])
def test_remove_retained_patch_through_manifest_and_install(keep_project, project, target):
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    assert root == keep_project
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    key = "testorg/testpkg"
    lock.dependencies[key].content_hash = compute_package_hash(upstream)
    lock.write(lock_path)
    exported = _run(["export-patch", "--keep"])
    assert exported.exit_code == 0, exported.output
    manifest = root / "apm.yml"
    config = yaml.safe_load(manifest.read_bytes())
    if target == "claude":
        (root / _DEPLOYED).unlink()
        patches = config.pop("patches")
        config.pop("target", None)
        config["targets"] = [target]
        manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
        baseline = _run(["install"])
        assert baseline.exit_code == 0, baseline.output
        config["patches"] = patches
        manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    installed = _run(["install"])
    assert installed.exit_code == 0, installed.output
    (relative,) = LockFile.read(lock_path).dependencies[key].deployed_files
    deployed = root / relative
    patched = deployed.read_bytes()
    assert b"rule two" in patched
    artifact = root / config.pop("patches")[0]["path"]
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    before = lock_path.read_bytes()
    frozen = _run(["install", "--frozen"])
    assert frozen.exit_code != 0
    assert lock_path.read_bytes() == before
    assert deployed.read_bytes() == patched
    deployed.write_bytes(b"user edit\n")
    refused = _run(["install"])
    assert refused.exit_code != 0, refused.output
    assert deployed.read_bytes() == b"user edit\n"
    assert lock_path.read_bytes() == before
    deployed.write_bytes(patched)
    for args in (["install"], ["audit"], ["audit", "--ci"], ["install", "--frozen"], ["install"]):
        result = _run(args)
        assert result.exit_code == 0, result.output
        assert artifact.is_file()
        assert b"rule one" in deployed.read_bytes()
        row = LockFile.read(lock_path).dependencies[key]
        assert row.patch is None
        assert row.content_hash == compute_package_hash(upstream)
        assert row.deployed_file_hashes[relative] == compute_file_hash(deployed)


def test_patch_removal_refuses_receipts_missing_from_restored_render(
    keep_project, project, monkeypatch
):
    from apm_cli.install.phases.lockfile import LockfileBuilder
    from apm_cli.utils.content_hash import compute_package_hash

    root, upstream = project
    assert root == keep_project
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    key = "testorg/testpkg"
    lock.dependencies[key].content_hash = compute_package_hash(upstream)
    lock.write(lock_path)
    for args in (["export-patch", "--keep"], ["install"]):
        result = _run(args)
        assert result.exit_code == 0, result.output
    committed = lock_path.read_bytes()
    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_bytes())
    data.pop("patches")
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    verify = LockfileBuilder._verify_removed_patch_deployments

    def missing_render(builder, candidate):
        builder.ctx.package_deployed_files[key] = []
        verify(builder, candidate)

    monkeypatch.setattr(LockfileBuilder, "_verify_removed_patch_deployments", missing_render)
    result = _run(["install"])
    assert result.exit_code != 0, result.output
    assert "no split-file deployment receipt could be verified" in " ".join(result.output.split())
    assert lock_path.read_bytes() == committed
    assert (root / _DEPLOYED).read_bytes() == _EDITED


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
    assert "requires patch-aware replay" in result.output
    assert manifest.read_bytes() == retained
    assert patch.read_bytes() == original_patch
    assert lock.read_bytes() == original_lock


def test_first_keep_reinstall_refuses_before_publishing(
    keep_project: Path, project: tuple[Path, Path]
) -> None:
    from apm_cli.utils.content_hash import compute_package_hash

    root, upstream = project
    assert root == keep_project
    original_source = compute_package_hash(upstream)
    lockfile = get_lockfile_path(root)
    lock = LockFile.read(lockfile)
    assert lock is not None
    lock.set_content_hash_stream(framed=True)
    lock.dependencies["testorg/testpkg"].content_hash = original_source
    lock.write(lockfile)

    retained = _run(["export-patch", "--keep"])
    assert retained.exit_code == 0, retained.output
    artifact = root / "patches/testorg__testpkg@main.patch"
    files = (root / "apm.yml", artifact, lockfile, root / _DEPLOYED)
    before = [path.read_bytes() for path in files]
    result = _run(["install", "--no-policy", "--target", "copilot,codex"])
    assert result.exit_code == 1, result.output
    assert "Retained patch installation is unavailable" in " ".join(result.output.split())
    assert [path.read_bytes() for path in files] == before
    assert compute_package_hash(upstream) == original_source
    assert not LockFile.read(lockfile).patch_evidence()


def test_keep_installs_and_audits_real_loose_file(
    project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from apm_cli.install.phases.lockfile import LockfileBuilder
    from apm_cli.utils import atomic_io
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_bytes())
    data["dependencies"] = {"apm": ["testorg/testpkg#main"]}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    deployed = root / _DEPLOYED
    deployed.unlink()
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    upstream_hash = compute_package_hash(upstream)
    lock.dependencies["testorg/testpkg"].content_hash = upstream_hash
    lock.write(lock_path)

    def run_ok(*args: str) -> None:
        result = _run(list(args))
        assert result.exit_code == 0, result.output

    run_ok("install")
    assert deployed.read_bytes() == _ORIGINAL
    deployed.write_bytes(_EDITED)
    run_ok("export-patch", "--keep")
    patch = root / "patches/testorg__testpkg@main.patch"
    assert patch.is_file()
    assert yaml.safe_load(manifest.read_bytes())["patches"] == [
        {"package": "testorg/testpkg", "path": patch.relative_to(root).as_posix()}
    ]
    before_publication = lock_path.read_bytes()
    artifact_bytes = patch.read_bytes()
    manifest_bytes = manifest.read_bytes()
    denied = _run(["install", "--frozen"])
    assert denied.exit_code != 0, denied.output
    assert lock_path.read_bytes() == before_publication

    deployed.unlink()
    original_bind = LockfileBuilder._bind_verified_patch_deployments

    def tamper_deployment(builder, lockfile):
        deployed.write_bytes(b"wrong bytes after integration")
        return original_bind(builder, lockfile)

    with monkeypatch.context() as scope:
        scope.setattr(LockfileBuilder, "_bind_verified_patch_deployments", tamper_deployment)
        denied = _run(["install"])
        assert denied.exit_code != 0, denied.output
        assert "cannot verify patched deployment" in denied.output
    assert lock_path.read_bytes() == before_publication
    assert not deployed.exists()
    atomic_write = atomic_io.atomic_write_text

    def refuse_lockfile(path, *args, **kwargs):
        if Path(path) == lock_path:
            raise OSError("controlled lockfile publication failure")
        return atomic_write(path, *args, **kwargs)

    with monkeypatch.context() as scope:
        scope.setattr(atomic_io, "atomic_write_text", refuse_lockfile)
        refused = _run(["install", "--no-policy"])
        assert refused.exit_code != 0, refused.output
        assert "controlled lockfile publication failure" in refused.output
    assert lock_path.read_bytes() == before_publication
    assert patch.read_bytes() == artifact_bytes
    assert manifest.read_bytes() == manifest_bytes
    assert compute_package_hash(upstream) == upstream_hash
    assert not deployed.exists()

    deployed.write_bytes(_EDITED)
    run_ok("install")
    assert deployed.read_bytes() == _EDITED
    row = LockFile.read(lock_path).get_dependency("testorg/testpkg")
    assert row.content_hash == upstream_hash == compute_package_hash(upstream)
    assert row.patch.hash == compute_file_hash(patch)
    assert row.deployed_file_hashes[_DEPLOYED] == compute_file_hash(deployed)
    committed = lock_path.read_bytes()
    run_ok("audit")
    run_ok("audit", "--ci")
    run_ok("install", "--frozen")
    assert lock_path.read_bytes() == committed
    deployed.unlink()
    run_ok("install", "--frozen")
    assert deployed.read_bytes() == _EDITED
    assert lock_path.read_bytes() == committed
    for tampered in (None, artifact_bytes + b"\n"):
        patch.unlink()
        if tampered is not None:
            patch.write_bytes(tampered)
        denied = _run(["install", "--frozen", "--no-policy"])
        assert denied.exit_code != 0, denied.output
        assert lock_path.read_bytes() == committed
        patch.write_bytes(artifact_bytes)
    for selection in ("image", "upstream"):
        tampered = LockFile.read(lock_path)
        dependency = tampered.get_dependency("testorg/testpkg")
        digest = "sha256:" + "c" * 64
        if selection == "image":
            dependency.patch = replace(dependency.patch, image_hash=digest)
        else:
            dependency.content_hash = digest
        tampered.write(lock_path)
        tampered_bytes = lock_path.read_bytes()
        denied = _run(["install", "--frozen"])
        assert denied.exit_code != 0, denied.output
        assert lock_path.read_bytes() == tampered_bytes
        lock_path.write_bytes(committed)
    deployed.write_bytes(b"unauthorized change\n")
    denied = _run(["install", "--frozen"])
    assert denied.exit_code != 0, denied.output
    assert deployed.read_bytes() == b"unauthorized change\n"
    assert lock_path.read_bytes() == committed
    result = _run(["audit", "--ci", "--no-policy"])
    assert result.exit_code != 0, result.output
    deployed.unlink()
    run_ok("install")
    assert deployed.read_bytes() == _EDITED
    run_ok("install")
    assert lock_path.read_bytes() == committed


@pytest.mark.parametrize(
    "target", ["antigravity", "claude", "cursor", "grok-build", "kiro", "windsurf"]
)
def test_keep_syncs_transformed_and_split_instruction_targets(
    keep_project: Path, project: tuple[Path, Path], target: str
) -> None:
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    assert root == keep_project
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    upstream_hash = compute_package_hash(upstream)
    lock.dependencies["testorg/testpkg"].content_hash = upstream_hash
    lock.write(lock_path)
    exported = _run(["export-patch", "--keep"])
    assert exported.exit_code == 0, exported.output
    manifest = root / "apm.yml"
    config = yaml.safe_load(manifest.read_bytes())
    config.pop("target", None)
    config["targets"] = ["copilot", target]
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")

    result = _run(["install"])
    assert result.exit_code == 0, result.output
    assert (root / _DEPLOYED).read_bytes() == _EDITED
    assert compute_package_hash(upstream) == upstream_hash
    row = LockFile.read(lock_path).get_dependency("testorg/testpkg")
    assert row.content_hash == upstream_hash
    (other,) = set(row.deployed_file_hashes) - {_DEPLOYED}
    deployed = root / other
    assert b"rule two" in deployed.read_bytes()
    assert row.deployed_file_hashes[other] == compute_file_hash(deployed)
    assert row.deployed_file_hashes[_DEPLOYED] == compute_file_hash(root / _DEPLOYED)
    committed = lock_path.read_bytes()
    for args in (["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, result.output
        assert lock_path.read_bytes() == committed
    patched = deployed.read_bytes()
    deployed.write_bytes(b"foreign edit")
    assert _run(["audit", "--ci"]).exit_code != 0
    deployed.write_bytes(patched)
    artifact = root / config.pop("patches")[0]["path"]
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    for args in (["install"], ["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, result.output
    restored = LockFile.read(lock_path).get_dependency("testorg/testpkg")
    assert restored.patch is None
    assert restored.content_hash == upstream_hash
    assert artifact.is_file()
    assert (root / _DEPLOYED).read_bytes() == _ORIGINAL
    assert b"rule one" in deployed.read_bytes()
    assert restored.deployed_file_hashes[other] == compute_file_hash(deployed)


@pytest.mark.parametrize(
    "target",
    [
        name
        for name, profile in KNOWN_TARGETS.items()
        if "skills" in profile.primitives and name != "copilot-cowork"
    ],
)
def test_retained_project_skill_asset_target_matrix(project, monkeypatch, target):
    from apm_cli.commands.export_patch import _unified_diff
    from apm_cli.core.deployment_state import DeploymentLedger
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    monkeypatch.setenv("APM_HOME", str(root / "isolated-apm-home"))
    flag = KNOWN_TARGETS[target].capability.experimental_flag
    if flag:
        enabled = _run(["experimental", "enable", flag])
        assert enabled.exit_code == 0, enabled.output
    (upstream / _SOURCE_REL).unlink()
    (root / _DEPLOYED).unlink()
    skill = ".apm/skills/review"
    asset = f"{skill}/references/guide.md"
    _write(
        upstream / f"{skill}/SKILL.md",
        b"---\nname: review\ndescription: Review changes\n---\nReview\n",
    )
    _write(upstream / asset, b"Upstream guide\n")
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    key = "testorg/testpkg"
    upstream_hash = compute_package_hash(upstream)
    lock.dependencies[key].content_hash = upstream_hash
    lock.dependencies[key].deployed_files = []
    lock.deployment_ledger = DeploymentLedger({})
    lock.write(lock_path)
    config = {
        "name": "proj",
        "version": "1.0.0",
        "targets": [target],
        "dependencies": {"apm": [f"{key}#main"]},
    }
    install = ["install"]
    if flag:
        config.pop("targets")
        install += ["--target", target]
    manifest = root / "apm.yml"
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    baseline = _run(install)
    assert baseline.exit_code == 0, baseline.output
    original = LockFile.read(lock_path).dependencies[key]
    (relative,) = [path for path in original.deployed_file_hashes if path.endswith("/guide.md")]
    deployed = root / relative
    assert original.patch is None
    assert deployed.read_bytes() == b"Upstream guide\n"
    patch = "patches/review@main.patch"
    _write(root / patch, _unified_diff("Upstream guide\n", "Retained guide\n", asset).encode())
    config["patches"] = [{"package": key, "path": patch}]
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    for args in (install, install, ["audit"], ["audit", "--ci"], [*install, "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, (args, result.output)
        assert deployed.read_bytes() == b"Retained guide\n", (args, result.output)
    row = LockFile.read(lock_path).dependencies[key]
    assert row.content_hash == upstream_hash == compute_package_hash(upstream)
    assert row.patch.hash == compute_file_hash(root / patch)
    assert row.deployed_file_hashes[relative] == compute_file_hash(deployed)
    config.pop("patches")
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    for args in (install, ["audit"], ["audit", "--ci"], [*install, "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, (args, result.output)
    assert deployed.read_bytes() == b"Upstream guide\n"
    restored = LockFile.read(lock_path).dependencies[key]
    assert restored.patch is None
    assert restored.deployed_file_hashes[relative] == compute_file_hash(deployed)


@pytest.mark.parametrize("skill_root", [".apm/skills", "skills"])
def test_retained_patch_deploys_agents_prompts_and_commands(
    project: tuple[Path, Path], skill_root: str
) -> None:
    from apm_cli.commands.export_patch import _unified_diff
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    (upstream / _SOURCE_REL).unlink()
    (root / _DEPLOYED).unlink()
    inputs = (
        ".apm/agents/review.agent.md",
        ".apm/prompts/review.prompt.md",
        f"{skill_root}/review/SKILL.md",
        f"{skill_root}/review/references/guide.md",
        f"{skill_root}/review/assets/checklist.txt",
    )
    original = "---\nname: review\ndescription: Review changes\n---\nOriginal content.\n"
    updated = original.replace("Original content.", "Patched content.")
    for source in inputs:
        _write(upstream / source, original.encode())
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    row = lock.dependencies["testorg/testpkg"]
    upstream_hash = compute_package_hash(upstream)
    row.content_hash = upstream_hash
    row.deployed_files = []
    lock.write(lock_path)
    manifest = root / "apm.yml"
    config = {
        "name": "proj",
        "version": "1.0.0",
        "targets": ["copilot", "claude"],
        "dependencies": {"apm": ["testorg/testpkg#main"]},
    }
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    result = _run(["install"])
    assert result.exit_code == 0, result.output
    patch = root / "patches/review@main.patch"
    _write(patch, "".join(_unified_diff(original, updated, path) for path in inputs).encode())
    config["patches"] = [{"package": "testorg/testpkg", "path": patch.relative_to(root).as_posix()}]
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    valid_patch = patch.read_bytes()
    lock_before = lock_path.read_bytes()
    workflow = updated.replace("description:", "interval: manual\ndescription:")
    patch.write_bytes(
        "".join(
            _unified_diff(original, workflow if path.endswith(".prompt.md") else updated, path)
            for path in inputs
        ).encode(),
    )
    refused = _run(["install"])
    assert refused.exit_code != 0, refused.output
    assert "Retained patch installation is unavailable" in " ".join(refused.output.split())
    assert lock_path.read_bytes() == lock_before
    patch.write_bytes(valid_patch)
    for args in (["install"], ["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, result.output
    committed = LockFile.read(lock_path).dependencies["testorg/testpkg"]
    assert committed.content_hash == upstream_hash == compute_package_hash(upstream)
    assert committed.patch.hash == compute_file_hash(patch)
    for relative in (
        ".github/agents/review.agent.md",
        ".github/prompts/review.prompt.md",
        ".claude/agents/review.md",
        ".claude/commands/review.md",
        ".agents/skills/review/SKILL.md",
        ".agents/skills/review/references/guide.md",
        ".agents/skills/review/assets/checklist.txt",
    ):
        deployed = root / relative
        assert b"Patched content." in deployed.read_bytes()
        assert committed.deployed_file_hashes[relative] == compute_file_hash(deployed)
    config.pop("patches")
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    for args in (["install"], ["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, (args, result.output)
    restored = LockFile.read(lock_path).dependencies["testorg/testpkg"]
    assert restored.patch is None
    assert restored.content_hash == upstream_hash
    for relative, digest in restored.deployed_file_hashes.items():
        deployed = root / relative
        assert b"Original content." in deployed.read_bytes()
        assert compute_file_hash(deployed) == digest


def test_retained_instruction_install_with_root_lsp(keep_project, project):
    import json

    from apm_cli.utils.content_hash import compute_package_hash

    root, upstream = project
    assert root == keep_project
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    digest = compute_package_hash(upstream)
    lock.dependencies["testorg/testpkg"].content_hash = digest
    lock.write(lock_path)
    assert _run(["export-patch", "--keep"]).exit_code == 0
    manifest = root / "apm.yml"
    config = yaml.safe_load(manifest.read_bytes())
    config["dependencies"]["lsp"] = [
        {"name": "example-lsp", "command": "example-ls", "extensionToLanguage": {".ex": "example"}}
    ]
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    installed = _run(["install"])
    assert installed.exit_code == 0, installed.output
    deployed = root / ".github/lsp.json"
    service_bytes = deployed.read_bytes()
    service = json.loads(service_bytes)["lspServers"]["example-lsp"]
    assert service["command"] == "example-ls"
    locked = LockFile.read(lock_path)
    assert locked.lsp_config_provenance["example-lsp"] == "project:."
    assert locked.lsp_target_servers["copilot"] == ["example-lsp"]
    assert locked.dependencies["testorg/testpkg"].content_hash == digest
    assert compute_package_hash(upstream) == digest
    assert (root / _DEPLOYED).read_bytes() == _EDITED
    committed = lock_path.read_bytes()
    for args in (["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, result.output
        assert lock_path.read_bytes() == committed
    service["command"] = "changed-ls"
    drifted = json.dumps({"lspServers": {"example-lsp": service}}).encode()
    deployed.write_bytes(drifted)
    for args in (["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code != 0, result.output
        assert "Root LSP configuration differs" in " ".join(result.output.split())
        assert deployed.read_bytes() == drifted
    conflict = _run(["install"])
    assert conflict.exit_code != 0 and "Root LSP configuration differs" in conflict.output
    assert deployed.read_bytes() == drifted
    assert lock_path.read_bytes() == committed
    deployed.unlink()
    repaired = _run(["install"])
    assert repaired.exit_code == 0, repaired.output
    assert deployed.read_bytes() == service_bytes
    config.pop("patches")
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    deployed.write_bytes(drifted)
    refused = _run(["install"])
    assert refused.exit_code != 0, refused.output
    assert deployed.read_bytes() == drifted
    assert lock_path.read_bytes() == committed
    deployed.write_bytes(service_bytes)
    for args in (["install"], ["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, (args, result.output)
        assert deployed.read_bytes() == service_bytes
    restored = LockFile.read(lock_path)
    assert restored.dependencies["testorg/testpkg"].patch is None
    assert restored.lsp_config_provenance == locked.lsp_config_provenance
    assert (root / _DEPLOYED).read_bytes() == _ORIGINAL


def _package_service_cli_target(root, relative_config, monkeypatch):
    if relative_config != "intellij":
        return root / relative_config, ["install"]
    from apm_cli.adapters.client.intellij import IntelliJClientAdapter

    monkeypatch.setenv("LOCALAPPDATA", str(root / "ide-state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / "ide-state"))
    return Path(IntelliJClientAdapter(project_root=root).get_config_path()), [
        "install",
        "--runtime",
        "intellij",
    ]


def _configure_service_opt_out(root, registration, exported_from):
    from apm_cli.commands.export_patch import _unified_diff

    _write(
        root / registration["path"],
        _unified_diff("absent publisher text\n", "edited\n", _SOURCE_REL).encode(),
    )
    registration["allow_unused"] = True
    exported_from.write_bytes(_ORIGINAL)


@pytest.mark.parametrize(
    ("service_type", "target", "relative_config", "opt_out"),
    [
        ("lsp", "copilot", ".github/lsp.json", False),
        ("mcp", "copilot", ".mcp.json", False),
        ("mcp", "copilot", "intellij", False),
        ("mcp", "claude", ".mcp.json", False),
        ("lsp", "claude", ".claude/skills/apm-lsp/.claude-plugin/plugin.json", False),
        ("lsp", "opencode", "opencode.json", False),
        pytest.param("mcp", "copilot", "intellij", True, id="intellij-opt-out"),
        pytest.param("lsp", "copilot", ".github/lsp.json", True, id="lsp-opt-out"),
    ],
)
def test_retained_package_service_uses_verified_persistent_image(
    keep_project, project, monkeypatch, service_type, target, relative_config, opt_out
):
    import json

    from apm_cli.utils.content_hash import compute_package_hash

    root, upstream = project
    assert root == keep_project
    intellij = relative_config == "intellij"
    deployed, install_args = _package_service_cli_target(root, relative_config, monkeypatch)

    key = "testorg/testpkg"
    exported_from = root / _DEPLOYED
    if target == "opencode":
        (upstream / _SOURCE_REL).unlink()
        exported_from.unlink()
        _write(
            upstream / ".apm/agents/sample.agent.md", b"---\ndescription: Sample\n---\nOriginal\n"
        )
    _write(upstream / "runner", b"package runner")
    config = yaml.safe_load((upstream / "apm.yml").read_bytes())
    name = f"package-{service_type}"
    declaration = {"name": name, "command": "./runner"}
    if service_type == "lsp":
        declaration["extensionToLanguage"] = {".ex": "example"}
    else:
        declaration.update({"registry": False, "transport": "stdio"})
    config.setdefault("dependencies", {})[service_type] = [declaration]
    (upstream / "apm.yml").write_text(yaml.safe_dump(config), encoding="utf-8")
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    digest = compute_package_hash(upstream)
    lock.dependencies[key].content_hash = digest
    if target == "opencode":
        lock.dependencies[key].deployed_files = []
    lock.write(lock_path)
    if target != "opencode":
        exported = _run(["export-patch", "--keep"])
        assert exported.exit_code == 0, exported.output
    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_bytes())
    data.pop("target", None)
    data["targets"] = [target]
    if target == "opencode":
        patch = "patches/sample@main.patch"
        _write(
            root / patch,
            b"--- a/.apm/agents/sample.agent.md\n+++ b/.apm/agents/sample.agent.md\n"
            b"@@ -4 +4 @@\n-Original\n+Edited\n",
        )
        data["patches"] = [{"package": key, "path": patch}]
    if target != "copilot":
        exported_from.unlink(missing_ok=True)
        patches = data.pop("patches")
        data["executables"] = {"deny": {key: {service_type: True}}}
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
        baseline = _run(install_args)
        assert baseline.exit_code == 0, baseline.output
        data["patches"] = patches
    if opt_out:
        _configure_service_opt_out(root, data["patches"][0], exported_from)
    data["executables"] = {"allow": {key: {service_type: True}}}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setattr("apm_cli.security.executables._is_interactive", lambda: True)
    approved = CliRunner().invoke(
        cli, ["approve", "--retained-patch", key], input="y\n", catch_exceptions=False
    )
    assert approved.exit_code == 0, approved.output
    authorized = manifest.read_bytes()
    data = yaml.safe_load(authorized)
    del data["executables"]["allow"][key][service_type]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    before = lock_path.read_bytes()
    denied = _run(install_args)
    assert denied.exit_code != 0 and not deployed.exists()
    assert lock_path.read_bytes() == before
    assert not (upstream.parent.parent / ".apm-patch-services").exists()
    manifest.write_bytes(authorized)
    if service_type == "mcp":
        from apm_cli.install import service_integration as integration
        from apm_cli.integration.service_sources import ServiceSourceError

        def failed_readback(*args):
            assert deployed.is_file()
            raise ServiceSourceError("forced service readback failure")

        with monkeypatch.context() as injected:
            injected.setattr(integration, "verify_retained_package_mcp", failed_readback)
            failed = _run(install_args)
        assert failed.exit_code != 0 and "forced service readback failure" in failed.output
        assert not deployed.exists()
        assert lock_path.read_bytes() == before
    installed = _run(install_args)
    assert installed.exit_code == 0, installed.output
    servers_key = (
        "servers" if intellij else ("lsp" if target == "opencode" else f"{service_type}Servers")
    )
    service_bytes = deployed.read_bytes()
    document = json.loads(service_bytes)
    service = document[servers_key][name]
    command = service["command"]
    runtime = Path(command[0] if target == "opencode" else command)
    assert ".apm-patch-services" in runtime.parts
    assert runtime.read_bytes() == b"package runner"
    locked = LockFile.read(lock_path)
    provenance = getattr(locked, f"{service_type}_config_provenance")
    assert provenance[name] == (f"package:{key}" if service_type == "lsp" else key)
    assert getattr(locked, f"{service_type}_target_servers")[
        "intellij" if intellij else target
    ] == [name]
    assert locked.dependencies[key].content_hash == digest == compute_package_hash(upstream)
    assert locked.dependencies[key].patch.skipped is opt_out
    committed = lock_path.read_bytes()
    for args in (["audit"], ["audit", "--ci"], [*install_args, "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, result.output
        assert lock_path.read_bytes() == committed
    if opt_out:
        return
    _verify_service_drift(
        install_args,
        service,
        target,
        deployed,
        document,
        service_type,
        lock_path,
        committed,
        service_bytes,
        runtime,
    )
    _assert_package_service_removal(
        root, upstream, deployed, lock_path, key, install_args, service_bytes, monkeypatch
    )


def _verify_service_drift(
    install_args,
    service,
    target,
    deployed,
    document,
    service_type,
    lock_path,
    committed,
    service_bytes,
    runtime,
):
    import json

    service["command"] = ["changed-ls"] if target == "opencode" else "changed-ls"
    deployed.write_text(json.dumps(document), encoding="utf-8")
    for args in (["audit"], ["audit", "--ci"], [*install_args, "--frozen"]):
        result = _run(args)
        assert result.exit_code != 0, result.output
        assert f"retained package {service_type.upper()} configuration differs" in " ".join(
            result.output.split()
        )
    # Both adapters preserve service entries the user edited after installation.
    drifted = deployed.read_bytes()
    conflict = _run(install_args)
    expected = (
        "Preserved that connection"
        if service_type == "mcp"
        else "it was modified since APM deployed it"
    )
    assert conflict.exit_code != 0 and expected in conflict.output, conflict.output
    assert deployed.read_bytes() == drifted
    assert lock_path.read_bytes() == committed
    deployed.unlink()
    repaired = _run(install_args)
    assert repaired.exit_code == 0, repaired.output
    assert deployed.read_bytes() == service_bytes
    runtime.write_bytes(b"changed runner")
    for args in (["audit", "--ci"], [*install_args, "--frozen"]):
        result = _run(args)
        assert result.exit_code != 0, result.output
        assert "image fingerprint differs" in result.output
    assert lock_path.read_bytes() == committed
    runtime.write_bytes(b"package runner")


def _assert_package_service_removal(
    root, upstream, deployed, lock_path, key, install_args, old, monkeypatch
):
    import json

    from apm_cli.deps import lockfile_write_authority as authority
    from apm_cli.utils.content_hash import compute_package_hash

    manifest = root / "apm.yml"
    config = yaml.safe_load(manifest.read_bytes())
    (patch,) = config.pop("patches")
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    committed = lock_path.read_bytes()
    document = json.loads(old)
    container = next(
        value
        for value in document.values()
        if isinstance(value, dict) and any(name.startswith("package-") for name in value)
    )
    (name,) = [name for name in container if name.startswith("package-")]
    authored = container[name]
    user_entry = {
        **authored,
        "command": ["user-owned"] if isinstance(authored["command"], list) else "user-owned",
    }
    container["unrelated-user-service"] = user_entry
    deployed.write_text(json.dumps(document), encoding="utf-8")
    old = deployed.read_bytes()

    authorized = manifest.read_bytes()
    service_type = name.removeprefix("package-")
    del config["executables"]["allow"][key][service_type]
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    denied = _run(install_args)
    assert denied.exit_code != 0, denied.output
    assert lock_path.read_bytes() == committed
    assert deployed.read_bytes() == old
    manifest.write_bytes(authorized)

    def fail_publication():
        assert (upstream / "runner").read_bytes() == b"package runner"
        raise authority.LockfileCommitError("forced service removal publication failure")

    with monkeypatch.context() as injected:
        injected.setattr(authority, "flush_lockfile_writes", fail_publication)
        failure = _run(install_args)
    assert failure.exit_code != 0, failure.output
    assert "forced service removal publication failure" in failure.output
    assert lock_path.read_bytes() == committed
    assert deployed.read_bytes() == old

    for args in (
        install_args,
        ["audit"],
        ["audit", "--ci"],
        [*install_args, "--frozen"],
        install_args,
    ):
        result = _run(args)
        assert result.exit_code == 0, result.output
    row = LockFile.read(lock_path).dependencies[key]
    assert row.patch is None
    assert row.content_hash == compute_package_hash(upstream)
    assert (root / patch["path"]).is_file()
    restored = json.loads(deployed.read_bytes())
    restored_services = next(
        value for value in restored.values() if isinstance(value, dict) and name in value
    )
    command = restored_services[name]["command"]
    assert Path(command[0] if isinstance(command, list) else command) == upstream / "runner"
    assert restored_services["unrelated-user-service"] == user_entry
    old_command = authored["command"]
    old_runtime = Path(old_command[0] if isinstance(old_command, list) else old_command)
    assert ".apm-patch-services" in old_runtime.parts
    assert old_runtime.read_bytes() == b"package runner"


@pytest.mark.parametrize(
    ("mixed", "opt_out", "remove"),
    [(False, False, False), (True, False, False), (False, True, False), (False, False, True)],
    ids=["native", "mixed", "native-opt-out", "native-removal"],
)
def test_retained_copilot_native_cli(project, tmp_path, monkeypatch, mixed, opt_out, remove):
    import json

    from apm_cli.copilot_plugins.constants import (
        PROJECT_SETTINGS_LOCAL_RELATIVE,
        PROJECT_SETTINGS_SHARED_RELATIVE,
    )
    from apm_cli.copilot_plugins.registrar import verify_registered_generation
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
    from apm_cli.security.trust_fingerprint import native_plugin_fingerprint
    from apm_cli.utils.content_hash import compute_package_hash
    from tests.unit.copilot_plugins._builders import write_agent_plugin

    root, upstream = project
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    for path in (upstream / "apm.yml", upstream / _SOURCE_REL, root / _DEPLOYED):
        path.unlink()
    write_agent_plugin(upstream, name="tool", with_mcp=False)
    skill = upstream / "skills/tool-skill/SKILL.md"
    skill.write_bytes(skill.read_text(encoding="ascii").encode("ascii"))
    key = "testorg/testpkg"
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    row = lock.dependencies[key]
    digest = compute_package_hash(upstream)
    row.content_hash = digest
    row.deployed_files = []
    row.package_type = "agent_plugin"
    lock.write(lock_path)
    patch = (
        b"--- a/skills/tool-skill/SKILL.md\n+++ b/skills/tool-skill/SKILL.md\n"
        b"@@ -6 +6 @@\n-Use the plugin.\n+Use the patch.\n"
    )
    if opt_out:
        patch = patch.replace(b"-Use the plugin.", b"-Absent in this revision.")
    _write(root / "patches/tool@main.patch", patch)
    with patched_source_image(
        upstream, VerifiedPackageSource(key, _COMMIT, digest), patch, allow_unused=opt_out
    ) as img:
        grants = {
            "retained-patch": img.image_hash,
            "patched-native": {native_plugin_fingerprint(img.path): img.image_hash},
        }
    (root / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "proj",
                "version": "1.0.0",
                "targets": ["copilot"],
                "dependencies": {"apm": [f"{key}#main"]},
                "patches": [{"package": key, "path": "patches/tool@main.patch"}],
                "executables": {"allow": {key: grants}},
            }
        ),
        encoding="utf-8",
    )
    if opt_out:
        manifest = root / "apm.yml"
        previous_lock = lock_path.read_bytes()
        refused = _run(["install"])
        assert refused.exit_code != 0 and "preimage does not match" in refused.output
        assert lock_path.read_bytes() == previous_lock
        data = yaml.safe_load(manifest.read_bytes())
        data["patches"][0]["allow_unused"] = True
        data.pop("executables")
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
        refused = _run(["install"])
        assert refused.exit_code != 0 and "content-bound executable consent" in refused.output
        assert lock_path.read_bytes() == previous_lock
        monkeypatch.setattr("apm_cli.security.executables._is_interactive", lambda: True)
        approved = CliRunner().invoke(
            cli, ["approve", "--retained-patch", key], input="y\ny\n", catch_exceptions=False
        )
        assert approved.exit_code == 0, approved.output
    if mixed:
        from apm_cli.commands.export_patch import _unified_diff

        loose = "testorg/loose"
        path = root / "apm_modules" / loose
        _write(path / "apm.yml", b"name: loose\nversion: 1.0.0\n")
        _write(path / _SOURCE_REL, _ORIGINAL)
        write_marker(path, _COMMIT)
        lock.add_dependency(
            LockedDependency(
                repo_url=loose,
                resolved_commit=_COMMIT,
                resolved_ref="main",
                version="1.0.0",
                content_hash=compute_package_hash(path),
            )
        )
        lock.write(lock_path)
        article = "patches/loose@main.patch"
        _write(
            root / article,
            _unified_diff(_ORIGINAL.decode(), _EDITED.decode(), _SOURCE_REL).encode(),
        )
        manifest = root / "apm.yml"
        data = yaml.safe_load(manifest.read_bytes())
        data["dependencies"]["apm"].append(f"{loose}#main")
        data["patches"].append({"package": loose, "path": article})
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    from apm_cli.deps import lockfile_write_authority as authority
    from apm_cli.native_plugins.layout import CATALOG_RELATIVE, plugins_root

    catalog = plugins_root(root) / CATALOG_RELATIVE
    previous_lock = lock_path.read_bytes()

    def fail_publication():
        assert catalog.is_file()
        raise authority.LockfileCommitError("forced lockfile publication failure")

    with monkeypatch.context() as injected:
        injected.setattr(authority, "flush_lockfile_writes", fail_publication)
        failed = _run(["install"])
    assert failed.exit_code != 0
    assert "forced lockfile publication failure" in failed.output
    assert lock_path.read_bytes() == previous_lock, failed.output
    assert not catalog.exists()
    assert not (catalog.parent.parent / "tool").exists()
    assert not (root / PROJECT_SETTINGS_LOCAL_RELATIVE).exists()
    assert not (root / PROJECT_SETTINGS_SHARED_RELATIVE).exists()

    result = _run(["install"])
    assert result.exit_code == 0, result.output
    generation = verify_registered_generation(
        root, root / "apm_modules", key, scope=InstallScope.PROJECT, policy=None
    )
    expected = b"Use the plugin.\n" if opt_out else b"Use the patch.\n"
    assert (generation.path / "skills/tool-skill/SKILL.md").read_bytes().endswith(expected)
    assert LockFile.read(lock_path).dependencies[key].patch.skipped is opt_out
    assert (
        LockFile.read(lock_path).dependencies[key].content_hash
        == compute_package_hash(upstream)
        == digest
    )
    if mixed:
        from apm_cli.utils.content_hash import compute_file_hash

        actual = root / _DEPLOYED
        assert actual.read_bytes() == _EDITED
        loose_row = LockFile.read(lock_path).dependencies["testorg/loose"]
        assert loose_row.deployed_file_hashes[_DEPLOYED] == compute_file_hash(actual)
        assert loose_row.content_hash == compute_package_hash(root / "apm_modules/testorg/loose")
    baseline = lock_path.read_bytes()
    for args in (["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        checked = _run(args)
        assert checked.exit_code == 0, checked.output
        assert lock_path.read_bytes() == baseline

    if remove:
        _assert_copilot_native_removal(root, upstream, key, catalog, lock_path, monkeypatch)
        return

    registered = catalog.read_bytes()
    altered = json.loads(registered)
    altered["plugins"][0]["source"] = "./testorg/testpkg"
    catalog.write_text(json.dumps(altered), encoding="utf-8")
    drifted = catalog.read_bytes()
    for args in (["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        checked = _run(args)
        assert checked.exit_code != 0, checked.output
        assert catalog.read_bytes() == drifted
        assert lock_path.read_bytes() == baseline
    recovered = _run(["install"])
    assert recovered.exit_code == 0, recovered.output
    assert catalog.read_bytes() == registered
    assert _run(["audit", "--ci"]).exit_code == 0


def _assert_copilot_native_removal(root, upstream, key, catalog, lock_path, monkeypatch):
    import json

    from apm_cli.deps import lockfile_write_authority as authority
    from apm_cli.security.trust_fingerprint import native_plugin_fingerprint

    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_bytes())
    data.pop("patches")
    data["executables"]["allow"][key] = {"plugin": native_plugin_fingerprint(upstream)}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    prior_catalog, prior_lock = catalog.read_bytes(), lock_path.read_bytes()

    def fail_publication():
        raise authority.LockfileCommitError("forced removal publication failure")

    with monkeypatch.context() as injected:
        injected.setattr(authority, "flush_lockfile_writes", fail_publication)
        failed = _run(["install"])
    assert failed.exit_code != 0 and "forced removal publication failure" in failed.output
    assert catalog.read_bytes() == prior_catalog
    assert lock_path.read_bytes() == prior_lock
    for args in (["install"], ["audit"], ["audit", "--ci"], ["install", "--frozen"], ["install"]):
        result = _run(args)
        assert result.exit_code == 0, (args, result.output)
    row = LockFile.read(lock_path).dependencies[key]
    assert row.patch is None
    (plugin,) = json.loads(catalog.read_bytes())["plugins"]
    deployed = catalog.parent.parent / plugin["source"] / "skills/tool-skill/SKILL.md"
    assert deployed.read_bytes() == (upstream / "skills/tool-skill/SKILL.md").read_bytes()
    assert deployed.read_bytes().endswith(b"Use the plugin.\n")


@pytest.mark.parametrize(
    ("export_first", "opt_out", "remove"),
    [(False, False, False), (True, False, False), (False, True, False), (False, False, True)],
    ids=["rollback", "export", "native-opt-out", "claude-removal"],
)
def test_retained_claude_native_cli(tmp_path, monkeypatch, export_first, opt_out, remove):
    import json

    from apm_cli.claude_plugins.admission import pin_native_claude_source
    from apm_cli.claude_plugins.registrar import verify_patched_claude_deployment
    from apm_cli.deps import lockfile_write_authority as authority
    from apm_cli.deps.plugin_parser import normalize_plugin_directory
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
    from apm_cli.utils.content_hash import compute_package_hash

    home = tmp_path / "home"
    metadata = home / ".apm"
    for variable, path in (
        ("HOME", home),
        ("USERPROFILE", home),
        ("APM_HOME", metadata),
        ("CLAUDE_CONFIG_DIR", home / ".claude"),
    ):
        monkeypatch.setenv(variable, str(path))
    monkeypatch.chdir(tmp_path)
    key = "owner/alpha"
    upstream = metadata / "apm_modules" / key
    _write(upstream / ".claude-plugin/plugin.json", b'{"name":"alpha","version":"1.0.0"}')
    _write(upstream / "commands/status.md", b"old\n")
    _write(upstream / "README.md", b"old\n")
    normalize_plugin_directory(upstream, upstream / ".claude-plugin/plugin.json")
    write_marker(upstream, _COMMIT)
    digest = compute_package_hash(upstream)
    lock = LockFile()
    lock.set_content_hash_stream(framed=True)
    lock.add_dependency(
        LockedDependency(
            repo_url=key,
            resolved_commit=_COMMIT,
            resolved_ref="main",
            version="1.0.0",
            package_type="marketplace_plugin",
            content_hash=digest,
        )
    )
    lock_path = get_lockfile_path(metadata)
    lock.write(lock_path)
    patch = b"--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-old\n+patched\n"
    if opt_out:
        patch = patch.replace(b"-old", b"-absent")
    expected = b"old\n" if opt_out else b"patched\n"
    _write(metadata / "patches/alpha@main.patch", patch)
    with patched_source_image(
        upstream, VerifiedPackageSource(key, _COMMIT, digest), patch, allow_unused=opt_out
    ) as image:
        grants = {
            "retained-patch": image.image_hash,
            "patched-native": {pin_native_claude_source(image.path): image.image_hash},
        }
    (metadata / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": ["claude"],
                "dependencies": {"apm": [f"{key}#main"]},
                "patches": [
                    {"package": key, "path": "patches/alpha@main.patch", "allow_unused": opt_out}
                ],
                "executables": {"allow": {key: grants}},
            }
        ),
        encoding="utf-8",
    )
    deployed = home / ".agents/plugins/alpha/README.md"
    if export_first:
        manifest = metadata / "apm.yml"
        config = yaml.safe_load(manifest.read_bytes())
        del config["patches"]
        config["executables"] = {"allow": {key: {"plugin": pin_native_claude_source(upstream)}}}
        manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
        original = _run(["install", "--global"])
        assert original.exit_code == 0, original.output
        assert deployed.read_bytes() == b"old\n"
        deployed.write_bytes(b"patched\n")
        monkeypatch.chdir(metadata)
        assert _run(["audit", "--ci"]).exit_code != 0
        catalog = home / ".agents/plugins/.claude-plugin/marketplace.json"
        original_catalog = catalog.read_bytes()
        tampered = json.loads(original_catalog)
        tampered["plugins"].append(tampered["plugins"][0])
        catalog.write_text(json.dumps(tampered), encoding="utf-8")
        assert _run(["export-patch", "--keep"]).exit_code != 0
        assert "patches" not in yaml.safe_load(manifest.read_bytes())
        catalog.write_bytes(original_catalog)
        exported = _run(["export-patch", "--keep"])
        assert exported.exit_code == 0, exported.output
        config = yaml.safe_load(manifest.read_bytes())
        (entry,) = config["patches"]
        assert entry["package"] == key
        assert (metadata / entry["path"]).read_bytes().endswith(patch)
        config["executables"]["allow"][key].update(grants)
        manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    else:
        original_lock = lock_path.read_bytes()

        def fail_publication():
            assert deployed.read_bytes() == expected
            raise authority.LockfileCommitError("forced Claude lockfile publication failure")

        with monkeypatch.context() as injected:
            injected.setattr(authority, "flush_lockfile_writes", fail_publication)
            failed = _run(["install", "--global"])
        assert (
            failed.exit_code != 0 and "forced Claude lockfile publication failure" in failed.output
        )
        assert not deployed.exists()
        assert not (home / ".claude/settings.json").exists()
        assert lock_path.read_bytes() == original_lock

    installed = _run(["install", "--global"])
    assert installed.exit_code == 0, installed.output
    assert deployed.read_bytes() == expected
    assert (
        verify_patched_claude_deployment(key, policy=None).evidence.upstream_content_hash == digest
    )
    locked = LockFile.read(lock_path).dependencies[key]
    assert locked.patch.skipped is opt_out
    assert locked.content_hash == compute_package_hash(upstream)
    committed = lock_path.read_bytes()
    monkeypatch.chdir(metadata)
    for args in (
        ["audit"],
        ["audit", "--ci"],
        ["install", "--frozen", "--global"],
    ):
        result = _run(args)
        assert result.exit_code == 0, result.output
        assert lock_path.read_bytes() == committed

    if remove:
        manifest = metadata / "apm.yml"
        config = yaml.safe_load(manifest.read_bytes())
        config.pop("patches")
        config["executables"]["allow"][key] = {"plugin": pin_native_claude_source(upstream)}
        manifest.write_text(yaml.safe_dump(config), encoding="utf-8")

        def fail_removal_publication():
            assert deployed.read_bytes() == b"old\n"
            raise authority.LockfileCommitError("forced Claude removal publication failure")

        with monkeypatch.context() as injected:
            injected.setattr(authority, "flush_lockfile_writes", fail_removal_publication)
            failed = _run(["install", "--global"])
        assert failed.exit_code != 0, failed.output
        assert "forced Claude removal publication failure" in failed.output
        assert deployed.read_bytes() == b"patched\n"
        assert lock_path.read_bytes() == committed
        for args in (
            ["install", "--global"],
            ["audit"],
            ["audit", "--ci"],
            ["install", "--global", "--frozen"],
            ["install", "--global"],
        ):
            result = _run(args)
            assert result.exit_code == 0, result.output
        restored = LockFile.read(lock_path).dependencies[key]
        assert restored.patch is None
        assert restored.content_hash == digest
        assert restored.native_plugin is not None
        assert deployed.read_bytes() == b"old\n"
        return

    deployed.write_bytes(b"drift\n")
    for args in (["audit"], ["audit", "--ci"], ["install", "--frozen", "--global"]):
        result = _run(args)
        assert result.exit_code != 0, result.output
        assert deployed.read_bytes() == b"drift\n"
        assert lock_path.read_bytes() == committed
    recovered = _run(["install", "--global"])
    assert recovered.exit_code == 0, recovered.output
    assert deployed.read_bytes() == expected


@pytest.mark.parametrize("opt_out", [False, True], ids=["applied", "opt-out"])
def test_retained_copilot_canvas_cli(keep_project, project, monkeypatch, opt_out):
    from apm_cli.commands.export_patch import _unified_diff
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    assert root == keep_project
    monkeypatch.setenv("APM_HOME", str(root / "isolated-apm-home"))
    assert _run(["experimental", "enable", "canvas"]).exit_code == 0
    (root / _DEPLOYED).write_bytes(_ORIGINAL)
    key = "testorg/testpkg"
    relative = ".apm/extensions/board/extension.mjs"
    before, after = "export default {};\n", "export default {name: 'board'};\n"
    _write(upstream / relative, before.encode())
    preimage = "export default null;\n" if opt_out else before
    patch = _unified_diff(preimage, after, relative).encode()
    _write(root / "patches/canvas@main.patch", patch)
    digest = compute_package_hash(upstream)
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    lock.dependencies[key].content_hash = digest
    lock.write(lock_path)
    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_bytes())
    data["patches"] = [
        {"package": key, "path": "patches/canvas@main.patch", "allow_unused": opt_out}
    ]
    with patched_source_image(
        upstream, VerifiedPackageSource(key, _COMMIT, digest), patch, allow_unused=opt_out
    ) as image:
        data["executables"] = {"allow": {key: {"canvas": True, "retained-patch": image.image_hash}}}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    result = _run(["install"])
    assert result.exit_code == 0, result.output
    deployed = root / ".github/extensions/board/extension.mjs"
    assert deployed.read_bytes() == (before if opt_out else after).encode()
    row = LockFile.read(lock_path).dependencies[key]
    assert row.deployed_file_hashes[deployed.relative_to(root).as_posix()] == compute_file_hash(
        deployed
    )
    assert row.patch.skipped is opt_out
    assert row.content_hash == compute_package_hash(upstream) == digest
    for args in (["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, result.output
    if opt_out:
        return
    deployed.write_bytes(b"drift\n")
    assert "Drift detected" in _run(["audit"]).output
    assert _run(["audit", "--ci"]).exit_code != 0
    assert _run(["install", "--frozen"]).exit_code != 0
    deployed.write_bytes(after.encode())
    data.pop("patches")
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    for args in (["install"], ["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, (args, result.output)
    restored = LockFile.read(lock_path).dependencies[key]
    assert restored.patch is None
    assert deployed.read_bytes() == before.encode()
    assert restored.deployed_file_hashes[
        deployed.relative_to(root).as_posix()
    ] == compute_file_hash(deployed)


@pytest.mark.parametrize(("shell", "script_name"), [("bash", "run.sh"), ("powershell", "run.ps1")])
@pytest.mark.parametrize(
    ("edit_script", "opt_out"),
    [(False, False), (True, False), (True, True)],
    ids=["config", "script", "script-opt-out"],
)
def test_retained_copilot_hook_cli(keep_project, project, shell, script_name, edit_script, opt_out):
    from apm_cli.commands.export_patch import _unified_diff
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    assert root == keep_project
    (root / _DEPLOYED).write_bytes(_ORIGINAL)
    key = "testorg/testpkg"
    relative = ".apm/hooks/check.json"
    script_relative = f".apm/hooks/{script_name}"
    original = f'{{"hooks":{{"preToolUse":[{{"type":"command","{shell}":"echo original"}}]}}}}\n'
    rewritten = original.replace("echo original", f"./{script_name}")
    upstream_script = "echo fixture\n"
    script = "echo patched fixture\n" if edit_script else upstream_script
    _write(upstream / relative, (rewritten if edit_script else original).encode())
    _write(upstream / script_relative, upstream_script.encode())
    digest = compute_package_hash(upstream)
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    lock.dependencies[key].content_hash = digest
    lock.write(lock_path)
    preimage = "echo absent\n" if opt_out else upstream_script
    patch = (
        _unified_diff(preimage, script, script_relative)
        if edit_script
        else _unified_diff(original, rewritten, relative)
    ).encode()
    _write(root / "patches/hooks@main.patch", patch)
    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_bytes())
    data["patches"] = [
        {"package": key, "path": "patches/hooks@main.patch", "allow_unused": opt_out}
    ]
    with patched_source_image(
        upstream, VerifiedPackageSource(key, _COMMIT, digest), patch, allow_unused=opt_out
    ) as image:
        data["executables"] = {"allow": {key: {"hooks": True, "retained-patch": image.image_hash}}}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    consent = manifest.read_bytes()
    data["executables"]["allow"][key].pop("hooks")
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    denied = _run(["install"])
    assert denied.exit_code != 0
    assert not (root / ".github/hooks").exists()
    manifest.write_bytes(consent)

    result = _run(["install"])
    assert result.exit_code == 0, result.output
    (deployed,) = (root / ".github/hooks").glob("*.json")
    (deployed_script,) = (root / ".github/hooks").rglob(script_name)
    assert deployed_script.read_bytes() == (upstream_script if opt_out else script).encode()
    assert deployed_script.relative_to(root).as_posix().encode() in deployed.read_bytes()
    row = LockFile.read(lock_path).dependencies[key]
    assert row.deployed_file_hashes[deployed.relative_to(root).as_posix()] == compute_file_hash(
        deployed
    )
    assert row.deployed_file_hashes[
        deployed_script.relative_to(root).as_posix()
    ] == compute_file_hash(deployed_script)
    assert row.patch.skipped is opt_out
    assert row.content_hash == compute_package_hash(upstream) == digest
    for args in (["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, result.output
    if opt_out:
        return
    committed = lock_path.read_bytes()
    deployed_script.write_bytes(b"drift\n")
    audit = _run(["audit"])
    assert "Drift detected" in audit.output and script_name in audit.output
    for args in (["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code != 0, result.output
        assert deployed_script.read_bytes() == b"drift\n"
        assert lock_path.read_bytes() == committed
    deployed_script.write_bytes(script.encode())
    data = yaml.safe_load(consent)
    data.pop("patches")
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    for args in (["install"], ["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, (args, result.output)
    restored = LockFile.read(lock_path).dependencies[key]
    assert restored.patch is None
    (config_relative,) = (
        path
        for path in restored.deployed_file_hashes
        if path.startswith(".github/hooks/") and path.endswith(".json")
    )
    config_file = root / config_relative
    assert restored.deployed_file_hashes[config_relative] == compute_file_hash(config_file)
    assert not deployed.exists()
    assert not deployed_script.exists()
    if edit_script:
        (script_relative,) = (
            path for path in restored.deployed_file_hashes if path.endswith(f"/{script_name}")
        )
        restored_script = root / script_relative
        assert restored_script.read_bytes() == upstream_script.encode()
        assert restored_script.relative_to(root).as_posix().encode() in config_file.read_bytes()
    else:
        assert b"echo original" in config_file.read_bytes()


def test_keep_publishes_distinct_instruction_owners(
    keep_project: Path, project: tuple[Path, Path]
) -> None:
    from dataclasses import replace

    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    assert root == keep_project
    second = upstream.parent / "second"
    shutil.copytree(upstream, second)
    (second / _SOURCE_REL).rename(second / _SOURCE_REL.replace("std.", "other."))
    other = _DEPLOYED.replace("std.", "other.")
    _write(root / other, _EDITED.replace(b"rule two", b"other edit"))
    manifest = root / "apm.yml"
    config = yaml.safe_load(manifest.read_bytes())
    config["dependencies"]["apm"].append("testorg/second#main")
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    original = lock.dependencies["testorg/testpkg"]
    original.content_hash = compute_package_hash(upstream)
    lock.add_dependency(
        replace(
            original,
            repo_url="testorg/second",
            deployed_files=[other],
            content_hash=compute_package_hash(second),
        )
    )
    lock.write(lock_path)
    for args in (
        ["export-patch", "--keep"],
        ["install"],
        ["audit", "--ci"],
        ["install", "--frozen"],
    ):
        result = _run(args)
        assert result.exit_code == 0, result.output
    rows = LockFile.read(lock_path).dependencies
    for key, source, relative in (
        ("testorg/testpkg", upstream, _DEPLOYED),
        ("testorg/second", second, other),
    ):
        assert rows[key].patch.package == key
        assert rows[key].content_hash == compute_package_hash(source)
        assert rows[key].deployed_file_hashes == {relative: compute_file_hash(root / relative)}

    config = yaml.safe_load(manifest.read_bytes())
    config["patches"] = [
        patch for patch in config["patches"] if patch["package"] != "testorg/second"
    ]
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    for args in (["install"], ["audit"], ["audit", "--ci"], ["install", "--frozen"]):
        result = _run(args)
        assert result.exit_code == 0, (args, result.output)
    restored = LockFile.read(lock_path).dependencies
    assert restored["testorg/testpkg"].patch == rows["testorg/testpkg"].patch
    assert restored["testorg/second"].patch is None
    assert (root / _DEPLOYED).read_bytes() == _EDITED
    assert (root / other).read_bytes() == _ORIGINAL


@pytest.mark.parametrize("failure", [OSError, KeyboardInterrupt])
def test_receipt_settlement_failure_is_recoverable(
    keep_project: Path,
    project: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    failure: type[BaseException],
) -> None:
    from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
    from apm_cli.integration import write_seam
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    assert root == keep_project
    lock_path = get_lockfile_path(root)
    lock = LockFile.read(lock_path)
    lock.set_content_hash_stream(framed=True)
    digest = compute_package_hash(upstream)
    lock.dependencies["testorg/testpkg"].content_hash = digest
    lock.write(lock_path)
    assert _run(["export-patch", "--keep"]).exit_code == 0
    deployed = root / _DEPLOYED
    deployed.unlink()
    prior_lock = lock_path.read_bytes()
    receipts: list[Path] = []

    original_flush = DeploymentMaterializationSession.flush
    atomic_write = write_seam.atomic_write_text

    def fail_settlement(session):
        assert lock_path.read_bytes() != prior_lock
        locked = LockFile.read(lock_path)
        row = locked.get_dependency("testorg/testpkg")
        assert row.patch is not None
        assert row.deployed_file_hashes[_DEPLOYED] == compute_file_hash(deployed)
        receipts.append(session.state_path)
        assert not session.state_path.exists()
        if failure is KeyboardInterrupt:
            raise KeyboardInterrupt("controlled interruption before receipt settlement")
        return original_flush(session)

    def fail_receipt_write(path, *args, **kwargs):
        if path in receipts:
            raise OSError("controlled durable receipt publication failure")
        return atomic_write(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(DeploymentMaterializationSession, "flush", fail_settlement)
        scoped.setattr(write_seam, "atomic_write_text", fail_receipt_write)
        failed = _run(["install"])
        assert failed.exit_code != 0, failed.output

    assert len(receipts) == 1
    assert not receipts[0].exists()
    assert deployed.read_bytes() == _EDITED
    assert compute_package_hash(upstream) == digest
    committed = lock_path.read_bytes()
    audited = _run(["audit", "--ci"])
    assert audited.exit_code == 0, audited.output
    assert not receipts[0].exists()
    resumed = _run(["install"])
    assert resumed.exit_code == 0, resumed.output
    assert receipts[0].is_file()
    assert lock_path.read_bytes() == committed


@pytest.mark.parametrize("fail_in_template", [False, True])
def test_install_pipeline_routes_effective_source(
    keep_project: Path,
    project: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    fail_in_template: bool,
) -> None:
    from apm_cli.install import commit_gate, patch_preparation
    from apm_cli.install.errors import DirectDependencyError
    from apm_cli.install.phases import integrate, services
    from apm_cli.install.phases.lockfile import LockfileBuilder
    from apm_cli.utils.content_hash import compute_package_hash

    root, upstream = project
    assert root == keep_project
    digest = compute_package_hash(upstream)
    lockfile = get_lockfile_path(root)
    lock = LockFile.read(lockfile)
    assert lock is not None
    lock.set_content_hash_stream(framed=True)
    lock.dependencies["testorg/testpkg"].content_hash = digest
    lock.write(lockfile)
    assert _run(["export-patch", "--keep"]).exit_code == 0
    before = lockfile.read_bytes()
    (root / _DEPLOYED).unlink()
    images: list[Path] = []
    template = integrate.run_integration_template

    def observe_template(source, *, materialization, deployment_plan):
        image = materialization.install_path
        assert image != upstream
        assert (image / _SOURCE_REL).read_bytes() == _EDITED
        assert source.install_path == upstream
        assert materialization.patch_evidence.upstream_content_hash == digest
        assert source.ctx.effective_patch_sources[source.dep_key].path == image
        images.append(image)
        if fail_in_template:
            raise DirectDependencyError("controlled integration failure")
        return template(source, materialization=materialization, deployment_plan=deployment_plan)

    from apm_cli.install import service_integration

    observed_services: list[Path] = []

    def observe_services(ctx, *, effective_sources, **options):
        from apm_cli.install.service_integration import ServiceIntegrationResult

        image = effective_sources["testorg/testpkg"].path
        assert (image / _SOURCE_REL).read_bytes() == _EDITED
        observed_services.append(image)
        return ServiceIntegrationResult(0, 0, None)

    def stop_before_lockfile(self):
        assert not fail_in_template
        assert (images[0] / _SOURCE_REL).read_bytes() == _EDITED
        assert (root / _DEPLOYED).read_bytes() == _EDITED
        services.run(self.ctx)
        assert self.ctx.service_failure is None
        raise DirectDependencyError("controlled publication stop")

    monkeypatch.setattr(patch_preparation, "refuse_patch_activation", lambda keys: None)
    monkeypatch.setattr(integrate, "run_integration_template", observe_template)
    monkeypatch.setattr(LockfileBuilder, "build_and_save", stop_before_lockfile)
    monkeypatch.setattr(service_integration, "run_service_integrations", observe_services)
    policy_images: list[Path] = []

    def observe_policy(ctx, prospective, *, effective_sources=None):
        image = effective_sources["testorg/testpkg"]
        row = prospective.get_dependency("testorg/testpkg")
        assert row.content_hash == digest
        assert row.patch == image.evidence.record
        assert (image.path / _SOURCE_REL).read_bytes() == _EDITED
        policy_images.append(image.path)

    monkeypatch.setattr(commit_gate, "_check_merged_mcp_policy", observe_policy)
    result = _run(["install", "--no-policy"])
    assert result.exit_code == 1, result.output
    expected = (
        "controlled integration failure" if fail_in_template else "controlled publication stop"
    )
    assert expected in " ".join(result.output.split())
    assert len(images) == 1
    assert policy_images == [images[0], images[0]]
    assert observed_services == ([] if fail_in_template else images)
    assert not images[0].exists()
    assert compute_package_hash(upstream) == digest
    assert lockfile.read_bytes() == before
    assert not (root / _DEPLOYED).exists()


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
        context.setattr(_patch_publication, "write_yaml_text_atomic", fail_write)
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


def test_cli_export_applies_to_verified_source_image(
    project: tuple[Path, Path],
) -> None:
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
    from apm_cli.utils.content_hash import compute_package_hash

    root, upstream = project
    (root / _DEPLOYED).write_bytes(_EDITED)
    result = _run(["export-patch"])
    assert result.exit_code == 0, result.output
    artifact = root / "patches/testorg__testpkg@main.patch"
    evidence = VerifiedPackageSource("testorg/testpkg", _COMMIT, compute_package_hash(upstream))
    with patched_source_image(upstream, evidence, artifact.read_bytes()) as image:
        assert (image.path / _SOURCE_REL).read_bytes() == _EDITED
    assert (upstream / _SOURCE_REL).read_bytes() == _ORIGINAL
    assert compute_package_hash(upstream) == evidence.content_hash


def _locked_patch_fixture(project: tuple[Path, Path]) -> tuple[Path, Path, Path]:
    from apm_cli.commands.export_patch import _unified_diff
    from apm_cli.deps.patch_evidence import LockedPatchEvidence
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    root, upstream = project
    manifest = root / "apm.yml"
    with manifest.open("ab") as stream:
        stream.write(
            b"dependencies: {apm: ['testorg/testpkg#main']}\n"
            b"patches: [{package: testorg/testpkg, path: patches/rules.patch}]\n"
        )
    patch = root / "patches/rules.patch"
    patch.parent.mkdir()
    text = "# Exact patch artifact\n" + _unified_diff(
        _ORIGINAL.decode(), _EDITED.decode(), _SOURCE_REL
    )
    patch.write_bytes(text.encode())
    locked_path = get_lockfile_path(root)
    lock = LockFile.read(locked_path)
    assert lock is not None
    lock.set_content_hash_stream(framed=True)
    dependency = lock.dependencies["testorg/testpkg"]
    original_hash = compute_package_hash(upstream)
    dependency.content_hash = original_hash
    with patched_source_image(
        upstream,
        VerifiedPackageSource("testorg/testpkg", _COMMIT, original_hash),
        patch.read_bytes(),
    ) as image:
        dependency.patch = LockedPatchEvidence(
            "testorg/testpkg", "patches/rules.patch", image.patch_hash, image.image_hash
        )
    deployed = root / _DEPLOYED
    deployed.write_bytes(_EDITED)
    dependency.deployed_file_hashes = {_DEPLOYED: compute_file_hash(deployed)}
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    DeploymentLedgerCodec.invalidate_legacy_projection(lock)
    lock.write(locked_path)
    return patch, deployed, locked_path


@pytest.mark.parametrize("cold", [False, True], ids=["warm", "cold"])
def test_audit_ci_replays_locked_patch_read_only(
    project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, cold: bool
) -> None:
    from apm_cli.deps.github_downloader import GitHubPackageDownloader

    root, upstream = project
    patch, deployed, locked = _locked_patch_fixture(project)
    snapshot = [path.read_bytes() for path in (patch, deployed, locked, root / "apm.yml")]
    downloaded: list[Path] = []
    if cold:
        source = root.parent / "pristine"
        upstream.rename(source)

        def download(self: object, ref: object, candidate: Path) -> None:
            assert not candidate.is_relative_to(root / "apm_modules")
            downloaded.append(candidate)
            shutil.copytree(source, candidate)

        monkeypatch.setattr(GitHubPackageDownloader, "download_package", download)
    result = _run(["audit", "--ci", "--no-policy", "--format", "json"])
    assert result.exit_code == 0, result.output
    assert "no drift detected against lockfile" in result.output
    assert bool(downloaded) is cold
    assert [path.read_bytes() for path in (patch, deployed, locked, root / "apm.yml")] == snapshot
    if cold:
        assert not upstream.exists()
    else:
        assert (upstream / _SOURCE_REL).read_bytes() == _ORIGINAL


@pytest.mark.parametrize(
    ("variation", "diagnostic"),
    [
        ("artifact", "retained patch bytes differ"),
        ("missing-artifact", "Cannot read retained patch"),
        ("registration", "retained patch registration is missing"),
        ("upstream", "upstream source integrity or availability failed"),
        ("missing-upstream", "upstream source integrity or availability failed"),
        ("fingerprint", "reconstructed patched-image fingerprint mismatch"),
        ("preimage", "Retained patch application failed"),
        ("no-claim", "missing hashed deployment claim"),
        ("drift", "drift detected"),
    ],
)
def test_audit_reports_retained_patch_boundary(
    project: tuple[Path, Path], variation: str, diagnostic: str
) -> None:
    import hashlib
    from dataclasses import replace

    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    root, upstream = project
    patch, deployed, locked = _locked_patch_fixture(project)
    args = ["audit", "--ci", "--no-policy", "--format", "json"]
    if variation == "artifact":
        patch.write_bytes(patch.read_bytes().replace(b"artifact\n", b"artifact\r\n"))
    elif variation == "missing-artifact":
        patch.unlink()
    elif variation == "registration":
        manifest = root / "apm.yml"
        manifest.write_bytes(manifest.read_bytes().split(b"patches:", 1)[0])
    elif variation == "upstream":
        (upstream / _SOURCE_REL).write_bytes(b"tampered\n")
    elif variation == "missing-upstream":
        upstream.rename(root.parent / "pristine")
        args = ["audit", "--format", "json"]
    elif variation == "drift":
        deployed.write_bytes(_EDITED + b"unexpected edit\n")
    else:
        lock = LockFile.read(locked)
        assert lock is not None
        dep = lock.dependencies["testorg/testpkg"]
        assert dep.patch is not None
        if variation == "fingerprint":
            dep.patch = replace(dep.patch, image_hash="sha256:" + "0" * 64)
        elif variation == "preimage":
            data = patch.read_bytes().replace(b" rule one", b" absent line")
            patch.write_bytes(data)
            dep.patch = replace(dep.patch, hash=f"sha256:{hashlib.sha256(data).hexdigest()}")
        else:
            dep.deployed_file_hashes = {}
            DeploymentLedgerCodec.invalidate_legacy_projection(lock)
        lock.write(locked)

    original = locked.read_bytes()
    result = _run(args)
    assert result.exit_code != 0, result.output
    assert diagnostic in " ".join(result.output.split()), result.output
    assert locked.read_bytes() == original


def test_frozen_retained_patch_preserves_locked_evidence(project: tuple[Path, Path]) -> None:
    root, upstream = project
    patch, deployed, locked = _locked_patch_fixture(project)
    files = (patch, deployed, locked, root / "apm.yml", upstream / _SOURCE_REL)
    before = [path.read_bytes() for path in files]
    result = _run(["install", "--frozen", "--no-policy"])
    assert result.exit_code == 0, result.output
    assert [path.read_bytes() for path in files] == before


def test_audit_ci_respects_retained_patch_policy(project: tuple[Path, Path]) -> None:
    root, _ = project
    _locked_patch_fixture(project)
    policy = root / "apm-policy.yml"
    policy.write_bytes(b"enforcement: block\ndependencies: {deny_patched: true}\n")
    result = _run(["audit", "--ci", "--policy", str(policy), "--format", "json"])
    assert result.exit_code == 1, result.output
    assert "Policy forbids retained dependency patches" in result.output


def test_audit_ci_reports_malformed_patch_evidence(project: tuple[Path, Path]) -> None:
    _, _, locked = _locked_patch_fixture(project)
    data = yaml.safe_load(locked.read_bytes())
    data["dependencies"][0]["patch"]["image_hash"] = "not a digest"
    locked.write_bytes(yaml.safe_dump(data).encode())
    result = _run(["audit", "--ci", "--no-policy", "--format", "json"])
    assert result.exit_code == 1, result.output
    assert "Invalid patch evidence" in result.output


def test_ci_replay_keeps_verified_service_sources_in_scratch(
    project: tuple[Path, Path],
) -> None:
    from apm_cli.install.audit_replay import prepare_ci_audit_replay

    root, upstream = project
    _locked_patch_fixture(project)
    replay = prepare_ci_audit_replay(root, policy_provider=lambda: None)
    assert replay.service_sources is not None
    source = replay.service_sources["testorg/testpkg"]
    assert source.path.is_relative_to(replay.scratch_root)
    assert source.path != upstream
    assert (source.path / _SOURCE_REL).read_bytes() == _EDITED
    assert (upstream / _SOURCE_REL).read_bytes() == _ORIGINAL


def test_retained_executable_consent_cli_and_read_only_audit(
    project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.deps.patch_evidence import LockedPatchEvidence
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image

    root, upstream = project
    patch, _, lock_path = _locked_patch_fixture(project)
    key = "testorg/testpkg"
    patch.write_bytes(
        patch.read_bytes()
        + b'--- /dev/null\n+++ b/.apm/hooks/hooks.json\n@@ -0,0 +1 @@\n+{"hooks": {}}\n'
    )
    lock = LockFile.read(lock_path)
    dependency = lock.dependencies[key]
    with patched_source_image(
        upstream, VerifiedPackageSource(key, _COMMIT, dependency.content_hash), patch.read_bytes()
    ) as image:
        dependency.patch = LockedPatchEvidence(
            key, "patches/rules.patch", image.patch_hash, image.image_hash
        )
        expected = image.image_hash
    lock.write(lock_path)
    manifest = root / "apm.yml"
    approval = ["approve", "--retained-patch", key]
    # This lock records the hook as withheld by the ordinary executable gate.
    # The image pin leaves the existing gate and deployment evidence intact.
    with manifest.open("ab") as stream:
        stream.write(b"executables: {}\n")
    monkeypatch.setenv("CI", "true")
    original = manifest.read_bytes()
    assert _run(approval).exit_code == 1
    denied = _run(["audit", "--ci"])
    assert denied.exit_code == 1, denied.output
    assert "content-bound executable consent" in denied.output
    assert manifest.read_bytes() == original

    monkeypatch.delenv("CI")
    monkeypatch.setattr("apm_cli.security.executables._is_interactive", lambda: True)
    declined = CliRunner().invoke(cli, approval, input="n\n", catch_exceptions=False)
    assert declined.exit_code == 0, declined.output
    assert manifest.read_bytes() == original

    result = CliRunner().invoke(cli, approval, input="y\n", catch_exceptions=False)
    assert result.exit_code == 0, result.output
    approved = manifest.read_bytes()
    from apm_cli.security.executables import project_executables_gate_enabled

    data = yaml.safe_load(approved)
    assert data["executables"]["allow"][key]["retained-patch"] == expected
    assert project_executables_gate_enabled(data)
    assert not project_executables_gate_enabled(
        {"executables": {"allow": data["executables"]["allow"]}}
    )

    monkeypatch.setenv("CI", "true")
    audit = _run(["audit", "--ci"])
    assert "content-bound executable consent" not in audit.output
    assert audit.exit_code == 0, audit.output
    assert manifest.read_bytes() == approved
    assert not (upstream / ".apm/hooks").exists()
    assert _run(["install", "--frozen"]).exit_code == 1
    assert manifest.read_bytes() == approved

    result = _run(["deny", key])
    assert result.exit_code == 0, result.output
    denied_manifest = manifest.read_bytes()
    denied = _run(["audit", "--ci"])
    assert denied.exit_code == 1, denied.output
    assert "executable content is denied" in denied.output
    assert manifest.read_bytes() == denied_manifest

    manifest.write_bytes(original)
    revoked = _run(["audit", "--ci"])
    assert revoked.exit_code == 1, revoked.output
    assert "content-bound executable consent" in revoked.output


def test_native_retained_approval_requires_two_confirmations(project, monkeypatch):
    from apm_cli.deps.patch_evidence import LockedPatchEvidence
    from apm_cli.install.patch_preparation import load_patch_intents
    from apm_cli.security.trust_fingerprint import native_plugin_fingerprint
    from apm_cli.utils.content_hash import compute_package_hash

    root, upstream = project
    patch, _, locked = _locked_patch_fixture(project)
    (upstream / "apm.yml").unlink()
    (upstream / _SOURCE_REL).unlink()
    _write(upstream / ".claude-plugin/plugin.json", b'{"name": "tool"}')
    _write(upstream / "commands/status.md", b"old\n")
    patch.write_bytes(
        b"--- a/commands/status.md\n+++ b/commands/status.md\n@@ -1 +1 @@\n-old\n+new\n"
    )
    key = "testorg/testpkg"
    lock = LockFile.read(locked)
    dependency = lock.dependencies[key]
    dependency.content_hash = compute_package_hash(upstream)
    dependency.patch = None
    lock.write(locked)
    upstream_pin = native_plugin_fingerprint(upstream)
    manifest = root / "apm.yml"
    with manifest.open("a", encoding="utf-8") as stream:
        stream.write(f"executables: {{allow: {{{key}: {{plugin: '{upstream_pin}'}}}}}}\n")
    original = manifest.read_bytes()
    monkeypatch.setattr("apm_cli.security.executables._is_interactive", lambda: True)
    args = ["approve", "--retained-patch", key]
    policy = root / "apm-policy.yml"
    policy.write_bytes(b"enforcement: block\ndependencies: {deny_patched: true}\n")
    from apm_cli.policy.parser import load_policy

    with monkeypatch.context() as scoped:
        scoped.setattr(
            "apm_cli.commands.approve._load_org_policy", lambda *a, **kw: load_policy(policy)[0]
        )
        denied = CliRunner().invoke(cli, args, input="y\ny\n", catch_exceptions=False)
    assert denied.exit_code == 1, denied.output
    assert "Policy forbids retained dependency patches" in denied.output
    assert manifest.read_bytes() == original
    policy.unlink()
    declined = CliRunner().invoke(cli, args, input="y\nn\n", catch_exceptions=False)
    assert declined.exit_code == 0, declined.output
    assert "Approve this exact native payload separately?" in declined.output
    assert manifest.read_bytes() == original
    approved = CliRunner().invoke(cli, args, input="y\ny\n", catch_exceptions=False)
    assert approved.exit_code == 0, approved.output
    stored = yaml.safe_load(manifest.read_bytes())["executables"]["allow"][key]
    assert stored["plugin"] == upstream_pin
    assert list(stored["patched-native"].values()) == [stored["retained-patch"]]
    assert upstream_pin not in stored["patched-native"]
    assert (upstream / "commands/status.md").read_bytes() == b"old\n"
    intent = load_patch_intents(root)[key]
    dependency.patch = LockedPatchEvidence(
        key, intent.path, intent.digest, stored["retained-patch"]
    )
    lock.write(locked)
    approved_manifest = manifest.read_bytes()
    audit = _run(["audit", "--ci"])
    assert audit.exit_code == 1, audit.output
    assert "native image verification is pending" in audit.output
    assert manifest.read_bytes() == approved_manifest
    assert _run(["install", "--frozen"]).exit_code == 1
    assert manifest.read_bytes() == approved_manifest
