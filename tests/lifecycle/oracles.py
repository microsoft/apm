"""Cross-cutting lifecycle oracle: laws every CLI step must keep (#4031, #4093).

``check_cross_cutting(before, after, result, model, op)`` runs after every
generated step. Each law aliases the lifecycle-ledger properties it refines
(``tests/fixtures/lifecycle_bug_ledger/``); laws with no ledger property
are output contracts the ledger does not cover.

A law violation that a model declares as a known failing cell is a STRICT
expected failure: it must keep failing on exactly the steps the model names,
so a fix flips it to an unexpected pass that fails the run.

Every law that applies to a step and passes writes exactly one receipt
(``tests/lifecycle/receipts.py``). A law that does not apply, fails, or is
owned by a strict expected failure earns nothing; receipts are the only
credit ``tests/quality/test_promise_obligations.py`` accepts.
"""

from __future__ import annotations

import functools
import hashlib
import itertools
import json
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from apm_cli.core.remediation import ORPHANED_PACKAGES
from apm_cli.deps.lockfile import LockFile
from apm_cli.install.argv import _split_argv_at_double_dash
from apm_cli.utils.content_hash import compute_file_hash
from scripts.lifecycle_ledger import read_ledger
from tests.lifecycle import consent_law, law_c, list_oracle, receipts
from tests.lifecycle.model.expected import exit_contract
from tests.lifecycle.partial_progress import RemedyRun, designed_partial_progress
from tests.lifecycle.snapshot import FileStamp, capture_stamps, touched
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot, ArtifactSnapshotSet, world_bytes
from tests.utils.lifecycle_state import LifecycleStateSnapshot

_REPO_ROOT = Path(__file__).parents[2]

# Machine step names -> the OP factor of the obligation vocabulary.
_OP_FAMILIES: Mapping[str, str] = {
    "install-frozen": "install",
    "approve": "approve-deny",
    "deny": "approve-deny",
    "audit-ci": "audit",
}


@dataclass(frozen=True)
class OracleLaw:
    """One cross-cutting law and the ledger properties it aliases."""

    title: str
    ledger_properties: tuple[str, ...]


ORACLE_LAWS: Mapping[str, OracleLaw] = {
    "I1": OracleLaw(
        "lock and deployed files agree "
        "(I1-X2: a path holding exactly the bytes a scenario declared as a user write "
        "is exempt from lock==disk and earns no I1 receipt; APM must keep those bytes)",
        ("outcome.status_matches_state",),
    ),
    "I2": OracleLaw("a converged operation repeats as a byte no-op", ("idempotency.byte_stable",)),
    "I3": OracleLaw(
        "install --frozen succeeds iff audit --ci is clean "
        "(I3-X1: frozen keeps packages apm.yml no longer declares, #3662: it may exit 0 "
        "while audit --ci fails ONLY no-orphaned-packages, if frozen names the kept "
        "packages with their remediation; it earns no I3 receipt; "
        "I3-X2, P-COMPAT-audit-ci-refuses-unknown-fields: audit --ci refuses non-x- "
        "unknown lockfile fields that install --frozen accepts (ruling D1); "
        "it earns no I3 receipt)",
        ("outcome.status_matches_state", "lockfile.frozen_preserves_bytes"),
    ),
    "I4": OracleLaw(
        "deny, revoke and tightening never widen what is deployed "
        "(I4-X2: a gate surface whose every deployed path holds exactly declared user "
        "bytes (Scenario.user_write) is exempt from I4 only if the step announces the "
        "keep AND audit --ci fails naming the path; it earns no I4 receipt)",
        ("routing.authorized_targets_only",),
    ),
    "I5": OracleLaw(
        "each command writes only its declared write set "
        "(I5-X1: no ownership diagnostic calls a path the lock records unmanaged)",
        ("filesystem.open_world_observation", "ownership.preserve_unowned"),
    ),
    "I6": OracleLaw(
        "output is ASCII; JSON mode prints valid JSON", ("outcome.json_mode_single_document",)
    ),
    "I7": OracleLaw(
        "no silent success; a failed command preserves durable state "
        "(I7-X1: except retiring an executable it denies or revoked; "
        "I7-X2: an install that keeps a user edit may write the lockfile and the "
        "files it names as written; I7-X3: a path holding exactly the bytes a scenario "
        "declared as a user write is the user's, not the command's; Law B: the reference "
        "is the state before plus the actor's writes during the step, each of which holds)",
        (
            "transaction.failed_command_preserves_state",
            "transaction.committed_command_finishes",
            "transaction.failed_command_keeps_concurrent_user_edit",
        ),
    ),
    "I8": OracleLaw(
        "exit code is in the command's documented contract, and no command stops on an "
        "uncaught symlink loop error",
        ("outcome.status_matches_state", "links.loop_fails_closed"),
    ),
    "I9": OracleLaw("no duplicated diagnostics", ("outcome.diagnostics_once",)),
    "I10": OracleLaw(
        "no removal through a link: a path present before and absent after never lies "
        "below a link or below a link's target; removing a link itself is allowed (#6453) "
        "(I10-X1, links.scope_policy #5578: uninstall -g may remove a path the lock records, "
        "never an unrecorded file below a recorded directory, through a user-owned link in "
        "the deploy root)",
        ("links.scope_policy",),
    ),
    "I11": OracleLaw(
        "consent covers deploy: after an install-family step every executable on disk "
        "(skill bin/, hook, MCP server; enumerated from the filesystem, never from a "
        "receipt) is disclosed for the package that ships it and approved for it (R4)",
        ("routing.authorized_targets_only", "outcome.status_matches_state"),
    ),
    "R": OracleLaw(
        "the CLI agrees with the reference gate model", ("outcome.status_matches_state",)
    ),
    "C": OracleLaw(
        "Law C, a refusal writes nothing at any exit code: after a command that refuses "
        "(exit code != 0) every observed root is byte-identical "
        "(project incl. .git/apm and .git/info/exclude, HOME, APM_HOME: manifest, lock, "
        "receipts, records, deployed files, MCP configs, consent, overlay state). No "
        "bookkeeping exemption; exempt only per-process files (operation lock, version check, "
        "device id, the entrypoint verdict store), git's own internals, a requested -o report "
        "and the I7-X1/I7-X2 contract writes",
        ("transaction.failed_command_preserves_state",),
    ),
}

# Bookkeeping files any command may touch without changing durable state.
_BOOKKEEPING_NAMES = frozenset({".apm-lifecycle.lock", "last_version_check", "device-id"})
# First-run state any command may CREATE (never change): the user config and
# the version-check cache directory.
_FIRST_RUN_CREATES = frozenset({".apm/config.json", "config.json", ".cache", ".cache/apm"})


def _durable_changes(before, after) -> set[str]:
    """Changed paths of one root, without bookkeeping or first-run creations."""
    difference = before.diff(after)
    bookkeeping = {
        path for path in difference.added if path.rsplit("/", 1)[-1] in _BOOKKEEPING_NAMES
    }

    def holds_only_bookkeeping(path: str) -> bool:
        # A directory created only to hold the operation lock is bookkeeping too.
        inside = [added for added in difference.added if added.startswith(path + "/")]
        return bool(inside) and all(
            added in bookkeeping or holds_only_bookkeeping(added)
            for added in inside
            if added.count("/") == path.count("/") + 1
        )

    return {
        path
        for path in difference.added | difference.removed | difference.changed
        if path.rsplit("/", 1)[-1] not in _BOOKKEEPING_NAMES
        and not (path in difference.added and path in _FIRST_RUN_CREATES)
        and not (path in difference.added and holds_only_bookkeeping(path))
    }


@dataclass(frozen=True)
class Observation:
    """Durable state plus the deployed gate surfaces at one point in time."""

    state: LifecycleStateSnapshot
    artifacts: ArtifactSnapshotSet
    deployed: frozenset[str]
    deploy_root: Path
    lock: LockFile | None
    managed_paths: frozenset[str] = frozenset()
    # Service -> server names configured in the managed adapter configs
    # ({"lsp": {"kit-lsp"}}); I1 reconciles them with the lock's URI claims.
    services: Mapping[str, frozenset[str]] = field(default_factory=dict)
    # Surface -> the artifact paths ("<root id>:<path>") it deploys, so I7-X1
    # can tell a retired executable's files from any other write.
    surface_paths: Mapping[str, frozenset[str]] = field(default_factory=dict)
    # True when deploy_root is the user deploy root, where native plugin roots live.
    user_scope: bool = False
    # I1-X2: deploy-root-relative path -> sha256 of the bytes a scenario wrote
    # there as a declared user write (Scenario.user_write).
    user_bytes: Mapping[str, str] = field(default_factory=dict)
    # I4-X2: deployed cell -> the deploy-root-relative paths found for it.
    cell_paths: Mapping[str, frozenset[str]] = field(default_factory=dict)
    # I4-X2: (exit code, output) of ``audit --ci`` run right after the step,
    # when a cell the gate does not allow holds only declared user bytes.
    audit_ci: tuple[int, str] | None = None
    # Law C: APM_HOME captured whole (user manifest and lock, approvals, receipts,
    # records), wherever it lives; HOME's capture misses it once it is moved out (#6635).
    apm_home: ArtifactSnapshot | None = None
    # I11: where the world keeps its stores; None leaves I11 unjudged for the step.
    consent: consent_law.ConsentRoots | None = None


@dataclass(frozen=True)
class Operation:
    """One machine step as the oracle sees it."""

    name: str
    cell_kinds: tuple[str, ...] = ()
    mutating: bool = False
    read_only: bool = False
    tightening: bool = False
    json_output: bool = False
    # Root id -> path prefixes this operation must never touch ("*" is all),
    # unless a path also falls under one of the root's ``allowed`` prefixes.
    forbidden: Mapping[str, Collection[str]] = field(default_factory=dict)
    allowed: Mapping[str, Collection[str]] = field(default_factory=dict)
    # Exit codes of the paired probe; {"audit": rc} pairs an install --frozen with audit --ci.
    paired: Mapping[str, int] = field(default_factory=dict)
    # Output (stdout + stderr) of each paired probe; I3 asks a failing side for a remediation.
    paired_output: Mapping[str, str] = field(default_factory=dict)
    # True when the step only edits inputs (manifest, stores, policy cache).
    edit_only: bool = False
    # CLI command for the exit contract (I8); defaults to the first word of ``name``.
    command: str = ""
    # Obligation cells this step visits (for example GATE cells); copied into receipts.
    cells: tuple[str, ...] = ()
    scope: str = "project"
    # Modifier factors of the obligation vocabulary (FROZEN, DRYRUN, FORCE, ...).
    modifiers: tuple[str, ...] = ()
    # compile only: ``--validate`` (renders nothing) and the ``--root DIR`` output root.
    validate_only: bool = False
    output_root: str = ""
    # Law B: deploy-root relative path -> sha256 of the bytes an actor (the user) saved
    # there while this step ran. I7's reference is the state before plus these writes.
    actor_writes: Mapping[str, str] = field(default_factory=dict)
    # Law C: ``root:path`` a test actor (a journey seam) wrote during this step.
    actor_paths: tuple[str, ...] = ()
    # The step ran with a product fault switch armed (law_c.FAULT_SWITCHES, QL (A)): its
    # failure is the test's; I7 and the designed-remedy check judge it, Law C does not.
    injected_fault: bool = False
    # Designed partial progress (tests/lifecycle/partial_progress.py): the paths
    # ("<root id>:<path>", files or folders) a failed step may leave moved, and its
    # named remedy run twice. Only with a remedy may I7 accept moved state.
    own_writes: tuple[str, ...] = ()
    remedy: RemedyRun | None = None

    @property
    def family(self) -> str:
        """The OP factor this step exercises (``install-frozen`` -> ``install``)."""
        return _OP_FAMILIES.get(self.name, self.name)

    @property
    def exit_contract(self) -> frozenset[int]:
        return exit_contract(self.command or self.name.split("-", 1)[0])


_MODIFIER_FLAGS = {
    "--frozen": "FROZEN",
    "--dry-run": "DRYRUN",
    "--force": "FORCE",
    "--no-policy": "NOPOLICY",
}
# Commands that may change durable state (manifest, lock, deployed files, stores).
MUTATING_COMMANDS = frozenset(
    {"install", "update", "uninstall", "prune", "compile", "lock", "approve", "deny"}
)
# Subcommands that write the project: profile apply and reset write this checkout's
# personal skill copies (save and delete write only APM_HOME).
MUTATING_SUBCOMMANDS: dict[str, frozenset[str]] = {
    "profile": frozenset({"apply", "reset"}),
    # `apm targets` lists; `add` and `remove` edit apm.yml's team set and may migrate (#6613).
    "targets": frozenset({"add", "remove"}),
}
# Read-only by contract (the list read_only law): I5 holds them to an empty write
# set, and I2 to output that is byte-stable on an unchanged tree. ``apm run --list``
# is the ``run`` command, not ``list`` (the scripts_transition law).
READ_ONLY_COMMANDS = frozenset({"list"})
# Flags under which a mutating command writes nothing: help, version and a dry run.
_NO_WRITE_FLAGS = frozenset({"--help", "--version", "--dry-run"})


def mutates(args: Sequence[str]) -> bool:
    """Whether the APM command *args* (without ``apm``) may change durable state.

    The one owner: ``operation_for``, the journey runner and the journey oracle
    predicate (``tests/lifecycle/journeys/effective.py`` ``mutating_step``) ask here.
    """
    # Arguments after ``--`` belong to the forwarded command (apm install --mcp x -- srv --help).
    own = _split_argv_at_double_dash(list(args))[0]
    if not own or _NO_WRITE_FLAGS & set(own):
        return False
    return own[0] in MUTATING_COMMANDS or (
        len(own) > 1 and own[1] in MUTATING_SUBCOMMANDS.get(own[0], ())
    )


def user_scope(args: Sequence[str]) -> bool:
    """Whether the APM command *args* (without ``apm``) runs at user scope, as the CLI parses it."""
    return _scope_of(tuple(args)) == "user"


def operation_for(args: tuple[str, ...], *, scope: str = "project", **fields: object) -> Operation:
    """The ``Operation`` one CLI command line exercises (``args`` without ``apm``)."""
    command = args[0]
    modifiers = tuple(sorted({flag for arg, flag in _MODIFIER_FLAGS.items() if arg in args}))
    name = command
    if command == "install" and "FROZEN" in modifiers:
        name = "install-frozen"
    elif command == "audit" and "--ci" in args:
        name = "audit-ci"
    json_output = "--json" in args or any(
        first == "--format" and second == "json" for first, second in itertools.pairwise(args)
    )
    defaults: dict[str, object] = {
        "mutating": mutates(args),
        "json_output": json_output,
    }
    if command in READ_ONLY_COMMANDS:
        defaults["read_only"] = True
    if command == "compile":
        defaults["validate_only"] = "--validate" in args
        roots = [second for first, second in itertools.pairwise(args) if first == "--root"]
        defaults["output_root"] = roots[-1] if roots else ""
    return Operation(
        name, command=command, scope=scope, modifiers=modifiers, **{**defaults, **fields}
    )


@dataclass(frozen=True)
class Violation:
    law: str
    message: str


@dataclass(frozen=True)
class ExpectedCell:
    """A strict expected failure: violations whose message matches ``match``.

    Only matching violations are excused; any other violation of the same law
    still fails. With ``per_step`` the cell must fail on this step; otherwise
    the caller proves at run level that it still fails somewhere.
    """

    cell_id: str
    match: str
    per_step: bool = True


def partition_expected(
    messages: Collection[str], cells: Collection[ExpectedCell]
) -> tuple[list[str], set[str]]:
    """Split *messages* into unexpected ones and the ids of cells that owned one."""
    unexpected: list[str] = []
    owners: set[str] = set()
    for message in messages:
        hits = {cell.cell_id for cell in cells if re.search(cell.match, message)}
        if hits:
            owners |= hits
        else:
            unexpected.append(message)
    return unexpected, owners


def strict_misses(cells: Collection[ExpectedCell], owners: Collection[str]) -> list[str]:
    """Per-step cells that did not fail on this step (an unexpected pass)."""
    return [cell.cell_id for cell in cells if cell.per_step and cell.cell_id not in owners]


class OracleModel(Protocol):
    """What the oracle needs from a reference model."""

    def allowed_surfaces(self) -> frozenset[str]: ...

    def converged_before(self) -> bool: ...

    def expected_cells(
        self, op: Operation, before: Observation, after: Observation, result: CommandResult | None
    ) -> Mapping[str, tuple[ExpectedCell, ...]]: ...

    def record_expected(self, cell_id: str) -> None: ...


def ledger_property_ids() -> frozenset[str]:
    """Return the property ids the oracle laws may alias."""
    ledger = read_ledger(_REPO_ROOT)
    return frozenset(row["id"] for row in ledger["property_catalog"])


def check_cross_cutting(
    before: Observation,
    after: Observation,
    result: CommandResult | None,
    model: OracleModel,
    op: Operation,
) -> None:
    """Check I1-I9 for one step; honor strict expected failures from *model*.

    Each applicable law with no violation writes one receipt.
    """
    outcomes = {law: check(before, after, result, model, op) for law, check in _CHECKS.items()}
    _settle(
        outcomes, model.expected_cells(op, before, after, result), model, op, before, after, result
    )


def check_output(result: CommandResult, op: Operation) -> None:
    """Check the output-only laws (I6, I8, I9) for one command result.

    The global output hook in ``tests/lifecycle/conftest.py`` runs this after
    every driver command, so a row that forgets ``check_cross_cutting`` still
    keeps ASCII output, the exit contract and the no-noise law.
    """
    outcomes = {law: _CHECKS[law](None, None, result, None, op) for law in _OUTPUT_LAWS}
    _settle(outcomes, {}, None, op, None, None, result)


# #5549: a lockfile a newer APM stamped, in a format this APM reads, only warns.
NEWER_WRITER = "newer than this APM"
_NEWER_WRITER_LINE = re.compile(
    r"\[!\][^\[]*?was written by APM (\S+?), newer than this APM (\S+?)[.;,]?(?:\s|$)"
)


def newer_writer_says(version: str) -> str:
    """The output pattern of the newer-writer warning for a lock stamped *version*."""
    return rf"\[!\][^\[\n]*?was written by APM {re.escape(version)}, newer than this APM"


_TOP_KEY = re.compile(r"^([A-Za-z_][\w.-]*)\s*:")


def unowned_manifest_bytes_kept(before: str, after: str, owned: Collection[str]) -> list[str]:
    """An APM rewrite of apm.yml keeps every byte APM does not own (S1, QL 22:11).

    *owned* names the top-level keys the command edits. Every comment of *before*
    (a full line or an end-of-line note, by its text) must still be in *after*, and
    every other top-level key keeps its block (the key line and its indented lines,
    comment lines aside) verbatim. Returns the problems; empty when the bytes are kept.
    """
    problems: list[str] = []
    for line in before.splitlines():
        at = line.find("#")
        comment = line[at:].strip() if at >= 0 else ""
        if comment and comment not in after:
            problems.append(f"comment dropped: {comment!r}")
    blocks: dict[str, list[str]] = {}
    key = None
    for line in before.splitlines():
        match = _TOP_KEY.match(line)
        if match:
            key = match.group(1)
            blocks[key] = [line]
        elif key is not None and line.startswith((" ", "\t")) and not line.lstrip().startswith("#"):
            blocks[key].append(line)
    for name, lines in blocks.items():
        block = "\n".join(lines)
        if name not in owned and block not in after:
            problems.append(f"unowned key {name!r} changed: {block!r}")
    return problems


def newer_writer_problems(
    result: CommandResult, version: str, *, required: bool = True
) -> list[str]:
    """Why *result* breaks #5549 on a lock stamped *version* (``[]`` when it holds).

    The command runs: at most one ``[!]`` newer-writer line, on stderr only and
    naming ``lockfile_version``, and never a refusal. *required* demands the
    line (a command that does not read the lockfile may stay silent).
    """
    stderr = " ".join(result.stderr.split())
    found = _NEWER_WRITER_LINE.findall(stderr)
    problems = []
    if len(found) > 1 or (required and not found) or stderr.count(NEWER_WRITER) != len(found):
        problems.append(f"want {'one' if required else 'at most one'} [!] newer-writer line")
    problems += [
        f"warned about APM {writer}, wanted {version}" for writer, _ in found if writer != version
    ]
    if found and "lockfile_version" not in stderr:
        problems.append("the newer-writer warning does not name lockfile_version")
    if NEWER_WRITER in result.stdout:
        problems.append("the newer-writer warning is on stdout")
    output = " ".join((result.stdout + result.stderr).split())
    gate = ("Refusing to run", "will refuse until")
    problems += [f"output says {text!r}" for text in gate if text in output]
    return problems


def _settle(
    outcomes: Mapping[str, list[Violation] | None],
    expected_cells: Mapping[str, Collection[ExpectedCell]],
    model: OracleModel | None,
    op: Operation,
    before: Observation | None,
    after: Observation | None,
    result: CommandResult | None,
) -> None:
    expected = dict(expected_cells)
    problems: list[str] = []
    passed: list[str] = []
    for law in sorted(set(outcomes) | set(expected)):
        violations = outcomes.get(law)
        messages = [item.message for item in violations or ()]
        cells = expected.get(law, ())
        unexpected, owners = partition_expected(messages, cells)
        problems.extend(f"{law} ({ORACLE_LAWS[law].title}): {message}" for message in unexpected)
        problems.extend(
            f"{law}: strict expected failure {cell_id} did not fail on {op.name}; "
            "the cell now passes, so remove its expectation"
            for cell_id in strict_misses(cells, owners)
        )
        for cell_id in owners:
            assert model is not None
            model.record_expected(cell_id)
        if violations is not None and not messages:
            passed.append(law)
    assert not problems, f"after {op.name}:\n" + "\n".join(problems) + _evidence(result)
    for law in passed:
        _emit_receipt(law, op, before, after, result)


def _emit_receipt(
    law: str,
    op: Operation,
    before: Observation | None,
    after: Observation | None,
    result: CommandResult | None,
) -> None:
    refused = result is not None and result.returncode != 0
    params: dict[str, object] = {
        "op": op.family,
        "step": op.name,
        "modifiers": sorted(op.modifiers),
        "cells": sorted(op.cells),
        # A paired probe (audit --ci beside install --frozen) also witnesses its own op.
        "paired": sorted(_OP_FAMILIES.get(name, name) for name in op.paired),
    }
    if result is not None:
        params["exit"] = result.returncode
    params.update(observed_dimensions(op.scope, before, result))
    receipts.emit(
        receipts.Receipt(
            node=receipts.current_node(),
            params=params,
            pre_digest=_durable_digest(before),
            argv=tuple(result.command) if result is not None else (),
            scope=op.scope,
            post_digest=_durable_digest(after),
            oracle_id=law,
            outcome="refusal" if refused else "success",
            lane=receipts.current_lane(),
        )
    )


# Option spellings that select user scope (``--global``/``-g``, ``approve --user``).
_USER_SCOPE_OPTS = frozenset({"--global", "-g", "--user"})
_FAST_PATH_TRACE = re.compile(r"^\[i\] install fast path: (.+)$", re.M)


def observed_dimensions(
    declared_scope: str,
    before: Observation | ArtifactSnapshotSet | None,
    result: CommandResult | None,
) -> dict[str, str]:
    """The receipt dimensions (``receipts.DIMENSIONS``) the step actually exercised."""
    return {
        "world": _observed_world(before),
        "scope": _observed_scope(declared_scope, result),
        "served": _observed_served(result),
    }


def _observed_world(before: Observation | ArtifactSnapshotSet | None) -> str:
    """The project state the step started from: empty, manifest, locked or lock-only."""
    if isinstance(before, Observation):
        manifest = before.state.manifest_bytes is not None
        lock = before.state.lockfile_bytes is not None
    elif isinstance(before, ArtifactSnapshotSet) and "project" in dict(before.snapshots):
        paths = before.snapshot("project").paths
        manifest, lock = "apm.yml" in paths, "apm.lock.yaml" in paths
    else:
        return "unobserved"
    return {
        (False, False): "empty",
        (True, False): "manifest",
        (True, True): "locked",
        (False, True): "lock-only",
    }[(manifest, lock)]


def _observed_scope(declared: str, result: CommandResult | None) -> str:
    """``user`` or ``project`` as APM's own parser reads the argv; *declared* otherwise.

    The CLI's Click commands parse the arguments, so grouped short switches
    (``-gv``) count and anything after ``--`` (a forwarded MCP command) does not.
    A command with no scope option runs where its caller chose (*declared*).
    """
    if result is None:
        return "unobserved"
    return _scope_of(_apm_args(tuple(result.command))) or declared


def _apm_args(command: tuple[str, ...]) -> tuple[str, ...]:
    """The APM arguments of *command*, after its entry point (``python -m apm_cli.cli`` or apm)."""
    if "apm_cli.cli" in command:
        return command[command.index("apm_cli.cli") + 1 :]
    return command[1:]


@functools.lru_cache(maxsize=512)
def _scope_of(args: tuple[str, ...]) -> str:
    """``user``/``project`` for a command with a scope option, ``""`` without one."""
    import click

    from apm_cli.cli import cli

    command: click.Command | None = cli
    name, rest, parent = "apm", list(args), None
    # The innermost command with a scope option decides: a group's -g is not
    # forwarded to its subcommand (``apm lock -g export`` reads the project lock).
    scope = ""
    try:
        while command is not None:
            # make_context consumes its argument list; keep rest for _rejected_option.
            ctx = command.make_context(name, list(rest), parent=parent, resilient_parsing=True)
            options = [p for p in command.params if _USER_SCOPE_OPTS & set(p.opts)]
            if options:
                scope = "user" if any(ctx.params.get(p.name) for p in options) else "project"
            # Click 8.2 keeps a group's subcommand in _protected_args (args in Click 9).
            remaining = [*getattr(ctx, "_protected_args", ()), *ctx.args]
            if not isinstance(command, click.Group) or not remaining:
                break
            name, rest, parent = remaining[0], remaining[1:], ctx
            # Click's own lookup: the full command (APM's get_command may swap in the
            # option-less install fast entry and clears an in-process manifest cache).
            command = click.Group.get_command(command, ctx, name)
            resolved = getattr(command, "resolved", None)
            command = resolved() if callable(resolved) else command
    except click.ClickException as exc:
        return "user" if _rejects_scope(exc) else "project"
    if scope:
        return scope
    # A command with no scope option refuses one (``audit -g``: no such option); a
    # refusal cell then exercised the user scope it asked for. Only the option Click
    # rejects counts, never a value it consumed (``pack --output -g``).
    return "user" if _rejects_scope(_rejected_option(command, name, rest)) else ""


def _rejected_option(command, name: str, rest: list[str]):
    """The usage error Click's parser raises for *rest*, without running any callback."""
    import click

    if command is None:
        return None
    try:
        command.make_parser(click.Context(command, info_name=name)).parse_args(list(rest))
    except click.UsageError as exc:
        return exc
    return None


def _rejects_scope(exc) -> bool:
    """The usage error is Click rejecting a user-scope option (``-g`` of ``-gv`` included)."""
    import click

    return isinstance(exc, click.NoSuchOption) and exc.option_name in _USER_SCOPE_OPTS


def _observed_served(result: CommandResult | None) -> str:
    """``fast`` or ``full`` from the fast path's trace line; ``unobserved`` without one."""
    if result is None:
        return "unobserved"
    decisions = _FAST_PATH_TRACE.findall(result.stdout + "\n" + result.stderr)
    if not decisions:
        return "unobserved"
    return "full" if decisions[-1].startswith("full run") else "fast"


def _durable_digest(observation: Observation | None) -> str:
    """Digest of manifest, lockfile and deployed surfaces: equal pre/post proves non-mutation."""
    if observation is None:
        return ""
    digest = hashlib.sha256()
    for part in (
        observation.state.manifest_bytes or b"",
        observation.state.lockfile_bytes or b"",
        "\n".join(sorted(observation.deployed)).encode("ascii"),
    ):
        digest.update(hashlib.sha256(part).digest())
    return "sha256:" + digest.hexdigest()


def _evidence(result: CommandResult | None) -> str:
    if result is None:
        return ""
    return f"\nargs={result.command!r} rc={result.returncode}\n{result.stdout}\n{result.stderr}"


# Each check returns None when the law does not apply to the step (no credit),
# otherwise the list of violations it found.
_Check = Callable[..., "list[Violation] | None"]


def _lock_recorded(lock: LockFile | None) -> dict[str, str | None]:
    """Deploy-root-relative path -> hash of every file or directory *lock* records."""
    recorded: dict[str, str | None] = {}
    if lock is not None:
        for record in lock.deployment_ledger.records.values():
            if record.locator.kind.value == "project-relative":
                recorded[record.locator.value] = record.content_hash
        for dependency in lock.get_package_dependencies():
            recorded.update(dependency.deployed_file_hashes)
        recorded.update(lock.local_deployed_file_hashes)
    return recorded


def _i1_lock_deployed(
    before: Observation, after: Observation, result, model, op: Operation
) -> list[Violation] | None:
    lock = after.lock
    found, user = _user_write_violations(after)
    if lock is None and not after.managed_paths and not after.services:
        return found or None
    recorded = _lock_recorded(lock)
    # A record without a hash may be a directory (a deployed skill); it must exist.
    missing = {
        relative
        for relative, digest in recorded.items()
        if not (
            (after.deploy_root / relative).is_file()
            if digest
            else (after.deploy_root / relative).exists()
        )
    }
    # I1-X4: a failed step's designed partial progress (I7) leaves these until its remedy.
    designed = (
        missing
        if missing and _designed_progress(before, after, result, model, op, missing)
        else set()
    )
    user |= designed  # exempt, so the step earns no I1 receipt
    for relative, digest in sorted(recorded.items()):
        path = after.deploy_root / relative
        if relative in designed:
            continue
        if relative in missing:
            found.append(Violation("I1", f"recorded file is missing: {relative}"))
        # The lock records line-ending-normalized hashes (apm#1952), so CRLF on Windows matches.
        elif digest and digest != compute_file_hash(path) and relative not in user:
            found.append(Violation("I1", f"recorded hash does not match disk: {relative}"))
    native, native_found = _native_plugin_recorded(after)
    found.extend(native_found)
    for relative in sorted(after.managed_paths - set(recorded) - native - user):
        if (after.deploy_root / relative).exists():
            found.append(Violation("I1", f"deployed file is not in the lock: {relative}"))
    found.extend(_service_claim_violations(after))
    # An exempted path earns no I1 receipt for the step (I1-X2).
    return found if found or not user else None


def _user_write_violations(after: Observation) -> tuple[list[Violation], set[str]]:
    """I1-X2: (violations, exempt paths) of the scenario's declared user writes.

    A declared path is the user's while it holds exactly the declared bytes;
    APM must keep them, so any other content (or a removal) is a violation.
    """
    found: list[Violation] = []
    exempt: set[str] = set()
    for relative, declared in sorted(after.user_bytes.items()):
        path = after.deploy_root / relative
        if not path.is_file():
            found.append(Violation("I1", f"I1-X2: the user's file was removed: {relative}"))
        elif hashlib.sha256(world_bytes(path)).hexdigest() != declared:
            found.append(Violation("I1", f"I1-X2: the user's bytes were changed: {relative}"))
        else:
            exempt.add(relative)
    return found, exempt


def _native_plugin_recorded(after: Observation) -> tuple[set[str], list[Violation]]:
    """Managed paths a native_plugin record of the same lock owns, plus root mismatches.

    A record owns the paths under its root only while the root's tree carries
    the record's fingerprint: the per-machine digest at user scope, the
    portable path-and-bytes digest at project scope (#3921).
    """
    if after.lock is None:
        return set(), []
    from apm_cli.claude_plugins.admission import (
        ClaudeNativePluginError,
        fingerprint_native_claude_source,
    )
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    owned: set[str] = set()
    found = []
    for dependency in after.lock.dependencies.values():
        record = dependency.native_plugin
        if record is None:
            continue
        # Both sides are POSIX deploy-root-relative strings; a record root is never empty.
        prefix = record.root.strip("/") + "/"
        if prefix == "/":
            continue
        under = {path for path in after.managed_paths if path.startswith(prefix)}
        if not under:
            continue
        root = after.deploy_root / record.root
        try:
            observed = (
                compute_native_plugin_hash(root)
                if after.user_scope
                else fingerprint_native_claude_source(root, portable=True)
            )
        except (OSError, ValueError, ClaudeNativePluginError):
            observed = "unreadable"
        if observed == record.fingerprint:
            owned |= under
        else:
            found.append(
                Violation("I1", f"native plugin root does not match the lock: {record.root}")
            )
    return owned, found


def _service_claim_violations(after: Observation) -> list[Violation]:
    """Each service claim of the lock names a configured server, and vice versa."""
    records = after.lock.deployment_ledger.records.values() if after.lock is not None else ()
    found = []
    for service, configured in sorted(after.services.items()):
        claimed = {
            record.locator.value
            for record in records
            if record.locator.kind.value == "uri" and record.locator.target == service
        }
        found.extend(
            Violation("I1", f"claimed {service} server is not configured: {server}")
            for server in sorted(claimed - configured)
        )
        found.extend(
            Violation("I1", f"configured {service} server is not claimed: {server}")
            for server in sorted(configured - claimed)
        )
    return found


# I2 for a read-only command: (node, argv, tree) -> the first run's output.
_READ_ONLY_OUTPUT: dict[tuple[str, tuple[str, ...], tuple], tuple[str, str]] = {}


def _tree_key(observation: Observation) -> tuple:
    return tuple(
        (root_id, entry.relative_path, entry.fingerprint)
        for root_id, snapshot in observation.artifacts.snapshots
        for entry in snapshot.entries
    )


def _i2_read_only(
    before: Observation, after: Observation, result: CommandResult | None, op: Operation
) -> list[Violation] | None:
    """A repeat of a read-only command on the same tree prints the same bytes, writes none.

    The first run of an argv on a tree only records its output (no credit).
    """
    if result is None:
        return None
    key = (receipts.current_node(), tuple(result.command), _tree_key(before))
    output = (result.stdout, result.stderr)
    first = _READ_ONLY_OUTPUT.setdefault(key, output)
    if first is output:
        return None
    found = []
    if first != output:
        found.append(Violation("I2", f"repeated {op.name} printed different output"))
    changed = _changed_paths(before.artifacts, after.artifacts)
    if changed:
        found.append(Violation("I2", f"repeated {op.name} wrote files: {changed}"))
    return found


def _i2_idempotence(
    before: Observation, after: Observation, result, model: OracleModel, op: Operation
) -> list[Violation] | None:
    if op.read_only and op.command in READ_ONLY_COMMANDS:
        return _i2_read_only(before, after, result, op)
    if not (op.mutating and model.converged_before()):
        return None
    if result is not None and result.returncode != 0:
        return [Violation("I2", f"converged {op.name} exited {result.returncode}")]
    found = []
    if after.state.semantic_bytes != before.state.semantic_bytes:
        found.append(Violation("I2", "lock or manifest semantics changed on a converged state"))
    changed = _changed_paths(before.artifacts, after.artifacts)
    if changed:
        found.append(Violation("I2", f"converged {op.name} rewrote files: {changed}"))
    return found


def _i3_frozen_audit(
    before: Observation, after: Observation, result, model, op: Operation
) -> list[Violation] | None:
    del before, after, model
    if "audit" not in op.paired or result is None:
        return None
    audit, frozen = op.paired["audit"], result.returncode
    found = []
    retained = _i3_frozen_retention(audit, frozen, op.paired_output.get("audit"), result)
    if retained is not None:
        return retained or None
    designed = _i3_designed_divergence(audit, frozen, op.paired_output.get("audit"), result)
    if designed is not None:
        return designed or None
    if (audit == 0) != (frozen == 0):
        found.append(
            Violation("I3", f"audit --ci exited {audit} but install --frozen exited {frozen}")
        )
    # A failing side names the command that repairs the project.
    sides = (
        ("audit --ci", audit, op.paired_output.get("audit")),
        ("install --frozen", frozen, result.stdout + result.stderr),
    )
    for label, code, text in sides:
        if code != 0 and text is not None and not _REMEDIATION.search(" ".join(text.split())):
            found.append(Violation("I3", f"{label} exited {code} without a remediation"))
    return found


# I3-X1: install --frozen never rewrites apm.lock.yaml, so it keeps (and names)
# packages apm.yml no longer declares (#3662) while audit --ci reports them orphaned.
_FROZEN_KEPT = re.compile(
    r"Kept packages no longer in apm\.yml because --frozen does not change apm\.lock\.yaml"
)
_ORPHAN_CHECK = "no-orphaned-packages"
# A failed check in the rich table ("| [x] | name |") or the plain fallback ("  [x] name: ...").
_FAILED_ROW = re.compile(r"^(?:\|\s*\[x\]\s*\|\s*([a-z0-9-]+)\s*\||\s+\[x\] ([a-z0-9-]+): )", re.M)


def _audit_failed_checks(text: str) -> frozenset[str]:
    """The names of the checks a text or JSON ``audit --ci`` report marks failed."""
    start = text.find("{")
    if start != -1:
        try:
            report, _end = json.JSONDecoder().raw_decode(text, start)
        except ValueError:
            report = None
        if isinstance(report, dict) and isinstance(report.get("checks"), list):
            return frozenset(c["name"] for c in report["checks"] if not c.get("passed"))
    return frozenset(table or plain for table, plain in _FAILED_ROW.findall(text))


def _i3_frozen_retention(
    audit: int, frozen: int, audit_text: str | None, result
) -> list[Violation] | None:
    """I3-X1: ``None`` unless this is the #3662 frozen keep; then the audit side's
    remediation violations (an empty list when it names its repair)."""
    if frozen != 0 or audit == 0 or audit_text is None:
        return None
    frozen_text = " ".join((result.stdout + result.stderr).split())
    if not _FROZEN_KEPT.search(frozen_text) or ORPHANED_PACKAGES.sentence() not in frozen_text:
        return None
    if _audit_failed_checks(audit_text) != {_ORPHAN_CHECK}:
        return None
    if _REMEDIATION.search(" ".join(audit_text.split())):
        return []
    return [Violation("I3", f"audit --ci exited {audit} without a remediation")]


# I3-X2 (#5549 ruling D1): an old CLI cannot certify fields it does not understand;
# install --frozen verifies install state, audit --ci certifies content.
_UNCERTIFIABLE = re.compile(
    r"'apm audit --ci' cannot certify \S+: it records fields this APM does not know"
)


def _i3_designed_divergence(
    audit: int, frozen: int, audit_text: str | None, result
) -> list[Violation] | None:
    """I3-X2: ``None`` unless the pair diverges by design; then the failing
    side's remediation violations (an empty list when it names its repair)."""
    if audit_text is None:
        return None
    audit_flat = " ".join(audit_text.split())
    if frozen == 0 and audit != 0 and _UNCERTIFIABLE.search(audit_flat):
        failing = audit_flat
    else:
        return None
    if _REMEDIATION.search(failing):
        return []
    return [Violation("I3", "a designed I3 divergence printed no remediation")]


# A remediation names an apm command line ("run 'apm install'", "apm approve <pkg>")
# or tells the user what to rerun ("Rerun the same install command without --frozen").
_REMEDIATION = re.compile(r"\bapm [a-z][a-z-]+|\bre-?run\b", re.I)


def _i4_gate_monotonicity(
    before: Observation, after: Observation, result, model: OracleModel, op: Operation
) -> list[Violation] | None:
    """I4 relative to the model: after each successful mutating step, nothing is
    deployed that the model's current approvals and policy do not allow.

    A deny, revoke or tightening shrinks the allowed set, so the next mutating
    step must retire what it no longer allows. One violation per surface, so a
    known cell never hides another surface. A failed mutating step need not
    retire anything, but it never widens what is deployed: every surface it
    leaves that was not deployed before must be allowed (#6372). A step that
    only edits inputs (an approve or deny decision) retires nothing itself.
    """
    if not op.mutating or op.edit_only:
        return None
    if result is not None and result.returncode != 0:
        widened = after.deployed - before.deployed - model.allowed_surfaces()
        return [
            Violation("I4", f"{surface} deployed by a failed {op.name} but not allowed")
            for surface in sorted(widened)
        ]
    output = "" if result is None else f"{result.stdout}\n{result.stderr}"
    found: list[Violation] = []
    exempt = False
    for surface in sorted(after.deployed - model.allowed_surfaces()):
        gap = _i4_keep_gap(surface, after, output)
        if gap is None:
            exempt = True
        else:
            found.append(Violation("I4", f"{surface} still deployed but not allowed{gap}"))
    # An exempted surface earns no I4 receipt for the step (I4-X2).
    return found if found or not exempt else None


def user_kept_cells(after: Observation, allowed: frozenset[str]) -> frozenset[str]:
    """I4-X2: deployed cells the gate does not allow whose every path holds user bytes."""
    return frozenset(
        cell
        for cell in after.deployed - allowed
        if after.cell_paths.get(cell)
        and all(_holds_user_bytes(after, path) for path in after.cell_paths[cell])
    )


def _i7_x3_user_write(path: str, before: Observation, after: Observation) -> bool:
    """I7-X3: *path* ("project:<rel>") is a declared user write holding its declared
    bytes, or a folder above one that did not exist before (its creation)."""
    root, _, relative = path.partition(":")
    # Declared user writes are deploy-root relative: the same relative path under
    # another snapshot root (HOME in a user-scope scenario) is never covered.
    if before.artifacts.snapshot(root).root.resolve() != before.deploy_root.resolve():
        return False
    held = [rel for rel in after.user_bytes if _holds_user_bytes(after, rel)]
    return relative in held or _created_folder_above(path, before, after, held)


def _created_folder_above(
    path: str, before: Observation, after: Observation, writes: Collection[str]
) -> bool:
    """*path* is a real folder (never a link) that did not exist before, above one of
    *writes* (relative to the same snapshot root): created for that write."""
    root, _, relative = path.partition(":")
    if relative in before.artifacts.snapshot(root).paths:
        return False
    # An exempt ancestor is a real folder the command created, never a link (#6668 review).
    base = after.artifacts.snapshot(root).root
    real = (base / relative).is_dir() and not _crosses_link(base, relative)
    return real and any(rel.startswith(relative + "/") for rel in writes)


def _holds_user_bytes(after: Observation, relative: str) -> bool:
    return _holds_bytes(after, relative, after.user_bytes.get(relative))


def _holds_bytes(after: Observation, relative: str, declared: str | None) -> bool:
    path = after.deploy_root / relative
    # A link is never the user's bytes, even to equal content, nor is a file
    # reached through a linked folder (#6668 review).
    return (
        declared is not None
        and not _crosses_link(after.deploy_root, relative)
        and path.is_file()
        and hashlib.sha256(world_bytes(path)).hexdigest() == declared
    )


def _crosses_link(root: Path, relative: str) -> bool:
    """Whether any component of *relative* below *root* is a symlink."""
    path = root
    for part in relative.split("/"):
        path = path / part
        if path.is_symlink():
            return True
    return False


def _i4_keep_gap(surface: str, after: Observation, output: str) -> str | None:
    """I4-X2: None for an announced, detected keep of user bytes; else what is missing."""
    if surface not in user_kept_cells(after, frozenset()):
        return ""
    paths = sorted(after.cell_paths[surface])
    silent = [p for p in paths if not re.search(rf"\bKept\b[^\n]*{re.escape(p)}", output)]
    if silent:
        return f" (I4-X2: the keep is not announced: {silent})"
    code, text = after.audit_ci or (0, "")
    flat = " ".join(text.split())
    unnamed = [p for p in paths if p not in flat]
    if code == 0 or unnamed:
        return f" (I4-X2: an undetected keep: audit --ci exited {code}, not naming {unnamed})"
    return None


def compile_home_record(deploy_root: Path) -> str:
    """The one APM-home file a compile of *deploy_root* may write (#4805).

    Compile records which routed instructions each Claude AGENTS.md it wrote
    carries, outside the repository, one file per output root keyed by its
    path (core/agents_md_compile_record.py).
    """
    key = hashlib.sha256(deploy_root.resolve().as_posix().encode("utf-8")).hexdigest()[:32]
    return f".apm/compiled-agents-md/{key}.json"


def compile_outputs_record(deploy_root: Path) -> str:
    """The APM-home list of every output a compile of *deploy_root* wrote (#5235).

    The uninstall re-anchor scan reads it, so an output written with --output
    outside compile's default placement is still checked.
    """
    return compile_home_record(deploy_root).replace("compiled-agents-md", "compiled-outputs", 1)


def _exact_write(
    path: str, exact: Collection[str], existed: Collection[str], kinds: Mapping[str, str]
) -> bool:
    """*path* is an exact allowed file written as a regular file, or a directory newly
    created to hold one; never a path below it, a symlink or a replaced ancestor."""
    for allowed in exact:
        if path == allowed:
            return kinds.get(path) == "file"
        if allowed.startswith(path + "/"):
            return kinds.get(path) == "directory" and path not in existed
    return False


# The shipped entrypoint's install verdict store under the APM home (#6295) is
# bookkeeping for I2 and I5: any command may record or probe it, and its listing
# probe moves directory times on every run. Its own scenarios pin its contents
# (tests/lifecycle/scenarios/test_converged_install_writes_nothing.py).
_VERDICT_STORE = (".apm/verdicts", ".apm/verdict.key")


# The user lockfile, per snapshot root that holds the user scope (never a project).
_USER_LOCKFILES = {"home": ".apm/apm.lock.yaml", "apm-home": "apm.lock.yaml"}


def kept_previous_pair(root_id: str, before, after) -> frozenset[str]:
    """The kept previous/ pair a step declares as written (#6330, QL rule (e)).

    Read from the product's own predicate on the user lockfile's fingerprints;
    empty for a project root and for a step that leaves an existing user
    lockfile unchanged (or creates or removes it).
    """
    from apm_cli.deps.previous_user_state import PREVIOUS_DIR, keeps_previous_pair

    def fingerprint(snapshot, path: str):
        entry = next((e for e in snapshot.entries if e.relative_path == path), None)
        return None if entry is None else entry.fingerprint

    lockfile = _USER_LOCKFILES.get(root_id)
    if lockfile is None:
        return frozenset()
    if not keeps_previous_pair(fingerprint(before, lockfile), fingerprint(after, lockfile)):
        return frozenset()
    folder = lockfile.rsplit("/", 1)[0] + "/" if "/" in lockfile else ""
    kept = f"{folder}{PREVIOUS_DIR}"
    return frozenset({kept, f"{kept}/apm.yml", f"{kept}/apm.lock.yaml"})


def _i5_write_set(
    before: Observation, after: Observation, result, model, op: Operation
) -> list[Violation] | None:
    del result, model
    if not (op.forbidden or op.read_only):
        return None
    found = []
    for root_id, snapshot in before.artifacts.snapshots:
        later = after.artifacts.snapshot(root_id)
        observed = _durable_changes(snapshot, later)
        allowed = op.allowed.get(root_id, ())
        renders = not (op.read_only or op.validate_only or "DRYRUN" in op.modifiers)
        exact: tuple[str, ...] = ()
        if root_id == "home" and op.name == "compile" and renders:
            # --root DIR writes (and keys its record by) DIR, resolved from the project.
            output = after.deploy_root / op.output_root if op.output_root else after.deploy_root
            exact = (compile_home_record(output), compile_outputs_record(output))
        existed = {entry.relative_path for entry in snapshot.entries}
        kinds = {entry.relative_path: entry.kind for entry in later.entries}
        if root_id == "home":
            observed = {p for p in observed if not any(_within(p, s) for s in _VERDICT_STORE)}
        observed -= kept_previous_pair(root_id, snapshot, later)
        # An allowed prefix admits its subtree and its exact ancestor directories.
        observed -= {
            path
            for path in observed
            if any(_within(path, a) or a.startswith(path + "/") for a in allowed)
            or _exact_write(path, exact, existed, kinds)
        }
        for prefix in op.forbidden.get(root_id, ()):
            hit = sorted(path for path in observed if _within(path, prefix))
            if hit:
                found.append(Violation("I5", f"{op.name} wrote {root_id}:{hit}"))
        if op.read_only and observed:
            found.append(Violation("I5", f"read-only {op.name} wrote {root_id}:{sorted(observed)}"))
    return found


def _i6_ascii(
    before, after, result: CommandResult | None, model, op: Operation
) -> list[Violation] | None:
    del before, after, model
    if result is None:
        return None
    found = []
    for stream, text in (("stdout", result.stdout), ("stderr", result.stderr)):
        if not text.isascii():
            bad = sorted({hex(ord(char)) for char in text if ord(char) > 0x7E})[:5]
            found.append(Violation("I6", f"{stream} has non-ASCII characters {bad}"))
    if op.json_output and result.returncode in (0, 1):
        try:
            json.loads(result.stdout)
        except ValueError as exc:
            found.append(Violation("I6", f"JSON mode printed invalid JSON: {exc}"))
    return found


def _i7_failure_preserves_state(
    before: Observation, after: Observation, result: CommandResult | None, model, op: Operation
) -> list[Violation] | None:
    if result is None or result.returncode == 0 or op.edit_only:
        return None
    found = []
    kept_writes = _i7_x2_kept_writes(op, result)
    # Law B: the reference is the state before plus the actor's writes during the step.
    actor = {rel for rel, sha in op.actor_writes.items() if _holds_bytes(after, rel, sha)}
    for rel in sorted(set(op.actor_writes) - actor):
        found.append(Violation("I7", f"failed {op.name} overwrote the user's save of {rel}"))
    moved: list[Violation] = []  # state moves designed partial progress may excuse
    moved_paths: set[str] = set()
    manifest_changed = after.state.manifest_bytes != before.state.manifest_bytes
    if manifest_changed and "apm.yml" not in op.actor_writes:  # a save is judged above
        moved.append(Violation("I7", f"failed {op.name} changed the manifest"))
        moved_paths.add("project:apm.yml")
    if after.state.lockfile_bytes != before.state.lockfile_bytes:
        message = f"failed {op.name} changed the lockfile"
        # I7-X2: an install that kept a user edit records what it wrote.
        if kept_writes is None:
            moved.append(Violation("I7", message))
            moved_paths.add("project:apm.lock.yaml")
    retirement = _i7_x1_retirement(before, after, model)
    if retirement is None and kept_writes:
        retirement = _i7_x2_retirement(before, after, model, kept_writes)
    if retirement is None:
        moved.append(Violation("I7", f"failed {op.name} changed deployed surfaces"))
        retirement = frozenset()
    report = _requested_report(result.command)
    changed = [
        path
        for path in _changed_paths(before.artifacts, after.artifacts)
        if path.split(":", 1)[1].rsplit("/", 1)[-1] not in {"apm.yml", "apm.lock.yaml"}
        and not any(_bookkeeping(path.split(":", 1)[1], prefix) for prefix in _FAILURE_BOOKKEEPING)
        and path.split(":", 1)[1] != report
        and not _within_retirement(path, retirement)
        and not (retirement and _RETIREMENT_BOOKKEEPING in path)
        and not _i7_x2_written(path, before, after, kept_writes)
        and not _i7_x3_user_write(path, before, after)
        and not _actor_write(path, before, after, actor)
    ]
    if changed:
        moved.append(Violation("I7", f"failed {op.name} changed durable files: {changed}"))
        moved_paths.update(changed)
    found += _i7_designed_partial_progress(before, after, result, op, moved, moved_paths)
    if not _announced(op, result):
        found.append(
            Violation("I7", f"failed {op.name} exited {result.returncode} without announcing why")
        )
    return found


def _actor_write(path: str, before: Observation, after: Observation, actor: set[str]) -> bool:
    """A save the actor made that holds its bytes, or a real folder created above one."""
    if not path.startswith("project:"):
        return False
    return path.split(":", 1)[1] in actor or _created_folder_above(path, before, after, actor)


def _protected_edits(before: Observation, after: Observation) -> list[str]:
    """The user's declared edits (``user_bytes``), as deploy-root snapshot paths."""
    root = after.deploy_root.resolve()
    ids = [rid for rid, snap in after.artifacts.snapshots if snap.root.resolve() == root]
    return [f"{rid}:{rel}" for rid in ids[:1] for rel in {*before.user_bytes, *after.user_bytes}]


def _flat_artifacts(artifacts: ArtifactSnapshotSet, paths: set[str]) -> dict[str, str]:
    return {
        f"{root_id}:{entry.relative_path}": f"{entry.kind}:{entry.fingerprint}"
        for root_id, snapshot in artifacts.snapshots
        for entry in snapshot.entries
        if f"{root_id}:{entry.relative_path}" in paths
    }


def _i7_designed_partial_progress(
    before: Observation,
    after: Observation,
    result: CommandResult,
    op: Operation,
    moved: list[Violation],
    moved_paths: set[str],
) -> list[Violation]:
    """I7's state moves, unless they are designed partial progress (QL ruling, #6966).

    The predicate sees only the paths I7 found moved (its bookkeeping exemptions
    stand) and holds only with the remedy the step ran: then the moves are excused.
    """
    if not moved or op.remedy is None:
        return moved
    # A folder above an owned path is judged by the files under it, each one (QL 23:45).
    judged = {p for p in moved_paths if not any(own.startswith(p + "/") for own in op.own_writes)}
    problems = designed_partial_progress(
        _flat_artifacts(before.artifacts, judged),
        _flat_artifacts(after.artifacts, judged),
        own_writes=op.own_writes,
        edited=[f"project:{rel}" for rel in op.actor_writes] + _protected_edits(before, after),
        failure_output=result.stdout + result.stderr,
        remedy=op.remedy,
    )
    if not problems:
        return []
    return moved + [
        Violation("I7", f"failed {op.name} is not designed partial progress: {problem}")
        for problem in problems
    ]


_KEPT_LINE = re.compile(r"\bKept \S.*?: ")
_KEPT_WRITTEN = re.compile(
    r"This install wrote (\d+) file\(s\), recorded in apm\.lock\.yaml:\n((?:[ \t]+\S[^\n]*\n?)*)"
)


def _i7_x2_kept_writes(op: Operation, result: CommandResult) -> frozenset[str] | None:
    """I7-X2: the files a failed install that kept a user edit wrote, or None.

    An install that keeps a proven edit blocking an update, or an unproven
    mismatch (#4360, #4626), exits 1 yet writes the outputs it proved APM
    wrote and the lockfile recording them. The exception is closed: a Kept
    line names the edit and every written file is listed under "This install
    wrote N file(s)"; nothing else may change (the exit code is exactly 1).
    """
    if result.returncode != 1 or (op.command or op.name.split("-", 1)[0]) not in {
        "install",
        "update",
    }:
        return None
    text = f"{result.stdout}\n{result.stderr}"
    if not _KEPT_LINE.search(text):
        return None
    written: set[str] = set()
    # File-level keeps (finalize) and LSP entry keeps each list what they wrote.
    for match in _KEPT_WRITTEN.finditer(text):
        listed = {line.strip() for line in match.group(2).splitlines() if line.strip()}
        if len(listed) != int(match.group(1)):
            return None
        written |= listed
    return frozenset(written)


def _i7_x2_retirement(
    before: Observation, after: Observation, model, kept_writes: frozenset[str]
) -> frozenset[str] | None:
    """I7-X2: a kept-edit install may deploy a new surface whose every file it lists.

    The rest of the surface change still meets I7-X1.
    """
    appeared = after.deployed - before.deployed
    if any(not after.cell_paths.get(cell, frozenset()) <= kept_writes for cell in appeared):
        return None
    return _i7_x1_retirement(before, replace(after, deployed=after.deployed - appeared), model)


def _i7_x2_written(
    path: str, before: Observation, after: Observation, kept_writes: frozenset[str] | None
) -> bool:
    """I7-X2: *path* is a listed write, or a directory created only to hold one.

    Listed writes are relative to the deploy root; the same relative path
    under another snapshot root is never covered. A created ancestor must be a
    real directory: a new symlink or file at that path is an unlisted change.
    """
    if not kept_writes:
        return False
    root, relative = path.split(":", 1)
    snapshot = before.artifacts.snapshot(root)
    if snapshot.root.resolve() != before.deploy_root.resolve():
        return False
    if relative in kept_writes:
        return True
    if relative in snapshot.paths:
        return False
    created = next(
        (e for e in after.artifacts.snapshot(root).entries if e.relative_path == relative), None
    )
    return (
        created is not None
        and created.kind == "directory"
        and any(write.startswith(relative + "/") for write in kept_writes)
    )


def _requested_report(command) -> str | None:
    """The relative ``-o/--output`` file a command was asked to write, if any.

    A failing ``audit --ci -o report.sarif`` still writes its report: that is
    the output it was asked for, not state the failure changed.
    """
    args = list(command or ())
    for index, arg in enumerate(args):
        if arg in ("-o", "--output") and index + 1 < len(args):
            value = args[index + 1]
        elif arg.startswith("--output="):
            value = arg.split("=", 1)[1]
        else:
            continue
        return None if Path(value).is_absolute() else Path(value).as_posix()
    return None


def _bookkeeping(path: str, prefix: str) -> bool:
    """*path* is bookkeeping under *prefix*, or a directory created on the way to it."""
    return _within(path, prefix) or _within(prefix, path)


# Retiring a file rewrites its receipt (under APM_HOME at user scope).
_RETIREMENT_BOOKKEEPING = "deployment-receipts/"


def _designed_progress(before, after, result, model, op, missing: set[str]) -> bool:
    """I1-X4: the failed step passes I7 as designed partial progress, and owns *missing*."""
    if before is None or result is None or op is None or op.remedy is None:
        return False
    if result.returncode == 0 or _i7_failure_preserves_state(before, after, result, model, op):
        return False
    owned = op.own_writes
    return all(
        any(f"project:{path}" == own or f"project:{path}".startswith(own + "/") for own in owned)
        for path in missing
    )


def _within_retirement(path: str, retirement: frozenset[str]) -> bool:
    """A retired file, or an ancestor directory its cleanup left empty and removed."""
    return path in retirement or any(retired.startswith(path + "/") for retired in retirement)


def _i7_x1_retirement(before: Observation, after: Observation, model) -> frozenset[str] | None:
    """I7-X1: the files a failed command may still remove, or None when it changed more.

    Deny wins (#3944): removing a deployed executable whose current decision
    is deny or revoked is applied even when the command then fails (for
    example ``install --frozen``, #4043). The exception is closed: no surface
    may appear and no allowed surface may go; only the retired surfaces' own
    files (and the directories their cleanup emptied) may change.
    """
    if after.deployed == before.deployed:
        return frozenset()
    retired = before.deployed - after.deployed
    if after.deployed - before.deployed or retired & model.allowed_surfaces():
        return None
    return frozenset().union(*(before.surface_paths.get(kind, ()) for kind in retired))


# Bookkeeping a failed command may still write: receipts, logs, caches, CLI state.
_FAILURE_BOOKKEEPING = (
    ".apm/deployment-receipts",
    ".apm/logs",
    ".apm-local",
    ".local/state/gh",
    ".cache/apm",
    # Recovery data a failed install retains and announces, for a safe manual restore.
    "apm_modules/.apm-resolution-staging",
)
# A failed command announces its failure: an [x] line or an error/failure word.
_FAILURE_ANNOUNCEMENT = re.compile(
    r"\[x\]|\berror\b|\bfail|\bdenied\b|\bnot found\b|\babort|\bcannot\b|\binvalid\b|\brefus",
    re.I,
)
# I7 and O5: 'apm audit' exits 2 on warning-only findings (reference/cli/audit.md, Exit
# codes) and says so in its summary line; only that command and exit qualify.
_AUDIT_WARNING_EXIT = re.compile(r"^\[!\] \d+ warning\(s\) in \d+ file\(s\)", re.M)


def audit_warning_exit(command: str, returncode: int, output: str) -> bool:
    """An 'apm audit' that exits 2 and announces its warning-only findings (I7, O5)."""
    return command == "audit" and returncode == 2 and bool(_AUDIT_WARNING_EXIT.search(output))


def _announced(op: Operation, result: CommandResult) -> bool:
    """Whether a failed command says why it failed (I7)."""
    output = result.stdout + result.stderr
    command = op.command or op.name.split("-", 1)[0]
    return bool(_FAILURE_ANNOUNCEMENT.search(output)) or audit_warning_exit(
        command, result.returncode, output
    )


def _i8_exit_code(
    before, after, result: CommandResult | None, model, op: Operation
) -> list[Violation] | None:
    del before, after, model
    if result is None:
        return None
    from tests.utils.lifecycle_evidence import stops_on_symlink_loop

    contract = op.exit_contract
    found = []
    if result.returncode not in contract:
        found.append(
            Violation("I8", f"exit code {result.returncode} is outside {sorted(contract)}")
        )
    found.extend(
        Violation("I8", f"{stream} has an uncaught symlink loop error")
        for stream, text in (("stdout", result.stdout), ("stderr", result.stderr))
        if stops_on_symlink_loop(text)
    )
    return found


_SCREEN_CONTROL = re.compile(r"\r|\n|\x1b\[2K|\x1b\[(\d*)A")
_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def _overwrite_columns(row: str, chunk: str) -> str:
    """Write ``chunk`` at column 0 of ``row``: a terminal overwrites only the
    columns written, so the old row past the chunk's visible width stays. CSI
    sequences (colour, cursor show or hide) take no column on either side."""
    width, at = len(_CSI.sub("", chunk)), 0
    while width and at < len(row):
        escape = _CSI.match(row, at)
        at, width = (escape.end(), width) if escape else (at + 1, width - 1)
    return chunk + row[at:]


def _persistent_lines(text: str) -> list[str]:
    """The lines a terminal keeps after the command ends. A Rich Live frame is
    transient: it is overwritten after a carriage return (only up to the
    columns the new text covers), or erased (``ESC[2K``)
    once the cursor moves back up (``ESC[<n>A``) to redraw. A pty writes
    ``\r\n`` for a newline, so that pair still ends a line. A kept line is the
    text the terminal shows: every CSI sequence is dropped, so a row that held
    only control codes is empty."""
    rows, row, overwrite, at = [""], 0, False, 0
    text = text.replace("\r\n", "\n")
    for match in [*_SCREEN_CONTROL.finditer(text), None]:
        chunk = text[at : match.start() if match else len(text)]
        if chunk:
            rows[row] = _overwrite_columns(rows[row], chunk) if overwrite else rows[row] + chunk
            overwrite = False
        if match is None:
            break
        at, control = match.end(), match.group(0)
        if control == "\n":
            row, overwrite = row + 1, False
            rows.extend([""] * (row + 1 - len(rows)))
        elif control == "\r":
            overwrite = True
        elif control == "\x1b[2K":
            rows[row] = ""
        else:
            row = max(0, row - int(match.group(1) or 1))
    return [line for row_text in rows for line in _CSI.sub("", row_text).splitlines()]


def _i9_no_noise(before, after, result: CommandResult | None, model, op) -> list[Violation] | None:
    """One violation per distinct duplicated line, so a cell for one cause never hides another."""
    del before, after, model, op
    if result is None:
        return None
    # apm run forwards a script's own output: its repeats are not APM's, so no
    # repeat is judged and no receipt is earned; a traceback still fails.
    subcommand = next((arg for arg in _apm_argv(result.command) if not arg.startswith("-")), "")
    if subcommand == "run":
        tracebacks = [
            Violation("I9", f"{stream} has a Python traceback")
            for stream, text in (("stdout", result.stdout), ("stderr", result.stderr))
            if "Traceback (most recent call last)" in text
        ]
        return tracebacks or None
    lines = [line.rstrip() for line in _persistent_lines(result.stdout) if line.strip()]
    found = []
    consecutive = dict.fromkeys(
        first.strip() for first, second in itertools.pairwise(lines) if first == second
    )
    found.extend(Violation("I9", f"identical consecutive line: {line!r}") for line in consecutive)
    # Each package block ("[+] <package>") reports its own integrations, so the
    # same line under two packages is not noise; twice in one block is.
    seen: set[str] = set()
    repeated: dict[str, None] = {}
    for line in lines:
        if line.lstrip().startswith("[+]"):
            seen = set()
        elif "integrated" in line:
            if line.strip() in seen and line.strip() not in consecutive:
                repeated[line.strip()] = None
            seen.add(line.strip())
    found.extend(Violation("I9", f"duplicate 'integrated' line: {line!r}") for line in repeated)
    # A warning about one condition prints once per command, however many
    # targets or servers share it (#6368): any repeated [!] line is noise.
    # Console wraps are undone first, so two warnings sharing a wrapped opening
    # line stay distinct.
    from tests.lifecycle.world.builder import WORLD_COLUMNS
    from tests.utils.lifecycle_evidence import _logical_lines

    warnings = [
        line.strip()
        for text in (result.stdout, result.stderr)
        for line in _logical_lines(text, WORLD_COLUMNS)
        if line.lstrip().startswith("[!]")
    ]
    found.extend(
        Violation("I9", f"repeated warning: {line!r}")
        for line in dict.fromkeys(warnings)
        if warnings.count(line) > 1 and line not in consecutive
    )
    # A duplicate that a strict known output cell owns is reported by the global
    # output hook on the same command; the family law does not report it twice.
    from tests.utils.lifecycle_evidence import owned_duplicate_lines

    owned = owned_duplicate_lines(result)
    unowned = [v for v in found if _duplicated_line(v.message) not in owned]
    excused = len(unowned) < len(found)
    found = _family_cells(result, unowned)
    for stream, text in (("stdout", result.stdout), ("stderr", result.stderr)):
        if "Traceback (most recent call last)" in text:
            found.append(Violation("I9", f"{stream} has a Python traceback"))
    # An owned (known) duplicate is an expected failure, never a pass: when it is
    # the only finding, the law is withheld (no I9 receipt).
    if not found and (excused or _owned_by_family_cell(result)):
        return None
    return found


def _apm_argv(command) -> tuple[str, ...]:
    """APM's own arguments: everything after the FIRST launcher, so an option value
    named like the binary (``-o apm``) is never taken for it."""
    from tests.utils.lifecycle_evidence import is_apm_entry_point

    command = tuple(command)
    for index in range(1, len(command) + 1):
        if is_apm_entry_point(command[:index]):
            return command[index:]
    return ()


def _covering_family_cells(result: CommandResult) -> list:
    from tests.utils.lifecycle_evidence import KNOWN_OUTPUT_CELLS

    args = _apm_argv(result.command)

    # The defect spans both streams: a fix that drops the stdout copy must still
    # leave the cell covering (on stderr), so it reports that it no longer fails.
    def covers(cell) -> bool:
        if cell.covers(args, "", result.stdout):
            return True
        printed = re.search(cell.stdout_summary, result.stdout, re.MULTILINE)
        return printed is None and cell.covers(args, "", result.stderr)

    return [
        cell
        for cell in KNOWN_OUTPUT_CELLS
        if cell.family_only and cell.law == "I9" and covers(cell)
    ]


def _owned_by_family_cell(result: CommandResult) -> bool:
    return bool(_covering_family_cells(result))


def _family_cells(result: CommandResult, found: list[Violation]) -> list[Violation]:
    """Excuse what a STRICT family-only known cell owns; a cell that owns nothing fails."""
    from tests.lifecycle.world.builder import WORLD_COLUMNS
    from tests.utils.lifecycle_evidence import _logical_lines

    for cell in _covering_family_cells(result):
        # The cell owns exactly its defect: one summary on each stream, both in
        # its warning form; any extra summary of any status is not owned.
        streams = [_logical_lines(text, WORLD_COLUMNS) for text in (result.stdout, result.stderr)]
        warned = [sum(bool(re.fullmatch(cell.output, line)) for line in lines) for lines in streams]
        printed = [
            sum(bool(re.fullmatch(cell.stdout_summary or cell.output, line)) for line in lines)
            for lines in streams
        ]
        owned = warned == [1, 1] and printed == [1, 1]
        mine = [v for v in found if re.fullmatch(cell.message, v.message)] if owned else []
        if not mine:
            found.append(
                Violation(
                    "I9",
                    f"known cell {cell.id} ({cell.issue}) did not fail; "
                    "the defect now passes, so remove the cell",
                )
            )
        found = [v for v in found if v not in mine]
    return found


def _duplicated_line(message: str) -> str | None:
    match = re.search(r": '(.*)'$", message)
    return match.group(1) if match else None


def _fold(path: str) -> str:
    """A path as the volume compares it: case-insensitive on Windows (C:\\Dotfiles is c:\\dotfiles)."""
    import sys

    return path.casefold() if sys.platform == "win32" else path


def _link_targets(artifacts: ArtifactSnapshotSet) -> dict[tuple[str, str], list[str]]:
    """``(root id, folded root-relative target) -> ["<root id>:<link>", ...]``, every
    captured link whose target lies inside a captured root (two links may share one
    target), from the recorded readlink strings only. A target through other captured
    links (chained hops) is followed to where it lands. O(links^2) per snapshot set."""
    import os

    from apm_cli.utils.path_security import strip_extended_prefix_text

    def canonical(path: object) -> str:
        # Windows readlink and resolve may spell a path \\?\C:\... or \\?\UNC\...
        return _fold(os.path.normpath(strip_extended_prefix_text(os.fspath(path))))

    roots = [(root_id, canonical(snap.root)) for root_id, snap in artifacts.snapshots]
    links: dict[str, tuple[str, str, str]] = {}  # link path -> (root id, link, target)
    for root_id, snapshot in artifacts.snapshots:
        for entry in snapshot.entries:
            if entry.kind != "symlink" or not entry.fingerprint:
                continue
            link = os.path.join(canonical(snapshot.root), *entry.relative_path.split("/"))
            target = canonical(os.path.join(os.path.dirname(link), canonical(entry.fingerprint)))
            links[link] = (root_id, entry.relative_path, target)

    def resolved(lexical: str) -> str:
        # Follow captured link hops: a target, or an ancestor of it, that is itself a
        # captured link (home/.claude -> .config/claude with home/.config -> dotfiles).
        # A cycle keeps the lexical target.
        target, seen = lexical, set()
        while True:
            hop = max(
                (path for path in links if target == path or target.startswith(path + os.sep)),
                key=len,
                default=None,
            )
            if hop is None:
                return target
            if hop in seen:
                return lexical
            seen.add(hop)
            target = canonical(links[hop][2] + target[len(hop) :])

    targets: dict[tuple[str, str], list[str]] = {}
    for root_id, relative_path, lexical in links.values():
        target = resolved(lexical)
        best: tuple[str, str, str] | None = None
        for other_id, base in roots:
            if target == base or target.startswith(base + os.sep):
                rel = os.path.relpath(target, base).replace(os.sep, "/")
                rel = "" if rel == "." else rel
                if best is None or len(base) > len(best[1]):
                    best = (other_id, base, rel)
        if best is not None:
            # The most specific (longest) containing root names the target.
            targets.setdefault((best[0], best[2]), []).append(f"{root_id}:{relative_path}")
    return targets


def removals_through_links(
    before: ArtifactSnapshotSet,
    after: ArtifactSnapshotSet,
    *,
    proven: tuple[str, frozenset[str]] | None = None,
) -> list[str]:
    """I10: each path present in *before* and absent in *after* that lies below a link
    or below a captured link's target (links.scope_policy, #6453).

    Removing a link itself (unlinking it) deletes nothing through it and is allowed.
    I10-X1: *proven* is ``(deploy root id, lock-recorded paths)`` for ``uninstall -g``;
    a removal through a user-owned link in that root of a recorded path, or of a
    directory that holds recorded paths, is the authorized #5578 cleanup and is allowed.
    A recorded directory never vouches for an unrecorded file below it: that file is
    judged on its own and flagged.

    O(links) to map targets plus O(removed paths x depth); no filesystem call.
    """
    targets = _link_targets(before)
    found = []
    for root_id, snapshot in before.snapshots:
        removed = snapshot.diff(after.snapshot(root_id)).removed
        links = {entry.relative_path for entry in snapshot.entries if entry.kind == "symlink"}
        directories = {e.relative_path for e in snapshot.entries if e.kind == "directory"}
        for path in sorted(removed):
            if path.rsplit("/", 1)[-1] in _BOOKKEEPING_NAMES:
                continue
            parts = path.split("/")
            chain = ["/".join(parts[: n + 1]) for n in range(len(parts))]
            linked = next((p for p in chain[:-1] if p in links), None)
            if linked is not None:
                found.append(f"removed {root_id}:{path} at link {root_id}:{linked}")
                continue
            if path in links:
                continue  # unlinking, even a link another link targets, deletes nothing
            # Most specific link target first: a deeper link can prove a removal a
            # shallower one (a link to an enclosing directory) cannot.
            hits = [p for p in reversed(("", *chain)) if (root_id, _fold(p)) in targets]
            if not hits:
                continue
            directory = path in directories
            if proven is not None and any(
                _proven_through(via, path[len(hit) :], proven, directory)
                for hit in hits
                for via in targets[(root_id, _fold(hit))]
            ):
                continue
            found.append(
                f"removed {root_id}:{path} through link {targets[(root_id, _fold(hits[0]))][0]}"
            )
    return found


def _proven_through(
    via: str, tail: str, proven: tuple[str, frozenset[str]], directory: bool
) -> bool:
    """Whether *tail* below link *via* ("<root id>:<link>") is a lock-recorded deploy path,
    or, for a *directory*, holds one (the cleanup of a directory APM's records live in).

    *proven* holds folded paths; the path through the link is folded the same way.
    """
    link_root, _, link = via.partition(":")
    deploy_root, recorded = proven
    if link_root != deploy_root or _fold(link) in recorded:
        return False  # only a user-owned link in the deploy root carries the exemption
    path = _fold(f"{link}/{tail.lstrip('/')}".rstrip("/"))
    if path in recorded:
        return True
    return directory and any(r.startswith(path + "/") for r in recorded)


def _deploy_root_id(observation: Observation) -> str | None:
    import os

    target = os.path.normpath(observation.deploy_root)
    for root_id, snapshot in observation.artifacts.snapshots:
        if os.path.normpath(snapshot.root) == target:
            return root_id
    return None


def _i10_no_removal_through_a_link(
    before: Observation, after: Observation, result, model, op: Operation
) -> list[Violation] | None:
    del result, model
    # A command's law: a scenario's own edit (it may remove its own link) is not judged.
    if before is None or after is None or op.edit_only:
        return None
    proven = None
    # Only the op #5578 authorizes; install and update retire nothing through a link.
    uninstall = (op.command or op.name.split("-", 1)[0]) == "uninstall"
    deploy_root = _deploy_root_id(before) if before.user_scope and uninstall else None
    if deploy_root is not None:
        recorded = _lock_recorded(before.lock)
        proven = (deploy_root, frozenset(_fold(p.rstrip("/")) for p in recorded))
    found = removals_through_links(before.artifacts, after.artifacts, proven=proven)
    return [Violation("I10", f"{op.name} {message}") for message in found]


_UNMANAGED_CLAIM = "not managed by APM"


def _lock_recorded_paths(observation: Observation | None) -> frozenset[str]:
    """Every deploy-root-relative path a lock dependency records as deployed."""
    lock = observation.lock if observation is not None else None
    if lock is None:
        return frozenset()
    return frozenset(
        path for dependency in lock.dependencies.values() for path in dependency.deployed_files
    )


def _i5_ownership_claims(before, after, result: CommandResult | None) -> list[Violation]:
    """I5-X1: a line saying "not managed by APM" never names a path the lock records."""
    if result is None:
        return []
    recorded = _lock_recorded_paths(before) | _lock_recorded_paths(after)
    # A path holding bytes the scenario declared as a user write is the user's
    # content now; calling it unmanaged is the truthful claim (I1-X2).
    for observation in (before, after):
        recorded -= set(getattr(observation, "user_bytes", None) or ())
    found = []
    for text in (result.stdout, result.stderr):
        for line in text.splitlines():
            if _UNMANAGED_CLAIM not in line:
                continue
            named = sorted(path for path in recorded if path in line)
            if named:
                found.append(
                    Violation("I5", f"calls lock-recorded {named} unmanaged: {line.strip()!r}")
                )
    return found


def _i5_write_set_and_claims(
    before: Observation, after: Observation, result, model, op: Operation
) -> list[Violation] | None:
    found = _i5_write_set(before, after, result, model, op)
    claims = _i5_ownership_claims(before, after, result)
    if found is None:
        return claims or None
    return [*found, *claims]


def apm_home_snapshot(apm_home: Path | None) -> ArtifactSnapshot | None:
    """Law C's APM_HOME capture for an Observation (None when the world has none)."""
    return None if apm_home is None else ArtifactSnapshot.capture(Path(apm_home))


def refused(result: CommandResult | None, injected_fault: bool = False) -> bool:
    """Law C judges this command: it refused and no fault was injected (law_c.judged)."""
    return law_c.judged(result, injected_fault)


def _c_writes(
    before: ArtifactSnapshotSet,
    after: ArtifactSnapshotSet,
    homes: tuple[ArtifactSnapshot | None, ArtifactSnapshot | None] = (None, None),
) -> list[tuple[str, str, str]]:
    """Every raw entry change across the observed roots, APM_HOME included."""
    earlier, later = dict(before.snapshots), dict(after.snapshots)
    if homes[0] is not None and homes[1] is not None:
        earlier["apm_home"], later["apm_home"] = homes
    return law_c.writes(earlier, later)


def refusal_writes(
    before: Observation | ArtifactSnapshotSet,
    after: Observation | ArtifactSnapshotSet,
    result: CommandResult,
    op: Operation,
    model=None,
) -> list[str]:
    """Law C: the writes a refusing command made that no exemption covers."""
    observed = isinstance(before, Observation) and isinstance(after, Observation)
    homes = (before.apm_home, after.apm_home) if observed else (None, None)
    report = _requested_report(result.command)
    kept = _i7_x2_kept_writes(op, result)
    retirement = _i7_x1_retirement(before, after, model) if observed and model else None
    if observed and model and retirement is None and kept:
        retirement = _i7_x2_retirement(before, after, model, kept)
    captured = dict(_artifacts(after).snapshots)
    images = law_c.unlocked_local_images(captured)
    allowed = (
        law_c.kept_contract(kept)
        | law_c.empty_apm_dirs(captured)
        | law_c.marketplace_index(captured, result)
    )
    if not law_c.denial(result):
        allowed |= law_c.content_cache(captured)
    found = [
        f"{root_id}:{path}"
        for root_id, path, change in _c_writes(_artifacts(before), _artifacts(after), homes)
        if not law_c.exempt(root_id, path, report, change)
        and f"{root_id}:{path}" not in allowed
        and not (kept is not None and law_c.kept_receipt(root_id, path))
        and not any(law_c.within(f"{root_id}:{path}", image) for image in images)
        and not _within_retirement(f"{root_id}:{path}", retirement or frozenset())
        and not _retirement_record(path, retirement)
    ]
    return law_c.without_actor(found, op.actor_paths)


def _retirement_record(path: str, retirement: frozenset[str] | None) -> bool:
    """Law C: the I7-X1 retirement's own bookkeeping, only when a retirement happened."""
    return bool(retirement) and _RETIREMENT_BOOKKEEPING in path


def _c_message(op_name: str, result: CommandResult, writes: list[str]) -> str:
    return law_c.message(op_name, result, writes)


def _c_refusal_writes_nothing(
    before: Observation, after: Observation, result: CommandResult | None, model, op: Operation
) -> list[Violation] | None:
    """Law C: a refusal writes nothing, whatever its exit code."""
    if before is None or after is None or not refused(result, op.injected_fault) or op.edit_only:
        return None
    writes = refusal_writes(before, after, result, op, model)
    return [Violation("C", _c_message(op.name, result, writes))] if writes else []


# Steps that deploy (a deny or revoke defers to the next of them, I4).
_I11_OPS = frozenset({"install", "update", "bundle-install", "mcp-install"})


def _i11_consent_covers_deploy(
    before: Observation | None,
    after: Observation | None,
    result: CommandResult | None,
    model,
    op: Operation,
) -> list[Violation] | None:
    """CONSENT-COVERS-DEPLOY: every deployed executable is disclosed and approved.

    Judged on a successful install-family step at project scope; a refused one
    keeps its state (I7), so it deploys nothing I11 has not judged.
    """
    del before, model
    if (
        after is None
        or after.consent is None
        or not op.mutating
        or op.family not in _I11_OPS
        or op.scope != "project"
        or (result is not None and result.returncode != 0)
    ):
        return None
    return [
        Violation("I11", f"{op.name}: {problem}") for problem in consent_law.problems(after.consent)
    ]


_CHECKS: dict[str, _Check] = {
    "I1": _i1_lock_deployed,
    "I2": _i2_idempotence,
    "I3": _i3_frozen_audit,
    "I4": _i4_gate_monotonicity,
    "I5": _i5_write_set_and_claims,
    "I6": _i6_ascii,
    "I7": _i7_failure_preserves_state,
    "I8": _i8_exit_code,
    "I9": _i9_no_noise,
    "I10": _i10_no_removal_through_a_link,
    "C": _c_refusal_writes_nothing,
    "I11": _i11_consent_covers_deploy,
}
_OUTPUT_LAWS = ("I6", "I8", "I9")


def durable_changes(before: Observation, after: Observation) -> list[str]:
    """Durable writes between two observations: files without bookkeeping, plus lock semantics.

    A command may take the operation lock (``.apm-lifecycle.lock``) or refresh
    its version check without writing durable state; those never count.
    """
    changed = _changed_paths(before.artifacts, after.artifacts)
    if after.state.semantic_bytes != before.state.semantic_bytes:
        changed.append("lock or manifest semantics")
    return changed


# A converged command writes nothing (P-LAW-idempotency.byte_stable). A same-bytes
# rewrite passes every digest comparison, so this oracle compares identity stamps
# (inode, mtime_ns, ctime_ns) of every file under the project, apm_modules and its
# _local package images included. Git's own state is not the command's write.
_NOT_THE_COMMANDS = (".git/",)


def project_stamps(project: Path) -> dict[str, FileStamp]:
    """Identity stamp of every file under *project* (``apm_modules`` included)."""
    return {
        path: stamp
        for path, stamp in capture_stamps(project, ("**/*",)).items()
        if not path.startswith(_NOT_THE_COMMANDS)
    }


def project_writes(before: Mapping[str, FileStamp], after: Mapping[str, FileStamp]) -> list[str]:
    """Files created, removed, rewritten or replaced between two :func:`project_stamps`."""
    return touched(dict(before), dict(after))


def _changed_paths(before: ArtifactSnapshotSet, after: ArtifactSnapshotSet) -> list[str]:
    """Changed files, comparing the lockfile semantically (generation time may move)."""
    changed = []
    for root_id, snapshot in before.snapshots:
        for path in sorted(_durable_changes(snapshot, after.snapshot(root_id))):
            if root_id == "home" and any(_within(path, store) for store in _VERDICT_STORE):
                continue
            if path.rsplit("/", 1)[-1] != "apm.lock.yaml":
                changed.append(f"{root_id}:{path}")
    return changed


def _within(path: str, prefix: str) -> bool:
    if prefix == "*":
        return True
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


# --- Generated obligations (security tables and journey step oracles) -------
#
# ``check_obligation`` is the one entry point that credits a generated
# obligation id (``tests/lifecycle/obligation_space.py``). The caller passes
# the facts to check; the oracle checks them itself against the snapshots,
# the egress log and the command result, and writes the receipt only when
# every fact holds. Required strengths: ``unit`` needs an owner-level value
# comparison; ``e2e`` needs a CLI result; ``e2e-evidence`` also needs a state
# fact (snapshot paths, unchanged bytes, egress log or persisted-secret scan).

OBLIGATION_ORACLE = "OBLIGATION"
_UNSET = object()


@dataclass(frozen=True)
class Evidence:
    """Facts ``check_obligation`` verifies for one generated obligation."""

    # Root id -> relative paths that must be absent / present after the step.
    absent: Mapping[str, Collection[str]] = field(default_factory=dict)
    present: Mapping[str, Collection[str]] = field(default_factory=dict)
    # Root id -> path prefixes whose entries must be byte-identical before and after.
    unchanged: Mapping[str, Collection[str]] = field(default_factory=dict)
    # Egress log entries of the step (dicts with at least ``host``).
    egress: tuple[Mapping[str, object], ...] | None = None
    egress_absent_hosts: Collection[str] = ()
    egress_present_hosts: Collection[str] = ()
    # Values that must appear in no file under the after roots and in no output.
    secrets_absent: Collection[str] = ()
    exit: int | Collection[int] | None = None
    # Regexes that must / must not match the combined output.
    output_matches: Collection[str] = ()
    output_forbids: Collection[str] = ()
    # Parsed ``apm list`` facts (``tests/lifecycle/list_oracle.py``), each a parsed
    # path plus the value it must equal: a JSON path or ``@<view>`` of the stdout
    # document, and a text view name (rows, summary, footer, ...). A parse failure
    # is a problem, never a pass.
    json_equal: Mapping[str, object] = field(default_factory=dict)
    rows_equal: Mapping[str, object] = field(default_factory=dict)
    ascii_output: bool = False
    # Owner-level value comparison (``unit`` strength, golden transcripts).
    expected: object = _UNSET
    observed: object = _UNSET

    def assertion_facts(self) -> bool:
        """At least one checked fact: state, an output fact, or an expected/observed pair.

        A pinned exit code is the CLI result's expected/observed pair.
        """
        return bool(
            self.state_facts()
            or self.output_matches
            or self.output_forbids
            or self.json_equal
            or self.rows_equal
            or self.ascii_output
            or self.exit is not None
            or self.expected is not _UNSET
        )

    def state_facts(self) -> bool:
        """A path, egress or persisted-secret predicate that names something to check.

        An empty path collection or an egress log with no host expectation checks nothing.
        """
        paths = (self.absent, self.present, self.unchanged)
        return bool(
            any(any(map(len, rows.values())) for rows in paths)
            or (
                self.egress is not None
                and bool(self.egress_absent_hosts or self.egress_present_hosts)
            )
            or self.secrets_absent
        )


def _artifacts(value: Observation | ArtifactSnapshotSet | None) -> ArtifactSnapshotSet | None:
    return value.artifacts if isinstance(value, Observation) else value


# Gate-matrix steps whose admitted primitive must be deployed afterwards (t9, #4981).
_RESOLVING_OPS = frozenset({"install", "install-frozen", "update"})
_ADMITTING_GATES = frozenset({"none", "allowed"})


def dimension_problems(
    cell_id: str,
    after: Observation | ArtifactSnapshotSet | None,
    result: CommandResult | None,
) -> list[str]:
    """A resolving step that credits an admitted primitive must leave it deployed.

    The witness then exercised the cell's PRIM, not just the command: a gate-matrix id
    ``G1|<op>|<prim>|<gate>|<scope>`` whose gate admits the primitive, on a successful
    install or update, needs that primitive among the deployed surfaces afterwards. A
    withheld (parked, denied, revoked) primitive is exercised by the gate's decision.
    """
    parts = cell_id.split("|")
    if parts[0] != "G1" or len(parts) < 5 or not isinstance(after, Observation):
        return []
    op, prim, gate = parts[1], parts[2], parts[3]
    if op not in _RESOLVING_OPS or gate not in _ADMITTING_GATES:
        return []
    if result is None or result.returncode != 0:
        return []
    if any(cell.split("/")[1:2] == [prim] for cell in after.deployed):
        return []
    return [f"{cell_id}: the admitted {prim} is not deployed after {op}; nothing exercised it"]


def check_obligation(
    cell_id: str,
    *,
    strength: str,
    before: Observation | ArtifactSnapshotSet | None = None,
    after: Observation | ArtifactSnapshotSet | None = None,
    result: CommandResult | None = None,
    evidence: Evidence,
    scope: str = "project",
    single_command: bool = True,
    injected_fault: bool = False,
    actor_paths: Collection[str] = (),
) -> None:
    """Check *evidence* for generated obligation *cell_id*; emit its receipt if it holds.

    Law C judges the window only when it brackets *result* alone (*single_command*): a
    step that runs several commands has each judged in its own window by
    ``check_cross_cutting`` and the driver, never their sum against the last one. An
    *injected_fault* makes the step a failure for I7, not a refusal (QL ruling A);
    *actor_paths* are the test actor's own writes."""
    problems = _strength_problems(strength, before, after, result, evidence)
    problems += _evidence_problems(_artifacts(before), _artifacts(after), result, evidence)
    problems += dimension_problems(cell_id, after, result)
    judged = single_command and refused(result, injected_fault)
    if judged and before is not None and after is not None:
        # Law C runs on every generated step too, not only on machine and row steps.
        op = _obligation_op(cell_id, result, actor_paths)
        writes = refusal_writes(before, after, result, op)
        problems += [f"C: {_c_message(cell_id, result, writes)}"] if writes else []
    params: dict[str, object] = {"obligation": cell_id, "strength": strength}
    params.update(observed_dimensions(scope, before, result))
    problems += receipts.unexercised_dimensions(cell_id, params)
    assert not problems, f"{cell_id}:\n" + "\n".join(problems) + _evidence(result)
    pre, post = _artifacts(before), _artifacts(after)
    receipts.emit(
        receipts.Receipt(
            node=receipts.current_node(),
            params=params,
            pre_digest=_artifact_digest(pre),
            argv=tuple(result.command) if result is not None else (),
            scope=scope,
            post_digest=_artifact_digest(post),
            oracle_id=OBLIGATION_ORACLE,
            outcome="refusal" if result is not None and result.returncode != 0 else "success",
            lane=receipts.current_lane(),
        )
    )


def _obligation_op(
    cell_id: str, result: CommandResult, actor_paths: Collection[str] = ()
) -> Operation:
    """The step a generated obligation ran, as Law C needs it (its CLI command name)."""
    words = [arg for arg in list(result.command or ())[1:] if not arg.startswith("-")]
    command = words[0] if words else ""
    return Operation(name=cell_id, command=command, actor_paths=tuple(actor_paths))


def _strength_problems(strength, before, after, result, evidence: Evidence) -> list[str]:
    if strength == "unit":
        if evidence.expected is _UNSET or evidence.observed is _UNSET:
            return ["unit strength needs an expected/observed owner value"]
        return []
    if strength not in ("e2e", "e2e-evidence"):
        return [f"unknown strength {strength!r}"]
    problems = [] if result is not None else [f"{strength} strength needs a CLI result"]
    if not evidence.assertion_facts():
        # A receipt that asserts nothing would credit a run that proved nothing (#4586).
        problems.append(f"{strength} strength needs at least one assertion fact")
    if strength == "e2e-evidence":
        if not evidence.state_facts():
            problems.append("e2e-evidence needs a snapshot, egress or persisted-secret fact")
        needs_pair = evidence.absent or evidence.present or evidence.unchanged
        if needs_pair and (before is None or after is None):
            problems.append("snapshot facts need both before and after")
    return problems


def _evidence_problems(
    before: ArtifactSnapshotSet | None,
    after: ArtifactSnapshotSet | None,
    result: CommandResult | None,
    evidence: Evidence,
) -> list[str]:
    problems: list[str] = []
    for root_id, paths in evidence.absent.items():
        present = sorted(set(paths) & after.snapshot(root_id).paths) if after else []
        problems += [f"{root_id}:{path} must be absent" for path in present]
    for root_id, paths in evidence.present.items():
        missing = sorted(set(paths) - after.snapshot(root_id).paths) if after else sorted(paths)
        problems += [f"{root_id}:{path} must be present" for path in missing]
    for root_id, prefixes in evidence.unchanged.items():
        if before is None or after is None:
            break
        difference = before.snapshot(root_id).diff(after.snapshot(root_id))
        moved = difference.added | difference.removed | difference.changed
        problems += [
            f"{root_id}:{path} changed"
            for path in sorted(moved)
            if any(_within(path, prefix) for prefix in prefixes)
        ]
    if evidence.egress is not None:
        hosts = {str(entry.get("host", "")) for entry in evidence.egress}
        problems += [
            f"egress reached {host}" for host in sorted(hosts & set(evidence.egress_absent_hosts))
        ]
        problems += [
            f"egress never reached {host}"
            for host in sorted(set(evidence.egress_present_hosts) - hosts)
        ]
    output = "" if result is None else result.stdout + result.stderr
    problems += _secret_problems(after, output, evidence.secrets_absent)
    if evidence.exit is not None and result is not None:
        wanted = {evidence.exit} if isinstance(evidence.exit, int) else set(evidence.exit)
        if result.returncode not in wanted:
            problems.append(f"exit {result.returncode}, wanted {sorted(wanted)}")
    problems += [
        f"output lacks /{rx}/" for rx in evidence.output_matches if not re.search(rx, output, re.M)
    ]
    problems += [
        f"output has /{rx}/" for rx in evidence.output_forbids if re.search(rx, output, re.M)
    ]
    problems += _parsed_problems(result, evidence)
    if evidence.ascii_output and not output.isascii():
        problems.append("output is not ASCII")
    if evidence.expected is not _UNSET and evidence.expected != evidence.observed:
        problems.append(f"observed {evidence.observed!r}, expected {evidence.expected!r}")
    return problems


def _parsed_problems(result: CommandResult | None, evidence: Evidence) -> list[str]:
    wanted = [(list_oracle.json_view, path, value) for path, value in evidence.json_equal.items()]
    wanted += [(list_oracle.text_view, name, value) for name, value in evidence.rows_equal.items()]
    if wanted and result is None:
        return ["parsed facts need a CLI result"]
    problems: list[str] = []
    for view, path, expected in wanted:
        try:
            observed = view(result, path)
        except list_oracle.ListOutputError as exc:
            problems.append(f"{path}: unparseable: {exc}")
            continue
        if observed != expected:
            problems.append(f"{path}: observed {observed!r}, expected {expected!r}")
    return problems


def _secret_problems(
    after: ArtifactSnapshotSet | None, output: str, secrets: Collection[str]
) -> list[str]:
    if not secrets:
        return []
    problems = [
        f"output carries secret #{index}" for index, value in enumerate(secrets) if value in output
    ]
    for root_id, snapshot in after.snapshots if after else ():
        for path in sorted(snapshot.paths):
            file = snapshot.root / path
            if not file.is_file():
                continue
            data = world_bytes(file)
            problems += [
                f"{root_id}:{path} carries secret #{index}"
                for index, value in enumerate(secrets)
                if value.encode() in data
            ]
    return problems


def _artifact_digest(artifacts: ArtifactSnapshotSet | None) -> str:
    if artifacts is None:
        return ""
    digest = hashlib.sha256()
    for root_id, snapshot in artifacts.snapshots:
        for entry in snapshot.entries:
            digest.update(f"{root_id}:{entry.relative_path}:{entry.fingerprint}\n".encode())
    return "sha256:" + digest.hexdigest()


# --- transport parity (#3110) -----------------------------------------------


@dataclass(frozen=True)
class TransportOutcome:
    """What one transport installed for one package, or why it refused (#3110).

    ``files`` maps each package-relative path to its bytes and executable
    bit; ``refusal`` is the reason class of a refused link, else None.
    """

    files: Mapping[str, tuple[bytes, bool]]
    content_hash: str | None
    refusal: str | None
    links_written: tuple[str, ...] = ()


_LINK_REFUSAL_CLASSES = (
    ("resolves outside", "escape"),
    ("forms a cycle", "loop"),
    ("is not a tracked file or directory", "broken"),
    ("expands to more than", "too-large"),
    ("not portable", "unsafe"),
)


def link_refusal_class(message: str) -> str:
    """The reason class of a link refusal, worded alike by every transport."""
    for needle, kind in _LINK_REFUSAL_CLASSES:
        if needle in message:
            return kind
    raise AssertionError(f"unclassified link refusal: {message}")


def transport_parity(outcomes: Mapping[str, TransportOutcome]) -> list[str]:
    """One package through git and every archive container lands the same (#3110).

    Every transport must reach the same outcome class (success, or refusal
    with the same reason class), deploy the same bytes and executable bits,
    record the same ``content_hash``, and write no filesystem link.
    """
    names = sorted(outcomes)
    first = outcomes[names[0]]
    problems = [
        f"{name} wrote links {o.links_written}" for name, o in outcomes.items() if o.links_written
    ]
    for name in names[1:]:
        other = outcomes[name]
        for attribute in ("refusal", "content_hash", "files"):
            if getattr(other, attribute) != getattr(first, attribute):
                problems.append(f"{name} differs from {names[0]} in {attribute}")
    return problems
