"""An explicit Azure DevOps policy source is fetched through the ADO Items API.

``--policy-source`` / ``--policy`` accept a host-qualified repository ref. For
``dev.azure.com/<org>/<project>/<repo>`` the fetch must use Azure DevOps' own
API, the credential the auth chain selected, and no ambient credentials. The
existing ADO policy cells pass the ref as a local file, so the network path
had no cell. A three-segment ADO ref names no project and is refused before
any request.
"""

from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, unquote, urlparse

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-source.policy_fetched_by_host_api")]

_PAT = "ado-explicit-policy-pat-5e1d"
_POLICY_YAML = (
    "name: explicit-ado-policy\n"
    "version: '1.0'\n"
    "enforcement: warn\n"
    "dependencies:\n"
    "  deny: [untrusted/package]\n"
)


def _project(path: Path) -> None:
    subprocess.run(["git", "init", "--quiet"], cwd=path, check=True, capture_output=True)


def _ok() -> MagicMock:
    response = MagicMock(status_code=200, text=_POLICY_YAML, headers={})
    response.json.side_effect = ValueError("the ADO Items API returns raw text")
    return response


@pytest.fixture
def ado_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _project(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    monkeypatch.setenv("ADO_APM_PAT", _PAT)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")  # no az: the PAT is the chain's only source
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_APM_PAT", "APM_POLICY_SOURCE"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _status(source: str) -> tuple[object, MagicMock]:
    with (
        patch("apm_cli.commands._helpers.check_for_updates", return_value=None),
        patch("apm_cli.policy.discovery.policy_get", return_value=_ok()) as request,
    ):
        result = CliRunner().invoke(
            cli,
            ["policy", "status", "--json", "--policy-source", source, "--no-cache"],
            catch_exceptions=False,
        )
    return result, request


def test_explicit_ado_policy_source_is_fetched_from_the_items_api(ado_world: Path) -> None:
    source = "dev.azure.com/contoso/apm/apm-policy"
    assert not (ado_world / "dev.azure.com").exists()  # no local-file shadow

    result, request = _status(source)

    assert request.call_count == 1, result.output
    url = urlparse(request.call_args.args[0])
    assert url.scheme == "https"
    assert url.hostname == "dev.azure.com"
    assert unquote(url.path) == "/contoso/apm/_apis/git/repositories/apm-policy/items"
    assert parse_qs(url.query) == {
        "path": ["apm-policy.yml"],
        "versionDescriptor.version": ["main"],
        "api-version": ["7.0"],
    }
    basic = base64.b64encode(f":{_PAT}".encode()).decode()
    assert request.call_args.kwargs["headers"] == {"Authorization": f"Basic {basic}"}
    assert request.call_args.kwargs["ambient_credentials"] is False
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["outcome"] == "found"
    assert report["source"] == f"org:{source}"


def test_three_segment_ado_policy_source_is_refused_before_any_request(ado_world: Path) -> None:
    source = "dev.azure.com/contoso/apm-policy"

    result, request = _status(source)

    assert request.call_count == 0, request.call_args
    assert "dev.azure.com/<org>/<project>/<repo>" in result.output
    assert "github.com" not in result.output
