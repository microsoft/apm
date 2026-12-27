"""``apm install <pkg>`` without a version, when a default registry is set (#7646)."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_registry_redirect_origin_lifecycle import REGISTRY_HOST
from tests.integration.test_registry_skill_pin_lifecycle import _World
from tests.utils.git_link_fixture import tree_bytes
from tests.utils.local_git_repository import LocalGitRepository, LocalGitRepositoryFactory
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-consumer-manifest-rewrite"),
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI required"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only fixture"),
]

_URL = "https://github.com/acme/skills"
_ID = {"id": "acme/skills", "version": "^1.0.0", "alias": "kit", "targets": ["claude"]}


def _declare(world: _World, entry: dict) -> None:
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = [entry]
    dump_yaml(manifest, world.project / "apm.yml")


def _git_copy(world: _World) -> tuple[LocalGitRepository, LocalGitRepositoryFactory]:
    """Publish acme/skills on Git too, with skills the registry copy does not hold."""
    env = world.isolated.subprocess_env()
    sources = LocalPackageFactory(world.isolated.package_root)
    package = sources.create("skills", version="1.0.0")
    for name in ("git-one", "git-two"):
        sources.add_skill(package, name, f"---\nname: {name}\ndescription: {name}\n---\n{name}\n")
    repos = LocalGitRepositoryFactory(world.isolated.repository_root, env=env)
    repo = repos.create("skills", source_tree=package.root)
    repos.tag(repo, "1.0.0", repos.commit(repo, message="seed"))
    repos.install_url_rewrite(repo, _URL)
    return repo, repos


@pytest.mark.parametrize(
    ("package", "entry", "pinned", "extra_env"),
    [
        ("acme/skills", {**_ID, "skills": ["alpha"]}, {**_ID, "skills": ["alpha", "beta"]}, {}),
        (
            "acme/skills",
            "acme/skills#^1.0.0",
            {"id": "acme/skills", "version": "^1.0.0", "skills": ["beta"]},
            {},
        ),
        (
            "Acme/Skills",
            {**_ID, "id": "Acme/Skills", "skills": ["alpha"]},
            {**_ID, "id": "Acme/Skills", "skills": ["alpha", "beta"]},
            {"GITHUB_HOST": "ghes.corp.test"},
        ),
    ],
    ids=["object", "shorthand", "mixed-case-enterprise-host"],
)
def test_a_bare_request_uses_the_declared_entry(
    tmp_path: Path, apm_binary_path: Path, package: str, entry, pinned: dict, extra_env: dict
) -> None:
    world = _World(tmp_path, apm_binary_path, package)
    _declare(world, entry)

    with world.serve(**extra_env) as proxy:
        world.install()
        before = tree_bytes(world.project)
        world.install(package)
        assert tree_bytes(world.project) == before

        world.install(package, "--skill", "beta")
        world.install("--frozen")
        assert {request.host for request in proxy.observations} == {REGISTRY_HOST}

    assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [pinned]
    assert world.deployed() == set(pinned["skills"])
    assert (world.locked().source, world.locked().version) == ("registry", "1.0.0")


@pytest.mark.parametrize("args", [(), ("--skill", "*")], ids=["bare", "reset"])
@pytest.mark.parametrize("section", ["dependencies", "devDependencies"])
@pytest.mark.parametrize(
    "entry",
    ["Acme/Skills#1.0.0", {"id": "Acme/Skills", "version": "1.0.0"}],
    ids=["shorthand", "object"],
)
def test_a_first_install_by_name_finds_a_mixed_case_declaration(
    tmp_path: Path, apm_binary_path: Path, entry, section: str, args: tuple[str, ...]
) -> None:
    """The registry folds the casing an enterprise host keeps; the request still
    finds the declaration in either section and installs it."""
    world = _World(tmp_path, apm_binary_path, "Acme/Skills")
    manifest = load_yaml(world.project / "apm.yml")
    manifest.setdefault(section, {})["apm"] = [entry]
    dump_yaml(manifest, world.project / "apm.yml")

    with world.serve(GITHUB_HOST="ghes.corp.test"):
        world.install("Acme/Skills", *args)

    assert load_yaml(world.project / "apm.yml") == manifest
    assert world.deployed() == {"alpha", "beta", "gamma"}
    assert (world.locked().source, world.locked().version) == ("registry", "1.0.0")


def test_a_bare_request_keeps_a_git_entry_on_git(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    _git_copy(world)
    entry = {"git": _URL, "ref": "1.0.0", "alias": "kit", "skills": ["git-one"]}
    _declare(world, entry)

    with world.serve() as proxy:
        world.install()
        before = tree_bytes(world.project)
        world.install("acme/skills")
        assert tree_bytes(world.project) == before

        world.install("acme/skills", "--skill", "git-two")
        assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [
            {**entry, "skills": ["git-one", "git-two"]}
        ]
        assert world.deployed() == {"git-one", "git-two"}

        world.install("acme/skills", "--skill", "*")
        world.install("--frozen")
        assert not proxy.requests_to(REGISTRY_HOST)

    assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [
        {"git": _URL, "ref": "1.0.0"}
    ]
    assert world.locked().source != "registry"


@pytest.mark.parametrize(
    ("skill", "pinned"),
    [("beta", {"skills": ["alpha", "beta"]}), ("*", {})],
    ids=["named", "reset"],
)
@pytest.mark.parametrize("package", ["acme/team/skills", "Acme/Team/Skills"])
def test_a_request_keeps_a_registry_id_of_three_segments(
    tmp_path: Path, apm_binary_path: Path, package: str, skill: str, pinned: dict
) -> None:
    """The request alone reads as ``acme/team`` plus the path ``skills``, another package.

    A path keeps its casing and an ``id:`` folds it, so the mixed case must match too.
    """
    world = _World(tmp_path, apm_binary_path, package)
    entry = {"id": package, "version": "1.0.0"}
    _declare(world, {**entry, "skills": ["alpha"]})

    with world.serve():
        world.install(package)
        assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [
            {**entry, "skills": ["alpha"]}
        ]
        world.install(package, "--skill", skill)
        assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [{**entry, **pinned}]
        world.install("--frozen")

    assert world.locked().repo_url.lower() == "acme/team/skills"
    assert world.deployed() == set(pinned.get("skills", ("alpha", "beta", "gamma")))


def test_a_bare_request_checks_a_git_entry_at_its_declared_ref(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The declared path is gone from the default branch, but not from the declared ref."""
    world = _World(tmp_path, apm_binary_path, "acme/other")
    repo, repos = _git_copy(world)
    shutil.rmtree(repo.worktree / "skills" / "git-one")
    repos.commit(repo, message="retire")
    entry = {"git": _URL, "path": "skills/git-one", "ref": "1.0.0"}
    _declare(world, entry)

    with world.serve() as proxy:
        world.install()
        before = tree_bytes(world.project)
        world.install("acme/skills/skills/git-one")
        assert tree_bytes(world.project) == before
        assert not proxy.requests_to(REGISTRY_HOST)

    assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [entry]


@pytest.mark.parametrize("extra", [(), ("--skill", "alpha")], ids=["bare", "skill"])
def test_an_undeclared_package_still_needs_a_version(
    tmp_path: Path, apm_binary_path: Path, extra: tuple[str, ...]
) -> None:
    world = _World(tmp_path, apm_binary_path, "acme/skills")

    with world.serve() as proxy:
        before = tree_bytes(world.project)
        result = world.runner.run(
            ("install", "--policy", str(world.policy), "acme/skills", *extra),
            scenario_id="undeclared",
            cwd=world.project,
            env=world.env,
        )
        assert not proxy.requests_to(REGISTRY_HOST)

    assert result.returncode == 1
    assert "version selector required" in result.stdout + result.stderr
    assert tree_bytes(world.project) == before


def test_a_skill_request_never_moves_a_registry_package_to_git(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An ``id:`` entry cannot name another host, so the request is refused."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    _declare(world, "gitlab.com/acme/skills#1.0.0")

    with world.serve() as proxy:
        world.install()
        before = tree_bytes(world.project)
        world.install("gitlab.com/acme/skills")
        result = world.runner.run(
            ("install", "--policy", str(world.policy), "gitlab.com/acme/skills", "--skill", "beta"),
            scenario_id="other-host",
            cwd=world.project,
            env=world.env,
        )
        assert {request.host for request in proxy.observations} == {REGISTRY_HOST}

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "a skill selection cannot keep its host" in output
    assert tree_bytes(world.project) == before


def test_a_bare_reset_matches_a_versioned_one(tmp_path: Path, apm_binary_path: Path) -> None:
    """``--skill '*'`` keeps the declared version and source, and resets the rest."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    _declare(world, {**_ID, "skills": ["alpha"]})

    with world.serve():
        world.install()
        world.install("acme/skills", "--skill", "*")
        world.install("--frozen")
        bare = load_yaml(world.project / "apm.yml")["dependencies"]["apm"]
        assert world.locked().source == "registry"

        _declare(world, {**_ID, "skills": ["alpha"]})
        world.install("acme/skills#^1.0.0", "--skill", "*")

    assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == bare
    assert bare == [{"id": "acme/skills", "version": "^1.0.0"}]
    assert world.deployed() == {"alpha", "beta", "gamma"}
