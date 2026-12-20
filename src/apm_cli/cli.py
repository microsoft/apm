"""Command-line interface for Agent Package Manager (APM).

Thin wiring layer  -- all command logic lives in ``apm_cli.commands.*`` modules.
"""

# ruff: noqa: E402

import contextlib
import ctypes
import importlib
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable
from typing import Any, NamedTuple

import click

from apm_cli.core.tls_trust import (
    TLSConfigurationError,
    configure_process_tls_trust,
    log_tls_trust_status,
)

_TLS_BOOTSTRAP_ERROR: TLSConfigurationError | None = None
try:
    configure_process_tls_trust()
except TLSConfigurationError as exc:
    # Command modules may create Sessions at import time but do not perform
    # network I/O. Preserve early TLS ordering, then surface a concise Click
    # error before any command callback can make a request.
    _TLS_BOOTSTRAP_ERROR = exc

from apm_cli.update_notice import check_and_notify_updates as _check_and_notify_updates

# Commands report through the diagnostics owner (and its remediation texts): it
# loads with the CLI, so only the no-op replay hit, which never imports the CLI,
# skips it (apm_cli.utils re-exports it lazily, #6379).
from apm_cli.utils import diagnostics as _diagnostics  # noqa: F401
from apm_cli.version_output import print_version

_CLI_EPILOG = (
    "\b\n"
    "Common workflows:\n"
    "  apm auth <host>                Set up credentials for a git host\n"
    "  apm init                       Scaffold a new project\n"
    "  apm install                    Install dependencies from apm.yml\n"
    "  apm install --frozen           Reproduce lockfile exactly (CI-safe)\n"
    "  apm lock                       Resolve deps only (no deploy/delete)\n"
    "  apm outdated                   See what's drifted from upstream\n"
    "  apm update                     Refresh refs and rewrite the lockfile\n"
    "  apm audit --ci                 Validate lockfile integrity for CI gates\n"
    "  apm doctor                     Diagnose environment problems"
)


class _LazyCommand(click.Command):
    """Stub whose real Click object is imported on first dispatch.

    Root ``apm --help`` and shell completion only need name, summary and
    visibility, so every command module (and GitPython behind them) stays
    unloaded until the matching verb is invoked or its own ``--help``.
    ``help``/``short_help`` mirror the real command's summary source so the
    rendered summary is identical at every terminal width.
    """

    def __init__(
        self,
        name: str,
        module: str,
        attr: str,
        help: str | None = None,
        *,
        short_help: str | None = None,
        hidden: bool = False,
    ) -> None:
        super().__init__(name=name, help=help, short_help=short_help, hidden=hidden)
        self._module = module
        self._attr = attr
        self._resolved: click.Command | None = None

    def resolved(self) -> click.Command:
        """Return the real command, importing it once.

        The stub stays in the group's registry, so the root command table never
        depends on which verbs earlier in-process invocations dispatched.
        """
        if self._resolved is None:
            self._resolved = self.resolve()
        return self._resolved

    def resolve(self) -> click.Command:
        """Import and return the real command object."""
        loaded = getattr(importlib.import_module(self._module), self._attr)
        if not isinstance(loaded, click.Command):
            raise TypeError(f"{self._module}.{self._attr} is not a Click command")
        return loaded


class _LazyAliasCommand(_LazyCommand):
    """Hidden alias that copies the target's callback, params and help."""

    def resolve(self) -> click.Command:
        target = super().resolve()
        return click.Command(
            name=self.name,
            callback=target.callback,
            params=list(target.params),
            help=target.help,
            hidden=True,
        )


# Every verb is a stub: (name, module, attr, help, short_help, hidden).
# ``help`` is the real command's first help paragraph, used only when the
# real command has no explicit ``short_help``.
_LAZY_COMMANDS: tuple[tuple[str, str, str, str | None, str | None, bool], ...] = (
    (
        "approve",
        "apm_cli.commands.approve",
        "approve_cmd",
        None,
        "Approve executable primitives for packages",
        False,
    ),
    (
        "audit",
        "apm_cli.commands.audit",
        "audit",
        None,
        "Scan for hidden Unicode, drift, and policy violations",
        False,
    ),
    (
        "auth",
        "apm_cli.commands.auth",
        "auth",
        "Get a working credential for a git host. Reports what APM resolves, and walks you through creating a token if there is none.",
        None,
        False,
    ),
    (
        "cache",
        "apm_cli.commands.cache",
        "cache",
        "Manage the local package cache",
        None,
        False,
    ),
    (
        "compile",
        "apm_cli.commands.compile",
        "compile",
        "Compile APM context into distributed AGENTS.md files",
        None,
        False,
    ),
    (
        "config",
        "apm_cli.commands.config",
        "config",
        "Configure APM CLI. Run with no subcommand to show the merged project and global configuration.",
        None,
        False,
    ),
    (
        "deny",
        "apm_cli.commands.approve",
        "deny_cmd",
        None,
        "Deny executable primitives for packages",
        False,
    ),
    (
        "deps",
        "apm_cli.commands.deps",
        "deps",
        "Manage APM package dependencies",
        None,
        False,
    ),
    (
        "discover",
        "apm_cli.commands.discover",
        "discover",
        "Alias for 'apm init --discover'.",
        None,
        True,
    ),
    (
        "doctor",
        "apm_cli.commands.doctor",
        "doctor",
        None,
        "Run environment diagnostics",
        False,
    ),
    (
        "experimental",
        "apm_cli.commands.experimental",
        "experimental",
        "Manage experimental feature flags",
        None,
        False,
    ),
    (
        "export-patch",
        "apm_cli.commands.export_patch",
        "export_patch",
        None,
        "Export local edits as patches to source packages",
        False,
    ),
    (
        "find",
        "apm_cli.commands.find",
        "find",
        None,
        "Trace a materialized file to its package(s)",
        False,
    ),
    (
        "init",
        "apm_cli.commands.init",
        "init",
        "Initialize a new APM project",
        None,
        False,
    ),
    (
        "install",
        "apm_cli.commands.install",
        "install",
        None,
        "Install APM, MCP, and LSP dependencies",
        False,
    ),
    (
        "lifecycle",
        "apm_cli.commands.lifecycle",
        "lifecycle",
        "Inspect, test, and scaffold lifecycle scripts.",
        None,
        False,
    ),
    (
        "list",
        "apm_cli.commands.list_cmd",
        "list",
        "List the agent config on this machine, grouped by folder.",
        None,
        False,
    ),
    (
        "lock",
        "apm_cli.commands.lock",
        "lock",
        None,
        "Resolve dependencies and write apm.lock.yaml",
        False,
    ),
    (
        "marketplace",
        "apm_cli.commands.marketplace",
        "marketplace",
        "Manage marketplaces for discovery and governance",
        None,
        False,
    ),
    (
        "mcp",
        "apm_cli.commands.mcp",
        "mcp",
        "Discover, inspect, and install MCP servers",
        None,
        False,
    ),
    (
        "outdated",
        "apm_cli.commands.outdated",
        "outdated",
        "Show outdated locked dependencies",
        None,
        False,
    ),
    (
        "pack",
        "apm_cli.commands.pack",
        "pack_cmd",
        "Pack distributable artifacts from your APM project.",
        None,
        False,
    ),
    (
        "plugin",
        "apm_cli.commands.plugin",
        "plugin",
        "Scaffold and manage plugins (plugin-author workflows)",
        None,
        False,
    ),
    (
        "policy",
        "apm_cli.commands.policy",
        "policy",
        "Inspect and diagnose APM policy",
        None,
        False,
    ),
    (
        "preview",
        "apm_cli.commands.run",
        "preview",
        "Preview a script's compiled prompt files",
        None,
        False,
    ),
    (
        "profile",
        "apm_cli.commands.profile",
        "profile",
        None,
        "Personal skill selections for one checkout (pilot)",
        False,
    ),
    (
        "prune",
        "apm_cli.commands.prune",
        "prune",
        None,
        "Remove packages absent from the dependency graph",
        False,
    ),
    (
        "publish",
        "apm_cli.commands.publish",
        "publish_cmd",
        "Publish a package to a registry.",
        None,
        False,
    ),
    (
        "run",
        "apm_cli.commands.run",
        "run",
        "Run a script with parameters (experimental)",
        None,
        False,
    ),
    (
        "runtime",
        "apm_cli.commands.runtime",
        "runtime",
        "Manage AI runtimes (experimental)",
        None,
        False,
    ),
    (
        "search",
        "apm_cli.commands.marketplace",
        "search",
        "Search plugins in a marketplace (QUERY@MARKETPLACE)",
        None,
        False,
    ),
    (
        "self-update",
        "apm_cli.commands.self_update",
        "self_update",
        "Update the APM CLI binary itself to the latest version.",
        None,
        False,
    ),
    (
        "targets",
        "apm_cli.commands.targets",
        "targets",
        "Show resolved targets for the current project. If APM detects a target you don't intend (e.g. CLAUDE.md is documentation, not a Claude Code config), pin your targets explicitly in apm.yml.",
        None,
        False,
    ),
    (
        "uninstall",
        "apm_cli.commands.uninstall",
        "uninstall",
        None,
        "Remove packages by manifest entry or locked key",
        False,
    ),
    (
        "unpack",
        "apm_cli.commands.pack",
        "unpack_cmd",
        "[Deprecated] Extract an APM bundle into the current project. Reads only '--format apm' bundles; install plugin bundles (the default) with 'apm install <bundle-path>'. This command will be removed in a future release.",
        None,
        False,
    ),
    (
        "update",
        "apm_cli.commands.update",
        "update",
        "Refresh APM dependencies to the latest matching refs",
        None,
        False,
    ),
    (
        "view",
        "apm_cli.commands.view",
        "view",
        None,
        "View package metadata, versions, or file owner",
        False,
    ),
)

# Hidden backward-compatible alias: ``apm info`` -> ``apm view``.
_LAZY_ALIASES: tuple[tuple[str, str, str, str], ...] = (
    ("info", "apm_cli.commands.view", "view", "View package metadata or list remote versions."),
)


class _OutputModeGroup(click.Group):
    """Capture full argv so root output mode precedes subcommand callbacks."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        ctx.meta["apm_raw_args"] = tuple(args)
        return super().parse_args(ctx, args)

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        cmd = super().get_command(ctx, cmd_name)
        if cmd_name == "install":
            # Each install reads the apm.yml on disk now, never one parsed by an
            # earlier install in this process (#5846). Both install paths start here;
            # a process that never loaded a manifest has nothing cached to drop.
            loaded = sys.modules.get("apm_cli.models.apm_package")
            if loaded is not None:
                loaded.clear_apm_yml_cache()
        if cmd_name == "install" and type(cmd) is _LazyCommand:
            from apm_cli.install.fast_entry import fast_install_command

            fast = fast_install_command(ctx, cmd)
            if fast is not None:
                return fast
        if isinstance(cmd, _LazyCommand):
            return cmd.resolved()
        return cmd

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        """List subcommands from stubs so root --help does not import them."""
        commands: list[tuple[str, click.Command]] = []
        for subcommand in self.list_commands(ctx):
            cmd = self.commands.get(subcommand)
            if cmd is None or cmd.hidden:
                continue
            commands.append((subcommand, cmd))

        if commands:
            limit = formatter.width - 6 - max(len(name) for name, _cmd in commands)
            rows = [(subcommand, cmd.get_short_help_str(limit)) for subcommand, cmd in commands]
            if rows:
                with formatter.section("Commands"):
                    formatter.write_dl(rows)

    def shell_complete(self, ctx: click.Context, incomplete: str) -> list:
        """Complete from stubs so tab-complete does not import lazy verbs."""
        from click.shell_completion import CompletionItem

        results = [
            CompletionItem(name, help=command.get_short_help_str())
            for name in self.list_commands(ctx)
            if name.startswith(incomplete)
            for command in (self.commands.get(name),)
            if command is not None and not command.hidden
        ]
        results.extend(click.Command.shell_complete(self, ctx, incomplete))
        return results


def _configure_logging(verbose: bool = False) -> None:
    """Configure stdlib logging for the ``apm_cli`` package.

    Two mechanisms activate debug-level output (either is sufficient):

    * ``--verbose`` / ``-v`` flag on the ``apm`` command.
    * ``APM_LOG_LEVEL=DEBUG`` environment variable (accepts any stdlib
      level name: DEBUG, INFO, WARNING, ERROR, CRITICAL).

    When neither is set the ``apm_cli`` logger defaults to WARNING so
    routine runs stay silent.  A :class:`~apm_cli.core.auth_outcome.SecretRedactionFilter`
    is always installed on the ``apm_cli`` logger to strip token-bearing
    exception strings from debug records regardless of which mechanism
    activated debug mode.
    """
    env_level_str = os.environ.get("APM_LOG_LEVEL", "").strip().upper()
    env_level: int | None = (
        getattr(logging, env_level_str, None) if env_level_str.isalpha() else None
    )

    if verbose:
        level = logging.DEBUG
    elif env_level is not None:
        level = env_level
    else:
        level = logging.WARNING

    logging.basicConfig(
        level=level,
        format="%(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    apm_logger = logging.getLogger("apm_cli")
    apm_logger.setLevel(level)

    # Install secret-redaction filter (idempotent: skip if already present).
    from apm_cli.core.auth_outcome import SecretRedactionFilter

    handlers = {
        *logging.getLogger().handlers,
        *apm_logger.handlers,
    }
    for handler in handlers:
        if not any(isinstance(f, SecretRedactionFilter) for f in handler.filters):
            handler.addFilter(SecretRedactionFilter())


# Verbs that never run the update check (#5770): read-only and offline.
_OFFLINE_VERBS = frozenset({"discover", "list"})


@click.group(
    cls=_OutputModeGroup,
    help="Agent Package Manager (APM): The package manager for AI-Native Development",
    epilog=_CLI_EPILOG,
)
@click.option(
    "--version",
    is_flag=True,
    callback=print_version,
    expose_value=False,
    is_eager=True,
    help="Show version and exit.",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Enable debug-level logging (equivalent to APM_LOG_LEVEL=DEBUG).",
)
@click.pass_context
def cli(ctx, verbose: bool) -> None:
    """Main entry point for the APM CLI."""
    if _TLS_BOOTSTRAP_ERROR is not None:
        raise click.ClickException(
            f"{_TLS_BOOTSTRAP_ERROR}. "
            "Check the APM_EXTRA_CA_BUNDLE setting, or unset it and retry. "
            "See https://microsoft.github.io/apm/troubleshooting/ssl-issues/"
        )
    ctx.ensure_object(dict)
    root = ctx.find_root()
    if not root.meta.get("apm.deferred_sigterm"):
        # Last to close, inside Click's handler: exits as a delivered SIGTERM does (#6457).
        root.meta["apm.deferred_sigterm"] = True
        root.call_on_close(_raise_deferred_termination)
    from apm_cli.core.invocation_memo import invocation_scope

    ctx.with_resource(invocation_scope())
    ctx.obj["verbose"] = verbose
    from apm_cli.core.output_mode import (
        configure_output_mode,
        detect_output_mode,
        value_options,
    )

    raw_argv = ctx.meta.get("apm_raw_args", sys.argv[1:])
    output_mode = detect_output_mode(raw_argv, takes_value=value_options(ctx, raw_argv))
    configure_output_mode(output_mode)
    ctx.obj["output_mode"] = output_mode

    if verbose:
        # Upgrade to DEBUG when the flag is set; env-var path runs in main().
        _configure_logging(verbose=True)
    log_tls_trust_status()

    # Check for updates only for known commands; skip on invalid input to fail fast.
    # Offline verbs (discovery, the read-only inventory) must not initialize
    # caches, create ~/.apm or contact the update service.
    raw_args = ctx.meta.get("apm_raw_args", sys.argv[1:])
    discovering = (
        ctx.invoked_subcommand in _OFFLINE_VERBS
        or (ctx.invoked_subcommand == "init" and "--discover" in raw_args)
        # Read-only file provenance (#739) must not write caches either.
        or (
            ctx.invoked_subcommand in ("view", "info")
            and any(arg == "--file" or arg.startswith("--file=") for arg in raw_args)
        )
    )
    if (
        not ctx.resilient_parsing
        and not discovering
        and ctx.invoked_subcommand is not None
        and ctx.command.get_command(ctx, ctx.invoked_subcommand) is not None
    ):
        _check_and_notify_updates()
    _stop_on_unfinished_install(ctx, raw_args)


# Verbs that read project state without replaying an interrupted install (#6383).
_PROJECT_STATE_READERS = frozenset(
    {"audit", "compile", "deps", "list", "lock", "outdated", "pack", "prune", "run"}
    | {"uninstall", "view", "info", "approve", "deny", "preview"}
    | {"export-patch", "targets", "publish", "lifecycle", "doctor", "find", "profile"}
    | {"config"}  # bare ``apm config`` prints the project's apm.yml; see :func:`_stops`
    | {"unpack"}  # reads and writes its --output destination's state (#6649)
)


def _stop_on_unfinished_install(ctx: click.Context, raw_args: list[str]) -> None:
    """Stop before reading a project an interrupted ``apm install <package>`` left (#6383).

    Install and update entries replay the record themselves; a dry run never does.
    Only a record whose install is no longer running counts, and ``audit`` keeps
    reporting what it finds, with the advice as one more line.
    """
    if ctx.resilient_parsing or ctx.invoked_subcommand not in _GATED_VERBS:
        return
    cwd = os.getcwd()  # the workspaces this command reads, before any --root chdir
    # An install holding or awaiting the lifecycle lock may die while this command
    # waits for it: each lifecycle lock this command takes runs the gate again.
    ctx.meta[_LIFECYCLE_RECHECK] = lambda: _gate(ctx, raw_args, cwd, locked=True)
    _gate(ctx, raw_args, cwd, locked=False)


_GATED_VERBS = _PROJECT_STATE_READERS | {"install", "update", "policy", "marketplace"}

# The marketplace authoring commands read (``init`` and ``migrate`` rewrite) the project's
# apm.yml; the consumer ones manage the user's registry only (#6383).
_MARKETPLACE_AUTHORING = frozenset(
    {"init", "check", "outdated", "audit", "package", "migrate", "doctor"}
)

# The context key ``install.locking.lifecycle_operation`` reads once it holds the lock.
_LIFECYCLE_RECHECK = "apm.lifecycle_recheck"


class _Invocation(NamedTuple):
    """The command an invocation runs and its parameters, as Click parses them (#6383)."""

    path: tuple[str, ...]
    params: dict[str, Any]
    help: bool = False


def _gate(ctx: click.Context, raw_args: list[str], cwd: str, *, locked: bool) -> None:
    if ctx.invoked_subcommand in ("install", "update") and "--dry-run" not in raw_args:
        return  # as _stops: they replay the record; never import their module here (#6649)
    if not _may_read_marked(
        ctx.invoked_subcommand, raw_args, cwd, parse=lambda: _parse_invocation(ctx, raw_args)
    ):
        return
    invocation = _parse_invocation(ctx, raw_args) or _Invocation((ctx.invoked_subcommand,), {})
    stops = _stops(invocation)
    if stops is None or (locked and not stops):
        return
    advice = _unfinished_advice(invocation, cwd, stops=stops)
    if advice is None:
        return
    from apm_cli.utils.console import _rich_error, _rich_info

    if not stops:  # audit reports; one more line
        ctx.call_on_close(lambda: _audit_reports_unfinished(advice, _rich_info))
        return
    _rich_error(advice, symbol="error")
    if locked:
        raise SystemExit(1)
    ctx.exit(1)


def _may_read_marked(
    verb: str | None,
    raw_args: list[str],
    cwd: str,
    parse: Callable[[], _Invocation | None] | None = None,
) -> bool:
    """Whether a workspace this invocation may read is marked, before anything is parsed or
    the marker owners are imported (#6649): the current folder, the user workspace only
    when the command may read it (:func:`reads_user_workspace`), and any ``--root``,
    resolved as Click resolves it (realpath), and the folder each one's linked apm.yml
    names. ``lock`` and ``update`` find their project in an ancestor, and ``unpack``
    writes into its ``--output`` however Click is given it: the full check, which reads
    the destination only from Click's parsed value (#6649 :695).
    Cost: per probed project folder, one lstat of its apm.yml (a realpath more only for
    a link) and one lstat with no ``apm_modules``, two with one: 2-3 for a project
    command, which never probes APM home, 1-2 more with the user workspace, one realpath
    more per ``--root``; bounded by the folders the command names (the cwd and each
    explicit ``--root``), never per package. ``lock`` and ``update --dry-run`` take the
    full check instead; so does ``unpack``, at the cost of one Click parse. The user
    workspace is decided from Click's parse (*parse*, else the root group's), taken only
    when a token could name ``-g``/``--global``/``--all`` (#6342 review)."""
    if verb in ("lock", "update", "unpack"):
        return True
    import os
    from pathlib import Path

    from apm_cli.core.scope import (
        get_apm_home,
        manifest_referent_workspace,
        reads_user_workspace,
        workspace_marked,
    )

    roots = [Path(cwd)]
    params: dict[str, Any] | None = {}
    if _may_name_user_scope(raw_args):  # only a cost filter: Click decides
        invocation = parse() if parse is not None else _parse_invocation_of(verb, raw_args)
        params = None if invocation is None else invocation.params
    if reads_user_workspace(verb, params):
        roots.append(get_apm_home())  # the user workspace is APM home (get_apm_dir)
    for at, arg in enumerate(raw_args):
        given = None
        if arg.startswith("--root="):
            given = arg.partition("=")[2]
        elif arg == "--root" and at + 1 < len(raw_args):
            given = raw_args[at + 1]
        if given:  # where the command writes: a link resolved, as Click's resolve_path does
            roots.append(Path(os.path.realpath(os.path.join(cwd, given))))
    linked = [manifest_referent_workspace(root) for root in roots]  # the user's apm.yml too
    return any(workspace_marked(root) for root in [*roots, *filter(None, linked)])


def _may_name_user_scope(raw_args: list[str]) -> bool:
    """Whether any token looks like ``-g``/``--global``/``--all`` (a short cluster with ``g``)."""
    return any(
        arg in ("--global", "--all") or (arg[:1] == "-" and arg[1:2] != "-" and "g" in arg)
        for arg in raw_args
    )


def _parse_invocation_of(verb: str | None, args: list[str]) -> _Invocation | None:
    """:func:`_parse_invocation` for *verb* and its own *args*, from the root group."""
    return _parse_invocation(click.Context(cli, info_name="apm"), [verb or "", *args])


def _stops(invocation: _Invocation) -> bool | None:
    """``True`` stops the command, ``False`` adds audit's line, ``None`` skips the gate."""
    path, params = invocation.path, invocation.params
    if invocation.help or not path or path[:2] == ("deps", "update"):
        return None
    if path[0] == "policy" and path[1:2] != ("explain",):  # only explain reads installed state
        return None
    if path[0] == "marketplace" and path[1:2] and path[1] not in _MARKETPLACE_AUTHORING:
        return None
    if path[0] == "profile" and path[1:2] not in (("apply",), ("reset",)):  # these read it
        return None
    if path[0] == "config" and path[1:]:  # its subcommands read APM's global settings only
        return None
    # These entries replay the record; a dry run never does. uninstall too (G8 D, #6966):
    # a kill before its lockfile commit leaves the record, and its rerun must converge.
    if path[0] in ("install", "update", "uninstall"):
        return True if params.get("dry_run") else None
    if path[0] == "audit":  # audit reports, unless ``--strip`` rewrites files
        return bool(params.get("strip")) and not params.get("dry_run")
    return True


def _unfinished_advice(invocation: _Invocation, cwd: str, *, stops: bool) -> str | None:
    """The advice of what an interrupted install left in a workspace this command reads."""
    from pathlib import Path

    from apm_cli.install.unfinished_install import (
        candidate_workspaces,
        scope_and_root,
        unfinished_install_advice,
        workspace_marked,
    )

    # -g reads only the user workspace: no project walk, so no "Not using" warning.
    walk = not scope_and_root(invocation.params)[0]
    discovered = _discovered_project(invocation.path[0], Path(cwd)) if walk else None
    candidates = candidate_workspaces(invocation.path, invocation.params, Path(cwd), discovered)
    # One stat per workspace: APM home is read only where an install left its marker.
    candidates = [c for c in candidates if workspace_marked(c[0], c[1])]
    return next(
        (
            found
            for scope, workspace, deploys in candidates
            if (
                found := unfinished_install_advice(
                    scope, workspace, stops=stops, deploys=deploys, cwd=Path(cwd)
                )
            )
            is not None
        ),
        None,
    )


def _parse_invocation(ctx: click.Context, raw_args: list[str]) -> _Invocation | None:
    """The command *raw_args* runs, its parameters and whether it asks for help (#6383).

    Click's own parser reads them: each group's options, then the subcommand it
    resolves, down to the command whose parameters it reads. Values an option
    consumes, short-option clusters, a repeated option and ``--`` behave as for the
    command. Values stay as given: no option callback runs and no path is resolved,
    so ``--root`` is joined to the directory the command started in. ``None`` when
    Click cannot parse them.
    """
    command: click.Command = ctx.command
    args, parent, name, path = list(raw_args), None, ctx.info_name, []
    params: dict[str, Any] = {}
    try:
        while True:
            local = click.Context(
                command,
                info_name=name,
                parent=parent,
                resilient_parsing=True,
                **command.context_settings,
            )
            opts, rest, _ = command.make_parser(local).parse_args(args=list(args))
            if opts.get("help"):
                return _Invocation(tuple(path), {}, help=True)
            exposed = {param.name for param in command.get_params(local) if param.expose_value}
            # The values as given: no option callback runs, no path is resolved here. Only
            # the invoked command's own: a group's -g/--root never reaches its subcommand.
            params = {key: value for key, value in opts.items() if key in exposed}
            if not isinstance(command, click.Group) or not rest:
                break
            name, sub, args = command.resolve_command(local, rest)
            if sub is None:
                return None
            path.append(name)
            command = sub.resolved() if isinstance(sub, _LazyCommand) else sub
            parent = local
    except click.ClickException:
        return None
    return _Invocation(tuple(path), params)


def _discovered_project(verb: str | None, cwd):
    """The apm.yml ``lock`` and ``update`` find in the closest ancestor of *cwd*, else ``None``."""
    if verb not in ("lock", "update"):
        return None
    from apm_cli.commands._helpers import discover_project_manifest

    return discover_project_manifest(cwd, quiet=True)[0]  # the command warns, once


def _audit_reports_unfinished(advice: str, info) -> None:
    """Print the advice after audit's own report; a clean audit then exits 1 (#6383).

    Runs as audit's context closes, while its exit propagates: findings keep
    their exit code, but a half-applied project never passes.
    """
    info(advice, symbol="info")
    ended = sys.exc_info()[1]
    if isinstance(ended, SystemExit):
        code = ended.code
    else:
        code = getattr(ended, "exit_code", None if ended is None else 1)
    if code in (0, None):
        raise SystemExit(1)


# Register command stubs; real modules load on dispatch (see _LazyCommand).
for _name, _module, _attr, _help, _short_help, _hidden in _LAZY_COMMANDS:
    cli.add_command(
        _LazyCommand(_name, _module, _attr, _help, short_help=_short_help, hidden=_hidden),
        name=_name,
    )
for _name, _module, _attr, _help in _LAZY_ALIASES:
    cli.add_command(_LazyAliasCommand(_name, _module, _attr, _help, hidden=True), name=_name)


def _get_current_code_page() -> "Optional[int]":
    """Get current Windows console code page using WinAPI.

    Returns the code page number (e.g., 65001 for UTF-8, 950 for CP950).
    Returns None if detection fails or on non-Windows platforms.
    """
    if sys.platform != "win32":
        return None

    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        return kernel32.GetConsoleOutputCP()
    except Exception:
        return None


def _code_page_to_encoding_name(cp: int) -> str:
    """Map code page number to readable encoding name.

    Args:
        cp: Code page number (e.g., 950, 65001).

    Returns:
        Human-readable encoding name or fallback name.
    """
    cp_map = {
        65001: "UTF-8",
        950: "cp950 (Traditional Chinese)",
        936: "cp936 (Simplified Chinese)",
        932: "cp932 (Japanese)",
        949: "cp949 (Korean)",
        1252: "cp1252 (Western European)",
        1251: "cp1251 (Cyrillic)",
    }
    return cp_map.get(cp, f"cp{cp}")


def _try_switch_to_utf8() -> bool:
    """Try to switch console to UTF-8 (code page 65001).

    This function:
    1. Checks if console is already UTF-8.
    2. If not, attempts to switch using SetConsoleCP/SetConsoleOutputCP.
    3. Verifies success by re-checking the code page.

    Returns:
        True if already UTF-8 or successfully switched, False otherwise.
    """
    if sys.platform != "win32":
        return True

    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

        # Check current console code page
        current_cp = kernel32.GetConsoleOutputCP()
        if current_cp == 65001:
            return True  # Already UTF-8

        # Attempt to switch to UTF-8
        kernel32.SetConsoleOutputCP(65001)
        kernel32.SetConsoleCP(65001)

        # Verify success
        new_cp = kernel32.GetConsoleOutputCP()
        return new_cp == 65001
    except Exception:
        return False


def _warn_encoding_issue(failed_cp: int) -> None:
    """Warn user if console UTF-8 switch failed.

    Args:
        failed_cp: The code page that failed to switch from.
    """
    from apm_cli.commands._helpers import RESET, WARNING

    encoding_name = _code_page_to_encoding_name(failed_cp)
    click.echo(
        f"\n{WARNING}Warning: Console is {encoding_name}, UTF-8 switch failed.{RESET}\n",
        err=True,
    )
    click.echo(
        f"{WARNING}Display issues may occur. Suggestions:{RESET}",
        err=True,
    )
    click.echo("  - Run: chcp 65001  (if available)", err=True)
    click.echo("  - Or use: Windows Terminal or VS Code terminal\n", err=True)


def _configure_encoding() -> None:
    """Configure stdout/stderr for full Unicode on Windows.

    The default Windows console encoding (cp1252 or cp950) cannot represent many
    Unicode characters used in APM output (box-drawing, check marks, arrows, etc.).

    This function:
    1. Attempts to switch console to UTF-8 (code page 65001) via WinAPI.
    2. Sets ``PYTHONIOENCODING`` for child processes.
    3. Reconfigures Python text-mode streams to UTF-8.
    4. Only warns if UTF-8 switch fails.

    On non-Windows platforms this is a no-op.
    """
    if sys.platform != "win32":
        return

    # 1. Try to switch console to UTF-8
    utf8_success = _try_switch_to_utf8()

    # 2. Help child processes / pipes default to UTF-8
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    # 3. Reconfigure Python streams to UTF-8
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                try:  # noqa: SIM105
                    stream.reconfigure(encoding="utf-8", errors="backslashreplace")
                except Exception:
                    pass

    # 4. Warn only if UTF-8 switch failed
    if not utf8_success:
        current_cp = _get_current_code_page()
        if current_cp and current_cp != 65001:
            _warn_encoding_issue(current_cp)


def _stop_credential_children() -> None:
    """Stop every live git credential tree (worker threads' too) before an interrupt unwinds.

    Those children run in their own sessions, so the terminal's Ctrl+C never
    reaches them (#5490). The owner is consulted only once loaded: a run that
    started no credential child has nothing to stop.
    """
    owner = sys.modules.get("apm_cli.core.token_manager")
    # Mid-import the helper may not exist yet: nothing to stop, never raise here.
    stop = getattr(owner, "stop_live_credential_children", None)
    if stop is not None:
        stop()


def _interrupt_on_sigterm(signum: int, frame: object) -> None:
    """Treat SIGTERM like Ctrl+C so rollback, residue reporting and reaping run.

    Default handling is restored first, so a second SIGTERM terminates. The
    request is recorded, so install raises the interrupt again at its next safe
    point if Python drops this one inside a finalizer (#6457).
    """
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    _stop_credential_children()
    _record_interrupt()


def _interrupt_on_sigint(signum: int, frame: object) -> None:
    """Ctrl+C interrupts at once, as Python's handler does, until a lockfile commit is durable.

    After it, Ctrl+C is recorded like SIGTERM: the command finishes with apm.yml and the
    lockfile in agreement and exits interrupted. Python's handler is restored first, so a
    second Ctrl+C stops at once (#6519).
    """
    _stop_credential_children()
    termination = sys.modules.get("apm_cli.core.termination")  # loaded by any write scope
    # Mid-import the accessor may not exist yet: nothing durable happened, interrupt at once.
    durable = getattr(termination, "commit_durable", None)
    if durable is None or not durable():
        # Recorded like SIGTERM, so an interrupt Python drops inside a weakref callback
        # or finalizer is raised again at the next safe point (#7235).
        _record_interrupt()
        return
    signal.signal(signal.SIGINT, signal.default_int_handler)
    termination.request_termination()


def _record_interrupt() -> None:
    """Record an interrupt request (SIGTERM, or Ctrl+C before a commit) and raise
    ``KeyboardInterrupt`` unless the owner defers it."""
    try:
        from apm_cli.core.termination import request_termination  # loaded on first use
    except ImportError:  # it landed mid-import of the owner: nothing durable happened yet
        # On the package, never __main__ (python -m apm_cli.cli): the owner adopts it.
        sys.modules["apm_cli"]._sigterm_before_owner = True
        raise KeyboardInterrupt from None
    request_termination()


def _quiet_dropped_interrupt(unraisable: Any) -> None:
    """A ``KeyboardInterrupt`` Python could not raise (inside a callback or finalizer)
    prints nothing: it is recorded and raised again at the next safe point (#7235)."""
    if not isinstance(getattr(unraisable, "exc_value", None), KeyboardInterrupt):
        sys.__unraisablehook__(unraisable)


def _raise_deferred_termination() -> None:
    """Raise a SIGTERM the command deferred; a process that saw none never loads the owner."""
    termination = sys.modules.get("apm_cli.core.termination")
    if termination is None and getattr(sys.modules["apm_cli"], "_sigterm_before_owner", False):
        termination = importlib.import_module("apm_cli.core.termination")  # adopts it
    if termination is not None:
        termination.raise_deferred_termination()


def _route_sigterm_to_interrupt() -> None:
    """Install :func:`_interrupt_on_sigterm` and :func:`_interrupt_on_sigint` (main thread).

    Ctrl+C is routed only while Python's own handler, or the entrypoint's early one
    (#7274), holds it: an ignored SIGINT (a background job) stays ignored.
    """
    early = getattr(sys.modules.get("apm_cli.entrypoint"), "_early_interrupt", None)
    with contextlib.suppress(ValueError, OSError, AttributeError):
        signal.signal(signal.SIGTERM, _interrupt_on_sigterm)
        current = signal.getsignal(signal.SIGINT)
        if current is signal.default_int_handler or (early is not None and current is early):
            signal.signal(signal.SIGINT, _interrupt_on_sigint)
            sys.unraisablehook = _quiet_dropped_interrupt


@contextlib.contextmanager
def _signals_blocked(signums: tuple[int, ...]):
    """Block *signums* at the OS level (POSIX) while handlers are swapped."""
    if not hasattr(signal, "pthread_sigmask"):
        yield
        return
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, signums)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def _restore_handlers(items: list[tuple[int, object]]) -> None:
    """Restore every handler even if an interrupt (delivered on another thread) raises midway."""
    if not items:
        return
    (signum, handler), rest = items[0], items[1:]
    try:
        signal.signal(signum, handler)
    finally:
        _restore_handlers(rest)


@contextlib.contextmanager
def interrupts_deferred():
    """Hold Ctrl+C and SIGTERM across a spawn whose handle must exist before an interrupt.

    A child started in its own session can be stopped only through its handle,
    and Popen returns only after the child has exec'd: an interrupt raised
    inside it leaves nothing to reap (#5303). Deferred signals are replayed, in order,
    through the saved handlers on exit. Only signals with a Python handler are
    deferred, so SIG_IGN and SIG_DFL keep their meaning; under
    ``_interrupt_on_sigterm`` a second SIGTERM still terminates at once.
    Handlers are swapped with both signals blocked, so an interrupt during the
    swap cannot leave one bound to the deferral; the spawn itself runs
    unblocked, so the child never inherits a blocked mask.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    signums = (signal.SIGINT, signal.SIGTERM)
    pending: list[int] = []
    saved: dict[int, object] = {}

    def _defer(num: int, _frame: object) -> None:
        if num in pending and saved.get(num) is _interrupt_on_sigterm:
            signal.signal(num, signal.SIG_DFL)
            signal.raise_signal(num)
        pending.append(num)

    try:
        with _signals_blocked(signums):
            for signum in signums:
                handler = signal.getsignal(signum)
                if callable(handler):
                    saved[signum] = handler
                    signal.signal(signum, _defer)
        yield
    except BaseException:
        with _signals_blocked(signums):
            _restore_handlers(list(saved.items()))
        raise
    with _signals_blocked(signums):
        _restore_handlers(list(saved.items()))
    # Every press counts: after a commit the first Ctrl+C is deferred and the next stops at once.
    for num in pending:
        signal.raise_signal(num)


def main():
    """Main entry point for the CLI."""
    from apm_cli.utils.credential_rendering import mask_process_output
    from apm_cli.utils.git_env import disable_implicit_cwd_search

    # Backstop masker for credentials in declared sources and refs.
    mask_process_output()
    # A bare program name never resolves from the working directory, in this
    # process or any APM helper child (Windows searches it before PATH).
    disable_implicit_cwd_search()
    _configure_logging()  # honours APM_LOG_LEVEL env var; --verbose upgrades in cli()
    _configure_encoding()
    _route_sigterm_to_interrupt()
    try:
        # Click glob-expands argv on Windows by default, so `--skill '*'` became
        # the current directory's file names (#4407). APM never wants that.
        cli(obj={}, windows_expand_args=False)
    except Exception as e:
        from apm_cli.commands._helpers import ERROR, RESET
        from apm_cli.utils.credential_rendering import redact_embedded_urls

        # Failure path only: the message renders through the shared redactor.
        click.echo(f"{ERROR}Error: {redact_embedded_urls(str(e))}{RESET}", err=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
