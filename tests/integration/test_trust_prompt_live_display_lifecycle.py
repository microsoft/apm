"""The executable trust question is visible during ``apm install`` (#6802).

PROMISE: P-INV-I7 -- nothing is skipped silently: when an install reaches the
trust gate in an interactive terminal, the question ``Trust <package>? [y/N]``
stays on screen until it is answered (the live progress display is paused,
not repainted over it), the install then completes, a "yes" deploys the
approved hook in the same run with the definition the approval pins, and a
"no" parks it (source: docs/src/content/docs/guides/approve-executables.md).
CELL: OP=install SRC=git PRIM=hook GATE=interactive-prompt TGT=claude SCOPE=project
"""

from __future__ import annotations

import json
import os
import re
import select
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.security.trust_fingerprint import hook_file_fingerprint
from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

pty = pytest.importorskip("pty")  # no pseudo-terminals on Windows

_HOOK = '{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"echo guard"}]}]}}\n'
_QUESTION = b"[y/N]"
_HOLD_S = 3.0  # the question stays up this long before it is answered
_CURSOR_UP = b"\x1b[1A"
_ANSI = re.compile(
    rb"\x1b\[[0-9;?]*[ -/]*[@-~]"
)  # a live-display repaint moves the cursor up over the question


@dataclass(frozen=True)
class _Run:
    code: int
    held: bytes  # everything printed between the question and the answer
    output: bytes


def _world(
    tmp_path: Path, names: tuple[str, ...] = ("hooky",)
) -> tuple[Path, dict[str, str], bytes]:
    """A project depending on ``acme/<name>#v1.0.0`` git packages with one hook each.

    ``hooky`` runs ``echo guard``; any other package runs ``echo guard-<name>``.
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    # As for a user: no CI marker and no CA directory, so the shipped entrypoint
    # records the install verdict around the question.
    for name in ("CI", "APM_NON_INTERACTIVE", "APM_PROGRESS", "GITHUB_ACTIONS", "SSL_CERT_DIR"):
        env.pop(name, None)
    env.update({"TERM": "xterm-256color", "COLUMNS": "120", "LINES": "40"})

    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    rewrites = []
    for name in names:
        package = LocalPackageFactory(isolated.package_root).create(name, version="1.0.0")
        hooks = package.root / ".apm" / "hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        command = "echo guard" if name == "hooky" else f"echo guard-{name}"
        (hooks / "guard.json").write_bytes(_HOOK.replace("echo guard", command).encode("ascii"))
        repository = repositories.create(name, source_tree=package.root)
        commit = repositories.commit(repository, message=f"{name} 1.0.0")
        repositories.tag(repository, "v1.0.0", commit)
        rewrites.append((repository, f"https://github.com/acme/{name}"))
    env = repositories.url_rewrite_subprocess_env_many(tuple(rewrites))

    project = isolated.work_root / "project"
    (project / ".claude").mkdir(parents=True)
    dump_yaml(
        {
            "name": "project",
            "version": "1.0.0",
            "targets": ["claude"],
            # The trust gate is opt-in: an executables block turns it on.
            "executables": {"allow": {}},
            "dependencies": {"apm": [f"acme/{name}#v1.0.0" for name in names]},
        },
        project / "apm.yml",
    )
    return project, env, _HOOK.encode("ascii")


def _install_answering(
    binary: Path,
    project: Path,
    env: dict[str, str],
    answer: bytes,
    before_answer: Callable[[], None] | None = None,
) -> _Run:
    """``apm install`` on a pseudo-terminal; answer the trust question after a hold."""
    return _answering(
        binary, ("install",), project, env, answer, (_QUESTION,), _HOLD_S, before_answer
    )


def _answering(
    binary: Path,
    args: tuple[str, ...],
    cwd: Path,
    env: dict[str, str],
    answer: bytes,
    questions: tuple[bytes, ...],
    hold: float,
    before_answer: Callable[[], None] | None = None,
    then: tuple[tuple[bytes, Callable[[], None] | None], ...] = (),
) -> _Run:
    """Run the CLI on a pseudo-terminal; send *answer* *hold* seconds after a question.

    *then* answers each further question in turn, its callable run just before.
    """
    steps = ((answer, before_answer), *then)
    controller, worker = pty.openpty()
    proc = subprocess.Popen(
        (str(binary), *args),
        cwd=cwd,
        env=env,
        stdin=worker,
        stdout=worker,
        stderr=worker,
        close_fds=True,
    )
    os.close(worker)
    output, held, start = bytearray(), None, None
    asked_at, answered = None, 0
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        ready, _, _ = select.select([controller], [], [], 0.1)
        if ready:
            try:
                chunk = os.read(controller, 65536)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
        asked = sum(output.count(question) for question in questions)
        if asked_at is None and answered < len(steps) and asked > answered:
            asked_at = time.monotonic()
            if start is None:
                seen = next(question for question in questions if question in output)
                start = output.index(seen) + len(seen)
        if asked_at is not None and time.monotonic() - asked_at >= hold:
            held = bytes(output[start:]) if held is None else held
            reply, before = steps[answered]
            if before is not None:
                before()
            os.write(controller, reply)
            answered, asked_at = answered + 1, None
        if not ready and proc.poll() is not None:
            break
    if proc.poll() is None:
        proc.kill()
    os.close(controller)
    assert start is not None, output.decode("utf-8", "replace")
    return _Run(proc.wait(timeout=30), held or b"", bytes(output))


def _deployed_hook_commands(project: Path) -> list[str]:
    settings = project / ".claude" / "settings.json"
    if not settings.is_file():
        return []
    data = json.loads(settings.read_text(encoding="utf-8"))
    return [
        hook["command"]
        for entries in data.get("hooks", {}).values()
        for entry in entries
        for hook in entry.get("hooks", [])
    ]


def test_a_yes_keeps_the_question_visible_and_deploys_the_approved_hook(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env, hook_bytes = _world(tmp_path)

    run = _install_answering(apm_binary_path, project, env, b"y\n")

    assert run.held.count(_CURSOR_UP) == 0, run.held  # nothing repainted over the question
    assert b"integrate" not in run.held, run.held
    assert run.code == 0, run.output.decode("utf-8", "replace")
    after = run.output[run.output.index(_QUESTION) :]
    assert b"integrate" in after  # the progress display came back after the answer
    assert b"Installed 1 APM dependency" in after
    config = json.loads((Path(env["APM_HOME"]) / "config.json").read_text(encoding="utf-8"))
    pinned = config["executables"]["allow"]["acme/hooky"]["hooks"][".apm/hooks/guard.json"]
    installed = project / "apm_modules" / "acme" / "hooky"
    hook_file = installed / ".apm" / "hooks" / "guard.json"
    assert hook_file.read_bytes() == hook_bytes  # the definition the question listed
    assert pinned == hook_file_fingerprint(installed, hook_file)
    # Deployed in the same run, not on the next install.
    assert _deployed_hook_commands(project) == ["echo guard"], run.output.decode()


def test_a_no_keeps_the_question_visible_and_parks_the_hook(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env, _ = _world(tmp_path)

    run = _install_answering(apm_binary_path, project, env, b"n\n")

    assert run.held.count(_CURSOR_UP) == 0, run.held
    assert b"integrate" not in run.held, run.held
    assert run.code == 0, run.output.decode("utf-8", "replace")
    assert _deployed_hook_commands(project) == []
    assert b"left parked" in run.output


def test_a_yes_pins_the_listed_hook_so_bytes_changed_during_the_question_never_deploy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The approval records the pins the question listed, never a re-read (#6802)."""
    project, env, hook_bytes = _world(tmp_path)
    installed = project / "apm_modules" / "acme" / "hooky"
    hook_file = installed / ".apm" / "hooks" / "guard.json"
    listed: list[str] = []

    def swap_the_hook() -> None:
        listed.append(hook_file_fingerprint(installed, hook_file))
        hook_file.write_bytes(_HOOK.replace("echo guard", "echo swapped").encode("ascii"))

    run = _install_answering(apm_binary_path, project, env, b"y\n", swap_the_hook)

    text = run.output.decode("utf-8", "replace")
    assert hook_file.read_bytes() != hook_bytes, text  # the swap reached the package
    config = json.loads((Path(env["APM_HOME"]) / "config.json").read_text(encoding="utf-8"))
    pinned = config["executables"]["allow"]["acme/hooky"]["hooks"][".apm/hooks/guard.json"]
    assert pinned == listed[0], text  # the definition the question listed
    assert pinned != hook_file_fingerprint(installed, hook_file), text
    assert run.code == 0, text
    assert _deployed_hook_commands(project) == [], text  # the changed hook never deploys
    assert (
        "Parked hook file '.apm/hooks/guard.json' (acme/hooky): definition changed since approval"
        in text
    )
    assert "Re-approve: apm approve acme/hooky" in text


@pytest.mark.parametrize("swapped", [True, False], ids=["swapped", "unchanged-control"])
def test_an_approved_hook_changed_while_a_later_question_is_open_never_deploys(
    tmp_path: Path, apm_binary_path: Path, swapped: bool
) -> None:
    """Two packages: A is approved, then A's hook changes while B is asked (#6802).

    Every plan is built before any package is written, so A's hook is judged
    again against its pin when A is written; the changed bytes never deploy.
    """
    project, env, _ = _world(tmp_path, ("hooky", "hookz"))
    hook = project / "apm_modules" / "acme" / "hooky" / ".apm" / "hooks" / "guard.json"

    def swap_a() -> None:
        hook.write_bytes(_HOOK.replace("echo guard", "echo swapped").encode("ascii"))

    run = _answering(
        apm_binary_path,
        ("install",),
        project,
        env,
        b"y\n",
        (_QUESTION,),
        _HOLD_S,
        then=((b"y\n", swap_a if swapped else None),),
    )

    text = run.output.decode("utf-8", "replace")
    assert run.code == 0, text
    assert text.count("[y/N]") == 2, text  # A and B were each asked once
    parked = (
        "Parked hook file '.apm/hooks/guard.json' (acme/hooky): definition changed since approval"
    )
    if swapped:
        assert _deployed_hook_commands(project) == ["echo guard-hookz"], text
        assert parked in text
    else:
        assert _deployed_hook_commands(project) == ["echo guard", "echo guard-hookz"], text
        assert parked not in text


def _claude_plugin_world(tmp_path: Path, scope: str) -> tuple[Path, dict[str, str], Path]:
    """A local Claude-format plugin with one hook, installed for Claude (native route)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    for name in ("CI", "APM_NON_INTERACTIVE", "APM_PROGRESS", "GITHUB_ACTIONS", "SSL_CERT_DIR"):
        env.pop(name, None)
    for name in ("COPILOT_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        env.pop(name, None)
    env.update({"TERM": "xterm-256color", "COLUMNS": "120", "LINES": "40"})
    plugin = isolated.package_root / "clawd"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(
        '{"name": "clawd", "version": "1.0.0"}', encoding="ascii"
    )
    (plugin / "hooks").mkdir()
    (plugin / "hooks" / "hooks.json").write_bytes(_HOOK.encode("ascii"))
    home = Path(env["APM_HOME"]) if scope == "user" else isolated.work_root / "project"
    home.mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["claude"],
            "executables": {"allow": {}},
            "dependencies": {"apm": [str(plugin)]},
        },
        home / "apm.yml",
    )
    cwd = isolated.work_root / "project"
    cwd.mkdir(parents=True, exist_ok=True)
    return cwd, env, plugin


@pytest.mark.parametrize("answer", [b"y\n", b"n\n"], ids=["yes", "no-control"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_yes_admits_a_native_claude_plugin_in_the_same_run(
    tmp_path: Path, apm_binary_path: Path, scope: str, answer: bytes
) -> None:
    """A Claude-format plugin on the native Claude route is asked for its whole-plugin pin.

    The gate's split verdict cannot see that route, so the question used to record
    a hook-file pin the native admission never reads and the plugin stayed parked.
    """
    cwd, env, _ = _claude_plugin_world(tmp_path, scope)
    args = ("install", "-g") if scope == "user" else ("install",)

    run = _answering(apm_binary_path, args, cwd, env, answer, (_QUESTION,), _HOLD_S)

    # Rich wraps long paths; read the output as one line of words.
    text = " ".join(_ANSI.sub(b"", run.output).decode("utf-8", "replace").split())
    assert run.code == 0, text
    base = Path(env["HOME"]) if scope == "user" else cwd
    settings = base / ".claude" / "settings.json"
    enabled = settings.is_file() and "clawd" in settings.read_text(encoding="utf-8")
    store = Path(env["APM_HOME"]) / "config.json"  # written only by a yes
    config = json.loads(store.read_text(encoding="utf-8")) if store.is_file() else {}
    granted = config.get("executables", {}).get("allow", {})
    if answer == b"y\n":
        (entry,) = granted.values()
        pin = entry["plugin"]
        assert re.search(rf"plugin \. whole plugin.* {pin.split(':')[1][:8]}", text), text
        assert json.dumps(granted).count(pin) == 1
        assert enabled, text  # deployed whole in the same run
        assert "Parked native plugin" not in text
    else:
        assert granted == {}, granted
        assert not enabled, text
        assert "Parked native plugin" in text


def test_a_non_interactive_install_parks_without_a_question(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: CI never asks; the hook stays parked with the unchanged remedy."""
    project, env, _ = _world(tmp_path)
    env["CI"] = "true"

    result = subprocess.run(
        (str(apm_binary_path), "install"),
        cwd=project,
        env=env,
        capture_output=True,
        timeout=180,
        check=False,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert result.stderr == b""
    # Byte-identical to main (paths, the fixture commit and the duration masked).
    shown = result.stdout.decode("utf-8").replace(str(tmp_path), "<TMP>")
    shown = re.sub(r"@[0-9a-f]{8}\b", "@<SHA>", re.sub(r"in \d+\.\d+s", "in <T>s", shown))
    assert shown == _CI_INSTALL_OUTPUT
    assert _deployed_hook_commands(project) == []


_CI_INSTALL_OUTPUT = (
    "[>] Installing dependencies from apm.yml...\n"
    "[>] Resolving acme/hooky...\n"
    "[i] Targets: claude  (source: apm.yml)\n"
    "  [+] acme/hooky #v1.0.0 @<SHA>\n"
    "[!] acme/hooky: hooks skipped (not approved in executables.allow). "
    "Run 'apm approve acme/hooky' to approve its hooks.\n"
    "  |-- (files unchanged)\n"
    "[!] 1 package(s) have executable primitives parked pending approval; "
    "install completed without deploying them.\n"
    "[i] Trust one: apm approve acme/hooky  |  Inspect: apm policy explain acme/hooky\n"
    "[i] Added apm_modules/ to .gitignore\n"
    "\n"
    "[*] Installed 1 APM dependency in <T>s.\n"
)


@pytest.mark.parametrize(
    ("args", "golden"),
    [
        (
            ("cache", "clean"),
            b"Remove all cache content in <TMP>/isolated/cache? [y/N]: n\r\n[i] Aborted.\r\n",
        ),
        (
            ("deps", "clean"),
            b"[!] This will remove the entire apm_modules/ directory (0 package(s))\r\n"
            b"Continue? [y/n]: n\r\n[i] Operation cancelled\r\n",
        ),
    ],
    ids=["click-confirm", "rich-confirm"],
)
def test_a_migrated_question_prints_byte_for_byte_as_on_main(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...], golden: bytes
) -> None:
    """Control: moving a question behind the owner changes no prompt text or default."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    for name in ("CI", "APM_NON_INTERACTIVE", "APM_PROGRESS", "GITHUB_ACTIONS"):
        env.pop(name, None)
    env.update({"TERM": "xterm-256color", "COLUMNS": "120", "LINES": "40"})
    project = isolated.work_root / "project"
    (project / "apm_modules" / "acme" / "x").mkdir(parents=True)
    (project / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="ascii")

    run = _answering(apm_binary_path, args, project, env, b"n\n", (b"[y/N]", b"[y/n]"), 0.3)

    assert run.code == 0, run.output
    # Every prompt character and default as on main; ANSI styling follows the terminal.
    shown = _ANSI.sub(b"", run.output).replace(str(tmp_path).encode(), b"<TMP>")
    assert shown == golden
