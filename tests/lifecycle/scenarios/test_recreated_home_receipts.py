"""A recreated home directory keeps its receipts only when its files prove it (#5611).

PROMISE: P-LAW-transaction.failed_command_preserves_state -- a refused
user-scope command leaves HOME (deployed files, receipts, the user lock and
the installation identity) byte-identical.
PROMISE: P-INV-I8 -- a refusal exits 1 and names the affected file or receipt and its remedy.

CELL: SCOPE=user OP=install -g | update -g after HOME is recreated (another
inode, same path, same contents: a container started from a rebuilt image
with HOME persisted) x {untouched, one recorded file edited, the receipt's
record altered, another installation's identity}. The world's HOME is moved
aside and copied back, which gives it a new inode with identical bytes. A
device-only change cannot be induced on a real filesystem here; the pipeline
component cell in tests/unit/install/test_pipeline_ownership_snapshot.py
drives it through the root-stat seam.

CELL: SCOPE=user OP=install -g after HOME is recreated, with one receipt and
one MCP evidence file spanning two COPILOT_HOME profiles under HOME (#5633)
x {untouched, one recorded file edited in either profile}.

CELL: SCOPE=user OP=install -g after HOME is recreated, with MCP evidence
spanning two HERMES_HOME profiles (config.yaml, read through the Hermes
adapter; #5649) x {untouched, one entry edited in the unselected profile}.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.services import ORG
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state", "P-INV-I8"),
]

# Command scratch state that may legitimately change on any run.
_VOLATILE = (".apm/cache", ".apm/logs", ".cache")


def _install(world, *args: str):
    return driver.run(world, ["install", *args, "--target", "copilot"], scope="user")


def _receipt(world) -> Path:
    receipts = sorted((world.apm_home / "deployment-receipts").glob("*.json"))
    assert len(receipts) == 1, receipts
    return receipts[0]


def _tree(root: Path) -> dict[str, bytes]:
    """Every regular file under *root* and its bytes, without command scratch."""
    files: dict[str, bytes] = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.is_file() or relative.startswith(_VOLATILE):
            continue
        files[relative] = path.read_bytes()
    return files


def _recreate_home(world) -> None:
    """Give HOME a new inode with the same path and the same contents."""
    home = world.home
    before = home.stat().st_ino
    aside = home.with_name(home.name + "-before-rebuild")
    home.rename(aside)
    shutil.copytree(aside, home, symlinks=True)
    shutil.rmtree(aside)
    assert home.stat().st_ino != before


def _installed(world) -> tuple[dict, Path]:
    use_policy(world, "allow")
    first = _install(world, world.packages["p-skill:git"].spec)
    assert first.returncode == 0, first.stdout + first.stderr
    receipt = _receipt(world)
    data = json.loads(receipt.read_text(encoding="utf-8"))
    assert data["records"], "the install must record its deployed files"
    return data, receipt


def _out(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def test_recreated_home_with_untouched_files_keeps_working(lifecycle_world) -> None:
    """Install -g and update -g succeed and rebind the receipt to the new inode."""
    world = lifecycle_world
    data, receipt = _installed(world)
    deployed = {key: Path(path).read_bytes() for key, path in data["destinations"].items()}
    _recreate_home(world)

    again = _install(world)
    assert again.returncode == 0, _out(again)
    rebound = json.loads(receipt.read_text(encoding="utf-8"))
    assert rebound["root_identity"][1] == world.home.stat().st_ino
    assert rebound["records"] == data["records"]
    assert {k: Path(p).read_bytes() for k, p in rebound["destinations"].items()} == deployed

    updated = driver.run(world, ["update", "--target", "copilot"], scope="user")
    assert updated.returncode == 0, _out(updated)
    assert "appears to have been recreated" not in _out(updated)
    assert {k: Path(p).read_bytes() for k, p in rebound["destinations"].items()} == deployed


@pytest.mark.parametrize("change", ["edited-file", "altered-receipt", "other-installation"])
def test_recreated_home_without_proof_is_refused_and_untouched(lifecycle_world, change) -> None:
    """One edited file, an altered receipt or another identity: exit 1, HOME unchanged."""
    world = lifecycle_world
    data, receipt = _installed(world)
    _recreate_home(world)
    if change == "edited-file":
        edited = Path(next(iter(data["destinations"].values())))
        original = edited.read_bytes()
        edited.write_bytes(original + b"\nlocal edit\n")
    elif change == "altered-receipt":
        altered = json.loads(receipt.read_text(encoding="utf-8"))
        altered["records"][0]["content_hash"] = "sha256:" + "0" * 64
        receipt.write_text(json.dumps(altered, sort_keys=True, indent=2) + "\n", "utf-8")
    else:
        (world.home / ".apm-local/installation").write_text("0" * 32 + "\n", "ascii")
    state = _tree(world.home)

    refused = _install(world)

    assert refused.returncode == 1, _out(refused)
    if change == "edited-file":
        assert str(edited) in _out(refused)
        assert str(receipt) not in _out(refused)
    elif change == "other-installation":
        assert str(receipt) in _out(refused)
        assert "installation binding does not match" in _out(refused)
    else:
        assert "appears to have been recreated" in _out(refused)
        assert "run 'apm install -g' to write new receipts for this root" in _out(refused)
    assert _tree(world.home) == state

    if change == "edited-file":
        # Preserve the edit and restore the original bytes before retrying.
        kept = world.root / "kept-edit.md"
        edited.rename(kept)
        edited.write_bytes(original)
        recovered = _install(world)
        assert recovered.returncode == 0, _out(recovered)
        assert kept.read_bytes().endswith(b"\nlocal edit\n")
        assert edited.is_file()


def test_recreated_home_update_with_an_edited_file_is_refused(lifecycle_world) -> None:
    """update -g that must redeploy (the tag moved upstream) refuses an unproven root."""
    world = lifecycle_world
    data, receipt = _installed(world)
    _recreate_home(world)
    edited = Path(next(iter(data["destinations"].values())))
    edited.write_bytes(edited.read_bytes() + b"\nlocal edit\n")
    source = Path(world.packages["p-skill"].spec)
    skill = next(source.rglob("SKILL.md")).relative_to(source).as_posix()
    tag = world.packages["p-skill:git"].spec.rsplit("#", 1)[1]
    body = "---\nname: p-skill\ndescription: lifecycle skill.\n---\n\nmoved upstream\n"
    world.services.publish_revision(f"{ORG}/p-skill", {skill: body}, tag=tag)
    state = _tree(world.home)

    refused = driver.run(world, ["update", "--yes", "--target", "copilot"], scope="user")

    assert refused.returncode == 1, _out(refused)
    assert str(edited) in _out(refused)
    assert str(receipt) not in _out(refused)
    assert _tree(world.home) == state


# -- MCP write evidence (~/.apm/deployment-receipts/mcp) -------------------------
_SERVER = "o-mcp-mcp"
_DECLARATION = {
    "name": _SERVER,
    "registry": False,
    "transport": "stdio",
    "command": "apm-lifecycle-inert-server",
    "args": ["--stdio"],
}


def _mcp_installed(world) -> tuple[Path, Path]:
    """Deploy an approved stdio server at user scope; return (evidence, its config)."""
    use_policy(world, "allow")
    package = LocalPackageFactory(world.root / "owned").create(
        "o-mcp", version="1.0.0", mcp_dependencies=[_DECLARATION]
    )
    spec = str(package.root)
    for args in (["install", spec, "--target", "copilot"], ["approve", spec]):
        step = driver.run(world, args, scope="user")
        assert step.returncode == 0, _out(step)
    deployed = _install(world)
    assert deployed.returncode == 0, _out(deployed)
    (evidence,) = world.apm_home.glob("deployment-receipts/mcp/*.json")
    (config,) = {Path(w["config"]) for w in json.loads(evidence.read_text("utf-8"))["writes"]}
    assert _SERVER in json.loads(config.read_text("utf-8"))["mcpServers"]
    return evidence, config


def test_recreated_home_with_proven_mcp_entries_keeps_working(lifecycle_world) -> None:
    """Every recorded MCP entry still exactly APM's: install -g and update -g succeed."""
    world = lifecycle_world
    evidence, config = _mcp_installed(world)
    entries = config.read_bytes()
    _recreate_home(world)

    again = _install(world)
    assert again.returncode == 0, _out(again)
    assert "Set aside MCP write evidence" not in _out(again)
    assert json.loads(evidence.read_text("utf-8"))["root_identity"][1] == (world.home.stat().st_ino)
    assert config.read_bytes() == entries
    updated = driver.run(world, ["update", "--target", "copilot"], scope="user")
    assert updated.returncode == 0, _out(updated)


def test_recreated_home_with_an_edited_mcp_entry_is_refused(lifecycle_world) -> None:
    """One edited MCP entry: exit 1 naming the server, HOME unchanged."""
    world = lifecycle_world
    evidence, config = _mcp_installed(world)
    _recreate_home(world)
    servers = json.loads(config.read_text("utf-8"))
    servers["mcpServers"][_SERVER]["args"] = ["--edited"]
    config.write_text(json.dumps(servers, indent=2) + "\n", "utf-8")
    state = _tree(world.home)

    refused = _install(world)

    # The edited entry conflicts with the lock's recorded entry before any
    # evidence is read: the install refuses, naming the server.
    assert refused.returncode == 1, _out(refused)
    assert f"MCP installation incomplete: {_SERVER}" in _out(refused)
    assert _tree(world.home) == state
    assert evidence.is_file()


# -- Two COPILOT_HOME profiles in one receipt (#5633) ----------------------------


def _two_profiles(world) -> tuple[dict[str, Path], Path, Path]:
    """Deploy an instruction and an MCP server into profiles a then b; return them.

    User-scope Copilot instructions and MCP entries live under ``COPILOT_HOME``
    (skills deploy to the shared ``~/.agents`` root instead).
    """
    use_policy(world, "allow")
    profiles = {name: world.home / f"copilot-{name}" for name in ("a", "b")}
    for home in profiles.values():
        home.mkdir()
    factory = LocalPackageFactory(world.root / "owned")
    package = factory.create("o-mcp", version="1.0.0", mcp_dependencies=[_DECLARATION])
    factory.add_instruction(package, "o-rule", '---\napplyTo: "**"\n---\n\nKeep profiles.\n')
    world.env["COPILOT_HOME"] = str(profiles["a"])
    for args in (
        ["install", str(package.root), "--target", "copilot"],
        ["approve", str(package.root)],
        ["install", "--target", "copilot"],
    ):
        step = driver.run(world, args, scope="user")
        assert step.returncode == 0, _out(step)
    world.env["COPILOT_HOME"] = str(profiles["b"])
    deployed = _install(world)
    assert deployed.returncode == 0, _out(deployed)
    receipt = _receipt(world)
    (evidence,) = world.apm_home.glob("deployment-receipts/mcp/*.json")
    configs = {w["config"] for w in json.loads(evidence.read_text("utf-8"))["writes"]}
    assert configs == {(home / "mcp-config.json").as_posix() for home in profiles.values()}
    return profiles, receipt, evidence


def _in_profile(receipt: Path, profile: Path) -> list[Path]:
    destinations = json.loads(receipt.read_text("utf-8"))["destinations"].values()
    return [Path(p) for p in destinations if Path(p).resolve().is_relative_to(profile.resolve())]


def test_recreated_home_with_two_untouched_profiles_keeps_working(lifecycle_world) -> None:
    """Every recorded file and MCP entry, in both profiles, unchanged: install -g rebinds."""
    world = lifecycle_world
    profiles, receipt, evidence = _two_profiles(world)
    assert all(_in_profile(receipt, home) for home in profiles.values()), "both profiles recorded"
    state = {name: _tree(home) for name, home in profiles.items()}
    _recreate_home(world)

    again = _install(world)

    assert again.returncode == 0, _out(again)
    assert "appears to have been recreated" not in _out(again)
    assert "Set aside MCP write evidence" not in _out(again)
    inode = world.home.stat().st_ino
    assert json.loads(receipt.read_text("utf-8"))["root_identity"][1] == inode
    assert json.loads(evidence.read_text("utf-8"))["root_identity"][1] == inode
    assert {name: _tree(home) for name, home in profiles.items()} == state

    updated = driver.run(world, ["update", "--target", "copilot"], scope="user")
    assert updated.returncode == 0, _out(updated)
    assert "appears to have been recreated" not in _out(updated)
    assert {name: _tree(home) for name, home in profiles.items()} == state


@pytest.mark.parametrize("profile", ["a", "b"])
def test_recreated_home_with_an_edited_file_in_either_profile_is_refused(
    lifecycle_world, profile
) -> None:
    """One recorded file edited in either profile: exit 1 naming the file, HOME unchanged."""
    world = lifecycle_world
    profiles, receipt, _ = _two_profiles(world)
    _recreate_home(world)
    edited = _in_profile(receipt, profiles[profile])[0]
    edited.write_bytes(edited.read_bytes() + b"\nlocal edit\n")
    state = _tree(world.home)

    refused = _install(world)

    assert refused.returncode == 1, _out(refused)
    assert str(edited) in _out(refused)
    assert str(receipt) not in _out(refused)
    assert "restore the original" in _out(refused)
    assert _tree(world.home) == state


# -- Two HERMES_HOME profiles in one MCP evidence file (#5649) -------------------


def _hermes(world, *args: str):
    return driver.run(world, ["install", *args, "--target", "hermes"], scope="user")


def _two_hermes_profiles(world) -> tuple[dict[str, Path], Path]:
    """Deploy one MCP server into Hermes profiles a then b; return them and the evidence."""
    use_policy(world, "allow")
    profiles = {name: world.home / f"hermes-{name}" for name in ("a", "b")}
    for home in profiles.values():
        home.mkdir()
    package = LocalPackageFactory(world.root / "owned").create(
        "o-mcp", version="1.0.0", mcp_dependencies=[_DECLARATION]
    )
    world.env["HERMES_HOME"] = str(profiles["a"])
    for step in (
        _hermes(world, str(package.root)),
        driver.run(world, ["approve", str(package.root)], scope="user"),
        _hermes(world),
    ):
        assert step.returncode == 0, _out(step)
    world.env["HERMES_HOME"] = str(profiles["b"])
    deployed = _hermes(world)
    assert deployed.returncode == 0, _out(deployed)
    (evidence,) = world.apm_home.glob("deployment-receipts/mcp/*.json")
    configs = {w["config"] for w in json.loads(evidence.read_text("utf-8"))["writes"]}
    assert configs == {(home / "config.yaml").as_posix() for home in profiles.values()}
    return profiles, evidence


def test_recreated_home_with_two_untouched_hermes_profiles_rebinds(lifecycle_world) -> None:
    """Both Hermes profiles' entries unchanged: install -g rebinds the MCP evidence."""
    world = lifecycle_world
    profiles, evidence = _two_hermes_profiles(world)
    state = {name: _tree(home) for name, home in profiles.items()}
    _recreate_home(world)

    again = _hermes(world)

    assert again.returncode == 0, _out(again)
    assert "appears to have been recreated" not in _out(again)
    assert "Set aside MCP write evidence" not in _out(again)
    rebound = json.loads(evidence.read_text("utf-8"))
    assert rebound["root_identity"][1] == world.home.stat().st_ino
    assert {name: _tree(home) for name, home in profiles.items()} == state


def _with_extra_argument(node):
    """*node* with ``--edited`` appended to every ``["--stdio"]`` argument list."""
    if isinstance(node, dict):
        return {key: _with_extra_argument(value) for key, value in node.items()}
    if node == ["--stdio"]:
        return ["--stdio", "--edited"]
    if isinstance(node, list):
        return [_with_extra_argument(item) for item in node]
    return node


def test_recreated_home_with_a_structurally_edited_hermes_entry_is_not_rebound(
    lifecycle_world,
) -> None:
    """A structurally edited entry in the unselected Hermes profile: one named notice, no rebind.

    The command stays fail-soft for MCP evidence (QL R136) but is never silent:
    exactly one console warning names the unrebound evidence and its remedy.
    """
    world = lifecycle_world
    profiles, evidence = _two_hermes_profiles(world)
    _recreate_home(world)
    config = profiles["a"] / "config.yaml"
    config.write_text(
        yaml.safe_dump(_with_extra_argument(yaml.safe_load(config.read_text("utf-8")))), "utf-8"
    )
    state = {name: _tree(home) for name, home in profiles.items()}
    recorded = evidence.read_bytes()

    again = _hermes(world)

    assert again.returncode == 0, _out(again)
    notices = [line for line in _out(again).splitlines() if line.lstrip().startswith("[!]")]
    assert len(notices) == 1, _out(again)
    assert "appears to have been recreated" in notices[0]
    assert str(evidence) in notices[0]
    assert "run 'apm install -g' to write new receipts for this root" in notices[0]
    assert evidence.read_bytes() == recorded
    assert {name: _tree(home) for name, home in profiles.items()} == state


def test_recreated_home_with_a_value_only_hermes_edit_rebinds_silently(lifecycle_world) -> None:
    """A value-only edit of a Hermes entry still proves it: the evidence rebinds, silently.

    The entry fingerprint of a row whose values are resolved at install covers
    its shape, not its values (#5911), so the edited entry re-verifies. Nothing
    is written to either profile's config.
    """
    world = lifecycle_world
    profiles, evidence = _two_hermes_profiles(world)
    _recreate_home(world)
    config = profiles["a"] / "config.yaml"
    config.write_text(config.read_text("utf-8").replace("--stdio", "--edited"), "utf-8")
    state = {name: _tree(home) for name, home in profiles.items()}

    again = _hermes(world)

    assert again.returncode == 0, _out(again)
    assert "appears to have been recreated" not in _out(again)
    rebound = json.loads(evidence.read_text("utf-8"))
    assert rebound["root_identity"][1] == world.home.stat().st_ino
    assert {name: _tree(home) for name, home in profiles.items()} == state


@pytest.mark.parametrize("mode", ["project", "user", "root"])
def test_restored_skill_edit_names_file_and_recovers(lifecycle_world, mode):
    """#7698: preserve the edit, restore the deployed copy, then retry the same install."""
    world = lifecycle_world
    use_policy(world, "allow")
    scope = "user" if mode == "user" else "project"
    root = {"project": world.project, "user": world.home, "root": world.root / "deploy"}[mode]
    flags = ["--root", str(root)] if mode == "root" else []
    args = ["install", "--target", "claude", *flags]
    first = driver.run(world, [*args, world.packages["p-skill:git"].spec], scope=scope)
    assert first.returncode == 0, _out(first)
    backup = root.with_name(root.name + "-backup")
    root.rename(backup)
    shutil.copytree(backup, root, symlinks=True)
    (skill,) = (root / ".claude/skills").glob("*/SKILL.md")
    original = skill.read_bytes()
    edited = original + b"\nmy edit\n"
    skill.write_bytes(edited)
    retry = [*args, "--no-frozen"]
    refused = driver.run(world, retry, scope=scope)
    output = _out(refused)
    assert refused.returncode == 1, output
    assert skill.read_bytes() == edited
    assert str(skill) in output, output
    assert "recreated" not in output
    assert "deployment-receipts" not in output
    assert "restore the original" in output
    assert output.split("Kept ", 1)[1].replace(str(skill), "").isascii()

    saved = world.root / "saved-edit.md"
    skill.rename(saved)
    shutil.copyfile(backup / skill.relative_to(root), skill)
    recovered = driver.run(world, retry, scope=scope)
    assert recovered.returncode == 0, _out(recovered)
    assert saved.read_bytes() == edited
    assert skill.read_bytes() == original
