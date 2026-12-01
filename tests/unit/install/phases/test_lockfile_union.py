"""Regression traps for target-scoped lockfile manifest reconciliation.

These tests pin the fix for issue #1716: a multi-target deploy must not
leave the committed lockfile manifest single-target. On-disk stale cleanup
is target-scoped (it preserves files belonging to other targets), so the
manifest reconciliation in ``LockfileBuilder._attach_deployed_files`` must
be symmetric -- it must UNION across targets rather than REPLACE with the
current install's target only. Otherwise files deployed by a prior target
(e.g. ``.agents/skills/<s>/SKILL.md`` from the ``copilot`` target) remain on
disk but vanish from the manifest, escaping every manifest-driven audit
gate (deployed-files-present, content-integrity, drift).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from apm_cli.core.deployment_state import (
    DeploymentLedger,
    DeploymentLocator,
    DeploymentRecord,
    LocatorKind,
)
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.phases.lockfile import LockfileBuilder
from apm_cli.integration.cleanup import CleanupResult
from apm_cli.utils.content_hash import compute_file_hash
from tests.utils.deployment_evidence import receipted_evidence


def _target(name, root_dir=None, deploy_roots=None):
    """Build a minimal target-profile stand-in for governance computation."""
    primitives = {}
    for idx, droot in enumerate(deploy_roots or []):
        primitives[f"prim{idx}"] = SimpleNamespace(deploy_root=droot)
    return SimpleNamespace(name=name, root_dir=root_dir, primitives=primitives)


def _deploy_then_edit(root: Path, path: Path, edited: str = "user edit"):
    """Receipt *path* as APM deployed it, then apply a user edit (#3701)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("original", encoding="utf-8")
    evidence = receipted_evidence(path, deploy_root=root)
    path.write_text(edited, encoding="utf-8")
    return evidence


def _ctx(*, package_deployed_files, existing_lockfile, targets, project_root):
    # Files present when the context is built carry deployment receipts (#3701).
    return SimpleNamespace(
        frozen=False,
        package_deployed_files=package_deployed_files,
        existing_lockfile=existing_lockfile,
        targets=targets,
        project_root=project_root,
        deployment_evidence=receipted_evidence(project_root),
    )


def test_target_attribution_setup_does_not_scale_with_file_count() -> None:
    """Canonical attribution builds each target's prefix set once per reconciliation."""
    from apm_cli.install import manifest_reconcile
    from apm_cli.integration.targets import KNOWN_TARGETS

    target = KNOWN_TARGETS["claude"]
    files = [f".claude/skills/shared/{name}.md" for name in ("SKILL", "extra", "notes")]
    hashes = dict.fromkeys(files, "sha256:" + "a" * 64)
    with patch.object(
        manifest_reconcile, "install_governance", wraps=manifest_reconcile.install_governance
    ) as governance:
        actual_files, actual_hashes, ledger = manifest_reconcile.union_preserving(
            files, hashes, [], {}, [target], declared_targets=[target], include_ledger=True
        )

    assert actual_files == files
    assert actual_hashes == hashes
    assert {record.locator.target for record in ledger.records.values()} == {"claude"}
    assert {record.locator.value for record in ledger.records.values()} == set(files)
    assert sum(call.args == ([target],) for call in governance.call_args_list) == 1


class TestAttachDeployedFilesUnion:
    def test_preserves_other_target_entry_when_dep_absent_from_current_install(self, tmp_path):
        """copilot install records .agents/skills; a later copilot-app install
        (which records nothing for this skill-only dep) must NOT erase them."""
        key = "owner/pkg"
        prior = LockFile()
        prior.add_dependency(
            LockedDependency(
                repo_url=key,
                deployed_files=[".agents/skills/demo/SKILL.md", ".github/agents/demo.md"],
                deployed_file_hashes={
                    ".agents/skills/demo/SKILL.md": "sha256:aaa",
                    ".github/agents/demo.md": "sha256:bbb",
                },
            )
        )
        new = LockFile()
        new.add_dependency(LockedDependency(repo_url=key))

        ctx = _ctx(
            package_deployed_files={},  # copilot-app records nothing for this dep
            existing_lockfile=prior,
            targets=[_target("copilot-app")],
            project_root=tmp_path,
        )
        LockfileBuilder(ctx)._attach_deployed_files(new)

        dep = new.get_dependency(key)
        assert ".agents/skills/demo/SKILL.md" in dep.deployed_files
        assert dep.deployed_file_hashes[".agents/skills/demo/SKILL.md"] == "sha256:aaa"

    def test_replaces_current_target_entries_but_unions_other_target(self, tmp_path):
        """A copilot-app install replaces its own URI rows yet preserves the
        file-based copilot entries from the prior install."""
        key = "owner/pkg"
        prior = LockFile()
        prior.add_dependency(
            LockedDependency(
                repo_url=key,
                deployed_files=[
                    ".agents/skills/demo/SKILL.md",
                    "copilot-app-db://workflows/old-id",
                ],
                deployed_file_hashes={".agents/skills/demo/SKILL.md": "sha256:aaa"},
            )
        )
        new = LockFile()
        new.add_dependency(LockedDependency(repo_url=key))

        ctx = _ctx(
            package_deployed_files={key: ["copilot-app-db://workflows/new-id"]},
            existing_lockfile=prior,
            targets=[_target("copilot-app")],
            project_root=tmp_path,
        )
        LockfileBuilder(ctx)._attach_deployed_files(new)

        dep = new.get_dependency(key)
        # The native URI adapter did not delete the old URI, so its prior
        # provenance remains until a later successful cleanup can prove removal.
        assert "copilot-app-db://workflows/new-id" in dep.deployed_files
        assert "copilot-app-db://workflows/old-id" in dep.deployed_files
        # other-target file rows preserved
        assert ".agents/skills/demo/SKILL.md" in dep.deployed_files

    def test_orphan_cleanup_refusal_retains_existing_owner(self):
        """An orphan retained on disk must keep its prior lockfile owner."""
        key = "owner/pkg"
        path = ".agents/skills/alpha/SKILL.md"
        prior = LockFile()
        prior.add_dependency(
            LockedDependency(
                repo_url=key,
                deployed_files=[path],
                deployed_file_hashes={path: "sha256:original"},
            )
        )
        lockfile = LockFile()
        ctx = SimpleNamespace(
            frozen=False,
            existing_lockfile=prior,
            only_packages=None,
            intended_dep_keys=set(),
            update_refs=False,
            orphan_cleanup_retained={key: {path: "sha256:original"}},
        )

        LockfileBuilder(ctx)._merge_existing(lockfile)

        retained = lockfile.get_dependency(key)
        assert retained is not None
        assert retained.deployed_files == [path]
        assert retained.deployed_file_hashes == {path: "sha256:original"}

    def test_lockfile_builder_persists_concrete_row_after_generic_supersession(self, tmp_path):
        """Lockfile projection must not reintroduce a generic row after reconciliation."""
        key = "owner/pkg"
        path = ".agents/skills/demo/SKILL.md"
        deployed = tmp_path / path
        deployed.parent.mkdir(parents=True)
        deployed.write_text("skill", encoding="utf-8")
        (tmp_path / "apm.yml").write_text("targets:\n  - cursor\n", encoding="utf-8")
        prior = LockFile()
        prior.add_dependency(
            LockedDependency(
                repo_url=key,
                deployed_files=[path],
                deployed_file_hashes={path: compute_file_hash(deployed)},
            )
        )
        lockfile = LockFile()
        lockfile.add_dependency(LockedDependency(repo_url=key))
        ctx = _ctx(
            package_deployed_files={key: [path]},
            existing_lockfile=prior,
            targets=[_known("cursor")],
            project_root=tmp_path,
        )
        ctx.apm_package = SimpleNamespace(package_path=tmp_path)
        ctx.scope = None

        LockfileBuilder(ctx)._attach_deployed_files(lockfile)

        records = tuple(lockfile.deployment_ledger.records.values())
        assert len(records) == 1
        assert records[0].locator.target == "cursor"
        assert records[0].owners == (key,)

    def test_file_target_reinstall_drops_stale_in_target_files(self, tmp_path):
        """A same-target reinstall must still drop files removed from the
        package (no false preservation within the governed roots)."""
        key = "owner/pkg"
        (tmp_path / ".github").mkdir()
        kept = tmp_path / ".github" / "kept.md"
        kept.write_text("x", encoding="utf-8")
        prior = LockFile()
        prior.add_dependency(
            LockedDependency(
                repo_url=key,
                deployed_files=[".github/kept.md", ".github/removed.md"],
            )
        )
        new = LockFile()
        new.add_dependency(LockedDependency(repo_url=key))

        ctx = _ctx(
            package_deployed_files={key: [".github/kept.md"]},
            existing_lockfile=prior,
            targets=[_target("copilot", root_dir=".github", deploy_roots=[".agents"])],
            project_root=tmp_path,
        )
        LockfileBuilder(ctx)._attach_deployed_files(new)

        dep = new.get_dependency(key)
        assert ".github/kept.md" in dep.deployed_files
        assert ".github/removed.md" not in dep.deployed_files


class TestCurrentInstallGovernance:
    def test_file_target_includes_root_and_primitive_deploy_roots(self, tmp_path):
        from apm_cli.install.manifest_reconcile import install_governance

        targets = [_target("copilot", root_dir=".github", deploy_roots=[".agents"])]
        file_prefixes, uri_schemes = install_governance(targets)
        assert ".github/" in file_prefixes
        assert ".agents/" in file_prefixes
        assert uri_schemes == set()

    def test_shared_agents_root_is_partitioned_by_primitive_subdirectory(self):
        from apm_cli.install.manifest_reconcile import install_governance

        file_prefixes, _ = install_governance([_known("copilot")])

        assert ".agents/skills/" in file_prefixes
        assert ".agents/" not in file_prefixes

    def test_bounded_governance_partitions_dedicated_roots(self):
        from apm_cli.install.manifest_reconcile import install_governance

        file_prefixes, _ = install_governance([_known("claude"), _known("codex")], bounded=True)

        assert ".claude/skills/" in file_prefixes
        assert ".claude/hooks/" in file_prefixes
        assert ".codex/hooks.json" in file_prefixes
        assert ".agents/skills/" in file_prefixes
        assert ".claude/" not in file_prefixes
        assert ".codex/" not in file_prefixes

    def test_bounded_governance_keeps_generated_files_under_dedicated_roots(self):
        from apm_cli.install.manifest_reconcile import install_governance

        target = SimpleNamespace(
            name="stub",
            root_dir=".stub",
            primitives={"skills": SimpleNamespace(subdir="skills", extension="/SKILL.md")},
            generated_files=("index.json",),
        )
        file_prefixes, _ = install_governance([target], bounded=True)

        assert file_prefixes == {".stub/skills/", ".stub/index.json"}

    def test_shared_root_governs_antigravity_hook_scripts(self):
        """Antigravity's copied hook scripts are its rows, so a hook drop retires them."""
        from apm_cli.install.manifest_reconcile import install_governance

        file_prefixes, _ = install_governance([_known("antigravity")])

        assert ".agents/hooks/" in file_prefixes
        assert ".agents/" not in file_prefixes
        assert ".agents/hooks/" not in install_governance([_known("copilot")])[0]

    @pytest.mark.parametrize(
        ("path", "co_owned", "kept"),
        [
            pytest.param(".agents/hooks/p/scripts/b.sh", False, False, id="own-row-retires"),
            pytest.param(".agents/hooks/p/scripts/b.sh", True, True, id="co-owned-stays"),
            pytest.param(".agents/hooks/q/scripts/b.sh", False, True, id="other-dir-stays"),
        ],
    )
    def test_v0392_legacy_hook_script_rows_are_reattributed(self, tmp_path, path, co_owned, kept):
        """R187: p's own "legacy" row under .agents/hooks/p/ retires; any other stays legacy."""
        from apm_cli.core.deployment_state import (
            DeploymentLedger,
            DeploymentLocator,
            DeploymentRecord,
            LocatorKind,
        )
        from apm_cli.install.manifest_reconcile import union_preserving

        owners = ("./vendor/p", "./vendor/q") if co_owned else ("./vendor/p",)
        locator = DeploymentLocator(LocatorKind.PROJECT_RELATIVE, "legacy", path, None, "project")
        record = DeploymentRecord(locator, owners, owners[-1], "sha256:" + "0" * 64)
        files, _ = union_preserving(
            current_files=[],
            current_hashes={},
            prior_files=[path],
            prior_hashes={path: record.content_hash},
            targets=[_known("antigravity")],
            declared_targets=[_known("antigravity")],
            prior_ledger=DeploymentLedger(records={locator.key: record}),
            owner="./vendor/p",
            project_root=tmp_path,
        )

        assert (path in files) is kept

    def test_shared_root_filename_governance_requires_exact_match(self):
        from apm_cli.install.manifest_reconcile import union_preserving

        lookalike = ".agents/hooks.json.bak"
        files, _ = union_preserving(
            current_files=[],
            current_hashes={},
            prior_files=[lookalike],
            prior_hashes={},
            targets=[_known("antigravity")],
            declared_targets=[_known("antigravity")],
        )

        assert lookalike in files

    def test_copilot_app_target_uses_uri_scheme(self, tmp_path):
        from apm_cli.install.manifest_reconcile import install_governance

        _file_roots, uri_schemes = install_governance([_target("copilot-app")])
        assert any(s.startswith("copilot-app-db://") for s in uri_schemes)

    def test_generic_agents_rows_contract_from_current_skill_claims(self, tmp_path):
        """Explicit caller governance may contract generic rows alongside current claims."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        shared = ".agents/skills/shared/SKILL.md"
        beta_only = ".agents/skills/beta-only/SKILL.md"
        alpha_only = ".agents/skills/alpha-only/SKILL.md"
        for path, content in (
            (shared, "shared"),
            (beta_only, "beta"),
            (alpha_only, "alpha"),
        ):
            target = tmp_path / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        prior_hashes = {
            path: compute_file_hash(tmp_path / path) for path in (shared, beta_only, alpha_only)
        }
        generic_records = {}
        for path, owner in ((shared, "beta"), (beta_only, "beta"), (alpha_only, "alpha")):
            locator = DeploymentLocator(
                kind=LocatorKind.PROJECT_RELATIVE,
                target="agents",
                value=path,
                runtime=None,
                scope="project",
            )
            generic_records[locator.key] = DeploymentRecord(
                locator=locator,
                owners=(owner,),
                active_owner=owner,
                content_hash=prior_hashes[path],
            )

        files, hashes = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="owner/pkg",
            current_files=[shared, beta_only],
            current_hashes={shared: "sha256:shared-current", beta_only: "sha256:beta-current"},
            prior_files=[shared, beta_only, alpha_only],
            prior_hashes=prior_hashes,
            active_targets=[_known("cursor")],
            declared_targets=[_known("cursor")],
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
            prior_ledger=DeploymentLedger(records=generic_records),
            generic_governed_values=frozenset({alpha_only}),
        )

        assert files == [shared, beta_only]
        assert hashes == {shared: "sha256:shared-current", beta_only: "sha256:beta-current"}
        assert not (tmp_path / alpha_only).exists()

    def test_user_edited_generic_agents_row_remains_tracked(self, tmp_path):
        """A generic row survives contraction when cleanup cannot prove ownership."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        alpha_only = ".agents/skills/alpha-only/SKILL.md"
        alpha_path = tmp_path / alpha_only
        evidence = _deploy_then_edit(tmp_path, alpha_path)
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="agents",
            value=alpha_only,
            runtime=None,
            scope="project",
        )
        prior_hash = "sha256:original"
        ledger = DeploymentLedger(
            records={
                locator.key: DeploymentRecord(
                    locator=locator,
                    owners=("alpha",),
                    active_owner="alpha",
                    content_hash=prior_hash,
                )
            }
        )

        files, hashes = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="owner/pkg",
            current_files=[],
            current_hashes={},
            prior_files=[alpha_only],
            prior_hashes={alpha_only: prior_hash},
            active_targets=[_known("cursor")],
            declared_targets=[_known("cursor")],
            diagnostics=DiagnosticCollector(),
            evidence=evidence,
            prior_ledger=ledger,
        )

        assert files == [alpha_only]
        assert hashes == {alpha_only: prior_hash}
        assert alpha_path.read_text(encoding="utf-8") == "user edit"

    @pytest.mark.parametrize("retained", [True, False])
    def test_row_this_run_retained_is_never_stale(self, tmp_path, retained):
        """#4230: a value the run skipped keeps its row and file; the control is removed."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        alpha_only = ".agents/skills/alpha-only/SKILL.md"
        alpha_path = tmp_path / alpha_only
        alpha_path.parent.mkdir(parents=True)
        alpha_path.write_text("original", encoding="utf-8")
        original_hash = compute_file_hash(alpha_path)
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="copilot",
            value=alpha_only,
            runtime=None,
            scope="project",
        )
        ledger = DeploymentLedger(
            records={
                locator.key: DeploymentRecord(
                    locator=locator,
                    owners=("alpha",),
                    active_owner="alpha",
                    content_hash=original_hash,
                )
            }
        )

        files, hashes = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="owner/pkg",
            current_files=[],
            current_hashes={},
            prior_files=[alpha_only],
            prior_hashes={alpha_only: original_hash},
            active_targets=[_known("copilot")],
            declared_targets=[_known("copilot")],
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
            prior_ledger=ledger,
            current_run_trusted=True,
            retained_values=frozenset({alpha_only}) if retained else frozenset(),
        )

        if retained:
            assert files == [alpha_only]
            assert hashes == {alpha_only: original_hash}
            assert alpha_path.read_text(encoding="utf-8") == "original"
        else:
            assert files == []
            assert not alpha_path.exists()

    def test_generic_agents_row_is_preserved_when_current_run_failed(self, tmp_path):
        """An integration error is not permission to contract an existing row."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        alpha_only = ".agents/skills/alpha-only/SKILL.md"
        alpha_path = tmp_path / alpha_only
        alpha_path.parent.mkdir(parents=True)
        alpha_path.write_text("original", encoding="utf-8")
        original_hash = compute_file_hash(alpha_path)
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="agents",
            value=alpha_only,
            runtime=None,
            scope="project",
        )
        ledger = DeploymentLedger(
            records={
                locator.key: DeploymentRecord(
                    locator=locator,
                    owners=("alpha",),
                    active_owner="alpha",
                    content_hash=original_hash,
                )
            }
        )

        files, hashes = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="owner/pkg",
            current_files=[],
            current_hashes={},
            prior_files=[alpha_only],
            prior_hashes={alpha_only: original_hash},
            active_targets=[_known("cursor")],
            declared_targets=[_known("cursor")],
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
            prior_ledger=ledger,
            current_run_trusted=False,
        )

        assert files == [alpha_only]
        assert hashes == {alpha_only: original_hash}
        assert alpha_path.read_text(encoding="utf-8") == "original"

    @pytest.mark.parametrize(
        ("manifest", "active"),
        [
            (("claude", "copilot"), ("claude", "copilot")),
            (("claude", "copilot"), ("copilot",)),
            (("vscode",), ("copilot",)),
            (("vscode", "codex"), ("codex",)),
        ],
        ids=[
            "all-manifest-targets-active",
            "narrowed-to-copilot",
            "alias-target-active",
            "alias-target-narrowed-away",
        ],
    )
    @pytest.mark.parametrize("owner", [".", "owner/pkg"], ids=["local", "dependency"])
    def test_generic_agents_row_requires_more_than_declared_target_governance(
        self,
        tmp_path: Path,
        manifest: tuple[str, ...],
        active: tuple[str, ...],
        owner: str,
    ) -> None:
        """Full and narrowed installs preserve unknown history but attribute current proofs."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.install.phases.targets import declared_target_profiles
        from apm_cli.utils.diagnostics import DiagnosticCollector

        declared = "".join(f"  - {name}\n" for name in manifest)
        (tmp_path / "apm.yml").write_text(f"targets:\n{declared}", encoding="utf-8")
        ctx = SimpleNamespace(apm_package=SimpleNamespace(package_path=tmp_path), scope=None)
        kept = ".agents/skills/kept/SKILL.md"
        renamed = ".agents/skills/renamed/SKILL.md"
        for path in (kept, renamed):
            target = tmp_path / path
            target.parent.mkdir(parents=True)
            target.write_text(path, encoding="utf-8")
        prior_hashes = {path: compute_file_hash(tmp_path / path) for path in (kept, renamed)}
        records = {}
        for path in (kept, renamed):
            locator = DeploymentLocator(
                kind=LocatorKind.PROJECT_RELATIVE,
                target="legacy",
                value=path,
                runtime=None,
                scope="project",
            )
            records[locator.key] = DeploymentRecord(
                locator=locator,
                owners=(owner,),
                active_owner=owner,
                content_hash=prior_hashes[path],
            )

        files, hashes, ledger = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="<local .apm/>",
            current_files=[kept],
            current_hashes={kept: prior_hashes[kept]},
            prior_files=[kept, renamed],
            prior_hashes=prior_hashes,
            active_targets=[_known(name) for name in active],
            declared_targets=declared_target_profiles(ctx),
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
            prior_ledger=DeploymentLedger(records=records),
            owner=owner,
            include_ledger=True,
        )

        assert renamed in files
        assert hashes[renamed] == prior_hashes[renamed]
        assert (tmp_path / renamed).read_text(encoding="utf-8") == renamed
        targets_by_value = {
            record.locator.value: record.locator.target for record in ledger.records.values()
        }
        assert targets_by_value[renamed] == "legacy"
        assert targets_by_value[kept] in active

    @pytest.mark.parametrize(
        ("declared_names", "owners", "trusted", "lock_only"),
        [
            (("claude", "copilot"), (".", "local-bundle"), True, False),
            (("openclaw",), (".",), True, False),
            ((), (".",), True, False),
            (("claude", "copilot"), (".",), False, False),
            (("claude", "copilot"), (".",), True, True),
            (("claude", "copilot", "codex"), ("owner/pkg",), True, False),
            (("claude", "copilot"), ("owner/pkg",), False, False),
            (("claude", "copilot"), ("owner/pkg",), True, True),
        ],
        ids=[
            "local-bundle-row",
            "no-manifest-target",
            "empty-declared-universe",
            "untrusted-run",
            "lock-only",
            "dependency-narrowed-run",
            "dependency-untrusted-run",
            "dependency-lock-only",
        ],
    )
    def test_generic_agents_row_survives_without_contraction_evidence(
        self,
        tmp_path: Path,
        declared_names: tuple[str, ...],
        owners: tuple[str, ...],
        trusted: bool,
        lock_only: bool,
    ) -> None:
        """Bundle output, unproven runs, and ``apm lock`` never sweep generic rows."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        path = ".agents/skills/kept/SKILL.md"
        deployed = tmp_path / path
        deployed.parent.mkdir(parents=True)
        deployed.write_text("kept", encoding="utf-8")
        content_hash = compute_file_hash(deployed)
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="legacy",
            value=path,
            runtime=None,
            scope="project",
        )
        ledger = DeploymentLedger(
            records={
                locator.key: DeploymentRecord(
                    locator=locator,
                    owners=owners,
                    active_owner=owners[-1],
                    content_hash=content_hash,
                )
            }
        )

        dependency = owners[0] != "."
        files, _ = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key=owners[0] if dependency else "<local .apm/>",
            current_files=[],
            current_hashes={},
            prior_files=[path],
            prior_hashes={path: content_hash},
            active_targets=[_known("claude"), _known("copilot")],
            declared_targets=[_known(name) for name in declared_names],
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
            prior_ledger=ledger,
            current_run_trusted=trusted,
            owner=owners[0] if dependency else "legacy",
            apply_disk_deletion=not lock_only,
        )

        assert files == [path]
        assert deployed.exists()

    def test_hashless_generic_file_row_is_never_swept(self, tmp_path: Path) -> None:
        """Without a recorded hash the user-edit gate cannot run, so the file row stays."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        path = ".agents/skills/old/SKILL.md"
        deployed = tmp_path / path
        evidence = _deploy_then_edit(tmp_path, deployed)
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="legacy",
            value=path,
            runtime=None,
            scope="project",
        )
        targets = [_known("claude"), _known("copilot")]

        files, _ = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="<local .apm/>",
            current_files=[],
            current_hashes={},
            prior_files=[path],
            prior_hashes={},
            active_targets=targets,
            declared_targets=targets,
            diagnostics=DiagnosticCollector(),
            evidence=evidence,
            prior_ledger=DeploymentLedger(
                records={
                    locator.key: DeploymentRecord(
                        locator=locator, owners=(".",), active_owner=".", content_hash=None
                    )
                }
            ),
        )

        assert files == [path]
        assert deployed.read_text(encoding="utf-8") == "user edit"

    def test_explicit_generic_sweep_never_reaches_bundle_output(self, tmp_path: Path) -> None:
        """A caller-supplied sweep set (selected-owner uninstall) still exempts bundle rows."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        path = ".agents/skills/bundled/SKILL.md"
        deployed = tmp_path / path
        deployed.parent.mkdir(parents=True)
        deployed.write_text("bundled", encoding="utf-8")
        content_hash = compute_file_hash(deployed)
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="legacy",
            value=path,
            runtime=None,
            scope="project",
        )

        files, _ = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="owner/pkg",
            current_files=[],
            current_hashes={},
            prior_files=[path],
            prior_hashes={path: content_hash},
            active_targets=[_known("copilot")],
            declared_targets=[_known("copilot")],
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
            prior_ledger=DeploymentLedger(
                records={
                    locator.key: DeploymentRecord(
                        locator=locator,
                        owners=("owner/pkg", "local-bundle"),
                        active_owner="local-bundle",
                        content_hash=content_hash,
                    )
                }
            ),
            owner="owner/pkg",
            generic_governed_values=frozenset({path}),
        )

        assert files == [path]
        assert deployed.exists()

    @pytest.mark.parametrize(
        "manifest",
        [("vscode",), ("vscode", "copilot")],
        ids=["alias-only", "alias-and-canonical"],
    )
    def test_declared_universe_resolves_manifest_aliases_once(
        self, tmp_path: Path, manifest: tuple[str, ...]
    ) -> None:
        """Every declared-universe consumer sees an alias as its canonical target, once."""
        from apm_cli.install.manifest_reconcile import declared_target_profiles

        declared = "".join(f"  - {name}\n" for name in manifest)
        (tmp_path / "apm.yml").write_text(f"targets:\n{declared}", encoding="utf-8")

        names = [profile.name for profile in declared_target_profiles(tmp_path) or ()]

        assert names.count("copilot") == 1
        assert "vscode" not in names

    def test_unattributed_uri_row_is_left_to_its_native_adapter(self, tmp_path: Path) -> None:
        """The generic sweep only contracts file rows; URI rows keep their own cleanup."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        uri = "cowork://skills/kept/SKILL.md"
        locator = DeploymentLocator(
            kind=LocatorKind.URI,
            target="cowork",
            value=uri,
            runtime=None,
            scope="project",
        )
        targets = [_known("copilot"), _known("copilot-cowork")]

        with patch("apm_cli.integration.cleanup.remove_stale_deployed_files") as cleanup:
            files, _ = reconcile_deployed_block(
                project_root=tmp_path,
                dep_key="<local .apm/>",
                current_files=[],
                current_hashes={},
                prior_files=[uri],
                prior_hashes={},
                active_targets=targets,
                declared_targets=targets,
                diagnostics=DiagnosticCollector(),
                evidence=receipted_evidence(tmp_path),
                prior_ledger=DeploymentLedger(
                    records={
                        locator.key: DeploymentRecord(
                            locator=locator,
                            owners=(".",),
                            active_owner=".",
                            content_hash=None,
                        )
                    }
                ),
            )

        cleanup.assert_not_called()
        assert files == [uri]

    def test_cleanup_retention_never_rehashes_a_user_edited_path(self, tmp_path):
        """A cleanup refusal keeps its original provenance instead of adopting edits."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        alpha_only = ".agents/skills/alpha-only/SKILL.md"
        alpha_path = tmp_path / alpha_only
        evidence = _deploy_then_edit(tmp_path, alpha_path)
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="agents",
            value=alpha_only,
            runtime=None,
            scope="project",
        )
        original_hash = "sha256:original"
        ledger = DeploymentLedger(
            records={
                locator.key: DeploymentRecord(
                    locator=locator,
                    owners=("alpha",),
                    active_owner="alpha",
                    content_hash=original_hash,
                )
            }
        )

        files, hashes = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="owner/pkg",
            current_files=[alpha_only],
            current_hashes={alpha_only: "sha256:user-edit"},
            prior_files=[alpha_only],
            prior_hashes={alpha_only: original_hash},
            active_targets=[_known("cursor")],
            declared_targets=[_known("cursor")],
            diagnostics=DiagnosticCollector(),
            evidence=evidence,
            prior_ledger=ledger,
            cleanup_retained_hashes={alpha_only: original_hash},
        )

        assert files == [alpha_only]
        assert hashes == {alpha_only: original_hash}
        assert alpha_path.read_text(encoding="utf-8") == "user edit"

    @pytest.mark.parametrize(
        "cleanup_result",
        (
            CleanupResult(failed=["cowork://skills/alpha/SKILL.md"]),
            CleanupResult(skipped_user_edit=["cowork://skills/alpha/SKILL.md"]),
            CleanupResult(skipped_unmanaged=["cowork://skills/alpha/SKILL.md"]),
        ),
    )
    def test_uri_cleanup_retains_its_existing_provenance(self, tmp_path, cleanup_result):
        """Every URI cleanup refusal remains auditable for a later retry."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        uri = "cowork://skills/alpha/SKILL.md"
        locator = DeploymentLocator(
            kind=LocatorKind.URI,
            target="copilot-cowork",
            value=uri,
            runtime=None,
            scope="project",
        )
        original_hash = "sha256:original"
        ledger = DeploymentLedger(
            records={
                locator.key: DeploymentRecord(
                    locator=locator,
                    owners=("alpha",),
                    active_owner="alpha",
                    content_hash=original_hash,
                )
            }
        )

        with patch(
            "apm_cli.integration.cleanup.remove_stale_deployed_files",
            return_value=cleanup_result,
        ):
            files, hashes = reconcile_deployed_block(
                project_root=tmp_path,
                dep_key="owner/pkg",
                current_files=[],
                current_hashes={},
                prior_files=[uri],
                prior_hashes={uri: original_hash},
                active_targets=[_known("cursor")],
                declared_targets=[_known("cursor")],
                diagnostics=DiagnosticCollector(),
                evidence=receipted_evidence(tmp_path),
                prior_ledger=ledger,
            )

        assert files == [uri]
        assert hashes == {uri: original_hash}

    def test_stale_owner_orphan_lingering_in_files_is_removed(self, tmp_path):
        """A shared-root value that lost its ledger owner but lingers in the
        current claim is a physical orphan and must be routed to cleanup.

        This is the shared-root skill orphan: a prior Cursor-owned
        ``.agents/skills/<s>/SKILL.md`` row is reconciled away on a narrow to
        Claude, yet the file lingers in the current claim (a stale-cleanup
        retention re-insertion). It must not survive as a rowless on-disk orphan.
        """
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        shared = ".agents/skills/scope/SKILL.md"
        shared_path = tmp_path / shared
        shared_path.parent.mkdir(parents=True)
        shared_path.write_text("skill body", encoding="utf-8")
        recorded = compute_file_hash(shared_path)
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="cursor",
            value=shared,
            runtime=None,
            scope="project",
        )
        ledger = DeploymentLedger(
            records={
                locator.key: DeploymentRecord(
                    locator=locator,
                    owners=("owner/pkg",),
                    active_owner="owner/pkg",
                    content_hash=recorded,
                )
            }
        )

        files, hashes = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="owner/pkg",
            current_files=[shared],
            current_hashes={shared: recorded},
            prior_files=[shared],
            prior_hashes={shared: recorded},
            active_targets=[_known("claude")],
            declared_targets=[_known("claude")],
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
            prior_ledger=ledger,
            cleanup_retained_hashes={shared: recorded},
        )

        assert shared not in files
        assert shared not in hashes
        assert not shared_path.exists()

    def test_stale_orphan_preserved_when_another_active_target_still_owns(self, tmp_path):
        """The shared-root value survives while a concrete active target claims it.

        When Cursor stays active alongside Claude, the reconciled ledger keeps a
        surviving record for the shared skill, so it must never be treated as an
        orphan even though a prior row named Cursor as owner.
        """
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        shared = ".agents/skills/scope/SKILL.md"
        shared_path = tmp_path / shared
        shared_path.parent.mkdir(parents=True)
        shared_path.write_text("skill body", encoding="utf-8")
        recorded = compute_file_hash(shared_path)
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="cursor",
            value=shared,
            runtime=None,
            scope="project",
        )
        ledger = DeploymentLedger(
            records={
                locator.key: DeploymentRecord(
                    locator=locator,
                    owners=("owner/pkg",),
                    active_owner="owner/pkg",
                    content_hash=recorded,
                )
            }
        )

        files, _hashes = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="owner/pkg",
            current_files=[shared],
            current_hashes={shared: recorded},
            prior_files=[shared],
            prior_hashes={shared: recorded},
            active_targets=[_known("claude"), _known("cursor")],
            declared_targets=[_known("claude"), _known("cursor")],
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
            prior_ledger=ledger,
        )

        assert shared in files
        assert shared_path.exists()

    def test_lingering_stale_orphan_preserves_user_edits(self, tmp_path):
        """A user-modified lingering orphan is refused by the provenance gate.

        The bytes differ from the recorded hash, so the cleanup chokepoint keeps
        the file and its prior owner row is re-established -- no data loss, no
        rowless orphan.
        """
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        shared = ".agents/skills/scope/SKILL.md"
        shared_path = tmp_path / shared
        evidence = _deploy_then_edit(tmp_path, shared_path)
        recorded = "sha256:original"
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="cursor",
            value=shared,
            runtime=None,
            scope="project",
        )
        ledger = DeploymentLedger(
            records={
                locator.key: DeploymentRecord(
                    locator=locator,
                    owners=("owner/pkg",),
                    active_owner="owner/pkg",
                    content_hash=recorded,
                )
            }
        )

        files, hashes = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="owner/pkg",
            current_files=[shared],
            current_hashes={shared: recorded},
            prior_files=[shared],
            prior_hashes={shared: recorded},
            active_targets=[_known("claude")],
            declared_targets=[_known("claude")],
            diagnostics=DiagnosticCollector(),
            evidence=evidence,
            prior_ledger=ledger,
            cleanup_retained_hashes={shared: recorded},
        )

        assert shared in files
        assert hashes[shared] == recorded
        assert shared_path.read_text(encoding="utf-8") == "user edit"

    def test_lingering_stale_orphan_failed_cleanup_retains_row(self, tmp_path):
        """A failed unlink fails closed: the lingering orphan keeps its row."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        shared = ".agents/skills/scope/SKILL.md"
        recorded = "sha256:original"
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="cursor",
            value=shared,
            runtime=None,
            scope="project",
        )
        ledger = DeploymentLedger(
            records={
                locator.key: DeploymentRecord(
                    locator=locator,
                    owners=("owner/pkg",),
                    active_owner="owner/pkg",
                    content_hash=recorded,
                )
            }
        )

        with patch(
            "apm_cli.integration.cleanup.remove_stale_deployed_files",
            return_value=CleanupResult(failed=[shared]),
        ):
            files, hashes = reconcile_deployed_block(
                project_root=tmp_path,
                dep_key="owner/pkg",
                current_files=[shared],
                current_hashes={shared: recorded},
                prior_files=[shared],
                prior_hashes={shared: recorded},
                active_targets=[_known("claude")],
                declared_targets=[_known("claude")],
                diagnostics=DiagnosticCollector(),
                evidence=receipted_evidence(tmp_path),
                prior_ledger=ledger,
                cleanup_retained_hashes={shared: recorded},
            )

        assert shared in files
        assert hashes[shared] == recorded


class TestLocalDeployedFilesUnion:
    def test_copilot_app_install_preserves_prior_copilot_local_files(self):
        """The project-root local_deployed_files block must also union: a
        copilot-app install (no project file deployment) must NOT erase the
        .agents/.github files a prior copilot install recorded -- the bug that
        wiped content-integrity coverage entirely (issue #1716)."""
        from apm_cli.install.manifest_reconcile import union_preserving

        prior_files = [".agents/skills/demo/SKILL.md", ".github/agents/demo.md"]
        prior_hashes = {
            ".agents/skills/demo/SKILL.md": "sha256:aaa",
            ".github/agents/demo.md": "sha256:bbb",
        }
        files, hashes = union_preserving(
            current_files=[],  # copilot-app deploys no project files
            current_hashes={},
            prior_files=prior_files,
            prior_hashes=prior_hashes,
            targets=[_target("copilot-app")],
        )
        assert ".agents/skills/demo/SKILL.md" in files
        assert hashes[".agents/skills/demo/SKILL.md"] == "sha256:aaa"

    def test_same_target_reinstall_drops_removed_local_file(self):
        from apm_cli.install.manifest_reconcile import union_preserving

        files, _ = union_preserving(
            current_files=[".agents/skills/demo/SKILL.md"],
            current_hashes={".agents/skills/demo/SKILL.md": "sha256:new"},
            prior_files=[".agents/skills/demo/SKILL.md", ".agents/skills/gone/SKILL.md"],
            prior_hashes={},
            targets=[_target("copilot", root_dir=".github", deploy_roots=[".agents"])],
        )
        assert ".agents/skills/demo/SKILL.md" in files
        assert ".agents/skills/gone/SKILL.md" not in files


# Consumer of issue #2059: declares five targets, none of them windsurf.
_CONSUMER_5 = ("claude", "codex", "copilot", "cursor", "gemini")


def _known(name):
    from apm_cli.integration.targets import KNOWN_TARGETS

    return KNOWN_TARGETS[name]


def _seed_multiple_cowork_mounts(home: Path) -> None:
    cloud_storage = home / "Library" / "CloudStorage"
    for dirname in ("OneDrive-Org", "OneDrive-SharedLibraries-Team"):
        (cloud_storage / dirname).mkdir(parents=True)


def _isolate_cowork_config(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    from apm_cli import config

    config_dir = home / ".apm"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("APM_COPILOT_COWORK_SKILLS_DIR", raising=False)
    monkeypatch.delenv("ONEDRIVECOMMERCIAL", raising=False)
    monkeypatch.delenv("ONEDRIVE", raising=False)
    monkeypatch.setattr(config, "CONFIG_DIR", str(config_dir))
    monkeypatch.setattr(config, "CONFIG_FILE", str(config_dir / "config.json"))
    monkeypatch.setattr(config, "_config_cache", None)


class TestInactiveExperimentalResolverGating:
    def test_declared_profiles_skip_inactive_resolvers_with_multiple_mounts(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from apm_cli.install.manifest_reconcile import declared_target_profiles
        from apm_cli.utils.diagnostics import CATEGORY_INFO, DiagnosticCollector

        home = tmp_path / "home"
        _seed_multiple_cowork_mounts(home)
        _isolate_cowork_config(monkeypatch, home)
        project = tmp_path / "project"
        project.mkdir()
        (project / "apm.yml").write_text(
            "name: inactive-resolver-consumer\n"
            "version: 0.1.0\n"
            "targets:\n"
            "  - copilot\n"
            "  - claude\n"
            "  - codex\n",
            encoding="utf-8",
        )
        diagnostics = DiagnosticCollector(verbose=True)

        profiles = declared_target_profiles(
            project,
            user_scope=True,
            active_targets=[_known("copilot"), _known("claude"), _known("codex")],
            diagnostics=diagnostics,
        )

        names = {profile.name for profile in profiles or []}
        assert {"copilot", "claude", "codex"} <= names
        cowork_profile = next(
            profile for profile in profiles or [] if profile.name == "copilot-cowork"
        )
        assert cowork_profile.resolved_deploy_root is None
        info_messages = {
            diagnostic.message for diagnostic in diagnostics.by_category().get(CATEGORY_INFO, ())
        }
        assert (
            "Skipped inactive experimental resolver for target 'copilot-cowork' "
            "during lockfile reconciliation."
        ) in info_messages

        # The expected skip is noise for users who never opted in (#3994).
        quiet = DiagnosticCollector(verbose=False)
        declared_target_profiles(
            project,
            user_scope=True,
            active_targets=[_known("copilot"), _known("claude"), _known("codex")],
            diagnostics=quiet,
        )
        assert not quiet.by_category().get(CATEGORY_INFO)

    @pytest.mark.windows_compat
    def test_explicit_experimental_resolver_failure_is_not_silenced(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from apm_cli.integration.copilot_cowork_paths import CoworkResolutionError
        from apm_cli.integration.targets import resolve_targets

        home = tmp_path / "home"
        _seed_multiple_cowork_mounts(home)
        _isolate_cowork_config(monkeypatch, home)
        config_dir = home / ".apm"
        config_dir.mkdir(parents=True)
        (config_dir / "config.json").write_text(
            '{"default_client":"vscode","experimental":{"copilot_cowork":true}}',
            encoding="utf-8",
        )
        monkeypatch.setenv(
            "APM_COPILOT_COWORK_SKILLS_DIR",
            str(home / ".." / "outside-cowork" / "skills"),
        )

        with pytest.raises(
            CoworkResolutionError,
            match="contains a traversal sequence",
        ):
            resolve_targets(
                tmp_path,
                user_scope=True,
                explicit_target="copilot-cowork",
            )


class TestInactiveTargetGhostDrop:
    """Issue #2059: a prior ``deployed_files`` entry for a target the consumer
    never DECLARES (e.g. a dependency's package-declared ``windsurf`` skill
    paths) must be dropped rather than re-preserved forever. Otherwise it never
    exists on disk yet lingers in the lock, failing ``deployed-files-present``
    permanently on fresh checkouts."""

    def test_union_drops_ghost_when_declared_universe_known(self):
        from apm_cli.install.manifest_reconcile import union_preserving

        declared = [_known(n) for n in _CONSUMER_5]  # no windsurf
        current = [".agents/skills/az/foo/SKILL.md", ".claude/skills/az/foo/SKILL.md"]
        ghost = ".windsurf/skills/az/foo/SKILL.md"
        files, hashes = union_preserving(
            current_files=current,
            current_hashes={p: "sha256:new" for p in current},
            prior_files=[*current, ghost],
            prior_hashes={ghost: "sha256:ghost"},
            targets=declared,
            declared_targets=declared,
        )
        assert ghost not in files
        assert ghost not in hashes
        assert set(current).issubset(set(files))

    def test_union_preserves_declared_but_narrowed_target(self):
        """--target narrows this run to copilot, but claude IS declared: keep
        claude's prior file (legit sibling target) yet still drop the windsurf
        ghost (never declared)."""
        from apm_cli.install.manifest_reconcile import union_preserving

        declared = [_known(n) for n in _CONSUMER_5]
        claude_file = ".claude/skills/az/foo/SKILL.md"
        ghost = ".windsurf/skills/az/foo/SKILL.md"
        files, _ = union_preserving(
            current_files=[".agents/skills/az/foo/SKILL.md"],
            current_hashes={},
            prior_files=[".agents/skills/az/foo/SKILL.md", claude_file, ghost],
            prior_hashes={},
            targets=[_known("copilot")],
            declared_targets=declared,
        )
        assert claude_file in files
        assert ghost not in files

    def test_union_preserves_declared_sibling_under_shared_agents_root(self):
        """Copilot owns .agents/skills, not Antigravity's .agents/rules."""
        from apm_cli.install.manifest_reconcile import union_preserving

        rule = ".agents/rules/keep.md"
        files, hashes = union_preserving(
            current_files=[".agents/skills/demo/SKILL.md"],
            current_hashes={},
            prior_files=[rule],
            prior_hashes={rule: "sha256:rule"},
            targets=[_known("copilot")],
            declared_targets=[_known("copilot"), _known("antigravity")],
        )

        assert rule in files
        assert hashes[rule] == "sha256:rule"

    def test_union_drops_undeclared_target_under_shared_agents_root(self):
        from apm_cli.install.manifest_reconcile import union_preserving

        ghost = ".agents/rules/ghost.md"
        files, _ = union_preserving(
            current_files=[".agents/skills/demo/SKILL.md"],
            current_hashes={},
            prior_files=[ghost],
            prior_hashes={},
            targets=[_known("copilot")],
            declared_targets=[_known("copilot")],
        )

        assert ghost not in files

    def test_exact_shared_root_filename_tracks_declared_sibling(self):
        from apm_cli.install.manifest_reconcile import union_preserving

        hooks = ".agents/hooks.json"
        active = [_known("copilot")]
        preserved, _ = union_preserving(
            current_files=[],
            current_hashes={},
            prior_files=[hooks],
            prior_hashes={},
            targets=active,
            declared_targets=[*active, _known("antigravity")],
        )
        dropped, _ = union_preserving(
            current_files=[],
            current_hashes={},
            prior_files=[hooks],
            prior_hashes={},
            targets=active,
            declared_targets=active,
        )

        assert preserved == [hooks]
        assert dropped == []

    def test_union_declared_none_preserves_all_legacy(self):
        """No declared universe (auto-detect / --target-only consumer) keeps the
        legacy preserve-all behaviour so a genuine multi-target deploy is never
        clobbered (issue #1716)."""
        from apm_cli.install.manifest_reconcile import union_preserving

        # Active target is copilot-app (URI scheme; governs no file root), so
        # under legacy preserve-all BOTH prior file rows survive.
        prior = [".windsurf/skills/x/SKILL.md", ".agents/skills/demo/SKILL.md"]
        files, _ = union_preserving(
            current_files=[],
            current_hashes={},
            prior_files=prior,
            prior_hashes={},
            targets=[_known("copilot-app")],
            declared_targets=None,
        )
        assert set(prior).issubset(set(files))

    def test_union_declared_universe_still_preserves_1716_sibling(self):
        """The #1716 contract survives declared-gating: a copilot-app run keeps
        the prior copilot file rows when copilot is in the declared universe."""
        from apm_cli.install.manifest_reconcile import union_preserving

        declared = [_known("copilot"), _known("copilot-app")]
        prior = [".agents/skills/demo/SKILL.md", "copilot-app-db://workflows/old"]
        files, _ = union_preserving(
            current_files=["copilot-app-db://workflows/new"],
            current_hashes={},
            prior_files=prior,
            prior_hashes={},
            targets=[_known("copilot-app")],
            declared_targets=declared,
        )
        assert ".agents/skills/demo/SKILL.md" in files
        assert "copilot-app-db://workflows/new" in files
        assert "copilot-app-db://workflows/old" not in files

    def test_state_reconcile_without_declared_universe_preserves_sibling(self, tmp_path):
        """Command entrypoints retain legacy multi-target state without targets."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_state
        from apm_cli.utils.diagnostics import DiagnosticCollector

        sibling = ".windsurf/rules/keep.md"
        lockfile = LockFile()
        lockfile.add_dependency(
            LockedDependency(
                repo_url="owner/pkg",
                deployed_files=[sibling],
                deployed_file_hashes={sibling: "sha256:old"},
            )
        )

        changed = reconcile_deployed_state(
            project_root=tmp_path,
            lockfile=lockfile,
            active_targets=[_known("copilot")],
            declared_targets=None,
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
        )

        assert not changed
        assert lockfile.get_dependency("owner/pkg").deployed_files == [sibling]

    def test_gated_dynamic_target_uri_never_treated_as_ghost(self, tmp_path):
        """A consumer that declares only canonical ``copilot`` but uses the
        gated ``copilot-app`` target (activated by flag/detection, NOT
        declarable in apm.yml) must keep its ``copilot-app-db://`` rows across a
        run that does not activate copilot-app -- while a windsurf ghost the
        consumer never uses is still dropped. Guards against the declared
        universe being *only* apm.yml canonical targets, which would regress the
        #1716 copilot-app preservation contract."""
        from apm_cli.install.manifest_reconcile import union_preserving
        from apm_cli.install.phases.targets import declared_target_profiles

        (tmp_path / "apm.yml").write_text("targets:\n  - copilot\n", encoding="utf-8")
        ctx = SimpleNamespace(apm_package=SimpleNamespace(package_path=tmp_path), scope=None)
        declared = declared_target_profiles(ctx)
        uri = "copilot-app-db://workflows/old"
        ghost = ".windsurf/rules/ghost.md"
        files, _ = union_preserving(
            current_files=[".agents/skills/demo/SKILL.md"],
            current_hashes={},
            prior_files=[".agents/skills/demo/SKILL.md", uri, ghost],
            prior_hashes={},
            targets=[_known("copilot")],
            declared_targets=declared,
        )
        assert uri in files  # gated dynamic target row preserved
        assert ghost not in files  # canonical undeclared target ghost dropped

    def test_attach_deployed_files_drops_ghost_from_apm_yml_targets(self, tmp_path):
        """End-to-end wiring: ``_attach_deployed_files`` reads the consumer's
        declared targets from apm.yml and drops the windsurf ghost while keeping
        the active-target file."""
        (tmp_path / "apm.yml").write_text("targets:\n  - claude\n  - copilot\n", encoding="utf-8")
        key = "owner/pkg"
        ghost = ".windsurf/skills/demo/SKILL.md"
        active_file = ".agents/skills/demo/SKILL.md"
        prior = LockFile()
        prior.add_dependency(
            LockedDependency(
                repo_url=key,
                deployed_files=[active_file, ghost],
                deployed_file_hashes={active_file: "sha256:a", ghost: "sha256:g"},
            )
        )
        new = LockFile()
        new.add_dependency(LockedDependency(repo_url=key))

        ctx = SimpleNamespace(
            frozen=False,
            package_deployed_files={key: [active_file]},
            existing_lockfile=prior,
            targets=[_known("claude"), _known("copilot")],
            project_root=tmp_path,
            apm_package=SimpleNamespace(package_path=tmp_path),
            scope=None,
            deployment_evidence=receipted_evidence(tmp_path),
        )
        LockfileBuilder(ctx)._attach_deployed_files(new)

        dep = new.get_dependency(key)
        assert ghost not in dep.deployed_files
        assert ghost not in dep.deployed_file_hashes
        assert active_file in dep.deployed_files


def _dropped_target_block(tmp_path):
    """A prior deploy of three skill files where the current run only claims
    two, so the third (``alpha_only``) is a dropped, provably-APM-owned file
    still present on disk. Returns the reconcile kwargs, the dropped path, and
    the prior hashes so both install- and lock-mode paths can be exercised."""
    shared = ".agents/skills/shared/SKILL.md"
    beta_only = ".agents/skills/beta-only/SKILL.md"
    alpha_only = ".agents/skills/alpha-only/SKILL.md"
    for path, content in ((shared, "shared"), (beta_only, "beta"), (alpha_only, "alpha")):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    prior_hashes = {p: compute_file_hash(tmp_path / p) for p in (shared, beta_only, alpha_only)}
    records = {}
    for path, owner in ((shared, "beta"), (beta_only, "beta"), (alpha_only, "alpha")):
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target="agents",
            value=path,
            runtime=None,
            scope="project",
        )
        records[locator.key] = DeploymentRecord(
            locator=locator,
            owners=(owner,),
            active_owner=owner,
            content_hash=prior_hashes[path],
        )
    kwargs = dict(
        project_root=tmp_path,
        dep_key="owner/pkg",
        current_files=[shared, beta_only],
        current_hashes={shared: "sha256:shared-current", beta_only: "sha256:beta-current"},
        prior_files=[shared, beta_only, alpha_only],
        prior_hashes=prior_hashes,
        active_targets=[_known("cursor")],
        declared_targets=[_known("cursor")],
        prior_ledger=DeploymentLedger(records=records),
        generic_governed_values=frozenset({alpha_only}),
    )
    return kwargs, alpha_only, prior_hashes


class TestLockModeDefersDiskDeletion:
    """Issue #2296: ``apm lock`` (``lockfile_only``) must reconcile lockfile
    rows WITHOUT unlinking deployed files -- the physical prune is deferred to
    the next ``apm install``. ``apply_disk_deletion`` is the load-bearing
    guard: install passes ``True`` (prune), lock passes ``False`` (defer)."""

    def test_lock_mode_preserves_dropped_file_on_disk(self, tmp_path):
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        kwargs, alpha_only, prior_hashes = _dropped_target_block(tmp_path)
        files, hashes = reconcile_deployed_block(
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
            apply_disk_deletion=False,
            **kwargs,
        )

        # Lock mode never unlinks: the dropped file survives on disk...
        assert (tmp_path / alpha_only).exists()
        # ...and its row/hash are retained so `apm install` still has the drop
        # signal it needs to prune later.
        assert alpha_only in files
        assert hashes[alpha_only] == prior_hashes[alpha_only]

    def test_install_mode_still_prunes_dropped_file(self, tmp_path):
        # Mutation-break: flipping the guard back on (install default) deletes
        # the very same dropped file, proving apply_disk_deletion is what keeps
        # lock mode non-destructive.
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        kwargs, alpha_only, _ = _dropped_target_block(tmp_path)
        files, _hashes = reconcile_deployed_block(
            diagnostics=DiagnosticCollector(),
            evidence=receipted_evidence(tmp_path),
            **kwargs,  # apply_disk_deletion defaults to True
        )

        assert not (tmp_path / alpha_only).exists()
        assert alpha_only not in files

    def test_lock_mode_preserves_user_edited_dropped_file(self, tmp_path):
        """User-edited bytes are trivially safe in lock mode -- nothing is
        unlinked, so the provenance gate is never even consulted."""
        from apm_cli.install.manifest_reconcile import reconcile_deployed_block
        from apm_cli.utils.diagnostics import DiagnosticCollector

        kwargs, alpha_only, _ = _dropped_target_block(tmp_path)
        evidence = receipted_evidence(tmp_path)
        (tmp_path / alpha_only).write_text("user edit", encoding="utf-8")
        files, _hashes = reconcile_deployed_block(
            diagnostics=DiagnosticCollector(),
            evidence=evidence,
            apply_disk_deletion=False,
            **kwargs,
        )

        assert (tmp_path / alpha_only).read_text(encoding="utf-8") == "user edit"
        assert alpha_only in files

    def test_attach_deployed_files_defers_deletion_in_lock_mode(self, tmp_path):
        """End-to-end wiring: ``LockfileBuilder._attach_deployed_files`` honours
        ``ctx.lockfile_only`` and leaves the dropped file untouched on disk."""
        (tmp_path / "apm.yml").write_text("targets:\n  - claude\n", encoding="utf-8")
        key = "owner/pkg"
        active_file = ".claude/skills/demo/SKILL.md"
        dropped_file = ".github/agents/demo.md"
        for path, content in ((active_file, "active"), (dropped_file, "dropped")):
            disk = tmp_path / path
            disk.parent.mkdir(parents=True, exist_ok=True)
            disk.write_text(content, encoding="utf-8")
        prior = LockFile()
        prior.add_dependency(
            LockedDependency(
                repo_url=key,
                deployed_files=[active_file, dropped_file],
                deployed_file_hashes={
                    active_file: compute_file_hash(tmp_path / active_file),
                    dropped_file: compute_file_hash(tmp_path / dropped_file),
                },
            )
        )
        new = LockFile()
        new.add_dependency(LockedDependency(repo_url=key))
        ctx = SimpleNamespace(
            frozen=False,
            package_deployed_files={key: [active_file]},
            existing_lockfile=prior,
            targets=[_known("claude")],
            project_root=tmp_path,
            apm_package=SimpleNamespace(package_path=tmp_path),
            scope=None,
            lockfile_only=True,
            deployment_evidence=receipted_evidence(tmp_path),
        )

        LockfileBuilder(ctx)._attach_deployed_files(new)

        # The copilot/.github file was dropped from the declared target set but
        # `apm lock` must leave it on disk and keep its row.
        assert (tmp_path / dropped_file).exists()
        assert dropped_file in new.get_dependency(key).deployed_files


def test_a_retired_native_root_is_named_after_a_harness_the_lock_declared() -> None:
    """#4744: a project plugin loads in claude and copilot; with only copilot recorded in
    manifest_targets, its retired root is attributed to copilot so #4517 precedence keeps it."""
    from apm_cli.install.target_governance import retired_native_plugins
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.native_plugins.record import NativePluginRecord
    from apm_cli.native_plugins.scopes import PROJECT_MARKETPLACE_PATH

    lock = LockFile()
    lock.manifest_targets = ["copilot"]
    dep = LockedDependency(repo_url="acme/plugin", package_type="marketplace_plugin")
    dep.native_plugin = NativePluginRecord(
        "plugin", "sha256:" + "0" * 64, "apm", PROJECT_MARKETPLACE_PATH
    )
    lock.add_dependency(dep)
    codex = KNOWN_TARGETS["codex"]

    retired = retired_native_plugins(lock, (), [codex])

    assert retired == {dep.get_unique_key(): (dep.native_plugin.root, "copilot")}


@pytest.mark.parametrize(
    ("manifest_targets", "native_declared", "expected"),
    [
        # apm lock after the narrowing refreshed manifest_targets; a --target run declared claude.
        (["copilot"], ["claude", "copilot"], {".claude/settings.json": "claude"}),
        (["claude", "copilot"], ["claude", "copilot"], {".claude/settings.json": "claude"}),
        # native_declared is advisory: a name that is no native harness is ignored.
        (["copilot"], ["copilot", "cursor"], {}),
    ],
)
def test_a_retired_native_declaration_ignores_manifest_history(
    tmp_path, manifest_targets, native_declared, expected
) -> None:
    """#4874: the settings file of a retired harness that held APM's true is a dropped
    path whatever manifest_targets records, so --frozen refuses before any write."""
    from apm_cli.install.manifest_reconcile import dropped_target_files
    from apm_cli.native_plugins.record import NativePluginRecord
    from apm_cli.native_plugins.scopes import PROJECT_MARKETPLACE_PATH

    (tmp_path / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [copilot]\n")
    lock = LockFile()
    lock.manifest_targets = manifest_targets
    dep = LockedDependency(repo_url="acme/plugin", package_type="marketplace_plugin")
    dep.native_plugin = NativePluginRecord(
        "plugin", "sha256:" + "0" * 64, "apm", PROJECT_MARKETPLACE_PATH
    )
    dep.native_declared = native_declared
    lock.add_dependency(dep)

    assert dropped_target_files(tmp_path, lock) == expected
