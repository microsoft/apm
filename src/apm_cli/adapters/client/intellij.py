"""JetBrains GitHub Copilot implementation of the MCP client adapter.

The GitHub Copilot plugin reads its user-scope MCP configuration from:

  Windows  : %LOCALAPPDATA%\\github-copilot\\intellij\\mcp.json
  macOS    : $XDG_CONFIG_HOME/github-copilot/intellij/mcp.json
  Linux    : $XDG_CONFIG_HOME/github-copilot/intellij/mcp.json

``XDG_CONFIG_HOME`` defaults to ``~/.config``. Older APM releases selected
data-state locations on macOS and Linux; this module retains those paths only
for provenance-gated forward migration.

The configuration file uses a top-level ``"servers"`` key.

Ref: https://github.com/JetBrains/intellij-community/blob/master/plugins/
mcp-server/src/com/intellij/mcpserver/clients/impl/GitHubCopilotIdePluginClient.kt
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import sys
from collections.abc import Callable
from pathlib import Path

from apm_cli.utils.json_config import json_config_text, write_json_config

from ...core.remediation import JETBRAINS_MCP_CONFIG_UNUSABLE
from ...utils.path_security import PathTraversalError, ensure_path_within
from ._remote_shapes import remote_shape_row
from .copilot import CopilotClientAdapter

_CONFIG_SUFFIX = ("github-copilot", "intellij")


class IntelliJConfigError(RuntimeError):
    """Raised when JetBrains Copilot config cannot be read or written safely."""


def _rerun_after(fix: str) -> str:
    return JETBRAINS_MCP_CONFIG_UNUSABLE.bind(fix=fix).sentence()


def _absolute_environment_root(name: str) -> Path:
    """Return one required absolute platform path from the environment."""
    value = os.environ.get(name, "")
    path_module = ntpath if sys.platform == "win32" else posixpath
    if not value or not path_module.isabs(value):
        raise PathTraversalError(
            f"{name} is unset or not an absolute path; cannot locate the "
            "JetBrains Copilot configuration directory."
        )
    return Path(value)


def _xdg_root(name: str, default: Path) -> Path:
    """Resolve an optional absolute XDG root, falling back to ``default``."""
    value = os.environ.get(name, "")
    if not value:
        return default
    if not posixpath.isabs(value):
        raise PathTraversalError(
            f"{name} is set to a non-absolute path; cannot locate the "
            "JetBrains Copilot configuration directory."
        )
    return Path(value)


def _intellij_config_root() -> Path:
    """Return the canonical root for JetBrains Copilot config state."""
    if sys.platform == "win32":
        return _absolute_environment_root("LOCALAPPDATA")
    return _xdg_root("XDG_CONFIG_HOME", Path.home() / ".config")


def _intellij_config_dir() -> Path:
    """Return the canonical JetBrains Copilot MCP configuration directory."""
    return _intellij_config_root().joinpath(*_CONFIG_SUFFIX)


def _legacy_intellij_config_root() -> Path | None:
    """Return the data-state root used by older APM versions."""
    if sys.platform == "win32":
        return None
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return _xdg_root("XDG_DATA_HOME", Path.home() / ".local" / "share")


def _legacy_intellij_config_dir() -> Path | None:
    """Return the obsolete APM-selected directory, if it differs by platform."""
    root = _legacy_intellij_config_root()
    if root is None:
        return None
    return root.joinpath(*_CONFIG_SUFFIX)


def _strip_jsonc_comments(raw: str) -> str:
    """Strip JSONC comments while preserving string contents and line layout."""
    chars = list(raw)
    in_string = False
    escaped = False
    i = 0
    while i < len(chars):
        ch = chars[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            i += 1
            continue
        if ch == "/" and i + 1 < len(chars) and chars[i + 1] == "/":
            j = i
            while j < len(chars) and chars[j] not in "\r\n":
                chars[j] = " "
                j += 1
            i = j
            continue
        if ch == "/" and i + 1 < len(chars) and chars[i + 1] == "*":
            end = raw.find("*/", i + 2)
            if end == -1:
                return raw
            for j in range(i, end + 2):
                if chars[j] not in "\r\n":
                    chars[j] = " "
            i = end + 2
            continue
        i += 1
    return "".join(chars)


def _strip_jsonc_trailing_commas(raw: str) -> str:
    """Blank trailing commas outside strings so strict JSON parsing accepts JSONC."""
    chars = list(raw)
    in_string = False
    escaped = False
    for index, char in enumerate(chars):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char != ",":
            continue
        next_index = index + 1
        while next_index < len(chars) and chars[next_index].isspace():
            next_index += 1
        if next_index < len(chars) and chars[next_index] in "}]":
            chars[index] = " "
    return "".join(chars)


def _config_without_servers(
    config: dict,
    names: set[str],
    servers_key: str,
) -> tuple[dict, set[str]]:
    updated = dict(config)
    servers = dict(updated.get(servers_key) or {})
    removed = names & servers.keys()
    for name in removed:
        del servers[name]
    updated[servers_key] = servers
    return updated, set(removed)


class IntelliJClientAdapter(CopilotClientAdapter):
    """MCP client adapter for GitHub Copilot inside JetBrains IDEs."""

    remote_shape = remote_shape_row("intellij")

    supports_user_scope: bool = True
    _client_label: str = "JetBrains Copilot"
    target_name: str = "intellij"
    mcp_servers_key: str = "servers"
    reads_jsonc: bool = True  # _parse_config strips comments and trailing commas

    def _format_runtime_env_placeholder(self, name: str) -> str:
        """Return JetBrains Copilot's native env-var placeholder syntax."""
        return "${env:" + name + "}"

    def get_config_path(self) -> str:
        """Return the canonical JetBrains Copilot ``mcp.json`` path."""
        root = _intellij_config_root()
        config_dir = root.joinpath(*_CONFIG_SUFFIX)
        # XDG roots may live outside HOME. This containment check guards the
        # fixed suffix against symlink escapes from the selected platform root.
        ensure_path_within(config_dir, root)
        config_path = config_dir / "mcp.json"
        ensure_path_within(config_path, root)
        return str(config_path)

    def unchecked_config_path(self) -> str:
        """The canonical path as named, without the containment walk (#6472).

        Read-only identity for a config whose lookup containment refused (a looping
        folder): it names which profile is selected. Never use it to read or write.
        """
        return str(_intellij_config_root().joinpath(*_CONFIG_SUFFIX) / "mcp.json")

    def get_legacy_config_path(self) -> str | None:
        """Return the obsolete APM path used before the config-state fix."""
        root = _legacy_intellij_config_root()
        if root is None:
            return None
        config_dir = root.joinpath(*_CONFIG_SUFFIX)
        ensure_path_within(config_dir, root)
        legacy_path = config_dir / "mcp.json"
        ensure_path_within(legacy_path, root)
        if legacy_path.resolve() == Path(self.get_config_path()).resolve():
            return None
        return str(legacy_path)

    def _read_config(self, path: Path) -> dict:
        raw = self._read_text(path)
        return {} if raw is None else self._parse_config(raw, path)

    @staticmethod
    def _read_text(path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError) as exc:
            raise IntelliJConfigError(
                f"Cannot read JetBrains Copilot MCP config at '{path}'. "
                + _rerun_after("check its permissions and UTF-8 encoding")
            ) from exc

    def _parse_config(self, raw: str, path: Path) -> dict:
        from ...integration.user_config_reader import UnparseableUserConfigError, parse_user_json

        try:
            # JSONC on top of the one BOM-aware owner parser (#5664).
            config = parse_user_json(_strip_jsonc_trailing_commas(_strip_jsonc_comments(raw)), path)
        except UnparseableUserConfigError as exc:
            raise IntelliJConfigError(
                f"JetBrains Copilot MCP config at '{path}' is malformed JSON "
                f"({exc.decode_error or exc}). " + _rerun_after("fix the file")
            ) from exc
        if not isinstance(config, dict):
            raise IntelliJConfigError(
                f"JetBrains Copilot MCP config at '{path}' must contain a JSON object. "
                + _rerun_after("fix the file")
            )
        servers = config.get(self.mcp_servers_key)
        if self.mcp_servers_key in config and not isinstance(servers, dict):
            raise IntelliJConfigError(
                f"JetBrains Copilot MCP config at '{path}' has a non-object "
                "'servers' value. " + _rerun_after("fix the file")
            )
        return config

    def _server_table(self, config: dict, path: Path) -> dict:
        """The config's server table through the one object-table rule (#5653)."""
        from ...core.conflict_detector import object_server_table

        servers = object_server_table(config, self.mcp_servers_key)
        if servers is None:
            raise IntelliJConfigError(
                f"JetBrains Copilot MCP config at '{path}' has a non-object "
                "'servers' value. " + _rerun_after("fix the file")
            )
        return servers

    def _validate_owned_config_path(self, path: Path) -> None:
        """Reject writes outside the adapter-owned canonical and legacy files."""
        candidate = os.path.normcase(os.path.abspath(path))
        canonical = os.path.normcase(os.path.abspath(self.get_config_path()))
        if candidate == canonical:
            return
        legacy_path = self.get_legacy_config_path()
        if legacy_path is not None and candidate == os.path.normcase(os.path.abspath(legacy_path)):
            return
        raise IntelliJConfigError(
            f"Refusing to write JetBrains Copilot MCP config outside adapter-owned paths: '{path}'."
        )

    def _write_config(self, path: Path, config: dict) -> None:
        try:
            self._validate_owned_config_path(path)
            from .config_journal import journal_config_write, journal_config_written

            journal_config_write(
                path, json_config_text(path, config, default_trailing_newline=True)
            )
            write_json_config(path, config, default_trailing_newline=True)
            journal_config_written(path)
        except OSError as exc:
            raise IntelliJConfigError(
                f"Cannot write JetBrains Copilot MCP config at '{path}'. "
                + _rerun_after("check permissions and free space")
            ) from exc
        if self._read_config(path) != config:
            raise IntelliJConfigError(
                f"JetBrains Copilot MCP config at '{path}' changed during synchronization. "
                + _rerun_after("close other writers")
            )

    def config_from_text(self, text: str, path: Path):
        """Another profile's JSONC ``mcp.json`` *text*: comments and trailing commas (#5649)."""
        from ...integration.user_config_reader import parse_user_json

        plain = _strip_jsonc_trailing_commas(_strip_jsonc_comments(text))
        return parse_user_json(plain, path, require_object=True)

    def get_current_config(self) -> dict:
        """A read-only view of the canonical config: ``{}`` when it cannot be read or parsed.

        Readers only list or compare entries (#5596), as on every other runtime;
        the write path reads strictly, so an unusable file is refused once there
        and is never rewritten. A parsed document is returned whatever its
        ``servers`` value, so a non-object server table reaches the one
        object-table rule and proves nothing (#5653), never confirmed absence.
        """
        from ...integration.user_config_reader import UnparseableUserConfigError

        path = Path(self.get_config_path())
        try:
            raw = self._read_text(path)
            return {} if raw is None else self.config_from_text(raw, path)
        except (IntelliJConfigError, UnparseableUserConfigError):
            return {}

    def get_legacy_current_config(self) -> dict:
        """Read obsolete config for conservative ownership adoption."""
        legacy_path = self.get_legacy_config_path()
        if legacy_path is None:
            return {}
        return self._read_config(Path(legacy_path))

    def update_config(self, config_updates: dict) -> None:
        """Merge server updates into canonical config with an atomic write."""
        current = self._read_config(Path(self.get_config_path()))
        servers = self._server_table(current, Path(self.get_config_path()))
        servers.update(config_updates)
        updated = dict(current)
        updated[self.mcp_servers_key] = servers
        self._write_config(Path(self.get_config_path()), updated)

    def obsolete_copies(self) -> tuple[str, str, set[str], set[str]] | None:
        """The obsolete file's text, path and server names, and the canonical names.

        Read-only, for ``apm audit`` (#4792): ``None`` when there is no usable
        obsolete file. An unusable canonical file holds no names.
        """
        try:
            legacy_path_value = self.get_legacy_config_path()
        except PathTraversalError:  # a looping config folder (#6472): nothing usable
            return None
        if legacy_path_value is None:
            return None
        legacy_path = Path(legacy_path_value)
        try:
            raw = self._read_text(legacy_path)
            if raw is None:
                return None
            legacy = self._parse_config(raw, legacy_path)
            present = set(self._server_table(legacy, legacy_path))
        except IntelliJConfigError:
            return None
        servers = self.get_current_config().get(self.mcp_servers_key)
        canonical_names = set(servers) if isinstance(servers, dict) else set()
        return raw, str(legacy_path), present, canonical_names

    def migrate_legacy_managed_servers(
        self, owned_names: set[str], verify: Callable[..., set[str]] | None = None
    ) -> set[str]:
        """Project only provenance-owned legacy entries into canonical config.

        *verify* is the ownership owner's migration check (#4792): it proves
        each obsolete copy on the text read here before either file is
        written, returns the copies that may move and refuses the rest. A
        copy it keeps stays byte-identical in both files.
        """
        if not owned_names:
            return set()
        legacy_path_value = self.get_legacy_config_path()
        if legacy_path_value is None:
            return set()
        canonical_path = Path(self.get_config_path())
        legacy_path = Path(legacy_path_value)
        legacy_raw = self._read_text(legacy_path)
        if legacy_raw is None:
            return set()

        canonical = self._read_config(canonical_path)
        legacy = self._parse_config(legacy_raw, legacy_path)
        legacy_servers = self._server_table(legacy, legacy_path)
        migrated = set(legacy_servers)
        migrated.intersection_update(owned_names)
        if not migrated:
            return set()

        canonical_servers = self._server_table(canonical, canonical_path)
        if verify is not None:
            migrated &= verify(
                legacy_raw,
                str(legacy_path),
                present=set(migrated),
                canonical_names=set(canonical_servers),
            )
            if not migrated:
                return set()
        for name in sorted(migrated):
            if name not in canonical_servers:
                canonical_servers[name] = legacy_servers[name]
        canonical_updated = dict(canonical)
        canonical_updated[self.mcp_servers_key] = canonical_servers
        legacy_updated, legacy_removed = _config_without_servers(
            legacy,
            set(migrated),
            self.mcp_servers_key,
        )

        if canonical_updated != canonical:
            self._write_config(canonical_path, canonical_updated)
        if legacy_removed:
            self._write_config(legacy_path, legacy_updated)
        return set(migrated)

    def remove_managed_servers(
        self, owned_names: set[str], verify: Callable[..., set[str]] | None = None
    ) -> set[str]:
        """Remove only provenance-owned names from canonical and obsolete config.

        *verify* is the ownership owner's check on each text read here (#4792):
        it returns the removable keys or refuses, at no extra I/O. The obsolete
        file is proven on its own bytes, so an entry edited there is kept.
        """
        canonical_path = Path(self.get_config_path())
        legacy_path_value = self.get_legacy_config_path()
        legacy_path = Path(legacy_path_value) if legacy_path_value is not None else None

        raw = self._read_text(canonical_path)
        # The adapter's own parse names a malformed file before any ownership proof.
        canonical = {} if raw is None else self._parse_config(raw, canonical_path)
        # Without a canonical file there is nothing to prove; an obsolete-only entry stays.
        proven = set() if raw is None else set(verify(raw)) if verify else set()
        names = set(owned_names) if verify is None else proven
        legacy_raw = self._read_text(legacy_path) if legacy_path is not None else None
        legacy = {} if legacy_raw is None else self._parse_config(legacy_raw, legacy_path)
        legacy_names = names
        if verify is not None and legacy_raw is not None:
            # The obsolete file is proven on its own bytes; with nothing to remove
            # there (no canonical file, or no removable name) its entries a claim
            # cannot prove are still named, and an obsolete-only entry stays.
            removing = bool(names) and raw is not None
            legacy_names = names & set(verify(legacy_raw, str(legacy_path), remove=removing))
        canonical_updated, canonical_removed = _config_without_servers(
            canonical,
            names,
            self.mcp_servers_key,
        )
        legacy_updated, legacy_removed = _config_without_servers(
            legacy,
            legacy_names,
            self.mcp_servers_key,
        )

        if canonical_removed:
            self._write_config(canonical_path, canonical_updated)
        if legacy_path is not None and legacy_removed:
            self._write_config(legacy_path, legacy_updated)
        return canonical_removed | legacy_removed
