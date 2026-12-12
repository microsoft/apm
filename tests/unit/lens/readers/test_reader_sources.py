"""Documented-file parsers: keys and names only, values never kept; paths resolved from records."""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

import pytest

from apm_cli.lens.readers import harnesses_for, tier_of
from apm_cli.lens.readers.records import READERS, ReaderSource
from apm_cli.lens.readers.sources import (
    Root,
    ScanContext,
    mcp_shape,
    parse_document,
    read_source,
    resolve,
    url_origin,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-COMPAT-harness-conformance")]

CANARY = "CANARY-secret-value-7f3a"
URL = "https://docs.example.invalid/page"


def _ctx(tmp_path: Path, **extra) -> ScanContext:
    project = tmp_path / "proj"
    home = tmp_path / "home"
    project.mkdir(exist_ok=True)
    home.mkdir(exist_ok=True)
    base = {"cwd": str(project), "home": str(home), "env": {}, "platform": "linux"}
    base.update(extra)
    return ScanContext.from_ctx(base)


def _source(**fields) -> ReaderSource:
    defaults = {
        "scope": "project",
        "kind": "mcp",
        "path_template": ".mcp.json",
        "format": "json",
        "doc_url": URL,
    }
    defaults.update(fields)
    return ReaderSource(**defaults)


def _read(tmp_path: Path, source: ReaderSource, ctx: ScanContext | None = None):
    ctx = ctx or _ctx(tmp_path)
    (root,) = resolve(source, ctx)
    return read_source(source, root, "h", ctx)


def test_mcp_entries_keep_shape_never_values(tmp_path: Path) -> None:
    document = {
        "mcpServers": {
            "local": {"command": CANARY, "args": [CANARY, CANARY], "env": {"TOKEN": CANARY}},
            "remote": {
                "url": f"https://user:{CANARY}@mcp.example.com:8443/{CANARY}?k={CANARY}",
                "headers": {"Authorization": CANARY},
            },
            "off": {"command": "x", "disabled": True},
        },
        "other": CANARY,
    }
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / ".mcp.json").write_text(json.dumps(document), encoding="utf-8")
    read = _read(tmp_path, _source(keys=("mcpServers",)))
    assert read.status == "read"
    assert CANARY not in repr(read.observations)
    shapes = {obs.name: (obs.entry, obs.mcp, obs.configured) for obs in read.observations}
    assert shapes["local"] == (
        "mcpServers.local",
        {"transport": "stdio", "arg_count": 2, "env_keys": ["TOKEN"]},
        "declared",
    )
    assert shapes["remote"][1]["header_keys"] == ["Authorization"]
    assert urlparse(shapes["remote"][1]["url_origin"]).hostname == "mcp.example.com"
    assert urlparse(shapes["remote"][1]["url_origin"]).port == 8443
    assert shapes["off"][2] == "disabled"


def test_url_origin_drops_user_info_path_and_query() -> None:
    origin = url_origin("https://u:p@host.example:9000/a/b?q=1#f")
    parsed = urlparse(origin)
    assert (parsed.scheme, parsed.hostname, parsed.port, parsed.path, parsed.username) == (
        "https",
        "host.example",
        9000,
        "",
        None,
    )
    assert url_origin("not a url") is None
    assert url_origin(42) is None


def test_opencode_style_command_list_counts_arguments() -> None:
    assert mcp_shape(
        {"type": "local", "command": ["npx", "-y", "pkg"], "environment": {"A": "1"}}
    ) == {
        "transport": "stdio",
        "arg_count": 2,
        "env_keys": ["A"],
    }


def test_settings_file_reads_only_listed_keys(tmp_path: Path) -> None:
    (tmp_path / "proj" / ".claude").mkdir(parents=True)
    document = {
        "enabledPlugins": {"a@m": True, "b@m": False},
        "mcpServers": {"x": {}},
        "permissions": CANARY,
    }
    (tmp_path / "proj" / ".claude" / "settings.json").write_text(
        json.dumps(document), encoding="utf-8"
    )
    source = _source(
        kind="settings", path_template=".claude/settings.json", keys=("enabledPlugins",)
    )
    read = _read(tmp_path, source)
    assert sorted((obs.kind, obs.name, obs.configured) for obs in read.observations) == [
        ("plugin", "a", "enabled"),
        ("plugin", "b", "disabled"),
    ]


def test_malformed_settings_file_is_unreadable_not_empty(tmp_path: Path) -> None:
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / ".mcp.json").write_text("{not json", encoding="utf-8")
    read = _read(tmp_path, _source(keys=("mcpServers",)))
    assert (read.status, read.reason, read.observations) == ("unreadable", "invalid JSON", [])


def test_absent_settings_file_is_absent(tmp_path: Path) -> None:
    read = _read(tmp_path, _source(keys=("mcpServers",)))
    assert (read.status, read.observations) == ("absent", [])


def test_jsonc_comments_and_trailing_commas() -> None:
    text = b'{\n  // c\n  "mcp": {"a": {"url": "https://x.example/p//q"},}, /* b */\n}'
    assert parse_document(text, "jsonc") == {"mcp": {"a": {"url": "https://x.example/p//q"}}}


def test_dotted_mcp_key_reads_nested_table(tmp_path: Path) -> None:
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "c.json").write_text(
        json.dumps({"mcp": {"servers": {"s": {}}}}), encoding="utf-8"
    )
    read = _read(tmp_path, _source(path_template="c.json", keys=("mcp.servers",)))
    assert [(obs.name, obs.entry) for obs in read.observations] == [("s", "mcp.servers.s")]


def test_skill_dirs_list_only_folders_with_skill_md(tmp_path: Path) -> None:
    skills = tmp_path / "proj" / ".agents" / "skills"
    (skills / "real").mkdir(parents=True)
    (skills / "real" / "SKILL.md").write_text(
        "---\ndescription: does things\n---\n", encoding="utf-8"
    )
    (skills / "empty").mkdir()
    (skills / ".hidden").mkdir()
    source = _source(kind="skills", path_template=".agents/skills", format="skill-dirs")
    read = _read(tmp_path, source)
    assert [(obs.name, obs.layer, obs.where, obs.description) for obs in read.observations] == [
        ("real", "unrecorded", ".agents/skills", "does things")
    ]


@pytest.mark.parametrize(
    ("metadata", "layer", "package", "where"),
    [
        (
            {"github-repo": "https://github.com/octo/skills", "github-ref": "main"},
            "self-reported",
            "octo/skills",
            ".agents/skills",
        ),
        ({"github-repo": "not a repo; rm -rf"}, "self-reported", None, ".agents/skills"),
        ({"local-path": "/src/skills/x"}, "self-reported", None, "local: /src/skills/x"),
        ({"unrelated": "x"}, "unrecorded", None, ".agents/skills"),
    ],
)
def test_self_reported_provenance_key_set(tmp_path: Path, metadata, layer, package, where) -> None:
    skill = tmp_path / "proj" / ".agents" / "skills" / "s"
    skill.mkdir(parents=True)
    lines = "".join(f"  {key}: {json.dumps(value)}\n" for key, value in metadata.items())
    (skill / "SKILL.md").write_text(f"---\nname: s\nmetadata:\n{lines}---\n", encoding="utf-8")
    source = _source(kind="skills", path_template=".agents/skills", format="skill-dirs")
    (obs,) = _read(tmp_path, source).observations
    assert (obs.layer, obs.package, obs.where) == (layer, package, where)


def test_yaml_alias_bomb_frontmatter_finishes(tmp_path: Path) -> None:
    skill = tmp_path / "proj" / ".agents" / "skills" / "bomb"
    skill.mkdir(parents=True)
    rows = ['a: &a ["x","x","x","x","x","x","x","x","x"]']
    rows += [
        f"{chr(98 + i)}: &{chr(98 + i)} [*{chr(97 + i)}]*9".replace(
            "]*9", ",*" + chr(97 + i) + "]" * 1
        )
        for i in range(8)
    ]
    (skill / "SKILL.md").write_text(
        "---\n" + "\n".join(rows) + "\ndescription: ok\n---\n", encoding="utf-8"
    )
    source = _source(kind="skills", path_template=".agents/skills", format="skill-dirs")
    (obs,) = _read(tmp_path, source).observations
    assert obs.name == "bomb"


def test_record_dirs_list_plugins_at_their_depth(tmp_path: Path) -> None:
    base = tmp_path / "home" / "plugins"
    (base / "market" / "tool" / "files").mkdir(parents=True)
    (base / "_direct" / "solo").mkdir(parents=True)
    source = _source(
        scope="user",
        kind="plugins",
        path_template="~/plugins",
        format="record-dirs",
        depth=2,
        record_kind="plugin",
    )
    read = _read(tmp_path, source)
    assert sorted(
        (obs.name, obs.plugin_id, obs.record_kind, obs.layer) for obs in read.observations
    ) == [
        ("solo", "solo", "h plugin", "harness-plugin"),
        ("tool", "tool@market", "h plugin", "harness-plugin"),
    ]


def test_plugin_install_record_lists_names_only(tmp_path: Path) -> None:
    (tmp_path / "home").mkdir()
    record = {"version": 2, "plugins": {"p@m": [{"installPath": CANARY, "scope": "user"}]}}
    (tmp_path / "home" / "installed.json").write_text(json.dumps(record), encoding="utf-8")
    source = _source(
        scope="user",
        kind="plugins",
        path_template="~/installed.json",
        format="plugin-json",
        record_kind="plugin",
    )
    read = _read(tmp_path, source)
    assert CANARY not in repr(read.observations)
    assert [(obs.name, obs.plugin_id, obs.record_kind) for obs in read.observations] == [
        ("p", "p@m", "h plugin")
    ]


def test_user_root_variable_overrides_default(tmp_path: Path) -> None:
    custom = tmp_path / "custom"
    ctx = _ctx(tmp_path, env={"CODEX_HOME": str(custom)})
    source = _source(
        scope="user", path_template="${CODEX_HOME:-~/.codex}/config.toml", format="toml"
    )
    (root,) = resolve(source, ctx)
    assert root == Root(
        os.path.join(str(custom), "config.toml"), os.path.join(str(custom), "config.toml")
    )
    relative = _ctx(tmp_path, env={"CODEX_HOME": "relative/dir"})
    (root,) = resolve(source, relative)
    assert root.where == "~/.codex/config.toml"


def test_system_rows_resolve_only_on_their_os(tmp_path: Path) -> None:
    managed = str(tmp_path / "etc" / "x" / "y.json")
    source = _source(scope="system", path_template=managed, os=("macos",))
    assert resolve(source, _ctx(tmp_path, platform="linux")) is None
    assert resolve(source, _ctx(tmp_path, platform="darwin")) == [Root(managed, managed)]
    relative = _source(scope="system", path_template="%Unset%/x.json", os=("windows",))
    assert resolve(relative, _ctx(tmp_path, platform="windows")) is None


def test_walk_up_reads_each_ancestor_to_the_repo_root(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    ctx = _ctx(tmp_path, cwd=str(sub))
    source = _source(
        kind="skills", path_template=".agents/skills", format="skill-dirs", walk_up=True
    )
    roots = resolve(source, ctx, repo=str(repo))
    assert [root.where for root in roots] == [
        ".agents/skills",
        "../.agents/skills",
        "../../.agents/skills",
    ]


def test_shared_agents_skills_readers_come_from_records(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    os.mkdir(os.path.join(ctx.cwd, ".git"))
    expected = sorted(
        record.target
        for record in READERS.values()
        if record.is_harness
        and any(
            source.scope == "project"
            and source.path_template == ".agents/skills"
            and source.anchor != "workspace"
            for source in record.sources
        )
    )
    path = os.path.join(ctx.cwd, ".agents", "skills", "s")
    assert list(harnesses_for(path, "project", ctx)) == expected
    assert "claude" not in expected
    assert harnesses_for(os.path.join(ctx.cwd, ".claude", "agents", "a.md"), "project", ctx) == (
        "claude",
        "cursor",
    )


def test_tier_of_names_the_ranked_tier(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    path = os.path.join(ctx.cwd, ".agents", "skills", "s")
    tiers = {
        record.target: tier_of(record.target, path, "project", ctx)
        for record in READERS.values()
        if record.is_harness
    }
    for name, tier in tiers.items():
        if tier is not None:
            ranked = [
                rule
                for rule in READERS[name].order_rules
                if rule.kind == "skill" and rule.rule == "ranked"
            ]
            assert all(tier in rule.ranking for rule in ranked), name


def test_claude_user_mcp_file_follows_the_config_dir_variable(tmp_path: Path) -> None:
    (row,) = [
        source
        for source in READERS["claude"].sources
        if source.scope == "user" and source.kind == "mcp"
    ]
    config = tmp_path / "claude-config"
    with_variable = _ctx(tmp_path, env={"CLAUDE_CONFIG_DIR": str(config)})
    assert resolve(row, with_variable) == [
        Root(str(config / ".claude.json"), str(config / ".claude.json"))
    ]
    default = _ctx(tmp_path)
    assert resolve(row, default) == [
        Root(os.path.join(default.home, ".claude.json"), "~/.claude.json")
    ]


def test_opencode_user_config_ignores_an_undocumented_xdg_override(tmp_path: Path) -> None:
    rows = [
        source
        for source in READERS["opencode"].sources
        if source.scope == "user" and source.kind == "mcp"
    ]
    ctx = _ctx(tmp_path, env={"XDG_CONFIG_HOME": str(tmp_path / "xdg")})
    assert [resolve(row, ctx)[0].where for row in rows] == [
        "~/.config/opencode/opencode.json",
        "~/.config/opencode/opencode.jsonc",
    ]


# -- YAML goes through the shared bounded loader (#5994) ---------------------------


def _wide_yaml(levels: int = 8) -> str:
    """Anchored lists of ten aliases per level: small on disk, over the loader's limits."""
    rows = ["l0: &l0 [" + ",".join(['"xxxxxxxxxx"'] * 10) + "]"]
    rows += [f"l{i}: &l{i} [" + ",".join([f"*l{i - 1}"] * 10) + "]" for i in range(1, levels)]
    return "\n".join(rows) + "\n"


def _nested_yaml(depth: int = 5000) -> str:
    return "a: " + "[" * depth + "]" * depth + "\n"


@pytest.mark.parametrize(
    "text", [_wide_yaml(), _nested_yaml()], ids=["alias-expansion", "deep-nesting"]
)
def test_yaml_over_the_shared_loader_limits_is_invalid(text: str) -> None:
    with pytest.raises(ValueError, match="invalid YAML"):
        parse_document(text.encode("utf-8"), "yaml")


def _yaml_settings(tmp_path: Path, body: bytes):
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "config.yaml").write_bytes(body)
    source = _source(path_template="config.yaml", format="yaml", keys=("mcp_servers",))
    return _read(tmp_path, source)


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (_wide_yaml().encode("utf-8"), "invalid YAML"),
        (_nested_yaml().encode("utf-8"), "invalid YAML"),
        (b"mcp_servers:\n  a: \xff\xfe\n", "not UTF-8"),
    ],
    ids=["alias-expansion", "deep-nesting", "not-utf8"],
)
def test_a_yaml_settings_file_over_limits_is_unreadable(
    tmp_path: Path, body: bytes, reason: str
) -> None:
    read = _yaml_settings(tmp_path, body)
    assert (read.status, read.reason, read.observations) == ("unreadable", reason, [])


def test_a_well_formed_yaml_settings_file_reads_as_before(tmp_path: Path) -> None:
    body = b"mcp_servers:\n  base: &base {url: https://a.example/p}\n  copy: *base\n"
    read = _yaml_settings(tmp_path, body)
    assert read.status == "read"
    assert sorted(obs.name for obs in read.observations) == ["base", "copy"]


def test_a_skill_whose_frontmatter_is_over_limits_is_listed_without_metadata(
    tmp_path: Path,
) -> None:
    skills = tmp_path / "proj" / ".agents" / "skills"
    for name, extra in (("plain", ""), ("wide", _wide_yaml())):
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(
            f"---\nname: {name}\n{extra}description: {name} skill\n---\n", encoding="utf-8"
        )
    source = _source(kind="skills", path_template=".agents/skills", format="skill-dirs")
    read = _read(tmp_path, source)
    assert sorted((obs.name, obs.description) for obs in read.observations) == [
        ("plain", "plain skill"),
        ("wide", None),
    ]
