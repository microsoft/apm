"""A wildcard skill reset cannot add a second spelling of a declared package (#7688)."""

import json
import shlex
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
    flags = "--dev " if dev else ""
    assert f"apm install {flags}'acme/skills#1.0.0' --skill '*'" in message


def test_retry_retains_ssh_coordinates(monkeypatch):
    from apm_cli.install.package_resolution import apply_cli_skill_pin
    from apm_cli.models.dependency.reference import DependencyReference

    monkeypatch.setenv("GITHUB_HOST", "ghe.example.com")
    remote = "ssh://deployer@ghe.example.com:2222"
    request = DependencyReference.parse(f"{remote}/Acme/skills#1.0.0")
    with pytest.raises(ValueError) as exc:
        apply_cli_skill_pin(
            request,
            None,
            True,
            [{"git": f"{remote}/acme/skills", "ref": "1.0.0"}],
            {},
            dependency_reference_cls=DependencyReference,
            default_registry="internal",
        )
    command = str(exc.value).split('Run "', 1)[1].split('" to ', 1)[0]
    retry = DependencyReference.parse(shlex.split(command)[2])
    assert retry.repo_url == "acme/skills"
    assert retry.reference == "1.0.0"
    assert (retry.explicit_scheme, retry.ssh_user, retry.host, retry.port) == (
        "ssh",
        "deployer",
        "ghe.example.com",
        2222,
    )
