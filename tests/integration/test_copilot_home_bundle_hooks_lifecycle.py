"""APMLifecycle: a user-scope bundle install honours an absolute COPILOT_HOME (#7229).

PROMISE: P-OWN-harness-user-root-resolution -- an absolute COPILOT_HOME, even
outside HOME, is Copilot's user root: ``apm install -g`` writes the bundle's
hook file, scripts and sidecar there, as it does for CLAUDE_CONFIG_DIR, and
``apm uninstall -g`` removes them (source: src/apm_cli/integration/user_root_paths.py,
.apm/architecture/owners/hooks-integrations.json claude-config-root-hook-containment).
PROMISE: P-LAW-links.scope_policy -- a relocated COPILOT_HOME gets the user-scope
link policy of the default ~/.copilot root, outcome for outcome.
PROMISE: P-LAW-transaction.failed_command_preserves_state -- a refused
``apm install -g`` changes no durable state in any root.
CELL: OP=install,uninstall SRC=local-bundle PRIM=hooks SCOPE=user TGT=copilot
ENV=COPILOT_HOME{absolute outside HOME, relative, unset}.
OWNER: integration/hook_bundle.py ``hook_containment_root`` (the containment root);
install/transaction.py ``_local_bundle_journal`` (a deploy that fails is put back).

Policy stays on. Every mutating step snapshots HOME, APM_HOME, COPILOT_HOME and
any outside directory (files, directories and links), then asserts the exact
change, ASCII output (I6) and no duplicate status lines (I9).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.yaml_io import load_yaml
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, evidence, output, write
from tests.integration.test_local_bundle_hooks_lifecycle import _allow, _packed_bundle

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.platform_sensitive,
    pytest.mark.promise(
        "P-OWN-harness-user-root-resolution",
        "P-LAW-links.scope_policy",
        "P-LAW-transaction.failed_command_preserves_state",
    ),
]

_HOOK_FILE = "hooks/hookpkg-hooks.json"
_SCRIPT = "hooks/scripts/hookpkg/hooks/scripts/x.sh"
_SIDECAR = "apm-hooks.json"
_REMOVED = "Removed hooks from local bundle 'hookpkg'"
_needs_links = pytest.mark.skipif(os.name == "nt", reason="needs POSIX links")


def _state(world: MarketplacePackWorld) -> dict[str, str]:
    """Every entry under the world root but caches and temp: files, dirs and links."""
    isolated = world.isolated
    skipped = {isolated.cache_root, isolated.temp_root, isolated.repository_root}
    state: dict[str, str] = {}
    for path in sorted(isolated.root.rglob("*")):
        if any(path == root or root in path.parents for root in skipped):
            continue
        rel = path.relative_to(isolated.root).as_posix()
        if path.is_symlink():
            state[rel] = "link:" + os.readlink(path)
        elif path.is_dir():
            state[rel] = "dir"
        elif path.is_file():
            state[rel] = compute_file_hash(path)
    return state


def _changed(before: dict[str, str], after: dict[str, str]) -> set[str]:
    return {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    return f"{path}/".startswith(prefixes)


def _apm(world: MarketplacePackWorld, *args: str, expect: int):
    result = world.apm(world.isolated.work_root, *args, expect=expect)
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), evidence(result)
        lines = [line.strip() for line in stream.splitlines() if line.lstrip().startswith("[")]
        assert len(lines) == len(set(lines)), evidence(result)
    return result


def _user_world(tmp_path: Path, apm_binary_path: Path) -> tuple[MarketplacePackWorld, Path]:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _producer, bundle, key = _packed_bundle(world, tmp_path)
    home = world.isolated.home
    write(home / ".apm" / "apm.yml", "name: user\nversion: 0.1.0\ntargets: [copilot]\n")
    _allow(home / ".apm", key)
    return world, bundle


def _lock(world: MarketplacePackWorld) -> dict:
    return load_yaml(world.isolated.home / ".apm" / "apm.lock.yaml") or {}


def _rel(world: MarketplacePackWorld, path: Path) -> str:
    return path.relative_to(world.isolated.root).as_posix()


@pytest.mark.parametrize(
    "parent",
    ["folder", pytest.param("linked-folder", marks=_needs_links)],
    ids=["copilot-home", "copilot-home-under-a-linked-folder"],
)
def test_user_bundle_hooks_install_and_uninstall_under_a_copilot_home_outside_home(
    tmp_path: Path, apm_binary_path: Path, parent: str
) -> None:
    world, bundle = _user_world(tmp_path, apm_binary_path)
    real = world.isolated.root / "profiles"
    real.mkdir()
    spelled = real
    if parent == "linked-folder":  # COPILOT_HOME spelled through a linked folder (macOS /var)
        spelled = world.isolated.root / "profiles-link"
        os.symlink(real, spelled)
    (real / "copilot-profile").mkdir()
    world.env["COPILOT_HOME"] = str(spelled / "copilot-profile")
    profile = real / "copilot-profile"
    before = _state(world)

    installed = _apm(world, "install", "-g", str(bundle), expect=0)

    assert "Installed 3 file(s) from local bundle" in output(installed), evidence(installed)
    after = _state(world)
    changed = _changed(before, after)
    p, home = _rel(world, profile), _rel(world, world.isolated.home)
    apm_state = (
        f"{home}/.apm/",
        f"{home}/.apm-local/",
        f"{_rel(world, world.isolated.config_root)}/",
    )
    assert {f"{p}/{_HOOK_FILE}", f"{p}/{_SCRIPT}", f"{p}/{_SIDECAR}"} <= changed, changed
    # I5: the hooks land under COPILOT_HOME only; HOME gets the skill and APM's own state.
    allowed = (f"{p}/", f"{home}/.agents/", *apm_state)
    assert all(_under(path, allowed) for path in changed), sorted(changed)
    assert not (world.isolated.home / ".copilot").exists()
    # The registered hook runs the deployed script from any directory.
    document = json.loads((profile / _HOOK_FILE).read_text(encoding="utf-8"))
    (entry,) = document["hooks"]["preToolUse"]
    ran = subprocess.run(
        ["sh", "-c", entry["command"]],
        cwd=world.isolated.work_root,
        env=world.env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (ran.returncode, ran.stdout) == (0, "hookpkg\n"), ran.stderr
    # I1: every recorded bundle file is on disk with the recorded bytes.
    hashes = _lock(world)["local_deployed_file_hashes"]
    assert {str(profile / _HOOK_FILE), str(profile / _SCRIPT)} <= set(hashes), hashes
    for record, digest in hashes.items():
        path = Path(record) if Path(record).is_absolute() else world.isolated.home / record
        assert compute_file_hash(path) == digest, record

    # I2: the converged install changes no deployed byte.
    _apm(world, "install", "-g", str(bundle), expect=0)
    again = _state(world)
    assert not {c for c in _changed(after, again) if not _under(c, apm_state)}

    removed = _apm(world, "uninstall", "-g", "hookpkg", expect=0)

    assert _REMOVED in output(removed), evidence(removed)
    assert not (profile / _HOOK_FILE).exists() and not (profile / _SCRIPT).exists()
    claims = _lock(world).get("local_deployed_files") or []
    assert not [c for c in claims if c.startswith(str(profile))], claims
    # COPILOT_HOME is back as the user made it; HOME keeps the skill (uninstall removes
    # a bundle's hooks only), so only APM's own state changes there.
    left = _changed(again, _state(world))
    assert list(profile.iterdir()) == []
    assert all(_under(c, (f"{p}/", *apm_state)) for c in left), sorted(left)


def _linked_hooks_outcome(
    tmp_path: Path, apm_binary_path: Path, relocated: bool
) -> tuple[dict, Path]:
    """Install then uninstall with ``<copilot root>/hooks`` linking to a folder the user owns."""
    world, bundle = _user_world(tmp_path, apm_binary_path)
    if relocated:
        root = world.isolated.root / "copilot-profile"
        root.mkdir()
        world.env["COPILOT_HOME"] = str(root)
    else:
        root = world.isolated.home / ".copilot"
        root.mkdir()
    shared = world.isolated.root / "shared-hooks"
    shared.mkdir()
    os.symlink(shared, root / "hooks")

    installed = _apm(world, "install", "-g", str(bundle), expect=None)
    deployed = sorted(p.relative_to(shared).as_posix() for p in shared.rglob("*") if p.is_file())
    sidecar = (root / _SIDECAR).is_file()
    removed = _apm(world, "uninstall", "-g", "hookpkg", expect=None)
    return {
        "install": installed.returncode,
        "deployed": deployed,
        "sidecar": sidecar,
        "uninstall": (removed.returncode, _REMOVED in output(removed)),
        "kept_link": (root / "hooks").is_symlink(),
    }, shared


@_needs_links
def test_a_relocated_copilot_home_installs_like_the_default_root_for_the_same_layout(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    default, default_folder = _linked_hooks_outcome(
        tmp_path / "default", apm_binary_path, relocated=False
    )
    relocated, relocated_folder = _linked_hooks_outcome(
        tmp_path / "relocated", apm_binary_path, relocated=True
    )

    # Whatever this host's ownership rule decides for the default root, the relocated
    # root decides the same; where the folder is accepted, the full round trip holds.
    assert relocated == default
    if default["install"] != 0:
        return
    assert default == {
        "install": 0,
        "deployed": ["hookpkg-hooks.json", "scripts/hookpkg/hooks/scripts/x.sh"],
        "sidecar": True,
        "uninstall": (0, True),
        "kept_link": True,
    }
    # Uninstall removed every file it wrote in the linked folder, in both roots.
    for folder in (default_folder, relocated_folder):
        assert not [p for p in folder.rglob("*") if p.is_file()], folder


@_needs_links
@pytest.mark.parametrize("relocated", [False, True], ids=["default-root", "copilot-home"])
def test_a_copilot_home_write_outside_its_root_is_refused(
    tmp_path: Path, apm_binary_path: Path, relocated: bool
) -> None:
    world, bundle = _user_world(tmp_path, apm_binary_path)
    home = world.isolated.home
    root = world.isolated.root / "copilot-profile" if relocated else home / ".copilot"
    root.mkdir()
    if relocated:
        world.env["COPILOT_HOME"] = str(root)
    (home / ".apm" / "hooks-folder").mkdir()
    os.symlink(home / ".apm" / "hooks-folder", root / "hooks")
    before = _state(world)

    refused = _apm(world, "install", "-g", str(bundle), expect=1)

    text = output(refused)
    assert f"{root / 'hooks'} -> {home / '.apm' / 'hooks-folder'}" in text, text
    assert "Replace the link, then retry." in text, text
    assert _state(world) == before
    # Nothing was installed, so uninstall selects nothing and changes nothing.
    nothing = _apm(world, "uninstall", "-g", "hookpkg", expect=1)
    assert "no changes were made" in output(nothing), evidence(nothing)
    assert _state(world) == before

    # The printed remedy: replace the link, then retry.
    (root / "hooks").unlink()
    (root / "hooks").mkdir()
    _apm(world, "install", "-g", str(bundle), expect=0)
    assert (root / _HOOK_FILE).is_file() and (root / _SCRIPT).is_file()
    assert not any((home / ".apm" / "hooks-folder").iterdir())


def test_a_relative_copilot_home_refuses_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _user_world(tmp_path, apm_binary_path)
    world.env["COPILOT_HOME"] = "copilot-profile"
    before = _state(world)

    refused = _apm(world, "install", "-g", str(bundle), expect=1)

    text = output(refused)
    assert "COPILOT_HOME is set to a non-absolute path" in text, text
    assert "set one or unset it to use ~/.copilot" in text, text
    assert _state(world) == before
    assert not (world.isolated.work_root / "copilot-profile").exists()

    # The printed remedy: unset it to use ~/.copilot.
    del world.env["COPILOT_HOME"]
    _apm(world, "install", "-g", str(bundle), expect=0)
    copilot = world.isolated.home / ".copilot"
    assert (copilot / _HOOK_FILE).is_file() and (copilot / _SCRIPT).is_file()


# With COPILOT_HOME unset, both the hook and its approval record use the default root.
_UNSET_INSTALL_LINES = [
    "[>] Installing local bundle from <TMP>/out/hookpkg-1.0.0",
    "[!] Skipped packed bundle path '.claude-plugin/plugin.json' for target copilot: "
    "it is not a primitive file APM deploys for that target.",
    "[*] Installed 3 file(s) from local bundle (1 skipped)",
    "  |-- 3 file(s) deployed -> .agents/skills/, .copilot/hooks/",
    "  |-- 1 hook(s) integrated -> .copilot/hooks/, .copilot/apm-hooks.json",
]
_UNSET_DEFAULT_ROOT = [
    "home/.copilot",
    "home/.copilot/apm-hooks.json",
    "home/.copilot/hooks",
    "home/.copilot/hooks/hookpkg-hooks.json",
    "home/.copilot/hooks/scripts",
    "home/.copilot/hooks/scripts/hookpkg",
    "home/.copilot/hooks/scripts/hookpkg/hooks",
    "home/.copilot/hooks/scripts/hookpkg/hooks/scripts",
    "home/.copilot/hooks/scripts/hookpkg/hooks/scripts/x.sh",
]
_UNSET_SKILL = [
    "home/.agents",
    "home/.agents/skills",
    "home/.agents/skills/hs",
    "home/.agents/skills/hs/SKILL.md",
]
_UNSET_UNINSTALL_LINES = [
    "[i] Uninstalling from user scope (<ROOT>/home/.apm/)",
    "[>] Uninstalling 1 package...",
    "[+] Removed hooks from local bundle 'hookpkg'",
    # Reworded since that capture (#7391).
    "[i] 1 file(s) from local bundles stay installed (not tracked per bundle). 'apm uninstall' "
    "removes a local bundle's hooks only. See "
    "https://microsoft.github.io/apm/reference/cli/uninstall/#local-bundles",
]


def _lines(world: MarketplacePackWorld, stdout: str, stderr: str) -> list[str]:
    root = world.isolated.root
    text = f"{stdout}\n{stderr}".replace(str(root), "<ROOT>").replace(str(root.parent), "<TMP>")
    return [line.rstrip() for line in text.splitlines() if line.strip()]


def test_an_unset_copilot_home_installs_and_uninstalls_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _user_world(tmp_path, apm_binary_path)
    world.env.pop("COPILOT_HOME", None)
    home = _rel(world, world.isolated.home)
    apm_state = (
        f"{home}/.apm/",
        f"{home}/.apm-local/",
        f"{_rel(world, world.isolated.config_root)}/",
    )
    before = _state(world)

    installed = _apm(world, "install", "-g", str(bundle), expect=0)

    assert _lines(world, installed.stdout, installed.stderr) == _UNSET_INSTALL_LINES
    after = _state(world)
    changed = sorted(c for c in _changed(before, after) if not _under(c, apm_state))
    assert changed == sorted(_UNSET_SKILL + _UNSET_DEFAULT_ROOT)

    removed = _apm(world, "uninstall", "-g", "hookpkg", expect=0)

    assert _lines(world, removed.stdout, removed.stderr) == _UNSET_UNINSTALL_LINES
    left = sorted(c for c in _changed(after, _state(world)) if not _under(c, apm_state))
    assert left == _UNSET_DEFAULT_ROOT
    assert not (world.isolated.home / ".copilot").exists()


def test_a_copilot_home_above_home_is_refused_before_anything_is_written(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A root that holds HOME is never a hook root: the install refuses before its first write."""
    world, bundle = _user_world(tmp_path, apm_binary_path)
    world.env["COPILOT_HOME"] = str(world.isolated.root)
    before = _state(world)

    refused = _apm(world, "install", "-g", str(bundle), expect=1)

    text = output(refused)
    assert f"'{world.isolated.root / 'hooks'}'" in text, text
    assert f"outside the allowed base directory '{world.isolated.home}'" in text, text
    assert _state(world) == before
    assert not (world.isolated.root / "hooks").exists()


def _leftover(
    world: MarketplacePackWorld, profile: Path, matcher: str = "bash|powershell"
) -> bytes:
    """The hook file an earlier release left when it refused this layout (no record, no scripts)."""
    script = profile / _SCRIPT
    entry = {"command": f'"{script}"', "type": "command", "matcher": matcher}
    text = json.dumps({"hooks": {"preToolUse": [entry]}, "version": 1}, indent=2) + "\n"
    write(profile / _HOOK_FILE, text)
    return text.encode()


def test_a_hook_file_left_by_an_earlier_refused_install_is_taken_over(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _user_world(tmp_path, apm_binary_path)
    profile = world.isolated.root / "copilot-profile"
    world.env["COPILOT_HOME"] = str(profile)
    script = profile / _SCRIPT
    _leftover(world, profile)
    skill = (bundle / "skills" / "hs" / "SKILL.md").read_bytes()
    write(world.isolated.home / ".agents" / "skills" / "hs" / "SKILL.md", skill.decode())

    installed = _apm(world, "install", "-g", str(bundle), expect=0)

    adopted = f"Adopted {profile / _HOOK_FILE}: it already holds the hook file this install writes."
    assert output(installed).count(adopted) == 1, evidence(installed)
    rendered = (profile / _HOOK_FILE).read_bytes()
    document = json.loads(rendered)
    assert [e["command"] for e in document["hooks"]["preToolUse"]] == [f'"{script}"']
    assert script.is_file()
    hashes = _lock(world)["local_deployed_file_hashes"]
    assert {str(profile / _HOOK_FILE), str(script)} <= set(hashes), hashes
    converged = _state(world)
    again = _apm(world, "install", "-g", str(bundle), expect=0)
    assert "Adopted" not in output(again), evidence(again)
    home = _rel(world, world.isolated.home)
    apm_state = (
        f"{home}/.apm/",
        f"{home}/.apm-local/",
        f"{_rel(world, world.isolated.config_root)}/",
    )
    assert not {c for c in _changed(converged, _state(world)) if not _under(c, apm_state)}

    _apm(world, "uninstall", "-g", "hookpkg", expect=0)

    assert not (profile / _HOOK_FILE).exists() and not script.exists()
    claims = _lock(world).get("local_deployed_files") or []
    assert not [c for c in claims if c.startswith(str(profile))], claims
    # A fresh install renders the same bytes the taken-over file ended with.
    _apm(world, "install", "-g", str(bundle), expect=0)
    assert (profile / _HOOK_FILE).read_bytes() == rendered


def test_a_different_hook_file_at_the_same_path_stays_the_users(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _user_world(tmp_path, apm_binary_path)
    profile = world.isolated.root / "copilot-profile"
    world.env["COPILOT_HOME"] = str(profile)
    users = _leftover(world, profile, matcher="bash")

    installed = _apm(world, "install", "-g", str(bundle), "--verbose", expect=0)

    text = output(installed)
    assert f"Skipping {profile / _HOOK_FILE} -- local file exists (not managed by APM)" in text, (
        text
    )
    assert "Adopted" not in text, text
    assert (profile / _HOOK_FILE).read_bytes() == users
    assert not (profile / _SCRIPT).exists()
    claims = _lock(world).get("local_deployed_files") or []
    assert str(profile / _HOOK_FILE) not in claims, claims


def test_an_unapproved_bundle_leaves_an_earlier_hook_file_alone(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _producer, bundle, _key = _packed_bundle(world, tmp_path)
    home = world.isolated.home
    # executables: {} turns the gate on with nothing approved.
    manifest = "name: user\nversion: 0.1.0\ntargets: [copilot]\nexecutables: {}\n"
    write(home / ".apm" / "apm.yml", manifest)
    profile = world.isolated.root / "copilot-profile"
    world.env["COPILOT_HOME"] = str(profile)
    left = _leftover(world, profile)
    before = _state(world)

    installed = _apm(world, "install", "-g", str(bundle), expect=0)

    text = output(installed)
    assert "bundle hook file(s) from hookpkg" in text, text
    assert "Adopted" not in text, text
    assert (profile / _HOOK_FILE).read_bytes() == left
    changed = _changed(before, _state(world))
    assert not [c for c in changed if _under(c, (_rel(world, profile) + "/",))], sorted(changed)


@_needs_links
def test_a_left_hook_file_with_another_link_to_it_stays_the_users(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _user_world(tmp_path, apm_binary_path)
    profile = world.isolated.root / "copilot-profile"
    world.env["COPILOT_HOME"] = str(profile)
    left = _leftover(world, profile)
    other = world.isolated.root / "elsewhere.json"
    os.link(profile / _HOOK_FILE, other)

    installed = _apm(world, "install", "-g", str(bundle), "--verbose", expect=0)

    text = output(installed)
    assert "Adopted" not in text, text
    assert f"Skipping {profile / _HOOK_FILE} -- local file exists (not managed by APM)" in text, (
        text
    )
    assert (profile / _HOOK_FILE).read_bytes() == left == other.read_bytes()
    assert (profile / _HOOK_FILE).stat().st_nlink == 2


def test_a_project_hook_file_matching_a_dependency_stays_a_collision(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Outside a relocated user root, an untracked matching hook file is handled as on main."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer, _bundle, _key = _packed_bundle(world, tmp_path)
    reference = world.consumer("reference", targets=("copilot",))
    for args in (("install", str(producer)), ("approve", str(producer)), ("install",)):
        world.apm(reference, *args)
    rendered = (reference / ".github" / "hooks" / "hookpkg-hooks.json").read_bytes()

    project = world.consumer("project", targets=("copilot",))
    hook_file = project / ".github" / "hooks" / "hookpkg-hooks.json"
    write(hook_file, rendered.decode())
    world.apm(project, "install", str(producer))
    world.apm(project, "approve", str(producer))
    installed = world.apm(project, "install", "--verbose")

    text = output(installed)
    assert "Adopted" not in text, text
    assert "1 file skipped -- local files exist, not managed by APM" in text, text
    assert hook_file.read_bytes() == rendered
    assert ".github/hooks/hookpkg-hooks.json" not in (project / "apm.lock.yaml").read_text()
    world.apm(project, "uninstall", str(producer))
    assert hook_file.read_bytes() == rendered


def test_a_matching_hook_file_under_the_default_copilot_root_stays_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """With COPILOT_HOME unset the default ~/.copilot root keeps main's collision handling."""
    world, bundle = _user_world(tmp_path, apm_binary_path)
    world.env.pop("COPILOT_HOME", None)
    copilot = world.isolated.home / ".copilot"
    # The exact bytes this install writes there, left behind with no record.
    _apm(world, "install", "-g", str(bundle), expect=0)
    left = (copilot / _HOOK_FILE).read_bytes()
    _apm(world, "uninstall", "-g", "hookpkg", expect=0)
    write(copilot / _HOOK_FILE, left.decode())

    installed = _apm(world, "install", "-g", str(bundle), "--verbose", expect=0)

    text = output(installed)
    assert "Adopted" not in text, text
    assert "hookpkg-hooks.json -- local file exists (not managed by APM)" in text, text
    assert (copilot / _HOOK_FILE).read_bytes() == left
    claims = _lock(world).get("local_deployed_files") or []
    assert not [c for c in claims if "hookpkg-hooks.json" in c], claims
