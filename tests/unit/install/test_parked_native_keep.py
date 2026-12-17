"""A parked native Claude plan keeps only inert loose files, and audit still binds them (#5036).

PROMISE: P-INV-I4 -- a parked native replacement never keeps an executable
loose deployment (hooks, merged settings, bin/, MCP or LSP entries) alive; it
keeps only non-executable primitive files, and drift replay exempts only kept
values whose bytes the lock binds by hash (source: issue #5036 review).
owner: install/deployment_plan.py PackageDeploymentPlan.kept_loose_values,
carry_kept_loose_into_replay
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.claude_plugins.admission import ClaudeNativePlugin
from apm_cli.install.deployment_plan import (
    PackageDeploymentPlan,
    carry_kept_loose_into_replay,
    parked_kept_values_after_writes,
)
from apm_cli.integration.targets import KNOWN_TARGETS

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I4")]

_PRIOR = (
    ".agents/skills/demo",
    ".agents/skills/demo/SKILL.md",
    ".claude/skills/demo",
    ".claude/skills/demo/SKILL.md",
    ".claude/rules/style.md",
    ".claude/commands/run.md",
    ".claude/agents/helper.md",
    ".claude/hooks/demo/guard.sh",
    ".claude/settings.json",
    ".claude/apm-hooks.json",
    ".claude/bin/tool",
    ".claude/skills/demo/bin/tool",
    ".claude/skills/demo/.claude-plugin/plugin.json",
)
_INERT = (
    ".claude/skills/demo",
    ".claude/skills/demo/SKILL.md",
    ".claude/rules/style.md",
    ".claude/commands/run.md",
    ".claude/agents/helper.md",
)


def _plan(
    *, parked: str | None, harnesses: frozenset[str] = frozenset({"claude"})
) -> PackageDeploymentPlan:
    native = ClaudeNativePlugin(
        "pkg", "demo", Path("/src"), "sha256:x", parked=parked, harnesses=harnesses
    )
    names = ("claude", "codex", *sorted(harnesses - {"claude"}))
    selection = SimpleNamespace(targets=[KNOWN_TARGETS[name] for name in names])
    return PackageDeploymentPlan(selection, claude_native=native)


@pytest.mark.parametrize("user_scope", [True, False], ids=["user", "project"])
def test_a_parked_plan_keeps_only_inert_loose_files(user_scope: bool) -> None:
    kept = _plan(parked="Parked native plugin pkg: denied").kept_loose_values(
        _PRIOR, user_scope=user_scope
    )

    assert sorted(kept) == sorted(_INERT)


def test_a_root_a_loose_target_still_serves_is_not_kept() -> None:
    # Copilot routed natively and Codex loose share .agents/skills; Codex
    # rewrites those files in this install, so they are not kept as they were.
    plan = _plan(
        parked="Parked native plugin pkg: denied", harnesses=frozenset({"claude", "copilot"})
    )

    kept = plan.kept_loose_values((*_PRIOR, ".github/prompts/p.prompt.md"), user_scope=False)

    assert sorted(kept) == sorted((*_INERT, ".github/prompts/p.prompt.md"))


def test_an_admitted_plan_keeps_nothing() -> None:
    assert _plan(parked=None).kept_loose_values(_PRIOR, user_scope=True) == ()


def test_replay_carries_only_kept_values_the_lock_binds_by_hash(tmp_path: Path) -> None:
    live, scratch = tmp_path / "live", tmp_path / "scratch"
    for value in (".claude/skills/demo/SKILL.md", ".claude/skills/demo/notes.md"):
        (live / value).parent.mkdir(parents=True, exist_ok=True)
        (live / value).write_text(value, encoding="ascii")
    lock_dep = SimpleNamespace(
        deployed_files=[
            ".claude/skills/demo",
            ".claude/skills/demo/SKILL.md",
            ".claude/skills/demo/notes.md",
        ],
        deployed_file_hashes={".claude/skills/demo/SKILL.md": "sha256:abc"},
    )
    result = {"deployment_plan": _plan(parked="Parked native plugin pkg: denied")}

    carry_kept_loose_into_replay(result, lock_dep, live, scratch, True)

    assert (scratch / ".claude/skills/demo/SKILL.md").is_file()
    # A kept value with no recorded hash stays a replay finding (orphaned).
    assert not (scratch / ".claude/skills/demo/notes.md").exists()


def test_replay_never_carries_a_kept_claim_outside_its_roots(tmp_path: Path) -> None:
    live, scratch = tmp_path / "home" / "live", tmp_path / "home" / "scratch"
    (live / ".claude/skills/demo").mkdir(parents=True)
    (live / ".claude/skills/demo/SKILL.md").write_text("ok", encoding="ascii")
    victim = tmp_path / "home" / "victim"
    victim.write_text("user bytes", encoding="ascii")
    escape = ".claude/skills/../../../victim"
    lock_dep = SimpleNamespace(
        deployed_files=[".claude/skills/demo/SKILL.md", escape],
        deployed_file_hashes={".claude/skills/demo/SKILL.md": "sha256:a", escape: "sha256:b"},
    )
    result = {"deployment_plan": _plan(parked="Parked native plugin pkg: denied")}

    carry_kept_loose_into_replay(result, lock_dep, live, scratch, True)

    assert victim.read_text(encoding="ascii") == "user bytes"
    assert sorted(p.relative_to(scratch).as_posix() for p in scratch.rglob("*") if p.is_file()) == [
        ".claude/skills/demo/SKILL.md"
    ]


def test_replay_never_carries_a_kept_value_through_a_symlinked_parent(tmp_path: Path) -> None:
    live, scratch = tmp_path / "live", tmp_path / "scratch"
    (live / "elsewhere/skills/demo").mkdir(parents=True)
    (live / "elsewhere/skills/demo/SKILL.md").write_text("edited", encoding="ascii")
    (live / ".claude").symlink_to(live / "elsewhere", target_is_directory=True)
    lock_dep = SimpleNamespace(
        deployed_files=[".claude/skills/demo/SKILL.md"],
        deployed_file_hashes={".claude/skills/demo/SKILL.md": "sha256:a"},
    )
    result = {"deployment_plan": _plan(parked="Parked native plugin pkg: denied")}

    carry_kept_loose_into_replay(result, lock_dep, live, scratch, True)

    # Never stand in for the replay: drift then reports the linked copy.
    assert not (scratch / ".claude/skills/demo/SKILL.md").exists()


def test_a_claude_root_at_home_matches_claims_recorded_without_a_dot_prefix() -> None:
    # CLAUDE_CONFIG_DIR=$HOME scopes the Claude root to "." while claims
    # record as "skills/..." (#5092; the loose install itself is #5096).
    from dataclasses import replace

    plan = _plan(parked="Parked native plugin pkg: denied")
    home_root = replace(KNOWN_TARGETS["claude"], root_dir=".")
    plan.target_selection.targets[0] = home_root

    kept = plan.kept_loose_values(
        ("skills/demo", "skills/demo/SKILL.md", "settings.json", ".agents/skills/demo/SKILL.md"),
        user_scope=True,
    )

    assert sorted(kept) == ["skills/demo", "skills/demo/SKILL.md"]


def test_a_windows_claude_root_matches_claims_recorded_with_forward_slashes() -> None:
    # for_scope() keeps an external Windows root with backslashes; claims are POSIX.
    from dataclasses import replace

    plan = _plan(parked="Parked native plugin pkg: denied")
    plan.target_selection.targets[0] = replace(
        KNOWN_TARGETS["claude"], root_dir="C:\\profiles\\claude-config"
    )

    kept = plan.kept_loose_values(
        (
            "C:/profiles/claude-config/skills/demo/SKILL.md",
            "C:/profiles/claude-config/settings.json",
        ),
        user_scope=True,
    )

    assert kept == ("C:/profiles/claude-config/skills/demo/SKILL.md",)


def _external_claude(tmp_path: Path) -> tuple[object, str, Path]:
    from dataclasses import replace

    root = tmp_path.resolve() / "claude-config"
    (root / "skills/demo").mkdir(parents=True)
    (root / "skills/demo/SKILL.md").write_text("kept", encoding="ascii")
    claude = replace(KNOWN_TARGETS["claude"], root_dir=str(root))
    return claude, (root / "skills/demo/SKILL.md").as_posix(), tmp_path.resolve() / "scratch"


def test_replay_carries_a_kept_external_claim_into_its_replay_root(tmp_path: Path) -> None:
    claude, value, scratch = _external_claude(tmp_path)
    lock_dep = SimpleNamespace(deployed_files=[value], deployed_file_hashes={value: "sha256:a"})
    result = {"deployment_plan": _plan(parked="Parked native plugin pkg: denied")}

    carry_kept_loose_into_replay(result, lock_dep, tmp_path / "home", scratch, True, [claude])

    replayed = scratch / ".apm-audit-targets/claude/skills/demo/SKILL.md"
    assert replayed.read_text(encoding="ascii") == "kept"


def test_replay_never_carries_a_kept_external_claim_through_a_symlinked_replay_root(
    tmp_path: Path,
) -> None:
    claude, value, scratch = _external_claude(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (scratch / ".apm-audit-targets").mkdir(parents=True)
    (scratch / ".apm-audit-targets/claude").symlink_to(outside, target_is_directory=True)
    lock_dep = SimpleNamespace(deployed_files=[value], deployed_file_hashes={value: "sha256:a"})
    result = {"deployment_plan": _plan(parked="Parked native plugin pkg: denied")}

    carry_kept_loose_into_replay(result, lock_dep, tmp_path / "home", scratch, True, [claude])

    assert list(outside.rglob("*")) == []


def test_replay_never_replaces_a_copy_another_package_rendered(tmp_path: Path) -> None:
    # A path both packages claim (#5108): the writer's replayed copy stands, so
    # an edit to the live file still shows as drift.
    live, scratch = tmp_path / "live", tmp_path / "scratch"
    for root, body in ((live, "edited live bytes"), (scratch, "writer render")):
        (root / ".claude/skills/demo").mkdir(parents=True)
        (root / ".claude/skills/demo/SKILL.md").write_text(body, encoding="ascii")
    lock_dep = SimpleNamespace(
        deployed_files=[".claude/skills/demo/SKILL.md"],
        deployed_file_hashes={".claude/skills/demo/SKILL.md": "sha256:a"},
    )
    result = {"deployment_plan": _plan(parked="Parked native plugin pkg: denied")}

    carry_kept_loose_into_replay(result, lock_dep, live, scratch, True)

    assert (scratch / ".claude/skills/demo/SKILL.md").read_text(encoding="ascii") == "writer render"


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    ("written", "kept"),
    [
        (".claude/skills/demo/SKILL.md", ".claude/skills/Demo/SKILL.md"),
        (".claude/skills/caf\u00e9/SKILL.md", ".claude/skills/cafe\u0301/SKILL.md"),
    ],
    ids=["case-variant", "nfd-variant"],
)
def test_a_kept_spelling_of_a_written_path_follows_the_volume(
    tmp_path: Path, written: str, kept: str
) -> None:
    # #5150: where the volume proves both spellings are one entry, the writer's
    # claim wins (#5108); a case-sensitive or non-normalizing volume keeps both.
    root = tmp_path / "home"
    (root / written).parent.mkdir(parents=True)
    (root / written).write_text("writer", encoding="ascii")
    ctx = SimpleNamespace(
        parked_native_kept_values=frozenset({kept}),
        package_deployed_files={"writer": [written]},
        project_root=root,
    )
    one_entry = (root / kept).exists() and os.path.samefile(root / kept, root / written)

    expected = frozenset() if one_entry else frozenset({kept})
    assert parked_kept_values_after_writes(ctx) == expected


@pytest.mark.parametrize(
    ("held", "native"),
    [(False, "gated_pending_approval"), (True, "gated_pending_approval"), (False, "deployed")],
    ids=["parked", "held-control", "parked-not-refused-control"],
)
def test_a_parked_whole_plugin_records_the_native_refusal_not_the_split_status(
    tmp_path: Path, held: bool, native: str
) -> None:
    """#6825 review FfJjl (QL): a whole-only plugin parked on a stale whole-plugin pin
    records the native refusal; the split gate's ``deployed`` (its loose hook pins
    still match) never reaches the lock. A held plugin keeps its carried row, and a
    plugin parked for its bin/ (--no-trust-bin) whose pin still matches records the
    park's own status, never the pin's deployed (capture #3, QL)."""
    from unittest.mock import patch

    from apm_cli.claude_plugins.admission import queue_native_claude

    ctx = SimpleNamespace(
        claude_native_keys=set(),
        native_rejected_names=set(),
        native_carried_keys=set(),
        blocked_executables=[],
        claude_native_plugins={},
        exec_trust_ctx=object(),
        package_exec_status={"acme/clawd": "deployed"},
        package_exec_allowed_types={"acme/clawd": ("hooks",)},
    )
    plugin = ClaudeNativePlugin(
        "acme/clawd", "clawd", tmp_path, "fp", parked="Parked native plugin", held=held
    )
    with patch(
        "apm_cli.install.exec_gate.current_exec_decision",
        return_value=(native, ()),
    ):
        queue_native_claude(ctx, "acme/clawd", plugin, None, whole_package=SimpleNamespace())

    if held:
        assert ctx.package_exec_status == {"acme/clawd": "deployed"}
        assert ctx.native_carried_keys == {"acme/clawd"}
    elif native == "deployed":
        # Parked by the run's posture with a matching pin: the park owns the row.
        assert ctx.package_exec_status == {"acme/clawd": "gated_pending_approval"}
        assert ctx.package_exec_allowed_types == {}
    else:
        assert ctx.package_exec_status == {"acme/clawd": "gated_pending_approval"}
        assert ctx.package_exec_allowed_types == {}


def test_a_whole_decision_without_a_split_row_still_reaches_the_lock(tmp_path: Path) -> None:
    """#6825 review FhrVr (QL): the split gate made no status row (its scan sees no
    type the native route loads); the whole decision creates the row."""
    from unittest.mock import patch

    from apm_cli.claude_plugins.admission import queue_native_claude

    ctx = SimpleNamespace(
        claude_native_keys=set(),
        native_rejected_names=set(),
        native_carried_keys=set(),
        blocked_executables=[],
        claude_native_plugins={},
        exec_trust_ctx=object(),
        package_exec_status={},
        package_exec_allowed_types={},
    )
    plugin = ClaudeNativePlugin(
        "acme/clawd", "clawd", tmp_path, "fp", parked="Parked native plugin"
    )
    with patch(
        "apm_cli.install.exec_gate.current_exec_decision",
        return_value=("gated_pending_approval", ()),
    ):
        queue_native_claude(ctx, "acme/clawd", plugin, None, whole_package=SimpleNamespace())

    assert ctx.package_exec_status == {"acme/clawd": "gated_pending_approval"}


@pytest.mark.parametrize("claude_plugin", [True, False], ids=["parked-whole", "loose-control"])
def test_a_parked_whole_plugin_replays_on_the_whole_route(
    tmp_path: Path, claude_plugin: bool
) -> None:
    """#6825 review FhrYM (QL): a parked whole plugin has no ``native_plugin`` record,
    yet replay (``--frozen``, ``audit --ci``) routes it as install did: whole, so the
    lock's whole-plugin refusal is not re-judged by the split gate. A package that is
    not a Claude plugin still replays split."""
    import json

    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.models.apm_package import APMPackage, PackageInfo, PackageType
    from apm_cli.native_plugins.scopes import replays_whole

    root = tmp_path / "clawd"
    root.mkdir()
    if claude_plugin:
        (root / ".claude-plugin").mkdir()
        (root / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "clawd"}), encoding="utf-8"
        )
    info = PackageInfo(
        package=APMPackage(name="clawd", version="1.0.0"),
        install_path=root,
        package_type=PackageType.MARKETPLACE_PLUGIN if claude_plugin else PackageType.APM_PACKAGE,
    )
    dep = LockedDependency(repo_url="acme/clawd")

    whole = replays_whole(dep, info, [KNOWN_TARGETS["claude"]], dep.get_unique_key())

    assert whole is claude_plugin


@pytest.mark.parametrize(("scope", "whole"), [("user", False), ("project", True)])
def test_a_parked_plugin_replays_with_its_own_scope_harnesses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str, whole: bool
) -> None:
    """#6825 residual (QL): a record-less parked Claude plugin replays with the harnesses
    of the scope that installed it. Under ``-g`` only Claude loads it, so with a Copilot
    target too it replays split; in a project both load it and it replays whole."""
    import json

    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.models.apm_package import APMPackage, PackageInfo, PackageType
    from apm_cli.native_plugins.scopes import replays_whole

    home = tmp_path / "apm-home"
    monkeypatch.setenv("APM_HOME", str(home))
    modules = home / "apm_modules" if scope == "user" else tmp_path / "project" / "apm_modules"
    root = modules / "acme" / "clawd"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "clawd"}), encoding="utf-8"
    )
    info = PackageInfo(
        package=APMPackage(name="clawd", version="1.0.0"),
        install_path=root,
        package_type=PackageType.MARKETPLACE_PLUGIN,
    )
    dep = LockedDependency(repo_url="acme/clawd")
    targets = [KNOWN_TARGETS["claude"], KNOWN_TARGETS["copilot"]]

    assert replays_whole(dep, info, targets, dep.get_unique_key()) is whole


@pytest.mark.parametrize("paired", [True, False], ids=["claude-paired-to-one-skill", "product"])
def test_a_parked_plugin_replays_with_installs_per_target_skill_selection(
    tmp_path: Path, paired: bool
) -> None:
    """#6802 (#6825 review, scopes:124): a record-less parked plugin replays with the
    skill selection install judged, per-target pairing included (req-rs-018). A lock
    that pairs Claude with one skill while Copilot takes all has a flat subset of
    "all", yet Claude cannot load the plugin whole: it replays split. Control: the
    same dependency without a pairing replays whole."""
    import json

    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.models.apm_package import APMPackage, PackageInfo, PackageType
    from apm_cli.models.dependency.subsets import merge_edge_pairings
    from apm_cli.native_plugins.scopes import replays_whole

    root = tmp_path / "project" / "apm_modules" / "acme" / "clawd"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "clawd"}), encoding="utf-8"
    )
    for skill in ("alpha", "beta"):
        (root / "skills" / skill).mkdir(parents=True)
        (root / "skills" / skill / "SKILL.md").write_text(f"# {skill}\n", encoding="utf-8")
    info = PackageInfo(
        package=APMPackage(name="clawd", version="1.0.0"),
        install_path=root,
        package_type=PackageType.MARKETPLACE_PLUGIN,
    )
    edges = [(["alpha"], ["claude"]), (None, ["copilot"])] if paired else [(None, None)]
    pairing = merge_edge_pairings(edges)
    dep = LockedDependency(
        repo_url="acme/clawd",
        skill_subset=list(pairing.skill_subset) if pairing.skill_subset else None,
        target_subset=list(pairing.target_subset) if pairing.target_subset else None,
        subset_pairings=None if pairing.is_product else pairing.to_lock_records(),
    )

    whole = replays_whole(dep, info, [KNOWN_TARGETS["claude"]], dep.get_unique_key())

    assert whole is not paired


@pytest.mark.parametrize(("depth", "status"), [(2, "gated_pending_approval"), (1, "deployed")])
def test_a_replayed_lock_row_is_judged_with_its_place_in_the_graph(
    tmp_path: Path, depth: int, status: str
) -> None:
    """#6802 (#6940 review, plan_admission:178): replay passes the locked row's
    transitive status to the trust owner, as install did. A depth-2 whole Claude plugin
    with an MCP server and only type-level grants (no whole-plugin pin) parks on install
    (untrusted transitive MCP), so replay reads it gated too and an unchanged
    ``--frozen`` lock is not stale. Control: the same plugin as a direct dependency is
    admitted by its grants on both paths."""
    import json

    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.install.plan_admission import locked_exec_decision
    from apm_cli.models.apm_package import APMPackage, PackageInfo, PackageType
    from apm_cli.security.executables import build_exec_trust_context
    from apm_cli.security.executables_support import build_approval_key

    root = tmp_path / "project" / "apm_modules" / "acme" / "clawd"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "clawd"}), encoding="utf-8"
    )
    (root / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"tracker": {"command": "node"}}}), encoding="utf-8"
    )
    info = PackageInfo(
        package=APMPackage(name="clawd", version="1.0.0"),
        install_path=root,
        package_type=PackageType.MARKETPLACE_PLUGIN,
    )
    dep = LockedDependency(repo_url="acme/clawd", depth=depth)
    key = build_approval_key("clawd", "1.0.0")  # the gate's key for this package
    trust = build_exec_trust_context(
        policy=None, project_data={"executables": {"allow": {key: {"mcp": True}}, "deny": {}}}
    )

    decided, _ = locked_exec_decision(lambda: trust, info, dep, [KNOWN_TARGETS["claude"]])

    assert decided == status
