"""The shared count and line for a dependency's sub-folder instructions (#7574)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.commands.compile.watcher import APMFileHandler, _watch_mode
from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig
from apm_cli.core.command_logger import CommandLogger
from apm_cli.primitives import discovery

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7", "P-INV-I9")]

_RULE = "---\napplyTo: '**'\ndescription: rule\n---\n\nA rule.\n"


def _line(count: int = 1, folders: str = ".apm/instructions") -> str:
    return (
        f"[!] _local/dep: {count} instruction file(s) in sub-folders of {folders} were skipped; "
        "dependency instructions are read from a flat layout"
    )


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_RULE, encoding="utf-8")
    return path


def _project(root: Path, *rels: str) -> Path:
    """A project declaring ``../dep``, already copied to ``apm_modules``."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(
        "name: app\nversion: 1.0.0\ntargets: [codex, claude]\ndependencies:\n  apm:\n    - ../dep\n",
        encoding="utf-8",
    )
    package = root / "apm_modules" / "_local" / "dep"
    _write(package / ".apm" / "instructions" / "flat.instructions.md")
    for rel in rels:
        _write(package / rel)
    return package


def _printed(capsys: pytest.CaptureFixture[str]) -> list[str]:
    """The notices on the terminal since the last read."""
    captured = capsys.readouterr()
    lines = (captured.out + captured.err).splitlines()
    return [line.strip() for line in lines if "sub-folders" in line]


def _compile(app: Path, target: object = "agents") -> None:
    config = CompilationConfig(target=target, dry_run=True)
    AgentsCompiler(str(app)).compile(config, logger=CommandLogger("compile"))


def _link(link: Path, target: Path) -> None:
    """A folder link: a junction where Windows refuses a symlink."""
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("symlinks are not available")
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def test_only_instruction_files_below_a_sub_folder_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _project(
        tmp_path,
        ".apm/instructions/sub/x.instructions.md",
        ".apm/instructions/sub/notes.md",
        ".apm/agents/sub/a.agent.md",
        ".apm/context/sub/c.context.md",
        ".apm/memory/sub/m.memory.md",
        ".apm/prompts/sub/p.prompt.md",
        "docs/sub/x.instructions.md",
    )
    _compile(tmp_path)
    assert _printed(capsys) == [_line()]


def test_both_folders_and_every_depth_share_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _project(
        tmp_path,
        ".apm/instructions/a/b/c/x.instructions.md",
        ".apm/instructions/build/y.instructions.md",
        ".github/instructions/z/z.instructions.md",
    )
    _compile(tmp_path)
    assert _printed(capsys) == [_line(3, ".apm/instructions and .github/instructions")]


@pytest.mark.parametrize(
    ("nested", "expected"),
    [
        ((), [".apm/instructions"]),
        (("x",), [".apm/instructions", ".apm/instructions", ".apm/instructions/sub"]),
    ],
    ids=["flat", "nested"],
)
def test_only_the_instruction_folders_are_listed_and_a_flat_one_once(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    nested: tuple[str, ...],
    expected: list[str],
) -> None:
    """Cost: a large package is not walked, no instruction file is opened, and a flat
    dependency does not load the compile inventory."""
    package = _project(tmp_path, *(f".apm/instructions/sub/{n}.instructions.md" for n in nested))
    _write(package / "node_modules" / "big" / "x.instructions.md")
    listed: list[str] = []
    real = os.scandir

    def scandir(path="."):
        listed.append(Path(path).relative_to(package).as_posix())
        return real(path)

    with patch("os.scandir", scandir), patch.object(Path, "read_text", side_effect=AssertionError):
        discovery.unread_instructions(package)
    assert sorted(listed) == expected
    _compile(tmp_path)
    assert _printed(capsys) == [_line()] * len(nested)


def test_a_file_discovery_reads_is_not_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check asks discovery's own patterns, so the two cannot drift apart."""
    _project(
        tmp_path,
        ".apm/instructions/sub/x.instructions.md",
        ".apm/instructions/sub/deep/y.instructions.md",
    )
    _compile(tmp_path)
    assert _printed(capsys) == [_line(2)]
    monkeypatch.setitem(
        discovery.DEPENDENCY_PRIMITIVE_PATTERNS,
        "instruction",
        ["instructions/*.instructions.md", "instructions/*/*.instructions.md"],
    )
    _compile(tmp_path)
    assert _printed(capsys) == [_line(1)]


@pytest.mark.parametrize("where", ["inside", "outside"])
@pytest.mark.parametrize("linked", [".apm", ".apm/instructions", ".apm/instructions/sub"])
def test_a_linked_folder_is_never_followed_or_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], linked: str, where: str
) -> None:
    package = _project(tmp_path / "app")
    target = (package if where == "inside" else tmp_path) / "real"
    _write(target / "instructions" / "sub" / "x.instructions.md")
    _write(target / "sub" / "x.instructions.md")
    if linked != ".apm/instructions/sub":
        shutil.rmtree(package / ".apm")
    _link(package / linked, target)
    _compile(tmp_path / "app")
    assert _printed(capsys) == []


@pytest.mark.skipif(os.name != "nt", reason="junctions exist on Windows only")
@pytest.mark.parametrize("target", ["outside", "ancestor"])
def test_a_junction_below_the_folder_is_never_entered(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    """``os.walk(followlinks=False)`` enters a junction: files outside the package were
    counted, and one to an ancestor was walked over and over."""
    import _winapi

    package = _project(tmp_path / "app", ".apm/instructions/real/x.instructions.md")
    folder = package / ".apm" / "instructions"
    outside = _write(tmp_path / "outside" / "y.instructions.md").parent
    _winapi.CreateJunction(str(outside if target == "outside" else folder), str(folder / "sub"))
    _compile(tmp_path / "app")
    assert _printed(capsys) == [_line()]


def test_a_linked_file_is_not_counted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    package = _project(tmp_path / "app")
    outside = _write(tmp_path / "outside.instructions.md")
    sub = package / ".apm" / "instructions" / "sub"
    sub.mkdir()
    try:
        (sub / "x.instructions.md").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are not available")
    _compile(tmp_path / "app")
    assert _printed(capsys) == []


def test_a_name_with_control_or_non_ascii_characters_prints_one_ascii_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    package = _project(tmp_path, ".apm/instructions/sub/x.instructions.md")
    line = discovery.unread_instruction_notice(package, "own\u00e9r/\x1b[31mdep\n[!] forged")
    assert line is not None
    CommandLogger("compile").warning(line)
    (shown,) = _printed(capsys)
    assert shown.isascii() and shown.isprintable()
    assert shown.startswith("[!] own?r/?[31mdep?[!] forged: 1 instruction file(s)")


def test_two_dependencies_whose_names_print_alike_each_get_their_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One run's notices are keyed by dependency, not by the line it prints."""
    package = _project(tmp_path, ".apm/instructions/sub/x.instructions.md")
    notices = discovery.UnreadNotices(CommandLogger("compile"))
    for name in ("own/\u00e9", "own/\u00fc", "own/\u00e9"):
        notices.name(package, name)
    assert _printed(capsys) == [_line().replace("_local/dep", "own/?")] * 2


def test_a_directory_no_manifest_or_lockfile_names_is_not_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _project(tmp_path)
    _write(tmp_path / "apm_modules/_local/stale/.apm/instructions/sub/x.instructions.md")
    _compile(tmp_path)
    assert _printed(capsys) == []


def test_a_project_without_modules_has_no_notice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _project(tmp_path)
    shutil.rmtree(tmp_path / "apm_modules")
    _compile(tmp_path)
    assert _printed(capsys) == []


@pytest.mark.parametrize("target", ["agents", "claude", "copilot", frozenset({"agents", "claude"})])
def test_one_compiler_reports_once_on_every_compile_with_or_without_a_logger(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], target: object
) -> None:
    _project(tmp_path, ".apm/instructions/sub/x.instructions.md")
    compiler = AgentsCompiler(str(tmp_path))
    config = CompilationConfig(target=target, dry_run=True)
    for _ in range(2):
        logged = compiler.compile(config, logger=CommandLogger("compile"))
        assert _printed(capsys) == [_line()]
        assert not [message for message in logged.warnings if "sub-folders" in message]
        silent = compiler.compile(config)  # its caller prints the result's warnings
        assert _printed(capsys) == []
        assert [f"[!] {m}" for m in silent.warnings if "sub-folders" in m] == [_line()]


def test_watch_mode_reports_once_at_start_and_once_per_recompile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _project(tmp_path, ".apm/instructions/sub/x.instructions.md")
    monkeypatch.chdir(tmp_path)

    with (
        patch(
            "apm_cli.commands.compile.watcher.time",
            MagicMock(**{"sleep.side_effect": KeyboardInterrupt}),
        ),
        patch("watchdog.observers.Observer", return_value=MagicMock()),
    ):
        _watch_mode(
            output="AGENTS.md", chatmode=None, no_links=False, dry_run=True, effective_target="all"
        )
    assert _printed(capsys) == [_line()]

    handler = APMFileHandler(
        output="AGENTS.md",
        chatmode=None,
        no_links=False,
        dry_run=True,
        logger=CommandLogger("compile"),
        effective_target="all",
    )
    for _ in range(2):
        handler._recompile(str(tmp_path / ".apm" / "instructions" / "own.instructions.md"))
        assert _printed(capsys) == [_line()]


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX modes a non-root user obeys"
)
def test_a_sub_folder_it_can_list_but_not_search_is_named_and_compile_exits_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5047455946: a dependency's nested instruction folder with mode 0444 lists its names
    but stats none of its files. ``apm compile`` names it in one [!] line and exits 0.
    Red on e843f17f under Python 3.12: is_symlink() raised PermissionError."""
    from click.testing import CliRunner

    from apm_cli.commands.compile.cli import compile as compile_cmd

    package = _project(tmp_path, ".apm/instructions/sub/x.instructions.md")
    nested = package / ".apm" / "instructions" / "sub"
    nested.chmod(0o444)
    monkeypatch.chdir(tmp_path)
    try:
        result = CliRunner().invoke(compile_cmd, ["--dry-run"])
    finally:
        nested.chmod(0o755)

    said = " ".join(result.output.split())
    assert result.exit_code == 0, said
    line = "could not read _local/dep/.apm/instructions/sub; its files were not counted"
    assert said.count(line) == 1, said


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX modes a non-root user obeys"
)
def test_a_folder_it_cannot_search_keeps_the_count_of_its_readable_siblings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5048093488: one unsearchable sub-folder (mode 0444) beside a readable one. The
    notice names the unsearchable folder once and still counts the readable folder's
    file. Red at e95085fe: one handler around the whole count dropped the sibling's."""
    from click.testing import CliRunner

    from apm_cli.commands.compile.cli import compile as compile_cmd

    package = _project(
        tmp_path,
        ".apm/instructions/readable/x.instructions.md",
        ".apm/instructions/y/z.instructions.md",
    )
    nested = package / ".apm" / "instructions" / "y"
    nested.chmod(0o444)
    monkeypatch.chdir(tmp_path)
    try:
        result = CliRunner().invoke(compile_cmd, ["--dry-run"])
    finally:
        nested.chmod(0o755)

    said = " ".join(result.output.split())
    assert result.exit_code == 0, said
    assert said.count(_line()[len("[!] ") :]) == 1, said
    line = "could not read _local/dep/.apm/instructions/y; its files were not counted"
    assert said.count(line) == 1, said
