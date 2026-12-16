"""A later OpenAPM minor's unknown nested fields are ignored and kept (#6625)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.config import _invalidate_config_cache, get_config_file
from apm_cli.models.apm_package import APMPackage, clear_apm_yml_cache
from apm_cli.utils.yaml_io import dump_yaml

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-newer-minor-manifest")]

_SCHEMAS = "https://microsoft.github.io/apm/specs/schemas/"
NEWER = f"{_SCHEMAS}manifest-1.1.0.schema.json"
KNOWN = f"{_SCHEMAS}manifest-1.0.0-rc.1.schema.json"

NESTED_UNKNOWN = {
    "git": ({"git": "https://github.com/acme/pkg.git", "future_field": 1}, "Unsupported field"),
    "registry": (
        {"registry": "corp", "id": "acme/pkg", "version": "1.0.0", "future_field": 1},
        "has unknown fields",
    ),
    "marketplace": (
        {"name": "pkg", "marketplace": "acme", "future_field": 1},
        "Unknown keys in marketplace dependency",
    ),
}


@pytest.fixture(autouse=True)
def _enable_package_registry() -> None:
    clear_apm_yml_cache()
    config_file = Path(get_config_file())
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(json.dumps({"experimental": {"registries": True}}), encoding="utf-8")
    _invalidate_config_cache()


def _write(tmp_path: Path, schema: str, document: dict) -> Path:
    manifest = tmp_path / "apm.yml"
    dump_yaml({"$schema": schema, "name": "demo", "version": "1.0.0", **document}, manifest)
    return manifest


@pytest.mark.parametrize("kind", sorted(NESTED_UNKNOWN))
def test_a_later_minor_ignores_an_unknown_nested_dependency_field(
    tmp_path: Path, kind: str
) -> None:
    entry, _message = NESTED_UNKNOWN[kind]
    registries = {"registries": {"corp": "https://registry.example.invalid"}}
    manifest = _write(tmp_path, NEWER, {**registries, "dependencies": {"apm": [entry]}})

    package = APMPackage.from_apm_yml(manifest)

    assert len(package.get_apm_dependencies()) == 1
    assert "future_field" in manifest.read_text(encoding="utf-8")


@pytest.mark.parametrize("kind", sorted(NESTED_UNKNOWN))
def test_the_known_version_still_rejects_an_unknown_nested_field(tmp_path: Path, kind: str) -> None:
    entry, message = NESTED_UNKNOWN[kind]
    registries = {"registries": {"corp": "https://registry.example.invalid"}}
    manifest = _write(tmp_path, KNOWN, {**registries, "dependencies": {"apm": [entry]}})

    with pytest.raises(ValueError, match=message):
        APMPackage.from_apm_yml(manifest)


def test_a_later_minor_ignores_an_unknown_registry_field(tmp_path: Path) -> None:
    body = {"url": "https://registry.example.invalid", "future_option": True}
    manifest = _write(tmp_path, NEWER, {"registries": {"corp": body}})

    package = APMPackage.from_apm_yml(manifest)

    assert package.registries == {"corp": "https://registry.example.invalid"}


def test_leniency_does_not_leak_into_the_next_manifest(tmp_path: Path) -> None:
    body = {"url": "https://registry.example.invalid", "future_option": True}
    (tmp_path / "a").mkdir()
    APMPackage.from_apm_yml(_write(tmp_path / "a", NEWER, {"registries": {"corp": body}}))
    (tmp_path / "b").mkdir()
    known = _write(tmp_path / "b", KNOWN, {"registries": {"corp": body}})

    with pytest.raises(ValueError, match="has unknown fields"):
        APMPackage.from_apm_yml(known)


def test_a_later_minor_mcp_entry_keeps_unknown_keys_without_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server = {"name": "srv", "registry": False, "transport": "stdio", "command": "srv"}
    manifest = _write(tmp_path, NEWER, {"dependencies": {"mcp": [{**server, "future_key": 1}]}})

    package = APMPackage.from_apm_yml(manifest)

    assert package.get_mcp_dependencies()[0].extra == {"future_key": 1}
    assert "unknown key(s) preserved in extra" not in capsys.readouterr().out


MARKETPLACE = {"name": "acme", "source": "acme-org/catalog", "future_option": True}


def test_a_later_minor_ignores_an_unknown_marketplace_entry_key(tmp_path: Path) -> None:
    manifest = _write(tmp_path, NEWER, {"marketplaces": [MARKETPLACE]})

    package = APMPackage.from_apm_yml(manifest)

    assert [(m.name, m.source) for m in package.marketplaces] == [("acme", "acme-org/catalog")]
    assert "future_option" in manifest.read_text(encoding="utf-8")


def test_the_known_version_still_rejects_an_unknown_marketplace_entry_key(tmp_path: Path) -> None:
    manifest = _write(tmp_path, KNOWN, {"marketplaces": [MARKETPLACE]})

    with pytest.raises(ValueError, match=r"unknown key\(s\) future_option"):
        APMPackage.from_apm_yml(manifest)


@pytest.mark.parametrize(("schema", "accepted"), [(NEWER, True), (KNOWN, False)])
def test_the_user_manifest_reconcile_reader_follows_the_contract(
    tmp_path: Path, schema: str, accepted: bool
) -> None:
    from apm_cli.marketplace.user_manifest import parse_declared_marketplaces

    data = {"$schema": schema, "marketplaces": [MARKETPLACE]}
    if accepted:
        assert [m.name for m in parse_declared_marketplaces(data, tmp_path / "apm.yml")] == ["acme"]
        return
    with pytest.raises(ValueError, match=r"unknown key\(s\) future_option"):
        parse_declared_marketplaces(data, tmp_path / "apm.yml")


@pytest.mark.parametrize("version", ["1.0.0-rc.1", "1.0.0-rc.2"])
def test_both_published_release_candidates_read_as_exact_contracts(
    tmp_path: Path, version: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """rc.2 is the first cut; rc.1 stays readable as an earlier rc of major 1 (#6299)."""
    manifest = _write(tmp_path, f"{_SCHEMAS}manifest-{version}.schema.json", {})

    APMPackage.from_apm_yml(manifest)

    assert "newer than OpenAPM" not in capsys.readouterr().out


def test_a_later_minor_is_read_under_rc2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    APMPackage.from_apm_yml(_write(tmp_path, NEWER, {}))

    out = " ".join(capsys.readouterr().out.split())
    assert "newer than OpenAPM 1.0.0-rc.2, the newest version this APM reads" in out
