"""Unit tests for apm_cli.install.phases.cleanup."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec, DeploymentMaterializationSession
from apm_cli.core.deployment_state import (
    DeploymentLedger,
    DeploymentLocator,
    DeploymentRecord,
    LocatorKind,
)
from apm_cli.core.scope import InstallScope
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.manifest_reconcile import union_preserving
from apm_cli.install.phases import cleanup
from apm_cli.install.sources import Materialization
from apm_cli.install.template import run_integration_template
from apm_cli.integration.cleanup import CleanupResult, DeploymentEvidence
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.diagnostics import DiagnosticCollector
from tests.utils.deployment_evidence import no_evidence, receipted_evidence

pytestmark = pytest.mark.component


def _make_ctx(
    *,
    existing_lockfile=None,
    only_packages: bool = False,
    intended_dep_keys: set | None = None,
    package_deployed_files: dict | None = None,
    project_root: Path | None = None,
) -> MagicMock:
    """Build a minimal MagicMock InstallContext for cleanup phase tests."""
    ctx = MagicMock()
    ctx.existing_lockfile = existing_lockfile
    ctx.only_packages = only_packages
    ctx.frozen = False
    ctx.intended_dep_keys = intended_dep_keys if intended_dep_keys is not None else set()
    ctx.package_deployed_files = (
        package_deployed_files if package_deployed_files is not None else {}
    )
    ctx.orphan_cleanup_retained = {}
    ctx.package_cleanup_retained = {}
    ctx.project_root = project_root or Path("/fake/project")
    ctx.targets = [KNOWN_TARGETS["copilot"]]
    ctx.scope = InstallScope.PROJECT
    ctx.apm_package = None
    ctx.diagnostics = MagicMock()
    ctx.diagnostics.count_for_package.return_value = 0
    ctx.logger = MagicMock()
    return ctx


def _make_lockfile(deps: dict, *, target: str | None = None) -> MagicMock:
    """Build a minimal lockfile mock with the given {key: dep_mock} dict."""
    lf = MagicMock()
    lf.dependencies = deps
    lf.get_dependency.side_effect = lambda key: deps.get(key)
    lf.deployment_ledger = None
    lf._deployments_present = target is not None
    lf.local_deployed_files = []
    lf.local_deployed_file_hashes = {}
    lf.mcp_target_servers = {}
    lf.lsp_target_servers = {}
    if target is not None:
        records = {}
        for owner, dep in deps.items():
            for path in dep.deployed_files:
                locator = DeploymentLocator(
                    LocatorKind.PROJECT_RELATIVE, target, path, runtime=None, scope="project"
                )
                records[locator.key] = DeploymentRecord(
                    locator, (owner,), owner, dep.deployed_file_hashes.get(path)
                )
        lf.deployment_ledger = DeploymentLedger(records)
    return lf


def _make_orphan_dep(deployed_files: list[str], file_hashes: dict | None = None) -> MagicMock:
    dep = MagicMock()
    dep.deployed_files = deployed_files
    dep.deployed_file_hashes = file_hashes or {}
    return dep


@pytest.mark.parametrize("mode", ["complete", "later-error", "retirement-error"])
def test_receipt_retirement_is_batched_and_preserves_unremoved_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    home, root = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    root.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    lock = LockFile()
    records = {}
    members: dict[str, list[Path]] = {}
    for owner in ("a", "b", "c"):
        paths = [root / f".agents/skills/{owner}/{name}" for name in ("SKILL.md", "asset.md")]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"managed content\n")
        hashes = {path.relative_to(root).as_posix(): compute_file_hash(path) for path in paths}
        lock.dependencies[owner] = LockedDependency(
            repo_url=owner, deployed_files=list(hashes), deployed_file_hashes=hashes
        )
        for value, content_hash in hashes.items():
            locator = DeploymentLocator(
                LocatorKind.PROJECT_RELATIVE, "copilot", value, runtime=None, scope="project"
            )
            records[locator.key] = DeploymentRecord(locator, (owner,), owner, content_hash)
        members[owner] = paths
    DeploymentLedgerCodec.apply_to_lockfile(
        DeploymentLedger(records), lock, write_legacy_views=False
    )
    session = DeploymentMaterializationSession(root, InstallScope.PROJECT, lock)
    for owner, paths in members.items():
        session.record(
            {path: compute_file_hash(path) for path in paths}, [KNOWN_TARGETS["copilot"]], owner
        )
    session.flush()
    receipt_before = session.state_path.read_bytes()
    members["a"][1].unlink()
    members["b"][0].write_bytes(b"user edit\n")
    unlink = Path.unlink

    def refuse_one(path: Path, *args, **kwargs) -> None:
        if path == members["c"][0]:
            raise PermissionError("injected deletion refusal")
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse_one)
    current = {}
    for owner in ("b", "c"):
        path = root / f".agents/skills/{owner}/current.md"
        path.write_bytes(b"newly integrated\n")
        current[owner] = [path.relative_to(root).as_posix()]
    ctx = _make_ctx(
        existing_lockfile=lock,
        intended_dep_keys={"b", "c"},
        package_deployed_files=current,
        project_root=root,
    )
    ctx.diagnostics = DiagnosticCollector()
    # Real local receipts are the deletion evidence (#3701); loaded up front so
    # the batched-retirement counts below cover only the cleanup pass.
    ctx.deployment_evidence = DeploymentEvidence.collect(
        root,
        user_scope=False,
        lockfile=None,
        lockfile_root=root,
        diagnostics=ctx.diagnostics,
        kept=(),
    )
    remove = cleanup.remove_stale_deployed_files

    def remove_or_abort(*args, **kwargs):
        if mode == "later-error" and kwargs["dep_key"] == "b":
            raise RuntimeError("injected later package failure")
        return remove(*args, **kwargs)

    persist_receipt = DeploymentMaterializationSession._persist

    def persist_or_refuse(
        session: DeploymentMaterializationSession,
        records: dict[str, DeploymentRecord],
        destinations: dict[str, str],
    ) -> None:
        if mode == "retirement-error":
            raise OSError("injected receipt retirement failure")
        persist_receipt(session, records, destinations)

    monkeypatch.setattr(cleanup, "remove_stale_deployed_files", remove_or_abort)
    with (
        patch.object(
            DeploymentMaterializationSession,
            "_load",
            autospec=True,
            side_effect=DeploymentMaterializationSession._load,
        ) as load,
        patch.object(
            DeploymentMaterializationSession,
            "_persist",
            autospec=True,
            side_effect=persist_or_refuse,
        ) as persist,
    ):
        if mode == "later-error":
            with pytest.raises(RuntimeError, match="injected later package failure"):
                cleanup.run(ctx)
        elif mode == "retirement-error":
            with pytest.raises(OSError, match="injected receipt retirement failure"):
                cleanup.run(ctx)
        else:
            cleanup.run(ctx)
        assert load.call_count == 1
        assert persist.call_count == 1
    assert members["b"][0].read_bytes() == b"user edit\n"
    assert members["c"][0].read_bytes() == b"managed content\n"
    if mode == "retirement-error":
        assert session.state_path.read_bytes() == receipt_before
        assert not members["a"][0].exists()
        return
    data = json.loads(session.state_path.read_text(encoding="utf-8"))
    expected = (
        {*members["b"], *members["c"]}
        if mode == "later-error"
        else {members["b"][0], members["c"][0]}
    )
    assert {Path(path) for path in data["destinations"].values()} == expected
    if mode == "complete":
        for owner in ("b", "c"):
            assert ctx.package_deployed_files[owner] == [
                f".agents/skills/{owner}/current.md",
                members[owner][0].relative_to(root).as_posix(),
            ]


def test_empty_receipt_retirement_does_not_load_or_publish(tmp_path: Path) -> None:
    with (
        patch.object(DeploymentMaterializationSession, "_load") as load,
        patch.object(DeploymentMaterializationSession, "_persist") as persist,
    ):
        cleanup.run(_make_ctx(project_root=tmp_path))
    load.assert_not_called()
    persist.assert_not_called()


# ---------------------------------------------------------------------------
# Block 1: no existing lockfile → both cleanup blocks skipped entirely
# ---------------------------------------------------------------------------


class TestNoExistingLockfile:
    def test_no_orphan_no_stale_without_lockfile(self):
        """When existing_lockfile is None, nothing should be deleted."""
        ctx = _make_ctx(existing_lockfile=None)
        cleanup.run(ctx)
        ctx.logger.orphan_cleanup.assert_not_called()
        ctx.logger.stale_cleanup.assert_not_called()


@pytest.mark.parametrize(
    "case",
    ["legacy", "unprocessed", "no-target", "edited", "unlink-failed", "last-claim", "no-hash"],
)
def test_real_cleanup_preserves_survivors_and_refusals_in_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Physical deletion and canonical/compatibility retention use the same provenance."""
    owner = "owner/package"
    path = ".agents/skills/shared/extra.md"
    deployed = tmp_path / path
    deployed.parent.mkdir(parents=True)
    deployed.write_text("previous source\n", encoding="utf-8")
    saved_hash = compute_file_hash(deployed)
    hashes = {} if case == "no-hash" else {path: saved_hash}
    dependency = LockedDependency(
        repo_url=owner, deployed_files=[path], deployed_file_hashes=hashes
    )
    target = {"legacy": "legacy", "unprocessed": "codex"}.get(case, "copilot")
    locator = DeploymentLocator(
        LocatorKind.PROJECT_RELATIVE, target, path, runtime=None, scope="project"
    )
    ledger = DeploymentLedger(
        {locator.key: DeploymentRecord(locator, (owner,), owner, hashes.get(path))}
    )
    previous = LockFile(
        dependencies={owner: dependency}, deployment_ledger=ledger, _deployments_present=True
    )
    ctx = _make_ctx(
        existing_lockfile=previous,
        intended_dep_keys={owner},
        package_deployed_files={owner: []},
        project_root=tmp_path,
    )
    ctx.diagnostics = DiagnosticCollector()
    # A row without a hash predates receipts: nothing proves APM wrote it (#3701).
    ctx.deployment_evidence = (
        no_evidence(tmp_path) if case == "no-hash" else receipted_evidence(tmp_path)
    )
    if case == "no-target":
        ctx.targets = []
    if case == "edited":
        deployed.write_text("personal edits\n", encoding="utf-8")
    if case == "unlink-failed":
        original_unlink = Path.unlink

        def refuse_owned_file(candidate: Path, missing_ok: bool = False) -> None:
            if candidate == deployed:
                raise PermissionError("injected unlink refusal")
            original_unlink(candidate, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", refuse_owned_file)
    expected_bytes = deployed.read_bytes()
    cleanup.run(ctx)

    retained = case != "last-claim"
    assert deployed.exists() is retained
    if retained:
        assert deployed.read_bytes() == expected_bytes
    # A claim without deployment evidence is kept, never deleted (#3663, #3701).
    refused = case in {"edited", "unlink-failed", "no-hash"}
    assert ctx.package_deployed_files[owner] == ([path] if refused else [])
    assert ctx.package_cleanup_retained == ({owner: {path: hashes.get(path)}} if refused else {})
    files, final_hashes, final_ledger = union_preserving(
        ctx.package_deployed_files[owner],
        {},
        [path],
        hashes,
        ctx.targets,
        prior_ledger=ledger,
        cleanup_retained_hashes=ctx.package_cleanup_retained.get(owner),
        owner=owner,
        include_ledger=True,
    )
    assert files == ([path] if retained else [])
    assert final_hashes == (hashes if retained else {})
    assert dict(final_ledger.records) == (dict(ledger.records) if retained else {})
    final = LockFile(dependencies={owner: LockedDependency(repo_url=owner)})
    DeploymentLedgerCodec.apply_to_lockfile(final_ledger, final)
    assert final.dependencies[owner].deployed_files == files
    assert final.dependencies[owner].deployed_file_hashes == final_hashes


# ---------------------------------------------------------------------------
# Block 2: only_packages=True → orphan cleanup skipped, stale may run
# ---------------------------------------------------------------------------


class TestOnlyPackagesSkipsOrphanCleanup:
    def test_orphan_cleanup_skipped_when_only_packages(self):
        """only_packages=True should prevent orphan cleanup even with lockfile."""
        orphan_dep = _make_orphan_dep(["file.md"])
        lf = _make_lockfile({"some-pkg": orphan_dep})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=True,
            intended_dep_keys=set(),
        )
        cleanup.run(ctx)
        ctx.logger.orphan_cleanup.assert_not_called()

    def test_partial_install_retires_only_selected_dropped_descendants(self):
        """#3502: a partial install never treats unrelated lock entries as orphans."""
        dropped = _make_orphan_dep(["dropped.md"], file_hashes={"dropped.md": "h1"})
        unrelated = _make_orphan_dep(["unrelated.md"], file_hashes={"unrelated.md": "h2"})
        lf = _make_lockfile({"dropped": dropped, "unrelated": unrelated})
        ctx = _make_ctx(existing_lockfile=lf, only_packages=True, intended_dep_keys=set())
        ctx.partial_dropped_dep_keys = frozenset({"dropped"})
        ctx.apm_modules_dir = None
        result = CleanupResult(deleted=["dropped.md"])
        with (
            # Remove the survivor-projection backstop so the subtree guard
            # alone must keep the unrelated entry out of orphan cleanup.
            patch(
                "apm_cli.install.manifest_reconcile.surviving_deployed_paths",
                return_value=frozenset(),
            ),
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=result,
            ) as mock_rm,
        ):
            cleanup.run(ctx)
        assert [call.kwargs["dep_key"] for call in mock_rm.call_args_list] == ["dropped"]
        ctx.logger.orphan_cleanup.assert_called_once_with([result])


# ---------------------------------------------------------------------------
# Block 3: orphan cleanup — SELF_KEY skipped
# ---------------------------------------------------------------------------


class TestOrphanCleanupSelfKeySkipped:
    def test_self_key_dep_not_cleaned_up(self):
        """Dependency with key '.' (_SELF_KEY) must be skipped."""
        self_dep = _make_orphan_dep(["file.md"])
        lf = _make_lockfile({".": self_dep})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=False,
            intended_dep_keys=set(),
        )
        with patch("apm_cli.install.phases.cleanup.remove_stale_deployed_files") as mock_rm:
            cleanup.run(ctx)
        # remove_stale_deployed_files should NOT be called for self-entry
        mock_rm.assert_not_called()


# ---------------------------------------------------------------------------
# Block 4: orphan cleanup — key in intended_dep_keys → skipped
# ---------------------------------------------------------------------------


class TestOrphanCleanupIntendedKeySkipped:
    def test_intended_dep_not_orphaned(self):
        """Packages still in intended_dep_keys must not be deleted."""
        still_present = _make_orphan_dep(["readme.md"])
        lf = _make_lockfile({"my-pkg": still_present})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=False,
            intended_dep_keys={"my-pkg"},
        )
        with patch("apm_cli.install.phases.cleanup.remove_stale_deployed_files") as mock_rm:
            cleanup.run(ctx)
        mock_rm.assert_not_called()


# ---------------------------------------------------------------------------
# Block 5: orphan cleanup — no deployed_files → skipped
# ---------------------------------------------------------------------------


class TestOrphanCleanupNoDeployedFiles:
    def test_dep_with_no_deployed_files_skipped(self):
        """Orphan deps with empty deployed_files are skipped."""
        empty_dep = _make_orphan_dep([])
        lf = _make_lockfile({"old-pkg": empty_dep})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=False,
            intended_dep_keys=set(),
        )
        with patch("apm_cli.install.phases.cleanup.remove_stale_deployed_files") as mock_rm:
            cleanup.run(ctx)
        mock_rm.assert_not_called()


# ---------------------------------------------------------------------------
# Block 6: orphan cleanup — full run with remove_stale_deployed_files
# ---------------------------------------------------------------------------


class TestFrozenKeepsOrphans:
    def test_frozen_retains_every_orphan_file_and_names_the_package(self, tmp_path):
        """--frozen never rewrites the lock, so it deletes nothing an orphan claims (#3662)."""
        orphan_dep = _make_orphan_dep(["a/b.md", "a/c.md"], file_hashes={"a/b.md": "abc123"})
        lf = _make_lockfile({"removed-pkg": orphan_dep})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=False,
            intended_dep_keys=set(),
            project_root=tmp_path,
        )
        ctx.frozen = True

        with (
            patch("apm_cli.install.phases.cleanup.remove_stale_deployed_files") as remove,
            patch("apm_cli.install.phases.cleanup._trim_superseded_package_roots") as trim,
        ):
            cleanup.run(ctx)

        remove.assert_not_called()
        assert ctx.orphan_cleanup_retained == {"removed-pkg": {"a/b.md": "abc123", "a/c.md": None}}
        settled = trim.call_args.args[1]
        assert settled.removed_keys == frozenset()
        assert settled.retained_keys == {"removed-pkg"}
        ctx.logger.frozen_orphans_kept.assert_called_once_with(["removed-pkg"])


class TestOrphanCleanupFullRun:
    def test_orphan_removed_and_logger_called(self, tmp_path):
        """Orphan dep with deployed_files triggers removal and logger calls."""
        orphan_dep = _make_orphan_dep(["a/b.md"], file_hashes={"a/b.md": "abc123"})
        lf = _make_lockfile({"removed-pkg": orphan_dep})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=False,
            intended_dep_keys=set(),
            project_root=tmp_path,
        )

        mock_result = MagicMock()
        mock_result.deleted = ["a/b.md"]
        mock_result.deleted_targets = []
        mock_result.skipped_user_edit = []

        with (
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ),
            patch("apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"),
        ):
            cleanup.run(ctx)

        ctx.logger.orphan_cleanup.assert_called_once_with([mock_result])

    def test_orphan_cleanup_preserves_freshly_redeployed_paths(self, tmp_path):
        """A repaired dependency identity must not delete its new deployment."""
        orphan_dep = _make_orphan_dep(
            ["shared.md", "old-only.md"],
            file_hashes={
                "shared.md": "shared-hash",
                "old-only.md": "old-hash",
            },
        )
        lf = _make_lockfile({"tampered-identity": orphan_dep})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=False,
            intended_dep_keys={"canonical-identity"},
            package_deployed_files={"canonical-identity": ["shared.md"]},
            project_root=tmp_path,
        )
        mock_result = MagicMock(
            deleted=["old-only.md"],
            deleted_targets=[],
            skipped_user_edit=[],
        )

        with patch(
            "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
            return_value=mock_result,
        ) as mock_remove:
            cleanup.run(ctx)

        mock_remove.assert_called_once()
        assert mock_remove.call_args.args[0] == ["old-only.md"]

    def test_orphan_cleanup_calls_cleanup_empty_parents_when_deleted_targets(self, tmp_path):
        """cleanup_empty_parents is called when deleted_targets is non-empty."""
        orphan_dep = _make_orphan_dep(["x/y.md"])
        lf = _make_lockfile({"orphaned": orphan_dep})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=False,
            intended_dep_keys=set(),
            project_root=tmp_path,
        )

        fake_target = tmp_path / "x"
        mock_result = MagicMock()
        mock_result.deleted = ["x/y.md"]
        mock_result.deleted_targets = [fake_target]
        mock_result.skipped_user_edit = []

        with (
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ),
            patch(
                "apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"
            ) as mock_cep,
        ):
            cleanup.run(ctx)

        mock_cep.assert_called_once_with([fake_target], tmp_path)

    def test_orphan_cleanup_logs_skipped_user_edit(self, tmp_path):
        """A kept file is named once, by the cleanup owner, never again by the logger (R143)."""
        orphan_dep = _make_orphan_dep(["docs/edited.md"])
        lf = _make_lockfile({"old-doc": orphan_dep})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=False,
            intended_dep_keys=set(),
            project_root=tmp_path,
        )

        mock_result = MagicMock()
        mock_result.deleted = []
        mock_result.deleted_targets = []
        mock_result.skipped_user_edit = ["docs/edited.md"]

        with (
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ),
            patch("apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"),
        ):
            cleanup.run(ctx)

        ctx.logger.cleanup_skipped_user_edit.assert_not_called()

    def test_orphan_cleanup_refusal_retains_existing_hash_and_owner_key(self, tmp_path):
        """A failed orphan cleanup remains attributable without a new owner."""
        path = ".agents/skills/alpha/SKILL.md"
        orphan_dep = _make_orphan_dep([path], file_hashes={path: "sha256:original"})
        lf = _make_lockfile({"old-skill": orphan_dep})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=False,
            intended_dep_keys=set(),
            project_root=tmp_path,
        )
        result = CleanupResult(skipped_user_edit=[path])

        with patch(
            "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
            return_value=result,
        ):
            cleanup.run(ctx)

        assert ctx.orphan_cleanup_retained == {"old-skill": {path: "sha256:original"}}

    def test_orphan_no_logger_no_crash(self, tmp_path):
        """When logger is None, orphan cleanup should not raise."""
        orphan_dep = _make_orphan_dep(["file.md"])
        lf = _make_lockfile({"gone": orphan_dep})
        ctx = _make_ctx(
            existing_lockfile=lf,
            only_packages=False,
            intended_dep_keys=set(),
            project_root=tmp_path,
        )
        ctx.logger = None  # no logger

        mock_result = MagicMock()
        mock_result.deleted = ["file.md"]
        mock_result.deleted_targets = []
        mock_result.skipped_user_edit = []

        with (
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ) as remove,
            patch("apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"),
        ):
            cleanup.run(ctx)

        # Without a logger the orphan's files are still removed, only not reported.
        remove.assert_called_once()
        assert remove.call_args.args[0] == ["file.md"]
        assert remove.call_args.kwargs["dep_key"] == "gone"


# ---------------------------------------------------------------------------
# Block 7: stale-file cleanup — no package_deployed_files → block skipped
# ---------------------------------------------------------------------------


class TestStaleCleanupNoPackageDeployedFiles:
    def test_stale_cleanup_skipped_when_no_deployed_files_dict(self):
        lf = _make_lockfile({})
        ctx = _make_ctx(existing_lockfile=lf, package_deployed_files={})
        cleanup.run(ctx)
        ctx.logger.stale_cleanup.assert_not_called()

    def test_skipped_integration_does_not_mark_prior_skills_stale(self):
        prior_skills = [f".agents/skills/skill-{index:02d}/SKILL.md" for index in range(24)]
        previous = _make_orphan_dep(prior_skills)
        ctx = _make_ctx(
            existing_lockfile=_make_lockfile({"pkg": previous}),
            intended_dep_keys={"pkg"},
            package_deployed_files={},
        )
        source = SimpleNamespace(
            ctx=ctx,
            dep_ref=SimpleNamespace(is_local=False, local_path=None),
            INTEGRATE_ERROR_PREFIX="Failed to integrate primitives",
        )
        ctx.skill_subset_from_cli = False
        ctx.skill_subset = None

        run_integration_template(
            source,
            materialization=Materialization(
                package_info=None,
                install_path=Path("/unused"),
                dep_key="pkg",
                deltas={"installed": 0},
            ),
        )

        with patch(
            "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
            return_value=CleanupResult(),
        ) as remove_stale:
            cleanup.run(ctx)

        assert ctx.package_deployed_files == {}
        remove_stale.assert_not_called()

    def test_completed_integration_with_same_prior_skills_has_no_stale_cleanup(self):
        deployed_skills = [f".agents/skills/skill-{index:02d}/SKILL.md" for index in range(24)]
        previous = _make_orphan_dep(deployed_skills)
        ctx = _make_ctx(
            existing_lockfile=_make_lockfile({"pkg": previous}),
            intended_dep_keys={"pkg"},
            package_deployed_files={"pkg": list(deployed_skills)},
        )

        with patch("apm_cli.install.phases.cleanup.remove_stale_deployed_files") as remove_stale:
            cleanup.run(ctx)

        remove_stale.assert_not_called()


# ---------------------------------------------------------------------------
# Block 8: stale-file cleanup — package has errors → skipped
# ---------------------------------------------------------------------------


class TestStaleCleanupErrorPackageSkipped:
    def test_package_with_error_diagnostic_skipped(self):
        lf = _make_lockfile({"pkg-with-error": _make_orphan_dep(["old.md"])})
        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"pkg-with-error"},  # not an orphan
            package_deployed_files={"pkg-with-error": ["new.md"]},
        )
        ctx.diagnostics.count_for_package.return_value = 1  # has errors

        with patch("apm_cli.install.phases.cleanup.remove_stale_deployed_files") as mock_rm:
            cleanup.run(ctx)

        mock_rm.assert_not_called()


# ---------------------------------------------------------------------------
# Block 9: stale-file cleanup — prev_dep not found → skipped
# ---------------------------------------------------------------------------


class TestStaleCleanupNoPrevDep:
    def test_new_package_skipped_no_prev_dep(self):
        lf = MagicMock()
        lf.dependencies = {"new-pkg": _make_orphan_dep(["file.md"])}
        lf.get_dependency.return_value = None  # new package, not in old lockfile

        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"new-pkg"},  # not an orphan
            package_deployed_files={"new-pkg": ["file.md"]},
        )

        with patch("apm_cli.install.phases.cleanup.remove_stale_deployed_files") as mock_rm:
            cleanup.run(ctx)

        mock_rm.assert_not_called()


# ---------------------------------------------------------------------------
# Block 10: stale-file cleanup — no stale files → skipped
# ---------------------------------------------------------------------------


class TestStaleCleanupNoStaleFiles:
    def test_no_stale_files_skips_removal(self):
        prev_dep = _make_orphan_dep(["readme.md"])
        lf = _make_lockfile({"my-pkg": prev_dep})
        lf.get_dependency.return_value = prev_dep

        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"my-pkg"},  # not an orphan
            package_deployed_files={"my-pkg": ["readme.md"]},
        )

        with (
            patch("apm_cli.install.phases.cleanup.detect_stale_files", return_value=[]),
            patch("apm_cli.install.phases.cleanup.remove_stale_deployed_files") as mock_rm,
        ):
            cleanup.run(ctx)

        mock_rm.assert_not_called()


# ---------------------------------------------------------------------------
# Block 11: stale-file cleanup — full stale run
# ---------------------------------------------------------------------------


class TestStaleCleanupFullRun:
    def test_stale_files_removed_and_logger_called(self, tmp_path):
        old, new = ".github/agents/old.md", ".github/agents/new.md"
        prev_dep = _make_orphan_dep([old, new], file_hashes={old: "abc"})
        lf = _make_lockfile({"my-pkg": prev_dep})
        lf.get_dependency.return_value = prev_dep

        new_deployed = [new]
        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"my-pkg"},  # not an orphan
            package_deployed_files={"my-pkg": new_deployed},
            project_root=tmp_path,
        )

        mock_result = MagicMock()
        mock_result.failed = []
        mock_result.deleted = [old]
        mock_result.deleted_targets = []
        mock_result.skipped_user_edit = []

        with (
            patch("apm_cli.install.phases.cleanup.detect_stale_files", return_value=[old]),
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ),
            patch("apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"),
        ):
            cleanup.run(ctx)

        ctx.logger.stale_cleanup.assert_called_once_with("my-pkg", mock_result)

    def test_stale_failed_paths_reinserted_into_deployed(self, tmp_path):
        """Files that failed deletion are re-added to new_deployed."""
        old = ".github/agents/old.md"
        prev_dep = _make_orphan_dep([old])
        lf = _make_lockfile({"pkg": prev_dep})
        lf.get_dependency.return_value = prev_dep

        new_deployed = []
        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"pkg"},  # not an orphan
            package_deployed_files={"pkg": new_deployed},
            project_root=tmp_path,
        )

        mock_result = MagicMock()
        mock_result.failed = [old]
        mock_result.retained = [old]
        mock_result.deleted = []
        mock_result.deleted_targets = []
        mock_result.skipped_user_edit = []

        with (
            patch("apm_cli.install.phases.cleanup.detect_stale_files", return_value=[old]),
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ),
            patch("apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"),
        ):
            cleanup.run(ctx)

        # failed paths must be re-inserted for retry
        assert old in new_deployed

    def test_stale_user_edited_and_unmanaged_paths_remain_tracked(self, tmp_path):
        """Cleanup refusals retain their existing ownership rows for later review."""
        user_edited = ".agents/skills/alpha/SKILL.md"
        unmanaged = ".agents/skills/alpha/extra.txt"
        prev_dep = _make_orphan_dep(
            [user_edited, unmanaged],
            file_hashes={user_edited: "sha256:original"},
        )
        lf = _make_lockfile({"pkg": prev_dep}, target="copilot")
        lf.get_dependency.return_value = prev_dep
        new_deployed: list[str] = []
        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"pkg"},
            package_deployed_files={"pkg": new_deployed},
            project_root=tmp_path,
        )
        result = CleanupResult(
            skipped_user_edit=[user_edited],
            skipped_unmanaged=[unmanaged],
        )

        with (
            patch(
                "apm_cli.install.phases.cleanup.detect_stale_files",
                return_value=[user_edited, unmanaged],
            ),
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=result,
            ),
        ):
            cleanup.run(ctx)

        assert new_deployed == [user_edited, unmanaged]
        assert ctx.package_cleanup_retained == {
            "pkg": {
                user_edited: "sha256:original",
                unmanaged: None,
            }
        }

    def test_stale_cleanup_empty_parents_called(self, tmp_path):
        old = ".github/agents/old.md"
        prev_dep = _make_orphan_dep([old])
        lf = _make_lockfile({"pkg": prev_dep})
        lf.get_dependency.return_value = prev_dep

        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"pkg"},  # not an orphan
            package_deployed_files={"pkg": []},
            project_root=tmp_path,
        )

        fake_target = tmp_path / old
        mock_result = MagicMock()
        mock_result.failed = []
        mock_result.deleted = [old]
        mock_result.deleted_targets = [fake_target]
        mock_result.skipped_user_edit = []

        with (
            patch("apm_cli.install.phases.cleanup.detect_stale_files", return_value=[old]),
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ),
            patch(
                "apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"
            ) as mock_cep,
        ):
            cleanup.run(ctx)

        mock_cep.assert_called_once_with([fake_target], tmp_path)

    def test_stale_cleanup_logs_skipped_user_edit(self, tmp_path):
        edited = ".github/agents/hand-edited.md"
        prev_dep = _make_orphan_dep([edited])
        lf = _make_lockfile({"pkg": prev_dep})
        lf.get_dependency.return_value = prev_dep

        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"pkg"},  # not an orphan
            package_deployed_files={"pkg": []},
            project_root=tmp_path,
        )

        mock_result = MagicMock()
        mock_result.failed = []
        mock_result.deleted = []
        mock_result.deleted_targets = []
        mock_result.skipped_user_edit = [edited]

        with (
            patch("apm_cli.install.phases.cleanup.detect_stale_files", return_value=[edited]),
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ),
            patch("apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"),
        ):
            cleanup.run(ctx)

        ctx.logger.cleanup_skipped_user_edit.assert_not_called()  # named once (R143)

    def test_stale_cleanup_no_logger_no_crash(self, tmp_path):
        old = ".github/agents/old.md"
        prev_dep = _make_orphan_dep([old])
        lf = _make_lockfile({"pkg": prev_dep})
        lf.get_dependency.return_value = prev_dep

        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"pkg"},  # not an orphan
            package_deployed_files={"pkg": []},
            project_root=tmp_path,
        )
        ctx.logger = None

        mock_result = MagicMock()
        mock_result.failed = []
        mock_result.deleted = [old]
        mock_result.deleted_targets = []
        mock_result.skipped_user_edit = []

        with (
            patch("apm_cli.install.phases.cleanup.detect_stale_files", return_value=[old]),
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ) as remove,
            patch("apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"),
        ):
            cleanup.run(ctx)

        # Without a logger the stale file is still removed, only not reported.
        remove.assert_called_once()
        assert set(remove.call_args.args[0]) == {old}
        assert remove.call_args.kwargs["dep_key"] == "pkg"


# ---------------------------------------------------------------------------
# Block 13: cross-package file protection (#1831)
# Files deployed by another package must not be removed as stale.
# ---------------------------------------------------------------------------


class TestCrossPackageProtection:
    """Stale cleanup must skip files still claimed by another package."""

    def test_shared_file_not_removed_when_other_package_deploys_it(self, tmp_path):
        """Issue #1831: if pkg-a no longer deploys shared.md but pkg-b still
        does, cleanup must NOT delete shared.md."""
        prev_dep_a = _make_orphan_dep(
            [".github/agents/shared.md", ".github/agents/only-a.md"],
            file_hashes={".github/agents/shared.md": "abc", ".github/agents/only-a.md": "def"},
        )
        lf = _make_lockfile({"pkg-a": prev_dep_a})
        lf.get_dependency.return_value = prev_dep_a

        # pkg-a no longer deploys either file; pkg-b still deploys shared.md
        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"pkg-a", "pkg-b"},
            package_deployed_files={
                "pkg-a": [],
                "pkg-b": [".github/agents/shared.md"],
            },
            project_root=tmp_path,
        )

        mock_result = MagicMock()
        mock_result.failed = []
        mock_result.deleted = [".github/agents/only-a.md"]
        mock_result.deleted_targets = []
        mock_result.skipped_user_edit = []

        with (
            patch(
                "apm_cli.install.phases.cleanup.detect_stale_files",
                return_value={".github/agents/shared.md", ".github/agents/only-a.md"},
            ),
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ) as mock_rm,
            patch("apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"),
        ):
            cleanup.run(ctx)

        # remove_stale_deployed_files should only receive "only-a.md"
        # because shared.md is still claimed by pkg-b
        call_args = mock_rm.call_args
        stale_passed = call_args[0][0]
        assert ".github/agents/only-a.md" in stale_passed
        assert ".github/agents/shared.md" not in stale_passed
        ctx.logger.verbose_detail.assert_called_once_with(
            "Kept stale file .github/agents/shared.md for pkg-a: "
            "still in use by another package or target."
        )

    def test_file_removed_when_no_other_package_claims_it(self, tmp_path):
        """Normal case: stale file not claimed by any other package is removed."""
        prev_dep = _make_orphan_dep(
            [".github/agents/old.md"],
            file_hashes={".github/agents/old.md": "abc"},
        )
        lf = _make_lockfile({"pkg-a": prev_dep})
        lf.get_dependency.return_value = prev_dep

        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"pkg-a", "pkg-b"},
            package_deployed_files={
                "pkg-a": [],
                "pkg-b": [".github/agents/other.md"],
            },
            project_root=tmp_path,
        )

        mock_result = MagicMock()
        mock_result.failed = []
        mock_result.deleted = [".github/agents/old.md"]
        mock_result.deleted_targets = []
        mock_result.skipped_user_edit = []

        with (
            patch(
                "apm_cli.install.phases.cleanup.detect_stale_files",
                return_value={".github/agents/old.md"},
            ),
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
                return_value=mock_result,
            ) as mock_rm,
            patch("apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"),
        ):
            cleanup.run(ctx)

        # The file should be passed to removal since no other package claims it
        call_args = mock_rm.call_args
        stale_passed = call_args[0][0]
        assert ".github/agents/old.md" in stale_passed


# ---------------------------------------------------------------------------
# Block 14: legacy lockfile graceful skip (#1831)
# When prev_dep.deployed_files is empty (old APM version), stale cleanup
# is safely skipped and the new deployed_files is recorded for next run.
# ---------------------------------------------------------------------------


class TestLegacyLockfileGracefulSkip:
    """Legacy lockfiles with empty deployed_files skip stale cleanup safely."""

    def test_empty_prev_deployed_files_skips_cleanup(self, tmp_path):
        """When previous lockfile has empty deployed_files, no stale removal
        is attempted. The new deployed_files will be recorded for future diffs."""
        prev_dep = _make_orphan_dep([], file_hashes={})
        lf = _make_lockfile({"legacy-pkg": prev_dep})
        lf.get_dependency.return_value = prev_dep

        ctx = _make_ctx(
            existing_lockfile=lf,
            intended_dep_keys={"legacy-pkg"},
            package_deployed_files={
                "legacy-pkg": [".github/agents/new-file.md"],
            },
            project_root=tmp_path,
        )

        with (
            patch(
                "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
            ) as mock_rm,
            patch("apm_cli.install.phases.cleanup.BaseIntegrator.cleanup_empty_parents"),
        ):
            cleanup.run(ctx)

        # No removal should be attempted since there are no previously
        # tracked files to compare against
        mock_rm.assert_not_called()
        ctx.logger.stale_cleanup.assert_not_called()


def test_evidence_built_before_integration_learns_the_skip_set(tmp_path: Path) -> None:
    """#4230: evidence cached early (for overwrite checks) still retains kept members."""
    from types import SimpleNamespace

    from apm_cli.install.phases.cleanup import deployment_evidence
    from apm_cli.integration.cleanup import DeploymentEvidence

    member = ".agents/skills/x/references/a.md"
    early = DeploymentEvidence(deploy_root=tmp_path, receipts={}, render=None, kept=())
    ctx = SimpleNamespace(deployment_evidence=early, kept_deployed_values=frozenset())
    assert not deployment_evidence(ctx).kept(member)
    ctx.kept_deployed_values = frozenset({member})
    evidence = deployment_evidence(ctx)
    assert evidence is early
    assert evidence.kept(member) and evidence.kept(".agents/skills/x")
    assert not tmp_path.joinpath(member).exists()


def test_declared_hook_markers_are_indexed_once_per_orphan_pass(tmp_path: Path, capsys) -> None:
    """#5674 review: three orphans build the declared dependencies' markers once,
    not once per orphan (O(orphans x declared) before: 3 + 3 marker renders, now 3 + 1)."""
    from apm_cli.install.local_bundle_hook_trust import bundle_hook_cleanup_targets
    from apm_cli.models.dependency.reference import DependencyReference

    lf = _make_lockfile({f"gone-{index}": _make_orphan_dep([]) for index in range(3)})
    ctx = _make_ctx(existing_lockfile=lf, intended_dep_keys=set(), project_root=tmp_path)
    ctx.apm_modules_dir = tmp_path
    ctx.deps_to_install = [DependencyReference.parse("acme/kept")]
    # Every hook target was written this run, so each orphan's retirement stops early.
    ctx.targets = bundle_hook_cleanup_targets([], user_scope=False)

    with patch(
        "apm_cli.integration.hook_ownership.dependency_hook_source_marker", return_value="m"
    ) as marker:
        cleanup.run(ctx)

    assert marker.call_count == 3 + 1
    assert not capsys.readouterr().err


@pytest.fixture(autouse=True)
def _path_operation_deletes(monkeypatch):
    """These cells patch Path.unlink/rmdir, as on Windows: no dir_fd, so no pinned deletes."""
    monkeypatch.setattr("os.supports_dir_fd", set())
