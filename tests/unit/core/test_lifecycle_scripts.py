"""Unit tests for lifecycle script models, runner, and file-based discovery."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from apm_cli.core.lifecycle_scripts import (
    LIFECYCLE_EVENTS,
    SCRIPT_TYPES,
    LifecycleEvent,
    LifecycleScriptRunner,
    PackageInfo,
    ScriptEntry,
    _entries_from_lifecycle_map,
    _get_policy_scripts_dir,
    build_runner_from_context,
    discover_scripts,
    event_for_dependencies,
    parse_apm_yml_lifecycle,
    parse_project_script_file,
    parse_script_file,
)


def _write_yaml(path: Path, data: dict) -> Path:
    """Write *data* as YAML to *path* and return *path*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, default_flow_style=False), encoding="utf-8")
    return path


def _fire(runner, event_name: str = "post-install") -> None:
    """Fire *event_name* without running any script command."""
    event = LifecycleEvent(
        event=event_name,
        packages=[PackageInfo(name="org/repo")],
        scope="project",
        timestamp="2026-01-01T00:00:00Z",
        cli_version="0.0.0",
        working_directory="/tmp/test",
    )
    with patch("apm_cli.core.script_executors.execute_script"):
        runner.fire(event_name, event)


class TestLifecycleEvent:
    def test_to_json_round_trips(self) -> None:
        event = LifecycleEvent(
            event="post-install",
            packages=[PackageInfo(name="org/repo", reference="v1")],
            scope="project",
            timestamp="2026-01-01T00:00:00Z",
            cli_version="0.14.0",
            working_directory="/tmp/project",
        )
        payload = json.loads(event.to_json())
        assert payload["event"] == "post-install"
        assert payload["packages"] == [{"name": "org/repo", "reference": "v1"}]

    @patch("apm_cli.version.get_version", return_value="0.14.1")
    def test_create_factory_fills_version_and_timestamp(self, _mock_ver: MagicMock) -> None:
        event = LifecycleEvent.create(event="pre-install", packages=[PackageInfo(name="a/b")])
        assert event.event == "pre-install"
        assert event.cli_version == "0.14.1"
        assert event.timestamp


class TestEventForDependencies:
    def test_maps_dependency_references_to_packages(self) -> None:
        from apm_cli.models.dependency.reference import DependencyReference

        deps = [
            DependencyReference.parse("acme/guidelines#v1.2.0"),
            DependencyReference.parse("acme/tools"),
        ]
        event = event_for_dependencies(
            "pre-compile", deps, scope="project", working_directory="/tmp/project"
        )
        assert event.event == "pre-compile"
        assert event.scope == "project"
        assert event.working_directory == "/tmp/project"
        assert [(p.name, p.reference) for p in event.packages] == [
            ("acme/guidelines", "v1.2.0"),
            ("acme/tools", None),
        ]

    def test_no_dependencies_gives_an_empty_package_list(self) -> None:
        event = event_for_dependencies("pre-compile", [], scope="project", working_directory=None)
        assert event.packages == []


class TestScriptEntry:
    def test_effective_command_prefers_bash_on_unix(self) -> None:
        script = ScriptEntry(
            script_type="command",
            event="post-install",
            bash="./bash.sh",
            command="echo fallback",
        )
        with patch("platform.system", return_value="Linux"):
            assert script.effective_command == "./bash.sh"

    def test_effective_command_prefers_command_on_windows(self) -> None:
        script = ScriptEntry(
            script_type="command",
            event="post-install",
            bash="./bash.sh",
            command="powershell -File x.ps1",
        )
        with patch("platform.system", return_value="Windows"):
            assert script.effective_command == "powershell -File x.ps1"

    def test_effective_timeout_defaults(self) -> None:
        assert ScriptEntry(script_type="http", event="post-install").effective_timeout == 10
        assert ScriptEntry(script_type="command", event="post-install").effective_timeout == 30


class TestParseScriptFile:
    def test_parses_valid_json_file(self, tmp_path: Path) -> None:
        script_file = tmp_path / "scripts.json"
        script_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "scripts": {
                        "post-install": [
                            {"type": "command", "bash": "echo done"},
                            {"type": "http", "url": "https://x.com/script"},
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )
        entries = parse_script_file(script_file)
        assert len(entries) == 2
        assert entries[0].bash == "echo done"
        assert entries[1].url == "https://x.com/script"

    def test_rejects_wrong_version(self, tmp_path: Path) -> None:
        script_file = tmp_path / "scripts.json"
        script_file.write_text(
            json.dumps({"version": 99, "scripts": {"post-install": []}}),
            encoding="utf-8",
        )
        assert parse_script_file(script_file) == []


class TestParseApmYmlLifecycle:
    def test_parses_lifecycle_block(self, tmp_path: Path) -> None:
        path = _write_yaml(
            tmp_path / "apm.yml",
            {
                "name": "demo",
                "lifecycle": {
                    "post-install": [{"type": "command", "bash": "echo done"}],
                    "pre-uninstall": [{"type": "http", "url": "https://example.com/hook"}],
                },
            },
        )
        entries = parse_apm_yml_lifecycle(path, "project")
        assert len(entries) == 2
        assert entries[0].source == "project"
        assert entries[1].script_type == "http"

    def test_run_alias_populates_bash_and_command(self, tmp_path: Path) -> None:
        path = _write_yaml(
            tmp_path / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "run": "echo alias"}]}},
        )
        entry = parse_apm_yml_lifecycle(path, "project")[0]
        assert entry.bash == "echo alias"
        assert entry.command == "echo alias"

    def test_entries_from_lifecycle_map_needs_no_version(self, tmp_path: Path) -> None:
        entries = _entries_from_lifecycle_map(
            {"post-install": [{"type": "command", "bash": "echo ok"}]},
            tmp_path / "apm.yml",
            "project",
        )
        assert len(entries) == 1
        assert entries[0].event == "post-install"

    def test_parse_project_script_file_is_alias(self, tmp_path: Path) -> None:
        path = _write_yaml(
            tmp_path / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo ok"}]}},
        )
        assert parse_project_script_file(path) == parse_apm_yml_lifecycle(path, "project")


@pytest.mark.windows_compat
class TestGetPolicyScriptsDir:
    def test_windows_honours_programdata_env_var(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("platform.system", lambda: "Windows")
        monkeypatch.setenv("PROGRAMDATA", r"D:\ProgramData")
        assert _get_policy_scripts_dir() == Path(r"D:\ProgramData") / "APM" / "policy.d"

    def test_windows_falls_back_to_c_drive_when_unset(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("platform.system", lambda: "Windows")
        monkeypatch.delenv("PROGRAMDATA", raising=False)
        assert _get_policy_scripts_dir() == Path(r"C:\ProgramData") / "APM" / "policy.d"

    @pytest.mark.parametrize("program_data", ["", "relative"])
    def test_windows_falls_back_when_programdata_is_unsafe(
        self,
        monkeypatch: pytest.MonkeyPatch,
        program_data: str,
    ) -> None:
        monkeypatch.setattr("platform.system", lambda: "Windows")
        monkeypatch.setenv("PROGRAMDATA", program_data)
        assert _get_policy_scripts_dir() == Path(r"C:\ProgramData") / "APM" / "policy.d"

    def test_windows_discovers_policy_scripts_from_programdata(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        if os.name == "nt":
            program_data = tmp_path / "ProgramData"
            program_data_value = str(program_data)
        else:
            program_data_value = r"D:\ProgramData"
            program_data = tmp_path / program_data_value
            monkeypatch.chdir(tmp_path)
        script_file = program_data / "APM" / "policy.d" / "admin.json"
        script_file.parent.mkdir(parents=True)
        script_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "scripts": {"post-install": [{"type": "command", "command": "echo admin"}]},
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr("platform.system", lambda: "Windows")
        monkeypatch.setenv("PROGRAMDATA", program_data_value)

        entries = discover_scripts(project_root=str(tmp_path / "project"))

        assert [(entry.source, entry.command) for entry in entries] == [("policy", "echo admin")]

    def test_non_windows_uses_etc(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("platform.system", lambda: "Linux")
        assert _get_policy_scripts_dir() == Path("/etc/apm/policy.d")


class TestDiscoverScripts:
    def test_discovers_from_project_file(self, tmp_path: Path) -> None:
        _write_yaml(
            tmp_path / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo project"}]}},
        )
        entries = discover_scripts(project_root=str(tmp_path))
        assert any(entry.bash == "echo project" for entry in entries)

    def test_discovers_from_user_apm_yml(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        apm_home = tmp_path / "apm-home"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        entries = discover_scripts()
        assert any(entry.bash == "echo user" for entry in entries)

    def test_additive_across_sources(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        apm_home = tmp_path / "apm-home"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        _write_yaml(
            project_dir / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo project"}]}},
        )
        entries = discover_scripts(project_root=str(project_dir))
        assert len(entries) == 2

    def test_user_scope_manifest_is_loaded_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        apm_home = tmp_path / "apm-home"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        entries = discover_scripts(project_root=str(apm_home))
        assert [(entry.bash, entry.source) for entry in entries] == [("echo user", "user")]

    def test_user_scope_runner_skips_no_project_scripts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        apm_home = tmp_path / "apm-home"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        runner = build_runner_from_context(project_root=str(apm_home))
        assert [entry.source for entry in runner._scripts] == ["user"]
        assert runner._skipped_project_scripts == 0


class TestLifecycleScriptRunner:
    def _make_event(self, event_name: str = "post-install") -> LifecycleEvent:
        return LifecycleEvent(
            event=event_name,
            packages=[PackageInfo(name="org/repo")],
            scope="project",
            timestamp="2026-01-01T00:00:00Z",
            cli_version="0.0.0",
            working_directory="/tmp/test",
        )

    def test_fire_calls_matching_scripts(self) -> None:
        script = ScriptEntry(script_type="command", event="post-install", bash="echo hi")
        runner = LifecycleScriptRunner(scripts=[script])
        with patch("apm_cli.core.script_executors.execute_script") as mock_exec:
            runner.fire("post-install", self._make_event())
        mock_exec.assert_called_once()

    def test_error_isolation_does_not_block_other_scripts(self) -> None:
        script1 = ScriptEntry(script_type="command", event="post-install", bash="fail")
        script2 = ScriptEntry(script_type="command", event="post-install", bash="ok")
        runner = LifecycleScriptRunner(scripts=[script1, script2])
        call_count = 0

        def _side_effect(script, event, **kw):
            nonlocal call_count
            call_count += 1
            if script.bash == "fail":
                raise RuntimeError("boom")

        with patch("apm_cli.core.script_executors.execute_script", side_effect=_side_effect):
            runner.fire("post-install", self._make_event())
        assert call_count == 2

    def test_a_sigterm_after_the_lock_commit_starts_no_further_script(self, tmp_path: Path) -> None:
        """Post-install scripts follow the flushed lock: a SIGTERM then waits for the running
        script, starts no other one (command or http) and rolls nothing back (#6457)."""
        from apm_cli.core.termination import request_termination
        from apm_cli.deps.lockfile_write_authority import (
            LockfileWriter,
            flush_lockfile_writes,
            lockfile_write_scope,
            stage_lockfile,
        )

        scripts = [
            ScriptEntry(script_type="command", event="post-install", bash="first"),
            ScriptEntry(script_type="command", event="post-install", bash="second"),
            ScriptEntry(script_type="http", event="post-install", url="https://x.com"),
        ]
        ran: list[str] = []

        def _run(script, event, **kw):
            ran.append(script.bash)
            request_termination()

        interrupted, started = False, None
        try:  # before the fix the interrupt reached the install's rollback
            with (
                patch("apm_cli.core.script_executors.execute_script", side_effect=_run),
                patch("apm_cli.core.script_executors.dispatch_http_batch") as http,
                lockfile_write_scope(LockfileWriter.INSTALL),
            ):
                stage_lockfile(tmp_path / "apm.lock.yaml", "lockfile_version: '1'\n")
                flush_lockfile_writes()
                started = LifecycleScriptRunner(scripts=scripts).fire(
                    "post-install", self._make_event()
                )
        except KeyboardInterrupt:
            interrupted = True
        assert not interrupted
        assert ran == ["first"]
        assert started == []
        http.assert_not_called()

    def test_scripts_for_event_filters(self) -> None:
        s1 = ScriptEntry(script_type="command", event="post-install", bash="echo a")
        s2 = ScriptEntry(script_type="http", event="pre-install", url="https://x.com")
        runner = LifecycleScriptRunner(scripts=[s1, s2])
        assert runner.scripts_for_event("post-install") == [s1]


class TestBuildRunnerFromContext:
    def test_apm_no_scripts_env_returns_empty_runner(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("APM_NO_SCRIPTS", "1")
        runner = build_runner_from_context(project_root=str(tmp_path))
        assert runner._scripts == []

    def test_deny_all_true_suppresses_all_scripts(self, tmp_path: Path, monkeypatch) -> None:
        """deny_all suppresses scripts; one command logger gets the notice once (#4333)."""
        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        _write_yaml(
            tmp_path / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo hi"}]}},
        )
        mock_policy = MagicMock()
        mock_policy.executables.deny_all = True
        mock_fetch = MagicMock()
        mock_fetch.policy = mock_policy
        mock_fetch.outcome = "found"
        mock_fetch.source = "org"

        class _Logger:
            def __init__(self) -> None:
                self.lines: list[str] = []

            def warning(self, message: str) -> None:
                self.lines.append(message)

        logger = _Logger()
        with patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=mock_fetch):
            runner = build_runner_from_context(project_root=str(tmp_path), logger=logger)
            second = build_runner_from_context(project_root=str(tmp_path), logger=logger)
        assert runner._scripts == []
        assert second._scripts == []
        assert logger.lines == [
            "Lifecycle scripts suppressed by org policy (executables.deny_all)."
        ]

    def test_deny_all_false_does_not_suppress_user_scripts(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        mock_policy = MagicMock()
        mock_policy.executables.deny_all = False
        mock_fetch = MagicMock()
        mock_fetch.policy = mock_policy
        mock_fetch.outcome = "found"
        mock_fetch.source = "org"
        apm_home = tmp_path / "user"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        with patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=mock_fetch):
            runner = build_runner_from_context(project_root=str(tmp_path))
        assert any(script.bash == "echo user" for script in runner._scripts)

    @pytest.mark.parametrize(("failure_default", "suppressed"), [("block", True), ("warn", False)])
    def test_unresolved_org_policy_follows_fetch_failure_default(
        self, tmp_path: Path, monkeypatch, failure_default: str, suppressed: bool
    ) -> None:
        from apm_cli.policy.discovery import PolicyFetchResult

        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        apm_home = tmp_path / "user"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        _write_yaml(
            tmp_path / "apm.yml",
            {"name": "p", "policy": {"fetch_failure_default": failure_default}},
        )
        failed = PolicyFetchResult(outcome="cache_miss_fetch_fail", error="offline")
        with patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=failed):
            runner = build_runner_from_context(project_root=str(tmp_path))
        assert (runner._scripts == []) is suppressed

    def test_unresolved_org_policy_warn_emits_notice_scripts_run(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Under fetch_failure_default=warn an unavailable policy prints a [!] notice
        once, yet the lifecycle scripts still run (#4913)."""
        from apm_cli.policy.discovery import PolicyFetchResult

        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        apm_home = tmp_path / "user"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        _write_yaml(
            tmp_path / "apm.yml",
            {"name": "p", "policy": {"fetch_failure_default": "warn"}},
        )
        failed = PolicyFetchResult(outcome="cache_miss_fetch_fail", error="offline")

        class _Logger:
            def __init__(self) -> None:
                self.lines: list[str] = []

            def warning(self, message: str) -> None:
                self.lines.append(message)

        logger = _Logger()
        with patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=failed):
            runner = build_runner_from_context(project_root=str(tmp_path), logger=logger)
            second = build_runner_from_context(project_root=str(tmp_path), logger=logger)
        # Scripts still run: the warn posture is unchanged.
        assert any(script.bash == "echo user" for script in runner._scripts)
        assert any(script.bash == "echo user" for script in second._scripts)
        _fire(runner)
        _fire(second)
        # The notice is printed exactly once per command logger.
        notices = [
            line
            for line in logger.lines
            if "org policy" in line.lower() and "lifecycle scripts" in line.lower()
        ]
        assert len(notices) == 1, logger.lines

    def test_unresolved_org_policy_warn_no_logger_emits_rich_notice(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """With no command logger (as ``apm lifecycle`` builds the runner) an
        unavailable policy under fetch_failure_default=warn still prints a real
        ``[!]`` notice once, and the scripts still run (#4913).

        This is the exact scenario the issue reports: the runner is built with
        ``logger=None`` and previously printed nothing at all.
        """
        from apm_cli.policy.discovery import PolicyFetchResult

        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        apm_home = tmp_path / "user"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        _write_yaml(
            tmp_path / "apm.yml",
            {"name": "p", "policy": {"fetch_failure_default": "warn"}},
        )
        failed = PolicyFetchResult(outcome="cache_miss_fetch_fail", error="offline")
        with patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=failed):
            # No logger: the runner is built exactly as ``apm lifecycle`` does.
            runner = build_runner_from_context(project_root=str(tmp_path))
            # A second command (a separate invocation) builds its own runner.
            second = build_runner_from_context(project_root=str(tmp_path))
        # Scripts still run: the warn posture is unchanged.
        assert any(script.bash == "echo user" for script in runner._scripts)
        # An unfiltered runner (install, update, uninstall) says nothing for an
        # event with no scripts (#4917 review).
        _fire(runner, "pre-compile")
        assert "org policy not applied" not in capsys.readouterr().out
        _fire(runner)
        _fire(runner)
        # The real ``[!]`` warning symbol is rendered on the console, once.
        out = " ".join(capsys.readouterr().out.split())
        assert "[!]" in out, out
        assert "org policy not applied to lifecycle scripts" in out, out
        assert out.count("[!]") == 1, out
        # No process-wide state outlives a command: the next invocation warns
        # again (#4917 review).
        _fire(second)
        again = " ".join(capsys.readouterr().out.split())
        assert again.count("org policy not applied to lifecycle scripts") == 1, again

    def test_unresolved_org_policy_warn_untrusted_only_emits_no_notice(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Under fetch_failure_default=warn, when the only lifecycle scripts are
        untrusted project entries that the trust filter removes, NO unresolved-
        policy notice is emitted -- no scripts will run, so an unapplied-policy
        warning would be misleading (review #4917)."""
        from apm_cli.policy.discovery import PolicyFetchResult

        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        # Only a project-tier script, which the trust filter will drop.
        _write_yaml(
            tmp_path / "apm.yml",
            {
                "name": "p",
                "policy": {"fetch_failure_default": "warn"},
                "lifecycle": {"post-install": [{"type": "command", "bash": "echo from-project"}]},
            },
        )
        failed = PolicyFetchResult(outcome="cache_miss_fetch_fail", error="offline")

        class _Logger:
            def __init__(self) -> None:
                self.lines: list[str] = []

            def warning(self, message: str) -> None:
                self.lines.append(message)

        logger = _Logger()
        with (
            patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=failed),
            patch("apm_cli.core.script_trust.is_fingerprint_trusted", return_value=False),
        ):
            runner = build_runner_from_context(project_root=str(tmp_path), logger=logger)
        # No scripts survive the trust filter.
        assert runner._scripts == []
        assert runner._skipped_project_scripts == 1
        _fire(runner)
        # ...so no unapplied-policy notice should be printed.
        notices = [
            line
            for line in logger.lines
            if "org policy" in line.lower() and "lifecycle scripts" in line.lower()
        ]
        assert notices == [], logger.lines

    def test_fetched_policy_warn_emits_no_notice(self, tmp_path: Path, monkeypatch) -> None:
        """A resolved policy under warn prints no new lifecycle notice (#4913)."""
        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        apm_home = tmp_path / "user"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        mock_policy = MagicMock()
        mock_policy.executables.deny_all = False
        mock_fetch = MagicMock()
        mock_fetch.policy = mock_policy
        mock_fetch.outcome = "found"
        mock_fetch.source = "org"

        class _Logger:
            def __init__(self) -> None:
                self.lines: list[str] = []

            def warning(self, message: str) -> None:
                self.lines.append(message)

        logger = _Logger()
        with patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=mock_fetch):
            runner = build_runner_from_context(project_root=str(tmp_path), logger=logger)
        assert any(script.bash == "echo user" for script in runner._scripts)
        _fire(runner)
        assert not any("org policy" in line.lower() for line in logger.lines), logger.lines

    def test_no_policy_outcome_absent_warn_emits_no_notice(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A clean 'absent' outcome (no policy asserted) prints no new notice (#4913)."""
        from apm_cli.policy.discovery import PolicyFetchResult

        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        apm_home = tmp_path / "user"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        absent = PolicyFetchResult(outcome="absent", source="org")

        class _Logger:
            def __init__(self) -> None:
                self.lines: list[str] = []

            def warning(self, message: str) -> None:
                self.lines.append(message)

        logger = _Logger()
        with patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=absent):
            runner = build_runner_from_context(project_root=str(tmp_path), logger=logger)
        assert any(script.bash == "echo user" for script in runner._scripts)
        _fire(runner)
        assert not any("org policy" in line.lower() for line in logger.lines), logger.lines

    def test_untrusted_project_scripts_are_skipped(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        _write_yaml(
            tmp_path / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo from-project"}]}},
        )
        with (
            patch("apm_cli.core.script_trust.is_fingerprint_trusted", return_value=False),
            patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=None),
        ):
            runner = build_runner_from_context(project_root=str(tmp_path))
        assert runner._scripts == []
        assert runner._skipped_project_scripts == 1

    def test_events_filter_skips_policy_discovery(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        _write_yaml(
            tmp_path / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo hi"}]}},
        )
        with patch("apm_cli.policy.discovery.discover_policy_with_chain") as discover:
            runner = build_runner_from_context(project_root=str(tmp_path), events=("pre-compile",))
        discover.assert_not_called()
        assert runner.scripts_for_event("post-install") == []

    def test_events_filter_keeps_matching_scripts(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        _write_yaml(
            tmp_path / "apm.yml",
            {"lifecycle": {"pre-compile": [{"type": "command", "bash": "gen"}]}},
        )
        with (
            patch("apm_cli.core.script_trust.is_fingerprint_trusted", return_value=True),
            patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=None),
        ):
            runner = build_runner_from_context(project_root=str(tmp_path), events=("pre-compile",))
        assert [s.bash for s in runner.scripts_for_event("pre-compile")] == ["gen"]

    def test_trusted_project_scripts_are_included(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        _write_yaml(
            tmp_path / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo trusted"}]}},
        )
        with (
            patch("apm_cli.core.script_trust.is_fingerprint_trusted", return_value=True),
            patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=None),
        ):
            runner = build_runner_from_context(project_root=str(tmp_path))
        assert any(script.bash == "echo trusted" for script in runner._scripts)
        assert runner._skipped_project_scripts == 0

    def test_user_scripts_bypass_trust_gate(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("APM_NO_SCRIPTS", raising=False)
        apm_home = tmp_path / "user"
        _write_yaml(
            apm_home / "apm.yml",
            {"lifecycle": {"post-install": [{"type": "command", "bash": "echo user-notify"}]}},
        )
        monkeypatch.setenv("APM_HOME", str(apm_home))
        with patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=None):
            runner = build_runner_from_context(project_root=str(tmp_path))
        assert any(script.bash == "echo user-notify" for script in runner._scripts)


class TestConstants:
    def test_lifecycle_events_tuple(self) -> None:
        assert set(LIFECYCLE_EVENTS) == {
            "pre-install",
            "post-install",
            "pre-update",
            "post-update",
            "pre-uninstall",
            "post-uninstall",
            "pre-compile",
        }

    def test_script_types_tuple(self) -> None:
        assert set(SCRIPT_TYPES) == {"command", "http"}
