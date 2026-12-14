"""The lock records each skill's subpath and replays exactly that set (#5990).

Scope record: https://github.com/microsoft/apm/issues/5990#issuecomment-7622853736
(item 5). ``skill_paths`` is written only when the selected skill set differs
from the legacy two-place lookup (root ``SKILL.md``, ``skills/<name>/``), so a
lock an earlier APM can install stays byte-identical (PGM ruling (a)). Plain
``install`` and ``install --frozen`` never widen a locked set; ``update``
re-resolves and names each skill from a new container (AUD K4). A tampered
name-to-folder binding is refused the same way by install, frozen and audit
(AUD K1).

Cells marked "needs the discovery owner" install a nested layout that only the
D1 discovery owner finds; on main they fail at install.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-COMPAT-skill-paths-bind-name",
        "P-COMPAT-skill-paths-only-when-needed",
        "P-COMPAT-skill-paths-replay-real-folders",
    ),
]

REMOTE = "https://github.com/test/skills-repo"


@pytest.fixture(autouse=True, params=["none", "all-found", "record-all", "pin-one", "f2-line", "t3-parity"])
def _mutant(request, monkeypatch):  # [mutant] #6105 do not merge
    monkeypatch.setenv("APM_MUTANT", request.param)
PREVIOUS_APM = os.environ.get("APM_PREVIOUS_BINARY_PATH")


def _write_skill(root: Path, rel: str, body: str = "body") -> None:
    folder = root / rel
    folder.mkdir(parents=True, exist_ok=True)
    name = Path(rel).name
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\n---\n{body}\n", encoding="ascii"
    )


class _World:
    def __init__(
        self, tmp_path: Path, layout: tuple[str, ...], *, ref: str = "main", remote: str = REMOTE
    ) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
        self.repos = LocalGitRepositoryFactory(
            self.isolated.repository_root, env=self.isolated.subprocess_env()
        )
        self.repo = self.repos.create("skills-repo")
        for rel in layout:
            _write_skill(self.repo.worktree, rel)
        self.seed = self.repos.commit(self.repo, message="seed")
        self.env = self.repos.url_rewrite_subprocess_env(self.repo, remote)
        self.env.update(APM_PROGRESS="never", APM_DISABLE_UPDATE_CHECK="1", APM_E2E_TESTS="1")
        self.env["APM_MUTANT"] = os.environ.get("APM_MUTANT", "")
        self.project = self.isolated.work_root / "consumer"
        self.project.mkdir()
        dump_yaml(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": ["claude"],
                "dependencies": {"apm": [{"git": remote, "ref": ref}]},
            },
            self.project / "apm.yml",
        )

    @property
    def lock_path(self) -> Path:
        return self.project / "apm.lock.yaml"

    def run(self, apm: Path, *args: str):
        return ApmLifecycleRunner((str(apm),)).run(
            args, scenario_id="-".join(args), cwd=self.project, env=self.env
        )

    def row(self) -> dict:
        rows = load_yaml(self.lock_path)["dependencies"]
        assert len(rows) == 1, rows
        return rows[0]

    def deployed_skills(self) -> set[str]:
        root = self.project / ".claude" / "skills"
        return {p.name for p in root.iterdir()} if root.is_dir() else set()

    def snapshot(self) -> dict[str, bytes]:
        return {
            p.relative_to(self.project).as_posix(): p.read_bytes()
            for p in sorted(self.project.rglob("*"))
            if p.is_file() and "apm_modules" not in p.relative_to(self.project).parts
        }


_LEGACY = ("skills/alpha", "skills/beta")
_NESTED = ("ark/type/skills/arktype", "ark/regex/skills/regex")


def test_a_lock_an_earlier_apm_can_install_is_byte_identical(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """PGM (a): legacy layouts never gain the field; a rerun changes no byte."""
    world = _World(tmp_path, _LEGACY)
    assert world.run(apm_binary_path, "install").returncode == 0
    assert "skill_paths" not in world.row()
    first = world.lock_path.read_bytes()
    assert world.run(apm_binary_path, "install").returncode == 0
    assert world.lock_path.read_bytes() == first
    assert world.deployed_skills() == {"alpha", "beta"}


@pytest.mark.parametrize("command", [("install",), ("install", "--frozen"), ("audit", "--ci")])
def test_a_tampered_name_to_folder_binding_is_refused_without_writes(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...]
) -> None:
    """K1: ``alpha -> skills/beta`` would deploy beta's bytes under alpha's name."""
    world = _World(tmp_path, _LEGACY)
    assert world.run(apm_binary_path, "install").returncode == 0
    lock = load_yaml(world.lock_path)
    lock["dependencies"][0]["skill_paths"] = {"alpha": "skills/beta"}
    dump_yaml(lock, world.lock_path)
    before = world.snapshot()

    result = world.run(apm_binary_path, *command)

    assert result.returncode != 0, result.stdout + result.stderr
    output = result.stdout + result.stderr
    refusal = [line for line in output.splitlines() if "skill_paths" in line]
    assert refusal, output
    # One message on every command (I3): the dependency, the name and the folder.
    assert "Recorded skill 'alpha' does not match its folder 'skills/beta'" in refusal[0], output
    assert "test/skills-repo" in refusal[0], output
    assert world.snapshot() == before


def test_frozen_and_install_never_widen_a_recorded_nested_set(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Needs the discovery owner. The locked set survives a source that grows (K4).

    A branch-tracking source gains a skill in a new container after the lock is
    written. ``install --frozen`` replays the recorded folders; so does a plain
    ``install`` at the locked commit.
    """
    world = _World(tmp_path, _NESTED)
    installed = world.run(apm_binary_path, "install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert world.row()["skill_paths"] == {
        "arktype": "ark/type/skills/arktype",
        "regex": "ark/regex/skills/regex",
    }
    assert world.deployed_skills() == {"arktype", "regex"}
    locked = world.lock_path.read_bytes()
    _write_skill(world.repo.worktree, ".agents/skills/added-later")
    world.repos.commit(world.repo, message="add a skill in a new container")

    for args in (("install", "--frozen"), ("install",), ("audit", "--ci")):
        result = world.run(apm_binary_path, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
        assert world.lock_path.read_bytes() == locked, args
        assert world.deployed_skills() == {"arktype", "regex"}, args


# QL item (4) cells (0.40.3 rollback): a repository with a skills/ folder keeps
# 0.40.1's set without --skill; skills found elsewhere install only when named.
_C1 = ("skills/foo", "skills/bar")
_C2_ADDED = ("skills/g/foo", "skills/baz", ".claude/skills/cl", "examples/demo")
_DEFAULT_SET = {"bar", "baz", "foo"}


def _grow_to_c2(world: _World) -> None:
    for rel in _C2_ADDED:
        _write_skill(world.repo.worktree, rel, body=f"from {rel}")
    world.repos.commit(world.repo, message="C2")


def _foo_source(root: Path) -> str:
    return (root / "foo" / "SKILL.md").read_text(encoding="ascii")


@pytest.mark.lifecycle_smoke
def test_update_keeps_the_skills_folder_set_and_names_skills_found_elsewhere(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Cells V, A, M: update from C1 to C2 deploys {bar, baz, foo} and no skill_paths.

    V: the nested same-name skills/g/foo never knocks out skills/foo.
    A: .claude/skills/cl is named, not deployed. M: no skill_paths, so 0.40.1
    teammates can still audit and replay the lock.
    """
    world = _World(tmp_path, _C1)
    installed = world.run(apm_binary_path, "install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert world.deployed_skills() == {"bar", "foo"}
    _grow_to_c2(world)

    updated = world.run(apm_binary_path, "update", "--yes")

    output = updated.stdout + updated.stderr
    assert updated.returncode == 0, output
    assert world.deployed_skills() == _DEFAULT_SET
    assert _foo_source(world.project / ".claude" / "skills").endswith("body\n")
    assert "skill_paths" not in world.row()
    assert "new skill" not in output
    assert "None of them is installed" not in output
    assert "Cleaned" not in output
    flat = " ".join(output.split())
    assert ".claude/skills/cl" in flat and "--skill .claude/skills/cl" in flat, output
    assert "examples/demo" not in flat

    # I2 and I3: a converged install, --frozen and audit --ci change nothing.
    before = world.snapshot()
    for args in (("install",), ("install", "--frozen"), ("audit", "--ci")):
        again = world.run(apm_binary_path, *args)
        assert again.returncode == 0, f"{args}: {again.stdout}{again.stderr}"
        assert world.snapshot() == before, args


@pytest.mark.lifecycle_smoke
def test_a_fresh_install_of_a_mixed_layout_deploys_the_skills_folder_set(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Cell A, fresh: the default set is chosen before same-name handling (S3)."""
    world = _World(tmp_path, (*_C1, *_C2_ADDED, "foo"))

    result = world.run(apm_binary_path, "install")

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert world.deployed_skills() == _DEFAULT_SET
    assert _foo_source(world.project / ".claude" / "skills").endswith("body\n")
    assert "skill_paths" not in world.row()


@pytest.mark.lifecycle_smoke
def test_a_user_scope_update_keeps_the_skills_folder_set(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Cell G: V, A and M at user scope (install -g at C1, update -g --yes to C2)."""
    # A generic git host validates with git (rewritten to the local origin),
    # never with a GitHub API probe, so the user-scope install runs hermetically.
    remote = "https://git.example.test/t/skills.git"
    world = _World(tmp_path, _C1, remote=remote)
    world.env.update(HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9")
    home = world.isolated.home
    (home / ".claude").mkdir(exist_ok=True)
    skills = home / ".claude" / "skills"
    installed = world.run(apm_binary_path, "install", "-g", remote, "--target", "claude")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert {p.name for p in skills.iterdir()} == {"bar", "foo"}
    _grow_to_c2(world)

    updated = world.run(apm_binary_path, "update", "-g", "--yes")

    output = updated.stdout + updated.stderr
    assert updated.returncode == 0, output
    assert {p.name for p in skills.iterdir()} == _DEFAULT_SET, output
    assert _foo_source(skills).endswith("body\n")
    rows = load_yaml(home / ".apm" / "apm.lock.yaml")["dependencies"]
    assert all("skill_paths" not in row for row in rows), rows
    assert "new skill" not in output
    assert "--skill .claude/skills/cl" in " ".join(output.split()), output


@pytest.mark.lifecycle_smoke
def test_a_nested_same_name_copy_never_blocks_the_skills_folder_skill(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Cell U: skills/foo + skills/g/foo only. Fresh install, update and --skill foo
    all deploy skills/foo (0.40.2 refused each with rc1)."""
    world = _World(tmp_path, ("skills/foo", "skills/g/foo"))

    installed = world.run(apm_binary_path, "install")

    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert world.deployed_skills() == {"foo"}
    assert _foo_source(world.project / ".claude" / "skills").endswith("body\n")
    assert "skill_paths" not in world.row()
    (world.repo.worktree / "skills" / "foo" / "SKILL.md").write_text(
        "---\nname: foo\ndescription: d\n---\nv2\n", encoding="ascii"
    )
    moved = world.repos.commit(world.repo, message="v2")

    for args in (("update", "--yes"), ("install", "--refresh", "--skill", "foo")):
        result = world.run(apm_binary_path, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
        assert world.deployed_skills() == {"foo"}, args
        assert _foo_source(world.project / ".claude" / "skills").endswith("v2\n"), args
        assert world.row()["resolved_commit"] == moved.sha, args
        assert "skill_paths" not in world.row(), args
        assert "appears more than once" not in result.stdout + result.stderr, args


@pytest.mark.lifecycle_smoke
def test_skill_foo_picks_the_skills_folder_copy_and_reports_no_duplicate(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Gate E F2: `--skill foo` with skills/foo + skills/g/foo deploys skills/foo, as 0.40.1
    does, on a fresh install and on update, and prints no duplicate-name line."""
    # A generic git host validates the named package with git, never a GitHub API probe.
    remote = "https://git.example.test/t/u.git"
    world = _World(tmp_path, ("skills/foo", "skills/g/foo"), remote=remote)
    world.env.update(HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9")
    skills = world.project / ".claude" / "skills"

    fresh = world.run(apm_binary_path, "install", remote, "--skill", "foo")

    output = fresh.stdout + fresh.stderr
    assert fresh.returncode == 0, output
    assert world.deployed_skills() == {"foo"}
    assert _foo_source(skills).endswith("body\n")  # the skills/foo copy
    assert "appears more than once" not in output, output
    (world.repo.worktree / "skills" / "foo" / "SKILL.md").write_text(
        "---\nname: foo\ndescription: d\n---\nv2\n", encoding="ascii"
    )
    world.repos.commit(world.repo, message="v2")

    updated = world.run(apm_binary_path, "update", "--yes")

    output = updated.stdout + updated.stderr
    assert updated.returncode == 0, output
    assert world.deployed_skills() == {"foo"}
    assert _foo_source(skills).endswith("v2\n")
    assert "appears more than once" not in output, output


@pytest.mark.lifecycle_smoke
def test_update_moves_an_internal_skills_folder_skill_to_new_content(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """T3 (0.40.1 parity): skills/wip marked internal installs, and `update --yes` at a
    moved commit replaces it with the new content; .claude/skills/cl never joins."""
    world = _World(tmp_path, (".claude/skills/cl",))
    folder = world.repo.worktree / "skills" / "wip"
    folder.mkdir(parents=True)
    internal = "---\nname: wip\ndescription: d\nmetadata:\n  internal: true\n---\n{}\n"
    (folder / "SKILL.md").write_text(internal.format("v1"), encoding="ascii")
    world.repos.commit(world.repo, message="internal skills/wip")
    installed = world.run(apm_binary_path, "install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert world.deployed_skills() == {"wip"}
    assert "skill_paths" not in world.row()
    (folder / "SKILL.md").write_text(internal.format("v2"), encoding="ascii")
    moved = world.repos.commit(world.repo, message="v2")

    updated = world.run(apm_binary_path, "update", "--yes")

    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert world.deployed_skills() == {"wip"}
    skill = world.project / ".claude" / "skills" / "wip" / "SKILL.md"
    assert skill.read_text(encoding="ascii").endswith("v2\n")
    assert world.row()["resolved_commit"] == moved.sha
    assert "skill_paths" not in world.row()


def _lock_as_040_2(world: _World, apm: Path) -> None:
    """Write the lock 0.40.2 leaves at C2: skill_paths {bar, baz, cl}, cl deployed."""
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"][0]["skills"] = ["bar", "baz", ".claude/skills/cl"]
    dump_yaml(manifest, world.project / "apm.yml")
    result = world.run(apm, "install")
    assert result.returncode == 0, result.stdout + result.stderr
    del manifest["dependencies"]["apm"][0]["skills"]
    dump_yaml(manifest, world.project / "apm.yml")
    lock = load_yaml(world.lock_path)
    row = lock["dependencies"][0]
    row.pop("skill_subset", None)
    row["skill_paths"] = {"bar": "skills/bar", "baz": "skills/baz", "cl": ".claude/skills/cl"}
    dump_yaml(lock, world.lock_path)
    assert world.deployed_skills() == {"bar", "baz", "cl"}


@pytest.mark.lifecycle_smoke
def test_a_lock_040_2_wrote_keeps_its_skills_until_update_moves_the_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(b): install and --frozen keep the recorded {bar, baz, cl}; an update that
    moves the package deploys the default set and names the folder it removes."""
    world = _World(tmp_path, (*_C1, *_C2_ADDED))
    _lock_as_040_2(world, apm_binary_path)
    locked = world.lock_path.read_bytes()

    for args in (("install",), ("install", "--frozen")):
        kept = world.run(apm_binary_path, *args)
        assert kept.returncode == 0, f"{args}: {kept.stdout}{kept.stderr}"
        assert world.deployed_skills() == {"bar", "baz", "cl"}, args
        assert world.lock_path.read_bytes() == locked, args

    (world.repo.worktree / "README.md").write_text("v3\n", encoding="ascii")
    world.repos.commit(world.repo, message="v3")
    updated = world.run(apm_binary_path, "update", "--yes")

    output = updated.stdout + updated.stderr
    assert updated.returncode == 0, output
    assert world.deployed_skills() == _DEFAULT_SET
    assert "skill_paths" not in world.row()
    removed = [line for line in output.splitlines() if ".claude/skills/cl/" in line]
    assert removed, output  # named, never silent
    assert "--skill .claude/skills/cl" in " ".join(output.split()), output


@pytest.mark.lifecycle_smoke
def test_the_hint_for_a_skill_outside_the_skills_folder_installs_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Every printed hint runs: --skill .claude/skills/cl installs cl."""
    import re
    import shlex

    world = _World(
        tmp_path, (*_C1, ".claude/skills/cl"), remote="https://git.example.test/t/skills.git"
    )
    world.env.update(HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9")
    first = world.run(apm_binary_path, "install")
    output = first.stdout + first.stderr
    assert first.returncode == 0, output
    assert world.deployed_skills() == {"bar", "foo"}
    match = re.search(r"Run 'apm (install [^']+ --skill [^']+)'", output)
    assert match, output

    second = world.run(apm_binary_path, *shlex.split(match.group(1)))

    assert second.returncode == 0, second.stdout + second.stderr
    # F1: the printed command adds cl and keeps every installed skill; the lock
    # records exactly the deployed set.
    assert world.deployed_skills() == {"bar", "cl", "foo"}
    assert world.row()["skill_paths"] == {
        "bar": "skills/bar",
        "cl": ".claude/skills/cl",
        "foo": "skills/foo",
    }


@pytest.mark.skipif(not PREVIOUS_APM, reason="set APM_PREVIOUS_BINARY_PATH to apm 0.40.1")
def test_an_earlier_apm_refuses_to_certify_a_nested_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Needs the discovery owner. E-style downgrade: 0.40.1 audit --ci names the field."""
    world = _World(tmp_path, _NESTED)
    assert world.run(apm_binary_path, "install").returncode == 0
    locked = world.lock_path.read_bytes()

    result = world.run(Path(PREVIOUS_APM), "audit", "--ci")

    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "dependencies[].skill_paths" in output
    assert "apm self-update" in output
    assert world.lock_path.read_bytes() == locked


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
@pytest.mark.parametrize("command", [("install",), ("install", "--frozen")])
def test_a_locked_local_package_whose_skill_now_links_outside_is_refused(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...]
) -> None:
    """AUD: a row without skill_paths keeps main's link refusal: rc != 0, no write."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    project = isolated.work_root / "consumer"
    package = project / "vendor" / "pkg"
    _write_skill(package, "skills/alpha")
    dump_yaml({"name": "pkg", "version": "1.0.0"}, package / "apm.yml")
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["./vendor/pkg"]},
        },
        project / "apm.yml",
    )
    env = dict(isolated.subprocess_env())
    env.update(APM_PROGRESS="never", APM_DISABLE_UPDATE_CHECK="1", APM_E2E_TESTS="1")
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    installed = runner.run(("install",), scenario_id="install", cwd=project, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    rows = load_yaml(project / "apm.lock.yaml")["dependencies"]
    assert all("skill_paths" not in row for row in rows)
    outside = tmp_path / "outside"
    _write_skill(outside, "alpha", body="outside bytes")
    shutil.rmtree(package / "skills" / "alpha")
    (package / "skills" / "alpha").symlink_to(outside / "alpha", target_is_directory=True)
    before = {
        p.relative_to(project).as_posix(): p.read_bytes()
        for p in sorted(project.rglob("*"))
        if p.is_file() and not p.is_symlink() and "vendor" not in p.relative_to(project).parts
    }

    result = runner.run(command, scenario_id="-".join(command), cwd=project, env=env)

    assert result.returncode != 0, result.stdout + result.stderr
    after = {
        p.relative_to(project).as_posix(): p.read_bytes()
        for p in sorted(project.rglob("*"))
        if p.is_file() and not p.is_symlink() and "vendor" not in p.relative_to(project).parts
    }
    assert after == before


@pytest.mark.parametrize("selected", [None, "ark-type-checker"], ids=["all", "frontmatter-name"])
@pytest.mark.parametrize(
    "command", [("install", "--frozen"), ("install",), ("audit", "--ci")], ids=lambda c: "-".join(c)
)
def test_a_locked_replay_walks_no_skill_folder(
    tmp_path: Path,
    apm_engine_command: tuple[str, ...],
    command: tuple[str, ...],
    selected: str | None,
) -> None:
    """Needs the discovery owner. Count row: a locked cold replay calls discover_skills 0 times.

    A selection by frontmatter name is resolved once by the first install and
    recorded as its folder, so the replay never translates it (#5990, AUD R2).
    """
    from tests.fixtures.perf.counters import counted_env, read_spawn_log

    world = _World(tmp_path, _NESTED)
    expected = {"arktype", "regex"}
    if selected is not None:
        (world.repo.worktree / _NESTED[0] / "SKILL.md").write_text(
            f"---\nname: {selected}\ndescription: d\n---\nbody\n", encoding="ascii"
        )
        world.repos.commit(world.repo, message="name the skill in its frontmatter")
        manifest = load_yaml(world.project / "apm.yml")
        manifest["dependencies"]["apm"][0]["skills"] = [selected]
        dump_yaml(manifest, world.project / "apm.yml")
        expected = {"arktype"}
    runner = ApmLifecycleRunner(apm_engine_command)
    installed = runner.run(("install",), scenario_id="install", cwd=world.project, env=world.env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    if selected is not None:
        assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"][0]["skills"] == [
            "arktype"
        ]
        assert world.row()["skill_subset"] == ["arktype"]
    locked = world.lock_path.read_bytes()
    shutil.rmtree(world.project / "apm_modules")
    if command[0] == "install":  # audit is read-only: it checks the deployed skills
        shutil.rmtree(world.project / ".claude" / "skills")
    log = tmp_path / "counts.jsonl"
    env = counted_env(world.env, log, fs=False, calls=True)

    result = runner.run(command, scenario_id="-".join(command), cwd=world.project, env=env)

    assert result.returncode == 0, result.stdout + result.stderr
    calls = read_spawn_log(log)["calls"]
    assert calls.get("planned_skill_files", 0) > 0, calls  # the counter is live
    assert calls.get("discover_skills", 0) == 0, calls
    assert world.deployed_skills() == expected
    assert world.lock_path.read_bytes() == locked


def test_a_plain_install_over_a_tampered_image_restores_the_locked_set(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Needs the discovery owner. K4: a removed recorded folder plus a new sibling skill
    in the installed image is restored from the locked commit, never widened."""
    world = _World(tmp_path, _NESTED)
    assert world.run(apm_binary_path, "install").returncode == 0
    locked = world.lock_path.read_bytes()
    image = world.project / "apm_modules" / "test" / "skills-repo"
    shutil.rmtree(image / "ark" / "regex")
    _write_skill(image, ".agents/skills/sibling")
    shutil.rmtree(world.project / ".claude" / "skills" / "regex")

    result = world.run(apm_binary_path, "install")

    assert result.returncode == 0, result.stdout + result.stderr
    assert world.deployed_skills() == {"arktype", "regex"}
    assert world.lock_path.read_bytes() == locked


@pytest.mark.parametrize("command", [("install",), ("install", "--frozen")])
def test_a_recorded_folder_missing_at_the_locked_commit_is_refused(
    tmp_path: Path, apm_engine_command: tuple[str, ...], command: tuple[str, ...]
) -> None:
    """Needs the discovery owner. AUD K4 ruling: refuse without walking: the
    diagnostic, the --refresh remedy and no write (mutant: a non-strict replay -> RED)."""
    from tests.fixtures.perf.counters import counted_env, read_spawn_log

    world = _World(tmp_path, _NESTED)
    runner = ApmLifecycleRunner(apm_engine_command)
    installed = runner.run(("install",), scenario_id="install", cwd=world.project, env=world.env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    _write_skill(world.repo.worktree, ".agents/skills/sibling")
    world.repos.commit(world.repo, message="a new sibling skill upstream")
    lock = load_yaml(world.lock_path)
    lock["dependencies"][0]["skill_paths"]["regex"] = "ark/gone/skills/regex"
    dump_yaml(lock, world.lock_path)
    shutil.rmtree(world.project / "apm_modules")
    shutil.rmtree(world.project / ".claude" / "skills")
    before = world.snapshot()
    log = tmp_path / "counts.jsonl"

    result = runner.run(
        command,
        scenario_id="-".join(command),
        cwd=world.project,
        env=counted_env(world.env, log, fs=False, calls=True),
    )

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "Recorded skill folder 'ark/gone/skills/regex' for 'regex'" in output, output
    assert "Nothing was written for test/skills-repo" in output, output
    assert "Run 'apm install --refresh' to record the skill folders" in output, output
    assert world.snapshot() == before
    assert read_spawn_log(log)["calls"].get("discover_skills", 0) == 0

    # The printed remedy re-resolves the package and records its folders again.
    remedy = ("install", "--refresh")
    refreshed = runner.run(remedy, scenario_id="remedy", cwd=world.project, env=world.env)
    assert refreshed.returncode == 0, refreshed.stdout + refreshed.stderr
    # npx order: a skill in a known container means the nested fallback is not searched.
    assert world.row()["skill_paths"] == {"sibling": ".agents/skills/sibling"}
    assert world.deployed_skills() == {"sibling"}


def test_a_transitive_skill_package_at_its_locked_commit_never_widens(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """Needs the discovery owner. A transitive locked row applies like a direct one:
    an upstream sibling skill is never deployed and its folders are never walked."""
    from tests.fixtures.perf.counters import counted_env, read_spawn_log

    world = _World(tmp_path, _NESTED)
    parent_remote = "https://github.com/test/parent-pkg"
    parent = world.repos.create("parent-pkg")
    dump_yaml(
        {
            "name": "parent-pkg",
            "version": "1.0.0",
            "dependencies": {"apm": [{"git": REMOTE, "ref": "main"}]},
        },
        parent.worktree / "apm.yml",
    )
    world.repos.commit(parent, message="parent")
    env = world.repos.url_rewrite_subprocess_env_many(
        [(world.repo, REMOTE), (parent, parent_remote)]
    )
    env.update(APM_PROGRESS="never", APM_DISABLE_UPDATE_CHECK="1", APM_E2E_TESTS="1")
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = [{"git": parent_remote, "ref": "main"}]
    dump_yaml(manifest, world.project / "apm.yml")
    runner = ApmLifecycleRunner(apm_engine_command)
    installed = runner.run(("install",), scenario_id="install", cwd=world.project, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    rows = {row["repo_url"]: row for row in load_yaml(world.lock_path)["dependencies"]}
    assert rows["test/skills-repo"]["skill_paths"] == {
        "arktype": "ark/type/skills/arktype",
        "regex": "ark/regex/skills/regex",
    }
    locked = world.lock_path.read_bytes()
    _write_skill(world.repo.worktree, ".agents/skills/sibling")
    world.repos.commit(world.repo, message="a new sibling skill upstream")
    shutil.rmtree(world.project / "apm_modules")
    shutil.rmtree(world.project / ".claude" / "skills")
    log = tmp_path / "counts.jsonl"

    result = runner.run(
        ("install",),
        scenario_id="install-cold",
        cwd=world.project,
        env=counted_env(env, log, fs=False, calls=True),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert world.deployed_skills() == {"arktype", "regex"}
    assert world.lock_path.read_bytes() == locked
    assert read_spawn_log(log)["calls"].get("discover_skills", 0) == 0


@pytest.mark.parametrize("modules", ["warm", "cold"])
def test_audit_ci_replays_the_recorded_set_without_walking(
    tmp_path: Path, apm_engine_command: tuple[str, ...], modules: str
) -> None:
    """Needs the discovery owner. audit --ci, from live copies or a scratch replay,
    reads the recorded folders: 0 discover_skills calls, and the audit passes."""
    from tests.fixtures.perf.counters import counted_env, read_spawn_log

    world = _World(tmp_path, _NESTED)
    runner = ApmLifecycleRunner(apm_engine_command)
    installed = runner.run(("install",), scenario_id="install", cwd=world.project, env=world.env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    if modules == "cold":
        shutil.rmtree(world.project / "apm_modules")
    before = world.snapshot()
    log = tmp_path / "counts.jsonl"

    result = runner.run(
        ("audit", "--ci"),
        scenario_id="audit-ci",
        cwd=world.project,
        env=counted_env(world.env, log, fs=False, calls=True),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    calls = read_spawn_log(log)["calls"]
    assert calls.get("planned_skill_files", 0) > 0, calls  # the counter is live
    assert calls.get("discover_skills", 0) == 0, calls
    assert world.snapshot() == before


def _counted(world: _World, runner, tmp_path: Path, *args: str):
    from tests.fixtures.perf.counters import counted_env, read_spawn_log

    log = tmp_path / f"counts-{'-'.join(args)}.jsonl"
    result = runner.run(
        args,
        scenario_id="-".join(args),
        cwd=world.project,
        env=counted_env(world.env, log, fs=False, calls=True),
    )
    return result, read_spawn_log(log)["calls"]


@pytest.mark.parametrize("command", [("audit", "--ci"), ("install", "--frozen")])
def test_a_name_valid_edit_to_a_missing_folder_fails_audit_and_frozen_alike(
    tmp_path: Path, apm_engine_command: tuple[str, ...], command: tuple[str, ...]
) -> None:
    """Thread 1: audit --ci replays the recorded set, so it refuses what --frozen refuses."""
    world = _World(tmp_path, _NESTED)
    runner = ApmLifecycleRunner(apm_engine_command)
    assert (
        runner.run(("install",), scenario_id="i", cwd=world.project, env=world.env).returncode == 0
    )
    lock = load_yaml(world.lock_path)
    lock["dependencies"][0]["skill_paths"]["regex"] = "ark/gone/skills/regex"
    dump_yaml(lock, world.lock_path)
    before = world.snapshot()

    result, calls = _counted(world, runner, tmp_path, *command)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "ark/gone/skills/regex" in output, output
    assert calls.get("discover_skills", 0) == 0, calls
    assert world.snapshot() == before


def test_a_semver_range_dependency_replays_its_recorded_folders(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """Thread 2: a ``^1.0.0`` row (tag in resolved_ref, range in constraint) still applies."""
    world = _World(tmp_path, _NESTED)
    world.repos.tag(world.repo, "v1.0.0", world.seed)
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = [{"git": REMOTE, "ref": "^1.0.0"}]
    dump_yaml(manifest, world.project / "apm.yml")
    runner = ApmLifecycleRunner(apm_engine_command)
    installed = runner.run(("install",), scenario_id="i", cwd=world.project, env=world.env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert world.row().get("constraint") == "^1.0.0"
    locked = world.lock_path.read_bytes()
    shutil.rmtree(world.project / "apm_modules")
    shutil.rmtree(world.project / ".claude" / "skills")

    result, calls = _counted(world, runner, tmp_path, "install")

    assert result.returncode == 0, result.stdout + result.stderr
    assert calls.get("discover_skills", 0) == 0, calls
    assert world.deployed_skills() == {"arktype", "regex"}
    assert world.lock_path.read_bytes() == locked


@pytest.mark.lifecycle_smoke
def test_the_printed_conflict_hint_installs_that_skill_for_a_locked_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Thread 3: the ``--skill <path>`` hint works after the lock recorded the other skills."""
    import re
    import shlex

    # A generic git host validates the printed package with git (rewritten to the
    # local origin), never with a GitHub API probe, so the hint runs hermetically.
    world = _World(
        tmp_path,
        (".claude/skills/fmt", ".claude/skills/group-a/review"),
        remote="https://git.example.test/test/skills-repo.git",
    )
    world.env.update(HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9")
    other = world.repo.worktree / ".claude/skills/group-b/review"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text(
        "---\nname: review\ndescription: other review skill.\n---\nother\n", encoding="ascii"
    )
    world.repos.commit(world.repo, message="a second review copy")
    first = world.run(apm_binary_path, "install")
    output = first.stdout + first.stderr
    assert first.returncode == 0, output
    assert world.row()["skill_paths"] == {"fmt": ".claude/skills/fmt"}
    match = re.search(r"Run 'apm (install [^']+ --skill [^']+)' to install that skill", output)
    assert match, output

    second = world.run(apm_binary_path, *shlex.split(match.group(1)))

    # F1: the remedy adds the chosen copy and drops no installed skill; the
    # lock records exactly the deployed set.
    assert second.returncode == 0, second.stdout + second.stderr
    assert world.deployed_skills() == {"fmt", "review"}
    body = (world.project / ".claude" / "skills" / "review" / "SKILL.md").read_text("ascii")
    assert "other" not in body
    assert world.row()["skill_paths"] == {
        "fmt": ".claude/skills/fmt",
        "review": ".claude/skills/group-a/review",
    }


def test_the_printed_recovery_repairs_a_wrong_folder_at_the_same_commit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Thread 4: with upstream unchanged, the printed ``apm install --refresh`` still converges."""
    import re
    import shlex

    world = _World(tmp_path, _NESTED)
    assert world.run(apm_binary_path, "install").returncode == 0
    good = world.lock_path.read_bytes()
    lock = load_yaml(world.lock_path)
    lock["dependencies"][0]["skill_paths"]["regex"] = "ark/gone/skills/regex"
    dump_yaml(lock, world.lock_path)
    refused = world.run(apm_binary_path, "install")
    output = refused.stdout + refused.stderr
    assert refused.returncode != 0, output
    match = re.search(r"Run '(apm [^']+)' to record the skill folders", output)
    assert match, output

    recovery = world.run(apm_binary_path, *shlex.split(match.group(1))[1:])

    assert recovery.returncode == 0, recovery.stdout + recovery.stderr
    assert world.row()["skill_paths"]["regex"] == "ark/regex/skills/regex"
    assert world.deployed_skills() == {"arktype", "regex"}
    assert world.run(apm_binary_path, "install").returncode == 0
    assert world.lock_path.read_bytes() == good


def test_a_deleted_deployed_skill_fails_audit_by_drift(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """K5 redundancy (1): a recorded skill whose deployed folder is gone fails audit --ci."""
    world = _World(tmp_path, _NESTED)
    assert world.run(apm_binary_path, "install").returncode == 0
    shutil.rmtree(world.project / ".claude" / "skills" / "regex")

    result = world.run(apm_binary_path, "audit", "--ci")

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert ".claude/skills/regex/SKILL.md" in output, output


@pytest.mark.parametrize("command", [("audit", "--ci"), ("install", "--frozen")])
def test_a_lock_widened_to_an_undeployed_skill_fails_audit_and_frozen(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...]
) -> None:
    """K5 redundancy (2): a validly bound skill_paths entry that was never deployed fails."""
    world = _World(tmp_path, (".agents/skills/alpha", "ark/type/skills/arktype"))
    assert world.run(apm_binary_path, "install").returncode == 0
    assert world.row()["skill_paths"] == {"alpha": ".agents/skills/alpha"}
    lock = load_yaml(world.lock_path)
    lock["dependencies"][0]["skill_paths"]["arktype"] = "ark/type/skills/arktype"
    dump_yaml(lock, world.lock_path)
    before = world.snapshot()

    result = world.run(apm_binary_path, *command)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "arktype" in output, output
    assert world.snapshot() == before


def test_a_narrowed_lock_fails_audit_naming_the_unrecorded_skill(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """K5: a deployed skill the lock no longer records fails audit --ci by name."""
    world = _World(tmp_path, _NESTED)
    assert world.run(apm_binary_path, "install").returncode == 0
    lock = load_yaml(world.lock_path)
    del lock["dependencies"][0]["skill_paths"]["regex"]
    dump_yaml(lock, world.lock_path)

    result = world.run(apm_binary_path, "audit", "--ci")

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "regex not in lockfile skill_paths" in " ".join(output.split()), output


def test_a_ref_bump_to_a_moved_folder_follows_on_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A new ref is a new resolution: the moved folder is recorded and deployed."""
    world = _World(tmp_path, _NESTED, ref="v1")
    world.repos.tag(world.repo, "v1", world.seed)
    assert world.run(apm_binary_path, "install").returncode == 0
    assert world.row()["skill_paths"]["regex"] == "ark/regex/skills/regex"
    shutil.rmtree(world.repo.worktree / "ark" / "regex")
    _write_skill(world.repo.worktree, "ark/re/skills/regex")
    world.repos.tag(world.repo, "v2", world.repos.commit(world.repo, message="move regex"))
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"][0]["ref"] = "v2"
    dump_yaml(manifest, world.project / "apm.yml")

    result = world.run(apm_binary_path, "install")

    assert result.returncode == 0, result.stdout + result.stderr
    assert world.row()["skill_paths"] == {
        "arktype": "ark/type/skills/arktype",
        "regex": "ark/re/skills/regex",
    }
    assert world.deployed_skills() == {"arktype", "regex"}
