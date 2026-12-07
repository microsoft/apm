"""The #5838 world: local Claude-style plugins with non-ASCII Markdown.

23 plugins (``.claude-plugin/plugin.json`` plus ``skills/<name>/SKILL.md`` and
``references/*.md``), deterministic: 9 to pre-install (27 skills) and 14 new
(39 skills, 166 files, the shape the issue measured). The prose carries
em-dashes, arrows and curly quotes, so every Markdown file is non-ASCII.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

PROSE = (
    "The agent reads the spec \u2014 then writes code \u2192 tests. "
    "Don\u2019t skip \u201cvalidation\u201d steps; prefer small diffs. "
)
NEW_SKILLS = 39
NEW_FILES = 166


@dataclass(frozen=True)
class PluginWorld:
    pre: tuple[Path, ...]
    new: tuple[Path, ...]


def _plugin(root: Path, name: str, refs_per_skill: list[int], rng: random.Random) -> int:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0", "description": f"{name} \u2014 plugin"}),
        encoding="utf-8",
    )
    files = 1
    for index, refs in enumerate(refs_per_skill):
        skill = root / "skills" / f"{name}-s{index}"
        (skill / "references").mkdir(parents=True)
        body = PROSE * rng.randint(20, 60)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}-s{index}\ndescription: Skill {index} of {name} \u2014 "
            f"does things\n---\n# {name}\n\n{body}\n",
            encoding="utf-8",
        )
        files += 1
        for ref in range(refs):
            (skill / "references" / f"ref{ref}.md").write_text(
                f"# Ref {ref}\n\n" + PROSE * rng.randint(30, 120), encoding="utf-8"
            )
            files += 1
    return files


def build_plugin_world(base: Path) -> PluginWorld:
    """Write the 9 pre-installed and 14 new plugins under *base*."""
    rng = random.Random(5838)  # noqa: S311 - a deterministic fixture, not a secret
    skills = [3] * 11 + [2] * 3
    slots = [(i, j) for i, n in enumerate(skills) for j in range(n)]
    refs = [[0] * n for n in skills]
    for k in range(NEW_FILES - len(skills) - NEW_SKILLS):
        i, j = slots[k % len(slots)]
        refs[i][j] += 1
    new = []
    files = 0
    for i in range(len(skills)):
        root = base / "new" / f"np{i:02d}"
        files += _plugin(root, f"np{i:02d}", refs[i], rng)
        new.append(root)
    assert files == NEW_FILES, files
    pre = []
    for i in range(9):
        root = base / "pre" / f"pp{i:02d}"
        _plugin(root, f"pp{i:02d}", [3, 3, 3], rng)
        pre.append(root)
    return PluginWorld(tuple(pre), tuple(new))
