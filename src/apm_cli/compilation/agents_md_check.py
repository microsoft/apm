"""Whether the APM-owned AGENTS.md content is current (#6981 part 3).

One dry-run compile plans the exact bytes ``apm compile`` would write for every
AGENTS.md the team's targets read; this module compares them with the files on
disk. Only APM-owned content is judged: a generated file, or the managed section
between its markers. A hand-written AGENTS.md without markers is never planned by
the compiler, so it is never judged or touched. ``apm compile --check`` and
``apm audit --ci`` both call :func:`agents_md_drift`, so the two never disagree.

cost: one dry-run compile per call (primitive discovery plus rendering, no
write), and one read per planned AGENTS.md.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

# Lines that do not describe the team's rules: the APM version that compiled the
# file and the content hash of the rest (a dry run plans its placeholder), so a CI
# on another APM version agrees.
_VOLATILE_LINE = re.compile(
    r"^<!-- (?:APM Version: [^\n]*|Build ID: (?:[0-9a-f]{12}|__BUILD_ID__)) -->\n", re.M
)


@dataclass(frozen=True)
class Drift:
    """One committed APM-owned AGENTS.md that ``apm compile`` would change."""

    path: Path


def _normalized(text: str) -> str:
    return _VOLATILE_LINE.sub("", text.replace("\r\n", "\n"))


def team_compile_target(project_root: Path, targets: Iterable[object]) -> object | None:
    """The compile families plain ``apm compile`` uses for the team's *targets*.

    *targets* are the team's target profiles or names (declared, or inferred
    when ``targets:`` is omitted). A declared empty list keeps the harness-neutral
    AGENTS.md (OpenAPM 0.1.105). ``None`` when no team target reads AGENTS.md.
    """
    from ..core.target_catalog import get_target_capability
    from ..core.target_detection import read_manifest_target, should_compile_agents_md

    families: set[str] = set()
    for target in targets:
        name = str(getattr(target, "name", target))
        try:
            family = get_target_capability(name).compile_family
        except KeyError:
            family = None
        if family:
            families.add(family)
    if not families and read_manifest_target(project_root) == []:
        families.add("agents")
    compile_target = frozenset(families)
    return compile_target if families and should_compile_agents_md(compile_target) else None


def _planned_agents_md(
    project_root: Path, compile_target: object, **overrides: object
) -> dict[Path, str]:
    """Path -> the exact bytes ``apm compile`` writes, from one dry-run compile
    (*overrides*: the compile options of another run, e.g. ``single_agents``).

    Read from the compiler's dry-run plan (``AgentsCompiler.planned_agents_md``): a
    hand-written file is never planned; a managed file is planned as the existing
    file with only its section replaced. Raises :class:`RuntimeError` when the
    compile fails.
    """
    from ..install.checkout_listing import share_checkout_listing
    from .agents_compiler import AgentsCompiler, CompilationConfig

    share_checkout_listing()  # both dry runs share each git listing (#7446)
    config = CompilationConfig.from_apm_yml(
        project_root, dry_run=True, target=compile_target, **overrides
    )
    compiler = AgentsCompiler(str(project_root))
    result = compiler.compile(config)
    if not result.success:
        raise RuntimeError("; ".join(result.errors) or "compile failed")
    return dict(compiler.planned_agents_md)


def agents_md_drift(project_root: Path, targets: Iterable[object]) -> list[Drift]:
    """Every APM-owned AGENTS.md whose bytes differ from what ``apm compile`` writes.

    A planned AGENTS.md that does not exist holds no APM-owned content, so it is not
    judged: a team that never commits AGENTS.md keeps a green ``apm audit --ci``.

    Raises :class:`RuntimeError` naming the compiler's errors when the dry run
    itself fails, so a caller never reports a broken project as current.
    """
    compile_target = team_compile_target(project_root, targets)
    if compile_target is None:
        return []
    drifts: list[Drift] = []
    for path, planned in sorted(_planned_agents_md(project_root, compile_target).items()):
        try:
            on_disk = path.read_bytes().decode("utf-8")
        except FileNotFoundError:
            continue  # nothing committed, nothing APM-owned to judge
        if _normalized(on_disk) != _normalized(planned):
            drifts.append(Drift(path))
    return drifts


def _single_file_root(project_root: Path, compile_target: object, drifts: list[Drift]) -> bool:
    """Whether the stale root AGENTS.md holds exactly what a single-file compile writes (#7230).

    Keyed on the root alone: a stale nested AGENTS.md stays its own drift line and
    never vetoes the root. cost: one more dry-run compile, only when a drift is found.
    """
    try:
        planned = _planned_agents_md(project_root, compile_target, single_agents=True)
    except RuntimeError:
        return False
    stale = {drift.path for drift in drifts}
    for path, single in planned.items():  # a single-file plan holds the root alone
        if path not in stale:
            continue
        try:
            on_disk = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return False
        return _normalized(on_disk) == _normalized(single)
    return False


# A caller that resolved no org policy (``apm compile --check``) keeps main's remedy:
# only a caller that resolved it (``apm audit --ci``) may offer the setting (#7230).
UNRESOLVED_POLICY = object()


def _policy_allows_single_file(policy: object | None) -> bool:
    """Whether the resolved policy leaves ``compilation.strategy: single-file`` compliant."""
    if policy is UNRESOLVED_POLICY:
        return False
    if policy is None or getattr(policy, "enforcement", "block") == "off":
        return True
    enforced = policy.compilation.strategy.enforce  # type: ignore[attr-defined]
    return not enforced or enforced == "single-file"


# #7230: 'apm compile' would replace a single-file AGENTS.md; the setting keeps it.
_SINGLE_FILE_SETTING = (
    "AGENTS.md holds a single-file compile, which the default compile replaces."
    " To keep it, set 'compilation: {strategy: single-file}' in apm.yml."
)


def root_context_compile_remedy(outputs: str):
    """The one ``apm compile`` root-context remedy for *outputs*: install's project
    hint and ``agents-md-current`` both render it (one remedy-inventory row)."""
    from ..core.remediation import ROOT_CONTEXT_COMPILE

    return ROOT_CONTEXT_COMPILE.bind(outputs=outputs)


def _relative(project_root: Path, path: Path) -> str:
    from ..utils.paths import portable_relpath

    return portable_relpath(path, project_root)


def drift_messages(project_root: Path, drifts: list[Drift]) -> list[str]:
    """One line per stale APM-owned AGENTS.md, relative to *project_root*."""
    return [f"{_relative(project_root, d.path)} is out of date" for d in drifts]


def agents_md_check(
    project_root: Path, targets: Iterable[object], *, policy: object | None = UNRESOLVED_POLICY
):
    """``apm audit --ci``'s ``agents-md-current`` result, or ``None`` when no team
    target reads AGENTS.md. Judges only APM-owned content (see the module docstring).

    *policy* is the org policy the caller resolved (``None``: none applies). The
    single-file setting is offered only when that policy leaves it compliant, never
    when the caller resolved no policy (:data:`UNRESOLVED_POLICY`, #7230)."""
    from ..policy.models import CheckResult

    if team_compile_target(project_root, targets) is None:
        return None
    remedy = root_context_compile_remedy("AGENTS.md")
    try:
        drifts = agents_md_drift(project_root, targets)
    except RuntimeError as exc:
        return CheckResult(
            name="agents-md-current",
            passed=False,
            message=f"Cannot check AGENTS.md: the compile it needs failed ({exc}).",
        )
    if not drifts:
        return CheckResult(
            name="agents-md-current", passed=True, message="APM-owned AGENTS.md content is current"
        )
    compile_target = team_compile_target(project_root, targets)
    if _policy_allows_single_file(policy) and _single_file_root(
        project_root, compile_target, drifts
    ):
        return CheckResult(
            name="agents-md-current",
            passed=False,
            message=_SINGLE_FILE_SETTING,
            details=drift_messages(project_root, drifts),
        )
    return CheckResult(
        name="agents-md-current",
        passed=False,
        message=f"AGENTS.md is out of date with its sources. {remedy.sentence()}",
        details=drift_messages(project_root, drifts),
        remediations=(remedy,),
    )


def append_agents_md_check(result, project_root: Path, *, policy: object | None = None) -> None:
    """Add ``agents-md-current`` to an ``apm audit --ci`` result (project scope only).

    Called by ``apm audit --ci`` alone, never by install's own baseline checks, so
    an install pays no compile. The lockfile is read once, as audit resolves it.
    """
    from ..deps.lockfile import LockFile, get_lockfile_path
    from ..policy.ci_checks import resolve_audit_scope

    try:
        lock = LockFile.read(get_lockfile_path(project_root))
    except Exception:
        return  # an unreadable lock is lockfile-exists' finding
    _root, user_scope, targets = resolve_audit_scope(project_root, lock)
    if user_scope:
        return
    if (check := agents_md_check(project_root, targets, policy=policy)) is not None:
        result.checks.append(check)
