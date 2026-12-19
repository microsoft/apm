"""The native bundle route's receipt layer (#6823): the owner of what it wrote and where.

The machine-local receipt of each registration, its plugin-root binding, and the Claude
settings, Copilot suppression and marketplace registry writes the receipt records.
``local_bundle_native`` plans, publishes and retires through this layer; nothing here
imports it back.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BUNDLE_PLUGINS_RELATIVE = ".agents/bundle-plugins"
_PROJECT_PATH = f"./{BUNDLE_PLUGINS_RELATIVE}"
_PROJECT_PREFIX = "apm-p-"
_USER_PREFIX = "apm-b-"
_RECEIPT_VERSION = 1
_CLAUDE = "claude"


class BundleNativeError(RuntimeError):
    """The native registration could not be completed; nothing was published."""


@dataclass
class _Receipt:
    """What this route wrote for one deploy root (machine-local)."""

    path: Path
    deploy_root: str
    marketplace: str = ""
    marketplace_path: str = ""
    settings: str = ""
    plugins: dict[str, dict[str, Any]] = field(default_factory=dict)

    @staticmethod
    def none_recorded() -> bool:
        """True when APM_HOME holds no receipt at all, so every root's receipt is empty."""
        from apm_cli.core.scope import get_apm_home

        return not os.path.lexists(get_apm_home() / "bundle-native")

    @classmethod
    def load(cls, deploy_root: Path, *, user_scope: bool) -> _Receipt:
        """The receipt bound to *deploy_root*'s real path and scope; empty when there is none.

        Read without following a link and only as a regular file. A receipt that
        cannot be read, names another root, or is not this version's shape (a
        ``plugins`` object of record objects) raises: nothing is removed, and audit
        and revocation never read a malformed receipt as "none registered" (#6826).
        """
        from apm_cli.core.scope import get_apm_home
        from apm_cli.utils.path_security import read_regular_file

        root = str(Path(deploy_root).resolve())
        scope = "user" if user_scope else "project"
        digest = hashlib.sha256(f"{scope}:{root}".encode()).hexdigest()[:16]
        path = get_apm_home() / "bundle-native" / f"{digest}.json"
        receipt = cls(path, root)
        if not os.path.lexists(path):
            return receipt
        try:
            raw = read_regular_file(path)  # sealed-source-exempt: APM's own receipt
            data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise BundleNativeError(f"Cannot read {path}: {exc}") from exc
        if not isinstance(data, dict) or data.get("root") != root:
            raise BundleNativeError(f"{path} does not record {root}")
        plugins = data.get("plugins")
        if (
            data.get("version") != _RECEIPT_VERSION
            or not isinstance(plugins, dict)
            or not all(isinstance(record, dict) for record in plugins.values())
        ):
            raise BundleNativeError(f"{path} is not a version {_RECEIPT_VERSION} receipt")
        receipt.marketplace = str(data.get("marketplace") or "")
        receipt.marketplace_path = str(data.get("marketplace_path") or "")
        receipt.settings = str(data.get("settings") or "")
        receipt.plugins = dict(plugins)
        return receipt

    def verify(self, deploy_root: Path, *, user_scope: bool) -> None:
        """Refuse a receipt that names anything this route did not write here.

        Its binding, settings file and every plugin name must be the ones this
        route derives for *deploy_root*, and its own generated catalog must bind each
        name to that plugin's folder (``./<name>``), the copy audit hashes (#6826).
        A receipt that records a registration also refuses a settings file this
        route writes that is reached through a link (#6826); a first publication
        asks :func:`refuse_linked_settings` itself.
        """
        from apm_cli.native_plugins.layout import catalog_sources

        if not self.plugins:
            return
        refuse_linked_settings(deploy_root, user_scope=user_scope)
        root = Path(deploy_root).absolute() / BUNDLE_PLUGINS_RELATIVE
        expected_path = _binding(deploy_root, user_scope=user_scope)[1]
        settings = _settings_file(deploy_root, user_scope=user_scope)
        sources = catalog_sources(root, self.marketplace)
        if (
            not self.marketplace.startswith(_PROJECT_PREFIX if not user_scope else _USER_PREFIX)
            or self.marketplace_path != expected_path
            or Path(self.settings) != settings
            or any(sources.get(name) != f"./{name}" for name in self.names())
        ):
            raise BundleNativeError(f"{self.path} names entries APM did not write here")

    def names(self, *, without: str | None = None) -> frozenset[str]:
        return frozenset(
            str(record["name"]) for slug, record in self.plugins.items() if slug != without
        )

    def save(self) -> None:
        from apm_cli.integration.write_seam import atomic_write_text, mkdir

        if not self.plugins:
            if self.path.is_file() and not self.path.is_symlink():
                self.path.unlink()
            return
        if self.path.is_symlink():
            raise BundleNativeError(f"{self.path} is a link; APM does not write through it")
        mkdir(self.path.parent, mode=0o700, parents=True, exist_ok=True)
        document = {
            "version": _RECEIPT_VERSION,
            "root": self.deploy_root,
            "marketplace": self.marketplace,
            "marketplace_path": self.marketplace_path,
            "settings": self.settings,
            "plugins": self.plugins,
        }
        text = json.dumps(document, indent=2, sort_keys=True) + "\n"
        atomic_write_text(self.path, text, new_file_mode=0o600)


def _binding(deploy_root: Path, *, user_scope: bool) -> tuple[str, str]:
    """``(marketplace name, path as written)``: per APM home, or per project."""
    from apm_cli.core.scope import get_apm_home
    from apm_cli.native_plugins.scopes import project_identity

    # Claude's project registry admits only ``apm-p-<8 hex>`` names; the digest
    # differs from the declared route's, so the two marketplaces never meet.
    if user_scope:
        prefix, identity = _USER_PREFIX, str(get_apm_home().resolve())
        path = str(Path(deploy_root).absolute() / BUNDLE_PLUGINS_RELATIVE)
    else:
        prefix, identity = _PROJECT_PREFIX, project_identity(Path(deploy_root))
        path = _PROJECT_PATH
    digest = hashlib.sha256(f"bundles:{identity}".encode()).hexdigest()
    return f"{prefix}{digest[:8]}", path


def _settings_file(deploy_root: Path, *, user_scope: bool) -> Path:
    from apm_cli.native_plugins.scopes import settings_path

    return settings_path(_CLAUDE, user_scope=user_scope, project_root=Path(deploy_root))


def refuse_linked_settings(deploy_root: Path, *, user_scope: bool) -> None:
    """Refuse a settings file this route writes that is reached through a link (#6826).

    The install's scope-aware link policy: at project scope no link below the
    project, so a project's bundle never writes Claude or Copilot settings outside
    it; under ``-g``, no link the user does not own (a dotfiles link stays usable).

    cost: one ``lstat`` per path component under the deploy root, per settings file.
    """
    from apm_cli.native_plugins.scopes import CLAUDE, COPILOT, settings_path
    from apm_cli.utils.path_security import first_symlink_component, foreign_user_link

    for harness in (CLAUDE,) if user_scope else (CLAUDE, COPILOT):
        path = settings_path(harness, user_scope=user_scope, project_root=Path(deploy_root))
        try:
            link = (
                foreign_user_link(path)
                if user_scope
                else first_symlink_component(Path(deploy_root), path)
            )
        except OSError:
            link = path
        if link is not None:
            raise BundleNativeError(
                f"{path} is reached through a link ({link}); APM does not write plugin "
                "settings through it. Replace the link with a regular file, then retry."
            )


def _suppress_copilot(
    deploy_root: Path,
    marketplace: str,
    path: str,
    names: frozenset[str],
    owned: frozenset[str],
    *,
    user_scope: bool,
    first: bool = False,
) -> None:
    """Switch the Claude-only plugins off for Copilot, which also reads .claude/settings.json.

    Through the declared route's one suppression owner (``copilot_suppression``):
    an APM-owned ``false`` in ``.github/copilot/settings.json`` at project scope.
    """
    if user_scope:
        return
    from apm_cli.claude_plugins.registrar import copilot_suppression
    from apm_cli.native_plugins.scopes import CLAUDE, COPILOT, settings_path
    from apm_cli.native_plugins.settings import SettingsDeclaration, write_declaration

    paths = {
        harness: settings_path(harness, user_scope=False, project_root=Path(deploy_root))
        for harness in (CLAUDE, COPILOT)
    }
    suppressed, managed = copilot_suppression(names, owned, paths, marketplace, user_scope=False)
    declaration = SettingsDeclaration(
        marketplace,
        path,
        frozenset(),
        None if first else frozenset(owned),
        None if first else (marketplace, path),
        suppressed,
        managed | frozenset(owned),
        catalog=frozenset(names),
    )
    write_declaration(paths[COPILOT], declaration)


def _write_settings(
    settings: Path, marketplace: str, path: str, plugins: frozenset[str], owned: Any
) -> None:
    from apm_cli.native_plugins.settings import SettingsDeclaration, write_declaration

    declaration = SettingsDeclaration(
        marketplace,
        path,
        frozenset(plugins),
        None if owned is None else frozenset(owned),
        previous_binding=None if owned is None else (marketplace, path),
    )
    change = write_declaration(settings, declaration)
    if change.diagnostics:
        raise BundleNativeError(
            f"{settings} already holds another '{marketplace}' binding; APM changed nothing "
            "there. Remove that entry, then retry."
        )


def _sync_registry(receipt: _Receipt, root: Path, *, user_scope: bool, logger: Any) -> None:
    """At project scope Claude loads a first session only from a registered marketplace."""
    if user_scope or not receipt.marketplace:
        return
    from apm_cli.native_plugins.claude_marketplaces import sync_project_marketplace

    sync_project_marketplace(
        receipt.marketplace,
        root,
        user_scope=False,
        claude_declared=bool(receipt.plugins),
        logger=logger,
        fingerprints={str(r["name"]): str(r["fingerprint"]) for r in receipt.plugins.values()},
    )
