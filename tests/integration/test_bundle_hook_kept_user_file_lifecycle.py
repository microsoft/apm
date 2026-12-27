"""A user-edited hook script a bundle reinstall would drop is kept, claimed and named once.

PROMISE: P-LAW-ownership.preserve_unowned -- the edited script keeps its bytes.
PROMISE: P-INV-I7 / P-LAW-outcome.status_matches_state -- nothing is skipped
silently: the drop is held back (R94b), the lockfile still claims the script,
its entries and configs stay, and one truthful line names the path and the
remedy (delete or restore it, then rerun install).
CELL: OP=install(reinstall) SRC=local-bundle PRIM=hook(script) PROV={user-edited, non-regular}
      TGT={antigravity (v2 all entries refused), copilot, claude (v2 ships no hooks)}
Red at #5590 c406ff00 (and 54d0280c): the edited script survives, but no line
names it and the lock drops its claim (QL 18:30/18:40 finding).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path

import pytest
import yaml

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-outcome.status_matches_state",
        "P-INV-I7",
        "P-INV-I9",
    ),
]

_SCRIPT = "#!/bin/sh\nexit 0\n"
# target -> matchers the second bundle ships (None: no hooks at all).
_CELLS = {
    "antigravity": ("NotebookEdit",),
    "copilot": None,
    "claude": None,
}


def _bundle(base: Path, matchers: tuple[str, ...] | None, *, inline: bool = False) -> Path:
    bundle = base / "bundle"
    plugin: dict[str, str] = {"name": "Agy Bundle", "id": "agy-bundle"}
    files = {"skills/agy/SKILL.md": "---\nname: agy\ndescription: Agy.\n---\n\nAgy.\n"}
    if matchers is not None:
        plugin["hooks"] = "./hooks.json"
        command = "echo agy-inline" if inline else "${CLAUDE_PLUGIN_ROOT}/hooks/x.sh"
        entries = [
            {
                "matcher": matcher,
                "hooks": [{"type": "command", "command": command}],
            }
            for matcher in matchers
        ]
        files["hooks.json"] = json.dumps({"hooks": {"PreToolUse": entries}})
        if not inline:
            files["hooks/x.sh"] = _SCRIPT
    files["plugin.json"] = json.dumps(plugin)
    for rel, content in files.items():
        (bundle / rel).parent.mkdir(parents=True, exist_ok=True)
        (bundle / rel).write_bytes(content.encode("ascii"))
    hashes = {rel: hashlib.sha256(c.encode("ascii")).hexdigest() for rel, c in files.items()}
    lock = {
        "pack": {"format": "plugin", "target": "all", "bundle_files": hashes},
        "dependencies": [
            {
                "repo_url": "owner/agy-bundle",
                "resolved_commit": "abc123",
                "deployed_files": sorted(files),
                "deployed_file_hashes": hashes,
            }
        ],
    }
    (bundle / "apm.lock.yaml").write_text(yaml.safe_dump(lock), encoding="ascii")
    return bundle


def _claimed(project: Path) -> set[str]:
    data = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8")) or {}
    claimed: set[str] = set()
    for row in data.get("dependencies") or ():
        claimed |= set(row.get("deployed_files") or ())
    for row in data.get("local_deployed_files") or ():
        claimed.add(row if isinstance(row, str) else str(row))
    return claimed


def _describe(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def _tree(project: Path) -> dict[str, bytes]:
    """Every project file but the lock (the v2 bundle key is recorded) and apm_modules."""
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file()
        and path.name != "apm.lock.yaml"
        and "apm_modules" not in path.relative_to(project).parts
    }


@pytest.mark.parametrize(
    "state",
    [
        "edited",
        "unprovable",
        "unprovable-edited",
        "deleted",
        "malformed",
        "directory",
        pytest.param(
            "fifo",
            marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs need POSIX"),
        ),
    ],
)
@pytest.mark.parametrize("target", sorted(_CELLS))
def test_a_kept_user_edited_hook_script_is_named_and_stays_claimed(
    tmp_path: Path, apm_binary_path: Path, target: str, state: str
) -> None:
    """R94b S2 (edited), S4 (unprovable: no recorded hash), S3 (deleted); R140 malformed twin.

    directory/fifo (#5604 Copilot): a script replaced by a non-regular path is not deleted:
    it is kept, never read, and named, and its claim stays.
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    project = isolated.work_root / "project"
    (project / ".agents").mkdir(parents=True)
    (project / ".github").mkdir()
    (project / ".claude").mkdir()
    (project / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def install(bundle: Path) -> CommandResult:
        return runner.run(
            ("install", str(bundle), "--target", target),
            scenario_id=f"install-{target}-{state}",
            cwd=project,
            env=env,
        )

    v1, v2 = _bundle(tmp_path / "v1", ("Bash",)), _bundle(tmp_path / "v2", _CELLS[target])
    # Copilot :129: grant both exact bundle keys up front, so v1's hooks deploy and the
    # manifest is byte-identical across the reinstall under test.
    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="ascii"))
    manifest["executables"] = {"allow": {_key(b): {"hooks": True} for b in (v1, v2)}}
    (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    first = install(v1)
    assert first.returncode == 0, _describe(first)
    scripts = sorted(p for p in _claimed(project) if p.endswith("/x.sh"))
    assert len(scripts) == 1, (scripts, _describe(first))
    rel = scripts[0]
    script = project / rel
    if state in ("edited", "unprovable-edited"):
        script.write_text(_SCRIPT + "echo my-own-step\n", encoding="ascii")
    if state in ("unprovable", "unprovable-edited", "malformed"):
        # R140 (i) unprovable: the hash key is truly ABSENT (an older lock); (ii)
        # malformed: a present, non-canonical hash, which the lock's integrity
        # check refuses (#5602).
        lock_path = project / "apm.lock.yaml"
        text = lock_path.read_text(encoding="utf-8")
        recorded = yaml.safe_load(text)["local_deployed_file_hashes"][rel]
        if state == "malformed":
            text = text.replace(recorded, "sha256:not-a-digest")
        else:
            lock = yaml.safe_load(text)
            del lock["local_deployed_file_hashes"][rel]
            text = yaml.safe_dump(lock)
        lock_path.write_text(text, encoding="utf-8")
    if state in ("deleted", "directory", "fifo"):
        script.unlink()
    if state == "directory":
        script.mkdir()
        (script / "keep.txt").write_text("mine\n", encoding="ascii")
    elif state == "fifo":
        os.mkfifo(script)
    tree = _tree(project)
    # The lifecycle snapshot reads regular files only; a FIFO cell relies on _tree, the
    # manifest bytes and the FIFO's type instead (QL: the harness, not the CLI, refused it).
    snapshot = state != "fifo"
    manifest_before = (project / "apm.yml").read_bytes()
    before = LifecycleStateSnapshot.capture(project, targets=(target,)) if snapshot else None

    second = install(v2)

    after = LifecycleStateSnapshot.capture(project, targets=(target,)) if snapshot else None
    if state == "malformed":
        # R140 (ii): a corrupt lock refuses: exit 1, the key named once, nothing changed,
        # and no Kept line (nothing was kept: the install never started).
        text = " ".join((second.stdout + second.stderr).split())
        assert second.returncode == 1, _describe(second)
        assert text.count(rel) == 1 and "Kept" not in text, text
        assert _tree(project) == tree and script.exists(), _describe(second)
        return
    assert second.returncode == 0, _describe(second)
    assert (project / "apm.yml").read_bytes() == manifest_before
    if before is not None and after is not None:
        assert after.manifest_bytes == before.manifest_bytes
    named = _kept_lines(second, rel)
    for stream in (second.stdout, second.stderr):
        assert stream.isascii(), _describe(second)
    if state == "deleted":
        # S3: nothing to keep; the retirement completes silently for the script.
        assert named == [] and rel not in _claimed(project), _describe(second)
        for path, data in _tree(project).items():
            if path.endswith(("hooks.json", "settings.json")):
                assert b"x.sh" not in data, (path, data)
        return
    # R94b (QL amendment): the drop never half-retires. The kept script keeps its
    # claim, its entries and configs stay, and one truthful line names it.
    assert rel in _claimed(project), _describe(second)
    assert len(named) == 1, _describe(second)
    assert "(local bundle '" in named[0] and "no longer managed" not in named[0], named
    # R143: the remedy is non-destructive first, pinned on the named line.
    assert named[0].endswith(
        "Move it aside or restore it, then rerun `apm install` to finish cleanup."
    ), named
    reason = {
        "edited": "edited since APM deployed it",
        "directory": "APM could not verify its content",
        "fifo": "APM could not verify its content",
    }.get(state, "proves APM deployed it")
    assert reason in named[0], named
    assert os.path.lexists(script) and script.is_file() == (state not in ("directory", "fifo"))
    assert _tree(project) == tree  # full state: script, configs, sidecar, skills
    # R134: until it is resolved, every later run names it once again; the claim stays.
    third = install(v2)
    assert third.returncode == 0, _describe(third)
    again = _kept_lines(third, rel)
    assert again == named, _describe(third)
    assert rel in _claimed(project) and _tree(project) == tree, _describe(third)
    if before is None or after is None:
        assert stat.S_ISFIFO(script.lstat().st_mode), _describe(third)
        return
    changed = {f.relative_path for f in set(before.files) ^ set(after.files)}
    assert not changed - {"apm.lock.yaml"}, sorted(changed)


def _kept_lines(result: CommandResult, rel: str) -> list[str]:
    """Each [!] line naming *rel*, as one logical line (a wrapped line is rejoined)."""
    text = " ".join((result.stdout + result.stderr).split())
    shape = r"\[!\] (?:\[[^\]]+\] )?(Kept " + re.escape(rel) + r":.*?)(?= \[[!xi+*>]\] |$)"
    return re.findall(shape, text) + [
        line for line in re.findall(r"\[!\] [^\[]*?" + re.escape(rel), text) if "Kept" not in line
    ]


def _key(bundle: Path) -> str:
    info = detect_local_bundle(bundle)
    version = str(info.plugin_json.get("version") or "")
    return local_bundle_approval_key(info.package_id, version, info.source_dir, info.lockfile)


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("with_bundle", [True, False])
def test_a_no_op_prune_beside_a_skill_only_bundle_ignores_a_linked_hook_config(
    tmp_path: Path, apm_binary_path: Path, with_bundle: bool
) -> None:
    """#5699 review: a local bundle that deployed no hook gives prune nothing to rewrite in
    a merged hook config. A no-op prune therefore never stops on a linked
    .claude/settings.json (here holding a declared package's entries, which prune keeps):
    exit 0, no refusal, nothing changed, with or without the skill-only bundle (R132r)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    project = isolated.work_root / "project"
    (project / ".claude").mkdir(parents=True)
    package = isolated.package_root / "hooked"
    (package / ".apm" / "hooks" / "scripts").mkdir(parents=True)
    (package / "apm.yml").write_text("name: hooked\nversion: 1.0.0\n", encoding="ascii")
    (package / ".apm" / "hooks" / "scripts" / "h.sh").write_text(_SCRIPT, encoding="ascii")
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/h.sh"}]}
    (package / ".apm" / "hooks" / "h.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [hook]}}), encoding="ascii"
    )
    manifest = {
        "name": "consumer",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": [str(package)]},
        "executables": {"allow": {str(package): {"hooks": True}}},
    }
    (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def run(*args: str) -> CommandResult:
        return runner.run(args, scenario_id="-".join(args)[:40], cwd=project, env=env)

    installed = run("install")
    assert installed.returncode == 0, _describe(installed)
    if with_bundle:
        bundled = run("install", str(_bundle(tmp_path / "skills", None)), "--target", "claude")
        assert bundled.returncode == 0, _describe(bundled)
    config = project / ".claude" / "settings.json"
    outside = isolated.root / "dotfiles" / "settings.json"
    outside.parent.mkdir()
    outside.write_bytes(config.read_bytes())
    config.unlink()
    config.symlink_to(outside)
    before = (_tree(project), (project / "apm.lock.yaml").read_bytes(), outside.read_bytes())

    pruned = run("prune")

    text = " ".join((pruned.stdout + pruned.stderr).split())
    assert pruned.returncode == 0, _describe(pruned)
    assert "Refusing to rewrite a linked hook config" not in text, text
    assert config.is_symlink() and os.readlink(config) == str(outside)
    after = (_tree(project), (project / "apm.lock.yaml").read_bytes(), outside.read_bytes())
    assert after == before, _describe(pruned)


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
@pytest.mark.parametrize(
    ("withdrawn", "shape"),
    [
        (True, "script"),
        (False, "script"),
        (True, "inline"),
        (True, "dropped-target"),
        (True, "dry-run"),
        (False, "dry-run"),
    ],
)
def test_prune_refuses_a_linked_hook_config_holding_a_bundle_entry(
    tmp_path: Path, apm_binary_path: Path, withdrawn: bool, shape: str
) -> None:
    """zp (AUD/QL release gate): a hooked local bundle's entry sits in a project
    .claude/settings.json that the user then links into dotfiles. The re-check cannot read
    the linked config, but its sidecar still records the bundle entry, so prune refuses the
    link before any change -- whether the approval was withdrawn (a withdrawn hook must not
    keep running silently) or is intact: rc 1, the link named once, every byte unchanged.
    #5718 review: [inline] is a regression pin for an inline-only bundle shape (T2 is
    proven at function level in test_prune_command.py);
    [dropped-target] a bundle installed with --target codex beside targets: [claude] holds
    its entry in a linked .codex/hooks.json the manifest never names (T1)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    project = isolated.work_root / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".codex").mkdir()
    bundle = _bundle(tmp_path / "hooked", ("Bash",), inline=shape == "inline")
    target = "codex" if shape == "dropped-target" else "claude"
    manifest = {
        "name": "consumer",
        "version": "1.0.0",
        "targets": ["claude", "codex"] if shape == "dropped-target" else ["claude"],
    }
    manifest["executables"] = {"allow": {_key(bundle): {"hooks": True}}}
    (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def run(*args: str) -> CommandResult:
        return runner.run(args, scenario_id="-".join(args)[:40], cwd=project, env=env)

    installed = run("install", str(bundle), "--target", target)
    assert installed.returncode == 0, _describe(installed)
    if shape == "dropped-target":
        # Codex was on the team when the bundle installed, then dropped (#7596).
        manifest["targets"] = ["claude"]
        (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    rel = ".codex/hooks.json" if target == "codex" else ".claude/settings.json"
    config = project / rel
    mark = "agy-inline" if shape == "inline" else "x.sh"
    assert mark in config.read_text(encoding="utf-8"), _describe(installed)
    outside = isolated.root / "dotfiles" / config.name
    outside.parent.mkdir()
    outside.write_bytes(config.read_bytes())
    config.unlink()
    config.symlink_to(outside)
    if withdrawn:
        manifest["executables"] = {"allow": {}}
        (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    before = (_tree(project), (project / "apm.lock.yaml").read_bytes(), outside.read_bytes())

    # RT F2: a dry run previews the same refusal through the same gate.
    pruned = run("prune", "--dry-run") if shape == "dry-run" else run("prune")

    text = " ".join((pruned.stdout + pruned.stderr).split())
    assert pruned.returncode == 1, _describe(pruned)
    assert text.count(f"Refusing to rewrite a linked hook config: {rel}") == 1, text
    assert text.count("Prune stopped") == 1, text
    assert "Traceback" not in text and "fix the file permissions" not in text, text
    assert config.is_symlink() and os.readlink(config) == str(outside)
    after = (_tree(project), (project / "apm.lock.yaml").read_bytes(), outside.read_bytes())
    assert after == before, _describe(pruned)
