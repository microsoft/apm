"""Tighten-only unmanaged_files.exclude (#7084): a child never widens a parent's check.

Each layer of a policy chain is also evaluated under its own effective rule; a
file's verdict is the most severe action among the layers that surface it
(OpenAPM 0.1.108, req-pl-015 (c)). A single-layer policy is unchanged.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.command_logger import InstallLogger
from apm_cli.policy.attribution import (
    floors_to_cache,
    unmanaged_to_cache,
    with_cached_floors,
    with_cached_unmanaged,
)
from apm_cli.policy.inheritance import (
    merge_policies,
    resolve_policy_chain,
)
from apm_cli.policy.install_preflight import emit_check_violations
from apm_cli.policy.models import CheckResult, CIAuditResult
from apm_cli.policy.policy_checks import _check_unmanaged_files
from apm_cli.policy.schema import ApmPolicy, UnmanagedFilesPolicy

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-policy-violation-subjects")]


def _layer(action=None, directories=None, exclude=None) -> ApmPolicy:
    return ApmPolicy(
        unmanaged_files=UnmanagedFilesPolicy(
            action=action, directories=directories, exclude=exclude
        )
    )


def _world(tmp_path: Path, *files: str) -> Path:
    for rel in files:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
    return tmp_path


def _flagged(result) -> list[str]:
    return [line for line in result.details if "/" in line and "unmanaged" not in line[:3]]


@pytest.mark.parametrize("compose", ["discovered-chain", "explicit-source"])
def test_a_child_exclude_never_suppresses_the_parents_deny(tmp_path: Path, compose: str) -> None:
    root = _world(tmp_path, ".cursor/rules/x.mdc")
    parent = _layer("deny", (".cursor",))
    child = _layer(exclude=(".cursor/rules/x.mdc",))
    # An explicit --policy source is a layer extending the discovered policy.
    merged = (
        resolve_policy_chain([parent, child])
        if compose == "discovered-chain"
        else merge_policies(parent, child)
    )

    result = _check_unmanaged_files(root, None, merged.unmanaged_files)

    assert result.passed is False, result
    assert any(".cursor/rules/x.mdc" in line for line in result.details), result.details


@pytest.mark.parametrize("child_exclude", [("docs/**",), None])
def test_a_parent_exclusion_is_still_honoured(tmp_path: Path, child_exclude) -> None:
    root = _world(tmp_path, "docs/a.md")
    merged = resolve_policy_chain(
        [_layer("deny", ("docs",), ("docs/**",)), _layer(exclude=child_exclude)]
    )

    result = _check_unmanaged_files(root, None, merged.unmanaged_files)

    assert result.passed is True, result
    assert not any("docs/a.md" in line for line in result.details), result.details


def test_an_escalating_child_exclusion_leaves_the_parents_warning(tmp_path: Path) -> None:
    root = _world(tmp_path, "secrets/key.txt")
    merged = resolve_policy_chain(
        [_layer("warn", ("secrets",)), _layer("deny", exclude=("secrets/**",))]
    )

    result = _check_unmanaged_files(root, None, merged.unmanaged_files)

    assert result.passed is True, result
    assert "(warn)" in result.message, result.message
    assert any("secrets/key.txt" in line for line in result.details), result.details
    assert [hit.entry for hit in result.rule_hits] == ["warn"], result.rule_hits


def test_a_middle_layer_still_fires_past_a_repository_exclusion(tmp_path: Path) -> None:
    root = _world(tmp_path, "docs/a.md", "secrets/key.txt")
    enterprise = _layer("warn", ("docs",))
    org = _layer("deny", ("secrets",))
    repo = _layer(exclude=("docs/**", "secrets/**"))

    result = _check_unmanaged_files(
        root, None, resolve_policy_chain([enterprise, org, repo]).unmanaged_files
    )

    assert result.passed is False, result
    joined = "\n".join(result.details)
    assert "docs/a.md" in joined and "secrets/key.txt" in joined, joined
    # The middle layer's effective rule (deny over docs and secrets) surfaces both.
    assert [hit.entry for hit in result.rule_hits] == ["deny", "deny"], result.rule_hits


@pytest.mark.parametrize("child_exclude", [None, ()])
def test_a_child_without_exclusions_changes_nothing(tmp_path: Path, child_exclude) -> None:
    root = _world(tmp_path, "docs/a.md", "docs/skip.md")
    parent = _layer("deny", ("docs",), ("docs/skip.md",))
    merged = resolve_policy_chain([parent, _layer(exclude=child_exclude)])

    chained = _check_unmanaged_files(root, None, merged.unmanaged_files)
    alone = _check_unmanaged_files(root, None, parent.unmanaged_files)

    assert (chained.passed, chained.message, chained.details, chained.notes) == (
        alone.passed,
        alone.message,
        alone.details,
        alone.notes,
    )


def test_a_cached_merged_policy_keeps_its_floor(tmp_path: Path) -> None:
    root = _world(tmp_path, ".cursor/rules/x.mdc")
    merged = resolve_policy_chain([_layer("deny", (".cursor",)), _layer(exclude=(".cursor/**",))])
    # The cache YAML spells out only the merged rule; the sidecar carries the floor.
    reread = with_cached_floors(
        _layer("deny", (".cursor",), (".cursor/**",)), floors_to_cache(merged)
    )

    result = _check_unmanaged_files(root, None, reread.unmanaged_files)

    assert result.passed is False, result


@pytest.mark.parametrize(
    ("ent", "org", "author"),
    [("warn", "deny", "file:/p/org.yml"), ("deny", "warn", "file:/p/ent.yml")],
    ids=["org-escalates", "enterprise-deny-holds"],
)
def test_a_floor_refusal_names_the_layer_that_set_its_deny_even_from_cache(
    tmp_path: Path, ent: str, org: str, author: str
) -> None:
    # #7091: the repo layer only narrows directories; the deny comes from a parent floor.
    root = _world(tmp_path, ".cursor/rules/x.mdc")
    layers = [_layer(ent), _layer(org), _layer(directories=("docs",))]
    sources = ["file:/p/ent.yml", "file:/p/org.yml", "file:/p/repo.yml"]
    merged = resolve_policy_chain(layers, sources)
    reread = with_cached_floors(_layer("deny", ("docs",)), floors_to_cache(merged))

    for rule in (merged.unmanaged_files, reread.unmanaged_files):
        result = _check_unmanaged_files(root, None, rule)

        assert result.passed is False, result
        assert result.rule_source == author, result


def test_an_unattributed_floor_names_no_policy(tmp_path: Path) -> None:
    # #7091: a cache entry written before floors kept their source reads as None,
    # and the refusal names no policy rather than a guessed one.
    root = _world(tmp_path, ".cursor/rules/x.mdc")
    old_sidecar = [{"action": "deny", "directories": [], "exclude": None}]
    reread = with_cached_floors(_layer("deny", ("docs",)), old_sidecar)

    result = _check_unmanaged_files(root, None, reread.unmanaged_files)

    assert result.passed is False, result
    assert result.rule_source is None, result
    # No guessed policy for an unknown origin; a pure directories narrowing gets the
    # track-only line (#7100).
    assert result.details[-1] == "Next: run 'apm install <ref>' to track a flagged file."
    assert "(file:" not in result.details[-1], result.details


def test_an_unattributed_floor_a_child_excludes_keeps_a_generic_remedy(tmp_path: Path) -> None:
    # #7091: the floor's origin is unknown (old sidecar) and the child excludes the file
    # it flags, so the remedy names the parent's exclude without guessing its file.
    root = _world(tmp_path, ".cursor/rules/x.mdc")
    old_sidecar = [{"action": "deny", "directories": [], "exclude": None}]
    reread = with_cached_floors(_layer("deny", exclude=(".cursor/**",)), old_sidecar)

    result = _check_unmanaged_files(root, None, reread.unmanaged_files)

    assert result.passed is False, result
    assert result.rule_source is None, result
    assert result.details[-1] == (
        "Next: run 'apm install <ref>' to track a flagged file, or add a glob to "
        "unmanaged_files.exclude of the parent policy that checks it to suppress it; "
        "a child policy's exclude only narrows its own check."
    ), result.details


@pytest.mark.parametrize("cached", [False, True], ids=["fresh", "cached-org-chain"])
def test_a_cached_parent_chain_is_never_credited_to_the_wrong_policy(
    tmp_path: Path, cached: bool
) -> None:
    # #7202 review: enterprise denies docs; org adds secrets with warn (enterprise's deny
    # wins); repo excludes secrets/**. The secrets finding's deny is enterprise's. A
    # cached org chain keeps the origin of its own merged rule (#7210), so it names
    # enterprise as a fresh chain does, never org.
    root = _world(tmp_path, "secrets/key.txt")
    ent = _layer("deny", ("docs",))
    org = _layer("warn", ("secrets",))
    repo = _layer(exclude=("secrets/**",))
    if cached:
        org_chain = resolve_policy_chain([ent, org], ["file:/p/ent.yml", "file:/p/org.yml"])
        rule = org_chain.unmanaged_files
        reread = with_cached_unmanaged(
            _layer(rule.action, rule.directories, rule.exclude), unmanaged_to_cache(org_chain)
        )
        layers, sources = [reread, repo], ["file:/p/org.yml", "file:/p/repo.yml"]
    else:
        layers = [ent, org, repo]
        sources = ["file:/p/ent.yml", "file:/p/org.yml", "file:/p/repo.yml"]

    result = _check_unmanaged_files(
        root, None, resolve_policy_chain(layers, sources).unmanaged_files
    )

    assert result.passed is False, result
    assert any("secrets/key.txt" in line for line in result.details), result.details
    assert result.rule_source == "file:/p/ent.yml", result
    assert "(file:/p/ent.yml)" in result.details[-1], result.details
    assert "org.yml" not in result.details[-1], result.details


def test_a_cached_chain_keeps_its_policy_contract(tmp_path: Path) -> None:
    # #7210 review: restoring the cached rule's origin keeps the $schema / schema_required
    # contract the parser recorded on the cached policy, as a chain with no floors did.
    from apm_cli.policy.parser import load_policy, policy_schema_pin, policy_schema_required
    from tests.unit.policy.test_policy_schema_pin import KNOWN

    cached, _warnings = load_policy(
        f"$schema: '{KNOWN}'\nschema_required: true\nname: org\n"
        "unmanaged_files:\n  action: deny\n  directories: [docs]\n"
    )
    reread = with_cached_unmanaged(cached, {"unmanaged_origin": "file:/p/org.yml"})

    assert reread.unmanaged_files.origin == "file:/p/org.yml"
    assert policy_schema_pin(reread) == KNOWN
    assert policy_schema_required(reread) is True


def test_a_cached_chain_with_no_floor_keeps_the_policy_it_names(tmp_path: Path) -> None:
    # #7210 review: org denies docs; middle extends it with no unmanaged block; a child
    # excludes docs/**. A cached middle chain restored with org's origin and no floor
    # must not be re-tagged with middle's own source when composed under the child.
    root = _world(tmp_path, "docs/x.md")
    org, middle = _layer("deny", ("docs",)), _layer()
    chain = resolve_policy_chain([org, middle], ["file:/p/org.yml", "file:/p/middle.yml"])
    rule = chain.unmanaged_files
    reread = with_cached_unmanaged(
        _layer(rule.action, rule.directories, rule.exclude),
        {"unmanaged_origin": rule.origin},
    )
    child = _layer(exclude=("docs/**",))

    composed = resolve_policy_chain([reread, child], ["file:/p/middle.yml", "file:/p/child.yml"])
    result = _check_unmanaged_files(root, None, composed.unmanaged_files)

    assert rule.origin == "file:/p/org.yml", rule.origin
    assert result.passed is False, result
    assert result.rule_source == "file:/p/org.yml", result
    assert "middle.yml" not in result.details[-1], result.details


def test_a_resolved_child_chain_keeps_its_floor_over_a_ruleless_base(tmp_path: Path) -> None:
    # T1: an explicit (or admin) source is itself a resolved chain; composing it over
    # a discovered policy with no unmanaged rule must keep the chain's floor.
    root = _world(tmp_path, "secrets/key.txt")
    explicit = resolve_policy_chain([_layer("deny", ("secrets",)), _layer(exclude=("secrets/**",))])

    composed = merge_policies(ApmPolicy(), explicit)
    result = _check_unmanaged_files(root, None, composed.unmanaged_files)

    assert result.passed is False, result
    assert any("secrets/key.txt" in line for line in result.details), result.details


def test_a_planned_write_a_child_excludes_is_still_refused(tmp_path: Path) -> None:
    # T2: an install-projected config write the parent governs is judged by the parent
    # floor even though the child excludes the (still absent) path.
    root = _world(tmp_path, "README.md")
    merged = resolve_policy_chain(
        [_layer("deny", (".github",)), _layer(exclude=(".github/lsp.json",))]
    )

    result = _check_unmanaged_files(
        root, None, merged.unmanaged_files, projected_writes=(".github/lsp.json",)
    )

    assert result.passed is False, result
    assert any(".github/lsp.json" in line for line in result.details), result.details
    assert any("unmanaged_files.exclude" in note for note in result.notes)


def test_a_parent_floor_keeps_its_own_refusal(tmp_path: Path) -> None:
    # T3: a parent governing every default root refuses a harness folder linked
    # outside the project; a child narrowing directories to docs cannot drop it.
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.md").write_text("x\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    (root / ".claude").symlink_to(outside, target_is_directory=True)
    merged = resolve_policy_chain([_layer("deny"), _layer(directories=("docs",))])

    result = _check_unmanaged_files(root, None, merged.unmanaged_files)

    assert result.passed is False, result
    assert "links outside the project" in result.message, result.message


def test_a_refusal_two_floors_share_keeps_the_strictest_action(tmp_path: Path) -> None:
    # Both ancestor floors (enterprise warn, org deny, default roots) refuse the same
    # escaping harness root; the repo narrows to docs. The org's deny must win.
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.md").write_text("x\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    (root / ".claude").symlink_to(outside, target_is_directory=True)
    chain = [_layer("warn"), _layer("deny"), _layer(directories=("docs",))]

    result = _check_unmanaged_files(root, None, resolve_policy_chain(chain).unmanaged_files)

    assert result.passed is False, result
    assert "links outside the project" in result.message, result.message
    assert [hit.entry for hit in result.rule_hits] == ["deny"], result.rule_hits


def test_two_floors_with_no_overlapping_finding_change_nothing(tmp_path: Path) -> None:
    # Enterprise warns over docs, org denies over secrets, the repo adds nothing: each
    # floor flags a different path and the repo's empty exclude hides neither, so the verdict, the
    # details and the per-file actions equal the merged rule alone (main's behaviour).
    from apm_cli.policy.inheritance import with_floors

    root = _world(tmp_path, "docs/a.md", "secrets/key.txt")
    merged = resolve_policy_chain(
        [_layer("warn", ("docs",)), _layer("deny", ("secrets",)), _layer(exclude=())]
    ).unmanaged_files
    assert len(merged.floors) == 2

    chained = _check_unmanaged_files(root, None, merged)
    alone = _check_unmanaged_files(root, None, with_floors(merged, ()))

    assert (chained.passed, chained.message, chained.details) == (
        alone.passed,
        alone.message,
        alone.details,
    )
    assert [h.entry for h in chained.rule_hits] == [h.entry for h in alone.rule_hits]


@pytest.mark.parametrize("matches", [False, True])
def test_floor_notes_only_explain_rules_that_hid_a_finding(tmp_path: Path, matches: bool) -> None:
    root = _world(tmp_path, ".claude/rules/x.md", ".github/instructions/y.md")
    child = _layer(
        directories=(".github",),
        exclude=(".github/**" if matches else "unrelated/**",),
    )
    policy = resolve_policy_chain([_layer("deny"), child]).unmanaged_files

    result = _check_unmanaged_files(root, None, policy)

    assert not result.passed
    assert any("unmanaged_files.directories" in note for note in result.notes)
    assert any("unmanaged_files.exclude" in note for note in result.notes) == matches


@pytest.mark.parametrize("excludes", [True, False], ids=["mixed", "directories-only"])
def test_a_child_excluded_floor_entry_keeps_the_parent_exclude_line(
    tmp_path: Path, excludes: bool
) -> None:
    # #7091 x #7100: a repo that narrows its directories AND excludes a file the parent
    # still flags keeps the line naming the parent's exclude; only a chain that merely
    # narrowed its directories gets the track-only line.
    root = _world(
        tmp_path, ".claude/rules/r.md", "docs/d.md", ".github/instructions/g.instructions.md"
    )
    child = _layer(directories=("docs", ".github"), exclude=(".github/**",) if excludes else None)
    policy = resolve_policy_chain([_layer("deny"), child], ["file:/p/org.yml", "file:/p/repo.yml"])

    result = _check_unmanaged_files(root, None, policy.unmanaged_files)

    assert result.passed is False, result
    assert any(".claude/rules/r.md" in line for line in result.details), result.details
    if excludes:
        assert any(".github/instructions/g.instructions.md" in d for d in result.details)
        assert result.details[-1] == (
            "Next: run 'apm install <ref>' to track a flagged file, or add a glob to "
            "unmanaged_files.exclude of the parent policy that checks it (file:/p/org.yml) "
            "to suppress it; a child policy's exclude only narrows its own check."
        ), result.details
    else:
        assert result.details[-1] == "Next: run 'apm install <ref>' to track a flagged file."


_MOVE = "Move or delete each listed file, or ask your policy admin to exclude it."


@pytest.mark.parametrize("world", ["single-layer", "parent-exclude", "track-only"])
def test_the_refusal_line_joins_the_next_action_with_one_period(tmp_path: Path, world: str) -> None:
    # The install refusal appends the field fix to the details, whose next-action line
    # already ends in a period (#7091, #7100): one period between them, never "..".
    # The audit JSON and SARIF carry the details, not the joined line.
    root = _world(tmp_path, ".cursor/rules/x.mdc")
    chain = {
        "single-layer": [_layer("deny")],
        "parent-exclude": [_layer("deny"), _layer(exclude=(".cursor/**",))],
        "track-only": [_layer("deny"), _layer(directories=("docs",))],
    }[world]
    sources = ["file:/p/org.yml", "file:/p/repo.yml"][: len(chain)]
    policy = resolve_policy_chain(chain, sources)

    result = _check_unmanaged_files(root, None, policy.unmanaged_files)

    (subject,) = result.violation_subjects()
    assert subject.reason.endswith(f"{result.details[-1]} {_MOVE}"), subject.reason
    assert ".." not in subject.reason, subject.reason
    report = CIAuditResult(checks=[result])
    for rendered in (str(report.to_json()), str(report.to_sarif())):
        assert _MOVE not in rendered, rendered
        assert ".." not in rendered, rendered


@pytest.mark.parametrize("ending", ["is it?", "stop!", "a file (b)", "ends here."])
def test_the_printed_refusal_keeps_exactly_one_separator(capsys, ending: str) -> None:
    # After an end mark (". ", "? ", "! ") only a space; after ")" or a word, ". ".
    check = CheckResult(name="unmanaged-files", passed=False, message="m", details=[ending])

    emit_check_violations(InstallLogger(verbose=False), check, severity="block", source=None)

    sep = " " if ending[-1] in ".?!" else ". "
    assert f"-- m: {ending}{sep}{_MOVE}" in capsys.readouterr().err
