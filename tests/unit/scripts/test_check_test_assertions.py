from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.component

RATCHET_TEST_SCOPE = "fixture"

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "check_test_assertions.py"
RULE_AQ001 = "AQ001_constant_assertion"
RULE_AQ002 = "AQ002_broad_pytest_raises"
RULE_AQ003 = "AQ003_unobserved_outcome"
RULE_AQ004 = "AQ004_patches_owner_it_imports"
RULE_AQ005 = "AQ005_global_patch_through_namespace"
RULE_AQ006 = "AQ006_e2e_not_driving_installed_cli"
EMPTY_RULES = {
    RULE_AQ001: {},
    RULE_AQ002: {},
    RULE_AQ003: {},
    RULE_AQ004: {},
    RULE_AQ005: {},
    RULE_AQ006: {},
}


def _run(root: Path, baseline: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--root",
            str(root),
            "--baseline",
            str(baseline),
            *extra,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _write_baseline(path: Path, rules: dict[str, dict[str, int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"schema_version": 1, "rules": {**EMPTY_RULES, **rules}},
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def _write_test(root: Path, source: str, name: str = "test_sample.py") -> Path:
    path = root / "tests" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    _track_tests(root)
    return path


def _track_tests(root: Path) -> None:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "tests"], check=True)


def test_aq001_new_constant_assertion_fails(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(root, "def test_sample():\n    assert True\n")
    baseline = root / "baseline.json"
    _write_baseline(baseline, EMPTY_RULES)

    result = _run(root, baseline)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "tests/test_sample.py:2" in result.stderr
    assert RULE_AQ001 in result.stderr
    assert "replace it with an assertion over observed output or state" in result.stderr


def test_aq002_new_broad_raises_fails(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(
        root,
        "import pytest\n"
        "def test_sample():\n"
        "    with pytest.raises(Exception, match='boom'):\n"
        "        raise Exception('boom')\n",
    )
    baseline = root / "baseline.json"
    _write_baseline(baseline, EMPTY_RULES)

    result = _run(root, baseline)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "tests/test_sample.py:3" in result.stderr
    assert RULE_AQ002 in result.stderr
    assert "assert the narrow exception type" in result.stderr


def test_specific_exception_raises_is_allowed(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(
        root,
        "import pytest\n"
        "def test_sample():\n"
        "    with pytest.raises(ValueError):\n"
        "        raise ValueError\n",
    )
    baseline = root / "baseline.json"
    _write_baseline(baseline, EMPTY_RULES)

    result = _run(root, baseline)

    assert result.returncode == 0


def test_numeric_constants_are_not_aq001(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(
        root,
        "def test_zero():\n    assert 0\ndef test_one():\n    assert 1\n",
    )
    baseline = root / "baseline.json"
    _write_baseline(baseline, EMPTY_RULES)

    result = _run(root, baseline)

    assert result.returncode == 0


def test_new_file_debt_fails_against_zero_default(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(root, "def test_sample():\n    assert None\n", "test_new_debt.py")
    baseline = root / "baseline.json"
    _write_baseline(baseline, EMPTY_RULES)

    result = _run(root, baseline)

    assert result.returncode == 1
    assert "tests/test_new_debt.py:2" in result.stderr


def test_reduction_is_reported_as_stale_info_not_failure(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(root, "def test_sample():\n    assert 1 == 1\n")
    baseline = root / "baseline.json"
    _write_baseline(baseline, {RULE_AQ001: {"tests/test_sample.py": 1}})

    result = _run(root, baseline)

    assert result.returncode == 0
    assert result.stderr == ""
    assert (
        f"[i] stale assertion-quality baseline entry: tests/test_sample.py: {RULE_AQ001} "
        "reduced to 0 from 1"
    ) in result.stdout
    assert "uv run --frozen python scripts/check_test_assertions.py --update-baseline" in (
        result.stdout
    )


_COMPONENT = "import pytest\n\npytestmark = pytest.mark.component\n\n"
_E2E = "import pytest\n\npytestmark = pytest.mark.e2e\n\n"


def test_aq003_component_test_without_observable_assertion_fails(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(
        root,
        _COMPONENT + "def test_mock_only(mocker):\n"
        "    client = mocker.Mock()\n"
        "    client.run()\n"
        "    client.run.assert_called_once_with()\n"
        "\n"
        "class TestUnittestStyle:\n"
        "    def test_return_value_only(self):\n"
        "        self.assertEqual(run(), 1)\n"
        "\n"
        "def test_observes_output(capsys, tmp_path):\n"
        "    out = capsys.readouterr().out\n"
        "    assert 'done' in out\n"
        "    assert (tmp_path / 'apm.lock.yaml').exists()\n",
    )
    baseline = root / "baseline.json"
    _write_baseline(baseline, {})

    result = _run(root, baseline)

    assert result.returncode == 1
    assert (
        f"{RULE_AQ003}: component/e2e test asserts no "
        "user-visible output, exit code or durable state (observed 2, allowed 0). Fix:"
    ) in result.stderr
    assert f"tests/test_sample.py:5, tests/test_sample.py:11: {RULE_AQ003}" in result.stderr
    assert "tests/test_sample.py:14" not in result.stderr


_WORLD = "from tests.integration._dependency_graph_world import World\n"
_SNAPSHOT = "from tests.integration._policy_scope_kit import tree_snapshot\n"


def test_aq003_credits_a_listed_read_helper_called_on_its_own_world(tmp_path: Path) -> None:
    """A listed READ helper observes: World.locked() on an instance the test binds from
    World, and an unrenamed imported kit reader, both count as asserted durable state."""
    root = tmp_path / "repo"
    _write_test(
        root,
        _COMPONENT + _WORLD + _SNAPSHOT + "\n"
        "def test_world_method(tmp_path, apm_binary_path):\n"
        "    world = World.create(tmp_path, apm_binary_path)\n"
        "    assert world.locked() == {}\n"
        "\n"
        "def test_world_parameter(world: World):\n"
        "    assert world.lock_bytes() == b''\n"
        "\n"
        "def test_kit_reader(tmp_path):\n"
        "    assert tree_snapshot(tmp_path) == {}\n"
        "\n"
        "def test_a_reader_the_test_imports_itself(tmp_path):\n"
        "    from apm_cli.utils.yaml_io import load_yaml\n"
        "    assert load_yaml(tmp_path / 'apm.yml') is None\n",
    )
    baseline = root / "baseline.json"
    _write_baseline(baseline, {})

    result = _run(root, baseline)

    assert result.returncode == 0, result.stderr
    assert RULE_AQ003 not in result.stderr


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "from unittest.mock import MagicMock\n" + _WORLD + "\ndef test_x():\n"
            "    world = MagicMock()\n    assert world.locked() == {}\n",
            id="mocked-world",
        ),
        pytest.param(
            "\ndef _locked():\n    return {}\n\ndef test_x():\n    assert _locked() == {}\n",
            id="module-local-helper",
        ),
        pytest.param(
            "from tests.integration._policy_scope_kit import tree_snapshot as snap\n"
            "\ndef test_x(tmp_path):\n    assert snap(tmp_path) == {}\n",
            id="renamed-import",
        ),
        pytest.param(
            _WORLD + "\ndef test_x(tmp_path, apm_binary_path):\n"
            "    world = World.create(tmp_path, apm_binary_path)\n"
            "    assert world.apm('install') is not None\n",
            id="a-command-call-is-not-a-read",
        ),
        pytest.param(
            _SNAPSHOT + "\ndef tree_snapshot(path):\n    return {}\n"
            "\ndef test_x(tmp_path):\n    assert tree_snapshot(tmp_path) == {}\n",
            id="shadowed-import",
        ),
        pytest.param(
            "\ndef _helper():\n" + "    " + _SNAPSHOT + "\ndef test_x(tmp_path):\n"
            "    assert tree_snapshot(tmp_path) == {}\n",
            id="import-inside-another-function",
        ),
        pytest.param(
            "from unittest.mock import MagicMock\n"
            + _WORLD
            + "\ndef test_x(tmp_path, apm_binary_path):\n"
            "    world = World.create(tmp_path, apm_binary_path)\n"
            "    world = MagicMock(locked=lambda: {})\n"
            "    assert world.locked() == {}\n",
            id="receiver-rebound-to-a-mock",
        ),
    ],
)
def test_aq003_never_credits_an_unlisted_or_unbound_read(tmp_path: Path, body: str) -> None:
    """Controls: a mocked World, a module-local helper, a renamed import and a command
    call (not a listed READ helper) observe nothing, so AQ003 still fails the test."""
    root = tmp_path / "repo"
    _write_test(root, _COMPONENT + body)
    baseline = root / "baseline.json"
    _write_baseline(baseline, {})

    result = _run(root, baseline)

    assert result.returncode == 1
    assert f"{RULE_AQ003}: component/e2e test asserts no" in result.stderr, result.stderr


def test_every_listed_read_helper_reads_on_disk_state() -> None:
    """The closed list is validated: each listed definition exists and observes."""
    from scripts.test_static_facts import READ_HELPERS, read_helper_problems

    assert all((REPO_ROOT / path).is_file() for path, _qualname in READ_HELPERS)
    assert read_helper_problems(REPO_ROOT) == []


def test_a_listed_helper_that_returns_a_constant_is_refused(tmp_path: Path) -> None:
    """Mutation control: an entry whose definition reads nothing, or does not exist, is
    reported, so the list can never credit a constant."""
    from scripts.test_static_facts import read_helper_problems

    kit = tmp_path / "tests" / "kit.py"
    kit.parent.mkdir(parents=True)
    kit.write_text(
        "class World:\n    def locked(self):\n        return {}\n\n"
        "def reads(path):\n    return path.read_text()\n\n"
        "def fixture_named(root):\n    snapshot = {}\n    return snapshot\n\n"
        "def nested_unused(path):\n"
        "    def inner():\n        return path.read_text()\n\n"
        "    return {}\n",
        encoding="utf-8",
    )
    names = ("World.locked", "reads", "gone", "fixture_named", "nested_unused")
    helpers = frozenset(("tests/kit.py", name) for name in names)

    problems = read_helper_problems(tmp_path, helpers)

    assert kit.is_file()
    assert problems == [
        "tests/kit.py::World.locked: reads no on-disk state or output",
        "tests/kit.py::fixture_named: reads no on-disk state or output",
        "tests/kit.py::gone: no such definition",
        "tests/kit.py::nested_unused: reads no on-disk state or output",
    ]


def test_a_delegation_is_validated_by_binding_not_by_name(tmp_path: Path) -> None:
    """Mutation control: World.locked calling a module-level lock() that returns a
    constant is refused, although a genuine World.lock reader of the same name is listed."""
    from scripts.test_static_facts import read_helper_problems

    kit = tmp_path / "tests" / "kit.py"
    kit.parent.mkdir(parents=True)
    kit.write_text(
        "def lock():\n    return {}\n\n"
        "class World:\n"
        "    def lock(self):\n        return self.path.read_text()\n\n"
        "    def locked(self):\n        return lock()\n\n"
        "    def entries(self):\n        return self.lock()\n",
        encoding="utf-8",
    )
    helpers = frozenset(
        {
            ("tests/kit.py", "World.lock"),
            ("tests/kit.py", "World.locked"),
            ("tests/kit.py", "World.entries"),
        }
    )

    problems = read_helper_problems(tmp_path, helpers)

    assert kit.is_file()
    assert problems == ["tests/kit.py::World.locked: reads no on-disk state or output"]


def test_aq004_patching_a_symbol_defined_in_the_imported_owner_fails(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    owner = root / "src" / "apm_cli" / "owner.py"
    owner.parent.mkdir(parents=True)
    owner.write_text(
        "import requests\n\ndef fetch():\n    return 1\n\ndef run():\n    return fetch()\n",
        encoding="utf-8",
    )
    _write_test(
        root,
        "from unittest.mock import patch\n\n"
        "from apm_cli.owner import run\n\n"
        "def test_self_mock():\n"
        "    with patch('apm_cli.owner.fetch', return_value=2):\n"
        "        assert run() == 2\n\n"
        "def test_collaborator():\n"
        "    with patch('apm_cli.owner.requests'):\n"
        "        assert run() == 1\n",
    )
    baseline = root / "baseline.json"
    _write_baseline(baseline, {})

    result = _run(root, baseline)

    assert result.returncode == 1
    assert (
        f"[x] tests/test_sample.py:6: {RULE_AQ004}: test patches a symbol defined in an "
        "owner module it imports (observed 1, allowed 0). Fix: exercise the real owner"
    ) in result.stderr


def test_aq006_e2e_module_using_cli_runner_fails(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(
        root,
        _E2E + "from click.testing import CliRunner\n\n"
        "def test_in_process():\n"
        "    result = CliRunner().invoke(None)\n"
        "    assert result.exit_code == 0\n",
    )
    _write_test(
        root,
        _E2E + "def test_installed(apm_binary):\n"
        "    import subprocess\n"
        "    result = subprocess.run([apm_binary, '--version'], check=False)\n"
        "    assert result.returncode == 0\n",
        "test_driving.py",
    )
    baseline = root / "baseline.json"
    _write_baseline(baseline, {})

    result = _run(root, baseline)

    assert result.returncode == 1
    assert (
        f"[x] tests/test_sample.py:1, tests/test_sample.py:1: {RULE_AQ006}: e2e module does "
        "not drive the installed CLI only (observed 2, allowed 0). Fix: run the installed apm"
    ) in result.stderr
    assert "test_driving.py" not in result.stderr


def test_aq006_lifecycle_world_fixture_drives_the_installed_cli(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(
        root,
        _E2E + "def test_world(lifecycle_world):\n"
        "    lock = lifecycle_world.project / 'apm.lock.yaml'\n"
        "    assert not lock.exists()\n",
    )
    _write_test(
        root,
        _E2E + "def test_nothing(tmp_path):\n    assert not (tmp_path / 'x').exists()\n",
        "test_no_driver.py",
    )
    baseline = root / "baseline.json"
    _write_baseline(baseline, {})

    result = _run(root, baseline)

    assert "tests/test_sample.py:1" not in result.stderr
    assert f"tests/test_no_driver.py:1: {RULE_AQ006}" in result.stderr


def test_aq006_team_world_drives_the_installed_cli_but_never_excuses_cli_runner(
    tmp_path: Path,
) -> None:
    """TeamWorld runs every developer command through tests/lifecycle/driver.py, so it
    counts as a driver; an in-process CliRunner beside it is still flagged."""
    root = tmp_path / "repo"
    _write_test(
        root,
        _E2E + "from tests.lifecycle.team_world import TeamWorld\n\n"
        "def test_team(tmp_path):\n"
        "    result = TeamWorld(tmp_path).dev('ana').apm('install')\n"
        "    assert result.returncode == 0\n",
    )
    _write_test(
        root,
        _E2E + "from click.testing import CliRunner\n"
        "from tests.lifecycle.team_world import TeamWorld\n\n"
        "def test_shortcut(tmp_path):\n"
        "    TeamWorld(tmp_path)\n"
        "    result = CliRunner().invoke(None)\n"
        "    assert result.exit_code == 0\n",
        "test_team_shortcut.py",
    )
    baseline = root / "baseline.json"
    _write_baseline(baseline, {})

    result = _run(root, baseline)

    assert "tests/test_sample.py:1" not in result.stderr
    assert result.returncode != 0, result.stderr
    assert f"tests/test_team_shortcut.py:1: {RULE_AQ006}" in result.stderr


def test_update_refuses_growth_without_writing(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(root, "def test_sample():\n    assert False\n")
    baseline = root / "baseline.json"
    _write_baseline(baseline, EMPTY_RULES)
    before = baseline.read_bytes()

    result = _run(root, baseline, "--update-baseline")

    assert result.returncode == 1
    assert "refusing to update assertion baseline with new debt" in result.stderr
    assert baseline.read_bytes() == before


def test_update_refuses_existing_count_growth_without_writing(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    _write_test(
        root,
        "def test_first():\n    assert True\ndef test_second():\n    assert False\n",
    )
    _track_tests(root)
    baseline = root / "baseline.json"
    _write_baseline(
        baseline,
        {
            RULE_AQ001: {"tests/test_sample.py": 1},
            RULE_AQ002: {},
        },
    )
    before = baseline.read_bytes()

    result = _run(root, baseline, "--update-baseline")

    assert result.returncode == 1
    assert "observed 2, allowed 1" in result.stderr
    assert "refusing to update assertion baseline with new debt" in result.stderr
    assert baseline.read_bytes() == before


def test_tracked_symlink_inside_root_fails_closed(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    target = _write_test(root, "def test_sample():\n    assert True\n", "fixture.py")
    link = root / "tests" / "test_link.py"
    try:
        link.symlink_to(target.name)
    except OSError as error:
        pytest.skip(f"symlink creation unavailable: {error}")
    _track_tests(root)
    baseline = root / "baseline.json"
    _write_baseline(baseline, EMPTY_RULES)

    result = _run(root, baseline)

    assert result.returncode == 2
    assert "tracked Python path is a symlink: tests/test_link.py" in result.stderr


def test_symlink_outside_root_fails_containment_check(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    tests = root / "tests"
    tests.mkdir(parents=True)
    outside = tmp_path / "outside.py"
    outside.write_text("def test_sample():\n    assert True\n", encoding="utf-8")
    link = tests / "test_escape.py"
    try:
        link.symlink_to(outside)
    except OSError as error:
        pytest.skip(f"symlink creation unavailable: {error}")
    _track_tests(root)
    baseline = root / "baseline.json"
    _write_baseline(baseline, EMPTY_RULES)

    result = _run(root, baseline)

    assert result.returncode == 2
    assert "tracked Python path resolves outside repository" in result.stderr


def test_update_writes_reduced_canonical_baseline(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(root, "def test_sample():\n    assert 1 == 1\n")
    baseline = root / "baseline.json"
    _write_baseline(
        baseline,
        {
            RULE_AQ001: {"tests/test_sample.py": 1},
            RULE_AQ002: {},
        },
    )
    expected = (
        json.dumps(
            {"schema_version": 1, "rules": EMPTY_RULES},
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode()

    result = _run(root, baseline, "--update-baseline")

    assert result.returncode == 0
    assert (
        "[+] updated assertion-quality baseline: removed 1 resolved occurrence(s)" in result.stdout
    )
    assert baseline.read_bytes() == expected


def test_malformed_baseline_fails_closed(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(root, "def test_sample():\n    assert 1 == 1\n")
    baseline = root / "baseline.json"
    baseline.write_text("{not-json", encoding="utf-8")

    result = _run(root, baseline)

    assert result.returncode == 2
    assert result.stdout == ""
    assert "[x]" in result.stderr


def test_structurally_invalid_baseline_fails_closed(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(root, "def test_sample():\n    assert 1 == 1\n")
    baseline = root / "baseline.json"
    invalid_payloads = [
        {"schema_version": 2, "rules": EMPTY_RULES},
        {"schema_version": 1, "rules": {RULE_AQ001: {}}},
        {
            "schema_version": 1,
            "rules": {RULE_AQ001: {"tests/test_sample.py": -1}, RULE_AQ002: {}},
        },
        {
            "schema_version": 1,
            "rules": {
                RULE_AQ001: {"tests/test_sample.py": "1"},
                RULE_AQ002: {},
            },
        },
    ]

    for payload in invalid_payloads:
        baseline.write_text(json.dumps(payload), encoding="utf-8")
        result = _run(root, baseline)
        assert result.returncode == 2
        assert result.stdout == ""
        assert "[x]" in result.stderr


def test_provisional_baseline_requires_explicit_allow(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_test(root, "def test_sample():\n    assert 1 == 1\n")
    baseline = root / "baseline.json"
    baseline.write_text(
        json.dumps(
            {
                "provisional": {
                    "basis_commit": "abc123",
                    "required_follow_up": "remeasure",
                },
                "rules": EMPTY_RULES,
                "schema_version": 1,
            }
        ),
        encoding="utf-8",
    )

    final = _run(root, baseline)
    provisional = _run(root, baseline, "--allow-provisional")
    payload = json.loads(baseline.read_text(encoding="utf-8"))
    del payload["provisional"]
    baseline.write_text(json.dumps(payload), encoding="utf-8")
    finalized = _run(root, baseline)

    assert final.returncode == 2
    assert "provisional baseline is not allowed in final mode" in final.stderr
    assert provisional.returncode == 0
    assert provisional.stderr == ""
    assert finalized.returncode == 0
    assert finalized.stderr == ""


def _write_project_module(root: Path, dotted: str) -> None:
    path = root / "src" / Path(*dotted.split("."))
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.parent / "__init__.py").write_text("", encoding="utf-8")
    path.with_suffix(".py").write_text("import os\nimport time\n", encoding="utf-8")


@pytest.mark.parametrize(
    "call",
    [
        'patch("pkg.retry.time.sleep")',
        'mock.patch("pkg.retry.subprocess.run", return_value=None)',
        'patch.dict("pkg.retry.os.environ", {"A": "1"})',
        'monkeypatch.setattr("pkg.retry.sys.platform", "win32")',
        'patch(target="pkg.retry.os.path.exists")',
    ],
)
def test_aq005_global_patch_through_project_namespace_fails(tmp_path: Path, call: str) -> None:
    root = tmp_path / "repo"
    _write_project_module(root, "pkg.retry")
    _write_test(root, f"def test_sample(monkeypatch):\n    {call}\n")
    baseline = root / "baseline.json"
    _write_baseline(baseline, EMPTY_RULES)

    result = _run(root, baseline)

    assert result.returncode == 1
    assert result.stdout == ""
    assert f"tests/test_sample.py:2: {RULE_AQ005}" in result.stderr
    assert "patch an owner seam, or the stdlib target itself" in result.stderr


@pytest.mark.parametrize(
    "call",
    [
        'patch("time.sleep")',
        'patch("pkg.retry._backoff_sleep")',
        'patch("pkg.types.Kind")',
        'patch("pkg.retry.requests.get")',
        'patch.object(retry.time, "sleep")',
    ],
)
def test_aq005_allows_direct_seam_and_shadowing_targets(tmp_path: Path, call: str) -> None:
    root = tmp_path / "repo"
    _write_project_module(root, "pkg.retry")
    _write_project_module(root, "pkg.types")
    _write_test(root, f"def test_sample():\n    {call}\n")
    baseline = root / "baseline.json"
    _write_baseline(baseline, EMPTY_RULES)

    result = _run(root, baseline)

    assert result.returncode == 0, result.stderr
    assert "AQ005=0" in result.stdout
