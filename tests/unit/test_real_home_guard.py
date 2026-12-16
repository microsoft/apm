"""The session guard fails a run that changed the real home's harness directories (#5594).

Each case runs an inner pytest session in-process with the guard pointed at a fake home,
so the real home of the machine running this suite is never touched.
"""

from __future__ import annotations

import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

from tests.utils.real_home_guard import RealHomeGuard, changes, take_snapshot

pytest_plugins = ["pytester"]

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-filesystem.open_world_observation", "P-INV-I5"),
]

_SECRET = "SECRET-TOKEN-5594"


@pytest.fixture(autouse=True)
def _guard_armed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller's local opt-out must not disarm the inner sessions' guard."""
    monkeypatch.delenv("APM_REAL_HOME_GUARD", raising=False)


def _fake_home(tmp_path: Path) -> Path:
    home = tmp_path / "real-home"
    (home / ".copilot").mkdir(parents=True)
    (home / ".copilot" / "mcp-config.json").write_text(
        f'{{"mcpServers": {{"mine": {{"url": "https://x.example/{_SECRET}"}}}}}}\n',
        encoding="ascii",
    )
    (home / ".claude" / "skills" / "mine").mkdir(parents=True)
    (home / ".claude" / "skills" / "mine" / "SKILL.md").write_text("mine-v1\n", encoding="ascii")
    (home / ".apm" / "apm_modules").mkdir(parents=True)
    (home / ".apm" / "config.json").write_text('{"auto_integrate": true}\n', encoding="ascii")
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".config" / "opencode" / "opencode.json").write_text('{"mcp": {}}\n', encoding="ascii")
    (home / ".kiro" / "settings").mkdir(parents=True)
    (home / ".kiro" / "settings" / "mcp.json").write_text('{"mcpServers": {}}\n', encoding="ascii")
    (home / ".claude.json").write_text('{"mcpServers": {}, "numStartups": 1}\n', encoding="ascii")
    return home


def _run_inner(pytester: pytest.Pytester, home: Path, body: str) -> pytest.RunResult:
    """Run *body* as a test session in-process, with the guard watching *home*."""
    pytester.makeini("[pytest]")
    pytester.makepyfile(
        test_inner=f"from pathlib import Path\n\nHOME = Path({str(home)!r})\n\n\n"
        + textwrap.dedent(body)
    )
    return pytester.runpytest_inprocess(
        "-q", "-o", "addopts=", "-p", "no:cacheprovider", plugins=[RealHomeGuard(home)]
    )


def _output(result: pytest.RunResult) -> str:
    return result.stdout.str() + result.stderr.str()


@pytest.mark.parametrize(
    ("body", "named"),
    [
        (
            """
            def test_leaks():
                (HOME / ".copilot" / "mcp-config.json").write_text("{}", encoding="ascii")
            """,
            "~/.copilot/mcp-config.json (changed)",
        ),
        (
            """
            def test_leaks():
                (HOME / ".claude" / "settings.json").write_text("{}", encoding="ascii")
            """,
            "~/.claude/settings.json (created)",
        ),
        (
            """
            def test_leaks():
                (HOME / ".claude" / "skills" / "leaked").mkdir()
            """,
            "~/.claude/skills/leaked (created)",
        ),
        (
            """
            def test_leaks():
                (HOME / ".cursor").mkdir()
            """,
            "~/.cursor (created)",
        ),
        (
            """
            def test_leaks():
                (HOME / ".apm" / "config.json").write_text("{}", encoding="ascii")
            """,
            "~/.apm/config.json (changed)",
        ),
        (
            """
            def test_leaks():
                (HOME / ".apm" / "apm_modules" / "_local" / "leaked").mkdir(parents=True)
            """,
            "~/.apm/apm_modules/_local (created)",
        ),
        (
            """
            def test_leaks():
                skill = HOME / ".claude" / "skills" / "mine" / "SKILL.md"
                skill.write_text("mine-v2\\n", encoding="ascii")  # same size, in place
            """,
            "~/.claude/skills/mine/SKILL.md (changed)",
        ),
        (
            """
            def test_leaks():
                path = HOME / ".config" / "opencode" / "opencode.json"
                path.write_text('{"mcp": {"x": {}}}', encoding="ascii")
            """,
            "~/.config/opencode/opencode.json (changed)",
        ),
        (
            """
            def test_leaks():
                path = HOME / ".kiro" / "settings" / "mcp.json"
                path.write_text('{"mcpServers": {"x": {}}}', encoding="ascii")
            """,
            "~/.kiro/settings/mcp.json (changed)",
        ),
        (
            """
            def test_leaks():
                path = HOME / ".claude.json"
                path.write_text('{"mcpServers": {"x": {}}, "numStartups": 1}', encoding="ascii")
            """,
            "~/.claude.json (changed)",
        ),
    ],
    ids=[
        "mcp-config-written",
        "settings-created",
        "skill-deployed",
        "harness-dir-created",
        "apm-config-written",
        "global-install-leaked",
        "deployed-file-rewritten-in-place",
        "opencode-mcp-written",
        "kiro-mcp-written",
        "claude-json-mcp-servers-written",
    ],
)
def test_a_leaking_test_fails_the_session_and_names_the_file(
    pytester, tmp_path, body, named
) -> None:
    home = _fake_home(tmp_path)

    result = _run_inner(pytester, home, body)

    result.assert_outcomes(passed=1)  # the inner test passes; the session fails
    assert result.ret == 1, _output(result)
    result.stdout.fnmatch_lines([f"*{named}*"])
    assert _SECRET not in result.stdout.str() + result.stderr.str(), "contents printed"


def test_reading_the_real_config_does_not_trip_the_guard(pytester, tmp_path) -> None:
    home = _fake_home(tmp_path)

    result = _run_inner(
        pytester,
        home,
        """
        def test_reads():
            assert (HOME / ".copilot" / "mcp-config.json").read_text(encoding="ascii")
        """,
    )

    result.assert_outcomes(passed=1)
    assert result.ret == 0, _output(result)
    assert "changed the real home" not in result.stdout.str()


_LEAK = """
def test_leaks():
    (HOME / ".copilot" / "mcp-config.json").write_text("{}", encoding="ascii")
"""


def _local_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """No CI marker at all: neither in the environment nor captured at import."""
    from tests.utils import real_home_guard

    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(real_home_guard, "_CI_AT_IMPORT", "")


def test_the_local_opt_out_turns_the_guard_off(pytester, tmp_path, monkeypatch) -> None:
    home = _fake_home(tmp_path)
    _local_run(monkeypatch)
    monkeypatch.setenv("APM_REAL_HOME_GUARD", "0")

    result = _run_inner(pytester, home, _LEAK)

    result.assert_outcomes(passed=1)
    assert result.ret == 0, _output(result)
    result.stdout.fnmatch_lines(["*real-home guard disabled by APM_REAL_HOME_GUARD=0*"])


@pytest.mark.parametrize(
    ("variable", "value"), [("GITHUB_ACTIONS", "true"), ("CI", "true"), ("CI", "1")]
)
def test_ci_ignores_the_opt_out(pytester, tmp_path, monkeypatch, variable, value) -> None:
    home = _fake_home(tmp_path)
    _local_run(monkeypatch)
    monkeypatch.setenv("APM_REAL_HOME_GUARD", "0")
    monkeypatch.setenv(variable, value)

    result = _run_inner(pytester, home, _LEAK)

    result.assert_outcomes(passed=1)
    assert result.ret == 1, _output(result)
    result.stdout.fnmatch_lines(["*~/.copilot/mcp-config.json (changed)*"])


@pytest.mark.parametrize("key", ["numStartups", "projects"])
def test_claude_rewriting_its_own_state_does_not_trip_the_guard(pytester, tmp_path, key) -> None:
    """~/.claude.json is Claude Code's live state: only its mcpServers section is watched."""
    home = _fake_home(tmp_path)

    result = _run_inner(
        pytester,
        home,
        f"""
        def test_claude_state():
            path = HOME / ".claude.json"
            path.write_text('{{"mcpServers": {{}}, "{key}": 2}}', encoding="ascii")
        """,
    )

    result.assert_outcomes(passed=1)
    assert result.ret == 0, _output(result)
    assert "changed the real home" not in result.stdout.str()


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="POSIX mode bits do not bind root, and Windows has no read-only directories",
)
def test_the_guard_never_writes_a_read_only_home(pytester, tmp_path) -> None:
    home = _fake_home(tmp_path)
    paths = sorted([home, *home.rglob("*")], reverse=True)
    for path in paths:
        path.chmod(stat.S_IMODE(path.stat().st_mode) & ~0o222)
    before = take_snapshot(home, (".copilot", ".claude"))
    try:
        result = _run_inner(pytester, home, "def test_nothing():\n    pass\n")

        result.assert_outcomes(passed=1)
        assert result.ret == 0, _output(result)
        assert "changed the real home" not in result.stdout.str()
        assert changes(before, take_snapshot(home, (".copilot", ".claude"))) == []
    finally:
        for path in reversed(paths):
            path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IWUSR)


_POSIX_LINKS = pytest.mark.skipif(sys.platform == "win32", reason="needs unprivileged symlinks")


def _dotfiles_home(tmp_path: Path) -> Path:
    """A home whose ~/.claude/skills is a link into a dotfiles checkout outside it."""
    home = _fake_home(tmp_path)
    dotfiles = tmp_path / "dotfiles"
    (dotfiles / "skills" / "mine").mkdir(parents=True)
    (dotfiles / "skills" / "mine" / "SKILL.md").write_text("mine-v1\n", encoding="ascii")
    (dotfiles / "agent.md").write_text("agent-v1\n", encoding="ascii")
    skills = home / ".claude" / "skills"
    (skills / "mine" / "SKILL.md").unlink()
    (skills / "mine").rmdir()
    skills.rmdir()
    skills.symlink_to(dotfiles / "skills", target_is_directory=True)
    (home / ".claude" / "agents").mkdir()
    (home / ".claude" / "agents" / "mine.md").symlink_to(dotfiles / "agent.md")
    return home


@_POSIX_LINKS
@pytest.mark.parametrize(
    ("body", "named"),
    [
        (
            """
            def test_leaks():
                (HOME / ".claude" / "skills" / "leaked").mkdir()
            """,
            "~/.claude/skills/leaked (created)",
        ),
        (
            """
            def test_leaks():
                skill = HOME / ".claude" / "skills" / "mine" / "SKILL.md"
                skill.write_text("mine-v2\\n", encoding="ascii")
            """,
            "~/.claude/skills/mine/SKILL.md (changed)",
        ),
        (
            """
            def test_leaks():
                agent = HOME / ".claude" / "agents" / "mine.md"
                agent.write_text("agent-v2-longer\\n", encoding="ascii")
            """,
            "~/.claude/agents/mine.md (changed)",
        ),
    ],
    ids=["linked-deploy-dir-created", "linked-deploy-dir-rewritten", "linked-file-rewritten"],
)
def test_a_write_through_a_linked_deploy_path_fails_the_session(
    pytester, tmp_path, body, named
) -> None:
    """A dotfiles-managed deploy dir or entry is watched at its resolved real path."""
    home = _dotfiles_home(tmp_path)

    result = _run_inner(pytester, home, body)

    result.assert_outcomes(passed=1)
    assert result.ret == 1, _output(result)
    assert named in result.stdout.str(), _output(result)


def test_a_linked_deploy_dir_left_alone_does_not_trip_the_guard(pytester, tmp_path) -> None:
    if sys.platform == "win32":
        pytest.skip("needs unprivileged symlinks")
    home = _dotfiles_home(tmp_path)

    result = _run_inner(pytester, home, "def test_nothing():\n    pass\n")

    result.assert_outcomes(passed=1)
    assert result.ret == 0, _output(result)
    assert "changed the real home" not in result.stdout.str()


@pytest.mark.parametrize(
    "case",
    [
        "outside-home",
        "inside-the-real-home",
        pytest.param(
            "relative-xdg-data-home",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="JetBrains reads no XDG_DATA_HOME on Windows (LOCALAPPDATA only)",
            ),
        ),
    ],
)
def test_an_adapter_config_outside_home_is_watched(pytester, tmp_path, monkeypatch, case) -> None:
    """$XDG_CONFIG_HOME (%LOCALAPPDATA% on Windows) stays real wherever HOME points.

    A root inside the real home is still outside the scratch HOME discovery uses,
    so it is watched by its absolute path. A relative ``XDG_DATA_HOME`` breaks
    only JetBrains' legacy lookup; the current config path stays watched.
    """
    home = _fake_home(tmp_path)
    root = home / "custom-config" if case == "inside-the-real-home" else tmp_path / "outside"
    monkeypatch.setenv("LOCALAPPDATA" if sys.platform == "win32" else "XDG_CONFIG_HOME", str(root))
    if case == "relative-xdg-data-home":
        monkeypatch.setenv("XDG_DATA_HOME", "relative/data")
    config = root / "github-copilot" / "intellij" / "mcp.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"servers": {}}\n', encoding="ascii")

    result = _run_inner(
        pytester,
        home,
        f"""
        def test_leaks():
            Path({str(config)!r}).write_text('{{"servers": {{"x": {{}}}}}}', encoding="ascii")
        """,
    )

    result.assert_outcomes(passed=1)
    assert result.ret == 1, _output(result)
    assert f"{config} (changed)" in result.stdout.str(), _output(result)


@pytest.mark.parametrize(
    ("deploy_dir", "body", "named"),
    [
        (
            ".kiro/steering",
            """
            def test_leaks():
                (HOME / ".kiro" / "steering" / "leaked.md").write_text("x", encoding="ascii")
            """,
            "~/.kiro/steering/leaked.md (created)",
        ),
        (
            ".codeium/windsurf/workflows",
            """
            def test_leaks():
                flow = HOME / ".codeium" / "windsurf" / "workflows" / "mine.md"
                flow.write_text("mine-v2-longer\\n", encoding="ascii")
            """,
            "~/.codeium/windsurf/workflows/mine.md (changed)",
        ),
    ],
    ids=["kiro-steering-created", "windsurf-workflow-rewritten"],
)
def test_a_target_deploy_dir_from_known_targets_is_watched(
    pytester, tmp_path, deploy_dir, body, named
) -> None:
    """Deploy dirs come from every target's primitive subdirs, not a hand list."""
    home = _fake_home(tmp_path)
    (home / deploy_dir).mkdir(parents=True)
    (home / deploy_dir / "mine.md").write_text("mine-v1\n", encoding="ascii")

    result = _run_inner(pytester, home, body)

    result.assert_outcomes(passed=1)
    assert result.ret == 1, _output(result)
    assert named in result.stdout.str(), _output(result)


def test_a_bad_registry_url_does_not_drop_adapter_configs(pytester, tmp_path, monkeypatch) -> None:
    """MCP_REGISTRY_URL=not-a-url must not stop the guard watching ~/.kiro/settings/mcp.json."""
    home = _fake_home(tmp_path)
    monkeypatch.setenv("MCP_REGISTRY_URL", "not-a-url")

    result = _run_inner(
        pytester,
        home,
        """
        def test_leaks():
            path = HOME / ".kiro" / "settings" / "mcp.json"
            path.write_text('{"mcpServers": {"x": {}}}', encoding="ascii")
        """,
    )

    result.assert_outcomes(passed=1)
    assert result.ret == 1, _output(result)
    assert "~/.kiro/settings/mcp.json (changed)" in result.stdout.str(), _output(result)


@pytest.mark.skipif(sys.platform == "win32", reason="JetBrains has no legacy path on Windows")
def test_the_jetbrains_legacy_config_is_watched(pytester, tmp_path, monkeypatch) -> None:
    """Migration still rewrites the legacy JetBrains mcp.json, so it is watched too."""
    home = _fake_home(tmp_path)
    if sys.platform == "darwin":
        legacy = home / "Library" / "Application Support"
        shown = "~/Library/Application Support/github-copilot/intellij/mcp.json"
    else:
        legacy = tmp_path / "outside-home-data"
        monkeypatch.setenv("XDG_DATA_HOME", str(legacy))
        shown = str(legacy / "github-copilot" / "intellij" / "mcp.json")
    config = legacy / "github-copilot" / "intellij" / "mcp.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"servers": {}}\n', encoding="ascii")

    result = _run_inner(
        pytester,
        home,
        f"""
        def test_leaks():
            Path({str(config)!r}).write_text('{{"servers": {{"x": {{}}}}}}', encoding="ascii")
        """,
    )

    result.assert_outcomes(passed=1)
    assert result.ret == 1, _output(result)
    assert f"{shown} (changed)" in result.stdout.str(), _output(result)


@pytest.mark.skipif(sys.platform == "win32", reason="needs mkfifo")
def test_a_fifo_at_a_watched_config_never_blocks_the_guard(tmp_path) -> None:
    """A FIFO at ~/.claude.json is recorded as unreadable, never opened blocking."""
    import threading

    home = _fake_home(tmp_path)
    fifo = home / ".claude.json"
    fifo.unlink()
    os.mkfifo(fifo)
    taken: list = []
    worker = threading.Thread(
        target=lambda: taken.append(take_snapshot(home, (".claude",), (".claude.json",))),
        daemon=True,
    )
    worker.start()
    worker.join(10)
    if worker.is_alive():  # release a blocked reader so the suite can go on
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        worker.join(10)
        pytest.fail("the guard blocked opening a FIFO at ~/.claude.json")
    assert taken[0][".claude.json"][0] == "unreadable", taken[0][".claude.json"]
    assert stat.S_ISFIFO(fifo.lstat().st_mode), "the guard must leave the FIFO as it was"


@_POSIX_LINKS
@pytest.mark.parametrize("kind", ["regular-file", "link-to-file"])
def test_a_write_through_a_file_at_a_deploy_dir_name_fails_the_session(
    pytester, tmp_path, kind
) -> None:
    """~/.claude/rules as a regular file, or a link to one, is recorded and watched."""
    home = _fake_home(tmp_path)
    rules = home / ".claude" / "rules"
    if kind == "regular-file":
        rules.write_text("rules-v1\n", encoding="ascii")
    else:
        target = tmp_path / "dotfiles-rules.md"
        target.write_text("rules-v1\n", encoding="ascii")
        rules.symlink_to(target)

    result = _run_inner(
        pytester,
        home,
        """
        def test_leaks():
            (HOME / ".claude" / "rules").write_text("rules-v2-longer\\n", encoding="ascii")
        """,
    )

    result.assert_outcomes(passed=1)
    assert result.ret == 1, _output(result)
    assert "~/.claude/rules (changed)" in result.stdout.str(), _output(result)


_WRITE_AT_IMPORT = """
(HOME / ".copilot" / "mcp-config.json").write_text("{}", encoding="ascii")


def test_nothing():
    pass
"""


@pytest.mark.parametrize("collect_only", [True, False], ids=["collect-only", "run"])
def test_a_collect_only_session_never_blames_itself(pytester, tmp_path, collect_only) -> None:
    """S11: a nested --collect-only session (the Windows gate's marker collection)
    runs no test, so a home change seen meanwhile is never its failure; a session
    that runs the tests still fails on the same change."""
    home = _fake_home(tmp_path)
    pytester.makeini("[pytest]")
    pytester.makepyfile(
        test_inner=f"from pathlib import Path\n\nHOME = Path({str(home)!r})\n"
        + textwrap.dedent(_WRITE_AT_IMPORT)
    )
    args = ["-q", "-o", "addopts=", "-p", "no:cacheprovider"]
    if collect_only:
        args.append("--collect-only")
    result = pytester.runpytest_inprocess(*args, plugins=[RealHomeGuard(home)])

    out = result.stdout.str()
    # The import-time write really landed in the watched home, in both sessions.
    assert (home / ".copilot" / "mcp-config.json").read_text(encoding="ascii") == "{}"
    if collect_only:
        assert result.ret == 0, _output(result)
        assert "test_nothing" in out, _output(result)
        assert "changed the real home" not in out, _output(result)
    else:
        assert result.ret == 1, _output(result)
        assert "~/.copilot/mcp-config.json (" in out, _output(result)


def test_each_test_gets_its_own_windows_app_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression pair (#6766): test A writes JetBrains config under %LOCALAPPDATA%;
    test B, next on the same worker, sees a fresh empty %LOCALAPPDATA% and %APPDATA%.

    Drives the conftest's per-test context as two consecutive tests would, with
    Windows forced, so it holds on every platform.
    """
    from tests.conftest import _SESSION_APP_DATA, windows_app_data

    for name, value in _SESSION_APP_DATA.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    with windows_app_data(tmp_path / "test-a", windows=True):
        first = Path(os.environ["LOCALAPPDATA"])
        config = first / "github-copilot" / "intellij" / "mcp.json"
        config.parent.mkdir(parents=True)
        config.write_text("{}", encoding="utf-8")
    between = {name: os.environ.get(name) for name in _SESSION_APP_DATA}
    with windows_app_data(tmp_path / "test-b", windows=True):
        second = {name: Path(os.environ[name]) for name in _SESSION_APP_DATA}

    assert between == _SESSION_APP_DATA
    assert second["LOCALAPPDATA"] != first
    assert not second["LOCALAPPDATA"].exists() and not second["APPDATA"].exists()
    assert config.read_text(encoding="utf-8") == "{}"  # A's write stayed in A's root


def test_a_test_that_moved_app_data_keeps_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: an explicit pin (a cell's own LOCALAPPDATA) is left alone."""
    from tests.conftest import windows_app_data

    pinned = str(tmp_path / "pinned")
    monkeypatch.setenv("LOCALAPPDATA", pinned)

    with windows_app_data(tmp_path / "root", windows=True):
        inside = os.environ["LOCALAPPDATA"]
        config = Path(inside) / "github-copilot" / "intellij" / "mcp.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"servers": {}}', encoding="utf-8")

    assert inside == pinned
    assert os.environ["LOCALAPPDATA"] == pinned
    written = tmp_path / "pinned" / "github-copilot" / "intellij" / "mcp.json"
    assert written.read_bytes() == b'{"servers": {}}'
    assert not (tmp_path / "root").exists()
