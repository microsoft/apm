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
    """On github.com and ``*.ghe.com`` ``Acme/C`` names the declared ``acme/c`` entry: a
    named ``--skill`` adds to that one entry. ``GITHUB_HOST`` keeps casing, so there the
    declared entry stays as written and the request keeps its own casing, which the
    install refuses as two packages (v1.0.0). Neither writes a registry entry."""
    if ghes:
        monkeypatch.setenv("GITHUB_HOST", "ghes.corp.test")
    declared = {"git": git, "ref": "1.0.0", "skills": ["alpha"]}
    manifest = _add(tmp_path, [dict(declared)], request_, ("beta",), registry)

    text = manifest.read_text(encoding="utf-8")
    entries = load_yaml(manifest)["dependencies"]["apm"]
    if ghes:
        request = {"git": "Acme/C", "ref": "1.0.0", "skills": ["beta"]}
        assert entries == [declared, request], text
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


_HTTP = "http://git.corp.test/acme/c"


@pytest.mark.parametrize("registry", [False, True], ids=["no-registry", "registry"])
@pytest.mark.parametrize(
    ("declared", "request_", "skills", "updated"),
    [
        ({"git": _HTTP}, f"{_HTTP}#1.0.0", ("beta",), {"skills": ["alpha", "beta"]}),
        (
            {"git": _HTTP},
            f"{_HTTP}#2.0.0",
            ("beta",),
            {"ref": "2.0.0", "skills": ["alpha", "beta"]},
        ),
        ({"git": _HTTP}, f"{_HTTP}#2.0.0", None, {"ref": "2.0.0"}),
    ],
    ids=["named-same-ref", "named-new-ref", "plain-new-ref"],
)
@pytest.mark.parametrize("consented", [True, False], ids=["declared-consent", "flag-only"])
def test_an_insecure_git_entry_keeps_every_declared_field(
    tmp_path: Path,
    declared: dict,
    request_: str,
    skills: tuple | None,
    updated: dict,
    registry: bool,
    consented: bool,
) -> None:
    """#7664: ``install http://...#<ref>`` with ``--allow-insecure`` on a declared
    ``git: http://...`` entry keeps alias, targets and ``allow_insecure``; a named
    ``--skill`` only grows ``skills`` and a requested ref replaces ``ref``. The flag on
    the command is the consent that writes ``allow_insecure: true``."""
    consent = {"allow_insecure": True} if consented else {}
    entry = {**declared, "ref": "1.0.0", **consent, **_KEPT}
    manifest = tmp_path / "apm.yml"
    data: dict = {"name": "t", "version": "1.0.0", "dependencies": {"apm": [dict(entry)]}}
    if registry:
        data["registries"] = _REGISTRIES
    dump_yaml_roundtrip(data, manifest)
    _validate_and_add_packages_to_apm_yml(
        [request_],
        manifest_path=manifest,
        allow_insecure=True,
        skill_subset=skills,
        skill_subset_from_cli=bool(skills),
    )

    text = manifest.read_text(encoding="utf-8")
    expected = {**entry, "allow_insecure": True, **updated}
    assert load_yaml(manifest)["dependencies"]["apm"] == [expected], text


@pytest.mark.parametrize("skills", [("beta",), None], ids=["named", "plain"])
def test_an_insecure_git_entry_with_a_path_is_not_rewritten_by_a_url_request(
    tmp_path: Path, skills: tuple | None
) -> None:
    """A ``git: http://...`` entry with ``path:`` cannot be named by an ``http://`` URL:
    a URL with a sub-path is refused, so the declared entry stays byte-equal."""
    entry = {"git": _HTTP, "path": "skills/x", "ref": "1.0.0", "allow_insecure": True, **_KEPT}
    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(
        {"name": "t", "version": "1.0.0", "dependencies": {"apm": [entry]}}, manifest
    )
    before = manifest.read_bytes()
    _, outcome = _validate_and_add_packages_to_apm_yml(
        [f"{_HTTP}/skills/x#2.0.0"],
        manifest_path=manifest,
        allow_insecure=True,
        skill_subset=skills,
        skill_subset_from_cli=bool(skills),
    )

    assert "A subpath cannot be embedded in a git URL" in outcome.invalid[0][1]
    assert manifest.read_bytes() == before


@pytest.mark.parametrize("declared_consent", [False, True], ids=["undeclared", "declared"])
@pytest.mark.parametrize("skills", [("beta",), None], ids=["named", "plain-new-ref"])
def test_an_insecure_git_entry_without_consent_is_refused(
    tmp_path: Path, skills: tuple | None, declared_consent: bool
) -> None:
    """``allow_insecure`` is written only with consent: a declared ``git: http://...``
    entry without it, requested without ``--allow-insecure``, is refused and apm.yml
    stays byte-equal, for a named ``--skill`` and a plain ``#ref`` alike. A declared
    ``allow_insecure: true`` is no consent for this command either."""
    consent = {"allow_insecure": True} if declared_consent else {}
    entry = {"git": _HTTP, "ref": "1.0.0", **consent, **_KEPT}
    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(
        {"name": "t", "version": "1.0.0", "dependencies": {"apm": [entry]}}, manifest
    )
    before = manifest.read_bytes()
    _, outcome = _validate_and_add_packages_to_apm_yml(
        [f"{_HTTP}#2.0.0"],
        manifest_path=manifest,
        skill_subset=skills,
        skill_subset_from_cli=bool(skills),
    )

    assert outcome.valid == [], outcome
    assert "HTTP dependency (unencrypted)" in outcome.invalid[0][1]
    assert manifest.read_bytes() == before


@pytest.mark.parametrize(
    ("git", "request_"),
    [
        ("https://git.corp.test/acme/c", "https://git.corp.test/acme/c#1.0.0"),
        ("acme/c", "acme/c#1.0.0"),
    ],
    ids=["https", "shorthand"],
)
def test_a_secure_git_entry_never_gains_allow_insecure(
    tmp_path: Path, git: str, request_: str
) -> None:
    """A named ``--skill`` on an https or shorthand ``git:`` entry keeps it as declared and
    never writes ``allow_insecure``."""
    entry = {"git": git, "ref": "1.0.0", **_KEPT}
    manifest = _add(tmp_path, [dict(entry)], request_, ("beta",), registry=False)

    text = manifest.read_text(encoding="utf-8")
    assert "allow_insecure" not in text, text
    assert load_yaml(manifest)["dependencies"]["apm"] == [{**entry, "skills": ["alpha", "beta"]}], (
        text
    )
