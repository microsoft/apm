"""A throttled commits API never locks a dependency without its commit (#5552).

PROMISE: P-LAW-outcome.status_matches_state -- an install or update never exits
0 with a remote lock row missing ``resolved_commit``; a failure exits non-zero
naming the dependency and ``APM_GITHUB_AUTH_FIRST``.
PROMISE: P-LAW-source.ref_cache_coherent -- the locked commit is the commit the
content came from (precedent bugs/5525.json).
PROMISE: P-LAW-auth.credentials_isolated / P-OWN-host-credential-resolution --
a throttle alone never sends the user's credential (#3185; D1 ruling).
PROMISE: P-LAW-transaction.failed_command_preserves_state -- the failed run
leaves the lockfile bytes as they were.

CELL: OP=install|install --update (seeded lock) SRC=git(github.com, anonymous) REF=unpinned
PRIM=virtual-file NET=commits-API-throttled(403 remaining=0 | 429)
x LS-REMOTE=ok|fails x AUTH_FIRST=0|1. The world serves github.com git smart
HTTP and api.github.com from one local bare repository; the commits API is
scripted to throttle, and the ref listing (``info/refs``) to fail where a row
needs it. A sentinel ``GITHUB_APM_PAT`` is set; the proxy records every host
that received it.
"""

from __future__ import annotations

import pytest
import yaml

from tests.lifecycle.scenarios._kit import run_failure_preserves_state, serve_repository
from tests.lifecycle.world.services import API_HOST, GITHUB_HOST
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-lockfile.no_commitless_git_row",
        "P-LAW-auth.throttle_never_unlocks_credential",
        "P-LAW-outcome.status_matches_state",
        "P-LAW-source.ref_cache_coherent",
        "P-LAW-auth.credentials_isolated",
        "P-OWN-host-credential-resolution",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-INV-I2",
        "P-INV-I7",
        "P-INV-I8",
    ),
]

SLUG = "throttle5552/rules"
FILE = "instructions/csharp.instructions.md"
DEP = f"{SLUG}/{FILE}"
TOKEN = "ghp_" + "Throttle5552Sentinel".ljust(36, "0")
THROTTLES = {
    "403-remaining-0": (403, {"X-RateLimit-Remaining": "0"}),
    "429": (429, {}),
}
# R1: a 403 whose only throttle evidence is its body (no rate-limit headers).
BODY_ONLY_403 = b'{"message":"API rate limit exceeded for 127.0.0.1."}'
RULE = "---\napplyTo: '**'\ndescription: csharp\n---\n# C# rules {}\n"


class _Repo:
    def __init__(self, world) -> None:
        self.factory = LocalGitRepositoryFactory(world.root / "throttle-repos", env=world.env)
        tree = world.root / "throttle-src"
        (tree / FILE).parent.mkdir(parents=True)
        (tree / FILE).write_text(RULE.format("v1"), encoding="ascii")
        self.repository = self.factory.create("throttle5552-rules", source_tree=tree)
        self.head = self.factory.commit(self.repository, message="v1").sha
        serve_repository(world, SLUG, self.repository.origin)

    def advance(self) -> str:
        path = self.repository.worktree / FILE
        path.write_text(RULE.format("v2"), encoding="ascii")
        self.head = self.factory.commit(self.repository, message="v2").sha
        return self.head


def _project(world, *, auth_first: bool = False) -> None:
    manifest = {
        "name": "throttle-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [DEP]},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env["GITHUB_APM_PAT"] = TOKEN
    if auth_first:
        world.env["APM_GITHUB_AUTH_FIRST"] = "1"
    else:
        world.env.pop("APM_GITHUB_AUTH_FIRST", None)


def _throttle(world, status: int, headers: dict[str, str], body: bytes = b"") -> None:
    world.services.script(API_HOST, f"/repos/{SLUG}/commits", status, headers, body)


def _break_ls_remote(world) -> None:
    world.services.script(
        GITHUB_HOST, f"/{SLUG}", 503, when=lambda request: "/info/refs" in request.path
    )


def _row(world) -> dict | None:
    path = world.project / "apm.lock.yaml"
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rows = [r for r in data.get("dependencies") or () if r.get("repo_url") == SLUG]
    return rows[0] if rows else None


def _null_rows(world) -> list[dict]:
    path = world.project / "apm.lock.yaml"
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [
        r
        for r in data.get("dependencies") or ()
        if r.get("repo_url") and not r.get("resolved_commit")
    ]


def _out(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _install(world):
    return run_failure_preserves_state(world, "install --target copilot")


@pytest.mark.parametrize("throttle", THROTTLES.values(), ids=THROTTLES.keys())
def test_throttled_unpinned_file_locks_the_served_commit(lifecycle_world, throttle) -> None:
    """Row A: throttle + ls-remote ok -> exit 0, the row locks the served HEAD."""
    world = lifecycle_world
    repo = _Repo(world)
    _project(world)
    _throttle(world, *throttle)

    result = _install(world)

    assert result.returncode == 0, _out(result)
    row = _row(world)
    assert row is not None and row.get("resolved_commit") == repo.head, row
    assert not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) == set()
    lock = (world.project / "apm.lock.yaml").read_bytes()
    again = _install(world)
    assert again.returncode == 0, _out(again)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock


@pytest.mark.parametrize("throttle", THROTTLES.values(), ids=THROTTLES.keys())
def test_throttle_and_failed_ls_remote_fail_without_a_null_row(lifecycle_world, throttle) -> None:
    """Row B: throttle + ls-remote fails -> exit non-zero, dep and opt-out named, lock kept."""
    world = lifecycle_world
    _Repo(world)
    _project(world)
    before = (
        (world.project / "apm.lock.yaml").read_bytes()
        if (world.project / "apm.lock.yaml").exists()
        else None
    )
    _throttle(world, *throttle)
    _break_ls_remote(world)

    result = _install(world)

    assert result.returncode == 1, _out(result)  # I8: the documented error exit
    assert "csharp.instructions.md" in _out(result) or SLUG in _out(result)
    assert "APM_GITHUB_AUTH_FIRST" in _out(result)
    after = (
        (world.project / "apm.lock.yaml").read_bytes()
        if (world.project / "apm.lock.yaml").exists()
        else None
    )
    assert after == before, "a failed command must leave the lockfile bytes unchanged"
    assert not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) == set()


def test_body_only_throttle_sends_no_credential_and_locks_the_commit(lifecycle_world) -> None:
    """R1: a body-only 403 is a throttle, never an auth challenge (#3185).

    PROMISE: P-LAW-auth.throttle_never_unlocks_credential -- no credential is
    resolved or sent because of a throttle, whatever its response shape; the
    listing recovers the commit anonymously.
    """
    world = lifecycle_world
    repo = _Repo(world)
    _project(world)
    _throttle(world, 403, {}, BODY_ONLY_403)

    result = _install(world)

    assert world.services.proxy.hosts_receiving(TOKEN) == set(), _out(result)
    assert [
        e
        for e in world.services.egress_log()
        if e["host"] == API_HOST and e["path"].startswith(f"/repos/{SLUG}/commits")
    ], "the scripted body-only 403 was never requested"
    assert result.returncode == 0, _out(result)
    row = _row(world)
    assert row is not None and row.get("resolved_commit") == repo.head, row
    assert not _null_rows(world)


def test_auth_first_presents_the_credential_to_the_api_only(lifecycle_world) -> None:
    """Row C control: APM_GITHUB_AUTH_FIRST=1 authenticates the commits API up front."""
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, auth_first=True)

    result = _install(world)

    assert result.returncode == 0, _out(result)
    row = _row(world)
    assert row is not None and row.get("resolved_commit") == repo.head
    assert world.services.proxy.hosts_receiving(TOKEN) <= {API_HOST, GITHUB_HOST}
    assert API_HOST in world.services.proxy.hosts_receiving(TOKEN)


def test_anonymous_not_found_still_escalates_to_the_credential(lifecycle_world) -> None:
    """Row D control: an anonymous 404 (a private repository) still escalates (unchanged)."""
    world = lifecycle_world
    repo = _Repo(world)
    _project(world)
    world.services.script(
        API_HOST,
        f"/repos/{SLUG}/commits",
        404,
        when=lambda request: TOKEN not in "".join(request.header_values()),
    )

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert (_row(world) or {}).get("resolved_commit") == repo.head
    assert API_HOST in world.services.proxy.hosts_receiving(TOKEN)


def _seed(world) -> tuple[_Repo, bytes]:
    """A converged project with a good lock row, then a new upstream commit."""
    repo = _Repo(world)
    _project(world)
    assert _install(world).returncode == 0
    lock = (world.project / "apm.lock.yaml").read_bytes()
    assert (_row(world) or {}).get("resolved_commit") == repo.head
    repo.advance()
    return repo, lock


def _refresh_lock(world):
    return run_failure_preserves_state(world, "install --update --target copilot")


@pytest.mark.parametrize("throttle", THROTTLES.values(), ids=THROTTLES.keys())
def test_update_under_throttle_moves_a_good_row_to_the_new_commit(lifecycle_world, throttle):
    """R2: an existing good row is refreshed through ls-remote, never rewritten to null."""
    world = lifecycle_world
    repo, _lock = _seed(world)
    _throttle(world, *throttle)

    result = _refresh_lock(world)

    assert result.returncode == 0, _out(result)
    assert (_row(world) or {}).get("resolved_commit") == repo.head
    assert not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) == set()


@pytest.mark.parametrize(
    "failure",
    ("throttle-and-ls-remote", "server-error"),
)
def test_update_that_cannot_resolve_keeps_the_good_row(lifecycle_world, failure: str):
    """R2/R22: a refresh that cannot learn the commit exits 1 and keeps the lock bytes."""
    world = lifecycle_world
    _repo, lock = _seed(world)
    if failure == "throttle-and-ls-remote":
        _throttle(world, *THROTTLES["403-remaining-0"])
        _break_ls_remote(world)
    else:
        world.services.script(API_HOST, f"/repos/{SLUG}/commits", 500)

    result = _refresh_lock(world)

    assert result.returncode == 1, _out(result)
    assert "csharp.instructions.md" in _out(result) or SLUG in _out(result)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    assert not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) == set()
