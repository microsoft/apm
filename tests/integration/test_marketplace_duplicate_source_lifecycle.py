"""Two marketplace declarations for one Git source are refused at install (#6406).

``apm.lock.yaml`` keeps one marketplace label per Git source, so a project
that declares ``review@acme`` and ``review@mirror`` for the same source could
install and then never update. ``apm install`` refuses that ``apm.yml`` before
any write, naming both declarations and the shared source; a project already
in that state gets the same guidance from ``apm update``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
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
_NAME = "review"
_SOURCE = f"{_HOST}/acme/skills/packages/review"
_INSTALL = ("install", "--parallel-downloads", "0")
_RECOVERY = (
    "Keep one of them in apm.yml, then run 'apm install' to record the one you keep "
    "in apm.lock.yaml, then run 'apm update'."
)
_NAMED = (
    f"review@acme and review@mirror resolve to the same Git source {_SOURCE}",
    _RECOVERY,
)


class _World:
    def __init__(self, tmp_path: Path, binary: Path) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        env = isolated.subprocess_env()
        repositories = LocalGitRepositoryFactory(isolated.repository_root, env=env)
        repository = repositories.create("skills")
        for subdir in ("packages/review", "packages/other"):
            skill = repository.worktree / subdir / "skills" / _NAME / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(f"---\nname: {_NAME}\ndescription: {subdir}\n---\nbody\n")
            dump_yaml({"name": _NAME, "version": "1.0.0"}, repository.worktree / subdir / "apm.yml")
        commit = repositories.commit(repository, message="publish")
        repositories.tag(repository, "review-v1.0.0", commit)
        self.env = repositories.url_rewrite_subprocess_env(repository, _REMOTE)
        self.apm_home = isolated.config_root
        self.work = isolated.work_root
        self.root = (
            LocalPackageFactory(isolated.work_root)
            .create("consumer", dependencies=(), targets=("copilot",))
            .root
        )
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)

    def catalog(self, name: str, subdir: str) -> None:
        """Register a local catalog *name* listing ``review`` from *subdir*."""
        folder = self.work / f"catalog-{name}"
        folder.mkdir()
        plugin = {
            "name": _NAME,
            "source": {
                "source": "git-subdir",
                "url": _REMOTE,
                "path": subdir,
                "tag_pattern": "review-v{version}",
            },
        }
        (folder / "marketplace.json").write_text(
            json.dumps({"name": name, "plugins": [plugin]}), encoding="utf-8"
        )
        self.run("marketplace", "add", str(folder), "--name", name, expected=0)

    def declare(self, *catalogs: str, name: str = _NAME, user_scope: bool = False) -> None:
        path = (self.apm_home if user_scope else self.root) / "apm.yml"
        manifest = load_yaml(path) if path.exists() else {"name": "user", "version": "1.0.0"}
        manifest.setdefault("dependencies", {})["apm"] = [
            {"name": name if index == 0 else _NAME, "marketplace": catalog, "version": "^1.0.0"}
            for index, catalog in enumerate(catalogs)
        ]
        dump_yaml(manifest, path)

    def run(self, *args: str, expected: int) -> CommandResult:
        result = self.runner.run(
            args, scenario_id="duplicate-marketplace-source", cwd=self.root, env=self.env
        )
        assert result.returncode == expected, f"{result.command!r}\n{result.stdout}{result.stderr}"
        return result

    def state(self) -> tuple:
        snapshot = LifecycleStateSnapshot.capture(self.root, targets=("copilot",))
        files = sorted(
            str(path.relative_to(self.root))
            for path in self.root.rglob("*")
            if path.is_file() and ".git" not in path.parts
        )
        return snapshot.manifest_bytes, snapshot.lockfile_bytes, snapshot.files, files


def _one_line(result: CommandResult) -> str:
    return " ".join((result.stdout + result.stderr).split())


def test_install_refuses_two_declarations_for_one_source_before_any_write(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/review")
    world.declare("acme", "mirror")
    before = world.state()

    result = world.run(*_INSTALL, expected=1)

    output = _one_line(result)
    assert result.returncode == 1
    for part in _NAMED:
        assert part in output, output
    assert world.state() == before
    assert not (world.root / "apm.lock.yaml").exists()


def test_update_names_the_shared_source_for_a_project_already_stuck(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/review")
    world.declare("acme")
    world.run(*_INSTALL, expected=0)
    # The second declaration for the same source an earlier apm let in.
    world.declare("acme", "mirror")
    before = world.state()

    for args in (("update", "--yes"), ("update", "--dry-run")):
        result = world.run(*args, expected=1)
        output = _one_line(result)
        assert result.returncode == 1
        for part in _NAMED:
            assert part in output, output
        assert "without its marketplace provenance" not in output, output
    assert world.state() == before


def test_update_names_the_shared_source_when_apm_yml_recases_the_locked_declaration(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Marketplace and package names compare case-insensitively (#6406)."""
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/review")
    world.declare("acme")
    world.run(*_INSTALL, expected=0)
    world.declare("ACME", "mirror", name="Review")
    before = world.state()

    result = world.run("update", "--yes", expected=1)

    output = _one_line(result)
    assert result.returncode == 1
    for part in _NAMED:
        assert part in output, output
    assert "without its marketplace provenance" not in output, output
    assert world.state() == before


def test_two_catalogs_on_different_sources_install_and_update(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/other")
    world.declare("acme", "mirror")

    installed = world.run(*_INSTALL, expected=0)
    updated = world.run("update", "--yes", expected=0)

    assert installed.returncode == 0
    assert updated.returncode == 0
    lock = load_yaml(world.root / "apm.lock.yaml")
    assert sorted(dep["discovered_via"] for dep in lock["dependencies"]) == ["acme", "mirror"]


@pytest.mark.parametrize("keep", ["acme", "mirror"])
def test_a_stuck_project_recovers_by_the_printed_steps_keeping_either_declaration(
    tmp_path: Path, apm_binary_path: Path, keep: str
) -> None:
    """Keep one declaration, install so the lock records it, then update (#6406)."""
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/review")
    world.declare("acme")
    world.run(*_INSTALL, expected=0)
    world.declare("acme", "mirror")
    assert _RECOVERY in _one_line(world.run("update", "--yes", expected=1))

    world.declare(keep)
    world.run(*_INSTALL, expected=0)
    updated = world.run("update", "--yes", expected=0)

    assert updated.returncode == 0
    rows = load_yaml(world.root / "apm.lock.yaml")["dependencies"]
    assert [(row.get("discovered_via"), row.get("marketplace_plugin_name")) for row in rows] == [
        (keep, _NAME)
    ]


def test_update_g_names_the_user_scope_recovery_and_its_printed_steps_converge(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Under -g the shared-source recovery names the -g commands, and they work (#6483)."""
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/review")
    world.declare("acme", user_scope=True)
    world.run(*_INSTALL, "-g", expected=0)
    world.declare("acme", "mirror", user_scope=True)
    lock = world.apm_home / "apm.lock.yaml"
    before = (lock.read_bytes(), world.state())

    refused = world.run("update", "-g", "--yes", expected=1)

    output = _one_line(refused)
    assert _NAMED[0] in output, output
    assert (
        "Keep one of them in ~/.apm/apm.yml, then run 'apm install -g' to record the one "
        "you keep in ~/.apm/apm.lock.yaml, then run 'apm update -g'."
    ) in output, output
    assert _RECOVERY not in output, output
    assert (lock.read_bytes(), world.state()) == before
    # Execute the printed steps at the refused scope.
    world.declare("mirror", user_scope=True)
    world.run(*_INSTALL, "-g", expected=0)
    world.run("update", "-g", "--yes", expected=0)
    rows = load_yaml(lock)["dependencies"]
    assert [(row.get("discovered_via"), row.get("marketplace_plugin_name")) for row in rows] == [
        ("mirror", _NAME)
    ]
    assert world.state() == before[1]


def _tree_bytes(*roots: Path) -> dict[str, bytes]:
    return {
        str(path): path.read_bytes()
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.parts
    }


def test_update_refuses_two_aliases_of_one_remote_catalog_and_changes_no_marketplace_state(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The shared-source refusal comes before re-verification restores a row (#6406)."""
    from tests.integration.test_marketplace_origin_evidence_lifecycle import (
        _INSTALL_FLAGS,
        _PLUGIN,
        _REMOTE_A,
        _UPDATE_FLAGS,
        _publish_catalog,
    )

    isolated = IsolatedApmEnvironment.create(
        tmp_path.resolve() / "world", base_env=dict(os.environ)
    )
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    catalog, _ = _publish_catalog(repositories, "catalog-a", _REMOTE_A, "from catalog A")
    env = repositories.url_rewrite_subprocess_env_many(((catalog, _REMOTE_A),))
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer", targets=("codex",), dependencies=({"name": _PLUGIN, "marketplace": "acme"},)
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    runner.run_sequence(
        (
            ("marketplace", "add", _REMOTE_A, "--name", "acme", "--ref", "main"),
            ("marketplace", "add", _REMOTE_A, "--name", "mirror", "--ref", "main"),
            ("install", *_INSTALL_FLAGS),
        ),
        expected_returncodes=(0, 0, 0),
        scenario_id="duplicate-marketplace-source-remote",
        cwd=consumer.root,
        env=env,
    )
    manifest = load_yaml(consumer.root / "apm.yml")
    manifest["dependencies"]["apm"] = [
        {"name": _PLUGIN, "marketplace": "acme"},
        {"name": _PLUGIN, "marketplace": "mirror"},
    ]
    dump_yaml(manifest, consumer.root / "apm.yml")
    before = _tree_bytes(isolated.config_root, isolated.cache_root, consumer.root)

    result = runner.run(
        ("update", "--yes", *_UPDATE_FLAGS),
        scenario_id="duplicate-marketplace-source-remote",
        cwd=consumer.root,
        env=env,
    )

    output = _one_line(result)
    assert result.returncode == 1, output
    assert f"{_PLUGIN}@acme and {_PLUGIN}@mirror resolve to the same Git source" in output
    assert _RECOVERY in output
    assert _tree_bytes(isolated.config_root, isolated.cache_root, consumer.root) == before


@pytest.mark.parametrize("legacy_alias", ["acme", "mirror"])
def test_update_follows_a_catalog_that_moved_the_locked_declaration_to_another_source(
    tmp_path: Path, apm_binary_path: Path, legacy_alias: str
) -> None:
    """A lock label whose declaration now resolves elsewhere is no shared source (#6406).

    The catalog moves ``example-plugin`` to a new path and lists ``legacy`` at the
    old one: apm.yml declaring both names two sources, so update relabels the old
    row to ``legacy@<alias>`` and records the moved one. ``mirror`` is a second
    alias of the same remote catalog: the move is read through it, not through a
    stale cached read of ``acme`` (#6478).
    """
    from tests.integration.test_marketplace_origin_evidence_lifecycle import (
        _INSTALL_FLAGS,
        _PLUGIN,
        _REMOTE_A,
        _SUBDIR,
        _UPDATE_FLAGS,
        _publish_catalog,
        _skill_document,
    )

    isolated = IsolatedApmEnvironment.create(
        tmp_path.resolve() / "world", base_env=dict(os.environ)
    )
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    catalog, _ = _publish_catalog(repositories, "catalog-a", _REMOTE_A, "from catalog A")
    env = repositories.url_rewrite_subprocess_env_many(((catalog, _REMOTE_A),))
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer", targets=("codex",), dependencies=({"name": _PLUGIN, "marketplace": "acme"},)
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    aliases = ("acme",) if legacy_alias == "acme" else ("acme", legacy_alias)
    runner.run_sequence(
        (
            *(
                ("marketplace", "add", _REMOTE_A, "--name", name, "--ref", "main")
                for name in aliases
            ),
            ("install", *_INSTALL_FLAGS),
        ),
        expected_returncodes=(0,) * (len(aliases) + 1),
        scenario_id="duplicate-marketplace-source-catalog-move",
        cwd=consumer.root,
        env=env,
    )
    packages = LocalPackageFactory(catalog.worktree / "plugins")
    moved = packages.create("moved-plugin", targets=("codex",))
    packages.add_skill(moved, _PLUGIN, _skill_document("moved"))
    listing = catalog.worktree / ".claude-plugin" / "marketplace.json"
    document = json.loads(listing.read_text(encoding="utf-8"))
    entry = document["plugins"][0]
    document["plugins"] = [
        {**entry, "source": {**entry["source"], "path": "plugins/moved-plugin"}},
        {**entry, "name": "legacy", "source": {**entry["source"], "path": _SUBDIR}},
    ]
    listing.write_text(json.dumps(document), encoding="utf-8")
    repositories.commit(catalog, message="move example-plugin; list legacy at its old path")
    manifest = load_yaml(consumer.root / "apm.yml")
    manifest["dependencies"]["apm"] = [
        {"name": _PLUGIN, "marketplace": "acme"},
        {"name": "legacy", "marketplace": legacy_alias},
    ]
    dump_yaml(manifest, consumer.root / "apm.yml")

    result = runner.run(
        ("update", "--yes", *_UPDATE_FLAGS),
        scenario_id="duplicate-marketplace-source-catalog-move",
        cwd=consumer.root,
        env=env,
    )

    output = _one_line(result)
    assert result.returncode == 0, output
    assert "resolve to the same Git source" not in output, output
    # Restored once, though both the label restore and the digest refresh touch it.
    restored = "Restored marketplace provenance for "
    relabeled = f"(legacy@{legacy_alias}) from its catalog."
    assert [line for line in result.stdout.splitlines() if restored in line] == [
        line for line in result.stdout.splitlines() if relabeled in line
    ], output
    assert sum(relabeled in line for line in result.stdout.splitlines()) == 1
    rows = load_yaml(consumer.root / "apm.lock.yaml")["dependencies"]
    labels = {
        row["marketplace_plugin_name"]: row["repo_url"] + "/" + row.get("virtual_path", "")
        for row in rows
    }
    assert sorted(labels) == ["example-plugin", "legacy"], rows
    assert labels["legacy"].endswith(_SUBDIR), rows
    assert labels["example-plugin"].endswith("plugins/moved-plugin"), rows
    origins = {row["marketplace_plugin_name"]: row["discovered_via"] for row in rows}
    assert origins == {"example-plugin": "acme", "legacy": legacy_alias}, rows
