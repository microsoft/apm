"""Tier R replicas of the #5955 harness auto-detection corpus.

The manifest (tests/fixtures/autodetect_corpus/corpus.yml) names, per project
class, the project tree, the HOME tree, the environment and QL's expected
targets. :func:`materialize` writes one class into a project root and a HOME;
:func:`release` restores the permissions a class removed, so a test can clean up.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

import yaml

CORPUS = Path(__file__).resolve().parents[2] / "fixtures" / "autodetect_corpus" / "corpus.yml"


@dataclass(frozen=True)
class Expected:
    tier: str
    targets: tuple[str, ...]
    writes: bool = True
    pending_record: bool = False
    error: str | None = None
    names: tuple[str, ...] = ()
    # Developer axis (#5955 record): the team set and this developer's own harnesses.
    team: tuple[str, ...] | None = None
    personal: tuple[str, ...] | None = None


@dataclass(frozen=True)
class CorpusClass:
    id: str
    name: str
    project: tuple[str, ...]
    home: tuple[str, ...]
    expected: Expected
    content: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    unreadable: tuple[str, ...] = ()
    modelled_on: dict[str, object] | None = None
    note: str = ""
    retired: str = ""


def _optional(expected: dict, key: str) -> tuple[str, ...] | None:
    return None if key not in expected else tuple(expected[key])


def load_corpus(path: Path = CORPUS) -> tuple[CorpusClass, ...]:
    """Every class of the manifest, in manifest order."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    classes = []
    for row in data["classes"]:
        expected = row["expected"]
        classes.append(
            CorpusClass(
                id=row["id"],
                name=row["name"],
                project=tuple(row["project"]),
                home=tuple(row["home"]),
                expected=Expected(
                    tier=expected["tier"],
                    targets=tuple(expected["targets"]),
                    writes=expected.get("writes", True),
                    pending_record=expected.get("pending_record", False),
                    error=expected.get("error"),
                    names=tuple(expected.get("names") or ()),
                    team=_optional(expected, "team"),
                    personal=_optional(expected, "personal"),
                ),
                content=dict(row.get("content") or {}),
                env={k: str(v) for k, v in (row.get("env") or {}).items()},
                unreadable=tuple(row.get("unreadable") or ()),
                modelled_on=row.get("modelled_on"),
                note=row.get("note", ""),
                retired=row.get("retired", ""),
            )
        )
    return tuple(classes)


_DEFAULTS = {
    ".json": "{}\n",
    ".toml": "# fixture\n",
    ".mdc": "---\ndescription: fixture rule\n---\n\nPrefer small functions.\n",
    ".yml": "name: fixture\n",
    ".yaml": "name: fixture\n",
}


def default_content(rel: str) -> str:
    """Small, realistic bytes for a fixture file the manifest does not spell out."""
    name = rel.rsplit("/", 1)[-1]
    if name == "SKILL.md":
        return "---\nname: review\ndescription: fixture skill\n---\n\nReview the change.\n"
    if name == "CODEOWNERS":
        return "* @octo/fixture\n"
    if rel.startswith(".github/workflows/"):
        return "name: ci\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps: []\n"
    if name.endswith(".md"):
        return f"# {name[:-3]}\n\nFixture text.\n"
    return _DEFAULTS.get(Path(name).suffix, "fixture\n")


def _write_tree(root: Path, entries: tuple[str, ...], content: dict[str, str]) -> None:
    for rel in entries:
        target = root.joinpath(*rel.rstrip("/").split("/"))
        if rel.endswith("/"):
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.get(rel, default_content(rel)), encoding="utf-8", newline="\n")


def materialize(entry: CorpusClass, project: Path, home: Path) -> None:
    """Write *entry*'s project tree under *project* and its HOME tree under *home*."""
    project.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    _write_tree(project, entry.project, entry.content)
    _write_tree(home, entry.home, entry.content)
    if os.name != "nt":
        for rel in entry.unreadable:
            home.joinpath(*rel.rstrip("/").split("/")).chmod(0)


def release(entry: CorpusClass, home: Path) -> None:
    """Give back the permissions :func:`materialize` removed."""
    for rel in entry.unreadable:
        path = home.joinpath(*rel.rstrip("/").split("/"))
        if path.exists():
            path.chmod(stat.S_IRWXU)
