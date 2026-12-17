"""The one owner of a description derived from a Markdown body (#6792).

Cursor rules and Codex agents derive a description when their source declares
none. It comes from the first heading or prose line of the body, past HTML
comments and fenced code blocks: a heading keeps its full text, and a prose
line ends at its first sentence (a period followed by a space or the line end,
so "package.json" and "3.12" stay whole).
"""

from __future__ import annotations

import re

_SENTENCE_END = re.compile(r"\.(?:\s|$)")
# CommonMark: a fence is 3+ backticks or 3+ tildes indented at most three
# spaces (a backtick fence's info string holds no backtick); it closes on a line
# of the same character, at least as long, with nothing after it.
_FENCE_OPEN = re.compile(r"(`{3,}|~{3,})(.*)")
_LEADING = re.compile(r"[ \t]*")


def _indent(line: str) -> int:
    """Columns of leading whitespace, a tab advancing to the next 4-column stop."""
    return len(_LEADING.match(line).group(0).expandtabs(4))


def _opens(line: str) -> str:
    """The fence *line* opens, or "" when it opens none."""
    leading = _LEADING.match(line).end()
    match = _FENCE_OPEN.match(line, leading) if _indent(line) <= 3 else None
    if match is None or (match.group(1)[0] == "`" and "`" in match.group(2)):
        return ""
    return match.group(1)


def _closes(line: str, fence: str) -> bool:
    text = line.strip()
    return _indent(line) <= 3 and text.startswith(fence) and not text.strip(fence[0])


def _indented_code(line: str) -> bool:
    """Four columns of indent before any text: an indented code line."""
    return bool(line.strip()) and _indent(line) >= 4


def body_description(body: str, *, headings_only: bool = False) -> str:
    """Return the description *body* yields, or "" when it yields none.

    With *headings_only*, only a heading counts: a body whose first content
    line is prose yields "" (Codex agents then fall back to their name).
    """
    fence = ""
    in_comment = False
    for line in body.splitlines():
        text = line.strip()
        if fence:
            fence = "" if _closes(line, fence) else fence
            continue
        opener = "" if in_comment else _opens(line)
        if opener:
            fence = opener
            continue
        if not in_comment and _indented_code(line):
            continue
        if in_comment or text.startswith("<!--"):
            # Text after comments closed on the same line still counts.
            while True:
                end = text.find("-->")
                in_comment = end < 0
                text = "" if in_comment else text[end + 3 :].strip()
                if not text.startswith("<!--"):
                    break
            if not text:
                continue
        if text.startswith("#"):
            heading = text.lstrip("#").strip()
            if heading:
                return heading
            continue
        if text:
            return "" if headings_only else _SENTENCE_END.split(text, maxsplit=1)[0].strip()
    return ""
