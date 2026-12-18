"""Seed replay: does the NEW law or oracle catch each escaped defect at its pre-fix SHA?

Each row of ``tests/fixtures/seed_replay/seeds.json`` names one escaped defect
(a *seed*), the SHA before its fix, the SHA after it, the ref whose test tree
holds the new law/oracle cell, and that cell's pytest node id. A seed counts as
ADEQUATE only when that NEW cell, run from the oracle ref's tests against the
pre-fix ``src/``, is RED, and against the post-fix ``src/`` is GREEN. The
seed's own old regression cell never counts: it was written after the fact.

Which check fired is part of the verdict (the QL binding rule): every variant
runs under the ``seed_replay_probe`` pytest plugin, which records each failure's
node id, phase, law/promise markers, assertion line and message. A RED counts
only when pytest exits 1 with nothing failing to collect, a cell fails in its
call (never a setup error), and that failure carries the row's declared check
(``fires``, required on blocking rows). The fired record is printed per leg.
The probe blocks the lifecycle receipts plugin (obligation bookkeeping keyed to
the oracle tree's src, which only ever fails a passing cell for a missing
receipt), so an older ``src/`` meets the cells, not the newer catalog.

``overlay`` picks what varies. ``src`` (default): the oracle ref's tests against
the pre-fix ``src/`` (RED) and the fix ``src/`` (GREEN). ``tests`` (oracle false
credit): ``src/`` stays at the fix with the row's planted-defect patch
(``plant``); the OLD oracle (``oracle_paths``, default ``tests``, taken from the
pre-fix SHA) must give false credit (the declared check silent), the NEW oracle
RED with the declared check, and the new oracle on the clean fix GREEN. In the
old leg every other failing guard is recorded by name with its message; it is
acceptable only as scaffolding of the NEW cell (a test-tree statement the
pre-fix tree does not have). A guard the old oracle already had firing on the
plant makes the row MISSED, never false credit (QL ruling on row 17).

Each variant is a fresh tree: the oracle ref's checkout with ``src/`` replaced
by the variant's ``src/``, installed non-editable (the build users run) into
its own venv, removed after its run (its log and probe report are kept). Runs
are serial, drop every ``GIT_*`` variable, and run as an unprivileged user when
started as root (``--user``, default ``nobody``), so root-only file access
never turns a cell green.

A row's ``status`` is ``blocking``, ``dry-run``, ``reference-only`` (never
replayed; its notes say why no law cell can reach it) or
``pending-law:<A|B|C|R2|R4>``.
A pending row waits for its law: its ``cells`` and ``oracle_ref`` are filled in
by the law's owner, it is skipped unless ``--include-pending``, and it never
fails the run. A ``dry-run`` row runs an existing hand-written cell
(``carrier: legacy``): it proves the runner's mechanics, never acceptance.
``reference_cells`` name the seed's original cell, for reading only.
``runxfail: true`` replays a cell that carries a strict known failure (an
expected failure until its fix lands) with ``--runxfail``, so its law judges.
``oracle_ref`` defaults to ``HEAD`` (the engine branch this runs on).

    python scripts/seed_replay.py [--seeds FILE] [--only ID ...] [--include-pending]
                                  [--work DIR] [--summary FILE.md] [--prune]

Exit 0 when every counted seed is ADEQUATE, 1 otherwise, 2 on a setup error.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_SEEDS = REPO / "tests" / "fixtures" / "seed_replay" / "seeds.json"
PROBE = Path(__file__).resolve().with_name("seed_replay_probe.py")
_FIELDS = ("id", "summary", "seed_class", "law", "status", "pre_fix", "fix")
_STATUSES = ("blocking", "dry-run")
# Kept for reading only, never replayed: the notes say why no law cell can reach it.
_REFERENCE = "reference-only"
_LAWS = ("A", "B", "C", "R2", "R4", "oracle", "remedy")
_OVERLAYS = ("src", "tests")
# Session plugins the probe blocks: bookkeeping keyed to the oracle tree's own
# src (the lifecycle obligation receipts), never a cell's verdict.
_BLOCKED = "lifecycle-receipts"
HEADER = f"[i] seed replay: {_BLOCKED} plugin blocked (probe SEED_REPLAY_BLOCK)"
# Kept from the caller's environment; everything else (every GIT_* variable
# included) is dropped. The CA and proxy settings let uv reach the index.
_PASSTHROUGH = (
    "PATH",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
)


@dataclass(frozen=True)
class Seed:
    id: str
    summary: str
    seed_class: str
    law: str
    status: str
    pre_fix: str
    fix: str
    cells: tuple[str, ...]
    reference_cells: tuple[str, ...] = ()
    carrier: str = "law"
    oracle_ref: str = "HEAD"
    fires: str = ""
    overlay: str = "src"
    plant: str = ""
    oracle_paths: tuple[str, ...] = ("tests",)
    runxfail: bool = False
    notes: str = ""

    @property
    def counted(self) -> bool:
        return self.status in _STATUSES


@dataclass(frozen=True)
class Run:
    """One variant's pytest run: its exit code and the probe's record of what fired."""

    rc: int
    failures: tuple[dict, ...] = ()
    collect_errors: tuple[dict, ...] = ()
    passed: tuple[str, ...] = ()
    summary: str = ""

    @classmethod
    def from_report(cls, rc: int, report: dict | None, summary: str = "") -> Run:
        report = report or {}
        return cls(
            rc,
            tuple(report.get("failures", ())),
            tuple(report.get("collect_errors", ())),
            tuple(report.get("passed", ())),
            summary,
        )


@dataclass(frozen=True)
class Leg:
    """One judged run: *ok* when it shows what its role needs; *fired* is the failure
    record that decided it (the declared check, or what fired instead)."""

    name: str
    ref: str
    ok: bool
    why: str
    fired: dict | None = None
    # Old-oracle leg only: every other guard that failed, by name, never dropped.
    guards: tuple[dict, ...] = ()


def _signature(failure: dict) -> str:
    """The text a declared check must appear in: the raised assertion's own message.
    Source lines (crash_line, test_line) are diagnostics only: matching them would
    credit a check that never ran (a KeyError inside ``assert lookup(), "law A"``)."""
    return failure.get("message", "") if failure.get("assertion") else ""


def _is_cell(nodeid: str, cell: str) -> bool:
    """*nodeid* is the declared *cell*, or one of its parametrized cases when the
    cell names the test without ``[...]``."""
    return nodeid == cell or ("[" not in cell and nodeid.startswith(cell + "["))


def _in_cells(failure: dict, cells: tuple[str, ...]) -> bool:
    return any(_is_cell(failure.get("nodeid", ""), cell) for cell in cells)


def _unreached(cells: tuple[str, ...], nodeids: set[str] | tuple[str, ...]) -> list[str]:
    return [cell for cell in cells if not any(_is_cell(node, cell) for node in nodeids)]


def red_leg(seed: Seed, name: str, ref: str, run: Run) -> Leg:
    """RED: pytest rc 1, nothing failed to collect, a cell failed in its call (never a
    setup error) by an AssertionError (laws raise its subclasses) whose own message
    carries the row's declared check (``fires``). Any other exception is NOT RED."""
    if run.collect_errors or run.rc not in (0, 1):
        return Leg(name, ref, False, f"NO RED (collection or usage error, rc {run.rc})")
    calls = [f for f in run.failures if f.get("when") == "call" and _in_cells(f, seed.cells)]
    if not calls:
        if run.rc == 0:
            return Leg(name, ref, False, "MISSED (green)")
        first = run.failures[0] if run.failures else None
        return Leg(name, ref, False, "NO RED (failed outside a cell's call)", first)
    raised = [f for f in calls if f.get("assertion")]
    if not raised:
        why = f"NOT RED ({calls[0].get('exception') or 'an error'} raised before any check)"
        return Leg(name, ref, False, why, calls[0])
    matched = [f for f in raised if seed.fires in _signature(f)]
    if not matched:
        return Leg(name, ref, False, f"WRONG CHECK ({seed.fires!r} did not fire)", raised[0])
    return Leg(name, ref, True, "RED", matched[0])


def green_leg(seed: Seed, name: str, ref: str, run: Run) -> Leg:
    """GREEN: pytest rc 0, nothing failed, and every cell's call passed."""
    missing = _unreached(seed.cells, run.passed)
    if run.rc == 0 and not run.failures and not run.collect_errors and not missing:
        return Leg(name, ref, True, "GREEN")
    first = run.failures[0] if run.failures else None
    return Leg(name, ref, False, f"BROKEN (red, rc {run.rc})", first)


def old_tree_has(ref: str) -> Callable[[str, str], bool]:
    """Whether *ref*'s copy of a file holds a statement: the old oracle's guards."""

    def has(path: str, statement: str) -> bool:
        done = subprocess.run(
            ["git", "-C", str(REPO), "show", f"{ref}:{path}"],
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode == 0 and statement in {x.strip() for x in done.stdout.splitlines()}

    return has


def guard(failure: dict, old_has: Callable[[str, str], bool]) -> dict:
    """One failing guard of the old leg, by name: where it failed, its statement and
    message, and whether it is scaffolding of the NEW cell (a test-tree statement the
    old oracle does not have) or a guard the old oracle already had."""
    path, statement = failure.get("crash_rel", ""), failure.get("crash_line", "")
    message = next((x.strip() for x in failure.get("message", "").splitlines() if x.strip()), "")
    scaffolding = path.startswith("tests/") and bool(statement) and not old_has(path, statement)
    return {
        "nodeid": failure.get("nodeid", "?"),
        "where": f"{path}:{failure.get('crash', '').rsplit(':', 1)[-1]}",
        "statement": statement,
        "message": message,
        "kind": "new-cell scaffolding" if scaffolding else "old-oracle guard",
    }


def false_credit_leg(
    seed: Seed, name: str, ref: str, run: Run, old_has: Callable[[str, str], bool] | None = None
) -> Leg:
    """FALSE CREDIT: the old oracle runs every cell against the planted defect, its
    declared check stays silent, and every other guard that fails is scaffolding of the
    NEW cell, absent from the old oracle (QL ruling). Each such guard is recorded by
    name; one the old oracle already had makes the row MISSED, never false credit."""
    if run.collect_errors or run.rc not in (0, 1):
        return Leg(name, ref, False, f"NO RUN (collection or usage error, rc {run.rc})")
    reached = set(run.passed) | {f["nodeid"] for f in run.failures if f.get("when") == "call"}
    if _unreached(seed.cells, reached):
        return Leg(name, ref, False, "NO RUN (a cell never reached its call)")
    fired = [f for f in run.failures if seed.fires and seed.fires in _signature(f)]
    if fired:
        return Leg(name, ref, False, "NO FALSE CREDIT (the old oracle already fires)", fired[0])
    has = old_has or old_tree_has(seed.pre_fix)
    guards = tuple(guard(failure, has) for failure in run.failures)
    caught = next((g for g in guards if g["kind"] == "old-oracle guard"), None)
    first = run.failures[0] if run.failures else None
    if caught is not None:
        why = f"MISSED (an old-oracle guard fired on the plant: {caught['where']})"
        return Leg(name, ref, False, why, first, guards)
    return Leg(name, ref, True, "FALSE CREDIT (declared check silent)", first, guards)


@dataclass(frozen=True)
class Outcome:
    seed: Seed
    legs: tuple[Leg, ...]

    @property
    def verdict(self) -> str:
        failed = next((leg for leg in self.legs if not leg.ok), None)
        return "ADEQUATE" if failed is None else f"REFUSED at {failed.name}: {failed.why}"

    @property
    def fired(self) -> dict | None:
        """The declared check's firing, from the leg that must be red."""
        return next((leg.fired for leg in self.legs if leg.ok and leg.why == "RED"), None)


def _row_problem(row: dict) -> str | None:
    missing = [name for name in _FIELDS if not str(row.get(name, "")).strip()]
    if missing:
        return f"misses {', '.join(missing)}"
    status = row["status"]
    pending = status.startswith("pending-law:") and status.split(":", 1)[1] in _LAWS
    if status not in _STATUSES and not pending and status != _REFERENCE:
        return f"status {status!r} is not blocking, dry-run, reference-only or pending-law:<law>"
    if status == _REFERENCE and not str(row.get("notes", "")).strip():
        return "a reference-only row names why it cannot be replayed (notes)"
    if row["law"] not in _LAWS:
        return f"law {row['law']!r} is not one of {', '.join(_LAWS)}"
    cells = row.get("cells") or []
    if not all(isinstance(c, str) and "::" in c for c in cells):
        return "cells must list pytest node ids"
    if status in _STATUSES and not cells:
        return "a counted row needs its law/oracle cells"
    if status == "dry-run" and row.get("carrier") != "legacy":
        return "a dry-run row runs a legacy carrier cell (carrier: legacy)"
    if status == "blocking" and not row.get("fires"):
        return "a blocking row declares the check that must fire (fires)"
    overlay = row.get("overlay", "src")
    if overlay not in _OVERLAYS:
        return f"overlay {overlay!r} is not one of {', '.join(_OVERLAYS)}"
    if overlay == "tests" and (not row.get("plant") or not row.get("fires")):
        return "a tests overlay needs its planted defect (plant) and its check (fires)"
    return None


def load_seeds(path: Path) -> list[Seed]:
    """The rows of *path*: required fields set, a known status and law, unique ids."""
    rows = json.loads(path.read_text(encoding="utf-8"))["seeds"]
    seeds: list[Seed] = []
    for index, row in enumerate(rows):
        if row.get("expected_red") and not row.get("fires"):
            row = {**row, "fires": row["expected_red"]}  # the field's former name
        problem = _row_problem(row)
        if problem:
            raise ValueError(f"seed row {index} ({row.get('id', '?')}) {problem}")
        optional = {
            name: str(row[name])
            for name in ("oracle_ref", "fires", "overlay", "plant", "notes", "carrier")
            if row.get(name)
        }
        if row.get("oracle_paths"):
            optional["oracle_paths"] = tuple(row["oracle_paths"])
        if row.get("runxfail") is True:
            optional["runxfail"] = True
        fields = {name: str(row[name]) for name in _FIELDS}
        cells = tuple(row.get("cells") or ())
        reference = tuple(row.get("reference_cells") or ())
        seeds.append(Seed(**fields, cells=cells, reference_cells=reference, **optional))
    ids = [seed.id for seed in seeds]
    duplicates = sorted({seed_id for seed_id in ids if ids.count(seed_id) > 1})
    if duplicates:
        raise ValueError(f"duplicate seed ids: {', '.join(duplicates)}")
    return seeds


def scrubbed_env(home: Path) -> dict[str, str]:
    """The child environment: the pass-through allowlist, a private HOME, no GIT_*."""
    env = {name: os.environ[name] for name in _PASSTHROUGH if name in os.environ}
    env.update(
        HOME=str(home),
        UV_CACHE_DIR=str(home / "uv-cache"),
        UV_SYSTEM_CERTS="1",
        APM_E2E_TESTS="1",
        # The cells may commit; an identity that is not a GIT_* variable.
        EMAIL="seed-replay@example.invalid",
    )
    return env


def _git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(REPO), *args], check=True, capture_output=True).stdout


def _extract(ref: str, dest: Path, paths: tuple[str, ...] = ()) -> None:
    with tempfile.TemporaryFile() as archive:
        archive.write(_git("archive", "--format=tar", ref, *paths))
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            tar.extractall(dest, filter="data")


def ensure_commit(ref: str) -> None:
    """Fetch *ref* by SHA from ``origin`` when this clone lacks it: law and oracle
    commits live on branches a shallow or main-only checkout never fetched."""
    probe = ["git", "-C", str(REPO), "cat-file", "-e", f"{ref}^{{commit}}"]
    if subprocess.run(probe, capture_output=True, check=False).returncode != 0:
        _git("fetch", "-q", "--no-tags", "origin", ref)


def materialize(
    oracle_ref: str,
    src_ref: str,
    dest: Path,
    *,
    overlay: tuple[str, tuple[str, ...]] | None = None,
    plant: Path | None = None,
) -> None:
    """The oracle ref's tree with ``src/`` taken from *src_ref*, as its own git repo.

    *overlay* ``(ref, paths)`` replaces those test paths with *ref*'s (the old oracle);
    *plant* is a patch applied to the tree before its commit (a planted defect)."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    _extract(oracle_ref, dest)
    shutil.rmtree(dest / "src")
    _extract(src_ref, dest, ("src",))
    if overlay is not None:
        ref, paths = overlay
        for path in paths:
            target = dest / path
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
        _extract(ref, dest, paths)
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    ident = ["-c", "user.name=seed-replay", "-c", "user.email=seed-replay@example.invalid"]
    ident += ["-c", "commit.gpgsign=false"]
    steps = [["init", "-q"]]
    if plant is not None:
        steps.append(["apply", str(plant.resolve())])
    steps += [["add", "-A"], [*ident, "commit", "-qm", "seed replay"]]
    for args in steps:
        subprocess.run(["git", "-C", str(dest), *args], check=True, capture_output=True, env=env)
    shutil.copy2(PROBE, dest / PROBE.name)


def _as_user(command: list[str], user: str | None) -> list[str]:
    if user is None:
        return command
    return ["su", "-s", "/bin/sh", user, "-c", shlex.join(command)]


def run_variant(
    tree: Path, cells: tuple[str, ...], env: dict[str, str], user: str | None, extra: tuple = ()
) -> Run:
    """Install *tree* non-editable and run *cells* serially under the probe; the log
    and the probe's report land next to the tree, which is then removed."""
    report = tree / ".seed-replay-report.json"
    if user is not None:
        # The scratch parents (a 0700 mkdtemp when root) stay private: traverse only.
        for parent in (tree.parent, tree.parent.parent):
            parent.chmod(parent.stat().st_mode | 0o111)
        subprocess.run(["chown", "-R", f"{user}:", str(tree), env["HOME"]], check=True)
    sync = ["uv", "sync", "-q", "--frozen", "--extra", "dev", "--no-editable"]
    run = ["uv", "run", "--no-editable", "--extra", "dev", "python", "-m", "pytest"]
    run += [
        "-p",
        "no:cacheprovider",
        "-p",
        "no:xdist",
        "-p",
        PROBE.stem,
        "-q",
        "-rf",
        *extra,
        *cells,
    ]
    script = f"cd {shlex.quote(str(tree))} && {shlex.join(sync)} && {shlex.join(run)}"
    done = subprocess.run(
        _as_user(["sh", "-c", script], user),
        env={
            **env,
            "SEED_REPLAY_REPORT": str(report),
            "SEED_REPLAY_BLOCK": _BLOCKED,
            # Binary-driven worlds (requires_apm_binary) run this tree's own install.
            "APM_BINARY_PATH": str(tree / ".venv" / "bin" / "apm"),
        },
        capture_output=True,
        text=True,
    )
    output = done.stdout + done.stderr
    (tree.parent / f"{tree.name}.log").write_text(output, encoding="utf-8")
    data = None
    if report.is_file():
        shutil.copy2(report, tree.parent / f"{tree.name}.json")
        data = json.loads(report.read_text(encoding="utf-8"))
    summary = next((x.strip() for x in reversed(output.splitlines()) if x.strip()), "")
    shutil.rmtree(tree, ignore_errors=True)
    return Run.from_report(done.returncode, data, summary)


def _plan(seed: Seed) -> list[tuple[str, str, dict, object]]:
    """The variants a row runs: (leg name, src ref, materialize options, judge)."""
    if seed.overlay == "src":
        return [("pre", seed.pre_fix, {}, red_leg), ("post", seed.fix, {}, green_leg)]
    plant = REPO / seed.plant
    if not plant.is_file():
        raise FileNotFoundError(f"{seed.id}: planted defect {seed.plant} is missing")
    old = {"overlay": (seed.pre_fix, seed.oracle_paths), "plant": plant}
    return [
        ("old-oracle+plant", seed.fix, old, false_credit_leg),
        ("new-oracle+plant", seed.fix, {"plant": plant}, red_leg),
        ("new-oracle", seed.fix, {}, green_leg),
    ]


def replay(seed: Seed, work: Path, user: str | None) -> Outcome:
    home = work / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = scrubbed_env(home)
    for ref in {seed.oracle_ref, seed.pre_fix, seed.fix} - {"HEAD"}:
        ensure_commit(ref)
    legs = []
    for name, ref, options, judge in _plan(seed):
        tree = work / seed.id / name
        materialize(seed.oracle_ref, ref, tree, **options)
        extra = ("--runxfail",) if seed.runxfail else ()
        legs.append(judge(seed, name, ref, run_variant(tree, seed.cells, env, user, extra)))
    return Outcome(seed, tuple(legs))


def describe(failure: dict | None, fires: str = "") -> list[str]:
    """Which check fired: node id, its law/promise markers, assertion line, and the
    message line naming the declared check (else the message's first line)."""
    if not failure:
        return []
    lines = [x.strip() for x in failure.get("message", "").splitlines() if x.strip()]
    named = next((x for x in lines if fires and fires in x), lines[0] if lines else "-")
    return [
        f"fired   {failure.get('nodeid', '?')} ({failure.get('when', '?')})",
        f"markers {', '.join(failure.get('markers') or ()) or '-'}",
        f"assert  {failure.get('test_line') or '-'}",
        f"crash   {failure.get('crash', '?')}: {failure.get('crash_line') or '-'}",
        f"message {named[:300]}",
    ]


def owed(seed: Seed) -> str:
    """What a row still waits for before it can replay: a SHA its owner has not
    named yet (``TBD``), else ``""``."""
    names = ("pre_fix", "fix", "oracle_ref")
    return ", ".join(f"{name} TBD" for name in names if getattr(seed, name) == "TBD")


def select(seeds: list[Seed], only: list[str] | None, *, include_pending: bool) -> list[Seed]:
    """The rows to replay: *only* by id, else the counted rows (plus pending with
    *include_pending*); a row whose law cell is not written yet is never run."""
    chosen = []
    for seed in seeds:
        if only and seed.id not in only:
            continue
        if seed.status == _REFERENCE:
            print(f"{seed.id}: REFERENCE ONLY ({seed.notes})")
        elif not seed.cells:
            print(f"{seed.id}: NO CELL YET ({seed.status})")
        elif owed(seed):
            print(f"{seed.id}: OWED ({owed(seed)})")
        elif not only and not seed.counted and not include_pending:
            print(f"{seed.id}: SKIPPED ({seed.status})")
        else:
            chosen.append(seed)
    return chosen


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=Path, default=DEFAULT_SEEDS)
    parser.add_argument("--only", nargs="*", default=None, help="seed ids to replay")
    parser.add_argument("--work", type=Path, default=None, help="scratch directory")
    parser.add_argument("--user", default="nobody", help="unprivileged user when root")
    parser.add_argument(
        "--include-pending", action="store_true", help="also replay pending-law rows"
    )
    parser.add_argument("--summary", type=Path, default=None, help="append a Markdown table")
    parser.add_argument(
        "--prune", action="store_true", help="delete each row's logs after its verdict"
    )
    args = parser.parse_args(argv)
    try:
        seeds = load_seeds(args.seeds)
    except (OSError, ValueError, KeyError) as error:
        print(f"[x] {error}", file=sys.stderr)
        return 2
    chosen = select(seeds, args.only, include_pending=args.include_pending)
    rows = [
        (seed, None, "-")
        for seed in seeds
        if seed not in chosen and (not args.only or seed.id in args.only)
    ]
    seeds = chosen
    user = args.user if hasattr(os, "geteuid") and os.geteuid() == 0 else None
    # Absolute: the child cds into each tree, and the report path derives from it.
    work = (args.work or Path(tempfile.mkdtemp(prefix="seed-replay-"))).resolve()
    print(HEADER)
    outcomes = []
    for seed in seeds:
        started = time.monotonic()
        try:
            outcome = replay(seed, work, user)
        except (OSError, subprocess.CalledProcessError) as error:
            print(f"[x] {seed.id}: setup error: {error}", file=sys.stderr)
            return 2
        outcomes.append(outcome)
        took = time.monotonic() - started
        print(f"{seed.id}: {outcome.verdict} [{seed.status}, {seed.overlay}, {took:.0f}s]")
        for leg in outcome.legs:
            print(f"    {leg.name:<17} {leg.ref[:12]}: {leg.why}")
            for line in describe(leg.fired, seed.fires):
                print(f"        {line}")
            for item in leg.guards:
                print(f"        guard   [{item['kind']}] {item['nodeid']} at {item['where']}")
                print(f"                {item['statement'] or '-'} -> {item['message'] or '-'}")
        rows.append((seed, outcome, f"{took:.0f}s"))
        if args.prune:
            shutil.rmtree(work / seed.id, ignore_errors=True)
    if args.summary:
        write_summary(args.summary, rows)
    counted = [outcome for outcome in outcomes if outcome.seed.counted]
    adequate = sum(outcome.verdict == "ADEQUATE" for outcome in counted)
    print(f"[i] {adequate}/{len(counted)} counted seeds ADEQUATE (logs under {work})")
    return 0 if adequate == len(counted) else 1


def _leg_cell(leg: Leg, fires: str) -> str:
    """One leg for the table: ``<sha> -> <why>``, plus what fired (node id, assertion
    line, the message line naming the declared check) and any recorded guard."""
    parts = [f"{leg.name} `{leg.ref[:8]}` -> {leg.why}"]
    if leg.fired and leg.why == "RED":
        named = describe(leg.fired, fires)
        parts += [f"`{leg.fired.get('nodeid', '?')}`", f"`{leg.fired.get('test_line') or '-'}`"]
        parts.append(named[-1].removeprefix("message ").strip())
    parts += [f"guard [{g['kind']}] `{g['where']}`" for g in leg.guards]
    return "<br>".join(parts)


def write_summary(path: Path, rows: list[tuple[Seed, Outcome | None, str]]) -> None:
    """A Markdown table, one row per seed: law, status, the RED leg(s) with the fired
    check named, the GREEN leg, the verdict, the oracle ref and the time."""
    lines = [HEADER, "", "| Row | Law | Status | Pre -> RED (fired check) | Post -> GREEN"]
    lines[-1] += " | Verdict | Oracle | Time |"
    lines.append("|---|---|---|---|---|---|---|---|")
    for seed, outcome, took in sorted(rows, key=lambda row: row[0].id):
        if outcome is None:
            reds = greens = "-"
            verdict = f"SKIPPED ({seed.status})" if seed.cells else f"NO CELL ({seed.status})"
            verdict = f"OWED ({owed(seed)})" if owed(seed) else verdict
        else:
            legs = outcome.legs
            reds = "<br><br>".join(
                _leg_cell(x, seed.fires) for x in legs if x.name != legs[-1].name
            )
            greens, verdict = _leg_cell(legs[-1], seed.fires), outcome.verdict
        oracle = f"`{seed.oracle_ref[:8]}`"
        cells = (seed.id, seed.law, seed.status, reds, greens, verdict, oracle, took)
        lines.append("| " + " | ".join(c.replace("|", "&#124;") for c in cells) + " |")
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
