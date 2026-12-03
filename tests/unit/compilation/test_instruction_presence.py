"""The install hint's cheap instruction check answers as the full discovery would (#5838)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.compilation.user_root_context import (
    discover_global_instructions,
    global_instruction_presence,
)
from apm_cli.primitives.discovery import clear_discovery_cache

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def _instruction(root: Path, rel: str, apply_to: str | None) -> None:
    path = root / "apm_modules" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    front = f'applyTo: "{apply_to}"\n' if apply_to else ""
    path.write_text(f"---\ndescription: d\n{front}---\nBody\n", encoding="utf-8")


_PRESENCE_WORLDS = {
    "none": [],
    "global": [("o/p/.apm/instructions/g.instructions.md", None)],
    "scoped-only": [("o/p/.apm/instructions/s.instructions.md", "**/*.py")],
    "both": [
        ("o/p/.apm/instructions/s.instructions.md", "**/*.py"),
        ("o/q/.apm/instructions/g.instructions.md", None),
    ],
    "same-name-scoped-first": [
        ("a/p/.apm/instructions/x.instructions.md", "**/*.py"),
        ("b/p/.apm/instructions/x.instructions.md", None),
    ],
    "same-name-global-first": [
        ("a/p/.apm/instructions/x.instructions.md", None),
        ("b/p/.apm/instructions/x.instructions.md", "**/*.py"),
    ],
    "unparseable-then-global": [
        ("a/p/.apm/instructions/x.instructions.md", "BROKEN"),
        ("b/p/.apm/instructions/x.instructions.md", None),
    ],
}


@pytest.mark.parametrize("include_scoped", [False, True])
@pytest.mark.parametrize("world", sorted(_PRESENCE_WORLDS))
def test_instruction_presence_agrees_with_global_discovery(
    tmp_path: Path, world: str, include_scoped: bool
) -> None:
    """#5838 slice 3c: the install hint's cheap check answers as the full discovery would."""
    for rel, apply_to in _PRESENCE_WORLDS[world]:
        if apply_to == "BROKEN":
            path = tmp_path / "apm_modules" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("---\n: [unclosed\n---\nBody\n", encoding="utf-8")
        else:
            _instruction(tmp_path, rel, apply_to)
    clear_discovery_cache()
    found = discover_global_instructions(tmp_path, include_scoped=include_scoped)
    expected = (bool(found), any(not instruction.apply_to for instruction in found))
    assert global_instruction_presence(tmp_path, include_scoped=include_scoped) == expected
