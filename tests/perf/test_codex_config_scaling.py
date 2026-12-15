"""A global MCP write costs the same per entry with 50 or 500 unrelated Codex projects (#6595).

The Codex adapter round-trips ``~/.codex/config.toml`` through tomlkit on every
global MCP install and uninstall. tomlkit 0.15.0 parsed and rendered a document
in time quadratic in its table count, so 500 unrelated ``[projects."..."]``
entries cost about 100 times what 50 did, not 10. This cell times the real
write path at both sizes and bounds the per-entry cost ratio, which is about 1
when the cost is linear and about 10 when it is quadratic.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from apm_cli.adapters.client.codex import CodexClientAdapter

pytestmark = [
    pytest.mark.component,
    pytest.mark.benchmark,
    pytest.mark.promise("P-PERF-count-budgets"),
    pytest.mark.skipif(
        os.environ.get("PYTEST_PERF") != "1",
        reason="Perf scaling scenarios are opt-in (PYTEST_PERF=1)",
    ),
]

_SMALL, _LARGE = 50, 500
_PER_ENTRY_RATIO_MAX = 3.0
_REPEATS = 5


def _codex_config(entries: int) -> str:
    return "".join(
        f'[projects."/tmp/project-{i}"]\ntrust_level = "trusted"\n\n' for i in range(entries)
    )


def _global_write_seconds(home: Path, entries: int) -> tuple[float, str]:
    """Fastest wall time of one global MCP server write into a config with *entries* projects,
    and the config text the last write left on disk."""
    config = home / ".codex" / "config.toml"
    samples = []
    for attempt in range(_REPEATS):
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(_codex_config(entries), encoding="utf-8")
        adapter = CodexClientAdapter(user_scope=True)
        started = time.perf_counter()
        written = adapter.update_config({f"example-{attempt}": {"command": "node", "args": []}})
        samples.append(time.perf_counter() - started)
        assert written is True
    return min(samples), config.read_text(encoding="utf-8")


def test_a_global_mcp_write_costs_the_same_per_entry_with_many_codex_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    _global_write_seconds(tmp_path, _SMALL)  # warm imports and caches

    small, _ = _global_write_seconds(tmp_path, _SMALL)
    large, written = _global_write_seconds(tmp_path, _LARGE)

    # The write kept every unrelated project and added the server.
    assert f'[projects."/tmp/project-{_LARGE - 1}"]' in written
    assert f"[mcp_servers.example-{_REPEATS - 1}]" in written

    per_entry_ratio = (large / _LARGE) / (small / _SMALL)
    assert per_entry_ratio < _PER_ENTRY_RATIO_MAX, (
        f"per-entry cost grew {per_entry_ratio:.1f}x from {_SMALL} to {_LARGE} unrelated "
        f"Codex projects ({small:.3f}s vs {large:.3f}s): the TOML round-trip is superlinear"
    )
