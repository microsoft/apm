"""Canonical ownership helpers for merged native hook configuration."""

from __future__ import annotations

import errno
import json
import logging
import os
from collections import Counter, deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

from apm_cli.core.scope import manifest_file
from apm_cli.deps.lockfile_write_authority import lockfile_exists
from apm_cli.integration import user_config_reader as user_config
from apm_cli.integration import write_seam
from apm_cli.integration.hook_config_io import regular_bytes, shown_config_path
from apm_cli.utils.path_security import (
    NotRegularFileError,
    PathTraversalError,
    ensure_path_within,
    first_symlink_component,
    has_symlink_component,
    open_regular_file,
    validate_path_segments,
)

_log = logging.getLogger(__name__)


def read_hook_object(
    path: Path, *, regular_only: bool = False, shown: str | None = None
) -> dict[str, Any]:
    """Read an optional native hook document without changing its contents.

    Never blocks: the file is read only if it is a regular file, so a FIFO,
    socket, device or directory raises ``OSError`` (``NotRegularFileError``)
    instead of being read or waiting for a writer (#5328, #5561). With
    *regular_only* (an APM-owned sidecar) a link is refused too; otherwise a
    link is followed to the regular file it names, as before.
    """
    # Always through the safe opener: no exists-then-read window (#5328).
    try:
        opened = (
            open_regular_file(path) if regular_only else open_regular_file(path, follow_links=True)
        )
        with opened as handle:
            raw = handle.read()
    except FileNotFoundError:
        return {}
    return user_config.parse_hook_document(raw, path, shown)


def target_user_scope(target: Any) -> bool:
    """The declared install scope a scoped target carries (``TargetProfile.user_scope``).

    The caller resolved *target* for its command's scope (install, uninstall,
    audit or bundle uninstall), so hook cleanup applies that scope's policy
    and never infers it from the project root being HOME (#5587).
    """
    return getattr(target, "user_scope", False) is True


def project_hook_config(root: Path | None, json_path: Path, *, user_scope: bool) -> bool:
    """Whether *json_path* is read under merge's project-scope link policy.

    The declared scope decides, as for merge (``read_merged_hook_config``): a
    project rooted at HOME without ``-g`` is project scope (#5587). At user
    scope, or with no containment root, a config is read as merge reads it.
    """
    return not user_scope and root is not None and json_path.is_relative_to(root)


def user_link_target(json_path: Path, root: Path | None, *, user_scope: bool) -> Path:
    """At user scope, the file a linked merged hook config points at (#5541).

    Cleanup reads and writes there, so a dotfiles-managed link stays a link
    and its target is updated in place; project scope refuses links instead.
    """
    if project_hook_config(root, json_path, user_scope=user_scope) or not json_path.is_symlink():
        return json_path
    from apm_cli.utils.path_security import user_link_policy_active, user_owned_link

    if not user_owned_link(json_path):
        # Another user's link or target is never rewritten or deleted (#5578).
        if user_link_policy_active() and os.path.exists(json_path):
            if not os.path.isfile(json_path):
                # The file-type verdict comes first (R125): a FIFO, socket,
                # device or directory is refused for what it is (#5561).
                raise PathTraversalError(
                    special_hook_config_refusal(json_path, json_path.parent, user_scope=True)
                )
            raise foreign_link_refusal(json_path)
        return json_path
    try:
        return json_path.resolve(strict=True)
    except (OSError, RuntimeError):
        return json_path


def foreign_link_refusal(json_path: Path) -> PathTraversalError:
    """The user-scope refusal of a config link another user owns, naming ``link -> target``."""
    shown = shown_config_path(json_path, None, user_scope=True)
    return PathTraversalError(
        f"Refusing to write hooks through a link you do not own: {shown}. "
        "The link, its target and the target's directory must be yours; "
        "replace the link with a file you own, then retry."
    )


def named_link(path: Path, shown: str) -> str:
    """*shown*, followed by `` -> <target>`` when *path* is a link (printable ASCII).

    A link refusal names both the link and where it points (#5587, #5578).
    """
    from apm_cli.utils.diagnostics import printable_ascii_text

    try:
        return printable_ascii_text(f"{shown} -> {os.readlink(path)}")
    except OSError:
        return printable_ascii_text(shown)


def linked_config_refusal(root: Path, json_path: Path) -> PathTraversalError:
    """The project-scope refusal of a linked hook config, naming ``link -> target`` (#5587).

    Merge and cleanup raise the same refusal, so a HOME-rooted project fails
    the same way whichever of them meets the link.
    """
    try:
        link = first_symlink_component(root, json_path) or json_path
    except (OSError, ValueError):
        link = json_path
    try:
        shown = link.relative_to(root).as_posix()
    except ValueError:
        shown = link.name
    return PathTraversalError(
        f"Refusing to merge hooks through a symlinked config file: {named_link(link, shown)}. "
        "Replace the symlink with a regular file or remove it, then retry."
    )


def _merged_hook_configs(project_root: Path, targets: Any):
    """``(target, config, sidecar, cleanup root)`` for each target's merged hook config."""
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS

    for target in targets or ():
        config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
        if config is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        yield (
            target,
            json_path,
            json_path.parent / _APM_HOOKS_SIDECAR,
            hook_cleanup_root(target, project_root),
        )


def _shown_link(project_root: Path, root: Path | None, json_path: Path) -> str:
    """``link -> target`` for the link at or above *json_path*, below *project_root*."""
    try:
        link = first_symlink_component(root, json_path) if root is not None else None
    except (OSError, ValueError):
        link = json_path
    link = link or json_path
    try:
        shown = link.relative_to(project_root).as_posix()
    except ValueError:
        shown = link.name
    return named_link(link, shown)


def refused_hook_config_links(project_root: Path, targets: Any) -> list[str]:
    """The merged hook configs a project-scope command must refuse, each ``link -> target``.

    A config, or a directory above it below the project root, that is a link
    is refused at project scope, HOME-rooted projects included (#5587). A
    command checks this before any change so a refusal changes nothing.
    Targets resolved at user scope yield nothing: ``-g`` writes through.
    """
    named = []
    for target, json_path, _sidecar, root in _merged_hook_configs(project_root, targets):
        if not project_hook_config(root, json_path, user_scope=target_user_scope(target)):
            continue
        try:
            linked = first_symlink_component(root, json_path) is not None
        except (OSError, ValueError):
            linked = True
        if linked:
            named.append(_shown_link(project_root, root, json_path))
    return named


def lock_hook_markers(lockfile: Any, keys: Any) -> set[str]:
    """The sidecar ``_apm_source`` markers of the lock rows *keys* (the rows' own keys too)."""
    markers = set(keys)
    rows = (lockfile.get_dependency(key) for key in keys) if lockfile is not None else ()
    for row in filter(None, rows):
        try:  # entries older than collision-resistant markers carry the leaf name (#5602)
            ref = row.to_dependency_ref()
            markers.add(dependency_hook_source_marker(ref))
            markers.add(ref.get_install_path(Path("apm_modules")).name)
        except (ValueError, AttributeError):
            continue
    return markers


def sidecar_records_nothing(sidecar_path: Path) -> bool:
    """Whether an ``apm-hooks.json`` is absent or records no APM-owned entry.

    Then its config holds nothing APM must clean or re-merge, so a config
    cleanup cannot read (a link the user made, say) is no reason to stop.
    A sidecar behind a linked directory cannot be judged, so it is not proof.
    """
    if sidecar_path.parent.is_symlink():
        return False
    try:
        return not _sidecar_owners(sidecar_path)[1]
    except (OSError, ValueError):
        return False


def refused_uninstall_hook_configs(
    project_root: Path, targets: Any, unparseable: list[str] | None = None
) -> list[str]:
    """Merged hook configs uninstall's hook sync would refuse to read (#5593, #5602 review).

    The sync reads every config whose sidecar records an owner (a survivor's too)
    or cannot be read; one recording nothing it skips. Read-only: a dry run refuses alike.
    Each refusal is named lexically: ``~/`` only below HOME at user scope,
    an external root's absolute path otherwise. A config that is not valid JSON
    adds the parse owner's message to *unparseable* instead (#5609); one that is
    not a regular file is named with the others.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.user_config_reader import UnparseableUserConfigError

    named = []
    for target, json_path, sidecar, root in _merged_hook_configs(project_root, targets):
        if not os.path.lexists(json_path):
            continue
        user_scope = target_user_scope(target)
        try:
            owners = set(_sidecar_owners(sidecar)[1])
        except (OSError, ValueError):
            owners = None
        if owners is not None and not owners:
            continue
        box = _MERGE_HOOK_TARGETS[target.name].event_container_key  # 'hooks: []' named (QL)
        try:
            read_cleanup_hook_configs(
                json_path, sidecar, root, user_scope=user_scope, container=box
            )
        except UnparseableUserConfigError as exc:
            if unparseable is not None:
                unparseable.append(str(exc))
        except (OSError, ValueError):
            if not json_path.is_relative_to(project_root):
                shown = json_path.as_posix()
            elif user_scope:
                shown = f"~/{json_path.relative_to(project_root).as_posix()}"
            else:
                shown = _shown_link(project_root, root, json_path)
            # The one preflight owner names a FIFO, socket or device with its reason (R1).
            special = os.path.exists(json_path) and not os.path.isfile(json_path)
            named.append(f"{shown}: it is not a regular file" if special else shown)
    return named


def merge_config_target(json_path: Path, *, user_scope: bool) -> Path:
    """The file merge reads and writes for *json_path* (#5578).

    At user scope a config the user linked (a dotfiles-managed
    ``~/.claude/settings.json``) is written through: the link's target is
    rewritten in place and the link stays a link. A link that resolves to no
    regular file (dangling, a loop, a directory or a FIFO) is refused and
    named; it is never replaced with a regular file. Project scope refuses
    every link in ``read_merged_hook_config``.
    """
    if not json_path.is_symlink():
        if os.path.lexists(json_path) and not json_path.is_file():
            raise PathTraversalError(
                special_hook_config_refusal(
                    json_path, json_path.parent.parent, user_scope=user_scope
                )
            )
        return json_path
    if not user_scope:
        return json_path
    try:
        target = json_path.resolve(strict=True)
        usable = target.is_file()
    except (OSError, RuntimeError):
        usable = False
    if usable:
        from apm_cli.utils.path_security import user_owned_link

        if not user_owned_link(json_path):
            raise foreign_link_refusal(json_path)
    if not usable:
        shown = shown_config_path(json_path, None, user_scope=True)
        raise PathTraversalError(
            f"Refusing to merge hooks through a linked config that is not a regular file: "
            f"{shown}. Point the link at a regular file or remove it, then retry."
        )
    return target


def cleanup_config_target(
    json_path: Path, root: Path | None, *, user_scope: bool
) -> tuple[Path, Path | None]:
    """The file cleanup rewrites and the root an emptied file may be deleted under.

    A user-scope link is followed to its target, which is rewritten in place
    and never deleted: removing it would leave the user's link dangling
    (#5541). So a followed link yields no deletion root.
    """
    target = user_link_target(json_path, root, user_scope=user_scope)
    return target, (root if target == json_path else None)


def read_cleanup_hook_configs(
    json_path: Path,
    sidecar_path: Path | None,
    root: Path | None,
    *,
    user_scope: bool,
    container=None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read a merged hook config and its sidecar for cleanup, as merge reads them (#5541).

    Cleanup applies the same link policy as merge. At project scope no
    directory below *root* may be a link (one verdict for both files) and
    neither file is read through a final link or as a non-regular file;
    ``OSError`` reports a refusal, so the caller keeps and names the file.
    At user scope a final link is followed to its target, which must be a
    regular file. The sidecar is APM's own record, always a regular file. A *container*
    that is not an object is refused by name, like any unparseable config.
    """
    project = project_hook_config(root, json_path, user_scope=user_scope)
    if project and has_symlink_component(root, json_path.parent):
        raise OSError(errno.ELOOP, "refusing a linked hook config directory", str(json_path))
    sidecar = user_config.apm_record(read_hook_object, sidecar_path) if sidecar_path else {}
    # A user-scope link was resolved by user_link_target: the file read is never
    # a link, FIFO or device, so a special target raises instead of blocking.
    config = user_link_target(json_path, root, user_scope=user_scope)
    shown = user_config.display_path(json_path, root if project else None, user_scope=user_scope)
    data = read_hook_object(config, regular_only=True, shown=shown)
    if container:  # one shape decision for preflight, retire and uninstall (QL)
        user_config.require_object_member(data, container, shown)
        if user_config.non_string_marker(sidecar) is not None:
            raise ValueError(f"{sidecar_path}: an ownership marker is not text")
    return data, sidecar


def require_hook_event_lists(
    hooks: dict, events, path: Path, project_root: Path, user_scope: bool = False
) -> None:
    """Ensure the merge target event, and every alias it clears, is a list (#5137).

    The first of *events* is created when missing; a present event (or alias
    spelling) that is not a list raises a ``ValueError`` naming the file and
    that event, with the scope's remedy.
    """
    hooks.setdefault(events[0], [])
    for event in events:
        if event in hooks and not isinstance(hooks[event], list):
            raise ValueError(malformed_hook_event(path, project_root, event, user_scope))


def malformed_hook_event(
    path: Path, project_root: Path, event: str, user_scope: bool = False
) -> str:
    """Name a hook event in a deployed config that is not a list of entries (#5137)."""
    from apm_cli.core.remediation import HOOK_EVENT_MALFORMED
    from apm_cli.utils.diagnostics import printable_ascii_text

    remedy = (
        HOOK_EVENT_MALFORMED.with_command("apm install -g") if user_scope else HOOK_EVENT_MALFORMED
    )
    # The event name comes from package and user files: never print control bytes.
    return (
        f"{_shown_path(path, project_root)}: hook event '{printable_ascii_text(event)}' is not a "
        f"list of hook entries. {remedy.sentence()}"
    )


def special_hook_config_refusal(
    path: Path,
    project_root: Path,
    reason: str = "is not a regular file",
    *,
    user_scope: bool = False,
    subject: str = "merge hooks into a config",
) -> str:
    """The one refusal of a hook config install cannot read safely (#5561).

    *reason* completes "a config that ...". The path is shown as the user
    spelled it; a link is named ``link -> target``. The next step is the
    ``hook-config-not-regular`` catalog entry. *subject* names a per-file hook
    target's write or an uninstall cleanup instead of a merge.
    """
    from apm_cli.core.remediation import HOOK_CONFIG_NOT_REGULAR
    from apm_cli.utils.diagnostics import printable_ascii_text

    shown = shown_config_path(path, project_root, user_scope=user_scope)
    remedy = (
        HOOK_CONFIG_NOT_REGULAR.with_command("apm install -g")
        if user_scope
        else HOOK_CONFIG_NOT_REGULAR
    )
    return (
        f"Refusing to {subject} that {printable_ascii_text(reason)}: {shown}. {remedy.sentence()}"
    )


def _shown_path(path: Path, project_root: Path) -> str:
    """*path* as printed: relative to *project_root* when below it, ASCII only."""
    from apm_cli.utils.diagnostics import printable_ascii_text
    from apm_cli.utils.paths import portable_relpath

    try:
        shown = portable_relpath(path, project_root)
    except ValueError:
        shown = path.as_posix()
    return printable_ascii_text(shown)


def reinject_apm_source_from_sidecar(hooks: dict, sidecar_data: dict) -> None:
    """Restore sidecar ownership markers onto matching in-memory entries."""
    from apm_cli.integration.hook_live_owners import live_hook_owners, proving_owners

    live: list = []  # read once, and only when two owners record identical content
    for event_name, sidecar_entries in sidecar_data.items():
        if not isinstance(sidecar_entries, list) or not isinstance(hooks.get(event_name), list):
            # A missing or malformed event on disk holds no entry to mark (#5137).
            continue
        # One slot per (content, live owner), in sidecar order (R163, R163b).
        owners: dict[str, list[str]] = {}
        for sidecar_entry in sidecar_entries:
            if isinstance(sidecar_entry, dict) and "_apm_source" in sidecar_entry:
                comparable = {k: v for k, v in sidecar_entry.items() if k != "_apm_source"}
                found = owners.setdefault(json.dumps(comparable, sort_keys=True), [])
                if sidecar_entry["_apm_source"] not in found:
                    found.append(sidecar_entry["_apm_source"])
        if any(len(found) > 1 for found in owners.values()) and not live:
            live.append(live_hook_owners())
        pool = {
            key: deque(proving_owners(found, live[0] if live else None))
            for key, found in owners.items()
        }

        for disk_entry in hooks[event_name]:
            if not isinstance(disk_entry, dict) or "_apm_source" in disk_entry:
                continue
            comparable = {
                key: value for key, value in sorted(disk_entry.items()) if key != "_apm_source"
            }
            content_key = json.dumps(comparable, sort_keys=True)
            sources = pool.get(content_key)
            if sources:
                disk_entry["_apm_source"] = sources.popleft()
                if not sources:
                    del pool[content_key]


def read_merged_hook_config(json_path: Path, project_root: Path, *, user_scope: bool) -> dict:
    """Return the existing merged hook config, or ``{}`` when absent.

    A project config whose path runs through a symlink is refused, so hook
    entries are never merged into (or read from) a file outside the project.
    A config install cannot read safely (a FIFO, socket, device or directory,
    an unreadable file, or at user scope a link to one or to a missing file)
    is refused by name instead of treated as empty and overwritten (#5561).
    """
    if not user_scope and has_symlink_component(project_root, json_path):
        raise linked_config_refusal(project_root, json_path)
    # Never blocks: a FIFO, socket or device (or, at user scope, a link to
    # one) is refused by name instead of read (#5561).
    try:
        with open_regular_file(json_path, follow_links=user_scope) as handle:
            raw = handle.read()
    except FileNotFoundError:
        if not (user_scope and json_path.is_symlink()):
            return {}
        # Writing would replace the user's link with a file (#5561).
        reason = "is a link to a missing file"
    except NotRegularFileError:
        reason = "is not a regular file"
    except OSError as exc:
        reason = f"could not be read ({exc.strerror or exc})"
    else:
        reason = ""
    if reason:
        raise PathTraversalError(
            special_hook_config_refusal(json_path, project_root, reason, user_scope=user_scope)
        )
    shown = user_config.display_path(json_path, None if user_scope else project_root)
    return user_config.parse_hook_document(raw, json_path, shown)


def read_merge_sidecar(path: Path) -> dict:
    """The ``apm-hooks.json`` sidecar merge reads, or ``{}`` when unreadable.

    A link is followed as before, but a FIFO, socket or device is never read
    (#5561): like a corrupt sidecar it is logged and treated as empty.
    """
    try:
        with open_regular_file(path, follow_links=True) as handle:
            data = json.loads(handle.read().decode("utf-8"))
    except (ValueError, OSError) as exc:
        _log.debug("Failed to read sidecar %s: %s; treating as empty.", path, exc)
        return {}
    if not isinstance(data, dict):
        _log.debug("Sidecar file %s contains non-dict JSON; treating as empty.", path)
        return {}
    return data


def drop_source_entries(
    hooks: dict,
    markers: frozenset[str] | set[str],
    keep_events: frozenset[str] | set[str] = frozenset(),
    keep: Callable[..., bool] = lambda _entry, _event=None: False,
) -> None:
    """Remove entries owned by *markers* from every event outside *keep_events*.

    An entry *keep* accepts (another scope's rendering, #5595) stays.

    An event this call empties is deleted; user and sibling entries are kept.
    Merged targets keep the events a source re-declared this run, so a hook
    file removed from a package cannot leave its event entries behind (#3665).
    """
    for event_name in list(hooks):
        entries = hooks[event_name]
        if event_name in keep_events or not isinstance(entries, list):
            continue
        owned = [isinstance(e, dict) and e.get("_apm_source") in markers for e in entries]
        kept = [
            e for e, mine in zip(entries, owned, strict=True) if not mine or keep(e, event_name)
        ]
        if len(kept) == len(entries):
            continue
        if kept:
            hooks[event_name] = kept
        else:
            del hooks[event_name]


def _owned_entry(entry: Any) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("_apm_source"), str)


def _slot_sorted(items: list, owned: Callable[[Any], bool], key: Callable[[Any], str]) -> list:
    """*items* with the owned ones stably sorted by *key* inside the slots they hold."""
    ranked = iter(sorted((item for item in items if owned(item)), key=key))
    return [next(ranked) if owned(item) else item for item in items]


def canonical_hook_order(hooks: dict) -> None:
    """Give APM's merged hook entries one order, whatever order packages were added (#5285).

    In every event, APM-owned entries are stably sorted by ``_apm_source``
    inside the slots they already hold, and events holding only APM entries
    are sorted by name inside their key slots. User entries and events never
    move, so a single, incremental, full or update install writes the same
    bytes for the same set of packages.
    """
    for event_name, entries in hooks.items():
        if isinstance(entries, list):
            hooks[event_name] = _slot_sorted(entries, _owned_entry, lambda e: e["_apm_source"])

    def apm_only(event_name: str) -> bool:
        entries = hooks[event_name]
        return isinstance(entries, list) and bool(entries) and all(map(_owned_entry, entries))

    order = _slot_sorted(list(hooks), apm_only, str)
    if order != list(hooks):
        reordered = {name: hooks[name] for name in order}
        hooks.clear()
        hooks.update(reordered)


def drop_dependency_owned_entries(
    hooks: dict, keep: Callable[..., bool] = lambda _entry, _event=None: False
) -> bool:
    """Remove APM-owned entries except local-bundle ones and drop emptied events.

    Entries *keep* accepts (another scope's, #5595) also stay.
    Return whether any entry was removed.
    """
    modified = False
    for event_name in list(hooks):
        entries = hooks[event_name]
        if not isinstance(entries, list):
            continue
        kept = [
            entry
            for entry in entries
            if not (
                isinstance(entry, dict)
                and "_apm_source" in entry
                and not is_local_bundle_hook_source(entry["_apm_source"])
                and not keep(entry, event_name)
            )
        ]
        modified = modified or len(kept) != len(entries)
        if kept:
            hooks[event_name] = kept
        else:
            del hooks[event_name]
    return modified


def extract_apm_source_sidecar(hooks: dict) -> dict[str, list[dict[str, Any]]]:
    """Extract ownership metadata and leave native hook entries schema-clean."""
    sidecar: dict[str, list[dict[str, Any]]] = {}
    for event_name, entries in hooks.items():
        if not isinstance(entries, list):
            continue
        owned = [
            dict(entry) for entry in entries if isinstance(entry, dict) and "_apm_source" in entry
        ]
        if owned:
            sidecar[event_name] = owned
        for entry in entries:
            if isinstance(entry, dict):
                entry.pop("_apm_source", None)
    return sidecar


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_non_json_constant(constant: str) -> NoReturn:
    raise ValueError(f"invalid JSON constant: {constant}")


def canonicalize_hook_sidecar(sidecar_bytes: bytes) -> bytes:
    """Compare all ownership content without depending on JSON object-key order.

    Keep list order and every field, including ownership markers. Reject
    duplicate keys and non-JSON constants rather than normalizing invalid input.
    """
    # The integrator reads sidecars as UTF-8; json.loads(bytes) would also
    # accept UTF-16/32 files that the next install cannot read.
    sidecar = json.loads(
        sidecar_bytes.decode("utf-8"),
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_non_json_constant,
    )
    if not isinstance(sidecar, dict):
        raise ValueError("ownership sidecar must be a JSON object")
    from apm_cli.integration.hook_merge_keeps import unique_records  # one proof (R163)

    sidecar = {e: unique_records(v) for e, v in _without_local_bundle_entries(sidecar).items()}
    return json.dumps(sidecar, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _without_local_bundle_entries(hooks: dict[str, Any]) -> dict[str, Any]:
    """Drop local-bundle-owned entries: replay has no source to rebuild them from."""
    kept: dict[str, Any] = {}
    for event_name, entries in hooks.items():
        if not isinstance(entries, list):
            kept[event_name] = entries
            continue
        remaining = [
            entry
            for entry in entries
            if not (
                isinstance(entry, dict) and is_local_bundle_hook_source(entry.get("_apm_source"))
            )
        ]
        if remaining or not entries:
            kept[event_name] = remaining
    return kept


def project_apm_owned_hook_entries(
    config_bytes: bytes,
    sidecar_bytes: bytes,
    event_container_key: str,
) -> bytes:
    """Return a canonical structural projection of the APM-owned hook entries.

    Merged hook configs are shared with users, so comparing their whole JSON
    documents makes unrelated user hooks look like deployment drift. The
    sidecar is APM-owned and maps matching native entries back to their
    ``_apm_source`` markers; retain only that marked slice for comparison.
    Local-bundle entries are excluded, as replay cannot rebuild them.
    """

    config = user_config.parse_strict_json(config_bytes, object_pairs_hook=_reject_duplicate_keys)
    sidecar = json.loads(sidecar_bytes, object_pairs_hook=_reject_duplicate_keys)
    if not isinstance(config, dict) or not isinstance(sidecar, dict):
        raise ValueError("merged hook config and ownership sidecar must be JSON objects")

    raw_container = config.get(event_container_key)
    if not isinstance(raw_container, dict):
        raise ValueError(f"merged hook config requires a {event_container_key} object")
    if any(not isinstance(entries, list) for entries in raw_container.values()):
        raise ValueError("merged hook events must be lists")
    container = {event_name: list(entries) for event_name, entries in raw_container.items()}
    for event_name, sidecar_entries in sidecar.items():
        if not isinstance(sidecar_entries, list):
            if sidecar_entries:
                raise ValueError("ownership sidecar events must be lists")
            continue
        owned_counts = Counter(
            json.dumps(
                {key: value for key, value in entry.items() if key != "_apm_source"},
                sort_keys=True,
            )
            for entry in sidecar_entries
            if isinstance(entry, dict) and isinstance(entry.get("_apm_source"), str)
        )
        config_counts = Counter(
            json.dumps(entry, sort_keys=True)
            for entry in container.get(event_name, [])
            if isinstance(entry, dict)
        )
        if any(config_counts[key] > count for key, count in owned_counts.items()):
            raise ValueError("ambiguous duplicate APM-owned hook entry")
    reinject_apm_source_from_sidecar(container, sidecar)
    container = _without_local_bundle_entries(container)

    owned: dict[str, list[dict[str, Any]]] = {}
    for event_name, entries in container.items():
        owned_entries = [
            entry
            for entry in entries
            if isinstance(entry, dict) and isinstance(entry.get("_apm_source"), str)
        ]
        if owned_entries:
            owned[event_name] = owned_entries
    return json.dumps(owned, sort_keys=True, separators=(",", ":")).encode("utf-8")


def apm_owned_hook_entries_remain(
    config_path: Path, sidecar_path: Path, event_container_key: str
) -> bool:
    """Return whether a shared hook config still holds APM-owned entries.

    Audit asks this when replay deploys no hooks to the config (#3924).
    Unreadable or non-hook JSON is treated as user-owned.
    """
    from apm_cli.utils.normalization import _normalize

    try:
        owned = project_apm_owned_hook_entries(
            _normalize(regular_bytes(config_path)),
            _normalize(regular_bytes(sidecar_path)) if sidecar_path.is_file() else b"{}",
            event_container_key,
        )
    except (OSError, ValueError):
        return False
    return owned != b"{}"


def apm_owned_hook_entry_pointers(config_path: Path, event_container_key: str) -> frozenset[str]:
    """Return the JSON pointers of APM-owned entries in a shared hook config.

    Audit uses this so that an entry APM merged is never reported as untracked
    (RA-043). Ownership is the ``_apm_source`` marker, inline or restored from
    the ``apm-hooks.json`` sidecar beside the config. A pointer has the form
    ``/<container>/<event>/<index>``. Unreadable JSON is user-owned.
    """
    try:
        config = read_hook_object(config_path)
        sidecar = read_hook_object(config_path.parent / "apm-hooks.json", regular_only=True)
    except (OSError, ValueError, TypeError):
        return frozenset()
    container = config.get(event_container_key)
    if not isinstance(container, dict):
        return frozenset()
    events = {
        event: [dict(entry) if isinstance(entry, dict) else entry for entry in entries]
        for event, entries in container.items()
        if isinstance(entries, list)
    }
    reinject_apm_source_from_sidecar(events, sidecar)

    def escape(value: str) -> str:
        return value.replace("~", "~0").replace("/", "~1")

    return frozenset(
        f"/{escape(event_container_key)}/{escape(event)}/{index}"
        for event, entries in events.items()
        for index, entry in enumerate(entries)
        if isinstance(entry, dict) and isinstance(entry.get("_apm_source"), str)
    )


# "::" never appears in a canonical dependency string, so no package can claim it.
LOCAL_BUNDLE_HOOK_SOURCE_PREFIX = "local-bundle::"


# Separates a bundle's deployed slug from the approval key that admitted it.
_LOCAL_BUNDLE_APPROVAL_SEPARATOR = "::"


def local_bundle_hook_source_marker(bundle_id: str, approval_key: str | None = None) -> str:
    """Return the sidecar marker for hooks a local bundle install registered.

    The only writer of the bundle's approval record: the marker carries the
    exact content-bound key that admitted the hooks, so every later install
    and audit can re-check it (#4027). The slug is the deployed (``--as``)
    name; the key is the bundle's real package key.
    """
    marker = f"{LOCAL_BUNDLE_HOOK_SOURCE_PREFIX}{bundle_id}"
    if approval_key:
        marker = f"{marker}{_LOCAL_BUNDLE_APPROVAL_SEPARATOR}{approval_key}"
    return marker


def parse_local_bundle_hook_source(marker: object) -> tuple[str, str | None] | None:
    """Return ``(slug, approval_key)`` for a local-bundle marker, else ``None``.

    The only reader of the bundle's approval record. A marker written before
    the key was recorded yields ``approval_key=None``.
    """
    if not is_local_bundle_hook_source(marker):
        return None
    slug, _, key = str(marker)[len(LOCAL_BUNDLE_HOOK_SOURCE_PREFIX) :].partition(
        _LOCAL_BUNDLE_APPROVAL_SEPARATOR
    )
    return slug, (key or None)


class LocalBundleMarkers(frozenset):
    """Every marker one local bundle slug wrote, whichever key it recorded."""

    def __new__(cls, bundle_id: str):
        instance = super().__new__(cls, {local_bundle_hook_source_marker(bundle_id)})
        instance.bundle_id = bundle_id
        return instance

    def __contains__(self, marker: object) -> bool:
        parsed = parse_local_bundle_hook_source(marker)
        return parsed is not None and parsed[0] == self.bundle_id


class EarlierBundleMarkers(LocalBundleMarkers):
    """One bundle slug's markers except *current*, the key this install writes.

    The merge replaces entries under *current* in place, so retiring them first
    would rewrite the config twice and change its receipt on a rerun (I2).
    """

    def __new__(cls, bundle_id: str, current: str):
        instance = super().__new__(cls, bundle_id)
        instance.current = current
        return instance

    def __contains__(self, marker: object) -> bool:
        return marker != self.current and super().__contains__(marker)


def is_local_bundle_hook_source(marker: object) -> bool:
    """Return whether *marker* names a local bundle rather than a dependency."""
    return isinstance(marker, str) and marker.startswith(LOCAL_BUNDLE_HOOK_SOURCE_PREFIX)


def dependency_hook_source_marker(dependency_ref) -> str:
    """Project dependency identity into a collision-resistant sidecar marker."""
    if dependency_ref.is_local:
        modules_root = Path("apm_modules")
        return dependency_ref.get_install_path(modules_root).relative_to(modules_root).as_posix()
    return dependency_ref.get_canonical_dependency_string()


def verified_apm_hook_files(project_root: Path, lock) -> frozenset[str]:
    """Return the merged hook configs and sidecars APM provably owns (#5277).

    ``unmanaged_files`` counts these as managed. Its guarantee is
    attestation by committed records: a committer who can forge the lock or
    the apm.yml approval can already add a ``deployed_files`` row, so content
    is not re-bound here. A config and its ``apm-hooks.json`` sidecar count
    only while ownership verifies:

    - both are regular files reached through no link (a FIFO never blocks);
    - both parse as strict JSON objects;
    - every sidecar entry's ``_apm_source`` names a dependency *lock*
      records, or a local bundle whose exact approval key apm.yml grants
      ``hooks: true`` (and does not deny);
    - each event of the config's hooks container holds exactly the sidecar's
      entries, and no event the sidecar lacks (a user-authored hook leaves the
      shared file unmanaged).

    Keys outside the hooks container (a merged ``settings.json`` holds other
    settings) are covered at file granularity. Anything else stays unmanaged
    (fail closed).
    """
    from apm_cli.install.manifest_reconcile import merge_hook_config_projection_specs
    from apm_cli.integration.targets import KNOWN_TARGETS

    try:
        sources = {
            dependency_hook_source_marker(locked.to_dependency_ref())
            for locked in lock.get_all_dependencies()
        }
        approved = _approved_bundle_hook_keys(project_root)
    except (AttributeError, OSError, TypeError, ValueError, KeyError):
        return frozenset()
    managed: set[str] = set()
    specs = merge_hook_config_projection_specs(list(KNOWN_TARGETS.values()))
    for config_rel, (sidecar_rel, container_key) in specs.items():
        if _hook_ownership_verifies(
            project_root, config_rel, sidecar_rel, container_key, (sources, approved)
        ):
            managed.update((config_rel, sidecar_rel))
    return frozenset(managed)


def _approved_bundle_hook_keys(project_root: Path) -> frozenset[str]:
    """Approval keys the committed apm.yml grants ``hooks: true`` and does not deny."""
    from yaml import YAMLError

    from apm_cli.security.executables import package_type_approved, parse_project_executables
    from apm_cli.utils.yaml_io import load_yaml

    path = manifest_file(project_root)
    try:
        data = load_yaml(path) if path.is_file() else None
    except YAMLError:
        return frozenset()
    if not isinstance(data, dict):
        return frozenset()
    allow, deny, _alias = parse_project_executables(data)
    return frozenset(
        key
        for key in allow
        if package_type_approved(allow, (key,), "hooks")
        and not package_type_approved(deny, (key,), "hooks")
    )


def _strict_object(project_root: Path, path: Path) -> dict[str, Any]:
    """Parse *path* only as a regular file reached through no link; a FIFO never blocks."""
    if has_symlink_component(project_root, path):
        raise ValueError(f"linked hook file: {path.name}")
    with open_regular_file(path) as handle:
        raw = handle.read()
    data = user_config.parse_strict_json(
        raw, object_pairs_hook=_reject_duplicate_keys, parse_constant=_reject_non_json_constant
    )
    if not isinstance(data, dict):
        raise ValueError(f"not a JSON object: {path.name}")
    return data


def _content_key(entry: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in entry.items() if k != "_apm_source"}, sort_keys=True)


def _owned_by(entry: object, attesting: tuple[set[str], frozenset[str]]) -> bool:
    """Whether *entry*'s marker names a locked dependency or an approved local bundle."""
    sources, approved = attesting
    marker = entry.get("_apm_source") if isinstance(entry, dict) else None
    parsed = parse_local_bundle_hook_source(marker)
    if parsed is not None:
        return bool(parsed[0]) and parsed[1] is not None and parsed[1] in approved
    return isinstance(marker, str) and marker in sources


def _hook_ownership_verifies(
    project_root: Path,
    config_rel: str,
    sidecar_rel: str,
    container_key: str,
    attesting: tuple[set[str], frozenset[str]],
) -> bool:
    try:
        sidecar = _strict_object(project_root, project_root / sidecar_rel)
        container = _strict_object(project_root, project_root / config_rel).get(container_key)
    except (OSError, ValueError):
        return False
    if not sidecar or not isinstance(container, dict) or set(container) - set(sidecar):
        return False
    for event_name, owned in sidecar.items():
        on_disk = container.get(event_name)
        if not isinstance(owned, list) or not owned or not isinstance(on_disk, list):
            return False
        if not all(_owned_by(entry, attesting) for entry in owned):
            return False
        if not all(isinstance(entry, dict) for entry in on_disk):
            return False
        if Counter(map(_content_key, on_disk)) != Counter(map(_content_key, owned)):
            return False
    return True


def lockfile_dependency_identities(
    project_root: Path,
) -> tuple[list[tuple[str, str]], bool]:
    """Return install path and hook marker from a readable lockfile."""
    try:
        from apm_cli.deps.lockfile import LEGACY_LOCKFILE_NAME, LockFile, get_lockfile_path

        lockfile_path = get_lockfile_path(project_root)
        if not lockfile_exists(lockfile_path):
            legacy_path = project_root / LEGACY_LOCKFILE_NAME
            if legacy_path.exists():
                lockfile_path = legacy_path
        if not lockfile_exists(lockfile_path):
            return [], False
        lockfile = LockFile.read(lockfile_path)
        if lockfile is None:
            return [], False
        identities: list[tuple[str, str]] = []
        apm_modules = project_root / "apm_modules"
        for locked_dependency in lockfile.get_all_dependencies():
            dependency = locked_dependency.to_dependency_ref()
            identities.append(
                (
                    dependency.get_install_path(apm_modules).relative_to(apm_modules).as_posix(),
                    dependency_hook_source_marker(dependency),
                )
            )
        return identities, True
    except (AttributeError, OSError, TypeError, ValueError, KeyError):
        return [], False


def safe_dependency_path(apm_modules: Path, relative_path: str) -> Path | None:
    """Return a lockfile dependency path without escaping apm_modules."""
    try:
        validate_path_segments(
            relative_path,
            context="lockfile dependency path",
            reject_empty=True,
        )
        package_path = apm_modules / Path(relative_path)
        ensure_path_within(package_path, apm_modules)
        if has_symlink_component(apm_modules, package_path):
            return None
        return package_path
    except (OSError, PathTraversalError, RuntimeError, TypeError):
        return None


def is_dependency_package_dir(path: Path) -> bool:
    """Return True when a path looks like an installed package root."""
    try:
        hooks = path / "hooks"
        apm_hooks = path / ".apm" / "hooks"
        apm_yml = manifest_file(path)
        skill_md = path / "SKILL.md"
        return (
            (hooks.is_dir() and not hooks.is_symlink())
            or (apm_hooks.is_dir() and not apm_hooks.is_symlink())
            or (apm_yml.is_file() and not apm_yml.is_symlink())
            or (skill_md.is_file() and not skill_md.is_symlink())
        )
    except OSError:
        return False


def add_dependency_source(
    sources: set[str],
    package_path: Path,
    apm_modules: Path,
) -> bool:
    """Add legacy leaf and canonical install-path markers for one package."""
    try:
        if (
            not package_path.is_dir()
            or package_path.is_symlink()
            or not is_dependency_package_dir(package_path)
        ):
            return False
        sources.add(package_path.name)
        sources.add(package_path.relative_to(apm_modules).as_posix())
        return True
    except (OSError, ValueError):
        return False


def child_dependency_dirs(path: Path) -> list[Path]:
    """Return direct non-hidden child dirs without following symlink roots."""
    try:
        if path.is_symlink() or not path.is_dir():
            return []
        return sorted(
            [
                child
                for child in path.iterdir()
                if not child.is_symlink() and child.is_dir() and not child.name.startswith(".")
            ],
            key=lambda child: child.name,
        )
    except OSError:
        return []


def collect_known_subdirectory_sources(
    sources: set[str],
    repo_root: Path,
    apm_modules: Path,
) -> None:
    """Collect sources from known virtual subdirectory layouts."""
    for namespace in ("collections", "skills"):
        for package_path in child_dependency_dirs(repo_root / namespace):
            add_dependency_source(sources, package_path, apm_modules)

    apm_dir = repo_root / ".apm"
    try:
        if apm_dir.is_symlink() or not apm_dir.is_dir():
            return
    except OSError:
        return
    for primitive in ("agents", "commands", "hooks", "instructions", "prompts", "skills"):
        for package_path in child_dependency_dirs(apm_dir / primitive):
            add_dependency_source(sources, package_path, apm_modules)


def collect_remote_dependency_sources(
    sources: set[str],
    namespace: Path,
    apm_modules: Path,
) -> None:
    """Collect fallback sources from explicit remote install layouts."""
    if add_dependency_source(sources, namespace, apm_modules):
        return

    for repo_or_project in child_dependency_dirs(namespace):
        if add_dependency_source(sources, repo_or_project, apm_modules):
            continue
        collect_known_subdirectory_sources(sources, repo_or_project, apm_modules)
        for ado_repo in child_dependency_dirs(repo_or_project):
            if add_dependency_source(sources, ado_repo, apm_modules):
                continue
            collect_known_subdirectory_sources(sources, ado_repo, apm_modules)


def collect_local_dependency_sources(
    sources: set[str],
    local_namespace: Path,
    apm_modules: Path,
) -> None:
    """Collect direct and parent-anchored local package roots."""
    for local_package in child_dependency_dirs(local_namespace):
        if add_dependency_source(sources, local_package, apm_modules):
            continue
        for anchored_package in child_dependency_dirs(local_package):
            add_dependency_source(sources, anchored_package, apm_modules)


def bounded_dependency_hook_sources(apm_modules: Path) -> set[str]:
    """Fallback source scan limited to known apm_modules package layouts."""
    sources: set[str] = set()
    for package_root in child_dependency_dirs(apm_modules):
        if package_root.name == "_local":
            collect_local_dependency_sources(sources, package_root, apm_modules)
            continue
        collect_remote_dependency_sources(sources, package_root, apm_modules)
    return sources


def dependency_hook_sources(project_root: Path) -> set[str]:
    """Return markers corresponding to installed dependency roots."""
    apm_modules = project_root / "apm_modules"
    if not apm_modules.is_dir():
        return set()

    identities, lockfile_readable = lockfile_dependency_identities(project_root)
    if lockfile_readable:
        sources: set[str] = set()
        for relative_path, canonical_identity in identities:
            package_path = safe_dependency_path(apm_modules, relative_path)
            if package_path is None or not add_dependency_source(
                sources,
                package_path,
                apm_modules,
            ):
                continue
            sources.add(canonical_identity)
        return sources
    return bounded_dependency_hook_sources(apm_modules)


def legacy_source_marker_is_unambiguous(
    package_info,
    project_root: Path,
    legacy_marker: str,
) -> bool:
    """Return True when an old leaf marker names only this dependency."""
    try:
        dependency_ref = vars(package_info).get("dependency_ref")
    except TypeError:
        dependency_ref = None
    if dependency_ref is None:
        return False
    identities, lockfile_readable = lockfile_dependency_identities(project_root)
    if not lockfile_readable:
        return False
    current = dependency_hook_source_marker(dependency_ref)
    matching = {
        canonical_identity
        for relative_path, canonical_identity in identities
        if Path(relative_path).name == legacy_marker
    }
    return matching == {current}


# Per-file hook targets (Copilot) keep no merged config, so a local bundle's
# approval record lives in the same sidecar name at the target root, outside
# the hooks directory the harness loads. Canvas extensions a local bundle
# deploys are recorded beside its hooks, with the same marker.
PER_FILE_BUNDLE_RECORDS = "local-bundle-hooks"
_RECORD_HOOK_FILES = "hook_files"
_RECORD_FILE_HASHES = "file_hashes"
BUNDLE_RECORD_HOOKS = "hooks"
BUNDLE_RECORD_CANVAS = "canvas"
# Bundle Markdown with frontmatter hooks is recorded in its own committed file
# at the target root: a merged hook sidecar is rebuilt from config entries.
BUNDLE_RECORD_MARKDOWN = "markdown"
BUNDLE_MARKDOWN_RECORD_FILE = "apm-bundle-markdown-hooks.json"
_RECORD_KINDS = {
    BUNDLE_RECORD_HOOKS: (PER_FILE_BUNDLE_RECORDS, _RECORD_HOOK_FILES),
    BUNDLE_RECORD_CANVAS: ("local-bundle-canvas", "canvas_files"),
    BUNDLE_RECORD_MARKDOWN: ("local-bundle-markdown-hooks", "markdown_files"),
}


def per_file_bundle_records(
    sidecar_path: Path, kind: str = BUNDLE_RECORD_HOOKS, read=read_hook_object
) -> list[dict[str, Any]]:
    """Return the local-bundle approval records of *kind* a target sidecar holds.

    *read* reads the sidecar; an audit passes one that reads each file once (#5211).
    """
    data = read(sidecar_path, regular_only=True)  # APM's own record (#5328)
    records = data.get(_RECORD_KINDS[kind][0], [])
    if not isinstance(records, list):
        raise TypeError(f"local-bundle {kind} records must be a list")
    return [record for record in records if isinstance(record, dict)]


def per_file_bundle_file_hashes(
    sidecar_path: Path, kind: str = BUNDLE_RECORD_HOOKS
) -> dict[str, dict[str, str]]:
    """Return ``slug -> {file: content hash}`` the *kind* records of a sidecar bind."""
    found: dict[str, dict[str, str]] = {}
    for record in per_file_bundle_records(sidecar_path, kind):
        parsed = parse_local_bundle_hook_source(record.get("_apm_source"))
        hashes = record.get(_RECORD_FILE_HASHES)
        if parsed is not None and isinstance(hashes, dict):
            found[parsed[0]] = {str(k): str(v) for k, v in hashes.items()}
    return found


def per_file_bundle_hook_keys(
    sidecar_path: Path, kind: str = BUNDLE_RECORD_HOOKS, read=read_hook_object
) -> dict[str, tuple[str | None, list[str]]]:
    """Return ``slug -> (approval_key, files)`` for the *kind* records of a sidecar.

    Raises:
        TypeError: A bundle's record lists its files as anything but a list of
            paths: a corrupted record is never read as "no files" (#5144).
    """
    files_key = _RECORD_KINDS[kind][1]
    found: dict[str, tuple[str | None, list[str]]] = {}
    for record in per_file_bundle_records(sidecar_path, kind, read):
        parsed = parse_local_bundle_hook_source(record.get("_apm_source"))
        files = record.get(files_key)
        if parsed is not None:
            if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
                raise TypeError(f"local-bundle {kind} record {files_key} must be a list of paths")
            found[parsed[0]] = (parsed[1], list(files))
    return found


def write_per_file_bundle_record(
    sidecar_path: Path,
    bundle_id: str,
    approval_key: str | None,
    hook_files: list[str],
    kind: str = BUNDLE_RECORD_HOOKS,
    project_root: Path | None = None,
    user_scope: bool = False,
    file_hashes: dict[str, str] | None = None,
) -> None:
    """Record (or, with no *hook_files*, drop) one bundle's *kind* approval record.

    The sidecar is written through :func:`write_hook_sidecar` (#5039);
    *project_root* marks an install write, as there. *file_hashes* binds each
    file to the content the key admitted (#5254).
    """
    records_key, files_key = _RECORD_KINDS[kind]
    # A linked sidecar is no APM record (#5328): it is replaced, never read through.
    existing = sidecar_path.exists() and not sidecar_path.is_symlink()
    kept = [
        record
        for record in (per_file_bundle_records(sidecar_path, kind) if existing else [])
        if record.get("_apm_source") not in LocalBundleMarkers(bundle_id)
    ]
    if hook_files:
        record: dict[str, Any] = {
            "_apm_source": local_bundle_hook_source_marker(bundle_id, approval_key),
            files_key: sorted(hook_files),
        }
        if file_hashes:
            record[_RECORD_FILE_HASHES] = {
                path: file_hashes[path] for path in sorted(hook_files) if path in file_hashes
            }
        kept.append(record)
    data = read_hook_object(sidecar_path, regular_only=True) if existing else {}
    if kept:
        data[records_key] = kept
    else:
        data.pop(records_key, None)
    if data:
        write_seam.mkdir(sidecar_path.parent, parents=True, exist_ok=True)
        write_hook_sidecar(sidecar_path, data, project_root, user_scope)
    elif sidecar_path.exists():
        remove_hook_sidecar(sidecar_path)


def write_hook_sidecar(
    path: Path,
    data: dict,
    project_root: Path | None = None,
    user_scope: bool = False,
) -> None:
    """Write APM's hook ownership sidecar and record the write (#5009).

    The record is the baseline crash recovery verifies the sidecar against.
    *project_root* (an install write) also classifies a sidecar that existed
    without a record; a cleanup rewrite passes none.
    """
    from apm_cli.integration import config_file_provenance as provenance

    record = (
        provenance.recorded_install_write(path, project_root, user_scope)
        if project_root is not None
        else provenance.recorded_config_write(path)
    )
    _forget_sidecar(path)
    with record:
        write_seam.atomic_write_text(path, json.dumps(data, indent=2) + "\n")


def remove_hook_sidecar(path: Path) -> None:
    """Remove APM's hook ownership sidecar and forget the record of its writes (#5009)."""
    from apm_cli.integration.config_file_provenance import forget_config_file

    _forget_sidecar(path)
    write_seam.unlink(path)
    forget_config_file(path)


def remove_emptied_hook_file(
    json_path: Path, data: dict, defaults: dict[str, Any], root: Path | None, stats: Any = None
) -> bool:
    """Offer a cleaned hook file to the provenance owner; return whether it was deleted (#4867).

    Only a record that APM created the file deletes it; an emptied file kept for
    lack of one is named in ``stats["kept_paths"]`` (#4962).
    """
    from apm_cli.integration.config_file_provenance import delete_emptied_config

    emptied = hook_file_emptied(data, defaults)
    if delete_emptied_config(json_path, root=root, empty=emptied, require_created=True):
        return True
    if emptied and stats is not None:
        stats.setdefault("kept_paths", []).append(json_path.as_posix())
    return False


def hook_file_emptied(data: dict, defaults: dict[str, Any]) -> bool:
    """Whether a cleaned hook file holds only its target's injected defaults (#4852).

    The content fact only: whether the file then goes is decided by
    :func:`~apm_cli.integration.config_file_provenance.delete_emptied_config`
    (#4867). A default matches only with the same type (``true`` is not ``1``).
    """
    return all(
        key in defaults and type(defaults[key]) is type(value) and defaults[key] == value
        for key, value in data.items()
    )


def clean_source_entries(
    json_path: Path,
    source_markers: frozenset[str],
    stats: dict[str, Any],
    *,
    container: str,
    sidecar_path: Path,
    dry_run: bool = False,
    defaults: dict[str, Any] | None = None,
    root: Path | None = None,
    user_scope: bool,
    keep: Callable[..., bool] | None = None,
) -> None:
    """Remove one package owner while preserving user and sibling entries.

    Cleanup applies merge's link policy for the declared scope (#5587). An
    entry *keep* accepts (the other scope's in a shared config, #5595) stays.
    """
    from apm_cli.integration import config_file_provenance as provenance
    from apm_cli.integration.hook_merge_keeps import retained_records  # R179, R192
    from apm_cli.integration.hook_merge_keeps import sidecar_with_retained as rebuilt

    def retired(entry: Any, event: str) -> bool:
        owned = isinstance(entry, dict) and entry.get("_apm_source") in source_markers
        return owned and not (keep is not None and keep(entry, event))

    if not os.path.lexists(json_path) and not sidecar_path.exists():
        return
    json_path, root = cleanup_config_target(json_path, root, user_scope=user_scope)
    try:
        data, sidecar_data = read_cleanup_hook_configs(
            json_path, sidecar_path, root, user_scope=user_scope, container=container
        )

        hooks = data.get(container)
        native_modified = False
        if isinstance(hooks, dict):
            if sidecar_data:
                reinject_apm_source_from_sidecar(hooks, sidecar_data)
            for event_name in list(hooks):
                entries = hooks[event_name]
                if not isinstance(entries, list):
                    continue
                filtered = [entry for entry in entries if not retired(entry, event_name)]
                if len(filtered) == len(entries):
                    continue
                native_modified = True
                if filtered:
                    hooks[event_name] = filtered
                else:
                    del hooks[event_name]
            if not hooks:
                data.pop(container, None)

        sidecar_had_source = any(
            retired(entry, event_name)
            for event_name, entries in sidecar_data.items()
            if isinstance(entries, list)
            for entry in entries
        )
        if isinstance(hooks, dict):
            sidecar_out = rebuilt(hooks, retained_records(hooks, sidecar_data, source_markers))
        else:
            sidecar_out = {
                event_name: [entry for entry in entries if not retired(entry, event_name)]
                for event_name, entries in sidecar_data.items()
                if isinstance(entries, list)
            }
            sidecar_out = {
                event_name: entries for event_name, entries in sidecar_out.items() if entries
            }

        if dry_run:
            # Match the config and sidecar writes that a real cleanup would make.
            stats["files_removed"] += int(native_modified) + int(
                native_modified or sidecar_had_source
            )
            return
        if native_modified:
            if not remove_emptied_hook_file(json_path, data, defaults or {}, root, stats):
                with provenance.recorded_config_write(json_path, skeleton=defaults or {}):
                    write_seam.atomic_write_text(json_path, user_config.render_user_json(data))
            stats["files_removed"] += 1
        if native_modified or sidecar_had_source:
            if sidecar_out:
                write_hook_sidecar(sidecar_path, sidecar_out)
            elif sidecar_path.exists():
                remove_hook_sidecar(sidecar_path)
            stats["files_removed"] += 1
    except (ValueError, OSError) as exc:  # a TypeError is a code defect: it must surface
        user_config.note_cleanup_failure(stats, exc)


def retire_unshipped_hooks(
    integrator, package_info, project_root: Path, target, diagnostics, managed_files=None
):
    """Retire a package's merged entries for *target* once it ships no hooks there (#5541).

    Left in place, they keep running a script this install deletes. The
    uninstall owner removes only entries carrying the package's marker. Only
    a config whose ``apm-hooks.json`` sidecar records the package is
    rewritten, so a package that never shipped hooks costs one sidecar open.
    An entry still in the config that APM cannot prove it wrote (edited, or
    with no readable record) stays, named with its current command (#5559).
    Returns the empty integration result of a package without hooks.
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS, HookIntegrationResult
    from apm_cli.integration.hook_merge_keeps import kept_script_claims, named_script_claims

    empty = HookIntegrationResult(
        files_integrated=0, files_updated=0, files_skipped=0, target_paths=[]
    )
    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    if config is None:
        return empty
    from apm_cli.integration.hook_bundle import hook_cleanup_root

    json_path = project_root / target.root_dir / config.config_filename
    root = hook_cleanup_root(target, project_root)
    user_scope = target_user_scope(target)
    project = project_hook_config(root, json_path, user_scope=user_scope)
    try:
        # No ownership record, or one APM cannot read safely: nothing is proven
        # APM's to remove; ``apm audit --ci`` reports an unreadable record.
        if project and has_symlink_component(root, json_path.parent):
            if os.path.lexists(json_path.parent / "apm-hooks.json"):
                raise linked_config_refusal(root, json_path)
            return empty
        sidecar, owners = _sidecar_owners(json_path.parent / "apm-hooks.json")
        unreadable = False
    except (OSError, ValueError, TypeError):
        # A record APM cannot read safely proves nothing APM's to remove.
        sidecar, owners, unreadable = {}, Counter(), True
    name = integrator._get_package_name(package_info, project_root)
    markers = {name, integrator._get_hook_source_marker(package_info, project_root, name)}
    shown = f"{target.root_dir}/{config.config_filename}"
    if not sum(owners[marker] for marker in markers):
        # No record of this package: name what still runs its scripts (S4, R133).
        if diagnostics is not None:
            paths = (json_path, root, config, target)
            for line in _unrecorded_lines(paths, sidecar, name, markers, managed_files, unreadable):
                diagnostics.warn(line, package=name)
        return named_script_claims(project_root, target, name, markers, managed_files, diagnostics)
    if project and json_path.is_symlink():
        # Merge refuses this link at project scope; cleanup fails the same way.
        raise linked_config_refusal(root, json_path)
    # A directory, FIFO or unusable -g link refuses as merge does (R94 S6).
    merge_config_target(json_path, user_scope=user_scope)
    hooks = _owned_view(json_path, root, config, sidecar, user_scope)
    edited = kept_unproven_entries(hooks, sidecar, markers)
    retained = edited_records(hooks, sidecar, markers, edited)
    stats = integrator.reconcile_package_target_restriction(package_info, project_root, [target])
    if not stats["failed_paths"]:
        restore_records(json_path.parent / "apm-hooks.json", retained)
    if diagnostics is None:
        return kept_script_claims(project_root, target, name, markers, managed_files)
    if user_config.warn_refusals(stats, diagnostics, name):
        # housekeeping: one named [!], exit unchanged (#5596)
        return kept_script_claims(project_root, target, name, markers, managed_files)
    if stats["failed_paths"]:
        diagnostics.warn(
            kept_note(
                f"hook entries of {name} in {shown}",
                "the file could not be read or rewritten safely, so its scripts stay too",
                "Make it a readable, valid regular file (not a link or special file); "
                "the next install retires the entries and their scripts.",
            ),
            package=name,
        )
    elif edited:
        for line in _edited_notice(edited, name, shown):
            diagnostics.warn(line, package=name)
    return kept_script_claims(project_root, target, name, markers, managed_files)  # R94d


def unproven_hook_files(project_root: Path, lockfile: Any, keys: Any, targets: Any, kept=()):
    """Refusal lines for hook files of rows *keys* APM cannot prove it wrote (R94b).

    The recorded hash (ledger first) is the only proof: edited (S2) and unrecorded
    (S4) files are named; deleted (S3) and *kept* (preserved) files are not.
    """
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.integration.cleanup import managed_hook_prefixes
    from apm_cli.utils.content_hash import compute_file_hash

    if lockfile is None or not keys:
        return []
    snapshot = DeploymentLedgerCodec.cleanup_snapshot(lockfile, set(keys))
    prefixes = managed_hook_prefixes(targets)
    lines = []
    for path in sorted(snapshot.paths):
        if "://" in path or not path.startswith(prefixes) or path in kept:
            continue
        physical = project_root / path
        if not os.path.lexists(physical):
            continue
        recorded = snapshot.hashes.get(path)
        if recorded is None:
            lines.append(_refusal_note(f"hook file {path}", "apm.lock.yaml records no hash for it"))
        elif physical.is_symlink() or not physical.is_file():
            lines.append(_refusal_note(f"hook file {path}", "it is no longer a regular file"))
        elif compute_file_hash(physical) != recorded:
            lines.append(_refusal_note(f"hook file {path}", "it changed since APM deployed it"))
    return lines


def _script_prefixes(target_key: str, parent: str, name: str) -> tuple[str, ...]:
    """How a hook command names *name*'s deployed scripts below *parent*.

    Antigravity commands run from the hooks.json folder, so they name
    ``./hooks/<pkg>/`` rather than the project-relative path (#5551).
    """
    prefixes = (f"{parent}{name}/",)
    if target_key == "antigravity":
        prefixes += (f"./{parent.partition('/')[2]}{name}/",)
    return prefixes


def unrecorded_entry_notices(
    json_path: Path,
    root: Path | None,
    config,
    target,
    *,
    name: str,
    markers: set[str],
    managed_files,
    user_scope: bool,
    adopted: list | None = None,
) -> list[str]:
    """The S4 notices for *name*'s entries in *json_path* that no record proves (#5559).

    The one entry point for naming them, on install drop and merge alike,
    when the ``apm-hooks.json`` sidecar holds no record of *markers*. The
    evidence is the package's deployed hook scripts (*managed_files*, no
    I/O), an unreadable sidecar, or (R133) a missing sidecar for a config
    APM recorded writing. One file-level line per config per command. A merge
    passes the twins it *adopted*: those are APM's, not kept (R135, R151).
    """
    try:
        sidecar, owners = _sidecar_owners(json_path.parent / "apm-hooks.json")
        unreadable = False
    except (OSError, ValueError, TypeError):
        sidecar, owners, unreadable = {}, Counter(), True
    if any(owners[marker] for marker in markers):
        return []
    return _unrecorded_lines(
        (json_path, root, config, target),
        sidecar,
        name,
        markers,
        managed_files,
        unreadable,
        file_evidence=True,
        adopted=adopted or (),
    )


def _apm_wrote_unrecorded(json_path: Path) -> bool:
    """Whether *json_path*'s sidecar is missing although APM recorded writing the config."""
    from apm_cli.integration.config_file_provenance import config_file_origin

    if os.path.lexists(json_path.parent / "apm-hooks.json"):
        return False
    return config_file_origin(json_path) is not None


def _unrecorded_lines(
    paths, sidecar, name, markers, managed_files, unreadable, file_evidence=False, adopted=()
) -> list[str]:
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    json_path, root, config, target = paths
    scripts = f"{hook_scripts_parent(config.target_key, target.root_dir)}{name}/"
    by_script = scripts in _hook_script_claims(managed_files)
    # R133: an unreadable record, or a missing one for a config APM wrote, is
    # file-level evidence on its own; any unmarked entry may be APM's.
    if not (by_script or unreadable or (file_evidence and _apm_wrote_unrecorded(json_path))):
        return []
    user_scope = target_user_scope(target)
    view = _owned_view(json_path, root, config, sidecar, user_scope)
    kept = []
    if by_script:
        parent = hook_scripts_parent(config.target_key, target.root_dir)
        prefixes = _script_prefixes(config.target_key, parent, name)
        kept = [p for p in kept_unproven_entries(view, {}, markers, prefixes) if p not in adopted]
    if not kept and (unreadable or (file_evidence and _apm_wrote_unrecorded(json_path))):
        from apm_cli.integration.hook_shared_scope import (
            other_scope_scripts,
            runs_other_scope_script,
        )

        theirs = other_scope_scripts(target, json_path, user_scope=user_scope)
        kept = [  # R133 file-level evidence holds even when no entry runs the script
            (event, entry)  # but an entry the other scope sharing the file records is its (#5646)
            for event, entries in view.items()
            if isinstance(entries, list)
            for entry in entries
            if isinstance(entry, dict)
            and "_apm_source" not in entry
            and not runs_other_scope_script(_entry_commands(event, entry), theirs)
        ]
    kept = [pair for pair in kept if pair not in adopted]  # an adopted twin is APM's (R135)
    if not kept:
        return []
    shown = f"{target.root_dir}/{config.config_filename}"
    from apm_cli.core.invocation_memo import invocation_memo

    named = invocation_memo("hook-unrecorded-files")
    if named is not None and shown in named:
        return []  # One file-level line per config per command (R133).
    state = _record_state(json_path, sidecar, unreadable)
    lines = _unrecorded_notice(kept, shown, target.root_dir, state)
    if named is not None:
        named[shown] = (lines, kept)  # a later merge restates it to the end state (R151)
    return lines


def edited_entries_left_by_removal(
    project_root: Path, targets, lockfile, removed_files=frozenset(), *, refusing=False, owners=None
) -> list[str]:
    """Notices for hook entries a removal must leave behind (#5559), once per config.

    Uninstall retires every recorded entry and re-adds survivors'. A removed
    package's entry APM cannot prove stays: edited past its record, or its
    record lost while it runs a deployed script (*removed_files*).
    """
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_command_paths import hook_scripts_parent
    from apm_cli.integration.hook_exact_twin import never_refused
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    keep: set[str] = set()
    for locked in lockfile.get_all_dependencies() if lockfile is not None else ():
        try:
            ref = locked.to_dependency_ref()
            keep.update({dependency_hook_source_marker(ref), ref.get_unique_key()})
        except (AttributeError, TypeError, ValueError):
            continue
    notices = []
    for target in targets or ():
        config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
        if config is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        root = hook_cleanup_root(target, project_root)
        user_scope = target_user_scope(target)
        if project_hook_config(root, json_path, user_scope=user_scope) and has_symlink_component(
            root, json_path.parent
        ):
            continue
        try:
            sidecar, unreadable = _sidecar_owners(json_path.parent / "apm-hooks.json")[0], False
        except (OSError, ValueError, TypeError):
            sidecar, unreadable = {}, True
        hooks = _owned_view(json_path, root, config, sidecar, user_scope)
        if not hooks:
            continue
        shown = f"{target.root_dir}/{config.config_filename}"
        removed = {
            entry["_apm_source"]
            for entries in sidecar.values()
            if isinstance(entries, list)
            for entry in entries
            if _owned_entry(entry)
            and not is_local_bundle_hook_source(entry["_apm_source"])
            and (owners is None or entry["_apm_source"] in owners)  # only this run's removals
        } - keep
        reported: list = []
        for owner in sorted(removed):
            kept = kept_unproven_entries(hooks, sidecar, {owner})
            reported += kept  # a twin too, so the script leg never re-names it
            if refusing:  # a twin cleanup keeps is never refused (R189, R189c)
                kept = [pair for pair in kept if not never_refused(*pair, hooks, sidecar, owner)]
            if kept:
                notices += _edited_notice(kept, owner, shown, refusing=refusing)
        parent = hook_scripts_parent(config.target_key, target.root_dir)
        for name in sorted(_claimed_packages(removed_files, parent)):
            scripts = _script_prefixes(config.target_key, parent, name)
            kept = [
                pair
                for pair in kept_unproven_entries(hooks, {}, {name}, scripts)
                if pair not in reported
            ]
            state = _record_state(json_path, sidecar, unreadable)
            # A record APM removed itself, for a config the lock no longer claims, is
            # not lost evidence: the entry is the user's, named once, not refused (R133).
            if kept and not (refusing and state == "is missing" and shown not in removed_files):
                notices += (
                    _unrecorded_refusal(kept, name, shown, target.root_dir, state)
                    if refusing
                    else _unrecorded_notice(kept, shown, target.root_dir, state)
                )
    return notices


def edited_entry_notice(
    project_root: Path, target, markers: set[str], owner: str, *, refusing: bool = False
) -> list[str]:
    """The notices for *owner*'s unproven candidates left in *target*'s merged config (R94, R100).

    Empty when the config is linked at project scope, has no readable
    sidecar, or holds no candidate of *markers*.
    """
    view = _target_view(project_root, target)
    if view is None:
        return []
    _sidecar_path, sidecar, hooks, shown = view
    kept = kept_unproven_entries(hooks, sidecar, markers)
    return _edited_notice(kept, owner, shown, refusing=refusing)


def kept_entry_claims(project_root: Path, target, markers: set[str]):
    """The sidecar path and the records of *markers*' edited entries to keep claimed (R134).

    Taken before a retirement rewrites the sidecar; pass the result to
    :func:`restore_records` once it has. ``None`` when there is nothing to keep.
    """
    view = _target_view(project_root, target)
    if view is None:
        return None
    sidecar_path, sidecar, hooks, _shown = view
    records = edited_records(
        hooks, sidecar, markers, kept_unproven_entries(hooks, sidecar, markers)
    )
    return (sidecar_path, records) if records else None


def _target_view(project_root: Path, target):
    """*target*'s sidecar path, sidecar, owned hook view and shown path, or ``None``."""
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    if config is None:
        return None
    json_path = project_root / target.root_dir / config.config_filename
    root = hook_cleanup_root(target, project_root)
    user_scope = target_user_scope(target)
    if project_hook_config(root, json_path, user_scope=user_scope) and has_symlink_component(
        root, json_path.parent
    ):
        return None
    sidecar_path = json_path.parent / "apm-hooks.json"
    try:
        sidecar = _sidecar_owners(sidecar_path)[0]
    except (OSError, ValueError, TypeError):
        return None
    if not sidecar:
        return None
    hooks = _owned_view(json_path, root, config, sidecar, user_scope)
    return sidecar_path, sidecar, hooks, f"{target.root_dir}/{config.config_filename}"


def edited_records(hooks: dict, sidecar: dict, markers: set[str], kept: list) -> dict:
    """The records of *markers* whose entry the user edited and that stay claimed (R134).

    A record no marked entry matches any more, with an edited candidate left
    in its slot. A record that matched an entry (a removed proven copy) is
    not kept for a user's byte-identical twin: that would make the twin
    look proven, and the next run would remove it.
    """
    on_disk = Counter(
        _content_key(entry)
        for entries in hooks.values()
        if isinstance(entries, list)
        for entry in entries
        if _owned_entry(entry) and entry["_apm_source"] in markers
    )
    retained: dict[str, list[dict]] = {}
    seen: set[tuple[str, str]] = set()  # *markers* spell one owner: one slot per content (R163)
    for event, records in sidecar.items():
        for record in records if isinstance(records, list) else ():
            if not (_owned_entry(record) and record["_apm_source"] in markers):
                continue
            key = _content_key(record)
            if (event, key) in seen:
                continue
            seen.add((event, key))
            if on_disk[key]:
                on_disk[key] -= 1
            elif any(e == event and _same_slot(record, entry, event) for e, entry in kept):
                retained.setdefault(event, []).append(record)
    return retained


def restore_records(sidecar_path: Path, records: dict) -> None:
    """Put *records* back into the sidecar a retirement rewrote (R134)."""
    if not records:
        return
    try:
        data = read_hook_object(sidecar_path, regular_only=True)
    except (OSError, ValueError, TypeError):
        return
    for event, kept in records.items():
        entries = data.setdefault(event, [])
        if isinstance(entries, list):
            entries.extend(record for record in kept if record not in entries)
    write_hook_sidecar(sidecar_path, data)


def _claimed_packages(files, parent: str) -> set[str]:
    """Package directory names below *parent* among deployed *files*."""
    return {
        rel[len(parent) :].split("/", 1)[0]
        for rel in map(str, files or ())
        if rel.startswith(parent) and "/" in rel[len(parent) :]
    }


def _refusal_note(subject: str, reason: str) -> str:
    """An uninstall refusal line (R94b): nothing was kept or changed, so no "Kept"."""
    return f"Cannot remove {subject}: {reason}."


def _edited_notice(kept: list, owner: str, shown: str, *, refusing: bool = False) -> list[str]:
    """One [!] line per remaining candidate of *owner*, with its next step (R100, R132r).

    Never called theirs (not proven): it says what it matches and what to do;
    its record stays (R134). A twin the R189c owner named is skipped. Exit 0.
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.integration.hook_exact_twin import named_twin
    from apm_cli.utils.diagnostics import printable_ascii_text

    lines = []
    for event, entry in (pair for pair in kept if refusing or not named_twin(shown, *pair)):
        matcher = entry.get("matcher") if isinstance(entry.get("matcher"), str) else "(no matcher)"
        slot = printable_ascii_text(f"{owner}'s former {event}/{matcher}")
        subject = f"a hook entry in {shown} that matches {slot} entry"
        subject += _commands_suffix([(event, entry)])
        lines.append(
            _refusal_note(subject, "APM cannot prove it wrote it")
            if refusing
            else kept_note(
                subject,
                "it differs from what APM deployed, so APM did not remove it",
                "Remove it yourself if it is no longer wanted, or restore the deployed "
                "entry so the next install retires it.",
            )
        )
    return list(dict.fromkeys(lines))


def _unrecorded_notice(kept: list, shown: str, root_dir: str, state: str) -> list[str]:
    """The ONE file-level [!] line when no record proves which entries APM wrote (R133).

    The evidence is about the file, not a package: the line names no
    package, keeps every entry and gives the next step. Exit stays 0.
    """
    from apm_cli.core.remediation import kept_note

    if not kept:
        return []
    return [
        kept_note(
            f"the hook entries in {shown}",
            f"{root_dir}/apm-hooks.json {state}, so APM cannot prove which hook entries "
            f"APM wrote in {shown}; all kept",
            "Remove any hook entry you no longer want from it yourself.",
        )
    ]


def _unrecorded_refusal(kept: list, name: str, shown: str, root_dir: str, state: str) -> list[str]:
    """One uninstall refusal line per entry still running *name*'s former script (R94b, S4)."""
    from apm_cli.utils.diagnostics import printable_ascii_text

    lines = []
    for pair in kept:
        subject = f"a hook entry in {shown} that runs {printable_ascii_text(name)}'s former script"
        subject += _commands_suffix([pair])
        lines.append(_refusal_note(subject, f"{root_dir}/apm-hooks.json {state}"))
    return list(dict.fromkeys(lines))


def _owned_view(
    json_path: Path, root: Path | None, config, sidecar: dict, user_scope: bool
) -> dict:
    """The config's hook events with ownership restored from *sidecar*; ``{}`` if unreadable."""
    try:
        config_file = user_link_target(json_path, root, user_scope=user_scope)
        hooks = read_hook_object(config_file, regular_only=True).get(config.event_container_key)
    except (OSError, ValueError, TypeError, AttributeError):
        return {}  # the retirement reports an unreadable config
    if not isinstance(hooks, dict):
        return {}
    reinject_apm_source_from_sidecar(hooks, sidecar)
    return hooks


def kept_unproven_entries(
    hooks: dict, sidecar: dict, markers: set[str], scripts: tuple[str, ...] = ()
) -> list[tuple[str, dict]]:
    """Entries still on disk that may be owner *markers*' but are not proven (R94, R100).

    The one identity rule for hook retirement (install drop and uninstall).
    PROVEN: the entry carries the owner's marker, inline or restored by
    :func:`reinject_apm_source_from_sidecar` (exact event + matcher +
    command); only proven entries are removed (S1). CANDIDATE: an unmarked
    entry matching an owner's record on event + matcher (none is a matcher)
    or a recorded command, kept and named (S2), a user's twin too; never one
    running a script only another owner's record runs (R179). With no record
    of the owner, one running its deployed *scripts* (S4). A deleted entry's
    record names nothing (S3); others never return (S5); each returns once.
    """
    from apm_cli.integration.hook_candidate_scope import runs_another_owners_script

    records = [
        (event, record)
        for event, entries in sidecar.items()
        if isinstance(entries, list)
        for record in entries
        if _owned_entry(record) and record["_apm_source"] in markers
    ]
    kept: list[tuple[str, dict]] = []
    for event, entries in hooks.items():
        for entry in entries if isinstance(entries, list) else ():
            if not isinstance(entry, dict) or "_apm_source" in entry:
                continue
            if records:
                candidate = any(
                    record_event == event and _same_slot(record, entry, event)
                    for record_event, record in records
                )
            else:
                candidate = any(
                    prefix in command
                    for command in _entry_commands(event, entry)
                    for prefix in scripts
                )
            candidate = candidate and not runs_another_owners_script(event, entry, sidecar, markers)
            if candidate and (event, entry) not in kept:
                kept.append((event, entry))
    return kept


def _same_slot(record: dict, entry: dict, event: str) -> bool:
    if record.get("matcher") == entry.get("matcher"):
        return True
    return bool(set(_entry_commands(event, record)) & set(_entry_commands(event, entry)))


def _entry_commands(event: str, entry: dict) -> list[str]:
    """The commands a merged entry runs, read by the hook grammar (handlers, not metadata)."""
    from apm_cli.install.hook_script_refs import hook_commands

    return hook_commands({"hooks": {event: [entry]}})


def _hook_script_claims(managed_files) -> frozenset[str]:
    """Every directory prefix of *managed_files*, indexed once per command (#5559)."""
    from apm_cli.core.invocation_memo import invocation_memo

    if not managed_files:
        return frozenset()
    memo = invocation_memo("hook-script-claims")
    cached = memo.get("claims") if memo is not None else None
    if cached is not None and cached[0] is managed_files:
        return cached[1]
    claims = frozenset(
        rel[: index + 1]
        for rel in map(str, managed_files)
        for index, char in enumerate(rel)
        if char == "/"
    )
    if memo is not None:
        memo["claims"] = (managed_files, claims)
    return claims


def _record_state(json_path: Path, sidecar: dict, unreadable: bool) -> str:
    if unreadable:
        return "is unreadable"
    if sidecar:
        return "has no record of it"
    return "is missing" if not (json_path.parent / "apm-hooks.json").exists() else "is empty"


def _commands_suffix(entries: list[tuple[str, dict]]) -> str:
    from apm_cli.utils.diagnostics import printable_ascii_text

    commands = list(
        dict.fromkeys(c for event, entry in entries for c in _entry_commands(event, entry))
    )
    if not commands:
        return ""
    return f" (command: {printable_ascii_text('; '.join(commands))})"


_SIDECAR_MEMO = "hook-ownership-sidecars"


def _sidecar_owners(path: Path) -> tuple[dict[str, Any], Counter]:
    """A sidecar and its per-owner entry counts, parsed once per command (#5541).

    Every package without hooks probes each target's sidecar, so the parse
    is shared through the invocation memo; the sidecar writers drop it.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_SIDECAR_MEMO)
    key = str(path)
    if memo is not None and key in memo:
        cached = memo[key]
        if isinstance(cached, Exception):
            raise cached
        return cached
    try:
        sidecar = read_hook_object(path, regular_only=True)
        owners = Counter(
            entry["_apm_source"]
            for entries in sidecar.values()
            if isinstance(entries, list)
            for entry in entries
            if _owned_entry(entry)
        )
    except (OSError, ValueError, TypeError) as exc:
        if memo is not None:
            memo[key] = exc
        raise
    if memo is not None:
        memo[key] = (sidecar, owners)
    return sidecar, owners


def _forget_sidecar(path: Path) -> None:
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_SIDECAR_MEMO)
    if memo is not None:
        memo.pop(str(path), None)
