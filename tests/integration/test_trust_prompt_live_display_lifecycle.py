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
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import pytest

from apm_cli.agent_plugins.constants import PLUGIN_SCHEMA_ID
from apm_cli.security.trust_fingerprint import hook_file_fingerprint
from apm_cli.utils.env_prompt import CI_ENV_MARKERS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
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
_SKILL = b"---\nname: tool\ndescription: a tool skill\n---\nRun run.sh.\n"
# A hook that runs the tool skill's own script.
_SKILL_HOOK = _HOOK.replace(
    '"command":"echo guard"', '"command":"bash ${CLAUDE_PLUGIN_ROOT}/.apm/skills/tool/run.sh"'
)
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
    tmp_path: Path,
    names: tuple[str, ...] = ("hooky",),
    *,
    hook: str = _HOOK,
    deny: dict | None = None,
) -> tuple[Path, dict[str, str], bytes]:
    """A project depending on ``acme/<name>#v1.0.0`` git packages with one hook each.

    ``hooky`` runs ``echo guard``; any other package runs ``echo guard-<name>``.
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    # As for a user: no CI marker and no CA directory, so the shipped entrypoint
    # records the install verdict around the question.
    for name in (*CI_ENV_MARKERS, "APM_NON_INTERACTIVE", "APM_PROGRESS", "SSL_CERT_DIR"):
        env.pop(name, None)
    env.update({"TERM": "xterm-256color", "COLUMNS": "120", "LINES": "40"})

    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    rewrites = []
    for name in names:
        package = LocalPackageFactory(isolated.package_root).create(name, version="1.0.0")
        hooks = package.root / ".apm" / "hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        command = "echo guard" if name == "hooky" else f"echo guard-{name}"
        (hooks / "guard.json").write_bytes(hook.replace("echo guard", command).encode("ascii"))
        if name == "hooky" and deny:  # a second executable type for the deny to judge
            (package.root / "bin").mkdir()
            (package.root / "bin" / "tool").write_text("#!/bin/sh\necho tool\n", encoding="ascii")
        if name == "hooky" and hook == _SKILL_HOOK:  # the hook runs the skill's script
            tool = package.root / ".apm" / "skills" / "tool"
            tool.mkdir(parents=True)
            (tool / "SKILL.md").write_bytes(_SKILL)
            (tool / "run.sh").write_bytes(b"echo tool\n")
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
            "executables": {"allow": {}, **({"deny": deny} if deny else {})},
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
    binary: Path | tuple[str, ...],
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
    command = (str(binary),) if isinstance(binary, Path) else tuple(binary)
    try:
        proc = subprocess.Popen(
            (*command, *args),
            cwd=cwd,
            env=env,
            stdin=worker,
            stdout=worker,
            stderr=worker,
            close_fds=True,
        )
    except BaseException:
        os.close(controller)
        raise
    finally:
        os.close(worker)
    output, held, start = bytearray(), None, None
    asked_at, answered = None, 0
    deadline = time.monotonic() + 180
    try:  # a failing before_answer callback never leaks the child or the pty (#6825 review)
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
    finally:
        if proc.poll() is None:
            proc.kill()
        os.close(controller)
        code = proc.wait(timeout=30)
    assert start is not None, output.decode("utf-8", "replace")
    return _Run(code, held or b"", bytes(output))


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
    lock = {row["repo_url"]: row for row in load_yaml(project / "apm.lock.yaml")["dependencies"]}
    if swapped:
        assert _deployed_hook_commands(project) == ["echo guard-hookz"], text
        assert parked in text
        # The lock never records the parked hook's package as deployed.
        assert lock["acme/hooky"].get("exec_status") != "deployed", lock["acme/hooky"]
    else:
        assert _deployed_hook_commands(project) == ["echo guard", "echo guard-hookz"], text
        assert parked not in text


def _claude_plugin_world(tmp_path: Path, scope: str) -> tuple[Path, dict[str, str], Path]:
    """A local Claude-format plugin with one hook, installed for Claude (native route)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    for name in (*CI_ENV_MARKERS, "APM_NON_INTERACTIVE", "APM_PROGRESS", "SSL_CERT_DIR"):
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
    declared = json.loads(settings.read_text(encoding="utf-8")) if settings.is_file() else {}
    # Enabled means an enabledPlugins entry for clawd that is true, not a mention.
    entries = {
        key: value
        for key, value in (declared.get("enabledPlugins") or {}).items()
        if key.split("@", 1)[0] == "clawd"
    }
    enabled = list(entries.values()) == [True]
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


def _claude_bin_world_after_a_yes(
    tmp_path: Path,
    apm_binary_path: Path | tuple[str, ...],
    *,
    narrowed: bool = False,
    mcp: bool = False,
) -> tuple[Path, dict[str, str], Path, str]:
    """A Claude-only plugin with bin/, installed with a yes to its whole-plugin pin.

    *narrowed* deploys it in a Claude plus OpenCode workspace whose dependency
    entry narrows it to ``targets: [claude]``: still a whole-only route. *mcp* also
    ships one MCP server (``tracker``) in ``.mcp.json``.
    """
    cwd, env, plugin = _claude_plugin_world(tmp_path, "project")
    if narrowed:
        dump_yaml(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": ["claude", "opencode"],
                "executables": {"allow": {}},
                "dependencies": {"apm": [{"path": str(plugin), "targets": ["claude"]}]},
            },
            cwd / "apm.yml",
        )
    tool = plugin / "bin" / "clawd-tool"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho clawd\n", encoding="ascii")
    tool.chmod(0o755)
    if mcp:
        (plugin / ".mcp.json").write_text(
            '{"mcpServers": {"tracker": {"command": "node", "args": ["t.js"]}}}',
            encoding="ascii",
        )
    run = _answering(apm_binary_path, ("install",), cwd, env, b"y\n", (_QUESTION,), _HOLD_S)
    text = " ".join(_ANSI.sub(b"", run.output).decode("utf-8", "replace").split())
    assert run.code == 0, text
    return cwd, env, plugin, text


def _apm(binary: Path, cwd: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        (str(binary), *args),
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def test_a_yes_to_a_claude_only_plugin_with_bin_records_it_deployed_not_parked(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6825 review: a Claude-only plugin that ships bin/ is enabled whole by the yes.

    The split gate cannot see the whole-plugin pin, so it recorded
    ``gated_pending_approval`` and the summary said the executables were parked while
    Claude had them enabled. The final native verdict owns the lock row and summary.
    """
    cwd, _env, _plugin, text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)

    declared = json.loads((cwd / ".claude" / "settings.json").read_text(encoding="utf-8"))
    enabled = {
        key: value
        for key, value in (declared.get("enabledPlugins") or {}).items()
        if key.split("@", 1)[0] == "clawd"
    }
    assert list(enabled.values()) == [True], text
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    assert row.get("exec_status") == "deployed", row
    assert "parked" not in text.lower(), text


@pytest.mark.parametrize("narrowed", [False, True], ids=["claude-workspace", "dep-narrowed"])
def test_a_frozen_replay_accepts_the_whole_claude_plugin_lock_it_wrote(
    tmp_path: Path, apm_binary_path: Path, narrowed: bool
) -> None:
    """#6825 review (FcO7P, Fc5MH): install and replay take ONE routing decision.

    The yes records the Claude-only plugin deployed; an unchanged ``--frozen``
    replay must reach the same verdict on the targets install deployed it to (a
    dependency narrowed to claude in a Claude plus OpenCode workspace too) and keep
    the lock byte for byte. Replacing only the saved whole-plugin pin, the source
    unchanged, is refused as an executables decision the gate no longer makes.
    """
    cwd, env, _plugin, _text = _claude_bin_world_after_a_yes(
        tmp_path, apm_binary_path, narrowed=narrowed
    )
    lock = cwd / "apm.lock.yaml"
    before = lock.read_bytes()

    frozen = _apm(apm_binary_path, cwd, env, "install", "--frozen")

    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    assert lock.read_bytes() == before

    store = Path(env["APM_HOME"]) / "config.json"
    config = json.loads(store.read_text(encoding="utf-8"))
    (entry,) = config["executables"]["allow"].values()
    entry["plugin"] = "sha256:" + "0" * 64  # another approval; the source is unchanged
    store.write_text(json.dumps(config), encoding="utf-8")
    revoked = _apm(apm_binary_path, cwd, env, "install", "--frozen")

    refusal = " ".join((revoked.stdout + revoked.stderr).split())
    assert revoked.returncode != 0, refusal
    assert "records an executables decision the gate no longer makes" in refusal, refusal
    assert lock.read_bytes() == before


@pytest.mark.parametrize("narrowed", [False, True], ids=["claude-workspace", "dep-narrowed"])
def test_audit_ci_accepts_the_whole_claude_plugin_lock_install_wrote(
    tmp_path: Path, apm_binary_path: Path, narrowed: bool
) -> None:
    """#6825 review (FcO7P): ``audit --ci`` is the other replay of the recorded verdict.

    Policy is consulted (no ``--no-policy``): only then does audit compare the
    locked exec status with the gate's decision now.
    """
    cwd, env, _plugin, _text = _claude_bin_world_after_a_yes(
        tmp_path, apm_binary_path, narrowed=narrowed
    )

    audit = _apm(apm_binary_path, cwd, env, "audit", "--ci")

    assert audit.returncode == 0, audit.stdout + audit.stderr


def test_a_stale_whole_pin_parks_a_claude_only_plugin_and_the_lock_says_so(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6825 review (FcO65): the native verdict owns a whole-only package's lock row.

    The yes pins the whole plugin and its hook file. A later change outside the hook
    file leaves the hook pin matching but the whole-plugin pin stale, so the native
    plan parks the plugin: nothing is registered, and the lock must not keep the
    split gate's ``deployed``. Unchanged, the same plugin records ``deployed``.
    """
    cwd, env, plugin = _claude_plugin_world(tmp_path, "project")
    run = _answering(apm_binary_path, ("install",), cwd, env, b"y\n", (_QUESTION,), _HOLD_S)
    text = " ".join(_ANSI.sub(b"", run.output).decode("utf-8", "replace").split())
    assert run.code == 0, text
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    assert row.get("exec_status") == "deployed", row  # negative control: unchanged

    (plugin / ".claude-plugin" / "plugin.json").write_text(
        '{"name": "clawd", "version": "1.0.1"}', encoding="ascii"
    )
    again = _apm(apm_binary_path, cwd, env, "install")

    output = again.stdout + again.stderr
    assert "Parked native plugin" in " ".join(output.split()), output
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    assert row.get("exec_status") == "gated_pending_approval", row


def test_a_whole_claude_plugin_parked_for_its_untrusted_bin_is_not_locked_deployed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6825 review (QL): the park OUTCOME owns the lock row, not the trust verdict.

    The whole-plugin pin still admits the plugin, but ``--no-trust-bin`` parks it
    for its bin/ in this run: nothing is registered, so the lock never says
    ``deployed``. The yes run before it is the negative control (deployed).
    """
    cwd, env, _plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    assert row.get("exec_status") == "deployed", row

    again = _apm(apm_binary_path, cwd, env, "install", "--no-trust-bin")

    output = " ".join((again.stdout + again.stderr).split())
    assert "not trusted in this run" in output, output
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    assert row.get("exec_status") == "gated_pending_approval", row


def test_a_hook_parked_at_the_write_never_downgrades_a_deny_in_the_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """hooky's hooks are approved and its bin is denied; its hook changes while hookz
    is asked. The lock keeps the deny and no longer lists hooks as allowed (#6802)."""
    project, env, _ = _world(tmp_path, ("hooky", "hookz"), deny={"acme/hooky": {"bin": True}})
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
        then=((b"y\n", swap_a),),
    )

    text = run.output.decode("utf-8", "replace")
    assert run.code == 0, text
    assert "echo swapped" not in _deployed_hook_commands(project), text
    lock = {row["repo_url"]: row for row in load_yaml(project / "apm.lock.yaml")["dependencies"]}
    hooky = lock["acme/hooky"]
    assert hooky.get("exec_status") == "denied", hooky
    assert "hooks" not in (hooky.get("exec_allowed_types") or ()), hooky


def test_a_dropped_hook_keeps_the_skill_files_it_shares(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A hook parked at the write takes only its own files, never a skill's (#6802).

    ``hooky``'s hook runs its tool skill's script; the hook changes while
    ``hookz`` is asked, so it is parked, and the skill still deploys whole.
    """
    project, env, _ = _world(tmp_path, ("hooky", "hookz"), hook=_SKILL_HOOK)
    hook = project / "apm_modules" / "acme" / "hooky" / ".apm" / "hooks" / "guard.json"

    def swap_a() -> None:
        hook.write_bytes(_SKILL_HOOK.replace("bash ", "sh ").encode("ascii"))

    run = _answering(
        apm_binary_path,
        ("install",),
        project,
        env,
        b"y\n",
        (_QUESTION,),
        _HOLD_S,
        then=((b"y\n", swap_a),),
    )

    text = run.output.decode("utf-8", "replace")
    assert run.code == 0, text
    skill = project / ".claude" / "skills" / "tool"
    assert (skill / "SKILL.md").read_bytes() == _SKILL, text
    assert (skill / "run.sh").read_bytes() == b"echo tool\n", text
    # The parked hook's own copy is absent.
    assert not (project / ".claude" / "hooks" / "hooky").exists(), text
    assert "(acme/hooky): definition changed since approval" in text


_SWAP_SITE = Path(__file__).resolve().parents[1] / "utils" / "write_phase_swap"


def _with_write_phase_swap(env: dict[str, str], tmp_path: Path, **swap: str) -> dict[str, str]:
    """*env* whose engine child runs the test-only swap site (a frozen binary loads none).

    The swap cells run on ``apm_engine_command``, the installed shipped entrypoint,
    because a ``sitecustomize`` reaches only a Python child; every cell without a
    swap still runs on the packaged binary.
    """
    from tests.utils.apm_launcher import preloaded_env

    preamble = f"import runpy\nrunpy.run_path({str(_SWAP_SITE / 'sitecustomize.py')!r})\n"
    return preloaded_env({**env, **swap}, preamble, tmp_path / "swap-preload")


def test_the_write_phase_swap_site_is_inert_without_its_variable() -> None:
    """The test-only swap site patches nothing unless a cell sets APM_TEST_SWAP_TARGET."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("APM_TEST_SWAP")}
    env["PYTHONPATH"] = str(_SWAP_SITE)
    probe = "import builtins, io, os; o, b, s = os.open, builtins.open, os.lstat; "
    probe += "import sitecustomize; "
    probe += (
        "print(sitecustomize.__file__, os.open is o, builtins.open is b is io.open, os.lstat is s)"
    )
    result = subprocess.run(
        # -S: site never imports sitecustomize before the probe captures the originals.
        [sys.executable, "-S", "-c", probe],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    origin, os_open_untouched, open_untouched, lstat_untouched = result.stdout.split()
    assert Path(origin).parent == _SWAP_SITE
    assert (os_open_untouched, open_untouched, lstat_untouched) == ("True", "True", "True")


def test_a_hook_changed_after_its_last_check_never_deploys(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """The bytes a hook deploys are the bytes its pin was checked against (#6802).

    The hook file changes at the I/O boundary as the write phase first opens it,
    after every admission check passed on the approved bytes.
    """
    project, env, _ = _world(tmp_path)
    hook = project / "apm_modules" / "acme" / "hooky" / ".apm" / "hooks" / "guard.json"
    swapped = _HOOK.replace("echo guard", "echo swapped")
    env = _with_write_phase_swap(
        env, tmp_path, APM_TEST_SWAP_TARGET=str(hook), APM_TEST_SWAP_BYTES=swapped
    )

    run = _answering(apm_engine_command, ("install",), project, env, b"y\n", (_QUESTION,), _HOLD_S)

    text = run.output.decode("utf-8", "replace")
    assert run.code == 0, text
    assert hook.read_bytes() == swapped.encode("ascii"), text  # the swap landed mid-write
    # The write consumed the bytes its pin was checked on, never the swapped file.
    assert _deployed_hook_commands(project) == ["echo guard"], text


def _agent_plugin_world(tmp_path: Path) -> tuple[Path, dict[str, str], Path]:
    """An Agent Plugin with one hook (native for Copilot) and the git package hookz."""
    project, env, _ = _world(tmp_path, ("hookz",))
    plugin = tmp_path / "isolated" / "packages" / "ap-hook"
    (plugin / "hooks").mkdir(parents=True)
    (plugin / "plugin.json").write_text(
        json.dumps({"$schema": PLUGIN_SCHEMA_ID, "name": "ap-hook", "version": "1.0.0"}),
        encoding="ascii",
    )
    (plugin / "hooks" / "hooks.json").write_bytes(
        _HOOK.replace("echo guard", "echo ap").encode("ascii")
    )
    manifest = load_yaml(project / "apm.yml")
    manifest["targets"] = ["copilot", "claude"]
    manifest["dependencies"]["apm"] = [str(plugin), *manifest["dependencies"]["apm"]]
    dump_yaml(manifest, project / "apm.yml")
    return project, env, plugin


_AP_HOOK = _HOOK.replace("echo guard", "echo ap")
_AP_SWAPPED = _HOOK.replace("echo guard", "echo swapped")
_STAGING_PREFIX = ".apm-staging-"  # native_plugins/layout._STAGING


@pytest.mark.parametrize(
    "timing",
    [
        "unchanged-control",
        "during-later-question",
        "apm-reference-during-later-question",
        "after-check",
        "after-staging",
        "staged-swap-at-pin",
    ],
)
def test_an_agent_plugin_deploys_only_the_bytes_its_approval_pinned(
    tmp_path: Path, apm_binary_path: Path, apm_engine_command: tuple[str, ...], timing: str
) -> None:
    """A native Agent Plugin copy carries exactly the bytes approved with its plugin pin (#6802)."""
    project, env, _ = _agent_plugin_world(tmp_path)
    source = project / "apm_modules" / "_local" / "ap-hook" / "hooks" / "hooks.json"

    def swap() -> None:
        source.write_bytes(_AP_SWAPPED.encode("ascii"))

    def swap_to_apm_reference() -> None:
        # Any refusing verdict counts, not only a changed definition (#6802).
        source.write_bytes(_HOOK.replace("echo guard", "bash .apm/run.sh").encode("ascii"))

    command: Path | tuple[str, ...] = apm_binary_path
    if timing == "after-check":
        # As the copy starts, before the layout's seal check (#6825 d15bff9c).
        env = _with_write_phase_swap(
            env,
            tmp_path,
            APM_TEST_SWAP_TARGET=str(source),
            APM_TEST_SWAP_BYTES=_AP_SWAPPED,
            APM_TEST_SWAP_PHASE="deploy_plugin",
        )
        command = apm_engine_command
    elif timing == "after-staging":
        # The source changes once the staged copy exists: at the first read of the
        # STAGED copy (_hash_native_files over the staging root, which also yields
        # the pin since d5e53793), never at a read of the source.
        env = _with_write_phase_swap(
            env,
            tmp_path,
            APM_TEST_SWAP_TARGET=str(source),
            APM_TEST_SWAP_BYTES=_AP_SWAPPED,
            APM_TEST_SWAP_PHASE="_hash_native_files",
            APM_TEST_SWAP_MATCH=_STAGING_PREFIX,
        )
        command = apm_engine_command
    elif timing == "staged-swap-at-pin":
        # The STAGED copy itself changes as its approval pin is checked (the pin
        # call's first lstat of the staging root): only the pin check stands
        # between those bytes and the deploy.
        env = _with_write_phase_swap(
            env,
            tmp_path,
            APM_TEST_SWAP_TARGET="@root/hooks/hooks.json",
            APM_TEST_SWAP_BYTES=_AP_SWAPPED,
            APM_TEST_SWAP_PHASE="pin_native_claude_source",
            APM_TEST_SWAP_TRIGGER="lstat",
            APM_TEST_SWAP_MATCH=_STAGING_PREFIX,
        )
        command = apm_engine_command
    later = {
        "during-later-question": swap,
        "apm-reference-during-later-question": swap_to_apm_reference,
    }.get(timing)

    run = _answering(
        command,
        ("install",),
        project,
        env,
        b"y\n",
        (_QUESTION,),
        _HOLD_S,
        then=((b"y\n", later),),
    )

    text = " ".join(_ANSI.sub(b"", run.output).decode("utf-8", "replace").split())
    deployed = project / ".agents" / "plugins" / "ap-hook" / "hooks" / "hooks.json"
    if timing == "staged-swap-at-pin":
        # The pin check refuses the changed staged copy: nothing is published.
        # Only a staged copy changed after its hash was taken can fail its pin here, so
        # this refusal is also the proof that the swap fired.
        assert "does not match the content approved with 'apm approve'" in text, text
        assert not deployed.exists(), text
        return
    if timing == "after-check":
        # #6825 FaJRW: changed after its seal, before staging: the layout refuses the
        # tree as not the content admitted, and nothing is published.
        assert run.code == 1, text
        assert "is not the content admitted: hooks/hooks.json changed after its seal" in text
        assert not deployed.exists(), text
        return
    assert run.code == 0, text
    if timing == "unchanged-control":
        assert deployed.read_bytes() == _AP_HOOK.encode("ascii"), text
        assert "1 native plugin(s) deployed to .agents/plugins/" in text
    elif timing == "during-later-question":
        # Changed before it was queued: parked by name, nothing published.
        assert not deployed.exists(), text
        assert re.search(r"Parked native plugin \S*ap-hook: content changed since approval", text)
    elif timing == "apm-reference-during-later-question":
        assert not deployed.exists(), text
        parked = r"Parked native plugin \S*ap-hook: hooks/hooks\.json references '\.apm/run\.sh'"
        assert re.search(parked, text), text
    else:
        # Changed once the verified copy is staged: it publishes the bytes judged.
        assert source.read_bytes() == _AP_SWAPPED.encode("ascii"), text  # the swap landed
        assert deployed.read_bytes() == _AP_HOOK.encode("ascii"), text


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
    for name in (*CI_ENV_MARKERS, "APM_NON_INTERACTIVE", "APM_PROGRESS"):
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


_RESIDUAL_REPORT = re.compile(r"\b(withheld|withhold|parked|park|retired|retire)\b", re.IGNORECASE)


def _native_tree(cwd: Path) -> dict[str, bytes]:
    """Every file under the locked native plugin roots, with its bytes."""
    lock = load_yaml(cwd / "apm.lock.yaml") or {}
    roots = [
        cwd / row["native_plugin"]["root"]
        for row in lock.get("dependencies") or []
        if row.get("native_plugin")
    ]
    return {
        path.relative_to(cwd).as_posix(): path.read_bytes()
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("narrowed", [False, True], ids=["claude-workspace", "dep-narrowed"])
def test_a_whole_claude_plugin_stays_whole_through_its_lifecycle(
    tmp_path: Path, apm_binary_path: Path, narrowed: bool
) -> None:
    """#6825 residual probe (QL): five callers still judge a plugin's hooks with
    ``whole=False`` (locked_hooks_retired, for_dependency, locked_withheld_hook_files,
    _report_parked_hooks, _retired_kinds). A whole-loaded Claude plugin with bin/ and
    a hook, approved once, goes through re-install, update and ``audit --ci``: every
    step exits 0, reports nothing withheld, parked or retired, keeps every deployed
    file and leaves the lock byte for byte; uninstall then removes it cleanly."""
    cwd, env, _plugin, _text = _claude_bin_world_after_a_yes(
        tmp_path, apm_binary_path, narrowed=narrowed
    )
    lock = cwd / "apm.lock.yaml"
    before, deployed = lock.read_bytes(), _native_tree(cwd)
    assert any(p.endswith("hooks/hooks.json") for p in deployed), sorted(deployed)
    assert any(p.endswith("bin/clawd-tool") for p in deployed), sorted(deployed)

    for step in (("install",), ("update", "--yes"), ("audit", "--ci")):
        run = _apm(apm_binary_path, cwd, env, *step)
        output = " ".join((run.stdout + run.stderr).split())
        assert run.returncode == 0, (step, output)
        assert not _RESIDUAL_REPORT.search(output), (step, output)
        assert lock.read_bytes() == before, (step, output)
        assert _native_tree(cwd) == deployed, (step, output)  # no hook retired or rewritten

    gone = _apm(apm_binary_path, cwd, env, "uninstall", str(_plugin))
    output = " ".join((gone.stdout + gone.stderr).split())
    assert gone.returncode == 0, output
    assert not _RESIDUAL_REPORT.search(output), output
    assert not (load_yaml(lock) or {}).get("dependencies"), output  # the plugin is removed
    assert [p for p in deployed if (cwd / p).exists()] == [], output


@pytest.mark.parametrize("case", ["no-trust-bin", "never-approved"])
def test_a_whole_claude_plugin_without_matching_consent_still_parks(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    """#6825 review (QL): an explicit ``--no-trust-bin`` and a plugin never approved
    still park a whole plugin that ships bin/ in a non-interactive run."""
    if case == "never-approved":
        cwd, env, plugin = _claude_plugin_world(tmp_path, "project")
        tool = plugin / "bin" / "clawd-tool"
        tool.parent.mkdir()
        tool.write_text("#!/bin/sh\necho clawd\n", encoding="ascii")
        tool.chmod(0o755)
        args: tuple[str, ...] = ("install",)
    else:
        cwd, env, plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)
        args = ("install", "--no-trust-bin")

    run = _apm(apm_binary_path, cwd, env, *args)

    output = " ".join((run.stdout + run.stderr).split())
    assert "Parked native plugin" in output, output
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    assert row.get("exec_status") != "deployed", row


@pytest.mark.parametrize("changed", [False, True], ids=["fresh-lock", "source-changed-control"])
def test_a_plugin_parked_by_no_trust_bin_replays_without_a_false_stale(
    tmp_path: Path, apm_binary_path: Path, changed: bool
) -> None:
    """#6802 (#6825 review, plan_admission:172): a whole plugin parked only because the
    run wrote no bin/ keeps its recorded gated status on replay. Its pin admits it,
    yet ``--frozen`` and ``audit --ci`` (which write no bin/ either) must not call
    the fresh lock stale. Control: a real source change is still refused."""
    cwd, env, plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)
    parked = _apm(apm_binary_path, cwd, env, "install", "--no-trust-bin")
    assert parked.returncode == 0, parked.stdout + parked.stderr
    lock = cwd / "apm.lock.yaml"
    before = lock.read_bytes()
    (row,) = load_yaml(lock)["dependencies"]
    assert row.get("exec_status") == "gated_pending_approval", row
    if changed:
        (plugin / "bin" / "clawd-tool").write_bytes(b"#!/bin/sh\necho changed\n")

    frozen = _apm(apm_binary_path, cwd, env, "install", "--frozen")
    audit = _apm(apm_binary_path, cwd, env, "audit", "--ci")

    frozen_out = " ".join((frozen.stdout + frozen.stderr).split())
    audit_out = " ".join((audit.stdout + audit.stderr).split())
    assert lock.read_bytes() == before
    if changed:
        assert frozen.returncode != 0 or audit.returncode != 0, frozen_out + audit_out
    else:
        assert frozen.returncode == 0, frozen_out
        assert audit.returncode == 0, audit_out


@pytest.mark.parametrize(
    ("approved", "trust_bin"),
    [(False, False), (True, False), (True, True)],
    ids=["bin-changed", "bin-changed-approved", "trust-bin-control"],
)
def test_a_non_interactive_install_writes_no_changed_bin_without_trust_bin(
    tmp_path: Path, apm_binary_path: Path, approved: bool, trust_bin: bool
) -> None:
    """#6825 review (QL ruling A', OpenAPM req-sc-014): with stdout not a terminal a
    plugin's bin/ deploys only when this invocation passes ``--trust-bin``; a saved
    pin approves the rest of the plugin, never that opt-in. A deployed, approved
    plugin whose bin/ changed is kept exactly as deployed (never parked or removed)
    and one line names ``--trust-bin``, even after the new bytes are approved. The
    control: the same approved change with ``--trust-bin`` deploys the new bin/."""
    cwd, env, plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)
    (before,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    deployed = _native_tree(cwd)
    changed = b"#!/bin/sh\necho changed\n"
    (plugin / "bin" / "clawd-tool").write_bytes(changed)
    if approved:
        _apm(apm_binary_path, cwd, env, "install")  # refreshes apm_modules from the source
        approval = _apm(apm_binary_path, cwd, env, "approve", str(plugin))
        assert approval.returncode == 0, approval.stdout + approval.stderr

    run = _apm(apm_binary_path, cwd, env, "install", *(("--trust-bin",) if trust_bin else ()))

    output = " ".join((run.stdout + run.stderr).split())
    assert run.returncode == 0, output
    tools = {p: b for p, b in _native_tree(cwd).items() if p.endswith("bin/clawd-tool")}
    if trust_bin:
        assert list(tools.values()) == [changed], output
        return
    assert _native_tree(cwd) == deployed, output  # no bin/ byte written, nothing removed
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    assert row.get("native_plugin") == before["native_plugin"], row
    assert row.get("exec_status") == "deployed", row
    assert "--trust-bin" in output, output


@pytest.mark.parametrize("refusal", ["user-deny", "org-deny", "pin-revoked"])
def test_a_denied_or_revoked_plugin_with_a_changed_bin_parks_and_is_not_kept(
    tmp_path: Path, apm_binary_path: Path, refusal: str
) -> None:
    """#6825 review (QL, L1): only a consent refusal holds a deployed plugin whose bin/
    changed. A user deny, an org policy deny and a revoked pin win over the hold
    (req-sc-009: policy before consent): a non-interactive install parks the plugin."""
    cwd, env, plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)
    (plugin / "bin" / "clawd-tool").write_bytes(b"#!/bin/sh\necho changed\n")
    if refusal == "user-deny":
        denied = _apm(apm_binary_path, cwd, env, "deny", str(plugin))
        assert denied.returncode == 0, denied.stdout + denied.stderr
    elif refusal == "org-deny":
        policy = tmp_path / "org-policy.yml"
        policy.write_text(
            "name: org\nversion: '1.0'\nenforcement: block\nexecutables:\n  deny_all: true\n",
            encoding="ascii",
        )
        env = {**env, "APM_POLICY_SOURCE": str(policy)}
    else:
        # The yes saved the pin as personal consent ($APM_HOME/config.json); a project
        # grant lives in apm.yml. Revoke it wherever it is.
        config = Path(env["APM_HOME"]) / "config.json"
        personal = json.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
        manifest = load_yaml(cwd / "apm.yml")
        granted = [store.get("executables", {}).get("allow") for store in (personal, manifest)]
        assert any(granted), granted  # the pin being revoked
        for store in (personal, manifest):
            store.setdefault("executables", {})["allow"] = {}
        if config.is_file():
            config.write_text(json.dumps(personal), encoding="utf-8")
        dump_yaml(manifest, cwd / "apm.yml")

    run = _apm(apm_binary_path, cwd, env, "install")

    output = " ".join((run.stdout + run.stderr).split())
    assert "Kept the deployed copy" not in output, output
    assert "Parked native plugin" in output, output
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    assert row.get("exec_status") != "deployed", row


@pytest.mark.parametrize("denied", [True, False], ids=["org-mcp-deny", "no-deny-control"])
def test_a_frozen_replay_reaches_installs_verdict_under_an_org_mcp_deny(
    tmp_path: Path, apm_binary_path: Path, denied: bool
) -> None:
    """#6802 (#6940 review, plan_admission:178; QL: replay verdict == install verdict).
    Under ``enforcement: block`` an org ``mcp.deny`` on the server of a pinned whole
    plugin fails the install closed; ``--frozen`` reaches the same verdict (blocked by
    the org policy), never ``deployed`` and never a false stale decision. Control: with
    no deny the plugin deploys and ``--frozen`` replays its lock unchanged."""
    cwd, env, _plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path, mcp=True)
    policy = tmp_path / "org-policy.yml"
    deny = "mcp:\n  deny:\n    - tracker\n" if denied else ""
    policy.write_text("name: org\nversion: '1.0'\nenforcement: block\n" + deny, encoding="ascii")
    env = {**env, "APM_POLICY_SOURCE": str(policy)}
    lock = cwd / "apm.lock.yaml"
    before = lock.read_bytes()

    install = _apm(apm_binary_path, cwd, env, "install")
    frozen = _apm(apm_binary_path, cwd, env, "install", "--frozen")

    install_out = " ".join((install.stdout + install.stderr).split())
    frozen_out = " ".join((frozen.stdout + frozen.stderr).split())
    assert "no longer makes" not in frozen_out, frozen_out
    if denied:
        assert install.returncode != 0, install_out
        assert "blocked by org policy" in install_out.lower(), install_out
        assert frozen.returncode != 0, frozen_out
        assert "blocked by org policy" in frozen_out.lower(), frozen_out
        assert lock.read_bytes() == before
    else:
        assert install.returncode == 0, install_out
        assert frozen.returncode == 0, frozen_out
        (row,) = load_yaml(lock)["dependencies"]
        assert row.get("exec_status") == "deployed", row


@pytest.mark.parametrize(
    "refusal",
    ["hook-deny", "mcp-policy", None],
    ids=["deployed-hook-denied", "deployed-mcp-policy-blocked", "clean-control"],
)
def test_a_deny_on_the_deployed_copy_parks_a_changed_plugin_instead_of_holding_it(
    tmp_path: Path, apm_binary_path: Path, refusal: str | None
) -> None:
    """#6802 (#6825 review, admission:713; #6940 review, deployment_plan:197): a hold
    keeps the DEPLOYED copy enabled, so that copy must pass deny and org MCP policy
    too. The new source drops what the refusal matches (its hooks, or its MCP
    server) and changes bin/; the refusal matches nothing in the new source but does
    match the deployed copy, so a non-interactive install parks it. Control: with no
    refusal the deployed copy is held, exactly as deployed."""
    cwd, env, plugin, _text = _claude_bin_world_after_a_yes(
        tmp_path, apm_binary_path, mcp=refusal == "mcp-policy"
    )
    deployed = _native_tree(cwd)
    dropped = ".mcp.json" if refusal == "mcp-policy" else "hooks/hooks.json"
    assert any(p.endswith(dropped) for p in deployed), deployed
    if refusal == "mcp-policy":
        (plugin / ".mcp.json").unlink()
        policy = tmp_path / "org-policy.yml"
        policy.write_text(
            "name: org\nversion: '1.0'\nenforcement: block\nmcp:\n  deny:\n    - tracker\n",
            encoding="ascii",
        )
        env = {**env, "APM_POLICY_SOURCE": str(policy)}
    else:
        shutil.rmtree(plugin / "hooks")
    (plugin / "bin" / "clawd-tool").write_bytes(b"#!/bin/sh\necho changed\n")
    if refusal == "hook-deny":
        deny = _apm(apm_binary_path, cwd, env, "deny", str(plugin))
        assert deny.returncode == 0, deny.stdout + deny.stderr
        manifest = load_yaml(cwd / "apm.yml")
        entries = manifest["executables"]["deny"]
        assert entries, manifest
        manifest["executables"]["deny"] = {key: {"hooks": True} for key in entries}
        dump_yaml(manifest, cwd / "apm.yml")

    run = _apm(apm_binary_path, cwd, env, "install")

    output = " ".join((run.stdout + run.stderr).split())
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    if refusal:
        assert "Kept the deployed copy" not in output, output
        assert "Parked native plugin" in output, output
        assert row.get("exec_status") != "deployed", row
        assert not any(p.endswith(dropped) for p in _native_tree(cwd)), output
    else:
        assert run.returncode == 0, output
        assert _native_tree(cwd) == deployed, output
        assert row.get("exec_status") == "deployed", row


@pytest.mark.parametrize(
    "swapped", [True, False], ids=["changed-after-planning", "unchanged-control"]
)
def test_a_kept_plugin_whose_deployed_copy_changes_after_planning_is_refused_whole(
    tmp_path: Path, apm_engine_command: tuple[str, ...], swapped: bool
) -> None:
    """#6802 (#6825 review, admission:742; QL: refuse at write time). A non-interactive
    install keeps an approved, deployed plugin with bin/ only while keeping it stages
    nothing. If the deployed bin/ changes after planning, the write refuses: rc != 0,
    the message names the plugin and ``apm install --trust-bin``, and apm.yml, the
    lock and every deployed file stay byte for byte as before (nothing restaged, the
    rollback complete). Control: unchanged, the keep writes nothing and succeeds."""
    cwd, env, _plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_engine_command)
    (tool,) = [p for p in _native_tree(cwd) if p.endswith("bin/clawd-tool")]
    swapped_bytes = "#!/bin/sh\necho swapped\n"
    if swapped:
        env = _with_write_phase_swap(
            env,
            tmp_path,
            APM_TEST_SWAP_TARGET=str(cwd / tool),
            APM_TEST_SWAP_BYTES=swapped_bytes,
            APM_TEST_SWAP_PHASE="reconcile_native_plugins",
        )
    before = _project_files(cwd)

    run = subprocess.run(
        (*apm_engine_command, "install"),
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )

    output = " ".join((run.stdout + run.stderr).split())
    after = _project_files(cwd)
    if not swapped:
        assert run.returncode == 0, output
        assert after == before, output
        return
    assert run.returncode != 0, output
    assert "clawd" in output, output
    assert "apm install --trust-bin" in output, output
    assert after == {**before, tool: swapped_bytes.encode("ascii")}, output


def _project_files(cwd: Path) -> dict[str, bytes]:
    """Every project file but the module cache: manifest, lock and deployed roots."""
    return {
        path.relative_to(cwd).as_posix(): path.read_bytes()
        for path in sorted(cwd.rglob("*"))
        if path.is_file() and "apm_modules" not in path.relative_to(cwd).parts
    }


@pytest.mark.parametrize("trust_bin", [False, True], ids=["no-restore", "trust-bin-control"])
def test_a_non_interactive_install_restores_no_deployed_bin_without_trust_bin(
    tmp_path: Path, apm_binary_path: Path, trust_bin: bool
) -> None:
    """#6825 review Fgqo0 (QL, OpenAPM req-sc-014): an approved plugin whose deployed
    bin/ is missing is not restored by a non-interactive install without
    ``--trust-bin``: it parks and one line names ``--trust-bin``. The control: the
    same run with ``--trust-bin`` restores it."""
    cwd, env, _plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)
    (tool,) = [p for p in _native_tree(cwd) if p.endswith("bin/clawd-tool")]
    (cwd / tool).unlink()

    run = _apm(apm_binary_path, cwd, env, "install", *(("--trust-bin",) if trust_bin else ()))

    output = " ".join((run.stdout + run.stderr).split())
    assert run.returncode == 0, output
    assert (cwd / tool).exists() is trust_bin, output
    if not trust_bin:
        assert "--trust-bin" in output, output


def _claude_opencode_world_after_a_yes(
    tmp_path: Path, apm_binary_path: Path
) -> tuple[Path, dict[str, str], Path, Path, Path]:
    """A Claude plugin with bin/ and a skill, approved with a yes in a Claude plus
    OpenCode workspace: native for Claude, the skill loose under .agents/skills."""
    cwd, env, plugin = _claude_plugin_world(tmp_path, "project")
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["claude", "opencode"],
            "executables": {"allow": {}},
            "dependencies": {"apm": [str(plugin)]},
        },
        cwd / "apm.yml",
    )
    skill = plugin / "skills" / "clawd-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: clawd-skill\ndescription: v1\n---\n# v1\n", encoding="ascii")
    tool = plugin / "bin" / "clawd-tool"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho clawd\n", encoding="ascii")
    tool.chmod(0o755)
    first = _answering(apm_binary_path, ("install",), cwd, env, b"y\n", (_QUESTION,), _HOLD_S)
    assert first.code == 0, first.output.decode("utf-8", "replace")
    return cwd, env, plugin, skill, tool


def _loose_skills(cwd: Path) -> dict[Path, bytes]:
    loose = cwd / ".agents" / "skills"
    return {p: p.read_bytes() for p in sorted(loose.rglob("*")) if p.is_file()}


def test_a_held_plugin_with_loose_targets_writes_no_target(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6825 review FgqqS (QL): a held plugin deploys nothing for ANY target. In a
    Claude plus OpenCode workspace a non-interactive install of a deployed, approved
    plugin whose bin/ and skill changed rewrites no loose skill (.agents/skills, which
    OpenCode reads) and keeps its lock row; one line names ``--trust-bin``."""
    cwd, env, _plugin, skill, tool = _claude_opencode_world_after_a_yes(tmp_path, apm_binary_path)
    before = _loose_skills(cwd)
    assert before, sorted(cwd.rglob("*"))  # the first install wrote the loose skill
    (row_before,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    tool.write_text("#!/bin/sh\necho changed\n", encoding="ascii")
    skill.write_text("---\nname: clawd-skill\ndescription: v2\n---\n# v2\n", encoding="ascii")

    run = _apm(apm_binary_path, cwd, env, "install")

    output = " ".join((run.stdout + run.stderr).split())
    assert run.returncode == 0, output
    assert _loose_skills(cwd) == before, output
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    assert row == row_before, row
    assert "--trust-bin" in output, output


def test_a_held_plugin_narrowed_to_claude_keeps_its_loose_files(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6825 review FhrWO (QL): a held plugin keeps every prior file. A run that narrows
    the dependency to Claude while its bin/ changed (non-interactive, no --trust-bin)
    removes none of the loose files the previous install deployed for OpenCode."""
    cwd, env, plugin, _skill, tool = _claude_opencode_world_after_a_yes(tmp_path, apm_binary_path)
    before = _loose_skills(cwd)
    assert before, sorted(cwd.rglob("*"))
    manifest = load_yaml(cwd / "apm.yml")
    manifest["dependencies"] = {"apm": [{"path": str(plugin), "targets": ["claude"]}]}
    dump_yaml(manifest, cwd / "apm.yml")
    tool.write_text("#!/bin/sh\necho changed\n", encoding="ascii")

    run = _apm(apm_binary_path, cwd, env, "install")

    output = " ".join((run.stdout + run.stderr).split())
    assert run.returncode == 0, output
    assert _loose_skills(cwd) == before, output
    assert "--trust-bin" in output, output


def test_a_held_plugin_names_only_trust_bin_never_a_pending_approval(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6825 review FhrYq (QL): a held plugin's one remedy is ``--trust-bin``; the split
    gate's pending declaration for it is dropped, so the install never also reports
    it as parked pending approval."""
    cwd, env, plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)
    (plugin / "bin" / "clawd-tool").write_bytes(b"#!/bin/sh\necho changed\n")

    run = _apm(apm_binary_path, cwd, env, "install")

    output = " ".join((run.stdout + run.stderr).split())
    assert run.returncode == 0, output
    assert "Kept the deployed copy" in output, output
    assert "pending approval" not in output, output


def test_a_whole_plugin_with_only_root_commands_records_its_trust_decision(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6825 review FhrVr (QL): a whole Claude plugin whose only executable surface is
    root ``commands/`` has a native type the split scan does not see; its trust
    decision still reaches the lock row (``--frozen`` and ``audit --ci`` read it)."""
    cwd, env, plugin = _claude_plugin_world(tmp_path, "project")
    for path in sorted((plugin / "hooks").iterdir()):
        path.unlink()
    (plugin / "hooks").rmdir()
    (plugin / "commands").mkdir()
    (plugin / "commands" / "go.md").write_text("Run the build.\n", encoding="ascii")

    run = _apm(apm_binary_path, cwd, env, "install")

    output = " ".join((run.stdout + run.stderr).split())
    (row,) = load_yaml(cwd / "apm.lock.yaml")["dependencies"]
    assert row.get("exec_status") not in (None, "deployed"), (row, output)
    assert not (cwd / ".agents" / "plugins" / "clawd").exists(), output


def test_a_deployed_bin_differing_only_in_exec_bit_is_not_restaged_without_trust_bin(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6825 review FhrXl (QL, req-sc-014): a deployed copy that still matches the lock's
    portable fingerprint but differs from its source on this machine (an exec bit) is
    not re-staged by a non-interactive install without ``--trust-bin``: no bin/ file
    is written, and one line names ``--trust-bin``."""
    cwd, env, _plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)
    (tool,) = [p for p in _native_tree(cwd) if p.endswith("bin/clawd-tool")]
    (cwd / tool).chmod(0o600)

    run = _apm(apm_binary_path, cwd, env, "install")

    output = " ".join((run.stdout + run.stderr).split())
    assert run.returncode == 0, output
    deployed = cwd / tool
    assert not (deployed.exists() and deployed.stat().st_mode & 0o111), output
    assert "--trust-bin" in output, output


def _on_pty(binary: Path, args: tuple[str, ...], cwd: Path, env: dict[str, str]) -> _Run:
    """Run the CLI on a pseudo-terminal; any trust question is answered "n"."""
    controller, worker = pty.openpty()
    proc = subprocess.Popen(
        (str(binary), *args), cwd=cwd, env=env, stdin=worker, stdout=worker, stderr=worker
    )
    os.close(worker)
    output, answered = bytearray(), 0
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
        if output.count(_QUESTION) > answered:
            os.write(controller, b"n\n")
            answered += 1
        if not ready and proc.poll() is not None:
            break
    if proc.poll() is None:
        proc.kill()
    os.close(controller)
    return _Run(proc.wait(timeout=30), b"", bytes(output))


def test_an_approved_whole_claude_plugin_is_not_asked_again(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6825 review (QL): an interactive re-install of a whole plugin whose approved
    pin still matches its sealed bytes asks nothing and keeps it deployed."""
    cwd, env, _plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)
    before = (cwd / "apm.lock.yaml").read_bytes()

    run = _on_pty(apm_binary_path, ("install",), cwd, env)

    text = " ".join(_ANSI.sub(b"", run.output).decode("utf-8", "replace").split())
    assert run.code == 0, text
    assert _QUESTION.decode() not in text, text
    assert (cwd / "apm.lock.yaml").read_bytes() == before, text


@pytest.mark.parametrize("command", ["uninstall", "update"])
def test_an_invalid_targets_entry_refuses_with_installs_error_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """#6825 review (QL rule e): update and uninstall read the manifest's targets
    through install's one target owner, so an invalid entry refuses with install's
    actionable error (the bad value and the valid targets, including one apm.yml does
    not name) and changes nothing (I7)."""
    cwd, env, plugin, _text = _claude_bin_world_after_a_yes(tmp_path, apm_binary_path)
    manifest = cwd / "apm.yml"
    data = load_yaml(manifest)
    data["targets"] = ["claude", "not-a-harness"]
    dump_yaml(data, manifest)
    before = {p: p.read_bytes() for p in sorted(cwd.rglob("*")) if p.is_file()}
    args = ("uninstall", str(plugin)) if command == "uninstall" else ("update", "--yes")

    run = _apm(apm_binary_path, cwd, env, *args)

    output = " ".join((run.stdout + run.stderr).split())
    assert run.returncode != 0, output
    assert "not-a-harness" in output, output
    assert "copilot" in output, output  # install's valid-target list, not apm.yml's
    assert "Traceback" not in output, output
    assert {p: p.read_bytes() for p in sorted(cwd.rglob("*")) if p.is_file()} == before


class _Unattended(NamedTuple):
    asked: bool
    output: str


def _install_unattended(binary: Path, project: Path, env: dict[str, str]) -> _Unattended:
    """``apm install`` on a pseudo-terminal that never answers: (asked, output).

    A question is never answered: the run is killed as soon as one shows, so a
    run that would wait for a user fails fast instead of hanging.
    """
    controller, worker = pty.openpty()
    try:
        proc = subprocess.Popen(
            (str(binary), "install"),
            cwd=project,
            env=env,
            stdin=worker,
            stdout=worker,
            stderr=worker,
            close_fds=True,
        )
    finally:
        os.close(worker)
    output, deadline = bytearray(), time.monotonic() + 180
    try:
        while time.monotonic() < deadline and _QUESTION not in output:
            ready, _, _ = select.select([controller], [], [], 0.1)
            if ready:
                try:
                    chunk = os.read(controller, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
            elif proc.poll() is not None:
                break
    finally:
        if proc.poll() is None:
            proc.kill()
        os.close(controller)
        proc.wait(timeout=30)
    return _Unattended(_QUESTION in output, bytes(output).decode("utf-8", "replace"))


@pytest.mark.parametrize(
    "marker", ("GITHUB_ACTIONS", "TRAVIS", "JENKINS_URL", "BUILDKITE"), ids=str.lower
)
def test_a_ci_runner_without_ci_set_never_waits_for_a_trust_answer(
    tmp_path: Path, apm_binary_path: Path, marker: str
) -> None:
    """A CI runner that sets only its own marker (Jenkins, Buildkite, ...) attaches a
    terminal but has nobody to answer: the trust question is never asked, the hook
    parks and the run names ``apm approve`` (every marker of CI_ENV_MARKERS, not CI only)."""
    assert marker in CI_ENV_MARKERS
    project, env, _ = _world(tmp_path)
    env = {**env, marker: "https://ci.example/job/1" if marker == "JENKINS_URL" else "true"}

    run = _install_unattended(apm_binary_path, project, env)

    assert _QUESTION.decode("ascii") not in run.output, run.output
    assert _deployed_hook_commands(project) == [], run.output
    assert "apm approve" in run.output, run.output


@pytest.mark.parametrize(
    ("extra", "asks"),
    [({}, True), ({"APM_E2E_TESTS": "1"}, True)],
    ids=["no-marker-asks", "e2e-switch-alone-asks"],
)
def test_a_terminal_with_no_ci_marker_is_asked_the_trust_question(
    tmp_path: Path, apm_binary_path: Path, extra: dict[str, str], asks: bool
) -> None:
    """Controls: with no CI marker a terminal is asked, and the E2E switch alone (the
    harness) still asks, so only a CI marker suppresses the question."""
    project, env, _ = _world(tmp_path)
    env = {k: v for k, v in env.items() if k != "APM_E2E_TESTS"}

    run = _install_unattended(apm_binary_path, project, {**env, **extra})

    assert (_QUESTION.decode("ascii") in run.output) is asks, run.output
