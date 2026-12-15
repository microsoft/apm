"""Claude Code MCP client adapter.

Project scope: ``.mcp.json`` at the project root with top-level ``mcpServers``
(``--scope project`` in Claude Code). Writes are opt-in when ``.claude/`` exists,
mirroring the Cursor/OpenCode directory-presence convention.

User scope: top-level ``mcpServers`` in ``$CLAUDE_CONFIG_DIR/.claude.json``
when configured, otherwise ``~/.claude.json`` (``--scope user``). Writes are
atomic and create the file with ``0o600`` permissions on first write so the
shared Claude Code config is not silently truncated by a concurrent writer
and cannot leak any embedded OAuth state to other users on a multi-user host.

Local scope (Claude Code's third scope -- the default for ``claude mcp add``,
storing per-project private config under ``~/.claude.json -> projects.<abs_path>
.mcpServers``) is used only for a PERSONAL claude (install/harness_overlay.py,
#5955): a developer's own harness never writes the team's shared ``.mcp.json``.
Only that project's ``mcpServers`` entries change; every other byte of the
user's file keeps its style.

See https://code.claude.com/docs/en/mcp
"""

import logging
import os
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import ClassVar

from ...core.command_logger import library_logger
from ...utils.json_config import json_config_text, write_json_config
from ...utils.path_security import PathTraversalError, validate_path_segments
from ._remote_shapes import remote_shape_row
from .base import _ENV_VAR_RE, _translate_env_placeholder
from .copilot import CopilotClientAdapter

_log = logging.getLogger(__name__)

# Claude Code's reference syntax: ${VAR} or ${VAR:-default}.
_CLAUDE_REFERENCE_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}")

# Literal text a conflict hint may print verbatim around the project-root
# reference: plain ASCII path and flag characters, so no query string,
# credential or JSON escape leaks.
_PRINTABLE_PACKAGE_TEXT_RE = re.compile(r"[A-Za-z0-9._/=-]*")


def _string_leaves(value: object) -> Iterator[str]:
    """Yield every string inside a rendered server entry."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _string_leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _string_leaves(item)


def _paired_leaves(old: object, new: object, path: str = "") -> Iterator[tuple[str, str, str]]:
    """Yield ``(path, old, new)`` for string leaves present in both entries."""
    if isinstance(old, str) and isinstance(new, str):
        yield path, old, new
    elif isinstance(old, Mapping) and isinstance(new, Mapping):
        for key in new.keys() & old.keys():
            yield from _paired_leaves(old[key], new[key], f"{path}.{key}" if path else str(key))
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for index, (old_item, new_item) in enumerate(zip(old, new, strict=True)):
            yield from _paired_leaves(old_item, new_item, f"{path}[{index}]")


def _expanded_leaves(old: object, new: object) -> Iterator[tuple[str, str]]:
    """Yield ``(path, new)`` where *new* holds a reference and *old* a value."""
    for path, old_text, new_text in _paired_leaves(old, new):
        if old_text != new_text and "${" not in old_text and _CLAUDE_REFERENCE_RE.search(new_text):
            yield path, new_text


def _holds(fields: list[str]) -> str:
    """Name the conflicting *fields* as the subject of a guidance sentence."""
    if len(fields) == 1:
        return f"Field {fields[0]} holds a value"
    return f"Fields {', '.join(fields)} hold values"


def _expand_like_install_time(text: str, environ: Mapping[str, str]) -> str:
    """Expand bare ``${VAR}`` references the way pre-#3252 installs did."""
    # An empty value counts as unset on purpose: a compound string such as
    # ``--token=${FOO}`` with FOO="" then fails to match and the entry is kept
    # as a conflict, which is the safe outcome. _legacy_equivalent handles a
    # whole-string reference that an older release wrote as "".
    return _ENV_VAR_RE.sub(lambda m: environ.get(m.group(1)) or m.group(0), text)


def _legacy_equivalent(native: object, expected: object, environ: Mapping[str, str]) -> bool:
    """Whether *native* is *expected* with its references expanded from *environ*.

    Pre-#3252 releases expanded each recognized reference at install time and
    left unresolved ones in their authored spelling (``${env:VAR}``, ``<VAR>``)
    or, for registry variables, as an empty string.
    """
    if isinstance(expected, Mapping):
        return (
            isinstance(native, Mapping)
            and native.keys() == expected.keys()
            and all(_legacy_equivalent(native[key], expected[key], environ) for key in expected)
        )
    if isinstance(expected, list):
        return (
            isinstance(native, list)
            and len(native) == len(expected)
            and all(
                _legacy_equivalent(item, ref, environ)
                for item, ref in zip(native, expected, strict=True)
            )
        )
    if isinstance(expected, str) and isinstance(native, str):
        if native == expected:
            return True
        expanded = _expand_like_install_time(expected, environ)
        if _translate_env_placeholder(native) == expanded:
            return True
        unset_reference = _ENV_VAR_RE.fullmatch(expected)
        return native == "" and bool(unset_reference) and not environ.get(unset_reference.group(1))
    return native == expected


class ClaudeClientAdapter(CopilotClientAdapter):
    """MCP configuration for Claude Code (``mcpServers`` schema).

    Registry formatting reuses :class:`CopilotClientAdapter`, then entries are
    normalized for Claude Code's on-disk shape (stdio servers omit Copilot-only
    keys like ``type: "local"``, default ``tools``, and empty ``id``).

    Scope routing is governed by the ``user_scope`` constructor flag inherited
    from :class:`MCPClientAdapter` -- not by post-construction monkey-patching.
    """

    remote_shape = remote_shape_row("claude")

    supports_user_scope: bool = True
    _client_label: str = "Claude Code"
    target_name: str = "claude"
    mcp_servers_key: str = "mcpServers"
    json_config_trailing_newline: bool = True
    refreshes_environment_renders: bool = True

    _runtime_config_label: ClassVar[str] = "the project .mcp.json"
    _runtime_launch_command: ClassVar[str] = "claude"

    # code.claude.com/docs/en/mcp: CLAUDE_PROJECT_DIR is set only in the
    # server's environment, so a project .mcp.json reference needs a default.
    # Copilot CLI shares this file through CopilotProjectClientAdapter and
    # expands the same form (verified with Claude Code 2.1.126 and Copilot
    # CLI 1.0.110 starting stdio servers from the project root).
    plugin_root_project_reference: ClassVar[str | None] = "${CLAUDE_PROJECT_DIR:-.}"

    # Own post-install aggregation buckets: the parent's mutable ClassVars
    # are shared by reference, so without these Claude's diagnostics would
    # be reported (and worded) as Copilot CLI's.
    _legacy_angle_offenders_by_server: ClassVar[dict] = {}
    _security_upgraded_keys: ClassVar[set] = set()
    _unset_env_keys_by_server: ClassVar[dict] = {}
    _install_run_summary_emitted: ClassVar[bool] = False

    # Extra guidance appended to the security-upgrade notice: replacing a
    # committed value does not revoke it or remove it from Git history.
    _runtime_upgrade_guidance: ClassVar[str] = (
        "If .mcp.json was committed, rotate these credentials: replacing the "
        "values does not remove them from Git history."
    )

    # Set when this run recorded a user-scope (~/.claude.json) entry, so the
    # run summary names that file and where Claude Code reads variables.
    _summary_user_scope: ClassVar[bool] = False

    @classmethod
    def _summary_config_label(cls) -> str:
        return "the user .claude.json" if cls._summary_user_scope else cls._runtime_config_label

    @classmethod
    def _summary_set_where(cls) -> str:
        if cls._summary_user_scope:
            return "set in the environment Claude Code starts in"
        return super()._summary_set_where()

    @classmethod
    def _summary_upgrade_guidance(cls) -> str:
        if cls._summary_user_scope:
            return (
                "If .claude.json was synced, backed up or committed, rotate these "
                "credentials: the rewrite does not remove old copies."
            )
        return cls._runtime_upgrade_guidance

    @classmethod
    def _summary_unset_guidance(cls, count: int) -> str:
        if cls._summary_user_scope:
            pronoun = "it" if count == 1 else "them"
            return (
                f"Set {pronoun} in the environment Claude Code starts in "
                "(an app launcher does not see shell exports)"
            )
        return super()._summary_unset_guidance(count)

    @classmethod
    def reset_install_run_state(cls):
        super().reset_install_run_state()
        cls._summary_user_scope = False

    def _format_runtime_env_placeholder(self, name: str) -> str:
        """Return Claude Code's native reference syntax, ``${NAME}``."""
        return "${" + name + "}"

    # Skill packages declare self-defined MCP launchers using the cross-tool
    # converged path ``.agents/skills/<name>/...`` (see
    # https://microsoft.github.io/apm/reference/targets-matrix/#skills-convergence).
    # Claude is the only target that does NOT converge to ``.agents/skills/``
    # -- it keeps ``.claude/skills/`` (see install/skill_path_migration.py:55).
    # Rewrite the command prefix so ``.mcp.json`` points at where the launcher
    # actually lives after deploy.
    _CONVERGED_SKILL_PREFIX = ".agents/skills/"
    _CLAUDE_SKILL_PREFIX = ".claude/skills/"

    # Entry ``type`` values Claude Code uses for URL-addressed servers.
    _REMOTE_TYPES = ("http", "sse", "streamable-http")

    # Transport fields are replaced across families; a partial update can
    # retain an omitted type only when it still belongs to the selected family.
    _REMOTE_TRANSPORT_KEYS = frozenset({"type", "url", "headers"})
    _STDIO_TRANSPORT_KEYS = frozenset({"type", "command", "args", "env", "cwd"})

    def _rewrite_self_defined_skill_command(self, command: str) -> str:
        """Point a converged skill launcher at Claude's ``.claude/skills/`` copy.

        At project scope the copy must exist; otherwise the converged path is
        kept. Copilot renders through this same rule, so the two targets write
        one identical entry in the shared ``.mcp.json``.
        """
        if not isinstance(command, str) or not command.startswith(self._CONVERGED_SKILL_PREFIX):
            return command
        rest = command[len(self._CONVERGED_SKILL_PREFIX) :]
        if not self._is_user_scope():
            skill = rest.split("/", 1)[0]
            if (
                not skill
                or not (Path(self.project_root) / self._CLAUDE_SKILL_PREFIX / skill).is_dir()
            ):
                return command
        return self._CLAUDE_SKILL_PREFIX + rest

    def _format_server_config(self, server_info, env_overrides=None, runtime_vars=None):
        config = super()._format_server_config(server_info, env_overrides, runtime_vars)
        if isinstance(config, dict) and "command" in config:
            config["command"] = self._rewrite_self_defined_skill_command(config["command"])
        if isinstance(config, dict) and self._supports_runtime_env_substitution:
            # The shared pipeline copies command and url verbatim. Claude Code
            # only reads ${VAR}, so normalize ${env:VAR} and <VAR> there too.
            for field in ("command", "url"):
                if isinstance(config.get(field), str):
                    config[field] = self._resolve_env_variable(field, config[field])
        return config

    def render_server_config(
        self,
        server_info: dict,
        *,
        env_overrides: dict | None = None,
        runtime_vars: dict | None = None,
    ) -> dict:
        """Compare against the normalized shape actually written to Claude."""
        return self._normalize_mcp_entry_for_claude_code(
            super().render_server_config(
                server_info, env_overrides=env_overrides, runtime_vars=runtime_vars
            )
        )

    def matches_managed_server_config(self, native: object, expected: dict) -> bool:
        """OAuth metadata is runtime-owned, not part of an APM connection declaration."""
        if not isinstance(native, dict):
            return False
        return self.managed_server_config(native) == expected

    def managed_server_config(self, native: dict) -> dict:
        """Exclude only the runtime-owned OAuth account from write fingerprints."""
        return {key: value for key, value in native.items() if key != "oauthAccount"}

    def project_managed_server_config(
        self, native: object, *, baseline: dict, requested: dict
    ) -> object:
        """Exclude a valid native-only cwd from managed reconciliation, never cleanup."""
        if (
            not isinstance(native, dict)
            or native.get("type") != "stdio"
            or baseline.get("type") != "stdio"
            or "cwd" in baseline
            or "cwd" in requested
        ):
            return native
        cwd = native.get("cwd")
        if not isinstance(cwd, str) or not cwd.strip() or "\x00" in cwd:
            return native
        try:
            validate_path_segments(cwd, context="MCP cwd", allow_current_dir=True)
        except PathTraversalError:
            return native
        return {key: value for key, value in native.items() if key != "cwd"}

    def _resolve_environment_variables(self, env_vars, env_overrides=None):
        """Keep static ``env`` values authored in apm.yml as written.

        Copilot's translate mode also rewrites static values to ``${NAME}``.
        Claude Code passes an unset variable without a default through as
        the literal ``${NAME}`` text, so a server configured with a plain
        setting such as ``LOG_LEVEL: debug`` would silently lose it.
        """
        if isinstance(env_vars, dict) and self._supports_runtime_env_substitution:
            return self._resolve_explicit_environment_values(env_vars, env_overrides)
        return super()._resolve_environment_variables(env_vars, env_overrides)

    # ------------------------------------------------------------------ #
    # Post-install diagnostics (names only, never values)
    # ------------------------------------------------------------------ #

    def _begin_env_tracking(self, server_url, server_name, server_info=None) -> object:
        """Snapshot the current native entry (``dict | None``) for the upgrade notice.

        Claude's snapshot shape differs from Copilot's, so this pairs with the
        :meth:`_record_env_diagnostics` override below.
        """
        self._last_env_placeholder_keys = set()
        self._last_legacy_angle_vars = set()
        if not self._supports_runtime_env_substitution:
            return None
        key = self.determine_config_key(server_url, server_name, server_info)
        from ...core.conflict_detector import object_server_table

        current = self.get_current_config()
        previous = (object_server_table(current, self.mcp_servers_key) or {}).get(key)
        return previous if isinstance(previous, dict) else None

    def _record_env_diagnostics(self, config_key, server_config, previously_baked):
        """Record replaced values and missing variables for the run summary."""
        if self._supports_runtime_env_substitution:
            if self._is_user_scope():
                type(self)._summary_user_scope = True
            if self._last_legacy_angle_vars:
                self._legacy_angle_offenders_by_server[config_key] = set(
                    self._last_legacy_angle_vars
                )
            if isinstance(previously_baked, dict):
                for _path, text in _expanded_leaves(previously_baked, server_config):
                    self._security_upgraded_keys.update(
                        m.group(1) for m in _CLAUDE_REFERENCE_RE.finditer(text)
                    )
        self._emit_install_summary(config_key, server_config)

    def _emit_install_summary(self, config_key, server_config):
        """Track unset references without a default in every expanded field."""
        if not self._supports_runtime_env_substitution:
            return
        names = {
            m.group(1) for text in _string_leaves(server_config) for m in _ENV_VAR_RE.finditer(text)
        }
        unset = sorted(name for name in names if not os.environ.get(name))
        if unset:
            bucket = self.__class__._unset_env_keys_by_server.setdefault(config_key, [])
            bucket.extend(name for name in unset if name not in bucket)

    # ------------------------------------------------------------------ #
    # Entries written before references were kept (#3252)
    # ------------------------------------------------------------------ #

    @property
    def proves_written_keys_only(self) -> bool:
        """At user scope a key added by hand (an OAuth block) beside the keys APM
        wrote leaves APM's write fingerprint valid for those keys (#5883)."""
        return self._is_user_scope()

    def matches_legacy_managed_server_config(
        self, native: object, expected: dict, *, recorded_write: bool | None = None
    ) -> bool:
        """Whether *native* is the expanded form APM wrote for *expected*.

        Earlier releases expanded references at install time (at user scope,
        before user scope wrote references too). Such an entry is treated as
        APM-generated when APM's recorded write fingerprint still matches the
        keys it wrote. At project scope, an entry whose references expanded
        from this environment reproduce it exactly is accepted too. Anything
        else may hold user edits.
        """
        if not isinstance(native, dict):
            return False
        if not any(_CLAUDE_REFERENCE_RE.search(text) for text in _string_leaves(expected)):
            return False
        if recorded_write:
            return True
        if self._is_user_scope():
            # ~/.claude.json is not version-controlled: only APM's recorded
            # fingerprint proves it wrote an entry, never a matching render.
            return False
        return _legacy_equivalent(self.managed_server_config(native), expected, os.environ)

    def native_conflict_guidance(self, name: str, expected: dict) -> str | None:
        """Explain a preserved entry where apm.yml has references or APM writes a path."""
        from ...core.conflict_detector import object_server_table

        servers = object_server_table(self.get_current_config(), self.mcp_servers_key) or {}
        # Self-defined servers keep their declared name as the key (#3493);
        # registry servers use the historical short key.
        native = servers.get(name, servers.get(self.determine_config_key(name, None)))
        expanded = sorted(_expanded_leaves(native, expected))
        if not expanded:
            return None
        if self._is_user_scope():
            from ...core.remediation import CLAUDE_USER_MCP_ENTRY_KEPT
            from ...utils.diagnostics import printable_ascii_text

            # Names only: the fields, never a value.
            fields = [printable_ascii_text(path) for path, _text in expanded]
            remedy = CLAUDE_USER_MCP_ENTRY_KEPT.bind(name=printable_ascii_text(name))
            return (
                f"{_holds(fields)} where apm.yml declares environment references, and APM "
                f"cannot confirm it wrote them. {remedy.sentence()} If the file was synced "
                "or backed up, rotate those credentials."
            )
        # APM's own project-root reference renders a package path (#3927): it
        # is neither an apm.yml environment reference nor a credential, and is
        # named verbatim so its ``:-.`` default survives.
        root = self._plugin_root_reference()
        names = {
            path: list(
                dict.fromkeys(
                    "${" + m.group(1) + "}"
                    for m in _CLAUDE_REFERENCE_RE.finditer(text)
                    if m.group(0) != root
                )
            )
            for path, text in expanded
        }
        paths = [(path, text) for path, text in expanded if root and root in text]
        restore = "; ".join(
            f"{path}: {text}"
            if not names[path] and _PRINTABLE_PACKAGE_TEXT_RE.fullmatch(text.replace(root, ""))
            else f"{path}: a package path under {root}"
            for path, text in paths
        )
        env_fields = [path for path, _text in expanded if names[path]]
        if not env_fields:
            return (
                f"{_holds([path for path, _text in paths])} where APM writes a package "
                f"path, and APM cannot confirm it wrote {'it' if len(paths) == 1 else 'them'}. "
                f"Restore the package path APM writes ({restore}) or rename or remove the "
                "connection yourself, then retry."
            )
        # Names only: show which reference belongs where, never a value or an
        # environment default.
        mapping = "; ".join(f"{path}: {', '.join(names[path])}" for path in env_fields)
        restore_paths = f" and the package paths APM writes ({restore})" if paths else ""
        return (
            f"{_holds(env_fields)} where apm.yml declares environment references, and APM "
            "cannot confirm it wrote them. Put the references declared in apm.yml back "
            f"yourself ({mapping}){restore_paths}, then retry. If .mcp.json was committed, "
            "rotate those credentials: editing the file does not erase them in Git history."
        )

    @classmethod
    def _is_remote_mcp_entry(cls, entry: dict) -> bool:
        """Return whether *entry* describes a remote (URL-addressed) server."""
        return bool(entry.get("url")) or entry.get("type") in cls._REMOTE_TYPES

    @classmethod
    def _normalize_mcp_entry_for_claude_code(cls, entry: dict) -> dict:
        """Normalize a server entry to Claude Code's on-disk shape.

        For remote servers, keep ``type``/``url``/``headers`` per Claude
        Code docs.  For stdio servers, drop Copilot-CLI-only fields
        (``type: "local"``, default ``tools``, empty ``id``) and emit
        an explicit ``type: "stdio"`` so ``claude mcp list`` renders
        the entry the same way it would if installed via
        ``claude mcp add --transport stdio``.

        See https://code.claude.com/docs/en/mcp
        """
        if not isinstance(entry, dict):
            return entry
        out = dict(entry)

        if cls._is_remote_mcp_entry(out):
            if out.get("id") in ("", None):
                out.pop("id", None)
            if out.get("tools") == ["*"]:
                out.pop("tools", None)
            return out

        if out.get("type") in (None, "local", "stdio"):
            out["type"] = "stdio"
        if out.get("tools") == ["*"]:
            out.pop("tools", None)
        if out.get("id") in ("", None):
            out.pop("id", None)
        return out

    @classmethod
    def _retained_previous_entry(cls, prev: dict, new_cfg: dict) -> dict:
        """Return *prev* without the keys of the transport *new_cfg* is not.

        A redeclaration that switches transport must not leave the previous
        transport's keys behind.  A surviving ``url`` keeps the entry
        classified as remote, so the stdio shape never wins and a stale
        ``Authorization`` header stays in the Claude Code config.

        The keys are selected from the update rather than from a comparison
        of the two entries, so an entry already carrying both transports --
        written by a release that merged them unconditionally -- is repaired
        by the next install that writes it instead of matching its own mixed shape and
        surviving.  Keys APM does not manage (hand-authored OAuth blocks and
        the like) describe no transport and are retained either way.
        """
        declares_transport = any(new_cfg.get(key) for key in ("type", "url", "command"))
        is_remote = cls._is_remote_mcp_entry(new_cfg if declares_transport else prev)
        stale = cls._STDIO_TRANSPORT_KEYS if is_remote else cls._REMOTE_TRANSPORT_KEYS
        compatible_types = cls._REMOTE_TYPES if is_remote else ("local", "stdio")
        # Keep a compatible type in place so repeated writes retain field order.
        return {
            key: value
            for key, value in prev.items()
            if key not in stale or (key == "type" and value in compatible_types)
        }

    @classmethod
    def _merge_mcp_server_dicts(
        cls, existing_servers: dict, config_updates: dict, managed_fields: set[str] | None = None
    ) -> None:
        """Merge *config_updates* into *existing_servers* in place.

        Per-server entries are shallow-merged: ``{**old, **new}`` so keys present
        only on plugin- or hand-authored configs (e.g. OAuth blocks)
        survive when an update omits them.  Keys in *new* overwrite *old* on
        conflict so APM/registry installs still refresh ``command``/``args``/etc.
        The previous entry first drops the keys of the transport the update
        does not declare, so the merged entry describes exactly one.
        """
        for name, new_cfg in config_updates.items():
            if not isinstance(new_cfg, dict):
                existing_servers[name] = new_cfg
                continue
            prev = existing_servers.get(name)
            if isinstance(prev, dict):
                if managed_fields:
                    prev = {
                        key: value
                        for key, value in prev.items()
                        if key not in managed_fields or key in new_cfg
                    }
                merged = {**cls._retained_previous_entry(prev, new_cfg), **new_cfg}
                existing_servers[name] = merged
            else:
                existing_servers[name] = dict(new_cfg)

    def _merge_and_normalize_updates(
        self, data: dict, config_updates: dict, managed_fields: set[str] | None = None
    ) -> None:
        if "mcpServers" not in data:
            data["mcpServers"] = {}
        self._merge_mcp_server_dicts(data["mcpServers"], config_updates, managed_fields)
        for name in config_updates:
            ent = data["mcpServers"].get(name)
            if isinstance(ent, dict):
                data["mcpServers"][name] = self._normalize_mcp_entry_for_claude_code(ent)

    def _is_user_scope(self) -> bool:
        return bool(self.user_scope)

    def _project_mcp_path(self) -> Path:
        return self.project_root / ".mcp.json"

    @classmethod
    def resolve_user_claude_unresolved_path(cls) -> Path:
        """Return the un-normalized path for user-scope Claude Code config.

        Used for symlink pre-checks before canonical resolution.
        """
        from ...integration.targets import configured_user_root

        config_dir = configured_user_root("claude")
        return (config_dir if config_dir is not None else Path.home()) / ".claude.json"

    @classmethod
    def resolve_user_claude_json_path(cls, unresolved_path: Path | None = None) -> Path:
        """Resolve the selected destination, optionally reusing a checked path."""
        path = (
            unresolved_path
            if unresolved_path is not None
            else cls.resolve_user_claude_unresolved_path()
        )
        return path.parent.resolve(strict=False) / path.name

    def _user_claude_json_path(self) -> Path:
        return self.resolve_user_claude_json_path()

    def _should_write_project(self) -> bool:
        return (self.project_root / ".claude").is_dir()

    def get_config_path(self):
        if self._is_user_scope() or self._is_local_scope():
            return str(self._user_claude_json_path())
        return str(self._project_mcp_path())

    def get_current_config(self):
        if self._is_local_scope():
            return self._current_local_config()
        path = self._user_claude_json_path() if self._is_user_scope() else self._project_mcp_path()
        if not path.is_file():
            return {"mcpServers": {}}
        # BOM-aware like the merge parser, so a same-name user server is seen (#5596).
        from ...core.conflict_detector import object_server_table
        from ...integration.user_config_reader import read_user_json_view

        data = read_user_json_view(path, None if self._is_user_scope() else self.project_root)
        # A non-object table stays as read, so the one rule (object_server_table)
        # reports it as not an object and no proof treats it as empty (#5653).
        table = object_server_table(data, "mcpServers")
        return {"mcpServers": data["mcpServers"] if table is None else table}

    def _is_local_scope(self) -> bool:
        """A personal claude at project scope writes Claude's local scope (#5955)."""
        from apm_cli.install.harness_overlay import is_personal

        return not self._is_user_scope() and is_personal("claude")

    def _local_project_key(self) -> str:
        return str(Path(self.project_root).resolve())

    def _current_local_config(self) -> dict:
        path = self._user_claude_json_path()
        if not path.is_file():
            return {"mcpServers": {}}
        from ...integration.user_config_reader import read_user_json_view

        data = read_user_json_view(path, None)
        projects = data.get("projects") if isinstance(data, dict) else None
        entry = projects.get(self._local_project_key()) if isinstance(projects, dict) else None
        servers = entry.get("mcpServers") if isinstance(entry, dict) else None
        return {"mcpServers": servers if isinstance(servers, dict) else {}}

    def update_config(
        self, config_updates, enabled=True, *, managed_fields: set[str] | None = None
    ):
        if self._is_user_scope():
            return self._merge_user_mcp(config_updates, managed_fields=managed_fields)
        if self._is_local_scope():
            return self._merge_local_mcp(config_updates, managed_fields=managed_fields)
        if not self._should_write_project():
            library_logger().warning(
                f"Skipped Claude Code project MCP -- .claude/ not found in {self.project_root}"
            )
            return False
        path = self._project_mcp_path()
        try:
            data = self._parse_json_config_for_update(path)
            if data is None:
                return False
            self._merge_and_normalize_updates(data, config_updates, managed_fields)
            self._write_json_config(path, data, shared=True)
            return True
        except OSError:
            return False

    def _merge_user_mcp(self, config_updates, *, managed_fields: set[str] | None = None) -> bool:
        path = self._user_claude_json_path()
        try:
            data = self._parse_json_config_for_update(path)
            if data is None:
                return False
            self._merge_and_normalize_updates(data, config_updates, managed_fields)
            from .config_journal import journal_config_write, journal_config_written

            journal_config_write(path, json_config_text(path, data, default_trailing_newline=True))
            write_json_config(path, data, default_trailing_newline=True, new_file_mode=0o600)
            journal_config_written(path)
            _log.debug("Claude user-scope MCP config written to %s", path)
            return True
        except OSError:
            return False

    def _merge_local_mcp(self, config_updates, *, managed_fields: set[str] | None = None) -> bool:
        """Merge into ``projects[<real project path>].mcpServers`` of ~/.claude.json.

        The user's own file, which Claude Code itself rewrites while running and
        which holds auth state: compare-and-swap (the bytes read must still be
        on disk just before the replace; one retry, then refuse naming only the
        path), the existing file mode is kept, an unparseable file is refused
        by the parser and keeps its bytes, and a non-object ``projects`` or
        project entry is refused rather than replaced. Contents are never logged.
        """
        import stat

        path = self._user_claude_json_path()
        for _attempt in range(2):
            try:
                before = path.read_bytes() if path.is_file() else None
                data = self._parse_json_config_for_update(path)
                if data is None:
                    return False
                projects = data.setdefault("projects", {})
                entry = (
                    projects.setdefault(self._local_project_key(), {})
                    if isinstance(projects, dict)
                    else None
                )
                if not isinstance(entry, dict):
                    library_logger().warning(
                        f"Skipped Claude Code local MCP -- {path} has a non-object project entry"
                    )
                    return False
                self._merge_and_normalize_updates(entry, config_updates, managed_fields)
                text = json_config_text(path, data, default_trailing_newline=True)
                current = path.read_bytes() if path.is_file() else None
                if current != before:
                    continue  # Claude wrote the file meanwhile: start over from its bytes
                mode = stat.S_IMODE(path.stat().st_mode) if before is not None else None
                from .config_journal import journal_config_write, journal_config_written

                journal_config_write(path, text)
                write_json_config(
                    path,
                    data,
                    default_trailing_newline=True,
                    new_file_mode=0o600,
                    file_mode=mode,
                )
                journal_config_written(path)
                return True
            except OSError:
                return False
        library_logger().warning(
            f"Skipped Claude Code local MCP -- {path} changed while APM was updating it; "
            "rerun apm install"
        )
        return False

    def configure_mcp_server(
        self,
        server_url,
        server_name=None,
        enabled=True,
        env_overrides=None,
        server_info_cache=None,
        runtime_vars=None,
        managed_fields: set[str] | None = None,
    ):
        if not server_url:
            library_logger().error("server_url cannot be empty")
            return False

        if (
            not self._is_user_scope()
            and not self._is_local_scope()
            and not self._should_write_project()
        ):
            library_logger().warning(
                f"Skipped Claude Code project MCP -- .claude/ not found in {self.project_root}"
            )
            return False

        try:
            if server_info_cache and server_url in server_info_cache:
                server_info = server_info_cache[server_url]
            else:
                server_info = self.registry_client.find_server_by_reference(server_url)

            if not server_info:
                library_logger().error(f"MCP server '{server_url}' not found in registry")
                return False

            config_key = self.determine_config_key(server_url, server_name, server_info)

            previously_baked = self._begin_env_tracking(server_url, server_name, server_info)
            server_config = self._format_server_config(server_info, env_overrides, runtime_vars)
            if server_config is None:  # refused (mcp_env_reference) or unsupported
                return False
            fingerprint = self.managed_fingerprint(
                self._normalize_mcp_entry_for_claude_code(server_config)
            )
            ok = self.update_config({config_key: server_config}, managed_fields=managed_fields)
            if not ok:
                library_logger().error(
                    f"Failed to write MCP config for '{config_key}' to {self._client_label}"
                )
                return False
            self.written_mcp_hashes[server_url] = fingerprint
            self._record_env_diagnostics(config_key, server_config, previously_baked)

            # The integrator's install tree reports success once (#3994).
            return True

        except Exception:
            # Do not interpolate the exception message: registry URLs and
            # other inputs may carry embedded credentials.
            library_logger().error("Error configuring MCP server")
            return False
