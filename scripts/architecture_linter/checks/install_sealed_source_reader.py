"""Deploy-path readers go through ``utils/sealed_probe.py`` (#6704).

A kept local package image (#6704) and a reused plugin image (#5838) are not
recopied, so the seal is the only thing between an edited member and its
deployment. ``install-deployment-sealed-source-reader`` closes the world in two
parts:

* no module outside ``utils/sealed_probe.py`` and ``utils/sealed_files.py``
  calls ``read_sealed``: every seal-aware read goes through the probe
  (``read_package_text``, ``read_package_bytes``, ``verified_bytes``);
* in ``src/apm_cli/integration/`` and ``src/apm_cli/install/`` the raw file
  reads (``open``, ``read_text``, ``read_bytes``, ``os.open``, ``os.read``,
  ``shutil.copy*``) are count-pinned per file in
  ``.apm/architecture/sealed-source-reader-baseline.json``. Most of them read
  lockfiles, targets and state, never a package source; a new one fails, so a
  new deploy-path reader cannot skip the probe unnoticed. A file under its count
  fails until the baseline is lowered (shrink-only).

Static only: no runtime cost. Regenerate the baseline with
``python -m scripts.architecture_linter.checks.install_sealed_source_reader --write-baseline``.
"""

from __future__ import annotations

import ast
import json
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
_MODULE_READS = {
    "os": frozenset({"open", "read"}),
    "io": frozenset({"open"}),
    "shutil": frozenset({"copy", "copy2", "copyfile", "copytree", "copyfileobj"}),
}


def raw_read_lines(tree: ast.AST) -> list[int]:
    """Line of every raw file read call in *tree*."""
    found: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "open":
            found.append(node.lineno)
        elif isinstance(func, ast.Attribute):
            owner = func.value.id if isinstance(func.value, ast.Name) else None
            if func.attr in _READ_METHODS or func.attr in _MODULE_READS.get(owner, ()):
                found.append(node.lineno)
    return found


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
        tree = ast.parse(source_text(facts), filename=path)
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
        reads, allowed = raw_read_lines(tree), pins.get(path, 0)
        if len(reads) > allowed:
            findings.extend(
                violation(
                    rule,
                    path,
                    f"raw file read on the deploy path ({len(reads)} here, {allowed} pinned): "
                    "read a package source through utils/sealed_probe, or pin a read of a "
                    "non-package file in the baseline",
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
            reads = raw_read_lines(ast.parse(file.read_text(encoding="utf-8"), filename=path))
            if reads:
                counts[path] = len(reads)
    return counts


if __name__ == "__main__":  # pragma: no cover - maintenance entry point
    repo = Path(__file__).resolve().parents[3]
    if sys.argv[1:] == ["--write-baseline"]:
        pinned = _count(repo)
        (repo / SEALED_READER_BASELINE).write_text(
            json.dumps({"version": 1, "files": pinned}, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"{sum(pinned.values())} raw read(s) in {len(pinned)} file(s) pinned")
