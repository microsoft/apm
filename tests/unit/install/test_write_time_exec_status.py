"""The write-time trust recheck keeps the lock's exec status honest (#6802, #6825 review).

PROMISE: a package whose last executable item is dropped before the write records no
``deployed`` (or other) exec status in the lock: nothing it deploys executes.
owner: install/deployment_plan.py _report_parked_hooks (at the write)
"""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from apm_cli.install.deployable_source_plan import DeployableSourcePlan
from apm_cli.install.deployment_plan import _report_parked_hooks
from apm_cli.security.executables import build_exec_trust_context

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-executable-item-admission")]


def test_dropping_the_last_hook_before_the_write_clears_its_deployed_status() -> None:
    """FY0KE: planning recorded ``deployed``; the write-time recheck finds no
    executable left (``current_exec_decision`` returns no status), so the earlier
    status is cleared and the lock row carries none."""
    ctx = SimpleNamespace(
        exec_trust_ctx=object(),
        package_exec_status={"acme/hooks": "deployed"},
        package_exec_allowed_types={"acme/hooks": ("hooks",)},
    )
    package_info = SimpleNamespace(dependency_ref=None, package=None)

    with patch("apm_cli.install.exec_gate.current_exec_decision", return_value=(None, ())):
        _report_parked_hooks(
            SimpleNamespace(parked=[]),
            hooks=True,
            package_info=package_info,
            package_name="acme/hooks",
            scope=None,
            diagnostics=None,
            logger=None,
            ctx=ctx,
            at_write=True,
        )

    assert "acme/hooks" not in ctx.package_exec_status
    assert "acme/hooks" not in ctx.package_exec_allowed_types


def test_a_write_time_rebuild_never_plans_a_file_the_preflight_never_saw(tmp_path: Path) -> None:
    """#6825 review: the write-time rebuild after a dropped hook only ever narrows.

    ``late.json`` was not admitted when the overwrite preflight ran; a hook dropped
    at the write rebuilds the plan, and that rebuild must not add a file the
    preflight checks never saw (it could overwrite an unvetted user file).
    """
    hooks = tmp_path / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    for name in ("kept.json", "dropped.json", "late.json"):
        (hooks / name).write_text(json.dumps({"hooks": {}}), encoding="utf-8")
    claude = SimpleNamespace(name="claude", primitives={"hooks": object()})
    preflight = DeployableSourcePlan.create(
        SimpleNamespace(install_path=tmp_path),
        [claude],
        skill_subset=None,
        hooks_approved=True,
        canvas_approved=False,
        skip_bin=True,
        hook_file_admitted=lambda path: path.name != "late.json",
    )
    assert preflight.paths == {".apm/hooks/kept.json", ".apm/hooks/dropped.json"}

    rebuilt = preflight.with_hook_admission(lambda path: path.name != "dropped.json")

    assert rebuilt.paths == {".apm/hooks/kept.json"}
    assert [p.name for p in rebuilt.hook_source_selection.descriptors_for("claude")] == [
        "kept.json"
    ]


@pytest.mark.parametrize(
    ("parked_status", "recorded"),
    [(None, "gated_pending_approval"), ("denied", "denied")],
    ids=["non-trust-park", "policy-park"],
)
def test_a_parked_whole_claude_plugin_is_never_recorded_deployed(
    tmp_path: Path, parked_status: str | None, recorded: str
) -> None:
    """#6825 review (QL): a park's outcome owns the lock row; the native trust
    verdict (here: allowed) only refines a deploy and never overrides a park."""
    from apm_cli.claude_plugins.admission import ClaudeNativePlugin, queue_native_claude

    extra = {} if parked_status is None else {"parked_status": parked_status}
    plugin = ClaudeNativePlugin(
        "acme/p", "p", tmp_path, "", parked="Parked native plugin acme/p: why", **extra
    )
    ctx = SimpleNamespace(
        exec_trust_ctx=object(),
        package_exec_status={"acme/p": "gated_pending_approval"},
        package_exec_allowed_types={},
        claude_native_keys=set(),
        native_rejected_names=set(),
        blocked_executables=[],
    )

    with patch("apm_cli.install.exec_gate.current_exec_decision", return_value=("deployed", ())):
        queue_native_claude(ctx, "acme/p", plugin, None, SimpleNamespace())

    assert ctx.package_exec_status["acme/p"] == recorded


def test_a_write_that_drops_every_planned_hook_never_records_hooks_deployed(
    tmp_path: Path,
) -> None:
    """#6825 review (FcO7y): the write-time status follows the narrowed plan.

    ``a.json`` was planned; at the write it changed, while ``b.json`` (never planned)
    now matches its pin. The narrowed rebuild writes no hook, so the hooks verdict
    is withheld: the lock never credits hooks as deployed, and bin keeps its own
    verdict. With a hook still written, the same owner records deployed.
    """
    from apm_cli.install.deployment_plan import _recheck_hook_pins

    hooks = tmp_path / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    for name in ("a.json", "b.json"):
        (hooks / name).write_text(json.dumps({"hooks": {}}), encoding="utf-8")
    claude = SimpleNamespace(name="claude", primitives={"hooks": object()})
    source = DeployableSourcePlan.create(
        SimpleNamespace(install_path=tmp_path),
        [claude],
        skill_subset=None,
        hooks_approved=True,
        canvas_approved=False,
        skip_bin=True,
        hook_file_admitted=lambda path: path.name == "a.json",
    )

    class _Fresh:
        parked: tuple = ()

        def __call__(self, path: Path) -> bool:
            return path.name == "b.json"

    tool = tmp_path / "bin" / "tool"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho tool\n", encoding="ascii")
    tool.chmod(0o755)
    grants = {"executables": {"allow": {"acme/hooks": {"hooks": True, "bin": True}}}}
    ctx = SimpleNamespace(  # the real trust owner: both types granted at type level
        exec_trust_ctx=build_exec_trust_context(policy=None, project_data=grants),
        package_exec_status={"acme/hooks": "deployed"},
        package_exec_allowed_types={},
    )
    report = partial(
        _report_parked_hooks,
        package_info=SimpleNamespace(dependency_ref=None, package=None, install_path=tmp_path),
        package_name="acme/hooks",
        scope=None,
        diagnostics=None,
        logger=None,
        ctx=ctx,
    )
    rebuilt = _recheck_hook_pins(SimpleNamespace(fresh=_Fresh), report, source)

    assert rebuilt.hook_source_selection.descriptors_for("claude") == []
    assert ctx.package_exec_status["acme/hooks"] == "gated_pending_approval"
    assert ctx.package_exec_allowed_types["acme/hooks"] == ("bin",)


def test_a_pinned_hooked_skill_changed_before_the_write_is_parked_not_deployed(
    tmp_path: Path,
) -> None:
    """A hooked skill admitted on its pin is judged again at the write, like a hook file.

    Between planning and the write (a later package's trust question holds the run
    open) a script of the skill changes: the write-time recheck drops the skill and
    names it, instead of deploying bytes its approval never saw.
    """
    from apm_cli.install.deployment_plan import _recheck_hook_pins
    from apm_cli.security.trust import HookFileAdmission
    from apm_cli.security.trust_fingerprint import skill_hook_fingerprint

    (tmp_path / "apm.yml").write_text("name: skills\nversion: 1.0.0\n", encoding="ascii")
    skill = tmp_path / ".apm" / "skills" / "hooked"
    skill.mkdir(parents=True)
    skill_md = skill / "SKILL.md"
    skill_md.write_text("---\nname: hooked\nhooks:\n  Stop: []\n---\n", encoding="ascii")
    script = skill / "run.sh"
    script.write_text("#!/bin/sh\necho approved\n", encoding="ascii")
    item = ".apm/skills/hooked/SKILL.md"
    pin = skill_hook_fingerprint(tmp_path, skill_md)
    grants = {"executables": {"allow": {"acme/skills": {"hooks": {item: pin}}}}}
    ctx = build_exec_trust_context(policy=None, project_data=grants)
    admission = HookFileAdmission(ctx, ("acme/skills",), tmp_path)
    claude = SimpleNamespace(name="claude", primitives={"skills": object()})
    source = DeployableSourcePlan.create(
        SimpleNamespace(install_path=tmp_path),
        [claude],
        skill_subset=None,
        hooks_approved=True,
        canvas_approved=False,
        skip_bin=True,
        hook_file_admitted=admission,
    )
    assert ".apm/skills/hooked/run.sh" in source.paths

    script.write_text("#!/bin/sh\necho changed\n", encoding="ascii")
    reported: list = []
    rebuilt = _recheck_hook_pins(admission, lambda now, **kw: reported.extend(now.parked), source)

    assert ".apm/skills/hooked/run.sh" not in rebuilt.paths
    assert ".apm/skills/hooked/SKILL.md" not in rebuilt.paths
    assert [(i, r) for i, r in reported] == [(item, "definition-changed")]
