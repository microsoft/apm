"""`apm run` and `apm preview` print a script command as its outline, values masked (#5990).

PROMISE: P-OWN-credential-value-rendering -- a script command APM lists or
previews goes through the S-1 command shaper (source: #5990 record
https://github.com/microsoft/apm/issues/5990#issuecomment-7679540421, AUD B1 L4/L5).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.commands.run import preview, run

pytestmark = [
    pytest.mark.integration,
    pytest.mark.component,
    pytest.mark.promise("P-OWN-credential-value-rendering"),
]

S = "s3cr3tVALUEq"
_REAL_HOME = Path.home().resolve()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S95: HOME, XDG_CONFIG_HOME and APM_HOME in a temp dir; never the real home."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    if Path.home().resolve() == _REAL_HOME:
        pytest.fail("S95: HOME resolves to the real home; refusing to run")


def _project(root: Path, scripts: dict[str, str]) -> Path:
    root = root / "proj"
    root.mkdir(exist_ok=True)
    lines = ["name: p", "version: 1.0.0", "scripts:"]
    lines += [f"  {name}: {command!r}".replace("'", '"', 0) for name, command in scripts.items()]
    (root / "apm.yml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


@pytest.mark.parametrize("argv", [["--list"], []], ids=["list", "no-default-script"])
def test_l4_the_script_listing_masks_command_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    monkeypatch.chdir(_project(tmp_path, {"deploy": f"echo GH_TOKEN={S} done"}))

    result = CliRunner().invoke(run, argv)

    assert S not in result.output, result.output
    assert "deploy" in result.output and "echo" in result.output, result.output


def test_l5_preview_masks_the_original_and_compiled_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(_project(tmp_path, {"deploy": f"curl -H 'X-Api: {S}' https://e/x"}))

    result = CliRunner().invoke(preview, ["deploy", "--param", f"token={S}", "--verbose"])

    assert S not in result.output, result.output
    assert "X-Api" in result.output and "curl" in result.output, result.output
    # R2: the verbose parameter line and the re-run hint name the parameter only.
    assert "token" in result.output, result.output
    assert "--param 'token=[REDACTED]'" in result.output, result.output


def test_r3_the_runtime_lines_mask_command_args_and_env_values() -> None:
    from apm_cli.output.script_formatters import ScriptExecutionFormatter

    formatter = ScriptExecutionFormatter(use_color=False)

    lines = [
        *formatter.format_script_header("start", {"token": S}),
        *formatter.format_runtime_execution("codex", f"API_KEY={S} codex exec --token {S}", 10),
        *formatter.format_subprocess_details(["codex", "exec", "--token", S], 10),
        *formatter.format_environment_setup("codex", [f"API_KEY={S}"]),
    ]
    text = "\n".join(lines)

    assert S not in text, text
    assert "  - token" in lines, lines
    assert "|- Command: API_KEY=[REDACTED] codex [REDACTED] --token [REDACTED]" in lines, lines
    assert "|- Args: codex [REDACTED] --token [REDACTED]" in lines, lines
    assert "+- API_KEY: configured" in lines, lines
