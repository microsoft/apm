"""A printed SSH route for a private GitHub single file converges (#7435, #7486).

PROMISE: P-LAW-outcome.transport_parity -- under ``--ssh`` a single-file
GitHub dependency the HTTPS file API does not serve (a private repository: the
API answers 404 or 401) is refused naming its HTTPS file fetch and printing the
route that installs over SSH, ``apm install --ssh github.com/<owner>/<repo>``;
that route, run verbatim, installs the repository over SSH (source: the #7435
scope record, QL ruling (b)).

CELL. OP install x SRC github single file x TRANSPORT ssh x API {404, 401},
policy on (APM_POLICY_SOURCE). The repository is served over SSH only: an
``ssh`` on PATH runs ``git upload-pack`` on a local bare repository.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-LAW-outcome.transport_parity", "P-INV-I7"),
]

_SLUG = "acme/private-kit"
_PROMPT = "---\ndescription: review\n---\n\nReview the change.\n"
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_ROUTE = re.compile(r"as a package: (apm install .+)$", re.MULTILINE)


def _serve_private_over_ssh(world: World, *, https_too: bool = False) -> Path:
    """Serve ``_SLUG`` over an ``ssh`` on PATH (and, *https_too*, over HTTPS); return
    the call log."""
    repos = LocalGitRepositoryFactory(world.root / "private", env=world.env)
    repository = repos.create("private-kit")
    tree = repository.worktree
    (tree / "apm.yml").write_text("name: private-kit\nversion: 1.0.0\n", encoding="ascii")
    for prompt in (tree / ".apm/prompts/review.prompt.md", tree / "prompts/review.prompt.md"):
        prompt.parent.mkdir(parents=True, exist_ok=True)
        prompt.write_text(_PROMPT, encoding="ascii")
    repos.commit(repository, message="private kit")
    if https_too:
        world.services.serve(_SLUG, repository.origin)
    shim = world.root / "ssh-shim"
    shim.mkdir()
    log = world.root / "ssh-calls.log"
    log.write_text("", encoding="ascii")
    script = shim / "ssh"
    script.write_text(
        "\n".join(
            [
                "#!/bin/sh",
                f"printf '%s\\n' \"$*\" >> '{log}'",
                "for last; do :; done",
                'case "$last" in',
                f"  git-upload-pack*) exec git upload-pack '{repository.origin}' ;;",
                "esac",
                "exit 1",
            ]
        )
        + "\n",
        encoding="ascii",
    )
    script.chmod(0o755)
    world.env["PATH"] = f"{shim}{os.pathsep}{world.env['PATH']}"
    world.env["GIT_ALLOW_PROTOCOL"] = "file:https:ssh"
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    world.env["APM_POLICY_SOURCE"] = str(policy)
    return log


@pytest.mark.parametrize("status", [404, 401])
def test_private_github_single_file_route_installs_over_ssh(
    lifecycle_world: World, status: int
) -> None:
    """The refusal prints the SSH route; run verbatim, it installs over SSH."""
    world = lifecycle_world
    log = _serve_private_over_ssh(world)
    if status == 401:
        world.services.script("api.github.com", f"/repos/{_SLUG}", 401)

    refused = driver.run(
        world, ["install", "--ssh", f"github.com/{_SLUG}/prompts/review.prompt.md"]
    )

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert "HTTPS file API" in refused.stderr, output
    assert _ROUTE.findall(refused.stderr) == [f"apm install --ssh github.com/{_SLUG}"], output

    hinted = driver.run(world, shlex.split(_ROUTE.findall(refused.stderr)[0])[1:])

    output = hinted.stdout + hinted.stderr
    calls = [line for line in log.read_text(encoding="ascii").splitlines() if line.strip()]
    assert hinted.returncode == 0 and calls, f"the printed route did not install over SSH: {output}"
    assert all("git@github.com" in call for call in calls), calls
    assert _SLUG in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), output


_TOKEN = "ghp_" + "LifecycleSyntheticToken".ljust(36, "0")


@pytest.mark.parametrize("anonymous", [200, 404, 401], ids=["raw", "token-404", "token-401"])
def test_ssh_flag_single_file_resolves_its_ref_over_ssh_then_fetches_at_that_commit(
    lifecycle_world: World, anonymous: int
) -> None:
    """``--ssh`` with a GitHub single file (#7486, docs): the ref is resolved with one
    SSH ``git ls-remote``, then the file is fetched over HTTPS at that commit from
    raw.githubusercontent.com. When the anonymous requests are refused (404 or 401),
    APM retries the contents API with the GitHub token, at the same commit."""
    world = lifecycle_world
    log = _serve_private_over_ssh(world, https_too=True)
    origin = world.services.served_repository(_SLUG)
    sha = subprocess.run(
        ["git", "--git-dir", str(origin), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if anonymous != 200:
        world.env["GITHUB_APM_PAT"] = _TOKEN
        world.services.script("raw.githubusercontent.com", f"/{_SLUG}/", 404)
        world.services.script(
            "api.github.com",
            f"/repos/{_SLUG}/contents/",
            anonymous,
            when=lambda request: request.header("Authorization") is None,
        )

    result = driver.run(world, ["install", "--ssh", f"github.com/{_SLUG}/prompts/review.prompt.md"])

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    calls = [line for line in log.read_text(encoding="ascii").splitlines() if line.strip()]
    assert len(calls) == 1 and "git@github.com" in calls[0], calls
    assert "git-upload-pack" in calls[0], calls
    egress = [e for e in world.services.egress_log() if e["method"] == "GET"]
    raw = [e for e in egress if e["host"] == "raw.githubusercontent.com"]
    assert raw and all(e["path"].startswith(f"/{_SLUG}/{sha}/") for e in raw), egress
    contents = [e for e in egress if "/contents/" in e["path"]]
    if anonymous == 200:
        assert raw[-1]["status"] == 200 and contents == [], egress
    else:
        # Each fetch (resolve, then download) is anonymous first, then with the token.
        statuses = [e["status"] for e in contents]
        assert statuses and statuses == [anonymous, 200] * (len(statuses) // 2), egress
        assert all(f"ref={sha}" in e["query"] for e in contents), egress
    assert _TOKEN not in output, output
    assert _SLUG in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), output
