"""Unit tests for ``InstallService.enforce_frozen``.

Issue: https://github.com/microsoft/apm/issues/1203 (P0).
The no-rewrite half (req-lk-006) is issue #2379.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile, suppress_lockfile_writes
from apm_cli.install.errors import FrozenInstallError, frozen_install_tip
from apm_cli.install.request import InstallRequest
from apm_cli.install.service import InstallService, _outermost, resolve_frozen
from apm_cli.models.dependency.reference import DependencyReference


def _build_lockfile(deps: list[LockedDependency]) -> LockFile:
    lock = LockFile(
        lockfile_version="1",
        generated_at="2025-01-01T00:00:00+00:00",
        apm_version="0.0.0",
    )
    for dep in deps:
        lock.add_dependency(dep)
    return lock


def _write_lockfile(project_dir: Path, deps: list[LockedDependency]) -> None:
    (project_dir / "apm.lock.yaml").write_text(_build_lockfile(deps).to_yaml())


def _write_apm_yml(project_dir: Path) -> None:
    (project_dir / "apm.yml").write_text("name: test\nversion: 1.0.0\n")


def _make_request(*, project_dir: Path, manifest_deps: list[DependencyReference]) -> InstallRequest:
    pkg = MagicMock()
    pkg.replace_rules = None
    pkg.package_path = project_dir / "apm.yml"
    pkg.get_apm_dependencies.return_value = manifest_deps
    pkg.get_dev_apm_dependencies.return_value = []
    pkg.get_all_mcp_dependencies.return_value = []
    return InstallRequest(apm_package=pkg, frozen=True)


class TestEnforceFrozen:
    def test_changed_replacement_table_refuses_before_content_verification(self, tmp_path: Path):
        from apm_cli.models.dependency.replacement import parse_replace_block

        _write_apm_yml(tmp_path)
        _write_lockfile(tmp_path, [])
        before = (tmp_path / "apm.lock.yaml").read_bytes()
        request = _make_request(project_dir=tmp_path, manifest_deps=[])
        request.apm_package.replace_rules = parse_replace_block(
            [
                {
                    "for": {"git": "https://github.com/example/unused"},
                    "with": {"path": "../never-present"},
                }
            ]
        )
        with (
            patch.object(InstallService, "_verify_frozen_local_content") as verify,
            pytest.raises(FrozenInstallError, match="replacement rules"),
        ):
            InstallService.enforce_frozen(request)
        verify.assert_not_called()
        assert (tmp_path / "apm.lock.yaml").read_bytes() == before

    def test_raises_when_lockfile_missing(self, tmp_path: Path):
        _write_apm_yml(tmp_path)
        req = _make_request(project_dir=tmp_path, manifest_deps=[])

        with pytest.raises(FrozenInstallError, match=r"requires apm\.lock\.yaml"):
            InstallService.enforce_frozen(req)

    def test_raises_when_manifest_dep_missing_from_lockfile(self, tmp_path: Path):
        _write_apm_yml(tmp_path)
        _write_lockfile(tmp_path, [])
        dep = DependencyReference(repo_url="https://github.com/declared/r")
        req = _make_request(project_dir=tmp_path, manifest_deps=[dep])

        with pytest.raises(FrozenInstallError, match="out of sync") as exc_info:
            InstallService.enforce_frozen(req)

        assert any("declared/r" in r for r in exc_info.value.reasons)

    def test_succeeds_when_lockfile_has_all_manifest_deps(self, tmp_path: Path):
        _write_apm_yml(tmp_path)
        _write_lockfile(
            tmp_path,
            [
                LockedDependency(
                    repo_url="https://github.com/o/r",
                    resolved_ref="main",
                    resolved_commit="a" * 40,
                    depth=1,
                ),
            ],
        )
        dep = DependencyReference(repo_url="https://github.com/o/r", reference="main")
        req = _make_request(project_dir=tmp_path, manifest_deps=[dep])

        InstallService.enforce_frozen(req)

    def test_conflict_markers_fail_closed_with_a_manual_next_step(self, tmp_path: Path):
        """#2979: --frozen names the conflict and never rewrites the file."""
        _write_apm_yml(tmp_path)
        conflicted = (
            "lockfile_version: '1'\n"
            "<<<<<<< HEAD\n"
            "dependencies: []\n"
            "=======\n"
            "dependencies:\n"
            "- repo_url: example/x\n"
            ">>>>>>> feature\n"
        )
        (tmp_path / "apm.lock.yaml").write_text(conflicted)
        req = _make_request(project_dir=tmp_path, manifest_deps=[])

        with pytest.raises(FrozenInstallError, match="conflict markers") as exc_info:
            InstallService.enforce_frozen(req)

        message = str(exc_info.value)
        assert "restore a known-good lockfile" in message
        assert message.count("retry your original command") == 1
        assert "For CI, commit the resolved lockfile." in message
        assert "re-running the frozen install" not in message
        assert frozen_install_tip(exc_info.value) == ""
        assert (tmp_path / "apm.lock.yaml").read_text() == conflicted

    def test_frozen_conflict_message_reuses_the_canonical_diagnostic(self, tmp_path: Path):
        """--frozen frames the canonical error rather than restating it.

        Two authorities for one diagnostic drift silently when either changes.
        """
        from apm_cli.deps.lockfile import LockFile, LockfileConflictError

        _write_apm_yml(tmp_path)
        lockfile_path = tmp_path / "apm.lock.yaml"
        lockfile_path.write_text(
            "lockfile_version: '1'\n<<<<<<< HEAD\ndependencies: []\n"
            "=======\ndependencies: []\n>>>>>>> feature\n"
        )
        req = _make_request(project_dir=tmp_path, manifest_deps=[])

        with pytest.raises(LockfileConflictError) as canonical:
            LockFile.read(lockfile_path)
        with pytest.raises(FrozenInstallError) as frozen:
            InstallService.enforce_frozen(req)

        assert str(canonical.value) in str(frozen.value)

    def test_corrupt_lockfile_names_a_manual_next_step(self, tmp_path: Path):
        _write_apm_yml(tmp_path)
        corrupt = "lockfile_version: '1'\ndependencies: [\n"
        (tmp_path / "apm.lock.yaml").write_text(corrupt)
        req = _make_request(project_dir=tmp_path, manifest_deps=[])

        with pytest.raises(FrozenInstallError, match="could not read") as exc_info:
            InstallService.enforce_frozen(req)

        assert "restore" in str(exc_info.value), "the diagnostic MUST name a manual repair"
        assert frozen_install_tip(exc_info.value) == ""
        assert (tmp_path / "apm.lock.yaml").read_text() == corrupt

    def test_missing_lockfile_tip_does_not_point_at_unreadable_commands(self, tmp_path: Path):
        _write_apm_yml(tmp_path)
        req = _make_request(project_dir=tmp_path, manifest_deps=[])

        with pytest.raises(FrozenInstallError) as exc_info:
            InstallService.enforce_frozen(req)

        assert frozen_install_tip(exc_info.value) == ""

    def test_orphan_lockfile_entries_dont_fail(self, tmp_path: Path):
        """Mirrors npm ci: extra lock entries are tolerated; only direct deps must be present."""
        _write_apm_yml(tmp_path)
        _write_lockfile(
            tmp_path,
            [
                LockedDependency(
                    repo_url="https://github.com/o/r",
                    resolved_ref="main",
                    resolved_commit="a" * 40,
                    depth=1,
                ),
                LockedDependency(
                    repo_url="https://github.com/orphan/r",
                    resolved_ref="main",
                    resolved_commit="b" * 40,
                    depth=1,
                ),
            ],
        )
        dep = DependencyReference(repo_url="https://github.com/o/r", reference="main")
        req = _make_request(project_dir=tmp_path, manifest_deps=[dep])

        InstallService.enforce_frozen(req)

    def test_mixed_project_rejects_stale_locked_mcp_state(self, tmp_path: Path):
        from apm_cli.integration.mcp_config_view import CurrentMcpConfigView

        _write_apm_yml(tmp_path)
        locked_dep = LockedDependency(
            repo_url="https://github.com/o/r",
            resolved_ref="main",
            resolved_commit="a" * 40,
            depth=1,
        )
        _write_lockfile(tmp_path, [locked_dep])
        lock = LockFile.read(tmp_path / "apm.lock.yaml")
        assert lock is not None
        lock.mcp_servers = ["stale-mcp"]
        lock.mcp_configs = {"stale-mcp": {"name": "stale-mcp"}}
        lock.save(tmp_path / "apm.lock.yaml")
        dep = DependencyReference(repo_url="https://github.com/o/r", reference="main")
        req = _make_request(project_dir=tmp_path, manifest_deps=[dep])
        req.apm_package.get_all_mcp_dependencies.return_value = []
        current = CurrentMcpConfigView(
            dependencies=(),
            configs={},
            provenance={},
            problems=(),
        )

        with (
            patch.object(CurrentMcpConfigView, "derive", return_value=current),
            pytest.raises(FrozenInstallError, match="out of sync") as exc_info,
        ):
            InstallService.enforce_frozen(req)

        assert any("stale-mcp" in reason for reason in exc_info.value.reasons)

    @pytest.mark.parametrize("materialized", (True, False), ids=("warm", "cold"))
    def test_mcp_project_accepts_manifestless_repo_root_skill(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        materialized: bool,
    ) -> None:
        """A repo-root Claude skill is not frozen lockfile drift (#2443)."""
        from apm_cli.models.apm_package import APMPackage, clear_apm_yml_cache

        monkeypatch.chdir(tmp_path)
        (tmp_path / "apm.yml").write_text(
            "name: test\n"
            "version: 1.0.0\n"
            "dependencies:\n"
            "  apm:\n"
            "    - o/skill\n"
            "  mcp:\n"
            "    - name: some-mcp\n"
            "      registry: false\n"
            "      transport: stdio\n"
            "      command: some-mcp\n",
            encoding="utf-8",
        )
        clear_apm_yml_cache()
        package = APMPackage.from_apm_yml(tmp_path / "apm.yml")
        locked_dep = LockedDependency(
            repo_url="o/skill",
            resolved_commit="a" * 40,
            package_type="claude_skill",
            depth=1,
        )
        _write_lockfile(tmp_path, [locked_dep])
        lock = LockFile.read(tmp_path / "apm.lock.yaml")
        assert lock is not None
        server = package.get_all_mcp_dependencies()[0]
        lock.mcp_servers = [server.name]
        lock.mcp_configs = {server.name: server.to_dict()}
        lock.save(tmp_path / "apm.lock.yaml")
        skill_dir = locked_dep.to_dependency_ref().get_install_path(tmp_path / "apm_modules")
        if materialized:
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("# Skill\n", encoding="utf-8")

        logger = MagicMock()
        InstallService.enforce_frozen(
            InstallRequest(apm_package=package, frozen=True, logger=logger)
        )
        messages = [call.args[0] for call in logger.verbose_detail.call_args_list]
        assert any("Deferring cold-cache MCP verification" in message for message in messages) is (
            not materialized
        )


class TestEnforceFrozenColdCache:
    """Regression tests for #2456: --frozen on a cold cache with git apm_package deps."""

    def _make_git_apm_package_dep(self) -> LockedDependency:
        return LockedDependency(
            repo_url="owner/some-pkg",
            resolved_ref="v1.0.0",
            resolved_commit="a" * 40,
            package_type="apm_package",
            name="some-pkg",
            depth=1,
        )

    def test_cold_cache_git_apm_package_dep_passes(self, tmp_path: Path) -> None:
        """--frozen passes on a cold cache when a git apm_package dep dir is absent.

        Before the fix this raised FrozenInstallError with a McpSourceProblem
        because _collect_locked_dependencies could not read the absent apm.yml.
        """
        _write_apm_yml(tmp_path)
        dep = self._make_git_apm_package_dep()
        _write_lockfile(tmp_path, [dep])

        # Lockfile has MCP state (root-declared) to trigger the MCP check path.
        lock = LockFile.read(tmp_path / "apm.lock.yaml")
        assert lock is not None
        lock.mcp_servers = ["root-mcp"]
        lock.mcp_configs = {"root-mcp": {"name": "root-mcp"}}
        lock.save(tmp_path / "apm.lock.yaml")

        manifest_dep = DependencyReference(repo_url="owner/some-pkg", reference="v1.0.0")
        req = _make_request(project_dir=tmp_path, manifest_deps=[manifest_dep])
        # Root manifest declares the MCP server directly.
        from apm_cli.models.dependency.mcp import MCPDependency

        req.apm_package.get_all_mcp_dependencies.return_value = [MCPDependency(name="root-mcp")]

        # Must not raise: the absent apm_package dep dir is a cold-cache artifact.
        InstallService.enforce_frozen(req)

    def test_cold_cache_git_apm_package_with_own_mcp_passes(self, tmp_path: Path) -> None:
        """--frozen passes when the absent apm_package dep itself declared MCP.

        The dep's MCP servers are stored in lockfile.mcp_configs and will be
        hydrated by the frozen install.  They must not appear as lock_only drift.
        """
        _write_apm_yml(tmp_path)
        dep = self._make_git_apm_package_dep()
        dep_name = dep.to_dependency_ref().get_install_path(tmp_path / "apm_modules").name
        _write_lockfile(tmp_path, [dep])

        lock = LockFile.read(tmp_path / "apm.lock.yaml")
        assert lock is not None
        lock.mcp_servers = ["pkg-mcp"]
        lock.mcp_configs = {"pkg-mcp": {"name": "pkg-mcp"}}
        # Provenance marks the server as contributed by the absent package.
        lock.mcp_config_provenance = {"pkg-mcp": dep_name}
        lock.save(tmp_path / "apm.lock.yaml")

        manifest_dep = DependencyReference(repo_url="owner/some-pkg", reference="v1.0.0")
        req = _make_request(project_dir=tmp_path, manifest_deps=[manifest_dep])
        req.apm_package.get_all_mcp_dependencies.return_value = []

        # Must not raise: pkg-mcp is exclusively from the absent dep (cold cache).
        InstallService.enforce_frozen(req)

    def test_cold_cache_does_not_mask_real_mcp_drift_from_installed_dep(
        self, tmp_path: Path
    ) -> None:
        """Real MCP drift from an INSTALLED dep is still caught on cold cache.

        The cold-cache exemption only covers absent packages; installed packages
        with stale MCP in the lockfile must still fail.
        """
        from apm_cli.integration.mcp_config_view import CurrentMcpConfigView

        _write_apm_yml(tmp_path)
        absent_dep = self._make_git_apm_package_dep()
        _write_lockfile(tmp_path, [absent_dep])

        lock = LockFile.read(tmp_path / "apm.lock.yaml")
        assert lock is not None
        # stale-mcp has no provenance entry -> cannot be attributed to absent dep.
        lock.mcp_servers = ["stale-mcp"]
        lock.mcp_configs = {"stale-mcp": {"name": "stale-mcp"}}
        lock.mcp_config_provenance = {}
        lock.save(tmp_path / "apm.lock.yaml")

        manifest_dep = DependencyReference(repo_url="owner/some-pkg", reference="v1.0.0")
        req = _make_request(project_dir=tmp_path, manifest_deps=[manifest_dep])
        req.apm_package.get_all_mcp_dependencies.return_value = []
        current = CurrentMcpConfigView(
            dependencies=(),
            configs={},
            provenance={},
            problems=(),
            pending_packages=frozenset({absent_dep.get_unique_key()}),
        )

        with (
            patch.object(CurrentMcpConfigView, "derive", return_value=current),
            pytest.raises(FrozenInstallError, match="out of sync") as exc_info,
        ):
            InstallService.enforce_frozen(req)

        assert any("stale-mcp" in reason for reason in exc_info.value.reasons)

    def test_co_owned_server_not_exempted_by_cold_cache(self, tmp_path: Path) -> None:
        """A server co-owned by an absent dep AND another owner is NOT cold-cache exempt.

        Only unambiguous absent declarers can defer verification. A co-owned
        server remains subject to live comparison when another owner is present.
        """
        from apm_cli.integration.mcp_config_view import CurrentMcpConfigView

        _write_apm_yml(tmp_path)
        dep = self._make_git_apm_package_dep()
        dep_name = dep.to_dependency_ref().get_install_path(tmp_path / "apm_modules").name
        _write_lockfile(tmp_path, [dep])

        lock = LockFile.read(tmp_path / "apm.lock.yaml")
        assert lock is not None
        # Only server-a has exclusively unavailable source evidence.
        lock.mcp_servers = ["server-a", "server-b"]
        lock.mcp_configs = {
            "server-a": {"name": "server-a"},
            "server-b": {"name": "server-b"},
        }
        lock.mcp_config_provenance = {
            "server-a": dep_name,
            "server-b": [dep_name, "some-other-present-owner"],
        }
        lock.save(tmp_path / "apm.lock.yaml")

        manifest_dep = DependencyReference(repo_url="owner/some-pkg", reference="v1.0.0")
        req = _make_request(project_dir=tmp_path, manifest_deps=[manifest_dep])
        req.apm_package.get_all_mcp_dependencies.return_value = []
        current = CurrentMcpConfigView(
            dependencies=(),
            configs={},
            provenance={},
            problems=(),
            pending_packages=frozenset({dep.get_unique_key()}),
        )

        with (
            patch.object(CurrentMcpConfigView, "derive", return_value=current),
            pytest.raises(FrozenInstallError, match="out of sync") as exc_info,
        ):
            InstallService.enforce_frozen(req)

        # server-b must appear as lock_only drift (it was NOT exempted)
        assert any("server-b" in reason for reason in exc_info.value.reasons)
        # server-a is exclusively absent and should NOT produce a drift reason
        assert not any("server-a" in reason for reason in exc_info.value.reasons)

    def test_cold_cache_mcp_restoration_emits_verbose_log(self, tmp_path: Path) -> None:
        """Cold-cache preflight reports deferred verification, not verified restoration."""
        from apm_cli.core.command_logger import InstallLogger

        class _RecordingInstallLogger(InstallLogger):
            def __init__(self) -> None:
                super().__init__(verbose=True)
                self.verbose_messages: list[str] = []

            def verbose_detail(self, message: str) -> None:
                self.verbose_messages.append(message)

        _write_apm_yml(tmp_path)
        dep = self._make_git_apm_package_dep()
        dep_name = dep.to_dependency_ref().get_install_path(tmp_path / "apm_modules").name
        _write_lockfile(tmp_path, [dep])

        lock = LockFile.read(tmp_path / "apm.lock.yaml")
        assert lock is not None
        lock.mcp_servers = ["pkg-mcp"]
        lock.mcp_configs = {"pkg-mcp": {"name": "pkg-mcp"}}
        lock.mcp_config_provenance = {"pkg-mcp": dep_name}
        lock.save(tmp_path / "apm.lock.yaml")

        manifest_dep = DependencyReference(repo_url="owner/some-pkg", reference="v1.0.0")
        recording_logger = _RecordingInstallLogger()
        pkg = MagicMock()
        pkg.replace_rules = None
        pkg.package_path = tmp_path / "apm.yml"
        pkg.get_apm_dependencies.return_value = [manifest_dep]
        pkg.get_dev_apm_dependencies.return_value = []
        pkg.get_all_mcp_dependencies.return_value = []
        req = InstallRequest(apm_package=pkg, frozen=True, logger=recording_logger)

        InstallService.enforce_frozen(req)

        cold_cache_logs = [
            m for m in recording_logger.verbose_messages if "cold-cache" in m.lower()
        ]
        assert len(cold_cache_logs) >= 1, (
            f"Expected at least one cold-cache verbose log from enforce_frozen; got: {recording_logger.verbose_messages}"
        )
        assert any("until its locked source is restored" in message for message in cold_cache_logs)


_DEPLOYED_BYTES = b"deployed\n"
_DEPLOYED_HASH = f"sha256:{hashlib.sha256(_DEPLOYED_BYTES).hexdigest()}"


def _locked(deployed: list[str]) -> LockedDependency:
    return LockedDependency(
        repo_url="https://github.com/o/r",
        resolved_ref="main",
        resolved_commit="a" * 40,
        depth=1,
        deployed_files=list(deployed),
        deployed_file_hashes={p: _DEPLOYED_HASH for p in deployed if "." in Path(p).name},
    )


def _deploy(project_dir: Path, deployed: list[str]) -> None:
    """Leave the claimed files on disk, as the install that recorded them did."""
    for claim in deployed:
        path = project_dir / claim
        if "." in path.name:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_DEPLOYED_BYTES)
        else:
            path.mkdir(parents=True, exist_ok=True)


class TestSuppressLockfileWrites:
    """req-lk-006's "never written or rewritten" half, at the chokepoint."""

    def test_write_is_withheld_and_recorded(self, tmp_path: Path):
        path = tmp_path / "apm.lock.yaml"
        lock = _build_lockfile([_locked([".claude/skills/a/SKILL.md"])])

        with suppress_lockfile_writes() as withheld:
            persisted = lock.write(path)

        assert persisted is False, "a withheld write must not be reported as persisted"
        assert not path.exists(), "frozen mode must not create the lockfile"
        assert len(withheld) == 1
        assert ".claude/skills/a/SKILL.md" in withheld[0]

    def test_recorded_payload_is_a_snapshot_not_a_reference(self, tmp_path: Path):
        """Later mutation of the same object must not rewrite history."""
        lock = _build_lockfile([_locked([".claude/skills/a/SKILL.md"])])

        with suppress_lockfile_writes() as withheld:
            lock.write(tmp_path / "apm.lock.yaml")
            lock.add_dependency(
                LockedDependency(repo_url="https://github.com/late/r", resolved_ref="main")
            )

        assert "late/r" not in withheld[0]

    def test_writes_resume_after_the_context_exits(self, tmp_path: Path):
        path = tmp_path / "apm.lock.yaml"
        lock = _build_lockfile([])

        with suppress_lockfile_writes():
            pass

        assert lock.write(path) is True
        assert path.exists(), "suppression must not leak past its context"


class TestEnforceFrozenNoRewrite:
    """A frozen install that withheld a *different* lockfile must fail.

    Suppressing the write alone would satisfy req-lk-006's letter while
    leaving the project claiming less than it deploys -- the state that
    puts deployed files outside the audit's scanners (#2379).
    """

    def _request(self, tmp_path: Path, committed: list[str]) -> InstallRequest:
        _write_apm_yml(tmp_path)
        _deploy(tmp_path, committed)
        _write_lockfile(tmp_path, [_locked(committed)])
        return _make_request(project_dir=tmp_path, manifest_deps=[])

    def test_no_withheld_writes_passes(self, tmp_path: Path):
        req = self._request(tmp_path, [".claude/skills/a", ".claude/skills/a/SKILL.md"])

        InstallService._enforce_frozen_no_rewrite(req, [])

    def test_equivalent_withheld_write_passes(self, tmp_path: Path):
        """A site that saves an unchanged lockfile must not fail the install."""
        deployed = [".claude/skills/a", ".claude/skills/a/SKILL.md"]
        req = self._request(tmp_path, deployed)
        same = _build_lockfile([_locked(deployed)]).to_yaml()

        InstallService._enforce_frozen_no_rewrite(req, [same])

    def test_provenance_only_difference_passes(self, tmp_path: Path):
        """Section 5.5: generated_at / apm_version MUST NOT affect equivalence.

        Otherwise every CI run on a newer CLI than the one that wrote the
        committed lockfile would fail --frozen.
        """
        deployed = [".claude/skills/a", ".claude/skills/a/SKILL.md"]
        req = self._request(tmp_path, deployed)
        newer = _build_lockfile([_locked(deployed)])
        newer.generated_at = "2099-12-31T23:59:59+00:00"
        newer.apm_version = "99.0.0"

        InstallService._enforce_frozen_no_rewrite(req, [newer.to_yaml()])

    def test_missing_recorded_file_fails_and_is_named(self, tmp_path: Path):
        """A file the gate retired under an unchanged lock fails as audit does (#4043)."""
        req = self._request(tmp_path, [".claude/skills/a", ".claude/skills/a/SKILL.md"])
        (tmp_path / ".claude/skills/a/SKILL.md").unlink()

        with pytest.raises(FrozenInstallError, match="missing from disk") as exc:
            InstallService._enforce_frozen_no_rewrite(req, [])

        assert exc.value.reasons == [
            "  - .claude/skills/a/SKILL.md is recorded in apm.lock.yaml but missing"
        ]
        assert "--no-frozen" in exc.value.tip
        assert "commit apm.lock.yaml" in exc.value.tip

    def test_unrecorded_deployed_file_fails_and_is_named(self, tmp_path: Path):
        req = self._request(tmp_path, [".claude/skills/a", ".claude/skills/a/SKILL.md"])
        grown = _build_lockfile(
            [
                _locked(
                    [
                        ".claude/skills/a",
                        ".claude/skills/a/SKILL.md",
                        ".claude/skills/b",
                        ".claude/skills/b/SKILL.md",
                    ]
                )
            ]
        ).to_yaml()

        with pytest.raises(FrozenInstallError, match="does not record everything") as exc:
            InstallService._enforce_frozen_no_rewrite(req, [grown])

        # Only the outermost unclaimed path: the directory covers the file.
        assert exc.value.reasons == [
            "  - .claude/skills/b is deployed by this install but not recorded in apm.lock.yaml"
        ]
        assert "--no-frozen" in exc.value.tip

    def test_dropped_claims_alone_do_not_fail(self, tmp_path: Path):
        """A narrower install (target filter, --only, removed dep) is tolerated.

        ``FrozenInstallError`` already documents that removed deps are
        allowed; only the under-recording direction is a frozen failure.
        Verified against microsoft/apm's own committed lockfile, which
        differs from a local install by 180 dropped ledger rows.
        """
        req = self._request(
            tmp_path, [".claude/skills/a", ".claude/skills/a/SKILL.md", ".claude/skills/gone"]
        )
        narrower = _build_lockfile(
            [_locked([".claude/skills/a", ".claude/skills/a/SKILL.md"])]
        ).to_yaml()

        InstallService._enforce_frozen_no_rewrite(req, [narrower])

    def test_non_ledger_difference_alone_does_not_fail(self, tmp_path: Path):
        """Dependency metadata churn is not an unrecorded deployed file."""
        deployed = [".claude/skills/a", ".claude/skills/a/SKILL.md"]
        req = self._request(tmp_path, deployed)
        extra_dep = _build_lockfile(
            [
                _locked(deployed),
                LockedDependency(
                    repo_url="https://github.com/new/dep", resolved_ref="main", depth=1
                ),
            ]
        ).to_yaml()

        InstallService._enforce_frozen_no_rewrite(req, [extra_dep])


class TestEnforceFrozenDeployedHashes:
    """req-lk-017: frozen re-verifies deployed bytes against the lock (#3654)."""

    _SKILL = ".claude/skills/a/SKILL.md"

    def _project(self, tmp_path: Path, on_disk: bytes, recorded: str | None) -> InstallRequest:
        _write_apm_yml(tmp_path)
        skill = tmp_path / self._SKILL
        skill.parent.mkdir(parents=True)
        skill.write_bytes(on_disk)
        dep = _locked([".claude/skills/a", self._SKILL])
        if recorded is not None:
            dep.deployed_file_hashes[self._SKILL] = recorded
        _write_lockfile(tmp_path, [dep])
        return _make_request(project_dir=tmp_path, manifest_deps=[])

    def test_drifted_deployed_file_names_the_rerender_remedy(self, tmp_path: Path):
        """After deploy, drift without a retired-renderer proof gets the restore remedy:
        its lock hash may have been edited with it (RA-020; a proven retired render is kept)."""
        from apm_cli.utils.content_hash import compute_file_hash

        req = self._project(tmp_path, b"edited\n", recorded=None)
        observed = compute_file_hash(tmp_path / self._SKILL)

        with pytest.raises(FrozenInstallError, match="do not match the hashes") as exc:
            InstallService._enforce_frozen_no_rewrite(req, [])

        assert exc.value.reasons == [
            f"  - {self._SKILL}: expected {_DEPLOYED_HASH}, observed {observed}"
        ]
        assert exc.value.tip == (
            "Tip: 1 file(s) differ from what the locked packages render; move the listed "
            "files aside, then run 'apm install --no-frozen' to restore the locked content, "
            "then commit the result"
        )
        assert "apm export-patch" not in exc.value.tip

    def test_unresolved_deployed_path_keeps_the_repair_tip(self):
        from apm_cli.install.local_edits import frozen_deployed_tip

        tip = frozen_deployed_tip([object()], ["../outside"], repair="Tip: repair.")

        assert tip.startswith("Tip: repair. To keep local edits, first run 'apm export-patch'")
        assert tip.endswith(", or move them aside.")
        assert "adopt the new rendering" not in tip

    def test_edited_file_before_deploy_gets_the_edit_advice(self, tmp_path: Path):
        req = self._project(tmp_path, b"edited\n", recorded=None)

        with pytest.raises(FrozenInstallError, match="do not match the hashes") as exc:
            InstallService._enforce_frozen_deployed_hashes(req, deployed=False)

        assert exc.value.tip.startswith("Tip: nothing was deployed. ")
        assert "Move the edited files aside" in exc.value.tip
        assert "adopt the new rendering" not in exc.value.tip

    def test_matching_deployed_file_passes(self, tmp_path: Path):
        from apm_cli.utils.content_hash import compute_file_hash

        probe = tmp_path / "probe.md"
        probe.write_bytes(b"locked\n")
        req = self._project(tmp_path, b"locked\n", recorded=compute_file_hash(probe))

        InstallService._enforce_frozen_no_rewrite(req, [])

    def test_unrecorded_claims_are_reported_before_hash_drift(self, tmp_path: Path):
        req = self._project(tmp_path, b"edited\n", recorded=None)
        grown = _build_lockfile(
            [_locked([".claude/skills/a", self._SKILL, ".claude/skills/b"])]
        ).to_yaml()

        with pytest.raises(FrozenInstallError, match="does not record everything"):
            InstallService._enforce_frozen_no_rewrite(req, [grown])


class TestFrozenRunEndToEnd:
    """``run()`` wiring: withhold the write, then judge it -- but only when
    the pipeline got far enough for the verdict to mean anything."""

    def _project(self, tmp_path: Path) -> InstallRequest:
        _write_apm_yml(tmp_path)
        _write_lockfile(tmp_path, [_locked([".claude/skills/a", ".claude/skills/a/SKILL.md"])])
        return _make_request(project_dir=tmp_path, manifest_deps=[])

    def _under_recording_pipeline(self, tmp_path: Path, disposition):
        """A pipeline that deploys an unclaimed file, then reports *disposition*."""
        from apm_cli.models.results import InstallResult

        def _fake_pipeline(_pkg, **_kwargs):
            _build_lockfile(
                [_locked([".claude/skills/a", ".claude/skills/a/SKILL.md", ".claude/skills/b"])]
            ).write(tmp_path / "apm.lock.yaml")
            return InstallResult(disposition=disposition, exit_code=0)

        return _fake_pipeline

    @pytest.mark.parametrize("deferred", [True, False], ids=["services-deferred", "in-pipeline"])
    def test_a_frozen_personal_retire_waits_for_the_final_verdict(
        self, tmp_path: Path, deferred: bool
    ):
        """#7570 review: when the caller settles the services verdict after the run
        (post_install_after_services), the frozen verdict's queued personal actions
        wait for that final success, with the post-install hook; a run that settles
        in the pipeline still runs them at once."""
        from dataclasses import replace

        from apm_cli.install.frozen_withdrawal import after_frozen_verdict
        from apm_cli.models.results import InstallDisposition, InstallResult

        request = replace(self._project(tmp_path), post_install_after_services=deferred)
        retired: list[str] = []

        def _pipeline(_pkg, **_kwargs):
            after_frozen_verdict(lambda: retired.append("personal"))
            return InstallResult(disposition=InstallDisposition.SUCCESS, exit_code=0)

        # The frozen lockfile judges pass: this cell is about when accept() runs.
        with (
            patch("apm_cli.install.pipeline.run_install_pipeline", new=_pipeline),
            patch.object(InstallService, "enforce_frozen"),
            patch.object(InstallService, "_enforce_frozen_deployed_hashes"),
            patch.object(InstallService, "_enforce_frozen_no_rewrite"),
        ):
            result = InstallService().run(request)

        assert retired == ([] if deferred else ["personal"])
        if deferred:
            result.post_install()
            assert retired == ["personal"]

    def test_failed_pipeline_keeps_its_own_diagnostics(self, tmp_path: Path):
        """A failed install must not be re-reported as a lockfile complaint.

        Its diagnostics are the real cause and its ledger is unreliable, so
        the frozen verdict is skipped entirely.
        """
        from apm_cli.models.results import InstallDisposition

        request = self._project(tmp_path)
        committed = (tmp_path / "apm.lock.yaml").read_bytes()

        with patch(
            "apm_cli.install.pipeline.run_install_pipeline",
            new=self._under_recording_pipeline(tmp_path, InstallDisposition.FAILED),
        ):
            result = InstallService().run(request)

        assert result.disposition is InstallDisposition.FAILED
        assert (tmp_path / "apm.lock.yaml").read_bytes() == committed

    def test_successful_pipeline_is_judged_and_lockfile_untouched(self, tmp_path: Path):
        from apm_cli.models.results import InstallDisposition

        request = self._project(tmp_path)
        committed = (tmp_path / "apm.lock.yaml").read_bytes()

        with (
            patch(
                "apm_cli.install.pipeline.run_install_pipeline",
                new=self._under_recording_pipeline(tmp_path, InstallDisposition.SUCCESS),
            ),
            pytest.raises(FrozenInstallError, match="does not record everything"),
        ):
            InstallService().run(request)

        assert (tmp_path / "apm.lock.yaml").read_bytes() == committed

    def test_non_frozen_install_writes_normally(self, tmp_path: Path):
        """Suppression must be scoped to --frozen, not global."""
        from apm_cli.models.results import InstallDisposition

        _write_apm_yml(tmp_path)
        _write_lockfile(tmp_path, [_locked([".claude/skills/a"])])
        pkg = MagicMock()
        pkg.package_path = tmp_path / "apm.yml"
        pkg.get_apm_dependencies.return_value = []
        pkg.get_dev_apm_dependencies.return_value = []
        request = InstallRequest(apm_package=pkg, frozen=False)
        committed = (tmp_path / "apm.lock.yaml").read_bytes()

        with patch(
            "apm_cli.install.pipeline.run_install_pipeline",
            new=self._under_recording_pipeline(tmp_path, InstallDisposition.SUCCESS),
        ):
            InstallService().run(request)

        assert (tmp_path / "apm.lock.yaml").read_bytes() != committed


class TestFrozenAcquireFailures:
    """A failed download is named before any derived frozen check (#4909)."""

    def test_refusal_names_each_failed_package_with_its_recorded_cause(self):
        from apm_cli.install.phases.integrate import failed_acquisitions
        from apm_cli.utils.diagnostics import DiagnosticCollector

        diagnostics = DiagnosticCollector()
        diagnostics.error("Failed to install o/a: clone failed", package="o/a")
        diagnostics.warn("unrelated", package="o/a")
        failures = failed_acquisitions(diagnostics, ["o/a", "o/b", "o/a"])

        assert failures == [
            ("o/a", "Failed to install o/a: clone failed"),
            ("o/b", "o/b: package could not be acquired"),
        ]
        with pytest.raises(FrozenInstallError) as excinfo:
            InstallService.enforce_frozen_restored(failures)
        assert str(excinfo.value).splitlines()[0] == (
            "--frozen: locked dependencies could not be restored: o/a, o/b."
        )

    def test_no_failed_package_refuses_nothing(self):
        from apm_cli.install.phases.integrate import failed_acquisitions

        assert failed_acquisitions(None, []) == []
        InstallService.enforce_frozen_restored([])


class TestOutermost:
    def test_drops_paths_covered_by_a_listed_ancestor(self):
        assert _outermost(
            {".claude/skills/b/SKILL.md", ".claude/skills/b", ".agents/skills/c"}
        ) == [".agents/skills/c", ".claude/skills/b"]

    def test_keeps_siblings_and_near_prefix_matches(self):
        """``a/b`` must not swallow ``a/bc`` -- only a real path segment counts."""
        assert _outermost({".claude/skills/b", ".claude/skills/bc"}) == [
            ".claude/skills/b",
            ".claude/skills/bc",
        ]


class TestResolveFrozen:
    """req-lk-018: a truthy CI replays an existing lockfile unless the invocation is non-frozen."""

    @staticmethod
    def _root(tmp_path: Path, *, locked: bool) -> str:
        if locked:
            (tmp_path / "apm.lock.yaml").write_text("lockfile_version: '1'\n")
        return str(tmp_path)

    @pytest.mark.parametrize("ci", ["true", "1", "TRUE", "yes"])
    def test_truthy_ci_with_lockfile_selects_frozen(self, tmp_path: Path, ci: str) -> None:
        root = self._root(tmp_path, locked=True)
        assert resolve_frozen(None, False, False, root, environ={"CI": ci}) is True

    def test_truthy_ci_without_lockfile_stays_non_frozen(self, tmp_path: Path) -> None:
        root = self._root(tmp_path, locked=False)
        assert resolve_frozen(None, False, False, root, environ={"CI": "true"}) is False

    @pytest.mark.parametrize("environ", [{}, {"CI": ""}, {"CI": "0"}, {"CI": "False"}])
    def test_absent_or_falsy_ci_stays_non_frozen(
        self, tmp_path: Path, environ: dict[str, str]
    ) -> None:
        root = self._root(tmp_path, locked=True)
        assert resolve_frozen(None, False, False, root, environ=environ) is False

    def test_project_scope_reads_the_working_directory_lockfile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert resolve_frozen(None, False, False, None, environ={"CI": "1"}) is False
        self._root(tmp_path, locked=True)
        assert resolve_frozen(None, False, False, None, environ={"CI": "1"}) is True

    @pytest.mark.parametrize("flag", [True, False])
    @pytest.mark.parametrize("locked", [True, False])
    def test_explicit_flag_wins_over_ci(self, tmp_path: Path, flag: bool, locked: bool) -> None:
        root = self._root(tmp_path, locked=locked)
        assert resolve_frozen(flag, False, False, root, environ={"CI": "true"}) is flag
        assert resolve_frozen(flag, False, False, root, environ={}) is flag

    @pytest.mark.parametrize("intent", [True, ("org/pkg",), "server"])
    def test_resolve_intent_stays_non_frozen_under_ci(self, tmp_path: Path, intent: object) -> None:
        root = self._root(tmp_path, locked=True)
        assert resolve_frozen(None, intent, False, root, environ={"CI": "true"}) is False


def _printed_restore(tip: str) -> str:
    """The command the frozen restore tip prints, exactly as printed, in the delimiter
    Remediation.option chooses for it (single quotes, double when it holds one)."""
    import re

    from apm_cli.core.remediation import delimiter

    match = re.search(r"then run (['\"])(.*)\1 to restore the locked content", tip)
    assert match is not None, tip
    assert match.group(1) == delimiter(match.group(2)), tip
    return match.group(2)


@pytest.mark.parametrize(
    ("user_scope", "root", "argv"),
    [
        (False, None, ["apm", "install", "--no-frozen"]),
        (True, None, ["apm", "install", "--no-frozen", "-g"]),
        (False, "out dir", ["apm", "install", "--no-frozen", "--root", "out dir"]),
    ],
    ids=["project", "global", "root"],
)
def test_the_frozen_restore_tip_keeps_the_invocation_scope(user_scope, root, argv):
    """RA-020: the printed restore names --no-frozen in the invocation's scope, so run as
    printed it restores the deployment the frozen install judged (-g or --root DIR)."""
    import shlex

    from apm_cli.install.local_edits import frozen_deployed_tip

    tip = frozen_deployed_tip(
        [object()],
        [],
        repair="Tip: repair.",
        user_scope=user_scope,
        root=Path(root) if root else None,
    )

    assert shlex.split(_printed_restore(tip)) == argv
    if user_scope:  # RA-049: the user scope has no project repo to commit to
        assert tip.endswith("to restore the locked content") and "commit" not in tip
    else:
        assert tip.endswith("then commit the result")


def test_the_frozen_tip_takes_its_scope_from_the_user_workspace_owner(tmp_path, monkeypatch):
    """The frozen install's scope comes from core.scope.is_user_workspace, the one owner of
    "is this folder the user metadata workspace": a lockfile there gets the -g restore."""
    import shlex

    from apm_cli.install.local_edits import frozen_deployed_tip

    monkeypatch.setattr("apm_cli.core.scope.is_user_workspace", lambda root: root == tmp_path)

    tip = frozen_deployed_tip([object()], [], tmp_path / "apm.lock.yaml", repair="Tip: repair.")

    assert shlex.split(_printed_restore(tip)) == ["apm", "install", "--no-frozen", "-g"]


@pytest.mark.parametrize(
    ("root", "word"),
    [
        ("C:\\proj\\app", "C:\\proj\\app"),
        ("C:\\my proj", "'C:\\my proj'"),
        ("C:\\$NAME", "'C:\\$NAME'"),
        ("C:\\a`b", "'C:\\a`b'"),
        ("C:\\it's", "'C:\\it''s'"),
    ],
    ids=["plain", "space", "dollar", "backtick", "single-quote"],
)
def test_a_windows_root_word_is_a_powershell_literal(root: str, word: str):
    """On Windows the word is the bare path when nothing in it is special, else a
    PowerShell single-quoted literal with ' doubled; never double quotes, inside which
    PowerShell expands '$NAME' and backtick escapes (#6713)."""
    from apm_cli.install.local_edits import _root_word

    assert _root_word(root, windows=True) == word


@pytest.mark.parametrize(
    ("command", "outer"),
    [
        ("apm install --root '/tmp/out dir'", '"'),
        ("apm install --skill '.claude/skills/a/$(touch PWNED)'", "'"),
        ("apm install --root '/tmp/a`b'", "'"),
        ("apm install --root '/tmp/it'\\''s'", "'"),
        ("apm install --root '/tmp/out\"dir'", "'"),
        ("apm install --root '/tmp/apm!x'", "'"),
        ("apm install --no-frozen", "'"),
    ],
    ids=["space", "substitution", "backtick", "single-quote", "double-quote", "history", "plain"],
)
def test_the_double_delimiter_never_wraps_text_a_shell_would_expand(command: str, outer: str):
    """#6713: a printed command is wrapped in double quotes only when it holds a quoted word
    and nothing a double-quoted string interprets ($, a backtick, a backslash, a double
    quote, !), so pasting it together with its delimiters runs nothing it spells."""
    from apm_cli.core.remediation import delimiter

    assert delimiter(command) == outer
