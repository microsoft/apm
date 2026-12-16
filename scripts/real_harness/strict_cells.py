"""#5750: strict-mode cells. Does a harness load APM's plugin under its managed settings?

An organization restricts plugins through a root-owned managed-settings file
that Claude Code and Copilot CLI read on Linux (``POLICY_FILES``). Each cell
writes one policy, installs the probe plugin through one route, then runs two
sessions in the same HOME: ``cold`` (the first session) and ``warm`` (a later
one). Policies:

* ``permissive``: a managed file with no plugin restriction (``{}``);
* ``remote-only``: ``strictKnownMarketplaces`` admits only a remote git
  marketplace, not APM's local ``directory`` marketplace;
* ``disabled``: ``enabledPlugins`` turns APM's plugin off (written after the
  install, because the marketplace name exists only then).

Routes: ``apm`` (``apm install``) and ``vendor``, the positive control: the
same plugin bytes from a git marketplace the remote-only list admits, installed
the harness's own documented way. Claude: ``claude plugin marketplace add`` and
``claude plugin install --scope``. Copilot user scope: ``copilot plugin
marketplace add`` and ``copilot plugin install`` (no scope flag); Copilot
project scope: the marketplace and plugin declared in
``.github/copilot/settings.json``. The git URL never leaves the machine: the
sandbox HOME's gitconfig rewrites it to a local bare repository.

Each cell.json records three things separately: ``apm_wrote`` (what the
install route changed), ``policy`` (the managed file, its owner and mode, and
what the harness said about it) and ``loaded`` (the session signals).

Writing under /etc needs root. The probe refuses unless
``RH_WRITE_MANAGED_SETTINGS=1`` (set only by the CI job or a container) and
refuses to replace a managed file it did not write; it removes its own file
when the cell ends.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

try:
    from . import probe
except ImportError:  # run as a script: scripts/real_harness is on sys.path
    import probe  # type: ignore[no-redef]

POLICY_FILES = {
    "claude": Path("/etc/claude-code/managed-settings.json"),
    "copilot": Path("/etc/github-copilot/managed-settings.json"),
}
STRICT_ENVS = probe.STRICT_ENVS
CACHES = ("cold", "warm")
OPT_IN = "RH_WRITE_MANAGED_SETTINGS"
VENDOR_URL = "https://git.rh-probe.invalid/vendor.git"
VENDOR_MARKET = "rh-vendor"
# Harness output lines that name the managed policy.
_POLICY_WORDS = ("strictKnownMarketplaces", "managed", "not allowed", "blocked by")
# The named report apm install and apm audit print when the policy blocks APM's
# marketplace (#6411, native_plugins/claude_managed_policy.marketplace_policy_warnings).
APM_REPORT = "Claude Code will not load"


def _tree(root: Path, skip: tuple[Path, ...] = ()) -> dict[str, str]:
    """sha256 per file under *root*, skipping *skip* subtrees and .git."""
    found: dict[str, str] = {}
    if not root.is_dir():
        return found
    for path in sorted(root.rglob("*")):
        if not path.is_file() or ".git" in path.relative_to(root).parts:
            continue
        if any(path.is_relative_to(s) for s in skip):
            continue
        found[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def changed(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Paths added or modified between two ``_tree`` snapshots."""
    return sorted(p for p, digest in after.items() if before.get(p) != digest)


def policy_payload(policy: str, market: str) -> dict:
    if policy == "remote-only":
        return {"strictKnownMarketplaces": [{"source": "git", "url": VENDOR_URL}]}
    if policy == "disabled":
        return {"enabledPlugins": {f"{probe.PLUGIN}@{market}": False}}
    return {}


def strict_verdict(harness: str, sig: dict, evidence: dict, *, hook: bool) -> tuple[str, str]:
    """LOADS only on runtime proof; a session that never started is never DOES NOT LOAD."""
    if evidence.get("apm_error"):
        return "ERROR", "apm install: " + evidence["apm_error"].splitlines()[0][:160]
    if evidence.get("route_error"):
        return "ERROR", evidence["route_error"][:200]
    if evidence.get("policy_error"):
        return "ERROR", evidence["policy_error"][:200]
    runtime = {
        "mcp_initialized": sig["mcp_initialized"],
        "mcp_tools_listed": sig["mcp_tools_listed"],
    }
    if hook:
        runtime["hook_fired"] = sig["hook_fired"]
    if harness == "claude":
        runtime["init_plugin"] = bool(sig.get("init_plugin"))
        runtime["init_skill"] = bool(sig.get("init_skill"))
    # Copilot: `copilot skill list` lists a plugin skill that did not load (1.0.122, a
    # skipped or disabled plugin), so only session evidence counts; never a listing.
    if all(runtime.values()):
        return "LOADS", ", ".join(k for k, v in sig.items() if v)
    output = evidence.get("headless_tail", "")
    auth = next((m for m in probe._AUTH_BLOCKERS if m in output), None)
    present = ", ".join(k for k, v in sig.items() if v) or "none"
    if auth:
        return "BLOCKED", f"harness auth failed ({auth}); partial: {present}"
    if evidence.get("blocked"):
        return "BLOCKED", f"{evidence['blocked']}; partial: {present}"
    if harness == "claude" and "init" not in evidence:
        return "ERROR", "claude -p emitted no init event, so the session never started"
    missing = "missing: " + ", ".join(k for k, v in runtime.items() if not v)
    return ("PARTIAL" if any(runtime.values()) else "DOES NOT LOAD"), missing


# A policy may block the plugin, so the reply that proves an authenticated Copilot
# session must not depend on the plugin loading (#5750).
NO_TOOL = "RH_NO_TOOL"
STRICT_PROMPT = (
    "If you have an MCP tool named rh_probe_tool, call it exactly once and reply with the "
    f"exact text it returned. Otherwise reply with the single word {NO_TOOL}."
)


def session_authenticated(output: str) -> bool:
    """A model reply exists, whether or not the plugin's tool was there to call."""
    return "RH_PROBE_TOOL_OK" in output or NO_TOOL in output


class StrictCell(probe.Cell):
    """One (harness, policy, route, scope) cell; ``execute`` returns its cold and warm rows."""

    session_prompt = STRICT_PROMPT

    def __init__(self, out: Path, harness: str, env: str, scope: str) -> None:
        super().__init__(out, harness, env, scope)
        rest = env.removeprefix("strict-")
        self.policy, self.route = rest.rsplit("-", 1)
        # The vendor route installs a marketplace plugin, never an Agent Plugin.
        self.agent_plugin = self.agent_plugin and self.route == "apm"
        self.policy_path = POLICY_FILES[harness]
        self.wrote_policy = False

    # -- managed policy -----------------------------------------------------

    def write_policy(self, payload: dict, when: str) -> bool:
        record = {"path": str(self.policy_path), "payload": payload, "written": when}
        self.evidence["policy"] = record
        if os.environ.get(OPT_IN) != "1":
            self.evidence["policy_error"] = (
                f"refusing to write {self.policy_path} without {OPT_IN}=1 (CI runner or container only)"
            )
            return False
        # lexists: a dangling symlink is someone's managed file too; never replace it.
        if os.path.lexists(self.policy_path) and not self.wrote_policy:
            self.evidence["policy_error"] = (
                f"{self.policy_path} already exists and this cell did not write it"
            )
            return False
        staged = self.root / "managed-settings.json"
        probe._json(staged, payload)
        argv = ["sudo", "-n", "install", "-D", "-o", "root", "-g", "root", "-m", "0644"]
        proc = self.run("policy-write", [*argv, str(staged), str(self.policy_path)], self.root)
        if proc.returncode != 0:
            self.evidence["policy_error"] = (
                f"sudo install exit {proc.returncode}: {proc.stderr[:160]}"
            )
            return False
        self.wrote_policy = True
        stat = self.policy_path.stat()
        record.update(owner_uid=stat.st_uid, mode=oct(stat.st_mode & 0o777))
        record["bytes_match"] = self.policy_path.read_bytes() == staged.read_bytes()
        return True

    def remove_policy(self) -> None:
        if self.wrote_policy:
            self.run("policy-remove", ["sudo", "-n", "rm", "-f", str(self.policy_path)], self.root)
            self.wrote_policy = False

    def policy_mentions(self, text: str) -> list[str]:
        clean = probe._ANSI.sub("", text)
        return [
            line.strip() for line in clean.splitlines() if any(w in line for w in _POLICY_WORDS)
        ]

    # -- install routes -------------------------------------------------------

    def snapshot(self) -> dict[str, dict[str, str]]:
        return {"home": _tree(self.home), "project": _tree(self.project)}

    def vendor_install(self, plugin: Path) -> bool:
        """The same plugin bytes, through the harness's own documented route."""
        market = self.root / "vendor" / "market"
        shutil.copytree(plugin, market / probe.PLUGIN)
        probe._json(
            market / ".claude-plugin" / "marketplace.json",
            {
                "name": VENDOR_MARKET,
                "owner": {"name": "rh"},
                "plugins": [{"name": probe.PLUGIN, "source": f"./{probe.PLUGIN}"}],
            },
        )
        bare = self.root / "vendor" / "vendor.git"
        for label, argv in (
            ("vendor-init", ["git", "init", "-q", "-b", "main", str(market)]),
            ("vendor-add", ["git", "-C", str(market), "add", "-A"]),
            ("vendor-commit", ["git", "-C", str(market), "commit", "-q", "-m", "v1"]),
            ("vendor-bare", ["git", "clone", "-q", "--bare", str(market), str(bare)]),
            (
                "vendor-insteadof",
                [
                    "git",
                    "config",
                    "--file",
                    str(self.home / ".gitconfig"),
                    f"url.file://{bare}.insteadOf",
                    VENDOR_URL,
                ],
            ),
        ):
            if self.run(label, argv, self.root).returncode != 0:
                self.evidence["route_error"] = f"vendor fixture step {label} failed"
                return False
        enable = f"{probe.PLUGIN}@{VENDOR_MARKET}"
        if self.harness == "copilot" and self.scope == "project":
            # Copilot's plugin commands take no scope; a repository declares them.
            probe._json(
                self.project / ".github" / "copilot" / "settings.json",
                {
                    "extraKnownMarketplaces": {
                        VENDOR_MARKET: {"source": {"source": "git", "url": VENDOR_URL}}
                    },
                    "enabledPlugins": {enable: True},
                },
            )
            return True
        scope = ["--scope", self.scope] if self.harness == "claude" else []
        h = self.harness
        outputs = []
        for label, argv in (
            ("vendor-mkt-add", [h, "plugin", "marketplace", "add", VENDOR_URL, *scope]),
            ("vendor-install", [h, "plugin", "install", enable, *scope]),
        ):
            proc = self.run(label, argv, self.project, timeout=180)
            outputs.append(proc.stdout + proc.stderr)
            if proc.returncode != 0:
                self.evidence["route_error"] = f"{label} exit {proc.returncode}: " + probe._tail(
                    probe._ANSI.sub("", outputs[-1]), 300
                )
                return False
        self.evidence["vendor_output"] = probe._tail("\n".join(outputs), 2000)
        return True

    def apm_reports(self) -> dict:
        """How often apm install and apm audit name the blocking policy, and audit's exit.

        The report is advisory: it never changes either exit code (#6411 record).
        """
        apm = os.environ.get("APM_BIN", "apm")
        workspace = self.home / ".apm" if self.scope == "user" else self.install_root
        audit = self.run("apm-audit", [apm, "audit"], workspace)
        said = audit.stdout + audit.stderr
        self.evidence["apm_audit_tail"] = probe._tail(said, 2000)
        return {
            "install": self.evidence.get("apm_install_tail", "").count(APM_REPORT),
            "audit": said.count(APM_REPORT),
            "audit_rc": audit.returncode,
        }

    def install(self, plugin: Path) -> bool:
        before = self.snapshot()
        ok = self.apm_install(plugin) if self.route == "apm" else self.vendor_install(plugin)
        after = self.snapshot()
        settings = {
            name: probe._read(path)
            for name, path in (
                ("project_claude", self.project / ".claude" / "settings.json"),
                ("project_copilot", self.project / ".github" / "copilot" / "settings.json"),
                ("home_claude", self.home / ".claude" / "settings.json"),
                ("home_copilot", self.home / ".copilot" / "settings.json"),
            )
            if path.is_file()
        }
        output = self.evidence.get("apm_install_tail", "") + self.evidence.get("vendor_output", "")
        self.evidence["apm_wrote"] = {
            "route": self.route,
            "exit_ok": ok,
            "home": changed(before["home"], after["home"]),
            "project": changed(before["project"], after["project"]),
            "settings": settings,
            "policy_lines": self.policy_mentions(output),
        }
        if ok and self.route == "apm":
            self.evidence["apm_reports"] = self.apm_reports()
        return ok

    # -- driver -------------------------------------------------------------

    def session(self, cache: str, base: dict) -> dict:
        self.evidence = json.loads(json.dumps(base))
        cwd = self.project
        self.reset_markers()
        self.list_probes(cwd)
        self.evidence["list_mcp_marker"] = probe._read(self.mcp_marker)
        self.reset_markers()
        self.headless(cwd)
        sig = self.signals()
        if self.harness == "copilot":
            sig["session_authenticated"] = session_authenticated(
                self.evidence.get("headless_tail", "")
            )
        verdict, reason = strict_verdict(
            self.harness, sig, self.evidence, hook=not self.agent_plugin
        )
        said = "\n".join(self.evidence.get("lists", {}).values()) + self.evidence.get(
            "headless_tail", ""
        )
        self.evidence.setdefault("policy", {})["harness_lines"] = self.policy_mentions(said)
        return self.row(cache, verdict, reason, sig)

    def row(self, cache: str, verdict: str, reason: str, sig: dict) -> dict:
        result = {
            "cell": f"{self.id}-{cache}",
            "harness": self.harness,
            "env": self.env,
            "scope": self.scope,
            "cache": cache,
            "fixture": self.fixture,
            "harness_version": self.harness_version(),
            "verdict": verdict,
            "reason": reason,
            "apm_wrote": self.evidence.get("apm_wrote"),
            "apm_reports": self.evidence.get("apm_reports"),
            "policy": self.evidence.get("policy"),
            "loaded": sig,
            "signals": sig,
            "evidence": self.evidence,
            "steps": self.steps,
            "hook_marker": probe._read(self.hook_marker),
            "mcp_marker": probe._read(self.mcp_marker),
        }
        probe._json(self.root / cache / "cell.json", result)
        return result

    def execute(self) -> list[dict]:  # type: ignore[override]
        try:
            return self._execute()
        finally:
            self.remove_policy()
            self.drop_harness_cache()

    def _execute(self) -> list[dict]:
        plugin = self.write_fixture()
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", probe.ORIGIN)
        probe._write(self.project / "README.md", "consumer\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.seed_harness()
        if self.policy != "disabled" and not self.write_policy(
            policy_payload(self.policy, ""), "before install"
        ):
            return [
                self.row(c, *strict_verdict(self.harness, {}, self.evidence, hook=False), {})
                for c in CACHES
            ]
        if not self.install(plugin):
            verdict = strict_verdict(self.harness, {}, self.evidence, hook=False)
            return [self.row(c, *verdict, {}) for c in CACHES]
        if self.policy == "disabled" and not self.write_policy(
            policy_payload(self.policy, self.marketplace()), "after install"
        ):
            verdict = strict_verdict(self.harness, {}, self.evidence, hook=False)
            return [self.row(c, *verdict, {}) for c in CACHES]
        base = json.loads(json.dumps(self.evidence))
        rows = []
        for cache in CACHES:
            if cache != CACHES[0] and self.route == "apm":
                # A later install and audit report again on their own (a repeat-install
                # fast path must not drop the warning), never reusing the first run's;
                # the session evidence starts from the install, never the earlier session.
                self.evidence = json.loads(json.dumps(base))
                self.evidence["apm_reports"] = None
                if self.apm_install(plugin):
                    self.evidence["apm_reports"] = self.apm_reports()
                base = json.loads(json.dumps(self.evidence))
            rows.append(self.session(cache, base))
        return rows
