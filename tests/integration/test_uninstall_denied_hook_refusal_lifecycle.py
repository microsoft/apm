"""Installed-CLI contract: refusing to uninstall a denied package's hook file.

When an uninstall refuses a hook file of a package whose hooks are denied, no
install can re-prove that file, so the refusal prints the one step that works:
remove the listed files, then rerun the same uninstall. An edited file is never
deleted by APM.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.yaml_io import load_yaml
from tests.integration.test_executables_deny_retires_hooks_lifecycle import (
    _SCRIPT,
    _exec_status,
    _live_hook_files,
    _receiptless_consumer,
)
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I3"),
]

_DENIED_REMEDY = (
    "Any hook in a listed file may still run while the file stays where it is. APM cannot "
    "prove it wrote every listed file while the package's hooks are denied. Move each listed "
    "file to another folder, or delete it if it holds none of your edits, then run "
    "'apm uninstall ../hooky' to finish the uninstall."
)


def _recorded_denied_consumer(
    tmp_path: Path, apm_binary_path: Path
) -> tuple[IsolatedApmEnvironment, Path, object, Path]:
    """A hook config an older APM wrote: the lock records its bytes, no render matches."""
    isolated, project, apm = _receiptless_consumer(tmp_path, apm_binary_path, inline=False)
    (config,) = (project / ".github" / "hooks").glob("*.json")
    older = json.dumps(json.loads(config.read_text(encoding="utf-8")), indent=4) + "\n"
    assert older != config.read_text(encoding="utf-8")
    config.write_text(older, encoding="ascii")
    lock_path = project / "apm.lock.yaml"
    lock = LockFile.read(lock_path)
    assert lock is not None
    (dependency,) = lock.dependencies.values()
    relative = config.relative_to(project).as_posix()
    dependency.deployed_file_hashes[relative] = compute_file_hash(config)
    DeploymentLedgerCodec.refresh_from_legacy(lock)
    lock.write(lock_path)
    apm("deny", "../hooky")
    kept = apm("install", "--no-policy")
    assert config.read_bytes() == older.encode("ascii"), kept
    assert _exec_status(project) == "denied"
    return isolated, project, apm, config


@pytest.mark.parametrize("way", ["delete", "move"])
def test_a_kept_denied_hook_uninstalls_by_the_printed_step(
    tmp_path: Path, apm_binary_path: Path, way: str
) -> None:
    """The refusal for a denied hook file prints only a step that works, as printed."""
    isolated, project, apm, _config = _recorded_denied_consumer(tmp_path, apm_binary_path)
    aside = isolated.work_root / "aside"
    aside.mkdir()

    refused = apm("uninstall", "../hooky", expect=1)

    assert _DENIED_REMEDY in refused, refused
    assert "re-establish deployment evidence" not in refused, refused
    assert "If the source is unreachable" not in refused, refused
    assert "apm install" not in refused, refused
    listed = re.findall(r"\[x\] - (\S+): ", refused)
    assert listed, refused
    moved = {}
    for claim in listed:
        if way == "delete":
            (project / claim).unlink()
        else:
            moved[aside / Path(claim).name] = (project / claim).read_bytes()
            (project / claim).rename(aside / Path(claim).name)
    (command,) = re.findall(r"then run '(apm uninstall [^']*)' to finish", refused)
    done = apm(*shlex.split(command)[1:])

    assert "../hooky" not in json.dumps(load_yaml(project / "apm.yml")["dependencies"]), done
    lock = LockFile.read(project / "apm.lock.yaml")
    assert lock is None or not lock.dependencies, done
    assert _live_hook_files(project, inline=False) == [], done
    assert not (isolated.work_root / "hook-ran").exists()
    assert {path: path.read_bytes() for path in moved} == moved


def test_an_edited_denied_hook_file_is_never_deleted_by_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    _isolated, project, apm, config = _recorded_denied_consumer(tmp_path, apm_binary_path)
    edited = config.read_text(encoding="utf-8").replace(_SCRIPT, "user-guard.sh")
    assert edited != config.read_text(encoding="utf-8")
    config.write_text(edited, encoding="utf-8")
    relative = config.relative_to(project).as_posix()

    refused = apm("uninstall", "../hooky", expect=1)
    assert f"{relative}: " in refused, refused
    assert config.read_text(encoding="utf-8") == edited

    trusted = apm("uninstall", "../hooky", "--trust-lockfile", expect=1)

    assert relative in trusted, trusted
    assert config.read_text(encoding="utf-8") == edited
