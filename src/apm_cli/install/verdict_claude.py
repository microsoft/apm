"""Claude's registry state as a verified-state record input (#6332 item 5).

A native plugin row Claude may load is settled only while Claude's user-level
registry still lists it (claude_plugins/registrar.py, #6361). A hit skips that
check, so the record keys, per such row: this marketplace's entry in
``plugins/known_marketplaces.json``, this plugin's entry in
``plugins/installed_plugins.json`` (each as canonical JSON, never the whole
file, so Claude rewriting an unrelated entry keeps the hit), and the bytes and
modes of the entry's ``installPath`` tree. The project settings that enable it
are keyed already (verdict_record._PROJECT_SURFACES).

Every doubt raises ``ValueError``: a run records nothing and a hit misses, so
the full engine decides. That covers a registry file that is missing,
unreadable, not a JSON object or reached through a link; an entry that is
absent or duplicated; an ``installPath`` outside Claude's plugins directory or
under a link; and a row whose loading harnesses the lock does not record.
"""

from __future__ import annotations

import json
import os
from typing import Any

_KNOWN = "known_marketplaces.json"
_INSTALLED = "installed_plugins.json"


def key_claude_rows(digest: Any, lock_text: bytes, root: str) -> None:
    """Key Claude's registry entries for each native row Claude may load in *root*."""
    if b"native_plugin" not in lock_text:
        return  # no native row: nothing to read (the common hit stays as light)
    rows = _claude_rows(lock_text)
    if not rows:
        return
    plugins = _plugins_dir()
    digest.put("claude-plugins", plugins.encode("utf-8", "surrogateescape"))
    known = _registry(os.path.join(plugins, _KNOWN))
    installed = _registry(os.path.join(plugins, _INSTALLED)).get("plugins")
    if not isinstance(installed, dict):
        raise ValueError("claude installed plugins")
    for name, marketplace in rows:
        entry = known.get(marketplace)
        if not isinstance(entry, dict):
            raise ValueError("claude marketplace entry")
        digest.put(f"claude-known:{marketplace}", _canonical(entry))
        install = _this_install(installed.get(f"{name}@{marketplace}"), root)
        digest.put(f"claude-installed:{name}@{marketplace}", _canonical(install))
        _key_install_tree(digest, plugins, install.get("installPath"))


def _claude_rows(lock_text: bytes) -> list[tuple[str, str]]:
    """(plugin, marketplace) of each native row Claude may load; an unknown
    declaration counts as one (claude_plugins/registrar.native_ownership)."""
    from apm_cli.install.verdict_record import load_lock

    lock = load_lock(lock_text)
    rows = []
    for row in (lock or {}).get("dependencies") or []:
        native = row.get("native_plugin") if isinstance(row, dict) else None
        if native is None:
            continue
        declared = row.get("native_declared")
        if not isinstance(native, dict) or not isinstance(declared, list):
            raise ValueError("native row declared unknown")
        if "claude" in declared:
            marketplace = native.get("marketplace")
            if not isinstance(marketplace, dict):
                raise ValueError("native row marketplace")
            rows.append((str(native.get("name")), str(marketplace.get("name"))))
    return sorted(rows)


def _this_install(installs: Any, root: str) -> dict:
    """The one install Claude records for this checkout (project scope) or the user."""
    if not isinstance(installs, list) or not all(isinstance(i, dict) for i in installs):
        raise ValueError("claude plugin entry")
    checkout = {os.path.abspath(root), os.path.realpath(root)}
    mine = [i for i in installs if i.get("projectPath") in checkout or i.get("scope") == "user"]
    if len(mine) != 1:
        raise ValueError("claude plugin entry")  # absent, or more than one for this checkout
    return mine[0]


def _plugins_dir() -> str:
    """Claude's plugins directory (``CLAUDE_CONFIG_DIR`` or ``~/.claude``), no link in it."""
    from apm_cli.integration.targets import resolve_user_root
    from apm_cli.native_plugins.scopes import CLAUDE

    root = os.path.abspath(resolve_user_root(CLAUDE))
    plugins = os.path.join(root, "plugins")
    if os.path.islink(root) or os.path.islink(plugins):
        # The registry owner refuses the same (native_plugins/claude_marketplaces._registry).
        raise ValueError("linked claude plugins directory")
    return plugins


def _registry(path: str) -> dict:
    from apm_cli.install.verdict_core import read_nofollow

    data = read_nofollow(path)
    if data is None:
        raise ValueError("claude registry")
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
