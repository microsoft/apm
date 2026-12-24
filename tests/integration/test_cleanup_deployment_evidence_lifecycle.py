"""Installed-CLI contract: cleanup deletes only with deployment evidence (#3701).

A lockfile row whose hash matches a file proves the content, not that APM
deployed it. On a committed-output clone (fresh HOME and APM_HOME, so no
local deployment receipts) every lockfile-driven deletion -- install,
update, uninstall and prune -- needs byte equality with what the locked
package version renders. On the deploying machine the local receipts
prove it. Without evidence the file is kept and named, and uninstall stops
keeping the declaration.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.file_ops import robust_rmtree
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepository, LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.e2e,
]

_URL = "https://github.com/test/prims.git"
_DEP = "test/prims"
_INSTRUCTION = ".github/instructions/style.instructions.md"
_PROMPT = ".github/prompts/hello.prompt.md"
_AGENT = ".github/agents/helper.agent.md"
_HOOK = ".github/hooks/prims-guard.json"
_DROPPED = ".github/instructions/dropped.instructions.md"
_EDITED = ".github/instructions/edited.instructions.md"
_FORGED = ".github/instructions/user.instructions.md"
_DEPLOYED = (_INSTRUCTION, _PROMPT, _AGENT, _HOOK)
_NO_EVIDENCE = "no local deployment receipt or render of the locked package version"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("ascii"))


def _git(cwd: Path, env: dict[str, str], *args: str) -> str:
    return subprocess.run(
        ("git", *args),
        cwd=cwd,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        timeout=60,
    ).stdout


def _package_v1(root: Path) -> None:
    root.mkdir(parents=True)
    dump_yaml({"name": "prims", "version": "0.1.0"}, root / "apm.yml")
    _write(root / ".apm/instructions/style.instructions.md", "---\napplyTo: '**'\n---\n# Style\n")
    _write(root / ".apm/instructions/dropped.instructions.md", "---\napplyTo: '**'\n---\n# Gone\n")
    _write(root / ".apm/instructions/edited.instructions.md", "---\napplyTo: '**'\n---\n# Edit\n")
    _write(root / ".apm/prompts/hello.prompt.md", "---\ndescription: Hello\n---\nHello.\n")
    _write(root / ".apm/agents/helper.agent.md", "---\ndescription: Helper\n---\nHelp.\n")
    hook = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/g.sh"}]}
            ]
        }
    }
    _write(root / ".apm/hooks/guard.json", json.dumps(hook, indent=2) + "\n")
    _write(root / ".apm/hooks/scripts/g.sh", "#!/bin/sh\necho guard\n")


@dataclass
class _World:
    isolated: IsolatedApmEnvironment
    env: dict[str, str]
    runner: ApmLifecycleRunner
    repositories: LocalGitRepositoryFactory
    package: LocalGitRepository
    project: Path

    def apm(self, cwd: Path, *args: str, expect: int = 0) -> str:
        result = self.runner.run(args, cwd=cwd, env=self.env)
        output = result.stdout + result.stderr
        assert result.returncode == expect, f"apm {' '.join(args)}\n{output}"
        return " ".join(output.split())

    @property
    def receipts(self) -> Path:
        return self.isolated.home / ".apm" / "deployment-receipts"

    def evict_machine_state(self) -> None:
        """Emulate a fresh machine: no receipts and no download cache."""
        if self.receipts.exists():
            robust_rmtree(self.receipts)
        if self.isolated.cache_root.exists():
            robust_rmtree(self.isolated.cache_root)
        self.isolated.cache_root.mkdir(parents=True)
        assert not self.receipts.exists()

    def make_source_unreachable(self) -> None:
        shutil.move(str(self.package.origin), str(self.package.origin) + ".gone")
        if self.isolated.cache_root.exists():
            robust_rmtree(self.isolated.cache_root)
        self.isolated.cache_root.mkdir(parents=True)

    def restore_source(self) -> None:
        shutil.move(str(self.package.origin) + ".gone", str(self.package.origin))

    def clone(self) -> Path:
        clone = self.isolated.work_root / "fresh-clone"
        _git(
            self.isolated.work_root,
            self.env,
            "clone",
            "--quiet",
            "-c",
            "core.autocrlf=false",
            str(self.project),
            str(clone),
        )
        self.evict_machine_state()
        return clone


def _world(
    tmp_path: Path,
    apm_binary_path: Path,
    *,
    dependency: str = f"{_DEP}#v0.1.0",
    targets: tuple[str, ...] = ("copilot",),
):
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    source = isolated.package_root / "prims"
    _package_v1(source)
    package = repositories.create("prims", source_tree=source)
    first = repositories.commit(package, message="release v0.1.0")
    repositories.tag(package, "v0.1.0", first)
    env = repositories.url_rewrite_subprocess_env_many(((package, _URL),))
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": list(targets),
            "dependencies": {"apm": [dependency], "mcp": []},
        },
        project / "apm.yml",
    )
    _write(project / ".gitignore", "apm_modules/\n")
    world = _World(
        isolated,
        env,
        ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180),
        repositories,
        package,
        project,
    )
    world.apm(project, "install", "--no-policy")
    for relative in (*_DEPLOYED, _DROPPED, _EDITED):
        assert (project / relative).is_file(), relative
    for args in (
        ("init", "--initial-branch=main"),
        ("config", "user.email", "test@example.com"),
        ("config", "user.name", "APM Test"),
        ("config", "core.autocrlf", "false"),
        ("add", "--all"),
        ("commit", "-m", "commit installed output"),
    ):
        _git(project, env, *args)
    return world


def _forge_row(root: Path, relative: str = _FORGED) -> bytes:
    """Claim a committed user file in the lock with the hash of its own bytes."""
    user = root / relative
    _write(user, "---\napplyTo: '**'\n---\n# My own notes\n")
    lock_path = root / "apm.lock.yaml"
    lock = LockFile.read(lock_path)
    assert lock is not None
    (dependency,) = lock.dependencies.values()
    dependency.deployed_files.append(relative)
    dependency.deployed_file_hashes[relative] = compute_file_hash(user)
    DeploymentLedgerCodec.refresh_from_legacy(lock)
    lock.write(lock_path)
    return user.read_bytes()


def _drop_dependency(root: Path) -> None:
    manifest = load_yaml(root / "apm.yml")
    manifest["dependencies"]["apm"] = []
    dump_yaml(manifest, root / "apm.yml")


def test_update_on_receipt_less_clone_removes_only_locked_render_bytes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path, dependency=f"{_DEP}#>=0.1.0")
    for relative in ("dropped", "edited"):
        (world.package.worktree / f".apm/instructions/{relative}.instructions.md").unlink()
    manifest = load_yaml(world.package.worktree / "apm.yml")
    dump_yaml({**manifest, "version": "0.2.0"}, world.package.worktree / "apm.yml")
    second = world.repositories.commit(world.package, message="release v0.2.0")
    world.repositories.tag(world.package, "v0.2.0", second)
    clone = world.clone()
    user_bytes = _forge_row(clone)
    _write(clone / _EDITED, "---\napplyTo: '**'\n---\n# Locally edited\n")

    output = world.apm(clone, "update", "--yes")

    assert not (clone / _DROPPED).exists()
    assert (clone / _EDITED).read_bytes() == b"---\napplyTo: '**'\n---\n# Locally edited\n"
    assert (clone / _FORGED).read_bytes() == user_bytes
    # The locked render ran without the forged claim: it leaves the lock (#5865).
    assert (
        output.count(
            f"Dropped lock claim for {_FORGED}: APM did not write it; the file is kept. Delete it if you no longer need it."
        )
        == 1
    ), output
    assert f"Kept {_FORGED}:" not in output, output
    assert output.count(f"Kept {_EDITED}: edited since APM deployed it.") == 1, output


def test_install_orphan_cleanup_on_receipt_less_clone(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    clone = world.clone()
    user_bytes = _forge_row(clone)
    _drop_dependency(clone)

    output = world.apm(clone, "install", "--no-policy")

    for relative in _DEPLOYED:
        assert not (clone / relative).exists(), relative
    assert (clone / _FORGED).read_bytes() == user_bytes
    # The locked render ran without the forged claim: it leaves the lock (#5865).
    assert (
        output.count(
            f"Dropped lock claim for {_FORGED}: APM did not write it; the file is kept. Delete it if you no longer need it."
        )
        == 1
    ), output


@pytest.mark.parametrize("source", ["modules-present", "source-only", "unavailable"])
def test_pre_receipt_uninstall(tmp_path: Path, apm_binary_path: Path, source: str) -> None:
    """An upgrade from a CLI without receipts uninstalls through the locked render."""
    world = _world(tmp_path, apm_binary_path)
    clone = world.clone()
    if source == "modules-present":
        world.apm(clone, "install", "--no-policy")
        assert (clone / "apm_modules").is_dir()
        world.evict_machine_state()
    if source != "source-only":
        world.make_source_unreachable()

    if source == "unavailable":
        before = _snapshot(clone)
        output = world.apm(clone, "uninstall", _DEP, expect=1)
        assert "Uninstall refused" in output, output
        for relative in _DEPLOYED:
            assert f"{relative}: {_NO_EVIDENCE}" in output, output
        assert _snapshot(clone) == before
        return

    world.apm(clone, "uninstall", _DEP)
    for relative in (*_DEPLOYED, _DROPPED, _EDITED):
        assert not (clone / relative).exists(), relative


def _snapshot(root: Path) -> dict[str, bytes]:
    """Every file under *root* except git metadata, with its bytes."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


def test_uninstall_refusal_changes_nothing_and_its_remedy_runs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Without deletion evidence uninstall exits 1 and changes nothing (#3701).

    The refusal names every file and why, and prints runnable remedies. The
    remedy is executed as printed: move the edited file aside, install once
    with access to the source, then uninstall; the user's edit survives.
    """
    world = _world(tmp_path, apm_binary_path)
    clone = world.clone()
    world.apm(clone, "install", "--no-policy")
    assert world.receipts.is_dir()
    user_bytes = b"---\napplyTo: '**'\n---\n# Mine now.\n"
    (clone / _INSTRUCTION).write_bytes(user_bytes)
    world.evict_machine_state()
    world.make_source_unreachable()
    robust_rmtree(clone / "apm_modules")
    before = _snapshot(clone)

    refused = world.apm(clone, "uninstall", _DEP, expect=1)
    assert _snapshot(clone) == before, "a refused uninstall must change nothing"
    assert "Uninstall refused" in refused, refused
    for relative in _DEPLOYED:
        assert f"{relative}: {_NO_EVIDENCE}" in refused, refused
    flat = " ".join(refused.split())
    assert (
        "Move aside any listed file that holds your edits, then run 'apm install' to "
        "re-establish deployment evidence (once, with access to the package source), "
        "then rerun 'apm uninstall'."
    ) in flat, refused
    assert (
        "If the source is unreachable, move each listed file aside or delete it, then run "
        "'apm uninstall' to finish the uninstall."
    ) in flat, refused

    # Remedy (a), executed as printed: move the edited file aside, install once
    # with the source reachable, then uninstall.
    aside = world.isolated.work_root / "mine.instructions.md"
    shutil.move(str(clone / _INSTRUCTION), aside)
    world.restore_source()
    world.apm(clone, "install", "--no-policy")
    world.apm(clone, "uninstall", _DEP)
    assert aside.read_bytes() == user_bytes
    for relative in _DEPLOYED:
        assert not (clone / relative).exists(), relative
    assert _DEP not in json.dumps(load_yaml(clone / "apm.yml"))


def test_prune_on_receipt_less_clone_renders_before_removing_sources(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    clone = world.clone()
    world.apm(clone, "install", "--no-policy")
    world.evict_machine_state()
    world.make_source_unreachable()
    user_bytes = _forge_row(clone)
    _drop_dependency(clone)

    output = world.apm(clone, "prune")

    for relative in _DEPLOYED:
        assert not (clone / relative).exists(), relative
    assert (clone / _FORGED).read_bytes() == user_bytes
    assert f"Kept {_FORGED}: {_NO_EVIDENCE}" in output, output


def test_deploying_machine_uninstall_uses_receipts(tmp_path: Path, apm_binary_path: Path) -> None:
    """No render is possible, yet every primitive goes: the receipts prove it."""
    world = _world(tmp_path, apm_binary_path)
    assert world.receipts.is_dir()
    world.make_source_unreachable()

    world.apm(world.project, "uninstall", _DEP)

    for relative in (*_DEPLOYED, _DROPPED, _EDITED):
        assert not (world.project / relative).exists(), relative


@pytest.mark.parametrize(
    "provenance", ["receipt", "receipt-less", "receipt-less-unrenderable", "edited"]
)
def test_cowork_row_removed_only_with_valid_provenance(
    tmp_path: Path, apm_binary_path: Path, provenance: str
) -> None:
    """cowork:// rows carry hashes now and lose their cleanup exemption."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    onedrive = isolated.root / "onedrive"
    onedrive.mkdir()
    base_env = {**isolated.subprocess_env(), "APM_COPILOT_COWORK_SKILLS_DIR": str(onedrive)}
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=base_env)
    source = isolated.package_root / "cowork-kit"
    source.mkdir(parents=True)
    dump_yaml({"name": "cowork-kit", "version": "0.1.0"}, source / "apm.yml")
    _write(source / ".apm/skills/demo/SKILL.md", "---\nname: demo\ndescription: Demo\n---\nDemo.\n")
    package = repositories.create("cowork-kit", source_tree=source)
    repositories.tag(package, "v0.1.0", repositories.commit(package, message="v0.1.0"))
    env = repositories.url_rewrite_subprocess_env_many(
        ((package, "https://github.com/test/cowork-kit.git"),)
    )
    world = _World(
        isolated,
        env,
        ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180),
        repositories,
        package,
        isolated.work_root,
    )
    cwd = isolated.work_root
    world.apm(cwd, "experimental", "enable", "copilot-cowork")
    # Declared, not positional: positional github.com packages are validated
    # through the REST API, which the local git rewrite does not serve.
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "dependencies": {"apm": ["test/cowork-kit#v0.1.0"]},
        },
        isolated.home / ".apm" / "apm.yml",
    )
    world.apm(cwd, "install", "-g", "--target", "copilot-cowork", "--no-policy")
    skill = onedrive / "demo" / "SKILL.md"
    assert skill.is_file()
    lock = LockFile.read(isolated.home / ".apm" / "apm.lock.yaml")
    assert lock is not None
    (dependency,) = lock.dependencies.values()
    assert dependency.deployed_file_hashes["cowork://skills/demo/SKILL.md"] == (
        compute_file_hash(skill)
    )
    if provenance.startswith("receipt-less"):
        world.evict_machine_state()
    if provenance == "receipt-less-unrenderable":
        # No source, no cache and no installed copy: nothing can render the
        # locked version, so nothing proves the row.
        world.make_source_unreachable()
        installed = isolated.home / ".apm" / "apm_modules" / "test" / "cowork-kit"
        assert installed.is_dir(), installed
        robust_rmtree(installed)
    if provenance == "edited":
        skill.write_bytes(b"---\nname: demo\ndescription: Demo\n---\nMine now.\n")
    before = skill.read_bytes()

    proven = provenance in ("receipt", "receipt-less")
    output = world.apm(cwd, "uninstall", "-g", "test/cowork-kit", expect=0 if proven else 1)

    if proven:
        # Without a receipt, the replay of the recorded copilot-cowork target
        # renders the locked bytes: the same evidence project scope accepts
        # (#7709).
        assert not skill.exists()
        assert _NO_EVIDENCE not in output, output
        return
    # An edited file, or a row no receipt or render can prove: uninstall
    # refuses and changes nothing, naming the file.
    assert skill.read_bytes() == before
    expected = "edited since APM deployed it" if provenance == "edited" else _NO_EVIDENCE
    assert "cowork://skills/demo/SKILL.md" in output and expected in output, output


def _local_world(tmp_path: Path, apm_binary_path: Path, targets: list[str], apply_to: str = "**"):
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    project = isolated.work_root / "consumer"
    source = project / "pkgs" / "a"
    source.mkdir(parents=True)
    dump_yaml({"name": "a", "version": "1.0.0"}, source / "apm.yml")
    _write(
        source / ".apm/instructions/one.instructions.md", f"---\napplyTo: '{apply_to}'\n---\n# v1\n"
    )
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": targets,
            "dependencies": {"apm": ["./pkgs/a"]},
        },
        project / "apm.yml",
    )
    world = _World(
        isolated,
        isolated.subprocess_env(),
        ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180),
        LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env()),
        None,  # type: ignore[arg-type]
        project,
    )
    world.apm(project, "install", "--no-policy")
    return world, source


def test_adopted_after_pull_then_uninstall_uses_the_locked_render(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A stale receipt does not block render evidence: receipt OR render (#3701)."""
    world, source = _local_world(tmp_path, apm_binary_path, ["copilot"])
    deployed = world.project / ".github/instructions/one.instructions.md"
    v2 = "---\napplyTo: '**'\n---\n# v2\n"
    # A pull brings both the new source and its committed output; install adopts.
    _write(source / ".apm/instructions/one.instructions.md", v2)
    _write(deployed, v2)
    world.apm(world.project, "install", "--no-policy")

    world.apm(world.project, "uninstall", "./pkgs/a")

    assert not deployed.exists()


def test_dropped_target_is_proven_by_the_render_of_recorded_targets(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The locked render covers targets the lock recorded, not only current ones."""
    # A file-type glob: Claude loads always-on instructions from AGENTS.md (#3939).
    world, _source = _local_world(tmp_path, apm_binary_path, ["copilot", "claude"], "**/*.py")
    claude_rule = world.project / ".claude/rules/one.md"
    assert claude_rule.is_file()
    world.evict_machine_state()
    manifest = load_yaml(world.project / "apm.yml")
    dump_yaml({**manifest, "targets": ["copilot"]}, world.project / "apm.yml")

    output = world.apm(world.project, "install", "--no-policy")

    assert not claude_rule.exists(), output
    assert _NO_EVIDENCE not in output, output


@pytest.mark.parametrize("missing", ["other-package", "removed-package"])
def test_render_evidence_is_per_package(
    tmp_path: Path, apm_binary_path: Path, missing: str
) -> None:
    """One unmaterializable package drops render evidence only for itself."""
    world, _source = _local_world(tmp_path, apm_binary_path, ["copilot"])
    other = world.project / "pkgs" / "b"
    other.mkdir(parents=True)
    dump_yaml({"name": "b", "version": "1.0.0"}, other / "apm.yml")
    _write(other / ".apm/instructions/two.instructions.md", "---\napplyTo: '**'\n---\n# b\n")
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"].append("./pkgs/b")
    dump_yaml(manifest, world.project / "apm.yml")
    world.apm(world.project, "install", "--no-policy")
    world.evict_machine_state()
    deployed = world.project / ".github/instructions/one.instructions.md"
    gone = other if missing == "other-package" else world.project / "pkgs" / "a"
    shutil.move(str(gone), str(world.isolated.work_root / "moved-away"))
    if missing == "removed-package":
        robust_rmtree(world.project / "apm_modules" / "_local" / "a")

    if missing == "other-package":
        world.apm(world.project, "uninstall", "./pkgs/a")
        assert not deployed.exists()
        return
    output = world.apm(world.project, "uninstall", "./pkgs/a", expect=1)
    assert deployed.is_file()
    # The render failure is flushed before uninstall stops.
    assert "Could not render the locked version of" in output, output


def test_root_apm_edited_stale_file_is_named_once(tmp_path: Path, apm_binary_path: Path) -> None:
    """R143: a local .apm/ file whose source is gone but that the user edited is kept,
    named exactly once, with a non-destructive next step first (no second logger line)."""
    environment = IsolatedApmEnvironment.create(
        tmp_path / "lifecycle", base_env=dict(os.environ)
    ).subprocess_env()
    project = tmp_path / "project"
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".claude" / "rules").mkdir(parents=True)
    (project / "apm.yml").write_text("name: local-only\nversion: 1.0.0\n", encoding="utf-8")
    source = project / ".apm" / "instructions" / "local-rules.instructions.md"
    source.write_text("---\napplyTo: '**/*.md'\n---\n# Local Rules\n", encoding="utf-8")

    def install() -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(apm_binary_path), "install"],
            cwd=project,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
        )

    first = install()
    assert first.returncode == 0, first.stdout + first.stderr
    deployed = project / ".claude" / "rules" / "local-rules.md"
    deployed.write_text(deployed.read_text(encoding="utf-8") + "\nmine\n", encoding="utf-8")
    edited = deployed.read_bytes()
    source.unlink()

    result = install()

    combined = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, combined
    assert deployed.read_bytes() == edited
    assert combined.count(".claude/rules/local-rules.md") == 1, combined
    assert (
        "Kept .claude/rules/local-rules.md: edited since APM deployed it. "
        "Move it aside or restore it, or delete it if you no longer need it."
    ) in combined, combined


# #5865: a carried-forward lock claim the evidence disproves is dropped, never
# the file. Disproved: this run did not deploy it, it is not a kept value, the
# receipts were read and none names it, and the locked render ran without it.
_CLAIM_DROPPED = f"Dropped lock claim for {_FORGED}: APM did not write it; the file is kept. Delete it if you no longer need it."
_UNMANAGED_POLICY = (
    "enforcement: warn\nunmanaged_files:\n  action: warn\n  directories: ['.github']\n"
)


def _lock_text(root: Path) -> str:
    return (root / "apm.lock.yaml").read_text(encoding="utf-8")


def _audit_unmanaged(world: _World, root: Path) -> str:
    policy = world.isolated.work_root / "unmanaged-policy.yml"
    policy.write_text(_UNMANAGED_POLICY, encoding="ascii")
    return world.apm(root, "audit", "--ci", "--no-drift", "--policy", str(policy))


def test_install_drops_a_disproved_claim_and_keeps_the_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A forged claim on a user file leaves the lock; audit and uninstall then agree."""
    world = _world(tmp_path, apm_binary_path)
    clone = world.clone()
    user_bytes = _forge_row(clone)
    assert _FORGED in _lock_text(clone), "premise: the lock claims the user file"

    output = world.apm(clone, "install", "--no-policy")

    assert _FORGED not in _lock_text(clone), output
    assert output.count(_CLAIM_DROPPED) == 1, output
    assert f"Kept {_FORGED}:" not in output, output
    assert (clone / _FORGED).read_bytes() == user_bytes
    for relative in _DEPLOYED:
        assert relative in _lock_text(clone), relative
    # The forged file is the one file no lock row claims any more.
    audit = _audit_unmanaged(world, clone)
    assert "1 unmanaged file(s) found (warn)" in audit, audit
    uninstall = world.apm(clone, "uninstall", _DEP)
    assert (clone / _FORGED).read_bytes() == user_bytes, uninstall
    for relative in _DEPLOYED:
        assert not (clone / relative).exists(), relative


def test_an_orphans_disproved_claim_is_dropped_with_its_row(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A package removed from apm.yml keeps no claim the evidence disproves."""
    world = _world(tmp_path, apm_binary_path)
    clone = world.clone()
    user_bytes = _forge_row(clone)
    _drop_dependency(clone)

    output = world.apm(clone, "install", "--no-policy")

    for relative in _DEPLOYED:
        assert not (clone / relative).exists(), relative
    assert _FORGED not in _lock_text(clone), output
    assert _DEP not in _lock_text(clone), output
    assert output.count(_CLAIM_DROPPED) == 1, output
    assert (clone / _FORGED).read_bytes() == user_bytes


def _release_v2(world: _World, *, orphan_history: bool = False) -> None:
    """Publish v0.2.0 without the dropped and edited instructions.

    *orphan_history* republishes v0.2.0 as a new root commit and deletes
    v0.1.0, so the locked v0.1.0 commit can no longer be rendered.
    """
    for relative in ("dropped", "edited"):
        (world.package.worktree / f".apm/instructions/{relative}.instructions.md").unlink()
    manifest = load_yaml(world.package.worktree / "apm.yml")
    dump_yaml({**manifest, "version": "0.2.0"}, world.package.worktree / "apm.yml")
    second = world.repositories.commit(world.package, message="release v0.2.0")
    world.repositories.tag(world.package, "v0.2.0", second)
    if not orphan_history:
        return
    origin = world.package.origin
    tree = _git(origin, world.env, "rev-parse", "v0.2.0^{tree}").strip()
    root = _git(origin, world.env, "commit-tree", tree, "-m", "release v0.2.0").strip()
    branch = _git(origin, world.env, "symbolic-ref", "--short", "HEAD").strip()
    _git(origin, world.env, "update-ref", f"refs/heads/{branch}", root)
    _git(origin, world.env, "tag", "-f", "v0.2.0", root)
    _git(origin, world.env, "tag", "-d", "v0.1.0")
    _git(origin, world.env, "reflog", "expire", "--expire=now", "--all")
    _git(origin, world.env, "gc", "--prune=now", "--quiet")


@pytest.mark.parametrize("locked_render", ["renders", "unavailable"])
def test_a_version_move_judges_the_claim_by_the_locked_render(
    tmp_path: Path, apm_binary_path: Path, locked_render: str
) -> None:
    """The locked (previous) version's render decides; without it the claim stays."""
    world = _world(tmp_path, apm_binary_path, dependency=f"{_DEP}#>=0.1.0")
    _release_v2(world, orphan_history=locked_render == "unavailable")
    clone = world.clone()
    user_bytes = _forge_row(clone)
    edited = b"---\napplyTo: '**'\n---\n# Locally edited\n"
    (clone / _EDITED).write_bytes(edited)

    output = world.apm(clone, "update", "--yes")

    # Without the locked render nothing proves the dropped file either: it stays.
    assert (clone / _DROPPED).exists() is (locked_render == "unavailable"), output
    assert (clone / _EDITED).read_bytes() == edited
    assert _EDITED in _lock_text(clone), output
    assert (clone / _FORGED).read_bytes() == user_bytes
    if locked_render == "renders":
        assert _FORGED not in _lock_text(clone), output
        assert output.count(_CLAIM_DROPPED) == 1, output
    else:
        assert _FORGED in _lock_text(clone), output
        assert _CLAIM_DROPPED not in output, output


@pytest.mark.parametrize("install", ["narrowed", "full"])
def test_only_a_rendered_target_disproves_its_claim(
    tmp_path: Path, apm_binary_path: Path, install: str
) -> None:
    """A claim of a declared target the install does not render stays (req-lk-020 (b)).

    On a receipt-less clone, ``--target copilot`` renders no claude output, so it
    cannot disprove a claude claim; the full install renders claude and drops it.
    """
    world = _world(tmp_path, apm_binary_path, targets=("copilot", "claude"))
    clone = world.clone()
    forged = ".claude/rules/user.md"
    user_bytes = _forge_row(clone, forged)
    claude = [line for line in _lock_text(clone).splitlines() if ".claude/" in line]
    assert len(claude) > 1, "premise: the lock claims the claude target's files"
    narrowed = install == "narrowed"

    output = world.apm(
        clone, "install", *(("--target", "copilot") if narrowed else ()), "--no-policy"
    )

    assert (clone / forged).read_bytes() == user_bytes
    dropped = f"Dropped lock claim for {forged}: APM did not write it"
    if narrowed:
        lock = _lock_text(clone)
        for line in claude:
            assert line in lock, (line, output)
        assert "Dropped lock claim" not in output, output
    else:
        assert forged not in _lock_text(clone), output
        assert output.count(dropped) == 1, output


def test_an_orphans_claim_of_an_unrendered_target_stays(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Orphan cleanup on a target-narrowed install keeps another declared target's claim.

    The orphan's deletion evidence replays every recorded target, but only a
    claim the current install targets govern may leave the lock (req-lk-020 (b)).
    """
    world = _world(tmp_path, apm_binary_path, targets=("copilot", "claude"))
    clone = world.clone()
    forged = ".claude/rules/user.md"
    user_bytes = _forge_row(clone, forged)
    _drop_dependency(clone)

    output = world.apm(clone, "install", "--target", "copilot", "--no-policy")

    assert (clone / forged).read_bytes() == user_bytes
    assert forged in _lock_text(clone), output
    assert f"Dropped lock claim for {forged}" not in output, output
