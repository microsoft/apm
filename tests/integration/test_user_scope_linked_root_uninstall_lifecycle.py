"""``apm uninstall -g`` removes what ``install -g`` wrote through a dotfiles-managed link (#7289).

``docs/src/content/docs/reference/cli/install.md`` ("Dotfiles-managed links (-g)"):
``-g`` writes through links the user owns. Two layouts, for every harness with a
relocatable user root:

- symroot: the root variable (``CLAUDE_CONFIG_DIR``, ``COPILOT_HOME``) names a link
  under HOME whose target is outside HOME;
- linkhooks: the root is outside HOME and its ``hooks`` folder links into
  ``~/dotfiles``.

After ``install -g <bundle with a hook and scripts/start.sh>``, ``uninstall -g`` exits 0
and leaves no hook entry, hook file, ``scripts/`` file or lockfile row of the bundle;
the links, their targets and the user's files stay. A repeat says the name is not
installed. A plain root (no link) is the control.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, tree_digest, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I1", "P-INV-I7", "P-INV-I8", "P-LAW-outcome.status_matches_state"),
]

_VARIABLE = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "copilot": "COPILOT_HOME"}
_NAME = "nb-hooked"
# An enforcing org policy with a real rule (an empty one enforces nothing).
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)


def _hooked_bundle(
    world: ReplayWorld,
    tmp_path: Path,
    *,
    script: bool = True,
    name: str = _NAME,
    command: str = "echo hi",
    script_dir: str = "scripts",
    script_name: str = "start.sh",
    extra: str | None = None,
) -> Path:
    """A packed claude-plugin bundle with one SessionStart hook running scripts/start.sh
    (or, hooks-only, an inline command)."""
    source = world.sources / name
    dist = tmp_path / "dist" / name
    write(source / ".apm/skills/s/SKILL.md", "---\nname: s\ndescription: marker\n---\nHi.\n")
    if not script:
        write(
            source / ".apm/hooks/start.json",
            (
                json.dumps(
                    {
                        "hooks": {
                            "SessionStart": [{"hooks": [{"type": "command", "command": command}]}]
                        }
                    }
                )
            ),
        )
        write(
            source / "apm.yml",
            f"name: {name}\nversion: 1.0.0\nlicense: MIT\ndescription: d\n"
            "targets: [claude]\ndependencies:\n  apm: []\n",
        )
        world.apm("install", "--no-policy", cwd=source)
        world.apm("pack", "--format", "claude-plugin", "-o", str(dist), cwd=source)
        (bundle,) = sorted(dist.iterdir())
        return bundle
    run = f"{script_dir}/{script_name}" if script_dir else script_name  # "": plugin root
    write(
        source / ".apm/hooks/start.json",
        (
            '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", '
            f'"command": "${{CLAUDE_PLUGIN_ROOT}}/{run}"}}]}}]}}}}'
        ),
    )
    write(source / run, "#!/bin/sh\necho hi\n").chmod(0o755)
    if extra:  # a script beside it that no hook runs
        write(source / script_dir / extra, "#!/bin/sh\necho spare\n").chmod(0o755)
    write(
        source / "apm.yml",
        f"name: {name}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    world.apm("install", "--no-policy", cwd=source)
    world.apm("pack", "--format", "claude-plugin", "-o", str(dist), cwd=source)
    (bundle,) = sorted(dist.iterdir())
    return bundle


def _layout(tmp_path: Path, home: Path, target: str, layout: str) -> tuple[Path, list[Path]]:
    """The root to configure and the links the layout makes (``[]`` for the plain control)."""
    outside = tmp_path / "elsewhere"
    if layout in ("symroot", "symroot-home"):
        real = (home / "dotfiles" if layout == "symroot-home" else outside) / f"{target}-real"
        real.mkdir(parents=True)
        root = home / f"{target}-link"
        root.symlink_to(real)
        write(real / "user-own.txt", "mine\n")
        return root, [root]
    root = outside / f"{target}-root"
    root.mkdir(parents=True)
    write(root / "user-own.txt", "mine\n")
    if layout == "plain":
        return root, []
    dotfiles = home / f"dotfiles/{target}-hooks"
    dotfiles.mkdir(parents=True)
    write(dotfiles / "user-own-hooks.txt", "mine\n")
    (root / "hooks").symlink_to(dotfiles)
    return root, [root / "hooks"]


def _world(
    tmp_path: Path, apm_binary_path: Path, target: str, layout: str, command: str = "echo hi"
):
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    script = layout not in ("hooks-only", "symroot-inline")
    bundle = _hooked_bundle(world, tmp_path, script=script, command=command)
    layout = {"hooks-only": "linkhooks", "symroot-inline": "symroot"}.get(layout, layout)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", f"name: user\nversion: 1.0.0\ntargets: [{target}]\n")
    # Policy ON: an enforcing org policy the -g commands load (it denies nothing here).
    policy = write(tmp_path / "org-policy.yml", _POLICY)
    world.apm("config", "set", "policy-source", str(policy))
    if target not in _VARIABLE:  # a harness outside the relocatable three: default root
        return world, bundle, home, home / f".{target}", []
    root, links = _layout(tmp_path, home, target, layout)
    world.env[_VARIABLE[target]] = str(root)
    return world, bundle, home, root, links


def _snapshot(home: Path, real: Path) -> tuple[dict[str, bytes], ...]:
    return tree_digest(real), tree_digest(home / ".apm"), tree_digest(home / "dotfiles")


def _bundle_traces(home: Path, root: Path) -> list[str]:
    """Every file, config line and lock line that still names the bundle."""
    found: list[str] = []
    real = Path(os.path.realpath(root))
    for top in {real, home / "dotfiles"}:
        if not top.is_dir():
            continue
        for path in sorted(top.rglob("*")):
            if not path.is_file():
                continue
            if _NAME in path.relative_to(top).as_posix():
                found.append(f"file {path}")
            elif path.suffix == ".json" and _NAME in path.read_text(errors="replace"):
                found.append(f"entry {path}")
    lock = home / ".apm/apm.lock.yaml"
    if lock.exists():
        found += [f"lock {line.strip()}" for line in lock.read_text().splitlines() if _NAME in line]
    return found


# plain and hooks-only (under the linked layout, D9-7276) are the controls: as on main.
@pytest.mark.parametrize("layout", ["symroot", "linkhooks", "plain", "hooks-only"])
@pytest.mark.parametrize("target", sorted(_VARIABLE))
def test_uninstall_g_removes_what_install_wrote_through_a_dotfiles_link(
    tmp_path: Path, apm_binary_path: Path, target: str, layout: str
) -> None:
    world, bundle, home, root, links = _world(tmp_path, apm_binary_path, target, layout)
    pointers = {link: os.readlink(link) for link in links}
    user_files = {p: p.read_bytes() for p in home.rglob("user-own*.txt")}
    user_files |= {p: p.read_bytes() for p in Path(os.path.realpath(root)).glob("user-own*.txt")}

    installed = world.apm("install", "-g", "--target", target, str(bundle))
    assert "enforcement=block" in installed.stdout + installed.stderr  # policy ON, applied
    assert _bundle_traces(home, root), "the install wrote nothing to remove"
    real = Path(os.path.realpath(root))
    before_dry = _snapshot(home, real)

    dry = world.apm("uninstall", "-g", "--dry-run", _NAME)
    assert _snapshot(home, real) == before_dry  # (f) writes nothing
    assert f"Would remove hooks from local bundle '{_NAME}'" in dry.stdout + dry.stderr

    removed = world.apm("uninstall", "-g", _NAME)  # (a)/(b): exit 0

    said = " ".join((removed.stdout + removed.stderr).split())
    assert _bundle_traces(home, root) == [], said  # (a)/(b): nothing of the bundle stays
    assert f"Removed hooks from local bundle '{_NAME}'" in said  # (g): said only when true
    for link, pointer in pointers.items():  # (c) the links and their targets stay
        assert link.is_symlink() and os.readlink(link) == pointer
    for path, data in user_files.items():
        assert path.read_bytes() == data

    state = _snapshot(home, real)
    again = world.apm("uninstall", "-g", _NAME, expect=1)  # (d)
    assert f"{_NAME} is not installed" in again.stdout + again.stderr
    assert _snapshot(home, real) == state


@pytest.mark.parametrize("layout", ["symroot", "linkhooks"])
@pytest.mark.parametrize("target", sorted(_VARIABLE))
def test_uninstall_g_never_says_removed_for_a_script_the_user_edited(
    tmp_path: Path, apm_binary_path: Path, target: str, layout: str
) -> None:
    """(g): a hook script the user edited stays, and no "Removed" line claims otherwise."""
    world, bundle, home, root, _links = _world(tmp_path, apm_binary_path, target, layout)
    world.apm("install", "-g", "--target", target, str(bundle))
    real = Path(os.path.realpath(root))
    (script,) = [
        p for top in (real, home / "dotfiles") if top.is_dir() for p in top.rglob("start.sh")
    ]
    script.write_text("#!/bin/sh\necho mine\n")
    before = _snapshot(home, real)

    dry = world.apm("uninstall", "-g", "--dry-run", _NAME, expect=1)
    assert _snapshot(home, real) == before  # the dry run writes nothing
    result = world.apm("uninstall", "-g", _NAME, expect=1)

    # Refused before any change (uninstall.md:263-265), and the dry run says the same.
    assert _snapshot(home, real) == before
    assert script.read_text() == "#!/bin/sh\necho mine\n"
    said = " ".join((result.stdout + result.stderr).split())
    refusal = re.findall(
        r"\[!\] Cannot remove hook file (\S+): it changed since APM deployed it\.", said
    )
    assert refusal and all(path.endswith("start.sh") for path in refusal), said
    for line in (
        "[!] Uninstall stopped: managed hook cleanup is incomplete; apm.yml, apm.lock.yaml "
        "and deployed files were not changed.",
        f"Restore or delete each hook entry or file named above, then run "
        f"'apm uninstall -g {_NAME}' to remove the packages.",
        "[x] Uninstall refused before any change.",
    ):
        assert line in said, said
    assert " ".join((dry.stdout + dry.stderr).split()) == said
    assert f"Removed hooks from local bundle '{_NAME}'" not in said, said

    # The printed remedy: delete the edited file, then run the printed command. It converges.
    script.unlink()
    world.apm("uninstall", "-g", _NAME)
    assert _bundle_traces(home, root) == []


def test_a_harness_outside_the_relocatable_three_uninstalls_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(e) control: Cursor at its default root (a plain folder) installs and uninstalls as on main."""
    world, bundle, home, root, _links = _world(tmp_path, apm_binary_path, "cursor", "plain")
    root.mkdir(exist_ok=True)  # the ordinary case: Cursor's folder exists
    world.apm("install", "-g", "--target", "cursor", str(bundle))

    removed = world.apm("uninstall", "-g", _NAME)

    assert removed.returncode == 0, removed.stdout + removed.stderr
    lock = home / ".apm/apm.lock.yaml"
    assert not lock.exists() or _NAME not in lock.read_text()
    assert _bundle_traces(home, root) == []


def _add_lock_row(home: Path, like: str, value: str, file: Path) -> None:
    """Record *value* as another bundle row, shaped like the row *like* (a crafted lock)."""
    import copy

    from apm_cli.utils.content_hash import compute_file_hash
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    lock = home / ".apm/apm.lock.yaml"
    data = load_yaml(lock)
    digest = compute_file_hash(file)
    for rows in [v for v in data.values() if isinstance(v, list)]:
        for row in [r for r in rows if isinstance(r, dict) and r.get("value") == like]:
            rows.append({**copy.deepcopy(row), "value": value, "content_hash": digest})
    data["local_deployed_files"].append(value)
    data["local_deployed_file_hashes"][value] = digest
    dump_yaml(data, lock)


def test_a_row_climbing_out_of_the_scripts_folder_never_removes_a_user_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A recorded row with a '..' segment is never a bundle script: through a dotfiles
    hooks link at the default root it would reach the user's own file."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    bundle = _hooked_bundle(world, tmp_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [copilot]\n")
    policy = write(tmp_path / "org-policy.yml", _POLICY)
    world.apm("config", "set", "policy-source", str(policy))
    dotfiles = home / "dotfiles/copilot-hooks"
    mine = write(dotfiles / "user-own-hooks.txt", "mine\n")
    (home / ".copilot").mkdir()
    (home / ".copilot/hooks").symlink_to(dotfiles)
    world.apm("install", "-g", "--target", "copilot", str(bundle))
    from apm_cli.utils.yaml_io import load_yaml

    recorded = load_yaml(home / ".apm/apm.lock.yaml")["local_deployed_files"]
    like = next(value for value in recorded if value.endswith("start.sh"))
    _add_lock_row(home, like, ".copilot/hooks/scripts/nb-hooked/../../user-own-hooks.txt", mine)

    world.apm("uninstall", "-g", _NAME, expect=None)

    assert mine.read_text() == "mine\n"


def test_a_hooks_link_into_a_package_never_removes_from_the_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The removal never follows a hooks link into a package (the -g link policy)."""
    world, bundle, home, _root, _links = _world(tmp_path, apm_binary_path, "claude", "linkhooks")
    world.apm("install", "-g", "--target", "claude", str(bundle))
    dotfiles = home / "dotfiles/claude-hooks"
    (script,) = list(dotfiles.rglob("start.sh"))
    write(dotfiles / "apm.yml", "name: dotfiles\nversion: 1.0.0\n")

    world.apm("uninstall", "-g", _NAME, expect=None)

    assert script.is_file(), "removed a file inside a package"


@pytest.mark.parametrize("harness", ["claude", "codex", "copilot"])
def test_a_folder_below_the_hooks_link_linked_into_a_package_is_never_followed(
    tmp_path: Path, apm_binary_path: Path, harness: str
) -> None:
    """A link BELOW the user's hooks link, into a package, is refused like the root one:
    uninstall removes nothing inside the package (#7331 review)."""
    world, bundle, home, _root, _links = _world(tmp_path, apm_binary_path, harness, "linkhooks")
    world.apm("install", "-g", "--target", harness, str(bundle))
    (script,) = list((home / "dotfiles").rglob("start.sh"))
    hooks = next(p for p in script.parents if p.parent == home / "dotfiles")
    folder = hooks / script.relative_to(hooks).parts[0]  # the first folder below the root
    package = hooks / "pkg"
    write(package / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    folder.rename(package / folder.name)
    folder.symlink_to(package / folder.name, target_is_directory=True)
    inside = {p: p.read_bytes() for p in package.rglob("*") if p.is_file()}
    assert any(p.name == "start.sh" for p in inside)  # the hash-matching script

    world.apm("uninstall", "-g", _NAME, expect=None)

    assert {p: p.read_bytes() for p in package.rglob("*") if p.is_file()} == inside
    assert folder.is_symlink(), "the user's link was replaced"


def test_claude_and_copilot_sharing_a_root_uninstall_both_bundles_scripts(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """One relocated root for Claude and Copilot: each target's script row is read under
    its own folder, so uninstall leaves nothing of the bundle."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    bundle = _hooked_bundle(world, tmp_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    policy = write(tmp_path / "org-policy.yml", _POLICY)
    world.apm("config", "set", "policy-source", str(policy))
    root = tmp_path / "elsewhere/shared-root"
    root.mkdir(parents=True)
    world.env["CLAUDE_CONFIG_DIR"] = world.env["COPILOT_HOME"] = str(root)
    world.apm("install", "-g", str(bundle))
    assert list(root.rglob("start.sh")), "the install placed no script"

    removed = world.apm("uninstall", "-g", _NAME)

    assert removed.returncode == 0
    assert not list(root.rglob("start.sh")), sorted(p.as_posix() for p in root.rglob("*"))


def _recorded(home: Path) -> dict[Path, str | None]:
    """The user lockfile's local-bundle rows: each recorded file with its recorded hash."""
    data = load_yaml(home / ".apm/apm.lock.yaml")
    hashes = data.get("local_deployed_file_hashes") or {}
    return {
        Path(value) if Path(value).is_absolute() else home / value: hashes.get(value)
        for value in data.get("local_deployed_files") or ()
    }


def _script_of(root: Path, target: str, slug: str) -> Path:
    """Where the hook integrator copies a bundle's scripts/start.sh for *target*."""
    base = root / "hooks/scripts" if target == "copilot" else root / "hooks"
    return base / slug / "scripts/start.sh"


@pytest.mark.parametrize(
    ("bundles", "removed", "shared"),
    [
        ((("claude", "scripts"), ("copilot", "other")), 0, True),
        ((("claude", "scripts"), ("copilot", "other")), 1, True),
        ((("copilot", "scripts"), ("claude", "other")), 0, True),
        ((("copilot", "scripts"), ("claude", "other")), 1, True),
        ((("claude", "scripts"), ("copilot", "other")), 0, False),
        ((("claude", "scripts"), ("claude", "other")), 0, True),
    ],
    ids=[
        "claude-scripts-removed",
        "copilot-other-removed",
        "copilot-scripts-removed",
        "claude-other-removed",
        "separate-roots",
        "one-target",
    ],
)
def test_uninstalling_one_bundle_on_a_shared_root_never_touches_another_bundles_script(
    tmp_path: Path, apm_binary_path: Path, bundles, removed: int, shared: bool
) -> None:
    """#7334: with Claude and Copilot on one root, each script belongs to the bundle and
    target that wrote it, whatever the bundles are named."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    policy = write(tmp_path / "org-policy.yml", _POLICY)
    world.apm("config", "set", "policy-source", str(policy))
    roots = {"claude": tmp_path / "elsewhere/claude", "copilot": tmp_path / "elsewhere/copilot"}
    if shared:
        roots = dict.fromkeys(roots, tmp_path / "elsewhere/shared-root")
    for root in roots.values():
        root.mkdir(parents=True, exist_ok=True)
    world.env["CLAUDE_CONFIG_DIR"] = str(roots["claude"])
    world.env["COPILOT_HOME"] = str(roots["copilot"])
    for target, name in bundles:
        packed = _hooked_bundle(world, tmp_path, name=name)
        installed = world.apm("install", "-g", "--target", target, str(packed))
        assert "enforcement=block" in installed.stdout + installed.stderr  # policy ON
    (gone_target, gone), (kept_target, kept) = bundles[removed], bundles[1 - removed]
    gone_script = _script_of(roots[gone_target], gone_target, gone)
    kept_script = _script_of(roots[kept_target], kept_target, kept)
    assert gone_script.is_file() and kept_script.is_file()
    kept_files = {
        p: p.read_bytes()
        for p in roots[kept_target].rglob("*")
        if p.is_file() and (p == kept_script or p.name == f"{kept}-hooks.json")
    }
    kept_rows = {p: h for p, h in _recorded(home).items() if p in kept_files}
    assert set(kept_rows) == set(kept_files), _recorded(home)

    result = world.apm("uninstall", "-g", gone, expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert not gone_script.exists(), "the removed bundle's script stayed"
    assert {p: p.read_bytes() for p in kept_files} == kept_files
    assert {p: h for p, h in _recorded(home).items() if p in kept_files} == kept_rows
    assert gone_script not in _recorded(home)
    if kept_target == "claude":
        assert kept_script.as_posix() in (roots["claude"] / "settings.json").read_text()
    assert (result.stdout + result.stderr).isascii()


_ROOT_PLACED = re.compile(
    r"placed files inside the package at (\S+) through the link (\S+)(?:: (.+?)\. Delete those "
    r"files(?:, then the folders they leave empty: (.+?))?)?(?:\. Keep (.+?): changed since "
    r"APM installed it)?(?:\. Remove the entries recorded for local bundle '[^']+' from "
    r"(\S+), then any event they leave empty)?((?:\. Remove APM's hook handlers from \S+, then any entry or event they "
    r"leave empty: .+?)*)\. Point (\w+(?: and \w+)*) at a regular folder outside the "
    r"package\. No APM writes were made\."
)
_SKILLS_STAY = re.compile(r"Skills local bundle '([^']+)' deployed stay under (\S+): ")


def _drop_recorded(sidecar: Path, slug: str) -> None:
    """The printed manual step: take *slug*'s entries out of an apm-hooks.json."""
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    data = {
        event: [e for e in entries if e.get("_apm_source") != f"local-bundle::{slug}"]
        for event, entries in data.items()
    }
    sidecar.write_text(json.dumps({k: v for k, v in data.items() if v}), encoding="utf-8")


_REMOVE = re.compile(
    r"Remove APM's hook handlers from (\S+), then any entry or event they leave empty: "
    r"(.+?)(?=\. Remove APM's|$)"
)
_HANDLER = re.compile(r"(\w+) entry (\d+)(?: handler (\d+))? \(runs ")


def _drop_handlers(config: Path, places: str) -> None:
    """The printed manual step: take out the named handlers, then what they leave empty."""
    data = json.loads(config.read_text(encoding="utf-8"))
    hooks = data["hooks"]
    for event, entry, handler in sorted(
        ((e, int(i), int(j) if j else 0) for e, i, j in _HANDLER.findall(places)), reverse=True
    ):
        if handler:
            del hooks[event][entry - 1]["hooks"][handler - 1]
            if not hooks[event][entry - 1]["hooks"]:
                del hooks[event][entry - 1]
        else:
            del hooks[event][entry - 1]
    data["hooks"] = {event: entries for event, entries in hooks.items() if entries}
    if not data["hooks"]:
        del data["hooks"]
    config.write_text(json.dumps(data), encoding="utf-8")


_SECRET = "ghp_" + "Z9" * 18
_USER_HANDLER = {"type": "command", "command": "echo user-own"}


# The package's own settings.json: only an empty hook map (T2), or a SessionEnd handler
# running the very command APM merges under SessionStart (T3).
_OWN_SETTINGS = {
    "bare": '{"hooks": {}}\n',
    "same-command": json.dumps(
        {"hooks": {"SessionEnd": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}
    ),
}


def _root_in_package(
    tmp_path: Path,
    apm_binary_path: Path,
    target: str,
    shape: str,
    own: bool,
    command: str,
    twist: str | None = None,
):
    """A world whose configured root ends up a link into a package (an apm.yml).

    ``symroot``/``inline``: the root was such a link at install (a bundle with scripts, or
    one with an inline command only), its target becomes a package. ``moved``: the root was
    a regular folder at install, then moved into a package and replaced by a link to it.
    """
    layout = {
        "symroot": "symroot",
        "home": "symroot-home",
        "inline": "symroot-inline",
        "moved": "plain",
    }[shape]
    world, bundle, home, root, _links = _world(tmp_path, apm_binary_path, target, layout, command)
    real = Path(os.path.realpath(root))
    if own:
        write(real / "settings.json", _OWN_SETTINGS.get(twist, '{"model": "package-own"}\n'))
    pristine = tree_digest(real)
    world.apm("install", "-g", "--target", target, str(bundle))
    if shape == "moved":
        package = tmp_path / "elsewhere" / f"pkg-{target}"
        root.rename(package)
        root.symlink_to(package, target_is_directory=True)
        real = package
    write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    return world, home, root, real, pristine


@pytest.mark.parametrize(
    ("target", "shape", "own", "twist"),
    [
        ("claude", "symroot", False, None),
        ("claude", "symroot", True, None),
        ("codex", "symroot", False, None),
        ("copilot", "symroot", False, None),
        ("claude", "inline", False, None),
        ("codex", "inline", False, None),
        ("claude", "moved", False, None),
        ("codex", "moved", False, None),
        ("copilot", "moved", False, None),
        ("claude", "inline", True, "secret"),
        ("claude", "symroot", False, "edited"),
        ("claude", "home", False, "edited"),
        ("claude", "symroot", True, "bare"),
        ("claude", "inline", True, "same-command"),
    ],
    ids=[
        "claude",
        "claude-own-settings",
        "codex",
        "copilot",
        "claude-inline-command",
        "codex-inline-command",
        "claude-moved-root",
        "codex-moved-root",
        "copilot-moved-root",
        "claude-secret-command",
        "claude-edited-script",
        "claude-edited-script-under-a-home-root",
        "claude-package-settings-with-only-apm-hooks",
        "claude-package-handler-with-apm-command-in-another-event",
    ],
)
def test_a_relocated_root_link_into_a_package_is_refused_before_any_change(
    tmp_path: Path, apm_binary_path: Path, target: str, shape: str, own: bool, twist: str | None
) -> None:
    """#7355: the configured root is a link the -g policy refuses because it reaches a
    package. Uninstall removes nothing there, whatever rows the bundle has, and names every
    APM write: files it created to delete, handlers it merged into the package's own files
    to take out (by place, the command redacted). A script edited since install is named
    and kept; a user's handler beside APM's is never on the list. Run as printed, those
    steps leave no APM content and every package and user byte."""
    command = f"curl -H 'Authorization: Bearer {_SECRET}' https://example.invalid/h"
    world, home, root, real, pristine = _root_in_package(
        tmp_path,
        apm_binary_path,
        target,
        shape,
        own,
        command if twist == "secret" else "echo hi",
        twist,
    )
    edited = None
    if twist == "edited":
        (edited,) = (p for p in real.rglob("start.sh") if _NAME in p.parts)
        edited.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", _NAME, expect=1)

    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    output = " ".join((refused.stdout + refused.stderr).split())
    assert _SECRET not in refused.stdout + refused.stderr, "a hook command's secret was printed"
    found = _ROOT_PLACED.search(output)
    assert found, output
    package, link, files, folders, changed, sidecar, removals, variable = found.groups()
    # A shared-format file is never deleted, only its APM entries taken out (#7355 v6).
    assert "apm-hooks.json" not in (files or "") and "settings.json" not in (files or "")
    assert (Path(package), Path(link), variable) == (real / "apm.yml", root, _VARIABLE[target])
    assert "apm uninstall" not in output, "a command that cannot converge was promised"
    named = [Path(name) for name in files.split(", ")] if files else []
    # Never a package file, nor a user-edited one, to delete: only what APM created.
    assert all(path.relative_to(real).as_posix() not in pristine for path in named), named
    assert edited not in named
    assert (changed == str(edited)) if edited else changed is None, output
    edits = _REMOVE.findall(removals)
    # Deletion is advised only for a config the provenance record shows APM created where
    # it is; a root moved after install loses that proof, so only APM's handlers go.
    assert bool(edits) == (target != "copilot"), removals  # copilot merges into no config
    # The steps, as printed.
    for path in named:
        path.unlink()
    for name in folders.split(", ") if folders else ():
        Path(name).rmdir()
    for config, places in edits:
        _drop_handlers(Path(config), places)
    if sidecar:
        _drop_recorded(Path(sidecar), _NAME)
    fresh = tmp_path / f"{target}-config"
    fresh.mkdir()
    world.env[variable] = str(fresh)

    left = tree_digest(real)
    kept = {edited.relative_to(real).as_posix()} if edited else set()
    for config in [config for config, _places in edits] + ([sidecar] if sidecar else []):
        name = Path(config).relative_to(real).as_posix()
        if name not in pristine:  # emptied, kept
            kept.add(name)
            assert _NAME not in left[name].decode(), left[name]
    # Skills stay, as after a real uninstall: it removes a local bundle's hooks only.
    kept |= {name for name in left if name.startswith("skills/")}
    assert set(left) == set(pristine) | {"apm.yml"} | kept, sorted(set(left) ^ set(pristine))
    for name, data in pristine.items():
        if name == "settings.json" and own:  # the package's own file, edited
            mine, theirs = json.loads(left[name]), json.loads(data)
            assert {k: v for k, v in mine.items() if v != {}} == {
                k: v for k, v in theirs.items() if v != {}
            }
        else:
            assert left[name] == data, name
    assert not any(_NAME in name for name in set(left) - kept)
    # The stale lock row is the accepted 1.1 limitation (#7366): nothing is claimed.
    lock = (home / ".apm/apm.lock.yaml").read_bytes()
    after = world.apm("uninstall", "-g", _NAME, expect=1)
    assert f"{_NAME} is not installed" in after.stdout + after.stderr
    assert (home / ".apm/apm.lock.yaml").read_bytes() == lock


# Claude bundle 'scripts': its script folder and name, and the Copilot bundle named like it.
_LAYOUTS = {
    "bin": ("bin", "start.sh", "bin"),
    "nested": ("lib/scripts", "x.sh", "lib"),
}


@pytest.mark.parametrize(
    ("layout", "claude_first", "stale", "uninstalled"),
    [
        (layout, first, False, which)
        for layout in _LAYOUTS
        for first in (True, False)
        for which in ("claude", "copilot")
    ]
    + [("bin", True, True, "claude"), ("bin", False, True, "copilot")],
)
def test_a_claude_script_under_a_folder_named_like_a_copilot_bundle_stays_the_claude_bundles(
    tmp_path: Path,
    apm_binary_path: Path,
    layout: str,
    claude_first: bool,
    stale: bool,
    uninstalled: str,
) -> None:
    """#7373, #7372 review: on a root Claude and Copilot share, Claude bundle 'scripts'
    ships a script whose deployed path also reads as a folder of the Copilot bundle named
    like it ('bin': hooks/scripts/bin/start.sh; nested 'lib/scripts/x.sh' beside Copilot
    'lib''s own scripts/, the #7372 :224 shape). In either install order, and after a later install of a
    third bundle rewrote the lock (stale), uninstalling one bundle removes its own script
    and lock row and keeps every byte and row of the other."""
    folder, name, other = _LAYOUTS[layout]
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    root = tmp_path / "elsewhere/shared-root"
    root.mkdir(parents=True)
    world.env["CLAUDE_CONFIG_DIR"] = world.env["COPILOT_HOME"] = str(root)
    installs = [
        (
            "claude",
            _hooked_bundle(world, tmp_path, name="scripts", script_dir=folder, script_name=name),
        ),
        ("copilot", _hooked_bundle(world, tmp_path, name=other)),
    ]
    if stale:
        installs.append(("claude", _hooked_bundle(world, tmp_path, name="third")))
    for target, bundle in installs if claude_first else [*installs[1::-1], *installs[2:]]:
        installed = world.apm("install", "-g", "--target", target, str(bundle))
        assert "enforcement=block" in installed.stdout + installed.stderr
    scripts = {
        "claude": root / "hooks/scripts" / folder / name,
        "copilot": root / "hooks/scripts" / other / "scripts/start.sh",
    }
    assert all(p.is_file() for p in scripts.values()), sorted(root.rglob("*"))
    slug = "scripts" if uninstalled == "claude" else other
    gone = scripts[uninstalled]
    kept = {p for p in scripts.values() if p != gone}
    if uninstalled == "claude":
        kept.add(root / f"hooks/{other}-hooks.json")
    kept_files = {p: p.read_bytes() for p in kept}
    kept_rows = {p: h for p, h in _recorded(home).items() if p in kept_files}
    assert set(kept_rows) == kept, sorted(_recorded(home))

    result = world.apm("uninstall", "-g", slug, expect=None)

    said = result.stdout + result.stderr
    assert result.returncode == 0, said
    assert f"Removed hooks from local bundle '{slug}'" in said, said
    assert not gone.exists(), "the uninstalled bundle's script stayed"
    assert gone not in _recorded(home), "its lockfile row stayed"
    assert {p: p.read_bytes() for p in kept_files} == kept_files
    assert {p: h for p, h in _recorded(home).items() if p in kept_files} == kept_rows
    again = world.apm("uninstall", "-g", slug, expect=None)
    assert again.returncode == 1 and f"{slug} is not installed" in (again.stdout + again.stderr), (
        again.stdout + again.stderr
    )
    assert {p: p.read_bytes() for p in kept_files} == kept_files


@pytest.mark.parametrize(
    ("claude_name", "copilot_name"),
    [
        ("a-much-longer-claude-config-root", "cp"),
        ("a-much-longer-claude-config-root", "copilot-root"),
        ("claude-root", "cp"),
        ("claude-root", "copilot-root"),
        ("zz-claude", "cp"),
        ("aa", "copilot-root"),
    ],
)
def test_a_copilot_script_behind_hooks_links_two_roots_share_stays_its_bundles(
    tmp_path: Path, apm_binary_path: Path, claude_name: str, copilot_name: str
) -> None:
    """#7372 review, #7562: a Claude root and a Copilot root whose hooks links point at one
    dotfiles folder, whatever their names' lengths or order. The Copilot script of bundle
    'other' reads, by resolved folder, as Claude bundle 'scripts' too; its own recorded hook
    runs it, so uninstalling 'scripts' removes only its own: other's script and its lock
    row stay, and uninstalling 'other' then removes both (no orphan)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    shared = home / "dotfiles/hooks"
    shared.mkdir(parents=True)
    claude_root = tmp_path / "elsewhere" / claude_name
    copilot_root = tmp_path / "elsewhere" / copilot_name
    for root in (claude_root, copilot_root):
        root.mkdir(parents=True)
        os.symlink(shared, root / "hooks", target_is_directory=True)
    world.env["CLAUDE_CONFIG_DIR"], world.env["COPILOT_HOME"] = str(claude_root), str(copilot_root)
    claude = _hooked_bundle(world, tmp_path, name="scripts", script_dir="bin")
    world.apm("install", "-g", "--target", "claude", str(claude))
    world.apm(
        "install", "-g", "--target", "copilot", str(_hooked_bundle(world, tmp_path, name="other"))
    )
    gone, kept = shared / "scripts/bin/start.sh", shared / "scripts/other/scripts/start.sh"
    assert gone.is_file() and kept.is_file(), sorted(shared.rglob("*"))
    kept_bytes = kept.read_bytes()

    result = world.apm("uninstall", "-g", "scripts", expect=None)

    said = result.stdout + result.stderr
    assert result.returncode == 0, said
    assert "Removed hooks from local bundle 'scripts'" in said, said
    assert not gone.exists(), "the uninstalled bundle's script stayed"
    assert kept.read_bytes() == kept_bytes, "another bundle's script changed"
    assert any(p.name == "start.sh" and "other" in p.parts for p in map(Path, _recorded(home)))

    removed = world.apm("uninstall", "-g", "other", expect=0)

    said = removed.stdout + removed.stderr
    assert "Removed hooks from local bundle 'other'" in said, said
    assert not kept.exists(), "the last bundle's script stayed behind"
    assert not [p for p in map(Path, _recorded(home)) if "other" in p.parts], _recorded(home)


@pytest.mark.parametrize("first", ["claude", "copilot"])
def test_a_script_two_installed_bundles_both_run_is_kept_and_named(
    tmp_path: Path, apm_binary_path: Path, first: str
) -> None:
    """#7373: Claude bundle 'scripts' (bin/start.sh) and Copilot bundle 'bin' (a root
    start.sh) both deploy and run hooks/scripts/bin/start.sh on one root. Uninstalling
    either keeps that script byte for byte, names it in one warning, and leaves the other
    bundle's hook config running it; uninstalling the other then removes it."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    root = tmp_path / "elsewhere/shared-root"
    root.mkdir(parents=True)
    world.env["CLAUDE_CONFIG_DIR"] = world.env["COPILOT_HOME"] = str(root)
    claude = _hooked_bundle(world, tmp_path, name="scripts", script_dir="bin")
    copilot = _hooked_bundle(world, tmp_path, name="bin", script_dir="")
    world.apm("install", "-g", "--target", "claude", str(claude))
    world.apm("install", "-g", "--target", "copilot", str(copilot))
    shared = root / "hooks/scripts/bin/start.sh"
    assert shared.is_file(), sorted(root.rglob("*"))
    configs = {"claude": root / "settings.json", "copilot": root / "hooks/bin-hooks.json"}
    assert all(str(shared) in p.read_text(encoding="utf-8") for p in configs.values())
    slug, other = ("scripts", "bin") if first == "claude" else ("bin", "scripts")
    later = "copilot" if first == "claude" else "claude"
    script = shared.read_bytes()

    result = world.apm("uninstall", "-g", slug, expect=None)

    said = result.stdout + result.stderr
    assert result.returncode == 0, said
    warned = [line for line in said.splitlines() if f"Kept hook script {shared}" in line]
    assert len(warned) == 1 and warned[0].startswith("[!]"), said
    # The whole output: the shared script is the one kept line; the other bundle's other
    # files there (its manifest, its skill) are never named (#7387).
    assert [line for line in said.splitlines() if "Kept hook script" in line] == warned, said
    # Run by both: the next step is the other bundle's uninstall, never a manual delete.
    assert "It goes when the last bundle that runs it is uninstalled." in warned[0], said
    assert "Delete it by hand" not in warned[0], said
    assert shared.read_bytes() == script, "a script another bundle runs was changed"
    assert shared in _recorded(home), "its lockfile row was dropped"
    assert str(shared) in configs[later].read_text(encoding="utf-8"), "the other bundle broke"

    last = world.apm("uninstall", "-g", other, expect=None)

    said = last.stdout + last.stderr
    assert last.returncode == 0 and "Kept hook script" not in said, said
    assert not shared.exists(), "the last bundle running it left it"
    assert shared not in _recorded(home)


def _lock_matches_disk(home: Path) -> list[str]:
    """Lock rows naming no file on disk (I1): empty when the lockfile claims only real files."""
    return sorted(str(path) for path in _recorded(home) if not path.exists())


def test_a_script_no_installed_bundle_runs_is_kept_and_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7373 v2, #7387: Claude bundle 'scripts' ships bin/run.sh (its hook) and bin/start.sh
    (no hook runs it); both read under Copilot bundle 'bin''s folder too. Uninstalling
    'scripts' keeps start.sh byte for byte, names it in the one kept line of the whole
    output with the manual step, and releases it: the lockfile no longer claims it (I1).
    Run as printed, the next install is a byte no-op, --frozen is clean, the lockfile names
    only files on disk at every step, and 'bin' stays byte for byte."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    root = tmp_path / "elsewhere/shared-root"
    root.mkdir(parents=True)
    world.env["CLAUDE_CONFIG_DIR"] = world.env["COPILOT_HOME"] = str(root)
    claude = _hooked_bundle(
        world, tmp_path, name="scripts", script_dir="bin", script_name="run.sh", extra="start.sh"
    )
    world.apm("install", "-g", "--target", "claude", str(claude))
    world.apm(
        "install", "-g", "--target", "copilot", str(_hooked_bundle(world, tmp_path, name="bin"))
    )
    spare, ran = root / "hooks/scripts/bin/start.sh", root / "hooks/scripts/bin/run.sh"
    assert spare.is_file() and ran.is_file(), sorted(root.rglob("*"))
    assert spare in _recorded(home)
    spare_bytes = spare.read_bytes()
    others = {
        name: data
        for name, data in tree_digest(root).items()
        if name.startswith(("hooks/bin-hooks.json", "hooks/scripts/bin/scripts/"))
    }
    assert others, sorted(tree_digest(root))

    result = world.apm("uninstall", "-g", "scripts", expect=None)

    said = result.stdout + result.stderr
    assert result.returncode == 0, said
    kept = [line for line in said.splitlines() if "Kept hook script" in line]
    assert len(kept) == 1 and f"Kept hook script {spare}" in kept[0], said
    assert kept[0].startswith("[!]"), said
    assert "Delete it by hand once no installed bundle's hooks run it." in kept[0], said
    assert spare.read_bytes() == spare_bytes, "a script no bundle provably owns was changed"
    assert spare not in _recorded(home), "the lockfile still claims a file the user may delete"
    assert not ran.exists() and ran not in _recorded(home)
    assert _lock_matches_disk(home) == []
    # The printed step: delete it by hand. Then the next commands converge.
    spare.unlink()
    assert _lock_matches_disk(home) == []
    settled = tree_digest(root), (home / ".apm/apm.lock.yaml").read_bytes()
    again = world.apm("install", "-g", expect=None)
    text = again.stdout + again.stderr
    assert again.returncode == 0 and "Kept hook script" not in text, text
    assert (tree_digest(root), (home / ".apm/apm.lock.yaml").read_bytes()) == settled
    frozen = world.apm("install", "-g", "--frozen", expect=None)
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    assert not spare.exists() and _lock_matches_disk(home) == []
    assert {name: tree_digest(root).get(name) for name in others} == others, "'bin' changed"


def _shared_root_in_package(tmp_path: Path, apm_binary_path: Path, package: bool):
    """Cloud F's world: CLAUDE_CONFIG_DIR and COPILOT_HOME are one link; Claude bundle
    'scripts' and Copilot bundle 'other' are installed through it; with *package* its
    target then becomes a package (an apm.yml)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    real = tmp_path / "elsewhere/shared-real"
    real.mkdir(parents=True)
    root = home / "shared-link"
    root.symlink_to(real)
    world.env["CLAUDE_CONFIG_DIR"] = world.env["COPILOT_HOME"] = str(root)
    claude = _hooked_bundle(world, tmp_path, name="scripts")
    copilot = _hooked_bundle(world, tmp_path, name="other")
    world.apm("install", "-g", "--target", "claude", str(claude))
    world.apm("install", "-g", "--target", "copilot", str(copilot))
    if package:
        write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    return world, home, root, real


def _follow_printed_steps(real: Path, said: str) -> tuple[set[str], str]:
    """Run the refusal's file and entry steps as printed; return the named files (relative)
    and the variables it says to point elsewhere (a configuration step left to the user)."""
    output = " ".join(said.split())
    found = _ROOT_PLACED.search(output)
    assert found, output
    _pkg, _link, files, folders, _changed, sidecar, removals, variables = found.groups()
    named = {Path(name).relative_to(real).as_posix() for name in files.split(", ")}
    for name in named:
        (real / name).unlink()
    for name in folders.split(", ") if folders else ():
        Path(name).rmdir()
    if sidecar:
        _drop_recorded(Path(sidecar), "scripts")
    for config, places in _REMOVE.findall(removals):
        _drop_handlers(Path(config), places)
    return named, variables


@pytest.mark.parametrize("package", [False, True], ids=["plain-shared-root", "package-root"])
def test_a_shared_relocated_root_in_a_package_lists_only_the_uninstalled_bundles_writes(
    tmp_path: Path, apm_binary_path: Path, package: bool
) -> None:
    """#7355 v6 (Cloud F): two bundles share a relocated root (CLAUDE_CONFIG_DIR and
    COPILOT_HOME one link). Inside a package, `uninstall -g scripts` refuses with steps
    naming only what the real uninstall removes for 'scripts' (never 'other''s files or
    any skill), shared-format files only as entries to take out, one line that skills
    stay, and every variable naming the link. Run verbatim (or, on a plain root, the real
    uninstall), 'other' and the skills stay byte for byte, `install -g --frozen` changes
    nothing, and a second uninstall is a no-op."""
    twin, _home, _root, twin_real = _shared_root_in_package(
        tmp_path / "twin", apm_binary_path, False
    )
    before = tree_digest(twin_real)
    twin.apm("uninstall", "-g", "scripts")
    removed = set(before) - set(tree_digest(twin_real))
    world, home, root, real = _shared_root_in_package(tmp_path / "pkg", apm_binary_path, package)
    others = {
        name: data
        for name, data in tree_digest(real).items()
        if name.startswith(("hooks/other-hooks.json", "hooks/scripts/other/", "skills/"))
    }
    assert len(others) == 3, sorted(tree_digest(real))
    if not package:  # the real uninstall: the control the printed steps are measured by
        done = world.apm("uninstall", "-g", "scripts")
        # The whole output: 'scripts' owns every file it removes, so nothing is kept, and
        # no kept line ever names 'other''s files or a skill (#7387).
        kept = [line for line in (done.stdout + done.stderr).splitlines() if "Kept hook" in line]
        assert kept == [], done.stdout + done.stderr
    else:
        snapshot = _snapshot(home, real)
        refused = world.apm("uninstall", "-g", "scripts", expect=1)
        assert _snapshot(home, real) == snapshot, "a refused uninstall changed bytes"
        said = refused.stdout + refused.stderr
        output = " ".join(said.split())
        found = _ROOT_PLACED.search(output)
        assert found, output
        assert Path(found.group(2)) == root, output
        assert found.group(6) == str(real / "apm-hooks.json"), output  # entries only (v6)
        stays = [line for line in said.splitlines() if _SKILLS_STAY.search(line)]
        assert len(stays) == 1 and str(real / "skills") in stays[0], said
        named, variables = _follow_printed_steps(real, said)
        assert named <= removed, sorted(named - removed)  # never more than the real uninstall
        assert not named & set(others), sorted(named & set(others))
        assert not named & {"apm-hooks.json", "settings.json"}, named
        assert set(variables.split(" and ")) == {"CLAUDE_CONFIG_DIR", "COPILOT_HOME"}, variables

    left = tree_digest(real)
    assert {name: left.get(name) for name in others} == others, "the other bundle changed"
    assert "local-bundle::scripts" not in left.get("apm-hooks.json", b"").decode()
    assert not [name for name in left if name.startswith("hooks/scripts/scripts/")]
    state = _snapshot(home, real)
    frozen = world.apm("install", "-g", "--frozen", expect=None)
    said = frozen.stdout + frozen.stderr
    if package:
        # QL ruling (#7372, v6 (c) split): the lock still records 'scripts' and no command
        # converges there yet (#7366), so frozen refuses with APM's own message, naming
        # nothing of 'other'. Its printed remedy is the strict known failure below.
        assert frozen.returncode == 1 and "[x] --frozen:" in said, said
        assert "Traceback" not in said and "is not in the subpath" not in said, said
        assert not any(name in said for name in others), said
    else:
        assert frozen.returncode == 0, said
    assert _snapshot(home, real) == state, "a frozen install after the steps changed bytes"
    again = world.apm("uninstall", "-g", "scripts", expect=1)
    # A no-op: the same refusal inside the package, "not installed" once it is gone.
    expected = "No APM writes were made." if package else "scripts is not installed"
    assert expected in again.stdout + again.stderr, again.stdout + again.stderr
    assert _snapshot(home, real) == state


def _hooks_bundle(world: ReplayWorld, tmp_path: Path, name: str, hooks: dict) -> Path:
    """A packed claude-plugin bundle with no script: only the hook *hooks* (#7372)."""
    source = world.sources / name
    dist = tmp_path / "dist" / name
    write(source / ".apm/skills/s/SKILL.md", "---\nname: s\ndescription: marker\n---\nHi.\n")
    write(source / ".apm/hooks/start.json", json.dumps({"hooks": hooks}))
    write(
        source / "apm.yml",
        f"name: {name}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    world.apm("install", "--no-policy", cwd=source)
    world.apm("pack", "--format", "claude-plugin", "-o", str(dist), cwd=source)
    (bundle,) = sorted(dist.iterdir())
    return bundle


def _claude_root(tmp_path: Path, apm_binary_path: Path, *bundles: tuple[str, dict]):
    """CLAUDE_CONFIG_DIR is a link; *bundles* (name, hooks) install through it in order,
    then its target becomes a package (an apm.yml)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    real = tmp_path / "elsewhere/claude-real"
    real.mkdir(parents=True)
    root = home / "claude-link"
    root.symlink_to(real)
    world.env["CLAUDE_CONFIG_DIR"] = str(root)
    for name, hooks in bundles:
        world.apm(
            "install", "-g", "--target", "claude", str(_hooks_bundle(world, tmp_path, name, hooks))
        )
    write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    return world, home, root, real


_COMMON = {"type": "command", "command": "echo common"}


def test_a_handler_two_bundles_record_is_named_only_in_the_uninstalled_bundles_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7372: bundle 'alpha' merges one SessionStart entry [common, alpha-only] and 'zeta'
    one entry [common] into a package root's settings.json. Refusing `uninstall -g zeta`,
    the printed steps name zeta's own entry, never alpha's first handler; run as printed,
    alpha's entry stays byte for byte."""
    alpha_hooks = [_COMMON, {"type": "command", "command": "echo alpha-only"}]
    world, home, _root, real = _claude_root(
        tmp_path,
        apm_binary_path,
        ("alpha", {"SessionStart": [{"hooks": alpha_hooks}]}),
        ("zeta", {"SessionStart": [{"hooks": [_COMMON]}]}),
    )
    settings = real / "settings.json"
    entries = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    (alpha_entry,) = [entry for entry in entries if entry["hooks"] == alpha_hooks]
    zeta_at = next(i for i, entry in enumerate(entries, 1) if entry["hooks"] == [_COMMON])
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", "zeta", expect=1)

    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    found = _ROOT_PLACED.search(" ".join((refused.stdout + refused.stderr).split()))
    assert found, refused.stdout + refused.stderr
    edits = _REMOVE.findall(found.group(7))
    places = [(e, int(i), int(j or 0)) for _c, p in edits for e, i, j in _HANDLER.findall(p)]
    assert places == [("SessionStart", zeta_at, 1)], (places, refused.stdout)
    for config, named in edits:
        _drop_handlers(Path(config), named)
    if found.group(6):
        _drop_recorded(Path(found.group(6)), "zeta")
    left = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    assert left == [alpha_entry], left


@pytest.mark.parametrize("twist", ["fifo-hooks-json", "bom-settings"])
def test_a_package_roots_hook_configs_are_read_as_install_reads_them(
    tmp_path: Path, apm_binary_path: Path, twist: str
) -> None:
    """#7372: a Claude-only root in a package. A FIFO named hooks.json there (no Claude
    file) never blocks the refusal; a settings.json saved with a UTF-8 BOM still has APM's
    handler named for removal. Nothing is written either way."""
    world, home, _root, real = _claude_root(
        tmp_path,
        apm_binary_path,
        (_NAME, {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}),
    )
    settings = real / "settings.json"
    if twist == "fifo-hooks-json":
        os.mkfifo(real / "hooks.json")
    else:
        settings.write_bytes(b"\xef\xbb\xbf" + settings.read_bytes())
    kept = {
        p: p.read_bytes() for p in (settings, real / "apm-hooks.json", home / ".apm/apm.lock.yaml")
    }

    try:
        refused = subprocess.run(
            [str(apm_binary_path), "uninstall", "-g", _NAME],
            cwd=home,
            env=world.env,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("uninstall blocked on a FIFO in the package root")

    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, said
    assert {p: p.read_bytes() for p in kept} == kept, "a refused uninstall changed bytes"
    found = _ROOT_PLACED.search(said)
    assert found, said
    places = [h for c, p in _REMOVE.findall(found.group(7)) for h in _HANDLER.findall(p)]
    assert [Path(c) for c, _p in _REMOVE.findall(found.group(7))] == [settings], said
    assert places == [("SessionStart", "1", "1")], said


@pytest.mark.parametrize("shape", ["prompt-hook", "legacy-marker"])
def test_a_scriptless_bundle_in_a_package_root_is_refused_with_nothing_written(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """#7372: a bundle without scripts whose hook is a prompt hook (no command), or whose
    merged entry carries the legacy inline _apm_source marker with no apm-hooks.json
    record, is still refused in a package root: uninstall writes nothing there."""
    hook = (
        {"type": "prompt", "prompt": "Check the work."}
        if shape == "prompt-hook"
        else {"type": "command", "command": "echo hi"}
    )
    event = "Stop" if shape == "prompt-hook" else "SessionStart"
    world, home, _root, real = _claude_root(
        tmp_path, apm_binary_path, (_NAME, {event: [{"hooks": [hook]}]})
    )
    if shape == "legacy-marker":
        settings = real / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        for entry in data["hooks"][event]:
            entry["_apm_source"] = f"local-bundle::{_NAME}"
        settings.write_text(json.dumps(data), encoding="utf-8")
        (real / "apm-hooks.json").unlink()
    recorded = json.loads((real / "settings.json").read_text(encoding="utf-8"))
    assert hook in recorded["hooks"][event][0]["hooks"], recorded
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", _NAME, expect=None)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1 and _ROOT_PLACED.search(said), said
    assert _snapshot(home, real) == before, "uninstall wrote inside the package"


def test_a_claude_only_package_root_never_names_the_packages_own_hooks_json(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7372: on a Claude-only root in a package, the package ships its own hooks.json
    holding the very inline hook APM merged into settings.json. The refusal names APM's
    handler in settings.json only, never the package's hooks.json."""
    hook = {"type": "command", "command": "echo hi"}
    world, home, _root, real = _claude_root(
        tmp_path, apm_binary_path, (_NAME, {"SessionStart": [{"hooks": [hook]}]})
    )
    own = real / "hooks.json"
    merged = json.loads((real / "settings.json").read_text(encoding="utf-8"))["hooks"]
    own.write_text(json.dumps({"hooks": merged}), encoding="utf-8")  # the same entries
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", _NAME, expect=1)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    found = _ROOT_PLACED.search(said)
    assert found, said
    configs = [Path(config) for config, _places in _REMOVE.findall(found.group(7))]
    assert configs == [real / "settings.json"], said
    assert str(own) not in said, said


def test_identical_records_name_the_uninstalled_bundles_own_entry_beside_a_users(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7372: bundles A and B record identical entries; the user put a handler between
    them, so settings.json holds [same, user, same]. Refusing `uninstall -g b` names entry
    3 (B's, as the canonical owner assigns), never entry 1 (A's); run as printed, A's entry
    and the user's stay byte for byte."""
    same = {"SessionStart": [{"hooks": [_COMMON]}]}
    world, home, _root, real = _claude_root(tmp_path, apm_binary_path, ("a", same), ("b", same))
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    first, second = data["hooks"]["SessionStart"]
    user = {"hooks": [_USER_HANDLER]}
    data["hooks"]["SessionStart"] = [first, user, second]
    settings.write_text(json.dumps(data), encoding="utf-8")
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", "b", expect=1)

    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    found = _ROOT_PLACED.search(" ".join((refused.stdout + refused.stderr).split()))
    assert found, refused.stdout + refused.stderr
    edits = _REMOVE.findall(found.group(7))
    places = [(e, int(i), int(j or 0)) for _c, p in edits for e, i, j in _HANDLER.findall(p)]
    assert places == [("SessionStart", 3, 1)], (places, refused.stdout)
    for config, named in edits:
        _drop_handlers(Path(config), named)
    left = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    assert left == [first, user], left


def test_a_dependency_owned_entry_is_never_named_for_a_bundles_missing_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7372: zeta's merged entry is gone, and its recorded handler sits inside an entry a
    dependency's marker owns. Refusing `uninstall -g zeta` never names that entry."""
    world, home, _root, real = _claude_root(
        tmp_path, apm_binary_path, ("zeta", {"SessionStart": [{"hooks": [_COMMON]}]})
    )
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    (mine,) = data["hooks"]["SessionStart"]  # zeta's merged entry, as install shaped it
    dependency = {
        **mine,
        "_apm_source": "acme/dependency",
        "hooks": [*mine["hooks"], {"type": "command", "command": "echo dependency"}],
    }
    data["hooks"]["SessionStart"] = [dependency]
    settings.write_text(json.dumps(data), encoding="utf-8")
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", "zeta", expect=1)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    found = _ROOT_PLACED.search(said)
    assert found, said
    assert _REMOVE.findall(found.group(7)) == [], said


@pytest.mark.parametrize("record", ["duplicate", "alias"])
def test_a_users_identical_copy_of_a_bundles_entry_is_never_named(
    tmp_path: Path, apm_binary_path: Path, record: str
) -> None:
    """#7372: settings.json holds zeta's entry and the user's identical copy after it, and
    apm-hooks.json records zeta's entry twice (the same marker, or a keyed and an unkeyed
    spelling of it). Refusing `uninstall -g zeta` names only zeta's entry; run as printed,
    the user's copy stays byte for byte."""
    from apm_cli.integration.hook_ownership import parse_local_bundle_hook_source

    world, home, _root, real = _claude_root(
        tmp_path, apm_binary_path, ("zeta", {"SessionStart": [{"hooks": [_COMMON]}]})
    )
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    (mine,) = data["hooks"]["SessionStart"]
    data["hooks"]["SessionStart"] = [mine, json.loads(json.dumps(mine))]
    settings.write_text(json.dumps(data), encoding="utf-8")
    sidecar = real / "apm-hooks.json"
    recorded = json.loads(sidecar.read_text(encoding="utf-8"))
    (entry,) = recorded["SessionStart"]
    twin = dict(entry)
    if record == "alias":
        slug, key = parse_local_bundle_hook_source(entry["_apm_source"])
        twin["_apm_source"] = f"local-bundle::{slug}" + ("" if key else "::other-key")
    recorded["SessionStart"] = [entry, twin]
    sidecar.write_text(json.dumps(recorded), encoding="utf-8")
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", "zeta", expect=1)

    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    found = _ROOT_PLACED.search(" ".join((refused.stdout + refused.stderr).split()))
    assert found, refused.stdout + refused.stderr
    edits = _REMOVE.findall(found.group(7))
    places = [(e, int(i), int(j or 0)) for _c, p in edits for e, i, j in _HANDLER.findall(p)]
    assert places == [("SessionStart", 1, 1)], (places, refused.stdout)
    for config, named in edits:
        _drop_handlers(Path(config), named)
    left = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    assert left == [mine], left


def test_two_links_spelling_one_root_both_name_their_config_and_variable(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7372: CLAUDE_CONFIG_DIR and CODEX_HOME are two links to one folder, which becomes a
    package. Refusing the uninstall of a bundle installed for both names both variables."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, codex]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    real = tmp_path / "elsewhere/shared-real"
    real.mkdir(parents=True)
    claude, codex = home / "claude-link", home / "codex-link"
    claude.symlink_to(real)
    codex.symlink_to(real)
    world.env["CLAUDE_CONFIG_DIR"], world.env["CODEX_HOME"] = str(claude), str(codex)
    bundle = _hooks_bundle(world, tmp_path, _NAME, {"SessionStart": [{"hooks": [_COMMON]}]})
    world.apm("install", "-g", "--target", "claude,codex", str(bundle))
    write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", _NAME, expect=1)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    found = _ROOT_PLACED.search(said)
    assert found, said
    assert set(found.group(8).split(" and ")) == {"CLAUDE_CONFIG_DIR", "CODEX_HOME"}, said


def _default_claude_root_codex_links_to(tmp_path: Path, apm_binary_path: Path, script=False):
    """Claude on its default ~/.claude (CLAUDE_CONFIG_DIR unset), CODEX_HOME a link to it,
    one bundle installed for both: the shared apm-hooks.json keeps Codex's shape (no
    matcher) while Claude's settings.json entry has matcher "*"."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, codex]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    real = home / ".claude"
    real.mkdir()
    world.env.pop("CLAUDE_CONFIG_DIR", None)
    (home / "codex-link").symlink_to(real)
    world.env["CODEX_HOME"] = str(home / "codex-link")
    if script:
        bundle = _hooked_bundle(world, tmp_path)
    else:
        bundle = _hooks_bundle(world, tmp_path, _NAME, {"SessionStart": [{"hooks": [_COMMON]}]})
    world.apm("install", "-g", "--target", "claude,codex", str(bundle))
    return world, home, real


def _live_hooks_keep_their_records_and_scripts(real: Path, home: Path) -> None:
    """After the printed steps: every hook entry still live in the root runs only files
    that exist, and while any runs the bundle's hook, its apm-hooks.json record stays."""
    recorded = json.loads((real / "apm-hooks.json").read_text(encoding="utf-8"))
    ours = [r for r in recorded.get("SessionStart", []) if r["_apm_source"].endswith(_NAME)]
    for name in ("settings.json", "hooks.json"):
        hooks = json.loads((real / name).read_text(encoding="utf-8")).get("hooks", {})
        for entry in hooks.get("SessionStart", []):
            for command in (h["command"] for h in entry["hooks"]):
                words = [
                    str(home) + w[1:] if w.startswith("~/") else w.replace("$HOME", str(home))
                    for w in command.split()
                ]
                base = Path(words[1]) if words[:1] == ["cd"] else real
                for word in words[2:] if words[:1] == ["cd"] else words:
                    if word.startswith("./") and words[:1] == ["cd"]:
                        assert (base / word).is_file(), (name, command)
                    elif word.startswith((str(real), str(home))):
                        assert Path(word).is_file(), (name, word)
                if "start.sh" in command or command == _COMMON["command"]:
                    assert ours, (name, command, recorded)  # the bundle's hook keeps its record


_REWRITTEN = {
    "script-via-cd-into-a-user-link": "cd {home}/hk && ./{name}/scripts/start.sh",
    "script-via-a-wrapper": "{home}/bin/wrap.sh",
    "script-via-a-variable": "$DIR/{name}/scripts/start.sh",
    "script-via-sh-c": "sh -c ./hk/{name}/scripts/start.sh",
    "script-via-source": "source ./hk/{name}/scripts/start.sh",
}


@pytest.mark.parametrize("hook", ["inline", "script", "script-via-a-user-link", *_REWRITTEN])
def test_a_default_root_another_harness_links_to_is_judged_as_one_root(
    tmp_path: Path, apm_binary_path: Path, hook: str
) -> None:
    """#7372: Claude uses its default ~/.claude and CODEX_HOME is a link to it. Once that
    folder is a package, the refusal reads Claude's settings.json too: Codex's entry and
    the shared records are named, CODEX_HOME is the variable to point elsewhere, and
    Claude's entry, which no record proves (its matcher is spelled "*"), is kept and said
    to be unproven (fail closed) with the records and placed files it may use: run as
    printed, no live hook is left without its record or its script, however it spells
    the script (here also through ~ and a link the user made)."""
    script = hook != "inline"
    world, home, real = _default_claude_root_codex_links_to(tmp_path, apm_binary_path, script)
    settings = real / "settings.json"
    assert ("start.sh" if script else "echo common") in settings.read_text(encoding="utf-8")
    if hook.startswith("script-via-"):
        (home / "hk").symlink_to(real / "hooks")
        text = settings.read_text(encoding="utf-8")
        if hook == "script-via-a-user-link":
            spelled = text.replace("$HOME/.claude/hooks/", "~/hk/")
        else:  # only Claude's handler is rewritten; Codex's hooks.json still matches
            wrap = write(
                home / "bin/wrap.sh", f"#!/bin/sh\nexec {home}/hk/{_NAME}/scripts/start.sh\n"
            )
            wrap.chmod(0o755)
            data = json.loads(text)
            data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = _REWRITTEN[hook].format(
                home=home, name=_NAME
            )
            spelled = json.dumps(data)
        assert spelled != text, text
        settings.write_text(spelled, encoding="utf-8")
    write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    before = _snapshot(home, real)
    kept = settings.read_bytes()

    refused = world.apm("uninstall", "-g", _NAME, expect=1)

    said = refused.stdout + refused.stderr
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    unproven = [line for line in said.splitlines() if "cannot prove which local bundle" in line]
    # Claude's entry is unproven, or (a wrapper names no placed file) its record is missing
    # from settings.json, a config APM's receipt says it wrote.
    assert len(unproven) == 1, said
    assert f"{settings} SessionStart entry 1" in unproven[0] or (
        hook == "script-via-a-wrapper" and f"SessionStart record 1 in {settings}" in unproven[0]
    ), said
    found = _ROOT_PLACED.search(" ".join(said.split()))
    assert found, said
    edits = _REMOVE.findall(found.group(7))
    assert [Path(config) for config, _p in edits] == [real / "hooks.json"], said
    # The records the kept entry may belong to stay too: never named for removal.
    sidecar = real / "apm-hooks.json"
    assert not found.group(6) and f"the records in {sidecar} stay" in unproven[0], said
    assert found.group(8) == "CODEX_HOME", said
    if script:  # every file the bundle placed here stays, listed with the kept entry
        assert not found.group(3) and "start.sh" in unproven[0], said
    records = sidecar.read_bytes()
    if found.group(3):
        for path in found.group(3).split(", "):
            Path(path).unlink()
    for config, named in edits:
        _drop_handlers(Path(config), named)
    ran = "start.sh" if script else _COMMON["command"]
    assert ran not in (real / "hooks.json").read_text(encoding="utf-8")
    # Run as printed, every live hook entry still has its ownership record and its script.
    assert settings.read_bytes() == kept and sidecar.read_bytes() == records
    _live_hooks_keep_their_records_and_scripts(real, home)
    if script:  # however the live hook reaches it, the placed script is still there
        assert (real / "hooks" / _NAME / "scripts" / "start.sh").is_file()


@pytest.mark.parametrize("bundle_entry", ["gone", "beside", "mixed"])
def test_a_users_star_matcher_entry_is_never_named_for_an_unmatched_record(
    tmp_path: Path, apm_binary_path: Path, bundle_entry: str
) -> None:
    """#7372, fail closed: the shared root's record has no matcher. The user's own entry
    in settings.json has matcher "*" and the same handlers, alone (the bundle's entry gone)
    or beside the bundle's, or the user merged a handler of theirs into the "*" entry. No
    record proves it, so it is never named, one line says its owner cannot be proven, the
    records it may belong to stay, and run as printed, settings.json and apm-hooks.json
    stay byte for byte: no live handler loses its record."""
    world, home, real = _default_claude_root_codex_links_to(tmp_path, apm_binary_path)
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    entries = data["hooks"]["SessionStart"]
    assert entries == [{"matcher": "*", "hooks": [_COMMON]}], entries
    users = {"matcher": "*", "hooks": [dict(_COMMON)]}
    if bundle_entry == "mixed":
        users["hooks"].append(_USER_HANDLER)
    data["hooks"]["SessionStart"] = [*entries, users] if bundle_entry == "beside" else [users]
    settings.write_text(json.dumps(data), encoding="utf-8")
    write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    before = _snapshot(home, real)
    kept = settings.read_bytes()

    refused = world.apm("uninstall", "-g", _NAME, expect=1)

    said = refused.stdout + refused.stderr
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    unproven = [line for line in said.splitlines() if "cannot prove which local bundle" in line]
    assert len(unproven) == 1 and f"{settings} SessionStart entry 1" in unproven[0], said
    if bundle_entry == "beside":
        assert f"{settings} SessionStart entry 2" in unproven[0], said
    found = _ROOT_PLACED.search(" ".join(said.split()))
    assert found, said
    edits = _REMOVE.findall(found.group(7))
    assert settings not in [Path(config) for config, _p in edits], said
    assert not found.group(6), said  # the records the kept entries may belong to stay
    sidecar = real / "apm-hooks.json"
    records = sidecar.read_bytes()
    for config, named in edits:
        _drop_handlers(Path(config), named)
    assert settings.read_bytes() == kept and sidecar.read_bytes() == records


def test_a_record_no_entry_is_keeps_every_file_the_bundle_placed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7372, fail closed: CLAUDE_CONFIG_DIR is a link whose folder became a package; the
    user rewrote the bundle's hook to reach its script through a folder of their own
    (`cd ~/hk && ./nb-hooked/scripts/start.sh`). No entry is the bundle's record any
    more, so the root is unproven: one line says so, no file or record is named for
    removal, and run as printed, the live hook's script is still there."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    real = tmp_path / "elsewhere/claude-real"
    real.mkdir(parents=True)
    (home / "claude-link").symlink_to(real)
    world.env["CLAUDE_CONFIG_DIR"] = str(home / "claude-link")
    world.apm("install", "-g", "--target", "claude", str(_hooked_bundle(world, tmp_path)))
    script = real / "hooks" / _NAME / "scripts" / "start.sh"
    assert script.is_file(), sorted(p.as_posix() for p in real.rglob("*"))
    (home / "hk").symlink_to(real / "hooks")
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    (entry,) = data["hooks"]["SessionStart"]
    entry["hooks"][0]["command"] = f"cd ~/hk && ./{_NAME}/scripts/start.sh"
    settings.write_text(json.dumps(data), encoding="utf-8")
    write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    before = _snapshot(home, real)
    kept = {path: path.read_bytes() for path in (settings, script, real / "apm-hooks.json")}

    refused = world.apm("uninstall", "-g", _NAME, expect=1)

    said = refused.stdout + refused.stderr
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    unproven = [line for line in said.splitlines() if "cannot prove which local bundle" in line]
    assert len(unproven) == 1 and "SessionStart record 1" in unproven[0], said
    assert str(script) in unproven[0], said
    found = _ROOT_PLACED.search(" ".join(said.split()))
    assert found and not found.group(3) and not found.group(6), said
    for config, named in _REMOVE.findall(found.group(7)):
        _drop_handlers(Path(config), named)
    assert {path: path.read_bytes() for path in kept} == kept


_USERS_OWN_RUNNER = [
    "bash -e -c 'cd ~/hk && ./{name}/scripts/start.sh'",
    "bash -o pipefail -c 'cd ~/hk && ./{name}/scripts/start.sh'",
    "bash --norc -c 'cd ~/hk && ./{name}/scripts/start.sh'",
    "/usr/bin/env bash -e -c 'cd ~/hk && ./{name}/scripts/start.sh'",
    "env -C {home}/hk ./{name}/scripts/start.sh",
    "env --chdir={home}/hk ./{name}/scripts/start.sh",
    "bash -x -c 'cd ~/hk && ./{name}/scripts/start.sh'",
    "env bash -e -c 'cd ~/hk && ./{name}/scripts/start.sh'",
    "find {home}/hk/{name}/scripts -name start.sh -execdir ./start.sh +",
    "run-parts {home}/.claude/hooks/{name}/scripts",
    "run-parts hooks",
]


@pytest.mark.parametrize("command", _USERS_OWN_RUNNER)
def test_a_users_own_hook_file_running_a_placed_script_keeps_it(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """#7372, fail closed: the bundle went to Claude only, on its default ~/.claude that
    CODEX_HOME links to, so APM never wrote Codex's hooks.json there; the user's own
    hooks.json runs the bundle's placed script in a way no fixed path is read from. That
    entry is unproven: the refusal keeps every file the bundle placed and says so, and run
    as printed, the user's hook still finds its script."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, codex]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    real = home / ".claude"
    real.mkdir()
    world.env.pop("CLAUDE_CONFIG_DIR", None)
    (home / "codex-link").symlink_to(real)
    world.env["CODEX_HOME"] = str(home / "codex-link")
    world.apm("install", "-g", "--target", "claude", str(_hooked_bundle(world, tmp_path)))
    script = real / "hooks" / _NAME / "scripts" / "start.sh"
    assert script.is_file() and not (real / "hooks.json").exists()
    (home / "hk").symlink_to(real / "hooks")
    users = {"type": "command", "command": command.format(home=home, name=_NAME)}
    write(real / "hooks.json", json.dumps({"hooks": {"SessionStart": [{"hooks": [users]}]}}))
    write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    before = _snapshot(home, real)
    kept = (real / "hooks.json").read_bytes()

    refused = world.apm("uninstall", "-g", _NAME, expect=1)

    said = refused.stdout + refused.stderr
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    unproven = [line for line in said.splitlines() if "cannot prove which local bundle" in line]
    assert len(unproven) == 1, said
    assert f"{real / 'hooks.json'} SessionStart entry 1" in unproven[0], said
    assert str(script) in unproven[0], said
    found = _ROOT_PLACED.search(" ".join(said.split()))
    assert found and not found.group(3) and not found.group(6), said
    for config, named in _REMOVE.findall(found.group(7)):
        _drop_handlers(Path(config), named)
    assert script.is_file() and (real / "hooks.json").read_bytes() == kept


@pytest.mark.parametrize("beside", ["a-users-handler", "the-packages-own-handler"])
def test_a_handler_beside_a_bundles_record_proves_no_owner(
    tmp_path: Path, apm_binary_path: Path, beside: str
) -> None:
    """#7372, fail closed: an entry holding the bundle's recorded handler beside another
    proves no owner. A user's handler added to APM's entry and a package's own entry that
    holds the same handler (the bundle's own entry gone) are the same bytes, so neither is
    named: one line lists the entry, every placed file stays, and run as printed, the
    config is byte-equal."""
    world, home, _root, real = _claude_root(
        tmp_path, apm_binary_path, (_NAME, {"SessionStart": [{"hooks": [_COMMON]}]})
    )
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    (entry,) = data["hooks"]["SessionStart"]
    other = (
        _USER_HANDLER
        if beside == "a-users-handler"
        else {"type": "command", "command": "echo package-own"}
    )
    data["hooks"]["SessionStart"] = [{**entry, "hooks": [*entry["hooks"], other]}]
    settings.write_text(json.dumps(data), encoding="utf-8")
    before = _snapshot(home, real)
    kept = settings.read_bytes()

    refused = world.apm("uninstall", "-g", _NAME, expect=1)

    said = refused.stdout + refused.stderr
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    unproven = [line for line in said.splitlines() if "cannot prove which local bundle" in line]
    assert len(unproven) == 1 and f"{settings} SessionStart entry 1" in unproven[0], said
    found = _ROOT_PLACED.search(" ".join(said.split()))
    assert found and not found.group(3) and not found.group(6), said
    assert not _REMOVE.findall(found.group(7)), said
    assert settings.read_bytes() == kept


@pytest.mark.parametrize(
    "keeper",
    [
        "a-hook-file-of-its-own",
        "another-owners-entry",
        "a-native-copilot-bash-hook",
        "a-kept-handler-with-a-cwd",
    ],
)
def test_a_kept_hook_that_runs_a_placed_script_keeps_it(
    tmp_path: Path, apm_binary_path: Path, keeper: str
) -> None:
    """#7372: a hook the printed steps keep, in a hook file of its own under hooks/ (as
    Copilot reads hooks/user.json) or in an entry another owner holds, that runs the
    bundle's placed script keeps it: one line says so, nothing is named for deletion,
    and run as printed, the script that hook runs is still there."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    real = tmp_path / "elsewhere/claude-real"
    real.mkdir(parents=True)
    (home / "claude-link").symlink_to(real)
    world.env["CLAUDE_CONFIG_DIR"] = str(home / "claude-link")
    world.apm("install", "-g", "--target", "claude", str(_hooked_bundle(world, tmp_path)))
    script = real / "hooks" / _NAME / "scripts" / "start.sh"
    assert script.is_file()
    runner = {"type": "command", "command": str(script)}
    if keeper == "a-hook-file-of-its-own":
        write(real / "hooks/user.json", json.dumps({"hooks": {"Stop": [{"hooks": [runner]}]}}))
    elif keeper == "a-native-copilot-bash-hook":
        native = {"type": "command", "bash": str(script)}
        write(
            real / "hooks/user.json", json.dumps({"version": 1, "hooks": {"sessionEnd": [native]}})
        )
    elif keeper == "a-kept-handler-with-a-cwd":
        settings = real / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        here = {"type": "command", "command": "./start.sh", "cwd": f"hooks/{_NAME}/scripts"}
        data["hooks"]["Stop"] = [{"hooks": [here], "_apm_source": "acme/tools"}]
        settings.write_text(json.dumps(data), encoding="utf-8")
    else:
        settings = real / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["hooks"]["Stop"] = [{"hooks": [runner], "_apm_source": "acme/tools"}]
        settings.write_text(json.dumps(data), encoding="utf-8")
    write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", _NAME, expect=1)

    said = refused.stdout + refused.stderr
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    unproven = [line for line in said.splitlines() if "cannot prove which local bundle" in line]
    assert len(unproven) == 1 and str(script) in unproven[0], said
    found = _ROOT_PLACED.search(" ".join(said.split()))
    assert found and not found.group(3), said
    for config, named in _REMOVE.findall(found.group(7)):
        _drop_handlers(Path(config), named)
    assert script.is_file()  # the kept hook still finds the script it runs


def test_two_edited_entries_never_name_another_bundles_handler(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7372: alpha records [common] and zeta [common, zeta-only] under one event; the user
    added a handler to each merged entry. Refusing `uninstall -g alpha` never names zeta's
    handlers: an entry no record proves alone is kept and said to be unproven."""
    zeta_only = {"type": "command", "command": "echo zeta-only"}
    world, home, _root, real = _claude_root(
        tmp_path,
        apm_binary_path,
        ("alpha", {"SessionStart": [{"hooks": [_COMMON]}]}),
        ("zeta", {"SessionStart": [{"hooks": [_COMMON, zeta_only]}]}),
    )
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    alpha = next(e for e in data["hooks"]["SessionStart"] if e["hooks"] == [_COMMON])
    zeta = next(e for e in data["hooks"]["SessionStart"] if e["hooks"] == [_COMMON, zeta_only])
    edited = [
        {**zeta, "hooks": [*zeta["hooks"], _USER_HANDLER]},
        {**alpha, "hooks": [*alpha["hooks"], _USER_HANDLER]},
    ]
    data["hooks"]["SessionStart"] = edited
    settings.write_text(json.dumps(data), encoding="utf-8")
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", "alpha", expect=1)

    said = refused.stdout + refused.stderr
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    found = _ROOT_PLACED.search(" ".join(said.split()))
    assert found, said
    places = [h for _c, p in _REMOVE.findall(found.group(7)) for h in _HANDLER.findall(p)]
    assert ("SessionStart", "1", "1") not in places and ("SessionStart", "1", "2") not in places
    for config, named in _REMOVE.findall(found.group(7)):
        _drop_handlers(Path(config), named)
    left = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    assert left[0] == edited[0], "zeta's entry changed"


def test_an_entry_no_record_proves_alone_is_kept_and_named_unproven(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7372, fail closed: alpha and beta record the same entry; the user merged both into
    one entry beside a handler of their own. Neither record proves it alone, so refusing
    `uninstall -g alpha` names no handler of it, says once that its owner cannot be
    proven, and the entry stays byte for byte through the printed steps."""
    same = {"SessionStart": [{"hooks": [_COMMON]}]}
    world, home, _root, real = _claude_root(
        tmp_path, apm_binary_path, ("alpha", same), ("beta", same)
    )
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    first = data["hooks"]["SessionStart"][0]
    merged = {**first, "hooks": [*first["hooks"], _USER_HANDLER]}
    data["hooks"]["SessionStart"] = [merged]
    settings.write_text(json.dumps(data), encoding="utf-8")
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", "alpha", expect=1)

    said = refused.stdout + refused.stderr
    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    unproven = [line for line in said.splitlines() if "cannot prove which local bundle" in line]
    assert len(unproven) == 1 and "SessionStart entry 1" in unproven[0], said
    found = _ROOT_PLACED.search(" ".join(said.split()))
    assert found and _REMOVE.findall(found.group(7)) == [], said
    if found.group(6):
        _drop_recorded(Path(found.group(6)), "alpha")
    assert json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"] == [merged]


def test_a_hook_root_that_is_a_regular_file_never_stops_another_targets_cleanup(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7680: ``CODEX_HOME`` names a regular file, so ``<root>/hooks`` sits below a file.
    That root counts as absent, as ``Path.is_symlink()`` judged it, and ``uninstall -g``
    still removes the Claude bundle written through the dotfiles hooks link."""
    world, bundle, home, root, links = _world(tmp_path, apm_binary_path, "claude", "linkhooks")
    world.apm("install", "-g", "--target", "claude", str(bundle))
    assert _bundle_traces(home, root), "the install wrote nothing to remove"
    world.env["CODEX_HOME"] = str(write(tmp_path / "codex-home-file", "mine\n"))
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [codex, claude]\n")

    removed = world.apm("uninstall", "-g", _NAME)

    said = " ".join((removed.stdout + removed.stderr).split())
    assert _bundle_traces(home, root) == [], said
    assert f"Removed hooks from local bundle '{_NAME}'" in said
    assert "Not a directory" not in said
    assert (tmp_path / "codex-home-file").read_text(encoding="utf-8") == "mine\n"
    assert [os.readlink(link) for link in links] == [str(home / "dotfiles/claude-hooks")]


@pytest.mark.windows_compat
@pytest.mark.skipif(os.name != "nt", reason="NTFS junctions (mklink /J) are Windows-only")
@pytest.mark.parametrize("junction", [True, False], ids=["junction", "plain-folder"])
def test_uninstall_g_refuses_a_claude_root_junction_into_a_package(
    tmp_path: Path, apm_binary_path: Path, junction: bool
) -> None:
    """#7680 record: ``CLAUDE_CONFIG_DIR`` was a regular folder at install, then moved into
    a package and replaced by a real ``mklink /J`` junction to it. ``uninstall -g`` exits 1
    and no byte changes; the plain folder (no junction, no package) uninstalls."""
    world, bundle, home, root, _links = _world(tmp_path, apm_binary_path, "claude", "plain")
    world.apm("install", "-g", "--target", "claude", str(bundle))
    real = root
    if junction:
        real = tmp_path / "elsewhere" / "pkg-claude"
        root.rename(real)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root), str(real)], check=True)
        write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
        assert not root.is_symlink() and os.path.samefile(root, real)
    before = _snapshot(home, real)

    result = world.apm("uninstall", "-g", _NAME, expect=1 if junction else 0)

    said = " ".join((result.stdout + result.stderr).split())
    if junction:
        assert _snapshot(home, real) == before, said
        assert "placed files inside the package at" in said, said
        assert "No APM writes were made." in said, said
        assert os.path.samefile(root, real), "the junction was replaced"
    else:
        assert _bundle_traces(home, root) == [], said
        assert f"Removed hooks from local bundle '{_NAME}'" in said
