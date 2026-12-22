"""``apm install owner/repo#<version> --skill <name>`` through a default registry.

The skill pin is saved as an object entry. It was saved as ``git:``, so the install
left the default registry and contacted the Git host instead.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_registry_redirect_origin_lifecycle import (
    BASE,
    REGISTRY_HOST,
    RegistryGateway,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.git_link_fixture import tree_bytes
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_package import LocalPackageFactory
from tests.utils.local_package_registry import flat_registry_archive
from tests.utils.local_scripted_https_proxy import ScriptedHttpsProxy, local_scripted_https_proxy

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-consumer-manifest-rewrite"),
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI required"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only fixture"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)


class _World:
    """A consumer whose only reachable host is the default registry."""

    def __init__(self, tmp_path: Path, binary: Path, package: str) -> None:
        self.package = package
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "pin", base_env=dict(os.environ))
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
        self.gateway = RegistryGateway()
        files = [("apm.yml", "name: skills\nversion: 1.0.0\ndescription: fixture\n")]
        for name in ("alpha", "beta", "gamma"):
            body = f"---\nname: {name}\ndescription: {name}\n---\n{name}\n"
            files.append((f"skills/{name}/SKILL.md", body))
        self.gateway.registry.seed(package, "1.0.0", flat_registry_archive(files))
        self.policy = self.isolated.work_root / "org-policy.yml"
        self.policy.write_text(_POLICY, encoding="ascii")
        self.project = self.isolated.work_root / "consumer"
        self.project.mkdir()
        dump_yaml(
            {
                "name": "consumer",
                "version": "0.0.0",
                "targets": ["claude"],
                "registries": {
                    "fixture": {"url": f"https://{REGISTRY_HOST}{BASE}"},
                    "default": "fixture",
                },
                "dependencies": {"apm": []},
            },
            self.project / "apm.yml",
        )

    @contextlib.contextmanager
    def serve(self, **extra_env: str) -> Iterator[ScriptedHttpsProxy]:
        with local_scripted_https_proxy(
            self.isolated.root / "tls", {REGISTRY_HOST: self.gateway.handle}
        ) as proxy:
            self.env = proxy.child_environment(self.isolated.subprocess_env())
            self.env.update(APM_NON_INTERACTIVE="1", **extra_env)
            self.run("experimental", "enable", "registries")
            proxy.clear()  # that first command ran APM's daily version check
            yield proxy

    def run(self, *args: str) -> None:
        result = self.runner.run(args, scenario_id=args[0], cwd=self.project, env=self.env)
        output = f"{result.stdout}\n{result.stderr}"
        assert result.returncode == 0, output
        assert output.isascii(), output

    def install(self, *args: str) -> None:
        self.run("install", "--policy", str(self.policy), *args)

    def declared(self) -> list:
        return load_yaml(self.project / "apm.yml")["dependencies"]["apm"]

    def locked(self) -> LockedDependency:
        rows = LockFile.read(self.project / "apm.lock.yaml").get_all_dependencies()
        assert len(rows) == 1
        return rows[0]

    def deployed(self) -> set[str]:
        return {path.name for path in (self.project / ".claude" / "skills").iterdir()}


def _assert_only_the_registry_was_contacted(world: _World, proxy: ScriptedHttpsProxy) -> None:
    """The proxy records every host asked for, refused CONNECTs included."""
    assert {request.host for request in proxy.observations} == {REGISTRY_HOST}
    download = world.gateway.registry.download_path(world.package, "1.0.0")
    assert download in {request.path for request in proxy.requests_to(REGISTRY_HOST)}


@pytest.mark.parametrize(
    ("package", "extra_env"),
    [("acme/skills", {}), ("Acme/Skills", {"GITHUB_HOST": "ghes.corp.test"})],
    ids=["github", "mixed-case-enterprise-host"],
)
def test_skill_pins_install_from_the_default_registry(
    tmp_path: Path, apm_binary_path: Path, package: str, extra_env: dict[str, str]
) -> None:
    """A new pin, its repeat, an added pin and a frozen replay stay on the registry."""
    world = _World(tmp_path, apm_binary_path, package)
    request = f"{package}#^1.0.0"

    with world.serve(**extra_env) as proxy:
        world.install(request, "--skill", "alpha")
        assert world.declared() == [{"id": package, "version": "^1.0.0", "skills": ["alpha"]}]
        assert world.deployed() == {"alpha"}
        _assert_only_the_registry_was_contacted(world, proxy)

        before = tree_bytes(world.project)
        world.install(request, "--skill", "alpha")
        assert tree_bytes(world.project) == before

        world.install(request, "--skill", "beta")
        world.install("--frozen")
        _assert_only_the_registry_was_contacted(world, proxy)

    assert world.declared() == [{"id": package, "version": "^1.0.0", "skills": ["alpha", "beta"]}]
    locked = world.locked()
    assert locked.source == "registry"
    assert locked.skill_subset == ["alpha", "beta"]
    assert world.deployed() == {"alpha", "beta"}


def test_control_the_install_without_a_skill_pin_is_unchanged(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: without ``--skill`` the entry stays a shorthand and every skill deploys."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")

    with world.serve() as proxy:
        world.install("acme/skills#^1.0.0")
        _assert_only_the_registry_was_contacted(world, proxy)

    assert world.declared() == ["acme/skills#^1.0.0"]
    locked = world.locked()
    assert (locked.source, locked.version, locked.skill_subset) == ("registry", "1.0.0", [])
    assert world.deployed() == {"alpha", "beta", "gamma"}


def test_control_without_a_default_registry_a_skill_pin_stays_on_git(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: with no default registry, ``--skill`` resolves from Git, as before: a
    ``git:`` entry and a Git lock row."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "git", base_env=dict(os.environ))
    sources = LocalPackageFactory(isolated.package_root)
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())
    package = sources.create("skills", version="1.0.0")
    for name in ("alpha", "beta"):
        sources.add_skill(package, name, f"---\nname: {name}\ndescription: {name}\n---\n{name}\n")
    repo = repos.create("skills", source_tree=package.root)
    repos.tag(repo, "v1.0.0", repos.commit(repo, message="seed"))
    repos.install_url_rewrite(repo, "https://github.com/acme/skills")
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    project = isolated.work_root / "consumer"
    project.mkdir()
    (project / ".claude").mkdir()
    dump_yaml(
        {
            "name": "consumer",
            "version": "0.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": []},
        },
        project / "apm.yml",
    )
    env = isolated.subprocess_env()
    env["APM_NON_INTERACTIVE"] = "1"
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    result = runner.run(
        ("install", "--policy", str(policy), "acme/skills#^1.0.0", "--skill", "alpha"),
        cwd=project,
        env=env,
        scenario_id="install",
    )

    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, output
    assert output.isascii(), output
    (entry,) = load_yaml(project / "apm.yml")["dependencies"]["apm"]
    assert isinstance(entry, dict) and "git" in entry and "id" not in entry, entry
    (locked,) = LockFile.read(project / "apm.lock.yaml").get_all_dependencies()
    assert locked.source != "registry", output
    assert {p.name for p in (project / ".claude" / "skills").iterdir()} == {"alpha"}


@pytest.mark.parametrize(
    ("skill", "ref", "expected"),
    [("*", "1.0.0", None), ("beta", "1.0.0", ["alpha", "beta"]), ("*", "2.0.0", None)],
    ids=["reset", "named", "reset-upgrade"],
)
def test_skill_requests_keep_an_explicit_git_entry_on_git(
    tmp_path: Path, apm_binary_path: Path, skill: str, ref: str, expected: list[str] | None
) -> None:
    """#7645: under a default registry, ``--skill '*'`` and a named ``--skill`` leave an
    explicit ``git:`` entry on Git: no registry download, a Git lock row."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    sources = LocalPackageFactory(world.isolated.package_root)
    repos = LocalGitRepositoryFactory(
        world.isolated.repository_root, env=world.isolated.subprocess_env()
    )
    package = sources.create("skills", version="1.0.0")
    for name in ("alpha", "beta", "gamma"):
        sources.add_skill(package, name, f"---\nname: {name}\ndescription: git\n---\n{name}\n")
    repo = repos.create("skills", source_tree=package.root)
    repos.tag(repo, "1.0.0", repos.commit(repo, message="seed"))
    sources.add_skill(package, "delta", "---\nname: delta\ndescription: git\n---\ndelta\n")
    shutil.copytree(package.root, repo.worktree, dirs_exist_ok=True)
    repos.tag(repo, "2.0.0", repos.commit(repo, message="add delta"))
    repos.install_url_rewrite(repo, "https://github.com/acme/skills")
    declared = {"git": "acme/skills", "ref": "1.0.0", "skills": ["alpha"]}
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = [declared]
    dump_yaml(manifest, world.project / "apm.yml")

    with world.serve() as proxy:
        world.install()
        assert world.deployed() == {"alpha"}
        proxy.clear()
        world.install(f"acme/skills#{ref}", "--skill", skill)
        fetched = {request.path for request in proxy.requests_to(REGISTRY_HOST)}
        assert not fetched, fetched  # the registry is never asked

    entry = {"git": "acme/skills", "ref": ref}
    declared_now = load_yaml(world.project / "apm.yml")["dependencies"]["apm"]
    assert declared_now == [entry if expected is None else {**entry, "skills": expected}]
    locked = world.locked()
    assert locked.source != "registry"
    assert locked.resolved_ref == ref
    every = {"alpha", "beta", "gamma"} | ({"delta"} if ref == "2.0.0" else set())
    assert world.deployed() == (every if expected is None else {"alpha", "beta"})
