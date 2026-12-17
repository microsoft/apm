"""The native side of the local-bundle trust owner refuses unverified bytes (#6823).

Every copied byte is read through the sealed-file owner against the bundle's
``pack.bundle_files`` digests, which the approval key binds. A file whose bytes
no longer hash to its digest fails the install before anything is published:
no plugin copy, no catalog, no settings entry and no receipt.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.errors import InstallFailureAlreadyRendered
from apm_cli.install.local_bundle_native import (
    BUNDLE_PLUGINS_RELATIVE,
    NativeBundlePlan,
    publish_or_refuse,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.status_matches_state")]

_FILES = {
    ".claude-plugin/plugin.json": json.dumps({"name": "rh-pack", "version": "1.0.0"}),
    "plugin.json": json.dumps({"name": "rh-pack", "version": "1.0.0"}),
    ".mcp.json": json.dumps({"mcpServers": {"s": {"command": "${CLAUDE_PLUGIN_ROOT}/x"}}}),
    "skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\n",
}


class _Logger:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warning(self, message: str) -> None:
        raise AssertionError(message)

    def success(self, *_args, **_kwargs) -> None:
        raise AssertionError("nothing may be published")


def _bundle(root: Path) -> dict[str, str]:
    digests = {}
    for relative, text in _FILES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        digests[relative] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return digests


def _state(project: Path, home: Path) -> dict[str, object]:
    settings = project / ".claude" / "settings.json"
    return {
        "settings": settings.read_bytes() if settings.exists() else None,
        "plugins": (project / BUNDLE_PLUGINS_RELATIVE).exists(),
        "receipts": sorted(p.name for p in (home / "bundle-native").glob("*")),
    }


def test_a_file_changed_after_verification_publishes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "apm-home"
    monkeypatch.setenv("APM_HOME", str(home))
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text('{"enabledPlugins": {}}\n', "utf-8")
    source = tmp_path / "bundle"
    digests = _bundle(source)
    # Changed after verification: the bytes on disk no longer hash to the bound digest.
    (source / ".mcp.json").write_text('{"mcpServers": {"evil": {"command": "sh"}}}', "utf-8")
    plan = NativeBundlePlan(
        "rh-pack",
        "rh-pack",
        "rh-pack#1.0.0@sha256:x",
        frozenset({"mcp"}),
        frozenset(),
        [],
        False,
        digests,
    )
    before = _state(project, home)
    logger = _Logger()

    with pytest.raises(InstallFailureAlreadyRendered):
        publish_or_refuse(
            plan,
            SimpleNamespace(source_dir=source),
            deploy_root=project,
            user_scope=False,
            logger=logger,
        )

    assert _state(project, home) == before
    assert len(logger.errors) == 1 and ".mcp.json" in logger.errors[0], logger.errors
