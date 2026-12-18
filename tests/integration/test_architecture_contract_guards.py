"""Integration guardrails for neutral IR and explicit schema contracts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.architecture_linter.runner import registered_rules, run_selected_rules

_RULES_BY_ID = {rule.id: rule for rule in registered_rules()}


def test_legacy_hook_shapes_boundary_rejects_cleanup_bypass() -> None:
    """A second legacy-shape policy cannot silently bypass the native owner."""
    root = Path(__file__).parents[2]
    path = "src/apm_cli/integration/hook_integrator.py"
    source = (root / path).read_text(encoding="utf-8")
    old = "_legacy_hook_entries(entries, config.target_key, event_name)"
    assert old in source
    rule_id = "mutation_writes.neutral_hook_contract"
    result = run_selected_rules(
        root, (rule_id,), source_overrides={path: source.replace(old, "[]", 1)}
    )
    assert any(
        finding.rule_id == rule_id and "_legacy_hook_entries" in finding.message
        for finding in result.violations
    )


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "src/apm_cli/integration/hook_integrator.py",
            "entries = _to_cursor_hook_entries(",
            "entries = _local_cursor_renderer(",
        ),
        (
            "src/apm_cli/integration/hook_cursor_preflight.py",
            "validate_cursor_config(candidate)",
            "pass",
        ),
        (
            "src/apm_cli/install/services.py",
            '"preflight_hooks_for_targets"',
            '"unvalidated_hooks_for_targets"',
        ),
        (
            "src/apm_cli/integration/hook_integrator.py",
            "_log = logging.getLogger(__name__)",
            "_log = logging.getLogger(__name__)\nCURSOR_NATIVE_EVENTS = frozenset()",
        ),
    ],
)
def test_cursor_native_edge_boundary_rejects_bypass_and_second_owner(
    path: str, old: str, new: str
) -> None:
    root = Path(__file__).parents[2]
    source = (root / path).read_text(encoding="utf-8")
    assert old in source
    rule = _RULES_BY_ID["mutation_writes.neutral_hook_contract"]
    result = run_selected_rules(
        root, (rule.id,), source_overrides={path: source.replace(old, new, 1)}
    )
    assert any(finding.rule_id == rule.id for finding in result.violations)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("result = _thaw(handler.metadata)", "result = dict(handler.metadata)"),
        ("outer = _thaw(binding.metadata)", "outer = dict(binding.metadata)"),
        (
            'result.append(_thaw(binding.metadata["raw_entry"]))',
            'result.append(binding.metadata["raw_entry"])',
        ),
        (
            'flat.append(_thaw(binding.metadata["raw_entry"]))',
            'flat.append(binding.metadata["raw_entry"])',
        ),
    ],
)
def test_native_hook_renderers_reject_shallow_metadata_copies(old: str, new: str) -> None:
    """Restoring a shallow metadata copy at a render boundary must fail the guard (#3167)."""
    root = Path(__file__).parents[2]
    path = "src/apm_cli/integration/hook_native_formats.py"
    source = (root / path).read_text(encoding="utf-8")
    assert old in source
    rule = _RULES_BY_ID["mutation_writes.neutral_hook_contract"]
    result = run_selected_rules(
        root, (rule.id,), source_overrides={path: source.replace(old, new, 1)}
    )
    assert any(finding.rule_id == rule.id for finding in result.violations)


def test_neutral_hook_contract_passes_on_current_sources() -> None:
    """The unmodified tree satisfies the neutral hook contract rule."""
    root = Path(__file__).parents[2]
    rule = _RULES_BY_ID["mutation_writes.neutral_hook_contract"]
    result = run_selected_rules(root, (rule.id,))
    assert [finding for finding in result.violations if finding.rule_id == rule.id] == []


def _write_portable_hook_package(tmp_path: Path, *, nested_metadata: bool = False) -> object:
    """Create one package carrying the flat portable hook shape."""
    from apm_cli.models.apm_package import APMPackage, PackageInfo

    package_root = tmp_path / "apm_modules" / "owner" / "portable-hooks"
    hooks_dir = package_root / ".apm" / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "check.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "type": "command",
                            "command": "echo check",
                            "timeout": 10,
                            "matcher": "fs_write|str_replace",
                            **(_NESTED_HOOK_METADATA if nested_metadata else {}),
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    return PackageInfo(
        package=APMPackage(name="portable-hooks", version="1.0.0"),
        install_path=package_root,
    )


def test_neutral_hook_intent_translates_at_native_edges() -> None:
    """One portable timeout must render in each target's native unit."""
    from apm_cli.integration.hook_native_formats import (
        _to_antigravity_hook_entries,
        _to_codex_hook_entries,
        _to_gemini_hook_entries,
    )

    source = [{"command": "echo ok", "timeoutSec": 3}]

    gemini = _to_gemini_hook_entries(source)
    codex = _to_codex_hook_entries(source)
    antigravity = _to_antigravity_hook_entries(source, "PreInvocation")

    assert gemini[0]["hooks"][0]["timeout"] == 3000
    assert codex[0]["hooks"][0]["timeout"] == 3
    assert antigravity[0]["timeout"] == 3


def test_codex_native_edge_preserves_nested_entries() -> None:
    """Codex-native entries must not gain a second handler wrapper."""
    from apm_cli.integration.hook_native_formats import _to_codex_hook_entries

    source = [
        {
            "matcher": "Bash",
            "hooks": [
                {
                    "type": "command",
                    "command": "echo check",
                    "timeout": 10,
                }
            ],
        }
    ]

    assert _to_codex_hook_entries(source) == source


def test_codex_native_edge_types_untyped_flat_commands() -> None:
    """Codex handlers are type-tagged, so flat commands need ``type`` (#3249)."""
    from apm_cli.integration.hook_native_formats import (
        _legacy_hook_entries,
        _to_codex_hook_entries,
    )

    source = [{"command": "echo check", "matcher": "Bash"}]
    untyped = [{"matcher": "Bash", "hooks": [{"command": "echo check"}]}]

    assert _to_codex_hook_entries(source) == [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo check"}]}
    ]
    assert _legacy_hook_entries(source, "codex") == [*source, *untyped]


_NESTED_HOOK_METADATA = {
    "env": {"APM_TEST": "value", "PATHS": ["a", "b"]},
    "x-extension": {"tags": [{"name": "t"}], "enabled": True, "weight": 1.5, "note": None},
}


def _rendered_handler(target: str) -> tuple[object, dict]:
    """Render one portable handler carrying nested metadata for one native edge."""
    from apm_cli.integration.hook_native_formats import (
        _to_antigravity_hook_entries,
        _to_claude_hook_entries,
        _to_codex_hook_entries,
        _to_gemini_hook_entries,
    )

    source = [{"command": "echo ok", "timeoutSec": 3, **_NESTED_HOOK_METADATA}]
    if target == "antigravity-flat":
        rendered = _to_antigravity_hook_entries(source, "PreInvocation")
        return rendered, rendered[0]
    renderers = {
        "claude": _to_claude_hook_entries,
        "codex": _to_codex_hook_entries,
        "gemini": _to_gemini_hook_entries,
        "antigravity-nested": lambda entries: _to_antigravity_hook_entries(entries, "PreToolUse"),
    }
    rendered = renderers[target](source)
    return rendered, rendered[0]["hooks"][0]


@pytest.mark.parametrize(
    ("target", "timeout"),
    [
        ("claude", 3),
        ("codex", 3),
        ("gemini", 3000),
        ("antigravity-nested", 3),
        ("antigravity-flat", 3),
    ],
)
def test_native_edges_render_nested_hook_metadata_as_json(target: str, timeout: int) -> None:
    """Nested hook metadata must reach native JSON documents intact (#3167)."""
    rendered, handler = _rendered_handler(target)

    assert json.loads(json.dumps(rendered)) == rendered
    assert handler["command"] == "echo ok"
    assert handler["timeout"] == timeout
    assert handler["env"] == _NESTED_HOOK_METADATA["env"]
    assert handler["x-extension"] == _NESTED_HOOK_METADATA["x-extension"]


def test_native_edges_render_nested_binding_metadata_and_raw_entries_as_json() -> None:
    """Matcher-group metadata and raw entries must round-trip through JSON."""
    from apm_cli.integration.hook_native_formats import (
        _to_antigravity_hook_entries,
        _to_codex_hook_entries,
    )

    nested = [
        {
            "matcher": "Bash",
            "x-group": {"labels": ["a", {"b": 1}]},
            "hooks": [{"type": "command", "command": "echo check", "env": {"K": "v"}}],
        }
    ]
    raw = [["opaque", {"inner": {"value": 1}}]]

    for rendered, expected in (
        (_to_codex_hook_entries(nested), nested),
        (_to_codex_hook_entries(raw), raw),
        (_to_antigravity_hook_entries(raw, "PreInvocation"), raw),
    ):
        assert json.loads(json.dumps(rendered)) == expected


def test_rendered_hook_metadata_is_independent_of_the_frozen_ir() -> None:
    """Mutating native output must not reach the immutable hook IR."""
    from apm_cli.hook_contract import _entries_to_ir
    from apm_cli.integration.hook_native_formats import _handler_from_ir

    document = _entries_to_ir([{"command": "echo ok", **_NESTED_HOOK_METADATA}])
    handler = document.bindings[0].handlers[0]

    rendered = _handler_from_ir(handler, timeout_milliseconds=False)
    rendered["env"]["APM_TEST"] = "changed"
    rendered["env"]["PATHS"].append("c")

    assert handler.metadata["env"]["APM_TEST"] == "value"
    assert tuple(handler.metadata["env"]["PATHS"]) == ("a", "b")
    assert (
        _handler_from_ir(handler, timeout_milliseconds=False)["env"] == _NESTED_HOOK_METADATA["env"]
    )


def test_gemini_compatibility_conversion_preserves_nested_env() -> None:
    """The in-place Gemini key conversion must keep nested env as plain JSON."""
    from apm_cli.integration.hook_native_formats import _copilot_keys_to_gemini

    hook = {"bash": "echo ok", "timeoutSec": 2, "env": {"APM_TEST": "value"}}
    _copilot_keys_to_gemini(hook)

    assert hook["env"] == {"APM_TEST": "value"}
    assert hook["timeout"] == 2000
    assert json.loads(json.dumps(hook)) == hook


_PORTABLE_MATCHER = ("fs_write|str_replace", "fs_write|str_replace")


@pytest.mark.parametrize(
    ("target", "namespace", "event", "timeout", "matchers"),
    [
        ("claude", "hooks", "PreToolUse", 10, _PORTABLE_MATCHER),
        ("codex", "hooks", "PreToolUse", 10, _PORTABLE_MATCHER),
        ("gemini", "hooks", "BeforeTool", 10000, _PORTABLE_MATCHER),
        # Antigravity translates only documented tool names and rejects the rest (#5551).
        ("antigravity", "apm", "PreToolUse", 10, ("Write", "write_file")),
    ],
)
def test_integrator_writes_nested_hook_metadata_to_native_json(
    tmp_path: Path, target: str, namespace: str, event: str, timeout: int, matchers
) -> None:
    """Real native file writes must preserve nested metadata without executing hooks."""
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS

    source_matcher, native_matcher = matchers
    profile = KNOWN_TARGETS[target]
    (tmp_path / profile.root_dir).mkdir()
    package_info = _write_portable_hook_package(tmp_path, nested_metadata=True)
    source = package_info.install_path / ".apm" / "hooks" / "check.json"
    source.write_text(
        source.read_text(encoding="utf-8").replace(_PORTABLE_MATCHER[0], source_matcher),
        encoding="utf-8",
    )
    original = source.read_bytes()

    result = HookIntegrator().integrate_hooks_for_target(profile, package_info, tmp_path)

    assert result.files_integrated == 1
    payload = json.loads((tmp_path / profile.hooks_config_display).read_text(encoding="utf-8"))
    binding = payload[namespace][event][0]
    handler = binding["hooks"][0]
    assert binding["matcher"] == native_matcher
    assert handler["command"] == "echo check"
    assert handler["timeout"] == timeout
    assert handler["env"] == _NESTED_HOOK_METADATA["env"]
    assert handler["x-extension"] == _NESTED_HOOK_METADATA["x-extension"]
    assert source.read_bytes() == original


@pytest.mark.parametrize("typed", [True, False], ids=["explicit-type", "default-type"])
def test_claude_edge_nests_flat_portable_hook_entries(tmp_path: Path, typed: bool) -> None:
    """Claude output must wrap portable handlers in matcher/hooks entries."""
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS

    (tmp_path / ".claude").mkdir()
    package_info = _write_portable_hook_package(tmp_path)
    if not typed:
        hook_path = package_info.install_path / ".apm/hooks/check.json"
        hook = json.loads(hook_path.read_text(encoding="utf-8"))
        hook["hooks"]["PreToolUse"][0].pop("type")
        hook_path.write_text(json.dumps(hook), encoding="utf-8")

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["claude"],
        package_info,
        tmp_path,
    )

    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings["hooks"]["PreToolUse"] == [
        {
            "matcher": "fs_write|str_replace",
            "hooks": [
                {
                    "type": "command",
                    "command": "echo check",
                    "timeout": 10,
                }
            ],
        }
    ]


def test_codex_edge_nests_flat_portable_hook_entries(tmp_path: Path) -> None:
    """Codex output must wrap portable handlers in matcher/hooks entries."""
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS

    (tmp_path / ".codex").mkdir()
    package_info = _write_portable_hook_package(tmp_path)

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["codex"],
        package_info,
        tmp_path,
    )

    settings = json.loads((tmp_path / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert settings["hooks"]["PreToolUse"] == [
        {
            "matcher": "fs_write|str_replace",
            "hooks": [
                {
                    "type": "command",
                    "command": "echo check",
                    "timeout": 10,
                }
            ],
        }
    ]


def test_kiro_edge_emits_current_v1_hook_schema(tmp_path: Path) -> None:
    """Kiro output must use v1 trigger/matcher/action documents."""
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS

    (tmp_path / ".kiro").mkdir()
    package_info = _write_portable_hook_package(tmp_path)

    result = HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["kiro"],
        package_info,
        tmp_path,
    )

    assert len(result.target_paths) == 1
    payload = json.loads(result.target_paths[0].read_text(encoding="utf-8"))
    assert payload == {
        "version": "v1",
        "hooks": [
            {
                "name": "portable-hooks PreToolUse 1",
                "trigger": "PreToolUse",
                "matcher": "fs_write|str_replace",
                "action": {
                    "type": "command",
                    "command": "echo check",
                    "timeout": 10,
                },
            }
        ],
    }


def test_neutral_hook_ir_snapshots_metadata() -> None:
    """Frozen portable intent must not alias mutable native dictionaries."""
    from apm_cli.integration.hook_ir import HookHandler

    metadata = {"args": ["one"]}
    handler = HookHandler(command="echo ok", metadata=metadata)
    metadata["args"].append("two")

    assert handler.metadata["args"] == ("one",)
    with pytest.raises(TypeError):
        handler.metadata["new"] = "value"


def test_neutral_hook_source_owner_validates_and_locates_commands() -> None:
    """One neutral parser owns wrapped/naked shape and exact command pointers."""
    from apm_cli.hook_contract import HOOK_COMMAND_KEYS, parse_hook_source

    wrapped = parse_hook_source(
        {
            "hooks": {
                "Pre/Tool": [
                    {
                        "hooks": [
                            {"bash": "./run.sh"},
                            {"powershell": "./run.ps1"},
                        ]
                    }
                ]
            }
        }
    )
    naked = parse_hook_source({"Stop": [{"command": "echo stop"}]})

    assert HOOK_COMMAND_KEYS == (
        "command",
        "bash",
        "powershell",
        "windows",
        "linux",
        "osx",
    )
    assert tuple(command.json_pointer for command in wrapped.commands) == (
        "/hooks/Pre~1Tool/0/hooks/0/bash",
        "/hooks/Pre~1Tool/0/hooks/1/powershell",
    )
    assert naked.commands[0].json_pointer == "/Stop/0/command"


def test_plugin_root_hook_command_vocabulary_has_one_owner() -> None:
    """Hook rewriting must consume one canonical placeholder vocabulary."""
    root = Path(__file__).parents[2]
    owner = (root / "src/apm_cli/integration/hook_command_paths.py").read_text(encoding="utf-8")
    consumer = (root / "src/apm_cli/integration/hook_integrator.py").read_text(encoding="utf-8")
    rule = _RULES_BY_ID["mutation_writes.neutral_hook_contract"]

    for name in (
        "CLAUDE_PLUGIN_ROOT",
        "CURSOR_PLUGIN_ROOT",
        "KIRO_PLUGIN_ROOT",
        "PLUGIN_ROOT",
    ):
        assert owner.count(f'"{name}"') == 1
        assert f'"{name}"' not in consumer
    assert "drift projection" in rule.description


def test_neutral_hook_walker_preserves_tolerant_integrator_inspection() -> None:
    """Malformed legacy entries do not hide valid sibling transparency facts."""
    from apm_cli.hook_contract import walk_hook_commands

    commands = walk_hook_commands(
        {
            "hooks": {
                "PreToolUse": [
                    "invalid",
                    {"command": 7},
                    {"bash": "./valid.sh"},
                    {"hooks": "invalid"},
                    {"hooks": [None, {"powershell": "./also-valid.ps1"}]},
                ]
            }
        }
    )

    assert tuple((item.key, item.command) for item in commands) == (
        ("bash", "./valid.sh"),
        ("powershell", "./also-valid.ps1"),
    )


@pytest.mark.parametrize("schema_revision", ["0.1", "0.1.41", "0.1.48"])
def test_manifest_schema_negotiates_normative_v01_registry_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, schema_revision: str
) -> None:
    """Explicit v0.1 identity must select its normative registry parser."""
    from apm_cli.models.apm_package import APMPackage

    monkeypatch.setattr(
        "apm_cli.deps.registry.feature_gate.require_package_registry_enabled",
        lambda _feature, *, create_config=True, config_source=None: None,
    )
    manifest = tmp_path / "apm.yml"
    manifest.write_text(
        "\n".join(
            (
                f"$schema: https://microsoft.github.io/apm/specs/schemas/manifest-v{schema_revision}.schema.json",
                "name: demo",
                "version: 1.0.0",
                "registries:",
                "  default: internal",
                "  internal: https://registry.example.test/apm",
            )
        )
        + "\n",
        encoding="utf-8",
    )

    package = APMPackage.from_apm_yml(manifest)

    assert package.manifest_contract == "openapm-v0.1"
    assert package.registries == {"internal": "https://registry.example.test/apm"}
    assert package.default_registry == "internal"


def test_unknown_manifest_schema_identity_fails_closed(tmp_path: Path) -> None:
    """A future schema cannot be silently interpreted as the working draft."""
    from urllib.parse import urlparse

    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.manifest_contract import UnsupportedManifestContractError

    manifest = tmp_path / "apm.yml"
    manifest.write_text(
        "$schema: https://example.test/openapm-v9.json\nname: demo\nversion: 1.0.0\n",
        encoding="utf-8",
    )

    with pytest.raises(UnsupportedManifestContractError) as caught:
        APMPackage.from_apm_yml(manifest)
    urls = [urlparse(line.strip()) for line in str(caught.value).splitlines()[2:]]
    assert [(url.scheme, url.hostname, url.path) for url in urls] == [
        ("https", "microsoft.github.io", "/apm/specs/schemas/manifest-v0.1.schema.json"),
        ("https", "microsoft.github.io", "/apm/specs/schemas/manifest-v0.1.41.schema.json"),
        ("https", "microsoft.github.io", "/apm/specs/schemas/manifest-v0.1.48.schema.json"),
        # Amendment 0.1.89: targets: [] declares no team harness (req-mf-030).
        ("https", "microsoft.github.io", "/apm/specs/schemas/manifest-v0.1.89.schema.json"),
        ("https", "microsoft.github.io", "/apm/specs/schemas/manifest-1.0.0-rc.1.schema.json"),
        (
            "https",
            "microsoft.github.io",
            "/apm/specs/schemas/manifest-source-replacements-v1.schema.json",
        ),
    ]


def test_lifecycle_docs_match_explicit_compilation_contract() -> None:
    """The lifecycle page must state the same install/compile ownership."""
    lifecycle = (
        Path(__file__).parents[2]
        / "docs"
        / "src"
        / "content"
        / "docs"
        / "concepts"
        / "how-apm-works.md"
    ).read_text(encoding="utf-8")

    assert "does not run aggregate\ncompilation" in lifecycle
