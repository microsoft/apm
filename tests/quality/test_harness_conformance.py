"""Static gates of the harness conformance contract (#3616).

The contract (``tests/lifecycle/harness_contract.py``) states the promises every
harness target owes; ``tests/quality/harness_conformance.json`` ratchets their
cells. These checks hold without running the CLI: applicability is a pure
registry function, every profile field is claimed, the ratchet accounts for
every cell exactly once, witnesses exist, the baseline only shrinks, and cells
of pending-witness promises never reach a committed artifact.
"""

from __future__ import annotations

import ast
import dataclasses
import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.core.target_catalog import TARGET_CAPABILITIES
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import harness_contract as contract
from tests.lifecycle import harness_ratchet as ratchet

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-COMPAT-harness-conformance")]

RATCHET_TEST_SCOPE = "repository"

pytest_plugins = ["pytester"]

_ROOT = Path(__file__).resolve().parents[2]
_CONTRACT_MODULES = (
    "tests/lifecycle/harness_contract.py",
    "tests/lifecycle/harness_ratchet.py",
    "tests/lifecycle/scenarios/test_harness_conformance.py",
)
_REGISTRY_PREFIX = "registry:"


def _cells() -> dict[str, tuple[str, str]]:
    return contract.harness_obligations()


def _workflows_setting_discover(github: Path) -> list[str]:
    """Workflow and action files under *github* that mention ``HC_DISCOVER`` at all."""
    return sorted(
        path.relative_to(github.parent).as_posix()
        for pattern in ("*.yml", "*.yaml")
        for path in github.rglob(pattern)
        if "HC_DISCOVER" in path.read_text(encoding="utf-8")
    )


def test_no_ci_workflow_sets_hc_discover() -> None:
    """HC_DISCOVER=1 widens the witness to every applicable cell; CI must run the gate."""
    assert _workflows_setting_discover(_ROOT / ".github") == []


def test_the_hc_discover_scan_sees_a_workflow_env(tmp_path: Path) -> None:
    workflow = tmp_path / ".github" / "workflows" / "lifecycle.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("env:\n  HC_DISCOVER: '1'\n", encoding="utf-8")
    assert _workflows_setting_discover(tmp_path / ".github") == [".github/workflows/lifecycle.yml"]


def test_a_promise_scope_restriction_is_uniform_and_cited() -> None:
    """A promise-level scope restriction covers every target alike and names its source."""
    restricted = [
        p for p in contract.promises(status=contract.LIVE) if set(p.scopes) != set(contract.SCOPES)
    ]
    assert restricted, "no promise declares a scope restriction; the guard checks nothing"
    for item in restricted:
        assert item.scope_source.strip(), f"{item.id}: scope restriction without a citation"
        for scope in set(contract.SCOPES) - set(item.scopes):
            verdicts = {
                name: contract.applies(item, profile, scope)[0]
                for name, profile in KNOWN_TARGETS.items()
            }
            assert set(verdicts.values()) == {contract.Verdict.NOT_APPLICABLE}, (item.id, scope)


def test_a_scope_restriction_without_a_citation_is_refused() -> None:
    template = contract.promise("HC-TARGETS-01")
    with pytest.raises(ValueError, match="scope_source citation"):
        dataclasses.replace(template, scope_source="  ")
    with pytest.raises(ValueError, match="must be a subset"):
        dataclasses.replace(template, scopes=("galaxy",))


def test_every_live_cell_has_a_known_verdict() -> None:
    unknown = {k: v for k, v in contract.verdicts().items() if v[0] is contract.Verdict.UNKNOWN}
    assert not unknown, f"UNKNOWN verdicts fail the contract: {sorted(unknown)[:10]}"
    missing = [p.id for p in contract.PROMISES if p.applies_when is None]
    assert not missing, f"promises without a predicate: {missing}"


def test_promise_ids_are_unique_and_never_reuse_a_retired_id() -> None:
    ids = [p.id for p in contract.PROMISES]
    assert len(ids) == len(set(ids))
    assert not set(ids) & set(contract.RETIRED_IDS)
    assert {p.status for p in contract.PROMISES} <= {contract.LIVE, contract.PENDING_WITNESS}


def test_a_missing_predicate_is_unknown_not_a_skip() -> None:
    orphan = dataclasses.replace(contract.PROMISES[0], applies_when=None)
    profile = next(iter(KNOWN_TARGETS.values()))
    assert contract.applies(orphan, profile, contract.PROJECT)[0] is contract.Verdict.UNKNOWN


def test_every_profile_field_is_claimed_by_a_predicate_or_classified() -> None:
    assert contract.unclaimed_fields() == [], (
        "a TargetProfile or capability field is read by no predicate: add it to a "
        "predicate's fields, or classify it (IRRELEVANT_FIELDS is display or identity only)"
    )


def test_claimed_fields_exist_in_the_registry() -> None:
    real = contract.profile_fields()
    claimed = {f for f in contract.claimed_fields() if not f.startswith(_REGISTRY_PREFIX)}
    assert sorted(claimed - real - contract.FORWARD_FIELDS) == []
    assert not (contract.FORWARD_FIELDS & real), (
        "a forward field landed: drop it from FORWARD_FIELDS"
    )


def test_predicate_pending_fields_only_shrink() -> None:
    # Pinned: a field leaves this set when a predicate reads it; none may join.
    assert set(contract.PREDICATE_PENDING_FIELDS) <= {
        "generated_files",
        "user_hook_home_reference",
        "external_locator_encoder",
        "external_locator_decoder",
        "lockfile_uri_schemes",
        "capability.mcp_only",
        "capability.commands",
        "capability.runtimes",
        "capability.accepts_agent_skills_packages",
        "warn_unsupported_primitives",
    }


def _harness_literals() -> frozenset[str]:
    literals: set[str] = set()
    for name, profile in KNOWN_TARGETS.items():
        literals |= {name, profile.root_dir, f"{profile.root_dir}/"}
        if profile.user_root_dir:
            literals.add(profile.user_root_dir)
    for capability in TARGET_CAPABILITIES.values():
        literals |= {capability.name, *capability.aliases}
    # Primitive kinds are contract vocabulary, not harness names, even where an
    # alias shares the spelling.
    kinds = {kind for profile in KNOWN_TARGETS.values() for kind in profile.primitives}
    return frozenset(literals - kinds)


@pytest.mark.parametrize("module", _CONTRACT_MODULES)
def test_contract_code_names_no_harness(module: str) -> None:
    tree = ast.parse((_ROOT / module).read_text(encoding="utf-8"))
    literals = _harness_literals()
    hits = sorted(
        f"{module}:{node.lineno}: {node.value!r}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in literals
    )
    assert not hits, "contract code must read the registry, not name a harness:\n" + "\n".join(hits)


def test_scope_is_evaluated_separately() -> None:
    partial = [
        (name, profile, kind)
        for name, profile in KNOWN_TARGETS.items()
        for kind in profile.unsupported_user_primitives or ()
        if kind in profile.primitives
    ]
    assert partial, "precondition: a target with a user-scope primitive gap"
    for name, profile, kind in partial:
        item = next((p for p in contract.PROMISES if p.id == f"HC-DEPLOY-01.{kind}"), None)
        if item is None:
            continue
        assert contract.applies(item, profile, contract.PROJECT)[0] is contract.Verdict.APPLIES
        assert (
            contract.applies(item, profile, contract.USER)[0] is contract.Verdict.NOT_APPLICABLE
        ), name


def test_the_ratchet_accounts_for_every_cell_exactly_once() -> None:
    assert ratchet.cell_problems(ratchet.load_ratchet(), _cells()) == []


def test_a_target_added_without_cells_fails_the_ratchet() -> None:
    """Mutation (b): a new KNOWN_TARGETS entry with no ratchet rows is refused."""
    source_name, source = next(iter(sorted(KNOWN_TARGETS.items())))
    clone_name = f"{source_name}-mutant"
    capability = dataclasses.replace(source.capability, name=clone_name)
    registry = {**KNOWN_TARGETS, clone_name: dataclasses.replace(source, capability=capability)}
    problems = ratchet.cell_problems(ratchet.load_ratchet(), contract.harness_obligations(registry))
    assert problems
    assert all(f"|{clone_name}|" in line for line in problems), problems


def test_every_required_witness_exists() -> None:
    assert ratchet.witness_problems(ratchet.load_ratchet()) == []


def test_deleting_a_witness_turns_its_cell_red(tmp_path: Path) -> None:
    """Mutation (a): removing a receipted witness test leaves its required cells unwitnessed."""
    current = ratchet.load_ratchet()
    assert current.required, "precondition: at least one receipted cell"
    key, node = next(iter(sorted(current.required.items())))
    path, _, test = node.partition("::")
    function = test.split("[", 1)[0]
    source = (_ROOT / path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    target = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == function)
    lines = source.splitlines()
    start = min([d.lineno for d in target.decorator_list] + [target.lineno])
    mutated = "\n".join(lines[: start - 1] + lines[target.end_lineno :])
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text(mutated, encoding="utf-8")
    problems = ratchet.witness_problems(current, root=tmp_path)
    assert any(line.startswith(f"{key}:") for line in problems), problems


def test_a_static_or_unit_witness_does_not_count() -> None:
    fake = ratchet.Ratchet(required={"HC-ALL-01|x|project": "tests/unit/test_x.py::test_x"})
    assert ratchet.witness_problems(fake) == [
        "HC-ALL-01|x|project: witness tests/unit/test_x.py::test_x is not a lifecycle test"
    ]


def test_the_baseline_only_shrinks() -> None:
    """Compared with the base the change applies to, never the ratchet's own base_sha.

    Under CI an unreachable base raises; the only skip is a base commit without
    the ratchet file (the change that adds it) or a local clone without origin/main.
    """
    commit = ratchet.resolve_base_commit()
    if commit is None:
        pytest.skip("outside CI and origin/main is not available")
    base = ratchet.ratchet_at(commit)
    if base is None:
        pytest.skip(f"the base {commit[:12]} has no ratchet file yet")
    grown = ratchet.baseline_growth(ratchet.load_ratchet(), base)
    assert not grown, f"baseline grew; a new cell needs a required witness: {grown[:10]}"


def test_baseline_growth_is_refused_even_when_base_sha_is_repointed() -> None:
    """Mutation: grow the baseline and point base_sha at another commit; still refused."""
    base = ratchet.Ratchet(baseline={"HC-ALL-01|a|project": "#1"})
    grown = ratchet.Ratchet(
        base_sha="0" * 40,
        baseline={"HC-ALL-01|a|project": "#1", "HC-ALL-01|b|project": "#1"},
    )
    assert ratchet.baseline_growth(grown, base) == ["HC-ALL-01|b|project"]


def test_an_unreachable_base_fails_under_ci(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    env = {"GITHUB_ACTIONS": "true", "GITHUB_BASE_REF": "main"}
    with pytest.raises(ratchet.BaseUnavailableError):
        ratchet.resolve_base_commit(tmp_path, env)
    with pytest.raises(ratchet.BaseUnavailableError):
        ratchet.ratchet_at("0" * 40, tmp_path)


def _clone_with_origin(tmp_path: Path) -> tuple[Path, str]:
    origin = tmp_path / "origin"
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(origin),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "base",
        ],
        check=True,
    )
    tip = subprocess.run(
        ["git", "-C", str(origin), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    return clone, tip


_CI_ENV = {"GITHUB_ACTIONS": "true", "GITHUB_BASE_REF": "main"}


def test_the_base_is_fetched_once_per_session_while_another_fetch_holds_shallow_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: a worker resolving while another holds .git/shallow.lock reuses the session's base."""
    clone, tip = _clone_with_origin(tmp_path)
    monkeypatch.setenv("PYTEST_XDIST_TESTRUNUID", f"run-{tmp_path.name}")
    assert ratchet.resolve_base_commit(clone, _CI_ENV) == tip
    (clone / ".git" / "shallow.lock").touch()
    assert ratchet.resolve_base_commit(clone, _CI_ENV) == tip


def test_parallel_workers_of_one_session_resolve_the_same_base(tmp_path: Path) -> None:
    """Eight concurrent workers share one fetch instead of colliding on .git/shallow.lock."""
    clone, tip = _clone_with_origin(tmp_path)
    code = (
        "import sys; from pathlib import Path; from tests.lifecycle import harness_ratchet as r;"
        "print(r.resolve_base_commit(Path(sys.argv[1]), "
        "{'GITHUB_ACTIONS': 'true', 'GITHUB_BASE_REF': 'main'}))"
    )
    env = {**os.environ, "PYTEST_XDIST_TESTRUNUID": f"run-{tmp_path.name}"}
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(clone)],
            cwd=ratchet.ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(8)
    ]
    results = [worker.communicate(timeout=120) for worker in workers]
    assert [out.strip() for out, _ in results] == [tip] * 8, [err for _, err in results]


def test_an_exemption_is_allowed_only_as_a_feature_gap() -> None:
    feature = next(p for p in contract.PROMISES if p.feature_issue)
    other = next(p for p in contract.PROMISES if not p.feature_issue)
    cells = [f"{feature.id}|a|project", f"{feature.id}|b|project", f"{other.id}|a|project"]
    assert contract.exemption_allowed(feature.id, cells, cells)
    # One harness green and one in the baseline: a harness gap, not a feature gap.
    assert not contract.exemption_allowed(feature.id, [cells[0], cells[2]], cells)
    # A promise without an open feature issue is never exempt.
    assert not contract.exemption_allowed(other.id, cells, cells)


def test_recorded_exemptions_hold() -> None:
    assert ratchet.exemption_problems(ratchet.load_ratchet(), _cells()) == []


def _tracked_texts() -> dict[str, str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=_ROOT, capture_output=True, check=True
    ).stdout.decode("utf-8")
    texts = {}
    for rel in filter(None, listed.split("\0")):
        path = _ROOT / rel
        if not path.is_file() or path.stat().st_size > 5_000_000:
            continue
        try:
            texts[rel] = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
    return texts


def test_committed_artifacts_carry_no_cells_of_pending_witness_promises() -> None:
    pending = contract.promises(status=contract.PENDING_WITNESS)
    assert pending, "precondition: the guard has a promise to check"
    assert ratchet.pending_witness_leaks(_tracked_texts()) == []
    sample = f"{pending[0].id}|t|project"
    assert ratchet.pending_witness_leaks({"x.json": sample}) == ["x.json"]


def test_every_required_witness_node_is_collected() -> None:
    current = ratchet.load_ratchet()
    assert ratchet.uncollected_witnesses(current, ratchet.collected_witness_nodes()) == []


def test_an_uncollected_witness_node_is_named() -> None:
    """Mutation: a required witness parametrization that is no longer collected is refused."""
    current = ratchet.load_ratchet()
    key, node = next(iter(sorted(current.required.items())))
    collected = ratchet.collected_witness_nodes() - {node}
    assert ratchet.uncollected_witnesses(current, collected) == [
        f"{key}: witness {node} is not collected"
    ]


_SKIPPING_WITNESS = """
import pytest

from tests.lifecycle.known import KnownFailure

KNOWN = KnownFailure("#5797", "tracked gap", r"no warning names")
OTHER = KnownFailure("#5796", "another gap", r"no warning names")


def test_witness():
    pytest.skip("N/A: the target carries every primitive")


def test_other():
    pytest.skip("platform")


@pytest.mark.xfail(strict=True, reason="untracked")
def test_raw_xfail():
    raise AssertionError("no warning names x")


@KNOWN.mark()
def test_known():
    raise AssertionError("no warning names x")


@OTHER.mark()
def test_known_other_issue():
    raise AssertionError("no warning names x")


@KNOWN.mark()
def test_known_off_signature():
    raise AssertionError("a different failure")


@KNOWN.mark()
def test_known_passes():
    pass


@pytest.mark.xfail(reason="not strict")
def test_lax_xfail():
    raise AssertionError("no warning names x")


def test_imperative_xfail():
    pytest.xfail("gave up at run time")


@KNOWN.mark()
def test_known_imperative_xfail():
    pytest.xfail("no warning names x")


@pytest.mark.skipif(True, reason="skipped in setup")
def test_setup_skip():
    pass
"""


_NODES = {
    "skip": "test_witness",
    "raw": "test_raw_xfail",
    "known": "test_known",
    "lax": "test_lax_xfail",
    "imperative": "test_imperative_xfail",
    "known-imperative": "test_known_imperative_xfail",
    "setup": "test_setup_skip",
    "other": "test_known_other_issue",
    "off": "test_known_off_signature",
    "xpass": "test_known_passes",
}
_CELL = "HC-UNSUP-01|t|project"


def _gate_run(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    *,
    required: bool = True,
    ledger: dict[str, str] | None = None,
) -> pytest.RunResult:
    """Run one witness of the fixture module under ReceiptWitnessPlugin."""
    from tests.lifecycle import receipts
    from tests.lifecycle.obligations import Catalog, Obligation, ReceiptWitnessPlugin

    monkeypatch.setenv(receipts.DIRECTORY_ENV, str(pytester.path / "receipts"))
    monkeypatch.setenv(receipts.SESSION_ENV, "gate")
    pytester.makeini("[pytest]")
    module = pytester.makepyfile(_SKIPPING_WITNESS)
    node = f"{module.name}::{_NODES[kind]}"
    cells = {_CELL: node} if required else {}
    catalog = Catalog(
        obligations={},
        required={},
        baseline={},
        lanes={},
        raw={},
        generated={key: Obligation(key, strength="e2e") for key in cells},
        generated_required=cells,
    )
    plugin = ReceiptWitnessPlugin(catalog, no_skip=cells, known_failing=ledger or {})
    return pytester.runpytest_inprocess(
        "-q",
        "-o",
        "addopts=",
        "-p",
        "no:cacheprovider",
        "-p",
        "tests.lifecycle.known",
        node,
        plugins=[plugin],
    )


_LEDGER = {_CELL: "#5797"}


def test_a_skipped_required_witness_fails_the_gate(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: a required cell whose witness skips fails, naming the cell and the reason."""
    result = _gate_run(pytester, monkeypatch, "skip", ledger=_LEDGER)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*N/A: the target carries every primitive*", f"*{_CELL}*"])


@pytest.mark.parametrize("kind", ["skip", "setup", "raw", "lax", "imperative", "known"])
def test_outcomes_of_nodes_witnessing_no_required_cell_are_untouched(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    result = _gate_run(pytester, monkeypatch, kind, required=False)
    assert result.ret == 0, result.stdout.str()


def test_a_ledger_cell_with_a_strict_known_failure_on_its_open_issue_passes_the_gate(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _gate_run(pytester, monkeypatch, "known", ledger=_LEDGER)
    result.assert_outcomes(xfailed=1)


def test_the_same_strict_known_failure_outside_the_ledger_fails(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _gate_run(pytester, monkeypatch, "known", ledger={})
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*xfail:*", f"*{_CELL}*"])


def test_a_tracking_mismatch_with_the_ledger_fails(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _gate_run(pytester, monkeypatch, "other", ledger=_LEDGER)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*#5796*", f"*{_CELL}*"])


@pytest.mark.parametrize("kind", ["off", "xpass"])
def test_a_ledger_cell_failing_off_signature_or_passing_fails(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A failure outside the KnownFailure match, or a strict XPASS, is a failure."""
    result = _gate_run(pytester, monkeypatch, kind, ledger=_LEDGER)
    result.assert_outcomes(failed=1)


@pytest.mark.parametrize("kind", ["lax", "imperative", "raw"])
def test_a_non_strict_untracked_or_run_time_xfail_of_a_required_witness_fails(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """QL C1: a non-strict or untracked xfail mark, or pytest.xfail(), fails with its reason."""
    result = _gate_run(pytester, monkeypatch, kind, ledger=_LEDGER)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*xfail:*", f"*{_CELL}*"])


def test_a_ledgered_mark_cannot_cover_an_imperative_xfail(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: a ledgered KnownFailure witness that calls pytest.xfail() with matching text fails."""
    result = _gate_run(pytester, monkeypatch, "known-imperative", ledger=_LEDGER)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*xfail:*no warning names x*", f"*{_CELL}*"])


def test_a_setup_phase_skip_of_a_required_witness_fails(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QL C2: a setup-phase skip (skipif) fails; pytest reports a setup failure as an error."""
    result = _gate_run(pytester, monkeypatch, "setup", ledger=_LEDGER)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*skipped in setup*", f"*{_CELL}*"])


def test_the_known_failing_ledger_rows_are_required_cells_with_an_issue() -> None:
    assert ratchet.known_failing_problems(ratchet.load_ratchet()) == []


def test_the_known_failing_ledger_only_shrinks() -> None:
    """Compared with the base the change applies to; a base without the ledger uses the bootstrap set."""
    commit = ratchet.resolve_base_commit()
    base = ratchet.ratchet_at(commit) if commit else None
    assert ratchet.known_failing_growth(ratchet.load_ratchet(), base) == []


def test_known_failing_ledger_growth_is_refused() -> None:
    """Mutation: a new ledger row, or a row re-keyed to another issue, is refused."""
    base = ratchet.Ratchet(required_known_failing=dict(_LEDGER))
    grown = ratchet.Ratchet(required_known_failing={**_LEDGER, "HC-ALL-01|t|user": "#5797"})
    rekeyed = ratchet.Ratchet(required_known_failing={_CELL: "#5796"})
    assert ratchet.known_failing_growth(grown, base) == ["HC-ALL-01|t|user"]
    assert ratchet.known_failing_growth(rekeyed, base) == [_CELL]
    unseeded = ratchet.Ratchet(has_ledger=False)
    seeded = ratchet.Ratchet(required_known_failing=dict(ratchet.BOOTSTRAP_KNOWN_FAILING))
    assert ratchet.known_failing_growth(seeded, unseeded) == []
    assert ratchet.known_failing_growth(grown, unseeded) == ["HC-ALL-01|t|user", _CELL]


def test_a_ledger_row_citing_a_closed_issue_is_refused() -> None:
    """Mutation: the closed-issue gate covers the ledger, whose rows are known cells."""
    from tests.quality import known_cell_issues

    cells = known_cell_issues.known_cells()
    ledger = {
        f"harness:{cell}": issue
        for cell, issue in ratchet.load_ratchet().required_known_failing.items()
    }
    assert ledger.items() <= cells.items()
    states = {**known_cell_issues.load_snapshot(), "5797": "CLOSED"}
    assert known_cell_issues.closed_cells(cells, states).keys() >= ledger.keys()
