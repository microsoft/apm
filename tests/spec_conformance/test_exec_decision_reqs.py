"""req-sc-009 / req-sc-014 through the one executable trust owner (#4018).

The install gate fails closed: only an explicit authorization (the gate
disabled because no layer opted in) approves every executable; a missing or
omitted approvals map approves nothing. Bin deployment composes the gate's
verdict with per-invocation consent, and the gate wins.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import apm_cli.security.executables as ex
from apm_cli.install.exec_gate import check_executable_approval, resolve_bin_skip
from apm_cli.security.executables import build_exec_trust_context, materialize_exec_map

PKG = "acme/tools"


@pytest.fixture(autouse=True)
def _isolated_user_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "_user_config_file", lambda: tmp_path / "config.json")
    monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "approvals.yml")


def _package(root: Path) -> SimpleNamespace:
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    return SimpleNamespace(
        dependency_ref=None, package=SimpleNamespace(name=PKG, version=""), install_path=root
    )


def _allow_map(project_data):
    return materialize_exec_map(build_exec_trust_context(policy=None, project_data=project_data))


@pytest.mark.req("req-sc-009")
@pytest.mark.parametrize(
    ("allow_map", "expected"),
    [
        (lambda: _allow_map({"executables": {"allow": {}}}), (False,) * 5),
        (lambda: _allow_map({"executables": {"allow": {PKG: {"bin": True}}}}), (False, True)),
        (lambda: None, (False,) * 5),
        (lambda: _allow_map(None), (True,) * 5),
    ],
    ids=["unlisted-denied", "listed-type-approved", "missing-map-denied", "gate-disabled"],
)
def test_executable_gate_fails_closed_without_explicit_authorization(
    tmp_path: Path, allow_map, expected
) -> None:
    approvals = check_executable_approval(PKG, _package(tmp_path / "pkg"), allow_map())
    assert approvals[: len(expected)] == expected


@pytest.mark.req("req-sc-009")
def test_a_skill_whose_frontmatter_declares_hooks_is_a_hooks_primitive(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    for name, frontmatter in (("hooked", "hooks:\n  Stop: []\n"), ("plain", "")):
        (root / ".apm" / "skills" / name).mkdir(parents=True)
        (root / ".apm" / "skills" / name / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: d\n{frontmatter}---\n", encoding="ascii"
        )
    (root / "apm.yml").write_text("name: tools\nversion: 1.0.0\n", encoding="ascii")

    declared = ex.scan_package_executables(root, PKG, "1.0.0", skill_hooks=True)
    approvals = check_executable_approval(
        PKG,
        SimpleNamespace(
            dependency_ref=None, package=SimpleNamespace(name=PKG, version=""), install_path=root
        ),
        _allow_map({"executables": {"allow": {}}}),
    )

    assert declared.exec_types == ["hooks"]
    assert declared.hook_details == [".apm/skills/hooked/SKILL.md"]
    assert approvals[0] is False


@pytest.mark.req("req-sc-009")
def test_a_hooked_skill_behind_a_linked_folder_is_no_hooks_item(tmp_path: Path) -> None:
    outside = tmp_path / "outside" / "linked"
    outside.mkdir(parents=True)
    (outside / "SKILL.md").write_text("---\nname: linked\nhooks: {}\n---\n", encoding="ascii")
    root = tmp_path / "pkg"
    root.mkdir()
    (root / "apm.yml").write_text("name: tools\nversion: 1.0.0\n", encoding="ascii")
    (root / "skills").symlink_to(outside.parent, target_is_directory=True)

    declared = ex.scan_package_executables(root, PKG, "1.0.0", skill_hooks=True)

    assert declared.exec_types == []


@pytest.mark.req("req-sc-014")
@pytest.mark.parametrize(
    ("bin_approved", "trust_bin", "non_interactive", "expected"),
    [
        (True, None, True, (True, "not_trusted")),
        (True, True, True, (False, None)),
        (True, False, False, (True, "not_trusted")),
        (False, True, False, (True, "not_approved")),
    ],
    ids=["non-tty-default-deny", "opt-in", "opt-out", "gate-wins"],
)
def test_bin_consent_composes_after_the_gate(
    bin_approved, trust_bin, non_interactive, expected
) -> None:
    assert resolve_bin_skip(bin_approved, trust_bin, non_interactive=non_interactive) == expected


@pytest.mark.req("req-sc-009")
@pytest.mark.parametrize(
    ("allow", "expected"),
    [({}, {"acme/tools": ("not approved", ("lsp",))}), ({PKG: {"lsp": True}}, {})],
    ids=["unlisted-retired-with-its-kind", "listed-kept"],
)
def test_gate_retirement_withholds_each_unapproved_executable_kind(
    tmp_path: Path, allow, expected
) -> None:
    """#4567: a survivor deployed before the gate opted in loses each unapproved kind."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.exec_gate import locked_hooks_retired
    from apm_cli.utils.yaml_io import dump_yaml

    modules = tmp_path / "apm_modules"
    (modules / PKG).mkdir(parents=True)
    server = {
        "name": "s",
        "command": "inert",
        "args": ["--stdio"],
        "extensionToLanguage": {".x": "x"},
    }
    dump_yaml(
        {"name": "tools", "version": "1.0.0", "dependencies": {"lsp": [server]}},
        modules / PKG / "apm.yml",
    )
    lockfile = LockFile()
    lockfile.add_dependency(LockedDependency(repo_url=PKG, resolved_commit="a" * 40))
    trust = build_exec_trust_context(policy=None, project_data={"executables": {"allow": allow}})

    assert locked_hooks_retired(lockfile, modules, lambda: trust, pinned=set()) == expected


@pytest.mark.req("req-sc-009")
def test_gate_retirement_names_only_the_kinds_the_lock_recorded_as_deployed(
    tmp_path: Path,
) -> None:
    """#4567: a kind the lock never recorded as deployed is not reported as removed."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.exec_gate import locked_hooks_retired
    from apm_cli.utils.yaml_io import dump_yaml

    package = tmp_path / "apm_modules" / PKG
    hooks = package / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "session.json").write_text(
        '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo"}]}]}}',
        encoding="utf-8",
    )
    server = {"name": "s", "command": "inert", "args": [], "extensionToLanguage": {".x": "x"}}
    dump_yaml(
        {"name": "tools", "version": "1.0.0", "dependencies": {"lsp": [server]}},
        package / "apm.yml",
    )
    lockfile = LockFile()
    lockfile.add_dependency(
        LockedDependency(
            repo_url=PKG,
            resolved_commit="a" * 40,
            exec_status=ex.TRUST_GATED,
            exec_allowed_types=["hooks"],
        )
    )
    trust = build_exec_trust_context(policy=None, project_data={"executables": {"allow": {}}})

    retired = locked_hooks_retired(lockfile, tmp_path / "apm_modules", lambda: trust, pinned=set())

    assert retired == {"acme/tools": ("not approved", ("hooks",))}


@pytest.mark.req("req-sc-009")
@pytest.mark.parametrize(
    ("deployed_files", "expected"),
    [
        pytest.param([".claude/hooks/session.json"], ("hooks",), id="claude-only-no-canvas"),
        pytest.param(
            [".github/hooks/session.json", ".github/extensions/pcanvas/extension.mjs"],
            ("hooks", "canvas"),
            id="copilot-canvas-deployed",
        ),
    ],
)
def test_gate_retirement_names_canvas_only_with_deployment_evidence(
    tmp_path: Path, deployed_files, expected
) -> None:
    """#4816: canvas is named only when the lock records a deployed canvas file."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.exec_gate import locked_hooks_retired
    from apm_cli.utils.yaml_io import dump_yaml

    package = tmp_path / "apm_modules" / PKG
    hooks = package / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "session.json").write_text(
        '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo"}]}]}}',
        encoding="utf-8",
    )
    canvas = package / ".apm" / "extensions" / "pcanvas"
    canvas.mkdir(parents=True)
    (canvas / "extension.mjs").write_text("export default () => 'p';\n", encoding="utf-8")
    dump_yaml({"name": "tools", "version": "1.0.0"}, package / "apm.yml")
    lockfile = LockFile()
    lockfile.add_dependency(
        LockedDependency(repo_url=PKG, resolved_commit="a" * 40, deployed_files=deployed_files)
    )
    trust = build_exec_trust_context(policy=None, project_data={"executables": {"allow": {}}})

    retired = locked_hooks_retired(lockfile, tmp_path / "apm_modules", lambda: trust, pinned=set())

    assert retired == {PKG: ("not approved", expected)}


@pytest.mark.req("req-sc-014")
@pytest.mark.parametrize("marker", ["CI", "GITHUB_ACTIONS", "TRAVIS", "JENKINS_URL", "BUILDKITE"])
def test_a_ci_runner_never_asks_for_consent_on_its_terminal(marker: str) -> None:
    """A CI run is non-interactive whatever terminal it attaches: any CI marker keeps
    the consent question unasked, so the non-interactive default (deny) applies; the
    E2E harness switch alone does not."""
    from types import SimpleNamespace

    from apm_cli.utils.env_prompt import CI_ENV_MARKERS, trust_prompt_allowed

    assert marker in CI_ENV_MARKERS
    terminal = SimpleNamespace(isatty=lambda: True)
    os_environ = {"APM_E2E_TESTS": "1"}
    from apm_cli.utils import env_prompt

    pins = env_prompt._STDOUT_TTY_PINS
    pins.append(True)
    try:
        assert trust_prompt_allowed(os_environ, stdin=terminal) is True
        assert trust_prompt_allowed({**os_environ, marker: "1"}, stdin=terminal) is False
    finally:
        pins.pop()
