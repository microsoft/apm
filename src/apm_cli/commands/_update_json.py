"""Run ``apm update --format json``: the same update flow, observed and reported.

Scope discovery mirrors the text path, except that JSON mode refuses what
text mode forwards: with no project ``apm.yml`` (or with ``--check``) text
mode hands over to ``apm self-update``; JSON mode reports a refusal and never
updates the CLI binary.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

import click

from ..core.json_envelope import emit, reserved_stdout, safe_text, source_free_message
from ._update_report import (
    MANIFEST_NOT_FOUND,
    PROJECT_SCOPE_REQUIRED,
    SELF_UPDATE_REFUSED,
    UPDATE_FAILED,
    UpdateObserver,
    build_update_report,
    lock_rows,
    observe,
    refusal_report,
    release,
)

# ``ctx.meta`` key holding ``apm update --format`` (the option is not a parameter).
FORMAT_META = "apm_update_output_format"
# A handled failure names only its exception class in JSON; details go to stderr.
_FAILED = "apm update failed"


class JsonOutcome(click.exceptions.Exit):
    """The finished document and exit code, carried out to the reporting boundary.

    An ``Exit``, so lifecycle finalization (the generated-file marking) reads its
    exit code exactly as it reads a text run's.
    """

    def __init__(self, doc: dict, exit_code: int) -> None:
        super().__init__(exit_code)
        self.doc = doc


def _refuse(code: str, message: str) -> None:
    raise JsonOutcome(refusal_report(code, message), 1)


# A word every shell (POSIX, cmd, PowerShell) reads literally, unquoted.
_PLAIN_WORD = re.compile(r"[A-Za-z0-9_.:/-][A-Za-z0-9_.:/#@+-]*")


def _plain_words(words: Sequence[str]) -> bool:
    """Whether *words* print as typed; otherwise the remedy omits them (no quoting).

    A word the JSON sanitizer would rewrite (an absolute local path becomes
    ``[local-path]``) is not printed as typed either.
    """
    return bool(words) and all(
        _PLAIN_WORD.fullmatch(word) and safe_text(word) == word for word in words
    )


def _selection_preview(command: str, packages: Sequence[str]) -> str:
    """*command* (``apm update --dry-run ...``) narrowed to the user's selection.

    The preview repeats the selection word for word, after ``--`` when a word
    looks like an option. A selection it cannot print as typed becomes a
    ``<packages>`` placeholder: dropping it would preview, then apply, an update
    of every dependency (#6923).
    """
    verb, _, flags = command.partition(" --")
    if not _plain_words(packages):
        return f"{verb} <packages> --{flags}"
    if any(word.startswith("-") for word in packages):
        return f"{command} -- {' '.join(packages)}"
    return f"{verb} {' '.join(packages)} --{flags}"


def _resolve_scope(
    global_: bool,
    check_only: bool,
    project_manifest: Path | None,
    packages: Sequence[str] = (),
):
    """``(scope, project_root)``, or a refusal document and exit 1.

    *project_manifest* is what ``apm update`` already discovered (None when
    there is no project, or when the only manifest is at or above $HOME).
    *packages* is the user's selection; the no-project preview repeats it.
    """
    from apm_cli.core.scope import InstallScope, get_manifest_path

    if check_only:
        # Refused in every scope: --check never means "apply" in JSON output.
        _refuse(
            SELF_UPDATE_REFUSED,
            "--check forwards to 'apm self-update --check', which JSON output does not do. "
            "Use 'apm update --dry-run --format json' to preview dependency changes.",
        )
    if global_:
        manifest_path = get_manifest_path(InstallScope.USER)
        if not manifest_path.is_file():
            _refuse(MANIFEST_NOT_FOUND, "No apm.yml found in the APM user home.")
        return InstallScope.USER, manifest_path.parent
    if project_manifest is None:
        from apm_cli.core.remediation import UPDATE_JSON_PROJECT_REQUIRED

        remedy = UPDATE_JSON_PROJECT_REQUIRED
        if packages:
            remedy = remedy.with_command(_selection_preview(remedy.command, packages))
        _refuse(
            PROJECT_SCOPE_REQUIRED,
            "Cannot update: no project apm.yml found. JSON output updates dependencies only. "
            + remedy.sentence(),
        )
    return InstallScope.PROJECT, project_manifest.parent


@contextmanager
def _non_interactive() -> Iterator[None]:
    """JSON output never waits on a prompt: every prompt site sees a non-interactive run."""
    previous = os.environ.get("APM_NON_INTERACTIVE")
    os.environ["APM_NON_INTERACTIVE"] = "1"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("APM_NON_INTERACTIVE", None)
        else:
            os.environ["APM_NON_INTERACTIVE"] = previous


def json_failure_boundary(command: Callable[..., None]) -> Callable[..., None]:
    """The one place a JSON ``apm update`` reserves stdout and writes its document.

    Sits outside ``serialized_lifecycle``: stdout is reserved around lock
    acquisition and the whole command, so a lock notice or any stray output
    goes to stderr, and a busy or refused lock still produces ``update-failed``.
    The document is written once, after stdout is restored. Text mode and click
    usage errors pass through unchanged.
    """

    @wraps(command)
    def wrapped(ctx: click.Context, *args, **kwargs) -> None:
        if ctx.meta.get(FORMAT_META, "text").lower() != "json":
            command(ctx, *args, **kwargs)
            return
        with reserved_stdout():
            outcome = _json_outcome(command, ctx, *args, **kwargs)
        emit(outcome.doc)
        if outcome.exit_code:
            sys.exit(outcome.exit_code)

    return wrapped


def _json_outcome(command: Callable[..., None], ctx: click.Context, *args, **kwargs) -> JsonOutcome:
    try:
        command(ctx, *args, **kwargs)
    except JsonOutcome as outcome:
        return outcome
    except click.UsageError:
        raise
    except click.ClickException as exc:
        message = source_free_message(_FAILED, exc)
        print(f"[x] {message}", file=sys.stderr)
        return JsonOutcome(refusal_report(UPDATE_FAILED, message), exc.exit_code or 1)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) and exc.code else 1
        return JsonOutcome(refusal_report(UPDATE_FAILED, "apm update failed."), code)
    except Exception as exc:
        failure = source_free_message(_FAILED, exc)
        print(f"[x] {failure}", file=sys.stderr)
        return JsonOutcome(refusal_report(UPDATE_FAILED, failure), 1)
    return JsonOutcome(refusal_report(UPDATE_FAILED, "apm update produced no report."), 1)


def _read_lock_rows(project_root: Path) -> dict | None:
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    try:
        return lock_rows(LockFile.read(get_lockfile_path(project_root)))
    except Exception:
        return None


def run_update_json(
    *,
    run: Callable[..., None],
    project_manifest: Path | None,
    global_: bool,
    check_only: bool,
    options: dict,
) -> None:
    """Run the update flow once; raise its report and text-mode exit as ``JsonOutcome``.

    *options* are the keyword arguments of the text flow (``_run_dep_update``)
    other than scope and project root, passed through unchanged.
    """
    scope, project_root = _resolve_scope(
        global_, check_only, project_manifest, options.get("packages") or ()
    )
    observer = UpdateObserver(lock_before=_read_lock_rows(project_root) or {})
    token = observe(observer)
    exit_code = 0
    try:
        with _non_interactive():
            try:
                run(project_root=project_root, scope=scope, **options)
            except SystemExit as exc:
                exit_code = exc.code if isinstance(exc.code, int) else 1
            except click.UsageError:
                raise
            except click.ClickException as exc:
                # A handled refusal (for example an unsupported lockfile) is a report;
                # stderr carries the same shared-formatter message, never the raw text.
                observer.refusal = (UPDATE_FAILED, source_free_message(_FAILED, exc))
                print(f"[x] {observer.refusal[1]}", file=sys.stderr)
                exit_code = exc.exit_code
            except Exception as exc:
                # An unexpected failure still yields one document, named by its class.
                print(f"[x] {source_free_message(_FAILED, exc)}", file=sys.stderr)
                exit_code = 1
    finally:
        release(token)
    doc, exit_code = build_update_report(
        observer,
        scope="user" if global_ else "project",
        selected=tuple(options.get("packages", ())),
        dry_run=bool(options.get("dry_run")),
        assume_yes=bool(options.get("assume_yes")),
        exit_code=exit_code,
        lock_after=_read_lock_rows(project_root),
    )
    raise JsonOutcome(doc, exit_code)
