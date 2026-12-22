"""A deny retires what an already-deployed local bundle wired (I4).

PROMISE: P-INV-I4 -- a deny never grows what is deployed and the next mutating
command removes what is no longer allowed, and says so (P-INV-I7); install
--frozen and audit --ci agree after it (P-INV-I3). Source: tests/lifecycle/
oracles.py (I4), docs/src/content/docs/enterprise/control-executables.mdx.
CELL: OP=deny,install SRC=local-bundle(argv path) PRIM=hook,mcp SCOPE=project
GATE=approved->denied NOPOLICY=off.

A packed bundle is installed by its path, its parked executables approved with
the key the install printed, and installed again: its hook and MCP server are
wired. ``apm deny`` names the bundle as the user installed it (its path) or as
the install named it (its content-bound key). The next install retires the hook
and the MCP server, a sibling package keeps its bytes, frozen and audit agree,
and every command the output prints runs as printed.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import zipfile
from pathlib import Path, PurePosixPath

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.services import ORG

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I4", "P-INV-I3", "P-INV-I7"),
]

_MCP = ".mcp.json"
_SERVER = "p-exec-mcp"
_APPROVE = re.compile(r"^\s*(apm approve '[^']+')$", re.M)
_PRINTED = re.compile(r"'(apm [^']+)'")
_SKIPPED_PARTS = {"apm_modules", ".git", "cache", "logs"}


def _output(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _run(world: World, *argv: str):
    result = driver.run(world, argv)
    assert _output(result).isascii(), _output(result)
    return result


def _files(root: Path, prefix: str) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and path.relative_to(root).as_posix().startswith(prefix)
        and not _SKIPPED_PARTS & set(path.relative_to(root).parts)
    }


def _lock_strings(world: World) -> list[str]:
    """Every string the project lock records, keys and values alike."""
    lock = world.project / "apm.lock.yaml"
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                walk(key)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, str):
            found.append(node)

    walk(yaml.safe_load(lock.read_text(encoding="utf-8")) if lock.is_file() else None)
    return found


def _recorded_hooks(world: World) -> set[str]:
    """The bundle's hook files as the lock records them (never a hard-coded target path)."""
    return {
        text
        for text in _lock_strings(world)
        if "p-exec" in text and "hook" in text and text.endswith(".json") and "/" in text
    }


def _wired(world: World, hooks: set[str]) -> tuple[bool, bool]:
    mcp = world.project / _MCP
    server = mcp.is_file() and _SERVER in mcp.read_text(encoding="utf-8")
    return any((world.project / hook).is_file() for hook in hooks), server


def _deployed_bundle(
    world: World, spec: str | None = None, sibling: str | None = None
) -> tuple[str, str, set[str]]:
    """Install the bundle by path, approve it as printed, install it again.

    Returns the bundle path as installed, the approval key the install printed and
    the hook files the lock records for it.
    """
    use_policy(world, "exec-gate-on")
    installed = _run(world, "install", sibling or world.packages["p-skill:git"].spec)
    assert installed.returncode == 0, _output(installed)
    bundle = spec or world.packages["p-exec:bundle"].spec
    parked = _run(world, "install", bundle)
    assert parked.returncode == 0, _output(parked)
    hint = _APPROVE.search(_output(parked))
    assert hint is not None, _output(parked)
    approved = _run(world, *shlex.split(hint.group(1))[1:])
    assert approved.returncode == 0, _output(approved)
    deployed = _run(world, "install", bundle)
    assert deployed.returncode == 0, _output(deployed)
    hooks = _recorded_hooks(world)
    assert hooks, _lock_strings(world)
    assert _wired(world, hooks) == (True, True), _output(deployed)
    return bundle, shlex.split(hint.group(1))[2], hooks


_RECORD = Path("apm_modules") / ".local-bundle-pending.json"


def _repack(bundle: str) -> None:
    """Repack the archive with one packed file's recorded digest changed: a new content key."""
    with zipfile.ZipFile(bundle) as archive:
        members = [(info, archive.read(info)) for info in archive.infolist()]
    with zipfile.ZipFile(bundle, "w") as archive:
        for info, data in members:
            if PurePosixPath(info.filename).name == "apm.lock.yaml":
                lock = yaml.safe_load(data)
                files = lock["pack"]["bundle_files"]
                first = sorted(files)[0]
                files[first] = "sha256:" + "0" * 64
                data = yaml.safe_dump(lock).encode("utf-8")
            archive.writestr(info, data)


def _change_bundle_at(world: World, bundle: str, how: str) -> None:
    """Repack or remove the bundle at its installed path; a legacy case first drops the
    install path from the bundle record, as APM 1.0.0 wrote it."""
    if how.startswith("legacy-"):
        record = world.project / _RECORD
        data = json.loads(record.read_text(encoding="utf-8"))
        for entry in data["bundles"].values():
            entry.pop("source", None)
        record.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if how.endswith("-removed"):
        Path(bundle).unlink()
    elif how.endswith("-repacked"):
        _repack(bundle)


@pytest.mark.parametrize(
    "named_by", ["path", "key", "path-repacked", "path-removed", "legacy-repacked"]
)
def test_a_deny_retires_an_already_deployed_local_bundle(
    lifecycle_world: World, named_by: str
) -> None:
    """Red on main e59e5e08 for the path: ``apm deny <bundle path>`` exits 1 with
    "not found in installed packages", so the hook and MCP server stay wired. The
    printed content key is the control: it denies on main too. The path still names
    the deployed bundle after the bytes there were repacked or removed."""
    world = lifecycle_world
    bundle, key, hooks = _deployed_bundle(world)
    sibling = _files(world.project, ".agents/skills/p-skill")
    assert sibling, "the sibling skill must deploy"
    _change_bundle_at(world, bundle, named_by)
    before = _files(world.project, "")

    denied = _run(world, "deny", key if named_by == "key" else bundle)
    assert denied.returncode == 0, _output(denied)
    # The deny names the exact bundle content it pins, and the step that retires it.
    assert f"Denied {key}" in _output(denied), _output(denied)
    assert "Run 'apm install' to remove executables already deployed" in _output(denied)
    retired = _run(world, "install")

    assert retired.returncode == 0, _output(retired)
    assert _wired(world, hooks) == (False, False), _output(retired)
    assert _files(world.project, ".agents/skills/p-skill") == sibling, _output(retired)
    # I5: the deny and the retiring install move only the bundle's wiring and records.
    after = _files(world.project, "")
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    assert hooks | {_MCP} <= changed, sorted(changed)
    # APM's own records of that wiring: the lock, the deny in apm.yml, the hook
    # ownership sidecar beside the hooks folder and the generated-file marking.
    sidecars = {(PurePosixPath(hook).parent.parent / "apm-hooks.json").as_posix() for hook in hooks}
    records = {"apm.lock.yaml", "apm.yml", ".gitattributes"} | sidecars
    assert changed <= hooks | {_MCP} | records, sorted(changed)
    # I1: the lock no longer records the retired hook files or MCP server as deployed.
    recorded = set(_lock_strings(world))
    assert not hooks & recorded, sorted(hooks & recorded)
    assert _SERVER not in recorded, "the lock still records the retired MCP server"
    # Every command the deny and the install print runs as printed and keeps the deny.
    for line in dict.fromkeys(_PRINTED.findall(_output(denied) + _output(retired))):
        if line.startswith(("apm approve", "apm trust")) or "<" in line:
            continue  # lifting the deny is the user's choice; a <template> is not a step
        ran = _run(world, *shlex.split(line)[1:])
        assert ran.returncode == 0, (line, _output(ran))
        assert _wired(world, hooks) == (False, False), (line, _output(ran))
    if named_by in ("path", "key"):
        # Installing the same bundle again by its path keeps it denied, and says so.
        again = _run(world, "install", bundle)
        assert again.returncode == 0, _output(again)
        assert f"is denied for this exact bundle ({key})" in _output(again), _output(again)
        assert _wired(world, hooks) == (False, False), _output(again)
    frozen = _run(world, "install", "--frozen")
    audit = _run(world, "audit", "--ci")
    assert (frozen.returncode, audit.returncode) == (0, 0), _output(frozen) + _output(audit)
    assert _wired(world, hooks) == (False, False), _output(frozen)


def test_a_deny_of_a_path_no_install_recorded_is_refused_and_writes_nothing(
    lifecycle_world: World,
) -> None:
    """The same bundle bytes at another path were never installed from there: the deny
    matches no recorded bundle, exits 1 and changes nothing (#4189); the deployed
    bundle stays wired."""
    world = lifecycle_world
    bundle, _key, hooks = _deployed_bundle(world)
    elsewhere = world.root / "elsewhere" / Path(bundle).name
    elsewhere.parent.mkdir(parents=True)
    shutil.copyfile(bundle, elsewhere)
    before = _files(world.project, "")

    denied = _run(world, "deny", str(elsewhere))

    assert denied.returncode == 1, _output(denied)
    assert "not found in installed packages" in _output(denied), _output(denied)
    assert _files(world.project, "") == before, _output(denied)
    assert _wired(world, hooks) == (True, True), _output(denied)


def test_a_deny_of_a_removed_bundle_an_earlier_install_recorded_names_the_key_to_deny(
    lifecycle_world: World,
) -> None:
    """A record APM 1.0.0 wrote keeps no install path. Once the bundle there is removed,
    the deny by path names the recorded keys with the command to run, writes nothing,
    and that command, run as printed, then the printed install, retire the hook."""
    world = lifecycle_world
    bundle, key, hooks = _deployed_bundle(world)
    _change_bundle_at(world, bundle, "legacy-removed")
    before = _files(world.project, "")

    denied = _run(world, "deny", bundle)

    assert denied.returncode == 1, _output(denied)
    assert _files(world.project, "") == before, _output(denied)
    assert _wired(world, hooks) == (True, True), _output(denied)
    hint = re.search(r"Run: (apm deny \S+)", " ".join(_output(denied).split()))
    assert hint is not None and key in hint.group(1), _output(denied)
    named = _run(world, *shlex.split(hint.group(1))[1:])
    assert named.returncode == 0, _output(named)
    assert f"Denied {key}" in _output(named), _output(named)
    assert "Run 'apm install' to remove executables already deployed" in _output(named)
    retired = _run(world, "install")
    assert retired.returncode == 0, _output(retired)
    assert _wired(world, hooks) == (False, False), _output(retired)


def _run_printed_denies(world: World, result) -> list[str]:
    """Run every ``apm deny ...`` command *result* prints after "Run:", as printed."""
    text = " ".join(_output(result).split())
    printed = re.findall(r"(apm deny \S+)", text.partition("Run: ")[2])
    assert printed, text
    for command in printed:
        ran = _run(world, *shlex.split(command)[1:])
        assert ran.returncode == 0, (command, _output(ran))
    return printed


@pytest.mark.parametrize("change", ["repointed", "removed"])
def test_a_deny_by_a_changed_link_names_the_key_of_the_bundle_installed_through_it(
    lifecycle_world: World, change: str
) -> None:
    """A bundle installed through a link (``dist/current.zip``) whose link was then
    repointed or removed: the deny by that link matches no record, writes nothing and
    names the installed bundle's key; that command, then the install, retire the hook."""
    world = lifecycle_world
    link = world.project / "dist" / "current.zip"
    link.parent.mkdir(parents=True)
    link.symlink_to(world.packages["p-exec:bundle"].spec)
    _bundle, key, hooks = _deployed_bundle(world, str(link))
    link.unlink()
    if change == "repointed":
        other = world.root / "elsewhere" / "other.zip"
        other.parent.mkdir(parents=True)
        shutil.copyfile(world.packages["p-exec:bundle"].spec, other)
        _repack(str(other))
        link.symlink_to(other)
    before = _files(world.project, "")

    denied = _run(world, "deny", str(link))

    assert denied.returncode == 1, _output(denied)
    assert _files(world.project, "") == before, _output(denied)
    assert _wired(world, hooks) == (True, True), _output(denied)
    assert key in " ".join(_output(denied).split()), _output(denied)
    _run_printed_denies(world, denied)
    retired = _run(world, "install")
    assert retired.returncode == 0, _output(retired)
    assert _wired(world, hooks) == (False, False), _output(retired)


def test_a_removed_bare_relative_archive_an_earlier_install_recorded_names_its_key(
    lifecycle_world: World,
) -> None:
    """``dist/x.zip`` (no ``./``), installed by an earlier APM and then removed: the deny
    names the recorded key with the command to run, as ``./dist/x.zip`` does."""
    world = lifecycle_world
    archive = world.project / "dist" / "x.zip"
    archive.parent.mkdir(parents=True)
    shutil.copyfile(world.packages["p-exec:bundle"].spec, archive)
    _bundle, key, hooks = _deployed_bundle(world, "dist/x.zip")
    _change_bundle_at(world, str(archive), "legacy-removed")

    denied = _run(world, "deny", "dist/x.zip")

    assert denied.returncode == 1, _output(denied)
    hint = re.search(r"Run: (apm deny \S+)", " ".join(_output(denied).split()))
    assert hint is not None and key in hint.group(1), _output(denied)
    assert _run(world, *shlex.split(hint.group(1))[1:]).returncode == 0
    retired = _run(world, "install")
    assert retired.returncode == 0, _output(retired)
    assert _wired(world, hooks) == (False, False), _output(retired)


def test_a_deny_naming_both_an_installed_package_and_a_bundle_path_is_refused(
    lifecycle_world: World,
) -> None:
    """A bundle installed from a folder spelled like an installed package's name: the
    deny of that name is refused with both meanings named, writes nothing, and each
    printed command, then the install, deny both and retire the bundle's hook."""
    world = lifecycle_world
    name = world.packages["p-skill:git"].spec.split("#", 1)[0]
    _bundle_folder_at(world, name)
    _bundle, key, hooks = _deployed_bundle(world, f"./{name}")
    before = _files(world.project, "")

    denied = _run(world, "deny", name)

    assert denied.returncode == 1, _output(denied)
    assert _files(world.project, "") == before, _output(denied)
    assert _wired(world, hooks) == (True, True), _output(denied)
    printed = _run_printed_denies(world, denied)
    assert any(key in command for command in printed), printed
    assert any(name in command and key not in command for command in printed), printed
    retired = _run(world, "install")
    assert retired.returncode == 0, _output(retired)
    assert _wired(world, hooks) == (False, False), _output(retired)


def _bundle_folder_at(world: World, relative: str) -> None:
    """The packed bundle, unpacked to the folder *relative* below the project."""
    with zipfile.ZipFile(world.packages["p-exec:bundle"].spec) as archive:
        archive.extractall(world.root / "extracted")
    (root,) = [p.parent for p in (world.root / "extracted").rglob("plugin.json")][:1]
    shutil.copytree(root, world.project / relative)


def _denied(world: World) -> list[str]:
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8")) or {}
    return list((data.get("executables") or {}).get("deny") or [])


@pytest.mark.parametrize("case", ["both-meanings", "no-match"])
def test_a_user_store_deny_prints_commands_that_keep_to_the_user_store(
    lifecycle_world: World, case: str
) -> None:
    """``apm deny --user`` refused (a name with two meanings, or one matching nothing)
    prints commands that carry ``--user``; run verbatim they deny in the user store,
    apm.yml keeps its bytes, and the next install retires the bundle's hook."""
    world = lifecycle_world
    name = world.packages["p-skill:git"].spec.split("#", 1)[0]
    if case == "both-meanings":
        _bundle_folder_at(world, name)
        _bundle, key, hooks = _deployed_bundle(world, f"./{name}")
        argument = name
    else:
        _bundle, key, hooks = _deployed_bundle(world)
        argument = "./dist/never-installed.zip"
    manifest = (world.project / "apm.yml").read_bytes()
    before = _files(world.project, "")

    denied = _run(world, "deny", "--user", argument)

    assert denied.returncode == 1, _output(denied)
    assert _files(world.project, "") == before, _output(denied)
    printed = _run_printed_denies(world, denied)
    assert all(shlex.split(command)[2] == "--user" for command in printed), printed
    assert any(key in command for command in printed), printed
    assert (world.project / "apm.yml").read_bytes() == manifest, printed
    retired = _run(world, "install")
    assert retired.returncode == 0, _output(retired)
    assert _wired(world, hooks) == (False, False), _output(retired)


def test_a_deny_naming_a_subdirectory_package_and_a_bundle_path_names_that_package(
    lifecycle_world: World,
) -> None:
    """A package installed from a repository subdirectory and a bundle installed from the
    folder spelled the same: the refusal's package command, run verbatim, denies that
    subdirectory package (never the repository root), and the bundle's command retires
    the bundle's hook."""
    world = lifecycle_world
    subdirectory = f"{ORG}/p-skill/skills/p-sub"
    skill = "---\nname: p-sub\ndescription: lifecycle subdirectory skill.\n---\n\nSub.\n"
    world.services.publish_revision(
        f"{ORG}/p-skill", {"skills/p-sub/SKILL.md": skill}, tag="v9.0.0"
    )
    _bundle_folder_at(world, subdirectory)
    _bundle, key, hooks = _deployed_bundle(world, f"./{subdirectory}", f"{subdirectory}#v9.0.0")
    before = _files(world.project, "")

    denied = _run(world, "deny", subdirectory)

    assert denied.returncode == 1, _output(denied)
    assert _files(world.project, "") == before, _output(denied)
    printed = _run_printed_denies(world, denied)
    assert any(key in command for command in printed), printed
    assert subdirectory in _denied(world), (_denied(world), printed)
    assert f"{ORG}/p-skill" not in _denied(world), (_denied(world), printed)
    retired = _run(world, "install")
    assert retired.returncode == 0, _output(retired)
    assert _wired(world, hooks) == (False, False), _output(retired)
