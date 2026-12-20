"""APMLifecycle: the unmanaged-files gate sees every config a local bundle install writes (#5488).

PROMISE: P-INV-I7 -- a refused command leaves durable state as it found it.
Under ``unmanaged_files.action: deny`` a project bundle install is judged on
the config files of a target root its own files create, as on a root that
already exists. A user-scope dry-run names the hook config files the real
install writes and leaves HOME byte-identical. Parking a Claude bundle hook
that awaits approval counts the files the park rewrites as APM writes, so
``apm approve`` finds the parked entry.

D6 = B (#7186): Claude targets take the native route; the loose route's contract is
proven on Copilot, so the cells that named claude install for copilot.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.lifecycle.world.builder import _pack_bundle
from tests.lifecycle.world.fixtures import (  # noqa: F401
    _world_dir,
    lifecycle_template,
    lifecycle_world,
)
from tests.lifecycle.world.packages import INERT_COMMAND
from tests.lifecycle.world.scopes import use_policy
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_UNMANAGED = "unmanaged_files.action: deny"
_KIRO_MCP = ".kiro/settings/mcp.json"
_KIRO_HOOKS = ".kiro/apm-hooks.json"


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _apm(world: World, *args: str, scope: str = "project") -> CommandResult:
    return driver.run(world, list(args), scope=scope, entry_point=driver.driver_command("binary"))


def _text(result: CommandResult) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _ok(world: World, *args: str, scope: str = "project") -> CommandResult:
    result = _apm(world, *args, scope=scope)
    assert result.returncode == 0, _evidence(result)
    return result


def _tree(root: Path) -> dict[str, str]:
    """Every file and link under *root*, by content (or link target) digest."""
    state = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[rel] = f"link:{path.readlink()}"
        elif path.is_file():
            state[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return state


def _hook(command: str) -> dict[str, object]:
    return {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}}


def _bundle(
    world: World, name: str, *, version: str = "1.0.0", kit: bool = False, agent: bool = False
) -> str:
    """Pack *name*: a session hook, plus (*kit*) an instruction and a stdio MCP server."""
    factory = LocalPackageFactory(world.root / f"authored-{name}-{version}")
    mcp = [{"name": f"{name}-mcp", "registry": False, "transport": "stdio"}]
    mcp[0].update({"command": INERT_COMMAND, "args": ["--stdio"]})
    package = factory.create(name, version=version, mcp_dependencies=mcp if kit else ())
    factory.add_hook(package, "session", _hook(f"echo {name} {version}"))
    if kit:
        factory.add_instruction(package, name, '---\napplyTo: "**/*.py"\n---\n\nKit rules.\n')
    if agent:
        factory.add_agent(package, name, f"---\nname: {name}\ndescription: d\n---\n\nReview.\n")
    # A hook-only package packs once its manifest has a dependencies block (#5488).
    manifest = package.root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["license"] = "MIT"
    data.setdefault("dependencies", {}).setdefault("apm", [])
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    output = world.root / f"bundle-{name}-{version}"
    return _pack_bundle(package.root, output, world.env).as_posix()


def _approve_parked(world: World, bundle: str, target: str, *, scope: str = "project") -> str:
    """Install *bundle* so its executables park, then approve the printed key."""
    parked = _ok(world, "install", "--target", target, bundle, scope=scope)
    key = re.search(r"apm approve (?:-g )?'([^']+)'", _text(parked))
    assert key is not None, _evidence(parked)
    flags = ("-g",) if scope == "user" else ()
    _ok(world, "approve", *flags, key.group(1), scope=scope)
    return key.group(1)


@pytest.mark.parametrize("kiro_root", ["absent", "empty"])
def test_unmanaged_files_deny_counts_configs_of_a_root_the_bundle_creates(
    lifecycle_world: World,  # noqa: F811
    kiro_root: str,
) -> None:
    """The bundle's steering file creates ``.kiro/``; its MCP and hook configs follow it."""
    world = lifecycle_world
    use_policy(world, "unmanaged-deny")
    _ok(world, "install", world.packages["p-child"].spec)
    bundle = _bundle(world, "p-kirokit", kit=True)
    _approve_parked(world, bundle, "copilot")  # parks without touching .kiro/
    if kiro_root == "empty":
        (world.project / ".kiro").mkdir()
    before = _tree(world.project)

    refused = _apm(world, "install", "--target", "kiro", bundle)

    text = _text(refused)
    assert refused.returncode == 1, _evidence(refused)
    assert _UNMANAGED in text, text
    assert _KIRO_MCP in text, text
    assert _KIRO_HOOKS in text, text
    assert _tree(world.project) == before


@pytest.mark.parametrize(
    ("target", "make_root", "configs"),
    [
        ("kiro", True, (_KIRO_HOOKS,)),
        (
            "copilot",
            False,
            (".copilot/hooks/p-copilot-hooks-hooks.json", ".copilot/apm-hooks.json"),
        ),
    ],
    ids=["kiro-empty-root", "copilot-no-root"],
)
def test_user_scope_bundle_dry_run_names_the_hook_configs_without_touching_home(
    lifecycle_world: World,  # noqa: F811
    target: str,
    make_root: bool,
    configs: tuple[str, ...],
) -> None:
    """S95: the preview stats HOME only; a real install in a copy of it writes each named file."""
    world = lifecycle_world
    bundle = _bundle(world, f"p-{target}-hooks")
    root = world.home / f".{target}"
    _approve_parked(world, bundle, target, scope="user")
    shutil.rmtree(root, ignore_errors=True)
    if make_root:
        root.mkdir()
    other_home = world.root / "other-home"
    shutil.copytree(world.home, other_home, symlinks=True)
    before = _tree(world.home)

    preview = _ok(world, "install", "--dry-run", "--target", target, bundle, scope="user")

    text = _text(preview)
    assert _tree(world.home) == before
    for config in configs:
        assert config in text, text
    # Every HOME-anchored variable (HOME, CLAUDE_CONFIG_DIR, ...) follows the copy.
    env = {key: value.replace(str(world.home), str(other_home)) for key, value in world.env.items()}
    other = replace(world, home=other_home, env=env)
    _ok(other, "install", "--target", target, bundle, scope="user")
    assert [config for config in configs if not (other_home / config).is_file()] == []


# The claude leg takes the native route now (D6 = B): a changed native plugin re-parks
# for approval in test_claude_plugin_bundle_whole_native_lifecycle.py.
@pytest.mark.parametrize("target", ["copilot"])
def test_unmanaged_files_deny_parks_an_updated_bundle_hook_for_approval(
    lifecycle_world: World,  # noqa: F811
    target: str,
) -> None:
    """v2's hook awaits approval: the park succeeds and ``apm approve`` finds its entry."""
    world = lifecycle_world
    use_policy(world, "unmanaged-deny")
    _ok(world, "install", world.packages["p-child"].spec)
    v1 = _bundle(world, "p-parkhook")
    _approve_parked(world, v1, target)
    _ok(world, "install", "--target", target, v1)
    _ok(world, "audit", "--ci")  # v1's hook configs verify as APM-owned
    v2 = _bundle(world, "p-parkhook", version="1.0.1")

    parked = _apm(world, "install", "--target", target, v2)

    assert parked.returncode == 0, _evidence(parked)
    key = re.search(r"apm approve '([^']+)'", _text(parked))
    assert key is not None, _evidence(parked)
    pending = _ok(world, "approve", "--pending")
    assert key.group(1) in _text(pending), _evidence(pending)
    approved = _ok(world, "approve", key.group(1))
    assert "Approved local bundle" in _text(approved), _evidence(approved)
    _ok(world, "install", "--target", target, v2)
    _ok(world, "audit", "--ci")
    assert _hook_registered(world, target)


def _hook_registered(world: World, target: str) -> bool:
    """Whether v2's session hook command reached *target*'s hook config."""
    roots = {"copilot": ".github/hooks"}
    return any(
        "echo p-parkhook 1.0.1" in path.read_text(encoding="utf-8", errors="replace")
        for path in (world.project / roots[target]).rglob("*.json")
    )


def test_unmanaged_files_deny_still_judges_other_files_when_a_bundle_hook_parks(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """The park's own hook configs count as APM writes; nothing else is exempted."""
    world = lifecycle_world
    use_policy(world, "unmanaged-deny")
    _ok(world, "install", world.packages["p-child"].spec)
    v1 = _bundle(world, "p-parkhook")
    _approve_parked(world, v1, "copilot")
    _ok(world, "install", "--target", "copilot", v1)
    (world.project / ".github" / "hooks" / "notes.md").write_text("mine\n", encoding="utf-8")
    before = _tree(world.project)
    v2 = _bundle(world, "p-parkhook", version="1.0.1")

    refused = _apm(world, "install", "--target", "copilot", v2)

    text = _text(refused)
    assert refused.returncode == 1, _evidence(refused)
    assert ".github/hooks/notes.md" in text, text
    assert ".github/hooks/p-parkhook-hooks.json" not in text, text
    assert _tree(world.project) == before


def test_user_scope_bundle_dry_run_plans_hook_configs_through_a_linked_root(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """A dotfiles-linked ~/.cursor is a root the writer reaches, so the plan names it (S95).

    The hook writer follows the link (``target_dir.exists()``); the plan uses
    the same predicate, so the files it would write are never left unjudged.
    """
    world = lifecycle_world
    bundle = _bundle(world, "p-cursor-hooks")
    _approve_parked(world, bundle, "cursor", scope="user")
    dotfiles = world.root / "dotfiles" / "cursor"
    dotfiles.mkdir(parents=True)
    root = world.home / ".cursor"
    shutil.rmtree(root, ignore_errors=True)
    root.symlink_to(dotfiles, target_is_directory=True)
    before = _tree(world.home)
    linked = _tree(dotfiles)

    preview = _apm(world, "install", "--dry-run", "--target", "cursor", bundle, scope="user")

    text = _text(preview)
    assert preview.returncode == 0, _evidence(preview)
    assert ".cursor/hooks.json" in preview.stdout, text
    assert ".cursor/apm-hooks.json" in text, text
    assert _tree(world.home) == before
    assert _tree(dotfiles) == linked


def test_user_scope_bundle_dry_run_plans_hook_configs_of_a_created_root_outside_home(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """A configured CODEX_HOME outside HOME that the bundle's agent creates is planned (S95).

    The dry-run names the hook configs there and writes nothing; a real install
    in another HOME, with its own outside root, writes exactly those files.
    """
    codex_home = lifecycle_world.root / "elsewhere" / "codex"
    world = replace(lifecycle_world, env={**lifecycle_world.env, "CODEX_HOME": str(codex_home)})
    bundle = _bundle(world, "p-codex-hooks", agent=True)
    _approve_parked(world, bundle, "codex", scope="user")
    shutil.rmtree(codex_home)
    other_home = world.root / "other-home"
    shutil.copytree(world.home, other_home, symlinks=True)
    before = _tree(world.home)

    preview = _apm(world, "install", "--dry-run", "--target", "codex", bundle, scope="user")

    text = _text(preview)
    assert preview.returncode == 0, _evidence(preview)
    assert "elsewhere/codex/hooks.json" in text, text
    assert "elsewhere/codex/apm-hooks.json" in text, text
    assert _tree(world.home) == before
    assert not codex_home.exists()
    other_codex = world.root / "elsewhere-other" / "codex"
    env = {key: value.replace(str(world.home), str(other_home)) for key, value in world.env.items()}
    other = replace(world, home=other_home, env={**env, "CODEX_HOME": str(other_codex)})
    installed = _apm(other, "install", "--target", "codex", bundle, scope="user")
    assert installed.returncode == 0, _evidence(installed)
    assert (other_codex / "hooks.json").is_file()
    assert (other_codex / "apm-hooks.json").is_file()


def _script_bundle(world: World, name: str) -> str:
    """Pack *name*: one session hook that runs a script the bundle ships."""
    factory = LocalPackageFactory(world.root / f"authored-{name}")
    package = factory.create(name, version="1.0.0")
    factory.add_hook(package, "session", _hook("sh ./session/run.sh"))
    script = "#!/bin/sh\necho session\n"
    factory.add_hook_asset(package, "session", PurePosixPath("run.sh"), script, executable=True)
    manifest = package.root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["license"] = "MIT"
    data.setdefault("dependencies", {}).setdefault("apm", [])
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return _pack_bundle(package.root, world.root / f"bundle-{name}", world.env).as_posix()


def _count(pattern: str, text: str) -> int | None:
    found = re.search(pattern, text)
    return None if found is None else int(found.group(1))


def test_user_scope_bundle_dry_run_lists_an_approved_hook_script(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """#6826 FfeD9: an approved -g dry run names the hook script the real install deploys.

    The preview leaves HOME byte-identical; a real install in a copy of HOME then
    deploys exactly the files the preview counted, the script included.
    """
    world = lifecycle_world
    bundle = _script_bundle(world, "p-scripthook")
    _approve_parked(world, bundle, "copilot", scope="user")
    shutil.rmtree(world.home / ".copilot", ignore_errors=True)
    other_home = world.root / "other-home"
    shutil.copytree(world.home, other_home, symlinks=True)
    before = _tree(world.home)

    preview = _ok(world, "install", "--dry-run", "--target", "copilot", bundle, scope="user")

    assert _tree(world.home) == before
    env = {key: value.replace(str(world.home), str(other_home)) for key, value in world.env.items()}
    real = _ok(
        replace(world, home=other_home, env=env),
        "install",
        "--target",
        "copilot",
        bundle,
        scope="user",
    )
    scripts = sorted(p for p in (other_home / ".copilot" / "hooks").rglob("*") if p.is_file())
    assert [p.name for p in scripts] == ["p-scripthook-hooks.json", "run.sh"], _evidence(real)
    deployed = _count(r"Installed (\d+) file\(s\) from local bundle", _text(real))
    planned = _count(r"Would deploy (\d+) file\(s\) from local bundle", _text(preview))
    assert planned == deployed == len(scripts), (_evidence(preview), _evidence(real))
    assert ".copilot/hooks/" in _text(preview), _evidence(preview)


def test_user_scope_bundle_dry_run_still_skips_an_unapproved_hook_script(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """Negative control: without an approval the -g preview counts the hook files skipped."""
    world = lifecycle_world
    bundle = _script_bundle(world, "p-scripthook")
    before = _tree(world.home)

    preview = _ok(world, "install", "--dry-run", "--target", "copilot", bundle, scope="user")

    text = " ".join(f"{preview.stdout} {preview.stderr}".split())
    assert _tree(world.home) == before
    assert "Skipped 2 bundle hook file(s) from p-scripthook" in text, _evidence(preview)
    assert _count(r"Would deploy (\d+) file\(s\) from local bundle", text) == 0, text
    assert ".copilot/hooks/" not in text, text


@pytest.mark.parametrize("force", [False, True], ids=["kept", "forced"])
def test_user_scope_bundle_dry_run_skips_a_script_a_user_file_occupies(
    lifecycle_world: World,  # noqa: F811
    force: bool,
) -> None:
    """#6927 Fkvwl: the preview counts a hook script exactly as the real install treats a
    user-authored file at its destination: skipped without --force, replaced with it."""
    world = lifecycle_world
    bundle = _script_bundle(world, "p-scripthook")
    _approve_parked(world, bundle, "copilot", scope="user")
    shutil.rmtree(world.home / ".copilot", ignore_errors=True)
    probe_home = world.root / "probe-home"
    shutil.copytree(world.home, probe_home, symlinks=True)
    env = {key: value.replace(str(world.home), str(probe_home)) for key, value in world.env.items()}
    _ok(
        replace(world, home=probe_home, env=env),
        "install",
        "--target",
        "copilot",
        bundle,
        scope="user",
    )
    [script] = [p for p in (probe_home / ".copilot" / "hooks").rglob("run.sh")]
    mine = world.home / script.relative_to(probe_home)
    mine.parent.mkdir(parents=True)
    mine.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    other_home = world.root / "other-home"
    shutil.copytree(world.home, other_home, symlinks=True)
    flags = ("--force",) if force else ()

    preview = _ok(
        world, "install", "--dry-run", *flags, "--target", "copilot", bundle, scope="user"
    )

    assert mine.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"
    env = {key: value.replace(str(world.home), str(other_home)) for key, value in world.env.items()}
    real = _ok(
        replace(world, home=other_home, env=env),
        "install",
        *flags,
        "--target",
        "copilot",
        bundle,
        scope="user",
    )
    planned = _count(
        r"Would deploy (\d+) file\(s\) from local bundle", " ".join(preview.stdout.split())
    )
    deployed = _count(r"Installed (\d+) file\(s\) from local bundle", " ".join(real.stdout.split()))
    # Copilot counts the hook descriptor beside the script.
    assert planned == deployed == (2 if force else 1), (_evidence(preview), _evidence(real))


@pytest.mark.parametrize(
    ("target", "shape"),
    [("copilot", "identical-script"), ("copilot", "user-descriptor")],
)
def test_user_scope_bundle_dry_run_plans_what_the_install_writes_per_shape(
    lifecycle_world: World,  # noqa: F811
    target: str,
    shape: str,
) -> None:
    """#6927 Fnd2W, Fnd3V: per shape, the -g preview plans exactly the files the install
    writes. A byte-identical unclaimed script is adopted (counted); a user file on a
    hook descriptor skips that descriptor and every script it references."""
    world = lifecycle_world
    bundle = _script_bundle(world, "p-scripthook")
    _approve_parked(world, bundle, target, scope="user")
    probe_home = world.root / "probe-home"
    shutil.copytree(world.home, probe_home, symlinks=True)
    env = {key: value.replace(str(world.home), str(probe_home)) for key, value in world.env.items()}
    before = _tree(probe_home)
    _ok(
        replace(world, home=probe_home, env=env),
        "install",
        "--target",
        target,
        bundle,
        scope="user",
    )
    written = sorted(rel for rel, digest in _tree(probe_home).items() if before.get(rel) != digest)
    if shape == "identical-script":
        [rel] = [rel for rel in written if rel.endswith("run.sh")]
        (world.home / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(probe_home / rel, world.home / rel)
    else:
        [rel] = [rel for rel in written if "/hooks/" in rel and rel.endswith(".json")]
        (world.home / rel).parent.mkdir(parents=True, exist_ok=True)
        (world.home / rel).write_text('{"mine": true}\n', encoding="utf-8")
    other_home = world.root / "other-home"
    shutil.copytree(world.home, other_home, symlinks=True)

    preview = _ok(world, "install", "--dry-run", "--target", target, bundle, scope="user")

    env = {key: value.replace(str(world.home), str(other_home)) for key, value in world.env.items()}
    real = _ok(
        replace(world, home=other_home, env=env),
        "install",
        "--target",
        target,
        bundle,
        scope="user",
    )
    planned = _count(
        r"Would deploy (\d+) file\(s\) from local bundle", " ".join(preview.stdout.split())
    )
    deployed = _count(r"Installed (\d+) file\(s\) from local bundle", " ".join(real.stdout.split()))
    assert planned == deployed, (written, _evidence(preview), _evidence(real))


def _preview_and_install_counts(world: World, target: str, bundle: str) -> tuple:
    """The -g dry run's planned count in *world*, and a real install's in a HOME copy."""
    other_home = world.root / "other-home"
    shutil.copytree(world.home, other_home, symlinks=True)
    preview = _apm(world, "install", "--dry-run", "--target", target, bundle, scope="user")
    env = {key: value.replace(str(world.home), str(other_home)) for key, value in world.env.items()}
    real = _apm(
        replace(world, home=other_home, env=env),
        "install",
        "--target",
        target,
        bundle,
        scope="user",
    )
    planned = _count(
        r"Would deploy (\d+) file\(s\) from local bundle", " ".join(preview.stdout.split())
    )
    deployed = _count(r"Installed (\d+) file\(s\) from local bundle", " ".join(real.stdout.split()))
    return preview, real, planned, deployed


def test_user_scope_bundle_dry_run_previews_a_nested_copilot_home(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """#6927 FpmTV: COPILOT_HOME=$HOME/.config/copilot, an existing nested user
    root, previews (exit 0) exactly what the install writes."""
    nested = lifecycle_world.home / ".config" / "copilot"
    nested.mkdir(parents=True)
    world = replace(lifecycle_world, env={**lifecycle_world.env, "COPILOT_HOME": str(nested)})
    bundle = _script_bundle(world, "p-scripthook")
    _approve_parked(world, bundle, "copilot", scope="user")

    preview, real, planned, deployed = _preview_and_install_counts(world, "copilot", bundle)

    assert preview.returncode == 0, _evidence(preview)
    assert real.returncode == 0, _evidence(real)
    assert planned == deployed == 2, (_evidence(preview), _evidence(real))  # descriptor + script


@pytest.mark.parametrize("held", ["differing", "identical"])
def test_user_scope_bundle_dry_run_sees_through_a_linked_hooks_dir(
    lifecycle_world: World,  # noqa: F811
    held: str,
) -> None:
    """#6927 FpmUw: ~/.copilot/hooks -> dotfiles/hooks. An unclaimed script behind the link
    is judged as the install judges it: a differing one is skipped, an identical one is
    adopted (negative control); the preview names exactly what the install writes."""
    world = lifecycle_world
    bundle = _script_bundle(world, "p-scripthook")
    _approve_parked(world, bundle, "copilot", scope="user")
    shutil.rmtree(world.home / ".copilot" / "hooks", ignore_errors=True)
    probe_home = world.root / "probe-home"
    shutil.copytree(world.home, probe_home, symlinks=True)
    env = {key: value.replace(str(world.home), str(probe_home)) for key, value in world.env.items()}
    _ok(
        replace(world, home=probe_home, env=env),
        "install",
        "--target",
        "copilot",
        bundle,
        scope="user",
    )
    [script] = list((probe_home / ".copilot" / "hooks").rglob("run.sh"))
    inside = script.relative_to(probe_home / ".copilot" / "hooks")
    dotfiles = world.home / "dotfiles" / "hooks"
    (dotfiles / inside).parent.mkdir(parents=True)
    if held == "identical":
        shutil.copy2(script, dotfiles / inside)
    else:
        (dotfiles / inside).write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    (world.home / ".copilot" / "hooks").symlink_to(dotfiles, target_is_directory=True)

    preview, real, planned, deployed = _preview_and_install_counts(world, "copilot", bundle)

    assert preview.returncode == 0, _evidence(preview)
    assert planned == deployed, (_evidence(preview), _evidence(real))


_SKILL_HOOKS = (
    "hooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n"
    "        - type: command\n          command: sh run.sh\n"
)


def test_unmanaged_files_policy_names_each_withheld_skill_file_once(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """The ``unmanaged_files`` preview runs the bundle deploy silently first; each file
    of a parked hooked skill's folder is still named exactly once by the real install,
    and none of it is written. Copilot loads the bundle loose (a Claude target loads it
    as a native plugin, #7186)."""
    world = lifecycle_world
    use_policy(world, "unmanaged-deny")
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["executables"] = {}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    factory = LocalPackageFactory(world.root / "authored-hsk")
    package = factory.create("hsk", version="1.0.0")
    skill = factory.add_skill(package, "hs", f"---\nname: hs\ndescription: d\n{_SKILL_HOOKS}---\n")
    (skill.parent / "run.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    (skill.parent / "ref").mkdir()
    (skill.parent / "ref" / "notes.md").write_text("notes\n", encoding="utf-8")
    factory.add_skill(package, "ps", "---\nname: ps\ndescription: d\n---\n")
    data = yaml.safe_load((package.root / "apm.yml").read_text(encoding="utf-8"))
    data["license"] = "MIT"
    data.setdefault("dependencies", {}).setdefault("apm", [])
    (package.root / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    bundle = _pack_bundle(package.root, world.root / "bundle-hsk", world.env).as_posix()

    result = _ok(world, "install", "--target", "copilot", bundle)

    text = _text(result)
    for member in ("SKILL.md", "run.sh", "ref/notes.md"):
        assert text.count(f"'skills/hs/{member}'") == 1, text
    assert not (world.project / ".agents" / "skills" / "hs").exists(), text
    assert (world.project / ".agents" / "skills" / "ps" / "SKILL.md").is_file(), text


def _settings_text(root: Path) -> str:
    """The Claude settings under *root*, or "" when none was written."""
    settings = root / ".claude" / "settings.json"
    return settings.read_text(encoding="utf-8") if settings.is_file() else ""


def test_unmanaged_files_deny_judges_other_files_on_the_native_route(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """Native leg of the hook judging cell: a Claude install that takes the native route
    is judged on the user's other files in the target root, never on the settings entry
    it would write itself, and a refusal changes nothing. Not yet approved, the bundle
    takes main's route and prints its exact-content key; approved, it goes native."""
    world = lifecycle_world
    _ok(world, "install", world.packages["p-child"].spec)
    bundle = _bundle(world, "p-parkhook")
    held = _ok(world, "install", "--target", "claude", bundle)
    assert "bundle hook file(s)" in _text(held), _evidence(held)
    assert not (world.project / ".claude" / "hooks").exists(), _evidence(held)
    assert "p-parkhook@" not in _settings_text(world.project), _evidence(held)
    (key,) = set(re.findall(r"apm approve '([^']+)'", held.stdout))
    _ok(world, "approve", key)
    use_policy(world, "unmanaged-deny")
    (world.project / ".claude").mkdir(exist_ok=True)
    (world.project / ".claude" / "notes.md").write_text("mine\n", encoding="utf-8")
    before = _tree(world.project)

    refused = _apm(world, "install", "--target", "claude", bundle)

    text = _text(refused)
    assert refused.returncode == 1, _evidence(refused)
    assert ".claude/notes.md" in text, text
    assert ".claude/settings.json" not in text, text
    assert _tree(world.project) == before


def test_user_scope_native_bundle_dry_run_leaves_home_untouched(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """Native leg of the -g dry-run cells: an approved Claude bundle previews the install
    with HOME byte-identical; the real install then registers the plugin in
    ~/.claude/settings.json, and nothing else the preview did not name is loose. Not yet
    approved, it takes main's route, which skips its hooks and prints the key approved."""
    world = lifecycle_world
    bundle = _script_bundle(world, "p-scripthook")
    held = _ok(world, "install", "--target", "claude", bundle, scope="user")
    assert "bundle hook file(s)" in _text(held), _evidence(held)
    assert not (world.home / ".claude" / "hooks").exists(), _evidence(held)
    assert "p-scripthook@" not in _settings_text(world.home), _evidence(held)
    (key,) = set(re.findall(r"apm approve -g '([^']+)'", held.stdout))
    _ok(world, "approve", "-g", key, scope="user")
    before = _tree(world.home)

    preview = _ok(world, "install", "--dry-run", "--target", "claude", bundle, scope="user")

    assert _tree(world.home) == before
    assert "would install 1 APM dependency" in _text(preview), _evidence(preview)
    real = _ok(world, "install", "--target", "claude", bundle, scope="user")
    settings = (world.home / ".claude" / "settings.json").read_text(encoding="utf-8")
    assert '"p-scripthook@' in settings, (settings, _evidence(real))
    assert not (world.home / ".claude" / "hooks").exists(), _evidence(real)
