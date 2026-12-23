"""Count budgets: the deterministic layer of the performance promise engine.

A journey's counters (git spawns by verb, HTTP requests and connects, hashing,
files written, path calls, lockfile reads) come from
:func:`tests.fixtures.perf.counters.run_counted` and the offline world's
traffic. They are counts, so they can gate a required check; four path and
read counters still move by a few calls between two runs of one build
(``AA_JITTER``, #5838). ``tests/perf/count_budgets.json`` holds one row per
journey and counter: ``{"budget", "measured", "reason", "pr"}``, with
``budget <= measured + counter_slack(counter, measured)``. Any counter over its budget fails, and
so does a counter with no row (an unbudgeted cost). A counter that drops below
its measured count by more than the slack yields a "tighten" note, so budgets ratchet
down in an explicit PR.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

BUDGETS_PATH = Path(__file__).resolve().parents[2] / "perf" / "count_budgets.json"
# The budgeted journeys at tree-10, offline mirror, rtt 0.
TREE_JOURNEYS = (
    "install-cold",
    "install-warm",
    "install-noop",
    # The repeat no-op (#3+): it replays install-noop's verified-state record (#7116).
    "install-noop-replay",
    "outdated",
    "update",
    "install-cold-auth",
    "install-warm-auth",
)
# One local package of 50 skills, installed at project scope and at user scope
# (-g): the path-call cost per deployed skill (QL R198, v0.39.2 parity bar).
SKILL_JOURNEYS = (
    "install-50-skills",
    "install-g-50-skills",
    # ~/.claude a link the user owns (dotfiles): -g writes through it (#5598, R-REG-203).
    "install-g-50-skills-linked",
    # The same 50 skills uninstalled at each scope: the per-delete walk cost (R-198u).
    "uninstall-50-skills",
    "uninstall-g-50-skills",
    "uninstall-g-50-skills-linked",
)
# 50 user-scope skills that each link out of their folder: link rendering costs per
# distinct path, not per link, on install, audit and a frozen install (#7410).
LINKING_SKILL_JOURNEYS = (
    "install-g-50-linking-skills",
    "audit-g-50-linking-skills",
    "install-g-50-linking-skills-frozen",
    # Claude and Copilot sharing one root outside HOME: the frozen keep check's lock
    # keys resolve through the integration's path memo (#7410).
    "install-g-50-linking-skills-shared-root-frozen",
)
# The #5838 world: 14 new local Claude-style plugins on 9 installed, then all 23 re-passed.
PLUGIN_JOURNEYS = ("install-g-14-plugins", "install-g-23-plugins-repass")
# apm list over the 50 skills deployed for two targets: 50 same-name copy pairs,
# compared by content (size first, then raw bytes) -- open_reads and hashed_bytes.
LIST_JOURNEYS = ("list-50-skills-2-targets", "list-50-skills-retained-journal")
# A converged claude project re-installing one local package (local packages
# re-integrate on every install): without hooks, and with a hook merged into
# .claude/settings.json (an apm-hooks.json sidecar exists) (#6263).
CLAUDE_JOURNEYS = (
    "install-local-claude-hookfree",
    "install-local-claude-hooked",
    "install-local-claude-dropped",
    "install-local-claude-dropped-full",
)
# The install journals' success path, counted write by write (#6383): a first install
# of one local package (the deploy journal), then adding a second (the manifest record).
JOURNAL_JOURNEYS = ("install-local-first-journaled", "install-local-add-journaled")
# A converged project whose lock records one Claude-format git plugin that no
# target loads natively (opencode): it deploys loose; a repeat is the attested
# no-op users get, and after the user adds a note of their own it replays (#6332, #6578).
LOOSE_PLUGIN_JOURNEYS = ("install-noop-loose-plugin", "install-noop-loose-plugin-replay")
# The same plugin on claude + copilot: the lock records it as a native plugin, and
# the no-op replay serves it once the native phases are settled (#6361).
NATIVE_JOURNEYS = ("install-noop-native-plugin", "install-noop-native-plugin-record-write")
# The same loose-plugin project through the console script of a built wheel: the
# entrypoint's verified-state record writes on the first no-op and serves the next
# (tests/integration/test_perf_entrypoint_noop.py, #6578).
ENTRYPOINT_JOURNEYS = (
    "install-noop-loose-plugin-entrypoint-record",
    "install-noop-loose-plugin-entrypoint-hit",
)
# The tree-10 project whose team declares copilot while this clone's saved personal
# choice adds cursor: the repeat install replays the overlay, proving each receipted
# personal file live (#6616).
OVERLAY_JOURNEYS = ("install-noop-personal-overlay",)
# A codex project whose gitignored public/ holds generated HTML: apm compile asks git
# for its ignored, untracked paths in one batched ls-files, never one per file (#7446).
COMPILE_JOURNEYS = ("compile-gitignored-public",)
# A converged project whose git package holds its own subfolder package (#7330): the
# repeat install proves both lock rows from memory-only nesting, no extra reads.
NESTED_JOURNEYS = ("install-noop-nested-package",)
JOURNEYS = (
    TREE_JOURNEYS
    + SKILL_JOURNEYS
    + LINKING_SKILL_JOURNEYS
    + PLUGIN_JOURNEYS
    + LIST_JOURNEYS
    + CLAUDE_JOURNEYS
    + JOURNAL_JOURNEYS
    + LOOSE_PLUGIN_JOURNEYS
    + NATIVE_JOURNEYS
    + ENTRYPOINT_JOURNEYS
    + OVERLAY_JOURNEYS
    + COMPILE_JOURNEYS
    + NESTED_JOURNEYS
)
_FS_COUNTERS = (
    "files_written",
    "lockfile_reads",
    "realpath_calls",
    "stat_calls",
    "lstat_calls",
    "scandir_calls",
    "open_reads",
    "hash_objects",
    "hashed_bytes",
)
_HTTP_COUNTERS = ("requests", "connects")
# Who read apm.lock.yaml, ``lockfile_read_by.<module>:<function>``: attribution that an
# over-budget ``fs.lockfile_reads`` line names, never a budgeted counter (rule (b), Smoke 4).
_READ_BY = "lockfile_read_by."


class FlatCounts(dict):
    """The budgeted counters (its keys, nothing else) and, apart from them, ``readers``:
    who read apm.lock.yaml, as (count, ``module:function``) pairs, most first, and
    ``self_record_bytes``: apm's own dist-info RECORD bytes the build identity hashed."""

    readers: tuple[tuple[int, str], ...] = ()
    self_record_bytes: int = 0


def readers(counts: Mapping[str, object]) -> tuple[tuple[int, str], ...]:
    """The apm_cli readers of apm.lock.yaml in *counts*, most reads first."""
    fs = counts.get("fs") or {}
    named = [(int(n), k.removeprefix(_READ_BY)) for k, n in fs.items() if k.startswith(_READ_BY)]
    return tuple(sorted(named, key=_most_first))


def _most_first(item: tuple[int, str]) -> tuple[int, str]:
    return (-item[0], item[1])


_PR = re.compile(r"#[1-9]\d*")


# The largest move of each jittering counter between two runs of one build on one
# runner: v0.40.2 Linux A/A, perf-bench run 49122724995 (regent 16:34, step 3).
# Every other work counter was exact there and keeps the standard slack; hashed_bytes
# also moved, but with the length of the checkout path, not with the work done.
AA_JITTER: dict[str, int] = {
    "fs.stat_calls": 5,
    "fs.open_reads": 3,
    "fs.lstat_calls": 3,
    "fs.scandir_calls": 3,
}


def slack(measured: int, jitter: int = 0) -> int:
    """The headroom a budget gives its measured count: max(1, 5%, jitter + 1).

    *jitter* is the counter's ``AA_JITTER`` entry (0 for an exact counter).
    """
    return max(1, math.ceil(measured * 0.05), jitter + 1 if jitter else 0)


# Budgeted only on a journey that carries its row; on any other journey it is
# reported (a note on every run), never an unbudgeted overage (#7116).
IMPORT_MODULES = "import.modules"
_ROW_OPT_IN = frozenset({IMPORT_MODULES})


def counter_slack(counter: str, measured: int) -> int:
    """*counter*'s headroom over *measured*: :func:`slack` with its ``AA_JITTER`` entry."""
    return slack(measured, AA_JITTER.get(counter, 0))


def flatten(counts: Mapping[str, object], traffic: Mapping[str, int]) -> FlatCounts:
    """``git.<verb>``, ``http.<counter>`` and ``fs.<counter>`` from one command's counters."""
    flat = {f"git.{verb}": int(n) for verb, n in (counts.get("git_verbs") or {}).items()}
    flat.update({f"http.{name}": int(traffic.get(name, 0)) for name in _HTTP_COUNTERS})
    fs = counts.get("fs") or {}
    flat.update({f"fs.{name}": int(fs.get(name, 0)) for name in _FS_COUNTERS})
    # Engine invariants, present only when a journey counts them (#5838).
    calls = counts.get("calls") or {}
    flat.update({f"calls.{name}": int(n) for name, n in calls.items()})
    # The most modules one apm process imported: a startup's fixed cost (#7116).
    flat[IMPORT_MODULES] = int(counts.get("modules", 0))
    observed = FlatCounts(sorted(flat.items()))
    observed.readers = readers(counts)
    # apm's own dist-info RECORD bytes the build identity hashes: reported, not budgeted.
    observed.self_record_bytes = int((counts.get("self") or {}).get("self_record_bytes", 0))
    return observed


def load_budgets(path: Path = BUDGETS_PATH) -> dict[str, dict[str, dict]]:
    return json.loads(path.read_text(encoding="utf-8"))["journeys"]


# Keep-alive connections the parallel ref listings and fetches open: how many
# overlap in time is thread scheduling, not work (#6849, CI 68725bbf gave 3 or 2
# across identical runs). Judged on a band, never on an exact count.
POOLED_CONNECTS = "http.connects"


def _pooled_connects(journey: str, value: int, budget: int, requests: int) -> list[str]:
    """1 <= connects <= min(requests, budget) when the command sent any request."""
    ceiling = min(requests, budget) if requests else budget
    floor = 1 if requests else 0
    if floor <= value <= ceiling:
        return []
    return [
        f"{journey} {POOLED_CONNECTS}: observed {value}, outside [{floor}, {ceiling}] "
        f"(min of {requests} requests and budget {budget}); pooled connections vary only "
        "with scheduling inside that band, so this is a regression or a missing reuse"
    ]


def compare(
    journey: str,
    observed: Mapping[str, int],
    rows: Mapping[str, Mapping[str, object]],
    *,
    readers: Iterable[tuple[int, str]] = (),
) -> tuple[list[str], list[str]]:
    """(over-budget lines, tighten notes) for *journey*'s *observed* counters.

    *readers* (see :func:`readers`) names who read apm.lock.yaml on an
    ``fs.lockfile_reads`` overage; it is attribution, never a budgeted counter.
    """
    over, tighten = [], []
    readers = tuple(readers)
    for counter in sorted(set(observed) | set(rows)):
        value = observed.get(counter, 0)
        row = rows.get(counter)
        if row is None and counter in _ROW_OPT_IN:
            continue
        budget = int(row["budget"]) if row else 0
        if counter == POOLED_CONNECTS and row is not None:
            over += _pooled_connects(journey, value, budget, observed.get("http.requests", 0))
            continue  # never a tighten note: a lucky schedule is not a smaller budget
        if value > budget:
            label = "unbudgeted" if row is None else f"budget {budget}"
            line = (
                f"{journey} {counter}: {label}, observed {value} (+{value - budget}); "
                "a regression, or a justified change that needs a budget row with reason and pr"
            )
            if counter == "fs.lockfile_reads" and readers:
                line += "; read by: " + ", ".join(f"{n}x {who}" for n, who in readers)
            over.append(line)
        elif row and value < int(row["measured"]) - counter_slack(counter, int(row["measured"])):
            # Below the measured baseline by more than its slack: a real drop, not jitter.
            tighten.append(
                f"{journey} {counter}: observed {value}, budget {budget}: tighten to "
                f"{value + counter_slack(counter, value)} in a PR"
            )
    return over, tighten


def row_problems(journeys: Mapping[str, Mapping[str, Mapping[str, object]]]) -> list[str]:
    """Every reason the budget table is malformed (missing journey, reason, pr or slack)."""
    problems = [f"journey {name} has no budget rows" for name in JOURNEYS if not journeys.get(name)]
    problems += [
        f"journey {name} is not budgeted by any check" for name in journeys if name not in JOURNEYS
    ]
    for journey, rows in sorted(journeys.items()):
        for counter, row in sorted(rows.items()):
            where = f"{journey} {counter}"
            if not str(row.get("reason") or "").strip():
                problems.append(f"{where}: no reason")
            if not _PR.fullmatch(str(row.get("pr") or "")):
                problems.append(f"{where}: pr must be '#<number>', got {row.get('pr')!r}")
            if "jitter" in row:
                problems.append(f"{where}: jitter is not a row field; AA_JITTER holds it")
            budget, measured = row.get("budget"), row.get("measured")
            if not isinstance(budget, int) or not isinstance(measured, int) or measured < 0:
                problems.append(f"{where}: budget and measured must be non-negative integers")
            elif budget < measured:
                problems.append(f"{where}: budget {budget} is below measured {measured}")
            elif budget > measured + counter_slack(counter, measured):
                problems.append(
                    f"{where}: budget {budget} exceeds measured {measured} + slack "
                    f"{counter_slack(counter, measured)}; budgets only grow with a re-measured row"
                )
    return problems


# The #5838 per-phase floor table: one row per install phase of the 14-plugin
# journey, judged on fs counts the counter attributes to each pipeline phase.
FLOOR_TABLE_PATH = BUDGETS_PATH.parent / "install_floor_table.json"
FLOOR_COUNTERS = (
    "files_written",
    "open_reads",
    "lockfile_reads",
    "realpath_calls",
    "stat_calls",
    "lstat_calls",
    "scandir_calls",
    "hash_objects",
    "hashed_bytes",
)
# The install phases of the #5838 floor record (7682494507, the scope record's
# phases with resolve and integrate split at their cut boundaries): one row each.
RECORD_PHASES = (
    "startup and imports",
    "CLI validation and manifest",
    "resolve and policy gate",
    "targets and download",
    "integrate",
    "cleanup, post-deps, audit and services",
    "finalize, lockfile and commit",
)
_PIPELINE = Path(__file__).resolve().parents[3] / "src" / "apm_cli" / "install" / "pipeline.py"


def install_phase_buckets(source: str | None = None) -> set[str]:
    """Every bucket the counter can attribute an install count to.

    ``pre`` (startup and imports), ``cli`` (the install command's callback up to
    the first phase), each ``_run_phase`` name in the pipeline, and ``after
    <name>`` (between that phase and the next, or after the last).
    """
    text = _PIPELINE.read_text(encoding="utf-8") if source is None else source
    names = set(re.findall(r'_run_phase\(\s*"([a-z_]+)"', text))
    return {"pre", "cli"} | names | {f"after {name}" for name in names}


def floor_table_problems(
    table: Mapping[str, object],
    observed: Mapping[str, Mapping[str, int]],
    buckets: set[str],
) -> list[str]:
    """Why *table* does not hold for the per-phase counts *observed* (empty: it holds).

    Closed world: every bucket belongs to exactly one row and every observed
    bucket is declared. Each row names every counter with ``floor <= budget``,
    carries a ``cost:`` line, and stays within its budgets. A row whose count
    is above its floor names why (``reason``) and the faster design that would
    close the gap (``design``).
    """
    problems: list[str] = []
    rows = table.get("rows") or []
    named = {str(row.get("record_phase", "")) for row in rows}
    for phase in RECORD_PHASES:
        if phase not in named:
            problems.append(f"record phase {phase!r} has no floor-table row")
    for phase in sorted(named - set(RECORD_PHASES)):
        problems.append(f"floor-table record_phase {phase!r} is not a record phase")
    declared: dict[str, str] = {}
    for row in rows:
        for bucket in row.get("buckets", ()):
            if bucket in declared:
                problems.append(
                    f"bucket {bucket!r} is in two rows: {declared[bucket]}, {row['phase']}"
                )
            declared[bucket] = row["phase"]
    for bucket in sorted(buckets - declared.keys()):
        problems.append(f"install phase bucket {bucket!r} has no floor-table row")
    for bucket in sorted(declared.keys() - buckets):
        problems.append(f"floor-table bucket {bucket!r} is not an install phase")
    for bucket in sorted(set(observed) - declared.keys()):
        problems.append(f"observed bucket {bucket!r} has no floor-table row")
    for row in rows:
        phase = row["phase"]
        if not str(row.get("cost", "")).startswith("cost: "):
            problems.append(f"{phase}: no cost: line")
        counters = row.get("counters") or {}
        above = []
        for counter in FLOOR_COUNTERS:
            entry = counters.get(counter)
            if entry is None:
                problems.append(f"{phase} {counter}: no floor and budget")
                continue
            floor, budget = int(entry["floor"]), int(entry["budget"])
            count = sum(int(observed.get(b, {}).get(counter, 0)) for b in row["buckets"])
            if floor > budget:
                problems.append(f"{phase} {counter}: floor {floor} above budget {budget}")
            if count > budget:
                problems.append(
                    f"{phase} {counter}: observed {count}, budget {budget} (floor {floor})"
                )
            if count > floor or budget > floor + counter_slack(f"fs.{counter}", floor):
                above.append(counter)
        for field in ("reason", "design"):
            if above and not str(row.get(field, "")).strip():
                problems.append(f"{phase}: above its floor on {', '.join(above)} with no {field}")
    return problems
