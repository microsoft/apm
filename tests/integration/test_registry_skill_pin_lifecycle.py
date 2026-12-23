"""``apm install owner/repo#<version> --skill <name>`` through a default registry.

The skill pin is saved as an object entry. It was saved as ``git:``, so the install
left the default registry and contacted the Git host instead. Under that registry,
sources it does not claim (a catalog plugin with an absolute Git source, a local path,
an ``http://`` URL, a user-scope ``git:`` entry) keep their own form and lock row.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlparse

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_registry_redirect_origin_lifecycle import (
    BASE,
    REGISTRY_HOST,
    RegistryGateway,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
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
        self.archive = flat_registry_archive(files)
        self.gateway.registry.seed(package, "1.0.0", self.archive)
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
    def serve(self, *, registries: bool = True, **extra_env: str) -> Iterator[ScriptedHttpsProxy]:
        with local_scripted_https_proxy(
            self.isolated.root / "tls", {REGISTRY_HOST: self.gateway.handle}
        ) as proxy:
            self.env = proxy.child_environment(self.isolated.subprocess_env())
            self.env.update(APM_NON_INTERACTIVE="1", **extra_env)
            if registries:
                self.run("experimental", "enable", "registries")
            proxy.clear()  # that first command ran APM's daily version check
            yield proxy

    def attempt(self, *args: str) -> CommandResult:
        return self.runner.run(args, scenario_id=args[0], cwd=self.project, env=self.env)

    def run(self, *args: str) -> None:
        result = self.attempt(*args)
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


@pytest.mark.parametrize(
    "extra",
    [{"alias": "kit", "targets": ["claude"]}, {}],
    ids=["alias-targets", "control-plain"],
)
def test_named_skill_keeps_the_declared_registry_entry_fields(
    tmp_path: Path, apm_binary_path: Path, extra: dict
) -> None:
    """A named ``--skill`` on a declared registry ``id:`` entry keeps alias and
    targets and only grows ``skills``; the lock row stays a registry row either way."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    declared = {"id": "acme/skills", "version": "^1.0.0", **extra, "skills": ["alpha"]}
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = [declared]
    dump_yaml(manifest, world.project / "apm.yml")

    with world.serve() as proxy:
        world.install()
        result = world.attempt(
            "install", "--policy", str(world.policy), "acme/skills#^1.0.0", "--skill", "beta"
        )
        assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
        _assert_only_the_registry_was_contacted(world, proxy)

    assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [
        {**declared, "skills": ["alpha", "beta"]}
    ]
    (locked,) = LockFile.read(world.project / "apm.lock.yaml").get_all_dependencies()
    assert locked.source == "registry"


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


def _git_skill(name: str, tag: str = "1.0.0") -> str:
    body = name if tag == "1.0.0" else f"{name} {tag}"
    return f"---\nname: {name}\ndescription: git\n---\n{body}\n"


def _git_source(
    world: _World,
    owner: str,
    name: str,
    *,
    remotes: tuple[str, ...] = (),
    tags: tuple[str, ...] = ("1.0.0",),
    skills: tuple[str, ...] = ("alpha", "beta", "gamma"),
) -> str:
    """Serve ``https://github.com/<owner>/<name>`` from a local Git origin, one commit
    per tag (each later tag rewrites every SKILL.md); *remotes* routes further URLs to
    the same origin. Returns the first tag's commit."""
    sources = LocalPackageFactory(world.isolated.package_root)
    repos = LocalGitRepositoryFactory(
        world.isolated.repository_root, env=world.isolated.subprocess_env()
    )
    package = sources.create(name, version="1.0.0")
    for skill in skills:
        sources.add_skill(package, skill, _git_skill(skill))
    repo = repos.create(name, source_tree=package.root)
    commit = repos.commit(repo, message="seed")
    repos.tag(repo, tags[0], commit)
    for tag in tags[1:]:
        for skill in skills:
            path = repo.worktree / "skills" / skill / "SKILL.md"
            path.write_text(_git_skill(skill, tag), encoding="utf-8")
        repos.tag(repo, tag, repos.commit(repo, message=tag))
    for remote in (f"https://github.com/{owner}/{name}", *remotes):
        repos.install_url_rewrite(repo, remote)
    return commit.sha


def test_dev_skill_pin_reuses_the_dev_declaration_in_another_casing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``--skill --dev`` in another casing on the GitHub host updates the declared
    devDependencies entry: no second entry, no prod entry, the lock row stays a dev
    registry row and the registry archive is not fetched again."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    # The fixture registry matches names exactly; a real registry folds casing.
    archive = world.gateway.registry.download_path("acme/skills", "1.0.0")
    world.gateway.registry.seed("Acme/Skills", "1.0.0", world.archive)
    manifest = load_yaml(world.project / "apm.yml")
    manifest["devDependencies"] = {"apm": ["Acme/Skills#1.0.0"]}
    dump_yaml(manifest, world.project / "apm.yml")
    downloads = {archive, world.gateway.registry.download_path("Acme/Skills", "1.0.0")}

    with world.serve() as proxy:
        world.install()
        before = LockFile.read(world.project / "apm.lock.yaml").get_all_dependencies()
        proxy.clear()
        world.install("acme/skills#1.0.0", "--skill", "alpha", "--dev")
        fetched = [r.path for r in proxy.requests_to(REGISTRY_HOST) if r.path in downloads]

    data = load_yaml(world.project / "apm.yml")
    assert data["dependencies"]["apm"] == []
    assert data["devDependencies"]["apm"] == [
        {"id": "acme/skills", "version": "1.0.0", "skills": ["alpha"]}
    ]
    rows = LockFile.read(world.project / "apm.lock.yaml").get_all_dependencies()
    assert [(row.source, row.is_dev) for row in before] == [("registry", True)]
    assert [(row.source, row.is_dev, row.skill_subset) for row in rows] == [
        ("registry", True, ["alpha"])
    ]
    assert fetched == [], fetched


def test_catalog_plugin_with_an_absolute_git_source_stays_on_git(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``tool@catalog --skill`` on a plugin whose source is an absolute ``owner/repo``
    ref writes a ``git:`` entry and a Git lock row; the registry is never asked."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    sha = _git_source(world, "acme", "tool")
    catalog = world.isolated.root / "catalog"
    catalog.mkdir()
    plugin = {
        "name": "tool",
        "description": "tool",
        "source": {"source": "github", "repo": "acme/tool", "ref": "1.0.0"},
    }
    (catalog / "marketplace.json").write_text(
        json.dumps({"name": "catalog", "plugins": [plugin]}), encoding="utf-8"
    )

    with world.serve() as proxy:
        world.run("marketplace", "add", str(catalog), "--name", "catalog")
        proxy.clear()
        world.install("tool@catalog", "--skill", "alpha")
        fetched = proxy.requests_to(REGISTRY_HOST)

    text = (world.project / "apm.yml").read_text(encoding="utf-8")
    assert "id:" not in text, text
    assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [
        {"git": "acme/tool", "ref": "1.0.0", "skills": ["alpha"]}
    ], text
    (locked,) = LockFile.read(world.project / "apm.lock.yaml").get_all_dependencies()
    assert (locked.source, locked.resolved_commit, locked.discovered_via) == (
        None,
        sha,
        "catalog",
    )
    assert fetched == (), fetched
    assert world.deployed() == {"alpha"}


def test_local_path_skill_pin_writes_a_path_entry_and_a_local_lock_row(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``install ./pkg --skill alpha`` under a default registry writes the local path
    form and a local lock row; the registry is never asked."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    sources = LocalPackageFactory(world.project)
    package = sources.create("pkg", version="1.0.0")
    for skill in ("alpha", "beta"):
        sources.add_skill(package, skill, f"---\nname: {skill}\ndescription: local\n---\n{skill}\n")

    with world.serve() as proxy:
        world.install("./pkg", "--skill", "alpha")
        fetched = proxy.requests_to(REGISTRY_HOST)

    assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [
        {"path": "./pkg", "skills": ["alpha"]}
    ]
    (locked,) = LockFile.read(world.project / "apm.lock.yaml").get_all_dependencies()
    assert (locked.source, locked.local_path) == ("local", "./pkg")
    assert fetched == (), fetched
    assert world.deployed() == {"alpha"}


def test_insecure_url_skill_pin_is_refused_without_allow_insecure(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An ``http://`` request with ``--skill`` and no ``--allow-insecure`` is refused
    before any download; apm.yml stays byte-equal and the registry is never asked."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    before = (world.project / "apm.yml").read_bytes()

    with world.serve() as proxy:
        result = world.attempt(
            "install",
            "--policy",
            str(world.policy),
            "http://git.corp.test/acme/skills#1.0.0",
            "--skill",
            "alpha",
        )
        fetched = proxy.requests_to(REGISTRY_HOST)

    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 1, output
    lines = output.splitlines()
    (refusal,) = [line for line in lines if line.endswith(" -- HTTP dependency (unencrypted)")]
    assert refusal.startswith("[x] "), output
    url = urlparse(refusal[len("[x] ") : -len(" -- HTTP dependency (unencrypted)")])
    assert (url.scheme, url.hostname, url.path, url.fragment) == (
        "http",
        "git.corp.test",
        "/acme/skills",
        "1.0.0",
    ), output
    at = lines.index(refusal)
    assert lines[at + 1 : at + 5] == [
        "To install:",
        "  1. Set allow_insecure: true on the dep in apm.yml",
        "  2. Pass --allow-insecure to apm install",
        "All packages failed validation. Nothing to install.",
    ], output
    assert (world.project / "apm.yml").read_bytes() == before
    assert fetched == (), fetched


def test_user_scope_skill_pin_keeps_the_declared_git_fields(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``install -g <pkg>#1.0.0 --skill beta`` on a user ``git:`` declaration keeps
    ref, alias and targets, adds the skill and locks a Git row; no registry request."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    sha = _git_source(world, "acme", "skills")
    declared = {
        "git": "acme/skills",
        "ref": "1.0.0",
        "alias": "kc",
        "targets": ["claude"],
        "skills": ["alpha"],
    }
    user_manifest = world.isolated.config_root / "apm.yml"
    dump_yaml(
        {
            "name": "user",
            "version": "0.0.0",
            "targets": ["claude"],
            "registries": load_yaml(world.project / "apm.yml")["registries"],
            "dependencies": {"apm": [declared]},
        },
        user_manifest,
    )
    (world.isolated.home / ".claude").mkdir()

    with world.serve() as proxy:
        # --policy is refused at user scope; -g reads the user policy chain.
        world.run("install", "-g", "acme/skills#1.0.0", "--skill", "beta")
        fetched = proxy.requests_to(REGISTRY_HOST)

    text = user_manifest.read_text(encoding="utf-8")
    assert "id:" not in text, text
    assert load_yaml(user_manifest)["dependencies"]["apm"] == [
        {**declared, "skills": ["alpha", "beta"]}
    ], text
    lock = world.isolated.config_root / "apm.lock.yaml"
    (locked,) = LockFile.read(lock).get_all_dependencies()
    assert (locked.source, locked.resolved_commit) == (None, sha)
    assert fetched == (), fetched


_GHES = "ghes.corp.test"
_CASINGS = ("acme/skills", "Acme/skills", "acme/Skills", "Acme/Skills")
_ALL = frozenset({"alpha", "beta", "gamma"})


def _share_git_rewrites(world: _World) -> None:
    """Auth-bearing Git calls replace GIT_CONFIG_GLOBAL; HOME's config keeps the rewrites."""
    fixture = Path(world.isolated.process_environment["GIT_CONFIG_GLOBAL"])
    home = world.isolated.home / ".gitconfig"
    home.write_text(
        home.read_text(encoding="utf-8") + fixture.read_text(encoding="utf-8"), encoding="utf-8"
    )


def _casing_world(tmp_path: Path, binary: Path, *, registries: bool, sections: dict) -> _World:
    """A registry and a Git origin (tags 1.0.0 and 2.0.0) that serve acme/skills under
    every owner/repo casing, on github.com and on the enterprise host, in any host case."""
    world = _World(tmp_path, binary, "acme/skills")
    for name in _CASINGS[1:]:  # the fixture registry matches names exactly
        world.gateway.registry.seed(name, "1.0.0", world.archive)
    hosts = ("github.com", "GITHUB.COM", _GHES, _GHES.upper())
    remotes = tuple(f"https://{host}/{repo}" for host in hosts for repo in _CASINGS)
    _git_source(world, "acme", "skills", remotes=remotes, tags=("1.0.0", "2.0.0"))
    _share_git_rewrites(world)
    manifest = load_yaml(world.project / "apm.yml")
    if not registries:
        del manifest["registries"]
    manifest.update(sections)
    dump_yaml(manifest, world.project / "apm.yml")
    return world


def _state(world: _World) -> dict:
    """apm.yml entries, lock rows with their key fields, deployed SKILL.md text, bytes."""
    manifest_path = world.project / "apm.yml"
    lock_path = world.project / "apm.lock.yaml"
    manifest = load_yaml(manifest_path)
    lock = LockFile.read(lock_path) if lock_path.exists() else None
    skills_root = world.project / ".claude" / "skills"
    return {
        "entries": {
            section: (manifest.get(section) or {}).get("apm", [])
            for section in ("dependencies", "devDependencies")
        },
        "lock": [
            {
                "key": key,
                "repo_url": row.repo_url,
                "host": row.host,
                "source": row.source,
                "resolved_ref": row.resolved_ref,
                "skill_subset": row.skill_subset,
            }
            for key, row in (lock.dependencies.items() if lock else ())
        ],
        "deployed": {
            path.parent.name: path.read_text(encoding="utf-8")
            for path in sorted(skills_root.glob("*/SKILL.md"))
        },
        "apm_yml": manifest_path.read_bytes(),
        "lock_bytes": lock_path.read_bytes() if lock_path.exists() else b"",
    }


def _drive(
    world: _World, request: tuple[str, ...], *, registries: bool, github_host: str | None
) -> list[tuple[CommandResult, dict]]:
    """Converge the declared state, run *request*, then a plain install; snapshot each."""
    env = {"GITHUB_HOST": github_host} if github_host else {}
    steps = []
    with world.serve(registries=registries, **env):
        for args in ((), request, ()):
            result = world.attempt("install", "--policy", str(world.policy), *args)
            steps.append((result, _state(world)))
    return steps


def _summary(row: str, steps: list[tuple[CommandResult, dict]]) -> str:
    """Print and return one JSON line per row, comparable across drivers."""
    line = "SKILL-PIN-CASING " + json.dumps(
        {
            "row": row,
            "binary": steps[0][0].command[0] if steps else "",
            "rc": [result.returncode for result, _ in steps],
            "steps": [
                {
                    "args": list(result.command[1:]),
                    "rc": result.returncode,
                    "notes": [
                        line.strip()
                        for line in f"{result.stdout}\n{result.stderr}".splitlines()
                        if line.strip().startswith(("[!]", "[x]", "[i]"))
                    ],
                    **{k: v for k, v in state.items() if k not in ("apm_yml", "lock_bytes")},
                }
                for result, state in steps
            ],
        },
        sort_keys=True,
    )
    print(line)
    return line


def _carries(row: dict, wanted: frozenset[str]) -> bool:
    """Whether a lock row deploys *wanted*: a reset row has no subset."""
    subset = set(row["skill_subset"] or ())
    return not subset if wanted == _ALL else wanted <= subset


_DECLARED_GIT = {"git": "acme/skills", "ref": "1.0.0", "skills": ["alpha"]}


@pytest.mark.parametrize(
    ("request_", "registries", "section", "outcome"),
    [
        (("Acme/Skills#1.0.0", "--skill", "beta"), True, "dependencies", "merged"),
        (("Acme/Skills#1.0.0", "--skill", "beta"), False, "dependencies", "invariant"),
        (("Acme/Skills#1.0.0", "--skill", "*"), True, "dependencies", "invariant"),
        (("Acme/Skills", "--skill", "beta"), True, "dependencies", "invariant"),
        (("Acme/Skills#2.0.0", "--skill", "beta"), True, "dependencies", "invariant"),
        ((f"{_GHES}/Acme/Skills#1.0.0", "--skill", "beta"), True, "dependencies", "invariant"),
        (("Acme/Skills#1.0.0", "--skill", "beta", "--dev"), True, "devDependencies", "invariant"),
        (("acme/skills#1.0.0", "--skill", "beta"), True, "dependencies", "merged"),
    ],
    ids=[
        "mixed-case-named",
        "mixed-case-named-registries-off",
        "mixed-case-reset",
        "mixed-case-no-ref",
        "mixed-case-new-ref",
        "mixed-case-explicit-host",
        "mixed-case-dev",
        "control-same-casing",
    ],
)
def test_enterprise_skill_pin_in_another_casing_never_skips_a_skill(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    apm_binary_path: Path,
    request_: tuple[str, ...],
    registries: bool,
    section: str,
    outcome: str,
) -> None:
    """Under ``GITHUB_HOST`` a ``--skill`` request in another casing than a declared
    ``git: acme/skills`` names that entry: a named skill merges into it as the same
    casing does (#7690; v1.0.0 refused). Every variant keeps the invariant: exit 0
    means the requested skill is on disk, in the lock and in exactly one apm.yml
    entry; any other exit leaves apm.yml and the lock byte-equal."""
    world = _casing_world(
        tmp_path,
        apm_binary_path,
        registries=registries,
        sections={section: {"apm": [dict(_DECLARED_GIT)]}},
    )

    steps = _drive(world, request_, registries=registries, github_host=_GHES)

    summary = _summary(request.node.callspec.id, steps)
    (converge, declared), (result, after), (plain, final) = steps
    wanted = _ALL if "*" in request_ else frozenset({"beta"})
    assert converge.returncode == 0, summary
    if outcome == "merged":
        assert result.returncode == 0, summary
        assert after["entries"]["dependencies"] == [
            {**_DECLARED_GIT, "skills": ["alpha", "beta"]}
        ], summary
        assert [(row["repo_url"], row["skill_subset"]) for row in after["lock"]] == [
            ("acme/skills", ["alpha", "beta"])
        ], summary
        assert after["lock"][0]["source"] != "registry", summary
        assert after["deployed"] == {name: _git_skill(name) for name in ("alpha", "beta")}
    elif result.returncode == 0:
        assert wanted <= set(after["deployed"]), summary
        assert sum(len(entries) for entries in after["entries"].values()) == 1, summary
        assert any(_carries(row, wanted) for row in after["lock"]), summary
    else:
        assert (after["apm_yml"], after["lock_bytes"]) == (
            declared["apm_yml"],
            declared["lock_bytes"],
        ), summary
    if plain.returncode == 0:
        assert sum(len(entries) for entries in final["entries"].values()) == 1, summary
        if result.returncode == 0:
            assert wanted <= set(final["deployed"]), summary
    else:
        assert (final["apm_yml"], final["lock_bytes"]) == (
            after["apm_yml"],
            after["lock_bytes"],
        ), summary


def _class_rows() -> list:
    """Entry form x request casing x GITHUB_HOST x registries x skill, plus single rows.
    Pruned: an ``id:`` entry without registries (it names no other source)."""
    rows = []
    for form in ("git-url", "git-short", "id", "string"):
        for registries in (True, False):
            if form == "id" and not registries:
                continue
            for github_host in (_GHES, None):
                host = github_host or "github.com"
                declared: object = {
                    "git-url": {"git": f"https://{host}/acme/skills", "ref": "1.0.0"},
                    "git-short": {"git": "acme/skills", "ref": "1.0.0"},
                    "id": {"id": "acme/skills", "version": "1.0.0"},
                    "string": "acme/skills#1.0.0",
                }[form]
                if isinstance(declared, dict):
                    declared = {**declared, "skills": ["alpha"]}
                prefix = f"{host}/" if form == "git-url" else ""
                for casing, spelled in (
                    ("same", f"{prefix}acme/skills"),
                    ("owner", f"{prefix}Acme/skills"),
                    ("repo", f"{prefix}acme/Skills"),
                    ("host", f"{host.upper()}/acme/skills"),
                ):
                    for skill in ("beta", "*"):
                        rows.append(
                            pytest.param(
                                "dependencies",
                                declared,
                                (f"{spelled}#1.0.0", "--skill", skill),
                                registries,
                                github_host,
                                id=(
                                    f"{form}-{'reg' if registries else 'noreg'}-"
                                    f"{'ghes' if github_host else 'github'}-{casing}-"
                                    f"{'named' if skill == 'beta' else 'reset'}"
                                ),
                            )
                        )
    for github_host in (_GHES, None):
        where = "ghes" if github_host else "github"
        for kind, section, request_ in (
            ("no-ref", "dependencies", ("Acme/skills", "--skill", "beta")),
            ("new-ref", "dependencies", ("Acme/skills#2.0.0", "--skill", "beta")),
            ("dev", "devDependencies", ("Acme/skills#1.0.0", "--skill", "beta", "--dev")),
        ):
            rows.append(
                pytest.param(
                    section,
                    dict(_DECLARED_GIT),
                    request_,
                    True,
                    github_host,
                    id=f"single-{kind}-{where}",
                )
            )
    return rows


@pytest.mark.parametrize(
    ("section", "declared", "request_", "registries", "github_host"), _class_rows()
)
def test_skill_pin_casing_class_table_keeps_the_invariant(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    apm_binary_path: Path,
    section: str,
    declared: object,
    request_: tuple[str, ...],
    registries: bool,
    github_host: str | None,
) -> None:
    """Class table: exit 0 means the requested skills are on disk, in the lock and in
    exactly one apm.yml entry, after the request and after a plain install; any other
    exit leaves apm.yml and the lock byte-equal. Each row prints its JSON summary
    (lock keys included) to compare the head engine with v1.0.0."""
    world = _casing_world(
        tmp_path, apm_binary_path, registries=registries, sections={section: {"apm": [declared]}}
    )

    steps = _drive(world, request_, registries=registries, github_host=github_host)

    summary = _summary(request.node.callspec.id, steps)
    (_, declared_state), (result, after), (plain, final) = steps
    wanted = _ALL if "*" in request_ else frozenset({"beta"})
    # rc 0 => on disk, in the lock, one entry; any other rc => byte-equal.
    unchanged = (after["apm_yml"], after["lock_bytes"]) == (
        declared_state["apm_yml"],
        declared_state["lock_bytes"],
    )
    assert result.returncode != 0 or wanted <= set(after["deployed"]), summary
    assert result.returncode != 0 or sum(map(len, after["entries"].values())) == 1, summary
    assert result.returncode != 0 or any(_carries(r, wanted) for r in after["lock"]), summary
    assert result.returncode == 0 or unchanged, summary
    kept = (final["apm_yml"], final["lock_bytes"]) == (after["apm_yml"], after["lock_bytes"])
    assert plain.returncode != 0 or sum(map(len, final["entries"].values())) == 1, summary
    kept_skills = wanted <= set(final["deployed"])
    assert plain.returncode != 0 or result.returncode != 0 or kept_skills, summary
    assert plain.returncode == 0 or kept, summary


@pytest.mark.parametrize(
    ("registries", "alias"),
    [
        pytest.param(True, False, id="reg"),
        pytest.param(False, False, id="noreg"),
        pytest.param(True, True, id="reg-alias"),
        pytest.param(False, True, id="noreg-alias"),
    ],
)
def test_two_repositories_differing_only_in_case_on_another_host_stay_two(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    apm_binary_path: Path,
    registries: bool,
    alias: bool,
) -> None:
    """On a non-GitHub host ``Acme/Skills`` and ``acme/skills`` are two packages: a
    ``--skill`` request on one keeps two entries and leaves the other as declared;
    any other exit leaves apm.yml and the lock byte-equal."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    _git_source(world, "acme", "skills", remotes=("https://gitlab.corp.test/acme/skills",))
    _git_source(
        world,
        "acme",
        "skills-upper",
        skills=("delta", "epsilon"),
        remotes=("https://gitlab.corp.test/Acme/Skills",),
    )
    _share_git_rewrites(world)
    upper = {"git": "https://gitlab.corp.test/Acme/Skills", "ref": "1.0.0", "skills": ["delta"]}
    if alias:  # both would install to apm_modules/acme/skills otherwise
        upper["alias"] = "acme-skills-upper"
    lower = {"git": "https://gitlab.corp.test/acme/skills", "ref": "1.0.0", "skills": ["alpha"]}
    manifest = load_yaml(world.project / "apm.yml")
    if not registries:
        del manifest["registries"]
    manifest["dependencies"]["apm"] = [dict(upper), dict(lower)]
    dump_yaml(manifest, world.project / "apm.yml")

    steps = _drive(
        world,
        ("gitlab.corp.test/acme/skills#1.0.0", "--skill", "beta"),
        registries=registries,
        github_host=None,
    )

    summary = _summary(request.node.callspec.id, steps)
    (setup, declared_state), (result, after), (plain, final) = steps
    entries = after["entries"]["dependencies"]
    beta = frozenset({"beta"})
    unchanged = (after["apm_yml"], after["lock_bytes"]) == (
        declared_state["apm_yml"],
        declared_state["lock_bytes"],
    )
    # With an alias the two packages install side by side, so --skill is reached.
    assert not alias or setup.returncode == 0, summary
    assert not alias or [e for e in entries if e == upper] == [upper], summary
    lowers = [e for e in entries if e != upper]
    assert not alias or result.returncode != 0 or len(lowers) == 1, summary
    assert result.returncode != 0 or (len(entries) == 2 and upper in entries), summary
    assert result.returncode != 0 or "beta" in after["deployed"], summary
    assert result.returncode != 0 or any(_carries(r, beta) for r in after["lock"]), summary
    assert result.returncode == 0 or unchanged, summary
    kept = (final["apm_yml"], final["lock_bytes"]) == (after["apm_yml"], after["lock_bytes"])
    assert plain.returncode != 0 or len(final["entries"]["dependencies"]) == 2, summary
    assert plain.returncode == 0 or kept, summary


@pytest.mark.parametrize(
    "layout", ["one-section", "deps-and-dev", "both-in-dev"], ids=lambda layout: layout
)
def test_a_package_declared_in_two_spellings_refuses_a_third(
    tmp_path: Path, apm_binary_path: Path, layout: str
) -> None:
    """#7688 red-team (d): under ``GITHUB_HOST``, apm.yml declares one package in two
    spellings (one aliased): in one section, across dependencies and
    devDependencies, or both in devDependencies while the request targets
    dependencies. ``--skill '*'`` in a third spelling picks neither: exit 1 with
    the exact message, apm.yml and the lock byte-equal. The printed step (remove all
    but one) then lets the same request converge on the one left."""
    lower = {"git": "acme/skills", "ref": "1.0.0", "skills": ["alpha"]}
    upper = {"git": "Acme/Skills", "ref": "1.0.0", "skills": ["beta"], "alias": "upper"}
    sections = {
        "one-section": {"dependencies": {"apm": [lower, upper]}},
        "deps-and-dev": {"dependencies": {"apm": [lower]}, "devDependencies": {"apm": [upper]}},
        "both-in-dev": {"dependencies": {"apm": []}, "devDependencies": {"apm": [lower, upper]}},
    }[layout]
    world = _casing_world(tmp_path, apm_binary_path, registries=True, sections=sections)
    manifest_path = world.project / "apm.yml"
    request_ = ("install", "--policy", str(world.policy), "Acme/skills#1.0.0", "--skill", "*")
    with world.serve(registries=True, GITHUB_HOST=_GHES):
        converge = world.attempt("install", "--policy", str(world.policy))
        declared = _state(world)
        result = world.attempt(*request_)
        after = _state(world)
        manifest = load_yaml(manifest_path)
        manifest["dependencies"]["apm"] = [lower]
        manifest.pop("devDependencies", None)
        dump_yaml(manifest, manifest_path)
        retry = world.attempt(*request_)
        final = _state(world)
    output = f"{result.stdout}\n{result.stderr}"
    evidence = f"rc={[converge.returncode, result.returncode, retry.returncode]}\n{output}"
    message = (
        "apm.yml declares this package in more than one letter case: "
        "Acme/Skills, acme/skills. Remove all but one of them."
    )

    assert converge.returncode == 0, converge.stdout + converge.stderr
    assert result.returncode == 1, evidence
    assert message in " ".join(output.split()), evidence
    assert (after["apm_yml"], after["lock_bytes"]) == (
        declared["apm_yml"],
        declared["lock_bytes"],
    ), evidence
    assert after["deployed"] == declared["deployed"], evidence
    assert retry.returncode == 0, retry.stdout + retry.stderr
    assert final["entries"]["dependencies"] == [{"git": "acme/skills", "ref": "1.0.0"}], evidence
    assert set(_ALL) <= set(final["deployed"]), evidence


def test_a_lock_row_in_the_other_spelling_converges_to_the_declared_one(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7688: the lock holds ``Acme/skills`` (installed under that spelling) and apm.yml
    is then corrected to ``acme/skills``. ``--skill '*'`` as ``Acme/Skills`` takes the
    declared spelling: one lock row keyed by it, every skill deployed once, and the
    next plain install changes no byte."""
    world = _casing_world(
        tmp_path,
        apm_binary_path,
        registries=True,
        sections={
            "dependencies": {"apm": [{"git": "Acme/skills", "ref": "1.0.0", "skills": ["alpha"]}]}
        },
    )
    manifest_path = world.project / "apm.yml"
    with world.serve(registries=True, GITHUB_HOST=_GHES):
        world.install()
        old_keys = [row["key"] for row in _state(world)["lock"]]
        manifest = load_yaml(manifest_path)
        manifest["dependencies"]["apm"][0]["git"] = "acme/skills"
        dump_yaml(manifest, manifest_path)
        result = world.attempt(
            "install", "--policy", str(world.policy), "Acme/Skills#1.0.0", "--skill", "*"
        )
        after = _state(world)
        repeat = world.attempt("install", "--policy", str(world.policy))
        final = _state(world)
    output = f"{result.stdout}\n{result.stderr}"
    evidence = f"old={old_keys} lock={after['lock']} entries={after['entries']}\n{output}"

    rows = LockFile.read(world.project / "apm.lock.yaml").get_all_dependencies()
    deployed_files = [path for row in rows for path in row.deployed_files]
    assert old_keys == [f"{_GHES}/Acme/skills"], evidence
    assert result.returncode == 0, evidence
    assert output.isascii(), evidence
    assert [row["key"] for row in after["lock"]] == [f"{_GHES}/acme/skills"], evidence
    # One row owns each deployed skill once; nothing was cleaned up as an orphan.
    assert len(rows) == 1, evidence
    assert len(deployed_files) == len(set(deployed_files)), evidence
    assert {name for name in _ALL if any(f"/{name}/" in p for p in deployed_files)} == set(_ALL), (
        evidence
    )
    assert not [
        line for line in output.splitlines() if "orphan" in line.lower() or "remov" in line.lower()
    ], evidence
    assert after["entries"]["dependencies"] == [{"git": "acme/skills", "ref": "1.0.0"}], evidence
    assert set(after["deployed"]) == set(_ALL), evidence
    assert repeat.returncode == 0, repeat.stdout + repeat.stderr
    assert (final["apm_yml"], final["lock_bytes"]) == (after["apm_yml"], after["lock_bytes"]), (
        evidence
    )
    assert final["deployed"] == after["deployed"], evidence
