"""Unit tests for #7596: hook-script skip flushing and personal bundle withholding."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.local_bundle_hooks import (
    BundleHookResult,
    HookRun,
    integrate_local_bundle_hooks,
)
from apm_cli.install.local_bundle_paths import (
    deployed_hook_source_paths,
    flush_bundle_skips,
    targets_needing_bundle_roots,
)
from apm_cli.install.overlay_withhold import (
    active_personal_bundle_targets,
    filter_personal_merge_hook_targets,
    personal_bundle_scope,
    personal_bundle_targets,
    shared_settings_hook_warning,
)
from apm_cli.integration.targets import KNOWN_TARGETS

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-local-bundle-hook-trust"),
]


def test_shared_settings_hook_warning_reuses_share_remedy() -> None:
    msg = shared_settings_hook_warning("codex", ".codex/hooks.json")
    assert msg == (
        "Not writing your codex hooks: .codex/hooks.json is a shared settings file "
        "APM never edits for one developer. To share codex with the team, run: "
        "apm targets add codex"
    )


def test_personal_bundle_targets_matrix(tmp_path: Path) -> None:
    # Absent apm.yml -> ()
    absent = tmp_path / "absent"
    absent.mkdir()
    assert personal_bundle_targets(absent, "codex", user_scope=False) == ()

    # Invalid apm.yml -> ()
    invalid = tmp_path / "invalid"
    invalid.mkdir()
    (invalid / "apm.yml").write_text("targets: [unclosed\n", encoding="utf-8")
    assert personal_bundle_targets(invalid, "codex", user_scope=False) == ()

    # Legacy (no targets:, no lockfile) -> ()
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    assert personal_bundle_targets(legacy, "codex", user_scope=False) == ()

    # Declared targets: [claude]
    claude_only = tmp_path / "claude_only"
    claude_only.mkdir()
    (claude_only / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ntargets:\n  - claude\n", encoding="utf-8"
    )
    assert personal_bundle_targets(claude_only, "codex", user_scope=False) == ("codex",)
    assert personal_bundle_targets(claude_only, None, user_scope=False) == ()
    assert personal_bundle_targets(claude_only, "codex", user_scope=True) == ()
    assert "codex" in personal_bundle_targets(claude_only, "all", user_scope=False)

    # Declared targets: [claude, codex]
    both = tmp_path / "both"
    both.mkdir()
    (both / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ntargets:\n  - claude\n  - codex\n",
        encoding="utf-8",
    )
    assert personal_bundle_targets(both, "codex", user_scope=False) == ()


def test_personal_bundle_scope_nests_and_resets() -> None:
    assert active_personal_bundle_targets() == ()
    with personal_bundle_scope(("codex",)):
        assert active_personal_bundle_targets() == ("codex",)
        with personal_bundle_scope(("cursor",)):
            assert active_personal_bundle_targets() == ("cursor",)
        assert active_personal_bundle_targets() == ("codex",)
    assert active_personal_bundle_targets() == ()


def test_deployed_hook_source_paths_requires_actual_target_path(tmp_path: Path) -> None:
    stage = tmp_path / "stage"
    project = tmp_path / "project"
    start = stage / "scripts" / "start.sh"
    kept = stage / "scripts" / "kept.sh"
    dropped = stage / "scripts" / "dropped.sh"
    for path in (start, kept, dropped):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n", encoding="utf-8")

    deployed = [project / ".codex" / "hooks" / "demo" / "scripts" / "start.sh"]
    found = deployed_hook_source_paths(
        frozenset({start, kept, dropped}),
        deployed,
        stage_root=stage,
        target_name="codex",
        target_root=".codex",
        slug="demo",
        project_root=project,
    )
    assert found == frozenset({"scripts/start.sh"})

    copilot_deployed = [project / ".github" / "hooks" / "scripts" / "demo" / "scripts" / "start.sh"]
    copilot_found = deployed_hook_source_paths(
        frozenset({start, kept, dropped}),
        copilot_deployed,
        stage_root=stage,
        target_name="copilot",
        target_root=".github",
        slug="demo",
        project_root=project,
    )
    assert copilot_found == frozenset({"scripts/start.sh"})


def test_flush_bundle_skips_suppresses_only_deployed_target_sources(tmp_path: Path) -> None:
    warnings: list[str] = []
    logger = SimpleNamespace(warning=warnings.append)
    s_start = tmp_path / "scripts" / "start.sh"
    s_extra = tmp_path / "extra.txt"
    pending = [
        ("codex", "scripts/start.sh", "skip codex start", s_start),
        ("cursor", "scripts/start.sh", "skip cursor start", s_start),
        ("codex", "extra.txt", "skip codex extra", s_extra),
    ]
    count = flush_bundle_skips(
        pending,
        {"codex": frozenset({"scripts/start.sh"})},
        diagnostics=None,
        logger=logger,
        package="demo",
    )
    assert count == 2
    assert warnings == ["skip cursor start", "skip codex extra"]


def test_filter_personal_merge_hook_targets_warns_sorted() -> None:
    warnings: list[str] = []
    targets = [KNOWN_TARGETS["cursor"], KNOWN_TARGETS["codex"], KNOWN_TARGETS["claude"]]
    allowed = filter_personal_merge_hook_targets(
        targets, ("cursor", "codex", "claude"), warn=warnings.append
    )
    assert [t.name for t in allowed] == ["cursor", "claude"]
    assert len(warnings) == 1
    assert warnings[0].startswith("Not writing your codex hooks: .codex/hooks.json")


def test_targets_needing_bundle_roots_omits_hooks_only_personal_target() -> None:
    codex = KNOWN_TARGETS["codex"]
    claude = KNOWN_TARGETS["claude"]
    bundle_info = SimpleNamespace(
        lockfile={"pack": {"bundle_files": {"hooks/hooks.json": "a", "scripts/start.sh": "b"}}}
    )
    kept = targets_needing_bundle_roots([codex, claude], bundle_info, ("codex", "claude"))
    assert [t.name for t in kept] == ["claude"]

    # Non-hook deployable file for codex keeps .codex/ root eligible
    bundle_with_agent = SimpleNamespace(
        lockfile={
            "pack": {
                "bundle_files": {
                    "hooks/hooks.json": "a",
                    "scripts/start.sh": "b",
                    "agents/helper.md": "c",
                }
            }
        }
    )
    kept_with_agent = targets_needing_bundle_roots([codex], bundle_with_agent, ("codex",))
    assert [t.name for t in kept_with_agent] == ["codex"]


def test_integrate_local_bundle_hooks_withholds_personal_before_approval(tmp_path: Path) -> None:
    from apm_cli.core.scope import InstallScope

    warnings: list[str] = []
    logger = SimpleNamespace(warning=warnings.append, verbose_detail=lambda _m: None)
    bundle_info = SimpleNamespace(
        source_dir=tmp_path,
        lockfile={"pack": {"bundle_files": {"hooks/hooks.json": "abc"}}},
    )
    result = integrate_local_bundle_hooks(
        bundle_info,
        {"hooks/hooks.json": "abc"},
        tmp_path,
        targets=[KNOWN_TARGETS["codex"]],
        slug="demo",
        allow_executables={},
        approval_key="demo#1.0.0@sha256:0",
        run=HookRun(personal_targets=("codex",)),
        scope=InstallScope.PROJECT,
        diagnostics=None,
        logger=logger,
    )
    assert isinstance(result, BundleHookResult)
    assert result.skipped == 0
    assert result.hook_files == 0
    assert any(
        "Not writing your codex hooks: .codex/hooks.json is a shared settings file" in w
        for w in warnings
    )


def test_integrate_local_bundle_hooks_hookless_reinstall_preserves_personal_codex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.core.scope import InstallScope

    retired_targets: list[list[str]] = []

    def fake_retire(_root, targets, _slug, **_kwargs):
        retired_targets.append([t.name for t in targets])
        return False

    monkeypatch.setattr("apm_cli.install.local_bundle_hooks._retire_bundle_hooks", fake_retire)
    warnings: list[str] = []
    logger = SimpleNamespace(warning=warnings.append, verbose_detail=lambda _m: None)
    bundle_info = SimpleNamespace(
        source_dir=tmp_path,
        lockfile={"pack": {"bundle_files": {"skills/a/SKILL.md": "abc"}}},
    )
    result = integrate_local_bundle_hooks(
        bundle_info,
        {"skills/a/SKILL.md": "abc"},
        tmp_path,
        targets=[KNOWN_TARGETS["codex"]],
        slug="demo",
        allow_executables={},
        approval_key="demo#1.0.0@sha256:0",
        run=HookRun(personal_targets=("codex",)),
        scope=InstallScope.PROJECT,
        diagnostics=None,
        logger=logger,
    )
    assert isinstance(result, BundleHookResult)
    assert retired_targets == []
    assert warnings == []
