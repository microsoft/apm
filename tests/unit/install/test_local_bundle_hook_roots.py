"""The local-bundle unresolved-root filter reads every hook shape the integrator does (#6823)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.install.local_bundle_hook_roots import skip_unrewritable_hooks

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-local-bundle-hook-trust")]

ROOT = "${CLAUDE_PLUGIN_ROOT}"


def _write(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_every_hook_shape_with_an_unresolved_root_is_dropped(tmp_path: Path) -> None:
    """Flat handlers, shell-specific keys and a normalized naked event map are read
    through the canonical walker, so none is written with ${CLAUDE_PLUGIN_ROOT}."""
    stage = tmp_path / "stage"
    _write(stage / "bin" / "start.sh", "")  # a script the bundle ships
    wrapped = _write(
        stage / "hooks" / "hooks.json",
        {
            "hooks": {
                "SessionStart": [
                    {"type": "command", "command": f"{ROOT}/bin/absent.sh"},  # flat
                    {
                        "hooks": [
                            {"type": "command", "bash": f"{ROOT}/bin/absent.sh"},  # shell key
                            {"type": "command", "command": f"{ROOT}/bin/start.sh"},  # rewritable
                        ]
                    },
                ]
            }
        },
    )
    naked = _write(
        stage / ".apm" / "hooks" / "extra.json",  # what normalization materializes
        {"Stop": [{"hooks": [{"type": "command", "command": f"{ROOT}/bin/absent.sh"}]}]},
    )

    skip_unrewritable_hooks(stage, "bundle", "fix", False)

    kept = json.loads(wrapped.read_text(encoding="utf-8"))
    assert kept == {
        "hooks": {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": f"{ROOT}/bin/start.sh"}]},
            ]
        }
    }
    assert "absent.sh" not in naked.read_text(encoding="utf-8")


def test_a_hook_with_only_rewritable_roots_is_left_byte_identical(tmp_path: Path) -> None:
    stage = tmp_path / "stage"
    _write(stage / "bin" / "start.sh", "")
    config = _write(
        stage / "hooks" / "hooks.json",
        {"hooks": {"Stop": [{"type": "command", "command": f"{ROOT}/bin/start.sh"}]}},
    )
    before = config.read_bytes()

    skip_unrewritable_hooks(stage, "bundle", "fix", False)

    assert config.read_bytes() == before
