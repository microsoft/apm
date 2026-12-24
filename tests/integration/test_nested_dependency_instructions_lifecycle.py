"""APMLifecycle: install and compile name a dependency's sub-folder instructions (#7574).

PROMISE: P-INV-I7 -- nothing is skipped silently: a dependency's instruction file in
a sub-folder of ``.apm/instructions`` or ``.github/instructions`` is not read, and
``apm install`` and ``apm compile`` each print one line for that dependency with the
number of such files. P-INV-I9 -- the line never repeats in one command. Exit codes,
deployed files and compiled files are those of the same project without the
sub-folder files (source: issue #7574).
CELL: OP=install,compile,uninstall SRC=local,git PRIM=instruction SCOPE=project
TGT=codex|claude|copilot|codex+claude GATE=policy-on
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from apm_cli.lens.ci_scope import CI_ENV_VARS
from apm_cli.utils.yaml_io import load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackage, LocalPackageFactory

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
_APM = ".apm/instructions"
_GITHUB = ".github/instructions"
_NESTED_TEXT = "NESTED-RULE-TEXT"
_NOTICE = "in sub-folders of"
# CI markers turn a bare install into --frozen and disable the verdict replay.
_NO_HIT = ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILD_ID", "GITLAB_CI", "BUILDKITE")


def _rule(text: str) -> str:
    return f"---\napplyTo: '**'\ndescription: rule\n---\n\n{text}\n"


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _line(name: str, count: int, folders: str = _APM) -> str:
    return (
        f"[!] _local/{name}: {count} instruction file(s) in sub-folders of {folders} were "
        "skipped; dependency instructions are read from a flat layout"
    )


def _notices(output: str) -> list[str]:
    return [line.strip() for line in output.splitlines() if _NOTICE in line]


def _shape(value: object) -> object:
    """The keys of a parsed YAML document, without its values."""
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_shape(item) for item in value]
    return None


class _World:
    """A consumer project and its local packages, with an org policy in force."""

    def __init__(self, root: Path, apm_binary_path: Path, *targets: str) -> None:
        self.isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
        policy = root / "org-policy.yml"
        policy.write_text(_POLICY, encoding="ascii")
        # Policy ON: an explicit org policy source replaces discovery at project scope.
        self.env = {**self.isolated.subprocess_env(), "APM_POLICY_SOURCE": str(policy)}
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
        self.packages = LocalPackageFactory(self.isolated.work_root)
        self.project = self.packages.create("consumer", targets=targets)

    def package(self, name: str) -> LocalPackage:
        package = self.packages.create(name)
        self.packages.add_instruction(package, f"{name}-flat", _rule(f"Flat rule of {name}."))
        return package

    def depend(self, *packages: LocalPackage) -> None:
        for package in packages:
            self.packages.add_relative_dependency(self.project, package)

    def apm(self, *args: str, ok: bool = True, **env: str) -> CommandResult:
        result = self.runner.run(args, cwd=self.project.root, env={**self.env, **env})
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        assert (result.returncode == 0) is ok, _evidence(result)
        return result

    def files(self) -> dict[str, bytes]:
        """Every file install and compile wrote, except package copies and lock state."""
        root = self.project.root
        return {
            rel: path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file()
            and (rel := path.relative_to(root).as_posix())
            and not rel.startswith(("apm_modules/", ".apm-local/", "apm.lock"))
        }

    def lock_shape(self) -> object:
        return _shape(load_yaml(self.project.root / "apm.lock.yaml"))


def _nest(package: LocalPackage, *rels: str) -> None:
    for rel in rels:
        path = package.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_rule(_NESTED_TEXT), encoding="ascii")


def _single(root: Path, binary: Path, targets: tuple[str, ...], *nested: str) -> _World:
    """A consumer of one package ``dep`` holding *nested* sub-folder instructions."""
    world = _World(root, binary, *targets)
    package = world.package("dep")
    _nest(package, *nested)
    world.depend(package)
    return world


@pytest.mark.parametrize(
    ("nested", "folders"),
    [
        pytest.param((f"{_APM}/sub/x.instructions.md",), _APM, id="apm"),
        pytest.param((f"{_GITHUB}/sub/x.instructions.md",), _GITHUB, id="github"),
        pytest.param(
            (
                f"{_APM}/sub/x.instructions.md",
                f"{_APM}/sub/deep/y.instructions.md",
                f"{_GITHUB}/other/z.instructions.md",
            ),
            f"{_APM} and {_GITHUB}",
            id="both",
        ),
    ],
)
@pytest.mark.parametrize(
    "targets",
    [("codex",), ("claude",), ("copilot",), ("codex", "claude")],
    ids="+".join,
)
def test_install_and_compile_each_name_the_skipped_files_once_and_change_nothing_else(
    tmp_path: Path,
    apm_binary_path: Path,
    targets: tuple[str, ...],
    nested: tuple[str, ...],
    folders: str,
) -> None:
    """First and repeated runs print one equal line; every written file and the lockfile's
    fields equal those of the same project without the sub-folder files."""
    world = _single(tmp_path / "nested", apm_binary_path, targets, *nested)
    plain = _single(tmp_path / "plain", apm_binary_path, targets)
    expected = [_line("dep", len(nested), folders)]
    manifest = world.project.manifest_path.read_bytes()

    for args in (("install",), ("compile",), ("compile",), ("install",), ("install", "--frozen")):
        result, control = world.apm(*args), plain.apm(*args)
        assert _notices(result.stdout + result.stderr) == expected, _evidence(result)
        assert _notices(control.stdout + control.stderr) == [], _evidence(control)
        if args == ("install",):
            assert "enforcement=block" in result.stdout + result.stderr, _evidence(result)
        assert world.files() == plain.files(), _evidence(result)

    assert not [rel for rel, data in world.files().items() if _NESTED_TEXT.encode() in data]
    assert world.lock_shape() == plain.lock_shape()
    assert world.project.manifest_path.read_bytes() == manifest


def test_each_affected_dependency_gets_its_own_line_and_a_flat_one_gets_none(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path / "world", apm_binary_path, "codex", "claude")
    one, flat, two = world.package("one"), world.package("flat"), world.package("two")
    _nest(one, f"{_APM}/a/x.instructions.md")
    _nest(two, f"{_APM}/a/x.instructions.md", f"{_APM}/b/x.instructions.md")
    world.depend(one, flat, two)

    for command in ("install", "compile"):
        result = world.apm(command)
        assert _notices(result.stdout + result.stderr) == [_line("one", 1), _line("two", 2)], (
            _evidence(result)
        )


def test_a_first_install_names_a_transitive_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """No lockfile exists before this install, so only this run resolves the dependency."""
    world = _World(tmp_path / "world", apm_binary_path, "codex")
    outer, inner = world.package("outer"), world.package("inner")
    _nest(inner, f"{_APM}/a/x.instructions.md", f"{_APM}/b/y.instructions.md")
    world.packages.add_relative_dependency(outer, inner)
    world.depend(outer)
    assert not (world.project.root / "apm.lock.yaml").exists()

    installed, compiled = world.apm("install"), world.apm("compile")

    # A local package of a local package is installed at _local/<digest>/<name>.
    copies = (world.project.root / "apm_modules" / "_local").glob("*/inner")
    (slot,) = [copy.parent.name for copy in copies]
    expected = [_line(f"{slot}/inner", 2)]
    assert _notices(installed.stdout + installed.stderr) == expected, _evidence(installed)
    assert _notices(compiled.stdout + compiled.stderr) == expected, _evidence(compiled)


@pytest.mark.parametrize("removal", ["uninstall", "manifest"])
def test_leftover_files_of_a_removed_dependency_are_not_named(
    tmp_path: Path, apm_binary_path: Path, removal: str
) -> None:
    world = _World(tmp_path / "world", apm_binary_path, "codex")
    gone, kept = world.package("gone"), world.package("kept")
    _nest(gone, f"{_APM}/sub/x.instructions.md")
    world.depend(gone, kept)
    installed = world.apm("install")
    assert _notices(installed.stdout + installed.stderr) == [_line("gone", 1)], _evidence(installed)
    copy = world.project.root / "apm_modules" / "_local" / "gone"
    leftover = tmp_path / "leftover"
    shutil.copytree(copy, leftover)

    if removal == "uninstall":
        removed = world.apm("uninstall", "../gone")
    else:
        world.packages.replace_apm_dependencies(world.project, [{"path": "../kept"}])
        removed = world.apm("install")
    assert _notices(removed.stdout + removed.stderr) == [], _evidence(removed)
    if not copy.exists():
        shutil.copytree(leftover, copy)

    for command in ("install", "compile"):
        result = world.apm(command)
        assert _notices(result.stdout + result.stderr) == [], _evidence(result)


def test_installing_one_package_names_each_affected_dependency_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``apm install <package>`` beside an installed dependency: both stay skipped."""
    world = _World(tmp_path / "world", apm_binary_path, "codex")
    old, new = world.package("old"), world.package("new")
    _nest(old, f"{_APM}/sub/x.instructions.md")
    _nest(new, f"{_APM}/sub/x.instructions.md", f"{_APM}/sub/y.instructions.md")
    world.depend(old)
    world.apm("install")

    for args in (("install", "../new"), ("install", "../new"), ("compile",)):
        result = world.apm(*args)
        assert _notices(result.stdout + result.stderr) == [_line("old", 1), _line("new", 2)], (
            _evidence(result)
        )


@pytest.mark.parametrize("failure", ["missing-package", "policy"])
def test_a_failed_install_names_nothing(
    tmp_path: Path, apm_binary_path: Path, failure: str
) -> None:
    """A refused install deploys nothing, so it reports its error and no skipped file."""
    world = _World(tmp_path / "world", apm_binary_path, "codex")
    good, bad = world.package("good"), world.package("bad")
    _nest(good, f"{_APM}/sub/x.instructions.md")
    world.depend(good, bad)
    if failure == "missing-package":
        shutil.rmtree(bad.root)
    else:
        Path(world.env["APM_POLICY_SOURCE"]).write_text(
            _POLICY.replace("acme/never-installed", "../bad"), encoding="ascii"
        )

    result = world.apm("install", ok=False)

    assert _notices(result.stdout + result.stderr) == [], _evidence(result)


@pytest.mark.parametrize(
    "args",
    [("--single-agents",), ("--dry-run",), ("--no-links",), ("--clean",)],
    ids=lambda args: args[0],
)
def test_every_compile_form_names_the_skipped_file_once(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...]
) -> None:
    world = _single(tmp_path / "w", apm_binary_path, ("codex",), f"{_APM}/sub/x.instructions.md")
    world.apm("install")

    result = world.apm("compile", *args)

    assert _notices(result.stdout + result.stderr) == [_line("dep", 1)], _evidence(result)


def _checkout(root: Path, binary: Path, team: str) -> _World:
    """An installed project in a git checkout outside CI, where a ``--target`` outside
    ``targets:`` compiles a personal file."""
    world = _single(root, binary, (team,), f"{_APM}/sub/x.instructions.md")
    world.env = {k: v for k, v in world.env.items() if k not in CI_ENV_VARS}
    subprocess.run(["git", "init", "-q", str(world.project.root)], check=True, env=world.env)
    world.apm("install")
    return world


@pytest.mark.parametrize("dry_run", [False, True], ids=["write", "dry-run"])
@pytest.mark.parametrize(
    ("team", "target"),
    [("codex", "claude"), ("codex", "codex,claude"), ("agent-skills", "agent-skills,claude")],
    ids=["personal-only", "team-and-personal", "team-without-output"],
)
def test_a_personal_target_compile_names_the_skipped_file_once(
    tmp_path: Path, apm_binary_path: Path, team: str, target: str, dry_run: bool
) -> None:
    """The team and the personal compile share one notice: whichever reads the
    dependency first names it, and a dry run names it without writing a file."""
    world = _checkout(tmp_path / "w", apm_binary_path, team)
    flags = ("--dry-run",) if dry_run else ()
    before = set(world.project.root.rglob("*"))
    for _ in range(2):
        result = world.apm("compile", "--target", target, *flags)
        assert _notices(result.stdout + result.stderr) == [_line("dep", 1)], _evidence(result)
    if dry_run:
        assert set(world.project.root.rglob("*")) == before
    else:
        # Claude reads the AGENTS.md a codex team compile writes, so it needs no own file.
        personal = world.project.root / "CLAUDE.local.md"
        assert personal.is_file() is (target != "codex,claude")


@pytest.mark.parametrize("flags", [("--local-only",), ("--local-only", "--dry-run")])
def test_a_local_only_personal_compile_names_none(
    tmp_path: Path, apm_binary_path: Path, flags: tuple[str, ...]
) -> None:
    world = _checkout(tmp_path / "w", apm_binary_path, "codex")
    result = world.apm("compile", "--target", "claude", *flags)
    assert _notices(result.stdout + result.stderr) == [], _evidence(result)


def test_a_compile_check_names_the_skipped_file_once(tmp_path: Path, apm_binary_path: Path) -> None:
    """``--check`` compiles the dependencies in memory; a stale file adds a second dry
    compile, and a team without AGENTS.md reads none."""
    world = _checkout(tmp_path / "w", apm_binary_path, "codex")
    world.apm("compile")
    current = world.apm("compile", "--check")
    assert _notices(current.stdout + current.stderr) == [_line("dep", 1)], _evidence(current)

    agents = world.project.root / "AGENTS.md"
    lines = agents.read_text(encoding="utf-8").splitlines(keepends=True)
    agents.write_text("".join([*lines[:-3], "Edited.\n", *lines[-3:]]), encoding="utf-8")
    stale = world.apm("compile", "--check", ok=False)
    assert _notices(stale.stdout + stale.stderr) == [_line("dep", 1)], _evidence(stale)

    skills = _checkout(tmp_path / "s", apm_binary_path, "agent-skills")
    unread = skills.apm("compile", "--check")
    assert _notices(unread.stdout + unread.stderr) == [], _evidence(unread)


def test_a_local_only_compile_reads_no_dependency_and_names_none(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _single(tmp_path / "w", apm_binary_path, ("codex",), f"{_APM}/sub/x.instructions.md")
    world.packages.add_instruction(world.project, "own", _rule("Own rule."))
    _nest(world.project, f"{_APM}/sub/own-nested.instructions.md")
    world.apm("install")

    local = world.apm("compile", "--local-only")
    assert _notices(local.stdout + local.stderr) == [], _evidence(local)
    # The project's own sub-folder file is still compiled, and never named.
    assert _NESTED_TEXT in (world.project.root / "AGENTS.md").read_text(encoding="utf-8")
    full = world.apm("compile")
    assert _notices(full.stdout + full.stderr) == [_line("dep", 1)], _evidence(full)


def test_every_unchanged_install_of_a_git_dependency_prints_the_line(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Law replay.equals_full_run: the no-op fast path and the recorded-verdict replay
    skip the finalize phase, but print the line the full run prints."""
    world = _World(tmp_path / "w", apm_binary_path, "copilot")
    remote = world.package("remote")
    _nest(remote, f"{_APM}/sub/x.instructions.md", f"{_APM}/sub/y.instructions.md")
    git = LocalGitRepositoryFactory(world.isolated.repository_root, env=world.env)
    repository = git.create("remote", source_tree=remote.root)
    git.tag(repository, "v1.0.0", git.commit(repository, message="1.0.0"))
    routed = git.url_rewrite_subprocess_env(repository, "https://github.com/acme/remote.git")
    world.env = {k: v for k, v in routed.items() if k not in _NO_HIT}
    world.packages.replace_apm_dependencies(world.project, ["acme/remote#v1.0.0"])
    expected = [_line("dep", 2).replace("_local/dep", "acme/remote")]

    first = world.apm("install")
    assert _notices(first.stdout + first.stderr) == expected, _evidence(first)
    for args in (("install",), ("install", "--frozen")):
        fast = world.apm(*args, APM_INSTALL_FAST_PATH="trace")
        assert "install fast path: no-op" in fast.stderr, _evidence(fast)
        full = world.apm(*args, APM_INSTALL_FAST_PATH="0")
        assert (
            _notices(fast.stdout + fast.stderr) == _notices(full.stdout + full.stderr) == expected
        ), _evidence(fast)
        for _ in range(3):  # the default mode, which may record and replay a verdict
            again = world.apm(*args)
            assert _notices(again.stdout + again.stderr) == expected, _evidence(again)
