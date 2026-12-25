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
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml
from tests.lifecycle import driver, law_c
from tests.lifecycle.world import World, link_user_root, root_into_package, use_policy
from tests.lifecycle.world.builder import _checked, _engine, _scratch_env

pytestmark = [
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
    # Packed as the integration guard packs it, in a scratch HOME: nothing lands in the world.
    env = _scratch_env(world.env, world.root / "pack-home")
    _checked(_engine(("install", "--no-policy"), source, env), "apm install")
    dist = world.root / "bundle-out"
    _checked(_engine(("pack", "--format", "claude-plugin", "-o", str(dist)), source, env), "pack")
    (bundle,) = sorted(dist.iterdir())
    return bundle


# An enforcing org policy with a real rule (an empty one enforces nothing); it denies
# nothing these cells install.
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)


def _keeps_keyless_sources() -> bool:
    """True when this tree's engine keeps a keyless bundle's source for uninstall."""
    module = "apm_cli.install.local_bundle_pending"
    try:
        pending = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name != module:  # a broken import on a capable tree fails loudly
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
    return found + [
        f"lock {dep.get('name')}"
        for dep in lock.get("dependencies") or []
        if _NAME in str(dep.get("name"))
    ]


def _refused(world: World, package: Path, root: Path) -> None:
    """Law C over ``uninstall -g``: refused, one line why, not a byte changed; twice."""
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
        assert f"placed files inside the package at {real / 'apm.yml'}" in said, said
        assert f"through the link {root}" in said, said
        assert "No APM writes were made." in said, said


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
    assert _traces(world, Path(os.path.realpath(root))), _said(installed)

    package = root_into_package(world, root)

    assert (shape == "moved") == (where == "plain")
    _refused(world, package, root)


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
    assert _traces(world, folder), _said(installed)
    if _keeps_keyless_sources():  # the engine's own keeper decides, never the file (#7277)
        sources = world.home / ".apm-local" / "local-bundle-sources.json"
        assert _NAME in sources.read_text("utf-8"), _said(installed)
    package = world.root / "elsewhere" / "pkg-repointed"
    package.mkdir(parents=True)
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="ascii")
    world.watched["package-repointed"] = package
    root.unlink()
    root.symlink_to(package, target_is_directory=True)
    roots = law_c.world_roots(world)
    for _ in range(2):
        before = law_c.capture(roots)
        result = driver.run(world, ("uninstall", _NAME), scope="user")
        said = _said(result)
        changed = law_c.unexempt(before, law_c.capture(roots), result=result)
        assert (result.returncode, changed) == (1, []), said
        assert said.isascii(), said
        assert "no changes were made" in said, said
    assert _traces(world, folder), "the old root lost the bundle's files"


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
    assert _traces(world, folder), _said(installed)

    removed = driver.run(world, ("uninstall", _NAME), scope="user")

    said = _said(removed)
    assert removed.returncode == 0, said
    assert said.isascii(), said
    assert _traces(world, folder) == [], said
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
    package = root_into_package(world, root)
    skill = world.packages["p-skill"].spec
    manifest = world.project / "apm.yml"
    manifest.write_text(
        f"name: proj\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {skill}\n",
        encoding="ascii",
    )
    installed = driver.run(world, ("install",))
    assert installed.returncode == 0, _said(installed)
    manifest.write_text("name: proj\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii")
    roots = law_c.world_roots(world)
    before = law_c.capture(roots)

    pruned = driver.run(world, ("prune",))

    said = _said(pruned)
    assert pruned.returncode == 0, said
    assert said.isascii(), said
    found = law_c.unexempt(before, law_c.capture(roots), result=pruned)
    # A project command's deployment receipts live under HOME's APM state by design.
    receipts = "home:.apm/deployment-receipts/"
    outside = [p for p in found if not p.startswith(("project:", receipts))]
    assert outside == [], said
    assert not any("p-skill" in p.name for p in (world.project / "apm_modules").rglob("*"))
    assert (package / "apm.yml").is_file()
