"""Declared moves for the complexity ratchet: proven, never inferred.

A grandfathered function keyed by ``path::qualname`` normally becomes new code
when it moves. ``tests/quality/complexity_moves.json`` lets a change declare a
move explicitly; the ratchet keeps the entry under the new key only when it can
prove the move against the base ref:

- the old key is grandfathered at the base ref and the new key is not (no
  collision, no chain through a key this change minted);
- the old function is gone from the head tree and the new one exists;
- the Ruff metrics of the function are identical on both sides;
- the ``def`` node is AST-identical (body, docstring, decorators, arguments,
  returns); only its name may differ, so a pure rename is allowed.

The manifest is append-only: entries the base ref holds are history, and only
entries new against the base ref are this change's declarations. AST identity
is the ratchet's proof only; behaviour drift from the new module context
(globals, imports) stays the job of CI and the integration suites.
"""

from __future__ import annotations

import ast
import copy
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ratchet_baseline import BaselineError

MOVES_RELATIVE = "tests/quality/complexity_moves.json"
_METRIC_RE = re.compile(r"\((\d+) > 0\)")

Entry = tuple[str, str, str]


@dataclass(frozen=True)
class Move:
    """One declared move of a grandfathered function."""

    source: str
    target: str

    @property
    def old(self) -> tuple[str, str]:
        path, _sep, qualname = self.source.partition("::")
        return path, qualname

    @property
    def new(self) -> tuple[str, str]:
        path, _sep, qualname = self.target.partition("::")
        return path, qualname

    def __str__(self) -> str:
        return f"{self.source} -> {self.target}"


def _key(value: object, where: str) -> str:
    if not isinstance(value, str) or value.count("::") != 1:
        raise BaselineError(
            f"invalid complexity move manifest{where}: {value!r} is not path::qualname"
        )
    path, _sep, qualname = value.partition("::")
    parts = path.split("/")
    if not path or not qualname or path.startswith("/") or ".." in parts or "\\" in path:
        raise BaselineError(
            f"invalid complexity move manifest{where}: {value!r} is not a repo path"
        )
    return value


def parse_moves(text: str, where: str) -> list[Move]:
    """Validate the manifest shape and return its moves in order."""
    payload = json.loads(text)
    if not isinstance(payload, dict) or set(payload) != {"schema_version", "moves"}:
        raise BaselineError(f"invalid complexity move manifest{where}: unexpected object shape")
    if payload["schema_version"] != 1 or not isinstance(payload["moves"], list):
        raise BaselineError(f"invalid complexity move manifest{where}: unsupported schema")
    moves = []
    for item in payload["moves"]:
        if not isinstance(item, dict) or set(item) != {"from", "to"}:
            raise BaselineError(f"invalid complexity move manifest{where}: malformed move {item!r}")
        moves.append(Move(_key(item["from"], where), _key(item["to"], where)))
    return moves


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    git = shutil.which("git")
    if git is None:
        raise BaselineError("git executable not found")
    return subprocess.run(  # noqa: S603 - fixed git operation, no shell
        [git, "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def source_at(root: Path, ref: str, path: str) -> str | None:
    """The file at *ref*, or ``None`` when the ref does not hold it."""
    listed = _git(root, "ls-tree", "--name-only", ref, "--", path)
    if listed.returncode != 0:
        raise BaselineError(f"cannot list {path} at {ref}: {listed.stderr.strip()}")
    if not listed.stdout.strip():
        return None
    shown = _git(root, "show", f"{ref}:{path}")
    if shown.returncode != 0:
        raise BaselineError(f"cannot read {path} at {ref}: {shown.stderr.strip()}")
    return shown.stdout


def declared_moves(root: Path, ref: str) -> list[Move]:
    """Moves this change declares: the manifest entries new against *ref*."""
    head_path = root / MOVES_RELATIVE
    head = parse_moves(head_path.read_text(encoding="utf-8"), "") if head_path.exists() else []
    base_text = source_at(root, ref, MOVES_RELATIVE)
    base = parse_moves(base_text, f" at {ref}") if base_text is not None else []
    if head[: len(base)] != base:
        raise BaselineError(
            f"complexity move manifest is append-only: entries committed at {ref} "
            "may not be edited, reordered or removed"
        )
    return head[len(base) :]


def find_function(source: str, qualname: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The ``def`` node *qualname* names (``Class.method``, ``outer.<locals>.inner``)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    found = None

    def visit(node: ast.AST, prefix: str) -> None:
        nonlocal found
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                if name == qualname and found is None:
                    found = child
                visit(child, f"{name}.<locals>.")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return found


def _shape(node: ast.AST) -> str:
    """The node's AST without its name or positions: body, docstring and decorators included."""
    anonymous = copy.deepcopy(node)
    anonymous.name = ""
    return ast.dump(anonymous, include_attributes=False)


def function_metrics(
    sources: dict[str, str],
    functions: dict[str, ast.AST],
    rules: list[str],
    settings: dict[str, str],
) -> dict[str, tuple[tuple[str, int], ...]]:
    """Ruff metrics per *functions* key, with every limit at 0 so each value is reported.

    *sources* maps a key to its whole file so the measurement sees the same
    module the ratchet does; one Ruff run covers every side of every move.
    """
    with tempfile.TemporaryDirectory(prefix="apm-ratchet-moves-") as scratch:
        files: dict[str, str] = {}
        for index, (key, text) in enumerate(sorted(sources.items())):
            name = f"m{index}.py"
            (Path(scratch) / name).write_text(text, encoding="utf-8")
            files[name] = key
        command = [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--no-cache",
            "--isolated",
            "--exit-zero",
            "--output-format",
            "json",
            "--select",
            ",".join(rules),
        ]
        for setting in settings.values():
            command += ["--config", f"{setting} = 0"]
        command += sorted(files)
        result = subprocess.run(  # noqa: S603 - fixed ruff invocation, no shell
            command, cwd=scratch, capture_output=True, text=True, encoding="utf-8", check=False
        )
    if result.returncode != 0:
        raise BaselineError(f"ruff failed ({result.returncode}): {result.stderr.strip()}")
    metrics: dict[str, dict[str, int]] = {key: dict.fromkeys(rules, 0) for key in functions}
    for diagnostic in json.loads(result.stdout):
        key = files.get(Path(diagnostic["filename"]).name)
        match = _METRIC_RE.search(diagnostic.get("message", ""))
        if key is None or match is None:
            continue
        if diagnostic["location"]["row"] == functions[key].lineno:
            metrics[key][diagnostic["code"]] = int(match.group(1))
    return {key: tuple(sorted(values.items())) for key, values in metrics.items()}


def _grandfathered(entries: set[Entry], path: str, qualname: str) -> bool:
    return any(p == path and q == qualname for p, q, _rule in entries)


def _key_problem(
    move: Move, base: set[Entry], ref: str, claimed: set[tuple[str, str]]
) -> str | None:
    if move.old in claimed or move.new in claimed:
        return "the key is declared by another move in this change"
    if not _grandfathered(base, *move.old):
        return f"the old key is not grandfathered at {ref}"
    if _grandfathered(base, *move.new):
        return f"the new key is already grandfathered at {ref}"
    return None


def prove_moves(
    root: Path,
    ref: str,
    moves: list[Move],
    base: set[Entry],
    rules: list[str],
    settings: dict[str, str],
) -> tuple[list[Move], list[tuple[Move, str]]]:
    """Split *moves* into proven and rejected (with the reason)."""
    rejected: list[tuple[Move, str]] = []
    candidates: list[tuple[Move, ast.AST, ast.AST]] = []
    sources: dict[str, str] = {}
    functions: dict[str, ast.AST] = {}
    claimed: set[tuple[str, str]] = set()
    seen = [key for move in moves for key in (move.old, move.new)]
    duplicated = {key for key in seen if seen.count(key) > 1}
    for move in moves:
        problem = _key_problem(move, base, ref, duplicated | claimed)
        head_old = _read(root / move.old[0])
        head_new = _read(root / move.new[0])
        base_old = source_at(root, ref, move.old[0])
        if problem is None and head_old is not None and find_function(head_old, move.old[1]):
            problem = "the old function still exists"
        old_node = find_function(base_old, move.old[1]) if base_old is not None else None
        new_node = find_function(head_new, move.new[1]) if head_new is not None else None
        if problem is None and old_node is None:
            problem = f"the old function is missing at {ref}"
        if problem is None and new_node is None:
            problem = "the new function does not exist"
        if problem is not None:
            rejected.append((move, problem))
            continue
        claimed.update((move.old, move.new))
        index = len(candidates)
        sources[f"{index}:old"], functions[f"{index}:old"] = base_old, old_node
        sources[f"{index}:new"], functions[f"{index}:new"] = head_new, new_node
        candidates.append((move, old_node, new_node))
    metrics = function_metrics(sources, functions, rules, settings) if candidates else {}
    proven: list[Move] = []
    for index, (move, old_node, new_node) in enumerate(candidates):
        if metrics[f"{index}:old"] != metrics[f"{index}:new"]:
            rejected.append((move, "the metrics differ"))
        elif _shape(old_node) != _shape(new_node):
            rejected.append((move, "the body differs"))
        else:
            proven.append(move)
    return proven, rejected


def _read(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None


def remap(entries: set[Entry], moves: list[Move]) -> set[Entry]:
    """*entries* with each proven move's old key renamed to its new key (same rules)."""
    renames = {move.old: move.new for move in moves}
    return {
        (*renames.get((path, qualname), (path, qualname)), rule) for path, qualname, rule in entries
    }
