"""Car D: the APM home's Windows DACL decides whether a re-pass may be recorded.

Real icacls DACLs on a real directory (AUD W1-W4 on Windows); off Windows the cells skip.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.component,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-PERF-count-budgets"),
    pytest.mark.skipif(os.name != "nt", reason="DACLs need Windows"),
]


def _icacls(path: Path, *args: str) -> None:
    import subprocess

    subprocess.run(["icacls", str(path), *args], check=True, capture_output=True)


def _home(tmp_path: Path) -> Path:
    """A directory with the current user's protected full-control DACL only."""
    home = tmp_path / "apm-home"
    home.mkdir()
    user = os.environ.get("USERNAME", "")
    _icacls(home, "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F")
    return home


def _acl(path: Path) -> str:
    """The DACL and owner as Windows reports them, for a failing cell's message."""
    import subprocess

    shown = subprocess.run(["icacls", str(path)], capture_output=True, text=True).stdout
    owner = subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"(Get-Acl -LiteralPath '{path}').Owner"],
        capture_output=True,
        text=True,
    ).stdout
    return f"owner={owner.strip()} user={os.environ.get('USERNAME', '')}\n{shown}"


def _private_home(path: Path) -> bool:
    from apm_cli.install.verdict_key_windows import private_to_current_user

    return private_to_current_user(path, admin_owner=True, write_only=True)


@pytest.mark.parametrize(
    ("grant", "private"),
    [
        (None, True),
        ("*S-1-1-0:(W)", False),  # Everyone: write
        ("*S-1-1-0:(R)", True),  # Everyone: read only
        ("*S-1-1-0:(DC)", False),  # Everyone: FILE_DELETE_CHILD only
        ("*S-1-1-0:(OI)(CI)(IO)(W)", True),  # inherit-only write: children, not the home
        ("*S-1-1-0:(GA)", False),  # Everyone: GENERIC_ALL
    ],
    ids=[
        "user-only",
        "foreign-write",
        "foreign-read",
        "delete-child",
        "inherit-only",
        "generic-all",
    ],
)
def test_the_apm_home_is_private_only_when_nobody_else_can_write_it(
    tmp_path, grant, private
) -> None:
    """AUD W1/W4: any applying allow ACE granting a write right to anyone but the user,
    SYSTEM or Administrators means no record; read grants and inherit-only ACEs do not."""
    home = _home(tmp_path)
    if grant is not None:
        _icacls(home, "/grant", grant)

    assert home.is_dir()
    assert _private_home(home) is private, _acl(home)


def test_a_home_owned_by_another_principal_is_not_private(tmp_path) -> None:
    """AUD W2: the home's owner must be the user, SYSTEM or Administrators."""
    home = _home(tmp_path)
    _icacls(home, "/setowner", "*S-1-5-32-545")  # BUILTIN\\Users

    assert home.is_dir()
    assert _private_home(home) is False


def test_a_null_dacl_home_is_not_private(tmp_path) -> None:
    """AUD W3: a NULL DACL grants everyone everything: no record."""
    import ctypes

    home = _home(tmp_path)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    status = advapi.SetNamedSecurityInfoW(
        ctypes.c_wchar_p(str(home)), 1, 0x4 | 0x20000000, None, None, None, None
    )  # DACL_SECURITY_INFORMATION | UNPROTECTED: a NULL DACL
    assert status == 0, status

    assert home.is_dir()
    assert _private_home(home) is False


def test_the_shipped_w3d_key_is_private_inside_a_0o700_directory(tmp_path) -> None:
    """Scope check for shipped W3d (main): Python >= 3.12.4 gives a directory made with
    mode 0o700 an OWNER RIGHTS (S-1-3-4) ACE, yet the key verdict_key creates there is
    still private: _create replaces the FILE's DACL (protected, the user only) before
    it is judged, and no directory DACL is judged on that path."""
    from apm_cli.install import verdict_key, verdict_key_windows

    parent = tmp_path / "w3d" / "config"
    key = parent / "verdict.key"

    assert verdict_key.load(key, create=True) is not None
    directory = _acl(parent)
    assert "OWNER RIGHTS" in directory, directory
    assert verdict_key_windows.private_to_current_user(key), _acl(key)
    assert key.stat().st_size == verdict_key.KEY_BYTES


# -- AUD (a): OWNER RIGHTS (S-1-3-4) stands for an accepted owner (O1-O4)


def _home_0o700(tmp_path: Path) -> Path:
    """A home made as ensure_apm_home makes it: Python >= 3.12.4 gives it OWNER RIGHTS."""
    home = tmp_path / "apm-home-0700"
    os.mkdir(home, 0o700)
    return home


def test_an_apm_created_0o700_home_is_private(tmp_path, monkeypatch) -> None:
    from apm_cli.core.scope import ensure_apm_home

    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm"))
    home = ensure_apm_home()

    assert home.is_dir()
    assert "OWNER RIGHTS" in _acl(home), _acl(home)
    assert _private_home(home), _acl(home)


def test_owner_rights_with_a_foreign_owner_is_refused(tmp_path) -> None:
    home = _home_0o700(tmp_path)
    _icacls(home, "/setowner", "*S-1-5-32-545")  # BUILTIN\\Users

    assert home.is_dir()
    assert "OWNER RIGHTS" in _acl(home)
    assert _private_home(home) is False, _acl(home)


def test_owner_rights_beside_a_foreign_write_ace_is_refused(tmp_path) -> None:
    home = _home_0o700(tmp_path)
    _icacls(home, "/grant", "*S-1-1-0:(W)")

    assert home.is_dir()
    assert _private_home(home) is False, _acl(home)


def test_an_inherit_only_owner_rights_ace_with_a_foreign_owner_is_refused(tmp_path) -> None:
    home = _home(tmp_path)
    _icacls(home, "/grant", "*S-1-3-4:(OI)(CI)(IO)(F)")
    _icacls(home, "/setowner", "*S-1-5-32-545")

    assert home.is_dir()
    assert _private_home(home) is False, _acl(home)


def test_an_elevated_home_owned_by_administrators_is_private(tmp_path) -> None:
    home = _home_0o700(tmp_path)
    _icacls(home, "/setowner", "*S-1-5-32-544")  # BUILTIN\\Administrators

    assert home.is_dir()
    assert _private_home(home), _acl(home)


def test_owner_rights_counts_only_for_an_accepted_owner(tmp_path) -> None:
    """O3: the one owner-equivalence test takes the owner verdict as its input; without
    an accepted owner, the same DACL's OWNER RIGHTS ACE is a foreign writer."""
    import ctypes

    from apm_cli.install import verdict_key_windows as vkw

    home = _home_0o700(tmp_path)
    ctypes_, wintypes, advapi, kernel = vkw._api()
    owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    status = advapi.GetNamedSecurityInfoW(
        str(home),
        1,
        0x1 | 0x4,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    assert status == 0, status
    try:
        user, _keep = vkw._current_user_sid(ctypes_, wintypes, advapi, kernel)
        accepted = vkw._dacl_no_foreign_write(ctypes_, advapi, dacl, user, owner_ok=True)
        unaccepted = vkw._dacl_no_foreign_write(ctypes_, advapi, dacl, user, owner_ok=False)
        private = vkw._dacl_private(ctypes_, advapi, dacl, user, owner_ok=True)
        not_private = vkw._dacl_private(ctypes_, advapi, dacl, user, owner_ok=False)
    finally:
        kernel.LocalFree(descriptor)

    assert home.is_dir()
    assert "OWNER RIGHTS" in _acl(home)
    assert (accepted, unaccepted) == (True, False)
    assert (private, not_private) == (True, False)
