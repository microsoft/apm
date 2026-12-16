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


#: A real non-administrator principal (BUILTIN\\Users): the runner itself is RID 500.
_NON_ADMIN = "*S-1-5-32-545"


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
def test_a_system_file_a_standard_user_owns_is_not_an_admin_policy(tmp_path) -> None:
    """#6724 review M2: a user-owned system file is named by its owner, never trusted."""
    from apm_cli.policy.admin_windows import file_verdict

    policy = _owned_by_me(tmp_path)
    # T1: the runner is the built-in Administrator (RID 500), an administrator; the
    # standard user is BUILTIN\\Users, a real non-admin principal icacls can assign.
    _icacls(policy, "/setowner", _NON_ADMIN)
    with policy.open("rb") as handle:
        owner, problem = file_verdict(handle.fileno(), system=True)
    assert (owner, problem) == ("S-1-5-32-545", None), (owner, problem)
    assert policy.is_file()


@pytest.mark.windows_compat
@_WINDOWS
def test_a_file_planted_under_the_inherited_programdata_acl_is_not_an_admin_policy() -> None:
    """#6724 review M2, the real case: ProgramData lets Users create files in a new
    folder (inherited WD/AD); that folder stays admin-only, and a file a user planted
    there is named by its owner, so it is ignored, never refused for everyone."""
    import shutil
    import uuid

    from apm_cli.policy.admin_windows import directory_chain_problem, file_verdict, program_data_dir

    folder = program_data_dir() / f"apm-test-{uuid.uuid4().hex[:8]}"
    folder.mkdir()
    try:
        policy = folder / "policy.yml"
        assert directory_chain_problem(policy) is None
        policy.write_text("dependencies: {}\n", encoding="utf-8")
        _icacls(policy, "/setowner", _NON_ADMIN)
        with policy.open("rb") as handle:
            owner, problem = file_verdict(handle.fileno(), system=True)
        assert owner is not None and problem is None, (owner, problem)
        assert policy.is_file()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@pytest.mark.windows_compat
@_WINDOWS
def test_a_folder_a_standard_user_owns_is_refused_above_the_system_file(tmp_path) -> None:
    """#6724 QL fold 2: a squatted %ProgramData%\\apm (owned by a user) is refused."""
    from apm_cli.policy.admin_windows import security_of_path, trust_problem

    folder = tmp_path / "apm"
    folder.mkdir()
    _icacls(folder, "/setowner", _NON_ADMIN)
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


@pytest.mark.windows_compat
@_WINDOWS
def test_a_required_admin_file_refuses_the_switch_on_windows(monkeypatch) -> None:
    """#6724 QL ruling: end to end on Windows, a trusted admin file under the real
    ProgramData that sets required: true refuses APM_POLICY_DISABLE=1 (naming the file);
    without required the switch works. Its POSIX twin is in test_chain_discovery_shared."""
    import shutil
    import uuid

    from apm_cli.policy import admin_source
    from apm_cli.policy.admin_windows import program_data_dir
    from apm_cli.policy.discovery import policy_disabled_by_env

    folder = program_data_dir() / f"apm-test-{uuid.uuid4().hex[:8]}"
    folder.mkdir()
    try:
        policy = _owned_by_me(folder)
        policy.write_text("name: admin\nversion: '1.0'\nrequired: true\n", encoding="utf-8")
        monkeypatch.setenv(admin_source.SEAM_ENV, str(policy))
        monkeypatch.setenv("APM_POLICY_DISABLE", "1")

        assert policy_disabled_by_env() is False
        refusal = admin_source.refuse_disabled_under_required_admin(no_policy=False)
        assert refusal is not None and "APM_POLICY_DISABLE=1 is refused" in refusal, refusal

        policy.write_text("name: admin\nversion: '1.0'\n", encoding="utf-8")
        assert policy_disabled_by_env() is True
        assert policy.is_file() and "required" not in policy.read_text(encoding="utf-8")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@pytest.mark.windows_compat
@_WINDOWS
def test_a_failing_lower_discovery_never_discards_the_admin_layer_on_windows(
    tmp_path, monkeypatch
) -> None:
    """#6724 review, on nt: a lower-layer discovery error routes instead of escaping,
    so a trusted admin deny still applies or the command blocks. The POSIX twin is
    test_admin_source_reader::test_a_failing_lower_discovery_never_discards_the_admin_layer."""
    from apm_cli.policy import admin_source

    policy = _owned_by_me(tmp_path)
    policy.write_text(
        "name: admin\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny: ['acme/x']\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(admin_source.SEAM_ENV, str(policy))

    def failing(project_root, **_options):
        raise OSError(28, "No space left on device")

    result = admin_source.with_admin_layer(failing)(tmp_path, no_cache=False, cache_only=False)

    blocks = result.policy is None and result.outcome == "cache_miss_fetch_fail"
    denies = result.policy is not None and "acme/x" in result.policy.dependencies.effective_deny
    assert blocks or denies, result
    assert policy.is_file()


@pytest.mark.windows_compat
@_WINDOWS
def test_a_nul_in_an_admin_extends_refuses_the_layer_on_windows(tmp_path, monkeypatch) -> None:
    """#6724 review, on nt: an extends with an embedded NUL refuses the layer and the
    identity still computes. The POSIX twin is
    test_admin_source_reader::test_a_nul_in_an_admin_extends_refuses_the_layer."""
    from apm_cli.policy import admin_source

    policy = _owned_by_me(tmp_path)
    policy.write_text('name: admin\nversion: "1.0"\nextends: "./bad\\0.yml"\n', encoding="utf-8")
    monkeypatch.setenv(admin_source.SEAM_ENV, str(policy))

    _layer, failure = admin_source.discover_admin_layer(tmp_path, no_cache=False, cache_only=False)

    assert failure is not None and failure.policy is None, failure
    assert any(entry.startswith("unusable ") for entry in admin_source.admin_identity())
    assert policy.is_file()


@pytest.mark.windows_compat
@_WINDOWS
def test_a_junction_a_standard_user_owns_reports_its_owner_without_being_followed(
    tmp_path,
) -> None:
    """#6724 T2 on the real OS: open_no_reparse opens a policy.yml junction itself, never
    its target, and reports the junction's owner so the reader can ignore a user's plant."""
    import _winapi

    from apm_cli.policy._win_security import ReparseLeaf, open_no_reparse

    target = tmp_path / "elsewhere"
    target.mkdir()
    junction = tmp_path / "policy.yml"
    _winapi.CreateJunction(str(target), str(junction))
    _icacls(junction, "/setowner", _NON_ADMIN, "/L")

    with pytest.raises(ReparseLeaf) as raised:
        open_no_reparse(junction)

    assert raised.value.owner == "S-1-5-32-545", raised.value.owner
    assert not any(target.iterdir())
