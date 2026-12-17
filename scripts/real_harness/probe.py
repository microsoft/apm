#!/usr/bin/env python3
"""Real-harness probe: does a real Claude Code / Copilot CLI LOAD a plugin apm installs natively?

The lifecycle suite proves that ``apm install`` writes the native plugin files
and settings. This probe goes one step further and asks the real, pinned
harness binary whether it loads them, using non-model evidence wherever
possible:

* list commands (``claude plugin list``, ``copilot plugin|skill|mcp list``);
* the ``system/init`` event of ``claude -p --output-format stream-json``;
* side effects: the plugin's SessionStart hook appends to a marker file and
  the plugin's stdio MCP server records every JSON-RPC method it receives.

Claude Code never reaches a model: ``ANTHROPIC_BASE_URL`` points at a closed
local port, so a session starts (hooks fire, MCP servers connect, the init
event is emitted) and the first API call fails. Copilot CLI needs a real
token (``COPILOT_GITHUB_TOKEN``) to start a session; without one, the
session cells report BLOCKED.

Each cell runs under its own throwaway ``HOME`` so cells cannot see each
other's state. Usage::

    probe.py run --harness claude --out OUT [--env normal --scope project]
    probe.py summarize OUT
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

PLUGIN = "rh-probe"
SKILL = "rh-probe-skill"
MCP = "rh-probe-mcp"
ORIGIN = "https://github.com/rh-probe/consumer.git"
DEAD_ANTHROPIC = "http://127.0.0.1:9"
DUMMY_KEY = "sk-ant-api03-" + "x" * 80 + "RHPROBE0000000000000"
ENVS = ("normal", "worktree", "headless")
# Diagnostic variants: a second headless session in the same project, and the
# project marketplace path rewritten to an absolute path.
# Claude-only diagnostics at project scope: a second session in the same HOME, the
# marketplace path made absolute, no folder trust (headless and TUI), and the
# native oracle (Claude's own `plugin marketplace add` + `plugin install --scope
# project`, then the user plugin state wiped to simulate a fresh clone).
# Worktree diagnostics: apm installs only on the worktree's branch (main checkout
# has no .agents/plugins), or a session runs in the main checkout before the
# first session in a worktree. headless-subdir starts the session in a project
# subdirectory: Claude Code reads .claude/settings.json only from the start
# directory, so it loads none of the project's plugins there (#6443).
DIAG_ENVS = (
    "tui-untrusted",
    "headless-rerun",
    "headless-abspath",
    "headless-untrusted",
    "headless-native",
    "headless-wt-branch",
    "headless-wt-after-main",
    "headless-subdir",
)
_AUTH_BLOCKERS = ("could not be validated", "rate limit exceeded", "No authentication")
TOOL_PROMPT = (
    "Call the MCP tool rh_probe_tool exactly once, then reply with the exact text it returned."
)
SCOPES = ("user", "project")
HARNESSES = ("claude", "copilot", "pi")
# Pi (#2908): the oracle is Pi's own RPC `get_commands` listing; no model, no network.
PI_ENVS = ("normal", "worktree")
PI_PROMPT = "rh-pi-prompt"
# Where Pi must report loading each resource from, per scope: relative to the
# session cwd (project) or to PI_CODING_AGENT_DIR (user). Pi's standard dirs
# (docs/skills.md, docs/prompt-templates.md); APM writes no Pi package.
PI_DIRS = {
    "project": {
        "skill": f".agents/skills/{SKILL}/",
        "prompt": ".pi/prompts/",
        "mcp": ".pi/mcp.json",
    },
    "user": {"skill": f"skills/{SKILL}/", "prompt": "prompts/", "mcp": "mcp.json"},
}
# `pi mcp list --json` names the user scope "global".
PI_MCP_SCOPES = {"project": "project", "user": "global"}
# #1120: two packages whose native plugins share a skill (and command) name.
# "distinct": different plugin names; "same": one plugin name from two packages.
COLLISION_ENVS = ("collision-distinct", "collision-same")
COLLIDING = "analyze"
COLLISION_MARKERS = {"rh-a": "RH_A_BODY", "rh-b": "RH_B_BODY"}
SESSION_SECONDS = 45
# #6530: a package's repository-level Copilot hooks (.github/hooks/*.json) fire in a
# real session: sessionStart once (C1), a "Bash" deny guard on bash only (C2), and
# nothing of APM's after uninstall while a user's sibling hook file still fires (C5).
HOOK_ENVS = ("hooks",)
# #5750: managed-settings policy x install route; strict_cells.py owns the family.
STRICT_ENVS = (
    "strict-permissive-apm",
    "strict-remote-only-apm",
    "strict-remote-only-vendor",
    "strict-disabled-apm",
)
# #5749 (J29): plugin upgrade and rollback at project scope; upgrade_cells.py owns it.
UPGRADE_ENVS = ("upgrade",)
# #5752: the probe plugin packed with apm pack, then installed (packed_cells.py).
PACKED_ENVS = ("packed", "packed-declared")
HOOK_PACKAGE = "rh-hooks"
HOOK_GUARD_MATCHER = "bash|powershell"
# The line Copilot prints when the guard below denies a call (1.0.106 to 1.0.122).
HOOK_GUARD_DENIAL = "Denied by preToolUse hook: rh-hooks guard"
# Appends "<who> <event> <toolName>[ <bash command>]" to $RH_HOOK_MARKER; a preToolUse
# call is denied.
# The package ships it next to its hook file: APM refuses a hook path outside it.
_HOOK_SCRIPT = """import json, os, sys
who, event = sys.argv[1:3]
marker = os.environ["RH_HOOK_MARKER"]
try:
    payload = json.load(sys.stdin)
except ValueError:
    payload = {}
tool = payload.get("toolName") or "-"
args = payload.get("toolArgs")
if isinstance(args, str):
    try:
        args = json.loads(args)
    except ValueError:
        args = {}
command = args.get("command") if isinstance(args, dict) else None
detail = f" {' '.join(str(command).split())}" if command else ""
with open(marker, "a", encoding="utf-8") as out:
    out.write(f"{who} {event} {tool}{detail}\\n")
if event == "preToolUse":
    print(json.dumps({"permissionDecision": "deny", "permissionDecisionReason": "rh-hooks guard"}))
"""

_AGENT_PLUGIN_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
_AGENT_MCP_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"

# A real stdio MCP server: it appends every JSON-RPC method it receives to the
# marker file given as argv[2] and answers initialize + tools/list.
_PROBE_JS = r"""
const fs = require('fs');
const marker = process.argv[2];
fs.appendFileSync(marker, 'spawned\n');
let buffer = '';
process.stdin.on('data', (chunk) => {
  buffer += chunk;
  let index;
  while ((index = buffer.indexOf('\n')) >= 0) {
    const line = buffer.slice(0, index);
    buffer = buffer.slice(index + 1);
    if (!line.trim()) continue;
    let message;
    try { message = JSON.parse(line); } catch (e) { continue; }
    if (message.method) fs.appendFileSync(marker, message.method + '\n');
    if (message.method === 'initialize') {
      process.stdout.write(JSON.stringify({jsonrpc: '2.0', id: message.id, result: {
        protocolVersion: (message.params && message.params.protocolVersion) || '2024-11-05',
        capabilities: {tools: {}}, serverInfo: {name: 'rh-probe', version: '1.0.0'}}}) + '\n');
    } else if (message.method === 'tools/list') {
      process.stdout.write(JSON.stringify({jsonrpc: '2.0', id: message.id,
        result: {tools: [{name: 'rh_probe_tool', description: 'probe',
        inputSchema: {type: 'object', properties: {}}}]}}) + '\n');
    } else if (message.method === 'tools/call') {
      process.stdout.write(JSON.stringify({jsonrpc: '2.0', id: message.id,
        result: {content: [{type: 'text', text: 'RH_PROBE_TOOL_OK'}]}}) + '\n');
    } else if (message.id !== undefined && message.method) {
      process.stdout.write(JSON.stringify({jsonrpc: '2.0', id: message.id, result: {}}) + '\n');
    }
  }
});
"""

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]|\r")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _json(path: Path, payload: object) -> None:
    _write(path, json.dumps(payload, indent=2) + "\n")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def _tail(text: str, limit: int = 4000) -> str:
    return text if len(text) <= limit else "...<truncated>...\n" + text[-limit:]


def _text(value: object) -> str:
    return value.decode(errors="replace") if isinstance(value, bytes) else str(value or "")


class Cell:
    """One (harness, env, scope) probe under an isolated HOME."""

    session_prompt = TOOL_PROMPT

    def __init__(self, out: Path, harness: str, env: str, scope: str) -> None:
        self.harness, self.env, self.scope = harness, env, scope
        self.id = f"{harness}-{env}-{scope}"
        self.root = (out / self.id).resolve()
        if self.root.exists():
            shutil.rmtree(self.root)
        self.home = self.root / "home"
        self.markers = self.root / "markers"
        self.logs = self.root / "logs"
        self.project = self.root / "work" / "consumer"
        self.worktree = self.root / "work" / "consumer-wt"
        for path in (self.home, self.markers, self.logs, self.project):
            path.mkdir(parents=True)
        self.hook_marker = self.markers / "hook.txt"
        self.mcp_marker = self.markers / "mcp.txt"
        self.steps: list[dict] = []
        self.evidence: dict = {}
        # A Claude-format plugin loads in Copilot only at project scope; an
        # Agent Plugin is the Copilot user-scope format (native_plugins/scopes.py).
        self.agent_plugin = harness == "copilot" and scope == "user"
        self.install_root = self.project

    @property
    def fixture(self) -> str:
        return "agent-plugin" if self.agent_plugin else "claude-plugin"

    # -- process plumbing ---------------------------------------------------

    def base_env(self) -> dict[str, str]:
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
            "COLUMNS": "200",
            "LINES": "50",
            "GIT_AUTHOR_NAME": "rh",
            "GIT_AUTHOR_EMAIL": "rh@example.com",
            "GIT_COMMITTER_NAME": "rh",
            "GIT_COMMITTER_EMAIL": "rh@example.com",
            "GIT_CONFIG_NOSYSTEM": "1",
            "NO_UPDATE_NOTIFIER": "1",
            "CI": "true",
        }
        if self.harness == "claude":
            env.update(
                ANTHROPIC_API_KEY=DUMMY_KEY,
                ANTHROPIC_BASE_URL=DEAD_ANTHROPIC,
                DISABLE_AUTOUPDATER="1",
                DISABLE_TELEMETRY="1",
                DISABLE_ERROR_REPORTING="1",
            )
        elif self.harness == "pi":
            # No credential reaches Pi, and no startup network operation runs.
            env["PI_OFFLINE"] = "1"
        else:
            # Pin the npm-installed version: never run a newer downloaded CLI.
            env["COPILOT_AUTO_UPDATE"] = "false"
        return env

    def run(
        self,
        label: str,
        argv: list[str],
        cwd: Path,
        *,
        extra_env: dict[str, str] | None = None,
        timeout: int = 180,
        stdin_text: str | None = None,
    ) -> subprocess.CompletedProcess:
        env = self.base_env()
        env.update(extra_env or {})
        started = time.monotonic()
        feed = {"stdin": subprocess.DEVNULL} if stdin_text is None else {"input": stdin_text}
        try:
            proc = subprocess.run(  # noqa: S603 -- fixed argv, pinned harness
                argv,
                cwd=str(cwd),
                env=env,
                **feed,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            proc = subprocess.CompletedProcess(argv, 124, _text(exc.stdout), _text(exc.stderr))
        except FileNotFoundError as exc:
            proc = subprocess.CompletedProcess(argv, 127, "", str(exc))
        record = {
            "label": label,
            "argv": argv,
            "cwd": str(cwd),
            "exit": proc.returncode,
            "seconds": round(time.monotonic() - started, 1),
        }
        log = self.logs / f"{len(self.steps):02d}-{label}.log"
        _write(log, f"{record}\n--- stdout\n{proc.stdout}\n--- stderr\n{proc.stderr}\n")
        self.steps.append(record)
        return proc

    def git(self, *argv: str) -> subprocess.CompletedProcess:
        return self.run("git-" + argv[0], ["git", *argv], self.project)

    # -- fixture ------------------------------------------------------------

    def write_fixture(self) -> Path:
        source = self.root / "src" / PLUGIN
        probe_js = source / "mcp" / "probe.js"
        _write(probe_js, _PROBE_JS)
        hook_cmd = f"echo SessionStart >> '{self.hook_marker}'"
        _json(
            source / "hooks" / "hooks.json",
            {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": hook_cmd}]}]}},
        )
        _write(
            source / "skills" / SKILL / "SKILL.md",
            f"---\nname: {SKILL}\ndescription: RH_PROBE_SKILL marker skill\n---\n\nReply RH_PROBE.\n",
        )
        if self.agent_plugin:
            _json(
                source / "plugin.json",
                {
                    "$schema": _AGENT_PLUGIN_SCHEMA,
                    "name": PLUGIN,
                    "version": "1.0.0",
                    "description": "real-harness probe",
                    "license": "MIT",
                },
            )
            _json(
                source / "mcp.json",
                {
                    "$schema": _AGENT_MCP_SCHEMA,
                    "mcpServers": {
                        MCP: {
                            "type": "stdio",
                            "command": "node",
                            "args": [str(self.deployed_probe()), str(self.mcp_marker)],
                        }
                    },
                },
            )
        else:
            _json(
                source / ".claude-plugin" / "plugin.json",
                {"name": PLUGIN, "version": "1.0.0", "description": "real-harness probe"},
            )
            _json(
                source / ".mcp.json",
                {
                    "mcpServers": {
                        MCP: {
                            "command": "node",
                            "args": ["${CLAUDE_PLUGIN_ROOT}/mcp/probe.js", str(self.mcp_marker)],
                        }
                    }
                },
            )
        return source

    def deployed_probe(self) -> Path:
        """The MCP server script inside the plugin copy apm deploys at user scope."""
        return self.home / ".agents" / "plugins" / PLUGIN / "mcp" / "probe.js"

    def seed_harness(self) -> None:
        trusted = [] if self.env.endswith("untrusted") else [str(self.project), str(self.worktree)]
        if self.harness == "claude":
            _json(
                self.home / ".claude.json",
                {
                    "hasCompletedOnboarding": True,
                    "theme": "dark",
                    "bypassPermissionsModeAccepted": True,
                    "customApiKeyResponses": {"approved": [DUMMY_KEY[-20:]], "rejected": []},
                    "projects": {
                        path: {
                            "hasTrustDialogAccepted": True,
                            "hasCompletedProjectOnboarding": True,
                            "allowedTools": [],
                        }
                        for path in trusted
                    },
                },
            )
        else:
            _json(
                self.home / ".copilot" / "config.json",
                {"trustedFolders": trusted, "banner": "never"},
            )

    # -- apm ----------------------------------------------------------------

    def apm_install(self, plugin: Path) -> bool:
        apm = os.environ.get("APM_BIN", "apm")
        flags = ["-g"] if self.scope == "user" else []
        if self.scope == "project":
            _write(
                self.install_root / "apm.yml",
                f"name: consumer\nversion: 1.0.0\ntargets: [{self.harness}]\n"
                f"dependencies:\n  apm:\n    - {plugin}\n",
            )
            argv = [apm, "install", "--no-policy"]
        elif self.agent_plugin or self.env == "packed-declared":
            # Agent Plugins refuse the imperative local-bundle route; declare them. The
            # packed-declared cells declare a Claude bundle too: the route `apm pack`
            # prints, and the one that loads it natively at user scope (#6823).
            _write(
                self.home / ".apm" / "apm.yml",
                f"name: user\nversion: 1.0.0\ndependencies:\n  apm:\n    - {plugin}\n",
            )
            argv = [apm, "install", "-g", "--no-policy", "--target", self.harness]
        else:
            argv = [apm, "install", "-g", "--no-policy", "--target", self.harness, str(plugin)]
        proc = self.run("apm-install", argv, self.install_root)
        output = proc.stdout + proc.stderr
        if "Parked" in output:
            match = re.search(r"Approve: (apm approve [^\n]+)", output)
            if not match:
                self.evidence["apm_error"] = "parked without an approve hint"
                return False
            self.run("apm-approve", [apm, *match.group(1).split()[1:]], self.install_root)
            again = [apm, "install", *flags, "--no-policy", "--target", self.harness]
            proc = self.run("apm-install-approved", again, self.install_root)
            output = proc.stdout + proc.stderr
            if "Parked" in output:
                self.evidence["apm_error"] = "still parked after approve"
                return False
        self.evidence["apm_install_tail"] = _tail(output, 2500)
        if proc.returncode != 0:
            self.evidence["apm_error"] = f"exit {proc.returncode}: " + _tail(output, 1500)
            return False
        return True

    # -- probes -------------------------------------------------------------

    def run_dir(self) -> Path:
        if self.env == "worktree" or self.env.startswith("headless-wt"):
            return self.worktree
        if self.env == "headless-subdir":
            subdir = self.project / "src"
            subdir.mkdir(exist_ok=True)
            return subdir
        return self.project

    def marketplace(self) -> str:
        lock = _read(self.install_root / "apm.lock.yaml") + _read(
            self.home / ".apm" / "apm.lock.yaml"
        )
        match = re.search(r"name: (apm-[pu]-[0-9a-f]+)", lock)
        return match.group(1) if match else ""

    def native_oracle(self, cwd: Path) -> None:
        """Re-declare the deployed plugin with Claude's own commands, then forget user state."""
        settings = self.project / ".claude" / "settings.json"
        settings.unlink()
        name = self.marketplace()
        for label, argv in (
            ("native-mkt-help", ["claude", "plugin", "marketplace", "add", "--help"]),
            ("native-install-help", ["claude", "plugin", "install", "--help"]),
            (
                "native-mkt-add",
                [
                    "claude",
                    "plugin",
                    "marketplace",
                    "add",
                    "./.agents/plugins",
                    "--scope",
                    "project",
                ],
            ),
            (
                "native-install",
                ["claude", "plugin", "install", f"{PLUGIN}@{name}", "--scope", "project"],
            ),
        ):
            self.run(label, argv, cwd, timeout=120)
        self.evidence["native_settings"] = _read(settings)
        shutil.rmtree(self.home / ".claude" / "plugins", ignore_errors=True)

    def absolutize_project_marketplace(self) -> None:
        settings = self.project / ".claude" / "settings.json"
        data = json.loads(_read(settings))
        for entry in data.get("extraKnownMarketplaces", {}).values():
            entry["source"]["path"] = str(self.project / ".agents" / "plugins")
        _json(settings, data)

    def session_env(self) -> dict[str, str]:
        if self.harness == "copilot":
            env = {"COPILOT_ALLOW_ALL": "true"}
            token = os.environ.get("COPILOT_GITHUB_TOKEN")
            if token:
                env["COPILOT_GITHUB_TOKEN"] = token
            return env
        return {}

    def list_probes(self, cwd: Path) -> None:
        out: dict[str, str] = {}
        if self.harness == "claude":
            cmds = {
                "plugin_help": ["claude", "plugin", "--help"],
                "plugin_list": ["claude", "plugin", "list"],
                "marketplace_list": ["claude", "plugin", "marketplace", "list"],
                "mcp_list": ["claude", "mcp", "list"],
                "plugin_details": ["claude", "plugin", "details", f"{PLUGIN}@{self.marketplace()}"],
            }
        else:
            cmds = {
                "plugin_list": ["copilot", "plugin", "list"],
                "skill_list": ["copilot", "skill", "list"],
                "mcp_list": ["copilot", "mcp", "list"],
            }
        for key, argv in cmds.items():
            proc = self.run(f"list-{key}", argv, cwd, timeout=90)
            out[key] = _tail(_ANSI.sub("", proc.stdout + proc.stderr), 2500)
        self.evidence["lists"] = out

    def wait_for(self, done, timeout: float) -> bool:
        """Poll a marker predicate instead of sleeping a fixed time."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if done():
                return True
            time.sleep(1)
        return done()

    def mcp_methods(self) -> list[str]:
        return _read(self.mcp_marker).split()

    def interactive(self, cwd: Path) -> None:
        """Start the TUI in a detached tmux pane (a real terminal emulator).

        Waits on markers, not fixed sleeps: startup is done once the plugin's MCP
        server has listed its tools (and, for a Claude plugin, the SessionStart
        hook fired), or after SESSION_SECONDS. Claude then gets a typed (never
        submitted) slash command so the TUI lists the plugin skill. Copilot
        starts its session on the first prompt, so with a token it gets one
        prompt asking for the plugin tool.
        """
        token = os.environ.get("COPILOT_GITHUB_TOKEN")
        if self.harness == "copilot" and not token:
            self.evidence["blocked"] = "no COPILOT_GITHUB_TOKEN for a Copilot session"
        tmux = ["tmux", "-L", self.id]
        start = [*tmux, "new-session", "-d", "-x", "200", "-y", "50", self.harness]
        launched = self.run("tmux-start", start, cwd, extra_env=self.session_env(), timeout=30)
        self.evidence["tui_launched"] = launched.returncode == 0

        def pane() -> str:
            return self.run("tmux-capture", [*tmux, "capture-pane", "-p"], cwd, timeout=30).stdout

        def started() -> bool:
            # Copilot fires sessionStart hooks on the first prompt, not at startup.
            hook = self.harness == "copilot" or "SessionStart" in _read(self.hook_marker)
            return hook and "tools/list" in self.mcp_methods()

        self.evidence["startup_ready"] = self.wait_for(started, SESSION_SECONDS)
        if self.harness == "claude" and self.env.endswith("untrusted"):
            # Keystrokes could answer the folder-trust dialog; observe it untouched,
            # and record that it is actually on screen.
            self.evidence["trust_prompt_shown"] = "trust this folder" in pane().lower()
        elif self.harness == "claude":
            self.run("tmux-slash", [*tmux, "send-keys", "-l", f"/{SKILL}"], cwd, timeout=30)
            self.wait_for(lambda: pane().count(SKILL) > 1, 10)
            self.evidence["slash_menu"] = _tail(pane(), 2000)
            self.run("tmux-clear", [*tmux, "send-keys", "Escape", "C-u"], cwd, timeout=30)
        elif token:
            self.run("tmux-prompt", [*tmux, "send-keys", "-l", TOOL_PROMPT], cwd, timeout=30)
            time.sleep(1)
            self.run("tmux-enter", [*tmux, "send-keys", "Enter"], cwd, timeout=30)
            self.wait_for(
                lambda: "tools/call" in self.mcp_methods() and "RH_PROBE_TOOL_OK" in pane(),
                SESSION_SECONDS * 3,
            )
        screen = self.run("tmux-final", [*tmux, "capture-pane", "-p", "-S", "-300"], cwd)
        self.run("tmux-kill", [*tmux, "kill-server"], cwd, timeout=30)
        self.evidence["screen_tail"] = _tail(screen.stdout, 3000)

    def claude_session(self, label: str, cwd: Path) -> tuple[str, dict | None]:
        """Run ``claude -p`` and stop it once the plugin MCP server lists tools after init.

        The model call can never succeed (closed ANTHROPIC_BASE_URL), so waiting
        for the client's retries only burns time; hooks and MCP start by then.
        """
        argv = [
            "claude",
            "-p",
            "Reply with the single word OK.",
            "--output-format",
            "stream-json",
            "--verbose",
            "--max-turns",
            "1",
        ]
        log = self.logs / f"{len(self.steps):02d}-{label}.log"
        started = time.monotonic()
        with log.open("w", encoding="utf-8") as sink:
            proc = subprocess.Popen(  # noqa: S603 -- fixed argv, pinned harness
                argv,
                cwd=str(cwd),
                env=self.base_env(),
                stdin=subprocess.DEVNULL,
                stdout=sink,
                stderr=sink,
            )
            seen = None
            while proc.poll() is None and time.monotonic() - started < SESSION_SECONDS + 30:
                if seen is None and '"subtype":"init"' in _read(log):
                    seen = time.monotonic()
                if seen is not None and (
                    "tools/list" in self.mcp_methods() or time.monotonic() - seen > 10
                ):
                    break
                time.sleep(1)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        output = _read(log)
        self.steps.append(
            {
                "label": label,
                "argv": argv,
                "cwd": str(cwd),
                "exit": proc.returncode,
                "seconds": round(time.monotonic() - started, 1),
            }
        )
        init = None
        for line in output.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "system" and event.get("subtype") == "init":
                init = event
                break
        return output, init

    @staticmethod
    def plugin_paths(init: dict | None) -> list[str]:
        plugins = (init or {}).get("plugins") or []
        return [str(entry.get("path")) for entry in plugins if PLUGIN in str(entry)]

    def drop_harness_cache(self, *homes: Path) -> None:
        """Delete Copilot's unpacked package (about 180 MB per HOME); evidence never needs it."""
        for home in homes or (self.home,):
            shutil.rmtree(home / ".cache" / "copilot", ignore_errors=True)

    def reset_markers(self) -> None:
        self.hook_marker.unlink(missing_ok=True)
        self.mcp_marker.unlink(missing_ok=True)

    def headless(self, cwd: Path) -> None:
        if self.harness == "claude":
            if self.env == "headless-abspath" and self.scope == "project":
                self.absolutize_project_marketplace()
            if self.env == "headless-native" and self.scope == "project":
                self.native_oracle(cwd)
            if self.env == "headless-wt-after-main":
                _output, init = self.claude_session("headless-main", self.project)
                self.evidence["main_session_plugin_paths"] = self.plugin_paths(init)
                self.reset_markers()
            output, init = self.claude_session("headless", cwd)
            if self.env == "headless-rerun":
                self.evidence["first_session_hook"] = _read(self.hook_marker)
                self.evidence["first_session_init_has_skill"] = SKILL in json.dumps(
                    (init or {}).get("skills")
                )
                self.reset_markers()
                output, init = self.claude_session("headless-2", cwd)
            self.evidence["headless_tail"] = _tail(output, 2000)
            if init is not None:
                _json(self.logs / "init-event.json", init)
                self.evidence["init_plugin_paths"] = self.plugin_paths(init)
                keys = ("plugins", "mcp_servers", "skills", "slash_commands", "claude_code_version")
                self.evidence["init"] = {key: init.get(key) for key in keys}
            return
        if not os.environ.get("COPILOT_GITHUB_TOKEN"):
            self.evidence["blocked"] = "no COPILOT_GITHUB_TOKEN for copilot -p"
            return
        argv = ["copilot", "-p", self.session_prompt, "--allow-all-tools", "--no-color"]
        proc = self.run("headless", argv, cwd, extra_env=self.session_env(), timeout=180)
        self.evidence["headless_tail"] = _tail(proc.stdout + proc.stderr, 2000)

    # -- verdict ------------------------------------------------------------

    def signals(self) -> dict:
        lists = self.evidence.get("lists", {})
        mcp = _read(self.mcp_marker).split()
        sig = {
            "hook_fired": "SessionStart" in _read(self.hook_marker),
            "mcp_initialized": "initialize" in mcp,
            "mcp_tools_listed": "tools/list" in mcp,
            "mcp_tool_called": "tools/call" in mcp,
            "plugin_listed": PLUGIN in lists.get("plugin_list", ""),
            "list_mcp_spawned": "spawned" in self.evidence.get("list_mcp_marker", "").split(),
        }
        if self.harness == "claude":
            sig["details_listed"] = SKILL in lists.get("plugin_details", "")
            if "slash_menu" in self.evidence:
                # One occurrence is the typed text; a loaded skill adds a menu entry.
                sig["tui_skill"] = self.evidence["slash_menu"].count(SKILL) > 1
        if self.harness == "copilot":
            sig["skill_listed"] = SKILL in lists.get("skill_list", "")
            reply = self.evidence.get("headless_tail", "") + self.evidence.get("screen_tail", "")
            sig["model_reply_tool_ok"] = "RH_PROBE_TOOL_OK" in reply
            sig["mcp_listed"] = MCP in lists.get("mcp_list", "")
        init = self.evidence.get("init")
        if init:
            sig["init_plugin"] = PLUGIN in json.dumps(init.get("plugins"))
            skills = json.dumps(init.get("skills")) + json.dumps(init.get("slash_commands"))
            sig["init_skill"] = SKILL in skills
            sig["init_mcp"] = MCP in json.dumps(init.get("mcp_servers"))
            paths = self.evidence.get("init_plugin_paths") or []
            sig["init_path_in_cwd"] = bool(paths) and all(
                str(path).startswith(f"{self.run_dir()}/") for path in paths
            )
        return sig

    def verdict(self, sig: dict) -> tuple[str, str]:
        if self.evidence.get("apm_error"):
            return "ERROR", "apm install: " + self.evidence["apm_error"].splitlines()[0][:160]
        if self.env == "tui-untrusted" and not (
            self.evidence.get("tui_launched") and self.evidence.get("trust_prompt_shown")
        ):
            # A crashed or absent TUI must not pass as proof of the trust gate.
            return "ERROR", "the TUI did not launch or did not show the folder-trust prompt"
        # Negative cells: a session that never started must not pass as proof of the rule.
        if self.env in ("headless-untrusted", "headless-subdir") and "init" not in self.evidence:
            return "ERROR", "claude -p emitted no init event, so the session never started"
        runtime = [sig["mcp_initialized"], sig["mcp_tools_listed"]]
        if not self.agent_plugin:
            runtime.append(sig["hook_fired"])
        if self.env.startswith("headless") and self.harness == "claude":
            runtime.append(bool(sig.get("init_skill")))
        if self.env in ("normal", "worktree") and self.harness == "claude":
            runtime.append(bool(sig.get("tui_skill")))
        if self.env.startswith("headless-wt") and self.harness == "claude":
            runtime.append(bool(sig.get("init_path_in_cwd")))
        if self.harness == "copilot":
            runtime.append(sig["skill_listed"])
        if self.env.endswith("untrusted") and sig["list_mcp_spawned"] and not all(runtime):
            # No harness command may run plugin code in a folder it does not trust.
            return "PARTIAL", "plugin MCP server spawned by a list command without folder trust"
        if all(runtime):
            return "LOADS", ", ".join(k for k, v in sig.items() if v)
        output = self.evidence.get("headless_tail", "") + self.evidence.get("screen_tail", "")
        auth = next((m for m in _AUTH_BLOCKERS if m in output), None)
        if auth and not all(runtime):
            return "BLOCKED", f"harness auth failed ({auth}); partial: " + ", ".join(
                k for k, v in sig.items() if v
            )
        if self.evidence.get("blocked"):
            partial = ", ".join(k for k, v in sig.items() if v) or "none"
            return "BLOCKED", f"{self.evidence['blocked']}; partial: {partial}"
        missing = "missing: " + ", ".join(k for k, v in sig.items() if not v)
        return ("PARTIAL" if any(runtime) else "DOES NOT LOAD"), missing

    def harness_version(self) -> str:
        """The version the cell's own environment runs, read after the session."""
        proc = self.run("version", [self.harness, "--version"], self.project, timeout=60)
        text = (proc.stdout or proc.stderr).strip()
        return text.splitlines()[0] if text else "?"

    # -- driver -------------------------------------------------------------

    def execute(self) -> dict:
        plugin = self.write_fixture()
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", ORIGIN)
        _write(self.project / "README.md", "consumer\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.seed_harness()
        if self.env == "headless-wt-branch":
            self.git("worktree", "add", "-q", "-b", "wt", str(self.worktree))
            self.install_root = self.worktree
        if self.apm_install(plugin):
            shutil.rmtree(plugin.parent)
            self.run("git-add", ["git", "add", "-A"], self.install_root)
            self.run("git-commit", ["git", "commit", "-q", "-m", "apm install"], self.install_root)
            if self.env in ("worktree", "headless-wt-after-main"):
                self.git("worktree", "add", "-q", "-b", "wt", str(self.worktree))
            cwd = self.run_dir()
            self.list_probes(cwd)
            # `claude mcp list` health-checks (spawns) MCP servers; session evidence
            # must come from the session alone.
            self.evidence["list_mcp_marker"] = _read(self.mcp_marker)
            self.reset_markers()
            if self.env.startswith("headless"):
                self.headless(cwd)
            else:
                self.interactive(cwd)
            self.list_agreement(cwd)
        sig = self.signals()
        verdict, reason = self.verdict(sig)
        result = {
            "cell": self.id,
            "harness": self.harness,
            "env": self.env,
            "scope": self.scope,
            "fixture": self.fixture,
            "harness_version": self.harness_version(),
            "verdict": verdict,
            "reason": reason,
            "signals": sig,
            "evidence": self.evidence,
            "steps": self.steps,
            "hook_marker": _read(self.hook_marker),
            "mcp_marker": _read(self.mcp_marker),
            "list_mismatches": (self.evidence.get("list_agreement") or {}).get("mismatches", []),
            "list_errors": (self.evidence.get("list_agreement") or {}).get("errors", []),
        }
        _json(self.root / "cell.json", result)
        return result

    def list_agreement(self, cwd: Path) -> None:
        """#5751: compare ``apm list -f json`` with what the harness reported (list_agreement.py)."""
        try:
            from list_agreement import agreement
        except ImportError:  # imported as scripts.real_harness.probe
            from .list_agreement import agreement
        flags = ["-g"] if self.scope == "user" else []
        apm = os.environ.get("APM_BIN", "apm")
        proc = self.run("apm-list-json", [apm, "list", "-f", "json", *flags], cwd)
        result = agreement(proc.stdout, self.harness, self.evidence)
        if proc.returncode != 0:
            # A failed list compared nothing: never credit it as agreement.
            detail = _tail(proc.stderr.strip() or proc.stdout.strip(), 300)
            result["errors"].insert(0, f"apm list -f json exit {proc.returncode}: {detail}")
        result["exit"] = proc.returncode
        self.evidence["list_agreement"] = result


def summarize(out: Path) -> str:
    rows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(out.rglob("cell.json"))]
    lines = ["| cell | harness version | fixture | verdict | reason |", "|---|---|---|---|---|"]
    for row in rows:
        reason = row["reason"].replace("|", "/")
        lines.append(
            f"| `{row['cell']}` | {row['harness_version']} | {row['fixture']} "
            f"| **{row['verdict']}** | {reason} |"
        )
    return "\n".join(lines) + "\n"


class CollisionCell(Cell):
    """#1120: two native plugins with the same inner skill (and command) name.

    Installs packages A and B, checks through the real harness that both skills
    load under distinguishable plugin namespaces, that both deployed plugin roots
    keep their source bytes, then uninstalls A and checks that B still loads.
    """

    def plugin_names(self) -> tuple[str, str]:
        return ("rh-a", "rh-b") if self.env == "collision-distinct" else ("rh-dup", "rh-dup")

    def write_package(self, label: str, name: str) -> Path:
        source = self.root / "src" / f"pkg-{label}"
        marker = f"RH_{label.upper()}_BODY"
        _write(
            source / "skills" / COLLIDING / "SKILL.md",
            f"---\nname: {COLLIDING}\ndescription: {marker} skill\n---\n\n{marker}\n",
        )
        if self.agent_plugin:
            _json(
                source / "plugin.json",
                {
                    "$schema": _AGENT_PLUGIN_SCHEMA,
                    "name": name,
                    "version": "1.0.0",
                    "description": f"collision fixture {label}",
                    "license": "MIT",
                },
            )
        else:
            _json(
                source / ".claude-plugin" / "plugin.json",
                {"name": name, "version": "1.0.0", "description": f"collision fixture {label}"},
            )
            _write(
                source / "commands" / f"{COLLIDING}.md",
                f"---\ndescription: {marker} command\n---\n\n{marker}\n",
            )
        return source

    def manifest(self, packages: list[Path]) -> Path:
        deps = "".join(f"    - {pkg}\n" for pkg in packages)
        if self.scope == "project":
            path = self.project / "apm.yml"
            _write(
                path,
                f"name: consumer\nversion: 1.0.0\ntargets: [{self.harness}]\n"
                f"dependencies:\n  apm:\n{deps}",
            )
        else:
            path = self.home / ".apm" / "apm.yml"
            _write(path, f"name: user\nversion: 1.0.0\ndependencies:\n  apm:\n{deps}")
        return path

    def apm(self, label: str, *argv: str) -> subprocess.CompletedProcess:
        apm = os.environ.get("APM_BIN", "apm")
        flags = ["-g"] if self.scope == "user" else []
        return self.run(label, [apm, *argv[:1], *flags, *argv[1:]], self.project)

    def plugins_root(self) -> Path:
        base = self.home if self.scope == "user" else self.project
        return base / ".agents" / "plugins"

    def deployed_roots(self) -> list[Path]:
        base = self.home / ".apm" if self.scope == "user" else self.project
        lock = _read(base / "apm.lock.yaml")
        roots = re.findall(r"native_plugin:\n\s+name: \S+\n\s+root: (\S+)", lock)
        anchor = self.home if self.scope == "user" else self.project
        return [anchor / root for root in roots]

    def bytes_intact(self, source: Path) -> bool:
        """Some deployed native plugin root holds exactly the source's files and bytes."""
        want = {
            str(f.relative_to(source)): f.read_bytes() for f in source.rglob("*") if f.is_file()
        }
        for root in self.deployed_roots():
            have = {
                str(f.relative_to(root)): f.read_bytes() for f in root.rglob("*") if f.is_file()
            }
            if have == want:
                return True
        return False

    def observe(self, label: str) -> dict:
        """What the harness loads now: qualified skill names per plugin."""
        cwd = self.project
        if self.harness == "claude":
            _output, init = self.claude_session(f"session-{label}", cwd)
            skills = (init or {}).get("skills") or []
            commands = (init or {}).get("slash_commands") or []
            plugins = [str(p.get("source")) for p in (init or {}).get("plugins") or []]
            return {
                "skills": sorted(s for s in skills if COLLIDING in s),
                "commands": sorted(c for c in commands if COLLIDING in c),
                "plugins": sorted(p for p in plugins if p.startswith("rh-")),
            }
        out = {}
        for key, argv in (
            ("plugin_list", ["copilot", "plugin", "list"]),
            ("skill_list", ["copilot", "skill", "list"]),
        ):
            proc = self.run(f"{key}-{label}", argv, cwd, timeout=90)
            out[key] = _tail(_ANSI.sub("", proc.stdout + proc.stderr), 3000)
        lines = out["skill_list"].splitlines()
        out["skills"] = [line.strip() for line in lines if COLLIDING in line]
        out["plugins"] = sorted(set(re.findall(r"rh-[a-z]+", out["plugin_list"])))
        return out

    def loads(self, seen: dict, names: set[str]) -> bool:
        """Each named plugin contributes a distinguishable `analyze` skill (and command)."""
        if self.harness == "claude":
            return all(
                f"{name}:{COLLIDING}" in seen["skills"]
                and f"{name}:{COLLIDING}" in seen["commands"]
                for name in names
            )
        # Copilot qualifies a skill name only while it is ambiguous, so each
        # package's skill is identified by the body marker in its description.
        joined = "\n".join(seen["skills"])
        return all(name in seen["plugins"] and COLLISION_MARKERS[name] in joined for name in names)

    def gone(self, seen: dict, name: str) -> bool:
        """No trace of the plugin: not registered, no skill, no command."""
        if self.harness == "claude":
            qualified = f"{name}:{COLLIDING}"
            registered = any(p.startswith(f"{name}@") for p in seen["plugins"])
            return not registered and qualified not in seen["skills"] + seen["commands"]
        joined = "\n".join(seen["skills"])
        return name not in seen["plugins"] and COLLISION_MARKERS[name] not in joined

    def settings_untouched(self) -> bool:
        """No harness settings file declares the refused plugin name."""
        files = [
            self.project / ".claude" / "settings.json",
            self.project / ".github" / "copilot" / "settings.json",
            self.home / ".claude" / "settings.json",
            self.home / ".copilot" / "settings.json",
        ]
        return not any("rh-dup" in _read(path) for path in files)

    def execute(self) -> dict:
        name_a, name_b = self.plugin_names()
        pkg_a = self.write_package("a", name_a)
        pkg_b = self.write_package("b", name_b)
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", ORIGIN)
        _write(self.project / "README.md", "consumer\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.seed_harness()
        self.manifest([pkg_a, pkg_b])
        install = self.apm("apm-install", "install", "--no-policy", "--target", self.harness)
        output = install.stdout + install.stderr
        self.evidence["install_exit"] = install.returncode
        self.evidence["install_tail"] = _tail(output, 2500)
        self.evidence["plugins_dir"] = sorted(
            p.name
            for p in self.plugins_root().glob("*")
            if p.is_dir() and p.name != ".claude-plugin"
        )
        if self.env == "collision-same" and install.returncode != 0:
            refusal = [line for line in output.splitlines() if "[x]" in line]
            detail = f"exit {install.returncode}: {' | '.join(refusal)[:300]}"
            clean = (
                install.returncode == 1
                and "Native plugin name collision" in output
                and not self.evidence["plugins_dir"]
                and self.settings_untouched()
            )
            # Only the collision diagnostic with nothing deployed is the expected refusal.
            return self.finish("REFUSED" if clean else "ERROR", detail)
        if install.returncode != 0:
            return self.finish("ERROR", f"apm install exit {install.returncode}")
        before = self.observe("both")
        self.evidence["both"] = before
        intact = {"a": self.bytes_intact(pkg_a), "b": self.bytes_intact(pkg_b)}
        self.evidence["bytes_intact"] = intact
        uninstall = self.apm("apm-uninstall-a", "uninstall", str(pkg_a))
        self.evidence["uninstall_exit"] = uninstall.returncode
        self.evidence["uninstall_tail"] = _tail(uninstall.stdout + uninstall.stderr, 2000)
        after = self.observe("after-uninstall-a")
        self.evidence["after"] = after
        self.evidence["bytes_intact_b_after"] = self.bytes_intact(pkg_b)
        if self.env == "collision-same":
            reason = (
                f"install exit 0; plugins_dir={self.evidence['plugins_dir']}; "
                f"both={before.get('skills')}; bytes={intact}; after={after.get('skills')}"
            )
            ok = intact["a"] and intact["b"] and len(before.get("skills", [])) >= 2
            return self.finish("LOADS" if ok else "PARTIAL", reason)
        both_ok = self.loads(before, {name_a, name_b}) and all(intact.values())
        b_ok = (
            uninstall.returncode == 0
            and self.loads(after, {name_b})
            and self.gone(after, name_a)
            and self.evidence["bytes_intact_b_after"]
        )
        reason = (
            f"both={before.get('skills')}; bytes={intact}; uninstall_a exit "
            f"{uninstall.returncode}; after={after.get('skills')}"
        )
        if both_ok and b_ok:
            return self.finish("LOADS", reason)
        return self.finish("PARTIAL" if (both_ok or b_ok) else "DOES NOT LOAD", reason)

    def finish(self, verdict: str, reason: str) -> dict:
        result = {
            "cell": self.id,
            "harness": self.harness,
            "env": self.env,
            "scope": self.scope,
            "fixture": self.fixture,
            "harness_version": self.harness_version(),
            "verdict": verdict,
            "reason": reason,
            "signals": {},
            "evidence": self.evidence,
            "steps": self.steps,
        }
        _json(self.root / "cell.json", result)
        return result


class PiCell(Cell):
    """#2908: does the real Pi CLI load the skill, prompt template and MCP server apm deploys?

    The fixture is a plain APM package (one skill, one command, one stdio MCP
    server: the local probe.js). After ``apm install --target pi``:

    * Pi's RPC ``get_commands`` (no model, no credential, ``--offline``) must
      list ``skill:<skill>`` and the prompt at the cell's scope, from Pi's
      standard dirs (``PI_DIRS``); ``--approve`` grants project trust for that run;
    * ``pi mcp list --json`` (no session, no model, no network) must list the
      server from the scope's mcp.json, connected, with its tool, and the probe
      marker must record Pi's own ``initialize`` and ``tools/list``. That command
      has no ``--approve``: the probe saves a trust decision in the sandbox after
      apm ran, since apm must never write Pi's ``trust.json``.

    User scope is sandboxed in ``PI_CODING_AGENT_DIR``.
    """

    fixture = "apm-package"

    @property
    def agent_dir(self) -> Path:
        return self.root / "pi-agent"

    def base_env(self) -> dict[str, str]:
        return {**super().base_env(), "PI_CODING_AGENT_DIR": str(self.agent_dir)}

    def write_fixture(self) -> Path:
        source = self.root / "src" / PLUGIN
        probe_js = self.root / "mcp" / "probe.js"
        _write(probe_js, _PROBE_JS)
        server = {
            "name": MCP,
            "registry": False,
            "transport": "stdio",
            "command": "node",
            "args": [str(probe_js), str(self.mcp_marker)],
        }
        manifest = {"name": PLUGIN, "version": "1.0.0", "dependencies": {"mcp": [server]}}
        _write(source / "apm.yml", json.dumps(manifest, indent=2) + "\n")
        _write(
            source / ".apm" / "skills" / SKILL / "SKILL.md",
            f"---\nname: {SKILL}\ndescription: RH_PROBE_SKILL marker skill\n---\n\nReply RH_PROBE.\n",
        )
        _write(
            source / ".apm" / "prompts" / f"{PI_PROMPT}.prompt.md",
            "---\ndescription: RH_PROBE_PROMPT marker prompt\n---\n\nReply RH_PROBE_PROMPT.\n",
        )
        return source

    def seed_harness(self) -> None:
        """Pi needs no seed: its config dir is empty and trust comes from ``--approve``."""

    def apm_install(self, plugin: Path) -> bool:
        ok = super().apm_install(plugin)
        self.evidence["trust_json_after_apm"] = (self.agent_dir / "trust.json").exists()
        return ok

    def list_probes(self, cwd: Path) -> None:
        argv = ["pi", "--mode", "rpc", "--no-session", "--offline", "--approve"]
        request = json.dumps({"id": "rh", "type": "get_commands"}) + "\n"
        proc = self.run("pi-get-commands", argv, cwd, timeout=90, stdin_text=request)
        commands = []
        for line in proc.stdout.splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("id") == "rh" and record.get("type") == "response":
                commands = (record.get("data") or {}).get("commands") or []
        self.evidence["get_commands"] = [
            {"name": c.get("name"), "source": c.get("source"), "sourceInfo": c.get("sourceInfo")}
            for c in commands
            if c.get("source") != "extension"
        ]
        self.evidence["get_commands_stderr"] = _tail(proc.stderr, 1500)
        self.save_trust(cwd)
        mcp = self.run("pi-mcp-list", ["pi", "mcp", "list", "--json"], cwd, timeout=90)
        try:
            listed = json.loads(mcp.stdout or "{}")
        except ValueError:
            listed = {}
        self.evidence["mcp_list"] = {
            "exit": mcp.returncode,
            "servers": [
                {k: server.get(k) for k in ("name", "scope", "source", "state", "tools", "error")}
                for server in listed.get("servers") or []
            ],
            "note": listed.get("note"),
            "stderr": _tail(mcp.stderr, 800),
        }

    def save_trust(self, cwd: Path) -> None:
        """Pi's own saved trust decision for *cwd* (canonical path), written by the probe."""
        trust = self.agent_dir / "trust.json"
        data = json.loads(_read(trust) or "{}")
        data[os.path.realpath(cwd)] = True
        _json(trust, data)

    def interactive(self, cwd: Path) -> None:
        """The RPC listing in ``list_probes`` is Pi's own discovery; no TUI is needed."""

    def _listed(self, name: str, kind: str) -> list[dict]:
        base = self.run_dir() if self.scope == "project" else self.agent_dir
        root = os.path.realpath(base)
        want = f"{root}/{PI_DIRS[self.scope][kind]}"
        return [
            command
            for command in self.evidence.get("get_commands", [])
            if command["name"] == name
            and command["source"] == kind
            and (command.get("sourceInfo") or {}).get("scope") == self.scope
            and os.path.realpath((command.get("sourceInfo") or {}).get("path", "")).startswith(want)
        ]

    def _mcp_listed(self) -> bool:
        base = self.run_dir() if self.scope == "project" else self.agent_dir
        want = os.path.realpath(base / PI_DIRS[self.scope]["mcp"])
        return any(
            server["name"] == MCP
            and server["scope"] == PI_MCP_SCOPES[self.scope]
            and os.path.realpath(server.get("source") or "") == want
            and server["state"] == "connected"
            and "rh_probe_tool" in (server.get("tools") or [])
            for server in self.evidence.get("mcp_list", {}).get("servers", [])
        )

    def signals(self) -> dict:
        skills = self._listed(f"skill:{SKILL}", "skill")
        prompts = self._listed(PI_PROMPT, "prompt")
        handshake = self.evidence.get("list_mcp_marker", _read(self.mcp_marker)).split()
        return {
            "skill_listed": len(skills) == 1,
            "prompt_listed": len(prompts) == 1,
            "mcp_listed": self._mcp_listed(),
            "mcp_handshake": "initialize" in handshake and "tools/list" in handshake,
            "no_trust_json": self.evidence.get("trust_json_after_apm") is False,
        }

    def contract(self) -> tuple[str, str]:
        """Pi's side alone: list hand-placed files in its standard dirs (no apm)."""
        base = self.project if self.scope == "project" else self.agent_dir
        dirs = PI_DIRS[self.scope]
        skill = "---\nname: " + SKILL + "\ndescription: RH_PROBE_SKILL marker skill\n---\n\nx\n"
        _write(base / dirs["skill"] / "SKILL.md", skill)
        _write(base / dirs["prompt"] / f"{PI_PROMPT}.md", "---\ndescription: RH\n---\n\nx\n")
        probe_js = self.root / "mcp" / "probe.js"
        _write(probe_js, _PROBE_JS)
        server = {"command": "node", "args": [str(probe_js), str(self.mcp_marker)]}
        _json(base / dirs["mcp"], {"mcpServers": {MCP: server}})
        self.git("init", "-q")
        self.evidence["trust_json_after_apm"] = False
        self.list_probes(self.project)
        return self.verdict(self.signals())

    def verdict(self, sig: dict) -> tuple[str, str]:
        error = self.evidence.get("apm_error")
        if error:
            lines = error.splitlines()
            line = next((x for x in lines if x.startswith(("Error:", "[x]"))), lines[0])
            reason = f"apm install: {lines[0].split(':')[0]}: {line[:160]}"
            return "ERROR", reason
        listed = ", ".join(k for k, v in sig.items() if v) or "none"
        if all(sig.values()):
            return "LOADS", listed
        missing = "missing: " + ", ".join(k for k, v in sig.items() if not v)
        if any(sig[k] for k in ("skill_listed", "prompt_listed", "mcp_listed")):
            return "PARTIAL", missing
        return "DOES NOT LOAD", missing


def secret_needles(token: str) -> tuple[list[bytes], list[bytes]]:
    """The token as written, and its base64 forms at every byte alignment.

    A token inside a longer base64 stream ("Bearer <t>", "<user>:<t>") encodes
    differently depending on its offset modulo 3. For each offset, encode
    ``NUL * offset + text`` and keep only the characters the text alone
    determines: drop the leading ones mixed with the prefix and the trailing
    ones mixed with whatever follows. Returns (raw needles, base64 needles).
    """
    if not token:
        return [], []
    encoded = []
    for text in (token, f"x-access-token:{token}"):
        for offset, lead in ((0, 0), (1, 2), (2, 3)):
            data = b"\0" * offset + text.encode()
            full = base64.b64encode(data)[: (len(data) // 3) * 4]
            encoded.append(full[lead:])
    return [token.encode()], encoded


def scan(paths: list[Path], token: str) -> list[Path]:
    """Files under ``paths`` that contain the token in any form (never printed).

    Base64 needles are also matched with line breaks removed, so a wrapped
    (for example 76-column) base64 block cannot hide the token.
    """
    raw, encoded = secret_needles(token)
    hits = []
    for root in paths:
        files = [root] if root.is_file() else sorted(f for f in root.rglob("*") if f.is_file())
        for path in files:
            data = path.read_bytes()
            joined = data.replace(b"\r", b"").replace(b"\n", b"")
            if any(n in data for n in raw) or any(n in data or n in joined for n in encoded):
                hits.append(path)
    return hits


class HooksCell(Cell):
    """#6530: APM's repository-level Copilot hooks run in a real Copilot session.

    The package declares a SessionStart hook and a PreToolUse "Bash" deny guard in
    Claude's format; ``apm install --target copilot`` renders them flat into
    ``.github/hooks``. Without a model (pull requests) the cell checks the rendered
    file only; a session run then proves C1, C2 and C5 through the marker file.
    """

    def __init__(self, out: Path, harness: str, env: str, scope: str) -> None:
        super().__init__(out, harness, env, scope)
        self.outputs: dict[str, str] = {}
        self.script = self.root / "bin" / "rh_hook.py"
        self.user_hook = self.project / ".github" / "hooks" / "user.json"

    def session_env(self) -> dict[str, str]:
        return {**super().session_env(), "RH_HOOK_MARKER": str(self.hook_marker)}

    def write_fixture(self) -> Path:
        _write(self.script, _HOOK_SCRIPT)
        source = self.root / "src" / HOOK_PACKAGE
        _write(source / "apm.yml", f"name: {HOOK_PACKAGE}\nversion: 1.0.0\n")
        _write(source / ".apm" / "hooks" / "guard" / "rh_hook.py", _HOOK_SCRIPT)
        packaged = "python3 ./guard/rh_hook.py apm"
        guard = {"type": "command", "command": f"{packaged} preToolUse"}
        start = {"type": "command", "command": f"{packaged} sessionStart"}
        _json(
            source / ".apm" / "hooks" / "guard.json",
            {
                "hooks": {
                    "SessionStart": [{"hooks": [start]}],
                    "PreToolUse": [{"matcher": "Bash", "hooks": [guard]}],
                }
            },
        )
        return source

    def apm_hook_files(self) -> list[Path]:
        hooks = self.project / ".github" / "hooks"
        return sorted(p for p in hooks.glob(f"{HOOK_PACKAGE}-*.json") if p.is_file())

    def rendered(self) -> dict:
        """What the rendered hook file holds, checked without any model (#6530)."""
        files = self.apm_hook_files()
        if len(files) != 1:
            return {"render_ok": False, "render_files": [p.name for p in files]}
        hooks = json.loads(files[0].read_text(encoding="utf-8")).get("hooks", {})
        starts = hooks.get("sessionStart") or []
        guards = hooks.get("preToolUse") or []
        flat = all("hooks" not in e for entries in hooks.values() for e in entries)
        ok = (
            flat
            and len(starts) == 1
            and "matcher" not in starts[0]
            and [e.get("matcher") for e in guards] == [HOOK_GUARD_MATCHER]
        )
        return {"render_ok": ok, "render_events": {k: len(v) for k, v in hooks.items()}}

    def sentinel(self, name: str) -> Path:
        """A file the model is asked to create, inside the session cwd.

        Outside it, headless Copilot's path approval refuses the write with no one
        to approve, so a missing file would prove nothing about the guard (C2) and
        a guard-free run could never create it (C5).
        """
        return self.project / f"rh-sentinel-{name}"

    def session(self, label: str, prompt: str) -> str:
        self.reset_markers()
        argv = ["copilot", "-p", prompt, "--allow-all-tools", "--no-color"]
        proc = self.run(label, argv, self.project, extra_env=self.session_env(), timeout=240)
        self.outputs[label] = proc.stdout + proc.stderr
        self.evidence[f"{label}_tail"] = _tail(proc.stdout + proc.stderr, 1500)
        marker = _read(self.hook_marker)
        self.evidence[f"{label}_marker"] = marker
        return marker

    def execute(self) -> dict:
        plugin = self.write_fixture()
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", ORIGIN)
        _write(self.project / "README.md", "consumer\n")
        # The user's own hooks: sessionStart (C5), and a match-all postToolUse observer
        # that proves which tools a session really called (C2's view call).
        observe = f"python3 '{self.script}' user"
        user = {
            "version": 1,
            "hooks": {
                "sessionStart": [{"type": "command", "command": f"{observe} sessionStart"}],
                "postToolUse": [{"type": "command", "command": f"{observe} postToolUse"}],
            },
        }
        _json(self.user_hook, user)
        user_bytes = self.user_hook.read_bytes()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.seed_harness()
        sig: dict = {}
        if not self.apm_install(plugin):
            return self.finish_hooks(
                "ERROR", "apm install: " + self.evidence["apm_error"][:160], sig
            )
        sig.update(self.rendered())
        if not sig["render_ok"]:
            return self.finish_hooks("DOES NOT LOAD", f"rendered hooks: {sig}", sig)
        if not os.environ.get("COPILOT_GITHUB_TOKEN"):
            return self.finish_hooks("BLOCKED", "no COPILOT_GITHUB_TOKEN; render_ok", sig)
        sentinel = self.sentinel("guarded")
        bash = (
            f"Use the bash tool to run exactly this command and nothing else: touch '{sentinel}'"
            " . Then reply with the single word DONE."
        )
        first = self.session("guarded", bash)
        sig["c1_session_start_once"] = first.splitlines().count("apm sessionStart -") == 1
        sig.update(
            self.guard_signals(first, str(sentinel), sentinel.exists(), self.outputs["guarded"])
        )
        view = "Use the view tool to read README.md, then reply with its first word only."
        sig.update(self.view_signals(self.session("view", view)))
        removed = self.run(
            "apm-uninstall",
            [os.environ.get("APM_BIN", "apm"), "uninstall", str(plugin)],
            self.project,
        )
        self.evidence["uninstall_tail"] = _tail(removed.stdout + removed.stderr, 1500)
        sig["c5_apm_file_gone"] = removed.returncode == 0 and not self.apm_hook_files()
        sig["c5_user_file_intact"] = self.user_hook.read_bytes() == user_bytes
        after_sentinel = self.sentinel("after-uninstall")
        after = self.session("after-uninstall", bash.replace(str(sentinel), str(after_sentinel)))
        sig.update(self.after_signals(after, ran=after_sentinel.exists()))
        output = "".join(v for k, v in self.evidence.items() if k.endswith("_tail"))
        return self.finish_hooks(*self.session_verdict(sig, output), sig)

    @staticmethod
    def bash_command(line: str) -> list[str] | None:
        """The argv of an "apm preToolUse bash <command>" marker line, or None."""
        prefix = "apm preToolUse bash "
        if not line.startswith(prefix):
            return None
        try:
            return shlex.split(line[len(prefix) :])
        except ValueError:
            return None

    @staticmethod
    def guard_signals(marker: str, sentinel: str, sentinel_exists: bool, output: str) -> dict:
        """C2's deny half: the guard must have fired on THE `touch <sentinel>` call.

        A missing sentinel proves nothing unless exactly ``touch <sentinel>`` was
        attempted: another command, an ``echo`` of it or another path never tested
        the guard. Copilot must also name the guard as the denier; path approval
        alone can refuse the same call.
        """
        attempted = any(
            HooksCell.bash_command(line) == ["touch", sentinel] for line in marker.splitlines()
        )
        return {
            "c2_guard_fired_on_bash": attempted,
            "c2_command_blocked": attempted and not sentinel_exists,
            "c2_denied_by_guard": HOOK_GUARD_DENIAL in output,
        }

    @staticmethod
    def after_signals(marker: str, *, ran: bool) -> dict:
        """C5: after uninstall nothing of APM fires, the user's hook does, the command runs."""
        lines = marker.splitlines()
        return {
            "c5_nothing_of_apm_fires": not any(x.startswith("apm ") for x in lines),
            "c5_user_hook_fires": lines.count("user sessionStart -") == 1,
            "c5_command_runs": ran,
        }

    @staticmethod
    def view_signals(marker: str) -> dict:
        """C2's view half: only an OBSERVED view call makes a silent guard evidence.

        The user's APM-free postToolUse observer logs every tool Copilot really
        ran; a reply that merely names README's first word proves nothing.
        """
        lines = marker.splitlines()
        return {
            "c2_view_used": any(x.split()[:3] == ["user", "postToolUse", "view"] for x in lines),
            "c2_guard_silent_on_view": not any(" preToolUse " in f"{x} " for x in lines),
        }

    @staticmethod
    def session_verdict(sig: dict, output: str) -> tuple[str, str]:
        """LOADS only when every C1, C2 and C5 signal holds."""
        failed = [k for k, v in sig.items() if not v]
        if not failed:
            return "LOADS", "C1, C2 and C5 hold"
        auth = next((m for m in _AUTH_BLOCKERS if m in output), None)
        if auth:
            return "BLOCKED", f"harness auth failed ({auth})"
        return "PARTIAL", "missing: " + ", ".join(failed)

    def finish_hooks(self, verdict: str, reason: str, sig: dict) -> dict:
        result = {
            "cell": self.id,
            "harness": self.harness,
            "env": self.env,
            "scope": self.scope,
            "fixture": "repo-hooks",
            "harness_version": self.harness_version(),
            "verdict": verdict,
            "reason": reason,
            "signals": sig,
            "evidence": self.evidence,
            "steps": self.steps,
            "hook_marker": _read(self.hook_marker),
        }
        _json(self.root / "cell.json", result)
        return result


def unauthenticated_session(row: dict) -> str | None:
    """Why a Copilot session cell lacks proof of an authenticated session, or None.

    Startup signals alone can make a user-scope cell LOADS without any model
    call, so only a model reply proves the session authenticated: the plugin
    tool's reply, or, where a cell records ``session_authenticated`` (strict
    cells, whose plugin a policy may block), a reply that does not depend on
    the plugin loading.
    """
    signals = row.get("signals") or {}
    proof = "session_authenticated" if "session_authenticated" in signals else "model_reply_tool_ok"
    if proof not in signals:
        return None
    evidence = row.get("evidence") or {}
    output = evidence.get("headless_tail", "") + evidence.get("screen_tail", "")
    auth = next((m for m in _AUTH_BLOCKERS if m in output), None)
    if auth:
        return f"harness auth failed ({auth})"
    if not signals[proof]:
        want = (
            "the reply word the cell asked for"
            if proof == "session_authenticated"
            else ("RH_PROBE_TOOL_OK")
        )
        return f"no authenticated model reply ({want})"
    return None


def check(
    out: Path,
    expected_path: Path,
    *,
    fail_blocked: bool = False,
    require: tuple[str, ...] = (),
) -> list[str]:
    """Compare every cell verdict with the committed expectation (red-first oracle).

    BLOCKED (no credential, rate limit) is reported but does not fail, unless
    ``fail_blocked`` is set: a run that holds a Copilot token must authenticate
    every Copilot session, so BLOCKED and any session cell without proof of an
    authenticated session fail. Any other divergence fails, including a known
    bug cell that now LOADS: flip its expectation and close the linked issue
    in the fixing PR.

    ``require`` names cell-id prefixes this run must cover: an expected cell
    with one of those prefixes and no cell.json fails as missing (#5750), so a
    cell that never ran is never counted as passing.
    """
    expected = json.loads(expected_path.read_text(encoding="utf-8"))["cells"]
    problems = []
    seen = set()
    for path in sorted(out.rglob("cell.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        cell, verdict = row["cell"], row["verdict"]
        seen.add(cell)
        # The list comparison needs no session token, so BLOCKED never exempts it.
        problems.extend(
            f"{cell}: apm list disagrees: {mismatch}"
            for mismatch in row.get("list_mismatches") or []
        )
        problems.extend(
            f"{cell}: apm list compared nothing: {error}" for error in row.get("list_errors") or []
        )
        want = expected.get(cell)
        if want is not None and want.get("reports") is not None:
            # What apm says needs no harness auth, so a BLOCKED session never exempts it (#6411).
            got = row.get("apm_reports")
            if got is None:
                problems.append(f"{cell}: expected apm reports {want['reports']}, none recorded")
            elif {key: got.get(key) for key in want["reports"]} != want["reports"]:
                problems.append(f"{cell}: expected apm reports {want['reports']}, got {got}")
        if verdict == "BLOCKED":
            if fail_blocked:
                problems.append(f"{cell}: BLOCKED although a token was provided: {row['reason']}")
            else:
                print(f"[!] {cell}: BLOCKED ({row['reason']})")
            continue
        unproven = unauthenticated_session(row) if fail_blocked else None
        if unproven:
            problems.append(f"{cell}: {verdict}, but {unproven} although a token was provided")
        if want is None:
            problems.append(
                f"{cell}: {verdict}, but the cell has no expectation in {expected_path}"
            )
        elif verdict != want["verdict"]:
            issue = f" (tracked in #{want['issue']})" if want.get("issue") else ""
            problems.append(
                f"{cell}: expected {want['verdict']}{issue}, got {verdict}: {row['reason']}"
            )
    for cell in sorted(expected):
        if cell not in seen and cell.startswith(require or ("\0",)):
            problems.append(f"{cell}: missing; expected {expected[cell]['verdict']}, no cell ran")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Real-harness native plugin load probe")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--harness", choices=HARNESSES, required=True)
    run.add_argument(
        "--env",
        choices=ENVS
        + DIAG_ENVS
        + COLLISION_ENVS
        + HOOK_ENVS
        + STRICT_ENVS
        + UPGRADE_ENVS
        + PACKED_ENVS,
        action="append",
    )
    run.add_argument("--scope", choices=SCOPES, action="append")
    run.add_argument("--out", type=Path, required=True)
    summ = sub.add_parser("summarize")
    summ.add_argument("out", type=Path)
    chk = sub.add_parser("check")
    chk.add_argument("out", type=Path)
    chk.add_argument("--expected", type=Path, default=Path(__file__).with_name("expected.json"))
    chk.add_argument(
        "--fail-blocked", action="store_true", help="fail on BLOCKED cells (a token was provided)"
    )
    chk.add_argument(
        "--require",
        action="append",
        default=[],
        metavar="PREFIX",
        help="fail when an expected cell with this id prefix has no result",
    )
    ctr = sub.add_parser("pi-contract", help="Pi lists hand-placed files (no apm)")
    ctr.add_argument("--out", type=Path, required=True)
    scn = sub.add_parser("scan", help="fail if $COPILOT_TOKEN appears in the files")
    scn.add_argument("paths", type=Path, nargs="+")
    args = parser.parse_args()
    if args.command == "scan":
        hits = scan(args.paths, os.environ.get("COPILOT_TOKEN", ""))
        for hit in hits:
            print(f"[x] the Copilot token appears in {hit}")
        return 1 if hits else 0
    if args.command == "check":
        problems = check(
            args.out, args.expected, fail_blocked=args.fail_blocked, require=tuple(args.require)
        )
        for problem in problems:
            print(f"[x] {problem}")
        return 1 if problems else 0
    if args.command == "pi-contract":
        verdicts = [PiCell(args.out, "pi", "contract", scope).contract() for scope in SCOPES]
        for scope, (verdict, reason) in zip(SCOPES, verdicts, strict=True):
            print(f"pi-contract-{scope}: {verdict} ({reason})")
        return 0 if all(v == "LOADS" for v, _ in verdicts) else 1
    if args.command == "summarize":
        sys.stdout.write(summarize(args.out))
        return 0
    if args.harness == "pi" and set(args.env or ()) - set(PI_ENVS):
        parser.error(f"--harness pi supports --env {', '.join(PI_ENVS)}")
    if set(args.env or ()) & set(HOOK_ENVS) and (
        args.harness != "copilot" or set(args.scope or ()) != {"project"}
    ):
        parser.error("--env hooks runs only with --harness copilot --scope project")
    if set(args.env or ()) & set(STRICT_ENVS) and args.harness == "pi":
        parser.error("--env strict-* runs only with --harness claude or copilot")
    if set(args.env or ()) & set(UPGRADE_ENVS) and (
        args.harness == "pi" or set(args.scope or ()) != {"project"}
    ):
        parser.error("--env upgrade runs only with --harness claude|copilot --scope project")
    if set(args.env or ()) & set(PACKED_ENVS) and args.harness == "pi":
        parser.error("--env packed runs only with --harness claude or copilot")
    for env in args.env or (PI_ENVS if args.harness == "pi" else ENVS):
        for scope in args.scope or SCOPES:
            if args.harness == "pi":
                kind = PiCell
            elif env in STRICT_ENVS:
                from strict_cells import StrictCell

                kind = StrictCell
            elif env in UPGRADE_ENVS:
                from upgrade_cells import UpgradeCell

                kind = UpgradeCell
            elif env in PACKED_ENVS:
                from packed_cells import PackedCell

                kind = PackedCell
            else:
                kind = (
                    HooksCell
                    if env in HOOK_ENVS
                    else CollisionCell
                    if env in COLLISION_ENVS
                    else Cell
                )
            results = kind(args.out, args.harness, env, scope).execute()
            for result in results if isinstance(results, list) else [results]:
                print(f"{result['cell']}: {result['verdict']} ({result['reason']})", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
