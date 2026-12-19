"""Every apm.yml reader refuses a dependency bucket that is not a list (#7081).

The documented list of refusing commands (docs/src/content/docs/reference/
manifest-schema.md, section 4) is derived here: every leaf command runs, with
minimal valid arguments, in a converged project whose ``dependencies.apm`` was
then rewritten as a single value. A command refuses when it exits non-zero with
the read owner's message. The derived set must equal the documented one, so a new
reader added without docs turns this red.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterator
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.models.manifest_io import InvalidManifestError

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]

_ROOT = Path(__file__).resolve().parents[3]
_DOCS = _ROOT / "docs/src/content/docs/reference/manifest-schema.md"
_REFUSAL = "'dependencies.apm' on line 5 must be a list"
_LISTED = (
    "name: consumer\nversion: 0.1.0\ntargets: [copilot]\ndependencies:\n  apm: [./pkgs/alpha]\n"
)
_SCALAR = _LISTED.replace("apm: [./pkgs/alpha]", "apm: ./pkgs/alpha")

# Minimal valid arguments for a leaf command that needs some; others run bare.
_ARGS: dict[tuple[str, ...], tuple[str, ...]] = {
    ("approve",): ("--all",),
    ("auth",): ("github.com",),
    ("config", "set"): ("temp-dir", "tmp"),
    ("config", "unset"): ("temp-dir",),
    ("deny",): ("alpha",),
    ("deps", "info"): ("alpha",),
    ("deps", "why"): ("alpha",),
    ("experimental", "disable"): ("copilot_cowork",),
    ("experimental", "enable"): ("copilot_cowork",),
    ("find",): ("README.md",),
    ("marketplace", "add"): ("acme/market",),
    ("marketplace", "audit"): ("market",),
    ("marketplace", "browse"): ("market",),
    ("marketplace", "package", "add"): ("acme/pkg",),
    ("marketplace", "package", "remove"): ("pkg",),
    ("marketplace", "package", "set"): ("pkg",),
    ("marketplace", "remove"): ("market",),
    ("marketplace", "validate"): ("market",),
    ("mcp", "install"): ("srv",),
    ("mcp", "search"): ("srv",),
    ("mcp", "show"): ("srv",),
    ("profile", "apply"): ("p",),
    ("profile", "delete"): ("p",),
    ("profile", "save"): ("p", "x"),
    ("publish",): ("--package", "alpha"),
    ("run",): ("start",),
    ("search",): ("q@market",),
    ("targets", "add"): ("cursor",),
    ("targets", "remove"): ("copilot",),
    ("uninstall",): ("./pkgs/alpha",),
    ("unpack",): ("bundle.tgz",),
    ("view",): ("alpha",),
}
# Commands that install or replace software outside the project and never read
# apm.yml; running them is not hermetic.
_NOT_RUN = {("runtime", "setup"), ("runtime", "remove"), ("self-update",)}


def _leaves(group: click.Group, prefix: tuple[str, ...] = ()) -> Iterator[tuple[str, ...]]:
    ctx = click.Context(group)
    for name in group.list_commands(ctx):
        command = group.get_command(ctx, name)
        if command is None or command.hidden:
            continue
        path = (*prefix, name)
        if isinstance(command, click.Group):
            if command.invoke_without_command:
                yield path
            yield from _leaves(command, path)
        else:
            yield path


_HOME_VARIABLES = ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")


def _own_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """Point every home and cache root at *home*: a swept command that writes config
    (experimental, config set, profile, marketplace) never reaches the session home."""
    home.mkdir(parents=True, exist_ok=True)
    for name in _HOME_VARIABLES:
        monkeypatch.setenv(name, str(home if name in ("HOME", "USERPROFILE") else home / name))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.delenv("APM_HOME", raising=False)


def _documented(lead: str = "refuse such a value before they write anything") -> set[str]:
    text = " ".join(_DOCS.read_text(encoding="utf-8").split())
    listed = re.search(re.escape(lead) + r":([^.;]*)[.;]", text)
    assert listed is not None, f"manifest-schema.md lost the list after {lead!r}"
    return set(re.findall(r"`apm ([a-z][a-z ]*[a-z])`", listed.group(1)))


@pytest.fixture(scope="module")
def converged(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A project installed from the list form: a lockfile and deployed files exist."""
    project = tmp_path_factory.mktemp("converged")
    alpha = project / "pkgs" / "alpha"
    (alpha / ".apm" / "instructions").mkdir(parents=True)
    (alpha / "apm.yml").write_text("name: alpha\nversion: 1.0.0\n", encoding="utf-8")
    (alpha / ".apm" / "instructions" / "a.instructions.md").write_text(
        "---\napplyTo: '**'\n---\n# a\n", encoding="utf-8"
    )
    (project / "apm.yml").write_text(_LISTED, encoding="utf-8")
    with pytest.MonkeyPatch.context() as monkeypatch:
        _own_home(monkeypatch, tmp_path_factory.mktemp("converged-home"))
        monkeypatch.chdir(project)
        result = CliRunner().invoke(cli, ["install"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert (project / "apm.lock.yaml").is_file()
    return project


def test_the_documented_readers_are_exactly_the_commands_that_refuse(
    converged: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for proxy in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy"):
        monkeypatch.setenv(proxy, "http://127.0.0.1:9")  # no egress, fails fast
    monkeypatch.setenv("CI", "1")
    monkeypatch.setenv("APM_NON_INTERACTIVE", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    from apm_cli import config

    refused: dict[str, int] = {}
    crashed: dict[str, str] = {}
    for path in _leaves(cli):
        if path in _NOT_RUN:
            continue
        project = tmp_path / "-".join(path)
        shutil.copytree(converged, project, symlinks=True)
        (project / "apm.yml").write_text(_SCALAR, encoding="utf-8")
        _own_home(monkeypatch, tmp_path / ("home-" + "-".join(path)))
        config._invalidate_config_cache()
        monkeypatch.chdir(project)
        result = CliRunner().invoke(cli, [*path, *_ARGS.get(path, ())], input="")
        if isinstance(result.exception, InvalidManifestError):
            crashed[" ".join(path)] = repr(result.exception)  # a traceback, not a refusal
        output = " ".join(result.output.replace("|", " ").split())
        if result.exit_code != 0 and _REFUSAL in output:
            refused[" ".join(path)] = result.exit_code

    assert not crashed, crashed
    assert set(refused) == _documented()
    usage_errors = {name for name, code in refused.items() if code == 2}
    assert usage_errors == _documented("exit 2 through their usage-error path")
    assert {code for name, code in refused.items() if name not in usage_errors} == {1}


def test_config_refuses_a_misshapen_manifest_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QL 15:34 (#7081): ``apm config`` printed the table in 1.0.0; with the read
    owner's refusal it exits 1 with the shared message, never a raw traceback."""
    (tmp_path / "apm.yml").write_text(_SCALAR, encoding="utf-8")
    _own_home(monkeypatch, tmp_path / "home")
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli, ["config"])

    assert result.exit_code == 1, result.output
    assert not isinstance(result.exception, InvalidManifestError), result.exception
    assert _REFUSAL in " ".join(result.output.split()), result.output
