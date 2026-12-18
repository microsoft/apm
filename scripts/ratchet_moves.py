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


def refuse_symlinks(root: Path, path: Path, label: str) -> None:
    """Fail when *path* or any directory between it and *root* is a symlink.

    A symlinked file or ancestor is read here but looked up at the base ref
    under another path, which would skip the growth check.
    """
    inside = root in path.parents
    for candidate in (path, *path.parents) if inside else (path,):
        if candidate == root:
            return
        if candidate.is_symlink():
            raise BaselineError(f"{label} may not be a symlink or sit under one: {candidate}")


def declared_moves(root: Path, ref: str) -> list[Move]:
    """Moves this change declares: the manifest entries new against *ref*."""
    head_path = root / MOVES_RELATIVE
    refuse_symlinks(root, head_path, "complexity move manifest")
    head = parse_moves(head_path.read_text(encoding="utf-8"), "") if head_path.exists() else []
    base_text = source_at(root, ref, MOVES_RELATIVE)
    base = parse_moves(base_text, f" at {ref}") if base_text is not None else []
    if head[: len(base)] != base:
        raise BaselineError(
            f"complexity move manifest is append-only: entries committed at {ref} "
            "may not be edited, reordered or removed"
        )
    return head[len(base) :]


def find_functions(source: str, qualname: str) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Every ``def`` node *qualname* names (``Class.method``, ``outer.<locals>.inner``).

    More than one (conditional or redefined functions) is ambiguous: the ratchet
    keys them as one entry, so no single definition can vouch for the others.
    Parsed with type comments so an edited ``# type:`` comment is an edit.
    """
    tree = ast.parse(source, type_comments=True)  # SyntaxError: the caller fails closed
    found: list[ast.FunctionDef | ast.AsyncFunctionDef] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                if name == qualname:
                    found.append(child)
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


def _ruff_metrics(
    root: Path, path: str, source: str, row: int, rules: list[str], settings: dict[str, str]
) -> tuple[tuple[str, int], ...]:
    """Ruff's value per rule for the function defined at *row*, as the ratchet observes it.

    The source is read on stdin under its real repository path, so the repo's
    Ruff configuration applies as in ``observe``; ``noqa`` is ignored and every
    limit is 0 so each value is reported.
    """
    command = [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "--no-cache",
        "--ignore-noqa",
        "--exit-zero",
        "--output-format",
        "json",
        "--select",
        ",".join(rules),
    ]
    for setting in settings.values():
        command += ["--config", f"{setting} = 0"]
    command += ["--stdin-filename", path, "-"]
    result = subprocess.run(  # noqa: S603 - fixed ruff invocation, no shell
        command,
        cwd=root,
        input=source,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        raise BaselineError(f"ruff failed ({result.returncode}): {result.stderr.strip()}")
    values = dict.fromkeys(rules, 0)
    for diagnostic in json.loads(result.stdout):
        match = _METRIC_RE.search(diagnostic.get("message", ""))
        if match and diagnostic["location"]["row"] == row and diagnostic["code"] in values:
            values[diagnostic["code"]] = int(match.group(1))
    return tuple(sorted(values.items()))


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


def _in_scope(path: str, scope: list[str]) -> bool:
    return path.endswith(".py") and any(
        path == root or path.startswith(f"{root}/") for root in scope
    )


def _source_problem(
    root: Path, ref: str, move: Move, scope: list[str]
) -> tuple[str | None, tuple[ast.AST, ast.AST, str, str] | None]:
    """Why *move* is not a move of one function to a new place, or its (old, new) defs."""
    if not (_in_scope(move.old[0], scope) and _in_scope(move.new[0], scope)):
        return "a key is outside the ratchet's Python scope", None
    try:
        return _sides(root, ref, move)
    except SyntaxError as error:
        return f"a source does not parse ({error.msg}); the move cannot be proven", None


def _sides(
    root: Path, ref: str, move: Move
) -> tuple[str | None, tuple[ast.AST, ast.AST, str, str] | None]:
    head_old = _read(root / move.old[0])
    if head_old is not None and find_functions(head_old, move.old[1]):
        return "the old function still exists", None
    base_new = source_at(root, ref, move.new[0])
    if base_new is not None and find_functions(base_new, move.new[1]):
        return f"the new function already existed at {ref}", None
    base_old = source_at(root, ref, move.old[0])
    head_new = _read(root / move.new[0])
    olds = find_functions(base_old, move.old[1]) if base_old is not None else []
    news = find_functions(head_new, move.new[1]) if head_new is not None else []
    if not olds:
        return f"the old function is missing at {ref}", None
    if not news:
        return "the new function does not exist", None
    if len(olds) > 1 or len(news) > 1:
        return "the qualname names more than one definition", None
    return None, (olds[0], news[0], base_old, head_new)


def prove_moves(
    root: Path,
    ref: str,
    moves: list[Move],
    base: set[Entry],
    rules: list[str],
    settings: dict[str, str],
    scope: list[str],
) -> tuple[list[Move], list[tuple[Move, str]]]:
    """Split *moves* into proven and rejected (with the reason)."""
    seen = [key for move in moves for key in (move.old, move.new)]
    duplicated = {key for key in seen if seen.count(key) > 1}
    proven: list[Move] = []
    rejected: list[tuple[Move, str]] = []
    for move in moves:
        problem = _key_problem(move, base, ref, duplicated)
        sides = None
        if problem is None:
            problem, sides = _source_problem(root, ref, move, scope)
        if problem is None and sides is not None:
            old_node, new_node, old_text, new_text = sides
            old_metrics = _ruff_metrics(
                root, move.old[0], old_text, old_node.lineno, rules, settings
            )
            new_metrics = _ruff_metrics(
                root, move.new[0], new_text, new_node.lineno, rules, settings
            )
            if old_metrics != new_metrics:
                problem = "the metrics differ"
            elif _shape(old_node) != _shape(new_node):
                problem = "the body differs"
        if problem is None:
            proven.append(move)
        else:
            rejected.append((move, problem))
    return proven, rejected


def _read(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None


def remap(entries: set[Entry], moves: list[Move]) -> set[Entry]:
    """*entries* with each proven move's old key renamed to its new key (same rules)."""
    renames = {move.old: move.new for move in moves}
    return {
        (*renames.get((path, qualname), (path, qualname)), rule) for path, qualname, rule in entries
    }
