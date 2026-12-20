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
    script_dir: str = "scripts",
    script_name: str = "start.sh",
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
                '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}'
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
    write(
        source / ".apm/hooks/start.json",
        (
            '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", '
            f'"command": "${{CLAUDE_PLUGIN_ROOT}}/{script_dir}/{script_name}"}}]}}]}}}}'
        ),
    )
    write(source / script_dir / script_name, "#!/bin/sh\necho hi\n").chmod(0o755)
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
    if layout == "symroot":
        real = outside / f"{target}-real"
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


def _world(tmp_path: Path, apm_binary_path: Path, target: str, layout: str):
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    bundle = _hooked_bundle(world, tmp_path, script=layout not in ("hooks-only", "symroot-inline"))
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
    r"placed files inside the package at (\S+) through the link (\S+): (.+?)\. Delete those "
    r"files(?:, then the folders they leave empty: (.+?))?\.((?: Remove the hook entries whose "
    r"command is '[^']+' from \S+\.)*) Point (\w+) at a regular folder outside the package\. "
    r"No APM writes were made\."
)
_REMOVE = re.compile(r"Remove the hook entries whose command is '([^']+)' from (\S+)\.")


def _drop_entries(config: Path, command: str) -> None:
    """The printed manual step: take out the hook entries whose command it names."""
    data = json.loads(config.read_text(encoding="utf-8"))
    hooks = {
        event: [entry for entry in entries if f'"command": "{command}"' not in json.dumps(entry)]
        for event, entries in data["hooks"].items()
    }
    data["hooks"] = {event: entries for event, entries in hooks.items() if entries}
    if not data["hooks"]:
        del data["hooks"]
    config.write_text(json.dumps(data), encoding="utf-8")


def _root_in_package(tmp_path: Path, apm_binary_path: Path, target: str, shape: str, own: bool):
    """A world whose configured root ends up a link into a package (an apm.yml).

    ``symroot``/``inline``: the root was such a link at install (a bundle with scripts, or
    one with an inline command only), its target becomes a package. ``moved``: the root was
    a regular folder at install, then moved into a package and replaced by a link to it.
    """
    layout = {"symroot": "symroot", "inline": "symroot-inline", "moved": "plain"}[shape]
    world, bundle, home, root, _links = _world(tmp_path, apm_binary_path, target, layout)
    real = Path(os.path.realpath(root))
    if own:
        write(real / "settings.json", '{"model": "package-own"}\n')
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
    ("target", "shape", "own"),
    [
        ("claude", "symroot", False),
        ("claude", "symroot", True),
        ("codex", "symroot", False),
        ("copilot", "symroot", False),
        ("claude", "inline", False),
        ("codex", "inline", False),
        ("claude", "moved", False),
        ("codex", "moved", False),
        ("copilot", "moved", False),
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
    ],
)
def test_a_relocated_root_link_into_a_package_is_refused_before_any_change(
    tmp_path: Path, apm_binary_path: Path, target: str, shape: str, own: bool
) -> None:
    """#7355: the configured root is a link the -g policy refuses because it reaches a
    package. Uninstall removes nothing there, whatever rows the bundle has, and names every
    APM write: files it created to delete, entries it merged into the package's own files
    to take out. Run as printed, those steps leave no APM content and every package byte."""
    world, home, root, real, pristine = _root_in_package(
        tmp_path, apm_binary_path, target, shape, own
    )
    before = _snapshot(home, real)

    refused = world.apm("uninstall", "-g", _NAME, expect=1)

    assert _snapshot(home, real) == before, "a refused uninstall changed bytes"
    output = " ".join((refused.stdout + refused.stderr).split())
    found = _ROOT_PLACED.search(output)
    assert found, output
    package, link, files, folders, removals, variable = found.groups()
    assert (Path(package), Path(link), variable) == (real / "apm.yml", root, _VARIABLE[target])
    assert "apm uninstall" not in output, "a command that cannot converge was promised"
    named = [Path(name) for name in files.split(", ")]
    # Never a package file to delete: only what APM created.
    assert all(path.relative_to(real).as_posix() not in pristine for path in named), named
    edits = _REMOVE.findall(removals)
    assert bool(edits) == own, removals
    # The steps, as printed.
    for path in named:
        path.unlink()
    for name in folders.split(", ") if folders else ():
        Path(name).rmdir()
    for command, config in edits:
        _drop_entries(Path(config), command)
    fresh = tmp_path / f"{target}-config"
    fresh.mkdir()
    world.env[variable] = str(fresh)

    left = tree_digest(real)
    assert set(left) == set(pristine) | {"apm.yml"}, sorted(set(left) ^ set(pristine))
    for name, data in pristine.items():
        if name == "settings.json" and own:
            assert json.loads(left[name]) == json.loads(data)  # the package's own file, edited
        else:
            assert left[name] == data, name
    assert not any(_NAME in name for name in left)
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


def test_a_copilot_script_behind_hooks_links_two_roots_share_stays_its_bundles(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7372 review: a longer Claude root and a shorter Copilot root whose hooks links
    point at one dotfiles folder. The Copilot script of bundle 'other' reads, by resolved
    folder, as Claude bundle 'scripts' too; uninstalling 'scripts' removes only its own."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    shared = home / "dotfiles/hooks"
    shared.mkdir(parents=True)
    claude_root = tmp_path / "elsewhere/a-much-longer-claude-config-root"
    copilot_root = tmp_path / "elsewhere/cp"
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
