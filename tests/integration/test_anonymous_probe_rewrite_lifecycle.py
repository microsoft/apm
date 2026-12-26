"""Anonymous SSH ref probe honours ``GIT_CONFIG_COUNT`` URL rewrites (#7610).

With no token set, a public GitHub repository and an SSH-to-HTTPS rewrite
configured through ``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_0`` /
``GIT_CONFIG_VALUE_0`` or through ``GIT_CONFIG_PARAMETERS``, ``apm install --ssh`` must follow the rewrite just as
it does when the same rewrite lives in ``~/.gitconfig``. Without a rewrite, the
install fails as an SSH authentication failure for github.com, with the SSH
remedy and no HTTPS credential advice (#7479).
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_package import LocalPackageFactory
from tests.utils.local_scripted_https_proxy import (
    ScriptedRequest,
    ScriptedResponse,
    git_smart_http,
    local_scripted_https_proxy,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-outcome.transport_parity",
        "P-LAW-outcome.status_matches_state",
        "P-INV-I2",
        "P-INV-I6",
    ),
    pytest.mark.skipif(openssl_executable() is None, reason="openssl mints the fixture CA"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - acme/never-installed\n"
)
_REPO_SLUG = "acme/tools"
_SKILL_NAME = "rewrite-skill"
_SKILL_BODY = f"---\nname: {_SKILL_NAME}\ndescription: Rewrite fixture\n---\nHello.\n"
_REPO_PATH = re.compile(r"^/acme/tools(?:\.git)?(?P<service>/.*)$")


def _seed_public_fixture(tmp_path: Path):
    if shutil.which("git") is None:
        pytest.skip("git executable not available")
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = repos.create("tools")
    packages = LocalPackageFactory(repository.worktree / "p")
    package = packages.create("tools")
    packages.add_skill(package, _SKILL_NAME, _SKILL_BODY)
    shutil.copytree(package.root, repository.worktree, dirs_exist_ok=True)
    shutil.rmtree(repository.worktree / "p")
    commit = repos.commit(repository, message="Seed public rewrite fixture")

    def serve_github(request: ScriptedRequest) -> ScriptedResponse:
        matched = _REPO_PATH.match(request.path)
        if matched is None:
            return ScriptedResponse(404, {"Content-Type": "text/plain"}, b"Not Found")
        return git_smart_http(repository.origin, request, matched.group("service"))

    def not_found(_request: ScriptedRequest) -> ScriptedResponse:
        return ScriptedResponse(
            404, {"Content-Type": "application/json"}, b'{"message":"Not Found"}'
        )

    handlers = {
        "github.com": serve_github,
        "api.github.com": not_found,
        "codeload.github.com": not_found,
        "raw.githubusercontent.com": not_found,
    }
    policy = isolated.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    project = isolated.work_root / "proj"
    project.mkdir()
    (project / ".github").mkdir()
    dump_yaml({"name": "proj", "version": "1.0.0", "targets": ["copilot"]}, project / "apm.yml")
    return isolated, env, project, policy, commit, handlers


def _base_child_env(proxy, env: dict[str, str]) -> dict[str, str]:
    child = proxy.child_environment(env)
    child.update(
        PATH=os.pathsep.join(entry for entry in ("/usr/bin", "/bin") if Path(entry).is_dir()),
        GIT_ALLOW_PROTOCOL="file:https:ssh",
        APM_NO_CACHE="1",
        APM_PROGRESS="never",
        APM_DISABLE_UPDATE_CHECK="1",
    )
    for key in tuple(child):
        if key in {"GH_TOKEN", "GITHUB_TOKEN", "GITHUB_APM_PAT"} or key.startswith(
            "GITHUB_APM_PAT_"
        ):
            child.pop(key, None)
    return child


@pytest.mark.parametrize("source", ["env-rewrite", "params-rewrite", "gitconfig-rewrite"])
def test_public_ssh_rewrite_succeeds_without_token(
    tmp_path: Path, apm_binary_path: Path, source: str
) -> None:
    isolated, env, project, policy, commit, handlers = _seed_public_fixture(tmp_path)
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    with local_scripted_https_proxy(isolated.root / "tls", handlers) as proxy:
        child = _base_child_env(proxy, env)
        if source == "env-rewrite":
            child["GIT_CONFIG_COUNT"] = "1"
            child["GIT_CONFIG_KEY_0"] = "url.https://github.com/.insteadOf"
            child["GIT_CONFIG_VALUE_0"] = "git@github.com:"
        elif source == "params-rewrite":
            child["GIT_CONFIG_PARAMETERS"] = "'url.https://github.com/.insteadOf'='git@github.com:'"
        else:
            gitconfig = isolated.home / ".gitconfig"
            gitconfig.write_text(
                '[url "https://github.com/"]\n\tinsteadOf = git@github.com:\n',
                encoding="ascii",
            )

        first = runner.run(
            ("install", "--ssh", "--policy", str(policy), _REPO_SLUG),
            cwd=project,
            env=child,
        )
        first_out = first.stdout + first.stderr
        assert first_out.isascii(), first_out
        assert first.returncode == 0, first_out
        assert "enforcement=block" in first_out, first_out
        assert proxy.requests_to("github.com"), first_out
        locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
        assert [row["resolved_commit"] for row in locked] == [commit.sha], locked

        before_repeat = LifecycleStateSnapshot.capture(project, targets=("copilot",))
        repeat = runner.run(
            ("install", "--ssh", "--policy", str(policy)),
            cwd=project,
            env=child,
        )
        repeat_out = repeat.stdout + repeat.stderr
        assert repeat_out.isascii(), repeat_out
        assert repeat.returncode == 0, repeat_out
        assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before_repeat


def test_public_no_rewrite_control_preserves_ssh_behavior(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated, env, project, policy, _commit, handlers = _seed_public_fixture(tmp_path)
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    with local_scripted_https_proxy(isolated.root / "tls", handlers) as proxy:
        child = _base_child_env(proxy, env)
        result = runner.run(
            ("install", "--ssh", "--policy", str(policy), _REPO_SLUG),
            cwd=project,
            env=child,
        )
        output = result.stdout + result.stderr
        assert output.isascii(), output
        assert result.returncode == 1, output
        # #7479: a strict SSH key failure is named as SSH with its host, prints the one
        # SSH remedy line ('ssh-add <key-file>') and no HTTPS credential advice.
        assert "[x] SSH authentication failed for github.com" in output, output
        remedy = [line for line in output.splitlines() if "ssh-add <key-file>" in line]
        assert len(remedy) == 1, output
        for https_step in (
            "No token available",
            "GITHUB_APM_PAT",
            "gh auth login",
            "credential helper",
        ):
            assert https_step not in output, (https_step, output)
        assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before
