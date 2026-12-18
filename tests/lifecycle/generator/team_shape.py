"""Family TS: the team-shape axis as a mixed-strength covering array (#5955, R2).

apm.yml declares the team set four ways, and the declaration owner branches on
each (``BRANCHES`` cites the branch; ``test_team_shape_array.py`` re-reads it):

- ``explicit``    ``targets: [<member>]``, a non-empty team set;
- ``empty``       ``targets: []``, a team that commits no harness files;
- ``omitted``     no target key: nothing declared, targets autodetect;
- ``legacy-null`` ``target: null``: the legacy key, declared with no value.

Requirements are every t=2 pair over ``TS_FACTORS`` (TEAM x OP pairwise, as
the R2 criterion asks) plus two named triples on split authorities:

- TS1 TEAM x OP x FAULT: the team-set writer (``core/team_targets.py``) and
  the lockfile commit that can fail after it (``deps/lockfile.py``) are two
  owners; a failed commit must put back exactly the declaration the op wrote;
- TS2 OP x NAMED x FAULT: a removal that retires a member's files announces
  them (``commands/targets.py``) separately from the commit that lands them;
- TS3 TEAM x OP x POLICY: the policy checker (``policy/policy_checks.py``)
  judges the team set the declaration owner reads, per op (QL ruling, #6968:
  a declared ``[]`` fails ``compilation.target.enforce``, an undeclared
  selection passes, a personal harness is judged by ``allow`` only).

A requirement no full row can satisfy is excluded by a named constraint. The
array is deterministic (fixed factor and value order, greedy, ties by order)
and a row id is content-addressed, as in ``axes.py``. Harness names are
derived from ``KNOWN_TARGETS`` through ``factors.row_targets``.

``python -m tests.lifecycle.generator.team_shape`` prints the counts and the
coverage proof.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from itertools import combinations, product

from tests.lifecycle.generator.factors import row_targets

FAMILY = "TS"
TEAM_SHAPES = ("explicit", "empty", "omitted", "legacy-null")
TARGETS_OPS = ("targets-add", "targets-remove")
TS_OPS = ("install", "update", "uninstall", *TARGETS_OPS, "prune")
TS_FACTORS: Mapping[str, tuple[str, ...]] = {
    "TEAM": TEAM_SHAPES,
    "OP": TS_OPS,
    # The harness a targets op names: a team member (the edit is a no-op for add,
    # a removal for remove) or an outsider (an addition, or a no-op removal).
    "NAMED": ("none", "member", "outsider"),
    # lock-write: the lockfile commit fails (ENOSPC on its atomic rename);
    # personal-init and personal-save install the outsider in the developer's home as a
    # personal harness. personal-init: the state folder .git/apm is absent and cannot
    # be created; personal-save: a deployed file is user-edited and the existing
    # .git/apm (receipt, warned-edit record) refuses every write.
    "FAULT": ("none", "lock-write", "personal-init", "personal-save"),
    # The org policy's compilation.target: none, allow: [<member>], enforce: <member>,
    # or enforce: <member> with allow: [<outsider>] (allow is still judged under enforce).
    "POLICY": ("none", "allow-list", "enforce", "enforce-and-allow"),
}
TS_ORDER = tuple(TS_FACTORS)
TS_TRIPLES: Mapping[str, tuple[str, str, str]] = {
    "TS1": ("TEAM", "OP", "FAULT"),
    "TS2": ("OP", "NAMED", "FAULT"),
    "TS3": ("TEAM", "OP", "POLICY"),
}


@dataclass(frozen=True)
class Branch:
    """Where the product branches on a factor value: a file and the line's text."""

    path: str
    text: str


# The source lines that partition each value, cited by symbol and by the line's
# text (never a line number); the self-test re-finds the text.
BRANCHES: Mapping[tuple[str, str], tuple[Branch, ...]] = {
    # ManifestTargetDeclaration.spelling -- no key at all: spelling None.
    ("TEAM", "omitted"): (
        Branch("src/apm_cli/models/manifest_targets.py", "return keys[-1] if keys else None"),
    ),
    # ManifestTargetDeclaration._parsed -- a plural list; an empty one folds to None.
    ("TEAM", "empty"): (
        Branch(
            "src/apm_cli/models/manifest_targets.py",
            "return (list(parsed) or None), list(parsed)",
        ),
    ),
    # ManifestTargetDeclaration._parsed, team_targets._declared and its rendered set -- the legacy key is
    # read by its own parser, spelled by the rewrite owner and always migrated on edit.
    ("TEAM", "legacy-null"): (
        Branch(
            "src/apm_cli/models/manifest_targets.py",
            'value = parse_target_field(data.get("target")',
        ),
        Branch("src/apm_cli/core/team_targets.py", 'if declaration.spelling == "target":'),
        Branch(
            "src/apm_cli/core/team_targets.py",
            'if self.targets != self.current or self.spelling != "targets":',
        ),
    ),
    # team_targets' rendered team set -- an edit that leaves no harness (main: refused).
    ("TEAM", "explicit"): (
        Branch(
            "src/apm_cli/core/team_targets.py",
            "if not self.targets and _declares_no_team(declaration):",
        ),
    ),
    # team_targets.remove_team_target -- a named harness is kept or dropped, or unchanged.
    ("NAMED", "member"): (
        Branch("src/apm_cli/core/team_targets.py", "[n for n in current if n not in removed]"),
    ),
    ("NAMED", "outsider"): (
        Branch("src/apm_cli/core/team_targets.py", "[n for n in removed if n not in current]"),
    ),
    # compilation_target._check_compilation_target (#6994) -- no restriction; an
    # empty selection; the enforced target must be selected; each selected one allowed.
    ("POLICY", "allow-list"): (
        Branch("src/apm_cli/policy/compilation_target.py", "if allow is not None:"),
        Branch("src/apm_cli/policy/compilation_target.py", "No compilation target set in manifest"),
    ),
    ("POLICY", "enforce"): (
        Branch(
            "src/apm_cli/policy/compilation_target.py",
            "missing = [name for name in required if name not in target_list]",
        ),
        Branch("src/apm_cli/policy/compilation_target.py", "No compilation target set in manifest"),
    ),
    # journal_modes.py private_dir (mkdir .git/apm) -- the state folder is created.
    ("FAULT", "personal-init"): (
        Branch("src/apm_cli/install/journal_modes.py", "def private_dir("),
    ),
    # overlay_state_file.py _write_state (atomic_write_text into .git/apm) -- the
    # personal layer's record and receipt saves (#6608 C3i, #6938).
    ("FAULT", "personal-save"): (
        Branch("src/apm_cli/install/overlay_state_file.py", "atomic_write_text(path, text)"),
    ),
    # compilation_target._check_compilation_target -- allow is judged whether or not
    # enforce is set, so both can fail (#6968).
    ("POLICY", "enforce-and-allow"): (
        Branch(
            "src/apm_cli/policy/compilation_target.py",
            "# allow is judged whether or not enforce is set (#6968): both can fail.",
        ),
    ),
    # LockFile.write -- the lockfile lands by one atomic rename.
    ("FAULT", "lock-write"): (
        Branch("src/apm_cli/deps/lockfile.py", "atomic_write_text(path, serialized"),
    ),
}


def team_harnesses() -> tuple[str, str]:
    """(member, outsider): the two richest hook-and-skill profiles of ``KNOWN_TARGETS``."""
    member, outsider = row_targets()[1][:2]
    return member, outsider


@dataclass(frozen=True)
class Constraint:
    name: str
    factors: tuple[str, ...]
    holds: Callable[[Mapping[str, str]], bool]
    reason: str


def _admits(cell: Mapping[str, str]) -> bool:
    if cell["FAULT"] in ("personal-init", "personal-save"):
        return cell["POLICY"] == "none"
    return cell["FAULT"] == "none" or cell["POLICY"] in ("none", "allow-list")


CONSTRAINTS: tuple[Constraint, ...] = (
    Constraint(
        "TSC1-only-a-targets-op-names-a-harness",
        ("OP", "NAMED"),
        lambda c: (c["OP"] in TARGETS_OPS) == (c["NAMED"] != "none"),
        "install, update, uninstall and prune take no harness argument; targets add and "
        "remove always name one",
    ),
    Constraint(
        "TSC2-no-member-without-a-team-set",
        ("TEAM", "NAMED"),
        lambda c: c["TEAM"] == "explicit" or c["NAMED"] != "member",
        "an empty list, an omitted key and a null legacy key declare no harness, so no "
        "named harness can be a member",
    ),
    Constraint(
        "TSC3-a-fault-runs-under-a-policy-that-admits-the-install",
        ("FAULT", "POLICY"),
        _admits,
        "an enforce policy may refuse the install before the faulted write (#6968), and an "
        "allow-list naming only the member refuses the personal outsider harness a personal "
        "fault installs, so the fault would be unobservable",
    ),
    Constraint(
        "TSC4-the-state-folder-is-first-made-by-a-first-install",
        ("FAULT", "OP"),
        lambda c: c["FAULT"] != "personal-init" or c["OP"] == "install",
        "only a first install creates .git/apm; removing it before another op deletes the "
        "personal receipt the op reads, a state no APM command leaves",
    ),
    Constraint(
        "TSC5-a-first-install-names-no-harness",
        ("FAULT", "NAMED"),
        lambda c: c["FAULT"] != "personal-init" or c["NAMED"] == "none",
        "personal-init is a first install (TSC4), which takes no harness argument",
    ),
)


def violated(cell: Mapping[str, str]) -> str | None:
    """The first constraint whose factors are all assigned in *cell* and fails."""
    for constraint in CONSTRAINTS:
        if all(name in cell for name in constraint.factors) and not constraint.holds(cell):
            return constraint.name
    return None


def _extendable(cell: Mapping[str, str]) -> bool:
    if violated(cell):
        return False
    free = [name for name in TS_ORDER if name not in cell]
    if not free:
        return True
    return any(_extendable({**cell, free[0]: value}) for value in TS_FACTORS[free[0]])


Requirement = tuple[str, tuple[tuple[str, str], ...]]


def requirements() -> Iterator[Requirement]:
    """Every t=2 pair, then every named triple, in a fixed order."""
    for first, second in combinations(TS_ORDER, 2):
        for a, b in product(TS_FACTORS[first], TS_FACTORS[second]):
            yield "t2", ((first, a), (second, b))
    for kind, names in TS_TRIPLES.items():
        for values in product(*(TS_FACTORS[name] for name in names)):
            yield kind, tuple(zip(names, values, strict=True))


def _exclusion(requirement: Requirement) -> str | None:
    cell = dict(requirement[1])
    name = violated(cell)
    if name is None and not _extendable(cell):
        raise AssertionError(f"requirement {requirement} is unreachable without a named constraint")
    return name


def row_key(cell: Mapping[str, str]) -> str:
    return "|".join((FAMILY, *(f"{name}={cell[name]}" for name in TS_ORDER)))


def row_id(cell: Mapping[str, str]) -> str:
    return "ts-" + hashlib.sha256(row_key(cell).encode("ascii")).hexdigest()[:10]


@dataclass(frozen=True)
class TsRow:
    id: str
    cell: Mapping[str, str]

    @property
    def key(self) -> str:
        return row_key(self.cell)


@dataclass(frozen=True)
class Array:
    rows: tuple[TsRow, ...]
    total: Mapping[str, int]
    excluded: Mapping[str, Mapping[str, int]]
    covered: Mapping[str, int]

    @property
    def digest(self) -> str:
        return hashlib.sha256("\n".join(row.key for row in self.rows).encode("ascii")).hexdigest()


def _matches(cell: Mapping[str, str], requirement: Requirement) -> bool:
    return all(cell.get(factor) == value for factor, value in requirement[1])


def _complete(seed: Requirement, uncovered: set[Requirement], usage: Mapping) -> dict[str, str]:
    """Greedy completion: most new requirements, then the least used value, then order."""
    cell = dict(seed[1])
    for name in TS_ORDER:
        if name in cell:
            continue
        best, best_score = None, (-1, 0)
        for value in TS_FACTORS[name]:
            trial = {**cell, name: value}
            if not _extendable(trial):
                continue
            hits = sum(1 for req in uncovered if name in dict(req[1]) and _matches(trial, req))
            score = (hits, -usage.get((name, value), 0))
            if score > best_score:
                best, best_score = value, score
        assert best is not None, (seed, cell, name)
        cell[name] = best
    return cell


@cache
def build() -> Array:
    total: dict[str, int] = {}
    excluded: dict[str, dict[str, int]] = {}
    pending: list[Requirement] = []
    for requirement in requirements():
        kind = requirement[0]
        total[kind] = total.get(kind, 0) + 1
        name = _exclusion(requirement)
        if name is None:
            pending.append(requirement)
        else:
            excluded.setdefault(kind, {})[name] = excluded.get(kind, {}).get(name, 0) + 1
    remaining = set(pending)
    usage: dict[tuple[str, str], int] = {}
    cells: list[dict[str, str]] = []
    # Triples seed rows first: they are the binding strength.
    for seed in sorted(pending, key=lambda req: (req[0] == "t2", req)):
        if seed not in remaining:
            continue
        cell = _complete(seed, remaining, usage)
        cells.append(cell)
        for item in cell.items():
            usage[item] = usage.get(item, 0) + 1
        remaining = {req for req in remaining if not _matches(cell, req)}
    assert not remaining
    rows = tuple(
        sorted(
            (TsRow(row_id(cell), {name: cell[name] for name in TS_ORDER}) for cell in cells),
            key=lambda row: (TEAM_SHAPES.index(row.cell["TEAM"]), row.id),
        )
    )
    assert len({row.id for row in rows}) == len(rows), "duplicate TS row"
    covered = {kind: total[kind] - sum(excluded.get(kind, {}).values()) for kind in total}
    return Array(rows, total, excluded, covered)


def rows() -> tuple[TsRow, ...]:
    """Every TS row, sorted by TEAM then id."""
    return build().rows


def verify_coverage(array: Array) -> list[str]:
    """Problems with the coverage proof (empty: every requirement covered or excluded)."""
    return [
        f"uncovered {requirement}"
        for requirement in requirements()
        if not violated(dict(requirement[1]))
        and not any(_matches(row.cell, requirement) for row in array.rows)
    ]


def report() -> dict[str, object]:
    array = build()
    per_team: dict[str, int] = {}
    for row in array.rows:
        per_team[row.cell["TEAM"]] = per_team.get(row.cell["TEAM"], 0) + 1
    return {
        "family": FAMILY,
        "rows": len(array.rows),
        "digest": array.digest,
        "factors": {name: list(values) for name, values in TS_FACTORS.items()},
        "triples": {name: list(names) for name, names in TS_TRIPLES.items()},
        "requirements": {
            kind: {
                "total": array.total[kind],
                "covered": array.covered[kind],
                "excluded": dict(sorted(array.excluded.get(kind, {}).items())),
            }
            for kind in ("t2", *TS_TRIPLES)
        },
        "constraints": {c.name: c.reason for c in CONSTRAINTS},
        "rows_by_team": per_team,
        "harnesses": dict(zip(("member", "outsider"), team_harnesses(), strict=True)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.lifecycle.generator.team_shape")
    parser.add_argument("--verify", action="store_true", help="re-check the coverage proof")
    args = parser.parse_args(argv)
    print(json.dumps(report(), indent=1))
    if args.verify:
        problems = verify_coverage(build())
        for problem in problems:
            print(f"[x] {problem}")
        if problems:
            return 1
        print("[+] every TS requirement is covered or excluded by a named constraint")
    return 0


if __name__ == "__main__":
    sys.exit(main())
