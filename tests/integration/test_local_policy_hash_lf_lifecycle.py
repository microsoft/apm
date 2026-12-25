"""APMLifecycle: local policy.hash pins hash content with LF line endings (#8035).

PROMISE: P-LAW-outcome.status_matches_state -- a local policy file's
``policy.hash`` pin verifies content with line endings normalized to LF
(CRLF and CR become LF), while a raw-CRLF pin or wrong pin fails closed with
``hash_mismatch`` and names the LF pin when CR bytes are present.
CELL: OP=policy-status SRC=file SCOPE=project GATE=org-policy-pinned NET=offline
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_POLICY_LF = b"name: org\nversion: 1.0.0\nenforcement: block\ndependencies:\n  deny: [evil/*]\n"
_POLICY_CRLF = _POLICY_LF.replace(b"\n", b"\r\n")


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _assert_ascii(result: CommandResult) -> None:
    assert result.stdout.isascii(), _evidence(result)
    assert result.stderr.isascii(), _evidence(result)


def test_local_policy_hash_accepts_lf_and_crlf_with_lf_pin(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    project = isolated.work_root / "consumer"
    project.mkdir()
    lf_pin = f"sha256:{hashlib.sha256(_POLICY_LF).hexdigest()}"
    crlf_pin = f"sha256:{hashlib.sha256(_POLICY_CRLF).hexdigest()}"
    policy = project / "apm-policy.yml"
    manifest = project / "apm.yml"
    manifest.write_text(
        f"name: consumer\nversion: 1.0.0\npolicy:\n  hash: {lf_pin}\n",
        encoding="ascii",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=60)
    argv = ("policy", "status", "--policy-source", str(policy), "--json")

    policy.write_bytes(_POLICY_LF)
    lf_result = runner.run(argv, cwd=project, env=env)
    _assert_ascii(lf_result)
    assert lf_result.returncode == 0, _evidence(lf_result)
    assert json.loads(lf_result.stdout)["outcome"] == "found", _evidence(lf_result)

    policy.write_bytes(_POLICY_CRLF)
    crlf_result = runner.run(argv, cwd=project, env=env)
    _assert_ascii(crlf_result)
    assert crlf_result.returncode == 0, _evidence(crlf_result)
    assert json.loads(crlf_result.stdout)["outcome"] == "found", _evidence(crlf_result)

    manifest.write_text(
        f"name: consumer\nversion: 1.0.0\npolicy:\n  hash: {crlf_pin}\n",
        encoding="ascii",
    )
    raw_pin_result = runner.run(argv, cwd=project, env=env)
    _assert_ascii(raw_pin_result)
    raw_status = json.loads(raw_pin_result.stdout)
    assert raw_status["outcome"] == "hash_mismatch", _evidence(raw_pin_result)
    assert "Local policy files are hashed with LF line endings" in raw_status["error"], _evidence(
        raw_pin_result
    )
    assert lf_pin in raw_status["error"], _evidence(raw_pin_result)

    wrong_pin = f"sha256:{'0' * 64}"
    manifest.write_text(
        f"name: consumer\nversion: 1.0.0\npolicy:\n  hash: {wrong_pin}\n",
        encoding="ascii",
    )
    wrong_result = runner.run(argv, cwd=project, env=env)
    _assert_ascii(wrong_result)
    wrong_status = json.loads(wrong_result.stdout)
    assert wrong_status["outcome"] == "hash_mismatch", _evidence(wrong_result)
