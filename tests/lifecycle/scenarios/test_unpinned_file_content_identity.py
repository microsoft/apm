"""An unpinned file installs its default branch at the commit its lock records (#5560, #5583).

PROMISE: P-LAW-source.ref_cache_coherent -- sharpened per PROMISE-GAPS-0393
section 3 (content_matches_resolved_commit): the deployed bytes equal the blob
at the lock row's ``resolved_commit``, even when the branch moves between the
commit resolution and the content fetch.
PROMISE: P-LAW-reference.unpinned_uses_remote_default (#5560) -- an unpinned dependency resolves the origin's default
branch (its HEAD), not a guessed ``main``.
PROMISE: P-INV-I3 -- ``audit --ci`` and ``install --frozen`` agree on that lock.

CELL: OP=install then audit --ci + install --frozen SRC=git(github.com,
anonymous) REF=unpinned|pinned(control) PRIM=virtual-file
RESOLVE=commits-API|ls-remote(commits API throttled) REFMOVE=advance-between-
resolve-and-fetch | DEFAULT=trunk (no main, no master). The world serves github.com, api.github.com and
raw.githubusercontent.com from one local bare repository. The first raw request
for the file advances the default branch (commit B) and then passes through,
so a fetch by branch name returns B's bytes while the lock records A.
"""

from __future__ import annotations

import gzip
import subprocess
from urllib.parse import unquote

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import serve_repository
from tests.lifecycle.world.scopes import use_ado_pat
from tests.lifecycle.world.services import ADO_HOST, API_HOST, GITHUB_HOST, HOST_ALIASES, RAW_HOST
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-source.ref_cache_coherent", "P-INV-I3"),
]

SLUG = "moving5583/rules"
FILE = "instructions/style.instructions.md"
DEPLOYED = ".github/instructions/style.instructions.md"
RULE = "---\napplyTo: '**'\ndescription: style\n---\n# Style rules {}\n"
TOKEN = "ghp_" + "Moving5583Sentinel".ljust(36, "0")
GHE, GHES = HOST_ALIASES["ghe"][0], HOST_ALIASES["ghes"][0]
GITLAB, GENERIC = HOST_ALIASES["gitlab"][0], HOST_ALIASES["generic"][0]
_OWNER, _NAME = SLUG.split("/")
# Every host kind, as the manifest declares it (X3: one cell per host and transport).
EVERY_HOST = {
    "github": f"{SLUG}/{FILE}",
    "ghe": f"{GHE}/{SLUG}/{FILE}",
    "ghes": f"{GHES}/{SLUG}/{FILE}",
    "gitlab": f"{GITLAB}/{SLUG}/{FILE}",
    "generic": f"{GENERIC}/{SLUG}/{FILE}",
    "ado": {"git": f"https://{ADO_HOST}/{_OWNER}/lifecycle/_git/{_NAME}", "path": FILE},
    "ssh": {"git": f"git@{GITLAB}:{SLUG}.git", "path": FILE},
}
_CONTENT_HOSTS = (RAW_HOST, API_HOST, f"api.{GHE}", GHE, GHES, GITLAB, GENERIC, ADO_HOST)


class _Repo:
    def __init__(self, world) -> None:
        self.factory = LocalGitRepositoryFactory(world.root / "moving-repos", env=world.env)
        tree = world.root / "moving-src"
        (tree / FILE).parent.mkdir(parents=True)
        (tree / FILE).write_text(RULE.format("A"), encoding="ascii")
        self.repository = self.factory.create("moving5583-rules", source_tree=tree)
        self.first = self.factory.commit(self.repository, message="A").sha
        self.head = self.first
        serve_repository(world, SLUG, self.repository.origin)

    def rename_default_branch(self, branch: str) -> None:
        """Serve the history under *branch* only, with the origin's HEAD naming it."""
        origin = str(self.repository.origin)
        for args in (
            ("update-ref", f"refs/heads/{branch}", self.first),
            ("symbolic-ref", "HEAD", f"refs/heads/{branch}"),
            ("update-ref", "-d", "refs/heads/main"),
        ):
            subprocess.run(["git", "--git-dir", origin, *args], check=True, capture_output=True)

    def advance(self) -> str:
        (self.repository.worktree / FILE).write_text(RULE.format("B"), encoding="ascii")
        self.head = self.factory.commit(self.repository, message="B").sha
        return self.head


def _resolves(request, *, commits: bool) -> bool:
    """Whether *request* completes a commit resolution: a commits-API answer or a listing.

    A listing is a v2 ``command=ls-refs`` request or a v0 ``info/refs``
    advertisement (the in-process anonymous listing sends no protocol header).
    """
    if commits and "/commits" in unquote(request.path):
        return True
    body = request.body or b""
    if (request.header("Content-Encoding") or "").lower() == "gzip":
        body = gzip.decompress(body)
    if b"command=ls-refs" in body:
        return True
    v2 = "version=2" in (request.header("Git-Protocol") or "")
    return request.method == "GET" and request.path.endswith("/info/refs") and not v2


def _advance_on_first_fetch(
    world, repo: _Repo, hosts=_CONTENT_HOSTS, *, api_throttled: bool = False
) -> list[str]:
    """Move the branch to B right after the commit is resolved, then serve the request.

    The resolution is the commits-API answer, or the ref listing when the API
    is throttled; the branch advances before the next request the world sees,
    so every later fetch by branch name would get B.
    """
    seen: list[str] = []
    moved: list[str] = []
    events: list[str] = []

    def advance_then_pass(request) -> bool:
        if seen and not moved:
            moved.append(repo.advance())
            events.append(f"moved:{request.host}{unquote(request.path)}")
        if _resolves(request, commits=not api_throttled):
            seen.append(request.host)
            events.append(f"resolved:{request.host}")
        return False

    for host in hosts:
        world.services.script(host, "/", 200, when=advance_then_pass)
    return events


def _project(world, dep) -> None:
    manifest = {"name": "moving-consumer", "version": "1.0.0", "dependencies": {"apm": [dep]}}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _row(world) -> dict:
    data = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    rows = [r for r in data.get("dependencies") or () if r.get("virtual_path") == FILE]
    assert len(rows) == 1, data
    return rows[0]


def _out(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _assert_content_matches_lock(world, repo: _Repo) -> None:
    row = _row(world)
    locked = row.get("resolved_commit")
    assert locked == repo.first, row
    blob = subprocess.run(
        ["git", "--git-dir", str(repo.repository.origin), "show", f"{locked}:{FILE}"],
        capture_output=True,
        check=True,
    ).stdout
    assert (world.project / DEPLOYED).read_bytes() == blob
    audit = driver.run(world, "audit --ci")
    assert audit.returncode == 0, _out(audit)
    frozen = driver.run(world, "install --frozen --target copilot")
    assert frozen.returncode == 0, _out(frozen)
    assert _row(world).get("resolved_commit") == repo.first
    assert (world.project / DEPLOYED).read_bytes() == blob


@pytest.mark.parametrize("resolve", ["commits-api", "ls-remote"])
def test_unpinned_file_bytes_match_the_locked_commit_when_the_branch_moves(
    lifecycle_world, resolve
) -> None:
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, f"{SLUG}/{FILE}")
    if resolve == "ls-remote":
        # A throttled commits API resolves through the ref listing (#5552).
        world.services.script(API_HOST, f"/repos/{SLUG}/commits", 429)
    _advance_on_first_fetch(
        world, repo, (*_CONTENT_HOSTS, GITHUB_HOST), api_throttled=resolve == "ls-remote"
    )

    result = driver.run(world, "install --target copilot")

    assert result.returncode == 0, _out(result)
    assert repo.head != repo.first, "the branch must have moved during the install"
    _assert_content_matches_lock(world, repo)


def test_pinned_file_control_installs_its_pinned_commit(lifecycle_world) -> None:
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, f"{SLUG}/{FILE}#{repo.first}")
    _advance_on_first_fetch(world, repo)

    result = driver.run(world, "install --target copilot")

    assert result.returncode == 0, _out(result)
    _assert_content_matches_lock(world, repo)


@pytest.mark.lifecycle_smoke
@pytest.mark.promise("P-LAW-reference.unpinned_uses_remote_default")
@pytest.mark.parametrize("resolve", ["commits-api", "ls-remote"])
def test_unpinned_file_resolves_a_trunk_default_branch(lifecycle_world, resolve) -> None:
    world = lifecycle_world
    repo = _Repo(world)
    repo.rename_default_branch("trunk")
    _project(world, f"{SLUG}/{FILE}")
    if resolve == "ls-remote":
        world.services.script(API_HOST, f"/repos/{SLUG}/commits", 429)

    result = driver.run(world, "install --target copilot")

    assert result.returncode == 0, _out(result)
    _assert_content_matches_lock(world, repo)


@pytest.mark.parametrize("host", EVERY_HOST.values(), ids=EVERY_HOST.keys())
def test_every_host_installs_the_locked_commit_when_the_branch_moves(lifecycle_world, host) -> None:
    """X3: on every host and transport the fetch uses the recorded commit, never the branch."""
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, host)
    world.env["GITHUB_APM_PAT"] = TOKEN
    if isinstance(host, str) and host.startswith(GHES):
        world.env["GITHUB_HOST"] = GHES
    if isinstance(host, dict) and host["git"].startswith("git@"):
        _ssh_via_https(world)
    if isinstance(host, dict) and ADO_HOST in host["git"]:
        use_ado_pat(world)
    _advance_on_first_fetch(world, repo, _CONTENT_HOSTS)

    result = driver.run(world, "install --target copilot")

    assert result.returncode == 0, _out(result)
    assert repo.head != repo.first, "the branch must have moved during the install"
    _assert_content_matches_lock(world, repo)


def _ssh_via_https(world) -> None:
    """Route the SSH remote to the world's HTTPS origin (git ``insteadOf``)."""
    count = int(world.env.get("GIT_CONFIG_COUNT", "0") or "0")
    world.env["GIT_CONFIG_COUNT"] = str(count + 1)
    world.env[f"GIT_CONFIG_KEY_{count}"] = f"url.https://{GITLAB}/{SLUG}.git.insteadOf"
    world.env[f"GIT_CONFIG_VALUE_{count}"] = f"git@{GITLAB}:{SLUG}.git"


def test_branch_moving_after_ls_remote_resolution_installs_the_locked_commit(
    lifecycle_world,
) -> None:
    """QL X3 oracle: the commits API is throttled, the listing resolves A, and only then
    (before the content fetch) the branch moves to B. The lock records A and the
    installed bytes are A's blob, never B's."""
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, f"{SLUG}/{FILE}")
    world.services.script(API_HOST, f"/repos/{SLUG}/commits", 429)
    events = _advance_on_first_fetch(
        world, repo, (*_CONTENT_HOSTS, GITHUB_HOST), api_throttled=True
    )

    result = driver.run(world, "install --target copilot")

    assert result.returncode == 0, _out(result)
    resolved = [i for i, event in enumerate(events) if event.startswith("resolved:")]
    moved = [i for i, event in enumerate(events) if event.startswith("moved:")]
    assert resolved and moved and resolved[0] < moved[0], events
    assert repo.head != repo.first, events
    blob_b = subprocess.run(
        ["git", "--git-dir", str(repo.repository.origin), "show", f"{repo.head}:{FILE}"],
        capture_output=True,
        check=True,
    ).stdout
    assert (world.project / DEPLOYED).read_bytes() != blob_b
    _assert_content_matches_lock(world, repo)


def test_unresolved_default_branch_exits_without_a_fetch_or_a_lock_row(lifecycle_world) -> None:
    """D1: the commits API answers 404 for HEAD and the origin's ref listing fails, so the
    default branch resolves to no commit. The file is never fetched by branch name: the
    install exits non-zero naming the dependency and writes no lock row for it."""
    world = lifecycle_world
    _Repo(world)
    _project(world, f"{SLUG}/{FILE}")
    for name in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN"):
        world.env.pop(name, None)
    world.services.script(API_HOST, f"/repos/{SLUG}/commits", 404)
    world.services.script(
        GITHUB_HOST, f"/{SLUG}", 503, when=lambda request: "/info/refs" in request.path
    )

    result = driver.run(world, "install --target copilot")

    assert result.returncode == 1, _out(result)  # I8: the documented error exit
    assert FILE.rsplit("/", 1)[-1] in _out(result) or SLUG in _out(result), _out(result)
    assert not (world.project / DEPLOYED).exists()
    lock = world.project / "apm.lock.yaml"
    data = yaml.safe_load(lock.read_text(encoding="utf-8")) if lock.exists() else {}
    rows = (data or {}).get("dependencies") or []
    assert not [r for r in rows if r.get("virtual_path") == FILE], rows
    fetched = [
        e
        for e in world.services.egress_log()
        if e["host"] == RAW_HOST and FILE.rsplit("/", 1)[-1] in unquote(e["path"])
    ]
    assert fetched == [], fetched


def test_refused_api_with_a_working_listing_locks_the_listed_commit(lifecycle_world) -> None:
    """Twin of the D1 cell: the commits API refuses (404 for HEAD) but the origin's ref
    listing works, so the install exits 0, locks the listed HEAD commit and fetches the
    file at that commit, never by branch name."""
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, f"{SLUG}/{FILE}")
    for name in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN"):
        world.env.pop(name, None)
    world.services.script(API_HOST, f"/repos/{SLUG}/commits", 404)

    result = driver.run(world, "install --target copilot")

    assert result.returncode == 0, _out(result)
    name = FILE.rsplit("/", 1)[-1]
    raw = [
        unquote(e["path"])
        for e in world.services.egress_log()
        if e["host"] == RAW_HOST and name in unquote(e["path"])
    ]
    assert raw and all(f"/{repo.first}/" in path for path in raw), raw
    _assert_content_matches_lock(world, repo)
