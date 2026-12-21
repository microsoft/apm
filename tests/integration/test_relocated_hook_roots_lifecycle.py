"""APMLifecycle: user-scope hook scripts land under every relocated harness root (#7267).

PROMISE: P-OWN-harness-user-root-resolution -- an absolute user-root variable
outside HOME (CODEX_HOME here; CLAUDE_CONFIG_DIR and COPILOT_HOME have their own
cells) is that harness's user root: ``apm install -g`` writes the bundle's hook
configuration and scripts there and ``apm uninstall -g`` removes them
(source: src/apm_cli/integration/user_root_paths.py USER_ROOT_VARIABLES,
src/apm_cli/integration/hook_bundle.py relocatable_hook_targets).
PROMISE: P-LAW-transaction.failed_command_preserves_state -- a refused
``apm install -g`` changes no durable state in any root.
CELL: OP=install,uninstall SRC=local-bundle PRIM=hooks SCOPE=user
TGT={codex, hermes, pi, opencode} ENV=<user-root variable>{absolute outside HOME,
relative, unset, above HOME}.
OWNER: integration/hook_bundle.py ``hook_containment_root``.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.integration.hook_bundle import relocatable_hook_targets
from apm_cli.integration.user_root_paths import USER_ROOT_VARIABLES
from apm_cli.native_plugins.scopes import plugin_harnesses
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, evidence, output, write
from tests.integration.test_copilot_home_bundle_hooks_lifecycle import (
    _apm,
    _changed,
    _lock,
    _rel,
    _state,
    _under,
)
from tests.integration.test_local_bundle_hooks_lifecycle import _allow, _hooked_package

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-OWN-harness-user-root-resolution",
        "P-LAW-transaction.failed_command_preserves_state",
    ),
]

# At -g a packed hooked bundle loads natively in the harnesses that load plugins (#7186):
# their promises are the native twins at the end of this module; the rest stay loose.
_LOOSE_AT_USER_SCOPE = sorted(
    relocatable_hook_targets() - plugin_harnesses(agent_plugin=False, user_scope=True)
)
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_CODEX_FILES = {"hooks.json", "apm-hooks.json", "hooks/hookpkg/hooks/scripts/x.sh"}


def _world(
    tmp_path: Path, apm_binary_path: Path, target: str, *, script: str | None = None
) -> tuple[MarketplacePackWorld, Path]:
    """A user scope targeting *target* with the hooked bundle packed and approved."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _hooked_package(world.isolated.work_root / "hookpkg", "hookpkg", "Bash", "hs")
    if script is not None:
        write(producer / ".apm" / "hooks" / "scripts" / "x.sh", script)
    manifest = (producer / "apm.yml").read_text(encoding="utf-8")
    write(producer / "apm.yml", manifest.replace("[claude, copilot]", "[claude, copilot, codex]"))
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / "hookpkg-1.0.0"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    home = world.isolated.home
    write(home / ".apm" / "apm.yml", f"name: user\nversion: 0.1.0\ntargets: [{target}]\n")
    _allow(home / ".apm", key)
    # Policy on: a block-mode org policy that leaves this bundle allowed.
    policy = write(world.isolated.work_root / "org-policy.yml", _POLICY)
    world.apm(world.isolated.work_root, "config", "set", "policy-source", str(policy))
    return world, bundle


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def _apm_state(world: MarketplacePackWorld) -> tuple[str, ...]:
    home = _rel(world, world.isolated.home)
    return (f"{home}/.apm/", f"{home}/.apm-local/", f"{_rel(world, world.isolated.config_root)}/")


def test_user_bundle_hooks_install_and_uninstall_under_a_codex_home_outside_home(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, "codex")
    profile = world.isolated.root / "codex-profile"
    profile.mkdir()
    world.env["CODEX_HOME"] = str(profile)
    before = _state(world)

    installed = _apm(world, "install", "-g", str(bundle), expect=0)

    assert "Installed 2 file(s) from local bundle" in output(installed), evidence(installed)
    assert _files(profile) == _CODEX_FILES
    assert not (world.isolated.home / ".codex").exists()
    p, apm_state = _rel(world, profile), _apm_state(world)
    home = _rel(world, world.isolated.home)
    changed = _changed(before, _state(world))
    assert all(_under(c, (f"{p}/", f"{home}/.agents/", *apm_state)) for c in changed), changed
    hashes = _lock(world)["local_deployed_file_hashes"]
    assert str(profile / "hooks/hookpkg/hooks/scripts/x.sh") in hashes, hashes
    again = _state(world)
    _apm(world, "install", "-g", str(bundle), expect=0)
    assert not {c for c in _changed(again, _state(world)) if not _under(c, apm_state)}

    removed = _apm(world, "uninstall", "-g", "hookpkg", expect=0)

    assert "Removed hooks from local bundle 'hookpkg'" in output(removed), evidence(removed)
    assert _files(profile) == set()
    claims = _lock(world).get("local_deployed_files") or []
    assert not [c for c in claims if c.startswith(str(profile))], claims


def test_a_codex_home_above_home_is_refused_before_anything_is_written(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, "codex")
    world.env["CODEX_HOME"] = str(world.isolated.root)
    before = _state(world)

    refused = _apm(world, "install", "-g", str(bundle), expect=1)

    text = output(refused)
    assert refused.returncode == 1
    assert f"outside the allowed base directory '{world.isolated.home}'" in text, text
    assert _state(world) == before
    assert not (world.isolated.root / "hooks").exists()


def test_a_relative_codex_home_refuses_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, "codex")
    world.env["CODEX_HOME"] = "codex-profile"
    before = _state(world)

    refused = _apm(world, "install", "-g", str(bundle), expect=1)

    text = output(refused)
    assert refused.returncode == 1
    assert "CODEX_HOME is set to a non-absolute path" in text, text
    assert _state(world) == before
    assert not (world.isolated.work_root / "codex-profile").exists()
    # The printed remedy: unset it to use ~/.codex (an existing Codex home).
    del world.env["CODEX_HOME"]
    (world.isolated.home / ".codex").mkdir()
    _apm(world, "install", "-g", str(bundle), expect=0)
    assert _files(world.isolated.home / ".codex") == _CODEX_FILES


def test_an_unset_codex_home_installs_and_uninstalls_under_the_default_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, "codex")
    world.env.pop("CODEX_HOME", None)
    codex = world.isolated.home / ".codex"
    codex.mkdir()

    _apm(world, "install", "-g", str(bundle), expect=0)

    assert _files(codex) == _CODEX_FILES
    assert (codex / "hooks" / "hookpkg" / "hooks" / "scripts" / "x.sh").is_file()
    removed = _apm(world, "uninstall", "-g", "hookpkg", expect=0)
    assert "Removed hooks from local bundle 'hookpkg'" in output(removed), evidence(removed)
    assert not (codex / "hooks.json").exists()


@pytest.mark.parametrize(
    ("target", "variable", "deployed"),
    [
        ("hermes", "HERMES_HOME", "profile"),
        ("pi", "PI_CODING_AGENT_DIR", "profile"),
        ("opencode", "XDG_CONFIG_HOME", "agents"),
    ],
)
def test_a_relocated_root_without_user_hooks_installs_as_before(
    tmp_path: Path, apm_binary_path: Path, target: str, variable: str, deployed: str
) -> None:
    """Harnesses that deploy no user-scope hooks keep their relocated-root install."""
    world, bundle = _world(tmp_path, apm_binary_path, target)
    profile = world.isolated.root / "profile"
    profile.mkdir()
    world.env[variable] = str(profile)

    installed = _apm(world, "install", "-g", str(bundle), expect=0)

    assert "Installed 1 file(s) from local bundle" in output(installed), evidence(installed)
    skill = "skills/hs/SKILL.md"
    if deployed == "profile":
        assert _files(profile) == {skill}
    else:
        assert (world.isolated.home / ".agents" / skill).is_file()
    assert not [p for p in _files(profile) if "hook" in p]
    # No hooks were deployed, so uninstall -g says so and changes nothing.
    before = _state(world)
    nothing = _apm(world, "uninstall", "-g", "hookpkg", expect=1)
    assert "no changes were made" in output(nothing), evidence(nothing)
    assert _state(world) == before


def _listed(stdout: str) -> set[Path]:
    """The paths a dry run lists under its "Would deploy" line."""
    lines = stdout.splitlines()
    start = next(i for i, line in enumerate(lines) if "[dry-run] Would deploy" in line)
    return {Path(line.strip()) for line in lines[start + 1 :] if line.strip()}


def _errors(result) -> list[str]:
    lines = (result.stdout + result.stderr).splitlines()
    return [line.strip() for line in lines if "[x] Error" in line]


@pytest.mark.parametrize("target", _LOOSE_AT_USER_SCOPE)
def test_a_dry_run_and_the_install_agree_on_a_relocated_root(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """--dry-run reaches the same decision as the install, refusal and success alike."""
    world, bundle = _world(tmp_path, apm_binary_path, target)
    variable = USER_ROOT_VARIABLES[target].env_var
    world.env[variable] = str(world.isolated.root)  # a root that holds HOME
    before = _state(world)

    preview = _apm(world, "install", "-g", str(bundle), "--dry-run", expect=None)
    refused = _apm(world, "install", "-g", str(bundle), expect=None)

    assert (preview.returncode, refused.returncode) == (1, 1), evidence(preview)
    assert _errors(preview) == _errors(refused) != [], evidence(preview)
    assert _state(world) == before

    profile = world.isolated.root / f"{target}-profile"
    profile.mkdir()
    world.env[variable] = str(profile)
    planned = _apm(world, "install", "-g", str(bundle), "--dry-run", expect=0)
    assert _state(world) == {**before, _rel(world, profile): "dir"}, evidence(planned)
    _apm(world, "install", "-g", str(bundle), expect=0)
    # The dry run lists every file the install then writes, the hook scripts included.
    home, apm_state = world.isolated.home, _apm_state(world)
    written = {
        world.isolated.root / c
        for c in _changed(before, _state(world))
        if not _under(c, apm_state) and (world.isolated.root / c).is_file()
    }
    listed = _listed(planned.stdout)
    assert {p if p.is_absolute() else home / p for p in listed} == written, evidence(planned)


def _scratch_trees(world: MarketplacePackWorld) -> list[str]:
    """Every file left in the world's temp folder: a dry run's scratch copies end up here."""
    temp = world.isolated.temp_root
    return sorted(p.relative_to(temp).as_posix() for p in temp.rglob("*") if p.is_file())


def test_a_dry_run_under_a_relocated_root_reads_only_the_hook_files(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Other files in the relocated root are neither read nor copied by the preview (the
    native twin is test_a_native_install_under_a_relocated_claude_root_reads_only_its_settings)."""
    world, bundle = _world(tmp_path, apm_binary_path, "codex")
    profile = world.isolated.root / "codex-profile"
    profile.mkdir()
    private = write(profile / ".credentials.json", '{"token": "x"}\n')
    private.chmod(0o000)  # any read of it would fail the dry run
    world.env["CODEX_HOME"] = str(profile)
    try:
        planned = _apm(world, "install", "-g", str(bundle), "--dry-run", expect=0)
    finally:
        private.chmod(0o600)

    assert planned.returncode == 0
    assert f"{profile}/hooks/hookpkg/hooks/scripts/x.sh" in planned.stdout, evidence(planned)
    assert not [p for p in _scratch_trees(world) if p.endswith(".credentials.json")]
    assert private.read_bytes() == b'{"token": "x"}\n'


def test_a_home_folder_named_like_a_preview_stand_in_is_left_alone(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, "codex")
    profile = world.isolated.root / "codex-profile"
    profile.mkdir()
    world.env["CODEX_HOME"] = str(profile)
    mine = write(world.isolated.home / ".apm-relocated-root-0" / "hooks" / "mine.json", "{}\n")
    before = _state(world)

    planned = _apm(world, "install", "-g", str(bundle), "--dry-run", expect=0)

    assert planned.returncode == 0
    assert f"{profile}/hooks/hookpkg/hooks/scripts/x.sh" in planned.stdout, evidence(planned)
    assert _state(world) == before
    assert mine.read_text() == "{}\n"


@pytest.mark.parametrize("target", _LOOSE_AT_USER_SCOPE)
def test_a_reinstall_dry_run_under_a_relocated_root_lists_what_the_first_one_did(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Files the bundle already owns under the relocated root are its own on a reinstall."""
    world, bundle = _world(tmp_path, apm_binary_path, target)
    profile = world.isolated.root / f"{target}-profile"
    profile.mkdir()
    world.env[USER_ROOT_VARIABLES[target].env_var] = str(profile)
    first = _apm(world, "install", "-g", str(bundle), "--dry-run", expect=0)
    _apm(world, "install", "-g", str(bundle), expect=0)
    before = _state(world)

    again = _apm(world, "install", "-g", str(bundle), "--dry-run", expect=0)

    assert again.returncode == 0
    assert _listed(again.stdout) == _listed(first.stdout), evidence(again)
    assert f"{profile}/hooks/" in again.stdout, evidence(again)
    assert _state(world) == before


def _refusals(result) -> list[str]:
    lines = (result.stdout + result.stderr).splitlines()
    return [line.strip() for line in lines if "Refusing deployment through" in line]


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
@pytest.mark.parametrize("target", _LOOSE_AT_USER_SCOPE)
def test_a_dry_run_reports_the_refusal_the_install_reports_for_a_linked_hook_file(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A deployed hook file replaced by one pointing elsewhere fails both commands alike."""
    world, bundle = _world(tmp_path, apm_binary_path, target)
    profile = world.isolated.root / f"{target}-profile"
    profile.mkdir()
    world.env[USER_ROOT_VARIABLES[target].env_var] = str(profile)
    _apm(world, "install", "-g", str(bundle), expect=0)
    (script,) = [p for p in profile.rglob("x.sh") if p.is_file()]
    elsewhere = write(world.isolated.root / "elsewhere" / "x.sh", "#!/bin/sh\necho mine\n")
    script.unlink()
    try:
        os.symlink(elsewhere, script)
    except OSError:
        pytest.skip("this platform does not create links here")
    before = _state(world)

    planned = _apm(world, "install", "-g", str(bundle), "--dry-run", expect=None)
    installed = _apm(world, "install", "-g", str(bundle), expect=None)

    assert (planned.returncode, installed.returncode) == (1, 1), evidence(planned)
    assert _refusals(planned) == _refusals(installed) != [], evidence(installed)
    # One line from one owner, naming the link to replace and where it points.
    (line,) = _refusals(installed)
    assert line == (
        f"[x] Refusing deployment through a symlinked destination: {script} -> {elsewhere}. "
        "Replace the symlink with a regular file or remove it, then retry."
    ), line
    assert _state(world) == before
    assert elsewhere.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"
    # The printed remedy: remove the link, then retry.
    assert "Replace the symlink with a regular file or remove it, then retry." in line
    script.unlink()
    retried = _apm(world, "install", "-g", str(bundle), expect=0)
    assert retried.returncode == 0
    assert script.is_file() and not script.is_symlink(), evidence(retried)
    assert elsewhere.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"
    converged = _state(world)
    _apm(world, "install", "-g", str(bundle), expect=0)
    apm_state = _apm_state(world)
    assert not {c for c in _changed(converged, _state(world)) if not _under(c, apm_state)}


# --- #7186 native-plugin route twins (iv) ---------------------------------------------
# A packed bundle with a root plugin.json, Claude targeted, takes the native route: the
# plugin copy goes under <scope>/.agents/plugins/ and its declaration into the Claude
# settings (relocated by CLAUDE_CONFIG_DIR at -g). It keeps the bundle route's promises:
# root resolution, dry run == real, and the link refusal, at project scope and -g.


def _native_world(tmp_path: Path, apm_binary_path: Path, scope: str):
    """The claude-plugin kit's hooked bundle, a scope targeting Claude (gate off, policy
    on), and the cwd/flags that scope installs with."""
    from tests.integration._claude_plugin_bundle_kit import _World as _KitWorld

    world = _KitWorld(tmp_path / "native", apm_binary_path)
    bundle, _key = world.pack()
    if scope == "user":
        write(world.home / ".apm" / "apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude]\n")
        (world.home / ".claude").mkdir(exist_ok=True)
        return world, bundle, world.home, world.work, ("-g",)
    project = world.project("consumer")
    return world, bundle, project, project, ()


def _native_state(world) -> dict[str, str]:
    """Every file and link under the world (links by pointer), APM's caches aside."""
    base = world.home.parent
    found: dict[str, str] = {}
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(base).as_posix()
        if rel.split("/")[0] == "cache" or ".apm-local" in rel or "lifecycle.lock" in rel:
            continue
        if path.is_symlink():
            found[rel] = "-> " + os.readlink(path)
        elif path.is_file():
            found[rel] = path.read_bytes().hex()
    return found


def _native(world, cwd: Path, flags: tuple, bundle: Path, *extra: str):
    return world.apm(cwd, "install", *flags, "--target", "claude", *extra, str(bundle))


def _said(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _failures(result) -> list[str]:
    lines = (result.stdout + result.stderr).splitlines()
    return [line.strip() for line in lines if line.strip().startswith("[x]")]


def test_a_native_bundle_is_declared_in_the_relocated_claude_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """-g with CLAUDE_CONFIG_DIR outside HOME: the declaration lands in that root's
    settings.json and nothing is written to ~/.claude."""
    from tests.integration._claude_plugin_bundle_kit import _registered

    world, bundle, root, cwd, flags = _native_world(tmp_path, apm_binary_path, "user")
    profile = world.home.parent / "claude-profile"
    profile.mkdir()
    world.env["CLAUDE_CONFIG_DIR"] = str(profile)

    installed = _native(world, cwd, flags, bundle)

    assert installed.returncode == 0, _said(installed)
    plugin = root / ".agents" / "plugins" / "rh-pack"
    assert (plugin / ".claude-plugin" / "plugin.json").is_file(), _said(installed)  # native
    assert _registered(profile / "settings.json") == plugin.resolve(), _said(installed)
    assert not (world.home / ".claude" / "settings.json").exists(), _said(installed)
    assert str(profile / "settings.json") in _said(installed), _said(installed)


def test_a_native_install_under_a_relocated_claude_root_reads_only_its_settings(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A private file beside the relocated settings is neither read nor copied, by the
    dry run or the install."""
    world, bundle, root, cwd, flags = _native_world(tmp_path, apm_binary_path, "user")
    profile = world.home.parent / "claude-profile"
    profile.mkdir()
    private = write(profile / ".credentials.json", '{"token": "x"}\n')
    world.env["CLAUDE_CONFIG_DIR"] = str(profile)
    private.chmod(0o000)  # any read of it would fail the command
    try:
        planned = _native(world, cwd, flags, bundle, "--dry-run")
        installed = _native(world, cwd, flags, bundle)
    finally:
        private.chmod(0o600)

    assert planned.returncode == installed.returncode == 0, (_said(planned), _said(installed))
    assert (root / ".agents" / "plugins" / "rh-pack" / ".claude-plugin" / "plugin.json").is_file()
    assert (profile / "settings.json").is_file(), _said(installed)
    copies = [p for p in world.home.parent.rglob(".credentials.json") if p != private]
    assert copies == [], copies
    assert private.read_bytes() == b'{"token": "x"}\n'


@pytest.mark.parametrize("kind", ["relative", "holds-home"])
def test_a_native_bundle_under_an_unusable_claude_root_is_refused_alike(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """A CLAUDE_CONFIG_DIR the bundle route refuses (relative, or a folder holding HOME)
    is refused by the native route too: the dry run and the install fail with the same
    lines and nothing is written."""
    world, bundle, _root, cwd, flags = _native_world(tmp_path, apm_binary_path, "user")
    world.env["CLAUDE_CONFIG_DIR"] = "claude-rel" if kind == "relative" else str(world.home.parent)
    before = _native_state(world)

    planned = _native(world, cwd, flags, bundle, "--dry-run")
    refused = _native(world, cwd, flags, bundle)

    assert (planned.returncode, refused.returncode) == (1, 1), _said(planned) + _said(refused)
    assert _failures(planned)[:1] == _failures(refused)[:1] != [], _said(refused)
    assert _native_state(world) == before


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_native_dry_run_names_the_bundle_and_writes_nothing(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """The dry run names the bundle it would install, writes nothing and exits as the
    install then does; the refusal parity is the next cell's. The listing of every file
    the native route writes is #7287's."""
    world, bundle, root, cwd, flags = _native_world(tmp_path, apm_binary_path, scope)
    if scope == "user":
        profile = world.home.parent / "claude-profile"
        profile.mkdir()
        world.env["CLAUDE_CONFIG_DIR"] = str(profile)
    before = _native_state(world)

    planned = _native(world, cwd, flags, bundle, "--dry-run")
    assert _native_state(world) == before, _said(planned)
    named = [line for line in planned.stdout.splitlines() if bundle.name in line]
    assert any(line.rstrip().endswith("-> install") for line in named), _said(planned)
    installed = _native(world, cwd, flags, bundle)

    assert planned.returncode == installed.returncode == 0, (_said(planned), _said(installed))
    assert (root / ".agents" / "plugins" / "rh-pack" / ".claude-plugin" / "plugin.json").is_file()
    assert _native_state(world) != before, _said(installed)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_native_dry_run_reports_the_link_refusal_the_install_reports(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """A deployed plugin file replaced by a link pointing elsewhere: the install refuses
    (rc 1, one [x] cause) and its dry run reports the same cause once as "[!] Would fail:"
    with rc 0 (#7294's preview contract), both changing nothing; the remedy converges."""
    world, bundle, root, cwd, flags = _native_world(tmp_path, apm_binary_path, scope)
    first = _native(world, cwd, flags, bundle)
    assert first.returncode == 0, _said(first)
    script = root / ".agents" / "plugins" / "rh-pack" / "scripts" / "start.sh"
    assert script.is_file(), _said(first)
    elsewhere = write(world.home.parent / "elsewhere" / "start.sh", "#!/bin/sh\necho mine\n")
    script.unlink()
    os.symlink(elsewhere, script)
    before = _native_state(world)

    planned = _native(world, cwd, flags, bundle, "--dry-run")
    refused = _native(world, cwd, flags, bundle)

    assert (planned.returncode, refused.returncode) == (0, 1), _said(planned) + _said(refused)
    cause = _failures(refused)[0].removeprefix("[x] ")
    assert str(script) in cause, _said(refused)
    assert _said(planned).count("Would fail:") == 1, _said(planned)
    assert f"[!] Would fail: {cause}" in _said(planned), _said(planned)
    assert _native_state(world) == before
    assert elsewhere.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"
    script.unlink()  # the remedy: remove the link, then retry
    retried = _native(world, cwd, flags, bundle)
    assert retried.returncode == 0, _said(retried)
    assert script.is_file() and not script.is_symlink(), _said(retried)
    settled = _native_state(world)
    again = _native(world, cwd, flags, bundle)
    assert again.returncode == 0, _said(again)
    assert _native_state(world) == settled


@pytest.mark.parametrize("case", ["plain-outside-home", "holds-home", "relative"])
def test_a_codex_home_is_decided_alike_by_the_loose_and_the_native_route(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    """-g with CODEX_HOME relocated: the loose route (--target codex) and the native route
    (--target claude,codex) decide that home alike, as main does, and each one's dry run
    agrees with its install: a plain folder outside HOME is accepted; a folder holding HOME
    or a relative path is refused before anything is written (#7186)."""
    outcomes = {}
    routes = (("loose", "codex"), ("native", "claude,codex"), ("declared", "claude,codex"))
    for route, targets in (*routes, ("declared-codex", "codex")):
        world, bundle, root, cwd, flags = _native_world(tmp_path / route, apm_binary_path, "user")
        if route.startswith("declared"):  # the bundle in ~/.apm/apm.yml, -g --target <targets>
            write(
                world.home / ".apm" / "apm.yml",
                "name: user\nversion: 1.0.0\ntargets: [claude, codex]\n"
                f"dependencies:\n  apm:\n    - {bundle}\n",
            )
            flags = (*flags, "--target", targets)
            targets = ""
        if case == "plain-outside-home":
            profile = world.home.parent / "codex-profile"
            profile.mkdir()
            world.env["CODEX_HOME"] = str(profile)
        elif case == "holds-home":
            world.env["CODEX_HOME"] = str(world.home.parent)
        else:
            world.env["CODEX_HOME"] = "codex-profile"
        args = ("install", *flags, *(("--target", targets, str(bundle)) if targets else ()))
        before = _native_state(world)

        planned = world.apm(cwd, *args, "--dry-run")
        assert _native_state(world) == before, _said(planned)
        installed = world.apm(cwd, *args)

        if route.startswith("declared") and installed.returncode:
            # #7294's preview contract: the dry run names the install's refusal once.
            failed = _failures(installed)[0].removeprefix("[x] ")
            cause = " ".join(failed.removeprefix("Error installing dependencies: ").split())
            assert planned.returncode == 0, _said(planned)
            assert _said(planned).count(f"[!] Would fail: {cause}") == 1, (cause, _said(planned))
        else:
            assert planned.returncode == installed.returncode, (_said(planned), _said(installed))
        native = root / ".agents" / "plugins" / "rh-pack" / ".claude-plugin" / "plugin.json"
        if case == "plain-outside-home":
            assert installed.returncode == 0, _said(installed)
            assert any(p.is_file() for p in profile.rglob("*")), _said(installed)
            assert not (world.home / ".codex").exists(), _said(installed)
            assert native.is_file() is (route in ("native", "declared")), _said(installed)
            outcomes[route] = (0, ())
            continue
        assert installed.returncode == 1, _said(installed)
        if not route.startswith("declared"):
            assert _failures(planned)[:1] == _failures(installed)[:1] != [], _said(planned)
        assert _native_state(world) == before, _said(installed)
        outcomes[route] = (1, tuple(_failures(installed)[:1]))
    if case != "plain-outside-home":
        # One owner's cause for every route: the folder it names may differ (the loose route
        # names the hooks folder, the native route the home), the decision does not.
        causes = {
            re.sub(r"Path '[^']*' resolves to '[^']*'", "Path <P>", line).replace(
                str(tmp_path / route), "<W>"
            )
            for route, (_, lines) in outcomes.items()
            for line in lines
        }
        assert len(causes) == 1, outcomes
    assert len({code for code, _ in outcomes.values()}) == 1, outcomes


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
def test_a_user_file_behind_a_linked_hooks_folder_is_planned_as_the_install_keeps_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A differing script the user keeps under a linked hooks/ folder is not listed as a write."""
    world, bundle = _world(tmp_path, apm_binary_path, "codex")
    profile = world.isolated.root / "codex-profile"
    profile.mkdir()
    world.env["CODEX_HOME"] = str(profile)
    kept = world.isolated.root / "dotfiles" / "codex-hooks"
    mine = write(kept / "hookpkg" / "hooks" / "scripts" / "x.sh", "#!/bin/sh\necho mine\n")
    try:
        os.symlink(kept, profile / "hooks")
    except OSError:
        pytest.skip("this platform does not create links here")
    before = _state(world)

    planned = _apm(world, "install", "-g", str(bundle), "--dry-run", expect=None)
    assert _state(world) == before, evidence(planned)
    installed = _apm(world, "install", "-g", str(bundle), expect=None)

    assert (planned.returncode, installed.returncode) == (0, 0), evidence(installed)
    assert mine.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"
    script = profile / "hooks" / "hookpkg" / "hooks" / "scripts" / "x.sh"
    assert script not in _listed(planned.stdout), evidence(planned)


def _reads_can_be_denied() -> bool:
    """Whether a mode-000 file is unreadable here (not as root, not on Windows)."""
    return hasattr(os, "geteuid") and os.geteuid() != 0


@pytest.mark.skipif(not _reads_can_be_denied(), reason="needs a non-root POSIX user")
@pytest.mark.parametrize("force", [False, True], ids=["kept", "force"])
@pytest.mark.parametrize("root", ["relocated", "home", "linked", "project", "project-empty"])
def test_an_unreadable_user_file_at_a_hook_script_path_is_planned_as_the_install_keeps_it(
    tmp_path: Path, apm_binary_path: Path, root: str, force: bool
) -> None:
    """A user file APM cannot read where a hook script goes (``linked``: under a hooks/
    folder linked to the user's own folder; ``project``: at project scope). The install
    keeps it, and the dry run plans the same: rc 0, the file not listed, listed ==
    written. With --force the install must back it up and fails (rc 1, nothing
    written); the dry run fails with the same error."""
    # project-empty: the bundle's script is empty, as an empty stand-in for the file is.
    world, bundle = _world(
        tmp_path, apm_binary_path, "codex", script="" if root == "project-empty" else None
    )
    scope: tuple[str, ...] = ("-g",)
    base = world.isolated.home
    if root.startswith("project"):
        scope, base = (), world.isolated.work_root
        user = load_yaml(world.isolated.home / ".apm" / "apm.yml")
        project = {"name": "proj", "version": "0.1.0", "targets": ["codex"]}
        dump_yaml({**project, "executables": user["executables"]}, base / "apm.yml")
        world.env["APM_POLICY_SOURCE"] = str(world.isolated.work_root / "org-policy.yml")
        profile = base / ".codex"
    elif root == "home":
        profile = world.isolated.home / ".codex"
        world.env.pop("CODEX_HOME", None)
    else:
        profile = world.isolated.root / "codex-profile"
        world.env["CODEX_HOME"] = str(profile)
    profile.mkdir(exist_ok=True)
    hooks = profile / "hooks"
    if root == "linked":
        hooks = world.isolated.root / "dotfiles" / "codex-hooks"
        hooks.mkdir(parents=True)
        os.symlink(hooks, profile / "hooks")
    mine = write(hooks / "hookpkg" / "hooks" / "scripts" / "x.sh", "#!/bin/sh\necho mine\n")
    flags = (*scope, str(bundle), *(("--force",) if force else ()))
    before = _state(world)  # read while readable: the snapshot hashes every file

    mine.chmod(0o000)
    planned = _apm(world, "install", *flags, "--dry-run", expect=None)
    mine.chmod(0o644)
    assert _state(world) == before, evidence(planned)
    mine.chmod(0o000)
    installed = _apm(world, "install", *flags, expect=None)
    mine.chmod(0o644)

    assert mine.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"
    project_state = ("apm.lock.yaml", ".apm-local/", "apm_modules/")
    apm_state = (*_apm_state(world), *(f"{_rel(world, base)}/{p}" for p in project_state))
    written = {
        world.isolated.root / c
        for c in _changed(before, _state(world))
        if not _under(c, apm_state) and (world.isolated.root / c).is_file()
    }
    if force:
        assert (planned.returncode, installed.returncode) == (1, 1), evidence(planned)
        assert _errors(planned) == _errors(installed) != [], (
            f"{evidence(planned)}\n{evidence(installed)}"
        )
        assert written == set(), evidence(installed)
        return
    assert (planned.returncode, installed.returncode) == (0, 0), (
        f"{evidence(planned)}\n{evidence(installed)}"
    )
    listed = {p if p.is_absolute() else base / p for p in _listed(planned.stdout)}
    script = profile / "hooks" / "hookpkg" / "hooks" / "scripts" / "x.sh"
    assert not {mine, script} & listed, evidence(planned)
    assert listed == written, f"{evidence(planned)}\n{evidence(installed)}"


def _plain_package(world) -> Path:
    """A local APM package with a skill, an agent and a prompt and no hook: nothing the
    hook containment decides. Skills go to the shared skills root on some harnesses, so
    the agent and the prompt are what reach each harness's own home."""
    package = world.work / "rh-plugin"
    write(package / "apm.yml", "name: rh-plugin\nversion: 1.0.0\n")
    write(
        package / ".apm" / "skills" / "rh-skill" / "SKILL.md",
        "---\nname: rh-skill\ndescription: d\n---\nReply.\n",
    )
    write(
        package / ".apm" / "agents" / "rh-agent.agent.md",
        "---\nname: rh-agent\ndescription: d\n---\nHelp.\n",
    )
    write(package / ".apm" / "prompts" / "rh-prompt.prompt.md", "---\ndescription: d\n---\nGo.\n")
    return package


def _relocated_home(world, harness: str) -> Path:
    """*harness*'s home moved by its own variable to a folder outside HOME."""
    variable = USER_ROOT_VARIABLES[harness]
    outside = world.home.parent / f"{harness}-home"
    outside.mkdir()
    world.env[variable.env_var] = str(outside)
    return outside / variable.xdg_subdir if variable.xdg_subdir else outside


@pytest.mark.parametrize("harness", sorted(USER_ROOT_VARIABLES))
def test_a_home_its_variable_moves_outside_home_takes_a_plain_package_as_main_does(
    tmp_path: Path, apm_binary_path: Path, harness: str
) -> None:
    """#7186 regression (VER run spi): every harness whose home a variable relocates takes
    `apm install -g --target <harness> <package>` into that home when it lies outside
    HOME, as main does. The configured home is its own containment base; only a home a
    hook deploys to is judged by the hook containment owner, which accepts a plain folder
    outside HOME. The oracle is derived: a twin world with the home at its default place
    under HOME (unchanged from main) deploys the same files into it and the same shared
    files (``~/.agents`` and the like), and nothing lands in the default home."""
    from tests.integration._claude_plugin_bundle_kit import _World as _KitWorld

    default_dir = USER_ROOT_VARIABLES[harness].default_dir
    twin = _KitWorld(tmp_path / "twin", apm_binary_path)
    twin.env.pop(USER_ROOT_VARIABLES[harness].env_var, None)
    world = _KitWorld(tmp_path / "w", apm_binary_path)
    root = _relocated_home(world, harness)

    twinned = twin.apm(twin.work, "install", "-g", "--target", harness, str(_plain_package(twin)))
    result = world.apm(world.work, "install", "-g", "--target", harness, str(_plain_package(world)))

    said = _said(result)
    assert twinned.returncode == 0, _said(twinned)
    assert result.returncode == 0, said
    assert "outside the allowed base directory" not in said, said
    expected = _file_names(twin.home / default_dir)
    assert expected, _said(twinned)
    assert _file_names(root) == expected, said
    assert not (world.home / default_dir).exists(), said
    shared = _file_names(twin.home, skip=(".apm", default_dir))
    assert _file_names(world.home, skip=(".apm",)) == shared, said


def _file_names(root: Path, skip: tuple[str, ...] = ()) -> set[str]:
    """The files under *root*, by their POSIX path relative to it, minus *skip* subtrees."""
    names = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    return {n for n in names if not any(n == s or n.startswith(f"{s}/") for s in skip)}


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
def test_a_relocated_home_still_refuses_a_write_through_a_link_into_apm_files(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control for the cell above (#7186): a home that is its own containment base still
    refuses a write the -g link policy refuses: its skills folder linked into APM's own
    tree is refused, and nothing is written through the link."""
    from tests.integration._claude_plugin_bundle_kit import _World as _KitWorld

    harness = sorted(set(USER_ROOT_VARIABLES) - relocatable_hook_targets())[0]
    world = _KitWorld(tmp_path / "w", apm_binary_path)
    package = _plain_package(world)
    root = _relocated_home(world, harness)
    inside_apm = world.home / ".apm" / "linked"
    inside_apm.mkdir(parents=True)
    root.mkdir(parents=True, exist_ok=True)
    os.symlink(inside_apm, root / "skills", target_is_directory=True)

    result = world.apm(world.work, "install", "-g", "--target", harness, str(package))

    assert result.returncode != 0, _said(result)
    assert list(inside_apm.iterdir()) == [], _said(result)
