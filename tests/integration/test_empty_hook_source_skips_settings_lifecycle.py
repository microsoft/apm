"""A package whose hooks contribute no entries leaves the target config file alone.

PROMISE: P-INV-I7 -- nothing is skipped silently and nothing is written that the
package did not ask for: a package declaring an empty hooks object installs and
uninstalls to the same project tree as the same package without the field, the
skip message stays, and the target's settings file is never created or rewritten
(#7190).
CELL: OP={install,uninstall} SRC=local-path PRIM=hook(empty document) TGT=claude
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.empty_lock import is_empty_lock
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I7"),
]

_INSTALL = ("install", "--no-policy", "--parallel-downloads", "0")
_SKIP_MESSAGE = "contributed no entries to claude settings; skipped."


def _consumer(
    tmp_path: Path, label: str, *, empty_hooks: bool
) -> tuple[Path, Path, dict[str, str]]:
    """One isolated world; *empty_hooks* declares hooks: {} and the other omits hooks."""
    isolated = IsolatedApmEnvironment.create(tmp_path / label, base_env=dict(os.environ))
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("hooked", targets=("claude",))
    if empty_hooks:
        sources.add_hook(package, "hooks", {"hooks": {}})
    consumers = LocalPackageFactory(isolated.work_root)
    consumer = consumers.create(
        "consumer",
        dependencies=({"path": str(package.root)},),
        targets=("claude",),
    )
    return consumer.root, package.root, isolated.subprocess_env()


def _tree(project: Path, world_root: Path) -> dict[str, bytes]:
    """Every project file except the lockfile and the installed dependency copy.

    The local-path dependency is absolute in apm.yml, so each isolated world's
    own directory is normalized out before comparing the trees.
    """
    world = str(world_root).encode()
    tree: dict[str, bytes] = {}
    for path in sorted(project.rglob("*")):
        if (
            not path.is_file()
            or path.name == "apm.lock.yaml"
            or "apm_modules" in path.relative_to(project).parts
        ):
            continue
        data = path.read_bytes()
        if path.name == "apm.yml":
            sep = os.fsencode(os.sep)
            for case in (b"empty", b"plain"):
                data = data.replace(world + sep + case + sep, b"<world>" + sep + b"<case>" + sep)
        tree[path.relative_to(project).as_posix()] = data
    return tree


def test_empty_hook_document_installs_and_uninstalls_like_an_absent_field(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    plain_root, plain_package, plain_env = _consumer(tmp_path, "plain", empty_hooks=False)
    empty_root, empty_package, empty_env = _consumer(tmp_path, "empty", empty_hooks=True)
    assert not (plain_package / ".apm" / "hooks" / "hooks.json").exists()
    hook_doc = empty_package / ".apm" / "hooks" / "hooks.json"
    assert json.loads(hook_doc.read_text(encoding="utf-8")) == {"hooks": {}}
    runner = ApmLifecycleRunner(apm_engine_command)

    def run(root: Path, env: dict[str, str], args: tuple[str, ...], scenario: str):
        result = runner.run(args, scenario_id=scenario, cwd=root, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        return result

    installed = run(empty_root, empty_env, _INSTALL, "empty-hook-install")
    assert _SKIP_MESSAGE in installed.stdout + installed.stderr
    run(plain_root, plain_env, _INSTALL, "plain-hook-install")

    assert not (empty_root / ".claude" / "settings.json").exists()
    assert _tree(empty_root, tmp_path) == _tree(plain_root, tmp_path)

    # A second install stays silent about files and leaves the same tree.
    installed_again = run(empty_root, empty_env, _INSTALL, "empty-hook-reinstall")
    assert _SKIP_MESSAGE in installed_again.stdout + installed_again.stderr
    assert not (empty_root / ".claude" / "settings.json").exists()
    assert _tree(empty_root, tmp_path) == _tree(plain_root, tmp_path)

    run(empty_root, empty_env, ("uninstall", str(empty_package)), "empty-hook-uninstall")
    run(plain_root, plain_env, ("uninstall", str(plain_package)), "plain-hook-uninstall")
    assert is_empty_lock(empty_root / "apm.lock.yaml")
    assert is_empty_lock(plain_root / "apm.lock.yaml")
    assert "hooked" not in (empty_root / "apm.yml").read_text(encoding="utf-8")
    assert "hooked" not in (plain_root / "apm.yml").read_text(encoding="utf-8")
    assert not (empty_root / ".claude" / "settings.json").exists()
    assert _tree(empty_root, tmp_path) == _tree(plain_root, tmp_path)


def test_empty_hook_document_keeps_an_existing_settings_file_byte_identical(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    root, _package, env = _consumer(tmp_path, "existing", empty_hooks=True)
    settings = root / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        json.dumps({"permissions": {"allow": ["Bash"]}}, indent=4), encoding="utf-8"
    )
    before = settings.read_bytes()
    runner = ApmLifecycleRunner(apm_engine_command)

    result = runner.run(_INSTALL, scenario_id="empty-hook-existing", cwd=root, env=env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert settings.read_bytes() == before
