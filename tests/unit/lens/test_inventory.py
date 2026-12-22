"""lens.inventory: the APM/native join, selection and ORDER under one target."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.lens.apm_layers import ApmLayer
from apm_cli.lens.inventory import NativeScan, _Readers, apply_order, build, join, select
from apm_cli.lens.model import Evidence, HarnessRef, Item, Location, Source

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-deployment-provenance-state")]

PROJECT = "/work/proj"
HOME = "/home/me"


def _apm(name: str, path: str, *, content: str = "matches", targets=("copilot",), scope="project"):
    present = "no" if content == "missing" else "yes"
    location = Location(
        path=path,
        entry=None,
        harnesses=(),
        targets=tuple(targets),
        evidence=Evidence(declared="yes", present=present, content=content),
    )
    state = {"matches": "ok", "modified": "modified", "missing": "missing"}[content]
    return Item(
        kind="skill",
        name=name,
        scope=scope,
        source=Source(layer=f"apm-{scope}", owner="team", tier="knows", package="acme/tools"),
        state=state,
        locations=(location,),
    )


def _native(name: str, path: str, *, scope="project", harnesses=("codex",)):
    location = Location(
        path=path,
        entry=None,
        harnesses=tuple(HarnessRef(harness=h, detected=True) for h in harnesses),
        targets=(),
        evidence=Evidence(),
    )
    return Item(
        kind="skill",
        name=name,
        scope=scope,
        source=Source(layer="unrecorded", owner="none", tier="reads", where=".agents/skills"),
        state="found",
        locations=(location,),
    )


def _layer(*items: Item, scope="project", lock="read") -> ApmLayer:
    return ApmLayer(scope=scope, items=tuple(items), lock=lock)


def test_native_observation_of_an_apm_path_is_dropped_others_are_found() -> None:
    apm = _apm("demo", f"{PROJECT}/.agents/skills/demo")
    scan = NativeScan(
        items=(
            _native("demo", f"{PROJECT}/.agents/skills/demo"),
            _native("nested", f"{PROJECT}/.agents/skills/demo/inner"),
            _native("mine", f"{PROJECT}/.agents/skills/mine"),
        ),
    )

    items = join([_layer(apm)], scan)

    assert [(item.name, item.source.layer, item.state) for item in items] == [
        ("demo", "apm-project", "ok"),
        ("mine", "unrecorded", "found"),
    ]


def test_unreadable_lock_makes_native_items_not_checked() -> None:
    scan = NativeScan(items=(_native("mine", f"{PROJECT}/.agents/skills/mine"),))

    items = join([_layer(lock="unreadable")], scan)

    (item,) = items
    assert (item.source.layer, item.source.owner, item.source.tier) == (
        "not-checked",
        "none",
        "unknown",
    )
    assert item.state == "found"


def test_apm_locations_get_harnesses_from_the_reader_records() -> None:
    readers = _Readers(harnesses_for=lambda path, scope, ctx: ("cursor", "codex"))
    layer = _layer(_apm("demo", f"{PROJECT}/.agents/skills/demo"))

    items = join([layer], NativeScan(), readers, detected=("codex",))

    assert items[0].locations[0].harnesses == (
        HarnessRef(harness="codex", detected=True),
        HarnessRef(harness="cursor", detected=False),
    )
    assert items[0].locations[0].targets == ("copilot",)


def test_target_selection_runs_before_the_state_is_summarised() -> None:
    clean = _apm("demo", f"{PROJECT}/.github/skills/demo", targets=("copilot",))
    edited = _apm("demo", f"{PROJECT}/.claude/skills/demo", content="modified", targets=("claude",))
    item = Item(
        kind="skill",
        name="demo",
        scope="project",
        source=clean.source,
        state="modified",
        locations=clean.locations + edited.locations,
    )

    (selected,) = select([item], harnesses=["copilot"], name=None)

    assert selected.state == "ok"
    assert [location.path for location in selected.locations] == [f"{PROJECT}/.github/skills/demo"]
    assert select([item], harnesses=["gemini"], name=None) == []


@pytest.mark.parametrize("name", ["DEMO", "acme/tools", "Tools"])
def test_name_matches_item_package_and_short_name_case_insensitively(name: str) -> None:
    item = _apm("demo", f"{PROJECT}/.agents/skills/demo")

    assert select([item], harnesses=None, name=name) == [item]
    assert select([item], harnesses=None, name="demos") == []


def _with_target(item: Item, harness: str) -> Item:
    location = item.locations[0]
    ref = HarnessRef(harness=harness, detected=True)
    return replace(item, locations=(replace(location, harnesses=(ref,)),))


def _tier(harness: str, path: str, scope: str, ctx) -> str | None:
    return {"project": "workspace", "user": "user"}[scope]


def _order(items, rule) -> list[tuple[str | None, int | None]]:
    record = SimpleNamespace(order_rules=(rule,) if rule else ())
    readers = _Readers(records={"gemini": record}, tier_of=_tier)
    ordered = apply_order(items, "gemini", readers, {})
    return [
        (item.locations[0].harnesses[0].order, item.locations[0].harnesses[0].order_rank)
        for item in ordered
    ]


def _copies(project_content: str = "matches", user_scope: str = "user") -> list[Item]:
    return [
        _with_target(_native("x", f"{HOME}/.agents/skills/x", scope=user_scope), "gemini"),
        _with_target(_apm("x", f"{PROJECT}/.gemini/skills/x", content=project_content), "gemini"),
    ]


def _rule(rule: str, ranking=("workspace", "user"), ties: str = "unknown"):
    return SimpleNamespace(
        kind="skill", rule=rule, ranking=ranking, ties=ties, doc_url="https://example.invalid"
    )


def test_order_ranks_observed_copies_by_the_documented_rule() -> None:
    assert _order(_copies(), _rule("ranked")) == [("lower", 2), ("higher", 1)]


def test_order_is_unknown_without_a_rule_and_coexist_when_documented() -> None:
    assert _order(_copies(), None) == [("unknown", None), ("unknown", None)]
    assert _order(_copies(), _rule("coexist")) == [("coexist", None), ("coexist", None)]


def test_copies_in_one_tier_tie_as_unknown() -> None:
    assert _order(_copies(user_scope="project"), _rule("ranked")) == [
        ("unknown", None),
        ("unknown", None),
    ]


def test_a_missing_copy_is_never_ranked() -> None:
    assert _order(_copies(project_content="missing"), _rule("ranked"))[1] == (None, None)


def test_build_carries_the_render_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "repo" / "sub"
    project.mkdir(parents=True)
    (tmp_path / "repo" / "apm.yml").write_text("name: x\n", encoding="utf-8")
    (tmp_path / "repo" / ".git").mkdir()
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apmhome"))

    inventory = build(
        {
            "cwd": str(project),
            "home": str(tmp_path / "home"),
            "scopes": ["project", "user", "system"],
            "scopes_not_read": [],
            "harnesses": ["codex"],
            "name": None,
            "ci": False,
        },
        readers=_Readers(),
    )

    context = inventory.context
    assert context["has_manifest"] is False
    assert context["ancestor_manifest"] == "../apm.yml"
    assert context["target"] == "codex"
    assert context["roots"] == {"project": str(project), "user": str(tmp_path / "home")}
    assert [cell.status for cell in inventory.coverage] == ["absent", "absent"]
    assert inventory.items == ()


def _mcp_obs(path: str, name: str) -> Item:
    location = Location(
        path=path,
        entry=f"mcpServers.{name}",
        harnesses=(HarnessRef(harness="claude", detected=True),),
        targets=(),
        evidence=Evidence(configured="enabled"),
    )
    return Item(
        kind="mcp",
        name=name,
        scope="project",
        source=Source(layer="unrecorded", owner="none", tier="reads", where=".mcp.json"),
        state="found",
        locations=(location,),
        mcp={"transport": "stdio", "arg_count": 1, "env_keys": ["TOKEN"]},
    )


def _mcp_world(tmp_path: Path, written: dict) -> tuple[ApmLayer, NativeScan, str]:
    import json

    from apm_cli.install.mcp.ownership import mcp_native_hash
    from apm_cli.lens.apm_layers import McpClaim

    config = tmp_path / ".mcp.json"
    config.write_text(json.dumps({"mcpServers": {"github": written}}), encoding="utf-8")
    claim = McpClaim(
        name="github",
        runtime="claude",
        source=Source(layer="apm-project", owner="team", tier="knows", package="acme/tools"),
        fingerprint=mcp_native_hash({"command": "gh-mcp", "args": ["x"], "env": {"TOKEN": "s3"}}),
        evidence_source="apm.lock.yaml",
    )
    layer = ApmLayer(scope="project", lock="read", mcp=(claim,))
    return layer, NativeScan(items=(_mcp_obs(str(config), "github"),)), str(config)


def test_recorded_mcp_entry_is_checked_by_fingerprint_and_claims_the_observation(
    tmp_path: Path,
) -> None:
    entry = {"command": "gh-mcp", "args": ["x"], "env": {"TOKEN": "s3"}}
    layer, scan, config = _mcp_world(tmp_path, entry)

    (item,) = join([layer], scan)

    assert (item.kind, item.name, item.state, item.source.layer) == (
        "mcp",
        "github",
        "ok",
        "apm-project",
    )
    (location,) = item.locations
    assert (location.path, location.entry, location.targets) == (
        config,
        "mcpServers.github",
        ("claude",),
    )
    assert location.evidence.content_check == "entry-fingerprint"
    assert item.mcp == {"transport": "stdio", "arg_count": 1, "env_keys": ["TOKEN"]}


def test_edited_mcp_entry_is_modified(tmp_path: Path) -> None:
    layer, scan, _ = _mcp_world(tmp_path, {"command": "other", "args": ["x"]})

    (item,) = join([layer], scan)

    assert item.state == "modified"


def test_unobserved_mcp_entry_is_unverifiable(tmp_path: Path) -> None:
    layer, _, _ = _mcp_world(tmp_path, {})

    (item,) = join([layer], NativeScan())

    assert item.state == "unverifiable"
    (location,) = item.locations
    assert (location.path, location.targets) == ("apm.lock.yaml", ("claude",))


def test_a_multi_location_copy_ranks_by_its_best_location() -> None:
    # opencode: later source wins; project OpenCode > global > .agents > .claude.
    tiers = {".opencode": "project-opencode", ".agents": "agents", ".claude": "claude"}

    def tier_of(harness: str, path: str, scope: str, ctx) -> str | None:
        return next((tier for root, tier in tiers.items() if f"/{root}/" in path), None)

    apm = _apm("pr-review", f"{PROJECT}/.agents/skills/pr-review")
    apm = replace(
        apm,
        locations=(
            *apm.locations,
            replace(apm.locations[0], path=f"{PROJECT}/.claude/skills/pr-review"),
        ),
    )
    ref = (HarnessRef(harness="opencode", detected=True),)
    apm = replace(apm, locations=tuple(replace(loc, harnesses=ref) for loc in apm.locations))
    native = _with_target(_native("pr-review", f"{PROJECT}/.opencode/skills/pr-review"), "opencode")
    rule = SimpleNamespace(
        kind="skill",
        rule="ranked",
        ranking=("project-opencode", "global-opencode", "agents", "claude"),
        ties="unknown",
        doc_url="",
    )
    readers = _Readers(records={"opencode": SimpleNamespace(order_rules=(rule,))}, tier_of=tier_of)

    ordered = apply_order([apm, native], "opencode", readers, {})

    assert [
        {(ref.order, ref.order_rank) for loc in item.locations for ref in loc.harnesses}
        for item in ordered
    ] == [{("lower", 2)}, {("higher", 1)}]


def test_a_recorded_mcp_runtime_counts_as_detected() -> None:
    from apm_cli.lens.apm_layers import McpClaim
    from apm_cli.lens.inventory import detect

    claim = McpClaim(
        name="github",
        runtime="opencode",
        source=Source(layer="apm-user", owner="you", tier="knows"),
        fingerprint=None,
        evidence_source="apm.lock.yaml",
    )
    readers = _Readers(records={"opencode": SimpleNamespace(is_harness=True)})

    detected = detect({"scopes": []}, [ApmLayer(scope="user", mcp=(claim,))], readers)

    assert detected == ("opencode",)


def test_a_yaml_config_entry_is_checked_by_fingerprint(tmp_path: Path) -> None:
    from apm_cli.install.mcp.ownership import mcp_native_hash
    from apm_cli.lens.apm_layers import McpClaim

    entry = {"command": "gh-mcp", "args": ["x"]}
    config = tmp_path / "config.yaml"
    config.write_text("mcp_servers:\n  github:\n    command: gh-mcp\n    args: [x]\n", "utf-8")
    observation = replace(
        _mcp_obs(str(config), "github"),
        scope="user",
        locations=(
            replace(
                _mcp_obs(str(config), "github").locations[0],
                entry="mcp_servers.github",
                harnesses=(HarnessRef(harness="hermes", detected=True),),
            ),
        ),
    )
    claim = McpClaim(
        name="github",
        runtime="hermes",
        source=Source(layer="apm-user", owner="you", tier="knows"),
        fingerprint=mcp_native_hash(entry),
        evidence_source="apm.lock.yaml",
    )

    (item,) = join([ApmLayer(scope="user", lock="read", mcp=(claim,))], NativeScan((observation,)))

    assert (item.state, item.locations[0].evidence.content) == ("ok", "matches")


def _user_mcp_obs(path: Path, name: str, harness: str) -> Item:
    item = _mcp_obs(str(path), name)
    location = replace(item.locations[0], harnesses=(HarnessRef(harness=harness, detected=True),))
    return replace(item, scope="user", locations=(location,))


def _project_claim(runtime: str, entry: dict):
    from apm_cli.install.mcp.ownership import mcp_native_hash
    from apm_cli.lens.apm_layers import McpClaim

    return McpClaim(
        name="github",
        runtime=runtime,
        source=Source(layer="apm-project", owner="team", tier="knows", package="acme/tools"),
        fingerprint=mcp_native_hash(entry),
        evidence_source="apm.lock.yaml",
    )


def test_a_project_entry_apm_wrote_to_the_user_file_is_matched_by_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    monkeypatch.setenv("HOME", str(tmp_path))
    entry = {"command": "gh-mcp", "args": ["x"]}
    config = tmp_path / ".codeium" / "windsurf" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {"github": entry}}), encoding="utf-8")
    layer = ApmLayer(scope="project", lock="read", mcp=(_project_claim("windsurf", entry),))
    scan = NativeScan((_user_mcp_obs(config, "github", "windsurf"),))

    (item,) = join([layer], scan, scan_ctx={"cwd": str(tmp_path / "proj")})

    assert (item.scope, item.state, item.source.layer) == ("project", "ok", "apm-project")
    assert item.locations[0].path == str(config)


def test_a_same_name_user_entry_apm_did_not_write_stays_not_installed_by_apm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    monkeypatch.setenv("HOME", str(tmp_path))
    entry = {"command": "gh-mcp", "args": ["x"]}
    user_file = tmp_path / ".claude.json"
    user_file.write_text(json.dumps({"mcpServers": {"github": entry}}), encoding="utf-8")
    layer = ApmLayer(scope="project", lock="read", mcp=(_project_claim("claude", entry),))
    scan = NativeScan((_user_mcp_obs(user_file, "github", "claude"),))

    items = join([layer], scan, scan_ctx={"cwd": str(tmp_path / "proj")})

    assert sorted((item.scope, item.source.layer, item.state) for item in items) == [
        ("project", "apm-project", "unverifiable"),
        ("user", "unrecorded", "found"),
    ]


def _plugin_claim(scope: str = "project"):
    from apm_cli.lens.apm_layers import PluginClaim

    source = Source(layer=f"apm-{scope}", owner="team", tier="knows", package="acme/kit")
    return PluginClaim("kit@apm-p-1", source, "yes", f"{PROJECT}/apm.lock.yaml")


def _plugin(path: str, harness: str, *, scope="project", declared_scope=None) -> Item:
    location = Location(
        path=path,
        entry="enabledPlugins.kit@apm-p-1",
        harnesses=(HarnessRef(harness=harness, detected=True),),
        targets=(),
        evidence=Evidence(),
    )
    source = Source(
        layer="harness-plugin",
        owner="you",
        tier="reads",
        plugin_id="kit@apm-p-1",
        record_kind=f"{harness} plugin",
        # Only the folded cell sets it, so the other cells also run before it exists.
        **({"declared_scope": declared_scope} if declared_scope else {}),
    )
    return Item("plugin", "kit", scope, source, "found", (location,))


def test_a_lock_recorded_plugin_claims_only_the_claude_entry_of_its_id() -> None:
    """#6764: another harness's plugin with the same name@market is not APM's."""
    layer = replace(_layer(), plugins=(_plugin_claim(),))
    scan = NativeScan(
        items=(
            _plugin(f"{PROJECT}/.claude/settings.json", "claude"),
            _plugin(f"{PROJECT}/.codex/plugins/cache/apm-p-1/kit", "codex"),
        )
    )

    items = join([layer], scan)

    assert [(item.source.record_kind, item.source.package, item.state) for item in items] == [
        ("claude plugin", "acme/kit", "unverifiable"),
        ("codex plugin", None, "found"),
    ]


def test_a_project_entry_folded_into_a_user_install_record_keeps_its_claim() -> None:
    """#6764: Claude's user install record activated by the project settings entry
    (the reader folds one into the other) is still the project lock's plugin."""
    layer = replace(_layer(), plugins=(_plugin_claim(),))
    folded = _plugin(
        f"{HOME}/.claude/plugins/installed_plugins.json",
        "claude",
        scope="user",
        declared_scope="project",
    )

    (item,) = join([layer], NativeScan(items=(folded,)))

    assert (item.source.package, item.state) == ("acme/kit", "unverifiable")


def _folded() -> Item:
    """Claude's user install record, activated by the project settings entry."""
    return _plugin(
        f"{HOME}/.claude/plugins/installed_plugins.json",
        "claude",
        scope="user",
        declared_scope="project",
    )


def test_a_readable_project_claim_wins_over_an_unreadable_user_lock() -> None:
    """The activating (project) scope is judged first: its readable claim names the package."""
    layers = [
        replace(_layer(), plugins=(_plugin_claim(),)),
        _layer(scope="user", lock="unreadable"),
    ]

    (item,) = join(layers, NativeScan(items=(_folded(),)))

    assert (item.source.package, item.state) == ("acme/kit", "unverifiable")


def test_a_user_install_claim_survives_a_project_settings_override() -> None:
    """A project entry for a user-installed APM plugin falls back to the user lock's claim."""
    layers = [_layer(), replace(_layer(scope="user"), plugins=(_plugin_claim("user"),))]

    (item,) = join(layers, NativeScan(items=(_folded(),)))

    assert (item.source.layer, item.source.package, item.state) == (
        "apm-user",
        "acme/kit",
        "unverifiable",
    )


@pytest.mark.parametrize(
    "layers",
    [
        [
            _layer(lock="unreadable"),
            replace(_layer(scope="user"), plugins=(_plugin_claim("user"),)),
        ],
        [_layer(), _layer(scope="user", lock="unreadable")],
    ],
    ids=["activating-scope-unreadable", "install-scope-unreadable"],
)
def test_an_unreadable_lock_on_either_scope_leaves_the_plugin_not_checked(layers) -> None:
    """Ownership is not guessed past an unreadable lock that could hold the claim."""
    (item,) = join(layers, NativeScan(items=(_folded(),)))

    assert (item.source.layer, item.source.package) == ("not-checked", None)
