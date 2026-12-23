"""install-commit-order owner: user-scope bundle hook configs reach the unmanaged-files gate (#5488)."""

from __future__ import annotations

import functools
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.bundle_admission import refuse_unmanaged_bundle_files
from apm_cli.install.errors import InstallFailureAlreadyRendered
from apm_cli.install.local_bundle_hooks import _planned_user_hook_configs, created_roots
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.policy.schema import UnmanagedFilesPolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-commit-order")]


class _Logger:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __getattr__(self, _name: str):
        return lambda *args, **kw: self.lines.append(" ".join(map(str, (*args, *kw.values()))))


def test_a_deny_injected_at_admission_refuses_the_user_scope_hook_projection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".kiro").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    kiro = KNOWN_TARGETS["kiro"].for_scope(user_scope=True)
    configs = _planned_user_hook_configs(home, [kiro], frozenset())

    def dry_deploy(_bundle_info, _root, **_kw):
        return {"deployed_files": [], "deployed_file_hashes": {}, "hook_config_files": configs}

    policy = SimpleNamespace(
        enforcement="block", unmanaged_files=UnmanagedFilesPolicy(action="deny")
    )
    logger = _Logger()

    with pytest.raises(InstallFailureAlreadyRendered):
        refuse_unmanaged_bundle_files(
            policy,
            functools.partial(dry_deploy, None, home),
            user_scope=True,
            logger=logger,
            dry_run=False,
        )

    assert configs == [".kiro/apm-hooks.json"]
    assert ".kiro/apm-hooks.json" in " ".join(logger.lines)
    assert sorted(p.name for p in home.rglob("*")) == [".kiro"]


def test_a_deny_refuses_the_hook_configs_planned_through_a_linked_user_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan follows a linked root as the writer does, so deny refuses those configs."""
    home = tmp_path / "home"
    home.mkdir()
    dotfiles = tmp_path / "dotfiles" / "cursor"
    dotfiles.mkdir(parents=True)
    (home / ".cursor").symlink_to(dotfiles, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    cursor = KNOWN_TARGETS["cursor"].for_scope(user_scope=True)
    configs = _planned_user_hook_configs(home, [cursor], frozenset())

    def dry_deploy(_bundle_info, _root, **_kw):
        return {"deployed_files": [], "deployed_file_hashes": {}, "hook_config_files": configs}

    policy = SimpleNamespace(
        enforcement="block", unmanaged_files=UnmanagedFilesPolicy(action="deny")
    )
    logger = _Logger()

    with pytest.raises(InstallFailureAlreadyRendered):
        refuse_unmanaged_bundle_files(
            policy,
            functools.partial(dry_deploy, None, home),
            user_scope=True,
            logger=logger,
            dry_run=False,
        )

    assert configs == [".cursor/hooks.json", ".cursor/apm-hooks.json"]
    assert list(dotfiles.iterdir()) == []


def test_a_configured_user_root_outside_home_that_the_bundle_creates_is_planned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent written into an absent CODEX_HOME outside HOME creates the hook root first."""
    home = tmp_path / "home"
    home.mkdir()
    codex_home = (tmp_path / "elsewhere" / "codex").resolve(strict=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    codex = KNOWN_TARGETS["codex"].for_scope(user_scope=True)
    root = Path(str(codex.root_dir))
    deployed = [(root / "agents" / "reviewer.toml").as_posix()]

    configs = _planned_user_hook_configs(home, [codex], created_roots(deployed, home))

    assert configs == [f"{root.as_posix()}/hooks.json", f"{root.as_posix()}/apm-hooks.json"]
    assert not codex_home.exists()
    assert _planned_user_hook_configs(home, [codex], frozenset()) == []


@pytest.mark.skipif(os.name != "nt", reason="only Windows paths are case-insensitive")
def test_a_created_outside_home_root_spelled_in_another_case_is_planned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record whose drive letter differs in case from CODEX_HOME names the same root."""
    home = tmp_path / "home"
    home.mkdir()
    codex_home = (tmp_path / "elsewhere" / "codex").resolve(strict=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    codex = KNOWN_TARGETS["codex"].for_scope(user_scope=True)
    root = Path(str(codex.root_dir))
    record = str(root / "agents" / "reviewer.toml")
    other_case = record[0].swapcase() + record[1:]

    configs = _planned_user_hook_configs(home, [codex], created_roots([other_case], home))

    assert configs == [f"{root.as_posix()}/hooks.json", f"{root.as_posix()}/apm-hooks.json"]


def _packed_plugin(root: Path, script: bytes) -> Path:
    import hashlib

    from apm_cli.utils.yaml_io import dump_yaml

    bundle = root / "hk"
    (bundle / "hooks").mkdir(parents=True)
    (bundle / "plugin.json").write_text('{"name": "hk"}', encoding="ascii")
    (bundle / "hooks" / "hk.sh").write_bytes(script)
    digest = hashlib.sha256(script).hexdigest()
    lock = {"lockfile_version": "1", "pack": {"bundle_files": {"hooks/hk.sh": digest}}}
    dump_yaml(lock, bundle / "apm.lock.yaml")
    return bundle


def test_each_install_run_judges_a_declared_bundle_afresh(tmp_path: Path) -> None:
    """Two runs in one process: content changed between them is refused by the second,
    and a lockless bundle meets the second run's policy, not the first's."""
    from types import SimpleNamespace

    from apm_cli.install.bundle_admission import declared_bundle_refusal, use_run_policy

    bundle = _packed_plugin(tmp_path, b"#!/bin/sh\necho packed\n")
    use_run_policy(lambda: None)
    assert declared_bundle_refusal(bundle, warn=False) is None

    (bundle / "hooks" / "hk.sh").write_bytes(b"#!/bin/sh\necho Packed\n")
    use_run_policy(lambda: None)
    refusal = declared_bundle_refusal(bundle, warn=False)
    assert refusal is not None and refusal.startswith("Bundle integrity check failed:")

    (bundle / "apm.lock.yaml").unlink()
    use_run_policy(lambda: None)
    assert declared_bundle_refusal(bundle, warn=False) is None
    required = SimpleNamespace(
        security=SimpleNamespace(integrity=SimpleNamespace(require_hashes=True))
    )
    use_run_policy(lambda: required)
    refusal = declared_bundle_refusal(bundle, warn=False)
    assert refusal is not None and "requires integrity hashes" in refusal


def test_a_bundle_lock_with_a_malformed_pack_block_is_refused_by_name(tmp_path: Path) -> None:
    """``pack: broken`` is a refusal naming the bundle, never an uncaught error."""
    from apm_cli.install.bundle_admission import declared_bundle_refusal, use_run_policy

    bundle = _packed_plugin(tmp_path, b"#!/bin/sh\necho packed\n")
    (bundle / "apm.lock.yaml").write_text("lockfile_version: '1'\npack: broken\n", encoding="ascii")
    use_run_policy(lambda: None)

    refusal = declared_bundle_refusal(bundle, warn=False)

    assert refusal is not None, refusal
    assert refusal.startswith(f"Cannot read local bundle {bundle}: "), refusal
    assert "invalid 'pack' block" in refusal, refusal
