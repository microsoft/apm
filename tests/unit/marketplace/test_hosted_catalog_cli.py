"""``apm marketplace add`` and ``list`` for hosted catalog file names and queries (#5950).

An explicit HTTPS URL whose file name ends in ``marketplace.json`` (for
example JFrog's ``claude-marketplace.json``) registers as a hosted catalog.
Other ``.json`` URLs stay git and print one hint. A catalog URL prints
without its query, and a credential-shaped query key warns once wherever a
catalog source is parsed. The fetch boundary is stubbed; nothing reaches the
network.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise(
        "P-OWN-marketplace-source-admission",
        "P-OWN-marketplace-catalog-credentials",
        "P-OWN-credential-value-rendering",
    ),
]

_JFROG = "https://h.example.com/artifactory/api/agentplugins/snap/claude-marketplace.json"
_WARNING = "has a credential in its query"
_CREDENTIAL_KEYS = (
    "token",
    "access_token",
    "api_key",
    "apikey",
    "sig",
    "signature",
    "X-Amz-Signature",
    "x-amz-credential",
)


@pytest.fixture(autouse=True)
def _isolate_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for variable in ("HOME", "USERPROFILE", "APM_HOME"):
        monkeypatch.setenv(variable, str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setattr("apm_cli.config.CONFIG_DIR", str(tmp_path / ".apm"))
    monkeypatch.setattr("apm_cli.config.CONFIG_FILE", str(tmp_path / ".apm" / "config.json"))
    monkeypatch.setattr("apm_cli.config._config_cache", None)
    monkeypatch.setattr("apm_cli.marketplace.registry._registry_cache", None)
    monkeypatch.setattr(
        "apm_cli.marketplace.catalog_binding._warned_credential_urls", set(), raising=False
    )


def _registry(tmp_path: Path) -> list[dict]:
    return json.loads((tmp_path / ".apm" / "marketplaces.json").read_text(encoding="utf-8"))[
        "marketplaces"
    ]


def _add(*args: str, fetched: list[str]):
    from apm_cli.commands.marketplace import marketplace

    def _hosted(url, *, credential, etag="", last_modified=""):
        fetched.append(url)
        return SimpleNamespace(
            data={"name": "jfrog", "plugins": []},
            digest="sha256:" + "0" * 64,
            etag="",
            last_modified="",
        )

    with (
        patch("apm_cli.marketplace.client._fetch_url_direct", side_effect=_hosted),
        patch("apm_cli.marketplace.client._fetch_file", side_effect=AssertionError("git fetch")),
    ):
        return CliRunner().invoke(marketplace, ["add", *args])


def test_a_url_naming_claude_marketplace_json_registers_as_a_hosted_catalog(tmp_path):
    fetched: list[str] = []
    first = _add(_JFROG, "--name", "jfrog", fetched=fetched)
    assert first.exit_code == 0, first.output
    assert fetched == [_JFROG]
    entry = _registry(tmp_path)
    assert [(row["name"], row["url"], row.get("path")) for row in entry] == [("jfrog", _JFROG, "")]
    again = _add(_JFROG, "--name", "jfrog", "--yes", fetched=fetched)
    assert again.exit_code == 0, again.output
    assert _registry(tmp_path) == entry


def test_a_git_routed_json_url_prints_the_hint_once_and_stays_git(tmp_path):
    from apm_cli.commands.marketplace import marketplace

    probes: list[bool] = []

    def _probe(name, url, ref, *, is_direct_url, **_kwargs):
        probes.append(is_direct_url)
        raise ValueError("stub: git probe")

    with (
        patch("apm_cli.marketplace.registration.probe_registration", side_effect=_probe),
        patch("apm_cli.marketplace.client._fetch_url_direct", side_effect=AssertionError),
    ):
        result = CliRunner().invoke(
            marketplace, ["add", "https://h.example.com/x/catalog.json", "--name", "cat"]
        )
    output = " ".join(result.output.split())
    assert output.count("are fetched as hosted catalogs") == 1
    assert "this URL is treated as a git repository" in output
    assert probes == [False]


@pytest.mark.parametrize("key", _CREDENTIAL_KEYS)
def test_a_credential_query_key_warns_once_at_add_and_never_prints_its_value(tmp_path, key):
    url = f"https://h.example.com/x/marketplace.json?{key}=S3CRETVALUE"
    result = _add(url, "--name", "team", "--verbose", fetched=[])
    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert output.count(_WARNING) == 1
    assert "S3CRETVALUE" not in output
    assert "Source: https://h.example.com/x/marketplace.json" in output
    assert _registry(tmp_path)[0]["url"] == url


def test_a_tenant_query_does_not_warn(tmp_path):
    result = _add("https://h.example.com/x/marketplace.json?tenant=a", fetched=[])
    assert result.exit_code == 0, result.output
    assert _WARNING not in result.output


def test_marketplace_list_prints_catalog_urls_without_query_and_warns_on_load(tmp_path):
    from apm_cli.commands.marketplace import marketplace

    registry = tmp_path / ".apm" / "marketplaces.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps(
            {
                "marketplaces": [
                    {"name": "jf", "url": f"{_JFROG}?token=S3CRETVALUE", "path": ""},
                    {"name": "git", "url": "https://git.example.com/t/cat?sig=S3CRETVALUE"},
                ]
            }
        ),
        encoding="utf-8",
    )
    # The plain list prints each source on one line, so a leaked query is one string.
    with patch("apm_cli.commands.marketplace._get_console", return_value=None):
        result = CliRunner().invoke(marketplace, ["list"])
    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "S3CRETVALUE" not in output
    assert output.count(_WARNING) == 2
    assert f"jf ({_JFROG})" in output
    assert "git (git.example.com/t/cat)" in output


def test_an_apm_yml_marketplaces_entry_warns_once_on_parse(capsys):
    from apm_cli.marketplace.project_marketplaces import declared_marketplace_origin
    from apm_cli.marketplace.user_manifest import DeclaredMarketplace

    entry = DeclaredMarketplace(name="team", source=f"{_JFROG}?apikey=S3CRETVALUE")
    declared_marketplace_origin(entry)
    declared_marketplace_origin(entry)
    err = capsys.readouterr().err
    assert err.count(_WARNING) == 1
    assert "S3CRETVALUE" not in err
