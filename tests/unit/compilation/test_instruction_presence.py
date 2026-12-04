"""The install hint's cheap instruction check answers as the full discovery would (#5838)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.compilation.user_root_context import (
    discover_global_instructions,
    global_instruction_presence,
    package_instruction_list,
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
    "stray-scoped-before-package-global": [
        ("o/x.instructions.md", "**/*.py"),
        ("o/p/.apm/instructions/x.instructions.md", None),
    ],
    "skip-dir-owner": [("build/p/.apm/instructions/g.instructions.md", None)],
    "nested-repo-package": [
        ("o/p/.apm/instructions/g.instructions.md", None),
        ("o/p/.git/HEAD", None),
    ],
    "linked-instruction-dir": [("o/p/.apm/instructions", "LINK")],
    "node-modules-under-package": [
        ("o/p/.apm/instructions/s.instructions.md", "**/*.py"),
        ("o/p/node_modules/q/.apm/instructions/g.instructions.md", None),
    ],
    "node-modules-owner": [("node_modules/q/.apm/instructions/g.instructions.md", None)],
    "unparseable-then-global": [
        ("a/p/.apm/instructions/x.instructions.md", "BROKEN"),
        ("b/p/.apm/instructions/x.instructions.md", None),
    ],
}


def _write_world(tmp_path: Path, world: str) -> list[Path]:
    """Write *world* under tmp_path/apm_modules; return the package roots (owner/name dirs)."""
    roots: list[Path] = []
    for rel, apply_to in _PRESENCE_WORLDS[world]:
        path = tmp_path / "apm_modules" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith("/.git/HEAD"):
            path.write_text("ref\n", encoding="utf-8")
        elif apply_to == "LINK":
            if os.name == "nt":
                pytest.skip("POSIX directory symlinks")
            outside = tmp_path / "outside"
            (outside / "g.instructions.md").parent.mkdir(parents=True, exist_ok=True)
            (outside / "g.instructions.md").write_text(
                "---\ndescription: d\n---\nBody\n", encoding="utf-8"
            )
            path.symlink_to(outside, target_is_directory=True)
        elif apply_to == "BROKEN":
            path.write_text("---\n: [unclosed\n---\nBody\n", encoding="utf-8")
        else:
            _instruction(tmp_path, rel, apply_to)
        parts = Path(rel).parts
        if len(parts) > 2:
            root = tmp_path / "apm_modules" / parts[0] / parts[1]
            if root not in roots:
                roots.append(root)
    return roots


@pytest.mark.parametrize("records", ["walk", "all", "first-missing"])
@pytest.mark.parametrize("include_scoped", [False, True])
@pytest.mark.parametrize("world", sorted(_PRESENCE_WORLDS))
def test_instruction_presence_agrees_with_global_discovery(
    tmp_path: Path, world: str, include_scoped: bool, records: str, monkeypatch
) -> None:
    """#5838 slices 3c/3d: the install hint's check answers as the full discovery would,
    walking, from per-package records, or with a record missing."""
    roots = _write_world(tmp_path, world)
    clear_discovery_cache()
    found = discover_global_instructions(tmp_path, include_scoped=include_scoped)
    expected = (bool(found), any(not instruction.apply_to for instruction in found))
    lists = {str(root): package_instruction_list(root) for root in roots}
    if records == "first-missing" and roots:
        lists.pop(str(roots[0]))
    lookup = None if records == "walk" else lists.get
    listed: list[str] = []
    real_scandir = os.scandir

    def scandir(path):
        listed.append(os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert (
        global_instruction_presence(tmp_path, include_scoped=include_scoped, package_lists=lookup)
        == expected
    )
    entered = [p for p in listed if set(Path(p).parts) & {"node_modules", ".git", "outside"}]
    assert entered == []  # discovery never enters these; neither does the hint


@pytest.mark.parametrize("records", ["walk", "all"])
def test_the_install_staging_tree_never_triggers_the_hint(tmp_path: Path, records: str) -> None:
    """#5838 slice 3d: a global instruction only in the live install staging tree is scratch,
    not installed content; the same tree below an owner level is still read."""
    from apm_cli.utils.staging_guard import STAGING_DIR_NAME

    staged = f"{STAGING_DIR_NAME}/run/backups/o/p/.apm/instructions/g.instructions.md"
    _instruction(tmp_path, staged, None)
    _instruction(tmp_path, "o/p/.apm/instructions/s.instructions.md", "**/*.py")
    root = tmp_path / "apm_modules" / "o" / "p"
    lookup = None if records == "walk" else {str(root): package_instruction_list(root)}.get
    assert global_instruction_presence(tmp_path, package_lists=lookup) == (False, False)
    assert global_instruction_presence(tmp_path, include_scoped=True, package_lists=lookup) == (
        True,
        False,
    )

    _instruction(tmp_path, f"o/{STAGING_DIR_NAME}/g.instructions.md", None)
    assert global_instruction_presence(tmp_path, package_lists=lookup) == (True, True)
