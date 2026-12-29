"""APMLifecycle: retiring a local bundle never deletes an edited per-file hook config (#5667).

PROMISE: P-OWN-local-bundle-hook-trust, P-LAW-ownership.preserve_unowned -- a
per-file hook config (Copilot's ``.github/hooks/<bundle>.json``) is removed on
retirement only while its bytes match the hash the lockfile records for it.
A reinstall whose bundle ships no hooks keeps an edited config with its claim
and names it once (exit 0); ``apm uninstall`` of the bundle refuses before any
change (exit 1); a trust revocation moves an edited config aside, byte-identical
and not executable, into the project's ``.apm/disabled-hooks/`` and names it,
so it never runs and is never deleted (source: #5667 apm-scope:v1 record v2).
CELL: OP=install|uninstall SRC=local-bundle PRIM=hooks(per-file) SCOPE=project
TGT=copilot CHANGE=edited|unedited GATE=approved|revoked
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    skill_md,
    tree_bytes,
    write,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-OWN-local-bundle-hook-trust",
        "P-LAW-ownership.preserve_unowned",
        "P-INV-I1",
        "P-INV-I4",
        "P-INV-I7",
    ),
]

_EDIT = "\n"  # a trailing newline: the user's bytes, still a valid hook config
# A drive letter in the recorded path once saved the file in place on Windows (#7838).
_COPILOT_HOME = pytest.param("copilot-home", marks=pytest.mark.windows_compat)


def _producer(world: MarketplacePackWorld) -> Path:
    root = world.isolated.work_root / "hookpkg"
    write(
        root / "apm.yml",
        "name: hookpkg\nversion: 1.0.0\ndescription: h\nlicense: MIT\ntargets: [copilot]\n"
        "dependencies:\n  apm: []\n",
    )
    write(root / ".apm" / "skills" / "hs" / "SKILL.md", skill_md("hs"))
    hook = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
            ]
        }
    }
    write(root / ".apm" / "hooks" / "hooks.json", json.dumps(hook))
    write(root / ".apm" / "hooks" / "scripts" / "x.sh", "#!/bin/sh\necho h\n").chmod(0o755)
    return root


def _pack(world: MarketplacePackWorld, producer: Path, tmp_path: Path, version: str):
    manifest = re.sub(r"version: \S+", f"version: {version}", (producer / "apm.yml").read_text())
    write(producer / "apm.yml", manifest)
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / f"hookpkg-{version}"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    return bundle, key


def _allow(project: Path, *keys: str) -> None:
    manifest = load_yaml(project / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True} for key in keys}}
    dump_yaml(manifest, project / "apm.yml")


def _installed(world: MarketplacePackWorld, tmp_path: Path, name: str):
    """An approved Copilot consumer of the hooked bundle: (consumer, producer, bundle, key)."""
    producer = _producer(world)
    bundle, key = _pack(world, producer, tmp_path, "1.0.0")
    consumer = world.consumer(name, targets=("copilot",))
    _allow(consumer, key)
    world.apm(consumer, "install", str(bundle))
    return consumer, producer, bundle, key


def _config(project: Path) -> Path:
    (path,) = (project / ".github" / "hooks").glob("*.json")
    return path


def _rel(project: Path, path: Path) -> str:
    return path.relative_to(project).as_posix()


def _claims(world: MarketplacePackWorld, project: Path) -> list[str]:
    return sorted(
        p for p in world.lock(project).get("local_deployed_files") or [] if "/hooks/" in p
    )


def _squeezed(result) -> str:
    """The command's output with wrapping undone (a long [!] line may wrap)."""
    return " ".join(output(result).split())


def _named(text: str, lead: str) -> int:
    """How many [!] lines (optionally package-prefixed) start with *lead*."""
    return len(re.findall(r"\[!\] (?:\[[^\]]+\] )?" + re.escape(lead), text))


def _strip_hash(world: MarketplacePackWorld, project: Path, rel: str) -> None:
    """A lock with no recorded hash for *rel* (an APM older than #3994 wrote none)."""
    lock_path = project / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    assert lock["local_deployed_file_hashes"].pop(rel, None), "no hash to strip"
    for row in lock.get("deployments") or []:
        if row.get("value") == rel:
            row.pop("content_hash", None)
    dump_yaml(lock, lock_path)
    assert rel not in world.lock(project)["local_deployed_file_hashes"]


def _asides(project: Path) -> list[Path]:
    root = project / ".apm" / "disabled-hooks"
    return sorted(root.rglob("*.disabled")) if root.is_dir() else []


def _scripts(project: Path) -> list[Path]:
    hooks = project / ".github" / "hooks"
    return sorted(hooks.rglob("x.sh")) if hooks.is_dir() else []


@pytest.mark.parametrize("change", ["edited", "unedited", "hashless", "hashless-edited"])
def test_reinstall_without_hooks_keeps_an_edited_config(
    tmp_path: Path, apm_binary_path: Path, change: str
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, producer, _bundle, _key = _installed(world, tmp_path, "drop")
    config = _config(consumer)
    rel = _rel(consumer, config)
    assert rel in _claims(world, consumer)
    assert _scripts(consumer), "the bundle's script did not deploy"
    if change in ("edited", "hashless-edited"):
        config.write_bytes(config.read_bytes() + _EDIT.encode())
    if change.startswith("hashless"):
        _strip_hash(world, consumer, rel)
    edited = config.read_bytes()

    shutil.rmtree(producer / ".apm" / "hooks")
    hookless, _ = _pack(world, producer, tmp_path, "1.0.1")
    text = _squeezed(world.apm(consumer, "install", str(hookless)))

    if change == "edited":
        assert config.read_bytes() == edited, "the edited config was not kept byte-identical"
        assert _named(text, f"Kept hook config {rel} ") == 1, text
        assert text.count(f"Kept hook config {rel} ") == 1, text
        assert "remove it yourself if you no longer need it" in text, text
        assert rel in _claims(world, consumer), "the kept config lost its claim"
        # The config and the script it runs stay together.
        assert _scripts(consumer), "a kept config runs a deleted script"
    elif change.startswith("hashless"):
        # R156: no recorded hash and no recorded source to re-render: never kept
        # active, never deleted; moved aside, inactive and byte-identical.
        assert not config.exists(), "a hash-less config stayed active"
        (aside,) = _asides(consumer)
        assert aside.read_bytes() == edited, "the moved-aside bytes differ"
        if sys.platform != "win32":
            assert aside.stat().st_mode & 0o111 == 0, "the moved-aside copy is executable"
        assert _named(text, f"Moved hook config {rel} ") == 1, text
        # R156a: the line says why (no recorded hash), never that the user edited it.
        assert "no recorded hash proves it unedited" in text, text
        assert "you edited it" not in text, text
        shown = _rel(consumer, aside)
        assert "If you still need it, reinstall a version of local bundle " in text, text
        assert f"ships its hooks ('apm install <bundle>'), then copy {shown} back to {rel}." in (
            text
        ), text
        assert f"Delete {shown} once you have reviewed it" in text, text
        assert rel not in _claims(world, consumer)
        assert not _scripts(consumer), "the dropped bundle's script stayed"
    else:
        assert not config.exists(), "an unedited config was not retired"
        assert "Kept hook config" not in text, text
        assert rel not in _claims(world, consumer)
        assert not _scripts(consumer)
    # I2: a rerun changes nothing and names the kept config again, once (R134).
    before = tree_bytes(consumer)
    again = _squeezed(world.apm(consumer, "install", str(hookless)))
    assert tree_bytes(consumer) == before
    assert again.count(f"Kept hook config {rel} ") == (1 if change == "edited" else 0), again
    assert "Moved hook config" not in again, again


@pytest.mark.parametrize("change", ["edited", "hashless"])
def test_uninstall_refuses_an_edited_config(
    tmp_path: Path, apm_binary_path: Path, change: str
) -> None:
    """Regression guard, not red-first: #5602's preflight already refuses (R94b)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _producer, bundle, _key = _installed(world, tmp_path, "uninstall")
    config = _config(consumer)
    rel = _rel(consumer, config)
    if change == "edited":
        config.write_bytes(config.read_bytes() + _EDIT.encode())
    else:
        _strip_hash(world, consumer, rel)
    edited = config.read_bytes()
    before = tree_bytes(consumer)

    refused = world.apm(consumer, "uninstall", str(bundle), expect=None)

    text = _squeezed(refused)
    assert refused.returncode == 1, text
    assert config.read_bytes() == edited, "the refused uninstall changed the config"
    assert tree_bytes(consumer) == before, "the refused uninstall changed files"
    assert text.count(rel) == 1, text
    # R94b: the owner's refusal line, and its remedy once.
    assert text.count(f"Cannot remove hook file {rel}: ") == 1, text
    assert text.count("Restore or delete each hook entry or file named above") == 1, text


@pytest.mark.parametrize("change", ["edited", "unedited", "hashless"])
def test_revocation_moves_an_edited_config_aside(
    tmp_path: Path, apm_binary_path: Path, change: str
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _producer, bundle, key = _installed(world, tmp_path, "revoke")
    config = _config(consumer)
    rel = _rel(consumer, config)
    shipped = config.read_bytes()
    if change == "edited":
        config.write_bytes(shipped + _EDIT.encode())
    if change == "hashless":
        _strip_hash(world, consumer, rel)
    edited = config.read_bytes()

    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}  # revoke the approval
    dump_yaml(manifest, consumer / "apm.yml")
    text = _squeezed(world.apm(consumer, "install"))

    # Gate monotonicity: the config no longer runs from its active path.
    assert not config.exists(), "a revoked config is still active"
    asides = _asides(consumer)
    if change in ("edited", "hashless"):
        (aside,) = asides
        assert aside.read_bytes() == edited, "the moved-aside bytes differ"
        assert aside.name == f"{config.name}.disabled"
        assert aside.parent.as_posix().endswith(Path(rel).parent.as_posix())
        if sys.platform != "win32":
            assert aside.stat().st_mode & 0o111 == 0, "the moved-aside copy is executable"
        assert _named(text, f"Moved hook config {rel} ") == 1, text
        assert text.count(f"Moved hook config {rel} ") == 1, text
        assert _rel(consumer, aside) in text, text
        assert "approve the bundle again" in text, text
        assert f"Delete {_rel(consumer, aside)} once you have reviewed it" in text, text
        assert "you edited it" not in text, text
    else:
        assert asides == [], "an unedited config was moved aside instead of retired"
        assert "Moved hook config" not in text, text
    assert rel not in _claims(world, consumer)

    # Re-approve and reinstall: the bundle's config deploys again, as shipped.
    _allow(consumer, key)
    reinstalled = world.apm(consumer, "install", str(bundle))
    assert reinstalled.returncode == 0, output(reinstalled)
    assert _config(consumer).read_bytes() == shipped
    assert rel in _claims(world, consumer)
    if change != "edited":
        return

    # Edit and revoke again: a second, new aside; the first is never overwritten.
    (first,) = asides
    _config(consumer).write_bytes(shipped + (_EDIT * 2).encode())
    dump_yaml(manifest, consumer / "apm.yml")
    again = _squeezed(world.apm(consumer, "install"))
    assert not config.exists(), "the re-revoked config is still active"
    assert first.read_bytes() == edited, "the first aside changed"
    (second,) = [aside for aside in _asides(consumer) if aside != first]
    assert second.read_bytes() == shipped + (_EDIT * 2).encode()
    assert _named(again, f"Moved hook config {rel} ") == 1, again
    assert _rel(consumer, second) in again and _rel(consumer, first) not in again, again


def _respell(sidecar: Path, rel: str, spelled: str) -> None:
    """A legacy approval record naming one config in two spellings."""
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    (files,) = [
        record[name]
        for records in data.values()
        if isinstance(records, list)
        for record in records
        if isinstance(record, dict)
        for name in record
        if isinstance(record[name], list) and rel in record[name]
    ]
    files.append(spelled)
    sidecar.write_text(json.dumps(data), encoding="utf-8")


def _spellings(sidecar: Path, config: Path) -> list[str]:
    """Every spelling of *config* the per-file approval records name."""
    if not sidecar.is_file():
        return []
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    return [
        value
        for records in data.values()
        if isinstance(records, list)
        for record in records
        if isinstance(record, dict)
        for files in record.values()
        if isinstance(files, list)
        for value in files
        if isinstance(value, str) and value.endswith(config.name)
    ]


def test_a_config_recorded_in_two_spellings_moves_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Each file is acted on once, by its canonical path (a legacy record may spell
    one config relative and absolute): one move, exit 0, named once."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _producer, _bundle, _key = _installed(world, tmp_path, "two-spellings")
    config = _config(consumer)
    rel = _rel(consumer, config)
    _respell(consumer / ".github" / "apm-hooks.json", rel, (consumer / "." / rel).as_posix())
    config.write_bytes(config.read_bytes() + _EDIT.encode())
    edited = config.read_bytes()
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")

    result = world.apm(consumer, "install", expect=None)

    text = _squeezed(result)
    assert result.returncode == 0, text
    assert "Could not retire" not in text, text
    assert not config.exists(), "a revoked config is still active"
    (aside,) = _asides(consumer)
    assert aside.read_bytes() == edited
    assert _named(text, f"Moved hook config {rel} ") == 1, text


def test_a_retired_config_settles_every_lock_spelling_of_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The lock may name one config in two spellings (slash and backslash): the
    revocation moves it once and drops the claim in both spellings (R186b)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _producer, _bundle, _key = _installed(world, tmp_path, "lock-spellings")
    config = _config(consumer)
    rel = _rel(consumer, config)
    spelled = rel.replace("/", "\\")
    lock_path = consumer / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    lock["local_deployed_files"] = [*lock["local_deployed_files"], spelled]
    dump_yaml(lock, lock_path)
    config.write_bytes(config.read_bytes() + _EDIT.encode())
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")

    result = world.apm(consumer, "install", expect=None)

    text = _squeezed(result)
    assert result.returncode == 0, text
    assert "Could not retire" not in text, text
    assert "incomplete" not in text, text
    assert _named(text, f"Moved hook config {rel} ") == 1, text
    assert len(_asides(consumer)) == 1
    after = load_yaml(lock_path)
    claims = after.get("local_deployed_files") or []
    assert rel not in claims and spelled not in claims, claims
    rows = [row.get("value") for row in after.get("deployments") or []]
    assert rel not in rows and spelled not in rows, rows


def test_user_scope_revocation_with_apm_home_at_home(tmp_path: Path, apm_binary_path: Path) -> None:
    """-g with APM_HOME == HOME (R132r): the aside lands in $APM_HOME/disabled-hooks,
    once, exit 0; nothing of the bundle stays active; the rerun is silent (I2)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world)
    bundle, key = _pack(world, producer, tmp_path, "1.0.0")
    home, cwd = world.isolated.home, world.isolated.work_root
    world.env = {**world.env, "APM_HOME": str(home)}
    write(home / "apm.yml", "name: user\nversion: 0.1.0\ntargets: [copilot]\n")
    _allow(home, key)
    world.apm(cwd, "install", "-g", str(bundle))
    hooks_root = home / ".copilot" / "hooks"
    (config,) = hooks_root.glob("*.json")
    rel = _rel(home, config)
    # Each store records the config in one spelling: the lock row deploy-relative,
    # the -g approval record absolute (by design); the state joins them by path.
    sidecar = home / ".copilot" / "apm-hooks.json"
    assert _spellings(sidecar, config) == [config.as_posix()]
    assert config.as_posix() not in _claims(world, home)
    assert _claims(world, home).count(rel) == 1
    config.write_bytes(config.read_bytes() + _EDIT.encode())
    edited = config.read_bytes()
    manifest = load_yaml(home / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, home / "apm.yml")

    result = world.apm(cwd, "install", "-g", expect=None)

    text = _squeezed(result)
    assert result.returncode == 0, text
    assert "Could not retire" not in text, text
    assert sorted(hooks_root.glob("*.json")) == [], "a revoked config is still active"
    assert not any(hooks_root.rglob("x.sh")), "the bundle's script is still deployed"
    (aside,) = sorted((home / "disabled-hooks").rglob("*.disabled"))
    assert aside.read_bytes() == edited
    assert not (home / ".apm" / "disabled-hooks").exists(), "the aside left $APM_HOME"
    assert _named(text, f"Moved hook config {rel} ") == 1, text
    # Two different remedies name the bundle's -g reinstall (#7365): restoring the moved
    # config and keeping the retired hooks; never one line twice (I9), never the
    # project form at user scope.
    bundle_hints = re.findall(r"[^.]*'apm install -g <bundle>'[^.]*\.", text)
    assert len(bundle_hints) == 2 and len(set(bundle_hints)) == 2, bundle_hints
    assert "'apm install <bundle>'" not in text, text
    assert _spellings(sidecar, config) == [], "the revoked config kept its approval record"
    assert rel not in _claims(world, home), "the revoked config kept its lock claim"
    before = tree_bytes(home / ".copilot")
    rerun = _squeezed(world.apm(cwd, "install", "-g"))
    assert "Moved hook config" not in rerun, rerun
    assert tree_bytes(home / ".copilot") == before, "the converged rerun changed files"


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged directory symlink")
def test_move_aside_refuses_a_linked_apm_directory(tmp_path: Path, apm_binary_path: Path) -> None:
    """The move-aside destination never crosses a link (#5174): a linked .apm refuses."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, producer, _bundle, _key = _installed(world, tmp_path, "linked-state")
    config = _config(consumer)
    rel = _rel(consumer, config)
    _strip_hash(world, consumer, rel)
    shipped = config.read_bytes()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    shutil.rmtree(consumer / ".apm", ignore_errors=True)
    (consumer / ".apm").symlink_to(outside, target_is_directory=True)

    shutil.rmtree(producer / ".apm" / "hooks")
    hookless, _ = _pack(world, producer, tmp_path, "1.0.1")
    result = world.apm(consumer, "install", str(hookless), expect=None)

    text = _squeezed(result)
    assert result.returncode == 1, text
    assert text.count(f"Cannot move hook config {rel} aside") == 1, text
    assert "symlinked path component: .apm" in text, text
    assert config.read_bytes() == shipped, "the config moved or changed"
    assert list(outside.iterdir()) == [], "a file was written through the link"
    assert rel in _claims(world, consumer), "the unmoved config lost its claim"


def test_hookless_reinstall_after_withdrawn_approval_moves_an_edited_config_aside(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Gate monotonicity (#5667, R168, I4): withdrawing the approval and then explicitly
    installing a hookless version leaves nothing of the bundle's hooks active; an
    edited config is moved aside, never kept running. The explicit install runs the
    scope-wide re-check, so it retires every local bundle trust no longer admits."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, producer, _bundle, _key = _installed(world, tmp_path, "withdrawn")
    config = _config(consumer)
    rel = _rel(consumer, config)
    assert _scripts(consumer), "the bundle's script did not deploy"
    config.write_bytes(config.read_bytes() + _EDIT.encode())
    edited = config.read_bytes()
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}  # withdraw the approval, no command in between
    dump_yaml(manifest, consumer / "apm.yml")

    shutil.rmtree(producer / ".apm" / "hooks")
    hookless, _ = _pack(world, producer, tmp_path, "1.0.1")
    result = world.apm(consumer, "install", str(hookless))

    text = _squeezed(result)
    assert result.returncode == 0, text
    # Nothing of the withdrawn bundle can run: no active config, no script.
    hooks_dir = consumer / ".github" / "hooks"
    active = sorted(hooks_dir.glob("*.json")) if hooks_dir.is_dir() else []
    assert active == [], f"a hook config of a withdrawn approval stayed active: {active}"
    assert _scripts(consumer) == [], "the withdrawn bundle's script stayed"
    # Nothing left anywhere under the hooks root runs the bundle's script.
    leftover = [p for p in hooks_dir.rglob("*") if p.is_file()] if hooks_dir.is_dir() else []
    assert not any("x.sh" in p.read_text(encoding="utf-8", errors="ignore") for p in leftover)
    (aside,) = _asides(consumer)
    assert aside.read_bytes() == edited, "the moved-aside bytes differ"
    if sys.platform != "win32":
        assert aside.stat().st_mode & 0o111 == 0, "the moved-aside copy is executable"
    assert _named(text, f"Moved hook config {rel} ") == 1, text
    assert text.count(f"Moved hook config {rel} ") == 1, text
    assert f"Delete {_rel(consumer, aside)} once you have reviewed it" in text, text
    assert "Kept hook config" not in text, text
    assert rel not in _claims(world, consumer)
    # I2: a rerun moves nothing more and names nothing.
    before = tree_bytes(consumer)
    again = world.apm(consumer, "install", str(hookless))
    assert again.returncode == 0, output(again)
    assert tree_bytes(consumer) == before
    assert "Moved hook config" not in _squeezed(again)
    # Step 9: the printed remedy, executed: delete the reviewed aside, rerun, converged.
    aside.unlink()
    after = world.apm(consumer, "install", str(hookless))
    assert after.returncode == 0, output(after)
    assert _asides(consumer) == [] and not config.exists()
    assert "Moved hook config" not in _squeezed(after)


def test_explicit_bundle_install_refuses_an_unparsable_scope_manifest(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The explicit-bundle re-check reads the scope manifest: an unparsable one is ONE
    named refusal with its fix, before policy discovery reads it and before any write;
    never a raw logger line or a traceback. The fix, executed, installs."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _producer, bundle, _key = _installed(world, tmp_path, "bad-manifest")
    good = (consumer / "apm.yml").read_bytes()
    (consumer / "apm.yml").write_text("name: [unclosed\n", encoding="utf-8")
    before = tree_bytes(consumer)

    result = world.apm(consumer, "install", str(bundle), expect=None)

    text = _squeezed(result)
    assert result.returncode == 1, text
    assert text.count("Failed to parse") == 1, text
    refusal = r"\[x\] Failed to parse \S*apm\.yml: .*?\. Fix it, then rerun the install\."
    assert len(re.findall(refusal, text)) == 1, text
    for raw in ("WARNING", "Malformed YAML", "Error installing dependencies", "Traceback"):
        assert raw not in text, text
    assert tree_bytes(consumer) == before, "the refused install changed files"

    # Step 9: the fix, executed: a parsable manifest installs again.
    (consumer / "apm.yml").write_bytes(good)
    fixed = world.apm(consumer, "install", str(bundle), expect=None)
    assert fixed.returncode == 0, output(fixed)


@pytest.mark.parametrize(
    "content",
    [pytest.param(b"name: [unclosed\n", id="yaml"), pytest.param(b"name: \xff\xfe\n", id="utf8")],
)
def test_plain_install_refuses_an_unparsable_manifest_once(
    tmp_path: Path, apm_binary_path: Path, content: bytes
) -> None:
    """The install entry's raw manifest read is quiet (I9): a plain install of an
    unparsable apm.yml (bad YAML or bad UTF-8) is one named [x] refusal, never a raw
    logger line."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer = world.consumer("plain-bad-manifest", targets=("copilot",))
    (consumer / "apm.yml").write_bytes(content)
    before = tree_bytes(consumer)

    result = world.apm(consumer, "install", expect=None)

    text = _squeezed(result)
    assert result.returncode == 1, text
    assert len(re.findall(r"\[x\] Failed to parse \S*apm\.yml", text)) == 1, text
    for raw in ("WARNING apm_cli", "Malformed YAML", "Cannot decode", "Traceback"):
        assert raw not in text, text
    assert tree_bytes(consumer) == before, "the refused install changed files"


def _withdrawn_edit(world: MarketplacePackWorld, tmp_path: Path, name: str):
    """An approved consumer whose bundle config the user edited, then withdrew the grant."""
    consumer, producer, bundle, _key = _installed(world, tmp_path, name)
    config = _config(consumer)
    config.write_bytes(config.read_bytes() + _EDIT.encode())
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    return consumer, producer, bundle, config


def test_a_rejected_bundle_invocation_changes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Validate first, then mutate: a bundle install refused for its flags leaves the
    withdrawn bundle's config in place, unmoved; the next valid command moves it."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _producer, bundle, config = _withdrawn_edit(world, tmp_path, "rejected-flag")
    before = tree_bytes(consumer)

    result = world.apm(consumer, "install", str(bundle), "--update", expect=None)

    text = _squeezed(result)
    assert result.returncode == 2, text
    assert text.count("not valid with a local bundle install") == 1, text
    assert "Moved hook config" not in text, text
    assert tree_bytes(consumer) == before, "the refused install changed files"
    assert _asides(consumer) == [] and config.exists()

    # The next valid command re-checks the scope and moves the edited config aside.
    valid = world.apm(consumer, "install", expect=None)
    valid_text = _squeezed(valid)
    assert valid.returncode == 0, valid_text
    assert not config.exists() and len(_asides(consumer)) == 1, valid_text
    assert _named(valid_text, f"Moved hook config {_rel(consumer, config)} ") == 1, valid_text


def _changed(before: dict[str, bytes], after: dict[str, bytes]) -> set[str]:
    return {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}


@pytest.mark.parametrize("change", ["denied", "withdrawn"])
def test_a_scope_without_a_manifest_is_rechecked(
    tmp_path: Path, apm_binary_path: Path, change: str
) -> None:
    """Local bundles create no manifest, so the scope's gate comes from the user layer.

    [denied]: a user-level deny turns the gate on, and the explicit (hookless) reinstall
    re-checks the scope: the edited config moves aside and nothing else of it stays (I4).
    [withdrawn]: emptying the user allow list leaves no layer opting into the gate
    (``build_exec_trust_context``: a project block, a user deny or org policy), so trust
    admits every hook, as it did at install; the config stays, byte-identical, unnamed.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world)
    bundle, key = _pack(world, producer, tmp_path, "1.0.0")
    consumer = world.consumer("no-manifest", targets=("copilot",))
    (consumer / "apm.yml").unlink()
    user_config = Path(world.env["APM_HOME"]) / "config.json"
    user_config.write_text(json.dumps({"executables": {"allow": {key: {"hooks": True}}}}))
    world.apm(consumer, "install", str(bundle))
    config = _config(consumer)
    config.write_bytes(config.read_bytes() + _EDIT.encode())
    edited = config.read_bytes()
    deny = {key: {"hooks": True}} if change == "denied" else {}
    user_config.write_text(json.dumps({"executables": {"allow": {}, "deny": deny}}))
    (consumer / "apm.yml").unlink(missing_ok=True)  # the scope holds no manifest
    shutil.rmtree(producer / ".apm" / "hooks")
    hookless, _ = _pack(world, producer, tmp_path, "1.0.1")
    before = tree_bytes(consumer)

    result = world.apm(consumer, "install", str(hookless), expect=None)

    text = _squeezed(result)
    assert result.returncode == 0, text
    after = tree_bytes(consumer)
    rel = _rel(consumer, config)
    if change == "withdrawn":
        assert config.read_bytes() == edited, "a config trust still admits changed"
        assert _asides(consumer) == []
        for claim in ("Moved hook config", "no longer admitted", "Retired hooks"):
            assert claim not in text, text
        return
    assert not config.exists(), "a config of a denied grant stayed active"
    (aside,) = _asides(consumer)
    assert aside.read_bytes() == edited
    assert _named(text, f"Moved hook config {rel} ") == 1, text
    # The full state diff, exactly: the config became the aside; the bundle's own
    # retirement (its scripts, its approval record) and the lock that records it; and
    # the scope manifest the bundle install bootstraps. Every other path is unchanged.
    scripts = {path for path in before if path.startswith(".github/hooks/scripts/")}
    assert scripts, "the bundle's script was not deployed"
    expected = {rel, _rel(consumer, aside), "apm.yml", "apm.lock.yaml", ".github/apm-hooks.json"}
    if change == "denied":
        # The reinstall keeps where the keyless bundle was installed from in the
        # scope's local state, never in apm_modules/ (#7243, #7261, #7294).
        expected.add(".apm-local/local-bundle-sources.json")
    assert _changed(before, after) == expected | scripts, _changed(before, after)
    assert not scripts & after.keys(), "a retired script stayed"


@pytest.mark.parametrize("destination", ["empty", "unrelated-manifest"])
def test_an_install_into_another_root_rechecks_the_source_grants(
    tmp_path: Path, apm_binary_path: Path, destination: str
) -> None:
    """With --root, the re-check reads the grants the bundle handler reads (the source
    manifest): on a hookless reinstall, an empty destination, or one whose own unrelated
    manifest still grants the bundle, has the withdrawn bundle's edited config moved aside."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world)
    bundle, key = _pack(world, producer, tmp_path, "1.0.0")
    source = world.consumer("rooted-source", targets=("copilot",))
    _allow(source, key)
    dest = world.isolated.work_root / "rooted-dest"
    (dest / ".github").mkdir(parents=True)
    if destination == "unrelated-manifest":
        write(dest / "apm.yml", "name: dest\nversion: 0.1.0\ntargets: [copilot]\n")
        _allow(dest, key)
    world.apm(source, "install", "--root", str(dest), str(bundle))
    (config,) = (dest / ".github" / "hooks").glob("*.json")
    config.write_bytes(config.read_bytes() + _EDIT.encode())
    edited = config.read_bytes()
    manifest = load_yaml(source / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, source / "apm.yml")
    shutil.rmtree(producer / ".apm" / "hooks")
    hookless, _ = _pack(world, producer, tmp_path, "1.0.1")

    result = world.apm(source, "install", "--root", str(dest), str(hookless), expect=None)

    text = _squeezed(result)
    assert result.returncode == 0, text
    assert not config.exists(), "the destination kept a withdrawn bundle's config active"
    (aside,) = _asides(dest)
    assert aside.read_bytes() == edited
    assert _named(text, f"Moved hook config {_rel(dest, config)} ") == 1, text


def test_a_refused_archive_install_leaves_no_extraction(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A refused archive install removes its extraction directory (every exit)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world)
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "--archive", "-o", str(tmp_path / "arch"))
    (archive,) = [p for p in (tmp_path / "arch").iterdir() if p.is_file()]
    consumer = world.consumer("archive-refused", targets=("copilot",))
    (consumer / "apm.yml").write_text("name: [unclosed\n", encoding="utf-8")
    temp_root = world.isolated.temp_root
    before = sorted(temp_root.glob("apm-local-bundle-*")) if temp_root.is_dir() else []

    tree = tree_bytes(consumer)

    result = world.apm(consumer, "install", str(archive), expect=None)

    text = _squeezed(result)
    assert result.returncode == 1, text
    assert text.count("Failed to parse") == 1, text
    assert tree_bytes(consumer) == tree, "the refused install changed files"
    after = sorted(temp_root.glob("apm-local-bundle-*")) if temp_root.is_dir() else []
    assert after == before, f"the refused install left its extraction behind: {after}"


_PATHS = [
    pytest.param("explicit", "project", id="explicit-with-hooks-project"),
    pytest.param("hookless", "project", id="explicit-hookless-project"),
    pytest.param("install", "project", id="install-project"),
    pytest.param("update", "project", id="update-project"),
    pytest.param("prune", "project", id="prune-project"),
    pytest.param("explicit", "user", id="explicit-with-hooks-user"),
    pytest.param("hookless", "user", id="explicit-hookless-user"),
    pytest.param("install", "user", id="install-user"),
    pytest.param("update", "user", id="update-user"),
]


@pytest.mark.parametrize(("path", "scope"), _PATHS)
def test_withdrawn_approval_moves_an_edited_config_aside_on_every_path(
    tmp_path: Path, apm_binary_path: Path, path: str, scope: str
) -> None:
    """Gate monotonicity (R168, I4): after the approval is withdrawn, every command
    that re-checks bundle trust leaves nothing of the bundle's hooks active; an edited
    per-file config is moved aside (inactive, byte-identical), its script unregistered."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world)
    bundle, key = _pack(world, producer, tmp_path, "1.0.0")
    user = scope == "user"
    if user:
        manifest_dir = world.isolated.home / ".apm"
        write(manifest_dir / "apm.yml", "name: user\nversion: 0.1.0\ntargets: [copilot]\n")
        deploy_root, cwd, flags = world.isolated.home, world.isolated.work_root, ("-g",)
        hooks_root = deploy_root / ".copilot" / "hooks"
        aside_root = manifest_dir / "disabled-hooks"
    else:
        manifest_dir = world.consumer(f"{path}-{scope}", targets=("copilot",))
        deploy_root, cwd, flags = manifest_dir, manifest_dir, ()
        hooks_root = deploy_root / ".github" / "hooks"
        aside_root = deploy_root / ".apm" / "disabled-hooks"
    _allow(manifest_dir, key)
    world.apm(cwd, "install", *flags, str(bundle))
    (config,) = hooks_root.glob("*.json")
    assert any(hooks_root.rglob("x.sh")), "the bundle's script did not deploy"
    config.write_bytes(config.read_bytes() + _EDIT.encode())
    edited = config.read_bytes()
    manifest = load_yaml(manifest_dir / "apm.yml")
    manifest["executables"] = {}  # withdraw the approval
    dump_yaml(manifest, manifest_dir / "apm.yml")

    if path == "hookless":  # the next version ships no hooks
        shutil.rmtree(producer / ".apm" / "hooks")
        bundle, _ = _pack(world, producer, tmp_path, "1.0.1")
    argv = {
        "explicit": ("install", *flags, str(bundle)),
        "hookless": ("install", *flags, str(bundle)),
        "install": ("install", *flags),
        "update": ("update", *flags),
        "prune": ("prune",),
    }[path]
    result = world.apm(cwd, *argv, expect=None)

    text = _squeezed(result)
    assert result.returncode == 0, text
    assert not config.exists(), "an edited config of a withdrawn approval stayed active"
    active = sorted(hooks_root.glob("*.json")) if hooks_root.is_dir() else []
    assert active == [], active
    assert not any(hooks_root.rglob("x.sh")) if hooks_root.is_dir() else True
    asides = sorted(aside_root.rglob("*.disabled")) if aside_root.is_dir() else []
    assert len(asides) == 1, asides
    assert asides[0].read_bytes() == edited, "the moved-aside bytes differ"
    if sys.platform != "win32":
        assert asides[0].stat().st_mode & 0o111 == 0, "the moved-aside copy is executable"
    assert _named(text, f"Moved hook config {config.relative_to(deploy_root).as_posix()} ") == 1
    assert "Could not retire" not in text, text
    if user:
        assert "'apm install -g <bundle>'" in text, text


def _user_bundle(world: MarketplacePackWorld, tmp_path: Path, root: str):
    """An approved -g Copilot consumer: (producer, bundle key, APM home, config)."""
    producer = _producer(world)
    bundle, key = _pack(world, producer, tmp_path, "1.0.0")
    home = world.isolated.home
    write(home / ".apm" / "apm.yml", "name: user\nversion: 0.1.0\ntargets: [copilot]\n")
    _allow(home / ".apm", key)
    copilot = home / ".copilot"
    if root == "copilot-home":  # absolute, outside HOME (#7229)
        copilot = world.isolated.root / "profiles" / "copilot-profile"
        copilot.mkdir(parents=True)
        world.env = {**world.env, "COPILOT_HOME": str(copilot)}
    world.apm(world.isolated.work_root, "install", "-g", str(bundle))
    (config,) = (copilot / "hooks").glob("*.json")
    return producer, key, home / ".apm", config


@pytest.mark.parametrize("change", ["edited", "unedited", "unhashed"])
@pytest.mark.parametrize("path", ["revoke", "deny", "drop"])
@pytest.mark.parametrize("root", ["default", _COPILOT_HOME])
def test_a_user_scope_config_edit_survives_retirement_under_any_copilot_root(
    tmp_path: Path, apm_binary_path: Path, root: str, path: str, change: str
) -> None:
    """-g with COPILOT_HOME outside HOME keeps the user's edit as ~/.copilot does: a
    drop keeps it in place and names it, a revocation moves it aside under APM's state
    and names it (an approval withdrawn from apm.yml or an ``apm deny``); an unedited
    config is removed on both roots, silently. A config no
    recorded hash proves unedited is moved aside and named on both paths (R156)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer, key, apm_home, config = _user_bundle(world, tmp_path, root)
    home = world.isolated.home
    shown = config.relative_to(home).as_posix() if root == "default" else config.as_posix()
    if change == "edited":
        config.write_bytes(config.read_bytes() + _EDIT.encode())
    elif change == "unhashed":
        _strip_hash(world, apm_home, shown)
    edited = config.read_bytes()
    if path == "revoke":
        manifest = load_yaml(apm_home / "apm.yml")
        manifest["executables"] = {}
        dump_yaml(manifest, apm_home / "apm.yml")
        argv: tuple[str, ...] = ("install", "-g")
    elif path == "deny":
        world.apm(world.isolated.work_root, "deny", key, "-g")
        argv = ("install", "-g")
    else:
        shutil.rmtree(producer / ".apm" / "hooks")
        hookless, _ = _pack(world, producer, tmp_path, "1.0.1")
        argv = ("install", "-g", str(hookless))

    result = world.apm(world.isolated.work_root, *argv, expect=None)

    text = _squeezed(result)
    assert result.returncode == 0, text
    assert "Could not retire" not in text, text
    aside_root = apm_home / "disabled-hooks"
    asides = sorted(aside_root.rglob("*.disabled")) if aside_root.is_dir() else []
    if change == "unedited":
        assert not config.exists(), "an unedited config was not retired"
        assert asides == [], asides
        assert "Kept hook config" not in text and "Moved hook config" not in text, text
    elif path == "drop" and change == "edited":
        assert config.read_bytes() == edited, "the user's edited config was not kept"
        assert asides == [], asides
        assert _named(text, f"Kept hook config {shown} ") == 1, text
        assert "you edited it, so APM did not remove it" in text, text
    else:
        assert not config.exists(), "a retired config is still active"
        (aside,) = asides
        assert aside.read_bytes() == edited, "the user's file was not moved aside intact"
        assert aside.is_relative_to(aside_root), aside
        assert _named(text, f"Moved hook config {shown} ") == 1, text
        assert "Delete " in text and "once you have reviewed it" in text, text
        assert "'apm install -g <bundle>'" in text if path != "drop" else True, text

    again = world.apm(world.isolated.work_root, *argv, expect=None)

    second = _squeezed(again)
    assert again.returncode == 0, second
    assert "Moved hook config" not in second and "Could not retire" not in second, second
    assert (sorted(aside_root.rglob("*.disabled")) if aside_root.is_dir() else []) == asides
    assert config.read_bytes() == edited if config.exists() else True
    # The second install says what the default root says: only a kept edit is named again.
    assert _named(second, f"Kept hook config {shown} ") == (path == "drop" and change == "edited")


def _unhashed_outside_script(tmp_path: Path, apm_binary_path: Path, layout: str):
    """An approved -g bundle whose x.sh lives through ~/.copilot/hooks linked into dotfiles
    (#7289) or under COPILOT_HOME outside HOME (#7229), its lock row with no hash."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    dotfiles = home / "dotfiles" / "copilot-hooks"
    write(dotfiles / "user-own-hooks.txt", "mine\n")
    if layout == "linkhooks":
        (home / ".copilot").mkdir()
        (home / ".copilot" / "hooks").symlink_to(dotfiles)
    else:
        copilot = world.isolated.root / "profiles" / "copilot-profile"
        (copilot / "hooks").mkdir(parents=True)
        world.env = {**world.env, "COPILOT_HOME": str(copilot)}
        dotfiles = copilot / "hooks"
    producer = _producer(world)
    bundle, key = _pack(world, producer, tmp_path, "1.0.0")
    apm_home = home / ".apm"
    write(apm_home / "apm.yml", "name: user\nversion: 0.1.0\ntargets: [copilot]\n")
    _allow(apm_home, key)
    world.apm(world.isolated.work_root, "install", "-g", str(bundle))
    (script,) = dotfiles.rglob("x.sh")
    body = script.read_bytes()
    rows = load_yaml(apm_home / "apm.lock.yaml")["local_deployed_file_hashes"]
    (row,) = [value for value in rows if value.endswith("/x.sh")]
    _strip_hash(world, apm_home, row)
    return world, producer, apm_home, dotfiles, script, body


@pytest.mark.parametrize("layout", ["linkhooks", _COPILOT_HOME])
def test_an_unhashed_script_outside_the_deploy_root_is_moved_aside_on_revocation(
    tmp_path: Path, apm_binary_path: Path, layout: str
) -> None:
    """-g with ~/.copilot/hooks a user link into dotfiles (#7289), or COPILOT_HOME outside
    HOME (#7229): a withdrawn approval moves a bundle script no recorded hash proves
    unedited aside under APM's state and names it; it is never deleted."""
    world, _producer_dir, apm_home, dotfiles, script, body = _unhashed_outside_script(
        tmp_path, apm_binary_path, layout
    )
    home = world.isolated.home
    manifest = load_yaml(apm_home / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, apm_home / "apm.yml")

    result = world.apm(world.isolated.work_root, "install", "-g", expect=None)

    text = _squeezed(result)
    assert result.returncode == 0, text
    assert not script.exists(), "an unproven script of a withdrawn approval stayed active"
    aside_root = apm_home / "disabled-hooks"
    asides = sorted(aside_root.rglob("x.sh.disabled")) if aside_root.is_dir() else []
    assert len(asides) == 1, (asides, text)
    assert asides[0].read_bytes() == body, "the unproven script was not moved aside intact"
    assert _named(text, "Moved hook script ") == 1, text
    assert "x.sh of local bundle 'hookpkg' aside to " in text, text
    assert "'apm install -g <bundle>'" in text, text
    if layout == "linkhooks":
        assert (dotfiles / "user-own-hooks.txt").read_text() == "mine\n"
        assert (home / ".copilot" / "hooks").is_symlink()


@pytest.mark.parametrize("layout", ["linkhooks", "copilot-home"])
def test_an_unhashed_script_outside_the_deploy_root_is_kept_on_a_drop(
    tmp_path: Path, apm_binary_path: Path, layout: str
) -> None:
    """The same unproven script on a drop (a hookless reinstall): it is kept in place
    and named (R94b), never deleted; the user's link and dotfiles stay."""
    world, producer, _apm_home, dotfiles, script, body = _unhashed_outside_script(
        tmp_path, apm_binary_path, layout
    )
    home = world.isolated.home
    shutil.rmtree(producer / ".apm" / "hooks")
    hookless, _ = _pack(world, producer, tmp_path, "1.0.1")

    result = world.apm(world.isolated.work_root, "install", "-g", str(hookless), expect=None)

    text = _squeezed(result)
    assert result.returncode == 0, text
    assert script.read_bytes() == body, "an unproven script was deleted on a drop"
    assert _named(text, "Kept ") == 1, text
    assert "x.sh: " in text and "(local bundle 'hookpkg')" in text, text
    if layout == "linkhooks":
        assert (dotfiles / "user-own-hooks.txt").read_text() == "mine\n"
        assert (home / ".copilot" / "hooks").is_symlink()


_TOOL_FOLDERS = {
    "copilot": "COPILOT_HOME",
    "claude": "CLAUDE_CONFIG_DIR",
    "codex": "CODEX_HOME",
}
_TOOL_FILES = (  # the files of its own that the bundle deploys there
    "copilot/hooks/hookpkg-hooks.json",
    "copilot/hooks/scripts/hookpkg/hooks/scripts/x.sh",
    "claude/hooks/hookpkg/hooks/scripts/x.sh",
    "codex/hooks/hookpkg/hooks/scripts/x.sh",
)


@pytest.fixture(params=["same-drive", "another-drive"])
def tools(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Path]:
    """Where the tool folders go, outside the test's HOME: on its drive or on another one.

    The Windows job has its own temp folder (``RUNNER_TEMP``) on ``D:``, the test's on ``C:``.
    """
    if request.param == "same-drive":
        yield tmp_path / "tools"
        return
    other = Path(os.environ.get("RUNNER_TEMP") or tmp_path)
    if other.drive.lower() == tmp_path.drive.lower():
        pytest.skip("needs a RUNNER_TEMP on another drive than the test's folder")
    with tempfile.TemporaryDirectory(dir=other, ignore_cleanup_errors=True) as folder:
        yield Path(folder).resolve()


@pytest.mark.windows_compat
def test_each_withdrawal_saves_the_edited_files_of_tool_folders_outside_home(
    tmp_path: Path, apm_binary_path: Path, tools: Path
) -> None:
    """-g with COPILOT_HOME, CLAUDE_CONFIG_DIR and CODEX_HOME outside HOME (#7838): a
    withdrawn approval moves each edited config and script to its own new folder under
    APM's state, as with the default folders. It never writes over a file: not the
    user's own ``<file>.disabled``, not a copy an earlier withdrawal saved."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world)
    targets = f"targets: [{', '.join(_TOOL_FOLDERS)}]"
    manifest = (producer / "apm.yml").read_text(encoding="utf-8")
    write(producer / "apm.yml", manifest.replace("targets: [copilot]", targets))
    bundle, key = _pack(world, producer, tmp_path, "1.0.0")
    home, work = world.isolated.home, world.isolated.work_root
    apm_home = home / ".apm"
    aside_root = apm_home / "disabled-hooks"
    write(apm_home / "apm.yml", f"name: user\nversion: 0.1.0\n{targets}\n")
    for folder, variable in _TOOL_FOLDERS.items():
        (tools / folder).mkdir(parents=True)
        world.env = {**world.env, variable: str(tools / folder)}
    files = [tools / name for name in _TOOL_FILES]
    own = [write(path.with_name(f"{path.name}.disabled"), "mine\n") for path in files]
    saved: dict[Path, bytes] = {}

    for number in (1, 2):
        _allow(apm_home, key)
        world.apm(work, "install", "-g", str(bundle))
        for path in files:
            path.write_bytes(path.read_bytes() + _EDIT.encode() * number)
        edited = {path: path.read_bytes() for path in files}
        withdrawn = load_yaml(apm_home / "apm.yml")
        withdrawn["executables"] = {}
        dump_yaml(withdrawn, apm_home / "apm.yml")

        result = world.apm(work, "install", "-g", expect=None)

        text = _squeezed(result)
        assert result.returncode == 0, text
        assert result.stdout.isascii() and result.stderr.isascii(), text
        assert not [path for path in files if path.exists()], "an edited file is still active"
        assert {path.read_text(encoding="utf-8") for path in own} == {"mine\n"}
        copies = {path: path.read_bytes() for path in aside_root.rglob("*.disabled")}
        assert saved.items() <= copies.items(), "a copy an earlier withdrawal saved changed"
        new = copies.keys() - saved.keys()
        for path in files:
            below = f"/{path.relative_to(path.anchor).as_posix()}.disabled"
            (copy,) = (found for found in new if found.as_posix().endswith(below))
            assert copies[copy] == edited[path], "the saved copy differs from the edited file"
            line = f"{path.as_posix()} of local bundle 'hookpkg' aside to {_rel(home, copy)}: "
            assert line in text, text
        assert len(copies) == len(files) * number, sorted(copies)
        assert len({path.relative_to(aside_root).parts[0] for path in copies}) == len(copies)
        saved = copies
