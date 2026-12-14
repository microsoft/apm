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
from apm_cli.utils.credential_rendering import COMMAND_DISPLAY_CAP, shape_argv
from apm_cli.utils.credential_rendering import COMMAND_PLACEHOLDER as R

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
    (f"http GET https://e/x X-Key:{S}", f"http {R} https://e/{R} X-Key:{R}"),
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
    ("pwsh -File ./hooks/x.ps1", "pwsh -File ./hooks/x.ps1"),
    (
        "jq -r '.tool_input.command' | grep -q 'rm -rf' && exit 2",
        f"jq -r {R} | grep -q {R} && exit {R}",
    ),
    ("curl -fsSL -H 'X-Flag;' https://e/i.sh | sh", f"curl -fsSL -H {R} https://e/{R} | sh"),
    # Windows paths are read whole, never stripped of their separators.
    ("pwsh -File C:\\hooks\\x.ps1", "pwsh -File C:\\hooks\\x.ps1"),
    ("cmd /c C:\\x.bat", f"cmd {R}"),
    (
        f"powershell -NoProfile -File C:\\h\\x.ps1 -Token {S}",
        f"powershell -NoProfile -File C:\\h\\x.ps1 -T{R} {R}",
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


# AUD B1 rows folded into S-1 (regent 21:13), one reproducer each.
def test_l1_an_mcp_approve_line_masks_args_and_url_values() -> None:
    stdio = mcp_summary(_server(command="mytool", args=["--token", S, f"--key={S}", "login", S]))
    remote = mcp_summary(_server(url=f"https://u:{S}@h/x?sig={S}"))

    assert S not in stdio and S not in remote
    assert stdio == f"stdio  mytool --token {R} --key={R} {R}"
    assert remote == f"http  https://h/{R}"


def test_l2_an_approve_hook_line_masks_its_first_command(tmp_path) -> None:
    import json

    from apm_cli.security.trust import _hook_lines

    hook = tmp_path / "h.json"
    command = f'curl --data-raw \'{{"k":"{S}"}}\' https://e/x; mysql -p{S} db'
    hook.write_text(
        json.dumps(
            {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": command}]}]}}
        ),
        encoding="utf-8",
    )

    (line,) = _hook_lines(hook)

    assert S not in line
    assert line.startswith(f"PreToolUse: curl --data-raw {R} https://e/{R} ; mysql -p{R}"), line


def test_l3_a_verbose_hook_document_masks_header_and_env_values() -> None:
    from apm_cli.hook_contract import display_hook_document

    document = {"command": f"curl -H 'X-Custom: {S}' https://e/x", "env": {"K": S}}

    shown = display_hook_document(document)

    assert S not in shown
    assert f"curl -H 'X-Custom: {R}' https://e/{R}" in shown


@pytest.mark.parametrize(
    ("env", "shown"),
    [
        ({"API_KEY": f"${{T:-{S}}}"}, "env: API_KEY"),
        ({"API_KEY": "$(cat ~/.key)"}, "env: API_KEY"),
        ({"NODE_OPTIONS": f"--require /tmp/{S}.js"}, "env: NODE_OPTIONS"),
        ({"TOKEN": "${GH_TOKEN}", "HOST": "$HOST"}, "env: HOST=$HOST, TOKEN=${GH_TOKEN}"),
    ],
    ids=["default-expansion", "command-substitution", "code-loading-literal", "pure-references"],
)
def test_l14_an_env_value_shows_only_as_a_pure_reference(env: dict, shown: str) -> None:
    from apm_cli.security.trust import _env_summary

    line = _env_summary(env)

    assert S not in line and "cat ~" not in line
    assert line == shown


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("pwsh -File ./x.ps1", "pwsh -File ./x.ps1"),
        (f"pwsh -Command \"iwr -Headers @{{k='{S}'}}\"", f"pwsh -Command {R}"),
        ("pwsh -EncodedCommand SQBFAFgAIAAoAGkAdwByACkA", f"pwsh -EncodedCommand {R}"),
        (
            "pwsh -ExecutionPolicy Bypass -NoLogo -file ./x.ps1",
            f"pwsh -ExecutionPolicy {R} -NoLogo -file ./x.ps1",
        ),
        ("pwsh -Fileabc", f"pwsh -F{R}"),
    ],
    ids=["file", "command-payload", "encoded", "policy-value", "no-prefix-match"],
)
def test_powershell_parameter_names_show_and_their_values_do_not(command: str, shown: str) -> None:
    printed = display_hook_command(command)

    assert S not in printed and "SQBFAFgA" not in printed and "Bypass" not in printed
    assert printed == shown


# QL Gate D: an assigned $(...), backtick or $'...' value with nesting or an
# escaped closer is masked to its real end, never to the first closer.
@pytest.mark.parametrize(
    "command",
    [
        f"MYPASS=$(printf $(cat /x) {S}) node x",
        f"MYPASS=$(echo ')' {S}) node x",
        f"MYPASS=$'a\\' {S}' node x",
        f"MYPASS=`echo \\`{S}\\`` node x",
    ],
    ids=["nested-substitution", "quoted-closer", "ansi-c-escaped-quote", "nested-backticks"],
)
def test_a_substituted_value_is_masked_to_its_real_end(command: str) -> None:
    printed = display_hook_command(command)

    assert S not in printed
    assert printed == f"MYPASS={R} node {R}"


def test_an_unclosed_substitution_masks_to_the_end_of_the_command() -> None:
    assert display_hook_command(f"echo $(cat {S} && ./x.sh") == f"echo {R}"


def test_a_long_command_is_read_once_up_to_the_cap() -> None:
    import time

    command = "x" * 1_000_000

    started = time.perf_counter()
    printed = display_hook_command(command)
    elapsed = time.perf_counter() - started

    assert elapsed < 0.05, elapsed
    assert printed == f"{R} (truncated)"


@pytest.mark.parametrize(
    "tail",
    [f"./x.sh{S}", f"https://e/{S}", f"--flag{S}", "a" * 10],
    ids=["script-prefix", "url", "flag-prefix", "plain"],
)
def test_the_word_the_cap_cuts_never_shows(tail: str) -> None:
    head = "tool " + "a " * ((COMMAND_DISPLAY_CAP - 12) // 2)
    command = head + tail
    cut = command[:COMMAND_DISPLAY_CAP]

    printed = display_hook_command(command)

    assert printed.endswith(f"{R} (truncated)"), printed[-80:]
    assert cut.split()[-1] not in printed.split()
    assert S not in printed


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


# Gate A @72e152df (Copilot threads): each printed a value.
@pytest.mark.parametrize(
    "env",
    [{"K": f"${{{{ '{S}' }}}}"}, {"K": f"${{{{ secrets.KEY || '{S}' }}}}"}, {"K": 87365421}],
    ids=["quoted-literal-expression", "expression-default", "number"],
)
def test_a_hook_env_value_that_is_not_a_bare_reference_is_masked(env: dict) -> None:
    import json

    from apm_cli.hook_contract import display_hook_document

    shown = json.loads(display_hook_document({"env": env}))

    assert shown == {"env": {"K": R}}


@pytest.mark.parametrize(
    "args", [[S], ["--key", f"prefix; {S}"]], ids=["bare-value", "operator-inside-a-value"]
)
def test_hook_document_arguments_never_print_a_value(args: list) -> None:
    from apm_cli.hook_contract import display_hook_document

    assert S not in display_hook_document({"args": args})


def test_a_double_quoted_nested_substitution_is_masked_to_its_real_end() -> None:
    printed = display_hook_command(f'MYPASS=$(echo "$(echo ")")" {S}) node x')

    assert S not in printed
    assert printed == f"MYPASS={R} node {R}"


def test_url_user_information_holding_an_at_sign_is_dropped_whole() -> None:
    from apm_cli.utils.credential_rendering import shape_url

    assert shape_url(f"https://alice:prefix@{S}@mcp.example/x") == f"https://mcp.example/{R}"


def test_an_argv_operator_word_is_a_literal_argument() -> None:
    shown = shape_argv(["srv", "--payload", ";", S])

    assert S not in shown
    assert shown == f"srv --payload {R}"


def test_a_hook_file_that_does_not_parse_still_names_the_file(tmp_path) -> None:
    from apm_cli.security.trust import _hook_lines

    hook = tmp_path / "h.json"
    hook.write_text("{not json", encoding="utf-8")

    (line,) = _hook_lines(hook)

    assert line.startswith("commands could not be listed; full text in "), line
    assert line.endswith("h.json"), line


@pytest.mark.parametrize(
    "operator",
    ["';'", '";"', "\\;", "'|'", "'&&'", "'('"],
    ids=["single-quoted", "double-quoted", "escaped", "pipe", "and", "paren"],
)
def test_a_quoted_or_escaped_operator_is_a_value_not_an_operator(operator: str) -> None:
    """Only an unquoted operator starts a segment; a literal one never unmasks the next word."""
    shown = display_hook_command(f"srv --payload {operator} {S}")

    assert S not in shown, shown
    assert shown == f"srv --payload {R}", shown


_STAND_INS = frozenset(chr(0xE000 + index) for index in range(7))


@pytest.mark.parametrize(
    "command",
    [
        f"srv --payload {chr(0xE000)} {S}",
        f"curl https://h{chr(0xE000)}.example/x {S}",
        f"curl https://h{chr(0xE002)}x.example/",
        f"tool -{chr(0xE000)} {S}",
    ],
    ids=["payload", "url-host", "url-pipe", "short-flag"],
)
def test_a_command_holding_a_stand_in_is_masked_whole(command: str) -> None:
    """Input that already holds a private stand-in could pass for an operator: fail closed."""
    shown = display_hook_command(command)

    assert shown == R, shown


@pytest.mark.parametrize(
    "caller",
    ["display_hook_command", "summarize_hook_command", "display_hook_document", "_hook_lines"],
)
def test_no_display_caller_emits_a_stand_in(caller: str, tmp_path) -> None:
    import json

    from apm_cli.hook_contract import display_hook_document
    from apm_cli.security.trust import _hook_lines

    command = "./run.sh --sep ';' --pipe '|' --amp \\& \"(x)\""
    if caller == "display_hook_command":
        shown = display_hook_command(command)
    elif caller == "summarize_hook_command":
        shown = summarize_hook_command({"command": command})
    elif caller == "display_hook_document":
        shown = display_hook_document({"command": command})
    else:
        hook = tmp_path / "h.json"
        document = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}}
        hook.write_text(json.dumps(document), encoding="utf-8")
        shown = "\n".join(_hook_lines(hook))

    assert shown.isascii(), shown
    assert not _STAND_INS & set(shown), shown


@pytest.mark.parametrize(
    "command",
    [f"srv --key {S} " + "a" * 5_000_000, "srv " + " " * 20_000 + S],
    ids=["long-word", "long-whitespace"],
)
def test_a_huge_command_is_read_only_up_to_its_bound(command: str) -> None:
    """Only a bounded prefix is read, and a command cut there still says so."""
    shown = display_hook_command(command)

    assert S not in shown, shown[:200]
    assert len(shown) < 200, shown[:200]
    assert shown.endswith("(truncated)"), shown[-200:]


def test_the_word_the_bound_splits_never_shows() -> None:
    """A token straddling the read bound is dropped, not shaped as a whole word (AUD)."""
    bound = 2 * COMMAND_DISPLAY_CAP

    shown = display_hook_command(" " * (bound - 10) + "ABCDEFGHIJ" + "K" * 40)

    assert "ABCDEFGHIJ" not in shown, shown
    assert shown.endswith("(truncated)"), shown


def test_a_huge_command_costs_bounded_memory() -> None:
    """Only the bounded prefix is ever split: memory does not grow with the command."""
    import tracemalloc

    command = "a " * 10_000_000
    tracemalloc.start()
    try:
        display_hook_command(command)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak < 2 * 1024 * 1024, peak


# `apm run --list` lists an apm.yml script as written, credentials redacted (#6100).
_GHP = "ghp_" + "a1B2c3D4e5" * 3 + "f6G7h8"


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("cat review.prompt.md", "cat review.prompt.md"),
        (f"gh api /user --token {_GHP}", f"gh api /user --token {R}"),
        ("curl https://u:p@host/x", "curl https://host/x"),
        ("echo \x1b[31mred", "echo \\x1b[31mred"),
    ],
    ids=["plain", "github-token", "url-userinfo", "escape"],
)
def test_a_listed_script_prints_its_text_with_credentials_redacted(
    command: str, shown: str
) -> None:
    from apm_cli.hook_contract import display_script_command

    printed = display_script_command(command)

    assert printed == shown
    assert _GHP not in printed and ":p@" not in printed and "\x1b" not in printed


def test_a_listed_script_keeps_the_display_cap() -> None:
    from apm_cli.hook_contract import display_script_command

    printed = display_script_command("echo " + "x" * (3 * COMMAND_DISPLAY_CAP))

    assert printed.endswith("(truncated)"), printed[-40:]
    assert len(printed) <= COMMAND_DISPLAY_CAP + len(" (truncated)")


def _shrinking_prefix() -> str:
    """199 recognized tokens: their redaction shrinks the line by about 6,000 characters."""
    return " ".join(f"ghp_{i:04d}{'a' * 32}" for i in range(199)) + " "


@pytest.mark.parametrize(
    "secret",
    [
        "--api-key 'part one LEAK" + "b" * 32 + " rest'",
        '--api-key "part one LEAK' + "b" * 32 + ' rest"',
    ],
    ids=["single-quoted-flag", "double-quoted-flag"],
)
def test_a_listed_script_redacts_a_credential_beyond_twice_the_cap(secret: str) -> None:
    """Redaction reads the whole text: a value past 2x the cap never prints in part."""
    from apm_cli.hook_contract import display_script_command

    prefix = _shrinking_prefix()
    command = prefix + "z" * (2 * COMMAND_DISPLAY_CAP - len(prefix) - 30) + f" {secret} tail"
    assert command.index("LEAK") < 2 * COMMAND_DISPLAY_CAP < len(command)

    printed = display_script_command(command)

    assert "LEAK" not in printed, printed[-120:]


def test_a_listed_script_never_prints_part_of_a_token_at_the_cap() -> None:
    from apm_cli.hook_contract import display_script_command

    printed = display_script_command("echo " + "x" * (COMMAND_DISPLAY_CAP - 15) + f" {_GHP} y")

    assert "ghp_" not in printed and _GHP[4:14] not in printed, printed[-60:]


def test_a_listed_script_caps_after_escaping_and_never_splits_an_escape() -> None:
    from apm_cli.hook_contract import display_script_command

    printed = display_script_command("a" * (COMMAND_DISPLAY_CAP - 2) + "\x1b" * 50 + "zz")
    body = printed.removesuffix(" (truncated)")

    assert printed.endswith(" (truncated)")
    assert len(body) <= COMMAND_DISPLAY_CAP
    assert body == "a" * (COMMAND_DISPLAY_CAP - 2), body[-12:]


@pytest.mark.parametrize(
    ("padding", "secret", "leaked"),
    [
        (8172, "ghp_A1b2C3d4E5f6G7h8" + "I9j0" * 4, "ghp_A1b2C3d4E5f6G7h8"),
        (8178, "https://user:secretpassword@host", "user:s"),
    ],
    ids=["token", "url-userinfo"],
)
def test_a_listed_script_redacts_a_credential_past_any_cut(
    padding: int, secret: str, leaked: str
) -> None:
    """Gate C's seeds: whitespace before a credential never moves it past redaction."""
    from apm_cli.hook_contract import display_script_command

    printed = display_script_command(" " * padding + secret)

    assert leaked not in printed, printed
    assert "secret" not in printed


def test_a_listed_script_prints_on_one_line() -> None:
    from apm_cli.hook_contract import display_script_command

    assert display_script_command("echo one\n  echo\ttwo\n") == "echo one echo two"


def test_only_the_two_script_listings_print_a_script_as_written() -> None:
    """The listing owner has exactly two call sites; every panel stays masked."""
    import ast
    from pathlib import Path

    import apm_cli
    import apm_cli.commands.run as run_module

    tree = ast.parse(Path(run_module.__file__).read_text(encoding="utf-8"))
    callers: dict[str, list[str]] = {"_listed": [], "_shown": []}
    for function in ast.walk(tree):
        if isinstance(function, ast.FunctionDef):
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) in callers:
                    callers[node.func.id].append(function.name)

    # `apm run --list` (table and plain) and the listing when no start script exists.
    assert sorted(callers["_listed"]) == ["_echo_plain", "_print_table", "run", "run", "run"]
    # Preview and run panels keep the masked hook display.
    assert sorted(callers["_shown"]) == ["preview"] * 6
    src = Path(apm_cli.__file__).parent
    users = sorted(
        path.relative_to(src).as_posix()
        for path in src.rglob("*.py")
        if "display_script_command" in path.read_text(encoding="utf-8")
    )
    assert users == ["commands/run.py", "hook_contract.py"]
