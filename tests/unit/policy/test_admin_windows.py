"""The Windows admin policy file: its location and its trust (#3703 slice 2, #6724 review).

PROMISE: the machine policy path comes from the ProgramData known folder, never
from the user-controlled PROGRAMDATA variable, and a file only an administrator
can change is the only one trusted: its owner is SYSTEM, Administrators or
TrustedInstaller (or the current user, for the test seam) and no other account
may write, delete or re-permission it. A check that cannot complete refuses.
"""

from __future__ import annotations

import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from apm_cli.policy import admin_source

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-trust-policy-outcome"),
]


def test_the_windows_system_path_ignores_the_programdata_variable(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "user-controlled"))

    path = admin_source.system_admin_policy_path()

    assert str(tmp_path) not in str(path), path
    assert path.parts[-2:] == ("apm", "policy.yml"), path


SYSTEM = "S-1-5-18"
ADMINS = "S-1-5-32-544"
USERS = "S-1-5-32-545"
EVERYONE = "S-1-1-0"
ALICE = "S-1-5-21-1-2-3-1001"
FULL = 0x1F01FF
READ = 0x120089


def _ace(sid, mask, kind="allow", inherit_only=False):
    return (kind, mask, sid, inherit_only)


def _standard(*extra):
    return [_ace(SYSTEM, FULL), _ace(ADMINS, FULL), _ace(USERS, READ), *extra]


@pytest.mark.parametrize(
    ("owner", "aces", "system", "refused"),
    [
        pytest.param(ADMINS, _standard(), True, None, id="admin-owned-standard-acl"),
        pytest.param(SYSTEM, _standard(), True, None, id="system-owned"),
        pytest.param(ALICE, _standard(), True, "not owned", id="user-owned-system-file"),
        pytest.param(ALICE, _standard(_ace(ALICE, FULL)), False, None, id="seam-owned-by-user"),
        pytest.param(ADMINS, _standard(_ace(USERS, 0x2)), True, "writable", id="users-write-data"),
        pytest.param(
            ADMINS, _standard(_ace(EVERYONE, 0x10000000)), True, "writable", id="generic-all"
        ),
        pytest.param(ADMINS, _standard(_ace(USERS, 0x10000)), True, "writable", id="users-delete"),
        pytest.param(
            ADMINS, _standard(_ace(USERS, 0x40000)), True, "writable", id="users-write-dac"
        ),
        pytest.param(
            ADMINS, _standard(_ace(USERS, FULL, inherit_only=True)), True, None, id="inherit-only"
        ),
        pytest.param(ADMINS, _standard(_ace(USERS, FULL, kind="deny")), True, None, id="deny-ace"),
        pytest.param(ADMINS, None, True, "no access control list", id="null-dacl"),
        pytest.param(
            ADMINS,
            _standard(_ace(None, 0, kind="other")),
            True,
            "cannot be checked",
            id="unknown-ace",
        ),
        pytest.param(
            ALICE, _standard(_ace(ALICE, FULL)), True, "not owned", id="user-acl-system-file"
        ),
    ],
)
def test_only_a_file_no_other_account_can_change_is_trusted(owner, aces, system, refused) -> None:
    from apm_cli.policy.admin_windows import Ace, trust_problem

    entries = None if aces is None else [Ace(*ace) for ace in aces]
    problem = trust_problem(owner, entries, system=system, user=ALICE)

    if refused is None:
        assert problem is None, problem
    else:
        assert problem is not None and refused in problem, problem


_WINDOWS = pytest.mark.skipif(os.name != "nt", reason="the Windows security API")


@pytest.mark.windows_compat
@_WINDOWS
def test_the_known_folder_is_the_real_programdata(monkeypatch, tmp_path) -> None:
    from apm_cli.policy.admin_windows import program_data_dir

    real = program_data_dir()
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path))
    assert program_data_dir() == real and real.is_dir() and str(tmp_path) not in str(real)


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


@pytest.mark.parametrize("problem", ["is writable by S-1-1-0", None])
def test_the_trusted_reader_refuses_what_the_windows_check_refuses(
    monkeypatch, tmp_path, problem
) -> None:
    """read_trusted asks the Windows owner and ACL check about the open file and
    refuses with its reason; a file it accepts is read (#6724 threads 2 and 3)."""
    from apm_cli.policy import admin_windows

    policy = tmp_path / "policy.yml"
    policy.write_bytes(b"dependencies: {}\n")
    asked = []

    def check(fd: int, *, system: bool) -> str | None:
        asked.append((os.fstat(fd).st_ino, system))
        return problem

    class _WindowsOs(types.ModuleType):
        name = "nt"

        def __getattr__(self, attr: str):
            return getattr(os, attr)

    monkeypatch.setattr(admin_windows, "trusted_file_problem", check)
    # Only the reader sees Windows; pathlib keeps building this host's paths.
    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))
    if problem is None:
        assert admin_source.read_trusted(policy, system=True) == b"dependencies: {}\n"
    else:
        with pytest.raises(admin_source.AdminPolicyRefused, match="writable by S-1-1-0"):
            admin_source.read_trusted(policy, system=True)
    assert asked == [(policy.stat().st_ino, True)]
