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
