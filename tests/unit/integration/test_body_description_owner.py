"""A description derived from a Markdown body has one owner (#6792).

``apm_cli.integration.body_description`` derives it for Cursor rules and
Codex agents. The architecture rule ``hooks-integrations-body-description``
keeps it the only derivation; these cells pin what it derives.
"""

from __future__ import annotations

import pytest

from apm_cli.integration.body_description import body_description

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


@pytest.mark.parametrize(
    ("body", "description"),
    [
        ("# Testing conventions\n", "Testing conventions"),
        ("<!-- markdownlint-disable MD041 -->\n# Testing conventions\n", "Testing conventions"),
        ("<!--\nmulti-line\n-->\nUse type hints. Always.\n", "Use type hints"),
        ("<!-- x --> Use type hints. Always.\n", "Use type hints"),
        ("<!-- a --> <!-- b --> Use type hints.\n", "Use type hints"),
        ("<!-- a --> <!--\nstill a comment\n-->\n# Heading\n", "Heading"),
        ("<!--\nmulti-line\n--> Use type hints.\n", "Use type hints"),
        (
            "```sql\nSELECT 1;\n```\nAlways parameterize SQL queries.\n",
            "Always parameterize SQL queries",
        ),
        ("~~~\n# not a heading\n~~~\n# Real heading\n", "Real heading"),
        ("# 1. Python style\n", "1. Python style"),
        ("Rules for package.json files. More.\n", "Rules for package.json files"),
        ("#\n\nPlain text.\n", "Plain text"),
        ("", ""),
    ],
)
def test_the_owner_derives_from_the_first_heading_or_sentence(body, description):
    assert body_description(body) == description


def test_headings_only_ignores_a_leading_sentence():
    assert body_description("Review the diff.\n", headings_only=True) == ""
    assert body_description("<!-- x -->\n# Code Reviewer\n", headings_only=True) == "Code Reviewer"


_COMMENTED_FENCE = "<!-- note\n```\nhidden example\n-->\n# Real Heading\nReal first paragraph.\n"
_LONG_FENCE = "````markdown\n```\ninner example\n```\n````\n# Real Heading\nReal first paragraph.\n"


@pytest.mark.parametrize("headings_only", [False, True], ids=["default", "headings-only"])
@pytest.mark.parametrize(
    "body",
    [
        _COMMENTED_FENCE,
        "<!--\n```python\nhidden example\n-->\n# Real Heading\n",
        _LONG_FENCE,
        "~~~~\n~~~\ninner example\n~~~~~\n# Real Heading\n",
        "```\n~~~\ninner example\n```\n# Real Heading\n",
        "```\n``` not a close\ninner example\n```\n# Real Heading\n",
    ],
    ids=[
        "fence-opener-in-comment",
        "fence-opener-with-info-in-comment",
        "four-backticks-around-three",
        "four-tildes-closed-by-five",
        "tildes-do-not-close-backticks",
        "close-carries-no-info-string",
    ],
)
def test_fences_follow_commonmark_open_and_close_rules(body, headings_only):
    """#6792 residual: a closing fence uses the opener's character and at least
    its length, carries no info string, and a fence inside an HTML comment opens
    nothing."""
    assert body_description(body, headings_only=headings_only) == "Real Heading"


@pytest.mark.parametrize(
    ("body", "default", "headings"),
    [
        # A backtick info string cannot hold a backtick: inline code, not a fence.
        ("```Use SQL``` for queries.\n# Real Heading\n", "```Use SQL``` for queries", ""),
        ("```js`x\n# Real Heading\n```\n# Other\n", "```js`x", ""),
        # A tilde info string may hold one.
        ("~~~ a`b\n# hidden\n~~~\n# Real Heading\n", "Real Heading", "Real Heading"),
        # Four leading spaces make indented code: neither a close nor an opener.
        (
            "```\ncode\n    ```\nInner example.\n```\n# Real Heading\n",
            "Real Heading",
            "Real Heading",
        ),
        ("    ```\n# Real Heading\n", "Real Heading", "Real Heading"),
        # A tab advances to the next 4-column stop.
        (
            "```\ncode\n\t```\nInner example.\n```\n# Real Heading\n",
            "Real Heading",
            "Real Heading",
        ),
        (" \t# hidden\n# Real Heading\n", "Real Heading", "Real Heading"),
        ("\t```\n# Real Heading\n", "Real Heading", "Real Heading"),
        (" \t```\n# Real Heading\n", "Real Heading", "Real Heading"),
        # Up to three leading spaces still open and close a fence.
        ("   ```\n# hidden\n   ```\n# Real Heading\n", "Real Heading", "Real Heading"),
    ],
    ids=[
        "inline-backticks-are-prose",
        "backtick-info-with-backtick",
        "tilde-info-may-hold-backtick",
        "indented-close-does-not-close",
        "indented-opener-is-code",
        "tab-indented-close-does-not-close",
        "space-tab-indent-is-code",
        "tab-indented-fence-is-not-an-opener",
        "space-tab-fence-is-not-an-opener",
        "three-space-fence",
    ],
)
def test_fence_openers_and_closes_follow_commonmark_indent_and_info(body, default, headings):
    """#6792 residual: info strings and indentation decide what is a fence."""
    assert body_description(body) == default
    assert body_description(body, headings_only=True) == headings
