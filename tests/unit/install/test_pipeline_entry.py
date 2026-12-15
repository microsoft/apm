"""install-entry-routing owner: preview recording, preview entry and pipeline options (#4121)."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import Mock

import click
import pytest

from apm_cli.install.errors import (
    AuthenticationError,
    FrozenInstallError,
    InstallFailureAlreadyRendered,
    PolicyViolationError,
    PreviewIncomplete,
)
from apm_cli.install.insecure_policy import InsecureDependencyPolicyError
from apm_cli.install.pipeline_entry import (
    PipelinePreview,
    declared_policy_subjects,
    install_pipeline_options,
    pipeline_preview,
    record_preview_resolution,
    verified_marketplace_sources,
)
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-entry-routing")]


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(preview_errors=[], preview_declaration_errors=[])


def _graph(*, resolution=(), unavailable=(), declaration=(), circular=()) -> SimpleNamespace:
    return SimpleNamespace(
        resolution_errors=list(resolution),
        dependency_tree=SimpleNamespace(unavailable_subtrees=list(unavailable)),
        declaration_errors=list(declaration),
        circular_dependencies=list(circular),
    )


def test_clean_graph_records_nothing_and_continues() -> None:
    ctx = _ctx()
    record_preview_resolution(ctx, _graph())
    assert (ctx.preview_errors, ctx.preview_declaration_errors) == ([], [])


def test_unavailable_subtrees_and_declaration_errors_are_recorded_without_stopping() -> None:
    ctx = _ctx()
    record_preview_resolution(ctx, _graph(unavailable=["acme/gone"], declaration=["bad key"]))
    assert ctx.preview_errors == ["acme/gone"]
    assert ctx.preview_declaration_errors == ["bad key"]


def test_resolution_errors_are_recorded_then_stop_the_preview() -> None:
    ctx = _ctx()
    with pytest.raises(PreviewIncomplete):
        record_preview_resolution(ctx, _graph(resolution=["no tag v9"], unavailable=["acme/x"]))
    assert ctx.preview_errors == ["no tag v9", "acme/x"]


def test_circular_dependencies_add_one_error_and_stop_the_preview() -> None:
    ctx = _ctx()
    with pytest.raises(PreviewIncomplete):
        record_preview_resolution(ctx, _graph(circular=[("a", "b")]))
    assert ctx.preview_errors == ["Circular dependencies prevent a complete install preview"]


@pytest.mark.parametrize(
    "error",
    [
        AuthenticationError("auth"),
        FrozenInstallError("frozen"),
        InsecureDependencyPolicyError("insecure"),
        InstallFailureAlreadyRendered(),
        PolicyViolationError("policy"),
        click.UsageError("usage"),
    ],
)
def test_refusals_propagate_out_of_the_preview(error: BaseException) -> None:
    def run() -> None:
        raise error

    with pytest.raises(type(error)):
        pipeline_preview(run, Mock())


def test_an_unreachable_source_becomes_an_incomplete_preview() -> None:
    logger = Mock()

    def run() -> None:
        raise OSError("host unreachable")

    preview = pipeline_preview(run, logger)

    assert preview == PipelinePreview(
        dependencies=(),
        resolved_dependencies=(),
        mcp_dependencies=None,
        errors=("host unreachable",),
    )
    logger.verbose_detail.assert_called_once_with("Dry-run resolution stopped: host unreachable")


def test_an_empty_error_message_falls_back_to_the_exception_type() -> None:
    def run() -> None:
        raise RuntimeError()

    preview = pipeline_preview(run, Mock())

    assert preview is not None and preview.errors == ("RuntimeError",)


def test_the_pipeline_preview_is_returned_and_anything_else_is_none() -> None:
    built = PipelinePreview(dependencies=(), resolved_dependencies=(), mcp_dependencies=())
    assert pipeline_preview(lambda: SimpleNamespace(preview=built), Mock()) is built
    assert pipeline_preview(lambda: SimpleNamespace(preview="text"), Mock()) is None
    assert pipeline_preview(lambda: object(), Mock()) is None


@pytest.mark.parametrize("previous", [None, "/tmp/kept-state"])
def test_tools_keep_their_state_in_a_throwaway_dir_during_the_preview(
    monkeypatch: pytest.MonkeyPatch, previous: str | None
) -> None:
    if previous is None:
        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_STATE_HOME", previous)
    seen: list[str | None] = []

    def run() -> None:
        seen.append(os.environ.get("XDG_STATE_HOME"))

    pipeline_preview(run, Mock())

    assert seen[0] not in (None, previous)
    assert "apm-preview-state-" in str(seen[0])
    assert not os.path.exists(str(seen[0]))
    assert os.environ.get("XDG_STATE_HOME") == previous


def _install_ctx(**overrides: object) -> SimpleNamespace:
    values = {
        name: f"<{name}>"
        for name in (
            "force",
            "parallel_downloads",
            "scope",
            "auth_resolver",
            "target",
            "runtime",
            "allow_insecure",
            "allow_insecure_hosts",
            "packages",
            "protocol_pref",
            "allow_protocol_fallback",
            "no_policy",
            "audit_override",
            "legacy_skill_paths",
            "trust_transitive_mcp",
            "plan_callback",
            "skill_subset",
            "skill_subset_from_cli",
            "refresh",
            "trust_bin",
            "transaction",
        )
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_pipeline_options_pass_every_install_choice_through() -> None:
    logger, lsp = object(), object()
    outcome = SimpleNamespace(marketplace_provenance="<provenance>")

    options = install_pipeline_options(
        _install_ctx(), outcome, logger=logger, install_mcp=True, lsp_preflight=lsp
    )

    assert options == {
        "post_install_after_services": True,
        "force": "<force>",
        "parallel_downloads": "<parallel_downloads>",
        "logger": logger,
        "scope": "<scope>",
        "auth_resolver": "<auth_resolver>",
        "target": "<target>",
        "allow_insecure": "<allow_insecure>",
        "allow_insecure_hosts": "<allow_insecure_hosts>",
        "marketplace_provenance": "<provenance>",
        "protocol_pref": "<protocol_pref>",
        "allow_protocol_fallback": "<allow_protocol_fallback>",
        "no_policy": "<no_policy>",
        "audit_override": "<audit_override>",
        "legacy_skill_paths": "<legacy_skill_paths>",
        "trust_transitive_mcp": "<trust_transitive_mcp>",
        "install_mcp": True,
        "mcp_runtime": "<runtime>",
        "plan_callback": "<plan_callback>",
        "skill_subset": "<skill_subset>",
        "skill_subset_from_cli": "<skill_subset_from_cli>",
        "refresh": "<refresh>",
        "trust_bin": "<trust_bin>",
        "transaction": "<transaction>",
        "lsp_preflight": lsp,
        "named_install": False,
    }


@pytest.mark.parametrize(("only_packages", "named"), [(None, False), ([], False), (["a"], True)])
def test_pipeline_named_install_follows_the_named_packages(
    only_packages: list[str] | None, named: bool
) -> None:
    """#5555: preview and install narrow MCP exactly when packages are named."""
    options = install_pipeline_options(
        _install_ctx(only_packages=only_packages),
        None,
        logger=None,
        install_mcp=True,
        lsp_preflight=None,
    )
    assert options["named_install"] is named


def test_pipeline_target_falls_back_to_the_runtime() -> None:
    options = install_pipeline_options(
        _install_ctx(target=None), None, logger=None, install_mcp=False, lsp_preflight=None
    )
    assert options["target"] == "<runtime>"
    assert options["install_mcp"] is False


@pytest.mark.parametrize(
    ("packages", "outcome"),
    [((), SimpleNamespace(marketplace_provenance="<p>")), (("acme/x",), None)],
)
def test_marketplace_provenance_needs_requested_packages_and_an_outcome(
    packages: tuple[str, ...], outcome: object
) -> None:
    options = install_pipeline_options(
        _install_ctx(packages=packages), outcome, logger=None, install_mcp=True, lsp_preflight=None
    )
    assert options["marketplace_provenance"] is None


def _resolution(provenance: dict, *refs: str, lock_rows: dict | None = None) -> SimpleNamespace:
    """A resolve-phase context: resolved roots, fresh provenance and lock rows."""
    rows = {
        key: SimpleNamespace(discovered_via=via, marketplace_plugin_name=plugin)
        for key, (via, plugin) in (lock_rows or {}).items()
    }
    return SimpleNamespace(
        dependency_graph=None,
        deps_to_install=[DependencyReference.parse(ref) for ref in refs],
        existing_lockfile=SimpleNamespace(dependencies=rows),
        marketplace_provenance={
            key: {"discovered_via": via, "marketplace_plugin_name": plugin}
            for key, (via, plugin) in provenance.items()
        },
    )


def test_a_marketplace_declaration_is_judged_as_its_verified_source(tmp_path) -> None:
    """#6321: the no-change policy pass judges the source install judges."""
    ctx = _resolution(
        {"git.example.invalid/acme/skills/packages/review": ("acme", "review")},
        "git.example.invalid/acme/skills/packages/review#review-v1.0.0",
        "git.example.invalid/acme/raw",
        lock_rows={"git.example.invalid/acme/raw": ("acme", "raw")},
    )
    review = DependencyReference.parse_from_dict({"name": "review", "marketplace": "acme"})
    raw = DependencyReference.parse_from_dict({"name": "raw", "marketplace": "acme"})
    plain = DependencyReference.parse("git.example.invalid/acme/plain")

    subjects = declared_policy_subjects(
        tmp_path, [review, raw, plain], verified_marketplace_sources(ctx)
    )

    assert [dep.get_unique_key() for dep in subjects.sources] == [
        "git.example.invalid/acme/skills/packages/review",
        "git.example.invalid/acme/raw",
        "git.example.invalid/acme/plain",
    ]
    # The authored declarations stay the subjects of every other check.
    assert list(subjects.deps) == [review, raw, plain]


def test_an_unproven_marketplace_declaration_keeps_its_declared_identity(tmp_path) -> None:
    """A label two resolved sources share, or none resolved, proves no source."""
    ctx = _resolution(
        {
            "git.example.invalid/acme/one": ("acme", "review"),
            "git.example.invalid/acme/two": ("acme", "review"),
            "git.example.invalid/acme/gone": ("acme", "gone"),
        },
        "git.example.invalid/acme/one",
        "git.example.invalid/acme/two",
    )
    declared = [
        DependencyReference.parse_from_dict({"name": "review", "marketplace": "acme"}),
        DependencyReference.parse_from_dict({"name": "gone", "marketplace": "acme"}),
    ]

    assert verified_marketplace_sources(ctx) == {}
    subjects = declared_policy_subjects(tmp_path, declared, verified_marketplace_sources(ctx))
    assert list(subjects.deps) == declared
    assert subjects.sources is None


@pytest.mark.parametrize(
    ("version", "tag"),
    [(">=1.0.0", "review-v2.0.0"), ("^1.0.0", "release/review/1.0.0")],
    ids=["unbounded-declaration-to-tag", "bounded-declaration-to-custom-tag"],
)
def test_pin_policy_judges_the_authored_marketplace_constraint(
    tmp_path, version: str, tag: str
) -> None:
    """The verified source feeds allow/deny only; the pin verdict is the
    authored declaration's, unchanged by the substitution."""
    from apm_cli.policy.install_preflight import _full_dependency_checks
    from apm_cli.policy.parser import load_policy

    source = "git.example.invalid/acme/skills/packages/review"
    ctx = _resolution({source: ("acme", "review")}, f"{source}#{tag}")
    declared = [
        DependencyReference.parse_from_dict(
            {"name": "review", "marketplace": "acme", "version": version}
        )
    ]
    policy, _ = load_policy(
        "name: p\nversion: '1'\nenforcement: warn\n"
        "dependencies:\n  allow: ['git.example.invalid/acme/**']\n"
        "  require_pinned_constraint: true\n"
    )

    def verdicts(sources) -> dict[str, bool]:
        subjects = declared_policy_subjects(tmp_path, declared, sources)
        result = _full_dependency_checks(
            list(subjects.deps), policy, bundled_deps=(), source_deps=subjects.sources
        )
        return {check.name: check.passed for check in result.checks}

    verified = verdicts(verified_marketplace_sources(ctx))
    authored = verdicts({})
    assert verified["dependency-allowlist"] is True
    assert authored["dependency-allowlist"] is False
    assert verified["dependency-pinned-constraint"] == authored["dependency-pinned-constraint"]
