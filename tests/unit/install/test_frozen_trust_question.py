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
from tests.utils.ci_markers import NON_INTERACTIVE_ENV

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-executable-item-admission")]

_DECL = SimpleNamespace(
    package_name="acme/hooks", package_key="acme/hooks#1.0.0", exec_types=("hooks",)
)
_APPROVED = {"acme/hooks": {"hooks": True}}


@pytest.fixture
def a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    # The frozen disposition is noted for the run: keep it to this test.
    monkeypatch.setattr("apm_cli.install.helpers.gitattributes._FROZEN_RUN", [])
    # [interactive]: a developer terminal, so every CI marker a runner sets is cleared;
    # its [ci] pair: tests/unit/install/test_trust_prompt_interactivity.py::test_the_trust_question_asks_only_when_both_ends_are_a_terminal (CI marker rows).
    for name in NON_INTERACTIVE_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    # The question also needs stdout on a terminal (the one trust-prompt owner).
    monkeypatch.setattr("apm_cli.utils.env_prompt._STDOUT_TTY_PINS", [True])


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
    """#6825 review Fa0CG, FfJlR: the install still succeeds, but a config write that fails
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
    assert list(config.iterdir()) == []  # nothing saved: the next install asks again
    assert "approval was not saved" in said, said
    assert "next interactive install asks again" in said, said


_PARTIAL_DECL = SimpleNamespace(
    package_name="acme/hooks", package_key="acme/hooks#1.0.0", exec_types=("hooks", "mcp")
)
_PARTIAL = {"acme/hooks": {"mcp": True}}
_FULL = {"acme/hooks": {"mcp": True, "hooks": True}}


def _gate(package_name, package_info, allow, *, ctx):
    """The gate's recording contract: the worst-case status always, and the allowed
    types only while the approval is partial (exec_gate.check_executable_approval)."""
    grant = allow.get(package_name, {})
    if grant.get("hooks") and grant.get("mcp"):
        ctx.package_exec_status[package_name] = "deployed"
        return
    ctx.blocked_executables.append(_PARTIAL_DECL)
    ctx.package_exec_status[package_name] = "gated_pending_approval"
    ctx.package_exec_allowed_types[package_name] = ("mcp",)


@pytest.mark.parametrize(
    ("answer", "status", "allowed"),
    [
        (_FULL, "deployed", None),
        (_PARTIAL, "gated_pending_approval", ("mcp",)),
    ],
    ids=["yes-to-full-approval", "no-stays-partial"],
)
def test_the_question_probe_records_no_lock_decision(
    a_terminal, tmp_path, monkeypatch: pytest.MonkeyPatch, answer, status, allowed
) -> None:
    """#6825 review: the gate probe behind the question records no lock decision. A
    partial approval answered "yes" deploys with no provisional ``exec_allowed_types``
    left behind; a "no" keeps the partial list the real verdict records."""
    from apm_cli.core.invocation_memo import invocation_scope

    monkeypatch.setattr(
        "apm_cli.security.executables._user_config_file", lambda: tmp_path / "config.json"
    )
    monkeypatch.setattr(
        "apm_cli.security.executables._legacy_approvals_path", lambda: tmp_path / "legacy.yml"
    )
    ctx = _frozen_ctx()
    ctx.frozen = False
    ctx.package_exec_status = {}
    ctx.package_exec_allowed_types = {}
    ctx.package_denied_exec_types = {}
    with (
        invocation_scope(),
        patch("apm_cli.install.exec_gate.check_executable_approval", side_effect=_gate),
        patch(
            "apm_cli.security.executables.prompt_executable_approval",
            side_effect=lambda pending, allow_executables, recommend: (
                answer if answer is _FULL else allow_executables
            ),
        ),
        patch("apm_cli.install.template.effective_allow_map", return_value=_FULL),
    ):
        judged = ask_trust_before_deploying(
            ctx, "acme/hooks", SimpleNamespace(), _PARTIAL, read_only=False
        )
        _gate("acme/hooks", None, judged, ctx=ctx)  # the real verdict the plan runs next

    assert ctx.package_exec_status == {"acme/hooks": status}
    assert ctx.package_exec_allowed_types.get("acme/hooks") == allowed


@pytest.mark.parametrize("planned", [True, False], ids=["two-approvals", "post-loop-only"])
def test_every_approval_of_one_install_is_saved_on_commit(
    a_terminal, tmp_path, monkeypatch: pytest.MonkeyPatch, planned: bool
) -> None:
    """#6825 review: an approval after the loop is staged with the one the question at
    the gate staged, so the commit saves both and never the older map alone."""
    import json

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.transaction import InstallTransaction
    from apm_cli.models.results import InstallResult

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    monkeypatch.setattr(
        "apm_cli.security.executables._legacy_approvals_path", lambda: tmp_path / "legacy.yml"
    )
    project = tmp_path / "project"
    project.mkdir()
    ctx = _frozen_ctx()
    ctx.frozen = False
    later = SimpleNamespace(
        package_name="acme/tools", package_key="acme/tools#2.0.0", exec_types=("bin",)
    )
    with invocation_scope():
        transaction = InstallTransaction(
            manifest_path=project / "apm.yml",
            apm_modules_dir=project / "apm_modules",
            validation=None,
            logger=None,
            acquire_lock=False,
            recover_deploys=False,
        )
        if planned:
            _stage_a_yes(ctx)
        ctx.blocked_executables[:] = [later]
        with patch(
            "apm_cli.security.executables.prompt_executable_approval",
            side_effect=lambda pending, allow_executables, recommend: {
                **allow_executables,
                "acme/tools": {"bin": True},
            },
        ):
            _run_executable_approval_prompt(ctx)
        transaction.complete(InstallResult())

    allow = json.loads(config.read_text(encoding="utf-8"))["executables"]["allow"]
    expected = {"acme/tools", "acme/hooks"} if planned else {"acme/tools"}
    assert set(allow) == expected


@pytest.mark.parametrize("meanwhile", ["deny-saved", "no-change-control"])
def test_a_commit_saves_only_its_approval_and_keeps_a_deny_saved_meanwhile(
    tmp_path, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    """#6802 (#6940 review, trust_question:170): the commit saves this command's
    approval onto the personal consent read at the commit, never the snapshot taken at
    the question. A deny saved in between (a post-install script) survives and the
    conflicting approval is not saved; an unrelated saved entry survives too. Control:
    with nothing saved meanwhile, the approval is saved."""
    import json

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.trust_question import persist_staged_trust, record_user_trust

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    other = {"acme/other": {"hooks": True}}
    config.write_text(json.dumps({"executables": {"allow": other, "deny": {}}}), encoding="utf-8")
    grant = {"acme/hooks": {"hooks": True}}
    with invocation_scope():
        assert record_user_trust({**other, **grant}, {}) is True
        if meanwhile == "deny-saved":
            config.write_text(
                json.dumps(
                    {"executables": {"allow": other, "deny": {"acme/hooks": {"hooks": True}}}}
                ),
                encoding="utf-8",
            )
        persist_staged_trust()

    saved = json.loads(config.read_text(encoding="utf-8"))["executables"]
    assert saved["allow"]["acme/other"] == {"hooks": True}
    if meanwhile == "deny-saved":
        assert saved["deny"] == {"acme/hooks": {"hooks": True}}
        assert "acme/hooks" not in saved["allow"]
    else:
        assert saved["allow"]["acme/hooks"] == {"hooks": True}


def test_an_approval_revoked_while_the_question_is_open_stays_revoked(
    a_terminal, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6802 (#6940 review, executables:1759): the commit's baseline is the consent the
    question was seeded from, read before it was asked. Another process that revokes
    an unrelated approval while the question is open is not undone by the commit,
    while the new approval is saved."""
    import json

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.trust_question import persist_staged_trust

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    unrelated = {"acme/other": {"hooks": True}}
    config.write_text(
        json.dumps({"executables": {"allow": unrelated, "deny": {}}}), encoding="utf-8"
    )

    def answer_yes_while_another_process_revokes(_pending, *, allow_executables, **_kw):
        config.write_text(json.dumps({"executables": {"allow": {}, "deny": {}}}), encoding="utf-8")
        return {**allow_executables, **_APPROVED}

    ctx = _frozen_ctx()
    ctx.frozen = False
    with (
        invocation_scope(),
        patch(
            "apm_cli.install.exec_gate.check_executable_approval",
            side_effect=lambda *a, **k: ctx.blocked_executables.append(_DECL),
        ),
        patch(
            "apm_cli.security.executables.prompt_executable_approval",
            side_effect=answer_yes_while_another_process_revokes,
        ),
        patch("apm_cli.install.template.effective_allow_map", return_value=_APPROVED),
    ):
        ask_trust_before_deploying(ctx, "acme/hooks", SimpleNamespace(), {}, read_only=False)
        persist_staged_trust()  # what the commit runs

    saved = json.loads(config.read_text(encoding="utf-8"))["executables"]["allow"]
    assert saved == _APPROVED


@pytest.mark.parametrize("meanwhile", ["alias-unchanged", "alias-edited-control"])
def test_a_re_approval_that_replaces_a_versioned_key_drops_the_stale_alias(
    tmp_path, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    """#6802 (#6940 review, executables:1782): a re-approval that replaces a versioned
    stored key removes that alias at the commit, so the next install never reads its
    stale pin. Control: an alias whose saved value changed meanwhile is kept, and the
    replacement is refused: both spell one package, so the edit is a concurrent change
    to the same consent (#6940 review, executables:1793)."""
    import json

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.trust_question import persist_staged_trust, record_user_trust

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    alias = {"acme/hooks#1.0.0": {"hooks": {"guard.json": "sha256:" + "1" * 64}}}
    config.write_text(json.dumps({"executables": {"allow": alias, "deny": {}}}), encoding="utf-8")
    renewed = {"acme/hooks": {"hooks": {"guard.json": "sha256:" + "2" * 64}}}
    edited = {"acme/hooks#1.0.0": {"hooks": {"guard.json": "sha256:" + "3" * 64}}}
    with invocation_scope():
        assert record_user_trust(renewed, {}) is True
        if meanwhile == "alias-edited-control":
            config.write_text(
                json.dumps({"executables": {"allow": edited, "deny": {}}}), encoding="utf-8"
            )
        persist_staged_trust()

    saved = json.loads(config.read_text(encoding="utf-8"))["executables"]["allow"]
    if meanwhile == "alias-unchanged":
        assert saved == renewed
    else:
        assert saved == edited


def test_a_deny_of_another_type_keeps_a_hooks_approval_saved(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6802 (#6940 review, executables:1793): a saved personal ``bin`` deny does not
    conflict with a hooks approval for the same package, so the commit saves the
    approval and keeps the deny (the next install does not ask again)."""
    import json

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.trust_question import persist_staged_trust, record_user_trust

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    deny = {"acme/hooks": {"bin": True}}
    config.write_text(json.dumps({"executables": {"allow": {}, "deny": deny}}), encoding="utf-8")
    grant = {"acme/hooks": {"hooks": True}}
    with invocation_scope():
        assert record_user_trust(grant, deny) is True
        persist_staged_trust()

    saved = json.loads(config.read_text(encoding="utf-8"))["executables"]
    assert saved["allow"] == grant
    assert saved["deny"] == deny


def test_a_bin_deny_saved_during_the_question_refuses_a_whole_plugin_pin(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """#6802 (#6940 review, executables:1808): a native plugin's approval is one
    whole-plugin pin, which grants its bin/ too. A bin deny saved while the question is
    open therefore conflicts with it: the commit keeps the deny and does not save the
    pin (the next install asks again rather than reporting an approval it refuses). The
    install still succeeds, and the refusal names the deny it hit and the existing
    remedy for changing consent, bound to the install's scope."""
    import json

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.trust_question import record_user_trust
    from apm_cli.models.results import InstallResult

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    config.write_text(json.dumps({"executables": {"allow": {}, "deny": {}}}), encoding="utf-8")
    pin = {"acme/clawd": {"plugin": "sha256:" + "4" * 64}}
    deny = {"acme/clawd": {"bin": True}}
    ctx = SimpleNamespace(scope=InstallScope.USER)
    with invocation_scope():
        ctx.transaction = _transaction(tmp_path / "project")
        assert record_user_trust(pin, {}, ctx=ctx) is True
        config.write_text(
            json.dumps({"executables": {"allow": {}, "deny": deny}}), encoding="utf-8"
        )
        result = ctx.transaction.complete(InstallResult())

    said = " ".join(" ".join(capsys.readouterr()).split())
    saved = json.loads(config.read_text(encoding="utf-8"))["executables"]
    assert result.committed is True
    assert saved["deny"] == deny
    assert "acme/clawd" not in saved["allow"]
    assert "approval of acme/clawd was not saved: your personal deny (bin)" in said, said
    assert "run 'apm approve -g --user acme/clawd'" in said, said


@pytest.mark.parametrize(
    ("meanwhile", "saved_meanwhile", "refused"),
    [
        (
            "versioned-alias-revoked",
            {"allow": {}, "deny": {}},
            True,
        ),
        (
            "deny-under-versioned-alias",
            {
                "allow": {"acme/hooks#1.0.0": {"hooks": True}},
                "deny": {"acme/hooks#1.0.0": {"hooks": True}},
            },
            True,
        ),
        (
            "deny-of-another-package-control",
            {
                "allow": {"acme/hooks#1.0.0": {"hooks": True}},
                "deny": {"acme/other#1.0.0": {"hooks": True}},
            },
            False,
        ),
    ],
)
def test_consent_changed_under_a_versioned_alias_refuses_its_replacement(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys, meanwhile, saved_meanwhile, refused
) -> None:
    """#6802 (#6940 review, executables:1793): the commit compares consent per package
    identity, as admission matches it. A re-approval stored as acme/hooks replaces the
    versioned alias acme/hooks#1.0.0. Revoking that alias, or denying it, while the
    question is open refuses the replacement, and the refusal names the deny. Control:
    a deny of another package does not block it."""
    import json

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.trust_question import persist_staged_trust, record_user_trust

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    alias = {"acme/hooks#1.0.0": {"hooks": True}}
    config.write_text(json.dumps({"executables": {"allow": alias, "deny": {}}}), encoding="utf-8")
    renewed = {"acme/hooks": {"hooks": True, "mcp": True}}
    with invocation_scope():
        assert record_user_trust(renewed, {}) is True
        config.write_text(json.dumps({"executables": saved_meanwhile}), encoding="utf-8")
        persist_staged_trust()

    said = " ".join(capsys.readouterr().out.split())
    saved = json.loads(config.read_text(encoding="utf-8"))["executables"]
    assert saved["deny"] == saved_meanwhile["deny"]
    if refused:
        assert saved["allow"] == saved_meanwhile["allow"], meanwhile
        assert "approval of acme/hooks was not saved" in said, said
    else:
        assert saved["allow"] == renewed, meanwhile
        assert "was not saved" not in said, said
    if meanwhile == "deny-under-versioned-alias":
        assert "your personal deny (hooks)" in said, said


def test_a_content_bound_key_is_never_merged_with_another_digest(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6940 review, executables:1793 (control): a content-bound key is its own consent
    group, so a revoke of another digest of the bundle does not refuse it and the other
    digest's entry is left as saved."""
    import json

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.trust_question import persist_staged_trust, record_user_trust

    config = tmp_path / "config.json"
    monkeypatch.setattr("apm_cli.security.executables._user_config_file", lambda: config)
    old = "_local/bundle@sha256:" + "a" * 64
    new = "_local/bundle@sha256:" + "b" * 64
    config.write_text(
        json.dumps({"executables": {"allow": {old: {"hooks": True}}, "deny": {}}}),
        encoding="utf-8",
    )
    with invocation_scope():
        assert record_user_trust({old: {"hooks": True}, new: {"hooks": True}}, {}) is True
        config.write_text(json.dumps({"executables": {"allow": {}, "deny": {}}}), encoding="utf-8")
        persist_staged_trust()

    saved = json.loads(config.read_text(encoding="utf-8"))["executables"]["allow"]
    assert saved == {new: {"hooks": True}}
