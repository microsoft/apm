"""``apm update`` judges a current marketplace dependency by its verified source (#6321).

With nothing to update, full and targeted ``apm update`` and their
``--dry-run`` previews must judge ``dependencies.allow`` against the same
verified Git source ``apm install`` judges, never the synthetic
``_marketplace/<marketplace>/<package>`` identity of the declaration.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_HOST = "git.example.invalid"
_REMOTE = f"https://{_HOST}/acme/skills"
_SUBDIR = "packages/review"
_SOURCE = f"{_HOST}/acme/skills/{_SUBDIR}"
_CATALOG = "acme"
_NAME = "review"
_SKILL = "---\nname: review\ndescription: Review fixture\n---\nRELEASE=1.0.0\n"
_UPDATES = (
    ("update", "--yes"),
    ("update", f"{_NAME}@{_CATALOG}", "--yes"),
)
_PREVIEWS = (
    ("update", "--dry-run"),
    ("update", f"{_NAME}@{_CATALOG}", "--dry-run"),
)


def _policy(path: Path, allow: str) -> Path:
    dump_yaml(
        {
            "name": "acme-policy",
            "version": "1.0.0",
            "enforcement": "block",
            "dependencies": {"allow": [allow]},
        },
        path,
    )
    return path


def _output(result: CommandResult) -> str:
    return " ".join(f"{result.stdout}\n{result.stderr}".split())


def _state(root: Path) -> tuple:
    snapshot = LifecycleStateSnapshot.capture(root, targets=("copilot",))
    return (
        snapshot.manifest_bytes,
        snapshot.lockfile_bytes,
        snapshot.files,
        snapshot.deployment_records,
    )


def test_current_marketplace_dependency_is_judged_by_its_verified_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=environment)
    repository = repositories.create("skills")
    package = repository.worktree / _SUBDIR
    skill = package / "skills" / _NAME / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(_SKILL, encoding="utf-8")
    dump_yaml({"name": _NAME, "version": "1.0.0"}, package / "apm.yml")
    commit = repositories.commit(repository, message="publish review")
    repositories.tag(repository, "review-v1.0.0", commit)
    environment = repositories.url_rewrite_subprocess_env(repository, _REMOTE)
    catalog = isolated.work_root / "catalog"
    catalog.mkdir()
    (catalog / "marketplace.json").write_text(
        json.dumps(
            {
                "name": _CATALOG,
                "plugins": [
                    {
                        "name": _NAME,
                        "source": {
                            "source": "git-subdir",
                            "url": _REMOTE,
                            "path": _SUBDIR,
                            "tag_pattern": "review-v{version}",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer",
        dependencies=({"name": _NAME, "marketplace": _CATALOG, "version": "^1.0.0"},),
        targets=("copilot",),
    )
    allowed = _policy(isolated.work_root / "allowed.yml", f"{_HOST}/acme/**")
    excluded = _policy(isolated.work_root / "excluded.yml", f"{_HOST}/other/**")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    def run(args: tuple[str, ...], policy: Path, expected: int) -> str:
        result = runner.run(
            (*args, "--policy", str(policy)),
            scenario_id="update-policy-marketplace-source",
            cwd=consumer.root,
            env=environment,
        )
        output = _output(result)
        assert result.returncode == expected, f"{result.command!r}\n{output}"
        assert "_marketplace/" not in output, output
        return output

    runner.run(
        ("marketplace", "add", str(catalog), "--name", _CATALOG),
        scenario_id="update-policy-marketplace-source",
        cwd=consumer.root,
        env=environment,
    )
    run(("install", "--parallel-downloads", "0"), allowed, 0)
    installed = _state(consumer.root)
    assert installed[1] is not None
    assert any(state.relative_path.endswith("SKILL.md") for state in installed[2])

    # Allowed source: the converged install, both updates and both previews pass.
    run(("install", "--parallel-downloads", "0"), allowed, 0)
    for args in _UPDATES:
        assert "already at their latest matching refs" in run(args, allowed, 0)
    for args in _PREVIEWS:
        assert "blocked" not in run(args, allowed, 0).lower()
    assert _state(consumer.root) == installed

    # Excluded source: install and both updates still refuse, naming the real source.
    for args in (("install", "--parallel-downloads", "0"), *_UPDATES):
        output = run(args, excluded, 1)
        assert f"{_SOURCE} -- not in allowed sources" in output, output
    # Previews keep their exit rule and never name the synthetic identity.
    for args in _PREVIEWS:
        run(args, excluded, 0)
    assert _state(consumer.root) == installed
