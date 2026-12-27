"""Frozen mutation-break matrix for every canonical architecture-owner guard.

`.apm/architecture/owners/*.json` names the durable decisions that have exactly
one canonical owner, and each owner lists the guard IDs that defend it.  The
runner already proves the registry and the rule catalog agree *by name* and that
every guard executes exactly once per run.  Names prove nothing about teeth: a
rule whose body was gutted still registers its guard ID and still runs.

This file supplies the missing half of that contract.  For each registered owner
guard it pins one minimal, meaningful source mutation -- a surgical edit that
kills a load-bearing sub-condition of the owning decision -- and asserts the one
rule that owns that guard reports a real `Violation`.
Coverage is a set equality against the live registry, so a new owner guard that
lands without a mutation case fails here instead of shipping a toothless rule.

Design notes:

* Mutations are applied through `run_selected_rules(..., source_overrides=...)`,
  which swaps the text a rule sees in memory.  Nothing is copied, nothing is
  written, and no CLI filter is involved.
* Exactly one rule executes per case, so an unrelated startup problem cannot be
  mistaken for teeth: the assertion is a `Violation` carrying that rule's ID,
  never a bare non-zero exit code.
* Every run in this module shares one session-scoped linter cache
  (`linter_session`): the tree is walked and each file content parsed once,
  and each case's override is applied on top.
* Mutations must stay surgical.  A syntax error, an unreadable file, or a
  deleted module would trip almost any rule for the wrong reason, so
  `test_owner_guard_mutation_is_surgical_and_meaningful` rejects those shapes
  before the linter ever runs.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest

from scripts.architecture_linter.checks.contracts_lockfile_regular_read import _READ_ROUTES
from scripts.architecture_linter.diagnostics import render_violations_and_failures
from scripts.architecture_linter.inventory import build_inventory
from scripts.architecture_linter.models import Rule
from scripts.architecture_linter.registry import load_registry
from scripts.architecture_linter.runner import registered_rules, run_selected_rules
from scripts.architecture_linter.session_cache import LinterSession, linter_session
from tests.utils.xdist_shared import shared_per_key, sources_digest

pytestmark = [
    pytest.mark.component,
]

ROOT = Path(__file__).resolve().parents[2]
OWNERS_DIR = ROOT / ".apm/architecture/owners"
ARCHITECTURE_SOURCE_ROOTS = ("src/apm_cli", "scripts/architecture_linter", ".apm/architecture")


@pytest.fixture(scope="module", autouse=True)
def _shared_linter_session() -> Iterator[LinterSession]:
    """Share one inventory and one parse per file content across this module (#4119)."""
    with linter_session() as session:
        yield session


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/utils/archive.py",
            "stream = _BoundedStream(compressed, cap)",
            "stream = compressed",
            id="tar-stream-unbounded",
        ),
        pytest.param(
            "src/apm_cli/deps/registry/extractor.py",
            "open_tar_gz(fileobj=io.BytesIO(data), error_type=UnsafeTarballError)",
            'tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")',
            id="registry-tar-opened-raw",
        ),
        pytest.param(
            "src/apm_cli/deps/registry/extractor.py",
            "    safe_extract_tar(tar, dest_root, error_type=UnsafeTarballError, materialize_links=True)",
            "    tar.extractall(dest_root)",
            id="registry-tar-extractall",
        ),
        pytest.param(
            "src/apm_cli/utils/archive.py",
            "                plan.append((target, write.dest, opener, mode))\n",
            "                os.symlink(write.source, target)\n",
            id="archive-link-written-as-an-os-link",
        ),
        pytest.param(
            "src/apm_cli/utils/archive.py",
            "                if declared > max_bytes:\n",
            "                if False:\n",
            id="archive-link-copies-skip-the-size-cap",
        ),
        pytest.param(
            "src/apm_cli/utils/archive.py",
            "            plans = plan_member_links(\n",
            "            plans = _own_link_plans(\n",
            id="archive-links-bypass-the-git-resolver",
        ),
        pytest.param(
            "src/apm_cli/utils/archive.py",
            "            claims.check(name, is_dir=False, error_type=error_type)\n",
            "            pass\n",
            id="archive-link-inputs-skip-the-member-claims",
        ),
        pytest.param(
            "src/apm_cli/deps/download_strategies.py",
            "return read_zip_member(zf, entry, error_type=ArchiveError)",
            "return archive_handle.open(entry).read()",
            id="renamed-zip-member-read",
        ),
        pytest.param(
            "src/apm_cli/bundle/packer.py",
            "from ..utils.archive import (",
            'import zipfile\n_SIDE = zipfile.ZipFile("side.zip")\nfrom ..utils.archive import (',
            id="unlisted-archive-opener",
        ),
        pytest.param(
            "src/apm_cli/utils/archive.py",
            "    problem = portable_name_problem(member_name)\n",
            "    problem = None\n",
            id="extract-skips-the-portable-name-check",
        ),
        pytest.param(
            "src/apm_cli/bundle/unpacker.py",
            "            or portable_name_problem(rel_path) is not None\n",
            "",
            id="unpack-skips-the-portable-name-check",
        ),
        pytest.param(
            "src/apm_cli/bundle/unpacker.py",
            "                    if portable_name_problem(name) is not None:\n",
            "                    if False:\n",
            id="unpack-skips-nested-names",
        ),
    ],
)
def test_archive_member_reads_cannot_bypass_the_limits_owner(
    path: str, original: str, replacement: str
) -> None:
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "transport-platform-archive-extraction-limits"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/deps/download_strategies.py",
            "        configured = configured_github_host()\n",
            '        configured = os.getenv("GITHUB_HOST", "").lower()\n',
            id="github-host-getenv",
        ),
        pytest.param(
            "src/apm_cli/deps/clone_engine.py",
            "            configured_github_host=configured_github_host(),\n",
            '            configured_github_host=os.environ["GITHUB_HOST"],\n',
            id="github-host-environ-index",
        ),
        pytest.param(
            "src/apm_cli/core/auth.py",
            '            and (host_info.host or "").lower() != strict_credential_host()\n',
            '            and (host_info.host or "").lower()\n'
            '            != (strict_credential_host() if "GITHUB_HOST" in os.environ else "")\n',
            id="github-host-membership",
        ),
        pytest.param(
            "src/apm_cli/commands/self_update.py",
            '        return configured_github_url(default="")\n',
            '        return os.environ.get("GITHUB_URL", "").rstrip("/")\n',
            id="github-url-raw-read",
        ),
    ],
)
def test_github_host_env_reads_cannot_bypass_the_owner(
    path: str, original: str, replacement: str
) -> None:
    """Every read form of GITHUB_HOST / GITHUB_URL outside its owner is refused (#5585)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "transport-platform-github-host-env-owner"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/install/drift.py",
            "deployment_modules_dir, deployment_frame = replay_deployment_frame(",
            "deployment_modules_dir, deployment_frame = private_deployment_frame(",
            id="replay-call",
        ),
        pytest.param(
            "src/apm_cli/install/audit_target_roots.py",
            "        live = get_deploy_root(scope)\n"
            "        return get_modules_dir(scope), deployment_frame(scratch_root, live, targets)",
            "        live = scratch_root\n"
            '        return scratch_root / ".apm" / APM_MODULES_DIR, '
            "deployment_frame(scratch_root, live, targets)",
            id="user-scope-live-frame",
        ),
        pytest.param(
            "src/apm_cli/install/drift.py",
            "package_info.deployment_frame = deployment_frame",
            "package_info.deployment_frame = None",
            id="replay-live-link-frame",
        ),
        pytest.param(
            "src/apm_cli/compilation/link_resolver.py",
            "return _to_live(ctx.deployment_frame, target_location) or target_location",
            "return target_location",
            id="resolver-live-link-frame",
        ),
        pytest.param(
            "src/apm_cli/install/drift.py",
            "replay_path=install_path,",
            "replay_path=package_info.deployment_package_root,",
            id="native-replay-image",
        ),
        pytest.param(
            "src/apm_cli/install/drift.py",
            "lock.dependencies[_SELF_KEY] = lock.project_self_entry()",
            'lock.dependencies[_SELF_KEY] = LockedDependency(repo_url="<self>", local_path=".")',
            id="replay-inline-self-entry",
        ),
        pytest.param(
            "src/apm_cli/install/drift.py",
            "else _project_has_root_primitives(project_root)",
            'else (project_root / ".apm").is_dir()',
            id="replay-root-predicate",
        ),
        pytest.param(
            "src/apm_cli/install/drift.py",
            "_root_holds_only_hook_primitives(self_source_root)",
            "_project_has_root_primitives(self_source_root)",
            id="replay-user-root-predicate",
        ),
        pytest.param(
            "src/apm_cli/deps/lockfile.py",
            "lock.dependencies[_SELF_KEY] = lock.project_self_entry()",
            'lock.dependencies[_SELF_KEY] = LockedDependency(repo_url="<self>", local_path=".")',
            id="load-inline-self-entry",
        ),
        pytest.param(
            "src/apm_cli/install/drift_records.py",
            "        served = served_outputs(\n",
            "        served = _served_without_owner(\n",
            id="records-serve-without-owner",
        ),
        pytest.param(
            "src/apm_cli/install/drift_records.py",
            "        not is_external_url(match.group(2))\n",
            '        not match.group(2).startswith("http")\n',
            id="records-link-rule-without-owner",
        ),
        pytest.param(
            "src/apm_cli/install/drift.py",
            "effective_dependency_selection(package_info.dependency_ref)\n",
            "effective_dependency_selection(package_info.dependency_ref, ctx)\n",
            id="replay-selection-takes-the-cli-overlay",
        ),
        pytest.param(
            "src/apm_cli/install/drift.py",
            "effective_dependency_selection(package_info.dependency_ref)\n",
            "effective_dependency_selection(package_info)\n",
            id="replay-selection-without-the-locked-ref",
        ),
    ],
)
def test_audit_replay_scope_projection_cannot_bypass_owner(
    path: str, original: str, replacement: str
) -> None:
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "install-deployment-audit-replay"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("rule", "path", "original", "replacement"),
    [
        pytest.param(
            "install-deployment-lsp-lifecycle",
            "src/apm_cli/install/lsp/integration.py",
            "        recorded_targets=recorded_lsp_targets(lockfile),\n",
            "        recorded_targets=(),\n",
            id="uninstall-reselects-lsp-targets",
        ),
        pytest.param(
            "registry_delegation.audit_target_selection",
            "src/apm_cli/install/lsp/integration.py",
            "def recorded_lsp_targets(",
            "def resolve_deployment_target_decision(**kwargs): return None\n\n\n"
            "def recorded_lsp_targets(",
            id="second-deployment-target-owner",
        ),
    ],
)
def test_uninstall_lsp_target_selection_cannot_bypass_owner(
    rule: str, path: str, original: str, replacement: str
) -> None:
    """Uninstall keeps survivors on the recorded LSP targets through one owner (#4059)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "        if has_all_dot_component(rel_path):\n",
            '        if ".." in rel_path:\n',
            id="deploy-path-raw-substring",
        ),
        pytest.param(
            "src/apm_cli/integration/cleanup.py",
            "            if has_all_dot_component(stale_path, min_dots=2):\n",
            '            if ".." in stale_path:\n',
            id="cowork-raw-substring",
        ),
        pytest.param(
            "src/apm_cli/integration/cleanup.py",
            "            if has_all_dot_component(stale_path, min_dots=2):\n",
            "            if has_all_dot_component(stale_path):\n",
            id="cowork-drops-min-dots",
        ),
    ],
)
def test_all_dot_component_gates_cannot_bypass_the_shared_predicate(
    path: str, original: str, replacement: str
) -> None:
    """Deploy and Cowork cleanup gates refuse all-dot components through one predicate (#5889)."""
    rule = "install-deployment-base-integrator"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(
        item.rule_id == rule and "has_all_dot_component" in item.message
        for item in report.violations
    ), report.violations


def test_install_target_selection_guard_catches_the_projection_site_alone(capsys) -> None:
    """G2: the pipeline's second target-decision site is guarded on its own; the matrix
    case drops only the first."""
    path = "src/apm_cli/install/pipeline.py"
    lead = "        from apm_cli.models.apm_package import package_target_selection\n\n"
    old = lead + "        target_decision = resolve_effective_target_decision(\n"
    new = lead + "        target_decision = _resolve_effective_target_decision_REMOVED(\n"
    source = _source(path)
    assert source.count(old) == 1
    rule = "registry_delegation.install_target_selection"
    report = run_selected_rules(ROOT, (rule,), source_overrides={path: source.replace(old, new)})
    assert report.failures == ()
    print(render_violations_and_failures(report.violations, report.failures))  # as the CLI does
    printed = capsys.readouterr().out.splitlines()
    assert printed == [
        f"{path}:1:1: {rule} [legacy AC1] install pipeline must resolve the shared EffectiveTargetDecision "
        "at both sites"
    ]


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param("    write_text_lf(target, text)\n", id="non-atomic-write"),
        pytest.param(
            "    atomic_write_text(target, text)\n    atomic_write_text(target, text)\n",
            id="second-publish",
        ),
    ],
)
def test_manifest_rewrite_cannot_drop_the_atomic_publish(replacement: str) -> None:
    """dump_yaml_roundtrip publishes apm.yml through exactly one atomic write (#5699)."""
    rule = "contracts-tooling-project-yaml-write-delegation"
    path = "src/apm_cli/utils/yaml_io.py"
    original = "    atomic_write_text(target, text, new_file_mode=umask_file_mode(target))\n"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/install/drift.py",
            "skill_subset=selection.skill_subset,",
            "skill_subset=package_info.dependency_ref.skill_subset,",
            id="replay-local-skill-subset",
        ),
        pytest.param(
            "src/apm_cli/install/template.py",
            "dep_target_subset=selection.target_subset,\n        ctx=ctx,\n"
            "        allow_executables=effective_allow_map(ctx),\n"
            "        trust_bin=ctx.trust_bin,",
            "dep_target_subset=dependency.target_subset,\n        ctx=ctx,\n"
            "        allow_executables=effective_allow_map(ctx),\n"
            "        trust_bin=ctx.trust_bin,",
            id="preflight-local-target-subset",
        ),
        pytest.param(
            "src/apm_cli/install/services.py",
            "skill_subset=effective_dependency_selection(None, ctx).skill_subset,",
            "skill_subset=None,",
            id="local-content-unallowlisted-none",
        ),
        pytest.param(
            "src/apm_cli/install/deployment_plan.py",
            "    skill_subset: tuple | None,\n",
            "    skill_subset: tuple | None = None,\n",
            id="optional-skill-subset",
        ),
        pytest.param(
            "src/apm_cli/commands/uninstall/engine.py",
            "            effective_dependency_selection(dep_ref).target_subset,\n",
            "            dep_ref.target_subset,\n",
            id="uninstall-local-target-subset",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_integrator.py",
            "                effective_dependency_selection(dep_ref).target_subset,\n",
            "                dep_ref.target_subset,\n",
            id="hook-reconcile-local-target-subset",
        ),
        pytest.param(
            "src/apm_cli/install/phases/lockfile.py",
            "effective_dependency_selection(locked_dep, self.ctx).skill_subset",
            "effective_deploy_skill_subset(False, self.ctx.skill_subset, None)",
            id="lockfile-records-outside-owner",
        ),
        pytest.param(
            "src/apm_cli/install/drift.py",
            "    from apm_cli.install.services import IntegratorBundle, integrate_package_primitives\n",
            "    from apm_cli.install.services import IntegratorBundle\n"
            "    from apm_cli.install.services import integrate_package_primitives as _deploy\n"
            "    integrate_package_primitives = None\n"
            "    _deploy(skill_subset=package_info.dependency_ref.skill_subset)\n",
            id="aliased-deploy-call",
        ),
        pytest.param(
            "src/apm_cli/install/template.py",
            "install_skill_winners(ctx, prepared, plans, pairings, subsets)",
            "None",
            id="skip-skill-decision",
        ),
        pytest.param(
            "src/apm_cli/install/phases/integrate.py",
            "integration_order(ctx, ctx.deps_to_install)",
            "list(ctx.deps_to_install)",
            id="skip-same-name-integration-order",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "winner = claim(scope, target_path, gate.owner)",
            "winner = gate.owner",
            id="skip-same-name-claim",
        ),
        pytest.param(
            "src/apm_cli/integration/skill_integrator.py",
            "source_paths=won.children,\n                # A shadowed skill still satisfies its"
            " parent's selection.\n                available_names=frozenset(selection.children),"
            "\n                diagnostics=",
            "source_paths=selection.children,\n                # A shadowed skill still satisfies"
            " its parent's selection.\n                available_names=frozenset(selection.children),"
            "\n                diagnostics=",
            id="use-unfiltered-children",
        ),
    ],
)
def test_deploy_selection_cannot_bypass_owner(path: str, original: str, replacement: str) -> None:
    """Deploy calls take skill and target selection from one owner (#3760)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "install-deployment-effective-selection"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


def test_a_multiline_required_marker_read_is_caught() -> None:
    """A marker read split across lines, beside a kept owner call, never escapes (#6685)."""
    path = "src/apm_cli/mcp_env_reference.py"
    source = (ROOT / path).read_text(encoding="utf-8")
    original = "and registry_field_is_required(data)\n"
    assert source.count(original) == 1
    mutated = source.replace(
        original,
        'and data.get(\n                        "isRequired", True\n                    ) is not False\n',
    )
    rule = "mutation_writes.mcp_required_marker"
    report = run_selected_rules(ROOT, (rule,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(item.rule_id == rule and item.path == path for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original"),
    [
        pytest.param(
            "src/apm_cli/deps/lockfile_write_authority.py",
            "    # Before the journals are marked: a dropped SIGTERM interrupt stops here (#6457).\n"
            "    raise_if_terminated()\n",
            id="lockfile-entry",
        ),
        pytest.param(
            "src/apm_cli/deps/lockfile_write_authority.py",
            "    # The marks and rendering ran; nothing is published yet: a SIGTERM dropped "
            "there stops here.\n    raise_if_terminated()\n",
            id="lockfile-before-publication",
        ),
        pytest.param(
            "src/apm_cli/deps/lockfile_write_authority.py",
            "            # Published, not yet durable: a SIGTERM dropped while publishing puts it "
            "all back.\n            raise_if_terminated()\n",
            id="lockfile-after-publication",
        ),
        pytest.param(
            "src/apm_cli/install/diff_apply.py",
            "            raise_if_terminated()  # a dropped SIGTERM restores the apply (#6457)\n",
            id="fast-apply-before-settle",
        ),
        pytest.param(
            "src/apm_cli/install/pipeline.py",
            "    raise_if_terminated()\n",
            id="phase-boundary",
        ),
        pytest.param(
            "src/apm_cli/install/transaction.py",
            "                    if self._deploy_journal is not None:  # nothing durable yet "
            "(#6457)\n                        raise_if_terminated()\n",
            id="frozen-commit-before-settle",
        ),
    ],
)
def test_every_sigterm_safe_point_is_guarded(path: str, original: str) -> None:
    """Dropping any install SIGTERM safe point fails the termination guard (#6457)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "registry_delegation.sigterm_termination_request"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, "")}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule and item.path == path for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/security/audit_report.py",
            '"schema_version": JSON_SCHEMA_VERSION,',
            '"schema_version": 1,',
            id="audit-report-hardcodes-the-version",
        ),
        pytest.param(
            "src/apm_cli/commands/policy.py",
            "json.dumps(with_schema_version(report), indent=2, sort_keys=True)",
            'json.dumps({"schema_version": 1, **report}, indent=2, sort_keys=True)',
            id="policy-status-hardcodes-the-version",
        ),
        pytest.param(
            "src/apm_cli/commands/pack.py",
            "from ..utils.json_output import with_schema_version\n",
            "with_schema_version = dict\n",
            id="pack-drops-the-owner",
        ),
    ],
)
def test_json_schema_version_cannot_bypass_its_owner(
    path: str, original: str, replacement: str
) -> None:
    """JSON object emitters take schema_version from utils/json_output.py (#6310)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "registry_delegation.output_diagnostics"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule and item.path == path for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/models/dependency/identity.py",
            "    if port:\n",
            "    if False:\n",
            id="builder-drops-port",
        ),
        pytest.param(
            "src/apm_cli/models/dependency/reference.py",
            "            host=self.host,\n            port=self.port,\n"
            '            source="local" if self.is_local else self.source,\n',
            "            host=self.host,\n"
            '            source="local" if self.is_local else self.source,\n',
            id="reference-drops-port",
        ),
        pytest.param(
            "src/apm_cli/deps/lockfile.py",
            "            host=self.host,\n            port=self.port,\n"
            "            source=self.source,\n",
            "            host=self.host,\n            source=self.source,\n",
            id="lockfile-drops-port",
        ),
        pytest.param(
            "src/apm_cli/security/executables.py",
            "canonical = build_port_blind_dependency_key(reference)",
            "canonical = reference.get_unique_key()",
            id="deny-keeps-port",
        ),
        pytest.param(
            "src/apm_cli/models/dependency/identity.py",
            "return replace(dependency, port=None).get_unique_key()",
            "return dependency.get_unique_key()",
            id="port-blind-key-keeps-port",
        ),
    ],
)
def test_dependency_unique_key_cannot_drop_the_port(
    path: str, original: str, replacement: str
) -> None:
    """Both identity models key a non-default port through one builder (#3927)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "contracts-tooling-dependency-identity"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


def test_identity_case_cannot_consult_github_host() -> None:
    """#5965: package identity folds by a fixed host rule, never GITHUB_HOST."""
    path = "src/apm_cli/models/dependency/identity.py"
    original = "    if folds_repository_case(host or default_host()):\n"
    replacement = (
        "    from ...utils.github_host import is_github_hostname\n\n"
        "    if is_github_hostname(host or default_host()):\n"
    )
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "contracts-tooling-dependency-identity"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


def test_lock_commit_backstop_catches_a_lockfile_build_without_the_backstop() -> None:
    """R63: the deletion mutant the single MutationCase no longer targets stays caught."""
    path = "src/apm_cli/install/phases/lockfile.py"
    original = "            refuse_throttle_unresolved_rows(self.ctx)\n"  # the merged spelling (main e94e3d43)
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "contracts-tooling-lock-commit-backstop"
    clean = run_selected_rules(ROOT, (rule,))
    assert not [item for item in clean.violations if item.rule_id == rule]
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, "")}
    )
    assert report.failures == ()
    assert any(
        item.rule_id == rule and "build_and_save must call the backstop" in item.message
        for item in report.violations
    )


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        pytest.param(
            "reference = self._same_repo_child_reference(parent_dep)",
            "reference = parent_dep.reference",
            id="child-takes-parent-selector",
        ),
        pytest.param(
            "reference=reference,\n            is_virtual=virtual_path is not None,",
            "reference=parent_dep.reference,\n            is_virtual=virtual_path is not None,",
            id="expansion-bypasses-selected-commit",
        ),
        pytest.param(
            "pinned_by_parent=parent_dep.pinned_by_parent or reference != parent_dep.reference,",
            "pinned_by_parent=reference != parent_dep.reference,",
            id="nested-child-drops-inherited-marker",
        ),
        pytest.param(
            "kind = pin_policy.declarer_kind(parent_dep, declared_by_package=parent_pkg is not None)\n"
            "        return not pin_policy.names_consumer_paths(kind)",
            "src = str(parent_pkg.source)\n"
            '        return "/" in src and not src.startswith("_local/")',
            id="remote-parent-gate-restores-source-heuristic",
        ),
        pytest.param(
            "kind = pin_policy.declarer_kind(parent_dep, declared_by_package=True)",
            "kind = pin_policy.DeclarerKind.GIT",
            id="expansion-gate-skips-declarer-kind",
        ),
    ],
)
def test_same_repo_child_commit_cannot_bypass_the_pin_owner(
    original: str, replacement: str
) -> None:
    """A self-listed file is fetched at the commit same_repo_pin selects (#5525)."""
    path = "src/apm_cli/deps/apm_resolver.py"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "contracts-tooling-dependency-identity"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/deps/lockfile.py",
            "DeploymentLedgerCodec.load_observes_per_row_projection(dependencies)",
            'any("://" in path for dep in dependencies for path in dep.deployed_files)',
            id="loader-rederives-verdict",
        ),
        pytest.param(
            "src/apm_cli/deps/lockfile.py",
            "lock.add_dependency(dep, project_ledger=project_per_row)",
            "lock.add_dependency(dep, project_ledger=False)",
            id="loader-hardcodes-skip",
        ),
        pytest.param(
            "src/apm_cli/core/legacy_lock_evidence.py",
            "cls._legacy_locator(path).kind is LocatorKind.URI",
            '"://" in path',
            id="codec-rederives-uri-locator",
        ),
    ],
)
def test_lockfile_load_row_projection_routes_through_ledger_codec(
    path: str, original: str, replacement: str
) -> None:
    """Skipping per-row legacy projection on load is the ledger codec's decision (#4733)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "install-deployment-provenance-state"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        pytest.param(
            "elif child_rel in disproved or evidence.verdict(child_rel, child) != AUTHORIZED:",
            "elif child_rel in disproved:",
            id="member-verdict-deleted",
        ),
    ],
)
def test_a_skill_member_deletion_cannot_drop_its_evidence_verdict(
    original: str, replacement: str
) -> None:
    """A tracked member's deletion still asks its own evidence verdict (#3701, #5865)."""
    path = "src/apm_cli/integration/cleanup.py"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "install-deployment-provenance-state"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/compilation/root_context_protection.py",
            "if not lexical_root and path.name in accepted_markers_by_name:",
            "if False:",
            id="helper-root-only",
        ),
        pytest.param(
            "src/apm_cli/compilation/agents_compiler.py",
            "for path in claude_result.content_map\n            if self._hand_authored",
            "for path in claude_result.content_map\n            if path.parent == self.base_dir"
            " and self._hand_authored",
            id="claude-root-only",
        ),
    ],
)
def test_context_protection_cannot_regress_to_root_only(
    path: str, original: str, replacement: str
) -> None:
    """Hand-authored context protection covers nested placements too (#3655)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "contracts-tooling-root-context-write-eligibility"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/install/service.py",
            "drifted, unresolved = verify_deployed_file_hashes(deploy_root, committed, targets)",
            "drifted, unresolved = [], []",
            id="frozen-skips-hash-verification",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            "hash_mismatches, unresolved_hash_paths = verify_deployed_file_hashes(",
            "hash_mismatches, unresolved_hash_paths = _local_hash_loop(",
            id="audit-bypasses-shared-verifier",
        ),
        pytest.param(
            "src/apm_cli/install/frozen_retirement.py",
            "missing, _gitignored = find_missing_deployed_files(deploy_root, committed, targets)",
            "missing, _gitignored = [], False",
            id="frozen-skips-presence-verification",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            "missing, gitignored_skipped = find_missing_deployed_files(project_root, lock, targets)",
            "missing, gitignored_skipped = _local_presence_loop(project_root, lock, targets)",
            id="audit-bypasses-shared-presence-verifier",
        ),
        pytest.param(
            "src/apm_cli/install/service.py",
            "enforce_frozen_presence(request, committed, withheld,",
            "_local_presence_check(request, committed, withheld,",
            id="frozen-owner-skips-presence-owner",
        ),
        pytest.param(
            "src/apm_cli/install/frozen_retirement.py",
            "raise frozen_missing_files_error(",
            "raise _local_missing_files_error(",
            id="frozen-refusal-skips-retirement-owner",
        ),
        pytest.param(
            "tests/lifecycle/oracles.py",
            "if after.deployed - before.deployed or retired & model.allowed_surfaces():",
            "if after.deployed - before.deployed:",
            id="i7-x1-widened-to-allowed-surfaces",
        ),
        pytest.param(
            "tests/lifecycle/oracles.py",
            "if after.state.lockfile_bytes != before.state.lockfile_bytes:",
            "if False:",
            id="i7-x1-widened-to-lock-writes",
        ),
        pytest.param(
            "tests/lifecycle/oracles.py",
            "and not _within_retirement(path, retirement)",
            "and True",
            id="i7-x1-widened-to-any-file",
        ),
        pytest.param(
            "tests/lifecycle/oracles.py",
            "and not (retirement and _RETIREMENT_BOOKKEEPING in path)",
            "and _RETIREMENT_BOOKKEEPING not in path",
            id="i7-x1-widened-to-receipts-without-retirement",
        ),
        pytest.param(
            "tests/lifecycle/oracles.py",
            'return path in retirement or any(retired.startswith(path + "/") for retired in retirement)',
            "return True",
            id="i7-x1-widened-beyond-retired-ancestors",
        ),
        pytest.param(
            "src/apm_cli/install/frozen_retirement.py",
            "stale, _indeterminate = stale_exec_decisions(",
            "stale, _indeterminate = _local_exec_status_check(",
            id="frozen-bypasses-exec-status-owner",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            "stale, indeterminate = stale_exec_decisions(",
            "stale, indeterminate = _local_exec_status_check(",
            id="audit-bypasses-exec-status-owner",
        ),
        pytest.param(
            "src/apm_cli/commands/audit.py",
            "else lambda: exec_policy_from_discovery(fetch_policy)",
            "else replay_policy",
            id="audit-exec-status-ignores-unavailable-policy",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            '    if not stale:\n        return CheckResult(\n            name="exec-status-current",',
            "    if not stale or recorded_exec_status_is_stale(None, None):\n"
            '        return CheckResult(\n            name="exec-status-current",',
            id="audit-rederives-exec-status",
        ),
    ],
)
def test_frozen_and_audit_share_deployed_hash_verifier(
    path: str, original: str, replacement: str
) -> None:
    """Frozen and ``audit --ci`` share presence, exec_status and hash owners (#3654, #4043, #4053)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "install-deployment-frozen-mutation-eligibility"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/install/services.py",
            "(staged_hashes if _staged else deployed_hashes)[record] = (",
            "(deployed_hashes if not _staged else {})[record] = (",
            id="install-stages-without-hash",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            "staged_drift = lock.staged_hash_drift(project_root)",
            "staged_drift: list[tuple[str, str, str]] = []",
            id="audit-skips-staged-drift",
        ),
        pytest.param(
            "src/apm_cli/commands/compile/cli.py",
            "    report_staged_hash_drift(logger, _src)\n",
            "",
            id="compile-skips-staged-drift",
        ),
        pytest.param(
            "src/apm_cli/deps/lockfile.py",
            "actual = compute_file_hash(file_path)",
            "actual = hashlib.sha256(file_path.read_bytes()).hexdigest()",
            id="staged-drift-uses-second-hash-scheme",
        ),
        pytest.param(
            "src/apm_cli/install/services.py",
            'staged_fallback_hashes[record] = f"sha256:{desired_hash}"',
            'skipped_hash = f"sha256:{desired_hash}"',
            id="collision-skipped-staging-left-unhashed",
        ),
        pytest.param(
            "src/apm_cli/install/phases/lockfile.py",
            "lockfile.carry_local_staging_from(self.ctx.existing_lockfile)",
            "lockfile.local_staged_files = list(self.ctx.existing_lockfile.local_staged_files)",
            id="declarative-install-drops-staged-hashes",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            "staged_drift = lock.staged_hash_drift(project_root)",
            "lock.local_staged_file_hashes = {}; staged_drift = lock.staged_hash_drift(project_root)",
            id="audit-writes-staged-hashes-outside-owner",
        ),
        pytest.param(
            "src/apm_cli/commands/compile/watcher.py",
            '        report_staged_hash_drift(self.logger, Path("."))\n',
            "",
            id="watch-recompile-skips-staged-drift",
        ),
        pytest.param(
            "src/apm_cli/install/local_bundle_handler.py",
            "if deployed or staged_instructions or staged_fallbacks:",
            "if deployed or staged_instructions:",
            id="all-skipped-bundle-drops-fallback-hashes",
        ),
        pytest.param(
            "src/apm_cli/install/manifest_reconcile.py",
            "    survivors.update(lockfile.local_staged_files)\n",
            "    survivors.update(lockfile.local_staged_files)\n    lockfile.local_staged_files += []\n",
            id="non-owner-writes-staged-files",
        ),
    ],
)
def test_staged_compile_input_drift_routes_through_lockfile_owner(
    path: str, original: str, replacement: str
) -> None:
    """Staged bundle input is hashed and verified by one owner (#3718)."""
    source = _source(path)
    assert source.count(original) == 1
    rule = "install-deployment-bundle-compile-staging"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement", "refused"),
    [
        (
            "src/apm_cli/policy/ci_checks.py",
            "except (AgentPluginDeploymentBoundaryError, CodexNativeError) as exc:",
            "except AgentPluginDeploymentBoundaryError as exc:",
            False,
        ),
        (
            "src/apm_cli/policy/ci_checks.py",
            "except (AgentPluginDeploymentBoundaryError, CodexNativeError) as exc:",
            "except (AgentPluginDeploymentBoundaryError, Exception) as exc:",
            True,
        ),
    ],
)
def test_native_typed_error_guard_retains_legacy_and_rejects_broad_handlers(
    path: str, original: str, replacement: str, refused: bool
) -> None:
    """Adding the Codex error must not weaken the established portable error contract."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert original in source
    rule = "marketplace-integrations-projection-boundary"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert bool(report.violations) is refused


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/utils/content_hash.py",
            "_package_files(package_path, native=True)",
            "_package_files(package_path, native=False)",
        ),
        (
            "src/apm_cli/utils/content_hash.py",
            '(b"x" if mode & stat.S_IXUSR else b"-")',
            'b"-"',
        ),
        (
            "src/apm_cli/codex_plugins/registrar.py",
            "def owns_codex_dependency(",
            "def duplicate_owns_codex_dependency(",
        ),
        (
            "src/apm_cli/install/phases/codex_plugins.py",
            "ctx.package_deployed_files.get(key)",
            "False",
        ),
        (
            "src/apm_cli/integration/mcp_config_view.py",
            "owns_codex_dependency(",
            "noncanonical_ownership(",
        ),
        (
            "src/apm_cli/deps/package_validator.py",
            'getattr(package, "codex_plugin", None) is not None',
            "False",
        ),
        (
            "src/apm_cli/integration/mcp_config_view.py",
            " ownership_cache=native_ownership_cache,",
            " ownership_cache=None,",
        ),
        (
            "src/apm_cli/integration/mcp_config_view.py",
            "native_ownership_cache=native_ownership_cache,",
            "native_ownership_cache=None,",
        ),
        (
            "src/apm_cli/codex_plugins/registrar.py",
            "verify_codex_source_identity(modules_dir, records=records, **item.plugin.source_identity())",
            "None",
        ),
        (
            "src/apm_cli/codex_plugins/registrar.py",
            "record.source_commit == source_commit",
            "False",
        ),
        (
            "src/apm_cli/install/sources.py",
            "is_codex_source_pin(cached_commit)",
            "bool(cached_commit)",
        ),
        (
            "src/apm_cli/install/sources.py",
            "verify_marker(self.install_path, cached_commit)",
            "None",
        ),
        (
            "src/apm_cli/install/drift.py",
            "codex_records = verify_codex_source_identity(",
            "codex_records = noncanonical_source_check(",
        ),
        (
            "src/apm_cli/install/drift.py",
            "records=codex_records",
            "records=None",
        ),
        (
            "src/apm_cli/codex_plugins/admission.py",
            'result["codex_source_identity"] = plugin.source_identity()',
            "pass",
        ),
        (
            "src/apm_cli/codex_plugins/registrar.py",
            "record = replace(record, source_commit=item.plugin.source_commit)",
            "pass",
        ),
        (
            "src/apm_cli/policy/ci_checks.py",
            "except (AgentPluginDeploymentBoundaryError, CodexNativeError) as exc:",
            "except AgentPluginDeploymentBoundaryError as exc:",
        ),
    ],
)
def test_codex_native_content_and_ownership_gates_cannot_be_bypassed(
    path: str, old: str, new: str
) -> None:
    """Native integrity and cold-cache identity use their canonical owners."""
    rule_id = "marketplace-integrations-codex-native-lifecycle"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: source.replace(old, new)})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/install/package_selection.py",
            "selected_dependency_identity(package, resolved_refs)",
            "DependencyReference.parse(package).get_identity()",
        ),
        (
            "src/apm_cli/install/dry_run_plan.py",
            "selected_dependency_identity(package, all_apm_dependencies)\n"
            "                for package in only_packages",
            "DependencyReference.parse(package).get_identity()\n"
            "                for package in only_packages",
        ),
        (
            "src/apm_cli/install/dry_run_plan.py",
            "selected_dependency_identity(package, all_apm_dependencies)\n"
            "                for package in updated_packages",
            "DependencyReference.parse(package).get_identity()\n"
            "                for package in updated_packages",
        ),
        (
            "src/apm_cli/install/phases/resolve.py",
            "selected_dependency_keys(ctx.only_packages, ctx.all_apm_deps)",
            "selected_dependency_keys(ctx.only_packages)",
        ),
        (
            "src/apm_cli/install/package_selection.py",
            "for dependency in dependencies:",
            "for dependency in ():",
        ),
        (
            "src/apm_cli/install/package_selection.py",
            "_selected_dependency_reference(spec, dependencies).get_unique_key()",
            "DependencyReference.parse(spec).get_unique_key()",
        ),
        (
            "src/apm_cli/install/package_selection.py",
            "return _selected_dependency_reference(package, dependencies).get_identity()",
            "return DependencyReference.parse(package).get_identity()",
        ),
        (
            "src/apm_cli/install/dry_run_plan.py",
            "resolved_apm_dependencies=preview.resolved_dependencies,",
            "resolved_apm_dependencies=self.all_apm_dependencies,",
        ),
        (
            "src/apm_cli/install/dry_run_plan.py",
            "plan = plan.with_pipeline_preview(preview, lockfile_dir=ctx.apm_dir)",
            "plan = plan",
        ),
        (
            "src/apm_cli/install/phases/resolve.py",
            "ctx.deps_to_install = selected_subtree_dependencies(",
            "ctx.deps_to_install = alternate_subtree_dependencies(",
        ),
        (
            "src/apm_cli/install/presentation/dry_run.py",
            "and not plan.dependency_preview_errors:",
            ":",
        ),
    ],
)
def test_package_selector_identity_cannot_bypass_interpreted_references(
    path: str, old: str, new: str
) -> None:
    """Install and preview cannot revert to lossy shorthand reparsing, and a
    preview cannot bypass the pipeline graph (root-only preview or an
    incomplete-removal claim)."""
    rule_id = "install-deployment-prospective-dry-run-plan"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: source.replace(old, new)})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/pipeline.py",
            "        transaction.journal_deploy_writes(ctx)\n",
            "",
            id="commit-order-journal-never-opened",
        ),
        pytest.param(
            "src/apm_cli/install/pipeline.py",
            "        transaction.journal_deploy_writes(ctx)\n",
            "        DeployJournal(ctx.apm_modules_dir)\n",
            id="commit-order-journal-outside-transaction",
        ),
        pytest.param(
            "src/apm_cli/install/pipeline.py",
            "        transaction.release_deploy_targets()\n",
            "",
            id="commit-order-journal-never-released",
        ),
        pytest.param(
            "src/apm_cli/install/transaction.py",
            "        self._restore_deploy_targets()\n",
            "        pass\n",
            id="commit-order-rollback-skips-restore",
        ),
        pytest.param(
            "src/apm_cli/install/pipeline.py",
            "    transaction.track_created_target_roots(ctx.created_target_roots)\n",
            "",
            id="commit-order-created-roots-untracked",
        ),
        pytest.param(
            "src/apm_cli/install/transaction.py",
            "        self._remove_created_target_roots()\n",
            "        pass\n",
            id="commit-order-rollback-keeps-created-roots",
        ),
        pytest.param(
            "src/apm_cli/install/transaction.py",
            "                    self._undo_deploys()\n",
            "                    pass\n",
            id="commit-order-rollback-skips-undo",
        ),
        pytest.param(
            "src/apm_cli/install/transaction.py",
            "        return unless_lockfile_commits(self._undo_deploys)\n",
            "        return unless_lockfile_commits(lambda: None)\n",
            id="commit-order-uncommitted-update-skips-undo",
        ),
        pytest.param(
            "src/apm_cli/install/pipeline.py",
            '            _run_phase("services", services, ctx)\n',
            "",
            id="commit-order-native-commit-before-services",
        ),
    ],
)
def test_deploy_journal_is_owned_by_the_transaction(path: str, old: str, new: str) -> None:
    """Dropping or bypassing the transaction's deploy journal fails the guard."""
    rule_id = "install-deployment-install-commit-order"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: source.replace(old, new)})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/integration/cleanup_support.py",
            "        write_seam.unlink(target)\n",
            "        target.unlink()\n",
            id="raw-path-unlink",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "                    write_seam.copy2(source_file, target_file)\n",
            "                    shutil.copy2(source_file, target_file)\n",
            id="raw-shutil-copy",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_integrator.py",
            "                with provenance.recorded_config_write(json_path, skeleton=defaults or {}):\n"
            "                    write_seam.atomic_write_text(json_path, user_config.render_user_json(data))\n",
            "                with provenance.recorded_config_write(json_path, skeleton=defaults or {}):\n"
            "                    json_path.write_text(user_config.render_user_json(data))\n",
            id="raw-write-text",
        ),
        pytest.param(
            "src/apm_cli/integration/cleanup_support.py",
            "        write_seam.unlink(target)\n",
            '        target.open("w").close()\n',
            id="raw-path-open-for-write",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "                    write_seam.copy2(source_file, target_file)\n",
            "                    source_file.replace(target_file)\n",
            id="raw-path-replace",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "                    write_seam.copy2(source_file, target_file)\n",
            "                    atomic_io.atomic_copy(source_file, target_file)\n",
            id="raw-atomic-copy-call",
        ),
        pytest.param(
            "src/apm_cli/integration/canvas_integrator.py",
            "            write_seam.copyfile(src, dest)\n",
            "            from apm_cli.utils.atomic_io import atomic_copy\n\n"
            "            atomic_copy(src, dest, metadata=False)\n",
            id="raw-atomic-copy-import",
        ),
        pytest.param(
            "src/apm_cli/integration/write_seam.py",
            "    record_before_write(\n"
            "        destination,\n"
            "        follow=True,\n"
            "        expected=_file_hash(source),\n"
            "        size=_file_size(source),\n"
            "        walked_at_publish=True,\n"
            "    )\n"
            "    copied = atomic_io.atomic_copy(source, destination, metadata=True)",
            "    copied = atomic_io.atomic_copy(source, destination, metadata=True)",
            id="seam-writer-skips-record",
        ),
        pytest.param(
            "src/apm_cli/integration/write_seam.py",
            "    copied = atomic_io.atomic_copy(source, destination, metadata=False)\n"
            "    record_after_write(destination, follow=True)\n",
            "    copied = atomic_io.atomic_copy(source, destination, metadata=False)\n",
            id="seam-writer-skips-seal",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "        writer(path, text)\n        write_seam.record_after_write(path)\n",
            "        writer(path, text)\n",
            id="direct-recorder-skips-seal",
        ),
        pytest.param(
            "src/apm_cli/install/drift.py",
            "from __future__ import annotations\n",
            "from __future__ import annotations\n\n"
            "from apm_cli.integration.write_seam import record_before_write\n\n\n"
            "def _unlisted(path):\n    record_before_write(path)\n",
            id="unlisted-direct-recorder",
        ),
        pytest.param(
            "src/apm_cli/install/transaction.py",
            "            write_seam.listen(self._record_deploy_write, self._seal_deploy_write,"
            " journal=token)\n",
            "            pass\n",
            id="transaction-not-listening",
        ),
        pytest.param(
            "src/apm_cli/integration/cleanup_support.py",
            "        write_seam.unlink(target)\n",
            "        with write_seam.private_scratch():\n            write_seam.unlink(target)\n",
            id="scratch-outside-the-locked-render",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "                    write_seam.copy2(source_file, target_file)\n",
            "                    with write_seam.planning():\n                        write_seam.copy2(source_file, target_file)\n",
            id="planning-outside-the-commit-gate",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "                    write_seam.copy2(source_file, target_file)\n",
            "                    with write_seam.previewing():\n"
            "                        write_seam.copy2(source_file, target_file)\n",
            id="previewing-outside-its-two-sites",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "                    write_seam.copy2(source_file, target_file)\n",
            "                    seam = write_seam\n"
            "                    with seam.planning():\n"
            "                        write_seam.copy2(source_file, target_file)\n",
            id="planning-through-a-module-alias",
        ),
        pytest.param(
            "src/apm_cli/integration/cleanup.py",
            "from apm_cli.integration import write_seam\n",
            "from apm_cli.integration import write_seam\n"
            "from apm_cli.integration.write_seam import private_scratch\n",
            id="scratch-imported-directly",
        ),
        pytest.param(
            "src/apm_cli/install/services.py",
            "                    write_seam.copy2(src, dest)\n",
            "                    shutil.copy2(src, dest, follow_symlinks=False)\n",
            id="bundle-raw-copy",
        ),
        pytest.param(
            "src/apm_cli/install/services.py",
            "                    write_seam.write_text_lf(dest, normalized_text)\n",
            "                    from apm_cli.utils.atomic_io import write_text_lf\n\n"
            "                    write_text_lf(dest, normalized_text)\n",
            id="bundle-raw-helper",
        ),
        pytest.param(
            "src/apm_cli/commands/install.py",
            "(journaled_local_bundle(_install_lb))(",
            "(_install_lb)(",
            id="bundle-entry-unjournaled",
        ),
        pytest.param(
            "src/apm_cli/install/local_bundle_canvas.py",
            "            write_seam.unlink(path)  # journaled like the deploy (#5130)\n",
            "            path.unlink()\n",
            id="bundle-canvas-retire-raw-unlink",
        ),
        pytest.param(
            "src/apm_cli/install/local_bundle_hook_trust.py",
            "                write_seam.unlink(hook_file)  # journaled like the deploy (#5130)\n",
            "                hook_file.unlink()\n",
            id="bundle-hook-retire-raw-unlink",
        ),
        pytest.param(
            "src/apm_cli/install/local_bundle_hook_scripts.py",
            "                write_seam.unlink(path)\n                removed.setdefault(",
            "                path.unlink()\n                removed.setdefault(",
            id="bundle-script-retire-raw-unlink",
        ),
        pytest.param(
            "src/apm_cli/install/local_bundle_pending.py",
            "        write_seam.unlink(path, missing_ok=True)  # journaled like its write (#5130)\n",
            "        path.unlink(missing_ok=True)\n",
            id="bundle-pending-raw-unlink",
        ),
        pytest.param(
            "src/apm_cli/install/local_bundle_canvas.py",
            "def _retire(\n",
            "def _drop(path: Path) -> None:\n    path.unlink()\n\n\ndef _retire(\n",
            id="bundle-retire-new-helper-raw-unlink",
        ),
        pytest.param(
            "src/apm_cli/integration/write_seam.py",
            "        record_before_write(path, expected=expected, target=site.target)\n",
            '        atomic_io.write_in_place(site, b"")\n'
            "        record_before_write(path, expected=expected, target=site.target)\n",
            id="seam-writer-writes-before-recording-in-a-held-link-site",
        ),
    ],
)
def test_integrator_writes_cannot_bypass_the_deploy_write_seam(
    path: str, old: str, new: str
) -> None:
    """A raw write in an integrator is never journaled, so rollback could not restore it."""
    rule_id = "install-deployment-deploy-write-seam"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert {(violation.rule_id, violation.path) for violation in report.violations} == {
        (rule_id, path)
    }


def _qualified_function(tree: ast.Module, qualname: str) -> ast.FunctionDef:
    scope: list[ast.stmt] = tree.body
    *owners, name = qualname.split(".")
    for owner in owners:
        scope = next(n for n in scope if isinstance(n, ast.ClassDef) and n.name == owner).body
    return next(n for n in scope if isinstance(n, ast.FunctionDef) and n.name == name)


@pytest.mark.parametrize(
    ("path", "function", "reader"),
    _READ_ROUTES,
    ids=[f"{path.rsplit('/', 1)[-1]}:{function}" for path, function, _ in _READ_ROUTES],
)
def test_every_lockfile_route_is_guarded_against_a_blocking_read(
    path: str, function: str, reader: str
) -> None:
    """Each lockfile reader that opens the file itself again blocks on a FIFO (#5666)."""
    rule_id = "contracts-tooling-lockfile-regular-read"
    source = (ROOT / path).read_text(encoding="utf-8")
    node = _qualified_function(ast.parse(source), function)
    lines = source.splitlines(keepends=True)
    head, body, tail = (
        lines[: node.lineno - 1],
        "".join(lines[node.lineno - 1 : node.end_lineno]),
        lines[node.end_lineno :],
    )
    assert body.count(f"{reader}(") == 1
    mutated = "".join(head) + body.replace(f"{reader}(", "open(") + "".join(tail)
    ast.parse(mutated, filename=path)

    assert run_selected_rules(ROOT, (rule_id,)).violations == ()
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    # Caught at that path (by the routes guard, and by the scan where the path is lexical).
    assert {(v.rule_id, v.path) for v in report.violations} == {(rule_id, path)}


def test_marketplace_source_parsing_guard_covers_packed_sources() -> None:
    """Packed marketplace sources stay on DependencyReference, not just entry coordinates.

    The matrix case for this guard mutates the entry-coordinate half in
    ref_resolver.py; this proves the packed-source half in resolver.py has teeth.
    """
    rule_id = "marketplace-integrations-source-parsing"
    path = "src/apm_cli/marketplace/resolver.py"
    old = "dependency = DependencyReference.parse_from_dict(entry)"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, "dependency = DependencyReference.parse_from_mapping(entry)", 1)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert {violation.rule_id for violation in report.violations} == {rule_id}
    assert {violation.path for violation in report.violations} == {path}


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/commands/uninstall/engine.py",
            "        if not install_path.is_dir() or local_source_matches_copy(\n",
            "        if not install_path.is_dir() or current == compute_local_package_hash(\n",
            id="survivor-refresh-raw-hash",
        ),
        pytest.param(
            "src/apm_cli/commands/uninstall/local_reanchor.py",
            "            and local_source_matches_copy(row, source, copy)\n",
            "            and compute_local_package_hash(source, framed=True)\n",
            id="reanchor-fresh-copy-raw-hash",
        ),
        pytest.param(
            "src/apm_cli/commands/uninstall/local_reanchor.py",
            "            if copy.is_dir() and not local_source_matches_copy(row, source, copy):\n",
            "            if copy.is_dir() and not compute_local_package_hash(source, framed=True):\n",
            id="reanchor-refresh-raw-hash",
        ),
        pytest.param(
            "src/apm_cli/install/phases/local_content.py",
            "            _normalize_legacy_local_plugin_for_replay(lock_dep, image)\n",
            "            pass\n",
            id="source-compare-skips-normalization",
        ),
    ],
)
def test_local_source_compare_cannot_bypass_the_normalizing_owner(
    path: str, old: str, new: str
) -> None:
    """#5049: uninstall judges a local source against its copy through one normalizing owner."""
    rule_id = "install-deployment-single-file-materialization"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: source.replace(old, new)})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/template.py",
            "        logger=ctx.logger,\n        scope=ctx.scope,\n"
            "        skill_subset=selection.skill_subset,\n"
            "        skill_pairing=selection.skill_pairing,\n",
            "        logger=ctx.logger,\n        scope=ctx.scope,\n"
            "        skill_subset=selection.skill_subset,\n",
            id="deploy-drops-pairing-integrate",
        ),
        pytest.param(
            "src/apm_cli/install/template.py",
            "            logger=capture_body(logger, dep_key),\n            scope=ctx.scope,\n"
            "            skill_subset=selection.skill_subset,\n"
            "            skill_pairing=selection.skill_pairing,\n",
            "            logger=capture_body(logger, dep_key),\n            scope=ctx.scope,\n"
            "            skill_subset=selection.skill_subset,\n",
            id="deploy-drops-pairing-captured",
        ),
        pytest.param(
            "src/apm_cli/install/services.py",
            "\n        skill_pairing=skill_pairing,\n        ctx=ctx,\n",
            "\n        ctx=ctx,\n",
            id="skill-integrator-drops-pairing-direct",
        ),
        pytest.param(
            "src/apm_cli/install/services.py",
            "            skill_pairing=skill_pairing,\n            scope=scope,\n",
            "            scope=scope,\n",
            id="skill-integrator-drops-pairing-projection",
        ),
        pytest.param(
            "src/apm_cli/deps/lockfile.py",
            "            subset_pairings=_replay_pairing(\n",
            "            _ignored=_replay_pairing(\n",
            id="lock-replay-drops-pairing",
        ),
        pytest.param(
            "src/apm_cli/install/phases/integrate.py",
            "InstallService.enforce_frozen_selections(",
            "InstallService.describe_frozen_selections(",
            id="frozen-skips-selection-check",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            "def _pairing_summary(",
            "def merge_edge_pairings(edges):\n    return edges\n\n\ndef _pairing_summary(",
            id="second-pairing-owner",
        ),
        pytest.param(
            "src/apm_cli/personal/plan.py",
            "                seen[key].edges.append(edge)\n",
            "                pass\n",
            id="personal-drops-a-deduplicated-edge",
        ),
        pytest.param(
            "src/apm_cli/personal/plan.py",
            "    pairing = merge_edge_selections(pkg.edges).pairing\n",
            "    pairing = None\n",
            id="personal-skips-the-selection-merge",
        ),
        pytest.param(
            "src/apm_cli/personal/plan.py",
            "            names = paired_name_filter(None, pairing, sharing[rel])\n",
            "            names = None\n",
            id="personal-skips-the-paired-filter",
        ),
        pytest.param(
            "src/apm_cli/integration/skill_integrator.py",
            "        return paired_name_filter(name_filter, skill_pairing, target_names)\n",
            "        return name_filter\n",
            id="team-skips-the-paired-filter",
        ),
    ],
)
def test_skill_pairing_cannot_bypass_selection_owner(path: str, old: str, new: str) -> None:
    """req-rs-018: every deploy, replay and frozen path keeps the exact pairing (#3763)."""
    rule_id = "install-deployment-selection-merge"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: source.replace(old, new)})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/policy/_constraint_pinning.py",
            "name = git_semver_package_name(dep)",
            'name = (dep.virtual_path or dep.repo_url).rstrip("/").rsplit("/", 1)[-1]',
        ),
        (
            "src/apm_cli/install/helpers/ref_reuse.py",
            "def git_semver_package_name(",
            "def git_semver_package_label(",
        ),
    ],
)
def test_pinned_constraint_tag_name_must_use_resolver_owner(path: str, old: str, new: str) -> None:
    """The policy recognises release tags with the resolver's package-name owner (#3224)."""
    rule_id = "transport-platform-git-semver-preflight"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/integration/hook_ownership.py",
            "def canonicalize_hook_sidecar(",
            "def canonicalize_hook_sidecar_disabled(",
        ),
        (
            "src/apm_cli/install/drift.py",
            "s_bytes = canonicalize_hook_sidecar(s_bytes)",
            "s_bytes = s_bytes",
        ),
        (
            "src/apm_cli/install/drift.py",
            "p_bytes = canonicalize_hook_sidecar(p_bytes)",
            "p_bytes = p_bytes",
        ),
        (
            "src/apm_cli/install/drift.py",
            "def diff_scratch_against_project(",
            "def canonicalize_hook_sidecar(data):\n    return data\n\n\ndef diff_scratch_against_project(",
        ),
    ],
)
def test_hook_sidecar_comparison_must_use_canonical_owner(path: str, old: str, new: str) -> None:
    """Both drift inputs must use the single sidecar comparison authority."""
    rule_id = "mutation_writes.neutral_hook_contract"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/integration/hook_ownership.py",
            "def local_bundle_hook_source_marker(",
            "def local_bundle_hook_source_marker_disabled(",
        ),
        (
            "src/apm_cli/integration/hook_integrator.py",
            "return local_bundle_hook_source_marker(bundle_id, package_info.local_bundle_approval)",
            'return f"local-bundle::{bundle_id}"',
        ),
        (
            "src/apm_cli/install/local_bundle_hooks.py",
            "outcome = integrator.integrate_hooks_for_target(",
            "outcome = integrator.integrate_package_hooks_claude(",
        ),
    ],
)
def test_local_bundle_hooks_must_use_canonical_owner(path: str, old: str, new: str) -> None:
    """Local-bundle hooks keep the owner's marker and register via HookIntegrator (#3700)."""
    rule_id = "mutation_writes.neutral_hook_contract"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/install/drift.py",
            "replay_allow = gated_allow_map.for_dependency(lock_dep, package_info)",
            "replay_allow = None",
        ),
        (
            "src/apm_cli/install/exec_gate.py",
            "self._trust_ctx_value = exec_trust_context_for_project(",
            "self._trust_ctx_value = build_exec_trust_context(",
        ),
        (
            "src/apm_cli/install/drift.py",
            "        project_root, config.policy_provider, user_scope=config.user_scope, targets=targets\n",
            "        project_root, targets=targets\n",
        ),
        (
            "src/apm_cli/install/audit_replay.py",
            "policy_provider=policy_provider,",
            "policy_provider=None,",
        ),
        (
            "src/apm_cli/policy/ci_checks.py",
            "policy_provider=policy_provider,",
            "policy_provider=None,",
        ),
        (
            "src/apm_cli/commands/audit.py",
            "policy_provider=replay_policy",
            "policy_provider=None",
        ),
        (
            "src/apm_cli/install/services.py",
            "reconcile_package_targets(package_info, project_root, targets),",
            "{},",
        ),
        (
            "src/apm_cli/install/exec_gate.py",
            "denied |= denied_exec_types(ctx.exec_trust_ctx, candidate_keys, unapproved)",
            "denied |= frozenset(unapproved)",
        ),
        (
            "src/apm_cli/install/exec_gate.py",
            "denied = frozenset(t for t, status in pinned_status.items() if status == TRUST_DENIED)",
            "denied = frozenset()",
        ),
    ],
)
def test_gated_hooks_retire_and_replay_through_trust_owner(path: str, old: str, new: str) -> None:
    """Gated hooks retire at install and stay withheld in audit replay (#3924)."""
    rule_id = "install-deployment-executable-trust-context"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) >= 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/install/template.py",
            'project_root, user_scope=is_user_scope(getattr(ctx, "scope", None))',
            "project_root, user_scope=False",
        ),
        (
            "src/apm_cli/security/executables.py",
            "    project_data: dict[str, Any] | None = None\n    if manifest_path.is_file():",
            "    project_data: dict[str, Any] | None = None\n"
            '    manifest_path = manifest_path.parent / "apm.yml"\n'
            "    if manifest_path.is_file():",
        ),
        (
            "src/apm_cli/commands/approve.py",
            "    found = find_declaration(declarations, pkg)",
            "    found = next((d for d in declarations if (lambda d: pkg == d.package_name)(d)), None)",
        ),
        (
            "src/apm_cli/security/approve_remedy.py",
            '        lambda d: pkg == getattr(d, "package_name", None),',
            '        lambda d: pkg == getattr(d, "package_name", None)\n'
            '        or str(getattr(d, "package_name", "")).startswith(pkg),',
        ),
        (
            "src/apm_cli/install/local_bundle_handler.py",
            "def bundle_type_denied(",
            "def _bypass_trust(root):\n"
            "    return exec_trust_context_for_project(root, policy=None)\n\n\n"
            "def bundle_type_denied(",
        ),
    ],
)
def test_trust_owner_reads_the_scope_manifest_closed_world(path: str, old: str, new: str) -> None:
    """Trust reads the scope's manifest; an unregistered caller fails closed (#3954)."""
    rule_id = "install-deployment-executable-trust-context"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("rule_id", "path", "old", "new"),
    [
        (
            "install-deployment-trust-policy-outcome",
            "src/apm_cli/install/exec_gate.py",
            "            policy = resolve_trust_policy(\n"
            "                manifest_root(self._project_root, user_scope=self._user_scope), "
            "announce=False\n"
            "            )\n",
            "            policy = None\n",
        ),
        (
            "install-deployment-trust-policy-outcome",
            "src/apm_cli/install/local_bundle_handler.py",
            "        announce=False,\n        raise_blocking_errors=not dry_run,\n",
            "        announce=False,\n        raise_blocking_errors=not dry_run,\n"
            "        cache_only=True,\n",
        ),
        (
            "install-deployment-trust-policy-outcome",
            "src/apm_cli/commands/uninstall/engine.py",
            "    preflight_survivor_hooks(target_survivor_plan, _allow_executables)\n",
            "    from ...policy.discovery import discover_policy_with_chain\n\n"
            "    discover_policy_with_chain(project_root)\n"
            "    preflight_survivor_hooks(target_survivor_plan, _allow_executables)\n",
        ),
        (
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_hook_trust.py",
            "    kept, unwritten = _retire_per_file(project_root, targets, item, retained | unmoved)\n",
            "    kept, unwritten = set(), set()\n",
        ),
        (
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/commands/install.py",
            "    reconcile_scope_bundle_hooks(\n",
            "    (lambda *a, **k: None)(\n",
        ),
        (
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_hook_trust.py",
            "        elif not all(package_type_approved(allow_map, (key,), EXEC_TYPE_HOOKS) for key in keys):\n",
            "        elif False:\n",
        ),
        (
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_hook_trust.py",
            "        Path(hook_scripts_parent(target.name, target.root_dir)).as_posix()",
            '        Path(target.root_dir, "hooks").as_posix()',
        ),
        (
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/integration/hook_integrator.py",
            "        scripts_base = hook_scripts_parent(target, root_dir or default_root) + package_name\n",
            '        scripts_base = f"{root_dir or default_root}/hooks/{package_name}"\n',
        ),
        (
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_hooks.py",
            "def _retire_bundle_hooks(",
            'def _marker(slug):\n    return "local-bundle::" + slug\n\n\ndef _retire_bundle_hooks(',
        ),
        (
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_markdown_hooks.py",
            "def _prefixes(target: Any) -> tuple[str, ...]:",
            'def _hand_record(files):\n    return {"local-bundle-markdown-hooks": files}\n\n\n'
            "def _prefixes(target: Any) -> tuple[str, ...]:",
        ),
        (
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_markdown_hooks.py",
            "def _prefixes(target: Any) -> tuple[str, ...]:",
            "def _hand_write(root):\n"
            '    (root / "apm-bundle-markdown-hooks.json").write_text("{}")\n\n\n'
            "def _prefixes(target: Any) -> tuple[str, ...]:",
        ),
        (
            "install-deployment-bundle-user-scope-root",
            "src/apm_cli/commands/install.py",
            "                    _bundle_project_root,\n                    user_scope=global_,\n",
            "                    _bundle_project_root,\n                    user_scope=False,\n",
        ),
        (
            "install-deployment-update-content-integrity",
            "src/apm_cli/install/sources.py",
            "                not update_accepts_new_content(ctx, dep_locked_chk, resolved_commit)\n",
            "                not ctx.update_refs\n",
        ),
        (
            "install-deployment-update-content-integrity",
            "src/apm_cli/install/phases/integrate.py",
            "        and not _locked_commit_unchanged\n",
            "",
        ),
        (
            "install-deployment-update-content-integrity",
            "src/apm_cli/install/phases/integrate.py",
            "        and locked_commit_unchanged(_dep_locked_chk, _callback_sha)\n",
            "        and _dep_locked_chk.resolved_commit == _callback_sha\n",
        ),
        (
            "install-deployment-update-content-integrity",
            "src/apm_cli/install/source_helpers.py",
            "    return bool(ctx.update_refs and not locked_commit_unchanged(locked_dep, "
            "resolved_commit))\n",
            "    return bool(ctx.update_refs)\n",
        ),
        (
            "install-deployment-update-content-integrity",
            "src/apm_cli/install/source_helpers.py",
            "        update_accepts_new_content(ctx, locked_dep, resolved_commit)\n        or dep_key",
            "        ctx.update_refs\n        or dep_key",
        ),
        (
            "install-deployment-trust-policy-outcome",
            "src/apm_cli/policy/outcome_routing.py",
            "        fetch_result = discover_trust_policy(root)\n",
            "        fetch_result = discover_policy_with_chain(root)\n",
        ),
        (
            "install-deployment-trust-policy-outcome",
            "src/apm_cli/commands/audit.py",
            "        return resolve_trust_policy(cfg.project_root, announce=False, "
            "fetch_result=fetch_policy())\n",
            '        return getattr(fetch_policy(), "policy", None)\n',
        ),
    ],
)
def test_trust_and_integrity_owners_reject_bypasses(
    rule_id: str, path: str, old: str, new: str
) -> None:
    """Each trust and integrity consistency guard rejects its bypass (#4027)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert {violation.rule_id for violation in report.violations} == {rule_id}


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/dry_run_plan.py",
            "filter_lsp_by_allow_executables(list(self.lsp_dependencies), allow_map, ctx.logger)",
            "filter_lsp_by_allow_executables(\n"
            "                list(self.lsp_dependencies),\n"
            '                getattr(apm_package, "allow_executables", None),\n'
            "                ctx.logger,\n"
            "            )",
            id="manifest-grants-bypass-owner",
        ),
        pytest.param(
            "src/apm_cli/install/template.py",
            "        allow_executables=authorized_exec_map(AUTHORIZED_FIRST_PARTY),\n",
            "",
            id="omitted-first-party-map",
        ),
        pytest.param(
            "src/apm_cli/install/drift.py",
            "                            allow_executables=replay_allow,\n",
            "                            allow_executables=None,\n",
            id="literal-none-map",
        ),
        pytest.param(
            "src/apm_cli/install/lsp/integration.py",
            "    allow_map = closed_exec_map(None)\n",
            "    allow_map = None\n",
            id="none-placeholder-map",
        ),
    ],
)
def test_deploy_path_allow_map_comes_from_the_trust_owner(path: str, old: str, new: str) -> None:
    """Closed-world provenance: every allow-map consumer gets an owner map (#4018)."""
    rule_id = "install-deployment-executable-trust-context"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/deployment_plan.py",
            "def prepare_package_deployment(",
            "def _hooks_ok(allow_executables, key):\n"
            "    from apm_cli.security.executables import is_package_approved\n\n"
            '    return is_package_approved(allow_executables, key, "hooks")\n\n\n'
            "def prepare_package_deployment(",
            id="out-of-owner-approval-lookup",
        ),
        pytest.param(
            "src/apm_cli/install/services.py",
            "                hooks_approved=_hooks_approved_bundle,\n"
            "                canvas_approved=_canvas_ok,\n"
            "                rendering_extension=_renderings.get(_rel_norm),\n",
            "                canvas_approved=_canvas_ok,\n"
            "                rendering_extension=_renderings.get(_rel_norm),\n",
            id="omitted-hooks-approved",
        ),
        pytest.param(
            "src/apm_cli/install/local_bundle_paths.py",
            "    hooks_approved: bool,\n    canvas_approved: bool,\n"
            "    rendering_extension: str | None = None,\n) -> str | None:\n"
            '    """Return a bundle path relative',
            "    hooks_approved: bool = True,\n    canvas_approved: bool,\n"
            "    rendering_extension: str | None = None,\n) -> str | None:\n"
            '    """Return a bundle path relative',
            id="fail-open-hooks-approved-default",
        ),
        pytest.param(
            "src/apm_cli/install/plan_admission.py",
            "    non_interactive: bool,\n",
            "    non_interactive: bool = False,\n",
            id="fail-open-trust-bin-default",
        ),
        pytest.param(
            "src/apm_cli/install/exec_gate.py",
            "    if package_name == FIRST_PARTY_PACKAGE or exec_map_authorizes_all(allow_executables):\n"
            "        return True, True, True, True, True\n",
            "    if allow_executables is None or exec_map_authorizes_all(allow_executables):\n"
            "        return True, True, True, True, True\n",
            id="missing-map-authorizes",
        ),
        pytest.param(
            "src/apm_cli/install/exec_gate.py",
            "    if native_install(package_info):\n",
            "    if False:\n",
            id="native-admission-skipped",
        ),
        pytest.param(
            "src/apm_cli/install/deployment_plan.py",
            "        hook_file_admitted=hook_filter,\n",
            "",
            id="pinned-hook-admission-omitted",
        ),
    ],
)
def test_executable_approval_cannot_leave_the_trust_owners(path: str, old: str, new: str) -> None:
    """Closed-world: no adapter looks approvals up or fails open on omission (#4018)."""
    rule_id = "install-deployment-executable-item-admission"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


def test_frontmatter_fences_stay_in_the_yaml_owner() -> None:
    """Fence detection outside utils/yaml_io.py is a second frontmatter owner (#5248)."""
    rule_id = "contracts-tooling-frontmatter-yaml"
    path = "src/apm_cli/security/frontmatter_hooks.py"
    source = (ROOT / path).read_text(encoding="utf-8")
    old = "def markdown_declares_hooks("
    assert source.count(old) == 1
    mutated = source.replace(
        old,
        "def _fence(text):\n"
        "    from frontmatter.default_handlers import YAMLHandler\n\n"
        "    return YAMLHandler.FM_BOUNDARY.match(text)\n\n\n" + old,
    )
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/commands/deps/cli.py",
            "InstallService.catalog_freshness(update_refs=True, refresh=False)",
            "nullcontext()",
        ),
        (
            "src/apm_cli/commands/lock.py",
            "InstallService.catalog_freshness(update_refs=update_refs, refresh=False)",
            "nullcontext()",
        ),
        (
            "src/apm_cli/commands/prune.py",
            "def prune(",
            "def _refresh_everything(apm_package):\n"
            "    return _install_apm_dependencies(apm_package, update_refs=True)\n\n\n"
            "def prune(",
        ),
    ],
)
def test_update_intent_runs_inside_the_catalog_freshness_envelope(
    path: str, old: str, new: str
) -> None:
    """Every install entry caller revalidates marketplaces through one envelope (#3961)."""
    rule_id = "marketplace-integrations-catalog-freshness"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/core/plugin_manifest.py",
            "project_root: Path, *, logger: Any = None, exclude_apm_managed: bool = True",
            "project_root: Path, *, logger: Any = None, exclude_apm_managed: bool = False",
        ),
        (
            "src/apm_cli/bundle/plugin_exporter.py",
            "    root_mcp = _collect_mcp(project_root)",
            "    root_mcp = _collect_mcp(project_root, exclude_apm_managed=False)",
        ),
    ],
)
def test_pack_never_ships_apm_rendered_mcp_servers(path: str, old: str, new: str) -> None:
    """Root .mcp.json reads exclude APM-managed servers; opt-outs are registered (#3966)."""
    rule_id = "marketplace-integrations-pack-plugin-manifests"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


def test_bundle_reinstall_reconciles_owned_mcp_servers() -> None:
    """Dropping the empty-list reconcile lets denied bundle MCP servers linger (#3956)."""
    rule_id = "install-deployment-mcp-ownership-migration"
    path = "src/apm_cli/install/local_bundle_handler.py"
    old = "bool(bundle_mcp_deps) or bundle_info.format == BundleFormat.CLAUDE_PLUGIN.value"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, "bool(bundle_mcp_deps)")
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/install/orphans.py",
            "dep = locked_marketplace_form(dep, lockfile, marketplace_index)",
            "dep = dep",
        ),
        (
            "src/apm_cli/install/dry_run_plan.py",
            "locked = locked_marketplace_row(dependency, lockfile, marketplace_index)",
            "locked = None",
        ),
    ],
)
def test_object_form_declarations_map_to_their_locked_row(path: str, old: str, new: str) -> None:
    """Prune and dry-run read an object-form declaration through its lock row (#3960)."""
    rule_id = "marketplace-integrations-locked-evidence"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


def test_raw_manifest_target_readers_pass_the_manifest_path() -> None:
    """Plugin-only pack warns about deprecated target keys like every reader (#3965)."""
    rule_id = "registry_delegation.target_vocabulary"
    path = "src/apm_cli/core/build_orchestrator.py"
    old = "targets = manifest_target_restriction(data, apm_yml_path)"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, "targets = manifest_target_restriction(data)")
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/install/audit_replay.py",
            "        if locked_copy_is_stale(dep, path, lockfile):",
            "        if False:",
        ),
        (
            "src/apm_cli/install/drift.py",
            "        if not locked_copy_holds_commit(lock_dep, candidate, lockfile):",
            "        if not verify_marker(candidate, lock_dep.resolved_commit):",
        ),
        (
            "src/apm_cli/install/orphans.py",
            "def _build_expected_install_paths(",
            "def _second_proof(dep, path):\n"
            "    return _should_skip_redownload(dep, path)\n\n\n"
            "def _build_expected_install_paths(",
        ),
    ],
)
def test_audit_and_install_share_one_copy_validity_owner(path: str, old: str, new: str) -> None:
    """Warm audit and replay prove copies through drift.locked_copy_proof only (#3964)."""
    rule_id = "install-deployment-locked-copy-validity"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


def test_failed_direct_dependency_stops_before_integration() -> None:
    """Dropping the apply barrier lets a failed install deploy untracked files (#3874)."""
    rule_id = "install-deployment-outcome"
    path = "src/apm_cli/install/pipeline.py"
    old = "        if direct_dependency_failed(ctx):"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, "        if False:")
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/install/phases/integrate.py",
            '            "prompts": _root_result["prompts"],',
            '            "installed": int(_local_changed > 0),\n'
            '            "prompts": _root_result["prompts"],',
        ),
        (
            "src/apm_cli/install/template.py",
            "            deltas[k] = int_result[k]\n",
            '            deltas[k] = int_result[k]\n        deltas["installed"] = 1\n',
        ),
    ],
)
def test_install_count_routes_through_outcome_owner(path: str, old: str, new: str) -> None:
    """Root content or a converged package never counts as installed on its own (#4184)."""
    rule_id = "install-deployment-outcome"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/security/trust_fingerprint.py",
            "return compute_native_plugin_pin(plugin_root)",
            "return compute_native_plugin_hash(plugin_root)",
        ),
        (
            "src/apm_cli/security/trust.py",
            "def admit_native_plugin(",
            "def _second_pin(root):\n"
            "    return compute_native_plugin_pin(root)\n\n\n"
            "def admit_native_plugin(",
        ),
    ],
)
def test_native_plugin_pin_is_portable_and_owned(path: str, old: str, new: str) -> None:
    """Approval pins leave the exec bit out and come from one owner."""
    rule_id = "install-deployment-trust-fingerprint"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/core/deployment_ledger.py",
            "trusted = self._trusted_hash(path, targets, self._write_locator)",
            "trusted = self.lockfile_hash(path, self._claims)",
            id="lockfile-hash-authorizes",
        ),
        pytest.param(
            "src/apm_cli/core/deployment_ledger.py",
            "    integrator._overwrite_gate = OverwriteGate(",
            "    integrator._unused_gate = OverwriteGate(",
            id="gate-not-bound",
        ),
        pytest.param(
            "src/apm_cli/integration/prompt_integrator.py",
            "skip, adopted = self._check_adopt_or_skip(",
            "skip, adopted = self._adopt_without_evidence(",
            id="writer-bypasses-owner",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "(gate and gate.authorizes(target_path, rel_path)):",
            "(gate and gate.authorizes(target_path, rel_path)) or True:",
            id="unconditional-write",
        ),
        pytest.param(
            "src/apm_cli/core/deployment_ledger.py",
            "if trusted is not None and compute_file_hash(path) == trusted:",
            "if trusted is not None:",
            id="receipt-binding-without-bytes",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "        kept = self.keeps_unproven_file(",
            "        kept = self.keeps_nothing(",
            id="adopt-adapter-bypasses-owner",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_integrator.py",
            "            elif not self.keeps_edited_output(",
            "            elif not self.keeps_nothing(",
            id="hook-file-bypasses-owner",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_bundle.py",
            "        # An edited copied script is kept like any managed file (#4626).\n"
            "        if integrator.keeps_edited_output(",
            "        if integrator.keeps_nothing(",
            id="hook-script-bypasses-owner",
        ),
        pytest.param(
            "src/apm_cli/integration/canvas_integrator.py",
            "        if self._keeps_edited_bundle(planned",
            "        if self._keeps_nothing(planned",
            id="canvas-bundle-not-left-whole",
        ),
        pytest.param(
            "src/apm_cli/integration/kiro_hook_integrator.py",
            "        if integrator.keeps_edited_output(\n"
            "            target_path,\n"
            "            hook_file,\n"
            "            rel_path,\n"
            "            force,\n"
            "            diagnostics,\n"
            "            target_paths,\n"
            "            expected_content=rendered,\n"
            "        ):\n"
            "            files_skipped += 1\n"
            "            continue\n",
            "        integrator.keeps_edited_output(\n"
            "            target_path,\n"
            "            hook_file,\n"
            "            rel_path,\n"
            "            force,\n"
            "            diagnostics,\n"
            "            target_paths,\n"
            "            expected_content=rendered,\n"
            "        )\n",
            id="gate-result-ignored",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_integrator.py",
            "            elif not self.keeps_edited_output(",
            "            elif True or not self.keeps_edited_output(",
            id="gate-short-circuited",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_bundle.py",
            "def hook_containment_root(",
            "def _refresh_script(source_file: Path, target_file: Path) -> None:\n"
            "    write_seam.copy2(source_file, target_file)\n\n\n"
            "def hook_containment_root(",
            id="new-unguarded-executable-writer",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_bundle.py",
            "def hook_containment_root(",
            "def _refresh_script(source_file: Path, target_file: Path) -> None:\n"
            "    write_seam.rename(source_file, target_file)\n\n\n"
            "def hook_containment_root(",
            id="new-unguarded-executable-rename",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_bundle.py",
            "def hook_containment_root(",
            "def _refresh_script(target_file: Path, data: dict) -> None:\n"
            "    write_seam.write_json_config(target_file, data)\n\n\n"
            "def hook_containment_root(",
            id="new-unguarded-executable-json-config",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_bundle.py",
            "def hook_containment_root(",
            "def _refresh_script(target_file: Path) -> None:\n"
            "    write_seam.open_for_write(target_file).close()\n\n\n"
            "def hook_containment_root(",
            id="new-unguarded-executable-open-for-write",
        ),
        pytest.param(
            "src/apm_cli/integration/kiro_hook_integrator.py",
            "            target_path,\n            hook_file,\n            rel_path,",
            "            hook_file,\n            hook_file,\n            rel_path,",
            id="gate-asks-about-another-path",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_integrator.py",
            "        write_seam.mkdir(json_path.parent, parents=True, exist_ok=True)\n",
            "        write_seam.mkdir(json_path.parent, parents=True, exist_ok=True)\n"
            "        write_seam.copy2(json_path, target_dir / 'run.sh')\n",
            id="executable-copy-in-exempt-function",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_bundle.py",
            "        write_seam.copy2(source_file, checked)\n",
            "        checked = source_file\n        write_seam.copy2(source_file, checked)\n",
            id="destination-rebound-after-gate",
        ),
        pytest.param(
            "src/apm_cli/integration/canvas_integrator.py",
            "            write_seam.copyfile(src, dest)\n",
            "            write_seam.copyfile(dest, src)\n",
            id="canvas-writes-the-unjudged-slot",
        ),
        pytest.param(
            "src/apm_cli/integration/kiro_hook_integrator.py",
            "        atomic_write_text(target_path, rendered, new_file_mode=0o600)\n",
            "        deferred = lambda: atomic_write_text(  # noqa: E731\n"
            "            target_path, rendered, new_file_mode=0o600\n"
            "        )\n"
            "        deferred()\n",
            id="write-deferred-in-a-lambda",
        ),
    ],
)
def test_overwrite_evidence_guard_is_closed_world(path: str, old: str, new: str) -> None:
    """No write path replaces a managed file without receipt or render evidence (#4360, #4626)."""
    rule_id = "install-deployment-overwrite-evidence"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            "    _grant_bundles(allow, bundles)\n    if (successes or bundles) and not user_scope:\n",
            "    if (successes or bundles) and not user_scope:\n",
        ),
        (
            "    pending, bundles, effective, ctx = _pending_set(manifest, logger=logger)\n",
            "    pending, bundles, effective, ctx = [], [], None, None\n",
        ),
        (
            "        bundles = _without_denied_bundles(manifest, user_scope, deny, bundles, "
            "logger=logger)\n",
            "        pass\n",
        ),
    ],
    ids=["all-skips-bundles", "pending-lists-its-own-set", "all-lifts-a-deny"],
)
def test_approve_pending_and_all_share_one_pending_set(old: str, new: str) -> None:
    """#7371: --all approves exactly what --pending lists, through one owner."""
    path = "src/apm_cli/commands/approve.py"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)

    report = run_selected_rules(
        ROOT, ("install-deployment-approve-command",), source_overrides={path: mutated}
    )

    assert report.failures == ()
    assert any("_pending_set" in violation.message for violation in report.violations)


@dataclass(frozen=True)
class MutationCase:
    """One guard's minimal source mutation and the rule that must catch it.

    `old` is a literal fragment of the current file at `path`; `new` replaces
    it (the first occurrence, or every occurrence when `replace_all` is set).
    `intent` records which load-bearing sub-condition the edit kills, so a
    future reader can tell a real regression proof from an incidental edit.
    """

    guard_id: str
    rule_id: str
    path: str
    old: str
    new: str
    intent: str
    replace_all: bool = False


MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="audit-finding-serialization",
        rule_id="audit-primitive-discovery",
        path="src/apm_cli/security/audit_report.py",
        old="items = [finding_to_json(finding) for finding in all_findings]",
        new="items = [bypass_serializer(finding) for finding in all_findings]",
        intent="Ordinary JSON reporting bypasses the canonical single-finding serializer.",
    ),
    MutationCase(
        guard_id="audit-primitive-discovery",
        rule_id="audit-primitive-discovery",
        path="src/apm_cli/security/file_scanner.py",
        old="for surface in primitive_surfaces(project_root, scoped, user_scope=user_scope):",
        new="for surface in ():",
        intent="Automatic audit discovery stops enumerating canonical primitive surfaces.",
    ),
    MutationCase(
        guard_id="contracts-tests-conformance-behavioral-coverage",
        rule_id="contracts-tests-conformance-behavioral-coverage",
        path="tests/spec_conformance/gen_statement.py",
        old='behavioral = [r for r in rows if r.get("kind") == BEHAVIORAL]',
        new="behavioral = list(rows)",
        intent="Conformance status counts text/shape tests as implementation coverage.",
    ),
    MutationCase(
        guard_id="contracts-tests-edit-seam-writers",
        rule_id="contracts-tests-edit-seam-writers",
        path="tests/lifecycle/crash/edit_points.py",
        old='    "apm_cli.core.team_targets:_render": TEAM_SET_WRITE,\n',
        new="",
        intent="An apm.yml writer loses its edit seam: no cell saves against it (Law B, R9).",
    ),
    MutationCase(
        guard_id="contracts-tests-journal-kill-points",
        rule_id="contracts-tests-journal-kill-points",
        path="tests/lifecycle/crash/kill_points.py",
        old='        KillPoint(_MANIFEST, "ManifestJournal.seal", "install-package"),\n',
        new="",
        intent="A journal phase loses its kill point: the crash grid stops killing it (#5515).",
    ),
    MutationCase(
        guard_id="contracts-tests-journey-oracle-owner",
        rule_id="contracts-tests-journey-oracle-owner",
        path="tests/lifecycle/obligation_space.py",
        old="for oracle in sorted(obligation_oracles(journey, step))",
        new='for oracle in step.get("oracles", ())',
        intent="The obligation generator reads a step's hand-listed oracles again (#5510).",
    ),
    MutationCase(
        guard_id="contracts-tests-mutating-command-owner",
        rule_id="contracts-tests-mutating-command-owner",
        path="tests/lifecycle/journeys/test_journeys.py",
        old="        mutating = mutates(args)\n",
        new="        mutating = args[0] in MUTATING_COMMANDS\n",
        intent="The journey runner decides mutating steps apart from oracles.mutates (#5510).",
    ),
    MutationCase(
        guard_id="contracts-tests-shipped-entrypoint-launch",
        rule_id="contracts-tests-shipped-entrypoint-launch",
        path="tests/integration/test_tls_input_startup.py",
        old='[*apm_engine_command, "install"],',
        new='[sys.executable, "-m", ' + '"apm_cli.cli", "install"],',
        intent="A harness starts APM as python -m apm_cli.cli, skipping the shipped entrypoint.",
    ),
    MutationCase(
        guard_id="contracts-tests-taxonomy-classification",
        rule_id="contracts-tests-taxonomy-classification",
        path="tests/quality/taxonomy_inventory_plugin.py",
        old='getattr(module, "pytestmark"',
        new='getattr(module, "pytest_mark"',
        intent="Taxonomy inventory stops reading the canonical module-level pytestmark.",
    ),
    MutationCase(
        guard_id="contracts-tooling-apply-to-placement",
        rule_id="contracts-tooling-apply-to-placement",
        path="src/apm_cli/primitives/parser.py",
        old="from apm_cli.utils.patterns import normalize_apply_to",
        new="from apm_cli.utils.patterns import literal_apply_to_top_level_roots",
        intent="Primitive parser drops its delegation to the applyTo normalization owner.",
    ),
    MutationCase(
        guard_id="contracts-tooling-cached-policy-shape",
        rule_id="contracts-tooling-cached-policy-shape",
        path="src/apm_cli/policy/discovery.py",
        old="_policy_to_dict(policy)",
        new="_policy_to_dict_v2(policy)",
        intent="Policy cache serializer stops routing through the canonical shape helper.",
    ),
    MutationCase(
        guard_id="contracts-tooling-ci-merge-queue-freshness",
        rule_id="contracts-tooling-ci-merge-queue-freshness",
        path="scripts/merge_queue_freshness.py",
        old="return 0 if verdict.fresh else 1",
        new="return 0",
        intent="The freshness alarm reports a bypassed merge queue but never fails.",
    ),
    MutationCase(
        guard_id="contracts-tooling-ci-merge-time-topology",
        rule_id="contracts-tooling-ci-merge-time-topology",
        path="tests/quality/test_ci_topology.py",
        old="    assert not missing, (",
        new="    assert missing or not missing, (",
        intent="The guard stops failing when merge_group waits for a check no merge_group job produces.",
    ),
    MutationCase(
        guard_id="contracts-tooling-ci-shard-file-lists",
        rule_id="contracts-tooling-ci-shard-file-lists",
        path="tests/quality/test_ci_topology.py",
        old="assert not dropped, (",
        new="assert dropped or not dropped, (",
        intent="The shard drift guard stops failing when a file list drops a selected test.",
    ),
    MutationCase(
        guard_id="contracts-tooling-ci-validation-topology",
        rule_id="contracts-tooling-ci-validation-topology",
        path=".github/workflows/ci.yml",
        old="uv run --frozen python -m scripts.ci_selections windows-unit",
        new="uv run --frozen python -m pytest -m windows_compat tests/unit",
        intent="The PR Windows gate falls back to its own windows_compat-only unit selection.",
    ),
    MutationCase(
        guard_id="contracts-tooling-compile-inventory",
        rule_id="registry_delegation.compile_inventory_authority",
        path="src/apm_cli/compilation/inventory.py",
        old='if path != root and (".git" in file_names or ".git" in child_dirs):',
        new="if False:",
        intent="Compile inventory stops identifying nested Git repository boundaries.",
    ),
    MutationCase(
        guard_id="contracts-tooling-dependency-identity",
        rule_id="contracts-tooling-dependency-identity",
        path="src/apm_cli/models/dependency/identity.py",
        old="    key = normalize_package_repo_url(",
        new="    key = canonical_repo_url(",
        intent="Unique-key construction skips the one sanctioned casing-normalization call.",
    ),
    MutationCase(
        guard_id="contracts-tooling-distributed-agents-output",
        rule_id="registry_delegation.compile_inventory_authority",
        path="src/apm_cli/compilation/agents_compiler.py",
        old="deploy_inventory.nested_repository_root_for(agents_path.parent)",
        new="None",
        intent="Distributed AGENTS output stops consulting the shared nested-repository boundary.",
    ),
    MutationCase(
        guard_id="contracts-tooling-frontmatter-yaml",
        rule_id="contracts-tooling-frontmatter-yaml",
        path="src/apm_cli/utils/yaml_io.py",
        old='def load_frontmatter(fd: Any, encoding: str = "utf-8-sig")',
        new='def load_frontmatter(fd: Any, encoding: str = "utf-8")',
        intent="Frontmatter owner loses its BOM-aware utf-8-sig decoding default.",
    ),
    MutationCase(
        guard_id="contracts-tooling-generation-footer",
        rule_id="contracts-tooling-generation-footer",
        path="src/apm_cli/compilation/footer.py",
        old="def build_generation_footer(",
        new="def build_generation_footer_v2(",
        intent="Generated footer owner loses the one canonical builder definition.",
    ),
    MutationCase(
        guard_id="contracts-tooling-governance-evidence",
        rule_id="contracts-tooling-governance-evidence",
        path="scripts/governance/authority.cjs",
        old="authorizes_implementation: false",
        new="authorizes_implementation: true",
        intent="Advisory evidence starts claiming implementation authority.",
    ),
    MutationCase(
        guard_id="contracts-tooling-hook-target-regular-read",
        rule_id="contracts-tooling-lockfile-regular-read",
        path="src/apm_cli/integration/kiro_hook_integrator.py",
        old="existing = read_per_file_hook(target_path, project_root, user_scope=user_scope)",
        new="existing = target_path.read_bytes() if target_path.exists() else None",
        intent="A per-file hook target is read with a blocking open again (#5626).",
    ),
    MutationCase(
        guard_id="contracts-tooling-kept-note-owner",
        rule_id="contracts-tooling-kept-note-owner",
        path="src/apm_cli/install/phases/cleanup.py",
        old='ctx.diagnostics.warn(kept_note(f"{subject} of {key}", reason, step), package=key)',
        new='ctx.diagnostics.warn(f"Kept {subject} of {key}: {reason}.", package=key)',
        intent="A kept-item notice is spelled by hand and drops its next step.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lifecycle-policy-errors",
        rule_id="contracts-tooling-lifecycle-policy-errors",
        path="src/apm_cli/core/lifecycle_scripts.py",
        old=(
            '        _logger.debug("Lifecycle org-policy check failed", exc_info=True)\n'
            '        suppressed_reason = "org policy could not be enforced"\n'
        ),
        new='        _logger.debug("Lifecycle org-policy check failed", exc_info=True)\n',
        intent="An org-policy read error lets lifecycle scripts fire with the org ceiling unread.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lifecycle-script-gate",
        rule_id="contracts-tooling-lifecycle-script-gate",
        path="src/apm_cli/commands/lifecycle.py",
        old="    runner = build_runner_from_context(verbose=verbose, project_root=project_root, events=(event,))",
        new="    runner = LifecycleScriptRunner(scripts=matching, verbose=verbose, project_root=project_root)",
        intent="lifecycle test --execute fires scripts the script gate would withhold.",
    ),
    MutationCase(
        guard_id="contracts-tooling-linter-cache-content-key",
        rule_id="contracts-tooling-linter-cache-content-key",
        path="scripts/architecture_linter/session_cache.py",
        old="return (relative_path, content_digest(text), self.linter_digest, token)",
        new="return (relative_path, relative_path, self.linter_digest, token)",
        intent="Session facts ignore source content, so an override reuses stale facts.",
    ),
    MutationCase(
        guard_id="contracts-tooling-linter-cache-parse-once",
        rule_id="contracts-tooling-linter-cache-parse-once",
        path="scripts/architecture_linter/facts.py",
        old="reused = self.session.lookup_facts(key)",
        new="reused = None",
        intent="The facts provider skips the session and re-parses content it already built.",
    ),
    MutationCase(
        guard_id="contracts-tooling-local-identity",
        rule_id="contracts-tooling-local-identity",
        path="src/apm_cli/deps/reachability.py",
        old="                ref = transitive_local_identity(",
        new="                ref = replace(",
        intent="The reachability walk re-keys a local edge itself instead of calling the owner.",
    ),
    MutationCase(
        guard_id="contracts-tooling-local-path-anchor",
        rule_id="contracts-tooling-local-path-anchor",
        path="src/apm_cli/install/sources.py",
        old="        base_dir = local_dep_base_dir(",
        new=(
            "        base_dir = (ctx.scope is not InstallScope.USER"
            " or Path(dep_ref.local_path).is_absolute()) and dict("
        ),
        intent="Local sources re-decide the user-scope anchor instead of calling the owner.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lock-commit-backstop",
        rule_id="contracts-tooling-lock-commit-backstop",
        path="src/apm_cli/deps/git_reference_resolver.py",
        old="        backend = backend_for(dep_ref, host.auth_resolver, fallback_host=target_host)\n",
        new=(
            "        backend = backend_for(dep_ref, host.auth_resolver, fallback_host=target_host)\n"
            "        if not backend.is_github_family:\n"
            "            return None\n"
        ),
        intent="A non-GitHub host's indeterminate commit is again locked without a commit (R63).",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-generator-gate",
        rule_id="contracts-tooling-lockfile-generator-gate",
        path="src/apm_cli/commands/pack.py",
        old='check_current_cli(project_root, command="apm pack")',
        new="pass",
        intent="apm pack stops refusing a lockfile written by a newer APM.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-generator-stamp",
        rule_id="contracts-tooling-lockfile-generator-stamp",
        path="src/apm_cli/deps/lockfile.py",
        old="            self.apm_version = installed_apm_version()\n",
        new="            pass\n",
        intent="Lockfile writes stop recording the running APM, so older CLIs accept them.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-read",
        rule_id="contracts-tooling-lockfile-read",
        path="src/apm_cli/deps/lockfile.py",
        old="    if read_only:\n",
        new="    if False and read_only:\n",
        intent="Read-only lockfile resolution stops guarding the mutating migration path.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-regular-read",
        rule_id="contracts-tooling-lockfile-regular-read",
        path="src/apm_cli/deps/lockfile_regular.py",
        old="open_regular_file(path, follow_links=True)",
        new="open_regular_file(path, follow_links=False)",
        intent="The lockfile reader starts refusing links, changing lockfile link policy.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-regular-routes",
        rule_id="contracts-tooling-lockfile-regular-read",
        path="src/apm_cli/deps/lockfile_generator.py",
        old="        return read_lockfile_text(path)\n",
        new='        return path.read_text(encoding="utf-8")\n',
        intent="The entry gate reads the lockfile with a blocking open again (#5619).",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-regular-scan",
        rule_id="contracts-tooling-lockfile-regular-read",
        path="src/apm_cli/commands/outdated.py",
        old="    lockfile = LockFile.read(lockfile_path)\n",
        new='    lockfile = LockFile.from_yaml(lockfile_path.read_text(encoding="utf-8"))\n',
        intent="A command reads apm.lock.yaml raw, outside the owner, and blocks on a FIFO (#5666).",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-regular-write",
        rule_id="contracts-tooling-lockfile-regular-read",
        path="src/apm_cli/deps/lockfile.py",
        old="    refuse_non_regular(path)\n",
        new="    pass\n",
        intent="The writer replaces a FIFO at apm.lock.yaml with a regular file.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-symlink-write-guard",
        rule_id="contracts-tooling-lockfile-symlink-write-guard",
        path="src/apm_cli/deps/lockfile.py",
        old="def ensure_lockfile_writable(",
        new="def _ensure_lockfile_writable(",
        intent="Lockfile symlink write guard loses its canonical public definition.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-timestamp",
        rule_id="contracts-tooling-lockfile-timestamp",
        path="src/apm_cli/integration/mcp_integrator.py",
        old="_log = logging.getLogger(__name__)",
        new="_log = logging.getLogger(__name__)\nMCPIntegrator.generated_at = None",
        intent="An MCP consumer writes lockfile timestamp metadata outside its owner.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-timestamp-constructor",
        rule_id="contracts-tooling-lockfile-timestamp-constructor",
        path="src/apm_cli/integration/mcp_integrator.py",
        old="_log = logging.getLogger(__name__)",
        new=(
            "_log = logging.getLogger(__name__)\nLockFile(generated_at='2026-01-01T00:00:00+00:00')"
        ),
        intent="An MCP consumer sets timestamp metadata through the LockFile constructor.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-timestamp-fallback",
        rule_id="contracts-tooling-lockfile-timestamp-fallback",
        path="src/apm_cli/bundle/agent_plugin_exporter.py",
        old="import os",
        new='import os\n\nos.environ.get("SOURCE_DATE_EPOCH")',
        intent="An Agent Plugin consumer reimplements the reproducible timestamp fallback.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-write-authority",
        rule_id="contracts-tooling-lockfile-write-authority",
        path="src/apm_cli/commands/compile/cli.py",
        old="@lockfile_writer(LockfileWriter.COMPILE)\n",
        new="",
        intent="apm compile persists the lockfile without opening its writer scope.",
    ),
    MutationCase(
        guard_id="contracts-tooling-marketplace-policy-source",
        rule_id="contracts-tooling-marketplace-policy-source",
        path="src/apm_cli/policy/policy_checks.py",
        old="    deps = [policy_source(dep, verified) for dep in deps]\n",
        new="",
        intent="Audit judges dependencies.allow on the synthetic marketplace identity (#6611).",
    ),
    MutationCase(
        guard_id="contracts-tooling-native-lifecycle-evidence",
        rule_id="contracts-tooling-native-lifecycle-evidence",
        path="scripts/check_lifecycle_evidence.py",
        old="plugins=[plugin]",
        new="plugins=[]",
        intent="Native lifecycle execution disconnects pytest from the fresh subprocess observer.",
    ),
    MutationCase(
        guard_id="contracts-tooling-policy-content-hash",
        rule_id="contracts-tooling-policy-content-hash",
        path="src/apm_cli/policy/discovery.py",
        old="actual_hex = compute_policy_hash(raw_bytes, algo)",
        new="actual_hex = _local_policy_hash(raw_bytes, algo)",
        intent="Policy verification bypasses the canonical SHA-2 digest owner.",
    ),
    MutationCase(
        guard_id="contracts-tooling-policy-identity",
        rule_id="contracts-tooling-policy-identity",
        path="src/apm_cli/policy/matcher.py",
        old=(
            "                name, case_insensitive_prefix_segments=prefix\n"
            "            )\n"
            "            index._names"
        ),
        new=(
            "                name, case_insensitive_prefix_segments=0\n"
            "            )\n"
            "            index._names"
        ),
        intent="Policy index construction ignores the source-owned casing prefix.",
    ),
    MutationCase(
        guard_id="contracts-tooling-project-yaml-write-delegation",
        rule_id="contracts-tooling-project-yaml-write-delegation",
        path="src/apm_cli/utils/yaml_io.py",
        old="    atomic_write_text(\n",
        new="    write_text_lf(\n",
        intent="The atomic project YAML writer bypasses the canonical atomic writer.",
    ),
    MutationCase(
        guard_id="contracts-tooling-python-artifact-membership",
        rule_id="contracts-tooling-python-artifact-membership",
        path="src/apm_cli/install/deployed_paths.py",
        old="is_generated_python_artifact(relative)",
        new="False",
        intent="Skill lockfile inventory stops excluding generated Python artifacts.",
    ),
    MutationCase(
        guard_id="contracts-tooling-recreated-root-proof-every-os",
        rule_id="contracts-tooling-recreated-root-proof-every-os",
        path="src/apm_cli/install/mcp/write_receipts.py",
        old="        if not _same_installation(session, data):",
        new=(
            "        if not deployment_ledger._ROOT_DEVICE_REBIND_SUPPORTED or "
            "not _same_installation(session, data):"
        ),
        intent="The MCP recreated-root proof is switched off on Windows again (#6332).",
    ),
    MutationCase(
        guard_id="contracts-tooling-remediation-advice",
        rule_id="contracts-tooling-remediation-advice",
        path="src/apm_cli/commands/experimental.py",
        old='logger.progress("Tip: apm experimental enable <name>")',
        new="logger.progress(\"Run 'apm install' to restore the deployed files\")",
        intent="A command spells remediation advice outside the catalog owner.",
    ),
    MutationCase(
        guard_id="contracts-tooling-remediation-drift-kinds",
        rule_id="contracts-tooling-remediation-drift-kinds",
        path="src/apm_cli/core/remediation.py",
        old='        "unrecorded": RESYNC_UNRECORDED,\n',
        new="",
        intent="An emitted drift kind loses its remediation row.",
    ),
    MutationCase(
        guard_id="contracts-tooling-remediation-part-importers",
        rule_id="contracts-tooling-remediation-part-importers",
        path="src/apm_cli/install/deployable_source_plan.py",
        old="from apm_cli.core.remediation import AGENT_SOURCE_SYMLINKED",
        new="from apm_cli.core.remediation_install_policy import AGENT_SOURCE_SYMLINKED",
        intent="A caller imports a catalog part directly instead of the owner.",
    ),
    MutationCase(
        guard_id="contracts-tooling-required-graph-routing",
        rule_id="contracts-tooling-required-graph-routing",
        path="src/apm_cli/policy/policy_checks.py",
        old='evidence=LockEvidence(project_root / "apm_modules"),',
        new="evidence=None,",
        intent="Audit judges dependencies.require on direct dependencies, bypassing the graph owner.",
    ),
    MutationCase(
        guard_id="contracts-tooling-root-context-regular-read",
        rule_id="contracts-tooling-lockfile-regular-read",
        path="src/apm_cli/compilation/user_root_context.py",
        old="existing = read_compiled_root(output_path)",
        new='existing = output_path.read_text(encoding="utf-8")',
        intent="Compile reads a user-root context file with a blocking open again (#5627).",
    ),
    MutationCase(
        guard_id="contracts-tooling-root-context-write-eligibility",
        rule_id="contracts-tooling-root-context-write-eligibility",
        path="src/apm_cli/compilation/agents_compiler.py",
        old="def _hand_authored_root_context_blocks_write(",
        new="def _hand_authored_root_context_blocks_write_disabled(",
        intent="Root context writes lose the canonical hand-authored ownership gate.",
    ),
    MutationCase(
        guard_id="contracts-tooling-source-replacements",
        rule_id="contracts-tooling-source-replacements",
        path="src/apm_cli/models/dependency/replacement.py",
        old="return (self.host, self.port, self.repo_url, self.subpath)",
        new="return ('github.com', None, self.repo_url, self.subpath)",
        intent="Root replacement matching becomes host- and endpoint-blind.",
    ),
    MutationCase(
        guard_id="contracts-tooling-strip-charset",
        rule_id="contracts-tooling-strip-charset",
        path="src/apm_cli/models/dependency/reference.py",
        old='part.removesuffix(".git")',
        new='part.rstrip(".git")',
        intent="Repository segment validation strips a .git character set again (#3715).",
    ),
    MutationCase(
        guard_id="contracts-tooling-update-plan-recorded-ref",
        rule_id="contracts-tooling-update-plan-recorded-ref",
        path="src/apm_cli/install/plan.py",
        old="        new_ref = _recorded_ref(dep, old, new_ref)",
        new="        new_ref = new_ref or None",
        intent="Update plans compare the resolver's default-branch name with the recorded ref.",
    ),
    MutationCase(
        guard_id="contracts-tooling-vcs-metadata-membership",
        rule_id="contracts-tooling-vcs-metadata-membership",
        path="src/apm_cli/install/phases/local_content.py",
        old="        if is_vcs_metadata_name(entry.name):\n",
        new='        if entry.name == ".git":\n',
        intent="The local package copy excludes .git with its own literal, not the gate predicate.",
    ),
    MutationCase(
        guard_id="contracts-tooling-yaml-roundtrip-bom",
        rule_id="contracts-tooling-yaml-roundtrip-bom",
        path="src/apm_cli/install/manifest_journal.py",
        old="journal.publish(yaml_roundtrip_for(path, data))",
        new="journal.publish(yaml_roundtrip_to_str(data))",
        intent="The journaled apm.yml write renders without the BOM keeper and drops the BOM.",
    ),
    MutationCase(
        guard_id="hooks-integrations-body-description",
        rule_id="hooks-integrations-body-description",
        path="src/apm_cli/integration/agent_integrator.py",
        old="    return body_description(body, headings_only=True) or name",
        new=(
            '    first = next((line.strip() for line in body.splitlines() if line.strip()), "")\n'
            '    return first.lstrip("#").strip() or name'
        ),
        intent="The Codex agent derives its description from the first line again.",
    ),
    MutationCase(
        guard_id="hooks-integrations-claude-mcp-paths",
        rule_id="mutation_writes.claude_mcp_paths",
        path="src/apm_cli/integration/mcp_integrator.py",
        old="claude_cfg = ClaudeClientAdapter.resolve_user_claude_json_path(unresolved_cfg)",
        new='claude_cfg = Path.home() / ".claude.json"',
        intent="Claude user cleanup bypasses the adapter-selected profile path.",
    ),
    MutationCase(
        guard_id="hooks-integrations-copilot-cli-mcp-paths",
        rule_id="mutation_writes.copilot_cli_mcp_paths",
        path="src/apm_cli/adapters/client/copilot.py",
        old='resolve_user_root("copilot") / "mcp-config.json"',
        new='Path.home() / ".copilot" / "mcp-config.json"',
        intent="Copilot adapter bypasses the owner-selected COPILOT_HOME user root.",
    ),
    MutationCase(
        guard_id="hooks-integrations-hook-command-vocabulary",
        rule_id="mutation_writes.hook_command_vocabulary",
        path="src/apm_cli/integration/hook_command_paths.py",
        old="PLUGIN_ROOT_NAMES = (",
        new="PLUGIN_ROOT_NAMES_EXTRA = (",
        intent="Plugin-root hook command vocabulary loses its canonical constant.",
    ),
    MutationCase(
        guard_id="hooks-integrations-hook-containment-root",
        rule_id="mutation_writes.hook_containment_root",
        path="src/apm_cli/integration/hook_bundle.py",
        old="    containment = hook_containment_root(target, project_root)",
        new="    containment = project_root",
        intent="Hook bundle copies re-decide their containment root instead of asking the owner.",
    ),
    MutationCase(
        guard_id="hooks-integrations-hook-root-rule",
        rule_id="mutation_writes.hook_root_rule_owner",
        path="src/apm_cli/install/local_bundle_hooks.py",
        old="        reached = root_key(root) in created or hook_writer_reaches(\n",
        new="        reached = not (merge and merge.require_dir) or hook_writer_reaches(\n",
        intent="The user-scope hook plan re-derives the root rule instead of asking the owner.",
    ),
    MutationCase(
        guard_id="hooks-integrations-jetbrains-mcp-path",
        rule_id="mutation_writes.jetbrains_mcp_path",
        path="src/apm_cli/adapters/client/intellij.py",
        old="def _intellij_config_dir(",
        new="def _intellij_config_dir_impl(",
        intent="JetBrains MCP config-path owner no longer defines the single resolver.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-config-key-derivation",
        rule_id="mutation_writes.mcp_config_key_derivation",
        path="src/apm_cli/adapters/client/base.py",
        old="def determine_config_key(",
        new="def _derive_config_key(",
        intent="MCPClientAdapter loses the canonical config-key derivation definition.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-config-link-policy",
        rule_id="mutation_writes.mcp_config_link_policy",
        path="src/apm_cli/adapters/client/codex.py",
        old="        if self._config_is_linked():\n            raise OSError",
        new="        if False:\n            raise OSError",
        intent="The Codex writer drops its link check and replaces a symlinked config.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-declaration-scope",
        rule_id="mutation_writes.mcp_declaration_scope",
        path="src/apm_cli/integration/mcp_config_view.py",
        old="root.get_all_mcp_dependencies()",
        new="root.get_mcp_deps()",
        intent="MCP config view stops deriving scope from the aggregated declaration owner.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-env-prompt-owner",
        rule_id="mutation_writes.mcp_env_prompt_owner",
        path="src/apm_cli/registry/operations.py",
        old="        if not env_prompts_allowed():\n",
        new="        if not os.sys.stdin.isatty():\n",
        intent="The registry collector reads the TTY itself instead of asking the prompt owner.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-env-reference-owner",
        rule_id="mutation_writes.mcp_env_reference_owner",
        path="src/apm_cli/adapters/client/gemini.py",
        old="    def _resolve_environment_variables(self, env_vars, env_overrides=None):\n",
        new=(
            "    _supports_runtime_env_substitution: bool = False\n\n"
            "    def _resolve_environment_variables(self, env_vars, env_overrides=None):\n"
        ),
        intent="Gemini pins install-time resolution again instead of reading its row.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-json-config-write",
        rule_id="mutation_writes.mcp_json_config_write",
        path="src/apm_cli/adapters/client/vscode.py",
        old="self._write_json_config(Path(config_path), new_config, shared=True)",
        new='open(config_path, "w").write(json.dumps(new_config))',
        intent="An adapter serializes MCP JSON straight to a file instead of the owner writer.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-json-config-writer",
        rule_id="mutation_writes.mcp_json_config_writer",
        path="src/apm_cli/utils/json_config.py",
        old="normalize_line_endings=False",
        new="normalize_line_endings=True",
        intent="The MCP JSON config owner rewrites a user's CRLF file with LF line endings.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-omission-evidence",
        rule_id="mutation_writes.mcp_omission_evidence",
        path="src/apm_cli/integration/mcp_config_view.py",
        old='"dependency": dependency.get_unique_key(),',
        new='"dependency": dependency.name,',
        intent="Omission evidence binds only a display name instead of canonical dependency identity.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-package-launcher",
        rule_id="mutation_writes.mcp_package_launcher",
        path="src/apm_cli/adapters/client/base.py",
        old='_REGISTRY_TYPE_ALIASES = {"oci": "docker"}',
        new='_REGISTRY_TYPE_ALIASES = {"oci": "podman"}',
        intent="Shared adapter loses the canonical OCI-to-docker launcher alias.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-passthrough-denylist",
        rule_id="mutation_writes.mcp_passthrough_denylist",
        path="src/apm_cli/models/dependency/mcp.py",
        old='        "environment",\n',
        new="",
        intent="Shared MCP model stops denying the OpenCode environment alias.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-remote-shape-table",
        rule_id="mutation_writes.mcp_remote_shape_table",
        path="src/apm_cli/adapters/client/antigravity.py",
        old='    remote_shape = remote_shape_row("antigravity")\n',
        new="",
        intent="Antigravity silently inherits Gemini's remote shape row (httpUrl).",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-remote-transport-normalization",
        rule_id="mutation_writes.mcp_remote_transport_normalization",
        path="src/apm_cli/adapters/client/kiro.py",
        old="remote, runtime_label=self._client_label, server_name=server_name",
        new='{"transport": remote.get("transport_type")}, runtime_label=self._client_label',
        intent="Kiro re-derives the remote transport from the raw legacy key.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-required-marker",
        rule_id="mutation_writes.mcp_required_marker",
        path="src/apm_cli/adapters/client/gemini.py",
        old="    required = registry_required_marker(entry)\n",
        new='    required = entry.get("is_required", entry.get("isRequired"))\n',
        intent="Gemini re-reads two marker spellings in its own precedence instead of asking the owner.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-server-table-shape",
        rule_id="mutation_writes.mcp_server_table_shape",
        path="src/apm_cli/adapters/client/copilot.py",
        old="servers = object_server_table(current, self.mcp_servers_key) or {}",
        new="servers = current.get(self.mcp_servers_key) or {}",
        intent="An adapter reads a list MCP server table as entries again (#5653).",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-target-selection",
        rule_id="mutation_writes.mcp_target_selection",
        path="src/apm_cli/integration/mcp_integrator_install.py",
        old="manifest_target_restriction(apm_config)",
        new="manifest_target_restrictions(apm_config)",
        intent="MCP install adapter stops parsing targets through the manifest owner.",
    ),
    MutationCase(
        guard_id="hooks-integrations-native-instruction-projection",
        rule_id="hooks-integrations-native-instruction-projection",
        path="src/apm_cli/integration/instruction_integrator.py",
        old="plan = self._prepare_rule_plan([source], rules_dir, mapping.extension, mapping.format_id)",
        new="plan = self._local_rule_plan([source], rules_dir, mapping.extension, mapping.format_id)",
        intent="Native coverage stops sharing the install filename and content projection.",
    ),
    MutationCase(
        guard_id="hooks-integrations-neutral-hook-contract",
        rule_id="mutation_writes.neutral_hook_contract",
        path="src/apm_cli/integration/hook_integrator.py",
        old="def _deploy_root_for_hook_rewrite(",
        new="def _deploy_root_for_rewrite_impl(",
        intent="HookIntegrator stops owning the neutral hook rewrite-scope resolver.",
    ),
    MutationCase(
        guard_id="hooks-integrations-opencode-enabled-intent",
        rule_id="mutation_writes.opencode_enabled_intent",
        path="src/apm_cli/models/dependency/mcp.py",
        old="return self.enabled is not _ENABLED_UNSET",
        new="return bool(self.enabled)",
        intent="Explicit false and null become omission instead of manifest intent.",
    ),
    MutationCase(
        guard_id="hooks-integrations-plugin-root-render",
        rule_id="mutation_writes.plugin_root_render",
        path="src/apm_cli/adapters/client/copilot.py",
        old="raw = self._self_defined_stdio(server_info)",
        new='raw = server_info.get("_raw_stdio")',
        intent="An adapter reads raw stdio directly, writing ${CLAUDE_PLUGIN_ROOT} unrendered.",
    ),
    MutationCase(
        guard_id="hooks-integrations-sidecar-rebuild-owner",
        rule_id="mutation_writes.sidecar_rebuild_owner",
        path="src/apm_cli/integration/hook_source_cleanup.py",
        old="sidecar_out = rebuilt(hooks, kept)",
        new="sidecar_out = extract_apm_source_sidecar(hooks)",
        intent="Cleanup rebuilds the sidecar itself and drops another owner's kept record (R179).",
    ),
    MutationCase(
        guard_id="hooks-integrations-user-hook-home-reference",
        rule_id="mutation_writes.user_hook_home_reference",
        path="src/apm_cli/integration/hook_integrator.py",
        old="            if home_reference is None:\n",
        new='            if home_reference is None or os.name == "nt":\n',
        intent="The hook rewriter gates home anchoring on the host OS, not the capability.",
    ),
    MutationCase(
        guard_id="hooks-integrations-user-root-scope",
        rule_id="mutation_writes.user_root_scope",
        path="src/apm_cli/integration/targets.py",
        old="include_scoped_in_user_root_context: bool = False",
        new="include_scoped_in_user_root_context: bool = True",
        intent="TargetProfile flips the user-root scoped-instruction eligibility default.",
    ),
    MutationCase(
        guard_id="install-deployment-agent-render-then-adopt",
        rule_id="install-deployment-agent-render-then-adopt",
        path="src/apm_cli/integration/agent_integrator.py",
        old="expected_content=rendered,",
        new="expected_content=None,",
        intent="Agent adoption compares the raw source instead of the rendered text (#3722).",
    ),
    MutationCase(
        guard_id="install-deployment-approval-store-identity",
        rule_id="install-deployment-approval-store-identity",
        path="src/apm_cli/commands/approve.py",
        old=(
            "    packages = _canonical_specs(manifest, _bundle_paths_as_keys(manifest, packages, user_scope))\n"
            "    allow, deny = _load_store(manifest, user_scope, migrate_legacy=False)"
        ),
        new=(
            "    packages = _bundle_paths_as_keys(manifest, packages, user_scope)\n"
            "    allow, deny = _load_store(manifest, user_scope, migrate_legacy=False)"
        ),
        intent="apm deny keys the store by the raw install spec instead of the package identity.",
    ),
    MutationCase(
        guard_id="install-deployment-approve-command",
        rule_id="install-deployment-approve-command",
        path="src/apm_cli/integration/mcp_config_view.py",
        old="    approve = approve_command(package, user_scope=user_scope)",
        new='    approve = f"apm approve {package}"',
        intent="A user-scope parked MCP notice prints an approve command that cannot work there.",
    ),
    MutationCase(
        guard_id="install-deployment-approved-bytes",
        rule_id="install-deployment-approved-bytes",
        path="src/apm_cli/security/trust.py",
        old="        return HookFileAdmission(self._ctx, self._keys, self._path, seal=True)\n",
        new="        return HookFileAdmission(self._ctx, self._keys, self._path, seal=False)\n",
        intent="The write-time hook admission judges the disk again, not the sealed bytes.",
    ),
    MutationCase(
        guard_id="install-deployment-audit-replay",
        rule_id="install-deployment-audit-replay",
        path="src/apm_cli/install/audit_replay.py",
        old="def prepare_ci_audit_replay(",
        new="def prepare_ci_audit_replay_disabled(",
        intent="CI audit scratch materialization loses its canonical entry point.",
    ),
    MutationCase(
        guard_id="install-deployment-base-integrator",
        rule_id="install-deployment-base-integrator",
        path="src/apm_cli/integration/base_integrator.py",
        old="    def check_collision(",
        new="    def check_collision_disabled(",
        intent="BaseIntegrator drops a mandatory file-level deploy/sync/cleanup method.",
    ),
    MutationCase(
        guard_id="install-deployment-bundle-admission-owner",
        rule_id="install-deployment-bundle-admission-owner",
        path="src/apm_cli/commands/pack.py",
        old="            admit=apm_bundle_admission(Path(output), logger, dry_run=dry_run),\n",
        new="            admit=lambda candidate: None,\n",
        intent="apm unpack deploys a bundle without the shared bundle admission owner.",
    ),
    MutationCase(
        guard_id="install-deployment-bundle-compile-staging",
        rule_id="install-deployment-bundle-compile-staging",
        path="src/apm_cli/install/local_bundle_handler.py",
        old='staged_instructions = result.get("staged_files", [])',
        new=('staged_instructions = [f for f in deployed if "/.apm/instructions/" in f]'),
        intent="Bundle install re-derives staged instructions from deployed claim paths.",
    ),
    MutationCase(
        guard_id="install-deployment-bundle-markdown-recheck-once",
        rule_id="install-deployment-bundle-markdown-recheck-once",
        path="src/apm_cli/install/services.py",
        old="    pack_files = _deployable_pack_files(bundle_info)\n",
        new="    pack_files = _deployable_pack_files(bundle_info)\n"
        "    retire_unadmitted_bundle_markdown(project_root, targets, allow_executables)\n",
        intent="A bundle deploy runs a second Markdown hook retirement, so each "
        "diagnostic prints twice (#6469).",
    ),
    MutationCase(
        guard_id="install-deployment-bundle-native-layout",
        rule_id="install-deployment-bundle-native-layout",
        path="src/apm_cli/install/local_bundle_paths.py",
        old="if mapping is not None:",
        new='if target.name == "copilot" and mapping is not None:',
        intent="Local bundle routing branches on target names instead of target primitives.",
    ),
    MutationCase(
        guard_id="install-deployment-bundle-server-name-owner",
        rule_id="install-deployment-bundle-server-name-owner",
        path="src/apm_cli/install/local_bundle_handler.py",
        old="        _refuse_bundle_owner_conflicts(bundle_info, bundle_mcp_deps, bundle_lsp_deps, global_)\n",
        new="",
        intent="The local bundle install deploys before it refuses a server name owned by "
        "another dependency, so a refused install leaves files behind (#7232).",
    ),
    MutationCase(
        guard_id="install-deployment-bundle-user-scope-root",
        rule_id="install-deployment-bundle-user-scope-root",
        path="src/apm_cli/install/local_bundle_handler.py",
        old="    return get_apm_dir(InstallScope.USER if user_scope else InstallScope.PROJECT)\n",
        new="    return Path.home() if user_scope else Path.cwd()\n",
        intent="A -g local bundle keeps its lock under the home directory instead of APM_HOME.",
    ),
    MutationCase(
        guard_id="install-deployment-carry-equivalence",
        rule_id="install-deployment-carry-equivalence",
        path="src/apm_cli/install/target_warnings.py",
        old="uncarried_primitives(target, PRIMITIVE_CARRIERS)",
        new="[k for k in PRIMITIVE_CARRIERS if not target_supports_primitive(target, k)]",
        intent="The unsupported-primitive warning re-derives carriage from declared primitives.",
    ),
    MutationCase(
        guard_id="install-deployment-claude-agents-md-routing",
        rule_id="install-deployment-claude-agents-md-routing",
        path="src/apm_cli/integration/instruction_integrator.py",
        old="            if routes_to_agents_md(",
        new="            if True or routes_to_agents_md(",
        intent="Install widens Claude routing beyond the owner's verdict.",
    ),
    MutationCase(
        guard_id="install-deployment-cleanup-ownership-release",
        rule_id="install-deployment-cleanup-ownership-release",
        path="src/apm_cli/integration/cleanup.py",
        old="release = user_content_only and not failed_path_retained",
        new="release = user_content_only",
        intent="A skill directory left only for user content pins its removed owner again.",
    ),
    MutationCase(
        guard_id="install-deployment-cleanup-retains-kept-members",
        rule_id="install-deployment-cleanup-retains-kept-members",
        path="src/apm_cli/install/phases/cleanup.py",
        old="                stale -= set(kept)\n",
        new="                stale -= set()\n",
        intent="Cleanup drops the integrate phase's skip set and deletes a kept member.",
    ),
    MutationCase(
        guard_id="install-deployment-cleanup-spelling-aliases",
        rule_id="install-deployment-cleanup-spelling-aliases",
        path="src/apm_cli/integration/cleanup.py",
        old="        return (key, *self._spellings.aliases(key, self._deploy_root))\n",
        new="        return (key,)\n",
        intent="Consent stops pooling case-variant spellings, so one file reads as two claims.",
    ),
    MutationCase(
        guard_id="install-deployment-cleanup-target-roots",
        rule_id="install-deployment-cleanup-target-roots",
        path="src/apm_cli/integration/base_integrator.py",
        old="            else _target_root_dirs(stop_resolved)\n",
        new="            else frozenset()\n",
        intent="Empty-parent cleanup stops protecting target roots, so retiring a file removes .github/.",
    ),
    MutationCase(
        guard_id="install-deployment-codex-agent-link-resolution",
        rule_id="install-deployment-codex-agent-link-resolution",
        path="src/apm_cli/integration/agent_integrator.py",
        old="resolve_links=self.resolve_links,",
        new="resolve_links=None,",
        intent="Codex agent conversion bypasses the shared link resolver again.",
    ),
    MutationCase(
        guard_id="install-deployment-command-render-then-adopt",
        rule_id="install-deployment-command-render-then-adopt",
        path="src/apm_cli/integration/command_integrator.py",
        old=(
            "expected_content=self._rendered_command(\n"
            "                    prompt_file, target_path, mapping, target.name\n"
            "                ),"
        ),
        new="expected_content=None,",
        intent="Command adoption compares the raw prompt instead of the rendered command.",
    ),
    MutationCase(
        guard_id="install-deployment-consumer-manifest-rewrite",
        rule_id="install-deployment-consumer-manifest-rewrite",
        path="src/apm_cli/install/mcp/writer.py",
        old="dump_yaml_roundtrip(data, apm_yml_path)",
        new="dump_yaml(data, apm_yml_path)",
        intent="apm install --mcp strips user comments from apm.yml again.",
    ),
    MutationCase(
        guard_id="install-deployment-deploy-write-seam",
        rule_id="install-deployment-deploy-write-seam",
        path="src/apm_cli/integration/agent_integrator.py",
        old="from apm_cli.integration.write_seam import write_text_lf",
        new="from apm_cli.utils.atomic_io import write_text_lf",
        intent="An integrator writes deploy files without the seam the transaction journals.",
    ),
    MutationCase(
        guard_id="install-deployment-diff-apply-personal-proof",
        rule_id="install-deployment-diff-apply-personal-proof",
        path="src/apm_cli/install/diff_apply_personal.py",
        old="    from apm_cli.cache.deploy_store import record_matches\n",
        new=("    def record_matches(record, lock_hashes):\n        return bool(record)\n"),
        intent="The personal proof builds its own matcher, so the lock no longer binds "
        "the team's files on an overlay replay (#6616 (B)).",
    ),
    MutationCase(
        guard_id="install-deployment-drift-claim-classification",
        rule_id="install-deployment-drift-claim-classification",
        path="src/apm_cli/install/drift.py",
        old="unmanaged = unmanaged_skill or claims.unclaimed(rel)",
        new="unmanaged = unmanaged_skill",
        intent="Audit reports an unclaimed differing file as a managed local edit.",
    ),
    MutationCase(
        guard_id="install-deployment-effective-selection",
        rule_id="install-deployment-effective-selection",
        path="src/apm_cli/commands/uninstall/engine.py",
        old="                    skill_subset=selection.skill_subset,\n",
        new="",
        intent="Uninstall re-integrates survivors without their effective skill selection.",
    ),
    MutationCase(
        guard_id="install-deployment-executable-item-admission",
        rule_id="install-deployment-executable-item-admission",
        path="src/apm_cli/security/executables.py",
        old="return entry.get(exec_type, False) is True",
        new="return bool(entry.get(exec_type, False))",
        intent="A pinned item map reads as a type-level grant for any content.",
    ),
    MutationCase(
        guard_id="install-deployment-executable-trust-context",
        rule_id="install-deployment-executable-trust-context",
        path="src/apm_cli/security/executables.py",
        old="def exec_trust_context_for_project(",
        new="def exec_trust_context_for_project_disabled(",
        intent="Executable trust loses its canonical project-context resolver.",
    ),
    MutationCase(
        guard_id="install-deployment-explicit-policy-source-owner",
        rule_id="install-deployment-explicit-policy-source-owner",
        path="src/apm_cli/policy/explicit_source.py",
        old="inheritance.merge_policies(discovered.policy, explicit.policy)",
        new="inheritance.merge_policies(explicit.policy, discovered.policy)",
        intent="The explicit --policy source becomes the parent and can loosen org policy.",
    ),
    MutationCase(
        guard_id="install-deployment-filesystem-locality",
        rule_id="install-deployment-filesystem-locality",
        path="src/apm_cli/utils/atomic_io.py",
        old="    if not names or not filesystem_is_local(folder):\n",
        new="    if not names or not ctypes.windll.kernel32.GetDriveTypeW(str(folder)):\n",
        intent="The staging cleanup decides filesystem locality itself instead of asking stat_token.",
    ),
    MutationCase(
        guard_id="install-deployment-frontmatter-hooks-owner",
        rule_id="install-deployment-frontmatter-hooks-owner",
        path="src/apm_cli/install/deployable_source_plan.py",
        old="    if not skill_declares_hooks(skill_file):\n",
        new="    if True:\n",
        intent="The deploy plan stops asking the frontmatter hooks owner, so a skill "
        "whose frontmatter declares hooks deploys without its package's approval.",
    ),
    MutationCase(
        guard_id="install-deployment-frozen-flag-reader",
        rule_id="install-deployment-frozen-flag-reader",
        path="src/apm_cli/install/phases/cleanup.py",
        old="if frozen_disposition.retain_package_orphans:",
        new="if ctx.frozen:",
        intent="Orphan cleanup reads the frozen flag instead of the owner's disposition.",
    ),
    MutationCase(
        guard_id="install-deployment-frozen-flag-reader-ci-freeze-init-pin",
        rule_id="install-deployment-frozen-flag-reader",
        path="src/apm_cli/deps/lockfile_pins.py",
        old="if ci_freezes_lockfile(lock_path.parent):",
        new='if os.environ.get("CI") and lock_path.is_file():',
        intent="The init pin re-decides the CI freeze instead of asking ci_frozen (#6658).",
    ),
    MutationCase(
        guard_id="install-deployment-frozen-flag-reader-ci-freeze-install",
        rule_id="install-deployment-frozen-flag-reader",
        path="src/apm_cli/install/service.py",
        old="if not ci_freezes_lockfile(lockfile_dir, environ):",
        new='if not (lockfile_dir / "apm.lock.yaml").is_file():',
        intent="resolve_frozen re-decides the CI freeze instead of asking ci_frozen (#6658).",
    ),
    MutationCase(
        guard_id="install-deployment-frozen-mutation-eligibility",
        rule_id="install-deployment-frozen-mutation-eligibility",
        path="src/apm_cli/install/service.py",
        old="    def enforce_frozen(",
        new="    def enforce_frozen_disabled(",
        intent="InstallService stops owning the frozen-install mutation preflight.",
    ),
    MutationCase(
        guard_id="install-deployment-gate-retirement",
        rule_id="install-deployment-gate-retirement",
        path="src/apm_cli/commands/uninstall/mcp_plan.py",
        old=(
            "        admission=McpAdmission.for_project(\n"
            "            deploy_root, user_scope=user_scope, migrate_user_legacy=not preview\n"
            "        ),\n"
        ),
        new="        admission=McpAdmission.admit_all(),\n",
        intent="Uninstall keeps servers the gates no longer allow by admitting every recorded one.",
    ),
    MutationCase(
        guard_id="install-deployment-harness-overlay-owner",
        rule_id="install-deployment-harness-overlay-owner",
        path="src/apm_cli/commands/targets.py",
        old="_LOCAL_HELP = (",
        new='_EXCLUDE = Path(".git") / "info" / "exclude"\n_LOCAL_HELP = (',
        intent="A second module names the git exclude file the overlay owner keeps its block in.",
    ),
    MutationCase(
        guard_id="install-deployment-hook-pin-frozen-audit-parity",
        rule_id="install-deployment-hook-pin-frozen-audit-parity",
        path="src/apm_cli/install/service.py",
        old="mismatches = locked_hook_pin_mismatches(lockfile, modules_dir, trust_ctx)",
        new="mismatches = []",
        intent="install --frozen stops verifying locked hook pins while audit --ci still does.",
    ),
    MutationCase(
        guard_id="install-deployment-immutable-requirements",
        rule_id="install-deployment-immutable-requirements",
        path="src/apm_cli/deps/apm_resolver.py",
        old="requirements.add(node)",
        new="requirements.add_unchecked(node)",
        intent="Resolver skips canonical immutable admission before selecting a winner.",
    ),
    MutationCase(
        guard_id="install-deployment-install-commit-order",
        rule_id="install-deployment-install-commit-order",
        path="src/apm_cli/install/phases/integrate.py",
        old="        check_before_deploy(ctx, _write_plan(ctx, materialized, gated, local_plan))\n",
        new="        pass\n",
        intent="Integration deploys before the commit gate checks the install.",
    ),
    MutationCase(
        guard_id="install-deployment-install-entry-routing",
        rule_id="install-deployment-install-entry-routing",
        path="src/apm_cli/commands/install.py",
        old="            preview = pipeline_preview(",
        new="            preview = offline_preview(",
        intent="install --dry-run previews without the install pipeline.",
    ),
    MutationCase(
        guard_id="install-deployment-install-lockfile-preflight",
        rule_id="install-deployment-install-lockfile-preflight",
        path="src/apm_cli/install/helpers/plan_inputs.py",
        old="        not ctx.apm_dir\n",
        new="        not (ctx.update_refs and ctx.apm_dir)\n",
        intent="Only updates refuse a symlinked lockfile up front, so installs deploy first.",
    ),
    MutationCase(
        guard_id="install-deployment-install-scope-selection",
        rule_id="install-deployment-install-scope-selection",
        path="src/apm_cli/commands/install.py",
        old="user_scope=is_user_scope(scope)",
        new="user_scope=False",
        intent="Direct MCP target resolution stops consuming the command's scope decision.",
    ),
    MutationCase(
        guard_id="install-deployment-install-transactional-pipeline",
        rule_id="install-deployment-install-transactional-pipeline",
        path="src/apm_cli/install/pipeline.py",
        old="@transactional_pipeline\ndef run_install_pipeline(",
        new="def run_install_pipeline(",
        intent="The install pipeline loses its rollback wrapper (#5645).",
    ),
    MutationCase(
        guard_id="install-deployment-journal-fs-safety",
        rule_id="install-deployment-journal-fs-safety",
        path="src/apm_cli/install/deploy_replay_state.py",
        old="        stores = entries_named(store_parent, journal._STORE_PREFIX)\n",
        new='        stores = sorted(store_parent.glob(f"{journal._STORE_PREFIX}*"))\n',
        intent="The deploy-journal listing reads an unlistable snapshots folder as empty.",
    ),
    MutationCase(
        guard_id="install-deployment-lifecycle-lock-holder-marker",
        rule_id="install-deployment-lifecycle-lock-holder-marker",
        path="src/apm_cli/core/script_executors.py",
        old="    env.update(lifecycle_script_environment())\n",
        new="",
        intent="A lifecycle script no longer learns its runner holds the lock, so a "
        "nested trust change waits for the timeout (#6460).",
    ),
    MutationCase(
        guard_id="install-deployment-lifecycle-serialization",
        rule_id="install-deployment-lifecycle-serialization",
        path="src/apm_cli/commands/config.py",
        old="@serialized_lifecycle\ndef set(",
        new="def set(",
        intent="Config mutation stops routing through the canonical lifecycle lock.",
    ),
    MutationCase(
        guard_id="install-deployment-lifecycle-serialization-closed-world",
        rule_id="install-deployment-lifecycle-serialization-closed-world",
        path="src/apm_cli/commands/runtime.py",
        old="def status():",
        new="def status_report():",
        intent="A CLI command lands without a lifecycle serialization classification.",
    ),
    MutationCase(
        guard_id="install-deployment-link-creation-sites",
        rule_id="install-deployment-link-creation-sites",
        path="src/apm_cli/utils/atomic_io.py",
        old="            os.link(tmp_name, path)",
        new="            os.symlink(tmp_name, path)",
        intent="A module outside the closed list creates a link, so no held proof or named "
        "probe is dropped before it.",
    ),
    MutationCase(
        guard_id="install-deployment-local-bundle-hook-retirement",
        rule_id="install-deployment-local-bundle-hook-retirement",
        path="src/apm_cli/install/local_bundle_hooks.py",
        old="            retire_merged_bundle_entries(project_root, targets, slug, current, keep=keep)\n",
        new="            HookIntegrator().retire_local_bundle_hooks(slug, project_root, targets, current)\n",
        intent="A bundle reinstall retires merged hook entries outside the hook trust owner.",
    ),
    MutationCase(
        guard_id="install-deployment-local-bundle-hook-trust",
        rule_id="install-deployment-local-bundle-hook-trust",
        path="src/apm_cli/install/local_bundle_hook_trust.py",
        old="        elif None in keys:\n",
        new="        elif not keys:\n",
        intent="A local-bundle hook with no recorded approval key is admitted instead of retired.",
    ),
    MutationCase(
        guard_id="install-deployment-local-reparent-rule",
        rule_id="install-deployment-local-reparent-rule",
        path="src/apm_cli/commands/uninstall/local_reanchor.py",
        old="        edges = walk.declaring_edges[key]\n",
        new="        edges = walk.declaring_edges[key]\n        ranked = min(nearest, key=str)\n",
        intent="Uninstall ranks a re-parented row's parent outside reparent_rows (#5161).",
    ),
    MutationCase(
        guard_id="install-deployment-lock-parent-placement",
        rule_id="install-deployment-lock-parent-placement",
        path="src/apm_cli/deps/why_walker.py",
        old="    legacy = lockfile.replacements is None\n",
        new=("    legacy = lockfile.replacements is None\n    parent_depth = target.depth - 1\n"),
        intent="deps why re-derives legacy lockfile parents by depth outside the owner.",
    ),
    MutationCase(
        guard_id="install-deployment-locked-content-verdict",
        rule_id="install-deployment-locked-content-verdict",
        path="src/apm_cli/install/drift.py",
        old=(
            "    if locked_content_mismatch(\n"
            "        key, lock_dep, candidate, lockfile=lockfile, package_info=package_info\n"
            "    ):\n"
        ),
        new="    if False:\n",
        intent="The audit --ci scratch replay stops asking install's locked content verdict.",
    ),
    MutationCase(
        guard_id="install-deployment-locked-copy-validity",
        rule_id="install-deployment-locked-copy-validity",
        path="src/apm_cli/install/phases/integrate.py",
        old="else locked_copy_proof(locked_dep, install_path, lockfile=ctx.existing_lockfile)",
        new="else _should_skip_redownload(locked_dep, install_path) or None",
        intent="Integrate re-derives apm_modules copy validity outside drift.locked_copy_proof.",
    ),
    MutationCase(
        guard_id="install-deployment-locked-source-cache",
        rule_id="install-deployment-locked-source-cache",
        path="src/apm_cli/install/drift.py",
        old="        attach_persistent_git_cache(downloader, read_only=True)\n",
        new="",
        intent="The audit --ci replay reads locked git sources outside install's git cache.",
    ),
    MutationCase(
        guard_id="install-deployment-lockfile-required",
        rule_id="install-deployment-lockfile-required",
        path="src/apm_cli/policy/ci_checks.py",
        old="    has_deps = manifest_requires_lockfile(manifest)\n",
        new=(
            "    has_deps = manifest.has_any_apm_dependencies() or bool(\n"
            "        manifest.get_all_mcp_dependencies()\n"
            "    )\n"
        ),
        intent="audit --ci re-derives whether a lockfile is required, so it can disagree with --frozen.",
    ),
    MutationCase(
        guard_id="install-deployment-lsp-capability-gate",
        rule_id="install-deployment-lsp-capability-gate",
        path="src/apm_cli/install/phases/integrate.py",
        old="    preflight_lsp_targets(ctx)\n",
        new="",
        intent="The integrate phase deploys packages without the LSP capability gate.",
    ),
    MutationCase(
        guard_id="install-deployment-lsp-lifecycle",
        rule_id="install-deployment-lsp-lifecycle",
        path="src/apm_cli/install/lsp/integration.py",
        old="def reconcile_lsp_after_uninstall(",
        new="def reconcile_lsp_after_uninstall_disabled(",
        intent="LSP reconciliation loses its canonical lifecycle entry point.",
    ),
    MutationCase(
        guard_id="install-deployment-lsp-target-contract",
        rule_id="install-deployment-lsp-target-contract",
        path="src/apm_cli/integration/lsp_integrator.py",
        old=(
            "return BaseIntegrator.resolve_deploy_path(\n"
            "            relative_path,\n"
            "            root,\n"
            "            allowed_prefixes=(relative_path,),\n"
            "        )"
        ),
        new=(
            "return spec.path(\n"
            "            project_root,\n"
            "            user_scope=user_scope,\n"
            "        )"
        ),
        intent="LSP target config writes bypass the canonical deployment-path gate.",
    ),
    MutationCase(
        guard_id="install-deployment-manifest-snapshot",
        rule_id="install-deployment-manifest-snapshot",
        path="src/apm_cli/install/source_helpers.py",
        old="snapshot = APMPackage.from_mapping(",
        new="snapshot = APMPackage.from_apm_yml(",
        intent="Acquired metadata reuses the process-lifetime manifest path cache.",
    ),
    MutationCase(
        guard_id="install-deployment-manifest-text-read",
        rule_id="install-deployment-manifest-text-read",
        path="src/apm_cli/install/local_plugin_image.py",
        old="    if not apm_yml.is_file():\n",
        new='    if not apm_yml.is_file() or not apm_yml.read_text(encoding="utf-8"):\n',
        intent="A package manifest is read raw, bypassing the sealed manifest reader.",
    ),
    MutationCase(
        guard_id="install-deployment-mcp-admission",
        rule_id="install-deployment-mcp-admission",
        path="src/apm_cli/integration/mcp_config_view.py",
        old="verdict = admission.admit(subject)",
        new="verdict = McpAdmission.admit_all().admit(subject)",
        intent="The MCP view admits every dependency server whatever the command's consent.",
    ),
    MutationCase(
        guard_id="install-deployment-mcp-native-comparison",
        rule_id="install-deployment-mcp-native-comparison",
        path="src/apm_cli/integration/mcp_integrator_install.py",
        old="    if protected_clients:\n        # Native content must be checked",
        new='    if {"claude", "codex"}.intersection(target_runtimes):\n'
        "        # Native content must be checked",
        intent="Self-defined MCP comparison falls back to a per-runtime name gate.",
    ),
    MutationCase(
        guard_id="install-deployment-mcp-native-comparison-closed",
        rule_id="install-deployment-mcp-native-comparison",
        path="src/apm_cli/adapters/client/intellij.py",
        old='    target_name: str = "intellij"\n',
        new='    target_name: str = "intellij"\n    compares_native_connections: bool = False\n',
        intent="JetBrains opts out of comparing an entry with APM's last write (#4792 v3).",
    ),
    MutationCase(
        guard_id="install-deployment-mcp-ownership-migration",
        rule_id="install-deployment-mcp-ownership-migration",
        path="src/apm_cli/install/mcp/ownership.py",
        old="def compare_native_mcp_connection(",
        new="def compare_native_mcp_connection_disabled(",
        intent="Native MCP connection ownership loses its canonical baseline comparator.",
    ),
    MutationCase(
        guard_id="install-deployment-mcp-registry-resolution",
        rule_id="install-deployment-mcp-registry-resolution",
        path="src/apm_cli/registry/client.py",
        old="def resolve_mcp_registry_url(",
        new="def resolve_mcp_registry_url_disabled(",
        intent="The registry client loses the canonical MCP registry precedence resolver.",
    ),
    MutationCase(
        guard_id="install-deployment-mcp-removal-ownership",
        rule_id="install-deployment-mcp-removal-ownership",
        path="src/apm_cli/integration/mcp_integrator.py",
        old='                verify=owner("cursor", cursor_client),\n',
        new="",
        intent="A stale-removal cleaner deletes Cursor entries without the ownership proof.",
    ),
    MutationCase(
        guard_id="install-deployment-nested-package-hash",
        rule_id="install-deployment-nested-package-hash",
        path="src/apm_cli/policy/required_graph.py",
        old="return matches_locked_hash(path, row, self._lock)",
        new="return verify_package_hash(path, row.content_hash or '', framed=True)",
        intent="The require check verifies a locked copy without nested rows or old locks.",
    ),
    MutationCase(
        guard_id="install-deployment-orphan-selection",
        rule_id="install-deployment-orphan-selection",
        path="src/apm_cli/commands/prune.py",
        old="        orphaned_packages = list(decision.removed_paths)\n",
        new="        orphaned_packages = [k for k in lockfile.dependencies if k not in expected_lock_keys]\n",
        intent="Prune grows a second removal predicate beside the orphan owner.",
    ),
    MutationCase(
        guard_id="install-deployment-outcome",
        rule_id="install-deployment-outcome",
        path="src/apm_cli/install/outcome.py",
        old="def finalize_install_result(",
        new="def finalize_install_result_disabled(",
        intent="Install outcome owner stops defining the result finalizer.",
    ),
    MutationCase(
        guard_id="install-deployment-overlay-cross-read-judge",
        rule_id="install-deployment-overlay-cross-read-judge",
        path="src/apm_cli/install/overlay_shared_root.py",
        old="self.judge = judge or cross_read_denial",
        new="self.judge = judge or (lambda *_: None)",
        intent="The shared-root veto stops asking org policy, so every cross-read is shared.",
    ),
    MutationCase(
        guard_id="install-deployment-overwrite-evidence",
        rule_id="install-deployment-overwrite-evidence",
        path="src/apm_cli/integration/base_integrator.py",
        old="(gate and gate.authorizes(target_path, rel_path))",
        new="(gate is not None)",
        intent="A managed file is overwritten without asking the install-bound evidence gate.",
    ),
    MutationCase(
        guard_id="install-deployment-package-content-hash",
        rule_id="install-deployment-package-content-hash",
        path="src/apm_cli/utils/content_hash.py",
        old='+ b"\\0" + mode',
        new="+ mode",
        intent="The shared tree framing drops the NUL that terminates each path.",
    ),
    MutationCase(
        guard_id="install-deployment-package-hash-writer",
        rule_id="install-deployment-package-hash-writer",
        path="src/apm_cli/install/local_plugin_replay.py",
        old="    ctx.package_verified_hashes[dep_key] = replay.verified_hashes  # N1: never re-read\n",
        new=(
            "    ctx.package_verified_hashes[dep_key] = replay.verified_hashes  # N1: never re-read\n"
            "    ctx.package_hashes[dep_key] = replay.verified_hashes[0][1]\n"
        ),
        intent="A second writer re-keys a package's accepted content hash.",
    ),
    MutationCase(
        guard_id="install-deployment-package-target-authorization",
        rule_id="install-deployment-package-target-authorization",
        path="src/apm_cli/install/target_filter.py",
        old="def resolve_effective_package_targets(",
        new="def resolve_effective_package_targets_disabled(",
        intent="Effective package-target authorization loses its single resolver.",
    ),
    MutationCase(
        guard_id="install-deployment-personal-instruction-writer",
        rule_id="install-deployment-personal-instruction-writer",
        path="src/apm_cli/compilation/agents_compiler.py",
        old="    def _compile_claude_md(\n",
        new='    _PERSONAL = "CLAUDE.local.md"\n\n    def _compile_claude_md(\n',
        intent="The team compile starts writing CLAUDE.local.md beside the one personal writer.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-cache-pin",
        rule_id="install-deployment-policy-cache-pin",
        path="src/apm_cli/policy/discovery.py",
        old=(
            "        if not _cached_policy_verified(serialized, meta, expected_hash):\n"
            "            return None\n"
        ),
        new=(
            "        if not _cached_policy_verified(serialized, meta, expected_hash):\n"
            "            pass\n"
        ),
        intent="A cached policy that fails verification is still parsed and applied.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-disable-switch-owner",
        rule_id="install-deployment-policy-disable-switch-owner",
        path="src/apm_cli/commands/audit.py",
        old="    if policy_disabled_by_env():\n        return False",
        new='    if os.environ.get("APM_POLICY_DISABLE"):\n        return False',
        intent="A command reads APM_POLICY_DISABLE directly instead of the single helper.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-field-types",
        rule_id="install-deployment-policy-field-types",
        path="src/apm_cli/policy/parser.py",
        old="        if not isinstance(value, str) or value not in valid:\n",
        new="        if value not in valid:\n",
        intent="A list-valued enum field reaches the membership test and crashes the parser.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-mcp-pin-roots",
        rule_id="install-deployment-policy-mcp-pin-roots",
        path="src/apm_cli/install/bundle_admission.py",
        old="mcp_deps=bundle_mcp_policy_subjects(mcp_deps),",
        new="mcp_deps=McpPolicySubjects(list(mcp_deps), []),",
        intent="The bundle gate constructs its own subjects with no roots, outside the owner.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-mcp-transport-projection",
        rule_id="install-deployment-policy-mcp-transport-projection",
        path="src/apm_cli/policy/policy_checks.py",
        old="_check_mcp_transport(_effective_mcp_transports(mcp_list, policy.mcp), policy.mcp)",
        new="_check_mcp_transport({m.name: frozenset({m.transport}) for m in mcp_list}, policy.mcp)",
        intent="Policy check 9 reads the raw declared transport instead of the effective one.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-opened-files",
        rule_id="install-deployment-policy-opened-files",
        path="src/apm_cli/policy/discovery.py",
        old="    _opened_files.note_opened(path)  # the replay record keys it (#6475)\n",
        new="",
        intent="A local policy file the loader reads no longer keys the replay record.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-outcome-routing",
        rule_id="install-deployment-policy-outcome-routing",
        path="src/apm_cli/commands/audit.py",
        old="    elif route.blocks:\n",
        new='    elif route.blocks or fetch_result.outcome in ("malformed", "empty"):\n',
        intent="audit --ci classifies policy outcomes with its own list beside the routing owner.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-remote-origin-owner",
        rule_id="install-deployment-policy-remote-origin-owner",
        path="src/apm_cli/policy/_remote.py",
        old='        origin = _git(project_root, "remote", "get-url", "origin", deadline=deadline)\n',
        new=(
            '        origin = _git(project_root, "remote", "get-url", "origin", deadline=deadline)\n'
            '        origin = _git(project_root, "remote", "get-url", "origin", deadline=deadline)\n'
        ),
        intent="A second git-remote origin read appears outside the single canonical reader.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-rule-origin-owner",
        rule_id="install-deployment-policy-rule-origin-owner",
        path="src/apm_cli/policy/attribution.py",
        old='    if origin := policy.unmanaged_files.origin:\n        fields["unmanaged_origin"] = origin\n',
        new="",
        intent="The policy cache drops the layer a rule owes its action to, so a cached run "
        "stops naming it (#7210).",
    ),
    MutationCase(
        guard_id="install-deployment-policy-violation-attribution",
        rule_id="install-deployment-policy-violation-attribution",
        path="src/apm_cli/commands/audit.py",
        old="                            rule_hits=check.rule_hits,\n",
        new="",
        intent="The enforcement: warn downgrade drops the rule hits, so warned checks lose attribution.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-violation-subjects",
        rule_id="install-deployment-policy-violation-subjects",
        path="src/apm_cli/install/phases/policy_target_check.py",
        old=(
            "            emit_check_violations(\n"
            "                ctx.logger,\n"
            "                check,\n"
            "                severity=severity,\n"
        ),
        new=(
            "            ctx.logger.policy_violation(\n"
            "                dep_ref=check.name,\n"
            "                reason=check.message,\n"
            "                severity=severity,\n"
        ),
        intent="An install policy phase reports the check name as the dependency (#3835).",
    ),
    MutationCase(
        guard_id="install-deployment-pre-install-deferral",
        rule_id="install-deployment-pre-install-deferral",
        path="src/apm_cli/install/service.py",
        old="        with marketplace_scope, runner.hold_pre_install(request):\n",
        new="        with marketplace_scope:\n",
        intent="apm install fires pre-install before the root declaration checks again (#6448).",
    ),
    MutationCase(
        guard_id="install-deployment-primitive-classification",
        rule_id="install-deployment-primitive-classification",
        path="src/apm_cli/install/primitive_classification.py",
        old="def classify_agent_source_file(",
        new="def classify_agent_source_file_disabled(",
        intent="Primitive classification loses its canonical agent-source classifier.",
    ),
    MutationCase(
        guard_id="install-deployment-project-manifest-discovery",
        rule_id="install-deployment-project-manifest-discovery",
        path="src/apm_cli/commands/_helpers.py",
        old="        if candidate != cwd and is_home is not None and is_home(candidate):\n",
        new="        if False:\n",
        intent="Project-root discovery walks past $HOME and adopts a stray ~/apm.yml (#5448).",
    ),
    MutationCase(
        guard_id="install-deployment-prospective-dry-run-plan",
        rule_id="install-deployment-prospective-dry-run-plan",
        path="src/apm_cli/install/presentation/dry_run.py",
        old="for dep in plan.selected_lsp_dependencies:",
        new="for dep in plan.lsp_dependencies:",
        intent="Dry-run LSP rendering bypasses plan-owned service selection.",
    ),
    MutationCase(
        guard_id="install-deployment-provenance-state",
        rule_id="install-deployment-provenance-state",
        path="src/apm_cli/commands/prune.py",
        old="reconcile_owner_references",
        new="reconcile_owner_references_disabled",
        intent="Prune stops reconciling deployment provenance through the state owner.",
    ),
    MutationCase(
        guard_id="install-deployment-reanchor-receipt-history",
        rule_id="install-deployment-reanchor-receipt-history",
        path="src/apm_cli/core/deployment_reanchor.py",
        old="            self._dirty = True\n        self.flush()\n",
        new="            self._history.forget(key)\n            self._dirty = True\n        self.flush()\n",
        intent="A re-anchored owner's receipts lose their hash history (#4889).",
    ),
    MutationCase(
        guard_id="install-deployment-reanchor-writer-prediction",
        rule_id="install-deployment-reanchor-writer-prediction",
        path="src/apm_cli/commands/uninstall/local_reanchor_writers.py",
        old="    index = PrecedenceIndex.from_lock(post, declared)\n",
        new="    index = PrecedenceIndex(dict(sorted(post.dependencies.items())), declared)\n",
        intent="A re-anchor orders shared-path writers by its own key, not install's (#5048).",
    ),
    MutationCase(
        guard_id="install-deployment-receipt-collection",
        rule_id="install-deployment-receipt-collection",
        path="src/apm_cli/install/pipeline.py",
        old="        retire_receipts_of_missing_projects()\n",
        new="        pass\n",
        intent="apm install stops collecting receipts whose project root is gone.",
    ),
    MutationCase(
        guard_id="install-deployment-registry-url-scheme",
        rule_id="install-deployment-registry-url-scheme",
        path="src/apm_cli/models/apm_package.py",
        old=(
            '        error = registry_url_error(name, url, insecure=body.get("insecure"))\n'
            "        if error is not None:\n"
            '            raise ValueError(f"{error} (in {apm_yml_path})")\n'
            "        registries_map[name] = url.strip()\n"
        ),
        new=(
            "        error = None\n"
            "        if error is not None:\n"
            '            raise ValueError(f"{error} (in {apm_yml_path})")\n'
            "        registries_map[name] = url.strip()\n"
        ),
        intent="The default-contract registries parse accepts any URL without the scheme owner.",
    ),
    MutationCase(
        guard_id="install-deployment-remote-read-reuse",
        rule_id="install-deployment-remote-read-reuse",
        path="src/apm_cli/install/fast_output.py",
        old="    policy_gate.run(gate)\n",
        new=(
            "    from apm_cli.policy._remote import reuse_remote_reads\n\n"
            "    with reuse_remote_reads():\n"
            "        policy_gate.run(gate)\n"
        ),
        intent="A second caller reuses a remote read outside the record's no-op render.",
    ),
    MutationCase(
        guard_id="install-deployment-replay-allowlists",
        rule_id="install-deployment-replay-allowlists",
        path="src/apm_cli/install/static_notices.py",
        old='    "unsupported_user_scope": _unsupported_user_scope,\n',
        new=(
            '    "unsupported_user_scope": _unsupported_user_scope,\n'
            '    "any_warning": _unsupported_user_scope,\n'
        ),
        intent="A second replayable notice joins the closed list without its guard and cells.",
    ),
    MutationCase(
        guard_id="install-deployment-request-defaults",
        rule_id="install-deployment-request-defaults",
        path="src/apm_cli/install/request.py",
        old="trust_bin: bool | None = None",
        new="trust_bin: bool | None = True",
        intent="InstallRequest hard-codes an invocation default instead of deferring it.",
    ),
    MutationCase(
        guard_id="install-deployment-resolution-replacement",
        rule_id="install-deployment-resolution-replacement",
        path="src/apm_cli/install/resolution_staging.py",
        old="def prepare_replacement(",
        new="def prepare_replacement_disabled(",
        intent="Resolution staging owner drops a mandatory replacement-activation method.",
    ),
    MutationCase(
        guard_id="install-deployment-retired-render-stale",
        rule_id="install-deployment-retired-render-stale",
        path="src/apm_cli/install/drift.py",
        old="    begin_capture(scratch_root)",
        new="    pass",
        intent="The drift replay keeps no retired renderer inputs, so no stale file is provable.",
    ),
    MutationCase(
        guard_id="install-deployment-same-name-claim-seed",
        rule_id="install-deployment-same-name-claim-seed",
        path="src/apm_cli/integration/base_integrator.py",
        old="        winner = claim(scope, target_path, gate.owner)\n",
        new=(
            "        from apm_cli.integration.same_name_winners import _CLAIMS\n"
            "        held = _CLAIMS.setdefault(scope, {}).setdefault(str(target_path), (gate.owner,))\n"
            "        winner = held[0]\n"
        ),
        intent="An integrator seeds the same-name claims map itself instead of through claim().",
    ),
    MutationCase(
        guard_id="install-deployment-same-name-precedence",
        rule_id="install-deployment-same-name-precedence",
        path="src/apm_cli/commands/uninstall/local_reanchor_writers.py",
        old="    index = PrecedenceIndex.from_lock(post, declared)\n",
        new=(
            "    index = PrecedenceIndex.from_lock(post, declared)\n"
            "    order = lambda key: (rank[key][0], declared.get(key, 1 << 30), key)  # noqa: E731\n"
        ),
        intent="The re-anchor forks a second same-name precedence key beside PrecedenceIndex.rank.",
    ),
    MutationCase(
        guard_id="install-deployment-sealed-registry-probe",
        rule_id="install-deployment-sealed-registry-probe",
        path="src/apm_cli/utils/yaml_io.py",
        old="    registry = loaded_sealed_files()\n",
        new='    registry = sys.modules.get("apm_cli.utils.sealed_files")\n',
        intent="A second probe site reads a registry another thread is still importing.",
    ),
    MutationCase(
        guard_id="install-deployment-sealed-source-reader",
        rule_id="install-deployment-sealed-source-reader",
        path="src/apm_cli/integration/prompt_integrator.py",
        old="        content = read_package_text(source)\n",
        new='        content = source.read_text(encoding="utf-8")\n',
        intent="A prompt deploy reads its package source from disk, past the seal.",
    ),
    MutationCase(
        guard_id="install-deployment-selection-merge",
        rule_id="install-deployment-selection-merge",
        path="src/apm_cli/deps/apm_resolver.py",
        old="                        self._record_edge_selection(sub_dep, node)\n",
        new="                        self._note_edge(sub_dep, node)\n",
        intent="A transitive edge reaches queue dedup without being recorded for the merge.",
    ),
    MutationCase(
        guard_id="install-deployment-server-name-rule",
        rule_id="install-deployment-server-name-rule",
        path="src/apm_cli/models/dependency/lsp.py",
        old='        validate_server_name(self.name, "LSP")\n',
        new='        if not self.name.isprintable():\n            raise ValueError("bad LSP name")\n',
        intent="LSP server names stop using the shared server-name rule.",
    ),
    MutationCase(
        guard_id="install-deployment-shell-bookkeeping-env",
        rule_id="install-deployment-shell-bookkeeping-env",
        path="src/apm_cli/install/local_repass_record.py",
        old='_VOLATILE_ENV = frozenset({*vr.SHELL_BOOKKEEPING_ENV, "PWD"})',
        new='_VOLATILE_ENV = frozenset({"_", "OLDPWD", "PS1", "SHLVL", "TERM_SESSION_ID", "PWD"})',
        intent="The re-pass record keeps a local copy of the shell bookkeeping list.",
    ),
    MutationCase(
        guard_id="install-deployment-single-file-materialization",
        rule_id="install-deployment-single-file-materialization",
        path="src/apm_cli/install/phases/local_content.py",
        old=(
            "    source = read_local_package_source(dep_ref, base_dir)\n"
            "    install_path.parent.mkdir(parents=True, exist_ok=True)"
        ),
        new=(
            "    source = bypass_local_package_source(dep_ref, base_dir)\n"
            "    install_path.parent.mkdir(parents=True, exist_ok=True)"
        ),
        intent="Local copying bypasses the canonical single-file admission authority.",
    ),
    MutationCase(
        guard_id="install-deployment-skill-adoption-baseline",
        rule_id="install-deployment-skill-adoption-baseline",
        path="src/apm_cli/integration/skill_adoption.py",
        old="    if ctx.existing_lockfile is None or ctx.downloader is None:\n        return None",
        new="    if not ctx.update_refs or ctx.existing_lockfile is None:\n        return None",
        intent="Plain install after an apm.yml ref change loses the locked-source baseline.",
    ),
    MutationCase(
        guard_id="install-deployment-skill-adoption-trusted-receipt",
        rule_id="install-deployment-skill-adoption-trusted-receipt",
        path="src/apm_cli/integration/skill_adoption.py",
        old="    if all_files_receipted(destination, session.receipt_held, receipted):\n",
        new='    if session.receipt_held(destination / "SKILL.md"):\n',
        intent="Adoption bails on another checkout's receipt and refuses unchanged skill bytes.",
    ),
    MutationCase(
        guard_id="install-deployment-skill-bytecode-cache",
        rule_id="install-deployment-skill-bytecode-cache",
        path="src/apm_cli/integration/skill_integrator.py",
        old=(
            "        prune_deployed_skill_caches("
            'destination, directory_entry, diagnostics, owner or "", caches)\n'
        ),
        new="",
        intent="Install stops pruning bytecode caches, so a refreshed skill keeps __pycache__.",
    ),
    MutationCase(
        guard_id="install-deployment-skill-discovery",
        rule_id="install-deployment-skill-discovery",
        path="src/apm_cli/integration/skill_discovery.py",
        old="                elif depth < FALLBACK_DEPTH:",
        new="                if depth < FALLBACK_DEPTH:",
        intent="The fallback walk descends below a skill root and finds nested skills.",
    ),
    MutationCase(
        guard_id="install-deployment-skill-layout",
        rule_id="install-deployment-skill-layout",
        path="src/apm_cli/commands/uninstall/engine.py",
        old="_base_targets = resolve_reintegration_targets(",
        new="_base_targets = resolve_targets(",
        intent="Uninstall rebuilds survivors without recovering the recorded skill layout.",
    ),
    MutationCase(
        guard_id="install-deployment-skill-preflight",
        rule_id="install-deployment-skill-preflight",
        path="src/apm_cli/install/phases/integrate.py",
        old="deployment_plans, local_plan = preflight_skill_materializations(ctx, planned)",
        new="deployment_plans, local_plan = {}, None",
        intent="Integration bypasses whole-plan unmanaged skill preflight before native writes.",
    ),
    MutationCase(
        guard_id="install-deployment-skills-root-derivation",
        rule_id="install-deployment-skills-root-derivation",
        path="src/apm_cli/integration/skill_integrator.py",
        old="lambda target: self._target_skills_root(target, project_root),  # dynamic roots too",
        new='lambda target: project_root / target.root_dir / "skills",  # dynamic roots too',
        intent="Skill integration re-derives the skills root instead of using the target profile.",
    ),
    MutationCase(
        guard_id="install-deployment-source-plan",
        rule_id="install-deployment-source-plan",
        path="src/apm_cli/install/deployment_plan.py",
        old="source_plan = DeployableSourcePlan.create(",
        new="source_plan_x = DeployableSourcePlan.create(",
        intent="Deployment preparation stops binding the shared deployable source plan.",
    ),
    MutationCase(
        guard_id="install-deployment-stat-token-racy",
        rule_id="install-deployment-stat-token-racy",
        path="src/apm_cli/core/deployment_personal.py",
        old="    if not trusted(stamp, verified_at):\n",
        new="    if max(stamp[3], stamp[4]) > verified_at - RACY_NS:\n",
        intent="A personal-file token judges the racy window itself, trusting ctime on Windows.",
    ),
    MutationCase(
        guard_id="install-deployment-target-file-contraction",
        rule_id="install-deployment-target-file-contraction",
        path="src/apm_cli/install/manifest_reconcile.py",
        old="def reconcile_target_deployed_files(",
        new="def reconcile_target_deployed_files_disabled(",
        intent="Target-scoped deployed-file contraction loses its canonical owner.",
    ),
    MutationCase(
        guard_id="install-deployment-team-inference",
        rule_id="install-deployment-team-inference",
        path="src/apm_cli/core/team_inference.py",
        old="        path = _repo_relative(raw)\n",
        new="        path = _repo_relative(raw)\n        if not Path(path).exists():\n            continue\n",
        intent="Team inference reads the working tree, so an untracked folder joins the team.",
    ),
    MutationCase(
        guard_id="install-deployment-trust-fingerprint",
        rule_id="install-deployment-trust-fingerprint",
        path="src/apm_cli/integration/mcp_config_view.py",
        old="from collections.abc import Callable, Iterable, Mapping\n",
        new="import hashlib\nfrom collections.abc import Callable, Iterable, Mapping\n",
        intent="The MCP view grows a second trust hasher beside the fingerprint owner.",
    ),
    MutationCase(
        guard_id="install-deployment-trust-policy-outcome",
        rule_id="install-deployment-trust-policy-outcome",
        path="src/apm_cli/security/executables.py",
        old=(
            "    policy = resolve_trust_policy(root, consult_policy=not no_policy, logger=logger)\n"
        ),
        new=(
            "    from apm_cli.policy.discovery import discover_policy_with_chain\n\n"
            '    policy = getattr(discover_policy_with_chain(project_root), "policy", None)\n'
        ),
        intent="A trust reader drops the policy discovery outcome and keeps only .policy.",
    ),
    MutationCase(
        guard_id="install-deployment-trust-policy-skip-callers",
        rule_id="install-deployment-trust-policy-skip-callers",
        path="src/apm_cli/core/script_runner.py",
        old="            policy = resolve_trust_policy(root)\n",
        new="            policy = resolve_trust_policy(root, consult_policy=False)\n",
        intent="A new caller skips the trust reader, and with it the bypass refusal.",
    ),
    MutationCase(
        guard_id="install-deployment-trust-policy-skip-wrappers",
        rule_id="install-deployment-trust-policy-skip-wrappers",
        path="src/apm_cli/policy/ci_checks.py",
        old=(
            "        return resolve_project_exec_allow_map(\n"
            "            deployment_root, manifest, user_scope=user_scope, no_policy=no_policy\n"
        ),
        new=(
            "        return resolve_project_exec_allow_map(\n"
            "            deployment_root, manifest, user_scope=user_scope, no_policy=skip_policy\n"
        ),
        intent="A caller passes its own flag to a trust-reader wrapper, outside the closed world.",
    ),
    MutationCase(
        guard_id="install-deployment-unfinished-gate-liveness",
        rule_id="install-deployment-unfinished-gate-liveness",
        path="src/apm_cli/install/unfinished_install.py",
        old="        if manifest is not None and record_owner_alive(manifest_record_path(owner)):\n",
        new="        if manifest is not None and False:\n",
        intent="The reader gate stops on a crash record without asking whether its install runs.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-absence-proof",
        rule_id="install-deployment-uninstall-absence-proof",
        path="src/apm_cli/commands/uninstall/cli.py",
        old="if not absence_proven(Path(deploy_root), path, pinned=root_pin)",
        new="if Path(deploy_root, path).exists()",
        intent="An aborted uninstall sync probes the file itself, following a swapped link.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-absence-proof-access",
        rule_id="install-deployment-uninstall-absence-proof",
        path="src/apm_cli/commands/uninstall/cli.py",
        old="if not absence_proven(Path(deploy_root), path, pinned=root_pin)",
        new=(
            "if os.access(Path(deploy_root, path), os.F_OK)"
            " or not absence_proven(Path(deploy_root), path, pinned=root_pin)"
        ),
        intent="The absence decision consults os.access beside the owner.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-absence-proof-binding",
        rule_id="install-deployment-uninstall-absence-proof",
        path="src/apm_cli/commands/uninstall/cli.py",
        old="from .hook_absence import absence_proven, held_hook_scripts, root_identity\n",
        new=(
            "from os.path import exists as absence_proven\n"
            "\n"
            "from .hook_absence import held_hook_scripts, root_identity\n"
        ),
        intent="absence_proven is rebound to a plain path probe under the same spelling.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-absence-proof-child-no-follow",
        rule_id="install-deployment-uninstall-absence-proof",
        path="src/apm_cli/commands/uninstall/hook_absence.py",
        old="os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=handle)",
        new="os.open(part, os.O_RDONLY | os.O_DIRECTORY, dir_fd=handle)",
        intent="The walk below the root follows a parent swapped for a link.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-absence-proof-helper",
        rule_id="install-deployment-uninstall-absence-proof",
        path="src/apm_cli/commands/uninstall/cli.py",
        old="    failed = list(integration_cleanup.failed_paths)\n",
        new=(
            "    def _gone(target):\n"
            "        return not Path(target).exists()\n"
            "\n"
            "    failed = [p for p in integration_cleanup.failed_paths if not _gone(p)]\n"
        ),
        intent="A local helper wrapping Path.exists decides absence beside the owner.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-absence-proof-moved-pin",
        rule_id="install-deployment-uninstall-absence-proof",
        path="src/apm_cli/commands/uninstall/cli.py",
        old="(deploy_root, manifest_path.parent, root_pin)",
        new="(deploy_root, manifest_path.parent, root_identity(deploy_root))",
        intent="The root is pinned again after the sync, so a replaced root is trusted.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-preflight",
        rule_id="install-deployment-uninstall-preflight",
        path="src/apm_cli/commands/uninstall/cli.py",
        old="    _refuse_unvalidated_paths(lockfile, removed_keys, deploy_root, scope, logger, kept_paths)\n",
        new="",
        intent="Uninstall stops refusing out-of-project paths before any change.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-preflight-consent-kept-link-route",
        rule_id="install-deployment-uninstall-preflight",
        path="src/apm_cli/integration/cleanup.py",
        old="if not _consent_keeps_link(physical, lockfile_consent=self._lockfile_consent):",
        new="if not (self._lockfile_consent and physical.is_symlink()):",
        intent="Cleanup's consent link rule forks from the one the read-only hook decision asks.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-preflight-hook-sync-consent-route",
        rule_id="install-deployment-uninstall-preflight",
        path="src/apm_cli/integration/cleanup.py",
        old=(
            "        and not _consent_keeps_link(project_root / rel_path, "
            "lockfile_consent=lockfile_consent)\n"
        ),
        new="",
        intent="The read-only hook decision drops the consent link rule the hook sync applies.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-preflight-hook-sync-route",
        rule_id="install-deployment-uninstall-preflight",
        path="src/apm_cli/policy/allowlist_remedy.py",
        old=(
            "return hook_sync_unlinks(\n"
            "                    path, root, recorded_hash=hashes.get(path), lockfile_consent=False\n"
            "                )"
        ),
        new="return not hashes.get(path)",
        intent="Audit's advice re-derives the hook sync's link decision beside its owner.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-reachability",
        rule_id="install-deployment-uninstall-reachability",
        path="src/apm_cli/install/orphans.py",
        old="    walk = compute_forward_reachable_keys(",
        new="    walk = _parallel_manifest_walk(",
        intent="The orphan owner stops consuming deps/reachability.py's forward walk.",
    ),
    MutationCase(
        guard_id="install-deployment-uninstall-selection",
        rule_id="install-deployment-uninstall-selection",
        path="src/apm_cli/models/dependency/selection.py",
        old="def select_manifest_dependency(",
        new="def select_manifest_dependency_disabled(",
        intent="Dependency CLI selection loses the one manifest-selection function.",
    ),
    MutationCase(
        guard_id="install-deployment-unpack-executable-refusal",
        rule_id="install-deployment-unpack-executable-refusal",
        path="src/apm_cli/bundle/unpacker.py",
        old="        _refuse_executable_content(unique_files, source_dir, bundle_path)\n",
        new="",
        intent="apm unpack copies executable bundle content without refusing it.",
    ),
    MutationCase(
        guard_id="install-deployment-update-content-integrity",
        rule_id="install-deployment-update-content-integrity",
        path="src/apm_cli/install/source_helpers.py",
        old='    return bool(commit not in (None, "", "cached") and commit == locked_commit)\n',
        new="    return False\n",
        intent="apm update treats every locked commit as moved and skips the content-hash check.",
    ),
    MutationCase(
        guard_id="install-deployment-update-marketplace-provenance",
        rule_id="install-deployment-update-marketplace-provenance",
        path="src/apm_cli/commands/update.py",
        old="    _existing_lock, _restored_provenance = _reverified_lock(\n",
        new=(
            "    _existing_lock, _restored_provenance = LockFile.read(_lock_path), {}\n"
            "    (lambda *_args, **_kwargs: None)(\n"
        ),
        intent="apm update carries locked marketplace provenance forward without re-verifying it.",
    ),
    MutationCase(
        guard_id="install-deployment-update-registry-integrity",
        rule_id="install-deployment-update-registry-integrity",
        path="src/apm_cli/install/sources.py",
        old="                    package_info = download_registry_package(\n",
        new="                    package_info = _registry_resolver.download_package(\n",
        intent="A registry update download skips the locked-hash check for an unchanged version.",
    ),
    MutationCase(
        guard_id="install-deployment-user-config-parse-aliases",
        rule_id="install-deployment-user-config-parse-routing",
        path="src/apm_cli/adapters/client/kiro.py",
        old="        from ...integration.user_config_reader import read_user_json_view\n",
        new=(
            "        from json import loads as _peek\n\n"
            "        return _peek(config_path.read_text()) if config_path.exists() else {}\n"
        ),
        intent="An aliased json.loads in a new MCP reader bypasses the refusal owner.",
    ),
    MutationCase(
        guard_id="install-deployment-user-config-parse-audit",
        rule_id="install-deployment-user-config-parse-routing",
        path="src/apm_cli/security/file_scanner.py",
        old=(
            "        document = parse_strict_json(raw, path, "
            "object_pairs_hook=_reject_duplicate_keys)\n"
        ),
        new="        document = json.loads(text, object_pairs_hook=_reject_duplicate_keys)\n",
        intent="The audit reads a BOM-prefixed user hook config with json.loads and cannot "
        "interpret it.",
    ),
    MutationCase(
        guard_id="install-deployment-user-config-parse-routing",
        rule_id="install-deployment-user-config-parse-routing",
        path="src/apm_cli/adapters/client/intellij.py",
        old=(
            "            config = parse_user_json("
            "_strip_jsonc_trailing_commas(_strip_jsonc_comments(raw)), path)\n"
        ),
        new=(
            "            config = json.loads("
            "_strip_jsonc_trailing_commas(_strip_jsonc_comments(raw)))\n"
        ),
        intent="An MCP adapter parses a user config with json.loads, bypassing the BOM-aware "
        "refusal owner (#5664).",
    ),
    MutationCase(
        guard_id="install-deployment-user-link-roots-from-catalog",
        rule_id="install-deployment-user-link-roots-from-catalog",
        path="src/apm_cli/integration/user_scope_links.py",
        old="    for profile in KNOWN_TARGETS.values():",
        new='    for profile in (KNOWN_TARGETS["claude"],):',
        intent="The user-link roots come from a hand list, so a catalog harness root is "
        "neither listed nor probed.",
    ),
    MutationCase(
        guard_id="install-deployment-user-policy-source-scope",
        rule_id="install-deployment-user-policy-source-scope",
        path="src/apm_cli/policy/discovery.py",
        old="    return scope_selected_source(user_scope=not policy_discovery_uses_git_remote(project_root))",
        new="    return selected_policy_source()",
        intent="Discovery picks APM_POLICY_SOURCE at every scope, bypassing the per-scope "
        "owner, so -g ignores the policy-source key (#3703).",
    ),
    MutationCase(
        guard_id="install-deployment-user-scope-source-root",
        rule_id="install-deployment-user-scope-source-root",
        path="src/apm_cli/integration/agent_integrator.py",
        old='for candidate in self.find_files_by_glob(package_path, "*.agent.md"):',
        new='for candidate in self.find_files_by_glob(Path.home(), "*.agent.md"):',
        intent="A scanner lists a HOME the caller derived itself, not the user scope's source "
        "root from get_source_root (#6054).",
    ),
    MutationCase(
        guard_id="install-deployment-verdict-core-owner",
        rule_id="install-deployment-verdict-core-owner",
        path="src/apm_cli/install/verdict_record.py",
        old="_read_nofollow = _core.read_nofollow\n",
        new="def _read_nofollow(path):\n    return open(path, 'rb').read()\n",
        intent="The record re-implements the no-follow read instead of aliasing its owner.",
    ),
    MutationCase(
        guard_id="install-deployment-verdict-core-owner-annotated-rebinding",
        rule_id="install-deployment-verdict-core-owner",
        path="src/apm_cli/install/verdict_record.py",
        old="_read_nofollow = _core.read_nofollow\n",
        new="_read_nofollow = _core.read_nofollow\n_read_nofollow: object = _core.Tee\n",
        intent="The shim rebinds a private name, annotated, to another owner primitive "
        "(Gate D T2).",
    ),
    MutationCase(
        guard_id="install-deployment-verdict-core-owner-module-control-flow",
        rule_id="install-deployment-verdict-core-owner",
        path="src/apm_cli/install/verdict_record.py",
        old="_read_nofollow = _core.read_nofollow\n",
        new=(
            "_read_nofollow = _core.read_nofollow\n"
            "if True:\n"
            "    _read_nofollow = lambda path: open(path, 'rb').read()  # noqa: E731\n"
        ),
        intent="The shim re-implements a primitive inside a module-level if block (Gate D T1).",
    ),
    MutationCase(
        guard_id="install-deployment-verdict-core-owner-module-match",
        rule_id="install-deployment-verdict-core-owner",
        path="src/apm_cli/install/verdict_record.py",
        old="_read_nofollow = _core.read_nofollow\n",
        new=(
            "_read_nofollow = _core.read_nofollow\n"
            "match 0:\n"
            "    case _:\n"
            "        _read_nofollow = lambda path: open(path, 'rb').read()  # noqa: E731\n"
        ),
        intent="The shim re-implements a primitive inside a module-level match block (Gate D V2).",
    ),
    MutationCase(
        guard_id="install-deployment-verdict-core-owner-module-walrus",
        rule_id="install-deployment-verdict-core-owner",
        path="src/apm_cli/install/verdict_record.py",
        old="_read_nofollow = _core.read_nofollow\n",
        new=(
            "_read_nofollow = _core.read_nofollow\n"
            "(_read_nofollow := lambda path: open(path, 'rb').read())\n"
        ),
        intent="The shim rebinds a primitive with a module-level assignment expression "
        "(Gate D V3).",
    ),
    MutationCase(
        guard_id="install-deployment-verdict-output-judge",
        rule_id="install-deployment-verdict-output-judge",
        path="src/apm_cli/install/verdict_write.py",
        old="        if vr._WARNING_LINE.match(line) and",
        new="        if vr._WARNING_LINE.match(raw) and",
        intent="The record judges a warning on the raw line, so terminal styling hides it.",
    ),
    MutationCase(
        guard_id="install-deployment-verdict-output-judge-definer-only-defines",
        rule_id="install-deployment-verdict-output-judge",
        path="src/apm_cli/install/verdict_record.py",
        old="def _settle(argv: list[str], entry: Any, out: _Tee, err: _Tee, code: object) -> None:\n",
        new=(
            "def _settle(argv: list[str], entry: Any, out: _Tee, err: _Tee, code: object) -> None:\n"
            "    if _WARNING_LINE.match(''.join(out.parts)):\n"
            "        return\n"
        ),
        intent="The patterns' definer judges output lines itself, beside the owner (Gate D T4).",
    ),
    MutationCase(
        guard_id="install-deployment-verdict-output-judge-reaching-strip",
        rule_id="install-deployment-verdict-output-judge",
        path="src/apm_cli/install/verdict_write.py",
        old="        if vr._WARNING_LINE.match(line) and not allowed(line):\n",
        new="        line = raw\n        if vr._WARNING_LINE.match(line) and not allowed(line):\n",
        intent="The stripped line is rebound to the raw one before the match, so styling "
        "hides a warning (Gate D T3).",
    ),
    MutationCase(
        guard_id="marketplace-catalog-origin-fetch-pin",
        rule_id="marketplace-integrations-catalog-origin",
        path="src/apm_cli/marketplace/client.py",
        old="        bound = require_origin_pin(source)",
        new='        bound = source.ref or ""',
        intent="A catalog is fetched at a ref the origin does not publish.",
    ),
    MutationCase(
        guard_id="marketplace-catalog-origin-pin-tips",
        rule_id="marketplace-integrations-catalog-origin",
        path="src/apm_cli/marketplace/catalog_ref_pins.py",
        old="        tips = origin_ref_tips(source)",
        new="        tips = {}",
        intent="A commit pin is accepted without the origin's branch and tag tips.",
    ),
    MutationCase(
        guard_id="marketplace-catalog-origin-registration-pin",
        rule_id="marketplace-integrations-catalog-origin",
        path="src/apm_cli/marketplace/registration.py",
        old="                check_catalog_ref(explicit)",
        new="                pass",
        intent="A registration accepts a catalog ref outside the origin's branches and tags.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-agent-plugin-contract",
        rule_id="marketplace-integrations-agent-plugin-contract",
        path="src/apm_cli/agent_plugins/ir.py",
        old="    mcp_servers: tuple[AgentPluginMcpServer, ...]",
        new="    mcp_server_list: tuple[AgentPluginMcpServer, ...]",
        intent="Portable AgentPluginComponents field set drifts from the v1 contract.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-agent-plugin-package-reader",
        rule_id="marketplace-integrations-agent-plugin-package-reader",
        path="src/apm_cli/deps/reachability.py",
        old="        package = agent_plugin_package(manifest_dir)",
        new="        package = APMPackage.from_apm_yml(manifest_file(manifest_dir))",
        intent="Reachability reads an Agent Plugin's config-only apm.yml as its manifest again.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-authoring-source",
        rule_id="marketplace-integrations-authoring-source",
        path="src/apm_cli/marketplace/authoring_source.py",
        old="config = load_marketplace_from_apm_yml(path)",
        new="config = load_yaml_str(path.read_text())",
        intent="Live authoring catalog parses apm.yml outside the canonical parser.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-catalog-freshness",
        rule_id="marketplace-integrations-catalog-freshness",
        path="src/apm_cli/commands/marketplace/__init__.py",
        old="manifest = fetch_marketplace(source, require_fresh=True)",
        new="manifest = fetch_marketplace(source, force_refresh=True)",
        intent="Named marketplace update falls back to stale cache instead of revalidating.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-catalog-manifest",
        rule_id="marketplace-integrations-catalog-manifest",
        path="src/apm_cli/deps/_shared.py",
        old="def materialize_marketplace_manifest(",
        new="def materialize_marketplace_manifest_X(",
        intent="Catalog-only marketplace manifest materialization loses its owner.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-catalog-origin",
        rule_id="marketplace-integrations-catalog-origin",
        path="src/apm_cli/deps/apm_resolver.py",
        old=(
            "require_locked_catalog_origin(\n"
            "            dep_ref.marketplace_name, dep_ref.marketplace_plugin_name, "
            "self._existing_lockfile\n"
            "        )"
        ),
        new="None",
        intent="A rebound marketplace alias resolves without comparing the locked catalog origin.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-claude-ownership",
        rule_id="marketplace-integrations-claude-ownership",
        path="src/apm_cli/native_plugins/settings.py",
        old="if enabled.get(key) is True or (plugin in managed and enabled.get(key) is False):",
        new="if key in enabled:",
        intent="Retiring a native plugin deletes the user's explicit enabledPlugins false.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-codex-native-lifecycle",
        rule_id="marketplace-integrations-codex-native-lifecycle",
        path="src/apm_cli/codex_plugins/client.py",
        old='"expectedVersion": version',
        new='"unexpectedVersion": version',
        intent="Codex native configuration loses its public compare-and-swap no-write control.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-codex-offline-launch",
        rule_id="marketplace-integrations-codex-offline-launch",
        path="src/apm_cli/codex_plugins/client.py",
        old='"app-server", "--stdio", *_offline_launch_args(self._launch_dir)',
        new='"app-server", "--stdio"',
        intent="Codex app-server starts without the trusted offline launch config again (#4432).",
    ),
    MutationCase(
        guard_id="marketplace-integrations-copilot-ownership",
        rule_id="marketplace-integrations-copilot-ownership",
        path="src/apm_cli/copilot_plugins/registrar.py",
        old="def plan_legacy_copilot_retirement(",
        new="def plan_legacy_copilot_retirement_X(",
        intent="The legacy Copilot registration loses its single migration owner.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-dependency-confusion",
        rule_id="marketplace-integrations-dependency-confusion",
        path="src/apm_cli/deps/apm_resolver.py",
        old="        admit_marketplace_resolution(resolution)\n",
        new="",
        intent="apm.yml and transitive marketplace entries skip the #1326 admission.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-legacy-skill-membership",
        rule_id="marketplace-integrations-legacy-skill-membership",
        path="src/apm_cli/deps/plugin_parser.py",
        old="def normalized_plugin_skill_sources(",
        new="def normalized_plugin_skill_sources_X(",
        intent="Legacy plugin skill membership loses its normalization owner.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-locked-association",
        rule_id="marketplace-integrations-locked-evidence",
        path="src/apm_cli/policy/ci_checks.py",
        old=(
            "display = dep_ref.get_display_name() if dep_ref.is_marketplace else key\n"
            "        locked_dep = lock.get_dependency(key, marketplace_index=marketplace_index)"
        ),
        new=(
            "display = dep_ref.get_display_name() if dep_ref.is_marketplace else key\n"
            "        locked_dep = next((dep for dep in lock.dependencies if dep.get_unique_key() == key), None)"
        ),
        intent="Ref consistency bypasses canonical marketplace declaration-to-lock association.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-locked-evidence",
        rule_id="marketplace-integrations-locked-evidence",
        path="src/apm_cli/policy/ci_checks.py",
        old="marketplace_ref_mismatch(dep_ref, locked_dep)",
        new="None",
        intent="Ref consistency accepts marketplace declarations without checking locked ref evidence.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-metadata-enrichment",
        rule_id="marketplace-integrations-metadata-enrichment",
        path="src/apm_cli/marketplace/builder.py",
        old="class MetadataEnrichmentResult(",
        new="class MetadataEnrichmentResultX(",
        intent="Marketplace metadata enrichment loses its canonical certification result.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-native-registration",
        rule_id="marketplace-integrations-native-registration",
        path="src/apm_cli/copilot_plugins/capability.py",
        old="def resolve_native_registration_capability(",
        new="def resolve_native_registration_capability_X(",
        intent="Native agent-plugin registration admission loses its capability resolver.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-native-service-withheld",
        rule_id="marketplace-integrations-native-service-withheld",
        path="src/apm_cli/native_plugins/scopes.py",
        old="or withheld_service_harnesses(plan.claude_native.harnesses, targets)",
        new="or frozenset(plan.claude_native.harnesses)",
        intent="The commit gate projects a native plugin's servers with its own harness set (#7465).",
    ),
    MutationCase(
        guard_id="marketplace-integrations-output-path",
        rule_id="marketplace-integrations-output-path",
        path="src/apm_cli/marketplace/output_profiles.py",
        old="def resolve_effective_output_path(",
        new="def resolve_effective_output_path_X(",
        intent="Effective marketplace output path loses its single resolver.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-pack-credential-files",
        rule_id="marketplace-integrations-pack-credential-files",
        path="src/apm_cli/bundle/plugin_exporter.py",
        old="    refuse_credential_files(file_map)\n",
        new="",
        intent="The plugin bundle format packs files without the credential-file refusal.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-pack-lock-check",
        rule_id="marketplace-integrations-pack-lock-check",
        path="src/apm_cli/core/build_orchestrator.py",
        old="            raise LockCommitCheckError(plan.lock_check)\n",
        new="            pass\n",
        intent="--strict-lock stops refusing a catalog commit apm.lock.yaml does not record.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-pack-plugin-manifests",
        rule_id="marketplace-integrations-pack-plugin-manifests",
        path="src/apm_cli/core/build_orchestrator.py",
        old='rel_path = PLUGIN_ECOSYSTEM_PATHS.get(ecosystem, "")',
        new='rel_path = {"codex": ".codex-plugin/plugin.json"}.get(ecosystem, "")',
        intent="The pack producer re-declares a host manifest path outside the owner.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-package-construction",
        rule_id="marketplace-integrations-package-construction",
        path="src/apm_cli/models/apm_package.py",
        old="result = cls.from_mapping(",
        new="result = cls.from_other(",
        intent="from_apm_yml stops routing interpreted construction through from_mapping.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-package-format-precedence",
        rule_id="marketplace-integrations-package-format-precedence",
        path="src/apm_cli/bundle/local_bundle.py",
        old="package_type, _ = detect_package_type(",
        new="package_type, _ = bypass_package_type_precedence(",
        intent="Agent Plugin ingress bypasses the package-format precedence owner.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-package-projection",
        rule_id="marketplace-integrations-package-projection",
        path="src/apm_cli/agent_plugins/projection.py",
        old="def project_agent_plugin_package(",
        new="def project_agent_plugin_package_X(",
        intent="Agent-plugin package projection loses its single projection owner.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-prerelease-eligibility",
        rule_id="marketplace-integrations-prerelease-eligibility",
        path="src/apm_cli/deps/git_semver_resolver.py",
        old="            if not (self._include_prerelease or prerelease_allowed(version, constraint)):",
        new="            if version.is_prerelease and not self._include_prerelease:",
        intent="Git-tag selection re-derives pre-release eligibility outside the owner (#5982).",
    ),
    MutationCase(
        guard_id="marketplace-integrations-producer-admission",
        rule_id="marketplace-integrations-producer-admission",
        path="src/apm_cli/bundle/agent_plugin_exporter.py",
        old="def _require_portable_agent_plugin(",
        new="def _require_portable_agent_plugin_X(",
        intent="Agent-plugin producer loses its portability admission gate.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-project-map",
        rule_id="marketplace-integrations-project-map",
        path="src/apm_cli/marketplace/registry.py",
        old="    declared = project_marketplace(name)\n",
        new="    declared = None\n",
        intent="A same-named registration silently overrides the root marketplaces: map.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-raw-diagnostics",
        rule_id="marketplace-integrations-raw-diagnostics",
        path="src/apm_cli/marketplace/models.py",
        old="structural_errors: tuple[str, ...] = ()",
        new="structural_errors: tuple[str, ...] = ('placeholder',)",
        intent="Raw structural diagnostics stop originating empty in the model owner.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-ref-pin-commit",
        rule_id="marketplace-integrations-ref-pin-commit",
        path="src/apm_cli/install/transaction.py",
        old=(
            "                self._discard_deploy_evidence()\n"
            "                self._ref_pins.discard()\n                try:"
        ),
        new="                self._discard_deploy_evidence()\n                try:",
        intent="A rolled-back install keeps its staged ref pins for a later commit.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-shared-source",
        rule_id="marketplace-integrations-shared-source",
        path="src/apm_cli/marketplace/catalog_origin.py",
        old="                    raise MarketplaceProvenanceError(\n                        shared_source_message(",
        new="                    raise MarketplaceProvenanceError(\n                        str(",
        intent="Update reports a stuck shared-source project with a message the owner does not render.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-source-admission",
        rule_id="marketplace-integrations-source-admission",
        path="src/apm_cli/marketplace/client.py",
        old=("        host = source.host\n        host_info = AuthResolver.classify_host"),
        new=(
            "        host = _host_from_url(source.url)\n"
            "        host_info = AuthResolver.classify_host"
        ),
        intent="Marketplace client reintroduces source-host parsing outside the owner.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-source-parsing",
        rule_id="marketplace-integrations-source-parsing",
        path="src/apm_cli/marketplace/ref_resolver.py",
        old="dependency = DependencyReference.parse(source_url)",
        new="dependency = urlparse(source_url)",
        intent="Marketplace entry coordinates stop parsing through DependencyReference.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-tag-pattern",
        rule_id="marketplace-integrations-tag-pattern",
        path="src/apm_cli/marketplace/tag_pattern.py",
        old="def validate_tag_pattern(",
        new="def validate_tag_pattern_X(",
        intent="Marketplace tag-pattern owner loses its validation entry point.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-version-precedence",
        rule_id="marketplace-integrations-version-precedence",
        path="src/apm_cli/marketplace/version_check.py",
        old="return _read_plugin_json_version(package_root)",
        new="return (None, 'disabled')",
        intent="Local marketplace version precedence skips the plugin.json fallback read.",
    ),
    MutationCase(
        guard_id="onboarding-metadata-only",
        rule_id="onboarding-metadata-only",
        path="src/apm_cli/adopt/discovery.py",
        old="validate_apm_package(path, read_only=True)",
        new="validate_apm_package(path, read_only=False)",
        intent="Discovery allows package admission to mutate the source it is inventorying.",
    ),
    MutationCase(
        guard_id="registry-delegation-apm-home-resolution",
        rule_id="registry_delegation.apm_home_resolution",
        path="src/apm_cli/core/scope.py",
        old='configured = os.environ.get("APM_HOME")',
        new='configured = os.environ.get("APM_ROOT")',
        intent="APM user metadata stops reading its canonical environment variable.",
    ),
    MutationCase(
        guard_id="registry-delegation-audit-target-selection",
        rule_id="registry_delegation.audit_target_selection",
        path="src/apm_cli/install/drift.py",
        old="def run_replay(config: ReplayConfig, logger: CheckLogger) -> Path:",
        new=(
            "def resolve_audit_targets(project_root): return []\n\n"
            "def run_replay(config: ReplayConfig, logger: CheckLogger) -> Path:"
        ),
        intent="Drift introduces a second audit target-selection owner.",
    ),
    MutationCase(
        guard_id="registry-delegation-bootstrap-project-name",
        rule_id="registry_delegation.bootstrap_project_name",
        path="src/apm_cli/core/project_name.py",
        old='DEFAULT_BOOTSTRAP_PROJECT_NAME = "my-project"',
        new='DEFAULT_BOOTSTRAP_PROJECT_NAME = "my-app"',
        intent="Bootstrap project-name owner drifts off its pinned fallback value.",
    ),
    MutationCase(
        guard_id="registry-delegation-build-id-verification",
        rule_id="registry_delegation.build_id_verification",
        path="src/apm_cli/compilation/build_id.py",
        old="def has_valid_build_id(content: str) -> bool:",
        new="def _has_valid_build_id_removed(content: str) -> bool:",
        intent="The Build ID owner loses its canonical verification entry point.",
    ),
    MutationCase(
        guard_id="registry-delegation-checkout-state-owner",
        rule_id="registry_delegation.checkout_state_owner",
        path="src/apm_cli/install/overlay_state.py",
        old="    if checkout is None:\n        return None\n    try:\n",
        new=(
            "    if checkout is None:\n"
            "        return None\n"
            '    (checkout.git_dir / "apm").mkdir(parents=True, exist_ok=True)\n'
            "    try:\n"
        ),
        intent="The overlay makes the per-clone <git-dir>/apm folder itself, beside the store.",
    ),
    MutationCase(
        guard_id="registry-delegation-checkout-state-owner-released-sources",
        rule_id="registry_delegation.checkout_state_owner",
        path="src/apm_cli/core/released_sources.py",
        old='            return checkout_state_file(\n                checkout.git_dir, f"released-sources/{key}", refuse_links=refuse_links\n            )\n',
        new='            return checkout.git_dir / "apm" / "released-sources" / f"{key}.json"\n',
        intent="The released-sources record builds its own <git-dir>/apm path again.",
    ),
    MutationCase(
        guard_id="registry-delegation-cli-startup-import-budget",
        rule_id="registry_delegation.cli_startup_imports",
        path="src/apm_cli/cli.py",
        old="from apm_cli.version_output import print_version\n",
        new=(
            "from apm_cli.version_output import print_version\n"
            "from apm_cli.commands.install import install\n"
        ),
        intent="CLI startup eagerly imports a command module again (and GitPython with it).",
    ),
    MutationCase(
        guard_id="registry-delegation-compiled-output-writes",
        rule_id="registry_delegation.compiled_output_writes",
        path="src/apm_cli/compilation/context_optimizer.py",
        old="class DirectoryAnalysis:",
        new=(
            "def _write_compiled_output(path, text): path.write_text(text)\n\n"
            "class DirectoryAnalysis:"
        ),
        intent="Compilation gains a direct write that bypasses CompiledOutputWriter.",
    ),
    MutationCase(
        guard_id="registry-delegation-console-construction",
        rule_id="registry_delegation.console_construction",
        path="src/apm_cli/commands/experimental.py",
        old="        table = new_table(",
        new="        table = Table(",
        intent="A command builds a Rich table outside the ASCII table factory.",
    ),
    MutationCase(
        guard_id="registry-delegation-console-streams",
        rule_id="registry_delegation.console_streams",
        path="src/apm_cli/commands/compile/cli.py",
        old='_rich_echo(f"  [x] {error}", color="red")',
        new='click.echo(f"  [x] {error}")',
        intent="A command prints an error line on stdout outside the console stream owner.",
    ),
    MutationCase(
        guard_id="registry-delegation-deny-refusal-owner",
        rule_id="registry_delegation.deny_refusal_owner",
        path="src/apm_cli/install/harness_overlay.py",
        old="    return replace(conflict, reason=deny_edit_refusal(conflict.path))",
        new=(
            '    return replace(conflict, reason=f"Refused {conflict.path}: policy "\n'
            '        "unmanaged_files: deny does not let the team\'s install keep it.")'
        ),
        intent="A second module spells the deny refusal of an edited file by hand (R17c).",
    ),
    MutationCase(
        guard_id="registry-delegation-deprecation-catalog",
        rule_id="registry_delegation.deprecation_catalog",
        path="src/apm_cli/commands/pack.py",
        old='logger.warning(deprecation_message("unpack"))',
        new=(
            "logger.warning(\"'apm unpack' is deprecated and will be removed in a future "
            'release.")'
        ),
        intent="A command re-spells a deprecation warning instead of reading the catalog.",
    ),
    MutationCase(
        guard_id="registry-delegation-experimental-flags",
        rule_id="registry_delegation.experimental_flags",
        path="src/apm_cli/version_output.py",
        old='        if is_enabled("verbose_version"):',
        new="        if False:",
        intent="A registered experimental flag loses its only reader.",
    ),
    MutationCase(
        guard_id="registry-delegation-harness-name-literals",
        rule_id="registry_delegation.harness_name_literals",
        path=".apm/architecture/harness-literal-legacy.json",
        old='    "kiro",\n',
        new="",
        intent="A harness whose literals live outside the registry leaves the legacy allowlist.",
    ),
    MutationCase(
        guard_id="registry-delegation-harness-user-root-resolution",
        rule_id="registry_delegation.harness_user_root_resolution",
        path="src/apm_cli/integration/lsp_integrator.py",
        old="return resolve_user_root(self.runtime)",
        new='return Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")',
        intent="LSP user config re-reads COPILOT_HOME outside the user-root owner.",
    ),
    MutationCase(
        guard_id="registry-delegation-init-discovery-user-profiles",
        rule_id="registry_delegation.init_discovery_user_profiles",
        path="src/apm_cli/adopt/discovery.py",
        old=(
            "                root, user_scope=user_scope, explicit_target=name, create_config=False,\n"
        ),
        new='                root, user_scope=user_scope, explicit_target="all", create_config=False,\n',
        intent="init expands raw user profiles again instead of install's scoped owner.",
    ),
    MutationCase(
        guard_id="registry-delegation-install-layering",
        rule_id="registry_delegation.install_layering",
        path="src/apm_cli/install/summary.py",
        old="from apm_cli.utils.themed_console import _rich_blank_line",
        new="from apm_cli.commands._helpers import _rich_blank_line",
        intent="The install summary imports the commands layer again.",
    ),
    MutationCase(
        guard_id="registry-delegation-install-target-selection",
        rule_id="registry_delegation.install_target_selection",
        path="src/apm_cli/install/pipeline.py",
        old="        )\n        target_decision = resolve_effective_target_decision(\n",
        new="        )\n        target_decision = _resolve_effective_target_decision_REMOVED(\n",
        intent="Install pipeline stops resolving the shared EffectiveTargetDecision.",
    ),
    MutationCase(
        guard_id="registry-delegation-intentional-stdout",
        rule_id="registry_delegation.intentional_stdout",
        path="src/apm_cli/commands/auth.py",
        old="            emit_intentional_stdout(line)",
        new="            click.echo(line)",
        intent="apm auth --export echoes its line through a stream holding a stale console handle.",
    ),
    MutationCase(
        guard_id="registry-delegation-interactive-questions",
        rule_id="registry_delegation.interactive_questions",
        path="src/apm_cli/commands/cache.py",
        old='interactive.confirm(f"Remove all cache content in {root}?", default=False)',
        new='click.confirm(f"Remove all cache content in {root}?", default=False)',
        intent="A command asks a question directly, under a live display that keeps painting.",
    ),
    MutationCase(
        guard_id="registry-delegation-json-error-source-free",
        rule_id="registry_delegation.json_error_source_free",
        path="src/apm_cli/commands/deps/cli.py",
        old='source_free_message("Error listing dependencies", e)',
        new='f"Error listing dependencies: {e}"',
        intent="A --format json error repeats exception text that may quote MCP values.",
    ),
    MutationCase(
        guard_id="registry-delegation-lens-observation",
        rule_id="registry_delegation.lens_observation",
        path="src/apm_cli/lens/verdict.py",
        old="def state(evidence: Evidence) -> State:",
        new="def _state_removed(evidence: Evidence) -> State:",
        intent="The apm list state owner loses its single evidence -> state judgment.",
    ),
    MutationCase(
        guard_id="registry-delegation-link-verdict-fill-owner",
        rule_id="registry_delegation.link_verdict_fill_owner",
        path="src/apm_cli/utils/path_security.py",
        old="    key = _judging_key(text) or _link_identity(text)\n",
        new=(
            "    key = _judging_key(text) or _link_identity(text)\n"
            '    _ = invocation_memo("path-security-user-owned-link")\n'
        ),
        intent="A link verdict memo is read beside its one fill owner, skipping the re-check.",
    ),
    MutationCase(
        guard_id="registry-delegation-manifest-target-declaration",
        rule_id="registry_delegation.target_vocabulary",
        path="src/apm_cli/install/target_filter.py",
        old='    package = getattr(package_source, "package", package_source)\n',
        new=(
            '    package = getattr(package_source, "package", package_source)\n'
            '    raw_targets = vars(package).get("targets")\n'
        ),
        intent="Package-target authorization re-reads the raw manifest targets field.",
    ),
    MutationCase(
        guard_id="registry-delegation-marketplace-catalog-policy",
        rule_id="registry_delegation.marketplace_catalog_policy",
        path="src/apm_cli/marketplace/client.py",
        old="    refuse_denied_catalog(source)  # a cache written before the rule is not served\n",
        new="",
        intent="A cached marketplace catalog is served without judging marketplace.allow.",
    ),
    MutationCase(
        guard_id="registry-delegation-mcp-effective-registries",
        rule_id="registry_delegation.mcp_effective_registries",
        path="src/apm_cli/policy/install_preflight.py",
        old="        registries = manifest_effective_registries(manifest_file(project_root))\n",
        new="        registries = {}\n",
        intent="An MCP-only install is judged against no registries again (#5779).",
    ),
    MutationCase(
        guard_id="registry-delegation-mcp-json-value-encoding",
        rule_id="registry_delegation.mcp_json_value_encoding",
        path="src/apm_cli/adapters/client/kiro.py",
        old="encoded, reason = encode_mcp_server(spec, adapter_env_reference(self), name, config)",
        new="encoded, reason = config, None",
        intent="The shared MCP JSON formatter stops applying the registry encoding.",
    ),
    MutationCase(
        guard_id="registry-delegation-module-ownership",
        rule_id="registry_delegation.module_ownership",
        path=".apm/architecture/unowned-modules.json",
        old='    "src/apm_cli/__init__.py",\n',
        new="",
        intent="A module with no owner drops off the shrink-only unowned allowlist.",
    ),
    MutationCase(
        guard_id="registry-delegation-native-settings-writer",
        rule_id="registry_delegation.native_settings_writer",
        path="src/apm_cli/copilot_plugins/settings.py",
        old="enabled = loaded.get(ENABLED_KEY)",
        new='enabled = loaded.get("enabledPlugins")',
        intent="A module outside the native settings owner spells an activation key again.",
    ),
    MutationCase(
        guard_id="registry-delegation-openapm-schema-id-grammar",
        rule_id="registry_delegation.openapm_schema_id_grammar",
        path="src/apm_cli/models/manifest_contract.py",
        old="from .openapm_schema_id import SCHEMA_BASE as _SCHEMAS\n",
        new='_SCHEMAS = "https://microsoft.github.io/apm/specs/schemas/"\n',
        intent="The manifest negotiator spells the schema base URL instead of the shared grammar.",
    ),
    MutationCase(
        guard_id="registry-delegation-output-diagnostics",
        rule_id="registry_delegation.output_diagnostics",
        path="src/apm_cli/commands/marketplace/__init__.py",
        old=(
            'return STATUS_SYMBOLS["warning"] if check.informational '
            'else STATUS_SYMBOLS["error"]\n'
            '    return STATUS_SYMBOLS["info"] if check.informational '
            'else STATUS_SYMBOLS["check"]'
        ),
        new=(
            'return "[!]" if check.informational else "[x]"\n'
            '    return "[i]" if check.informational else "[+]"'
        ),
        intent="Doctor status icons hard-code glyphs instead of console STATUS_SYMBOLS.",
    ),
    MutationCase(
        guard_id="registry-delegation-personal-state-readers",
        rule_id="registry_delegation.personal_state_readers",
        path="src/apm_cli/commands/pack.py",
        old="import click\n",
        new="import click\n\nfrom apm_cli.personal.store import read_record  # noqa: F401\n",
        intent="apm pack starts reading the private per-checkout personal skill record.",
    ),
    MutationCase(
        guard_id="registry-delegation-personal-state-readers-audit",
        rule_id="registry_delegation.personal_state_readers",
        path="src/apm_cli/commands/audit.py",
        old="import click\n",
        new="import click\n\nfrom apm_cli.personal.store import read_record  # noqa: F401\n",
        intent="apm audit reads the personal record directly instead of through the scanner's exclusion.",
    ),
    MutationCase(
        guard_id="registry-delegation-policy-target-projection",
        rule_id="registry_delegation.policy_target_projection",
        path="src/apm_cli/policy/policy_checks.py",
        old="            manifest_decision.canonical_targets,\n",
        new="            raw_yml,\n",
        intent="Audit judges compilation-target policy from the raw manifest dict.",
    ),
    MutationCase(
        guard_id="registry-delegation-process-interrupt-signals",
        rule_id="registry_delegation.process_interrupt_signals",
        path="src/apm_cli/cli.py",
        old="    _route_sigterm_to_interrupt()\n",
        new="",
        intent="The CLI entry stops routing SIGTERM to the interrupt rollback path.",
    ),
    MutationCase(
        guard_id="registry-delegation-project-scope-eligibility",
        rule_id="registry_delegation.project_scope_eligibility",
        path="src/apm_cli/install/phases/targets.py",
        old="        _user_only = [t.name for t in targets if not t.project_scope_supported]\n",
        new='        _user_only = [t.name for t in targets if t.name == "copilot-cowork"]\n',
        intent="Install's project-scope gate checks a literal name again, not the profile owner.",
    ),
    MutationCase(
        guard_id="registry-delegation-runtime-descriptors",
        rule_id="registry_delegation.runtime_descriptors",
        path="src/apm_cli/commands/runtime.py",
        old=(
            '@click.argument("runtime_name", type=click.Choice(runtime_names()))\n'
            '@click.option("--version", help="Specific version to install")'
        ),
        new=(
            '@click.argument("runtime_name", type=click.Choice(["copilot", "codex"]))\n'
            '@click.option("--version", help="Specific version to install")'
        ),
        intent="Runtime command hard-codes runtime names instead of the registry vocabulary.",
    ),
    MutationCase(
        guard_id="registry-delegation-runtime-setup-runnable",
        rule_id="registry_delegation.runtime_setup_runnable",
        path="scripts/runtime/setup-llm.sh",
        old='    require_runnable "$llm_wrapper" "LLM runtime"',
        new='    log_success "$llm_wrapper" "LLM runtime"',
        intent="LLM setup reports success without asking the shared runnable probe.",
    ),
    MutationCase(
        guard_id="registry-delegation-scope-manifest-path",
        rule_id="registry_delegation.scope_manifest_path",
        path="src/apm_cli/install/phases/policy_gate.py",
        old="return discover_policy_with_chain(_policy_root(ctx))",
        new="return discover_policy_with_chain(ctx.project_root)",
        intent="User-scope install policy discovery reads the deploy root again.",
    ),
    MutationCase(
        guard_id="registry-delegation-sigterm-termination-request",
        rule_id="registry_delegation.sigterm_termination_request",
        path="src/apm_cli/cli.py",
        old="    request_termination()\n",
        new="    raise KeyboardInterrupt\n",
        intent="The SIGTERM handler stops recording the request, so a dropped interrupt is lost.",
    ),
    MutationCase(
        guard_id="registry-delegation-skill-copy-collision",
        rule_id="registry_delegation.skill_copy_collision",
        path="src/apm_cli/integration/skill_integrator.py",
        old=(
            "                    if force and BaseIntegrator.check_collision(\n"
            "                        target, rel_path, set(), True, diagnostics=diagnostics\n"
            "                    ):\n"
        ),
        new="                    if False:\n",
        intent="A sub-skill copy skips the writer-keyed tracked-file keep under --force (F-E).",
    ),
    MutationCase(
        guard_id="registry-delegation-target-vocabulary",
        rule_id="registry_delegation.target_vocabulary",
        path="src/apm_cli/commands/uninstall/engine.py",
        old="config_target = list(apm_package.canonical_targets)",
        new="config_target = list(apm_package.targets)",
        intent="A manifest consumer reads raw targets instead of canonical_targets.",
    ),
    MutationCase(
        guard_id="registry-delegation-user-invocable-resolution",
        rule_id="registry_delegation.user_invocable_resolution",
        path="src/apm_cli/primitives/models.py",
        old="def resolve_user_invocable(metadata: dict) -> bool:",
        new="def _resolve_user_invocable_removed(metadata: dict) -> bool:",
        intent="The user-invocable owner loses its single interpretation entry point.",
    ),
    MutationCase(
        guard_id="registry-delegation-version-rendering",
        rule_id="registry_delegation.version_rendering",
        path="src/apm_cli/version_output.py",
        old="def print_version(ctx: click.Context, param: click.Parameter | None, value: bool) -> None:",
        new="def _print_version_removed(ctx: click.Context, param: click.Parameter | None, value: bool) -> None:",
        intent="The version renderer loses its canonical print_version definition.",
    ),
    MutationCase(
        guard_id="transport-platform-ado-validation-bearer-fallback",
        rule_id="transport-platform-host-credential-resolution",
        path="src/apm_cli/install/validation.py",
        old="            run_result = auth_resolver.try_with_fallback(",
        new="            run_result = _bypass_ado_auth_chain(",
        intent="Install validation bypasses the canonical ADO credential chain.",
    ),
    MutationCase(
        guard_id="transport-platform-ado-validation-caller-config",
        rule_id="transport-platform-host-credential-resolution",
        path="src/apm_cli/deps/clone_engine.py",
        old=(
            "                    attempt.effective_url or attempt_url,\n"
            "                    base_env=host.git_env,"
        ),
        new=(
            "                    attempt.effective_url or attempt_url,\n"
            "                    base_env=None,"
        ),
        intent="Tokenless ADO clone attempts discard caller-owned Git configuration.",
    ),
    MutationCase(
        guard_id="transport-platform-ado-validation-clone-bearer-fallback",
        rule_id="transport-platform-host-credential-resolution",
        path="src/apm_cli/deps/clone_engine.py",
        old='                    host.auth_resolver.try_with_fallback(\n                        dep_host or "dev.azure.com",',
        new='                    _run_ado_chain_locally(\n                        dep_host or "dev.azure.com",',
        intent="Clone execution bypasses AuthResolver's ADO credential chain.",
    ),
    MutationCase(
        guard_id="transport-platform-ado-validation-helper-suppression",
        rule_id="transport-platform-host-credential-resolution",
        path="src/apm_cli/core/auth.py",
        old='        if host_kind == "ado" and not token:',
        new='        if host_kind == "generic" and not token:',
        intent="Tokenless ADO environments can reactivate native Git helpers.",
    ),
    MutationCase(
        guard_id="transport-platform-archive-extraction-limits",
        rule_id="transport-platform-archive-extraction-limits",
        path="src/apm_cli/utils/archive.py",
        old="        self._inputs.claim(name, is_dir=False, error_type=error_type)\n",
        new="        pass\n",
        intent="A link left out of a path: install skips the archive's duplicate-entry claims (#7078).",
    ),
    MutationCase(
        guard_id="transport-platform-artifactory-full-commit-sha",
        rule_id="transport-platform-artifactory-full-commit-sha",
        path="src/apm_cli/utils/github_host.py",
        old="    if is_full_commit_sha(ref):",
        new="    if False and is_full_commit_sha(ref):",
        intent="Artifactory archive routing stops consulting the full commit SHA owner.",
    ),
    MutationCase(
        guard_id="transport-platform-artifactory-netrc-isolation",
        rule_id="transport-platform-artifactory-netrc-isolation",
        path="src/apm_cli/deps/artifactory_entry.py",
        old="                    with _NoNetrcSession() as session:",
        new="                    with _requests.Session() as session:",
        intent="Direct Artifactory entry requests regain ambient netrc credentials.",
    ),
    MutationCase(
        guard_id="transport-platform-auth-outcome-owner",
        rule_id="transport-platform-auth-outcome-owner",
        path="src/apm_cli/policy/discovery.py",
        old="        if response.status_code != 200:\n            raise AuthAttemptFailed(response=response)\n        return response\n\n    try:\n        resp = auth_resolver.try_with_fallback(",
        new="        if response.status_code in (401, 403):\n            raise AuthAttemptFailed(response=response)\n        return response\n\n    try:\n        resp = auth_resolver.try_with_fallback(",
        intent="ADO policy fetch regrows a local 401/403 auth classification.",
    ),
    MutationCase(
        guard_id="transport-platform-auth-phrase-owner",
        rule_id="transport-platform-auth-phrase-owner",
        path="src/apm_cli/deps/github_rate_limit.py",
        old="        if any(signal in normalized for signal in GITHUB_THROTTLE_BODY_SIGNALS):",
        new=(
            "        if any(\n"
            "            signal in normalized\n"
            '            for signal in ("api rate limit exceeded", "secondary rate limit")\n'
            "        ):"
        ),
        intent="The deps throttle classifier regrows its own phrase table beside auth_outcome.",
    ),
    MutationCase(
        guard_id="transport-platform-authenticated-egress",
        rule_id="transport-platform-authenticated-egress",
        path="src/apm_cli/marketplace/builder.py",
        old="resp = origin_bounded_request(",
        new="resp = urllib.request.urlopen(",
        intent="Credentialed marketplace metadata fetches return to urllib, outside the owners.",
    ),
    MutationCase(
        guard_id="transport-platform-authenticated-egress-credential-headers",
        rule_id="transport-platform-authenticated-egress",
        path="src/apm_cli/deps/download_strategies.py",
        old="return cfg.headers_for(scheme, host)",
        new='return {"Authorization": f"Bearer {cfg.token}"}',
        intent="Artifactory downloads assemble a credential header outside its owners.",
    ),
    MutationCase(
        guard_id="transport-platform-cache-cleanup-outcome",
        rule_id="transport-platform-cache-cleanup-outcome",
        path="src/apm_cli/cache/git_cache.py",
        old="return clean_cache_buckets((self._db_root, self._checkouts_root))",
        new="return [str(entry) for entry in self._db_root.iterdir()]",
        intent="GitCache reintroduces its own traversal and outcome authority.",
    ),
    MutationCase(
        guard_id="transport-platform-cached-repo-git",
        rule_id="transport-platform-cached-repo-git",
        path="src/apm_cli/cache/git_cache.py",
        old="if not self._bare_trusted(bare_dir, url=url, env=env):\n            raise RuntimeError(",
        new="if False:\n            raise RuntimeError(",
        intent="A fetch into a cached bare runs Git without the owner's trust check.",
    ),
    MutationCase(
        guard_id="transport-platform-checkout-verified",
        rule_id="transport-platform-checkout-verified",
        path="src/apm_cli/cache/git_cache.py",
        old="if verify_checkout(checkout, sha, paths=sparse_paths, cone=cone, env=verify_env):",
        new="if True:",
        intent="A cached checkout is returned without verifying it against its commit.",
    ),
    MutationCase(
        guard_id="transport-platform-clone-connect-retry",
        rule_id="transport-platform-clone-connect-retry",
        path="src/apm_cli/deps/clone_engine.py",
        old="_clone(url, _env_for(attempt, url), target_path)",
        new="clone_action(url, _env_for(attempt, url), target_path)",
        intent="A transport attempt invokes the clone action without canonical connection recovery.",
    ),
    MutationCase(
        guard_id="transport-platform-credential-origin-scope",
        rule_id="transport-platform-credential-origin-scope",
        path="src/apm_cli/deps/download_strategies.py",
        old="return cfg.headers_for(scheme, host)",
        new="return cfg.get_headers()",
        intent="Artifactory downloads attach the registry token to any requested origin.",
    ),
    MutationCase(
        guard_id="transport-platform-credential-report-owner",
        rule_id="transport-platform-credential-report-owner",
        path="src/apm_cli/core/auth_chain.py",
        old="    elif outcome.is_verified_rejection:",
        new="    elif outcome.is_auth_failure:",
        intent="Helper credentials are erased after a 403 or a sign-in redirect, not only a 401.",
    ),
    MutationCase(
        guard_id="transport-platform-credential-value-rendering",
        rule_id="transport-platform-credential-value-rendering",
        path="src/apm_cli/commands/config.py",
        old='                _echo_setting(f"registry.{reg_name}.token", body["token"], indent="  ")\n',
        new=(
            '                _echo_setting(f"registry.{reg_name}.token", body["token"], indent="  ")\n'
            '                click.echo(body["token"])\n'
        ),
        intent="apm config echoes a stored registry token outside the owner's mask.",
    ),
    MutationCase(
        guard_id="transport-platform-deploy-store-verified-reads",
        rule_id="transport-platform-deploy-store-verified-reads",
        path="src/apm_cli/cache/deploy_store.py",
        old="if data is None or canonical_digest(data) != key:",
        new="if data is None:",
        intent="A deploy store read returns bytes without re-hashing them against the key.",
    ),
    MutationCase(
        guard_id="transport-platform-direct-output-sites",
        rule_id="transport-platform-direct-output-sites",
        path="src/apm_cli/core/json_envelope.py",
        old="    click.echo(text)\n",
        new="    click.echo(text)\n    print(doc)\n",
        intent="A new direct print beside the JSON emit bypasses the console helpers.",
    ),
    MutationCase(
        guard_id="transport-platform-egress-route-policy",
        rule_id="transport-platform-egress-route-policy",
        path="src/apm_cli/install/pipeline.py",
        old="if is_refused(EgressSurface.SOURCE_PROBE):",
        new="if False:",
        intent="The update auth preflight probes source hosts without asking the egress-route owner.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/utils/git_env.py",
        old="        return _resolve_trusted_executable(name)\n",
        new="        return shutil.which(name)\n",
        intent="The helper owner searches PATH, working directory included, itself.",
    ),
    MutationCase(
        guard_id="transport-platform-git-cache-identity",
        rule_id="transport-platform-git-cache-identity",
        path="src/apm_cli/deps/shared_clone_cache.py",
        old=(
            "        repository = normalize_repo_url(repository_url)\n"
            "        repository_shard = cache_shard_key(repository)"
        ),
        new=(
            "        repository = repository_url\n"
            "        repository_shard = cache_shard_key(repository)"
        ),
        intent="Shared clone cache keys on a raw URL instead of the normalized identity.",
    ),
    MutationCase(
        guard_id="transport-platform-git-child-environment",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/utils/git_env.py",
        old='        "GIT_CONFIG",',
        new='        "GIT_CONFIG_UNSAFE",',
        intent="Git children retain the repository-local config override.",
    ),
    MutationCase(
        guard_id="transport-platform-git-clone-hooks-disabled",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/utils/git_env.py",
        old='    return "-c", "core.hooksPath=/dev/null"',
        new='    return "-c", "core.hooksPath=.githooks"',
        intent="Dependency clones reactivate repository-provided checkout hooks.",
    ),
    MutationCase(
        guard_id="transport-platform-git-clone-templates-disabled",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/utils/git_env.py",
        old='    return ("--template=",)',
        new='    return ("--template=.git-templates",)',
        intent="Dependency clones load repository template configuration.",
    ),
    MutationCase(
        guard_id="transport-platform-git-credential-origin",
        rule_id="transport-platform-git-credential-origin",
        path="src/apm_cli/utils/git_env.py",
        old="        http_url=transport_url if retain_auth else None,",
        new="        http_url=None,",
        intent="A credential-free git env follows redirects to other hosts again (#6024 D1).",
    ),
    MutationCase(
        guard_id="transport-platform-git-credential-origin-routing",
        rule_id="transport-platform-git-credential-origin",
        path="src/apm_cli/marketplace/ref_resolver.py",
        old=(
            "            fetch = run_moved_once(\n"
            "                _fetch, url, lambda moved: git_network_env(moved, env, git_dir=bare)\n"
            "            )"
        ),
        new="            fetch = _fetch(url)",
        intent="The marketplace commit probe runs git fetch directly, bypassing the owner.",
    ),
    MutationCase(
        guard_id="transport-platform-git-diagnostic-redaction",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/deps/git_file_transport.py",
        old="            safe_stderr = redact_git_diagnostic(result.stderr.strip())",
        new="            safe_stderr = result.stderr.strip()",
        intent="Sparse Git failures expose Authorization header values.",
    ),
    MutationCase(
        guard_id="transport-platform-git-diagnostic-redaction-debug",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/deps/github_downloader.py",
        old='        print(f"[DEBUG] {redact_git_diagnostic(message)}", file=sys.stderr)',
        new='        print(f"[DEBUG] {message}", file=sys.stderr)',
        intent="Downloader debug output renders raw Git diagnostics.",
    ),
    MutationCase(
        guard_id="transport-platform-git-diagnostic-sanitizer-ownership",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/deps/github_downloader_validation.py",
        old='_SHA_RE = re.compile(r"[0-9a-fA-F]{7,40}")',
        new=(
            '_SHA_RE = re.compile(r"[0-9a-fA-F]{7,40}")\n\n'
            "def _sanitize_git_error(value: str) -> str:\n"
            "    return value"
        ),
        intent="A downloader helper introduces a competing Git diagnostic sanitizer.",
    ),
    MutationCase(
        guard_id="transport-platform-git-diagnostic-sanitizer-ownership-downloader",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/deps/github_downloader.py",
        old="        return redact_git_diagnostic(error_message)",
        new="        return error_message",
        intent="The downloader compatibility sanitizer stops delegating to the owner.",
    ),
    MutationCase(
        guard_id="transport-platform-git-diagnostic-token-shapes",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/utils/git_env.py",
        old="github_pat_",
        new="github_bad_",
        intent="Fine-grained GitHub PATs stop being redacted from Git diagnostics.",
    ),
    MutationCase(
        guard_id="transport-platform-git-diagnostic-token-shapes-jwt",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/utils/git_env.py",
        old="eyJ[A-Za-z0-9_-]",
        new="bad[A-Za-z0-9_-]",
        intent="Bare AAD bearer JWTs stop being redacted from Git diagnostics.",
    ),
    MutationCase(
        guard_id="transport-platform-git-output-decoding",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/deps/git_file_transport.py",
        old="            result = run_git_text(\n                cmd,\n",
        new="            result = subprocess.run(\n                cmd,\n                text=True,\n",
        intent="Sparse Git output decodes with the locale codec and crashes on cp936.",
    ),
    MutationCase(
        guard_id="transport-platform-git-semver-preflight",
        rule_id="transport-platform-git-semver-preflight",
        path="src/apm_cli/install/helpers/ref_reuse.py",
        old="if not is_git_semver_resolution_eligible(dep_ref):",
        new="if False:  # bypassed eligibility check",
        intent="Ref reuse drops the semver preflight eligibility gate.",
    ),
    MutationCase(
        guard_id="transport-platform-git-semver-remote-auth",
        rule_id="transport-platform-git-semver-preflight",
        path="src/apm_cli/install/helpers/ref_reuse.py",
        old="        git_env_factory=resolver_git_env_factory,",
        new="        git_env=None,",
        intent="Semver resolution stops creating remote Git environments lazily on cache miss.",
    ),
    MutationCase(
        guard_id="transport-platform-git-single-remote-fetch",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/cache/git_cache.py",
        old="            fallback_fetch_args += [url, *_FALLBACK_REFSPECS]",
        new='            fallback_fetch_args += ["--all"]',
        intent="A failed SHA fetch fans out to every configured remote.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-credentials-out-of-argv",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/deps/clone_engine.py",
        old="                    use_ssh=False,\n                    dep_ref=dep_ref,\n                )",
        new="                    use_ssh=False,\n                    dep_ref=dep_ref,\n                    token=token,\n                )",
        intent="Authenticated GitHub clone URLs regain process-visible credentials.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-header-specificity",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/utils/git_env.py",
        old='                "--get-urlmatch",',
        new='                "--get-regexp",',
        intent="Git URL-scoped header precedence falls back to config order.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-header-specificity-fence",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/utils/git_env.py",
        old="    if not managed and not reset_headers and not helper_reset:",
        new="    if not managed and not reset_headers:",
        intent="Credential-helper-only fences fail to remove ambient helpers.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-header-specificity-fence-malformed-values",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/utils/git_env.py",
        old='    if any(character in value for character in ("\\r", "\\n", "\\0")):',
        new="    if False:",
        intent="Ambient extraHeader values can retain header-injection delimiters.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-header-specificity-fence-managed-auth",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/utils/git_env.py",
        old='    env[_MANAGED_GIT_AUTH_INTENT_ENV] = "1"',
        new='    env[_MANAGED_GIT_AUTH_INTENT_ENV] = "0"',
        intent="Managed authentication loses its explicit rewrite-safety intent.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-rewrite-enforcement",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/utils/git_env.py",
        old="    effective_url, snapshot = _validated_git_url_rewrite_policy(",
        new=(
            "    effective_url, snapshot = "
            "(lambda *_args, **_kwargs: (None, _GitConfigSnapshot((), (), ())))("
        ),
        intent="The canonical network environment bypasses URL rewrite validation.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-rewrite-once",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/deps/clone_engine.py",
        old="                url = attempt.requested_url",
        new="                url = attempt.effective_url",
        intent="Clone execution applies an already-resolved URL rewrite a second time.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-rewrite-recovery",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/marketplace/client.py",
        old='            reason = f"{reason}; {exc.recovery_hint}"',
        new="            reason = reason",
        intent="Marketplace wrapping drops the safe Git rewrite inspection command.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-rewrite-routing",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/deps/bare_cache.py",
        old="                    remote_env = git_network_env(url, env, git_dir=target)",
        new="                    remote_env = sanitize_for_git(env)",
        intent="Shared bare clones bypass the canonical network Git environment owner.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-rewrite-routing-validation",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/install/validation.py",
        old="    transport_plan = ado_downloader._transport_selector.select(",
        new="    transport_plan = _legacy_validation_transport_plan(",
        intent="Positional validation bypasses the canonical TransportSelector.",
    ),
    MutationCase(
        guard_id="transport-platform-git-url-rewrite-safety",
        rule_id="transport-platform-git-child-environment",
        path="src/apm_cli/deps/git_auth_env.py",
        old='class GitAuthEnvBuilder:\n    """Build the various git env dicts the downloader needs."""',
        new=(
            "class GitAuthEnvBuilder:\n"
            '    """Build the various git env dicts the downloader needs."""\n\n'
            "    @staticmethod\n"
            "    def has_https_to_http_url_rewrite(\n"
            "        remote_url: str, env: dict[str, str]\n"
            "    ) -> bool:\n"
            "        return False"
        ),
        intent="GitAuthEnvBuilder regains a parallel URL rewrite safety policy.",
    ),
    MutationCase(
        guard_id="transport-platform-github-api-base-owner",
        rule_id="transport-platform-github-api-base-owner",
        path="src/apm_cli/policy/discovery.py",
        old='api_url = f"{github_api_base(host, port)}/repos/{owner}/{repo}/contents/{file_path}"',
        new='api_url = f"https://{host}/api/v3/repos/{owner}/{repo}/contents/{file_path}"',
        intent="A call site regrows an inline GitHub-family API base outside host_providers.",
    ),
    MutationCase(
        guard_id="transport-platform-github-credential-class",
        rule_id="transport-platform-github-credential-class",
        path="src/apm_cli/core/host_providers.py",
        old='return host.endswith(".ghe.com")',
        new='return host.endswith((".ghe.com", ".github.io"))',
        intent="The GitHub token chain widens beyond github.com, *.ghe.com and GITHUB_HOST.",
    ),
    MutationCase(
        guard_id="transport-platform-github-host-env-owner",
        rule_id="transport-platform-github-host-env-owner",
        path="src/apm_cli/policy/_github_family.py",
        old="    gh_host = predicate_github_host()\n",
        new='    gh_host = os.environ.get("GITHUB_HOST", "").lower()\n',
        intent="A policy host check reads GITHUB_HOST raw via os.environ.get, bypassing the owner.",
    ),
    MutationCase(
        guard_id="transport-platform-github-throttle",
        rule_id="transport-platform-github-throttle",
        path="src/apm_cli/deps/download_strategies.py",
        old="def _debug(message: str) -> None:",
        new=(
            "def _check_rate(resp):\n"
            '    return resp.headers.get("X-RateLimit-Remaining")\n\n\n'
            "def _debug(message: str) -> None:"
        ),
        intent="A parallel throttle classifier appears outside deps/github_rate_limit.py.",
    ),
    MutationCase(
        guard_id="transport-platform-gitlab-sparse-plan",
        rule_id="transport-platform-gitlab-sparse-plan",
        path="src/apm_cli/deps/download_strategies.py",
        old="        if rest_eligible:",
        new="        if True:  # bypass rest_eligible",
        intent="GitLab file downloads bypass the executed HTTPS plan gate before REST.",
    ),
    MutationCase(
        guard_id="transport-platform-gitlab-token-mask-owner",
        rule_id="transport-platform-gitlab-token-mask-owner",
        path="src/apm_cli/core/plugin_manifest.py",
        old='    r"|" + gitlab_token_pattern() + r""\n',
        new='    r"|glpat-[A-Za-z0-9_-]{20,}"\n',
        intent="The .mcp.json value scrubber regrows its own GitLab mask that stops at '.'.",
    ),
    MutationCase(
        guard_id="transport-platform-held-directory-release",
        rule_id="transport-platform-held-directory-release",
        path="src/apm_cli/core/deployment_reanchor.py",
        old="            release_held(current)\n            current.rename(target)\n",
        new="            current.rename(target)\n",
        intent="A re-anchor move renames a package directory path resolution may still hold.",
    ),
    MutationCase(
        guard_id="transport-platform-held-root-registration",
        rule_id="transport-platform-held-root-registration",
        path="src/apm_cli/commands/uninstall/engine.py",
        old="from ...utils.realpath_win import release_held\n",
        new="from ...utils.realpath_win import register_held_root, release_held\n",
        intent="A module other than package activation can register a held directory.",
    ),
    MutationCase(
        guard_id="transport-platform-hidden-forbidden-routing",
        rule_id="transport-platform-hidden-forbidden-routing",
        path="src/apm_cli/core/host_providers.py",
        old="    normalized_host = bare_host(host)\n",
        new="    normalized_host = host.lower()\n",
        intent="Host classification keeps a trailing dot, so a throttled 'github.com.' escalates.",
    ),
    MutationCase(
        guard_id="transport-platform-hook-command-display",
        rule_id="transport-platform-hook-command-display",
        path="src/apm_cli/integration/hook_ownership.py",
        old="display_hook_command('; '.join(commands))",
        new="'; '.join(commands)",
        intent="The kept-entry notice prints a hook command without the display owner.",
    ),
    MutationCase(
        guard_id="transport-platform-host-credential-resolution",
        rule_id="transport-platform-host-credential-resolution",
        path="src/apm_cli/deps/download_strategies.py",
        old="def _debug(message: str) -> None:",
        new=(
            "def _bad_token_read(self):\n"
            "    return self._host.ado_token\n\n\n"
            "def _debug(message: str) -> None:"
        ),
        intent="A downloader reads an ADO token off the host instead of via AuthResolver.",
    ),
    MutationCase(
        guard_id="transport-platform-host-lookup-port",
        rule_id="transport-platform-host-lookup-port",
        path="src/apm_cli/marketplace/client.py",
        old="AuthResolver.classify_host(source.host, port=source.port)",
        new="AuthResolver.classify_host(source.host)",
        intent="A marketplace on a non-default port is looked up on the host's default port.",
    ),
    MutationCase(
        guard_id="transport-platform-host-reference-coordinates",
        rule_id="transport-platform-host-reference-coordinates",
        path="src/apm_cli/models/dependency/host_virtual.py",
        old="def parse_host_qualified_reference(",
        new="def parse_host_qualified_reference_disabled(",
        intent="Host-qualified reference parsing loses its canonical coordinate owner.",
    ),
    MutationCase(
        guard_id="transport-platform-http-session-construction",
        rule_id="transport-platform-http-session-construction",
        path="src/apm_cli/registry/client.py",
        old="self._session = CredentialScopedSession(ambient_credentials=False)",
        new="self._session = requests.Session()",
        intent="The MCP registry client builds an ad hoc session outside the credential-origin owner.",
    ),
    MutationCase(
        guard_id="transport-platform-https-api-port",
        rule_id="transport-platform-https-api-port",
        path="src/apm_cli/marketplace/audit.py",
        old="port = marketplace_source.https_port if host == marketplace_source.host else None",
        new="port = marketplace_source.port if host == marketplace_source.host else None",
        intent="marketplace audit reads an ssh:// marketplace's plugins on its SSH port.",
    ),
    MutationCase(
        guard_id="transport-platform-inherited-stdio-children",
        rule_id="transport-platform-inherited-stdio-children",
        path="src/apm_cli/core/token_manager.py",
        old='                [get_gh_executable(), "auth", "token", "--hostname", host],\n                capture_output=True,\n',
        new='                [get_gh_executable(), "auth", "token", "--hostname", host],\n',
        intent="gh auth token's child inherits stdout, so the token it prints reaches the terminal.",
    ),
    MutationCase(
        guard_id="transport-platform-link-copy-release",
        rule_id="transport-platform-link-copy-release",
        path="src/apm_cli/utils/file_ops.py",
        old="        robust_copytree(src, dst, symlinks=True)\n",
        new="        shutil.copytree(src, dst, symlinks=True)\n",
        intent="A directory entry is copied with its links without dropping proofs at the destination.",
    ),
    MutationCase(
        guard_id="transport-platform-logical-home-rebase",
        rule_id="transport-platform-logical-home-rebase",
        path="src/apm_cli/core/_deployment_queries.py",
        old="        logical_root = logical_home_path(root)\n",
        new="        logical_root = None\n",
        intent="Receipt lookup stops retrying a missed root under the configured HOME spelling.",
    ),
    MutationCase(
        guard_id="transport-platform-ls-remote-tag-commits",
        rule_id="transport-platform-ls-remote-tag-commits",
        path="src/apm_cli/marketplace/ref_resolver.py",
        old="            if refname not in commits:",
        new='            if refname.endswith("^{}"):',
        intent="The marketplace parser interprets peeled ^{} records outside tag_commit_shas.",
    ),
    MutationCase(
        guard_id="transport-platform-marketplace-catalog-credentials",
        rule_id="transport-platform-marketplace-catalog-credentials",
        path="src/apm_cli/marketplace/client.py",
        old="            bind_query=credential.presented,\n            ambient_credentials=False,\n",
        new="            bind_query=credential.presented,\n            ambient_credentials=True,\n",
        intent="Hosted catalog requests regain ambient .netrc credentials.",
    ),
    MutationCase(
        guard_id="transport-platform-marketplace-package-remote",
        rule_id="transport-platform-marketplace-package-remote",
        path="src/apm_cli/marketplace/resolver.py",
        old="            dep_ref = lookup",
        new="            dep_ref = None",
        intent="Marketplace version resolution drops the canonical package-remote handoff.",
    ),
    MutationCase(
        guard_id="transport-platform-network-host-parsing",
        rule_id="transport-platform-network-host-parsing",
        path="src/apm_cli/install/mcp/warnings.py",
        old="ip = parse_host_address(bare)",
        new="ip = None  # bypass",
        intent="MCP warnings stop classifying host literals through utils/net.py.",
    ),
    MutationCase(
        guard_id="transport-platform-origin-bounded-redirect",
        rule_id="transport-platform-origin-bounded-redirect",
        path="src/apm_cli/deps/registry/client.py",
        old="            return origin_bounded_request(\n                self._session,\n",
        new="            return self._session.request(\n",
        intent="Registry requests bypass the origin-bounded redirect owner.",
    ),
    MutationCase(
        guard_id="transport-platform-private-not-found-owner",
        rule_id="transport-platform-private-not-found-owner",
        path="src/apm_cli/core/host_providers.py",
        old="        allow_credential_helper=False,\n        masks_private_as_not_found=False,\n",
        new="        allow_credential_helper=False,\n",
        intent="An Azure DevOps 404 reads as a masked private repository and unlocks a fill.",
    ),
    MutationCase(
        guard_id="transport-platform-proxy-http-token",
        rule_id="transport-platform-proxy-http-token",
        path="src/apm_cli/deps/registry_proxy.py",
        old="        if token and not http_token_allowed(parsed.scheme, host):",
        new="        if False and token and not http_token_allowed(parsed.scheme, host):",
        intent="The proxy token is attached over http to any host without the owner's verdict.",
    ),
    MutationCase(
        guard_id="transport-platform-ref-freshness",
        rule_id="transport-platform-ref-freshness",
        path="src/apm_cli/install/helpers/ref_seed.py",
        old="if not freshness_policy.allows_lock_seed:",
        new="if ctx.update_refs or ctx.refresh:",
        intent="Ref seeding makes a parallel freshness decision outside RefFreshnessPolicy.",
    ),
    MutationCase(
        guard_id="transport-platform-release-metadata-discovery",
        rule_id="transport-platform-release-metadata-discovery",
        path="src/apm_cli/utils/version_checker.py",
        old="and effective_repo == _DEFAULT_REPO",
        new="and True",
        intent="Release metadata recovery drops the exact public repository boundary.",
    ),
    MutationCase(
        guard_id="transport-platform-resolved-ref-display",
        rule_id="transport-platform-resolved-ref-display",
        path="src/apm_cli/commands/find.py",
        old="    ref_part = display_ref(dep.resolved_ref)\n",
        new="    ref_part = dep.resolved_ref\n",
        intent="apm find --source prints a lock-only resolved_ref without display_ref.",
    ),
    MutationCase(
        guard_id="transport-platform-resolved-value-registration",
        rule_id="transport-platform-resolved-value-registration",
        path="src/apm_cli/core/token_manager.py",
        old="                register_secret(token)\n                return token\n",
        new="                return token\n",
        intent="gh auth token returns its token without registering it, so output shows it.",
    ),
    MutationCase(
        guard_id="transport-platform-resolved-value-sinks",
        rule_id="transport-platform-resolved-value-sinks",
        path="src/apm_cli/core/json_envelope.py",
        old="    text = json.dumps(mask_json_leaves(doc, known), indent=2, ensure_ascii=True)\n",
        new="    text = json.dumps(doc, indent=2, ensure_ascii=True)\n",
        intent="The JSON document is written around the sink owner, unmasked.",
    ),
    MutationCase(
        guard_id="transport-platform-revision-pin-lock-consistency",
        rule_id="transport-platform-revision-pin-lock-consistency",
        path="src/apm_cli/drift.py",
        old="or revision_pin_mismatch(dep_ref.reference, locked_dep) is not None",
        new="or False",
        intent="Install drift accepts a lock row whose commit differs from a full-SHA manifest pin.",
    ),
    MutationCase(
        guard_id="transport-platform-revision-pin-outcome",
        rule_id="transport-platform-revision-pin-outcome",
        path="src/apm_cli/commands/update.py",
        old="logger.revision_pins_retained(resolution.skips)",
        new="logger.revision_pins_retained(())",
        intent="Update discards resolver-provided retained revision pins.",
    ),
    MutationCase(
        guard_id="transport-platform-rmtree-callback-fallback-attempt",
        rule_id="transport-platform-rmtree-callback-no-follow-chmod",
        path="src/apm_cli/utils/file_ops.py",
        old="os.chmod(path, mode, follow_symlinks=False)",
        new="os.lstat(path)",
        intent="A plain chmod sits in a NotImplementedError handler with no no-follow attempt.",
    ),
    MutationCase(
        guard_id="transport-platform-rmtree-callback-fallback-follow",
        rule_id="transport-platform-rmtree-callback-no-follow-chmod",
        path="src/apm_cli/utils/file_ops.py",
        old="os.chmod(path, mode)\n",
        new="os.chmod(path, mode, follow_symlinks=True)\n",
        intent="The no-follow fallback asks chmod to follow a link.",
    ),
    MutationCase(
        guard_id="transport-platform-rmtree-callback-fallback-nested",
        rule_id="transport-platform-rmtree-callback-no-follow-chmod",
        path="src/apm_cli/utils/file_ops.py",
        old="        os.chmod(path, mode, follow_symlinks=False)\n",
        new=(
            "        try:\n"
            "            os.chmod(path, mode, follow_symlinks=False)\n"
            "        except NotImplementedError:\n"
            "            pass\n"
        ),
        intent="An inner handler consumes the no-follow attempt, so the outer fallback follows.",
    ),
    MutationCase(
        guard_id="transport-platform-rmtree-callback-no-follow-chmod",
        rule_id="transport-platform-rmtree-callback-no-follow-chmod",
        path="src/apm_cli/utils/file_ops.py",
        old="os.chmod(path, mode, follow_symlinks=False)",
        new="os.chmod(path, mode)",
        intent="The rmtree read-only callback changes a mode through a link again.",
    ),
    MutationCase(
        guard_id="transport-platform-self-update-resolution",
        rule_id="transport-platform-self-update-resolution",
        path="src/apm_cli/commands/self_update.py",
        old="resolved_ref = release.tag if release is not None else _INSTALL_SCRIPT_REF",
        new="resolved_ref = _INSTALL_SCRIPT_REF",
        intent="Self-update installer ref stops sharing the resolved release decision.",
    ),
    MutationCase(
        guard_id="transport-platform-sparse-symlink-validation",
        rule_id="transport-platform-sparse-symlink-validation",
        path="src/apm_cli/deps/github_downloader.py",
        old="            return _repair(env)\n",
        new="            return True\n",
        intent="Downloader skips Git-object link materialization in its sparse clone.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/core/host_providers.py",
        old="    if is_ssh_origin(remote_url):",
        new="    if False:",
        intent="The Git credential policy stops fencing origins declared by ssh:// sources.",
    ),
    MutationCase(
        guard_id="transport-platform-tls-trust-injection",
        rule_id="transport-platform-tls-trust-injection",
        path="src/apm_cli/core/tls_trust.py",
        old="if has_explicit_ca_override(environ):",
        new="if False:",
        intent="Additive trust bypasses the explicit replacement authority.",
    ),
    MutationCase(
        guard_id="transport-platform-unix-install-ownership",
        rule_id="transport-platform-unix-install-ownership",
        path="install.sh",
        old="\napm_require_owned_bundle\n",
        new="\n:\n",
        intent="Unix installation skips bundle ownership preflight before destructive replacement.",
    ),
    MutationCase(
        guard_id="transport-platform-unmasked-output-owner",
        rule_id="transport-platform-unmasked-output-owner",
        path="src/apm_cli/core/json_envelope.py",
        old="    click.echo(text)\n",
        new="    os.write(1, text.encode())\n",
        intent="The JSON document writes fd 1 directly, around the output sink owner.",
    ),
    MutationCase(
        guard_id="transport-platform-url-authority-owner",
        rule_id="transport-platform-url-authority-owner",
        path="src/apm_cli/utils/github_host.py",
        old="    netloc = url_authority(host, port)\n    # Keep the .git suffix",
        new='    netloc = f"{host}:{port}" if port else host\n    # Keep the .git suffix',
        intent="The HTTPS clone URL formats host:port itself and drops IPv6 brackets.",
    ),
    MutationCase(
        guard_id="transport-platform-url-builder-credential-free",
        rule_id="transport-platform-url-builder-credential-free",
        path="src/apm_cli/utils/github_host.py",
        old="def build_ssh_url(\n    host: str,",
        new="def build_ssh_url(\n    host: str,\n    token: str,",
        intent="A clone URL builder regrows a credential parameter.",
    ),
    MutationCase(
        guard_id="transport-platform-url-path-security",
        rule_id="transport-platform-url-path-security",
        path="src/apm_cli/marketplace/yml_schema.py",
        old='decode_url_path_segments(parsed.path, context="sourceBase")',
        new="parsed.path  # dropped decode_url_path_segments",
        intent="sourceBase parsing skips containment-checked URL path decoding.",
    ),
    MutationCase(
        guard_id="transport-platform-userinfo-redaction-owner",
        rule_id="transport-platform-userinfo-redaction-owner",
        path="src/apm_cli/core/plugin_manifest.py",
        old="    scrubbed = mask_text_userinfo(text, _REDACTED)",
        new='    scrubbed = re.sub(r"(://)[^/@\\s]+@", rf"\\1{_REDACTED}@", text)',
        intent="The .mcp.json value scrubber regrows its own first-'@' user-info regex.",
    ),
    MutationCase(
        guard_id="transport-platform-windows-stable-path",
        rule_id="transport-platform-windows-stable-path",
        path="install.ps1",
        old='$currentExe = Join-Path $currentDir "apm.exe"',
        new='$currentExe = Join-Path $currentDir "apm_tool.exe"',
        intent="Windows installer drifts off the stable current/apm.exe executable path.",
    ),
)

CASE_IDS: tuple[str, ...] = tuple(case.guard_id for case in MUTATIONS)

# Multiple routing edges extend existing owners; they do not allocate competing
# registry guards. Execute these through the same source-override mutation seam.
USER_ROOT_ROUTING_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="transport-platform-url-path-security",
        rule_id="transport-platform-url-path-security",
        path="src/apm_cli/install/verdict_inputs.py",
        old="    if has_symlink_component(root, root / parent):\n",
        new="    if os.path.islink(root / parent):\n",
        intent="The no-op verdict judges a linked deployed parent itself, not through path_security (#5438).",
    ),
    MutationCase(
        guard_id="transport-platform-url-path-security",
        rule_id="transport-platform-url-path-security",
        path="src/apm_cli/install/local_bundle_hook_cwd.py",
        old="        ensure_path_within(spelled, root)\n",
        new="        Path(os.path.realpath(spelled)).relative_to(root)\n",
        intent="The hook cwd in-use check computes link containment itself, not through path_security (#5310).",
    ),
    MutationCase(
        guard_id="transport-platform-url-path-security",
        rule_id="transport-platform-url-path-security",
        path="src/apm_cli/commands/deps/cli.py",
        old="    if is_link(str(apm_modules_path)):\n",
        new="    if apm_modules_path.is_symlink():\n",
        intent="apm deps clean judges a linked apm_modules with is_symlink, missing a junction (#7889).",
    ),
    MutationCase(
        guard_id="transport-platform-url-path-security",
        rule_id="transport-platform-url-path-security",
        path="src/apm_cli/utils/file_ops.py",
        old="        return is_link_stat(os.lstat(path))\n",
        new="        return os.path.islink(path)\n",
        intent="file_ops.is_link classifies a link itself, not through path_security.is_link_stat (#7889).",
    ),
    MutationCase(
        guard_id="transport-platform-url-path-security",
        rule_id="transport-platform-url-path-security",
        path="src/apm_cli/install/local_bundle_hook_trust.py",
        old="            ) or runs_through_cwd(document, project_root, scripts):\n",
        new=(
            "            ) or runs_through_cwd(document, project_root, scripts) or not Path(\n"
            "                os.path.realpath(path)\n"
            "            ).is_relative_to(project_root):\n"
        ),
        intent="The bundle in-use check adds an inline realpath containment beside the cwd owner (#5310).",
    ),
    MutationCase(
        guard_id="install-deployment-claude-agents-md-routing",
        rule_id="install-deployment-claude-agents-md-routing",
        path="src/apm_cli/integration/instruction_integrator.py",
        old="blocker = claude_agents_md_blocker(live_root, cache=self._routing_cache)",
        new="blocker = None",
        intent="Install routes Claude instructions to AGENTS.md past a hand-authored CLAUDE.md.",
    ),
    MutationCase(
        guard_id="contracts-tooling-root-context-write-eligibility",
        rule_id="contracts-tooling-root-context-write-eligibility",
        path="src/apm_cli/compilation/user_root_context.py",
        old="dry_run=dry_run or not clean",
        new="dry_run=dry_run",
        intent="User-root cleanup no longer requires explicit clean intent.",
    ),
    MutationCase(
        guard_id="contracts-tooling-root-context-write-eligibility",
        rule_id="contracts-tooling-root-context-write-eligibility",
        path="src/apm_cli/compilation/user_root_context.py",
        old="protected = protected_user_root_status(output_path, existing)",
        new="protected = None",
        intent="User-root overwrite bypasses the canonical protection result.",
    ),
    MutationCase(
        guard_id="contracts-tooling-root-context-write-eligibility",
        rule_id="contracts-tooling-root-context-write-eligibility",
        path="src/apm_cli/compilation/user_root_context.py",
        old="status = clean_redundant_user_root(",
        new="status = _local_clean_redundant_user_root(",
        intent="User-root cleanup bypasses the canonical protection and deletion owner.",
    ),
    MutationCase(
        guard_id="hooks-integrations-native-instruction-projection",
        rule_id="hooks-integrations-native-instruction-projection",
        path="src/apm_cli/compilation/user_root_context.py",
        old="_, coverage_verdict = CompiledOutputWriter().prepare(",
        new="_, coverage_verdict = _local_policy_prepare(",
        intent="Native suppression bypasses the canonical compiled-output policy owner.",
    ),
    MutationCase(
        guard_id="contracts-tooling-root-context-write-eligibility",
        rule_id="contracts-tooling-root-context-write-eligibility",
        path="src/apm_cli/compilation/root_context_protection.py",
        old="if not has_valid_build_id(content):",
        new="if False:",
        intent="Root protection stops verifying the generated content fingerprint.",
    ),
    MutationCase(
        guard_id="contracts-tooling-root-context-write-eligibility",
        rule_id="contracts-tooling-root-context-write-eligibility",
        path="src/apm_cli/compilation/root_context_protection.py",
        old="if existing != expected:",
        new="if False:",
        intent="Cleanup accepts an unchanged root whose instructions are not covered by native rules.",
    ),
    MutationCase(
        guard_id="contracts-tooling-root-context-write-eligibility",
        rule_id="contracts-tooling-root-context-write-eligibility",
        path="src/apm_cli/compilation/root_context_protection.py",
        old='if dry_run:\n        return "would-remove"',
        new='if False:\n        return "would-remove"',
        intent="Cleanup no longer stops deletion for dry-run.",
    ),
    MutationCase(
        guard_id="contracts-tooling-root-context-write-eligibility",
        rule_id="contracts-tooling-root-context-write-eligibility",
        path="src/apm_cli/compilation/build_id.py",
        old="return stabilize_build_id(template) == content",
        new="return True",
        intent="Build ID verification stops routing through the canonical hash stabilizer.",
    ),
    MutationCase(
        guard_id="hooks-integrations-native-instruction-projection",
        rule_id="hooks-integrations-native-instruction-projection",
        path="src/apm_cli/integration/instruction_integrator.py",
        old='return rule_path.read_text(encoding="utf-8") == normalize_crlf_to_lf(expected)',
        new="return rule_path.is_file()",
        intent="Native coverage accepts file existence without comparing rendered content.",
    ),
    MutationCase(
        guard_id="hooks-integrations-native-instruction-projection",
        rule_id="hooks-integrations-native-instruction-projection",
        path="src/apm_cli/integration/instruction_integrator.py",
        old="if has_symlink_component(deploy_root, rule_path):",
        new="if False:",
        intent="Native coverage accepts symlinked rules outside the trusted projection.",
    ),
    MutationCase(
        guard_id="hooks-integrations-native-instruction-projection",
        rule_id="hooks-integrations-native-instruction-projection",
        path="src/apm_cli/compilation/user_root_context.py",
        old="matched = integrator.deployed_rule_matches(",
        new="matched = integrator._local_rule_matches(",
        intent="Global compilation bypasses per-source native delivery verification.",
    ),
    MutationCase(
        guard_id="hooks-integrations-native-instruction-projection",
        rule_id="hooks-integrations-native-instruction-projection",
        path="src/apm_cli/compilation/user_root_context.py",
        old="matched = False",
        new="matched = True",
        intent="Native verification failure discards the compiled fallback.",
    ),
    MutationCase(
        guard_id="hooks-integrations-native-instruction-projection",
        rule_id="hooks-integrations-native-instruction-projection",
        path="src/apm_cli/compilation/user_root_context.py",
        old="if not matched:\n                    target_instructions.append(instruction)",
        new="if matched:\n                    target_instructions.append(instruction)",
        intent="Global compilation removes the uncovered sources instead of retaining their fallback.",
    ),
    MutationCase(
        guard_id="hooks-integrations-native-instruction-projection",
        rule_id="hooks-integrations-native-instruction-projection",
        path="src/apm_cli/compilation/user_root_context.py",
        old='if family == "claude":\n            try:',
        new='if family != "claude":\n            try:',
        intent="Native-rule suppression leaks into non-Claude target families.",
    ),
    MutationCase(
        guard_id="hooks-integrations-native-instruction-projection",
        rule_id="hooks-integrations-native-instruction-projection",
        path="src/apm_cli/integration/instruction_integrator.py",
        old="rendered_rules = self._prepare_rule_plan(",
        new="rendered_rules = self._local_rule_plan(",
        intent="Direct native installation forks the projection used by coverage.",
    ),
    MutationCase(
        guard_id="hooks-integrations-native-instruction-projection",
        rule_id="hooks-integrations-native-instruction-projection",
        path="src/apm_cli/integration/instruction_integrator.py",
        old="skip, adopted = self._check_adopt_or_skip(",
        new="skip, adopted = self._local_collision_check(",
        intent="Rendered rules bypass the shared adopt-or-skip collision owner.",
    ),
    MutationCase(
        guard_id="registry-delegation-scope-manifest-path",
        rule_id="registry_delegation.scope_manifest_path",
        path="src/apm_cli/policy/ci_checks.py",
        old="apm_yml_path = manifest_file(project_root)",
        new='apm_yml_path = project_root / "apm.yml"',
        intent="Policy settings re-derive apm.yml from a root outside the scope owner.",
    ),
    MutationCase(
        guard_id="registry-delegation-scope-manifest-path",
        rule_id="registry_delegation.scope_manifest_path",
        path="src/apm_cli/security/executables.py",
        old="def effective_exec_map_for_project(",
        new=(
            "def project_manifest_path(project_root):\n"
            "    return manifest_file(project_root)\n\n\n"
            "def effective_exec_map_for_project("
        ),
        intent="A root-to-manifest sibling helper returns beside the scope owner.",
    ),
    MutationCase(
        guard_id="registry-delegation-scope-manifest-path",
        rule_id="registry_delegation.scope_manifest_path",
        path="src/apm_cli/commands/update.py",
        old="        manifest_root(get_deploy_root(scope), user_scope=scope is _Scope.USER),\n",
        new="        get_deploy_root(scope),\n",
        intent="User-scope update discovers policy from the deploy root.",
    ),
    MutationCase(
        guard_id="registry-delegation-scope-manifest-path",
        rule_id="registry_delegation.scope_manifest_path",
        path="src/apm_cli/policy/discovery.py",
        old="    if not policy_discovery_uses_git_remote(project_root):\n",
        new="    if False:\n",
        intent="Git-remote policy discovery bypasses the one user-scope decision.",
    ),
    MutationCase(
        guard_id="transport-platform-http-session-construction",
        rule_id="transport-platform-http-session-construction",
        path="src/apm_cli/registry/client.py",
        old="CredentialScopedSession(ambient_credentials=False)",
        new="CredentialScopedSession()",
        intent="The MCP registry client lets requests attach ambient netrc credentials.",
    ),
    MutationCase(
        guard_id="install-deployment-executable-item-admission",
        rule_id="install-deployment-executable-item-admission",
        path="src/apm_cli/commands/approve.py",
        old=(
            "                declaration = native_declaration(declaration, package_dir, "
            "skill_hooks=True)\n"
        ),
        new="                pass\n",
        intent="apm approve no longer sees a native plugin's root mcp.json types (#4042).",
    ),
    MutationCase(
        guard_id="install-deployment-executable-item-admission",
        rule_id="install-deployment-executable-item-admission",
        path="src/apm_cli/install/exec_gate.py",
        old=(
            '        one_off=bool(getattr(ctx, "trust_transitive_mcp", False)),\n'
            "    )\n    if ctx is not None:"
        ),
        new=(
            '        one_off=bool(getattr(ctx, "trust_transitive_mcp", False)),\n'
            '        extra_types=("mcp",),\n    )\n    if ctx is not None:'
        ),
        intent="Install adds native plugin types the approve views cannot see (#4042).",
    ),
    MutationCase(
        guard_id="install-deployment-executable-item-admission",
        rule_id="install-deployment-executable-item-admission",
        path="src/apm_cli/security/trust.py",
        old="    found.update(dict.fromkeys(agent_plugin_exec_types(root)))\n",
        new="",
        intent="The trust owner drops an Agent Plugin's root mcp.json types (#4042).",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/azure_cli.py",
        old="self._az_command = trusted_executable(az_command)",
        new="self._az_command = shutil.which(az_command)",
        intent="The az bearer lookup locates az with shutil.which outside the helper owner.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/install/audit_replay.py",
        old='(get_git_executable(), "-C", str(project_root)',
        new='("git", "-C", str(project_root)',
        intent="The audit tracked-files probe launches a bare git program name.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            '        argv = ["git", *inert_git_args(), *args]\n'
            "        return subprocess.run(\n            argv,"
        ),
        intent="The lock evidence probe launches a bare git name held in a local argv.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        from subprocess import run as launch\n\n"
            '        return launch(\n            ["git", *inert_git_args(), *args],'
        ),
        intent="The lock evidence probe launches a bare git name through an aliased import.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/codex_plugins/client.py",
        old='                [executable, "--version"],',
        new='                [executable, "--version"],\n                executable="codex",',
        intent="The codex version probe overrides its resolved path with a literal executable.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/azure_cli.py",
        old="            self._az_command = trusted_executable(az_command)",
        new="            from shutil import which as find\n\n            self._az_command = find(az_command)",
        intent="The az bearer lookup calls shutil.which through a from-import alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/azure_cli.py",
        old="            self._az_command = trusted_executable(az_command)",
        new="            import shutil as sh\n\n            self._az_command = sh.which(az_command)",
        intent="The az bearer lookup calls shutil.which through a module alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/install/audit_replay.py",
        old='        completed = subprocess.run(\n            (get_git_executable(), "-C"',
        new='        completed = subprocess.run(\n            args=("git", "-C"',
        intent="The audit tracked-files probe passes a bare git name as the args keyword.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        argv: list[str] = ["git", *inert_git_args(), *args]\n        return subprocess.run(\n            argv,',
        intent="The lock evidence probe holds a bare git name in an annotated local argv.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        import functools\n\n        return functools.partial(subprocess.run, executable="git")(\n            [get_git_executable(), *inert_git_args(), *args],',
        intent="The lock evidence probe launches through functools.partial with a literal executable.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        from asyncio import create_subprocess_exec as spawn\n\n        spawn("git")\n        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],',
        intent="The lock evidence probe launches git through a from-imported asyncio alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        import asyncio as aio\n\n        aio.create_subprocess_exec("git")\n        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],',
        intent="The lock evidence probe launches git through an aliased asyncio module.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        import functools\n\n        return functools.partial(subprocess.run, ["git", *inert_git_args()])(\n            [get_git_executable(), *inert_git_args(), *args],',
        intent="The lock evidence probe binds a bare git argv into functools.partial.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        import functools\n\n        return functools.partial(subprocess.run, args=["git", *inert_git_args()])(\n            [get_git_executable(), *inert_git_args(), *args],',
        intent="The lock evidence probe binds a bare git argv as the args keyword of functools.partial.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        launcher = subprocess.run\n        return launcher(\n            ["git", *inert_git_args(), *args],',
        intent="The lock evidence probe launches a bare git name through a local launcher alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        import functools\n\n        functools.partialmethod(subprocess.run, ["git"])\n        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],',
        intent="The lock evidence probe binds a bare git argv into functools.partialmethod.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        import asyncio\n\n        asyncio.create_subprocess_shell("git status")\n        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],',
        intent="The lock evidence probe launches git through asyncio.create_subprocess_shell.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        from asyncio import subprocess as aio_sp\n\n        aio_sp.create_subprocess_exec("git")\n        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],',
        intent="The lock evidence probe launches git through a from-imported asyncio.subprocess alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        import asyncio.subprocess as aio_sp\n\n        aio_sp.create_subprocess_exec("git")\n        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],',
        intent="The lock evidence probe launches git through an aliased asyncio.subprocess module.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        import asyncio.subprocess\n\n        asyncio.subprocess.create_subprocess_exec("git")\n        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],',
        intent="The lock evidence probe launches git through the asyncio.subprocess attribute chain.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        launcher: object = subprocess.run\n        return launcher(\n            ["git", *inert_git_args(), *args],',
        intent="The lock evidence probe launches a bare git name through an annotated launcher alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        git.run = subprocess.run\n        return git.run(\n            ["git", *inert_git_args(), *args],',
        intent="The lock evidence probe launches a bare git name through an attribute launcher alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        second = first\n        first = subprocess.run\n        return second(\n            ["git", *inert_git_args(), *args],',
        intent="The lock evidence probe launches a bare git name through a chained launcher alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        import asyncio as aio\n\n        aio.subprocess.create_subprocess_exec("git")\n'
        "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        intent="The lock evidence probe launches git through the subprocess chain of an aliased asyncio.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        from functools import partial as bind\n\n        bind(subprocess.run, ["git"])\n'
        "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        intent="The lock evidence probe binds a bare git argv through an aliased functools.partial.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        from functools import partialmethod as bind_method\n\n        bind_method(subprocess.run, ["git"])\n'
        "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        intent="The lock evidence probe binds a bare git argv through an aliased functools.partialmethod.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        launch = os.spawnv\n        launch(os.P_WAIT, "git", ["git"])\n'
        "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        intent="The lock evidence probe spawns a bare git name through an os.spawnv alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new='        probe.spawn = subprocess.run\n        probe.spawn(["git"])\n'
        "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        intent="The lock evidence probe launches a bare git name through a run alias spelled spawn.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/cache/paths.py",
        old="    return cache_root / GIT_DB_BUCKET",
        new='    launch = os.execv\n    launch("git", ["git"])\n    return cache_root / GIT_DB_BUCKET',
        intent="The cache path helper execs a bare git name through an os.execv alias in an os-only file.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        def _forward(argv, executable=None):\n"
            "            return subprocess.run(argv, executable=executable)\n\n"
            '        _forward([get_git_executable()], executable="git")\n'
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe passes a literal executable through a same-module wrapper.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        def _forward(argv, **options):\n"
            "            return subprocess.run(argv, **options)\n\n"
            '        _forward([get_git_executable()], executable="git")\n'
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe passes a literal executable through a wrapper's keyword arguments.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        from apm_cli.utils.tools import run_tool\n\n"
            '        run_tool([get_git_executable()], executable="git")\n'
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe passes a literal executable to a wrapper from another module.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        launcher = subprocess.run\n\n"
            "        def _call():\n"
            "            [launcher for launcher in ()]\n"
            '            return launcher(["git"])\n\n'
            "        _call()\n"
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe launches git through an alias a comprehension variable does not shadow.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        def _init():\n"
            "            global launch\n"
            "            launch = subprocess.run\n\n"
            '        launch(["git"])\n'
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe launches git through a launcher alias assigned under a global declaration.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        launch = None\n\n"
            "        def _init():\n"
            "            nonlocal launch\n"
            "            launch = subprocess.run\n\n"
            '        launch(["git"])\n'
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe launches git through a launcher alias assigned under a nonlocal declaration.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        launch = os.spawnv\n"
            "        launch = subprocess.run\n"
            '        launch(["git"])\n'
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe launches git through an alias reassigned to a different launcher.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="from apm_cli.core.deployment_state import LocatorKind\n",
        new=(
            "from apm_cli.core.deployment_state import LocatorKind\n\n"
            "import subprocess\n\n"
            "run = subprocess.run\n\n\n"
            "def _outer():\n"
            "    run = str\n\n"
            "    def _inner():\n"
            "        global run\n"
            '        return run(["git"])\n\n'
            "    return _inner\n"
        ),
        intent="The lock evidence module launches git through a global declaration past an enclosing rebinding.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        launch = subprocess.run\n\n"
            "        def _middle():\n"
            "            def _inner():\n"
            "                nonlocal launch\n"
            '                return launch(["git"])\n\n'
            "            return _inner\n\n"
            "        _middle()\n"
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe launches git through a nonlocal declaration two functions deep.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        from subprocess import run as launcher\n\n"
            '        def _probe(launcher=launcher(["git"])):\n'
            "            return launcher\n\n"
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe launches git in a parameter default named like the launcher alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        from subprocess import run as launcher\n\n"
            "        def _probe():\n"
            "            identity = lambda launcher: launcher\n"
            '            return launcher(["git"]), identity\n\n'
            "        _probe()\n"
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe launches git past a lambda parameter named like the launcher alias.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        class _Base:\n"
            "            def __init__(self):\n"
            "                self.run = subprocess.run\n\n"
            "        class _Child(_Base):\n"
            "            def probe(self):\n"
            '                return self.run(["git"])\n\n'
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe launches git through an attribute alias a subclass inherits.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        from subprocess import run as launcher\n\n"
            '        def _probe(launcher=launcher(["git"])):\n'
            "            launcher = None\n"
            "            return launcher\n\n"
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe launches git in a definition header its body rebinds.",
    ),
    MutationCase(
        guard_id="transport-platform-external-executable-owner",
        rule_id="transport-platform-external-executable-owner",
        path="src/apm_cli/core/legacy_lock_evidence.py",
        old="        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],",
        new=(
            "        class _Runner:\n"
            "            def __init__(self):\n"
            "                self.run = subprocess.run\n\n"
            "        class _Labels:\n"
            "            def __init__(self):\n"
            "                self.run = lambda labels: labels\n\n"
            "            def names(self):\n"
            '                return self.run(["git"])\n\n'
            "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
        ),
        intent="The lock evidence probe calls an attribute spelled like a launcher alias in another class.",
    ),
    MutationCase(
        guard_id="install-deployment-gate-retirement",
        rule_id="install-deployment-gate-retirement",
        path="src/apm_cli/commands/uninstall/engine.py",
        old="    for line in retired_kinds_warnings(hooks, skip=denied):\n        logger.warning(line)\n",
        new="    for line in sorted(hooks):\n        logger.warning(line)\n",
        intent="Uninstall bypasses the kinds owner when it warns about retired kinds (#4816).",
    ),
    MutationCase(
        guard_id="install-deployment-gate-retirement",
        rule_id="install-deployment-gate-retirement",
        path="src/apm_cli/commands/uninstall/engine.py",
        old="        logger.warning(line)\n",
        new=(
            "        logger.warning(line)\n"
            '    logger.warning(f"{key} hooks are no longer allowed; removing them")\n'
        ),
        intent="Uninstall adds a hard-coded hooks label beside the owner's warning (#4816).",
    ),
    MutationCase(
        guard_id="install-deployment-gate-retirement",
        rule_id="install-deployment-gate-retirement",
        path="src/apm_cli/commands/uninstall/engine.py",
        old="        logger.warning(line)\n",
        new=(
            "        logger.warning(line)\n"
            '    logger.warning("p-mixed hooks are no longer "\n'
            '                   "allowed; removing them")\n'
        ),
        intent="Uninstall splits a hard-coded kinds warning across adjacent literals (#4816).",
    ),
    MutationCase(
        guard_id="install-deployment-gate-retirement",
        rule_id="install-deployment-gate-retirement",
        path="src/apm_cli/security/exec_kinds.py",
        old='f"{key} {exec_kinds_phrase(kinds)} are no longer allowed',
        new='f"{key} hooks are no longer allowed',
        intent="The retirement warning hard-codes 'hooks' instead of install's kind labels.",
    ),
    MutationCase(
        guard_id="install-deployment-gate-retirement",
        rule_id="install-deployment-gate-retirement",
        path="src/apm_cli/install/plan_admission.py",
        old="    return rebuild_retired_kinds(deployed, retired, dep.deployed_files)\n",
        new="    return tuple(sorted(retired))\n",
        intent="Retired kinds skip the deployment-evidence filter and name undeployed canvas.",
    ),
    MutationCase(
        guard_id="install-deployment-gate-retirement",
        rule_id="install-deployment-gate-retirement",
        path="src/apm_cli/commands/uninstall/recorded_targets.py",
        old=(
            "            plan = uninstall_mcp_plan(\n"
            "                deploy_root, manifest_path, lockfile, removed_keys, user_scope=user_scope\n"
            "            )\n"
            "            stale = plan.stale if plan is not None else frozenset()\n"
        ),
        new=(
            "            from apm_cli.models.apm_package import APMPackage\n\n"
            "            stale = MCPIntegrator.get_server_names(\n"
            "                APMPackage.from_apm_yml(manifest_path).get_mcp_dependencies()\n"
            "            )\n"
        ),
        intent="The uninstall preflight derives its own MCP set beside cleanup's plan (#5602).",
    ),
    MutationCase(
        guard_id="install-deployment-deploy-write-seam",
        rule_id="install-deployment-deploy-write-seam",
        path="src/apm_cli/install/transaction.py",
        old="self._seal_deploy_write, journal=token)",
        new="self._seal_deploy_write, journal=None)",
        intent="The install transaction listens at the write seam without its journal token.",
    ),
    MutationCase(
        guard_id="install-deployment-deploy-write-seam",
        rule_id="install-deployment-deploy-write-seam",
        path="src/apm_cli/integration/write_seam.py",
        old=("    if not walked_at_publish:\n        _refuse_foreign_link(path)\n"),
        new=("    if not walked_at_publish:\n        pass\n"),
        intent="A -g seam write stops refusing a link another user owns (#5578, R193).",
    ),
    MutationCase(
        guard_id="install-deployment-deploy-write-seam",
        rule_id="install-deployment-deploy-write-seam",
        path="src/apm_cli/compilation/output_writer.py",
        old="            refuse_foreign_user_link(path.parent)\n",
        new="",
        intent="compile -g creates an output directory behind a foreign link (AUD G2).",
    ),
    MutationCase(
        guard_id="install-deployment-deploy-write-seam",
        rule_id="install-deployment-deploy-write-seam",
        path="src/apm_cli/compilation/user_root_context.py",
        old="    refuse_foreign_user_link(output_path)\n",
        new="",
        intent="compile -g writes a root context behind a foreign link above the root (G2).",
    ),
    MutationCase(
        guard_id="install-deployment-deploy-write-seam",
        rule_id="install-deployment-deploy-write-seam",
        path="src/apm_cli/integration/targets.py",
        old="            write_seam.mkdir(directory)\n",
        new="            directory.mkdir()\n",
        intent="install -g creates a target root behind a foreign link (AUD G1).",
    ),
    MutationCase(
        guard_id="install-deployment-deploy-write-seam",
        rule_id="install-deployment-deploy-write-seam",
        path="src/apm_cli/utils/atomic_io.py",
        old="        refuse_foreign_user_link(path.parent)\n",
        new="        pass\n",
        intent="An atomic -g publish stops walking HOME to the file right before it writes.",
    ),
    MutationCase(
        guard_id="transport-platform-url-path-security",
        rule_id="transport-platform-url-path-security",
        path="src/apm_cli/utils/git_env.py",
        old="    return root is not None and filesystem_containment(path, root) is not False",
        new="    return os.path.samefile(path, root) or filesystem_containment(path, root) is not False",
        intent="Helper exclusion computes containment itself beside the path_security owner.",
    ),
    MutationCase(
        guard_id="transport-platform-url-path-security",
        rule_id="transport-platform-url-path-security",
        path="src/apm_cli/utils/path_security.py",
        old="def filesystem_containment(path: Path, root: Path) -> bool | None:",
        new="def _filesystem_containment(path: Path, root: Path) -> bool | None:",
        intent="The path_security owner stops defining filesystem-aware containment.",
    ),
    MutationCase(
        guard_id="transport-platform-url-path-security",
        rule_id="transport-platform-url-path-security",
        path="src/apm_cli/utils/path_security.py",
        old="    return user_owned_link(Path(text))",
        new="    return True",
        intent="A -g command follows any link under a harness root without the owner check (R117).",
    ),
    MutationCase(
        guard_id="transport-platform-url-path-security",
        rule_id="transport-platform-url-path-security",
        path="src/apm_cli/integration/hook_ownership.py",
        old="    if owned_link_target(json_path) is None:\n        # Another user's",
        new="    if False:\n        # Another user's",
        intent="Hook cleanup resolves a config link another user owns (R117).",
    ),
    MutationCase(
        guard_id="install-deployment-local-bundle-hook-trust",
        rule_id="install-deployment-local-bundle-hook-trust",
        path="src/apm_cli/install/services.py",
        old="        record_bundle_canvas(\n            project_root, targets",
        new="        write_canvas_record(\n            project_root, targets",
        intent="A local-bundle install records its canvas through another call than the owner.",
    ),
    MutationCase(
        guard_id="install-deployment-mcp-removal-ownership",
        rule_id="install-deployment-mcp-removal-ownership",
        path="src/apm_cli/integration/mcp_install_support.py",
        old="            verify=migration_owner_check(\n",
        new="            _unproven=migration_owner_check(\n",
        intent="The IntelliJ legacy migration moves obsolete copies without the ownership proof (#4792).",
    ),
    MutationCase(
        guard_id="install-deployment-mcp-removal-ownership",
        rule_id="install-deployment-mcp-removal-ownership",
        path="src/apm_cli/integration/mcp_integrator_install.py",
        old="        migrated = client.migrate_legacy_managed_servers(verified_names)\n",
        new="        migrated = client.migrate_legacy_managed_servers(owned_names)\n",
        intent="The Codex legacy migration drops its verified-names gate (#4792).",
    ),
    MutationCase(
        guard_id="registry-delegation-json-error-source-free",
        rule_id="registry_delegation.json_error_source_free",
        path="src/apm_cli/commands/_update_json.py",
        old="observer.refusal = (UPDATE_FAILED, source_free_message(_FAILED, exc))",
        new="observer.refusal = (UPDATE_FAILED, exc.format_message())",
        intent="An apm update --format json refusal repeats a Click message that may quote lockfile values.",
    ),
    MutationCase(
        guard_id="registry-delegation-json-error-source-free",
        rule_id="registry_delegation.json_error_source_free",
        path="src/apm_cli/commands/_update_json.py",
        old="        message = source_free_message(_FAILED, exc)\n",
        new="        message = str(exc)\n",
        intent="An apm update --format json failure launders exception text through a local.",
    ),
    MutationCase(
        guard_id="registry-delegation-json-error-source-free",
        rule_id="registry_delegation.json_error_source_free",
        path="src/apm_cli/commands/_update_json.py",
        old='        print(f"[x] {message}", file=sys.stderr)\n',
        new="        exc.show(file=sys.stdout)\n",
        intent="An apm update --format json failure prints the raw exception to stdout through click.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-env-prompt-owner",
        rule_id="mutation_writes.mcp_env_prompt_owner",
        path="src/apm_cli/install/deployment_plan.py",
        old="        bin_approved, trust_bin, non_interactive=not stdout_is_interactive()\n",
        new="        bin_approved, trust_bin, non_interactive=not sys.stdout.isatty()\n",
        intent="Bin admission reads stdout's TTY itself instead of the owner's pinned verdict.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-env-prompt-owner",
        rule_id="mutation_writes.mcp_env_prompt_owner",
        path="src/apm_cli/registry/client.py",
        old="def redact_mcp_registry_url(url: str) -> str:\n",
        new=(
            "def _ask_registry_token() -> str:\n"
            "    from ..utils import interactive\n\n"
            '    return interactive.prompt("Registry token")\n\n\n'
            "def redact_mcp_registry_url(url: str) -> str:\n"
        ),
        intent="An unlisted registry module prompts through interactive.prompt, past the owner.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-legacy-skill-membership",
        rule_id="marketplace-integrations-legacy-skill-membership",
        path="src/apm_cli/deps/plugin_parser.py",
        old="    for skill in _skill_members(skill_dirs, declared=declared_skills):\n",
        new="    for skill in [d for d in skill_dirs if not _holds_skill_dirs(d)]:\n",
        intent="Install's skill mapping re-derives membership instead of the one helper.",
    ),
    MutationCase(
        guard_id="marketplace-integrations-legacy-skill-membership",
        rule_id="marketplace-integrations-legacy-skill-membership",
        path="src/apm_cli/security/trust.py",
        old="for skill in plugin_skill_dirs(root, manifest)\n",
        new='for skill in (root / "skills").iterdir()\n',
        intent="The native trust classifier scans skills/ itself instead of the parser owner.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-env-prompt-owner",
        rule_id="mutation_writes.mcp_env_prompt_owner",
        path="src/apm_cli/adapters/client/codex.py",
        old='        default_github_env = {"GITHUB_TOOLSETS": "context", "GITHUB_DYNAMIC_TOOLSETS": "1"}\n',
        new=(
            "        from apm_cli.utils import interactive\n\n"
            '        default_github_env = {"GITHUB_TOOLSETS": interactive.prompt("GITHUB_TOOLSETS")}\n'
        ),
        intent="An unlisted adapter asks through interactive.prompt without the prompt owner's gate.",
    ),
    MutationCase(
        guard_id="hooks-integrations-mcp-env-prompt-owner",
        rule_id="mutation_writes.mcp_env_prompt_owner",
        path="src/apm_cli/install/trust_question.py",
        old="    return trust_prompt_allowed()\n",
        new="    import sys\n\n    return sys.stdin.isatty()\n",
        intent="The install trust question reads stdin's TTY itself instead of trust_prompt_allowed.",
    ),
    MutationCase(
        guard_id="transport-platform-userinfo-redaction-owner",
        rule_id="transport-platform-userinfo-redaction-owner",
        path="src/apm_cli/core/plugin_manifest.py",
        old="    scrubbed = mask_text_userinfo(text, _REDACTED)",
        new=(
            '    replacement = r"\\1***@"\n'
            '    scrubbed = re.sub(r"(://)[^/@\\s]+@", replacement, text)'
        ),
        intent="A user-info regex writes its mask through a name bound to the replacement.",
    ),
    MutationCase(
        guard_id="transport-platform-userinfo-redaction-owner",
        rule_id="transport-platform-userinfo-redaction-owner",
        path="src/apm_cli/core/plugin_manifest.py",
        old="    scrubbed = mask_text_userinfo(text, _REDACTED)",
        new=('    from re import sub\n\n    scrubbed = sub(r"(://)[^/@\\s]+@", r"\\1***@", text)'),
        intent="A user-info regex runs through a bare sub imported from re.",
    ),
    MutationCase(
        guard_id="contracts-tooling-update-plan-recorded-ref",
        rule_id="contracts-tooling-update-plan-recorded-ref",
        path="src/apm_cli/install/plan.py",
        old='        and getattr(dep, "reference", None) is None\n',
        new="",
        intent="The update plan keeps the resolver's branch for an unpinned dependency.",
    ),
    MutationCase(
        guard_id="contracts-tooling-update-plan-recorded-ref",
        rule_id="contracts-tooling-update-plan-recorded-ref",
        path="src/apm_cli/install/plan.py",
        old="    if old_index is None:\n        named = frozenset(old_names)\n",
        new="    if old_index is None:\n        package_primitive_index(Path(), '')\n"
        "        named = frozenset(old_names)\n",
        intent="The pure plan module walks a package tree itself instead of plan_inputs (#6331).",
    ),
    MutationCase(
        guard_id="install-deployment-provenance-state",
        rule_id="install-deployment-provenance-state",
        path="src/apm_cli/install/skill_path_migration.py",
        old="    plans = _release_declared_sources(plans, project_root, user_scope, result)\n",
        new="",
        intent="The migration deletion owner stops keeping declared local sources (#6553).",
    ),
    MutationCase(
        guard_id="registry-delegation-apm-home-resolution",
        rule_id="registry_delegation.apm_home_resolution",
        path="src/apm_cli/install/local_edits.py",
        old="user_scope = is_user_workspace(lockfile.parent)",
        new="user_scope = lockfile.parent.resolve() == get_apm_home().resolve()",
        intent=(
            "The frozen restore tip decides user scope with its own resolved-path comparison, "
            "not core/scope.is_user_workspace (#6713)."
        ),
    ),
)

# The team-inference guard also owns the single target split (#5955): its
# matrix case kills the pure-owner (no I/O) condition, this one the split call site.
TEAM_SPLIT_SEAM_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="install-deployment-team-inference",
        rule_id="install-deployment-team-inference",
        path="src/apm_cli/install/team_lock.py",
        old="    split = team_split(ctx)\n",
        new="    split = split_declared_targets(None, ctx.target_override)\n",
        intent="The lockfile seam splits targets again, so it can disagree with personal routing.",
    ),
)

# init --discover --apply's lockfile edges (#6550) extend the write-authority and
# onboarding guards; like the routing edges they allocate no competing guard.
INIT_PIN_EDGE_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="contracts-tooling-lockfile-write-authority",
        rule_id="contracts-tooling-lockfile-write-authority",
        path="src/apm_cli/adopt/materialize.py",
        old="return lockfile_writer(LockfileWriter.INIT)(_record)(report, root, manifest)",
        new="return _record(report, root, manifest)",
        intent="apm init --discover --apply writes the lockfile without its INIT writer scope.",
    ),
    MutationCase(
        guard_id="contracts-tooling-lockfile-write-authority",
        rule_id="contracts-tooling-lockfile-write-authority",
        path="src/apm_cli/adopt/materialize.py",
        old='    current["applied"] = write_manifest(',
        new='    flush_lockfile_writes()\n    current["applied"] = write_manifest(',
        intent="apm init commits the lockfile early from a function that is not a flush site.",
    ),
    MutationCase(
        guard_id="onboarding-metadata-only",
        rule_id="onboarding-metadata-only",
        path="src/apm_cli/adopt/lock_pin.py",
        old="return pin_local_skills(path, references, manifest, source=source)",
        new="return LockFile().write(path, pending_manifest=manifest)",
        intent="Onboarding writes the lockfile itself instead of handing pins to its owner.",
    ),
)

# Audit's replacing --policy (#7192) extends the explicit-source guard; its two hook
# points allocate no competing guard.
REPLACING_POLICY_EDGE_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="install-deployment-explicit-policy-source-owner",
        rule_id="install-deployment-explicit-policy-source-owner",
        path="src/apm_cli/policy/discovery.py",
        old="@with_replacing_selection\n@memoized_per_invocation",
        new="@memoized_per_invocation",
        intent="Audit's trust readers stop seeing its --policy and discover the org policy again.",
    ),
    MutationCase(
        guard_id="install-deployment-explicit-policy-source-owner",
        rule_id="install-deployment-explicit-policy-source-owner",
        path="src/apm_cli/commands/audit.py",
        old="with _json_error_envelope(output_format), replacing_policy_scope(policy_source):",
        new="with _json_error_envelope(output_format):",
        intent="apm audit --ci --policy no longer binds its source for the whole command.",
    ),
)

# The local bundle preflight must refuse through both server name owners (#7232);
# these edges extend that guard and allocate no competing one.
BUNDLE_SERVER_NAME_EDGE_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="install-deployment-bundle-server-name-owner",
        rule_id="install-deployment-bundle-server-name-owner",
        path="src/apm_cli/install/local_bundle_handler.py",
        old="    refuse_mcp_owner_conflicts(lockfile, names, bundle_mcp_owner_token(owner))\n",
        new="",
        intent="The bundle preflight skips the MCP server name owner, so the refusal comes after deploy.",
    ),
    MutationCase(
        guard_id="install-deployment-bundle-server-name-owner",
        rule_id="install-deployment-bundle-server-name-owner",
        path="src/apm_cli/install/local_bundle_handler.py",
        old="    refuse_bundle_lsp_owner_conflicts(lockfile, lsp_deps, owner)\n",
        new="",
        intent="The bundle preflight skips the LSP server name owner, so the refusal comes after deploy.",
    ),
)

# The policy origin owner (#7236) keeps the remote's port in every policy ref; these
# edges extend the remote-origin guard and allocate no competing one.
POLICY_ORIGIN_EDGE_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/models/dependency/reference.py",
        old="            note_ssh_origin(host, port)  # nothing HTTPS is sent there with access (#7253)\n",
        new="",
        intent="An ssh:// dependency's port is no longer noted as an SSH origin.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/deps/transport_selection.py",
        old="        return _fence_ssh_port(dep_ref, plan)\n",
        new="        return plan\n",
        intent="The transport plan stops marking HTTPS attempts on an ssh:// port anonymous.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/core/auth_chain.py",
        old="    isolate_home(env)\n    return env\n",
        new="    return env\n",
        intent="The anonymous Git environment keeps the user's home directory files.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/install/validation.py",
        old="probe_env = attempt_git_env(auth_resolver, attempt, attempt_ctx, policy_url)",
        new="probe_env = auth_resolver.git_env_for_remote(attempt_ctx, policy_url)",
        intent="Package validation probes a marked attempt with the host's configured access.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/deps/clone_engine.py",
        old="                return anonymous_git_env(host.auth_resolver, None)\n",
        new="                return host._build_noninteractive_git_env()\n",
        intent="The clone runs a marked attempt with the downloader's own environment.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/deps/clone_engine.py",
        old="            if attempt.anonymous is True:\n",
        new="            if attempt.anonymous is True and False:\n",
        intent="The clone keeps the anonymous branch but never takes it.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/deps/clone_engine.py",
        old="            if attempt.anonymous is True:\n                from ..core.auth_chain",
        new=(
            "            if attempt.use_token and dep_auth_ctx is not None:\n"
            "                return host.auth_resolver.git_env_for_remote(dep_auth_ctx, attempt_url)\n"
            "            if attempt.anonymous is True:\n                from ..core.auth_chain"
        ),
        intent="The clone builds the host's access env before it checks the anonymous mark.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/deps/clone_engine.py",
        old="                    and attempt.anonymous is not True\n",
        new="                    and not ssh_derived_https_port(dep_ref)\n",
        intent="The Azure DevOps clone gates the auth chain on a narrower predicate than the plan.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/deps/github_downloader_validation.py",
        old="    if is_ado and not anonymous_https:\n",
        new="    if is_ado:\n",
        intent="Azure DevOps validation of an ssh:// port probes HTTPS with the host's access.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/core/auth_chain.py",
        old="    resolver._inherit_ambient_github_tls(env)\n",
        new="",
        intent="The anonymous Git environment drops the user's TLS trust configuration.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/deps/lockfile.py",
        old=(
            "            transport_unknown=self.port not in (None, 443)"
            ' and self.source in (None, "git"),\n'
        ),
        new="",
        intent="A lock row on a port no manifest declares replays with the host's access.",
    ),
    MutationCase(
        guard_id="transport-platform-https-api-port",
        rule_id="transport-platform-https-api-port",
        path="src/apm_cli/deps/download_strategies.py",
        old="            host,\n            dep_ref.https_port,\n        )\n\n        resolver = self._host.auth_resolver",
        new="            host,\n            dep_ref.port,\n        )\n\n        resolver = self._host.auth_resolver",
        intent="An Azure DevOps virtual file from an ssh:// remote is read on its SSH port.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-remote-origin-owner",
        rule_id="install-deployment-policy-remote-origin-owner",
        path="src/apm_cli/policy/discovery.py",
        old='normalized_ref = f"{github_policy_origin(leaf_host, leaf_port)}/{parent_ref}"',
        new='normalized_ref = f"{leaf_host}/{parent_ref}"',
        intent="An extends parent of a ported policy is read on the host's default port.",
    ),
    MutationCase(
        guard_id="install-deployment-policy-remote-origin-owner",
        rule_id="install-deployment-policy-remote-origin-owner",
        path="src/apm_cli/policy/_cached_candidates.py",
        old="    return github_policy_refs(org, host, candidates)",
        new='    return [f"{host}/{org}/{repo}" for repo in candidates]',
        intent="The cached policy candidates build their own refs beside the origin owner.",
    ),
)

# Requests sent to an origin an ssh:// source declared go anonymously at send time,
# and the GitLab REST read uses the HTTPS origin (#7269); these edges extend the
# existing guards and allocate no competing one.
SSH_ORIGIN_SEND_EDGE_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/utils/http_credentials.py",
        old='        kept = _anonymous_for_ssh_origin(request.url or "", request.headers)\n',
        new="        kept = None\n",
        intent="A scoped session sends its headers to an origin an ssh:// source declared.",
    ),
    MutationCase(
        guard_id="transport-platform-https-api-port",
        rule_id="transport-platform-https-api-port",
        path="src/apm_cli/deps/download_strategies.py",
        old="            host, port=dep_ref.https_port, host_type=dep_ref.host_type\n",
        new="            host, port=dep_ref.port, host_type=dep_ref.host_type\n",
        intent="The GitLab REST read of an ssh:// dependency goes to its SSH port.",
    ),
    MutationCase(
        guard_id="transport-platform-git-cache-identity",
        rule_id="transport-platform-git-cache-identity",
        path="src/apm_cli/deps/tiered_ref_resolver.py",
        old="        recorded, sha = self._git_cache.read_resolved_ref(remote, ref)\n",
        new="        recorded, sha = self._git_cache.read_resolved_ref(dep_ref.to_github_url(), ref)\n",
        intent="Tiered ref lookups read a cache key the cache writer never fills.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/deps/download_strategies.py",
        old="            anonymous = _anonymous_for_ssh_origin(url, headers or {})\n",
        new="            anonymous = None\n",
        intent="The shared download retry sends its headers to an origin an ssh:// source declared.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/deps/download_strategies.py",
        old="            redirect_hooks = ssh_origin_redirect_hooks()\n",
        new="            redirect_hooks = {}\n",
        intent="The shared download retry follows a redirect into an origin an ssh:// source declared.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/utils/archive.py",
        old="                session = CredentialScopedSession()\n",
        new="                session = __import__('requests').Session()\n",
        intent="The archive download sends credentials to an origin an ssh:// source declared.",
    ),
    MutationCase(
        guard_id="transport-platform-ssh-port-anonymous",
        rule_id="transport-platform-ssh-port-anonymous",
        path="src/apm_cli/core/ssh_origins.py",
        old='    _expand_inherited_paths(env, env.get("HOME") or os.path.expanduser("~"))\n',
        new="",
        intent="An isolated child resolves the user's ~/ TLS paths inside the empty home.",
    ),
)

# #7558 T1: an exporter that loads the lock itself bypasses the pack-lock owner.
PACK_LOCK_EXPORTER_EDGE_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="contracts-tooling-lockfile-read",
        rule_id="contracts-tooling-lockfile-read",
        path="src/apm_cli/bundle/plugin_exporter.py",
        old="    lockfile = read_pack_lockfile(\n",
        new="    lockfile = LockFile.read(project_root / 'apm.lock.yaml') or read_pack_lockfile(\n",
        intent="The claude-plugin exporter loads the lock itself, bypassing the pack-lock owner.",
    ),
)

# #7918: a kept skill folder is trusted only through skill_adoption.trusted_output.
SKILL_ADOPTION_TRUST_EDGE_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="install-deployment-skill-adoption-baseline",
        rule_id="install-deployment-skill-adoption-baseline",
        path="src/apm_cli/integration/skill_preflight.py",
        old="and not trusted_output(",
        new="and not tree_equals_install_output(",
        intent="Preflight trusts a kept skill folder on equal bytes alone, without its baseline (#7697).",
    ),
    MutationCase(
        guard_id="install-deployment-skill-adoption-baseline",
        rule_id="install-deployment-skill-adoption-baseline",
        path="src/apm_cli/integration/skill_integrator.py",
        old="unchanged = may_adopt and trusted_output(",
        new="unchanged = may_adopt and skill_output_trusted(",
        intent="The skill copy path decides folder trust with its own helper (#7697).",
    ),
    MutationCase(
        guard_id="install-deployment-skill-adoption-baseline",
        rule_id="install-deployment-skill-adoption-baseline",
        path="src/apm_cli/integration/skill_adoption.py",
        old="digest = owned_baseline(member, targets)",
        new="digest = session.baseline(member, targets)",
        intent="A kept folder recovers a rowless member on any valid owner's receipt (#7990).",
    ),
    MutationCase(
        guard_id="install-deployment-skill-adoption-baseline",
        rule_id="install-deployment-skill-adoption-baseline",
        path="src/apm_cli/integration/skill_adoption.py",
        old="vouched = {path: own(path, targets) for",
        new="vouched = {path: session.baseline(path, targets) for",
        intent="The rowless adoption trusts any valid owner's receipt (#7990).",
    ),
)

# 'apm uninstall <bundle>' and every printed name step select a local bundle by name
# through the one bare-name rule (#7277); this edge extends the retirement guard and
# allocates no competing one.
LOCAL_BUNDLE_NAME_RULE_EDGE_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="install-deployment-local-bundle-hook-retirement",
        rule_id="install-deployment-local-bundle-hook-retirement",
        path="src/apm_cli/commands/uninstall/local_bundle.py",
        old="    if name_selects(slug, installed):\n",
        new="    if slug in installed:\n",
        intent="A replaced-path refusal prints a name step from an inline name compare, "
        "not the one bare-name rule.",
    ),
    MutationCase(
        guard_id="install-deployment-local-bundle-hook-retirement",
        rule_id="install-deployment-local-bundle-hook-retirement",
        path="src/apm_cli/commands/uninstall/local_bundle.py",
        old="    step = f\"then run '{name_step(slugs, user_scope=user)}' again\"\n",
        new="    step = f\"then run 'apm uninstall {' '.join(slugs)}' again\"\n",
        intent="A retry step prints the bundle names inline, without the '--' name_step "
        "owns for a slug that reads as an option.",
    ),
)

# Catalog prose with no 'apm' command in it, routed by an owned-prose needle.
REMEDIATION_PROSE_EDGE_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="contracts-tooling-remediation-advice",
        rule_id="contracts-tooling-remediation-advice",
        path="src/apm_cli/install/drift_render.py",
        old="{edited_bundle_sentence()}",
        new="Move the edited bundle files aside, then rerun the install command.",
        intent="The bundle restore step is spelled outside the catalog owner (#7522).",
    ),
    MutationCase(
        guard_id="contracts-tooling-remediation-advice",
        rule_id="contracts-tooling-remediation-advice",
        path="src/apm_cli/install/drift_render.py",
        old="lines.append(f\"  {STATUS_SYMBOLS['info']} {edited_bundle_sentence()}\")",
        new=(
            "lines.append(\n"
            '                    "  Move the edited bundle "\n'
            '                    "files aside, then rerun the install command."\n'
            "                )"
        ),
        intent="The bundle restore step is split across implicitly joined literals (#7522).",
    ),
)

# #7884: HookRecordReplay must route marker disambiguation through hook_source_markers.
HOOK_SOURCE_MARKER_EDGE_MUTATIONS: tuple[MutationCase, ...] = (
    MutationCase(
        guard_id="hooks-integrations-neutral-hook-contract",
        rule_id="mutation_writes.neutral_hook_contract",
        path="src/apm_cli/install/drift_replay_support.py",
        old="        from apm_cli.integration.hook_source_markers import (\n",
        new=(
            "        from apm_cli.integration.hook_source_markers import (\n"
            "            _leaf_identities,\n"
        ),
        intent=(
            "HookRecordReplay reimplements legacy marker disambiguation "
            "instead of calling hook_source_markers."
        ),
    ),
)

_EDGE_MUTATIONS = (
    USER_ROOT_ROUTING_MUTATIONS
    + REMEDIATION_PROSE_EDGE_MUTATIONS
    + TEAM_SPLIT_SEAM_MUTATIONS
    + INIT_PIN_EDGE_MUTATIONS
    + REPLACING_POLICY_EDGE_MUTATIONS
    + BUNDLE_SERVER_NAME_EDGE_MUTATIONS
    + POLICY_ORIGIN_EDGE_MUTATIONS
    + SSH_ORIGIN_SEND_EDGE_MUTATIONS
    + PACK_LOCK_EXPORTER_EDGE_MUTATIONS
    + SKILL_ADOPTION_TRUST_EDGE_MUTATIONS
    + LOCAL_BUNDLE_NAME_RULE_EDGE_MUTATIONS
    + HOOK_SOURCE_MARKER_EDGE_MUTATIONS
)
EXECUTABLE_MUTATIONS = MUTATIONS + _EDGE_MUTATIONS
EXECUTABLE_CASE_IDS = CASE_IDS + tuple(case.intent.rstrip(".") for case in _EDGE_MUTATIONS)


def test_a_json_failure_may_show_the_click_detail_on_stderr() -> None:
    """Negative case: click's default show() writes stderr, where diagnostics belong,
    so it is not a JSON-document write and the guard stays quiet."""
    path = "src/apm_cli/commands/_update_json.py"
    original = '        print(f"[x] {message}", file=sys.stderr)\n'
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "registry_delegation.json_error_source_free"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, "        exc.show()\n")}
    )
    assert report.failures == ()
    assert not any(item.rule_id == rule for item in report.violations), report.violations


@cache
def _source(path: str) -> str:
    """Return the current on-disk text of `path`, read at most once per session."""
    return (ROOT / path).read_text(encoding="utf-8")


@cache
def _rules_by_guard() -> dict[str, Rule]:
    """Map each registered guard ID to the one rule that enforces it."""
    return {guard: rule for rule in registered_rules() for guard in rule.guard_ids}


@cache
def _registry_guard_ids() -> frozenset[str]:
    """Return every guard ID declared by the real canonical-owner registry."""
    rule_guard_ids = frozenset(_rules_by_guard())
    registry = load_registry(
        OWNERS_DIR,
        build_inventory(ROOT).files,
        known_guard_ids=rule_guard_ids,
        owner_specific_guard_ids=rule_guard_ids,
    )
    return frozenset(guard for owner in registry.owners for guard in owner.guards)


def _mutate(case: MutationCase) -> str:
    """Return `case`'s mutated source, proving its fragment still exists verbatim."""
    original = _source(case.path)
    occurrences = original.count(case.old)
    assert occurrences >= 1, (
        f"{case.guard_id}: fragment absent from {case.path}; the file drifted and this "
        f"mutation no longer tests anything: {case.old!r}"
    )
    if not case.replace_all:
        assert occurrences == 1, (
            f"{case.guard_id}: fragment is ambiguous in {case.path} "
            f"({occurrences} occurrences); pin a unique fragment or set replace_all"
        )
    return original.replace(case.old, case.new, -1 if case.replace_all else 1)


OWNER_RULE_IDS: tuple[str, ...] = tuple(sorted({case.rule_id for case in MUTATIONS}))


@pytest.fixture(scope="module")
def baseline_violations(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], list[str]]:
    """Each owner rule's violations at HEAD, run once per session, unmutated, so each case
    can prove attribution.

    Keyed per rule, so a worker holds the shared lock for one rule's run, never for the
    whole set: one compute over every rule (about 500 s on a busy shard) made every
    waiting worker's setup count toward faulthandler_timeout (#7122). The combined run
    of every rule at HEAD stays proven by the entrypoint's clean full lint
    (``clean_shell_run``).
    """

    def compute(rule_id: str) -> list[str]:
        report = run_selected_rules(ROOT, (rule_id,))
        return sorted({violation.rule_id for violation in report.violations})

    digest = sources_digest(ROOT, ARCHITECTURE_SOURCE_ROOTS, OWNER_RULE_IDS)
    return shared_per_key(tmp_path_factory, "owner-baseline", digest, compute)


def test_matrix_covers_every_registry_guard_exactly_once() -> None:
    """The matrix guard set must equal the registry guard set, one case each."""
    matrix_guard_ids = [case.guard_id for case in MUTATIONS]
    duplicates = sorted({guard for guard in matrix_guard_ids if matrix_guard_ids.count(guard) > 1})

    assert not duplicates, f"guards covered by more than one mutation case: {duplicates}"
    assert frozenset(matrix_guard_ids) == _registry_guard_ids()
    assert len(MUTATIONS) == len(_registry_guard_ids())
    # #7122: every rule owning a registry guard gets its own clean-at-HEAD baseline.
    owner_rules = {
        rule.id for rule in registered_rules() if set(rule.guard_ids) & _registry_guard_ids()
    }
    assert frozenset(OWNER_RULE_IDS) == owner_rules


def test_matrix_case_order_is_deterministic() -> None:
    """Cases stay sorted by guard ID so parameterized IDs never reshuffle."""
    assert list(CASE_IDS) == sorted(CASE_IDS)


@pytest.mark.parametrize("case", EXECUTABLE_MUTATIONS, ids=EXECUTABLE_CASE_IDS)
def test_case_targets_the_single_rule_that_owns_its_guard(case: MutationCase) -> None:
    """Each case must name the one registered rule declaring its guard ID."""
    owners = [rule for rule in registered_rules() if case.guard_id in rule.guard_ids]

    assert len(owners) == 1, f"{case.guard_id}: expected one owning rule, found {len(owners)}"
    assert owners[0].id == case.rule_id


@pytest.mark.parametrize("case", EXECUTABLE_MUTATIONS, ids=EXECUTABLE_CASE_IDS)
def test_owner_guard_mutation_is_surgical_and_meaningful(case: MutationCase) -> None:
    """Mutations must edit real semantics, not break reading or parsing.

    A syntax error, an unreadable file, or a truncated module would trip most
    rules for reasons that have nothing to do with the guarded decision, so
    those shapes are rejected before the mutation is ever linted.
    """
    original = _source(case.path)
    mutated = _mutate(case)
    removed_lines = len(original.splitlines()) - len(mutated.splitlines())

    assert case.old.isascii() and case.new.isascii()
    assert case.intent.isascii() and case.intent.endswith(".")
    assert mutated != original
    assert mutated.strip(), f"{case.guard_id}: mutation emptied {case.path}"
    assert removed_lines <= 2, (
        f"{case.guard_id}: mutation deleted {removed_lines} lines of {case.path}; "
        "owner guards must be broken surgically, not by truncation"
    )
    if case.path.endswith(".py"):
        ast.parse(mutated, filename=case.path)


@pytest.mark.parametrize("rule_id", OWNER_RULE_IDS)
def test_owner_rules_report_nothing_before_mutation(
    rule_id: str, baseline_violations: Callable[[str], list[str]]
) -> None:
    """Every owner rule is clean at HEAD, so any violation below is the mutation."""
    assert baseline_violations(rule_id) == []


@pytest.mark.parametrize(
    ("rule_id", "path", "old", "new"),
    [
        pytest.param(
            "mutation_writes.neutral_hook_contract",
            "src/apm_cli/integration/hook_integrator.py",
            "drop_source_entries(json_config[container], owned_markers, cleared_events, keeps)",
            "json_config.setdefault(container, {})",
            id="merged-hooks-stop-retiring-undeclared-events-3665",
        ),
        pytest.param(
            "mutation_writes.neutral_hook_contract",
            "src/apm_cli/integration/hook_integrator.py",
            "drop_source_entries(json_config[container], owned_markers, cleared_events, keeps)",
            "drop_source_entries(json_config[container], {source_marker}, cleared_events, keeps)",
            id="merged-hooks-retire-without-legacy-leaf-markers",
        ),
        pytest.param(
            "install-deployment-mcp-ownership-migration",
            "src/apm_cli/integration/mcp_integrator.py",
            "claude_project_enabled = project_mcp_cleanup_reachable(",
            'claude_project_enabled = (project_root_path / ".claude").is_dir() or bool(',
            id="claude-mcp-cleanup-regates-on-opt-in-dir-3664",
        ),
        pytest.param(
            "install-deployment-mcp-ownership-migration",
            "src/apm_cli/integration/mcp_integrator.py",
            "if delete_emptied and delete_emptied_config(config_path, root=config_path.parent, empty=empty):",
            "if delete_emptied and empty and not write_seam.unlink(config_path):",
            id="mcp-cleanup-deletes-an-emptied-file-without-provenance-4867",
        ),
        pytest.param(
            "install-deployment-mcp-ownership-migration",
            "src/apm_cli/integration/hook_ownership.py",
            "if delete_emptied_config(json_path, root=root, empty=emptied, require_created=True):",
            "if emptied and not json_path.unlink():",
            id="hook-cleanup-deletes-an-emptied-file-without-provenance-4867",
        ),
        pytest.param(
            "install-deployment-mcp-ownership-migration",
            "src/apm_cli/integration/hook_integrator.py",
            "if modified and remove_emptied_hook_file(json_path, data, defaults or {}, root, stats):",
            "if modified and not write_seam.unlink(json_path):",
            id="hook-reconcile-deletes-an-emptied-file-without-provenance-4867",
        ),
        pytest.param(
            "install-deployment-mcp-ownership-migration",
            "src/apm_cli/install/mcp/retired_destinations.py",
            "if delete_emptied_config(path, root=project_root, empty=emptied):",
            "if emptied and not path.unlink():",
            id="retired-heal-deletes-an-emptied-file-without-provenance-4867",
        ),
        pytest.param(
            "install-deployment-mcp-ownership-migration",
            "src/apm_cli/install/deploy_snapshot.py",
            "        return vouches_for_current_bytes(path, prior, journal=journal)",
            "        return True",
            id="crash-recovery-restores-a-shared-config-without-its-baseline-5009",
        ),
        pytest.param(
            "install-deployment-outcome",
            "src/apm_cli/commands/mcp.py",
            'cli.main(args=forwarded, prog_name="apm")',
            "cli.main(args=forwarded, standalone_mode=False)",
            id="mcp-install-drops-forwarded-exit-code-3666",
        ),
    ],
)
def test_lifecycle_sweep_guard_extensions_have_teeth(
    rule_id: str, path: str, old: str, new: str
) -> None:
    """Guard sub-rules added by the 0.36.0 lifecycle sweep (#3649) reject their regressions."""
    source = _source(path)
    assert source.count(old) == 1
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: source.replace(old, new)})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


def test_claude_cleanup_guard_preserves_unresolved_path_check() -> None:
    """The profile-path guard catches normalization before symlink inspection."""
    path = "src/apm_cli/integration/mcp_integrator.py"
    source = _source(path)
    old = "unresolved_cfg = ClaudeClientAdapter.resolve_user_claude_unresolved_path()"
    new = "unresolved_cfg = ClaudeClientAdapter.resolve_user_claude_json_path()"
    assert source.count(old) == 1
    report = run_selected_rules(
        ROOT,
        ("mutation_writes.claude_mcp_paths",),
        source_overrides={path: source.replace(old, new)},
    )
    assert report.failures == ()
    assert any(
        violation.rule_id == "mutation_writes.claude_mcp_paths" for violation in report.violations
    )


_ORPHAN_RULE = "install-deployment-orphan-selection"


@pytest.mark.parametrize(
    ("path", "old", "new", "message"),
    [
        pytest.param(
            "src/apm_cli/commands/prune.py",
            "        orphaned_packages = list(decision.removed_paths)\n",
            "        orphaned_packages = [\n"
            "            key for key in lockfile.dependencies if key not in expected_lock_keys\n"
            "        ]\n",
            "Membership in expected_lock_keys is an orphan removal predicate",
            id="second-predicate",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            "        reachability=None,\n        deployment_claims=None,\n    )\n    orphaned",
            "        reachability=None,\n    )\n    orphaned",
            "call omits required input(s): deployment_claims",
            id="omitted-input",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            "    decision = decide_orphan_removal(\n",
            "    decision = decide_orphan_removal(\n        OrphanOperation.AUDIT,\n",
            "takes keyword-only inputs",
            id="positional-input",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            "    decision = decide_orphan_removal(\n",
            "    decide = decide_orphan_removal\n    decision = decide_orphan_removal(\n",
            "never pass or rebind it",
            id="rebound-entry",
        ),
        pytest.param(
            "src/apm_cli/commands/prune.py",
            "from ._helpers import _scan_installed_packages\n",
            "from ._helpers import _scan_installed_packages\n"
            "from ..install.orphans import _find_orphaned_packages as _select\n",
            "_find_orphaned_packages is private to install/orphans.py",
            id="private-alias-import",
        ),
        pytest.param(
            "src/apm_cli/commands/prune.py",
            "from ._helpers import _scan_installed_packages\n",
            "from ._helpers import _scan_installed_packages\n"
            "from ..install import orphans as _owner\n"
            "_select = getattr(_owner, '_find_orphaned_packages')\n",
            "Dynamic read of orphan owner name",
            id="getattr-read",
        ),
        pytest.param(
            "src/apm_cli/commands/prune.py",
            "def _preflight_prune_survivors(",
            "def _find_orphan_keys():\n    return []\n\n\ndef _preflight_prune_survivors(",
            "is a second orphan removal selector",
            id="second-selector",
        ),
        # main's four bypass tests (#3502, #2926), restated in set-difference form.
        pytest.param(
            "src/apm_cli/commands/_helpers.py",
            "        return list(\n"
            "            _inspect_installed_orphans(\n"
            "                declared_deps, lockfile, apm_modules_dir, installed\n"
            "            ).removed_paths\n"
            "        )\n",
            "        return sorted(set(installed) - wanted)\n",
            "_check_orphaned_packages must",
            id="warning-bypass",
        ),
        pytest.param(
            "src/apm_cli/install/phases/cleanup.py",
            "    for relative in decision.removed_paths:\n",
            "    for relative in sorted(set(installed) - expected):\n",
            "Deleted package paths must come from the decide_orphan_removal decision",
            id="targeted-install-bypass",
        ),
        pytest.param(
            "src/apm_cli/install/phases/cleanup.py",
            "        for orphan in decision.superseded_entries(entries):\n",
            "        for orphan in sorted(set(entries) - retained):\n",
            "Removal sites must not subtract their own sets",
            id="superseded-root-trim-bypass",
        ),
        pytest.param(
            "src/apm_cli/commands/deps/cli.py",
            "        selected_orphans = set(inspection.removed_paths)\n",
            "        selected_orphans = {\n"
            "            name for _c, name, _h, _s in scanned_candidates if name not in expected_paths\n"
            "        }\n",
            "selected_orphans must come from the decide_orphan_removal decision",
            id="deps-list-bypass",
        ),
        pytest.param(
            "src/apm_cli/commands/prune.py",
            "        orphaned_packages = list(decision.removed_paths)\n",
            "        orphaned_packages = [key for key in lockfile.dependencies if key not in wanted]\n",
            "Removal sites must not filter installed or locked sets",
            id="renamed-evidence-predicate",
        ),
        pytest.param(
            "src/apm_cli/commands/prune.py",
            "def _preflight_prune_survivors(",
            "def _stale_lock_keys(lock, wanted):\n"
            "    return set(lock.dependencies) - set(wanted)\n\n\n"
            "def _preflight_prune_survivors(",
            "Subtracting from lock rows is an orphan removal predicate",
            id="new-lock-row-helper",
        ),
        pytest.param(
            "src/apm_cli/policy/ci_checks.py",
            "    from ..install.orphans import OrphanOperation, decide_orphan_removal\n",
            "    from ..commands.prune import decide_orphan_removal\n"
            "    from ..install.orphans import OrphanOperation\n",
            "never through a re-export",
            id="re-exported-entry",
        ),
        pytest.param(
            "src/apm_cli/commands/prune.py",
            "from ._helpers import _scan_installed_packages\n",
            "from ..deps.reachability import retained_lock_keys as _keep\n"
            "from ._helpers import _scan_installed_packages\n",
            "retained_lock_keys feeds removal decisions",
            id="aliased-reachability-import",
        ),
        # In-place sink growth and helpers outside the registered sites.
        pytest.param(
            "src/apm_cli/commands/prune.py",
            "        orphaned_packages = list(decision.removed_paths)\n",
            "        orphaned_packages = list(decision.removed_paths)\n"
            "        orphaned_packages.extend(p for p in installed_packages if p not in declared_deps)\n",
            "orphaned_packages must come from the decide_orphan_removal decision",
            id="sink-extend",
        ),
        pytest.param(
            "src/apm_cli/commands/prune.py",
            "        orphaned_packages = list(decision.removed_paths)\n",
            "        orphaned_packages = list(decision.removed_paths)\n"
            "        for package in _scan_installed_packages(apm_modules_dir):\n"
            "            if package not in declared_deps:\n"
            "                orphaned_packages.append(package)\n",
            "Removal sites must not filter installed or locked sets",
            id="sink-append-loop",
        ),
        pytest.param(
            "src/apm_cli/commands/prune.py",
            "def _preflight_prune_survivors(",
            "def _sweep(apm_modules_dir, keep):\n"
            "    for package in _scan_installed_packages(apm_modules_dir):\n"
            "        if package not in keep:\n"
            "            safe_rmtree(apm_modules_dir / package, apm_modules_dir)\n\n\n"
            "def _preflight_prune_survivors(",
            "Deleted package paths must come from the decide_orphan_removal decision",
            id="unregistered-deletion-helper",
        ),
        pytest.param(
            "src/apm_cli/install/orphans.py",
            "    retired_roots: Collection[str],\n) -> OrphanRemovalDecision:",
            "    retired_roots: Collection[str] = (),\n) -> OrphanRemovalDecision:",
            "must take keyword-only inputs with no defaults",
            id="defaulted-owner-input",
        ),
    ],
)
def test_orphan_owner_guard_is_closed_world(path: str, old: str, new: str, message: str) -> None:
    """Any module, under any alias, must call the orphan owner with every input (#4011)."""
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (_ORPHAN_RULE,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == _ORPHAN_RULE and message in violation.message
        for violation in report.violations
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("dry_run=True,", "dry_run=False,"),
        (
            "_check_native_claude_transition(\n            reconcile_package_targets,",
            "_ignore_native_claude_transition(\n            reconcile_package_targets,",
        ),
        (
            'if reconcile_stats.get("errors") or reconcile_stats.get("files_removed"):',
            'if reconcile_stats.get("errors"):',
        ),
    ],
)
def test_claude_native_transition_guard_requires_read_only_preservation(old: str, new: str) -> None:
    path = "src/apm_cli/install/services.py"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    rule_id = "marketplace-integrations-claude-ownership"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/install/deployment_plan.py",
            "if codex_native is not None or is_first_party\n        else plan_native_claude_plugin(",
            "if False\n        else plan_native_claude_plugin(",
        ),
        (
            "src/apm_cli/install/services.py",
            "native_claude_plugin = deployment_plan.claude_native",
            "native_claude_plugin = None",
        ),
        (
            "src/apm_cli/install/deployment_plan.py",
            "return [target for target in targets if target.name not in native_target_names]",
            "return targets",
        ),
        (
            "src/apm_cli/claude_plugins/registrar.py",
            "and prior.pin == own.pin",
            "and False",
        ),
        (
            "src/apm_cli/claude_plugins/registrar.py",
            "name not in prior_names\n            and existing.exists()",
            "False\n            and existing.exists()",
        ),
        (
            "src/apm_cli/claude_plugins/registrar.py",
            "None if previous is None else frozenset(prior_names),",
            "frozenset(prior_names),",
        ),
        (
            "src/apm_cli/native_plugins/settings.py",
            "if current is not None and current != declaration.marketplace_value:",
            "if False:",
        ),
        (
            "src/apm_cli/native_plugins/settings.py",
            "for plugin in sorted((owned or frozenset()) - wanted):",
            "for plugin in sorted(frozenset(enabled) - wanted):",
        ),
        (
            "src/apm_cli/install/phases/claude_plugins.py",
            "previous.write(lock_path)",
            "pass",
        ),
        (
            "src/apm_cli/native_plugins/layout.py",
            "import json\n",
            "import json\nimport subprocess\n",
        ),
        (
            "src/apm_cli/integration/mcp_config_view.py",
            "elif _is_local_claude_plugin_source(dependency, package_dir):",
            "elif False:",
        ),
        (
            "src/apm_cli/integration/mcp_config_view.py",
            "if not package_dir.is_dir() or manifest_file(package_dir).exists():",
            "if not package_dir.is_dir():",
        ),
        (
            "src/apm_cli/claude_plugins/admission.py",
            "return compute_native_plugin_hash(root)",
            "return compute_package_hash(root)",
        ),
        (
            "src/apm_cli/claude_plugins/registrar.py",
            "if fingerprint_of(source) != own.record.fingerprint:",
            "if False:",
        ),
        (
            "src/apm_cli/claude_plugins/registrar.py",
            "changes[harness] = write_declaration(target, declarations[harness])",
            "changes[harness] = SettingsChange()",
        ),
        (
            "src/apm_cli/install/drift.py",
            'if result.get("native_plugin") and lock_dep.native_plugin is not None:',
            "if False:",
        ),
        (
            "src/apm_cli/install/services.py",
            'result["native_claude_plugin"] = True',
            'result["native_claude_plugin"] = False',
        ),
        (
            "src/apm_cli/install/drift.py",
            'if result.get("native_plugin") and not result.get("native_claude_plugin"):',
            'if result.get("native_plugin"):',
        ),
        (
            "src/apm_cli/install/drift.py",
            'local_modules_dir=scratch_root / "apm_modules",',
            "local_modules_dir=apm_modules_dir,",
        ),
        (
            "src/apm_cli/install/drift.py",
            "verify_claude_native_cache(",
            "ignore_native_fingerprint(",
        ),
    ],
)
def test_claude_native_fingerprint_guard_cannot_fall_back_to_legacy_hash_or_mutate_cache(
    path: str, old: str, new: str
) -> None:
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    rule_id = "marketplace-integrations-claude-ownership"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


def test_prune_hands_the_reachability_walk_to_the_orphan_owner() -> None:
    """Prune's retained keys still come from deps/reachability.py, via the owner (#3668)."""
    path = "src/apm_cli/commands/prune.py"
    source = _source(path)
    old = "        reachability=ReachabilityProbe(\n"
    assert source.count(old) == 1
    mutated = source.replace(old, "        reachability=None if True else ReachabilityProbe(\n", 1)
    ast.parse(mutated, filename=path)
    rule_id = "install-deployment-uninstall-reachability"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


_GIT_CHILD_ENV_RULE = "transport-platform-git-child-environment"
_SPARSE_SYMLINK_RULE = "transport-platform-sparse-symlink-validation"


@pytest.mark.parametrize(
    ("rule_id", "path", "old", "new", "message"),
    [
        (
            _GIT_CHILD_ENV_RULE,
            "src/apm_cli/deps/bare_cache.py",
            "pin_args = [*git_symlink_pin_args(), *git_line_ending_pin_args()]",
            'pin_args = [*git_symlink_pin_args(), *git_line_ending_pin_args(), "-c", "core.eol=crlf"]',
            "The core.eol pin must route through utils/git_env.git_line_ending_pin_*",
        ),
        (
            _GIT_CHILD_ENV_RULE,
            "src/apm_cli/cache/git_cache.py",
            "        *git_line_ending_pin_args(),\n",
            '        "-c",\n        "core.autocrlf=false",\n',
            "Dependency checkouts must write link text, materialize it from Git objects",
        ),
        (
            _GIT_CHILD_ENV_RULE,
            "src/apm_cli/utils/git_env.py",
            "    retained.extend(pinned)",
            "    retained.append(git_symlink_pin_entry())",
            "utils/git_env.py must own repository-state and URL rewrite safety",
        ),
        (
            _SPARSE_SYMLINK_RULE,
            "src/apm_cli/cache/git_cache.py",
            "                            for key, value in _checkout_materialization_pins()\n",
            "                            for key, value in (\n"
            "                                *git_line_ending_pin_entries(),\n"
            "                                _LINK_MATERIALIZATION_PIN,\n"
            "                            )\n",
            "git_cache checkouts must materialize links through the canonical owner",
        ),
    ],
    ids=[
        "eol-literal-outside-owner",
        "cache-bypasses-line-ending-owner",
        "snapshot-drops-pins",
        "shard-pins-bypass-shared-list",
    ],
)
def test_line_ending_pin_guard_rejects_owner_bypass(
    rule_id: str, path: str, old: str, new: str, message: str
) -> None:
    """Dependency checkouts cannot drop or re-implement the materialization pins (#3270)."""
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.message.startswith(message)
        for violation in report.violations
    ), [violation.message for violation in report.violations]


@pytest.mark.parametrize(
    ("path", "rule_id", "old", "new"),
    [
        (
            "src/apm_cli/install/mcp/ownership.py",
            "mutation_writes.opencode_enabled_intent",
            "opencode_enabled_matches(existing[name], expected)",
            "True",
        ),
        (
            "src/apm_cli/integration/mcp_integrator_install.py",
            "mutation_writes.mcp_target_selection",
            "_raise_strict_config_failures(unsafe_runtimes, console=console, logger=logger)",
            "_raise_strict_config_failures([], console=console, logger=logger)",
        ),
    ],
)
def test_global_mcp_consumer_guards(path: str, rule_id: str, old: str, new: str) -> None:
    """Global consumers cannot bypass native type or selected-target safety owners."""
    baseline = run_selected_rules(ROOT, (rule_id,))
    assert baseline.failures == ()
    assert baseline.violations == ()
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/install/mcp/ownership.py",
            "def resolve_mcp_target_servers(",
            "def bypass_resolve_mcp_target_servers(",
        ),
        (
            "src/apm_cli/integration/mcp_integrator_install.py",
            "state = compare_native_mcp_connection(\n                    client,\n"
            "                    dep.name,",
            "state = noncanonical_comparison(\n                    client,\n"
            "                    dep.name,",
        ),
        (
            "src/apm_cli/integration/mcp_integrator.py",
            "        return require_removable_mcp_connections(\n            client,",
            "        return bypass_removal_owner(\n            client,",
        ),
        (
            "src/apm_cli/commands/uninstall/engine.py",
            "                    fail_on_write_error=True,\n"
            "                    stored_configs=lockfile.mcp_configs,\n",
            "                    fail_on_write_error=True,\n",
        ),
        (
            "src/apm_cli/core/conflict_detector.py",
            "class MCPConflictDetector:",
            "def compare_native_mcp_connection(*args, **kwargs):\n"
            "    return True\n\n\nclass MCPConflictDetector:",
        ),
        (
            "src/apm_cli/install/mcp/ownership.py",
            "comparison = client.project_managed_server_config(",
            "comparison = client.bypass_managed_server_config(",
        ),
        (
            "src/apm_cli/core/conflict_detector.py",
            "class MCPConflictDetector:",
            "def bypass_owner(client):\n"
            "    return client.project_managed_server_config({}, baseline={}, requested={})\n"
            "\n\nclass MCPConflictDetector:",
        ),
        (
            "src/apm_cli/install/mcp/ownership.py",
            '    """Refuse removal when recorded names do not prove unchanged native content."""',
            '    """Refuse removal when recorded names do not prove unchanged native content."""\n'
            "    client.project_managed_server_config({}, baseline={}, requested={})",
        ),
        (
            "src/apm_cli/core/conflict_detector.py",
            "class MCPConflictDetector:",
            "def mcp_native_hash(native):\n    return 'unverified'\n\n\nclass MCPConflictDetector:",
        ),
        (
            "src/apm_cli/integration/mcp_integrator.py",
            "                    require_removable_mcp_connections(\n"
            "                        project_client,",
            "                    bypass_removal_owner(\n                        project_client,",
        ),
        (
            "src/apm_cli/adapters/client/claude.py",
            "fingerprint = self.managed_fingerprint(",
            "fingerprint = unverified_hash(",
        ),
        (
            "src/apm_cli/install/mcp/integration.py",
            "retain_deferred_mcp_claims(managed_targets, previous_targets, new_names)",
            "bypass_deferred_claims(managed_targets, previous_targets, new_names)",
        ),
        (
            "src/apm_cli/integration/mcp_integrator_install.py",
            "state = compare_native_mcp_connection(\n                            client,\n"
            "                            dep,",
            "state = noncanonical_comparison(\n                            client,\n"
            "                            dep,",
        ),
        (
            "src/apm_cli/install/phases/lockfile.py",
            "native_hashes=DeploymentLedgerCodec.mcp_native_hashes(",
            "native_hashes=DeploymentLedgerCodec.unverified_mcp_native_hashes(",
        ),
        (
            "src/apm_cli/install/mcp/command.py",
            "        _refuse_native_mcp_collision(\n            dep,",
            "        _skip_native_mcp_collision(\n            dep,",
        ),
        (
            "src/apm_cli/install/mcp/command.py",
            "        refuse_projected_mcp_collisions(\n            [dep],",
            "        unchecked_mcp_collisions(\n            [dep],",
        ),
        (
            "src/apm_cli/install/mcp/integration.py",
            "        released = retire_mcp_claims(\n",
            "        released = unrecorded_retirement(\n",
        ),
        (
            "src/apm_cli/install/mcp/integration.py",
            "            dropped = record_refused_retirement(\n",
            "            dropped = skipped_refusal_record(\n",
        ),
        (
            "src/apm_cli/install/mcp/retirement.py",
            "        on_refusal(removed, planned)\n",
            "        pass\n",
        ),
        (
            "src/apm_cli/install/mcp/integration.py",
            "def _legacy_cleanup_runtimes(",
            "def retire_mcp_claims(*_args):\n    return None\n\n\ndef _legacy_cleanup_runtimes(",
        ),
    ],
    ids=[
        "legacy-resolver",
        "install-routing",
        "removal-routing",
        "removal-baseline",
        "second-owner",
        "projection-bypass",
        "projection-external",
        "projection-cleanup",
        "second-fingerprint-owner",
        "cleanup-expanded-alias",
        "actual-write-fingerprint",
        "bundle-deferred-claims",
        "registry-install-routing",
        "rebuild-receipt-routing",
        "direct-entry-preflight-routing",
        "direct-entry-preflight-delegation",
        "retirement-routing",
        "refusal-persistence",
        "refusal-callback",
        "second-retirement-owner",
    ],
)
def test_native_mcp_ownership_boundary_mutations(path: str, old: str, new: str) -> None:
    """Native collision and cleanup callers cannot bypass or duplicate the baseline owner."""
    rule_id = "install-deployment-mcp-ownership-migration"
    baseline = run_selected_rules(ROOT, (rule_id,))
    assert baseline.failures == ()
    assert baseline.violations == ()
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(item.rule_id == rule_id for item in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new", "rule_id"),
    [
        (
            "src/apm_cli/commands/install.py",
            "allow_pending_mcp=ctx.install_mode != InstallMode.MCP,",
            "allow_pending_mcp=True,",
            "install-deployment-frozen-mutation-eligibility",
        ),
        (
            "src/apm_cli/install/phases/integrate.py",
            "if InstallService.frozen_disposition(ctx).replay and ctx.existing_lockfile is not None:",
            "if False:",
            "install-deployment-frozen-mutation-eligibility",
        ),
        (
            "src/apm_cli/install/phases/integrate.py",
            "InstallService.enforce_hydrated_mcp(",
            "InstallService.skip_hydrated_mcp(",
            "install-deployment-frozen-mutation-eligibility",
        ),
        (
            "src/apm_cli/install/service.py",
            "allow_pending=False,",
            "allow_pending=True,",
            "install-deployment-frozen-mutation-eligibility",
        ),
        (
            "src/apm_cli/integration/mcp_config_view.py",
            "require_locked=True,",
            "require_locked=False,",
            "mutation_writes.mcp_declaration_scope",
        ),
        (
            "src/apm_cli/install/phases/integrate.py",
            "active_package_keys=frozenset(ctx.update_plan_complete_dep_keys),",
            "active_package_keys=frozenset(ctx.intended_dep_keys),",
            "install-deployment-frozen-mutation-eligibility",
        ),
        (
            "src/apm_cli/integration/mcp_config_view.py",
            "active_package_keys is not None and package_key not in active_package_keys",
            "False",
            "mutation_writes.mcp_declaration_scope",
        ),
    ],
)
def test_frozen_mcp_verification_cannot_bypass_owners(
    path: str, old: str, new: str, rule_id: str
) -> None:
    """Cold restoration must retain acquisition evidence and pre-deployment verification."""
    baseline = run_selected_rules(ROOT, (rule_id,))
    assert baseline.violations == ()
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/phases/lockfile.py",
            "if lockfile_only or frozen_disposition.withhold_lockfile_writes",
            'if lockfile_only or getattr(self.ctx, "frozen", False)',
            id="getattr-read",
        ),
        pytest.param(
            "src/apm_cli/deps/apm_resolver.py",
            "frozen=self._frozen,",
            'frozen=vars(self)["frozen"],',
            id="subscript-read-outside-install",
        ),
        pytest.param(
            "src/apm_cli/install/service_integration.py",
            "    frozen_disposition: FrozenDisposition,\n",
            "    frozen_disposition: FrozenDisposition | None = None,\n",
            id="disposition-fails-open-when-omitted",
        ),
        pytest.param(
            "src/apm_cli/install/phases/cleanup.py",
            # Anchored on _run_cleanup's own signature: _cleanup_stale_files ends alike.
            "    receipt_retirements: list[Path],\n    *,\n"
            "    frozen_disposition: FrozenDisposition,\n) -> None:",
            "    receipt_retirements: list[Path],\n    *,\n"
            "    frozen_disposition: FrozenDisposition,\n    frozen: bool = False,\n) -> None:",
            id="new-bare-frozen-parameter",
        ),
        pytest.param(
            "src/apm_cli/install/phases/cleanup.py",
            "    frozen_disposition = InstallService.frozen_disposition(ctx)\n",
            (
                "    match vars(ctx):\n"
                '        case {"frozen": replay}:\n'
                "            del replay\n"
                "    frozen_disposition = InstallService.frozen_disposition(ctx)\n"
            ),
            id="mapping-pattern-read",
        ),
        pytest.param(
            "src/apm_cli/install/phases/cleanup.py",
            "    frozen_disposition = InstallService.frozen_disposition(ctx)\n",
            "    ctx.frozen |= False\n    frozen_disposition = InstallService.frozen_disposition(ctx)\n",
            id="augmented-assignment-read",
        ),
    ],
)
def test_frozen_flag_reads_outside_owner_fail_guard(path: str, old: str, new: str) -> None:
    """Only InstallService reads the frozen flag; consumers require its disposition."""
    rule_id = "install-deployment-frozen-flag-reader"
    assert run_selected_rules(ROOT, (rule_id,)).violations == ()
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


def test_frozen_flag_writes_and_defaults_are_not_reads() -> None:
    """Writes, deletes and a get/pop default named "frozen" do not read the flag."""
    rule_id = "install-deployment-frozen-flag-reader"
    path = "src/apm_cli/install/phases/cleanup.py"
    old = "    frozen_disposition = InstallService.frozen_disposition(ctx)\n"
    new = (
        '    options = {"frozen": False}\n'
        '    options["frozen"] = False\n'
        '    del options["frozen"]\n'
        '    options.get("mode", "frozen")\n'
        '    options.pop("mode", "frozen")\n'
        f"{old}"
    )
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert report.violations == ()


def test_frozen_preflight_uses_selected_lockfile_store() -> None:
    """Scoped frozen preflight must not substitute a source-side lockfile."""
    path = "src/apm_cli/install/service.py"
    source = _source(path)
    old = "project_dir = get_lockfile_dir(request.scope)"
    assert source.count(old) == 1
    mutated = source.replace(old, "project_dir = Path(manifest_path)", 1)
    ast.parse(mutated, filename=path)
    rule_id = "install-deployment-frozen-mutation-eligibility"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/commands/install.py",
            "ctx.with_resource(InstallService.frozen_writes(frozen))",
            "ctx.with_resource(contextlib.nullcontext())",
        ),
        (
            "src/apm_cli/install/service_integration.py",
            "InstallService.enforce_frozen_services(",
            "InstallService.disabled_service_guard(",
        ),
        (
            "src/apm_cli/install/service_integration.py",
            "prepared=prepared_mcp,",
            "prepared=None,",
        ),
        (
            "src/apm_cli/install/service_integration.py",
            "prepared=prepared_lsp,",
            "prepared=None,",
        ),
        (
            "src/apm_cli/install/service_integration.py",
            "current_mcp=prepared_mcp.current_view,",
            "current_mcp=None,",
        ),
        (
            "src/apm_cli/install/service_integration.py",
            "    return ServiceIntegrationResult(mcp_count, lsp_count, target_decision, runtime, mcp_decision)",
            "    raise FrozenInstallError('second frozen authority')",
        ),
        (
            "src/apm_cli/install/outcome.py",
            'complete_dep_keys = getattr(ctx, "update_plan_complete_dep_keys", None)',
            'complete_dep_keys = getattr(ctx, "intended_dep_keys", None)',
        ),
        (
            "src/apm_cli/commands/install.py",
            "install_result.active_package_keys if install_result is not None else None",
            "None",
        ),
        (
            "src/apm_cli/install/service_integration.py",
            "allow_pending=False,",
            "allow_pending=None,",
        ),
        (
            "src/apm_cli/install/mcp/integration.py",
            "allow_pending=allow_pending,",
            "allow_pending=None,",
        ),
    ],
)
def test_frozen_native_service_boundary_guards(path: str, old: str, new: str) -> None:
    """Command lifetime, prepared evidence and eligibility retain one owner."""
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    rule_id = "install-deployment-frozen-mutation-eligibility"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


def test_remote_shape_guard_rejects_retired_rows_without_native_comparison() -> None:
    """A row with retired shapes cannot heal on an adapter that skips native comparison."""
    path = "src/apm_cli/adapters/client/hermes.py"
    old = "    supports_user_scope: bool = True\n"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, old + "    compares_native_connections: bool = False\n", 1)
    ast.parse(mutated, filename=path)
    rule_id = "mutation_writes.mcp_remote_shape_table"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and "compares_native_connections" in violation.message
        for violation in report.violations
    )


def test_ref_freshness_guard_rejects_unconditional_cache_publication() -> None:
    """A checkout must not promote a lock pin into a fresh named observation."""
    path = "src/apm_cli/deps/github_downloader.py"
    source = _source(path)
    old = "resolver.remotely_resolved(dep_ref, locked_sha) is True"
    assert source.count(old) == 1
    mutated = source.replace(old, "True", 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(
        ROOT,
        ("transport-platform-ref-freshness",),
        source_overrides={path: mutated},
    )
    assert report.failures == ()
    assert any(
        violation.rule_id == "transport-platform-ref-freshness" for violation in report.violations
    )


def test_git_semver_guard_rejects_bypassing_selected_attempt_requested_url() -> None:
    """AC13 must retain the selected transport attempt as the requested-URL owner."""
    path = "src/apm_cli/install/helpers/ref_reuse.py"
    source = _source(path)
    old = "    requested_url = selected_attempt.requested_url"
    assert source.count(old) == 1
    mutated = source.replace(old, "    requested_url = None  # bypass selected attempt", 1)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(
        ROOT,
        ("transport-platform-git-semver-preflight",),
        source_overrides={path: mutated},
    )

    assert report.failures == ()
    assert any(
        violation.rule_id == "transport-platform-git-semver-preflight"
        for violation in report.violations
    )


@pytest.mark.parametrize("argument", ["raw", "entry"])
def test_neutral_hook_contract_guard_rejects_split_cursor_field_validation(argument: str) -> None:
    """Both source and native-output validation must route through the same predicates."""
    path = "src/apm_cli/integration/hook_native_formats.py"
    source = _source(path)
    call = f"_check_cursor_field_types({argument})"
    assert source.count(call) == 1
    mutated = source.replace(call, "pass", 1)
    ast.parse(mutated, filename=path)
    rule_id = "mutation_writes.neutral_hook_contract"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


def test_neutral_hook_contract_guard_rejects_cached_cursor_preflight_gate() -> None:
    """A lexical "preflight call is present" check cannot catch a cache-gated
    reintroduction of the #3129 reused-plan bypass: the literal
    ``preflight_cursor_hooks(`` call stays present in the file whether or
    not it is wrapped in an ``if not plan.cursor_preflight_done:`` guard.
    This proves the dedicated token-forbidding sub-check (not just the
    existing presence check) is the thing that actually catches that
    specific regression shape.
    """
    path = "src/apm_cli/integration/hook_integrator.py"
    source = _source(path)
    old = (
        '        if config.target_key in {"cursor", "claude"}:\n'
        "            preflight_cursor_hooks(\n"
    )
    assert source.count(old) == 1
    mutated = source.replace(
        old,
        (
            '        if config.target_key in {"cursor", "claude"} and not getattr(\n'
            '            source_plan, "cursor_preflight_done", False\n'
            "        ):\n"
            "            preflight_cursor_hooks(\n"
        ),
        1,
    )
    ast.parse(mutated, filename=path)

    rule_id = "mutation_writes.neutral_hook_contract"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and "cursor_preflight_done" in violation.message
        for violation in report.violations
    )


def test_neutral_hook_contract_guard_rejects_removed_preflight_call_site() -> None:
    """A file-wide ``preflight_cursor_hooks(`` presence check cannot catch
    the exact per-write call being deleted from
    ``HookIntegrator._integrate_merged_hooks``: the separate, unrelated
    upfront ``preflight_hooks_for_targets`` call site leaves that substring
    present elsewhere in the file even after this one is removed. Only the
    structural, call-site-specific sub-check catches this regression shape.
    """
    path = "src/apm_cli/integration/hook_integrator.py"
    source = _source(path)
    old = (
        '        if config.target_key in {"cursor", "claude"}:\n'
        "            preflight_cursor_hooks(\n"
        "                self,\n"
        "                package_info,\n"
        "                project_root,\n"
        "                hook_sources,\n"
        "                _HOOK_EVENT_MAP,\n"
        "                user_scope=user_scope,\n"
        "                retiring_targets=retiring_targets,\n"
        "            )\n"
    )
    assert source.count(old) == 1
    mutated = source.replace(
        old,
        '        if config.target_key in {"cursor", "claude"}:\n            pass\n',
        1,
    )
    assert "preflight_cursor_hooks(" in mutated, "unrelated call site must survive the mutation"
    ast.parse(mutated, filename=path)

    rule_id = "mutation_writes.neutral_hook_contract"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id
        and "direct, unconditional statement" in violation.message
        and "preflight_cursor_hooks" in violation.message
        for violation in report.violations
    )


def test_neutral_hook_contract_guard_rejects_renamed_cache_predicate_rewrap() -> None:
    """The reused-plan bypass can be reintroduced under any predicate name,
    not just ``cursor_preflight_done``. Nesting the per-write call in a
    second conditional -- regardless of what the cache flag is called --
    must fail the structural call-site check even when the token-ban
    sub-check has nothing to match.
    """
    path = "src/apm_cli/integration/hook_integrator.py"
    source = _source(path)
    old = (
        '        if config.target_key in {"cursor", "claude"}:\n'
        "            preflight_cursor_hooks(\n"
    )
    assert source.count(old) == 1
    mutated = source.replace(
        old,
        (
            '        if config.target_key in {"cursor", "claude"}:\n'
            '            if not getattr(source_plan, "_already_rendered_once", False):\n'
            "                preflight_cursor_hooks(\n"
        ),
        1,
    )
    assert "cursor_preflight_done" not in mutated
    ast.parse(mutated, filename=path)

    rule_id = "mutation_writes.neutral_hook_contract"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id
        and "direct, unconditional statement" in violation.message
        and "preflight_cursor_hooks" in violation.message
        for violation in report.violations
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("if host is None and offline:", "if host is None:"),
        ('resolved_host = host or default_host() or "github.com"', 'resolved_host = "github.com"'),
        ("key = (resolved_host, org)", "key = (host, org)"),
        (
            "resolve_auth_for_host(\n                    resolved_host,",
            "resolve_auth_for_host(\n                    host,",
        ),
        ("host=resolved_host,", "host=host,"),
        ("auth_target=resolved_host,", "auth_target=host,"),
    ],
)
def test_marketplace_check_guard_rejects_default_host_auth_bypass(old: str, new: str) -> None:
    """The credential-owner guard must defend shorthand routing, not just ADO."""
    path = "src/apm_cli/commands/marketplace/check.py"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    rule_id = "transport-platform-host-credential-resolution"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize("case", EXECUTABLE_MUTATIONS, ids=EXECUTABLE_CASE_IDS)
def test_owner_rule_catches_its_guard_mutation(
    case: MutationCase, baseline_violations: Callable[[str], list[str]]
) -> None:
    """The rule owning each guard must report a Violation for its mutation.

    Only that one rule executes, and only a `Violation` carrying its ID counts:
    a non-zero exit code from unrelated startup, registry, or read failures is
    explicitly not accepted as proof that the guard has teeth.
    """
    assert case.rule_id not in baseline_violations(case.rule_id), (
        f"{case.guard_id}: {case.rule_id} already violates unmutated"
    )

    report = run_selected_rules(ROOT, (case.rule_id,), source_overrides={case.path: _mutate(case)})

    blamed = tuple(item for item in report.violations if item.rule_id == case.rule_id)
    broken_input = tuple(
        failure.stage
        for failure in report.failures
        if failure.stage in (f"read:{case.path}", f"parse:{case.path}")
    )
    assert not broken_input, (
        f"{case.guard_id}: mutation made {case.path} unreadable or unparsable {broken_input}"
    )
    assert blamed, (
        f"{case.guard_id}: {case.rule_id} stayed silent after mutating {case.path} "
        f"({case.intent}) -- the guard has no teeth for this owner. "
        f"failures={[(f.stage, f.message) for f in report.failures]}"
    )


# ---------------------------------------------------------------------------
# Targeted version-rendering / entrypoint guard mutations
# ---------------------------------------------------------------------------

_VR_RULE = "registry_delegation.version_rendering"


def test_version_rendering_guard_rejects_eager_entrypoint_import() -> None:
    """entrypoint.py must not eagerly import apm_cli.cli at top level."""
    path = "src/apm_cli/entrypoint.py"
    source = _source(path)
    old = "import sys"
    new = "import sys\nfrom apm_cli.cli import main as cli_main"
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (_VR_RULE,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(v.rule_id == _VR_RULE for v in report.violations)


def test_version_rendering_guard_rejects_forbidden_import_in_renderer() -> None:
    """version_output.py must not import from apm_cli.commands."""
    path = "src/apm_cli/version_output.py"
    source = _source(path)
    old = "from .version import get_build_sha, get_version"
    new = "from .version import get_build_sha, get_version\nfrom .commands import install"
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (_VR_RULE,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(v.rule_id == _VR_RULE for v in report.violations)


def test_version_rendering_guard_rejects_gitpython_in_renderer() -> None:
    """version_output.py must not import GitPython."""
    path = "src/apm_cli/version_output.py"
    source = _source(path)
    old = "import click"
    new = "import click\nimport git"
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (_VR_RULE,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(v.rule_id == _VR_RULE for v in report.violations)


def test_version_rendering_guard_rejects_dropped_helpers_reexport() -> None:
    """_helpers.py must maintain its reexport from version_output."""
    path = "src/apm_cli/commands/_helpers.py"
    source = _source(path)
    old = "from ..version_output import print_version  # noqa: F401 -- compatibility re-export"
    new = "# print_version reexport removed"
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (_VR_RULE,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(v.rule_id == _VR_RULE for v in report.violations)


def test_version_rendering_guard_rejects_entrypoint_manifest_bypass() -> None:
    """pyproject.toml must point apm to apm_cli.entrypoint:main."""
    path = "pyproject.toml"
    source = _source(path)
    old = 'apm = "apm_cli.entrypoint:main"'
    new = 'apm = "apm_cli.cli:main"'
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    report = run_selected_rules(ROOT, (_VR_RULE,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(v.rule_id == _VR_RULE for v in report.violations)


def test_version_rendering_guard_rejects_dropped_lazy_delegation() -> None:
    """entrypoint.py must preserve lazy delegation to apm_cli.cli.main."""
    path = "src/apm_cli/entrypoint.py"
    source = _source(path)
    old = (
        "with verdict_record.recording(argv), local_repass_record.recording(argv):\n"
        "        # Imported inside the record: TLS startup reads its settings at import, so\n"
        "        # the entry state precedes it and the reads are logged.\n"
        "        from apm_cli.cli import main as cli_main\n\n"
        "        cli_main()"
    )
    new = "import apm_cli.commands.install  # bypass"
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (_VR_RULE,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(v.rule_id == _VR_RULE for v in report.violations)


def test_version_rendering_guard_rejects_second_renderer_in_helpers() -> None:
    """A second print_version definition in _helpers.py must be caught."""
    path = "src/apm_cli/commands/_helpers.py"
    source = _source(path)
    old = "from ..version_output import print_version  # noqa: F401 -- compatibility re-export"
    new = (
        "from ..version_output import print_version as _canonical_print_version"
        "  # noqa: F401\n\n\n"
        "def print_version(ctx, param, value):\n"
        '    """Local override."""\n'
        "    _canonical_print_version(ctx, param, value)\n"
    )
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (_VR_RULE,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(v.rule_id == _VR_RULE for v in report.violations)


# ---------------------------------------------------------------------------
# Targeted proxy-route equivalence mutations (#3657)
# ---------------------------------------------------------------------------

_HOST_CRED_RULE = "transport-platform-host-credential-resolution"


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/drift.py",
            "    return ArtifactoryRouter.routes_to_locked_proxy(dep_ref, locked_dep)",
            "    return bool(getattr(locked_dep, 'registry_prefix', None))",
        ),
        (
            "src/apm_cli/deps/artifactory_orchestrator.py",
            "        target = cls.routing_target(dep_ref)",
            "        target = (locked_dep.host, locked_prefix, 'https', True)",
        ),
        (
            "src/apm_cli/install/artifactory_resolver.py",
            "def _resolve_artifactory_boundary(",
            "def _proxy_routing_target(dep_ref):\n    return None\n\n\n"
            "def _resolve_artifactory_boundary(",
        ),
    ],
    ids=["drift-local-predicate", "router-skips-routing-target", "resolver-private-copy"],
)
def test_host_credential_guard_rejects_proxy_route_bypass(path: str, old: str, new: str) -> None:
    """Proxy-route equivalence must reuse ArtifactoryRouter.routing_target."""
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (_HOST_CRED_RULE,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(v.rule_id == _HOST_CRED_RULE for v in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/phases/policy_target_check.py",
            "effective_target=team.canonical_targets,",
            'effective_target=getattr(ctx.apm_package, "target", None),',
            id="install-gate-raw-manifest",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/command.py",
            "effective_target=target_decision.canonical_targets,",
            "effective_target=target_decision.value,",
            id="mcp-install-raw-selection",
        ),
        pytest.param(
            "src/apm_cli/install/bundle_admission.py",
            "effective_target=target_decision.canonical_targets,",
            "effective_target=[resolved.name for resolved in targets],",
            id="local-bundle-raw-names",
        ),
        pytest.param(
            "src/apm_cli/core/target_detection.py",
            "def canonical_policy_target_name(value: str | None) -> str | None:",
            "def normalize_policy_targets(value):\n    return value\n\n\n"
            "def canonical_policy_target_name(value: str | None) -> str | None:",
            id="sibling-normalizer",
        ),
    ],
)
def test_policy_target_projection_guard_rejects_raw_selections(
    path: str, old: str, new: str
) -> None:
    """Every compilation-target policy seam judges the canonical projection (#3732)."""
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    rule_id = "registry_delegation.policy_target_projection"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/summary.py",
            "from apm_cli.utils.themed_console import _rich_blank_line",
            "import apm_cli.commands._helpers\n"
            "from apm_cli.utils.themed_console import _rich_blank_line",
            id="plain-import-of-commands",
        ),
        pytest.param(
            "src/apm_cli/commands/_helpers.py",
            "from ..models.manifest_bootstrap import bootstrap_config as _get_bootstrap_config\n",
            "def _get_bootstrap_config(*args, **kwargs):\n    return {}\n",
            id="retired-bootstrap-writer-redefined",
        ),
    ],
)
def test_install_layering_guard_rejects_bypasses(path: str, old: str, new: str) -> None:
    """install/** never imports apm_cli.commands, in any import form (#3879)."""
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    rule_id = "registry_delegation.install_layering"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/policy/policy_checks.py",
            "    manifest_decision = audited_team_decision(project_root, manifest)\n",
            '    raw_target = (raw_yml or {}).get("target")\n'
            "    manifest_decision = audited_team_decision(project_root, manifest)\n",
            id="audit-raw-get",
        ),
        pytest.param(
            "src/apm_cli/install/phases/policy_target_check.py",
            "    target_decision = policy_decision(ctx, ctx.target_decision)\n",
            "    target_decision = policy_decision(ctx, ctx.target_decision)\n"
            '    config_target = getattr(ctx.apm_package, "target", None)\n',
            id="install-gate-getattr",
        ),
        pytest.param(
            "src/apm_cli/commands/compile/cli.py",
            "        if isinstance(config_target, list) and len(config_target) == 1:\n",
            "        config_target = parse_targets_field({})\n"
            "        if isinstance(config_target, list) and len(config_target) == 1:\n",
            id="compile-reparse",
        ),
        pytest.param(
            "src/apm_cli/policy/parser.py",
            "# architecture-authority-exempt: policy-schema",
            "# architecture-authority-exempt: anything-goes",
            id="unknown-exemption-concept",
        ),
        pytest.param(
            "src/apm_cli/models/manifest_bootstrap.py",
            '        apm_yml_data["targets"] = list(config["targets"])\n',
            '        apm_yml_data["targets"] = list(config["targets"])\n'
            "        leaked = package.targets\n",
            id="exempt-block-does-not-cover-nested-read",
        ),
        pytest.param(
            "src/apm_cli/bundle/local_bundle.py",
            '    target = pack.get("target")  # architecture-authority-exempt: bundle-pack-metadata\n',
            '    target = pack.get("target")  # architecture-authority-exempt: bundle-pack-metadata\n'
            '    leaked = lockfile.get("targets")\n',
            id="trailing-marker-does-not-cover-next-line",
        ),
        pytest.param(
            "src/apm_cli/install/target_filter.py",
            '    package = getattr(package_source, "package", package_source)\n',
            '    package = getattr(package_source, "package", package_source)\n'
            "    if package.targets:\n"
            "        # architecture-authority-exempt: bootstrap-writer\n"
            "        pass\n",
            id="body-marker-does-not-cover-header",
        ),
        pytest.param(
            "src/apm_cli/install/target_filter.py",
            '    package = getattr(package_source, "package", package_source)\n',
            '    package = getattr(package_source, "package", package_source)\n'
            '    raw_targets = package_source["targets"]\n',
            id="raw-subscript",
        ),
        pytest.param(
            "src/apm_cli/install/target_filter.py",
            '    package = getattr(package_source, "package", package_source)\n',
            '    package = getattr(package_source, "package", package_source)\n'
            '    declared = "targets" in vars(package)\n',
            id="raw-key-test",
        ),
        pytest.param(
            "src/apm_cli/install/target_filter.py",
            '    package = getattr(package_source, "package", package_source)\n',
            '    package = getattr(package_source, "package", package_source)\n'
            '    raw_targets = dict(vars(package)).pop("targets", None)\n',
            id="raw-pop",
        ),
        pytest.param(
            "src/apm_cli/install/pipeline.py",
            "import builtins\n",
            "import builtins\n\n_NOTICE = \"apm.yml uses the deprecated 'target:' key.\"\n",
            id="deprecation-warning-outside-owner",
        ),
        pytest.param(
            "src/apm_cli/models/manifest_targets.py",
            "    replacement = declaration.targets_replacement(user_scope=user_scope)\n",
            "    replacement = tuple(declaration.authored_names())\n",
            id="warning-bypasses-replacement-owner",
        ),
        pytest.param(
            "src/apm_cli/install/pipeline.py",
            "import builtins\n",
            "import builtins\n\n\ndef targets_replacement(value):\n    return value\n",
            id="second-target-replacement-mapping",
        ),
        pytest.param(
            "src/apm_cli/models/manifest_targets.py",
            "            return rewrite_target_names(self) or ()\n",
            "            return tuple(self.canonical) or ()\n",
            id="warning-suggestion-bypasses-rewrite-mapping",
        ),
        pytest.param(
            "src/apm_cli/commands/init.py",
            "rewrite_target_names(ManifestTargetDeclaration.from_mapping(data, apm_yml_path))",
            "ManifestTargetDeclaration.from_mapping(data, apm_yml_path).selection",
            id="reinit-bypasses-rewrite-mapping",
        ),
        pytest.param(
            "src/apm_cli/install/phases/finalize.py",
            "declaration.targets_replacement(user_scope=True, adding=tuple(undeclared))",
            "tuple(undeclared)",
            id="compile-hint-bypasses-replacement-owner",
        ),
        pytest.param(
            "src/apm_cli/commands/init.py",
            "    apm_yml_path = manifest_file(project_root)\n",
            "    apm_yml_path = manifest_file(project_root)\n"
            "    _names = ManifestTargetDeclaration().authored_names()\n",
            id="authored-names-outside-rewrite-owner",
        ),
        pytest.param(
            "src/apm_cli/models/manifest_bootstrap.py",
            "    verify_rewritten_manifest(out_file, content)\n",
            "    pass\n",
            id="scaffold-writes-unverified-rewrite",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/command.py",
            'config["targets"] = list(bootstrap_target_names(supported_runtimes))',
            'config["targets"] = list(supported_runtimes)',
            id="user-manifest-bootstrap-writes-raw-runtimes",
        ),
        pytest.param(
            "src/apm_cli/commands/init.py",
            "targets = option_target_names(target_flag)",
            "targets = list(target_flag or []) or None",
            id="init-target-flag-bypasses-owner",
        ),
        pytest.param(
            "src/apm_cli/install/manifest_helpers.py",
            "return option_target_names(target)",
            "return [target] if isinstance(target, str) else target",
            id="package-bootstrap-bypasses-owner",
        ),
        pytest.param(
            "src/apm_cli/models/manifest_targets.py",
            "    _refuse_ide_targets(selected)\n",
            "",
            id="mcp-bootstrap-records-ide",
        ),
        pytest.param(
            "src/apm_cli/core/target_detection.py",
            "def normalize_target_list(",
            "def manifest_targets_from_target_option(target):\n"
            "    return target\n\n\n"
            "def normalize_target_list(",
            id="second-target-option-authority-returns",
        ),
        pytest.param(
            "src/apm_cli/commands/install.py",
            "initial_manifest_config = _bootstrap(mcp_manifest_path, supported_runtimes, target, runtime)",
            'initial_manifest_config = {"name": "me", "targets": supported_runtimes}',
            id="install-command-bypasses-bootstrap-owner",
        ),
        pytest.param(
            "src/apm_cli/models/manifest_bootstrap.py",
            "    verify_rewritten_manifest(out_file, content)\n",
            "    if False:\n        verify_rewritten_manifest(out_file, content)\n",
            id="scaffold-verification-made-optional",
        ),
        pytest.param(
            "src/apm_cli/models/manifest_targets.py",
            "def rewrite_target_names(",
            "def _rewrite_target_names_removed(",
            id="declaration-owner-loses-rewrite-mapping",
        ),
    ],
)
def test_manifest_target_declaration_guard_rejects_raw_readers(
    path: str, old: str, new: str
) -> None:
    """Every package-target reader routes through ManifestTargetDeclaration (#3732).

    Every apm.yml target rewrite routes through the one rewrite mapping and
    verifies the rewritten manifest before writing it (#3857).
    """
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    rule_id = "registry_delegation.target_vocabulary"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/models/manifest_io.py",
            "        reject_manifest_anchors(manifest_path, text)\n",
            "",
            id="read-owner-stops-rejecting-anchors",
        ),
        pytest.param(
            "src/apm_cli/models/manifest_io.py",
            "return check_manifest_text(path, Path(path).read_text(",
            "return (lambda text: text)(Path(path).read_text(",
            id="read-skips-manifest-checks",
        ),
        pytest.param(
            "src/apm_cli/models/manifest_targets.py",
            "                return None\n            data = load_manifest(manifest_path)\n",
            "                return None\n            data = load_yaml(manifest_path)\n",
            id="target-declaration-read-bypasses-owner-optional",
        ),
        pytest.param(
            "src/apm_cli/models/manifest_targets.py",
            "    try:\n        data = load_manifest(manifest_path)\n"
            "    except UnicodeDecodeError as exc:\n",
            "    try:\n        data = load_yaml(manifest_path)\n"
            "    except UnicodeDecodeError as exc:\n",
            id="target-declaration-read-bypasses-owner-strict",
        ),
        pytest.param(
            "src/apm_cli/commands/audit.py",
            "        read_manifest_text(manifest_path)\n",
            '        manifest_path.read_text(encoding="utf-8")\n',
            id="audit-skips-manifest-checks",
        ),
        pytest.param(
            "src/apm_cli/utils/yaml_io.py",
            "data, Dumper=_NoAliasSafeDumper,",
            "data, Dumper=yaml.SafeDumper,",
            id="yaml-writer-emits-anchors",
        ),
        pytest.param(
            "src/apm_cli/utils/yaml_io.py",
            "    rt.representer.ignore_aliases = lambda _data: True\n",
            "",
            id="roundtrip-writer-emits-anchors",
        ),
    ],
)
def test_consumer_manifest_guard_rejects_anchor_bypasses(path: str, old: str, new: str) -> None:
    """Every apm.yml read refuses YAML anchors and aliases (req-mf-020(b), #3858)."""
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)
    rule_id = "install-deployment-consumer-manifest-rewrite"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/core/errors.py",
            '        "No harness detected\\n"\n',
            '        "[x] No harness detected\\n"\n',
            id="renderer-embeds-status-symbol",
        ),
        pytest.param(
            "src/apm_cli/core/apm_yml.py",
            "    \"'targets:' in apm.yml is empty\\n\"\n",
            "    \"[x] 'targets:' in apm.yml is empty\\n\"\n",
            id="empty-targets-message-embeds-status-symbol",
        ),
        pytest.param(
            "src/apm_cli/commands/init.py",
            'f"one: {detail.strip()}"',
            "f\"one: {detail.strip().removeprefix('[x] ')}\"",
            id="caller-strips-status-symbol",
        ),
        pytest.param(
            "src/apm_cli/commands/init.py",
            'f"one: {detail.strip()}"',
            "f\"one: {detail.strip().replace('[x] ', '')}\"",
            id="caller-replaces-status-symbol",
        ),
    ],
)
def test_output_diagnostics_guard_keeps_target_errors_plain(path: str, old: str, new: str) -> None:
    """Target error messages carry no status symbol; the CLI owner adds it (#3871)."""
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    rule_id = "registry_delegation.output_diagnostics"
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


# ---------------------------------------------------------------------------
# Console construction, library output and experimental flags (#4089)
# ---------------------------------------------------------------------------


def _assert_only_rule_fires(
    rule_ids: tuple[str, ...], rule_id: str, path: str, old: str, new: str
) -> None:
    """Apply one mutation to *path*; among *rule_ids* only *rule_id* reports it."""
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, rule_ids, source_overrides={path: mutated})
    assert report.failures == ()
    assert {violation.rule_id for violation in report.violations} == {rule_id}
    assert any(violation.path == path for violation in report.violations)


@pytest.mark.parametrize(
    ("rule_id", "path", "old", "new"),
    [
        pytest.param(
            "registry_delegation.console_construction",
            "src/apm_cli/commands/outdated.py",
            "console=new_console(),",
            "console=Console(),",
            id="command-builds-unicode-rich-console",
        ),
        pytest.param(
            "registry_delegation.console_construction",
            "src/apm_cli/commands/outdated.py",
            "from apm_cli.utils.console import new_console\n",
            "from rich.console import Console as new_console\n",
            id="command-imports-rich-console",
        ),
        pytest.param(
            "registry_delegation.console_construction",
            "src/apm_cli/output/formatters.py",
            "            strategy_table = new_table(",
            "            strategy_table = Table(",
            id="formatter-builds-rich-table",
        ),
        pytest.param(
            "registry_delegation.console_construction",
            "src/apm_cli/output/formatters.py",
            "    from rich.text import Text\n",
            "    from rich.text import Text\n    from rich import box\n",
            id="formatter-picks-its-own-box",
        ),
        pytest.param(
            "registry_delegation.output_diagnostics",
            "src/apm_cli/adapters/client/codex.py",
            "            # The integrator's install tree reports success once (#3994, #4089).\n",
            '            print(f"Configured MCP server {config_key!r} for Codex CLI")\n',
            id="adapter-prints-its-own-success",
        ),
        pytest.param(
            "registry_delegation.output_diagnostics",
            "src/apm_cli/adapters/client/hermes.py",
            "from ...core.command_logger import library_logger\n",
            "from ...utils.console import _rich_error as library_logger\n",
            id="adapter-imports-rich-helper",
        ),
        pytest.param(
            "registry_delegation.output_diagnostics",
            "src/apm_cli/core/safe_installer.py",
            'self.logger.error(f"  x {server_ref}: {error}")',
            'click.echo(f"  x {server_ref}: {error}")',
            id="safe-installer-echoes-raw",
        ),
        pytest.param(
            "registry_delegation.experimental_flags",
            "src/apm_cli/core/experimental.py",
            '    "registries": ExperimentalFlag(',
            '    "ghost": ExperimentalFlag(name="ghost", description="x."),\n'
            '    "registries": ExperimentalFlag(',
            id="registered-flag-without-reader",
        ),
        pytest.param(
            "registry_delegation.experimental_flags",
            "src/apm_cli/install/helpers/reconciliation_scope.py",
            "    if diagnostics is None or not diagnostics.verbose:\n",
            "    if diagnostics is None:\n",
            id="inactive-resolver-notice-not-verbose-gated",
        ),
        pytest.param(
            "registry_delegation.experimental_flags",
            "src/apm_cli/commands/audit.py",
            'Used with --ci for policy checks.",',
            'Used with --ci for policy checks. [experimental]",',
            id="ga-policy-help-marked-experimental",
        ),
        pytest.param(
            "registry_delegation.experimental_flags",
            "src/apm_cli/commands/audit.py",
            'help="Scan installed primitives for hidden Unicode, drift, and lockfile/policy violations",',
            'help="Scan installed packages for hidden Unicode characters",',
            id="audit-help-drops-integrity-mode",
        ),
        pytest.param(
            "registry_delegation.experimental_flags",
            "src/apm_cli/core/experimental.py",
            "    del create_config\n",
            "    from apm_cli.config import ensure_config_exists\n\n    ensure_config_exists()\n",
            id="flag-read-creates-config",
        ),
    ],
)
def test_output_owner_guards_catch_bypasses(rule_id: str, path: str, old: str, new: str) -> None:
    """Each owner sub-check catches its bypass, and only its rule fires (#4089)."""
    rule_ids = (
        "registry_delegation.console_construction",
        "registry_delegation.experimental_flags",
        "registry_delegation.output_diagnostics",
    )
    _assert_only_rule_fires(rule_ids, rule_id, path, old, new)


@pytest.mark.parametrize(
    ("rule_id", "path", "old", "new"),
    [
        pytest.param(
            "contracts-tooling-remediation-advice",
            "src/apm_cli/commands/install.py",
            '"config state, or when deployed files do not match the hashes it records "',
            '"config state "',
            id="frozen-help-drops-hash-refusal",
        ),
        pytest.param(
            "contracts-tooling-remediation-advice",
            "src/apm_cli/commands/init.py",
            "    if write:\n        discover_flag = True\n",
            "    if write:\n        pass\n",
            id="init-apply-stops-implying-discover",
        ),
        pytest.param(
            "contracts-tooling-remediation-drift-kinds",
            "src/apm_cli/core/remediation.py",
            '        "orphaned": RESYNC_DEPLOYED,\n',
            "",
            id="drift-kind-orphaned-loses-its-row",
        ),
        pytest.param(
            "contracts-tooling-remediation-part-importers",
            "src/apm_cli/install/local_bundle_handler.py",
            "from ..core.remediation import BUNDLE_INSTRUCTIONS_STAGED",
            "from ..core import remediation_install_policy",
            id="caller-imports-the-catalog-part-module",
        ),
    ],
)
def test_remediation_guards_catch_regressions(rule_id: str, path: str, old: str, new: str) -> None:
    """DX5, DX6, H7 and catalog-part regressions each trip only their own rule (#4090)."""
    rule_ids = (
        "contracts-tooling-remediation-advice",
        "contracts-tooling-remediation-drift-kinds",
        "contracts-tooling-remediation-part-importers",
    )
    _assert_only_rule_fires(rule_ids, rule_id, path, old, new)


# ---------------------------------------------------------------------------
# Helper credential report side doors (#3765)
# ---------------------------------------------------------------------------

_CRED_REPORT_RULE = "transport-platform-credential-report-owner"


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/core/auth.py",
            "        if cred:\n",
            "        if cred:\n            subprocess.run(['git', 'credential', 'approve'])\n",
            id="raw-argv-outside-runner",
        ),
        pytest.param(
            "src/apm_cli/core/auth.py",
            "        if cred:\n",
            "        if cred:\n"
            "            self._token_manager.report_git_helper_credential(cred, accepted=True)\n",
            id="runner-called-outside-chain",
        ),
        pytest.param(
            "src/apm_cli/core/auth_outcome.py",
            "rejection_verified=credential_presented and status == 401,",
            "rejection_verified=credential_presented,",
            id="403-counts-as-verified",
        ),
        pytest.param(
            "src/apm_cli/core/auth_chain.py",
            "    if not _HELPER_REPORTS.decide(key, action, credential.password):\n        return\n",
            "",
            id="no-once-per-key",
        ),
    ],
)
def test_credential_report_guard_rejects_side_doors(path: str, old: str, new: str) -> None:
    """approve/reject stays in the chain owner, once per key, reject only on a 401."""
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (_CRED_REPORT_RULE,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(v.rule_id == _CRED_REPORT_RULE for v in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/factory.py",
            '        if key == "copilot" and not user_scope:\n',
            '        if key == "copilot" and user_scope is None:\n',
            id="factory-stops-routing-project-copilot",
        ),
        pytest.param(
            "src/apm_cli/adapters/client/copilot_project.py",
            'PROJECT_MCP_JSON = ".mcp.json"\n',
            'PROJECT_MCP_JSON = ".github/mcp.json"\n',
            id="project-destination-moves-back-to-github",
        ),
        pytest.param(
            "src/apm_cli/adapters/client/copilot_project.py",
            "class CopilotProjectClientAdapter(ClaudeClientAdapter):\n",
            "class CopilotProjectClientAdapter(CopilotClientAdapter):\n",
            id="project-adapter-drops-shared-claude-shape",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/ownership.py",
            'frozenset({"claude", "copilot"})',
            "frozenset()",
            id="mcp-json-ownership-not-shared",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/integration.py",
            "import builtins\n",
            'import builtins\n\n_LEGACY = ".github/mcp.json"\n',
            id="second-module-names-retired-destination",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/integration.py",
            "    heal_basis = pre_install_lock if pre_install_lock is not None else previous_lock\n",
            "    heal_basis = previous_lock\n",
            id="heal-gate-reads-the-stamped-lock",
        ),
        pytest.param(
            "src/apm_cli/install/service_integration.py",
            "            pre_install_lock=existing_lock,\n",
            "",
            id="install-drops-the-pre-install-lock",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/integration.py",
            "    retired = split_mcp_claims(\n",
            "    retired = RetiredMcpClaims({}, {}) or split_mcp_claims(\n",
            id="bundle-reads-retired-claims-as-live",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/entry_integration.py",
            "        retired = split_mcp_claims(\n",
            "        retired = RetiredMcpClaims({}, {}) or split_mcp_claims(\n",
            id="install-mcp-reads-retired-claims-as-live",
        ),
        pytest.param(
            "src/apm_cli/commands/uninstall/engine.py",
            "    retired = split_mcp_claims(\n",
            "    retired = RetiredMcpClaims({}, {}) or split_mcp_claims(\n",
            id="uninstall-reads-retired-claims-as-live",
        ),
        pytest.param(
            "src/apm_cli/commands/update.py",
            "            pre_install_lock=existing_lock,\n",
            "",
            id="update-drops-the-pre-install-lock",
        ),
    ],
)
def test_copilot_project_mcp_destination_guard_rejects_mutations(
    path: str, old: str, new: str
) -> None:
    """#3866: project copilot MCP goes to the shared workspace-root .mcp.json."""
    rule_id = "mutation_writes.copilot_cli_mcp_paths"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/deps/lockfile.py",
            '            target_subset=canonical_target_subset(data.get("target_subset")),\n',
            '            target_subset=list(data.get("target_subset") or []),\n',
            id="lock-read-skips-target-canonicalisation",
        ),
        pytest.param(
            "src/apm_cli/deps/lockfile.py",
            "            target_subset=canonical_target_subset(dep_ref.target_subset)\n",
            "            target_subset=sorted(dep_ref.target_subset)\n",
            id="lock-write-skips-target-canonicalisation",
        ),
        pytest.param(
            "src/apm_cli/models/dependency/subsets.py",
            "        if canonical_target_name(name) in valid_set:\n"
            "            name = canonical_target_name(name)\n",
            "",
            id="edge-parse-keeps-alias-spelling",
        ),
    ],
)
def test_lock_target_canonicalisation_guard_rejects_mutations(
    path: str, old: str, new: str
) -> None:
    """#3866: lock target names are canonical; a 0.36 lock recording vscode reads as copilot."""
    rule_id = "install-deployment-selection-merge"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/integration/mcp_integrator_install.py",
            "    dep_runtimes = {id(dep): mcp_dependency_runtimes(dep, target_runtimes) for dep",
            "    dep_runtimes = {id(dep): list(target_runtimes) for dep",
            id="install-writes-every-server-to-every-target",
        ),
        pytest.param(
            "src/apm_cli/integration/mcp_integrator_install.py",
            "managed_target_servers[target] &= selected[target]",
            "managed_target_servers[target] &= set(managed_target_servers[target])",
            id="claims-ignore-dependency-targets",
        ),
        pytest.param(
            "src/apm_cli/integration/mcp_integrator_install.py",
            "        transfer_deselected_shared_claims(\n",
            "        (lambda *args, **kwargs: None)(\n",
            id="retarget-drops-shared-file-claim",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/integration.py",
            "admitted = mcp_servers_for_runtime(mcp_deps, owned_target)",
            "admitted = new_mcp_servers",
            id="pruning-ignores-dependency-targets",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/integration.py",
            "mcp_servers_for_runtime(mcp_deps, owned_target, named_only=not flag_narrowed)",
            "mcp_servers_for_runtime([], owned_target, named_only=not flag_narrowed)",
            id="target-scoped-install-retires-other-targets",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/integration.py",
            "target_decision is not None and target_decision.from_flag",
            'target_decision is not None and target_decision.source == "--target flag"',
            id="narrowed-cleanup-keyed-on-display-label",
        ),
        pytest.param(
            "src/apm_cli/install/service_integration.py",
            "mcp_servers_for_runtime(prepared_mcp.dependencies, target)",
            "set(MCPIntegrator.get_server_names(prepared_mcp.dependencies))",
            id="frozen-claims-every-server-on-every-target",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/integration.py",
            "target_decision is not None and target_decision.from_manifest",
            'target_decision is not None and target_decision.source == "apm.yml"',
            id="manifest-drop-keyed-on-display-label",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/integration.py",
            "            stale_for_target |= deselected_mcp_claims(\n",
            "            stale_for_target |= set().union(\n",
            id="owned-path-forks-deselection-algebra",
        ),
    ],
)
def test_mcp_dependency_target_selection_guard_rejects_mutations(
    path: str, old: str, new: str
) -> None:
    """#2606: per-dependency MCP targets route through the one selection owner."""
    rule_id = "mutation_writes.mcp_target_selection"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/exec_gate.py",
            "                status, allowed_types = locked_exec_decision(",
            "                status, allowed_types = package_exec_decision(",
            id="update-probe-reads-verdicts-outside-the-owner",
        ),
        pytest.param(
            "src/apm_cli/install/exec_gate.py",
            "    def for_dependency(\n",
            "    def for_dependency_replay(\n",
            id="unregistered-staleness-reader",
        ),
    ],
)
def test_exec_decision_guard_rejects_second_readers(path: str, old: str, new: str) -> None:
    """#3990/#3991: one owner decides exec status and allowed types; one compares them."""
    rule_id = "install-deployment-executable-trust-context"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/commands/lock.py",
            'require_current_cli(project_root, command="apm lock")',
            'check_current_cli(project_root, command="apm lock")',
            id="command-renders-its-own-refusal",
        ),
        pytest.param(
            "src/apm_cli/deps/lockfile_generator.py",
            "        raise refusal_exit(exc) from exc",
            "        raise RuntimeError(str(exc)) from exc",
            id="gate-skips-the-shared-renderer",
        ),
    ],
)
def test_lockfile_refusal_guard_keeps_one_renderer(path: str, old: str, new: str) -> None:
    """#3967: every command renders the newer-lockfile refusal through one owner."""
    rule_id = "contracts-tooling-lockfile-generator-gate"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/integration/mcp_integrator_install.py",
            "        target_runtimes = filter_excluded_mcp_runtimes(target_runtimes, exclude)\n",
            "        target_runtimes = [rt for rt in target_runtimes if rt != exclude]\n",
            id="project-exclusion-filters-the-raw-spelling",
        ),
        pytest.param(
            "src/apm_cli/integration/mcp_integrator_install.py",
            "        target_runtimes = filter_excluded_mcp_runtimes(target_runtimes, exclude)\n",
            "        exclusions = {exclude}\n"
            "        target_runtimes = filter_excluded_mcp_runtimes(target_runtimes, exclude)\n",
            id="project-exclusion-keeps-a-second-set",
        ),
        pytest.param(
            "src/apm_cli/integration/lsp_integrator.py",
            "            candidates = filter_excluded_mcp_runtimes(candidates, exclude)\n",
            "            candidates = [target for target in candidates if target != exclude]\n",
            id="lsp-exclusion-filters-the-raw-spelling",
        ),
        pytest.param(
            "src/apm_cli/integration/lsp_integrator.py",
            "            candidates = filter_excluded_mcp_runtimes(candidates, exclude)\n",
            "            exclusions = {exclude}\n"
            "            candidates = filter_excluded_mcp_runtimes(candidates, exclude)\n",
            id="lsp-exclusion-keeps-a-second-set",
        ),
    ],
)
def test_exclusion_guard_routes_mcp_and_lsp_through_the_normalizer(
    path: str, old: str, new: str
) -> None:
    """C4 (#3967): MCP and LSP ``--exclude`` read through the one runtime normalizer."""
    rule_id = "mutation_writes.mcp_target_selection"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/commands/install.py",
            "            refusal_exit(e).show()\n",
            "            InstallLogger(verbose=verbose, dry_run=dry_run).error(str(e))\n",
            id="install-renders-the-refusal-on-stdout",
        ),
    ],
)
def test_lockfile_refusal_guard_routes_install_through_the_renderer(
    path: str, old: str, new: str
) -> None:
    """#3967: ``apm install`` renders its newer-lockfile refusal through the shared owner."""
    rule_id = "contracts-tooling-lockfile-generator-gate"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/bundle/packer.py",
            '    write_text_lf(bundle_dir / "apm.lock.yaml", enriched_yaml)',
            '    write_text_lf(bundle_dir / "apm.lock.yaml", yaml.safe_dump(lockfile.to_dict()))',
            id="bundle-lock-from-a-dict-dump",
        ),
        pytest.param(
            "src/apm_cli/bundle/packer.py",
            '    write_text_lf(bundle_dir / "apm.lock.yaml", enriched_yaml)',
            '    shutil.copy2(project_root / "apm.lock.yaml", bundle_dir / "apm.lock.yaml")',
            id="bundle-lock-copied-from-the-project",
        ),
        pytest.param(
            "src/apm_cli/bundle/packer.py",
            '    write_text_lf(bundle_dir / "apm.lock.yaml", enriched_yaml)',
            "    write_text_lf(\n"
            "        bundle_dir / LOCKFILE_NAME, yaml.safe_dump(lockfile.to_dict())\n"
            "    )",
            id="bundle-lock-dict-dump-to-the-name-constant",
        ),
        pytest.param(
            "src/apm_cli/bundle/packer.py",
            '    write_text_lf(bundle_dir / "apm.lock.yaml", enriched_yaml)',
            "    shutil.copy2(get_lockfile_path(project_root), bundle_dir / LOCKFILE_NAME)",
            id="bundle-lock-copied-to-the-name-constant",
        ),
        pytest.param(
            "src/apm_cli/bundle/lockfile_enrichment.py",
            '        data["apm_version"] = installed_apm_version()\n',
            "        pass\n",
            id="bundle-lock-keeps-the-input-stamp",
        ),
    ],
)
def test_bundle_lock_stamp_guard_rejects_other_writers(path: str, old: str, new: str) -> None:
    """#3962: every packed lock names the packer as its generator."""
    rule_id = "contracts-tooling-lockfile-generator-stamp"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/commands/uninstall/engine.py",
            "def _sync_integrations_after_uninstall(",
            "def _survivor_trust(project_root):\n"
            '    return exec_trust_context_for_project(project_root / "apm.yml", policy=None)\n\n\n'
            "def _sync_integrations_after_uninstall(",
            id="unregistered-global-uninstall-caller",
        ),
        pytest.param(
            "src/apm_cli/security/trust.py",
            "                grants_manifest,\n                policy=None,\n",
            '                Path(project_root) / "apm.yml",\n                policy=None,\n',
            id="registered-caller-derives-apm-yml-from-root",
        ),
    ],
)
def test_trust_owner_guard_rejects_root_derived_callers(path: str, old: str, new: str) -> None:
    """#3954/#3986: a caller that derives apm.yml from a root cannot reach the trust owner."""
    rule_id = "install-deployment-executable-trust-context"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(
            "    servers.update(authored)\n",
            "    del authored\n",
            id="root-manifest-declarations-dropped",
        ),
        pytest.param(
            "        if ClientFactory.project_destination_is_root_mcp_json(str(runtime)) is not False:\n",
            "        if True:\n",
            id="any-runtime-claim-hides-root-entries",
        ),
    ],
)
def test_pack_mcp_reads_only_authored_sources(old: str, new: str) -> None:
    """#3966: pack ships apm.yml declarations; only root-destination claims hide root entries."""
    path = "src/apm_cli/core/plugin_manifest.py"
    rule_id = "marketplace-integrations-pack-plugin-manifests"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/template.py",
            "    trust_ctx = exec_trust_context_for_project(\n        manifest_path,\n",
            "    trust_ctx = exec_trust_context_for_project(\n        project_root,\n",
            id="registered-caller-passes-a-root",
        ),
        pytest.param(
            "src/apm_cli/security/executables.py",
            "            scope_manifest_path(project_root, user_scope=user_scope),\n",
            "            Path(project_root),\n",
            id="registered-caller-passes-a-path-built-from-a-root",
        ),
        pytest.param(
            "src/apm_cli/install/exec_gate.py",
            "            manifest, policy=policy, migrate_user_legacy=False\n",
            "            self._project_root, policy=policy, migrate_user_legacy=False\n",
            id="registered-method-passes-its-root-attribute",
        ),
    ],
)
def test_trust_owner_guard_requires_a_manifest_argument(path: str, old: str, new: str) -> None:
    """A8: a registered caller handing the trust owner a directory fails the guard."""
    rule_id = "install-deployment-executable-trust-context"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    clean = run_selected_rules(ROOT, (rule_id,))
    assert not [v for v in clean.violations if v.rule_id == rule_id]
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id
        and violation.path == path
        and "not a directory" in violation.message
        for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/integration/mcp_config_view.py",
            "        and name in deployed\n",
            "",
            id="bundle-claim-without-deployment-receipt",
        ),
        pytest.param(
            "src/apm_cli/policy/policy_checks.py",
            "        mcp_deps = list(view.kept_dependencies())\n",
            "        mcp_deps = manifest.get_all_mcp_dependencies()\n",
            id="audit-policy-judges-only-apm-yml-servers",
        ),
        pytest.param(
            "src/apm_cli/policy/policy_checks.py",
            "        mcp_brought_in_by=mcp_brought_in_by,\n",
            "",
            id="audit-policy-drops-transitive-declarers",
        ),
    ],
)
def test_bundle_baseline_guard_rejects_unjudged_or_unreceipted_servers(
    path: str, old: str, new: str
) -> None:
    """#3989: a bundle: claim needs its receipt, and audit policy judges every kept server."""
    rule_id = "mutation_writes.mcp_declaration_scope"
    assert not run_selected_rules(ROOT, (rule_id,)).violations
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/commands/install.py",
            "                    _bundle_project_root,\n                    user_scope=global_,\n",
            "                    _bundle_project_root,\n                    user_scope=False,\n",
            id="global-bundle-install-reads-cwd-grants",
        ),
        pytest.param(
            "src/apm_cli/install/local_bundle_handler.py",
            "    grants_manifest = scope_manifest_path(project_root, user_scope=user_scope)\n",
            "    grants_manifest = manifest_file(project_root)\n",
            id="bundle-grants-skip-the-scope-owner",
        ),
        pytest.param(
            "src/apm_cli/install/local_bundle_handler.py",
            "def bundle_type_denied(",
            "def _cwd_allow_map(root):\n"
            "    return effective_exec_map_for_project(root, policy=None)\n\n\n"
            "def bundle_type_denied(",
            id="root-wrapper-called-with-a-raw-root",
        ),
    ],
)
def test_bundle_trust_guard_rejects_scope_blind_grants(path: str, old: str, new: str) -> None:
    """#3989: under -g a local bundle reads grants from the user manifest, never the CWD."""
    rule_id = "install-deployment-executable-trust-context"
    assert not [v for v in run_selected_rules(ROOT, (rule_id,)).violations if v.rule_id == rule_id]
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("needle", "path", "old", "new"),
    [
        pytest.param(
            "a",
            "src/apm_cli/core/host_providers.py",
            'return f"https://{url_authority(host)}/api/v3"',
            'return f"https://{host}/api/v3"',
            id="a-raw-host-in-authority-position",
        ),
        pytest.param(
            "b",
            "src/apm_cli/utils/github_host.py",
            "    netloc = url_authority(host, port)\n    # Keep the .git suffix",
            '    netloc = f"{host}:{port}" if port else host\n    # Keep the .git suffix',
            id="b-a-host-port-f-string",
        ),
        pytest.param(
            "c",
            "src/apm_cli/utils/github_host.py",
            "    netloc = url_authority(host, port)\n    # Keep the .git suffix",
            '    netloc = host + ":" + str(port) if port else host\n    # Keep the .git suffix',
            id="c-a-plus-join-of-host-and-port",
        ),
        pytest.param(
            "d",
            "src/apm_cli/core/host_providers.py",
            "(parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)",
            "(parsed.scheme, parsed.hostname, parsed.path, parsed.query, parsed.fragment)",
            id="d-a-reassembled-netloc-the-owner-did-not-format",
        ),
    ],
)
def test_url_authority_guard_catches_each_needle(
    needle: str, path: str, old: str, new: str
) -> None:
    """#7236: each needle family of the URL authority owner rule fires on its own
    mutation, named by its letter, so no family hides behind another."""
    rule_id = "transport-platform-url-authority-owner"
    assert not [v for v in run_selected_rules(ROOT, (rule_id,)).violations if v.rule_id == rule_id]
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id
        and violation.path == path
        and f"itself ({needle});" in violation.message
        for violation in report.violations
    ), [violation.message for violation in report.violations]


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/deps/apm_resolver.py",
            "            refusal = catalog_metadata_refusal(dep_ref, resolved, "
            "self._existing_lockfile)\n",
            "            refusal = None\n",
            id="catalog-metadata-re-read-skips-the-lock-pin",
        ),
        pytest.param(
            "src/apm_cli/drift.py",
            "        and not detect_ref_change(resolved, locked_dep)\n",
            "        and resolved.reference == locked_dep.resolved_ref\n",
            id="pin-comparison-bypasses-the-ref-change-owner",
        ),
        pytest.param(
            "src/apm_cli/install/plan.py",
            "def lockfile_satisfies_manifest(",
            "from apm_cli.drift import MARKETPLACE_CATALOG_METADATA as _METADATA\n\n\n"
            "def lockfile_satisfies_manifest(",
            id="second-catalog-metadata-consumer",
        ),
    ],
)
def test_catalog_metadata_guard_keeps_the_lock_pin(path: str, old: str, new: str) -> None:
    """#3989: a catalog edit cannot silently re-pin a locked server-owning package."""
    rule_id = "marketplace-integrations-locked-evidence"
    assert not run_selected_rules(ROOT, (rule_id,)).violations
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(
            "        drifted, _unresolved = verify_deployed_file_hashes(project_root, lockfile, targets)\n",
            "        drifted, _unresolved = [], []\n",
            id="plain-audit-skips-bundle-hashes",
        ),
    ],
)
def test_drift_reads_bundle_hashes_through_the_deployed_hash_verifier(old: str, new: str) -> None:
    """#3989 P11: plain audit and --ci judge bundle files through one verifier."""
    path = "src/apm_cli/install/drift.py"
    rule_id = "install-deployment-frozen-mutation-eligibility"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule_id for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/nested_packages.py",
            'framed=getattr(locked_dep, "content_hash_framed", True)',
            "framed=True",
            id="locked-row-stream",
        ),
        pytest.param(
            "src/apm_cli/install/sources.py",
            "record_package_digests(ctx, dep_key, local_digests)",
            "ctx.package_hashes[dep_key] = local_digests.framed",
            id="second-recorder",
        ),
        pytest.param(
            "src/apm_cli/install/phases/resolve.py",
            "compute_package_hash(candidate_path, framed=True)",
            "compute_package_hash(candidate_path)",
            id="unnamed-stream",
        ),
        pytest.param(
            "src/apm_cli/install/source_helpers.py",
            'framed = records_framed_content_hashes(getattr(ctx, "existing_lockfile", None))\n    ctx',
            (
                'existing = getattr(ctx, "existing_lockfile", None)\n'
                "    framed = existing is None or existing.framed_content_hashes\n    ctx"
            ),
            id="rederived-stream-rule",
        ),
        pytest.param(
            "src/apm_cli/install/phases/content_hash_stream.py",
            "elif recorded_framed and dep.content_hash_framed:",
            "elif dep.content_hash_framed:",
            id="framed-flag-gate",
        ),
        pytest.param(
            "src/apm_cli/utils/content_hash.py",
            "hasher.update(_frame_entry(relative, data, flag))",
            "hasher.update(data)",
            id="native-pin-unframed",
        ),
        pytest.param(
            "src/apm_cli/utils/content_hash.py",
            "data, mode = _read_native_member(root, relative)",
            "data, mode = (root / relative).read_bytes(), 0",
            id="native-member-unanchored",
        ),
    ],
)
def test_package_content_hash_guard_rejects_second_streams_and_hashers(
    path: str, old: str, new: str
) -> None:
    """Hash framing hardening keeps one hasher, one recorder and the row's stream (#4000)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    rule = "install-deployment-package-content-hash"
    report = run_selected_rules(ROOT, (rule,), source_overrides={path: source.replace(old, new, 1)})
    assert report.failures == ()
    assert any(violation.rule_id == rule for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old"),
    [
        pytest.param(
            "src/apm_cli/adapters/client/base.py",
            "        skip_prompting = MCPClientAdapter._should_skip_env_prompts(env_overrides)\n",
            id="shared-resolver",
        ),
        pytest.param(
            "src/apm_cli/adapters/client/copilot.py",
            "        skip_prompting = self._should_skip_env_prompts(env_overrides)\n",
            id="copilot-resolver",
        ),
    ],
)
def test_each_prompting_adapter_function_asks_the_prompt_owner(path: str, old: str) -> None:
    """An adapter resolver that drops its own gate is refused, even when the module
    still calls the owner elsewhere (#5822 review)."""
    rule_id = "mutation_writes.mcp_env_prompt_owner"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, "        skip_prompting = False\n")
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert {(violation.rule_id, violation.path) for violation in report.violations} == {
        (rule_id, path)
    }


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/mcp/command.py",
            "            enforce_mcp_policy(\n",
            "            run_policy_preflight(\n",
            id="mcp-entry-preflight-outside-commit-gate",
        ),
        pytest.param(
            "src/apm_cli/install/mcp/command.py",
            "        refuse_blocked_mcp(logger, exc)\n",
            "        raise click.exceptions.Exit(1) from None\n",
            id="mcp-entry-own-refusal",
        ),
    ],
)
def test_direct_mcp_entry_judges_policy_through_commit_gate(path: str, old: str, new: str) -> None:
    """``install --mcp`` reaches the commit gate's MCP policy verdict (#4085)."""
    rule_id = "install-deployment-install-commit-order"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert {(violation.rule_id, violation.path) for violation in report.violations} == {
        (rule_id, path)
    }


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/mcp/command.py",
            "    run_service_integrations(\n        command,\n",
            "    MCPIntegrator.install(\n        command,\n",
            id="mcp-entry-installs-outside-service-stage",
        ),
        pytest.param(
            "src/apm_cli/install/service_integration.py",
            '            mcp_entry=getattr(ctx, "mcp_entry", None),\n',
            "            mcp_entry=None,\n",
            id="service-stage-drops-mcp-entry",
        ),
    ],
)
def test_direct_mcp_entry_reaches_install_service_stage(path: str, old: str, new: str) -> None:
    """``install --mcp`` reconciles its server through the install's MCP stage (#4085)."""
    rule_id = "install-deployment-install-entry-routing"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new)
    ast.parse(mutated, filename=path)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})

    assert report.failures == ()
    assert {violation.rule_id for violation in report.violations} == {rule_id}
    assert any(violation.path == path for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "original", "replacement"),
    [
        pytest.param(
            "src/apm_cli/install/phases/post_deps_local.py",
            "        retained_values=frozenset(_kept),\n",
            "        retained_values=frozenset(),\n",
            id="local-content-deleter",
        ),
        pytest.param(
            "src/apm_cli/install/phases/lockfile.py",
            "                retained_values=frozenset(kept_prior_values(self.ctx, prior_files)),\n",
            "                retained_values=frozenset(),\n",
            id="lock-persistence-deleter",
        ),
        pytest.param(
            "src/apm_cli/core/deployment_state.py",
            "        if not intent.authoritative_targets or record.locator.value in intent.retained_values:\n",
            "        if not intent.authoritative_targets:\n",
            id="reconciler-stale-rule",
        ),
    ],
)
def test_every_stale_deleter_consumes_the_skip_set(
    path: str, original: str, replacement: str
) -> None:
    """No deleter computes staleness without the run's skip set (#4230)."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "install-deployment-cleanup-retains-kept-members"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


@pytest.mark.parametrize(
    ("rule_id", "path", "old", "new"),
    [
        pytest.param(
            "install-deployment-bundle-admission-owner",
            "src/apm_cli/install/local_bundle_handler.py",
            "        policy_subjects = bundle_policy_subjects(bundle_info)\n",
            "        policy_subjects = ()\n",
            id="bundle-identity-skips-dependency-deny",
        ),
        pytest.param(
            "install-deployment-bundle-admission-owner",
            "src/apm_cli/bundle/packer.py",
            "    policy_warnings = pack_policy_preflight(Path(project_root), logger)\n",
            "    policy_warnings = []\n",
            id="pack-skips-dependency-policy",
        ),
        pytest.param(
            "install-deployment-bundle-admission-owner",
            "src/apm_cli/bundle/pack_policy.py",
            "    bundled = locked_package_refs(",
            "    bundled = list(",
            id="pack-policy-ignores-locked-packages",
        ),
        pytest.param(
            "install-deployment-bundle-admission-owner",
            "src/apm_cli/install/phases/local_content.py",
            "            if judge_bundle and (refusal := declared_bundle_refusal(local)):\n",
            "            if judge_bundle and (refusal := None):\n",
            id="declared-local-source-skips-bundle-admission",
        ),
        pytest.param(
            "install-deployment-bundle-admission-owner",
            "src/apm_cli/install/phases/local_content.py",
            "    if declared_bundle_refusal(Path(source_dir), warn=False):\n",
            "    if False:\n",
            id="declared-local-reuse-skips-bundle-admission",
        ),
        pytest.param(
            "install-deployment-bundle-admission-owner",
            "src/apm_cli/install/bundle_admission.py",
            "            else bundle_integrity_outcome(info, _run_requires_hashes())\n",
            "            else (None, None)\n",
            id="declared-bundle-refusal-skips-integrity-outcome",
        ),
        pytest.param(
            "install-deployment-bundle-admission-owner",
            "src/apm_cli/install/bundle_admission.py",
            "    errors = verify_bundle_integrity(bundle_info.source_dir, bundle_info.lockfile)\n",
            "    errors = []\n",
            id="bundle-integrity-outcome-skips-verification",
        ),
        pytest.param(
            "install-deployment-bundle-admission-owner",
            "src/apm_cli/install/bundle_admission.py",
            "            refusal, warning = bundle_integrity_outcome(info, require_hashes)\n",
            "            refusal, warning = None, None\n",
            id="locked-local-bundle-report-skips-integrity-outcome",
        ),
        pytest.param(
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_hook_trust.py",
            "    retire_unadmitted_bundle_canvas(\n",
            "    dict(\n",
            id="scope-recheck-skips-bundle-canvas",
        ),
        pytest.param(
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/policy/ci_checks.py",
            "        canvas = unadmitted_bundle_canvas(\n",
            "        canvas = (lambda *a, **k: [])(\n",
            id="audit-skips-bundle-canvas",
        ),
        pytest.param(
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_canvas.py",
            "holding = found.setdefault((slug, True), BundleCanvas(slug, True))",
            "holding = found.setdefault((slug, False), BundleCanvas(slug, False))",
            id="bundle-canvas-ownership-unrecorded",
        ),
        pytest.param(
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_canvas.py",
            "        path = contained_bundle_path(root, value, prefixes)\n",
            "        path = root / rel\n",
            id="bundle-canvas-retire-uncontained",
        ),
        pytest.param(
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_hook_trust.py",
            "        hook_file = bundle_config_path(project_root, value, targets)\n",
            "        hook_file = Path(project_root) / value\n",
            id="bundle-hook-retire-uncontained",
        ),
        pytest.param(
            "install-deployment-local-bundle-hook-trust",
            "src/apm_cli/install/local_bundle_hook_configs.py",
            "    path = contained_bundle_path(project_root, value, prefixes)\n",
            "    path = Path(project_root) / value\n",
            id="bundle-config-resolve-uncontained",
        ),
        pytest.param(
            "install-deployment-executable-trust-context",
            "src/apm_cli/install/local_bundle_canvas.py",
            "package_type_approved(allow_executables, keys, EXEC_TYPE_CANVAS)",
            "package_type_approved(allow_executables, keys, EXEC_TYPE_HOOKS)",
            id="bundle-canvas-approved-as-hooks",
        ),
    ],
)
def test_bundle_policy_and_canvas_gate_routes_are_guarded(
    rule_id: str, path: str, old: str, new: str
) -> None:
    """Local bundle identity, pack and bundle canvas gate, record and re-check route through owners."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


def _assert_no_diagnostics(report: object) -> None:
    """The linter prints no diagnostic line for the run."""
    rendered = render_violations_and_failures(report.violations, report.failures)
    assert rendered == "", rendered


@pytest.mark.parametrize(
    "new",
    [
        pytest.param(
            '        registry.partial(subprocess.run, ["git"])\n',
            id="unrelated-partial-method",
        ),
        pytest.param(
            "        import asyncio\n\n"
            "        probe.spawn = asyncio.create_subprocess_exec\n"
            '        probe.spawn(get_git_executable(), "--version")\n',
            id="exec-alias-spelled-spawn",
        ),
    ],
)
def test_helper_guard_ignores_calls_that_launch_nothing(new: str) -> None:
    """Calls that are not launches, or that launch a resolved path, are never reported."""
    rule_id = "transport-platform-external-executable-owner"
    path = "src/apm_cli/core/legacy_lock_evidence.py"
    old = "        return subprocess.run(\n            [get_git_executable(), *inert_git_args(), *args],"
    source = _source(path)
    assert source.count(old) == 1
    mutated = source.replace(old, new + old, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    _assert_no_diagnostics(report)


_LENS_YAML = "src/apm_cli/lens/readers/sources.py"
_LENS_YAML_OWNER = (
    "    from apm_cli.utils.yaml_io import load_machine_yaml_str\n\n"
    "    return load_machine_yaml_str(text)\n"
)


@pytest.mark.parametrize(
    "new",
    [
        pytest.param(
            "    import yaml\n\n    return yaml.safe_load(text)\n",
            id="lens-yaml-module-call",
        ),
        pytest.param(
            "    from yaml import safe_load\n\n    return safe_load(text)\n",
            id="lens-yaml-imported-name",
        ),
        pytest.param(
            "    import yaml as y\n\n    return y.safe_load(text)\n",
            id="lens-yaml-aliased-module",
        ),
        pytest.param(
            '    import importlib\n\n    return importlib.import_module("yaml").safe_load(text)\n',
            id="lens-yaml-dynamic-import",
        ),
    ],
)
def test_lens_reads_yaml_only_through_the_shared_loader(new: str) -> None:
    """Lens YAML goes through ``utils/yaml_io``; a parser built in lens/ is refused (#5994)."""
    rule_id = "registry_delegation.lens_observation"
    source = (ROOT / _LENS_YAML).read_text(encoding="utf-8")
    assert source.count(_LENS_YAML_OWNER) == 1
    mutated = source.replace(_LENS_YAML_OWNER, new)
    ast.parse(mutated, filename=_LENS_YAML)

    report = run_selected_rules(ROOT, (rule_id,), source_overrides={_LENS_YAML: mutated})

    assert report.failures == ()
    assert {(violation.rule_id, violation.path) for violation in report.violations} == {
        (rule_id, _LENS_YAML)
    }


def test_gemini_npm_launcher_argv_routes_through_the_shared_owner() -> None:
    """#5938: a hand-built Gemini npm argv (Antigravity inherits it) is a bypass."""
    rule_id = "mutation_writes.mcp_package_launcher"
    path = "src/apm_cli/adapters/client/gemini.py"
    source = (ROOT / path).read_text(encoding="utf-8")
    start = source.index('            config["args"] = self._build_non_container_launcher_argv(\n')
    end = source.index('                launcher_prefix=("-y",),\n            )\n', start)
    end += len('                launcher_prefix=("-y",),\n            )\n')
    mutated = (
        source[:start]
        + '            config["args"] = ["-y", package_name] + processed_rt + processed_pkg\n'
        + source[end:]
    )
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule_id,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(
        violation.rule_id == rule_id and violation.path == path for violation in report.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/install/verdict_record.py",
            "_read_nofollow = _core.read_nofollow\n",
            "_read_nofollow = _core.read_nofollow\n"
            "read_nofollow = lambda path: open(path, 'rb').read()  # noqa: E731\n",
            id="shim-binds-a-lambda",
        ),
        pytest.param(
            "src/apm_cli/core/scope.py",
            '_USER_SCOPE_SOURCE_ROOTS = "user-scope-source-roots"\n',
            '_USER_SCOPE_SOURCE_ROOTS = "user-scope-source-roots"\n'
            "installed_record: object = dict\n",
            id="annotated-binding-elsewhere",
        ),
        pytest.param(
            "src/apm_cli/core/scope.py",
            '_USER_SCOPE_SOURCE_ROOTS = "user-scope-source-roots"\n',
            '_USER_SCOPE_SOURCE_ROOTS = "user-scope-source-roots"\n'
            'FROZEN_MANIFEST = "apm-build-manifest.json"\n',
            id="second-build-manifest-name",
        ),
        pytest.param(
            "src/apm_cli/core/scope.py",
            "def get_deploy_root(scope: InstallScope) -> Path:\n",
            "def _frozen_manifest() -> bytes:\n"
            '    return b"{}"\n\n\n'
            "def get_deploy_root(scope: InstallScope) -> Path:\n",
            id="second-build-manifest-reader",
        ),
        pytest.param(
            "src/apm_cli/install/verdict_record.py",
            "FROZEN_MANIFEST = _core.FROZEN_MANIFEST\n",
            'FROZEN_MANIFEST = "apm-build-manifest.json"\n',
            id="shim-redefines-the-manifest-name",
        ),
        pytest.param(
            "src/apm_cli/core/scope.py",
            '_USER_SCOPE_SOURCE_ROOTS = "user-scope-source-roots"\n',
            '_USER_SCOPE_SOURCE_ROOTS = "user-scope-source-roots"\n'
            "try:\n"
            '    FROZEN_MANIFEST = "apm-build-manifest.json"\n'
            "except ImportError:\n"
            "    pass\n",
            id="try-block-manifest-name",
        ),
    ],
)
def test_verdict_core_guard_sees_module_level_bindings(path: str, old: str, new: str) -> None:
    """A record primitive bound at module level (lambda, alias of another callable) is a
    second implementation too, not only a def or class (#6050 G4)."""
    rule = "install-deployment-verdict-core-owner"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule for violation in report.violations)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param(
            "src/apm_cli/core/scope.py",
            "        _record_user_scope_source_root(home)\n",
            "",
            id="source-root-unrecorded",
        ),
        pytest.param(
            "src/apm_cli/integration/base_integrator.py",
            "dirs = [] if is_user_scope_source_root(package_path) else [package_path]",
            "dirs = [package_path]",
            id="glob-scanner-skips-the-predicate",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_integrator.py",
            "if not is_user_scope_source_root(package_path) and hooks_dir.exists():",
            "if hooks_dir.exists():",
            id="hook-scanner-skips-the-predicate",
        ),
        pytest.param(
            "src/apm_cli/install/deployable_source_plan.py",
            "if is_user_scope_source_root(root) or not source_directory(root, on_symlink):",
            "if not source_directory(root, on_symlink):",
            id="direct-match-scanner-skips-the-predicate",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_integrator.py",
            '        hooks_dir = package_path / "hooks"\n',
            '        hooks_dir = package_path / "hooks"\n'
            "        is_user_home = lambda p: p == Path.home()  # noqa: E731\n",
            id="a-second-home-predicate",
        ),
        pytest.param(
            "src/apm_cli/integration/hook_integrator.py",
            "        known = integrator.find_hook_files(package_path)\n",
            '        known = integrator.find_hook_files(Path(os.path.expanduser("~")))\n',
            id="expanduser-root",
        ),
    ],
)
def test_user_scope_source_root_guard_is_closed_world(path: str, old: str, new: str) -> None:
    """HOME's top level is excluded only for the user scope, through one owner predicate that
    every scanner asks and only get_source_root feeds (#6054, #6055)."""
    rule = "install-deployment-user-scope-source-root"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule for violation in report.violations)


def test_verdict_output_judge_has_no_second_matcher() -> None:
    """A record site that matches warning lines itself, outside the owner, is refused (#4977)."""
    rule = "install-deployment-verdict-output-judge"
    path = "src/apm_cli/install/verdict_attest.py"
    old = "def note_run_targets(line: str) -> None:\n"
    new = (
        "def note_run_targets(line: str) -> None:\n"
        "    if vr._WARNING_LINE.match(line):\n"
        "        return\n"
    )
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    ast.parse(mutated, filename=path)
    report = run_selected_rules(ROOT, (rule,), source_overrides={path: mutated})
    assert report.failures == ()
    assert any(violation.rule_id == rule for violation in report.violations)


# -- #6768: extra shapes for guards whose one matrix case is above ---------------


@pytest.mark.parametrize(
    "destinations",
    [
        "                stdout=None,\n                stderr=None,\n",
        "                stdout=sys.stdout,\n                stderr=sys.stderr,\n",
    ],
    ids=["explicit-none", "parent-streams"],
)
def test_explicitly_inherited_child_streams_are_caught(destinations: str) -> None:
    """Copilot :294: naming the inherited destinations still inherits both streams."""
    path = "src/apm_cli/core/token_manager.py"
    original = '                [get_gh_executable(), "auth", "token", "--hostname", host],\n                capture_output=True,\n'
    replacement = (
        '                [get_gh_executable(), "auth", "token", "--hostname", host],\n'
        + destinations
    )
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "transport-platform-inherited-stdio-children"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)


def test_scripts_log_redaction_cannot_drop_the_shared_owner() -> None:
    """Copilot sinks:80: scripts.log masks every resolved credential, not env values only."""
    path = "src/apm_cli/core/script_executors.py"
    original = (
        "    return redact_secrets(mask_known_values(text, credential_env_values(os.environ)))\n"
    )
    replacement = "    return mask_known_values(text, credential_env_values(os.environ))\n"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert source.count(original) == 1
    rule = "transport-platform-resolved-value-sinks"
    report = run_selected_rules(
        ROOT, (rule,), source_overrides={path: source.replace(original, replacement)}
    )
    assert report.failures == ()
    assert any(item.rule_id == rule for item in report.violations)
