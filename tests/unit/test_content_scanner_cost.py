"""#5838: the content scan costs Python work per finding, not per character.

``scan_text`` must report exactly what the former per-character loop reported
(same findings, positions, severities and order). ``_reference_scan_text`` below
is that loop, kept here as the test oracle only.
"""

from __future__ import annotations

import random
import sys
from collections.abc import Callable

import pytest

from apm_cli.security.content_scanner import (
    _CHAR_LOOKUP,
    ContentScanner,
    ScanFinding,
    _combine_surrogate_pairs,
    _zwj_in_emoji_context,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-content-scan-cost")]


def _reference_scan_text(content: str, filename: str = "") -> list[ScanFinding]:
    """The per-character scan that ``scan_text`` replaced (oracle only)."""
    if not content or content.isascii():
        return []
    content = _combine_surrogate_pairs(content)
    findings: list[ScanFinding] = []
    for line_idx, line_text in enumerate(content.split("\n")):
        for col_idx, ch in enumerate(line_text):
            cp = ord(ch)
            if cp == 0xFEFF:
                start = line_idx == 0 and col_idx == 0
                findings.append(
                    ScanFinding(
                        file=filename,
                        line=line_idx + 1,
                        column=col_idx + 1,
                        char=repr(ch),
                        codepoint="U+FEFF",
                        severity="info" if start else "warning",
                        category="bom" if start else "zero-width",
                        description="Byte order mark at start of file"
                        if start
                        else "Byte order mark in middle of file (possible hidden content)",
                    )
                )
                continue
            entry = _CHAR_LOOKUP.get(cp)
            if entry is not None:
                sev, cat, desc = entry
                if cp == 0x200D and _zwj_in_emoji_context(line_text, col_idx):
                    sev = "info"
                    desc = "Zero-width joiner (emoji sequence)"
                findings.append(
                    ScanFinding(
                        file=filename,
                        line=line_idx + 1,
                        column=col_idx + 1,
                        char=repr(ch),
                        codepoint=f"U+{cp:04X}",
                        severity=sev,
                        category=cat,
                        description=desc,
                    )
                )
    return findings


def _assert_same(content: str) -> list[ScanFinding]:
    expected = _reference_scan_text(content, "f.md")
    assert ContentScanner.scan_text(content, "f.md") == expected
    return expected


_SUSPICIOUS = sorted({*_CHAR_LOOKUP, 0xFEFF})

_TABLE = {
    "empty": "",
    "ascii": "plain\r\ntext\n",
    "prose without findings": "caf\u00e9 \u2014 a \u2192 b \u201cq\u201d \u2018s\u2019\n",
    "bom at start": "\ufeffhello \u2014 world\n",
    "bom mid line": "a\ufeffb\n",
    "bom at start of line two": "x\u2014\n\ufeffy\n",
    "crlf keeps columns": "a\r\n\u200bb\r\nc\u200b\r\n",
    "match at line start and end": "\u200bmid\u00a0\n\u202eend\u200b",
    "several matches on one line": "\u200b\u200c\u200d\u2060\u00ad\u00a0\u3000x\u202e",
    "only newlines": "\n\n\u200b\n\n",
    "zwj family emoji": "\U0001f468\u200d\U0001f469\u200d\U0001f467\n",
    "zwj after skin tone": "\U0001f469\U0001f3fd\u200d\U0001f680\n",
    "zwj after vs16": "\u2764\ufe0f\u200d\U0001f525\n",
    "zwj at line start after emoji line": "\U0001f469\n\u200d\U0001f680\n",
    "zwj at line end before emoji line": "\U0001f469\u200d\n\U0001f680\n",
    "zwj between letters": "a\u200db\n",
    "tag characters as a surrogate pair": "x\udb40\udc01y\udb40\udc7f\n",
    "lone high surrogate": "\u2014\ud800z\n",
    "lone low surrogate": "\u2014\udc00z\n",
    "reversed pair": "\u2014\udc00\ud800\n",
    "pair then lone": "\ud83d\ude00\ud800\n",
    "astral variation selector": "a\U000e0100b\n",
    "astral after a pair shifts one column": "\ud83d\ude00\u200b\n",
}


@pytest.mark.parametrize("content", list(_TABLE.values()), ids=list(_TABLE))
def test_findings_match_the_reference_on_the_table(content: str) -> None:
    _assert_same(content)


@pytest.mark.parametrize(
    "context",
    ["{c}", "x{c}y", "a\nb\n{c}tail", "head{c}\nnext", "a\r\n{c}\r\n", "{c}\u2014{c}"],
)
def test_every_suspicious_codepoint_matches_the_reference(context: str) -> None:
    for cp in _SUSPICIOUS:
        expected = _assert_same(context.format(c=chr(cp)))
        assert expected, f"U+{cp:04X} is not reported in {context!r}"


def test_random_mixed_documents_match_the_reference() -> None:
    rng = random.Random(5838)  # noqa: S311 -- seeded test corpus, not cryptography
    alphabet = [
        *"abc xyz#-*",
        "\n",
        "\r\n",
        "\u2014",
        "\u2192",
        "\u201c",
        "\u2019",
        "\U0001f469",
        "\U0001f680",
        "\U0001f3fd",
        "\ufe0f",
        "\u200d",
        "\ufeff",
        "\ud800",
        "\udc00",
        "\udb40",
        "\udc01",
        *(chr(cp) for cp in _SUSPICIOUS),
    ]
    for _ in range(300):
        _assert_same("".join(rng.choices(alphabet, k=rng.randint(1, 120))))


def test_every_codepoint_matches_the_reference() -> None:
    step = 0x4000
    for low in range(0, 0x110000, step):
        codepoints = range(low, min(low + step, 0x110000))
        _assert_same("\n".join(f"a{chr(cp)}b" for cp in codepoints))
        _assert_same("\n".join(chr(cp) for cp in codepoints))


def _calls(action: Callable[[], object]) -> int:
    """Count Python and builtin calls while *action* runs, observing without patching."""
    calls = 0

    def profiler(_frame, event, _arg):
        nonlocal calls
        if event in ("call", "c_call"):
            calls += 1

    previous = sys.getprofile()
    sys.setprofile(profiler)
    try:
        action()
    finally:
        sys.setprofile(previous)
    return calls


def _markdown(prose_repeats: int) -> str:
    prose = "Use the tool \u2014 then \u2192 check \u201cquotes\u201d and \u2018this\u2019. " * (
        prose_repeats
    )
    lines = []
    for index in range(200):
        marker = ("\u00a0", "\u200b", "\ufeff", "\u202e")[index % 4] if index % 25 == 0 else ""
        lines.append(f"- item {index}: {prose}{marker}")
    return "\n".join(lines) + "\n"


def test_scan_cost_tracks_findings_not_characters() -> None:
    short, long = _markdown(1), _markdown(20)
    findings = _assert_same(long)
    assert len(findings) == 8
    assert [(f.line, f.codepoint) for f in _reference_scan_text(short)] == [
        (f.line, f.codepoint) for f in findings
    ]

    short_calls = _calls(lambda: ContentScanner.scan_text(short))
    long_calls = _calls(lambda: ContentScanner.scan_text(long))

    # 20x the characters, the same 8 findings: the same Python-level work.
    assert long_calls == short_calls, (short_calls, long_calls, len(long))
    assert long_calls <= 40 * len(findings) + 20, long_calls
