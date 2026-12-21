"""Component tests for ``HookIntegrator.reconcile_dropped_targets``.

Regression coverage for issue #2253: narrowing a project's declared
``targets:`` list never reconciled the dropped target's APM-owned
merge-hook JSON config + ``apm-hooks.json`` ownership sidecar, even after
``apm install`` + ``apm prune`` -- ``_clean_apm_entries_from_json`` (the
existing, UNCHANGED primitive used by ``sync_integration``/
``reconcile_after_removal``) early-returns with no sidecar handling at all
when the native config file is absent, so a sidecar-only orphan is never
seen by ANY existing caller.

These tests exercise ``HookIntegrator.reconcile_dropped_targets`` directly
against hand-built fixtures (not through the CLI) because the partial/
malformed-state edge cases here are not reachable through a real ``apm
install`` for any target currently registered in ``_MERGE_HOOK_TARGETS``:
every registered target defaults ``schema_strict=True`` (ownership always
lives in the sidecar, never inline in native JSON -- see
``_MergeHookConfig``), so "native carries the marker with no sidecar" can
only arise from hand-authored or historical/malformed state, which these
fixtures construct directly. Full end-to-end lifecycle proof (narrow +
install + prune, negative twins, union-rule, dry-run, compile parity) lives
in the integration-contract file ``tests/integration/
test_hook_target_contraction_reconciliation.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import HookIntegrator

pytestmark = pytest.mark.component


def write_recorded_hook_lock(root: Path, *names: str) -> None:
    """A lockfile at *root* recording one ``acme/<name>`` dependency per marker name."""
    rows = "".join(
        f"  - repo_url: acme/{name}\n    host: github.com\n    resolved_commit: abc123\n"
        "    depth: 1\n"
        for name in names
    )
    (root / "apm.lock.yaml").write_text(f"version: 1\ndependencies:\n{rows}", encoding="utf-8")


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _apm_creates_json(path: Path, data: dict) -> None:
    """APM created *path*: only a creation record lets cleanup delete it (#4962)."""
    from apm_cli.integration.config_file_provenance import recorded_config_write

    path.parent.mkdir(parents=True, exist_ok=True)
    with recorded_config_write(path, manifest_root=path.parent):
        path.write_text(json.dumps(data), encoding="utf-8")


def _apm_writes_text(path: Path, text: str) -> None:
    """APM recorded writing *path* (its sidecars always are), whatever the bytes."""
    from apm_cli.integration.config_file_provenance import recorded_config_write

    path.parent.mkdir(parents=True, exist_ok=True)
    with recorded_config_write(path, manifest_root=path.parent):
        path.write_text(text, encoding="utf-8")


@pytest.fixture(autouse=True)
def _isolated_apm_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    # The project's lockfile records the packages these fixtures' markers name: a
    # dropped target retires only entries a readable lockfile proves (#7497).
    write_recorded_hook_lock(tmp_path, "pkg", "scope-kit", "fixture-claude-codex-hook-narrow")


class TestReconcileDroppedTargetsNormalCleanup:
    def test_codex_native_and_sidecar_cleaned_together(self, tmp_path: Path) -> None:
        """The real-world shape for every current merge-hook target:
        native carries no marker (schema-strict), sidecar records ownership.
        The native entry's non-marker content must match the sidecar's
        recorded entry (minus ``_apm_source``) for the shared
        ``_clean_apm_entries_from_json`` primitive to re-associate and strip
        it -- content-keyed re-injection, not raw event-name presence."""
        codex_dir = tmp_path / ".codex"
        _apm_creates_json(
            codex_dir / "hooks.json",
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo x"}]}
                    ]
                }
            },
        )
        _write_json(
            codex_dir / "apm-hooks.json",
            {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "echo x"}],
                        "_apm_source": "fixture-claude-codex-hook-narrow",
                    }
                ]
            },
        )

        stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["codex"])

        assert stats["errors"] == 0
        assert stats["files_removed"] >= 1
        assert not (codex_dir / "apm-hooks.json").exists()
        # Only the package's entry was in it: the emptied file goes (#4852).
        assert not (codex_dir / "hooks.json").exists(), "package-owned entry must be stripped"

    def test_unknown_target_name_is_silently_skipped(self, tmp_path: Path) -> None:
        """A name not in _MERGE_HOOK_TARGETS (e.g. copilot) is a no-op here --
        it is already correctly cleaned via the generic deployed_files path."""
        stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["copilot", "kiro"])
        assert stats == {"files_removed": 0, "errors": 0}

    def test_no_state_on_disk_is_a_clean_noop(self, tmp_path: Path) -> None:
        stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["codex"])
        assert stats == {"files_removed": 0, "errors": 0}

    def test_reconciliation_is_idempotent(self, tmp_path: Path) -> None:
        codex_dir = tmp_path / ".codex"
        _write_json(
            codex_dir / "hooks.json",
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo x"}]}
                    ]
                }
            },
        )
        _apm_creates_json(
            codex_dir / "apm-hooks.json",
            {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "echo x"}],
                        "_apm_source": "pkg",
                    }
                ]
            },
        )
        integrator = HookIntegrator()
        first = integrator.reconcile_dropped_targets(tmp_path, ["codex"])
        assert first["files_removed"] >= 1
        second = integrator.reconcile_dropped_targets(tmp_path, ["codex"])
        assert second == {"files_removed": 0, "errors": 0, "changed_paths": []}


class TestReconcileDroppedTargetsCursor:
    """Required-gate node-2 evidence: Cursor is registered in
    ``_MERGE_HOOK_TARGETS`` with the same ``schema_strict=True`` default as
    Codex/Claude, so it must be cleaned by the SAME generic code path --
    not a Codex-specific one. Mirrors the exact evidence shape reported
    against a real widen-then-narrow (Claude -> Claude+Cursor -> Claude)
    CLI run: a package-owned ``PreToolUse`` entry in ``.cursor/hooks.json``,
    a user-authored sibling entry, and an ``apm-hooks.json`` sidecar
    recording ``_apm_source``. Direct end-to-end CLI coverage of this same
    scenario lives in ``tests/integration/
    test_hook_target_contraction_reconciliation.py::
    test_widen_then_narrow_removes_dropped_cursor_hook_state`` and
    ``test_widen_then_narrow_preserves_user_owned_cursor_entries``."""

    def test_cursor_native_and_sidecar_cleaned_preserving_user_entry(self, tmp_path: Path) -> None:
        cursor_dir = tmp_path / ".cursor"
        _write_json(
            cursor_dir / "hooks.json",
            {
                "version": 1,
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "echo scope"}],
                        },
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "echo user-authored"}],
                        },
                    ]
                },
            },
        )
        _apm_creates_json(
            cursor_dir / "apm-hooks.json",
            {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "echo scope"}],
                        "_apm_source": "scope-kit",
                    }
                ]
            },
        )
        # Retained target's state, alongside the dropped target -- must
        # survive completely untouched.
        claude_dir = tmp_path / ".claude"
        _write_json(
            claude_dir / "settings.json",
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo scope"}]}
                    ]
                }
            },
        )
        _write_json(
            claude_dir / "apm-hooks.json",
            {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "echo scope"}],
                        "_apm_source": "scope-kit",
                    }
                ]
            },
        )

        stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["cursor"])

        assert stats == {
            "files_removed": 1,
            "errors": 0,
            "changed_paths": [
                (cursor_dir / "hooks.json").as_posix(),
                (cursor_dir / "apm-hooks.json").as_posix(),
            ],
        }
        assert not (cursor_dir / "apm-hooks.json").exists(), (
            "dropped cursor target's ownership sidecar must be removed"
        )
        native_data = json.loads((cursor_dir / "hooks.json").read_text(encoding="utf-8"))
        remaining_commands = [
            handler["command"]
            for entry in native_data.get("hooks", {}).get("PreToolUse", [])
            for handler in entry.get("hooks", [])
        ]
        assert "echo scope" not in remaining_commands, (
            "package-owned cursor entry must be stripped from the native merged config"
        )
        assert "echo user-authored" in remaining_commands, (
            "user-authored cursor entry must survive untouched"
        )
        assert (claude_dir / "apm-hooks.json").exists(), (
            "retained claude target's ownership sidecar must not be touched"
        )
        claude_sidecar = json.loads((claude_dir / "apm-hooks.json").read_text(encoding="utf-8"))
        assert claude_sidecar["PreToolUse"][0]["_apm_source"] == "scope-kit", (
            "retained claude target's ownership record must be byte-for-byte preserved"
        )


class TestReconcileDroppedTargetsSidecarOnlyOrphan:
    def test_sidecar_only_orphan_is_removed(self, tmp_path: Path) -> None:
        """Native file absent (manually deleted, or never re-created) but the
        ownership sidecar remains -- the exact gap _clean_apm_entries_from_json
        cannot see (its own first line returns before ever inspecting a
        sidecar when the native path does not exist)."""
        sidecar = tmp_path / ".codex" / "apm-hooks.json"
        _apm_creates_json(sidecar, {"PreToolUse": [{"_apm_source": "pkg"}]})

        stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["codex"])

        assert stats == {"files_removed": 1, "errors": 0, "changed_paths": [sidecar.as_posix()]}
        assert not sidecar.exists()

    def test_malformed_sidecar_only_orphan_fails_closed(self, tmp_path: Path, caplog) -> None:
        sidecar = tmp_path / ".codex" / "apm-hooks.json"
        _apm_writes_text(sidecar, "{not valid json")
        before = sidecar.read_text(encoding="utf-8")

        with caplog.at_level("DEBUG"):
            stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["codex"])

        assert stats == {"files_removed": 0, "errors": 1}
        assert sidecar.exists()
        assert sidecar.read_text(encoding="utf-8") == before, (
            "malformed sidecar left byte-identical"
        )
        assert any(
            "malformed" in record.message.lower() or "unreadable" in record.message.lower()
            for record in caplog.records
        )
        # I9: the console warning is the one line; the log never reaches lastResort.
        assert not [
            r for r in caplog.records if r.levelname == "WARNING" and "sidecar" in r.message
        ]


class TestReconcileDroppedTargetsMalformedNative:
    def test_malformed_native_json_fails_closed_with_warning(self, tmp_path: Path, caplog) -> None:
        codex_dir = tmp_path / ".codex"
        codex_dir.mkdir(parents=True)
        native = codex_dir / "hooks.json"
        native.write_text("{not valid json", encoding="utf-8")
        before = native.read_text(encoding="utf-8")
        sidecar = codex_dir / "apm-hooks.json"
        _apm_creates_json(sidecar, {"PreToolUse": [{"_apm_source": "pkg"}]})

        with caplog.at_level("DEBUG"):
            stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["codex"])

        assert stats["errors"] == 1
        assert native.read_text(encoding="utf-8") == before, "malformed native left byte-identical"
        assert any(
            "malformed" in record.message.lower() or "unreadable" in record.message.lower()
            for record in caplog.records
        )
        # I9: the user is told once (the parse refusal or the console warning); the log
        # record stays below WARNING so logging's lastResort never prints it a second time.
        assert not [r for r in caplog.records if r.levelname == "WARNING" and "codex" in r.message]

    def test_native_marker_stripped_when_present_without_sidecar(self, tmp_path: Path) -> None:
        """Defense-in-depth: if a native file ever carries an inline
        _apm_source marker with no sidecar present (hand-authored/legacy
        state -- no currently-registered target produces this via a real
        install, since every target defaults schema_strict=True), the
        shared _clean_apm_entries_from_json primitive still strips it."""
        native = tmp_path / ".codex" / "hooks.json"
        _apm_creates_json(
            native,
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "echo x"}],
                            "_apm_source": "pkg",
                        }
                    ]
                }
            },
        )

        stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["codex"])

        assert stats == {"files_removed": 1, "errors": 0, "changed_paths": [native.as_posix()]}
        assert not native.exists()


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("owner", ["user", "foreign"])
def test_a_g_dropped_config_behind_a_user_file_link_is_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owner: str
) -> None:
    """I7: at -g the retirement never writes through a config link, so the removed
    package's entry stays there; a user's link is named once with the entry-level step,
    and nothing is written. Another user's link is refused where it is written instead."""
    from apm_cli.integration._hook_dropped_targets import retire_removed_on_dropped_targets
    from apm_cli.integration.targets import KNOWN_TARGETS

    home = tmp_path / "home"
    claude = home / ".claude"
    claude.mkdir(parents=True)
    referent = home / "dotfiles" / "settings.json"
    referent.parent.mkdir()
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo b"}]}
    referent.write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8")
    (claude / "settings.json").symlink_to(referent)
    _write_json(claude / "apm-hooks.json", {"PreToolUse": [{**entry, "_apm_source": "acme/b"}]})
    monkeypatch.setenv("HOME", str(home))
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    if owner == "foreign":
        monkeypatch.setenv("APM_TEST_FOREIGN_OWNED", str(claude / "settings.json"))
    before = (referent.read_bytes(), os.readlink(claude / "settings.json"))
    codex = KNOWN_TARGETS["codex"].for_scope(user_scope=True)

    result = retire_removed_on_dropped_targets(
        {}, home, None, [codex], user_scope=True, markers=frozenset({"acme/b"})
    )

    named = [line for line in result.get("kept_notices", []) if ".claude/settings.json" in line]
    assert len(named) == (1 if owner == "user" else 0), result
    if named:
        assert "Remove the entries of acme/b in .claude/settings.json yourself" in named[0]
    assert (referent.read_bytes(), os.readlink(claude / "settings.json")) == before
