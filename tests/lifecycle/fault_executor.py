"""Run each creditable law's named fault on a built mutant of the installed CLI (#6315).

The artifact is a built wheel (``uv build --wheel``). The executor installs it by
unpacking it into a private site directory and runs the law tests through the
lifecycle ``binary`` driver, whose entry point is a wrapper that puts that
directory first on ``PYTHONPATH``; the test process itself keeps the source
tree. Then, per law in the fault files (``fault_credit.FAULTS_PATHS``):

1. clean control: the law's test passes on the unmodified install;
2. mutant: a copy of the install gets the law's fault (one exact replacement
   inside the owner symbol its mutation row names) and the same test runs.

Each law's record names the fault, the artifact (wheel name and sha256), the
test and both results, with the tests that went red and the test-function line
where the first one did. ``fault_credit.credit_problems`` decides whether that
record may retire the law's forward.

    uv build --wheel --out-dir dist
    python -m tests.lifecycle.fault_executor --wheel dist/apm_cli-*.whl \\
        --out list-fault-evidence.json --check

``--check`` exits 1 when a law the ledger credits does not qualify on this run.
``--write`` stores the run as the committed evidence. With ``--law``, only those
laws run, ``--write`` replaces only their records (#7127) and ``--check`` judges
only them.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from tests.lifecycle import fault_credit
from tests.lifecycle._fault_report import REPORT_ENV

ROOT = fault_credit.ROOT
PACKAGE = "apm_cli"
RUN_TIMEOUT_SECONDS = 1800
# Test-mode switches that turn product behaviour off (E2E mode skips the update
# check); the law tests run as a user's shell would, so a fault there shows.
_TEST_MODE_GATES = frozenset({"APM_E2E_TESTS"})
# Inherited pytest options would change which cases run (--maxfail, -k, -x):
# the control and the mutant run exactly the selection named here.
_PYTEST_ENV = frozenset({"PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_XDIST_AUTO_NUM_WORKERS"})


class FaultError(RuntimeError):
    """A fault or the artifact cannot be used as stated."""


# -- the artifact ------------------------------------------------------------------


def artifact_of(wheel: Path) -> dict[str, str]:
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    return {"kind": "wheel", "name": wheel.name, "sha256": digest}


def install(wheel: Path, site: Path) -> None:
    """Unpack *wheel* into *site* (a pure-Python wheel installs by extraction)."""
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(site)
    if not (site / PACKAGE / "__init__.py").is_file():
        raise FaultError(f"{wheel.name} does not install {PACKAGE}")


def entry_point(site: Path, where: Path) -> Path:
    """A ``binary`` driver entry point that runs the CLI from *site*."""
    script = where / "apm"
    script.write_text(
        "#!/bin/sh\n"
        # Prepend: the world's PYTHONPATH carries its network guard (sitecustomize).
        f"PYTHONPATH='{site}'${{PYTHONPATH:+:$PYTHONPATH}} PYTHONDONTWRITEBYTECODE=1 "
        f"exec '{sys.executable}' "
        '-m apm_cli.cli "$@"\n',
        encoding="ascii",
    )
    script.chmod(0o755)
    return script


def installed_from(site: Path) -> Path:
    """Where the entry point's interpreter imports the CLI from (must be *site*)."""
    probe = subprocess.run(
        [sys.executable, "-c", f"import {PACKAGE}; print({PACKAGE}.__file__)"],
        env={**os.environ, "PYTHONPATH": str(site)},
        cwd=tempfile.gettempdir(),
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(probe.stdout.strip()).resolve()


# -- the fault -----------------------------------------------------------------------


def _symbol_lines(tree: ast.Module, symbol: str) -> tuple[int, int]:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == symbol:
                return node.lineno, node.end_lineno or node.lineno
    raise FaultError(f"no symbol {symbol}")


def apply_fault(site: Path, fault: Mapping[str, Any]) -> None:
    """Replace ``old`` by ``new`` once, inside ``symbol`` of ``file`` in the install."""
    path = site / fault["file"]
    text = path.read_text(encoding="utf-8")
    old, new = fault["old"], fault["new"]
    if text.count(old) != 1:
        raise FaultError(f"{fault['law']}: 'old' occurs {text.count(old)} times in {path.name}")
    first, last = _symbol_lines(ast.parse(text), fault["symbol"])
    start = text[: text.index(old)].count("\n") + 1
    if not (first <= start and start + old.rstrip("\n").count("\n") <= last):
        raise FaultError(f"{fault['law']}: the fault lies outside {fault['symbol']}")
    path.write_text(text.replace(old, new), encoding="utf-8")


# -- running tests -------------------------------------------------------------------


def _outcomes(lines: Iterable[str]) -> tuple[dict[str, str], dict[str, list]]:
    """``{nodeid: passed|failed|skipped|error}`` and the frames of each failed call."""
    outcomes: dict[str, str] = {}
    frames: dict[str, list] = {}
    for line in lines:
        record = json.loads(line)
        node, when, outcome = record["nodeid"], record["when"], record["outcome"]
        if outcome == "failed":
            outcomes[node] = "failed" if when == "call" else "error"
            if when == "call":
                frames[node] = record.get("frames") or []
        elif outcome == "skipped":  # any skipped phase earns no fault credit (#6342 review)
            if outcomes.get(node) != "error":
                outcomes[node] = "skipped"
        elif when == "call":
            outcomes.setdefault(node, "passed")
    return outcomes, frames


def run_tests(tests: Sequence[str], apm: Path, scratch: Path) -> tuple[dict, dict]:
    report = scratch / "report.jsonl"
    report.unlink(missing_ok=True)
    report.touch()
    env = {
        **{
            key: value
            for key, value in os.environ.items()
            if key not in _TEST_MODE_GATES | _PYTEST_ENV
        },
        "APM_LIFECYCLE_DRIVER": "binary",
        "APM_BINARY_PATH": str(apm),
        REPORT_ENV: str(report),
    }
    command = [sys.executable, "-m", "pytest", *tests, "-n", "0", "-p", "no:cacheprovider"]
    command += ["-p", "tests.lifecycle._fault_report", "--tb=short", "-q"]
    subprocess.run(command, cwd=ROOT, env=env, check=False, timeout=RUN_TIMEOUT_SECONDS)
    return _outcomes(report.read_text(encoding="utf-8").splitlines())


def _relative(path: str) -> str:
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            return candidate.as_posix()
    return candidate.as_posix()


def red_at(test: str, frames: Sequence[Sequence]) -> dict[str, Any] | None:
    """The test-function line the failure went through (its first frame in that file)."""
    file = test.partition("::")[0]
    for path, lineno in frames:
        if _relative(str(path)) == file:
            lines = (ROOT / file).read_text(encoding="utf-8").splitlines()
            return {"file": file, "lineno": lineno, "line": lines[lineno - 1].strip()}
    return None


def _summary(outcomes: Mapping[str, str]) -> str:
    values = set(outcomes.values())
    if not values:
        return "not-run"
    for outcome in ("error", "failed", "skipped"):
        if outcome in values:
            return outcome
    return "passed"


# -- one law -------------------------------------------------------------------------


def _mine(test: str, outcomes: Mapping[str, str]) -> dict[str, str]:
    return {
        node: outcome
        for node, outcome in sorted(outcomes.items())
        if fault_credit.function_of(node) == test
    }


def run_law(
    fault: Mapping[str, Any], clean: Path, control: Mapping[str, str], work: Path
) -> dict[str, Any]:
    law, test = fault["law"], fault["test"]
    site = work / law / "site"
    shutil.copytree(clean, site)
    record: dict[str, Any] = {
        "mutation": fault["mutation"],
        "test": test,
        "fault": {"file": fault["file"], "symbol": fault["symbol"], "applied": False},
        "control": {"outcome": _summary(_mine(test, control)), "tests": _mine(test, control)},
    }
    try:
        apply_fault(site, fault)
    except FaultError as error:
        record["result"] = {"outcome": "not-applied", "reason": str(error)}
        return record
    record["fault"]["applied"] = True
    outcomes, frames = run_tests([test], entry_point(site, work / law), work / law)
    mine = _mine(test, outcomes)
    red = [node for node, outcome in mine.items() if outcome == "failed"]
    record["result"] = {
        "outcome": _summary(mine),
        "tests": mine,
        "red": red,
        "red_at": red_at(test, frames[red[0]]) if red else None,
    }
    return record


def execute(wheel: Path, faults: Mapping[str, Mapping[str, Any]], work: Path) -> dict[str, Any]:
    clean = work / "clean" / "site"
    install(wheel, clean)
    if not installed_from(clean).is_relative_to(clean.resolve()):
        raise FaultError("the entry point does not import the installed artifact")
    tests = sorted({fault["test"] for fault in faults.values()})
    control, _ = run_tests(tests, entry_point(clean, clean.parent), clean.parent)
    artifact = artifact_of(wheel)
    laws = {}
    for law, fault in sorted(faults.items()):
        record = run_law({**fault, "law": law}, clean, control, work)
        laws[law] = {"artifact": artifact, **record}
        print(
            f"[i] {law}: control {record['control']['outcome']}, "
            f"mutant {record['result']['outcome']}",
            flush=True,
        )
    return {"schema_version": 1, "artifact": artifact, "laws": laws}


# -- the ledger ----------------------------------------------------------------------


def credited_laws() -> dict[str, Mapping[str, Any]]:
    from scripts.lifecycle_ledger import read_ledger

    rows = read_ledger(ROOT)["property_catalog"]
    return {row["id"]: row["credit"] for row in rows if "credit" in row}


def check(evidence: Mapping[str, Any], faults: Mapping[str, Any]) -> list[str]:
    """Problems of every credited law *faults* names, on *evidence*."""
    mutations = fault_credit.load_mutations()
    problems = []
    for law, credit in sorted(credited_laws().items()):
        if law not in faults and law in fault_credit.load_faults():
            continue  # a law this run did not select
        problems += fault_credit.credit_problems(
            law, credit, faults.get(law), evidence["laws"].get(law), mutations
        )
    return problems


def merged(stored: Mapping[str, Any], run: Mapping[str, Any]) -> dict[str, Any]:
    """*stored* evidence with the records of the laws *run* executed replaced.

    Each law record carries its own artifact; the top-level one names the newest run.
    """
    return {**stored, "artifact": run["artifact"], "laws": {**stored["laws"], **run["laws"]}}


def write_evidence(
    run: Mapping[str, Any], *, out: Path | None, committed: Path | None, partial: bool
) -> None:
    """Write *run* to *out*, and store it at *committed* (merged into it when *partial*).

    The stored snapshot is computed before either file is written, and *committed*
    is written last, so ``--out`` naming the committed file never truncates the
    records a partial run did not select.
    """
    stored = None
    if committed is not None:
        stored = merged(fault_credit.load_evidence(committed), run) if partial else run
    for target, document in ((out, run), (committed, stored)):
        if target is not None:
            target.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", "utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fault_executor", description=__doc__.splitlines()[0])
    parser.add_argument("--wheel", type=Path, required=True, help="the built apm_cli wheel")
    parser.add_argument("--out", type=Path, help="write this run's evidence here")
    parser.add_argument("--law", action="append", default=[], help="run only these laws")
    parser.add_argument("--check", action="store_true", help="fail on a credited law")
    parser.add_argument("--write", action="store_true", help="store as committed evidence")
    args = parser.parse_args(argv)
    faults = fault_credit.load_faults()
    if args.law:
        faults = {law: faults[law] for law in args.law}
    with tempfile.TemporaryDirectory(prefix="apm-law-faults-") as work:
        evidence = execute(args.wheel.resolve(), faults, Path(work))
    committed = fault_credit.EVIDENCE_PATH if args.write else None
    write_evidence(evidence, out=args.out, committed=committed, partial=bool(args.law))
    if not args.check:
        return 0
    problems = check(evidence, faults)
    for problem in problems:
        print(f"[x] {problem}")
    if not problems:
        print(f"[+] {len(faults)} credited laws qualify on {args.wheel.name}")
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
