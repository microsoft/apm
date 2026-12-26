"""APMLifecycle: local policy.hash pins hash content with LF line endings (#8035).

PROMISE: P-LAW-outcome.status_matches_state -- a local policy file's
``policy.hash`` pin verifies content with line endings normalized to LF
(CRLF and CR become LF), while a raw-CRLF pin or wrong pin fails closed with
``hash_mismatch`` and explains LF normalization without suggesting a digest.
CELL: OP=policy-status SRC=file SCOPE=project GATE=org-policy-pinned NET=offline
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.policy.discovery import _fetch_from_url, _load_from_file
from apm_cli.policy.project_config import compute_policy_hash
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
_POLICY_CR = _POLICY_LF.replace(b"\n", b"\r")
_EXPECTED_HINT = (
    ". Local policy files are hashed with line endings normalized to LF; "
    "confirm the policy content is the approved version before changing policy.hash"
)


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

    for payload in (_POLICY_LF, _POLICY_CRLF, _POLICY_CR):
        policy.write_bytes(payload)
        ok = runner.run(argv, cwd=project, env=env)
        _assert_ascii(ok)
        assert ok.returncode == 0, _evidence(ok)
        assert json.loads(ok.stdout)["outcome"] == "found", _evidence(ok)

    policy.write_bytes(_POLICY_CRLF)
    manifest.write_text(
        f"name: consumer\nversion: 1.0.0\npolicy:\n  hash: {crlf_pin}\n",
        encoding="ascii",
    )
    raw_pin_result = runner.run(argv, cwd=project, env=env)
    _assert_ascii(raw_pin_result)
    raw_status = json.loads(raw_pin_result.stdout)
    assert raw_status["outcome"] == "hash_mismatch", _evidence(raw_pin_result)
    error_text = raw_status["error"]
    assert error_text.endswith(_EXPECTED_HINT), _evidence(raw_pin_result)
    added_hint = error_text.split(". Local policy files are hashed", 1)[1]
    assert "sha256:" not in added_hint, _evidence(raw_pin_result)
    assert lf_pin.removeprefix("sha256:") not in added_hint, _evidence(raw_pin_result)
    assert error_text.count(lf_pin) == 1, _evidence(raw_pin_result)

    wrong_pin = f"sha256:{'0' * 64}"
    manifest.write_text(
        f"name: consumer\nversion: 1.0.0\npolicy:\n  hash: {wrong_pin}\n",
        encoding="ascii",
    )
    wrong_result = runner.run(argv, cwd=project, env=env)
    _assert_ascii(wrong_result)
    wrong_status = json.loads(wrong_result.stdout)
    assert wrong_status["outcome"] == "hash_mismatch", _evidence(wrong_result)


@pytest.mark.parametrize("ending", [b"\n", b"\r\n", b"\r"], ids=["lf", "crlf", "cr"])
def test_local_file_hashes_lf_normalized_content_in_one_read(tmp_path: Path, ending: bytes) -> None:
    variant_bytes = _POLICY_LF.replace(b"\n", ending)
    lf_pin = f"sha256:{compute_policy_hash(_POLICY_LF)}"
    lf_path = tmp_path / "lf.yml"
    lf_path.write_bytes(_POLICY_LF)
    expected = _load_from_file(lf_path, expected_hash=lf_pin)
    assert expected.found and expected.policy is not None

    variant_path = tmp_path / "variant.yml"
    variant_path.write_bytes(variant_bytes)
    real_read_bytes = Path.read_bytes
    reads: list[Path] = []

    def counting_read_bytes(self: Path) -> bytes:
        if self == variant_path:
            reads.append(self)
        return real_read_bytes(self)

    with patch.object(Path, "read_bytes", counting_read_bytes):
        result = _load_from_file(variant_path, expected_hash=lf_pin)

    assert reads == [variant_path]
    assert variant_path.read_bytes() == variant_bytes
    assert result.found
    assert result.raw_bytes_hash == lf_pin
    assert result.policy == expected.policy


@patch("apm_cli.utils.http_credentials.CredentialScopedSession.request")
def test_url_source_mismatch_omits_lf_hint(mock_request: MagicMock, tmp_path: Path) -> None:
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = _POLICY_CRLF.decode("utf-8")
    mock_request.return_value = mock_resp

    lf_pin = f"sha256:{compute_policy_hash(_POLICY_LF)}"
    result = _fetch_from_url(
        "https://example.com/apm-policy.yml",
        tmp_path,
        no_cache=True,
        expected_hash=lf_pin,
    )

    assert result.outcome == "hash_mismatch"
    assert "Local policy files are hashed" not in (result.error or "")
    assert "normalized to LF" not in (result.error or "")
    assert not list(tmp_path.glob("apm-policy*"))
