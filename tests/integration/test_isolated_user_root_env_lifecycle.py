"""The isolated test environment never lets a harness user-root variable escape (#6371).

APM relocates user-scope deployment when a harness user-root variable is set
(``USER_ROOT_VARIABLES`` in ``apm_cli.integration.targets``). A machine that
runs the suite with one of them set (an agent runner with ``COPILOT_HOME``, a
developer with ``CLAUDE_CONFIG_DIR``) must not see a lifecycle test write into
that real directory: ``IsolatedApmEnvironment`` strips or pins every catalog
variable, so a user-scope install lands under the scenario's own home.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.integration.targets import USER_ROOT_VARIABLES
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I5"),
    pytest.mark.promise("P-OWN-harness-user-root-resolution"),
]

_SKILL = "---\nname: isolation-skill\ndescription: Isolation probe.\n---\nUse it.\n"
_AGENT = "---\nname: isolation-agent\ndescription: Isolation probe.\n---\nAct.\n"
_INSTRUCTION = '---\napplyTo: "**"\ndescription: Isolation probe.\n---\nBe terse.\n'


def _tree(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*")}


@pytest.mark.parametrize("target", sorted(USER_ROOT_VARIABLES))
def test_inherited_user_root_variable_never_redirects_a_user_scope_install(
    target: str,
    tmp_path: Path,
    apm_binary_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variable = USER_ROOT_VARIABLES[target]
    # A real-looking harness home on the "machine", outside every scenario root.
    machine_root = tmp_path / "machine"
    sentinel = machine_root / variable.default_dir
    sentinel.mkdir(parents=True)
    (sentinel / "settings.json").write_text("{}\n", encoding="utf-8")
    before = _tree(machine_root)
    monkeypatch.setenv(variable.env_var, str(machine_root if variable.xdg_subdir else sentinel))

    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    factory = LocalPackageFactory(isolated.package_root)
    package = factory.create("isolation-pkg", targets=(target,))
    factory.add_skill(package, "isolation-skill", _SKILL)
    factory.add_agent(package, "isolation-agent", _AGENT)
    factory.add_instruction(package, "isolation-rule", _INSTRUCTION)
    runner = ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=600)

    result = runner.run(
        ("install", str(package.root), "--global", "--target", target),
        scenario_id=f"user-root-isolation-{target}",
        cwd=isolated.work_root,
        env=isolated.subprocess_env(),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert _tree(machine_root) == before, (
        f"{variable.env_var} leaked into the isolated environment: user-scope install "
        f"wrote {sorted(_tree(machine_root) - before)} under {machine_root}"
    )
    default_root = isolated.home / variable.default_dir
    deployed = {path for path in _tree(default_root) if "isolation-" in path}
    assert deployed, f"no {target} user-scope deployment under {default_root}"
