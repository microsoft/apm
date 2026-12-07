"""Lockfile locator codecs for targets whose deploy root is resolved at runtime.

``KNOWN_TARGETS`` binds them as ``external_locator_encoder`` and
``external_locator_decoder``; each defers to its target's native path module.
"""

from __future__ import annotations

from pathlib import Path


def _encode_cowork_locator(path: Path, deploy_root: Path) -> str:
    """Translate a Cowork path through its native target adapter."""
    from apm_cli.integration.copilot_cowork_paths import to_lockfile_path

    return to_lockfile_path(path, deploy_root)


def _decode_cowork_locator(locator: str, deploy_root: Path) -> Path:
    """Translate a Cowork lockfile URI through its native target adapter."""
    from apm_cli.integration.copilot_cowork_paths import from_lockfile_path

    return from_lockfile_path(locator, deploy_root)


def _encode_copilot_app_locator(path: Path) -> str:
    """Translate an app workflow row through its native target adapter."""
    from apm_cli.integration.copilot_app_db import to_lockfile_uri

    return to_lockfile_uri(path.name)
