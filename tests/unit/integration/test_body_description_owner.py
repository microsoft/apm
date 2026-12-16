"""A description derived from a Markdown body has one owner (#6792).

``apm_cli.integration.body_description`` derives it for Cursor rules and
Codex agents. The guard fails if an integrator derives one itself again
(a heading strip outside the owner) or stops calling the owner.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from apm_cli.integration.body_description import body_description

pytestmark = pytest.mark.unit

_INTEGRATION = Path(__file__).resolve().parents[3] / "src" / "apm_cli" / "integration"
_OWNER = "body_description.py"
_CALLERS = ("instruction_integrator.py", "agent_integrator.py")


@pytest.mark.parametrize(
    ("body", "description"),
    [
        ("# Testing conventions\n", "Testing conventions"),
        ("<!-- markdownlint-disable MD041 -->\n# Testing conventions\n", "Testing conventions"),
        ("<!--\nmulti-line\n-->\nUse type hints. Always.\n", "Use type hints"),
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


def _heading_strips(source: str) -> list[int]:
    """Lines of *source* that strip Markdown heading markers (``.lstrip("#")``)."""
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "lstrip"
        and any(isinstance(arg, ast.Constant) and arg.value == "#" for arg in node.args)
    ]


def test_only_the_owner_strips_heading_markers():
    offenders = {
        path.name: _heading_strips(path.read_text(encoding="utf-8"))
        for path in sorted(_INTEGRATION.glob("*.py"))
        if path.name != _OWNER
    }
    assert {name: lines for name, lines in offenders.items() if lines} == {}


def test_the_guard_catches_a_reintroduced_derivation():
    planted = "def derive(line):\n    return line.strip().lstrip('#').strip()\n"
    assert _heading_strips(planted) == [2]


@pytest.mark.parametrize("caller", _CALLERS)
def test_each_deriving_integrator_calls_the_owner(caller):
    tree = ast.parse((_INTEGRATION / caller).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "body_description"
    ]
    assert calls, f"{caller} no longer derives descriptions through body_description"
