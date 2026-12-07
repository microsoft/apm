"""The harness conformance ratchet: ``tests/quality/harness_conformance.json``.

Every APPLIES cell of a live contract promise (``harness_contract.harness_obligations``)
is either ``required`` (it names the lifecycle witness whose OBLIGATION receipt
covers it; ``ReceiptWitnessPlugin`` enforces the receipt), ``known_failing`` (its
witness runs as a strict ``KnownFailure`` citing the open issue it names) or
``baseline`` (it names the issue that owns the gap). The baseline only shrinks;
known_failing never takes a cell the base required or recorded. A cell exempt
from a harness zero baseline must satisfy ``harness_contract.exemption_allowed``.
Only lifecycle witnesses count: a unit test or a static scan is not a witness.

``python -m tests.lifecycle.harness_ratchet --base <sha>`` regenerates the file:
existing required rows are kept, new cells enter the baseline under
``--owner`` and stale cells are dropped.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from filelock import FileLock

from tests.lifecycle import harness_contract
from tests.lifecycle.known import TRACKING

ROOT = Path(__file__).resolve().parents[2]
RATCHET_PATH = ROOT / "tests" / "quality" / "harness_conformance.json"
WITNESS_ROOT = "tests/lifecycle/"
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Ratchet:
    base_sha: str = ""
    required: Mapping[str, str] = field(default_factory=dict)
    baseline: Mapping[str, str] = field(default_factory=dict)
    exemptions: Mapping[str, str] = field(default_factory=dict)
    known_failing: Mapping[str, str] = field(default_factory=dict)
    # Required cells whose witness may end as a strict KnownFailure xfail: cell ->
    # the open issue the KnownFailure tracks. Reviewed, and shrink-only.
    required_known_failing: Mapping[str, str] = field(default_factory=dict)
    has_ledger: bool = True


# The ledger cells the first ratchet with a ledger may carry (#5797): the
# HC-UNSUP-01 cells whose earlier oracle matched incidental output. A base
# without the ledger section compares against this set.
BOOTSTRAP_KNOWN_FAILING: Mapping[str, str] = {
    f"HC-UNSUP-01|{cell}": "#5797"
    for cell in (
        "agent-skills|project",
        "agent-skills|user",
        "antigravity|project",
        "gemini|project",
        "gemini|user",
        "hermes|project",
        "windsurf|project",
        "windsurf|user",
    )
}


def load_ratchet(path: Path = RATCHET_PATH) -> Ratchet:
    if not path.is_file():
        return Ratchet()
    data = json.loads(path.read_text(encoding="ascii"))
    return Ratchet(
        base_sha=data.get("base_sha", ""),
        required=dict(data.get("required", {})),
        baseline=dict(data.get("baseline", {})),
        exemptions=dict(data.get("exemptions", {})),
        known_failing=dict(data.get("known_failing", {})),
        required_known_failing=dict(data.get("required_known_failing", {})),
    )


def known_failing_problems(ratchet: Ratchet) -> list[str]:
    """Ledger rows that are not required cells or that cite no issue."""
    problems = [
        f"{key}: in required_known_failing but not a required cell"
        for key in sorted(set(ratchet.required_known_failing) - set(ratchet.required))
    ]
    problems += [
        f"{key}: tracking {issue!r} is not '#<issue>'"
        for key, issue in sorted(ratchet.required_known_failing.items())
        if not re.fullmatch(r"#[1-9][0-9]*", issue)
    ]
    return problems


def known_failing_growth(current: Ratchet, base: Ratchet | None) -> list[str]:
    """Ledger rows the current ratchet adds over the base (or the bootstrap set)."""
    allowed = (
        base.required_known_failing
        if base is not None and base.has_ledger
        else BOOTSTRAP_KNOWN_FAILING
    )
    return sorted(
        key for key, issue in current.required_known_failing.items() if allowed.get(key) != issue
    )


def cell_problems(ratchet: Ratchet, cells: Mapping[str, object]) -> list[str]:
    """Cells the ratchet does not account for exactly once, and ids it names that are not cells."""
    problems = []
    sections = {
        "required": ratchet.required,
        "baseline": ratchet.baseline,
        "known_failing": ratchet.known_failing,
    }
    recorded = set().union(*sections.values())
    names = list(sections)
    for i, first in enumerate(names):
        for second in names[i + 1 :]:
            both = sorted(set(sections[first]) & set(sections[second]))
            problems += [f"{key}: both {first} and {second}" for key in both]
    problems += [
        f"{key}: known_failing must cite '#<open issue>', not {issue!r}"
        for key, issue in sorted(ratchet.known_failing.items())
        if not TRACKING.fullmatch(issue)
    ]
    problems += [
        f"{key}: no required witness and no baseline owner" for key in sorted(set(cells) - recorded)
    ]
    problems += [
        f"{key}: not an APPLIES cell of a live promise" for key in sorted(recorded - set(cells))
    ]
    return problems


def exemption_problems(ratchet: Ratchet, cells: Mapping[str, object]) -> list[str]:
    problems = []
    for promise_id, issue in sorted(ratchet.exemptions.items()):
        item = harness_contract.promise(promise_id)
        if item.feature_issue != issue:
            problems.append(
                f"{promise_id}: exemption issue {issue} is not the promise's feature issue"
            )
        elif not harness_contract.exemption_allowed(promise_id, ratchet.baseline, cells):
            problems.append(f"{promise_id}: exempt only when every applicable cell is baseline")
    return problems


def _test_names(path: Path) -> frozenset[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return frozenset(
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    )


def witness_problems(ratchet: Ratchet, root: Path = ROOT) -> list[str]:
    """Required rows whose witness is not a lifecycle test that exists."""
    problems = []
    names: dict[str, frozenset[str]] = {}
    for key, node in sorted(ratchet.required.items()):
        path, _, test = node.partition("::")
        function = test.split("[", 1)[0]
        if not path.startswith(WITNESS_ROOT):
            problems.append(f"{key}: witness {node} is not a lifecycle test")
            continue
        if path not in names:
            file = root / path
            names[path] = _test_names(file) if file.is_file() else frozenset()
        if function not in names[path]:
            problems.append(f"{key}: witness {node} does not exist")
    return problems


def collected_witness_nodes(root: Path = ROOT) -> frozenset[str]:
    """Node ids pytest collects from every module a required witness names."""
    paths = sorted({node.partition("::")[0] for node in load_ratchet().required.values()})
    if not paths:
        return frozenset()
    collected = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:xdist",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            *paths,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if collected.returncode not in (0, 5):
        raise RuntimeError(f"witness collection failed:\n{collected.stdout}{collected.stderr}")
    return frozenset(line.strip() for line in collected.stdout.splitlines() if "::" in line)


def uncollected_witnesses(ratchet: Ratchet, collected: frozenset[str]) -> list[str]:
    """Required cells whose witness node is not collected (renamed, unparametrized or removed)."""
    return [
        f"{key}: witness {node} is not collected"
        for key, node in sorted(ratchet.required.items())
        if node not in collected
    ]


def pending_witness_leaks(texts: Mapping[str, str]) -> list[str]:
    """Committed artifacts that carry a cell of a pending-witness promise."""
    prefixes = [
        f"{item.id}|" for item in harness_contract.promises(status=harness_contract.PENDING_WITNESS)
    ]
    return sorted(name for name, text in texts.items() if any(p in text for p in prefixes))


class BaseUnavailableError(RuntimeError):
    """The comparison base of the shrink-only check cannot be resolved."""


_BASE_REF = "refs/harness-ratchet/base"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)


def resolve_base_commit(root: Path = ROOT, env: Mapping[str, str] | None = None) -> str | None:
    """The base the change is applied to; never a SHA the ratchet declares.

    In CI (``GITHUB_ACTIONS``) it is fetched explicitly: the tip of the pull
    request base branch (``GITHUB_BASE_REF``; the checkout is the merge commit
    onto it), else the first parent of HEAD (a merge queue or push commit). An
    unreachable base raises ``BaseUnavailableError``. Outside CI it is the
    merge base of HEAD with ``origin/main``, or ``None`` when that is missing.
    """
    env = os.environ if env is None else env
    if env.get("GITHUB_ACTIONS") != "true":
        merge_base = _git(root, "merge-base", "HEAD", "origin/main")
        return (merge_base.stdout.strip() or None) if merge_base.returncode == 0 else None
    # Parallel workers share one clone, and concurrent shallow fetches collide on
    # .git/shallow.lock: fetch once per test session under a lock and share it.
    common = _git(root, "rev-parse", "--git-common-dir")
    git_dir = (root / common.stdout.strip()) if common.returncode == 0 else root
    head = _git(root, "rev-parse", "HEAD").stdout.strip()
    branch = env.get("GITHUB_BASE_REF", "")
    key = hashlib.sha256(f"{_session_id()}|{head}|{branch}".encode()).hexdigest()[:16]
    cache = git_dir / f"apm-harness-base-{key}"
    with FileLock(str(git_dir / "apm-harness-base.lock"), timeout=300):
        if cache.is_file():
            return cache.read_text(encoding="utf-8").strip()
        base = _fetch_base_commit(root, branch, head)
        cache.write_text(base, encoding="utf-8")
        return base


def _session_id() -> str:
    """One id per test session, shared by its xdist workers."""
    return os.environ.get("PYTEST_XDIST_TESTRUNUID") or f"pid-{os.getpid()}"


def _fetch_base_commit(root: Path, branch: str, head: str) -> str:
    if branch:
        # A pull_request checkout is the merge commit of the PR onto this tip.
        step = _git(
            root, "fetch", "--no-tags", "--depth=1", "origin", f"+refs/heads/{branch}:{_BASE_REF}"
        )
        resolved = _git(root, "rev-parse", "--verify", _BASE_REF) if step.returncode == 0 else step
    else:
        # A merge queue or push commit: its first parent is the base.
        step = _git(root, "fetch", "--no-tags", "--depth=2", "origin", head) if head else None
        resolved = (
            _git(root, "rev-parse", "--verify", "HEAD^1") if step and step.returncode == 0 else step
        )
    if resolved is None or resolved.returncode != 0 or not resolved.stdout.strip():
        detail = resolved.stderr.strip() if resolved is not None else "no HEAD"
        raise BaseUnavailableError(f"cannot resolve the ratchet base: {detail}")
    return resolved.stdout.strip()


def ratchet_at(commit: str, root: Path = ROOT) -> Ratchet | None:
    """The committed ratchet at *commit*; ``None`` when that commit has no ratchet file."""
    rel = RATCHET_PATH.relative_to(ROOT).as_posix()
    shown = _git(root, "show", f"{commit}:{rel}")
    if shown.returncode != 0:
        if _git(root, "cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
            raise BaseUnavailableError(f"base commit {commit} is not in the clone")
        return None
    data = json.loads(shown.stdout)
    return Ratchet(
        base_sha=data.get("base_sha", ""),
        required=dict(data.get("required", {})),
        baseline=dict(data.get("baseline", {})),
        known_failing=dict(data.get("known_failing", {})),
        required_known_failing=dict(data.get("required_known_failing", {})),
        has_ledger="required_known_failing" in data,
    )


def baseline_growth(current: Ratchet, base: Ratchet) -> list[str]:
    """Baseline cells the current ratchet adds over the base; ``base_sha`` is never consulted."""
    return sorted(set(current.baseline) - set(base.baseline))


def known_failing_demotions(current: Ratchet, base: Ratchet) -> list[str]:
    """known_failing cells the base had already recorded elsewhere: a required cell demoted
    to a known failure, or a baseline cell parked there. Only a cell that is new at the
    base (a new promise or target, witnessed red in the same change) may enter it."""
    recorded = set(base.required) | set(base.baseline)
    return sorted((set(current.known_failing) - set(base.known_failing)) & recorded)


def regenerate(ratchet: Ratchet, cells: Mapping[str, object], owner: str, base_sha: str) -> dict:
    required = {key: node for key, node in ratchet.required.items() if key in cells}
    known = {key: issue for key, issue in ratchet.known_failing.items() if key in cells}
    baseline = {
        key: ratchet.baseline.get(key, owner)
        for key in sorted(cells)
        if key not in required and key not in known
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "description": (
            "Harness conformance ratchet (tests/lifecycle/harness_contract.py). required: "
            "cell -> lifecycle witness node whose OBLIGATION receipt covers it. known_failing: "
            "cell -> open issue of its strict KnownFailure witness; it only takes new cells. "
            "baseline: cell -> owning issue; it only shrinks. exemptions: promise -> feature issue. "
            "required_known_failing: required cell -> open issue its strict KnownFailure "
            "tracks; reviewed and shrink-only."
        ),
        "base_sha": base_sha,
        "exemptions": dict(sorted(ratchet.exemptions.items())),
        "required_known_failing": dict(sorted(ratchet.required_known_failing.items())),
        "required": dict(sorted(required.items())),
        "known_failing": dict(sorted(known.items())),
        "baseline": baseline,
    }


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m tests.lifecycle.harness_ratchet")
    parser.add_argument("--owner", default="#3616", help="issue owning new baseline cells")
    parser.add_argument("--base", default="", help="base commit the baseline is generated at")
    args = parser.parse_args(argv)
    cells = harness_contract.harness_obligations()
    data = regenerate(load_ratchet(), cells, args.owner, args.base or load_ratchet().base_sha)
    RATCHET_PATH.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n", encoding="ascii")
    print(
        f"[+] wrote {RATCHET_PATH.relative_to(ROOT)}: {len(data['required'])} required, "
        f"{len(data['known_failing'])} known_failing, {len(data['baseline'])} baseline"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
