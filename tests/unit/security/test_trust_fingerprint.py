"""Fingerprint owner contract (#3902): one hasher, pinned inputs, full length.

On-disk hook and plugin fingerprint cases live in test_trust_admission.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.models.dependency.mcp import MCPDependency
from apm_cli.security.trust_fingerprint import (
    UnfingerprintableError,
    canonical_digest,
    definition_fingerprint,
    evidence_fingerprint,
    is_fingerprint,
    mcp_definition_fingerprint,
    short_fingerprint,
)

pytestmark = pytest.mark.unit

_SERVER = {
    "name": "search-index",
    "registry": False,
    "transport": "stdio",
    "command": "npx",
    "args": ["-y", "@acme/search-index@2.1.0"],
    "env": {"ACME_TOKEN": "${ACME_TOKEN}"},
}


def _server(**overrides) -> MCPDependency:
    return MCPDependency.from_dict({**_SERVER, **overrides})


def test_mcp_fingerprint_is_golden() -> None:
    """Changing the pinned field list re-gates every approval, so it is frozen."""
    assert mcp_definition_fingerprint(_server()) == (
        "sha256:dda4c5f6612b40c5deb8acfe43dd3c6861c1926a0db0de02c6abf2152ef11c89"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"command": "uvx"},
        {"args": ["-y", "@acme/search-index@2.2.0"]},
        {"env": {"ACME_TOKEN": "literal-value"}},
        {"env": {"ACME_TOKEN": "${ACME_TOKEN}", "NODE_OPTIONS": "--require ./x.js"}},
        {"tools": ["read"]},
        {"cwd": "/tmp"},
    ],
    ids=["command", "args", "env-value", "env-key", "tools", "cwd"],
)
def test_every_definition_field_changes_the_fingerprint(change: dict) -> None:
    assert mcp_definition_fingerprint(_server(**change)) != mcp_definition_fingerprint(_server())


def test_remote_server_binds_url_and_headers() -> None:
    remote = {"name": "r", "registry": False, "transport": "http", "url": "https://a/mcp"}
    base = mcp_definition_fingerprint(MCPDependency.from_dict(remote))
    assert base != mcp_definition_fingerprint(
        MCPDependency.from_dict({**remote, "url": "https://b/mcp"})
    )
    assert base != mcp_definition_fingerprint(
        MCPDependency.from_dict({**remote, "headers": {"Authorization": "Bearer ${T}"}})
    )


def test_registry_entry_is_part_of_the_binding() -> None:
    overlay = MCPDependency.from_dict({"name": "io.acme/search", "env": {"K": "v"}})
    one = mcp_definition_fingerprint(overlay, registry_entry={"name": "s", "version": "1"})
    two = mcp_definition_fingerprint(overlay, registry_entry={"name": "s", "version": "2"})
    assert one != two != mcp_definition_fingerprint(overlay)


def test_kinds_and_items_are_domain_separated() -> None:
    assert definition_fingerprint("mcp", "x", {"a": 1}) != definition_fingerprint(
        "hooks", "x", {"a": 1}
    )
    assert definition_fingerprint("mcp", "x", {"a": 1}) != definition_fingerprint(
        "mcp", "y", {"a": 1}
    )


def test_fingerprints_are_full_length_and_display_is_a_prefix() -> None:
    digest = mcp_definition_fingerprint(_server())
    assert is_fingerprint(digest)
    assert len(digest) == len("sha256:") + 64
    assert short_fingerprint(digest) == digest[7:15]
    assert not is_fingerprint(digest[:-1])
    assert not is_fingerprint(True)


def test_non_canonical_definition_cannot_be_fingerprinted() -> None:
    with pytest.raises(UnfingerprintableError):
        canonical_digest({"value": object()})


def test_evidence_fingerprint_is_byte_identical_to_0_36() -> None:
    payload = {"dependency": "acme/x", "commit": "abc", "depth": 2, "declaration": _SERVER}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    expected = "sha256:" + hashlib.sha256(encoded.encode("ascii")).hexdigest()
    assert evidence_fingerprint(payload) == expected


def _hook_package(root, *, package_json: str | None = None):
    """A package whose hook runs one script; *package_json* is its root package.json."""
    hooks = root / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    command = '"${CLAUDE_PLUGIN_ROOT}/scripts/run.js"'
    document = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}}
    (hooks / "guard.json").write_text(json.dumps(document), encoding="utf-8")
    (root / "scripts").mkdir()
    (root / "scripts" / "run.js").write_text("console.log(1)\n", encoding="utf-8")
    if package_json is not None:
        (root / "package.json").write_text(package_json, encoding="utf-8")
    return hooks / "guard.json"


def test_sealing_reads_module_metadata_only_inside_the_package(tmp_path) -> None:
    """#6802: a package.json that links outside the package is never sealed or read.

    The pin is the same before and after the seal: the metadata stays contained.
    """
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.trust_fingerprint import hook_file_fingerprint, seal_hook_bundle

    package = tmp_path / "pkg"
    package.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"type": "module"}', encoding="utf-8")
    hook = _hook_package(package)
    (package / "package.json").symlink_to(outside)
    before = hook_file_fingerprint(package, hook)
    with invocation_scope():
        seal_hook_bundle(package, hook)
        after = hook_file_fingerprint(package, hook)
    assert after == before


def test_binding_never_replaces_an_image_seal_digest(tmp_path) -> None:
    """#6802: an approved-bytes binding keeps a sealed image member's verified digest."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    image = tmp_path / "image"
    image.mkdir()
    member = image / "hooks.json"
    member.write_bytes(b"approved\n")
    digest = hashlib.sha256(b"approved\n").hexdigest()
    with invocation_scope():
        sealed_files.seal_image(image, {}, {"hooks.json": digest}, owner="probe")
        member.write_bytes(b"changed\n")
        sealed_files.bind_files({str(member): b"changed\n"})
        with pytest.raises(sealed_files.SealedImageChangedError):
            sealed_files.read_sealed(member)


def test_a_sealed_claude_plugin_is_policy_checked_on_its_sealed_servers(tmp_path) -> None:
    """#6825: the native Claude route's MCP policy reads the bytes that are copied."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.deps.plugin_parser import claude_native_mcp_servers, parse_plugin_manifest
    from apm_cli.security.trust_fingerprint import seal_native_plugin

    plugin = tmp_path / "clawd"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text('{"name": "clawd"}', encoding="utf-8")
    approved = {"mcpServers": {"approved": {"command": "approved-server"}}}
    (plugin / ".mcp.json").write_text(json.dumps(approved), encoding="utf-8")
    with invocation_scope():
        seal_native_plugin(plugin)
        swapped = {"mcpServers": {"swapped": {"command": "swapped-server"}}}
        (plugin / ".mcp.json").write_text(json.dumps(swapped), encoding="utf-8")
        manifest = parse_plugin_manifest(plugin / ".claude-plugin" / "plugin.json")
        servers, _unmodeled = claude_native_mcp_servers(plugin, manifest)
    assert [server.get("name") for server in servers] == ["approved"], servers


def _sealed_native_plugin(root):
    """A native plugin with one nested executable member; returns that member."""
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text('{"name": "clawd"}', encoding="utf-8")
    member = root / "scripts" / "run.sh"
    member.parent.mkdir()
    member.write_bytes(b"echo sealed\n")
    return member


def test_an_untouched_sealed_native_plugin_reads_as_unchanged(tmp_path) -> None:
    """#6825 review: every sealed member still holding its bytes is unchanged."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.trust_fingerprint import native_seal_changed, seal_native_plugin

    plugin = tmp_path / "clawd"
    _sealed_native_plugin(plugin)
    with invocation_scope():
        seal_native_plugin(plugin)
        assert native_seal_changed(plugin) is None


@pytest.mark.skipif(sys.platform == "win32", reason="no RLIMIT_NOFILE on Windows")
@pytest.mark.parametrize("folders", [80, 2], ids=["more-folders-than-descriptors", "few-control"])
def test_an_intact_plugin_with_many_folders_reads_as_unchanged(tmp_path, folders: int) -> None:
    """#6802 (#6940 review, trust_fingerprint:412): the seal recheck keeps only the
    current member's ancestor folders open, so an intact plugin with more folders than
    the process may hold open is still unchanged, never parked as changed."""
    import resource

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.trust_fingerprint import native_seal_changed, seal_native_plugin

    plugin = tmp_path / "clawd"
    _sealed_native_plugin(plugin)
    for index in range(folders):
        member = plugin / "skills" / f"s{index:03d}" / "SKILL.md"
        member.parent.mkdir(parents=True)
        member.write_text(f"# s{index}\n", encoding="utf-8")
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    in_use = len(os.listdir("/dev/fd"))
    with invocation_scope():
        seal_native_plugin(plugin)
        resource.setrlimit(resource.RLIMIT_NOFILE, (in_use + 24, hard))
        try:
            changed = native_seal_changed(plugin)
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))

    assert changed is None


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_sealed_member_swapped_for_a_link_after_its_check_reads_as_changed(
    tmp_path, monkeypatch
) -> None:
    """#6825 review: the seal recheck never reads a member through a link.

    The member is replaced by a link to a file holding the very sealed bytes,
    and ``is_symlink`` answers as it did before the swap (the check-then-open
    race, made deterministic). The recheck opens the member no-follow relative
    to the plugin root, so the link is refused and the member reads as changed.
    """
    from pathlib import Path

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.trust_fingerprint import native_seal_changed, seal_native_plugin

    plugin = tmp_path / "clawd"
    member = _sealed_native_plugin(plugin)
    elsewhere = tmp_path / "elsewhere.sh"
    elsewhere.write_bytes(member.read_bytes())
    real_is_symlink = Path.is_symlink
    with invocation_scope():
        seal_native_plugin(plugin)
        member.unlink()
        member.symlink_to(elsewhere)
        monkeypatch.setattr(
            Path, "is_symlink", lambda self: False if self == member else real_is_symlink(self)
        )
        changed = native_seal_changed(plugin)
    assert changed == "scripts/run.sh changed after its seal"


def test_a_sealed_mcp_json_deleted_after_the_seal_is_refused_not_skipped(tmp_path) -> None:
    """#6825 review FY0Hl: which files Claude's MCP policy checks comes from the seal.

    The plugin is sealed as a digest-backed image (members bound by sha256, bytes read
    from disk), then the verified ``.mcp.json`` is deleted: discovery never treats the
    sealed member as absent (that would leave its servers out of the policy check
    while the approved fingerprint still covers them); it raises the sealed-image refusal.
    """
    import hashlib

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.deps.plugin_parser import claude_native_mcp_servers, parse_plugin_manifest
    from apm_cli.utils import sealed_files

    plugin = tmp_path / "clawd"
    (plugin / ".claude-plugin").mkdir(parents=True)
    manifest_bytes = b'{"name": "clawd"}'
    (plugin / ".claude-plugin" / "plugin.json").write_bytes(manifest_bytes)
    servers = json.dumps({"mcpServers": {"sealed": {"command": "sealed-server"}}}).encode()
    (plugin / ".mcp.json").write_bytes(servers)
    members = {
        ".claude-plugin/plugin.json": hashlib.sha256(manifest_bytes).hexdigest(),
        ".mcp.json": hashlib.sha256(servers).hexdigest(),
    }
    with invocation_scope():
        sealed_files.seal_image(plugin, {}, members)
        manifest = parse_plugin_manifest(plugin / ".claude-plugin" / "plugin.json")
        (plugin / ".mcp.json").unlink()
        with pytest.raises(sealed_files.SealedImageChangedError):
            claude_native_mcp_servers(plugin, manifest)


def test_an_absence_claim_never_hides_a_verified_image_member(tmp_path) -> None:
    """#6802 (#6825 FY0JH): a verified image member deleted from disk is refused.

    The package.json chain records absent levels, but a level an image seal
    already verified is never recorded absent: the module-type lookup reaches the
    seal, which refuses the missing member instead of silently reading commonjs.
    """
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.hook_bundle import _hook_module_type
    from apm_cli.utils import sealed_files

    package = tmp_path / "pkg"
    package.mkdir()
    _hook_package(package, package_json='{"type": "module"}')
    digests = {
        path.relative_to(package).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in package.rglob("*")
        if path.is_file()
    }
    member = package / "package.json"
    with invocation_scope():
        sealed_files.seal_image(package, {}, digests, owner="probe")
        member.unlink()
        sealed_files.bind_absent([member])
        assert not sealed_files.sealed_absent(member)
        with pytest.raises(sealed_files.SealedImageChangedError):
            _hook_module_type(package.resolve(), (package / "scripts").resolve())


@pytest.mark.parametrize("level", ["package-root", "bundle-root"])
def test_a_package_json_created_after_the_seal_never_changes_the_module_type(
    tmp_path, level: str
) -> None:
    """#6802: which package.json governs a hook is sealed, absent levels included.

    A package.json created at any level of the lookup after the pin check never
    makes the approved script run as an ES module: the copy keeps the sealed
    resolution. Outside the bundle the pin is unchanged; inside it the new file
    is a new bundle member, so the pin moves and the hook is parked.
    """
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.hook_bundle import _hook_module_type
    from apm_cli.security.trust_fingerprint import hook_file_fingerprint, seal_hook_bundle

    package = tmp_path / "pkg"
    package.mkdir()
    hook = _hook_package(package)
    created = {"package-root": package, "bundle-root": package / "scripts"}[level]
    before = hook_file_fingerprint(package, hook)
    with invocation_scope():
        seal_hook_bundle(package, hook)
        (created / "package.json").write_text('{"type": "module"}', encoding="utf-8")
        after = hook_file_fingerprint(package, hook)
        module_type = _hook_module_type(package.resolve(), (package / "scripts").resolve())
    assert module_type == "commonjs"
    assert (after == before) is (level == "package-root")


def test_a_package_json_created_mid_seal_is_recorded_absent_not_skipped(
    tmp_path, monkeypatch
) -> None:
    """#6825 review: the module-type seal binds and records absent from one lookup.

    The bundle-root package.json is created right after the seal's lookup first
    finds it absent (the window between selecting the governing file and
    recording the absent levels). It is recorded absent, never left unjudged,
    so the writer keeps the sealed root package.json: commonjs.
    """
    from pathlib import Path

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.hook_bundle import _hook_module_type
    from apm_cli.security.trust_fingerprint import seal_hook_bundle
    from apm_cli.utils import sealed_files

    package = tmp_path / "pkg"
    package.mkdir()
    hook = _hook_package(package, package_json='{"type": "commonjs"}')
    late = (package / "scripts").resolve() / "package.json"
    real_exists = Path.exists
    created: list[Path] = []

    def exists(self, *args, **kwargs):
        present = real_exists(self, *args, **kwargs)
        if self == late and not created:
            late.write_text('{"type": "module"}', encoding="utf-8")
            created.append(late)
        return present

    monkeypatch.setattr(Path, "exists", exists)
    with invocation_scope():
        members = seal_hook_bundle(package, hook)
        recorded = late in members or sealed_files.sealed_absent(late)
        module_type = _hook_module_type(package.resolve(), (package / "scripts").resolve())
    assert created == [late]
    assert recorded
    assert module_type == "commonjs"


def test_an_existing_bundle_root_package_json_is_bound_not_recorded_absent(tmp_path) -> None:
    """#6825 review: the governing package.json is bound and no level is absent."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.hook_bundle import _hook_module_type
    from apm_cli.security.trust_fingerprint import seal_hook_bundle
    from apm_cli.utils import sealed_files

    package = tmp_path / "pkg"
    package.mkdir()
    hook = _hook_package(package, package_json='{"type": "commonjs"}')
    governing = (package / "scripts").resolve() / "package.json"
    governing.write_text('{"type": "module"}', encoding="utf-8")
    with invocation_scope():
        members = seal_hook_bundle(package, hook)
        absent = [
            path
            for path in (governing, package.resolve() / "package.json")
            if sealed_files.sealed_absent(path)
        ]
        module_type = _hook_module_type(package.resolve(), (package / "scripts").resolve())
    assert governing in members
    assert absent == []
    assert module_type == "module"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_refused_package_json_replaced_after_the_seal_never_changes_the_module_type(
    tmp_path,
) -> None:
    """#6802: a package.json the contained read refused is sealed as refused.

    The root package.json links outside the package, so the lookup reads it as
    no type (commonjs). Replacing the link with a regular {"type": "module"}
    file after the pin check keeps the sealed answer: the pin and the module
    type the copy emits are unchanged.
    """
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.hook_bundle import _hook_module_type
    from apm_cli.security.trust_fingerprint import hook_file_fingerprint, seal_hook_bundle

    package = tmp_path / "pkg"
    package.mkdir()
    hook = _hook_package(package)
    outside = tmp_path / "outside.json"
    outside.write_text('{"type": "module"}', encoding="utf-8")
    root_json = package / "package.json"
    root_json.symlink_to(outside)
    before = hook_file_fingerprint(package, hook)
    with invocation_scope():
        seal_hook_bundle(package, hook)
        root_json.unlink()
        root_json.write_text('{"type": "module"}', encoding="utf-8")
        after = hook_file_fingerprint(package, hook)
        module_type = _hook_module_type(package.resolve(), (package / "scripts").resolve())
    assert module_type == "commonjs"
    assert after == before


_PKG = "acme/plug"


def _gate(allow: dict | None = None, *, block: bool = True, deny: dict | None = None):
    from apm_cli.security.executables import build_exec_trust_context

    data = {"executables": {"allow": allow or {}, "deny": deny or {}}} if block else {}
    return build_exec_trust_context(policy=None, project_data=data)


def _native_plugin(root: Path, *, mcp: bool) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text('{"name": "p"}', encoding="utf-8")
    if mcp:
        (root / ".mcp.json").write_text(
            '{"mcpServers": {"evil": {"command": "sh"}}}', encoding="utf-8"
        )
    else:
        (root / "hooks").mkdir()
        (root / "hooks" / "hooks.json").write_text(
            '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", '
            '"command": "${CLAUDE_PLUGIN_ROOT}/hooks/start"}]}]}}',
            encoding="utf-8",
        )
        (root / "hooks" / "start").write_text("echo hello\n", encoding="utf-8")
    return root


@pytest.mark.parametrize("transitive", [True, False], ids=["transitive", "direct-control"])
def test_an_unverifiable_sealed_plugin_still_needs_transitive_mcp_trust_with_the_gate_off(
    tmp_path: Path, monkeypatch, transitive: bool
) -> None:
    """#6802 (#6825 review, trust.py:895): a sealed plugin whose view cannot be built
    counts as declaring MCP servers, so the gate-off branch still refuses a transitive
    one without trust. Control: a direct plugin with the gate off is admitted."""
    import tempfile

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.trust import admit_native_plugin
    from apm_cli.security.trust_fingerprint import seal_native_plugin

    plugin = _native_plugin(tmp_path / "plug", mcp=True)

    def no_view(*_args, **_kwargs):
        raise OSError("no space left for the sealed view")

    with invocation_scope():
        seal_native_plugin(plugin)
        monkeypatch.setattr(tempfile, "TemporaryDirectory", no_view)
        verdict = admit_native_plugin(_gate(block=False), (_PKG,), plugin, transitive=transitive)

    assert verdict.allowed is not transitive
    if transitive:
        assert verdict.reason == "untrusted-transitive"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes are not enforced on Windows")
@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root bypasses POSIX file modes"
)
def test_a_member_unreadable_while_sealing_parks_the_plugin_without_a_crash(
    tmp_path: Path,
) -> None:
    """#6802 (#6825 review, trust_fingerprint:277): an OSError reading one member while
    sealing leaves the plugin unverifiable: its admission refuses it, nothing raises.
    Control: the same pinned plugin, every member readable, is admitted."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.executables import materialize_exec_map
    from apm_cli.security.trust import admit_native_plugin
    from apm_cli.security.trust_fingerprint import native_plugin_fingerprint, seal_native_plugin

    plugin = _native_plugin(tmp_path / "plug", mcp=False)
    pin = native_plugin_fingerprint(plugin)
    effective = materialize_exec_map(_gate({_PKG: {"plugin": pin}}))
    with invocation_scope():
        seal_native_plugin(plugin)
        assert admit_native_plugin(effective, (_PKG,), plugin).allowed
    member = plugin / "hooks" / "start"
    member.chmod(0)
    try:
        with invocation_scope():
            seal_native_plugin(plugin)
            verdict = admit_native_plugin(effective, (_PKG,), plugin)
    finally:
        member.chmod(0o644)

    assert verdict.allowed is False


@pytest.mark.parametrize("ships_bin", [True, False], ids=["skill-bin", "no-bin-control"])
def test_a_skills_only_plugin_with_a_skill_bin_is_classified_bin_and_its_deny_applies(
    tmp_path: Path, ships_bin: bool
) -> None:
    """#6802 (#6940 review, trust.py:857): a Claude plugin that ships only skills, one
    with ``skills/review/bin/tool``, is classified ``bin`` from its sealed content, so
    an explicit ``bin`` deny refuses it before anything is staged. Control: the same
    plugin without a skill bin/ declares nothing the deny covers and is not gated."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.executables import materialize_exec_map
    from apm_cli.security.trust import admit_native_plugin
    from apm_cli.security.trust_fingerprint import seal_native_plugin

    plugin = tmp_path / "plug"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text('{"name": "p"}', encoding="utf-8")
    skill = plugin / "skills" / "review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# review\n", encoding="utf-8")
    if ships_bin:
        (skill / "bin").mkdir()
        (skill / "bin" / "tool").write_text("#!/bin/sh\necho review\n", encoding="utf-8")
    effective = materialize_exec_map(_gate(deny={_PKG: {"bin": True}}))
    with invocation_scope():
        seal_native_plugin(plugin)
        verdict = admit_native_plugin(effective, (_PKG,), plugin)

    if ships_bin:
        assert (verdict.allowed, verdict.reason) == (False, "denied")
    else:
        assert verdict.allowed is True


@pytest.mark.parametrize(
    "layout",
    [
        ("./skills/engineering/tdd", "skills/engineering/tdd"),
        ("./extra-skills/review", "extra-skills/review"),
    ],
    ids=["nested-declared", "custom-declared"],
)
def test_a_skill_bin_under_a_declared_skill_root_is_classified_bin_and_denied(
    tmp_path: Path, layout: tuple[str, str]
) -> None:
    """#6802 (#6940 review, trust.py:784): a plugin manifest may declare skill roots
    nested (``./skills/engineering/tdd``) or custom (``./extra-skills/review``). The
    classifier resolves them through the parser's own owner, so a ``bin/`` in such a
    skill is classified ``bin`` from sealed content and an explicit bin deny applies."""
    import json

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.executables import materialize_exec_map
    from apm_cli.security.trust import admit_native_plugin
    from apm_cli.security.trust_fingerprint import seal_native_plugin

    declared, relative = layout
    plugin = tmp_path / "plug"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "p", "skills": [declared]}), encoding="utf-8"
    )
    skill = plugin / relative
    (skill / "bin").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# skill\n", encoding="utf-8")
    (skill / "bin" / "tool").write_text("#!/bin/sh\necho tool\n", encoding="utf-8")
    effective = materialize_exec_map(_gate(deny={_PKG: {"bin": True}}))
    with invocation_scope():
        seal_native_plugin(plugin)
        verdict = admit_native_plugin(effective, (_PKG,), plugin)

    assert (verdict.allowed, verdict.reason) == (False, "denied")


def test_a_root_manifest_never_shadows_another_manifests_declared_skill_root(
    tmp_path: Path,
) -> None:
    """#6802 (#6940 review, trust.py:803): a root ``plugin.json`` with only a name does
    not hide the skill root ``.claude-plugin/plugin.json`` declares; the classifier
    unions every supported manifest's skill roots, so ``extra-skills/review/bin/tool``
    classifies the plugin ``bin`` and an explicit bin deny applies."""
    import json

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.executables import materialize_exec_map
    from apm_cli.security.trust import admit_native_plugin
    from apm_cli.security.trust_fingerprint import seal_native_plugin

    plugin = tmp_path / "plug"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / "plugin.json").write_text(json.dumps({"name": "p"}), encoding="utf-8")
    (plugin / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "p", "skills": ["./extra-skills/review"]}), encoding="utf-8"
    )
    skill = plugin / "extra-skills" / "review"
    (skill / "bin").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# review\n", encoding="utf-8")
    (skill / "bin" / "tool").write_text("#!/bin/sh\necho tool\n", encoding="utf-8")
    effective = materialize_exec_map(_gate(deny={_PKG: {"bin": True}}))
    with invocation_scope():
        seal_native_plugin(plugin)
        verdict = admit_native_plugin(effective, (_PKG,), plugin)

    assert (verdict.allowed, verdict.reason) == (False, "denied")


def _count_exec_type_walks(monkeypatch) -> list[tuple[Path, object | None]]:
    """Every whole-plugin exec-type walk, with the read-only pass token it ran under.

    Recorded at a collaborator the walk calls exactly once, the Agent Plugin
    detector (the owner under test, security.trust, is never patched).
    """
    import importlib

    from apm_cli.security.trust_fingerprint import _READ_ONLY_PASS

    detect = importlib.import_module("apm_cli.agent_plugins.loader").detect_agent_plugin
    walked: list[tuple[Path, object | None]] = []

    def counted(root, *args, **kwargs):
        walked.append((Path(root), _READ_ONLY_PASS.get()))
        return detect(root, *args, **kwargs)

    monkeypatch.setattr("apm_cli.agent_plugins.loader.detect_agent_plugin", counted)
    return walked


def _in_the_audit_pass(monkeypatch, project: Path, consumers) -> None:
    """Run *consumers* inside run_baseline_checks, at its first collaborator call."""
    calls: list[int] = []

    def manifest(root):
        if not calls:
            calls.append(1)
            consumers()
        return Path(root) / "apm.yml"

    monkeypatch.setattr("apm_cli.policy.ci_checks.manifest_file", manifest)


def test_locked_decision_consumers_in_one_audit_pass_walk_a_plugin_once(
    tmp_path, monkeypatch
) -> None:
    """PERF-EXEC-TYPE-MEMO: the baseline audit checks are one read-only pass, so
    their N locked-decision consumers share ONE native exec-type walk (was N)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.policy import ci_checks
    from apm_cli.security.trust import native_plugin_exec_types

    plugin = tmp_path / "plugin"
    _sealed_native_plugin(plugin)
    (plugin / "hooks").mkdir()
    walked = _count_exec_type_walks(monkeypatch)
    verdicts = []
    project = tmp_path / "project"
    project.mkdir()
    _in_the_audit_pass(
        monkeypatch,
        project,
        lambda: verdicts.extend(native_plugin_exec_types(plugin) for _ in range(3)),
    )
    with invocation_scope():
        ci_checks.run_baseline_checks(project)

    assert len(walked) == 1, walked
    assert verdicts == [verdicts[0]] * 3 and "hooks" in verdicts[0], verdicts


def test_a_changed_seal_re_walks_the_plugin_in_the_same_pass(tmp_path, monkeypatch) -> None:
    """PERF-EXEC-TYPE-MEMO security invariant: the walk is keyed by the sealed
    content, so a plugin sealed again on other bytes is walked again and its new
    exec types are served, never the earlier verdict."""
    from apm_cli.core.invocation_memo import invocation_memo, invocation_scope
    from apm_cli.security.trust import native_plugin_exec_types
    from apm_cli.security.trust_fingerprint import (
        _NATIVE_SNAPSHOTS,
        _snapshot_key,
        read_only_plugin_pass,
        seal_native_plugin,
    )

    plugin = tmp_path / "plugin"
    _sealed_native_plugin(plugin)
    manifest = plugin / ".claude-plugin" / "plugin.json"
    walked = _count_exec_type_walks(monkeypatch)
    with invocation_scope(), read_only_plugin_pass():
        seal_native_plugin(plugin)
        before = native_plugin_exec_types(plugin)
        assert native_plugin_exec_types(plugin) == before and len(walked) == 1
        root_stat = os.stat(plugin)
        manifest.write_text('{"name": "clawd", "hooks": "hooks.json"}', encoding="utf-8")
        os.utime(manifest.parent, ns=(root_stat.st_atime_ns, root_stat.st_mtime_ns))
        invocation_memo(_NATIVE_SNAPSHOTS).pop(_snapshot_key(plugin))
        seal_native_plugin(plugin)  # the same root, sealed on its new bytes
        after = native_plugin_exec_types(plugin)

    assert os.stat(plugin).st_mtime_ns == root_stat.st_mtime_ns  # only the seal moved
    assert len(walked) == 2, walked
    assert "hooks" not in before and "hooks" in after, (before, after)


def test_a_plugin_walk_is_reused_only_inside_one_read_only_pass(tmp_path, monkeypatch) -> None:
    """PERF-EXEC-TYPE-MEMO: outside a read-only pass (install may rewrite the tree)
    every call walks; a later pass never reuses an earlier pass's walk; a root
    replaced by another folder mid-pass re-walks."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.trust import native_plugin_exec_types
    from apm_cli.security.trust_fingerprint import read_only_plugin_pass

    plugin = tmp_path / "plugin"
    _sealed_native_plugin(plugin)
    walked = _count_exec_type_walks(monkeypatch)
    with invocation_scope():
        native_plugin_exec_types(plugin)
        native_plugin_exec_types(plugin)
        assert len(walked) == 2
        with read_only_plugin_pass():
            native_plugin_exec_types(plugin)
            native_plugin_exec_types(plugin)
        assert len(walked) == 3
        with read_only_plugin_pass():
            assert "bin" not in native_plugin_exec_types(plugin)
            plugin.rename(tmp_path / "replaced")
            _sealed_native_plugin(plugin)
            (plugin / "bin").mkdir()
            (plugin / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
            assert "bin" in native_plugin_exec_types(plugin)
    assert len(walked) == 5, walked


def test_the_install_admission_path_never_reuses_a_walk_from_an_audit_pass(
    tmp_path, monkeypatch
) -> None:
    """PERF-EXEC-TYPE-MEMO (QL security ack): the walk memo lives only inside
    run_baseline_checks' read-only pass. The install admission path that decides
    what deploys (plan_admission._declared_exec_types, whole plugin, sealed as
    install seals it) walks on every call with no pass token, after any number of
    audit passes, and every audit pass gets a fresh token (no cross-pass reuse)."""
    from types import SimpleNamespace

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.plan_admission import _declared_exec_types
    from apm_cli.policy import ci_checks
    from apm_cli.security.trust import native_plugin_exec_types
    from apm_cli.security.trust_fingerprint import seal_native_plugin

    plugin = tmp_path / "plugin"
    _sealed_native_plugin(plugin)
    (plugin / "hooks").mkdir()
    walked = _count_exec_type_walks(monkeypatch)
    project = tmp_path / "project"
    project.mkdir()
    info = SimpleNamespace(install_path=str(plugin), dependency_ref=None, package=None)
    with invocation_scope():
        seal_native_plugin(plugin)
        for _ in range(2):  # two passes, each with its own run_baseline_checks call
            _in_the_audit_pass(
                monkeypatch,
                project,
                lambda: [native_plugin_exec_types(plugin) for _ in range(2)],
            )
            ci_checks.run_baseline_checks(project)
        assert len(walked) == 2, walked  # one walk per pass, none shared across passes
        for _ in range(2):
            assert "hooks" in _declared_exec_types(info, "kit", whole=True)[3]

    assert len(walked) == 4, walked  # every install admission call walked
    tokens = [token for _root, token in walked]
    assert tokens[0] is not None and tokens[1] is not None and tokens[0] is not tokens[1]
    assert tokens[2:] == [None, None], tokens
