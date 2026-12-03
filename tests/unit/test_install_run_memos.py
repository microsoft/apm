"""#5838 slice 3: per-run work an install repeats is done once, with the same result."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from types import CodeType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.compilation.inventory import CompileInventory
from apm_cli.deps.registry import config_loader
from apm_cli.primitives.discovery import clear_discovery_cache, discover_primitives
from apm_cli.utils import yaml_io

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-install-run-memos")]


def _count_calls(code: CodeType, action: Callable[[], object]) -> int:
    """Count calls of *code* while *action* runs, observing without patching."""
    calls = 0

    def profiler(frame, event, _arg):
        nonlocal calls
        if event == "call" and frame.f_code is code:
            calls += 1

    previous = sys.getprofile()
    sys.setprofile(profiler)
    try:
        action()
    finally:
        sys.setprofile(previous)
    return calls


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_discovery_walks_a_package_once_for_every_primitive_type(tmp_path: Path) -> None:
    _write(tmp_path / ".apm/agents/a.agent.md", "---\ndescription: A\n---\nagent\n")
    _write(tmp_path / ".apm/instructions/i.instructions.md", "---\napplyTo: '**'\n---\nrule\n")
    _write(tmp_path / ".apm/context/c.context.md", "context\n")
    clear_discovery_cache()
    found = []

    walks = _count_calls(
        CompileInventory.collect.__func__.__code__,
        lambda: found.append(discover_primitives(str(tmp_path))),
    )

    assert walks == 1
    names = sorted(p.file_path.name for p in found[0].all_primitives())
    assert names == ["a.agent.md", "c.context.md", "i.instructions.md"]


def test_registry_yaml_is_parsed_once_per_file_version(tmp_path: Path) -> None:
    workspace = tmp_path / "apm.yml"
    _write(workspace, "registries:\n  corp:\n    url: https://corp.example.com\n")
    results = []

    parses = _count_calls(
        yaml_io.load_yaml.__code__,
        lambda: results.extend(config_loader._load_yaml_registries(workspace) for _ in range(3)),
    )

    assert parses == 1
    assert results == [{"corp": "https://corp.example.com"}] * 3
    results[0]["corp"] = "https://changed.example.com"
    assert config_loader._load_yaml_registries(workspace) == {"corp": "https://corp.example.com"}

    _write(workspace, "registries:\n  other:\n    url: https://other.example.com/v2\n")
    assert config_loader._load_yaml_registries(workspace) == {
        "other": "https://other.example.com/v2"
    }


def test_global_hint_skips_the_apm_modules_walk_without_a_root_context_target() -> None:
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.phases.finalize import _hint_global_root_context

    native = SimpleNamespace(name="GitHub Copilot", compile_family="vscode")
    native.include_scoped_in_user_root_context = False
    native.for_scope = MagicMock(return_value=native)
    ctx = MagicMock(scope=InstallScope.USER, dry_run=False, targets=[native])

    with patch(
        "apm_cli.compilation.user_root_context.discover_global_instructions",
        return_value=[SimpleNamespace(apply_to=None)],
    ) as walk:
        _hint_global_root_context(ctx)

    walk.assert_not_called()
    ctx.logger.info.assert_not_called()
