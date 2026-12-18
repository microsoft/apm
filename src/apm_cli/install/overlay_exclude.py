"""The one APM-managed block per worktree in git's exclude file, as text (#6608 T5).

Pure rendering: which lines a worktree's block holds, keyed by its path. Sibling
worktrees' blocks and lines APM did not write keep every byte. A moved checkout's
previous block is re-keyed only by the caller's verified receipt identity (FQ6YE).
:func:`_rendered_exclude` is the one reader: it gathers the block's lines from the
receipt (moved verbatim from ``overlay_state``, its 1000-line cap); that module stays
the exclude file's only writer.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

BLOCK_START = "# >>> APM-managed personal harness files: "
BLOCK_END = "# <<< APM-managed personal harness files: "
_PATTERN_SPECIALS = frozenset("*?[\\")


def exclude_pattern(relative: str) -> str:
    """An exact, anchored gitignore pattern for one repository-relative file.

    A name holding CR or LF has no single-line pattern: it is refused, never split
    (#6608 FK1qS), so publication fails closed and no receipt is written.
    """
    if "\n" in relative or "\r" in relative:
        raise ValueError(f"cannot exclude a file whose name holds a line break: {relative!r}")
    escaped = "".join(f"\\{char}" if char in _PATTERN_SPECIALS else char for char in relative)
    if escaped.endswith(" "):
        escaped = escaped[:-1] + "\\ "
    return "/" + escaped


def block_key(worktree: Path) -> str:
    """*worktree* as printable ASCII, collision-free: other characters and ``\\`` escape.

    An ASCII path keeps its key, so an existing block is still found.
    """
    return "".join(
        char
        if " " <= char <= "~" and char != "\\"
        else (f"\\u{ord(char):04x}" if ord(char) <= 0xFFFF else f"\\U{ord(char):08x}")
        for char in worktree.as_posix()
    )


def _span(stripped: list[str], key: str) -> tuple[int, int] | None:
    """The ``(start, end)`` line indexes of the complete block keyed *key*, else ``None``."""
    start, end = BLOCK_START + key, BLOCK_END + key
    first = next((i for i, line in enumerate(stripped) if line == start), None)
    if first is None:
        return None
    last = next((i for i in range(first, len(stripped)) if stripped[i] == end), None)
    return None if last is None else (first, last)


def render_exclude(
    existing: str,
    worktree: Path,
    files: Iterable[str],
    previous: Iterable[Path] = (),
    keep: Iterable[str] = (),
) -> str:
    """*existing* with this worktree's block set to *files*; every other byte kept.

    *keep* are block patterns that stay as they are (a pre-write cover keeps every line
    the block held until the receipt is published, #6841 review).

    An empty *files* removes the block. *previous* are the worktree paths this same
    checkout's verified receipt was saved under before a move (FQ6YE): their blocks
    are replaced by this one, in place. Sibling worktrees' blocks and lines APM did
    not write are never rewritten.
    """
    key = block_key(worktree)
    lines = existing.splitlines(keepends=True)
    stripped = [line.rstrip("\r\n") for line in lines]
    patterns = sorted({exclude_pattern(path) for path in files} | set(keep))
    block = (
        [f"{BLOCK_START}{key}\n", *(f"{p}\n" for p in patterns), f"{BLOCK_END}{key}\n"]
        if patterns
        else []
    )
    spans = [_span(stripped, key), *(_span(stripped, block_key(old)) for old in previous)]
    spans = sorted({span for span in spans if span is not None})
    if not spans:
        if not block:
            return existing
        prefix = existing if not existing or existing.endswith("\n") else existing + "\n"
        return prefix + "".join(block)
    kept, cursor = [], 0
    for index, (first, last) in enumerate(spans):
        kept += lines[cursor:first] + (block if index == 0 else [])
        cursor = last + 1
    return "".join(kept + lines[cursor:])


def block_keys(existing: str) -> list[str]:
    """The key of every complete APM-managed block in *existing*, in file order."""
    stripped = [line.rstrip("\r\n") for line in existing.splitlines()]
    keys = [line[len(BLOCK_START) :] for line in stripped if line.startswith(BLOCK_START)]
    return [key for key in keys if _span(stripped, key) is not None]


def block_patterns(existing: str, worktree: Path) -> frozenset[str]:
    """The patterns of this worktree's managed block; none for an unterminated one."""
    key = block_key(worktree)
    lines = [line.rstrip("\r\n") for line in existing.splitlines()]
    if BLOCK_START + key not in lines:
        return frozenset()
    rest = lines[lines.index(BLOCK_START + key) + 1 :]
    if BLOCK_END + key not in rest:
        return frozenset()
    return frozenset(rest[: rest.index(BLOCK_END + key)])


_NAMED_BLOCKS: set[str] = set()


def name_unmatched_blocks(
    existing: str, worktree: Path, previous: list[Path], display: str
) -> None:
    """Name, once, each managed block whose checkout is gone and that no verified receipt
    claims (a copy, or a move to another filesystem): kept, never deleted (FQ6YE)."""
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.console import _rich_warning

    mine = {block_key(worktree), *(block_key(old) for old in previous)}
    for key in block_keys(existing):
        if key in mine or "\\" in key or Path(key).exists() or key in _NAMED_BLOCKS:
            continue
        _NAMED_BLOCKS.add(key)
        _rich_warning(
            kept_note(
                f"the personal-file block for {key} in {display}",
                "no checkout is there now and this clone cannot prove it was",
                "Remove that block by hand if that clone is gone.",
            ),
            symbol="warning",
        )


def _rendered_exclude(
    project_root: Path,
    files: Iterable[str],
    located,
    rows: Mapping | None = None,
    keep: Iterable[str] = (),
    state: dict | None = None,
) -> tuple[str, str, list]:
    """The exclude file's text now, its text with this worktree's block set to *files*,
    and the worktree roots this checkout was saved under before a move."""
    from apm_cli.install.overlay_state import (
        _moved_worktrees,
        _owned_by,
        _read_state,
        _receipt_files,
        _root_identity,
    )
    from apm_cli.install.overlay_withhold import exclude_bytes

    exclude, worktree = located
    offset = project_root.resolve().relative_to(worktree).as_posix()
    # Every project in this worktree keeps its own lines in the one block, by
    # identity: another identity at this same folder (a reused inode) keeps its own.
    identity = _root_identity(project_root)
    others = [
        path
        for path, entry in (_receipt_files(project_root, state) if rows is None else rows).items()
        if not _owned_by(entry, identity, offset)
    ]
    # The personal instruction files compile writes (#6672), kept by worktree path.
    from apm_cli.compilation.personal_instructions import PERSONAL_INSTRUCTIONS_KEY

    section = (_read_state(project_root) if state is None else state).get(PERSONAL_INSTRUCTIONS_KEY)
    recorded = section.get("files") if isinstance(section, dict) else None
    instructions = set(recorded) if isinstance(recorded, dict) else set()
    if rows is None:  # a pre-write cover: orphans stay excluded too (#6841 :280)
        from apm_cli.install.overlay_rehome import orphan_paths

        others += orphan_paths(project_root, identity, offset, state)
    rooted = sorted(
        {*others, *instructions, *(path if offset == "." else f"{offset}/{path}" for path in files)}
    )
    try:  # no newline translation, no decode loss: foreign bytes keep every byte (FERjR)
        data = exclude_bytes(exclude)  # a linked info folder or file is refused (FN7M0)
        existing = data.decode("utf-8", errors="surrogateescape")
    except FileNotFoundError:
        existing = ""
    previous = _moved_worktrees(project_root, identity, worktree, state)
    return existing, render_exclude(existing, worktree, rooted, previous, keep), previous


def remove_block_lines(
    existing: str, worktree: Path, patterns: Iterable[str], *, drop_empty: bool
) -> str:
    """*existing* without *patterns* in this worktree's block; every other byte kept. An
    emptied block goes too when *drop_empty* (the command that created it is undone)."""
    gone = set(patterns)
    lines = existing.splitlines(keepends=True)
    stripped = [line.rstrip("\r\n") for line in lines]
    span = _span(stripped, block_key(worktree))
    if span is None or not gone:
        return existing
    first, last = span
    inner = [lines[i] for i in range(first + 1, last) if stripped[i] not in gone]
    if not inner and drop_empty:
        return "".join(lines[:first] + lines[last + 1 :])
    return "".join(lines[: first + 1] + inner + lines[last:])


def arm_cover_undo(project_root: Path, state: dict) -> bool:
    """Before a command's first pre-write cover (Law C), note what this worktree's block
    holds and arm its undo: when the command fails, once the deploy journal restored the
    personal files, drop only the lines this command added, and only for a file that is
    gone (S-H2-3). Lines another worktree, the user or an earlier run wrote stay byte for
    byte. Returns whether an undo is armed. cost: one exclude read per command."""
    from apm_cli.install.deploy_undo import after_undo
    from apm_cli.install.overlay_withhold import exclude_bytes
    from apm_cli.integration import write_seam

    exclude, worktree = state["located"]
    try:
        existing = exclude_bytes(exclude).decode("utf-8", errors="surrogateescape")
    except FileNotFoundError:
        existing = None
    folder_existed = exclude.parent.is_dir()
    prior = block_patterns(existing or "", worktree)
    had_block = block_key(worktree) in block_keys(existing or "")
    offset = project_root.resolve().relative_to(worktree).as_posix()

    def undo() -> None:
        import os

        gone = {
            exclude_pattern(key if offset == "." else f"{offset}/{key}")
            for key in state["paths"]
            if not os.path.lexists(project_root / key)
        } - prior
        try:
            now = exclude_bytes(exclude).decode("utf-8", errors="surrogateescape")
            updated = remove_block_lines(now, worktree, gone, drop_empty=not had_block)
            if updated == now:
                return
            if existing is None and not updated:
                exclude.unlink()
                if not folder_existed:  # the folder this command created goes too
                    exclude.parent.rmdir()
            else:
                write_seam.atomic_write_text(
                    exclude, updated, normalize_line_endings=False, errors="surrogateescape"
                )
        except (OSError, ValueError):
            return  # only over-exclusion: the next publish settles the block

    return after_undo(undo)
