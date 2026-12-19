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


def selected_artifact(name: str | None) -> str:
    """The allowlisted artifact *name* (the default when unset); anything else raises."""
    chosen = name or "rh-probe"
    if chosen not in allowed_artifacts():
        raise ValueError(f"packed artifact {chosen!r} is not in {ALLOWLIST.name}")
    return chosen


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

    def verdict(self, sig: dict) -> tuple[str, str]:
        """A packed Claude plugin loads only when its skill loaded too (#5752), and at
        project scope only when ``claude plugin details`` lists it (#7186).

        The base cell requires the TUI skill signal only for the normal and
        worktree envs; a packed bundle proves all three: skill, hook and MCP. User
        scope is not listed by ``claude plugin details`` for any APM plugin, so the
        listing gates the project cells only.
        """
        verdict, reason = super().verdict(sig)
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
