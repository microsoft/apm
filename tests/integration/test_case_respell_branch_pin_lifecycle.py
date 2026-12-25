"""#7949 thread 5053793238: a case-only respell of a branch-pinned GHE dependency in
apm.yml, then a partial install (of another package, or of the respelled package by its
new spelling), never moves the locked commit.

The lock keeps one entry for the dependency, at the commit it locked, even though the
branch tip has moved since: only an update request moves a pin.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_registry_skill_pin_lifecycle import (
    _GHES,
    _git_skill,
    _share_git_rewrites,
    _World,
)
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-consumer-manifest-rewrite"),
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI required"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only fixture"),
]


def _tools_origin(world: _World) -> tuple[LocalGitRepositoryFactory, object, str]:
    """A Git origin for acme/tools on the enterprise host, in both casings; branch main."""
    sources = LocalPackageFactory(world.isolated.package_root)
    repos = LocalGitRepositoryFactory(
        world.isolated.repository_root, env=world.isolated.subprocess_env()
    )
    package = sources.create("tools", version="1.0.0")
    sources.add_skill(package, "delta", _git_skill("delta"))
    repo = repos.create("tools", source_tree=package.root)
    first = repos.commit(repo, message="seed")
    hosts = ("github.com", _GHES)
    for host in hosts:
        for spelling in ("acme/tools", "Acme/tools"):
            repos.install_url_rewrite(repo, f"https://{host}/{spelling}")
    return repos, repo, first.sha


def _tools_rows(world: _World) -> list[dict]:
    lock = LockFile.read(world.project / "apm.lock.yaml")
    return [
        {
            "key": key,
            "repo_url": row.repo_url,
            "resolved_ref": row.resolved_ref,
            "resolved_commit": row.resolved_commit,
        }
        for key, row in lock.dependencies.items()
        if "tools" in key.lower()
    ]


@pytest.mark.parametrize(
    ("requested", "registries"),
    [(("acme/other#1.0.0",), True), (("Acme/tools",), True), (("Acme/tools",), False)],
    ids=["another-package", "the-respelled-package", "the-respelled-package-git-only"],
)
def test_a_case_only_respell_never_moves_a_branch_pin_on_a_partial_install(
    tmp_path: Path, apm_binary_path: Path, requested: tuple[str, ...], registries: bool
) -> None:
    world = _World(tmp_path, apm_binary_path, "acme/other")
    repos, repo, first = _tools_origin(world)
    _share_git_rewrites(world)
    manifest_path = world.project / "apm.yml"
    manifest = load_yaml(manifest_path)
    manifest["dependencies"] = {"apm": [{"git": "acme/tools", "ref": "main"}]}
    if not registries:
        del manifest["registries"]
    dump_yaml(manifest, manifest_path)

    with world.serve(registries=registries, GITHUB_HOST=_GHES):
        converged = world.attempt("install", "--policy", str(world.policy))
        locked = _tools_rows(world)
        (repo.worktree / "skills" / "delta" / "SKILL.md").write_text(
            _git_skill("delta", "2.0.0"), encoding="utf-8"
        )
        tip = repos.commit(repo, message="the branch moves on").sha
        respelled = load_yaml(manifest_path)
        respelled["dependencies"]["apm"][0]["git"] = "Acme/tools"
        dump_yaml(respelled, manifest_path)
        partial = world.attempt("install", "--policy", str(world.policy), *requested)
        after = _tools_rows(world)

    summary = "RESPELL-PIN " + json.dumps(
        {
            "rc": [converged.returncode, partial.returncode],
            "first": first,
            "tip": tip,
            "locked": locked,
            "after": after,
            "said": [
                line.strip()
                for line in f"{partial.stdout}\n{partial.stderr}".splitlines()
                if line.strip().startswith(("[!]", "[x]", "[i]", "[+]", "[*]"))
            ],
        },
        sort_keys=True,
    )
    print(summary)
    assert converged.returncode == 0, summary
    assert [row["resolved_commit"] for row in locked] == [first], summary
    # The partial install succeeds: a refusal that leaves the old lock would pass below.
    assert partial.returncode == 0, summary
    assert "Content hash mismatch" not in f"{partial.stdout}\n{partial.stderr}", summary
    assert len(after) == 1, summary
    assert after[0]["resolved_commit"] == first, summary
    assert after[0]["resolved_ref"] == "main", summary
