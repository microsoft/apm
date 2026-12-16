"""`apm init --discover --global` finds user skills for every target install -g serves (#6784).

The shipped CLI, an isolated HOME. pi, hermes and antigravity place user skills
outside ``~/.agents/skills`` (``~/.pi/agent/skills``, ``~/.hermes/skills``,
``~/.gemini/config/skills``); discovery read none of them. The control pins the
exact findings for the roots that already worked, at both scopes, so the fix
changes nothing for them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

_SKILL = b"---\nname: demo\ndescription: d\n---\nBody\n"
_DISCOVER = ("init", "--discover", "--format", "json")
# The roots that already worked before #6784, at both scopes.
_WORKING = (".agents/skills", ".claude/skills", ".grok/skills", ".kiro/skills")


def _env(tmp_path: Path) -> IsolatedApmEnvironment:
    return IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))


def _discover(env: IsolatedApmEnvironment, apm: Path, cwd: Path, *flags: str) -> CommandResult:
    return ApmLifecycleRunner((str(apm),)).run(
        (*_DISCOVER, *flags), cwd=cwd, env=env.subprocess_env()
    )


def _declared(report: dict, root: str, name: str) -> Path:
    """The dependency path discovery records: project-relative, or absolute at --global."""
    if report["scope"] == "global":
        return Path(report["root"]) / root / name
    return Path(f"./{root}/{name}")


def _skill(base: Path, root: str, name: str = "demo") -> None:
    (base / root / name).mkdir(parents=True)
    (base / root / name / "SKILL.md").write_bytes(_SKILL)


@pytest.mark.parametrize(
    "root",
    [".pi/agent/skills", ".hermes/skills", ".gemini/config/skills"],
    ids=["pi", "hermes", "antigravity"],
)
def test_discover_global_finds_the_user_skill_install_g_places(
    tmp_path: Path, apm_binary_path: Path, root: str
) -> None:
    env = _env(tmp_path)
    _skill(env.home, root)
    cwd = env.work_root / "cwd"
    cwd.mkdir()

    result = _discover(env, apm_binary_path, cwd, "--global")

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)

    found = {f["path"]: (f["status"], f["kind"]) for f in report["findings"]}
    assert found.get(f"{root}/demo") == ("supported", "package"), sorted(found)
    assert [Path(a["path"]) for a in report["additions"]] == [_declared(report, root, "demo")]
    assert (env.home / root / "demo" / "SKILL.md").read_bytes() == _SKILL


@pytest.mark.parametrize("scope", ["project", "global"])
def test_discover_findings_for_the_roots_that_already_worked_are_unchanged(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """Control for #6784: the same findings, field for field, as before the fix."""
    env = _env(tmp_path)
    cwd = env.work_root / "project"
    cwd.mkdir()
    base = env.home if scope == "global" else cwd
    for index, root in enumerate(_WORKING):
        _skill(base, root, f"demo{index}")

    result = _discover(env, apm_binary_path, cwd, *(("--global",) if scope == "global" else ()))

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)

    assert report["scope"] == scope
    expected = sorted(enumerate(_WORKING), key=lambda item: item[1])
    findings = [
        {**finding, "dependency": Path(finding["dependency"]["path"])}
        for finding in report["findings"]
    ]
    assert findings == [
        {
            "dependency": _declared(report, root, f"demo{index}"),
            "kind": "package",
            "path": f"{root}/demo{index}",
            "reason": "Existing local package; only a dependency will be added.",
            "status": "supported",
        }
        for index, root in expected
    ], report["findings"]
    assert [Path(a["path"]) for a in report["additions"]] == [
        _declared(report, root, f"demo{index}") for index, root in expected
    ]
