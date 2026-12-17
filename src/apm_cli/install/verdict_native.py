"""Native plugin state as a verified-state record input (#6332 item 5).

Every native plugin row: the full run compares each source copy with its
deployed root by a per-machine digest that includes the exec bit
(claude_plugins/registrar._replay_root_settled), and the lock's content hash
does not, so the record keys the mode of every file in the row's source copy
under ``apm_modules`` (plugin-bounded): a chmod there misses.

A native plugin row Claude may load is settled only while Claude's user-level
registry still lists it (claude_plugins/registrar.py, #6361). A hit skips that
check, so the record keys, per such row: this marketplace's entry in
``plugins/known_marketplaces.json``, this plugin's entry in
Claude's install registry file ``_INSTALLED`` (each as canonical JSON, never the whole
file, so Claude rewriting an unrelated entry keeps the hit), and the bytes and
modes of the entry's ``installPath`` tree. The project settings that enable it
are keyed already (verdict_record._PROJECT_SURFACES).

Every doubt raises ``ValueError``: a run records nothing and a hit misses, so
the full engine decides. That covers a registry file that is missing,
unreadable, not a JSON object or reached through a link (a Claude install
registry Claude never wrote, or no install entry for this checkout, is keyed as
absent: APM's full run never reads it); a marketplace entry that is absent; more
than one install entry for this checkout; an ``installPath`` outside Claude's plugins directory or
under a link; and a row whose loading harnesses the lock does not record.
"""

from __future__ import annotations

import json
import os
from typing import Any

_KNOWN = "known_marketplaces.json"
_INSTALLED = "installed_plugins.json"


def key_native_rows(digest: Any, rows: list[dict], root: str, *, lock: Any) -> None:
    """Key each native row's source modes, and Claude's registry for a row Claude loads.

    *rows* are the parsed lock's native rows (verdict_record._inputs); a lock that is
    no mapping proves nothing (a miss).
    """
    if not isinstance(lock, dict):
        raise ValueError("lock")
    for row in rows:
        _key_source_modes(digest, root, row)
    _key_claude_rows(digest, _claude_rows(rows), root)


def _key_source_modes(digest: Any, root: str, row: dict) -> None:
    """The mode of every file in the row's source copy (the native digest's exec bit)."""
    from apm_cli.install.verdict_inputs import walk_governed
    from apm_cli.install.verdict_record import _package_parts

    parts = _package_parts(row.get)
    if parts is None:
        raise ValueError("native source copy")
    base = os.path.join(root, "apm_modules", *parts)
    rel_base = "/".join(("apm_modules", *parts))
    for rel, files, _dirs in walk_governed(base):
        key_modes(digest, f"{rel_base}/{rel}" if rel else rel_base, files)


def _key_claude_rows(digest: Any, rows: list[tuple[str, str]], root: str) -> None:
    """Key Claude's registry entries for each native row Claude may load in *root*.

    Every native row's full run reaches Claude's registry (registering, or
    unregistering a row Claude does not load), and the registry owner refuses a
    linked registry there (claude_marketplaces._refuse_linked), so its location is
    checked first, for a Copilot-only row too; the entries are keyed for Claude rows.
    """
    plugins = _plugins_dir()
    if not rows:
        return
    digest.put("claude-plugins", plugins.encode("utf-8", "surrogateescape"))
    # Folder trust gates the registration check (claude_marketplaces.claude_trusts); it
    # lives under CLAUDE_CONFIG_DIR when set, which the user surfaces do not cover.
    trust = _trust_file()
    from pathlib import Path

    from apm_cli.utils.path_security import user_config_crosses_link

    if user_config_crosses_link(Path(trust), Path(trust).parent):  # claude_trusts' own check
        raise ValueError("linked claude trust file")
    digest.file("claude-trust", trust)
    known = _registry(os.path.join(plugins, _KNOWN))
    installed = _installed(os.path.join(plugins, _INSTALLED))
    for name, marketplace in rows:
        entry = known.get(marketplace)
        if not isinstance(entry, dict):
            raise ValueError("claude marketplace entry")  # the full run's registration check
        digest.put(f"claude-known:{marketplace}", _canonical(entry))
        install = _this_install(installed.get(f"{name}@{marketplace}"), root)
        if install is None:
            # Claude has not installed it for this checkout (no session yet). APM's full
            # run never reads this file, so absence is an input like any other value:
            # an install appearing later changes the key and misses (#6332, J's layout).
            absent = b"\x00absent:" + os.path.join(plugins, _INSTALLED).encode(
                "utf-8", "surrogateescape"
            )
            digest.put(f"claude-installed:{name}@{marketplace}", absent)
            continue
        digest.put(f"claude-installed:{name}@{marketplace}", _canonical(install))
        _key_install_tree(digest, plugins, install.get("installPath"))


def _claude_rows(native_rows: list[dict]) -> list[tuple[str, str]]:
    """(plugin, marketplace) of each native row Claude may load; an unknown
    declaration raises (claude_plugins/registrar.native_ownership)."""
    rows = []
    for row in native_rows:
        native = row.get("native_plugin")
        declared = row.get("native_declared")
        if not isinstance(native, dict) or not isinstance(declared, list):
            raise ValueError("native row declared unknown")
        if "claude" in declared:
            marketplace = native.get("marketplace")
            if not isinstance(marketplace, dict):
                raise ValueError("native row marketplace")
            rows.append((str(native.get("name")), str(marketplace.get("name"))))
    return sorted(rows)


def _installed(path: str) -> dict:
    """``plugins`` of Claude's install registry; a file Claude never wrote is empty.

    One no-follow open decides: ENOENT only is "absent" (no Claude session yet); a
    link (ELOOP), a special file or any other errno raises, so the hit misses.
    """
    from apm_cli.install.verdict_record import _read_nofollow as read_nofollow

    data = read_nofollow(path)
    if data is None:
        return {}
    installed = _parsed(data).get("plugins")
    if not isinstance(installed, dict):
        raise ValueError("claude installed plugins")
    return installed


def _this_install(installs: Any, root: str) -> dict | None:
    """The one install Claude records for this checkout (project scope) or the user,
    None when there is none; more than one is a doubt."""
    if installs is None:
        return None
    if not isinstance(installs, list) or not all(isinstance(i, dict) for i in installs):
        raise ValueError("claude plugin entry")
    checkout = os.path.realpath(root)
    # Resolved on both sides: a moved checkout or a link that resolves elsewhere is
    # another checkout (a miss), never a match on the raw string.
    mine = [
        i
        for i in installs
        if i.get("scope") == "user"
        or (
            isinstance(i.get("projectPath"), str) and os.path.realpath(i["projectPath"]) == checkout
        )
    ]
    if len(mine) > 1:
        raise ValueError("claude plugin entry")  # more than one for this checkout
    return mine[0] if mine else None


def _trust_file() -> str:
    """claude_marketplaces._claude_trust_file: ``$CLAUDE_CONFIG_DIR/.claude.json``, else ``~``."""
    from apm_cli.integration.user_root_paths import configured_user_root

    configured = configured_user_root("claude")
    return os.path.join(
        configured if configured is not None else os.path.expanduser("~"), ".claude.json"
    )


def _plugins_dir() -> str:
    """Claude's plugins directory, from the user-root owner, no link in it. The owner is
    a leaf module: the target registry costs a hit more than the whole replay (#6824).

    Each registry is checked on the configured path as given, through the registry
    owner's own refusal (claude_marketplaces._refuse_linked, as its _registry does),
    before any normalization: a ``..`` stepping back over a link is a link. The
    normalized path only serves the install-tree containment check after it.
    """
    from pathlib import Path

    from apm_cli.integration.user_root_paths import resolve_user_root
    from apm_cli.native_plugins import claude_marketplaces

    root = Path(resolve_user_root("claude"))
    if not root.is_absolute():
        raise ValueError("relative claude config dir")  # the owner's own refusal
    for name in (_KNOWN, _INSTALLED):
        try:
            claude_marketplaces._refuse_linked(root / "plugins" / name, root)
        except claude_marketplaces._Skip as exc:
            raise ValueError("linked claude registry") from exc
    return os.path.join(os.path.abspath(root), "plugins")


def _registry(path: str) -> dict:
    from apm_cli.install.verdict_record import _read_nofollow as read_nofollow

    data = read_nofollow(path)
    if data is None:
        raise ValueError("claude registry")
    return _parsed(data)


def _parsed(data: bytes) -> dict:
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("claude registry") from None
    if not isinstance(value, dict):
        raise ValueError("claude registry")
    return value


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _key_install_tree(digest: Any, plugins: str, install_path: Any) -> None:
    """The bytes and modes of the plugin's install tree, which must lie in *plugins*."""
    from apm_cli.install.verdict_inputs import walk_governed

    if not isinstance(install_path, str) or not os.path.isabs(install_path):
        raise ValueError("claude install path")
    from pathlib import Path

    from apm_cli.utils.path_security import has_symlink_component

    # On the RAW path, before any normalization: a lexical collapse of "alias/.." would
    # hide a linked component, so the key would hash a tree Claude does not load.
    if has_symlink_component(Path(plugins), Path(install_path)):
        raise ValueError("claude install path link")
    if not _dotdot_resolves(install_path):
        raise ValueError("claude install path")  # a folder Claude cannot load through
    tree = os.path.normpath(install_path)
    if tree == plugins or os.path.commonpath([tree, plugins]) != plugins:
        raise ValueError("claude install path")
    here = plugins
    for part in os.path.relpath(tree, plugins).split(os.sep):
        here = os.path.join(here, part)
        if os.path.islink(here):
            raise ValueError("claude install path link")
    if not os.path.isdir(tree):
        raise ValueError("claude install path")
    for rel, files, dirs in walk_governed(tree):
        here = f"claude-tree:{tree}/{rel}" if rel else f"claude-tree:{tree}"
        names = [entry.name for entry in files] + ["/", *dirs]
        digest.put(here, "\x00".join(names).encode("utf-8", "surrogateescape"))
        for entry in files:
            if entry.is_symlink():
                raise ValueError("claude install tree link")
            mode = entry.stat(follow_symlinks=False).st_mode & 0o7777
            digest.put(f"{here}/{entry.name}:mode", b"%o" % mode)
            digest.file(f"{here}/{entry.name}", entry.path)


def _dotdot_resolves(path: str) -> bool:
    """Whether every folder a ``..`` in the RAW *path* steps back over is a folder.

    The OS resolves ``a/..`` only through an existing ``a``, so a registered path
    over a removed folder names nothing, while a lexical normalization (and Windows'
    own) still names the hashed tree. One stat per ``..``; none for a path without one.
    """
    from pathlib import PurePath

    here = ""
    for part in PurePath(path).parts:
        if part != "..":
            here = os.path.join(here, part) if here else part
        elif not os.path.isdir(here):
            return False
        else:
            here = os.path.dirname(here)
    return True


def key_modes(digest: Any, here: str, files: list[os.DirEntry[str]]) -> None:
    """A native root's permission bits, besides its bytes: the full run narrows a file
    wider than owner-only (registrar._wider_than_owner), so a changed mode is a
    changed deployment (#6332). Links are keyed by their target, never by a mode."""
    for entry in files:
        if not entry.is_symlink():
            mode = entry.stat(follow_symlinks=False).st_mode & 0o7777
            digest.put(f"mode:{here}/{entry.name}", b"%o" % mode)
