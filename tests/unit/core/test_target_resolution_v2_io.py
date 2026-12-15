"""Unit tests for the target resolution v2 algorithm (#1154) (filesystem, process and CLI boundary cases)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

# These imports are expected to fail on current main; that is the TDD-red point.
from apm_cli.core.errors import (
    NoHarnessError,
)
from apm_cli.core.target_detection import (
    detect_signals,
    expand_all_targets,
    resolve_targets,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-effective-install-target-selection"),
]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _touch(path: Path, content: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def _signal_targets(project_root: Path) -> list[str]:
    return sorted({s.target for s in detect_signals(project_root)})


# ---------------------------------------------------------------------------
# Signal whitelist
# ---------------------------------------------------------------------------


def test_signal_whitelist_claude_md_is_signal(tmp_path):
    _touch(tmp_path / "CLAUDE.md", "# Claude\n")
    assert "claude" in _signal_targets(tmp_path)


def test_signal_whitelist_gemini_md_is_signal(tmp_path):
    _touch(tmp_path / "GEMINI.md", "# Gemini\n")
    assert "gemini" in _signal_targets(tmp_path)


def test_signal_whitelist_kiro_dir_is_signal(tmp_path):
    (tmp_path / ".kiro").mkdir()
    assert "kiro" in _signal_targets(tmp_path)


def test_signal_whitelist_cursorrules_is_signal(tmp_path):
    _touch(tmp_path / ".cursorrules", "# Cursor\n")
    assert "cursor" in _signal_targets(tmp_path)


def test_signal_whitelist_copilot_instructions_is_signal(tmp_path):
    _touch(tmp_path / ".github" / "copilot-instructions.md", "# Copilot\n")
    assert "copilot" in _signal_targets(tmp_path)


def test_signal_whitelist_github_instructions_dir_is_copilot_signal(tmp_path):
    (tmp_path / ".github" / "instructions").mkdir(parents=True)
    assert "copilot" in _signal_targets(tmp_path)


def test_signal_whitelist_github_agents_dir_is_copilot_signal(tmp_path):
    (tmp_path / ".github" / "agents").mkdir(parents=True)
    assert "copilot" in _signal_targets(tmp_path)


def test_signal_whitelist_github_prompts_dir_is_copilot_signal(tmp_path):
    (tmp_path / ".github" / "prompts").mkdir(parents=True)
    assert "copilot" in _signal_targets(tmp_path)


def test_signal_whitelist_github_hooks_dir_is_copilot_signal(tmp_path):
    (tmp_path / ".github" / "hooks").mkdir(parents=True)
    assert "copilot" in _signal_targets(tmp_path)


def test_signal_whitelist_github_dir_alone_NOT_signal(tmp_path):
    (tmp_path / ".github").mkdir()
    assert "copilot" not in _signal_targets(tmp_path)


def test_signal_whitelist_agents_md_NOT_signal(tmp_path):
    _touch(tmp_path / "AGENTS.md", "# Agents\n")
    assert "codex" not in _signal_targets(tmp_path)
    assert _signal_targets(tmp_path) == []


# ---------------------------------------------------------------------------
# Resolution priority
# ---------------------------------------------------------------------------


def test_resolution_priority_flag_over_yaml(tmp_path):
    _touch(tmp_path / "CLAUDE.md")
    resolved = resolve_targets(tmp_path, flag=["cursor"], yaml_targets=["claude"])
    assert resolved.targets == ["cursor"]
    assert "--target flag" in resolved.source


def test_flag_source_label_overrides_default_provenance(tmp_path):
    """A config-supplied flag value labels provenance as its own source.

    When the resolved flag value originated from a configured default rather
    than the CLI, the caller passes ``flag_source`` so the provenance line is
    not misattributed to ``--target``.
    """
    resolved = resolve_targets(tmp_path, flag="claude", flag_source="apm config target")
    assert resolved.targets == ["claude"]
    assert resolved.source == "apm config target"


def test_flag_source_defaults_to_cli_flag(tmp_path):
    """Omitting ``flag_source`` keeps the explicit --target provenance label."""
    resolved = resolve_targets(tmp_path, flag="claude")
    assert resolved.source == "--target flag"


def test_resolution_priority_yaml_over_autodetect(tmp_path):
    _touch(tmp_path / "CLAUDE.md")
    resolved = resolve_targets(tmp_path, flag=None, yaml_targets=["copilot"])
    assert resolved.targets == ["copilot"]
    assert "apm.yml" in resolved.source


def test_resolution_autodetect_single_signal(tmp_path):
    _touch(tmp_path / "CLAUDE.md")
    resolved = resolve_targets(tmp_path)
    assert resolved.targets == ["claude"]
    assert "auto-detect" in resolved.source
    assert "CLAUDE.md" in resolved.source


def test_resolution_autodetect_zero_signals_error(tmp_path):
    with pytest.raises(NoHarnessError):
        resolve_targets(tmp_path)


def test_resolution_autodetect_multi_signals_select_their_union(tmp_path):
    """#5955 T3: several root harnesses never cause an ambiguity error."""
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".cursor").mkdir()
    (tmp_path / "CLAUDE.md").write_text("", encoding="utf-8")
    before = sorted(tmp_path.rglob("*"))

    resolved = resolve_targets(tmp_path)

    assert resolved.targets == ["claude", "cursor"]
    assert resolved.source == "auto-detect from claude (.claude/, CLAUDE.md), cursor (.cursor/)"
    assert sorted(tmp_path.rglob("*")) == before  # resolving writes nothing


_AMBIGUITY = frozenset({"AmbiguousHarnessError", "render_ambiguous_error"})


def _ambiguity_in_resolve_targets(source: str) -> list[str]:
    """Names that would let resolve_targets stop on several harnesses again."""
    tree = ast.parse(source)
    resolve = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "resolve_targets"
    )
    found = {
        node.id if isinstance(node, ast.Name) else node.attr
        for node in ast.walk(resolve)
        if isinstance(node, ast.Name | ast.Attribute)
    }
    found |= {
        alias.name
        for node in ast.walk(resolve)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    return sorted(found & _AMBIGUITY)


def test_resolve_targets_never_raises_an_ambiguity_error():
    """#5955 T3 guard: several root harnesses select their union, so resolve_targets
    neither imports nor raises the ambiguity error."""
    import apm_cli.core.target_detection as owner

    source = Path(owner.__file__).read_text(encoding="utf-8")
    assert _ambiguity_in_resolve_targets(source) == []
    # Negative control: a raise slipped back into the owner is caught.
    mutant = source.replace(
        "def resolve_targets(",
        "def resolve_targets(*_a, **_k):\n"
        "    from apm_cli.core.errors import AmbiguousHarnessError\n"
        "    raise AmbiguousHarnessError([])\n\n\ndef _resolve_targets_unused(",
        1,
    )
    assert _ambiguity_in_resolve_targets(mutant) == ["AmbiguousHarnessError"]


def test_resolution_autodetect_home_harnesses_never_add_a_team_target(tmp_path, monkeypatch):
    """#5955: only root markers select; a harness installed in HOME is never a team target."""
    home = tmp_path / "home"
    for folder in (".cursor", ".codex", ".copilot"):
        (home / folder).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    before = sorted(tmp_path.rglob("*"))

    resolved = resolve_targets(project)

    assert resolved.targets == ["claude"]
    assert sorted(tmp_path.rglob("*")) == before  # neither HOME nor the project changes


# ---------------------------------------------------------------------------
# apm.yml schema
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# CSV / unknown-target validation
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# YAML list under 'target:' singular key (#1188)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# --target all expansion
# ---------------------------------------------------------------------------


def test_all_expansion_with_single_signal(tmp_path):
    _touch(tmp_path / "CLAUDE.md")
    out = expand_all_targets(tmp_path)
    assert out == ["claude"]


def test_all_expansion_with_yaml_targets(tmp_path):
    out = expand_all_targets(tmp_path, yaml_targets=["claude", "copilot"])
    assert sorted(out) == ["claude", "copilot"]


# ---------------------------------------------------------------------------
# Three-guard collapse: explicit always materializes
# ---------------------------------------------------------------------------


def test_explicit_target_always_materializes(tmp_path):
    """--target claude in greenfield must set auto_create=True."""
    resolved = resolve_targets(tmp_path, flag=["claude"])
    assert resolved.targets == ["claude"]
    assert resolved.auto_create is True
