"""The Windows admin policy file: its location and its trust (#3703 slice 2, #6724 review).

PROMISE: the machine policy path comes from the ProgramData known folder, never
from the user-controlled PROGRAMDATA variable, and a file only an administrator
can change is the only one trusted: its owner is SYSTEM, Administrators or
TrustedInstaller (or the current user, for the test seam) and no other account
may write, delete or re-permission it. A check that cannot complete refuses.
"""

from __future__ import annotations

import os
import sys
import types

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


@pytest.mark.parametrize("problem", ["not owned by an administrator", None])
def test_the_trusted_reader_refuses_what_the_windows_check_refuses(
    monkeypatch, tmp_path, problem
) -> None:
    """read_trusted asks the Windows owner and ACL check about the open file and
    refuses with its reason; a file it accepts is read (#6724 threads 2 and 3)."""
    from apm_cli.policy import admin_windows

    policy = tmp_path / "policy.yml"
    policy.write_bytes(b"dependencies: {}\n")
    asked = []
    owner = ADMINS if problem is None else ALICE

    def security_of(fd: int):
        asked.append(os.fstat(fd).st_ino)
        return owner, [admin_windows.Ace(*ace) for ace in _standard()]

    # Only the security API read is replaced; the trust decision runs for real.
    monkeypatch.setattr(admin_windows, "security_of_fd", security_of)

    class _WindowsOs(types.ModuleType):
        name = "nt"

        def __getattr__(self, attr: str):
            return getattr(os, attr)

    # Only the reader sees Windows; pathlib keeps building this host's paths.
    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))
    if problem is None:
        assert admin_source.read_trusted(policy, system=True) == b"dependencies: {}\n"
    else:
        with pytest.raises(admin_source.AdminPolicyRefused, match="not owned by an administrator"):
            admin_source.read_trusted(policy, system=True)
    assert asked == [policy.stat().st_ino]
