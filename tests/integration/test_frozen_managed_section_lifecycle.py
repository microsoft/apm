"""A fresh checkout preserves rule retirement recorded by a frozen install.

PROMISE: filesystem.open_world_observation
CELL: OP=install-frozen SCOPE=project GATE=policy NET=offline
"""

import json
import os
import subprocess

import pytest

from tests.integration._policy_scope_kit import ORG, PolicyScopeWorld
from tests.utils.local_github_https_fixture import local_github_https_fixture, openssl_executable

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available"),
    pytest.mark.promise("P-LAW-filesystem.open_world_observation"),
]


@pytest.mark.parametrize("managed", [True, False], ids=["managed", "full"])
def test_frozen_clone_keeps_compiled_rule_retired(tmp_path, apm_binary_path, managed):
    world = PolicyScopeWorld(tmp_path, os.environ)
    world.publish_policy(
        {
            "name": "contoso-policy",
            "version": "1.0.0",
            "enforcement": "block",
            "dependencies": {"deny": ["contoso/blocked"]},
        }
    )
    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fixture:
        env = fixture.child_environment(world.git_env())
        _exercise_frozen_clone(tmp_path, apm_binary_path, env, managed)
    assert not (tmp_path / "clone/.claude/rules/style.md").exists()


def _exercise_frozen_clone(tmp_path, apm_binary_path, env, managed):
    project = tmp_path / "project"
    clone = tmp_path / "clone"

    def run(cwd, *args):
        result = subprocess.run(
            args, cwd=cwd, env=env, capture_output=True, text=True, timeout=90, check=False
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.isascii() and result.stderr.isascii()
        return result.stdout

    def snapshot(root):
        return {
            path.relative_to(root): path.read_bytes() if path.is_file() else None
            for path in root.rglob("*")
            if ".git" not in path.relative_to(root).parts
        }

    (project / ".apm/instructions").mkdir(parents=True)
    (project / "src").mkdir()
    (project / "src/a.ts").write_text("export {}\n", encoding="utf-8")
    (project / "apm.yml").write_text(
        "name: repro\nversion: 1.0.0\ntargets: [claude, codex]\nincludes: auto\n"
        + ("compilation:\n  agents_md:\n    mode: managed_section\n" if managed else ""),
        encoding="utf-8",
    )
    (project / ".apm/instructions/style.instructions.md").write_text(
        '---\ndescription: Style rule\napplyTo: "src/**"\n---\n# Style\nRULE MARKER\n',
        encoding="utf-8",
    )
    (project / ".gitignore").write_text(
        "apm_modules/\n.claude/\n.agents/\n/.apm-local/\n", encoding="utf-8"
    )

    run(project, "git", "init", "-q")
    remote = f"https://github.com/{ORG}/consumer.git"
    run(project, "git", "remote", "add", "origin", remote)
    rule = ".claude/rules/style.md"
    run(project, str(apm_binary_path), "install")
    assert (project / rule).is_file()
    run(project, str(apm_binary_path), "compile")
    run(project, str(apm_binary_path), "install")
    assert not (project / rule).exists()
    before = snapshot(project)
    run(project, str(apm_binary_path), "install")
    assert snapshot(project) == before
    run(project, "git", "add", ".")
    run(
        project,
        "git",
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "Compile the scoped rule",
    )
    run(project, "git", "clone", "-q", ".", str(clone))

    run(clone, "git", "remote", "set-url", "origin", remote)
    policy = run(clone, str(apm_binary_path), "policy", "status", "--json")
    status = json.loads(policy)
    assert status["source"] == f"org:{ORG}/.github"
    assert status["enforcement"] == "block"
    assert status["rule_counts"]["dependencies_deny"] == 1

    lock = clone / "apm.lock.yaml"
    expected = lock.read_bytes()
    assert rule.encode() not in expected
    assert "RULE MARKER" in (clone / "src/AGENTS.md").read_text(encoding="utf-8")
    tracked = {name: (clone / name).read_bytes() for name in ("src/AGENTS.md", "src/CLAUDE.md")}
    run(clone, str(apm_binary_path), "install", "--frozen")
    assert {name: (clone / name).read_bytes() for name in tracked} == tracked
    assert not (clone / rule).exists()
    assert lock.read_bytes() == expected
    run(clone, str(apm_binary_path), "audit", "--ci")
