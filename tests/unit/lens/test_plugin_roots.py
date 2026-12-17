"""``apm list NAME`` / ``apm list FOLDER``: in-place native plugin roots vs the lock fingerprint.

Each case builds a real project and home on disk (lock, settings, plugin root)
and drives the real ``apm list`` command in process. The oracle is the
separate text note after the copy rows; rows, totals, exits and JSON stay as
they were.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.claude_plugins.admission import fingerprint_native_claude_source
from apm_cli.cli import cli
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.native_plugins.record import NativePluginRecord

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise(
        "P-OWN-claude-native-plugin-registration",
        "P-LAW-list.honesty_vocabulary",
        "P-LAW-list.ci_isolation",
        "P-LAW-list.read_only",
        "P-LAW-list.target_is_filter",
    ),
]

PLUGIN = "review"
PROJECT_MARKET = "apm-p-1234abcd"
USER_MARKET = "apm-u-1234abcd"
HEADER = "Native plugin roots, compared with apm.lock.yaml (not counted above):"
CASES = [
    ("claude", "user"),
    ("claude", "project"),
    ("copilot", "user"),
    ("copilot", "project"),
]

_OPENED: list[str] | None = None
# One-shot action run on the first open of a matching path (a mid-read swap).
_ON_OPEN: list = []
# One-shot action run on a later path listing of a matching directory (a mid-walk
# growth): [path, listings to let pass first, action].
_ON_LIST: list = []


def _audit(event: str, args: tuple) -> None:
    if _ON_LIST and event == "os.scandir" and args and isinstance(args[0], (str, os.PathLike)):
        path, skip, action = _ON_LIST[0]
        if os.fsdecode(args[0]) == path:
            if skip:
                _ON_LIST[0] = (path, skip - 1, action)
            else:
                _ON_LIST.clear()
                action()
    if _ON_OPEN and event == "open" and args and isinstance(args[0], (str, os.PathLike)):
        suffix, action = _ON_OPEN[0]
        name = os.fsdecode(args[0])
        # The digest opens members relative to their verified directory (dir_fd).
        relative = not os.path.isabs(name) and suffix.endswith(os.sep + name)
        if name.endswith(suffix) or relative:
            _ON_OPEN.clear()
            action()
    if _OPENED is None:
        return
    if event == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
        _OPENED.append(os.fsdecode(args[0]))
    elif event in ("os.scandir", "os.listdir") and args and args[0] is not None:
        if isinstance(args[0], (str, bytes, os.PathLike)):
            _OPENED.append(os.fsdecode(args[0]))


sys.addaudithook(_audit)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _plugin(root: Path) -> None:
    _write(root / ".claude-plugin" / "plugin.json", json.dumps({"name": PLUGIN}) + "\n")
    _write(root / "skills" / PLUGIN / "SKILL.md", "---\nname: review\n---\nReview code.\n")
    _write(root / "bin" / "run.sh", "#!/bin/sh\necho run\n")
    (root / "bin" / "run.sh").chmod(0o755)


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path / "home"
        self.proj = tmp_path / "proj"
        self.home.mkdir()
        (self.proj / ".git").mkdir(parents=True)

    def base(self, scope: str) -> Path:
        return self.proj if scope == "project" else self.home

    def plugins(self, scope: str) -> Path:
        return self.base(scope) / ".agents" / "plugins"

    def root(self, scope: str, name: str = PLUGIN) -> Path:
        return self.plugins(scope) / name

    def market(self, scope: str) -> str:
        return PROJECT_MARKET if scope == "project" else USER_MARKET

    def market_path(self, scope: str) -> str:
        return "./.agents/plugins" if scope == "project" else str(self.plugins(scope))

    def lock_path(self, scope: str) -> Path:
        return (
            self.proj / "apm.lock.yaml"
            if scope == "project"
            else self.home / ".apm" / "apm.lock.yaml"
        )

    def settings(self, harness: str, scope: str) -> Path:
        if scope == "user":
            return self.home / f".{harness}" / "settings.json"
        if harness == "claude":
            return self.proj / ".claude" / "settings.json"
        return self.proj / ".github" / "copilot" / "settings.json"

    def lock(
        self,
        harness: str,
        scope: str,
        names: tuple[str, ...] = (PLUGIN,),
        *,
        declared: list[str] | None | bool = True,
        target_subset: list[str] | None = None,
        market_path: str | None = None,
    ) -> None:
        lock = LockFile()
        for name in names:
            dep = LockedDependency(
                repo_url=f"_local/{name}",
                source="local",
                local_path=f"./plugins/{name}",
                package_type="agent_plugin" if harness == "copilot" else "claude_plugin",
                target_subset=list(target_subset or []),
            )
            root = self.root(scope, name)
            digest = (
                fingerprint_native_claude_source(root, portable=scope == "project")
                if root.is_dir()
                else f"sha256:{'0' * 64}"
            )
            dep.native_plugin = NativePluginRecord(
                name, digest, self.market(scope), market_path or self.market_path(scope)
            )
            dep.native_declared = [harness] if declared is True else declared or None
            lock.add_dependency(dep)
        path = self.lock_path(scope)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock.write(path)

    def declare(
        self,
        harness: str,
        scope: str,
        *,
        market: str | None = None,
        path: str | None = None,
        settings: Path | None = None,
    ) -> None:
        market = market or self.market(scope)
        target = settings or self.settings(harness, scope)
        document = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
        document.setdefault("extraKnownMarketplaces", {})[market] = {
            "source": {"source": "directory", "path": path or self.market_path(scope)}
        }
        document.setdefault("enabledPlugins", {})[f"{PLUGIN}@{market}"] = True
        _write(target, json.dumps(document, indent=2) + "\n")

    def install(self, harness: str, scope: str) -> Path:
        if harness == "copilot":
            # A Copilot project signal, so apm list reads Copilot's documented files.
            _write(self.proj / ".github" / "copilot-instructions.md", "Be brief.\n")
        root = self.root(scope)
        _plugin(root)
        self.lock(harness, scope)
        self.declare(harness, scope)
        return root


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    w = World(tmp_path)
    monkeypatch.setenv("HOME", str(w.home))
    monkeypatch.setenv("USERPROFILE", str(w.home))
    for var in (
        "CI",
        "GITHUB_ACTIONS",
        "TF_BUILD",
        "JENKINS_URL",
        "BUILD_ID",
        "GITLAB_CI",
        "APM_HOME",
        "CLAUDE_CONFIG_DIR",
        "COPILOT_HOME",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(w.proj)
    return w


def _list(*args: str):
    return CliRunner().invoke(cli, ["list", *args], catch_exceptions=False)


def _note(output: str) -> list[str]:
    """The note's lines, with each wrapped continuation joined back to its line."""
    lines = output.splitlines()
    assert HEADER in lines, output
    assert all(len(line) <= 80 for line in lines if " scope): " in line), output
    note: list[str] = []
    for line in lines[lines.index(HEADER) + 1 :]:
        if not line.startswith("  "):
            break
        if line.startswith("      "):
            note[-1] += " " + line.strip()
        else:
            note.append(line)
    return note


def _label(harness: str, scope: str) -> str:
    return f"  {PLUGIN} ({harness}, {scope} scope):"


@pytest.mark.parametrize(("harness", "scope"), CASES)
def test_an_intact_root_matches(world: World, harness: str, scope: str) -> None:
    world.install(harness, scope)
    result = _list(PLUGIN)
    assert result.exit_code == 0, result.output
    note = _note(result.output)
    assert note[0] == f"{_label(harness, scope)} matches"


@pytest.mark.parametrize(("harness", "scope"), CASES)
def test_one_byte_changed_at_equal_length_is_modified(
    world: World, harness: str, scope: str
) -> None:
    root = world.install(harness, scope)
    skill = root / "skills" / PLUGIN / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8").replace("Review", "Reviev"), "utf-8")
    note = _note(_list(PLUGIN).output)
    assert note[0] == f"{_label(harness, scope)} modified"


@pytest.mark.parametrize(("harness", "scope"), CASES)
def test_a_removed_root_with_its_record_and_setting_kept_is_unverifiable(
    world: World, harness: str, scope: str
) -> None:
    root = world.install(harness, scope)
    shutil.rmtree(root)
    note = _note(_list(PLUGIN).output)
    assert note[0] == f"{_label(harness, scope)} unverifiable: the root is not on disk"


@pytest.mark.parametrize(
    ("harness", "scope", "word"),
    [
        ("claude", "user", "modified"),
        ("copilot", "user", "modified"),
        ("claude", "project", "matches"),
        ("copilot", "project", "matches"),
    ],
)
@pytest.mark.skipif(os.name == "nt", reason="the exec bit is POSIX-only")
def test_a_mode_only_change_follows_the_scope_digest_rule(
    world: World, harness: str, scope: str, word: str
) -> None:
    root = world.install(harness, scope)
    (root / "bin" / "run.sh").chmod(0o644)
    note = _note(_list(PLUGIN).output)
    assert note[0] == f"{_label(harness, scope)} {word}"


def test_a_settings_entry_resolving_to_another_checkout_is_unverifiable_and_named(
    world: World, tmp_path: Path
) -> None:
    world.install("claude", "user")
    other = tmp_path / "other" / ".agents" / "plugins"
    _plugin(other / PLUGIN)
    world.declare("claude", "user", path=str(other))
    token = _record()
    note = _note(_list(PLUGIN).output)
    opened = _stop(token)
    assert note == [
        f"{_label('claude', 'user')} unverifiable: its settings entry resolves to another"
        " folder, not read",
        f"    {(other / PLUGIN).as_posix()}",
    ]
    assert not [path for path in opened if path.startswith(str(other))]


def test_claudes_marketplace_record_for_another_checkout_is_unverifiable_and_named(
    world: World, tmp_path: Path
) -> None:
    world.install("claude", "project")
    other = tmp_path / "main" / ".agents" / "plugins"
    _plugin(other / PLUGIN)
    _write(
        world.home / ".claude" / "plugins" / "known_marketplaces.json",
        json.dumps(
            {
                PROJECT_MARKET: {
                    "source": {"source": "directory", "path": str(other)},
                    "installLocation": str(other),
                }
            }
        ),
    )
    note = _note(_list(PLUGIN).output)
    assert note == [
        f"{_label('claude', 'project')} unverifiable: Claude Code's marketplace record resolves"
        " to another folder, not read",
        f"    {(other / PLUGIN).as_posix()}",
    ]


def test_two_settings_entries_binding_the_plugin_are_ambiguous(world: World) -> None:
    world.install("copilot", "project")
    world.declare(
        "copilot",
        "project",
        market="apm-p-feedbeef",
        settings=world.proj / ".claude" / "settings.json",
    )
    note = _note(_list(PLUGIN).output)
    assert note[0] == (
        f"{_label('copilot', 'project')} unverifiable: more than one settings entry binds it"
    )


def test_a_lock_record_without_a_fingerprint_is_unverifiable(world: World) -> None:
    world.install("claude", "project")
    lock = world.lock_path("project")
    text = lock.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if "fingerprint:" not in line]
    lock.write_text("\n".join(lines) + "\n", encoding="utf-8")
    note = _note(_list(PLUGIN).output)
    assert note[0] == (
        f"{_label('claude', 'project')} unverifiable: apm.lock.yaml records no fingerprint for it"
    )


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_link_inside_the_root_is_unverifiable(world: World, tmp_path: Path) -> None:
    root = world.install("claude", "user")
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n", encoding="utf-8")
    (root / "skills" / "linked.md").symlink_to(outside)
    token = _record()
    note = _note(_list(PLUGIN).output)
    opened = _stop(token)
    assert note[0] == f"{_label('claude', 'user')} unverifiable: the root holds a link"
    assert str(outside) not in opened


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_root_reached_through_a_linked_folder_is_unverifiable_and_not_read(
    world: World, tmp_path: Path, monkeypatch
) -> None:
    world.install("claude", "project")
    elsewhere = tmp_path / "elsewhere"
    shutil.move(str(world.proj / ".agents"), str(elsewhere))
    (world.proj / ".agents").symlink_to(elsewhere, target_is_directory=True)
    monkeypatch.setenv("CI", "true")
    token = _record()
    note = _note(_list(PLUGIN).output)
    opened = _stop(token)
    assert note == [
        f"{_label('claude', 'project')} unverifiable: the root is reached through a link"
    ]
    plugins = f"{os.sep}.agents{os.sep}plugins"
    assert not [path for path in opened if plugins in path]
    assert not [path for path in opened if path.startswith(str(elsewhere))]


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_linked_agents_folder_under_a_linked_home_is_unverifiable_and_not_read(
    world: World, tmp_path: Path, monkeypatch
) -> None:
    """The boundary stays at the matching HOME spelling, so .agents itself is checked."""
    linked_home = tmp_path / "linked-home"
    linked_home.symlink_to(world.home, target_is_directory=True)
    monkeypatch.setenv("HOME", str(linked_home))
    _plugin(world.root("user"))
    world.lock("claude", "user", market_path=str(linked_home / ".agents" / "plugins"))
    world.declare("claude", "user", path=str(linked_home / ".agents" / "plugins"))
    elsewhere = tmp_path / "elsewhere"
    shutil.move(str(world.home / ".agents"), str(elsewhere))
    (world.home / ".agents").symlink_to(elsewhere, target_is_directory=True)
    token = _record()
    note = _note(_list(PLUGIN).output)
    opened = _stop(token)
    assert note[0] == f"{_label('claude', 'user')} unverifiable: the root is reached through a link"
    assert not [path for path in opened if path.startswith(str(elsewhere))]


def test_an_unreadable_claude_marketplace_record_is_unverifiable(world: World) -> None:
    world.install("claude", "project")
    _write(world.home / ".claude" / "plugins" / "known_marketplaces.json", "{not json")
    note = _note(_list(PLUGIN).output)
    assert note == [
        f"{_label('claude', 'project')} unverifiable: Claude Code's marketplace record could"
        " not be read"
    ]


def test_a_package_only_match_shows_the_note() -> None:
    from apm_cli.lens import render
    from apm_cli.lens.plugin_roots import RootCheck

    from ._list_fixtures import _s1

    inv = _s1(roots={"project": "/w/home/src/billing-api"})
    check = RootCheck(PLUGIN, "claude", "project", "matches", "", "/w/home/src/billing-api/x")
    text = render.text(inv, render.RenderOptions(name="review-kit", plugin_roots=(check,)))
    assert text.startswith("APM package ")
    assert _note(text) == [f"{_label('claude', 'project')} matches", "    ./x"]


@pytest.mark.skipif(os.name != "nt", reason="junctions exist on Windows only")
def test_a_junction_as_the_plugin_root_is_unverifiable_and_not_read(
    world: World, tmp_path: Path
) -> None:
    import _winapi

    root = world.install("claude", "user")
    outside = tmp_path / "outside-root"
    shutil.move(str(root), str(outside))
    _winapi.CreateJunction(str(outside), str(root))
    token = _record()
    note = _note(_list(PLUGIN).output)
    opened = _stop(token)
    assert note[0] == f"{_label('claude', 'user')} unverifiable: the root is a link"
    assert not [path for path in opened if path.startswith(str(outside))]


@pytest.mark.skipif(os.name != "nt", reason="junctions exist on Windows only")
def test_a_junction_inside_the_root_is_unverifiable_and_not_descended(
    world: World, tmp_path: Path
) -> None:
    import _winapi

    root = world.install("claude", "user")
    outside = tmp_path / "outside-dir"
    _write(outside / "secret.md", "secret\n")
    _winapi.CreateJunction(str(outside), str(root / "skills" / "linked"))
    token = _record()
    note = _note(_list(PLUGIN).output)
    opened = _stop(token)
    assert note[0] == f"{_label('claude', 'user')} unverifiable: the root holds a link"
    assert not [path for path in opened if "linked" in path or path.startswith(str(outside))]


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_file_swapped_for_a_link_during_the_digest_is_unverifiable(
    world: World, tmp_path: Path
) -> None:
    root = world.install("claude", "user")
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n", encoding="utf-8")
    skill = root / "skills" / PLUGIN / "SKILL.md"

    def swap() -> None:
        skill.unlink()
        skill.symlink_to(outside)

    _ON_OPEN.append((os.path.join(".claude-plugin", "plugin.json"), swap))
    try:
        note = _note(_list(PLUGIN).output)
    finally:
        _ON_OPEN.clear()
    assert skill.is_symlink()
    assert note[0] == f"{_label('claude', 'user')} unverifiable: a file could not be read"


def test_an_old_lock_row_narrowed_by_targets_is_checked_for_its_targets_only(
    world: World,
) -> None:
    # Copilot also reads .claude/settings.json at project scope; targets: [claude]
    # and no native_declared (an older lock) must still keep Copilot out.
    _write(world.proj / ".github" / "copilot-instructions.md", "Be brief.\n")
    _plugin(world.root("project"))
    world.lock("claude", "project", declared=None, target_subset=["claude"])
    world.declare("claude", "project")
    note = _note(_list(PLUGIN).output)
    assert [line for line in note if line.startswith(f"  {PLUGIN} (")] == [
        f"{_label('claude', 'project')} matches"
    ]


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_lock_record_naming_another_marketplace_folder_is_refused_unread(
    world: World, tmp_path: Path, scope: str
) -> None:
    other = tmp_path / "other-checkout" / ".agents" / "plugins"
    _plugin(other / PLUGIN)
    _plugin(world.root(scope))
    world.lock("claude", scope, market_path=str(other))
    world.declare("claude", scope)
    token = _record()
    note = _note(_list(PLUGIN).output)
    opened = _stop(token)
    assert note[:2] == [
        f"{_label('claude', scope)} unverifiable: apm.lock.yaml records another marketplace"
        " folder, not read",
        f"    {(other / PLUGIN).as_posix()}",
    ]
    assert not [path for path in opened if path.startswith(str(other))]
    root = str(world.root(scope))
    assert not [path for path in opened if path.startswith(root + os.sep)]


def test_claudes_record_with_a_source_elsewhere_is_unverifiable_even_if_installed_here(
    world: World, tmp_path: Path
) -> None:
    world.install("claude", "project")
    other = tmp_path / "main" / ".agents" / "plugins"
    here = world.plugins("project")
    _write(
        world.home / ".claude" / "plugins" / "known_marketplaces.json",
        json.dumps(
            {
                PROJECT_MARKET: {
                    "source": {"source": "directory", "path": str(other)},
                    "installLocation": str(here),
                }
            }
        ),
    )
    note = _note(_list(PLUGIN).output)
    assert note == [
        f"{_label('claude', 'project')} unverifiable: Claude Code's marketplace record resolves"
        " to another folder, not read",
        f"    {(other / PLUGIN).as_posix()}",
    ]


def test_a_lock_only_plugin_with_no_settings_entry_is_named_on_the_not_found_path(
    world: World,
) -> None:
    _plugin(world.root("project"))
    world.lock("claude", "project")
    result = _list(PLUGIN)
    assert result.exit_code == 1, result.output
    assert result.output.splitlines()[0] == f"{PLUGIN}: not found"
    assert _note(result.output)[0] == (
        f"{_label('claude', 'project')} unverifiable: no settings entry binds it"
    )


def test_an_unreadable_file_is_unverifiable(world: World) -> None:
    world.install("claude", "user")

    def refuse() -> None:
        raise PermissionError(13, "Permission denied")

    _ON_OPEN.append((os.path.join("skills", PLUGIN, "SKILL.md"), refuse))
    try:
        note = _note(_list(PLUGIN).output)
    finally:
        _ON_OPEN.clear()
    assert note[0] == f"{_label('claude', 'user')} unverifiable: a file could not be read"


def test_an_exhausted_budget_is_unverifiable(world: World) -> None:
    from apm_cli.lens.plugin_roots import MAX_ROOT_ENTRIES

    root = world.root("project")
    for index in range(MAX_ROOT_ENTRIES):
        _write(root / "data" / f"{index:05d}.txt", "x")
    world.install("copilot", "project")
    note = _note(_list(PLUGIN).output)
    assert note[0] == (
        f"{_label('copilot', 'project')} unverifiable: the root is over the read budget"
    )


@pytest.mark.parametrize("growth", ["entries", "depth"])
def test_a_tree_that_outgrows_the_walk_budget_after_sizing_is_never_digested(
    world: World, growth: str
) -> None:
    """The digest's own listing stops at the preflight's entry and depth budget (#6342)."""
    from apm_cli.lens.plugin_roots import MAX_ROOT_DEPTH, MAX_ROOT_ENTRIES

    root = world.install("copilot", "project")
    grown = "00000.txt" if growth == "entries" else "deep.txt"

    def grow() -> None:
        global _OPENED
        recording, _OPENED = _OPENED, None  # the test's own writes are no digest read
        try:
            if growth == "entries":
                for index in range(MAX_ROOT_ENTRIES):
                    _write(root / "data" / f"{index:05d}.txt", "x")
            else:
                _write(root.joinpath(*["d"] * MAX_ROOT_DEPTH, grown), "x")
        finally:
            _OPENED = recording

    # The first listing of the root is the preflight's sizing walk; the tree grows
    # once that has passed, as the digest starts its own listing.
    _ON_LIST.append((str(root), 1, grow))
    token = _record()
    try:
        result = _list(PLUGIN)
    finally:
        _ON_LIST.clear()
        opened = _stop(token)
    assert (root / "data" / "00000.txt").exists() or (root / "d").is_dir()
    assert _note(result.output)[0] == (
        f"{_label('copilot', 'project')} unverifiable: the root is over the read budget"
    )
    assert not [path for path in opened if path.endswith(grown)]


def test_a_copied_cache_entry_is_unverifiable_and_never_read(world: World) -> None:
    world.install("copilot", "user")
    cache = world.home / ".copilot" / "installed-plugins" / USER_MARKET / PLUGIN
    _plugin(cache)
    token = _record()
    note = _note(_list(PLUGIN).output)
    opened = _stop(token)
    assert note == [
        f"{_label('copilot', 'user')} matches",
        f"    ~/.agents/plugins/{PLUGIN}",
        f"  {PLUGIN} (copilot cache, user scope): unverifiable: a cached copy, not compared",
        f"    ~/.copilot/installed-plugins/{USER_MARKET}/{PLUGIN}",
    ]
    assert not [path for path in opened if path.startswith(str(cache) + os.sep)]


def test_claudes_cache_record_is_unverifiable_and_its_copy_never_read(world: World) -> None:
    world.install("claude", "user")
    cache = world.home / ".claude" / "plugins" / "cache" / USER_MARKET / PLUGIN / "1.0.0"
    _plugin(cache)
    record = {"installPath": str(cache), "version": "1.0.0"}
    _write(
        world.home / ".claude" / "plugins" / "installed_plugins.json",
        json.dumps({"version": 2, "plugins": {f"{PLUGIN}@{USER_MARKET}": [record]}}),
    )
    token = _record()
    note = _note(_list(PLUGIN).output)
    opened = _stop(token)
    assert note[2:] == [
        f"  {PLUGIN} (claude cache, user scope): unverifiable: a cached copy, not compared",
        f"    ~/.claude/plugins/installed_plugins.json#plugins.{PLUGIN}@{USER_MARKET}",
    ]
    assert not [path for path in opened if path.startswith(str(cache))]


def test_the_note_starts_no_process_and_opens_no_socket(world: World, monkeypatch) -> None:
    import socket
    import subprocess

    world.install("claude", "project")

    def refuse(*args, **kwargs):
        raise AssertionError("apm list must not spawn or connect")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    result = _list(PLUGIN)
    assert result.exit_code == 0, result.output
    assert _note(result.output)[0] == f"{_label('claude', 'project')} matches"


def test_only_bound_roots_are_read(world: World) -> None:
    world.install("claude", "user")
    unbound = world.root("user", "spare")
    _plugin(unbound)
    world.lock("claude", "user", names=(PLUGIN, "spare"))
    token = _record()
    result = _list(PLUGIN)
    opened = _stop(token)
    assert _note(result.output)[0] == f"{_label('claude', 'user')} matches"
    assert [p for p in opened if p.startswith(str(world.root("user")) + os.sep)]
    assert not [p for p in opened if p.startswith(str(unbound))]


def test_target_reads_no_extra_path_and_writes_nothing(world: World) -> None:
    world.install("claude", "user")
    before = _snapshot(world.home.parent)
    token = _record()
    plain = _list(PLUGIN)
    plain_reads = set(_stop(token))
    token = _record()
    narrowed = _list(PLUGIN, "-t", "claude")
    narrowed_reads = set(_stop(token))
    assert _note(narrowed.output)[0] == f"{_label('claude', 'user')} matches"
    assert _note(plain.output)[0] == f"{_label('claude', 'user')} matches"
    assert narrowed_reads <= plain_reads
    assert _snapshot(world.home.parent) == before


def test_ci_reads_no_personal_profile_cache_or_apm_home(world: World, monkeypatch) -> None:
    world.install("claude", "user")
    world.install("copilot", "project")
    _plugin(world.home / ".copilot" / "installed-plugins" / USER_MARKET / PLUGIN)
    monkeypatch.setenv("CI", "true")
    token = _record()
    result = _list(PLUGIN)
    opened = _stop(token)
    assert _note(result.output) == [
        f"{_label('copilot', 'project')} matches",
        f"    ./.agents/plugins/{PLUGIN}",
    ]
    home = str(world.home)
    assert not [p for p in opened if p == home or p.startswith(home + os.sep)]


def test_rows_totals_exits_and_json_do_not_change(world: World) -> None:
    root = world.install("claude", "project")
    intact_text = _list(PLUGIN).output
    intact_json = _list(PLUGIN, "-f", "json").output
    skill = root / "skills" / PLUGIN / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8").replace("Review", "Reviev"), "utf-8")
    edited = _list(PLUGIN)
    assert edited.exit_code == 0
    assert _list(PLUGIN, "-f", "json").output == intact_json
    assert HEADER not in intact_json
    assert _without_note(edited.output) == _without_note(intact_text)
    assert HEADER not in _list().output


def test_folder_view_carries_the_note(world: World) -> None:
    world.install("claude", "project")
    result = _list("./.claude")
    assert result.exit_code == 0, result.output
    assert _note(result.output)[0] == f"{_label('claude', 'project')} matches"


def test_listing_a_native_root_folder_with_no_copy_rows_still_carries_the_note(
    world: World,
) -> None:
    """A native-only root has no inventory row under its own folder; the note still shows."""
    root = world.install("claude", "project")
    (world.proj / "empty").mkdir()
    no_rows = _list("./empty")

    result = _list("./" + root.relative_to(world.proj).as_posix())

    first = result.output.splitlines()[0]
    assert first.partition(" in ")[0] == "[x] No agent config found", result.output
    assert result.exit_code == no_rows.exit_code, result.output
    assert _note(result.output)[0] == f"{_label('claude', 'project')} matches", result.output


def test_the_note_uses_no_banned_word(world: World) -> None:
    from ._list_fixtures import BANNED

    root = world.install("claude", "user")
    shutil.rmtree(root)
    words = {
        word.lower()
        for line in _note(_list(PLUGIN).output)
        for word in "".join(ch if ch.isalnum() else " " for ch in line).split()
    }
    assert not words & set(BANNED)


# -- helpers -------------------------------------------------------------------


def _record() -> list[str]:
    global _OPENED
    _OPENED = []
    return _OPENED


def _stop(token: list[str]) -> list[str]:
    global _OPENED
    _OPENED = None
    return list(token)


def _snapshot(root: Path) -> dict[str, tuple[bytes | None, int]]:
    out = {}
    for path in sorted(root.rglob("*")):
        st = path.lstat()
        out[str(path)] = (
            path.read_bytes() if path.is_file() and not path.is_symlink() else None,
            st.st_mode,
        )
    return out


def _without_note(output: str) -> list[str]:
    lines = output.splitlines()
    if HEADER not in lines:
        return lines
    start = lines.index(HEADER)
    end = start + 1
    while end < len(lines) and lines[end].startswith("  "):
        end += 1
    return lines[: start - 1] + lines[end:]
