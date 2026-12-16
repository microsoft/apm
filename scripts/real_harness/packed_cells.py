"""Packed-plugin cells (#5752): a harness loads what ``apm pack`` produced.

The cell writes the probe plugin as an APM project (its skill, a stdio MCP
server whose script ships inside the skill folder, and for the Claude format a
SessionStart hook; Agent Plugins v1 carries no hooks), packs
it with ``apm pack --format <claude-plugin|agent-plugin>`` from this checkout,
and installs that exact bundle. Everything after the install is the base
cell's: the same sessions, signals and verdict. The bundle's sha256 is the
cell's ``artifact``, so its evidence record (evidence_record.py) names the
bytes the harness loaded.

The artifact is built inside the job from this repository's code; the only
selector is ``RH_PACKED_ARTIFACT``, checked against ``packed_artifacts.json``.
A name outside that file fails the cell: no submitted file is ever installed.
"""

from __future__ import annotations

import hashlib
import json
import os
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


def selected_artifact(name: str | None) -> str:
    """The allowlisted artifact *name* (the default when unset); anything else raises."""
    chosen = name or "rh-probe"
    if chosen not in allowed_artifacts():
        raise ValueError(f"packed artifact {chosen!r} is not in {ALLOWLIST.name}")
    return chosen


def tree_digest(root: Path) -> str:
    """The sha256 of a bundle directory: every file's relative path and bytes, sorted."""
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = path.relative_to(root).as_posix().encode("utf-8")
        data = path.read_bytes()
        digest.update(len(rel).to_bytes(4, "big") + rel)
        digest.update(len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


class PackedCell(probe.Cell):
    """The base cell, installing the bundle ``apm pack`` made instead of the source tree."""

    def write_fixture(self) -> Path:
        name = selected_artifact(os.environ.get("RH_PACKED_ARTIFACT"))
        project = self.root / "src" / f"{probe.PLUGIN}-project"
        skill = project / ".apm" / "skills" / probe.SKILL
        probe._write(skill / "probe.js", probe._PROBE_JS)
        probe._write(
            skill / "SKILL.md",
            f"---\nname: {probe.SKILL}\ndescription: RH_PROBE_SKILL marker skill\n---\n\n"
            "Reply RH_PROBE.\n",
        )
        if not self.agent_plugin:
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
        probe._write(
            project / "apm.yml",
            f"name: {probe.PLUGIN}\nversion: 1.0.0\nlicense: MIT\n"
            f"description: real-harness probe\ntargets: [{target}]\n"
            f"dependencies:\n  apm: []\n  mcp:\n    - {json.dumps(server)}\n",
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
            "sha256": tree_digest(bundle),
            "format": self.fixture,
        }
        return bundle

    def apm_install(self, plugin: Path) -> bool:
        if self.evidence.get("apm_error"):
            return False
        if tree_digest(plugin) != self.evidence["artifact"]["sha256"]:
            # Only the bytes this cell packed are ever installed (#5752).
            self.evidence["apm_error"] = "the packed bundle changed before install"
            return False
        return super().apm_install(plugin)
