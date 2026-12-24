"""``apm install <pkg> --skill`` keeps the shape apm.yml declares (#7632).

PROMISE: P-OWN-consumer-manifest-rewrite -- a ``--skill`` request rewrites the one
declaration apm.yml already holds for its package: a declared ``git:`` entry keeps its
path, alias and targets (#7664), a ``--dev`` request reuses the devDependencies
declaration in whatever casing the registry folds, and a registry request without a
version selector leaves apm.yml byte-equal. Under a default registry, a catalog plugin
with an absolute source, a local path, an ``http://`` URL and a user-scope ``git:``
declaration each keep their own form; none becomes an ``id:`` entry.

The manifest step runs in this process against the real config file and apm.yml;
every ref is a semver tag, so no Git probe reaches the network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml
from apm_cli.config import _invalidate_config_cache
from apm_cli.core.scope import InstallScope
from apm_cli.utils.yaml_io import dump_yaml_roundtrip, load_yaml

pytestmark = [
    pytest.mark.integration,
    pytest.mark.component,
    pytest.mark.promise("P-OWN-consumer-manifest-rewrite"),
]

_REGISTRIES = {"default": "internal", "internal": {"url": "https://registry.example.test"}}


@pytest.fixture(autouse=True)
def _registries_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "apm-home"
    home.mkdir()
    (home / "config.json").write_text(
        json.dumps({"experimental": {"registries": True}}), encoding="utf-8"
    )
    monkeypatch.setenv("APM_HOME", str(home))
    monkeypatch.delenv("GITHUB_HOST", raising=False)
    _invalidate_config_cache()
    yield
    _invalidate_config_cache()


def _write(tmp_path: Path, sections: dict, registry: bool) -> Path:
    manifest = tmp_path / "apm.yml"
    data: dict = {"name": "t", "version": "1.0.0", **sections}
    if registry:
        data["registries"] = _REGISTRIES
    dump_yaml_roundtrip(data, manifest)
    return manifest


def _add(manifest: Path, requests: list[str], skills: tuple, dev: bool = False):
    return _validate_and_add_packages_to_apm_yml(
        requests,
        manifest_path=manifest,
        dev=dev,
        skill_subset=skills or None,
        skill_subset_from_cli=True,
    )


@pytest.mark.parametrize(
    ("request_", "registry", "ref"),
    [
        ("acme/c/skills/x#1.0.0", False, "1.0.0"),
        ("acme/c/skills/x#2.0.0", False, "2.0.0"),
        ("acme/c/skills/x#2.0.0", True, "2.0.0"),
    ],
    ids=["same-ref", "new-ref", "new-ref-registry"],
)
def test_named_skill_keeps_the_declared_git_fields(
    tmp_path: Path, request_: str, registry: bool, ref: str
) -> None:
    """#7664: a named ``--skill`` on a declared ``git:`` entry adds the skill and keeps
    path, alias and targets; a new ``#ref`` replaces only the declared ref."""
    declared = {
        "git": "acme/c",
        "path": "skills/x",
        "ref": "1.0.0",
        "alias": "cx",
        "skills": ["alpha"],
        "targets": ["claude"],
    }
    manifest = _write(tmp_path, {"dependencies": {"apm": [declared]}}, registry)

    _add(manifest, [request_], ("beta",))

    text = manifest.read_text(encoding="utf-8")
    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {
            "git": "acme/c",
            "path": "skills/x",
            "ref": ref,
            "alias": "cx",
            "skills": ["alpha", "beta"],
            "targets": ["claude"],
        }
    ], text


_MIXED = "Acme/C#1.0.0"
_FOLDED = "acme/c#1.0.0"
_MIXED_ID = {"id": "Acme/C", "version": "1.0.0"}


@pytest.mark.parametrize("dev", [True, False], ids=["dev-flag", "no-dev-flag"])
@pytest.mark.parametrize(
    ("declared", "request_", "expected_id"),
    [
        ([_MIXED], _MIXED, "Acme/C"),
        ([_MIXED], _FOLDED, "acme/c"),
        ([_MIXED_ID], _MIXED, "Acme/C"),
    ],
    ids=["dev-shorthand", "dev-other-casing", "dev-id"],
)
def test_skill_pin_reuses_the_dev_declaration_in_any_casing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared: list,
    request_: str,
    expected_id: str,
    dev: bool,
) -> None:
    """A casing the registry folds names the devDependencies declaration: the pin
    stays there, and no second declaration appears in either section."""
    monkeypatch.setenv("GITHUB_HOST", "ghes.corp.test")
    manifest = _write(
        tmp_path,
        {
            "dependencies": {"apm": ["acme/other#1.0.0"]},
            "devDependencies": {"apm": list(declared)},
        },
        registry=True,
    )

    _add(manifest, [request_], ("alpha",), dev=dev)

    text = manifest.read_text(encoding="utf-8")
    data = load_yaml(manifest)
    assert data["dependencies"]["apm"] == ["acme/other#1.0.0"], text
    assert data["devDependencies"]["apm"] == [
        {"id": expected_id, "version": "1.0.0", "skills": ["alpha"]}
    ], text


def test_skill_pin_without_a_version_uses_the_declared_git_entry(tmp_path: Path) -> None:
    """A declared ``git:`` entry supplies the ref and stays on Git (#7646)."""
    declared = {"git": "acme/c", "ref": "1.0.0", "skills": ["alpha"]}
    manifest = _write(tmp_path, {"dependencies": {"apm": [declared]}}, registry=True)

    _add(manifest, ["acme/c"], ("beta",))

    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {**declared, "skills": ["alpha", "beta"]}
    ], manifest.read_text(encoding="utf-8")


def test_undeclared_skill_pin_without_a_version_leaves_apm_yml_unchanged(tmp_path: Path) -> None:
    """A registry-routed ``--skill`` request with no version selector is refused when
    apm.yml does not declare the package, and apm.yml stays byte-equal."""
    declared = {"git": "acme/other", "ref": "1.0.0"}
    manifest = _write(tmp_path, {"dependencies": {"apm": [declared]}}, registry=True)
    original = manifest.read_bytes()

    _, outcome = _add(manifest, ["acme/c"], ("beta",))

    assert "version selector required" in outcome.invalid[0][1], outcome.invalid
    assert manifest.read_bytes() == original, manifest.read_text(encoding="utf-8")


class _CatalogStringResolution(tuple):
    """The catalog's answer at the resolver boundary: a canonical string only."""

    dependency_reference = None
    cross_repo_misconfig_risk = None

    def provenance(self, marketplace_name: str, plugin_name: str) -> dict:
        return {"discovered_via": marketplace_name, "marketplace_plugin_name": plugin_name}


def test_catalog_plugin_with_an_absolute_source_stays_on_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A catalog plugin whose source is an absolute ``owner/repo`` ref is written as a
    ``git:`` entry under ``--skill``; the default registry never claims it."""
    resolution = _CatalogStringResolution(("acme/tool#1.0.0", None))
    monkeypatch.setattr(
        "apm_cli.marketplace.resolver.resolve_marketplace_plugin",
        lambda *args, **kwargs: resolution,
    )
    manifest = _write(tmp_path, {"dependencies": {"apm": []}}, registry=True)

    _add(manifest, ["tool@catalog"], ("alpha",))

    text = manifest.read_text(encoding="utf-8")
    entries = load_yaml(manifest)["dependencies"]["apm"]
    assert "id:" not in text, text
    assert entries == [{"git": "acme/tool", "ref": "1.0.0", "skills": ["alpha"]}], text


def test_local_path_skill_pin_writes_a_path_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local package request under a default registry is written as a ``path:``
    entry, never an ``id:`` or ``git:`` one."""
    package = tmp_path / "pkg"
    (package / "skills" / "alpha").mkdir(parents=True)
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    (package / "skills" / "alpha" / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: a\n---\nbody\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    manifest = _write(tmp_path, {"dependencies": {"apm": []}}, registry=True)

    _add(manifest, ["./pkg"], ("alpha",))

    text = manifest.read_text(encoding="utf-8")
    assert "id:" not in text and "git:" not in text, text
    assert load_yaml(manifest)["dependencies"]["apm"] == [{"path": "./pkg", "skills": ["alpha"]}], (
        text
    )


_INSECURE = "http://git.corp.test/acme/c#1.0.0"


def test_insecure_url_skill_pin_is_refused_without_allow_insecure(tmp_path: Path) -> None:
    """An ``http://`` request without ``allow_insecure`` is refused and apm.yml stays
    byte-equal; the default registry never claims it."""
    manifest = _write(tmp_path, {"dependencies": {"apm": []}}, registry=True)
    original = manifest.read_bytes()

    _, outcome = _validate_and_add_packages_to_apm_yml(
        [_INSECURE],
        manifest_path=manifest,
        skill_subset=("alpha",),
        skill_subset_from_cli=True,
        allow_insecure=False,
    )

    assert outcome.invalid == [
        (
            _INSECURE,
            f"{_INSECURE} -- HTTP dependency (unencrypted)\n"
            "To install:\n"
            "  1. Set allow_insecure: true on the dep in apm.yml\n"
            "  2. Pass --allow-insecure to apm install",
        )
    ]
    assert manifest.read_bytes() == original, manifest.read_text(encoding="utf-8")


def test_insecure_url_skill_pin_with_allow_insecure_stays_on_git(tmp_path: Path) -> None:
    """With ``allow_insecure`` the ``http://`` request is written as a ``git:`` entry
    carrying ``allow_insecure: true``, never an ``id:`` entry."""
    manifest = _write(tmp_path, {"dependencies": {"apm": []}}, registry=True)

    _, outcome = _validate_and_add_packages_to_apm_yml(
        [_INSECURE],
        manifest_path=manifest,
        skill_subset=("alpha",),
        skill_subset_from_cli=True,
        allow_insecure=True,
    )

    text = manifest.read_text(encoding="utf-8")
    assert outcome.invalid == [], outcome.invalid
    assert "id:" not in text, text
    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {
            "git": "http://git.corp.test/acme/c",
            "ref": "1.0.0",
            "allow_insecure": True,
            "skills": ["alpha"],
        }
    ], text


def test_user_scope_skill_pin_keeps_the_declared_git_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At user scope a named ``--skill`` on a declared ``git:`` entry keeps ref, alias
    and targets and adds the skill; the default registry never claims it."""
    monkeypatch.setenv("HOME", str(tmp_path))
    user_dir = tmp_path / ".apm"
    user_dir.mkdir()
    declared = {
        "git": "acme/c",
        "ref": "1.0.0",
        "alias": "kc",
        "targets": ["claude"],
        "skills": ["alpha"],
    }
    manifest = _write(user_dir, {"dependencies": {"apm": [declared]}}, registry=True)

    _validate_and_add_packages_to_apm_yml(
        ["acme/c#1.0.0"],
        manifest_path=manifest,
        scope=InstallScope.USER,
        skill_subset=("beta",),
        skill_subset_from_cli=True,
    )

    text = manifest.read_text(encoding="utf-8")
    assert "id:" not in text, text
    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {
            "git": "acme/c",
            "ref": "1.0.0",
            "alias": "kc",
            "targets": ["claude"],
            "skills": ["alpha", "beta"],
        }
    ], text
