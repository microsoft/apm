"""Policy attribution owner (#6000): composed evidence joined with check hits.

Covers the cases the installed-CLI suite cannot reach cheaply: tied and
stricter scalar limits, built-in defaults, rule order within one violation,
and the cache evidence binding (legacy, tampered and mismatched entries
yield ``unknown``; a swapped author moves attribution).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from apm_cli.policy import discovery
from apm_cli.policy.attribution import (
    attach_policy_attribution,
    attribution_rows,
    compose_origins,
    origins_from_cache,
    origins_to_cache,
    report_origins,
    single_origins,
)
from apm_cli.policy.inheritance import resolve_policy_chain
from apm_cli.policy.models import CheckResult, CIAuditResult
from apm_cli.policy.parser import authored_paths, load_policy
from apm_cli.policy.policy_checks import (
    _check_mcp_self_defined,
    _check_required_package_version,
    _check_transitive_depth,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("P-DOC-audit-ci-policy-attribution")]


def _compose(*documents: str):
    policies = [load_policy(document)[0] for document in documents]
    origins = compose_origins([single_origins(policy) for policy in policies])
    return resolve_policy_chain(policies), origins


def _rows(check: CheckResult, origins) -> list[tuple]:
    return [
        (row["detail_index"], row["rule"], row["basis"], row["sources"])
        for row in attribution_rows(check, origins)
    ]


def _make_dep_refs(refs: list[str]) -> list:
    from apm_cli.models.apm_package import DependencyReference

    return [DependencyReference.parse(ref) for ref in refs]


def _make_lockfile(rows: list[dict]):
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    lock = LockFile()
    for row in rows:
        lock.add_dependency(LockedDependency.from_dict(row))
    return lock


def _deep_lock(depth: int) -> SimpleNamespace:
    return SimpleNamespace(dependencies={"acme/deep": SimpleNamespace(depth=depth)})


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        pytest.param((3, 3, 5), [0, 1], id="tied-at-the-winning-limit"),
        pytest.param((5, 3), [1], id="stricter-child"),
        pytest.param((3, None), [0], id="silent-child"),
    ],
)
def test_scalar_limits_name_every_author_of_the_winning_value(limits, expected) -> None:
    documents = [
        "name: p\n" if limit is None else f"name: p\ndependencies:\n  max_depth: {limit}\n"
        for limit in limits
    ]
    merged, origins = _compose(*documents)

    check = _check_transitive_depth(_deep_lock(4), merged.dependencies)

    assert check.passed is False
    assert _rows(check, origins) == [(0, "dependencies.max_depth", "direct", expected)]


def test_built_in_default_is_default_and_an_authored_equal_value_is_direct() -> None:
    server = [SimpleNamespace(name="local", registry=False)]
    merged, silent = _compose("name: a\n", "name: b\nmcp:\n  self_defined: allow\n")
    authored_merged, authored = _compose("name: a\nmcp:\n  self_defined: warn\n", "name: b\n")

    defaulted = _check_mcp_self_defined(server, merged.mcp)
    explicit = _check_mcp_self_defined(server, authored_merged.mcp)

    assert defaulted.passed is True  # a native warning
    assert _rows(defaulted, silent) == [(0, "mcp.self_defined", "default", [])]
    assert _rows(explicit, authored) == [(0, "mcp.self_defined", "direct", [0])]


def test_one_violation_lists_each_triggering_rule_in_rule_order() -> None:
    merged, origins = _compose(
        "name: a\ndependencies:\n  require: ['org/pkg#v1.0.0']\n",
        "name: b\ndependencies:\n  require_resolution: block\n",
    )
    deps = _make_dep_refs(["org/pkg"])
    lock = _make_lockfile([{"repo_url": "org/pkg", "resolved_ref": "v2.0.0"}])

    check = _check_required_package_version(deps, lock, merged.dependencies)

    assert check.passed is False
    assert _rows(check, origins) == [
        (0, "dependencies.require", "direct", [0]),
        (0, "dependencies.require_resolution", "direct", [1]),
    ]


def test_missing_or_unproven_evidence_is_unknown_never_guessed() -> None:
    merged, origins = _compose("name: a\ndependencies:\n  max_depth: 2\n", "name: b\n")
    check = _check_transitive_depth(_deep_lock(3), merged.dependencies)
    parsed_from_cache = load_policy("name: a\ndependencies:\n  max_depth: 2\n")[0]

    assert _rows(check, None) == [(0, "dependencies.max_depth", "unknown", [])]
    # A merged or cache-parsed policy proves no authorship.
    assert single_origins(merged) is None
    assert compose_origins([single_origins(parsed_from_cache), None]) is None
    # Positions must index the reported chain, or a single source with none.
    report = {"source": "org:acme/apm-policy"}
    assert report_origins(SimpleNamespace(rule_origins=origins), report) is None
    two = {**report, "chain": ["acme/a", "acme/b"]}
    assert report_origins(SimpleNamespace(rule_origins=origins), two) is origins


def test_attribution_only_adds_its_field_to_checks_with_hits() -> None:
    merged, origins = _compose("name: a\ndependencies:\n  max_depth: 2\n")
    violated = _check_transitive_depth(_deep_lock(3), merged.dependencies)
    clean = CheckResult(name="lockfile-exists", passed=True, message="ok")
    result = CIAuditResult(checks=[clean, violated])
    payload = result.to_json()

    attach_policy_attribution(payload, result.checks, origins)

    assert "policy_attribution" not in payload["checks"][0]
    rows = payload["checks"][1].pop("policy_attribution")
    assert rows == [
        {"detail_index": 0, "rule": "dependencies.max_depth", "basis": "direct", "sources": [0]}
    ]
    assert payload == result.to_json()


# -- Cache evidence binding ------------------------------------------------------


@pytest.fixture
def cache_root(tmp_path, monkeypatch):
    monkeypatch.setattr(discovery, "get_cache_root", lambda *a, **k: tmp_path / "cache")
    return tmp_path / "project"


def _meta_path(project_root, ref: str):
    return discovery._get_cache_dir(project_root) / f"{discovery._cache_key(ref)}.meta.json"


def test_cached_single_policy_restores_identical_evidence(cache_root) -> None:
    policy = load_policy("name: a\nmcp:\n  self_defined: warn\n")[0]

    discovery._write_cache("acme/apm-policy", policy, cache_root)
    stored = json.loads(_meta_path(cache_root, "acme/apm-policy").read_text(encoding="utf-8"))
    entry = discovery._read_cache_entry("acme/apm-policy", cache_root)

    assert stored["rule_origins"]["rules"] == {"mcp.self_defined": [[0, "warn"]]}

    assert entry is not None
    assert authored_paths(entry.policy) is None
    assert entry.rule_origins == single_origins(policy)


def test_cached_composition_evidence_is_bound_to_its_exact_composition(cache_root) -> None:
    chain = ["gitlab.com/acme/apm-policy", "gitlab.com/acme/team/apm-policy"]
    merged, owned_by_root = _compose("name: a\ndependencies:\n  deny: [x/*]\n", "name: b\n")
    _same, owned_by_team = _compose("name: a\n", "name: b\ndependencies:\n  deny: [x/*]\n")
    ref = "gitlab.com/acme/team/apm-policy#ancestry"

    discovery._write_cache(ref, merged, cache_root, chain_refs=chain, rule_origins=owned_by_root)
    meta_path = _meta_path(cache_root, ref)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    fingerprint = meta["fingerprint"]

    assert discovery._read_cache_entry(ref, cache_root).rule_origins == owned_by_root
    # The merged value is identical, but the evidence of the swapped author
    # cannot ride on the binding written for the first composition.
    swapped = origins_to_cache(owned_by_team, fingerprint=fingerprint, chain_refs=chain)
    assert swapped["binding"] != meta["rule_origins"]["binding"]
    forged = {**swapped, "binding": meta["rule_origins"]["binding"]}
    assert origins_from_cache(forged, fingerprint=fingerprint, chain_refs=chain) is None
    # A different chain or document never reuses the evidence.
    assert (
        origins_from_cache(meta["rule_origins"], fingerprint=fingerprint, chain_refs=chain[:1])
        is None
    )
    assert (
        origins_from_cache(meta["rule_origins"], fingerprint="sha256:0", chain_refs=chain) is None
    )


def test_legacy_cache_entry_without_evidence_is_unknown(cache_root) -> None:
    merged, _origins = _compose("name: a\ndependencies:\n  max_depth: 2\n")
    discovery._write_cache("acme/apm-policy", merged, cache_root)
    meta_path = _meta_path(cache_root, "acme/apm-policy")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.pop("rule_origins", None)
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    entry = discovery._read_cache_entry("acme/apm-policy", cache_root)
    check = _check_transitive_depth(_deep_lock(3), entry.policy.dependencies)

    assert entry.rule_origins is None
    assert _rows(check, entry.rule_origins) == [(0, "dependencies.max_depth", "unknown", [])]
