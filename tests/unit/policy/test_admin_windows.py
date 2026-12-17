"""The Windows admin policy file: its location and its trust (#3703 slice 2, #6724 review).

PROMISE: the machine policy path comes from the ProgramData known folder, never
from the user-controlled PROGRAMDATA variable, and a file only an administrator
can change is the only one trusted: its owner is SYSTEM, Administrators or
TrustedInstaller (or the current user, for the test seam) and no other account
may write, delete or re-permission it. A check that cannot complete refuses.
"""

from __future__ import annotations

import os
import stat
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
    from apm_cli.policy import admin_windows

    machine = tmp_path / "machine" / "ProgramData"
    # The known-folder call is the OS boundary: it answers on any host this test runs on.
    monkeypatch.setattr(admin_windows, "known_program_data", lambda: str(machine))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "user-controlled"))

    path = admin_source.system_admin_policy_path()

    assert path == machine / "apm" / "policy.yml", path
    assert "user-controlled" not in str(path), path


SYSTEM = "S-1-5-18"
ADMINS = "S-1-5-32-544"
USERS = "S-1-5-32-545"
EVERYONE = "S-1-1-0"
ALICE = "S-1-5-21-1-2-3-1001"
RUNNERADMIN = "S-1-5-21-1-2-3-500"
OWNER_RIGHTS = "S-1-3-4"
CREATOR_OWNER = "S-1-3-0"
CREATOR_GROUP = "S-1-3-1"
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
        pytest.param(
            ALICE, _standard(_ace(OWNER_RIGHTS, FULL)), False, None, id="seam-owner-rights"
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


@pytest.mark.parametrize("problem", ["writable by S-1-5-32-545", None])
def test_the_trusted_reader_refuses_what_the_windows_check_refuses(
    monkeypatch, tmp_path, problem
) -> None:
    """read_trusted asks the Windows owner and ACL check about the open file and
    refuses with its reason; a file it accepts is read (#6724 threads 2 and 3)."""
    from apm_cli.policy import admin_windows

    policy = tmp_path / "policy.yml"
    policy.write_bytes(b"dependencies: {}\n")
    asked = []
    extra = () if problem is None else (_ace(USERS, 0x2),)

    def security_of(fd: int):
        asked.append(os.fstat(fd).st_ino)
        return ADMINS, [admin_windows.Ace(*ace) for ace in _standard(*extra)]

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
    _as_windows(monkeypatch)
    if problem is None:
        assert admin_source.read_trusted(policy, system=True) == b"dependencies: {}\n"
    else:
        with pytest.raises(admin_source.AdminPolicyRefused, match="writable by S-1-5-32-545"):
            admin_source.read_trusted(policy, system=True)
    assert asked == [policy.stat().st_ino]


@pytest.mark.parametrize(
    ("owner", "trusted"),
    [
        pytest.param("S-1-5-21-1326781838-1725453237-3268527573-500", True, id="builtin-admin"),
        pytest.param("S-1-5-21-1-2-3-500", True, id="domain-admin"),
        pytest.param(ALICE, False, id="standard-user"),
        pytest.param("S-1-5-21-1-2-500", False, id="malformed-rid-500"),
        pytest.param("S-1-5-32-500", False, id="not-an-account-domain"),
    ],
)
def test_the_builtin_administrator_account_counts_as_an_administrator(owner, trusted) -> None:
    """#6724 Q2: a CI runner's runneradmin is the built-in Administrator (RID 500) and owns
    the folders it creates; it was refused as "writable by S-1-5-21-...-500", a false
    refusal on any machine where that account works with admin approval mode off. The
    one admin-SID owner counts it, as owner and in an access entry; a standard user, or a
    malformed RID-500 SID, is still refused."""
    from apm_cli.policy.admin_windows import Ace, trust_problem

    aces = [Ace(*ace) for ace in _standard(_ace(owner, FULL))]
    problem = trust_problem(owner, aces, system=True, user=None, directory=True)

    assert (problem is None) is trusted, problem


# The folders above the system file (#6724 QL fold 2): a user who squats
# %ProgramData%\apm, or may delete in it, could remove the admin's file.
_DIR_CASES = {
    "admin-owned": (ADMINS, _standard(_ace(USERS, 0x6)), None),
    "user-squatted": (ALICE, _standard(_ace(ALICE, FULL)), "not owned"),
    "users-delete-child": (ADMINS, _standard(_ace(USERS, 0x40)), "writable"),
    "users-delete": (ADMINS, _standard(_ace(USERS, 0x10000)), "writable"),
    "users-write-dac": (ADMINS, _standard(_ace(USERS, 0x40000)), "writable"),
    "users-take-ownership": (ADMINS, _standard(_ace(USERS, 0x80000)), "writable"),
    # The trust walk's side of the L1 advisory: an inherit-only grant never applies
    # to the folder itself (WRITE_DAC and WRITE_OWNER are the two cells above).
    "users-inherit-only-full": (ADMINS, _standard(_ace(USERS, FULL, inherit_only=True)), None),
    # QL ruling (#6724 Windows red): OWNER RIGHTS grants whoever owns the folder, so it is
    # judged as the owner. Python's mkdir(mode=0o700) gives a runneradmin-owned temp
    # folder exactly this entry; it was refused as "writable by S-1-3-4".
    "owner-rights-admin-owned": (ADMINS, _standard(_ace(OWNER_RIGHTS, FULL)), None),
    "owner-rights-runneradmin-owned": (RUNNERADMIN, [_ace(OWNER_RIGHTS, FULL)], None),
    "owner-rights-user-owned": (ALICE, _standard(_ace(OWNER_RIGHTS, FULL)), "not owned"),
    # CREATOR OWNER / CREATOR GROUP are inheritance placeholders that grant nothing on
    # the folder itself, inherit-only or not.
    "creator-owner-inherit-only": (
        ADMINS,
        _standard(_ace(CREATOR_OWNER, FULL, inherit_only=True)),
        None,
    ),
    "creator-owner-direct": (ADMINS, _standard(_ace(CREATOR_OWNER, FULL)), None),
    "creator-group-direct": (ADMINS, _standard(_ace(CREATOR_GROUP, FULL)), None),
    # Control: a real user SID that may delete the folder is still refused.
    "user-sid-delete": (ADMINS, _standard(_ace(ALICE, 0x10000)), "writable by " + ALICE),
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
    _as_windows(monkeypatch)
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


def test_an_unresolved_programdata_folder_refuses_the_machine_layer(monkeypatch, tmp_path) -> None:
    """#6835 Copilot (security): when the known-folder API cannot name ProgramData, the
    machine layer is refused, never read from a guessed C:\\ProgramData, so a required
    policy that lives elsewhere still fails closed and its bypass stays refused."""
    from apm_cli.policy import admin_windows

    def unavailable() -> str:
        raise OSError(-2147024894, "SHGetKnownFolderPath failed")

    monkeypatch.setattr(admin_windows, "known_program_data", unavailable)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv(admin_source.SEAM_ENV, raising=False)
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)

    layer = admin_source.required_admin_file()
    policy, failure = admin_source.discover_admin_layer(tmp_path, no_cache=True, cache_only=False)
    refusal = admin_source.refuse_disabled_under_required_admin(no_policy=True)

    assert layer is not None and layer.refused is not None, layer
    assert "known folder cannot be resolved" in layer.refused, layer
    assert policy is None and failure is not None, (policy, failure)
    assert refusal is not None and "could not be loaded (" in refusal, refusal
    assert "C:\\ProgramData" not in refusal, refusal
    # QL: the cause and the user's own remedy, never "ask an admin".
    assert "Restore the SYSTEMDRIVE and ALLUSERSPROFILE environment variables" in refusal, refusal
    assert "normal Windows session" in refusal and "Only an administrator" not in refusal, refusal
    # The failed-discovery route names the same cause and remedy (#6835, QL: both routes).
    from apm_cli.install.errors import PolicyViolationError
    from apm_cli.policy.outcome_routing import _block_on_explicit_source

    with pytest.raises(PolicyViolationError, match="known folder cannot be resolved") as blocked:
        _block_on_explicit_source(failure, logger=None, raise_blocking_errors=True)
    assert "Restore the SYSTEMDRIVE and ALLUSERSPROFILE" in str(blocked.value), blocked.value
    assert "Only an administrator" not in str(blocked.value), blocked.value


@pytest.mark.parametrize(
    "json_args",
    [["--json"], ["-o", "json"], ["--output", "json"], ["--output=json"], ["-ojson"]],
    ids=["--json", "-o json", "--output json", "--output=json", "-ojson"],
)
def test_policy_status_json_stays_parseable_while_an_admin_folder_is_ignored(
    json_args, monkeypatch, tmp_path
) -> None:
    """#6835 Copilot (data), guard: under every JSON argv shape the CLI routes console
    output to stderr (core/output_mode), so the ignored-folder notice never breaks the
    JSON document (QL: the attached short form too, after #6649's -oD lesson)."""
    import json

    from click.testing import CliRunner

    from apm_cli.cli import cli

    _programdata(monkeypatch, tmp_path, "user-squatted")
    _as_windows(monkeypatch)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv(admin_source.SEAM_ENV, raising=False)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli, ["policy", "status", *json_args])

    json.loads(result.stdout)
    assert "is not admin-controlled" in result.stderr, result.stderr
    assert "is not admin-controlled" not in result.stdout, result.stdout


@pytest.mark.parametrize(
    ("case", "outcome"),
    [
        pytest.param("user-squatted", "absent", id="squatted-absent-named"),
        pytest.param("users-delete-child", "refused", id="admin-folder-others-empty"),
        pytest.param("users-write-dac", "refused", id="admin-folder-others-repermission"),
    ],
)
def test_nothing_beneath_a_folder_another_account_controls_is_ever_opened(
    monkeypatch, tmp_path, capsys, case, outcome
) -> None:
    """#6724 Q1: an account that controls a folder could swap it for a junction to a
    share between the folder check and the leaf open, so nothing beneath it is opened.
    A folder a non-administrator owns (squatted) holds no admin policy: named once and
    absent, never a cross-user refusal. An administrator's folder another account may
    empty or re-permission refuses the layer, still unopened (fail closed). The swap
    itself is modelled by the opener: had it been called, it would follow the junction."""
    from apm_cli.policy import admin_windows

    policy = _programdata(monkeypatch, tmp_path, case)
    policy.write_bytes(b"dependencies: {}\n")
    _admin_file_security(monkeypatch)
    _as_windows(monkeypatch)
    opened = []
    monkeypatch.setattr(
        admin_windows, "open_no_reparse", lambda path: opened.append(path) or os.open(path, 0)
    )

    if outcome == "absent":
        with pytest.raises(admin_source.AdminFileAbsent):
            admin_source.read_trusted(policy, system=True)
        said = capsys.readouterr().out
        assert said.count("is not admin-controlled") == 1 and "not owned" in said, said
        assert "owned by a non-admin account, so the admin policy layer was skipped" in said
    else:
        with pytest.raises(admin_source.AdminPolicyRefused, match="writable"):
            admin_source.read_trusted(policy, system=True)
    assert opened == []


def test_a_policy_file_in_admin_folders_is_read(monkeypatch, tmp_path) -> None:
    policy = _programdata(monkeypatch, tmp_path, "admin-owned")
    policy.write_bytes(b"dependencies: {}\n")
    _admin_file_security(monkeypatch)
    _as_windows(monkeypatch)

    assert admin_source.read_trusted(policy, system=True) == b"dependencies: {}\n"


def test_an_absent_system_file_under_admin_folders_stays_absent(monkeypatch, tmp_path) -> None:
    policy = _programdata(monkeypatch, tmp_path, "admin-owned")
    _as_windows(monkeypatch)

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
    _as_windows(monkeypatch)

    with pytest.raises(admin_source.AdminPolicyRefused, match="cannot have its owner"):
        admin_source.read_trusted(policy, system=True)


_POSIX_LINK = pytest.mark.skipif(os.name == "nt", reason="a POSIX symlink stands in for a junction")


@_POSIX_LINK
@pytest.mark.parametrize("layer", ["system", "required"])
def test_a_folder_link_is_never_followed_and_nothing_below_it_is_opened(
    monkeypatch, tmp_path, capsys, layer
) -> None:
    """#6724 S2: a ProgramData\\apm link (to a share, or here a local folder holding a
    policy.yml) is found before the leaf opens, so nothing below it is ever opened: no
    outbound connection. No admin policy can live behind a link a user may have planted,
    so the layer is absent and the link named once (no cross-user denial of service).
    A file named on purpose (the seam, where absence refuses: [required]) is refused
    the same way, still opening nothing below the link (QL).
    Cost: one lstat per folder and no security read below the link; no leaf open."""
    from apm_cli.policy import _win_security, admin_windows

    policy = _admin_root(monkeypatch, tmp_path, _win_security.security_of_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "policy.yml").write_bytes(b"dependencies: {}\n")
    policy.parent.symlink_to(elsewhere, target_is_directory=True)
    _admin_file_security(monkeypatch)
    _as_windows(monkeypatch)
    opened = []
    monkeypatch.setattr(
        admin_windows, "open_no_reparse", lambda path: opened.append(path) or os.open(path, 0)
    )

    if layer == "required":
        with pytest.raises(admin_source.AdminPolicyRefused, match="a link or junction"):
            admin_source.read_trusted(policy, system=False)
    else:
        with pytest.raises(admin_source.AdminFileAbsent):
            admin_source.read_trusted(policy, system=True)

    assert opened == []
    said = capsys.readouterr().out
    named = 1 if layer == "system" else 0
    assert said.count("is not admin-controlled") == named, said
    assert ("a link or junction" in said) is (layer == "system"), said


@_POSIX_LINK
def test_a_dangling_link_in_the_folder_chain_is_named_not_skipped(
    monkeypatch, tmp_path, capsys
) -> None:
    """A dangling link never ends the walk silently: it is checked, and with no file it
    is named once while the layer reads absent."""
    from apm_cli.policy import _win_security

    policy = _admin_root(monkeypatch, tmp_path, _win_security.security_of_path)
    policy.parent.symlink_to(tmp_path / "gone", target_is_directory=True)
    _as_windows(monkeypatch)

    with pytest.raises(admin_source.AdminFileAbsent):
        admin_source.read_trusted(policy, system=True)
    said = capsys.readouterr().out
    assert said.count("is not admin-controlled") == 1 and "a link or junction" in said, said


def _as_windows(monkeypatch) -> None:
    """The reader sees Windows; only the OS leaf open is this host's plain open."""
    from apm_cli.policy import admin_windows

    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))
    monkeypatch.setattr(admin_windows, "open_no_reparse", lambda path: os.open(path, os.O_RDONLY))


# M2 (#6724 supply-chain review, QL owner rule): a policy file a non-administrator owns
# is never an admin policy, wherever it is: one [!] names it and its owner, and the
# layer is absent, so one user can never deny everyone else.
_INHERITED_PROGRAMDATA = _standard(_ace(USERS, 0x6), _ace("S-1-3-0", FULL, inherit_only=True))


def _user_file_security(monkeypatch) -> None:
    from apm_cli.policy import admin_windows

    facts = (ALICE, [admin_windows.Ace(*ace) for ace in _standard(_ace(ALICE, FULL))])
    monkeypatch.setattr(admin_windows, "security_of_fd", lambda fd: facts)


@pytest.mark.parametrize("folder", ["admin-inherited-users-add-file", "user-squatted"])
def test_a_policy_file_a_user_owns_warns_once_and_reads_absent(
    monkeypatch, tmp_path, capsys, folder
) -> None:
    case = "admin-owned" if folder.startswith("admin") else folder
    policy = _programdata(monkeypatch, tmp_path, case)
    policy.write_bytes(b"dependencies: {}\n")
    _user_file_security(monkeypatch)
    _as_windows(monkeypatch)

    for _ in range(2):
        with pytest.raises(admin_source.AdminFileAbsent):
            admin_source.read_trusted(policy, system=True)

    said = capsys.readouterr().out
    if folder == "user-squatted":
        # Q1: nothing beneath a squatted folder is opened; the folder is named instead.
        assert said.count("is not admin-controlled") == 1 and "not owned" in said, said
        return
    named = [line for line in said.splitlines() if "Ignored admin policy" in line]
    assert len(named) == 1, said
    assert "[!]" in named[0] and str(policy) in named[0] and f"owned by {ALICE}" in named[0]
    assert "Any rules it requires are not enforced" in said, said


def test_an_admin_folder_with_the_inherited_programdata_acl_is_trusted() -> None:
    from apm_cli.policy.admin_windows import Ace, trust_problem

    entries = [Ace(*ace) for ace in _INHERITED_PROGRAMDATA]
    assert trust_problem(ADMINS, entries, system=True, user=None, directory=True) is None


class _PosixOwners(types.ModuleType):
    """This host's os, with the owner the stat calls report replaced: every directory is
    root's and the policy file is *file_uid*'s (the os boundary, never the owner)."""

    def __init__(self, file_uid: int) -> None:
        super().__init__("os")
        self._file_uid = file_uid

    def __getattr__(self, attr: str):
        return getattr(os, attr)

    def _owned(self, info: os.stat_result) -> os.stat_result:
        uid = 0 if stat.S_ISDIR(info.st_mode) else self._file_uid
        fields = list(info[:10])
        fields[4] = uid
        return os.stat_result(fields)

    def fstat(self, fd: int) -> os.stat_result:
        return self._owned(os.fstat(fd))

    def lstat(self, path, *args, **kwargs) -> os.stat_result:
        return self._owned(os.lstat(path, *args, **kwargs))


_POSIX = pytest.mark.skipif(os.name == "nt", reason="POSIX file owners")


@_POSIX
@pytest.mark.parametrize("file_uid", [4242, 0], ids=["user-owned", "root-owned"])
def test_a_user_owned_file_in_a_root_only_chain_is_ignored_and_named(
    monkeypatch, tmp_path, capsys, file_uid
) -> None:
    """QL M2 scope ruling: a file a user owns is under that user's control wherever it
    sits, so it is ignored with one unconditional [!]; a root-owned twin is read."""
    folder = tmp_path / "etc-apm"
    folder.mkdir(mode=0o755)
    policy = folder / "policy.yml"
    policy.write_bytes(b"required: true\n")
    policy.chmod(0o644)
    for parent in (folder, *folder.parents):
        if (
            parent.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            and not parent.stat().st_mode & stat.S_ISVTX
        ):
            pytest.skip(f"{parent} is group or world writable on this host")
    monkeypatch.setattr(admin_source, "os", _PosixOwners(file_uid))

    if file_uid == 0:
        assert admin_source.read_trusted(policy, system=True) == b"required: true\n"
        assert "Ignored admin policy" not in capsys.readouterr().out
        return
    with pytest.raises(admin_source.AdminFileAbsent):
        admin_source.read_trusted(policy, system=True)
    said = capsys.readouterr().out
    lines = [line for line in said.splitlines() if "Ignored admin policy" in line]
    assert len(lines) == 1 and "[!]" in lines[0] and str(policy) in lines[0], said
    assert "uid 4242" in said and "not an administrator" in said, said
    assert "Any rules it requires are not enforced; have an administrator take ownership." in said


# R8: the Windows leaf is opened without following a reparse point, checked on the handle.
def test_a_reparse_point_leaf_is_refused(monkeypatch, tmp_path) -> None:
    import errno

    from apm_cli.policy import admin_windows

    policy = _programdata(monkeypatch, tmp_path, "admin-owned")
    policy.write_bytes(b"dependencies: {}\n")
    _admin_file_security(monkeypatch)
    _as_windows(monkeypatch)

    def reparse(path):
        raise OSError(errno.ELOOP, "a reparse point", str(path))

    monkeypatch.setattr(admin_windows, "open_no_reparse", reparse)
    with pytest.raises(admin_source.AdminPolicyRefused, match="is a link"):
        admin_source.read_trusted(policy, system=True)


@pytest.mark.parametrize("owner", ["user", "admin"])
def test_a_directory_at_the_policy_path_is_judged_by_its_owner_first(
    monkeypatch, tmp_path, capsys, owner
) -> None:
    """#6724 S4: where users may create folders under ProgramData\\apm, a user-made
    policy.yml directory is a user-owned entry: ignored and named, never a refusal that
    fails every other user closed. An administrator-owned directory is still refused.
    Cost: unchanged, one open and one security read on the handle."""
    from apm_cli.policy import admin_windows

    real_open = admin_windows.open_no_reparse
    policy = _programdata(monkeypatch, tmp_path, "admin-owned")
    policy.mkdir()
    (_user_file_security if owner == "user" else _admin_file_security)(monkeypatch)
    _as_windows(monkeypatch)
    if os.name == "nt":
        # #6724 N5: os.open cannot open a directory on Windows; the real opener can
        # (FILE_FLAG_BACKUP_SEMANTICS). The stand-in is for POSIX hosts only.
        monkeypatch.setattr(admin_windows, "open_no_reparse", real_open)

    if owner == "user":
        with pytest.raises(admin_source.AdminFileAbsent):
            admin_source.read_trusted(policy, system=True)
        said = capsys.readouterr().out
        assert "Ignored admin policy" in said and f"owned by {ALICE}" in said, said
    else:
        with pytest.raises(admin_source.AdminPolicyRefused, match="is not a regular file"):
            admin_source.read_trusted(policy, system=True)


def test_a_folder_that_cannot_be_inspected_is_refused_never_skipped(monkeypatch, tmp_path) -> None:
    """#6724 S5: lstat failing on a folder above the file for any reason but absence
    (access denied, I/O) is a trust problem, never the end of the walk; the file under
    it is refused. Cost: the same one lstat per folder as before (lexists was one)."""
    from apm_cli.policy.admin_windows import directory_chain_problem

    policy = _programdata(monkeypatch, tmp_path, "admin-owned")
    policy.write_bytes(b"dependencies: {}\n")
    _admin_file_security(monkeypatch)
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        if Path(path) == policy.parent:
            raise PermissionError(13, "Access is denied", str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    failure = directory_chain_problem(policy)
    _as_windows(monkeypatch)
    from apm_cli.policy import admin_windows

    opened = []
    monkeypatch.setattr(admin_windows, "open_no_reparse", lambda path: opened.append(path))

    assert failure is not None and failure[0] == policy.parent, failure
    assert "cannot be inspected" in failure[1], failure
    with pytest.raises(admin_source.AdminPolicyRefused, match="cannot be inspected"):
        admin_source.read_trusted(policy, system=True)
    # #6724 P1: the no-link scan stopped there, so the leaf is never opened.
    assert opened == []


@_POSIX_LINK
def test_a_link_above_a_deeper_chain_folder_is_found_before_anything_below_it(
    monkeypatch, tmp_path, capsys
) -> None:
    """#6724 N2: for a chain file at ProgramData\\apm\\defaults\\nested\\base.yml
    with ``defaults`` a link, the walk is top-down and lstat-only first: nothing below
    the link (``defaults\\nested``, the file) is ever resolved or opened, so a link to
    a share is never followed. Named once, absent. Cost: one lstat and one security
    read per trusted folder above the link; nothing below it; no open."""
    from apm_cli.policy import admin_windows

    root = tmp_path / "ProgramData"
    (root / "apm").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "nested").mkdir(parents=True)
    (elsewhere / "nested" / "base.yml").write_bytes(b"dependencies: {}\n")
    (root / "apm" / "defaults").symlink_to(elsewhere, target_is_directory=True)
    base = root / "apm" / "defaults" / "nested" / "base.yml"
    monkeypatch.setattr(admin_windows, "known_program_data", lambda: str(root))
    reads, inspected, opened = [], [], []
    admin_folder = (ADMINS, [admin_windows.Ace(*ace) for ace in _standard()])
    monkeypatch.setattr(
        admin_windows, "security_of_path", lambda path: reads.append(Path(path)) or admin_folder
    )
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        inspected.append(Path(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    _as_windows(monkeypatch)
    monkeypatch.setattr(admin_windows, "open_no_reparse", lambda path: opened.append(path))

    with pytest.raises(admin_source.AdminFileAbsent):
        admin_source.read_trusted(base, system=True)

    below = root / "apm" / "defaults"
    assert not [path for path in inspected if below in path.parents], inspected
    # R2: only the folders above the link are read, each before its child is looked up.
    assert opened == [] and reads == [root, root / "apm"], reads
    said = capsys.readouterr().out
    assert said.count("is not admin-controlled") == 1 and "a link or junction" in said, said


_FOLDER_GRANTS = {
    "user-creatable": _standard(_ace(USERS, 0x6)),
    "admin-only": _standard(),
    "required": _standard(),
    # L1 advisory: rewriting the folder's access list (or taking it) is creating there.
    "write-dac-only": _standard(_ace(USERS, 0x40000)),
    "write-owner-only": _standard(_ace(USERS, 0x80000)),
    # An inherit-only entry applies to children, never to the folder itself.
    "inherit-only-create": _standard(_ace(USERS, 0x6, inherit_only=True)),
    # Q2: the built-in Administrator's create right is an administrator's, not a user's.
    "builtin-admin-create": _standard(_ace("S-1-5-21-1-2-3-500", 0x6)),
    # P2: a deny makes the grant uncertain; the denied open refuses, never absent.
    "deny-then-allow-create": [_ace(EVERYONE, 0x2, kind="deny"), *_standard(_ace(USERS, 0x6))],
    # QL ruling: OWNER RIGHTS on an admin-owned folder is the administrator's own right,
    # and a CREATOR OWNER placeholder grants nothing on the folder.
    "owner-rights-create": _standard(_ace(OWNER_RIGHTS, 0x6)),
    "creator-owner-create": _standard(_ace(CREATOR_OWNER, 0x6)),
}
# WRITE_DAC / WRITE_OWNER folders fail the trust walk itself, so (Q1) they refuse
# before any open; users_may_create_in counts those rights for the trusted case.
_USERS_MAY_CREATE = {"user-creatable"}


def test_a_user_owned_chain_folder_is_decided_before_its_child_is_looked_up(
    monkeypatch, tmp_path, capsys
) -> None:
    """#6724 R2: the metadata pass used to lstat ``defaults\\nested`` before the trust
    check of a user-owned ``defaults``, which its owner could swap for a share junction
    in between. Each folder is decided before anything beneath it is looked up: the
    user-owned ``defaults`` is named and the layer absent, and no call targets its child.
    Cost: one lstat and one security read per folder down to ``defaults``."""
    from apm_cli.policy import admin_windows

    root = tmp_path / "ProgramData"
    (root / "apm" / "defaults" / "nested").mkdir(parents=True)
    base = root / "apm" / "defaults" / "nested" / "base.yml"
    base.write_bytes(b"dependencies: {}\n")
    facts = {
        root: (SYSTEM, [admin_windows.Ace(*ace) for ace in _standard()]),
        root / "apm": (ADMINS, [admin_windows.Ace(*ace) for ace in _standard()]),
        root / "apm" / "defaults": (ALICE, [admin_windows.Ace(*ace) for ace in _standard()]),
    }
    monkeypatch.setattr(admin_windows, "known_program_data", lambda: str(root))
    monkeypatch.setattr(admin_windows, "security_of_path", lambda path: facts[Path(path)])
    inspected, opened = [], []
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        inspected.append(Path(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    _as_windows(monkeypatch)
    monkeypatch.setattr(admin_windows, "open_no_reparse", lambda path: opened.append(path))

    with pytest.raises(admin_source.AdminFileAbsent):
        admin_source.read_trusted(base, system=True)

    child = root / "apm" / "defaults" / "nested"
    assert not [path for path in inspected if path == child or child in path.parents], inspected
    assert opened == []
    said = capsys.readouterr().out
    assert "owned by a non-admin account, so the admin policy layer was skipped" in said, said


@pytest.mark.parametrize("case", sorted(_FOLDER_GRANTS))
def test_a_denied_open_is_absent_only_where_users_may_create_files(
    monkeypatch, tmp_path, capsys, case
) -> None:
    """#6724 N3 (QL ruling a): in a folder where users may create files a user can plant
    policy.yml with a private access list, so another user's denied open is named and
    the layer is absent, never a cross-user refusal. In an admin-only folder, and for a
    file named on purpose ([required], the seam), the denied open still refuses.
    WRITE_DAC or WRITE_OWNER for a non-admin is a creation right (that account can
    grant itself one); an inherit-only entry is not, as it never applies to the folder.
    Cost: one folder security read, only on the denied open."""
    import errno

    from apm_cli.policy import admin_windows

    root = tmp_path / "ProgramData"
    (root / "apm").mkdir(parents=True)
    policy = root / "apm" / "policy.yml"
    policy.write_bytes(b"dependencies: {}\n")
    apm_aces = _FOLDER_GRANTS[case]
    facts = {
        root: (SYSTEM, [admin_windows.Ace(*ace) for ace in _standard()]),
        root / "apm": (ADMINS, [admin_windows.Ace(*ace) for ace in apm_aces]),
    }
    monkeypatch.setattr(admin_windows, "known_program_data", lambda: str(root))
    monkeypatch.setattr(admin_windows, "security_of_path", lambda path: facts[Path(path)])
    _as_windows(monkeypatch)

    def denied(path):
        raise OSError(errno.EACCES, "CreateFileW failed (5)", str(path))

    monkeypatch.setattr(admin_windows, "open_no_reparse", denied)

    if case in _USERS_MAY_CREATE:
        with pytest.raises(admin_source.AdminFileAbsent):
            admin_source.read_trusted(policy, system=True)
        said = capsys.readouterr().out
        assert "Ignored admin policy" in said and "users may create files" in said, said
    elif case == "deny-then-allow-create":
        # QL P2 condition: the refusal names the folder and the unresolved create rights.
        with pytest.raises(admin_source.AdminPolicyRefused, match="could not be resolved") as no:
            admin_source.read_trusted(policy, system=True)
        assert str(policy.parent) in str(no.value), no.value
    else:
        # Refused: unopened under a folder others control (Q1), else the denied open.
        with pytest.raises(
            admin_source.AdminPolicyRefused,
            match=r"cannot be read|writable by|could not be resolved",
        ):
            admin_source.read_trusted(policy, system=case != "required")


def test_a_handle_that_opened_but_cannot_be_inspected_refuses_never_reads_absent(
    monkeypatch, tmp_path
) -> None:
    """#6724 S6: CreateFileW opened the file, then GetFileInformationByHandleEx failed;
    that was reported as EACCES, the denied-open case N3 reads as an absent user plant,
    so in a folder users may create files in a genuine (even required) admin policy was
    skipped. An inspection failure after a successful open is EIO: it refuses. Only
    kernel32 and msvcrt are replaced; open_no_reparse and the reader decide for real."""
    import ctypes
    import errno
    import types

    from apm_cli.policy import _win_security, admin_windows

    closed = []

    class _Kernel32:
        class _Call:
            def __init__(self, fn):
                self.fn = fn

            def __call__(self, *args):
                return self.fn(*args)

        def __init__(self):
            self.CreateFileW = self._Call(lambda *a: 7)
            self.GetFileInformationByHandleEx = self._Call(lambda *a: 0)
            self.CloseHandle = self._Call(lambda handle: closed.append(handle) or 1)

    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: _Kernel32(), raising=False)
    monkeypatch.setitem(sys.modules, "msvcrt", types.ModuleType("msvcrt"))
    root = tmp_path / "ProgramData"
    (root / "apm").mkdir(parents=True)
    policy = root / "apm" / "policy.yml"
    facts = {
        root: (SYSTEM, [admin_windows.Ace(*ace) for ace in _standard()]),
        root / "apm": (ADMINS, [admin_windows.Ace(*ace) for ace in _standard(_ace(USERS, 0x6))]),
    }
    monkeypatch.setattr(admin_windows, "known_program_data", lambda: str(root))
    monkeypatch.setattr(admin_windows, "security_of_path", lambda path: facts[Path(path)])

    with pytest.raises(OSError) as raised:
        _win_security.open_no_reparse(policy)
    monkeypatch.setattr(admin_source, "os", _WindowsOs("os"))
    with pytest.raises(admin_source.AdminPolicyRefused):
        admin_source.read_trusted(policy, system=True)

    assert raised.value.errno == errno.EIO, raised.value
    assert closed == [7, 7]  # the handle is closed on each failure, never leaked


@pytest.mark.parametrize(
    ("owner", "outcome"),
    [
        pytest.param(ALICE, "absent", id="user-planted-link"),
        pytest.param(ADMINS, "refused", id="admin-owned-link"),
        pytest.param(None, "refused", id="owner-unreadable"),
    ],
)
def test_a_link_at_the_policy_path_is_judged_by_its_owner_first(
    monkeypatch, tmp_path, capsys, owner, outcome
) -> None:
    """#6724 T2: Users may create children in an admin ProgramData\\apm, so a standard
    user can plant policy.yml as a junction; its ELOOP was a mandatory refusal that
    failed every other user closed. The reparse handle's owner comes first, as for a
    file (S4): a non-administrator's link is named and absent, an administrator's (or
    one whose owner cannot be read) still refuses. The link is opened once, never
    followed (FILE_FLAG_OPEN_REPARSE_POINT)."""
    import errno

    from apm_cli.policy import admin_windows

    policy = _programdata(monkeypatch, tmp_path, "admin-owned")
    _as_windows(monkeypatch)
    opened = []

    def reparse(path):
        opened.append(path)
        exc = OSError(errno.ELOOP, "a reparse point", str(path))
        exc.owner = owner
        raise exc

    monkeypatch.setattr(admin_windows, "open_no_reparse", reparse)

    if outcome == "absent":
        with pytest.raises(admin_source.AdminFileAbsent):
            admin_source.read_trusted(policy, system=True)
        said = capsys.readouterr().out
        assert "Ignored admin policy" in said and f"owned by {ALICE}" in said, said
    else:
        with pytest.raises(admin_source.AdminPolicyRefused, match="is a link"):
            admin_source.read_trusted(policy, system=True)
    assert opened == [policy]


# L4: no apm folder under ProgramData costs no security read.
def test_an_absent_apm_folder_reads_absent_without_a_security_read(monkeypatch, tmp_path) -> None:
    from apm_cli.policy import admin_windows

    root = tmp_path / "ProgramData"
    root.mkdir()
    reads = []
    monkeypatch.setattr(admin_windows, "known_program_data", lambda: str(root))
    monkeypatch.setattr(admin_windows, "security_of_path", lambda path: reads.append(path))
    _as_windows(monkeypatch)

    with pytest.raises(admin_source.AdminFileAbsent):
        admin_source.read_trusted(root / "apm" / "policy.yml", system=True)
    assert reads == []


# L2: an admin file extends only an absolute local path or a ./ ../ relative one.
@pytest.mark.parametrize(
    "ref",
    [
        "~/policy.yml",
        "~admin/policy.yml",
        "\\\\server\\share\\policy.yml",
        "//server/share/policy.yml",
        "\\\\?\\C:\\policy.yml",
        "\\\\.\\C:\\policy.yml",
        "C:policy.yml",
    ],
)
def test_an_admin_extends_outside_a_plain_local_path_is_refused_at_parse(tmp_path, ref) -> None:
    with pytest.raises(admin_source.AdminPolicyRefused):
        admin_source._refuse_host_qualified_extends(tmp_path / "policy.yml", {"extends": ref})


@pytest.mark.parametrize(
    "ref",
    [
        "/\\server/share/base.yml",
        "\\/server/share/base.yml",
        "//?/UNC/server/share/base.yml",
        "\\\\?\\UNC\\server\\share\\base.yml",
    ],
    ids=["slash-backslash", "backslash-slash", "slash-device-unc", "backslash-device-unc"],
)
def test_a_mixed_separator_unc_extends_is_refused_before_any_lookup(
    tmp_path, monkeypatch, ref
) -> None:
    """#6724 R1: a UNC root spelled with mixed separators (``/\\server``) passed the
    literal prefix test, then reached lookups against the share. Separators are
    normalised first, so every UNC spelling is refused at parse, with no file call."""
    calls = []
    for name in ("lstat", "stat", "open", "scandir"):
        real = getattr(os, name)
        monkeypatch.setattr(
            os, name, lambda *a, _r=real, _n=name, **k: calls.append(_n) or _r(*a, **k)
        )

    with pytest.raises(admin_source.AdminPolicyRefused):
        admin_source._refuse_host_qualified_extends(tmp_path / "policy.yml", {"extends": ref})

    assert calls == []


@pytest.mark.parametrize(
    "ref",
    [
        "./base.yml",
        "../base.yml",
        ".\\base.yml",
        # A root-relative path is drive-relative on Windows, so refused there (L2).
        pytest.param(
            "/etc/apm/base.yml",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="drive-relative on Windows, refused there by design (L2); covered by "
                "test_an_admin_extends_outside_a_plain_local_path_is_refused_at_parse",
            ),
        ),
    ],
)
def test_a_plain_local_admin_extends_is_accepted(tmp_path, ref) -> None:
    assert admin_source._refuse_host_qualified_extends(tmp_path / "p.yml", {"extends": ref}) is None


def test_a_failed_programdata_lookup_refuses_the_admin_layer(monkeypatch) -> None:
    """#6734 SECURITY (Copilot admin_windows:101): when the ProgramData known-folder
    lookup fails, the machine policy location is unknown. The admin layer is refused,
    naming the failure, never guessed as C:\\ProgramData (where a relocated, required
    machine policy would read as absent and silently stop applying)."""
    from apm_cli.policy import admin_windows

    def unavailable() -> str:
        raise OSError("SHGetKnownFolderPath failed")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(admin_windows, "known_program_data", unavailable)
    monkeypatch.delenv(admin_source.SEAM_ENV, raising=False)

    with pytest.raises(admin_source.AdminPolicyRefused, match="ProgramData known folder"):
        admin_source.admin_policy_files()
    _policy, failure = admin_source.discover_admin_layer(
        Path.cwd(), no_cache=False, cache_only=False
    )
    assert failure is not None and failure.policy is None, failure
    assert "ProgramData known folder" in (failure.error or ""), failure.error
