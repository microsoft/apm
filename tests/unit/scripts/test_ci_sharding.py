"""Duration-weighted, affinity-preserving CI sharding."""

from __future__ import annotations

import itertools
import json
from collections import Counter
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from scripts import ci_sharding

pytestmark = pytest.mark.unit


def _item(nodeid: str, *marks: pytest.MarkDecorator) -> pytest.Item:
    item = MagicMock(spec=pytest.Item)
    item.nodeid = nodeid
    item.iter_markers.return_value = [mark.mark for mark in marks]
    item.__str__.return_value = nodeid
    return item


def _ids(items: object) -> list[str]:
    return [item.nodeid for item in items]  # type: ignore[attr-defined]


def test_partition_keeps_groups_whole_and_every_node_once() -> None:
    grouped = [_item(f"g{index}", pytest.mark.xdist_group("home")) for index in range(5)]
    singles = [_item(f"s{index:02}") for index in range(30)]
    items = singles[:10] + grouped + singles[10:]

    result = ci_sharding.partition(items, 4)

    assert Counter(_ids(node for shard in result.shards for node in shard)) == Counter(_ids(items))
    owners = [
        index for index, shard in enumerate(result.shards) if set(_ids(grouped)) & set(_ids(shard))
    ]
    assert len(owners) == 1
    assert set(_ids(grouped)) <= set(_ids(result.shards[owners[0]]))
    for shard in result.shards:
        assert list(shard) == [item for item in items if item in shard]


def test_composite_group_names_match_xdist_labels() -> None:
    first = _item("a", pytest.mark.xdist_group("home"), pytest.mark.xdist_group(name="env"))
    second = _item("b", pytest.mark.xdist_group("env_home"))
    third = _item("c", pytest.mark.xdist_group("home"), pytest.mark.xdist_group("env"))

    result = ci_sharding.partition([first, second, third, _item("d"), _item("e")], 2)

    assert any(set(_ids(shard)) >= {"a", "b", "c"} for shard in result.shards)


def test_modules_stay_whole_unless_too_heavy_for_one_shard() -> None:
    light = [_item(f"tests/test_light_{m}.py::t{i}") for m in range(6) for i in range(5)]
    heavy = [_item(f"tests/test_heavy.py::t{i}") for i in range(40)]

    result = ci_sharding.partition(light + heavy, 2)

    for module in range(6):
        prefix = f"tests/test_light_{module}.py::"
        owners = [
            shard for shard in result.shards if any(i.nodeid.startswith(prefix) for i in shard)
        ]
        assert len(owners) == 1, prefix
    # 40 heavy tests over an 8.75-test limit: five contiguous chunks of eight.
    runs = 0
    for shard in result.shards:
        indexes = [heavy.index(i) for i in shard if i.nodeid.startswith("tests/test_heavy.py")]
        runs += sum(1 for a, b in itertools.pairwise([-2, *indexes]) if b != a + 1)
    assert runs <= 5
    assert all(any(i.nodeid.startswith("tests/test_heavy.py") for i in s) for s in result.shards)
    sizes = sorted(len(shard) for shard in result.shards)
    assert sum(sizes) == 70 and sizes[1] - sizes[0] <= 8


def test_durations_balance_shards_within_target_ratio() -> None:
    items = [_item(f"t{index:03}") for index in range(200)]
    durations = {f"t{index:03}": float(1 + (index * 37) % 23) for index in range(200)}

    seconds = ci_sharding.partition(items, 6, durations).seconds

    assert max(seconds) / min(seconds) < 1.05


def test_unknown_nodes_weigh_the_mean_known_duration() -> None:
    items = [_item("known-a"), _item("known-b"), _item("new")]

    weights = ci_sharding.item_weights(items, {"known-a": 2.0, "known-b": 4.0})

    assert weights == {"known-a": 2.0, "known-b": 4.0, "new": 3.0}
    assert ci_sharding.item_weights(items, {}) == {"known-a": 1.0, "known-b": 1.0, "new": 1.0}


def test_long_group_is_weighted_by_its_members() -> None:
    grouped = [_item(f"g{index}", pytest.mark.xdist_group("slow")) for index in range(4)]
    singles = [_item(f"s{index}") for index in range(4)]
    durations = {
        **{f"g{index}": 10.0 for index in range(4)},
        **{f"s{index}": 10.0 for index in range(4)},
    }

    result = ci_sharding.partition(grouped + singles, 2, durations)

    assert sorted(result.seconds) == [40.0, 40.0]


@pytest.mark.parametrize("count", [0, -1])
def test_invalid_shard_count_fails_closed(count: int) -> None:
    with pytest.raises(pytest.UsageError, match="at least 1"):
        ci_sharding.partition([_item("a")], count)


def test_more_shards_than_units_fails_closed() -> None:
    items = [_item(node, pytest.mark.xdist_group("one")) for node in "abc"]
    with pytest.raises(pytest.UsageError, match="nonempty"):
        ci_sharding.partition(items, 2)


def test_duplicate_node_ids_fail_closed() -> None:
    with pytest.raises(pytest.UsageError, match="Duplicate"):
        ci_sharding.partition([_item("a"), _item("a")], 1)


def test_plan_picks_smallest_count_meeting_target() -> None:
    items = [_item(f"t{index:03}") for index in range(100)]
    durations = {f"t{index:03}": 24.0 for index in range(100)}

    plan = ci_sharding.plan_shard_count(
        items, durations, target_seconds=150.0, workers=4, max_shards=8
    )

    # 2400 s of work / (150 s x 4 workers) = 4 shards of 600 s, i.e. 150 s wall.
    assert plan["shard_count"] == 4
    assert plan["shards"] == [1, 2, 3, 4]
    assert plan["known_durations"] == 100


def test_plan_grows_past_a_long_unit_and_respects_the_cap() -> None:
    grouped = [_item(f"g{index}", pytest.mark.xdist_group("long")) for index in range(3)]
    singles = [_item(f"s{index:02}") for index in range(40)]
    durations = {
        **{f"g{index}": 100.0 for index in range(3)},
        **{f"s{index:02}": 30.0 for index in range(40)},
    }

    capped = ci_sharding.plan_shard_count(
        grouped + singles, durations, target_seconds=200.0, workers=4, max_shards=3
    )

    assert capped["shard_count"] == 3
    assert capped["largest_unit_seconds"] == 300.0


def test_load_durations_ignores_missing_and_malformed_files(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"a": 1, "b": "x", "c": -1, "d": 2.5}), encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2]", encoding="utf-8")

    assert ci_sharding.load_durations(good) == {"a": 1.0, "d": 2.5}
    assert ci_sharding.load_durations(bad) == {}
    assert ci_sharding.load_durations(tmp_path / "missing.json") == {}
    assert ci_sharding.load_durations(None) == {}


def test_merge_time_durations_replace_whole_measured_modules() -> None:
    nightly = {
        "tests/integration/test_a.py::t1": 1.0,
        "tests/integration/test_a.py::t2": 2.0,
        "tests/integration/test_architecture_x.py::t": 4.0,
        "tests/integration/test_b.py": 5.0,
    }
    measured = {"tests/integration/test_a.py::t1": 9.0, "tests/integration/test_c.py::t": 3.0}

    assert ci_sharding.merge_time_durations(nightly, measured) == {
        "tests/integration/test_a.py::t1": 9.0,
        "tests/integration/test_architecture_x.py::t": 12.0,
        "tests/integration/test_b.py": 5.0,
        "tests/integration/test_c.py::t": 3.0,
    }


def _config(**options: object) -> MagicMock:
    config = MagicMock(
        spec=pytest.Config,
        hook=MagicMock(spec=["pytest_deselected"]),
        pluginmanager=MagicMock(spec=["get_plugin"]),
    )
    config.getoption.side_effect = lambda name, **kwargs: options.get(name, kwargs.get("default"))
    config.pluginmanager.get_plugin.return_value = None
    return config


@pytest.mark.parametrize("index", [1, 2, 3])
def test_hook_selects_one_shard_and_reports_the_complement(index: int) -> None:
    items = [_item(node) for node in "abcdefg"]
    expected = ci_sharding.partition(list(items), 3).shards[index - 1]
    config = _config(shard_count=3, shard_index=index)

    ci_sharding.pytest_collection_modifyitems(config, items)

    assert items == list(expected)
    (call,) = config.hook.pytest_deselected.call_args_list
    assert set(_ids(call.kwargs["items"])) == set("abcdefg") - set(_ids(expected))


def test_hook_writes_a_plan_without_deselecting(tmp_path: Path) -> None:
    items = [_item(node) for node in "abcd"]
    out = tmp_path / "plan.json"
    config = _config(
        shard_plan_out=str(out), shard_target_seconds=1.0, shard_workers=1, shard_max=8
    )

    ci_sharding.pytest_collection_modifyitems(config, items)

    assert json.loads(out.read_text(encoding="utf-8"))["shard_count"] == 4
    assert _ids(items) == list("abcd")
    config.hook.pytest_deselected.assert_not_called()


def test_hook_writes_collected_xdist_groups(tmp_path: Path) -> None:
    out = tmp_path / "groups.json"
    items = [
        _item("grouped", pytest.mark.xdist_group("home"), pytest.mark.xdist_group(name="env")),
        _item("plain"),
    ]

    ci_sharding.pytest_collection_modifyitems(_config(shard_group_inventory_out=str(out)), items)

    assert json.loads(out.read_text(encoding="utf-8")) == {"grouped": "env_home"}
    assert _ids(items) == ["grouped", "plain"]


def test_hook_is_inert_without_shard_options() -> None:
    items = [_item("only")]
    config = _config()

    ci_sharding.pytest_collection_modifyitems(config, items)

    assert _ids(items) == ["only"]
    config.hook.pytest_deselected.assert_not_called()


@pytest.mark.parametrize(
    "options",
    [
        {"shard_count": 2},
        {"shard_index": 1},
        {"shard_count": 2, "shard_index": 3},
        {"shard_count": 2, "shard_index": 0},
        {"shard_count": 2, "shard_index": 1, "splits": 2},
    ],
)
def test_hook_rejects_incomplete_or_conflicting_selectors(options: dict[str, int]) -> None:
    with pytest.raises(pytest.UsageError):
        ci_sharding.pytest_collection_modifyitems(_config(**options), [_item("a"), _item("b")])


def _report(nodeid: str, duration: float) -> MagicMock:
    return MagicMock(spec=pytest.TestReport, nodeid=nodeid, duration=duration)


def test_duration_recorder_sums_phases_and_writes_sorted_json(tmp_path: Path) -> None:
    out = tmp_path / "durations.json"
    recorder = ci_sharding.DurationRecorder(str(out))
    for nodeid, duration in (("b", 1.0), ("a", 0.25), ("b", 0.5), ("a", -1.0)):
        recorder.pytest_runtest_logreport(_report(nodeid, duration))

    recorder.pytest_sessionfinish()

    assert json.loads(out.read_text(encoding="utf-8")) == {"a": 0.25, "b": 1.5}
    assert ci_sharding.load_durations(out) == {"a": 0.25, "b": 1.5}


@pytest.mark.parametrize(("is_worker", "registered"), [(False, True), (True, False)])
def test_duration_recorder_registers_only_on_the_controller(
    is_worker: bool, registered: bool, tmp_path: Path
) -> None:
    config = _config(shard_store_durations=str(tmp_path / "d.json"))
    config.pluginmanager = MagicMock(spec=["register"])
    if is_worker:
        config.workerinput = {}
    else:
        del config.workerinput

    ci_sharding.pytest_configure(config)

    assert config.pluginmanager.register.called is registered


def test_module_totals_spread_over_tests_without_own_entries() -> None:
    items = [_item("tests/a.py::slow"), _item("tests/a.py::x"), _item("tests/a.py::y")]
    items.append(_item("tests/b.py::z"))

    weights = ci_sharding.item_weights(items, {"tests/a.py::slow": 5.0, "tests/a.py": 1.0})

    assert weights["tests/a.py::slow"] == 5.0
    assert weights["tests/a.py::x"] == weights["tests/a.py::y"] == 0.5
    assert weights["tests/b.py::z"] == pytest.approx(6.0 / 3)


def test_compaction_keeps_slow_tests_and_folds_the_rest(tmp_path: Path) -> None:
    durations = {"tests/a.py::slow": 2.0, "tests/a.py::x": 0.1, "tests/a.py::y": 0.2}
    assert ci_sharding.compact_durations(durations) == {"tests/a.py": 0.3, "tests/a.py::slow": 2.0}

    first, second, out = tmp_path / "1.json", tmp_path / "2.json", tmp_path / "out.json"
    first.write_text(json.dumps({"tests/a.py::slow": 2.0}), encoding="utf-8")
    second.write_text(json.dumps({"tests/b.py::q": 0.1}), encoding="utf-8")
    assert ci_sharding.main(["compact", str(out), str(first), str(second)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {
        "tests/a.py::slow": 2.0,
        "tests/b.py": 0.1,
    }
    assert ci_sharding.main(["merge"]) == 2


def test_grouped_durations_match_with_or_without_the_xdist_suffix() -> None:
    """The planner collects without xdist; shards collect with ``@<group>`` IDs."""
    group = pytest.mark.xdist_group(name="g")
    durations = {"tests/a.py::slow@g": 100.0, "tests/a.py::fast": 1.0}
    plain = [_item("tests/a.py::slow", group), _item("tests/a.py::fast")]
    suffixed = [_item("tests/a.py::slow@g", group), _item("tests/a.py::fast")]

    assert ci_sharding.item_weights(plain, durations)["tests/a.py::slow"] == 100.0
    assert ci_sharding.item_weights(suffixed, durations)["tests/a.py::slow@g"] == 100.0
    unsuffixed = {"tests/a.py::slow": 7.0}
    assert ci_sharding.item_weights(suffixed, unsuffixed)["tests/a.py::slow@g"] == 7.0


def _tree(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("expression", "required"),
    [
        (None, ()),
        ("windows_compat", ("windows_compat",)),
        ("lifecycle_smoke and not lifecycle_merge_group", ("lifecycle_smoke",)),
        ("not live and not requires_github_token", ()),
        ("lifecycle_smoke or windows_compat", ()),
        ("(a and b)", ()),
    ],
)
def test_required_markers_only_trusts_plain_conjunctions(
    expression: str | None, required: tuple[str, ...]
) -> None:
    assert ci_sharding.required_markers(expression) == required


def test_shard_files_are_disjoint_complete_and_skip_unmarked_modules(tmp_path: Path) -> None:
    _tree(
        tmp_path,
        {
            "tests/a/test_marked.py": "import pytest\npytestmark = pytest.mark.smoke\n",
            "tests/a/test_other.py": "def test_x(): pass\n",
            "tests/b/test_marked_too.py": "@pytest.mark.smoke\ndef test_y(): pass\n",
            "tests/b/helper.py": "smoke = 1\n",
            "tests/.hidden/test_marked.py": "smoke\n",
            "tests/c/test_g1.py": 'smoke\n@pytest.mark.xdist_group(name="home")\n',
            "tests/c/test_g2.py": 'smoke\n@pytest.mark.xdist_group("home")\n',
        },
    )
    plan = ci_sharding.shard_test_files(["tests"], "smoke and not slow", 2, {}, tmp_path)

    listed = [path for shard in plan.shards for path in shard]
    assert sorted(listed) == [
        "tests/a/test_marked.py",
        "tests/b/test_marked_too.py",
        "tests/c/test_g1.py",
        "tests/c/test_g2.py",
    ]
    assert all(plan.shards)
    # Modules that share an xdist group run on one shard.
    assert any({"tests/c/test_g1.py", "tests/c/test_g2.py"} <= set(shard) for shard in plan.shards)


def test_heavy_module_runs_as_top_level_node_ids(tmp_path: Path) -> None:
    heavy = "def test_a(): pass\n\nclass TestB:\n    def test_c(self): pass\n"
    _tree(tmp_path, {"tests/test_heavy.py": heavy, "tests/test_light.py": "def test_d(): pass\n"})
    durations = {
        "tests/test_heavy.py::test_a[1]": 50.0,
        "tests/test_heavy.py::TestB::test_c": 40.0,
        "tests/test_light.py::test_d": 10.0,
    }
    plan = ci_sharding.shard_test_files(["tests"], None, 2, durations, tmp_path)

    assert sorted(entry for shard in plan.shards for entry in shard) == [
        "tests/test_heavy.py::TestB",
        "tests/test_heavy.py::test_a",
        "tests/test_light.py",
    ]
    assert sorted(plan.seconds) == [50.0, 50.0]


def test_files_mode_writes_one_shard_argfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tree(tmp_path, {"tests/test_a.py": "", "tests/test_b.py": ""})
    monkeypatch.chdir(tmp_path)
    shards = [
        ci_sharding.main(
            [
                "files",
                "--shard-count",
                "2",
                "--shard-index",
                str(index),
                "--out",
                f"{index}.txt",
                "tests",
            ]
        )
        for index in (1, 2)
    ]
    listed = [(tmp_path / f"{index}.txt").read_text(encoding="utf-8").split() for index in (1, 2)]

    assert shards == [0, 0]
    assert sorted(listed) == [["tests/test_a.py"], ["tests/test_b.py"]]
    assert (
        ci_sharding.main(
            ["files", "--shard-count", "3", "--shard-index", "1", "--out", "x", "tests"]
        )
        == 2
    )


def test_projected_wall_is_the_pole_plus_the_rest_over_the_parallelism() -> None:
    assert ci_sharding.projected_wall(1600.0, 0.0, 4) == 400.0
    assert ci_sharding.projected_wall(1819.0, 389.0, 4) == 389.0 + 1430.0 / 4
    assert ci_sharding.projected_wall(300.0, 400.0, 4) == 300.0  # a pole is part of the work
    assert ci_sharding.projected_wall(2116.0, 29.0, 2.72) == 29.0 + 2087.0 / 2.72


def test_calibration_takes_the_slowest_measured_shard(tmp_path: Path) -> None:
    """Every recorded shard is projected at or above its own measured wall."""
    seed = tmp_path / "walls.json"
    shards = [
        {"serial": 2116.0, "pole": 29.0, "pytest": 797.5, "job": 856.0},
        {"serial": 1934.0, "pole": 90.0, "pytest": 430.7, "job": 468.0},
    ]
    seed.write_text(json.dumps({"runs": [{"shards": shards}]}), encoding="utf-8")

    parallelism, overhead = ci_sharding.lifecycle_calibration(seed)

    assert parallelism == (2116.0 - 29.0) / (797.5 - 29.0)
    assert overhead == 856.0 - 797.5
    for shard in shards:
        projected = ci_sharding.projected_wall(shard["serial"], shard["pole"], parallelism)
        assert projected >= shard["pytest"] - 1e-9


def test_a_long_serial_node_forces_its_shard_light(tmp_path: Path) -> None:
    """A 400 s node holds one worker: its shard takes no other work while the rest
    balances on the other shard, so no shard projects past the pole (#5670 R-G2)."""
    files = {"tests/test_pole.py": "def test_spine(): pass\n"}
    durations = {"tests/test_pole.py::test_spine": 400.0}
    for index in range(12):
        files[f"tests/test_m{index:02}.py"] = "def test_x(): pass\n"
        durations[f"tests/test_m{index:02}.py::test_x"] = 100.0
    _tree(tmp_path, files)

    plan = ci_sharding.shard_test_files(["tests"], None, 2, durations, tmp_path)

    pole_shard = next(shard for shard in plan.shards if "tests/test_pole.py" in shard)
    assert pole_shard == ("tests/test_pole.py",)
    assert max(plan.walls) == 400.0
    assert sorted(plan.poles) == [100.0, 400.0]


def test_a_folded_module_total_is_not_a_serial_pole(tmp_path: Path) -> None:
    """A module-only key folds many short tests (compact_durations): 400 x 0.3 s plus
    one 0.8 s test projects a 0.8 s pole, not a 120.8 s one (#5670 review)."""
    _tree(
        tmp_path,
        {
            "tests/test_agg.py": "def test_slow(): pass\n",
            "tests/test_other.py": "def test_x(): pass\n",
        },
    )
    durations = {
        "tests/test_agg.py": 120.0,
        "tests/test_agg.py::test_slow": 0.8,
        "tests/test_other.py::test_x": 10.0,
    }

    plan = ci_sharding.shard_test_files(["tests"], None, 2, durations, tmp_path)

    agg = next(index for index, shard in enumerate(plan.shards) if "tests/test_agg.py" in shard)
    assert plan.poles[agg] == 0.8


def test_an_unmeasured_split_test_keeps_its_whole_weight_as_its_pole(tmp_path: Path) -> None:
    """A 1000 s unmeasured module split into its two functions gives each a 500 s
    indivisible pole, not 250 s (the test count is divided once) (#5670 review)."""
    files = {"tests/test_new.py": "def test_a(): pass\n\ndef test_b(): pass\n"}
    durations: dict[str, float] = {}
    for module in ("k1", "k2"):
        files[f"tests/test_{module}.py"] = "".join(
            f"def test_{index}(): pass\n\n" for index in range(10)
        )
        for index in range(10):
            durations[f"tests/test_{module}.py::test_{index}"] = 100.0
    _tree(tmp_path, files)

    plan = ci_sharding.shard_test_files(["tests"], None, 2, durations, tmp_path)

    assert "tests/test_new.py::test_a" in plan.shards[0] + plan.shards[1]
    assert max(plan.poles) == 500.0


def test_the_full_run_linter_group_never_shares_a_shard_with_an_architecture_suite() -> None:
    """#6505: the full-run group's subprocess timed out beside other architecture work."""
    entrypoint = "tests/integration/test_architecture_linter_entrypoint.py"
    group = 'pytestmark = pytest.mark.xdist_group(name="architecture_linter_full_run")\n'
    sources = {
        entrypoint: f"import pytest\n\n{group}def test_run():\n    pass\n",
        "tests/integration/test_architecture_owner_rule_mutations.py": "def test_m():\n    pass\n",
        "tests/integration/test_install.py": "def test_i():\n    pass\n",
        "tests/integration/test_update.py": "def test_u():\n    pass\n",
    }
    durations = {
        entrypoint: 100.0,
        "tests/integration/test_architecture_owner_rule_mutations.py": 100.0,
        "tests/integration/test_install.py": 300.0,
        "tests/integration/test_update.py": 120.0,
    }

    plan = ci_sharding.partition_modules(sources, 2, durations)

    full_run = next(shard for shard in plan.shards if entrypoint in shard)
    assert [m for m in full_run if m.startswith("tests/integration/test_architecture")] == [
        entrypoint
    ]


def test_the_full_run_linter_group_keeps_a_shard_when_architecture_suites_are_heavier() -> None:
    """Two heavier architecture suites share a shard rather than join the full-run group."""
    entrypoint = "tests/integration/test_architecture_linter_entrypoint.py"
    group = 'pytestmark = pytest.mark.xdist_group(name="architecture_linter_full_run")\n'
    sources = {
        entrypoint: f"import pytest\n\n{group}def test_run():\n    pass\n",
        "tests/integration/test_architecture_a.py": "def test_a():\n    pass\n",
        "tests/integration/test_architecture_b.py": "def test_b():\n    pass\n",
    }
    durations = {
        entrypoint: 100.0,
        "tests/integration/test_architecture_a.py": 300.0,
        "tests/integration/test_architecture_b.py": 300.0,
    }

    plan = ci_sharding.partition_modules(sources, 2, durations)

    assert (entrypoint,) in plan.shards
