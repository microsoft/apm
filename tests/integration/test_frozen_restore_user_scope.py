"""The frozen restore tip at user scope (-g) runs as printed under CI (RA-020, #6680).

A deployed user-scope skill is edited and the edit recorded as its hash in the
user lock and this machine's receipts (a dotfiles repo carrying both). Under
CI=true 'apm install -g' runs frozen, refuses, and prints the restore for the
user scope: 'apm install --no-frozen -g', with nothing to commit (RA-049).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
    pytest.mark.skipif(not os.environ.get("APM_E2E_TESTS"), reason="drives the apm CLI"),
]

_SKILL = b"---\nname: review\ndescription: Review\n---\nUse review.\n"
_DEPLOYED = ".claude/skills/review/SKILL.md"


def _evidence(result: CommandResult) -> str:
    return f"command={result.command!r}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _record_as_deployed(config_root: Path, deployed: Path) -> None:
    """Record *deployed*'s current bytes in the user lock and every receipt that names it."""
    digest = compute_file_hash(deployed)
    lock_path = config_root / "apm.lock.yaml"
    data = load_yaml(lock_path)
    found = 0
    for row in data.get("dependencies") or []:
        hashes = row.get("deployed_file_hashes") or {}
        for key in [k for k in hashes if k.endswith(_DEPLOYED)]:
            hashes[key], found = digest, found + 1
    for row in data.get("deployments") or []:
        if str(row.get("value", "")).endswith(_DEPLOYED):
            row["content_hash"], found = digest, found + 1
    assert found, data
    dump_yaml(data, lock_path)
    for receipt in config_root.glob("deployment-receipts/*.json"):
        state = json.loads(receipt.read_text(encoding="utf-8"))
        for record in state.get("records") or []:
            if str(record.get("value", "")).endswith(_DEPLOYED):
                record["content_hash"] = digest
        receipt.write_text(json.dumps(state, indent=2), encoding="utf-8")


def test_the_user_scope_frozen_restore_runs_as_printed_under_ci(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Under CI a frozen 'apm install -g' meets a recorded edit: the tip names
    'apm install --no-frozen -g' (no commit step at user scope), which, run as printed
    after the file is moved aside, restores the package bytes; the audit is then clean."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "u", base_env=dict(os.environ))
    source = isolated.home / "src" / "review"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(_SKILL)
    isolated.config_root.mkdir(parents=True, exist_ok=True)
    (isolated.config_root / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ~/src/review\n",
        encoding="ascii",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    env = {**isolated.subprocess_env(), "CI": "false"}
    installed = runner.run(("install", "-g", "--no-policy"), cwd=isolated.work_root, env=env)
    assert installed.returncode == 0, _evidence(installed)
    deployed = isolated.home / _DEPLOYED
    assert deployed.read_bytes() == _SKILL, _evidence(installed)
    deployed.write_bytes(_SKILL + b"A committed note.\n")
    _record_as_deployed(isolated.config_root, deployed)
    env = {**env, "CI": "true"}

    frozen = runner.run(("install", "-g", "--no-policy"), cwd=isolated.work_root, env=env)

    said = " ".join((frozen.stdout + frozen.stderr).split())
    assert frozen.returncode == 1, _evidence(frozen)
    printed = re.search(r"move the listed files aside, then run '([^']+)'", said)
    assert printed is not None, said
    assert shlex.split(printed.group(1)) == ["apm", "install", "--no-frozen", "-g"], said
    assert "commit the result" not in said, said
    aside = tmp_path / "aside"
    aside.mkdir()
    shutil.move(str(deployed), str(aside / deployed.name))  # the remedy, as printed
    restored = runner.run(tuple(shlex.split(printed.group(1))[1:]), cwd=isolated.work_root, env=env)
    assert restored.returncode == 0, _evidence(restored)
    assert deployed.read_bytes() == _SKILL
    clean = runner.run(("audit", "-g", "--ci"), cwd=isolated.work_root, env=env)
    assert clean.returncode == 0, _evidence(clean)
