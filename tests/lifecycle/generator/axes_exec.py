"""Executor of the AX rows: compose the network and file worlds, run, check.

A row's two worlds each return a ``Contribution`` (``network.net_prepare`` and
``worlds_file.file_prepare``). The executor writes the manifest (the union of
their deps, ``targets: [TGT]``) at the root ``SCOPE`` names, runs the ``given``
commands, the worlds' ``arrange`` hooks (real prior state), arms the network
fault, snapshots project + home + cache, runs ``apm <OP>``, snapshots again and
asserts:

- the exit code of the merged expectation (R81): the earliest failing PHASE
  of the two worlds wins; an Expected that fails carries its ruling;
- a failed command leaves project and home byte-identical (R93,
  P-LAW-transaction.failed_command_preserves_state);
- D1: a success never leaves a remote lock entry without ``resolved_commit``;
- I2: a successful command rerun is a no-op on project, home and cache;
- each world's own ``*_check`` (credential origin, link matrix, ...).

A row counts only when at least one oracle asserted (no marker credit). A
world that cannot build a row returns ``Contribution(na=...)``: the row is
N/A with that reason, never PASS. Expectations come from rulings and
promises, never from observed output: ``Expected`` refuses a failing
expectation without a ruling id.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from tests.lifecycle.generator.axes import AxRow
from tests.lifecycle.generator.factors import AX_PHASES
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.durable_tree import durable_tree

LOCK_NAME = "apm.lock.yaml"
# Cache roots hold git metadata the runtime may refresh; module caches are not
# state; ~/.azure is the Azure CLI's own cache, written by az when APM asks it
# for an ADO token, not APM state (same class as the az shim call log, 53cb246d).
_TREE_EXCLUDE = (".git", "__pycache__", ".azure")


# Rulings that allow a failed command to change state (the world check pins how):
# R115 update with a kept file; R93s the shipped partial uninstall on a corrupt
# hook config (accepted for 0.39.3, follow-up #5663).
PARTIAL_RULINGS = frozenset({"R115", "R93s"})


@dataclass(frozen=True)
class Expected:
    """What a world expects of the measured command, from a named ruling."""

    fails_at: str | None = None  # a PHASE value, or None for success
    # None only for a LAW cell (verdict "law"): no ruling fixes the exit, so any
    # exit passes and the state laws decide (exit 0: D1 + I2; else R93).
    exit: int | None = 0
    verdict: str = "success"
    ruling: str | None = None  # R81, R88, R93, R94b, R101, R104, D1, link-matrix, ...
    # Two-outcome cells (e.g. R106-1): the result may match any alternative;
    # each alternative carries its own ruling and its own full-state rule.
    alt: tuple[Expected, ...] = ()
    # R115 (regent): a package updated with a kept user-edited file fails but
    # legitimately writes its other files; the world check asserts R115's
    # conditions instead of R93 "nothing changes". Only that ruling may set it.
    partial: bool = False

    def __post_init__(self) -> None:
        if self.partial and (self.ruling not in PARTIAL_RULINGS or self.exit == 0):
            raise ValueError(
                f"Expected({self.verdict!r}): partial=True needs a ruling in "
                f"{sorted(PARTIAL_RULINGS)} and exit != 0"
            )
        if self.alt and not self.ruling:
            raise ValueError(f"Expected({self.verdict!r}) has alternatives but no ruling id")
        for option in self.alt:
            if not option.ruling or option.alt:
                raise ValueError(f"alternative {option.verdict!r} needs a ruling and no nesting")
        if self.fails_at is not None and self.fails_at not in AX_PHASES:
            raise ValueError(f"fails_at {self.fails_at!r} is not a PHASE")
        if (self.exit != 0 or self.fails_at is not None) and not self.ruling:
            raise ValueError(
                f"Expected({self.verdict!r}) fails without a ruling id; "
                "a failing expectation must cite the ruling or promise it comes from"
            )
        if self.exit is None:
            if self.verdict != "law" or not self.ruling or self.fails_at is not None:
                raise ValueError("exit=None is a LAW cell: verdict 'law', a ruling, no fails_at")
        elif (self.exit == 0) != (self.fails_at is None):
            raise ValueError(f"Expected({self.verdict!r}): exit and fails_at disagree")


@dataclass
class AxContext:
    row: AxRow
    tmp: Path
    project: Path
    home: Path
    cache: Path
    runner: ApmLifecycleRunner
    env: dict[str, str] = field(default_factory=dict)
    net_world: object | None = None  # the shared world of this row's HOST

    @property
    def scope(self) -> str:
        return self.row.cell["SCOPE"]

    @property
    def cwd(self) -> Path:
        return self.home if self.scope == "home-root" else self.project

    @property
    def scope_flags(self) -> tuple[str, ...]:
        return ("-g",) if self.scope == "user" else ()

    @property
    def manifest(self) -> Path:
        if self.scope == "user":
            return self.home / ".apm" / "apm.yml"
        return self.cwd / "apm.yml"

    @property
    def lockfile(self) -> Path:
        return self.manifest.parent / LOCK_NAME


@dataclass(frozen=True)
class Contribution:
    expected: Expected = field(default_factory=Expected)
    env: Mapping[str, str] = field(default_factory=dict)
    deps: tuple[str | Mapping[str, object], ...] = ()
    given: tuple[tuple[str, ...], ...] = ()  # argv after "apm", run with scope flags
    # Env overrides for the given steps only (e.g. the host variable spelled
    # bare): ENV applies to the measured command, not to the setup.
    given_env: Mapping[str, str] = field(default_factory=dict)
    when_args: tuple[str, ...] = ()  # extra argv of the measured command (e.g. uninstall NAME)
    arrange: Callable[[AxContext], None] | None = None  # after given, before the snapshot
    arm: Callable[[AxContext], None] | None = None  # fault on, right before the measured command
    disarm: Callable[[AxContext], None] | None = None
    na: str | None = None  # the world cannot build this row: the reason
    # False only where a ruling makes the rerun move by design (update with an
    # advanced ref picks up the new head); every other row asserts I2.
    i2: bool = True


@dataclass
class RowOutcome:
    id: str
    cell: Mapping[str, str]
    status: str = "N/A"  # PASS | FAIL | N/A
    asserted: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    reason: str | None = None
    seconds: float = 0.0
    command: tuple[str, ...] = ()
    exit: int | None = None
    expected: dict[str, object] = field(default_factory=dict)

    def record(self) -> dict[str, object]:
        return {
            "id": self.id,
            "cell": dict(self.cell),
            "status": self.status,
            "asserted": self.asserted,
            "problems": self.problems,
            "reason": self.reason,
            "seconds": round(self.seconds, 3),
            "command": list(self.command),
            "exit": self.exit,
            "expected": dict(self.expected),
        }


def run_apm(
    ctx: AxContext, argv: Sequence[str], env: Mapping[str, str] | None = None
) -> CommandResult:
    """Run ``apm *argv`` at the row's scope root (callers add scope flags)."""
    return ctx.runner.run(
        tuple(argv), scenario_id=ctx.row.id, cwd=ctx.cwd, env=dict(env or ctx.env)
    )


def merge(expectations: Sequence[Expected]) -> Expected:
    """The earliest failing phase wins; all success is success."""
    failing = [e for e in expectations if e.fails_at is not None]
    if failing:
        return min(failing, key=lambda e: AX_PHASES.index(e.fails_at or ""))
    return next(
        (e for e in expectations if e.exit is None),
        next((e for e in expectations if e.alt), Expected()),
    )


def _record(expected: Expected) -> dict[str, object]:
    return {
        "fails_at": expected.fails_at,
        "exit": expected.exit,
        "verdict": expected.verdict,
        "ruling": expected.ruling,
        "alt": [_record(option) for option in expected.alt],
        "partial": expected.partial,
    }


# CI markers turn install into an implicit --frozen; a row must not inherit them.
CI_MARKERS = ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILDKITE", "GITLAB_CI")


# The CLI verb of each OP; the worlds add its arguments through when_args.
OP_VERBS: Mapping[str, str] = {"bundle-install": "install"}


def base_env(ctx: AxContext) -> dict[str, str]:
    """Process env of every row command: HOME is the row's home; tools APM spawns
    (gh, az, git) keep their config and state under ``ctx.tmp/tools``, outside
    the snapshotted roots (mirrors tests/utils/isolated_apm_environment.py)."""
    keep = ("PATH", "SYSTEMROOT", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL")
    env = {name: os.environ[name] for name in keep if name in os.environ}
    env.update(HOME=str(ctx.home), USERPROFILE=str(ctx.home), APM_CACHE_DIR=str(ctx.cache))
    env.update(NO_COLOR="1", APM_NO_UPDATE_CHECK="1", PYTHONUTF8="1")
    tools = ctx.tmp / "tools"
    dirs = {
        "XDG_CONFIG_HOME": "xdg-config",
        "XDG_DATA_HOME": "xdg-data",
        "XDG_CACHE_HOME": "xdg-cache",
        "XDG_STATE_HOME": "xdg-state",
        "GH_CONFIG_DIR": "gh",
        "AZURE_CONFIG_DIR": "azure",
    }
    for name, sub in dirs.items():
        (tools / sub).mkdir(parents=True, exist_ok=True)
        env[name] = str(tools / sub)
    gitconfig = tools / "gitconfig"
    gitconfig.touch()
    env.update(
        GIT_CONFIG_GLOBAL=str(gitconfig),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GH_TELEMETRY="0",
        DO_NOT_TRACK="1",
    )
    return env


def write_manifest(ctx: AxContext, deps: Sequence[str | Mapping[str, object]]) -> None:
    ctx.manifest.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "name": f"ax-{ctx.row.id}",
        "version": "0.0.0",
        "targets": [ctx.row.cell["TGT"]],
        "dependencies": {"apm": [dict(d) if isinstance(d, Mapping) else d for d in deps]},
    }
    ctx.manifest.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def _trees(ctx: AxContext, roots: Sequence[str]) -> dict[str, dict[str, bytes]]:
    paths = {"project": ctx.project, "home": ctx.home, "cache": ctx.cache}
    return {name: durable_tree(paths[name], exclude=_TREE_EXCLUDE) for name in roots}


def _tree_diff(
    before: Mapping[str, Mapping[str, bytes]], after: Mapping[str, Mapping[str, bytes]]
) -> list[str]:
    changes = []
    for root in before:
        old, new = before[root], after[root]
        for key in sorted(set(old) | set(new)):
            if old.get(key) != new.get(key):
                kind = "added" if key not in old else "removed" if key not in new else "changed"
                changes.append(f"{root}:{key} {kind}")
    return changes


def _without_generated_at(trees: Mapping[str, Mapping[str, bytes]]) -> dict[str, dict[str, bytes]]:
    """Drop the lock's generation timestamp, which a rerun may restamp."""
    out: dict[str, dict[str, bytes]] = {}
    for root, tree in trees.items():
        out[root] = {
            key: b"\n".join(
                line
                for line in value.split(b"\n")
                if not line.lstrip().startswith(b"generated_at:")
            )
            if key.endswith(LOCK_NAME)
            else value
            for key, value in tree.items()
        }
    return out


# Caches a converged rerun may add without changing durable state (QL G2/G3,
# 20 Dec), exempt from the I2 rerun comparison only:
# - the install verdict record and its key in the APM home (#4977,
#   src/apm_cli/install/verdict_record.py RECORDS_DIR/KEY_FILE); the lifecycle
#   oracles exempt the same store (tests/lifecycle/oracles.py _VERDICT_STORE);
# - the deploy store's package records (src/apm_cli/cache/deploy_store.py
#   RECORDS_DIR; docs/src/content/docs/reference/cli/cache.md, "Deploy store").
_I2_BOOKKEEPING = re.compile(
    r"home:\.apm/(?:verdict\.key|verdicts/[0-9a-f]+\.json)"
    r"|cache:deploy_v1/records/[0-9a-f]{2}/[0-9a-f]{64}\.json"
)


def i2_drift(
    settled: Mapping[str, Mapping[str, bytes]], again: Mapping[str, Mapping[str, bytes]]
) -> list[str]:
    """I2: what a converged rerun changed, outside the lock timestamp and the caches."""
    changes = _tree_diff(_without_generated_at(settled), _without_generated_at(again))
    return [c for c in changes if not _I2_BOOKKEEPING.fullmatch(c.rsplit(" ", 1)[0])]


def check_d1(ctx: AxContext) -> list[str]:
    """D1: exit 0 never leaves a remote lock entry without ``resolved_commit``."""
    if not ctx.lockfile.is_file():
        return []
    try:
        data = yaml.safe_load(ctx.lockfile.read_text(encoding="utf-8")) or {}
    except (yaml.YAMLError, UnicodeDecodeError) as error:
        return [f"D1: exit 0 left an unparseable lockfile: {error}"[:300]]
    if not isinstance(data, Mapping):
        return [f"D1: exit 0 left a lockfile that is not a mapping: {str(data)[:120]!r}"]
    problems = []
    for entry in data.get("dependencies") or ():
        if not isinstance(entry, Mapping):
            continue
        local = entry.get("source") == "local" or entry.get("local_path")
        if not local and entry.get("repo_url") and not entry.get("resolved_commit"):
            problems.append(f"D1: lock entry {entry.get('repo_url')} has no resolved_commit")
    return problems


PINS_CLAIM = "apm.lock.yaml pins the resolved commit"


def check_r127(ctx: AxContext, result: CommandResult) -> list[str]:
    """R127 (regent): no "pins the resolved commit" claim unless a commit is pinned."""
    output = result.stdout + result.stderr
    if PINS_CLAIM not in output:
        return []
    entries = []
    if ctx.lockfile.is_file():
        try:
            data = yaml.safe_load(ctx.lockfile.read_text(encoding="utf-8")) or {}
        except (yaml.YAMLError, UnicodeDecodeError):
            data = {}
        if isinstance(data, Mapping):
            entries = [
                e
                for e in data.get("dependencies") or ()
                if isinstance(e, Mapping) and e.get("repo_url") and e.get("source") != "local"
            ]
    unpinned = [str(e.get("repo_url")) for e in entries if not e.get("resolved_commit")]
    if unpinned or not entries:
        named = ", ".join(unpinned) or "no remote lock entry"
        return [f"R127: output claims '{PINS_CLAIM}' but no commit is pinned ({named})"]
    return []


WorldCheck = Callable[..., list[str]]
# The only cell where a rerun may move state by design (G2, 20:50).
I2_WAIVABLE = frozenset({("update", "advance-between-resolve-and-fetch")})


def execute(
    ctx: AxContext,
    worlds: Sequence[tuple[str, Contribution, WorldCheck]],
) -> RowOutcome:
    """Run one composed row. *worlds* is ``(name, contribution, check)`` per world."""
    started = time.monotonic()
    row = ctx.row
    outcome = RowOutcome(row.id, row.cell)
    parts = [(name, contribution) for name, contribution, _ in worlds]
    na = [f"{name}: {c.na}" for name, c in parts if c.na]
    if na:
        outcome.reason = "; ".join(na)
        return outcome
    expected = merge([c.expected for _, c in parts])
    outcome.expected = _record(expected)
    ctx.env = base_env(ctx)
    for _, contribution in parts:
        ctx.env.update(contribution.env)
    for name in CI_MARKERS:
        ctx.env.pop(name, None)
    write_manifest(ctx, [dep for _, c in parts for dep in c.deps])
    setup_env = dict(ctx.env)
    for _, contribution in parts:
        setup_env.update(contribution.given_env)
    for _, contribution in parts:
        for argv in contribution.given:
            result = run_apm(ctx, (*argv, *ctx.scope_flags), setup_env)
            if result.returncode != 0:
                outcome.status = "FAIL"
                outcome.problems.append(
                    f"given {' '.join(argv)} exited {result.returncode}: {result.stderr[-400:]}"
                )
                # Still run the world oracles (egress, credential origin) on what
                # the failed setup command did: a leak there is evidence too.
                state = _trees(ctx, ("project", "home", "cache"))
                for name, _, check in worlds:
                    try:
                        found = check(ctx.row, ctx, state, state, result, effective=None)
                    except Exception as error:  # the world expects a measured command
                        found = [f"check not applicable after a failed given: {error!r}"[:200]]
                    outcome.problems.extend(f"{name} (given): {p}" for p in found)
                outcome.seconds = time.monotonic() - started
                return outcome
    for _, contribution in parts:
        if contribution.arrange:
            contribution.arrange(ctx)
    for _, contribution in parts:
        if contribution.arm:
            contribution.arm(ctx)
    roots = ("project", "home", "cache")
    before = _trees(ctx, roots)
    verb = OP_VERBS.get(row.cell["OP"], row.cell["OP"])
    argv = (verb, *(a for _, c in parts for a in c.when_args), *ctx.scope_flags)
    outcome.command = ("apm", *argv)
    try:
        result = run_apm(ctx, argv)
    finally:
        for _, contribution in parts:
            if contribution.disarm:
                contribution.disarm(ctx)
    after = _trees(ctx, roots)
    outcome.exit = result.returncode

    options = (expected, *expected.alt)
    candidates = [option for option in options if option.exit in (None, result.returncode)]
    matched = candidates[0] if candidates else None
    if any(option.partial for option in candidates):
        # A partial ruling and a strict one can share an exit code: when project
        # and home are untouched the strict one happened (R93 asserted here);
        # otherwise only the partial ruling can hold (the world check pins it).
        untouched = not _tree_diff(
            {k: before[k] for k in ("project", "home")}, {k: after[k] for k in ("project", "home")}
        )
        strict = next((option for option in candidates if not option.partial), None)
        partial = next(option for option in candidates if option.partial)
        matched = strict if untouched and strict is not None else partial
    outcome.asserted.append(
        "exit in "
        + ", ".join(
            f"{'any' if o.exit is None else o.exit} ({o.ruling or 'success'})" for o in options
        )
    )
    if matched is None:
        wanted = " or ".join(f"{o.exit} ({o.verdict}, {o.ruling})" for o in options)
        outcome.problems.append(
            f"exit {result.returncode} != expected {wanted}; stderr: {result.stderr[-600:]}"
        )
    else:
        outcome.expected["matched"] = matched.verdict
    if result.returncode != 0 and matched is not None and matched.partial:
        outcome.asserted.append(f"{matched.ruling} partial outcome (asserted by the world check)")
    elif result.returncode != 0:
        outcome.asserted.append("R93 project+home unchanged on failure")
        changed = _tree_diff(
            {k: before[k] for k in ("project", "home")}, {k: after[k] for k in ("project", "home")}
        )
        if changed:
            outcome.problems.append("R93 failed command changed state: " + ", ".join(changed[:20]))
    outcome.asserted.append("R127 no pinned-commit claim without a pinned commit")
    outcome.problems.extend(check_r127(ctx, result))
    if result.returncode == 0:
        outcome.asserted.append("D1 resolved_commit on every remote lock entry")
        outcome.problems.extend(check_d1(ctx))
    waived = [name for name, c in parts if not c.i2]
    if waived:
        outcome.expected["i2_waived_by"] = waived
        if (row.cell["OP"], row.cell["REFMOVE"]) not in I2_WAIVABLE:
            outcome.problems.append(f"I2 waived by {waived} outside update + advanced ref")
    if result.returncode == 0 and not waived:
        rerun = ("install", *ctx.scope_flags) if row.cell["OP"] == "uninstall" else argv
        settled = _trees(ctx, roots)
        again = run_apm(ctx, rerun)
        outcome.asserted.append(f"I2 rerun no-op ({' '.join(rerun)})")
        if again.returncode != 0:
            outcome.problems.append(f"I2 rerun exited {again.returncode}: {again.stderr[-400:]}")
        drift = i2_drift(settled, _trees(ctx, roots))
        if drift:
            outcome.problems.append("I2 rerun changed state: " + ", ".join(drift[:20]))
    for name, _, check in worlds:
        outcome.asserted.append(f"{name}_check")
        problems = check(row, ctx, before, after, result, effective=matched)
        outcome.problems.extend(f"{name}: {p}" for p in problems)
    outcome.status = "FAIL" if outcome.problems else "PASS"
    outcome.seconds = time.monotonic() - started
    return outcome


def write_result(outcome: RowOutcome) -> None:
    """Append the outcome to ``$AX_RESULTS`` (JSON lines) for the CI summary."""
    path = os.environ.get("AX_RESULTS")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(outcome.record(), sort_keys=True) + "\n")
