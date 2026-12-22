"""Deploy-path readers go through ``utils/sealed_probe.py`` (#6704).

A kept local package image (#6704) and a reused plugin image (#5838) are not
recopied, so the seal is the only thing between an edited member and its
deployment. ``install-deployment-sealed-source-reader`` closes the world in two
parts:

* no module outside ``utils/sealed_probe.py`` and ``utils/sealed_files.py``
  calls ``read_sealed``: every seal-aware read goes through the probe
  (``read_package_text``, ``read_package_bytes``, ``verified_bytes``);
* in ``src/apm_cli/integration/`` and ``src/apm_cli/install/`` the raw file
  reads (``open`` and any ``.open``, ``read_text``, ``read_bytes``,
  ``os.read``, ``shutil.copy*``, ``path_security.read_regular_file``) are count-pinned per file in
  ``.apm/architecture/sealed-source-reader-baseline.json``. Most of them read
  lockfiles, targets and state, never a package source; a new one fails, so a
  new deploy-path reader cannot skip the probe unnoticed. A file under its count
  fails until the baseline is lowered (shrink-only). A new read of a file that
  is never a package source (a lockfile, a config) carries
  ``# sealed-source-exempt: <reason>`` on a line of its call and is not counted;
  a marker with no reason fails.

Static only: no runtime cost. Regenerate the baseline with
``python -m scripts.architecture_linter.checks.install_sealed_source_reader --write-baseline``.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Violation

GUARD_SEALED_SOURCE_READER = "install-deployment-sealed-source-reader"
SEALED_READER_BASELINE = ".apm/architecture/sealed-source-reader-baseline.json"
_SEAL_OWNERS = frozenset({"src/apm_cli/utils/sealed_probe.py", "src/apm_cli/utils/sealed_files.py"})
_PINNED_ROOTS = ("src/apm_cli/integration/", "src/apm_cli/install/")
_READ_METHODS = frozenset({"read_text", "read_bytes"})
_EXEMPT = re.compile(r"#\s*sealed-source-exempt:(?P<reason>[^#]*)")
# path_security's whole-file readers: a package read through them skips the seal too.
_HELPER_READS = frozenset({"read_regular_file", "read_regular_or_none"})
_MODULE_READS = {
    "os": frozenset({"open", "read"}),
    "io": frozenset({"open"}),
    "shutil": frozenset({"copy", "copy2", "copyfile", "copytree", "copyfileobj"}),
}


def _bindings(tree: ast.AST) -> tuple[dict[str, str], frozenset[str]]:
    """``(local name -> reader module, names bound to a reader by from-import)``.

    ``import shutil as sh`` binds ``sh`` to shutil; ``from shutil import copyfile``
    (or ``... as cf``) binds the bare name, so neither form hides a read.
    """
    modules = {name: name for name in _MODULE_READS}
    readers: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _MODULE_READS:
                    modules[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module in _MODULE_READS:
            readers.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name in _MODULE_READS[node.module]
            )
        elif isinstance(node, ast.ImportFrom):
            readers.update(
                alias.asname or alias.name for alias in node.names if alias.name in _HELPER_READS
            )
    return modules, frozenset(readers)


def raw_read_calls(tree: ast.AST) -> list[ast.Call]:
    """Every raw file read call in *tree*."""
    modules, readers = _bindings(tree)
    found: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and (
            func.id == "open" or func.id in readers or func.id in _HELPER_READS
        ):
            found.append(node)
        elif isinstance(func, ast.Attribute):
            owner = func.value.id if isinstance(func.value, ast.Name) else None
            module = modules.get(owner) if owner is not None else None
            # ``.open`` on any object: a Path, os, io, gzip or a zip archive.
            if (
                func.attr in _READ_METHODS
                or func.attr in _HELPER_READS
                or func.attr == "open"
                or func.attr in _MODULE_READS.get(module, ())
            ):
                found.append(node)
    return found


def counted_reads(source: str, tree: ast.AST) -> tuple[list[int], list[int]]:
    """``(lines of unmarked raw reads, lines of a marker with no reason)``."""
    lines = source.splitlines()
    counted: list[int] = []
    unreasoned: list[int] = []
    for call in raw_read_calls(tree):
        span = lines[call.lineno - 1 : (call.end_lineno or call.lineno)]
        marks = [m for m in map(_EXEMPT.search, span) if m is not None]
        if not marks:
            counted.append(call.lineno)
        elif not any(m.group("reason").strip() for m in marks):
            unreasoned.append(call.lineno)
    return counted, unreasoned


def _read_sealed_lines(tree: ast.AST) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "read_sealed")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "read_sealed")
        )
    ]


def _pinned(path: str) -> bool:
    return path.endswith(".py") and path.startswith(_PINNED_ROOTS)


def _load_pins(provider: FactsProvider) -> tuple[dict[str, int], list[Violation]]:
    rule = GUARD_SEALED_SOURCE_READER
    facts, failures = checked_facts(provider, SEALED_READER_BASELINE, rule)
    if failures:
        return {}, list(failures)
    try:
        pins = json.loads("\n".join(facts.lines))["files"]
        return {str(key): int(value) for key, value in pins.items()}, []
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return {}, [violation(rule, SEALED_READER_BASELINE, f"unreadable pins: {exc}")]


def check_sealed_source_reader(provider: FactsProvider) -> tuple[Violation, ...]:
    """Seal-aware reads go through the probe; raw reads on the deploy path are pinned."""
    rule = GUARD_SEALED_SOURCE_READER
    pins, findings = _load_pins(provider)
    counted: set[str] = set()
    for path in sorted(p for p in provider.inventory if p.startswith("src/apm_cli/")):
        if not path.endswith(".py") or path in _SEAL_OWNERS:
            continue
        facts, failures = checked_facts(provider, path, rule, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        text = source_text(facts)
        tree = ast.parse(text, filename=path)
        findings.extend(
            violation(
                rule,
                path,
                "calls read_sealed directly; read a sealed member through "
                "utils/sealed_probe (verified_bytes, read_package_text, read_package_bytes)",
                line=line,
            )
            for line in _read_sealed_lines(tree)
        )
        if not _pinned(path):
            continue
        counted.add(path)
        (reads, unreasoned), allowed = counted_reads(text, tree), pins.get(path, 0)
        findings.extend(
            violation(rule, path, "sealed-source-exempt needs a reason after the colon", line=line)
            for line in unreasoned
        )
        if len(reads) > allowed:
            findings.extend(
                violation(
                    rule,
                    path,
                    f"raw file read on the deploy path ({len(reads)} here, {allowed} pinned): "
                    "read a package source through utils/sealed_probe, or mark a read of a "
                    "file that is never a package source with "
                    "'# sealed-source-exempt: <reason>'",
                    line=line,
                )
                for line in reads
            )
        elif len(reads) < allowed:
            findings.append(
                violation(
                    rule,
                    SEALED_READER_BASELINE,
                    f"{path} has {len(reads)} raw read(s), {allowed} pinned: lower the pin",
                )
            )
    findings.extend(
        violation(rule, SEALED_READER_BASELINE, f"pins a file with no raw reads: {path}")
        for path, count in sorted(pins.items())
        if count and path not in counted
    )
    return tuple(findings)


def _count(root: Path) -> dict[str, int]:
    counts = {}
    for file in sorted(root.glob("src/apm_cli/**/*.py")):
        path = file.relative_to(root).as_posix()
        if _pinned(path):
            text = file.read_text(encoding="utf-8")
            reads = counted_reads(text, ast.parse(text, filename=path))[0]
            if reads:
                counts[path] = len(reads)
    return counts


if __name__ == "__main__":  # pragma: no cover - maintenance entry point
    repo = Path(__file__).resolve().parents[3]
    if sys.argv[1:] == ["--write-baseline"]:
        pinned = _count(repo)
        baseline = repo / SEALED_READER_BASELINE
        kept = json.loads(baseline.read_text(encoding="utf-8")).get("reasons", {})
        reasons = {path: why for path, why in kept.items() if path in pinned}
        baseline.write_text(
            json.dumps(
                {"version": 1, "files": pinned, "reasons": reasons}, indent=2, sort_keys=True
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"{sum(pinned.values())} raw read(s) in {len(pinned)} file(s) pinned")
