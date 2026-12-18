"""A plugin release follows the producer guide end to end on the shipped CLI (#5765).

PROMISE: a marketplace built with the documented producer recipe
(docs/src/content/docs/producer/publish-to-a-marketplace.mdx: marketplace init,
package remove/add, marketplace check, pack, the release checks, commit and tag)
lets a clean consumer register it at the release tag and install the plugin at
that tag's commit with the exact bytes the producer released; ``pack
--check-clean`` refuses a catalog that no longer matches apm.yml (exit 4) and
writes nothing, separately from the lockfile-commit check (#5763).
CELL: OP=marketplace-init|package-add|check|pack|check-clean|marketplace-add|install
SRC=git-marketplace-monorepo NET=none (git rewritten to local repositories)
"""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_marketplace import local_catalog_env

pytestmark = [
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-marketplace.entry_sha_matches_lock"),
]

_REMOTE = "https://github.com/contoso/agent-marketplace"
# Bytes, so the fixture and the oracle mean the same thing on every platform (no CRLF rewrite).
_SKILL = b"---\nname: review\ndescription: Review code\n---\n# Review\nRead the diff first.\n"
_CATALOG = ".claude-plugin/marketplace.json"
_TAG = "v1.0.0"


def _ok(result: CommandResult) -> CommandResult:
    assert result.returncode == 0, f"{result.command}\n{result.stdout}\n{result.stderr}"
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), stream
    return result


def _produce(tmp_path: Path, engine: tuple[str, ...]):
    """The producer recipe: a monorepo marketplace listing ./plugins/review at 1.0.0."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner(engine)
    market = isolated.work_root / "agent-marketplace"
    plugin = market / "plugins" / "review"
    (plugin / ".apm" / "skills" / "review").mkdir(parents=True)
    (plugin / ".apm" / "skills" / "review" / "SKILL.md").write_bytes(_SKILL)
    dump_yaml(
        {
            "name": "review",
            "version": "1.0.0",
            "description": "Review skills",
            "license": "MIT",
            "targets": ["claude"],
            "dependencies": {},  # a bundle of the package's own content (apm pack --archive)
        },
        plugin / "apm.yml",
    )

    def apm(*args: str) -> CommandResult:
        return runner.run(args, cwd=market, env=env, scenario_id=" ".join(args))

    _ok(apm("marketplace", "init", "--owner", "contoso", "--name", "contoso"))
    _ok(apm("marketplace", "package", "remove", "example-package", "--yes"))
    _ok(
        apm(
            "marketplace", "package", "add", "./plugins/review", "--name", "review",
            "--version", "1.0.0", "--category", "developer-tools", "--no-verify",
        )
    )  # fmt: skip
    # The release is 1.0.0: the lockstep versioning strategy checks package versions
    # against the marketplace's own version.
    manifest = load_yaml(market / "apm.yml")
    manifest["version"] = "1.0.0"
    manifest["license"] = "MIT"
    dump_yaml(manifest, market / "apm.yml")
    checked = _ok(apm("marketplace", "check"))
    assert "[+] All 1 entries OK" in checked.stdout + checked.stderr
    _ok(apm("pack"))
    assert (market / _CATALOG).is_file()
    return isolated, env, runner, market, apm


def test_a_released_plugin_installs_at_its_tag_with_its_exact_bytes(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    isolated, env, runner, market, apm = _produce(tmp_path, apm_engine_command)
    catalog = (market / _CATALOG).read_bytes()

    released = _ok(apm("pack", "--check-versions", "--check-clean"))  # the release checks
    assert "working tree clean" in released.stdout + released.stderr
    assert (market / _CATALOG).read_bytes() == catalog, "the release checks write nothing"

    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = repositories.create("agent-marketplace", source_tree=market)
    commit = repositories.commit(repository, message="Marketplace 1.0.0")
    repositories.tag(repository, _TAG, commit)
    # Work after the release lands on the default branch; consumers pinned to the tag never see it.
    next_skill = (
        repository.worktree / "plugins" / "review" / ".apm" / "skills" / "review" / "SKILL.md"
    )
    next_skill.write_bytes(_SKILL + b"Unreleased edit.\n")
    head = repositories.commit(repository, message="next")
    assert head.sha != commit.sha

    # The release job: archive the tagged package and publish its checksum next to it.
    plugin = market / "plugins" / "review"
    _ok(runner.run(("pack", "--archive"), cwd=plugin, env=env, scenario_id="pack --archive"))
    archive = plugin / "build" / "review-1.0.0.zip"
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.read("review-1.0.0/skills/review/SKILL.md") == _SKILL
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum = archive.with_name(archive.name + ".sha256")
    checksum.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    recorded, name = checksum.read_text(encoding="ascii").split()
    assert name == archive.name
    assert hashlib.sha256((checksum.parent / name).read_bytes()).hexdigest() == recorded
    consumer_env = local_catalog_env(
        repositories.url_rewrite_subprocess_env(repository, _REMOTE), tmp_path / "catalog"
    )

    consumer = isolated.work_root / "consumer"
    consumer.mkdir()
    dump_yaml({"name": "consumer", "version": "0.0.1", "targets": ["claude"]}, consumer / "apm.yml")

    def use(*args: str) -> CommandResult:
        return runner.run(args, cwd=consumer, env=consumer_env, scenario_id=" ".join(args))

    _ok(use("marketplace", "add", "contoso/agent-marketplace", "--ref", _TAG, "--name", "contoso"))
    _ok(use("install", "review@contoso"))

    deployed = consumer / ".claude" / "skills" / "review" / "SKILL.md"
    assert deployed.read_bytes() == _SKILL  # the released bytes, exactly
    (locked,) = load_yaml(consumer / "apm.lock.yaml")["dependencies"]
    assert locked["resolved_commit"] == commit.sha, locked
    assert locked.get("discovered_via") == "contoso", locked

    converged = (consumer / "apm.lock.yaml").read_bytes()
    _ok(use("install"))
    assert (consumer / "apm.lock.yaml").read_bytes() == converged  # I2


def test_check_clean_refuses_a_catalog_apm_yml_no_longer_matches(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """--check-clean (exit 4) is its own gate: a changed listing, no lockfile involved."""
    _, _, _, market, apm = _produce(tmp_path, apm_engine_command)
    catalog = (market / _CATALOG).read_bytes()
    manifest = load_yaml(market / "apm.yml")
    manifest["marketplace"]["packages"][0]["description"] = "Review skills, revised"
    dump_yaml(manifest, market / "apm.yml")

    dirty = apm("pack", "--check-clean")

    assert dirty.returncode == 4, f"{dirty.stdout}\n{dirty.stderr}"
    assert (market / _CATALOG).read_bytes() == catalog, "--check-clean writes nothing"
    assert not (market / "apm.lock.yaml").exists()
    assert json.loads(catalog)["plugins"][0]["name"] == "review"
