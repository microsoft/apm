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
    Cost: none unless both variables are set; then one resolve per root and one
    identity compare.
    """
    names = set(target_names)
    for pair in _REFUSED_SHARED_PAIRS:
        if not pair <= names:
            continue
        first, second = sorted(pair)
        configured = (configured_user_root(first), configured_user_root(second))
        if configured[0] is None or configured[1] is None:
            continue
        root, other = (resolve_configured_root(path) for path in configured)
        if root != other and not _same_entry(root, other):
            continue
        if root.is_relative_to(Path.home().resolve(strict=False)):
            continue
        from apm_cli.utils.path_security import PathTraversalError

        variables = sorted(USER_ROOT_VARIABLES[name].env_var for name in pair)
        raise PathTraversalError(
            f"{variables[0]} and {variables[1]} both point at {root}, a folder outside your "
            "home folder; two harnesses cannot share one user root there. Point "
            f"{variables[0]} and {variables[1]} at different folders, or keep them inside "
            "your home folder, then run the same command again."
        )


def _shared_pair_configured(user_scope: bool) -> bool:
    """Whether the refusal can apply at all: a user-scope command with both variables set."""
    variables = (
        USER_ROOT_VARIABLES[name].env_var for pair in _REFUSED_SHARED_PAIRS for name in pair
    )
    return user_scope and all(os.environ.get(variable, "").strip() for variable in variables)


def _refuse_names(names) -> None:
    """Exit 1 with the one line when *names* hold a refused pair on one outside folder."""
    import click

    from apm_cli.utils.path_security import PathTraversalError

    try:
        refuse_shared_root_outside_home(names)
    except PathTraversalError as exc:
        raise click.ClickException(str(exc)) from None


def refuse_shared_root_at_entry(
    cli_target,
    manifest_path: Path,
    *,
    user_scope: bool,
    exclude: str | None = None,
    mcp: bool = False,
) -> None:
    """Refuse, at a user-scope install, update or uninstall entry and before any write,
    the shared root :func:`refuse_shared_root_outside_home` names (#7543).

    The selection judged is the command's canonical effective target decision:
    ``--target``, else the targets *manifest_path* declares, else the saved
    ``apm config target`` default, else the harnesses found at user scope. *exclude*
    (an MCP-only install's ``--exclude``) is applied by the canonical runtime exclusion
    first. An MCP-only install (*mcp*) with no selection judges the canonical MCP
    runtime discovery instead. Exits 1 with the one line; a project-scope command is
    never judged.

    Cost: none unless both CLAUDE_CONFIG_DIR and COPILOT_HOME are set.
    """
    if not _shared_pair_configured(user_scope):
        return
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.core.target_detection import resolve_effective_target_decision
    from apm_cli.integration.targets import active_targets_user_scope

    try:
        decision = resolve_effective_target_decision(
            manifest_path.parent,
            explicit_target=cli_target,
            manifest_target=_declared_targets(manifest_path),
            user_scope=True,
            auto_detect=False,
            create_config=False,
        )
    except TargetResolutionError:
        return  # the command's own target checks report it
    if mcp and decision.value is None:
        _refuse_names(_discovered_mcp_targets(exclude))
        return
    names = [p.name for p in active_targets_user_scope(decision.value, create_config=False)]
    if exclude:
        from apm_cli.integration.mcp_user_scope_runtimes import filter_excluded_mcp_runtimes

        names = filter_excluded_mcp_runtimes(names, exclude)
    _refuse_names(names)


def _discovered_mcp_targets(exclude: str | None) -> list[str]:
    """The targets MCP's canonical user-scope runtime discovery selects (#7543)."""
    from apm_cli.core.scope import InstallScope, get_deploy_root
    from apm_cli.integration.mcp_user_scope_runtimes import discover_user_scope_mcp_runtimes
    from apm_cli.integration.targets import RUNTIME_TO_CANONICAL_TARGET

    supported, _skipped = discover_user_scope_mcp_runtimes(
        get_deploy_root(InstallScope.USER), exclude=exclude
    )
    return [RUNTIME_TO_CANONICAL_TARGET.get(name, name) for name in supported]


def refuse_shared_root_for_cleanup(names, *, user_scope: bool) -> None:
    """The same refusal for ``apm uninstall``, judged on the targets its cleanup touches
    (``cleanup_target_names``: recorded, dropped ones included; ``None`` when unknown,
    which judges every target, fail closed), before any write (#7543)."""
    if not _shared_pair_configured(user_scope):
        return
    _refuse_names(names if names is not None else [n for p in _REFUSED_SHARED_PAIRS for n in p])


def refuse_shared_root_for_audit(project_root: Path, *, user_scope: bool) -> None:
    """The same refusal for ``apm audit``, judged on the canonical read-only audit
    target selection (the declared targets, else those the lockfile records, #7543)."""
    if not _shared_pair_configured(user_scope):
        return
    from apm_cli.integration.targets import resolve_audit_targets

    _refuse_names([p.name for p in resolve_audit_targets(project_root, user_scope=True)])


def _declared_targets(manifest_path: Path) -> str | list[str] | None:
    """The targets a user manifest declares; ``None`` when unread or unrestricted."""
    from apm_cli.models.manifest_targets import read_manifest_target_declaration

    try:
        declaration = read_manifest_target_declaration(manifest_path, lenient=True)
        return (declaration.selection or None) if declaration is not None else None
    except Exception:  # the command's own manifest checks report it
        return None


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
