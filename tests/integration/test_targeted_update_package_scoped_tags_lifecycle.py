"""A targeted ``apm update`` beside a package-scoped semver range (#6271).

Two local bare monorepos publish one package each under the documented
``{name}-vX.Y.Z`` tag convention: ``skills`` (``packages/review``) and
``tools`` (``packages/lint``). The consumer declares both as ``git:`` +
``path:`` + ``ref: ^1.0.0``. After ``review-v1.1.0`` is published:

* ``apm update <review>`` updates review only and keeps lint at its locked
  commit, without contacting the tools repository;
* ``apm update <lint>`` keeps review at its locked commit (the newer review
  release is not pulled in) and makes no change;
* ``apm update`` with no selector updates review, as before;
* a targeted update whose own range no tag satisfies fails naming the range.

Each run converges (a repeat changes no byte) and the lockfile matches the
deployed skill.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I2", "P-INV-I7"),
]

_HOST = "https://git.example.test/acme"
_SKILLS = f"{_HOST}/skills.git"
_TOOLS = f"{_HOST}/tools.git"
_REVIEW = "git.example.test/acme/skills/packages/review"
_LINT = "git.example.test/acme/tools/packages/lint"
_INSTALL = ("install", "--target", "claude", "--no-policy", "--parallel-downloads", "0")


def _release(root: Path, package: str, version: str) -> None:
    skill = root / "packages" / package / ".apm" / "skills" / package
    skill.mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {"name": package, "version": version, "includes": "auto"},
        root / "packages" / package / "apm.yml",
    )
    (skill / "SKILL.md").write_text(
        f"---\nname: {package}\ndescription: {package} skill.\n---\nRELEASE={version}\n",
        encoding="utf-8",
    )


class _World:
    """The two monorepos, their package-scoped tags and the consumer project."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.repositories = LocalGitRepositoryFactory(
            isolated.repository_root, env=isolated.subprocess_env()
        )
        self.repos = {}
        for repo, package in (("skills", "review"), ("tools", "lint")):
            source = LocalPackageFactory(isolated.package_root).create(repo)
            _release(source.root, package, "1.0.0")
            repository = self.repositories.create(repo, source_tree=source.root)
            commit = self.repositories.commit(repository, message=f"{package} 1.0.0")
            self.repositories.tag(repository, f"{package}-v1.0.0", commit, annotated=True)
            self.repos[package] = repository
        self.env = self.repositories.url_rewrite_subprocess_env_many(
            [(self.repos["review"], _SKILLS), (self.repos["lint"], _TOOLS)]
        )
        self.project = isolated.work_root / "project"
        self.project.mkdir()
        dump_yaml(
            {
                "name": "project",
                "version": "0.1.0",
                "targets": ["claude"],
                "dependencies": {
                    "apm": [
                        {"git": _SKILLS, "path": "packages/review", "ref": "^1.0.0"},
                        {"git": _TOOLS, "path": "packages/lint", "ref": "^1.0.0"},
                    ]
                },
            },
            self.project / "apm.yml",
        )
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(self, *args: str, trace: Path | None = None) -> CommandResult:
        env = dict(self.env, GIT_TRACE=str(trace)) if trace else self.env
        return self.runner.run(args, cwd=self.project, env=env, scenario_id="issue-6271")

    def publish_review(self, version: str) -> None:
        repository = self.repos["review"]
        _release(repository.worktree, "review", version)
        commit = self.repositories.commit(repository, message=f"review {version}")
        self.repositories.tag(repository, f"review-v{version}", commit, annotated=True)

    def locked(self) -> dict[str, tuple[str, str]]:
        lock = load_yaml(self.project / "apm.lock.yaml")
        return {
            row["virtual_path"].rsplit("/", 1)[-1]: (row["resolved_ref"], row["resolved_commit"])
            for row in lock["dependencies"]
        }

    def deployed(self, package: str) -> str:
        skill = self.project / ".claude" / "skills" / package / "SKILL.md"
        return skill.read_text(encoding="utf-8").rsplit("RELEASE=", 1)[-1].strip()

    def snapshot(self) -> dict[str, bytes]:
        files = [self.project / "apm.lock.yaml", self.project / "apm.yml"]
        files += sorted((self.project / ".claude").rglob("*"))
        return {str(p.relative_to(self.project)): p.read_bytes() for p in files if p.is_file()}


def _ok(result: CommandResult) -> str:
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "Available semver tags" not in output, output
    return output


def _contacted(trace: Path, repository: str) -> list[str]:
    """Git network commands this run sent to *repository* (ls-remote, fetch, clone)."""
    lines = (
        trace.read_text(encoding="utf-8", errors="replace").splitlines() if trace.exists() else []
    )
    verbs = ("git ls-remote", "git fetch", "git clone")
    return [line for line in lines if any(v in line for v in verbs) and repository in line]


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        (_REVIEW, {"review": "review-v1.1.0", "lint": "lint-v1.0.0"}),
        (_LINT, {"review": "review-v1.0.0", "lint": "lint-v1.0.0"}),
        (None, {"review": "review-v1.1.0", "lint": "lint-v1.0.0"}),
    ],
    ids=["targeted-review", "targeted-lint", "no-selector"],
)
def test_a_targeted_update_beside_a_package_scoped_range_updates_only_its_target(
    tmp_path: Path, apm_binary_path: Path, selector: str | None, expected: dict[str, str]
) -> None:
    world = _World(tmp_path, apm_binary_path)
    _ok(world.apm(*_INSTALL))
    before = world.locked()
    assert {name: ref for name, (ref, _) in before.items()} == {
        "review": "review-v1.0.0",
        "lint": "lint-v1.0.0",
    }
    world.publish_review("1.1.0")
    trace = tmp_path / "git-trace.log"

    args = ("update", *((selector,) if selector else ()), "--yes", "--parallel-downloads", "0")
    updated = world.apm(*args, trace=trace)
    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert "Available semver tags" not in updated.stdout + updated.stderr

    after = world.locked()
    assert {name: ref for name, (ref, _) in after.items()} == expected
    for name, ref in expected.items():
        if ref == before[name][0]:
            assert after[name] == before[name], name  # kept at its locked commit
        assert world.deployed(name) == ref.rsplit("-v", 1)[-1], name  # lock == deployed
    if selector is not None:
        # The dependency the selector leaves alone is never contacted.
        other = "tools" if selector == _REVIEW else "skills"
        assert _contacted(trace, f"acme/{other}") == [], trace.read_text(encoding="utf-8")

    converged = world.snapshot()
    _ok(world.apm(*args))
    assert world.snapshot() == converged


def test_a_targeted_update_whose_range_no_tag_satisfies_names_the_range(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    _ok(world.apm(*_INSTALL))
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"][1]["ref"] = "^2.0.0"
    dump_yaml(manifest, world.project / "apm.yml")
    lock = (world.project / "apm.lock.yaml").read_bytes()

    failed = world.apm("update", _LINT, "--yes", "--parallel-downloads", "0")

    output = " ".join((failed.stdout + failed.stderr).split())
    assert failed.returncode != 0, output
    assert "^2.0.0" in output, output
    assert "lint-v1.0.0" in output or "1.0.0" in output, output
    assert (world.project / "apm.lock.yaml").read_bytes() == lock


def test_an_unlocked_sibling_beside_a_targeted_update_never_gets_a_commitless_row(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A sibling declared after the last install has no lock row: the targeted update
    must not leave it with a raw range in the lockfile (#5552 D1: every row records
    the commit it resolved)."""
    world = _World(tmp_path, apm_binary_path)
    manifest = load_yaml(world.project / "apm.yml")
    lint = manifest["dependencies"]["apm"].pop()
    dump_yaml(manifest, world.project / "apm.yml")
    _ok(world.apm(*_INSTALL))
    manifest["dependencies"]["apm"].append(lint)
    dump_yaml(manifest, world.project / "apm.yml")
    world.publish_review("1.1.0")

    updated = world.apm("update", _REVIEW, "--yes", "--parallel-downloads", "0")
    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert "Available semver tags" not in updated.stdout + updated.stderr
    assert "RELEASE=1.1.0" in (world.project / ".claude/skills/review/SKILL.md").read_text("utf-8")

    rows = load_yaml(world.project / "apm.lock.yaml")["dependencies"]
    assert rows and all(row.get("resolved_commit") for row in rows), rows
    assert all(row.get("resolved_ref") != "^1.0.0" for row in rows), rows
    locked = world.locked()
    assert locked["review"][0] == "review-v1.1.0", locked
    assert world.deployed("review") == "1.1.0"
    if "lint" in locked:
        assert locked["lint"][0] == "lint-v1.0.0", locked
        assert world.deployed("lint") == "1.0.0"


def test_save_exact_scoped_tag(tmp_path, apm_binary_path):
    """P-INV-I2/I7: selection advances only the named package."""
    world = _World(tmp_path, apm_binary_path)
    _ok(world.apm(*_INSTALL))
    lint = world.locked()["lint"]
    world.publish_review("1.2.0")
    _ok(world.apm(*_INSTALL, _REVIEW + "#^1.0.0", "--save-exact"))
    entries = load_yaml(world.project / "apm.yml")["dependencies"]["apm"]
    assert entries[0] == {"git": _SKILLS, "path": "packages/review", "ref": "review-v1.2.0"}
    assert world.locked()["lint"] == lint
    assert world.deployed("review") == "1.2.0"


@pytest.mark.parametrize(("prefix", "user"), [("v", False), ("", True), ("skills--v", False)])
def test_save_exact_skill(tmp_path, apm_binary_path, prefix, user):
    """P-INV-I2/I7: manifest, locked commit and deployed skill agree."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())
    project = isolated.work_root / "project"
    project.mkdir()
    source = LocalPackageFactory(isolated.package_root).create("skills")
    repo = factory.create("skills", source_tree=source.root)
    env = factory.url_rewrite_subprocess_env(repo, _SKILLS)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    root = Path(env["APM_HOME"]) if user else project
    deploy = Path(env["HOME"]) if user else project
    skill = deploy / ".claude/skills/find-skills/SKILL.md"
    commits = {}

    def publish(version):
        for name in ("find-skills", "other"):
            folder = repo.worktree / ".apm/skills" / name
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: Example skill.\n---\n{version}\n",
                encoding="utf-8",
            )
        commits[version] = factory.commit(repo, message=version)
        factory.tag(repo, prefix + version, commits[version], annotated=True)

    def install(selector, *extra):
        args = [
            "install",
            "git.example.test/acme/skills#" + selector,
            "--skill",
            "find-skills",
            "--save-exact",
            "--target",
            "claude",
            *extra,
        ]
        if user:
            args.append("-g")
        return runner.run(args, cwd=project, env=env, scenario_id="issue-1962")

    def check(version):
        (entry,) = load_yaml(root / "apm.yml")["dependencies"]["apm"]
        assert entry["ref"] == prefix + version
        assert entry["skills"] == ["find-skills"]
        (row,) = load_yaml(root / "apm.lock.yaml")["dependencies"]
        assert row["resolved_commit"] == commits[version].sha
        assert skill.read_text().strip().endswith(version)
        assert not (skill.parent.parent / "other").exists()

    publish("1.5.12")
    publish("2.0.0")
    publish("3.0.0-beta.1")
    _ok(install("^1.5.12"))
    check("1.5.12")
    publish("1.6.0")
    paths = (root / "apm.yml", root / "apm.lock.yaml", skill)
    before = [p.read_bytes() for p in paths]
    assert prefix + "1.6.0" in _ok(install("^1.5.12", "--dry-run"))
    assert [p.read_bytes() for p in paths] == before
    for extra in ("--frozen", "--refresh", "--update", "--only=mcp"):
        result = install("^1.5.12", extra)
        assert result.returncode != 0 and "--save-exact" in result.stderr
    result = install("^1.5.12", "--skill", "missing")
    assert result.returncode != 0, result.stdout
    for selector in ("^9.0.0", "main"):
        result = install(selector)
        assert result.returncode != 0, result.stdout
    assert [p.read_bytes() for p in paths] == before
    repeat = _ok(install("^1.5.12"))
    assert f"#^1.5.12 -> {prefix}1.6.0" in repeat, repeat
    check("1.6.0")
    if not prefix:
        factory.tag(repo, "v1.6.0", commits["2.0.0"])
        _ok(install("1.5.12"))
        check("1.5.12")
    _ok(install(prefix + "1.6.0"))
    check("1.6.0")
    if not prefix:
        factory.tag(repo, "v2.0.0", commits["2.0.0"])
        prefix = "v"
    _ok(install(">=1.5.12"))
    check("2.0.0")
    before = [p.read_bytes() for p in paths]
    repo.origin.rename(repo.origin.with_name("unavailable.git"))
    result = install(">=1.5.12")
    assert result.returncode != 0, result.stdout
    assert [p.read_bytes() for p in paths] == before


@pytest.mark.parametrize(
    ("alias", "reset"),
    [(None, False), ("review-alias", False), pytest.param("review-alias", True, id="reset")],
)
def test_save_exact_existing_git_default_registry(tmp_path, apm_binary_path, alias, reset):
    world = _World(tmp_path, apm_binary_path)
    path = world.project / "apm.yml"
    data = load_yaml(path)
    entry = data["dependencies"]["apm"][0]
    selector = _REVIEW
    if alias:
        entry["alias"] = alias
        entry["skills"] = ["review"]
    else:
        selector = "git.example.test/acme/skills"
        entry = selector + "#1.0.x"
        repo = world.repos["review"]
        for version in ("1.0.0", "1.2.0"):
            _release(repo.worktree, "review", version)
            skill = repo.worktree / ".apm/skills/review"
            skill.mkdir(parents=True, exist_ok=True)
            (skill / "SKILL.md").write_bytes(
                (repo.worktree / "packages/review/.apm/skills/review/SKILL.md").read_bytes()
            )
            commit = world.repositories.commit(repo, message=version)
            world.repositories.tag(repo, "v" + version, commit)
    data["dependencies"]["apm"] = [entry]
    dump_yaml(data, path)
    _ok(world.apm(*_INSTALL))
    _ok(world.apm("experimental", "enable", "registries"))
    data["registries"] = {"default": "corp", "corp": {"url": "https://registry.example.test/apm"}}
    dump_yaml(data, path)
    if alias:
        extra = world.repos["review"].worktree / "packages/review/.apm/skills/extra"
        extra.mkdir(parents=True)
        (extra / "SKILL.md").write_text(
            "---\nname: extra\ndescription: Extra skill.\n---\nExtra content\n", encoding="utf-8"
        )
        world.publish_review("1.2.0")
    skills = ("--skill", "*" if reset else "extra") if alias else ()
    _ok(world.apm(*_INSTALL, selector + "#~1.2.0", "--save-exact", *skills))
    (saved,) = load_yaml(path)["dependencies"]["apm"]
    assert saved["ref"] == ("review-v1.2.0" if alias else "v1.2.0")
    if reset:
        assert saved == {"git": _SKILLS, "path": "packages/review", "ref": "review-v1.2.0"}
        assert (world.project / ".claude/skills/extra/SKILL.md").is_file()
    else:
        assert saved.get("alias") == alias
    if alias and not reset:
        assert sorted(saved["skills"]) == ["extra", "review"]
        assert saved["path"] == "packages/review"
        assert (world.project / ".claude/skills/extra/SKILL.md").is_file()
    assert "git" in saved
    assert world.deployed("review") == "1.2.0"
