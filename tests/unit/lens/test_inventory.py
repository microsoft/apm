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
        detected=("codex",),
    )

    items, detected = join([_layer(apm)], scan)

    assert [(item.name, item.source.layer, item.state) for item in items] == [
        ("demo", "apm-project", "ok"),
        ("mine", "unrecorded", "found"),
    ]
    assert "codex" in detected


def test_unreadable_lock_makes_native_items_not_checked() -> None:
    scan = NativeScan(items=(_native("mine", f"{PROJECT}/.agents/skills/mine"),))

    items, _ = join([_layer(lock="unreadable")], scan)

    (item,) = items
    assert (item.source.layer, item.source.owner, item.source.tier) == (
        "not-checked",
        "none",
        "unknown",
    )
    assert item.state == "found"


def test_apm_locations_get_harnesses_from_the_reader_records() -> None:
    readers = _Readers(
        harnesses_for=lambda path, scope: ("cursor", "codex"),
        records={"codex": object(), "cursor": object()},
    )
    scan = NativeScan(detected=("codex",))

    items, _ = join([_layer(_apm("demo", f"{PROJECT}/.agents/skills/demo"))], scan, readers)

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

    (selected,) = select([item], targets=["copilot"], name=None)

    assert selected.state == "ok"
    assert [location.path for location in selected.locations] == [f"{PROJECT}/.github/skills/demo"]
    assert select([item], targets=["gemini"], name=None) == []


@pytest.mark.parametrize("name", ["DEMO", "acme/tools", "Tools"])
def test_name_matches_item_package_and_short_name_case_insensitively(name: str) -> None:
    item = _apm("demo", f"{PROJECT}/.agents/skills/demo")

    assert select([item], targets=None, name=name) == [item]
    assert select([item], targets=None, name="demos") == []


def _with_target(item: Item, harness: str) -> Item:
    location = item.locations[0]
    ref = HarnessRef(harness=harness, detected=True)
    return replace(item, locations=(replace(location, harnesses=(ref,)),))


def _order(items, rule) -> list[tuple[str | None, int | None]]:
    readers = _Readers(records={"gemini": SimpleNamespace(order_rules=(rule,) if rule else ())})
    ordered = apply_order(items, "gemini", readers, {"project": PROJECT, "user": HOME})
    return [
        (item.locations[0].harnesses[0].order, item.locations[0].harnesses[0].order_rank)
        for item in ordered
    ]


def _copies(user_content: str = "matches") -> list[Item]:
    return [
        _with_target(_native("x", f"{HOME}/.agents/skills/x", scope="user"), "gemini"),
        _with_target(_apm("x", f"{PROJECT}/.gemini/skills/x", content=user_content), "gemini"),
    ]


def test_order_ranks_observed_copies_by_the_documented_rule() -> None:
    rule = SimpleNamespace(
        kind="skill",
        ranking=(".gemini/skills", "~/.agents/skills"),
        ties="first",
        doc_url="https://example.invalid/skills",
    )

    assert _order(_copies(), rule) == [("lower", 2), ("higher", 1)]


def test_order_is_unknown_without_a_rule_and_coexist_when_documented() -> None:
    coexist = SimpleNamespace(kind="skill", ranking=(), ties="coexist", doc_url="")

    assert _order(_copies(), None) == [("unknown", None), ("unknown", None)]
    assert _order(_copies(), coexist) == [("coexist", None), ("coexist", None)]


def test_a_missing_copy_is_never_ranked() -> None:
    rule = SimpleNamespace(
        kind="skill", ranking=(".gemini/skills", "~/.agents/skills"), ties="first", doc_url=""
    )

    assert _order(_copies(user_content="missing"), rule)[1] == (None, None)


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
            "targets": ["codex"],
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
