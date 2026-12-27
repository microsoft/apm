"""Local-edit hint wording."""

from __future__ import annotations

import pytest

from apm_cli.install.drift import DriftFinding, render_drift_text
from apm_cli.install.local_edits import (
    install_keeps_edit,
    local_edit_hint,
    overwrite_notice,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-user-facing-output-diagnostics")]


class TestLocalEditHint:
    def test_audit_wording_points_at_export_patch(self) -> None:
        text = local_edit_hint(2)
        assert text.startswith("2 local edit(s) to managed files that the next 'apm install'")
        assert "run 'apm export-patch'" in text
        assert text.isascii()

    def test_install_notice_names_the_overwritten_files(self) -> None:
        text = overwrite_notice([".github/agents/a.agent.md"])
        assert text.startswith("This install overwrites 1 locally edited managed file(s)")
        assert ".github/agents/a.agent.md" in text
        assert "run 'apm export-patch'" in text
        assert text.isascii()

    def test_install_keeps_an_edit_of_every_kind(self) -> None:
        # Skills refuse a modified member; other kinds need deployment evidence (#4360).
        assert install_keeps_edit(".agents/skills/kit/SKILL.md")
        assert install_keeps_edit(".github/instructions/kit.instructions.md")


class TestDriftTextHint:
    def test_modified_findings_add_export_hint(self) -> None:
        out = render_drift_text(
            [
                DriftFinding(path=".github/a.md", kind="modified", package="org/pkg"),
                DriftFinding(path=".github/b.md", kind="modified", package="org/pkg"),
            ]
        )
        assert local_edit_hint(2, overwritten=0) in out
        # The hint precedes the restore advice, which moves the edited files
        # aside, never deletes them (#3994, RA-044).
        assert out.index("apm export-patch") < out.index("Move the edited files aside")
        assert "Delete" not in out
        assert "Run 'apm install' to re-sync" not in out

    def test_bundle_file_restore_names_the_bundle_reinstall(self) -> None:
        """'apm install' never redeploys bundle files; reinstalling the bundle does (#3994)."""
        out = render_drift_text(
            [DriftFinding(path=".claude/agents/a.md", kind="modified", package="local-bundle")]
        )
        flat = " ".join(out.split())
        assert "then rerun the install command you used for that bundle to restore them" in flat
        assert "<bundle-path>" not in flat  # never a placeholder (#7522)
        assert "rerun 'apm install'," not in flat

    def test_project_local_and_unintegrated_findings_get_no_hint(self) -> None:
        out = render_drift_text(
            [
                DriftFinding(path="AGENTS.md", kind="modified", package="."),
                DriftFinding(path=".github/c.md", kind="unintegrated", package="org/pkg"),
            ]
        )
        assert "apm export-patch" not in out


@pytest.mark.parametrize("retired", [True, False], ids=["gate-retired", "user-edit"])
def test_shared_hook_config_drift_gets_local_edit_advice_only_for_user_edits(retired):
    """RA-028: gate residue in a shared hook config is re-synced, never exported."""
    finding = DriftFinding(
        path=".claude/settings.json", kind="modified", owned_entries_only=retired
    )

    text = render_drift_text([finding])

    assert "Drift detected: 1 file(s)" in text
    cause = (
        "    - .claude/settings.json (APM-owned hook entries retired by an executables decision)\n"
    )
    assert (cause in text) is retired
    if retired:
        for advice in ("local edit", "export-patch", "Move the edited files aside"):
            assert advice not in text
        assert "Run 'apm install' to re-sync deployed files with the lockfile." in text
    else:
        # R191b/c: a merged hook config gets the entry-level remedy, never an export
        # hint or a whole-file move (the file holds other entries).
        for advice in ("local edit", "export-patch", "Move the edited files aside"):
            assert advice not in text
        assert (
            "  [i] Remove or restore the entry edited in .claude/settings.json yourself; "
            "keep the file. Then run 'apm install' to restore a removed entry.\n"
        ) in text + "\n"


def test_apm_home_at_home_is_still_user_scope(tmp_path, monkeypatch) -> None:
    """APM_HOME=$HOME: the workspace is the deploy root, yet it is user scope (-g remedy)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("APM_HOME", str(tmp_path))
    finding = DriftFinding(path=".claude/agents/a.md", kind="modified", package="org/pkg")

    text = render_drift_text([finding], project_root=tmp_path)

    assert "apm install -g" in text, text
    assert "export-patch" not in text, text


@pytest.mark.parametrize("path", [".gemini/config/hooks.json", "<claude-config>/settings.json"])
def test_user_scope_merged_hook_configs_are_merged(tmp_path, monkeypatch, path: str) -> None:
    """R191c applies at every user-scope root: antigravity, a relocated Claude dir."""
    from apm_cli.install.local_edits import is_merged_hook_config

    claude = tmp_path / "claude-config"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    resolved = path.replace("<claude-config>", claude.resolve().as_posix())

    assert is_merged_hook_config(resolved)
    assert not is_merged_hook_config(
        resolved.replace("hooks.json", "other.json").replace("settings.json", "other.json")
    )

    text = render_drift_text([DriftFinding(path=resolved, kind="modified", package="org/pkg")])
    assert text.count("Remove or restore the entry") == 1, text
    assert "Move the edited files aside" not in text and "export-patch" not in text, text


def test_a_retired_windsurf_hook_config_is_not_a_merged_config(tmp_path, monkeypatch) -> None:
    """#6694: APM writes no Windsurf hooks, so a legacy ~/.codeium/windsurf/hooks.json is not
    a merged config for the edit hint (retirement still edits it entry by entry; see
    test_hook_event_contract::test_a_no_hooks_harness_retires_the_hooks_an_older_apm_wrote)."""
    from apm_cli.install.local_edits import is_merged_hook_config

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert not is_merged_hook_config(".codeium/windsurf/hooks.json")
    assert not is_merged_hook_config(".windsurf/hooks.json")


def test_a_frozen_refusal_with_only_unresolved_paths_still_names_a_recovery_step() -> None:
    """#7522 review: a frozen refusal whose only findings are unresolved deployed paths
    (a deployed file replaced by a symlink) has no hash drift; it still names the
    recovery steps main printed, never a bare 'nothing was deployed'."""
    from apm_cli.core.remediation import either_sentence
    from apm_cli.install.local_edits import edited_file_remediations, frozen_file_advice

    advice = frozen_file_advice([], None, False)

    assert advice, "no recovery step"
    assert advice == either_sentence(*edited_file_remediations(user_scope=False, exportable=False))
