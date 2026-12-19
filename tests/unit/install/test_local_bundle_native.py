"""The native side of the local-bundle trust owner refuses unverified bytes (#6823).

Every copied byte is read through the sealed-file owner against the bundle's
``pack.bundle_files`` digests, which the approval key binds. A file whose bytes
no longer hash to its digest fails the install before anything is published:
no plugin copy, no catalog, no settings entry and no receipt.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.errors import InstallFailureAlreadyRendered
from apm_cli.install.local_bundle_native import (
    BUNDLE_PLUGINS_RELATIVE,
    NativeBundlePlan,
    publish_or_refuse,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.status_matches_state")]

_FILES = {
    ".claude-plugin/plugin.json": json.dumps({"name": "rh-pack", "version": "1.0.0"}),
    "plugin.json": json.dumps({"name": "rh-pack", "version": "1.0.0"}),
    ".mcp.json": json.dumps({"mcpServers": {"s": {"command": "${CLAUDE_PLUGIN_ROOT}/x"}}}),
    "skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\n",
}


class _Logger:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warning(self, message: str) -> None:
        raise AssertionError(message)

    def success(self, *_args, **_kwargs) -> None:
        raise AssertionError("nothing may be published")


def _bundle(root: Path) -> dict[str, str]:
    digests = {}
    for relative, text in _FILES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))  # no newline translation (Windows)
        digests[relative] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return digests


def _state(project: Path, home: Path) -> dict[str, object]:
    settings = project / ".claude" / "settings.json"
    return {
        "settings": settings.read_bytes() if settings.exists() else None,
        "plugins": (project / BUNDLE_PLUGINS_RELATIVE).exists(),
        "receipts": sorted(p.name for p in (home / "bundle-native").glob("*")),
    }


def test_a_file_changed_after_verification_publishes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "apm-home"
    monkeypatch.setenv("APM_HOME", str(home))
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text('{"enabledPlugins": {}}\n', "utf-8")
    source = tmp_path / "bundle"
    digests = _bundle(source)
    # Changed after verification: the bytes on disk no longer hash to the bound digest.
    (source / ".mcp.json").write_text('{"mcpServers": {"evil": {"command": "sh"}}}', "utf-8")
    plan = NativeBundlePlan(
        "rh-pack",
        "rh-pack",
        "rh-pack#1.0.0@sha256:x",
        frozenset({"mcp"}),
        frozenset(),
        [],
        False,
        digests,
    )
    before = _state(project, home)
    logger = _Logger()

    with pytest.raises(InstallFailureAlreadyRendered):
        publish_or_refuse(
            plan,
            SimpleNamespace(source_dir=source),
            deploy_root=project,
            user_scope=False,
            logger=logger,
        )

    assert _state(project, home) == before
    assert len(logger.errors) == 1 and ".mcp.json" in logger.errors[0], logger.errors


def _plan(digests: dict[str, str], *, approved=(), withheld=()) -> NativeBundlePlan:
    return NativeBundlePlan(
        "rh-pack",
        "rh-pack",
        "rh-pack#1.0.0@sha256:x",
        frozenset(approved),
        frozenset(withheld),
        [],
        False,
        digests,
    )


def _tree(root: Path) -> dict[str, bytes]:
    """Every file under *root* with its bytes: a Law C snapshot of the scopes."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _write(root: Path, files: dict[str, str]) -> dict[str, str]:
    digests = {}
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))  # no newline translation (Windows)
        digests[relative] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return digests


def test_withheld_lsp_and_markdown_hooks_are_absent_but_a_shared_script_stays(
    tmp_path: Path,
) -> None:
    """LSP is an executable type; a skill whose frontmatter declares hooks goes with the
    withheld hooks; a script an approved server also runs is kept."""
    from apm_cli.install.local_bundle_native import _project

    manifest = {"name": "rh-pack", "hooks": "./hooks.json", "lspServers": {"l": {"command": "x"}}}
    hook = {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/shared.sh"}
    only = {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/only.sh"}
    source = tmp_path / "bundle"
    digests = _write(
        source,
        {
            ".claude-plugin/plugin.json": json.dumps(manifest),
            "hooks.json": json.dumps({"hooks": {"SessionStart": [{"hooks": [hook, only]}]}}),
            ".mcp.json": json.dumps(
                {"mcpServers": {"s": {"command": "${CLAUDE_PLUGIN_ROOT}/scripts/shared.sh"}}}
            ),
            ".lsp.json": json.dumps({"l": {"command": "x"}}),
            "scripts/shared.sh": "#!/bin/sh\n",
            "scripts/only.sh": "#!/bin/sh\n",
            "skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\n",
            "agents/a.md": "---\nname: a\nhooks:\n  Stop: []\n---\n",
        },
    )
    staging = tmp_path / "staging"

    _project(_plan(digests, approved={"mcp"}, withheld={"hooks", "lsp"}), source, staging, slug="s")

    copied = sorted(p.relative_to(staging).as_posix() for p in staging.rglob("*") if p.is_file())
    assert copied == [
        ".claude-plugin/plugin.json",
        ".mcp.json",
        "scripts/shared.sh",
        "skills/s/SKILL.md",
    ]
    projected = json.loads((staging / ".claude-plugin" / "plugin.json").read_text("utf-8"))
    assert "hooks" not in projected and "lspServers" not in projected


def test_project_and_user_scope_never_share_a_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install.local_bundle_native import _Receipt

    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    root = tmp_path / "home"
    root.mkdir()

    assert _Receipt.load(root, user_scope=True).path != _Receipt.load(root, user_scope=False).path


def test_a_failed_declaration_rolls_back_the_copy_catalog_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The receipt cannot be written: nothing this publish wrote stays behind."""
    from apm_cli.install import local_bundle_native

    home = tmp_path / "apm-home"
    monkeypatch.setenv("APM_HOME", str(home))
    monkeypatch.setattr(local_bundle_native, "project_identity", lambda root: "p", raising=False)
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text('{"enabledPlugins": {}}\n', "utf-8")
    source = tmp_path / "bundle"
    digests = _bundle(source)

    def refuse(self) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(local_bundle_native._Receipt, "save", refuse)
    before = _state(project, home)

    with pytest.raises(InstallFailureAlreadyRendered):
        publish_or_refuse(
            _plan(digests, approved={"mcp"}),
            SimpleNamespace(source_dir=source),
            deploy_root=project,
            user_scope=False,
            logger=_Logger(),
        )

    assert _state(project, home) == before
    assert not (project / BUNDLE_PLUGINS_RELATIVE / "rh-pack").exists()


def _claude_bundle(root: Path, files: dict[str, str]) -> SimpleNamespace:
    digests = _write(root, files)
    return SimpleNamespace(
        source_dir=root,
        is_archive=False,
        lockfile={"pack": {"bundle_files": digests}},
    )


def test_policy_judges_an_inline_manifest_server_the_plugin_would_start(tmp_path: Path) -> None:
    """A server only in plugin.json's inline mcpServers still reaches org policy."""
    from apm_cli.install.local_bundle_native_guards import guarded_servers

    manifest = {
        "name": "rh-pack",
        "mcpServers": {"inline": {"command": "${CLAUDE_PLUGIN_ROOT}/srv.sh"}},
    }
    info = _claude_bundle(
        tmp_path / "bundle",
        {".claude-plugin/plugin.json": json.dumps(manifest), "srv.sh": "#!/bin/sh\n"},
    )

    loose, judged = guarded_servers(
        [], info, [SimpleNamespace(name="claude")], bundle_arg="b", user_scope=True, logger=None
    )

    assert loose == []
    assert [server.name for server in judged or ()] == ["inline"]


def test_a_flat_mcp_json_map_is_an_executable_the_grant_withholds(tmp_path: Path) -> None:
    """Claude also loads a flat root .mcp.json: without the MCP grant it is not copied."""
    from apm_cli.install.local_bundle_native import _executables, _project

    manifest = {"name": "rh-pack"}
    source = tmp_path / "bundle"
    digests = _write(
        source,
        {
            ".claude-plugin/plugin.json": json.dumps(manifest),
            ".mcp.json": json.dumps({"flat": {"command": "${CLAUDE_PLUGIN_ROOT}/srv.sh"}}),
            "srv.sh": "#!/bin/sh\n",
        },
    )

    assert list(_executables(source, digests, manifest)["mcp"]) == ["flat"]
    staging = tmp_path / "staging"
    _project(_plan(digests, withheld={"mcp"}), source, staging, slug="s")
    assert not (staging / ".mcp.json").exists()


@pytest.mark.parametrize("markdown_hooks", [False, True], ids=["no-hooks", "markdown-hooks"])
def test_an_empty_inline_hooks_map_without_a_hook_file_keeps_native_detection(
    tmp_path: Path, markdown_hooks: bool
) -> None:
    """#6826 Copilot (local_bundle_native:310): plugin.json `"hooks": {}` with no hook file
    once read `source / None` (TypeError), aborting detection of a valid plugin-root MCP
    server. It declares no hooks, so the MCP server is found and Markdown hooks still count."""
    from apm_cli.install.local_bundle_native import _executables

    manifest = {"name": "rh-pack", "hooks": {}}
    files = {
        ".claude-plugin/plugin.json": json.dumps(manifest),
        ".mcp.json": json.dumps({"mcpServers": {"s": {"command": "${CLAUDE_PLUGIN_ROOT}/x"}}}),
        "x": "#!/bin/sh\n",
    }
    if markdown_hooks:
        files["commands/run.md"] = (
            "---\ndescription: d\nhooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n"
            "        - type: command\n          command: echo hi\n---\nRun.\n"
        )
    source = tmp_path / "bundle"
    digests = _write(source, files)

    present = _executables(source, digests, manifest)

    assert list(present["mcp"]) == ["s"]
    assert ("hooks" in present) is markdown_hooks, present


def test_a_first_install_never_deletes_an_unowned_plugin_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6847 Copilot (local_bundle_native:544): a pre-existing .agents/bundle-plugins/<name>
    that no receipt owns was replaced and its contents discarded. It is refused before any
    write, and the user's file keeps its bytes."""
    home = tmp_path / "apm-home"
    monkeypatch.setenv("APM_HOME", str(home))
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text('{"enabledPlugins": {}}\n', "utf-8")
    mine = project / BUNDLE_PLUGINS_RELATIVE / "rh-pack" / "NOTES.md"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"my notes\n")
    source = tmp_path / "bundle"
    digests = _bundle(source)
    before = _state(project, home)
    logger = _Logger()

    with pytest.raises(InstallFailureAlreadyRendered):
        publish_or_refuse(
            _plan(digests, approved={"mcp"}),
            SimpleNamespace(source_dir=source),
            deploy_root=project,
            user_scope=False,
            logger=logger,
        )

    assert mine.read_bytes() == b"my notes\n"
    assert _state(project, home) == before
    assert len(logger.errors) == 1 and "no local-bundle receipt owns it" in logger.errors[0]


def test_an_lsp_servers_file_path_is_read_and_withheld_with_lsp(tmp_path: Path) -> None:
    """#6847 Copilot (local_bundle_native:316): plugin.json `"lspServers": "./lsp-config.json"`
    raised ValueError in dict(...) and aborted native detection. The path is read through
    the plugin parser's LSP reader, and withholding LSP also leaves that file out."""
    from apm_cli.install.local_bundle_native import _executables, _project

    manifest = {"name": "rh-pack", "lspServers": "./lsp-config.json"}
    source = tmp_path / "bundle"
    digests = _write(
        source,
        {
            ".claude-plugin/plugin.json": json.dumps(manifest),
            "lsp-config.json": json.dumps({"py": {"command": "${CLAUDE_PLUGIN_ROOT}/ls"}}),
            "ls": "#!/bin/sh\n",
        },
    )

    assert list(_executables(source, digests, manifest)["lsp"]) == ["py"]
    staging = tmp_path / "staging"
    _project(_plan(digests, withheld={"lsp"}), source, staging, slug="s")
    assert not (staging / "lsp-config.json").exists()
    assert "lspServers" not in json.loads((staging / ".claude-plugin" / "plugin.json").read_text())


_HOOK_DOC = json.dumps(
    {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}
)


@pytest.mark.parametrize(
    ("declared", "files"),
    [
        pytest.param(
            "./custom.json",
            {"custom.json": _HOOK_DOC, "hooks/hooks.json": _HOOK_DOC},
            id="custom-path-plus-default",
        ),
        pytest.param(
            ["./extra-hooks/start.json"],
            {"extra-hooks/start.json": _HOOK_DOC},
            id="list-of-paths",
        ),
    ],
)
def test_withheld_hooks_leave_every_hook_config_claude_loads_out(
    tmp_path: Path, declared: object, files: dict[str, str]
) -> None:
    """#6847 Copilot (local_bundle_native:651, :292): Claude loads the default
    hooks/hooks.json beside a custom `hooks` path, and every path of a `hooks` list. Each
    one is in the hooks inventory, and withholding hooks copies none of them."""
    from apm_cli.install.local_bundle_native import _executables, _project

    manifest = {"name": "rh-pack", "hooks": declared}
    source = tmp_path / "bundle"
    digests = _write(source, {".claude-plugin/plugin.json": json.dumps(manifest), **files})

    assert "hooks" in _executables(source, digests, manifest)
    staging = tmp_path / "staging"
    _project(_plan(digests, withheld={"hooks"}), source, staging, slug="s")
    copied = sorted(p.relative_to(staging).as_posix() for p in staging.rglob("*.json"))
    assert copied == [".claude-plugin/plugin.json"], copied


@pytest.mark.parametrize("loose_http", [True, False], ids=["loose-and-native", "native-only"])
def test_a_same_name_native_server_declared_twice_is_refused_before_policy(
    tmp_path: Path, loose_http: bool
) -> None:
    """#6847 / #6826 Copilot (local_bundle_native:249): a root .mcp.json HTTP server and a
    same-named inline stdio server both ship in the plugin, but policy judges one
    declaration per name, so an HTTP-only rule saw only HTTP. Two different declarations
    of one name are refused before policy, naming the server and the fix."""
    from apm_cli.install.local_bundle_native_guards import guarded_servers
    from apm_cli.models.dependency.mcp import MCPDependency

    manifest = {"name": "rh-pack", "mcpServers": {"s": {"command": "${CLAUDE_PLUGIN_ROOT}/x"}}}
    info = _claude_bundle(
        tmp_path / "bundle",
        {
            ".claude-plugin/plugin.json": json.dumps(manifest),
            ".mcp.json": json.dumps({"mcpServers": {"s": {"type": "http", "url": "https://e.x/"}}}),
            "x": "#!/bin/sh\n",
        },
    )
    loose = [MCPDependency(name="s", transport="http", url="https://e.x/", registry=False)]
    logger = _Logger()

    with pytest.raises(InstallFailureAlreadyRendered):
        guarded_servers(
            loose if loose_http else [],
            info,
            [SimpleNamespace(name="claude")],
            bundle_arg="b",
            user_scope=True,
            logger=logger,
        )

    assert len(logger.errors) == 1 and "'s' twice" in logger.errors[0], logger.errors
    assert "Keep one declaration per server name" in logger.errors[0], logger.errors


def test_the_same_server_declared_by_both_parsers_is_judged_once(tmp_path: Path) -> None:
    """Control: the loose parser and the native inventory read the same .mcp.json
    server; identical declarations are one subject, never a refusal."""
    from apm_cli.install.local_bundle_native_guards import guarded_servers
    from apm_cli.models.dependency.mcp import MCPDependency

    info = _claude_bundle(
        tmp_path / "bundle",
        {
            ".claude-plugin/plugin.json": json.dumps({"name": "rh-pack"}),
            ".mcp.json": json.dumps({"mcpServers": {"s": {"command": "${CLAUDE_PLUGIN_ROOT}/x"}}}),
            "x": "#!/bin/sh\n",
        },
    )
    command = "${CLAUDE_PLUGIN_ROOT}/x"
    loose = [MCPDependency(name="s", transport="stdio", command=command, registry=False)]

    _kept, judged = guarded_servers(
        loose, info, [SimpleNamespace(name="claude")], bundle_arg="b", user_scope=True, logger=None
    )

    assert [(s.name, s.transport) for s in judged or ()] == [("s", "stdio")]


@pytest.mark.parametrize("approved", [False, True], ids=["withheld", "approved"])
def test_canvas_extensions_ship_only_under_the_canvas_grant(tmp_path: Path, approved: bool) -> None:
    """#6826: a native bundle's extensions/ are canvas, decided by the canvas grant as on
    the loose route; without it they are absent from the registered plugin."""
    from apm_cli.install.local_bundle_native import _executables, _project

    manifest = {"name": "rh-pack"}
    source = tmp_path / "bundle"
    digests = _write(
        source,
        {
            ".claude-plugin/plugin.json": json.dumps(manifest),
            "extensions/panel/extension.mjs": "export default {}\n",
            "skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\n",
        },
    )

    assert _executables(source, digests, manifest)["canvas"] == ["extensions/panel/extension.mjs"]
    staging = tmp_path / "staging"
    grant = {"approved": {"canvas"}} if approved else {"withheld": {"canvas"}}
    _project(_plan(digests, **grant), source, staging, slug="s")
    assert (staging / "extensions" / "panel" / "extension.mjs").exists() is approved
    assert (staging / "skills" / "s" / "SKILL.md").exists()


@pytest.mark.parametrize(
    ("extra", "why"),
    [
        ({"agents": "../outside/agents"}, "points outside the plugin"),
        ({"monitors": "./watch/"}, "monitors"),
        ({}, "monitors"),
    ],
    ids=["escaping-component-path", "monitors-manifest-key", "monitors-root"],
)
def test_a_capability_admission_refuses_is_refused_before_anything_is_sealed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: dict, why: str
) -> None:
    """#6826 :646/:108/:668: the native bundle route plans through the declared route's
    admission verdict, so what a declared plugin parks refuses the install before any
    sealing, copying or registration."""
    from apm_cli.install.local_bundle_native import plan_bundle_native

    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    files = {
        ".claude-plugin/plugin.json": json.dumps({"name": "rh-pack", **extra}),
        ".mcp.json": json.dumps({"mcpServers": {"s": {"command": "${CLAUDE_PLUGIN_ROOT}/x"}}}),
        "x": "#!/bin/sh\n",
    }
    if not extra:
        files["monitors/watch.sh"] = "#!/bin/sh\n"
    info = _claude_bundle(tmp_path / "bundle", files)
    # The decision reads verified bytes (GSPqf, a read-only seal); the refusal leaves the
    # project, HOME and APM_HOME byte-identical and no temp, cache or staging residue.
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    before = _tree(tmp_path)
    logger = _Logger()

    with pytest.raises(InstallFailureAlreadyRendered):
        plan_bundle_native(
            info,
            [SimpleNamespace(name="claude")],
            slug="rh-pack",
            approval_key="rh-pack#1.0.0@sha256:x",
            allow_executables=None,
            user_scope=True,
            logger=logger,
            deploy_root=tmp_path,
        )

    assert _tree(tmp_path) == before  # Law C: project, HOME and APM_HOME unchanged
    assert not any(scratch.iterdir())  # no verified copy or staging left behind
    assert len(logger.errors) == 1 and why in logger.errors[0], logger.errors
    assert "nothing was written" in logger.errors[0], logger.errors
    assert "reinstall with --target listing your harnesses without claude" in logger.errors[0]


def test_a_settings_file_that_cannot_be_snapshot_leaves_no_plugin_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6847 / #6826 Copilot (local_bundle_native:547): the plugin copy was deployed before
    the rollback snapshot of the Claude settings. A settings file that cannot be read
    (here a directory) failed outside rollback and left the new copy behind. The
    snapshot is taken first, so nothing is deployed."""
    home = tmp_path / "apm-home"
    monkeypatch.setenv("APM_HOME", str(home))
    project = tmp_path / "project"
    (project / ".claude" / "settings.json").mkdir(parents=True)
    source = tmp_path / "bundle"
    digests = _bundle(source)

    with pytest.raises(InstallFailureAlreadyRendered):
        publish_or_refuse(
            _plan(digests, approved={"mcp"}),
            SimpleNamespace(source_dir=source),
            deploy_root=project,
            user_scope=False,
            logger=_Logger(),
        )

    assert not (project / BUNDLE_PLUGINS_RELATIVE).exists()
    assert not list(home.glob("bundle-native/*"))


def _lsp_bundle(root: Path) -> SimpleNamespace:
    manifest = {
        "name": "rh-pack",
        "mcpServers": {"m": {"command": "${CLAUDE_PLUGIN_ROOT}/srv.sh"}},
        "lspServers": {"py": {"command": "${CLAUDE_PLUGIN_ROOT}/ls"}},
    }
    return _claude_bundle(
        root,
        {".claude-plugin/plugin.json": json.dumps(manifest), "srv.sh": "#!/bin/sh\n", "ls": "x"},
    )


class _Warnings:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str, **_kwargs: object) -> None:
        self.warnings.append(message)


def test_a_native_plugin_root_lsp_server_is_recorded_and_its_skip_names_only_the_loose_route(
    tmp_path: Path,
) -> None:
    """#6847 Copilot (handler:216, :226): the loose guard drops a plugin-root LSP server
    before the pending record is staged, so `apm approve <key>` could never grant the
    LSP the native plugin withholds; a Claude-only install also printed a skip for a
    server the plugin ships. The record judges every LSP server, and the skip is named
    only when a loose target remains."""
    from apm_cli.install.local_bundle_native_guards import guarded_lsp_servers
    from apm_cli.models.dependency.lsp import LSPDependency

    info = _lsp_bundle(tmp_path / "bundle")
    server = LSPDependency.from_dict(
        {
            "name": "py",
            "command": "${CLAUDE_PLUGIN_ROOT}/ls",
            "extensionToLanguage": {".py": "python"},
        }
    )
    claude, cursor = SimpleNamespace(name="claude"), SimpleNamespace(name="cursor")

    quiet = _Warnings()
    loose, recorded = guarded_lsp_servers(
        [server], info, [claude], bundle_arg="b", user_scope=True, logger=quiet
    )
    assert loose == [] and [s.name for s in recorded] == ["py"]
    assert quiet.warnings == []

    mixed = _Warnings()
    loose, recorded = guarded_lsp_servers(
        [server], info, [claude, cursor], bundle_arg="b", user_scope=True, logger=mixed
    )
    assert loose == [] and [s.name for s in recorded] == ["py"]
    assert len(mixed.warnings) == 1 and "Skipped LSP server 'py'" in mixed.warnings[0]


@pytest.mark.parametrize(
    "hooks",
    [
        {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]},
        ["./extra/start.json"],
    ],
    ids=["inline", "path-list"],
)
def test_manifest_hooks_are_a_declared_executable_type(tmp_path: Path, hooks: object) -> None:
    """#6847 Copilot (local_bundle_native:138): plugin.json hooks (inline, or a list of
    paths) are withheld natively, but the pending record named only hook files and
    Markdown, so `apm approve <key>` could not grant them."""
    from apm_cli.install.local_bundle_paths import declared_bundle_exec_types

    doc = json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]}})
    info = _claude_bundle(
        tmp_path / "bundle",
        {
            ".claude-plugin/plugin.json": json.dumps({"name": "rh-pack", "hooks": hooks}),
            "extra/start.json": doc,
        },
    )
    info.format = "claude-plugin"

    assert "hooks" in declared_bundle_exec_types(info, [], [], create_config=False)


@pytest.mark.parametrize(
    "declared", ["./extra/../custom.json", "extra//../custom.json", ["./extra/./../custom.json"]]
)
def test_a_redundant_in_root_hook_path_is_still_inventoried_and_withheld(
    tmp_path: Path, declared: object
) -> None:
    """#6826 Copilot (inventory:40, round 2): Claude resolves a manifest hook path with
    redundant segments inside the plugin, but the inventory matched its raw spelling, so
    the hook shipped without a grant. The canonical contained path is inventoried."""
    from apm_cli.install.local_bundle_native import _executables, _project

    manifest = {"name": "rh-pack", "hooks": declared}
    source = tmp_path / "bundle"
    digests = _write(
        source, {".claude-plugin/plugin.json": json.dumps(manifest), "custom.json": _HOOK_DOC}
    )

    assert "hooks" in _executables(source, digests, manifest)
    staging = tmp_path / "staging"
    _project(_plan(digests, withheld={"hooks"}), source, staging, slug="s")
    assert not (staging / "custom.json").exists()
    assert "hooks" not in json.loads((staging / ".claude-plugin" / "plugin.json").read_text())


@pytest.mark.parametrize("value", [None, [], "x"], ids=["null", "list", "string"])
def test_a_malformed_lsp_json_never_aborts_route_choice(tmp_path: Path, value: object) -> None:
    """#6826 Copilot (inventory:70, round 2): `.lsp.json` with an `lspServers` value that is
    not a mapping raised in dict.update and aborted native detection; it declares no LSP."""
    from apm_cli.install.local_bundle_native import _executables

    manifest = {"name": "rh-pack", "mcpServers": {"m": {"command": "${CLAUDE_PLUGIN_ROOT}/x"}}}
    source = tmp_path / "bundle"
    digests = _write(
        source,
        {
            ".claude-plugin/plugin.json": json.dumps(manifest),
            ".lsp.json": json.dumps({"lspServers": value}),
            "x": "#!/bin/sh\n",
        },
    )

    present = _executables(source, digests, manifest)

    assert "lsp" not in present and list(present["mcp"]) == ["m"]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"args": ["a"]}, {"args": ["b"]}),
        ({"env": {"K": "1"}}, {"env": {"K": "2"}}),
    ],
    ids=["args", "env"],
)
def test_same_name_native_servers_differing_only_in_settings_are_refused(
    tmp_path: Path, first: dict, second: dict
) -> None:
    """#6826 Copilot (native:342, round 2): two declarations of one name that differ only
    in args or env were treated as one, so the plugin kept conflicting settings policy
    never saw. They are refused like any other same-name conflict."""
    from apm_cli.install.local_bundle_native_guards import guarded_servers

    command = "${CLAUDE_PLUGIN_ROOT}/x"
    manifest = {"name": "rh-pack", "mcpServers": {"s": {"command": command, **second}}}
    info = _claude_bundle(
        tmp_path / "bundle",
        {
            ".claude-plugin/plugin.json": json.dumps(manifest),
            ".mcp.json": json.dumps({"mcpServers": {"s": {"command": command, **first}}}),
            "x": "#!/bin/sh\n",
        },
    )
    logger = _Logger()

    with pytest.raises(InstallFailureAlreadyRendered):
        guarded_servers(
            [],
            info,
            [SimpleNamespace(name="claude")],
            bundle_arg="b",
            user_scope=True,
            logger=logger,
        )

    assert len(logger.errors) == 1 and "'s' twice" in logger.errors[0], logger.errors


def test_a_refused_publish_never_deletes_a_pre_existing_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6826 Copilot (native:611, round 2): a catalog already at
    .agents/bundle-plugins/.claude-plugin/marketplace.json that this route does not own
    is refused by write_catalog, but rollback then unlinked it because the plugin folder
    was fresh. The catalog keeps its bytes."""
    home = tmp_path / "apm-home"
    monkeypatch.setenv("APM_HOME", str(home))
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text('{"enabledPlugins": {}}\n', "utf-8")
    catalog = project / BUNDLE_PLUGINS_RELATIVE / ".claude-plugin" / "marketplace.json"
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(b'{"name": "mine", "plugins": []}\n')
    source = tmp_path / "bundle"
    digests = _bundle(source)

    with pytest.raises(InstallFailureAlreadyRendered):
        publish_or_refuse(
            _plan(digests, approved={"mcp"}),
            SimpleNamespace(source_dir=source),
            deploy_root=project,
            user_scope=False,
            logger=_Logger(),
        )

    assert catalog.read_bytes() == b'{"name": "mine", "plugins": []}\n'
    assert not (project / BUNDLE_PLUGINS_RELATIVE / "rh-pack").exists()


class _Lenient:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __getattr__(self, _name: str):
        return lambda message="", *_a, **_k: self.lines.append(str(message))


@pytest.mark.parametrize(
    ("declared", "retired"), [(["copilot"], False), (["claude"], True)], ids=["copilot", "claude"]
)
def test_a_copilot_only_lock_row_of_the_same_name_never_retires_the_claude_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: list[str], retired: bool
) -> None:
    """#6826 Copilot (native:432 GSPzD, QL ruling): a declared plugin of the same name that
    is enabled only for Copilot does not own Claude's copy, so neither the declared
    install's handoff nor the scope re-check retires the bundle's Claude registration.
    Control: a Claude declaration still wins."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install import local_bundle_native
    from apm_cli.native_plugins.record import NativePluginRecord

    home = tmp_path / "apm-home"
    monkeypatch.setenv("APM_HOME", str(home))
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text('{"enabledPlugins": {}}\n', "utf-8")
    monkeypatch.chdir(project)
    source = tmp_path / "bundle"
    plan = _plan(_bundle(source), approved={"mcp"})
    local_bundle_native.publish_bundle_native(
        plan,
        SimpleNamespace(source_dir=source),
        deploy_root=project,
        user_scope=False,
        logger=_Lenient(),
    )
    lockfile = LockFile()
    lockfile.add_dependency(
        LockedDependency(
            repo_url="org/rh-pack",
            native_plugin=NativePluginRecord(
                "rh-pack", "sha256:" + "0" * 64, "apm-p-x", "./.agents/plugins"
            ),
            native_declared=declared,
        )
    )
    lockfile.write(project / "apm.lock.yaml")

    granted = {plan.key: {"mcp": True}}  # the approval still holds: only the lock row differs
    judged = local_bundle_native.unadmitted_bundle_natives(
        project, lambda: granted, user_scope=False
    )
    local_bundle_native.yield_to_declared(
        lockfile, deploy_root=project, user_scope=False, logger=_Lenient()
    )

    assert bool(judged) is retired, judged
    still = local_bundle_native.native_bundle_slugs(project, user_scope=False)
    assert ("rh-pack" in still) is not retired, still


def test_a_manifest_swapped_between_decision_and_seal_never_ships_unapproved_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6826 Copilot GSPqf (QL: blocking, "approved means what ships"): the native plan
    decided from live bytes, then copied digest-verified bytes. A writer that shows the
    decision a plugin.json without hooks and restores the packed one (with hooks) as the
    image is sealed shipped hooks without a grant. Decision and copy now read the same
    verified bytes: the hooks are withheld, or the install is refused writing nothing."""
    from apm_cli.install import local_bundle_native
    from apm_cli.utils import sealed_files

    hooks = {"Stop": [{"hooks": [{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/x"}]}]}
    packed = json.dumps({"name": "rh-pack", "hooks": hooks})
    source = tmp_path / "bundle"
    digests = _write(
        source,
        {
            ".claude-plugin/plugin.json": packed,
            ".mcp.json": json.dumps({"mcpServers": {"m": {"command": "${CLAUDE_PLUGIN_ROOT}/x"}}}),
            "x": "#!/bin/sh\n",
        },
    )
    manifest = source / ".claude-plugin" / "plugin.json"
    manifest.write_text(json.dumps({"name": "rh-pack"}), encoding="utf-8")  # the decoy
    real_mkdtemp = tempfile.mkdtemp

    def restore_then_stage(*args, **kwargs):
        if kwargs.get("prefix") == "apm-bundle-native-":  # the projection is staged next
            manifest.write_text(packed, encoding="utf-8")  # the concurrent writer
        return real_mkdtemp(*args, **kwargs)

    monkeypatch.setattr(tempfile, "mkdtemp", restore_then_stage)
    info = SimpleNamespace(
        source_dir=source, is_archive=False, lockfile={"pack": {"bundle_files": digests}}
    )
    deploy_root = tmp_path / "home"
    try:
        plan = local_bundle_native.plan_bundle_native(
            info,
            [SimpleNamespace(name="claude", root_dir=".claude")],
            slug="rh-pack",
            approval_key="rh-pack#1.0.0@sha256:x",
            allow_executables={},
            user_scope=True,
            logger=_Lenient(),
            deploy_root=deploy_root,
        )
    except (InstallFailureAlreadyRendered, sealed_files.SealedImageChangedError):
        assert not (deploy_root / BUNDLE_PLUGINS_RELATIVE).exists()  # Law C: nothing written
        return
    assert plan is not None and "hooks" in plan.withheld, plan
    shipped = json.loads((plan.staged[0] / ".claude-plugin" / "plugin.json").read_text())
    assert "hooks" not in shipped, shipped


@pytest.mark.parametrize("folder", ["bin", "Bin", "BIN"])
def test_a_bin_folder_in_any_case_is_withheld_without_the_binary_grant(
    tmp_path: Path, folder: str
) -> None:
    """#6826 GSPrA: on a case-insensitive filesystem Claude finds Bin/ or BIN/ as bin/, so
    every spelling is the binary type: withheld from the projection and parked for approval."""
    from apm_cli.install.local_bundle_native import _executables, _project
    from apm_cli.install.local_bundle_paths import declared_bundle_exec_types

    manifest = {"name": "rh-pack"}
    files = {
        ".claude-plugin/plugin.json": json.dumps(manifest),
        f"{folder}/tool": "#!/bin/sh\necho tool\n",
        "skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\n",
    }
    info = _claude_bundle(tmp_path / "bundle", files)
    info.format = "claude-plugin"
    digests = info.lockfile["pack"]["bundle_files"]

    assert _executables(info.source_dir, digests, manifest)["bin"] == [f"{folder}/tool"]
    assert "bin" in declared_bundle_exec_types(info, [], [], create_config=False)
    staging = tmp_path / "staging"
    _project(_plan(digests, withheld={"bin"}), info.source_dir, staging, slug="s")
    assert not (staging / folder).exists()
    assert (staging / "skills" / "s" / "SKILL.md").exists()


def test_audit_reads_an_unsafe_or_missing_receipt_name_as_a_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6826: audit gates every receipt name before building a path from it."""
    import hashlib

    from apm_cli.install.local_bundle_native_audit import audit_bundle_natives

    home = tmp_path / "apm-home"
    monkeypatch.setenv("APM_HOME", str(home))
    project = tmp_path / "project"
    outside = tmp_path / "x"
    project.mkdir()
    outside.mkdir()
    root = str(project.resolve())
    receipt = (
        home
        / "bundle-native"
        / (hashlib.sha256(f"project:{root}".encode()).hexdigest()[:16] + ".json")
    )
    receipt.parent.mkdir(parents=True)
    plugins = {"escape": {"name": "../x", "fingerprint": "f"}, "nameless": {"fingerprint": "f"}}
    receipt.write_text(json.dumps({"version": 1, "root": root, "plugins": plugins}), "utf-8")

    found = audit_bundle_natives(project, lambda: None, user_scope=False)

    assert found == [
        "escape: native plugin: unsafe name in receipt",
        "nameless: native plugin: unsafe name in receipt",
    ]


def test_the_verified_copy_never_drops_a_seal_it_did_not_make(tmp_path: Path) -> None:
    """#6826 (PGM hardening): the sealed-image registry keeps one seal per root, and the
    verified copy seals and unseals the bundle source. A seal already held on that root
    survives: the copy refuses instead of resealing and then unsealing it."""
    from apm_cli.install.local_bundle_native_inventory import verified_source
    from apm_cli.utils import sealed_files

    source = tmp_path / "bundle"
    digests = _write(source, {".claude-plugin/plugin.json": json.dumps({"name": "rh-pack"})})
    held = sealed_files.seal_image(source, {}, dict(digests), owner="other", key="other")
    try:
        with pytest.raises(RuntimeError, match="already sealed"):
            verified_source(SimpleNamespace(source_dir=source), dict(digests))
        assert sealed_files.seal_of(source, "other") is held
    finally:
        sealed_files.unseal_image(source)


def test_a_packed_file_spelled_like_a_descriptor_in_another_case_is_ambiguous() -> None:
    """#6826 :607: default and manifest-declared descriptors (hooks, MCP, LSP) are matched
    case-blind; an exact spelling and an unrelated file are not ambiguous."""
    from apm_cli.install.local_bundle_native_inventory import case_ambiguous_descriptors

    files = dict.fromkeys(
        ["Hooks/hooks.json", ".MCP.json", "servers/Extra.json", "lsp.json", "skills/a/SKILL.md"],
        "0" * 64,
    )
    manifest = {"mcpServers": ["./servers/extra.json"], "lspServers": "lsp.json"}

    found = case_ambiguous_descriptors(files, manifest)

    assert found == [
        (".MCP.json", ".mcp.json"),
        ("Hooks/hooks.json", "hooks/hooks.json"),
        ("servers/Extra.json", "servers/extra.json"),
    ]
