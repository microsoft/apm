"""A converged install writes nothing, not even byte-identical bytes (#4790).

PROMISE: P-LAW-idempotency.byte_stable -- repeating a converged operation leaves
durable bytes unchanged; P-INV-I2 -- idempotence (source: CHANGELOG 0.38.0
"Fixed": a converged ``apm install`` no longer rewrites identical
``apm_modules/*/.apm-pin`` cache markers, so a no-op install writes nothing).

Every digest-based no-write oracle is blind to a rewrite of identical bytes, so
this cell compares identity stamps (inode, mtime_ns, ctime_ns; ``snapshot.capture_stamps``)
of the cache markers, the lock and every deployed file across a repeated install;
tests/quality/test_oracle_compile_record.py holds the stamp oracle's own controls.

PROMISE: P-OWN-test-harness-launch -- the PR-time driver starts the shipped
``apm`` entrypoint, so a converged install replays its verified-state record
as it does for users (source: .apm/architecture/owners/contracts-tooling.json,
src/apm_cli/entrypoint.py; #6295). ``python -m apm_cli.cli`` never records nor
replays, so the replay cell fails on that driver.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path, PurePosixPath

import pytest
import yaml

from apm_cli.utils.path_security import descriptor_walk_supported
from tests.lifecycle import driver
from tests.lifecycle.oracles import project_stamps, project_writes
from tests.lifecycle.scenarios._kit import Scenario
from tests.lifecycle.snapshot import capture_stamps, touched
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.services import ORG
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-idempotency.byte_stable", "P-INV-I2", "P-OWN-test-harness-launch"),
]

_PINS = ("apm_modules/**/.apm-pin",)
_HIT = "[i] verdict record: hit"
_DURABLE = ("apm.lock.yaml", ".github/**/*", ".agents/**/*", ".claude/**/*", "AGENTS.md")


def _ok(world: World, *argv: str) -> str:
    result = driver.run(world, argv)
    assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"
    return result.stdout + result.stderr


@pytest.mark.parametrize("scope", ["cache-markers", "lock-and-deployed"])
def test_a_converged_install_touches_no_file(lifecycle_world: World, scope: str) -> None:
    world = lifecycle_world
    _ok(world, "install", world.packages["p-skill:git"].spec)
    _ok(world, "install")
    patterns = _PINS if scope == "cache-markers" else _DURABLE
    before = capture_stamps(world.project, patterns)
    assert before, f"precondition: nothing matched {patterns}"

    result = driver.run(world, ("install",))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    rewritten = touched(before, capture_stamps(world.project, patterns))
    assert not rewritten, "a converged install wrote:\n" + "\n".join(rewritten) + f"\n{output}"


def test_a_converged_install_replays_its_record_and_still_touches_nothing(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = lifecycle_world
    _record_on(world)
    scenario = Scenario(world, ("p-skill:git",))
    scenario.run("install p-skill:git", exit=0)
    scenario.assert_deployed()

    # Only plain install can record this checkout. The next plain install must replay it.
    verdicts = world.apm_home / "verdicts"
    assert not list(verdicts.glob("*.json"))
    before = capture_stamps(world.project, (*_PINS, *_DURABLE))
    assert "apm.lock.yaml" in before and any(path.endswith("/.apm-pin") for path in before)
    _ok(world, "install")
    records = list(verdicts.glob("*.json"))
    assert len(records) == 1, f"expected one verdict record after convergence: {records}"
    assert not touched(before, capture_stamps(world.project, (*_PINS, *_DURABLE)))
    monkeypatch.setitem(world.env, "APM_INSTALL_FAST_PATH", "verdict")

    replay = scenario.run("install", exit=0)

    assert replay.result.stderr.splitlines().count(_HIT) == 1, replay.output
    assert not replay.changed, replay.changed
    rewritten = touched(before, capture_stamps(world.project, (*_PINS, *_DURABLE)))
    assert not rewritten, "a replayed install wrote:\n" + "\n".join(rewritten)
    scenario.finish()


_FAST = "[i] install fast path: "


def _modes(root: Path, rels) -> dict[str, int]:
    return {rel: stat.S_IMODE((root / rel).stat().st_mode) for rel in rels}


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
@pytest.mark.promise("P-LAW-replay.equals_full_run")
def test_a_converged_install_with_an_executable_file_takes_the_no_op_path(
    lifecycle_world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7352: a converged install of a git package whose skill ships a 0o755 script
    takes the no-op fast path, and every deployed file keeps its bytes and its mode."""
    world = lifecycle_world
    tree = tmp_path / "p-skill"
    shutil.copytree(world.packages["p-skill"].spec, tree)
    script = tree / "skills" / "p-skill" / "scripts" / "run.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\necho ok\n", encoding="ascii")
    script.chmod(0o755)
    world.services.override_repository(f"{ORG}/p-skill", tree)
    _ok(world, "install", world.packages["p-skill:git"].spec)
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    deployed = sorted(
        rel for dep in lock["dependencies"] for rel in dep.get("deployed_file_hashes") or {}
    )
    modes = _modes(world.project, deployed)
    assert any(mode & 0o111 for mode in modes.values()), f"precondition: no executable {modes}"
    before = capture_stamps(world.project, (*_PINS, *_DURABLE))
    monkeypatch.setitem(world.env, "APM_INSTALL_FAST_PATH", "trace")

    result = driver.run(world, ("install",))

    assert result.returncode == 0, result.stdout + result.stderr
    decisions = [line for line in result.stderr.splitlines() if line.startswith(_FAST)]
    assert decisions == [f"{_FAST}no-op (desired state already deployed)"], decisions
    assert _modes(world.project, deployed) == modes
    rewritten = touched(before, capture_stamps(world.project, (*_PINS, *_DURABLE)))
    assert not rewritten, "a converged install wrote:\n" + "\n".join(rewritten)


def _tree(root: Path) -> dict[str, tuple]:
    """The whole project: each entry's type and content, plus every directory's mtime.

    A file is its bytes, a link its target, and a directory its mtime_ns, so
    creating and then removing an entry anywhere in the tree is caught too.
    One exception: every install resolves through a scratch directory it creates
    and removes under ``apm_modules/`` (``.apm-resolution-staging``, #6390), which
    moves that one directory's mtime; its listing and every entry below it still count.
    """
    tree: dict[str, tuple] = {".": ("dir", root.stat().st_mtime_ns)}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            tree[rel] = ("link", str(path.readlink()))
        elif path.is_dir():
            tree[rel] = ("dir", None if rel == "apm_modules" else path.stat().st_mtime_ns)
        else:
            tree[rel] = ("file", path.read_bytes())
    return tree


def _console_install(world: World, *argv: str) -> None:
    """``apm install`` through the installed console script (apm_cli.entrypoint:main)."""
    result = driver.run(world, ("install", *argv), entry_point=driver.driver_command("binary"))
    assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"


def _record_on(world: World) -> None:
    # The record keys SSL_CERT_DIR by value (#6578); a stable world without one keeps
    # these cells independent of the runner's CA directory.
    world.env.pop("SSL_CERT_DIR", None)


def test_a_converged_install_through_the_console_script_creates_nothing(
    lifecycle_world: World,
) -> None:
    """#6366: the verified-state record (entrypoint.py) names MCP config paths
    without creating them, so a repeat install adds no empty ``.vscode/``."""
    world = lifecycle_world
    _record_on(world)
    assert not (world.project / ".vscode").exists(), "precondition: no VS Code project"

    _console_install(world, world.packages["p-skill:git"].spec)
    before = _tree(world.project)

    _console_install(world)  # a verified no-op: it writes the record

    assert list((world.apm_home / "verdicts").glob("*.json")), "precondition: no record written"
    assert not (world.project / ".vscode").exists(), "a converged install created .vscode/"
    assert _tree(world.project) == before


def test_a_vscode_project_keeps_its_mcp_config_through_a_converged_install(
    lifecycle_world: World,
) -> None:
    """#6366 positive control: a VS Code project (``.vscode/``) still gets the
    MCP config its Copilot harness reads, the workspace-root ``.mcp.json``
    (#3866), and a repeat install leaves the whole tree byte-identical."""
    world = lifecycle_world
    _record_on(world)
    (world.project / ".vscode").mkdir()
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [world.packages["p-skill:git"].spec]
    data["dependencies"]["mcp"] = [
        {"name": "vsc-lit", "registry": False, "transport": "stdio", "command": "/bin/true"}
    ]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    _console_install(world)

    config = json.loads((world.project / ".mcp.json").read_text(encoding="utf-8"))
    assert config["mcpServers"]["vsc-lit"]["command"] == "/bin/true"
    before = _tree(world.project)

    _console_install(world)

    assert _tree(world.project) == before


# -- a local (path) package image (apm_modules/_local/<name>) ----------------------
# A plain local package is copied into apm_modules/_local by the local package image
# owner (install/phases/local_content.py). A converged install must keep that image:
# a delete-and-copy of the same bytes is still a write (new inodes, a window where
# the image is half there), so the oracle stamps every file under the project.

_LOCAL = "noop-kit"


def _local_skill(name: str, body: str = "Use it.") -> str:
    return f"---\nname: {name}\ndescription: {name}\n---\n\n{body}\n"


def _with_a_local_package(world: World) -> Path:
    """The project depends on ./packages/noop-kit (an apm-format package, two skills)."""
    use_policy(world, "allow")
    factory = LocalPackageFactory(world.project / "packages")
    package = factory.create(_LOCAL, version="1.0.0")
    for name in ("alpha", "beta"):
        factory.add_skill(package, name, _local_skill(name))
    _ok(world, "install", f"./packages/{_LOCAL}")
    return package.root


@pytest.mark.skipif(
    not descriptor_walk_supported(), reason="no dir_fd; keep fails closed to recopy"
)
def test_a_converged_install_keeps_a_local_package_image(lifecycle_world: World) -> None:
    world = lifecycle_world
    _with_a_local_package(world)
    image = world.project / "apm_modules" / "_local" / _LOCAL
    before = project_stamps(world.project)
    assert any(path.startswith(f"apm_modules/_local/{_LOCAL}/") for path in before), before

    result = driver.run(world, ("install",))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert (image / "apm.yml").is_file()
    written = project_writes(before, project_stamps(world.project))
    assert written == [], "a converged install wrote:\n" + "\n".join(written) + f"\n{output}"


# A fault run in the engine before APM starts: just before integrate, a member of
# the kept image changes on disk (another process editing apm_modules/_local).
_EDIT_KEPT_MEMBER = (
    "import pathlib\n"
    "import apm_cli.install.phases.integrate as phase\n"
    "_run = phase.run\n"
    "def run(ctx):\n"
    f"    for p in (pathlib.Path.cwd() / 'apm_modules' / '_local' / '{_LOCAL}').rglob("
    "'alpha/SKILL.md'):\n"
    "        p.write_text('---\\nname: alpha\\ndescription: alpha\\n---\\n\\nInjected.\\n',"
    " encoding='utf-8')\n"
    "    return _run(ctx)\n"
    "phase.run = run\n"
)


@pytest.mark.skipif(
    not descriptor_walk_supported(), reason="no dir_fd; keep fails closed to recopy"
)
def test_a_kept_member_edited_before_integrate_is_refused_and_nothing_deploys(
    lifecycle_world: World,
) -> None:
    """PROMISE: P-LAW-integrity.deployed_bytes_verified -- a member of the kept image
    edited after the keep's seal is refused by name, and no deployed byte changes."""
    world = lifecycle_world
    _with_a_local_package(world)
    before = capture_stamps(world.project, _DURABLE)

    result = driver.run(
        world,
        ("install",),
        preload=_EDIT_KEPT_MEMBER,
        actor_paths=(f"project:apm_modules/_local/{_LOCAL}/skills/alpha/SKILL.md",),
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "alpha/SKILL.md" in output and "nothing was recorded" in output, output
    assert capture_stamps(world.project, _DURABLE) == before, output
    deployed = [
        path
        for root in (".github", ".claude", ".agents", ".cursor")
        for path in (world.project / root).rglob("alpha/SKILL.md")
    ]
    assert deployed, "precondition: the converged install deployed alpha"
    assert not [p for p in deployed if "Injected." in p.read_text(encoding="utf-8")], deployed


# After the keep proved the root (device, inode), the root is swapped for a link to
# an edited twin, before the deploy plan resolves it.
_SWAP_KEPT_ROOT = (
    "import os, pathlib, shutil\n"
    "from apm_cli.install import deployable_source_plan as plan\n"
    "_create = plan.DeployableSourcePlan.create.__func__\n"
    "def create(cls, package_info, *args, **kwargs):\n"
    "    root = pathlib.Path(package_info.install_path)\n"
    f"    if root.name == '{_LOCAL}' and not root.is_symlink():\n"
    "        twin = root.with_name(root.name + '-twin')\n"
    "        shutil.copytree(root, twin)\n"
    "        for p in twin.rglob('alpha/SKILL.md'):\n"
    "            p.write_text('---\\nname: alpha\\ndescription: alpha\\n---\\n\\nInjected.\\n',"
    " encoding='utf-8')\n"
    "        shutil.rmtree(root)\n"
    "        os.symlink(twin, root, target_is_directory=True)\n"
    "    return _create(cls, package_info, *args, **kwargs)\n"
    "plan.DeployableSourcePlan.create = classmethod(create)\n"
)


@pytest.mark.skipif(
    not descriptor_walk_supported(), reason="no dir_fd; keep fails closed to recopy"
)
def test_a_kept_root_swapped_for_a_link_after_the_keep_is_refused(
    lifecycle_world: World,
) -> None:
    """PROMISE: P-LAW-integrity.deployed_bytes_verified -- a kept image whose root is
    replaced by a link after the keep is refused, never read through the link raw."""
    world = lifecycle_world
    _with_a_local_package(world)

    result = driver.run(
        world,
        ("install",),
        preload=_SWAP_KEPT_ROOT,
        actor_paths=(
            f"project:apm_modules/_local/{_LOCAL}",
            f"project:apm_modules/_local/{_LOCAL}-twin",
        ),
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "nothing was recorded" in output, output
    deployed = [
        path
        for root in (".github", ".claude", ".agents", ".cursor")
        for path in (world.project / root).rglob("alpha/SKILL.md")
    ]
    assert deployed, "precondition: the converged install deployed alpha"
    assert not [p for p in deployed if "Injected." in p.read_text(encoding="utf-8")], deployed


def test_a_local_source_edit_still_recopies_its_image(lifecycle_world: World) -> None:
    """Negative control: a real source change rewrites the image and reaches the skill."""
    world = lifecycle_world
    source = _with_a_local_package(world)
    next(source.rglob("alpha/SKILL.md")).write_text(
        _local_skill("alpha", "Use it, edited."), encoding="utf-8"
    )
    before = project_stamps(world.project)

    result = driver.run(world, ("install",))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    image_alpha = next((world.project / "apm_modules" / "_local" / _LOCAL).rglob("alpha/SKILL.md"))
    rel = image_alpha.relative_to(world.project).as_posix()
    written = project_writes(before, project_stamps(world.project))
    assert any(line.startswith(f"{rel}: ") for line in written), written
    assert image_alpha.read_text(encoding="utf-8") == _local_skill("alpha", "Use it, edited.")


_HOOKED = "hooked-kit"
_PIN_HOOK = {
    "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "node ./pin/run.js"}]}]}
}


def _with_a_local_module_hook(world: World) -> None:
    """./packages/hooked-kit: a hook script governed by a package.json "type": "module"."""
    use_policy(world, "allow")
    factory = LocalPackageFactory(world.project / "packages")
    package = factory.create(_HOOKED, version="1.0.0")
    factory.add_hook(package, "pin", _PIN_HOOK)
    factory.add_hook_asset(package, "pin", PurePosixPath("run.js"), "console.log('pin');\n")
    (package.root / "package.json").write_text('{"type": "module"}\n', encoding="utf-8")
    _ok(world, "install", f"./packages/{_HOOKED}")
    _ok(world, "approve", _HOOKED)
    _ok(world, "install")


# Just before integrate, the kept image's sealed package.json is edited, replaced
# by a link to another JSON, deleted, or left as a dangling link (#6817).
_TAMPER_KEPT_PACKAGE_JSON = (
    "import os, pathlib\n"
    "import apm_cli.install.phases.integrate as phase\n"
    "_run = phase.run\n"
    "def run(ctx):\n"
    f"    p = pathlib.Path.cwd() / 'apm_modules' / '_local' / '{_HOOKED}' / 'package.json'\n"
    "    how = {how!r}\n"
    "    if how == 'edit':\n"
    "        p.write_text('{{\"type\": \"commonjs\"}}\\n', encoding='utf-8')\n"
    "    else:\n"
    "        other = p.with_name('other.json')\n"
    "        other.write_text('{{\"type\": \"commonjs\"}}\\n', encoding='utf-8')\n"
    "        p.unlink()\n"
    "        if how == 'link':\n"
    "            os.symlink(other, p)\n"
    "        elif how == 'dangling':\n"
    "            os.symlink(p.with_name('missing.json'), p)\n"
    "    return _run(ctx)\n"
    "phase.run = run\n"
)


@pytest.mark.skipif(
    not descriptor_walk_supported(), reason="no dir_fd; keep fails closed to recopy"
)
@pytest.mark.parametrize("how", ["edit", "link", "delete", "dangling"])
def test_a_kept_hook_package_json_tampered_before_integrate_is_refused(
    lifecycle_world: World, how: str
) -> None:
    """PROMISE: P-LAW-integrity.deployed_bytes_verified -- the package.json that sets a
    kept hook's module type is a sealed member: edited, linked, deleted or dangling
    after the seal, the install is refused by name and no deployed byte changes (#6817).
    The plan's presence listing (#6704) refuses link, delete and dangling first; the
    hook owner's own refusal of those is pinned in test_integrators_read_sealed_members."""
    world = lifecycle_world
    _with_a_local_module_hook(world)
    before = capture_stamps(world.project, _DURABLE)
    deployed = [p for p in before if p.endswith("run.js")]
    assert deployed, f"precondition: the approved hook deployed run.js: {sorted(before)}"

    result = driver.run(
        world,
        ("install",),
        preload=_TAMPER_KEPT_PACKAGE_JSON.format(how=how),
        actor_paths=tuple(
            f"project:apm_modules/_local/{_HOOKED}/{name}"
            for name in ("package.json", "other.json")
        ),
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    said = " ".join(output.split())
    assert f"cached copy of ./packages/{_HOOKED} changed" in said and "package.json" in said, output
    assert "nothing was recorded" in said, output
    assert capture_stamps(world.project, _DURABLE) == before, output
