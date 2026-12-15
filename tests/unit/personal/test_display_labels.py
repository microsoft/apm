"""Personal profile problems and displays show sources only through display_source (#6507).

A source may carry credential-shaped values (``?sig=``); the problem text a
refusal is built from must already be masked, before any console rendering.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.personal.plan import resolve_tree

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-personal-skill-selection")]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"
# The profile surface: every module that builds problem or display text from a source.
_SURFACE = (
    "personal/plan.py",
    "personal/apply.py",
    "personal/store.py",
    "commands/profile.py",
    "lens/personal_layer.py",
)


def test_a_problem_string_never_carries_a_raw_source_value() -> None:
    problems: list[str] = []
    allow_all = SimpleNamespace(denial=lambda _pkg: None)
    resolve_tree(["https://host.example/o/r?sig=S3CR3T-6507"], Path("."), allow_all, problems)
    assert problems, "an unpinned source must be refused"
    assert all("S3CR3T-6507" not in problem for problem in problems), problems
    assert any("sig=" in problem for problem in problems), problems


def _raw_source_fields(path: Path) -> list[int]:
    """Lines of f-strings that interpolate a ``.source`` attribute directly."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.FormattedValue)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "source"
    ]


@pytest.mark.parametrize("module", _SURFACE)
def test_no_text_interpolates_a_raw_source(module: str) -> None:
    """Static guard: text shows ``.label`` or ``display_source(...)``, never ``.source``."""
    assert _raw_source_fields(_SRC / module) == []


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("https://u:a/b@host/o/r", "https://host/o/r"),
        ("https://u:a#b@host/o/r", "https://host/o/r"),
        ("https://u:p@ss@host/o/r#ref=x", "https://host/o/r#ref=x"),
        ("https://host:8443/o/r@v1#release=2", "https://host:8443/o/r@v1#release=2"),
        ("https://host/o/r@v1", "https://host/o/r@v1"),
        ("acme/review#release=2", "acme/review#release=2"),
        ("ghp_PRIVATE_CANARY@host.example/o/r#v1", "host.example/o/r#v1"),
        ("alice:pa@ss@host.example/o/r#v1", "host.example/o/r#v1"),
        ("tok@host.example:8443/o/r", "host.example:8443/o/r"),
        ("git@github.com:o/r.git", "git@github.com:o/r.git"),
        ("review@marketplace", "review@marketplace"),
        ("./local/pkg@v1", "./local/pkg@v1"),
    ],
)
def test_strip_userinfo_matches_the_shared_authority_split(given: str, stored: str) -> None:
    from apm_cli.personal.store import strip_userinfo

    assert strip_userinfo(given) == stored


@pytest.mark.parametrize(
    "given", ["ghp_PRIVATE_CANARY@host.example/o/r#v1", "alice:pa@ss@host.example/o/r#v1"]
)
def test_scheme_less_userinfo_never_reaches_display(given: str) -> None:
    from apm_cli.utils.credential_rendering import redact_url_userinfo

    shown = redact_url_userinfo(given)
    assert shown.startswith("host.example/o/r"), shown
    assert "CANARY" not in shown and "pa@" not in shown and "ss@" not in shown


def test_conflicting_ref_values_are_masked_in_the_problem() -> None:
    problems: list[str] = []
    allow_all = SimpleNamespace(denial=lambda _pkg: None)
    # The first source is unpinned, so nothing is fetched; the second conflicts.
    sources = ["acme/review", "acme/review#token=S3CR3T-REF-6507"]
    resolve_tree(sources, Path("."), allow_all, problems)
    assert any("conflicting versions" in problem for problem in problems), problems
    assert all("S3CR3T-REF-6507" not in problem for problem in problems), problems


def test_two_servers_on_different_ports_never_conflict() -> None:
    problems: list[str] = []
    deny_all = SimpleNamespace(denial=lambda _pkg: "denied before any fetch")
    sources = ["git.example:8443/org/repo#v1", "git.example:9443/org/repo#v2"]
    resolve_tree(sources, Path("."), deny_all, problems)
    assert problems == ["denied before any fetch", "denied before any fetch"], problems
