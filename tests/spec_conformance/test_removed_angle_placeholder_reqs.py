"""An apm.yml MCP server using ``<NAME>`` is refused before any write (#6297).

OpenAPM v0.1 Section 4.5 admits ``${VAR}``, ``${env:VAR}`` and ``${input:<id>}``
only. ``<NAME>`` is an unsupported placeholder: the consumer emits a diagnostic
and refuses to write (req-mf-013), never passing it through as literal text.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from tests.spec_conformance._helpers import assert_spec_contains
from tests.utils.apm_launcher import apm_command
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [pytest.mark.e2e, pytest.mark.promise("req-mf-013")]

_STDIO = {"name": "angle", "registry": False, "transport": "stdio", "command": "echo"}
_HTTP = {"name": "angle", "registry": False, "transport": "http", "url": "https://x.invalid/mcp"}
_SERVERS = {
    "env": {**_STDIO, "env": {"TOKEN": "<REQ_TOKEN>"}},
    "headers": {**_HTTP, "headers": {"Authorization": "Bearer <REQ_TOKEN>"}},
}
_CLEAN = {**_STDIO, "name": "clean", "env": {"LOG_LEVEL": "debug"}}


def _project(tmp_path: Path, servers: list[dict]) -> tuple[Path, dict[str, str]]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    project = isolated.work_root
    (project / ".claude").mkdir(parents=True, exist_ok=True)
    environment = isolated.subprocess_env()
    environment["APM_NON_INTERACTIVE"] = "1"
    environment["REQ_TOKEN"] = "req-mf-013-sentinel"
    _declare(project, servers)
    return project, environment


def _declare(project: Path, servers: list[dict]) -> None:
    manifest = {"name": "angle", "version": "1.0.0", "dependencies": {"apm": [], "mcp": servers}}
    (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _install(project: Path, environment: dict[str, str]) -> tuple[int, str]:
    result = ApmLifecycleRunner(apm_command(instrumented=True)).run(
        ("install", "--only", "mcp", "--no-policy", "--target", "claude"),
        cwd=project,
        env=environment,
    )
    return result.returncode, " ".join((result.stdout + result.stderr).split())


def _state(project: Path) -> dict[str, bytes | None]:
    return {
        name: (path.read_bytes() if (path := project / name).exists() else None)
        for name in ("apm.yml", "apm.lock.yaml", ".mcp.json")
    }


@pytest.mark.req("req-mf-013")
@pytest.mark.parametrize("field", sorted(_SERVERS))
def test_an_angle_placeholder_is_refused_before_any_write(tmp_path: Path, field: str) -> None:
    """A fresh install names the server and the ``${NAME}`` form and writes nothing."""
    assert_spec_contains("in which an unsupported placeholder is silently passed through as")
    project, environment = _project(tmp_path, [_SERVERS[field]])
    before = _state(project)

    returncode, output = _install(project, environment)

    assert returncode == 1, output
    assert "MCP server 'angle' in apm.yml uses '<REQ_TOKEN>'" in output, output
    assert "Write '${REQ_TOKEN}' instead." in output, output
    assert _state(project) == before
    assert before[".mcp.json"] is None


@pytest.mark.req("req-mf-013")
def test_an_angle_placeholder_leaves_an_installed_project_byte_for_byte(tmp_path: Path) -> None:
    """Adding a ``<NAME>`` server to an installed project changes no file."""
    project, environment = _project(tmp_path, [_CLEAN])
    assert _install(project, environment)[0] == 0
    _declare(project, [_CLEAN, _SERVERS["env"]])
    before = _state(project)

    returncode, output = _install(project, environment)

    assert returncode == 1, output
    assert "Write '${REQ_TOKEN}' instead." in output, output
    assert _state(project) == before
    assert (project / ".mcp.json").exists(), "the installed server config was removed"


@pytest.mark.req("req-mf-013")
@pytest.mark.parametrize("value", ["${REQ_MODE:-safe}", "${{ github.token }}"])
def test_admitted_and_untouched_forms_are_never_refused(tmp_path: Path, value: str) -> None:
    """A defaulted reference (req-mf-026) and a ``${{ ... }}`` expression are not ``<NAME>``."""
    project, environment = _project(tmp_path, [{**_STDIO, "env": {"MODE": value}}])

    returncode, output = _install(project, environment)

    assert returncode == 0, output
    assert "placeholders were removed" not in output, output
    servers = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers["angle"]["env"]["MODE"] == value
