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


def _cannot_name_hooks(path: Path) -> bool | None:
    """True when no YAML reader can find a ``hooks`` key in *path*; None to fail closed.

    A YAML key spells ``hooks`` literally or through an escape, so a strict
    UTF-8 file with neither the word (in any case) nor a backslash declares
    none, whatever its frontmatter looks like. False means the full parse
    decides.

    cost: one read and one strict decode of the file, and no YAML parse for a
    file without either marker: measured 22 us per 3 KB ``SKILL.md`` (read
    included) against 159 us for the frontmatter read and parse it replaces.
    """
    from ..utils.path_security import read_regular_file

    try:
        data = read_regular_file(path)
    except OSError:
        return None
    if data.startswith(_WIDE_BOMS) or b"\x00" in data:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return "hooks" not in text.casefold() and "\\" not in text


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
    verdict = _cannot_name_hooks(path)
    if verdict is None:
        return True
    if verdict:
        return False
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


SKILL_FILE = "SKILL.md"


def _skill_dirs(root: Path) -> list[Path]:
    """Every skill folder a deploy route can read from *root*, deduped by realpath.

    The root skill, APM's ``skills/<name>`` and ``.apm/skills/<name>`` layout, a
    normalized plugin's receipt sources and a walked skill bundle's skills.
    """
    import os

    from ..deps.plugin_parser import deployable_skill_dirs, normalized_plugin_skill_sources
    from ..integration.skill_discovery import package_skills, walks_package

    candidates: list[Path] = [root]
    for skills_root in (root / "skills", root / ".apm" / "skills"):
        if skills_root.is_dir() and not skills_root.is_symlink():
            candidates.extend(sorted(child for child in skills_root.iterdir() if child.is_dir()))
    candidates.extend(deployable_skill_dirs(root).values())
    candidates.extend(normalized_plugin_skill_sources(root)[0].values())
    if walks_package(root):
        candidates.extend(root / skill.subpath for skill in package_skills(root).resolve(None))
    found: dict[str, Path] = {}
    for directory in candidates:
        found.setdefault(os.path.realpath(directory), directory)
    return list(found.values())


def hooked_skill_files(package_path: Path) -> list[Path]:
    """Each ``SKILL.md`` a package can deploy whose frontmatter declares hooks.

    These are ``hooks`` items of the package, pinned and approved like its hook
    files. A linked ``SKILL.md`` is never deployed, so it is never an item.

    cost: one ``is_file`` per skill folder plus the :func:`markdown_declares_hooks`
    scan of each ``SKILL.md``.
    """
    root = Path(package_path).resolve()
    files = []
    for directory in _skill_dirs(root):
        skill = directory / SKILL_FILE
        if skill.is_file() and not skill.is_symlink() and markdown_declares_hooks(skill):
            files.append(skill)
    return sorted(files)
