"""MCP validation and usage errors name the setting without its value; APM's own
credential env var values never print.

PROMISE: P-OWN-credential-value-rendering -- an MCP validation or usage error
names the setting without its value, and the process-output backstop masks the
value (8+ characters) of APM's own credential env vars (source: #5990 record v12).
CELL: OP=install SRC=local PRIM=mcp SCOPE=project GATE=refused
Runs the installed CLI with HOME, XDG_CONFIG_HOME and APM_HOME in a temp dir (S95).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-credential-value-rendering", "P-INV-I6"),
]

_VALUE = "zq7g2checksecret"
_CREDENTIAL_VARS = (
    "GITHUB_APM_PAT",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "ADO_APM_PAT",
    "PROXY_REGISTRY_TOKEN",
    "APM_MARKETPLACE_TOKEN_CORP",
    "APM_MARKETPLACE_PASS_CORP",
)


def _real_home() -> str | None:
    if sys.platform == "win32":
        return None
    import pwd

    return pwd.getpwuid(os.getuid()).pw_dir


def _run(apm: Path, root: Path, args: list[str], extra: dict[str, str] | None = None):
    home = root / "home"
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in _CREDENTIAL_VARS
        and not key.startswith(("APM_MARKETPLACE_", "GITHUB_APM_PAT"))
    }
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / ".config"),
        APM_HOME=str(home / ".apm"),
        APM_DISABLE_UPDATE_CHECK="1",
        **(extra or {}),
    )
    assert env["HOME"] != _real_home(), "refusing to run against the real home (S95)"
    project = root / "project"
    return subprocess.run(
        [str(apm), *args], cwd=project, env=env, capture_output=True, text=True, timeout=180
    )


def _project(root: Path, mcp_entry: str | None = None) -> None:
    project = root / "project"
    project.mkdir(parents=True)
    manifest = "name: p\nversion: 1.0.0\ntargets: [claude]\n"
    if mcp_entry is not None:
        manifest += f"dependencies:\n  mcp:\n    - {mcp_entry}\n"
    (project / "apm.yml").write_text(manifest, encoding="utf-8")


_ROWS = {
    "whitespace-command": (
        f'{{name: s1, registry: false, transport: stdio, command: "mytool --token {_VALUE}"}}',
        "'command' with 2 additional word(s)",
    ),
    "unsupported-scheme": (
        f'{{name: s2, registry: false, transport: http, url: "ws://u:{_VALUE}@h.example.com/x"}}',
        "Invalid MCP url 'ws://h.example.com/x'",
    ),
    "url-with-whitespace": (
        f'{{name: s3, registry: false, transport: http, url: "https://u:{_VALUE}@h.example.com/x y"}}',
        "Invalid MCP url for 's3'",
    ),
    "header-control-characters": (
        '{name: s4, registry: false, transport: http, url: "https://h.example.com/x", '
        f'headers: {{Authorization: "Bearer {_VALUE}\\r\\nX: y"}}}}',
        "Invalid header 'Authorization'",
    ),
    "header-name-control-characters": (
        '{name: s6, registry: false, transport: http, url: "https://h.example.com/x", '
        f'headers: {{"X-Key\\r\\nInjected": "Bearer {_VALUE}"}}}}',
        "Invalid header 'X-Key\\r\\nInjected'",
    ),
    "dot-dot-command": (
        f'{{name: s5, registry: false, transport: stdio, command: "../bin/tool?key={_VALUE}"}}',
        "Invalid MCP command for 's5'",
    ),
}


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_an_mcp_validation_error_names_the_setting_without_its_value(
    tmp_path: Path, apm_binary_path: Path, row: str
) -> None:
    entry, named = _ROWS[row]
    _project(tmp_path, entry)

    result = _run(apm_binary_path, tmp_path, ["install"])

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert named in output, output
    assert _VALUE not in output, output
    assert "\r" not in output, output


@pytest.mark.parametrize("flag", ["--env", "--header"])
def test_an_mcp_usage_error_names_the_flag_without_its_operand(
    tmp_path: Path, apm_binary_path: Path, flag: str
) -> None:
    _project(tmp_path)

    transport = ["--url", "https://example.com/mcp"] if flag == "--header" else ["--", "t"]
    result = _run(
        apm_binary_path, tmp_path, ["install", "--mcp", "x", flag, f"K:{_VALUE}", *transport]
    )

    output = result.stdout + result.stderr
    assert result.returncode == 2, output
    assert f"Invalid {flag} value: expected KEY=VALUE" in output, output
    assert _VALUE not in output, output


@pytest.mark.parametrize("name", _CREDENTIAL_VARS)
def test_an_apm_credential_env_value_never_prints(
    tmp_path: Path, apm_binary_path: Path, name: str
) -> None:
    _project(tmp_path)

    result = _run(apm_binary_path, tmp_path, ["install", "--target", _VALUE], {name: _VALUE})

    output = result.stdout + result.stderr
    assert result.returncode == 2, output
    assert "Unknown target '[REDACTED]'" in output, output
    assert _VALUE not in output, output


def test_a_credential_value_under_eight_characters_is_not_masked(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    _project(tmp_path)
    short = _VALUE[:7]

    result = _run(
        apm_binary_path, tmp_path, ["install", "--target", short], {"GITHUB_APM_PAT": short}
    )

    output = result.stdout + result.stderr
    assert result.returncode == 2, output
    assert f"Unknown target '{short}'" in output, output
