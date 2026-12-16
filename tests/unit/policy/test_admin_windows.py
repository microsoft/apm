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

    # Only the security API reads are replaced; the trust decision runs for real.
    monkeypatch.setattr(admin_windows, "security_of_fd", security_of)
    folders = (SYSTEM, [admin_windows.Ace(*ace) for ace in _standard()])
    monkeypatch.setattr(admin_windows, "known_program_data", lambda: str(tmp_path))
    monkeypatch.setattr(admin_windows, "security_of_path", lambda path: folders)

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


# The folders above the system file (#6724 QL fold 2): a user who squats
# %ProgramData%\apm, or may delete in it, could remove the admin's file.
_DIR_CASES = {
    "admin-owned": (ADMINS, _standard(_ace(USERS, 0x6)), None),
    "user-squatted": (ALICE, _standard(_ace(ALICE, FULL)), "not owned"),
    "users-delete-child": (ADMINS, _standard(_ace(USERS, 0x40)), "writable"),
    "users-delete": (ADMINS, _standard(_ace(USERS, 0x10000)), "writable"),
    "users-write-dac": (ADMINS, _standard(_ace(USERS, 0x40000)), "writable"),
    "users-take-ownership": (ADMINS, _standard(_ace(USERS, 0x80000)), "writable"),
}


@pytest.mark.parametrize("case", sorted(_DIR_CASES))
def test_only_a_folder_no_other_account_can_empty_is_trusted(case) -> None:
    from apm_cli.policy.admin_windows import Ace, trust_problem

    owner, aces, refused = _DIR_CASES[case]
    entries = [Ace(*ace) for ace in aces]
    problem = trust_problem(owner, entries, system=True, user=None, directory=True)

    if refused is None:
        assert problem is None, problem
    else:
        assert problem is not None and refused in problem, problem


def _programdata(monkeypatch, tmp_path, apm_case: str) -> Path:
    """A ProgramData root (SYSTEM-owned) and its apm folder, as the security API reports
    them; only the OS reads are replaced, every trust decision runs for real."""
    from apm_cli.policy import admin_windows

    root = tmp_path / "ProgramData"
    (root / "apm").mkdir(parents=True)
    owner, aces, _refused = _DIR_CASES[apm_case]
    facts = {
        root: (SYSTEM, [admin_windows.Ace(*ace) for ace in _standard()]),
        root / "apm": (owner, [admin_windows.Ace(*ace) for ace in aces]),
    }
    monkeypatch.setattr(admin_windows, "known_program_data", lambda: str(root))
    monkeypatch.setattr(admin_windows, "security_of_path", lambda path: facts[Path(path)])
    return root / "apm" / "policy.yml"


@pytest.mark.parametrize("case", ["user-squatted", "users-delete-child", "admin-owned"])
def test_every_folder_from_programdata_down_is_checked(monkeypatch, tmp_path, case) -> None:
    from apm_cli.policy.admin_windows import directory_chain_problem

    policy = _programdata(monkeypatch, tmp_path, case)

    failure = directory_chain_problem(policy)

    if case == "admin-owned":
        assert failure is None, failure
    else:
        assert failure is not None and failure[0] == policy.parent, failure
        assert _DIR_CASES[case][2] in failure[1], failure


class _WindowsOs(types.ModuleType):
    name = "nt"

    def __getattr__(self, attr: str):
        return getattr(os, attr)


def _admin_file_security(monkeypatch) -> None:
    """The opened admin file itself reads as admin-owned; only folders vary per cell."""
    from apm_cli.policy import admin_windows

    facts = (ADMINS, [admin_windows.Ace(*ace) for ace in _standard()])
    monkeypatch.setattr(admin_windows, "security_of_fd", lambda fd: facts)


def test_a_squatted_folder_without_a_policy_file_warns_once_and_reads_absent(
    monkeypatch, tmp_path, capsys
) -> None:
    """QL refinement: no working admin policy can live in a squatted folder, so with no
    file there one [!] names it and the layer is absent (no cross-user denial of service)."""
    policy = _programdata(monkeypatch, tmp_path, "user-squatted")
    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv(admin_source.SEAM_ENV, raising=False)

    for _ in range(2):
        with pytest.raises(admin_source.AdminFileAbsent):
            admin_source.read_trusted(policy, system=True)
    # The layer is absent: nothing applies and nothing is required, so commands proceed.
    assert admin_source.system_admin_policy_path() == policy
    assert admin_source.admin_policy_files() == []
    assert admin_source.required_admin_file() is None

    said = capsys.readouterr().out
    notices = [line for line in said.splitlines() if "is not admin-controlled" in line]
    assert len(notices) == 1, said
    assert "[!]" in notices[0] and str(policy.parent) in notices[0], notices
    assert "ask an administrator to remove or re-own it" in notices[0], notices


def test_a_policy_file_in_a_squatted_folder_is_refused(monkeypatch, tmp_path) -> None:
    policy = _programdata(monkeypatch, tmp_path, "user-squatted")
    policy.write_bytes(b"dependencies: {}\n")
    _admin_file_security(monkeypatch)
    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))

    with pytest.raises(admin_source.AdminPolicyRefused, match="not owned"):
        admin_source.read_trusted(policy, system=True)


def test_a_policy_file_in_admin_folders_is_read(monkeypatch, tmp_path) -> None:
    policy = _programdata(monkeypatch, tmp_path, "admin-owned")
    policy.write_bytes(b"dependencies: {}\n")
    _admin_file_security(monkeypatch)
    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))

    assert admin_source.read_trusted(policy, system=True) == b"dependencies: {}\n"


def test_an_absent_system_file_under_admin_folders_stays_absent(monkeypatch, tmp_path) -> None:
    policy = _programdata(monkeypatch, tmp_path, "admin-owned")
    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))

    with pytest.raises(admin_source.AdminFileAbsent):
        admin_source.read_trusted(policy, system=True)


def _admin_root(monkeypatch, tmp_path, apm_security):
    """An admin-only ProgramData root; *apm_security* answers for its apm folder."""
    from apm_cli.policy import admin_windows

    root = tmp_path / "ProgramData"
    root.mkdir()
    admin_root = (SYSTEM, [admin_windows.Ace(*ace) for ace in _standard()])

    def security_of(path):
        return admin_root if Path(path) == root else apm_security(Path(path))

    monkeypatch.setattr(admin_windows, "known_program_data", lambda: str(root))
    monkeypatch.setattr(admin_windows, "security_of_path", security_of)
    return root / "apm" / "policy.yml"


def test_an_existing_folder_whose_security_cannot_be_read_is_refused(monkeypatch, tmp_path) -> None:
    """L1 #6724 B: a policy file under a folder that exists but cannot be checked is
    refused, never honoured."""

    def unreadable(path: Path):
        raise OSError(5, "Access is denied")

    policy = _admin_root(monkeypatch, tmp_path, unreadable)
    policy.parent.mkdir()
    policy.write_bytes(b"dependencies: {}\n")
    _admin_file_security(monkeypatch)
    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))

    with pytest.raises(admin_source.AdminPolicyRefused, match="cannot have its owner"):
        admin_source.read_trusted(policy, system=True)


_POSIX_LINK = pytest.mark.skipif(os.name == "nt", reason="a POSIX symlink stands in for a junction")


@_POSIX_LINK
def test_a_link_in_the_folder_chain_is_refused(monkeypatch, tmp_path) -> None:
    """L1 #6724 B: a link (or junction) above the file is refused by the real security
    read, never followed."""
    from apm_cli.policy import _win_security

    policy = _admin_root(monkeypatch, tmp_path, _win_security.security_of_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "policy.yml").write_bytes(b"dependencies: {}\n")
    policy.parent.symlink_to(elsewhere, target_is_directory=True)
    _admin_file_security(monkeypatch)
    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))

    with pytest.raises(admin_source.AdminPolicyRefused, match="a link or junction"):
        admin_source.read_trusted(policy, system=True)


@_POSIX_LINK
def test_a_dangling_link_in_the_folder_chain_is_named_not_skipped(
    monkeypatch, tmp_path, capsys
) -> None:
    """A dangling link never ends the walk silently: it is checked, and with no file it
    is named once while the layer reads absent."""
    from apm_cli.policy import _win_security

    policy = _admin_root(monkeypatch, tmp_path, _win_security.security_of_path)
    policy.parent.symlink_to(tmp_path / "gone", target_is_directory=True)
    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))

    with pytest.raises(admin_source.AdminFileAbsent):
        admin_source.read_trusted(policy, system=True)
    said = capsys.readouterr().out
    assert said.count("is not admin-controlled") == 1 and "a link or junction" in said, said
