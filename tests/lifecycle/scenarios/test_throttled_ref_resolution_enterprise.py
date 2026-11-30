"""A throttled commits API on GHE Cloud or GHES recovers through ``git ls-remote`` (#5567).

PROMISE: P-LAW-outcome.status_matches_state -- an install or update never exits
0 with a remote lock row missing ``resolved_commit``; a failure exits non-zero
naming the dependency.
PROMISE: P-LAW-source.ref_cache_coherent -- the locked commit is the served commit.
PROMISE: P-LAW-auth.credentials_isolated / P-OWN-host-credential-resolution --
the listing reuses the throttled call's credential on the same host only; a
throttle alone resolves no new credential (D1 ruling).
PROMISE: P-LAW-transaction.failed_command_preserves_state -- a failed refresh
keeps the lockfile bytes.

CELL: OP=install|install --update SRC=git(ghe|ghes, token) REF=unpinned
PRIM=virtual-file NET=commits-API-throttled(403 remaining=0 | 429)
x LS-REMOTE=ok|fails. The world serves the repository on every git host and
the GHE Cloud (api.<host>) and GHES (<host>/api/v3) API shapes.
"""

from __future__ import annotations

import pytest
import yaml

from tests.lifecycle.scenarios._kit import run_failure_preserves_state, serve_repository
from tests.lifecycle.world.services import HOST_ALIASES
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-lockfile.no_commitless_git_row",
        "P-LAW-outcome.status_matches_state",
        "P-LAW-source.ref_cache_coherent",
        "P-LAW-auth.credentials_isolated",
        "P-OWN-host-credential-resolution",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-INV-I2",
        "P-INV-I8",
    ),
]

SLUG = "throttle5567/rules"
FILE = "instructions/csharp.instructions.md"
TOKEN = "ghp_" + "Throttle5567Sentinel".ljust(36, "0")
THROTTLES = {
    "403-remaining-0": (403, {"X-RateLimit-Remaining": "0"}),
    "429": (429, {}),
}
RULE = "---\napplyTo: '**'\ndescription: csharp\n---\n# C# rules {}\n"
GHE = HOST_ALIASES["ghe"][0]
GHES = HOST_ALIASES["ghes"][0]
# alias -> (git host, commits API host, commits API path prefix): GHE Cloud
# serves its API at api.<host> (#5575), GHES at <host>/api/v3.
HOSTS = {
    "ghe": (GHE, f"api.{GHE}", f"/repos/{SLUG}/commits"),
    "ghes": (GHES, GHES, f"/api/v3/repos/{SLUG}/commits"),
}


class _Repo:
    def __init__(self, world) -> None:
        self.factory = LocalGitRepositoryFactory(world.root / "throttle-repos", env=world.env)
        tree = world.root / "throttle-src"
        (tree / FILE).parent.mkdir(parents=True)
        (tree / FILE).write_text(RULE.format("v1"), encoding="ascii")
        self.repository = self.factory.create("throttle5567-rules", source_tree=tree)
        self.head = self.factory.commit(self.repository, message="v1").sha
        serve_repository(world, SLUG, self.repository.origin)

    def advance(self) -> str:
        path = self.repository.worktree / FILE
        path.write_text(RULE.format("v2"), encoding="ascii")
        self.head = self.factory.commit(self.repository, message="v2").sha
        return self.head


def _project(world, alias: str) -> None:
    git_host = HOSTS[alias][0]
    manifest = {
        "name": "throttle-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [f"{git_host}/{SLUG}/{FILE}"]},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env["GITHUB_APM_PAT"] = TOKEN
    world.env.pop("APM_GITHUB_AUTH_FIRST", None)
    if alias == "ghes":
        world.env["GITHUB_HOST"] = GHES
    else:
        world.env.pop("GITHUB_HOST", None)


def _throttle(world, alias: str, status: int, headers: dict[str, str]) -> None:
    _git, api_host, prefix = HOSTS[alias]
    world.services.script(api_host, prefix, status, headers)


def _break_ls_remote(world, alias: str) -> None:
    world.services.script(
        HOSTS[alias][0], f"/{SLUG}", 503, when=lambda request: "/info/refs" in request.path
    )


def _lock(world) -> dict:
    path = world.project / "apm.lock.yaml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


def _row(world) -> dict | None:
    rows = [r for r in _lock(world).get("dependencies") or () if r.get("repo_url") == SLUG]
    return rows[0] if rows else None


def _null_rows(world) -> list[dict]:
    return [
        r
        for r in _lock(world).get("dependencies") or ()
        if r.get("repo_url") and not r.get("resolved_commit")
    ]


def _out(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _token_hosts_ok(world, alias: str) -> None:
    git_host, api_host, _prefix = HOSTS[alias]
    assert world.services.proxy.hosts_receiving(TOKEN) <= {git_host, api_host}


def _assert_throttled(world, alias: str, status: int) -> None:
    """The commits API APM called was the scripted one, so no cell passes vacuously."""
    _git, api_host, prefix = HOSTS[alias]
    hits = [
        e
        for e in world.services.egress_log()
        if e["host"] == api_host and e["path"].startswith(prefix) and e["status"] == status
    ]
    assert hits, [(e["host"], e["path"], e["status"]) for e in world.services.egress_log()]


def _install(world):
    return run_failure_preserves_state(world, "install --target copilot")


_CELLS = [
    pytest.param(alias, throttle, id=f"{alias}-{name}")
    for alias in HOSTS
    for name, throttle in THROTTLES.items()
]


@pytest.mark.parametrize(("alias", "throttle"), _CELLS)
def test_enterprise_throttle_locks_the_commit_through_ls_remote(
    lifecycle_world, alias, throttle
) -> None:
    """Throttle + ls-remote ok -> exit 0, the row locks the served HEAD; rerun is stable."""
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, alias)
    _throttle(world, alias, *throttle)

    result = _install(world)

    assert result.returncode == 0, _out(result)
    _assert_throttled(world, alias, throttle[0])
    row = _row(world)
    assert row is not None and row.get("resolved_commit") == repo.head, row
    assert not _null_rows(world)
    _token_hosts_ok(world, alias)
    lock = (world.project / "apm.lock.yaml").read_bytes()
    again = _install(world)
    assert again.returncode == 0, _out(again)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock


@pytest.mark.parametrize(("alias", "throttle"), _CELLS)
def test_enterprise_throttle_and_failed_ls_remote_fail_naming_the_dependency(
    lifecycle_world, alias, throttle
) -> None:
    """Throttle + ls-remote fails -> exit 1 naming the dep, no auth-first hint, no null row."""
    world = lifecycle_world
    _Repo(world)
    _project(world, alias)
    _throttle(world, alias, *throttle)
    _break_ls_remote(world, alias)

    result = _install(world)

    assert result.returncode == 1, _out(result)
    _assert_throttled(world, alias, throttle[0])
    assert SLUG in _out(result) or "csharp.instructions.md" in _out(result)
    assert "APM_GITHUB_AUTH_FIRST" not in _out(result)
    assert not _null_rows(world)
    _token_hosts_ok(world, alias)


@pytest.mark.parametrize("alias", HOSTS)
def test_enterprise_update_keeps_the_good_row_until_the_listing_recovers(
    lifecycle_world, alias
) -> None:
    """Update resolves through ``git ls-remote`` and never calls the commits API.

    A failed listing exits 1 and keeps the lock bytes; a recovered one moves the
    good row to the new commit. No row is ever written without its commit.
    """
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, alias)
    assert _install(world).returncode == 0
    lock = (world.project / "apm.lock.yaml").read_bytes()
    repo.advance()
    world.services.reset()
    _break_ls_remote(world, alias)

    failed = run_failure_preserves_state(world, "install --update --target copilot")

    assert failed.returncode == 1, _out(failed)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    _git, api_host, prefix = HOSTS[alias]
    assert not [
        e
        for e in world.services.egress_log()
        if e["host"] == api_host and e["path"].startswith(prefix)
    ], "update must not depend on the commits API"
    world.services.reset()

    moved = run_failure_preserves_state(world, "install --update --target copilot")

    assert moved.returncode == 0, _out(moved)
    assert (_row(world) or {}).get("resolved_commit") == repo.head
    assert not _null_rows(world)
    _token_hosts_ok(world, alias)


def test_ghe_cloud_install_calls_the_api_subdomain_and_scopes_the_token(lifecycle_world) -> None:
    """An unthrottled GHE.com install resolves through ``api.<subdomain>.ghe.com`` (#5575).

    PROMISE: P-LAW-auth.credentials_isolated / P-OWN-host-credential-resolution --
    the credentialed REST call goes to the documented GHE.com API host, never to
    ``<subdomain>.ghe.com/api/v3``, and the token reaches only the tenant hosts.
    """
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, "ghe")

    result = _install(world)

    git_host, api_host, prefix = HOSTS["ghe"]
    egress = world.services.egress_log()
    assert not [e for e in egress if e["host"] == git_host and e["path"].startswith("/api/")], [
        (e["host"], e["path"], e["status"]) for e in egress
    ]
    assert [e for e in egress if e["host"] == api_host and e["path"].startswith(prefix)], [
        (e["host"], e["path"], e["status"]) for e in egress
    ]
    assert result.returncode == 0, _out(result)
    row = _row(world)
    assert row is not None and row.get("resolved_commit") == repo.head, row
    assert not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) <= {git_host, api_host}
    lock = (world.project / "apm.lock.yaml").read_bytes()
    again = _install(world)
    assert again.returncode == 0, _out(again)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
