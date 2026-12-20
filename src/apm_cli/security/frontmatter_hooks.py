"""The one owner of "this Markdown file's frontmatter declares hooks".

A harness that loads a Markdown primitive (a skill's ``SKILL.md``, a packed
command) registers the ``hooks`` its frontmatter declares, so such a file is an
executable. Every route that gates one asks :func:`markdown_declares_hooks`.
"""

from __future__ import annotations

import codecs
from pathlib import Path

# A wide encoding a UTF-8 scan cannot read: the file fails closed.
_WIDE_BOMS = (
    codecs.BOM_UTF32_LE,
    codecs.BOM_UTF32_BE,
    codecs.BOM_UTF16_LE,
    codecs.BOM_UTF16_BE,
)


def text_may_declare_hooks(text: str) -> bool:
    """Whether a YAML reader could find a ``hooks`` key (in any case) in decoded *text*.

    A YAML key spells ``hooks`` literally or through an escape (a quoted key, a
    merge key's anchor and a flow mapping all spell it in the text), so text with
    neither the word in any case nor a backslash declares none. The one prefilter
    every frontmatter-hooks judgement runs before a YAML parse.
    """
    return "hooks" in text.casefold() or "\\" in text


def _scan(data: bytes) -> bool | None:
    """False when no YAML reader can find a ``hooks`` key in *data*; None to fail closed.

    A YAML key spells ``hooks`` literally or through an escape, so a strict
    UTF-8 file with neither the word (in any case) nor a backslash declares
    none, whatever its frontmatter looks like. True means the parse decides.

    cost: one strict decode, and no YAML parse for a file without either
    marker: measured 22 us per 3 KB ``SKILL.md`` (read included) against
    159 us for the frontmatter read and parse it replaces.
    """
    if data.startswith(_WIDE_BOMS) or b"\x00" in data:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text_may_declare_hooks(text)


def _parsed_declares_hooks(path: Path, unreadable: bool) -> bool:
    """Today's fail-closed frontmatter parse, for a file the scan cannot clear."""
    import yaml

    from ..utils.yaml_io import loads_frontmatter, read_frontmatter_block

    try:
        text = read_frontmatter_block(path)
    except (OSError, UnicodeError):
        return True
    try:
        metadata = loads_frontmatter(text).metadata
    except (ValueError, yaml.YAMLError):
        return unreadable
    # A key spelled in another case is read as hooks too: a harness may fold it.
    return not isinstance(metadata, dict) or any(
        isinstance(key, str) and key.casefold() == "hooks" for key in metadata
    )


def _judge(path: Path, data: bytes, unreadable: bool) -> bool:
    marked = _scan(data)
    if marked is None:
        return True
    return marked and _parsed_declares_hooks(path, unreadable)


def markdown_declares_hooks(path: Path, *, unreadable: bool = True) -> bool:
    """Whether a file's frontmatter declares ``hooks``.

    Every file is checked, whatever its suffix: a primitive may deploy as
    Markdown from another name. A file that cannot be read, is not strict
    UTF-8, carries a UTF-16/32 byte order mark or a NUL byte counts as
    declaring hooks. A file with neither ``hooks`` (in any case) nor a
    backslash declares none. Otherwise the frontmatter is parsed: a ``hooks``
    key in any case declares hooks, a block that is not a mapping or cannot be
    read declares hooks, and a block that is not valid YAML returns
    *unreadable* (a converter that judges YAML itself passes ``False``).
    """
    from ..utils.path_security import read_regular_file

    try:
        data = read_regular_file(path)
    except OSError:
        return True
    return _judge(path, data, unreadable)


SKILL_FILE = "SKILL.md"
_SKILL_VERDICTS = "frontmatter-hooks-skill-verdicts"


def skill_declares_hooks(skill_file: Path) -> bool | None:
    """Whether a skill's ``SKILL.md`` declares hooks; None when no such file deploys.

    An absent ``SKILL.md``, a link or anything not a regular file is never
    deployed, so it is no hooks item. One read per file per command: the
    inventory and the deploy plan share the verdict.
    """
    import errno

    from ..core.invocation_memo import invocation_memo
    from ..utils.path_security import NotRegularFileError, read_regular_file

    memo = invocation_memo(_SKILL_VERDICTS)
    key = str(skill_file)
    if memo is not None and key in memo:
        return memo[key]
    try:
        data = read_regular_file(skill_file)
    except (FileNotFoundError, NotADirectoryError, NotRegularFileError):
        verdict = None
    except OSError as exc:
        verdict = None if exc.errno == errno.ELOOP else True
    else:
        verdict = _judge(skill_file, data, True)
    if memo is not None:
        memo[key] = verdict
    return verdict


def hooked_skill_folder(bundle_root: Path, rel_path: str) -> str | None:
    """The hooked skill folder holding *rel_path*, if any: the nearest folder above it
    whose ``SKILL.md`` declares hooks.

    A hooked skill waits for approval as one unit: its hooks run its own files, so
    every file under its folder waits with it, a nested skill's files included. That
    folder holds every member the approval pin binds (``trust_fingerprint.
    _skill_members`` walks it whole). The bundle root is no skill folder.
    """
    parts = rel_path.split("/")[:-1]
    while parts:
        folder = "/".join(parts)
        if skill_declares_hooks(bundle_root / folder / SKILL_FILE):
            return folder
        parts.pop()
    return None


def _child_dirs(root: Path) -> list[Path]:
    """The real (not linked) folders directly under *root*; none when it is absent."""
    import os

    try:
        with os.scandir(root) as entries:
            return sorted(Path(e.path) for e in entries if e.is_dir(follow_symlinks=False))
    except OSError:
        return []


def _skill_dirs(root: Path) -> list[Path]:
    """Every skill folder a deploy route can read from *root*, without duplicates.

    The root skill, APM's ``skills/<name>`` and ``.apm/skills/<name>`` layout, a
    normalized plugin's receipt sources and a walked skill bundle's skills.
    """
    from ..deps.plugin_parser import normalized_plugin_skill_sources, receipt_skill_children
    from ..integration.skill_discovery import package_skills, walks_package

    candidates: list[Path] = [root]
    candidates.extend(_child_dirs(root / "skills"))
    candidates.extend(_child_dirs(root / ".apm" / "skills"))
    candidates.extend(receipt_skill_children(root).values())
    candidates.extend(normalized_plugin_skill_sources(root)[0].values())
    if walks_package(root):
        # Every skill a selection can name: the default set, internal ones and
        # each copy a shallower one shadows or conflicts with.
        found = package_skills(root)
        selectable = [
            *found.skills,
            *found.internal,
            *(shadow.copy for shadow in found.shadowed),
            *(skill for group in found.conflicts for skill in group),
        ]
        candidates.extend(root / skill.subpath for skill in selectable)
    return list(dict.fromkeys(candidates))


def hooked_skill_files(package_path: Path) -> list[Path]:
    """Each ``SKILL.md`` a package can deploy whose frontmatter declares hooks.

    These are ``hooks`` items of the package, pinned and approved like its hook
    files. Asked only with the executables gate on.

    cost: one directory listing per skills root, and one read of each
    ``SKILL.md``, shared with the deploy plan for the command.
    """
    from ..utils.path_security import has_symlink_component

    root = Path(package_path).resolve()
    # A skill reached through a linked folder never deploys (the source plan's check).
    return sorted(
        skill
        for skill in (directory / SKILL_FILE for directory in _skill_dirs(root))
        if skill_declares_hooks(skill) and not has_symlink_component(root, skill)
    )
