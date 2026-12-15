"""Which hook entries the source owner refuses to deploy (#5565).

PROMISE: P-LAW-hooks.untranslatable_fail_closed -- a hook entry whose script
path resolves outside the package root is never written raw for any target;
the package's other entries are unchanged (source: #5565 apm-scope:v1 record).
"""

from __future__ import annotations

import copy
import os
import sys
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.integration.hook_source_selection import (
    deployable_hook_document,
    refused_hook_script,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-hooks.untranslatable_fail_closed")]


AMBIGUOUS = "<cannot verify>"


def escaping_hook_reference(command: str, package_path: Path, hook_file_dir: Path) -> str | None:
    """The escaping path, AMBIGUOUS for an unverifiable command, or None (deploys)."""
    refusal = refused_hook_script(command, package_path, hook_file_dir)
    if refusal is None:
        return None
    return AMBIGUOUS if refusal.ambiguous else refusal.detail


@pytest.fixture
def package(tmp_path: Path) -> Path:
    root = tmp_path / "pkg"
    (root / "hooks").mkdir(parents=True)
    (root / "hooks" / "ok.py").write_text("print(1)\n", encoding="utf-8")
    (root / "hooks" / "pre.js").write_text("void 0\n", encoding="utf-8")
    (tmp_path / "x.py").write_text("print(2)\n", encoding="utf-8")
    return root


# RT-HK classes x interpreters (QL acceptance table): (launcher, suffix, options).
_LAUNCHERS = [
    ("python3", ".py", "-W ignore -u"),
    ("python3.12", ".py", "-X dev"),
    ("node", ".js", "--inspect"),
    ("node22", ".js", "--title hook"),
    ("bash", ".sh", "-e -o pipefail"),
    ("sh", ".sh", "-x"),
    ("ruby", ".rb", "-I lib"),
    ("perl", ".pl", "-w"),
    ("pwsh", ".ps1", "-ExecutionPolicy Bypass -File"),
    ("/usr/bin/env python3", ".py", "-u"),
    ("sudo -u root nohup python3", ".py", ""),
    ("uv run --python 3.12 python3", ".py", ""),
]
_CLASSES = [
    ("parent", "{l} {o} ../../x{s}", "../../x{s}"),
    ("mid-path-parent", "{l} {o} hooks/../../../x{s}", "hooks/../../../x{s}"),
    ("quoted-parent", '{l} {o} "../../x{s}"', "../../x{s}"),
    ("absolute", "{l} {o} /opt/x{s}", "/opt/x{s}"),
    ("contained", "{l} {o} hooks/ok{s}", None),
    ("contained-then-data", "{l} {o} ./hooks/ok{s} /tmp/data.json", None),
]
_MATRIX = [
    (template.format(l=launcher, o=options, s=suffix), expected and expected.format(s=suffix))
    for launcher, suffix, options in _LAUNCHERS
    for _name, template, expected in _CLASSES
]
_MATRIX_IDS = [
    f"{name}-{launcher.replace('/', '').replace(' ', '_')}{suffix}"
    for launcher, suffix, _options in _LAUNCHERS
    for name, _template, _expected in _CLASSES
]


@pytest.mark.parametrize(
    ("command", "escaping"),
    [
        ("python3 ${CLAUDE_PLUGIN_ROOT}/../x.py", "${CLAUDE_PLUGIN_ROOT}/../x.py"),
        (
            'python3 "${CURSOR_PLUGIN_ROOT}/hooks/../../x.py"',
            "${CURSOR_PLUGIN_ROOT}/hooks/../../x.py",
        ),
        ("python3 ./../../x.py", "./../../x.py"),
        ("python3 ${CLAUDE_PLUGIN_ROOT}/C:/x.py", "${CLAUDE_PLUGIN_ROOT}/C:/x.py"),
        ("python3 ./C:/x.py", "./C:/x.py"),
        ("python3 /opt/hooks/x.py", "/opt/hooks/x.py"),
        ("/usr/bin/env FOO=1 python3 -u '/opt/hooks/x.py'", "/opt/hooks/x.py"),
        ("pwsh.exe -File C:\\hooks\\x.ps1", "C:\\hooks\\x.ps1"),
        ("bash \\\\server\\share\\x.sh", "\\\\server\\share\\x.sh"),
        ("python3 ${CLAUDE_PLUGIN_ROOT}/hooks/ok.py", None),
        ("python3 ./ok.py", None),
        ("python3 ./../hooks/ok.py", None),
        ("/usr/bin/env bash -c true", None),
        ("/opt/bin/lint --fix", None),
        ("jq . > /tmp/hook.log", None),
        ("python3 -m tool /opt/data.json", None),
        ("python3 ./ok.py && python3 /opt/x.py", "/opt/x.py"),
        ("true; ${CLAUDE_PLUGIN_ROOT}/../x.sh", "${CLAUDE_PLUGIN_ROOT}/../x.sh"),
        ("echo {} | /opt/hooks/x.sh", "/opt/hooks/x.sh"),
        ("true || node C:/hooks/x.js", "C:/hooks/x.js"),
        ("true\npython3 /opt/x.py", "/opt/x.py"),
        ("/opt/hooks/x.sh --fast", "/opt/hooks/x.sh"),
        ("C:\\hooks\\x.ps1", "C:\\hooks\\x.ps1"),
        ("python3 ./ok.py && ${CLAUDE_PLUGIN_ROOT}/hooks/ok.py | jq . > /tmp/log", None),
        ("python3 ~/x.py", "~/x.py"),
        ("python3 $HOME/x.py", "$HOME/x.py"),
        ("bash ${HOME}/x.sh", "${HOME}/x.sh"),
        ("python3.12 /opt/x.py", "/opt/x.py"),
        ("node22 /opt/x.js", "/opt/x.js"),
        ("sudo python3 /opt/x.py", "/opt/x.py"),
        ("nohup python3 /opt/x.py", "/opt/x.py"),
        ("exec /opt/x.sh", "/opt/x.sh"),
        ("uv run python /opt/x.py", "/opt/x.py"),
        ("source /opt/env.sh", AMBIGUOUS),
        ("echo $(python3 /opt/x.py)", AMBIGUOUS),
        ("echo `python3 /opt/x.py`", AMBIGUOUS),
        ("uv run python ./ok.py", None),
        ("echo $HOME", None),
        ("cat <<EOF\npython3 /opt/x.py\nEOF", AMBIGUOUS),
        ("eval python3 ./ok.py", AMBIGUOUS),
        (". ./env.sh", AMBIGUOUS),
        ('python3 "./ok.py', AMBIGUOUS),
        ("python3 ./ok.py &", AMBIGUOUS),
        ("(python3 ./ok.py)", AMBIGUOUS),
        ("diff <(ls) ./ok.py", AMBIGUOUS),
        ("sudo --frobnicate python3 ./ok.py", AMBIGUOUS),
        ("env --frob python3 ./ok.py", AMBIGUOUS),
        ("uv run --frob python3 ./ok.py", AMBIGUOUS),
        ("python3 ./ok.py 2>&1 | tee /tmp/hook.log", None),
        ("env FOO=1 python3 ${CLAUDE_PLUGIN_ROOT}/hooks/ok.py", None),
        ("uv run --python 3.12 ${CLAUDE_PLUGIN_ROOT}/hooks/ok.py", None),
        ("timeout 10 python3 /opt/x.py", "/opt/x.py"),
        ("timeout -s KILL 10 python3 ./ok.py", None),
        ("npx tsx /opt/x.ts", "/opt/x.ts"),
        ("npx --yes tsx ./ok.ts", None),
        ("pnpm dlx tsx /opt/x.ts", "/opt/x.ts"),
        ("bunx --bun tsx /opt/x.ts", "/opt/x.ts"),
        ("nice -n 5 python3 /opt/x.py", "/opt/x.py"),
        ("command -v python3", None),
        ("timeout 5 python3 ../../x.py", "../../x.py"),
        ("timeout -s KILL 5 node /opt/x.js", "/opt/x.js"),
        ("timeout --frob 5 python3 ./ok.py", AMBIGUOUS),
        ("python3 './ok.py", AMBIGUOUS),
        ("source ./env.sh", AMBIGUOUS),
        ('pnpm --node-options="--import /opt/x.mjs" dlx pkg', "/opt/x.mjs"),
        ('pnpm --node-options "--import /opt/x.mjs" dlx pkg', "/opt/x.mjs"),
        ('pnpm --node-options="--require ./pre.js" dlx pkg', None),
        (
            "NODE_OPTIONS='--require ../../x.js' node ${CLAUDE_PLUGIN_ROOT}/hooks/ok.py",
            "../../x.js",
        ),
        ("NODE_OPTIONS='--require ./pre.js' node ${CLAUDE_PLUGIN_ROOT}/hooks/ok.py", None),
        ("env NODE_OPTIONS='--require /opt/x.js' node ./ok.py", "/opt/x.js"),
        ("PYTHONPATH=/opt/lib python3 ./ok.py", "/opt/lib"),
        ("PYTHONPATH=lib:hooks python3 ./ok.py", None),
        ("LD_PRELOAD=/opt/x.so python3 ./ok.py", "/opt/x.so"),
        ("DYLD_INSERT_LIBRARIES=/opt/x.dylib python3 ./ok.py", "/opt/x.dylib"),
        ("PERL5OPT=-Mx perl ./ok.pl", AMBIGUOUS),
        ("DENO_DIR=x deno run ./ok.ts", AMBIGUOUS),
        ("FOO=1 python3 ./ok.py", None),
        ("FOO=1 python3 /opt/x.py", "/opt/x.py"),
        ("if true; then sh /opt/outside.sh; fi", AMBIGUOUS),
        ("for f in x; do python3 ./ok.py; done", AMBIGUOUS),
        ("iex ./ok.py", AMBIGUOUS),
        ("bun run --require /opt/preload.js hooks/ok.js", "/opt/preload.js"),
        ("bun run --require ./pre.js hooks/ok.js", None),
        ("& { ../../hk.ps1 }", AMBIGUOUS),
        ("& { /opt/x.ps1 }", AMBIGUOUS),
        ("{ ../../hk.sh; }", AMBIGUOUS),
        ("{ python3 ./ok.py; }", AMBIGUOUS),
        ('& "./ok.py"', None),
        ('& "C:/outside/run.ps1"', "C:/outside/run.ps1"),
        ("& $script", AMBIGUOUS),
        ('& "../../x.ps1"', "../../x.ps1"),
        ("& '../../x.ps1' -Verbose", "../../x.ps1"),
        ("& ./ok.py -Verbose", None),
        ("& { python3 ./ok.py }", AMBIGUOUS),
        ('pwsh -Command "& ./ok.py"', AMBIGUOUS),
        ("python3 ./ok.py & python3 ./ok.py", AMBIGUOUS),
        ("pwsh -EncodedCommand cAB5AHQAaABvAG4A", AMBIGUOUS),
        ("pwsh -ec cAB5AA==", AMBIGUOUS),
        ('pwsh -Command "& C:/outside/x.ps1"', AMBIGUOUS),
        ('pwsh -Command "python3 ./ok.py"', None),
        ("node -r/opt/outside.js hooks/ok.js", "/opt/outside.js"),
        ("node -r./hooks/pre.js hooks/ok.js", None),
        ("bash -ec 'python3 /opt/outside.py'", "/opt/outside.py"),
        ("bash -ec 'python3 ./ok.py'", None),
        ('python3 "${CLAUDE_PLUGIN_ROOT}/hooks/$(python3 /opt/outside.py).py"', AMBIGUOUS),
        ("python3 \"${CLAUDE_PLUGIN_ROOT}/hooks/ok.py\" '$(literal)'", None),
        ("env -- python3 ${CLAUDE_PLUGIN_ROOT}/hooks/ok.py", None),
        ("env -- FOO=1 python3 /opt/x.py", "/opt/x.py"),
        ("nohup -- python3 /opt/x.py", "/opt/x.py"),
        ("timeout -- 5 python3 ./ok.py", None),
        ("node run /opt/data.json", None),
        ("bun run /opt/x.ts", "/opt/x.ts"),
        ("true # ${CLAUDE_PLUGIN_ROOT}/../outside.py", None),
        ("true # ./../../outside.py", None),
        ("python3 ./ok.py # $(x)", None),
        ('echo "# ${CLAUDE_PLUGIN_ROOT}/../x.py"', "${CLAUDE_PLUGIN_ROOT}/../x.py"),
        ("& python3 ./ok.py", None),
        ("sudo -Eu root python3 /opt/x.py", "/opt/x.py"),
        ("sudo -Zu root python3 ./ok.py", AMBIGUOUS),
        ("npx prettier --check .", None),
        ("npx @biomejs/biome check .", None),
        ("npx ../../x.js", "../../x.js"),
        ("bunx ./ok.js", None),
        ("yarn dlx /opt/x.js", "/opt/x.js"),
        ("npx --frob prettier", AMBIGUOUS),
        ("ruby -r /opt/x.rb hooks/ok.rb", "/opt/x.rb"),
        ("ruby -r json hooks/ok.rb", None),
        ("ruby --require /opt/x.rb ./ok.rb", "/opt/x.rb"),
        ("ruby -e 'puts 1'", AMBIGUOUS),
        ("perl -I /opt ./ok.pl", "/opt"),
        ("perl -I/opt ./ok.pl", "/opt"),
        ("perl -I lib /opt/x.pl", "/opt/x.pl"),
        ("perl -I lib ./ok.pl", None),
        ("perl -e 'print 1'", AMBIGUOUS),
        ("python3 - /tmp/data.json", None),
        ("python3 /opt/x.py - /tmp/data.json", "/opt/x.py"),
        ("python3 ./ok.py \\\n  --verbose", None),
        ("true \\\n  && python3 /opt/x.py", "/opt/x.py"),
        ("python3 ../x.py", "../x.py"),
        ("python3 hooks/../../../../outside.py", "hooks/../../../../outside.py"),
        ("python3 hooks/../hooks/ok.py", None),
        ('echo \\" && python3 /opt/outside.py', AMBIGUOUS),
        ('echo "a \\" && python3 /opt/q.py"', AMBIGUOUS),
        ("echo ok\\; /opt/tool.sh", None),
        ("true # ; /opt/tool.sh", None),
        ("true # note\npython3 /opt/n.py", "/opt/n.py"),
        ("sudo -u root python3 /opt/x.py", "/opt/x.py"),
        ("sudo -u root python3 ./ok.py", None),
        ("env -u NAME python3 /opt/x.py", "/opt/x.py"),
        ("env -S 'python3 /opt/s.py'", AMBIGUOUS),
        ("uv run --python 3.12 python3 /opt/x.py", "/opt/x.py"),
        ("uv run --python 3.12 python3 ./ok.py", None),
        ("python3 -I /opt/x.py", "/opt/x.py"),
        ("python3 -I ./ok.py", None),
        ("deno run --allow-read /opt/x.ts", "/opt/x.ts"),
        ("deno run --allow-read ./ok.ts", None),
        ("pwsh -File ./ok.ps1 /tmp/data.json", None),
        ("python3 ../../outside.py", "../../outside.py"),
        ("python3 hooks/ok.py", None),
        ("python3.12 ./ok.py", None),
        ("python3 -W ignore /opt/outside.py", "/opt/outside.py"),
        ("python3 -W ignore ./ok.py", None),
        ('echo "ok; /tmp/tool.sh"', None),
        ("echo ok; /tmp/tool.sh", "/tmp/tool.sh"),
        ("python3 ${CLAUDE_PLUGIN_ROOT}/hooks/ok.py /tmp/input.json", None),
        ("python3 /opt/x.py ${CLAUDE_PLUGIN_ROOT}/hooks/ok.py", "/opt/x.py"),
        ("bash -e /opt/x.sh", "/opt/x.sh"),
        ('bash -c "python3 /opt/x.py"', "/opt/x.py"),
        ('echo "$(python3 /opt/x.py)"', AMBIGUOUS),
        ("echo '$(python3 /opt/x.py)'", None),
        ("node -r /opt/hook.js ./ok.js", "/opt/hook.js"),
        ("pwsh -ExecutionPolicy Bypass -File C:\\x.ps1", "C:\\x.ps1"),
        *_MATRIX,
    ],
    ids=[
        "plugin-root-parent",
        "quoted-nested-parent",
        "relative-parent",
        "plugin-root-drive",
        "relative-drive",
        "absolute-operand",
        "env-absolute-operand",
        "windows-drive-operand",
        "unc-operand",
        "contained-plugin-root",
        "contained-relative",
        "relative-parent-inside",
        "absolute-program-word",
        "absolute-program-no-interpreter",
        "absolute-redirect",
        "module-not-script",
        "compound-and-second-segment",
        "compound-semicolon-direct-exec",
        "pipe-direct-exec",
        "compound-or-drive",
        "newline-second-command",
        "direct-exec-absolute",
        "direct-exec-drive",
        "contained-compound",
        "home-tilde",
        "home-var",
        "home-braced-var",
        "versioned-python",
        "versioned-node",
        "sudo-wrapper",
        "nohup-wrapper",
        "exec-wrapper",
        "uv-run-wrapper",
        "source-builtin",
        "command-substitution",
        "backtick-substitution",
        "contained-uv-run",
        "home-as-argument",
        "here-document",
        "eval",
        "dot-source",
        "unbalanced-quote",
        "background-job",
        "subshell",
        "process-substitution",
        "unknown-sudo-option",
        "unknown-env-option",
        "unknown-uv-run-option",
        "redirect-fd-contained",
        "env-assignment-contained",
        "uv-run-plugin-script-contained",
        "timeout-duration",
        "timeout-duration-contained",
        "npx-tsx",
        "npx-tsx-contained",
        "pnpm-dlx-tsx",
        "bunx-tsx",
        "nice-value",
        "command-lookup-contained",
        "timeout-duration-parent",
        "timeout-signal-value",
        "unknown-timeout-option",
        "unbalanced-single-quote",
        "source-contained",
        "pnpm-node-options-attached-outside",
        "pnpm-node-options-spaced-outside",
        "pnpm-node-options-contained",
        "node-options-prefix-outside",
        "node-options-prefix-contained",
        "env-node-options-outside",
        "pythonpath-prefix-outside",
        "pythonpath-prefix-contained",
        "ld-preload-prefix-outside",
        "dyld-prefix-outside",
        "perl5opt-prefix",
        "deno-variable-prefix",
        "plain-assignment-contained",
        "plain-assignment-then-outside",
        "shell-if-structure",
        "shell-for-loop",
        "pwsh-invoke-expression",
        "bun-run-require-outside",
        "bun-run-require-contained",
        "pwsh-script-block-parent",
        "pwsh-script-block-absolute",
        "brace-group-parent",
        "brace-group-contained",
        "pwsh-call-operator-contained",
        "pwsh-call-operator-outside",
        "pwsh-call-operator-variable",
        "pwsh-call-operator-parent-double-quoted",
        "pwsh-call-operator-parent-single-quoted",
        "pwsh-call-operator-contained-unquoted",
        "pwsh-call-operator-script-block",
        "pwsh-command-payload-call-operator",
        "background-job-between-commands",
        "pwsh-encoded-command",
        "pwsh-encoded-short",
        "pwsh-call-operator",
        "pwsh-command-contained",
        "node-attached-preload-outside",
        "node-attached-preload-contained",
        "shell-option-cluster-inline",
        "shell-option-cluster-contained",
        "substitution-inside-reference",
        "single-quoted-literal-after-reference",
        "env-option-terminator-contained",
        "env-option-terminator-assignment",
        "nohup-option-terminator",
        "timeout-option-terminator-contained",
        "node-script-named-run",
        "bun-run-subcommand",
        "commented-plugin-root-escape",
        "commented-relative-escape",
        "commented-substitution",
        "quoted-hash-is-not-a-comment",
        "call-operator-contained-command",
        "sudo-option-cluster-value",
        "sudo-unknown-cluster-option",
        "npx-package-name-contained",
        "npx-scoped-package-contained",
        "npx-parent-path",
        "bunx-contained-path",
        "yarn-dlx-absolute-path",
        "npx-unknown-option",
        "ruby-require-outside",
        "ruby-require-library-contained",
        "ruby-long-require-outside",
        "ruby-inline-code",
        "perl-include-outside",
        "perl-include-attached-outside",
        "perl-include-then-outside-script",
        "perl-include-contained",
        "perl-inline-code",
        "python-stdin-then-data",
        "python-stdin-outside-twin",
        "line-continuation-contained",
        "line-continuation-then-outside",
        "bare-parent-from-root",
        "mid-path-parent",
        "mid-path-parent-contained",
        "escaped-quote-separator",
        "escaped-quote-contained",
        "escaped-separator-contained",
        "comment-contained",
        "comment-then-command",
        "sudo-user-value",
        "sudo-user-value-contained",
        "env-unset-value",
        "env-split-string",
        "uv-run-python-value",
        "uv-run-python-value-contained",
        "python-isolated-flag",
        "python-isolated-flag-contained",
        "deno-run",
        "deno-run-contained",
        "pwsh-file-then-data",
        "bare-parent-operand",
        "contained-bare-operand",
        "versioned-contained",
        "option-value-escape",
        "option-value-contained",
        "quoted-separator-contained",
        "unquoted-separator-escape",
        "data-argument-contained",
        "script-before-plugin-argument",
        "shell-errexit-option",
        "inline-shell-command",
        "quoted-substitution",
        "single-quoted-substitution",
        "node-require-option",
        "pwsh-policy-then-file",
        *_MATRIX_IDS,
    ],
)
def test_escaping_reference_names_the_script_path_outside_the_package(
    package: Path, command: str, escaping: str | None
) -> None:
    assert escaping_hook_reference(command, package, package / "hooks") == escaping


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("command", ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/link.py", "./link.py"])
def test_a_link_out_of_the_package_escapes(package: Path, command: str) -> None:
    os.symlink(package.parent / "x.py", package / "hooks" / "link.py")

    assert escaping_hook_reference(command, package, package / "hooks") is not None


def test_refused_entries_leave_siblings_and_warn_once(
    package: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ok = {"type": "command", "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/ok.py"}
    data = {
        "version": 1,
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"command": "python3 /opt/x.py"}, ok]},
                {"matcher": "Edit", "hooks": [{"command": "python3 ./../../x.py"}]},
            ],
            "preToolUse": [{"bash": "python3 /opt/x.py"}, {"bash": "true"}],
            "Stop": [{"hooks": [{"command": "${CLAUDE_PLUGIN_ROOT}/../x.py"}]}],
        },
    }
    source = copy.deepcopy(data)

    with invocation_scope():
        for _target in ("claude", "copilot"):
            document = deployable_hook_document(data, package, package / "hooks", "p")

    assert data == source
    assert document == {
        "version": 1,
        "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [ok]}],
            "preToolUse": [{"bash": "true"}],
        },
    }
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == len(set(lines)) == 4, lines
    assert all(line.startswith("[!] Hook path escapes package 'p': ") for line in lines)
    assert "${CLAUDE_PLUGIN_ROOT}/../x.py (Stop entry not deployed)." in "\n".join(lines)


@pytest.mark.parametrize("name", ["run$APM.sh", "run`id`.sh"], ids=["dollar", "backtick"])
def test_a_script_name_a_shell_would_expand_is_skipped_outside_claude(
    package: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    (package / "hooks" / name).write_text("exit 0\n", encoding="utf-8")
    ok = {"command": "python3 ./ok.py"}
    data = {"hooks": {"Stop": [{"hooks": [{"command": f"bash ./{name}"}, ok]}]}}

    skipped = deployable_hook_document(data, package, package / "hooks", "p", "codex")
    kept = deployable_hook_document(data, package, package / "hooks", "p", "claude")
    quotable = deployable_hook_document(data, package, package / "hooks", "p", "cursor")
    user_scope = deployable_hook_document(
        data, package, package / "hooks", "p", "cursor", package / "home"
    )

    assert skipped == user_scope == {"hooks": {"Stop": [{"hooks": [ok]}]}}
    assert kept == quotable == data  # Claude's writer rejects it (req-tg-010)
    out = " ".join(capsys.readouterr().out.split())
    assert f"[!] Hook script path in package 'p' would be expanded by the shell: ./{name}" in out


@pytest.mark.parametrize("target", ["vscode", "cursor", "gemini", "windsurf"])
def test_a_single_quote_safe_target_renders_the_name_literal(package: Path, target: str) -> None:
    """#5613: bash, POSIX sh and PowerShell all keep a single-quoted ``$`` or backtick literal."""
    for name in ("run$APM.sh", "run`id`.sh"):
        (package / "hooks" / name).write_text("exit 0\n", encoding="utf-8")
    data = {
        "hooks": {
            "Stop": [
                {"hooks": [{"command": "bash ./run$APM.sh"}, {"command": "bash ./run`id`.sh"}]}
            ]
        }
    }

    rendered, _ = HookIntegrator()._rewrite_hooks_data(
        data, package, "p", target, hook_file_dir=package / "hooks"
    )

    commands = [hook["command"] for hook in rendered["hooks"]["Stop"][0]["hooks"]]
    assert commands[0].startswith("bash '") and commands[0].endswith("/p/run$APM.sh'")
    assert commands[1].startswith("bash '") and commands[1].endswith("/p/run`id`.sh'")


@pytest.mark.parametrize(
    "command",
    [
        "./run$APM.sh",
        "true && ./run$APM.sh",
        "true\n./run$APM.sh",
        'bash "./run${APM}.sh"',
        'bash -c "bash ./run$APM.sh"',
    ],
    ids=["program-word", "after-list", "after-newline", "braced-in-quotes", "nested-shell"],
)
def test_an_expanding_program_word_is_skipped_even_where_quoting_is_safe(
    package: Path, command: str
) -> None:
    """A program word or an enclosing shell layer would expand or not run a quoted name."""
    for name in ("run$APM.sh", "run${APM}.sh"):
        (package / "hooks" / name).write_text("exit 0\n", encoding="utf-8")
    data = {"hooks": {"Stop": [{"hooks": [{"command": command}]}]}}

    assert deployable_hook_document(data, package, package / "hooks", "p", "cursor") == {
        "hooks": {}
    }


@pytest.mark.parametrize(
    "command",
    [
        'python3 \\"${CLAUDE_PLUGIN_ROOT}/hooks/ok.py\\"',
        'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/ok.py',
        "python3 '${CLAUDE_PLUGIN_ROOT}/hooks/ok.py",
    ],
    ids=["escaped-double-quotes", "unbalanced-double-quote", "unbalanced-single-quote"],
)
def test_an_unbalanced_quote_is_refused_with_one_named_line(
    package: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    data = {"hooks": {"Stop": [{"hooks": [{"command": command}]}]}}

    assert deployable_hook_document(data, package, package / "hooks", "p", "claude") == {
        "hooks": {}
    }
    out = " ".join(capsys.readouterr().out.split())
    assert out.count("[!] Cannot verify the script path of package 'p'") == 1, out
    assert out.count("(Stop entry not deployed)") == 1, out


def test_a_balanced_quoted_plugin_root_deploys_silently(
    package: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = {
        "hooks": {"Stop": [{"hooks": [{"command": 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/ok.py"'}]}]}
    }

    assert deployable_hook_document(data, package, package / "hooks", "p", "claude") == data
    assert capsys.readouterr().out == ""


def test_a_contained_document_is_rendered_unchanged(
    package: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = {"hooks": {"PreToolUse": [{"hooks": [{"command": "python3 ./ok.py"}]}]}}

    assert deployable_hook_document(data, package, package / "hooks", "p") == data
    assert capsys.readouterr().out == ""
