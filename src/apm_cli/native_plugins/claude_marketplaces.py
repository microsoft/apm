"""Claude Code's user-level marketplace registry for project-scope plugins (#5176).

A project declares its native plugins under a relative marketplace path
(``./.agents/plugins``) so every clone agrees. Claude Code loads a plugin's
skills and hooks in a session only for marketplaces listed in its user-level
``plugins/known_marketplaces.json``; it adds a project's marketplace there
itself only after a first session, so that first session (any CI run,
``claude -p``, a fresh clone) loads the plugin's MCP server but not its skills
or hooks. ``apm install`` therefore lists the project marketplace there with
the installing checkout's absolute path, per machine.

The registry is user-level state, so APM only writes an entry it owns for this
checkout: it adds the entry when none exists under the name, keeps an entry
that already names this checkout as is, and keeps any other entry (another
clone or worktree, or Claude's own) unchanged with a warning. A write keeps
every other entry's content; the file itself is re-serialized. The name is the
one the committed lock or catalog records, so a fork, mirror or local-path
clone, whose ``origin`` derives another name, lists the team's marketplace too
(#6609); Claude Code would list that same name itself after a first session.
APM records each entry it wrote in a receipt under
``$APM_HOME``, so it removes only an entry it wrote that still names the same
root. A linked registry location, an unreadable registry or receipt, or an
unusable ``CLAUDE_CONFIG_DIR`` is left alone with a warning, never failing the
install that already committed the project's declaration.
"""

from __future__ import annotations

import copy
import json
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from apm_cli.utils.diagnostics import printable_ascii_text

_RECEIPT_NAME = "claude-known-marketplaces.json"
_PROJECT_MARKETPLACE = re.compile(r"^apm-p-[0-9a-f]{8}$")

WORKTREE_NOTICE = (
    "This checkout is a git worktree: Claude Code may load the main checkout's copy of "
    "its native plugins (anthropics/claude-code#111812). See "
    "https://microsoft.github.io/apm/consumer/install-plugins/#known-gaps"
)


class _Skip(Exception):
    """The registry or receipt cannot be used; the message says why."""


def _claude_root() -> Path:
    from apm_cli.integration.targets import resolve_user_root
    from apm_cli.native_plugins.scopes import CLAUDE

    return resolve_user_root(CLAUDE)


def known_marketplaces_path() -> Path:
    """Claude's marketplace registry, under ``CLAUDE_CONFIG_DIR`` (default ``~/.claude``).

    Raises ``ValueError`` for a non-absolute ``CLAUDE_CONFIG_DIR``.
    """
    return _claude_root() / "plugins" / "known_marketplaces.json"


def _registry() -> Path:
    """The registry path to write, refusing any linked component (the MCP user-config policy)."""
    path = _claude_root() / "plugins" / "known_marketplaces.json"
    _refuse_linked(path, path.parents[1])
    return path


def _receipt_path() -> Path:
    from apm_cli.core.scope import get_apm_home

    return get_apm_home() / _RECEIPT_NAME


def _text(value: Any) -> str:
    return printable_ascii_text(str(value))


def _regular_bytes(path: Path) -> bytes:
    """Read *path* only as a regular file: a FIFO or device never blocks the read."""
    from apm_cli.utils.path_security import open_regular_file

    with open_regular_file(path) as handle:
        return handle.read()


def _read_registry() -> tuple[Path, dict[str, Any]]:
    registry = known_marketplaces_path()
    return registry, _read_shared(registry)[1]


_REGISTRY_MEMO = "claude-known-marketplaces"


def _read_shared(path: Path) -> tuple[bytes | None, dict[str, Any]]:
    """:func:`_read` once per invocation for the read-only registry lookups (#6431).

    The fast path's replay check and the full install it falls back to run in one
    invocation scope and share this snapshot; each caller gets its own copy of the
    object. Outside a scope (direct API callers) every call reads the file. An
    unusable registry is never memoized; :func:`_merge` keeps its own reads for its
    compare-and-swap and drops the snapshot whenever it returns, published or not.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_REGISTRY_MEMO)
    if memo is None:
        return _read(path)
    key = os.path.abspath(path)
    if key not in memo:
        memo[key] = _read(path)
    raw, data = memo[key]
    return raw, copy.deepcopy(data)


def _forget_shared(path: Path) -> None:
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_REGISTRY_MEMO)
    if memo is not None:
        memo.pop(os.path.abspath(path), None)


def _read(path: Path) -> tuple[bytes | None, dict[str, Any]]:
    """``(raw bytes, object)``: ``(None, {})`` when absent; ``_Skip`` when unusable."""
    try:
        raw = _regular_bytes(path)
    except FileNotFoundError:
        return None, {}
    except OSError as exc:
        raise _Skip(f"{_text(path)} cannot be read ({_text(exc)})") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _Skip(f"{_text(path)} is not valid JSON") from exc
    if not isinstance(data, dict):
        raise _Skip(f"{_text(path)} does not hold a JSON object")
    return raw, data


def _refuse_linked(path: Path, root: Path) -> None:
    from apm_cli.utils.path_security import user_config_crosses_link

    if user_config_crosses_link(path, root):
        raise _Skip(f"{_text(path)} is, or is reached through, a symbolic link")


def _merge(
    path: Path,
    change: Callable[[dict[str, Any]], bool],
    *,
    root: Path,
    mode: int | None = None,
) -> bool:
    """Apply *change* to the document at *path*; return whether APM published it.

    *change* edits the object in place and returns whether it changed. The
    candidate is staged first and the file compared right before the atomic
    replace; if another writer (Claude Code) changed it meanwhile, the merge is
    redone once on the new content, else skipped and the staged file removed.
    """
    try:
        return _merge_once_or_twice(path, change, root=root, mode=mode)
    finally:
        # It read the file afresh: later lookups in this invocation see that document,
        # whether it published or found another writer's entry (#6431).
        _forget_shared(path)


def _merge_once_or_twice(
    path: Path,
    change: Callable[[dict[str, Any]], bool],
    *,
    root: Path,
    mode: int | None,
) -> bool:
    from apm_cli.utils.atomic_io import atomic_write_text, umask_file_mode

    for _attempt in range(2):
        raw, data = _read(path)
        if not change(data):
            return False
        if path.exists() and not os.access(path, os.W_OK):
            raise _Skip(f"{_text(path)} is read-only")
        path.parent.mkdir(parents=True, exist_ok=True)

        def unchanged(raw: bytes | None = raw) -> bool:
            # Checked again after staging: a directory linked meanwhile is never published to.
            _refuse_linked(path, root)
            return _read(path)[0] == raw

        if atomic_write_text(
            path,
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            new_file_mode=umask_file_mode(path) if mode is None else mode,
            file_mode=mode,
            normalize_line_endings=False,
            temp_prefix=".apm-",
            temp_suffix=".tmp",
            before_publish=unchanged,
        ):
            return True
    raise _Skip(f"{_text(path)} kept changing while APM updated it")


def _registered_path(entry: Any) -> Any:
    source = entry.get("source") if isinstance(entry, dict) else None
    return source.get("path") if isinstance(source, dict) else None


def _receipt_key(registry: Path, name: str) -> str:
    return f"{name}@{registry.absolute()}"


def _owned() -> dict[str, dict[str, str]]:
    """APM's receipt of the entries it wrote; ``_Skip`` when unreadable (never ``{}``).

    One record per registry file and marketplace name, naming the root, so
    installs under several Claude profiles each keep their own record.
    """
    _raw, data = _read(_receipt_path())
    entries = data.get("entries", {})
    if not isinstance(entries, dict):
        raise _Skip(f"{_text(_receipt_path())} has no entries object")
    return {k: v for k, v in entries.items() if isinstance(v, dict)}


def _record(key: str, record: dict[str, str] | None) -> None:
    """Add (or, with ``None``, drop) one receipt record, leaving every other one."""
    path = _receipt_path()

    def change(data: dict[str, Any]) -> bool:
        entries = data.setdefault("entries", {})
        data["version"] = 3
        if not isinstance(entries, dict):
            raise _Skip(f"{_text(path)} has no entries object")
        if record is None:
            return entries.pop(key, None) is not None
        if entries.get(key) == record:
            return False
        entries[key] = record
        return True

    # The receipt names the user's checkouts and profiles: readable by the owner only.
    _merge(path, change, root=path.parent, mode=0o600)
    if record is None and path.exists() and not _owned():
        path.unlink()


def _claude_trust_file() -> Path:
    """Claude Code's user config: ``$CLAUDE_CONFIG_DIR/.claude.json``, else ``~/.claude.json``."""
    from apm_cli.integration.targets import configured_user_root
    from apm_cli.native_plugins.scopes import CLAUDE

    configured = configured_user_root(CLAUDE)
    return (configured if configured is not None else Path.home()) / ".claude.json"


def claude_trusts(checkout: Path) -> bool:
    """Whether Claude Code has recorded folder trust for exactly *checkout*.

    Read only and never through a link: ``projects["<abs checkout>"]
    .hasTrustDialogAccepted`` must be ``true``. A missing, unreadable or linked
    file, or one in any other shape, counts as untrusted.
    """
    from apm_cli.utils.path_security import user_config_crosses_link

    path = _claude_trust_file()
    if user_config_crosses_link(path, path.parent):
        return False
    try:
        data = json.loads(_regular_bytes(path).decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        return False
    # Claude Code keys projects by the checkout path; on Windows with forward slashes.
    for key in dict.fromkeys((str(checkout), checkout.as_posix())):
        entry = projects.get(key)
        if isinstance(entry, dict) and entry.get("hasTrustDialogAccepted") is True:
            return True
    return False


def register_project_marketplace(
    name: str,
    root: Path,
    logger: Any = None,
    fingerprints: Mapping[str, str] | None = None,
) -> None:
    """List project marketplace *name* in Claude's registry at absolute *root*.

    Only adds an entry: one already under *name* (this checkout's, another
    clone's or worktree's, or Claude's own) is kept unchanged, with a warning
    when it names another root (:func:`shared_marketplace_report`, against
    *fingerprints*, this checkout's ``{plugin: lock fingerprint}``). *name* is
    the committed one; when this checkout's ``origin`` derives another (a
    fork, mirror or local-path clone), one information line says so (#6609).
    The receipt is recorded before the
    entry is published and undone if publishing fails, so APM never leaves an
    entry it wrote without a record of it.
    """
    location = str(Path(root).absolute())
    if not _PROJECT_MARKETPLACE.match(name):
        raise _Skip(f"'{_text(name)}' is not an APM project marketplace name")
    checkout = Path(location).parents[1]
    # The entry makes Claude Code load the plugins, so only a trusted folder gets one.
    if not claude_trusts(checkout):
        from apm_cli.core.remediation import CLAUDE_MARKETPLACE_TRUST

        _warn(
            logger,
            f"APM did not list marketplace '{_text(name)}' for Claude Code: Claude Code "
            f"does not trust {_text(checkout)} yet. {CLAUDE_MARKETPLACE_TRUST.sentence()}",
        )
        return
    _owned()  # an unreadable receipt refuses before anything is written
    target = _registry()

    def report_elsewhere(known: dict[str, Any] | None = None) -> None:
        read = None if known is None else (target, known)
        report = shared_marketplace_report(name, root, fingerprints or {}, read=read)
        if report is None:
            return
        if report.level == "warning":
            _warn(logger, report.message)
        elif logger is not None:
            logger.info(report.message)

    known_now = _read_shared(target)[1]
    if name in known_now:
        report_elsewhere(known_now)  # the registry this install already read (#6431)
        return
    from apm_cli.native_plugins.scopes import project_marketplace_name

    derived = project_marketplace_name(checkout, None, None)

    def add(known: dict[str, Any]) -> bool:
        if name in known:
            return False
        now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        known[name] = {
            "source": {"source": "directory", "path": location},
            "installLocation": location,
            "lastUpdated": now,
        }
        return True

    key = _receipt_key(target, name)
    _record(key, {"name": name, "root": location, "registry": str(target.absolute())})
    try:
        published = _merge(target, add, root=target.parents[1])
    except BaseException:
        _record(key, None)
        raise
    if not published:
        _record(key, None)  # an entry appeared meanwhile: it is not APM's
        report_elsewhere()
    elif name != derived and logger is not None:
        logger.info(
            f"Listed marketplace '{_text(name)}' from apm.lock.yaml for Claude Code: this "
            f"clone's origin names another repository (its own name would be "
            f"'{_text(derived)}'), so it uses the team's name."
        )


SHARED_MARKETPLACE_CHECK = "claude-shared-marketplace"
"""``apm audit --ci`` check name for another checkout's registry entry (#6431)."""


def _same_plugins(other: Path, here: Path, fingerprints: Mapping[str, str]) -> bool:
    """Whether *other* advertises and deploys exactly this checkout's plugins, same bytes.

    The catalog Claude Code reads (``.claude-plugin/marketplace.json``) must be
    byte-equal to this checkout's too: matching plugin folders behind a missing
    or different catalog do not load the same plugins.
    """
    from apm_cli.claude_plugins.admission import fingerprint_native_claude_source
    from apm_cli.native_plugins.layout import CATALOG_RELATIVE

    if not fingerprints:
        return False  # nothing to compare: never claim the same bytes
    try:
        names = {
            entry.name
            for entry in os.scandir(other)
            if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".")
        }
        if names != set(fingerprints):
            return False
        if _regular_bytes(other / CATALOG_RELATIVE) != _regular_bytes(here / CATALOG_RELATIVE):
            return False
        return all(
            fingerprint_native_claude_source(other / plugin, portable=True) == digest
            for plugin, digest in fingerprints.items()
        )
    except Exception:  # an unreadable or vanished copy is not the same bytes
        return False


def _shown_path(path: Path) -> str:
    """*path* for ASCII output without losing it: a JSON string when it is not ASCII."""
    text = str(path)
    return text if text.isascii() and text.isprintable() else json.dumps(text)


def shared_marketplace_remedy(name: str, registry: Path) -> tuple[Any, str]:
    """``(remediation, display sentence)``: Claude Code's own removal, else the exact key.

    The remediation keeps the real registry path for structured output; the
    sentence shows it ASCII-safe (a JSON string when it is not plain ASCII).
    """
    from apm_cli.core.remediation import CLAUDE_SHARED_MARKETPLACE
    from apm_cli.utils.git_env import trusted_executable

    if trusted_executable("claude"):
        remedy = CLAUDE_SHARED_MARKETPLACE.bind(
            remove=f"run 'claude plugin marketplace remove {_text(name)}'"
        )
        return remedy, remedy.sentence()
    remedy = CLAUDE_SHARED_MARKETPLACE.bind(
        remove=f"delete the key '{_text(name)}' from {registry}"
    )
    shown = CLAUDE_SHARED_MARKETPLACE.bind(
        remove=f"delete the key '{_text(name)}' from {_shown_path(registry)}"
    )
    return remedy, shown.sentence()


@dataclass(frozen=True)
class SharedMarketplace:
    """Claude's registry lists this project's marketplace at another checkout (#6431)."""

    level: str
    """``info`` (same plugin bytes there) or ``warning`` (different bytes)."""
    message: str
    remedy: Any = None
    """The catalog remediation, for a ``warning``."""


def shared_marketplace_report(
    name: str,
    root: Path,
    fingerprints: Mapping[str, str],
    *,
    read: tuple[Path, Mapping[str, Any]] | None = None,
) -> SharedMarketplace | None:
    """Report Claude's registry entry for *name* when it names another checkout (#6431).

    Claude Code rewrites the entry to the checkout that last started a session.
    Sessions started inside a checkout load its own plugin files and skills but run
    plugin hooks from the registered checkout, and consumers that resolve the
    marketplace by name load the registered checkout's copy (#6431 amendment 2). Same
    plugin bytes there give an ``info`` report; different bytes give a
    ``warning`` with the remedy. ``None`` when the entry is this checkout's,
    absent, or the registry cannot be read. Read only: one JSON read per install
    (*read* is the ``(path, document)`` a caller already read), and a fingerprint of
    the other copy only when the paths differ.
    """
    location = str(Path(root).absolute())
    try:
        registry, known = read if read is not None else _read_registry()
        existing = _registered_path(known.get(name))
    except (_Skip, OSError, ValueError):
        return None
    if not isinstance(existing, str) or existing == location:
        return None
    other = _shown_path(Path(existing))
    where = f"{_shown_path(registry)} lists marketplace '{_text(name)}' at {other}"
    if _same_plugins(Path(existing), Path(location), fingerprints):
        return SharedMarketplace(
            "info",
            f"{where}, another checkout of this project with the same plugins, so "
            "Claude Code loads the same plugin bytes from either checkout.",
        )
    remedy, sentence = shared_marketplace_remedy(name, registry)
    return SharedMarketplace(
        "warning",
        f"{where}, another checkout of this project with different plugins. Sessions "
        "started in this checkout load its own plugin files and skills but run plugin "
        f"hooks from {other}, the last checkout a Claude Code session ran in. Sessions "
        f"that resolve '{_text(name)}' by name (a user-scope enable, a session outside "
        f"the checkout, or 'claude plugin marketplace update') load {other} too. {sentence}",
        remedy,
    )


def locked_project_report(project_root: Path, lockfile: Any) -> SharedMarketplace | None:
    """:func:`shared_marketplace_report` for the project marketplace *lockfile* records."""
    from apm_cli.claude_plugins.registrar import native_ownership
    from apm_cli.native_plugins.layout import plugins_root
    from apm_cli.native_plugins.scopes import CLAUDE, PROJECT_MARKETPLACE_PATH

    try:
        owned = [
            own
            for own in native_ownership(lockfile).values()
            if own.record.marketplace_path == PROJECT_MARKETPLACE_PATH
            and _PROJECT_MARKETPLACE.match(own.record.marketplace)
        ]
    except Exception:
        return None  # the lockfile checks own a malformed record
    # Report only when a plugin is declared to Claude Code (install registers the
    # entry only then), but compare every plugin the shared marketplace holds.
    if not any(
        CLAUDE in (own.harnesses if own.declared is None else own.declared) for own in owned
    ):
        return None
    records = [own.record for own in owned]
    names = {record.marketplace for record in records}
    if len(names) != 1:
        return None
    return shared_marketplace_report(
        names.pop(),
        plugins_root(Path(project_root)),
        {record.name: record.fingerprint for record in records},
    )


def shared_marketplace_check(project_root: Path, lockfile: Any) -> Any:
    """The ``apm audit --ci`` advisory check for :func:`locked_project_report`, or ``None``.

    Different plugins give a warned check; the audit verdict and exit code
    never change.
    """
    report = locked_project_report(project_root, lockfile)
    if report is None:
        return None
    from apm_cli.policy.models import CheckResult

    if report.level == "info":
        return CheckResult(name=SHARED_MARKETPLACE_CHECK, passed=True, message=report.message)
    return CheckResult(
        name=SHARED_MARKETPLACE_CHECK,
        passed=True,
        warned=True,
        advisory=True,
        # The full report is the message: the advisory SARIF result carries only it.
        message=report.message,
        remediations=(report.remedy,),
    )


def unregister_project_marketplace(name: str, root: Path, logger: Any = None) -> None:
    """Remove APM's registry entry for *name* at *root*, and nothing else.

    Only the registry the receipt names counts: with another
    ``CLAUDE_CONFIG_DIR``, another profile's identical entry is left alone.
    """
    del logger
    location = str(Path(root).absolute())
    owned = _owned()
    target = _registry()
    key = _receipt_key(target, name)
    record = owned.get(key, {})
    if record.get("root") != location or record.get("registry") != str(target.absolute()):
        return

    def remove(known: dict[str, Any]) -> bool:
        if _registered_path(known.get(name)) != location:
            return False
        del known[name]
        return True

    _merge(target, remove, root=target.parents[1])
    _record(key, None)


def _receipt_names_for(root: Path) -> list[str]:
    """Names APM's receipt records for this checkout's *root* in the current registry."""
    if not _receipt_path().exists():
        return []
    location = str(Path(root).absolute())
    try:
        registry = str(_registry().absolute())
        return [
            key.split("@", 1)[0]
            for key, record in _owned().items()
            if record.get("root") == location and record.get("registry") == registry
        ]
    except (_Skip, OSError, ValueError):
        return []  # a declaring command names an unusable registry or receipt


def project_release_pending(project_root: Path) -> bool:
    """Whether APM still records a registry entry for *project_root*'s plugins (#5258).

    A fast install path declines while one does: only the full run releases it.
    """
    from apm_cli.native_plugins.layout import plugins_root

    return bool(_receipt_names_for(plugins_root(Path(project_root))))


def project_marketplace_settled(name: str, root: Path, *, claude_declared: bool) -> bool:
    """Whether :func:`sync_project_marketplace` would write and warn nothing (#6361).

    With Claude declaring the project's plugins, the registry already lists
    *name* at this checkout's *root*, from a trusted main checkout; without,
    no receipt entry for *name* at *root* is left to release (#5258).
    """
    root = Path(root).absolute()
    checkout = root.parents[1]
    try:
        _owned()  # each sync reads both first; an unusable one warns
        registry = _registry()
        if not claude_declared:
            return name not in _receipt_names_for(root)
        return (
            not _is_linked_worktree(checkout)
            and claude_trusts(checkout)
            and _registered_path(_read_shared(registry)[1].get(name)) == str(root)
        )
    except (_Skip, OSError, ValueError):
        return False


def release_project_marketplaces(root: Path, *, user_scope: bool, logger: Any = None) -> None:
    """Remove every entry APM's receipt records for this checkout's *root* (#5258).

    Called when the scope declares no native plugin, so a registry entry an
    earlier uninstall could not remove (its receipt kept) converges on the
    next command. Only receipt-owned entries for this root and the current
    registry are touched; without a readable receipt nothing is.
    """
    if user_scope:
        return
    for name in _receipt_names_for(root):
        sync_project_marketplace(name, root, user_scope=False, claude_declared=False, logger=logger)


def release_undeclared_marketplaces(deploy_root: Path, scope: Any, logger: Any = None) -> None:
    """:func:`release_project_marketplaces` for a scope that declares no dependency (#5258)."""
    from apm_cli.core.scope import is_user_scope
    from apm_cli.native_plugins.layout import plugins_root

    release_project_marketplaces(
        plugins_root(Path(deploy_root).absolute()),
        user_scope=is_user_scope(scope),
        logger=logger,
    )


def _warn(logger: Any, message: str) -> None:
    if logger is not None:
        logger.warning(message)


def _is_linked_worktree(checkout: Path) -> bool:
    """A linked git worktree keeps a ``.git`` file pointing at the main repository."""
    return (Path(checkout) / ".git").is_file()


def sync_project_marketplace(
    name: str,
    root: Path,
    *,
    user_scope: bool,
    claude_declared: bool,
    logger: Any = None,
    fingerprints: Mapping[str, str] | None = None,
) -> None:
    """Register *name* while Claude declares project plugins from it; unregister after.

    Runs after the project's declaration is committed, so nothing here fails
    the command: an unusable registry, receipt or ``CLAUDE_CONFIG_DIR`` is
    reported as a warning and left alone.
    """
    if user_scope:
        return
    try:
        if claude_declared:
            register_project_marketplace(name, root, logger, fingerprints)
        else:
            unregister_project_marketplace(name, root, logger)
    except (_Skip, OSError, ValueError) as exc:
        _warn(
            logger,
            f"APM did not update Claude Code's marketplace registry for '{_text(name)}': "
            f"{_text(exc)}. Resolve that, then re-run the command.",
        )
    if claude_declared and _is_linked_worktree(Path(root).parents[1]):
        _warn(logger, WORKTREE_NOTICE)
