"""Code-only view of a Python file for lexical needle checks (#5315).

Needle checks read ``FileFacts.lines`` and match raw text. A required needle
satisfied only by a comment let a guard pass after the code it protects was
gone, and a forbidden name named only in a comment was flagged as a violation.
``code_only_lines`` blanks comments and docstrings so a needle matches code
tokens only. A docstring leaves an empty ``""`` on its first row, so checks
that rebuild and parse the source still see a valid body. Line numbers and code columns are kept, so a finding still points
at the right place.

A directive comment such as ``# architecture-authority-exempt: <reason>`` is
kept: it is an instruction to the linter, not prose.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize

_DIRECTIVE_COMMENT = re.compile(r"#\s*[a-z][a-z-]*-exempt\b")
_DOCSTRING_OWNERS = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _docstring_rows(tree: ast.AST, lines: tuple[str, ...]) -> dict[int, str]:
    """Return ``{row: replacement}`` blanking each module, class and def docstring.

    The docstring becomes an empty ``""`` where it stood, so a body whose only
    statement is its docstring still parses when a check rebuilds the source
    from these lines; code sharing its first row (``class X: "..."``) or, for a
    one-row docstring, its last row is kept. A multi-row docstring followed by
    code on its last row is left alone: no row-preserving rewrite parses.
    """
    rows: dict[int, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, _DOCSTRING_OWNERS) or not node.body:
            continue
        first = node.body[0]
        if not (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
            and first.end_lineno is not None
        ):
            continue
        start, end = first.lineno - 1, first.end_lineno - 1
        if end >= len(lines):
            continue
        head = lines[start].encode("utf-8")[: first.col_offset]
        tail = lines[end].encode("utf-8")[first.end_col_offset or 0 :]
        if start == end:
            rows[start] = (head + b'""' + tail).decode("utf-8")
            continue
        if tail.strip():
            continue
        rows.update(dict.fromkeys(range(start + 1, end + 1), ""))
        rows[start] = (head + b'""').decode("utf-8")
    return rows


def _comment_columns(text: str) -> dict[int, int] | None:
    """Return ``{row: column}`` of each prose comment, or None if text does not tokenize."""
    columns: dict[int, int] = {}
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.COMMENT and not _DIRECTIVE_COMMENT.match(token.string):
                columns[token.start[0] - 1] = token.start[1]
    except (tokenize.TokenError, SyntaxError):
        return None
    return columns


def code_only_lines(text: str, lines: tuple[str, ...], tree: ast.AST) -> tuple[str, ...]:
    """Return *lines* with prose comments and docstrings blanked.

    Falls back to *lines* unchanged when *text* does not tokenize, so a
    malformed file is judged exactly as before.
    """
    newline_rows = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
    if newline_rows != len(lines):
        # splitlines() also breaks on form feeds and similar; rows would not line up.
        return lines
    columns = _comment_columns(text)
    if columns is None:
        return lines
    out = list(lines)
    for row, column in columns.items():
        if row < len(out):
            out[row] = out[row][:column].rstrip()
    # Docstrings are judged on comment-free rows, so a trailing comment never
    # reads as code after a docstring.
    for row, replacement in _docstring_rows(tree, tuple(out)).items():
        out[row] = replacement
    return tuple(out)
