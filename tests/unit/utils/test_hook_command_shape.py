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
    (f"curl -H 'X-Custom: {S}' https://e/x", f"curl {R}"),
    (f"curl -sH 'X-Custom: {S}' https://e/x", f"curl {R}"),
    (f'curl -sSLH "X-Key: {S}" https://e/x', f"curl {R}"),
    (f"curl -fsSLu alice:{S} https://e/x", f"curl {R}"),
    (f"curl -su alice:{S} https://e/x", f"curl {R}"),
    (
        f"curl --proxy-header 'X-Key: {S}' https://e/x",
        f"curl {R}",
    ),
    # An expansion masks the rest of the command (#6444).
    (f"curl -H $'X-Key: {S}' https://e/x", f"curl {R}"),
    (f'curl -H "X-Key: a\\"{S}" https://e/x', f"curl {R}"),
    (f"curl -H 'X-Key: a'\\''{S}' https://e/x", f"curl {R}"),
    (f'curl -H X-Key:"a {S}" https://e/x', f"curl {R}"),
    (
        f"curl -X POST -d @- https://hooks.slack.com/services/T0/B0/{S}",
        f"curl {R}",
    ),
    (f'curl --data-raw \'{{"key":"{S}"}}\' https://e/x', f"curl {R}"),
    (f"mysql -p{S} db", f"mysql {R}"),
    (f"mytool login {S}", f"mytool {R}"),
    (f"GH_TOKEN={S} gh api user", f"{R}"),
    (f"export TOKEN={S}; ./x.sh", f"export {R}"),
    (f"tool --token {S}", f"tool {R}"),
    (f"tool --api-key={S}", f"tool {R}"),
    (f"python3 -c 'k=\"{S}\"'", f"python3 {R}"),
    (f"http GET https://e/x X-Key:{S}", f"http {R}"),
    (f"curl -H 'X-Key: {S}", f"curl {R}"),
    (f"curl https://u:{S}@e/x", f"curl {R}"),
    (f"echo {S} | tool", f"echo {R}"),
    (f"tool --x={S} && other {S}", f"tool {R}"),
]

# S-1 v2 (red-team): a glued short value, a redirection target and every
# header form; each header keeps its name.
V2_FORMS = [
    ("mysql -pABC db", f"mysql {R}"),
    ("tool > /tmp/s3cr3tVALUEq", f"tool {R}"),
    ("tool >> log && next arg", f"tool {R}"),
    (f"curl -sSLH 'X-Key: {S}' https://e/x", f"curl {R}"),
    (
        f"curl --header='X-Api-Token: {S}' https://e/x",
        f"curl {R}",
    ),
    (
        f"curl --header 'X-Api-Token: {S}' https://e/x",
        f"curl {R}",
    ),
    (f"curl -HX-Api-Token:{S} https://e/x", f"curl {R}"),
]

# Program, flags, script paths and hosts stay readable.
READABILITY = [
    (
        "curl -fsSL https://raw.githubusercontent.com/o/r/main/i.sh | sh",
        f"curl {R}",
    ),
    (
        "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/guard.py --mode strict",
        f"python3 {R}",
    ),
    ("bash .github/hooks/check.sh", "bash .github/hooks/check.sh"),
    ("npx -y prettier --write .", f"npx {R}"),
    ("node ./scripts/hook.mjs", "node ./scripts/hook.mjs"),
    ("npm run lint", "npm run lint"),
    ("pwsh -File ./hooks/x.ps1", f"pwsh {R}"),
    (
        "jq -r '.tool_input.command' | grep -q 'rm -rf' && exit 2",
        f"jq {R}",
    ),
    ("curl -fsSL -H 'X-Flag;' https://e/i.sh | sh", f"curl {R}"),
    # Windows paths are read whole, never stripped of their separators.
    # Windows paths lex non-POSIX: only the program word shows (#6482).
    ("pwsh -File C:\\hooks\\x.ps1", f"pwsh {R}"),
    ("cmd /c C:\\x.bat", f"cmd {R}"),
    (
        f"powershell -NoProfile -File C:\\h\\x.ps1 -Token {S}",
        f"powershell {R}",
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

    assert summary == f"runs curl {R}"


def test_an_argument_holding_spaces_is_judged_whole() -> None:
    shown = shape_argv(["tool", f"--header=Authorization: Bearer {S}", f"two words {S}"])

    assert shown == f"tool {R}"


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
            f"stdio  npx {R}",
        ),
        (
            _server(command="srv", args=[f"--header=Authorization: Bearer {S}"]),
            f"stdio  srv {R}",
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
    assert stdio == f"stdio  mytool {R}"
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
    # Not every word is a plain literal: only the program word shows (#6280).
    assert line == f"PreToolUse: curl {R}", line


def test_l3_a_verbose_hook_document_masks_header_and_env_values() -> None:
    from apm_cli.hook_contract import display_hook_document

    document = {"command": f"curl -H 'X-Custom: {S}' https://e/x", "env": {"K": S}}

    shown = display_hook_document(document)

    assert S not in shown
    assert f"curl {R}" in shown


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
        ("pwsh -File ./x.ps1", f"pwsh {R}"),
        (f"pwsh -Command \"iwr -Headers @{{k='{S}'}}\"", f"pwsh {R}"),
        ("pwsh -EncodedCommand SQBFAFgAIAAoAGkAdwByACkA", f"pwsh {R}"),
        (
            "pwsh -ExecutionPolicy Bypass -NoLogo -file ./x.ps1",
            f"pwsh {R}",
        ),
        ("pwsh -Fileabc", f"pwsh {R}"),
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
    assert printed == f"{R}"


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
    assert "|- Command: [REDACTED]" in lines, lines  # a leading NAME= is no program word
    assert "|- Args: codex [REDACTED]" in lines, lines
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
    assert printed == f"{R}"


def test_url_user_information_holding_an_at_sign_is_dropped_whole() -> None:
    from apm_cli.utils.credential_rendering import shape_url

    assert shape_url(f"https://alice:prefix@{S}@mcp.example/x") == f"https://mcp.example/{R}"


def test_an_argv_operator_word_is_a_literal_argument() -> None:
    shown = shape_argv(["srv", "--payload", ";", S])

    assert S not in shown
    assert shown == f"srv {R}"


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
    assert shown == f"srv {R}", shown


_STAND_INS = frozenset(chr(0xE000 + index) for index in range(7))


@pytest.mark.parametrize(
    ("command", "program"),
    [
        (f"srv --payload {chr(0xE000)} {S}", "srv"),
        (f"curl https://h{chr(0xE000)}.example/x {S}", "curl"),
        (f"curl https://h{chr(0xE002)}x.example/", "curl"),
        (f"tool -{chr(0xE000)} {S}", "tool"),
    ],
    ids=["payload", "url-host", "url-pipe", "short-flag"],
)
def test_a_command_holding_a_stand_in_shows_only_its_program_word(
    command: str, program: str
) -> None:
    """A character outside the plain-literal set is never shown (#6280 allowlist)."""
    shown = display_hook_command(command)

    assert shown == f"{program} {R}", shown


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


@pytest.mark.parametrize(
    ("command", "value"),
    [
        ("tool --token 2>/dev/null pw4d9x7q", "pw4d9x7q"),
        ("tool --token 2>&1 lowersecret123", "lowersecret123"),
        ("tool --token >out.txt lowersecret123", "lowersecret123"),
        ("tool --token > out.txt lowersecret123", "lowersecret123"),
        ("tool --token <in.txt lowersecret123", "lowersecret123"),
        ("tool --token >>log.txt lowersecret123", "lowersecret123"),
        ("tool --token &>all.txt lowersecret123", "lowersecret123"),
        ("tool --token 3>fd3.txt lowersecret123", "lowersecret123"),
        ("tool --token <<<x lowersecret123", "lowersecret123"),
        ("tool -t 2>/dev/null lowersecret123", "lowersecret123"),
        ("tool --password >>log.txt hunter2.pass", "hunter2.pass"),
        ("tool --token 2>x lowersecret123", "lowersecret123"),
        ("tool --token 2>&1 >out.txt lowersecret123", "lowersecret123"),
        ('tool --token "" lowersecret123', "lowersecret123"),
        ("tool --token '' lowersecret123", "lowersecret123"),
        ("tool --token '#' lowersecret123", "lowersecret123"),
        ("tool --token \\\r\n lowersecret123", "lowersecret123"),
        ("tool --token $(:) lowersecret123", "lowersecret123"),
        ("tool --token `:` lowersecret123", "lowersecret123"),
        ("tool --token $UNSET lowersecret123", "lowersecret123"),
        ("tool --token ${UNSET} lowersecret123", "lowersecret123"),
        ("tool --token <<< '' lowersecret123", "lowersecret123"),
        ("tool --token < '' lowersecret123", "lowersecret123"),
        ("tool -t 87365421 >/dev/null", "87365421"),
        ("tool -t '87365421' >/dev/null", "87365421"),
        ("tool --token 87365421 2>&1", "87365421"),
        ("tool -t {,} lowersecret123", "lowersecret123"),
        ("tool -t *.nomatch lowersecret123", "lowersecret123"),
        ("tool -t {fd}>out.txt lowersecret123", "lowersecret123"),
        ("$(printf tool) lowersecret123", "lowersecret123"),
        ("`printf tool` lowersecret123", "lowersecret123"),
        ('tool C:\\x "--token" lowersecret123', "lowersecret123"),
        ("curl -H 'Authorization: Bearer' 87365421 >/dev/null", "87365421"),
        ("tool --token${UNSET} lowersecret123", "lowersecret123"),
        ("tool --token$(:) lowersecret123", "lowersecret123"),
        ("tool --token`:` lowersecret123", "lowersecret123"),
        ("tool token${UNSET} lowersecret123", "lowersecret123"),
        ("tool token: lowersecret123", "lowersecret123"),
        ("tool password= lowersecret123", "lowersecret123"),
        ("openssl enc -aes-256-cbc -pass stdin <<< lowersecret123", "lowersecret123"),
        ("tool <<< lowersecret123", "lowersecret123"),
        ("> /dev/null $COMMAND lowersecret123", "lowersecret123"),
        ("2>/dev/null $(printf tool) lowersecret123", "lowersecret123"),
        ("tool ${OPT:---token} lowersecret123", "lowersecret123"),
        ("tool $(printf %s --token) lowersecret123", "lowersecret123"),
        ("tool {--token,} lowersecret123", "lowersecret123"),
        ("tool A=$X lowersecret123", "lowersecret123"),
        ("curl --data-binary @- <<EOF\nhunter2pass\nEOF", "hunter2pass"),
        ("tool <<<hunter2pass", "hunter2pass"),
        ("tool ${EMPTY}--token hunter2pass", "hunter2pass"),
        ("tool $(:)--token hunter2pass", "hunter2pass"),
    ],
    ids=[
        "fd-devnull",
        "fd-dup",
        "out-glued",
        "out-spaced",
        "in",
        "append",
        "both",
        "fd3-glued",
        "herestring",
        "short-flag",
        "password-append",
        "fd-nospace",
        "two-redirections",
        "quoted-empty-between",
        "single-quoted-empty-between",
        "hash-quoted",
        "continuation-crlf",
        "empty-substitution",
        "empty-backticks",
        "unset-var",
        "unset-braced-var",
        "empty-herestring-target",
        "empty-input-target",
        "numeric-value-before-redirect",
        "quoted-numeric-value",
        "numeric-value-before-fd-dup",
        "empty-brace-expansion",
        "nullglob",
        "named-fd",
        "dynamic-program-substitution",
        "dynamic-program-backticks",
        "windows-path-non-posix",
        "split-header-numeric-before-redirect",
        "expansion-in-option-name",
        "substitution-in-option-name",
        "backticks-in-option-name",
        "expansion-after-bare-credential-word",
        "shell-label-colon",
        "shell-label-equals",
        "here-string-payload",
        "here-string-payload-bare",
        "leading-redirect-dynamic-program",
        "leading-fd-redirect-dynamic-program",
        "dynamic-option-default",
        "dynamic-option-substitution",
        "dynamic-option-brace",
        "split-assignment-argument",
        "here-doc-multiline",
        "here-string-glued",
        "expansion-prefix-option",
        "substitution-prefix-option",
    ],
)
def test_a_redirection_never_separates_an_option_from_its_value(command: str, value: str) -> None:
    """#6444: only a word the shell definitely passes as the value clears the slot;
    a dynamic program word or a non-POSIX line masks the rest."""
    from apm_cli.utils.credential_rendering import shape_command_line

    assert value not in display_hook_command(command)
    assert value not in shape_command_line(command)  # the apm run --list owner


@pytest.mark.parametrize(
    ("command", "hidden"),
    [
        ("cat docs/review#draft.md", "docs/review"),
        ("tool abcdefghijklmnopqrstuvwxyz#A1", "abcdefghij"),
        ("tool # lowersecret123", "lowersecret123"),
    ],
)
def test_a_hash_never_truncates_a_word_into_a_plain_operand(command: str, hidden: str) -> None:
    """#6444: a shell keeps '#' inside a word; the whole word is judged."""
    assert hidden not in display_hook_command(command)


def test_an_unlexable_line_never_prints_an_option_value() -> None:
    """#6444: an unbalanced quote fails closed: only the program word shows."""
    printed = display_hook_command("tool --token 'lowersecret123")
    assert "lowersecret123" not in printed
    assert printed == f"tool {R}"


@pytest.mark.parametrize(
    ("argv", "shown"),
    [
        (["tool", "hello\n", "world"], f"tool {R}"),
        (["tool\n", "x"], f"{R}"),
        (["tool", "--flag\n"], f"tool {R}"),
        (["tool", "./run.sh\n"], f"tool {R}"),
        (["tool", "$HOME\n"], f"tool {R}"),
        (["tool", "https://h.example\n"], f"tool {R}"),
    ],
    ids=["operand", "program", "long-flag", "script", "reference", "url"],
)
def test_a_trailing_newline_never_passes_an_allowlist(argv: list[str], shown: str) -> None:
    """#6444: every allowlist pattern matches the whole word, so the line stays single."""
    printed = shape_argv(argv)
    assert "\n" not in printed
    assert printed == shown


@pytest.mark.parametrize(
    "secret",
    ["ghp_J13Sentinel0000000000000000000000", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl"],
    ids=["gh-token", "jwt"],
)
def test_a_deny_matched_secret_with_a_trailing_newline_stays_masked(secret: str) -> None:
    """#6444: deny patterns keep search semantics, so a trailing newline never unmasks."""
    from apm_cli.utils.credential_rendering import redact_secrets

    assert secret not in shape_argv(["tool", f"{secret}\n"])
    assert secret not in redact_secrets(f"tool {secret}\n")
    assert secret not in redact_secrets(f"--token={secret}\n")


@pytest.mark.parametrize(
    "argv",
    [
        ["srv", "token", "abcdefghijklmnopqrstuvwxyz"],
        ["srv", "token", "hunter2pass"],
        ["srv", "--api-key", "", "hunter2pass"],
        ["srv", "password", "hunter2pass"],
        ["srv", "token:", "hunter2pass"],
        ["srv", "password=", "hunter2pass"],
    ],
    ids=[
        "bare-token-long",
        "bare-token-short",
        "empty-between",
        "bare-password",
        "label-colon",
        "label-equals",
    ],
)
def test_a_credential_word_masks_its_value_across_argv_elements(argv: list[str]) -> None:
    """#6444: context spans argv elements; the joined line also passes redact_secrets."""
    printed = shape_argv(argv)
    assert argv[-1] not in printed


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("cat review.prompt.md", "cat review.prompt.md"),
        ("cat docs/guide.md", "cat docs/guide.md"),
        ("cat docs/guide.md > out.txt", f"cat {R}"),
        ("cat ../x.md", "cat ../x.md"),
    ],
)
def test_plain_file_operands_still_show(command: str, shown: str) -> None:
    """#6280 controls: the structural masking keeps plain operands readable."""
    from apm_cli.utils.credential_rendering import shape_command_line

    assert shape_command_line(command) == shown


@pytest.mark.parametrize(
    "command",
    [
        "curl -H 'Authorization: Bearer pw4d9x7q' https://h/x",
        "curl -H Authorization: Bearer pw4d9x7q https://h/x",
        "curl -H Authorization: SomeNewScheme pw4d9x7q https://h/x",
        "curl -H authorization: Digest pw4d9x7q https://h/x",
        "curl --header Proxy-Authorization: Negotiate pw4d9x7q https://h/x",
        "curl -H Cookie: a=pw4d9x7q https://h/x",
        "curl -H 'Cookie: a=pw4d9x7q' https://h/x",
        "curl -H X-Api-Key: pw4d9x7q https://h/x",
        "curl -H X-Service-Token: pw4d9x7q https://h/x",
        "curl -H X-Client-Secret-Id: pw4d9x7q https://h/x",
        "curl -H 'X-Foo: Bearer pw4d9x7q' https://h/x",
        "curl -H X-Foo: Bearer pw4d9x7q https://h/x",
        "curl -H X-Foo: pw4d9x7q https://h/x",
        "curl -H Authorization: Basic pw4d9x7q",
        "curl -H 'Authorization: SomeNewScheme' pw4d9x7q",
        "curl -H 'Authorization: Bearer' pw4d9x7q && cat review.prompt.md",
    ],
    ids=[
        "bearer-joined",
        "bearer-split",
        "unknown-scheme-split",
        "digest-lowercase-name",
        "proxy-authorization",
        "cookie-split",
        "cookie-joined",
        "x-api-key",
        "name-ends-token",
        "name-has-secret",
        "unlisted-bearer-joined",
        "unlisted-bearer-split",
        "unlisted-empty-value-split",
        "basic-at-end",
        "quoted-lone-scheme",
        "split-then-separator-masks-to-end",
    ],
)
def test_a_credential_header_value_is_masked_whole(command: str) -> None:
    """#6444: a credential header's value is masked whole, joined or split, any scheme."""
    from apm_cli.utils.credential_rendering import shape_command_line

    assert "pw4d9x7q" not in display_hook_command(command)
    assert "pw4d9x7q" not in shape_command_line(command)


@pytest.mark.parametrize("scheme", ["Bearer", "basic", "Token", "DIGEST", "Negotiate"])
def test_an_auth_scheme_word_masks_its_credential(scheme: str) -> None:
    """#6444: an unquoted header splits the scheme from its credential."""
    from apm_cli.utils.credential_rendering import shape_command_line

    command = f"curl -H Authorization: {scheme} pw4d9x7q https://h/x"
    assert "pw4d9x7q" not in display_hook_command(command)
    assert "pw4d9x7q" not in shape_command_line(command)


# The #6444 review rounds' last leak classes (threads at 04:51 and 04:59): process
# substitution, a glued short-option header, a line continuation splitting a
# credential word, a substitution resetting a pending option and a numeric
# program word. The positive allowlist (#6280) shows only the program word.
@pytest.mark.parametrize(
    ("command", "secret", "shown"),
    [
        ("tool --config <(printf %s lowersecret123)", "lowersecret123", f"tool {R}"),
        ("(true);$COMMAND lowersecret123", "lowersecret123", R),
        (
            "curl -sHAuthorization: SomeNewScheme pw4d9x7q https://h/x",
            "pw4d9x7q",
            f"curl {R}",
        ),
        ("tool to\\\nken lowersecret123", "lowersecret123", f"tool {R}"),
        ("tool -t > >(cat) hunter2pass", "hunter2pass", f"tool {R}"),
        ("123 > /dev/null s3cr3tVALUEq", "s3cr3tVALUEq", f"123 {R}"),
    ],
    ids=[
        "process-substitution",
        "subshell-expansion",
        "glued-header",
        "continuation",
        "substitution-resets-option",
        "numeric-program",
    ],
)
def test_the_last_leak_classes_show_only_the_program_word(
    command: str, secret: str, shown: str
) -> None:
    printed = display_hook_command(command)

    assert secret not in printed
    assert printed == shown


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("cat review.prompt.md", "cat review.prompt.md"),
        ("node dist/index.js", "node dist/index.js"),
        ("./scripts/build.sh out", "./scripts/build.sh out"),
        ("make all", "make all"),
        ("ls -la src", f"ls {R}"),
        ("cat /etc/hosts", f"cat {R}"),
        ("cat $FILE", f"cat {R}"),
        ("cat 'notes.md'", f"cat {R}"),
        ("cat my-token-file.md", f"cat {R}"),
        ("FOO=1 make all", R),
    ],
    ids=[
        "file-name",
        "relative-path",
        "script-path",
        "make-target",
        "option",
        "absolute-path",
        "expansion",
        "quoted",
        "credential-word",
        "assignment",
    ],
)
def test_only_an_all_literal_command_shows_as_written(command: str, shown: str) -> None:
    printed = display_hook_command(command)

    assert printed == shown
    assert printed in (command, f"{command.split()[0]} {R}", R)


# #6280 amendment 1: a harness-documented project-root variable on a closed list is
# shown by name, never expanded; any other expansion stays masked.
@pytest.mark.parametrize(
    ("command", "shown"),
    [
        (
            "bash ${CLAUDE_PROJECT_DIR}/.claude/hooks/x.sh",
            "bash ${CLAUDE_PROJECT_DIR}/.claude/hooks/x.sh",
        ),
        ("${CLAUDE_PROJECT_DIR}/.claude/hooks/x.sh", "${CLAUDE_PROJECT_DIR}/.claude/hooks/x.sh"),
        ("bash ${GITHUB_TOKEN}/.claude/hooks/x.sh", f"bash {R}"),
        ("bash ${HOME}/.claude/hooks/x.sh", f"bash {R}"),
        ("bash ${CLAUDE_PROJECT_DIR}/../../etc/x", f"bash {R}"),
        (f"bash ${{CLAUDE_PROJECT_DIR}}/{S}", f"bash {R}"),
        ("bash ${CLAUDE_PROJECT_DIR:-/tmp}/x.sh", f"bash {R}"),
        (
            'python3 "${CLAUDE_PROJECT_DIR}/.claude/hooks/x.py"',
            'python3 "${CLAUDE_PROJECT_DIR}/.claude/hooks/x.py"',
        ),
        ('python3 "${CLAUDE_PROJECT_DIR}/$(id).py"', f"python3 {R}"),
        ('python3 "${GITHUB_TOKEN}/x.py"', f"python3 {R}"),
        ('bash "${CLAUDE_PROJECT_DIR}/$(id)"', f"bash {R}"),
        ('bash "${CLAUDE_PROJECT_DIR}/${GITHUB_TOKEN}"', f"bash {R}"),
        ("bash '${CLAUDE_PROJECT_DIR}/.claude/hooks/x.sh'", f"bash {R}"),
        ('bash "${CLAUDE_PROJECT_DIR}"/.claude/hooks/x.sh', f"bash {R}"),
    ],
    ids=[
        "listed-root",
        "listed-root-program",
        "unlisted-token",
        "unlisted-home",
        "listed-root-escaping",
        "listed-root-secret-path",
        "listed-root-default-expansion",
        "listed-root-double-quoted",
        "listed-root-quoted-substitution",
        "unlisted-quoted",
        "listed-root-quoted-command-substitution",
        "listed-root-quoted-nested-token",
        "listed-root-single-quoted",
        "listed-root-partially-quoted",
    ],
)
def test_only_a_listed_project_root_variable_shows_unexpanded(command: str, shown: str) -> None:
    printed = display_hook_command(command)

    assert printed == shown
    assert "/home/" not in printed and S not in printed


# #6444 threads (credential_rendering.py:293/296): a lone URL's host passes the same
# plain-literal and credential checks, and a line break is judged before any
# whitespace is collapsed.
@pytest.mark.parametrize(
    "command",
    [
        "https://h;tool${IFS}--token${IFS}hunter2pass",
        "https://h$(id)x/path",
        "https://ghp_abcdefghijklmnopqrstuvwxyz0123456789.example/x",
        "https://u:hunter2pass@h.example/x?sig=hunter2pass#frag",
    ],
    ids=["shell-host", "substitution-host", "token-host", "userinfo-query-fragment"],
)
def test_a_lone_url_shows_only_a_plain_host(command: str) -> None:
    printed = display_hook_command(command)

    assert "hunter2pass" not in printed and "IFS" not in printed and "ghp_" not in printed
    assert "$(" not in printed and ";" not in printed
    assert printed in (R, "https://h.example/[REDACTED]"), printed


def test_a_plain_lone_url_keeps_scheme_and_host() -> None:
    assert display_hook_command("https://hooks.example.com:8443/notify") == (
        f"https://hooks.example.com:8443/{R}"
    )


@pytest.mark.parametrize(
    "command",
    ["echo ok\ncat review.prompt.md", "cat a.md\r\nrm b.md", "make\vall"],
    ids=["newline", "crlf", "vertical-tab"],
)
def test_a_multiline_command_never_shows_as_written(command: str) -> None:
    printed = display_hook_command(command)

    assert printed == f"{command.split()[0]} {R}", printed


# #6444 threads (credential_rendering.py:243/263): a URL scheme passes the same
# credential checks as its host, and a program word must be a plain literal (or
# the listed project-root form) before any operand shows.
def test_a_credential_shaped_scheme_is_never_shown() -> None:
    printed = display_hook_command("sk-proj-abcdefghijklmnopqrstuvwxyz0123://hooks.example/notify")

    assert "sk-proj" not in printed and "abcdefghij" not in printed
    assert printed == R


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("c++ privatefile.md", R),
        ("./sc\u00e9nario.sh notes.md", R),
        ("g++ main.c", R),
        ("python3 main.py", "python3 main.py"),
    ],
    ids=["plus-program", "unicode-script", "gpp", "plain-program"],
)
def test_operands_show_only_after_a_plain_literal_program_word(command: str, shown: str) -> None:
    printed = display_hook_command(command)

    assert printed == shown
    assert printed in (command, R)


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("https://hooks.example/notify", f"https://hooks.example/{R}"),
        ("ssh://git.example/repo", f"ssh://git.example/{R}"),
        ("ftp://files.example/x", R),
        ("token://hooks.example/x", R),
        ("ghp_abcdefghijklmnopqrstuvwxyz0123456789://host/x", R),
    ],
    ids=["https", "ssh", "unlisted-ftp", "credential-scheme", "token-scheme"],
)
def test_only_a_listed_url_scheme_is_shown(url: str, shown: str) -> None:
    assert display_hook_command(url) == shown


_HOST_TOKEN = "sk-proj-abcdefghijklmnopqrstuvwxyz0123"


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        (f"https://{_HOST_TOKEN}.hooks.example/notify", R),
        (f"https://api.{_HOST_TOKEN}.hooks.example", R),
        ("https://a1b2c3d4e5f6g7h8i9j0k.example:8443", R),
        ("https://hooks.example.com/notify", f"https://hooks.example.com/{R}"),
        ("https://raw.githubusercontent.com/o/r", f"https://raw.githubusercontent.com/{R}"),
    ],
    ids=["token-label", "mixed-host", "token-label-port", "plain-host", "plain-dotted-host"],
)
def test_a_token_shaped_host_label_is_masked_and_a_plain_host_stays(url: str, shown: str) -> None:
    """#6444 review: each DNS label is judged by the token-shape owner, so a token
    hidden behind dots masks the host while a plain host keeps every label."""
    from apm_cli.utils.credential_rendering import shape_url

    printed = shape_url(url)

    assert printed == shown
    assert _HOST_TOKEN not in printed and "a1b2c3d4e5f6g7h8i9j0k" not in printed
    assert display_hook_command(url) == shown  # an http hook's lone url


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        (f"cat {_HOST_TOKEN}.txt", f"cat {R}"),
        (f"bash ${{CLAUDE_PROJECT_DIR}}/hooks/{_HOST_TOKEN}.sh", f"bash {R}"),
        ("cat docs/a1b2c3d4e5f6g7h8i9j0k.md", f"cat {R}"),
        ("cat notes.txt", "cat notes.txt"),
        ("bash ${CLAUDE_PROJECT_DIR}/hooks/check.sh", "bash ${CLAUDE_PROJECT_DIR}/hooks/check.sh"),
        ("cat review.prompt.md", "cat review.prompt.md"),
    ],
    ids=[
        "token-basename-ext",
        "project-root-token",
        "token-in-dir",
        "plain",
        "project-root-plain",
        "dotted-plain",
    ],
)
def test_a_token_shaped_basename_with_an_extension_is_masked(command: str, shown: str) -> None:
    """#6444 review: each dot-separated part of a path segment is judged by the token-shape
    owner, so an extension never hides a token; a plain file name stays literal."""
    printed = display_hook_command(command)

    assert printed == shown
    assert _HOST_TOKEN not in printed and "a1b2c3d4e5f6g7h8i9j0k" not in printed


_LONG_TAIL = "a " * (COMMAND_DISPLAY_CAP // 2)


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        (r"cat .apm\compiled\review.txt", r"cat .apm\compiled\review.txt"),
        (r"ls .apm\compiled" "\\", r"ls .apm\compiled" "\\"),
        (r"cat .apm\compiled/review.txt", r"cat .apm\compiled/review.txt"),
        (r"cat .apm\compiled\agents1\review.txt", r"cat .apm\compiled\agents1\review.txt"),
        (r"cat C:\x\y", f"cat {R}"),
        (r"cat \\srv\share\x", f"cat {R}"),
        (r"C:\tools\run.ps1 --x", R),
        (rf"tools\run.ps1 --key={S}", rf"tools\run.ps1 {R}"),
        (rf"tools\run.ps1 {_LONG_TAIL}", rf"tools\run.ps1 {R} (truncated)"),
        ("tools\\run.ps1 a\nb", rf"tools\run.ps1 {R}"),
        ("a\\" * COMMAND_DISPLAY_CAP, f"{R} (truncated)"),
    ],
    ids=[
        "relative",
        "trailing-sep",
        "mixed-sep",
        "long-relative",
        "drive",
        "unc",
        "drive-program",
        "masked-rest",
        "long-line",
        "whitespace-arg",
        "cut-word",
    ],
)
def test_a_windows_path_renders_like_its_posix_spelling(command: str, shown: str) -> None:
    """J13 parity property: a backslash path renders exactly like its POSIX spelling
    with the anchor kept (only ``\\`` becomes ``/``), on every branch of the shaper.
    A relative path prints as written; a drive- or UNC-anchored one is absolute and
    masks like ``/x/y``, since it can carry a user or host name."""
    printed = display_hook_command(command)

    assert printed == shown
    assert printed.replace("\\", "/") == display_hook_command(command.replace("\\", "/"))
    assert "srv" not in printed


@pytest.mark.parametrize("label", [r"to\ken", r"pass\word", r"pa\ssword"])
def test_an_escaped_credential_label_masks_like_its_shell_reading(label: str) -> None:
    """A POSIX shell reads ``to\\ken`` as ``token``: a backslash word whose unescaped
    spelling names a credential is never taken as a path, so the line masks."""
    command = f"tool {label} lowersecret123"

    assert display_hook_command(command) == f"tool {R}"
    assert display_hook_command(command.replace("\\", "")) == f"tool {R}"


@pytest.mark.parametrize(
    "path",
    [
        ".apm\\gh\\p_" + "a" * 36,
        r".apm\gh\p_ab12\cd34\ef56\gh78\ij90\kl12\mn34\op56\qr78\st",
    ],
    ids=["mid-word", "segment-split"],
)
def test_a_token_split_by_backslashes_masks_like_its_shell_reading(path: str) -> None:
    """A POSIX shell reads ``.apm\\gh\\p_...`` as ``.apmghp_...``: a known secret prefix
    that starts at a former separator is never shown as a path (main masked it)."""
    assert display_hook_command(f"cat {path}") == f"cat {R}"


def _secret_re_calls(command: str) -> tuple[str, int]:
    """The display of *command* and how many SECRET_RE methods ran (a profiler, no patch)."""
    import sys

    from apm_cli.utils import credential_rendering as cr

    calls = 0

    def profile(frame, event, arg):
        nonlocal calls
        if event == "c_call" and getattr(arg, "__self__", None) is cr.SECRET_RE:
            calls += 1

    sys.setprofile(profile)
    try:
        shown = display_hook_command(command)
    finally:
        sys.setprofile(None)
    return shown, calls


def test_an_overlong_windows_path_word_masks_with_no_suffix_scan() -> None:
    """A word past the plain-word cap masks before the suffix scan: a 4 KB backslash
    word costs the SECRET_RE work of its POSIX spelling, not one search per segment."""
    word = "eyJ-\\" * 818
    shown, calls = _secret_re_calls(f"cat {word}")
    posix_shown, posix_calls = _secret_re_calls(f"cat {word.replace(chr(92), '/')}")

    assert shown == posix_shown == f"cat {R}"
    assert calls == posix_calls, (calls, posix_calls)


def test_a_declared_secret_inside_a_windows_path_is_still_masked() -> None:
    """Negative control: the structural keep runs BEFORE the by-value mask, never
    instead of it. A declared credential value inside a kept relative Windows path
    is masked by the output backstop."""
    from apm_cli.utils import credential_rendering as cr

    cr.forget_declared_values()
    cr.note_declared_source("https://alice:plainsecretvalue@example.com/repo")
    try:
        shown = cr.mask_declared_values(display_hook_command(r"cat work\plainsecretvalue\x.txt"))
    finally:
        cr.forget_declared_values()

    assert "plainsecretvalue" not in shown, shown
    assert shown.startswith("cat work\\"), shown
