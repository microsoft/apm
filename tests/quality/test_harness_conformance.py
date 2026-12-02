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
import re
import subprocess
from pathlib import Path

import pytest

from apm_cli.core.target_catalog import TARGET_CAPABILITIES
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import harness_contract as contract
from tests.lifecycle import harness_ratchet as ratchet

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-COMPAT-harness-conformance")]

RATCHET_TEST_SCOPE = "repository"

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


def test_known_failing_takes_only_cells_new_at_the_base() -> None:
    """Compared with the base: known_failing never takes a cell the base required or
    baselined (a demotion or a parked gap), only a new promise's or target's cells."""
    commit = ratchet.resolve_base_commit()
    if commit is None:
        pytest.skip("outside CI and origin/main is not available")
    base = ratchet.ratchet_at(commit)
    if base is None:
        pytest.skip(f"the base {commit[:12]} has no ratchet file yet")
    grown = ratchet.known_failing_growth(ratchet.load_ratchet(), base)
    assert not grown, f"known_failing took cells the base recorded: {grown[:10]}"


def test_known_failing_growth_refuses_a_demotion_or_a_parked_gap() -> None:
    """Mutation: a required cell and a baseline cell moved to known_failing are refused;
    a cell new at the base is allowed."""
    base = ratchet.Ratchet(
        required={"HC-ALL-01|a|project": "tests/lifecycle/x.py::test_x"},
        baseline={"HC-ALL-01|b|project": "#1"},
    )
    current = ratchet.Ratchet(
        known_failing={
            "HC-ALL-01|a|project": "#2",
            "HC-ALL-01|b|project": "#2",
            "HC-ALL-01|c|project": "#2",
        }
    )
    assert ratchet.known_failing_growth(current, base) == [
        "HC-ALL-01|a|project",
        "HC-ALL-01|b|project",
    ]


def test_a_known_failing_row_cites_an_issue_and_is_counted_once() -> None:
    cells = {"HC-ALL-01|a|project": None, "HC-ALL-01|b|project": None}
    bad = ratchet.Ratchet(
        required={"HC-ALL-01|a|project": "tests/lifecycle/x.py::test_x"},
        known_failing={"HC-ALL-01|a|project": "#2", "HC-ALL-01|b|project": "soon"},
    )
    assert ratchet.cell_problems(bad, cells) == [
        "HC-ALL-01|a|project: both required and known_failing",
        "HC-ALL-01|b|project: known_failing must cite '#<open issue>', not 'soon'",
    ]


def test_every_known_failing_row_reaches_the_open_issue_gate() -> None:
    from tests.quality.known_cell_issues import known_cells

    rows = ratchet.load_ratchet().known_failing
    assert rows, "precondition: the ratchet has known_failing rows"
    gated = known_cells()
    missing = {key: issue for key, issue in rows.items() if gated.get(f"harness:{key}") != issue}
    assert not missing, f"known_failing rows the open-issue gate does not see: {missing}"


def test_a_closed_issue_on_a_known_failing_row_fails_the_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mutation: mark the issue a known_failing row cites CLOSED while the row remains."""
    from tests.quality import test_known_cells_cite_open_issues as gate

    key, issue = next(iter(sorted(ratchet.load_ratchet().known_failing.items())))
    snapshot = {**gate.load_snapshot(), issue.lstrip("#"): "CLOSED"}
    monkeypatch.setattr(gate, "load_snapshot", lambda: snapshot)
    with pytest.raises(AssertionError, match=r"harness:" + re.escape(key)):
        gate.test_no_known_cell_cites_a_closed_issue()


def test_an_unreachable_base_fails_under_ci(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    env = {"GITHUB_ACTIONS": "true", "GITHUB_BASE_REF": "main"}
    with pytest.raises(ratchet.BaseUnavailableError):
        ratchet.resolve_base_commit(tmp_path, env)
    with pytest.raises(ratchet.BaseUnavailableError):
        ratchet.ratchet_at("0" * 40, tmp_path)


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
