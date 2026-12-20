"""Packed-plugin cells (#5752): a harness loads what ``apm pack`` produced.

The cell writes the probe plugin as an APM project (its skill, a stdio MCP
server whose script ships inside the skill folder, and for the Claude format a
SessionStart hook; Agent Plugins v1 carries no hooks), packs
it with ``apm pack --format <claude-plugin|agent-plugin>`` from this checkout,
and installs that exact bundle. Everything after the install is the base
cell's: the same sessions, signals and verdict. The bundle's sha256 is the
cell's ``artifact`` (the sha256 of the bundle's deterministic tar), so its evidence record (evidence_record.py) names the
bytes the harness loaded.

The artifact is built inside the job from this repository's code; the only
selector is ``RH_PACKED_ARTIFACT``, checked against ``packed_artifacts.json``.
A name outside that file fails the cell: no submitted file is ever installed.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

try:
    from . import probe
except ImportError:  # run as scripts/real_harness/probe.py
    import probe  # type: ignore[no-redef]

PACKED_ENVS = probe.PACKED_ENVS
ALLOWLIST = Path(__file__).with_name("packed_artifacts.json")


def allowed_artifacts() -> dict[str, dict]:
    """The packed artifacts a run may select, by name."""
    return json.loads(ALLOWLIST.read_text(encoding="utf-8"))["artifacts"]


def selected_artifact(name: str | None, fmt: str | None = None) -> str:
    """The allowlisted artifact *name* (the default when unset); anything else raises,
    as does a *fmt* the artifact is not allowlisted for."""
    chosen = name or "rh-probe"
    allowed = allowed_artifacts()
    if chosen not in allowed:
        raise ValueError(f"packed artifact {chosen!r} is not in {ALLOWLIST.name}")
    if fmt is not None and fmt not in allowed[chosen].get("formats", ()):
        raise ValueError(f"packed artifact {chosen!r} has no {fmt} format")
    return chosen


# #7186: which signals each artifact can produce. The frontmatter hook runs only while
# its skill runs, which needs a model turn the harness never completes (a closed
# ANTHROPIC_BASE_URL), so that artifact proves the hook by where it lands: the hooked
# SKILL.md inside the plugin root Claude loads, where ${CLAUDE_PLUGIN_ROOT} resolves.
_CARRIES_HOOK_FILE = frozenset({"rh-probe"})
_CARRIES_MCP = frozenset({"rh-probe", "rh-probe-fm"})
_FRONTMATTER_HOOK = (
    'hooks:\n  PreToolUse:\n    - matcher: "*"\n      hooks:\n'
    "        - type: command\n"
    f"          command: ${{CLAUDE_PLUGIN_ROOT}}/skills/{probe.SKILL}/hook.sh\n"
)


def bundle_digest(bundle: Path, tars: Path) -> str:
    """The sha256 of the bundle's deterministic tar, written to *tars* (evidence_record).

    *tars* lies outside the bundle's own folder: a cell deletes that folder after a
    successful install, and the tar is the file the attestation is verified on.
    """
    try:
        from . import evidence_record
    except ImportError:  # run as scripts/real_harness/probe.py
        import evidence_record  # type: ignore[no-redef]
    tars.mkdir(parents=True, exist_ok=True)
    return evidence_record.bundle_tar(bundle, tars / f"{bundle.name}.tar")


class PackedCell(probe.Cell):
    """The base cell, installing the bundle ``apm pack`` made instead of the source tree."""

    @property
    def tars(self) -> Path:
        """Where the attested tar is kept: beside ``dist/``, which ``execute`` deletes."""
        return self.root / "packed"

    def write_fixture(self) -> Path:
        name = selected_artifact(os.environ.get("RH_PACKED_ARTIFACT"))
        self.artifact = name
        project = self.root / "src" / f"{probe.PLUGIN}-project"
        try:
            selected_artifact(name, self.fixture)
        except ValueError as error:
            # An artifact without this cell's format is an ERROR cell, not a crash.
            self.evidence["apm_error"] = str(error)
            return project
        skill = project / ".apm" / "skills" / probe.SKILL
        if name in _CARRIES_MCP:
            probe._write(skill / "probe.js", probe._PROBE_JS)
        hooks = ""
        if name == "rh-probe-fm" and not self.agent_plugin:
            # Agent Plugins v1 carries no hooks: that form is the skill and MCP server.
            hooks = _FRONTMATTER_HOOK
            probe._write(skill / "hook.sh", f"#!/bin/sh\necho PreToolUse >> '{self.hook_marker}'\n")
            (skill / "hook.sh").chmod(0o755)
        probe._write(
            skill / "SKILL.md",
            f"---\nname: {probe.SKILL}\ndescription: RH_PROBE_SKILL marker skill\n{hooks}---\n\n"
            "Reply RH_PROBE.\n",
        )
        if not self.agent_plugin and name in _CARRIES_HOOK_FILE:
            # Agent Plugins v1 carries no hooks (apm pack refuses them); the base
            # verdict requires the hook only for Claude-format plugins.
            hook_cmd = f"echo SessionStart >> '{self.hook_marker}'"
            probe._json(
                project / ".apm" / "hooks" / "start.json",
                {
                    "hooks": {
                        "SessionStart": [{"hooks": [{"type": "command", "command": hook_cmd}]}]
                    }
                },
            )
        script = (
            str(self.home / ".agents" / "plugins" / probe.PLUGIN / "skills" / probe.SKILL)
            + "/probe.js"
            if self.agent_plugin
            else f"${{CLAUDE_PLUGIN_ROOT}}/skills/{probe.SKILL}/probe.js"
        )
        # Bundles are target-agnostic: the install decides where files land.
        target = "claude"
        server = {
            "name": probe.MCP,
            "registry": False,
            "transport": "stdio",
            "command": "node",
            "args": [script, str(self.mcp_marker)],
        }
        mcp = f"  mcp:\n    - {json.dumps(server)}\n" if name in _CARRIES_MCP else ""
        probe._write(
            project / "apm.yml",
            f"name: {probe.PLUGIN}\nversion: 1.0.0\nlicense: MIT\n"
            f"description: real-harness probe\ntargets: [{target}]\n"
            f"dependencies:\n  apm: []\n{mcp}",
        )
        dist = self.root / "dist"
        apm = os.environ.get("APM_BIN", "apm")
        # apm pack packs from the lockfile: resolve the source project first.
        self.run("apm-pack-resolve", [apm, "install", "--no-policy"], project)
        proc = self.run(
            "apm-pack", [apm, "pack", "--format", self.fixture, "-o", str(dist)], project
        )
        bundles = sorted(p for p in dist.glob(f"{probe.PLUGIN}-*") if p.is_dir())
        if proc.returncode != 0 or len(bundles) != 1:
            self.evidence["apm_error"] = f"apm pack exit {proc.returncode}: " + probe._tail(
                proc.stdout + proc.stderr, 1500
            )
            return project
        bundle = bundles[0]
        self.evidence["artifact"] = {
            "name": name,
            "sha256": bundle_digest(bundle, self.tars),
            "file": f"{bundle.name}.tar",
            "format": self.fixture,
        }
        return bundle

    def apm_install(self, plugin: Path) -> bool:
        if self.evidence.get("apm_error"):
            return False
        # The candidate is hashed apart: a refused bundle never overwrites the saved
        # tar, which must still verify against the recorded digest (#5752).
        with tempfile.TemporaryDirectory() as scratch:
            candidate = bundle_digest(plugin, Path(scratch))
        if candidate != self.evidence["artifact"]["sha256"]:
            # Only the bytes this cell packed are ever installed (#5752).
            self.evidence["apm_error"] = "the packed bundle changed before install"
            return False
        return super().apm_install(plugin)

    def plugin_root(self) -> Path:
        """The root APM deploys the native plugin to at this cell's scope."""
        base = self.home if self.scope == "user" else self.install_root
        return base / ".agents" / "plugins" / probe.PLUGIN

    def signals(self) -> dict:
        sig = super().signals()
        if getattr(self, "artifact", "rh-probe") == "rh-probe-fm" and not self.agent_plugin:
            skill = self.plugin_root() / "skills" / probe.SKILL
            text = probe._read(skill / "SKILL.md")
            sig["frontmatter_hook_in_root"] = (
                "PreToolUse:" in text
                and f"${{CLAUDE_PLUGIN_ROOT}}/skills/{probe.SKILL}/hook.sh" in text
                and (skill / "hook.sh").is_file()
            )
        return sig

    def artifact_verdict(self, sig: dict) -> tuple[str, str]:
        """#7186: the verdict for an artifact without the probe's full signal set: the
        skill always, the MCP server and the frontmatter hook's placement when it
        carries them, and the project listing for Claude."""
        required = {"tui_skill" if self.harness == "claude" else "skill_listed": None}
        if self.artifact in _CARRIES_MCP:
            required.update(mcp_initialized=None, mcp_tools_listed=None)
        if self.artifact == "rh-probe-fm" and not self.agent_plugin:
            required["frontmatter_hook_in_root"] = None
        if self.harness == "claude" and self.scope == "project":
            required["details_listed"] = None
        missing = [key for key in required if not sig.get(key)]
        if not missing:
            return "LOADS", ", ".join(k for k, v in sig.items() if v)
        partial = any(sig.get(key) for key in required)
        return ("PARTIAL" if partial else "DOES NOT LOAD"), "missing: " + ", ".join(missing)

    def verdict(self, sig: dict) -> tuple[str, str]:
        """A packed Claude plugin loads only when its skill loaded too (#5752), and at
        project scope only when ``claude plugin details`` lists it (#7186).

        The base cell requires the TUI skill signal only for the normal and
        worktree envs; a packed bundle proves all three: skill, hook and MCP. User
        scope is not listed by ``claude plugin details`` for any APM plugin, so the
        listing gates the project cells only.
        """
        verdict, reason = super().verdict(sig)
        if getattr(self, "artifact", "rh-probe") != "rh-probe" and verdict not in (
            "ERROR",
            "BLOCKED",
        ):
            return self.artifact_verdict(sig)
        if verdict == "LOADS" and self.harness == "claude" and not sig.get("tui_skill"):
            return "PARTIAL", "missing: tui_skill (the packed skill did not load)"
        if (
            verdict == "LOADS"
            and self.harness == "claude"
            and self.scope == "project"
            and not sig.get("details_listed")
        ):
            return "PARTIAL", "missing: details_listed (claude plugin details does not list it)"
        return verdict, reason
