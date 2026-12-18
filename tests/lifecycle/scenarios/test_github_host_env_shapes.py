"""Every valid GITHUB_HOST shape resolves to one host identity (#5585, #5592).

PROMISE: P-LAW-config.host_env_normalised_once -- GITHUB_HOST is normalised
once (scheme, case, trailing slash and dot), so shorthand and host-qualified
dependencies on the same server share one lock host and one credential
lookup (source: utils/github_host.py configured_github_host).
PROMISE: P-LAW-auth.credentials_isolated -- the GHES token reaches only the
normalised server host (source: tests/fixtures/lifecycle_bug_ledger/).
PROMISE: P-INV-I2 / P-INV-I3 -- a converged reinstall changes no bytes, and
``audit --ci`` agrees with ``install --frozen``.
PROMISE (#5608): a lock and manifest written by v0.39.2 with a mixed-case
host (``Lifecycle.GHE.com/...``) replay under ``audit --ci`` and
``install --frozen`` without churn, and converge on reinstall to one
dependency identity: one lock row, no case-twin ``apm_modules`` directory,
and a no-op rerun.

Egress over the valid ENV shapes: each GITHUB_HOST spelling of the GHES
server (trailing dot, scheme, case, trailing slash) installs a shorthand and
a host-qualified dependency to one lock host, and the token is presented
only to that host.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.lifecycle.scenarios._kit import Scenario, assert_changes, serve_repository
from tests.lifecycle.world.services import API_HOST, GITHUB_HOST, HOST_ALIASES, RAW_HOST
from tests.utils.local_git_repository import LocalGitRepository, LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-config.host_env_normalised_once",
        "P-LAW-auth.credentials_isolated",
        "P-INV-I2",
        "P-INV-I3",
    ),
]

GHES = HOST_ALIASES["ghes"][0]
GHE = HOST_ALIASES["ghe"][0]
SLUG = "acme/dotted-host-skills"
SUBPATHS = {"dot-alpha": "skills/dot-alpha", "dot-beta": "skills/dot-beta"}
TAG = "v1.0.0"
TOKEN = "ghp_" + "Ghes5592Sentinel".ljust(36, "0")
# What a first project install writes besides the deployed skills.
INSTALL_WRITES = (
    "project:apm.yml",
    "project:apm.lock.yaml",
    "project:.gitignore",
    "project:.apm-local*",
    "project:apm_modules*",
    # No .github: a target root is created only by a write into it (#6403).
)
SKILLS = tuple(f"project:.agents/skills/{name}*" for name in SUBPATHS)


ENV_SHAPES = (f"{GHES}.", f"https://{GHES}", f"{GHES.upper()}/", f"HTTPS://{GHES}./")


def _serve_dotted_repository(world) -> tuple[LocalGitRepositoryFactory, LocalGitRepository]:
    tree = world.root / "dotted-src"
    for name, subpath in SUBPATHS.items():
        skill = tree / subpath
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Dotted-host skill {name}.\n---\n\nUse {name}.\n",
            encoding="ascii",
        )
    factory = LocalGitRepositoryFactory(world.root / "dotted-repos", env=world.env)
    repository = factory.create("dotted-host-skills", source_tree=tree)
    factory.tag(repository, TAG, factory.commit(repository, message=SLUG))
    serve_repository(world, SLUG, repository.origin)
    # The repository exists on the enterprise hosts only.
    for host in (GITHUB_HOST, RAW_HOST):
        world.services.script(host, "/acme/", 404)
    world.services.script(API_HOST, "/repos/acme/", 404)
    return factory, repository


@pytest.fixture(params=ENV_SHAPES, ids=("trailing-dot", "scheme", "upper-slash", "all"))
def dotted_ghes(request, lifecycle_world):
    _serve_dotted_repository(lifecycle_world)
    env = dict(lifecycle_world.env)
    env.update(GITHUB_HOST=request.param, GITHUB_APM_PAT=TOKEN)
    return replace(lifecycle_world, env=env)


@pytest.fixture
def ghe_cloud(lifecycle_world):
    factory, repository = _serve_dotted_repository(lifecycle_world)
    env = dict(lifecycle_world.env)
    env.pop("GITHUB_HOST", None)
    return replace(lifecycle_world, env=env), factory, repository


def _carriers(world, secret: str) -> set[str]:
    return {
        request.host
        for request in world.services.proxy.observations
        if any(secret in value for value in request.header_values())
    }


def test_github_host_shape_keeps_one_identity_and_one_credential_host(dotted_ghes):
    world = dotted_ghes
    specs = {
        "dot-alpha": f"{SLUG}/{SUBPATHS['dot-alpha']}#{TAG}",
        "dot-beta": f"{GHES}/{SLUG}/{SUBPATHS['dot-beta']}#{TAG}",
    }
    scenario = Scenario(world, specs, kinds=dict.fromkeys(specs, ("skill",)))

    install = scenario.run(f"install {' '.join(specs.values())}")
    assert_changes(install.changed, (*INSTALL_WRITES, *SKILLS), label="install")
    scenario.assert_deployed()
    lock = scenario.lock()
    assert lock is not None, "no apm.lock.yaml"
    rows = lock.get_package_dependencies()
    assert sorted(row.virtual_path for row in rows) == sorted(SUBPATHS.values())
    assert {row.host for row in rows} == {GHES}, [row.host for row in rows]
    assert GHES in {entry["host"] for entry in world.services.egress_log()}
    assert _carriers(world, TOKEN) == {GHES}, "the GHES token reached another host"
    world.services.proxy.clear()

    rerun = scenario.run("install")
    assert_changes(rerun.changed, (), label="converged rerun")
    assert _carriers(world, TOKEN) <= {GHES}

    scenario.pair()
    assert _carriers(world, TOKEN) <= {GHES}
    scenario.finish()


def _module_dirs(scenario: Scenario) -> set[str]:
    """Directories under apm_modules, up to the repository level."""
    root = scenario.manifest_root / "apm_modules"
    return {
        path.relative_to(root).as_posix()
        for depth in ("*", "*/*", "*/*/*")
        for path in root.glob(depth)
        if path.is_dir() and not path.name.startswith(".")
    }


def _write_v0_39_2_host_spelling(scenario: Scenario, written: str) -> None:
    """Rewrite manifest and lock as v0.39.2 wrote them for a mixed-case host."""
    for name in ("apm.yml", "apm.lock.yaml"):
        path = scenario.manifest_root / name
        path.write_text(path.read_text(encoding="utf-8").replace(GHE, written), encoding="utf-8")


def test_v0_39_2_mixed_case_lock_replays_frozen_without_churn(ghe_cloud):
    """AUD (#5608): a mixed-case v0.39.2 lock passes audit --ci and install --frozen as is."""
    world, _factory, _repository = ghe_cloud
    spec = f"{GHE}/{SLUG}/{SUBPATHS['dot-alpha']}#{TAG}"
    scenario = Scenario(world, {"dot-alpha": spec}, kinds={"dot-alpha": ("skill",)})
    install = scenario.run(f"install {spec}")
    assert_changes(install.changed, (*INSTALL_WRITES, SKILLS[0]), label="install")
    _write_v0_39_2_host_spelling(scenario, "Lifecycle.GHE.com")

    frozen = scenario.pair()
    assert_changes(frozen.changed, (), label="frozen replay of a v0.39.2 lock")
    scenario.assert_deployed()
    scenario.finish()


def test_v0_39_2_mixed_case_lock_install_is_a_no_op_until_update(ghe_cloud):
    """Regent (#5608): a v0.39.2 lock keeps working unchanged; only a lock write normalises it.

    ``install`` is a no-op (exit 0, lock bytes unchanged, one identity, no
    case-twin apm_modules directory) and ``audit --ci`` is green. A later
    ``update`` that writes the lock anyway records the canonical host once,
    and the next audit is green.
    """
    world, factory, repository = ghe_cloud
    spec = f"{GHE}/{SLUG}/{SUBPATHS['dot-alpha']}"
    scenario = Scenario(world, {"dot-alpha": spec}, kinds={"dot-alpha": ("skill",)})
    install = scenario.run(f"install {spec}")
    assert_changes(install.changed, (*INSTALL_WRITES, SKILLS[0]), label="install")
    modules = _module_dirs(scenario)
    _write_v0_39_2_host_spelling(scenario, "Lifecycle.GHE.com")
    lock_path = scenario.manifest_root / "apm.lock.yaml"
    old_bytes = lock_path.read_bytes()

    noop = scenario.run("install")
    assert_changes(noop.changed, (), label="install over a v0.39.2 lock")
    assert lock_path.read_bytes() == old_bytes
    lock = scenario.lock()
    assert lock is not None, "no apm.lock.yaml"
    assert [
        (row.host, row.repo_url, row.virtual_path) for row in lock.get_package_dependencies()
    ] == [(GHE, SLUG, SUBPATHS["dot-alpha"])], noop.output
    assert _module_dirs(scenario) == modules, "a case-twin apm_modules directory appeared"
    frozen = scenario.pair()
    assert_changes(frozen.changed, (), label="audit and frozen over a v0.39.2 lock")

    skill = repository.worktree / SUBPATHS["dot-alpha"] / "SKILL.md"
    skill.write_text(skill.read_text(encoding="ascii") + "\nRevised.\n", encoding="ascii")
    factory.commit(repository, message="dot-alpha revised")
    scenario.source_moved()
    update = scenario.run("update --yes")
    assert_changes(
        update.changed,
        ("project:apm.lock.yaml", "project:apm_modules*", SKILLS[0]),
        label="update writes the lock",
    )
    written = lock_path.read_text(encoding="utf-8")
    assert "Lifecycle.GHE.com" not in written
    assert f"host: {GHE}" in written
    scenario.pair()
    rerun = scenario.run("install")
    assert_changes(rerun.changed, (), label="converged rerun")
    scenario.finish()
