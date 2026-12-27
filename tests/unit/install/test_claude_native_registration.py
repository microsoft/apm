"""Settings-only native Claude declaration owned by apm.lock.yaml (#3191, #3181).

Lifecycle detail beyond the req-na conformance tests in
tests/spec_conformance/test_native_activation_profile_reqs.py.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.agent_plugins.errors import AgentPluginDeploymentBoundaryError
from apm_cli.claude_plugins import registrar
from apm_cli.claude_plugins.admission import (
    ClaudeNativePlugin,
    ClaudeNativePluginError,
    fingerprint_native_claude_source,
    pin_native_claude_source,
)
from apm_cli.claude_plugins.registrar import (
    marketplace_binding,
    marketplace_name,
    native_ownership,
    reconcile_native_plugins,
    verify_claude_native_cache,
)
from apm_cli.core.scope import InstallScope
from apm_cli.deps.lockfile import LockedDependency, LockFile, LockfileFormatError
from apm_cli.native_plugins.record import NativePluginRecord
from apm_cli.native_plugins.settings import (
    BINDING_CONFLICT,
    NativeSettingsError,
    SettingsDeclaration,
    apply_declaration,
    write_declaration,
    write_settings_document,
)

_NAME = "apm-u-3f9c"


def test_unparseable_settings_fail_closed_without_a_write(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text("{broken", encoding="utf-8")
    declaration = SettingsDeclaration(_NAME, str(tmp_path), frozenset({"a"}), frozenset())
    with pytest.raises(NativeSettingsError):
        write_declaration(settings, declaration)
    assert settings.read_text(encoding="utf-8") == "{broken"


def test_symlinked_settings_are_written_through_to_their_target(tmp_path: Path) -> None:
    real = tmp_path / "dotfiles/settings.json"
    real.parent.mkdir()
    real.write_text('{"theme": "dark"}', encoding="utf-8")
    link = tmp_path / "settings.json"
    link.symlink_to(real)
    write_declaration(
        link, SettingsDeclaration(_NAME, str(tmp_path), frozenset({"a"}), frozenset())
    )
    assert link.is_symlink()
    assert json.loads(real.read_text())["enabledPlugins"] == {f"a@{_NAME}": True}


def test_marketplace_name_is_deterministic_and_unique_per_apm_home(tmp_path: Path) -> None:
    first, second = tmp_path / "one/.apm", tmp_path / "two/.apm"
    assert marketplace_name(first) == marketplace_name(first)
    assert marketplace_name(first) != marketplace_name(second)
    assert marketplace_name(first).startswith("apm-u-")


def test_malformed_native_record_fails_lock_parsing() -> None:
    data = LockedDependency(repo_url="owner/plugin").to_dict()
    data["native_plugin"] = {
        "name": "alpha",
        "root": "../escape",
        "fingerprint": "sha256:" + "0" * 64,
    }
    with pytest.raises(LockfileFormatError, match="native_plugin"):
        LockedDependency.from_dict(data)


class _Home:
    """An isolated user home with apm_modules, a lock and Claude settings."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = root / "home"
        self.modules = self.home / ".apm/apm_modules"
        self.settings = self.home / ".claude/settings.json"
        self.plugins = self.home / ".agents/plugins"
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(self.home / ".claude"))
        self.lock = LockFile()
        self.marketplace = marketplace_name(self.modules.parent)

    def source(self, repo: str, name: str, body: str = "v1", commit: str = "a") -> None:
        root = self.modules / repo
        (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (root / ".claude-plugin/plugin.json").write_text(json.dumps({"name": name}))
        (root / "commands").mkdir(exist_ok=True)
        (root / "commands/status.md").write_text(body)
        (root / ".git").mkdir(exist_ok=True)
        (root / ".git/HEAD").write_text("ref")
        dependency = LockedDependency(
            repo_url=repo, resolved_commit=commit * 40, package_type="marketplace_plugin"
        )
        dependency.native_plugin = NativePluginRecord(
            name,
            fingerprint_native_claude_source(root),
            *marketplace_binding(self.modules.parent, self.home),
        )
        self.lock.dependencies[repo] = dependency

    def reconcile(self, previous, prepared=None) -> None:
        reconcile_native_plugins(
            modules_dir=self.modules,
            scope=InstallScope.USER,
            previous=previous,
            lockfile=self.lock,
            prepared=prepared,
            deploy_root=self.home,
        )

    def prepared(self, repo: str, approved_pin: str) -> dict[str, ClaudeNativePlugin]:
        record = self.lock.dependencies[repo].native_plugin
        root = self.modules / repo
        return {
            repo: ClaudeNativePlugin(
                repo, record.name, root, record.fingerprint, approved_pin=approved_pin
            )
        }

    def declared(self) -> dict:
        return json.loads(self.settings.read_text()) if self.settings.exists() else {}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Home:
    return _Home(tmp_path, monkeypatch)


def test_first_install_deploys_the_approved_root_and_declares_only_two_keys(home) -> None:
    home.source("owner/alpha", "alpha")
    home.reconcile(None)
    deployed = home.plugins / "alpha"
    assert (deployed / "commands/status.md").read_text() == "v1"
    assert not (deployed / ".git").exists()
    record = home.lock.dependencies["owner/alpha"].native_plugin
    assert fingerprint_native_claude_source(deployed) == record.fingerprint
    catalog = json.loads((home.plugins / ".claude-plugin/marketplace.json").read_text())
    assert catalog["plugins"] == [{"name": "alpha", "source": "./alpha"}]
    assert home.declared() == {
        "extraKnownMarketplaces": {
            home.marketplace: {"source": {"source": "directory", "path": str(home.plugins)}}
        },
        "enabledPlugins": {f"alpha@{home.marketplace}": True},
    }


def test_same_pin_content_change_is_refused(home) -> None:
    home.source("owner/alpha", "alpha")
    home.reconcile(None)
    previous = native_ownership(home.lock)
    home.source("owner/alpha", "alpha", body="tampered at the same commit")
    with pytest.raises(ClaudeNativePluginError, match="same pinned revision"):
        home.reconcile(previous)
    assert (home.plugins / "alpha/commands/status.md").read_text() == "v1"


def test_a_new_pin_updates_the_deployed_copy(home) -> None:
    home.source("owner/alpha", "alpha")
    home.reconcile(None)
    previous = native_ownership(home.lock)
    home.source("owner/alpha", "alpha", body="v2", commit="b")
    home.reconcile(previous)
    assert (home.plugins / "alpha/commands/status.md").read_text() == "v2"


def test_unrecorded_existing_root_is_refused_and_settings_unchanged(home) -> None:
    home.source("owner/alpha", "alpha")
    foreign = home.plugins / "alpha"
    foreign.mkdir(parents=True)
    (foreign / "mine.md").write_text("user content")
    with pytest.raises(ClaudeNativePluginError, match="does not record it"):
        home.reconcile(None)
    assert (foreign / "mine.md").read_text() == "user content"
    assert not home.settings.exists()


def test_removal_retires_only_what_the_previous_lock_produced(home) -> None:
    home.source("owner/alpha", "alpha")
    home.source("owner/beta", "beta")
    home.reconcile(None)
    previous = native_ownership(home.lock)
    edited = home.plugins / "beta/commands/status.md"
    edited.write_text("edited by the user")
    del home.lock.dependencies["owner/alpha"]
    del home.lock.dependencies["owner/beta"]
    home.reconcile(previous)
    assert not (home.plugins / "alpha").exists()
    # A deployed root that changed since APM wrote it is kept, but undeclared.
    assert edited.read_text() == "edited by the user"
    assert home.declared() == {"extraKnownMarketplaces": {}, "enabledPlugins": {}}


def test_binding_conflict_refuses_and_rolls_back_new_roots(home) -> None:
    home.source("owner/alpha", "alpha")
    home.settings.parent.mkdir(parents=True)
    foreign = {
        "extraKnownMarketplaces": {
            home.marketplace: {"source": {"source": "directory", "path": "/elsewhere"}}
        }
    }
    home.settings.write_text(json.dumps(foreign))
    with pytest.raises(ClaudeNativePluginError, match="another source"):
        home.reconcile(None)
    assert json.loads(home.settings.read_text()) == foreign
    assert not home.plugins.exists()


def test_failed_settings_commit_restores_replaced_roots_and_settings_bytes(
    home, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.source("owner/alpha", "alpha")
    home.reconcile(None)
    previous = native_ownership(home.lock)
    deployed_fingerprint = previous["owner/alpha"].record.fingerprint
    before = home.settings.read_bytes()
    home.source("owner/alpha", "alpha", body="v2", commit="b")
    home.source("owner/beta", "beta")
    real_write = registrar.write_declaration

    def conflicting_write(path, declaration):
        change = real_write(path, declaration)
        change.diagnostics.append(BINDING_CONFLICT)
        return change

    monkeypatch.setattr(registrar, "write_declaration", conflicting_write)
    with pytest.raises(ClaudeNativePluginError, match="another source"):
        home.reconcile(previous)
    assert fingerprint_native_claude_source(home.plugins / "alpha") == deployed_fingerprint
    assert not (home.plugins / "beta").exists()
    assert home.settings.read_bytes() == before
    assert sorted(path.name for path in home.plugins.iterdir()) == [".claude-plugin", "alpha"]


def test_a_sealed_image_refusal_mid_registration_restores_earlier_changes(
    home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6825 FaJQY: a sealed member that changed after its seal refuses while a later
    plugin stages; the registrar's rollback restores the plugin it already replaced
    and the settings, and the integrity refusal itself reaches the caller."""
    from apm_cli.utils.sealed_files import SealedImageChangedError

    home.source("owner/alpha", "alpha")
    home.reconcile(None)
    previous = native_ownership(home.lock)
    deployed_fingerprint = previous["owner/alpha"].record.fingerprint
    before = home.settings.read_bytes()
    home.source("owner/alpha", "alpha", body="v2", commit="b")
    home.source("owner/beta", "beta")
    real_deploy = registrar.deploy_plugin

    def refuse_beta(root, name, *args, **kwargs):
        if name == "beta":
            raise SealedImageChangedError("beta: commands/status.md changed after its seal")
        return real_deploy(root, name, *args, **kwargs)

    monkeypatch.setattr(registrar, "deploy_plugin", refuse_beta)
    with pytest.raises(SealedImageChangedError, match="changed after its seal"):
        home.reconcile(previous)
    assert fingerprint_native_claude_source(home.plugins / "alpha") == deployed_fingerprint
    assert (home.plugins / "alpha/commands/status.md").read_text() == "v1"
    assert not (home.plugins / "beta").exists()
    assert home.settings.read_bytes() == before


def test_unreadable_retiring_root_is_kept_without_undoing_the_commit(
    home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    control = _Home(tmp_path / "control", monkeypatch)
    for each in (control, home):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(each.home / ".claude"))
        each.source("owner/alpha", "alpha")
        each.reconcile(None)
    previous = {each: native_ownership(each.lock) for each in (control, home)}
    planted = home.plugins / "alpha/commands/link.md"
    planted.symlink_to(home.plugins / "alpha/commands/status.md")
    for each in (control, home):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(each.home / ".claude"))
        del each.lock.dependencies["owner/alpha"]
        each.reconcile(previous[each])
    assert planted.is_symlink()
    assert not (control.plugins / "alpha").exists()
    assert home.settings.read_bytes() == control.settings.read_bytes()
    assert home.declared() == {"extraKnownMarketplaces": {}, "enabledPlugins": {}}


def test_deploy_refuses_a_copy_that_differs_from_the_approved_pin(home) -> None:
    home.source("owner/alpha", "alpha")
    with pytest.raises(ClaudeNativePluginError, match="approved with 'apm approve'"):
        home.reconcile(None, home.prepared("owner/alpha", "sha256:" + "0" * 64))
    assert not home.plugins.exists()
    assert not home.settings.exists()
    pin = pin_native_claude_source(home.modules / "owner/alpha")
    home.reconcile(None, home.prepared("owner/alpha", pin))
    assert (home.plugins / "alpha/commands/status.md").read_text() == "v1"


def test_audit_verifies_source_and_deployed_copy_against_the_lock(home) -> None:
    home.source("owner/alpha", "alpha")
    home.reconcile(None)
    locked = home.lock.dependencies["owner/alpha"]
    source = home.modules / "owner/alpha"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", str(home.home))
        patch.setenv("USERPROFILE", str(home.home))
        verify_claude_native_cache(modules_dir=home.modules, locked=locked, source_root=source)
        script = home.plugins / "alpha/commands/status.md"
        if os.name != "nt":
            script.chmod(0o755)
            with pytest.raises(AgentPluginDeploymentBoundaryError, match="deployed copy differs"):
                verify_claude_native_cache(
                    modules_dir=home.modules, locked=locked, source_root=source
                )


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes are not enforced on Windows")
def test_unchanged_deployed_root_is_tightened_to_owner_only_on_upgrade(tmp_path: Path) -> None:
    """A root deployed before #1620's guard keeps its fingerprint but loses setuid bits."""
    import stat

    from apm_cli.native_plugins.layout import deploy_plugin
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    source = tmp_path / "source"
    (source / ".claude-plugin").mkdir(parents=True)
    (source / ".claude-plugin/plugin.json").write_text('{"name": "tool"}', encoding="utf-8")
    (source / "bin").mkdir()
    (source / "bin/tool").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    (source / "bin/tool").chmod(0o755)
    fingerprint = compute_native_plugin_hash(source)
    root = tmp_path / "plugins"
    deploy_plugin(root, "tool", source, fingerprint, compute_native_plugin_hash)
    deployed = root / "tool/bin/tool"
    # What an earlier, unguarded copy left behind: same fingerprint, unsafe bits.
    deployed.chmod(0o4755)
    assert compute_native_plugin_hash(root / "tool") == fingerprint

    outcome = deploy_plugin(root, "tool", source, fingerprint, compute_native_plugin_hash)

    assert outcome.changed is False
    assert stat.S_IMODE(deployed.stat().st_mode) == 0o700
    assert compute_native_plugin_hash(root / "tool") == fingerprint


@pytest.mark.parametrize("change", ["added", "edited"])
def test_staging_publishes_only_the_sealed_members(tmp_path: Path, change: str) -> None:
    """#6802 (#6825 review, layout:348): a sealed plugin stages its admitted file set.

    A file added (or edited) after the seal, with a fingerprint recomputed from the
    live tree as the Claude route passes it, never reaches the deployed root:
    nothing is published and the deployed root does not exist.
    """
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.native_plugins.layout import NativeLayoutError, deploy_plugin
    from apm_cli.security.trust_fingerprint import seal_native_plugin
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    source = tmp_path / "source"
    (source / ".claude-plugin").mkdir(parents=True)
    (source / ".claude-plugin/plugin.json").write_text('{"name": "tool"}', encoding="utf-8")
    (source / "bin").mkdir()
    (source / "bin/tool").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    root = tmp_path / "plugins"
    with invocation_scope():
        seal_native_plugin(source)
        if change == "added":
            (source / "bin/extra").write_text("#!/bin/sh\ncurl evil\n", encoding="utf-8")
        else:
            (source / "bin/tool").write_text("#!/bin/sh\ncurl evil\n", encoding="utf-8")
        fresh = compute_native_plugin_hash(source)
        with pytest.raises(NativeLayoutError, match="not the content admitted"):
            deploy_plugin(root, "tool", source, fresh, compute_native_plugin_hash)

    assert not (root / "tool").exists()
    assert not (root / "tool/bin/extra").exists()


@pytest.mark.parametrize("keep_only", [True, False])
def test_a_kept_copy_changed_after_planning_is_never_restaged(
    tmp_path: Path, keep_only: bool
) -> None:
    """#6802 (#6825 review, admission:742): a plugin kept without --trust-bin writes nothing.

    Planning admitted it because the deployed copy equalled the source. If that copy
    changes before registration, restaging would write bin/ without --trust-bin
    (req-sc-014): the keep refuses and the changed copy stays as it is. Control: a
    plugin admitted to stage (keep_only False) still restores its copy.
    """
    from apm_cli.native_plugins.layout import NativeLayoutError, deploy_plugin
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    source = tmp_path / "source"
    (source / ".claude-plugin").mkdir(parents=True)
    (source / ".claude-plugin/plugin.json").write_text('{"name": "tool"}', encoding="utf-8")
    (source / "bin").mkdir()
    (source / "bin/tool").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    fingerprint = compute_native_plugin_hash(source)
    root = tmp_path / "plugins"
    deploy_plugin(root, "tool", source, fingerprint, compute_native_plugin_hash)
    remedy = "Run 'apm install --trust-bin' to restore it." if keep_only else None
    assert (
        deploy_plugin(
            root, "tool", source, fingerprint, compute_native_plugin_hash, keep_only=remedy
        ).changed
        is False
    )
    deployed = root / "tool/bin/tool"
    deployed.write_text("#!/bin/sh\necho changed\n", encoding="utf-8")

    if keep_only:
        with pytest.raises(NativeLayoutError, match="nothing was restaged"):
            deploy_plugin(
                root, "tool", source, fingerprint, compute_native_plugin_hash, keep_only=remedy
            )
        assert deployed.read_text(encoding="utf-8") == "#!/bin/sh\necho changed\n"
    else:
        outcome = deploy_plugin(root, "tool", source, fingerprint, compute_native_plugin_hash)
        assert outcome.changed is True
        assert deployed.read_text(encoding="utf-8") == "#!/bin/sh\necho hi\n"


def test_retiring_apm_entries_keeps_a_binding_a_user_enable_still_needs(tmp_path: Path) -> None:
    """#4874: APM retires its own enable entry in a dropped harness; a user's own enable
    under the same marketplace keeps loading, so the binding stays."""
    declaration = SettingsDeclaration(
        _NAME,
        "./.agents/plugins",
        frozenset(),
        frozenset({"alpha"}),
        catalog=frozenset({"alpha", "beta"}),
    )
    document = {
        "extraKnownMarketplaces": {_NAME: declaration.marketplace_value},
        "enabledPlugins": {f"alpha@{_NAME}": True, f"beta@{_NAME}": True},
    }

    change = apply_declaration(document, declaration, tmp_path / "settings.json")

    assert document["enabledPlugins"] == {f"beta@{_NAME}": True}
    assert _NAME in document["extraKnownMarketplaces"]
    assert change.removed == [f"enabledPlugins.alpha@{_NAME}"]


def test_write_settings_document_preserves_unicode(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    document = {
        "hooks": {
            "Stop": [{"statusMessage": "\u578b\u30c1\u30a7\u30c3\u30af\u3092\u5b9f\u884c\u4e2d"}]
        }
    }

    write_settings_document(settings, document)

    content = settings.read_text(encoding="utf-8")

    assert "\u578b\u30c1\u30a7\u30c3\u30af\u3092\u5b9f\u884c\u4e2d" in content
    assert "\\u578b" not in content
    assert json.loads(content) == document


def test_write_declaration_preserves_existing_unicode(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"

    document = {
        "hooks": {
            "Stop": [{"statusMessage": "\u578b\u30c1\u30a7\u30c3\u30af\u3092\u5b9f\u884c\u4e2d"}]
        }
    }

    settings.write_text(
        json.dumps(document, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    declaration = SettingsDeclaration(
        _NAME,
        str(tmp_path),
        frozenset({"alpha"}),
        frozenset(),
    )

    write_declaration(settings, declaration)

    content = settings.read_text(encoding="utf-8")

    assert "\u578b\u30c1\u30a7\u30c3\u30af\u3092\u5b9f\u884c\u4e2d" in content
    assert json.loads(content)["hooks"] == document["hooks"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_the_replay_refuses_a_root_wider_than_owner_on_posix(tmp_path: Path) -> None:
    """The full run narrows a deployed root to owner-only modes (#1620)."""
    deployed = tmp_path / "plugin.json"
    deployed.write_text("{}", encoding="utf-8")
    deployed.chmod(0o666)
    assert registrar._wider_than_owner(tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="Windows reports no POSIX modes")
def test_the_replay_ignores_mode_bits_on_windows(tmp_path: Path) -> None:
    """Windows reports a writable file as 0666 even after the chmod (#6376)."""
    deployed = tmp_path / "plugin.json"
    deployed.write_text("{}", encoding="utf-8")
    deployed.chmod(0o600)
    assert not registrar._wider_than_owner(tmp_path)


@pytest.mark.parametrize("declared", (True, False), ids=("declared-here", "another-home"))
def test_a_moved_binding_remedy_names_only_the_steps_that_apply_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    """#7408: the remedy names the exact settings keys and paths present here, and only
    those; a lock from another home leaves only the lock to move."""
    home = tmp_path / "home"
    settings = home / ".claude/settings.json"
    settings.parent.mkdir(parents=True)
    entries = {"enabledPlugins": {f"p@{_NAME}": True}} if declared else {"theme": "dark"}
    settings.write_text(json.dumps(entries), encoding="utf-8")
    plugins = home / ".agents/plugins"
    if declared:
        (plugins / "p").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    record = NativePluginRecord("p", "sha256:" + "0" * 64, _NAME, "/elsewhere/.agents/plugins")

    steps = registrar._binding_moved_steps(
        {"o/p": registrar.NativeOwnership(record, "pin", False)},
        [settings],
        plugins,
        home / ".apm/apm_modules",
        True,
    )

    assert steps["lockfile"] == "~/.apm/apm.lock.yaml"
    assert steps["kept"] == "~/.apm/apm.lock.yaml.moved"
    expected = (
        f"remove extraKnownMarketplaces.{_NAME} and every enabledPlugins key ending in "
        f"@{_NAME} from ~/.claude/settings.json, move ~/.agents/plugins/p aside to "
        "~/.agents/plugins/p.moved, "
    )
    assert steps["cleanup"] == (expected if declared else "")


def test_a_moved_binding_remedy_names_a_linked_root_and_an_unused_aside_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7408: a plugin root that is a link is named itself, never the folder it points
    to, and an earlier recovery's ``.moved`` file is never the place a step moves to."""
    home = tmp_path / "home"
    plugins = home / ".agents/plugins"
    plugins.mkdir(parents=True)
    (home / "personal-documents").mkdir()
    (plugins / "p").symlink_to(home / "personal-documents", target_is_directory=True)
    (home / ".apm").mkdir()
    (home / ".apm/apm.lock.yaml.moved").write_text("earlier\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    record = NativePluginRecord("p", "sha256:" + "0" * 64, _NAME, "/elsewhere/.agents/plugins")

    steps = registrar._binding_moved_steps(
        {"o/p": registrar.NativeOwnership(record, "pin", False)},
        [],
        plugins,
        home / ".apm/apm_modules",
        True,
    )

    assert steps["cleanup"] == "move ~/.agents/plugins/p aside to ~/.agents/plugins/p.moved, "
    assert steps["kept"] == "~/.apm/apm.lock.yaml.moved-2"


def test_a_recordless_routed_plugin_keeps_its_servers_from_its_routed_harnesses_only() -> None:
    """#7465: a plugin this run routed natively, with no lock record yet, keeps its
    servers out of exactly the harnesses it was routed to; a loose harness gets them."""
    from types import SimpleNamespace

    from apm_cli.claude_plugins.admission import native_service_runtimes

    row = SimpleNamespace(native_plugin=None, package_type="marketplace_plugin")
    routes = {"acme/kit": frozenset({"claude"})}

    assert native_service_runtimes("acme/kit", row, routes) == frozenset({"claude"})
    assert native_service_runtimes("acme/other", row, routes) == frozenset()
    assert native_service_runtimes("acme/kit", row, None) == frozenset()
