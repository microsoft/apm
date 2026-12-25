"""install-commit-order owner: every check passes before anything is committed (#4121)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apm_cli.core.scope import InstallScope
from apm_cli.install import commit_gate
from apm_cli.install.commit_gate import (
    check_before_deploy,
    check_before_lockfile,
    check_before_resolve,
    enforce_mcp_policy,
    mcp_gate_apm_deps,
    policy_subject_mcp_deps,
    prospective_lockfile,
    refuse_blocked_mcp,
)
from apm_cli.install.errors import InstallFailureAlreadyRendered
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.policy.mcp_version_pinning import McpPolicySubjects, pin_roots

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-commit-order")]


def _server(name: str, native: set[str] | None = None) -> SimpleNamespace:
    return SimpleNamespace(name=name, native_runtimes=native)


# -- which APM dependencies dependencies.require is judged against (#5964) ------------


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ([], ["acme/named"]),
        (["acme/required", "acme/named"], ["acme/required", "acme/named"]),
    ],
    ids=["nothing-declared", "declared-beyond-the-named-subtree"],
)
def test_require_judges_the_resolved_set_plus_every_declared_dependency(
    declared: list[str], expected: list[str]
) -> None:
    """A named install resolves only its subtree; the declared rest still counts, once,
    and declared roots come first (req-pl-018 evaluation order, #5991)."""
    manifest = SimpleNamespace(
        get_apm_dependencies=lambda: [DependencyReference.parse(d) for d in declared],
        get_dev_apm_dependencies=list,
        replace_rules=None,
    )
    judged = mcp_gate_apm_deps(
        resolved=[DependencyReference.parse("acme/named")], manifest=manifest
    )
    assert [dep.repo_url for dep in judged] == expected


# -- which MCP servers policy judges -------------------------------------------------


def test_a_server_every_active_runtime_loads_natively_is_not_a_policy_subject() -> None:
    native = _server("n", {"claude", "copilot"})
    partial = _server("p", {"claude"})
    plain = _server("x")
    subjects = policy_subject_mcp_deps(
        [native, partial, plain], runtime="claude", target_decision=None, user_scope=False
    )
    assert subjects == [plain]
    decision = Mock()
    decision.runtime_targets_for_scope.return_value = ("claude", "copilot")
    assert policy_subject_mcp_deps(
        [native, partial, plain], runtime=None, target_decision=decision, user_scope=True
    ) == [partial, plain]
    decision.runtime_targets_for_scope.assert_called_once_with(user_scope=True)


@pytest.mark.parametrize("runtimes", [None, ()])
def test_without_active_runtimes_every_server_is_a_subject(runtimes: object) -> None:
    servers = [_server("n", {"claude"}), _server("x")]
    decision = Mock()
    decision.runtime_targets_for_scope.return_value = runtimes
    assert (
        policy_subject_mcp_deps(servers, runtime=None, target_decision=decision, user_scope=False)
        == servers
    )
    assert (
        policy_subject_mcp_deps(servers, runtime=None, target_decision=None, user_scope=False)
        == servers
    )


# -- enforcing MCP policy ---------------------------------------------------------------


@pytest.fixture
def preflight(monkeypatch: pytest.MonkeyPatch) -> Mock:
    called = Mock()
    monkeypatch.setattr("apm_cli.policy.install_preflight.run_policy_preflight", called)
    return called


def test_root_declarations_are_judged_when_no_server_is_written_here(
    preflight: Mock, tmp_path: Path
) -> None:
    """Every server here loads natively, so APM writes none of them, yet an unpinned
    root declaration still meets the pin rule rather than skipping policy (#6590)."""
    native, root = _server("n", {"claude"}), SimpleNamespace(name="r", version="latest")
    enforce_mcp_policy(
        McpPolicySubjects([native], [root]),
        require_deps=lambda: [],
        brought_in_by=None,
        runtime="claude",
        target_decision=None,
        user_scope=False,
        project_root=tmp_path,
        no_policy=False,
        logger=None,
    )
    judged = preflight.call_args.kwargs["mcp_deps"]
    assert (list(judged), judged.roots) == ([], [root])


def test_no_subject_and_no_target_projection_skips_policy(preflight: Mock, tmp_path: Path) -> None:
    enforce_mcp_policy(
        McpPolicySubjects([_server("n", {"claude"})], []),
        require_deps=lambda: [],
        brought_in_by=None,
        runtime="claude",
        target_decision=None,
        user_scope=False,
        project_root=tmp_path,
        no_policy=False,
        logger=None,
    )
    preflight.assert_not_called()


@pytest.mark.parametrize("user_scope", [False, True])
def test_policy_judges_the_subjects_from_the_scope_manifest(
    preflight: Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user_scope: bool
) -> None:
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    server, logger, declared = _server("x"), object(), [object()]
    enforce_mcp_policy(
        McpPolicySubjects([server], [server]),
        require_deps=lambda: declared,
        brought_in_by={"x": "acme/pkg"},
        runtime="claude",
        target_decision=None,
        user_scope=user_scope,
        project_root=tmp_path / "project",
        no_policy=True,
        logger=logger,
        dry_run=True,
    )
    # Only require judges the APM packages at this gate (#5964).
    assert tuple(preflight.call_args.kwargs["apm_deps"].graph()) == tuple(declared)
    preflight.assert_called_once_with(
        project_root=(tmp_path / "apm-home") if user_scope else (tmp_path / "project"),
        apm_deps=preflight.call_args.kwargs["apm_deps"],
        mcp_deps=[server],
        mcp_brought_in_by={"x": "acme/pkg"},
        no_policy=True,
        logger=logger,
        dry_run=True,
        effective_target=None,
        effective_target_source="effective target",
    )


def test_a_target_projection_is_judged_even_without_servers(
    preflight: Mock, tmp_path: Path
) -> None:
    enforce_mcp_policy(
        McpPolicySubjects([], []),
        require_deps=lambda: [],
        brought_in_by=None,
        runtime=None,
        target_decision=None,
        user_scope=False,
        project_root=tmp_path,
        no_policy=False,
        logger=None,
        effective_target=("copilot",),
        effective_target_source="--target flag",
    )
    kwargs = preflight.call_args.kwargs
    assert (kwargs["mcp_deps"], kwargs["effective_target"], kwargs["dry_run"]) == (
        [],
        ("copilot",),
        False,
    )
    assert kwargs["effective_target_source"] == "--target flag"


# -- the MCP refusal ---------------------------------------------------------------------

SUMMARY = "MCP server(s) blocked by org policy. MCP configs were NOT written."


@pytest.mark.parametrize(
    ("exc", "line"),
    [
        (None, SUMMARY),
        (RuntimeError("no reachable policy and fetch_failure_default=block"), None),
        (RuntimeError(""), SUMMARY),
        (SimpleNamespace(audit_result=object(), __str__=lambda self: "x"), SUMMARY),
    ],
)
def test_the_refusal_prints_its_reason_or_the_summary_then_fails(
    exc: object, line: str | None
) -> None:
    logger = Mock()
    with pytest.raises(InstallFailureAlreadyRendered) as raised:
        refuse_blocked_mcp(logger, exc)  # type: ignore[arg-type]
    expected = line if line is not None else str(exc)
    logger.refusal.assert_called_once_with(expected)
    logger.render_summary.assert_called_once_with()
    assert str(raised.value) == "MCP server(s) blocked by org policy"
    assert raised.value.__cause__ is None and raised.value.__suppress_context__ is True


def test_a_check_refusal_with_violations_prints_only_the_summary() -> None:
    class Checked(RuntimeError):
        audit_result = object()

    logger = Mock()
    with pytest.raises(InstallFailureAlreadyRendered):
        refuse_blocked_mcp(logger, Checked("3 violations"))
    logger.refusal.assert_called_once_with(SUMMARY)


# -- the prospective lockfile ---------------------------------------------------------------


def _locked(repo: str, **fields: object) -> SimpleNamespace:
    """A lock row; only the fields the gate reads or rewrites."""
    values: dict[str, object] = {"content_hash": None, "package_type": None, "version": None}
    values.update(fields)
    return SimpleNamespace(repo_url=repo, **values)


def _lockfile(**rows: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(dependencies=dict(rows))


def _ctx(**fields: object) -> SimpleNamespace:
    values = {
        "dry_run": False,
        "installed_packages": ["<installed>"],
        "dependency_graph": None,
        "deps_to_install": [],
        "package_hashes": {},
        "package_types": {},
        "update_plan_complete_dep_keys": set(),
        "existing_lockfile": None,
        "frozen": False,
        "no_policy": False,
        "project_root": Path("/project"),
        "apm_dir": Path("/project"),
        "scope": InstallScope.PROJECT,
        "install_mcp": False,
        "lockfile_only": False,
        "apm_package": None,
        "overwrite_preflight_refused": False,
    }
    values.update(fields)
    return SimpleNamespace(**values)


@pytest.fixture
def acquired(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, object]]:
    calls: list[tuple[object, object]] = []

    def from_installed(packages: object, graph: object) -> SimpleNamespace:
        calls.append((packages, graph))
        return SimpleNamespace(
            apm_version="9.9.9",
            dependencies={"acme/a": _locked("acme/a"), "acme/b": _locked("acme/b")},
        )

    monkeypatch.setattr(
        "apm_cli.deps.lockfile.LockFile.from_installed_packages", staticmethod(from_installed)
    )
    return calls


def test_acquired_rows_take_their_hashes_and_types(acquired: list) -> None:
    ctx = _ctx(
        package_hashes={"acme/a": "sha256:aa", "acme/z": "sha256:zz"},
        package_types={"acme/b": "claude_plugin"},
        dependency_graph="<graph>",
    )
    prospective = prospective_lockfile(ctx)
    assert acquired == [(["<installed>"], "<graph>")]
    assert prospective.apm_version == "9.9.9"
    assert list(prospective.dependencies) == ["acme/a", "acme/b"]
    assert prospective.dependencies["acme/a"].content_hash == "sha256:aa"
    assert prospective.dependencies["acme/b"].content_hash is None
    assert prospective.dependencies["acme/b"].package_type == "claude_plugin"
    assert prospective.dependencies["acme/a"].package_type is None


def test_existing_rows_survive_only_when_active_and_not_reacquired(acquired: list) -> None:
    existing = _lockfile(
        **{
            "acme/a": _locked("acme/a", version="old"),
            "acme/kept": _locked("acme/kept"),
            "acme/dropped": _locked("acme/dropped"),
        }
    )
    ctx = _ctx(existing_lockfile=existing, update_plan_complete_dep_keys={"acme/a", "acme/kept"})
    prospective = prospective_lockfile(ctx)
    assert list(prospective.dependencies) == ["acme/kept", "acme/a", "acme/b"]
    assert prospective.dependencies["acme/kept"] is existing.dependencies["acme/kept"]
    assert prospective.dependencies["acme/a"].version is None


def test_a_dry_run_builds_rows_from_the_resolved_packages(
    acquired: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[object] = []
    monkeypatch.setattr(
        "apm_cli.install.source_helpers.locked_parent_identity",
        lambda ctx, node: seen.append(ctx) or f"parent:{node}",
    )
    dep_a = SimpleNamespace(get_unique_key=lambda: "acme/a")
    dep_b = SimpleNamespace(get_unique_key=lambda: "acme/b")
    node = SimpleNamespace(depth=3, is_dev=1)
    tree = SimpleNamespace(get_node=lambda key: node if key == "acme/a" else None)
    graph = SimpleNamespace(dependency_tree=tree)
    ctx = _ctx(dry_run=True, deps_to_install=[dep_a, dep_b], dependency_graph=graph)
    prospective_lockfile(ctx)
    assert seen == [ctx, ctx]
    rows, passed_graph = acquired[0]
    assert passed_graph is graph
    assert rows == [
        (dep_a, None, 3, f"parent:{node}", True),
        (dep_b, None, 1, "parent:None", False),
    ]


def test_a_dry_run_without_a_graph_defaults_every_row(
    acquired: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "apm_cli.install.source_helpers.locked_parent_identity", lambda ctx, node: None
    )
    dep = SimpleNamespace(get_unique_key=Mock(side_effect=AssertionError))
    prospective_lockfile(_ctx(dry_run=True, deps_to_install=[dep], dependency_graph=None))
    assert acquired[0][0] == [(dep, None, 1, None, False)]


# -- the three commit points --------------------------------------------------------------------


@pytest.fixture
def hashes(monkeypatch: pytest.MonkeyPatch) -> dict[str, Mock]:
    mocks = {"installed": Mock(), "policy": Mock(), "trust": Mock(return_value="<policy>")}
    monkeypatch.setattr(
        "apm_cli.install.integrity.enforce_installed_hash_policy", mocks["installed"]
    )
    monkeypatch.setattr("apm_cli.install.integrity.enforce_policy_hashes", mocks["policy"])
    monkeypatch.setattr("apm_cli.policy.outcome_routing.resolve_trust_policy", mocks["trust"])
    # The frozen leftover refusal reads a real project (#3188); lifecycle cells cover it.
    monkeypatch.setattr(
        "apm_cli.install.local_edits.frozen_leftover_refusal", Mock(return_value=None)
    )
    return mocks


@pytest.mark.parametrize(
    "fields",
    [{"dry_run": True}, {"no_policy": True}, {"frozen": False}],
)
def test_a_committed_lockfile_is_judged_early_only_for_frozen_installs(
    hashes: dict[str, Mock], fields: dict
) -> None:
    check_before_resolve(_ctx(**{"frozen": True, **fields}), _lockfile())
    check_before_resolve(_ctx(frozen=True), None)
    hashes["trust"].assert_not_called()
    hashes["policy"].assert_not_called()


@pytest.mark.parametrize("scope", [InstallScope.PROJECT, InstallScope.USER])
def test_a_frozen_install_judges_the_committed_lockfile_before_resolution(
    hashes: dict[str, Mock], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scope: InstallScope
) -> None:
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    committed = _lockfile()
    check_before_resolve(
        _ctx(frozen=True, scope=scope, project_root=tmp_path / "p", apm_dir=tmp_path / "meta"),
        committed,
    )
    hashes["trust"].assert_called_once_with(
        (tmp_path / "apm-home") if scope is InstallScope.USER else (tmp_path / "p"),
        announce=False,
        raise_blocking_errors=False,
    )
    hashes["policy"].assert_called_once_with(
        "<policy>", committed, tmp_path / "meta" / "apm.lock.yaml"
    )


def test_a_dry_run_deploy_check_skips_content_hashes(
    hashes: dict[str, Mock], acquired: list
) -> None:
    check_before_deploy(_ctx(dry_run=True, dependency_graph=None))
    hashes["installed"].assert_not_called()


@pytest.mark.parametrize("frozen", [False, True])
def test_the_deploy_check_judges_what_will_be_committed(
    hashes: dict[str, Mock], acquired: list, frozen: bool
) -> None:
    existing = _lockfile(**{"acme/e": _locked("acme/e")})
    ctx = _ctx(frozen=frozen, existing_lockfile=existing)
    check_before_deploy(ctx)
    judged_ctx, judged = hashes["installed"].call_args.args
    assert judged_ctx is ctx
    if frozen:
        assert judged is existing
    else:
        assert list(judged.dependencies) == ["acme/a", "acme/b"]


@pytest.fixture
def prepared(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Stand in for MCP collection; the gate's own policy call stays real."""
    prepare = Mock(return_value=SimpleNamespace(dependencies=[], current_view=None))
    monkeypatch.setattr("apm_cli.install.mcp.integration.prepare_mcp_integration", prepare)
    monkeypatch.setattr("apm_cli.install.template.effective_allow_map", lambda ctx: "<allow>")
    return prepare


def _mcp_package(*servers: object, declared: tuple[str, ...] = ()) -> Mock:
    package = Mock()
    package.get_all_mcp_dependencies.return_value = servers
    package.get_apm_dependencies.return_value = [DependencyReference.parse(d) for d in declared]
    package.get_dev_apm_dependencies.return_value = []
    package.replace_rules = None
    return package


def _mcp_ctx(**fields: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "apm_modules_dir": Path("/project/apm_modules"),
        "trust_transitive_mcp": False,
        "claude_native_keys": {},
        "mcp_runtime": None,
        "target_decision": None,
        "lsp_preflight": None,
        "logger": Mock(),
    }
    values.update(fields)
    return _ctx(**values)


@pytest.mark.parametrize(
    ("fields", "checked"),
    [
        ({"install_mcp": True}, True),
        ({"install_mcp": False}, False),
        ({"install_mcp": True, "lockfile_only": True}, False),
        ({"install_mcp": True, "apm_package": None}, False),
    ],
)
def test_the_deploy_check_collects_mcp_policy_only_when_mcp_installs(
    hashes: dict[str, Mock],
    acquired: list,
    prepared: Mock,
    preflight: Mock,
    fields: dict,
    checked: bool,
) -> None:
    ctx = _mcp_ctx(**{"apm_package": _mcp_package(), **fields})
    check_before_deploy(ctx)
    assert prepared.called is checked
    assert getattr(ctx, "mcp_policy_enforced", False) is checked
    if checked:
        assert prepared.call_args.kwargs["apm_package"] is ctx.apm_package
        judged = prepared.call_args.kwargs["prospective_lock"]
        assert list(judged.dependencies) == ["acme/a", "acme/b"]
    preflight.assert_not_called()


def test_the_lockfile_check_judges_the_built_lockfile(hashes: dict[str, Mock]) -> None:
    ctx, built = _ctx(), _lockfile()
    check_before_lockfile(ctx, built)
    hashes["installed"].assert_called_once_with(ctx, built)


# -- the merged MCP policy check -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("scope", "view", "runtime", "judged"),
    [
        (InstallScope.PROJECT, True, "copilot", "x"),
        (InstallScope.USER, False, None, "c"),
    ],
)
def test_the_merged_mcp_check_collects_silently_and_enforces_once(
    prepared: Mock,
    preflight: Mock,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scope: InstallScope,
    view: bool,
    runtime: str | None,
    judged: str,
) -> None:
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    user_scope = scope is InstallScope.USER
    # Copilot loads "c" natively and Claude loads "x": the active runtime decides.
    servers = {"c": _server("c", {"copilot"}), "x": _server("x", {"claude"})}
    current_view = (
        SimpleNamespace(brought_in_by={"x": "acme/p"}, omissions={}, kept_root_names={"k"})
        if view
        else None
    )
    prepared.return_value = SimpleNamespace(
        dependencies=list(servers.values()), current_view=current_view
    )
    allow_for: list[object] = []
    monkeypatch.setattr(
        "apm_cli.install.template.effective_allow_map",
        lambda ctx: allow_for.append(ctx) or "<allow>",
    )
    decision = Mock()
    decision.runtime_targets_for_scope.return_value = ("claude",)
    package = _mcp_package("m1", "m2", declared=("acme/required",))
    logger = Mock(spec=["refusal", "policy_resolved"])
    ctx = _mcp_ctx(
        scope=scope,
        apm_package=package,
        apm_modules_dir=tmp_path / "apm_modules",
        apm_dir=tmp_path,
        trust_transitive_mcp=True,
        update_plan_complete_dep_keys={"acme/p"},
        claude_native_keys={"acme/n": frozenset({"claude"})},
        mcp_runtime=runtime,
        target_decision=decision,
        logger=logger,
        dry_run=True,
    )
    prospective = _lockfile()

    commit_gate._check_merged_mcp_policy(ctx, prospective)

    kwargs = prepared.call_args.kwargs
    assert kwargs["apm_package"] is package
    assert kwargs["mcp_deps"] == ["m1", "m2"]
    assert kwargs["apm_modules_path"] == tmp_path / "apm_modules"
    assert kwargs["lock_path"] == tmp_path / "apm.lock.yaml"
    assert kwargs["should_install"] is True
    assert kwargs["trust_transitive_mcp"] is True
    assert kwargs["active_package_keys"] == frozenset({"acme/p"})
    assert kwargs["user_scope"] is user_scope
    assert kwargs["project_root"] == Path("/project")
    assert kwargs["executable_context"] == ("<allow>", True)
    assert allow_for == [ctx]
    assert kwargs["no_policy"] is False
    assert kwargs["claude_native_keys"] == {"acme/n": frozenset({"claude"})}
    assert kwargs["prospective_lock"] is prospective
    silent = kwargs["logger"]
    assert silent.verbose is False and silent.anything("x", y=1) is None
    assert ctx.preview_mcp_dependencies == tuple(servers.values())
    # The preview keeps exactly the root servers the named install keeps (#5555).
    assert ctx.preview_mcp_kept_roots == (frozenset({"k"}) if view else frozenset())
    assert ctx.mcp_policy_enforced is True

    if runtime is None:
        decision.runtime_targets_for_scope.assert_called_once_with(user_scope=user_scope)
    else:
        decision.runtime_targets_for_scope.assert_not_called()
    enforced = preflight.call_args.kwargs
    assert enforced["mcp_deps"] == [servers[judged]]
    # require is judged against the declared set, not only what this run resolved (#5964).
    # Only require judges the APM packages here; allow, deny and pin stay at the package gate.
    assert [dep.repo_url for dep in enforced["apm_deps"].graph()] == ["acme/required"]
    assert enforced["mcp_brought_in_by"] == ({"x": "acme/p"} if view else None)
    assert enforced["project_root"] == ((tmp_path / "apm-home") if user_scope else Path("/project"))
    assert enforced["no_policy"] is False
    assert enforced["dry_run"] is True
    assert (enforced["effective_target"], enforced["effective_target_source"]) == (
        None,
        "effective target",
    )
    announced = enforced["logger"]
    assert announced.policy_resolved(source="s") is None
    assert announced.policy_disabled("r") is None
    assert announced.policy_discovery_miss("o", source="s") is None
    announced.refusal("blocked")
    logger.refusal.assert_called_once_with("blocked")
    logger.policy_resolved.assert_not_called()


def test_policy_subjects_follow_the_target_decision_for_the_scope(
    preflight: Mock, tmp_path: Path
) -> None:
    native = _server("n", {"claude"})
    plain = _server("x")
    decision = Mock()
    decision.runtime_targets_for_scope.return_value = ("claude",)
    enforce_mcp_policy(
        McpPolicySubjects([native, plain], [native, plain]),
        require_deps=lambda: [],
        brought_in_by=None,
        runtime=None,
        target_decision=decision,
        user_scope=True,
        project_root=tmp_path,
        no_policy=False,
        logger=None,
    )
    decision.runtime_targets_for_scope.assert_called_once_with(user_scope=True)
    assert preflight.call_args.kwargs["mcp_deps"] == [plain]


def test_a_context_without_a_scope_is_project_scope(
    hashes: dict[str, Mock], tmp_path: Path
) -> None:
    ctx = _ctx(frozen=True, project_root=tmp_path / "p", apm_dir=tmp_path)
    del ctx.scope
    check_before_resolve(ctx, _lockfile())
    assert hashes["trust"].call_args.args == (tmp_path / "p",)


# -- manifest.scripts: deny before resolution (#4826) ---------------------------------


@pytest.mark.parametrize("scope", [InstallScope.PROJECT, InstallScope.USER])
def test_scripts_deny_judges_the_installed_manifest_before_any_fetch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scope: InstallScope
) -> None:
    """``--root`` and ``-g`` leave no apm.yml at the deploy root; the refusal still holds."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    policy = SimpleNamespace(enforcement="block", manifest=SimpleNamespace(scripts="deny"))
    trust = Mock(return_value=policy)
    monkeypatch.setattr("apm_cli.policy.outcome_routing.resolve_trust_policy", trust)
    logger = Mock()
    ctx = _ctx(
        project_root=tmp_path / "deploy-root",
        scope=scope,
        logger=logger,
        apm_package=SimpleNamespace(scripts={"hello": "echo hi"}),
    )

    with pytest.raises(InstallFailureAlreadyRendered, match="Install blocked by org policy"):
        check_before_resolve(ctx, None)

    violation = logger.policy_violation.call_args.kwargs
    assert violation["dep_ref"] == "manifest.scripts: deny"
    assert "hello" in violation["reason"]
    assert "Remove the scripts: block from apm.yml" in violation["reason"]
    assert violation["severity"] == "block"
    expected_root = tmp_path / ("apm-home" if scope is InstallScope.USER else "deploy-root")
    assert trust.call_args.args == (expected_root,)


def test_a_manifest_without_scripts_never_looks_up_policy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    trust = Mock()
    monkeypatch.setattr("apm_cli.policy.outcome_routing.resolve_trust_policy", trust)
    check_before_resolve(_ctx(apm_package=SimpleNamespace(scripts=None)), None)
    trust.assert_not_called()


def test_user_scope_judges_require_on_the_resolved_graph(tmp_path: Path) -> None:
    """``apm install -g`` (#5991 cell k, owner level): the $APM_HOME manifest declares
    only the carrier, and its transitive required package satisfies require, as in a
    project install; without the carrier's edge it does not."""
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.policy.policy_checks import run_dependency_policy_checks
    from apm_cli.policy.schema import ApmPolicy, DependencyPolicy

    apm_home = tmp_path / "apm-home"
    apm_home.mkdir()
    (apm_home / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ndependencies:\n  apm:\n    - acme/carrier\n",
        encoding="utf-8",
    )
    manifest = APMPackage.from_apm_yml(apm_home / "apm.yml")
    policy = ApmPolicy(enforcement="block", dependencies=DependencyPolicy(require=["acme/base"]))

    def verdict(nodes: list[tuple[str, int]]) -> bool:
        tree = SimpleNamespace(
            nodes={
                name: SimpleNamespace(dependency_ref=DependencyReference.parse(name), depth=depth)
                for name, depth in nodes
            }
        )
        ctx = SimpleNamespace(
            scope=InstallScope.USER,
            apm_package=manifest,
            dependency_graph=SimpleNamespace(dependency_tree=tree),
            existing_lockfile=None,
        )
        judged = commit_gate.pipeline_require_deps(ctx)
        result = run_dependency_policy_checks(
            [], policy=policy, require_deps=judged, installing=True
        )
        return result.passed

    assert verdict([("acme/carrier", 1), ("acme/base", 2)]) is True
    assert verdict([("acme/carrier", 1)]) is False


def test_install_judges_require_in_the_breadth_first_order_audit_uses() -> None:
    """Two transitive packages one require entry identifies (same host and path, other
    port): install picks the shallower one first, as audit's lock walk does, whatever
    order the resolver listed them in (I3)."""
    deep = DependencyReference.parse("acme/base#v1.0.0")
    shallow = DependencyReference.parse("acme/base#v2.0.0")
    shallow.port = 7999
    nodes = {
        "acme/tier": SimpleNamespace(
            dependency_ref=DependencyReference.parse("acme/tier"), depth=1
        ),
        "deep": SimpleNamespace(dependency_ref=deep, depth=3),
        "shallow": SimpleNamespace(dependency_ref=shallow, depth=2),
    }
    ctx = SimpleNamespace(
        apm_package=None,
        dependency_graph=SimpleNamespace(dependency_tree=SimpleNamespace(nodes=nodes)),
        deps_to_install=[deep, shallow],
        existing_lockfile=None,
    )
    judged = commit_gate.pipeline_require_deps(ctx)
    assert [(dep.port, dep.reference) for dep in judged][1:] == [(7999, "v2.0.0"), (None, "v1.0.0")]


# -- what the deploy check previews, refuses and reports (#5787) --------------------------------


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_dry_run_previews_each_transitive_server_policy_would_block(
    prepared: Mock, preflight: Mock, dry_run: bool
) -> None:
    from apm_cli.security.trust import REASON_POLICY_TRANSITIVE

    view = SimpleNamespace(
        brought_in_by={},
        kept_root_names=(),
        omissions={
            "t2": {"reason": REASON_POLICY_TRANSITIVE},
            "t1": {"reason": REASON_POLICY_TRANSITIVE},
            "other": {"reason": "self-defined"},
        },
    )
    prepared.return_value = SimpleNamespace(dependencies=[], current_view=view)
    logger = Mock()
    ctx = _mcp_ctx(apm_package=_mcp_package(), logger=logger, dry_run=dry_run)

    commit_gate._check_merged_mcp_policy(ctx, _lockfile())

    previews = [c.args for c in logger.warning.call_args_list]
    expected = [
        (
            f"Would be blocked by policy: {name} -- transitive server not in "
            "mcp.allow (mcp.trust_transitive: false)",
        )
        for name in ("t1", "t2")
    ]
    assert previews == (expected if dry_run else [])


class _Collision(Exception):
    """The refusal a projected native MCP collision raises."""


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_real_install_refuses_native_collisions_of_the_set_it_will_write(
    hashes: dict[str, Mock],
    acquired: list,
    prepared: Mock,
    preflight: Mock,
    monkeypatch: pytest.MonkeyPatch,
    dry_run: bool,
) -> None:
    """A package the plan routes to Claude natively re-collects the merged set with that
    key, against the same prospective lockfile, and the refusal judges that set."""
    collected, recollected = [_server("c")], [_server("c"), _server("n")]
    prepared.side_effect = [
        SimpleNamespace(dependencies=collected, current_view=None),
        SimpleNamespace(dependencies=recollected, current_view=None),
    ]
    judged: list[object] = []

    def refuse(dependencies: object, **_kwargs: object) -> None:
        judged.append(list(dependencies))
        raise _Collision

    monkeypatch.setattr(
        "apm_cli.install.mcp.collision_preflight.refuse_projected_mcp_collisions", refuse
    )
    monkeypatch.setattr("apm_cli.install.lsp.integration.lsp_target_config", lambda pkg: {})
    native = SimpleNamespace(dependency_ref=DependencyReference.parse("acme/native"))
    routed = SimpleNamespace(harnesses=frozenset({"claude"}), service_withheld=frozenset())
    write_plan = [(native, SimpleNamespace(claude_native=routed), None)]
    ctx = _mcp_ctx(
        install_mcp=True,
        apm_package=_mcp_package(),
        dry_run=dry_run,
        targets=["claude", "copilot"],
        mcp_runtime="copilot",
        lsp_preflight=SimpleNamespace(runtime=None, exclude=()),
        target_decision=Mock(value="claude"),
        integrators={},
        diagnostics=None,
        force=False,
    )

    if dry_run:
        check_before_deploy(ctx, write_plan)
        assert judged == []
        return
    with pytest.raises(_Collision):
        check_before_deploy(ctx, write_plan)
    assert judged == [recollected]
    first, second = (c.kwargs for c in prepared.call_args_list)
    assert second["prospective_lock"] is first["prospective_lock"]
    assert second["claude_native_keys"] == {"acme/native": frozenset({"claude"})}


@pytest.mark.parametrize(
    ("entry", "roots"),
    [(None, ["m1", "m2"]), ("m1", ["m1"])],
    ids=["every-root-declaration", "mcp-entry-m1"],
)
def test_the_merged_mcp_check_pins_the_root_declarations_this_install_judges(
    prepared: Mock, preflight: Mock, entry: str | None, roots: list[str]
) -> None:
    """The pin rule meets the root declarations, not only the merged set (#6590);
    ``apm install --mcp NAME`` judges only the root entry it writes (#5555)."""
    ctx = _mcp_ctx(
        apm_package=_mcp_package(_server("m1"), _server("m2")),
        mcp_entry=None if entry is None else SimpleNamespace(dependency=_server(entry)),
    )

    commit_gate._check_merged_mcp_policy(ctx, _lockfile())

    judged = preflight.call_args.kwargs["mcp_deps"]
    assert [server.name for server in pin_roots(judged)] == roots


@pytest.mark.parametrize("refused", [False, True], ids=["judged", "overwrite-refusal-wins"])
def test_frozen_leftovers_are_judged_unless_the_overwrite_preflight_refused(
    hashes: dict[str, Mock], acquired: list, monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    """A frozen install over receipted leftovers refuses on them after every preflight
    (#3188), unless the overwrite preflight already refused: that more specific
    refusal is the one integrate stops on."""
    seen: list[object] = []
    leftovers = RuntimeError("--frozen: leftovers")
    monkeypatch.setattr(
        "apm_cli.install.local_edits.frozen_leftover_refusal",
        lambda ctx: seen.append(ctx) or leftovers,
    )
    ctx = _ctx(overwrite_preflight_refused=refused)

    if refused:
        check_before_deploy(ctx)
    else:
        with pytest.raises(RuntimeError) as raised:
            check_before_deploy(ctx)
        assert raised.value is leftovers
    assert seen == ([] if refused else [ctx])


@pytest.mark.parametrize(
    ("fields", "judged"),
    [({}, True), ({"dry_run": True}, False), ({"force": True}, False)],
)
def test_only_a_real_unforced_install_judges_its_write_plan_for_unproven_overwrites(
    hashes: dict[str, Mock], acquired: list, tmp_path: Path, fields: dict, judged: bool
) -> None:
    """With every gated directory empty no planned write can replace a file: the
    verdict is "not refused". A dry run or ``--force`` never judges the plan."""
    plan = SimpleNamespace(target_selection=SimpleNamespace(targets=[]))
    ctx = _ctx(
        **{
            "project_root": tmp_path,
            "integrators": {"skill": SimpleNamespace(_materialization_session=object())},
            "diagnostics": Mock(),
            "force": False,
            "overwrite_preflight_refused": None,
            **fields,
        }
    )
    check_before_deploy(ctx, [(SimpleNamespace(), plan, None)])
    assert ctx.overwrite_preflight_refused is (False if judged else None)
    ctx.diagnostics.error.assert_not_called()


def test_the_deploy_check_reports_manifest_scripts_policy_as_a_warning(
    hashes: dict[str, Mock], acquired: list
) -> None:
    policy = SimpleNamespace(
        enforcement="warn",
        manifest=SimpleNamespace(scripts="deny"),
        unmanaged_files=SimpleNamespace(effective_action="ignore"),
    )
    logger = Mock()
    ctx = _ctx(
        logger=logger,
        apm_package=SimpleNamespace(scripts={"hello": "echo hi"}),
        policy_enforcement_active=True,
        policy_fetch=SimpleNamespace(policy=policy, source="org:acme/.github"),
    )

    check_before_deploy(ctx)

    violation = logger.policy_violation.call_args.kwargs
    assert violation["dep_ref"] == "manifest.scripts: deny"
    assert "hello" in violation["reason"]
    assert (violation["severity"], violation["source"]) == ("warn", "org:acme/.github")
