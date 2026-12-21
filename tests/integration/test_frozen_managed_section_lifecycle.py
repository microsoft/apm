"""A fresh checkout preserves rule retirement recorded by a frozen install.

PROMISE: filesystem.open_world_observation
CELL: OP=install-frozen SCOPE=project GATE=policy NET=offline
"""

import os
import subprocess

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-filesystem.open_world_observation"),
]


def test_frozen_clone_keeps_compiled_rule_retired(tmp_path, apm_binary_path):
    home = tmp_path / "home"
    home.mkdir()
    env = dict(
        os.environ,
        HOME=str(home),
        USERPROFILE=str(home),
        APM_HOME=str(home / ".apm"),
        APM_E2E_TESTS="1",
        APM_NO_CACHE="1",
    )
    project = tmp_path / "project"
    clone = tmp_path / "clone"

    def run(cwd, *args):
        result = subprocess.run(
            args, cwd=cwd, env=env, capture_output=True, text=True, timeout=90, check=False
        )
        assert result.returncode == 0, result.stdout + result.stderr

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
        "compilation:\n  agents_md:\n    mode: managed_section\n",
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

    lock = clone / "apm.lock.yaml"
    expected = lock.read_bytes()
    assert rule.encode() not in expected
    assert "RULE MARKER" in (clone / "src/AGENTS.md").read_text(encoding="utf-8")
    run(clone, str(apm_binary_path), "install", "--frozen")
    assert not (clone / rule).exists()
    assert lock.read_bytes() == expected
    run(clone, str(apm_binary_path), "audit", "--ci")
