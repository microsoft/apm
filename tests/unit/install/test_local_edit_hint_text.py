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
        assert (
            "then run 'apm install <bundle-path>' to reinstall the bundle that deployed them"
            in flat
        )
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
