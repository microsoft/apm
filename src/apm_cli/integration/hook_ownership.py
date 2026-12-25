"""Canonical ownership helpers for merged native hook configuration."""

from __future__ import annotations

import errno
import json
import logging
import os
from collections import Counter
from collections.abc import Callable
from enum import Enum
from functools import partial
from pathlib import Path
from typing import Any

from apm_cli.core.scope import manifest_file
from apm_cli.deps.lockfile_write_authority import lockfile_exists
from apm_cli.integration import user_config_reader as user_config
from apm_cli.integration import write_seam
from apm_cli.integration.hook_config_io import regular_bytes, shown_config_path
from apm_cli.integration.hook_config_ownership import (
    read_config_past_its_sidecar,
    read_hook_sidecar,
    scope_owns_hook_config,
)
from apm_cli.integration.hook_dependency_sources import (
    add_dependency_source,
    bounded_dependency_hook_sources,
    safe_dependency_path,
)
from apm_cli.integration.hook_event_validation import (
    _owned_entry,
    _refuse_non_text_marker,
    reinject_apm_source_from_sidecar,
    special_hook_config_refusal,
)
from apm_cli.integration.hook_event_validation import canonical_hook_order as canonical_hook_order
from apm_cli.integration.hook_event_validation import (
    require_hook_event_lists as require_hook_event_lists,
)
from apm_cli.integration.hook_script_operands import EarlierHomeSpelling
from apm_cli.integration.user_config_reader import reject_duplicate_keys, reject_non_json_constant
from apm_cli.utils.path_security import (
    NotRegularFileError,
    PathTraversalError,
    first_symlink_component,
    has_symlink_component,
    open_regular_file,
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
    """At user scope, the path cleanup reads and writes for a linked merged hook config.

    A dotfiles-managed link stays a link and its target is updated in place
    (#5541); project scope refuses links instead. Under ``-g`` the link itself
    is returned once judged: its reads and writes bind to the directory its
    verdict judged (held for an enclosing ``atomic_io.link_site_scope``).
    """
    return _cleanup_link(json_path, root, user_scope=user_scope)[0]


def _cleanup_link(json_path: Path, root: Path | None, *, user_scope: bool) -> tuple[Path, bool]:
    """(the path cleanup reads and writes, whether it writes through a user's link)."""
    if project_hook_config(root, json_path, user_scope=user_scope) or not json_path.is_symlink():
        return json_path, False
    from apm_cli.utils.path_security import owned_link_target, user_link_policy_active

    if user_link_policy_active():
        from apm_cli.utils.atomic_io import hold_link_site

        try:
            hold_link_site(json_path, followed=False)
        except OSError:
            # Another user's link or target, or one into APM's or a package's tree,
            # is never rewritten or deleted (#5578, #5648).
            _refuse_unfollowed_cleanup_link(json_path)
            return json_path, False
        return json_path, True
    if owned_link_target(json_path) is None:
        # Another user's link or target, or one into APM's or a package's tree, is
        # never rewritten or deleted (#5578, #5648).
        return json_path, False
    try:
        return json_path.resolve(strict=True), True
    except (OSError, RuntimeError):
        return json_path, False


def _refuse_unfollowed_cleanup_link(json_path: Path) -> None:
    """Raise for a -g config link cleanup cannot write through; a dangling one is left."""
    if not os.path.exists(json_path):
        return
    if not os.path.isfile(json_path):
        # The file-type verdict comes first (R125): a FIFO, socket,
        # device or directory is refused for what it is (#5561).
        raise PathTraversalError(
            special_hook_config_refusal(json_path, json_path.parent, user_scope=True)
        )
    raise foreign_link_refusal(json_path)


def read_user_hook_object(
    path: Path, *, shown: str | None = None, regular_only: bool = True
) -> dict[str, Any]:
    """A config :func:`user_link_target` named, as :func:`read_hook_object` reads it.

    A ``-g`` link written through is read in the directory its verdict judged;
    anything else is read as a regular file only (a link refused).
    """
    from apm_cli.utils.path_security import user_link_policy_active

    if not (path.is_symlink() and user_link_policy_active()):
        return read_hook_object(path, regular_only=regular_only, shown=shown)
    try:
        raw = _merged_config_bytes(path, user_scope=True)
    except FileNotFoundError:
        return {}
    return user_config.parse_hook_document(raw, path, shown)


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

    A linked config (or directory above it below the project root) holding an
    APM entry of this scope is refused at project scope, HOME included (#5587);
    a link APM never wrote is left alone. Checked before any change. ``-g`` yields nothing.
    """
    named = []
    for target, json_path, _sidecar, root in _merged_hook_configs(project_root, targets):
        if not project_hook_config(root, json_path, user_scope=target_user_scope(target)):
            continue
        try:
            linked = first_symlink_component(root, json_path) is not None
        except (OSError, ValueError):
            linked = True
        if linked and scope_owns_hook_config(target, json_path):
            named.append(_shown_link(project_root, root, json_path))
    return named


def merged_hook_sources(project_root: Path, targets: Any):
    """Yield the owners of merged entries cleanup can remove in this scope."""
    from apm_cli.integration.hook_config_ownership import _marked_entries
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_shared_scope import wipe_owner

    for target, path, sidecar, root in _merged_hook_configs(project_root, targets):
        user_scope = target_user_scope(target)
        try:
            data, records = read_cleanup_hook_configs(path, sidecar, root, user_scope=user_scope)
        except (OSError, ValueError):
            continue
        hooks = data.get(_MERGE_HOOK_TARGETS[target.name].event_container_key)
        if not isinstance(hooks, dict):
            continue
        reinject_apm_source_from_sidecar(hooks, records)
        shared = wipe_owner(target, path, project_root, targets)
        for event, entry in _marked_entries(hooks):
            if _owned_entry(entry) and not shared.keeps(entry, event):
                yield entry["_apm_source"]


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
    project_root: Path,
    targets: Any,
    unparseable: list[str] | None = None,
    unfollowable: list[str] | None = None,
) -> list[str]:
    """Merged hook configs uninstall's hook sync would refuse to read (#5593, #5602 review).

    The sync reads every config whose sidecar records an owner (a survivor's too)
    or cannot be read; one recording nothing it skips. Read-only: a dry run refuses alike.
    Each refusal is named lexically: ``~/`` only below HOME at user scope,
    an external root's absolute path otherwise. A config that is not valid JSON
    adds the parse owner's message to *unparseable* instead (#5609); one that is
    not a regular file is named with the others. At user scope a config that is a
    link resolving nowhere (a loop, a missing target) would read as empty and its
    entries' record be dropped: its one link refusal goes to *unfollowable* (#7321),
    else the config is named with the others.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.user_config_reader import UnparseableUserConfigError
    from apm_cli.utils.user_link_policy import unresolved_link_refusal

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
        if user_scope and json_path.is_symlink():
            if refusal := unresolved_link_refusal(json_path, kind="file"):
                if unfollowable is not None:
                    unfollowable.append(refusal)
                else:
                    named.append(json_path.as_posix())
                continue
        box = _MERGE_HOOK_TARGETS[target.name].event_container_key  # 'hooks: []' named (QL)
        try:
            read_config_past_its_sidecar(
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
    rewritten in place and the link stays a link. The link itself is returned;
    its read and write bind to the directory its verdict judged (held for an
    enclosing ``atomic_io.link_site_scope``). A link that resolves to no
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
    from apm_cli.utils.path_security import publish_sites_supported

    if not publish_sites_supported():  # Windows: the link's target, judged by path
        return _resolved_merge_target(json_path)
    from apm_cli.utils.atomic_io import hold_link_site

    try:
        # Another user's link, or one into APM's or a package's tree, is refused
        # (#5648); inside a link_site_scope the judged file's directory stays open.
        hold_link_site(json_path, followed=False)
    except OSError:
        if os.path.isfile(json_path):
            raise foreign_link_refusal(json_path) from None
        raise _not_regular_merge_link(json_path) from None
    return json_path


def _resolved_merge_target(json_path: Path) -> Path:
    """The regular file a user-scope config link names, where no directory can be held."""
    try:
        target = json_path.resolve(strict=True)
        usable = target.is_file()
    except (OSError, RuntimeError):
        usable = False
    if not usable:
        raise _not_regular_merge_link(json_path)
    from apm_cli.utils.path_security import owned_link_target

    # Another user's link, or one into APM's or a package's tree (#5648).
    if owned_link_target(json_path) is None:
        raise foreign_link_refusal(json_path)
    return target


def _not_regular_merge_link(json_path: Path) -> PathTraversalError:
    shown = shown_config_path(json_path, None, user_scope=True)
    return PathTraversalError(
        f"Refusing to merge hooks through a linked config that is not a regular file: "
        f"{shown}. Point the link at a regular file or remove it, then retry."
    )


def cleanup_config_target(
    json_path: Path, root: Path | None, *, user_scope: bool
) -> tuple[Path, Path | None]:
    """The file cleanup rewrites and the root an emptied file may be deleted under.

    A user-scope link is followed to its target, which is rewritten in place
    and never deleted: removing it would leave the user's link dangling
    (#5541). So a followed link yields no deletion root.
    """
    target, followed = _cleanup_link(json_path, root, user_scope=user_scope)
    return target, (None if followed else root)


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
    sidecar = read_hook_sidecar(sidecar_path) if sidecar_path else {}
    if sidecar_path:
        _refuse_non_text_marker(sidecar, sidecar_path)  # one owner: never ignored (1b)
    # A user-scope link was resolved by user_link_target: the file read is never
    # a link, FIFO or device, so a special target raises instead of blocking.
    config = user_link_target(json_path, root, user_scope=user_scope)
    shown = user_config.display_path(json_path, root if project else None, user_scope=user_scope)
    data = read_user_hook_object(config, shown=shown)
    if container:  # one shape decision for preflight, retire and uninstall (QL)
        user_config.require_object_member(data, container, shown)
    return data, sidecar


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
    # A -g link is judged here: its site is held, or (Windows) its target is read.
    json_path = merge_config_target(json_path, user_scope=user_scope)
    # Never blocks: a FIFO, socket or device (or, at user scope, a link to
    # one) is refused by name instead of read (#5561).
    try:
        raw = _merged_config_bytes(json_path, user_scope=user_scope)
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


def _merged_config_bytes(json_path: Path, *, user_scope: bool) -> bytes:
    """A merged config's bytes; a user-scope link is read in its judged directory."""
    if user_scope and json_path.is_symlink():
        from apm_cli.utils.atomic_io import borrowed_link_site, read_at_site

        if not os.path.exists(json_path):
            raise FileNotFoundError(errno.ENOENT, "a link to a missing file", str(json_path))
        if not os.path.isfile(json_path):
            raise NotRegularFileError(str(json_path))
        try:
            with borrowed_link_site(json_path, followed=False) as site:
                return read_at_site(site)
        except OSError:
            raise foreign_link_refusal(json_path) from None
    with open_regular_file(json_path, follow_links=user_scope) as handle:
        return handle.read()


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


def canonicalize_hook_sidecar(sidecar_bytes: bytes) -> bytes:
    """Compare all ownership content without depending on JSON object-key order.

    Keep list order and every field, including ownership markers. Reject
    duplicate keys and non-JSON constants rather than normalizing invalid input.
    """
    # The integrator reads sidecars as UTF-8; json.loads(bytes) would also
    # accept UTF-16/32 files that the next install cannot read.
    sidecar = json.loads(
        sidecar_bytes.decode("utf-8"),
        object_pairs_hook=reject_duplicate_keys,
        parse_constant=reject_non_json_constant,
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

    config = user_config.parse_strict_json(config_bytes, object_pairs_hook=reject_duplicate_keys)
    sidecar = json.loads(sidecar_bytes, object_pairs_hook=reject_duplicate_keys)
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

    ``unmanaged_files`` counts these as managed, attested by committed records
    (content is not re-bound). A config and its ``apm-hooks.json`` count only
    while both are regular, unlinked, strict JSON objects; every sidecar
    ``_apm_source`` names a locked dependency or a local bundle apm.yml grants
    ``hooks: true``; and each hooks event holds exactly the sidecar's entries.
    Keys outside the hooks container count at file granularity; anything else
    stays unmanaged (fail closed).
    """
    from apm_cli.install.manifest_reconcile import merge_hook_config_projection_specs
    from apm_cli.integration.targets import KNOWN_TARGETS

    try:
        sources = {
            dependency_hook_source_marker(locked.to_dependency_ref())
            for locked in lock.get_package_dependencies()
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
        raw, object_pairs_hook=reject_duplicate_keys, parse_constant=reject_non_json_constant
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


def _lockfile_identities(lockfile, apm_modules: Path) -> list[tuple[str, str]]:
    """Return ``(relative_install_path, canonical_marker)`` for package dependencies."""
    identities: list[tuple[str, str]] = []
    for locked_dependency in lockfile.get_package_dependencies():
        dependency = locked_dependency.to_dependency_ref()
        identities.append(
            (
                dependency.get_install_path(apm_modules).relative_to(apm_modules).as_posix(),
                dependency_hook_source_marker(dependency),
            )
        )
    return identities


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
        return _lockfile_identities(lockfile, project_root / "apm_modules"), True
    except (AttributeError, OSError, TypeError, ValueError, KeyError):
        return [], False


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


def _lock_root_holding(package_info, dependency_ref, project_root: Path) -> Path:
    """The lockfile directory whose ``apm_modules`` holds the package: *project_root*,
    or ``$APM_HOME`` at user scope, where files deploy under HOME instead."""
    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.core.scope import InstallScope, get_apm_dir

    install_path = getattr(package_info, "install_path", None)
    if install_path is None:
        return project_root
    try:
        for root in (project_root, get_apm_dir(InstallScope.USER)):
            expected = dependency_ref.get_install_path(root / APM_MODULES_DIR)
            if os.path.realpath(expected) == os.path.realpath(install_path):
                return root
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    return project_root


def _leaf_identities_from_lockfile(lockfile, legacy_marker: str) -> set[str]:
    try:
        identities = _lockfile_identities(lockfile, Path("apm_modules"))
    except (AttributeError, OSError, TypeError, ValueError, KeyError):
        return set()
    return {
        canonical_identity
        for relative_path, canonical_identity in identities
        if Path(relative_path).name == legacy_marker
    }


def _dependency_legacy_marker_is_unambiguous(
    dependency_ref,
    project_root: Path,
    legacy_marker: str,
    *,
    package_info=None,
    lockfile=None,
    user_scope: bool | None = None,
) -> bool:
    if dependency_ref is None:
        return False
    canonical = dependency_hook_source_marker(dependency_ref)
    if lockfile is not None:
        matching = _leaf_identities_from_lockfile(lockfile, legacy_marker)
        lockfile_readable = True
        is_user_scope = bool(user_scope)
    else:
        lock_root = _lock_root_holding(package_info, dependency_ref, project_root)
        matching, lockfile_readable = _leaf_identities(lock_root, legacy_marker)
        is_user_scope = lock_root != project_root
    if not lockfile_readable or matching != {canonical}:
        return False
    if not is_user_scope:
        return True
    if legacy_marker == "_local":
        return False  # the user's own root hooks there, never a dependency's (as before)
    # A project rooted at HOME shares the user-scope config files; a leaf its own
    # lock also names may be that project's record, so it stays unattributed.
    shared, shared_readable = _leaf_identities(project_root, legacy_marker)
    if shared_readable:
        return not shared
    return _no_lock(project_root)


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
    return _dependency_legacy_marker_is_unambiguous(
        dependency_ref,
        project_root,
        legacy_marker,
        package_info=package_info,
    )


def resolve_hook_source_markers(
    primary: str,
    package_name: str,
    project_root: Path,
    *,
    root_local: bool = False,
    dependency_ref=None,
    package_info=None,
    lockfile=None,
    user_scope: bool | None = None,
    dependency_sources: set[str] | None = None,
) -> tuple[str, frozenset[str]]:
    """Return ``(primary, legacy_markers)`` for one hook owner (install and audit).

    The single authority deciding which legacy leaf marker is safe to attribute
    to *primary*:
    - Root-local package: *package_name* is not claimed by any installed dependency.
    - Dependency: the owning lockfile maps *package_name* only to *primary*, and
      at user scope no project lock at *project_root* also claims it.
    """
    legacy: set[str] = set()
    if primary != package_name:
        root_legacy_is_unambiguous = False
        if root_local:
            known_dependency_sources = (
                dependency_sources
                if dependency_sources is not None
                else dependency_hook_sources(project_root)
            )
            root_legacy_is_unambiguous = package_name not in known_dependency_sources
        if root_legacy_is_unambiguous or _dependency_legacy_marker_is_unambiguous(
            dependency_ref,
            project_root,
            package_name,
            package_info=package_info,
            lockfile=lockfile,
            user_scope=user_scope,
        ):
            legacy.add(package_name)
    return primary, frozenset(legacy)


def _no_lock(root: Path) -> bool:
    from apm_cli.deps import lockfile as lock

    return not (
        lockfile_exists(lock.get_lockfile_path(root)) or (root / lock.LEGACY_LOCKFILE_NAME).exists()
    )


def _leaf_identities(lock_root: Path, legacy_marker: str) -> tuple[set[str], bool]:
    identities, lockfile_readable = lockfile_dependency_identities(lock_root)
    matching = {
        canonical_identity
        for relative_path, canonical_identity in identities
        if Path(relative_path).name == legacy_marker
    }
    return matching, lockfile_readable


class Leaf(Enum):  # per entry: is what the package installs now, kept and named, not judged,
    PROVEN, KEEP_AND_NAME, NOT_GATED, EMPTY_RENDER = range(4)  # or it installs nothing there now


def leaf_entry_keep(target: Any, json_path: Path, markers: Any) -> Callable[..., bool] | None:
    """:func:`leaf_entry_verdict` as a keep predicate, an empty render kept and named;
    not judged is not kept here."""
    verdict = leaf_entry_verdict(target, json_path, markers, keep_empty=True)
    return None if verdict is None else lambda e, ev=None: verdict(e, ev) is Leaf.KEEP_AND_NAME


def leaf_entry_verdict(target: Any, json_path: Path, markers: Any, *, keep_empty: bool = False):
    """At user scope, PROVEN only when an entry marked with a package's last name segment,
    without the marker and in its own event, equals what the package in ``$APM_HOME``'s
    lock installs now, or that render with the home prefix it writes before APM's own
    ``<root>/hooks/<name>/`` path removed or written as the absolute home folder. A record
    never proves it: an install rebuilds the records from every marked entry, edits too.
    ``None`` when no such marker is retired."""
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_source_cleanup import (
        _inline_marked,
        _name_leaf_entry,
        leaf_markers,
    )

    leaves = leaf_markers(markers)
    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    if not leaves or config is None or not target_user_scope(target):
        return None
    renders: dict[str, Any] = {}
    inline: list[set | None] = []

    def keep(entry: object, event: str | None = None) -> Leaf:
        leaf = entry.get("_apm_source") if isinstance(entry, dict) else None
        if leaf not in leaves:
            return Leaf.NOT_GATED
        if leaf not in renders:
            renders[leaf] = _leaf_render(target, config, json_path, leaf, markers)
        if renders[leaf] is None:
            return Leaf.NOT_GATED  # not a package this home's lock names (the user's own)
        package, exact, homed = renders[leaf]
        # Within the entry's own event only; a caller without one proves nothing.
        key = _content_key(entry)
        if any(key in (keys or {}).get(event, ()) for keys in (exact, homed)):
            return Leaf.PROVEN
        if exact is not None and not any(exact.values()) and not keep_empty:
            return Leaf.EMPTY_RENDER
        if not inline:
            inline.append(_inline_marked(json_path, config.event_container_key))
        marked = inline[0] is None or (event, leaf, key) in inline[0]
        _name_leaf_entry(json_path, entry, event, package, read=exact is not None, marked=marked)
        return Leaf.KEEP_AND_NAME

    return keep


def _leaf_render(target: Any, config: Any, json_path: Path, leaf: str, markers: Any):
    """(package, its render's keys now, and without the home folder) per event; the keys
    are None when unreadable. None when the lock is readable, or absent (a fresh home),
    and names no such package."""
    from types import SimpleNamespace

    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.core.scope import InstallScope, get_apm_dir
    from apm_cli.install.withheld_merged_hooks import _rendered_keys
    from apm_cli.integration.hook_integrator import HookIntegrator

    lock_root = get_apm_dir(InstallScope.USER)
    identities, readable = lockfile_dependency_identities(lock_root)
    rows = [(r, c) for r, c in identities if Path(r).name == leaf and c in markers]
    if not rows and (readable or _no_lock(lock_root)):
        return None
    named = [m for m in markers if isinstance(m, str) and m.rsplit("/", 1)[-1] == leaf]
    package = rows[0][1] if len(rows) == 1 else max(named, key=len, default=leaf)
    if len(rows) != 1:
        return package, None, None
    install_path = safe_dependency_path(lock_root / APM_MODULES_DIR, rows[0][0])
    if install_path is None or not install_path.is_dir():
        return package, None, None
    deploy_root = json_path.parent
    for _ in Path(target.root_dir).parts:
        deploy_root = deploy_root.parent
    home = HookIntegrator._home_reference_for_hook_rewrite(target, True)
    render = partial(
        _rendered_keys, HookIntegrator(), SimpleNamespace(install_path=install_path), leaf,
        target, config, deploy_root, True, target.name != "gemini",
    )  # fmt: skip  # an untranslated Gemini matcher is not today's render
    # APM's own path under home, removed (0.12.0, 0.13.0) or after the absolute home (0.24.1).
    at_home = deploy_root.resolve() == Path.home().resolve()
    absolute = {str(deploy_root), str(deploy_root.resolve())} if at_home else set()
    if target.name not in ("claude", "codex", "gemini"):
        absolute = set()
    homes = absolute | ({home.reference} if home and home.reference else set())
    owns = {json.dumps(f"{h}/{target.root_dir}/hooks/{leaf}/")[1:-1] for h in homes}
    try:
        exact = render()
        # Earlier APMs' own bytes, re-rendered from source: an author literal is unchanged.
        # Always rendered: a plain root can still hold a script name #7711 now escapes.
        prior = render(home_reference=EarlierHomeSpelling(home)) if home else exact
        homed = {event: set(keys) for event, keys in prior.items()}
        if absolute and any(o in k for f in prior.values() for k in f for o in owns):
            for new in ["", *absolute]:  # only when a home form can differ: renders cost I/O
                for event, keys in render(home_reference=EarlierHomeSpelling(home, new)).items():
                    homed.setdefault(event, set()).update(keys)
    except (AttributeError, OSError, TypeError, ValueError, KeyError):
        return package, None, None
    return package, _keys_by(exact), _keys_by(homed)


def _keys_by(keys: dict[str, set[str]]) -> dict[str, set[str]]:
    """Re-key compact render keys as :func:`_content_key` spells them."""
    parse = user_config.parse_user_json
    return {e: {_content_key(parse(k, Path("<render>"))) for k in f} for e, f in keys.items()}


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


def retire_unshipped_hooks(
    integrator, package_info, project_root: Path, target, diagnostics, managed_files=None
):
    """Retire a package's merged entries for *target* once it ships no hooks there (#5541).

    Only entries carrying the package's marker go, and only from a config whose
    sidecar records it (one sidecar open otherwise). An unproven entry stays,
    named with its current command (#5559). Returns an empty integration result.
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
        # housekeeping: one named [!], exit unchanged (#5596); its scripts stay claimed (R94d)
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
        from apm_cli.integration.hook_edited_notice import _edited_notice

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


def _holds_inline_record(view: dict) -> bool:
    """Whether a config view carries the legacy inline ``_apm_source`` record form."""
    return any(
        isinstance(entry, dict) and "_apm_source" in entry
        for entries in view.values()
        if isinstance(entries, list)
        for entry in entries
    )


def _unrecorded_lines(
    paths, sidecar, name, markers, managed_files, unreadable, file_evidence=False, adopted=()
) -> list[str]:
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    json_path, root, config, target = paths
    scripts = f"{hook_scripts_parent(config.target_key, target.root_dir)}{name}/"
    by_script = scripts in _hook_script_claims(managed_files)
    # R133: an unreadable record, or a missing one for a config APM wrote, is
    # file-level evidence on its own; any unmarked entry may be APM's.
    wrote = file_evidence and _apm_wrote_unrecorded(json_path)
    if not (by_script or unreadable or wrote):
        return []
    user_scope = target_user_scope(target)
    view = _owned_view(json_path, root, config, sidecar, user_scope)
    # R188: a pre-sidecar config carries its record inline, on the entries APM wrote.
    wrote = wrote and not _holds_inline_record(view)
    kept = []
    if by_script:
        parent = hook_scripts_parent(config.target_key, target.root_dir)
        prefixes = _script_prefixes(config.target_key, parent, name)
        kept = [p for p in kept_unproven_entries(view, {}, markers, prefixes) if p not in adopted]
    if not kept and (unreadable or wrote):  # R188 inline record kept from B3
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
    record = user_config.named_record(f"{target.root_dir}/apm-hooks.json", unreadable)
    if (named is not None and shown in named) or record:
        return []  # One file-level line per config per command (R133); one per record (1b).
    state = _record_state(json_path, sidecar, unreadable)
    lines = _unrecorded_notice(kept, shown, target.root_dir, state)
    if named is not None:
        named[shown] = (lines, kept)  # a later merge restates it to the end state (R151)
    return lines


def edited_entries_left_by_removal(
    project_root: Path,
    targets,
    lockfile,
    removed_files=frozenset(),
    *,
    refusing=False,
    owners=None,
    users=None,
) -> list[str]:
    """Notices for hook entries a removal must leave behind (#5559), once per config.

    Uninstall retires every recorded entry and re-adds survivors'. A removed
    package's entry APM cannot prove stays: edited past its record, or its
    record lost while it runs a deployed script (*removed_files*).
    """
    from apm_cli.integration import hook_shared_scope as shared_scope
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
                # Only an edited copy refuses; a user's own entry is kept, named (S27).
                own = [pair for pair in kept if not _has_provenance(*pair, sidecar, owner)]
                if users is not None:
                    users += _user_entry_notice(own, owner, shown)
                kept = [pair for pair in kept if pair not in own]
            if (  # R143a (N2): the other scope has a lock AND deploys THIS config
                kept
                and refusing
                and shared_scope.other_scope_deploys_config(project_root, target, json_path)
            ):
                continue  # R143a: cleanup keeps it and names an entry-level step, rc 0
            if kept:
                from apm_cli.integration.hook_edited_notice import _edited_notice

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
    kept = [(e, entry) for e, entry in kept if not named_once(project_root / shown, e, entry)]
    from apm_cli.integration.hook_edited_notice import _edited_notice

    return _edited_notice(kept, owner, shown, refusing=refusing)


def named_once(json_path: Path, event: Any, entry: dict, by: str = "notice") -> bool:
    """Whether a -g leaf line (or, *by* that line, any line) named *entry* this command.

    Records that *by* names it now: one line per entry per command.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    named = invocation_memo("hook-kept-entries-named")
    if named is None:
        return False
    key = (os.path.realpath(json_path), str(event), _content_key(entry))
    seen = key in named if by == "leaf" else named.get(key) == "leaf"
    named.setdefault(key, by)
    return seen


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


def _user_entry_notice(entries: list, owner: str, shown: str) -> list[str]:
    """One [!] line per user entry left in a removed *owner*'s slot (S27); exit 0."""
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.diagnostics import printable_ascii_text

    lines = []
    for event, entry in entries:
        matcher = entry.get("matcher") if isinstance(entry.get("matcher"), str) else "(no matcher)"
        slot = printable_ascii_text(f"{owner}'s former {event}/{matcher}")
        subject = f"a hook entry in {shown} in {slot} slot" + _commands_suffix([(event, entry)])
        reason = "APM has no record of writing this entry (it may be yours), and it can still run"
        lines.append(
            kept_note(subject, reason, "If you do not want it to run, remove it from that file.")
        )
    return list(dict.fromkeys(lines))


def _has_provenance(event: str, entry: dict, sidecar: dict, owner: str) -> bool:
    """Whether *entry* is an edited copy of one of *owner*'s records in its slot (S27)."""
    from apm_cli.integration.hook_shared_scope import edited_copy_of

    return any(
        edited_copy_of(event, entry, record)
        for record in sidecar.get(event) or ()
        if _owned_entry(record) and record["_apm_source"] == owner
    )


def _refusal_note(subject: str, reason: str) -> str:
    """An uninstall refusal line (R94b): nothing was kept or changed, so no "Kept"."""
    return f"Cannot remove {subject}: {reason}."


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
        hooks = read_user_hook_object(config_file).get(config.event_container_key)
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
    from apm_cli.hook_contract import display_hook_command

    commands = list(
        dict.fromkeys(c for event, entry in entries for c in _entry_commands(event, entry))
    )
    if not commands:
        return ""
    return f" (command: {display_hook_command('; '.join(commands))})"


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
        _refuse_non_text_marker(sidecar, path)  # never APM's record: refused, not ignored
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


from apm_cli.integration.hook_source_cleanup import clean_source_entries  # noqa: E402, F401
