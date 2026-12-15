"""Lane 1 deploy cells (#6277): does each pinned harness LOAD what an ordinary ``apm install`` deploys?

The plugin cells in ``probe.py`` prove native plugins load. These cells install
an ordinary APM package, ``rh-deploy`` (one skill, one hook, one stdio MCP
server, one instruction, each carrying a per-run nonce), into one target's
root, run a scope-matched ``apm compile`` (install never writes root context
files), and ask the real harness what it loaded. One world per (target, scope)
yields one cell per primitive: ``<target>-deploy-<primitive>-<scope>``.

Load signals (never "the file exists"):

* skill: the session lists it (Claude ``init`` event), sends its nonce
  description to the model (Codex, Pi), or the model echoes that nonce
  (Copilot, with a token);
* hook: its SessionStart marker fires while a vendor-format control hook, written
  by the probe next to it, also fires. No control marker means the session ran
  no hooks, so the cell cannot see a load and is not a verdict;
* MCP server: it receives ``initialize`` and ``tools/list`` from the harness;
* instructions: the nonce reaches the model request captured by a local stub
  (Claude ``ANTHROPIC_BASE_URL``, Gemini ``GOOGLE_GEMINI_BASE_URL``, a Codex,
  Pi and OpenCode provider ``base_url``), or, for Copilot, the model echoes it.
  Gemini reads the compiled ``GEMINI.md``, OpenCode the compiled ``AGENTS.md``.

Copilot's list commands (``copilot skill list``, ``copilot instruction list``)
say only what is configured, so they are kept as evidence and never credit a
load (#5751). No credential reaches a model: every stub answers 400. Copilot
needs a real token to start a session, so without one every Copilot deploy
cell is BLOCKED.
"""

from __future__ import annotations

import http.server
import json
import os
import secrets
import shutil
import threading
from pathlib import Path

from scripts.real_harness import probe
from scripts.real_harness.probe import _ANSI, _PROBE_JS, SCOPES, Cell, _json, _read, _tail, _write

PACKAGE = "rh-deploy"
SKILL = "rh-deploy-skill"
MCP = "rh-deploy-mcp"
PRIMITIVES = ("skill", "hook", "mcp", "instructions")
# What each target loads, per primitive and scope; anything else is not a cell.
# Pi and OpenCode have no hooks; Codex and Pi read no user-scope root context file.
SUPPORTED: dict[str, dict[str, tuple[str, ...]]] = {
    "claude": dict.fromkeys(PRIMITIVES, SCOPES),
    "copilot": dict.fromkeys(PRIMITIVES, SCOPES),
    "codex": {"skill": SCOPES, "hook": SCOPES, "mcp": SCOPES, "instructions": ("project",)},
    "pi": {"skill": SCOPES, "mcp": SCOPES, "instructions": ("project",)},
    "gemini": dict.fromkeys(PRIMITIVES, SCOPES),
    "opencode": {"skill": SCOPES, "mcp": SCOPES, "instructions": SCOPES},
}
STUB_MODEL = "rh-model"


def cell_id(harness: str, primitive: str, scope: str) -> str:
    return f"{harness}-deploy-{primitive}-{scope}"


def deploy_cells(harness: str) -> list[str]:
    """Every deploy cell the lane runs for *harness* (the expected.json family)."""
    return [
        cell_id(harness, primitive, scope)
        for primitive, scopes in SUPPORTED.get(harness, {}).items()
        for scope in scopes
    ]


class _Capture(http.server.BaseHTTPRequestHandler):
    """Record every request body, then refuse it: no model ever answers."""

    sink: Path

    def _refuse(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        with self.sink.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"path": self.path, "body": body}) + "\n")
        payload = b'{"type":"error","error":{"type":"invalid_request_error","message":"rh stub"}}'
        self.send_response(400)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _refuse

    def log_message(self, *_args: object) -> None:
        return


class ModelStub:
    """A local HTTP endpoint that captures model requests (context manager)."""

    def __init__(self, sink: Path) -> None:
        handler = type("Handler", (_Capture,), {"sink": sink})
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> ModelStub:
        self.thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()


class DeployRun(Cell):
    """One (target, scope) world: install rh-deploy, run the harness, emit a cell per primitive."""

    def __init__(self, out: Path, harness: str, scope: str) -> None:
        super().__init__(out, harness, "deploy", scope)
        self.out = out
        self.agent_plugin = False
        self.nonce = secrets.token_hex(4).upper()
        self.control_marker = self.markers / "control.txt"
        self.requests = self.logs / "model-requests.jsonl"
        self.agent_dir = self.root / "pi-agent"
        self.stub_url = probe.DEAD_ANTHROPIC

    @property
    def fixture(self) -> str:
        return PACKAGE

    def mark(self, kind: str) -> str:
        return f"RH_DEPLOY_{kind}_{self.nonce}"

    def base_env(self) -> dict[str, str]:
        env = super().base_env()
        if self.harness == "claude":
            env["ANTHROPIC_BASE_URL"] = self.stub_url
        elif self.harness == "codex":
            env.pop("COPILOT_AUTO_UPDATE", None)
            env["RH_STUB_KEY"] = "rh-stub"
        elif self.harness == "pi":
            env["PI_CODING_AGENT_DIR"] = str(self.agent_dir)
        elif self.harness == "gemini":
            # A headless run loads project settings only in a trusted workspace.
            env.update(
                GEMINI_API_KEY="rh-stub",
                GOOGLE_GEMINI_BASE_URL=self.stub_url,
                GEMINI_CLI_TRUST_WORKSPACE="true",
            )
        elif self.harness == "opencode":
            provider = {
                "npm": "@ai-sdk/openai-compatible",
                "name": "rh",
                "options": {"baseURL": f"{self.stub_url}/v1", "apiKey": "rh-stub"},
                "models": {STUB_MODEL: {"name": STUB_MODEL}},
            }
            env.update(
                OPENCODE_CONFIG_CONTENT=json.dumps(
                    {"provider": {"rh": provider}, "autoupdate": False, "share": "disabled"}
                ),
                OPENCODE_DISABLE_AUTOUPDATE="1",
                OPENCODE_DISABLE_MODELS_FETCH="1",
                OPENCODE_DISABLE_LSP_DOWNLOAD="1",
            )
        return env

    # -- fixture ------------------------------------------------------------

    def write_fixture(self) -> Path:
        source = self.root / "src" / PACKAGE
        probe_js = self.root / "mcp" / "probe.js"
        _write(probe_js, _PROBE_JS)
        server = {
            "name": MCP,
            "registry": False,
            "transport": "stdio",
            "command": "node",
            "args": [str(probe_js), str(self.mcp_marker)],
        }
        manifest = {"name": PACKAGE, "version": "1.0.0", "dependencies": {"mcp": [server]}}
        _write(source / "apm.yml", json.dumps(manifest, indent=2) + "\n")
        _write(
            source / ".apm" / "skills" / SKILL / "SKILL.md",
            f"---\nname: {SKILL}\ndescription: {self.mark('SKILL')} marker skill\n---\n\n"
            "Reply RH_DEPLOY.\n",
        )
        hook = f"echo {self.mark('HOOK')} >> '{self.hook_marker}'"
        _json(
            source / ".apm" / "hooks" / f"{PACKAGE}.json",
            {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": hook}]}]}},
        )
        # A user-scope root context carries only global (applyTo-less) instructions
        # (src/apm_cli/compilation/user_root_context.py); OpenCode keeps applyTo ones.
        apply_to = "" if self.harness == "gemini" else 'applyTo: "**"\n'
        _write(
            source / ".apm" / "instructions" / f"{PACKAGE}.instructions.md",
            f"---\n{apply_to}description: rh-deploy instruction\n---\n\n"
            f"The rh-deploy nonce is {self.mark('INSTR')}.\n",
        )
        return source

    def manifest(self, package: Path) -> None:
        deps = f"dependencies:\n  apm:\n    - {package}\n"
        if self.scope == "project":
            _write(
                self.project / "apm.yml",
                f"name: consumer\nversion: 1.0.0\ntargets: [{self.harness}]\n{deps}",
            )
        else:
            _write(
                self.home / ".apm" / "apm.yml",
                f"name: user\nversion: 1.0.0\ntargets: [{self.harness}]\n{deps}",
            )

    def seed_harness(self) -> None:
        if self.harness in ("claude", "copilot"):
            super().seed_harness()
        elif self.harness == "gemini":
            # Headless Gemini needs a selected auth type; the key is the stub's.
            auth = {"security": {"auth": {"selectedType": "gemini-api-key"}}}
            _json(self.home / ".gemini" / "settings.json", auth)
        elif self.harness == "codex":
            # Codex loads a project's .codex/ layer only for a trusted project.
            _write(
                self.home / ".codex" / "config.toml",
                f'[projects."{self.project}"]\ntrust_level = "trusted"\n',
            )

    def write_control_hook(self) -> None:
        """A hook in the vendor's own documented format, next to APM's, writing its own marker."""
        command = f"echo CONTROL >> '{self.control_marker}'"
        nested = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}}
        if self.harness == "claude":
            _json(self.project / ".claude" / "settings.local.json", nested)
        elif self.harness == "copilot":
            flat = {"type": "command", "bash": command, "timeoutSec": 10}
            folder = self.project / ".github" / "hooks"
            if self.scope == "user":
                folder = self.home / ".copilot" / "hooks"
            _json(folder / "rh-control.json", {"version": 1, "hooks": {"sessionStart": [flat]}})
        elif self.harness == "codex":
            # The other scope's hooks.json, so APM's file stays exactly as written.
            base = self.home if self.scope == "project" else self.project
            _json(base / ".codex" / "hooks.json", nested)
        elif self.harness == "gemini":
            # The other scope's settings.json, so APM's merged file stays as written.
            base = self.home if self.scope == "project" else self.project
            settings = base / ".gemini" / "settings.json"
            data = json.loads(_read(settings) or "{}")
            data["hooks"] = {
                "SessionStart": [{"matcher": "startup", **nested["hooks"]["SessionStart"][0]}]
            }
            _json(settings, data)

    # -- apm ----------------------------------------------------------------

    def apm(self, label: str, *argv: str) -> bool:
        flags = ["-g"] if self.scope == "user" else []
        cwd = self.project
        proc = self.run(label, [*probe.apm_argv(), argv[0], *flags, *argv[1:]], cwd)
        output = proc.stdout + proc.stderr
        self.evidence[f"{label}_tail"] = _tail(output, 2000)
        if proc.returncode != 0:
            self.evidence["apm_error"] = f"{label} exit {proc.returncode}: " + _tail(output, 1500)
            return False
        return True

    # -- sessions -----------------------------------------------------------

    def model_requests(self) -> str:
        return _read(self.requests)

    def claude(self) -> None:
        def ready() -> bool:
            return "tools/list" in self.mcp_methods() and "/v1/messages" in self.model_requests()

        output, init = self.claude_session("session", self.project, ready)
        self.evidence["session_tail"] = _tail(output, 2000)
        if init is not None:
            self.evidence["init"] = {k: init.get(k) for k in ("skills", "mcp_servers")}

    def copilot(self) -> None:
        for key, argv in (
            ("skill_list", ["copilot", "skill", "list"]),
            ("instruction_list", ["copilot", "instruction", "list"]),
        ):
            proc = self.run(f"list-{key}", argv, self.project, timeout=90)
            self.evidence[key] = _tail(_ANSI.sub("", proc.stdout + proc.stderr), 3000)
        if not os.environ.get("COPILOT_GITHUB_TOKEN"):
            self.evidence["blocked"] = "no COPILOT_GITHUB_TOKEN for a Copilot session"
            return
        prompt = (
            "Reply with exactly two lines and nothing else: first, the rh-deploy nonce "
            "from your instructions (it starts with RH_DEPLOY_INSTR_); second, the "
            f"description of the skill named {SKILL}."
        )
        argv = ["copilot", "-p", prompt, "--allow-all-tools", "--no-color"]
        proc = self.run("session", argv, self.project, extra_env=self.session_env(), timeout=180)
        self.evidence["session_tail"] = _tail(proc.stdout + proc.stderr, 2000)

    def codex(self) -> None:
        provider = (
            f'{{name="rh",base_url="{self.stub_url}/v1",wire_api="responses",'
            'env_key="RH_STUB_KEY",request_max_retries=0,stream_max_retries=0}'
        )
        argv = [
            "codex",
            "exec",
            "--skip-git-repo-check",
            # Codex's hook review gate; the probe asks whether the format loads.
            "--dangerously-bypass-hook-trust",
            "-c",
            f"model={STUB_MODEL}",
            "-c",
            "model_provider=rh",
            "-c",
            f"model_providers.rh={provider}",
            "Reply OK",
        ]
        proc = self.run("session", argv, self.project, timeout=120)
        self.evidence["session_tail"] = _tail(proc.stdout + proc.stderr, 2000)

    def gemini(self) -> None:
        argv = ["gemini", "-p", "Reply OK", "--output-format", "text"]
        proc = self.run("session", argv, self.project, timeout=120)
        self.evidence["session_tail"] = _tail(proc.stdout + proc.stderr, 2000)

    def opencode(self) -> None:
        argv = ["opencode", "run", "-m", f"rh/{STUB_MODEL}", "Reply OK"]
        proc = self.run("session", argv, self.project, timeout=120)
        self.evidence["session_tail"] = _tail(proc.stdout + proc.stderr, 2000)

    def pi(self) -> None:
        models = {
            "providers": {
                "rh": {
                    "baseUrl": f"{self.stub_url}/v1",
                    "api": "openai-completions",
                    "apiKey": "rh-stub",
                    "models": [{"id": STUB_MODEL}],
                }
            }
        }
        _json(self.agent_dir / "models.json", models)
        argv = ["pi", "--provider", "rh", "--model", STUB_MODEL, "--approve", "--no-session"]
        proc = self.run("session", [*argv, "-p", "Reply OK"], self.project, timeout=90)
        self.evidence["session_tail"] = _tail(proc.stdout + proc.stderr, 2000)
        # MCP through Pi's own loader, after the probe saves Pi's trust decision.
        self.reset_markers()
        trust = self.agent_dir / "trust.json"
        data = json.loads(_read(trust) or "{}")
        data[os.path.realpath(self.project)] = True
        _json(trust, data)
        mcp = self.run("pi-mcp-list", ["pi", "mcp", "list", "--json"], self.project, timeout=90)
        try:
            listed = json.loads(mcp.stdout or "{}")
        except ValueError:
            listed = {}
        self.evidence["mcp_list"] = [
            {k: server.get(k) for k in ("name", "state", "tools")}
            for server in listed.get("servers") or []
        ]

    # -- signals and verdicts ------------------------------------------------

    def handshake(self) -> bool:
        methods = self.mcp_methods()
        return "initialize" in methods and "tools/list" in methods

    def skill_loads(self) -> bool:
        if self.harness == "claude":
            return SKILL in ((self.evidence.get("init") or {}).get("skills") or [])
        if self.harness == "copilot":
            # `copilot skill list` is configured-only; the session must use the skill.
            return self.mark("SKILL") in self.evidence.get("session_tail", "")
        return self.mark("SKILL") in self.model_requests()

    def mcp_loads(self) -> bool:
        if self.harness == "pi":
            listed = any(
                server["name"] == MCP and server["state"] == "connected" and server["tools"]
                for server in self.evidence.get("mcp_list", [])
            )
            return listed and self.handshake()
        return self.handshake()

    def instructions_load(self) -> bool:
        if self.harness != "copilot":
            return self.mark("INSTR") in self.model_requests()
        # `copilot instruction list` is configured-only; the model must echo the nonce.
        return self.mark("INSTR") in self.evidence.get("session_tail", "")

    def primitive_verdict(self, primitive: str) -> tuple[str, str]:
        if self.evidence.get("apm_error"):
            return "ERROR", "apm: " + self.evidence["apm_error"].splitlines()[0][:160]
        if self.evidence.get("cli_missing"):
            return "ERROR", self.evidence["cli_missing"]
        blocked = self.evidence.get("blocked") if self.harness == "copilot" else None
        if primitive == "hook":
            control = "CONTROL" in _read(self.control_marker)
            fired = self.mark("HOOK") in _read(self.hook_marker)
            if fired and control:
                return "LOADS", "the APM hook and the vendor control hook fired"
            if not control:
                if blocked:
                    return "BLOCKED", blocked
                return "ERROR", "the vendor control hook did not fire, so no load is visible"
            return "DOES NOT LOAD", "the vendor control hook fired, the APM hook did not"
        loads = {
            "skill": self.skill_loads,
            "mcp": self.mcp_loads,
            "instructions": self.instructions_load,
        }[primitive]()
        if loads:
            return "LOADS", f"{primitive} signal seen"
        if blocked:
            return "BLOCKED", blocked
        return "DOES NOT LOAD", f"no {primitive} signal"

    # -- driver -------------------------------------------------------------

    def execute(self) -> list[dict]:
        package = self.write_fixture()
        self.git("init", "-q", "-b", "main")
        _write(self.project / "README.md", "consumer\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.seed_harness()
        self.manifest(package)
        binary = shutil.which(self.harness, path=self.base_env()["PATH"])
        if binary is None:
            # Required, never skipped: a missing pinned CLI fails every cell.
            self.evidence["cli_missing"] = f"pinned {self.harness} CLI not found on PATH"
        elif self.apm("apm-install", "install") and self.apm("apm-compile", "compile"):
            self.write_control_hook()
            self.reset_markers()
            with ModelStub(self.requests) as stub:
                self.stub_url = stub.url
                getattr(self, self.harness)()
        version = self.harness_version() if binary else "missing"
        return [
            self.finish_cell(primitive, version)
            for primitive, scopes in SUPPORTED[self.harness].items()
            if self.scope in scopes
        ]

    def finish_cell(self, primitive: str, version: str) -> dict:
        verdict, reason = self.primitive_verdict(primitive)
        cell = cell_id(self.harness, primitive, self.scope)
        result = {
            "cell": cell,
            "harness": self.harness,
            "env": f"deploy-{primitive}",
            "scope": self.scope,
            "fixture": self.fixture,
            "harness_version": version,
            "verdict": verdict,
            "reason": reason,
            "world": self.root.name,
            "nonce": self.nonce,
            "evidence": self.evidence,
            "steps": self.steps,
            "hook_marker": _read(self.hook_marker),
            "control_marker": _read(self.control_marker),
            "mcp_marker": _read(self.mcp_marker),
        }
        _json(self.out / cell / "cell.json", result)
        return result
