"""The harness user-root owner: the variables, their defaults and the selected root.

Only :func:`configured_user_root` reads the user-root variables; the helpers below
turn a value it read into a root. This is a leaf module (no target registry
import), so a verified-state record hit can ask for Claude's root cheaply (#6824);
``integration/targets.py`` re-exports every name.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# OpenCode's docs name only ~/.config/opencode; its global root is
# XDG_CONFIG_HOME || ~/.config, plus "opencode" (checked 2026-12-07).
OPENCODE_ROOTS_EVIDENCE = (
    "https://github.com/anomalyco/opencode/blob/"
    "4c358e75ce793f984bab56e81d5b51cda817f6fd/packages/util/src/global-roots.ts"
)


@dataclass(frozen=True)
class UserRootVariable:
    """Environment variable that selects a harness's user-scope home directory."""

    env_var: str
    default_dir: str
    """Home-relative default root used when the variable is unset or blank."""

    tool_label: str
    evidence_url: str
    """Official documentation of the variable."""

    verbatim: bool = False
    """Use a nonblank value untrimmed, as the harness's own resolver does."""

    xdg_subdir: str = ""
    """For an XDG base variable, the root is ``<value>/<xdg_subdir>`` (``xdg_user_root``)."""


_PI_DOCS = (
    "https://github.com/earendil-works/pi/blob/faac585884ae2c013a6b1400f3e9e77f10b34bac/"
    "packages/coding-agent/docs/"
)

USER_ROOT_VARIABLES: dict[str, UserRootVariable] = {
    "claude": UserRootVariable(
        env_var="CLAUDE_CONFIG_DIR",
        default_dir=".claude",
        tool_label="Claude Code",
        evidence_url="https://code.claude.com/docs/en/env-vars",
    ),
    "hermes": UserRootVariable(
        env_var="HERMES_HOME",
        default_dir=".hermes",
        tool_label="Hermes Agent",
        evidence_url="https://hermes-agent.nousresearch.com/docs/reference/environment-variables",
    ),
    "codex": UserRootVariable(
        env_var="CODEX_HOME",
        default_dir=".codex",
        tool_label="Codex CLI",
        evidence_url="https://developers.openai.com/codex/config-advanced",
        verbatim=True,
    ),
    "pi": UserRootVariable(
        env_var="PI_CODING_AGENT_DIR",
        default_dir=".pi/agent",
        tool_label="Pi coding agent",
        evidence_url=_PI_DOCS + "configuration.md",
        verbatim=True,  # getAgentDir() does not trim (Pi 1.6.0 config.ts)
    ),
    "opencode": UserRootVariable(
        env_var="XDG_CONFIG_HOME",
        default_dir=".config/opencode",
        tool_label="OpenCode",
        evidence_url=OPENCODE_ROOTS_EVIDENCE,
        xdg_subdir="opencode",
    ),
    "copilot": UserRootVariable(
        env_var="COPILOT_HOME",
        default_dir=".copilot",
        tool_label="GitHub Copilot CLI",
        evidence_url=(
            "https://docs.github.com/en/copilot/reference/copilot-cli-reference/"
            "cli-config-dir-reference"
        ),
    ),
}
"""Canonical owner of harness user-root variables (``harness-user-root-resolution``).

Each value of a variable is a separate profile of the same runtime, and all
of them share one user lockfile. Read these variables only through
:func:`configured_user_root` and :func:`resolve_user_root`.
"""

USER_ROOT_ENV_VARS: dict[str, str] = {
    name: variable.env_var for name, variable in USER_ROOT_VARIABLES.items()
}
"""Targets whose user-scope root an environment variable selects, by variable name."""


def _default_user_dir(target: str) -> str:
    """Return *target*'s home-relative default user root.

    Targets without a user-root variable (OpenClaw's ``.openclaw``) use
    their profile's documented ``user_root_dir``.
    """
    variable = USER_ROOT_VARIABLES.get(target)
    if variable is not None:
        return variable.default_dir
    from apm_cli.integration.targets import KNOWN_TARGETS  # only targets without a variable

    root_dir = KNOWN_TARGETS[target].user_root_dir
    if root_dir is None:
        raise KeyError(f"target '{target}' has no static user root")
    return root_dir


def configured_user_root(target: str) -> Path | None:
    """Return the absolute root *target*'s user-root variable selects, or ``None``.

    An unset or blank variable, or a target without a variable, returns
    ``None`` (the harness default applies).
    ``~`` is expanded; the path is not resolved, so callers can reject a
    symlinked location before normalizing. A relative value raises
    :class:`PathTraversalError` instead of resolving against the working
    directory, for every variable.
    """
    variable = USER_ROOT_VARIABLES.get(target)
    if variable is None:
        return None
    raw = os.environ.get(variable.env_var, "")
    if not raw.strip():
        return None
    if variable.xdg_subdir:
        return xdg_user_root(raw, variable.xdg_subdir, variable.default_dir)
    expanded = Path(raw if variable.verbatim else raw.strip()).expanduser()
    if not expanded.is_absolute():
        from apm_cli.utils.path_security import PathTraversalError

        raise PathTraversalError(
            f"{variable.env_var} is set to a non-absolute path; cannot locate the "
            f"{variable.tool_label} configuration directory. {variable.env_var} must be "
            f"an absolute path; set one or unset it to use ~/{variable.default_dir}."
        )
    return expanded


def resolve_user_root(target: str) -> Path:
    """Return *target*'s user-scope home: the configured root, else ``~/<default>``."""
    configured = configured_user_root(target)
    if configured is not None:
        return configured
    return Path.home() / _default_user_dir(target)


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


# The harness pairs v1.0.0 refused when their user roots name one folder outside HOME.
_REFUSED_SHARED_PAIRS = frozenset({frozenset({"claude", "copilot"})})


def refuse_shared_root_outside_home(target_names) -> None:
    """Refuse Claude and Copilot when their configured user roots are one folder outside HOME.

    v1.0.0 never installed there, and the two harnesses writing one foreign folder
    disagree on what each owns in it (#7543). Called once by user-scope target
    resolution, before any write. A single root outside HOME, a folder shared inside
    HOME, and any other pair of harnesses keep their behaviour.
    Cost: one resolve per configured root and one identity compare per pair.
    """
    from apm_cli.utils.path_security import PathTraversalError

    home = Path.home().resolve(strict=False)
    outside: list[tuple[str, Path]] = []
    for name in dict.fromkeys(target_names):
        configured = configured_user_root(name)
        if configured is None:
            continue
        root = resolve_configured_root(configured)
        if root.is_relative_to(home):
            continue
        for other, seen in outside:
            if frozenset({other, name}) not in _REFUSED_SHARED_PAIRS:
                continue
            if root == seen or _same_entry(root, seen):
                first = USER_ROOT_VARIABLES[other].env_var
                second = USER_ROOT_VARIABLES[name].env_var
                raise PathTraversalError(
                    f"{first} and {second} both point at {root}, a folder outside your "
                    "home folder; two harnesses cannot share one user root there. Point "
                    f"{first} and {second} at different folders, or keep them inside "
                    "your home folder, then run the same command again."
                )
        outside.append((name, root))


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
