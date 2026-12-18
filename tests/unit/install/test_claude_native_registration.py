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
    RetainedNativeDeployment,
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


def test_failed_publish_rename_restores_previous_managed_root(
    home: _Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = "owner/alpha"
    home.source(key, "alpha")
    home.reconcile(None)
    previous = native_ownership(home.lock)
    settings = home.settings.read_bytes()
    active = home.plugins / "alpha"
    home.source(key, "alpha", body="replacement", commit="b")
    rename = Path.rename

    def fail_publication(source: Path, destination: Path) -> Path:
        if destination == active and source.name.startswith(".apm-staging-alpha-"):
            raise OSError("injected native publication failure")
        return rename(source, destination)

    monkeypatch.setattr(Path, "rename", fail_publication)
    with pytest.raises(ClaudeNativePluginError, match="injected native publication failure"):
        home.reconcile(previous)

    assert (active / "commands/status.md").read_text() == "v1"
    assert home.settings.read_bytes() == settings
    assert not list(home.plugins.glob(".apm-staging-*"))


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


@pytest.mark.parametrize("manifest_only", [False, True])
def test_locked_patch_keeps_previous_native_root_and_settings(
    home: _Home, manifest_only: bool
) -> None:
    from apm_cli.deps.patch_evidence import LockedPatchEvidence

    key = "owner/alpha"
    home.source(key, "alpha")
    home.reconcile(None)
    previous = native_ownership(home.lock)
    settings = home.settings.read_bytes()
    root = home.plugins / "alpha" / "commands/status.md"
    deployed = root.read_bytes()
    home.source(key, "alpha", body="new publisher content", commit="b")
    digest = "sha256:" + "a" * 64
    if manifest_only:
        manifest = home.modules.parent / "apm.yml"
        manifest.write_text(
            "name: consumer\nversion: 1.0.0\ndependencies: {apm: [" + key + "]}\n"
            "patches: [{package: " + key + ", path: local.patch}]\n",
            encoding="utf-8",
        )
        (home.modules.parent / "local.patch").write_bytes(
            b"--- a/rules.md\n+++ b/rules.md\n@@ -1 +1 @@\n-old\n+new\n"
        )
    else:
        home.lock.dependencies[key].patch = LockedPatchEvidence(
            key, "patches/alpha.patch", digest, digest
        )
    with pytest.raises(ClaudeNativePluginError, match="verified persistent source"):
        home.reconcile(previous)
    assert root.read_bytes() == deployed
    assert home.settings.read_bytes() == settings


@pytest.fixture
def retained_copy(home, monkeypatch):
    from apm_cli.claude_plugins import prepared_copy

    home.source("owner/alpha", "alpha")
    home.reconcile(None)
    monkeypatch.setenv("HOME", str(home.home))
    monkeypatch.setenv("USERPROFILE", str(home.home))
    monkeypatch.setenv("APM_HOME", str(home.modules.parent))
    monkeypatch.setattr(prepared_copy, "resolve_trust_policy", lambda *a, **kw: None)
    _set_retained_copy(home)
    return home


def _set_retained_copy(home, key="owner/alpha", edit=b"v2"):
    import yaml

    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.deps.patch_evidence import LockedPatchEvidence
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
    from apm_cli.utils.content_hash import compute_package_hash

    root = home.modules.parent
    upstream = home.modules / key
    (upstream / "commands/status.md").write_bytes(b"v1\n")
    patch = (
        b"--- a/commands/status.md\n+++ b/commands/status.md\n@@ -1 +1 @@\n-v1\n+" + edit + b"\n"
    )
    path = f"{key.replace('/', '-')}.patch"
    (root / path).write_bytes(patch)
    row = home.lock.dependencies[key]
    row.content_hash = compute_package_hash(upstream)
    home.lock.set_content_hash_stream(framed=True)
    with patched_source_image(
        upstream, VerifiedPackageSource(key, row.resolved_commit, row.content_hash), patch
    ) as image:
        row.patch = LockedPatchEvidence(key, path, image.patch_hash, image.image_hash)
        grants = {
            "retained-patch": image.image_hash,
            "patched-native": {pin_native_claude_source(image.path): image.image_hash},
        }
    home.lock.write(get_lockfile_path(root))
    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_bytes()) if manifest.exists() else {}
    records = {item["package"]: item for item in data.get("patches", [])}
    records[key] = {"package": key, "path": path}
    data.update(
        name="consumer",
        version="1.0.0",
        dependencies={"apm": list(records)},
        patches=list(records.values()),
    )
    data.setdefault("executables", {}).setdefault("allow", {})[key] = grants
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.mark.parametrize("prospective", [False, True])
def test_prepared_claude_copy_cold_and_warm_preserves_live_state(
    retained_copy, tmp_path, prospective
):
    from apm_cli.claude_plugins.prepared_copy import prepare_claude_copy, verify_claude_copy

    home = retained_copy
    key = "owner/alpha"
    settings = home.settings.read_bytes()
    with pytest.raises(ClaudeNativePluginError, match="Missing prepared"):
        verify_claude_copy(key, policy=None)

    if prospective:
        from contextlib import ExitStack

        from apm_cli.deps.lockfile import get_lockfile_path
        from apm_cli.install.audit_patches import AuditPatchReplay

        root, source, lock = home.modules.parent, home.modules / key, home.lock
        lock_path = get_lockfile_path(root)
        lock_path.unlink()
        with ExitStack() as lifetime:
            image = AuditPatchReplay(root, lock, enabled=True).verified_source(
                lifetime, lock.dependencies[key], source
            )
            prepared = prepare_claude_copy(
                key, upstream=source, prospective_lock=lock, effective_source=image
            )
        assert not lock_path.exists()
        lock.write(lock_path)
    else:
        prepared = prepare_claude_copy(key)
    assert prepare_claude_copy(key) == prepared
    assert verify_claude_copy(key, policy=None) == prepared
    assert prepared.payload_hash == fingerprint_native_claude_source(prepared.path)
    assert prepared.evidence.upstream_content_hash == home.lock.dependencies[key].content_hash
    assert (prepared.path / "commands/status.md").read_bytes() == b"v2\n"

    cold = tmp_path / "cold"
    (home.modules / key).rename(cold)
    assert verify_claude_copy(key, policy=None, upstream=cold) == prepared
    assert (cold / "commands/status.md").read_bytes() == b"v1\n"
    assert (home.plugins / "alpha/commands/status.md").read_text() == "v1"
    assert home.settings.read_bytes() == settings


def test_changed_intent_and_identity_preserve_earlier_generations(retained_copy):
    from apm_cli.claude_plugins.prepared_copy import prepare_claude_copy

    home = retained_copy
    first = prepare_claude_copy("owner/alpha")
    _set_retained_copy(home, edit=b"v3")
    next_copy = prepare_claude_copy("owner/alpha")
    home.source("other/alpha", "alpha")
    _set_retained_copy(home, "other/alpha", edit=b"v3")
    other = prepare_claude_copy("other/alpha")
    assert first.path != next_copy.path
    assert next_copy.path != other.path
    assert next_copy.evidence.record.image_hash == other.evidence.record.image_hash
    assert (first.path / "commands/status.md").read_bytes() == b"v2\n"


@pytest.mark.parametrize("fault", ["payload", "hardlink", "artifact", "upstream"])
def test_stale_or_unsafe_claude_copy_is_refused(retained_copy, fault):
    from apm_cli.claude_plugins.prepared_copy import prepare_claude_copy, verify_claude_copy
    from apm_cli.install.audit_patches import PatchReplayError
    from apm_cli.native_plugins.layout import NativeLayoutError

    home = retained_copy
    key = "owner/alpha"
    prepared = prepare_claude_copy(key)
    if fault == "payload":
        (prepared.path / "commands/status.md").write_bytes(b"tampered")
    elif fault == "hardlink":
        (prepared.path / "alias").hardlink_to(prepared.path / "commands/status.md")
    elif fault == "artifact":
        (home.modules.parent / "owner-alpha.patch").write_bytes(b"replaced")
    else:
        (home.modules / key / "commands/status.md").write_bytes(b"tampered")
    with pytest.raises((ClaudeNativePluginError, NativeLayoutError, PatchReplayError, ValueError)):
        verify_claude_copy(key, policy=None)


@pytest.mark.parametrize("grant", ["retained-patch", "patched-native"])
def test_missing_and_revoked_claude_consent(retained_copy, grant):
    import yaml

    from apm_cli.claude_plugins.prepared_copy import prepare_claude_copy, verify_claude_copy
    from apm_cli.install.patch_consent import PatchConsentError

    home = retained_copy
    key = "owner/alpha"
    manifest = home.modules.parent / "apm.yml"
    original = manifest.read_bytes()
    document = yaml.safe_load(original)
    del document["executables"]["allow"][key][grant]
    revoked = yaml.safe_dump(document).encode()
    manifest.write_bytes(revoked)
    with pytest.raises(PatchConsentError, match="consent"):
        prepare_claude_copy(key)
    manifest.write_bytes(original)
    prepare_claude_copy(key)
    manifest.write_bytes(revoked)
    with pytest.raises(PatchConsentError, match="consent"):
        verify_claude_copy(key, policy=None)
    assert manifest.read_bytes() == revoked


def test_claude_preparation_policy_and_manifest_only_refusal(retained_copy, monkeypatch):
    from apm_cli.claude_plugins import prepared_copy
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.install.audit_patches import PatchReplayError
    from apm_cli.policy.schema import ApmPolicy, DependencyPolicy

    key = "owner/alpha"
    with monkeypatch.context() as scoped:
        scoped.setattr(
            prepared_copy,
            "resolve_trust_policy",
            lambda *a, **kw: ApmPolicy(
                enforcement="block", dependencies=DependencyPolicy(deny_patched=True)
            ),
        )
        with pytest.raises(PatchReplayError, match="Policy forbids"):
            prepared_copy.prepare_claude_copy(key)
    retained_copy.lock.dependencies[key].patch = None
    retained_copy.lock.write(get_lockfile_path(retained_copy.modules.parent))
    with pytest.raises(ClaudeNativePluginError, match="locked patch evidence"):
        prepared_copy.prepare_claude_copy(key)


def test_failed_claude_publication_preserves_live_root_and_retry_converges(
    retained_copy, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor

    from apm_cli.claude_plugins.prepared_copy import prepare_claude_copy

    home = retained_copy
    key = "owner/alpha"
    rename = Path.rename
    settings = home.settings.read_bytes()

    def fail_publication(source, destination):
        if destination.name == "payload" and source.name == "payload":
            raise OSError("injected inactive publication failure")
        return rename(source, destination)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "rename", fail_publication)
        with pytest.raises(OSError, match="injected inactive publication failure"):
            prepare_claude_copy(key)
    assert home.settings.read_bytes() == settings
    assert (home.plugins / "alpha/commands/status.md").read_text() == "v1"
    assert not list((home.modules / ".claude").rglob(".staging-*"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = (pool.submit(prepare_claude_copy, key) for _ in range(2))
        assert first.result() == second.result()


def test_interrupted_claude_reservation_is_preserved(retained_copy):
    import hashlib

    from apm_cli.claude_plugins.prepared_copy import prepare_claude_copy
    from apm_cli.native_plugins.layout import NativeLayoutError

    home = retained_copy
    key = "owner/alpha"
    digest = home.lock.dependencies[key].patch.image_hash.removeprefix("sha256:")
    identity = hashlib.sha256(key.encode()).hexdigest()
    reservation = home.modules / ".claude/native-prepared" / identity / digest
    reservation.mkdir(parents=True)
    with pytest.raises(NativeLayoutError, match="Incomplete or unowned"):
        prepare_claude_copy(key)
    assert list(reservation.iterdir()) == []


def test_claude_verifier_refuses_locked_image_mismatch(retained_copy):
    from dataclasses import replace

    from apm_cli.claude_plugins.prepared_copy import prepare_claude_copy, verify_claude_copy
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.install.audit_patches import PatchReplayError

    home = retained_copy
    key = "owner/alpha"
    prepared = prepare_claude_copy(key)
    row = home.lock.dependencies[key]
    row.patch = replace(row.patch, image_hash="sha256:" + "0" * 64)
    home.lock.write(get_lockfile_path(home.modules.parent))
    with pytest.raises(PatchReplayError, match="patched-image fingerprint mismatch"):
        verify_claude_copy(key, policy=None)
    assert (prepared.path / "commands/status.md").read_bytes() == b"v2\n"


def test_guarded_claude_reconciliation_verifies_deployed_copy(retained_copy, monkeypatch, tmp_path):
    from dataclasses import replace

    from apm_cli.claude_plugins.prepared_copy import prepare_claude_copy
    from apm_cli.claude_plugins.registrar import verify_patched_claude_deployment
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.install.audit_patches import AuditPatchReplay, PatchReplayError
    from apm_cli.install.context import InstallContext
    from apm_cli.install.drift import CheckLogger, ReplayConfig, run_replay
    from apm_cli.install.patch_preparation import PatchEvidenceRefusal, _verify_frozen_native_patch
    from apm_cli.utils.content_hash import compute_file_hash

    home = retained_copy
    key = "owner/alpha"
    monkeypatch.setattr(
        "apm_cli.policy.outcome_routing.resolve_trust_policy", lambda *a, **kw: None
    )
    prepared = prepare_claude_copy(key)
    prior = native_ownership(home.lock)
    row = home.lock.dependencies[key]
    with pytest.raises(ClaudeNativePluginError, match="no verified native"):
        verify_patched_claude_deployment(key, policy=None)
    row.native_plugin = replace(row.native_plugin, fingerprint=prepared.payload_hash)
    home.lock.write(get_lockfile_path(home.modules.parent))
    with pytest.raises(ClaudeNativePluginError, match="verified persistent source"):
        home.reconcile(prior)
    reconcile_native_plugins(
        modules_dir=home.modules,
        scope=InstallScope.USER,
        previous=prior,
        lockfile=home.lock,
        retained=RetainedNativeDeployment(patched_copies={key: prepared}),
        deploy_root=home.home,
    )
    assert verify_patched_claude_deployment(key, policy=None) == prepared
    loose = home.home / ".github/instructions/alpha.instructions.md"
    loose.parent.mkdir(parents=True)
    loose.write_bytes((prepared.path / "commands/status.md").read_bytes())
    name = loose.relative_to(home.home).as_posix()
    row.deployed_files = [name]
    row.deployed_file_hashes = {name: compute_file_hash(loose)}
    DeploymentLedgerCodec.invalidate_legacy_projection(home.lock)
    home.lock.write(get_lockfile_path(home.modules.parent))
    replay = AuditPatchReplay(home.modules.parent, home.lock, enabled=True)
    assert replay.verify_registered_native(
        row,
        home.modules / key,
        home.modules,
        project_root=home.home,
        user_scope=True,
        policy=None,
    )
    frozen = InstallContext(
        project_root=home.home,
        apm_dir=home.modules.parent,
        apm_modules_dir=home.modules,
        existing_lockfile=home.lock,
        scope=InstallScope.USER,
        frozen=True,
    )
    _verify_frozen_native_patch(frozen, key, home.modules / key)
    replay.verify_live_loose_claims(key, home.home, ())
    scratch = tmp_path / "mixed-scratch"
    config = ReplayConfig(
        project_root=home.modules.parent,
        lockfile_path=get_lockfile_path(home.modules.parent),
        scratch_root=scratch,
        user_scope=True,
        retained_patches=True,
        policy_provider=lambda: None,
    )

    def render_from_effective(info, replay_root, **kwargs):
        payload = (info.install_path / "commands/status.md").read_bytes()
        assert payload == b"v2\n"
        target = replay_root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        return {"deployed_files": [name], "native_claude_plugin": True}

    monkeypatch.setattr(
        "apm_cli.install.services.integrate_package_primitives", render_from_effective
    )
    assert run_replay(config, CheckLogger(verbose=False)) == scratch
    import stat
    from types import SimpleNamespace

    lstat = Path.lstat

    def junction(path):
        if path == loose.parent:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        return lstat(path)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "lstat", junction)
        with pytest.raises(PatchReplayError, match="loose deployment differs"):
            replay.verify_live_loose_claims(key, home.home, ())

    loose.write_bytes(b"loose content modified")
    assert replay.verify_registered_native(
        row,
        home.modules / key,
        home.modules,
        project_root=home.home,
        user_scope=True,
        policy=None,
    )
    with pytest.raises(PatchReplayError, match="loose deployment differs"):
        run_replay(config, CheckLogger(verbose=False))
    with pytest.raises(PatchEvidenceRefusal, match="loose deployment differs"):
        _verify_frozen_native_patch(frozen, key, home.modules / key)
    loose.unlink()
    with pytest.raises(PatchReplayError, match="loose deployment differs"):
        replay.verify_live_loose_claims(key, home.home, ())
    loose.write_bytes((prepared.path / "commands/status.md").read_bytes())
    expected_hashes = row.deployed_file_hashes
    row.deployed_file_hashes = {}
    DeploymentLedgerCodec.invalidate_legacy_projection(home.lock)
    home.lock.write(get_lockfile_path(home.modules.parent))
    with pytest.raises(PatchReplayError, match="missing hashed loose deployment evidence"):
        run_replay(config, CheckLogger(verbose=False))
    row.deployed_file_hashes = expected_hashes
    DeploymentLedgerCodec.invalidate_legacy_projection(home.lock)
    home.lock.write(get_lockfile_path(home.modules.parent))
    active = home.plugins / "alpha/commands/status.md"
    active.write_bytes(b"locally modified")
    with pytest.raises(AgentPluginDeploymentBoundaryError, match="deployed copy differs"):
        verify_patched_claude_deployment(key, policy=None)
    with pytest.raises(PatchReplayError, match="deployed copy differs"):
        run_replay(config, CheckLogger(verbose=False))
    with pytest.raises(PatchEvidenceRefusal, match="deployed copy differs"):
        _verify_frozen_native_patch(frozen, key, home.modules / key)
    assert (prepared.path / "commands/status.md").read_bytes() == b"v2\n"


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
