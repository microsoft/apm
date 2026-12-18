"""Policy attribution cache evidence (#6000): bound to its exact composition.

Legacy, tampered and mismatched entries yield ``unknown``; a swapped author
with an identical merged value cannot reuse the first composition's binding.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from apm_cli.policy import discovery
from apm_cli.policy.attribution import (
    attribution_rows,
    compose_origins,
    origins_from_cache,
    origins_to_cache,
    single_origins,
)
from apm_cli.policy.inheritance import resolve_policy_chain
from apm_cli.policy.parser import authored_paths, load_policy
from apm_cli.policy.policy_checks import _check_transitive_depth

pytestmark = [pytest.mark.component, pytest.mark.promise("P-DOC-audit-ci-policy-attribution")]


def _compose(*documents: str):
    policies = [load_policy(document)[0] for document in documents]
    origins = compose_origins([single_origins(policy) for policy in policies])
    return resolve_policy_chain(policies), origins


def _rows(check, origins) -> list[tuple]:
    return [
        (row["detail_index"], row["rule"], row["basis"], row["sources"])
        for row in attribution_rows(check, origins)
    ]


def _deep_lock(depth: int) -> SimpleNamespace:
    return SimpleNamespace(dependencies={"acme/deep": SimpleNamespace(depth=depth)})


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
