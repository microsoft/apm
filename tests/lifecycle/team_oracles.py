"""Oracles of the team world: what several developers sharing a project rely on (Refs #5955).

Each oracle carries a ``team.*`` id and raises one ``AssertionError`` in the
lifecycle shape (a ``"<id>:"`` header, one line per violation, then ``args=`` evidence),
so ``tests/lifecycle/known.py`` signatures match every violation line. Each has
a negative control in ``tests/lifecycle/test_team_world.py``. A law broken on main
is a forward property row bounded by a strict known cell (``team.harness_receives``).

Snapshots are ``Dev.snapshot()`` maps of ``{relative path: sha256}``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.team_world import LOCKFILE, Dev, harness_project_dir
from tests.utils.apm_lifecycle_runner import CommandResult

Snapshot = Mapping[str, str]
# A folder several targets share is never one developer's personal harness folder.
_SHARED_ROOTS = frozenset({".agents"})
_SOURCE_WORDS = ("apm.yml", "apm.lock.yaml", "--target", "auto-detect", "config", "personal")


def _fail(oracle: str, violations: list[str], evidence: object) -> None:
    if violations:
        lines = [f"{oracle}:", *(f"  {line}" for line in violations), f"args={evidence}"]
        raise AssertionError("\n".join(lines))


def changed(before: Snapshot, after: Snapshot) -> list[str]:
    """Paths added, removed or rewritten between two snapshots."""
    return sorted(path for path in {*before, *after} if before.get(path) != after.get(path))


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _roots(harnesses: Iterable[str]) -> set[str]:
    """Project folders the harnesses read, plus the shared skill folder they deploy to."""
    roots: set[str] = set()
    for harness in harnesses:
        roots.add(harness_project_dir(harness))
        skills = KNOWN_TARGETS[harness].primitives.get("skills")
        deploy_root = getattr(skills, "deploy_root", None) if skills is not None else None
        if deploy_root:
            roots.add(deploy_root)
    return roots


def team_lock_stable(before: bytes | None, after: bytes | None, *, who: str, args) -> None:
    """team.lock_team_stable: a developer's command leaves the team lockfile bytes unchanged."""
    violations = []
    if before != after:
        violations.append(
            f"{who} changed {LOCKFILE} ({'absent' if before is None else len(before)} -> "
            f"{'absent' if after is None else len(after)} bytes)"
        )
    _fail("team.lock_team_stable", violations, args)


def team_locks_agree(devs: Iterable[Dev], *, args) -> None:
    """team.lock_team_stable: every developer converged on byte-identical team lockfiles."""
    seen: dict[bytes | None, list[str]] = {}
    for dev in devs:
        seen.setdefault(dev.world.lock_bytes(dev), []).append(dev.name)
    violations = [] if len(seen) <= 1 else [f"lockfiles differ across: {sorted(seen.values())}"]
    _fail("team.lock_team_stable", violations, args)


def no_personal_files(dev: Dev, personal: Iterable[str], *, args) -> None:
    """team.no_personal_files: a personal harness's outputs never surface in git status."""
    roots = {harness_project_dir(h) for h in personal} - _SHARED_ROOTS
    violations = [
        f"{dev.name}: {line}"
        for line in dev.status()
        if any(_under(line[3:].strip('"'), root) for root in roots)
    ]
    _fail("team.no_personal_files", violations, args)


def selection_names_source(result: CommandResult, targets: Iterable[str], *, args) -> None:
    """team.selection_names_source: the output names each selected harness and where it came from."""
    output = f"{result.stdout}\n{result.stderr}"
    violations = [f"harness {t!r} not named" for t in targets if t not in output]
    if not any(word in output for word in _SOURCE_WORDS):
        violations.append(f"no selection source named (one of {list(_SOURCE_WORDS)})")
    _fail("team.selection_names_source", violations, args)


def ci_team_only(before: Snapshot, after: Snapshot, team: Iterable[str], *, args) -> None:
    """team.ci_team_only: a CI command writes only into the team targets' folders."""
    allowed = _roots(team)
    violations = [
        f"CI wrote {path}"
        for path in changed(before, after)
        if path != LOCKFILE and not any(_under(path, root) for root in allowed)
    ]
    if LOCKFILE in changed(before, after):
        violations.append(f"CI changed {LOCKFILE}")
    _fail("team.ci_team_only", violations, args)


def no_foreign_harness_writes(
    before: Snapshot, after: Snapshot, *, own: Iterable[str], team: Iterable[str], args
) -> None:
    """team.no_foreign_harness_writes: a command writes into a harness folder only for the
    developer's own harnesses or the team's targets."""
    selected = {*own, *team}
    allowed = _roots(selected)
    foreign = (
        {
            harness_project_dir(name)
            for name in KNOWN_TARGETS
            if name not in selected and harness_project_dir(name).startswith(".")
        }
        - allowed
        - _SHARED_ROOTS
    )
    violations = [
        f"wrote {path}"
        for path in changed(before, after)
        if any(_under(path, root) for root in foreign)
    ]
    _fail("team.no_foreign_harness_writes", violations, args)


def no_cross_dev_deletes(dev: Dev, *, args) -> None:
    """team.no_cross_dev_deletes: a command never deletes a file the team committed."""
    violations = [f"{dev.name}: {line}" for line in dev.status() if "D" in line[:2]]
    _fail("team.no_cross_dev_deletes", violations, args)


def harness_receives(dev: Dev, harness: str, skills: Iterable[str], *, args) -> None:
    """team.harness_receives: the developer's own harness can read each team skill."""
    roots = sorted(_roots([harness]))
    violations = [
        f"{dev.name}'s {harness} has no {name}/SKILL.md under {roots}"
        for name in skills
        if not any((dev.project / root / "skills" / name / "SKILL.md").is_file() for root in roots)
    ]
    _fail("team.harness_receives", violations, args)
