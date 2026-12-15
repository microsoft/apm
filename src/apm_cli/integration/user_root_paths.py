"""Path helpers for the harness user-root owner (``integration/targets.py``).

Only :func:`apm_cli.integration.targets.configured_user_root` reads the
user-root variables; these helpers turn a value it read into a root.
"""

from __future__ import annotations

import os
from pathlib import Path

# OpenCode's docs name only ~/.config/opencode; its global root is
# XDG_CONFIG_HOME || ~/.config, plus "opencode" (checked 2026-12-07).
OPENCODE_ROOTS_EVIDENCE = (
    "https://github.com/anomalyco/opencode/blob/"
    "4c358e75ce793f984bab56e81d5b51cda817f6fd/packages/util/src/global-roots.ts"
)


def xdg_user_root(raw: str, subdir: str, default_dir: str) -> Path | None:
    """Return ``<raw>/<subdir>`` for an XDG base value, or ``None`` for the default.

    Per the XDG Base Directory spec a relative value is ignored (the default
    applies), and the value is used as written (no ``~`` expansion). A value
    naming the default root ``~/<default_dir>`` is the default root, so it
    keeps the default root's link policy (a foreign ``~/.config`` link is
    refused). Neither comparison resolves, which would follow that very link.
    The answer is memoized per command invocation, so HOME is read once.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    base = Path(raw)
    if not base.is_absolute():
        return None
    memo = invocation_memo("xdg-user-root")
    key = (raw, subdir, default_dir)
    if memo is not None and key in memo:
        return memo[key]
    # OpenCode joins with path.join, which drops ".." lexically before any link is followed.
    root: Path | None = Path(os.path.normpath(base / subdir))
    default = Path.home() / default_dir
    if os.path.normpath(root) == os.path.normpath(default) or _same_entry(base, default.parent):
        root = None
    if memo is not None:
        memo[key] = root
    return root


def _same_entry(first: Path, second: Path) -> bool:
    """Whether two spellings name one directory entry (a case or ancestor alias).

    ``lstat`` follows every component but the last, so a link at either path
    is compared as the link itself, never as its target.
    """
    try:
        a, b = os.lstat(first), os.lstat(second)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def resolve_configured_root(configured: Path) -> Path:
    """*configured* resolved; a link cycle there is refused, named once (#5648)."""
    import errno

    try:
        return configured.resolve(strict=False)
    except (RuntimeError, OSError) as exc:  # only a loop is named as one; EACCES & co surface
        if isinstance(exc, OSError) and exc.errno != errno.ELOOP:
            raise
        from apm_cli.utils.path_security import SymlinkedDeployError

        home = Path.home()
        if configured.is_relative_to(home):
            raise SymlinkedDeployError(configured.relative_to(home).as_posix(), home) from None
        raise SymlinkedDeployError(configured.as_posix(), Path(configured.anchor)) from None


_MOVED_ROOT_LISTED = 5


def moved_user_root_lines(paths: list[str]) -> list[str]:
    """The refusal lines for recorded files left under an earlier XDG user root.

    A harness whose user root is ``$XDG_CONFIG_HOME/<subdir>`` records absolute
    paths. When the variable changed after install, those files sit under a root
    APM no longer manages, and no command repairs that yet (named limit, #5928).
    Returns no lines when no recorded path is under such an earlier root.
    """
    from apm_cli.integration.targets import USER_ROOT_VARIABLES, resolve_user_root
    from apm_cli.utils.diagnostics import printable_ascii_text

    lines: list[str] = []
    for target, variable in USER_ROOT_VARIABLES.items():
        if not variable.xdg_subdir:
            continue
        current = resolve_user_root(target)
        moved: dict[Path, list[str]] = {}
        for raw in paths:
            path = Path(raw)
            # The outermost ancestor named like the root: a deeper one is package content.
            roots = [p for p in path.parents if p.name == variable.xdg_subdir]
            if not path.is_absolute() or not roots or path.is_relative_to(current):
                continue
            moved.setdefault(roots[-1], []).append(raw)
        for recorded, files in sorted(moved.items()):
            lines.append(
                f"Files deployed under {printable_ascii_text(recorded.as_posix())} are no "
                f"longer managed: {variable.env_var} now selects "
                f"{printable_ascii_text(current.as_posix())} for {variable.tool_label}. "
                "APM cannot repair this automatically yet and leaves them in place; "
                "remove them manually if no longer needed."
            )
            lines += [f"  - {printable_ascii_text(f)}" for f in files[:_MOVED_ROOT_LISTED]]
            if len(files) > _MOVED_ROOT_LISTED:
                lines.append(f"  ... and {len(files) - _MOVED_ROOT_LISTED} more")
    return lines
