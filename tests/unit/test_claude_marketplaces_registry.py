"""Claude Code's marketplace registry owner: edge cases of the per-machine entry (#5176).

APM only overwrites an entry it owns for this checkout: it adds an entry when
none exists under the name and keeps every existing one byte for byte. An entry
naming another checkout is reported: ``[i]`` when that copy has the same plugin
bytes, ``[!]`` with the remedy when it differs (#6431). A
linked registry location, an unreadable registry or receipt, an invalid name
or an unusable ``CLAUDE_CONFIG_DIR`` is left alone with a warning and never
fails the command. Uninstall removes only an entry APM recorded that still
names the same root.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from apm_cli.native_plugins.claude_marketplaces import sync_project_marketplace

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-claude-native-plugin-registration"),
]

# The name derived from the test checkout's own identity (apm.yml name "repo").
_NAME = "apm-p-" + hashlib.sha256(b"apm.yml:repo").hexdigest()[:8]


def _checkout(path: Path) -> Path:
    """A checkout whose project identity is its apm.yml name ``repo``."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "apm.yml").write_text("name: repo\nversion: 1.0.0\n", encoding="utf-8")
    return path


class _Logger:
    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.infos: list[str] = []

    def warning(self, message: str) -> None:
        self.warnings.append(message)

    def info(self, message: str) -> None:
        self.infos.append(message)


def _trust(config_dir: Path, *checkouts: Path) -> None:
    """Claude Code's record of folders whose trust prompt was accepted."""
    config_dir.mkdir(parents=True, exist_ok=True)
    projects = {str(checkout): {"hasTrustDialogAccepted": True} for checkout in checkouts}
    (config_dir / ".claude.json").write_text(json.dumps({"projects": projects}), "utf-8")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm"))
    root = _checkout(tmp_path / "repo") / ".agents" / "plugins"
    root.mkdir(parents=True)
    _trust(tmp_path / "claude", tmp_path / "repo")
    return root


def _registry(tmp_path: Path) -> Path:
    return tmp_path / "claude" / "plugins" / "known_marketplaces.json"


def _receipt(tmp_path: Path) -> Path:
    return tmp_path / "apm" / "claude-known-marketplaces.json"


def _sync(root: Path, *, declared: bool = True, name: str = _NAME) -> list[str]:
    logger = _Logger()
    sync_project_marketplace(name, root, user_scope=False, claude_declared=declared, logger=logger)
    return logger.warnings


def _seed(path: Path, text: str) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path.read_bytes()


def test_an_entry_under_the_name_for_another_root_stays_byte_identical(
    env: Path, tmp_path: Path
) -> None:
    """Another clone's or worktree's entry is never overwritten: keep and warn."""
    other = tmp_path / "other-clone" / ".agents" / "plugins"
    other.mkdir(parents=True)
    entry = {"source": {"source": "directory", "path": str(other)}, "installLocation": str(other)}
    before = _seed(_registry(tmp_path), json.dumps({_NAME: entry}, indent=2) + "\n")

    warnings = _sync(env)

    assert _registry(tmp_path).read_bytes() == before
    assert len(warnings) == 1 and "another checkout of this project with different" in warnings[0]
    assert not _receipt(tmp_path).exists()


@pytest.mark.parametrize("linked", ["claude-dir", "plugins-dir", "registry-file"])
def test_a_linked_registry_location_is_never_written(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: str
) -> None:
    real = tmp_path / "dotfiles"
    (real / "plugins").mkdir(parents=True)
    (real / "plugins" / "known_marketplaces.json").write_text("{}\n", encoding="utf-8")
    claude = tmp_path / "claude"
    if linked == "claude-dir":
        # Claude's own trust record is then reached through the link too.
        (claude / ".claude.json").replace(real / ".claude.json")
        claude.rmdir()
        claude.symlink_to(real, target_is_directory=True)
    elif linked == "plugins-dir":
        (claude / "plugins").symlink_to(real / "plugins", target_is_directory=True)
    else:
        (claude / "plugins").mkdir(parents=True)
        (claude / "plugins" / "known_marketplaces.json").symlink_to(
            real / "plugins" / "known_marketplaces.json"
        )

    warnings = _sync(env)

    assert (real / "plugins" / "known_marketplaces.json").read_text("utf-8") == "{}\n"
    expected = "does not trust" if linked == "claude-dir" else "symbolic link"
    assert len(warnings) == 1 and expected in warnings[0]


@pytest.mark.parametrize("text", ["// jsonc\n{}\n", "[1, 2]\n", "{not json"])
def test_an_unreadable_registry_is_never_clobbered(env: Path, tmp_path: Path, text: str) -> None:
    before = _seed(_registry(tmp_path), text)

    warnings = _sync(env)

    assert _registry(tmp_path).read_bytes() == before
    assert len(warnings) == 1 and _NAME in warnings[0]


def test_an_unreadable_receipt_is_never_overwritten(env: Path, tmp_path: Path) -> None:
    before = _seed(_receipt(tmp_path), "{broken")

    install_warnings = _sync(env)
    uninstall_warnings = _sync(env, declared=False)

    assert _receipt(tmp_path).read_bytes() == before
    assert not _registry(tmp_path).exists()
    assert len(install_warnings) == 1 and len(uninstall_warnings) == 1


def test_uninstall_keeps_an_entry_whose_receipt_names_another_root(
    env: Path, tmp_path: Path
) -> None:
    """Receipt mismatch: Claude repointed the entry, so it is no longer APM's to remove."""
    assert _sync(env) == []
    registry = _registry(tmp_path)
    data = json.loads(registry.read_text("utf-8"))
    data[_NAME]["source"]["path"] = data[_NAME]["installLocation"] = "/elsewhere/.agents/plugins"
    before = _seed(registry, json.dumps(data, indent=2) + "\n")

    assert _sync(env, declared=False) == []

    assert registry.read_bytes() == before
    assert not _receipt(tmp_path).exists()


def test_uninstall_without_a_receipt_keeps_the_entry(env: Path, tmp_path: Path) -> None:
    entry = {"source": {"source": "directory", "path": str(env)}, "installLocation": str(env)}
    before = _seed(_registry(tmp_path), json.dumps({_NAME: entry}) + "\n")

    assert _sync(env) == []
    assert _sync(env, declared=False) == []

    assert _registry(tmp_path).read_bytes() == before


def test_a_unicode_root_with_spaces_is_recorded_verbatim(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm"))
    root = _checkout(tmp_path / "my r\u00e9po") / ".agents" / "plugins"
    root.mkdir(parents=True)
    _trust(tmp_path / "claude", tmp_path / "my r\u00e9po")

    assert _sync(root) == []

    text = _registry(tmp_path).read_text("utf-8")
    assert json.loads(text)[_NAME]["source"]["path"] == str(root)
    assert "r\u00e9po" in text
    assert _sync(root, declared=False) == []
    assert _NAME not in json.loads(_registry(tmp_path).read_text("utf-8"))


def test_a_relative_claude_config_dir_warns_and_never_raises(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "relative/claude")

    warnings = _sync(env) + _sync(env, declared=False)

    assert not (tmp_path / "relative").exists()
    assert any("CLAUDE_CONFIG_DIR" in warning for warning in warnings)
    assert all(warning.isascii() for warning in warnings)


def test_an_invalid_marketplace_name_is_never_written(env: Path, tmp_path: Path) -> None:
    warnings = _sync(env, name="apm-p-../../evil")

    assert not _registry(tmp_path).exists()
    assert len(warnings) == 1 and "not an APM project marketplace name" in warnings[0]


def test_claudes_own_entry_for_this_root_is_kept_and_not_removed(env: Path, tmp_path: Path) -> None:
    entry = {"source": {"source": "directory", "path": str(env)}, "installLocation": "x"}
    before = _seed(_registry(tmp_path), json.dumps({_NAME: entry}) + "\n")

    assert _sync(env) == []
    assert _sync(env, declared=False) == []

    assert _registry(tmp_path).read_bytes() == before


def test_a_receipt_that_cannot_be_written_publishes_no_entry(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The receipt is recorded first: if it cannot be written, no entry is published."""
    import os

    real_replace = os.replace

    def replace(src, dst, *args, **kwargs):
        if Path(dst) == _receipt(tmp_path):
            raise OSError("disk full")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)

    warnings = _sync(env)

    assert not _registry(tmp_path).exists()
    assert len(warnings) == 1 and "disk full" in warnings[0]


def test_uninstall_under_another_claude_profile_leaves_that_profile_alone(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _sync(env) == []
    receipt = _receipt(tmp_path).read_bytes()
    other = tmp_path / "claude-b" / "plugins" / "known_marketplaces.json"
    entry = {"source": {"source": "directory", "path": str(env)}, "installLocation": str(env)}
    before = _seed(other, json.dumps({_NAME: entry}) + "\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-b"))

    assert _sync(env, declared=False) == []

    assert other.read_bytes() == before
    assert _receipt(tmp_path).read_bytes() == receipt
    assert _NAME in json.loads(_registry(tmp_path).read_text("utf-8"))


_HINT = "Open the folder in Claude and accept the trust prompt, then run 'apm install'"


def test_an_untrusted_checkout_gets_no_entry_and_the_trust_hint(env: Path, tmp_path: Path) -> None:
    (tmp_path / "claude" / ".claude.json").unlink()

    warnings = _sync(env)

    assert not _registry(tmp_path).exists()
    assert not _receipt(tmp_path).exists()
    assert len(warnings) == 1 and _HINT in warnings[0]


@pytest.mark.parametrize(
    "document",
    [
        "{not json",
        "[]",
        "{}",
        '{"projects": []}',
        '{"projects": {"__CHECKOUT__": true}}',
        '{"projects": {"__CHECKOUT__": {"hasTrustDialogAccepted": "true"}}}',
        '{"projects": {"__CHECKOUT__": {"hasTrustDialogAccepted": 1}}}',
    ],
    ids=[
        "malformed",
        "top-level-list",
        "projects-missing",
        "projects-not-object",
        "entry-not-object",
        "flag-string",
        "flag-number",
    ],
)
def test_an_unrecognised_claude_config_counts_as_untrusted(
    env: Path, tmp_path: Path, document: str
) -> None:
    checkout = json.dumps(str(tmp_path / "repo"))[1:-1]
    _seed(tmp_path / "claude" / ".claude.json", document.replace("__CHECKOUT__", checkout))

    warnings = _sync(env)

    assert not _registry(tmp_path).exists()
    assert len(warnings) == 1 and _HINT in warnings[0]


@pytest.mark.parametrize("spelling", ["trailing-slash", "case"])
def test_only_the_exact_checkout_key_is_trusted(env: Path, tmp_path: Path, spelling: str) -> None:
    checkout = str(tmp_path / "repo")
    key = f"{checkout}/" if spelling == "trailing-slash" else checkout.swapcase()
    _seed(
        tmp_path / "claude" / ".claude.json",
        json.dumps({"projects": {key: {"hasTrustDialogAccepted": True}}}),
    )

    warnings = _sync(env)

    assert not _registry(tmp_path).exists()
    assert len(warnings) == 1 and _HINT in warnings[0]


def test_a_linked_claude_config_counts_as_untrusted(env: Path, tmp_path: Path) -> None:
    config = tmp_path / "claude" / ".claude.json"
    elsewhere = tmp_path / "dotfiles.json"
    config.replace(elsewhere)
    try:
        config.symlink_to(elsewhere)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    warnings = _sync(env)

    assert not _registry(tmp_path).exists()
    assert len(warnings) == 1 and _HINT in warnings[0]


def test_trust_is_read_where_claude_config_dir_points(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Trust recorded in ~/.claude.json does not count while CLAUDE_CONFIG_DIR is set.
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    (tmp_path / "claude" / ".claude.json").replace(tmp_path / "trust.json")
    _seed(home / ".claude.json", (tmp_path / "trust.json").read_text("utf-8"))

    assert _HINT in _sync(env)[0]
    assert not _registry(tmp_path).exists()

    monkeypatch.delenv("CLAUDE_CONFIG_DIR")

    assert _sync(env) == []
    assert _NAME in json.loads(
        (home / ".claude/plugins/known_marketplaces.json").read_text("utf-8")
    )


def _write_before_second_read(monkeypatch: pytest.MonkeyPatch, path: Path, data: dict) -> None:
    """Another writer replaces *path* right before APM's second read of it."""
    original = os.open
    seen = {"n": 0}

    def open_(target, flags, *args, **kwargs):
        if Path(os.fspath(target)) == path and not flags & os.O_CREAT:
            seen["n"] += 1
            if seen["n"] == 2:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data), encoding="utf-8")
        return original(target, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_)


def test_an_entry_claude_adds_mid_merge_is_not_recorded_as_apms(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude writes the same entry between APM's reads: APM publishes nothing and keeps
    no record, so uninstall leaves Claude's entry."""
    registry = _registry(tmp_path)
    claudes = {_NAME: {"source": {"source": "directory", "path": str(env)}, "installLocation": "c"}}
    _write_before_second_read(monkeypatch, registry, claudes)

    assert _sync(env) == []
    assert _sync(env, declared=False) == []

    assert json.loads(registry.read_text("utf-8")) == claudes
    assert not _receipt(tmp_path).exists()


def test_installs_under_two_claude_profiles_each_keep_their_record(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_b = tmp_path / "claude-b"
    _trust(profile_b, tmp_path / "repo")
    assert _sync(env) == []
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile_b))
    assert _sync(env) == []
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))

    assert _sync(env, declared=False) == []

    assert _NAME not in json.loads(_registry(tmp_path).read_text("utf-8"))
    b_registry = profile_b / "plugins" / "known_marketplaces.json"
    assert _NAME in json.loads(b_registry.read_text("utf-8"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile_b))
    assert _sync(env, declared=False) == []
    assert _NAME not in json.loads(b_registry.read_text("utf-8"))
    assert not _receipt(tmp_path).exists()


def test_a_plugins_dir_linked_during_staging_is_never_published_to(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The link check runs again after staging, right before the replace."""
    import shutil
    import tempfile

    plugins = tmp_path / "claude" / "plugins"
    _seed(plugins / "known_marketplaces.json", "{}\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "known_marketplaces.json").write_text("{}\n", encoding="utf-8")
    original = tempfile.mkstemp
    swapped = {"done": False}

    def mkstemp(*args, **kwargs):
        if not swapped["done"] and Path(kwargs.get("dir", "")) == plugins:
            swapped["done"] = True
            shutil.rmtree(plugins)
            plugins.symlink_to(outside, target_is_directory=True)
        return original(*args, **kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", mkstemp)

    warnings = _sync(env)

    assert swapped["done"]
    assert (outside / "known_marketplaces.json").read_text("utf-8") == "{}\n"
    assert sorted(p.name for p in outside.iterdir()) == ["known_marketplaces.json"]
    assert not _receipt(tmp_path).exists()
    assert len(warnings) == 1 and "symbolic link" in warnings[0]


def test_a_conflicting_entry_added_mid_merge_is_named(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _registry(tmp_path)
    other = tmp_path / "other-clone" / ".agents" / "plugins"
    theirs = {_NAME: {"source": {"source": "directory", "path": str(other)}}}
    _write_before_second_read(monkeypatch, registry, theirs)

    warnings = _sync(env)

    assert json.loads(registry.read_text("utf-8")) == theirs
    assert not _receipt(tmp_path).exists()
    assert len(warnings) == 1 and "another checkout of this project with different" in warnings[0]


def test_a_conflicting_entry_added_mid_merge_is_named_within_one_invocation(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6431: with the invocation's registry snapshot on, a merge that finds another
    writer's entry reports it from the fresh document, never the stale snapshot."""
    from apm_cli.core.invocation_memo import invocation_scope

    registry = _registry(tmp_path)
    other = tmp_path / "other-clone" / ".agents" / "plugins"
    theirs = {_NAME: {"source": {"source": "directory", "path": str(other)}}}
    _write_before_second_read(monkeypatch, registry, theirs)

    with invocation_scope():
        warnings = _sync(env)

    assert json.loads(registry.read_text("utf-8")) == theirs
    assert not _receipt(tmp_path).exists()
    assert len(warnings) == 1 and "another checkout of this project with different" in warnings[0]


# The name a team's committed lock records, derived from the team's own remote.
_TEAM = "apm-p-" + hashlib.sha256(b"github.com/team/repo").hexdigest()[:8]


def _sync_logged(root: Path, name: str = _NAME) -> _Logger:
    logger = _Logger()
    sync_project_marketplace(name, root, user_scope=False, claude_declared=True, logger=logger)
    return logger


def test_a_fork_clone_lists_the_committed_name_at_this_checkout(env: Path, tmp_path: Path) -> None:
    """#6609: a fork's origin derives another name; the team's committed name is listed here."""
    logger = _sync_logged(env, _TEAM)

    known = json.loads(_registry(tmp_path).read_text("utf-8"))
    assert list(known) == [_TEAM]
    assert known[_TEAM]["source"] == {"source": "directory", "path": str(env.absolute())}
    assert logger.warnings == []
    assert len(logger.infos) == 1, logger.infos
    assert f"'{_TEAM}' from apm.lock.yaml" in logger.infos[0]
    assert f"its own name would be '{_NAME}'" in logger.infos[0]
    # The receipt makes the entry APM's, so an uninstall removes exactly it.
    _sync(env, declared=False, name=_TEAM)
    assert json.loads(_registry(tmp_path).read_text("utf-8")) == {}


def test_a_fork_never_overwrites_another_checkouts_entry_under_the_committed_name(
    env: Path, tmp_path: Path
) -> None:
    """#6609 guard: an entry under the team's name that names another root stays byte-identical."""
    upstream = tmp_path / "upstream" / ".agents" / "plugins"
    upstream.mkdir(parents=True)
    entry = {"source": {"source": "directory", "path": str(upstream)}}
    before = _seed(_registry(tmp_path), json.dumps({_TEAM: entry}, indent=2) + "\n")

    logger = _sync_logged(env, _TEAM)

    assert _registry(tmp_path).read_bytes() == before
    assert not _receipt(tmp_path).exists()
    assert logger.infos == []
    assert len(logger.warnings) == 1, logger.warnings
    assert "another checkout of this project with different" in logger.warnings[0]


def test_the_checkouts_own_name_lists_without_an_information_line(
    env: Path, tmp_path: Path
) -> None:
    """A clone whose origin derives the committed name behaves as before #6609: no line."""
    logger = _sync_logged(env)

    assert list(json.loads(_registry(tmp_path).read_text("utf-8"))) == [_NAME]
    assert logger.infos == [] and logger.warnings == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_fifo_claude_config_counts_as_untrusted_without_blocking(
    env: Path, tmp_path: Path
) -> None:
    config = tmp_path / "claude" / ".claude.json"
    config.unlink()
    os.mkfifo(config)

    warnings = _sync(env)

    assert not _registry(tmp_path).exists()
    assert len(warnings) == 1 and _HINT in warnings[0]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
@pytest.mark.parametrize("pipe", ["registry", "receipt"])
def test_a_fifo_registry_or_receipt_never_blocks_install_or_uninstall(
    env: Path, tmp_path: Path, pipe: str
) -> None:
    path = _registry(tmp_path) if pipe == "registry" else _receipt(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(path)

    install_warnings = _sync(env)
    uninstall_warnings = _sync(env, declared=False)

    assert stat.S_ISFIFO(path.lstat().st_mode)
    assert len(install_warnings) == 1 and "cannot be read" in install_warnings[0]
    # No receipt was recorded beside a FIFO registry, so uninstall has nothing to remove.
    assert len(uninstall_warnings) == (pipe == "receipt")
    assert all("cannot be read" in warning for warning in uninstall_warnings)


@pytest.mark.windows_compat
def test_a_forward_slash_trust_key_is_trusted(env: Path, tmp_path: Path) -> None:
    """Claude Code keys projects with forward slashes on Windows."""
    checkout = tmp_path / "repo"
    _seed(
        tmp_path / "claude" / ".claude.json",
        json.dumps({"projects": {checkout.as_posix(): {"hasTrustDialogAccepted": True}}}),
    )

    assert _sync(env) == []

    assert _NAME in json.loads(_registry(tmp_path).read_text("utf-8"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
@pytest.mark.parametrize("existing", [None, 0o644], ids=["new", "existing-0644"])
def test_the_receipt_is_readable_by_its_owner_only(
    env: Path, tmp_path: Path, existing: int | None
) -> None:
    if existing is not None:
        _seed(_receipt(tmp_path), '{"version": 3, "entries": {}}\n')
        _receipt(tmp_path).chmod(existing)

    assert _sync(env) == []

    assert stat.S_IMODE(_receipt(tmp_path).stat().st_mode) == 0o600


# -- #6431: an entry naming another checkout of this project -------------------


def _plugin(root: Path, name: str, body: str) -> None:
    (root / name / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / name / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0"}), "utf-8"
    )
    (root / name / "README.md").write_text(body, "utf-8")


def _catalog(root: Path, body: str = '{"name": "x"}\n') -> None:
    (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".claude-plugin" / "marketplace.json").write_text(body, "utf-8")


def _fingerprints(root: Path) -> dict[str, str]:
    from apm_cli.claude_plugins.admission import fingerprint_native_claude_source

    return {
        entry.name: fingerprint_native_claude_source(entry, portable=True)
        for entry in root.iterdir()
        if entry.is_dir() and not entry.name.startswith(".")
    }


def _other_checkout(tmp_path: Path, body: str) -> Path:
    other = tmp_path / "other-clone" / ".agents" / "plugins"
    _plugin(other, "kit", body)
    entry = {"source": {"source": "directory", "path": str(other)}, "installLocation": str(other)}
    _seed(_registry(tmp_path), json.dumps({_NAME: entry}, indent=2) + "\n")
    return other


def _sync_with(root: Path, monkeypatch: pytest.MonkeyPatch, claude: bool) -> _Logger:
    # Claude Code's CLI on PATH, or not: the remedy names its own removal command only then.
    bin_dir = root.parents[2] / ("bin-claude" if claude else "bin-empty")
    bin_dir.mkdir(exist_ok=True)
    if claude:
        tool = bin_dir / ("claude.exe" if os.name == "nt" else "claude")
        tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    logger = _Logger()
    sync_project_marketplace(
        _NAME,
        root,
        user_scope=False,
        claude_declared=True,
        logger=logger,
        fingerprints=_fingerprints(root),
    )
    return logger


@pytest.mark.parametrize("claude", [True, False], ids=["claude-on-path", "no-claude"])
def test_another_checkout_with_different_plugins_warns_with_the_remedy(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claude: bool
) -> None:
    _plugin(env, "kit", "v2\n")
    other = _other_checkout(tmp_path, "v1\n")
    before = _registry(tmp_path).read_bytes()

    logger = _sync_with(env, monkeypatch, claude)

    assert logger.infos == []
    assert len(logger.warnings) == 1, logger.warnings
    line = logger.warnings[0]
    assert f"lists marketplace '{_NAME}' at {other}, another checkout of this project with " in line
    assert f"run plugin hooks from {other}, the last checkout a Claude Code session ran in." in line
    remedy = (
        f"run 'claude plugin marketplace remove {_NAME}'"
        if claude
        else f"delete the key '{_NAME}' from {_registry(tmp_path)}"
    )
    assert (
        f"{remedy[:1].upper()}{remedy[1:]}, then run 'apm install' to have Claude Code "
        "resolve the marketplace from this checkout." in line
    )
    assert line.isascii()
    assert _registry(tmp_path).read_bytes() == before  # never edits another checkout's entry


def test_a_checkout_with_different_plugins_names_where_its_hooks_run(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6431 amendment 2 (real Claude Code 2.1.323 and 2.1.326, run 49747476516): a
    session in this checkout loads its plugin files and skills, but runs the plugin hooks
    of the checkout the per-home entry names. The one [!] line says so."""
    _plugin(env, "kit", "v2\n")
    other = _other_checkout(tmp_path, "v1\n")
    before = _registry(tmp_path).read_bytes()

    logger = _sync_with(env, monkeypatch, claude=True)

    assert _registry(tmp_path).read_bytes() == before  # the report never edits the entry
    assert len(logger.warnings) == 1, logger.warnings
    line = logger.warnings[0]
    assert (
        "Sessions started in this checkout load its own plugin files and skills but run "
        f"plugin hooks from {other}, the last checkout a Claude Code session ran in." in line
    )
    assert "(a user-scope enable, a session outside the checkout, or 'claude plugin " in line
    assert f"marketplace update') load {other} too." in line
    assert "load its own plugins." not in line
    assert line.isascii() and "\n" not in line


def test_another_checkout_with_the_same_plugins_is_one_info_line(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plugin(env, "kit", "same\n")
    other = _other_checkout(tmp_path, "same\n")
    _catalog(env)
    _catalog(other)
    before = _registry(tmp_path).read_bytes()

    logger = _sync_with(env, monkeypatch, claude=True)

    assert _registry(tmp_path).read_bytes() == before

    assert logger.warnings == []
    (line,) = logger.infos
    assert (
        f"lists marketplace '{_NAME}' at {other}, another checkout of this project with the same plugins"
        in line
    )


def test_an_entry_this_checkout_owns_says_nothing(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plugin(env, "kit", "v1\n")
    first = _sync_with(env, monkeypatch, claude=True)
    registered = _registry(tmp_path).read_bytes()
    again = _sync_with(env, monkeypatch, claude=True)
    assert _registry(tmp_path).read_bytes() == registered
    assert (first.warnings, first.infos, again.warnings, again.infos) == ([], [], [], [])


def test_after_the_remedy_an_install_here_registers_this_checkout(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plugin(env, "kit", "v2\n")
    _other_checkout(tmp_path, "v1\n")
    assert _sync_with(env, monkeypatch, claude=False).warnings
    # The printed remedy: delete the key, then run apm install here.
    _seed(_registry(tmp_path), "{}\n")

    logger = _sync_with(env, monkeypatch, claude=False)

    assert (logger.warnings, logger.infos) == ([], [])
    known = json.loads(_registry(tmp_path).read_text("utf-8"))
    assert known[_NAME]["source"]["path"] == str(env)
    (record,) = json.loads(_receipt(tmp_path).read_text("utf-8"))["entries"].values()
    assert record["root"] == str(env)


@pytest.mark.parametrize("profile", ["claud\u00e9", "{profile}"], ids=["non-ascii", "braces"])
def test_the_remedy_names_the_exact_registry_file(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    """Without claude on PATH the key and the exact file are named, losslessly (#6431)."""
    from apm_cli.native_plugins.claude_marketplaces import shared_marketplace_report

    config = tmp_path / profile
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv("PATH", str(tmp_path / "no-bin"))
    registry = config / "plugins" / "known_marketplaces.json"
    other = tmp_path / "other-clone" / ".agents" / "plugins"
    _plugin(other, "kit", "v1\n")
    _plugin(env, "kit", "v2\n")
    entry = {"source": {"source": "directory", "path": str(other)}}
    before = _seed(registry, json.dumps({_NAME: entry}) + "\n")

    report = shared_marketplace_report(_NAME, env, _fingerprints(env))

    assert report is not None and report.level == "warning"
    assert report.message.isascii()
    shown = json.dumps(str(registry)) if not str(registry).isascii() else str(registry)
    assert f"Delete the key '{_NAME}' from {shown}, then run 'apm install'" in report.message
    assert report.message.startswith(f"{shown} lists marketplace '{_NAME}' at ")
    assert report.remedy.to_json()["before"] == f"delete the key '{_NAME}' from {registry}"
    assert registry.read_bytes() == before


@pytest.mark.parametrize("catalog", ["missing", "different"])
def test_same_plugin_folders_behind_another_catalog_are_not_the_same_plugins(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, catalog: str
) -> None:
    """Claude loads what the catalog advertises: equal folders alone never give [i]."""
    _plugin(env, "kit", "same\n")
    other = _other_checkout(tmp_path, "same\n")
    _catalog(env)
    if catalog == "different":
        _catalog(other, '{"name": "x", "plugins": []}\n')
    before = _registry(tmp_path).read_bytes()

    logger = _sync_with(env, monkeypatch, claude=True)

    assert logger.infos == []
    (line,) = logger.warnings
    assert "another checkout of this project with different plugins" in line
    assert _registry(tmp_path).read_bytes() == before


@pytest.mark.parametrize("declared", [["copilot"], ["claude"]], ids=["copilot-only", "claude"])
def test_audit_reports_only_plugins_declared_to_claude(
    env: Path, tmp_path: Path, declared: list[str]
) -> None:
    """A Copilot-only project never gets a Claude warning it cannot act on."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.native_plugins.claude_marketplaces import (
        locked_project_report,
        shared_marketplace_check,
    )
    from apm_cli.native_plugins.record import NativePluginRecord

    _plugin(env, "kit", "v2\n")
    _other_checkout(tmp_path, "v1\n")
    before = _registry(tmp_path).read_bytes()
    lockfile = LockFile()
    lockfile.add_dependency(
        LockedDependency(
            repo_url="org/kit",
            native_plugin=NativePluginRecord(
                "kit", _fingerprints(env)["kit"], _NAME, "./.agents/plugins"
            ),
            native_declared=declared,
        )
    )

    report = locked_project_report(env.parents[1], lockfile)
    check = shared_marketplace_check(env.parents[1], lockfile)

    assert (report is not None) is (declared == ["claude"])
    assert (check is not None and check.advisory and check.passed) is (declared == ["claude"])
    assert _registry(tmp_path).read_bytes() == before


def test_identical_checkouts_with_a_copilot_only_plugin_stay_one_info_line(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every plugin in the shared marketplace is compared, Copilot-only ones too."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.native_plugins.claude_marketplaces import locked_project_report
    from apm_cli.native_plugins.record import NativePluginRecord

    other = _other_checkout(tmp_path, "same\n")
    _plugin(other, "cop", "copilot only\n")
    for root in (env, other):
        _plugin(root, "kit", "same\n")
        _plugin(root, "cop", "copilot only\n")
        _catalog(root)
    monkeypatch.setenv("PATH", str(tmp_path / "no-bin"))
    before = _registry(tmp_path).read_bytes()
    fingerprints = _fingerprints(env)
    lockfile = LockFile()
    for name, declared in (("kit", ["claude"]), ("cop", ["copilot"])):
        lockfile.add_dependency(
            LockedDependency(
                repo_url=f"org/{name}",
                native_plugin=NativePluginRecord(
                    name, fingerprints[name], _NAME, "./.agents/plugins"
                ),
                native_declared=declared,
            )
        )

    report = locked_project_report(env.parents[1], lockfile)

    assert report is not None and report.level == "info"
    assert "same plugins" in report.message and "Delete the key" not in report.message
    assert _registry(tmp_path).read_bytes() == before


@pytest.mark.parametrize("flaw", ["absent", "a-directory", "not-json", "relative-config-dir"])
def test_a_registry_apm_cannot_read_gives_no_report_and_names_no_file(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flaw: str
) -> None:
    """#6431 done-when, the negative half: an absent or unreadable per-home registry
    gives no report at all, so no remedy ever names a file APM could not locate."""
    from apm_cli.native_plugins.claude_marketplaces import shared_marketplace_report

    registry = _registry(tmp_path)
    if flaw == "a-directory":
        registry.mkdir(parents=True)
    elif flaw == "not-json":
        _seed(registry, "{not json\n")
    elif flaw == "relative-config-dir":
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", "relative/claude")

    def state() -> tuple[bool, bool, bytes | None]:
        return (
            registry.exists(),
            registry.is_dir(),
            registry.read_bytes() if registry.is_file() else None,
        )

    before = state()

    assert shared_marketplace_report(_NAME, env, {}) is None
    assert state() == before  # read only: nothing created, deleted or rewritten
    assert registry.exists() is before[0], registry


def _opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every path opened or listed at the stdlib I/O boundary (os.open, open, scandir)."""
    import builtins
    import io

    seen: list[str] = []
    real_os_open, real_open = os.open, builtins.open

    def os_open(path, flags, *args, **kwargs):
        seen.append(os.fspath(path))
        return real_os_open(path, flags, *args, **kwargs)

    def plain_open(file, *args, **kwargs):
        if isinstance(file, str | os.PathLike):
            seen.append(os.fspath(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(os, "open", os_open)
    monkeypatch.setattr(builtins, "open", plain_open)
    monkeypatch.setattr(io, "open", plain_open)
    real_scandir = os.scandir

    def scandir(path="."):
        seen.append(os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    return seen


def test_the_report_reads_the_registry_once_and_fingerprints_nothing_for_its_own_entry(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unit pin on the report helper alone: its own entry costs one registry read and
    no fingerprint of any other copy. The per-install read count (#6431 done-when) is
    test_an_install_opens_the_registry_file_once, which counts the file at install."""
    from apm_cli.native_plugins.claude_marketplaces import shared_marketplace_report

    entry = {"source": {"source": "directory", "path": str(env.absolute())}}
    before = _seed(_registry(tmp_path), json.dumps({_NAME: entry}) + "\n")
    seen = _opened(monkeypatch)

    assert shared_marketplace_report(_NAME, env, {"kit": "a-fingerprint"}) is None
    assert seen.count(str(_registry(tmp_path))) == 1, seen
    assert [path for path in seen if path != str(_registry(tmp_path))] == [], seen
    assert _registry(tmp_path).read_bytes() == before  # read only


def test_the_report_fingerprints_the_other_copy_only_when_the_paths_differ(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.native_plugins.claude_marketplaces import shared_marketplace_report

    _plugin(env, "kit", "v2\n")
    other = _other_checkout(tmp_path, "v1\n")
    _catalog(env)
    _catalog(other)  # same catalog bytes, so the comparison reaches the fingerprint
    fingerprints = _fingerprints(env)
    before = _registry(tmp_path).read_bytes()
    seen = _opened(monkeypatch)

    report = shared_marketplace_report(_NAME, env, fingerprints)

    assert report is not None and report.level == "warning", report
    assert seen.count(str(_registry(tmp_path))) == 1, seen
    assert any(path.startswith(str(other / "kit")) for path in seen), seen
    assert not any(path.startswith(str(env / "kit")) for path in seen), seen
    assert _registry(tmp_path).read_bytes() == before  # read only


@pytest.mark.parametrize("entry", ["this-checkout", "another-checkout"])
def test_an_install_opens_the_registry_file_once(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """#6431 done-when at the install entry: registering this checkout's marketplace,
    entry already present, opens known_marketplaces.json once; the report reuses that
    read (the read-count cell counted the helper, not the file)."""
    _plugin(env, "kit", "v2\n")
    if entry == "another-checkout":
        _other_checkout(tmp_path, "v1\n")
    else:
        _sync_with(env, monkeypatch, claude=True)  # registers this checkout first
    before = _registry(tmp_path).read_bytes()
    seen = _opened(monkeypatch)

    logger = _sync_with(env, monkeypatch, claude=True)

    assert seen.count(str(_registry(tmp_path))) == 1, seen
    assert _registry(tmp_path).read_bytes() == before
    assert (len(logger.warnings) == 1) is (entry == "another-checkout"), logger.warnings
