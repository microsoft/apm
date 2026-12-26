"""A user root that links into an installed package's folder (#7355).

PROMISE: P-INV-I7 -- ``apm uninstall -g <bundle>`` refuses, before any change, when the
harness root it deployed through is now a link into a package's folder (an apm.yml):
exit 1, one line naming the package and the link, and HOME, APM_HOME and the package's
folder byte-equal after it (Law C); a repeat refuses the same way. A link to a plain
folder (``dotfiles``) is the control: the same uninstall exits 0 and leaves no trace of
the bundle (source: tests/integration/test_user_scope_linked_root_uninstall_lifecycle.py,
#7355 record).
CELL: OP=uninstall SCOPE=user SRC=local-bundle PRIM=hook+skill
ROOTLINK={into-package, repointed-into-package, dotfiles} SHAPE={symroot, moved}
ROOT={outside HOME, under HOME}
TGT={each relocatable user root}. Full suite only: OP=prune at project scope (I5:
nothing under the user root or the package changes).
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from apm_cli.integration.user_root_paths import USER_ROOT_VARIABLES
from apm_cli.utils.yaml_io import load_yaml
from tests.lifecycle import driver, law_c
from tests.lifecycle.world import (
    World,
    link_relative,
    link_user_root,
    root_into_package,
    use_policy,
)
from tests.lifecycle.world.builder import _scratch_env
from tests.utils.apm_launcher import is_engine_command

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.skipif(os.name == "nt", reason="POSIX user-root links"),
    pytest.mark.promise("P-INV-I7", "P-INV-I8", "P-INV-I2", "P-INV-I5"),
]

_NAME = "nb-hooked"
_HOOK = {
    "hooks": {
        "SessionStart": [
            {"hooks": [{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"}]}
        ]
    }
}


def _said(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _bundle(world: World) -> Path:
    """A packed bundle with one SessionStart hook running its scripts/start.sh and a skill."""
    source = world.root / f"src-{_NAME}"
    (source / ".apm" / "hooks").mkdir(parents=True)
    (source / ".apm" / "hooks" / "start.json").write_text(json.dumps(_HOOK), encoding="ascii")
    (source / "scripts").mkdir()
    script = source / "scripts" / "start.sh"
    script.write_text("#!/bin/sh\necho hi\n", encoding="ascii")
    script.chmod(0o755)
    skill = source / ".apm" / "skills" / "s" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: s\ndescription: marker\n---\nHi.\n", encoding="ascii")
    (source / "apm.yml").write_text(
        f"name: {_NAME}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",  # a dependencies block makes pack emit a bundle
        encoding="ascii",
    )
    # Packed by the build under test, policy on, in a scratch HOME: nothing lands in the world.
    scratch = world.root / "pack-home"
    packer = replace(
        world,
        project=source,
        home=scratch,
        apm_home=scratch / ".apm",
        env=_scratch_env(world.env, scratch),
        cache_root=scratch / "cache",
        watched={},
    )
    dist = world.root / "bundle-out"
    for argv in (("install",), ("pack", "--format", "claude-plugin", "-o", str(dist))):
        packed = driver.run(packer, argv)
        assert packed.returncode == 0, _said(packed)
    (bundle,) = sorted(dist.iterdir())
    return bundle


# An enforcing org policy with a real rule (an empty one enforces nothing); it denies
# nothing these cells install.
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)


_KEEPER = "apm_cli.install.local_bundle_pending"
_KEEPER_PROBE = (
    "import importlib, sys\n"
    f"name = {_KEEPER!r}\n"
    "try:\n"
    "    module = importlib.import_module(name)\n"
    "except ModuleNotFoundError as exc:\n"
    "    if exc.name != name:\n"
    "        raise\n"
    "    print(0)\n"
    "    sys.exit()\n"
    "print(int(callable(getattr(module, 'keep_bundle_source', None))))\n"
)


def _keeps_keyless_sources() -> bool:
    """True when the build ``driver.run`` starts keeps a keyless bundle's source (#7277).

    An engine (this environment's or ``APM_TEST_VENV``'s) answers through its own
    interpreter; a broken import there fails loudly. A packaged binary exposes no
    modules: it is built from this checkout, whose modules answer for it.
    """
    command = driver.driver_command()
    if is_engine_command(command):
        python = Path(command[0]).parent / ("python.exe" if os.name == "nt" else "python")
        probe = subprocess.run(
            [str(python), "-I", "-c", _KEEPER_PROBE],  # the selected venv's package only
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert probe.returncode == 0, probe.stderr
        return probe.stdout.strip() == "1"
    try:
        pending = importlib.import_module(_KEEPER)
    except ModuleNotFoundError as exc:
        if exc.name != _KEEPER:
            raise
        return False
    return callable(getattr(pending, "keep_bundle_source", None))


def _user_world(world: World, target: str) -> Path:
    """Policy ON at both scopes: the project's org policy and the -g policy-source."""
    use_policy(world, "allow")
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    configured = driver.run(
        world, ("config", "set", "policy-source", str(policy)), scope="apm-home"
    )
    assert configured.returncode == 0, _said(configured)
    (world.apm_home / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: [{target}]\n", encoding="ascii"
    )
    return _bundle(world)


def _install(world: World, target: str, bundle: Path):
    return driver.run(world, ("install", "--target", target, str(bundle)), scope="user")


def _traces(world: World, folder: Path) -> list[str]:
    """Every file, config entry and lock line under *folder* or the user lock naming the bundle."""
    found = [
        str(path)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
        and (_NAME in path.relative_to(folder).as_posix() or _NAME in path.read_text("utf-8"))
    ]
    lock = load_yaml(world.apm_home / "apm.lock.yaml") or {}
    # A local bundle's files are claimed in local_deployed_files and their hashes.
    claimed = [
        *(lock.get("local_deployed_files") or []),
        *(lock.get("local_deployed_file_hashes") or {}),
    ]
    return (
        found
        + [
            f"lock {dep.get('name')}"
            for dep in lock.get("dependencies") or []
            if _NAME in str(dep.get("name"))
        ]
        + [f"lock claim {path}" for path in claimed if _NAME in str(path)]
    )


def _errors(stderr: str) -> list[str]:
    """Each ``[x]`` diagnostic of *stderr* with its wrapped continuation lines, as one
    whitespace-normalized string."""
    blocks: list[list[str]] = []
    for line in stderr.splitlines():
        if line.lstrip().startswith("["):
            blocks.append([line] if line.lstrip().startswith("[x]") else [])
        elif blocks and blocks[-1]:
            blocks[-1].append(line)
    return [" ".join(" ".join(block).split()) for block in blocks if block]


def _hook_scripts(folder: Path) -> list[Path]:
    """The bundle's hook scripts on disk under *folder* (a lock claim is not one)."""
    return [p for p in folder.rglob("start.sh") if _NAME in p.as_posix() and p.is_file()]


def _refused(world: World, package: Path, root: Path, target: str) -> None:
    """Law C over ``uninstall -g``: refused with one error on stderr, not a byte
    changed; twice."""
    roots = law_c.world_roots(world)
    watched = [Path(os.path.realpath(path)) for path in roots.values()]
    real = Path(os.path.realpath(package))
    assert any(real.is_relative_to(path) for path in watched), roots
    for _ in range(2):
        before = law_c.capture(roots)
        result = driver.run(world, ("uninstall", _NAME), scope="user")
        said = _said(result)
        changed = law_c.unexempt(before, law_c.capture(roots), result=result)
        assert (result.returncode, changed) == (1, []), said
        assert said.isascii(), said
        assert "Removed hooks" not in said, said
        errors = _errors(result.stderr)
        assert len(errors) == 1, result.stderr
        error = errors[0]
        variable = USER_ROOT_VARIABLES[target].env_var
        assert (
            f"Local bundle '{_NAME}' placed files inside the package at {real / 'apm.yml'} "
            f"through the link {root}"
        ) in error, result.stderr
        assert (
            f"Point {variable} at a regular folder outside the package. No APM writes were made."
        ) in error, result.stderr
        assert "placed files inside the package" not in result.stdout, result.stdout


@pytest.mark.lifecycle_smoke
@pytest.mark.parametrize(
    ("target", "shape", "where"),
    [
        ("claude", "symroot", "outside"),
        ("codex", "symroot", "outside"),
        ("copilot", "symroot", "outside"),
        ("claude", "moved", "plain"),
        ("claude", "symroot", "home"),
    ],
    ids=["claude", "codex", "copilot", "claude-moved-root", "claude-under-home"],
)
def test_uninstall_g_through_a_root_linked_into_a_package_is_refused_before_any_change(
    lifecycle_world: World, target: str, shape: str, where: str
) -> None:
    world = lifecycle_world
    bundle = _user_world(world, target)
    root, _folder = link_user_root(world, target, where)
    installed = _install(world, target, bundle)
    assert installed.returncode == 0, _said(installed)
    assert _hook_scripts(Path(os.path.realpath(root))), _said(installed)

    package = root_into_package(world, root)

    assert (shape == "moved") == (where == "plain")
    _refused(world, package, root, target)


def test_uninstall_g_after_the_root_is_repointed_into_a_package_is_refused_before_any_change(
    lifecycle_world: World,
) -> None:
    """The bundle was installed through a root that later points into a package's
    folder holding none of its hooks. Where the engine keeps a keyless source it is
    kept, yet nothing of the bundle is deployed under the current root: uninstall -g
    exits 1 and changes no byte in HOME, APM_HOME, the old root or the package; a
    repeat refuses the same way."""
    world = lifecycle_world
    bundle = _user_world(world, "claude")
    root, folder = link_user_root(world, "claude", "outside")
    installed = _install(world, "claude", bundle)
    assert installed.returncode == 0, _said(installed)
    assert _hook_scripts(folder), _said(installed)
    if _keeps_keyless_sources():  # the engine's own keeper decides, never the file (#7277)
        sources = world.home / ".apm-local" / "local-bundle-sources.json"
        assert _NAME in sources.read_text("utf-8"), _said(installed)
    package = world.root / "elsewhere" / "pkg-repointed"
    package.mkdir(parents=True)
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="ascii")
    world.watched["package-repointed"] = package
    root.unlink()
    link_relative(root, package)
    roots = law_c.world_roots(world)
    for _ in range(2):
        before = law_c.capture(roots)
        result = driver.run(world, ("uninstall", _NAME), scope="user")
        said = _said(result)
        changed = law_c.unexempt(before, law_c.capture(roots), result=result)
        assert (result.returncode, changed) == (1, []), said
        assert said.isascii(), said
        assert "Removed hooks" not in said, said
        # Nothing of the bundle is deployed under the current root: stderr says this
        # bundle is not installed and the uninstall aborted (no hook removal attempted).
        assert _errors(result.stderr) == [
            f"[x] {_NAME} is not installed: no apm.yml dependency or local bundle has that "
            "name. Use 'owner/repo', 'plugin-name@marketplace', a local path, or a key "
            "copied from 'apm deps list'.",
            "[x] Uninstall aborted: 1 requested package could not be selected. Resolve the "
            "errors above and retry; no changes were made.",
        ], result.stderr
    assert _hook_scripts(folder), "the old root lost the bundle's files"


@pytest.mark.lifecycle_smoke
def test_uninstall_g_through_a_root_linked_into_a_plain_folder_removes_the_bundle(
    lifecycle_world: World,
) -> None:
    """Control: the same world with no package behind the link; uninstall succeeds."""
    world = lifecycle_world
    bundle = _user_world(world, "claude")
    root, folder = link_user_root(world, "claude", "outside")
    installed = _install(world, "claude", bundle)
    assert installed.returncode == 0, _said(installed)
    script = folder / "hooks" / _NAME / "scripts" / "start.sh"
    settings = folder / "settings.json"
    skill = folder / "skills" / "s" / "SKILL.md"
    assert script.is_file(), _said(installed)
    assert f"{_NAME}/scripts/start.sh" in settings.read_text("utf-8"), _said(installed)
    assert skill.is_file(), _said(installed)
    skill_bytes = skill.read_bytes()

    removed = driver.run(world, ("uninstall", _NAME), scope="user")

    said = _said(removed)
    assert removed.returncode == 0, said
    assert said.isascii(), said
    assert _traces(world, folder) == [], said
    assert not script.exists(), said
    # The entry leaves with the hook; a settings.json APM created goes once it is empty.
    assert not settings.exists() or _NAME not in settings.read_text("utf-8"), said
    # A local bundle's uninstall removes its hooks only; its skill stays, byte for byte.
    assert skill.read_bytes() == skill_bytes, said
    assert (folder / "user-own.txt").read_text(encoding="ascii") == "mine\n"
    assert root.is_symlink() and Path(os.path.realpath(root)) == folder.resolve()


def test_project_prune_never_touches_a_user_root_linked_into_a_package(
    lifecycle_world: World,
) -> None:
    """I5: a project prune removes the project's orphan; the user root's package, HOME
    and APM_HOME keep every byte."""
    world = lifecycle_world
    bundle = _user_world(world, "claude")
    root, _folder = link_user_root(world, "claude", "outside")
    assert _install(world, "claude", bundle).returncode == 0
    receipts = world.apm_home / "deployment-receipts"
    user_receipts = set(_files(receipts))
    assert user_receipts, "the -g install wrote no deployment receipt"
    package = root_into_package(world, root)
    skill = world.packages["p-skill"].spec
    manifest = world.project / "apm.yml"
    manifest.write_text(
        f"name: proj\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {skill}\n",
        encoding="ascii",
    )
    installed = driver.run(world, ("install",))
    assert installed.returncode == 0, _said(installed)
    lock = load_yaml(world.project / "apm.lock.yaml") or {}
    (row,) = [d for d in lock.get("dependencies") or [] if "p-skill" in json.dumps(d)]
    deployed = [world.project / path for path in row.get("deployed_files") or []]
    modules = [p for p in (world.project / "apm_modules").rglob("*") if "p-skill" in p.name]
    assert deployed and all(path.exists() for path in deployed), _said(installed)
    assert modules, _said(installed)
    manifest.write_text("name: proj\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii")
    roots = law_c.world_roots(world)
    before = law_c.capture(roots)
    kept = _files(receipts)

    pruned = driver.run(world, ("prune",))

    said = _said(pruned)
    assert pruned.returncode == 0, said
    assert said.isascii(), said
    found = law_c.unexempt(before, law_c.capture(roots), result=pruned)
    # This project's deployment receipts live under APM's user state by design; the
    # receipts the -g install wrote are the user's and keep every byte.
    prefix = f"home:{receipts.relative_to(world.home).as_posix()}/"
    # Only the receipts the project install added (the two pre-prune snapshots).
    added = set(kept) - user_receipts
    project_receipts = [p for p in found if p.startswith(prefix) and p[len(prefix) :] in added]
    outside = [p for p in found if not p.startswith("project:") and p not in project_receipts]
    assert outside == [], said
    after = _files(receipts)
    assert {k: after.get(k) for k in user_receipts} == {k: kept.get(k) for k in user_receipts}
    assert not any(path.exists() for path in deployed), said
    assert not any("p-skill" in p.name for p in (world.project / "apm_modules").rglob("*"))
    assert (package / "apm.yml").is_file()


def _files(folder: Path) -> dict[str, bytes]:
    """Every file under *folder*, by its folder-relative path, with its bytes."""
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }
