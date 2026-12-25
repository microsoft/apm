"""APMLifecycle: compile names a package primitive it skips as a link out of its package (#7535).

PROMISE: P-INV-I7 -- nothing is skipped silently: an installed package's
instruction that is a link resolving outside the package is never read, and an
AGENTS.md compile (codex) prints one warning per such link naming its path in the
package; the exit code and every output file are those of the same compile
without the link. Claude, which renders package instructions at install time,
keeps its output and exit code (source: issue #7535).
CELL: OP=install,compile SRC=local PRIM=instruction SCOPE=project TGT=codex|claude
MODULES=regular|linked-inside GATE=policy-on
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7", "P-INV-I9"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)
_RULE = "---\napplyTo: '**/*.py'\ndescription: py rules\n---\n\nUse type hints.\n"
_OUTSIDE_RULE = "---\napplyTo: '**'\ndescription: leak\n---\n\nOUTSIDE-SECRET-RULE\n"
_OUTSIDE_TEXT = "OUTSIDE-SECRET-TEXT\n"
_LINKS = (".apm/instructions/leak.instructions.md", ".apm/instructions/etc.instructions.md")
_OUTPUTS = ("AGENTS.md", "src/AGENTS.md", "CLAUDE.md", ".claude", ".codex")


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _warning(path: str) -> str:
    return (
        f"[!] Skipped {path} from _local/shared: it is a link that resolves outside "
        "the package, so it was not compiled"
    )


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, target: str) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        policy = tmp_path / "org-policy.yml"
        policy.write_text(_POLICY, encoding="ascii")
        # Policy ON: an explicit org policy source replaces discovery at project scope.
        self.env = {**self.isolated.subprocess_env(), "APM_POLICY_SOURCE": str(policy)}
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
        packages = LocalPackageFactory(self.isolated.work_root)
        self.package = packages.create("shared")
        packages.add_instruction(self.package, "py", _RULE)
        (self.package.root / "CLAUDE.md").write_text("# Shared memory\n", encoding="ascii")
        self.project = packages.create("consumer", targets=(target,))
        packages.add_relative_dependency(self.project, self.package)
        (self.project.root / "src").mkdir()
        (self.project.root / "src" / "a.py").write_text("x = 1\n", encoding="ascii")
        self.outside = tmp_path / "outside"
        self.outside.mkdir()
        (self.outside / "leak.instructions.md").write_text(_OUTSIDE_RULE, encoding="ascii")
        (self.outside / "memory.md").write_text(_OUTSIDE_TEXT, encoding="ascii")

    def apm(self, *args: str) -> CommandResult:
        result = self.runner.run(args, cwd=self.project.root, env=self.env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    @property
    def installed(self) -> Path:
        return self.project.root / "apm_modules" / "_local" / "shared"

    def link_modules_inside(self) -> None:
        modules = self.project.root / "apm_modules"
        store = self.project.root / ".store"
        store.mkdir()
        shutil.move(str(modules), str(store / "apm_modules"))
        modules.symlink_to(store / "apm_modules", target_is_directory=True)

    def add_links(self) -> None:
        """Edit the INSTALLED copy: two instructions that link out of the package."""
        (self.installed / _LINKS[0]).symlink_to(self.outside / "leak.instructions.md")
        (self.installed / _LINKS[1]).symlink_to(self.outside / "memory.md")

    def remove_links(self) -> None:
        for rel in _LINKS:
            (self.installed / rel).unlink()

    def outputs(self) -> dict[str, bytes]:
        root = self.project.root
        found: dict[str, bytes] = {}
        for rel in _OUTPUTS:
            path = root / rel
            files = sorted(path.rglob("*")) if path.is_dir() else [path]
            for file in files:
                if file.is_file():
                    found[file.relative_to(root).as_posix()] = file.read_bytes()
        return found

    def clear_outputs(self) -> None:
        for rel in ("AGENTS.md", "src/AGENTS.md", "CLAUDE.md"):
            (self.project.root / rel).unlink(missing_ok=True)


@pytest.mark.parametrize("modules", ["regular", "linked-inside"])
@pytest.mark.parametrize("target", ["codex", "claude"])
def test_compile_names_each_package_link_it_skips_and_changes_nothing_else(
    tmp_path: Path, apm_binary_path: Path, target: str, modules: str
) -> None:
    """Codex prints one warning per instruction that links out of its package; the
    exit code and output files equal the same compile without the links, and the
    outside content is never rendered. Claude's output and exit code are unchanged."""
    world = _World(tmp_path, apm_binary_path, target)
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in installed.stdout + installed.stderr, _evidence(installed)
    if modules == "linked-inside":
        world.link_modules_inside()

    world.add_links()
    linked = world.apm("compile")
    linked_outputs = world.outputs()
    world.remove_links()
    world.clear_outputs()
    plain = world.apm("compile")

    output = linked.stdout + linked.stderr
    assert linked.returncode == plain.returncode == 0, _evidence(linked)
    assert linked_outputs == world.outputs(), _evidence(linked)
    for content in linked_outputs.values():
        assert b"OUTSIDE-SECRET" not in content, _evidence(linked)
    skipped = [line for line in output.splitlines() if "Skipped " in line]
    if target == "codex":
        assert sorted(skipped) == sorted(_warning(rel) for rel in _LINKS), _evidence(linked)
    else:
        assert skipped == [], _evidence(linked)
    others = [line for line in output.splitlines() if "Skipped " not in line]
    plain_lines = (plain.stdout + plain.stderr).splitlines()
    # Generation time varies by run; every other line is the plain compile's.
    assert [line for line in others if "time:" not in line] == [
        line for line in plain_lines if "time:" not in line
    ], _evidence(linked)
    assert "Skipped " not in plain.stdout + plain.stderr, _evidence(plain)


def test_claude_refusal_of_a_package_memory_link_is_unchanged(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control, as on main: a package-root CLAUDE.md linking out of the package makes
    the Claude compile fail naming that path; no codex warning is printed."""
    world = _World(tmp_path, apm_binary_path, "claude")
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    world.add_links()
    memory = world.installed / "CLAUDE.md"
    memory.unlink()
    memory.symlink_to(world.outside / "memory.md")

    result = world.apm("compile")

    output = result.stdout + result.stderr
    assert result.returncode == 1, _evidence(result)
    assert "CLAUDE.md formatting failed" in output, _evidence(result)
    assert "outside the allowed base directory" in output, _evidence(result)
    assert "Skipped " not in output, _evidence(result)
    assert "OUTSIDE-SECRET" not in output, _evidence(result)


@pytest.mark.parametrize("target", ["codex", "claude"])
def test_compile_names_a_primitive_root_linked_out_once_and_not_a_sub_directory_link(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A primitive root (here .github/instructions) that links out of the package is
    named once for Codex and never entered; a sub-directory link under
    .apm/instructions is not named, since a real sub-directory compiles nothing
    either. Everything else equals the same compile without the links."""
    world = _World(tmp_path, apm_binary_path, target)
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    outdir = world.outside / "rules"
    outdir.mkdir()
    (outdir / "od.instructions.md").write_text(_OUTSIDE_RULE, encoding="ascii")
    (world.installed / ".github").mkdir()
    root_link = world.installed / ".github" / "instructions"
    root_link.symlink_to(outdir, target_is_directory=True)
    sub_link = world.installed / ".apm" / "instructions" / "sub"
    sub_link.symlink_to(outdir, target_is_directory=True)

    linked = world.apm("compile")
    linked_outputs = world.outputs()
    root_link.unlink()
    sub_link.unlink()
    world.clear_outputs()
    plain = world.apm("compile")

    output = linked.stdout + linked.stderr
    assert linked.returncode == plain.returncode == 0, _evidence(linked)
    assert linked_outputs == world.outputs(), _evidence(linked)
    for content in linked_outputs.values():
        assert b"OUTSIDE-SECRET" not in content, _evidence(linked)
    skipped = [line for line in output.splitlines() if "Skipped " in line]
    expected = [_warning(".github/instructions")] if target == "codex" else []
    assert skipped == expected, _evidence(linked)
    others = [line for line in output.splitlines() if "Skipped " not in line]
    plain_lines = (plain.stdout + plain.stderr).splitlines()
    assert [line for line in others if "time:" not in line] == [
        line for line in plain_lines if "time:" not in line
    ], _evidence(linked)


def _compile_with_and_without(
    world: _World, add, remove, extra: tuple[str, ...] = ()
) -> tuple[CommandResult, list[str]]:
    """Compile with the links *add* makes and again after *remove*; return the linked
    run and its 'Skipped' lines after asserting rc, output files and every other line
    equal the plain compile and no outside content is rendered. Each *extra* line is
    one the linked run alone prints, exactly once."""
    add()
    linked = world.apm("compile")
    linked_outputs = world.outputs()
    remove()
    world.clear_outputs()
    plain = world.apm("compile")
    output = linked.stdout + linked.stderr
    assert linked.returncode == plain.returncode == 0, _evidence(linked)
    assert linked_outputs == world.outputs(), _evidence(linked)
    for content in linked_outputs.values():
        assert b"OUTSIDE-SECRET" not in content, _evidence(linked)
    for line in extra:
        assert output.splitlines().count(line) == 1, _evidence(linked)
    others = [line for line in output.splitlines() if "Skipped " not in line and line not in extra]
    plain_lines = (plain.stdout + plain.stderr).splitlines()
    assert [line for line in others if "time:" not in line] == [
        line for line in plain_lines if "time:" not in line
    ], _evidence(linked)
    return linked, [line for line in output.splitlines() if "Skipped " in line]


@pytest.mark.parametrize("target", ["codex", "claude"])
def test_compile_names_only_instruction_links_not_agent_or_context_links(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#7535 names skipped instructions only: an agent file, a context file and an
    agents root that link out of the package stay skipped and print no line."""
    world = _World(tmp_path, apm_binary_path, target)
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    outdir = world.outside / "agents"
    outdir.mkdir()
    (outdir / "od.agent.md").write_text(_OUTSIDE_RULE, encoding="ascii")
    apm_dir = world.installed / ".apm"
    links = (
        (apm_dir / "agents" / "leak.agent.md", world.outside / "leak.instructions.md"),
        (apm_dir / "context" / "leak.context.md", world.outside / "memory.md"),
        (apm_dir / "memory" / "leak.memory.md", world.outside / "memory.md"),
        (world.installed / ".github" / "agents", outdir),
    )

    def add() -> None:
        for link, target_path in links:
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target_path, target_is_directory=target_path.is_dir())

    def remove() -> None:
        for link, _ in links:
            link.unlink()

    linked, skipped = _compile_with_and_without(world, add, remove)
    assert skipped == [], _evidence(linked)


def test_compile_names_the_package_path_when_apm_links_inside_the_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A package whose .apm links to a directory inside the package names a skipped
    instruction by its .apm path, not by the directory the link points to."""
    world = _World(tmp_path, apm_binary_path, "codex")
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    layout = world.installed / "layout"
    layout.mkdir()
    shutil.move(str(world.installed / ".apm"), str(layout / "shared"))
    (world.installed / ".apm").symlink_to(layout / "shared", target_is_directory=True)
    link = world.installed / _LINKS[0]

    linked, skipped = _compile_with_and_without(
        world,
        lambda: link.symlink_to(world.outside / "leak.instructions.md"),
        link.unlink,
    )
    assert skipped == [_warning(_LINKS[0])], _evidence(linked)


@pytest.mark.skipif(os.name == "nt", reason="ESC and newline are not valid in Windows file names")
def test_compile_shows_a_skipped_link_name_with_control_characters_as_printable(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A link file name carrying a newline and a terminal escape is named on one
    printable line: the controls are shown as '?', never emitted."""
    world = _World(tmp_path, apm_binary_path, "codex")
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    link = world.installed / ".apm" / "instructions" / "x\x1b[2Jy\nz.instructions.md"

    linked, skipped = _compile_with_and_without(
        world,
        lambda: link.symlink_to(world.outside / "leak.instructions.md"),
        link.unlink,
    )
    assert "\x1b" not in linked.stdout + linked.stderr, _evidence(linked)
    assert skipped == [_warning(".apm/instructions/x?[2Jy?z.instructions.md")], _evidence(linked)


@pytest.mark.parametrize("target", ["codex", "claude"])
def test_compile_skips_a_looping_package_link_unnamed_as_before(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A package instruction and an instructions root that are links looping onto
    themselves resolve nowhere: compile skips them, and no 'Skipped' line names them
    (#7535). The instruction folder holding the loop cannot be read, so #7883's one
    warning says so, exactly once; compile succeeds, and every output and every other
    line equals the same compile without them (QL ruling (b))."""
    world = _World(tmp_path, apm_binary_path, target)
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    loop = world.installed / ".apm" / "instructions" / "loop.instructions.md"
    root = world.installed / ".github" / "instructions"
    root.parent.mkdir(parents=True, exist_ok=True)

    def add() -> None:
        loop.symlink_to(loop.name)
        root.symlink_to(root.name, target_is_directory=True)

    def remove() -> None:
        loop.unlink()
        root.unlink()

    unread = "[!] could not read _local/shared/.apm/instructions; its files were not counted"
    linked, skipped = _compile_with_and_without(world, add, remove, extra=(unread,))
    assert skipped == [], _evidence(linked)


def test_a_package_root_linking_elsewhere_in_the_project_compiles_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A package whose .apm links to a folder elsewhere in the project (a store under
    apm_modules) is read as before: every output and line equals the same compile with
    a real .apm folder, and no line is printed."""
    world = _World(tmp_path, apm_binary_path, "codex")
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    apm_dir = world.installed / ".apm"
    store = world.project.root / "apm_modules" / "_store-7535" / "shared-apm"
    store.parent.mkdir(parents=True)

    def add() -> None:
        shutil.move(str(apm_dir), str(store))
        apm_dir.symlink_to(store, target_is_directory=True)

    def remove() -> None:
        apm_dir.unlink()
        shutil.move(str(store), str(apm_dir))

    linked, skipped = _compile_with_and_without(world, add, remove)
    assert skipped == [], _evidence(linked)
    agents = (world.project.root / "src" / "AGENTS.md").read_text(encoding="utf-8")
    assert "Use type hints." in agents, _evidence(linked)


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="needs a search-bit check: root searches any folder, Windows has no search bit",
)
@pytest.mark.parametrize("base", [".apm", ".github"])
@pytest.mark.parametrize("target", ["codex", "claude"])
def test_compile_leaves_an_unsearchable_package_root_unread_as_before(
    tmp_path: Path, apm_binary_path: Path, target: str, base: str
) -> None:
    """A package .apm or .github that can be listed but not searched (mode 444) is
    left unread as before: the compile exits 0, names nothing, and writes what the
    same compile writes without that folder."""
    world = _World(tmp_path, apm_binary_path, target)
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    folder = world.installed / base
    if base == ".github":
        (folder / "instructions").mkdir(parents=True)
        (folder / "instructions" / "g.instructions.md").write_text(_RULE, encoding="ascii")
    folder.chmod(0o444)
    try:
        locked = world.apm("compile")
        locked_outputs = world.outputs()
    finally:
        folder.chmod(0o755)
    shutil.move(str(folder), str(tmp_path / "aside"))
    world.clear_outputs()
    plain = world.apm("compile")

    output = locked.stdout + locked.stderr
    assert locked.returncode == plain.returncode == 0, _evidence(locked)
    assert locked_outputs == world.outputs(), _evidence(locked)
    assert "Skipped " not in output, _evidence(locked)
    assert "Traceback" not in output and "Errno" not in output, _evidence(locked)
