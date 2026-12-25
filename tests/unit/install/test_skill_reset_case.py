"""A wildcard skill reset cannot add a second spelling of a declared package (#7688)."""

import json
from unittest.mock import patch

import pytest

from apm_cli.config import _invalidate_config_cache
from apm_cli.utils.yaml_io import dump_yaml_roundtrip

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-consumer-manifest-rewrite")]


@pytest.mark.parametrize(
    ("section", "dev"),
    [("dependencies", False), ("devDependencies", False), ("dependencies", True)],
)
@pytest.mark.parametrize("requested", ["Acme/skills", "acme/Skills"])
@pytest.mark.parametrize(
    "entry",
    [
        {"git": "acme/skills", "ref": "1.0.0", "skills": ["alpha"]},
        {"id": "acme/skills", "version": "1.0.0", "skills": ["alpha"]},
        "acme/skills#1.0.0",
    ],
)
def test_reset_refuses_a_second_spelling_before_writing(
    tmp_path, monkeypatch, entry, requested, section, dev
):
    from apm_cli.commands.install import _validate_and_add_packages_to_apm_yml

    monkeypatch.setenv("GITHUB_HOST", "ghe.example.com")
    monkeypatch.setenv("APM_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(
        json.dumps({"experimental": {"registries": True}}), encoding="utf-8"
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
            section: {"apm": [entry]},
        },
        manifest,
    )
    before = manifest.read_bytes()
    _invalidate_config_cache()
    try:
        with patch("apm_cli.commands.install._validate_package_exists", return_value=True):
            packages, outcome = _validate_and_add_packages_to_apm_yml(
                [f"{requested}#1.0.0"],
                manifest_path=manifest,
                dev=dev,
                skill_subset=None,
                skill_subset_from_cli=True,
            )
    finally:
        _invalidate_config_cache()

    assert manifest.read_bytes() == before
    assert not packages
    message = outcome.invalid[0][1]
    assert message.isascii()
    assert "apm.yml declares 'acme/skills'; use that spelling." in message
