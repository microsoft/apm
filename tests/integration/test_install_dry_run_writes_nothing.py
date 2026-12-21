"""``apm install --dry-run`` writes nothing, even with an MCP server (#7492).

With an MCP server declared, the dry-run preview resolved target runtimes
through the materializing resolver, creating an empty target config
directory (.windsurf/, .cursor/, .codex/, .claude/) at the project root.
The preview now resolves read-only. A control without an MCP server and a
user-scope (-g) dry run stay identical too, and a real install still
creates its config.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = [
    pytest.mark.component,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-prospective-dry-run-install-plan"),
]

_MANIFEST = """\
name: repro
version: 0.1.0
targets:
  - {target}
dependencies:
  mcp:
{mcp}"""

_MCP = """\
    - name: my-server
      registry: false
      transport: stdio
      command: ./bin/my-server
"""


def _snapshot(root: Path) -> dict[str, str]:
    """Every path under *root*: empty dirs explicit, files by content hash.

    Rewriting an existing file without changing the path set must show up
    too, so files are recorded by sha256 of their contents.
    """
    state: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_dir() and not path.is_symlink():
            state[relative] = "<dir>"
        elif path.is_file():
            state[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return state


def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("APM_E2E_TESTS", "1")


def _run(*args: str):
    return CliRunner().invoke(cli, list(args))


@pytest.mark.parametrize("target", ["windsurf", "cursor", "codex", "claude"])
def test_dry_run_with_mcp_server_creates_no_target_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text(_MANIFEST.format(target=target, mcp=_MCP), encoding="utf-8")
    monkeypatch.chdir(project)
    _env(tmp_path, monkeypatch)
    before = _snapshot(tmp_path)

    result = _run("install", "--dry-run")

    assert result.exit_code == 0, result.output
    assert _snapshot(tmp_path) == before


def test_dry_run_without_mcp_server_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control: no MCP server declared, nothing is created."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text(
        _MANIFEST.format(target="cursor", mcp="    []\n"), encoding="utf-8"
    )
    monkeypatch.chdir(project)
    _env(tmp_path, monkeypatch)
    before = _snapshot(tmp_path)

    result = _run("install", "--dry-run")

    assert result.exit_code == 0, result.output
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("target", ["windsurf", "cursor", "codex", "claude"])
def test_user_scope_dry_run_with_mcp_server_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    apm_home = tmp_path / "home" / ".apm"
    apm_home.mkdir(parents=True)
    (apm_home / "apm.yml").write_text(_MANIFEST.format(target=target, mcp=_MCP), encoding="utf-8")
    monkeypatch.chdir(project)
    _env(tmp_path, monkeypatch)
    before = _snapshot(tmp_path)

    result = _run("install", "-g", "--dry-run")

    assert result.exit_code == 0, result.output
    assert _snapshot(tmp_path) == before


def test_real_install_still_creates_its_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control: the real install behaves as before."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text(_MANIFEST.format(target="cursor", mcp=_MCP), encoding="utf-8")
    monkeypatch.chdir(project)
    _env(tmp_path, monkeypatch)

    result = _run("install")

    assert result.exit_code == 0, result.output
    assert (project / ".cursor" / "mcp.json").is_file()
