"""Git credentials are presented only to the dependency's own host.

PROMISE: P-LAW-auth.credentials_isolated -- a credential APM gives git for a
dependency reaches only that dependency's host; a git server that sends the
request to another host gets no credential, and the command fails naming the
dependency instead of locking content from the other host.
PROMISE: P-LAW-outcome.status_matches_state / P-LAW-transaction.failed_command_preserves_state
-- the failed run exits 1, writes no lock row and leaves an existing lockfile
byte-identical.

CELL: OP=install|install --update HOST=github(APM_GITHUB_AUTH_FIRST=1)|GHE.com|GHES|
GitLab|Azure DevOps SRC=git-https REF=unpinned NET=the dependency host's git
endpoint answers 302 to another world host. The commits API (where the host
has one) is throttled, so the commit comes from a credentialed git listing.
"""

from __future__ import annotations

import re

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import serve_repository
from tests.lifecycle.world.services import (
    ADO_HOST,
    ADO_PAT,
    API_HOST,
    GITHUB_HOST,
    HOST_ALIASES,
    MARKETPLACE_REPO,
    ORG,
)
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-auth.credentials_isolated",
        "P-OWN-host-credential-resolution",
        "P-LAW-outcome.status_matches_state",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-INV-I8",
    ),
]

SLUG = "hostscope/rules"
FILE = "instructions/csharp.instructions.md"
TOKEN = "ghp_" + "HostScopeSentinel".ljust(36, "0")
GITLAB_TOKEN = "glpat-" + "HostScopeSentinel".ljust(20, "0")
RULE = "---\napplyTo: '**'\ndescription: csharp\n---\n# C# rules {}\n"
GHE = HOST_ALIASES["ghe"][0]
GHES = HOST_ALIASES["ghes"][0]
GITLAB = HOST_ALIASES["gitlab"][0]
OTHER = HOST_ALIASES["generic"][0]
ADO_REMOTE = f"https://{ADO_HOST}/{SLUG.split('/')[0]}/lifecycle/_git/{SLUG.split('/')[1]}"

# alias -> (dependency entry, git host, commits API host, commits API path, secret)
HOSTS = {
    "github-auth-first": (
        f"{SLUG}/{FILE}",
        GITHUB_HOST,
        API_HOST,
        f"/repos/{SLUG}/commits",
        TOKEN,
    ),
    "ghe": (f"{GHE}/{SLUG}/{FILE}", GHE, f"api.{GHE}", f"/repos/{SLUG}/commits", TOKEN),
    "ghes": (f"{GHES}/{SLUG}/{FILE}", GHES, GHES, f"/api/v3/repos/{SLUG}/commits", TOKEN),
    "gitlab": (
        f"{GITLAB}/{SLUG}/{FILE}",
        GITLAB,
        GITLAB,
        f"/api/v4/projects/{SLUG}/repository/commits",
        GITLAB_TOKEN,
    ),
    "ado": ({"git": ADO_REMOTE, "path": FILE}, ADO_HOST, None, None, ADO_PAT),
}


class _Repo:
    def __init__(self, world) -> None:
        self.factory = LocalGitRepositoryFactory(world.root / "hostscope-repos", env=world.env)
        tree = world.root / "hostscope-src"
        (tree / FILE).parent.mkdir(parents=True)
        (tree / FILE).write_text(RULE.format("v1"), encoding="ascii")
        self.repository = self.factory.create("hostscope-rules", source_tree=tree)
        self.head = self.factory.commit(self.repository, message="v1").sha
        serve_repository(world, SLUG, self.repository.origin)

    def advance(self) -> str:
        (self.repository.worktree / FILE).write_text(RULE.format("v2"), encoding="ascii")
        self.head = self.factory.commit(self.repository, message="v2").sha
        return self.head


def _project(world, alias: str) -> None:
    entry, *_rest = HOSTS[alias]
    manifest = {"name": "hostscope-consumer", "version": "1.0.0", "dependencies": {"apm": [entry]}}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env["GITHUB_APM_PAT"] = TOKEN
    world.env["GITLAB_APM_PAT"] = GITLAB_TOKEN
    world.env["ADO_APM_PAT"] = ADO_PAT
    if alias == "github-auth-first":
        world.env["APM_GITHUB_AUTH_FIRST"] = "1"
    else:
        world.env.pop("APM_GITHUB_AUTH_FIRST", None)
    if alias == "ghes":
        world.env["GITHUB_HOST"] = GHES
    else:
        world.env.pop("GITHUB_HOST", None)


def _send_git_elsewhere(world, alias: str) -> None:
    """Throttle the commits API, and move the dependency's git endpoint to another host."""
    _entry, git_host, api_host, api_path, _secret = HOSTS[alias]
    if api_host is not None:
        world.services.script(api_host, api_path, 429)
    world.services.script(
        git_host,
        "/",
        302,
        {"Location": f"https://{OTHER}/{SLUG}.git/info/refs?service=git-upload-pack"},
        when=lambda request: "/info/refs" in request.path,
    )


def _moved(world, alias: str) -> bool:
    git_host = HOSTS[alias][1]
    return any(
        e["host"] == git_host and e["status"] == 302 and "/info/refs" in e["path"]
        for e in world.services.egress_log()
    )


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


def _assert_credential_stayed_home(world, alias: str) -> None:
    secret = HOSTS[alias][4]
    assert OTHER not in world.services.proxy.hosts_receiving(secret)
    assert world.services.proxy.hosts_receiving(secret) <= {
        HOSTS[alias][1],
        HOSTS[alias][2] or HOSTS[alias][1],
    }


@pytest.mark.parametrize("alias", HOSTS)
def test_git_credential_is_presented_only_to_its_configured_host(lifecycle_world, alias) -> None:
    """install: the moved git endpoint gets no credential; exit 1 naming the dependency."""
    world = lifecycle_world
    _Repo(world)
    _project(world, alias)
    _send_git_elsewhere(world, alias)

    result = driver.run(world, "install --target copilot")

    assert _moved(world, alias), "the git endpoint was never asked"
    _assert_credential_stayed_home(world, alias)
    assert result.returncode == 1, _out(result)
    assert SLUG in _out(result) or "csharp.instructions.md" in _out(result)
    assert not (world.project / "apm.lock.yaml").exists()


@pytest.mark.parametrize("command", ("install --update --target copilot", "update --yes"))
@pytest.mark.parametrize("alias", HOSTS)
def test_git_credential_stays_home_when_an_update_is_moved(lifecycle_world, alias, command) -> None:
    """install --update and apm update: same oracle; the good lockfile stays byte-identical."""
    world = lifecycle_world
    repo = _Repo(world)
    _project(world, alias)
    seeded = driver.run(world, "install --target copilot")
    assert seeded.returncode == 0, _out(seeded)
    lock = (world.project / "apm.lock.yaml").read_bytes()
    repo.advance()
    _send_git_elsewhere(world, alias)

    result = driver.run(world, command)

    assert _moved(world, alias), "the git endpoint was never asked"
    _assert_credential_stayed_home(world, alias)
    assert result.returncode == 1, _out(result)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    assert not _null_rows(world)


OLD_SLUG = "hostscope/old-rules"


def _rename_on_gitlab(world) -> None:
    """The GitLab project moved from OLD_SLUG to SLUG on the same host."""
    world.services.script(
        GITLAB,
        f"/{OLD_SLUG}",
        301,
        {"Location": f"https://{GITLAB}/{SLUG}.git/info/refs?service=git-upload-pack"},
        when=lambda request: "/info/refs" in request.path,
    )


def _rows(world) -> list[dict]:
    path = world.project / "apm.lock.yaml"
    if not path.exists():
        return []
    return list((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("dependencies") or ())


@pytest.mark.parametrize("operation", ("install", "update"))
def test_git_credential_still_reaches_its_own_host_after_a_same_host_move(
    lifecycle_world, operation
) -> None:
    """Control: a repository renamed on its own host installs with its credential."""
    world = lifecycle_world
    repo = _Repo(world)
    manifest = {
        "name": "hostscope-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [f"{GITLAB}/{OLD_SLUG}/{FILE}"]},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env["GITLAB_APM_PAT"] = GITLAB_TOKEN
    _rename_on_gitlab(world)

    result = driver.run(world, "install --target copilot")
    if operation == "update":
        assert result.returncode == 0, _out(result)
        repo.advance()
        result = driver.run(world, "install --update --target copilot")

    assert result.returncode == 0, _out(result)
    assert [r.get("resolved_commit") for r in _rows(world)] == [repo.head]
    assert not _null_rows(world)
    receiving = world.services.proxy.hosts_receiving(GITLAB_TOKEN)
    assert GITLAB in receiving and OTHER not in receiving


def test_marketplace_git_credential_is_presented_only_to_its_configured_host(
    lifecycle_world,
) -> None:
    """marketplace add: the catalog origin's git listing carries the credential; a move
    to another host gets none, and the command fails."""
    world = lifecycle_world
    world.env["GITHUB_APM_PAT"] = TOKEN
    world.services.script(
        GITHUB_HOST,
        f"/{ORG}/{MARKETPLACE_REPO}",
        302,
        {
            "Location": f"https://{OTHER}/{ORG}/{MARKETPLACE_REPO}.git/info/refs?service=git-upload-pack"
        },
        when=lambda request: "/info/refs" in request.path,
    )

    # An abbreviated commit ref is verified against the origin's git listing.
    result = driver.run(
        world, ("marketplace", "add", world.services.marketplace_url, "--ref", "deadbee")
    )

    assert any(
        e["host"] == GITHUB_HOST and e["status"] == 302 and "/info/refs" in e["path"]
        for e in world.services.egress_log()
    ), "the catalog's git endpoint was never asked"
    assert OTHER not in world.services.proxy.hosts_receiving(TOKEN)
    assert result.returncode == 1, _out(result)


def test_a_project_moved_to_another_host_refuses_and_its_final_url_installs(
    lifecycle_world,
) -> None:
    """#6024 (AUD D1): with no credential at all, a move to another host is refused
    naming both hosts and nothing is written; the final URL the refusal asks for installs."""
    world = lifecycle_world
    _Repo(world)
    _project(world, "gitlab")
    world.env.pop("GITLAB_APM_PAT", None)
    world.services.script(GITLAB, "/api/v4/", 429)
    world.services.script(
        GITLAB,
        "/",
        301,
        {"Location": f"https://{OTHER}/{SLUG}.git/info/refs?service=git-upload-pack"},
        when=lambda request: "/info/refs" in request.path,
    )
    before = sorted(p.name for p in world.project.iterdir())

    refused = driver.run(world, "install --target copilot")

    out = " ".join(_out(refused).split())
    assert refused.returncode == 1, out
    match = re.search(r"(\S+) redirected to (\S+); not following\S*.*?Pin the final URL\.", out)
    assert match, out
    assert match.group(1) == GITLAB and match.group(2) == OTHER, out
    assert sorted(p.name for p in world.project.iterdir()) == before
    assert not (world.project / "apm.lock.yaml").exists()
    assert not any(
        e["host"] == OTHER and "/info/refs" in e["path"] for e in world.services.egress_log()
    ), "the moved-to host was contacted"

    manifest = {
        "name": "hostscope-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [f"{match.group(2)}/{SLUG}/{FILE}"]},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    pinned = driver.run(world, "install --target copilot")
    assert pinned.returncode == 0, _out(pinned)
    deployed = world.project / ".github" / "instructions" / "csharp.instructions.md"
    assert deployed.read_text(encoding="ascii").endswith("# C# rules v1\n")
