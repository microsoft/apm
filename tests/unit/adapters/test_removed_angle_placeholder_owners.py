"""Closed world for ``<UPPER>`` placeholders after the apm.yml removal (#6297).

apm.yml no longer accepts ``<VAR>``: one detector
(``MCPDependency.removed_placeholders``) feeds the install entry's refusal and
the MCP view's hold-back. The adapters' ``<UPPER>`` translation stays only for
values an MCP registry returns (QL ruling B). These guards fail when a new
caller judges or translates ``<UPPER>`` outside those owners.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apm_cli.models.dependency.mcp import MCPDependency

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-package-launcher")]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"


def _names(text: str, needle: str | re.Pattern[str]) -> bool:
    return bool(needle.search(text)) if isinstance(needle, re.Pattern) else needle in text


def _modules_naming(needle: str | re.Pattern[str]) -> set[str]:
    """Modules whose source holds *needle*: a literal, or a pattern searched for."""
    return {
        path.relative_to(_SRC).as_posix()
        for path in _SRC.rglob("*.py")
        if _names(path.read_text(encoding="utf-8"), needle)
    }


@pytest.mark.parametrize(
    ("needle", "owners"),
    [
        # The angle-bracket pattern itself: the detector, and the registry translation
        # (adapters) and launcher-argument resolution for registry values.
        (
            r"<([A-Z_][A-Z0-9_]*)>",
            {"models/dependency/mcp.py", "adapters/client/base.py", "mcp_env_reference.py"},
        ),
        (
            "_REGISTRY_ANGLE_PLACEHOLDER_RE",
            {"adapters/client/base.py", "adapters/client/vscode.py"},
        ),
        # The per-server judge (``.removed_placeholder_refusal(`` and
        # ``authored_removed_placeholder_refusal``), never the aggregate below.
        (
            re.compile(r"removed_placeholder_refusal\b"),
            {"models/dependency/mcp.py", "install/removed_placeholders.py"},
        ),
        # The aggregate the owner exposes: install's refusal and the audit --ci check
        # read it, so the rule exists once (#7082).
        (
            "removed_placeholder_refusals(",
            {"install/removed_placeholders.py", "policy/ci_checks_support.py"},
        ),
        (
            "removed_placeholder_hold_back",
            {"models/dependency/mcp.py", "integration/mcp_config_view.py"},
        ),
        (
            "refuse_removed_placeholder_servers(",
            {"install/removed_placeholders.py", "install/mcp/command.py"},
        ),
    ],
)
def test_only_the_owners_judge_or_translate_angle_placeholders(
    needle: str, owners: set[str]
) -> None:
    assert _modules_naming(needle) == owners


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        ({"env": {"TOK": "<TOKEN>"}}, (("env.TOK", "TOKEN"),)),
        (
            {"headers": {"Authorization": "Bearer <A> <B>"}},
            (("headers.Authorization", "A"), ("headers.Authorization", "B")),
        ),
        ({"args": ["--t", "<TOKEN>"]}, (("args[1]", "TOKEN"),)),
        ({"args": {"token": "<TOKEN>"}}, (("args.token", "TOKEN"),)),
        ({"url": "https://h.example.test/<TOKEN>"}, (("url", "TOKEN"),)),
        ({"env": {"TOK": "${TOKEN}", "N": "<lower>", "I": "${input:x}"}}, ()),
    ],
    ids=["env", "headers", "args-list", "args-map", "url", "not-angle"],
)
def test_removed_placeholders_reads_env_headers_args_and_url(declaration, expected) -> None:
    dependency = MCPDependency.from_dict({"name": "srv", **declaration})

    assert dependency.removed_placeholders() == expected


def test_messages_group_fields_by_variable_and_name_every_fix() -> None:
    dependency = MCPDependency.from_dict(
        {"name": "srv", "env": {"A": "<A>", "B": "<B>"}, "args": ["<A>"]}
    )

    assert dependency.removed_placeholder_refusal("apm.yml") == (
        "MCP server 'srv' in apm.yml uses '<A>' in env.A, args[0] and '<B>' in env.B; "
        "<VAR> placeholders were removed in v1.0.0. Write '${A}', '${B}' instead."
    )
    assert re.fullmatch(
        r"Held back MCP server 'srv' from package 'acme/pkg': it uses .*; "
        r"<VAR> placeholders were removed in v1\.0\.0\. "
        r"Ask the package author to write '\$\{A\}', '\$\{B\}'\.",
        dependency.removed_placeholder_hold_back("acme/pkg") or "",
    )
    assert MCPDependency.from_dict({"name": "ok"}).removed_placeholder_refusal("apm.yml") is None
