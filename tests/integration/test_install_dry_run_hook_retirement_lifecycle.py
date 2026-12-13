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
    listed = _retired_block(preview.stdout)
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
    listed = _retired_block(preview.stdout)
    assert listed[1:] == ["  - ~/.claude/settings.json: PreToolUse (matcher Bash)"], preview.stdout
    assert str(home) not in "\n".join(listed), listed

    real = world.apm("install", "-g", cwd=home)
    assert _retired_block(real.stdout) == listed, (preview.stdout, real.stdout)


def test_dry_run_names_a_changed_remote_package_it_cannot_preview(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """No fetch in a dry run (ruling B): the package is named once with its remedy."""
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
    named = [line for line in output.splitlines() if "not previewed" in line]
    assert len(named) == 1, output
    assert "apm install" in named[0], named
    assert _retired_block(preview.stdout) == [], output
