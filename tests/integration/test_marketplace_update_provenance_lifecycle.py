"""Real-CLI marketplace alias ownership across a moving Git branch update."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.empty_lock import is_empty_lock
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
]

_HOST = "gitlab.example.invalid"
_REPO = "team/platform/agent-catalog"
_REMOTE = f"https://{_HOST}/{_REPO}"
_MARKETPLACE = "example-marketplace"
_PLUGIN = "example-plugin"
_SUBDIR = f"plugins/{_PLUGIN}"
_ALIAS = f"{_PLUGIN}@{_MARKETPLACE}"


def _skill_document(revision: str) -> str:
    return (
        "---\n"
        f"name: {_PLUGIN}\n"
        "description: Marketplace update lifecycle fixture\n"
        "---\n"
        f"# {revision}\n"
    )


def _locked_dependency(lock_path: Path) -> dict[str, object]:
    dependencies = load_yaml(lock_path)["dependencies"]
    assert len(dependencies) == 1
    return dependencies[0]


@pytest.mark.parametrize("global_scope", [False, True], ids=["project", "global"])
def test_branch_update_retains_marketplace_alias_for_offline_uninstall(
    tmp_path: Path,
    apm_binary_path: Path,
    global_scope: bool,
) -> None:
    """A real branch advance preserves host-qualified provenance and removal."""
    # Canonical HOME keeps macOS /var and /private/var paths identical for ownership.
    isolated = IsolatedApmEnvironment.create(
        tmp_path.resolve() / "isolated", base_env=dict(os.environ)
    )
    environment = isolated.subprocess_env()
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=environment)
    repository = repositories.create("agent-catalog")
    packages = LocalPackageFactory(repository.worktree / "plugins")
    package = packages.create(_PLUGIN, targets=("codex",))
    skill_source = packages.add_skill(package, _PLUGIN, _skill_document("before update"))
    marketplace_dir = repository.worktree / ".claude-plugin"
    marketplace_dir.mkdir()
    (marketplace_dir / "marketplace.json").write_text(
        json.dumps(
            {
                "name": _MARKETPLACE,
                "owner": {"name": "APM Test"},
                "plugins": [
                    {
                        "name": _PLUGIN,
                        "source": {
                            "source": "git-subdir",
                            "url": _REMOTE,
                            "path": _SUBDIR,
                            "ref": "main",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    initial_commit = repositories.commit(repository, message="publish initial plugin")
    repositories.install_url_rewrite(repository, _REMOTE)
    (isolated.home / ".gitconfig").write_bytes(Path(environment["GIT_CONFIG_GLOBAL"]).read_bytes())
    environment = repositories.url_rewrite_subprocess_env(repository, _REMOTE)
    consumer = LocalPackageFactory(isolated.work_root).create("consumer", targets=("codex",))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    scope_args = ("--global",) if global_scope else ()
    workspace = isolated.config_root if global_scope else consumer.root
    deploy_root = isolated.home if global_scope else consumer.root
    lock_path = workspace / "apm.lock.yaml"
    deployed_skill = deploy_root / ".agents" / "skills" / _PLUGIN / "SKILL.md"
    unrelated_skill = deploy_root / ".agents" / "skills" / "user-owned" / "SKILL.md"
    unrelated_skill.parent.mkdir(parents=True)
    unrelated_skill.write_text("User-owned content\n", encoding="utf-8")

    runner.run_sequence(
        (
            ("marketplace", "add", _REMOTE, "--name", _MARKETPLACE, "--ref", "main"),
            (
                "install",
                _ALIAS,
                *scope_args,
                "--target",
                "codex",
                "--no-policy",
                "--parallel-downloads",
                "0",
            ),
        ),
        expected_returncodes=(0, 0),
        scenario_id="marketplace-alias-install",
        cwd=consumer.root,
        env=environment,
    )
    before = _locked_dependency(lock_path)
    assert before["resolved_commit"] == initial_commit.sha
    assert before["discovered_via"] == _MARKETPLACE
    assert before["marketplace_plugin_name"] == _PLUGIN
    assert before["host"] == _HOST
    assert before["repo_url"] == _REPO
    assert before["virtual_path"] == _SUBDIR
    assert deployed_skill.read_text(encoding="utf-8") == _skill_document("before update")
    runner.run_sequence(
        (("uninstall", _ALIAS, *scope_args, "--dry-run"),),
        expected_returncodes=(0,),
        scenario_id="marketplace-alias-preview-before-update",
        cwd=consumer.root,
        env=environment,
    )

    # Advance only the producer's actual branch; consumer state is CLI-owned.
    skill_source.write_text(_skill_document("after update"), encoding="utf-8")
    updated_commit = repositories.commit(repository, message="advance plugin branch")
    runner.run_sequence(
        (("update", *scope_args, "--yes", "--target", "codex", "--parallel-downloads", "0"),),
        expected_returncodes=(0,),
        scenario_id="marketplace-alias-update",
        cwd=consumer.root,
        env=environment,
    )
    after = _locked_dependency(lock_path)
    assert after["resolved_commit"] == updated_commit.sha
    assert deployed_skill.read_text(encoding="utf-8") == _skill_document("after update")
    for field in ("discovered_via", "marketplace_plugin_name", "host", "repo_url", "virtual_path"):
        assert after.get(field) == before[field], field

    # Unregister the catalog so the offline lock lookup is the only alias source.
    runner.run_sequence(
        (
            ("marketplace", "remove", _MARKETPLACE, "--yes"),
            ("uninstall", _ALIAS, *scope_args),
        ),
        expected_returncodes=(0, 0),
        scenario_id="marketplace-alias-uninstall-offline",
        cwd=consumer.root,
        env=environment,
    )
    assert not deployed_skill.exists()
    assert unrelated_skill.read_text(encoding="utf-8") == "User-owned content\n"
    assert is_empty_lock(lock_path)
    assert not load_yaml(workspace / "apm.yml").get("dependencies", {}).get("apm")


_PROVENANCE = ("discovered_via", "marketplace_plugin_name", "source_url", "source_digest")
_TAMPERED = {
    "discovered_via": "other-marketplace",
    "marketplace_plugin_name": "other-plugin",
    "source_url": "https://gitlab.example.invalid/evil/agent-catalog",
    "source_digest": "sha256:" + "0" * 64,
}


def _output(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _provenance_world(tmp_path: Path, apm_binary_path: Path, dependencies=()):
    """One marketplace catalog serving one plugin, and a consumer project."""
    isolated = IsolatedApmEnvironment.create(
        tmp_path.resolve() / "isolated", base_env=dict(os.environ)
    )
    environment = isolated.subprocess_env()
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=environment)
    repository = repositories.create("agent-catalog")
    packages = LocalPackageFactory(repository.worktree / "plugins")
    package = packages.create(_PLUGIN, targets=("codex",))
    packages.add_skill(package, _PLUGIN, _skill_document("provenance"))
    (repository.worktree / ".claude-plugin").mkdir()
    (repository.worktree / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps(
            {
                "name": _MARKETPLACE,
                "owner": {"name": "APM Test"},
                "plugins": [
                    {
                        "name": _PLUGIN,
                        "source": {
                            "source": "git-subdir",
                            "url": _REMOTE,
                            "path": _SUBDIR,
                            "ref": "main",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    repositories.commit(repository, message="publish plugin")
    repositories.install_url_rewrite(repository, _REMOTE)
    (isolated.home / ".gitconfig").write_bytes(Path(environment["GIT_CONFIG_GLOBAL"]).read_bytes())
    environment = repositories.url_rewrite_subprocess_env(repository, _REMOTE)
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer", targets=("codex",), dependencies=dependencies
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    lock_path = consumer.root / "apm.lock.yaml"
    runner.run_sequence(
        (("marketplace", "add", _REMOTE, "--name", _MARKETPLACE, "--ref", "main"),),
        expected_returncodes=(0,),
        scenario_id="4228-marketplace",
        cwd=consumer.root,
        env=environment,
    )
    return consumer, runner, environment, lock_path


_REFUSE_ONLY = {
    # A current-format lock with all origin evidence cleared (S-lead rule 3).
    ("origin", "clear"),
    # An older generator stamp on a lock whose rows carry origin evidence (rule 1).
    ("apm_version", "downgrade"),
    # A row that claims a local catalog while the alias is registered remote.
    ("source_url", "claim-local"),
}


@pytest.mark.parametrize(
    ("field", "edit"),
    [
        *((field, edit) for field in _PROVENANCE for edit in ("tamper", "clear")),
        *sorted(_REFUSE_ONLY),
    ],
)
def test_update_restores_or_refuses_altered_marketplace_provenance(
    tmp_path: Path, apm_binary_path: Path, field: str, edit: str
) -> None:
    """#4228: update never keeps altered provenance; it restores it or fails closed."""
    consumer, runner, environment, lock_path = _provenance_world(tmp_path, apm_binary_path)
    runner.run_sequence(
        (("install", _ALIAS, "--target", "codex", "--no-policy", "--parallel-downloads", "0"),),
        expected_returncodes=(0,),
        scenario_id="4228-install",
        cwd=consumer.root,
        env=environment,
    )
    before = _locked_dependency(lock_path)
    assert all(before.get(name) for name in _PROVENANCE), before

    lock = load_yaml(lock_path)
    if edit == "downgrade":
        lock["apm_version"] = "0.36.0"
    elif field == "origin":
        del lock["dependencies"][0]["source_url"]
        del lock["dependencies"][0]["source_digest"]
    elif edit == "claim-local":
        lock["dependencies"][0]["source_url"] = "./agent-catalog"
    elif edit == "tamper":
        lock["dependencies"][0][field] = _TAMPERED[field]
    else:
        del lock["dependencies"][0][field]
    dump_yaml(lock, lock_path)
    altered = lock_path.read_bytes()

    def run(*args: str):
        return runner.run(args, scenario_id=f"4228-{args[0]}", cwd=consumer.root, env=environment)

    update = run("update", "--yes", "--target", "codex", "--parallel-downloads", "0")

    if (field, edit) in _REFUSE_ONLY:
        assert update.returncode == 1, _output(update)
        assert "[x]" in _output(update) and "apm install" in _output(update), _output(update)
        assert lock_path.read_bytes() == altered
    elif update.returncode == 0:
        after = _locked_dependency(lock_path)
        assert {name: after.get(name) for name in _PROVENANCE} == {
            name: before[name] for name in _PROVENANCE
        }, _output(update)
    else:
        assert "[x]" in _output(update), _output(update)
        assert lock_path.read_bytes() == altered
    if (field, edit) == ("source_url", "tamper"):
        # A tampered origin is advised as a lock to restore, not a source to re-register.
        assert "restore it from version control" in _output(update), _output(update)
    # Paired probe: install --frozen and audit --ci agree on the resulting state.
    frozen = run("install", "--frozen", "--target", "codex", "--parallel-downloads", "0")
    audit = run("audit", "--ci", "--no-policy")
    assert (frozen.returncode == 0) == (audit.returncode == 0), (
        _output(frozen) + " || " + _output(audit)
    )


def test_update_refuses_a_marketplace_declaration_whose_lock_row_lost_provenance(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4228: apm.yml declares marketplace form, so a stripped lock row is refused."""
    consumer, runner, environment, lock_path = _provenance_world(
        tmp_path,
        apm_binary_path,
        dependencies=({"name": _PLUGIN, "marketplace": _MARKETPLACE},),
    )
    runner.run_sequence(
        (("install", "--target", "codex", "--no-policy", "--parallel-downloads", "0"),),
        expected_returncodes=(0,),
        scenario_id="4228-object-install",
        cwd=consumer.root,
        env=environment,
    )
    lock = load_yaml(lock_path)
    for name in _PROVENANCE:
        lock["dependencies"][0].pop(name, None)
    dump_yaml(lock, lock_path)
    altered = lock_path.read_bytes()

    def run(*args: str):
        return runner.run(args, scenario_id=f"4228-{args[0]}", cwd=consumer.root, env=environment)

    update = run("update", "--yes", "--target", "codex", "--parallel-downloads", "0")

    assert update.returncode == 1, _output(update)
    assert "[x]" in _output(update) and f"{_PLUGIN}@{_MARKETPLACE}" in _output(update)
    assert lock_path.read_bytes() == altered
    frozen = run("install", "--frozen", "--target", "codex", "--parallel-downloads", "0")
    audit = run("audit", "--ci", "--no-policy")
    assert (frozen.returncode == 0) == (audit.returncode == 0), (
        _output(frozen) + " || " + _output(audit)
    )


def test_update_restores_a_row_to_its_declared_alias_and_frozen_and_audit_agree(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4228: a row naming another alias but the declared origin is restored (I3 after)."""
    consumer, runner, environment, lock_path = _provenance_world(
        tmp_path,
        apm_binary_path,
        dependencies=({"name": _PLUGIN, "marketplace": _MARKETPLACE},),
    )

    def run(*args: str):
        return runner.run(args, scenario_id=f"4228-{args[0]}", cwd=consumer.root, env=environment)

    install = run("install", "--target", "codex", "--no-policy", "--parallel-downloads", "0")
    assert install.returncode == 0, _output(install)
    before = _locked_dependency(lock_path)
    lock = load_yaml(lock_path)
    lock["dependencies"][0]["discovered_via"] = "origin-elsewhere"
    dump_yaml(lock, lock_path)

    update = run("update", "--yes", "--target", "codex", "--parallel-downloads", "0")

    assert update.returncode == 0, _output(update)
    assert "Restored marketplace provenance" in _output(update), _output(update)
    after = _locked_dependency(lock_path)
    assert {name: after.get(name) for name in _PROVENANCE} == {
        name: before[name] for name in _PROVENANCE
    }, _output(update)
    restored = lock_path.read_bytes()
    # I3 on the restored lock: --frozen and audit --ci both pass and change no byte.
    frozen = run("install", "--frozen", "--target", "codex", "--parallel-downloads", "0")
    assert frozen.returncode == 0, _output(frozen)
    audit = run("audit", "--ci", "--no-policy")
    assert audit.returncode == 0, _output(audit)
    assert lock_path.read_bytes() == restored


def _git(cwd: Path, environment, *args: str) -> None:
    subprocess.run(
        ("git", "-c", "user.name=APM Test", "-c", "user.email=apm@example.invalid", *args),
        cwd=cwd,
        env=environment,
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("global_scope", [False, True], ids=["project", "global"])
def test_origin_conflict_remedy_converges_at_the_refused_scope(
    tmp_path: Path, apm_binary_path: Path, global_scope: bool
) -> None:
    """#4554: the printed remedy for a changed locked origin runs and converges.

    A project lock is restored from version control. A user lock is rarely
    versioned, so its remedy re-records the plugin through ~/.apm/apm.yml and
    never edits the lock.
    """
    consumer, runner, environment, _ = _provenance_world(tmp_path, apm_binary_path)
    scope = ("--global",) if global_scope else ()
    workspace = Path(environment["APM_HOME"]) if global_scope else consumer.root
    lock_path = workspace / "apm.lock.yaml"
    manifest_path = workspace / "apm.yml"
    lock_name = "~/.apm/apm.lock.yaml" if global_scope else "apm.lock.yaml"
    install = (
        *("install", _ALIAS, *scope),
        *("--target", "codex", "--no-policy", "--parallel-downloads", "0"),
    )

    def run(*args: str):
        return runner.run(args, scenario_id=f"4554-{args[0]}", cwd=consumer.root, env=environment)

    assert run(*install).returncode == 0
    if not global_scope:
        _git(consumer.root, environment, "init", "-q")
        _git(consumer.root, environment, "add", "-A")
        _git(consumer.root, environment, "commit", "-q", "-m", "install")
    origin = _locked_dependency(lock_path)["source_url"]
    lock = load_yaml(lock_path)
    lock["dependencies"][0]["source_url"] = _TAMPERED["source_url"]
    dump_yaml(lock, lock_path)
    altered = lock_path.read_bytes()

    refused = run(*install)

    assert refused.returncode == 1, _output(refused)
    assert lock_path.read_bytes() == altered
    refusal = " ".join(refused.stderr.split())
    head = (
        f"marketplace '{_MARKETPLACE}' now points at {origin}, but {lock_name} recorded "
        f"'{_PLUGIN}' from {_TAMPERED['source_url']}. Nothing was changed."
    )
    assert head in refusal, _output(refused)
    if global_scope:
        (entry,) = load_yaml(manifest_path)["dependencies"]["apm"]
        assert (
            f"If {lock_name} changed by mistake, or to switch marketplaces on purpose, "
            f"remove the entry 'git: {_REMOTE}, path: {_SUBDIR}, ref: main' from "
            "~/.apm/apm.yml, then run 'apm install -g' to drop the "
            "plugin locked from the old marketplace, then add it back and run "
            "'apm install -g' again."
        ) in refusal, _output(refused)
        assert "version control" not in refusal, _output(refused)
        manifest = load_yaml(manifest_path)
        manifest["dependencies"]["apm"] = []
        dump_yaml(manifest, manifest_path)
        assert run("install", "-g").returncode == 0
        manifest["dependencies"]["apm"] = [entry]
        dump_yaml(manifest, manifest_path)
        assert run("install", "-g").returncode == 0
    else:
        assert (
            f"If {lock_name} was not changed on purpose, restore it from version control."
        ) in refusal, _output(refused)
        _git(consumer.root, environment, "checkout", "--", "apm.lock.yaml")

    # The switch path re-records a plain Git row; the next alias install adds the origin.
    assert _locked_dependency(lock_path).get("source_url") in (None, origin)
    converged = run(*install)
    assert converged.returncode == 0, _output(converged)
    assert _locked_dependency(lock_path)["source_url"] == origin
