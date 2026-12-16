"""A Windows admin policy file another account can change is refused (#3703 slice 2,
#6724 review threads 2 and 3).

PROMISE: on Windows only a file SYSTEM, Administrators or TrustedInstaller owns
(or the current user, for the test seam), which no other account may write, is
trusted as an admin policy file. The cells read a real file's owner and DACL
through the Windows security API after setting them with icacls.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-trust-policy-outcome"),
]

_WINDOWS = pytest.mark.skipif(os.name != "nt", reason="the Windows security API")


def _icacls(path: Path, *args: str) -> None:
    subprocess.run(["icacls", str(path), *args], check=True, capture_output=True)


def _owned_by_me(tmp_path: Path) -> Path:
    """A policy file the current user owns, with only SYSTEM, Administrators and the
    user allowed: what the runner's temp folder grants never leaks into the cell."""
    user = os.environ["USERNAME"]
    policy = tmp_path / "policy.yml"
    policy.write_text("dependencies: {}\n", encoding="utf-8")
    _icacls(policy, "/setowner", user)
    _icacls(policy, "/inheritance:r", "/grant:r", f"{user}:F", "*S-1-5-18:F", "*S-1-5-32-544:F")
    return policy


@pytest.mark.windows_compat
@_WINDOWS
def test_a_file_another_account_can_write_is_refused(tmp_path) -> None:
    from apm_cli.policy.admin_windows import trusted_file_problem

    policy = _owned_by_me(tmp_path)
    with policy.open("rb") as handle:
        assert trusted_file_problem(handle.fileno(), system=False) is None
    _icacls(policy, "/grant", "*S-1-1-0:(W)")
    with policy.open("rb") as handle:
        problem = trusted_file_problem(handle.fileno(), system=False)
    assert problem is not None and "writable" in problem, problem


@pytest.mark.windows_compat
@_WINDOWS
def test_a_system_file_a_standard_user_owns_is_refused(tmp_path) -> None:
    from apm_cli.policy.admin_windows import trusted_file_problem

    with _owned_by_me(tmp_path).open("rb") as handle:
        problem = trusted_file_problem(handle.fileno(), system=True)
    assert problem is not None and "not owned" in problem, problem


@pytest.mark.windows_compat
@_WINDOWS
def test_a_folder_a_standard_user_owns_is_refused_above_the_system_file(tmp_path) -> None:
    """#6724 QL fold 2: a squatted %ProgramData%\\apm (owned by a user) is refused."""
    from apm_cli.policy.admin_windows import security_of_path, trust_problem

    folder = tmp_path / "apm"
    folder.mkdir()
    _icacls(folder, "/setowner", os.environ["USERNAME"])
    owner, aces = security_of_path(folder)

    problem = trust_problem(owner, aces, system=True, user=None, directory=True)

    assert problem is not None and "not owned" in problem, problem
    assert folder.is_dir() and not any(folder.iterdir())  # the check only reads


@pytest.mark.windows_compat
@_WINDOWS
def test_the_real_programdata_root_is_admin_only() -> None:
    from apm_cli.policy.admin_windows import program_data_dir, security_of_path, trust_problem

    root = program_data_dir()
    owner, aces = security_of_path(root)

    assert root.is_dir(), root
    assert trust_problem(owner, aces, system=True, user=None, directory=True) is None
