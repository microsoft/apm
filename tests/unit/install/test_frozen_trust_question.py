"""A --frozen install never asks the trust question, so it saves no approval (#6802, #6825 review).

PROMISE (I7): a frozen replay cannot record a new trust decision. A frozen run that
asked and saved an approval would then refuse the replay (the approval no longer
matches the lockfile), leaving a personal approval on disk for a failed command.
owner: install/trust_question.py asks_trust, reading InstallService.frozen_disposition
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.install.phases.integrate import _run_executable_approval_prompt
from apm_cli.install.trust_question import ask_trust_before_deploying

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-executable-item-admission")]

_DECL = SimpleNamespace(
    package_name="acme/hooks", package_key="acme/hooks#1.0.0", exec_types=("hooks",)
)
_APPROVED = {"acme/hooks": {"hooks": True}}


@pytest.fixture
def a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    # The frozen disposition is noted for the run: keep it to this test.
    monkeypatch.setattr("apm_cli.install.helpers.gitattributes._FROZEN_RUN", [])
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("APM_NON_INTERACTIVE", raising=False)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))


def _frozen_ctx() -> SimpleNamespace:
    return SimpleNamespace(
        frozen=True,
        dry_run=False,
        trust_asked=set(),
        blocked_executables=[],
        logger=MagicMock(),
        policy_fetch=None,
        scope=None,
        exec_trust_ctx=None,
        exec_allow_map=None,
    )


def test_a_frozen_install_never_asks_the_trust_question_while_planning(a_terminal) -> None:
    """FY0K6: the question at the gate is never asked under --frozen, so a "yes"
    can never be saved for a run that then refuses the replay."""
    ctx = _frozen_ctx()
    saved = MagicMock()
    with (
        patch(
            "apm_cli.install.exec_gate.check_executable_approval",
            side_effect=lambda *a, **k: ctx.blocked_executables.append(_DECL),
        ),
        patch("apm_cli.security.executables.load_user_executables", return_value=({}, {})),
        patch("apm_cli.security.executables.prompt_executable_approval", return_value=_APPROVED),
        patch("apm_cli.security.executables.save_user_executables", saved),
        patch("apm_cli.install.template.effective_allow_map", return_value=_APPROVED),
    ):
        ask_trust_before_deploying(ctx, "acme/hooks", SimpleNamespace(), {}, read_only=False)

    assert saved.call_count == 0
    assert ctx.trust_asked == set()


def test_a_frozen_install_never_prompts_after_the_loop(a_terminal) -> None:
    """FY0K6: the post-loop prompt is skipped under --frozen too; the parked
    executables are named with a remedy instead, and nothing is saved."""
    ctx = _frozen_ctx()
    ctx.blocked_executables.append(_DECL)
    saved = MagicMock()
    with (
        patch("apm_cli.security.executables.load_user_executables", return_value=({}, {})),
        patch("apm_cli.security.executables.prompt_executable_approval", return_value=_APPROVED),
        patch("apm_cli.security.executables.save_user_executables", saved),
    ):
        _run_executable_approval_prompt(ctx)

    assert saved.call_count == 0
    assert ctx.logger.warning.call_count == 1


def test_a_yes_is_staged_until_the_install_commits(
    a_terminal, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6825 review: a "y" while planning is held for this command (the rebuilt trust
    context sees it) and saved only once the install commits; a later refusal (a skill
    preflight collision) leaves the personal config as it was."""
    from apm_cli.core.invocation_memo import invocation_scope

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    ctx = _frozen_ctx()
    ctx.frozen = False
    saved = MagicMock()
    with (
        invocation_scope(),
        patch(
            "apm_cli.install.exec_gate.check_executable_approval",
            side_effect=lambda *a, **k: ctx.blocked_executables.append(_DECL),
        ),
        patch("apm_cli.security.executables.prompt_executable_approval", return_value=_APPROVED),
        patch("apm_cli.security.executables.save_user_executables", saved),
        patch("apm_cli.install.template.effective_allow_map", return_value=_APPROVED),
    ):
        ask_trust_before_deploying(ctx, "acme/hooks", SimpleNamespace(), {}, read_only=False)
        assert saved.call_count == 0  # nothing on disk while the install can still refuse

        from apm_cli.install.trust_question import persist_staged_trust

        persist_staged_trust()  # what the commit runs

    assert saved.call_count == 1
    assert saved.call_args.args[0] == _APPROVED


def test_a_staged_yes_is_never_reported_as_saved(
    a_terminal, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6825 review FaJQ5: while the grant is only staged the question never says the
    config was updated; the update is named once the save actually happens."""
    from apm_cli.core.invocation_memo import invocation_scope

    monkeypatch.setattr(
        "apm_cli.security.executables._user_config_file", lambda: tmp_path / "config.json"
    )
    ctx = _frozen_ctx()
    ctx.frozen = False
    with (
        invocation_scope(),
        patch(
            "apm_cli.install.exec_gate.check_executable_approval",
            side_effect=lambda *a, **k: ctx.blocked_executables.append(_DECL),
        ),
        patch("apm_cli.security.executables.prompt_executable_approval", return_value=_APPROVED),
        patch("apm_cli.security.executables.save_user_executables"),
        patch("apm_cli.install.template.effective_allow_map", return_value=_APPROVED),
    ):
        ask_trust_before_deploying(ctx, "acme/hooks", SimpleNamespace(), {}, read_only=False)

    said = " ".join(str(call.args[0]) for call in ctx.logger.info.call_args_list)
    assert "Updated" not in said, said
    assert "staged" in said, said


def _stage_a_yes(ctx: SimpleNamespace) -> None:
    """Answer "y" at the trust question (the grant is staged for this command)."""
    with (
        patch(
            "apm_cli.install.exec_gate.check_executable_approval",
            side_effect=lambda *a, **k: ctx.blocked_executables.append(_DECL),
        ),
        patch("apm_cli.security.executables.prompt_executable_approval", return_value=_APPROVED),
        patch("apm_cli.install.template.effective_allow_map", return_value=_APPROVED),
    ):
        ask_trust_before_deploying(ctx, "acme/hooks", SimpleNamespace(), {}, read_only=False)


@pytest.mark.parametrize(
    "ending", ["rollback", "failed", "unchanged-lock-then-rollback", "success"]
)
def test_a_staged_yes_is_saved_only_when_the_install_commits(
    a_terminal, tmp_path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """#6825 review FaJPt: the grant is saved only at the install's final commit
    (InstallTransaction.commit). A refusal or rollback, a failed result, and an
    unchanged lockfile (whose commit gate runs with nothing staged) save nothing."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.commit_gate import check_before_lockfile
    from apm_cli.install.transaction import InstallTransaction
    from apm_cli.models.results import InstallDisposition, InstallResult

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    project = tmp_path / "project"
    project.mkdir()
    ctx = _frozen_ctx()
    ctx.frozen = False
    with invocation_scope():
        transaction = InstallTransaction(
            manifest_path=project / "apm.yml",
            apm_modules_dir=project / "apm_modules",
            validation=None,
            logger=None,
            acquire_lock=False,
            recover_deploys=False,
        )
        _stage_a_yes(ctx)
        if ending == "rollback":
            transaction.rollback()
        elif ending == "failed":
            transaction.complete(InstallResult(disposition=InstallDisposition.FAILED))
        elif ending == "unchanged-lock-then-rollback":
            check_before_lockfile(SimpleNamespace(no_policy=True), None)
            transaction.rollback()
        else:
            transaction.complete(InstallResult())

    if ending == "success":
        assert "acme/hooks" in config.read_text(encoding="utf-8")
    else:
        assert not config.exists()


def _transaction(project):
    from apm_cli.install.transaction import InstallTransaction

    project.mkdir()
    return InstallTransaction(
        manifest_path=project / "apm.yml",
        apm_modules_dir=project / "apm_modules",
        validation=None,
        logger=None,
        acquire_lock=False,
        recover_deploys=False,
    )


@pytest.mark.parametrize("outer", ["outer-write-discarded", "outer-write-lands"])
def test_a_staged_yes_waits_for_the_outer_lockfile_write(
    a_terminal, tmp_path, monkeypatch: pytest.MonkeyPatch, outer: str
) -> None:
    """#6825 review Fa0Ak: ``apm update`` leaves the lockfile write to its outer writer.
    The install transaction commits first; the grant is saved only once that outer
    write lands, so a failed (discarded) write leaves the personal config unchanged."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        discard_staged_lockfile_writes,
        flush_lockfile_writes,
        lockfile_write_scope,
    )
    from apm_cli.models.results import InstallResult

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    ctx = _frozen_ctx()
    ctx.frozen = False
    with invocation_scope(), lockfile_write_scope(LockfileWriter.INSTALL):
        ctx.transaction = _transaction(tmp_path / "project")
        _stage_a_yes(ctx)
        LockFile().write(tmp_path / "project" / "apm.lock.yaml")  # the outer write, staged
        ctx.transaction.complete(InstallResult())
        if outer == "outer-write-discarded":
            discard_staged_lockfile_writes()
        else:
            flush_lockfile_writes()

    if outer == "outer-write-lands":
        assert "acme/hooks" in config.read_text(encoding="utf-8")
    else:
        assert not config.exists()


def test_a_staged_yes_survives_a_post_install_command_clearing_the_memo(
    a_terminal, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6825 review Fa0BA: a trusted post-install command forgets the invocation
    memos before the install commits; the staged grant is held by the install
    transaction, so a successful install still saves it."""
    from apm_cli.core.invocation_memo import forget_invocation_memos, invocation_scope
    from apm_cli.models.results import InstallResult

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    ctx = _frozen_ctx()
    ctx.frozen = False
    with invocation_scope():
        ctx.transaction = _transaction(tmp_path / "project")
        _stage_a_yes(ctx)
        forget_invocation_memos()  # what the post-install command does
        ctx.transaction.complete(InstallResult())

    assert "acme/hooks" in config.read_text(encoding="utf-8")


def test_a_programmatic_install_never_saves_a_yes_it_cannot_defer(
    a_terminal, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6825 review Fc5LN: outside a command scope the consent cannot wait for the
    install's commit, so the question is not asked and nothing is saved; a rolled
    back programmatic install leaves the personal config as it was."""
    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    ctx = _frozen_ctx()
    ctx.frozen = False
    asked = MagicMock(return_value=_APPROVED)
    with (
        patch(
            "apm_cli.install.exec_gate.check_executable_approval",
            side_effect=lambda *a, **k: ctx.blocked_executables.append(_DECL),
        ),
        patch("apm_cli.security.executables.prompt_executable_approval", asked),
        patch("apm_cli.install.template.effective_allow_map", return_value=_APPROVED),
    ):
        ask_trust_before_deploying(ctx, "acme/hooks", SimpleNamespace(), {}, read_only=False)

    assert asked.call_count == 0
    assert not config.exists()


def test_a_staged_yes_that_cannot_be_saved_is_reported(
    a_terminal, tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """#6825 review Fa0CG: the install still succeeds, but a config write that fails
    is reported (the approval was not saved, and how to re-approve), never silent."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.models.results import InstallResult

    config = tmp_path / "config.json"
    config.mkdir()  # a real write failure: the config path is a folder
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    ctx = _frozen_ctx()
    ctx.frozen = False
    with invocation_scope():
        ctx.transaction = _transaction(tmp_path / "project")
        _stage_a_yes(ctx)
        result = ctx.transaction.complete(InstallResult())

    captured = capsys.readouterr()
    said = " ".join((captured.out + captured.err).split())
    assert result.committed is True
    assert "approval was not saved" in said, said
    assert "apm approve" in said, said
