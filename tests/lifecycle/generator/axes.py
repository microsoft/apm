"""Family AX: the deep lifecycle axes as a mixed-strength covering array.

Requirements are every t=2 pair over ``AXES_FACTORS`` plus the named triples
``AXES_TRIPLES`` (AX1 HOST x RESP x OP, AX2 FTYPE x PROV x SCOPE, AX3
PHASE x OP x FTYPE). A requirement that no full row can satisfy is excluded by
a named constraint (``CONSTRAINTS``); every other requirement is covered by at
least one row. ``rows()`` is deterministic: no randomness, fixed factor and
value order, greedy choice with ties broken by that order, so the same
vocabulary always yields the same row ids. A row id is content-addressed.

This family is independent of ``space.build_space``: it adds no obligation id
and no replay row, so the frozen obligation list never moves.

``python -m tests.lifecycle.generator.axes`` prints the dry-run counts and the
coverage proof; ``--matrix N`` prints the shard matrix JSON for CI.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from itertools import combinations, product

from apm_cli.compilation.user_root_context import (
    _NATIVE_ONLY_USER_ROOT_FAMILIES as NATIVE_ONLY_USER_ROOT_FAMILIES,
)
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.generator.factors import AXES_FACTORS, AXES_ORDER, AXES_TRIPLES

FAMILY = "AX"
# A local bundle (``apm pack --archive``) installs without a network request.
OFFLINE_OPS = frozenset({"uninstall", "compile", "bundle-install"})
PHASES_BY_OP: Mapping[str, tuple[str, ...]] = {
    "install": AXES_FACTORS["PHASE"],
    "update": AXES_FACTORS["PHASE"],
    "uninstall": ("lock-build", "lock-write", "cleanup"),
    "compile": ("integrate", "cleanup"),
    "bundle-install": ("integrate", "lock-build", "lock-write", "cleanup"),
}
SSH_RESPONSES = frozenset({"200-sha", "200-non-sha", "reset"})
# Hosts whose host VARIABLE (GITHUB_HOST, GITLAB_HOST) ENV can spell.
ENV_HOSTS = frozenset({"github", "ghe.com", "ghes", "gitlab"})
# A target without a shared hooks config writes one hook file per package: no
# sidecar to lose or corrupt and no user file to adopt.
PER_FILE_PROV = frozenset({"none", "created", "user-edited"})


# Compile families that deploy instructions natively and write no root
# context at any scope (user_root_context native-only families, plus claude's
# native rules); the private product set is not importable on every ref.
NATIVE_COMPILE_FAMILIES = frozenset({"claude", "vscode"})


def compiles_root_context(target: str) -> bool:
    return KNOWN_TARGETS[target].compile_family not in NATIVE_COMPILE_FAMILIES


def compiles_user_root_fallback(target: str) -> bool:
    """A native family that still writes a user-scope root file for uncovered rules."""
    family = KNOWN_TARGETS[target].compile_family
    return family in NATIVE_COMPILE_FAMILIES and family not in NATIVE_ONLY_USER_ROOT_FAMILIES


def shared_hooks_config(target: str) -> bool:
    return KNOWN_TARGETS[target].hooks_config_display is not None


@dataclass(frozen=True)
class Constraint:
    name: str
    factors: tuple[str, ...]
    holds: Callable[[Mapping[str, str]], bool]
    reason: str


CONSTRAINTS: tuple[Constraint, ...] = (
    Constraint(
        "AXC1-phase-of-op",
        ("PHASE", "OP"),
        lambda c: c["PHASE"] in PHASES_BY_OP[c["OP"]],
        "uninstall neither resolves nor downloads nor integrates; compile only renders and "
        "cleans; a local bundle install neither resolves nor downloads",
    ),
    Constraint(
        "AXC2-offline-op-no-fault",
        ("OP", "RESP"),
        lambda c: c["OP"] not in OFFLINE_OPS or c["RESP"] == "200-sha",
        "uninstall, compile and a local bundle install make no network request, so a "
        "response fault is unobservable",
    ),
    Constraint(
        "AXC3-offline-op-static-ref",
        ("OP", "REFMOVE"),
        lambda c: c["OP"] not in OFFLINE_OPS or c["REFMOVE"] == "static",
        "uninstall, compile and a local bundle install never resolve a ref, so a moving ref "
        "is unobservable",
    ),
    Constraint(
        "AXC4-ssh-has-no-http-status",
        ("HOST", "RESP"),
        lambda c: c["HOST"] != "generic-ssh" or c["RESP"] in SSH_RESPONSES,
        "the ssh transport carries no HTTP status or header",
    ),
    Constraint(
        "AXC5-per-file-hooks-have-no-shared-provenance",
        ("TGT", "PROV"),
        lambda c: shared_hooks_config(c["TGT"]) or c["PROV"] in PER_FILE_PROV,
        "a target whose KNOWN_TARGETS profile has no hooks_config_display has no sidecar "
        "and no adoptable user file",
    ),
    Constraint(
        "AXC6-env-spells-a-host-variable",
        ("ENV", "HOST"),
        lambda c: c["ENV"] == "bare" or c["HOST"] in ENV_HOSTS,
        "ENV spells the GITHUB_HOST/GITLAB_HOST variable; ado, generic and ssh have none",
    ),
    Constraint(
        "AXC7-native-only-compile-family-writes-no-root",
        ("OP", "TGT"),
        lambda c: (
            c["OP"] != "compile"
            or compiles_root_context(c["TGT"])
            or compiles_user_root_fallback(c["TGT"])
        ),
        "a target whose compile_family is in _NATIVE_ONLY_USER_ROOT_FAMILIES deploys "
        "instructions natively; compile writes no root context to obstruct at any scope",
    ),
    Constraint(
        "AXC8-native-compile-family-root-is-user-scope-only",
        ("OP", "TGT", "SCOPE"),
        lambda c: c["OP"] != "compile" or compiles_root_context(c["TGT"]) or c["SCOPE"] == "user",
        "a claude-family target writes a root context only as the user-scope fallback "
        "for rules its native deployment does not cover",
    ),
)


def violated(cell: Mapping[str, str]) -> str | None:
    """The first constraint whose factors are all assigned in *cell* and fails."""
    for constraint in CONSTRAINTS:
        if all(name in cell for name in constraint.factors) and not constraint.holds(cell):
            return constraint.name
    return None


def _extendable(cell: Mapping[str, str]) -> bool:
    """True when some full row agrees with *cell* and violates no constraint."""
    if violated(cell):
        return False
    free = [name for name in AXES_ORDER if name not in cell]
    if not free:
        return True
    name = free[0]
    return any(_extendable({**cell, name: value}) for value in AXES_FACTORS[name])


Requirement = tuple[str, tuple[tuple[str, str], ...]]  # (kind, sorted factor/value pairs)


def requirements() -> Iterator[Requirement]:
    """Every t=2 pair, then every named triple, in a fixed order."""
    for first, second in combinations(AXES_ORDER, 2):
        for a, b in product(AXES_FACTORS[first], AXES_FACTORS[second]):
            yield "t2", ((first, a), (second, b))
    for kind, names in AXES_TRIPLES.items():
        for values in product(*(AXES_FACTORS[name] for name in names)):
            yield kind, tuple(zip(names, values, strict=True))


def _exclusion(requirement: Requirement) -> str | None:
    cell = dict(requirement[1])
    name = violated(cell)
    if name is None and not _extendable(cell):
        raise AssertionError(f"requirement {requirement} is unreachable without a named constraint")
    return name


def row_key(cell: Mapping[str, str]) -> str:
    return "|".join((FAMILY, *(f"{name}={cell[name]}" for name in AXES_ORDER)))


def row_id(cell: Mapping[str, str]) -> str:
    return "ax-" + hashlib.sha256(row_key(cell).encode("ascii")).hexdigest()[:10]


@dataclass(frozen=True)
class AxRow:
    id: str
    cell: Mapping[str, str]

    @property
    def key(self) -> str:
        return row_key(self.cell)


def _hits(cell: Mapping[str, str], uncovered: Mapping[str, set[Requirement]], name: str) -> int:
    """Uncovered requirements *cell* completes now that *name* is assigned."""
    return sum(
        1
        for requirement in uncovered.get(name, ())
        if all(cell.get(factor) == value for factor, value in requirement[1])
    )


def _build_row(
    seed: Requirement,
    uncovered: Mapping[str, set[Requirement]],
    usage: Mapping[tuple[str, str], int],
) -> dict[str, str]:
    """Greedy completion: most new requirements, then the least used value, then order."""
    cell = dict(seed[1])
    for name in AXES_ORDER:
        if name in cell:
            continue
        best, best_score = None, (-1, 0)
        for value in AXES_FACTORS[name]:
            trial = {**cell, name: value}
            if not _extendable(trial):
                continue
            score = (_hits(trial, uncovered, name), -usage.get((name, value), 0))
            if score > best_score:
                best, best_score = value, score
        assert best is not None, (seed, cell, name)
        cell[name] = best
    return cell


@dataclass(frozen=True)
class Array:
    rows: tuple[AxRow, ...]
    total: Mapping[str, int]
    excluded: Mapping[str, Mapping[str, int]]  # kind -> constraint -> count
    covered: Mapping[str, int]

    @property
    def digest(self) -> str:
        return hashlib.sha256("\n".join(row.key for row in self.rows).encode("ascii")).hexdigest()


@cache
def build() -> Array:
    total: dict[str, int] = {}
    excluded: dict[str, dict[str, int]] = {}
    pending: list[Requirement] = []
    for requirement in requirements():
        kind = requirement[0]
        total[kind] = total.get(kind, 0) + 1
        name = _exclusion(requirement)
        if name is not None:
            excluded.setdefault(kind, {})[name] = excluded.get(kind, {}).get(name, 0) + 1
        else:
            pending.append(requirement)
    # Index by every factor of a requirement so _hits scans only the relevant ones.
    uncovered: dict[str, set[Requirement]] = {}
    for requirement in pending:
        for factor, _ in requirement[1]:
            uncovered.setdefault(factor, set()).add(requirement)
    # Triples seed rows first: they are the binding strength.
    queue = sorted(pending, key=lambda req: (req[0] == "t2", req))
    remaining = set(pending)
    cells: list[dict[str, str]] = []
    usage: dict[tuple[str, str], int] = {}
    for seed in queue:
        if seed not in remaining:
            continue
        cell = _build_row(seed, uncovered, usage)
        cells.append(cell)
        for item in cell.items():
            usage[item] = usage.get(item, 0) + 1
        done = {req for req in remaining if all(cell[factor] == value for factor, value in req[1])}
        remaining -= done
        for factor_set in uncovered.values():
            factor_set -= done
    assert not remaining
    rows = tuple(
        sorted(
            (AxRow(row_id(cell), {name: cell[name] for name in AXES_ORDER}) for cell in cells),
            key=_row_order,
        )
    )
    assert len({row.id for row in rows}) == len(rows), "duplicate AX row"
    covered = {kind: total[kind] - sum(excluded.get(kind, {}).values()) for kind in total}
    return Array(rows, total, excluded, covered)


def _row_order(row: AxRow) -> tuple[int, str]:
    return AXES_FACTORS["HOST"].index(row.cell["HOST"]), row.id


def row_from_key(key: str) -> AxRow:
    """The row a key names, even if the current array no longer holds it (re-runs)."""
    family, *parts = key.strip().split("|")
    cell = dict(part.split("=", 1) for part in parts)
    if family != FAMILY or tuple(cell) != AXES_ORDER:
        raise ValueError(f"not a full AX key: {key!r}")
    for name, value in cell.items():
        if value not in AXES_FACTORS[name]:
            raise ValueError(f"{name}={value} is not an AX value")
    if violated(cell):
        raise ValueError(f"{key!r} violates {violated(cell)}")
    return AxRow(row_id(cell), cell)


def rows() -> tuple[AxRow, ...]:
    """Every AX row, sorted by HOST (shared world per HOST) then id."""
    return build().rows


def shard(index: int, count: int, selected: Sequence[AxRow] | None = None) -> tuple[AxRow, ...]:
    """Contiguous slice *index* (0-based) of *count*, so a shard spans few HOST worlds."""
    if not 0 <= index < count:
        raise ValueError(f"shard {index} outside 0..{count - 1}")
    items = tuple(rows() if selected is None else selected)
    size, extra = divmod(len(items), count)
    start = index * size + min(index, extra)
    return items[start : start + size + (index < extra)]


def verify_coverage(array: Array) -> list[str]:
    """Problems with the coverage proof (empty: every requirement covered or excluded)."""
    problems = []
    for requirement in requirements():
        cell = dict(requirement[1])
        if violated(cell):
            continue
        if not any(all(row.cell[f] == v for f, v in requirement[1]) for row in array.rows):
            problems.append(f"uncovered {requirement}")
    return problems


def report() -> dict[str, object]:
    array = build()
    per_host: dict[str, int] = {}
    per_op: dict[str, int] = {}
    for row in array.rows:
        per_host[row.cell["HOST"]] = per_host.get(row.cell["HOST"], 0) + 1
        per_op[row.cell["OP"]] = per_op.get(row.cell["OP"], 0) + 1
    return {
        "family": FAMILY,
        "rows": len(array.rows),
        "digest": array.digest,
        "factors": {name: list(values) for name, values in AXES_FACTORS.items()},
        "triples": {name: list(names) for name, names in AXES_TRIPLES.items()},
        "requirements": {
            kind: {
                "total": array.total[kind],
                "covered": array.covered[kind],
                "excluded": dict(sorted(array.excluded.get(kind, {}).items())),
            }
            for kind in ("t2", *AXES_TRIPLES)
        },
        "constraints": {c.name: c.reason for c in CONSTRAINTS},
        "rows_by_host": per_host,
        "rows_by_op": per_op,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.lifecycle.generator.axes")
    parser.add_argument("--matrix", type=int, metavar="N", help="print the CI shard matrix")
    parser.add_argument("--verify", action="store_true", help="re-check the coverage proof")
    args = parser.parse_args(argv)
    if args.matrix:
        shards = [
            {"shard": f"{i}/{args.matrix}", "rows": len(shard(i, args.matrix))}
            for i in range(args.matrix)
        ]
        print(json.dumps(shards))
        return 0
    print(json.dumps(report(), indent=1))
    if args.verify:
        problems = verify_coverage(build())
        for problem in problems:
            print(f"[x] {problem}")
        if problems:
            return 1
        print("[+] every AX requirement is covered or excluded by a named constraint")
    return 0


if __name__ == "__main__":
    sys.exit(main())


# Family CI (consent identity, R4): how a consent that already exists spells its
# package, crossed with the actor that changes it while the install question is
# open. Admission matches consent per version-blind identity, a content-bound key
# (a local bundle digest) only itself, so a change under any spelling must reach
# the answer's commit (#6940 review). Kept outside AXES_FACTORS: the cells run on
# a terminal (tests/lifecycle/security/test_consent_while_question_open.py), not
# on a covering row, so the AX array and its row ids never move.
CONSENT_IDENTITY = ("plain", "versioned-alias", "content-bound")
# The actor "consent changes while the question is open": it revokes the stored
# consent, denies under its spelling, or (control) changes nothing.
CONSENT_ACTOR_CHANGES = ("revoke", "deny", "none")


# A named exclusion per identity no terminal question can reach; a pin cell proves
# each one still holds (test_consent_while_question_open.py).
CONSENT_EXCLUDED: Mapping[str, str] = {
    "content-bound": (
        "CIC1-no-question-for-content-bound-consent: only a local bundle carries "
        "content-bound consent, and a local bundle install asks no trust question (it "
        "skips the executables and prints the exact apm approve command), so no actor "
        "can change it while a question is open"
    ),
}


def consent_identity_cells() -> tuple[tuple[str, str], ...]:
    """Every reachable (CONSENT_IDENTITY, actor change) cell, in a fixed order."""
    return tuple(
        (identity, change)
        for identity, change in product(CONSENT_IDENTITY, CONSENT_ACTOR_CHANGES)
        if identity not in CONSENT_EXCLUDED
    )
