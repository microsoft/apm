"""Oracles of the team world: what several developers sharing a project rely on (Refs #5955).

Each oracle carries its #5955 record id (``lock.*``, ``git.*``, ``selection.*``,
``ci.*`` or ``team.*``) and raises one ``AssertionError`` in the lifecycle shape (a ``"<id>:"`` header, one line per violation, then ``args=`` evidence),
so ``tests/lifecycle/known.py`` signatures match every violation line. Each has
a negative control in ``tests/lifecycle/test_team_world.py``. A law broken on main
is a forward property row bounded by a strict known cell (``team.harness_receives``).

Snapshots are ``Dev.snapshot()`` maps of ``{relative path: sha256}``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from apm_cli.core.deployment_ledger import LOCAL_STATE_DIR
from apm_cli.integration.targets import KNOWN_TARGETS, target_compile_family
from apm_cli.lens.readers.records import READERS
from tests.lifecycle.team_world import LOCKFILE, Dev
from tests.utils.apm_lifecycle_runner import CommandResult

Snapshot = Mapping[str, str]
# Project-root files one harness owns beside its folders, mirroring where the client
# adapters write (adapters/client/opencode.py: opencode.json; the vscode adapter:
# .vscode/mcp.json; compile: CLAUDE.md, GEMINI.md).
_ROOT_FILES = {
    "claude": ("CLAUDE.md",),
    "copilot": (".vscode/mcp.json",),
    "gemini": ("GEMINI.md",),
    "opencode": ("opencode.json", "opencode.jsonc"),
}
# Workspace-root files several harnesses read: no harness is credited or blamed for
# them, but a team target that writes one may. .mcp.json is the project MCP file of
# the claude and copilot adapters (adapters/client/claude.py, copilot_project.py);
# AGENTS.md is the compile output of the "agents" and "vscode" families
# (compilation/agents_compiler.py).
_SHARED_FILES = {
    ".mcp.json": lambda harness: harness in ("claude", "copilot"),
    "AGENTS.md": lambda harness: (
        target_compile_family(KNOWN_TARGETS[harness]) in ("agents", "vscode")
    ),
}
# The target-selection diagnostic: "[i] Targets: claude, cursor  (source: apm.yml)".
_SELECTION = re.compile(r"Targets:\s*(?P<names>[^(\n]*?)\s*\(source:\s*(?P<source>[^)\n]+)\)")


def _fail(oracle: str, violations: list[str], evidence: object) -> None:
    if violations:
        lines = [f"{oracle}:", *(f"  {line}" for line in violations), f"args={evidence}"]
        raise AssertionError("\n".join(lines))


def changed(before: Snapshot, after: Snapshot) -> list[str]:
    """Paths added, removed or rewritten between two snapshots."""
    return sorted(path for path in {*before, *after} if before.get(path) != after.get(path))


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _project_root(harness: str) -> str | None:
    """The project folder *harness* deploys into; None for an external locator (cowork://)."""
    target = KNOWN_TARGETS[harness]
    return None if target.external_locator_encoder is not None else target.root_dir


def _roots(harnesses: Iterable[str]) -> set[str]:
    """Project folders the harnesses own: their own folder, plus only the mapped subtree
    of a shared folder they deploy into (cursor owns .agents/skills, not .agents)."""
    roots: set[str] = set()
    for harness in harnesses:
        root = _project_root(harness)
        if root is not None:
            roots.add(root)
        for primitive in KNOWN_TARGETS[harness].primitives.values():
            if primitive.deploy_root:
                roots.add(f"{primitive.deploy_root}/{primitive.subdir}")
    return roots


def _owned(harnesses: Iterable[str]) -> tuple[set[str], set[str]]:
    """The one path model of the team oracles: (folders, root files) the harnesses own."""
    names = list(harnesses)
    return _roots(names), {path for name in names for path in _ROOT_FILES.get(name, ())}


def _in(path: str, owned: tuple[set[str], set[str]]) -> bool:
    folders, files = owned
    return path in files or any(_under(path, folder) for folder in folders)


def _only(path: str, owned, other) -> bool:
    """*path* is in *owned* and not in *other*; path-level, so overlapping roots
    (antigravity's .agents around cursor's .agents/skills) subtract correctly."""
    return _in(path, owned) and not _in(path, other)


def _skill_dirs(harness: str) -> list[str]:
    """Where *harness* reads a project skill folder from: the reader catalog
    (lens/readers/records.py), else the target catalog's deploy folder."""
    record = READERS.get(harness)
    read = (
        []
        if record is None
        else [
            s.path_template for s in record.sources if s.kind == "skills" and s.scope == "project"
        ]
    )
    if read:
        return read
    target = KNOWN_TARGETS[harness]
    skills = target.primitives.get("skills")
    if skills is None:
        return []
    return [f"{skills.deploy_root or target.root_dir}/{skills.subdir}"]


def team_lock_stable(before: bytes | None, after: bytes | None, *, who: str, args) -> None:
    """lock.team_stable: a developer's command leaves the team lockfile bytes unchanged."""
    violations = []
    if before != after:
        violations.append(
            f"{who} changed {LOCKFILE} ({'absent' if before is None else len(before)} -> "
            f"{'absent' if after is None else len(after)} bytes)"
        )
    _fail("lock.team_stable", violations, args)


def team_locks_agree(devs: Iterable[Dev], *, args) -> None:
    """lock.team_stable: every developer converged on byte-identical team lockfiles."""
    seen: dict[bytes | None, list[str]] = {}
    for dev in devs:
        seen.setdefault(dev.world.lock_bytes(dev), []).append(dev.name)
    violations = [] if len(seen) <= 1 else [f"lockfiles differ across: {sorted(seen.values())}"]
    _fail("lock.team_stable", violations, args)


def no_personal_files(dev: Dev, personal: Iterable[str], *, team: Iterable[str] = (), args) -> None:
    """git.no_personal_files: a personal harness's outputs never surface in git status.

    A personal harness's folders include the shared skill folder it deploys to,
    unless a team target deploys there too (those are team outputs).
    """
    mine, shared = _owned(personal), _owned(team)
    violations = [
        f"{dev.name}: {line}" for line in dev.status() if _only(line[3:].strip('"'), mine, shared)
    ]
    _fail("git.no_personal_files", violations, args)


def guarded_cross_read(dev: Dev, written: Iterable[str], *, args) -> None:
    """ownership.guarded_cross_read (#5955 D1): a personal file written to a folder a team
    harness also reads stays out of git (excluded, never in ``git status``) and out of
    the team lockfile, so nothing reaches a teammate."""
    lock = (dev.world.lock_bytes(dev) or b"").decode("utf-8", "replace")
    status = {line[3:].strip('"') for line in dev.status()}
    violations = []
    for path in written:
        if not (dev.project / path).is_file():
            violations.append(f"{path}: not written")
        if dev.git("check-ignore", "-q", path, check=False).returncode != 0:
            violations.append(f"{path}: not excluded from git")
        if path in status:
            violations.append(f"{path}: in git status")
        if path in lock:
            violations.append(f"{path}: recorded in {LOCKFILE}")
    _fail("ownership.guarded_cross_read", violations, args)


def selection_names_source(result: CommandResult, targets: Iterable[str], *, args) -> None:
    """selection.names_source: the target-selection line names each selected harness
    (as a whole name) together with where the selection came from."""
    lines = list(_SELECTION.finditer(f"{result.stdout}\n{result.stderr}"))
    named = {n for m in lines for n in re.split(r"[,\s]+", m["names"]) if n}
    violations = [] if lines else ["no 'Targets: ... (source: ...)' line"]
    violations += [f"harness {t!r} not named" for t in targets if lines and t not in named]
    _fail("selection.names_source", violations, args)


def ci_team_only(before: Snapshot, after: Snapshot, team: Iterable[str], *, args) -> None:
    """ci.team_only: a CI command writes only into the team targets' folders and
    the shared root files a team target writes."""
    names = list(team)
    folders, files = _owned(names)
    files |= {path for path, writes in _SHARED_FILES.items() if any(map(writes, names))}
    violations = [
        f"CI wrote {path}"
        for path in changed(before, after)
        if path != LOCKFILE
        and not _under(path, LOCAL_STATE_DIR)
        and not _in(path, (folders, files))
    ]
    if LOCKFILE in changed(before, after):
        violations.append(f"CI changed {LOCKFILE}")
    _fail("ci.team_only", violations, args)


def no_foreign_harness_writes(
    before: Snapshot, after: Snapshot, *, own: Iterable[str], team: Iterable[str], args
) -> None:
    """team.no_foreign_harness_writes: a command writes into a harness folder only for the
    developer's own harnesses or the team's targets."""
    selected = {*own, *team}
    foreign = _owned(name for name in KNOWN_TARGETS if name not in selected)
    mine = _owned(selected)
    violations = [f"wrote {path}" for path in changed(before, after) if _only(path, foreign, mine)]
    _fail("team.no_foreign_harness_writes", violations, args)


def no_cross_dev_deletes(dev: Dev, *, args) -> None:
    """team.no_cross_dev_deletes: a command never deletes a file the team committed."""
    violations = [f"{dev.name}: {line}" for line in dev.status() if "D" in line[:2]]
    _fail("team.no_cross_dev_deletes", violations, args)


def harness_receives(dev: Dev, harness: str, skills: Iterable[str], *, args) -> None:
    """team.harness_receives: the developer's own harness can read each team skill."""
    dirs = _skill_dirs(harness)
    violations = [
        f"{dev.name}'s {harness} has no {name}/SKILL.md under {dirs}"
        for name in skills
        if not any((dev.project / folder / name / "SKILL.md").is_file() for folder in dirs)
    ]
    _fail("team.harness_receives", violations, args)
