"""Shared CLI helpers for APM command modules.

This module must NOT import from any command module.
"""

import builtins
import functools
import os
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, NoReturn

import click
from colorama import Fore, Style
from colorama import init as colorama_init

from apm_cli.core.scope import manifest_file

from ..agent_plugins.validation import is_valid_plugin_name as _is_valid_agent_plugin_name
from ..constants import (
    APM_MODULES_DIR,
    APM_YML_FILENAME,
    SKILL_MD_FILENAME,
)
from ..core import project_name as _project_name

# Re-exported under their historical names; the owners now live below the
# commands layer so install/ can use them without importing commands (#3879).
from ..install.helpers.gitignore import (  # noqa: F401
    update_gitignore_for_apm_modules as _update_gitignore_for_apm_modules,
)
from ..models.manifest_bootstrap import (  # noqa: F401
    auto_detect_description as _auto_detect_description,
)
from ..models.manifest_bootstrap import bootstrap_config as _get_bootstrap_config
from ..models.manifest_bootstrap import (  # noqa: F401
    write_minimal_manifest as _create_minimal_apm_yml,
)
from ..policy._help_text import EXPLICIT_POLICY_SOURCE_HELP
from ..policy.explicit_source import explicit_policy_scope
from ..update_policy import get_update_hint_message, is_self_update_enabled
from ..utils.atomic_io import (
    atomic_write_text as _atomic_write,  # noqa: F401 -- re-exported; tests import from apm_cli.commands._helpers
)
from ..utils.console import _rich_echo, _rich_info, _rich_warning
from ..utils.git_env import get_git_executable
from ..utils.path_security import PathTraversalError, validate_path_segments
from ..utils.themed_console import _get_console, _rich_blank_line  # noqa: F401
from ..utils.version_checker import check_for_updates
from ..version import get_version
from ..version_output import print_version  # noqa: F401 -- compatibility re-export


def __getattr__(name: str):
    """Serve ``_scan_installed_packages`` lazily: ``commands.deps`` imports this
    module, so an eager import here would load every deps verb with install."""
    if name == "_scan_installed_packages":
        from .deps._utils import _scan_installed_packages

        return _scan_installed_packages
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Thin compatibility aliases only; core/project_name.py remains the AC18 owner.
_resolve_bootstrap_project_name = _project_name.resolve_bootstrap_project_name
_validate_project_name = _project_name.validate_project_name

# CRITICAL: Shadow Click commands at module level to prevent namespace collision
# When Click commands like 'config set' are defined, calling set() can invoke the command
# instead of the Python built-in. This affects ALL functions in this module.
set = builtins.set
list = builtins.list
dict = builtins.dict

# Initialize colorama for fallback
colorama_init(autoreset=True)

# Legacy colorama constants for compatibility
TITLE = f"{Fore.CYAN}{Style.BRIGHT}"
SUCCESS = f"{Fore.GREEN}{Style.BRIGHT}"
ERROR = f"{Fore.RED}{Style.BRIGHT}"
INFO = f"{Fore.BLUE}"
WARNING = f"{Fore.YELLOW}"
HIGHLIGHT = f"{Fore.MAGENTA}{Style.BRIGHT}"
RESET = Style.RESET_ALL


# -------------------------------------------------------------------
# TTY detection
# -------------------------------------------------------------------


def _is_interactive():
    """Return True when both stdin and stdout are attached to a TTY."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _lazy_yaml():
    """Lazy import for yaml module to improve startup performance."""
    try:
        import yaml

        return yaml
    except ImportError:
        raise ImportError("PyYAML is required but not installed")  # noqa: B904


def _lazy_prompt():
    """Lazy import for Rich Prompt to improve startup performance."""
    try:
        from rich.prompt import Prompt

        return Prompt
    except ImportError:
        return None


def _lazy_confirm():
    """Lazy import for Rich Confirm to improve startup performance."""
    try:
        from rich.prompt import Confirm

        return Confirm
    except ImportError:
        return None


# ------------------------------------------------------------------
# Shared orphan-detection helpers
# ------------------------------------------------------------------


def _expand_with_ancestors(
    paths: Iterable[str], installed: Iterable[str] | None = None
) -> set[str]:
    """Expand a set of expected paths to include ancestor prefixes.

    Given ``{"owner/repo/.apm/skills/my-skill"}``, returns a set containing
    the original path plus all intermediate path prefixes with 2+ segments
    (e.g., ``"owner/repo"``, ``"owner/repo/.apm"``,
    ``"owner/repo/.apm/skills"``, plus the original
    ``"owner/repo/.apm/skills/my-skill"``).
    This allows O(1) membership checks when determining whether a scanned
    directory is an ancestor of an expected package path.

    Ancestor expansion exists because a subdirectory dependency
    (``git: owner/repo, path: .apm/skills/x``) is installed by cloning the
    entire repo to ``apm_modules/owner/repo/``. Intermediate filesystem
    directories created by that clone are required parts of the install --
    not stale leftovers.

    Real-orphan safety: when *installed* is supplied, an ancestor that
    matches one of the installed paths is NOT added to the expansion
    unless that path is also directly declared in *paths*. Callers should
    pass only the subset of installed paths that look like *real
    standalone packages* (i.e., directories that ship their own
    ``apm.yml`` or ``SKILL.md``) -- not filesystem intermediaries (which typically have
    only a ``.apm/`` subtree from a cloned subdir dep). This preserves
    orphan detection for the case where a user has a genuinely orphaned
    ``owner/repo`` package on disk alongside a declared sibling
    subdirectory dep (``owner/repo/.apm/skills/foo``): only filesystem
    intermediaries are suppressed, never real installed packages.

    Security contract -- ancestor depth cap: ``get_install_path()``
    anchors installs at the 2-segment repo root (GitHub) or 3-segment
    root (ADO). Anything deeper is a filesystem-intermediary path
    (``.apm/``, ``skills/``, ...) that ``_scan_installed_packages``
    skips, so emitting ancestors past depth 3 would only widen the
    orphan-suppression surface without serving any real lookup. The
    loop is therefore capped at depth 3 (``min(4, len(parts))``), which
    bounds the number of paths an attacker-influenced ``apm.yml`` dep
    declaration can hide from orphan detection. If the install strategy
    ever grows deeper roots, lift this cap and document the new
    invariant here.

    Traversal guard: any input path that fails
    :func:`apm_cli.utils.path_security.validate_path_segments` (which
    rejects both ``.`` and ``..`` segments after backslash
    normalisation) is kept in the result as-is (membership check) but
    produces no ancestors. Routing through the canonical guard --
    rather than a hand-rolled ``".." in parts`` check -- ensures
    single-dot segments (``owner/./repo``) are also caught and keeps
    the project's path-validation contract centralised.
    """
    materialized = list(paths)
    materialized_set = set(materialized)
    expanded = set(materialized)
    installed_set = set(installed) if installed is not None else set()
    for p in materialized:
        try:
            validate_path_segments(p, context="ancestor expansion")
        except PathTraversalError:
            continue
        # Normalise backslashes so Windows-style tokens split into the
        # same parts as POSIX inputs for the depth-capped loop below.
        normalised = p.replace("\\", "/")
        parts = normalised.split("/")
        # Cap at depth 3 -- the ADO install-root depth -- to bound the
        # ancestor-suppression surface (see security contract above).
        for i in range(2, min(4, len(parts))):
            ancestor = "/".join(parts[:i])
            # Do not mask a real installed package via ancestor expansion;
            # only filesystem intermediaries should be added. A real
            # installed package that is also directly declared remains in
            # expanded via materialized_set.
            if ancestor in installed_set and ancestor not in materialized_set:
                continue
            expanded.add(ancestor)
    return expanded


def _standalone_installed_packages(
    installed: Iterable[str], apm_modules_dir: Path, lockfile=None
) -> list:
    """Filter *installed* to entries that look like real standalone packages.

    Determination order (tamper-evident first):

    1. Path appears as a dependency key in *lockfile* -- the canonical
       record of what APM installed. The lockfile is integrity-checked
       and not forgeable by dropping/omitting files in ``apm_modules/``.
    2. Fallback: path has its own ``apm.yml`` or ``SKILL.md`` file. Used when the lockfile
       is absent (older installs / fresh checkouts) or does not list
       the key. A directory with only a ``.apm/`` marker is treated as
       a filesystem intermediary, not a standalone package.

    Package markers preserve standalone orphan detection even when a
    declaration points at a subdirectory of a removed package root.

    Failure mode: only narrowly-typed shape errors against
    ``lockfile.dependencies`` (``AttributeError`` / ``TypeError`` /
    ``KeyError``) are absorbed and degrade to the package-marker
    fallback. Any other exception (e.g. lockfile parse / I/O failure)
    propagates so the outer caller can decide whether to log or fail
    closed -- preventing a corrupted or attacker-crafted lockfile from
    silently disabling the tamper-evident standalone check.
    """
    lockfile_keys: set[str] = set()
    if lockfile is not None:
        try:
            for dep_key in lockfile.dependencies:
                if dep_key:
                    lockfile_keys.add(dep_key)
        except (AttributeError, TypeError, KeyError):
            lockfile_keys = set()
    standalone: list = []
    for p in installed:
        if p in lockfile_keys:
            standalone.append(p)
            continue
        if (
            manifest_file(apm_modules_dir / p).exists()
            or (apm_modules_dir / p / SKILL_MD_FILENAME).is_file()
        ):
            standalone.append(p)
    return standalone


def _check_orphaned_packages():
    """Check for packages in apm_modules/ that are not declared in apm.yml or apm.lock.

    Considers both direct dependencies (from apm.yml) and transitive dependencies
    (from apm.lock) as expected packages, so transitive deps are not falsely
    flagged as orphaned.

    Returns:
        List[str]: List of orphaned package names in org/repo or org/project/repo format
    """
    try:
        if not manifest_file(Path(".")).exists():
            return []

        apm_modules_dir = Path(APM_MODULES_DIR)
        if not apm_modules_dir.exists():
            return []

        try:
            from ..deps.lockfile import LockFile, get_lockfile_path
            from ..models.apm_package import APMPackage

            apm_package = APMPackage.from_apm_yml(manifest_file(Path(".")))
            declared_deps = apm_package.get_all_apm_dependencies()
            lockfile = LockFile.read(get_lockfile_path(Path.cwd()))
        except Exception:
            return []

        from .deps._utils import _scan_installed_packages

        installed = _scan_installed_packages(apm_modules_dir)
        return list(
            _inspect_installed_orphans(
                declared_deps, lockfile, apm_modules_dir, installed
            ).removed_paths
        )
    except Exception:
        return []


def _inspect_installed_orphans(declared_deps, lockfile, apm_modules_dir: Path, installed):
    """Ask the orphan owner which installed roots the retained graph no longer needs."""
    from ..install.orphans import (
        InstalledPaths,
        OrphanOperation,
        ReachabilityProbe,
        decide_orphan_removal,
    )

    return decide_orphan_removal(
        operation=OrphanOperation.INSPECT,
        roots=(),
        candidate_universe=lockfile,
        installed_paths=InstalledPaths(root=apm_modules_dir, packages=frozenset(installed)),
        resolved_keys=None,
        intended=declared_deps,
        materialized=None,
        reachability=ReachabilityProbe(
            project_root=apm_modules_dir.parent,
            apm_modules_dir=apm_modules_dir,
            direct_refs=tuple(declared_deps),
            dev_refs=(),
        ),
        retired_roots=(),
        deployment_claims=None,
    )


# ------------------------------------------------------------------
# Dependency-update helpers (shared by `apm update` and `apm deps update`)
# ------------------------------------------------------------------


class UnknownPackageError(Exception):
    """A requested package token matched no declared dependency.

    Carries the offending *token* and the list of *available* display
    names so the CLI caller can render a consistent error message.
    """

    def __init__(self, token: str, available: list[str]):
        self.token = token
        self.available = available
        super().__init__(f"Package '{token}' not found")


def resolve_requested_packages(
    packages: tuple[str, ...] | list[str],
    all_deps: list,
) -> list[str] | None:
    """Map requested package tokens to canonical dependency keys.

    The install engine matches ``only_packages`` by ``DependencyReference``
    identity (e.g. ``owner/repo``), so short names like ``compliance-rules``
    must be normalised to their canonical key before the engine is called.

    Args:
        packages: Raw tokens from the CLI ``[PACKAGES]...`` argument.
        all_deps: Declared dependencies (direct + dev) to match against.

    Returns:
        An order-preserving, de-duplicated list of canonical keys, or
        ``None`` when *packages* is empty (meaning "refresh everything").

    Raises:
        UnknownPackageError: when a token matches no declared dependency.
    """
    if not packages:
        return None

    # An exact unique key always selects its own dependency, whatever aliases
    # another dependency registered first (#5879).
    token_to_canonical: dict[str, str] = {}
    for dep in all_deps:
        canonical_key = dep.get_unique_key() or dep.repo_url or dep.get_display_name()
        token_to_canonical.setdefault(canonical_key, canonical_key)
    for dep in all_deps:
        canonical_key = dep.get_unique_key() or dep.repo_url or dep.get_display_name()
        tokens = {dep.get_display_name(), dep.repo_url}
        if getattr(dep, "alias", None):
            tokens.add(dep.alias)
        parts = dep.repo_url.split("/")
        if len(parts) >= 2:
            tokens.add(parts[-1])
        for token in tokens:
            if token and token not in token_to_canonical:
                token_to_canonical[token] = canonical_key

    resolved: list[str] = []
    seen: set[str] = set()
    for pkg in packages:
        canonical = token_to_canonical.get(pkg)
        if not canonical:
            available = [dep.get_display_name() for dep in all_deps]
            raise UnknownPackageError(pkg, available)
        if canonical not in seen:
            seen.add(canonical)
            resolved.append(canonical)
    return resolved


def _check_and_notify_updates():
    """Check for updates and notify user non-blockingly."""
    try:
        # Skip notifications when self-update is disabled by distribution policy.
        if not is_self_update_enabled():
            return

        # Skip version check in E2E test mode to avoid interfering with tests
        if os.environ.get("APM_E2E_TESTS", "").lower() in ("1", "true", "yes"):
            return

        from ..deps.egress_route import EgressSurface, is_refused

        if is_refused(EgressSurface.VERSION_CHECK):
            context = click.get_current_context(silent=True)
            if context is not None and (context.obj or {}).get("verbose"):
                from ..core.remediation import CLI_UPDATE_CHECK_SKIPPED

                skipped = "Update check skipped: PROXY_REGISTRY_ONLY is set"
                _rich_info(
                    " ".join((skipped, f"({CLI_UPDATE_CHECK_SKIPPED.clause()})")),
                    symbol="info",
                )
            return

        current_version = get_version()

        # Skip check for development versions
        if current_version == "unknown":
            return

        latest_version = check_for_updates(current_version)

        if latest_version:
            # Display yellow warning with update command
            from ..update_notice import NEW_VERSION_NOTICE

            _rich_warning(
                f"{NEW_VERSION_NOTICE}{latest_version} (current: {current_version})",
                symbol="warning",
            )

            # Show update command using helper for consistency
            _rich_echo(get_update_hint_message(), color="yellow", bold=True)

            # Add a blank line for visual separation
            _rich_echo("")
    except Exception:
        # Silently fail - version checking should never block CLI usage
        pass


# ------------------------------------------------------------------
# Script / config helpers (shared by run, list, config commands)
# ------------------------------------------------------------------


def _load_apm_config():
    """Load configuration from apm.yml."""
    if manifest_file(Path(".")).exists():
        from ..models.manifest_io import load_manifest

        return load_manifest(APM_YML_FILENAME)
    return None


def _get_default_script():
    """Get the default script (start) from apm.yml scripts."""
    apm_config = _load_apm_config()
    if apm_config and "scripts" in apm_config and "start" in apm_config["scripts"]:
        return "start"
    return None


def _list_available_scripts():
    """List all available scripts from apm.yml."""
    apm_config = _load_apm_config()
    if apm_config and "scripts" in apm_config:
        return apm_config["scripts"]
    return {}


# ------------------------------------------------------------------
# Init helpers (shared by init and install commands)
# ------------------------------------------------------------------


def _auto_detect_author():
    """Auto-detect author from git config."""
    import subprocess

    try:
        result = subprocess.run(
            [get_git_executable(), "config", "user.name"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except Exception:
        pass
    return "Developer"


def _get_default_config(project_name):
    """Get default configuration for new projects with auto-detection."""
    config = _get_bootstrap_config(project_name)
    config["author"] = _auto_detect_author()
    return config


def _validate_plugin_name(name):
    """Validate a plugin name through the Agent Plugins contract owner."""
    return _is_valid_agent_plugin_name(name)


def _create_plugin_json(config, mode: str = "agent", target_path: Path | None = None):
    """Create plugin.json file with package metadata.

    Args:
        config: dict with name, version, description, author keys.
        mode: "agent" to emit Agent Plugins v1 scaffold, or "claude" to
              preserve the legacy Claude-compatible scaffold.
        target_path: Optional output path. Defaults to ``plugin.json``.
    """
    import json

    # No license is scaffolded: the author must choose one deliberately.
    if mode == "claude":
        # Preserve the legacy Claude scaffold shape
        plugin_data = {
            "name": config["name"],
            "version": config.get("version", "0.1.0"),
            "description": config.get("description", ""),
            "author": {"name": config.get("author", "")},
        }
    else:
        # Agent Plugins v1 canonical scaffold
        from ..agent_plugins.constants import (
            COM_MICROSOFT_APM_NAMESPACE,
            COM_MICROSOFT_APM_SCHEMA_VERSION,
            PLUGIN_SCHEMA_ID,
        )

        plugin_data = {
            "$schema": PLUGIN_SCHEMA_ID,
            "name": config["name"],
            "version": config.get("version", "0.1.0"),
            "description": config.get("description", ""),
            "author": {"name": config.get("author", "")},
            "extensions": {
                COM_MICROSOFT_APM_NAMESPACE: {"schemaVersion": COM_MICROSOFT_APM_SCHEMA_VERSION}
            },
        }

    output_path = target_path or Path("plugin.json")
    output_path.write_text(json.dumps(plugin_data, indent=2) + "\n", encoding="utf-8")


def _directory_identity(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except (OSError, RuntimeError):
        return None
    if not info.st_ino:  # SMB, FAT and some FUSE mounts report 0: no identity
        return None
    return info.st_dev, info.st_ino


def _home_matcher():
    """A predicate for "this resolved directory is $HOME", else ``None`` (no home known).

    By device and inode when both sides have one, so another spelling of the
    path (a link, a trailing slash, another case) cannot pass it; else by
    real path.
    """
    try:
        home_path = Path.home()
        home_real = home_path.resolve()
    except (OSError, RuntimeError):  # no home directory can be determined
        return None
    home = _directory_identity(home_path)

    def is_home(candidate: Path) -> bool:
        identity = _directory_identity(candidate) if home is not None else None
        return identity == home if identity is not None else candidate == home_real

    return is_home


def _regular_manifest(directory: Path) -> tuple[Path, os.stat_result] | None:
    """``(apm.yml, its lstat)`` when ``directory``'s is a regular file (or a link to one)."""
    import stat

    manifest = manifest_file(directory)
    try:
        info = manifest.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode) and not manifest.is_file():
        return None
    if not stat.S_ISLNK(info.st_mode) and not stat.S_ISREG(info.st_mode):
        return None
    return manifest, info


def discover_project_manifest(
    start: Path | None = None, *, quiet: bool = False
) -> tuple[Path | None, Path | None]:
    """``(apm.yml to use, apm.yml refused at or above $HOME)`` for ``start`` (or cwd).

    The one project-root discovery owner for ``apm update`` and ``apm lock``
    (``apm install`` reads only the working directory). Matches the npm /
    cargo / poetry ergonomic: from a subdirectory of a project (``src/``,
    ``docs/``) the walk up finds the project's manifest.

    The walk never adopts the user's home directory, or anything above it,
    from a folder below it (#5448): a stray ``~/apm.yml`` must not turn a new
    folder into the home project. ``$HOME`` is a project root only when it is
    the working directory itself; with no determinable home there is no stop.
    The first manifest the stop refused is returned second, so a command can
    refuse with :func:`refuse_home_manifest`; a warning names it.

    An ancestor ``apm.yml`` another user owns is never adopted (git's
    ``safe.directory`` class): ``/tmp/work`` must not run another
    user's ``/tmp/apm.yml``. It is skipped with a warning naming it, and the
    walk continues. Windows ownership (SIDs) is not checked.

    Cost: one ``stat`` and one ``realpath`` of ``$HOME``, and one ``stat`` per
    ancestor visited; local only. *quiet* finds the same manifest without the warnings:
    a caller that only selects a workspace (the reader gate) leaves them to the command.
    """
    cwd = (start or Path.cwd()).resolve()
    is_home = _home_matcher()
    geteuid = getattr(os, "geteuid", None)
    for candidate in (cwd, *cwd.parents):
        if candidate != cwd and is_home is not None and is_home(candidate):
            found = next(
                filter(None, map(_regular_manifest, (candidate, *candidate.parents))), None
            )
            refused = found[0] if found is not None else None
            if refused is not None and not quiet:
                _rich_warning(
                    f"Not using {refused}: APM adopts your home directory, or a folder "
                    "above it, as a project only when you work from that directory.",
                    symbol="warning",
                )
            return None, refused
        found = _regular_manifest(candidate)
        if found is None:
            continue
        manifest, info = found
        if candidate != cwd and geteuid is not None and info.st_uid != geteuid():
            if not quiet:
                _rich_warning(
                    f"Skipping {manifest}: owned by uid {info.st_uid}, not you, so APM does "
                    "not use it as this project's apm.yml.",
                    symbol="warning",
                )
            continue
        return manifest, None
    return None, None


def refuse_home_manifest(refused: Path, command: str) -> NoReturn:
    """Exit 1: discovery stopped at $HOME over *refused*, which it does not adopt (#5448).

    *command* is the refused invocation (``lock``, ``lock export``, ``update``),
    so each remedy is one the user can run as printed and converges.
    """
    from apm_cli.core.remediation import (
        HOME_MANIFEST_FROM_ITS_DIRECTORY,
        HOME_MANIFEST_NEW_PROJECT,
        HOME_MANIFEST_USER_SCOPE,
    )

    from ..utils.console import _rich_error
    from ..utils.diagnostics import printable_ascii_text

    # The directory that holds the entry, not a linked apm.yml's target (dotfiles);
    # $HOME by name, so the remedy stays runnable when its path is not ASCII.
    holder = refused.parent.resolve()
    is_home = _home_matcher()
    if is_home is not None and is_home(holder):
        directory = "your home directory (~)"
    else:
        directory = printable_ascii_text(str(holder))
    remedies = (
        HOME_MANIFEST_NEW_PROJECT,
        HOME_MANIFEST_USER_SCOPE[command],
        HOME_MANIFEST_FROM_ITS_DIRECTORY[command].bind(directory=directory),
    )
    _rich_error(
        "No apm.yml found in this directory or any parent directory below your home "
        "directory. " + " ".join(remedy.sentence() for remedy in remedies)
    )
    sys.exit(1)


# Shared by ``apm install`` and ``apm update`` so both commands expose the same
# per-invocation consent for transitive self-defined MCP servers.
trust_transitive_mcp_option = click.option(
    "--trust-transitive-mcp",
    is_flag=True,
    help=(
        "Trust MCP servers from transitive packages that are self-defined or set "
        "their own registry or configuration (skip re-declaration requirement)"
    ),
)


# Shared by ``apm install`` and ``apm update``: an explicit policy source
# composed with org policy auto-discovery (#1925). The decorator owns the
# flag: it rejects combinations with no defined meaning and binds the source
# for the whole invocation, so the command body never sees it.
def explicit_policy_option(command):
    @click.option(
        "--policy",
        "policy_source",
        default=None,
        metavar="SOURCE",
        help=EXPLICIT_POLICY_SOURCE_HELP,
    )
    @functools.wraps(command)
    def wrapper(*args, policy_source=None, **kwargs):
        if policy_source and kwargs.get("global_"):
            raise click.UsageError("--policy is not valid with --global (user scope)")
        # A required admin file refuses the bypass before any usage error (#6724 R2).
        refuse_no_policy_with_selected_source(
            bool(kwargs.get("no_policy")), user_scope=bool(kwargs.get("global_"))
        )
        refuse_policy_with_no_policy(policy_source, bool(kwargs.get("no_policy")))
        from ..policy.selected_source import bind_selected_policy_source

        bind_selected_policy_source(user_scope=bool(kwargs.get("global_")))
        note_ignored_policy_variable(user_scope=bool(kwargs.get("global_")))
        click.get_current_context().with_resource(explicit_policy_scope(policy_source))
        return command(*args, **kwargs)

    return wrapper


def refuse_policy_with_no_policy(policy_source: str | None, no_policy: bool) -> None:
    """``--policy`` names a policy to enforce, so it never combines with ``--no-policy``."""
    if policy_source and no_policy:
        raise click.UsageError("--policy and --no-policy are mutually exclusive")


def exit_if_policy_bypass_refused(no_policy: bool) -> None:
    """Exit 1 with the one refusal line when a required admin policy file refuses a bypass."""
    from ..policy.admin_source import refuse_disabled_under_required_admin
    from ..utils.console import _rich_error

    refusal = refuse_disabled_under_required_admin(no_policy=no_policy)
    if refusal is not None:
        _rich_error(refusal, symbol="error")
        sys.exit(1)


def note_ignored_policy_variable(*, user_scope: bool) -> None:
    """Say once that APM_POLICY_SOURCE does not govern this ``-g`` command (#3703)."""
    from ..policy.admin_source import refuse_disabled_under_required_admin
    from ..policy.discovery import policy_disabled_by_env
    from ..policy.selected_source import ignored_variable_notice

    # The switch is read through its owner first: a refused bypass leaves policy on.
    refused = refuse_disabled_under_required_admin(no_policy=False) is not None
    disabled = not refused and policy_disabled_by_env()
    notice = None if disabled else ignored_variable_notice(user_scope=user_scope)
    if notice is not None:
        from ..core.command_logger import library_logger

        # The command's logger renders it, so the logger owns where it goes (#6826).
        library_logger().info(notice, symbol="info")


def refuse_no_policy_with_selected_source(no_policy: bool, *, user_scope: bool = False) -> None:
    """``--no-policy`` cannot skip a policy the operator selected with APM_POLICY_SOURCE.

    Under a required admin policy file (#3703 slice 2) neither ``--no-policy``
    nor ``APM_POLICY_DISABLE=1`` skips policy, at any scope.
    """
    from ..policy.discovery import policy_disabled_by_env
    from ..policy.selected_source import POLICY_SOURCE_ENV, selected_policy_source

    exit_if_policy_bypass_refused(no_policy)

    if not no_policy or user_scope or policy_disabled_by_env() or not selected_policy_source():
        return
    raise click.UsageError(
        f"--no-policy does not apply while {POLICY_SOURCE_ENV} selects the policy source; "
        "only the operator-level APM_POLICY_DISABLE=1 turns policy enforcement off."
    )


# Grouped ``apm install`` options: each decorator adds its flags in the order
# ``--help`` lists them.
_TRANSPORT_OPTIONS = (
    click.option(
        "--ssh",
        "use_ssh",
        is_flag=True,
        default=False,
        help="Prefer SSH transport for shorthand (owner/repo) dependencies. Mutually exclusive with --https.",
    ),
    click.option(
        "--https",
        "use_https",
        is_flag=True,
        default=False,
        help="Prefer HTTPS transport for shorthand (owner/repo) dependencies. Mutually exclusive with --ssh.",
    ),
    click.option(
        "--allow-protocol-fallback",
        "allow_protocol_fallback",
        is_flag=True,
        default=False,
        help="Restore the legacy permissive cross-protocol fallback chain (escape hatch for migrating users; also: APM_ALLOW_PROTOCOL_FALLBACK=1). Caveat: fallback reuses the same port across schemes; on servers that use different SSH and HTTPS ports, omit this flag and pin the dependency with an explicit ssh:// or https:// URL.",
    ),
    click.option(
        "--auth-first",
        "auth_first",
        is_flag=True,
        default=False,
        help="Skip the anonymous-first HTTPS attempt for github.com and use your resolved credentials immediately (also: APM_GITHUB_AUTH_FIRST=1, apm config set github-auth-first true). Escape hatch for TLS-inspecting proxies the isolated anonymous attempt cannot pass. Trade-off: forwards credentials on the first attempt.",
    ),
)

_MCP_OPTIONS = (
    click.option(
        "--transport",
        type=click.Choice(["stdio", "http", "sse", "streamable-http"]),
        default=None,
        help="MCP transport (stdio, http, sse, streamable-http). Inferred from --url or post-- command when omitted (requires --mcp).",
    ),
    click.option(
        "--url",
        "url",
        default=None,
        help="MCP server URL for http/sse/streamable-http transports (requires --mcp).",
    ),
    click.option(
        "--env",
        "env_pairs",
        multiple=True,
        metavar="KEY=VALUE",
        help="Environment variable for stdio MCP, repeatable (requires --mcp).",
    ),
    click.option(
        "--header",
        "header_pairs",
        multiple=True,
        metavar="KEY=VALUE",
        help="HTTP header for remote MCP, repeatable (requires --mcp and --url).",
    ),
    click.option(
        "--mcp-version",
        "mcp_version",
        default=None,
        help="Pin MCP registry entry to a specific version (requires --mcp).",
    ),
    click.option(
        "--registry",
        "registry_url",
        default=None,
        metavar="URL",
        help=(
            "MCP registry URL (http:// or https://) for resolving --mcp NAME. "
            "Precedence: this flag, MCP_REGISTRY_URL, apm config, then the public "
            "default. Captured in apm.yml on the entry's "
            "'registry:' field for auditability. Not valid with --url "
            "or a stdio command (self-defined entries)."
        ),
    ),
)


def _apply(options: tuple[Callable[[Any], Any], ...], func: Any) -> Any:
    # Click lists a command's options in decorator order; applying the group
    # bottom-up keeps that order.
    for option in reversed(options):
        func = option(func)
    return func


def transport_options(func: Any) -> Any:
    """``--ssh``, ``--https``, ``--allow-protocol-fallback`` and ``--auth-first``."""
    return _apply(_TRANSPORT_OPTIONS, func)


def mcp_options(func: Any) -> Any:
    """The flags an ``--mcp`` entry takes (``--transport`` ... ``--registry``)."""
    return _apply(_MCP_OPTIONS, func)
