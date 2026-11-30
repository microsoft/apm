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
    ],
    ids=[
        "mcp-config-written",
        "settings-created",
        "skill-deployed",
        "harness-dir-created",
        "apm-config-written",
        "global-install-leaked",
        "deployed-file-rewritten-in-place",
    ],
)
def test_a_leaking_test_fails_the_session_and_names_the_file(
    pytester, tmp_path, body, named
) -> None:
    home = _fake_home(tmp_path)

    result = _run_inner(pytester, home, body)

    assert result.ret == 1, _output(result)
    assert "1 passed" in _output(result), _output(result)  # the session, not the test, fails
    assert named in _output(result), _output(result)
    assert _SECRET not in _output(result), "the guard printed file contents"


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

    assert result.ret == 0, _output(result)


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

        assert result.ret == 0, _output(result)
        assert changes(before, take_snapshot(home, (".copilot", ".claude"))) == []
    finally:
        for path in reversed(paths):
            path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IWUSR)
