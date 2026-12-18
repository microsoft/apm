"""`apm export-patch` emits git-apply-ready patches for really installed packages (#2162, #3649).

The contract (docs/reference/cli/export-patch.md): one ``git apply``-ready
patch per package, applied "from the package repository root, checked out at
the base" in the header, and the run never modifies the project tree,
``apm.lock.yaml``, ``apm.yml``, or ``apm_modules/``.

The shipped e2e test fabricates ``apm_modules`` by hand; these scenarios drive
the real install so the package source tree is whatever APM really caches. The Claude-format
plugin scenarios target ``cursor``, which deploys a plugin split: Claude and
Copilot load it intact from ``.agents/plugins`` at project scope (#3921).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.remediation import LOCAL_EDITS_EXPORT, RESTORE_EDITED, either_sentence
from apm_cli.integration.base_integrator import kept_edit_message
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    remote_url,
    skill_md,
    tree_bytes,
    write,
)
from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.e2e,
]


def _git_apply_check(
    world: MarketplacePackWorld, tmp: Path, name: str, commit: str, patch: Path
) -> None:
    """Apply *patch* from the package repository root at *commit*, as the header says."""
    clone = tmp / f"apply-{name}"
    world.git(tmp, "clone", "-q", remote_url(name), str(clone))
    world.git(clone, "checkout", "-q", commit)
    applied = world.git(clone, "apply", "--check", "-v", str(patch), check=False)
    assert applied.returncode == 0, (
        f"git apply from repo root failed for {name}:\n{applied.stdout}\n{applied.stderr}\n"
        f"patch:\n{patch.read_text()}"
    )


def _build_world(tmp_path: Path, binary: Path) -> tuple[MarketplacePackWorld, dict[str, str]]:
    world = MarketplacePackWorld.create(tmp_path, binary)
    sources = world.isolated.package_root

    mono = sources / "mono"
    write(mono / "packages" / "tool" / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: t\n")
    write(mono / "packages" / "tool" / "skills" / "tool-skill" / "SKILL.md", skill_md("tool-skill"))
    write(mono / "README.md", "monorepo\n")
    _, mono_commit = world.publish("mono", mono)

    plugin = sources / "rawplug"
    write(plugin / ".claude-plugin" / "plugin.json", '{"name": "rawplug", "version": "0.4.0"}\n')
    write(plugin / "skills" / "rx" / "SKILL.md", skill_md("rx", "body\n"))
    write(plugin / "agents" / "ra.md", "---\nname: ra\ndescription: agent\n---\n# ra\n")
    _, plugin_commit = world.publish("rawplug", plugin)

    return world, {"mono": mono_commit.sha, "rawplug": plugin_commit.sha}


def test_export_patch_subdirectory_package_applies_from_repo_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, commits = _build_world(tmp_path, apm_binary_path)
    project = world.consumer(
        "consumer-subdir",
        targets=("claude",),
        deps=({"git": remote_url("mono"), "path": "packages/tool", "ref": "main"},),
    )
    world.apm(project, "install", "--no-policy")
    deployed = project / ".claude" / "skills" / "tool-skill" / "SKILL.md"
    assert deployed.is_file()
    deployed.write_text(deployed.read_text() + "local improvement\n")

    before_project = ArtifactSnapshot.capture(project)
    before_home = world.home_snapshot()
    result = world.apm(project, "export-patch", "-o", str(tmp_path / "out"))
    assert_unchanged(before_project, ArtifactSnapshot.capture(project))
    assert_unchanged(before_home, world.home_snapshot())

    patches = sorted((tmp_path / "out").glob("*.patch"))
    assert len(patches) == 1, output(result)
    text = patches[0].read_text()
    assert f"base: commit {commits['mono']}" in text
    assert "+local improvement" in text
    _git_apply_check(world, tmp_path, "mono", commits["mono"], patches[0])


def test_export_patch_claude_plugin_package_exports_upstream_files(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A marketplace-style Claude plugin (no apm.yml) must export, not report ambiguity."""
    world, commits = _build_world(tmp_path, apm_binary_path)
    project = world.consumer(
        "consumer-plugin",
        targets=("cursor",),
        deps=({"git": remote_url("rawplug"), "ref": commits["rawplug"]},),
    )
    world.apm(project, "install", "--no-policy")
    skill = project / ".agents" / "skills" / "rx" / "SKILL.md"
    assert skill.is_file()
    skill.write_text(skill.read_text() + "plugin edit\n")

    before_project = tree_bytes(project)
    result = world.apm(project, "export-patch", "-o", str(tmp_path / "out"))
    assert tree_bytes(project) == before_project
    combined = output(result)
    assert "ambiguous source" not in combined, combined

    patches = sorted((tmp_path / "out").glob("*.patch"))
    assert len(patches) == 1, combined
    text = patches[0].read_text()
    assert "+++ b/skills/rx/SKILL.md" in text, text
    assert ".apm/" not in text.split("# base")[1], text
    _git_apply_check(world, tmp_path, "rawplug", commits["rawplug"], patches[0])

    # Closed loop: once upstream carries the edit, a re-run has nothing to export
    # for this file, and a second export run is byte-identical (deterministic).
    again = world.apm(project, "export-patch", "-o", str(tmp_path / "out2"))
    assert sorted(p.read_bytes() for p in (tmp_path / "out2").glob("*.patch")) == [
        patches[0].read_bytes()
    ], output(again)


def test_export_patch_two_packages_and_install_hint_then_overwrite(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Edits in 2 packages -> 2 patches; audit and install point at export-patch.

    Per primitive kind (RA-009): a plain install keeps every edit (#4360);
    each receipted edit (agent and skills) is kept and named with the true
    reason, exit 0 (RA-012), and audit points at ``apm export-patch``.
    """
    world, commits = _build_world(tmp_path, apm_binary_path)
    project = world.consumer(
        "consumer-two",
        targets=("cursor",),
        deps=(
            {"git": remote_url("mono"), "path": "packages/tool", "ref": "main"},
            {"git": remote_url("rawplug"), "ref": commits["rawplug"]},
        ),
    )
    world.apm(project, "install", "--no-policy")
    lock_before = (project / "apm.lock.yaml").read_bytes()
    skills = (".agents/skills/tool-skill/SKILL.md", ".agents/skills/rx/SKILL.md")
    agent = project / ".cursor" / "agents" / "ra.md"
    agent_before = agent.read_bytes()
    for rel in skills:
        target = project / rel
        target.write_text(target.read_text() + "two-package edit\n")
    agent.write_text(agent.read_text() + "agent edit\n")

    audit = world.apm(project, "audit", "--ci", "--no-policy", expect=1)
    audit_text = " ".join(output(audit).split())
    # Every edit is kept by the next install (#4360); all three export.
    assert "3 local edit(s) to managed files;" in audit_text
    assert "the next 'apm install' overwrites" not in audit_text
    assert LOCAL_EDITS_EXPORT.clause() in audit_text
    assert "apm export-patch" in audit_text
    restore = RESTORE_EDITED.bind(subject="the edited files")
    assert either_sentence(restore, LOCAL_EDITS_EXPORT) in audit_text

    world.apm(project, "export-patch", "-o", str(tmp_path / "out"))
    patches = sorted((tmp_path / "out").glob("*.patch"))
    assert len(patches) == 2, [p.name for p in patches]
    assert (project / "apm.lock.yaml").read_bytes() == lock_before

    # The receipts prove every edit; with nothing new upstream each is kept and
    # named with the true reason, and the install exits 0 (RA-012, skill parity).
    install = world.apm(project, "install", "--no-policy")
    install_text = " ".join(output(install).split())
    assert "overwrites" not in install_text
    assert (
        kept_edit_message(".cursor/agents/ra.md", user_scope=False, proven_edit=True)
        in install_text
    ), install_text
    assert (project / "apm.lock.yaml").read_bytes() == lock_before
    assert agent.read_bytes() != agent_before
    assert agent.read_text().endswith("agent edit\n")
    for rel in skills:
        assert (project / rel).read_text().endswith("two-package edit\n")


def test_export_patch_keeps_ambiguity_for_authored_apm_plugin_sources(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A plugin that declares an authored ``.apm/skills`` source is not a mirror.

    When that source shares bytes with an unrelated repository file, export
    must report ambiguity instead of patching the unrelated file.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    plugin = world.isolated.package_root / "authoredplug"
    body = skill_md("own", "authored\n")
    write(
        plugin / ".claude-plugin" / "plugin.json",
        '{"name": "authoredplug", "version": "1.0.0", "skills": ["./.apm/skills/own"]}\n',
    )
    write(plugin / ".apm" / "skills" / "own" / "SKILL.md", body)
    write(plugin / "docs" / "own-template.md", body)
    _, commit = world.publish("authoredplug", plugin)

    project = world.consumer(
        "consumer-authored",
        targets=("cursor",),
        deps=({"git": remote_url("authoredplug"), "ref": commit.sha},),
    )
    world.apm(project, "install", "--no-policy")
    deployed = project / ".agents" / "skills" / "own" / "SKILL.md"
    assert deployed.read_text() == body
    deployed.write_text(body + "consumer edit\n")

    before_project = tree_bytes(project)
    result = world.apm(project, "export-patch", "-o", str(tmp_path / "out"))
    assert tree_bytes(project) == before_project
    combined = output(result)
    assert "ambiguous source" in combined, combined
    assert ".apm/skills/own/SKILL.md" in combined, combined
    assert list((tmp_path / "out").glob("*.patch")) == []


@pytest.mark.parametrize("warm_cache", [False, True], ids=["cold", "warm"])
def test_retained_patch_preparation_refuses_deployment(
    tmp_path: Path, apm_binary_path: Path, warm_cache: bool
) -> None:
    from apm_cli.commands.export_patch import _unified_diff
    from apm_cli.models.dependency.selection import parse_dependency_entry

    world, commits = _build_world(tmp_path, apm_binary_path)
    dependency = {"git": remote_url("mono"), "path": "packages/tool", "ref": commits["mono"]}
    project = world.consumer("consumer-keep-prep", targets=("claude",), deps=(dependency,))
    deploy_root = project
    extra_args = []
    if not warm_cache:
        deploy_root = tmp_path / "redirected-deploy"
        deploy_root.mkdir()
        write(deploy_root / "apm.yml", "patches: ignored-deployment-manifest\n")
        extra_args = ["--root", str(deploy_root)]
    if warm_cache:
        world.apm(project, "install", "--no-policy")

    manifest = project / "apm.yml"
    key = parse_dependency_entry(dependency).get_unique_key()
    original = skill_md("tool-skill")
    artifact = _unified_diff(
        original, original + "retained content\n", "packages/tool/skills/tool-skill/SKILL.md"
    )
    write(project / "patches" / "tool.patch", artifact)
    with manifest.open("ab") as stream:
        stream.write(f"\npatches:\n  - package: {key}\n    path: patches/tool.patch\n".encode())
    manifest_before = manifest.read_bytes()
    lock = deploy_root / "apm.lock.yaml"
    lock_before = lock.read_bytes() if lock.exists() else None
    target = deploy_root / ".claude" / "skills" / "tool-skill" / "SKILL.md"
    target_before = target.read_bytes() if target.exists() else None

    result = world.apm(project, "install", "--no-policy", *extra_args, expect=1)
    assert "Retained patch installation is unavailable" in output(result), output(result)
    assert manifest.read_bytes() == manifest_before
    assert (lock.read_bytes() if lock.exists() else None) == lock_before
    assert (target.read_bytes() if target.exists() else None) == target_before
    cached = list((deploy_root / "apm_modules").rglob("SKILL.md"))
    assert bool(cached) is warm_cache
    assert all(path.read_bytes() == original.encode() for path in cached)


def _update_target_scope(world, root, target, tmp_path):
    import yaml

    cowork = db = None
    user_skill = target in {"copilot-cowork", "agent-skills", "agent-skills,hermes"}
    explicit_target = user_skill or target == "copilot-app"
    options = ["--target", target] if explicit_target else []
    if explicit_target:
        manifest = root / "apm.yml"
        data = yaml.safe_load(manifest.read_bytes())
        data.pop("targets")
        if user_skill:
            options += ["--global"]
            root = Path(world.env["APM_HOME"])
            if target == "copilot-cowork":
                cowork = tmp_path / "managed-skills"
                cowork.mkdir()
                world.env["APM_COPILOT_COWORK_SKILLS_DIR"] = str(cowork)
        else:
            from tests.integration.test_install_target_copilot_app_e2e import _seed_db

            db = _seed_db(tmp_path / "data.db")
            world.env["APM_COPILOT_APP_DB"] = str(db)
            world.git(root, "init", "-q")
        (root / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
        if target in {"copilot-cowork", "copilot-app"}:
            world.apm(root, "experimental", "enable", target)
    return root, options, user_skill, cowork, db


@pytest.mark.parametrize(
    ("target", "skill_root"),
    [
        pytest.param(name, None, id=name)
        for name, profile in KNOWN_TARGETS.items()
        if "instructions" in profile.primitives
    ]
    + [
        pytest.param("copilot", ".apm/skills", id="skill-copilot"),
        pytest.param("opencode", "skills", id="skill-opencode"),
        pytest.param("grok-bot", ".apm/skills", id="skill-grok-bot"),
        pytest.param("copilot-cowork", ".apm/skills", id="skill-cowork"),
        pytest.param("agent-skills", "skills", id="skill-user-agent"),
        pytest.param("agent-skills,hermes", "skills", id="skill-user-mixed"),
        pytest.param("copilot-app", None, id="app-workflow"),
    ],
)
def test_retained_patch_update_lifecycle(
    tmp_path: Path, apm_binary_path: Path, target: str, skill_root: str | None
) -> None:
    import yaml

    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.utils.content_hash import compute_file_hash

    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    tree = tmp_path / "package"
    relative = ".apm/instructions/update.instructions.md"
    before = b'---\napplyTo: "**"\n---\n# Rules\n\nOriginal\n'
    write(tree / "apm.yml", "name: rules\nversion: 1.0.0\n")
    if skill_root:
        skill = f"{skill_root}/review"
        write(tree / skill / "SKILL.md", "---\nname: review\ndescription: Review\n---\nReview\n")
        relative = f"{skill}/references/guide.md"
        before = b"Original guide\n"
    if target == "copilot-app":
        relative = ".apm/prompts/report.prompt.md"
        before = b"---\ninterval: manual\n---\nOriginal report.\n"
    write(tree / relative, before.decode())
    repository, first = world.publish("rules", tree)
    root = world.consumer(
        "patch-update", targets=(target,), deps=({"git": remote_url("rules"), "ref": "main"},)
    )
    root, options, user_skill, cowork, db = _update_target_scope(world, root, target, tmp_path)
    world.apm(root, "install", *options, "--no-policy")
    lock_path = get_lockfile_path(root)
    (original_row,) = LockFile.read(lock_path).dependencies.values()
    deployed_relative, *peer_outputs = (
        path
        for path in original_row.deployed_files
        if not skill_root or path.endswith("/references/guide.md")
    )
    assert len(peer_outputs) == int(target == "agent-skills,hermes")
    deployed = (
        cowork / deployed_relative.removeprefix("cowork://skills/")
        if target == "copilot-cowork"
        else (world.isolated.home if user_skill else root) / deployed_relative
    )

    def deployed_bytes():
        if target == "copilot-app":
            import sqlite3

            with sqlite3.connect(db) as connection:
                (prompt,) = connection.execute("SELECT prompt FROM workflows").fetchone()
            return prompt.encode()
        return deployed.read_bytes()

    def deployed_hash():
        if target == "copilot-app":
            from apm_cli.integration.copilot_app_db import workflow_receipt_hash

            return workflow_receipt_hash(db, deployed_relative)
        return compute_file_hash(deployed)

    original_deployed = deployed_bytes()
    after = original_deployed.replace(b"Original", b"Retained")
    assert after != original_deployed
    key = original_row.get_unique_key()
    if target == "copilot" and not skill_root:
        deployed.write_bytes(after)
        world.apm(root, "export-patch", "--keep")
    else:
        from apm_cli.commands.export_patch import _unified_diff

        # Register a source diff independently of the target-specific rendering.
        artifact = "patches/rules@main.patch"
        write(
            root / artifact,
            _unified_diff(
                before.decode(), before.decode().replace("Original", "Retained"), relative
            ),
        )
        manifest = root / "apm.yml"
        data = yaml.safe_load(manifest.read_bytes())
        data["patches"] = [{"package": key, "path": artifact}]
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    world.apm(root, "install", *options, "--no-policy")
    key, initial = next(iter(LockFile.read(lock_path).dependencies.items()))
    assert initial.resolved_commit == first.sha
    assert initial.patch is not None
    write(repository.worktree / "README.md", "compatible update\n")
    compatible = world.repos.commit(repository, message="compatible change")
    world.apm(root, "update", *options, "--yes")
    row = LockFile.read(lock_path).dependencies[key]
    assert row.resolved_commit == compatible.sha
    assert row.content_hash != initial.content_hash
    assert row.patch.hash == initial.patch.hash
    assert deployed_bytes() == after
    assert row.deployed_file_hashes[deployed_relative] == deployed_hash()
    world.apm(root, "audit", "--ci", "--no-policy")
    world.apm(root, "install", *options, "--frozen", "--no-policy")

    incompatible_bytes = before.replace(b"Original", b"Different upstream")
    write(repository.worktree / relative, incompatible_bytes.decode())
    incompatible = world.repos.commit(repository, message="incompatible change")
    committed = lock_path.read_bytes()
    refused = world.apm(root, "update", *options, "--yes", expect=1)
    assert "preimage does not match" in output(refused)
    assert lock_path.read_bytes() == committed
    assert deployed_bytes() == after

    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_bytes())
    data["patches"][0]["allow_unused"] = True
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    world.apm(root, "update", *options, "--yes")
    skipped = LockFile.read(lock_path).dependencies[key]
    assert skipped.resolved_commit == incompatible.sha
    assert skipped.content_hash != row.content_hash
    assert skipped.patch.skipped and skipped.patch.hash == initial.patch.hash
    assert deployed_bytes() == original_deployed.replace(b"Original", b"Different upstream")
    assert skipped.deployed_file_hashes[deployed_relative] == deployed_hash()
    for peer in peer_outputs:
        actual = world.isolated.home / peer
        assert actual.read_bytes() == deployed_bytes()
        assert skipped.deployed_file_hashes[peer] == compute_file_hash(actual)
    world.apm(root, "audit")
    world.apm(root, "audit", "--ci", "--no-policy")
    world.apm(root, "install", *options, "--frozen", "--no-policy")
    before_noop = lock_path.read_bytes()
    world.apm(root, "update", *options, "--yes")
    assert lock_path.read_bytes() == before_noop
    data["patches"].clear()
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    world.apm(root, "install", *options, "--no-policy")
    restored = LockFile.read(lock_path).dependencies[key]
    assert restored.patch is None
    assert restored.content_hash == skipped.content_hash
    assert restored.deployed_file_hashes[deployed_relative] == deployed_hash()
    world.apm(root, "audit", "--ci", "--no-policy")
    world.apm(root, "install", *options, "--frozen", "--no-policy")


def _executable_update_publisher(tree, kind):
    import yaml

    from tests.unit.copilot_plugins._builders import write_agent_plugin

    if kind == "native":
        write_agent_plugin(tree, name="tool", with_mcp=False)
        relative = "skills/tool-skill/SKILL.md"
        original = (tree / relative).read_text(encoding="utf-8")
        (tree / relative).write_bytes(original.encode())
        edited = original.replace("Use the plugin.", "Use the retained plugin.")
    elif kind == "claude-native":
        from apm_cli.deps.plugin_parser import normalize_plugin_directory

        relative = "README.md"
        original, edited = "Original publisher text\n", "Retained publisher text\n"
        write(tree / relative, original)
        manifest = tree / ".claude-plugin/plugin.json"
        write(manifest, '{"name":"publisher","version":"1.0.0"}')
        normalize_plugin_directory(tree, manifest)
    elif kind == "canvas":
        relative = ".apm/extensions/board/extension.mjs"
        original, edited = "export default {};\n", "export default {a: 'edited'};\n"
    elif kind == "hooks":
        relative = ".apm/hooks/run.sh"
        original, edited = "echo original\n", "echo retained\n"
        write(
            tree / ".apm/hooks/check.json",
            '{"hooks":{"preToolUse":[{"type":"command","bash":"./run.sh"}]}}\n',
        )
    else:
        relative = ".apm/instructions/rules.instructions.md"
        original = '---\napplyTo: "**"\n---\nOriginal rules\n'
        edited = original.replace("Original", "Retained")
        write(tree / "runner", "verified package runtime\n")
    if kind not in {"native", "claude-native"}:
        publisher = {"name": "publisher", "version": "1.0.0"}
        if kind in {"mcp", "lsp"}:
            server = {"name": "package-service", "command": "./runner"}
            if kind == "mcp":
                server.update(registry=False, transport="stdio")
            else:
                server["extensionToLanguage"] = {".ex": "example"}
            publisher["dependencies"] = {kind: [server]}
        write(tree / "apm.yml", yaml.safe_dump(publisher))
        write(tree / relative, original)
    return relative, original, edited


@pytest.mark.parametrize("kind", ["native", "claude-native", "canvas", "hooks", "mcp", "lsp"])
def test_retained_executable_compatible_update(tmp_path, apm_binary_path, kind):
    import yaml

    from apm_cli.commands.export_patch import _unified_diff
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
    from apm_cli.security.trust_fingerprint import native_plugin_fingerprint
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash

    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    tree = tmp_path / "publisher"
    relative, original, edited = _executable_update_publisher(tree, kind)
    repo, first = world.publish("publisher", tree)
    root = world.consumer(
        "retained-executable",
        targets=("copilot",),
        deps=({"git": remote_url("publisher"), "ref": "main"},),
    )
    options = []
    native = kind in {"native", "claude-native"}
    if kind == "claude-native":
        import shutil

        user_root = Path(world.env["APM_HOME"])
        shutil.copyfile(root / "apm.yml", user_root / "apm.yml")
        root = user_root
        options = ["--global", "--target", "claude"]
    if kind == "canvas":
        world.apm(root, "experimental", "enable", "canvas")
    key = "git.example.invalid/acme/publisher"
    artifact = "patches/publisher@main.patch"
    write(root / artifact, _unified_diff(original, edited, relative))
    manifest = root / "apm.yml"
    config = yaml.safe_load(manifest.read_bytes())
    if kind == "claude-native":
        config["targets"] = ["claude"]
    config["patches"] = [{"package": key, "path": artifact}]

    def approve_image(commit, *, opt_out=False):
        digest = compute_package_hash(tree)
        with patched_source_image(
            tree,
            VerifiedPackageSource(key, commit, digest),
            (root / artifact).read_bytes(),
            allow_unused=opt_out,
        ) as image:
            grants = {"retained-patch": image.image_hash}
            if native:
                grants["patched-native"] = {native_plugin_fingerprint(image.path): image.image_hash}
            else:
                grants[kind] = True
        config["patches"][0]["allow_unused"] = opt_out
        config["executables"] = {"allow": {key: grants}}
        manifest.write_text(yaml.safe_dump(config), encoding="utf-8")

    approve_image(first.sha)
    world.apm(root, "install", *options, "--no-policy")
    lock_path = get_lockfile_path(root)
    initial = LockFile.read(lock_path).dependencies[key]
    assert initial.patch is not None
    committed = lock_path.read_bytes()
    write(tree / "release-notes.txt", "compatible revision\n")
    write(repo.worktree / "release-notes.txt", "compatible revision\n")
    updated = world.repos.commit(repo, message="compatible revision")
    refused = world.apm(root, "update", *options, "--yes", expect=1)
    assert "content-bound executable consent" in output(refused)
    assert lock_path.read_bytes() == committed
    approve_image(updated.sha)
    world.apm(root, "update", *options, "--yes")
    row = LockFile.read(lock_path).dependencies[key]
    assert row.resolved_commit == updated.sha
    assert row.content_hash != initial.content_hash
    assert row.patch.hash == initial.patch.hash == compute_file_hash(root / artifact)
    assert row.patch.image_hash != initial.patch.image_hash
    if kind == "native":
        from apm_cli.copilot_plugins.registrar import verify_registered_generation
        from apm_cli.core.scope import InstallScope

        generation = verify_registered_generation(
            root, root / "apm_modules", key, scope=InstallScope.PROJECT, policy=None
        )
        assert (generation.path / relative).read_bytes() == edited.encode()
    elif kind == "claude-native":
        deployed_native = world.isolated.home / ".agents/plugins/publisher" / relative
        assert deployed_native.read_bytes() == edited.encode()
    else:
        (deployed,) = [
            path for path in row.deployed_file_hashes if path.endswith(Path(relative).name)
        ]
        assert (root / deployed).read_bytes() == edited.encode()
        assert row.deployed_file_hashes[deployed] == compute_file_hash(root / deployed)
    if kind in {"mcp", "lsp"}:
        import json

        config_path = root / (".mcp.json" if kind == "mcp" else ".github/lsp.json")
        rendered = json.loads(config_path.read_bytes())[f"{kind}Servers"]["package-service"]
        runtime = Path(rendered["command"])
        assert row.patch.image_hash.removeprefix("sha256:") in runtime.parts
        assert runtime.read_bytes() == b"verified package runtime\n"
    world.apm(root, "audit")
    world.apm(root, "audit", "--ci", "--no-policy")
    world.apm(root, "install", *options, "--frozen", "--no-policy")

    commit_before_refusal = lock_path.read_bytes()
    incompatible = original.replace("original", "different").replace("Original", "Different")
    if kind == "native":
        incompatible = original.replace("Use the plugin.", "Use upstream behavior.")
    elif kind == "canvas":
        incompatible = "export default {b: 'publisher'};\n"
    assert incompatible != original
    write(tree / relative, incompatible)
    write(repo.worktree / relative, incompatible)
    next_commit = world.repos.commit(repo, message="incompatible revision")
    refused = world.apm(root, "update", *options, "--yes", expect=1)
    assert "preimage does not match" in output(refused)
    assert lock_path.read_bytes() == commit_before_refusal
    approve_image(next_commit.sha, opt_out=True)
    world.apm(root, "update", *options, "--yes")
    skipped = LockFile.read(lock_path).dependencies[key]
    assert skipped.resolved_commit == next_commit.sha
    assert skipped.content_hash == compute_package_hash(tree)
    assert skipped.patch.skipped and skipped.patch.hash == row.patch.hash
    if kind == "native":
        generation = verify_registered_generation(
            root, root / "apm_modules", key, scope=InstallScope.PROJECT, policy=None
        )
        assert (generation.path / relative).read_bytes() == incompatible.encode()
    elif kind == "claude-native":
        assert deployed_native.read_bytes() == incompatible.encode()
    else:
        assert (root / deployed).read_bytes() == incompatible.encode()
    world.apm(root, "audit")
    world.apm(root, "audit", "--ci", "--no-policy")
    world.apm(root, "install", *options, "--frozen", "--no-policy")
    if kind == "native":
        config.pop("patches")
        config["executables"]["allow"][key] = {"plugin": native_plugin_fingerprint(tree)}
        manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
        _verify_copilot_removal(
            world, root, lock_path, key, skipped.content_hash, relative, incompatible
        )


def _verify_copilot_removal(world, root, lock_path, key, digest, relative, expected):
    import json

    from apm_cli.deps.lockfile import LockFile
    from apm_cli.native_plugins.layout import CATALOG_RELATIVE, plugins_root

    for args in (["install"], ["audit"], ["audit", "--ci"], ["install", "--frozen"], ["install"]):
        world.apm(root, *args, "--no-policy")
    restored = LockFile.read(lock_path).dependencies[key]
    assert restored.patch is None
    assert restored.content_hash == digest
    modules = root / "apm_modules"
    deployed_root = plugins_root(root)
    catalog = json.loads((deployed_root / CATALOG_RELATIVE).read_bytes())
    (plugin,) = catalog["plugins"]
    upstream = restored.to_dependency_ref().get_install_path(modules)
    assert restored.native_plugin is not None
    assert (deployed_root / plugin["source"]).resolve() == (
        deployed_root / restored.native_plugin.name
    ).resolve()
    assert (deployed_root / plugin["source"] / relative).read_bytes() == expected.encode()
    assert (upstream / relative).read_bytes() == expected.encode()
