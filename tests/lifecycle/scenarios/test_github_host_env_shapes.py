"""Every valid GITHUB_HOST shape resolves to one host identity (#5585, #5592).

PROMISE: P-LAW-config.host_env_normalised_once -- GITHUB_HOST is normalised
once (scheme, case, trailing slash and dot), so shorthand and host-qualified
dependencies on the same server share one lock host and one credential
lookup (source: utils/github_host.py configured_github_host).
PROMISE: P-LAW-auth.credentials_isolated -- the GHES token reaches only the
normalised server host (source: tests/fixtures/lifecycle_bug_ledger/).
PROMISE: P-INV-I2 / P-INV-I3 -- a converged reinstall changes no bytes, and
``audit --ci`` agrees with ``install --frozen``.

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
from tests.utils.local_git_repository import LocalGitRepositoryFactory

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
SLUG = "acme/dotted-host-skills"
SUBPATHS = {"dot-alpha": "skills/dot-alpha", "dot-beta": "skills/dot-beta"}
TAG = "v1.0.0"
TOKEN = "ghp_" + "Ghes5592Sentinel".ljust(36, "0")
MANIFEST = "home:.apm/apm.yml"
LOCK = "home:.apm/apm.lock.yaml"
SKILLS = tuple(f"home:.agents/skills/{name}*" for name in SUBPATHS)


ENV_SHAPES = (f"{GHES}.", f"https://{GHES}", f"{GHES.upper()}/", f"HTTPS://{GHES}./")


@pytest.fixture(params=ENV_SHAPES, ids=("trailing-dot", "scheme", "upper-slash", "all"))
def dotted_ghes(request, lifecycle_world):
    world = lifecycle_world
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
    # The repository exists on the GHES server only.
    for host in (GITHUB_HOST, RAW_HOST):
        world.services.script(host, "/acme/", 404)
    world.services.script(API_HOST, "/repos/acme/", 404)
    env = dict(world.env)
    env.update(GITHUB_HOST=request.param, GITHUB_APM_PAT=TOKEN)
    return replace(world, env=env)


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
    scenario = Scenario(world, specs, kinds=dict.fromkeys(specs, ("skill",)), scope="user")

    install = scenario.run(f"install {' '.join(specs.values())}")
    assert_changes(
        install.changed, (MANIFEST, LOCK, "home:.apm/apm_modules*", *SKILLS), label="install"
    )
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
