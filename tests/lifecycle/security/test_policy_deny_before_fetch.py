"""A dependency a blocking org policy denies is never fetched.

policy-schema.md: org policy loads before any package is written to disk. A
deny (or allow) rule decides on the dependency identity alone, so a refused
dependency is never contacted, cloned or cached: not as a direct dependency,
not as a transitive one, and not on a frozen replay. The world proxy records
every request (egress oracle) and the cache tree is digested around each run.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.lifecycle.world.builder import TAG
from tests.lifecycle.world.scopes import use_policy
from tests.lifecycle.world.services import DENIED_PACKAGE, HOST_ALIASES, ORG

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-policy-violation-subjects", "P-INV-I7"),
]

_DENIED = f"github.com/{ORG}/{DENIED_PACKAGE} -- denied by pattern: **/{DENIED_PACKAGE}"
_BLOCKED = "Install blocked by org policy"


def _cache_root(world: World) -> Path:
    return world.cache_root or world.root / "cache"


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()) if root.is_dir() else ():
        digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


def _denied_requests(world: World) -> list[dict]:
    """Every request naming the denied repository, on any host or API shape."""
    return [
        entry
        for entry in world.services.egress_log()
        if DENIED_PACKAGE in unquote(str(entry["path"]))
    ]


def _cached_denied(world: World) -> list[str]:
    root = _cache_root(world)
    if not root.is_dir():
        return []
    return sorted(str(p) for p in root.rglob("*") if DENIED_PACKAGE in p.name)


def _declare(world: World, *specs: str) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {})["apm"] = list(specs)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _project_state(world: World) -> dict[str, bytes]:
    return {
        path.relative_to(world.project).as_posix(): path.read_bytes()
        for path in sorted(world.project.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(world.project).parts
    }


def _assert_refused_unfetched(
    world: World, result, cache_before: str, state_before, *, denied: str = _DENIED
) -> None:
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert denied in output, output
    assert _BLOCKED in output, output
    assert _denied_requests(world) == [], _denied_requests(world)
    assert _cached_denied(world) == [], _cached_denied(world)
    assert _tree_digest(_cache_root(world)) == cache_before
    assert _project_state(world) == state_before


@pytest.mark.parametrize("form", ["manifest", "spec"])
def test_direct_denied_dependency_is_never_fetched(lifecycle_world: World, form: str) -> None:
    world = lifecycle_world
    use_policy(world, "deny-pkg")
    spec = world.packages[f"{DENIED_PACKAGE}:git"].spec
    argv = ["install"]
    if form == "manifest":
        _declare(world, spec)
    else:
        argv.append(spec)
    # The policy itself is fetched and cached first, so the cache digest
    # isolates package fetches.
    driver.run(world, ["policy", "status"])
    cache_before = _tree_digest(_cache_root(world))
    state_before = _project_state(world)
    world.services.reset()

    result = driver.run(world, argv)

    _assert_refused_unfetched(world, result, cache_before, state_before)


@pytest.mark.parametrize("tail", ["", "/skills/p-exec"])
def test_denied_tree_url_is_never_listed_or_fetched(lifecycle_world: World, tail: str) -> None:
    """A browser tree URL of a denied repository runs no ref listing (#5990, AUD Z2b)."""
    world = lifecycle_world
    use_policy(world, "deny-pkg")
    driver.run(world, ["policy", "status"])
    cache_before = _tree_digest(_cache_root(world))
    state_before = _project_state(world)
    world.services.reset()

    url = f"https://github.com/{ORG}/{DENIED_PACKAGE}/tree/{TAG}{tail}"
    result = driver.run(world, ["install", url])

    _assert_refused_unfetched(
        world, result, cache_before, state_before, denied=f"denied by pattern: **/{DENIED_PACKAGE}"
    )


def _publish_wrapper(world: World) -> str:
    """Serve an allowed package whose only dependency is the denied one."""
    tree = world.root / "wrapper-src"
    tree.mkdir()
    manifest = {
        "name": "p-wrapper",
        "version": "1.0.0",
        "dependencies": {"apm": [f"{ORG}/{DENIED_PACKAGE}#{TAG}"]},
    }
    (tree / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    skill = tree / ".apm" / "skills" / "p-wrapper"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: p-wrapper\ndescription: wrapper\n---\n\nWrapper.\n", encoding="utf-8"
    )
    bare = world.root / "wrapper.git"
    git = ("git", "-c", "user.name=lifecycle", "-c", "user.email=lifecycle@example.invalid")
    for args in (
        ("-C", str(tree), "init", "-q", "--initial-branch=main"),
        ("-C", str(tree), "add", "-A"),
        ("-C", str(tree), "commit", "-qm", "wrapper"),
        ("-C", str(tree), "tag", TAG),
        ("clone", "-q", "--bare", str(tree), str(bare)),
    ):
        subprocess.run((*git, *args), env=world.env, check=True, capture_output=True)
    world.services.serve(f"{ORG}/p-wrapper", bare)
    return f"{ORG}/p-wrapper#{TAG}"


def test_transitive_denied_dependency_is_never_fetched(lifecycle_world: World) -> None:
    world = lifecycle_world
    use_policy(world, "deny-pkg")
    _declare(world, _publish_wrapper(world))
    driver.run(world, ["policy", "status"])
    state_before = _project_state(world)
    world.services.reset()

    result = driver.run(world, ["install"])

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert _DENIED in output, output
    assert _BLOCKED in output, output
    # The allowed parent may be fetched; the denied child never is.
    assert _denied_requests(world) == [], _denied_requests(world)
    assert _cached_denied(world) == [], _cached_denied(world)
    assert _project_state(world) == state_before


def test_frozen_and_audit_refuse_a_locked_denied_dependency_alike(lifecycle_world: World) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    _declare(world, world.packages[f"{DENIED_PACKAGE}:git"].spec)
    installed = driver.run(world, ["install"])
    assert installed.returncode == 0, installed.stdout + installed.stderr
    use_policy(world, "deny-pkg")
    driver.run(world, ["policy", "status"])
    state_before = _project_state(world)
    world.services.reset()

    frozen = driver.run(world, ["install", "--frozen"])
    audit = driver.run(world, ["audit", "--ci"])

    for result in (frozen, audit):
        output = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == 1, output
        assert f"{ORG}/{DENIED_PACKAGE}" in output, output
    assert _denied_requests(world) == [], _denied_requests(world)
    assert _project_state(world) == state_before


def _run_after_snapshot(world: World, argv: list[str]):
    """Snapshot the cache and project, reset egress, then run *argv*."""
    driver.run(world, ["policy", "status"])
    cache_before = _tree_digest(_cache_root(world))
    state_before = _project_state(world)
    world.services.reset()
    return driver.run(world, argv), cache_before, state_before


def test_denied_gitlab_shorthand_is_never_probed(lifecycle_world: World) -> None:
    """The GitLab host/path boundary probe never reaches a denied repository."""
    world = lifecycle_world
    use_policy(world, "deny-pkg")
    host, prefix = HOST_ALIASES["gitlab"]
    spec = f"{host}/{prefix}/{DENIED_PACKAGE}#{TAG}"
    result, cache_before, state_before = _run_after_snapshot(world, ["install", spec])
    assert result.returncode == 1, result.stdout + result.stderr
    denied = f"{host}/{prefix}/{DENIED_PACKAGE} -- denied by pattern: **/{DENIED_PACKAGE}"
    _assert_refused_unfetched(world, result, cache_before, state_before, denied=denied)


def test_marketplace_entry_resolving_to_a_denied_repo_is_never_fetched(
    lifecycle_world: World,
) -> None:
    """The catalog may be read; the denied repository it names is never fetched."""
    world = lifecycle_world
    use_policy(world, "deny-pkg")
    added = driver.run(world, ["marketplace", "add", "lifecycle/marketplace"])
    assert added.returncode == 0, added.stdout + added.stderr
    spec = world.packages[f"{DENIED_PACKAGE}:marketplace"].spec
    result, cache_before, state_before = _run_after_snapshot(world, ["install", spec])
    assert result.returncode == 1, result.stdout + result.stderr
    _assert_refused_unfetched(world, result, cache_before, state_before)


# -- marketplace.allow: a denied catalog is never fetched (G-MARKETPLACE-DENY-FETCH) --

_MARKETPLACE_REPO = "marketplace"


def _catalog_requests(world: World) -> list[dict]:
    """Every request to the marketplace catalog's repository, on any host or API shape."""
    return [
        entry
        for entry in world.services.egress_log()
        if f"/{_MARKETPLACE_REPO}" in unquote(str(entry["path"]))
        and DENIED_PACKAGE not in unquote(str(entry["path"]))
    ]


def _catalog_cache(world: World) -> dict[str, bytes]:
    folder = world.apm_home / "cache" / "marketplace"
    if not folder.is_dir():
        return {}
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir()) if p.is_file()}


def _registered_then(world: World, variant: str) -> tuple[dict[str, bytes], dict]:
    """Register the world marketplace, then let *variant* govern the project; return the
    catalog cache and project state the next command starts from."""
    added = driver.run(world, ["marketplace", "add", world.services.marketplace_url])
    assert added.returncode == 0, added.stdout + added.stderr
    use_policy(world, variant)
    driver.run(world, ["policy", "status"])
    cache, state = _catalog_cache(world), _project_state(world)
    world.services.reset()
    return cache, state


def test_a_denied_marketplace_is_refused_and_its_index_judged(lifecycle_world: World) -> None:
    """E2 (#6988): under ``marketplace.allow: []`` an install of a plugin from that
    marketplace is refused, naming the rule, before its catalog is fetched or cached."""
    world = lifecycle_world
    cache, state = _registered_then(world, "deny-marketplaces")

    result = driver.run(world, ["install", world.packages["p-exec:marketplace"].spec])

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "marketplace.allow" in output, output
    assert _catalog_requests(world) == [], _catalog_requests(world)
    assert _catalog_cache(world) == cache
    assert _project_state(world) == state


@pytest.mark.parametrize(
    "argv",
    [
        ["marketplace", "update"],
        ["marketplace", "browse", "lifecycle-market"],
        ["search", "skill@lifecycle-market"],
        ["view", "p-skill@lifecycle-market"],
    ],
    ids=["update", "browse", "search", "view"],
)
def test_a_denied_marketplace_is_never_refreshed_or_browsed(
    lifecycle_world: World, argv: list[str]
) -> None:
    """The one owner at the catalog fetch entry judges ``marketplace.allow`` for every
    command that reads a catalog: no request and no cache write for a denied one."""
    world = lifecycle_world
    cache, _state = _registered_then(world, "deny-marketplaces")

    result = driver.run(world, argv)

    output = " ".join((result.stdout + result.stderr).split())
    assert "marketplace.allow" in output, output
    assert _catalog_requests(world) == [], _catalog_requests(world)
    assert _catalog_cache(world) == cache


def test_an_allowed_marketplace_still_resolves_and_caches(lifecycle_world: World) -> None:
    """Negative control: with no marketplace rule the same install resolves through the
    catalog and refreshes its cache."""
    world = lifecycle_world
    _cache, _state = _registered_then(world, "allow")
    for name in list(_catalog_cache(world)):
        (world.apm_home / "cache" / "marketplace" / name).unlink()

    result = driver.run(world, ["install", world.packages["p-skill:marketplace"].spec])

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert _catalog_requests(world), world.services.egress_log()
    assert _catalog_cache(world), "the catalog was not cached"


def test_listing_a_denied_marketplace_reads_no_catalog(lifecycle_world: World) -> None:
    """``apm marketplace list`` names registrations only: zero egress, the cache unchanged."""
    world = lifecycle_world
    cache, _state = _registered_then(world, "deny-marketplaces")

    result = driver.run(world, ["marketplace", "list"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert _catalog_requests(world) == [], _catalog_requests(world)
    assert _catalog_cache(world) == cache


def _installed_then_denied(world: World) -> dict[str, bytes]:
    """Install a plugin through the marketplace while it is allowed (apm.yml and the lock
    record it), then deny the marketplace; return the catalog cache cached before the rule."""
    _registered_then(world, "allow")
    installed = driver.run(world, ["install", world.packages["p-skill:marketplace"].spec])
    assert installed.returncode == 0, installed.stdout + installed.stderr
    use_policy(world, "deny-marketplaces")
    driver.run(world, ["policy", "status"])
    cache = _catalog_cache(world)
    assert cache, "the allowed install cached the catalog"
    world.services.reset()
    return cache


@pytest.mark.parametrize("argv", [["outdated"], ["update", "-y"]], ids=["outdated", "update"])
def test_a_locked_plugin_from_a_now_denied_marketplace_reads_no_catalog(
    lifecycle_world: World, argv: list[str]
) -> None:
    """Once ``marketplace.allow`` denies a marketplace a project installed from, checking
    or updating the project neither fetches its catalog nor uses the index cached before
    the rule."""
    world = lifecycle_world
    cache = _installed_then_denied(world)

    result = driver.run(world, argv)

    output = " ".join((result.stdout + result.stderr).split())
    assert "marketplace.allow" in output, output
    assert _catalog_requests(world) == [], _catalog_requests(world)
    assert _catalog_cache(world) == cache


def test_a_locked_plugin_from_a_denied_marketplace_is_refused_on_replay(
    lifecycle_world: World,
) -> None:
    """``apm install`` replaying the lock refuses the plugin by its catalog origin without
    reading the catalog. (apm.yml records a marketplace plugin as its git ref; only the
    lock carries the marketplace, so no manifest or transitive marketplace ref exists.)"""
    world = lifecycle_world
    cache = _installed_then_denied(world)
    state = _project_state(world)

    result = driver.run(world, ["install"])

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "marketplace.allow" in output, output
    assert _catalog_requests(world) == [], _catalog_requests(world)
    assert _catalog_cache(world) == cache
    assert _project_state(world) == state


def _fetch_failure_default(world: World, value: str) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("policy", {})["fetch_failure_default"] = value
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.mark.parametrize(
    ("variant", "failure_default"),
    [("unreachable", "block"), ("hash-mismatch", None), ("chain-cycle", None)],
    ids=["unreachable-block", "hash-mismatch", "incomplete-chain"],
)
def test_an_unusable_blocking_policy_reads_no_catalog(
    lifecycle_world: World, variant: str, failure_default: str | None
) -> None:
    """A policy outcome that blocks an install blocks every catalog read too (fail closed):
    zero requests to the catalog and the cache unchanged."""
    world = lifecycle_world
    cache, _state = _registered_then(world, variant)
    if failure_default is not None:
        _fetch_failure_default(world, failure_default)

    result = driver.run(world, ["marketplace", "browse", "lifecycle-market"])

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0, output
    assert "marketplace.allow is unusable" in output, output
    assert _catalog_requests(world) == [], _catalog_requests(world)
    assert _catalog_cache(world) == cache


def test_an_unreachable_policy_under_warn_still_reads_the_catalog(lifecycle_world: World) -> None:
    """Negative control: ``fetch_failure_default: warn`` (the default) proceeds as before."""
    world = lifecycle_world
    _registered_then(world, "unreachable")

    result = driver.run(world, ["marketplace", "browse", "lifecycle-market"])

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert "unusable" not in output, output
    assert _catalog_requests(world), world.services.egress_log()


def _plugin_requests(world: World, name: str) -> list[dict]:
    return [e for e in world.services.egress_log() if f"/{name}" in unquote(str(e["path"]))]


def test_a_cold_replay_of_a_plugin_from_a_now_denied_marketplace_fetches_nothing(
    lifecycle_world: World,
) -> None:
    """A fresh clone (the lock present, apm_modules and every cache empty): the locked
    plugin from a denied marketplace is refused before any clone, of the plugin or of
    the catalog's repository (where a relative-source plugin lives)."""
    world = lifecycle_world
    _installed_then_denied(world)
    shutil.rmtree(world.project / "apm_modules")
    shutil.rmtree(_cache_root(world), ignore_errors=True)
    world.services.reset()

    result = driver.run(world, ["install"])

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "marketplace.allow" in output, output
    assert _catalog_requests(world) == [], _catalog_requests(world)
    assert _plugin_requests(world, "p-skill") == [], _plugin_requests(world, "p-skill")
    assert not (world.project / "apm_modules").exists() or not any(
        (world.project / "apm_modules").rglob("SKILL.md")
    )


@pytest.mark.parametrize("manifest", ["user", "project"])
def test_a_script_mid_install_keeps_judging_the_declared_root(
    lifecycle_world: World, manifest: str
) -> None:
    """``install --root DIR`` (DIR outside any org policy) from the project: a lifecycle
    script that runs before resolution drops the command's memos, yet the catalog gate
    still judges the project's policy (the root the install declared), not DIR's."""
    world = lifecycle_world
    cache, _state = _registered_then(world, "deny-marketplaces")
    path = (world.apm_home if manifest == "user" else world.project) / "apm.yml"
    data = (yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None) or {
        "name": "user",
        "version": "0.0.0",
    }
    data["lifecycle"] = {
        "pre-install": [{"type": "command", "bash": "echo script-ran", "timeout_sec": 60}]
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    elsewhere = world.root / "deploy-root"
    elsewhere.mkdir()
    world.services.reset()

    spec = world.packages["p-exec:marketplace"].spec
    result = driver.run(world, ["install", "--root", str(elsewhere), spec])

    output = " ".join((result.stdout + result.stderr).split())
    assert "script-ran" in output, output
    assert result.returncode == 1, output
    assert "marketplace.allow" in output, output
    assert _catalog_requests(world) == [], _catalog_requests(world)
    assert _catalog_cache(world) == cache
