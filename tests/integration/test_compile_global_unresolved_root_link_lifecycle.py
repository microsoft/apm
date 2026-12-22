"""``apm compile -g`` keeps a user-scope root context link that resolves nowhere (#7322).

A dotfiles setup can leave ``~/.cursor/AGENTS.md`` as a link that loops or names a
missing file. Compile keeps it, names it in one warning and still compiles every
other user-scope root, exit 0, as project-scope ``apm compile`` keeps a linked
``AGENTS.md``. Before the fix it stopped with exit 1 and a raw ``Symlink loop``
error, or wrote a file at the link's missing target.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.primitives.discovery import clear_discovery_cache
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows"),
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-INV-I2",
        "P-INV-I5",
        "P-INV-I6",
        "P-INV-I8",
    ),
]

_BODY = "GLOBAL-ROOT-SENTINEL"
_KEPT = "cursor: kept ~/.cursor/AGENTS.md (symlink); APM never overwrites or deletes it."


@dataclass
class _World:
    isolated: IsolatedApmEnvironment
    environment: dict[str, str]
    runner: ApmLifecycleRunner

    def run(self, *arguments: str, cwd: Path | None = None) -> CommandResult:
        return self.runner.run(
            arguments,
            scenario_id="compile-global-unresolved-root-link",
            cwd=cwd or self.isolated.work_root,
            env=self.environment,
        )

    @property
    def cursor_root(self) -> Path:
        return self.isolated.home / ".cursor" / "AGENTS.md"

    @property
    def codex_root(self) -> Path:
        return self.isolated.home / ".codex" / "AGENTS.md"


def _world(tmp_path: Path, apm_binary_path: Path) -> _World:
    """A global package whose instruction reaches the Cursor and Codex user roots."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "lifecycle", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    environment["APM_NO_CACHE"] = "1"
    factory = LocalPackageFactory(isolated.package_root)
    package = factory.create("global-root", targets=("cursor", "codex"))
    factory.add_instruction(
        package, "style", f"---\ndescription: Style conventions\n---\n# Style\n{_BODY}\n"
    )
    world = _World(isolated, environment, ApmLifecycleRunner((str(apm_binary_path),)))
    clear_discovery_cache()
    installed = world.run(
        "install", "-g", str(package.root), "--target", "cursor,codex", "--parallel-downloads", "0"
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    world.cursor_root.parent.mkdir(parents=True, exist_ok=True)
    return world


def _flat(result: CommandResult) -> str:
    """Combined output with console line wrapping collapsed."""
    return " ".join((result.stdout + result.stderr).split())


def _tree(*roots: Path) -> dict[str, str]:
    """Every file (bytes) and link (target) under *roots*, links never followed."""
    state: dict[str, str] = {}
    for root in roots:
        for directory, names, files in os.walk(root):
            for name in names + files:
                path = Path(directory, name)
                if path.is_symlink():
                    state[str(path)] = f"link:{os.readlink(path)}"
                elif path.is_file():
                    state[str(path)] = path.read_bytes().hex()
    return state


@pytest.mark.parametrize("link_kind", ["loop", "two-step-loop", "dangling", "dangling-outside"])
def test_compile_g_keeps_a_root_link_that_resolves_nowhere(
    tmp_path: Path, apm_binary_path: Path, link_kind: str
) -> None:
    world = _world(tmp_path, apm_binary_path)
    link = world.cursor_root
    missing = {
        "dangling": link.parent / "missing.md",
        "dangling-outside": world.isolated.root / "elsewhere" / "missing.md",
    }.get(link_kind)
    if link_kind == "loop":
        os.symlink("AGENTS.md", link)
    elif link_kind == "two-step-loop":
        os.symlink("AGENTS.md", link.parent / "partner.md")
        os.symlink("partner.md", link)
    else:
        os.symlink(str(missing), link)
    link_target = os.readlink(link)
    roots = (link.parent, world.codex_root.parent, world.isolated.root / "elsewhere")
    before = _tree(*roots)

    result = world.run("compile", "-g")

    flat = _flat(result)
    assert result.returncode == 0, flat
    assert f"[!] {_KEPT}" in flat
    assert flat.count("~/.cursor/AGENTS.md") == 1, flat
    assert "Symlink loop" not in flat
    assert "Error" not in flat
    assert (result.stdout + result.stderr).isascii()
    assert os.readlink(link) == link_target
    if missing is not None:
        assert not missing.exists()
    assert _BODY in world.codex_root.read_text(encoding="utf-8")
    after = _tree(*roots)
    changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    assert changed == {str(world.codex_root)}, changed

    again = world.run("compile", "-g")

    assert again.returncode == 0, _flat(again)
    assert f"[!] {_KEPT}" in _flat(again)
    assert _tree(*roots) == after


def test_compile_g_keeps_a_regular_hand_authored_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control (== main): a regular hand-authored root is kept; the others compile."""
    world = _world(tmp_path, apm_binary_path)
    world.cursor_root.write_text("# Mine\n", encoding="utf-8")

    result = world.run("compile", "-g")

    assert result.returncode == 0, result.stdout + result.stderr
    assert world.cursor_root.read_text(encoding="utf-8") == "# Mine\n"
    assert _BODY in world.codex_root.read_text(encoding="utf-8")


def test_compile_g_writes_a_missing_root(tmp_path: Path, apm_binary_path: Path) -> None:
    """Control (== main): with no file at the root, compile -g writes it."""
    world = _world(tmp_path, apm_binary_path)

    result = world.run("compile", "-g")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _BODY in world.cursor_root.read_text(encoding="utf-8")
    assert _BODY in world.codex_root.read_text(encoding="utf-8")


def test_project_compile_keeps_a_looping_agents_md(tmp_path: Path, apm_binary_path: Path) -> None:
    """Control (== main): project-scope compile keeps a looping AGENTS.md, exit 0."""
    world = _world(tmp_path, apm_binary_path)
    project = world.isolated.work_root / "project"
    rule = project / ".apm/instructions/style.instructions.md"
    rule.parent.mkdir(parents=True)
    rule.write_text(f"---\ndescription: Style\n---\n{_BODY}\n", encoding="utf-8")
    (project / "apm.yml").write_text(
        "name: consumer\nversion: 0.0.1\ntargets: [codex]\n", encoding="utf-8"
    )
    os.symlink("AGENTS.md", project / "AGENTS.md")

    result = world.run("compile", cwd=project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert os.readlink(project / "AGENTS.md") == "AGENTS.md"


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores search permissions"
)
def test_compile_g_names_a_root_link_into_a_folder_it_cannot_search(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A root link into a folder without search permission is not "nowhere": following it
    fails with EACCES. Compile names it, never crashes, and still compiles the other roots."""
    world = _world(tmp_path, apm_binary_path)
    locked = world.isolated.root / "locked"
    locked.mkdir()
    (locked / "AGENTS.md").write_text("theirs\n", encoding="utf-8")
    os.symlink(str(locked / "AGENTS.md"), world.cursor_root)
    locked.chmod(0)
    try:
        result = world.run("compile", "-g")
    finally:
        locked.chmod(0o700)

    flat = _flat(result)
    assert "Traceback" not in flat and "PermissionError" not in flat, flat
    assert "~/.cursor/AGENTS.md" in flat or str(world.cursor_root) in flat, flat
    assert _BODY in world.codex_root.read_text(encoding="utf-8")
    assert (locked / "AGENTS.md").read_text(encoding="utf-8") == "theirs\n"
    assert os.readlink(world.cursor_root) == str(locked / "AGENTS.md")
