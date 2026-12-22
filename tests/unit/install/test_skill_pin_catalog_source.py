"""``tool@catalog --skill`` keeps the catalog's source under a default registry (#7632).

The catalog resolver is replaced at its boundary by a canonical-string answer (a
plugin with a relative source); the registries flag is enabled through the config
file APM reads, not by patching the config owner.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from apm_cli.config import _invalidate_config_cache
from apm_cli.models.apm_package import APMPackage
from apm_cli.utils.yaml_io import dump_yaml_roundtrip, load_yaml

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-consumer-manifest-rewrite")]


class _CatalogStringResolution(tuple):
    """The catalog's answer at the resolver boundary: a canonical string only."""

    dependency_reference = None
    cross_repo_misconfig_risk = None

    def provenance(self, marketplace_name: str, plugin_name: str) -> dict:
        return {"discovered_via": marketplace_name, "marketplace_plugin_name": plugin_name}


@pytest.fixture(autouse=True)
def _registries_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "apm-home"
    home.mkdir()
    (home / "config.json").write_text(
        json.dumps({"experimental": {"registries": True}}), encoding="utf-8"
    )
    monkeypatch.setenv("APM_HOME", str(home))
    _invalidate_config_cache()
    yield
    _invalidate_config_cache()


def test_skill_pin_on_a_catalog_string_resolution_stays_off_the_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A catalog plugin whose source resolves to a plain canonical string keeps the
    catalog's source under ``--skill``; the default registry never claims it."""
    from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml

    resolution = _CatalogStringResolution(("owner/catalog#1.0.0", None))
    monkeypatch.setattr(
        "apm_cli.marketplace.resolver.resolve_marketplace_plugin",
        lambda *args, **kwargs: resolution,
    )
    manifest = tmp_path / "apm.yml"
    dump_yaml_roundtrip(
        {
            "name": "test",
            "version": "1.0.0",
            "registries": {
                "default": "internal",
                "internal": {"url": "https://registry.example.test"},
            },
            "dependencies": {"apm": []},
        },
        manifest,
    )
    with patch("apm_cli.commands.install._validate_package_exists", return_value=True):
        _validate_and_add_packages_to_apm_yml(
            ["tool@catalog"],
            manifest_path=manifest,
            skill_subset=("alpha",),
            skill_subset_from_cli=True,
        )

    text = manifest.read_text(encoding="utf-8")
    data = load_yaml(manifest)
    (entry,) = data["dependencies"]["apm"]
    assert not (isinstance(entry, dict) and "id" in entry), text
    package = APMPackage.from_mapping(data, package_path=manifest.parent, manifest_path=manifest)
    (loaded,) = package.get_apm_dependencies()
    assert loaded.source != "registry", text
