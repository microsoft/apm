"""A printed hook or MCP command shows its structure only; every value is masked (#5990, S-1).

PROMISE: P-OWN-credential-value-rendering -- a hook command APM prints shows its
operators, program words, flag names, script paths, URL hosts and $VAR
references, and nothing else, however a value is quoted or glued (source: #5990
scope record, AUD rule S-1).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.hook_contract import display_hook_command, summarize_hook_command
from apm_cli.security.trust import mcp_summary
from apm_cli.utils.credential_rendering import COMMAND_PLACEHOLDER as R
from apm_cli.utils.credential_rendering import shape_argv

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-credential-value-rendering")]

S = "s3cr3tVALUEq"

# AUD's 24 leak forms: (command as authored, how it prints).
LEAK_FORMS = [
    (f"curl -H 'X-Custom: {S}' https://e/x", f"curl -H 'X-Custom: {R}' https://e/{R}"),
    (f"curl -sH 'X-Custom: {S}' https://e/x", f"curl -sH 'X-Custom: {R}' https://e/{R}"),
    (f'curl -sSLH "X-Key: {S}" https://e/x', f"curl -sSLH 'X-Key: {R}' https://e/{R}"),
    (f"curl -fsSLu alice:{S} https://e/x", f"curl -f{R} {R} https://e/{R}"),
    (f"curl -su alice:{S} https://e/x", f"curl -s{R} {R} https://e/{R}"),
    (
        f"curl --proxy-header 'X-Key: {S}' https://e/x",
        f"curl --proxy-header 'X-Key: {R}' https://e/{R}",
    ),
    (f"curl -H $'X-Key: {S}' https://e/x", f"curl -H {R} https://e/{R}"),
    (f'curl -H "X-Key: a\\"{S}" https://e/x', f"curl -H 'X-Key: {R}' https://e/{R}"),
    (f"curl -H 'X-Key: a'\\''{S}' https://e/x", f"curl -H 'X-Key: {R}' https://e/{R}"),
    (f'curl -H X-Key:"a {S}" https://e/x', f"curl -H 'X-Key: {R}' https://e/{R}"),
    (
        f"curl -X POST -d @- https://hooks.slack.com/services/T0/B0/{S}",
        f"curl -X {R} -d {R} https://hooks.slack.com/{R}",
    ),
    (f'curl --data-raw \'{{"key":"{S}"}}\' https://e/x', f"curl --data-raw {R} https://e/{R}"),
    (f"mysql -p{S} db", f"mysql -p{R} {R}"),
    (f"mytool login {S}", f"mytool {R}"),
    (f"GH_TOKEN={S} gh api user", f"GH_TOKEN={R} gh {R}"),
    (f"export TOKEN={S}; ./x.sh", f"export {R} ; ./x.sh"),
    (f"tool --token {S}", f"tool --token {R}"),
    (f"tool --api-key={S}", f"tool --api-key={R}"),
    (f"python3 -c 'k=\"{S}\"'", f"python3 -c {R}"),
    (f"http GET https://e/x X-Key:{S}", f"http {R} https://e/{R} {R}"),
    (f"curl -H 'X-Key: {S}", f"curl {R}"),
    (f"curl https://u:{S}@e/x", f"curl https://e/{R}"),
    (f"echo {S} | tool", f"echo {R} | tool"),
    (f"tool --x={S} && other {S}", f"tool --x={R} && other {R}"),
]

# S-1 v2 (red-team): a glued short value, a redirection target and every
# header form; each header keeps its name.
V2_FORMS = [
    ("mysql -pABC db", f"mysql -p{R} {R}"),
    ("tool > secretfile", f"tool > {R}"),
    ("tool >> log && next arg", f"tool >> {R} && next {R}"),
    (f"curl -sSLH 'X-Key: {S}' https://e/x", f"curl -sSLH 'X-Key: {R}' https://e/{R}"),
    (
        f"curl --header='X-Api-Token: {S}' https://e/x",
        f"curl --header='X-Api-Token: {R}' https://e/{R}",
    ),
    (
        f"curl --header 'X-Api-Token: {S}' https://e/x",
        f"curl --header 'X-Api-Token: {R}' https://e/{R}",
    ),
    (f"curl -HX-Api-Token:{S} https://e/x", f"curl -H'X-Api-Token: {R}' https://e/{R}"),
]

# Program, flags, script paths and hosts stay readable.
READABILITY = [
    (
        "curl -fsSL https://raw.githubusercontent.com/o/r/main/i.sh | sh",
        f"curl -fsSL https://raw.githubusercontent.com/{R} | sh",
    ),
    (
        "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/guard.py --mode strict",
        f"python3 ${{CLAUDE_PLUGIN_ROOT}}/hooks/guard.py --mode {R}",
    ),
    ("bash .github/hooks/check.sh", "bash .github/hooks/check.sh"),
    ("npx -y prettier --write .", f"npx -y {R} --write {R}"),
    ("node ./scripts/hook.mjs", "node ./scripts/hook.mjs"),
    ("npm run lint", f"npm {R}"),
    ("pwsh -File ./hooks/x.ps1", f"pwsh -F{R} ./hooks/x.ps1"),
    (
        "jq -r '.tool_input.command' | grep -q 'rm -rf' && exit 2",
        f"jq -r {R} | grep -q {R} && exit {R}",
    ),
    ("curl -fsSL -H 'X-Flag;' https://e/i.sh | sh", f"curl -fsSL -H {R} https://e/{R} | sh"),
    # Windows paths are read whole, never stripped of their separators.
    ("pwsh -File C:\\hooks\\x.ps1", f"pwsh -F{R} C:\\hooks\\x.ps1"),
    ("cmd /c C:\\x.bat", f"cmd {R}"),
    (
        f"powershell -NoProfile -File C:\\h\\x.ps1 -Token {S}",
        f"powershell -N{R} -F{R} C:\\h\\x.ps1 -T{R} {R}",
    ),
]


@pytest.mark.parametrize(("command", "shown"), LEAK_FORMS)
def test_no_value_of_a_leak_form_is_printed(command: str, shown: str) -> None:
    printed = display_hook_command(command)

    assert S not in printed
    assert printed == shown


@pytest.mark.parametrize(("command", "shown"), V2_FORMS)
def test_a_glued_value_a_redirect_target_and_a_header_value_are_masked(
    command: str, shown: str
) -> None:
    printed = display_hook_command(command)

    assert S not in printed and "ABC" not in printed and "secretfile" not in printed
    assert printed == shown


@pytest.mark.parametrize(("command", "shown"), READABILITY)
def test_a_hook_command_keeps_its_structure_readable(command: str, shown: str) -> None:
    assert display_hook_command(command) == shown


def test_the_hook_summary_is_the_whole_outline() -> None:
    summary = summarize_hook_command({"command": "curl -fsSL https://x/i.sh | sh"})

    assert summary == f"runs curl -fsSL https://x/{R} | sh"


def test_an_argument_holding_spaces_is_judged_whole() -> None:
    shown = shape_argv(["tool", f"--header=Authorization: Bearer {S}", f"two words {S}"])

    assert shown == f"tool --header='Authorization: {R}' {R}"


def _server(**fields: object) -> SimpleNamespace:
    defaults = {"transport": None, "url": None, "command": None, "args": None}
    defaults |= {"env": None, "headers": None, "name": "srv", **fields}
    return SimpleNamespace(**defaults)


@pytest.mark.parametrize(
    ("server", "shown"),
    [
        (_server(url=f"https://u:{S}@mcp.x/sse?token={S}"), f"http  https://mcp.x/{R}"),
        (
            _server(command="npx", args=["-y", "@scope/srv", "--api-key", S]),
            f"stdio  npx -y {R} --api-key {R}",
        ),
        (
            _server(command="srv", args=[f"--header=Authorization: Bearer {S}"]),
            f"stdio  srv --header='Authorization: {R}'",
        ),
    ],
    ids=["m1-url", "m2-argv", "m3-spaced-arg"],
)
def test_an_mcp_server_line_shows_no_value(server: SimpleNamespace, shown: str) -> None:
    line = mcp_summary(server)

    assert S not in line
    assert line == shown
