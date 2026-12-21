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
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.world import World
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [pytest.mark.promise("P-LAW-outcome.transport_parity", "P-INV-I7")]

_SLUG = "acme/private-kit"
_PROMPT = "---\ndescription: review\n---\n\nReview the change.\n"
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_ROUTE = re.compile(r"ships: (apm install .+)$", re.MULTILINE)
_REFUSED_BEFORE_SSH = KnownFailure(
    "#7486",
    "a GitHub package named on the command line under --ssh is refused at the API's "
    "404/401 before any SSH attempt",
    r"the printed route did not install over SSH",
)


def _serve_private_over_ssh(world: World) -> Path:
    """Serve ``_SLUG`` over an ``ssh`` on PATH only; return the call log."""
    repos = LocalGitRepositoryFactory(world.root / "private", env=world.env)
    repository = repos.create("private-kit")
    tree = repository.worktree
    (tree / "apm.yml").write_text("name: private-kit\nversion: 1.0.0\n", encoding="ascii")
    for prompt in (tree / ".apm/prompts/review.prompt.md", tree / "prompts/review.prompt.md"):
        prompt.parent.mkdir(parents=True, exist_ok=True)
        prompt.write_text(_PROMPT, encoding="ascii")
    repos.commit(repository, message="private kit")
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
@_REFUSED_BEFORE_SSH.mark()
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
