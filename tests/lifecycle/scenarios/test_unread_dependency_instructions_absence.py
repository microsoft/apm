"""Where the skipped sub-folder instruction line is NOT printed, and what it never changes (#7574).

PROMISE: P-INV-I7 -- nothing is skipped silently, and nothing is named that was not
skipped: ``apm install`` and ``apm compile`` print one line per dependency whose
instruction files in sub-folders of ``.apm/instructions`` or ``.github/instructions``
are not read (#7797). A failed install, a local-only compile, a link (never followed,
never counted), a folder no manifest or lock names and a project without installed
modules print none. P-INV-I2/I5 -- the line is a notice only: a run that prints it
changes no file, lockfile or manifest byte beyond the same run without it, and a dry
run changes nothing (source: changelog.d/7797.fixed.md, primitives/discovery.py
unread_instructions).
CELL: OP=install,compile SRC=local PRIM=instruction SCOPE=project TGT=codex
GATE=policy-on DRYRUN=both
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.services import DENIED_PACKAGE
from tests.utils.local_package import LocalPackage, LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I2", "P-INV-I5", "P-INV-I7"),
]

_NOTICE = "in sub-folders of"
_NESTED_TEXT = "NESTED-RULE-TEXT"
_BASES = (".apm", ".github")


def _rule(text: str) -> str:
    return f"---\napplyTo: '**'\ndescription: rule\n---\n\n{text}\n"


def _line(name: str, count: int, folders: str = ".apm/instructions") -> str:
    return (
        f"[!] _local/{name}: {count} instruction file(s) in sub-folders of {folders} were "
        "skipped; dependency instructions are read from a flat layout"
    )


def _out(result) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _notices(result) -> list[str]:
    output = result.stdout + result.stderr
    assert output.isascii(), _out(result)
    return [line.strip() for line in output.splitlines() if _NOTICE in line]


def _nest(package: LocalPackage, *rels: str) -> None:
    for rel in rels:
        path = package.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_rule(_NESTED_TEXT), encoding="ascii")


def _tree(root: Path) -> dict[str, bytes]:
    """Every file under *root* (git metadata aside), links as their target text."""
    found: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel.split("/")[0] == ".git":
            continue
        if path.is_symlink():
            found[rel] = b"-> " + os.readlink(path).encode()
        elif path.is_file():
            found[rel] = path.read_bytes()
    return found


class _Project:
    """The lifecycle world's project, team target codex, with local packages.

    Policy on: the block-mode ``deny-pkg`` org policy, which denies only
    ``DENIED_PACKAGE``. ``apm install`` copies a local package afresh, so a link
    in an installed copy is planted after install and judged by ``apm compile``,
    which reads apm_modules as it is.
    """

    def __init__(self, world: World, policy: str = "deny-pkg") -> None:
        self.world = world
        use_policy(world, policy)
        self.factory = LocalPackageFactory(world.root / "r7574")
        manifest = world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["targets"] = ["codex"]
        data.setdefault("dependencies", {})["apm"] = []
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    def package(self, name: str, *nested: str) -> LocalPackage:
        package = self.factory.create(name)
        self.factory.add_instruction(package, f"{name}-flat", _rule(f"Flat rule of {name}."))
        _nest(package, *nested)
        return package

    def depend(self, *packages: LocalPackage) -> None:
        manifest = self.world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["dependencies"]["apm"] += [
            os.path.relpath(package.root, self.world.project) for package in packages
        ]
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    def apm(self, *args: str, ok: bool = True):
        result = driver.run(self.world, list(args))
        assert (result.returncode == 0) is ok, _out(result)
        return result

    def installed(self, name: str) -> Path:
        return self.world.project / "apm_modules" / "_local" / name


@pytest.mark.parametrize("failure", ["missing-package", "policy"])
def test_a_failed_install_names_nothing_and_changes_nothing(
    lifecycle_world: World, failure: str
) -> None:
    """I7: a refused install reports its error, names no skipped file, and leaves
    every project byte as it was."""
    project = _Project(lifecycle_world)
    good = project.package("good", ".apm/instructions/sub/x.instructions.md")
    bad = project.package(DENIED_PACKAGE, ".apm/instructions/sub/y.instructions.md")
    project.depend(good, bad)
    if failure == "missing-package":
        shutil.rmtree(bad.root)
    before = _tree(lifecycle_world.project)

    result = project.apm("install", ok=False)

    assert _notices(result) == [], _out(result)
    assert _tree(lifecycle_world.project) == before, _out(result)


@pytest.mark.parametrize("flags", [(), ("--dry-run",)], ids=["write", "dry-run"])
def test_a_local_only_compile_names_none(lifecycle_world: World, flags: tuple[str, ...]) -> None:
    """--local-only reads no dependency, so it names none; the full compile does."""
    project = _Project(lifecycle_world)
    project.depend(project.package("dep", ".apm/instructions/sub/x.instructions.md"))
    project.apm("install")

    local = project.apm("compile", "--local-only", *flags)
    assert _notices(local) == [], _out(local)
    full = project.apm("compile", *flags)
    assert _notices(full) == [_line("dep", 1)], _out(full)


def _link_layout(package: Path, base: str, where: str, outside: Path) -> tuple[Path, Path]:
    """A link in *base*/instructions whose target holds sub-folder instruction files.

    *where*: ``sub-inside`` (a sub-folder linking to a folder of the package),
    ``sub-outside`` (a sub-folder linking out of the package) or ``root`` (the
    instructions folder itself is a link to a folder with sub-folders).
    Returns (link, target).
    """
    instructions = package / base / "instructions"
    target = package / "layout" if where == "sub-inside" else outside
    target.mkdir(parents=True, exist_ok=True)
    for rel in ("a.instructions.md", "deep/b.instructions.md"):
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        (target / rel).write_text(_rule(_NESTED_TEXT), encoding="ascii")
    if where == "root":
        shutil.rmtree(instructions, ignore_errors=True)
        instructions.parent.mkdir(parents=True, exist_ok=True)
        instructions.symlink_to(target, target_is_directory=True)
        return instructions, target
    instructions.mkdir(parents=True, exist_ok=True)
    link = instructions / "sub"
    link.symlink_to(target, target_is_directory=True)
    return link, target


@pytest.mark.parametrize("where", ["sub-inside", "sub-outside", "root"])
@pytest.mark.parametrize("base", _BASES)
def test_a_linked_folder_is_never_followed_or_counted(
    lifecycle_world: World, base: str, where: str
) -> None:
    """A link to a folder full of sub-folder instructions is neither followed nor
    counted, wherever it sits or points: no line, and no linked text is compiled."""
    project = _Project(lifecycle_world)
    project.depend(project.package("dep"))
    project.apm("install")
    _link_layout(project.installed("dep"), base, where, lifecycle_world.root / "outside-7574")

    for args in (("compile",), ("compile", "--dry-run")):
        result = project.apm(*args)
        assert _notices(result) == [], _out(result)
    for rel, data in _tree(lifecycle_world.project).items():
        if not rel.startswith("apm_modules/"):
            assert _NESTED_TEXT.encode() not in data, rel


@pytest.mark.parametrize("base", _BASES)
def test_a_linked_file_in_a_sub_folder_is_not_counted(lifecycle_world: World, base: str) -> None:
    """A sub-folder holding one real and one linked instruction file counts the real
    one only."""
    project = _Project(lifecycle_world)
    project.depend(project.package("dep"))
    project.apm("install")
    sub = project.installed("dep") / base / "instructions" / "sub"
    sub.mkdir(parents=True)
    (sub / "real.instructions.md").write_text(_rule(_NESTED_TEXT), encoding="ascii")
    (sub / "linked.instructions.md").symlink_to(sub / "real.instructions.md")

    for args in (("compile",), ("compile", "--dry-run")):
        result = project.apm(*args)
        assert _notices(result) == [_line("dep", 1, f"{base}/instructions")], _out(result)


def test_a_folder_no_manifest_or_lock_names_is_not_reported(lifecycle_world: World) -> None:
    """A package folder in apm_modules that apm.yml and apm.lock.yaml do not name is
    not a dependency: install and compile name only the declared one."""
    project = _Project(lifecycle_world)
    project.depend(project.package("dep", ".apm/instructions/sub/x.instructions.md"))
    project.apm("install")
    stray = project.installed("stray")
    (stray / ".apm" / "instructions" / "sub").mkdir(parents=True)
    (stray / "apm.yml").write_text("name: stray\nversion: 1.0.0\n", encoding="ascii")
    (stray / ".apm/instructions/sub/s.instructions.md").write_text(
        _rule(_NESTED_TEXT), encoding="ascii"
    )

    for args in (("compile",), ("install",)):
        result = project.apm(*args)
        assert _notices(result) == [_line("dep", 1)], _out(result)


def test_a_project_without_installed_modules_gets_no_notice(lifecycle_world: World) -> None:
    """Before the first install there is no apm_modules: compile names nothing and
    creates no apm_modules; a project with no dependency names nothing either."""
    project = _Project(lifecycle_world)
    own = lifecycle_world.project / ".apm" / "instructions" / "own.instructions.md"
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text(_rule("Own rule."), encoding="ascii")
    empty = project.apm("compile")
    assert _notices(empty) == [], _out(empty)
    project.depend(project.package("dep", ".apm/instructions/sub/x.instructions.md"))

    compiled = project.apm("compile")

    assert _notices(compiled) == [], _out(compiled)
    assert not (lifecycle_world.project / "apm_modules").exists(), _out(compiled)


def test_a_converged_run_that_prints_the_line_changes_no_byte(lifecycle_world: World) -> None:
    """I2: once installed and compiled, each repeat prints the line once and changes
    no file, lockfile or manifest byte."""
    project = _Project(lifecycle_world)
    project.depend(project.package("dep", ".apm/instructions/sub/x.instructions.md"))
    project.apm("install")
    project.apm("compile")
    before = _tree(lifecycle_world.project)

    for args in (("install",), ("compile",), ("install", "--frozen"), ("compile",)):
        result = project.apm(*args)
        assert _notices(result) == [_line("dep", 1)], _out(result)
        assert _tree(lifecycle_world.project) == before, (args, _out(result))
    for rel in ("apm.yml", "apm.lock.yaml", "AGENTS.md"):
        assert _NESTED_TEXT.encode() not in before[rel], rel


@pytest.mark.parametrize("command", ["install", "compile"])
def test_a_dry_run_changes_nothing(lifecycle_world: World, command: str) -> None:
    """A dry run, before or after install, writes nothing; a dry compile of an
    installed project still names the dependency once."""
    project = _Project(lifecycle_world)
    project.depend(project.package("dep", ".apm/instructions/sub/x.instructions.md"))
    if command == "compile":
        project.apm("install")
    before = _tree(lifecycle_world.project)

    result = project.apm(command, "--dry-run")

    assert _tree(lifecycle_world.project) == before, _out(result)
    if command == "compile":
        assert _notices(result) == [_line("dep", 1)], _out(result)
    else:
        assert len(_notices(result)) <= 1, _out(result)
