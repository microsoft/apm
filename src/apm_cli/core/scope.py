"""Installation scope resolution for APM packages.

Defines where packages are deployed based on scope:

- **project** (default): Deploy to the current working directory.
  Manifest, lockfile, and modules live at the project root.
- **user**: Deploy to user-level directories (``~/.claude/``, etc.).
  Manifest, lockfile, and modules live under ``$APM_HOME`` (default
  ``~/.apm/``).

User-scope support varies by target -- see ``TargetProfile.user_supported``
in ``apm_cli.integration.targets`` for the canonical registry.

Source-root override
--------------------
``set_source_root_override`` pins the source root (where ``apm.yml``
and local-path packages resolve from) to an explicit directory.  The
``apm install --root`` flow uses this together with ``os.chdir(root)``
so existing call-sites that hardcode ``Path.cwd()`` automatically
resolve to the deploy root, while sources continue to read from the
captured original working directory.

Write helpers (:func:`get_deploy_root`, :func:`get_apm_dir`,
:func:`get_modules_dir`, :func:`get_lockfile_dir`) intentionally do
NOT consult the override -- after ``chdir`` they already point to the
deploy root.  Source helpers (:func:`get_source_root`,
:func:`get_manifest_path`) consult it.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import os
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

USER_APM_DIR = ".apm"
"""Directory under ``$HOME`` for user-scope metadata."""

_IS_USER_SCOPE_ROOT_MEMO = "is-user-scope-root"
"""Invocation memo of :func:`is_user_scope_root` verdicts, per (root, APM_HOME)."""


def _startup_cwd() -> Path | None:
    try:
        return Path(os.getcwd())
    except OSError:
        return None


_STARTUP_CWD = _startup_cwd()
"""Working directory captured at import, used to anchor a relative ``APM_HOME``.

Global commands such as ``apm lock -g`` ``chdir`` into the APM home; anchoring
once keeps every later lookup on the same directory instead of nesting it.
"""


def get_apm_home() -> Path:
    """Return the canonical root for APM-owned user metadata.

    ``APM_HOME`` overrides the default ``~/.apm`` location.  An unset or
    empty value preserves the platform default.  A leading ``~`` is expanded
    and a relative value is anchored to the directory the process started in.
    Target deployment roots are deliberately resolved elsewhere and are not
    affected by this helper.
    """
    configured = os.environ.get("APM_HOME")
    if configured:
        home = Path(configured).expanduser()
        if not home.is_absolute():
            if _STARTUP_CWD is None:
                raise ValueError(
                    f"APM_HOME={configured!r} is relative, but the starting directory is "
                    "unavailable. Set an absolute APM_HOME or start APM from an existing "
                    "directory."
                )
            home = _STARTUP_CWD / home
        return home
    return Path.home() / USER_APM_DIR


def ensure_apm_home() -> Path:
    """Return ``APM_HOME``, creating it as 0700 when it does not exist yet (#5257).

    Only a directory APM creates here is made private to the user; an existing
    ``APM_HOME`` keeps its mode. Missing parents are created with the umask's mode.
    """
    home = get_apm_home()
    if os.path.lexists(home):
        return home
    home.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(home, 0o700)
    except FileExistsError:
        return home  # created concurrently: whoever created it chose its mode
    os.chmod(home, 0o700)  # exact, whatever bits the umask cleared
    return home


# ---------------------------------------------------------------------------
# Enum
# ---------------------------------------------------------------------------


class InstallScope(Enum):
    """Controls where packages are deployed."""

    PROJECT = "project"
    USER = "user"


def is_user_scope(scope: object) -> bool:
    """Return whether *scope* is the canonical user installation scope."""
    return scope is InstallScope.USER


# The scope a running integration renders links for, and its link-path memo (#7410).
_USER_SCOPE_LINKS: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "apm_user_scope_links", default=False
)
_LINK_PATHS: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "apm_link_paths", default=None
)


@contextlib.contextmanager
def links_for_scope(user_scope: bool):
    """Integrate with links rendered for *user_scope*, the install's authoritative scope;
    real paths the link rule resolves are memoized for this integration only."""
    scope_token = _USER_SCOPE_LINKS.set(bool(user_scope))
    paths_token = _LINK_PATHS.set({})
    try:
        yield
    finally:
        _LINK_PATHS.reset(paths_token)
        _USER_SCOPE_LINKS.reset(scope_token)


def links_for_install_scope(integrate):
    """Decorate an integration entry so it renders links for the scope it deploys at:
    its ``scope`` keyword, or a user-scope replay (``native_claude_user_scope``)."""

    @functools.wraps(integrate)
    def integrate_at_scope(*args, **kwargs):
        user_scope = is_user_scope(kwargs.get("scope")) or bool(
            kwargs.get("native_claude_user_scope")
        )
        with links_for_scope(user_scope):
            return integrate(*args, **kwargs)

    return integrate_at_scope


def links_at_user_scope() -> bool:
    """The scope the running integration renders links for (project outside one)."""
    return _USER_SCOPE_LINKS.get()


def link_paths_cache() -> dict[str, Any] | None:
    """The running integration's real-path memo for link text, or None outside one."""
    return _LINK_PATHS.get()


# ---------------------------------------------------------------------------
# Source-root override (managed by the ``--root`` flag handlers)
# ---------------------------------------------------------------------------
#
# Backed by ``contextvars.ContextVar`` rather than a module-global so the
# override is isolated per execution context: nested / sequential CLI
# invocations and test cases never observe each other's pins, and there is
# no cross-test leakage to reset.  ``ContextVar`` is NOT inherited by
# ``ThreadPoolExecutor`` download workers, which is intentional and safe:
# the override is consulted only by the source-read helpers below
# (:func:`get_source_root` / :func:`get_manifest_path`), all of which run
# on the main thread during the resolve phase.  Deploy-side redirection is
# carried by the process-global ``os.chdir`` in ``install_root_redirect``,
# which every thread observes regardless of this ContextVar.


_SOURCE_ROOT_OVERRIDE: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "apm_source_root_override", default=None
)


def set_source_root_override(path: Path | None) -> None:
    """Pin the project-scope source root to *path*.

    Used by ``apm install --root`` (and any command that ``chdir``s
    into a deploy directory) to remember the user's original working
    directory so :func:`get_source_root` and :func:`get_manifest_path`
    keep reading sources from there.

    Pass ``None`` to clear the override.  Command handlers should
    always clear in a ``try/finally`` block so the override never
    leaks across CLI invocations.
    """
    _SOURCE_ROOT_OVERRIDE.set(path.resolve() if path is not None else None)


def get_source_root_override() -> Path | None:
    """Return the active source-root override, or ``None`` when unset."""
    return _SOURCE_ROOT_OVERRIDE.get()


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------


def get_source_root(scope: InstallScope) -> Path:
    """Return the directory used to read project sources.

    Project scope: the active source-root override when set, otherwise
    ``Path.cwd()``.  User scope: ``Path.home()``.

    Sources resolved from this root: ``apm.yml``, ``.apm/`` local
    primitives, and the resolution base for local-path package
    references.
    """
    if scope is InstallScope.USER:
        home = Path.home()
        _record_user_scope_source_root(home)
        return home
    override = _SOURCE_ROOT_OVERRIDE.get()
    if override is not None:
        return override
    return Path.cwd()


_USER_SCOPE_SOURCE_ROOTS = "user-scope-source-roots"


def _record_user_scope_source_root(home: Path) -> None:
    """Remember, for this command, that the user scope reads its sources from *home*."""
    from .invocation_memo import invocation_memo

    roots = invocation_memo(_USER_SCOPE_SOURCE_ROOTS)
    if roots is None:
        return
    lexical = os.path.normcase(os.path.abspath(home))
    if lexical in roots:
        return
    from ..utils.realpath import resolve_path

    try:
        roots[lexical] = os.path.normcase(os.fspath(resolve_path(home)))
    except (OSError, RuntimeError):
        roots[lexical] = None


def is_user_scope_source_root(path: Path) -> bool:
    """Whether *path* is the source root of this command's user scope (HOME at ``-g``).

    The user scope's synthetic local package is rooted at HOME, but only its
    APM source subdirectories (``~/.apm/...``) are content (#830, #6054): HOME's
    own top level never is. A project whose root is HOME is project scope and
    never asks :func:`get_source_root` for the user scope, so its top level
    stays content. The one predicate every local-content scanner asks.
    Compared lexically first, so a resolve error can never re-admit HOME.
    """
    from .invocation_memo import invocation_memo

    roots = invocation_memo(_USER_SCOPE_SOURCE_ROOTS)
    if not roots:
        return False
    if os.path.normcase(os.path.abspath(path)) in roots:
        return True
    from ..utils.realpath import resolve_path

    try:
        resolved = os.path.normcase(os.fspath(resolve_path(path)))
    except (OSError, RuntimeError):
        return False
    return resolved in roots.values()


def get_deploy_root(scope: InstallScope) -> Path:
    """Return the root used to construct deployment paths.

    For project scope this is ``Path.cwd()`` -- callers that want to
    redirect deployment should ``chdir`` into the target directory and
    use :func:`set_source_root_override` to remember the original
    source root.  For user scope this is ``Path.home()``.
    """
    if scope is InstallScope.USER:
        return Path.home()
    return Path.cwd()


def is_user_workspace(workspace_root: Path) -> bool:
    """Whether *workspace_root* is the user metadata workspace (``$APM_HOME``), even at HOME."""
    return workspace_root.resolve() == get_apm_dir(InstallScope.USER).resolve()


def get_workspace_deploy_root(workspace_root: Path) -> Path:
    """Return the live deployment root for an APM metadata workspace."""
    resolved = workspace_root.resolve()
    if resolved == get_apm_dir(InstallScope.USER).resolve():
        return get_deploy_root(InstallScope.USER).resolve()
    return resolved


def get_apm_dir(scope: InstallScope) -> Path:
    """Return the directory that holds APM metadata (lockfile, modules).

    * Project scope: ``<cwd>/`` (the active deploy root)
    * User scope: ``$APM_HOME/`` (default ``~/.apm/``)
    """
    if scope is InstallScope.USER:
        return get_apm_home()
    return Path.cwd()


def manifest_file(directory: Path) -> Path:
    """Return the ``apm.yml`` inside *directory* (a project, package or APM home).

    The single place the manifest file name is joined onto a directory; a
    relative *directory* stays relative (``Path(".")`` yields ``apm.yml``).
    """
    from ..constants import APM_YML_FILENAME

    return Path(directory) / APM_YML_FILENAME


def manifest_root(project_root: Path, *, user_scope: bool) -> Path:
    """Return the directory whose ``apm.yml`` is a command's scope manifest.

    At user scope the deploy root is ``$HOME`` but the manifest, its
    ``executables`` grants and its ``policy:`` settings live in
    ``$APM_HOME`` (default ``~/.apm/``).
    """
    return get_apm_home() if user_scope else Path(project_root)


def scope_manifest_path(project_root: Path, *, user_scope: bool) -> Path:
    """Return the scope manifest for a command rooted at *project_root*."""
    return manifest_file(manifest_root(project_root, user_scope=user_scope))


def home_project_owns_root_local(scope: object) -> bool:
    """Whether a user-scope command must leave ``~/.apm/`` primitives to a HOME project (#5646).

    User scope reads its root-local primitives from ``$HOME/.apm/``. When HOME
    is also a project root (``~/apm.yml`` beside it, distinct from the user
    manifest), that directory is the project's ``.apm/``: its content belongs
    to project scope only, so ``-g`` neither duplicates nor replaces it.
    """
    if not is_user_scope(scope):
        return False
    home = Path.home()
    try:
        if get_apm_home().resolve() == home.resolve():
            return False  # ~/apm.yml is the user manifest itself
        return manifest_file(home).is_file()
    except (OSError, ValueError):
        return False


def is_user_scope_root(root: Path) -> bool:
    """Return whether *root* is the user-scope manifest directory (``$APM_HOME``).

    User scope has no project repository, so callers that derive project
    facts (such as an org from a git remote) skip this root.
    """
    try:
        home = get_apm_home()
    except ValueError:
        return False
    from .invocation_memo import invocation_memo

    # A classification, never a write decision: answered once per command per
    # (root, APM_HOME) spelling (R-198u; uninstall -g asked it 11 times).
    memo = invocation_memo(_IS_USER_SCOPE_ROOT_MEMO)
    key = (os.fspath(root), os.fspath(home))
    if memo is not None and key in memo:
        return memo[key]
    try:
        verdict = Path(root).resolve() == home.resolve()
    except (OSError, ValueError):
        verdict = False
    if memo is not None:
        memo[key] = verdict
    return verdict


def policy_discovery_uses_git_remote(root: Path) -> bool:
    """Return whether org policy is auto-discovered from *root*'s git remote.

    The single user-scope policy decision: user scope (``-g``, rooted at
    ``$APM_HOME``) has no project repository, so it discovers no org policy
    from a git remote. An explicit ``--policy-source`` still applies.
    """
    return not is_user_scope_root(root)


def get_modules_dir(scope: InstallScope) -> Path:
    """Return the ``apm_modules`` directory for *scope*."""
    from ..constants import APM_MODULES_DIR

    return get_apm_dir(scope) / APM_MODULES_DIR


def get_manifest_path(scope: InstallScope) -> Path:
    """Return the ``apm.yml`` path for *scope*.

    The manifest is a SOURCE -- its location follows
    :func:`get_source_root`, which honours
    :func:`set_source_root_override`.  This keeps ``apm install --root``
    reading the manifest from the user's original working directory
    rather than from the (typically empty) deploy root.

    User scope delegates to :func:`get_apm_dir` so the user-level
    location can't drift between this helper and the dir helper.
    """
    if scope is InstallScope.USER:
        return manifest_file(get_apm_dir(scope))
    return manifest_file(get_source_root(scope))


def get_lockfile_dir(scope: InstallScope) -> Path:
    """Return the directory containing the lockfile for *scope*.

    The lockfile is a WRITE -- it is regenerated by ``apm install`` and
    co-located with ``apm_modules/``, so it follows
    :func:`get_apm_dir` (which honours
    :func:`set_source_root_override` via ``Path.cwd()`` after
    ``install_root_redirect`` chdirs into the deploy root).

    Contrast with :func:`get_manifest_path`, which follows
    :func:`get_source_root` because the manifest is a source file.  If
    you add a new metadata helper, pick the side deliberately: source
    files go through :func:`get_source_root`; generated / deployed
    artifacts go through :func:`get_apm_dir`.
    """
    return get_apm_dir(scope)


def ensure_user_dirs() -> Path:
    """Create the user APM root.

    ``apm_modules/`` is created by the first dependency download, as in
    project scope, so an install that refuses leaves none behind (#6328).
    Returns ``$APM_HOME`` when configured, otherwise ``~/.apm/``.
    """
    user_root = get_apm_home()
    user_root.mkdir(parents=True, exist_ok=True)
    return user_root


# ---------------------------------------------------------------------------
# Per-target user-scope helpers
#
# These functions query ``KNOWN_TARGETS`` in ``targets.py`` for user-scope
# metadata.  No parallel registry is needed -- TargetProfile carries
# ``user_supported``, ``user_root_dir``, and ``unsupported_user_primitives``.
# ---------------------------------------------------------------------------


def get_unsupported_targets() -> list[str]:
    """Return target names that do not support user-scope deployment."""
    from ..integration.targets import KNOWN_TARGETS

    return [name for name, profile in KNOWN_TARGETS.items() if profile.user_supported is False]


def warn_unsupported_user_scope(targets) -> str:
    """Return a warning naming primitives user scope skips for *targets*.

    Only the selected targets are named: a Claude-only global install is
    not warned about Windsurf (#3994). Returns an empty string when every
    selected target deploys all of its primitives at user scope.
    """
    from ..integration.targets import KNOWN_TARGETS

    skipped: list[str] = []
    for name in dict.fromkeys(targets):
        profile = KNOWN_TARGETS.get(name)
        if profile is None:
            continue
        if profile.user_supported is False:
            skipped.append(f"{name} (all primitives)")
        elif profile.unsupported_user_primitives:
            skipped.append(f"{name} ({', '.join(profile.unsupported_user_primitives)})")
    if not skipped:
        return ""
    return "User scope does not deploy these primitives: " + "; ".join(skipped)


# The unfinished-install marker in a workspace's apm_modules (#6383). It is written by
# install/unfinished_marker.py; every reader asks workspace_marked() (#6649).
UNFINISHED_MARKER = ".apm-install-unfinished"


def apm_modules_linked(workspace: Path) -> bool:
    """*workspace*'s ``apm_modules`` is a link (a shared store, or a loop): never written
    through by the marker, and counted as marked (#6649). Raises when it cannot be probed."""
    from apm_cli.utils.path_security import is_link_stat, status_or_none

    status = status_or_none(Path(os.path.abspath(workspace)) / "apm_modules")
    return status is not None and is_link_stat(status)


def manifest_referent_workspace(folder: Path) -> Path | None:
    """The folder a linked ``apm.yml`` in *folder* names, else ``None`` (#6649).

    An install run there marks that folder, not *folder*, so a reader through the link
    checks it too. Cost: one lstat of the apm.yml; a realpath only for a link.
    """
    from apm_cli.utils.path_security import is_link_stat, status_or_none

    manifest = Path(os.path.abspath(folder)) / "apm.yml"
    try:
        status = status_or_none(manifest)
    except OSError:
        return None  # an apm.yml no command can read: the command reports it
    if status is None or not is_link_stat(status):
        return None
    referent = Path(os.path.realpath(manifest)).parent
    return None if referent == Path(os.path.realpath(manifest.parent)) else referent


# The parameter names a command's -g/--global flag parses to: the one list of them.
USER_SCOPE_FLAGS = ("global_", "global", "global_scope")


def reads_user_workspace(verb: str | None, params: Mapping[str, Any] | None) -> bool:
    """Whether an invocation may read the user workspace (#6649), from its parameters as
    Click parsed them for the invoked command: ``-g``/``--global`` or ``--all``, and the
    commands that read it without ``-g`` (``list`` outside CI, ``lifecycle``, ``approve``,
    ``deny``, and ``compile``, whose pre-compile scripts read the user apm.yml). A token
    after ``--``, an option's value or a group's flag never counts, so ``apm list -- -g``
    in CI reads no APM home (#6342 review). ``None``: Click cannot parse the arguments
    and the command reads nothing. A project-only command never probes APM home.
    """
    if verb in ("lifecycle", "approve", "deny", "compile"):
        return True
    if verb == "list":
        from apm_cli.lens.ci_scope import is_ci

        if not is_ci():
            return True
    if params is None:
        return False
    return any(params.get(flag) for flag in USER_SCOPE_FLAGS) or bool(params.get("show_all"))


def workspace_marked(workspace: Path) -> bool:
    """Whether an install of *workspace* may have left a journal: the one reader check
    (#6383). Its marker is there, or its ``apm_modules`` is linked; only a missing marker
    says no, a path that cannot be probed says yes. Cost: one lstat for a workspace with
    no ``apm_modules``, two with one; no import of the marker or journal owners (#6649)."""
    from apm_cli.utils.path_security import is_link_stat, status_or_none

    modules = Path(os.path.abspath(workspace)) / "apm_modules"
    try:
        status = status_or_none(modules)
        if status is None:
            return False  # no apm_modules can hold no marker
        return is_link_stat(status) or status_or_none(modules / UNFINISHED_MARKER) is not None
    except OSError:
        return True  # it cannot be ruled out: the reader stops on what it can read


def invocation_user_scope() -> bool:
    """Whether the running ``apm`` command was invoked at user scope (``-g``).

    Read from the Click invocation, so a refusal raised below a command that
    does not thread its scope still renders the remedy for that scope. Outside
    a Click invocation (library use) the scope is the project.
    """
    import click

    ctx = click.get_current_context(silent=True)
    while ctx is not None:
        if ctx.params.get("global_"):
            return True
        ctx = ctx.parent
    return False
