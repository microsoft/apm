"""Strict-mode cells (#5750): does an APM native plugin load under a managed plugin policy?

Non-required cells under the #5197 lane that record today's verdict for Claude
Code and Copilot CLI. Each world installs APM's native plugin fixture, then a
root-owned managed-settings file (``/etc/claude-code/managed-settings.json``,
``/etc/github-copilot/managed-settings.json``) applies one policy:

``permissive``
    an empty managed-settings file.
``remote-only``
    ``strictKnownMarketplaces`` lists only a git marketplace: APM's local
    directory marketplace is not on it.
``managed-disabled``
    ``enabledPlugins`` turns APM's plugin off by key.

Claude only (Copilot's allowlist source types are unverified), remote-only plus
one allowlist entry for APM's marketplace directory:

``allow-dir-exact``
    ``{"source": "directory", "path": <resolved absolute .agents/plugins>}``.
``allow-as-written``
    the directory source exactly as APM wrote it in settings (project scope:
    the relative ``./.agents/plugins``; user scope: an absolute path).
``allow-dir-pattern``
    ``{"source": "pathPattern", "pathPattern": "^<escaped absolute dir>$"}``.
``allow-pattern-miss``
    a ``pathPattern`` that matches nothing: the negative control.

Under the same policy, a vendor-route positive control installs another plugin
from that allowed git marketplace (served on loopback by ``git http-backend``)
with the harness's own documented commands, so the cell proves it can see a
load. Two sessions run in the same home: ``cold`` (the first) and ``warm`` (a
later one, after the harness cached the plugins). One cell per route and cache:
``<harness>-strict-<policy>-<route>-<scope>-<cache>``.

Each cell records separately what APM wrote, which policy applied and what the
session loaded. The managed file must be absent before a world starts and is
removed when it ends, even on failure.

Host guard: a world writes a root-owned file under ``/etc``, so it runs only on
an ephemeral GitHub-hosted runner (``GITHUB_ACTIONS=true`` and
``RUNNER_ENVIRONMENT=github-hosted``). Anywhere else every cell is SKIPPED with
the reason and nothing invokes sudo. The one developer opt-in is
``RH_STRICT_DEV_OVERLAY=1`` as root inside a private mount namespace whose
``/etc`` is an overlay, so the host's ``/etc`` never changes.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from scripts.real_harness import probe
from scripts.real_harness.git_http import GitHttpServer
from scripts.real_harness.probe import (
    _PROBE_JS,
    PLUGIN,
    SCOPES,
    SKILL,
    TOOL_PROMPT,
    Cell,
    _json,
    _read,
    _tail,
    _write,
)

POLICIES = ("permissive", "remote-only", "managed-disabled")
ALLOWLIST_POLICIES = (
    "allow-dir-exact",
    "allow-as-written",
    "allow-dir-pattern",
    "allow-pattern-miss",
)
ROUTES = ("apm", "vendor")
CACHES = ("cold", "warm")
HARNESSES = ("claude", "copilot")
MANAGED = {
    "claude": Path("/etc/claude-code/managed-settings.json"),
    "copilot": Path("/etc/github-copilot/managed-settings.json"),
}
VENDOR_MARKETPLACE = "rh-vendor"
VENDOR_PLUGIN = "rh-vendor-probe"
VENDOR_SKILL = "rh-vendor-skill"
_SETTINGS = {
    ("claude", "project"): ".claude/settings.json",
    ("claude", "user"): "~/.claude/settings.json",
    ("copilot", "project"): ".github/copilot/settings.json",
    ("copilot", "user"): "~/.copilot/settings.json",
}


DEV_OVERLAY_ENV = "RH_STRICT_DEV_OVERLAY"


def _etc_is_private_overlay(mountinfo: str) -> bool:
    for line in mountinfo.splitlines():
        fields, _, rest = line.partition(" - ")
        parts = fields.split()
        if len(parts) > 4 and parts[4] == "/etc" and rest.split()[:1] == ["overlay"]:
            return True
    return False


def host_refusal(env: dict[str, str] | None = None, mountinfo: str | None = None) -> str | None:
    """Why this host may not write a root-owned managed policy, or None when it may."""
    env = dict(os.environ) if env is None else env
    if env.get(DEV_OVERLAY_ENV) == "1":
        if os.geteuid() != 0:
            return f"{DEV_OVERLAY_ENV}=1 needs root inside a private mount namespace"
        info = _read(Path("/proc/self/mountinfo")) if mountinfo is None else mountinfo
        if not _etc_is_private_overlay(info):
            return f"{DEV_OVERLAY_ENV}=1 but /etc is not an overlay mount in this namespace"
        return None
    if env.get("GITHUB_ACTIONS") == "true" and env.get("RUNNER_ENVIRONMENT") == "github-hosted":
        return None
    return (
        "strict cells write root-owned /etc policy files: they run only on an ephemeral "
        f"GitHub-hosted runner, or with {DEV_OVERLAY_ENV}=1 inside a private /etc overlay"
    )


def cell_id(harness: str, policy: str, route: str, scope: str, cache: str) -> str:
    return f"{harness}-strict-{policy}-{route}-{scope}-{cache}"


def policies(harness: str) -> tuple[str, ...]:
    """The policies the lane applies for *harness*."""
    if harness == "claude":
        return (*POLICIES, *ALLOWLIST_POLICIES)
    return POLICIES if harness in HARNESSES else ()


def strict_cells(harness: str) -> list[str]:
    """Every strict cell the lane runs for *harness* (the expected.json family)."""
    return [
        cell_id(harness, policy, route, scope, cache)
        for policy in policies(harness)
        for route in ROUTES
        for scope in SCOPES
        for cache in CACHES
    ]


class ManagedPolicy:
    """The root-owned managed-settings file of one harness: absent, installed, removed."""

    def __init__(self, harness: str) -> None:
        self.path = MANAGED[harness]

    def _root(self, *argv: str) -> None:
        refusal = host_refusal()
        if refusal:
            raise RuntimeError(refusal)
        command = list(argv) if os.geteuid() == 0 else ["sudo", "-n", *argv]
        subprocess.run(command, check=True, capture_output=True, timeout=60)  # noqa: S603

    def require_absent(self) -> None:
        if self.path.exists() or self.path.is_symlink():
            raise RuntimeError(f"{self.path} exists before the world starts; a policy leaked")

    def install(self, payload: dict) -> dict:
        """Write *payload* root-owned (0644); return what was applied, for the record."""
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(payload, handle, indent=2)
        try:
            self._root(
                "install",
                "-D",
                "-o",
                "root",
                "-g",
                "root",
                "-m",
                "0644",
                handle.name,
                str(self.path),
            )
        finally:
            os.unlink(handle.name)
        stat = self.path.stat()
        return {
            "path": str(self.path),
            "content": json.loads(self.path.read_text(encoding="utf-8")),
            "uid": stat.st_uid,
            "mode": oct(stat.st_mode & 0o777),
        }

    def remove(self) -> None:
        if self.path.exists() or self.path.is_symlink():
            self._root("rm", "-f", str(self.path))


class StrictRun(Cell):
    """One (harness, policy, scope) world: APM plugin and vendor control, two sessions."""

    def __init__(self, out: Path, harness: str, policy: str, scope: str) -> None:
        super().__init__(out, harness, f"strict-{policy}", scope)
        self.out, self.policy_name = out, policy
        self.vendor_hook = self.markers / "vendor-hook.txt"
        self.vendor_mcp = self.markers / "vendor-mcp.txt"
        self.managed = ManagedPolicy(harness)
        self.records: dict[str, dict] = {"apm_wrote": {}, "policy": {}, "sessions": {}}

    # -- vendor marketplace ------------------------------------------------

    def write_vendor_marketplace(self) -> Path:
        """A git marketplace with one Claude-format plugin: skill, hook and MCP server."""
        repo = self.root / "vendor-src"
        plugin = repo / "plugins" / VENDOR_PLUGIN
        _write(plugin / "mcp" / "probe.js", _PROBE_JS)
        _json(
            plugin / ".claude-plugin" / "plugin.json", {"name": VENDOR_PLUGIN, "version": "1.0.0"}
        )
        _write(
            plugin / "skills" / VENDOR_SKILL / "SKILL.md",
            f"---\nname: {VENDOR_SKILL}\ndescription: RH_VENDOR_SKILL marker skill\n---\n\nx\n",
        )
        hook = f"echo SessionStart >> '{self.vendor_hook}'"
        _json(
            plugin / "hooks" / "hooks.json",
            {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": hook}]}]}},
        )
        server = {
            "command": "node",
            "args": ["${CLAUDE_PLUGIN_ROOT}/mcp/probe.js", str(self.vendor_mcp)],
        }
        _json(plugin / ".mcp.json", {"mcpServers": {"rh-vendor-mcp": server}})
        _json(
            repo / ".claude-plugin" / "marketplace.json",
            {
                "name": VENDOR_MARKETPLACE,
                "owner": {"name": "rh"},
                "plugins": [{"name": VENDOR_PLUGIN, "source": f"./plugins/{VENDOR_PLUGIN}"}],
            },
        )
        served = self.root / "git-served"
        for label, argv, cwd in (
            ("vendor-init", ["git", "init", "-q", "-b", "main"], repo),
            ("vendor-add", ["git", "add", "-A"], repo),
            ("vendor-commit", ["git", "commit", "-q", "-m", "vendor"], repo),
            (
                "vendor-bare",
                ["git", "clone", "-q", "--bare", str(repo), str(served / "rh-vendor.git")],
                self.root,
            ),
        ):
            self.run(label, argv, cwd)
        return served

    def apm_marketplace_dir(self) -> Path:
        return (self.project if self.scope == "project" else self.home) / ".agents" / "plugins"

    def allowlist_entry(self) -> dict | None:
        """The extra strictKnownMarketplaces entry for APM's directory, by policy."""
        folder = str(self.apm_marketplace_dir())
        if self.policy_name == "allow-dir-exact":
            return {"source": "directory", "path": folder}
        if self.policy_name == "allow-dir-pattern":
            return {"source": "pathPattern", "pathPattern": "^" + re.escape(folder) + "$"}
        if self.policy_name == "allow-pattern-miss":
            return {"source": "pathPattern", "pathPattern": "^/nonexistent/rh-probe/.*$"}
        if self.policy_name == "allow-as-written":
            known = json.loads(_read(self.settings_path()) or "{}").get("extraKnownMarketplaces")
            for entry in (known or {}).values():
                source = (entry or {}).get("source") or {}
                if source.get("source") == "directory":
                    return dict(source)
            raise RuntimeError("APM wrote no directory marketplace to allowlist as written")
        return None

    def policy_payload(self, vendor_url: str) -> dict:
        if self.policy_name == "remote-only" or self.policy_name in ALLOWLIST_POLICIES:
            entries: list[dict] = [{"source": "git", "url": vendor_url}]
            extra = self.allowlist_entry()
            if extra is not None:
                entries.append(extra)
            return {"strictKnownMarketplaces": entries}
        if self.policy_name == "managed-disabled":
            return {"enabledPlugins": dict.fromkeys(self.apm_plugin_keys(), False)}
        return {}

    def settings_path(self) -> Path:
        rel = _SETTINGS[(self.harness, self.scope)]
        return self.home / rel[2:] if rel.startswith("~/") else self.project / rel

    def apm_plugin_keys(self) -> list[str]:
        """The keys APM enabled its plugin under, read from the settings it wrote."""
        enabled = json.loads(_read(self.settings_path()) or "{}").get("enabledPlugins") or {}
        keys = [key for key in enabled if key.split("@", 1)[0] == PLUGIN]
        return keys or [f"{PLUGIN}@{self.marketplace() or 'apm'}"]

    def vendor_install(self, vendor_url: str) -> None:
        """The vendor's documented route, under the policy already in force."""
        target = f"{VENDOR_PLUGIN}@{VENDOR_MARKETPLACE}"
        if self.harness == "claude":
            for label, argv in (
                (
                    "vendor-mkt-add",
                    ["claude", "plugin", "marketplace", "add", vendor_url, "--scope", self.scope],
                ),
                ("vendor-install", ["claude", "plugin", "install", target, "--scope", self.scope]),
            ):
                self.run(label, argv, self.project, timeout=120)
            return
        if self.scope == "user":
            for label, argv in (
                ("vendor-mkt-add", ["copilot", "plugin", "marketplace", "add", vendor_url]),
                ("vendor-install", ["copilot", "plugin", "install", target]),
            ):
                self.run(label, argv, self.project, timeout=120)
            return
        # Repository settings are Copilot's documented project route.
        path = self.settings_path()
        data = json.loads(_read(path) or "{}")
        source = {"source": {"source": "git", "url": vendor_url}}
        data.setdefault("extraKnownMarketplaces", {})[VENDOR_MARKETPLACE] = source
        data.setdefault("enabledPlugins", {})[target] = True
        _json(path, data)

    def configured_view(self) -> object:
        """The harness's own plugin listing under the policy: configured, never a load."""
        argv = [self.harness, "plugin", "list", "--json"]
        proc = self.run("policy-plugin-list", argv, self.project, timeout=90)
        try:
            return json.loads(proc.stdout)
        except ValueError:
            return _tail(proc.stdout + proc.stderr, 1500)

    # -- sessions ------------------------------------------------------------

    def reset_all_markers(self) -> None:
        for marker in (self.hook_marker, self.mcp_marker, self.vendor_hook, self.vendor_mcp):
            marker.unlink(missing_ok=True)

    def session(self, cache: str) -> None:
        self.reset_all_markers()
        record: dict = {}
        if self.harness == "claude":

            def ready() -> bool:
                return all("tools/list" in _read(m) for m in (self.mcp_marker, self.vendor_mcp))

            debug = self.logs / f"claude-debug-{cache}.log"
            output, init = self.claude_session(
                f"session-{cache}", self.project, ready, ("--debug-file", str(debug))
            )
            # Claude's own reason when policy blocks a plugin (anthropics/claude-code#82621).
            record["policy_block"] = sorted(
                {
                    line.split("[DEBUG]", 1)[-1].strip()
                    for line in _read(debug).splitlines()
                    if "marketplace-blocked-by-policy" in line
                    or "not in the allowed marketplace list" in line
                }
            )
            init = init or {}
            # The running version, so a later regression is a version-tagged flip.
            record["claude_version"] = init.get("claude_code_version")
            record["init_plugins"] = [p.get("name") for p in init.get("plugins") or []]
            record["init_skills"] = [s for s in init.get("skills") or [] if "rh-" in s]
            record["started"] = bool(init)
            record["tail"] = _tail(output, 1500)
        elif os.environ.get("COPILOT_GITHUB_TOKEN"):
            argv = ["copilot", "-p", TOOL_PROMPT, "--allow-all-tools", "--no-color"]
            proc = self.run(
                f"session-{cache}", argv, self.project, extra_env=self.session_env(), timeout=180
            )
            record["started"] = proc.returncode == 0
            record["tail"] = _tail(proc.stdout + proc.stderr, 1500)
        else:
            record["blocked"] = "no COPILOT_GITHUB_TOKEN for a Copilot session"
        for key, marker in (
            ("apm_hook", self.hook_marker),
            ("apm_mcp", self.mcp_marker),
            ("vendor_hook", self.vendor_hook),
            ("vendor_mcp", self.vendor_mcp),
        ):
            record[key] = _read(marker).split()
        self.records["sessions"][cache] = record

    @staticmethod
    def loaded(record: dict, route: str, harness: str) -> bool:
        if harness == "claude":
            name, skill = (PLUGIN, SKILL) if route == "apm" else (VENDOR_PLUGIN, VENDOR_SKILL)
            return name in record.get("init_plugins", []) and f"{name}:{skill}" in record.get(
                "init_skills", []
            )
        methods = record.get(f"{route}_mcp", [])
        return "initialize" in methods and "tools/list" in methods

    def verdict(self, route: str, cache: str) -> tuple[str, str]:
        if self.evidence.get("skipped"):
            return "SKIPPED", self.evidence["skipped"]
        if self.evidence.get("world_error"):
            return "ERROR", self.evidence["world_error"]
        record = self.records["sessions"].get(cache, {})
        if record.get("blocked"):
            return "BLOCKED", record["blocked"]
        if self.loaded(record, route, self.harness):
            return "LOADS", f"{route} plugin loaded in the {cache} session"
        if route == "apm" and not self.loaded(record, "vendor", self.harness):
            return "ERROR", "the vendor positive control did not load, so no load is visible"
        return "DOES NOT LOAD", f"{route} plugin not loaded in the {cache} session"

    # -- driver ----------------------------------------------------------------

    def execute(self) -> list[dict]:
        refusal = host_refusal()
        if refusal:
            # Never a pass: SKIPPED diverges from every expectation in check.
            self.evidence["skipped"] = refusal
            return [
                self.finish_cell(route, cache, "not run") for route in ROUTES for cache in CACHES
            ]
        installed = False
        try:
            self.managed.require_absent()
            installed = True
            self.build_world()
        except (RuntimeError, subprocess.CalledProcessError, OSError) as exc:
            self.evidence["world_error"] = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            # Only a file this world installed: a leaked one keeps failing later worlds.
            if installed:
                self.managed.remove()
        version = (
            self.harness_version()
            if shutil.which(self.harness, path=self.base_env()["PATH"])
            else "missing"
        )
        return [self.finish_cell(route, cache, version) for route in ROUTES for cache in CACHES]

    def build_world(self) -> None:
        plugin = self.write_fixture()
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", probe.ORIGIN)
        _write(self.project / "README.md", "consumer\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.seed_harness()
        served = self.write_vendor_marketplace()
        with GitHttpServer(served) as server:
            vendor_url = f"{server.url}/rh-vendor.git"
            if not self.apm_install(plugin):
                raise RuntimeError(self.evidence.get("apm_error", "apm install failed")[:200])
            self.records["apm_wrote"] = {
                "settings": json.loads(_read(self.settings_path()) or "{}"),
                "lock": _tail(
                    _read(self.project / "apm.lock.yaml")
                    + _read(self.home / ".apm" / "apm.lock.yaml"),
                    3000,
                ),
            }
            self.records["policy"] = self.managed.install(self.policy_payload(vendor_url))
            self.vendor_install(vendor_url)
            self.records["policy"]["harness_view"] = self.configured_view()
            for cache in CACHES:
                self.session(cache)

    def finish_cell(self, route: str, cache: str, version: str) -> dict:
        verdict, reason = self.verdict(route, cache)
        if self.policy_name in ALLOWLIST_POLICIES:
            running = self.records["sessions"].get(cache, {}).get("claude_version") or version
            reason = f"{reason} (claude {running})"
        cell = cell_id(self.harness, self.policy_name, route, self.scope, cache)
        result = {
            "cell": cell,
            "harness": self.harness,
            "env": f"strict-{self.policy_name}",
            "scope": self.scope,
            "fixture": self.fixture,
            "harness_version": version,
            "verdict": verdict,
            "reason": reason,
            "world": self.root.name,
            "apm_wrote": self.records["apm_wrote"],
            "policy": self.records["policy"],
            "session_loaded": self.records["sessions"].get(cache, {}),
            "evidence": self.evidence,
            "steps": self.steps,
            "packed_plugins": self.packed_plugins(),
        }
        _json(self.out / cell / "cell.json", result)
        return result
