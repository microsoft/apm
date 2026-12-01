"""Install never blocks on a per-file hook target that is not a regular file.

PROMISE: P-LAW-filesystem.regular_files_only -- APM never blocks on or reads
a non-regular per-file hook target (Copilot ``.github/hooks/<pkg>-*.json``,
Kiro ``.kiro/hooks/<pkg>-*.json``); install refuses it within bounded time,
names the path, exits 1 and leaves the project as it was.
CELL: OP=install PRIM=hook(per-file) SCOPE=project TGT=_PER_FILE_HOOK_TARGETS
FTYPE={fifo,dir}
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.integration.test_hook_config_special_file_lifecycle import (
    _HINT,
    _full_state,
    _hook_package,
    _make_special,
    _manifest,
    _world,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs mkfifo"),
    pytest.mark.promise(
        "P-LAW-filesystem.regular_files_only",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-INV-I7",
        "P-INV-I8",
    ),
]

# Every hook target that writes one file per hook instead of merging a config.
_PER_FILE_HOOK_TARGETS = sorted(
    name
    for name, profile in KNOWN_TARGETS.items()
    if "hooks" in profile.primitives and name not in _MERGE_HOOK_TARGETS
)


def _deployed_hook_file(project: Path, target: str) -> Path:
    """The one per-file hook document install wrote for the package's hook."""
    hooks_dir = project / KNOWN_TARGETS[target].root_dir / "hooks"
    files = sorted(
        path for path in hooks_dir.glob("*.json") if "p.sh" in path.read_text(encoding="utf-8")
    )
    assert len(files) == 1, sorted(p.name for p in hooks_dir.iterdir())
    return files[0]


@pytest.mark.parametrize("kind", ["fifo", "dir"])
@pytest.mark.parametrize("target", _PER_FILE_HOOK_TARGETS)
def test_install_refuses_a_special_per_file_hook_target(
    tmp_path: Path, apm_binary_path: Path, target: str, kind: str
) -> None:
    """A deployed per-file hook that became a FIFO or a directory is refused by name."""
    # The per-file writers are derived from KNOWN_TARGETS; both known ones stay covered.
    assert {"copilot", "kiro"} <= set(_PER_FILE_HOOK_TARGETS), _PER_FILE_HOOK_TARGETS
    world = _world(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p")
    _manifest(world.project / "apm.yml", "./vendor/p", target)
    (world.project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)
    world.apm("install")
    hook = _deployed_hook_file(world.project, target)
    rel = hook.relative_to(world.project).as_posix()
    _make_special(hook, kind)
    before = _full_state(world.project)

    result = world.apm("install", expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    refusal = f"Refusing to write hooks to a file that is not a regular file: {rel}."
    assert text.count(refusal) == 1 and _HINT in text, text
    assert _full_state(world.project) == before
    # The printed hint: remove it, then run apm install.
    hook.unlink() if kind == "fifo" else hook.rmdir()
    world.apm("install")
    assert "p.sh" in hook.read_text(encoding="utf-8")
