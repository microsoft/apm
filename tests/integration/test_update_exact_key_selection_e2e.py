"""Real-CLI contract: ``apm update <key>`` updates the dependency with that exact key (#5879).

On github.com a dependency's unique key is its bare ``owner/repo``, which is
also the ``repo_url`` every virtual package of that repository registers as an
alias. When a virtual file of ``acme/tool`` is declared before ``acme/tool``
itself, the alias must not shadow the repository's own key:
``apm update acme/tool`` moves ``acme/tool`` and leaves the file where it is
locked.

Hermetic world: git reaches the local origin through ``insteadOf``; the GitHub
HTTP API answers rate-limited at the requests boundary, so the virtual file is
fetched by the sparse-git fallback, as in the private-file throttle lifecycle.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-dependency-cli-selection", "P-INV-I1", "P-INV-I5"),
]

_URL = "https://github.com/acme/tool.git"
_INSTALL = ("install", "--target", "copilot", "--parallel-downloads", "0")
_FILE_KEY = "acme/tool/prompts/review.prompt.md"
_REPO_KEY = "acme/tool"

# Fault only the HTTP boundary: every GitHub API answer is a spent quota, so
# the file comes through sparse git. Other hosts fail loudly.
_API_QUOTA_FAULT = """
from urllib.parse import urlparse as _apm_urlparse

def _apm_quota_response(self, request, **kwargs):
    host = _apm_urlparse(request.url).hostname
    if host not in ("api.github.com", "raw.githubusercontent.com"):
        raise AssertionError("Unexpected HTTP host: " + str(host))
    response = requests.Response()
    response.request = request
    response.url = request.url
    response.status_code = 404 if host == "raw.githubusercontent.com" else 403
    response._content = b'{"message": "fixture unavailable"}'
    if response.status_code == 403:
        response.headers["X-RateLimit-Remaining"] = "0"
        response.headers["Retry-After"] = "0"
    return response

if os.environ.get("APM_TEST_API_QUOTA_FAULT"):
    import requests
    requests.sessions.Session.send = _apm_quota_response
"""


def _skill(marker: str) -> str:
    return f"---\nname: tool\ndescription: Selection contract skill\n---\n# {marker}\n"


def _prompt(marker: str) -> str:
    return f"---\ndescription: review\n---\n\nReview {marker}.\n"


def _rows(project: Path) -> dict[str, dict]:
    lock = load_yaml(project / "apm.lock.yaml")
    return {
        f"{row['repo_url']}/{row.get('virtual_path') or ''}".rstrip("/"): row
        for row in lock["dependencies"]
    }


@pytest.mark.parametrize("repo_first", [False, True], ids=["file-first", "repo-first"])
def test_update_by_exact_key_moves_that_dependency_only(
    tmp_path: Path, apm_engine_command: tuple[str, ...], repo_first: bool
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    guard = isolated.root / "network_guard/sitecustomize.py"
    guard.write_text(guard.read_text(encoding="utf-8") + _API_QUOTA_FAULT, encoding="utf-8")
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    tree = isolated.package_root / "tool-tree"
    (tree / "skills" / "tool").mkdir(parents=True)
    (tree / "prompts").mkdir()
    (tree / "apm.yml").write_text("name: tool\nversion: 1.0.0\n", encoding="utf-8")
    (tree / "skills" / "tool" / "SKILL.md").write_text(_skill("skill one"), encoding="utf-8")
    (tree / "prompts" / "review.prompt.md").write_text(_prompt("one"), encoding="utf-8")
    repository = repositories.create("tool", source_tree=tree)
    first = repositories.commit(repository, message="one")
    env = {
        **repositories.url_rewrite_subprocess_env_many(((repository, _URL),)),
        "APM_TEST_API_QUOTA_FAULT": "1",
    }

    file_dep = {"git": _URL, "path": "prompts/review.prompt.md"}
    repo_dep = {"git": _URL, "ref": "main"}
    project = LocalPackageFactory(isolated.work_root).create(
        "project",
        dependencies=(repo_dep, file_dep) if repo_first else (file_dep, repo_dep),
        targets=("copilot",),
    )
    runner = ApmLifecycleRunner(apm_engine_command, scenario_timeout_seconds=300)
    installed = runner.run(_INSTALL, scenario_id="select-install", cwd=project.root, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    rows = _rows(project.root)
    assert rows[_REPO_KEY]["resolved_commit"] == first.sha
    assert rows[_FILE_KEY]["resolved_commit"] == first.sha

    (repository.worktree / "skills" / "tool" / "SKILL.md").write_text(
        _skill("skill two"), encoding="utf-8"
    )
    (repository.worktree / "prompts" / "review.prompt.md").write_text(
        _prompt("two"), encoding="utf-8"
    )
    second = repositories.commit(repository, message="two")

    updated = runner.run(
        ("update", "--yes", "--target", "copilot", "--parallel-downloads", "0", _REPO_KEY),
        scenario_id="select-update",
        cwd=project.root,
        env=env,
    )
    assert updated.returncode == 0, updated.stdout + updated.stderr
    rows = _rows(project.root)
    assert rows[_REPO_KEY]["resolved_commit"] == second.sha
    assert rows[_FILE_KEY]["resolved_commit"] == first.sha
    skill = project.root / ".agents/skills/tool/SKILL.md"
    assert "skill two" in skill.read_text(encoding="utf-8")
    prompt = project.root / ".github/prompts/review.prompt.md"
    assert "Review one." in prompt.read_text(encoding="utf-8")
