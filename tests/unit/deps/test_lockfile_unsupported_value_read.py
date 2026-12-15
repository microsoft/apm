"""Reading a lockfile that holds a value only a newer APM writes (#5789).

``LockFile.read`` refuses the file, names it, keeps the offending field and
raw value on the error, and leaves the file's bytes as they were.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.host_providers import accepted_host_types
from apm_cli.deps.lockfile import LockFile, UnsupportedLockfileValueError

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-lockfile-generator-compatibility"),
]


@pytest.mark.parametrize(
    ("field_name", "raw", "supported"),
    [
        ("exec_status", " Retired ", "absent, denied, deployed, gated_pending_approval"),
        ("host_type", " Sourcehut ", ", ".join(sorted(accepted_host_types()))),
    ],
)
def test_reading_an_unsupported_value_names_the_file_field_and_value(
    tmp_path: Path, field_name: str, raw: str, supported: str
) -> None:
    lock_path = tmp_path / "apm.lock.yaml"
    original = (
        f"lockfile_version: '1'\ndependencies:\n- repo_url: acme/example\n  {field_name}: '{raw}'\n"
    )
    lock_path.write_text(original, encoding="utf-8")

    with pytest.raises(UnsupportedLockfileValueError) as read_info:
        LockFile.read(lock_path)

    assert str(read_info.value) == (
        f"Invalid lockfile at {lock_path}: Unsupported lockfile {field_name}: {raw}. "
        f"Supported values: {supported}"
    )
    assert (read_info.value.field, read_info.value.value) == (field_name, raw)
    assert lock_path.read_text(encoding="utf-8") == original
