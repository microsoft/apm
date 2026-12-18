"""Upgrade lane oracles U1 to U4 and producer resolution (#5515 O17), on fixed inputs."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from tests.lifecycle.upgrade import lane, oracles, producers

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
]

LOCK = b"lockfile_version: '4'\napm_version: 0.40.3\ndependencies:\n- repo_url: a\n  resolved_commit: c1\n"
PINS = {"0.39.4": {}, "0.40.1": {}, "0.40.3": {}, "0.41.0": {}}


def _step(
    returncode: int, output: str = "", stdout: str = "", after: dict | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        returncode=returncode, output=output, stdout=stdout, oracle_error=None, after=after or {}
    )


def _run(label: str, steps: dict[tuple[str, ...], SimpleNamespace]) -> SimpleNamespace:
    return SimpleNamespace(engine=SimpleNamespace(label=label), steps=steps)


def test_n_1_is_the_newest_pinned_release_below_the_candidate() -> None:
    assert producers.previous_release("0.40.4", PINS) == "0.40.3"
    assert producers.previous_release("0.41.0", PINS) == "0.40.3"
    assert producers.last_patch_of_previous_minor("0.41.2", PINS) == "0.40.3"
    with pytest.raises(producers.ProducerError):
        producers.previous_release("0.39.4", PINS)


def test_u1_names_a_rewritten_deployed_file_and_a_dropped_unknown_key() -> None:
    before = {"project/apm.yml": b"x-upgrade-probe: 1\n", "project/.claude/a.md": b"a"}
    after = {"project/apm.yml": b"{}\n", "project/.claude/a.md": b"b", "project/.claude/n.md": b"n"}
    assert oracles.u1_no_churn(before, after) == [
        "U1 manifest bytes changed: project/apm.yml",
        "U1 bytes changed: project/.claude/a.md",
        "U1 added: project/.claude/n.md",
        "U1 bytes changed: project/apm.yml",
    ]


def test_u1_compares_locks_modulo_allowlisted_fields_and_ignores_records() -> None:
    restamped = LOCK.replace(b"0.40.3", b"0.40.4")
    receipts = {"home/.apm/deployment-receipts/x.json": b"1"}
    allow = (oracles.Delta(reason="r", release="0.40.4", field="apm_version"),)
    assert oracles.compare_states(
        {"project/apm.lock.yaml": LOCK}, {"project/apm.lock.yaml": restamped}
    ) == ["lock changed: project/apm.lock.yaml: apm_version"]
    assert (
        oracles.compare_states(
            {"project/apm.lock.yaml": LOCK, **receipts},
            {"project/apm.lock.yaml": restamped},
            allowlist=allow,
        )
        == []
    )


def test_u2_normalizes_each_worlds_root_before_comparing() -> None:
    upgraded = {"home/.apm/apm.lock.yaml": b"path: /w1/home/pkg\n"}
    control = {"home/.apm/apm.lock.yaml": b"path: /w2/home/pkg\n"}
    assert oracles.u2_control_equality(upgraded, control, roots=("/w1", "/w2")) == []


def test_u3_reports_an_exit_change_an_unclean_audit_and_a_list_schema_bump() -> None:
    listing = ("list", "--format", "json")
    baseline = _run(
        "0.40.3",
        {
            ("install",): _step(0),
            ("audit", "--ci"): _step(0),
            listing: _step(0, stdout='{"schema_version": 1, "rows": []}'),
        },
    )
    candidate = _run(
        "candidate",
        {
            ("install",): _step(1, "boom"),
            ("audit", "--ci"): _step(1, "drift"),
            listing: _step(0, stdout='{"schema_version": 2, "rows": []}'),
        },
    )
    found = oracles.u3_exit_parity(baseline, candidate)
    assert [line.split(":")[0] for line in found] == [
        "U3 'install' exit 1 under candidate, 0 under 0.40.3",
        "U3 'audit --ci' exit 1 under candidate, 0 under 0.40.3",
        "U3 'audit --ci' exit 1",
        "U3 list schema_version 2 != 1",
    ]


_LISTING = ("list", "--format", "json")
_PRODUCED = {
    "schema_version": 1,
    "summary": {"copies": {"total": 1, "locked": 1}},
    "items": [{"name": "x", "source": {"layer": "lock"}, "locations": [{"status": "locked"}]}],
}


def _u3_list(after: dict) -> list[str]:
    baseline = _run("0.41.0", {_LISTING: _step(0, stdout=json.dumps(_PRODUCED))})
    candidate = _run("candidate", {_LISTING: _step(0, stdout=json.dumps(after))})
    return oracles.u3_exit_parity(baseline, candidate)


def _changed(**edits) -> dict:
    after = copy.deepcopy(_PRODUCED)
    for path, value in edits.items():
        *keys, last = path.split("__")
        holder = after
        for key in keys:
            holder = holder[int(key)] if key.isdigit() else holder[key]
        if value is _DROP:
            del holder[last]
        else:
            holder[last] = value
    return after


_DROP = object()
_SHAPE_CHANGED = ["U3 'list --format json' payload shape changed"]


def test_u3_accepts_an_additive_list_superset() -> None:
    """Rule (e) (QL 07:20): keys added under one schema_version, at the top, in a nested
    object and inside a list element (F1's personal fields), keep the list compatible."""
    after = _changed(
        summary__copies__personal=0, items__0__personal=True, items__0__source__package="p"
    )
    assert _u3_list(after) == []


@pytest.mark.parametrize(
    "edits",
    [
        {"summary__copies__locked": _DROP},
        {"items__0__source__layer": _DROP},
        {"summary__copies__locked": "1"},
        {"items__0__name": 1},
        {"items__0__locations": {"status": "locked"}},
    ],
    ids=["removed", "removed-in-element", "retyped", "retyped-in-element", "element-type"],
)
def test_u3_fails_a_removed_or_retyped_list_key(edits: dict) -> None:
    assert _u3_list(_changed(**edits)) == _SHAPE_CHANGED


def _two_items(*items: dict) -> list[str]:
    def payload(elements) -> str:
        return json.dumps({"schema_version": 1, "items": list(elements)})

    pair = [{"name": "a", "source": {"layer": "lock"}}, {"name": "b", "source": {"layer": "lock"}}]
    baseline = _run("0.41.0", {_LISTING: _step(0, stdout=payload(pair))})
    candidate = _run("candidate", {_LISTING: _step(0, stdout=payload(items))})
    return oracles.u3_exit_parity(baseline, candidate)


@pytest.mark.parametrize(
    "second",
    [{"name": 3, "source": {"layer": "lock"}}, {"name": "b"}],
    ids=["retyped-beside-unchanged", "removed-beside-unchanged"],
)
def test_u3_fails_one_regressed_element_beside_an_unchanged_one(second: dict) -> None:
    # #6608 Copilot 8eXy: an unchanged element never masks a retyped or removed key in
    # another; every candidate element must keep an old element's shape.
    first = {"name": "a", "source": {"layer": "lock"}}
    assert _two_items(first, second) == _SHAPE_CHANGED


def test_u3_accepts_an_additive_key_in_one_of_two_elements() -> None:
    first = {"name": "a", "source": {"layer": "lock"}, "personal": True}
    assert _two_items(first, {"name": "b", "source": {"layer": "lock"}}) == []


def test_u3_fails_a_list_schema_version_change_even_when_additive() -> None:
    assert _u3_list(_changed(schema_version=2, summary__copies__personal=0)) == [
        "U3 list schema_version 2 != 1"
    ]


_STATE = {"project/apm.lock.yaml": LOCK}
_VERSION = "[x] Unsupported lockfile version '5'; supported versions: 4"


def test_u3_skips_a_command_the_producer_does_not_have() -> None:
    listing = ("list", "--format", "json")
    usage = "Usage: apm list [OPTIONS]\nError: No such option: --format\n"
    baseline = _run("0.39.4", {listing: _step(2, usage)})
    candidate = _run("candidate", {listing: _step(0, stdout='{"schema_version": 1}')})
    assert oracles.u3_exit_parity(baseline, candidate) == []
    crashed = _run("0.39.4", {listing: _step(2, "Traceback")})
    assert oracles.u3_exit_parity(crashed, candidate) != []


def test_u4a_tolerates_only_the_documented_no_write_version_refusal() -> None:
    refusal = _step(1, _VERSION, after=_STATE)
    assert oracles.u4a_frozen_tolerance(refusal, lock_version_advanced=True, before=_STATE) == []
    assert oracles.u4a_frozen_tolerance(refusal, lock_version_advanced=False, before=_STATE)
    wrote = _step(1, _VERSION, after={**_STATE, "project/.claude/x.md": b"x"})
    assert oracles.u4a_frozen_tolerance(wrote, lock_version_advanced=True, before=_STATE)


def test_u4b_allows_the_version_refusal_only_when_the_lock_format_advanced() -> None:
    """A producer that cannot read the lock format refuses by version, not by unknown field."""
    refusal = _step(1, _VERSION, after=_STATE)
    assert oracles.u4b_audit_certification(refusal, lock_version_advanced=True, before=_STATE) == []
    assert oracles.u4b_audit_certification(refusal, before=_STATE) != []
    wrote = _step(1, _VERSION, after={})
    assert oracles.u4b_audit_certification(wrote, lock_version_advanced=True, before=_STATE)


def test_u4b_accepts_a_refusal_naming_only_reviewed_additive_fields() -> None:
    text = (
        "[x] 'apm audit --ci' cannot certify apm.lock.yaml: it records fields this "
        "APM does not know: dependencies[].skill_paths. Nothing was changed.\n"
    )
    refusal = _step(1, text)
    additive = (
        oracles.Delta(
            reason="r",
            release="0.40.2",
            field="dependencies[].skill_paths",
            additive_lock_field=True,
        ),
    )
    assert oracles.refused_fields(text) == ["dependencies[].skill_paths"]
    assert oracles.u4b_audit_certification(refusal, allowlist=additive) == []
    assert oracles.u4b_audit_certification(refusal, allowlist=()) == [
        "U4b producer cannot certify unreviewed lock fields: dependencies[].skill_paths"
    ]
    assert oracles.u4b_audit_certification(_step(2, "usage")) != []


def test_a_reformatted_lock_is_a_write_for_the_version_refusal() -> None:
    """No-write means byte equality: a semantically equal but rewritten lock does not count."""
    reformatted = {"project/apm.lock.yaml": LOCK.replace(b"'4'", b'"4"')}
    refusal = _step(1, _VERSION, after=reformatted)
    assert oracles.u4a_frozen_tolerance(refusal, lock_version_advanced=True, before=_STATE)
    assert oracles.u4b_audit_certification(refusal, lock_version_advanced=True, before=_STATE)


def test_a_reviewed_allowlist_row_keeps_its_review() -> None:
    row = {"field": "dependencies[].x", "reason": "r", "release": "0.41.0", "review": "#1"}
    assert oracles.Delta(**row).review == "#1"


def _cell(*, control_rc: int = 0, back_error: str | None = None, prep_rc: int = 0) -> lane.Cell:
    """A cell whose every state is identical, so only the seeded fault can speak."""
    state = dict(_STATE)

    def step(args: tuple[str, ...], rc: int = 0, error: str | None = None) -> lane.Step:
        return lane.Step(args, rc, "", "", state, oracle_error=error)

    def run(label: str, steps: tuple[tuple[str, ...], ...]) -> lane.Run:
        engine = lane.Engine(label, ("apm",))
        return lane.Run(engine, state, {args: step(args) for args in steps})

    cell = lane.Cell("home", lane.Engine("0.40.3", ("apm",)), lane.Engine("candidate", ("apm",)))
    cell.baseline = run("0.40.3", (("install",),))
    cell.upgraded = run("candidate", (("install",),))
    cell.control = lane.Run(cell.candidate, state, {("install",): step(("install",), control_rc)})
    cell.producer_state = cell.candidate_state = state
    cell.roots = ("/w1", "/w2")
    cell.back = {("install", "--frozen"): step(("install", "--frozen"), 0, back_error)}
    cell.prep = step(("install",), prep_rc)
    if prep_rc != 0:
        cell.back = {}
    return cell


def test_a_cell_with_nothing_seeded_has_no_finding() -> None:
    assert lane.findings(_cell()) == []


def test_a_downgrade_probe_that_tracebacks_with_exit_0_is_a_finding() -> None:
    found = lane.findings(_cell(back_error="I9: stderr has a Python traceback"))
    assert found == [
        "U3 'install --frozen' output oracle (back, 0.40.3): I9: stderr has a Python traceback"
    ]


def test_a_failed_fresh_install_control_is_a_finding_even_with_equal_files() -> None:
    found = lane.findings(_cell(control_rc=1))
    assert [line.split(":")[0] for line in found] == ["U2 control 'install' by candidate exit 1"]


def test_the_record_exclusions_never_hide_deployed_or_lock_files() -> None:
    durable = (
        "project/apm.yml",
        "project/apm.lock.yaml",
        "home/.apm/apm.yml",
        "home/.apm/apm.lock.yaml",
        "project/.claude/skills/alpha/SKILL.md",
        "project/.github/hooks/prims-check.json",
        "home/.claude/skills/alpha/SKILL.md",
        "home/.agents/skills/alpha/SKILL.md",
        "home/.apm/pkgs/pkg/apm.yml",
    )
    hidden = [key for key in durable if not oracles._durable({key: b"x"})]
    assert hidden == []
    assert (
        oracles._durable({"home/.apm/verdicts/abc.json": b"x", "home/.apm/verdict.key": b"k"}) == {}
    )


def test_verdict_bookkeeping_is_not_a_control_difference() -> None:
    """Random verdict keys and root-hashed verdict files differ between equal worlds."""
    upgraded = {**_STATE, "home/.apm/verdict.key": b"k1", "home/.apm/verdicts/aa.json": b"{}"}
    control = {**_STATE, "home/.apm/verdict.key": b"k2", "home/.apm/verdicts/bb.json": b"{}"}
    assert oracles.u2_control_equality(upgraded, control, roots=("/w1", "/w2")) == []


def test_a_deployed_file_named_like_a_record_is_still_compared() -> None:
    lookalikes = (
        "project/.github/instructions/install-snapshots.instructions.md",
        "project/.claude/rules/deployment-receipts.md",
        "project/.claude/skills/x/.apm-local/notes.md",
        "project/notes.apm-lifecycle.lock",
        "home/.claude/skills/verdicts/SKILL.md",
    )
    state = {key: b"x" for key in lookalikes}
    assert oracles._durable(state) == state


def test_a_failed_downgrade_preparation_is_a_finding_not_a_skipped_probe() -> None:
    found = lane.findings(_cell(prep_rc=1))
    assert found == [
        "U4 not probed: the candidate's 'install' preparing the downgrade probes exit 1"
    ]


def test_a_reviewed_refusal_that_writes_is_a_finding() -> None:
    text = (
        "[x] 'apm audit --ci' cannot certify apm.lock.yaml: it records fields this "
        "APM does not know: dependencies[].skill_paths. Nothing was changed.\n"
    )
    additive = (
        oracles.Delta(
            reason="r",
            release="0.40.2",
            field="dependencies[].skill_paths",
            additive_lock_field=True,
        ),
    )
    clean = _step(1, text, after=_STATE)
    assert oracles.u4b_audit_certification(clean, allowlist=additive, before=_STATE) == []
    rewrote = _step(1, text, after={"project/apm.lock.yaml": LOCK + b"# touched\n"})
    assert oracles.u4b_audit_certification(rewrote, allowlist=additive, before=_STATE) == [
        "U4b producer 'audit --ci' refused on reviewed fields but changed durable state"
    ]


_KNOWN = oracles.Incompatibility(
    producer="0.39.",
    world="primitives",
    step="install --frozen",
    refusal="deployed files do not match the hashes recorded in apm.lock.yaml",
    docs="reference/compatibility/#upgrade-order",
    reason="r",
    release="0.40.4",
    review="#6377",
    remove_when="drops when 0.39.x leaves the producer matrix",
)


def test_a_documented_incompatibility_must_reproduce_its_refusal() -> None:
    documented = _step(
        1, "[x] --frozen: deployed files do not match the hashes recorded in apm.lock.yaml."
    )
    assert oracles.documented_refusal(documented, _KNOWN) == []
    silent = oracles.documented_refusal(_step(0, "ok"), _KNOWN)
    other = oracles.documented_refusal(_step(1, "Traceback: boom"), _KNOWN)
    assert [line.split(":")[0] for line in silent + other] == [
        "U4a documented incompatibility (#6377, reference/compatibility/#upgrade-order) did not reproduce",
    ] * 2
    assert _KNOWN.applies("0.39.4", "primitives")
    assert not _KNOWN.applies("0.40.3", "primitives")
    assert not _KNOWN.applies("0.39.4", "targets")


def test_the_incompatibility_replaces_only_its_own_u4a_finding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(oracles, "INCOMPATIBILITIES", (_KNOWN,))
    cell = _cell()
    cell.producer = lane.Engine("0.39.4", ("apm",))
    cell.world = "primitives"
    cell.back = {
        ("install", "--frozen"): lane.Step(("install", "--frozen"), 0, "", "", dict(_STATE))
    }
    assert [line.split(":")[0] for line in lane.findings(cell)] == [
        "U4a documented incompatibility (#6377, reference/compatibility/#upgrade-order) did not reproduce"
    ]


def test_a_command_that_damages_state_with_matching_output_is_a_u1_finding() -> None:
    """Every command's post-state is compared, not only install's (#5515 O17)."""
    cell = _cell()
    damaged = {**_STATE, "project/.github/skills/alpha/SKILL.md": b"clobbered\n"}
    frozen = ("install", "--frozen")
    cell.baseline.steps[frozen] = lane.Step(frozen, 0, "", "", dict(_STATE))
    cell.upgraded.steps[frozen] = lane.Step(frozen, 0, "", "", damaged)

    found = lane.findings(cell)

    assert [f for f in found if f.startswith("U1 'install --frozen' ")] == [
        "U1 'install --frozen' added: project/.github/skills/alpha/SKILL.md"
    ], found


def test_a_rewritten_lock_may_differ_only_in_its_writer_stamp() -> None:
    old = {"project/apm.lock.yaml": LOCK}
    new = {"project/apm.lock.yaml": LOCK.replace(b"0.40.3", b"0.41.0")}
    assert oracles.u1_command_state(("update", "--yes"), old, new) == []
    moved = {"project/apm.lock.yaml": LOCK.replace(b"c1", b"c2")}
    assert oracles.u1_command_state(("update", "--yes"), old, moved) == [
        "U1 'update --yes' lock changed: project/apm.lock.yaml: dependencies"
    ]


def test_a_relative_binary_path_is_resolved_where_it_is_selected(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    binary = tmp_path / "dist" / "apm"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\n", encoding="ascii")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lane, "_launcher", lambda: None)
    monkeypatch.setenv("APM_BINARY_PATH", "dist/apm")

    engine = lane.candidate_engine()

    assert engine.command == (str(binary.resolve()),)
    assert binary.exists()
    instrumented = lane.candidate_engine(instrumented=True)
    assert instrumented.command[0].endswith(("apm", "apm.exe"))
    assert instrumented.command != engine.command


def test_the_targets_world_shares_only_targets_both_releases_accept() -> None:
    from tests.lifecycle.upgrade.worlds import shared_targets

    shared = shared_targets(frozenset({"claude", "copilot", "pi", "vscode", "copilot-cowork"}))
    assert shared == ("claude", "copilot", "pi")


def test_the_producer_cache_does_not_follow_a_tests_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.delenv(producers.CACHE_ENV, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "per-test-home"))
    assert not str(producers.cache_root()).startswith(str(tmp_path))
    monkeypatch.setenv(producers.CACHE_ENV, str(tmp_path / "shared"))
    assert producers.cache_root() == tmp_path / "shared"


def test_a_frozen_downgrade_that_exits_0_but_rewrites_the_lock_is_a_u4a_finding() -> None:
    """Negative control: a producer that drops the candidate's lock fields gets no credit."""
    rewritten = _step(
        0, after={"project/apm.lock.yaml": LOCK.replace(b"  resolved_commit: c1\n", b"")}
    )
    assert oracles.u4a_frozen_tolerance(rewritten, lock_version_advanced=False, before=_STATE) == [
        "U4a producer 'install --frozen' exit 0 but rewrote project/apm.lock.yaml"
    ]
    dropped = _step(0, after={})
    assert oracles.u4a_frozen_tolerance(dropped, lock_version_advanced=False, before=_STATE) == [
        "U4a producer 'install --frozen' exit 0 but removed project/apm.lock.yaml"
    ]
    unchanged = _step(0, after=dict(_STATE))
    assert oracles.u4a_frozen_tolerance(unchanged, lock_version_advanced=False, before=_STATE) == []


def test_a_frozen_downgrade_that_exits_0_but_damages_a_deployed_file_is_a_u4a_finding() -> None:
    """The later audit probe runs on restored state, so U4a judges the frozen post-state."""
    skill = "project/.github/skills/alpha/SKILL.md"
    before = {**_STATE, skill: b"alpha\n"}
    corrupted = _step(0, after={**_STATE, skill: b"corrupted\n"})
    deleted = _step(0, after=dict(_STATE))
    assert oracles.u4a_frozen_tolerance(corrupted, lock_version_advanced=False, before=before) == [
        f"U4a producer 'install --frozen' exit 0 but rewrote {skill}"
    ]
    assert oracles.u4a_frozen_tolerance(deleted, lock_version_advanced=False, before=before) == [
        f"U4a producer 'install --frozen' exit 0 but removed {skill}"
    ]
    record = {**before, "home/.apm/verdicts/v.json": b"{}"}
    assert (
        oracles.u4a_frozen_tolerance(
            _step(0, after=record), lock_version_advanced=False, before=before
        )
        == []
    )


def test_a_passing_downgrade_audit_that_deletes_a_skill_is_a_u4_finding() -> None:
    """U4b credits a passing audit only when it left every durable byte."""
    skill = "project/.github/skills/alpha/SKILL.md"
    before = {**_STATE, skill: b"alpha\n"}
    deleted = _step(0, after=dict(_STATE))
    assert oracles.u4b_audit_certification(deleted, before=before) == [
        f"U4b producer 'audit --ci' exit 0 but removed {skill}"
    ]
    mutated = _step(0, after={**before, skill: b"mutated\n"})
    assert oracles.u4b_audit_certification(mutated, before=before) == [
        f"U4b producer 'audit --ci' exit 0 but rewrote {skill}"
    ]
    relocked = _step(0, after={**before, "project/apm.lock.yaml": LOCK + b"extra: 1\n"})
    assert oracles.u4b_audit_certification(relocked, before=before) == [
        "U4b producer 'audit --ci' exit 0 but rewrote project/apm.lock.yaml"
    ]
    assert oracles.u4b_audit_certification(_step(0, after=dict(before)), before=before) == []


def test_a_frozen_install_the_producer_refused_is_held_to_the_producer_state() -> None:
    """#6647: past a producer refusal (#6332) the candidate's frozen install writes nothing."""
    skill = "project/.claude/skills/s/SKILL.md"
    state = {"project/apm.yml": b"name: p\n", skill: b"Use s.\n", "project/apm.lock.yaml": LOCK}
    frozen = ("install", "--frozen")
    refused = _run("0.40.3", {frozen: _step(1, oracles.RECREATED_ROOT_REFUSAL)})
    clean = _run("candidate", {frozen: _step(0, after=dict(state))})
    assert oracles.unreferenced_candidate(refused, clean, state) == []

    corrupt = {**state, skill: b"clobbered\n"}
    relocked = {**state, "project/apm.lock.yaml": LOCK.replace(b"c1", b"c2")}
    for after, finding in (
        (corrupt, f"U1 'install --frozen' bytes changed: {skill}"),
        (relocked, "U1 'install --frozen' lock changed: project/apm.lock.yaml: dependencies"),
    ):
        candidate = _run("candidate", {frozen: _step(0, after=after)})
        assert oracles.unreferenced_candidate(refused, candidate, state) == [finding]
