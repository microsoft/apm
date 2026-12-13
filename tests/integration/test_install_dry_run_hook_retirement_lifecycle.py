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

import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.integration.test_install_package_drops_hooks_lifecycle import (
    _drop_hooks,
    _hook_package,
    _manifest,
    _matchers,
    _retired_block,
    _user_manifest,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]


def _snapshot(*roots: Path) -> dict[str, bytes]:
    """Every file under *roots*, apm_modules and caches included: a dry run writes none."""
    return {
        f"{index}:{path.relative_to(root).as_posix()}": path.read_bytes()
        for index, root in enumerate(roots)
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.name != ".apm-lifecycle.lock"
    }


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


# Runs the CLI in one process, then reports whether it registered the write
# audit hook: sys.addaudithook cannot be undone, so only a dry run that
# previews a package may ever carry it.
_AUDIT_HOOK_PROBE = """
import sys
from apm_cli.cli import main
from apm_cli.integration import write_seam
sys.argv = ["apm", *sys.argv[1:]]
try:
    main()
except SystemExit as exc:
    code = exc.code
print("audit-hook-registered", write_seam._audit_installed, "rc", code, file=sys.stderr)
"""


def _probe(world: ReplayWorld, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _AUDIT_HOOK_PROBE, *args],
        cwd=world.project,
        env=world.env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_only_a_dry_run_that_previews_registers_the_write_audit_hook(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Cost: a plain install, and a dry run with nothing to preview, pay nothing."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p", "p")
    _manifest(world, ["./vendor/p"], ["./vendor/p"])

    unlocked = _probe(world, "install", "--dry-run")
    assert "audit-hook-registered False rc 0" in unlocked.stderr, unlocked.stderr

    plain = _probe(world, "install")
    assert "audit-hook-registered False rc 0" in plain.stderr, plain.stdout + plain.stderr
    assert (world.project / "apm.lock.yaml").is_file()

    previewing = _probe(world, "install", "--dry-run")
    assert "audit-hook-registered True rc 0" in previewing.stderr, previewing.stderr
