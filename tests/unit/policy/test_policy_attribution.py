"""Policy attribution owner (#6000): composed evidence joined with check hits.

Covers the cases the installed-CLI suite cannot reach cheaply: tied and
stricter scalar limits, built-in defaults and rule order within one
violation. Cache evidence binding lives in ``test_policy_attribution_cache``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.policy.attribution import (
    attach_policy_attribution,
    attribution_rows,
    compose_origins,
    report_origins,
    single_origins,
)
from apm_cli.policy.inheritance import resolve_policy_chain
from apm_cli.policy.models import CheckResult, CIAuditResult
from apm_cli.policy.parser import load_policy
from apm_cli.policy.policy_checks import (
    _check_mcp_self_defined,
    _check_required_package_version,
    _check_transitive_depth,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-audit-ci-policy-attribution")]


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


def test_trust_transitive_turned_false_by_a_silent_policy_is_default() -> None:
    from apm_cli.policy.policy_checks import _trust_transitive_result

    merged, origins = _compose("name: a\n", "name: b\nmcp:\n  trust_transitive: true\n")
    _authored, authored = _compose("name: a\nmcp:\n  trust_transitive: false\n", "name: b\n")

    silent = _trust_transitive_result(["srv"], merged.mcp)
    explicit = _trust_transitive_result(["srv"], _authored.mcp)

    assert merged.mcp.trust_transitive is False
    assert silent.passed is False
    assert _rows(silent, origins) == [(0, "mcp.trust_transitive", "default", [])]
    assert _rows(explicit, authored) == [(0, "mcp.trust_transitive", "direct", [0])]


def test_empty_registry_require_never_rejects_alone() -> None:
    from apm_cli.policy.registry_source_check import check_registry_source

    merged, origins = _compose(
        "name: a\nregistry_source:\n  require: [corp]\n",
        "name: b\nregistry_source:\n  require: []\n",
    )
    dep = SimpleNamespace(
        get_canonical_dependency_string=lambda: "acme/pkg", source="registry", registry_name="other"
    )

    check = check_registry_source([dep], merged.registry_source, {"corp": "https://corp"})

    assert check.passed is False
    assert _rows(check, origins) == [(0, "registry_source.require", "direct", [0])]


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


def test_ignored_literal_dotted_key_never_claims_a_schema_rule() -> None:
    server = [SimpleNamespace(name="local", registry=False)]
    merged, origins = _compose("name: a\nmcp.self_defined: deny\n")

    check = _check_mcp_self_defined(server, merged.mcp)

    assert merged.mcp.self_defined == "warn"
    assert _rows(check, origins) == [(0, "mcp.self_defined", "default", [])]


def test_transitive_server_rejection_names_the_restricting_allow_list() -> None:
    from apm_cli.policy.policy_checks import _check_mcp_trust_transitive

    merged, origins = _compose(
        "name: a\nmcp:\n  allow: [srv, other]\n", "name: b\nmcp:\n  allow: [other]\n"
    )
    servers = [SimpleNamespace(name="srv", resolved_by="acme/pkg", declared_depth=2)]

    check = _check_mcp_trust_transitive(servers, merged.mcp)

    assert check.passed is False
    assert _rows(check, origins) == [
        (0, "mcp.trust_transitive", "default", []),
        (0, "mcp.allow", "direct", [1]),
    ]


def test_policy_add_layers_extend_the_evidence_after_the_base() -> None:
    from apm_cli.policy.attribution import extend_origins

    _merged, base = _compose("name: a\ndependencies:\n  deny: [x/*]\n")
    _added, layer = _compose("name: b\ndependencies:\n  deny: [x/*, y/*]\n")

    extended = extend_origins(base, layer, added_size=1)

    assert extended.size == 2
    assert extended.rules["dependencies.deny"] == ((0, ("x/*",)), (1, ("x/*", "y/*")))
    # A layer whose evidence does not match its chain sources proves nothing.
    assert extend_origins(base, layer, added_size=2) is None
    assert extend_origins(None, layer, added_size=1) is None
    assert extend_origins(base, None, added_size=1) is None


# -- Human-readable attribution (#8109) -------------------------------------

_CHAIN = ("example.com/company/apm-policy", "example.com/team-x/apm-policy")


def _required_check():
    merged, origins = _compose(
        "name: corp\ndependencies:\n  require: ['example.com/company/corp-standards#main']\n",
        "name: team\ndependencies:\n  require: ['example.com/team-x/team-tier#main']\n",
    )
    from apm_cli.policy.policy_checks import _check_required_packages

    return _check_required_packages([], merged.dependencies), origins


def test_text_suffixes_name_the_authoring_policy_per_detail() -> None:
    from apm_cli.policy.attribution import text_attribution_suffixes

    check, origins = _required_check()

    assert text_attribution_suffixes(check, origins, _CHAIN) == {
        0: " (policy: example.com/company/apm-policy)",
        1: " (policy: example.com/team-x/apm-policy)",
    }
    # Single-level chains and unproven/mismatched evidence render unchanged.
    assert text_attribution_suffixes(check, origins, _CHAIN[:1]) == {}
    assert text_attribution_suffixes(check, None, _CHAIN) == {}
    assert text_attribution_suffixes(check, origins, (*_CHAIN, "example.com/extra")) == {}


def test_text_suffixes_join_multi_source_and_omit_non_direct() -> None:
    from apm_cli.policy.attribution import (
        RuleOrigins,
        allow_hit,
        entry_hit,
        text_attribution_suffixes,
    )

    origins = RuleOrigins(
        size=2,
        rules={
            "dependencies.require": ((0, ("org/pkg",)), (1, ("org/pkg",))),
            "dependencies.allow": ((0, ("a/*",)), (1, ("b/*",))),
        },
    )
    check = CheckResult(
        name="required-packages",
        passed=False,
        message="missing",
        details=["org/pkg", "org/other", "org/joint"],
        rule_hits=(
            entry_hit(0, "dependencies.require", "org/pkg"),
            entry_hit(1, "dependencies.require", "org/unproven"),
            # Neither allow list alone excludes: joint stays JSON-only.
            allow_hit(2, "dependencies.allow", lambda _patterns: False),
        ),
    )

    assert text_attribution_suffixes(check, origins, _CHAIN) == {
        0: " (policy: example.com/company/apm-policy, example.com/team-x/apm-policy)"
    }


def test_install_warnings_name_the_requiring_policy() -> None:
    from apm_cli.policy.install_preflight import emit_check_violations

    check, origins = _required_check()
    lines = []
    logger = SimpleNamespace(policy_violation=lambda **kw: lines.append(kw))

    emit_check_violations(
        logger, check, severity="warn", source=_CHAIN[1], attribution=(origins, _CHAIN)
    )

    assert [(line["dep_ref"], line["reason"]) for line in lines] == [
        (
            "example.com/company/corp-standards",
            "required by org policy but not declared (policy: example.com/company/apm-policy)",
        ),
        (
            "example.com/team-x/team-tier",
            "required by org policy but not declared (policy: example.com/team-x/apm-policy)",
        ),
    ]

    # Single-level chain: the existing wording is byte-identical.
    lines.clear()
    emit_check_violations(
        logger, check, severity="warn", source=_CHAIN[0], attribution=(origins, _CHAIN[:1])
    )
    assert {line["reason"] for line in lines} == {"required by org policy but not declared"}


def test_audit_text_details_name_the_requiring_policy(capsys) -> None:
    from apm_cli.commands.audit import _render_ci_failures_to_stderr
    from apm_cli.policy.attribution import attributed_text

    check, origins = _required_check()

    message, details = attributed_text(check, origins, _CHAIN)
    assert message == check.message
    assert details == [
        "example.com/company/corp-standards (policy: example.com/company/apm-policy)",
        "example.com/team-x/team-tier (policy: example.com/team-x/apm-policy)",
    ]
    assert attributed_text(check, origins, _CHAIN[:1]) == (check.message, check.details)

    _render_ci_failures_to_stderr(CIAuditResult(checks=[check]), (origins, _CHAIN))
    err = capsys.readouterr().err
    assert "team-tier (policy: example.com/team-x/apm-policy)" in err


def test_audit_text_shows_attributed_native_passing_warning(capsys, monkeypatch) -> None:
    # mcp.self_defined: warn passes unwarned; its detail is the only place
    # the authoring policy can be named, so multi-level text shows it.
    import io

    from rich.console import Console

    from apm_cli.commands import audit as audit_module

    merged, origins = _compose(
        "name: corp\nmcp:\n  self_defined: warn\n",
        "name: team\n",
    )
    check = _check_mcp_self_defined([SimpleNamespace(name="local", registry=False)], merged.mcp)
    assert (check.passed, check.warned) == (True, False)
    result = CIAuditResult(checks=[check])
    detail = "local: self-defined server (policy: example.com/company/apm-policy)"

    monkeypatch.setattr(
        audit_module, "_get_console", lambda: Console(file=io.StringIO(), width=100)
    )
    audit_module._render_ci_results(result, (origins, _CHAIN))
    assert detail in capsys.readouterr().out

    monkeypatch.setattr(audit_module, "_get_console", lambda: None)
    audit_module._render_ci_results(result, (origins, _CHAIN))
    assert detail in capsys.readouterr().out

    # Single-level output is unchanged: the passing warning's detail stays hidden.
    audit_module._render_ci_results(result, (origins, _CHAIN[:1]))
    out = capsys.readouterr().out
    assert "self-defined server" not in out
    assert "(policy:" not in out


def _unmanaged_gate(tmp_path, documents, *, dry_run=False):
    from apm_cli.install.unmanaged_files_gate import refuse_unmanaged_files

    merged, origins = _compose(*documents)
    (tmp_path / ".github").mkdir(exist_ok=True)
    (tmp_path / ".github" / "x.md").write_text("x", encoding="utf-8")
    lines = []
    logger = SimpleNamespace(
        info=lambda *_a: None,
        warning=lambda line: lines.append({"warning": line}),
        policy_violation=lambda **kw: lines.append(kw),
        render_summary=lambda: None,
    )
    refuse_unmanaged_files(
        logger,
        merged,
        tmp_path,
        None,
        dry_run=dry_run,
        source=_CHAIN[-1],
        attribution=(origins, _CHAIN[: len(documents)]),
    )
    return lines


def test_unmanaged_files_gate_names_the_authoring_policy(tmp_path) -> None:
    deny = (
        "name: corp\nenforcement: warn\n"
        "unmanaged_files:\n  action: deny\n  directories: [.github]\n",
        "name: team\nenforcement: warn\nunmanaged_files:\n  action: warn\n",
    )
    suffix = " (policy: example.com/company/apm-policy)"

    lines = _unmanaged_gate(tmp_path, deny)
    assert [line["reason"].endswith(suffix) for line in lines] == [True]

    # The dry-run preview names it too.
    lines = _unmanaged_gate(tmp_path, deny, dry_run=True)
    assert [line["warning"].endswith(suffix) for line in lines] == [True]

    # A passing unmanaged_files: warn result names its author as well.
    warn = (
        "name: corp\nenforcement: warn\n"
        "unmanaged_files:\n  action: warn\n  directories: [.github]\n",
        "name: team\nenforcement: warn\n",
    )
    lines = _unmanaged_gate(tmp_path, warn)
    assert [line["reason"].endswith(suffix) for line in lines] == [True]

    # Single-level chain: the existing wording is byte-identical.
    lines = _unmanaged_gate(tmp_path, deny[:1])
    assert len(lines) == 1
    assert "(policy:" not in lines[0]["reason"]
