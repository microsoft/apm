"""What discovery adopts from harness settings stays installable and faithful (#5478 review)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.adopt.harness import harness_additions, harness_findings
from apm_cli.adopt.manifest_edit import write_manifest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.init_asks_never_guesses")]


def _write(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def _servers(root: Path, servers: dict, data: dict | None = None) -> dict[str, dict]:
    _write(root / ".mcp.json", {"mcpServers": servers})
    findings = harness_findings(root, data or {}, user_scope=False)
    return {f["name"]: f for f in findings if f["kind"] == "mcp"}


def test_a_server_defined_differently_in_two_files_is_not_adopted(tmp_path: Path) -> None:
    _write(tmp_path / ".mcp.json", {"mcpServers": {"fs": {"command": "npx", "args": ["a"]}}})
    _write(tmp_path / ".github/mcp.json", {"mcpServers": {"fs": {"command": "npx", "args": ["b"]}}})

    findings = [f for f in harness_findings(tmp_path, {}, user_scope=False) if f["kind"] == "mcp"]

    assert {f["status"] for f in findings} == {"unresolvable"}, findings
    assert harness_additions(findings, {})["mcp"] == []
    assert (tmp_path / ".mcp.json").read_text(encoding="utf-8").count('"a"') == 1


def test_one_alias_naming_two_marketplace_sources_adopts_nothing(tmp_path: Path) -> None:
    def settings(repo: str) -> dict:
        return {
            "enabledPlugins": {"tools@acme": True},
            "extraKnownMarketplaces": {"acme": {"source": {"source": "github", "repo": repo}}},
        }

    _write(tmp_path / ".claude/settings.json", settings("team-a/catalog"))
    _write(tmp_path / ".github/copilot/settings.json", settings("team-b/catalog"))

    findings = harness_findings(tmp_path, {}, user_scope=False)
    plugins = [f for f in findings if f["kind"] == "plugin"]

    assert plugins and {f["status"] for f in plugins} == {"unresolvable"}, plugins
    assert harness_additions(findings, {})["marketplaces"] == []
    assert json.loads((tmp_path / ".claude/settings.json").read_text())["enabledPlugins"]


def test_a_manifest_marketplace_with_another_source_wins_nothing(tmp_path: Path) -> None:
    _write(
        tmp_path / ".claude/settings.json",
        {
            "enabledPlugins": {"tools@acme": True},
            "extraKnownMarketplaces": {"acme": {"source": {"source": "github", "repo": "a/b"}}},
        },
    )
    data = {"marketplaces": [{"name": "acme", "source": "other/catalog"}]}

    (plugin,) = [
        f for f in harness_findings(tmp_path, data, user_scope=False) if f["kind"] == "plugin"
    ]

    assert plugin["status"] == "unresolvable", plugin
    assert "different sources" in plugin["reason"]
    assert "tools@acme" in (tmp_path / ".claude/settings.json").read_text(encoding="utf-8")


def test_adopted_server_fields_round_trip_what_the_harness_runs(tmp_path: Path) -> None:
    found = _servers(
        tmp_path,
        {
            "spaces": {"command": "/opt/My App/server", "args": []},
            "rooted": {"command": "srv", "args": ["-v"], "cwd": "/srv/work"},
            "scoped": {"command": "srv", "tools": ["read_file"]},
            "off": {"command": "srv", "enabled": False},
        },
    )

    assert found["spaces"]["dependency"]["args"] == [], found["spaces"]
    assert found["rooted"]["dependency"]["cwd"] == "/srv/work", found["rooted"]
    assert found["scoped"]["dependency"]["tools"] == ["read_file"], found["scoped"]
    assert found["off"]["dependency"]["enabled"] is False, found["off"]
    assert all(f["status"] == "supported" for f in found.values()), found
    assert '"/opt/My App/server"' in (tmp_path / ".mcp.json").read_text(encoding="utf-8")


def test_a_server_the_manifest_would_reject_is_not_adopted(tmp_path: Path) -> None:
    found = _servers(tmp_path, {"up": {"command": "../bin/server"}})

    assert found["up"]["status"] == "unsupported", found["up"]
    assert found["up"]["dependency"] is None
    assert "not a valid apm.yml entry" in found["up"]["reason"]
    assert "../bin/server" in (tmp_path / ".mcp.json").read_text(encoding="utf-8")


def test_a_dev_dependency_counts_as_already_declared(tmp_path: Path) -> None:
    data = {"devDependencies": {"mcp": [{"name": "fs", "registry": False, "command": "npx"}]}}

    found = _servers(tmp_path, {"fs": {"command": "npx"}}, data)

    assert found["fs"]["status"] == "already-declared", found["fs"]
    assert '"fs"' in (tmp_path / ".mcp.json").read_text(encoding="utf-8")


def test_gemini_settings_servers_are_discovered(tmp_path: Path) -> None:
    _write(tmp_path / ".gemini/settings.json", {"mcpServers": {"gem": {"command": "srv"}}})

    findings = harness_findings(tmp_path, {}, user_scope=False)

    (gem,) = [f for f in findings if f["kind"] == "mcp" and f["name"] == "gem"]
    assert gem["harness"] == "gemini" and gem["status"] == "supported", gem
    assert "gem" in (tmp_path / ".gemini/settings.json").read_text(encoding="utf-8")


def test_apply_accepts_a_null_marketplaces_list(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    manifest.write_text("name: p\nversion: 1.0.0\nmarketplaces: null\n", encoding="utf-8")
    original = manifest.read_bytes()
    data = {"name": "p", "version": "1.0.0", "marketplaces": None}

    write_manifest(
        manifest,
        tmp_path,
        data,
        [{"name": "tools", "marketplace": "acme"}],
        original,
        marketplaces=[{"name": "acme", "source": "acme/catalog"}],
    )

    text = manifest.read_text(encoding="utf-8")
    assert "acme/catalog" in text and "marketplace: acme" in text, text


def test_apply_refuses_a_manifest_install_would_reject(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    manifest.write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    original = manifest.read_bytes()

    with pytest.raises(ValueError, match="would not install"):
        write_manifest(
            manifest,
            tmp_path,
            {"name": "p", "version": "1.0.0"},
            [],
            original,
            mcp=[{"name": "up", "registry": False, "transport": "stdio", "command": "../bin/x"}],
        )

    assert manifest.read_bytes() == original


def test_an_env_secret_copied_into_args_is_not_adopted(tmp_path: Path) -> None:
    secret = "s3cr3t-v4lue-77"
    found = _servers(
        tmp_path, {"leak": {"command": "srv", "args": [secret], "env": {"TOKEN": secret}}}
    )

    assert found["leak"]["status"] == "unsupported", found["leak"]
    assert secret not in json.dumps(harness_additions(list(found.values()), {}))
    assert secret in (tmp_path / ".mcp.json").read_text(encoding="utf-8")


def test_an_empty_tools_restriction_is_not_silently_widened(tmp_path: Path) -> None:
    found = _servers(tmp_path, {"none": {"command": "srv", "tools": []}})

    assert found["none"]["status"] == "unsupported", found["none"]
    assert '"tools": []' in (tmp_path / ".mcp.json").read_text(encoding="utf-8")


def test_a_mixed_reference_url_with_a_literal_signature_is_recorded_by_name(tmp_path: Path) -> None:
    signed = "https://service.example/api?sig=adopt-sentinel-f73a&region=${REGION}"
    kept = "https://service.example/${REGION}"
    found = _servers(
        tmp_path, {"svc": {"command": "srv", "env": {"SERVICE_URL": signed, "PLAIN_URL": kept}}}
    )

    env = found["svc"]["dependency"]["env"]
    assert env == {"SERVICE_URL": "${SERVICE_URL}", "PLAIN_URL": kept}, env
    assert "adopt-sentinel-f73a" in (tmp_path / ".mcp.json").read_text(encoding="utf-8")


def test_a_marketplace_selecting_a_catalog_path_is_not_adopted(tmp_path: Path) -> None:
    source = {"source": "github", "repo": "acme/catalogs", "path": "team-a"}
    _write(
        tmp_path / ".claude/settings.json",
        {
            "enabledPlugins": {"tools@acme": True},
            "extraKnownMarketplaces": {"acme": {"source": source}},
        },
    )

    findings = harness_findings(tmp_path, {}, user_scope=False)
    (plugin,) = [f for f in findings if f["kind"] == "plugin"]

    assert plugin["status"] == "unsupported" and "team-a" in plugin["reason"], plugin
    assert harness_additions(findings, {})["marketplaces"] == []
    assert "team-a" in (tmp_path / ".claude/settings.json").read_text(encoding="utf-8")


def test_reference_grammar_matches_what_the_mcp_layer_resolves(tmp_path: Path) -> None:
    env = {
        "API_KEY": "${input:api_key}",
        "TOKEN": "${env:TOKEN}",
        "PLAIN": "${PLAIN}",
        "AUTH": "Bearer ${TOKEN}",
        "DEFAULTED": "${env:TOKEN:-adopt-lit-91}",
        "PREFIXED": "adopt-sentinel-f73a-${REGION}",
    }
    found = _servers(tmp_path, {"vs": {"command": "srv", "env": env}})

    recorded = found["vs"]["dependency"]["env"]
    assert recorded == {
        "API_KEY": "${input:api_key}",
        "TOKEN": "${env:TOKEN}",
        "PLAIN": "${PLAIN}",
        "AUTH": "Bearer ${TOKEN}",
        "DEFAULTED": "${DEFAULTED}",
        "PREFIXED": "${PREFIXED}",
    }, recorded
    assert "adopt-lit-91" in (tmp_path / ".mcp.json").read_text(encoding="utf-8")


def test_a_mixed_reference_env_value_copied_into_args_is_not_adopted(tmp_path: Path) -> None:
    fragment = "opaque-fragment-8c2f41-${REGION}"
    entry = {"command": "srv", "args": [fragment], "env": {"API_TOKEN": fragment}}
    found = _servers(tmp_path, {"mixed": entry})

    assert found["mixed"]["status"] == "unsupported", found["mixed"]
    assert "opaque-fragment-8c2f41" not in json.dumps(harness_additions(list(found.values()), {}))
    assert "opaque-fragment-8c2f41" in (tmp_path / ".mcp.json").read_text(encoding="utf-8")
