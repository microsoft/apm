"""A strict SSH key failure on a private GitHub package names only the SSH remedy (#7448).

PROMISE: P-LAW-outcome.transport_parity -- ``apm install --ssh
github.com/<owner>/<repo>`` for a private repository (the GitHub API answers 404
or 401) tries SSH; when the key is refused it prints the one SSH remedy
('ssh-add <key-file>') and no token advice (source: the #7448 scope record, QL
ruling on #7479).

CELL. OP install x SRC github package (command line) x TRANSPORT ssh x API {404, 401},
policy on (APM_POLICY_SOURCE). The repository is served over SSH only: an
``ssh`` on PATH runs ``git upload-pack`` on a local bare repository.
"""

from __future__ import annotations

import os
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


def _serve_private_over_ssh(world: World) -> Path:
    """An ``ssh`` on PATH that refuses the key for ``_SLUG``; return the call log."""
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
                "  git-upload-pack*) echo 'git@github.com: Permission denied (publickey).' >&2;"
                " exit 255 ;;",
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
def test_private_github_package_under_ssh_names_only_the_ssh_remedy(
    lifecycle_world: World, status: int
) -> None:
    """The key is refused over SSH: one SSH remedy line, no token advice."""
    world = lifecycle_world
    log = _serve_private_over_ssh(world)
    if status == 401:
        world.services.script("api.github.com", f"/repos/{_SLUG}", 401)

    result = driver.run(world, ["install", "--ssh", f"github.com/{_SLUG}"])

    output = result.stdout + result.stderr
    calls = [line for line in log.read_text(encoding="ascii").splitlines() if line.strip()]
    assert result.returncode == 1, output
    assert calls, f"no SSH attempt: {output}"
    assert len([line for line in output.splitlines() if "ssh-add <key-file>" in line]) == 1, output
    for token_step in ("No token available", "GITHUB_APM_PAT", "gh auth login"):
        assert token_step not in output, (token_step, output)
    # No GitHub REST probe in either refusal case (#7448).
    assert _rest_probes(world) == [], world.services.egress_log()


def _rest_probes(world: World) -> list[dict]:
    return [
        e
        for e in world.services.egress_log()
        if e["host"] == "api.github.com" and e["path"].startswith(f"/repos/{_SLUG}")
    ]


def test_egress_log_sees_the_rest_probe_without_ssh(lifecycle_world: World) -> None:
    """Control: without --ssh the same install asks the REST API, and the log records it."""
    world = lifecycle_world
    _serve_private_over_ssh(world)

    result = driver.run(world, ["install", f"github.com/{_SLUG}"])

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert f"[x] github.com/{_SLUG} -- not accessible or doesn't exist" in output, output
    assert _rest_probes(world), world.services.egress_log()
