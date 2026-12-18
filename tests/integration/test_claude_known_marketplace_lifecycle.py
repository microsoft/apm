"""APMLifecycle: a project install lets Claude Code's first session load the plugin (#5176).

PROMISE: P-OWN-claude-native-plugin-registration -- a project-scope native
plugin is committed under the relative ``./.agents/plugins`` marketplace, and
``apm install`` also lists that marketplace in Claude Code's user-level
``plugins/known_marketplaces.json`` with the installing checkout's absolute
path, so a first session loads the plugin's skills and hooks. The entry is per
machine and idempotent, honours ``CLAUDE_CONFIG_DIR``, never touches another
entry, and ``apm uninstall`` removes exactly APM's entry. An install in a git
worktree warns that Claude Code may load the main checkout's copy (source:
issues #5176 and #5180, real-harness shape A, ruling PD-47).
CELL: OP=install,reinstall,uninstall SRC=local PRIM=plugin(skills) SCOPE=project
TGT=claude CLAUDE_CONFIG_DIR=unset|set|relative KNOWN=absent|other-entry|same-name-
elsewhere|malformed|non-object|jsonc|linked RECEIPT=present|absent|unreadable|other-root
CHECKOUT=main|worktree|second-clone|unicode-space-path MODE=apply|dry-run

Anything APM cannot change safely (an entry it does not own for this checkout,
a registry it cannot parse, a linked path, an unreadable receipt) is left byte
for byte and named in a warning; the install itself still succeeds.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-claude-native-plugin-registration", "P-INV-I2", "P-INV-I5"),
]

_OTHER = {
    "claude-plugins-official": {
        "source": {"source": "github", "repo": "anthropics/claude-plugins-official"},
        "installLocation": "/elsewhere/claude-plugins-official",
        "lastUpdated": "2026-01-01T00:00:00.000Z",
    }
}


class _World:
    project: Path

    def __init__(
        self,
        tmp_path: Path,
        binary: Path,
        *,
        claude_config_dir: bool | str = False,
        project_dir: str = "project",
        trusted: bool = True,
    ) -> None:
        # An inherited Claude profile must never be the one these cells inspect or write.
        base_env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=base_env)
        overrides = {"NO_COLOR": "1"}
        self.claude_dir = self.isolated.home / ".claude"
        if isinstance(claude_config_dir, str):
            overrides["CLAUDE_CONFIG_DIR"] = claude_config_dir
        elif claude_config_dir:
            self.claude_dir = self.isolated.work_root / "claude-config"
            overrides["CLAUDE_CONFIG_DIR"] = str(self.claude_dir)
        self.env = self.isolated.subprocess_env(overrides=overrides)
        self.runner = ApmLifecycleRunner((str(binary),))
        self.project = self.isolated.work_root / project_dir
        (self.project / ".claude").mkdir(parents=True)
        # Claude Code's user config (where its folder-trust record lives).
        self.claude_json = (
            self.claude_dir if claude_config_dir is True else self.isolated.home
        ) / ".claude.json"
        if trusted and not isinstance(claude_config_dir, str):
            self.trust(self.project)
        plugin = self.isolated.work_root / "packages" / "kit"
        (plugin / ".claude-plugin").mkdir(parents=True)
        (plugin / ".claude-plugin/plugin.json").write_text(
            json.dumps({"name": "kit", "version": "1.0.0"}), encoding="utf-8"
        )
        (plugin / "skills/alpha").mkdir(parents=True)
        (plugin / "skills/alpha/SKILL.md").write_text(
            "---\nname: alpha\ndescription: alpha\n---\nalpha body.\n", encoding="utf-8"
        )
        self.plugin = plugin
        self.manifest([plugin.as_posix()])

    def manifest(self, deps: list[str]) -> None:
        lines = ["name: consumer", "version: 0.0.1", "targets: [claude]", "dependencies:"]
        lines += ["  apm:", *(f"    - {dep}" for dep in deps)] if deps else ["  apm: []"]
        (self.project / "apm.yml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    @property
    def known(self) -> Path:
        return self.claude_dir / "plugins" / "known_marketplaces.json"

    def trust(self, checkout: Path) -> None:
        """Record Claude Code's accepted folder-trust prompt for *checkout*."""
        data = json.loads(self.claude_json.read_text("utf-8")) if self.claude_json.exists() else {}
        projects = data.setdefault("projects", {})
        projects[str(checkout.resolve())] = {"hasTrustDialogAccepted": True}
        self.claude_json.parent.mkdir(parents=True, exist_ok=True)
        self.claude_json.write_text(json.dumps(data), encoding="utf-8")

    @property
    def receipt(self) -> Path:
        return self.isolated.config_root / "claude-known-marketplaces.json"

    def name(self, checkout: Path | None = None) -> str:
        """The marketplace name install derives for this project (no remote: apm.yml name)."""
        from apm_cli.native_plugins.scopes import project_marketplace_name

        return project_marketplace_name(checkout or self.project, None, None)

    def run(self, *args: str, cwd: Path | None = None) -> CommandResult:
        return self.runner.run(
            args, cwd=cwd or self.project, env=self.env, scenario_id=" ".join(args)
        )

    def ok(self, *args: str, cwd: Path | None = None) -> CommandResult:
        result = self.run(*args, cwd=cwd)
        assert result.returncode == 0, _evidence(result)
        return result

    def git(self, *args: str, cwd: Path | None = None) -> None:
        subprocess.run(
            ("git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args),
            cwd=cwd or self.project,
            env=self.env,
            check=True,
            capture_output=True,
        )

    def marketplace(self, checkout: Path | None = None) -> str:
        settings = json.loads(
            ((checkout or self.project) / ".claude/settings.json").read_text("utf-8")
        )
        (name,) = [k for k in settings["extraKnownMarketplaces"] if k.startswith("apm-p-")]
        assert settings["extraKnownMarketplaces"][name]["source"]["path"] == "./.agents/plugins"
        return name


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"


def _expected_entry(world: _World, checkout: Path | None = None) -> dict:
    location = str(((checkout or world.project) / ".agents/plugins").resolve())
    return {"source": {"source": "directory", "path": location}, "installLocation": location}


def _known(world: _World) -> dict:
    return json.loads(world.known.read_text("utf-8"))


@pytest.mark.parametrize("claude_config_dir", [False, True], ids=["home", "CLAUDE_CONFIG_DIR"])
def test_project_install_lists_the_marketplace_for_claude_with_its_absolute_path(
    tmp_path: Path, apm_binary_path: Path, claude_config_dir: bool
) -> None:
    """A fresh machine's install writes the absolute entry; a re-install changes no byte."""
    world = _World(tmp_path, apm_binary_path, claude_config_dir=claude_config_dir)
    assert not world.known.exists()

    world.ok("install", "--no-policy")

    name = world.marketplace()
    entry = _known(world)[name]
    assert {k: entry[k] for k in ("source", "installLocation")} == _expected_entry(world)
    if claude_config_dir:
        assert not (world.isolated.home / ".claude/plugins/known_marketplaces.json").exists()
    before = world.known.read_bytes()
    world.ok("install", "--no-policy")
    assert world.known.read_bytes() == before


def test_install_and_uninstall_touch_only_apms_entry(tmp_path: Path, apm_binary_path: Path) -> None:
    """Another marketplace survives install and uninstall; uninstall removes APM's entry."""
    world = _World(tmp_path, apm_binary_path)
    world.known.parent.mkdir(parents=True)
    world.known.write_text(json.dumps(_OTHER, indent=2) + "\n", encoding="utf-8")

    world.ok("install", "--no-policy")
    name = world.marketplace()
    assert set(_known(world)) == {name, *_OTHER}
    assert {k: _known(world)[k] for k in _OTHER} == _OTHER

    world.ok("uninstall", world.plugin.as_posix())

    assert _known(world) == _OTHER
    assert not (world.project / ".agents/plugins/kit").exists()


_WORKTREE_NOTICE = "This checkout is a git worktree: Claude Code may load the main checkout's copy"


@pytest.mark.parametrize("checkout", ["main", "worktree"])
def test_a_checkout_install_lists_its_own_plugin_root(
    tmp_path: Path, apm_binary_path: Path, checkout: str
) -> None:
    """#5180 outcome 1: an install in a worktree alone lists that worktree's own root,
    and warns that Claude Code may load the main checkout's copy; a main install does not."""
    world = _World(tmp_path, apm_binary_path)
    world.git("init", "-q", "--initial-branch=main")
    world.git("add", "-A")
    world.git("commit", "-q", "-m", "consumer")
    target = world.project
    if checkout == "worktree":
        target = world.isolated.work_root / "consumer-wt"
        world.git("worktree", "add", "-q", str(target), "-b", "wt")
        world.trust(target)

    result = world.ok("install", "--no-policy", cwd=target)

    entry = _known(world)[world.marketplace(target)]
    assert {k: entry[k] for k in ("source", "installLocation")} == _expected_entry(world, target)
    text = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert (f"[!] {_WORKTREE_NOTICE}" in text) is (checkout == "worktree"), text
    assert text.count(_WORKTREE_NOTICE) <= 1, text


def test_a_dry_run_install_writes_no_registry_entry(tmp_path: Path, apm_binary_path: Path) -> None:
    """``apm install --dry-run`` previews; it writes neither the registry nor APM's record."""
    world = _World(tmp_path, apm_binary_path)

    world.ok("install", "--dry-run", "--no-policy")

    assert not world.known.exists()
    assert not (world.isolated.home / ".apm" / "claude-known-marketplaces.json").exists()


def _text(result: CommandResult) -> str:
    return " ".join(f"{result.stdout}\n{result.stderr}".split())


def _seed(path: Path, content: bytes) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return content


def _foreign_entry(location: Path) -> dict:
    return {
        "source": {"source": "directory", "path": str(location)},
        "installLocation": str(location),
        "lastUpdated": "2026-01-01T00:00:00.000Z",
    }


def test_an_entry_of_the_same_name_naming_another_directory_is_kept(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R1: APM never replaces an entry it does not own for this checkout; it names it."""
    world = _World(tmp_path, apm_binary_path)
    elsewhere = world.isolated.work_root / "elsewhere" / ".agents" / "plugins"
    elsewhere.mkdir(parents=True)
    name = world.name()
    before = _seed(world.known, (json.dumps({name: _foreign_entry(elsewhere)}) + "\n").encode())

    result = world.ok("install", "--no-policy")

    assert world.marketplace() == name
    assert world.known.read_bytes() == before
    assert not world.receipt.exists()
    text = _text(result)
    assert (
        f"[!] {world.known} lists marketplace '{name}' at {elsewhere}, another checkout" in text
    ), _evidence(result)


def test_two_clones_of_one_project_never_overwrite_each_other(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R1: a second clone keeps the first clone's entry and warns; nothing is swapped."""
    world = _World(tmp_path, apm_binary_path)
    world.ok("install", "--no-policy")
    first, receipt = world.known.read_bytes(), world.receipt.read_bytes()
    clone = world.isolated.work_root / "clone"
    (clone / ".claude").mkdir(parents=True)
    shutil.copy2(world.project / "apm.yml", clone / "apm.yml")

    world.trust(clone)

    result = world.ok("install", "--no-policy", cwd=clone)

    assert world.marketplace(clone) == world.marketplace()
    assert world.known.read_bytes() == first
    assert world.receipt.read_bytes() == receipt
    # Same plugin bytes in both clones: one info line, no warning (#6431).
    text = _text(result)
    assert f"[i] {world.known} lists marketplace '{world.name()}' at " in text, _evidence(result)
    assert "with the same plugins" in text and "another checkout" in text
    assert "[!] " + str(world.known) not in text, _evidence(result)


def test_a_relative_claude_config_dir_warns_and_the_install_succeeds(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R2: the registry sync runs after the settings commit and never fails the command."""
    world = _World(tmp_path, apm_binary_path, claude_config_dir="relative/claude")

    result = world.ok("install", "--no-policy")

    assert (world.project / ".agents/plugins/kit").is_dir()
    assert not (world.isolated.home / ".claude/plugins/known_marketplaces.json").exists()
    assert not (world.project / "relative").exists()
    assert not world.receipt.exists()
    assert "CLAUDE_CONFIG_DIR" in _text(result), _evidence(result)


@pytest.mark.parametrize("linked", ["claude-dir", "plugins-dir", "registry"])
def test_a_linked_registry_path_is_never_written(
    tmp_path: Path, apm_binary_path: Path, linked: str
) -> None:
    """F1: as for MCP user configs, a linked component means a warning and no write."""
    world = _World(tmp_path, apm_binary_path)
    outside = world.isolated.work_root / "outside"
    content = (json.dumps(_OTHER, indent=2) + "\n").encode()
    if linked == "claude-dir":
        _seed(outside / "plugins/known_marketplaces.json", content)
        link, to = world.claude_dir, outside
    elif linked == "plugins-dir":
        _seed(outside / "known_marketplaces.json", content)
        world.claude_dir.mkdir(parents=True)
        link, to = world.claude_dir / "plugins", outside
    else:
        _seed(outside / "known.json", content)
        (world.claude_dir / "plugins").mkdir(parents=True)
        link, to = world.known, outside / "known.json"
    try:
        link.symlink_to(to, target_is_directory=to.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")
    before = {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()}

    result = world.ok("install", "--no-policy")

    assert {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()} == before
    assert link.is_symlink()
    assert not world.receipt.exists()
    assert "symbolic link" in _text(result), _evidence(result)


@pytest.mark.parametrize(
    "content",
    [b"{not json\n", b"[]\n", b'{\n  // a comment\n  "x": {}\n}\n'],
    ids=["malformed", "non-object", "jsonc"],
)
def test_a_registry_apm_cannot_parse_is_left_unchanged(
    tmp_path: Path, apm_binary_path: Path, content: bytes
) -> None:
    world = _World(tmp_path, apm_binary_path)
    _seed(world.known, content)

    result = world.ok("install", "--no-policy")

    assert world.known.read_bytes() == content
    assert not world.receipt.exists()
    assert "did not update Claude Code's marketplace registry" in _text(result), _evidence(result)


@pytest.mark.parametrize("receipt", ["other-root", "missing"])
def test_uninstall_removes_only_an_entry_the_receipt_owns_for_this_root(
    tmp_path: Path, apm_binary_path: Path, receipt: str
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.ok("install", "--no-policy")
    name = world.marketplace()
    if receipt == "missing":
        world.receipt.unlink()
    else:
        world.receipt.write_text(
            json.dumps({"version": 1, "entries": {name: "/elsewhere/.agents/plugins"}}),
            encoding="utf-8",
        )
    known = world.known.read_bytes()

    world.ok("uninstall", world.plugin.as_posix())

    assert world.known.read_bytes() == known
    assert name in _known(world)


def test_an_unreadable_receipt_is_never_overwritten(tmp_path: Path, apm_binary_path: Path) -> None:
    """N1: an unreadable receipt is not an empty one: APM skips with a warning."""
    world = _World(tmp_path, apm_binary_path)
    receipt = _seed(world.receipt, b"{unreadable\n")

    installed = world.ok("install", "--no-policy")

    assert world.receipt.read_bytes() == receipt
    assert not world.known.exists()
    assert "receipt" in _text(installed), _evidence(installed)
    world.receipt.unlink()
    world.ok("install", "--no-policy")
    known = world.known.read_bytes()
    _seed(world.receipt, receipt)

    removed = world.ok("uninstall", world.plugin.as_posix())

    assert world.receipt.read_bytes() == receipt
    assert world.known.read_bytes() == known
    assert "receipt" in _text(removed), _evidence(removed)


def test_a_unicode_and_space_root_is_recorded_as_is(tmp_path: Path, apm_binary_path: Path) -> None:
    """F2: the absolute root keeps its characters; re-install changes no byte."""
    world = _World(tmp_path, apm_binary_path, project_dir="proj \u00e9 x")

    world.ok("install", "--no-policy")

    name = world.marketplace()
    entry = _known(world)[name]
    assert {k: entry[k] for k in ("source", "installLocation")} == _expected_entry(world)
    assert "proj \u00e9 x".encode() in world.known.read_bytes()
    before = world.known.read_bytes()
    world.ok("install", "--no-policy")
    assert world.known.read_bytes() == before
    world.ok("uninstall", world.plugin.as_posix())
    assert name not in _known(world)


_TRUST_HINT = "Open the folder in Claude and accept the trust prompt, then run 'apm install'"


def test_an_untrusted_checkout_is_not_listed_and_gets_the_trust_hint(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Trust scope: without Claude Code's folder trust, APM writes no registry entry."""
    world = _World(tmp_path, apm_binary_path, trusted=False)

    result = world.ok("install", "--no-policy")

    assert (world.project / ".agents/plugins/kit").is_dir()
    assert not world.known.exists()
    assert not world.receipt.exists()
    assert _TRUST_HINT in _text(result), _evidence(result)


def test_trust_is_read_from_claude_config_dir_when_set(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Trust recorded in ~/.claude.json does not count while CLAUDE_CONFIG_DIR is set."""
    world = _World(tmp_path, apm_binary_path, claude_config_dir=True, trusted=False)
    home_config = world.isolated.home / ".claude.json"
    home_config.write_text(
        json.dumps({"projects": {str(world.project.resolve()): {"hasTrustDialogAccepted": True}}}),
        encoding="utf-8",
    )

    untrusted = world.ok("install", "--no-policy")

    assert not world.known.exists()
    assert _TRUST_HINT in _text(untrusted), _evidence(untrusted)
    world.trust(world.project)
    world.ok("install", "--no-policy")
    assert world.marketplace() in _known(world)


def test_a_malformed_claude_config_counts_as_untrusted(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.claude_json.write_text("{not json", encoding="utf-8")

    result = world.ok("install", "--no-policy")

    assert not world.known.exists()
    assert world.claude_json.read_text("utf-8") == "{not json"
    assert _TRUST_HINT in _text(result), _evidence(result)


@pytest.mark.parametrize("origin", ["fork", "same"])
def test_a_fork_clone_lists_the_teams_marketplace_on_its_first_install(
    tmp_path: Path, apm_binary_path: Path, origin: str
) -> None:
    """#6609: a clone whose origin names another repository (a fork) lists the team's
    committed marketplace name at its own root, so Claude's first session loads the
    plugins; committed files stay byte-identical. Control: a same-origin clone elsewhere."""
    team = _World(tmp_path, apm_binary_path)
    team.git("init", "-q", "--initial-branch=main")
    team.git("remote", "add", "origin", "https://github.com/team/consumer.git")
    team.ok("install", "--no-policy")
    team.git("add", "-A")
    team.git("commit", "-q", "-m", "team")
    committed = team.marketplace()
    clone = team.isolated.work_root / "elsewhere" / "consumer"
    team.git("clone", "-q", str(team.project), str(clone))
    url = "https://github.com/fork/consumer.git" if origin == "fork" else _TEAM_URL
    team.git("remote", "set-url", "origin", url, cwd=clone)
    team.trust(clone)
    # A contributor's own machine: no registry entry and no receipt yet.
    team.known.unlink()
    team.receipt.unlink()

    result = team.ok("install", "--no-policy", cwd=clone)

    assert team.marketplace(clone) == committed
    entry = _known(team)[committed]
    assert {k: entry[k] for k in ("source", "installLocation")} == _expected_entry(team, clone)
    diff = subprocess.run(
        ("git", "status", "--porcelain"), cwd=clone, capture_output=True, text=True, check=True
    )
    assert diff.stdout == "", diff.stdout
    text = _text(result)
    assert "own marketplace name is" not in text, _evidence(result)
    listed = f"[i] Listed marketplace '{committed}' from apm.lock.yaml for Claude Code"
    assert text.count(listed) == (1 if origin == "fork" else 0), _evidence(result)
    assert (team.name(clone) == committed) is (origin == "same")


_TEAM_URL = "https://github.com/team/consumer.git"


def test_a_failed_uninstall_cleanup_converges_on_the_next_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5258: uninstall could not remove APM's entry (a linked plugins/ directory), so it
    kept the receipt; once the link is gone, the next command removes exactly that entry."""
    world = _World(tmp_path, apm_binary_path)
    world.ok("install", "--no-policy")
    name = world.marketplace()
    _seed(world.known, json.dumps({**_OTHER, **_known(world)}, indent=2).encode("utf-8") + b"\n")
    plugins = world.known.parent
    real = plugins.with_name("plugins-real")
    plugins.rename(real)
    plugins.symlink_to(real, target_is_directory=True)

    failed = world.ok("uninstall", world.plugin.as_posix())
    assert "did not update Claude Code's marketplace registry" in _text(failed), _evidence(failed)
    plugins.unlink()
    real.rename(plugins)
    assert name in _known(world)
    before = world.known.read_bytes()
    world.ok("lock")
    assert world.known.read_bytes() == before, "apm lock writes only the lockfile"

    result = world.ok("install", "--no-policy")

    assert "Traceback" not in _text(result), _evidence(result)
    assert set(_known(world)) == set(_OTHER), _evidence(result)
    assert not world.receipt.exists() or name not in json.dumps(
        json.loads(world.receipt.read_text("utf-8"))
    )


_ROOT_HINT = (
    "[i] Claude Code loads this project's plugins only in sessions started at the project root"
)


def test_the_first_registering_install_names_the_project_root_rule_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6443: Claude Code reads .claude/settings.json only from a session's start directory.

    The install that first registers the project marketplace says so once; a
    later install, which registers nothing new, stays silent.
    """
    world = _World(tmp_path, apm_binary_path)

    first = world.ok("install", "--no-policy")
    again = world.ok("install", "--no-policy")

    assert world.marketplace().startswith("apm-p-")
    assert " ".join(first.stdout.split()).count(_ROOT_HINT) == 1, _evidence(first)
    assert _ROOT_HINT not in " ".join(f"{again.stdout} {again.stderr}".split()), _evidence(again)


def test_no_project_marketplace_means_no_project_root_hint(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6443: without a project-scope plugin nothing is registered, so no hint."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest([])

    result = world.ok("install", "--no-policy")

    assert "extraKnownMarketplaces" not in (
        (world.project / ".claude/settings.json").read_text("utf-8")
        if (world.project / ".claude/settings.json").exists()
        else ""
    )
    assert _ROOT_HINT not in _text(result), _evidence(result)


def test_a_user_scope_plugin_install_prints_no_project_root_hint(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6443: user-scope plugins load in every session, so the hint is project-scope only."""
    world = _World(tmp_path, apm_binary_path)
    root = world.isolated.config_root
    root.mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(
        "name: user\nversion: 0.0.1\ntargets: [claude]\n"
        f"dependencies:\n  apm:\n    - {world.plugin.as_posix()}\n",
        encoding="utf-8",
    )

    result = world.ok("install", "--global", "--no-policy")

    assert (world.isolated.home / ".agents/plugins/kit").is_dir(), _evidence(result)
    assert _ROOT_HINT not in _text(result), _evidence(result)


def test_a_clone_with_different_plugins_warns_and_audit_reports_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6431: the second clone's plugins differ; install warns, audit names one WARN check."""
    world = _World(tmp_path, apm_binary_path)
    world.ok("install", "--no-policy")
    first = world.known.read_bytes()
    clone = world.isolated.work_root / "clone"
    (clone / ".claude").mkdir(parents=True)
    changed = world.isolated.work_root / "packages" / "kit2"
    shutil.copytree(world.plugin, changed)
    (changed / "skills/alpha/SKILL.md").write_text(
        "---\nname: alpha\ndescription: alpha\n---\nalpha body v2.\n", encoding="utf-8"
    )
    (clone / "apm.yml").write_text(
        (world.project / "apm.yml")
        .read_text("utf-8")
        .replace(world.plugin.as_posix(), changed.as_posix()),
        encoding="utf-8",
    )
    world.trust(clone)

    result = world.ok("install", "--no-policy", cwd=clone)

    text = _text(result)
    other = str((world.project / ".agents/plugins").resolve())
    assert f"[!] {world.known} lists marketplace '{world.name()}' at {other}" in text, _evidence(
        result
    )
    assert "Sessions started in this checkout load its own plugin files and skills" in text
    assert f"but run plugin hooks from {other}, the last checkout" in text
    assert (
        "then run 'apm install' to have Claude Code resolve the marketplace from this checkout."
        in text
    )
    assert world.known.read_bytes() == first  # another checkout's entry is never edited

    audit = world.run("audit", "--ci", "--no-policy", cwd=clone)
    plain = world.run("audit", cwd=clone)
    assert audit.returncode == 0, _evidence(audit)
    assert "claude-shared-marketplace" in _text(audit), _evidence(audit)
    assert "advisory warning(s); they never fail the audit." in _text(audit), _evidence(audit)
    assert plain.returncode == 0, _evidence(plain)
    assert f"[!] claude-shared-marketplace: {world.known} lists marketplace" in plain.stderr
    # An advisory check (#6355's owner): SARIF carries it at level warning, exit unchanged.
    sarif = world.run("audit", "--ci", "--no-policy", "-f", "sarif", cwd=clone)
    assert sarif.returncode == 0, _evidence(sarif)
    results = json.loads(sarif.stdout)["runs"][0]["results"]
    (shared,) = [r for r in results if r["ruleId"] == "claude-shared-marketplace"]
    assert shared["level"] == "warning", _evidence(sarif)
    # The SARIF text names the other checkout and carries the remedy.
    assert other in shared["message"]["text"], shared
    assert "then run 'apm install' to have Claude Code resolve" in shared["message"]["text"]
    report = json.loads(world.run("audit", "--ci", "--no-policy", "-f", "json", cwd=clone).stdout)
    (check,) = [c for c in report["checks"] if c["name"] == "claude-shared-marketplace"]
    assert check["passed"] is True and check.get("warned") is True, check

    # The remedy (Claude's own removal, done here by deleting the key), then install here.
    known = json.loads(world.known.read_text("utf-8"))
    del known[world.name()]
    world.known.write_text(json.dumps(known) + "\n", encoding="utf-8")
    after = world.ok("install", "--no-policy", cwd=clone)
    assert "claude-shared-marketplace" not in _text(after)
    entry = _known(world)[world.name()]
    assert entry["source"]["path"] == str((clone / ".agents/plugins").resolve())
    receipt = json.loads(world.receipt.read_text("utf-8"))["entries"]
    assert [r["root"] for r in receipt.values()] == [str((clone / ".agents/plugins").resolve())]


@pytest.mark.parametrize("argv", [("install",), ("install", "--no-policy")], ids=["replay", "full"])
@pytest.mark.parametrize("entry", ["this", "another"])
def test_an_install_reads_the_claude_registry_once(
    tmp_path: Path, apm_engine_command: tuple[str, ...], entry: str, argv: tuple[str, ...]
) -> None:
    """#6431: the replay check and the full install share one read of the registry, whether
    its entry names this checkout or another one, on the replay path and the full path."""
    from tests.fixtures.perf.counters import run_counted

    world = _World(tmp_path, Path(apm_engine_command[0]))
    world.runner = ApmLifecycleRunner(apm_engine_command)
    name = world.name()
    location = (
        world.project / ".agents" / "plugins"
        if entry == "this"
        else world.isolated.work_root / "elsewhere" / ".agents" / "plugins"
    )
    location.mkdir(parents=True, exist_ok=True)
    before = _seed(
        world.known, (json.dumps({name: _foreign_entry(location.resolve())}) + "\n").encode()
    )
    world.ok("install")  # converged: the counted run below may replay

    env = {**world.env, "APM_PERF_COUNT_OPENED": "known_marketplaces.json"}
    result, counts = run_counted(
        [*apm_engine_command, *argv], cwd=world.project, env=env, log=tmp_path / "count.jsonl"
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert counts["fs"].get("opened.known_marketplaces.json") == 1, (counts["fs"], result.stderr)
    assert world.known.read_bytes() == before
