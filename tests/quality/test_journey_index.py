"""The stable journey catalogue: tests/lifecycle/journeys/index.yaml (refs #4110).

The index names all 40 consumer, producer and enterprise journeys, their
steps and the output oracles (O1-O13, O8 split into O8a and O8b) and normalizers (N1-N7) they use. The
release-acceptance skill and the journey runner both read it, so its ids,
step numbers and oracle ids are pinned here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

RATCHET_TEST_SCOPE = "repository"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-DOC-journey-index",
        "P-OWN-user-facing-output-diagnostics",
        "P-INV-I6",
        "P-INV-I8",
        "P-INV-I9",
    ),
]

_ROOT = Path(__file__).parents[2]
INDEX = _ROOT / "tests" / "lifecycle" / "journeys" / "index.yaml"
DOCS = _ROOT / "docs" / "src" / "content" / "docs"
PERSONA_DIRS = ("consumer", "producer", "enterprise")
_ID = re.compile(
    r"^(E01|E02|E03|E04|E05|E06|E07|E08|J01|J02|J03|J04|J05|J06|J07|J08|J09|J10|J11|J12|J13|J14|J15|J26|J27|J28|J29|J30|J31|J32|J33|J34|J35|J36|J37|J38|J39|P01|P02|P03|P04)$"
)
_ORACLE_ID = re.compile(r"^O([1-9]|1[0-3])$")
_NORMALIZER_ID = re.compile(r"^N[1-7]$")
GOLDEN = frozenset({"J01", "J02", "J03", "J05", "J06", "J07", "J26", "J27", "P01", "E01"})
KINDS = frozenset({"apm", "shell", "edit", "manual"})
_JOURNEY_KEYS = {"id", "persona", "title", "golden", "tier", "docs", "fixtures", "steps"}
_STEP_KEYS = {"n", "cmd", "kind", "exit", "key_lines", "forbidden_lines", "files", "oracles"}


def _load(path: Path = INDEX) -> dict:
    return yaml.safe_load(path.read_text(encoding="ascii"))


# O8 is split (#4571): O8a remediation advice, O8b diagnostic advice.
_ORACLE_IDS = {*(f"O{i}" for i in range(1, 14) if i != 8), "O8a", "O8b"}


def check_index(index: dict, docs_root: Path = DOCS) -> list[str]:
    """Every schema problem of *index* (empty when it is well formed)."""
    problems: list[str] = []
    if index.get("schema_version") != 1:
        problems.append(f"schema_version must be 1, got {index.get('schema_version')!r}")
    oracles = index.get("oracles") or {}
    normalizers = index.get("normalizers") or {}
    if set(oracles) != _ORACLE_IDS:
        problems.append(f"oracles must be exactly O1-O13 with O8a/O8b, got {sorted(oracles)}")
    for oracle_id, oracle in oracles.items():
        missing = {"name", "invariant", "check", "applies"} - set(oracle or {})
        if missing:
            problems.append(f"oracle {oracle_id} lacks {sorted(missing)}")
    if set(normalizers) != {f"N{i}" for i in range(1, 8)}:
        problems.append(f"normalizers must be exactly N1-N7, got {sorted(normalizers)}")
    journeys = index.get("journeys") or []
    ids = [journey.get("id") for journey in journeys]
    if len(ids) != 40 or len(set(ids)) != 40:
        problems.append(f"expected 40 unique journey ids, got {len(set(ids))} of {len(ids)}")
    problems.extend(f"bad journey id {jid!r}" for jid in ids if not _ID.match(str(jid)))
    golden = {journey.get("id") for journey in journeys if journey.get("golden") is True}
    if golden != GOLDEN:
        problems.append(f"golden journeys must be {sorted(GOLDEN)}, got {sorted(golden)}")
    # A step may also name an invariant (I1-I9) that some oracle's invariant field covers.
    defined = set(oracles) | {
        part.strip()
        for oracle in oracles.values()
        for part in str((oracle or {}).get("invariant", "")).split(",")
        if re.fullmatch(r"I[1-9]", part.strip())
    }
    for journey in journeys:
        problems.extend(_check_journey(journey, defined, docs_root))
    return problems


def _check_journey(journey: dict, oracles: set[str], docs_root: Path) -> list[str]:
    jid = journey.get("id")
    problems = [f"{jid}: missing {key}" for key in sorted(_JOURNEY_KEYS - set(journey))]
    if not isinstance(journey.get("golden"), bool):
        problems.append(f"{jid}: golden must be a boolean")
    for doc in journey.get("docs") or []:
        if not (docs_root / doc).is_file():
            problems.append(f"{jid}: docs page not found: {doc}")
    unresolved = journey.get("docs_unresolved") or []
    if bool(journey.get("docs_missing")) != bool(unresolved):
        problems.append(f"{jid}: docs_missing must be true exactly when docs_unresolved is set")
    problems.extend(
        f"{jid}: docs_unresolved page now exists, move it to docs: {doc}"
        for doc in unresolved
        if (docs_root / doc).is_file()
    )
    steps = journey.get("steps") or []
    numbers = [step.get("n") for step in steps]
    if numbers != list(range(1, len(steps) + 1)) or not steps:
        problems.append(f"{jid}: steps must number 1..{len(steps)}, got {numbers}")
    for step in steps:
        where = f"{jid} step {step.get('n')}"
        problems.extend(f"{where}: missing {key}" for key in sorted(_STEP_KEYS - set(step)))
        if step.get("kind") not in KINDS:
            problems.append(f"{where}: kind {step.get('kind')!r} not in {sorted(KINDS)}")
        if not isinstance(step.get("exit"), (int, str)) or isinstance(step.get("exit"), bool):
            problems.append(f"{where}: exit must be an int or a conditional string")
        argv = step.get("argv")
        if argv is not None and not (
            step.get("kind") == "apm"
            and isinstance(argv, list)
            and argv
            and all(
                isinstance(a, list) and a and a[0] == "apm" and all(isinstance(t, str) for t in a)
                for a in argv
            )
        ):
            problems.append(f"{where}: argv must be a list of apm argv lists on an apm step")
        unknown = set(step.get("oracles") or ()) - set(oracles)
        if unknown:
            problems.append(f"{where}: undefined oracles {sorted(unknown)}")
    return problems


def test_index_is_ascii() -> None:
    INDEX.read_bytes().decode("ascii")


def test_index_matches_the_pinned_schema() -> None:
    assert check_index(_load()) == []


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (lambda idx: idx["journeys"][0].update(id="J16"), "bad journey id"),
        (lambda idx: idx["journeys"][1].update(id=idx["journeys"][0]["id"]), "40 unique"),
        (lambda idx: idx["journeys"][0]["steps"].pop(0), "steps must number"),
        (lambda idx: idx["journeys"][0]["steps"][0].update(oracles=["O99"]), "undefined"),
        (lambda idx: idx["oracles"].pop("O13"), "exactly O1-O13"),
        (lambda idx: idx["oracles"].pop("O8b"), "exactly O1-O13"),
        (lambda idx: idx.update(schema_version=2), "schema_version"),
        (lambda idx: idx["journeys"][0]["docs"].append("nope/missing.md"), "not found"),
        (lambda idx: idx["journeys"][0]["steps"][0].update(kind="robot"), "kind"),
        (lambda idx: idx["journeys"][0]["steps"][0].update(argv=[["apm", 42]]), "argv"),
        (lambda idx: idx["journeys"][0]["steps"][0].update(argv="apm --version"), "argv"),
    ],
)
def test_a_mutated_index_fails(mutation, expected: str) -> None:
    index = _load()
    mutation(index)
    assert any(expected in problem for problem in check_index(index))


def test_every_docs_path_exists_on_disk() -> None:
    """Each journey's docs list names only pages under docs/src/content/docs/ (.md or .mdx)."""
    missing = [
        (journey["id"], doc)
        for journey in _load()["journeys"]
        for doc in journey["docs"]
        if not (DOCS / doc).is_file()
    ]
    assert missing == [], f"docs pages not on disk (move them to docs_unresolved): {missing}"


def test_golden_mutation_fails() -> None:
    index = _load()
    for journey in index["journeys"]:
        journey["golden"] = journey["id"] in {"J01", "J02"}
    assert any("golden journeys" in problem for problem in check_index(index))


def _persona_journeys() -> dict[str, dict[str, int]]:
    found: dict[str, dict[str, int]] = {}
    for persona in PERSONA_DIRS:
        for path in sorted((INDEX.parent / persona).glob("*.yaml")):
            data = yaml.safe_load(path.read_text(encoding="ascii"))
            found.setdefault(persona, {})[data["id"]] = len(data.get("steps") or [])
    return found


def test_persona_journey_files_agree_with_the_index() -> None:
    """Each persona with journey files carries exactly the index's ids and step counts.

    Personas roll out one directory at a time (#4110), so a persona with no files yet is
    not required; once a persona has any file, all of its journeys must be present.
    """
    found = _persona_journeys()
    if not found:
        pytest.skip("no tests/lifecycle/journeys/{consumer,producer,enterprise}/*.yaml yet (#4110)")
    for persona, journeys in found.items():
        expected = {
            journey["id"]: len(journey["steps"])
            for journey in _load()["journeys"]
            if journey["persona"] == persona
        }
        assert journeys == expected, persona


def test_golden_record_mode_runs_without_the_receipt_ratchet() -> None:
    """Record mode cannot earn O1 receipts, so regen_goldens turns the ratchet off itself."""
    from tests.lifecycle import conftest as lifecycle_conftest
    from tests.lifecycle.journeys import regen_goldens

    command = regen_goldens.record_command(["E01"])
    assert regen_goldens.RECEIPT_PLUGIN == lifecycle_conftest._PLUGIN_NAME
    disabled = [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == "-p"]
    assert f"no:{lifecycle_conftest._PLUGIN_NAME}" in disabled, command


@pytest.mark.parametrize(
    ("step", "laws", "problem"),
    [
        ({"remediate": [{"advice": "apm list"}]}, {"O8b"}, "O8b needs diagnose"),
        ({"diagnose": {"advice": "apm list"}}, {"O8b"}, "O8b needs diagnose"),
        ({"diagnose": {"advice": "apm list", "promises": ["x"]}}, {"O8a"}, "needs O8b"),
        ({"remediate": [{"advice": "apm install"}]}, {"O5"}, "needs O8a"),
        (
            {
                "remediate": [{"advice": "apm install"}],
                "diagnose": {"advice": "a", "promises": ["b"]},
            },
            {"O8a", "O8b"},
            "not both",
        ),
    ],
)
def test_advice_kind_follows_the_index(step: dict, laws: set[str], problem: str) -> None:
    """#4571: remediation advice is O8a, diagnostic advice is O8b; the index decides."""
    from tests.lifecycle.journeys.test_journeys import _advice_problems

    problems = _advice_problems({"n": 4, **step}, {4: laws})
    assert any(problem in p for p in problems), problems
    sound = {"n": 4, "diagnose": {"advice": "apm list", "promises": ["x"]}}
    assert _advice_problems(sound, {4: {"O5", "O8b"}}) == []


@pytest.mark.parametrize(
    ("values", "problems"),
    [
        ({"<url>": "https://mirror.test"}, 0),
        ({}, 0),
        ({"<url>": "https://mirror.test", "<token>": "x"}, 1),
        ({"mcp-registry-url": "https://mirror.test"}, 1),
    ],
    ids=["printed-slot", "no-values", "stray-slot", "printed-word-is-not-a-slot"],
)
def test_remediate_fills_only_the_slots_the_advice_printed(values: dict, problems: int) -> None:
    """QL rule (e) on #6745: a value for a slot the advice never printed fails the step."""
    from tests.lifecycle.journeys.test_journeys import _hint_filled, _slot_problems

    advice = "apm config set mcp-registry-url <url>"
    action = {"advice": advice, "values": values}
    assert len(_slot_problems(advice, action)) == problems
    if problems == 0 and "<url>" in values:
        assert _hint_filled(advice, action) == "apm config set mcp-registry-url https://mirror.test"


def test_a_rejected_slot_value_never_runs_the_advice(tmp_path: Path) -> None:
    """A step whose values name an unprinted slot fails before anything runs (#6745)."""
    from types import SimpleNamespace

    from tests.lifecycle.journeys.test_journeys import JourneyRun

    ran: list[str] = []

    class _Model:
        def _execute(self, line: str, world=None, scope: str = "project"):
            ran.append(line)
            (tmp_path / "ran.txt").write_text(line, encoding="utf-8")
            return SimpleNamespace(result=SimpleNamespace(returncode=0, stdout="", stderr=""))

    advice = "apm config set mcp-registry-url <url>"
    action = {"advice": advice, "values": {"<url>": "https://mirror.test", "<token>": "x"}}
    world = SimpleNamespace(project=tmp_path)

    found = JourneyRun._remediate(_Model(), world, [action], f"Run '{advice}' to fix it.")

    assert found == [f"advice '{advice}' prints no slot '<token>' to fill"]
    assert ran == []
    assert list(tmp_path.iterdir()) == []


def test_effective_oracles_add_each_applying_derived_oracle_to_the_listed_ones() -> None:
    """#5510: the oracle set of a step is derived from the applies predicates; the list adds."""
    from tests.lifecycle.journeys import effective

    journey = {"id": "J99", "golden": True}
    install = {"n": 1, "argv": [["apm", "install"]], "oracles": ["O7"]}
    help_step = {"n": 2, "argv": [["apm", "install", "--help"]], "oracles": []}
    shell = {"n": 3, "argv": [["git", "add", "."]], "oracles": []}
    manual = {"n": 4, "argv": [], "oracles": ["O13"]}
    assert effective.effective_oracles(journey, install) == {
        "O1",
        "O3",
        "O4",
        "O5",
        "O6",
        "O7",
        "O9",
    }
    assert effective.pending_oracles(journey, install) == frozenset()
    assert effective.pending_oracles(journey, help_step) == frozenset()
    assert effective.effective_oracles(journey, shell) == {"O1", "O5"}
    assert effective.effective_oracles(journey, manual) == {"O13"}
    assert effective.pending_oracles({"id": "J98"}, manual) == frozenset()
    listed = {**help_step, "oracles": ["O6"]}  # a listed oracle adds where none derives
    assert "O6" in effective.effective_oracles(journey, listed)
    assert "O6" not in effective.pending_oracles(journey, listed)
    # A step without argv states its command line only in cmd.
    consumer = {"n": 5, "kind": "apm", "cmd": "consumer: apm install you/skills#v1.0.0"}
    git_only = {"n": 6, "kind": "shell", "cmd": "git add . && git commit -m 'deps'"}
    wrapped = {"n": 7, "kind": "shell", "cmd": "GITHUB_HOST=h apm install o/p && apm audit --ci"}
    assert effective.effective_oracles(journey, consumer) == {"O1", "O3", "O4", "O5", "O6", "O9"}
    assert effective.pending_oracles(journey, consumer) == frozenset()
    assert effective.effective_oracles(journey, git_only) == {"O1", "O5"}
    assert effective.effective_oracles(journey, wrapped) == {"O1", "O3", "O4", "O5", "O6", "O9"}
    # O1 (derived, wave 2) covers every command of a golden journey, a plain process included.
    assert "O1" not in effective.effective_oracles({"id": "J98"}, shell)
    assert effective.pending_oracles({"id": "J98"}, shell) == frozenset()


def test_an_executable_step_never_runs_a_command_its_catalogue_entry_omits() -> None:
    """#5510: a step whose run the catalogue derives no command for is reported, not dropped."""
    from tests.lifecycle.journeys import effective

    journey = {"id": "J99", "golden": True}
    prose = {"n": 1, "kind": "manual", "cmd": "copy docs CI workflow snippet"}
    run = ["apm install --frozen", "apm audit --ci"]
    assert effective.omitted_commands(journey, prose, run) == run
    partial = {"n": 2, "kind": "apm", "argv": [["apm", "audit"]]}
    assert effective.omitted_commands(journey, partial, ["apm audit", "apm list p"]) == [
        "apm list p"
    ]
    assert effective.omitted_commands(journey, prose, ["git clone x"]) == ["git clone x"]
    covered = {"n": 3, "kind": "apm", "argv": [["apm", "install", "--frozen"], ["apm", "audit"]]}
    assert effective.omitted_commands(journey, covered, run) == []
    assert effective.omitted_commands(journey, prose, []) == []


def test_every_derived_oracle_is_a_catalog_oracle() -> None:
    from tests.lifecycle.journeys import effective

    derived = set(effective.DERIVED) | set(effective.PENDING)
    assert derived <= set(_load()["oracles"]), sorted(derived - set(_load()["oracles"]))
    assert not set(effective.DERIVED) & set(effective.PENDING)


def test_one_owner_decides_whether_a_journey_command_mutates() -> None:
    """#5510 wave 2: O6/O9 apply where oracles.mutates says the command may write."""
    from tests.lifecycle import oracles
    from tests.lifecycle.journeys import effective

    journey = {"id": "J99"}
    for argv, writes in (
        (["apm", "install"], True),
        (["apm", "deny", "acme/p"], True),
        (["apm", "install", "--dry-run"], False),
        (["apm", "update", "--help"], False),
        # A forwarded --help or --version belongs to the server command; install writes.
        (["apm", "install", "--mcp", "demo", "--", "server", "--help"], True),
        (["apm", "install", "--mcp", "demo", "--", "server", "--version"], True),
        # O6/O9 compare project snapshots only: a user-scope install earns neither.
        (["apm", "install", "-g", "--frozen"], False),
        (["apm", "audit", "--ci"], False),
        # profile apply and reset write this checkout's copies; save writes APM_HOME only.
        (["apm", "profile", "apply", "mine"], True),
        (["apm", "profile", "reset"], True),
        (["apm", "profile", "apply", "mine", "--dry-run"], False),
        (["apm", "profile", "save", "mine", "./pkg"], False),
        (["git", "add", "."], False),
    ):
        step = {"n": 1, "argv": [argv]}
        assert effective.mutating_step(journey, step) is writes, argv
        assert ("O6" in effective.effective_oracles(journey, step)) is writes, argv
        global_ = "-g" in argv
        assert oracles.operation_for(tuple(argv[1:])).mutating is (writes or global_) or (
            argv[0] != "apm"
        )


@pytest.mark.parametrize(
    ("path", "line", "announced"),
    [
        (".cursor/mcp.json", "[+] Removed stale MCP server 'x' from Cursor MCP config", True),
        (".cursor/mcp.json", "[+] Removed stale MCP server 'x' from Claude Code MCP config", False),
        (".cursor/rules/x.mdc", "[+] Removed stale MCP server 'x' from Cursor MCP config", False),
        (".cursor/mcp.json", "[+] wrote .cursor/mcp.json", True),
    ],
    ids=["harness-label", "other-harness-label", "not-an-mcp-config", "path"],
)
def test_o6_reads_the_harness_mcp_label_only_for_that_harness_config(
    path: str, line: str, announced: bool
) -> None:
    """QL triage (J09 step 9): "<Harness> MCP config" is the product's uniform MCP
    label, so it announces that harness's MCP config file and nothing else."""
    from tests.lifecycle.journeys.test_journeys import _announced

    assert _announced(path, line) is announced


def test_a_step_outcome_is_checked_under_key(tmp_path: Path) -> None:
    """A step's ``outcome`` (has, lacks, absent) fails KEY on a user-scope file (J37, E08)."""
    from types import SimpleNamespace

    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / ".claude.json").write_text('{"fetch": 1}', encoding="utf-8")
    world = SimpleNamespace(project=tmp_path / "project", home=home, apm_home=home / ".apm")
    stub = SimpleNamespace(world=world)
    step = {
        "n": 5,
        "outcome": {
            "has": {"$HOME/.claude/.claude.json": ['"my-srv"']},
            "lacks": {"$HOME/.claude/.claude.json": ['"fetch"']},
            "absent": ["$HOME/.claude"],
        },
    }
    facts = SimpleNamespace(step=step, text="", record=lambda *_a: None)

    problems = _journey_runner().JourneyRun._key(stub, facts)

    assert len(problems) == 3, problems
    assert any("lacks '\"my-srv\"'" in p for p in problems), problems
    assert any("$HOME/.claude still exists" in p for p in problems), problems
    step["outcome"] = {"has": {"$HOME/.claude/.claude.json": ['"fetch"']}}
    assert _journey_runner().JourneyRun._key(stub, facts) == []


def test_a_step_env_value_names_a_world_path(tmp_path: Path) -> None:
    """``$HOME/`` and ``$APM_HOME/`` env values resolve to the world's paths (E08 admin seam)."""
    from types import SimpleNamespace

    world = SimpleNamespace(project=tmp_path / "p", home=tmp_path / "h", apm_home=tmp_path / "a")
    step = {"env": {"A": "$HOME/admin/policy.yml", "B": "$APM_HOME/x", "C": "plain", "D": 1}}
    assert _journey_runner()._step_env(world, step) == {
        "A": str(tmp_path / "h" / "admin" / "policy.yml"),
        "B": str(tmp_path / "a" / "x"),
        "C": "plain",
        "D": "1",
    }


def _journey_runner():
    """The journey runner module (step keys: outcome, $HOME env values; J37, E08)."""
    from tests.lifecycle.journeys import test_journeys

    return test_journeys
