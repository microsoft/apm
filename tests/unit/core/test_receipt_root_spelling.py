"""#5611: MCP write evidence reads one root-anchored path spelling (core/receipt_root.py)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from apm_cli.core.receipt_root import anchored_proof_file_ok, config_spelling

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-legacy-mcp-ownership-key-migration"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX symbolic links"),
]


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path]:
    """``(resolved, lexical)``: one home reached directly and through a link."""
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    home = (real / "home").resolve()
    home.mkdir()
    return home, linked / "home"


def test_every_root_spelling_is_recorded_as_the_lexical_one(roots: tuple[Path, Path]) -> None:
    resolved, lexical = roots
    expected = (lexical / ".cursor" / "mcp.json").as_posix()

    assert config_spelling(resolved, lexical, str(resolved / ".cursor" / "mcp.json")) == expected
    assert config_spelling(resolved, lexical, str(lexical / ".cursor" / "mcp.json")) == expected
    outside = resolved.parent.parent / "elsewhere" / "mcp.json"
    assert config_spelling(resolved, lexical, str(outside)) == outside.as_posix()
    assert config_spelling(resolved, lexical, None) is None


def test_both_root_spellings_verify(roots: tuple[Path, Path]) -> None:
    resolved, lexical = roots
    (resolved / ".cursor").mkdir()
    (resolved / ".cursor" / "mcp.json").write_text("{}\n", encoding="utf-8")

    assert anchored_proof_file_ok(resolved, lexical, lexical / ".cursor" / "mcp.json")
    assert anchored_proof_file_ok(resolved, lexical, resolved / ".cursor" / "mcp.json")
    assert not anchored_proof_file_ok(resolved, lexical, resolved.parent / "mcp.json")


def test_a_link_below_the_root_is_refused_under_either_spelling(
    roots: tuple[Path, Path],
) -> None:
    """A folder relinked to a place inside the root still has a link component."""
    resolved, lexical = roots
    (resolved / "cursor-real").mkdir()
    (resolved / "cursor-real" / "mcp.json").write_text("{}\n", encoding="utf-8")
    (resolved / ".cursor").symlink_to(resolved / "cursor-real", target_is_directory=True)

    assert not anchored_proof_file_ok(resolved, lexical, lexical / ".cursor" / "mcp.json")
    assert not anchored_proof_file_ok(resolved, lexical, resolved / ".cursor" / "mcp.json")
