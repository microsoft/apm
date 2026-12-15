"""Claude Code's managed marketplace allowlist, read only (#6411).

Fixture managed-settings directories live under tmp_path; the real system
directory is never read or written.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from apm_cli.native_plugins import claude_managed_policy as policy
from apm_cli.native_plugins.claude_managed_policy import (
    admits_directory,
    marketplace_policy_warnings,
    read_marketplace_policy,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-claude-native-plugin-registration"),
    pytest.mark.promise("P-INV-I7"),
]

_GIT_ONLY = {"strictKnownMarketplaces": [{"source": "git", "url": "https://git.example/m.git"}]}


def _managed(tmp_path: Path, payload: object | None = None, **drop_ins: object) -> Path:
    directory = tmp_path / "managed"
    directory.mkdir(parents=True)
    if payload is not None:
        (directory / "managed-settings.json").write_text(json.dumps(payload), encoding="utf-8")
    if drop_ins:
        (directory / "managed-settings.d").mkdir()
        for name, value in drop_ins.items():
            (directory / "managed-settings.d" / name).write_text(json.dumps(value), "utf-8")
    return directory


def _snapshot(directory: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(path): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _project_dir(tmp_path: Path) -> Path:
    return tmp_path / "proj" / ".agents" / "plugins"


def test_project_scope_warns_and_suggests_no_allowlist_entry(tmp_path: Path) -> None:
    managed = _managed(tmp_path, _GIT_ONLY)
    before = _snapshot(managed)
    marketplace = _project_dir(tmp_path)

    lines = marketplace_policy_warnings(
        marketplace, ["rh-b", "rh-a"], user_scope=False, directory=managed
    )

    assert len(lines) == 1
    line = lines[0]
    assert line.startswith("Claude Code will not load rh-a, rh-b: its managed settings (")
    assert str(managed / "managed-settings.json") in line
    assert "APM suggests no allowlist entry" in line
    assert "would load every such repository's plugins" in line
    assert "pathPattern" not in line
    assert "your organization must add" not in line
    trusted = json.dumps({"source": "directory", "path": str(marketplace)})
    assert f"at their own risk ({trusted}), never the relative ./.agents/plugins" in line
    assert line.isascii()
    assert _snapshot(managed) == before  # read only


def test_user_scope_names_the_exact_absolute_directory_entry(tmp_path: Path) -> None:
    managed = _managed(tmp_path, _GIT_ONLY)
    marketplace = tmp_path / "home" / ".agents" / "plugins"
    lines = marketplace_policy_warnings(marketplace, ["p"], user_scope=True, directory=managed)
    entry = json.dumps({"source": "directory", "path": str(marketplace)})
    assert len(lines) == 1
    assert f"your organization must add {entry} to strictKnownMarketplaces." in lines[0]
    assert "pathPattern" not in lines[0]
    allowed = _managed(tmp_path / "ok", {"strictKnownMarketplaces": [json.loads(entry)]})
    assert marketplace_policy_warnings(marketplace, ["p"], user_scope=True, directory=allowed) == []


@pytest.mark.parametrize(
    "allowlist",
    [
        [{"source": "pathPattern", "pathPattern": ".*"}],
        [{"source": "pathPattern", "pathPattern": "[\\\\/]proj[\\\\/]\\.agents[\\\\/]plugins$"}],
        "absolute",
    ],
)
def test_an_allowlist_that_admits_the_absolute_project_marketplace_is_silent(
    tmp_path: Path, allowlist
) -> None:
    if allowlist == "absolute":
        allowlist = [{"source": "directory", "path": str(_project_dir(tmp_path))}]
    managed = _managed(tmp_path, {"strictKnownMarketplaces": allowlist})
    assert (
        marketplace_policy_warnings(
            _project_dir(tmp_path), ["p"], user_scope=False, directory=managed
        )
        == []
    )


def test_the_relative_project_path_never_matches(tmp_path: Path) -> None:
    managed = _managed(
        tmp_path,
        {"strictKnownMarketplaces": [{"source": "directory", "path": "./.agents/plugins"}]},
    )
    lines = marketplace_policy_warnings(
        _project_dir(tmp_path), ["p"], user_scope=False, directory=managed
    )
    assert len(lines) == 1 and lines[0].startswith("Claude Code will not load p:")


def test_an_exact_directory_entry_admits_only_the_exact_string(tmp_path: Path) -> None:
    exact = str(_project_dir(tmp_path))
    assert admits_directory([{"source": "directory", "path": exact}], [exact])
    for near in (exact + "/", exact.upper(), exact.replace("plugins", "Plugins")):
        assert not admits_directory([{"source": "directory", "path": near}], [exact])
    host = [{"source": "hostPattern", "hostPattern": ".*"}, {"source": "github", "repo": "a/b"}]
    assert not admits_directory(host, [exact])
    assert not admits_directory([{"source": "pathPattern", "pathPattern": "("}], [exact])


def test_an_empty_allowlist_blocks_everything(tmp_path: Path) -> None:
    managed = _managed(tmp_path, {"strictKnownMarketplaces": []})
    lines = marketplace_policy_warnings(
        _project_dir(tmp_path), ["p"], user_scope=False, directory=managed
    )
    assert len(lines) == 1 and lines[0].startswith("Claude Code will not load p:")


def test_no_managed_file_or_no_allowlist_key_says_nothing(tmp_path: Path) -> None:
    absent = tmp_path / "absent"
    assert (
        marketplace_policy_warnings(
            _project_dir(tmp_path), ["p"], user_scope=False, directory=absent
        )
        == []
    )
    permissive = _managed(tmp_path, {"enabledPlugins": {}})
    assert (
        marketplace_policy_warnings(
            _project_dir(tmp_path), ["p"], user_scope=False, directory=permissive
        )
        == []
    )
    assert (
        marketplace_policy_warnings(
            _project_dir(tmp_path),
            [],
            user_scope=False,
            directory=_managed(tmp_path / "x", _GIT_ONLY),
        )
        == []
    )


def test_the_alias_is_read_and_the_canonical_key_wins_in_one_file(tmp_path: Path) -> None:
    alias = _managed(tmp_path, {"allowedMarketplaces": []})
    assert read_marketplace_policy(alias).allowlist == ()
    both = _managed(
        tmp_path / "b",
        {
            "strictKnownMarketplaces": [],
            "allowedMarketplaces": [{"source": "pathPattern", "pathPattern": ".*"}],
        },
    )
    assert read_marketplace_policy(both).allowlist == ()


def test_drop_ins_combine_in_order_and_skip_hidden_and_non_json(tmp_path: Path) -> None:
    allow = {"source": "pathPattern", "pathPattern": ".*"}
    managed = _managed(
        tmp_path,
        _GIT_ONLY,
        **{
            "20-allow.json": {"strictKnownMarketplaces": [allow]},
            ".hidden.json": {"strictKnownMarketplaces": "broken"},
            "notes.txt": {"strictKnownMarketplaces": "broken"},
        },
    )
    read = read_marketplace_policy(managed)
    assert read.allowlist == (_GIT_ONLY["strictKnownMarketplaces"][0], allow)
    assert read.problems == ()
    assert [path.name for path in read.files] == ["managed-settings.json", "20-allow.json"]
    drop_in_only = _managed(
        tmp_path / "d", None, **{"10-lock.json": {"strictKnownMarketplaces": []}}
    )
    assert read_marketplace_policy(drop_in_only).allowlist == ()


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        ("{not json", "is not valid JSON"),
        ("[1, 2]", "is not a JSON object"),
        (
            '{"strictKnownMarketplaces": {"a": 1}}',
            "sets strictKnownMarketplaces to a value that is not a list",
        ),
    ],
)
def test_an_invalid_file_is_reported_never_raised(tmp_path: Path, raw: str, problem: str) -> None:
    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / "managed-settings.json").write_text(raw, encoding="utf-8")
    lines = marketplace_policy_warnings(
        _project_dir(tmp_path), ["p"], user_scope=False, directory=managed
    )
    assert lines == [
        f"Cannot tell whether Claude Code loads p: managed settings "
        f"{managed / 'managed-settings.json'} {problem}"
    ]


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions as non-root"
)
def test_an_unreadable_file_is_reported(tmp_path: Path) -> None:
    managed = _managed(tmp_path, _GIT_ONLY)
    target = managed / "managed-settings.json"
    target.chmod(0)
    try:
        lines = marketplace_policy_warnings(
            _project_dir(tmp_path), ["p"], user_scope=False, directory=managed
        )
    finally:
        target.chmod(stat.S_IRUSR | stat.S_IWUSR)
    assert lines and lines[0].startswith(
        f"Cannot tell whether Claude Code loads p: managed settings {target} cannot be read"
    )


def test_platform_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy.sys, "platform", "linux")
    assert policy.managed_settings_dir() == Path("/etc/claude-code")
    monkeypatch.setattr(policy.sys, "platform", "darwin")
    assert policy.managed_settings_dir() == Path("/Library/Application Support/ClaudeCode")
    monkeypatch.setattr(policy.sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMFILES", "D:\\PF")
    assert policy.managed_settings_dir() == Path("D:\\PF/ClaudeCode")


def test_the_reader_inventory_uses_the_same_managed_roots() -> None:
    from apm_cli.lens.readers import records

    assert records._CL_MANAGED is policy.MANAGED_ROOTS


def test_an_unsearchable_directory_is_reported_never_raised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def denied(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(policy, "_present", lambda _path: None)
    monkeypatch.setattr(policy.os, "listdir", denied)
    lines = marketplace_policy_warnings(
        _project_dir(tmp_path), ["p"], user_scope=False, directory=tmp_path / "m"
    )
    assert lines == [
        f"Cannot tell whether Claude Code loads p: managed settings "
        f"{tmp_path / 'm' / 'managed-settings.json'} cannot be checked",
        f"Cannot tell whether Claude Code loads p: managed settings "
        f"{tmp_path / 'm' / 'managed-settings.d'} cannot be listed",
    ]
