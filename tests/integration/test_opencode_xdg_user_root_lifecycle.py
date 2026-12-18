"""APMLifecycle: OpenCode's user root follows XDG_CONFIG_HOME (#5844).

PROMISE: P-INV-I5 -- ``apm install -g --target opencode`` writes only where
OpenCode reads: ``$XDG_CONFIG_HOME/opencode`` when the variable is set,
non-empty and absolute, else ``~/.config/opencode``; ``apm uninstall -g``
removes from that same root (source: #5844 scope record; OpenCode
packages/util/src/global-roots.ts at 4c358e75).
CELL: OP=install|uninstall SRC=local PRIM=skill|agent|command|mcp SCOPE=user
TGT=opencode(XDG_CONFIG_HOME=set|unset|empty|relative)
owner: integration/targets.py USER_ROOT_VARIABLES (harness-user-root-resolution)
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._harness_output_kit import HarnessScene, describe
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1", "P-INV-I5", "P-INV-I7"),
]

_FILES = ("agents/helper.md", "commands/ship.md")
# OpenCode user skills go to the shared ~/.agents/skills it reads, whatever the
# XDG root (#5831).
_SKILL = ".agents/skills/demo/SKILL.md"


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path, signal_dirs=())
    packages = LocalPackageFactory(result.isolated.work_root / "packages")
    package = packages.create(
        "demo",
        targets=("opencode", "codex"),
        mcp_dependencies=(
            {
                "name": "demo-server",
                "registry": False,
                "transport": "stdio",
                "command": "printf",
                "args": ["hello"],
            },
        ),
        lsp_dependencies=(
            {
                "name": "demo-lsp",
                "command": "inert-language-server",
                "args": ["--stdio"],
                "extensionToLanguage": {".fixture": "fixture"},
            },
        ),
    )
    packages.add_skill(package, "demo", "---\nname: demo\ndescription: Demo\n---\nDemo.\n")
    packages.add_agent(package, "helper", "---\ndescription: Helper\n---\nHelp.\n")
    packages.add_command(package, "ship", "---\ndescription: Ship\n---\nShip it.\n")
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "dependencies": {"apm": [str(package.root)], "mcp": []},
        },
        result.isolated.config_root / "apm.yml",
    )
    try:
        yield result
    finally:
        result.close()


def _run(scene: HarnessScene, env: dict[str, str], *args: str) -> CommandResult:
    result = scene.run(*args, "--global", env=env)
    assert result.returncode == 0, describe(result)
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), describe(result)
    return result


def _env(scene: HarnessScene, xdg: str | None) -> dict[str, str]:
    env = dict(scene.env)
    env.pop("XDG_CONFIG_HOME", None)
    if xdg is not None:
        env["XDG_CONFIG_HOME"] = xdg
    return env


def _tree(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


def _servers(root: Path, key: str = "mcp") -> dict:
    return json.loads((root / "opencode.json").read_text(encoding="utf-8")).get(key) or {}


def _locked_files(lock_text: str) -> set[str]:
    lock = yaml.safe_load(lock_text)
    return {path for row in lock["dependencies"] for path in row.get("deployed_files", [])}


def test_install_and_uninstall_follow_xdg_config_home(scene: HarnessScene) -> None:
    """A set XDG_CONFIG_HOME selects OpenCode's root for every user-scope write."""
    xdg = scene.isolated.root / "custom-xdg"
    env = _env(scene, str(xdg))
    selected, default = xdg / "opencode", scene.home / ".config" / "opencode"

    _run(scene, env, "install", "--target", "opencode", "--no-policy")

    assert set(_FILES) <= set(_tree(selected)), _tree(selected)
    assert (scene.home / _SKILL).is_file()
    assert "demo-server" in _servers(selected)
    assert "demo-lsp" in _servers(selected, "lsp")
    assert _tree(default) == []
    lock_text = (scene.isolated.config_root / "apm.lock.yaml").read_text(encoding="utf-8")
    assert {f"{selected.as_posix()}/{name}" for name in _FILES} <= _locked_files(lock_text)

    uninstall = _run(scene, env, "uninstall", str(scene.isolated.work_root / "packages" / "demo"))

    assert not set(_FILES) & set(_tree(selected)), _tree(selected)
    assert not (scene.home / _SKILL).exists()
    # A root outside HOME is named by its absolute path, never as "~//..." (#5928).
    assert f"  - {selected.as_posix()}/agents/helper.md" in uninstall.stdout, uninstall.stdout
    assert "~//" not in uninstall.stdout, uninstall.stdout
    assert "demo-server" not in _servers(selected)
    assert "demo-lsp" not in _servers(selected, "lsp")
    assert _tree(default) == []


@pytest.mark.parametrize(
    "xdg",
    [None, "", "relative/xdg", "~/xdg"],
    ids=["unset", "empty", "relative", "tilde"],
)
def test_default_root_without_a_usable_xdg_config_home(
    scene: HarnessScene, xdg: str | None
) -> None:
    """Unset, empty or relative XDG_CONFIG_HOME keeps ~/.config/opencode.

    ``~`` is not expanded (XDG), so ``~/xdg`` is a relative value.
    """
    env = _env(scene, xdg)
    default = scene.home / ".config" / "opencode"

    _run(scene, env, "install", "--target", "opencode", "--no-policy")

    assert set(_FILES) <= set(_tree(default)), _tree(default)
    assert (scene.home / _SKILL).is_file()
    assert "demo-server" in _servers(default)
    assert "demo-lsp" in _servers(default, "lsp")
    assert not (scene.project / "relative").exists()
    assert not (scene.home / "xdg").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
@pytest.mark.parametrize("owner", ["user", "foreign"])
@pytest.mark.parametrize("harness", ["opencode", "codex"])
def test_a_linked_root_outside_home_is_followed_like_codex_home(
    scene: HarnessScene, harness: str, owner: str
) -> None:
    """XDG_CONFIG_HOME naming a link outside HOME behaves as CODEX_HOME does (#5578)."""
    # Codex has no LSP surface: this cell installs a package without LSP.
    packages = LocalPackageFactory(scene.isolated.work_root / "plain-packages")
    plain = packages.create("plain", targets=("opencode", "codex"))
    packages.add_agent(plain, "helper", "---\ndescription: Helper\n---\nHelp.\n")
    packages.add_command(plain, "ship", "---\ndescription: Ship\n---\nShip it.\n")
    dump_yaml(
        {"name": "user", "version": "1.0.0", "dependencies": {"apm": [str(plain.root)]}},
        scene.isolated.config_root / "apm.yml",
    )
    real = scene.isolated.root / "elsewhere-real"
    link = scene.isolated.root / "elsewhere"
    (real / harness).mkdir(parents=True)
    link.symlink_to(real, target_is_directory=True)
    env = _env(scene, None)
    if harness == "opencode":
        env["XDG_CONFIG_HOME"] = str(link)
        expected = {"agents/helper.md", "commands/ship.md"}
    else:
        env["CODEX_HOME"] = str(link / "codex")
        expected = {"agents/helper.toml"}
    if owner == "foreign":
        env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(
            dict.fromkeys(str(path) for path in (link, real, real.resolve()))
        )

    _run(scene, env, "install", "--target", harness, "--no-policy")

    assert expected <= set(_tree(real / harness)), _tree(real / harness)
    assert link.is_symlink() and os.readlink(link) == str(real)
    assert _tree(scene.home / ".config") == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_an_alias_of_the_default_keeps_the_foreign_link_refusal(scene: HarnessScene) -> None:
    """XDG_CONFIG_HOME spelling ~/.config through an alias is still the default root.

    ~/.config is a link another user owns; the value reaches it through a link
    to HOME. Install must refuse that link as it does for the default root
    (R104b, #5578), never write through it as a configured root.
    """
    config = scene.home / ".config"
    destination = scene.isolated.work_root / "someone-elses.config"
    if config.exists():
        config.rename(destination)
    else:
        destination.mkdir()
    config.symlink_to(destination, target_is_directory=True)
    alias = scene.isolated.root / "home-alias"
    alias.symlink_to(scene.home, target_is_directory=True)
    before = _tree(destination)
    env = _env(scene, str(alias / ".config"))
    env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(
        dict.fromkeys(str(path) for path in (config, destination, destination.resolve()))
    )

    result = scene.run("install", "--target", "opencode", "--no-policy", "--global", env=env)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    refusals = output.count("Refusing to write through the link") + output.count(
        "symlinked path component: .config."
    )
    assert refusals == 1, output
    assert _tree(destination) == before, output
    assert config.is_symlink() and os.readlink(config) == str(destination)


def _many_agents(scene: HarnessScene) -> Path:
    """A package with eight agents and a skill named "opencode", declared alone."""
    packages = LocalPackageFactory(scene.isolated.work_root / "many-packages")
    many = packages.create("many", targets=("opencode",))
    for index in range(8):
        packages.add_agent(many, f"agent{index}", f"---\ndescription: A{index}\n---\nA.\n")
    packages.add_skill(many, "opencode", "---\nname: opencode\ndescription: O\n---\nO.\n")
    dump_yaml(
        {"name": "user", "version": "1.0.0", "dependencies": {"apm": [str(many.root)]}},
        scene.isolated.config_root / "apm.yml",
    )
    return many.root


def _snapshot(*roots: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for root in roots for path in root.rglob("*") if path.is_file()}


def test_rows_no_ledger_record_covers_are_named_not_repaired(scene: HarnessScene) -> None:
    """0.40.x shape (follow-up (c)): lockfile rows under an earlier XDG root that no
    deployment record covers stop uninstall under the new value. The honest line
    names both roots, lists five files then counts the rest, and offers no repair.
    """
    package = _many_agents(scene)
    first, second = scene.isolated.root / "xdg-first", scene.isolated.root / "xdg-second"
    _run(scene, _env(scene, str(first)), "install", "--target", "opencode", "--no-policy")
    lock = scene.isolated.config_root / "apm.lock.yaml"
    data = yaml.safe_load(lock.read_text(encoding="utf-8"))
    data["deployments"] = [row for row in data["deployments"] if row["kind"] == "uri"]
    dump_yaml(data, lock)
    before = _snapshot(first, scene.isolated.config_root)

    result = scene.run("uninstall", str(package), "--global", env=_env(scene, str(second)))

    lines = (result.stdout + result.stderr).splitlines()
    output = " ".join(" ".join(lines).split())
    assert result.returncode == 1, describe(result)
    assert output.isascii(), output
    honest = (
        f"Files deployed under {(first / 'opencode').as_posix()} are no longer managed: "
        f"XDG_CONFIG_HOME now selects {(second / 'opencode').as_posix()} for OpenCode. "
        "APM cannot repair this automatically yet"
    )
    assert output.count(honest) == 1, output
    assert output.count("Files deployed under ") == 1, output
    assert "apm install" not in output, output
    listed = [line for line in lines if f"- {(first / 'opencode').as_posix()}/" in line]
    assert len(listed) == 5, lines
    # The skill now lives under ~/.agents/skills, not the XDG root (#5831).
    assert [line.strip() for line in lines if "... and " in line] == ["[x]   ... and 3 more"], lines
    assert _snapshot(first, scene.isolated.config_root) == before


def test_an_earlier_root_without_receipts_converges_by_the_printed_remedy(
    scene: HarnessScene,
) -> None:
    """Upgrade from 0.40.x (follow-up (c)): an install under a second XDG root there
    overwrote the earlier root's receipts. Uninstall under the earlier value refuses
    for lack of evidence; the printed remedy (install -g, then uninstall -g, under
    that value) converges, and the second root uninstalls on its own.
    """
    package = _many_agents(scene)
    first, second = scene.isolated.root / "xdg-first", scene.isolated.root / "xdg-second"
    first_env, second_env = _env(scene, str(first)), _env(scene, str(second))
    _run(scene, first_env, "install", "--target", "opencode", "--no-policy")
    _run(scene, second_env, "install", "--target", "opencode", "--no-policy")
    earlier = f"{first.resolve().as_posix()}/"
    for receipt in (scene.isolated.config_root / "deployment-receipts").glob("*.json"):
        data = json.loads(receipt.read_text(encoding="utf-8"))
        gone = {key for key, path in data["destinations"].items() if path.startswith(earlier)}
        data["records"] = [row for row in data["records"] if _receipt_key(row) not in gone]
        for field in ("destinations", "bindings", "history"):
            data[field] = {k: v for k, v in data.get(field, {}).items() if k not in gone}
        receipt.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    before = _snapshot(first, second, scene.isolated.config_root)

    refused = scene.run("uninstall", str(package), "--global", env=first_env)

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, describe(refused)
    assert "needs deployment evidence" in output, output
    assert "no longer managed" not in output, output
    assert "then run 'apm install -g' to re-establish deployment evidence" in output, output
    assert _snapshot(first, second, scene.isolated.config_root) == before

    _run(scene, first_env, "install", "--no-policy")
    _run(scene, first_env, "uninstall", str(package))
    assert not list((first / "opencode" / "agents").glob("agent*.md"))
    assert len(list((second / "opencode" / "agents").glob("agent*.md"))) == 8
    _run(scene, second_env, "uninstall", str(package))
    assert not list((second / "opencode" / "agents").glob("agent*.md"))
    assert str(package) not in (scene.isolated.config_root / "apm.yml").read_text(encoding="utf-8")


def _receipt_key(row: dict) -> str:
    """A receipt record's key, as DeploymentLocator.key spells it."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    ledger = DeploymentLedgerCodec.from_rows([row])
    return next(iter(ledger.records))


@pytest.mark.parametrize("inside_home", [False, True])
def test_a_user_skill_under_the_xdg_root_is_refused_not_crashed(
    scene: HarnessScene, inside_home: bool
) -> None:
    """AUD N1: a user's own skill under the XDG root never crashes install, wherever the
    root is. OpenCode user skills go to ~/.agents/skills (#5831), so APM never writes
    or claims the user's folder there."""
    xdg = (scene.home if inside_home else scene.isolated.root) / "custom-xdg"
    user_skill = xdg / "opencode" / "skills" / "demo" / "SKILL.md"
    user_skill.parent.mkdir(parents=True)
    user_skill.write_text("---\nname: demo\ndescription: Mine\n---\nMine.\n", encoding="utf-8")
    before = user_skill.read_bytes()

    result = scene.run(
        "install", "--target", "opencode", "--no-policy", "--global", env=_env(scene, str(xdg))
    )

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, describe(result)
    assert "Failed to resolve" not in output, output
    assert user_skill.read_bytes() == before
    assert "Demo." in (scene.home / _SKILL).read_text(encoding="utf-8")
    lock_text = (scene.isolated.config_root / "apm.lock.yaml").read_text(encoding="utf-8")
    assert not any("opencode/skills" in path for path in _locked_files(lock_text))


@pytest.mark.parametrize("earlier", ["default", "sorts-before", "sorts-after"])
@pytest.mark.parametrize("harness", ["opencode", "codex"])
def test_profiles_are_uninstalled_by_root_whatever_their_order(
    scene: HarnessScene, harness: str, earlier: str
) -> None:
    """Follow-up (c), #5928: one package installed under two user roots of a harness
    is removed from each root by an uninstall under that root, in any order of the
    two roots' paths, the default root included (profiles, #3425).
    """
    packages = LocalPackageFactory(scene.isolated.work_root / "plain-packages")
    plain = packages.create("plain", targets=("opencode", "codex"))
    packages.add_agent(plain, "helper", "---\ndescription: Helper\n---\nHelp.\n")
    manifest = scene.isolated.config_root / "apm.yml"
    dump_yaml(
        {"name": "user", "version": "1.0.0", "dependencies": {"apm": [str(plain.root)]}}, manifest
    )
    variable, subdir = (
        ("XDG_CONFIG_HOME", "opencode") if harness == "opencode" else ("CODEX_HOME", "")
    )
    agent = "agents/helper.md" if harness == "opencode" else "agents/helper.toml"
    names = {"sorts-before": "a-root", "sorts-after": "c-root"}

    def selected(name: str | None) -> tuple[dict[str, str], Path]:
        env = _env(scene, None)
        env.pop("CODEX_HOME", None)
        if name is None:
            default = ".config/opencode" if harness == "opencode" else ".codex"
            return env, scene.home / default
        base = scene.isolated.root / name
        env[variable] = str(base if subdir else base / "codex")
        return env, (base / subdir if subdir else base / "codex")

    first_env, first_root = selected(None if earlier == "default" else names[earlier])
    second_env, second_root = selected("b-root")
    _run(scene, first_env, "install", "--target", harness, "--no-policy")
    _run(scene, second_env, "install", "--target", harness, "--no-policy")
    assert (first_root / agent).is_file() and (second_root / agent).is_file()

    _run(scene, second_env, "uninstall", str(plain.root))

    assert not (second_root / agent).exists()
    assert (first_root / agent).is_file()
    assert str(plain.root) in manifest.read_text(encoding="utf-8")

    _run(scene, first_env, "uninstall", str(plain.root))

    assert not (first_root / agent).exists()
    assert str(plain.root) not in manifest.read_text(encoding="utf-8")
    lock = scene.isolated.config_root / "apm.lock.yaml"
    assert not lock.exists() or "plain" not in lock.read_text(encoding="utf-8")
    _run(scene, first_env, "install", "--frozen")
