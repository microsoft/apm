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

import gzip
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import serve_repository
from tests.lifecycle.world.scopes import use_ado_pat
from tests.lifecycle.world.services import ADO_HOST, API_HOST, GITHUB_HOST, HOST_ALIASES
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-outcome.status_matches_state",
        "P-LAW-source.ref_cache_coherent",
        "P-LAW-auth.credentials_isolated",
        "P-OWN-host-credential-resolution",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-LAW-config.host_env_normalised_once",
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


def _throttle(world, status: int, headers: dict[str, str]) -> None:
    world.services.script(API_HOST, f"/repos/{SLUG}/commits", status, headers)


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
    return driver.run(world, "install --target copilot")


def _tree(root: Path) -> dict[str, bytes | None]:
    if not root.is_dir():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in sorted(root.rglob("*"))
    }


def test_the_non_answering_askpass_is_never_durable_state(lifecycle_world) -> None:
    """I5 (#5643, AUTH D1 v1.5): a dry run leaves APM_HOME and HOME byte-identical, and
    no command, even one whose git children went to the network, leaves an askpass
    anywhere in the world: it lives in one private temporary directory per process."""
    world = lifecycle_world
    _Repo(world)
    _project(world)
    apm_home = Path(world.env["APM_HOME"])
    before = (_tree(apm_home), _tree(world.home))

    preview = driver.run(world, "install --target copilot --dry-run")

    assert preview.returncode == 0, _out(preview)
    assert (_tree(apm_home), _tree(world.home)) == before
    result = _install(world)
    assert result.returncode == 0, _out(result)
    assert [path for path in world.root.rglob("*askpass*")] == []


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
    assert SLUG in _out(result), _out(result)
    assert _out(result).count("APM_GITHUB_AUTH_FIRST") == 1, _out(result)
    after = (
        (world.project / "apm.lock.yaml").read_bytes()
        if (world.project / "apm.lock.yaml").exists()
        else None
    )
    assert after == before, "a failed command must leave the lockfile bytes unchanged"
    assert not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) == set()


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
    return driver.run(world, "install --update --target copilot")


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
        _break_ls_remote(world)

    result = _refresh_lock(world)

    assert result.returncode == 1, _out(result)
    assert "csharp.instructions.md" in _out(result) or SLUG in _out(result)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    assert not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) == set()


# -- R63: every host (regent 14:42) --------------------------------------------
# alias -> (git host, commits API path prefix, or None for a host without one).
# Scripted routes and this oracle match the URL-decoded path (routes.py unquote).
_GITLAB_PROJECT = SLUG
EVERY_HOST = {
    "gitlab": (HOST_ALIASES["gitlab"][0], f"/api/v4/projects/{_GITLAB_PROJECT}/repository/commits"),
    "generic": (HOST_ALIASES["generic"][0], None),
}


def _host_project(world, alias: str, *files: str) -> None:
    git_host = EVERY_HOST[alias][0]
    manifest = {
        "name": "every-host-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [f"{git_host}/{SLUG}/{path}" for path in files or (FILE,)]},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env["GITHUB_APM_PAT"] = TOKEN
    world.env.pop("APM_GITHUB_AUTH_FIRST", None)


def _git_listings(world, host: str) -> int:
    """Git processes on *host* that listed refs without fetching (``git ls-remote``).

    Every git process sends one ``ls-refs`` command; a content fetch then sends
    ``command=fetch`` ending in ``done``. Counting bodies keeps the fetch that
    downloads a file from reading as a second listing.
    """
    bodies = [
        # The proxy records the raw body; git gzips larger fetch requests.
        gzip.decompress(r.body)
        if (r.header("Content-Encoding") or "").lower() == "gzip"
        else r.body
        for r in world.services.proxy.observations
        if r.host == host and r.method == "POST" and r.path.endswith("/git-upload-pack")
    ]
    ls_refs = sum(b"command=ls-refs" in body for body in bodies)
    fetches = sum(b"command=fetch" in body and b"done\n" in body for body in bodies)
    return ls_refs - fetches


def _listings(world, alias: str) -> int:
    return _git_listings(world, EVERY_HOST[alias][0])


def _commits_hits(world, alias: str, status: int) -> int:
    git_host, prefix = EVERY_HOST[alias]
    return sum(
        1
        for e in world.services.egress_log()
        if e["host"] == git_host and unquote(e["path"]).startswith(prefix) and e["status"] == status
    )


def test_gitlab_commits_api_id_locks_the_served_commit(lifecycle_world) -> None:
    """R63 cell A: GitLab's commits API JSON ``id`` is the locked commit; no listing."""
    world = lifecycle_world
    repo = _Repo(world)
    _host_project(world, "gitlab")

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert _commits_hits(world, "gitlab", 200) >= 1
    assert (_row(world) or {}).get("resolved_commit") == repo.head
    assert not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) == set()


@pytest.mark.parametrize("written", ["GitLab.com", "GITLAB.COM."])
def test_gitlab_mixed_case_file_host_locks_the_served_commit(lifecycle_world, written) -> None:
    """#5606 D1: a GitLab file declared with a mixed-case or dotted host locks its commit.

    The host is normalised once at parse, so the row is the lowercase host
    with the served commit (never a commitless row at exit 0), the file
    deploys, the token stays home, and a rerun and ``audit --ci`` change nothing.
    """
    world = lifecycle_world
    repo = _Repo(world)
    manifest = {
        "name": "mixed-case-gitlab-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [f"{written}/{SLUG}/{FILE}"]},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env["GITHUB_APM_PAT"] = TOKEN
    world.env.pop("APM_GITHUB_AUTH_FIRST", None)

    result = _install(world)

    assert result.returncode == 0, _out(result)
    data = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    rows = [r for r in data.get("dependencies") or () if r.get("repo_url")]
    assert [(r.get("host"), r.get("repo_url"), r.get("resolved_commit")) for r in rows] == [
        (EVERY_HOST["gitlab"][0], SLUG, repo.head)
    ], rows
    assert not _null_rows(world)
    deployed = world.project / ".github" / "instructions" / "csharp.instructions.md"
    assert deployed.read_text(encoding="ascii") == RULE.format("v1")
    assert world.services.proxy.hosts_receiving(TOKEN) == set()
    lock = (world.project / "apm.lock.yaml").read_bytes()
    again = _install(world)
    assert again.returncode == 0, _out(again)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    audit = driver.run(world, "audit --ci")
    assert audit.returncode == 0, _out(audit)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock


@pytest.mark.parametrize("status", (429, 500, 502), ids=("429", "500", "bad-gateway"))
def test_gitlab_degraded_api_locks_the_commit_through_one_listing(lifecycle_world, status) -> None:
    """R63 cells B and F: a degraded GitLab API recovers through ONE listing per repository."""
    world = lifecycle_world
    repo = _Repo(world)
    second = "instructions/go.instructions.md"
    (repo.repository.worktree / second).write_text(RULE.format("go"), encoding="ascii")
    repo.head = repo.factory.commit(repo.repository, message="go").sha
    _host_project(world, "gitlab", FILE, second)
    git_host, prefix = EVERY_HOST["gitlab"]
    world.services.script(git_host, prefix, status)

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert _commits_hits(world, "gitlab", status) >= 1
    rows = [
        r for r in yaml.safe_load((world.project / "apm.lock.yaml").read_text())["dependencies"]
    ]
    assert {r.get("resolved_commit") for r in rows if r.get("repo_url") == SLUG} == {repo.head}
    assert not _null_rows(world)
    assert _listings(world, "gitlab") == 1
    assert world.services.proxy.hosts_receiving(TOKEN) == set()


def test_gitlab_throttle_and_failed_listing_fail_naming_the_dependency(lifecycle_world) -> None:
    """R63 cell C: no route names the commit -> exit 1, dep named, no auth-first hint."""
    world = lifecycle_world
    _Repo(world)
    _host_project(world, "gitlab")
    git_host, prefix = EVERY_HOST["gitlab"]
    world.services.script(git_host, prefix, 429)
    world.services.script(
        git_host, f"/{SLUG}", 503, when=lambda request: "/info/refs" in request.path
    )

    result = _install(world)

    assert result.returncode == 1, _out(result)
    assert _commits_hits(world, "gitlab", 429) >= 1
    assert SLUG in _out(result) or "csharp.instructions.md" in _out(result)
    assert "APM_GITHUB_AUTH_FIRST" not in _out(result)
    assert not (world.project / "apm.lock.yaml").exists()
    assert world.services.proxy.hosts_receiving(TOKEN) == set()


def test_host_without_a_commits_api_locks_the_listed_commit(lifecycle_world) -> None:
    """R63 cell D: a generic Git host resolves the unpinned ref with its own listing."""
    world = lifecycle_world
    repo = _Repo(world)
    _host_project(world, "generic")

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert (_row(world) or {}).get("resolved_commit") == repo.head
    assert not _null_rows(world)
    assert _listings(world, "generic") == 1
    lock = (world.project / "apm.lock.yaml").read_bytes()
    before = _listings(world, "generic")
    again = _install(world)
    assert again.returncode == 0, _out(again)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    # The rerun replays the locked commit: no new listing, no API.
    assert _listings(world, "generic") == before
    frozen = driver.run(world, "install --frozen --target copilot")
    assert frozen.returncode == 0, _out(frozen)
    assert _listings(world, "generic") == before


@pytest.mark.parametrize("throttle", THROTTLES.values(), ids=THROTTLES.keys())
def test_auth_first_throttle_reuses_the_attempt_credential(lifecycle_world, throttle) -> None:
    """R63 (regent 15:44): an authenticated throttle lists with the same credential, same host."""
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, auth_first=True)
    _throttle(world, *throttle)

    result = _install(world)

    assert result.returncode == 0, _out(result)
    hits = [
        e
        for e in world.services.egress_log()
        if e["host"] == API_HOST
        and e["path"].startswith(f"/repos/{SLUG}/commits")
        and e["status"] == throttle[0]
    ]
    assert hits, "the scripted commits-API throttle was not hit"
    assert (_row(world) or {}).get("resolved_commit") == repo.head
    assert not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) <= {API_HOST, GITHUB_HOST}


# -- QL 2a: an SSH remote (any host) and Azure DevOps resolve through one listing --
_SSH_HOST = EVERY_HOST["gitlab"][0]
SSH_REMOTE = f"git@{_SSH_HOST}:{SLUG}.git"
ADO_REMOTE = f"https://{ADO_HOST}/{SLUG.split('/')[0]}/lifecycle/_git/{SLUG.split('/')[1]}"


def _declare(world, remote: str) -> None:
    manifest = {
        "name": "every-host-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [{"git": remote, "path": FILE}]},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env["GITHUB_APM_PAT"] = TOKEN
    world.env.pop("APM_GITHUB_AUTH_FIRST", None)


def _ssh_via_https(world) -> None:
    """Rewrite the SSH remote to the world's HTTPS origin (git ``insteadOf``)."""
    count = int(world.env.get("GIT_CONFIG_COUNT", "0") or "0")
    world.env["GIT_CONFIG_COUNT"] = str(count + 1)
    world.env[f"GIT_CONFIG_KEY_{count}"] = f"url.https://{_SSH_HOST}/{SLUG}.git.insteadOf"
    world.env[f"GIT_CONFIG_VALUE_{count}"] = SSH_REMOTE


def _rows(world) -> list[dict]:
    path = world.project / "apm.lock.yaml"
    if not path.exists():
        return []
    return list((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("dependencies") or ())


def _break_listing(world, host: str) -> None:
    world.services.script(host, "/", 503, when=lambda request: "/info/refs" in request.path)


def test_ssh_remote_on_an_api_host_locks_through_one_listing(lifecycle_world) -> None:
    """R63 cell E: an SSH remote skips the commits API; its listing names the commit.

    A failed listing on ``install --update`` exits 1 and keeps the good row.
    """
    world = lifecycle_world
    repo = _Repo(world)
    _declare(world, SSH_REMOTE)
    _ssh_via_https(world)

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert [r.get("resolved_commit") for r in _rows(world)] == [repo.head]
    assert _commits_hits(world, "gitlab", 200) == 0
    assert _git_listings(world, _SSH_HOST) == 1
    assert world.services.proxy.hosts_receiving(TOKEN) == set()

    lock = (world.project / "apm.lock.yaml").read_bytes()
    repo.advance()
    _break_listing(world, _SSH_HOST)
    update = driver.run(world, "install --update --target copilot")

    assert update.returncode == 1, _out(update)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    assert not _null_rows(world)


def test_azure_devops_unpinned_ref_locks_the_listed_commit(lifecycle_world) -> None:
    """R63 (D-d): an Azure DevOps branch ref resolves with one PAT-authenticated listing."""
    world = lifecycle_world
    repo = _Repo(world)
    _declare(world, ADO_REMOTE)
    use_ado_pat(world)
    world.services.require_ado_auth()

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert [r.get("resolved_commit") for r in _rows(world)] == [repo.head]
    assert not _null_rows(world)
    assert _git_listings(world, ADO_HOST) == 1
    assert world.services.proxy.hosts_receiving(TOKEN) == set()
    lock = (world.project / "apm.lock.yaml").read_bytes()
    again = _install(world)
    assert again.returncode == 0, _out(again)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    # The rerun replays the locked commit: no new listing.
    assert _git_listings(world, ADO_HOST) == 1


def test_azure_devops_failed_listing_fails_naming_the_dependency(lifecycle_world) -> None:
    """R63 (D-d): no listing for an Azure DevOps branch ref -> exit 1, no lockfile."""
    world = lifecycle_world
    _Repo(world)
    _declare(world, ADO_REMOTE)
    use_ado_pat(world)
    _break_listing(world, ADO_HOST)

    result = _install(world)

    assert result.returncode == 1, _out(result)
    assert SLUG.split("/")[1] in _out(result)
    assert not (world.project / "apm.lock.yaml").exists()


# -- negative controls for the listing oracle (QL R69) ---------------------------
_LS_REFS = b"0014command=ls-refs\n0001000dpeel\n0000"
_ROUND = b"0012command=fetch\n00010032have " + b"a" * 40 + b"\n0000"
_DONE = b"0012command=fetch\n00010032want " + b"b" * 40 + b"\n0009done\n0000"


class _Seen(SimpleNamespace):
    def header(self, name: str) -> str | None:
        return dict(self.headers).get(name)


def _seen(body: bytes, *, gzipped: bool = False) -> _Seen:
    return _Seen(
        host="gitlab.com",
        method="POST",
        path=f"/{SLUG}.git/git-upload-pack",
        body=gzip.compress(body) if gzipped else body,
        headers=(("Content-Encoding", "gzip"),) if gzipped else (),
    )


@pytest.mark.parametrize(
    ("bodies", "listings"),
    (
        ((_seen(_LS_REFS),), 1),
        ((_seen(_LS_REFS), _seen(_LS_REFS)), 2),
        ((_seen(_LS_REFS), _seen(_ROUND), _seen(_ROUND), _seen(_DONE)), 0),
        ((_seen(_LS_REFS), _seen(_DONE, gzipped=True)), 0),
        ((_seen(_LS_REFS), _seen(_LS_REFS), _seen(_DONE)), 1),
    ),
    ids=("one-listing", "two-listings", "fetch-rounds", "gzipped-fetch", "listing-plus-fetch"),
)
def test_listing_oracle_classifies_upload_pack_bodies(bodies, listings) -> None:
    """A negotiation round without ``done`` is not a fetch; a gzipped fetch still is."""
    world = SimpleNamespace(services=SimpleNamespace(proxy=SimpleNamespace(observations=bodies)))
    _assert_listings_seen(world, "gitlab.com", listings)


def _assert_listings_seen(world, host: str, expected: int) -> None:
    """Egress oracle: *expected* ref listings reached *host*."""
    assert _git_listings(world, host) == expected


def test_listing_oracle_sees_a_genuine_second_listing(lifecycle_world, tmp_path) -> None:
    """Negative control: two real ``git ls-remote`` count 2; a content fetch adds none."""
    world = lifecycle_world
    _Repo(world)
    host = EVERY_HOST["gitlab"][0]
    url = f"https://{host}/{SLUG}.git"

    def git(*args: str) -> None:
        result = subprocess.run(
            ("git", *args), env=world.env, capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, result.stderr

    git("ls-remote", url)
    assert _git_listings(world, host) == 1
    git("ls-remote", url)
    assert _git_listings(world, host) == 2
    git("clone", "--quiet", "--depth", "1", url, str(tmp_path / "clone"))
    assert _git_listings(world, host) == 2


def test_a_file_and_the_package_of_one_repo_share_one_listing(lifecycle_world) -> None:
    """R-d: under a GitLab 429, the package's commit admission reuses the file's listing.

    One ``git ls-remote`` per repository per run, and both rows lock the listed commit.
    """
    world = lifecycle_world
    repo = _Repo(world)
    tree = repo.repository.worktree
    (tree / "apm.yml").write_text("name: rules\nversion: 1.0.0\n", encoding="ascii")
    (tree / ".apm/instructions").mkdir(parents=True)
    (tree / ".apm/instructions/pkg.instructions.md").write_text(RULE.format("pkg"), "ascii")
    repo.head = repo.factory.commit(repo.repository, message="package").sha
    git_host, prefix = EVERY_HOST["gitlab"]
    manifest = {
        "name": "every-host-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [f"{git_host}/{SLUG}/{FILE}", f"{git_host}/{SLUG}"]},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env.pop("APM_GITHUB_AUTH_FIRST", None)
    world.services.script(git_host, prefix, 429)

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert _commits_hits(world, "gitlab", 429) >= 1
    assert {r.get("resolved_commit") for r in _rows(world)} == {repo.head}
    assert len(_rows(world)) == 2
    assert _listings(world, "gitlab") == 1


# -- #5552 M2/M4: a package and a file of one repository share ONE listing --------
_GITLAB_PAT = "glpat-" + "ListingMemo5552Pat".ljust(20, "0")


@pytest.mark.parametrize(
    ("status", "package_first", "token"),
    (
        (429, False, True),
        (500, False, True),
        (429, True, True),
        (429, True, False),
    ),
    ids=("429", "500", "package-first-429", "package-first-no-token-429"),
)
def test_package_and_file_of_one_repository_list_once_per_run(
    lifecycle_world, status, package_first, token
) -> None:
    """R-d: the package (admission) and the file (degraded API) share one listing,
    in either manifest order and with or without an APM token; the no-op rerun
    and ``--frozen`` list nothing."""
    world = lifecycle_world
    repo = _Repo(world)
    (repo.repository.worktree / "apm.yml").write_text(
        "name: rules\nversion: 1.0.0\n", encoding="ascii"
    )
    # A package needs a primitive under .apm/ to install (QL 19:20: the oracle must run).
    primitive = repo.repository.worktree / ".apm" / "instructions" / "pkg.instructions.md"
    primitive.parent.mkdir(parents=True)
    primitive.write_text(RULE.format("pkg"), encoding="ascii")
    repo.head = repo.factory.commit(repo.repository, message="package").sha
    git_host, prefix = EVERY_HOST["gitlab"]
    manifest = {
        "name": "every-host-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [f"{git_host}/{SLUG}/{FILE}", f"{git_host}/{SLUG}"]},
    }
    if package_first:
        manifest["dependencies"]["apm"].reverse()
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    if token:
        world.env["GITLAB_APM_PAT"] = _GITLAB_PAT
    else:
        world.env.pop("GITLAB_APM_PAT", None)
    world.env.pop("APM_GITHUB_AUTH_FIRST", None)
    world.services.script(git_host, prefix, status)

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert _commits_hits(world, "gitlab", status) >= 1
    assert {r.get("resolved_commit") for r in _rows(world) if r.get("repo_url") == SLUG} == {
        repo.head
    }
    assert not _null_rows(world)
    assert _listings(world, "gitlab") == 1
    lock = (world.project / "apm.lock.yaml").read_bytes()
    again = _install(world)
    assert again.returncode == 0, _out(again)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    assert _listings(world, "gitlab") == 1
    frozen = driver.run(world, "install --frozen --target copilot")
    assert frozen.returncode == 0, _out(frozen)
    assert _listings(world, "gitlab") == 1
    assert world.services.proxy.hosts_receiving(_GITLAB_PAT) <= {git_host}


# -- #5643: a listing 403 git shows without its body, then a clone, same origin --

SECOND = "throttle5552/skills"
_THROTTLE_BODY = b'{"message": "API rate limit exceeded for 203.0.113.7."}'


def _second_package(world) -> None:
    factory = LocalGitRepositoryFactory(world.root / "throttle-repos-2", env=world.env)
    tree = world.root / "throttle-src-2"
    (tree / ".apm" / "instructions").mkdir(parents=True)
    (tree / "apm.yml").write_text("name: skills\nversion: 1.0.0\n", encoding="ascii")
    (tree / ".apm" / "instructions" / "go.instructions.md").write_text(
        RULE.format("go"), encoding="ascii"
    )
    repository = factory.create("throttle5552-skills", source_tree=tree)
    factory.commit(repository, message="v1")
    serve_repository(world, SECOND, repository.origin)


def _throttle_origin(world) -> None:
    """The commits API and every git ref listing on the origin are throttled; git
    reports the listing as a plain 403 (it never shows the body)."""
    world.services.script(API_HOST, "/repos/throttle5552/", 403, {"X-RateLimit-Remaining": "0"})
    world.services.script(
        GITHUB_HOST,
        "/throttle5552/",
        403,
        {"X-RateLimit-Remaining": "0", "Content-Type": "application/json"},
        body=_THROTTLE_BODY,
        when=lambda request: "/info/refs" in request.path,
    )


@pytest.mark.parametrize("deps", ["file-and-package", "package"])
@pytest.mark.parametrize("github_host", ["github.com", "github.com.", "GITHUB.COM"])
def test_a_throttled_listing_and_clone_never_send_the_credential(
    lifecycle_world, github_host, deps
) -> None:
    """Throttled commits API, then a listing and a clone (a package dependency) on the
    same origin, both throttled behind a body git hides: exit 1 naming the dependency
    and APM_GITHUB_AUTH_FIRST, no lock row, and no request carries Authorization."""
    world = lifecycle_world
    _Repo(world)
    _second_package(world)
    _project(world)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [DEP, SECOND] if deps == "file-and-package" else [SECOND]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env["GITHUB_HOST"] = github_host
    _throttle_origin(world)

    result = _install(world)

    out = _out(result)
    assert result.returncode == 1, out
    assert SECOND in out, out  # the package dependency fails in both variants
    if deps == "file-and-package":
        assert SLUG in out, out  # both dependencies fail and are listed
    assert "HTTP 403" in out and "rate limit" in out, out
    # One remedy per failing dependency.
    assert out.count("APM_GITHUB_AUTH_FIRST") == (1 if deps == "package" else 2), out
    assert _row(world) is None and not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) == set()
    assert _authorized(world) == []


def _authorized(world) -> list[tuple[str, str]]:
    """``(host, path)`` of every request that carried an Authorization header."""
    return [
        (observation.host, observation.path)
        for observation in world.services.proxy.observations
        if any(name.lower() == "authorization" for name, _value in observation.headers)
    ]


def _git_paths(world, prefix: str) -> list[str]:
    """Git smart-HTTP requests on github.com under *prefix* (listing, clone, fetch)."""
    return [
        entry["path"]
        for entry in world.services.egress_log()
        if entry["host"] == GITHUB_HOST
        and entry["path"].startswith(prefix)
        and ("/info/refs" in entry["path"] or entry["path"].endswith("git-upload-pack"))
    ]


# -- R160: the probe asks the origin git contacts after url.insteadOf --

MIRROR = "mirror5643/skills"


def _mirror(world) -> None:
    """``https://github.com/throttle5552/skills`` reaches ``github.com/mirror5643/skills``
    through the user's url.insteadOf; the mirror serves the same repository."""
    serve_repository(world, MIRROR, world.services.served_repository(SECOND))
    count = int(world.env.get("GIT_CONFIG_COUNT", "0") or "0")
    world.env["GIT_CONFIG_COUNT"] = str(count + 1)
    world.env[f"GIT_CONFIG_KEY_{count}"] = f"url.https://{GITHUB_HOST}/{MIRROR}.insteadOf"
    world.env[f"GIT_CONFIG_VALUE_{count}"] = f"https://{GITHUB_HOST}/{SECOND}"


def _mirror_project(world) -> None:
    _second_package(world)
    _project(world)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [SECOND]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    _mirror(world)


_HELPER = """import sys
from pathlib import Path

if sys.argv[1:] == ["get"]:
    sys.stdin.read()
    with Path({log!r}).open("a", encoding="utf-8") as log:
        log.write("get\\n")
    sys.stdout.write("username=x-access-token\\npassword={token}\\n")
"""


def _counting_credential_helper(world) -> Path:
    """The only credential source: a git credential helper that records each lookup."""
    log = world.root / "credential-lookups.log"
    script = world.root / "credential-helper.py"
    script.write_text(_HELPER.format(log=str(log), token=TOKEN), encoding="utf-8")
    world.env.pop("GITHUB_APM_PAT", None)
    count = int(world.env.get("GIT_CONFIG_COUNT", "0") or "0")
    world.env["GIT_CONFIG_COUNT"] = str(count + 1)
    world.env[f"GIT_CONFIG_KEY_{count}"] = "credential.helper"
    world.env[f"GIT_CONFIG_VALUE_{count}"] = (
        f"!{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
    )
    return log


@pytest.mark.parametrize("rest", ["ok", "throttled"])
def test_a_mirror_auth_challenge_gets_the_credential_on_its_own_origin_only(
    lifecycle_world, rest
) -> None:
    """The mirror asks for credentials (401 to anonymous requests): the credential is
    resolved once and goes only to the dependency's origin, on the mirror's repository;
    nothing is asked of the rewritten URL. With the commits API throttled first, the
    throttle resolves nothing and never masks the mirror's own challenge (#3185)."""
    world = lifecycle_world
    _mirror_project(world)
    lookups = _counting_credential_helper(world)
    if rest == "throttled":
        world.services.script(API_HOST, "/repos/", 403, {"X-RateLimit-Remaining": "0"})
    world.services.script(
        GITHUB_HOST,
        f"/{MIRROR}",
        401,
        {"WWW-Authenticate": 'Basic realm="GitHub"'},
        when=lambda request: TOKEN not in "".join(request.header_values()),
    )

    result = _install(world)

    assert result.returncode == 0, _out(result)
    # One resolution at the owner, for the mirror's challenge (the throttle adds none).
    resolved = lookups.read_text(encoding="utf-8").splitlines() if lookups.exists() else []
    assert resolved == ["get"], resolved
    authorized = _authorized(world)
    assert authorized, "the mirror's challenge was answered"
    # Every credentialed request goes to the dependency's origin (github.com:443),
    # on the mirror's repository; none anywhere else.
    assert {host for host, _path in authorized} == {GITHUB_HOST}, authorized
    assert all(path.startswith(f"/{MIRROR}") for _host, path in authorized), authorized
    assert _git_paths(world, f"/{SECOND}") == []
    # Several git operations (listing, clone, reachability) may each carry the managed
    # token; every Authorization sent is that token, never prompt text.
    junk = [
        (observation.host, observation.path)
        for observation in world.services.proxy.observations
        if any(name.lower() == "authorization" for name, _v in observation.headers)
        and TOKEN not in "".join(observation.header_values())
    ]
    assert junk == []


def test_a_throttled_mirror_never_receives_the_credential(lifecycle_world) -> None:
    """The mirror answers the anonymous listing with a throttle git hides: exit 1 naming
    the dependency and APM_GITHUB_AUTH_FIRST, no lock row, no Authorization anywhere."""
    world = lifecycle_world
    _mirror_project(world)
    world.services.script(API_HOST, "/repos/", 403, {"X-RateLimit-Remaining": "0"})
    world.services.script(
        GITHUB_HOST,
        f"/{MIRROR}",
        403,
        {"X-RateLimit-Remaining": "0", "Content-Type": "application/json"},
        body=_THROTTLE_BODY,
        when=lambda request: "/info/refs" in request.path,
    )

    result = _install(world)

    out = _out(result)
    assert result.returncode == 1, out
    assert SECOND in out and out.count("APM_GITHUB_AUTH_FIRST") == 1, out
    assert _row(world) is None and not _null_rows(world)
    assert _authorized(world) == []
    assert world.services.proxy.hosts_receiving(TOKEN) == set()
    assert _git_paths(world, f"/{SECOND}") == []


def test_a_rewrite_to_another_host_is_refused_before_any_contact(lifecycle_world) -> None:
    """A url.insteadOf to another host is refused before git contacts either host, and
    no credential is sent."""
    world = lifecycle_world
    _second_package(world)
    _project(world)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [SECOND]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    other = HOST_ALIASES["generic"][0]
    count = int(world.env.get("GIT_CONFIG_COUNT", "0") or "0")
    world.env["GIT_CONFIG_COUNT"] = str(count + 1)
    world.env[f"GIT_CONFIG_KEY_{count}"] = f"url.https://{other}/.insteadOf"
    world.env[f"GIT_CONFIG_VALUE_{count}"] = f"https://{GITHUB_HOST}/"

    result = _install(world)

    assert result.returncode == 1, _out(result)
    assert [e for e in world.services.egress_log() if e["host"] == other] == []
    assert world.services.proxy.hosts_receiving(TOKEN) == set()


def test_a_mirror_on_another_host_is_refused_before_any_contact(lifecycle_world) -> None:
    """A url.insteadOf to a second server (which would answer 401) is refused before git
    contacts it: no request reaches the mirror, none carries a credential, and the
    command fails naming the mirror once."""
    world = lifecycle_world
    _second_package(world)
    _project(world)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [SECOND]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    other = HOST_ALIASES["generic"][0]
    world.services.script(other, "/", 401, {"WWW-Authenticate": 'Basic realm="mirror"'})
    count = int(world.env.get("GIT_CONFIG_COUNT", "0") or "0")
    world.env["GIT_CONFIG_COUNT"] = str(count + 1)
    world.env[f"GIT_CONFIG_KEY_{count}"] = f"url.https://{other}/.insteadOf"
    world.env[f"GIT_CONFIG_VALUE_{count}"] = f"https://{GITHUB_HOST}/"

    result = _install(world)

    out = _out(result)
    assert result.returncode == 1, out
    assert [e for e in world.services.egress_log() if e["host"] == other] == []
    assert _authorized(world) == []
    assert world.services.proxy.hosts_receiving(TOKEN) == set()
    assert out.count(other) == 1, out
    # One line names the dependency, the rule and the remedy.
    assert (
        f"{GITHUB_HOST}/{SECOND}: Git remote must not rewrite to a different network host" in out
    ), out
    assert "remove the unsafe rule" in out, out


_MIRROR_PORT = 8443


def test_a_challenging_mirror_on_another_port_gets_no_credential(lifecycle_world) -> None:
    """A url.insteadOf to the same host on another port (another origin) that answers
    401: the challenge is served, yet no request carries the credential; the command
    fails naming the mirror once, with the credential-helper remedy."""
    world = lifecycle_world
    _second_package(world)
    _project(world)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [SECOND]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    serve_repository(world, MIRROR, world.services.served_repository(SECOND))
    world.services.script(
        GITHUB_HOST,
        f"/{MIRROR}",
        401,
        {"WWW-Authenticate": 'Basic realm="mirror"'},
    )
    mirror = f"{GITHUB_HOST}:{_MIRROR_PORT}"
    count = int(world.env.get("GIT_CONFIG_COUNT", "0") or "0")
    world.env["GIT_CONFIG_COUNT"] = str(count + 1)
    world.env[f"GIT_CONFIG_KEY_{count}"] = f"url.https://{mirror}/{MIRROR}.insteadOf"
    world.env[f"GIT_CONFIG_VALUE_{count}"] = f"https://{GITHUB_HOST}/{SECOND}"

    result = _install(world)

    out = _out(result)
    assert result.returncode == 1, out
    challenged = [
        e
        for e in world.services.egress_log()
        if e["host"] == GITHUB_HOST and e["path"].startswith(f"/{MIRROR}") and e["status"] == 401
    ]
    assert challenged, "the mirror's 401 was served"
    assert _authorized(world) == []
    assert world.services.proxy.hosts_receiving(TOKEN) == set()
    assert out.count(f"{mirror}, which git uses for") == 1, out
    assert f"Configure a git credential helper for {mirror}" in out, out


# -- R146: GHE Cloud and GHES under the same listing and clone throttle --


@pytest.mark.parametrize("alias", ["ghe", "ghes"])
def test_an_enterprise_listing_throttle_keeps_the_credential_on_its_host(
    lifecycle_world, alias
) -> None:
    """Every listing and clone on the enterprise host answers a throttle git hides: exit
    1 naming the dependency, no lock row, and the credential reaches no other host."""
    world = lifecycle_world
    _second_package(world)
    host, _org = HOST_ALIASES[alias]
    api = f"api.{host}" if alias == "ghe" else host
    manifest = {
        "name": "throttle-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [f"{host}/{SECOND}"]},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env["GITHUB_APM_PAT"] = TOKEN
    world.env.pop("APM_GITHUB_AUTH_FIRST", None)
    if alias == "ghes":
        world.env["GITHUB_HOST"] = host
    world.services.script(
        api,
        "/",
        403,
        {"X-RateLimit-Remaining": "0"},
        when=lambda request: "/repos/" in request.path,
    )
    world.services.script(
        host,
        "/throttle5552/",
        403,
        {"X-RateLimit-Remaining": "0", "Content-Type": "application/json"},
        body=_THROTTLE_BODY,
        when=lambda request: "/info/refs" in request.path,
    )

    result = _install(world)

    out = _out(result)
    assert result.returncode == 1, out
    assert SECOND in out, out
    assert _row(world) is None and not _null_rows(world)
    assert world.services.proxy.hosts_receiving(TOKEN) <= {host, api}
    assert {h for h, _p in _authorized(world)} <= {host, api}


# -- RT 46555712929: a throttle git shows as text while verifying a commit --

_TEXT_THROTTLE = (
    b"You have exceeded a secondary rate limit. Please wait a few minutes before you try again.\n"
)


def _text_throttle_after_first_listing(world) -> None:
    """The first listing is served; every later info/refs on the origin answers 403
    with a plain-text throttle body, which git prints as a ``remote:`` line."""
    seen = {"listings": 0}

    def later(request) -> bool:
        if "/info/refs" not in request.path:
            return False
        seen["listings"] += 1
        return seen["listings"] > 1

    world.services.script(
        GITHUB_HOST,
        "/throttle5552/",
        403,
        {"Content-Type": "text/plain; charset=utf-8"},
        body=_TEXT_THROTTLE,
        when=later,
    )


def _text_throttle_every_listing(world) -> None:
    """Every info/refs on the origin answers 403 with a plain-text throttle body."""
    world.services.script(
        GITHUB_HOST,
        "/throttle5552/",
        403,
        {"Content-Type": "text/plain; charset=utf-8"},
        body=_TEXT_THROTTLE,
        when=lambda request: "/info/refs" in request.path,
    )


def test_a_text_throttle_while_verifying_a_commit_fails_naming_the_remedy(lifecycle_world) -> None:
    """A pinned commit is verified at the origin; a text throttle there names the remedy.

    A default-branch dependency reads its commit from the one listing (#6014), so
    the commit that still needs a separate check is a pinned one.
    """
    world = lifecycle_world
    _second_package(world)
    _project(world)
    head = subprocess.run(
        ["git", "-C", str(world.services.served_repository(SECOND)), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=world.env,
    ).stdout.strip()
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [f"{SECOND}#{head}"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    lock_path = world.project / "apm.lock.yaml"
    before = lock_path.read_bytes() if lock_path.exists() else None
    _text_throttle_every_listing(world)

    result = _install(world)

    out = _out(result)
    assert result.returncode == 1, out
    assert (lock_path.read_bytes() if lock_path.exists() else None) == before
    assert not _null_rows(world)
    assert (
        "GitHub rate-limited the anonymous request to github.com while verifying that commit" in out
    ), out
    assert "is reachable (HTTP 403 rate limit)" in out, out
    assert out.count("APM_GITHUB_AUTH_FIRST") == 1, out
    assert _authorized(world) == []


def test_a_default_branch_update_needs_one_listing_under_a_later_throttle(lifecycle_world) -> None:
    """#6014: an update of a default-branch dependency reads its new commit from one listing."""
    world = lifecycle_world
    _second_package(world)
    _project(world)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [SECOND]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    assert _install(world).returncode == 0
    repo = world.services.served_repository(SECOND)
    tree = world.root / "throttle-update"
    subprocess.run(["git", "clone", "-q", str(repo), str(tree)], check=True, env=world.env)
    (tree / ".apm" / "instructions" / "go.instructions.md").write_text(
        RULE.format("go v2"), encoding="ascii"
    )
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(tree), "add", "."], check=True, env=world.env)
    subprocess.run(
        ["git", "-C", str(tree), *ident, "commit", "-q", "-m", "v2"], check=True, env=world.env
    )
    subprocess.run(["git", "-C", str(tree), "push", "-q"], check=True, env=world.env)
    v2 = subprocess.run(
        ["git", "-C", str(tree), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=world.env,
    ).stdout.strip()
    _text_throttle_after_first_listing(world)

    seen_before = len(world.services.proxy.observations)

    result = _refresh_lock(world)

    out = _out(result)
    assert result.returncode == 0, out
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert {row.get("resolved_commit") for row in lock["dependencies"]} == {v2}, lock
    ref_requests = [
        r
        for r in world.services.proxy.observations[seen_before:]
        if r.host == GITHUB_HOST and r.method == "GET" and "/info/refs" in r.path
    ]
    assert len(ref_requests) == 1, [(r.method, r.path) for r in ref_requests]
    assert _authorized(world) == []


@pytest.mark.parametrize("op", ["install", "update"])
def test_a_default_branch_with_every_listing_throttled_fails_closed_without_a_credential(
    lifecycle_world, op
) -> None:
    """#6014: a default-branch dependency whose every listing is throttled fails closed."""
    world = lifecycle_world
    _second_package(world)
    _project(world)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [SECOND]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    lock_path = world.project / "apm.lock.yaml"
    if op == "update":
        assert _install(world).returncode == 0
    before = lock_path.read_bytes() if lock_path.exists() else None
    _text_throttle_every_listing(world)
    result = _install(world) if op == "install" else _refresh_lock(world)
    out = _out(result)
    assert result.returncode == 1, out
    assert SECOND in out, out
    flat = " ".join(out.split())
    assert (
        "GitHub rate-limited the anonymous request to github.com (HTTP 403 rate limit), "
        "and APM sends no credential on a rate limit. Set APM_GITHUB_AUTH_FIRST=1 to "
        "authenticate GitHub requests up front" in flat
    ), out
    assert flat.count("APM_GITHUB_AUTH_FIRST") == 1, out
    assert (lock_path.read_bytes() if lock_path.exists() else None) == before
    assert not _null_rows(world)
    assert _authorized(world) == []


@pytest.mark.parametrize("op", ["install", "update"])
def test_a_text_throttle_while_verifying_a_moved_pin_fails_naming_the_remedy(
    lifecycle_world, op
) -> None:
    """A pin moved to a new commit is verified at the origin; a text throttle there
    names the remedy, for update as for install (the old update oracle, reachable form)."""
    world = lifecycle_world
    _second_package(world)
    _project(world)
    repo = world.services.served_repository(SECOND)

    def rev(path) -> str:
        return subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            env=world.env,
        ).stdout.strip()

    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [f"{SECOND}#{rev(repo)}"]
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    assert _install(world).returncode == 0
    tree = world.root / "throttle-moved-pin"
    subprocess.run(["git", "clone", "-q", str(repo), str(tree)], check=True, env=world.env)
    (tree / ".apm" / "instructions" / "go.instructions.md").write_text(
        RULE.format("go v2"), encoding="ascii"
    )
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(tree), "add", "."], check=True, env=world.env)
    subprocess.run(
        ["git", "-C", str(tree), *ident, "commit", "-q", "-m", "v2"], check=True, env=world.env
    )
    subprocess.run(["git", "-C", str(tree), "push", "-q"], check=True, env=world.env)
    manifest["dependencies"]["apm"] = [f"{SECOND}#{rev(tree)}"]
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    lock_path = world.project / "apm.lock.yaml"
    before = lock_path.read_bytes()
    _text_throttle_every_listing(world)

    result = _install(world) if op == "install" else _refresh_lock(world)

    out = _out(result)
    assert result.returncode == 1, out
    assert lock_path.read_bytes() == before
    assert not _null_rows(world)
    assert (
        "GitHub rate-limited the anonymous request to github.com while verifying that commit" in out
    ), out
    assert "is reachable (HTTP 403 rate limit)" in out, out
    assert out.count("APM_GITHUB_AUTH_FIRST") == 1, out
    assert _authorized(world) == []


# -- #5672 / R162: credential resolution only after the origin denies (D1) ------
_HELPER_PASSWORD = "ghp_" + "LazyHelper5672Sentinel".ljust(36, "0")


def _sentinels(world):
    """No token in the env; a logging credential helper for github.com; a logging gh.

    Every credential source APM can consult without an env token is a sentinel,
    so each resolution is counted where it happens.
    """
    from pathlib import Path

    from tests.utils.local_ado_org_fixture import install_logging_credential_helper

    for name in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN", "APM_GITHUB_AUTH_FIRST"):
        world.env.pop(name, None)
    helper = install_logging_credential_helper(
        Path(world.env["GIT_CONFIG_GLOBAL"]),
        world.root / "sentinel-helper",
        username="x-access-token",
        password=_HELPER_PASSWORD,
        hosts=(GITHUB_HOST, API_HOST),
    )
    shims = world.root / "sentinel-bin"
    shims.mkdir()
    gh_log = shims / "gh.log"
    gh = shims / "gh"
    gh.write_text(f'#!/bin/sh\necho "$*" >> "{gh_log}"\nexit 1\n', encoding="ascii")
    gh.chmod(0o755)
    world.env["PATH"] = f"{shims}:{world.env['PATH']}"
    manifest = {"name": "lazy-consumer", "version": "1.0.0", "dependencies": {"apm": [DEP]}}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return helper, gh_log


def _gh_calls(gh_log) -> list[str]:
    return gh_log.read_text(encoding="ascii").splitlines() if gh_log.exists() else []


@pytest.mark.parametrize("listing", ["ok", "failed"])
@pytest.mark.parametrize("throttle", THROTTLES.values(), ids=THROTTLES.keys())
def test_a_throttle_resolves_no_credential_from_any_source(
    lifecycle_world, throttle, listing
) -> None:
    """R162 (a): a rate limit never consults gh or the credential helper (D1(a))."""
    world = lifecycle_world
    repo = _Repo(world)
    helper, gh_log = _sentinels(world)
    _throttle(world, *throttle)
    if listing == "failed":
        _break_ls_remote(world)

    result = _install(world)

    assert helper.gets() == ()
    assert _gh_calls(gh_log) == []
    assert world.services.proxy.hosts_receiving(_HELPER_PASSWORD) == set()
    if listing == "ok":
        assert result.returncode == 0, _out(result)
        assert (_row(world) or {}).get("resolved_commit") == repo.head
    else:
        assert result.returncode == 1, _out(result)
        assert _null_rows(world) == []


@pytest.mark.parametrize("form", ["file", "package", "dict"])
def test_an_anonymous_success_resolves_no_credential(lifecycle_world, form) -> None:
    """R152: on github.com an anonymous success reads no credential source in any caller
    (validation, listing, clone, file download, listing memo), for each dependency form."""
    world = lifecycle_world
    repo = _Repo(world)
    _second_package(world)
    helper, gh_log = _sentinels(world)
    dep = {
        "file": DEP,
        "package": SECOND,
        "dict": {"git": f"https://{GITHUB_HOST}/{SLUG}.git", "path": FILE},
    }[form]
    manifest = {"name": "lazy-consumer", "version": "1.0.0", "dependencies": {"apm": [dep]}}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert helper.gets() == ()
    assert _gh_calls(gh_log) == []
    assert world.services.proxy.hosts_receiving(_HELPER_PASSWORD) == set()
    if form != "package":
        assert (_row(world) or {}).get("resolved_commit") == repo.head


def test_auth_first_reads_one_credential_for_the_dependency(lifecycle_world) -> None:
    """R152 exclusion: APM_GITHUB_AUTH_FIRST=1 keeps auth-first, and every caller
    (validation, commits API, listing, file download) shares one resolution."""
    world = lifecycle_world
    repo = _Repo(world)
    helper, _gh_log = _sentinels(world)
    world.env["APM_GITHUB_AUTH_FIRST"] = "1"

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert (_row(world) or {}).get("resolved_commit") == repo.head
    assert len(helper.gets()) == 1, helper.events()
    assert world.services.proxy.hosts_receiving(_HELPER_PASSWORD) <= {API_HOST, GITHUB_HOST}


@pytest.mark.parametrize("denial", [401, 404], ids=["challenge-401", "private-404"])
def test_a_denial_resolves_exactly_one_credential_for_the_origin(lifecycle_world, denial) -> None:
    """R162 (b)/(c): a 401, or the 404 that hides a private repository, resolves once."""
    world = lifecycle_world
    repo = _Repo(world)
    helper, _gh_log = _sentinels(world)
    world.services.script(
        API_HOST,
        f"/repos/{SLUG}/commits",
        denial,
        {"WWW-Authenticate": 'Basic realm="GitHub"'} if denial == 401 else {},
        when=lambda request: _HELPER_PASSWORD not in "".join(request.header_values()),
    )

    result = _install(world)

    assert result.returncode == 0, _out(result)
    assert (_row(world) or {}).get("resolved_commit") == repo.head
    assert len(helper.gets()) == 1, helper.events()
    assert world.services.proxy.hosts_receiving(_HELPER_PASSWORD) <= {API_HOST, GITHUB_HOST}
    assert API_HOST in world.services.proxy.hosts_receiving(_HELPER_PASSWORD)


# -- #5672 / R166 (C): GHES is auth-first: one credential read, before its first request --
_GHES = HOST_ALIASES["ghes"][0]
_MARKER = "/__credential_helper_marker"
_GH_MARKER = "/__gh_marker"
_MARKER_HELPER = """\
import json, ssl, sys, urllib.request

action = sys.argv[1] if len(sys.argv) > 1 else ""
stdin = "" if MARKER == "/__gh_marker" else sys.stdin.read()  # gh is not fed stdin
fields = dict(line.split("=", 1) for line in stdin.splitlines() if "=" in line)
with open(LOG, "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"action": action, "host": fields.get("host", "")}) + "\\n")
if action == "get" or MARKER == "/__gh_marker":
    # One marker through the world proxy: its ordered log sequences this call.
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"https": PROXY}),
            urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=CA)),
        )
        opener.open("https://" + MARK_HOST + MARKER, timeout=10).close()
    except Exception:
        pass
    if PASSWORD and fields.get("host", "").lower() == MARK_HOST:
        print("username=x-access-token")
        print("password=" + PASSWORD)
    if not PASSWORD:
        sys.exit(1)
"""


def _marker_script(world, root, marker: str, *, answers: bool) -> Path:
    """A launcher that logs its call and sends *marker* through the world proxy."""
    import stat
    import sys

    root.mkdir()
    script = root / "marker.py"
    script.write_text(
        f"LOG = {str(root / 'calls.jsonl')!r}\n"
        f"PROXY = {world.services.proxy_url!r}\n"
        f"CA = {world.env['REQUESTS_CA_BUNDLE']!r}\n"
        f"MARK_HOST = {_GHES!r}\nMARKER = {marker!r}\n"
        f"PASSWORD = {(_HELPER_PASSWORD if answers else '')!r}\n" + _MARKER_HELPER,
        encoding="ascii",
    )
    launcher = root / "launch"
    launcher.write_text(f'#!/bin/sh\nexec {sys.executable} {script} "$@"\n', encoding="ascii")
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    return launcher


def _marker_helper(world) -> None:
    """A credential helper and a ``gh`` that each send a marker through the world proxy,
    so the proxy's ordered log sequences every credential source APM can consult."""
    import shutil

    helper = _marker_script(world, world.root / "marker-helper", _MARKER, answers=True)
    with Path(world.env["GIT_CONFIG_GLOBAL"]).open("a", encoding="utf-8") as config:
        config.write(f"[credential]\n\thelper = {helper}\n")
    gh = _marker_script(world, world.root / "marker-gh", _GH_MARKER, answers=False)
    shims = world.root / "marker-bin"
    shims.mkdir()
    shutil.copy(gh, shims / "gh")
    world.env["PATH"] = f"{shims}:{world.env['PATH']}"


def test_ghes_auth_first_reads_its_credential_once_before_its_first_request(
    lifecycle_world,
) -> None:
    """R166 fallback: GHES is auth-first by code. A shorthand dependency carries
    ``default_host()`` (models/dependency/reference.py ~L1583), so install validation
    takes the credentialed ``git ls-remote`` probe (install/validation.py
    ``_validate_ado_git_package``) and the clone plan presents its token
    (deps/clone_engine.py ~L252). The helper is read exactly once, before the first
    GHES request, and its credential reaches GHES only."""
    world = lifecycle_world
    _second_package(world)
    for name in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN", "APM_GITHUB_AUTH_FIRST"):
        world.env.pop(name, None)
    world.env["GITHUB_HOST"] = _GHES
    _marker_helper(world)
    manifest = {"name": "ghes-consumer", "version": "1.0.0", "dependencies": {"apm": [SECOND]}}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")

    result = _install(world)

    assert result.returncode == 0, _out(result)
    requests = [
        r for r in world.services.proxy.observations if r.host == _GHES and r.method != "CONNECT"
    ]
    first = next(i for i, r in enumerate(requests) if not r.path.startswith((_MARKER, _GH_MARKER)))
    helper_marks = [i for i, r in enumerate(requests) if r.path.startswith(_MARKER)]
    gets = [call for call in _marker_calls(world, "marker-helper") if call["action"] == "get"]
    assert len(gets) == 1, gets
    assert helper_marks and helper_marks[0] < first, [(r.method, r.path) for r in requests]
    assert world.services.proxy.hosts_receiving(_HELPER_PASSWORD) == {_GHES}


def _marker_calls(world, name: str) -> list[dict]:
    import json

    log = world.root / name / "calls.jsonl"
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return [json.loads(line) for line in lines if line]


def test_a_private_ghes_repository_resolves_exactly_one_credential(lifecycle_world) -> None:
    """AUD (c): GHES git answers anonymous requests 404 (a private repository): one
    resolution, and its credential reaches GHES only."""
    world = lifecycle_world
    _second_package(world)
    for name in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN", "APM_GITHUB_AUTH_FIRST"):
        world.env.pop(name, None)
    world.env["GITHUB_HOST"] = _GHES
    _marker_helper(world)
    manifest = {"name": "ghes-consumer", "version": "1.0.0", "dependencies": {"apm": [SECOND]}}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.services.script(
        _GHES,
        f"/{SECOND}",
        404,
        when=lambda request: _HELPER_PASSWORD not in "".join(request.header_values()),
    )

    result = _install(world)

    assert result.returncode == 0, _out(result)
    gets = [call for call in _marker_calls(world, "marker-helper") if call["action"] == "get"]
    assert len(gets) == 1, gets
    assert world.services.proxy.hosts_receiving(_HELPER_PASSWORD) == {_GHES}
