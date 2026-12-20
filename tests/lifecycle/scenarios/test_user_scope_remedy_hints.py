"""A command run at user scope prints every remedy in its -g form (#7365).

Each printed remedy is run verbatim from the user-scope working directory (no
apm.yml there) and reaches its stated outcome; the project-scope run of the same
state prints, and converges on, the project form.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world.contract import World
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-remediation-advice", "P-INV-I8"),
]

_PACKAGE = "p-skill:git"
_DEAD_PROXY = "http://127.0.0.1:9"
_PREVIEW_HINT = re.compile(r"Run '(apm [^']*)' to resolve the full dependency plan")
_QUOTED_INSTALL = re.compile(r"'(apm install[^']*)'")


def _output(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _root(world: World, scope: str) -> Path:
    return world.apm_home if scope == "user" else world.project


def _cwd(world: World, scope: str) -> Path:
    return driver.command_cwd(world, scope)


def _declare(world: World, scope: str) -> None:
    """Declare the git package in the scope's apm.yml without installing it."""
    manifest = _root(world, scope) / "apm.yml"
    if manifest.is_file():
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    else:
        project = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
        data = {"name": "user", "version": "1.0.0", "targets": project.get("targets")}
        manifest.parent.mkdir(parents=True, exist_ok=True)
    data.setdefault("dependencies", {})["apm"] = [world.packages[_PACKAGE].spec]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _run_verbatim(world: World, line: str, scope: str):
    """Run a printed command exactly as printed, from the scope's working directory."""
    args = shlex.split(line)
    assert args[0] == "apm", line
    return _run_unjudged(world, args[1:], scope)


def _run_unjudged(world: World, args: list[str], scope: str):
    """Run *args* exactly, outside the driver's scope flag injection and law checks."""
    if scope == "user":
        driver.seed_world_homes(world)
    runner = ApmLifecycleRunner(driver.driver_command(), timeout_seconds=driver.TIMEOUT_SECONDS)
    return runner.run(
        tuple(args),
        cwd=_cwd(world, scope),
        env=driver.driver_env(world.env),
        scenario_id="lifecycle-printed-hint",
    )


@pytest.mark.parametrize(
    ("scope", "printed"), [("user", "apm install -g"), ("project", "apm install")]
)
def test_an_incomplete_preview_names_the_install_of_its_scope(
    lifecycle_world: World, scope: str, printed: str
) -> None:
    """A dry run that cannot resolve the plan prints the install of its own scope, and
    that command, run as printed, resolves and locks it. Red on main c398a101 at user
    scope: the preview prints 'apm install', which exits 1 there."""
    world = lifecycle_world
    _declare(world, scope)
    saved = {name: world.env.get(name) for name in ("HTTPS_PROXY", "https_proxy")}
    world.env.update({"HTTPS_PROXY": _DEAD_PROXY, "https_proxy": _DEAD_PROXY})
    try:
        preview = driver.run(world, ["install", "--dry-run"], scope=scope)
    finally:
        for name, value in saved.items():
            if value is None:
                world.env.pop(name, None)
            else:
                world.env[name] = value

    output = _output(preview)
    assert preview.returncode == 0, output
    hints = _PREVIEW_HINT.findall(output)  # the preview detail line and the summary
    assert hints and set(hints) == {printed}, output

    ran = _run_verbatim(world, printed, scope)
    assert ran.returncode == 0, _output(ran)
    assert (_root(world, scope) / "apm.lock.yaml").is_file(), _output(ran)


def _drop_one_recorded_file(lock_path: Path) -> None:
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    rows = [row for row in lock.get("dependencies", []) if row.get("deployed_files")]
    assert rows, lock
    rows[0]["deployed_files"] = rows[0]["deployed_files"][1:]
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")


def test_a_frozen_mismatch_at_user_scope_names_the_user_scope_install(
    lifecycle_world: World,
) -> None:
    """A user-scope frozen install that deploys a file apm.lock.yaml does not record is
    refused, and every install it advises (plain and --no-frozen) carries -g: each, run
    as printed, succeeds, and the frozen install then passes. Red on main c398a101:
    the refusal prints 'apm install --no-frozen', which exits 1 there. The project form
    of the same remedy is pinned by the unit cells and the dry-run project leg."""
    world = lifecycle_world
    scope = "user"
    _declare(world, scope)
    installed = driver.run(world, ["install"], scope=scope)
    assert installed.returncode == 0, _output(installed)
    _drop_one_recorded_file(_root(world, scope) / "apm.lock.yaml")

    refused = driver.run(world, ["install", "--frozen"], scope=scope)
    output = _output(refused)
    assert refused.returncode == 1, output
    advised = _QUOTED_INSTALL.findall(output)
    assert advised, output
    assert all(shlex.split(line)[2:3] == ["-g"] for line in advised), advised

    assert any("--no-frozen" in line for line in advised), advised
    for line in dict.fromkeys(advised):  # every advised install, as printed, in order
        ran = _run_verbatim(world, line, scope)
        assert ran.returncode == 0, (line, _output(ran))
    again = driver.run(world, ["install", "--frozen"], scope=scope)
    assert again.returncode == 0, _output(again)


def test_deps_update_at_user_scope_points_at_the_user_scope_update(lifecycle_world: World) -> None:
    """The deprecation line of 'apm deps update -g' names 'apm update -g', which, run as
    printed from outside a project, updates the user installation. Red on 5eacc14a:
    the line was rendered before the scope was bound."""
    world = lifecycle_world
    _declare(world, "user")
    result = driver.run(world, ["deps", "update"], scope="user")
    output = _output(result)
    advised = re.findall(r"'(apm update[^']*)'", output)
    assert advised[:1] == ["apm update -g"], output

    ran = _run_verbatim(world, advised[0], "user")
    assert ran.returncode == 0, _output(ran)


def test_lock_export_at_user_scope_names_the_user_scope_lock(lifecycle_world: World) -> None:
    """'apm lock export -g' with no user lockfile advises 'apm lock -g'; run as printed,
    it writes the lockfile and the export then succeeds. Red on 5eacc14a: export
    printed 'apm lock', which fails outside a project."""
    world = lifecycle_world
    _declare(world, "user")
    export = ["lock", "export", "--format", "cyclonedx"]
    refused = driver.run(world, export, scope="user")
    output = _output(refused)
    assert refused.returncode != 0, output
    advised = re.findall(r"'(apm lock[^']*)'", output)
    assert advised == ["apm lock -g"], output

    ran = _run_verbatim(world, advised[0], "user")
    assert ran.returncode == 0, _output(ran)
    assert (world.apm_home / "apm.lock.yaml").is_file(), _output(ran)
    again = driver.run(world, export, scope="user")
    assert again.returncode == 0, _output(again)


def test_a_user_scope_copilot_app_workflow_names_the_project_install(
    lifecycle_world: World,
) -> None:
    """'apm install -g' of a Copilot App workflow package advises binding it from a
    project: the remedy stays the project command (it is flagged project-only), and,
    run as printed in the project, it succeeds. Red on 5eacc14a: the owner turned it
    into 'apm install -g' next to '(without --global)'."""
    from tests.utils.copilot_app_db import seed_copilot_app_db

    world = lifecycle_world
    seed_copilot_app_db(world.home / ".copilot" / "data.db")
    enabled = driver.run(world, ["experimental", "enable", "copilot-app"])
    assert enabled.returncode == 0, _output(enabled)
    package = world.root / "flow"
    (package / ".apm" / "prompts").mkdir(parents=True)
    (package / "apm.yml").write_text("name: flow\nversion: 1.0.0\n", encoding="utf-8")
    (package / ".apm" / "prompts" / "hello.prompt.md").write_text(
        "---\ndescription: Hi\ninterval: manual\n---\nSay hi.\n", encoding="utf-8"
    )

    # Unjudged: the install writes its workflow rows into the App's database by design
    # ("warn but proceed"), and Law A judges that database as one user-owned file
    # (Law A copilot-app DB rows, 1.1 test-infra card).
    installed = _run_unjudged(
        world, ["install", "-g", str(package), "--target", "copilot-app", "--verbose"], "user"
    )
    output = _output(installed)
    advised = re.findall(r"run '(apm [^']*)' to bind the workflows to that project", output)
    assert advised == ["apm install"], output

    ran = _run_verbatim(world, advised[0], "project")
    assert ran.returncode == 0, _output(ran)
