"""``apm install --dry-run`` previews the hook entries the real install retires (#5541 v3).

PROMISE: P-INV-I5 -- a dry run writes nothing and hides nothing the real install
would remove: every merged hook entry the next ``apm install`` retires from an
on-disk source is listed with the real run's wording, and a package whose new
source is not on disk is named with the remedy (source: #5541 apm-scope:v1
record https://github.com/microsoft/apm/issues/5541#issuecomment-7673427465,
QL ruling B: no remote fetch in a dry run).
CELL: OP=install DRYRUN SRC=local|git PRIM=hook(merged) SCOPE=project|user
TGT=claude DEPLOYED=hooks UPDATE=package-content-changed
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.staging_guard import STAGING_DIR_NAME
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.integration.test_install_package_drops_hooks_lifecycle import (
    _drop_hooks,
    _hook_package,
    _manifest,
    _matchers,
    _retired_block,
    _user_manifest,
)
from tests.utils.apm_launcher import preloaded_env

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]


def _entry(path: Path) -> tuple:
    """Type, mode, owner, mtime and content of one entry, never following a link."""
    meta = path.lstat()
    kind = stat.S_IFMT(meta.st_mode)
    if stat.S_ISLNK(meta.st_mode):
        content: object = os.readlink(path)
    elif stat.S_ISREG(meta.st_mode):
        content = path.read_bytes()
    else:
        content = None
    # Only the mtime of a directory under apm_modules/ is not compared: the dry
    # run's resolve phase stages there and rolls back (ResolutionStagingSession,
    # install/locking.py:207), restoring contents but not directory mtimes. It is
    # pre-existing on main 4d480323 and tracked as a 0.41 follow-up to #5541;
    # _snapshot asserts no staging directory is left behind.
    staged = stat.S_ISDIR(meta.st_mode) and "apm_modules" in path.parts
    mtime = None if staged else meta.st_mtime_ns
    return (kind, meta.st_mode, meta.st_uid, meta.st_gid, mtime, content)


def _snapshot(*roots: Path) -> dict[str, tuple]:
    """Every entry under *roots*, apm_modules and caches included: a dry run changes none.

    Directories and links count, and so do mode, owner and mtime (lstat).
    """
    entries = {
        f"{index}:{path.relative_to(root).as_posix()}": _entry(path)
        for index, root in enumerate(roots)
        for path in sorted(root.rglob("*"))
        if path.name != ".apm-lifecycle.lock"
    }
    left = [key for key in entries if STAGING_DIR_NAME in key.split("/")]
    assert not left, f"a resolution stage was left behind: {left}"
    return entries


def _previewed(dry_run_stdout: str) -> list[str]:
    """The dry run's block in the real run's wording: only the tense differs."""
    return _retired_block(re.sub(r"(?m)^\[i\] Would retire ", "[i] Retired ", dry_run_stdout))


def _roots(world: ReplayWorld) -> tuple[Path, ...]:
    return (world.project, world.isolated.home, world.isolated.cache_root)


@pytest.mark.parametrize("change", ["hook-file-dropped", "event-dropped"])
def test_dry_run_lists_what_the_real_install_then_retires(
    tmp_path: Path, apm_binary_path: Path, change: str
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p, k = world.project / "vendor" / "p", world.project / "vendor" / "k"
    _hook_package(p, "p", ("PreToolUse", "PostToolUse"))
    _hook_package(k, "k")
    deps = ["./vendor/p", "./vendor/k"]
    _manifest(world, deps, deps)
    world.apm("install")
    if change == "hook-file-dropped":
        _drop_hooks(p)
    else:
        _hook_package(p, "p", ("PreToolUse",))
    before = _snapshot(*_roots(world))

    preview = world.apm("install", "--dry-run")

    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert _snapshot(*_roots(world)) == before
    assert (preview.stdout + preview.stderr).isascii()
    assert "[i] Would retire " in preview.stdout, preview.stdout
    listed = _previewed(preview.stdout)
    assert listed, preview.stdout
    assert "bash ./scripts/p.sh" not in preview.stdout + preview.stderr

    real = world.apm("install")
    assert _retired_block(real.stdout) == listed, (preview.stdout, real.stdout)
    assert "p-PostToolUse" not in str(_matchers(world))


def test_dry_run_g_lists_the_user_scope_entries_the_real_install_retires(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    q = world.isolated.package_root / "q"
    _hook_package(q, "q", matcher="Bash")
    _user_manifest(user_dir, q)
    world.apm("install", "-g", cwd=home)
    _drop_hooks(q)
    before = _snapshot(*_roots(world), world.isolated.package_root)

    preview = world.apm("install", "-g", "--dry-run", cwd=home)

    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert _snapshot(*_roots(world), world.isolated.package_root) == before
    assert "[i] Would retire " in preview.stdout, preview.stdout
    listed = _previewed(preview.stdout)
    assert listed[1:] == ["  - ~/.claude/settings.json: PreToolUse (matcher Bash)"], preview.stdout
    assert str(home) not in "\n".join(listed), listed

    real = world.apm("install", "-g", cwd=home)
    assert _retired_block(real.stdout) == listed, (preview.stdout, real.stdout)


def test_dry_run_names_a_changed_remote_package_it_cannot_preview(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """No package fetch for the preview (ruling B): named once, and its remedy shows them."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("p", lambda root, name: write(root / "README.md", "p\n"))
    repo = world.repos["p"]
    _hook_package(repo.worktree, "p")
    world.factory.tag(repo, "v1", world.factory.commit(repo, message="ship hooks"))
    _drop_hooks(repo.worktree)
    world.factory.tag(repo, "v2", world.factory.commit(repo, message="drop hooks"))
    _manifest(world, [f"{spec}#v1"], [spec])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, [f"{spec}#v2"], [spec])
    before = _snapshot(*_roots(world))

    preview = world.apm("install", "--dry-run")

    output = preview.stdout + preview.stderr
    assert preview.returncode == 0, output
    assert _snapshot(*_roots(world)) == before
    assert output.isascii(), output
    named = [line for line in output.splitlines() if "Hook retirements for" in line]
    assert len(named) == 1, output
    assert "not previewed" in named[0] and spec.split("#")[0] in named[0], named
    assert "apm install" in named[0], named
    assert _previewed(preview.stdout) == [], output

    remedy = world.apm("install")
    retired = _retired_block(remedy.stdout)
    assert retired and spec.split("#")[0] in retired[0], remedy.stdout


def _command_only_package(root: Path, name: str, events: tuple[str, ...]) -> None:
    """Hooks with an inline command and no packaged script: no hook file to deploy."""
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hooks = {
        event: [
            {
                "matcher": f"{name}-{event}",
                "hooks": [{"type": "command", "command": f"echo {name}"}],
            }
        ]
        for event in events
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))


def _assert_preview_matches_real_run(world: ReplayWorld) -> list[str]:
    """The dry run writes nothing and lists exactly the entries the real install retires."""
    before = _snapshot(*_roots(world))
    preview = world.apm("install", "--dry-run")
    output = preview.stdout + preview.stderr
    assert preview.returncode == 0, output
    assert _snapshot(*_roots(world)) == before
    assert output.isascii(), output
    assert "Hook retirements for" not in output, output
    listed = _previewed(preview.stdout)
    real = world.apm("install")
    assert _retired_block(real.stdout) == listed, (preview.stdout, real.stdout)
    return listed


def test_dry_run_lists_the_projects_own_hook_entries_the_real_install_retires(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The project's own .apm/ hooks are previewed like a dependency's (T1)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project, "proj", ("PreToolUse", "PostToolUse"))
    _manifest(world, [], [])
    world.apm("install")
    assert "proj-PostToolUse" in str(_matchers(world))
    _hook_package(world.project, "proj", ("PreToolUse",))
    _manifest(world, [], [])

    listed = _assert_preview_matches_real_run(world)

    assert listed and "PostToolUse" in listed[-1], listed
    assert "proj-PostToolUse" not in str(_matchers(world))


def test_dry_run_of_a_project_without_hooks_or_dependencies_prints_what_it_did(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control for the own-content preview: no hook, no dependency, no new line (I9)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    write(world.project / ".apm" / "instructions" / "keep.instructions.md", "---\n---\nKeep.\n")
    _manifest(world, [], [])
    world.apm("install")
    before = _snapshot(*_roots(world))

    preview = world.apm("install", "--dry-run")

    assert _snapshot(*_roots(world)) == before
    assert preview.stderr == "", preview.stderr
    shown = re.sub(r"in \d+(\.\d+)?s\.", "in Ns.", preview.stdout).splitlines()
    assert shown == [
        "[>] Installing dependencies from apm.yml...",
        "[i] Dry run mode - showing what would change:",
        "[i] No dependencies found in apm.yml",
        "[i] [dry-run] Stale-file cleanup (renames within a package or in the project's "
        ".apm/ content) and same-name skill winners are not previewed -- they require "
        "running integration. Run without --dry-run to apply.",
        "",
        "[i] Dry run completed: would make no changes in Ns.",
    ], preview.stdout


def test_dry_run_lists_command_only_hook_entries_the_real_install_retires(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A package whose hooks deploy no file is still previewed (T2)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    _command_only_package(p, "p", ("PreToolUse", "PostToolUse"))
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    assert "p-PostToolUse" in str(_matchers(world))
    _command_only_package(p, "p", ("PreToolUse",))

    listed = _assert_preview_matches_real_run(world)

    assert listed and "PostToolUse" in listed[-1], listed
    assert "p-PostToolUse" not in str(_matchers(world))


def test_dry_run_lists_what_a_withdrawn_hook_approval_retires(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The preview follows the install's approval gate, not the package content (T4)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    _hook_package(p, "p", ("PreToolUse", "PostToolUse"))
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    assert "p-PreToolUse" in str(_matchers(world))
    _manifest(world, ["./vendor/p"], [])

    listed = _assert_preview_matches_real_run(world)

    assert len(listed) == 3, listed
    assert "p-" not in str(_matchers(world))


def test_dry_run_does_not_preview_a_cached_package_that_fails_its_lock_hash(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A tampered apm_modules copy is re-downloaded by the install, so it is named, not read (T3)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("p", lambda root, name: write(root / "README.md", "p\n"))
    repo = world.repos["p"]
    _hook_package(repo.worktree, "p")
    world.factory.tag(repo, "v1", world.factory.commit(repo, message="ship hooks"))
    _manifest(world, [f"{spec}#v1"], [spec])
    (world.project / ".claude").mkdir()
    world.apm("install")
    (descriptor,) = (world.project / "apm_modules").rglob("p.json")
    descriptor.unlink()
    before = _snapshot(*_roots(world))

    preview = world.apm("install", "--dry-run")

    output = preview.stdout + preview.stderr
    assert preview.returncode == 0, output
    assert _snapshot(*_roots(world)) == before
    assert output.isascii(), output
    assert "Would retire" not in output, output
    named = [line for line in output.splitlines() if "Hook retirements for" in line]
    assert len(named) == 1 and "not previewed" in named[0], output
    assert spec.split("#")[0] in named[0], named

    real = world.apm("install")
    assert _retired_block(real.stdout) == [], real.stdout
    assert "p-PreToolUse" in str(_matchers(world))


@pytest.mark.parametrize("fault", ["source-refused", "source-missing"])
def test_dry_run_names_a_package_whose_source_it_cannot_read_once(
    tmp_path: Path, apm_binary_path: Path, fault: str
) -> None:
    """A source the preview cannot integrate is named once, never guessed (UNREADABLE)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p, k = world.project / "vendor" / "p", world.project / "vendor" / "k"
    _hook_package(p, "p", ("PreToolUse", "PostToolUse"))
    _hook_package(k, "k")
    deps = ["./vendor/p", "./vendor/k"]
    _manifest(world, deps, deps)
    world.apm("install")
    if fault == "source-refused":
        # apm.yml still resolves; the package check refuses a .apm that is a file.
        shutil.rmtree(p / ".apm")
        (p / ".apm").write_text("not a directory\n", encoding="utf-8")
    else:
        shutil.rmtree(p)
    before = _snapshot(*_roots(world))

    preview = world.apm("install", "--dry-run", expect=None)

    output = preview.stdout + preview.stderr
    assert _snapshot(*_roots(world)) == before
    assert output.isascii(), output
    assert "Would retire" not in output, output
    named = [line for line in output.splitlines() if "Hook retirements for" in line]
    assert len(named) == 1, output
    assert "not previewed" in named[0] and "vendor/p" in named[0], named
    assert "apm install" in named[0], named


def test_dry_run_lists_what_an_unparseable_hook_file_retires(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A hook file that no longer parses ships no hooks to either run, alike (Gate F)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    _hook_package(p, "p", ("PreToolUse", "PostToolUse"))
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    (p / ".apm" / "hooks" / "p.json").write_text("{not json", encoding="utf-8")

    _assert_preview_matches_real_run(world)


def test_dry_run_names_a_changed_remote_package_whose_hooks_deploy_no_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Merged entries are the evidence when the lock records no hook file (residual of T2)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("p", lambda root, name: write(root / "README.md", "p\n"))
    repo = world.repos["p"]
    _command_only_package(repo.worktree, "p", ("PreToolUse",))
    world.factory.tag(repo, "v1", world.factory.commit(repo, message="ship hooks"))
    _drop_hooks(repo.worktree)
    world.factory.tag(repo, "v2", world.factory.commit(repo, message="drop hooks"))
    _manifest(world, [f"{spec}#v1"], [spec])
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert "p-PreToolUse" in str(_matchers(world))
    _manifest(world, [f"{spec}#v2"], [spec])
    before = _snapshot(*_roots(world))

    preview = world.apm("install", "--dry-run")

    output = preview.stdout + preview.stderr
    assert preview.returncode == 0, output
    assert _snapshot(*_roots(world)) == before
    assert output.isascii(), output
    named = [line for line in output.splitlines() if "Hook retirements for" in line]
    assert len(named) == 1, output
    assert "not previewed" in named[0] and spec.split("#")[0] in named[0], named
    assert "apm install" in named[0], named

    remedy = world.apm("install")
    retired = _retired_block(remedy.stdout)
    assert retired and spec.split("#")[0] in retired[0], remedy.stdout


# Preloaded into the shipped apm command (#6295): at exit it reports whether the
# run registered the write audit hook: sys.addaudithook cannot be undone, so only
# a dry run that previews a package may ever carry it.
_AUDIT_HOOK_PROBE = """
import atexit
import sys

def _report():
    seam = sys.modules.get("apm_cli.integration.write_seam")
    installed = bool(seam is not None and seam._audit_installed)
    print("audit-hook-registered", installed, file=sys.stderr)

atexit.register(_report)
"""


def _probe(
    world: ReplayWorld, engine: tuple[str, ...], preload: Path, *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*engine, *args],
        cwd=world.project,
        env=preloaded_env(world.env, _AUDIT_HOOK_PROBE, preload),
        capture_output=True,
        text=True,
        check=False,
    )


def test_only_a_dry_run_that_previews_registers_the_write_audit_hook(
    tmp_path: Path, apm_binary_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """Cost: a plain install, and a dry run with nothing to preview, pay nothing."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p", "p")
    _manifest(world, ["./vendor/p"], ["./vendor/p"])

    unlocked = _probe(world, apm_engine_command, tmp_path / "preload", "install", "--dry-run")
    assert unlocked.returncode == 0, unlocked.stdout + unlocked.stderr
    assert "audit-hook-registered False" in unlocked.stderr, unlocked.stderr

    plain = _probe(world, apm_engine_command, tmp_path / "preload", "install")
    assert plain.returncode == 0, plain.stdout + plain.stderr
    assert "audit-hook-registered False" in plain.stderr, plain.stdout + plain.stderr
    assert (world.project / "apm.lock.yaml").is_file()

    previewing = _probe(world, apm_engine_command, tmp_path / "preload", "install", "--dry-run")
    assert previewing.returncode == 0, previewing.stdout + previewing.stderr
    assert "audit-hook-registered True" in previewing.stderr, previewing.stderr
