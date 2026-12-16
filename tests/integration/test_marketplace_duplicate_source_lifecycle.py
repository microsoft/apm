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
import shutil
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

    def catalog(
        self,
        name: str,
        subdir: str,
        *,
        direct_file: bool = False,
        in_project: bool = False,
        committed_only: bool = False,
    ) -> None:
        """Register a local catalog *name* listing ``review`` from *subdir*.

        *direct_file* registers the ``marketplace.json`` file itself, not its folder;
        *in_project* declares it in apm.yml's ``marketplaces:`` map instead;
        *committed_only* commits the catalog on ``main`` of a checkout and then
        removes the working-tree copy, so only the Git tree holds it.
        """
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
        if committed_only:
            _commit_and_remove(folder, self.env)
        source = folder / "marketplace.json" if direct_file else folder
        if in_project:
            manifest = load_yaml(self.root / "apm.yml")
            manifest.setdefault("marketplaces", []).append({"name": name, "source": str(source)})
            dump_yaml(manifest, self.root / "apm.yml")
            return
        self.run("marketplace", "add", str(source), "--name", name, expected=0)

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


def _commit_and_remove(folder: Path, env: dict[str, str]) -> None:
    """Commit *folder*'s catalog on ``main``, then delete the working-tree copy."""
    import subprocess

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=folder, env=env, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("add", "marketplace.json")
    git(
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "c",
    )
    (folder / "marketplace.json").unlink()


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


_FETCH_VERBS = ("clone", "fetch")


def _log_events(world: _World, log: Path, *commands: str) -> None:
    """Log each git call and a trusted ``pre-install`` script (running *commands*) to *log*.

    A ``git`` shim ahead of the real one on PATH appends ``git <args>``; the
    script appends ``pre-install``, so the log orders both.
    """
    real_git = shutil.which("git")
    shim = world.work / "git-shim"
    shim.mkdir()
    (shim / "git").write_text(
        f"#!/bin/sh\necho \"git $*\" >> '{log.as_posix()}'\nexec '{real_git}' \"$@\"\n"
    )
    (shim / "git").chmod(0o755)
    world.env = {**world.env, "PATH": f"{shim}{os.pathsep}{world.env.get('PATH', '')}"}
    manifest = load_yaml(world.root / "apm.yml")
    script = " && ".join((*commands, f"echo pre-install >> '{log.as_posix()}'"))
    manifest["lifecycle"] = {"pre-install": [{"type": "command", "bash": script}]}
    dump_yaml(manifest, world.root / "apm.yml")
    world.run("lifecycle", "trust", expected=0)
    log.unlink(missing_ok=True)


def _events(log: Path) -> list[str]:
    """``pre-install`` and package ``fetch`` (git clone or fetch), in order.

    A ``git ls-remote`` ref lookup is the root catalog resolution matching a
    version range; it is not a package fetch.
    """
    lines = log.read_text().splitlines() if log.exists() else []
    return [
        "pre-install" if line == "pre-install" else "fetch"
        for line in lines
        if line == "pre-install" or any(f" {verb} " in f" {line} " for verb in _FETCH_VERBS)
    ]


@pytest.mark.skipif(os.name == "nt", reason="the git shim and script are POSIX shell")
@pytest.mark.parametrize(
    "form", ["folder", "file", "committed-only"], ids=lambda form: f"catalog-{form}"
)
@pytest.mark.parametrize(
    ("mirror_subdir", "code", "expected"),
    [
        pytest.param("packages/review", 1, [], id="refused-no-script-no-fetch"),
        pytest.param("packages/other", 0, ["pre-install", "fetch"], id="valid-once-before-fetch"),
    ],
)
def test_shared_source_refusal_fires_before_any_pre_install_script(
    tmp_path: Path,
    apm_binary_path: Path,
    mirror_subdir: str,
    code: int,
    expected: list[str],
    form: str,
) -> None:
    """#6448: present catalogs are checked first; a refusal runs no script and fetches nothing.

    A valid install runs ``pre-install`` exactly once, before the first fetch.
    A fetch is a package ``git clone`` or ``git fetch``. ``git ls-remote`` is
    read-only root catalog resolution (the version-range tag lookup), which
    still runs before the refusal, as on main.
    """
    world = _World(tmp_path, apm_binary_path)
    kinds = {"direct_file": form == "file", "committed_only": form == "committed-only"}
    world.catalog("acme", "packages/review", **kinds)
    world.catalog("mirror", mirror_subdir, **kinds)
    world.declare("acme", "mirror")
    log = tmp_path / "events.log"
    _log_events(world, log)

    result = world.run(*_INSTALL, expected=code)

    output = _one_line(result)
    assert result.returncode == code
    assert (_NAMED[0] in output) is (code == 1), output
    events = _events(log)
    assert events[: len(expected)] == expected, events
    assert events.count("pre-install") == (code == 0), events
    assert ("fetch" in events) is (code == 0), events


@pytest.mark.skipif(os.name == "nt", reason="the git shim and script are POSIX shell")
def test_a_failed_root_catalog_read_never_runs_pre_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6448: a present but unreadable root catalog fails the install before any script."""
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/other")
    world.declare("acme", "mirror")
    log = tmp_path / "events.log"
    _log_events(world, log)
    (world.work / "catalog-mirror" / "marketplace.json").write_text("{ not json")

    result = world.run(*_INSTALL, expected=1)

    assert result.returncode == 1
    assert "Failed to resolve marketplace dependency 'review'" in _one_line(result)
    assert "pre-install" not in _events(log), _one_line(result)
    # The valid root (review@acme) is never fetched before the refusal (#6546 review).
    assert "fetch" not in _events(log), _one_line(result)


@pytest.mark.skipif(os.name == "nt", reason="the git shim and script are POSIX shell")
@pytest.mark.parametrize(
    ("mirror_subdir", "code"),
    [
        pytest.param("packages/other", 0, id="generated-catalog-resolves"),
        pytest.param("packages/review", 1, id="generated-duplicate-refused-after-script"),
    ],
)
@pytest.mark.parametrize("in_project", [False, True], ids=["registered", "project-map"])
def test_pre_install_that_generates_a_root_catalog_still_runs_first(
    tmp_path: Path, apm_binary_path: Path, mirror_subdir: str, code: int, in_project: bool
) -> None:
    """#6448: an absent local catalog is not checked early; the script runs first, as before.

    The install then resolves from the catalog the script wrote; a duplicate
    source it introduces is refused after the script, as on main.
    """
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review", in_project=in_project)
    world.catalog("mirror", mirror_subdir, in_project=in_project)
    world.declare("acme", "mirror")
    catalog = world.work / "catalog-mirror" / "marketplace.json"
    saved = world.work / "mirror-catalog.json"
    shutil.move(catalog, saved)
    log = tmp_path / "events.log"
    _log_events(world, log, f"cp '{saved.as_posix()}' '{catalog.as_posix()}'")

    result = world.run(*_INSTALL, expected=code)

    output = _one_line(result)
    events = _events(log)
    assert result.returncode == code
    assert events[0] == "pre-install" and events.count("pre-install") == 1, events
    assert (_NAMED[0] in output) is (code == 1), output
    if code == 0:
        lock = load_yaml(world.root / "apm.lock.yaml")
        assert sorted(dep["discovered_via"] for dep in lock["dependencies"]) == ["acme", "mirror"]


@pytest.mark.skipif(os.name == "nt", reason="the git shim and script are POSIX shell")
def test_a_deferred_pre_install_that_writes_a_root_skill_deploys_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6448: a held pre-install that creates the project's first .apm/ skill still deploys it."""
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/other")
    world.declare("acme", "mirror")
    skill = world.root / ".apm" / "skills" / "demo" / "SKILL.md"
    assert not (world.root / ".apm").exists()
    prepared = world.work / "demo-skill.md"
    prepared.write_text("---\nname: demo\ndescription: d\n---\nbody\n", encoding="utf-8")
    log = tmp_path / "events.log"
    _log_events(
        world,
        log,
        f"mkdir -p '{skill.parent.as_posix()}'",
        f"cp '{prepared.as_posix()}' '{skill.as_posix()}'",
    )

    result = world.run(*_INSTALL, expected=0)

    events = _events(log)
    assert events[0] == "pre-install", events
    deployed = world.root / ".agents" / "skills" / "demo" / "SKILL.md"
    assert deployed.is_file(), _one_line(result)
    assert "body" in deployed.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="the git shim and script are POSIX shell")
def test_a_catalog_plugin_nested_in_a_declared_git_root_refuses_before_pre_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6448 (#6546 review): one catalog plugin under a directly declared Git root refuses
    the install before the ``pre-install`` script runs and before any fetch."""
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.declare("acme")
    manifest = load_yaml(world.root / "apm.yml")
    manifest["dependencies"]["apm"].append(f"{_HOST}/acme/skills")
    dump_yaml(manifest, world.root / "apm.yml")
    log = tmp_path / "events.log"
    _log_events(world, log)
    manifest_before = (world.root / "apm.yml").read_bytes()

    result = world.run(*_INSTALL, expected=1)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert (
        f"{_HOST}/acme/skills and its subdirectory package {_SOURCE} cannot both be declared"
    ) in output, output
    assert (world.root / "apm.yml").read_bytes() == manifest_before
    assert not (world.root / "apm.lock.yaml").exists(), output
    assert not (world.root / "apm_modules").exists(), output
    events = log.read_text().splitlines() if log.exists() else []
    assert "pre-install" not in events, events
    fetches = [line for line in events if any(f" {v} " in f" {line} " for v in _FETCH_VERBS)]
    assert fetches == [], events


@pytest.mark.skipif(os.name == "nt", reason="the git shim and script are POSIX shell")
@pytest.mark.parametrize(
    "entry",
    [
        pytest.param("./local-pkg", id="plain-local"),
        pytest.param({"path": "./local-pkg", "alias": "mine"}, id="non-nesting-alias"),
    ],
)
def test_a_catalog_plugin_beside_only_local_roots_runs_pre_install_first(
    tmp_path: Path, apm_binary_path: Path, entry: object
) -> None:
    """Negative control (#6448): with no direct Git root and no alias holding the plugin,
    one catalog plugin cannot nest, so ``pre-install`` still runs first and the install
    succeeds."""
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.declare("acme")
    local = world.root / "local-pkg"
    (local / "skills" / "mine").mkdir(parents=True)
    (local / "skills" / "mine" / "SKILL.md").write_text("---\nname: mine\ndescription: d\n---\nb\n")
    dump_yaml({"name": "local-pkg", "version": "1.0.0"}, local / "apm.yml")
    manifest = load_yaml(world.root / "apm.yml")
    manifest["dependencies"]["apm"].append(entry)
    dump_yaml(manifest, world.root / "apm.yml")
    log = tmp_path / "events.log"
    _log_events(world, log)

    result = world.run(*_INSTALL, expected=0)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    events = _events(log)
    assert events[0] == "pre-install" and events.count("pre-install") == 1, events
    assert (world.root / "apm.lock.yaml").is_file(), output


@pytest.mark.skipif(os.name == "nt", reason="the git shim and script are POSIX shell")
def test_a_catalog_plugin_nested_in_an_aliased_local_root_refuses_before_pre_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6448 (#6546 review): ``{path: ./local-pkg, alias: acme}`` installs at
    ``apm_modules/acme``, which holds the catalog plugin ``acme/skills/packages/review``.
    The install is refused and the ``pre-install`` script never runs."""
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.declare("acme")
    local = world.root / "local-pkg"
    (local / "skills" / "mine").mkdir(parents=True)
    (local / "skills" / "mine" / "SKILL.md").write_text("---\nname: mine\ndescription: d\n---\nb\n")
    dump_yaml({"name": "local-pkg", "version": "1.0.0"}, local / "apm.yml")
    manifest = load_yaml(world.root / "apm.yml")
    manifest["dependencies"]["apm"].append({"path": "./local-pkg", "alias": "acme"})
    dump_yaml(manifest, world.root / "apm.yml")
    log = tmp_path / "events.log"
    _log_events(world, log)
    manifest_before = (world.root / "apm.yml").read_bytes()

    result = world.run(*_INSTALL, expected=1)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "cannot both be declared" in output, output
    assert (world.root / "apm.yml").read_bytes() == manifest_before
    assert not (world.root / "apm.lock.yaml").exists(), output
    events = log.read_text().splitlines() if log.exists() else []
    assert "pre-install" not in events, events
