"""apm list laws: properties of the command, not of a harness (#5754; #5745 P1, P2, P4).

PROMISE: P-LAW-list.read_only -- apm list, with any flag combination, changes no
file and never creates the APM home (source: tests/fixtures/lifecycle_bug_ledger/
property_catalog/list.read_only.json).

One world per law, on a target drawn from the registry (``harness_contract.
applicable``), never named. Every oracle compares parsed values (rule S137):
exit codes, ``list_oracle`` views of the JSON document and of the text table,
and the byte-identical durable tree. Absence checks scan exact tokens.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.lifecycle import harness_contract, list_oracle
from tests.lifecycle.scenarios._list_kit import Scene, _installed, _tree
from tests.lifecycle.world import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-list.read_only",
        "P-LAW-list.exit_contract",
        "P-LAW-list.audit_is_the_gate",
        "P-LAW-list.json_contract",
        "P-LAW-list.text_json_agree",
        "P-LAW-list.honesty_vocabulary",
        "P-LAW-list.extra_files",
        "P-PERF-list-imports",
    ),
]

BANNED = frozenset(
    [
        "loaded",
        "active",
        "allowed",
        "blocked",
        "enforced",
        "effective",
        "safe",
        "verified",
        "healthy",
        "trusted",
        "wins",
    ]
)


def _target() -> str:
    """The first registry target every list promise applies to at project scope."""
    return harness_contract.applicable("HC-LIST-01", harness_contract.PROJECT)[0][0]


@pytest.fixture
def scene(lifecycle_world: World) -> Scene:
    return _installed(lifecycle_world, _target(), harness_contract.PROJECT)


def _skill_file(scene: Scene) -> Path:
    for rel in scene.recorded():
        path = scene.deploy_root / rel
        if path.is_dir():
            return sorted(p for p in path.rglob("*") if p.is_file())[0]
    return scene.deploy_root / scene.recorded()[0]


def _folder(scene: Scene) -> Path | None:
    return next(
        (scene.deploy_root / rel for rel in scene.recorded() if (scene.deploy_root / rel).is_dir()),
        None,
    )


# -- P-LAW-list.read_only --------------------------------------------------------

_VIEWS = [
    (),
    ("-f", "json"),
    ("-v",),
    ("-g",),
    ("-g", "-f", "json"),
    ("no-such-item",),
    ("no-such-item", "-f", "json"),
]


@pytest.mark.parametrize("flags", _VIEWS, ids=lambda f: "-".join(f) or "default")
def test_list_writes_nothing_and_never_creates_the_apm_home(scene: Scene, flags) -> None:
    scene.world.env["APM_HOME"] = str(scene.world.root / "no-apm-home")
    before = _tree(scene.snapshot())
    result = scene.apm("list", *flags, expect=None)
    assert result.returncode == (1 if "no-such-item" in flags else 0), result.stderr
    assert _tree(scene.snapshot()) == before
    assert not (scene.world.root / "no-apm-home").exists()


# -- P-LAW-list.exit_contract / extra_files ----------------------------------------


def test_the_exit_code_never_depends_on_item_state(scene: Scene) -> None:
    file = _skill_file(scene)
    original = file.read_bytes()
    file.write_bytes(original + b"\nedit\n")
    assert scene.apm("list", expect=None).returncode == 0
    file.unlink()
    assert scene.apm("list", expect=None).returncode == 0
    file.write_bytes(original)
    folder = _folder(scene)
    if folder is not None:
        for depth in ("extra.md", "assets/extra.md", "assets/deep/extra.md"):
            extra = folder / depth
            extra.parent.mkdir(parents=True, exist_ok=True)
            extra.write_text("extra\n", encoding="utf-8")
            result = scene.apm("list", "-f", "json")
            states = list_oracle.json_view(result, "@apm_paths")
            assert states[os.path.realpath(folder)] == "modified", depth
            extra.unlink()
    assert scene.apm("list", "--format", "yaml", expect=None).returncode == 2


# -- P-LAW-list.audit_is_the_gate ----------------------------------------------


def test_list_observes_drift_and_audit_gates_it(scene: Scene) -> None:
    file = _skill_file(scene)
    file.write_bytes(file.read_bytes() + b"\ntamper\n")
    listed = scene.apm("list", "-f", "json")
    folder = _folder(scene)
    location = os.path.realpath(folder if folder is not None else file)
    assert list_oracle.json_view(listed, "@apm_paths")[location] == "modified"
    assert scene.apm("audit", "--ci", expect=None).returncode == 1


# -- P-LAW-list.json_contract ----------------------------------------------------


def _summary_holds(doc: dict) -> None:
    summary = doc["summary"]
    assert summary["items"] == len(doc["items"])
    assert summary["locations"] == sum(len(item["locations"]) for item in doc["items"])
    assert summary["items"] == (
        sum(summary["apm"].values()) + summary["not_apm"] + summary["not_checked"]
    )


@pytest.mark.parametrize(
    ("flags", "code"),
    [((), 0), (("-g",), 0), (("no-such-item",), 1), (("--target", "no-such-target"), 2)],
    ids=["success", "user", "no-match", "error"],
)
def test_every_outcome_is_one_schema_valid_document(scene: Scene, flags, code: int) -> None:
    result = scene.apm("list", "-f", "json", *flags, expect=None)
    assert result.returncode == code, result.stderr
    doc = list_oracle.document(result)
    assert (doc["command"], doc["ok"]) == ("list", code != 2)
    if doc["ok"]:
        _summary_holds(doc)


# -- P-LAW-list.text_json_agree --------------------------------------------------

_KIND_SECTION = {kind: section for section, kind in list_oracle.SECTIONS.items()}


def test_the_text_view_agrees_with_the_json(scene: Scene) -> None:
    text = scene.apm("list")
    assert text.stdout.isascii() and text.returncode == 0
    doc = list_oracle.document(scene.apm("list", "-f", "json"))
    assert list_oracle.summary(text) == doc["summary"]
    header = list_oracle.header(text)
    shown = {
        (row[0], row[1 + header.index("NAME")], row[1 + header.index("SCOPE")]): row[
            1 + header.index("STATE")
        ]
        for row in list_oracle.rows(text)
    }
    expected = {
        (_KIND_SECTION[item["kind"]], item["name"], item["scope"]): (
            "-" if item["state"] == "found" else item["state"]
        )
        for item in doc["items"]
    }
    assert shown == expected


# -- P-LAW-list.honesty_vocabulary -----------------------------------------------


def _words(value: object) -> set[str]:
    if isinstance(value, dict):
        return set().union(*(_words(k) | _words(v) for k, v in value.items())) if value else set()
    if isinstance(value, list):
        return set().union(*map(_words, value)) if value else set()
    if not isinstance(value, str):
        return set()
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in value)
    return set(cleaned.split())


def test_no_list_output_uses_a_banned_word(scene: Scene) -> None:
    file = _skill_file(scene)
    file.write_bytes(file.read_bytes() + b"\nedit\n")
    for flags in ((), ("-v",), ("-g",)):
        result = scene.apm("list", *flags)
        for stream in (result.stdout, result.stderr):
            assert _words(stream) & BANNED == set(), flags
    doc = list_oracle.document(scene.apm("list", "-f", "json"))
    # Strings read from files are data; APM-written keys and enum values are not.
    for item in doc["items"]:
        item.pop("description", None)
        item["name"] = ""
    assert _words(doc) & BANNED == set()


# -- P-PERF-list-imports ---------------------------------------------------------

_BUDGETS = Path(__file__).resolve().parents[2] / "perf" / "count_budgets.json"
_IMPORTS = """
import os, sys
import apm_cli.cli as cli
before = set(sys.modules)
try:
    cli.cli.main(["list", "-f", "json"], prog_name="apm", standalone_mode=False)
except SystemExit:
    pass
sys.stdout.flush()
os.write(2, f"\\nIMPORTED={len(set(sys.modules) - before)}\\n".encode())
"""


def test_list_imports_stay_within_their_budget(scene: Scene) -> None:
    """Modules ``apm list`` imports beyond ``apm_cli.cli`` (count_budgets.json imports.list)."""
    row = json.loads(_BUDGETS.read_text(encoding="utf-8"))["imports"]["list"]
    # The budgeted journey: an empty project and an empty HOME (first run).
    empty = scene.world.root / "empty-journey"
    (empty / "home").mkdir(parents=True)
    home = str(empty / "home")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "HOME": home,
        "USERPROFILE": home,
        "APM_HOME": f"{home}/.apm",
    }
    child = subprocess.run(
        [sys.executable, "-c", _IMPORTS],
        cwd=empty,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    counts = [line for line in child.stderr.splitlines() if line.startswith("IMPORTED=")]
    assert len(counts) == 1, child.stderr[-2000:]
    imported = int(counts[0].partition("=")[2])
    # Module counts are deterministic per platform; each platform's row is exact and
    # shrink-only. A platform with no row yet is held to the budget (the CI maximum).
    platform = sys.platform if sys.platform != "win32" else "windows"
    limit = row["measured_by_platform"].get(platform, row["budget"])
    assert imported <= limit, (
        f"apm list imports {imported} modules over apm_cli.cli on {platform}; "
        f"the row allows {limit}: a regression, or re-measure with reason and pr (#5817)"
    )
    if platform in row["measured_by_platform"]:
        assert imported == limit, (
            f"apm list imports {imported} modules on {platform}, below the row's {limit}: "
            "tighten imports.list measured_by_platform in this PR (shrink-only, #5817)"
        )
