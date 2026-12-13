"""#5822: one owner keeps a config that stores a resolved value owner-only."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from apm_cli.adapters.client import config_journal

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits"),
]


@pytest.fixture
def warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    class _Logger:
        def warning(self, message: str) -> None:
            seen.append(message)

    monkeypatch.setattr("apm_cli.core.command_logger.library_logger", lambda: _Logger())
    return seen


class _Noted:
    """An adapter that has stored a resolved value."""

    def __init__(self) -> None:
        config_journal.note_resolved_value(self, "resolved-pat")


def _config(tmp_path: Path, mode: int, name: str = "config.toml") -> Path:
    path = tmp_path / name
    path.write_text("x = 1\n", encoding="utf-8")
    path.chmod(mode)
    return path


def _staged_modes(monkeypatch: pytest.MonkeyPatch, folder: Path) -> list[int]:
    """Trace the mode of every file staged in *folder* when it is written and published."""
    seen: list[int] = []
    real_fdopen, real_replace = os.fdopen, os.replace

    def fdopen(fd: int, *args, **kwargs):
        seen.append(stat.S_IMODE(os.fstat(fd).st_mode))
        return real_fdopen(fd, *args, **kwargs)

    def replace(source, destination, *args, **kwargs):
        if Path(destination).parent == folder:
            seen.append(stat.S_IMODE(os.lstat(source).st_mode))
        return real_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "fdopen", fdopen)
    monkeypatch.setattr(os, "replace", replace)
    return seen


@pytest.mark.parametrize("target", ["claude-json", "codex-toml"])
def test_a_resolved_value_is_never_written_into_a_file_others_can_read(
    tmp_path: Path, warnings: list[str], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    from apm_cli.adapters.client.claude import ClaudeClientAdapter
    from apm_cli.adapters.client.codex import CodexClientAdapter

    if target == "claude-json":
        adapter = ClaudeClientAdapter(project_root=tmp_path)
        path = tmp_path / ".mcp.json"
        path.write_text('{"mcpServers": {}}\n', encoding="utf-8")
    else:
        adapter = CodexClientAdapter(project_root=tmp_path)
        path = Path(adapter.get_config_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    path.chmod(0o644)
    config_journal.note_resolved_value(adapter, "resolved-pat")
    staged = _staged_modes(monkeypatch, path.parent)
    entry = {"env": {"TOKEN": "resolved-pat"}}
    if target == "claude-json":
        adapter._write_json_config(path, {"mcpServers": {"s": entry}}, shared=True)
    else:
        adapter._write_config({"mcp_servers": {"s": entry}})
    monkeypatch.undo()
    assert "resolved-pat" in path.read_text(encoding="utf-8")
    assert staged and all(not mode & 0o077 for mode in staged), staged
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(warnings) == 1 and "644 -> 600" in warnings[0] and str(path) in warnings[0]


def test_a_hermes_config_is_never_written_into_while_others_can_read_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.adapters.client.hermes import HermesClientAdapter

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    path = Path(HermesClientAdapter(user_scope=True).get_config_path())
    path.parent.mkdir(parents=True)
    path.write_text("model: x\n", encoding="utf-8")
    path.chmod(0o644)
    staged = _staged_modes(monkeypatch, path.parent)
    written = HermesClientAdapter(user_scope=True).update_config(
        {"s": {"command": "npx", "env": {"TOKEN": "resolved-pat"}}}
    )
    monkeypatch.undo()
    assert written is True
    assert "resolved-pat" in path.read_text(encoding="utf-8")
    assert staged and all(not mode & 0o077 for mode in staged), staged
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_file_already_holding_the_value_is_tightened_in_place(
    tmp_path: Path, warnings: list[str]
) -> None:
    path = _config(tmp_path, 0o664)
    modes = config_journal.resolved_write_modes(_Noted(), path, None)
    config_journal.restrict_config_after_resolved_write(path, written=False)
    config_journal.restrict_config_after_resolved_write(path, written=False)
    assert modes == {"new_file_mode": None, "file_mode": 0o600}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(warnings) == 1 and "664 -> 600" in warnings[0] and str(path) in warnings[0]


def test_an_owner_only_file_is_unchanged_and_silent(tmp_path: Path, warnings: list[str]) -> None:
    path = _config(tmp_path, 0o600)
    modes = config_journal.resolved_write_modes(_Noted(), path, None)
    config_journal.restrict_config_after_resolved_write(path)
    assert modes["file_mode"] == 0o600
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert warnings == []


def test_a_symlink_and_its_target_are_untouched(tmp_path: Path, warnings: list[str]) -> None:
    target = _config(tmp_path, 0o644)
    link = tmp_path / "linked.toml"
    link.symlink_to(target)
    modes = config_journal.resolved_write_modes(_Noted(), link, None)
    config_journal.restrict_config_after_resolved_write(link, written=False)
    assert modes["file_mode"] is None
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert warnings == []


def test_another_users_file_is_named_once_not_changed(
    tmp_path: Path, warnings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _config(tmp_path, 0o644)
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(path).st_uid + 1)
    for _ in range(2):  # codex writes its config twice per install
        config_journal.resolved_write_modes(_Noted(), path, None)
        config_journal.restrict_config_after_resolved_write(path, written=False)
    monkeypatch.undo()
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert len(warnings) == 1 and "not your file" in warnings[0]


@pytest.mark.parametrize(
    ("answer", "noted"),
    [pytest.param("info", False, id="accepted-default"), pytest.param("debug", True, id="typed")],
)
def test_only_a_prompt_answer_other_than_the_default_is_a_resolved_value(
    monkeypatch: pytest.MonkeyPatch, answer: str, noted: bool
) -> None:
    from apm_cli.adapters.client.codex import CodexClientAdapter

    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.setattr("apm_cli.utils.env_prompt.env_prompts_allowed", lambda **_: True)
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_, **__: answer)
    adapter = CodexClientAdapter()
    variable = {"name": "LOG_LEVEL", "value": "info", "required": True, "description": "level"}
    resolved = adapter._process_environment_variables([variable])
    assert resolved == {"LOG_LEVEL": answer}
    assert config_journal.stores_resolved_value(adapter) is noted


def test_nothing_resolved_keeps_the_writer_default(tmp_path: Path) -> None:
    class _Adapter:
        pass

    path = _config(tmp_path, 0o644)
    assert config_journal.resolved_write_modes(_Adapter(), path, 0o644) == {
        "new_file_mode": 0o644,
        "file_mode": None,
    }


def test_only_a_noted_resolved_value_counts() -> None:
    class _Adapter:
        pass

    adapter = _Adapter()
    config_journal.note_resolved_value(adapter, "")
    assert not config_journal.stores_resolved_value(adapter)
    config_journal.note_resolved_value(adapter, "resolved-pat")
    assert config_journal.stores_resolved_value(adapter)


def test_registry_declared_values_cover_value_and_default() -> None:
    server_info = {
        "packages": [
            {
                "runtime_arguments": [
                    {"variables": {"A": {"value": "x"}, "B": {"default": "y"}, "C": {}}}
                ],
                "package_arguments": [{"variables": {"A": {"default": "z"}}}],
            }
        ]
    }
    assert config_journal.registry_declared_values(server_info) == {"A": {"x", "z"}, "B": {"y"}}
