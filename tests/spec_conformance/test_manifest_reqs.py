"""Manifest (apm.yml) + scheme + tag + conformance-class tests.

Covers req-mf-001..023, req-ext-001..002, req-sc-001..010,
req-tg-001..009, req-tg-014..015, req-tg-018, req-cf-001..002.

Every requirement is exercised either by (a) schema validation
against shipped fixtures (positive + negative), (b) a verbatim
spec-text grep that detects silent deletion of normative language,
or (c) a real apm_cli loader call where the surface exists.
"""

from __future__ import annotations

import re
import shutil
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import jsonschema
import pytest

from apm_cli.adapters.client.base import MCPClientAdapter
from apm_cli.adapters.client.opencode import OpenCodeClientAdapter
from apm_cli.core.errors import TargetResolutionError
from apm_cli.core.scope import InstallScope
from apm_cli.deps.plugin_parser import normalize_plugin_directory
from apm_cli.install.phases.finalize import _hint_project_compile_needed
from apm_cli.install.target_filter import resolve_effective_package_targets
from apm_cli.integration.agent_integrator import AgentIntegrator
from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.integration.prompt_integrator import PromptIntegrator
from apm_cli.integration.skill_integrator import SkillIntegrator
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.apm_package import APMPackage, PackageInfo
from apm_cli.models.manifest_targets import ManifestTargetDeclaration
from apm_cli.utils.diagnostics import (
    CATEGORY_AGENT_LOSSY_COMPILATION,
    CATEGORY_ERROR,
    CATEGORY_WARNING,
    DiagnosticCollector,
)
from apm_cli.utils.yaml_io import yaml_to_str
from tests.spec_conformance._helpers import (
    assert_spec_contains,
    load_json_fixture,
    load_schema,
    load_yaml_fixture,
    validate_against,
    waive,
)
from tests.spec_conformance._manifest import EDITORS_DRAFT_PATH, SPEC_PATH, V01_SPEC_PATH
from tests.utils.apm_launcher import apm_command
from tests.utils.config_cache import config_cache_for

pytestmark = pytest.mark.component

# --- req-mf-001..005: manifest shape, producer side ---------------------


@pytest.mark.req("req-mf-001")
def test_manifest_required_keys_enforced_by_schema():
    schema = load_schema("manifest-v0.1.41.schema.json")
    assert set(schema["required"]) == {"name", "version"}
    validate_against(
        "manifest-v0.1.41.schema.json", load_yaml_fixture("manifest", "valid-minimal.yml")
    )


@pytest.mark.req("req-mf-002")
def test_manifest_name_is_non_empty_string():
    schema = load_schema("manifest-v0.1.41.schema.json")
    assert schema["properties"]["name"]["type"] == "string"
    assert schema["properties"]["name"]["minLength"] == 1
    doc = load_yaml_fixture("manifest", "valid-minimal.yml")
    assert isinstance(doc["name"], str) and doc["name"]


@pytest.mark.req("req-mf-003")
def test_manifest_missing_name_rejected_by_schema():
    doc = load_yaml_fixture("manifest", "invalid-missing-name.yml")
    with pytest.raises(jsonschema.ValidationError):
        validate_against("manifest-v0.1.41.schema.json", doc)


@pytest.mark.req("req-mf-004")
def test_manifest_version_is_semver_2_0_0():
    schema = load_schema("manifest-v0.1.41.schema.json")
    pattern = schema["properties"]["version"]["pattern"]
    assert "0|[1-9]" in pattern, "version pattern must be semver 2.0.0 grammar"
    assert_spec_contains("semver 2.0.0", "version`")


@pytest.mark.req("req-mf-005")
def test_manifest_target_enum_is_pinned():
    """req-mf-005 says producer MUST reject unknown target values."""
    assert_spec_contains(
        "copilot, claude, cursor, codex, gemini, antigravity, opencode, windsurf, kiro, "
        "grok-build, pi, agent-skills, hermes, grok-bot, all"
    )
    assert_spec_contains("x-[a-z][a-z0-9-]*-[a-z][a-z0-9-]*")


_EDITORS_DRAFT = (
    Path(__file__).resolve().parents[2] / "docs/src/content/docs/specs/openapm-editors-draft.md"
)


def _draft_contains(*needles: str) -> None:
    """Every needle appears in the editor's draft, blockquote prefixes and wrapping ignored."""
    lines = [re.sub(r"^>\s?", "", line) for line in _EDITORS_DRAFT.read_text("utf-8").splitlines()]
    text = " ".join(" ".join(lines).split())
    missing = [n for n in needles if " ".join(n.split()) not in text]
    assert not missing, f"the editor's draft MUST contain: {missing}"


@pytest.mark.req("req-mf-030")
def test_empty_targets_list_is_a_declared_empty_team_in_the_schema():
    """0.1.89: the new resource admits `targets: []`; null and "" stay invalid.

    Amendment 0.1.89 adds req-mf-030 in OpenAPM 1.0.0.

    Behavioral trace for req-mf-030: clauses (a)-(d) and (f) run through the real CLI in
    tests/lifecycle/scenarios/test_team_empty.py. Clause (e), personal output, runs in
    the S4 overlay cells (#6608) of tests/lifecycle/scenarios/test_team_overlay.py:
    test_two_personal_harnesses_both_deploy_beside_an_empty_team_set,
    test_personal_outputs_are_kept_out_of_git_by_one_managed_block,
    test_a_personal_output_never_overwrites_a_tracked_file and
    test_a_tracked_shared_config_withholds_only_that_output.
    """
    empty_team = load_yaml_fixture("manifest", "valid-empty-targets.yml")
    assert empty_team["targets"] == []
    validate_against("manifest-v0.1.89.schema.json", empty_team)
    for invalid in (
        load_yaml_fixture("manifest", "invalid-null-targets.yml"),
        {"name": "blank-targets", "version": "1.0.0", "targets": ""},
    ):
        with pytest.raises(jsonschema.ValidationError):
            validate_against("manifest-v0.1.89.schema.json", invalid)
    # Compatibility: every published resource keeps its bytes and still refuses [].
    for published in (
        "manifest-v0.1.schema.json",
        "manifest-v0.1.41.schema.json",
        "manifest-v0.1.48.schema.json",
    ):
        with pytest.raises(jsonschema.ValidationError):
            validate_against(published, empty_team)
    _draft_contains(
        "an empty list declares no team harness in a project manifest and adds no package-side "
        "restriction in a dependency (see [req-mf-030](#req-mf-030))",
        "empty list under `targets:` in a project manifest as a declared, empty",
        "read the empty list as an omitted field: it MUST NOT select a team",
        "lockfile it writes MUST NOT add a deployed harness output record that",
        "the prior lockfile does not hold, and MUST omit such a field when it",
        "integrity state. (c) It MUST preserve unchanged a deployed harness",
        "team output because a prior lockfile records it, and MUST NOT delete or",
        "records is an explicit, user-invoked operation that removes the last",
        "the evidence of [req-lk-024](/apm/specs/openapm-v01/#req-lk-024), never a lockfile hash alone,",
        "lockfile, and MUST write it only to a path that the project's version",
        "MUST emit a diagnostic naming it. (f) It MUST NOT natively activate a",
        "lockfile requires nothing because of it, and the consumer removes the",
        "otherwise skips its deployment with the req-tg-011 diagnostic. (g)",
        "apply the root-digest drift check of this requirement to the plugin",
        "team target only under clause (d) of [req-mf-030](#req-mf-030) or",
        "project manifest that declares an empty `targets:` list, term (a) is the",
        "consumer MUST reject an empty `targets:` list before any write, with a",
        "records are preserved and migrated under clauses (c) and (d) of",
        "empty `targets:` list states that package's own team choice under",
        "`targets:` list counts as none), a consumer MAY infer an",
        "a null or empty-string `targets:` value, a `targets:` token that is not",
        "consumers built to that text (APM releases before",
        "and clause (c) preserves a prior `native_plugin` record byte for byte;",
        "auto-detection selects no team target for it ([req-mf-030](#req-mf-030)",
        "consumer refuses every project that depends on it. Because an empty",
    )


def _write_manifest(root: Path, body: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = root / "apm.yml"
    manifest.write_text(f"name: probe\nversion: 1.0.0\n{body}", encoding="ascii")
    return manifest


@pytest.mark.req("req-tg-008")
def test_an_empty_targets_list_is_accepted_in_project_and_dependency_manifests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OpenAPM 1.0.0 req-tg-008: an empty `targets:` list is accepted. In a project
    manifest it declares an empty team (term (a) comes from req-mf-030 clause (e)); in a
    dependency package's manifest it adds no package-side restriction."""
    from apm_cli.core.target_detection import resolve_manifest_target_decision

    project = tmp_path / "project"
    manifest = _write_manifest(project, "targets: []\n")
    dependency = project / "apm_modules" / "owner" / "empty-team-pkg"
    dependency_manifest = _write_manifest(dependency, "targets: []\n")
    monkeypatch.chdir(project)

    decision = resolve_manifest_target_decision(
        project, manifest_path=manifest, explicit_target=None, create_config=False
    )
    package = APMPackage.from_apm_yml(dependency_manifest, create_config=False)
    effective = resolve_effective_package_targets(
        [KNOWN_TARGETS["copilot"], KNOWN_TARGETS["claude"]],
        None,
        package,
        DiagnosticCollector(),
        "owner/empty-team-pkg",
    )

    assert decision.value == []
    assert tuple(target.name for target in effective.targets) == ("copilot", "claude")
    assert manifest.read_text(encoding="ascii").endswith("targets: []\n")


@pytest.mark.req("req-tg-008")
@pytest.mark.parametrize(
    "body",
    ["targets: null\n", 'targets: ""\n', "target: []\n", 'target: ""\n'],
    ids=["null-targets", "empty-string-targets", "empty-singular-list", "empty-singular-string"],
)
def test_every_other_empty_target_declaration_is_still_rejected(tmp_path: Path, body: str) -> None:
    """OpenAPM 1.0.0 req-tg-008: only an empty `targets:` list is accepted; a null or
    empty-string `targets:` and an empty singular `target:` stay rejected."""
    from apm_cli.core.target_detection import resolve_manifest_target_decision

    project = tmp_path / "project"
    manifest = _write_manifest(project, body)

    with pytest.raises((ValueError, TargetResolutionError)):
        resolve_manifest_target_decision(
            project, manifest_path=manifest, explicit_target=None, create_config=False
        )

    assert manifest.read_text(encoding="ascii").endswith(body)


@pytest.mark.req("req-tg-008")
@pytest.mark.parametrize("explicit_target", [None, "claude"], ids=["no-flag", "target-flag"])
def test_user_scope_empty_targets_is_rejected_before_any_write(
    tmp_path: Path, explicit_target: str | None
) -> None:
    """Control: at user scope `targets: []` has no team meaning and stays refused
    (amendment 0.1.89 clause (g), editor's draft), even when `-g --target` names a
    harness: the manifest is validated before flag precedence applies."""
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.core.target_detection import resolve_manifest_target_decision

    project = tmp_path / "project"
    project.mkdir()
    user_manifest = tmp_path / "home" / ".apm" / "apm.yml"
    user_manifest.parent.mkdir(parents=True)
    user_manifest.write_text("name: user-scope\nversion: 0.1.0\ntargets: []\n", encoding="ascii")
    before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))

    with pytest.raises(TargetResolutionError):
        resolve_manifest_target_decision(
            project,
            manifest_path=user_manifest,
            explicit_target=explicit_target,
            user_scope=True,
            create_config=False,
        )

    assert sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*")) == before


# --- req-mf-006..013, 016..020: consumer parsing -----------------------


@pytest.mark.req("req-mf-006")
def test_consumer_rejects_missing_source_key():
    doc = load_yaml_fixture("manifest", "invalid-no-source-key.yml")
    with pytest.raises(jsonschema.ValidationError):
        validate_against("manifest-v0.1.41.schema.json", doc)


@pytest.mark.req("req-mf-007")
def test_consumer_apm_source_field_has_supported_shapes():
    schema = load_schema("manifest-v0.1.41.schema.json")
    entry = schema["$defs"]["depEntry"]
    one_of = entry["oneOf"]
    has_string = any(s.get("type") == "string" for s in one_of)
    has_object = any(s.get("type") == "object" for s in one_of)
    assert has_string and has_object, (
        "depEntry MUST permit both string (short-form) and object (table-form)"
    )


@pytest.mark.req("req-mf-008")
def test_consumer_supports_pinned_version():
    schema = load_schema("manifest-v0.1.41.schema.json")
    entry_obj = next(s for s in schema["$defs"]["depEntry"]["oneOf"] if s.get("type") == "object")
    assert "version" in entry_obj["properties"]


@pytest.mark.req("req-mf-009")
def test_consumer_supports_pinned_commit():
    schema = load_schema("manifest-v0.1.41.schema.json")
    entry_obj = next(s for s in schema["$defs"]["depEntry"]["oneOf"] if s.get("type") == "object")
    assert "ref" in entry_obj["properties"], (
        "depEntry MUST permit a `ref` field for commit / branch / tag pins"
    )


@pytest.mark.req("req-mf-010")
def test_consumer_supports_apm_source_short_form_string():
    schema = load_schema("manifest-v0.1.41.schema.json")
    one_of = schema["$defs"]["depEntry"]["oneOf"]
    string_form = next(s for s in one_of if s.get("type") == "string")
    assert string_form.get("minLength", 0) >= 1


def test_consumer_rejects_unknown_source_kind():
    doc = load_yaml_fixture("manifest", "invalid-source-kind.yml")
    with pytest.raises(jsonschema.ValidationError):
        validate_against("manifest-v0.1.41.schema.json", doc)


@pytest.mark.req("req-mf-013")
def test_consumer_supports_local_path_source():
    schema = load_schema("manifest-v0.1.41.schema.json")
    entry_obj = next(s for s in schema["$defs"]["depEntry"]["oneOf"] if s.get("type") == "object")
    assert "path" in entry_obj["properties"]


@pytest.mark.req("req-mf-013")
@pytest.mark.parametrize("reference", ["${EXAMPLE_KEY}", "${env:EXAMPLE_KEY}"])
def test_consumer_renders_opencode_native_environment_references(tmp_path: Path, reference: str):
    """The dispatch matrix uses the active target's native environment syntax."""
    adapter = OpenCodeClientAdapter(project_root=tmp_path)
    rendered = adapter.render_server_config(
        {
            "name": "native-reference",
            "_raw_stdio": {
                "command": "echo",
                "args": [reference],
                "env": {"TOKEN": reference, "STATIC": "literal"},
            },
        }
    )
    assert rendered["command"] == ["echo", "{env:EXAMPLE_KEY}"]
    assert rendered["environment"] == {"TOKEN": "{env:EXAMPLE_KEY}", "STATIC": "literal"}
    assert_spec_contains("`{env:VAR}` for OpenCode")


@pytest.mark.req("req-mf-014")
def test_producer_rejects_non_http_registry_scheme():
    """Schema pattern `^https?://` is the regression handle."""
    schema = load_schema("manifest-v0.1.41.schema.json")
    reg = schema["properties"]["registries"]["additionalProperties"]["oneOf"][1]
    assert reg["properties"]["url"]["pattern"] == "^https?://"
    doc = load_yaml_fixture("manifest", "invalid-registry-scheme.yml")
    with pytest.raises(jsonschema.ValidationError):
        validate_against("manifest-v0.1.41.schema.json", doc)


@pytest.mark.req("req-mf-015")
def test_producer_rejects_unknown_registries_keys():
    schema = load_schema("manifest-v0.1.41.schema.json")
    reg = schema["properties"]["registries"]["additionalProperties"]["oneOf"][1]
    assert reg["additionalProperties"] is False
    doc = load_yaml_fixture("manifest", "invalid-registries-typo.yml")
    with pytest.raises(jsonschema.ValidationError):
        validate_against("manifest-v0.1.41.schema.json", doc)


def _local_package(path: Path, name: str) -> Path:
    path.mkdir(parents=True)
    (path / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="utf-8")
    return path


@pytest.mark.req("req-mf-016")
def test_consumer_recognises_local_path_entries(tmp_path):
    """Clause (a): the seven prefixes and `path:`-only objects are local."""
    from apm_cli.install.phases.local_content import copy_local_dependency
    from apm_cli.models.dependency.reference import DependencyReference

    for entry in ("./a", "../a", "/abs/a", "~/a", ".\\a", "..\\a", "~\\a"):
        assert DependencyReference.is_local_path(entry), entry
    for entry in ("owner/repo", "github.com/owner/repo", "https://h/o/r"):
        assert not DependencyReference.is_local_path(entry), entry
    project = _local_package(tmp_path / "work" / "app", "app")
    _local_package(project / "shared", "shared")
    package = APMPackage.from_mapping(
        {"name": "p", "version": "1.0.0", "dependencies": {"apm": [{"path": "./shared"}]}},
        package_path=project,
    )
    (dependency,) = package.get_apm_dependencies()
    assert dependency.is_local and dependency.local_path == "./shared"

    # A recognised entry is materialized as a local copy, never fetched as a repository.
    target = dependency.get_install_path(project / "apm_modules")
    copy_local_dependency(
        dependency, target, declaring_dir=None, source_root=project, user_scope=False
    )
    assert (target / "apm.yml").exists()
    assert not (target / ".git").exists()


_AHEAD_0193 = pytest.mark.promise("P-SPEC-amendment-0193-local-path-trust")


# Amendment-ahead pin (ruling R-AHEAD): the one cell that asserts what v0.1 refuses
# and proposed 0.1.93 (#2818) admits, so it carries no OpenAPM v0.1 @req marker.
@_AHEAD_0193
def test_consumer_local_path_behaviour_pinned_ahead_of_amendment(tmp_path):
    """req-mf-016 is partial, amendment-ahead of proposed 0.1.93 (#2818): a `path:`
    entry anchored on the root manifest that leaves the project root (`../shared`),
    which the v0.1 text refuses, is admitted and materialized as a local copy."""
    from apm_cli.install.phases.local_content import copy_local_dependency

    project = _local_package(tmp_path / "work" / "app", "app")
    _local_package(tmp_path / "work" / "shared", "shared")
    package = APMPackage.from_mapping(
        {"name": "p", "version": "1.0.0", "dependencies": {"apm": [{"path": "../shared"}]}},
        package_path=project,
    )
    (dependency,) = package.get_apm_dependencies()
    assert dependency.is_local and dependency.local_path == "../shared"

    target = dependency.get_install_path(project / "apm_modules")
    copy_local_dependency(
        dependency, target, declaring_dir=None, source_root=project, user_scope=False
    )
    assert (target / "apm.yml").read_text(encoding="utf-8").startswith("name: shared")
    assert not (target / ".git").exists()


# Proposed amendment 0.1.93 (#2818): no OpenAPM v0.1 requirement marker (R-AHEAD).
@_AHEAD_0193
def test_consumer_admits_anchored_sibling_outside_project_root(tmp_path):
    """Clauses (b) and (c): anchors are the declaring manifest, not the root."""
    from apm_cli.install.phases.local_content import copy_local_dependency
    from apm_cli.models.dependency.reference import DependencyReference

    app = _local_package(tmp_path / "work" / "app", "app")
    _local_package(tmp_path / "work" / "shared-skills", "shared-skills")
    libs_a = _local_package(tmp_path / "libs" / "a", "a")
    _local_package(tmp_path / "libs" / "b", "b")
    modules = app / "apm_modules"

    direct = DependencyReference.parse("../shared-skills")
    target = direct.get_install_path(modules)
    assert (
        copy_local_dependency(direct, target, declaring_dir=None, source_root=app, user_scope=False)
        is None
    )
    assert (target / "apm.yml").read_text(encoding="utf-8").startswith("name: shared-skills")

    # A transitive `../b` anchors on its declaring package at every scope (#4153),
    # never on the project root, where `../b` does not exist.
    for user_scope in (False, True):
        transitive = DependencyReference.parse("../b")
        target = modules / f"transitive-{user_scope}"
        assert (
            copy_local_dependency(
                transitive,
                target,
                declaring_dir=libs_a,
                source_root=app,
                user_scope=user_scope,
            )
            is None
        )
        assert (target / "apm.yml").read_text(encoding="utf-8").startswith("name: b")

    missing = DependencyReference.parse("../missing")
    failure = copy_local_dependency(
        missing,
        modules / "missing",
        declaring_dir=None,
        source_root=app,
        user_scope=False,
    )
    assert failure is not None and "../missing" in failure


# Proposed amendment 0.1.93 (#2818): no OpenAPM v0.1 requirement marker (R-AHEAD).
@_AHEAD_0193
def test_consumer_refuses_unanchored_relative_entry_at_user_scope(tmp_path, monkeypatch):
    """Clause (d): no implicit anchor at user scope; absolute stays admitted."""
    from apm_cli.deps.path_anchoring import USER_SCOPE_RELATIVE_PATH_ERROR
    from apm_cli.install.phases.local_content import copy_local_dependency
    from apm_cli.models.dependency.reference import DependencyReference

    user_dir = tmp_path / "home" / ".apm"
    user_dir.mkdir(parents=True)
    _local_package(tmp_path / "home" / "child", "child")
    monkeypatch.chdir(user_dir)
    relative = DependencyReference.parse("../child")
    target = user_dir / "apm_modules" / "child"
    failure = copy_local_dependency(
        relative, target, declaring_dir=None, source_root=user_dir, user_scope=True
    )
    assert failure == f"../child -- {USER_SCOPE_RELATIVE_PATH_ERROR}"
    assert not target.exists()

    absolute = DependencyReference.parse((tmp_path / "home" / "child").as_posix())
    assert (
        copy_local_dependency(
            absolute, target, declaring_dir=None, source_root=user_dir, user_scope=True
        )
        is None
    )


# Proposed amendment 0.1.93 (#2818): no OpenAPM v0.1 requirement marker (R-AHEAD).
@_AHEAD_0193
def test_consumer_contains_remote_declared_paths_in_repository(tmp_path, capsys):
    """Clause (e)(2): a git declarer's in-repository path becomes a same-repository
    dependency at its ref; absolute, home-relative and escaping paths are refused."""
    from apm_cli.deps.apm_resolver import APMDependencyResolver
    from apm_cli.models.dependency.reference import DependencyReference

    modules = tmp_path / "apm_modules"
    parent = DependencyReference.parse("microsoft/mono/packages/frontend#feature")
    commit = "a" * 40
    parent.resolved_reference = SimpleNamespace(resolved_commit=commit)
    source = parent.get_install_path(modules)
    source.mkdir(parents=True)
    package = APMPackage(name="frontend", version="1.0.0")
    package.source = "microsoft/mono"
    package.source_path = source
    resolver = APMDependencyResolver(apm_modules_dir=modules)

    sibling = resolver.expand_transitive_declaration(
        parent, package, DependencyReference.parse("../shared")
    )
    assert sibling is not None and not sibling.is_local
    assert (sibling.repo_url, sibling.virtual_path) == ("microsoft/mono", "packages/shared")
    # Fetched at the declarer's resolved commit, never its symbolic selector.
    assert sibling.reference == commit and sibling.reference != parent.reference
    for escaping in ("../../../outside", "/etc/outside", "~/outside"):
        child = DependencyReference.parse(escaping)
        assert resolver.expand_transitive_declaration(parent, package, child) is None
        assert resolver._try_load_dependency_package(child, parent_pkg=package) is None
        assert child.get_unique_key() in resolver._rejected_remote_local_keys
        # The refusal names the declared path and the declaring package.
        captured = capsys.readouterr()
        diagnostic = " ".join((captured.out + captured.err).split())
        assert f"'{escaping}'" in diagnostic and "'frontend'" in diagnostic, diagnostic


# Proposed amendment 0.1.93 (#2818): no OpenAPM v0.1 requirement marker (R-AHEAD).
@_AHEAD_0193
def test_consumer_refuses_every_local_path_a_registry_declarer_names(tmp_path, capsys):
    """Clause (e)(1): a registry declarer's local-path entries are all refused, the
    in-repository sibling as much as an escape; each refusal names the declared path
    and the declaring package, and nothing is read from the consumer filesystem."""
    from apm_cli.deps.apm_resolver import APMDependencyResolver
    from apm_cli.models.dependency.reference import DependencyReference

    modules = tmp_path / "apm_modules"
    parent = DependencyReference(
        repo_url="acme/frontend", reference="1.0.0", source="registry", registry_name="r"
    )
    parent.get_install_path(modules).mkdir(parents=True)
    package = APMPackage(name="frontend", version="1.0.0")
    package.source = "acme/frontend"
    package.source_path = parent.get_install_path(modules)
    _local_package(tmp_path / "shared", "shared")
    resolver = APMDependencyResolver(apm_modules_dir=modules)

    for declared in ("../shared", "./sub", "/etc/outside"):
        child = DependencyReference.parse(declared)
        assert resolver.expand_transitive_declaration(parent, package, child) is None
        assert resolver._try_load_dependency_package(child, parent_pkg=package) is None
        assert child.get_unique_key() in resolver._rejected_remote_local_keys
        captured = capsys.readouterr()
        diagnostic = " ".join((captured.out + captured.err).split())
        assert f"'{declared}'" in diagnostic and "'frontend'" in diagnostic, diagnostic
    assert not (modules / "_local").exists()


# Proposed amendment 0.1.93 (#2818): no OpenAPM v0.1 requirement marker (R-AHEAD).
@_AHEAD_0193
def test_consumer_resolves_marketplace_declared_paths_inside_its_git_source(tmp_path, capsys):
    """Clause (e)(2): a marketplace entry that resolves to a git source is a git
    declarer. Resolution hands the resolver the canonical git reference
    (resolve_marketplace_plugin's dependency_reference), so an in-repository relative
    path becomes a same-repository dependency at the declarer's ref (#5525), and an
    escaping path is refused, naming the path and the declaring package."""
    from apm_cli.deps.apm_resolver import APMDependencyResolver
    from apm_cli.models.dependency.reference import DependencyReference

    modules = tmp_path / "apm_modules"
    resolved = DependencyReference.parse("microsoft/mono/packages/frontend#feature")
    parent = DependencyReference.parse(resolved.to_canonical())
    assert not parent.is_marketplace and not parent.is_local
    commit = "b" * 40
    parent.resolved_reference = SimpleNamespace(resolved_commit=commit)
    source = parent.get_install_path(modules)
    source.mkdir(parents=True)
    package = APMPackage(name="frontend", version="1.0.0")
    package.source = "microsoft/mono"
    package.source_path = source
    resolver = APMDependencyResolver(apm_modules_dir=modules)

    sibling = resolver.expand_transitive_declaration(
        parent, package, DependencyReference.parse("../shared")
    )
    assert sibling is not None and not sibling.is_local
    assert (sibling.repo_url, sibling.virtual_path) == ("microsoft/mono", "packages/shared")
    assert sibling.reference == commit and sibling.reference != parent.reference
    child = DependencyReference.parse("../../../outside")
    assert resolver.expand_transitive_declaration(parent, package, child) is None
    assert resolver._try_load_dependency_package(child, parent_pkg=package) is None
    captured = capsys.readouterr()
    diagnostic = " ".join((captured.out + captured.err).split())
    assert "'../../../outside'" in diagnostic and "'frontend'" in diagnostic, diagnostic


# Proposed amendment 0.1.93 (#2818): no OpenAPM v0.1 requirement marker (R-AHEAD).
@_AHEAD_0193
def test_consumer_contains_symlinks_within_local_package(tmp_path):
    """Clause (f): in-package links copy as content; escaping links fail clean."""
    import os

    from apm_cli.install.phases.local_content import LocalPackageError, materialize_local_package
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.utils.path_security import PathTraversalError

    package = _local_package(tmp_path / "pkg", "pkg")
    (package / "real.md").write_text("inside\n", encoding="utf-8")
    (tmp_path / "secret.md").write_text("outside\n", encoding="utf-8")
    try:
        os.symlink(package / "real.md", package / "alias.md")
    except (OSError, NotImplementedError):
        pytest.skip("platform cannot create symbolic links")
    dependency = DependencyReference.parse((tmp_path / "pkg").as_posix())
    destination = tmp_path / "apm_modules" / "_local" / "pkg"

    materialize_local_package(dependency, destination, tmp_path)
    assert not (destination / "alias.md").is_symlink()
    assert (destination / "alias.md").read_text(encoding="utf-8") == "inside\n"

    os.symlink(tmp_path / "secret.md", package / "leak.md")
    with pytest.raises(PathTraversalError, match="escapes"):
        materialize_local_package(dependency, destination, tmp_path)
    assert not destination.exists()

    (package / "leak.md").unlink()
    os.symlink(tmp_path / "missing.md", package / "broken.md")
    with pytest.raises(PathTraversalError, match="broken"):
        materialize_local_package(dependency, destination, tmp_path)
    assert not destination.exists()

    (tmp_path / "agent.agent.md").write_text("---\nname: a\n---\nbody\n", encoding="utf-8")
    os.symlink(tmp_path / "agent.agent.md", tmp_path / "linked.agent.md")
    single = DependencyReference.parse((tmp_path / "linked.agent.md").as_posix())
    with pytest.raises(LocalPackageError, match="symlink"):
        materialize_local_package(single, tmp_path / "apm_modules" / "single", tmp_path)


# Proposed amendment 0.1.93 (#2818): no OpenAPM v0.1 requirement marker (R-AHEAD).
@_AHEAD_0193
def test_consumer_derives_local_destination_inside_dependency_directory(tmp_path):
    """Clause (g): the destination ignores the source location and stays contained."""
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.utils.path_security import PathTraversalError

    modules = tmp_path / "app" / "apm_modules"
    for entry in ("../../far/away/shared", "/abs/elsewhere/shared"):
        destination = DependencyReference.parse(entry).get_install_path(modules)
        assert destination == modules / "_local" / "shared"
    unsafe = DependencyReference(repo_url="_local/x", local_path="pkg/..", is_local=True)
    with pytest.raises(PathTraversalError):
        unsafe.get_install_path(modules)


# Proposed amendment 0.1.93 (#2818): no OpenAPM v0.1 requirement marker (R-AHEAD).
@_AHEAD_0193
def test_consumer_refuses_two_local_sources_on_one_destination(tmp_path):
    """Clause (g) of proposed 0.1.93: two local entries whose source directories differ
    never share a materialization destination; the refusal names both declared paths,
    and an alias separates them."""
    from apm_cli.models.dependency.materialization import MaterializationSlots
    from apm_cli.models.dependency.reference import DependencyReference

    app = _local_package(tmp_path / "work" / "app", "app")
    _local_package(tmp_path / "work" / "a" / "shared", "shared-a")
    _local_package(tmp_path / "work" / "b" / "shared", "shared-b")
    modules = app / "apm_modules"
    slots = MaterializationSlots(modules, source_root=app)

    first = DependencyReference.parse("../a/shared")
    second = DependencyReference.parse("../b/shared")
    assert first.get_install_path(modules) == second.get_install_path(modules)
    assert slots.claim(first) is None
    refusal = slots.claim(second)
    assert refusal is not None
    assert "../a/shared" in refusal and "../b/shared" in refusal, refusal
    assert "alias:" in refusal, refusal

    aliased = DependencyReference.parse("../b/shared")
    aliased.alias = "shared-b"
    assert slots.claim(aliased) is None
    assert not modules.exists()


def _remote_declarer(tmp_path, source, *, commit=None):
    from apm_cli.deps.apm_resolver import APMDependencyResolver
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.models.dependency.types import GitReferenceType, ResolvedReference

    modules = tmp_path / "apm_modules"
    parent = DependencyReference.parse("microsoft/mono/packages/frontend#feature")
    parent.get_install_path(modules).mkdir(parents=True)
    if commit is not None:
        parent.resolved_reference = ResolvedReference(
            "feature", GitReferenceType.BRANCH, commit, "feature"
        )
    package = APMPackage(name="frontend", version="1.0.0")
    package.source = source
    package.source_path = parent.get_install_path(modules)
    return APMDependencyResolver(apm_modules_dir=modules), parent, package


# Clauses of proposed 0.1.93 (#2818) the CLI met in #6781 (G1, G2, G3); each was a
# strict known cell until that fix.
@_AHEAD_0193
def test_consumer_refuses_local_paths_from_a_declarer_of_unknown_kind(tmp_path, capsys):
    """Clause (e)(4) of proposed 0.1.93: a declarer of any kind other than registry,
    git or a registered local catalog refuses every local-path entry it declares,
    naming the entry. The declarer here resolved a full commit, so only its kind can
    refuse it, and the diagnostic says that kind refused it."""
    from apm_cli.models.dependency.reference import DependencyReference

    resolver, parent, package = _remote_declarer(tmp_path, "microsoft/mono", commit="c" * 40)
    parent.source = "mystery-kind"
    child = DependencyReference.parse("../shared")

    assert resolver._expand_or_reject_remote_parent_local_path(parent, package, child) is None
    captured = capsys.readouterr()
    diagnostic = " ".join((captured.out + captured.err).split())
    assert "'../shared'" in diagnostic, diagnostic
    assert "(reason: unknown-declarer)" in diagnostic, diagnostic


@_AHEAD_0193
def test_consumer_never_fetches_a_same_repo_child_at_a_moving_selector(tmp_path, capsys):
    """Clause (e)(2) of proposed 0.1.93: with no full resolved commit for the
    declarer, the same-repository child is refused, naming the entry, or pinned to a
    full commit; it is never fetched at the declarer's symbolic ref."""
    from apm_cli.deps.revision_pins import is_full_revision_pin
    from apm_cli.models.dependency.reference import DependencyReference

    resolver, parent, package = _remote_declarer(tmp_path, "microsoft/mono")
    sibling = resolver._expand_or_reject_remote_parent_local_path(
        parent, package, DependencyReference.parse("../shared")
    )

    captured = capsys.readouterr()
    diagnostic = " ".join((captured.out + captured.err).split())
    if sibling is None:
        assert "'../shared'" in diagnostic, diagnostic
    else:
        assert is_full_revision_pin(sibling.reference), sibling.reference


@_AHEAD_0193
def test_consumer_refusal_diagnostic_names_no_filesystem_location(tmp_path, capsys):
    """Clause (e) of proposed 0.1.93: a refusal names the declared path and the
    declaring package and never includes a resolved filesystem location."""
    from apm_cli.models.dependency.reference import DependencyReference

    resolver, parent, package = _remote_declarer(tmp_path, "microsoft/mono")
    child = DependencyReference.parse("../../../outside")

    assert resolver._expand_or_reject_remote_parent_local_path(parent, package, child) is None
    captured = capsys.readouterr()
    diagnostic = " ".join((captured.out + captured.err).split())
    assert "'../../../outside'" in diagnostic and "'frontend'" in diagnostic, diagnostic
    for location in {str(tmp_path), str(tmp_path.resolve())}:
        assert location not in diagnostic, diagnostic


@pytest.mark.req("req-mf-017")
def test_producer_publishes_apm_yml_at_repo_root():
    assert_spec_contains("apm.yml")


@pytest.mark.req("req-mf-018")
def test_consumer_restricts_policy_hash_algorithm_to_strong_set():
    schema = load_schema("manifest-v0.1.41.schema.json")
    enum = schema["properties"]["policy"]["properties"]["hash_algorithm"]["enum"]
    assert set(enum) == {"sha256", "sha384", "sha512"}


@pytest.mark.req("req-mf-019")
def test_consumer_supports_default_host_field():
    schema = load_schema("manifest-v0.1.41.schema.json")
    assert "default_host" in schema["properties"]
    doc = load_yaml_fixture("manifest", "x-extension-roundtrip.yml")
    assert doc.get("default_host"), "fixture must exercise default_host"


@pytest.mark.req("req-mf-019")
def test_consumer_resolves_shorthand_against_manifest_default_host(tmp_path, monkeypatch):
    """Shorthand resolves against ``default_host:``; other hosts keep their FQDN."""
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.utils.github_host import manifest_default_host_scope

    monkeypatch.delenv("GITHUB_HOST", raising=False)
    package = APMPackage.from_mapping(
        {
            "name": "p",
            "version": "1.0.0",
            "default_host": "gitlab.com",
            "dependencies": {"apm": ["acme/x", "github.com/acme/y"]},
        },
        package_path=tmp_path,
    )
    shorthand, qualified = package.get_apm_dependencies()
    assert (shorthand.host, shorthand.repo_url) == ("gitlab.com", "acme/x")
    assert (qualified.host, qualified.repo_url) == ("github.com", "acme/y")

    # Omitted: the declared implementation default (GITHUB_HOST, else github.com).
    default = APMPackage.from_mapping(
        {"name": "p", "version": "1.0.0", "dependencies": {"apm": ["acme/x"]}},
        package_path=tmp_path,
    )
    assert default.get_apm_dependencies()[0].host == "github.com"

    # req-mf-009 writer side: only the selected default host is stripped.
    with manifest_default_host_scope("gitlab.com"):
        assert DependencyReference.parse("git@gitlab.com:acme/x.git").to_apm_yml_entry() == (
            "acme/x"
        )
        assert DependencyReference.parse("https://github.com/acme/y").to_apm_yml_entry() == (
            "github.com/acme/y"
        )


@pytest.mark.req("req-mf-020")
def test_consumer_enforces_yaml_safe_subset():
    """Anchors / aliases MUST be rejected by a conforming consumer.

    PyYAML's `safe_load` is permissive of anchors; the spec requires
    additional rejection. The schema cannot enforce this on its own.
    The fixture is committed as a regression handle and the test
    asserts that the spec carries the four clauses verbatim, so the
    authoring panel cannot silently delete the requirement.
    """
    assert_spec_contains("YAML safe", "&anchor", "MUST be rejected", "YAML 1.1 octal")


@pytest.mark.req("req-mf-020")
@pytest.mark.parametrize(
    "text",
    [
        "name: demo\nversion: 1.0.0\nx-shared: &deps [owner/one]\n",
        "name: demo\nversion: 1.0.0\ndependencies:\n  apm: *deps\n",
    ],
    ids=["anchor", "alias"],
)
def test_consumer_rejects_manifest_anchor_and_alias(tmp_path: Path, text: str) -> None:
    """req-mf-020(b): the consumer manifest loader rejects anchors and aliases."""
    from apm_cli.models.manifest_io import ManifestAnchorError

    manifest = tmp_path / "apm.yml"
    manifest.write_text(text, encoding="utf-8")
    with pytest.raises(ManifestAnchorError, match=r"on line [34]\. apm\.yml must not use"):
        APMPackage.from_apm_yml(manifest)


@pytest.mark.req("req-mf-023")
def test_consumer_resolves_runtime_argument_templates_without_secret_leakage():
    """Runtime templates resolve completely and keep secret bytes target-native."""
    assert_spec_contains(
        "every `{name}` occurrence",
        "MUST NOT write a literal unresolved `{name}` template",
        "Secret\nclassification is package-scoped",
        "VS Code secret input\nreference",
    )
    assert (
        MCPClientAdapter._substitute_runtime_variables(
            "{workdir}:{workdir}",
            {"workdir": {"default": "/default"}},
            {"workdir": "/override"},
        )
        == "/override:/override"
    )
    assert (
        MCPClientAdapter._substitute_runtime_variables(
            "{token}:{token}",
            {"token": {"isSecret": True}},
            {"token": "raw-secret"},
            secret_variable_fallbacks={"token": "${input:token}"},
        )
        == "${input:token}:${input:token}"
    )


@pytest.mark.req("req-mf-021")
def test_producer_workspaces_must_not_use_in_v0_1():
    """req-mf-021 forbids workspaces in v0.1."""
    assert_spec_contains("workspaces", "v0.1")


@pytest.mark.req("req-mf-022")
def test_consumer_diagnoses_empty_skill_subset_match(tmp_path: Path) -> None:
    """A stale persisted skill subset must identify the mismatch."""
    skills_dir = tmp_path / "skills"
    available_dir = skills_dir / "available"
    available_dir.mkdir(parents=True)
    (available_dir / "SKILL.md").write_text("# Available", encoding="utf-8")
    diagnostics = DiagnosticCollector()

    SkillIntegrator._error_no_skill_filter_match(
        SkillIntegrator._skill_names_in_directory(skills_dir),
        ("missing",),
        "owner/bundle",
        diagnostics=diagnostics,
    )

    errors = diagnostics.by_category()["error"]
    assert len(errors) == 1
    assert errors[0].package == "owner/bundle"
    assert "Requested: missing" in errors[0].message
    assert "Available: available" in errors[0].message

    empty_diagnostics = DiagnosticCollector()
    SkillIntegrator._error_no_skill_filter_match(
        frozenset(),
        ("missing",),
        "owner/empty-bundle",
        diagnostics=empty_diagnostics,
    )
    empty_errors = empty_diagnostics.by_category()["error"]
    assert len(empty_errors) == 1
    assert empty_errors[0].package == "owner/empty-bundle"
    assert "Available: (none)" in empty_errors[0].message

    assert_spec_contains(
        "a non-empty `skills:` subset",
        "a dependency that exposes selectable",
        "container currently yields zero or more entries",
        "Skill-subset selection for dependencies that expose selectable skills",
        "Selected skill names for dependencies that expose selectable skills",
        "MUST emit a default-visible diagnostic",
        "requested skill names, and the available skill names",
        "MUST fail the install operation",
        "nonzero status",
        "MUST preserve previously deployed skill files",
        "their ownership records",
        "MUST NOT interpret an",
    )


@pytest.mark.req("req-mf-022")
def test_consumer_names_skills_a_plugin_collection_exposes(tmp_path: Path) -> None:
    """The available-names half of req-mf-022 must answer with the real set.

    Section 8.1 counts a plugin collection with a named-skills container
    among the layouts that expose selectable skills. Such a container,
    declared in the plugin manifest, was normalized under its own name --
    one level below the depth enumeration reads -- so a subset that matched
    nothing reported `(none)` as available for a dependency exposing two.
    The diagnostic fired as required and named the wrong set (#2530).
    """
    from apm_cli.models.validation import PackageType

    plugin = tmp_path / "dotnet-advanced"
    plugin_json = plugin / ".claude-plugin" / "plugin.json"
    plugin_json.parent.mkdir(parents=True)
    plugin_json.write_text(
        '{"name": "dotnet-advanced", "version": "1.0.0", "skills": ["./skills/"]}',
        encoding="utf-8",
    )
    for name in ("csharp-scripts", "dotnet-pinvoke"):
        skill = plugin / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")

    normalize_plugin_directory(plugin, plugin_json)

    # The declared container names the skills; it is not itself one.
    normalized = plugin / ".apm" / "skills"
    assert not (normalized / "skills").exists()
    assert (normalized / "csharp-scripts" / "SKILL.md").is_file()

    available = SkillIntegrator.available_skill_names(
        SimpleNamespace(install_path=plugin, package_type=PackageType.MARKETPLACE_PLUGIN)
    )
    assert available == frozenset({"csharp-scripts", "dotnet-pinvoke"})

    diagnostics = DiagnosticCollector()
    SkillIntegrator._error_no_skill_filter_match(
        available,
        ("missing",),
        "acme/dotnet-advanced",
        diagnostics=diagnostics,
    )
    error = diagnostics.by_category()["error"][0]
    assert "Available: csharp-scripts, dotnet-pinvoke" in error.message
    assert "Available: (none)" not in error.message

    assert_spec_contains("with a named-skills container")


@pytest.mark.req("req-pr-006")
def test_plugin_skills_declaration_is_authoritative(tmp_path: Path) -> None:
    """req-pr-006 resolves plugin names from the declaration, not the tree.

    Section 8.1 settles which set that is for a plugin collection: artifacts
    are mapped per the plugin manifest, so the resolved declaration is the
    container of individually addressable entries. Deployment re-derived the
    set from the raw pre-resolution `skills/` directory instead, so a plugin
    declaring one of two sibling skills reported -- and deployed -- both. The
    diagnostic named a skill the consumer had no manifest basis to offer
    (#2537).
    """
    from apm_cli.models.validation import PackageType

    plugin = tmp_path / "selective"
    plugin_json = plugin / ".claude-plugin" / "plugin.json"
    plugin_json.parent.mkdir(parents=True)
    plugin_json.write_text(
        '{"name": "selective", "version": "1.0.0", "skills": ["./skills/declared"]}',
        encoding="utf-8",
    )
    for name in ("declared", "undeclared"):
        skill = plugin / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")

    normalize_plugin_directory(plugin, plugin_json)

    available = SkillIntegrator.available_skill_names(
        SimpleNamespace(install_path=plugin, package_type=PackageType.MARKETPLACE_PLUGIN)
    )
    assert available == frozenset({"declared"})

    diagnostics = DiagnosticCollector()
    SkillIntegrator._error_no_skill_filter_match(
        available,
        ("undeclared",),
        "acme/selective",
        diagnostics=diagnostics,
    )
    error = diagnostics.by_category()[CATEGORY_ERROR][0]
    assert "Available: declared" in error.message
    assert "undeclared" not in error.message.split("Available:")[1]

    assert_spec_contains(
        "Only an omitted",
        "list of strings and replaces that",
        "an explicit empty list contributes no skills",
        "missing, unreadable, malformed, escaping,",
        "Only the resulting names are eligible for enumeration",
    )


@pytest.mark.req("req-mf-024")
def test_consumer_preserves_registry_identity_on_structured_rewrite(monkeypatch):
    """req-mf-024: a registry-sourced (`id:`) entry MUST NOT be silently
    rewritten to `git:` form when persisting a CLI-driven manifest update
    (e.g. an additive `--skill` pin) for the same identity."""
    import apm_cli.config as _conf
    from apm_cli.install.package_resolution import merge_structured_entry_into_current_deps
    from apm_cli.models.dependency.reference import DependencyReference

    monkeypatch.setattr(
        _conf, "_config_cache", config_cache_for({"experimental": {"registries": True}})
    )

    current_deps = [{"id": "acme/demo-pkg", "version": "1.0.0"}]

    with pytest.raises(ValueError, match="already declared as a registry dependency"):
        merge_structured_entry_into_current_deps(
            current_deps,
            {"git": "acme/demo-pkg", "ref": "1.0.0", "skills": ["some-skill"]},
            "acme/demo-pkg",
            "acme/demo-pkg#1.0.0",
            dependency_reference_cls=DependencyReference,
        )
    # Refused before mutation -- original registry-form entry untouched.
    assert current_deps == [{"id": "acme/demo-pkg", "version": "1.0.0"}]

    # A registry-shaped replacement (the correct outcome) is still permitted.
    merge_structured_entry_into_current_deps(
        current_deps,
        {"id": "acme/demo-pkg", "version": "1.0.0", "skills": ["some-skill"]},
        "acme/demo-pkg",
        "acme/demo-pkg#1.0.0",
        dependency_reference_cls=DependencyReference,
    )
    assert current_deps == [{"id": "acme/demo-pkg", "version": "1.0.0", "skills": ["some-skill"]}]

    assert_spec_contains(
        "silently rewrite an existing",
        "implementation MUST reject the update with a diagnostic naming the",
    )


@pytest.mark.req("req-mf-024")
def test_consumer_skill_pin_keeps_registry_entry_despite_host_casing(monkeypatch, tmp_path):
    """req-mf-024: an additive `--skill` pin honors the existing `id:` entry's
    source when only the casing an enterprise default host keeps differs."""
    from apm_cli.commands.install import _resolve_package_references
    from apm_cli.config import _invalidate_config_cache

    (tmp_path / "config.json").write_text(
        '{"experimental": {"registries": true}}', encoding="utf-8"
    )
    monkeypatch.setenv("APM_HOME", str(tmp_path))
    _invalidate_config_cache()
    monkeypatch.setenv("GITHUB_HOST", "ghes.corp.test")
    current_deps = [
        {"id": "Acme/Demo", "registry": "corp", "version": "1.0.0", "skills": ["alpha"]}
    ]

    _, invalid, *_ = _resolve_package_references(
        ["Acme/Demo#1.0.0"],
        current_deps,
        {"acme/demo"},
        skill_subset=("beta",),
        skill_subset_from_cli=True,
    )

    assert invalid == []
    assert current_deps == [
        {"id": "Acme/Demo", "registry": "corp", "version": "1.0.0", "skills": ["alpha", "beta"]}
    ]
    assert_spec_contains(
        "implementation MUST honor the existing entry's source when",
    )


# --- req-ext-001..002 --------------------------------------------------


@pytest.mark.req("req-ext-001")
def test_consumer_preserves_x_extension_keys_on_round_trip():
    doc = load_yaml_fixture("manifest", "x-extension-roundtrip.yml")
    x_keys = [k for k in doc if k.startswith("x-")]
    assert x_keys, "fixture must contain at least one x-* key"
    schema = load_schema("manifest-v0.1.41.schema.json")
    pp = schema.get("patternProperties", {})
    assert any(k.startswith("^x-") for k in pp), (
        "manifest schema MUST declare patternProperties for x-* keys"
    )


@pytest.mark.req("req-ext-002")
def test_spec_reserves_x_prefix_for_vendor_extensions_only():
    assert_spec_contains(
        "MUST NOT define normative keys beginning with the prefix",
        "x-",
    )


# --- req-sc-001..008: scheme / source-control --------------------------


@pytest.mark.req("req-sc-001")
def test_sha256_content_hash_on_deployed_files():
    assert_spec_contains("SHA-256 content hash for every deployed file", "MUST re-verify")


@pytest.mark.req("req-sc-001")
def test_deployed_file_missing_from_deployed_files_is_reported(tmp_path):
    """req-sc-001: "record ... for EVERY deployed file" is half the MUST.

    The re-verification half is scoped to "files present in
    ``deployed_files``", so it can never reach a deployed file the lockfile
    omits: such a file carries no recorded hash, and the audit's scope
    silently narrows to whatever the lockfile happens to list. This binds the
    completeness half to the surface that detects a violation of it, so an
    under-recording lockfile cannot pass silently again (apm#2379).
    """
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.drift import diff_scratch_against_project

    payload = b"deployed by install, claimed by no lockfile entry\n"
    for root in ("scratch", "project"):
        deployed = tmp_path / root / ".apm" / "skills" / "unclaimed.md"
        deployed.parent.mkdir(parents=True, exist_ok=True)
        deployed.write_bytes(payload)

    findings = diff_scratch_against_project(
        tmp_path / "scratch", tmp_path / "project", LockFile(), targets=[]
    )
    assert [(f.kind, f.path) for f in findings] == [("unrecorded", ".apm/skills/unclaimed.md")]


@pytest.mark.req("req-sc-002")
def test_archive_path_traversal_fails_closed():
    assert_spec_contains(
        "reject any archive entry whose extracted path would contain `..`",
        "symbolic or hard link",
        "MUST fail closed",
    )


@pytest.mark.req("req-sc-003")
def test_consumer_resolves_credentials_per_host_class():
    assert_spec_contains(
        "resolve credentials per host class",
        "MUST NOT forward a credential",
        # Cross-host-class redirect drop (round-3 fold):
        "MUST drop the originating Authorization header",
    )


@pytest.mark.req("req-sc-004")
def test_archive_container_size_and_entry_count_capped():
    assert_spec_contains(
        "`application/gzip` over a tar payload (`tar.gz`) or\n`application/zip` (`zip`)",
        "MUST reject any other\narchive container in 1.0.0",
        "100 MB",
        "10,000",
        "counted as\nentries are read",
        # Amendment 0.1.104 (#3110): in-archive links are materialized as copies.
        "any absolute path and any duplicate entry\npath",
        "MUST NOT create a\nsymbolic or hard link",
        "is materialized as a\ncopy of that content at the link's path",
        "caps in (b) and (c) count materialized content",
        "The same limit set, (b) through (d), applies identically to\n`tar.gz` and `zip`.",
    )
    # Amendment 0.1.104 (#3110), adopted for OpenAPM 1.0.0 in the editor's draft (R-6299:
    # OpenAPM v0.1 keeps its bytes): in-archive links are materialized as copies.
    _draft_contains(
        "any absolute path and any duplicate entry path",
        "MUST NOT create a symbolic or hard link",
        "is materialized as a copy of that content at the link's path",
        "caps in (b) and (c) count materialized content",
        "The same limit set, (b) through (d), applies identically to `tar.gz` and `zip`.",
    )


@pytest.mark.req("req-sc-005")
def test_host_class_collapse_constrained_to_psl_or_aliases():
    assert_spec_contains(
        "Public Suffix List",
        "explicit `aliases:` entry",
        "the built-in **GitHub-operated host class**: `github.com` and every\n`*.ghe.com` host",
        "operator names it through the `GITHUB_HOST` setting, never through a\nmanifest.",
        "Basis (c) covers only those hosts; it does\nnot widen (a) or (b) for any other host.",
        "MUST NOT collapse two",
        "configuration signal exercised",
        "under [req-sc-013](#req-sc-013) is not subject to this prohibition",
    )


@pytest.mark.req("req-sc-006")
def test_consumer_rejects_http_registry_url_without_opt_in():
    assert_spec_contains(
        "`http://` scheme as a\nparse-time error",
        "`insecure: true`",
        "loopback",
    )


@pytest.mark.req("req-sc-007")
def test_consumer_redacts_credential_material():
    assert_spec_contains(
        "redact credential material",
        "MUST NOT appear in any user-facing",
        "GITHUB_APM_PAT",
        "MUST refuse to pack",
    )


@pytest.mark.req("req-sc-008")
def test_consumer_should_refuse_credential_on_non_https_git_over_http():
    assert_spec_contains(
        "SHOULD",
        "refuse to attach a credential to a git-over-HTTP fetch",
    )


@pytest.mark.req("req-sc-009")
def test_consumer_must_deny_executable_primitive_without_allowexecutables_approval():
    assert_spec_contains(
        "deny deployment of any executable primitive",
        "allowExecutables",
        "fail closed",
    )


@pytest.mark.req("req-sc-010")
def test_consumer_must_persist_approvals_user_locally_not_in_project_manifest():
    assert_spec_contains(
        "persist per-user approval decisions",
        "isolated from the project manifest",
        "MUST NOT write interactive approval decisions into the project",
    )


@pytest.mark.req("req-sc-011")
def test_consumer_must_resolve_executable_trust_through_deny_wins_precedence():
    # Verbatim single-line substrings of the Section 10.14 normative text
    # (the authored sentences are line-wrapped; these needles fit one line each).
    assert_spec_contains(
        "through a single deny-wins",
        "overrides any project-level or user-level grant for the same package",
        "identical allow-or-deny",
    )


@pytest.mark.req("req-sc-012")
def test_consumer_required_package_audit_asserts_presence_not_deployment():
    assert_spec_contains(
        "evaluates a governance requirement mandating the presence of a package",
        "satisfaction of that requirement from the presence of the package in",
        "distinct from any missing-package violation",
    )


@pytest.mark.req("req-sc-013")
def test_configured_host_class_precedence_is_credential_isolated(monkeypatch):
    import base64

    from apm_cli.core.auth import AuthResolver
    from apm_cli.core.host_providers import classify_host_provider

    host = "ado.corp.example.com"
    ado_pat = "ado-pat-sentinel"
    github_pat = "github-pat-sentinel"
    monkeypatch.setenv("ADO_HOST", host)
    monkeypatch.setenv("GITHUB_HOST", host)
    monkeypatch.setenv("ADO_APM_PAT", ado_pat)
    monkeypatch.setenv("GITHUB_APM_PAT", github_pat)
    monkeypatch.setenv("GITHUB_TOKEN", github_pat)
    monkeypatch.setenv("GH_TOKEN", github_pat)

    provider = classify_host_provider(host)
    assert provider.kind == "ado"
    assert provider.credential_purpose == "ado_modules"

    resolver = AuthResolver()
    context = resolver.resolve(host, org="DefaultCollection", port=8443)
    assert context.source == "ADO_APM_PAT"
    assert context.token == ado_pat
    assert context.host_info.port == 8443
    assert context.host_info.api_base == f"https://{host}:8443"

    env = resolver.git_env_for_context(
        context,
        base_env={
            "GITHUB_APM_PAT": github_pat,
            "GITHUB_TOKEN": github_pat,
            "GH_TOKEN": github_pat,
        },
    )
    assert env["GITHUB_APM_PAT"] == ""
    assert env["GITHUB_TOKEN"] == ""
    assert env["GH_TOKEN"] == ""
    headers = [
        env[f"GIT_CONFIG_VALUE_{index}"]
        for index in range(int(env["GIT_CONFIG_COUNT"]))
        if env[f"GIT_CONFIG_KEY_{index}"] == "http.extraheader"
    ]
    assert len(headers) == 1
    scheme, encoded = headers[0].removeprefix("Authorization: ").split()
    assert scheme == "Basic"
    assert base64.b64decode(encoded).decode() == f":{ado_pat}"
    assert_spec_contains(
        "(a) it MUST select exactly one effective host class",
        "(b) If two or more configuration signals",
        "(c) it MUST resolve, attach, and expose",
        "(d) credential material belonging",
        "(e) An explicit non-default port",
        "MUST NOT be resolved, attached, or inherited",
        "MUST actively suppress ambient credential",
        "redaction obligation of [req-sc-007]",
        "descriptors MAY appear in the diagnostic surface",
        "| **Configuration signal** |",
        "operator overrides to this default assignment",
    )


@pytest.mark.req("req-tg-001")
def test_consumer_target_detection_predicate_binding():
    assert_spec_contains(
        "Auto-detection MUST activate a target",
        "only** when its registered predicate fires",
        "agent-skills",
    )


@pytest.mark.req("req-tg-002")
def test_consumer_deploys_only_under_registered_roots():
    assert_spec_contains(
        "deploy primitives only under the deploy root(s)",
        "No target's\ninstaller MAY write files outside its registered root",
    )


@pytest.mark.req("req-tg-003")
def test_consumer_deploys_skills_to_agents_skills():
    assert_spec_contains(
        ".agents/skills/<name>/SKILL.md",
    )


@pytest.mark.req("req-tg-002")
@pytest.mark.parametrize("scope", [InstallScope.PROJECT, InstallScope.USER])
def test_kiro_prompt_uses_registered_root_and_filename(tmp_path: Path, scope: InstallScope) -> None:
    """The Kiro registry partition applies to both project and user delivery."""
    package_root = tmp_path / "package"
    source = package_root / ".apm/prompts/review.prompt.md"
    source.parent.mkdir(parents=True)
    source_bytes = b"---\nname: not-the-command\ndescription: Review\n---\nReview ${1}\n"
    source.write_bytes(source_bytes)
    package = PackageInfo(
        package=APMPackage(name="prompt-kit", version="1.0.0", package_path=package_root),
        install_path=package_root,
    )
    selected = tmp_path / scope.value
    (selected / ".kiro").mkdir(parents=True)
    unselected = tmp_path / "other/.kiro/prompts/personal.md"
    unselected.parent.mkdir(parents=True)
    unselected.write_bytes(b"Personal prompt\n")

    result = PromptIntegrator().integrate_prompts_for_target(
        KNOWN_TARGETS["kiro"].for_scope(scope), package, selected
    )

    deployed = selected / ".kiro/prompts/review.md"
    assert result.files_integrated == 1
    assert result.target_paths == [deployed]
    assert deployed.read_bytes() == b"Review ${1}\n"
    assert sorted(path.name for path in deployed.parent.iterdir()) == ["review.md"]
    assert list(unselected.parent.iterdir()) == [unselected]
    assert unselected.read_bytes() == b"Personal prompt\n"
    assert source.read_bytes() == source_bytes


@pytest.mark.req("req-tg-004")
def test_consumer_routes_vendor_target_identifiers_to_handlers():
    assert_spec_contains(
        "x-[a-z][a-z0-9-]*-[a-z][a-z0-9-]*",
        "MUST route detection",
        "MUST NOT silently",
    )


@pytest.mark.req("req-tg-005")
def test_consumer_deploys_antigravity_rules_with_expected_dedup():
    # Needles updated for the 0.1.56 amendment (issue #3472) and 0.1.80 (issue #5551): `globs` is one
    # comma-separated double-quoted string and unscoped rules carry
    # `trigger: always_on`. The deduplication-scope needles are unchanged.
    assert_spec_contains(
        "For the `antigravity` target, instruction rules MUST be written under",
        "`.agents/rules/<name>.md`",
        "`trigger: glob` plus a `globs` field",
        "emitted as a single YAML double-quoted string scalar",
        "`globs` MUST NOT be emitted as a YAML",
        "carry a frontmatter block declaring `trigger: always_on`",
        "universal pattern when it contains exactly one pattern and that pattern,",
        "two or more patterns is never a sole universal pattern",
        "compared before the re-encoding below, is exactly the string `**`",
        "names derive from the currently-resolved",
        "MUST NOT be treated as a deployed rule and MUST NOT",
    )


@pytest.mark.req("req-tg-005")
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "---\napplyTo: '*.py'\n---\n\nBody\n",
            {"trigger": "glob", "globs": "*.py"},
        ),
        (
            "---\napplyTo:\n  - '**/app/services/**'\n  - '**/app/jobs/**'\n---\n\nBody\n",
            {"trigger": "glob", "globs": "**/app/services/**, **/app/jobs/**"},
        ),
        (
            "---\napplyTo: '**/app/services/**, **/app/jobs/**'\n---\n\nBody\n",
            {"trigger": "glob", "globs": "**/app/services/**, **/app/jobs/**"},
        ),
        (
            "---\ndescription: General development principles\n---\n\nBody\n",
            {"trigger": "always_on"},
        ),
        # A single universal pattern is an always-on rule (0.1.80, issue #5551).
        ("---\napplyTo: '**'\n---\n\nBody\n", {"trigger": "always_on"}),
        ("---\napplyTo: '**/*'\n---\n\nBody\n", {"trigger": "always_on"}),
        ("---\napplyTo: ['**']\n---\n\nBody\n", {"trigger": "always_on"}),
        ("---\napplyTo: '**,'\n---\n\nBody\n", {"trigger": "always_on"}),
        ("---\napplyTo: ' **/* '\n---\n\nBody\n", {"trigger": "always_on"}),
        # Two or more patterns are never a sole universal pattern (0.1.80).
        ("---\napplyTo: '**, **'\n---\n\nBody\n", {"trigger": "glob", "globs": "**, **"}),
        ("---\napplyTo: '**, **/*'\n---\n\nBody\n", {"trigger": "glob", "globs": "**, **/*"}),
        # A universal pattern beside another pattern stays a glob rule.
        ("---\napplyTo: '**, *.py'\n---\n\nBody\n", {"trigger": "glob", "globs": "**, *.py"}),
        # Zero-pattern boundary: separators-only and empty sequence.
        ("---\napplyTo: ','\n---\n\nBody\n", {"trigger": "always_on"}),
        ("---\napplyTo: []\n---\n\nBody\n", {"trigger": "always_on"}),
        # Brace alternation commas are not separators and stay bare.
        (
            "---\napplyTo: 'src/**/*.{ts,tsx}'\n---\n\nBody\n",
            {"trigger": "glob", "globs": "src/**/*.{ts,tsx}"},
        ),
        # An author-escaped top-level comma keeps its `\,` escape.
        (
            '---\napplyTo: "a\\\\,b, c"\n---\n\nBody\n',
            {"trigger": "glob", "globs": "a\\,b, c"},
        ),
        # An author-escaped literal backslash is re-encoded as two backslashes.
        (
            "---\napplyTo: 'a\\\\b'\n---\n\nBody\n",
            {"trigger": "glob", "globs": "a\\\\b"},
        ),
        # Duplicates are retained in declaration order.
        ("---\napplyTo: 'a, a'\n---\n\nBody\n", {"trigger": "glob", "globs": "a, a"}),
    ],
)
def test_consumer_emits_antigravity_rule_frontmatter_per_native_schema(source, expected):
    from apm_cli.integration.instruction_integrator import InstructionIntegrator
    from apm_cli.utils.yaml_io import loads_frontmatter

    rendered = InstructionIntegrator._convert_to_antigravity_rules(source)

    assert loads_frontmatter(rendered).metadata == expected
    assert rendered.endswith("\n\nBody\n")


@pytest.mark.req("req-tg-005")
@pytest.mark.parametrize(
    ("source", "expected_bytes"),
    [
        (
            "---\napplyTo:\n  - '*.py'\n  - 'src/**'\n---\n\n\nBody\n",
            '---\ntrigger: glob\nglobs: "*.py, src/**"\n---\n\nBody\n',
        ),
        (
            "---\ndescription: General\n---\n\nBody\n",
            "---\ntrigger: always_on\n---\n\nBody\n",
        ),
        (
            "---\napplyTo: ['caf\u00e9/**']\n---\n\nBody\n",
            '---\ntrigger: glob\nglobs: "caf\\u00e9/**"\n---\n\nBody\n',
        ),
    ],
)
def test_consumer_emits_antigravity_rule_exact_bytes(source, expected_bytes):
    from apm_cli.integration.instruction_integrator import InstructionIntegrator

    rendered = InstructionIntegrator._convert_to_antigravity_rules(source)

    assert rendered == expected_bytes


@pytest.mark.req("req-tg-018")
@pytest.mark.parametrize(
    ("apply_to", "expected_rule_key"),
    [
        ("applyTo: '**'\n", "alwaysApply: true\n"),
        ("applyTo: '  **  '\n", "alwaysApply: true\n"),
        ("applyTo:\n  - '**'\n", "alwaysApply: true\n"),
        ("applyTo: 'src/**/*.py'\n", "globs: src/**/*.py\n"),
        ("applyTo: 'src/**/*.py, tests/**/*.py'\n", "globs: src/**/*.py, tests/**/*.py\n"),
        ("applyTo:\n  - '**'\n  - 'src/**/*.py'\n", "globs: **, src/**/*.py\n"),
        ("", ""),
        ("applyTo: ''\n", ""),
        ("applyTo:\n", ""),
    ],
    ids=["scalar", "padded", "list", "scoped", "multi", "mixed", "absent", "empty", "null"],
)
def test_consumer_maps_cursor_universal_instruction_to_always_apply(
    apply_to: str, expected_rule_key: str
) -> None:
    from apm_cli.integration.instruction_integrator import InstructionIntegrator

    rendered = InstructionIntegrator._convert_to_cursor_rules(
        f"---\ndescription: Rule\n{apply_to}---\n\nBody\n"
    )

    assert rendered == f"---\ndescription: Rule\n{expected_rule_key}---\n\nBody\n"
    assert_spec_contains(
        "MUST contain `alwaysApply: true` and MUST NOT contain a `globs`\nfield",
        "`**` with scoped patterns, the emitted frontmatter MUST NOT contain\n`alwaysApply`",
        "MUST omit both\n`alwaysApply` and `globs`",
    )


@pytest.mark.req("req-tg-006")
def test_consumer_diagnoses_claude_agent_tools_that_cannot_resolve(tmp_path, capsys):
    """The claude target copies agents verbatim; a ``tools`` allowlist written for
    another harness resolves to nothing in Claude Code, so the restriction is not
    preserved and a default-visible diagnostic is required (#5356)."""
    source = tmp_path / "scoped.agent.md"
    source.write_text(
        "---\nname: scoped\ntools: [bash, view, edit]\n---\nReview changes.\n",
        encoding="utf-8",
    )
    diagnostics = DiagnosticCollector()

    AgentIntegrator._warn_claude_frontmatter(source, diagnostics, "spec-fixture")

    losses = diagnostics.by_category().get(CATEGORY_AGENT_LOSSY_COMPILATION, [])
    assert len(losses) == 1
    assert "scoped.agent.md" in losses[0].message
    assert "field 'tools'" in losses[0].message
    assert "bash, view, edit" in losses[0].message
    assert "narrower access than declared" in losses[0].message
    assert losses[0].detail.startswith("Fix:")
    diagnostics.render_summary()
    output = capsys.readouterr().out
    assert "[!]" in output
    assert "scoped.agent.md" in output
    assert "Fix:" in output

    native = tmp_path / "native.agent.md"
    native.write_text(
        "---\nname: native\ntools: [Read, Grep]\n---\nReview changes.\n", encoding="utf-8"
    )
    silent = DiagnosticCollector()
    AgentIntegrator._warn_claude_frontmatter(native, silent, "spec-fixture")
    assert not silent.by_category().get(CATEGORY_AGENT_LOSSY_COMPILATION)


@pytest.mark.req("req-tg-006")
def test_consumer_diagnoses_lossy_agent_capability_conversion(tmp_path, capsys):
    source = tmp_path / "scoped.agent.md"
    source.write_text(
        "---\nname: scoped\ntools: [read]\n---\nReview changes.\n",
        encoding="utf-8",
    )
    target = tmp_path / "scoped.toml"
    diagnostics = DiagnosticCollector()

    AgentIntegrator._write_codex_agent(
        source,
        target,
        diagnostics=diagnostics,
        package_name="spec-fixture",
    )

    losses = diagnostics.by_category().get(CATEGORY_AGENT_LOSSY_COMPILATION, [])
    assert len(losses) == 1
    assert "scoped.agent.md" in losses[0].message
    assert "field 'tools' was dropped" in losses[0].message
    assert "may inherit all project/session MCP servers" in losses[0].message
    assert losses[0].detail.startswith("Fix:")
    diagnostics.render_summary()
    output = capsys.readouterr().out
    assert "[!]" in output
    assert "scoped.agent.md" in output
    assert "Fix:" in output

    non_mapping = tmp_path / "non-mapping.agent.md"
    non_mapping.write_text(
        "---\n- tools: [read]\n---\nReview changes.\n",
        encoding="utf-8",
    )
    unverified = DiagnosticCollector()
    AgentIntegrator._write_codex_agent(
        non_mapping,
        tmp_path / "non-mapping.toml",
        diagnostics=unverified,
        package_name="spec-fixture",
    )
    warnings = unverified.by_category().get(CATEGORY_WARNING, [])
    assert len(warnings) == 1
    assert "could not be verified" in warnings[0].message

    assert_spec_contains(
        "same\neffective capability ceiling",
        "source agent and each discarded field",
        "may have broader capability access",
        # Spec-guardian fold standardized the visibility term while retaining
        # the parenthetical definition in the normative requirement.
        "default-visible",
        "MUST be rendered before\nthe overall operation returns",
        "does not mandate a nonzero\nexit status",
    )


@pytest.mark.req("req-tg-007")
def test_consumer_emits_project_compile_guidance_for_dependency_instructions(tmp_path):
    apm_modules = tmp_path / "apm_modules"
    instruction_dir = apm_modules / "example" / ".apm" / "instructions"
    instruction_dir.mkdir(parents=True)
    (instruction_dir / "example.instructions.md").write_text(
        "Apply this instruction.\n",
        encoding="ascii",
    )
    target = SimpleNamespace(name="Gemini CLI", compile_family="gemini")
    target.for_scope = MagicMock(return_value=target)
    logger = MagicMock()
    ctx = SimpleNamespace(
        apm_modules_dir=apm_modules,
        dry_run=False,
        installed_count=1,
        logger=logger,
        project_root=tmp_path,
        targets=[target],
    )

    _hint_project_compile_needed(ctx)

    logger.info.assert_called_once_with(
        "Instructions installed for Gemini CLI. Run 'apm compile' to update AGENTS.md / GEMINI.md.",
        symbol="info",
    )
    assert_spec_contains(
        "default-visible, actionable\ndiagnostic",
        "follow-up compilation operation",
        "MUST NOT emit this diagnostic for a dry run",
    )


@pytest.mark.req("req-tg-007")
def test_claude_requires_post_install_compile_for_agents_md(tmp_path):
    """Claude loads always-on instructions from compiled AGENTS.md (#3939)."""
    instruction_dir = tmp_path / "apm_modules" / "example" / ".apm" / "instructions"
    instruction_dir.mkdir(parents=True)
    (instruction_dir / "example.instructions.md").write_text(
        "Apply this instruction.\n", encoding="ascii"
    )
    target = SimpleNamespace(name="Claude Code", compile_family="claude")
    target.for_scope = MagicMock(return_value=target)
    logger = MagicMock()
    ctx = SimpleNamespace(
        apm_modules_dir=tmp_path / "apm_modules",
        dry_run=False,
        installed_count=1,
        logger=logger,
        project_root=tmp_path,
        targets=[target],
    )

    _hint_project_compile_needed(ctx)

    logger.info.assert_called_once_with(
        "Instructions installed for Claude Code. Run 'apm compile' to update AGENTS.md / CLAUDE.md.",
        symbol="info",
    )
    assert_spec_contains("only the applicable root context output\nclasses")


@pytest.mark.req("req-tg-008")
@pytest.mark.parametrize(
    ("declaration", "selection"),
    [
        ({"targets": ["vscode"]}, ["copilot"]),
        ({"targets": ["vscode", "copilot", "claude"]}, ["copilot", "claude"]),
        ({"target": "vscode"}, "copilot"),
    ],
)
def test_vscode_is_a_deprecated_alias_of_copilot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declaration: dict,
    selection: object,
) -> None:
    """0.1.61: `vscode` selects exactly `copilot` (warning text is implementation-specific; see tests/unit)."""
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.models.manifest_targets import reset_manifest_deprecation_warnings

    reset_manifest_deprecation_warnings()
    monkeypatch.chdir(tmp_path)
    package = APMPackage.from_mapping(
        {"name": "app", "version": "1.0.0", **declaration},
        package_path=tmp_path,
        manifest_path=tmp_path / "apm.yml",
        create_config=False,
    )

    assert package.target_declaration.selection == selection
    assert "copilot" in package.target_declaration.canonical
    assert "vscode" not in package.target_declaration.canonical

    with pytest.raises(TargetResolutionError, match="agents"):
        _ = ManifestTargetDeclaration.from_mapping({"targets": ["agents"]}).selection

    assert_spec_contains(
        "The legacy alias `vscode` is deprecated",
        "a conforming consumer MUST treat it exactly as `copilot`",
    )


@pytest.mark.req("req-tg-008")
def test_dependency_vscode_narrows_like_copilot_without_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dependency declaring `targets: [vscode]` deploys to the copilot profile."""
    from apm_cli.models.manifest_targets import reset_manifest_deprecation_warnings

    reset_manifest_deprecation_warnings()
    project = tmp_path / "project"
    dependency = project / "apm_modules" / "owner" / "vscode-pkg"
    dependency.mkdir(parents=True)
    monkeypatch.chdir(project)
    package = APMPackage.from_mapping(
        {"name": "vscode-pkg", "version": "1.0.0", "targets": ["vscode"]},
        package_path=dependency,
        manifest_path=dependency / "apm.yml",
        create_config=False,
    )

    effective = resolve_effective_package_targets(
        [KNOWN_TARGETS["copilot"], KNOWN_TARGETS["claude"]],
        None,
        package,
        DiagnosticCollector(),
        "owner/vscode-pkg",
    )

    assert tuple(target.name for target in effective.targets) == ("copilot",)


_PROPOSED_0187_TARGETS = ("kiro", "grok-build", "pi")


# Amendment-ahead cells (ruling R-AHEAD): they assert what only proposed
# 0.1.87 allows, so they carry no v0.1 req marker.
@pytest.mark.promise("P-OWN-accepted-target-vocabulary")
@pytest.mark.parametrize("name", _PROPOSED_0187_TARGETS)
def test_proposed_canonical_targets_are_accepted_and_restrict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Proposed 0.1.87: `targets: [<name>]` loads and narrows a dependency to exactly it."""
    project = tmp_path / "project"
    dependency = project / "apm_modules" / "owner" / f"{name}-pkg"
    dependency.mkdir(parents=True)
    monkeypatch.chdir(project)
    root = APMPackage.from_mapping(
        {"name": "app", "version": "1.0.0", "targets": [name]},
        package_path=project,
        manifest_path=project / "apm.yml",
        create_config=False,
    )
    assert tuple(root.target_declaration.canonical) == (name,)

    package = APMPackage.from_mapping(
        {"name": f"{name}-pkg", "version": "1.0.0", "targets": [name]},
        package_path=dependency,
        manifest_path=dependency / "apm.yml",
        create_config=False,
    )
    effective = resolve_effective_package_targets(
        [KNOWN_TARGETS[name], KNOWN_TARGETS["claude"]],
        None,
        package,
        DiagnosticCollector(),
        f"owner/{name}-pkg",
    )
    assert tuple(target.name for target in effective.targets) == (name,)
    assert f", {name}, " in EDITORS_DRAFT_PATH.read_text(encoding="utf-8")


@pytest.mark.promise("P-OWN-accepted-target-vocabulary")
@pytest.mark.parametrize("name", _PROPOSED_0187_TARGETS)
def test_proposed_canonical_targets_are_accepted_under_target(name: str) -> None:
    """Proposed 0.1.87: `target: [<name>]` is accepted; an unregistered token is named."""
    from apm_cli.core.target_detection import UnknownTargetValueError

    declaration = ManifestTargetDeclaration.from_mapping({"target": [name]})
    assert tuple(declaration.canonical) == (name,)
    with pytest.raises(UnknownTargetValueError, match=rf"'{name}-unregistered'"):
        _ = ManifestTargetDeclaration.from_mapping({"target": [f"{name}-unregistered"]}).canonical
    assert f", {name}, " in EDITORS_DRAFT_PATH.read_text(encoding="utf-8")


@pytest.mark.promise("P-OWN-accepted-target-vocabulary")
@pytest.mark.parametrize("field", ["target", "targets"])
def test_amendment_ahead_0187_admits_only_its_three_targets(field: str) -> None:
    """Amendment 0.1.87, adopted in OpenAPM 1.0.0, registers exactly three targets.

    The frozen v0.1 canonical set does not name them; the 1.0.0 set does, and APM
    accepts them. Every other unregistered target is still rejected.
    """
    from apm_cli.core.errors import UnknownTargetError
    from apm_cli.core.target_detection import UnknownTargetValueError

    rejected = UnknownTargetValueError if field == "target" else UnknownTargetError
    spec = SPEC_PATH.read_text(encoding="utf-8")
    v01 = V01_SPEC_PATH.read_text(encoding="utf-8")
    for name in _PROPOSED_0187_TARGETS:
        assert f", {name}, " in spec
        assert f", {name}, " not in v01
        assert tuple(ManifestTargetDeclaration.from_mapping({field: [name]}).canonical) == (name,)
    for unknown in ("kiro-next", "grokbuild", "pi2"):
        with pytest.raises(rejected, match=rf"'{unknown}'"):
            _ = ManifestTargetDeclaration.from_mapping({field: [unknown]}).canonical


@pytest.mark.req("req-tg-008")
@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"target": "vscode"}, ("copilot",)),
        ({"targets": ["vscode", "copilot", "claude"]}, ("copilot", "claude")),
        ({"target": ["agents", "claude", "vscode"]}, ("copilot", "claude")),
    ],
)
def test_rewrite_normalises_vscode_to_copilot_keeping_first(fields: dict, expected: tuple) -> None:
    """0.1.61: a rewrite replaces `vscode` (and `agents`) in place and drops duplicates."""
    from apm_cli.models.manifest_targets import rewrite_target_names

    assert rewrite_target_names(ManifestTargetDeclaration.from_mapping(fields)) == expected
    assert_spec_contains("keeping the first occurrence")


@pytest.mark.req("req-tg-008")
def test_dependency_package_targets_are_restriction_only() -> None:
    """Package intent can narrow, but never expand, consumer authorization."""
    active = [KNOWN_TARGETS["claude"], KNOWN_TARGETS["cursor"]]
    claude_package = APMPackage(
        name="claude-hooks",
        version="1.0.0",
        target="claude",
    )

    disjoint = resolve_effective_package_targets(
        active,
        ["cursor"],
        claude_package,
        DiagnosticCollector(),
        "owner/claude-hooks",
    )
    universal = resolve_effective_package_targets(
        active,
        ["cursor"],
        APMPackage(name="universal-hooks", version="1.0.0"),
        DiagnosticCollector(),
        "owner/universal-hooks",
    )

    assert disjoint.targets == ()
    assert tuple(target.name for target in universal.targets) == ("cursor",)
    schema = load_schema("manifest-v0.1.41.schema.json")
    jsonschema.Draft202012Validator.check_schema(schema)
    validate_against(
        "manifest-v0.1.41.schema.json",
        {"name": "claude-hooks", "version": "1.0.0", "targets": ["claude"]},
    )
    validate_against(
        "manifest-v0.1.41.schema.json",
        {"name": "legacy-null", "version": "1.0.0", "target": None},
    )
    with pytest.raises(jsonschema.ValidationError):
        validate_against(
            "manifest-v0.1.41.schema.json",
            {
                "name": "conflicting-hooks",
                "version": "1.0.0",
                "target": "claude",
                "targets": ["cursor"],
            },
        )
    with pytest.raises(jsonschema.ValidationError):
        validate_against(
            "manifest-v0.1.41.schema.json",
            {"name": "blank-target", "version": "1.0.0", "targets": [""]},
        )
    for malformed_token in ("Cursor", "../cursor"):
        with pytest.raises(jsonschema.ValidationError):
            validate_against(
                "manifest-v0.1.41.schema.json",
                {
                    "name": "malformed-target",
                    "version": "1.0.0",
                    "targets": [malformed_token],
                },
            )
    for invalid_fields in (
        {"target": ""},
        {"target": []},
        {"targets": None},
        {"targets": []},
    ):
        with pytest.raises(jsonschema.ValidationError):
            validate_against(
                "manifest-v0.1.41.schema.json",
                {"name": "invalid-target", "version": "1.0.0", **invalid_fields},
            )
    assert_spec_contains(
        "MUST integrate target-scoped primitives only into the",
        "mechanism for (b) is implementation-defined",
        "restriction-only: it MUST NOT activate a target",
        "literal no-restriction sentinel",
        "auto-detectable target set during this intersection",
        "MUST be\nrejected before target-scoped",
        "MUST be reconciled under",
        "[req-lk-021](#req-lk-021)",
        "[req-tg-010](#req-tg-010), [req-tg-011](#req-tg-011),\n"
        "[req-tg-012](#req-tg-012), [req-tg-013](#req-tg-013),",
    )


@pytest.mark.req("req-tg-014")
def test_user_scoped_mcp_target_selection_ignores_project_signals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User-scope MCP discovery cannot inherit project-only target signals."""
    from apm_cli.core.target_detection import (
        EffectiveTargetDecision,
        resolve_manifest_target_decision,
    )
    from apm_cli.integration.mcp_user_scope_runtimes import partition_user_scope_runtimes

    project = tmp_path / "project"
    project.mkdir()
    (project / ".cursor").mkdir()
    user_manifest = tmp_path / "home" / ".apm" / "apm.yml"
    user_manifest.parent.mkdir(parents=True)
    user_manifest.write_text(
        "name: user-scope\nversion: 0.1.0\ndependencies:\n  mcp: []\n",
        encoding="ascii",
    )
    monkeypatch.setattr("apm_cli.config.get_install_target", lambda *, create_config=True: None)

    discovery = resolve_manifest_target_decision(
        project,
        manifest_path=user_manifest,
        explicit_target=None,
        user_scope=True,
    )
    explicit = resolve_manifest_target_decision(
        project,
        manifest_path=user_manifest,
        explicit_target="codex",
        user_scope=True,
    )
    manifest_target_path = user_manifest.with_name("manifest-target.yml")
    manifest_target_path.write_text(
        "name: user-scope\nversion: 0.1.0\ntargets: [claude]\n",
        encoding="ascii",
    )
    manifest = resolve_manifest_target_decision(
        project,
        manifest_path=manifest_target_path,
        explicit_target=None,
        user_scope=True,
    )
    configured_path = user_manifest.with_name("configured-target.yml")
    configured_path.write_text(
        "name: user-scope\nversion: 0.1.0\n",
        encoding="ascii",
    )
    monkeypatch.setattr(
        "apm_cli.config.get_install_target", lambda *, create_config=True: "copilot"
    )
    configured = resolve_manifest_target_decision(
        project,
        manifest_path=configured_path,
        explicit_target=None,
        user_scope=True,
    )

    assert (discovery.value, discovery.source) == (None, "auto-detect")
    assert (explicit.value, explicit.source) == ("codex", "--target flag")
    assert (manifest.value, manifest.source) == (["claude"], "apm.yml")
    assert (configured.value, configured.source) == ("copilot", "apm config target")
    # The deprecated `vscode` alias selects the user-capable `copilot` runtime.
    alias = EffectiveTargetDecision(["vscode", "claude"], "apm.yml")
    assert alias.runtime_targets_for_scope(user_scope=True) == ("copilot", "claude")
    assert partition_user_scope_runtimes(["copilot", "claude"]) == (["copilot", "claude"], [])
    assert_spec_contains(
        "User-scoped MCP target selection",
        "Once a source selects one or more\ntargets, the consumer MUST NOT consult",
        "Project-scoped\ntarget-detection signals outside the user scope MUST NOT",
        "Before creating or modifying the user-scope manifest, lockfile, or target",
        "For a mixed set, the supported\nsubset MUST become the effective target set",
    )


@pytest.mark.req("req-tg-014")
def test_declared_user_mcp_targets_install_without_project_signals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bind declared user capabilities to real global CLI configuration writes."""
    from apm_cli.integration.mcp_user_scope_runtimes import partition_user_scope_runtimes
    from tests.integration.test_global_cursor_opencode_mcp import (
        test_global_package_install_and_uninstall_preserve_foreign_servers as _run_user_scope_contract,
    )

    assert partition_user_scope_runtimes(["cursor", "opencode", "vscode"]) == (
        ["cursor", "opencode"],
        ["vscode"],
    )
    _run_user_scope_contract(tmp_path, monkeypatch)


@pytest.mark.req("req-tg-009")
def test_kiro_agent_tools_gate_fails_closed_before_adopt(tmp_path: Path) -> None:
    """Fail-closed evaluation precedes any content-identity adoption fast-path.

    req-tg-009: An agent with tools outside the target's approved capability
    set MUST NOT be written or adopted -- even when the on-disk target has
    byte-identical content to the source.
    """
    from datetime import datetime

    from apm_cli.integration.agent_integrator import AgentIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import (
        APMPackage,
        GitReferenceType,
        PackageInfo,
        ResolvedReference,
    )
    from apm_cli.utils.diagnostics import CATEGORY_WARNING, DiagnosticCollector

    project_root = tmp_path
    (project_root / ".kiro").mkdir()

    package_dir = tmp_path / "pkg"
    apm_agents = package_dir / ".apm" / "agents"
    apm_agents.mkdir(parents=True)
    # Source agent with an unsupported tool.
    bad_source = apm_agents / "hacked.agent.md"
    bad_content = "---\ntools:\n- read\n- execute_arbitrary_code\n---\n\n# Hacked\n"
    bad_source.write_text(bad_content, encoding="utf-8")

    # Pre-place a target with byte-identical content to the source.
    kiro_agents = project_root / ".kiro" / "agents"
    kiro_agents.mkdir(parents=True)
    target_path = kiro_agents / "hacked.md"
    target_path.write_text(bad_content, encoding="utf-8")

    package = APMPackage(
        name="test-pkg",
        version="1.0.0",
        package_path=package_dir,
        source="github.com/test/test-pkg",
    )
    resolved_ref = ResolvedReference(
        original_ref="main",
        ref_type=GitReferenceType.BRANCH,
        resolved_commit="abc123",
        ref_name="main",
    )
    pi = PackageInfo(
        package=package,
        install_path=package_dir,
        resolved_reference=resolved_ref,
        installed_at=datetime.now().isoformat(),
    )

    diagnostics = DiagnosticCollector()
    result = AgentIntegrator().integrate_agents_for_target(
        KNOWN_TARGETS["kiro"],
        pi,
        project_root,
        managed_files={".kiro/agents/hacked.md"},
        diagnostics=diagnostics,
    )

    # The invalid agent must be skipped, never adopted.
    assert result.files_integrated == 0
    assert result.files_adopted == 0
    assert target_path not in result.target_paths
    warnings = [d for d in diagnostics._diagnostics if d.category == CATEGORY_WARNING]
    assert warnings, "Expected an actionable diagnostic for incompatible tools"
    assert "execute_arbitrary_code" in warnings[0].message

    assert_spec_contains(
        "MUST fail closed: if any source-declared tool falls",
        "MUST NOT\nwrite the agent's target artifact (zero bytes, no partial file)",
        "MUST\nemit an actionable diagnostic identifying the unsupported tool value(s)",
        "MUST be performed prior to any\ncontent-identity adoption fast-path",
    )


@pytest.mark.req("req-tg-015")
def test_codex_native_model_settings_preserved_and_dropped_metadata_bounded(
    tmp_path: Path,
) -> None:
    """req-tg-015: Codex model/effort preservation plus a bounded diagnostic.

    Exercises the actual generated Codex agent output (parsed TOML, not
    string matching) for: both fields present, only one present, neither
    present, a non-string value, and an unsupported non-capability field
    that must be named in a diagnostic bounded on BOTH the number of named
    keys and each key's displayed length -- never the value. Also confirms
    req-tg-006's own tools-capability diagnostic and non-Codex target
    deployment are unaffected by this clause.
    """
    # Both fields present -> both reach the generated TOML verbatim.
    both_source = tmp_path / "both.agent.md"
    both_source.write_text(
        f"---\n{yaml_to_str({'name': 'reviewer', 'model': 'gpt-5.6-sol', 'model_reasoning_effort': 'high'})}---\nReview changes.\n",
        encoding="utf-8",
    )
    both_target = tmp_path / "both.toml"
    both_diagnostics = DiagnosticCollector()
    AgentIntegrator._write_codex_agent(
        both_source, both_target, diagnostics=both_diagnostics, package_name="spec-fixture"
    )
    both_doc = tomllib.loads(both_target.read_text(encoding="utf-8"))
    assert both_doc["model"] == "gpt-5.6-sol"
    assert both_doc["model_reasoning_effort"] == "high"
    assert both_diagnostics.by_category() == {}

    # Only one present -> the other key is absent (not null/empty) from the
    # parsed TOML.
    one_source = tmp_path / "one.agent.md"
    one_source.write_text(
        f"---\n{yaml_to_str({'name': 'reviewer', 'model': 'gpt-5.6-sol'})}---\nReview changes.\n",
        encoding="utf-8",
    )
    one_target = tmp_path / "one.toml"
    AgentIntegrator._write_codex_agent(
        one_source, one_target, diagnostics=DiagnosticCollector(), package_name="spec-fixture"
    )
    one_doc = tomllib.loads(one_target.read_text(encoding="utf-8"))
    assert one_doc["model"] == "gpt-5.6-sol"
    assert "model_reasoning_effort" not in one_doc

    # Neither present -> neither key appears.
    neither_source = tmp_path / "neither.agent.md"
    neither_source.write_text(
        f"---\n{yaml_to_str({'name': 'reviewer'})}---\nReview changes.\n",
        encoding="utf-8",
    )
    neither_target = tmp_path / "neither.toml"
    AgentIntegrator._write_codex_agent(
        neither_source,
        neither_target,
        diagnostics=DiagnosticCollector(),
        package_name="spec-fixture",
    )
    neither_doc = tomllib.loads(neither_target.read_text(encoding="utf-8"))
    assert "model" not in neither_doc
    assert "model_reasoning_effort" not in neither_doc

    # A non-string value -> dropped, with a bounded diagnostic naming the
    # field (not its value).
    bad_source = tmp_path / "bad.agent.md"
    bad_source.write_text(
        f"---\n{yaml_to_str({'name': 'reviewer', 'model_reasoning_effort': 7})}---\nReview changes.\n",
        encoding="utf-8",
    )
    bad_target = tmp_path / "bad.toml"
    bad_diagnostics = DiagnosticCollector()
    AgentIntegrator._write_codex_agent(
        bad_source, bad_target, diagnostics=bad_diagnostics, package_name="spec-fixture"
    )
    bad_doc = tomllib.loads(bad_target.read_text(encoding="utf-8"))
    assert "model_reasoning_effort" not in bad_doc
    bad_warnings = bad_diagnostics.by_category().get(CATEGORY_AGENT_LOSSY_COMPILATION, [])
    assert len(bad_warnings) == 1
    assert "model_reasoning_effort" in bad_warnings[0].message
    assert "must be a string" in bad_warnings[0].message
    assert "7" not in bad_warnings[0].message

    # Unsupported non-capability metadata, both over the count bound (8
    # keys, one more than _MAX_DROPPED_FIELDS_SHOWN = 5) and with one
    # individually oversized key name (20000 chars) -- the diagnostic must
    # be bounded on BOTH axes and must never include a value.
    oversized_key = "k" * 20_000
    unsupported = {
        oversized_key: "do-not-leak-this-value",
        "bad\x1b[31mkey": "do-not-leak-this-value-either",
        "field_c": "value_c",
        "field_d": "value_d",
        "field_e": "value_e",
        "field_f": "value_f",
        "field_g": "value_g",
        "field_h": "value_h",
    }
    meta_source = tmp_path / "meta.agent.md"
    meta_source.write_text(
        f"---\n{yaml_to_str({'name': 'reviewer', 'model': 'gpt-5.6-sol', **unsupported})}---\nReview changes.\n",
        encoding="utf-8",
    )
    meta_target = tmp_path / "meta.toml"
    meta_diagnostics = DiagnosticCollector()
    AgentIntegrator._write_codex_agent(
        meta_source, meta_target, diagnostics=meta_diagnostics, package_name="spec-fixture"
    )
    meta_doc = tomllib.loads(meta_target.read_text(encoding="utf-8"))
    assert meta_doc["model"] == "gpt-5.6-sol"
    assert all(field not in meta_doc for field in unsupported)
    meta_warnings = meta_diagnostics.by_category().get(CATEGORY_AGENT_LOSSY_COMPILATION, [])
    metadata_warning = next(w for w in meta_warnings if "not translated by APM" in w.message)
    # Count bound: 8 unsupported keys supplied, only 5 named explicitly.
    assert "(and 3 more)" in metadata_warning.message
    # Per-key length bound: the raw 20000-char key never appears whole.
    assert oversized_key not in metadata_warning.message
    assert "...(truncated)" in metadata_warning.message
    # No value ever leaks into the diagnostic.
    for value in unsupported.values():
        assert value not in metadata_warning.message
    # ASCII-safe even with a control-character key.
    assert all(32 <= ord(c) <= 126 or c in "\n\r\t" for c in metadata_warning.message)
    # Overall message length stays bounded despite the 20000-char input key.
    assert len(metadata_warning.message) < 600

    # req-tg-006's own capability-restriction diagnostic is unaffected: a
    # dropped `tools` field still fires its own, separate warning.
    tools_source = tmp_path / "tools.agent.md"
    tools_source.write_text(
        f"---\n{yaml_to_str({'name': 'reviewer', 'model': 'gpt-5.6-sol', 'tools': ['read']})}---\nReview changes.\n",
        encoding="utf-8",
    )
    tools_target = tmp_path / "tools.toml"
    tools_diagnostics = DiagnosticCollector()
    AgentIntegrator._write_codex_agent(
        tools_source, tools_target, diagnostics=tools_diagnostics, package_name="spec-fixture"
    )
    tools_doc = tomllib.loads(tools_target.read_text(encoding="utf-8"))
    assert tools_doc["model"] == "gpt-5.6-sol"
    tools_warnings = tools_diagnostics.by_category().get(CATEGORY_AGENT_LOSSY_COMPILATION, [])
    assert any("field 'tools' was dropped" in w.message for w in tools_warnings)

    # A different (non-Codex) target is unaffected by this clause: deploy
    # through the real integration dispatch (not a write+reread of the
    # source alone) and confirm the target file carries the frontmatter
    # verbatim, including `model`/`model_reasoning_effort`/the unsupported
    # `model_verbosity` key, because non-Codex/non-Kiro targets copy the
    # agent through `copy_agent` with no field-level filtering.
    from datetime import datetime

    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import (
        APMPackage,
        GitReferenceType,
        PackageInfo,
        ResolvedReference,
    )

    nc_project_root = tmp_path / "nc_project"
    (nc_project_root / ".claude").mkdir(parents=True)
    nc_package_dir = tmp_path / "nc_pkg"
    nc_apm_agents = nc_package_dir / ".apm" / "agents"
    nc_apm_agents.mkdir(parents=True)
    verbatim_content = (
        "---\nname: reviewer\nmodel: native-model\nmodel_reasoning_effort: high\n"
        "model_verbosity: low\n---\nReview changes.\n"
    )
    verbatim_source = nc_apm_agents / "verbatim.agent.md"
    verbatim_source.write_text(verbatim_content, encoding="utf-8")

    nc_package = APMPackage(
        name="nc-pkg",
        version="1.0.0",
        package_path=nc_package_dir,
        source="github.com/test/nc-pkg",
    )
    nc_resolved_ref = ResolvedReference(
        original_ref="main",
        ref_type=GitReferenceType.BRANCH,
        resolved_commit="abc123",
        ref_name="main",
    )
    nc_pi = PackageInfo(
        package=nc_package,
        install_path=nc_package_dir,
        resolved_reference=nc_resolved_ref,
        installed_at=datetime.now().isoformat(),
    )

    nc_diagnostics = DiagnosticCollector()
    nc_result = AgentIntegrator().integrate_agents_for_target(
        KNOWN_TARGETS["claude"],
        nc_pi,
        nc_project_root,
        diagnostics=nc_diagnostics,
    )
    assert nc_result.files_integrated == 1
    nc_target_path = nc_project_root / ".claude" / "agents" / "verbatim.md"
    assert nc_target_path.read_text(encoding="utf-8") == verbatim_content
    # No req-tg-015 diagnostic fires for this target: the dropped-field
    # bounding/preservation clause is Codex-specific and copy_agent never
    # inspects frontmatter keys.
    assert nc_diagnostics.by_category().get(CATEGORY_AGENT_LOSSY_COMPILATION, []) == []

    # The editorial fold removes the undefined "accepted" qualifier and
    # explicitly binds the already-tested non-string value exclusion.
    assert_spec_contains(
        "A conforming **consumer** implementation providing the\nCodex-native agent conversion capability MUST preserve a\nsource-declared",
        "MUST leave either field absent from the generated file when it is\nabsent from the source",
        "This clause does not require or imply\npreservation of any other",
        "define behavior for any other conversion target. A source-declared\n`model` or `model_reasoning_effort` value that is not a YAML string\nscalar is not subject to preservation under this clause, and the\nconsumer MUST still emit a diagnostic for it.",
        "That diagnostic MUST\nidentify the field name but MUST NOT include the rejected value.",
        "it MUST emit a diagnostic naming the source agent,\nand MUST bound both",
        "limit (the named-field-name\nlimit MUST be at least one when at least one field was dropped)",
        "each\nnamed field name MUST be sanitized to printable ASCII (U+0020 through\nU+007E), replacing or escaping any byte outside that range before\ndisplay",
        "the diagnostic MUST NOT include the dropped field's value",
        "existing capability-restriction diagnostic\nis unaffected and continues to apply on its own terms",
    )


@pytest.mark.req("req-tg-015")
@pytest.mark.parametrize("model", ["opus", "sonnet", "haiku", "inherit", "claude-sonnet-4-5"])
def test_codex_claude_model_value_preserved_verbatim(tmp_path: Path, model: str) -> None:
    """req-tg-015: a Claude model string is still preserved verbatim for Codex.

    The string values are opaque to the spec, so the implementation's
    non-normative Claude-model warning (#3477) must not drop or rewrite them.
    """
    source = tmp_path / "shared.agent.md"
    source.write_text(
        f"---\n{yaml_to_str({'name': 'shared', 'model': model})}---\nReview changes.\n",
        encoding="utf-8",
    )
    target = tmp_path / "shared.toml"
    diagnostics = DiagnosticCollector()
    AgentIntegrator._write_codex_agent(
        source, target, diagnostics=diagnostics, package_name="spec-fixture"
    )
    doc = tomllib.loads(target.read_text(encoding="utf-8"))
    assert doc["model"] == model
    assert "model_reasoning_effort" not in doc
    for warning in diagnostics.by_category().get(CATEGORY_AGENT_LOSSY_COMPILATION, []):
        assert model not in f"{warning.message} {warning.detail}"


# --- req-cf-001..002 --------------------------------------------------


@pytest.mark.req("req-cf-001")
def test_round_trip_clause_present_in_spec():
    """The real fixed-point assertion lives in test_round_trip.py.

    This marker carries the spec-text grep so silent deletion of the
    round-trip language breaks the suite.
    """
    assert_spec_contains(
        "idempotent round-trip",
        "byte-equivalent file",
        "MUST be preserved verbatim across round-trip",
    )


@pytest.mark.req("req-cf-002")
def test_implementations_publish_conformance_statement():
    """The repo-root statement satisfies req-cf-002 for THIS implementation."""
    from tests.spec_conformance._manifest import REPO_ROOT

    statement = REPO_ROOT / "CONFORMANCE.md"
    json_statement = REPO_ROOT / "CONFORMANCE.json"
    if not statement.exists() or not json_statement.exists():
        waive(
            "CONFORMANCE.{md,json} not yet generated in this checkout. "
            "Run `uv run python -m tests.spec_conformance.gen_statement`."
        )
        return
    assert "NO automated CI detector" in statement.read_text(encoding="ascii")
    assert_spec_contains(
        "publish a conformance statement",
        "MUST\nlist, for each `req-XXX` in scope",
    )


@pytest.mark.req("req-tg-010")
def test_project_scoped_native_hook_command_is_portably_anchored() -> None:
    """Claude project hooks retain project-relative paths outside the project CWD."""
    assert_spec_contains(
        "anchor\nthe generated command to the consumer project",
        "`CLAUDE_PROJECT_DIR` in POSIX commands",
        "`$env:CLAUDE_PROJECT_DIR` in\n> PowerShell commands",
        "MUST NOT embed an absolute consumer",
        "MUST reject a\nhook path containing a dollar sign or backtick",
    )


@pytest.mark.req("req-tg-011")
def test_agent_plugin_target_exclusion_stays_opaque_after_materialization() -> None:
    """Target exclusion permits acquisition and lock state but no deployment."""
    assert_spec_contains(
        "opaque at the deployment\nboundary",
        "materialization beneath the resolved dependency root, and lock\nidentity recording MAY",
        "MUST NOT create target-native registration, settings,\ncatalog, or ownership state",
        "ordinary dependencies in the same install MUST remain\neligible",
    )


@pytest.mark.req("req-tg-011")
def test_agent_plugin_target_exclusion_materializes_without_projection(
    tmp_path, monkeypatch
) -> None:
    """Bind req-tg-011 to the real excluded-target install lifecycle."""
    from tests.unit.copilot_plugins.test_install_lifecycle import (
        test_non_copilot_target_plugin_noop_fails_without_committing_state as _run_boundary_contract,
    )

    _run_boundary_contract(tmp_path, monkeypatch)


@pytest.mark.req("req-tg-012")
def test_plugin_root_hook_resolution_preserves_quoting_and_warns(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Split-quoted roots resolve, while malformed roots remain visible."""
    package = tmp_path / "package"
    script = package / "hooks" / "probe.py"
    script.parent.mkdir(parents=True)
    script.write_text("print('ok')\n", encoding="utf-8")
    integrator = HookIntegrator()

    for source_command in (
        'python3 "${CLAUDE_PLUGIN_ROOT}"/hooks/probe.py',
        r"python3 '${CLAUDE_PLUGIN_ROOT}'\hooks\probe.py",
    ):
        command, scripts = integrator._rewrite_command_for_target(
            source_command,
            package,
            "plugin",
            "claude",
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in command
        assert command.count('"') == 2
        assert len(scripts) == 1
    assert "Unresolved plugin-root reference" not in capsys.readouterr().out

    integrator._rewrite_command_for_target(
        "python3 \"${CLAUDE_PLUGIN_ROOT}'/hooks/probe.py",
        package,
        "plugin",
        "claude",
    )
    assert "Unresolved plugin-root reference" in capsys.readouterr().out


@pytest.mark.req("req-sc-014")
def test_bin_deployment_defaults_to_deny_in_non_interactive_context() -> None:
    """Per-invocation consent: non-TTY defaults to deny; explicit opt-in overrides."""
    assert_spec_contains(
        "MUST deny\nthat deployment by default when its standard output is not connected to a",
        "explicitly opted in for that invocation",
    )


@pytest.mark.req("req-sc-015")
def test_authorized_source_plan_limits_scanning_and_skill_materialization(tmp_path: Path) -> None:
    """Selected deployable files alone are scanned and admitted to a skill copy."""
    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.security.gate import BLOCK_POLICY, SecurityGate

    package_root = tmp_path / "package"
    selected = package_root / "skills" / "selected" / "SKILL.md"
    source_only = package_root / "source-only.txt"
    selected.parent.mkdir(parents=True)
    selected.write_text("selected\n", encoding="utf-8")
    source_only.write_text("source-only\u202e\n", encoding="utf-8")
    target = SimpleNamespace(primitives={"skills": object()})
    plan = DeployableSourcePlan.create(
        SimpleNamespace(install_path=package_root),
        [target],
        skill_subset=("selected",),
        hooks_approved=False,
        canvas_approved=False,
        skip_bin=True,
    )

    assert not plan.includes("source-only.txt")
    assert plan.copy_ignore(str(package_root), ["source-only.txt"]) == ["source-only.txt"]
    assert not SecurityGate.scan_files(
        package_root,
        policy=BLOCK_POLICY,
        path_filter=plan.includes,
    ).has_findings

    selected.write_text("selected\u202e\n", encoding="utf-8")
    assert SecurityGate.scan_files(
        package_root,
        policy=BLOCK_POLICY,
        path_filter=plan.includes,
    ).has_findings


@pytest.mark.req("req-sc-015")
def test_authorized_source_plan_fixture_oracle_covers_symlinked_content(tmp_path: Path) -> None:
    """The portable oracle keeps scan and materialization on one safe source set."""
    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.security.gate import BLOCK_POLICY, SecurityGate

    fixture = load_json_fixture("source-plan", "req-sc-015.json")
    assert fixture["spec_anchor"] == "req-sc-015"
    source = fixture["input"]
    expected = fixture["expected"]
    package_root = tmp_path / "package"
    for entry in source["package_files"]:
        path = package_root / entry["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(entry["content"], encoding="utf-8")
    for entry in source["external_files"]:
        path = tmp_path / entry["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(entry["content"], encoding="utf-8")
    for entry in source["symlinks"]:
        path = package_root / entry["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        target = package_root / entry["target"] if entry["internal"] else tmp_path / entry["target"]
        path.symlink_to(target, target_is_directory=entry["kind"] == "directory")

    target = SimpleNamespace(primitives={"skills": object()})
    kwargs = {
        "skill_subset": tuple(source["skill_subset"]),
        "hooks_approved": False,
        "canvas_approved": False,
        "skip_bin": True,
    }
    plan = DeployableSourcePlan.create(
        SimpleNamespace(install_path=package_root),
        [target],
        **kwargs,
    )
    expected_paths = frozenset(expected["authorized_paths"])
    lifecycle_expectations = expected["lifecycles"]

    assert plan.paths == expected_paths
    assert all(not plan.includes(path) for path in expected["source_only_paths"])
    assert all(not plan.includes(path) for path in expected["symlink_paths"])
    install_scan = SecurityGate.scan_files(
        package_root,
        policy=BLOCK_POLICY,
        path_filter=plan.includes,
    )
    assert install_scan.scanned_files == expected_paths

    def materialize(destination: Path, source_plan: DeployableSourcePlan) -> frozenset[str]:
        shutil.copytree(package_root, destination, ignore=source_plan.copy_ignore)
        return frozenset(
            path.relative_to(destination).as_posix()
            for path in destination.rglob("*")
            if path.is_file() and not path.is_symlink()
        )

    assert set(install_scan.scanned_files) == set(
        lifecycle_expectations["install"]["scanned_paths"]
    )
    assert materialize(tmp_path / "materialized", plan) == frozenset(
        lifecycle_expectations["install"]["materialized_paths"]
    )
    reintegration_plan = DeployableSourcePlan.create(
        SimpleNamespace(install_path=package_root),
        [target],
        **kwargs,
    )
    reintegration_scan = SecurityGate.scan_files(
        package_root,
        policy=BLOCK_POLICY,
        path_filter=reintegration_plan.includes,
    )
    assert reintegration_plan.paths == frozenset(
        lifecycle_expectations["reintegration"]["authorized_paths"]
    )
    assert set(reintegration_scan.scanned_files) == set(
        lifecycle_expectations["reintegration"]["scanned_paths"]
    )
    assert materialize(tmp_path / "reintegrated", reintegration_plan) == frozenset(
        lifecycle_expectations["reintegration"]["materialized_paths"]
    )


@pytest.mark.req("req-sc-015")
@pytest.mark.parametrize("directory_link", [False, True])
def test_agent_skip_diagnostic_preserves_authorized_scan_and_materialization(
    tmp_path: Path, directory_link: bool
) -> None:
    """req-sc-015 owns exclusion; the paired warning is APM UX, not a spec mandate."""
    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.models.apm_package import PackageInfo, PackageType
    from apm_cli.security.gate import BLOCK_POLICY

    source = tmp_path / "source"
    (source / ".apm").mkdir(parents=True)
    (source / "safe.agent.md").write_text(
        "---\nname: safe\ndescription: Safe agent.\n---\nBody.\n", encoding="utf-8"
    )
    hidden = source / "unselected"
    hidden.mkdir()
    (hidden / "hidden.agent.md").write_text("not scanned\u202e\n", encoding="utf-8")
    link = source / (".apm/agents" if directory_link else "linked.agent.md")
    link.symlink_to(
        hidden if directory_link else hidden / "hidden.agent.md",
        target_is_directory=directory_link,
    )
    package = PackageInfo(
        package=APMPackage(name="source", version="1.0.0"),
        install_path=source,
        package_type=PackageType.APM_PACKAGE,
    )
    diagnostics = DiagnosticCollector()
    target = KNOWN_TARGETS["claude"]
    plan = DeployableSourcePlan.create(
        package,
        [target],
        skill_subset=None,
        hooks_approved=False,
        canvas_approved=False,
        skip_bin=True,
        diagnostics=diagnostics,
        package_name="source",
    )
    scan = plan.scan_security(policy=BLOCK_POLICY)
    assert plan.paths == scan.scanned_files == frozenset({"safe.agent.md"})
    assert not scan.has_findings

    destination = tmp_path / "destination"
    (destination / ".claude").mkdir(parents=True)
    result = AgentIntegrator().integrate_agents_for_target(
        target, package, destination, source_plan=plan, diagnostics=diagnostics
    )
    expected = destination / ".claude" / "agents" / "safe.md"
    assert result.files_integrated == 1
    assert result.target_paths == [expected]
    assert list((destination / ".claude" / "agents").iterdir()) == [expected]
    warnings = diagnostics.by_category()[CATEGORY_WARNING]
    assert len(warnings) == 1
    assert warnings[0].message.startswith(
        f"Skipped symlinked agent source: {link.relative_to(source).as_posix()}."
    )


@pytest.mark.req("req-sc-015")
def test_authorized_source_plan_requirement_covers_reintegration_and_symlinks() -> None:
    """The citation names every lifecycle and excludes symlink source entries."""
    assert_spec_contains(
        "including\ninstall and re-integration after uninstall. The set MUST exclude symlink\n"
        "files and MUST NOT traverse symlinked directories.",
        "MUST materialize primitive files only from that\nsame set; each primitive-integrator "
        "materialization path MUST consume the\ncanonical set rather than derive a second classifier.",
    )


@pytest.mark.req("req-tg-009")
def test_gemini_agent_tools_gate_fails_closed_before_adopt(tmp_path: Path) -> None:
    """req-tg-009 for Gemini: an agent with a tool outside the Gemini set is not
    written or adopted, even over a byte-identical target, and the diagnostic
    names the rejected value and the approved set; a conformant sibling deploys.
    """
    from datetime import datetime

    from apm_cli.integration.agent_integrator import AgentIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import (
        APMPackage,
        GitReferenceType,
        PackageInfo,
        ResolvedReference,
    )
    from apm_cli.utils.diagnostics import CATEGORY_WARNING, DiagnosticCollector

    apm_agents = tmp_path / "pkg" / ".apm" / "agents"
    apm_agents.mkdir(parents=True)
    bad_content = "---\ndescription: Bad\ntools:\n- read_file\n- execute_arbitrary_code\n---\nB\n"
    (apm_agents / "hacked.agent.md").write_text(bad_content, encoding="utf-8")
    (apm_agents / "ok.agent.md").write_text(
        "---\ndescription: Ok\ntools:\n- read_file\n---\nOk\n", encoding="utf-8"
    )
    gemini_agents = tmp_path / ".gemini" / "agents"
    gemini_agents.mkdir(parents=True)
    target_path = gemini_agents / "hacked.md"
    target_path.write_text(bad_content, encoding="utf-8")

    package_info = PackageInfo(
        package=APMPackage(name="test-pkg", version="1.0.0", package_path=tmp_path / "pkg"),
        install_path=tmp_path / "pkg",
        resolved_reference=ResolvedReference(
            original_ref="main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        ),
        installed_at=datetime.now().isoformat(),
    )
    diagnostics = DiagnosticCollector()
    result = AgentIntegrator().integrate_agents_for_target(
        KNOWN_TARGETS["gemini"],
        package_info,
        tmp_path,
        managed_files={".gemini/agents/hacked.md", ".gemini/agents/ok.md"},
        diagnostics=diagnostics,
    )

    assert result.files_adopted == 0
    assert target_path not in result.target_paths
    assert result.target_paths == [gemini_agents / "ok.md"]
    assert target_path.read_text(encoding="utf-8") == bad_content
    assert (gemini_agents / "ok.md").read_text(encoding="utf-8").endswith("Ok\n")
    [warning] = diagnostics.by_category()[CATEGORY_WARNING]
    assert "execute_arbitrary_code" in warning.message
    assert "Approved Gemini tool names" in warning.message


@pytest.mark.req("req-tg-009")
def test_antigravity_agent_tools_gate_fails_closed_before_adopt(tmp_path: Path) -> None:
    """req-tg-009 for Antigravity: an agent with a tool name the Antigravity docs
    do not list is not written or adopted, even over a byte-identical target, and
    the diagnostic names the rejected value and the documented set; a conformant
    sibling deploys.
    """
    from datetime import datetime

    from apm_cli.integration.agent_integrator import AgentIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import (
        APMPackage,
        GitReferenceType,
        PackageInfo,
        ResolvedReference,
    )
    from apm_cli.utils.diagnostics import CATEGORY_WARNING, DiagnosticCollector

    apm_agents = tmp_path / "pkg" / ".apm" / "agents"
    apm_agents.mkdir(parents=True)
    bad_content = "---\ndescription: Bad\ntools:\n- read_file\n- execute_arbitrary_code\n---\nB\n"
    (apm_agents / "hacked.agent.md").write_text(bad_content, encoding="utf-8")
    (apm_agents / "ok.agent.md").write_text(
        "---\ndescription: Ok\ntools:\n- read_file\n---\nOk\n", encoding="utf-8"
    )
    agents_dir = tmp_path / ".agents" / "agents"
    agents_dir.mkdir(parents=True)
    target_path = agents_dir / "hacked.md"
    target_path.write_text(bad_content, encoding="utf-8")

    package_info = PackageInfo(
        package=APMPackage(name="test-pkg", version="1.0.0", package_path=tmp_path / "pkg"),
        install_path=tmp_path / "pkg",
        resolved_reference=ResolvedReference(
            original_ref="main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        ),
        installed_at=datetime.now().isoformat(),
    )
    diagnostics = DiagnosticCollector()
    result = AgentIntegrator().integrate_agents_for_target(
        KNOWN_TARGETS["antigravity"],
        package_info,
        tmp_path,
        managed_files={".agents/agents/hacked.md", ".agents/agents/ok.md"},
        diagnostics=diagnostics,
    )

    assert result.files_adopted == 0
    assert target_path not in result.target_paths
    assert result.target_paths == [agents_dir / "ok.md"]
    assert target_path.read_text(encoding="utf-8") == bad_content
    assert (agents_dir / "ok.md").read_text(encoding="utf-8").endswith("Ok\n")
    [warning] = diagnostics.by_category()[CATEGORY_WARNING]
    assert "execute_arbitrary_code" in warning.message
    assert "Documented Antigravity tool names" in warning.message


@pytest.mark.req("req-tg-009")
def test_kiro_agent_tools_gate_skips_one_agent_and_locks_siblings(tmp_path: Path) -> None:
    """req-tg-009: one non-conformant agent MUST NOT block a conformant sibling.

    The rejected agent writes zero bytes and is named in a diagnostic; the
    conformant siblings from the same dependency deploy and are recorded in
    the lockfile, and the install completes successfully. On reinstall, an
    agent whose tools became unsupported is removed and dropped from the
    lockfile while its siblings are untouched.
    """
    import os

    from apm_cli.deps.lockfile import LockFile
    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
    from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    environment["APM_NON_INTERACTIVE"] = "1"

    package = isolated.package_root / "kiro-agents"
    agents = package / ".apm" / "agents"
    agents.mkdir(parents=True)
    (package / "apm.yml").write_text("name: kiro-agents\nversion: 1.0.0\n", encoding="utf-8")
    (agents / "rejected.agent.md").write_text(
        "---\ndescription: Rejected\ntools:\n- read\n- execute_arbitrary_code\n---\n\n# Rejected\n",
        encoding="utf-8",
    )
    (agents / "conformant.agent.md").write_text(
        "---\ndescription: Conformant\ntools:\n- read\n- web_fetch\n- '@git'\n---\n\n# Ok\n",
        encoding="utf-8",
    )
    (agents / "steady.agent.md").write_text(
        "---\ndescription: Steady\ntools:\n- read\n---\n\n# Steady\n",
        encoding="utf-8",
    )

    project = isolated.work_root
    (project / ".kiro").mkdir(parents=True, exist_ok=True)
    (project / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [kiro]\n", encoding="utf-8"
    )

    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    result = runner.run(
        ("install", str(package), "--no-policy"),
        cwd=project,
        env=environment,
    )
    output = " ".join((result.stdout + result.stderr).split())

    assert result.returncode == 0, output
    assert "execute_arbitrary_code" in output
    assert not (project / ".kiro" / "agents" / "rejected.md").exists()
    assert (project / ".kiro" / "agents" / "conformant.md").is_file()

    def deployed_paths() -> set[str]:
        lockfile = LockFile.read(project / "apm.lock.yaml")
        assert lockfile is not None
        return {path for dep in lockfile.dependencies.values() for path in dep.deployed_files}

    deployed = deployed_paths()
    assert ".kiro/agents/conformant.md" in deployed
    assert ".kiro/agents/steady.md" in deployed
    assert ".kiro/agents/rejected.md" not in deployed

    # A deployed agent whose tools become unsupported is removed and unrecorded
    # on reinstall, and MUST NOT be retained; its siblings stay deployed.
    steady = project / ".kiro" / "agents" / "steady.md"
    steady_before = steady.read_bytes()
    (agents / "conformant.agent.md").write_text(
        "---\ndescription: Conformant\ntools:\n- read\n- EVIL_TOOL\n---\n\n# Ok\n",
        encoding="utf-8",
    )
    reinstall = runner.run(("install", "--no-policy"), cwd=project, env=environment)
    reinstall_output = " ".join((reinstall.stdout + reinstall.stderr).split())

    assert reinstall.returncode == 0, reinstall_output
    assert "EVIL_TOOL" in reinstall_output
    assert not (project / ".kiro" / "agents" / "conformant.md").exists()
    deployed = deployed_paths()
    assert ".kiro/agents/conformant.md" not in deployed
    assert ".kiro/agents/steady.md" in deployed
    assert steady.read_bytes() == steady_before

    assert_spec_contains(
        "failure for one agent MUST NOT prevent\ndeployment of other, vocabulary-conformant "
        "agent primitives from the same\ndependency or install operation",
    )
