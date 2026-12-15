"""Content identity of an opened policy file (#6475)."""

from __future__ import annotations

import pytest

from apm_cli.policy import opened_files
from apm_cli.policy._cache_verify import MAX_CACHE_FILE_BYTES

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-replay.equals_full_run")]


def test_a_policy_file_over_the_cap_is_never_replayable(tmp_path) -> None:
    """An oversized file gets no identity a later run repeats, so it is re-checked."""
    policy = tmp_path / "apm-policy.yml"
    policy.write_bytes(b"#" * (MAX_CACHE_FILE_BYTES + 1))

    assert opened_files.content_identity(policy) != opened_files.content_identity(policy)


def test_a_policy_file_at_the_cap_keeps_one_content_identity(tmp_path) -> None:
    policy = tmp_path / "apm-policy.yml"
    policy.write_bytes(b"#" * MAX_CACHE_FILE_BYTES)

    first = opened_files.content_identity(policy)

    assert first == opened_files.content_identity(policy)
    assert len(first) == 64
