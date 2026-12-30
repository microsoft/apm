"""Package resolution choices persisted to apm.yml."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlparse

import pytest

from apm_cli.install.package_resolution import (
    persist_dependency_list_if_changed,
)
from apm_cli.models.apm_package import APMPackage
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.utils.yaml_io import dump_yaml_roundtrip, load_yaml
from tests.utils.config_cache import config_cache_for

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-consumer-manifest-rewrite")]


@pytest.fixture(autouse=True)
def _enable_package_registry(monkeypatch):
    import apm_cli.config as _conf

    monkeypatch.setattr(
        _conf, "_config_cache", config_cache_for({"experimental": {"registries": True}})
    )


def test_unchanged_install_preserves_manifest_bytes_and_skips_writer(tmp_path: Path) -> None:
    """A repeated positional install is not an update or a YAML rewrite."""
    from apm_cli.commands.install import _resolve_package_references
    from apm_cli.utils.yaml_io import load_yaml

    manifest = tmp_path / "apm.yml"
    original = (
        b"# Keep this comment and quoting.\nname: test\nversion: '1.0.0'\n"
        b"dependencies:\n  apm:\n    - 'owner/repo' # existing dependency\n"
    )
    manifest.write_bytes(original)
    data = load_yaml(manifest)
    logger = Mock(verbose=False)
    updated = []

    with (
        patch("apm_cli.commands.install._validate_package_exists", return_value=True),
        patch("apm_cli.utils.yaml_io.dump_yaml_roundtrip") as write,
    ):
        valid, invalid, added, _, entries, changed = _resolve_package_references(
            ["owner/repo"],
            data["dependencies"]["apm"],
            {"owner/repo"},
            logger=logger,
            updated_packages_out=updated,
        )
        persist_dependency_list_if_changed(
            dependencies_changed=changed,
            data=data,
            dep_section="dependencies",
            current_deps=data["dependencies"]["apm"],
            apm_yml_path=manifest,
            apm_yml_filename="apm.yml",
            logger=logger,
            rich_error=Mock(),
            sys_exit=Mock(),
        )

    assert valid == [("owner/repo", True)]
    assert invalid == []
    assert added == updated == []
    assert entries == {"owner/repo": "owner/repo"}
    assert changed is False
    logger.validation_pass.assert_called_once_with("owner/repo", True, False, False)
    logger.success.assert_not_called()
    write.assert_not_called()
    assert manifest.read_bytes() == original


def _resolve_and_persist_request(
    manifest: Path, request: str, default_registry: str | None
) -> tuple[DependencyReference, bool]:
    """Exercise real classification, conditional persistence and manifest routing."""
    from apm_cli.commands.install import _check_package_conflicts, _resolve_package_references

    data = load_yaml(manifest)
    deps = data["dependencies"]["apm"]
    with patch("apm_cli.commands.install._validate_package_exists", return_value=True):
        valid, invalid, added, _, _, changed = _resolve_package_references(
            [request, request],
            deps,
            _check_package_conflicts(deps),
            default_registry=default_registry,
        )
    assert invalid == added == []
    assert len(valid) == 2 and all(present for _, present in valid)
    persist_dependency_list_if_changed(
        dependencies_changed=changed,
        data=data,
        dep_section="dependencies",
        current_deps=deps,
        apm_yml_path=manifest,
        apm_yml_filename="apm.yml",
        rich_error=pytest.fail,
        sys_exit=lambda code: pytest.fail(f"unexpected exit {code}"),
    )
    package = APMPackage.from_mapping(
        load_yaml(manifest), package_path=manifest.parent, manifest_path=manifest
    )
    return package.get_apm_dependencies()[0], changed


@pytest.mark.parametrize("default_registry", [None, "internal"])
@pytest.mark.parametrize("explicit_existing", [False, True])
def test_marketplace_explicit_git_routing_is_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    default_registry: str | None,
    explicit_existing: bool,
) -> None:
    """An explicit marketplace Git source cannot remain a default-registry shorthand."""
    from apm_cli.marketplace.models import MarketplacePlugin
    from apm_cli.marketplace.resolver import (
        MarketplacePluginResolution,
        _dependency_reference_from_packed_source,
    )

    plugin = MarketplacePlugin(
        name="tool",
        source={"type": "url", "url": "https://github.com/owner/repo", "ref": "1.0.0"},
    )
    dependency = _dependency_reference_from_packed_source(plugin)
    assert dependency is not None
    resolution = MarketplacePluginResolution(
        canonical=dependency.to_canonical(), plugin=plugin, dependency_reference=dependency
    )
    monkeypatch.setattr(
        "apm_cli.marketplace.resolver.resolve_marketplace_plugin",
        lambda *args, **kwargs: resolution,
    )
    entry = (
        {"git": "https://github.com/owner/repo", "ref": "1.0.0"}
        if explicit_existing
        else "owner/repo#1.0.0"
    )
    data = {"name": "test", "version": "1.0.0", "dependencies": {"apm": [entry]}}
    if default_registry:
        data["registries"] = {
            "default": default_registry,
            default_registry: {"url": "https://registry.example.test"},
        }
    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(data, manifest)

    loaded, changed = _resolve_and_persist_request(manifest, "tool@catalog", default_registry)

    assert loaded.source != "registry"
    if default_registry:
        assert loaded.source == "git"
    assert changed is (default_registry is not None and not explicit_existing)
    original = manifest.read_bytes()
    _, changed = _resolve_and_persist_request(manifest, "tool@catalog", default_registry)
    assert changed is False
    assert manifest.read_bytes() == original


@pytest.mark.parametrize("with_metadata", [False, True])
@pytest.mark.parametrize("explicit_https", [True, False])
def test_explicit_https_upgrade_preserves_metadata_and_repeats_without_writes(
    tmp_path: Path,
    with_metadata: bool,
    explicit_https: bool,
) -> None:
    """Upgrade only explicit HTTPS requests, retaining pins and package selections."""
    entry = {"git": "http://github.com/owner/repo", "allow_insecure": True}
    if with_metadata:
        entry.update(
            {"ref": "v1", "alias": "kept", "skills": ["beta", "alpha"], "targets": ["copilot"]}
        )
    data = {"name": "test", "version": "1.0.0", "dependencies": {"apm": [entry]}}
    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(data, manifest)
    request = "https://github.com/owner/repo" if explicit_https else "owner/repo"

    loaded, changed = _resolve_and_persist_request(manifest, request, None)

    assert urlparse(loaded.to_github_url()).scheme == ("https" if explicit_https else "http")
    assert loaded.source == "git"
    assert changed is explicit_https
    if with_metadata:
        assert loaded.reference == "v1"
        assert loaded.alias == "kept"
        assert sorted(loaded.skill_subset) == ["alpha", "beta"]
        assert loaded.target_subset == ["copilot"]
    if explicit_https:
        assert loaded.allow_insecure is False
    original = manifest.read_bytes()
    _, changed = _resolve_and_persist_request(manifest, request, None)
    assert changed is False
    assert manifest.read_bytes() == original


def _install_into(manifest: Path, packages: list[str], *, dev: bool) -> dict:
    """Run the real add-to-manifest owner (offline) and return the written manifest."""
    from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml

    with patch("apm_cli.commands.install._validate_package_exists", return_value=True):
        _validate_and_add_packages_to_apm_yml(packages, dev=dev, manifest_path=manifest)
    return load_yaml(manifest)


_RESTRICTED = {"git": "https://github.com/acme/c.git", "ref": "v1.0.0", "skills": ["review"]}
_REGISTRY = {"id": "acme/c", "version": "1.0.0", "registry": "internal"}


@pytest.mark.parametrize(
    "declared", [_RESTRICTED, _REGISTRY, "acme/c#v1.0.0"], ids=["restricted", "registry", "pin"]
)
def test_install_dev_moves_a_production_declaration_with_its_fields(
    tmp_path: Path, declared: object
) -> None:
    """#3693: ``install --dev X`` moves X's existing declaration, never a bare copy."""
    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(
        {
            "name": "p",
            "version": "1.0.0",
            "registries": {"internal": {"url": "https://r.example"}},
            "dependencies": {"apm": [declared, "acme/d"]},
        },
        manifest,
    )

    data = _install_into(manifest, ["acme/c"], dev=True)

    assert data["dependencies"]["apm"] == ["acme/d"]
    assert data["devDependencies"]["apm"] == [declared]


@pytest.mark.parametrize(
    "declared", [_RESTRICTED, _REGISTRY, "acme/c#v1.0.0"], ids=["restricted", "registry", "pin"]
)
def test_plain_install_keeps_a_dev_declaration_and_its_fields(
    tmp_path: Path, declared: object
) -> None:
    """#3693: a bare ``install X`` keeps X in devDependencies, unchanged."""
    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(
        {
            "name": "p",
            "version": "1.0.0",
            "registries": {"internal": {"url": "https://r.example"}},
            "dependencies": {"apm": ["acme/d"]},
            "devDependencies": {"apm": ["acme/e", declared]},
        },
        manifest,
    )
    original = manifest.read_bytes()

    data = _install_into(manifest, ["acme/c"], dev=False)

    assert data["dependencies"]["apm"] == ["acme/d"]
    assert data["devDependencies"]["apm"] == ["acme/e", declared]
    assert manifest.read_bytes() == original


def test_explicit_cli_ref_still_updates_the_kept_dev_declaration(tmp_path: Path) -> None:
    """The existing explicit-change rules apply to the declaration where it lives."""
    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(
        {"name": "p", "version": "1.0.0", "devDependencies": {"apm": ["acme/c#v1.0.0"]}},
        manifest,
    )

    data = _install_into(manifest, ["acme/c#v2.0.0"], dev=False)

    assert data["devDependencies"]["apm"] == ["acme/c#v2.0.0"]
    assert "acme/c#v2.0.0" not in (data.get("dependencies") or {}).get("apm", [])


def _install_skills(
    manifest: Path,
    declared: list,
    request: str,
    skills: tuple[str, ...],
    registry: bool = True,
    *,
    expect_refusal: bool = False,
    default_host: str | None = None,
) -> DependencyReference:
    """Install *request* with ``--skill`` under a default registry; return the reload."""
    from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml

    data: dict = {"name": "test", "version": "1.0.0", "dependencies": {"apm": declared}}
    if default_host is not None:
        data["default_host"] = default_host
    if registry:
        data["registries"] = {
            "default": "internal",
            "internal": {"url": "https://registry.example.test"},
        }
    dump_yaml_roundtrip(data, manifest)
    before = manifest.read_bytes()
    with patch("apm_cli.commands.install._validate_package_exists", return_value=True):
        packages, outcome = _validate_and_add_packages_to_apm_yml(
            [request],
            manifest_path=manifest,
            skill_subset=skills or None,
            skill_subset_from_cli=True,
        )
    if expect_refusal:
        assert not packages and outcome.invalid
        assert manifest.read_bytes() == before
    data = load_yaml(manifest)
    package = APMPackage.from_mapping(data, package_path=manifest.parent, manifest_path=manifest)
    return package.get_apm_dependencies()[0]


@pytest.mark.parametrize("declared", [[], ["acme/c#^1.0.0"]], ids=["new", "shorthand"])
def test_skill_pin_routes_shorthand_to_default_registry(tmp_path: Path, declared: list) -> None:
    """``--skill`` must not turn a default-registry shorthand into a Git dependency."""
    manifest = tmp_path / "apm.yml"
    loaded = _install_skills(manifest, declared, "acme/c#^1.0.0", ("alpha",))

    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {"id": "acme/c", "version": "^1.0.0", "skills": ["alpha"]}
    ]
    assert loaded.source == "registry"
    assert loaded.registry_name == "internal"


def test_skill_pin_keeps_registry_sub_path(tmp_path: Path) -> None:
    """A sub-path shorthand keeps its path in the registry entry."""
    manifest = tmp_path / "apm.yml"
    loaded = _install_skills(manifest, [], "acme/c/bundles/x#1.0.0", ("alpha",))

    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {"id": "acme/c", "path": "bundles/x", "version": "1.0.0", "skills": ["alpha"]}
    ]
    assert loaded.source == "registry"


def test_skill_pin_keeps_explicit_git_entry_on_git(tmp_path: Path) -> None:
    """An explicit ``git:`` entry stays on Git although a default registry is active."""
    manifest = tmp_path / "apm.yml"
    loaded = _install_skills(
        manifest, [{"git": "acme/c", "ref": "1.0.0"}], "acme/c#1.0.0", ("alpha",)
    )

    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {"git": "acme/c", "ref": "1.0.0", "skills": ["alpha"]}
    ]
    assert loaded.source == "git"


def test_skill_pin_keeps_named_host(tmp_path: Path) -> None:
    """A named host stays in the entry; it is never dropped from the identity."""
    manifest = tmp_path / "apm.yml"
    loaded = _install_skills(manifest, [], "gitlab.com/acme/c#1.0.0", ("alpha",))

    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {"git": "gitlab.com/acme/c", "ref": "1.0.0", "skills": ["alpha"]}
    ]
    assert loaded.host == "gitlab.com"


@pytest.mark.parametrize(
    ("declared", "asked"),
    [
        ([], "acme/skills#^1.0.0"),
        (["acme/skills#^1.0.0"], "acme/skills#^1.0.0"),
        (["acme/skills#^1.0.0"], "acme/skills"),
    ],
    ids=["new", "shorthand", "shorthand-no-version"],
)
def test_skill_pin_routes_shorthand_under_a_manifest_default_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: list, asked: str
) -> None:
    """#8096: ``default_host:`` alone must not move a ``--skill`` pin to Git.

    Without ``--skill`` the shorthand installs from the default registry, so
    the pin is saved as an ``id:`` entry that follows it, with ``GITHUB_HOST``
    unset.
    """
    monkeypatch.delenv("GITHUB_HOST", raising=False)
    manifest = tmp_path / "apm.yml"
    loaded = _install_skills(manifest, declared, asked, ("beta",), default_host="git.corp.example")

    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {"id": "acme/skills", "version": "^1.0.0", "skills": ["beta"]}
    ]
    assert loaded.source == "registry"
    assert loaded.registry_name == "internal"


def test_skill_pin_keeps_named_host_under_a_manifest_default_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: a host named in the request is not the manifest default host."""
    monkeypatch.delenv("GITHUB_HOST", raising=False)
    manifest = tmp_path / "apm.yml"
    loaded = _install_skills(
        manifest,
        [],
        "gitlab.com/acme/c#1.0.0",
        ("alpha",),
        default_host="git.corp.example",
    )

    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {"git": "gitlab.com/acme/c", "ref": "1.0.0", "skills": ["alpha"]}
    ]
    assert loaded.host == "gitlab.com"
    assert loaded.source == "git"


def test_skill_reset_keeps_default_registry_shorthand(tmp_path: Path) -> None:
    """``--skill '*'`` pins nothing, so the entry stays a shorthand."""
    manifest = tmp_path / "apm.yml"
    loaded = _install_skills(manifest, [], "acme/c#^1.0.0", ())

    assert load_yaml(manifest)["dependencies"]["apm"] == ["acme/c#^1.0.0"]
    assert loaded.source == "registry"


def test_skill_pin_without_version_is_refused(tmp_path: Path) -> None:
    """A registry-routed request without a version leaves apm.yml unchanged."""
    from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml

    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(
        {
            "name": "test",
            "version": "1.0.0",
            "registries": {"default": "r", "r": {"url": "https://registry.example.test"}},
            "dependencies": {"apm": []},
        },
        manifest,
    )
    original = manifest.read_bytes()

    _, outcome = _validate_and_add_packages_to_apm_yml(
        ["acme/c"], manifest_path=manifest, skill_subset=("alpha",), skill_subset_from_cli=True
    )

    assert "version selector required" in outcome.invalid[0][1]
    assert manifest.read_bytes() == original


def test_skill_pin_keeps_a_structured_source_on_git(tmp_path: Path) -> None:
    """A probed or catalog source is written as ``git:``; ``--skill`` does not reroute it."""
    resolved = DependencyReference.parse("acme/c/skills/x#1.0.0")
    with patch(
        "apm_cli.commands.install.resolve_parsed_dependency_reference",
        return_value=(resolved, True),
    ):
        manifest = tmp_path / "apm.yml"
        loaded = _install_skills(manifest, [], "acme/c/skills/x#1.0.0", ("alpha",))

    entry = load_yaml(manifest)["dependencies"]["apm"][0]
    assert "id" not in entry
    assert entry["skills"] == ["alpha"]
    assert loaded.source == "git"


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ([], {"id": "Acme/C", "version": "1.0.0", "skills": ["beta"]}),
        (["Acme/C#1.0.0"], {"id": "Acme/C", "version": "1.0.0", "skills": ["beta"]}),
        (
            [{"id": "Acme/C", "registry": "other", "version": "1.0.0", "skills": ["alpha"]}],
            {"id": "Acme/C", "registry": "other", "version": "1.0.0", "skills": ["alpha", "beta"]},
        ),
    ],
    ids=["new", "shorthand", "named-registry"],
)
def test_skill_pin_matches_mixed_case_under_an_enterprise_default_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: list, expected: dict
) -> None:
    """The registry folds casing the enterprise host keeps: one entry, selected by its key."""
    from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml

    monkeypatch.setenv("GITHUB_HOST", "ghes.corp.test")
    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(
        {
            "name": "test",
            "version": "1.0.0",
            "registries": {
                "default": "internal",
                "internal": {"url": "https://registry.example.test"},
                "other": {"url": "https://other.example.test"},
            },
            "dependencies": {"apm": declared},
        },
        manifest,
    )

    _, outcome = _validate_and_add_packages_to_apm_yml(
        ["Acme/C#1.0.0"], manifest_path=manifest, skill_subset=("beta",), skill_subset_from_cli=True
    )

    data = load_yaml(manifest)
    assert data["dependencies"]["apm"] == [expected]
    package = APMPackage.from_mapping(data, package_path=tmp_path, manifest_path=manifest)
    assert outcome.valid[0][0] == package.get_apm_dependencies()[0].to_canonical()


def test_skill_pin_without_a_default_registry_stays_on_git(tmp_path: Path) -> None:
    """Control: with no default registry, a ``--skill`` pin is written as before, on Git."""
    from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml

    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip({"name": "test", "version": "1.0.0", "dependencies": {"apm": []}}, manifest)
    with patch("apm_cli.commands.install._validate_package_exists", return_value=True):
        _validate_and_add_packages_to_apm_yml(
            ["acme/c#^1.0.0"],
            manifest_path=manifest,
            skill_subset=("alpha",),
            skill_subset_from_cli=True,
        )

    text = manifest.read_text(encoding="utf-8")
    assert "git:" in text and "id: acme/c" not in text, text
    data = load_yaml(manifest)
    package = APMPackage.from_mapping(data, package_path=manifest.parent, manifest_path=manifest)
    assert package.get_apm_dependencies()[0].source != "registry", text


_MIXED = "Acme/C#1.0.0"
_FOLDED = "acme/c#1.0.0"
_MIXED_ID = {"id": "Acme/C", "version": "1.0.0"}


@pytest.mark.parametrize(
    ("section", "declared", "requests", "expected_id"),
    [
        ("dependencies", [], [_MIXED, _FOLDED], "acme/c"),
        ("dependencies", [_MIXED], [_FOLDED, _MIXED], "Acme/C"),
        ("devDependencies", [_MIXED], [_MIXED], "Acme/C"),
        ("devDependencies", [_MIXED], [_FOLDED], "acme/c"),
        ("devDependencies", [_MIXED_ID], [_MIXED], "Acme/C"),
    ],
    ids=["batch-new", "batch-shorthand", "dev-shorthand", "dev-other-casing", "dev-id"],
)
def test_skill_pin_keeps_one_mixed_case_declaration_in_its_section(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    section: str,
    declared: list,
    requests: list[str],
    expected_id: str,
) -> None:
    """Casings the registry folds stay one entry, in the section that declares it."""
    from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml

    monkeypatch.setenv("GITHUB_HOST", "ghes.corp.test")
    manifest = tmp_path / "apm.yml"
    sections = {"dependencies": {"apm": ["acme/other#1.0.0"]}, "devDependencies": {"apm": []}}
    sections[section]["apm"] = [*sections[section]["apm"], *declared]
    dump_yaml_roundtrip(
        {
            "name": "test",
            "version": "1.0.0",
            "registries": {
                "default": "internal",
                "internal": {"url": "https://registry.example.test"},
            },
            **sections,
        },
        manifest,
    )

    _validate_and_add_packages_to_apm_yml(
        requests, manifest_path=manifest, skill_subset=("alpha",), skill_subset_from_cli=True
    )

    pinned = {"id": expected_id, "version": "1.0.0", "skills": ["alpha"]}
    data = load_yaml(manifest)
    found = {
        name: [entry for entry in data[name]["apm"] if entry != "acme/other#1.0.0"]
        for name in ("dependencies", "devDependencies")
    }
    assert found == {"dependencies": [], "devDependencies": [], section: [pinned]}
    assert "acme/other#1.0.0" in data["dependencies"]["apm"]


@pytest.mark.parametrize(
    ("skills", "kept"), [((), None), (("beta",), ["alpha", "beta"])], ids=["reset", "named"]
)
def test_skill_request_keeps_an_explicit_git_entry_on_git(
    tmp_path: Path, skills: tuple[str, ...], kept: list[str] | None
) -> None:
    """#7645: ``--skill '*'``, like a named ``--skill``, keeps an explicit ``git:``
    entry on Git under a default registry; '*' only drops its ``skills:``."""
    manifest = tmp_path / "apm.yml"
    declared = [{"git": "acme/c", "ref": "1.0.0", "skills": ["alpha"]}]
    loaded = _install_skills(manifest, declared, "acme/c#1.0.0", skills)

    expected = (
        {"git": "acme/c", "ref": "1.0.0"} if kept is None else {**declared[0], "skills": kept}
    )
    text = manifest.read_text(encoding="utf-8")
    assert load_yaml(manifest)["dependencies"]["apm"] == [expected], text
    assert loaded.source == "git", text


def test_skill_reset_on_a_git_entry_applies_the_requested_version(tmp_path: Path) -> None:
    """#7645 review: ``--skill '*'`` with a new version keeps the ``git:`` form and
    records the requested ``ref``, not the old one."""
    manifest = tmp_path / "apm.yml"
    declared = [{"git": "acme/c", "ref": "1.0.0", "skills": ["alpha"]}]
    loaded = _install_skills(manifest, declared, "acme/c#2.0.0", ())

    text = manifest.read_text(encoding="utf-8")
    assert load_yaml(manifest)["dependencies"]["apm"] == [{"git": "acme/c", "ref": "2.0.0"}], text
    assert loaded.source == "git", text


def test_skill_pin_in_other_casing_keeps_a_declared_git_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7632 review: an enterprise host keeps ``owner/repo`` casing, so ``Acme/C --skill
    beta`` is another package than the declared ``git: acme/c``: the declared entry is
    left as written and the request keeps its own casing, which the install refuses as
    two packages, as v1.0.0 does; it never writes into the declared entry or the registry."""
    monkeypatch.setenv("GITHUB_HOST", "ghes.corp.test")
    manifest = tmp_path / "apm.yml"
    declared = {"git": "acme/c", "ref": "1.0.0", "skills": ["alpha"]}
    _install_skills(manifest, [dict(declared)], "Acme/C#1.0.0", ("beta",))

    text = manifest.read_text(encoding="utf-8")
    entries = load_yaml(manifest)["dependencies"]["apm"]
    assert entries == [declared, {"git": "Acme/C", "ref": "1.0.0", "skills": ["beta"]}], text


_GIT = {"git": "acme/c", "ref": "1.0.0", "skills": ["alpha"]}


@pytest.mark.parametrize(
    ("ghes", "declared", "request_", "skills"),
    [
        (False, [{"git": "acme/c"}], "acme/c#1.0.0", ("beta",)),  # R3 no ref, named
        (False, [{"git": "acme/c"}], "acme/c#1.0.0", ()),  # R3 no ref, '*'
        (False, [{"git": "acme/c"}], "acme/c", ()),  # R3 no ref anywhere, '*'
        (False, [{"git": "acme/c#1.0.0"}], "acme/c#1.0.0", ("beta",)),  # R4 inline, named
        (False, [{"git": "acme/c#1.0.0"}], "acme/c#2.0.0", ()),  # R4 inline, '*' + new ref
        (True, [_GIT], "Acme/C#1.0.0", ("beta",)),  # R5 GHES casing, named
        (True, [_GIT], "Acme/C#1.0.0", ()),  # R5 GHES casing, '*'
        (True, [], "github.com/acme/c#1.0.0", ("beta",)),  # R7 non-default host
    ],
    ids=[
        "r3-named",
        "r3-reset",
        "r3-reset-noref",
        "r4-named",
        "r4-reset-ref",
        "r5-named",
        "r5-reset",
        "r7",
    ],
)
def test_skill_requests_never_move_a_declared_or_named_source_to_the_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ghes: bool,
    declared: list,
    request_: str,
    skills: tuple[str, ...],
) -> None:
    """#7632 class matrix: under a default registry, ``--skill`` (named or '*') never
    turns a declared ``git:`` entry or a host-named request into a registry entry, and
    a mixed-case wildcard reset must leave the declared entry alone (#7688)."""
    if ghes:
        monkeypatch.setenv("GITHUB_HOST", "ghes.corp.test")
    manifest = tmp_path / "apm.yml"
    _install_skills(
        manifest,
        [dict(d) for d in declared],
        request_,
        skills,
        expect_refusal=bool(ghes and declared and not skills),
    )

    text = manifest.read_text(encoding="utf-8")
    entries = load_yaml(manifest)["dependencies"]["apm"]
    assert not any(isinstance(e, dict) and "id" in e for e in entries), text
    data = load_yaml(manifest)
    package = APMPackage.from_mapping(data, package_path=manifest.parent, manifest_path=manifest)
    loaded = package.get_apm_dependencies()
    assert all(dep.source != "registry" for dep in loaded), text
    if not declared:
        # R7 parity guard: a host-named request writes v1.0.0's git: entry bytes.
        assert entries == [{"git": "github.com/acme/c", "ref": "1.0.0", "skills": ["beta"]}], text
    if ghes and declared:
        # Named requests keep their existing behaviour. A wildcard reset refuses
        # the second spelling before the writer can add it.
        expected = [declared[0]]
        if skills:
            expected.append({"git": "Acme/C", "ref": "1.0.0", "skills": ["beta"]})
        assert entries == expected, text
    elif declared:
        assert len(entries) == 1 and isinstance(entries[0], dict), text
        assert "git" in entries[0], text
        if not skills and request_.endswith("#2.0.0"):
            assert entries[0] == {"git": "acme/c", "ref": "2.0.0"}, text
        if not skills and "#" not in request_:
            assert entries[0] == {"git": "acme/c"}, text


def test_skill_pin_keeps_a_declared_non_default_registry(tmp_path: Path) -> None:
    """R10: a declared ``id:`` entry on a non-default registry keeps that registry."""
    from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml

    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(
        {
            "name": "test",
            "version": "1.0.0",
            "registries": {
                "default": "internal",
                "internal": {"url": "https://registry.example.test"},
                "other": {"url": "https://other.example.test"},
            },
            "dependencies": {"apm": [{"id": "acme/c", "version": "1.0.0", "registry": "other"}]},
        },
        manifest,
    )
    with patch("apm_cli.commands.install._validate_package_exists", return_value=True):
        _validate_and_add_packages_to_apm_yml(
            ["acme/c#1.0.0"],
            manifest_path=manifest,
            skill_subset=("beta",),
            skill_subset_from_cli=True,
        )
    text = manifest.read_text(encoding="utf-8")
    (entry,) = load_yaml(manifest)["dependencies"]["apm"]
    assert entry.get("registry") == "other", text
    assert entry.get("skills") == ["beta"], text


def test_skill_reset_matches_a_virtual_path_exactly(tmp_path: Path) -> None:
    """#7632 review: only the repository coordinates fold their casing; ``skills/foo``
    never resets the declared ``skills/Foo`` entry, which stays as written."""
    manifest = tmp_path / "apm.yml"
    upper = {"git": "acme/c/skills/Foo", "ref": "1.0.0", "skills": ["a"]}
    lower = {"git": "acme/c/skills/foo", "ref": "1.0.0", "skills": ["b"]}
    _install_skills(manifest, [dict(upper), dict(lower)], "acme/c/skills/foo#1.0.0", ())

    text = manifest.read_text(encoding="utf-8")
    entries = load_yaml(manifest)["dependencies"]["apm"]
    assert upper in entries, text
    assert lower not in entries, text
    assert {"git": "acme/c/skills/foo", "ref": "1.0.0"} in entries, text
    assert len(entries) == 2, text
    assert not any(isinstance(e, dict) and "id" in e for e in entries), text


_DECLARED_FIELDS = {
    "git": "acme/c",
    "path": "skills/x",
    "ref": "1.0.0",
    "alias": "cx",
    "skills": ["alpha"],
    "targets": ["claude"],
}


@pytest.mark.parametrize(
    ("declared", "request_", "expected"),
    [
        (
            _DECLARED_FIELDS,
            "acme/c/skills/x#1.0.0",
            {"git": "acme/c", "path": "skills/x", "ref": "1.0.0"},
        ),
        (
            {"git": "https://git.corp.test:9443/acme/c", "ref": "1.0.0", "skills": ["alpha"]},
            "https://git.corp.test:9443/acme/c#1.0.0",
            {"git": "https://git.corp.test:9443/acme/c", "ref": "1.0.0"},
        ),
        (
            {
                "git": "https://art.corp.test/artifactory/github/acme/c",
                "ref": "1.0.0",
                "skills": ["a"],
            },
            "https://art.corp.test/artifactory/github/acme/c#1.0.0",
            {"git": "https://art.corp.test/artifactory/github/acme/c", "ref": "1.0.0"},
        ),
    ],
    ids=["path", "port", "prefix"],
)
def test_skill_reset_keeps_every_declared_source_coordinate(
    tmp_path: Path, declared: dict, request_: str, expected: dict
) -> None:
    """#7632 review: under a default registry, ``--skill '*'`` on a declared ``git:``
    entry keeps its source coordinates (path, host, port, prefix, ref) and drops only
    its ``skills``, ``targets`` and ``alias``."""
    manifest = tmp_path / "apm.yml"
    _install_skills(manifest, [dict(declared)], request_, ())

    text = manifest.read_text(encoding="utf-8")
    assert load_yaml(manifest)["dependencies"]["apm"] == [expected], text


@pytest.mark.parametrize(
    ("kept", "reset"),
    [
        ("https://git.corp.test:8443/acme/c", "https://git.corp.test:9443/acme/c"),
        (
            "https://art.corp.test/artifactory/github/acme/c",
            "https://art.corp.test/artifactory/mirror/acme/c",
        ),
    ],
    ids=["port", "prefix"],
)
def test_skill_reset_matches_a_port_and_prefix_exactly(
    tmp_path: Path, kept: str, reset: str
) -> None:
    """#7632 review: a ``git:`` entry on another port or repository prefix of the same
    host is another source; ``--skill '*'`` on one never rewrites the other."""
    manifest = tmp_path / "apm.yml"
    other = {"git": kept, "ref": "1.0.0", "skills": ["a"]}
    target = {"git": reset, "ref": "1.0.0", "skills": ["b"]}
    _install_skills(manifest, [dict(other), dict(target)], f"{reset}#1.0.0", ())

    text = manifest.read_text(encoding="utf-8")
    assert load_yaml(manifest)["dependencies"]["apm"] == [
        other,
        {"git": reset, "ref": "1.0.0"},
    ], text


@pytest.mark.parametrize(
    ("request_", "ref", "registry"),
    [
        ("acme/c/skills/x", "1.0.0", False),
        ("acme/c/skills/x#2.0.0", "2.0.0", False),
        ("acme/c/skills/x#2.0.0", "2.0.0", True),
    ],
    ids=["bare", "ref", "ref-registry"],
)
def test_named_skill_keeps_every_declared_field(
    tmp_path: Path, request_: str, ref: str, registry: bool
) -> None:
    """#7664: a named ``--skill`` on a declared ``git:`` entry keeps its path, alias and
    targets as written; ``skills`` gains the named skill, and a ref the request names
    replaces the declared one."""
    manifest = tmp_path / "apm.yml"
    _install_skills(manifest, [dict(_DECLARED_FIELDS)], request_, ("beta",), registry)

    text = manifest.read_text(encoding="utf-8")
    expected = {**_DECLARED_FIELDS, "ref": ref, "skills": ["alpha", "beta"]}
    assert load_yaml(manifest)["dependencies"]["apm"] == [expected], text


_CORP = "https://git.corp.test"


@pytest.mark.parametrize(
    ("request_", "skills", "registry", "updated"),
    [
        ("acme/c", ("beta",), False, {"skills": ["b", "beta"]}),
        ("acme/c", ("beta",), True, {"skills": ["b", "beta"]}),
        ("acme/c", (), True, None),
        ("ACME/c", ("beta",), False, "new"),
        ("ACME/c", ("beta",), True, "new"),
    ],
    ids=["named", "named-registry", "reset-registry", "other-casing", "other-casing-registry"],
)
def test_skill_request_matches_a_non_github_repository_casing_exactly(
    tmp_path: Path, request_: str, skills: tuple[str, ...], registry: bool, updated: object
) -> None:
    """#7632 review: only a GitHub host folds owner/repo casing; on another host
    ``Acme/C`` and ``acme/c`` are two sources. ``--skill`` (named or '*') on one never
    rewrites the other, and a request in a third casing rewrites neither."""
    manifest = tmp_path / "apm.yml"
    other = {"git": f"{_CORP}/Acme/C", "ref": "1.0.0", "skills": ["a"]}
    target = {"git": f"{_CORP}/acme/c", "ref": "1.0.0", "skills": ["b"]}
    declared = [dict(other), dict(target)]
    _install_skills(manifest, declared, f"{_CORP}/{request_}#1.0.0", skills, registry)

    text = manifest.read_text(encoding="utf-8")
    entries = load_yaml(manifest)["dependencies"]["apm"]
    assert entries[0] == other, text
    if updated == "new":
        assert entries[1] == target and len(entries) == 3, text
        assert not any(isinstance(e, dict) and "id" in e for e in entries), text
    else:
        expected = {k: v for k, v in target.items() if k != "skills"}
        assert entries[1:] == [{**expected, **(updated or {})}], text
