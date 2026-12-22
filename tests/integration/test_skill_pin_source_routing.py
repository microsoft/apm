"""``apm install <pkg> --skill`` keeps each declared source in apm.yml (#7632).

PROMISE: routing.requests_keep_declared_origin -- a ``--skill`` request is written
where apm.yml declares its package: a registry shorthand on the default registry, a
declared ``git:`` entry on Git with its coordinates, and owner/repo casing folds only
on a GitHub host (source: install/skill_pin_identity.same_declared_package).

The manifest step runs in this process against the real config file and apm.yml;
the binary cells in test_registry_skill_pin_lifecycle.py cover the download side.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml
from apm_cli.config import _invalidate_config_cache
from apm_cli.utils.yaml_io import dump_yaml_roundtrip, load_yaml

pytestmark = [
    pytest.mark.integration,
    pytest.mark.component,
    pytest.mark.promise("P-OWN-consumer-manifest-rewrite"),
]

_REGISTRIES = {"default": "internal", "internal": {"url": "https://registry.example.test"}}
_CORP = "https://git.corp.test"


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


def _add(tmp_path: Path, declared: list, request: str, skills: tuple, registry: bool) -> Path:
    manifest = tmp_path / "apm.yml"
    data: dict = {"name": "t", "version": "1.0.0", "dependencies": {"apm": declared}}
    if registry:
        data["registries"] = _REGISTRIES
    dump_yaml_roundtrip(data, manifest)
    _validate_and_add_packages_to_apm_yml(
        [request],
        manifest_path=manifest,
        skill_subset=skills or None,
        skill_subset_from_cli=True,
    )
    return manifest


@pytest.mark.parametrize("declared", [[], ["acme/c#^1.0.0"]], ids=["new", "shorthand"])
def test_named_pin_on_a_registry_shorthand_writes_a_registry_entry(
    tmp_path: Path, declared: list
) -> None:
    """A named ``--skill`` on a shorthand the default registry claims writes an ``id:``
    entry, never a ``git:`` one."""
    manifest = _add(tmp_path, list(declared), "acme/c#^1.0.0", ("alpha",), registry=True)

    text = manifest.read_text(encoding="utf-8")
    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {"id": "acme/c", "version": "^1.0.0", "skills": ["alpha"]}
    ], text


def test_reset_under_a_registry_keeps_the_declared_git_coordinates(tmp_path: Path) -> None:
    """``--skill '*'`` on a declared ``git:`` entry keeps git, path and ref and drops
    only skills, targets and alias; no registry entry appears."""
    declared = {
        "git": "acme/c",
        "path": "skills/x",
        "ref": "1.0.0",
        "alias": "cx",
        "skills": ["alpha"],
        "targets": ["claude"],
    }
    manifest = _add(tmp_path, [declared], "acme/c/skills/x#1.0.0", (), registry=True)

    text = manifest.read_text(encoding="utf-8")
    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {"git": "acme/c", "path": "skills/x", "ref": "1.0.0"}
    ], text


@pytest.mark.parametrize("registry", [False, True], ids=["no-registry", "registry"])
@pytest.mark.parametrize(
    ("ghes", "git", "request_"),
    [
        (False, "acme/c", "Acme/C#1.0.0"),
        (False, "https://acme.ghe.com/acme/c", "https://acme.ghe.com/Acme/C#1.0.0"),
        (True, "https://ghes.corp.test/acme/c", "https://ghes.corp.test/Acme/C#1.0.0"),
    ],
    ids=["github", "ghe-com", "github-host"],
)
def test_a_github_host_folds_repository_casing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ghes: bool,
    git: str,
    request_: str,
    registry: bool,
) -> None:
    """On a GitHub host ``Acme/C`` names the declared ``acme/c`` entry: a named
    ``--skill`` adds to it, never replaces it and never writes a registry entry. Under
    ``GITHUB_HOST`` the request's casing adds a second entry (a known limitation tracked
    separately); the declared entry still stays as written."""
    if ghes:
        monkeypatch.setenv("GITHUB_HOST", "ghes.corp.test")
    declared = {"git": git, "ref": "1.0.0", "skills": ["alpha"]}
    manifest = _add(tmp_path, [dict(declared)], request_, ("beta",), registry)

    text = manifest.read_text(encoding="utf-8")
    entries = load_yaml(manifest)["dependencies"]["apm"]
    assert not any(isinstance(e, dict) and "id" in e for e in entries), text
    if ghes:
        assert entries[0] == declared, text
    else:
        assert entries == [{**declared, "skills": ["alpha", "beta"]}], text


@pytest.mark.parametrize(
    ("skills", "registry"),
    [(("beta",), False), (("beta",), True), ((), True)],
    ids=["named", "named-registry", "reset-registry"],
)
def test_another_host_matches_repository_casing_exactly(
    tmp_path: Path, skills: tuple, registry: bool
) -> None:
    """On a non-GitHub host ``Acme/C`` and ``acme/c`` are two sources: ``--skill`` on
    one leaves the other byte-equal."""
    other = {"git": f"{_CORP}/Acme/C", "ref": "1.0.0", "skills": ["a"]}
    target = {"git": f"{_CORP}/acme/c", "ref": "1.0.0", "skills": ["b"]}
    manifest = _add(
        tmp_path, [dict(other), dict(target)], f"{_CORP}/acme/c#1.0.0", skills, registry
    )

    text = manifest.read_text(encoding="utf-8")
    updated = {"git": f"{_CORP}/acme/c", "ref": "1.0.0"}
    if skills:
        updated["skills"] = ["b", "beta"]
    assert load_yaml(manifest)["dependencies"]["apm"] == [other, updated], text


_KEPT = {"alias": "cx", "targets": ["claude"], "skills": ["alpha"]}
_OTHER = {"other": {"url": "https://other.example.test"}}


@pytest.mark.parametrize("version", ["1.0.0", "2.0.0"], ids=["same-version", "new-version"])
@pytest.mark.parametrize(
    ("declared", "request_", "registries"),
    [
        ({"id": "acme/c", "version": "1.0.0", **_KEPT}, "acme/c", {}),
        ({"id": "acme/c", "registry": "other", "version": "1.0.0", **_KEPT}, "acme/c", _OTHER),
        (
            {"id": "acme/c", "path": "bundles/x", "version": "1.0.0", **_KEPT},
            "acme/c/bundles/x",
            {},
        ),
    ],
    ids=["id-default", "id-other", "id-path"],
)
def test_named_skill_keeps_every_field_of_a_registry_entry(
    tmp_path: Path, declared: dict, request_: str, registries: dict, version: str
) -> None:
    """#7664: a named ``--skill`` on a declared ``id:`` entry keeps its registry, path,
    alias and targets; only ``skills`` grows, and a named version replaces ``version``."""
    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(
        {
            "name": "t",
            "version": "1.0.0",
            "registries": {**_REGISTRIES, **registries},
            "dependencies": {"apm": [dict(declared)]},
        },
        manifest,
    )
    _validate_and_add_packages_to_apm_yml(
        [f"{request_}#{version}"],
        manifest_path=manifest,
        skill_subset=("beta",),
        skill_subset_from_cli=True,
    )

    text = manifest.read_text(encoding="utf-8")
    expected = {**declared, "version": version, "skills": ["alpha", "beta"]}
    assert load_yaml(manifest)["dependencies"]["apm"] == [expected], text


@pytest.mark.parametrize("registry", [False, True], ids=["no-registry", "registry"])
def test_named_skill_keeps_every_field_of_a_local_path_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: bool
) -> None:
    """#7664: a named ``--skill`` on a declared local ``path:`` entry keeps its alias and
    targets; only ``skills`` grows."""
    package = tmp_path / "pkg"
    for name in ("alpha", "beta"):
        skill = package / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {name}\n---\n{name}\n", encoding="utf-8"
        )
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    declared = {"path": "./pkg", **_KEPT}
    manifest = _add(tmp_path, [dict(declared)], "./pkg", ("beta",), registry)

    text = manifest.read_text(encoding="utf-8")
    assert load_yaml(manifest)["dependencies"]["apm"] == [
        {**declared, "skills": ["alpha", "beta"]}
    ], text
