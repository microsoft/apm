"""APM compile watch mode."""

from __future__ import annotations

import os
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.remediation import (
    PROJECT_MANIFEST_MISSING,
)
from apm_cli.core.scope import manifest_file
from apm_cli.core.termination import note_interrupt_handled

from ...compilation import AgentsCompiler, CompilationConfig
from ...constants import AGENTS_MD_FILENAME, APM_DIR, APM_YML_FILENAME
from ...core.command_logger import CommandLogger
from ...install.locking import lifecycle_operation, lifecycle_recheck
from ...primitives.discovery import PRIMITIVE_SUFFIXES, clear_discovery_cache
from ...utils import perf_stats
from .staging import report_staged_hash_drift

# Skill modules use a fixed filename (``SKILL.md``) rather than a suffix
# pattern, so the watcher checks basename equality in addition to the
# suffix membership test below.
_SKILL_FILENAME = "SKILL.md"

if TYPE_CHECKING:
    from ...core.target_detection import CompileTargetType


def _format_target_label(
    effective_target: CompileTargetType | None,
    target_label_user: str | list[str] | None,
    target_label_config: str | list[str] | None,
) -> str | None:
    """Render a one-shot-parity 'Compiling for ...' label for the watch path.

    Mirrors the family-aware label the one-shot compile path emits so the
    user sees the same string in watch mode (#1345).
    """
    from ...core.target_detection import (
        get_target_description,
        should_compile_agents_md,
        should_compile_claude_md,
        should_compile_gemini_md,
    )

    if isinstance(effective_target, frozenset):
        if isinstance(target_label_user, list):
            source = f"--target {','.join(target_label_user)}"
        elif isinstance(target_label_config, list):
            source = f"apm.yml target: [{', '.join(target_label_config)}]"
        else:
            source = "multi-target"
        parts = []
        if should_compile_agents_md(effective_target):
            parts.append("AGENTS.md")
        if should_compile_claude_md(effective_target):
            parts.append("CLAUDE.md")
        if should_compile_gemini_md(effective_target):
            parts.append("GEMINI.md")
        return f"Compiling for {' + '.join(parts)} ({source})"
    if effective_target is None:
        return None
    return f"Compiling for {get_target_description(effective_target)}"


def _report_retained_watch_outputs(
    logger: CommandLogger,
    result: Any,
    *,
    dry_run: bool,
) -> bool:
    """Render protected root outcomes and returned warnings in watch mode."""
    from ...compilation.root_context_protection import is_agents_md_protection_note

    for warning in getattr(result, "warnings", ()):
        if is_agents_md_protection_note(warning):
            logger.progress(warning, symbol="info")
        else:
            logger.warning(warning)
    if not result.success:
        return False
    stats = getattr(result, "stats", {}) or {}
    protected_count = int(stats.get("root_context_files_protected", 0) or 0)
    if not protected_count:
        return False
    noun = "file" if protected_count == 1 else "files"
    agents_generated = int(
        stats.get(
            "agents_files_generated",
            stats.get("agents_files_written", 0),
        )
        or 0
    )
    generated_count = agents_generated + sum(
        int(stats.get(key, 0) or 0)
        for key in (
            "claude_files_written",
            "gemini_files_written",
            "copilot_root_instructions_written",
        )
    )
    output_noun = "file" if generated_count == 1 else "files"
    if dry_run:
        generated_note = (
            f"Would generate {generated_count} other output {output_noun} and "
            if generated_count
            else "Would "
        )
        logger.progress(
            f"{generated_note}retain {protected_count} hand-authored context {noun}; "
            "no files written.",
            symbol="info",
        )
        return True
    generated_note = (
        f" generated {generated_count} other output {output_noun};" if generated_count else ""
    )
    logger.progress(
        f"Compilation completed;{generated_note} retained {protected_count} "
        f"hand-authored context {noun}.",
        symbol="info",
    )
    return True


_PERSONAL_TARGET = (
    "--target names a harness outside 'targets:' in apm.yml now, so this rebuild "
    "is skipped and the team files stay as they are"
)


def _turned_personal(cli_target: str | list[str] | None) -> bool:
    """Whether ``--target`` now names a harness outside apm.yml's ``targets:``.

    Judged under each compile's lifecycle lock: a ``targets remove`` can land
    during a watch session, and its harness is then deployed for you only.
    """
    if cli_target is None:
        return False
    from .cli import _team_compile_target

    return _team_compile_target(cli_target, Path(".")) != (cli_target, False)


class APMFileHandler:
    """Watchdog file-system handler that recompiles APM context on edits.

    Defined at module scope (rather than inside ``_watch_mode``) so unit
    tests can instantiate it without spinning up a watchdog ``Observer``
    -- the regression for #1345 lives entirely in the ``from_apm_yml``
    call site this class owns.
    """

    def __init__(
        self,
        output: str,
        chatmode: str | None,
        no_links: bool,
        dry_run: bool,
        logger: CommandLogger,
        effective_target: CompileTargetType | None = None,
        cli_target: str | list[str] | None = None,
        root: str | Path | None = None,
    ) -> None:
        self.output = output
        self.chatmode = chatmode
        self.no_links = no_links
        self.dry_run = dry_run
        self.logger = logger
        self.effective_target = effective_target
        # Raw --target CLI argument retained so ``_recompile`` can
        # re-run :func:`_resolve_effective_target` against the
        # current apm.yml on every recompile, letting mid-session
        # ``targets:`` edits take effect on the next file event.
        self.cli_target = cli_target
        self.last_compile = 0.0
        self.debounce_delay = 1.0  # 1 second debounce
        self.reported_failure: tuple[int, int, int] | None = None
        self.empty_recheck: threading.Timer | None = None
        self._empty_rechecks: dict[str, threading.Timer] = {}
        self._empty_recheck_tokens: dict[str, object] = {}
        self._pending_empty: set[str] = set()
        self._in_flight_signatures: dict[str, tuple[tuple[int, int, int] | None, object]] = {}
        self._pending_lock = threading.Lock()
        self.rebuilding = threading.Lock()
        self._missing_manifest_warned = False
        self.root = Path(root).resolve() if root is not None else None
        # The observer thread has no Click context: keep the command's reader gate (#6383).
        self.recheck = lifecycle_recheck()

    def on_modified(self, event: Any) -> None:
        self._arrived(event, getattr(event, "src_path", ""))

    def on_created(self, event: Any) -> None:
        # A new primitive, or an editor that saves by writing a fresh file (#7557).
        self._arrived(event, getattr(event, "src_path", ""))

    def on_moved(self, event: Any) -> None:
        # An atomic save renames a temp file onto the target: judge where it landed (#7557).
        dest_path = getattr(event, "dest_path", "")
        src_path = getattr(event, "src_path", "")
        if (
            self._is_root_manifest(src_path)
            and not os.path.lexists(src_path)
            and not getattr(event, "is_directory", False)
            and not self._is_root_manifest(dest_path)
        ):
            self._warn_missing_manifest(src_path)
            return
        self._arrived(event, dest_path)

    def _arrived(self, event: Any, path: str) -> None:
        # A path already gone again (a file moved away, as some platforms report it)
        # carries no save to rebuild from.
        if not path or getattr(event, "is_directory", False):
            return
        if os.path.lexists(path):
            if self._is_root_manifest(path):
                self._missing_manifest_warned = False
            self._changed(event, path)
            return
        if self._is_root_manifest(path):
            self._warn_missing_manifest(path)

    def _is_root_manifest(self, path: str) -> bool:
        """Return True when *path* is the watched project's root apm.yml."""
        if not _is_manifest_path(path):
            return False
        if self.root is None:
            return True
        # Resolve only the parent directory so a symlinked apm.yml keeps its root path.
        return manifest_file(Path(path).parent.resolve()) == manifest_file(self.root)

    def _warn_missing_manifest(self, path: str) -> None:
        """Warn once per disappearance when apm.yml is moved away or missing (#7833)."""
        if not self._missing_manifest_warned:
            self._missing_manifest_warned = True
            self.logger.warning(f"Manifest missing, skipping rebuild: {path}")

    def _changed(self, event: Any, src_path: str) -> None:
        """One filter, debounce and rebuild for every event that leaves *src_path* changed."""
        if getattr(event, "is_directory", False):
            return
        # Smart filter: recompile only when the changed file is an APM
        # primitive (matches one of LOCAL_PRIMITIVE_PATTERNS' suffixes, a
        # SKILL.md basename, or the project manifest). Generic .md edits
        # (README, CHANGELOG, AGENTS output) never affect compile output
        # and would otherwise trigger a full discovery walk on every
        # save. See #1533 follow-up.
        basename = os.path.basename(src_path)
        is_manifest = self._is_root_manifest(src_path)
        is_skill = basename == _SKILL_FILENAME
        is_primitive = any(src_path.endswith(suffix) for suffix in PRIMITIVE_SUFFIXES)
        if not is_manifest and not is_primitive and not is_skill:
            # Leave a verbose breadcrumb so --verbose watch sessions can
            # see why an edit produced no recompile. Silent at default.
            if src_path:
                self.logger.verbose_detail(f"Skipping non-primitive change: {basename}")
            return
        with self._pending_lock:
            saved = _save_signature(src_path)
            entry = self._in_flight_signatures.get(src_path)
            if entry is not None and entry[0] == saved:
                return
            if saved is not None and saved[2] == 0:
                # An editor's truncate, mid-save: the write that completes it rebuilds (#7520, #7978);
                # still empty when the debounce window ends, it is judged as main judges it.
                self.logger.verbose_detail(f"Skipping {basename} mid-save (empty)")
                self._pending_empty.add(src_path)
                self._recheck_when_settled(src_path, saved)
                return
            current_time = time.time()
            if current_time - self.last_compile < self.debounce_delay:
                return
            self._clear_pending_recheck(src_path)
            token = object()
            self._in_flight_signatures[src_path] = (saved, token)
            self.last_compile = current_time
        self._recompile_with_reservation(src_path, token)

    def _clear_pending_recheck(self, src_path: str) -> None:
        self._pending_empty.discard(src_path)
        self._empty_recheck_tokens.pop(src_path, None)
        previous = self._empty_rechecks.pop(src_path, None)
        if previous is not None:
            previous.cancel()

    def _recheck_when_settled(self, src_path: str, saved: tuple[int, int, int]) -> None:
        """One deferred re-check per path at the end of the debounce window."""
        previous = self._empty_rechecks.pop(src_path, None)
        if previous is not None:
            previous.cancel()
        token = object()
        self._empty_recheck_tokens[src_path] = token
        timer = threading.Timer(
            self.debounce_delay, self._rebuild_if_unchanged, (src_path, saved, token)
        )
        timer.daemon = True
        self._empty_rechecks[src_path] = timer
        self.empty_recheck = timer
        timer.start()

    def _rebuild_if_unchanged(
        self, src_path: str, saved: tuple[int, int, int], token: object | None = None
    ) -> None:
        with self._pending_lock:
            if token is not None and self._empty_recheck_tokens.get(src_path) is not token:
                return  # a newer event re-armed or cleared this path before acquiring the lock
            self._empty_rechecks.pop(src_path, None)
            self._empty_recheck_tokens.pop(src_path, None)
            still_pending = src_path in self._pending_empty
            self._pending_empty.discard(src_path)
            current = _save_signature(src_path)
            if current is None:
                return  # file vanished or moved away before the timer settled
            if current != saved and not still_pending:
                return  # a later write completed the save, and its own event rebuilt it
            entry = self._in_flight_signatures.get(src_path)
            if entry is not None and entry[0] == current:
                return
            token = object()
            self._in_flight_signatures[src_path] = (current, token)
            self.last_compile = time.time()
        self._recompile_with_reservation(src_path, token)

    def _recompile_with_reservation(self, changed_file: str, token: object) -> None:
        try:
            self._recompile(changed_file)
        finally:
            with self._pending_lock:
                entry = self._in_flight_signatures.get(changed_file)
                if entry is not None and entry[1] is token:
                    self._in_flight_signatures.pop(changed_file, None)

    def _recompile(self, changed_file: str) -> None:
        """Recompile after a file change, honoring the resolved target."""
        with self.rebuilding:  # the observer and a settled re-check never rebuild at once
            read = _save_signature(changed_file)
            try:
                if self.dry_run and self.recheck is not None:
                    self.recheck()  # a dry run takes no lock, but reads only a finished install
                operation = nullcontext() if self.dry_run else lifecycle_operation(self.recheck)
                with operation:
                    self._recompile_locked(changed_file)
            except SystemExit:
                return  # an interrupted install: the gate said so; the next change tries again
            except Exception as e:
                self._report_failure(changed_file, read, e)
                return
            self.reported_failure = None

    def _report_failure(
        self, changed_file: str, read: tuple[int, int, int] | None, error: Exception
    ) -> None:
        """Report a failed rebuild once per save, never for a read a later write superseded."""
        # A failed rebuild (apm.yml read mid-save) gives the debounce slot back, so the
        # save's completing event rebuilds instead of being dropped (#7520).
        self.last_compile = 0.0
        if _save_signature(changed_file) != read:
            return  # superseded: the file changed again, its own event rebuilds
        if read is not None and read == self.reported_failure:
            return  # the same save's second event (a truncate raises two)
        self.reported_failure = read
        self.logger.error(f"Error during recompilation: {error}")

    def _recompile_locked(self, changed_file: str) -> None:
        """Run one watch recompilation while holding the lifecycle lock."""
        self.logger.progress(f"File changed: {changed_file}", symbol="eyes")
        self.logger.progress("Recompiling...", symbol="gear")
        clear_discovery_cache()
        if os.path.basename(changed_file) == APM_YML_FILENAME:
            from ...models.apm_package import invalidate_apm_yml_cache_entry

            # Every read below, _turned_personal included, judges the edit (#7468).
            invalidate_apm_yml_cache_entry(Path(changed_file))
        from ...install.checkout_listing import forget_checkout_listing

        forget_checkout_listing()  # the edit may have added files git lists (#7446)
        if _turned_personal(self.cli_target):
            self.logger.warning(_PERSONAL_TARGET)
            return

        effective_target = self.effective_target
        if os.path.basename(changed_file) == APM_YML_FILENAME:
            from .cli import _resolve_effective_target

            effective_target, _reason, _config_target = _resolve_effective_target(self.cli_target)
            self.effective_target = effective_target

        config = CompilationConfig.from_apm_yml(
            output_path=self.output if self.output != AGENTS_MD_FILENAME else None,
            chatmode=self.chatmode,
            resolve_links=not self.no_links if self.no_links else None,
            dry_run=self.dry_run,
            target=effective_target,
        )
        from .cli import _dependency_policy_allows, _forget_compile_policy

        # Policy or installed packages can change during a watch session.
        _forget_compile_policy(self.logger)
        if not _dependency_policy_allows(self.logger, [Path(".")]):
            return
        from .target_policy import compile_target_policy_allows

        # The edit may add a target the org policy refuses: skip this rebuild (#7468).
        if not compile_target_policy_allows(self.logger, self.cli_target, Path("."), rebuild=True):
            return
        report_staged_hash_drift(self.logger, Path("."))
        result = AgentsCompiler(".").compile(config, logger=self.logger)
        retained_outputs = _report_retained_watch_outputs(
            self.logger,
            result,
            dry_run=self.dry_run,
        )

        if result.success:
            if retained_outputs:
                pass
            elif self.dry_run:
                self.logger.success("Recompilation successful (dry run)", symbol="sparkles")
            else:
                self.logger.success(f"Recompiled to {result.output_path}", symbol="sparkles")
            return
        self.logger.error("Recompilation failed")
        for error in result.errors:
            self.logger.error(f"  {error}")


def _is_manifest_path(path: str) -> bool:
    """Return True when *path* has the project manifest basename."""
    return bool(path) and os.path.basename(path) == APM_YML_FILENAME


def _save_signature(path: str) -> tuple[int, int, int] | None:
    """Which save of *path* a rebuild reads: its inode, mtime and size, or None if gone."""
    try:
        status = os.stat(path)
    except OSError:
        return None
    return (status.st_ino, status.st_mtime_ns, status.st_size)


def _watch_mode(
    output: str,
    chatmode: str | None,
    no_links: bool,
    dry_run: bool,
    verbose: bool = False,
    effective_target: CompileTargetType | None = None,
    target_label_user: str | list[str] | None = None,
    target_label_config: str | list[str] | None = None,
    cli_target: str | list[str] | None = None,
    entry_logger: CommandLogger | None = None,
) -> None:
    """Watch for changes in .apm/ directories and auto-recompile.

    ``effective_target`` is the compiler-understood target resolved by
    :func:`apm_cli.commands.compile.cli._resolve_effective_target` (the
    same resolver the one-shot path uses) and is forwarded as ``target=``
    into the initial compile so the startup label matches the one-shot
    path (#1345).

    ``cli_target`` is the raw ``--target`` argument; recompiles re-run
    the resolver against the current apm.yml so mid-session edits to
    ``targets:`` take effect on the next file event without restarting
    the watcher.
    """
    logger = CommandLogger("compile-watch", verbose=verbose, dry_run=dry_run)
    if entry_logger is not None:
        from .target_policy import carry_policy_warnings

        carry_policy_warnings(entry_logger, logger)  # the entry check already warned

    try:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        # Adapt the test-friendly module-level handler to watchdog's
        # FileSystemEventHandler base so Observer.schedule() accepts it.
        class _WatchdogAdapter(APMFileHandler, FileSystemEventHandler):
            pass

        event_handler = _WatchdogAdapter(
            output,
            chatmode,
            no_links,
            dry_run,
            logger,
            effective_target=effective_target,
            cli_target=cli_target,
            root=Path("."),
        )
        observer = Observer()

        watch_paths = []

        if Path(APM_DIR).exists():
            observer.schedule(event_handler, APM_DIR, recursive=True)
            watch_paths.append(f"{APM_DIR}/")

        if Path(".github/instructions").exists():
            observer.schedule(event_handler, ".github/instructions", recursive=True)
            watch_paths.append(".github/instructions/")

        if Path(".github/agents").exists():
            observer.schedule(event_handler, ".github/agents", recursive=True)
            watch_paths.append(".github/agents/")

        if manifest_file(Path(".")).exists():
            observer.schedule(event_handler, ".", recursive=False)
            watch_paths.append(APM_YML_FILENAME)

        if not watch_paths:
            logger.warning("No APM directories found to watch")
            logger.progress(PROJECT_MANIFEST_MISSING.sentence())
            return

        observer.start()
        logger.progress(f" Watching for changes in: {', '.join(watch_paths)}", symbol="eyes")
        logger.progress("Press Ctrl+C to stop watching...", symbol="info")

        # Surface the same family-aware label the one-shot path prints so
        # users see at-a-glance which AGENTS / CLAUDE / GEMINI files watch
        # mode will (re)write (#1345).
        label = _format_target_label(effective_target, target_label_user, target_label_config)
        if label:
            logger.progress(label, symbol="gear")

        logger.progress("Performing initial compilation...", symbol="gear")

        # Watch mode is a long-lived process. Reset both the discovery
        # cache and perf counters on entry so neither carries state from
        # a sibling REPL/test run sharing this Python process.
        clear_discovery_cache()
        perf_stats.reset()

        operation = nullcontext() if dry_run else lifecycle_operation()
        with operation:
            if _turned_personal(cli_target):
                raise ValueError(
                    "--watch compiles the team's targets only: --target names a harness "
                    "outside 'targets:' in apm.yml"
                )
            from .target_policy import compile_target_policy_allows

            # Judged again under the lock, right before the first render (#7468).
            if not compile_target_policy_allows(logger, cli_target, Path(".")):
                import sys

                sys.exit(1)
            config = CompilationConfig.from_apm_yml(
                output_path=output if output != AGENTS_MD_FILENAME else None,
                chatmode=chatmode,
                resolve_links=not no_links if no_links else None,
                dry_run=dry_run,
                target=effective_target,
            )
            report_staged_hash_drift(logger, Path("."))
            result = AgentsCompiler(".").compile(config)
        retained_outputs = _report_retained_watch_outputs(logger, result, dry_run=dry_run)

        # NOTE: render_summary moved to the Ctrl+C teardown below so the
        # watch session emits ONE aggregate perf block at exit instead of
        # spamming a 5-6 line block after every recompile.

        if result.success:
            if retained_outputs:
                pass
            elif dry_run:
                logger.success("Initial compilation successful (dry run)", symbol="sparkles")
            else:
                logger.success(
                    f"Initial compilation complete: {result.output_path}",
                    symbol="sparkles",
                )
        else:
            logger.error("Initial compilation failed")
            for error in result.errors:
                logger.error(f"  [x] {error}")

        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            note_interrupt_handled()  # the stop request is served: exit as today (#6457)
            observer.stop()
            logger.progress("Stopped watching for changes", symbol="info")
            # Render aggregate perf counters accumulated across the
            # session. Reset once at watch start (above), so this summary
            # covers initial compile + every subsequent recompile.
            perf_stats.render_summary(logger, project_root=".")

        observer.join()

    except ImportError:
        logger.error("Watch mode requires the 'watchdog' library")
        logger.progress("Install it with: uv pip install watchdog")
        logger.progress("Or reinstall APM: uv pip install -e . (from the apm directory)")
        import sys

        sys.exit(1)
    except Exception as e:
        logger.error(f"Error in watch mode: {e}")
        import sys

        sys.exit(1)
