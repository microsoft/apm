"""Docs journeys through the real CLI: tests/lifecycle/journeys (#4110).

Each journey file replays one user journey from the docs in a fresh hermetic
lifecycle world. ``index.yaml`` is the catalogue: it pins the ids, the step
numbers and the oracles (O1-O13) each step must pass. This module runs every
``{consumer,producer,enterprise}/*.yaml`` file against it.

Journey YAML schema (``schema: 1``)
-----------------------------------
::

    schema: 1
    id: J01                      # an index.yaml journey id; the file sits in <persona>/
    persona: consumer            # consumer | producer | enterprise
    title: First run (quickstart)
    docs: [quickstart.mdx]       # pages under docs/src/content/docs/ (the index's list)
    world:                       # starting state, all keys optional
      from: J01                  # replay that journey's steps first (exit codes checked only)
      project: empty             # keep (default) | empty: drop the world's apm.yml
      git: init                  # none (default) | init: git init the project
      policy: allow              # org policy variant (world.scopes.use_policy)
      ssh: [owner/repo]          # also serve these repositories over SSH (an ssh
                                 # running git upload-pack on the served repository)
      setup: [<line>]            # command lines run before step 1; each must exit 0
      env: {K: V}                # added to the world env for the whole journey
      home_harnesses: [codex]    # harness homes this developer has (default: none);
                                 # the shared world seeds them for user-scope cells
    allow_repeat: []             # O4: lines allowed to print twice within one command
    steps:                       # exactly the index's steps, numbered 1..N
      - n: 1
        run: [apm --version]     # command lines in order; "apm ..." runs through
                                 # driver.run, anything else as a plain process (no
                                 # shell); "{release}" is the current release tag
        exit: 0                  # exit code of every command, or one per command
        scope: project           # project (default) | user: apm lines get the scope flag
        env: {K: V}              # env for this step's commands only ("$HOME/<path>"
                                 # or "$APM_HOME/<path>": that world path)
        edit:                    # applied before run (index kind "edit")
          - {append: <path>, text: <text>}     # creates a missing file ($HOME/<path>:
                                               # a user file, as in an outcome below)
          - {replace: <path>, old: <text>, new: <text>}
          - {serve: <owner/repo>, path: <file>, text: <text>}  # commit upstream
          - {record: <path>}  # its current hash into apm.lock.yaml and the receipts
          - {lockfile: apm.lock.yaml, apm_version: 99.0.0, top: {k: v},
             dependencies: {k: v}, deployments: {k: v}}  # restamp / add fields to every row
          - {released_record: user, text: <text>}  # the released-source record's bytes
                                         # (its roots list kept, or written empty)
          - {drop_receipts: true}        # remove $APM_HOME's deployment receipts
          - {unreachable: <owner/repo>}  # that repo answers 503 ...
          - {reachable: <owner/repo>}    # ... until this edit or the journey's end
          - {rendered_by: 0.39.2, path: <path>, text: <text>}  # an older apm left
                                 # <path> as <text>: its lock, ledger and receipt hashes
                                 # follow the new bytes and the lock is restamped
        cold_cache: true         # empty APM_CACHE_DIR before run (a fresh machine)
        fresh_home: true         # empty APM_HOME before run: no receipts (a bot's runner)
        promises: [P-COMPAT-..]  # catalog ids the step proves (tests/quality/promise-catalog.json)
        seam: <name>             # a named fault (_SEAMS) its apm commands run under, on the engine
        user_writes: [<path>]    # with seam: exact paths whose seam-written bytes are the user's
        chdir: ../teammate       # after run the project is this directory ("cd")
        cwd: $APM_HOME/          # this step's apm commands run there (the user-scope
                                 # workspace for audit); the project is unchanged
        converged: true          # I2: the step starts converged, so it is a byte no-op
        drift: true              # a user edit of a deployed file is pending: I1 n/a
        git_clean: true          # O9: "git status --porcelain" is empty after the step
        files: [apm.yml, ".github/prompts/*", apm_modules/]
                                 # O9: project paths the step creates, changes or
                                 # removes (fnmatch; "apm_modules/" covers its tree)
        key_lines: ["[+] ..."]   # must print (substring of the normalized output)
        file_lines: {apm.sarif: ['"level": "error"']}  # KEY: substrings of project files
        outcome: {has: {}, lacks: {}, absent: []}  # KEY: durable state after the step
                                 # (paths as in remediate's outcome; $HOME, $APM_HOME ok)
        forbidden_lines: ["[!]"] # must not print
        docs:                    # O13 / O2 source of the step
          page: quickstart.mdx   # or /README.md (repository root)
          fence: <title>         # optional: the fence with this title= attribute
          commands: [<line>]     # literal lines of one fence; each must be in run
          output: [<line>]       # O2: consecutive lines of one text fence ("..." ok)
          pins: true             # O13: versions pinned in the fence == current release
        help_docs: reference/cli/install.md  # O7: --help flags == the page's option flags
        remediate:               # O8a on a red step: follow the printed advice
          - {delete: <regex>}    # delete each project path the regex (group 1) lists
          - {advice: apm install}  # must print as 'apm install'; then it runs
            outcome:             # optional: durable state the advice reaches (#6277)
              has: {apm.lock.yaml: [<line>]}   # project file holds each line
              lacks: {apm.yml: [<line>]}       # project file (or its absence) lacks each
              absent: [<path>]                 # project path is gone
                                 # ("$APM_HOME/config.json": user configuration;
                                 # "$HOME/.codex/AGENTS.md": a user-scope file)
        rerun: [apm install --frozen]  # O8a: must exit 0 after remediate (default:
                                 # the step's failing apm commands)
        diagnose:                # O8b on a red step: printed DIAGNOSTIC advice
          advice: apm install --verbose <dep>  # must print as '<advice>'; then it runs
          promises: [<line>]     # lines the advice prints that the step did not
        remediate_from: 4        # apply step 4's remediate to its output, in place
        hint:                    # run advice an earlier step printed, AS PRINTED (#6277)
          from: 2                # the step that printed it
          advice: apm run s --param 'x=<value>'  # the printed command; <value> slots
                                 # take what the CLI printed there, and a printed
                                 # placeholder takes the journey value below
          values: {<value>: a}   # run[0] is the advice with these values
          outcome: {has: {}}     # optional: durable state after the step (see remediate)
        advice_in_step:          # O8a when one command prints advice a later one runs
          advice: apm audit --strip        # printed as '<advice>', then run as printed
          rerun: [apm audit --strip --dry-run]  # read-only, after the step: no advice
    known_cells:                 # STRICT expected failures on main
      - id: <slug>
        law: FORBID              # I1-I9, O1-O13, KEY (key line missing), FORBID
        tracking: "#0"           # issue; "#0" until the integrator files it
        step: 4                  # the step number it fails on
        match: <regex>           # matched against the violation message

Oracles: a step runs ``effective.effective_oracles`` (each oracle's ``applies``
predicate plus the oracles index.yaml lists for it); O3, O4 and O5 run
on every apm command, O13 on every step with ``docs.commands`` and KEY/FORBID
on every step. ``check_cross_cutting`` (I1-I9) runs after every apm command.
O10 (twin fidelity, #6512) compares each served content twin with its
upstream's recorded primitive layout (``twins.twin_layouts.json``); the
nightly ``live`` node ``test_twin_fidelity_o10`` keeps that recording equal to
the real upstream. O11 checks vendor
files against ``_VENDOR_SHAPES``: the files a step writes, plus those under a
project folder its command output names (J05 step 4 runs ``apm deps list``, which
names ``.agents/plugins``, #6513). On a command-less (manual) step it checks every
vendor file the project holds, but no CLI result anchors a receipt there.

Harness variants: a journey file's ``harness_variants`` block replays the journey
for each listed registry target (``test_journey_harness_variant``, release tier;
schema next to ``journey_variant``).

Tiers: golden journeys (index ``golden: true``) carry ``lifecycle_smoke`` (PR);
the rest run nightly: ``pytest tests/lifecycle/journeys -m "not
lifecycle_smoke"``. Goldens: ``goldens/<J>/<nn>.txt``, written by
``regen_goldens.py``.
"""

from __future__ import annotations

import contextlib
import difflib
import fnmatch
import hashlib
import itertools
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
import yaml

from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver, law_c
from tests.lifecycle.consent_law import ConsentRoots
from tests.lifecycle.journeys import gate
from tests.lifecycle.journeys import normalize as norm
from tests.lifecycle.journeys import twins as twin_layouts
from tests.lifecycle.journeys.effective import effective_oracles, omitted_commands
from tests.lifecycle.journeys.twins import RELEASE_TAG, TWINS
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.machines._gate_kit import VERDICTS
from tests.lifecycle.oracles import (
    _BOOKKEEPING_NAMES,
    ORACLE_LAWS,
    Evidence,
    ExpectedCell,
    Observation,
    _crosses_link,
    _lock_recorded,
    apm_home_snapshot,
    audit_warning_exit,
    check_cross_cutting,
    check_obligation,
    mutates,
    operation_for,
)
from tests.lifecycle.partial_progress import RemedyRun, run_remedy
from tests.lifecycle.snapshot import LifecycleSurfaceRoots
from tests.lifecycle.world.clone import clone, remove_tree, restored
from tests.lifecycle.world.revisions import snapshot_refs
from tests.lifecycle.world.scopes import use_policy
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot, ArtifactSnapshotSet
from tests.utils.isolated_apm_environment import DURABLE_ENVIRONMENT_ROOTS
from tests.utils.lifecycle_evidence import expect_output_violation
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_scripted_https_proxy import ScriptedResponse

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I3",
        "P-INV-I4",
        "P-INV-I5",
        "P-INV-I6",
        "P-INV-I7",
        "P-INV-I8",
        "P-INV-I9",
    ),
]

HERE = Path(__file__).parent
REPO = HERE.parents[2]
DOCS = REPO / "docs" / "src" / "content" / "docs"
INDEX = HERE / "index.yaml"
PERSONAS = ("consumer", "producer", "enterprise")
RECORD_ENV = "APM_JOURNEY_RECORD_DIR"
SCHEMA = 1
_JOURNEY_KEYS = {"schema", "id", "persona", "title", "docs", "steps"}
_STEP_KEYS = {
    "n", "run", "exit", "edit", "cold_cache", "chdir", "cwd", "converged", "drift", "git_clean",
    "files", "key_lines", "forbidden_lines", "docs", "help_docs", "remediate", "rerun",
    "remediate_from", "note", "scope", "env", "file_lines", "diagnose", "fresh_home",
    "promises", "hint", "seam", "user_writes", "advice_in_step", "vendor_files", "outcome",
}  # fmt: skip
_KILL_AFTER_SEAL = (
    "import os\n"
    "import apm_cli.install.manifest_journal as m\n"
    "_seal = m.ManifestJournal.seal\n"
    "def seal(self):\n"
    "    _seal(self)\n"
    "{torn}"
    "    os._exit(137)\n"
    "m.ManifestJournal.seal = seal\n"
)
# Named faults a step's apm commands run under (``seam: <name>``), as Python the
# engine child runs first (driver.run preload): a race no input can produce. A
# seam logs each file it writes (rel -> sha256) to $APM_TEST_SEAM_WRITES; those
# the step lists in ``user_writes`` are the user's, not the command's (I1-X2, I7-X3).
_SEAMS: Mapping[str, str] = {
    # G8 (R9): a team-target change killed (exit 137) right before the deploy journal
    # records its first write, as a SIGKILL there would leave it.
    "killed-before-deploy-record": (
        "import os\n"
        "import apm_cli.install.deploy_snapshot as m\n"
        "def record(self, *args, **kwargs):\n"
        "    os._exit(137)\n"
        "m.DeployJournal.record = record\n"
    ),
    # The first planned destination gets the profile's bytes after planning
    # judged it absent, so apply_plan's own identity check refuses (#6617).
    "profile-destination-changed": (
        "import hashlib, json, os\n"
        "import apm_cli.personal.apply as m\n"
        "_apply = m.apply_plan\n"
        "def apply_plan(plan, record):\n"
        "    rel, (src, _) = sorted(plan.files().items())[0]\n"
        "    dest = plan.checkout.project / rel\n"
        "    dest.parent.mkdir(parents=True, exist_ok=True)\n"
        "    data = src.read_bytes()\n"
        "    dest.write_bytes(data)\n"
        "    with open(os.environ['APM_TEST_SEAM_WRITES'], 'w') as log:\n"
        "        json.dump({rel: hashlib.sha256(data).hexdigest()}, log)\n"
        "    return _apply(plan, record)\n"
        "m.apply_plan = apply_plan\n"
    ),
    # Killed (SIGKILL-like, exit 137) right after the install sealed the apm.yml
    # it wrote, before its lock commits: the record a real kill leaves (#6383).
    "killed-after-manifest-seal": _KILL_AFTER_SEAL.format(torn=""),
    # ... and the record itself torn by the kill, so it cannot be read.
    "killed-record-torn": _KILL_AFTER_SEAL.format(torn="    open(self.path, 'wb').write(b'{')\n"),
    # Killed right after the staged apm.yml reached disk, before its lockfile (#6383).
    "killed-after-manifest-publish": (
        "import os\n"
        "import apm_cli.install.manifest_journal as m\n"
        "_publish = m.publish_staged_manifest\n"
        "def publish_staged_manifest(journal):\n"
        "    _publish(journal)\n"
        "    os._exit(137)\n"
        "m.publish_staged_manifest = publish_staged_manifest\n"
    ),
}
# Laws that read only the step's filesystem delta, so a killed command still earns them.
_DELTA_LAWS = frozenset({"O6", "O9"})
# A command a killing seam ended has no exit or output contract (exit 137);
# the next step's recovery carries the laws.
_KILLED_EXIT = 137
# O8 is split (#4571): O8a remediation advice, O8b diagnostic advice.
_O_IDS = frozenset({*(f"O{i}" for i in range(1, 14) if i != 8), "O8a", "O8b"})
_O_LAWS = _O_IDS | {"KEY", "FORBID"}
_ADVICE_LAWS = frozenset({"O8a", "O8b"})
# HOME paths a project command may write: receipts and bookkeeping (as in rows.py).
_HOME_ALLOWED = (
    ".apm/deployment-receipts",
    ".apm-local",
    ".local/state/gh",
    ".cache/apm",
    # Claude Code's marketplace registry and APM's record of its entry (#5176).
    ".claude/plugins/known_marketplaces.json",
    ".apm/claude-known-marketplaces.json",
)
# $APM_HOME entries that user-configuration commands own (declared write set for I5).
_APM_HOME_WRITES: Mapping[str, tuple[str, ...]] = {
    "marketplace": ("marketplaces.json", "marketplaces.lock", "cache"),
    "lifecycle": (
        "scripts-trust.json",
        "scripts-trust.json.lock",
        "logs/scripts.log",
        "logs/scripts.log.lock",
    ),
    "experimental": ("config.json",),
    "config": ("config.json",),
    # A saved personal selection lives under APM_HOME (reference/cli/profile.md);
    # only save and delete write it (_user_writes).
    "profile": ("profiles",),
    # A trusted project lifecycle script run appends its log (reference/cli/lifecycle.md);
    # an install replays and retires the journal a killed install left (#6383, J32);
    # a --dry-run writes none of these (_user_writes).
    "install": ("logs/scripts.log", "logs/scripts.log.lock", "install-snapshots"),
}
# Written only by a successful command: a marketplace install records its version pin,
# and an applied update refreshes the registered marketplace's metadata cache.
_APM_HOME_WRITES_ON_SUCCESS: Mapping[str, tuple[str, ...]] = {
    "install": ("cache/marketplace/version-pins.json", "cache/marketplace/version-pins.lock"),
    "update": ("cache/marketplace/lifecycle-market.meta.json",),
}
_UNTRACKED_ROOTS = frozenset({".git", ".apm-local"})
_DECLARED_WRITES = ("apm.yml", "apm.lock.yaml", ".gitignore", "apm_modules/")
_VERSION_PIN = re.compile(
    r"apm-version:\s*['\"]?(\d+\.\d+\.\d+)|apm-cli==(\d+\.\d+\.\d+)|microsoft/apm/\S*#v(\d+\.\d+\.\d+)"
)
# N3: only the apm-guide ref names the running release; another package's tag
# that happens to equal it (apm-sample-package#v1.0.0 at APM 1.0.0) stays literal.
_RELEASE_REF = re.compile(r"(apm-guide ?[#@])" + re.escape(RELEASE_TAG) + r"(?![\w.])")
# A right-aligned column pads the masked ref by the real tag's width (v0.42.1 vs
# v1.0.0); O1 compares that one padding run, never its width.
_RELEASE_PAD = re.compile(r" {2,}(?=apm-guide ?[#@]<RELEASE>)")


def _release_padless(lines: list[str]) -> list[str]:
    return [_RELEASE_PAD.sub("  ", line) for line in lines]


_FENCE = re.compile(
    r"^(?P<indent>[ \t]*)```(?P<info>[^\n]*)\n(?P<body>.*?)^(?P=indent)```[ \t]*$", re.M | re.S
)


# -- loading -----------------------------------------------------------------


def load_index() -> dict:
    return yaml.safe_load(INDEX.read_text(encoding="ascii"))


def journey_files() -> list[Path]:
    return sorted(path for persona in PERSONAS for path in (HERE / persona).glob("*.yaml"))


def load_journey(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="ascii"))


def journey_by_id(journey_id: str) -> dict:
    for path in journey_files():
        data = load_journey(path)
        if data["id"] == journey_id:
            return data
    raise KeyError(f"no journey file for {journey_id}")


def check_journey_file(path: Path, index: dict) -> list[str]:
    """Schema problems of one journey file against the index (empty when it is sound)."""
    data = load_journey(path)
    jid = data.get("id")
    entry = next((j for j in index["journeys"] if j["id"] == jid), None)
    problems = [f"{path.name}: missing {key}" for key in sorted(_JOURNEY_KEYS - set(data))]
    if data.get("schema") != SCHEMA:
        problems.append(f"{jid}: schema must be {SCHEMA}")
    if entry is None:
        return [*problems, f"{path.name}: id {jid!r} is not in index.yaml"]
    if path.parent.name != entry["persona"] or data.get("persona") != entry["persona"]:
        problems.append(f"{jid}: persona must be {entry['persona']} (and its directory)")
    numbers = [step.get("n") for step in data.get("steps") or []]
    if numbers != [step["n"] for step in entry["steps"]]:
        problems.append(f"{jid}: steps {numbers} differ from the index's {len(entry['steps'])}")
    oracles = {spec["n"]: set(effective_oracles(entry, spec)) for spec in entry["steps"]}
    catalog = _promise_catalog()
    for step in data.get("steps") or []:
        unknown = set(step) - _STEP_KEYS
        if unknown:
            problems.append(f"{jid} step {step.get('n')}: unknown keys {sorted(unknown)}")
        problems += [
            f"{jid} step {step.get('n')}: promise {promise!r} is not in the promise catalog"
            for promise in step.get("promises") or ()
            if promise not in catalog
        ]
        problems += [f"{jid} step {step.get('n')}: {p}" for p in _advice_problems(step, oracles)]
        spec = next((c for c in entry["steps"] if c["n"] == step.get("n")), None)
        if spec is not None:
            problems += [
                f"{jid} step {step['n']}: runs {line!r} but index.yaml derives no command "
                "for it, so its oracles would be silently omitted (#5510)"
                for line in omitted_commands(entry, spec, list(step.get("run") or ()))
            ]
        problems += [f"{jid} step {step.get('n')}: {p}" for p in _hint_problems(step)]
        if _KILLED_EXIT in _exits(step) and not str(step.get("seam", "")).startswith("killed-"):
            problems.append(f"{jid} step {step.get('n')}: exit 137 needs a killing seam")
        if step.get("user_writes") and not step.get("seam"):
            problems.append(
                f"{jid} step {step.get('n')}: user_writes needs a seam that writes them"
            )
    for cell in data.get("known_cells") or []:
        if not re.fullmatch(r"#\d+", str(cell.get("tracking"))):
            problems.append(f"{jid}: known cell {cell.get('id')} needs tracking '#<n>'")
        if cell.get("law") not in set(ORACLE_LAWS) | _O_LAWS:
            problems.append(f"{jid}: known cell {cell.get('id')} has unknown law")
        if cell.get("step") not in numbers:
            problems.append(f"{jid}: known cell {cell.get('id')} names no step")
    return problems


def _hint_problems(step: dict) -> list[str]:
    """A ``hint`` names an earlier step and an apm command; run[0] is that command filled in."""
    hint = step.get("hint")
    if not hint:
        return []
    problems = []
    if not isinstance(hint.get("from"), int) or not 0 < hint["from"] < step.get("n", 0):
        problems.append("hint.from must name an earlier step")
    advice = str(hint.get("advice", ""))
    if not advice.startswith("apm "):
        problems.append("hint.advice must be an apm command")
    elif not step.get("run") or step["run"][0] != _hint_filled(advice, hint):
        problems.append("run[0] must be hint.advice with hint.values filled in")
    return problems


def _slot_regex(before: str) -> str:
    """A slot inside quoted advice takes a bare word; outside, a quoted value too (#6620)."""
    return r"([^\s']+)" if before.count("'") % 2 else r"(\"[^\"\n]*\"|'[^'\n]*'|[^\s'\"]+)"


def _slot_token(value: str, before: str) -> str:
    """*value* as printed, quoted for POSIX shlex unless the advice already quotes it.

    A value the CLI printed in quotes ("C:/My Docs/AGENTS.md") is that path: the
    quotes go, and native separators and spaces stay one argument.
    """
    if before.count("'") % 2:
        return value
    if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return shlex.quote(value)


def _slot_problems(advice: str, action: Mapping) -> list[str]:
    """A ``values`` key whose <slot> the printed advice does not contain (#6745).

    Filling may only replace placeholders the CLI printed, so the command run
    differs from the printed one at those slots alone.
    """
    return [
        f"advice '{advice}' prints no slot {name!r} to fill"
        for name in (action.get("values") or {})
        if not re.fullmatch(r"<[a-z0-9_-]+>", str(name)) or str(name) not in advice
    ]


def _hint_filled(advice: str, hint: Mapping) -> str:
    for name, value in (hint.get("values") or {}).items():
        advice = advice.replace(str(name), str(value))
    return advice


def designed_advice(journey: Mapping, n: int) -> str:
    """The advice a later step runs for step *n*'s designed partial progress, or ""."""
    advice = ""
    for later in journey.get("steps") or ():
        hint = later.get("hint") or {}
        if hint.get("from") == n and hint.get("outcome"):
            advice = _hint_filled(str(hint["advice"]), hint)
    return advice


def designed_remedy_argv(journey: Mapping, n: int) -> tuple[str, ...]:
    """The argv step *n*'s designed remedy runs; never one with a '<placeholder>' token."""
    argv = tuple(shlex.split(designed_advice(journey, n))[1:])
    unfilled = [token for token in argv if "<" in token]
    assert not unfilled, f"designed remedy for step {n} runs unfilled {unfilled}"
    return argv


def _promise_catalog() -> frozenset[str]:
    catalog = HERE.parents[1] / "quality" / "promise-catalog.json"
    return frozenset(json.loads(catalog.read_text(encoding="utf-8"))["promises"])


def _advice_problems(step: dict, oracles: Mapping[int, set[str]]) -> list[str]:
    """Each advice line is either remediation (O8a, ``remediate``) or diagnostic (O8b,
    ``diagnose`` with the information it promises), as the index marks the step."""
    laws = oracles.get(step.get("n"), set())
    diagnose = step.get("diagnose")
    problems = []
    if step.get("remediate") and diagnose:
        problems.append("advice is remediation or diagnostic, not both")
    if "O8b" in laws and not (diagnose and diagnose.get("advice") and diagnose.get("promises")):
        problems.append("O8b needs diagnose: {advice, promises}")
    if diagnose and "O8b" not in laws:
        problems.append("diagnose advice needs O8b in the index")
    if step.get("remediate") and "O8a" not in laws and not step.get("remediate_from"):
        problems.append("remediate advice needs O8a in the index")
    return problems


# -- docs --------------------------------------------------------------------


@dataclass(frozen=True)
class Fence:
    info: str
    lines: tuple[str, ...]

    @property
    def title(self) -> str:
        match = re.search(r'title="([^"]+)"', self.info)
        return match.group(1) if match else ""


def page_fences(page: str) -> list[Fence]:
    path = REPO / page.lstrip("/") if page.startswith("/") else DOCS / page
    text = path.read_text(encoding="utf-8")
    fences = []
    for match in _FENCE.finditer(text):
        width = len(match.group("indent"))
        lines = tuple(line[width:] for line in match.group("body").split("\n")[:-1])
        fences.append(Fence(match.group("info").strip(), lines))
    return fences


def _stripped(line: str) -> str:
    """A fence line as a command: no list dash or ``run:`` key, no trailing ``# comment``."""
    line = re.sub(r"^(?:-\s+)?(?:run:\s+)?", "", line.strip())
    return re.sub(r"\s+#\s.*$", "", line)


def docs_problems(docs: Mapping) -> list[str]:
    """O13 (static half): commands, output and pins are literally in the page."""
    page = docs["page"]
    fences = [f for f in page_fences(page) if not docs.get("fence") or f.title == docs["fence"]]
    problems: list[str] = []
    commands = [_sub(c) for c in docs.get("commands") or ()]
    holding = [f for f in fences if all(c in {_stripped(x) for x in f.lines} for c in commands)]
    if commands and not holding:
        problems.append(f"O13: {page}: no fence holds the commands {commands}")
    output = [str(line) for line in docs.get("output") or ()]
    if output and not any(_consecutive(output, list(f.lines)) for f in fences):
        problems.append(f"O13: {page}: the output block {output[:2]}... is not in the page")
    if docs.get("pins"):
        for fence in holding or fences:
            for match in _VERSION_PIN.finditer("\n".join(fence.lines)):
                pinned = next(group for group in match.groups() if group)
                if f"v{pinned}" != RELEASE_TAG:
                    problems.append(f"O13: {page} pins {pinned}, current release is {RELEASE_TAG}")
    return problems


def _consecutive(needle: list[str], hay: list[str]) -> bool:
    size = len(needle)
    return any(hay[i : i + size] == needle for i in range(len(hay) - size + 1))


def help_flags(text: str) -> set[str]:
    flags: set[str] = set()
    in_options = False
    for line in text.splitlines():
        if line.startswith("Options:"):
            in_options = True
        elif in_options and re.match(r"^\S", line):
            in_options = False
        elif in_options and re.match(r"^  (-\w, )?--", line):
            flags.update(re.findall(r"--[a-z][a-z-]*", re.split(r"\s{2,}", line.strip())[0]))
    return flags - {"--help"}


def docs_flags(page: str) -> set[str]:
    text = (DOCS / page).read_text(encoding="utf-8")
    section = text.split("\n## Options", 1)[-1].split("\n## ", 1)[0]
    flags: set[str] = set()
    for line in section.splitlines():
        if line.startswith("| `-"):
            flags.update(re.findall(r"--[a-z][a-z-]*", line.split("|")[1]))
    return flags - {"--help"}


# -- the run -----------------------------------------------------------------


@dataclass
class _Command:
    line: str
    result: CommandResult
    stdout: str  # normalized
    stderr: str
    killed: bool = False  # ended by a killing seam: no exit or output contract


@dataclass
class _StepFacts:
    """What one step did: its commands, their expected exits and the project delta.

    ``evidence`` collects, per oracle, the facts it checked: ``check_obligation``
    re-verifies them when the step's obligation ``J|<J>|<n>|<O>`` is credited.
    """

    step: dict
    commands: list[_Command]
    exits: list[tuple[_Command, int]]
    before: ArtifactSnapshotSet
    after: ArtifactSnapshotSet
    evidence: dict[str, tuple[Evidence, CommandResult]] = field(default_factory=dict)

    @property
    def delta(self) -> set[str]:
        return _delta(self.before.snapshot("project"), self.after.snapshot("project"))

    @property
    def last(self) -> CommandResult | None:
        """The step's last apm command (its last command when it runs no apm; None if none)."""
        commands = self.apm or self.commands
        return commands[-1].result if commands else None

    def combined(self, *, normalized: bool) -> CommandResult | None:
        """The last command's result carrying the whole step's (normalized) output."""
        pick = (
            (lambda c: (c.stdout, c.stderr))
            if normalized
            else (lambda c: (c.result.stdout, c.result.stderr))
        )
        last = self.last
        if last is None:
            return None
        return CommandResult(
            last.command,
            last.returncode,
            "\n".join(pick(c)[0] for c in self.commands),
            "\n".join(pick(c)[1] for c in self.commands),
            last.cwd,
        )

    def record(self, law: str, evidence: Evidence, result: CommandResult | None = None) -> None:
        # Output laws checked nothing when a killing seam ended every apm command.
        if _killed_only(self) and law not in _DELTA_LAWS:
            return
        self.evidence[law] = (evidence, result or self.combined(normalized=True))

    @property
    def apm(self) -> list[_Command]:
        return [c for c in self.commands if c.line.split()[0] == "apm" and not c.killed]

    @property
    def text(self) -> str:
        return "\n".join(f"{c.stdout}\n{c.stderr}" for c in self.commands)


@dataclass
class _JourneyModel:
    """The OracleModel of one journey step.

    ``allowed`` is the admitted subset of the surfaces deployed after the
    command (``journeys/gate.py``): the gates read from the after state.
    """

    converged: bool
    cells: Mapping[str, tuple[ExpectedCell, ...]]
    seen: set[str]
    allowed: frozenset[str] = frozenset()

    def allowed_surfaces(self) -> frozenset[str]:
        return self.allowed

    def converged_before(self) -> bool:
        return self.converged

    def expected_cells(self, op, before, after, result):
        del op, before, after, result
        return self.cells

    def record_expected(self, cell_id: str) -> None:
        self.seen.add(cell_id)


def _killed_only(facts) -> bool:
    """Whether a killing seam ended every apm command of the step (#6668 review)."""
    return not facts.apm and any(command.killed for command in facts.commands)


def _json_error(line: str, code: int, stdout: str) -> bool:
    """A JSON-mode failure announced in its envelope: nonzero exit, ok false, errors listed."""
    args = driver.command_args(line)
    if code == 0 or not ("--json" in args or "json" in _option_values(args, "--format")):
        return False
    try:
        body = json.loads(stdout)
    except ValueError:
        return False
    if not isinstance(body, dict) or body.get("ok") is not False:
        return False
    errors = body.get("errors")
    # A non-empty list of error objects, never a truthy flag (#6668 review).
    return isinstance(errors, list) and bool(errors) and all(isinstance(e, dict) for e in errors)


def _option_values(args: tuple[str, ...], option: str) -> set[str]:
    return {b for a, b in itertools.pairwise(args) if a == option} | {
        a.split("=", 1)[1] for a in args if a.startswith(option + "=")
    }


def _seam_user_bytes(step: dict, log: Path) -> dict[str, str]:
    """I1-X2/I7-X3 user bytes: what this step's seam wrote, at paths the step declares.

    Keyed to the exact path and the exact step (``user_writes``): a path the
    seam did not write, or did not declare, stays the command's (#6617).
    """
    declared = set(step.get("user_writes") or ())
    if not declared or not log.is_file():
        return {}
    logged = json.loads(log.read_text(encoding="utf-8"))
    return {path: digest for path, digest in logged.items() if path in declared}


def _personal_copies(project: Path) -> set[str]:
    """Checkout-only copies an applied profile recorded in .git/apm (I1 owner: the record).

    The record is read through its owner (personal/store.py), which rejects a
    record that is unreadable, linked or another checkout's (#6668 review). A
    copy counts only while it holds exactly the recorded bytes and no link is
    on its path, so a lock regression that leaves an APM-managed file
    unrecorded is still caught.
    """
    from apm_cli.personal.store import STATE_APPLIED, find_checkout, read_record

    checkout = find_checkout(project)
    if checkout is None:
        return set()
    record = read_record(checkout)
    if record.problem is not None:
        return set()
    copies: set[str] = set()
    for applied in record.profiles.values():
        if applied.state != STATE_APPLIED:
            continue
        for relative, digest in applied.files.items():
            path = project / relative
            if _crosses_link(project, relative):
                continue  # a copy reached through a link is never the record's (#6668 review)
            if (
                path.is_file()
                and digest == "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
            ):
                copies.add(relative)
    return copies


# The ``ssh`` of a world that serves repositories over SSH (``world: {ssh: [...]}``).
_SSH_SHIM = """import shlex, subprocess, sys
repos = {repos!r}
args = sys.argv[1:]
if "-G" in args:
    sys.exit(0)
command = shlex.split(args[-1])
slug = command[-1].strip("/").removesuffix(".git")
if command[0] != "git-upload-pack" or slug not in repos:
    sys.stderr.write("ERROR: Repository not found.\\n")
    sys.exit(128)
sys.exit(subprocess.run(["git", "upload-pack", repos[slug]]).returncode)
"""


@dataclass
class JourneyRun:
    world: object
    journey: dict
    index_entry: dict
    record_dir: Path | None = None
    outputs: dict[int, list[_Command]] = field(default_factory=dict)
    seen: set[str] = field(default_factory=set)
    _experimental: tuple[str, ...] | None = None
    _pending: dict[int, list[tuple]] = field(default_factory=dict)
    # Slug -> refs before this journey's first ``serve:`` edit (shared with replays).
    _served: dict[str, dict[str, str]] = field(default_factory=dict)
    # The admitted surfaces of the last observation (gate.observe).
    _allowed: frozenset[str] = frozenset()
    # Root of the session's content twins (``journey_twins``); a push to a twin prints it.
    twins_root: Path | None = None
    # The served content twins (``journey_twins``): slug -> bare repository (O10).
    twin_origins: Mapping[str, Path] = field(default_factory=dict)
    # Commits the journey makes itself (a ``git commit`` step): their hashes follow
    # generated content (a lockfile stamped with the APM version, platform newlines).
    commits: list[str] = field(default_factory=list)

    # setup ------------------------------------------------------------------

    def start(self) -> None:
        self.world.env.update(norm.JOURNEY_ENV)
        self.world.env["APM_LIFECYCLE_JOURNEY"] = self.journey["id"]
        world = self.journey.get("world") or {}
        self.world.env.update({k: str(v) for k, v in (world.get("env") or {}).items()})
        self._scope_home_harnesses(world.get("home_harnesses") or ())
        if world.get("from"):
            source = journey_by_id(world["from"])
            if self.journey.get("harness"):
                source = journey_variant(source, self.journey["harness"])
            self.replay(source)
        if world.get("project") == "empty":
            (self.world.project / "apm.yml").unlink()
        if world.get("git") == "init":
            self._shell("git init -q --initial-branch=main")
        if world.get("policy"):
            use_policy(self.world, world["policy"])
        if world.get("ssh"):
            self._serve_over_ssh(world["ssh"])
        for line in world.get("setup") or ():
            # A failing setup line is a world fault; never let it surface later as a product step.
            cmd = self._execute(line)
            assert cmd.result.returncode == 0, (
                f"setup {line!r} -> {cmd.result.returncode}\n{cmd.stdout}\n{cmd.stderr}"
            )

    def _serve_over_ssh(self, slugs: list[str]) -> None:
        """Serve *slugs* over SSH as well (``world: {ssh: [owner/repo]}``): an ``ssh``
        that runs ``git upload-pack`` on each served bare repository, and git may use
        ssh. Any other repository answers "not found", as a host does."""
        repos = {slug: str(self.world.services.served_repository(slug)) for slug in slugs}
        shim = Path(self.world.root) / "journey-ssh.py"
        shim.write_text(_SSH_SHIM.format(repos=repos), encoding="utf-8")
        self.world.env["GIT_SSH_COMMAND"] = (
            f'"{Path(sys.executable).as_posix()}" "{shim.as_posix()}"'
        )
        self.world.env["GIT_SSH_VARIANT"] = "ssh"
        self.world.env["GIT_ALLOW_PROTOCOL"] = "file:https:ssh"

    def replay(self, other: dict) -> None:
        """Run another journey's steps as setup: exit codes only, no oracles."""
        nested = JourneyRun(self.world, other, {}, None, _served=self._served)
        nested.start()
        for step in other["steps"]:
            nested._prepare(step)
            commands = []
            for line, expected in zip(step["run"], _exits(step), strict=True):
                commands.append(nested._execute(line, scope=step.get("scope", "project")))
                code = commands[-1].result.returncode
                assert code == expected, f"setup {other['id']} step {step['n']}: {line!r} -> {code}"
            nested.outputs[step["n"]] = commands
            nested._finish(step)

    def _prepare(self, step: dict) -> list[str]:
        """Apply the step's edits and any in-place remediation; return its problems."""
        if step.get("cold_cache"):
            cache = Path(self.world.env["APM_CACHE_DIR"])
            remove_tree(cache)
            cache.mkdir(parents=True)
        if step.get("fresh_home"):
            remove_tree(self.world.apm_home)
            self.world.apm_home.mkdir(parents=True)
        for edit in step.get("edit") or ():
            if "lockfile" in edit:
                _edit_lockfile(_world_path(self.world, edit["lockfile"]), edit)
                continue
            if "record" in edit:
                _record_current_hash(self.world, edit["record"])
                continue
            if "serve" in edit:
                self._serve(edit["serve"], edit["path"], _sub(edit["text"]), step["n"])
                continue
            if "unreachable" in edit:
                _unreachable(self.world.services).add(edit["unreachable"])
                continue
            if "released_record" in edit:
                _corrupt_released_record(self.world, edit["released_record"], edit["text"])
                continue
            if "drop_receipts" in edit:
                for receipt in Path(self.world.apm_home).glob("deployment-receipts/*.json"):
                    receipt.unlink()
                continue
            if "reachable" in edit:
                _unreachable(self.world.services).discard(edit["reachable"])
                continue
            if "rendered_by" in edit:
                _rendered_by(self.world, edit)
                continue
            path = _world_path(self.world, edit.get("append") or edit["replace"])
            if "append" in edit:
                # Keep newly created entries independent of the process umask.
                missing = []
                for parent in path.parents:
                    if parent.exists():
                        break
                    missing.append(parent)

                for parent in reversed(missing):
                    parent.mkdir()
                    if os.name == "posix":
                        parent.chmod(0o755)

                if path.exists():
                    text = path.read_text(encoding="utf-8")
                    path.write_text(text + _sub(edit["text"]), encoding="utf-8")
                else:
                    with path.open("x", encoding="utf-8") as handle:
                        handle.write(_sub(edit["text"]))
                    if os.name == "posix":
                        path.chmod(0o644)
            else:
                text = path.read_text(encoding="utf-8")
                old = _sub(edit["old"])
                assert old in text, f"edit: {old!r} not in {path.name}"
                path.write_text(text.replace(old, _sub(edit["new"]), 1), encoding="utf-8")
        if step.get("remediate_from"):
            source = step["remediate_from"]
            spec = next(s for s in self.journey["steps"] if s["n"] == source)
            return self._remediate(self.world, spec["remediate"], self._text(source))
        return []

    def _serve(self, slug: str, relative: str, text: str, n: int) -> None:
        """Commit *text* as *relative* to the served repository *slug* (an upstream change).

        The twins are shared by the worker's session: the services record the
        refs before the first edit and ``close`` moves them back (#6385).
        """
        services = self.world.services
        self._served.setdefault(slug, snapshot_refs(services.served_repository(slug)))
        services.publish_revision(slug, {relative: text}, message=f"journey step {n}: {relative}")

    def close(self) -> None:
        """End the journey: the world's upstreams are as published again (closed world)."""
        services = self.world.services
        _unreachable(services).clear()
        services.restore_revisions()
        leaked = sorted(
            slug
            for slug, refs in self._served.items()
            if snapshot_refs(services.served_repository(slug)) != refs
        )
        assert not leaked, f"serve: edits outlived journey {self.journey['id']}: {leaked}"

    def _finish(self, step: dict) -> None:
        if step.get("chdir"):
            self.world.project = (self.world.project / step["chdir"]).resolve()

    # commands ---------------------------------------------------------------

    def _paths(self) -> dict[str, Path | str]:
        world = self.world
        return {
            "<PROJECT>": world.project,
            "<APM_HOME>": world.apm_home,
            "<HOME>": world.home,
            "<TMP>": world.root.parent,
            **({"<TWINS>": self.twins_root} if self.twins_root else {}),
        }

    def _normalize(self, text: str) -> str:
        text = norm.normalize_text(text, self._paths())
        return norm.mask_commits(_RELEASE_REF.sub(r"\1<RELEASE>", text), self.commits)

    def _shell(self, line: str, world=None) -> CommandResult:
        world = world or self.world
        args = tuple(shlex.split(_sub(line)))
        done = subprocess.run(
            args,
            cwd=world.project,
            env=world.env,
            capture_output=True,
            text=True,
            timeout=driver.TIMEOUT_SECONDS,
            check=False,
        )
        return CommandResult(args, done.returncode, done.stdout, done.stderr, world.project)

    def _scope_home_harnesses(self, kept) -> None:
        """A journey models one developer: the harness homes the shared world seeds
        for its user-scope cells exist only when the journey declares them, so a
        developer without them never gets a home harness as personal (#5955)."""
        seeded = {"copilot": (".copilot", None), "claude": (".claude", "CLAUDE_CONFIG_DIR")}
        seeded["codex"] = (".codex", "CODEX_HOME")
        for name, (folder, variable) in seeded.items():
            if name in kept:
                continue
            if (self.world.home / folder).is_dir():
                remove_tree(self.world.home / folder)
            if variable is not None:
                self.world.env.pop(variable, None)

    def _killed(self, line: str) -> _Command:
        """Run *line* under its killing seam: a killed process has no output contract.

        The runner's I8 and the global output hook (as scenarios/_kit.py lifts it)
        are suspended for this one command; the next step's recovery is checked.
        """
        hooks = list(driver.OUTPUT_HOOKS)
        driver.OUTPUT_HOOKS.clear()
        try:
            with expect_output_violation("I8", reason="a killing seam ends the command (#6617)"):
                command = self._execute(line)
        finally:
            driver.OUTPUT_HOOKS.extend(hooks)
        return replace(command, killed=command.result.returncode == _KILLED_EXIT)

    def _execute(self, line: str, world=None, scope: str = "project") -> _Command:
        world = world or self.world
        line = _sub(line)
        if line.split()[0] == "apm":
            result = driver.run(
                world,
                line,
                scope=scope,
                preload=getattr(self, "_seam", None),
                # A seam step's user_writes are the test actor's, not the command's (Law C).
                actor_paths=getattr(self, "_seam_writes", ()),
            )
        else:
            result = self._shell(line, world)
            words = shlex.split(line)
            if result.returncode == 0 and words[0] == "git" and "commit" in words:
                self._record_commit(world)
        return _Command(line, result, self._stream(result.stdout), self._stream(result.stderr))

    def _record_commit(self, world) -> None:
        head = self._shell("git rev-parse HEAD", world)
        if head.returncode == 0 and head.stdout.strip():
            self.commits.append(head.stdout.strip())

    def _stream(self, text: str) -> str:
        """One command's normalized stream, unwrapped around masked paths (N4)."""
        paths = [name for name, value in self._paths().items() if isinstance(value, Path)]
        return norm.unwrap_at_paths(self._normalize(text), paths)

    def _designed_remedy(self, step, command: _Command, before: Observation) -> dict:
        """Designed partial progress (I7): a failed step whose advice a later step runs.

        The advice runs twice in place, as the remedy predicate needs, then the world
        is put back, so the later step still runs it on the failed step's state.
        """
        argv = designed_remedy_argv(self.journey, step["n"])
        if not argv or command.result.returncode == 0:
            return {}

        def project() -> dict[str, str]:
            return {
                entry.relative_path: f"{entry.kind}:{entry.fingerprint}"
                for entry in self._roots().snapshot("project").entries
                if entry.relative_path.rsplit("/", 1)[-1] not in _BOOKKEEPING_NAMES
            }

        # The user runs the advice later, without the step's injected fault (its env).
        stashed = {k: self.world.env.pop(k) for k in step.get("env") or () if k in self.world.env}
        try:
            with restored(self.world.root):
                remedy: RemedyRun | None = run_remedy(
                    argv,
                    run=lambda argv: self._execute(shlex.join(("apm", *argv))).result,
                    snapshot=project,
                )
        finally:
            self.world.env.update(stashed)
        recorded = _lock_recorded(before.lock)
        own = ("apm.yml", "apm.lock.yaml", "apm_modules", *recorded)
        return {"own_writes": tuple(f"project:{path}" for path in own), "remedy": remedy}

    def _printed(self, n: int) -> str:
        """What step *n* printed, as a user sees it: ANSI and CRLF removed, nothing else.

        A hint runs the printed command, so its paths and hashes are never
        normalized (``<PROJECT>``, ``<SHA40>``) as the transcript is.
        """
        text = "\n".join(f"{c.result.stdout}\n{c.result.stderr}" for c in self.outputs.get(n, ()))
        return norm.strip_ansi(text).replace("\r\n", "\n")

    def _text(self, n: int) -> str:
        return "\n".join(f"{c.stdout}\n{c.stderr}" for c in self.outputs.get(n, ()))

    # one step ---------------------------------------------------------------

    def run_step(self, step: dict, oracles: set[str]) -> list[tuple[str, str]]:
        """Run one step; return its (oracle, message) violations of the O-oracles."""
        n = step["n"]
        cells = self._cells(n)
        saved = dict(self.world.env)
        self.world.env.update(_step_env(self.world, step))
        self._seam = _SEAMS[step["seam"]] if step.get("seam") else None
        self._seam_writes = tuple(f"project:{path}" for path in step.get("user_writes") or ())
        seam_log = self.world.root / "seam-writes.json"
        seam_log.unlink(missing_ok=True)
        self.world.env["APM_TEST_SEAM_WRITES"] = str(seam_log)
        try:
            # An in-place remediation (remediate_from) fails this step when it fails.
            hinted = [("KEY", problem) for problem in self._prepare(step)]
            # After a chdir the delta is the new project's: snapshot it (maybe absent) first.
            moved = (self.world.project / step["chdir"]).resolve() if step.get("chdir") else None
            start = self._roots(moved)
            commands: list[_Command] = []
            exits: list[tuple[_Command, int]] = []
            if step.get("hint"):
                printed, missing = self._hint(step["hint"])
                hinted += [("KEY", missing)] if missing else []
                step = {**step, "run": [printed or step["run"][0], *step["run"][1:]]}
            for line, code in zip(step["run"], _exits(step), strict=True):
                if line.split()[0] != "apm" or code == _KILLED_EXIT:
                    command = self._killed(line) if code == _KILLED_EXIT else self._execute(line)
                    commands.append(command)
                    exits.append((command, code))
                    continue
                command = self._checked(step, line, cells)
                commands.append(command)
                exits.append((command, code))
                if "I3" in oracles and "audit --ci" in command.line:
                    # I3: install --frozen in the same state, paired with the audit's exit.
                    commands.append(self._checked(step, "apm install --frozen", cells, command))
            self.outputs[n] = commands
            self._finish(step)
            if step.get("hint"):
                advice = step["run"][0]
                outcome = _outcome_problems(self.world, step["hint"].get("outcome"), advice)
                hinted += [("KEY", problem) for problem in outcome]
            end = self._roots()
        finally:
            self.world.env.clear()
            self.world.env.update(saved)
            self._seam = None
            self._seam_writes = ()
        facts = _StepFacts(step, commands, exits, start, end)
        if self.record_dir is not None:
            # Every step's transcript, for journey authors (goldens are only the O1 .txt files).
            log = self.record_dir / self.journey["id"] / f"{n:02d}.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(
                "\n".join(
                    "\n".join(norm.render_command(c.line, c.result.returncode, c.stdout, c.stderr))
                    for c in commands
                )
                + "\n",
                encoding="utf-8",
            )
        violations = hinted + self._step_oracles(facts, oracles)
        self._pending[n] = self._credits(facts, oracles, violations)
        return violations

    def _roots(self, project: Path | None = None) -> ArtifactSnapshotSet:
        project = project or self.world.project
        return ArtifactSnapshotSet.capture({"project": project, "home": self.world.home})

    def _credits(self, facts: _StepFacts, oracles: set[str], violations) -> list[tuple]:
        """Index oracles of this step that passed with no violation (a known cell earns none)."""
        failed = {law for law, _ in violations}
        cell_laws = {
            c["law"] for c in self.journey.get("known_cells") or () if c["step"] == facts.step["n"]
        }
        credits = []
        for law in sorted(oracles):
            if law in failed or law in cell_laws or facts.last is None:
                continue  # a command-less (manual) step has no CLI result to credit
            if _killed_only(facts) and law not in _DELTA_LAWS:
                continue  # a killing seam ended every apm command: no output to credit
            if law in ORACLE_LAWS:
                # check_cross_cutting checked this invariant around every apm command.
                credits.append((law, Evidence(exit=facts.last.returncode), facts.last, facts))
            elif law in facts.evidence:
                evidence, result = facts.evidence[law]
                credits.append((law, evidence, result, facts))
        return credits

    def _checked(self, step, line: str, cells, paired: _Command | None = None) -> _Command:
        """One apm command with I1-I9 (check_cross_cutting) around it."""
        scope = step.get("scope", "project")
        args = driver.command_args(_sub(line))
        mutating = mutates(args)
        model = _JourneyModel(bool(step.get("converged")), cells, self.seen)
        before = self._observe(step)
        world = None
        if step.get("cwd"):
            world = replace(self.world, project=_world_path(self.world, step["cwd"]))
        command = self._execute(line, world, scope=scope)
        after = self._observe(step)
        model.allowed = self._allowed
        # The declared write set may depend on the outcome (a pin is recorded only on success).
        user_writes = self._user_writes(args, ok=command.result.returncode == 0)
        writes = bool(step.get("files")) or bool(step.get("chdir")) or bool(user_writes)
        op = operation_for(
            args,
            # A command run from APM_HOME acts on the user scope (#6635).
            scope="user" if scope == "apm-home" else scope,
            forbidden={"home": ("*",)} if scope == "project" else {},
            allowed={"home": (*_HOME_ALLOWED, *user_writes)},
            mutating=mutating,
            # A gate verdict (approve, deny) only records a decision, as in the gate
            # machine (its one owner, VERDICTS); the next install applies it (I4).
            edit_only=args[0] in VERDICTS,
            actor_paths=getattr(self, "_seam_writes", ()),
            injected_fault=law_c.injected_fault(self.world.env),
            read_only=not mutating and not writes,
            paired={"audit": paired.result.returncode} if paired else {},
            paired_output=(
                {"audit": paired.result.stdout + paired.result.stderr} if paired else {}
            ),
            **self._designed_remedy(step, command, before),
        )
        check_cross_cutting(before, after, command.result, model, op)
        return command

    def _user_writes(self, args: tuple[str, ...], *, ok: bool = True) -> tuple[str, ...]:
        """HOME-relative paths under APM_HOME a command declares it writes (I5).

        A --dry-run writes nothing there: no recovery record, log or cache (#4484, #6668).
        """
        if "--dry-run" in args:
            return ()
        names = _APM_HOME_WRITES.get(args[0], ())
        if ok:
            names = (*names, *_APM_HOME_WRITES_ON_SUCCESS.get(args[0], ()))
        if args[0] == "lifecycle" and args[1:2] not in (("trust",), ("untrust",)):
            names = ()
        # Only save and delete write saved selections; apply and reset (and a
        # preview) never touch APM_HOME, so they stay read-only there (#6668 review).
        if args[0] == "profile" and args[1:2] not in (("save",), ("delete",)):
            names = ()
        if not names or norm.asks_apm_help(args):
            return ()
        try:
            base = self.world.apm_home.relative_to(self.world.home).as_posix()
        except ValueError:
            return ()  # APM_HOME outside HOME is not a snapshot root
        return tuple(f"{base}/{name}" for name in names)

    def _observe(self, step) -> Observation:
        project = self.world.project
        lock = None if step.get("drift") else LockFile.read(project / "apm.lock.yaml")
        managed: set[str] = set()
        if lock is not None:
            recorded = {
                path
                for dependency in lock.get_package_dependencies()
                for path in dependency.deployed_file_hashes
            }
            roots = {"/".join(path.split("/")[:2]) for path in recorded if "/" in path}
            for root in roots:
                managed.update(
                    p.relative_to(project).as_posix()
                    for p in (project / root).rglob("*")
                    if p.is_file()
                )
        managed -= _personal_copies(project)
        user_bytes = _seam_user_bytes(step, self.world.root / "seam-writes.json")
        cache = Path(self.world.env["APM_CACHE_DIR"])
        consent = ConsentRoots(
            project,
            self.world.apm_home,
            cache,
            policy_source=self.world.env.get("APM_POLICY_SOURCE"),
            registry=self.world.services.registry_documents(),
        )
        deployed, self._allowed = gate.observe(
            project,
            self.world.apm_home,
            cache,
            policy_source=consent.policy_source,
            registry=consent.registry,
        )
        return Observation(
            state=LifecycleStateSnapshot.capture(
                project,
                surfaces=LifecycleSurfaceRoots(project, self.world.apm_home, cache, False),
            ),
            artifacts=ArtifactSnapshotSet.capture({"project": project, "home": self.world.home}),
            deployed=deployed,
            deploy_root=project,
            lock=lock,
            managed_paths=frozenset(managed),
            user_bytes=user_bytes,
            apm_home=apm_home_snapshot(self.world.apm_home),
            consent=consent,
        )

    def _cells(self, n: int) -> dict[str, tuple[ExpectedCell, ...]]:
        cells: dict[str, tuple[ExpectedCell, ...]] = {}
        for cell in self.journey.get("known_cells") or ():
            if cell["step"] == n and cell["law"] in ORACLE_LAWS:
                label = _label(cell)
                cells[cell["law"]] = (
                    *cells.get(cell["law"], ()),
                    ExpectedCell(label, cell["match"], per_step=False),
                )
        return cells

    # O-oracles --------------------------------------------------------------

    def _step_oracles(self, facts: _StepFacts, oracles: set[str]) -> list[tuple[str, str]]:
        """Evaluate each (journey, step, oracle) on its own; each returns its violations.

        ``_evaluate`` is the one place a per-oracle credit call
        (``oracles.check_obligation("J|<J>|<n>|<O>", ...)``) attaches.
        """
        step = facts.step
        checks: dict[str, object] = {
            "KEY": self._key,
            "FORBID": self._forbid,
            "O3": self._o3,
            "O4": self._o4,
            "O5": self._o5,
        }
        optional = {
            "O1": self._o1,
            "O2": self._o2,
            "O6": self._o6,
            "O7": self._o7,
            "O8a": self._o8a,
            "O8b": self._o8b,
            "O9": self._o9,
            "O10": self._o10,
            "O11": self._o11,
            "O12": self._o12,
            "O13": self._o13,
        }
        wanted = set(oracles)
        if (step.get("docs") or {}).get("output"):
            wanted.add("O2")
        if (step.get("docs") or {}).get("commands"):
            wanted.add("O13")
        if not any(c.result.returncode for c in facts.apm):
            # O8b applies to red steps only; O8a also to a warning step that declares
            # the remedy its warning prints (#6510).
            wanted -= _ADVICE_LAWS - ({"O8a"} if _follows_advice(step) else set())
        checks.update({law: check for law, check in optional.items() if law in wanted})
        found: list[tuple[str, str]] = []
        for law, check in checks.items():
            found += self._evaluate(facts, law, check)
        return found

    def _evaluate(self, facts: _StepFacts, law: str, check) -> list[tuple[str, str]]:
        """One (journey, step, oracle): its violations; its evidence lands in ``facts``."""
        return [(law, message) for message in check(facts)]

    def _key(self, facts: _StepFacts) -> list[str]:
        keys = [_sub(k) for k in facts.step.get("key_lines") or ()]
        facts.record("KEY", Evidence(output_matches=[re.escape(k) for k in keys]))
        found = [f"key line not printed: {k!r}" for k in keys if k not in facts.text]
        for relative, wanted in (facts.step.get("file_lines") or {}).items():
            path = self.world.project / relative
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            found += [f"{relative} lacks {w!r}" for w in wanted if _sub(w) not in text]
        if facts.step.get("outcome"):
            found += _outcome_problems(self.world, facts.step["outcome"], f"step {facts.step['n']}")
        return found

    def _forbid(self, facts: _StepFacts) -> list[str]:
        found = []
        forbidden = [str(line) for line in facts.step.get("forbidden_lines") or ()]
        facts.record("FORBID", Evidence(output_forbids=[re.escape(line) for line in forbidden]))
        for line in forbidden:
            hits = [t.strip() for t in facts.text.splitlines() if line in t]
            if hits:
                found.append(f"forbidden {line!r} printed: {hits[0]!r}")
        return found

    def _o10(self, facts: _StepFacts) -> list[str]:
        """Every served content twin has its upstream's recorded primitive layout (#6512).

        The layout is read from the twin repository the world serves, at the
        twin's ref; the recording is ``twins.twin_layouts.json``, kept equal to
        the real upstream by the nightly ``test_twin_fidelity_o10``.
        """
        recorded = twin_layouts.recorded_layouts()
        expected: dict[str, object] = {}
        observed: dict[str, object] = {}
        found: list[str] = []
        for slug, origin in sorted(self.twin_origins.items()):
            if slug not in recorded:
                continue  # a twin served from this repository (copy_from) has no recording
            twin = TWINS[slug]
            served = twin_layouts.primitive_layout(
                twin_layouts.repository_files(origin, twin.ref, twin.scope, env=self.world.env),
                twin.scope,
            )
            expected[slug], observed[slug] = recorded[slug]["layout"], served
            found += [
                f"{slug}@{twin.ref}: {d}"
                for d in twin_layouts.twin_layout_diff(served, expected[slug])
            ]
        if not expected:
            found.append("no served content twin has a recorded upstream layout to compare")
        facts.record("O10", Evidence(expected=expected, observed=observed))
        return found

    def _o11(self, facts: _StepFacts) -> list[str]:
        """Vendor files match the recorded vendor shape (``_VENDOR_SHAPES``).

        A step with commands checks the vendor files it wrote and those under a
        project folder its output names (an inspecting command such as ``apm deps
        list``, #6513); a command-less (manual) step checks every vendor file the
        project holds. Each file the step declares in ``vendor_files`` must exist and
        is checked too, so a partial layout never credits O11 (#6839 review).
        """
        project = self.world.project
        declared = list(facts.step.get("vendor_files", ()))
        if facts.commands:
            candidates = sorted(
                set(_added(facts))
                | _changed(facts)
                | _named_folder_files(project, facts.text)
                | {r for r in declared if (project / r).is_file()}
            )
        else:
            candidates = sorted(
                p.relative_to(project).as_posix() for p in project.rglob("*") if p.is_file()
            )
        checked: list[str] = []
        found: list[str] = [
            f"{r}: the step declares this vendor file, but it is missing"
            for r in declared
            if not (project / r).is_file()
        ]
        for relative in candidates:
            if relative.split("/")[0] in (*_UNTRACKED_ROOTS, "apm_modules"):
                continue
            for pattern, shape in _VENDOR_SHAPES:
                if fnmatch.fnmatchcase(relative, pattern):
                    checked.append(relative)
                    text = (project / relative).read_text(encoding="utf-8")
                    found += [f"{relative}: {problem}" for problem in shape(text)]
                    break
        if not checked:
            found.append("the step leaves no vendor file to validate")
        facts.record(
            "O11", Evidence(present={"project": checked}, expected=[], observed=list(found))
        )
        return found

    def _o1(self, facts: _StepFacts) -> list[str]:
        n = facts.step["n"]
        rendered = norm.render_golden(
            self.journey["id"],
            n,
            [
                norm.render_command(c.line, c.result.returncode, c.stdout, c.stderr)
                for c in facts.commands
            ],
        )
        rendered = self._normalize(rendered)
        if self.record_dir is not None:
            path = norm.golden_path(self.journey["id"], n, self.record_dir)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(rendered, encoding="utf-8")
            return []
        golden = norm.golden_path(self.journey["id"], n)
        if not golden.is_file():
            return [f"no golden {golden.relative_to(REPO).as_posix()}; run regen_goldens.py"]
        want = _release_padless(golden.read_text(encoding="ascii").splitlines())
        got = _release_padless(rendered.splitlines())
        facts.record("O1", Evidence(expected=norm.canonical(want), observed=norm.canonical(got)))
        if norm.canonical(want) == norm.canonical(got):
            return []
        diff = "\n".join(list(difflib.unified_diff(want, got, "golden", "run", lineterm=""))[:60])
        return [f"transcript differs from {golden.relative_to(REPO).as_posix()}:\n{diff}"]

    def _o2(self, facts: _StepFacts) -> list[str]:
        docs = facts.step.get("docs") or {}
        lines = [_o2_form(line) for line in docs.get("output") or () if line.strip() != "..."]
        if not lines:
            return []  # O2 applies only where the docs print an output block
        facts.record(
            "O2",
            Evidence(output_matches=[_o2_regex(line) for line in lines]),
            replace(
                facts.combined(normalized=True),
                stdout=_o2_text(facts, "stdout"),
                stderr=_o2_text(facts, "stderr"),
            ),
        )
        streams = [
            [_o2_form(t) for t in text.splitlines() if t.strip()]
            for c in facts.apm
            for text in (c.stdout, c.stderr)
        ]
        found = []
        positions = [0] * len(streams)
        for line in lines:
            hit = next((i for i, s in enumerate(streams) if line in s[positions[i] :]), None)
            if hit is None:
                found.append(f"docs line not printed in order: {line!r}")
                continue
            positions[hit] += streams[hit][positions[hit] :].index(line) + 1
        for stream in streams:
            for printed in stream:
                if printed.lstrip().startswith(("[!]", "[x]")) and printed not in lines:
                    found.append(f"extra diagnostic not in the docs block: {printed.strip()!r}")
        return found

    def _o3(self, facts: _StepFacts) -> list[str]:
        facts.record("O3", Evidence(ascii_output=True), facts.combined(normalized=False))
        return [
            f"{c.line!r} {name} is not ASCII"
            for c in facts.apm
            for name, text in (("stdout", c.result.stdout), ("stderr", c.result.stderr))
            if not text.isascii()
        ]

    def _o4(self, facts: _StepFacts) -> list[str]:
        allow = self.journey.get("allow_repeat") or ()
        found = []
        for command in facts.apm:
            # Help prose wraps freely; O7 owns help output, O4 owns diagnostics.
            helps = norm.asks_apm_help(driver.command_args(command.line))
            # Line-preserving streams: unwrapping (for transcripts) joins prose lines
            # and would hide a line printed twice around a wrapped path.
            streams = (
                ("stdout", self._normalize(command.result.stdout)),
                ("stderr", self._normalize(command.result.stderr)),
            )
            for name, text in streams:
                # A whole-stdout JSON document is machine output, not human lines (#6734).
                machine = name == "stdout" and norm.is_json_document(command.result.stdout)
                lines = [] if helps or machine else text.splitlines()
                found += [
                    f"{command.line!r} {name} repeats {d!r}"
                    for d in norm.duplicate_lines(lines, allow)
                ]
                found += [
                    f"{command.line!r} {name} repeats a token: {t!r}"
                    for t in norm.adjacent_tokens(lines)
                ]
                for block in norm.package_blocks(lines):
                    pairs = [p for p in map(_kind_destination, block[1:]) if p]
                    repeated = sorted({p for p in pairs if pairs.count(p) > 1})
                    found += [f"{block[0].strip()!r} lists {p} twice" for p in repeated]
        facts.record("O4", Evidence(expected=[], observed=list(found)))
        return found

    def _o5(self, facts: _StepFacts) -> list[str]:
        found = [
            f"{c.line!r} exited {c.result.returncode}, step expects {code}"
            for c, code in facts.exits
            if c.result.returncode != code
        ]
        for command in facts.apm:
            code = command.result.returncode
            lines = f"{command.stdout}\n{command.stderr}".splitlines()
            errors = [line for line in lines if line.lstrip().startswith("[x]")]
            if errors and code == 0:
                found.append(f"{command.line!r} printed {errors[0].strip()!r} but exited 0")
            announced = (
                errors
                or any("Error" in line for line in lines)
                or _json_error(command.line, code, command.stdout)
            )
            verb = driver.command_args(command.line)[0]
            warned = audit_warning_exit(verb, code, f"{command.stdout}\n{command.stderr}")
            if code != 0 and not announced and not warned:
                found.append(f"{command.line!r} exited {code} without an [x] or error line")
            if "Usage:" in command.stderr and "Error:" in command.stderr and code != 2:
                found.append(f"{command.line!r} usage error exited {code}, not 2")
        last = facts.exits[-1] if facts.exits else None
        if last is not None:
            facts.record("O5", Evidence(exit=last[1]), last[0].result)
        return found

    def _o6(self, facts: _StepFacts) -> list[str]:
        step = facts.step
        if any(c.result.returncode for c in facts.apm):
            # A failing step keeps an empty delta unless its partial state is announced:
            # a write the journey lists in the step's files: and an output line names
            # (index O6). The command's generic write set does not excuse it (#5487).
            partial = [str(p) for p in step.get("files") or ()]
            changed = (
                []
                if step.get("remediate_from")
                else [
                    p
                    for p in sorted(facts.delta)
                    if not (any(_matches(p, f) for f in partial) and _announced(p, facts.text))
                ]
            )
            facts.record("O6", Evidence(expected=[], observed=changed))
            return [f"failing step changed {changed}"] if changed else []
        found = []
        for path in sorted(facts.delta):
            if _declared(path, step):
                continue
            if not _announced(path, facts.text):
                found.append(f"{path} changed but no output line announces it")
        facts.record(
            "O6", Evidence(present={"project": _added(facts)}, expected=[], observed=found)
        )
        return found

    def _o7(self, facts: _StepFacts) -> list[str]:
        step = facts.step
        experimental = self._experimental_commands()
        found = []
        for command in facts.apm:
            args = driver.command_args(command.line)
            if args == ("--help",):
                section = command.stdout.split("Common workflows:", 1)[-1]
                found += [
                    f"experimental 'apm {name}' in Common workflows"
                    for name in experimental
                    if re.search(rf"\bapm {name}\b", section)
                ]
            elif norm.asks_apm_help(args) and step.get("help_docs"):
                shown, documented = help_flags(command.stdout), docs_flags(step["help_docs"])
                if shown != documented:
                    found.append(
                        f"apm {args[0]} --help vs {step['help_docs']}: only in help "
                        f"{sorted(shown - documented)}, only in docs {sorted(documented - shown)}"
                    )
            else:
                found += [
                    f"{command.line!r} suggests experimental 'apm {name}'"
                    for name in experimental
                    if re.search(rf"\bapm {name}\b", command.stdout)
                ]
        facts.record(
            "O7",
            Evidence(
                output_forbids=[
                    rf"\bapm {name}\b" for name in experimental if not _help_root(facts)
                ],
                expected=[],
                observed=list(found),
            ),
        )
        return found

    def _experimental_commands(self) -> tuple[str, ...]:
        if self._experimental is None:
            listing = self._execute("apm --help").stdout
            self._experimental = tuple(
                match.group(1)
                for match in re.finditer(r"^  (\S+)\s+.*\(experimental\)", listing, re.M)
            )
        return self._experimental

    def _o8a(self, facts: _StepFacts) -> list[str]:
        """Remediation: follow the printed advice in place, then restore the world exactly;
        the failing command then passes."""
        step = facts.step
        if step.get("advice_in_step"):
            return self._o8a_in_step(facts)
        if step.get("hint") and not step.get("remediate"):
            return self._o8a_hint(facts)
        if not step.get("remediate"):
            if not re.search(r"'apm [^']+'", facts.text):
                return ["the red step prints no 'apm ...' advice to follow"]
            return ["red step names O8a but has no remediate actions"]
        # The advice runs where the step failed, under the step's own environment (CI=true),
        # in place at the world's own paths: APM keys user-scope state (receipts, released
        # records) by a hash of the resolved root, which a clone at another path orphans.
        # The world is then restored exactly: advice such as 'apm lifecycle trust' writes
        # APM_HOME, which a later step must not inherit (#6510).
        env = {**self.world.env, **_step_env(self.world, step)}
        probe = replace(self.world, env=env)
        if step.get("cwd"):  # where the step's own commands ran (#7468)
            probe = replace(probe, project=_world_path(self.world, step["cwd"]))
        # A warning step exits 0 already: the advice must also clear the warning (#6510).
        red = any(c.result.returncode for c in facts.apm)
        warned = [] if red else _advice_lines(facts.text, step["remediate"])
        with restored(self.world.root):
            found = self._remediate(probe, step["remediate"], facts.text)
            if not red and not warned:
                found.append("the warning step prints no line carrying its advice")
            rerun = step.get("rerun") or [c.line for c in facts.apm if c.result.returncode]
            for line in rerun:
                ran = self._execute(line, probe)
                result = ran.result
                if result.returncode != 0:
                    found.append(f"after the advice {line!r} still exits {result.returncode}")
                # Cleared means the remedy is no longer printed: a warning whose wording or
                # count changed but still carries the remedy has not converged.
                printed = f"{ran.stdout}\n{ran.stderr}" if warned else ""
                found += [
                    f"after the advice {line!r} still warns: {w!r}"
                    for w in _advice_lines(printed, step["remediate"])
                ]
                facts.record("O8a", Evidence(exit=0), result)
        return found

    def _o8a_hint(self, facts: _StepFacts) -> list[str]:
        """Remediation in place (#6510): this step ran the advice an earlier step printed,
        as printed; its outcome holds and the printing step's warning is gone."""
        hint = facts.step["hint"]
        printed, missing = self._hint(hint)
        found = [missing] if missing else []
        found += _outcome_problems(self.world, hint.get("outcome"), printed or hint["advice"])
        warned = _advice_lines(self._printed(hint["from"]), [{"advice": hint["advice"]}])
        if not warned:
            found.append(f"step {hint['from']} prints no line carrying the advice")
        found += [
            f"the advice did not clear step {hint['from']}'s warning: {line!r}"
            for line in _advice_lines(facts.text, [{"advice": hint["advice"]}])
        ]
        facts.record("O8a", Evidence(exit=0))
        return found

    def _o8a_in_step(self, facts: _StepFacts) -> list[str]:
        """Remediation within one step (#6510): an earlier command prints the advice, a
        later one runs it as printed and exits 0, and a read-only rerun after the step
        no longer prints it."""
        spec = facts.step["advice_in_step"]
        advice = _sub(spec["advice"])
        streams = [f"{c.stdout}\n{c.stderr}" for c in facts.commands]
        printer = next((i for i, text in enumerate(streams) if f"'{advice}'" in text), None)
        if printer is None:
            return [f"no command of the step prints the advice {advice!r}"]
        found: list[str] = []
        ran = [c for c in facts.commands[printer + 1 :] if c.line == advice]
        if not ran:
            found.append(f"no later command runs the advice {advice!r} as printed")
        elif ran[0].result.returncode != 0:
            found.append(f"the advice {advice!r} exited {ran[0].result.returncode}")
        if not spec.get("rerun"):
            found.append("an in-step advice needs a read-only rerun after the step")
        for line in spec.get("rerun") or ():
            rerun = self._execute(line)
            if rerun.result.returncode != 0:
                found.append(f"after the advice {line!r} exits {rerun.result.returncode}")
            printed = f"{rerun.stdout}\n{rerun.stderr}"
            found += [
                f"after the advice {line!r} still warns: {w!r}"
                for w in _advice_lines(printed, [{"advice": advice}])
            ]
            facts.record("O8a", Evidence(exit=0), rerun.result)
        return found

    def _o8b(self, facts: _StepFacts) -> list[str]:
        """Diagnostic: the printed advice reveals why the step failed; it does not fix it.

        In a clone of the world the advice runs, writes no durable state and exits 0
        or with the failing command's exit; it prints every promised line, none of
        which the failing step printed (strictly more information); and the failing
        command still exits as it did (the advice keeps the exit class).
        """
        spec = facts.step.get("diagnose")
        if not spec:
            return ["red step names O8b but has no diagnose advice"]
        failing = [c for c in facts.apm if c.result.returncode]
        code = failing[-1].result.returncode
        advice = _sub(spec["advice"])
        promises = [_sub(line) for line in spec.get("promises") or ()]
        found = [] if promises else ["diagnose names no promised information"]
        if f"'{advice}'" not in facts.text:
            found.append(f"advice '{advice}' is not printed")
        found += [f"the failing step already prints {p!r}" for p in promises if p in facts.text]
        # The same state as the failing step: a full clone of the world (project, HOME,
        # APM_HOME and caches) under the step's own environment.
        env = {**self.world.env, **_step_env(self.world, facts.step)}
        destination = self.world.root.parent / f"o8b-{self.world.root.name}-{facts.step['n']}"
        probe = clone(replace(self.world, env=env), destination)
        try:
            before = self._durable(probe)
            ran = self._execute(advice, probe)
            after = self._durable(probe)
            if ran.result.returncode not in (0, code):
                found.append(f"advice {advice!r} exited {ran.result.returncode}, not 0 or {code}")
            text = f"{ran.stdout}\n{ran.stderr}"
            found += [f"advice {advice!r} does not print {p!r}" for p in promises if p not in text]
            found += [f"diagnostic advice changed {path}" for path in _raw_changes(before, after)]
            # The step's forbidden lines hold for the advice and the reruns too.
            forbidden = [_sub(str(line)) for line in facts.step.get("forbidden_lines") or ()]
            raw = f"{ran.result.stdout}\n{ran.result.stderr}"
            found += [f"advice {advice!r} prints forbidden {f!r}" for f in forbidden if f in raw]
            for command in failing:
                again = self._execute(command.line, probe).result
                if again.returncode != command.result.returncode:
                    found.append(
                        f"after the advice {command.line!r} exits {again.returncode}, "
                        f"not {command.result.returncode}"
                    )
                rerun = f"{again.stdout}\n{again.stderr}"
                found += [
                    f"rerun {command.line!r} prints forbidden {f!r}"
                    for f in forbidden
                    if f in rerun
                ]
            facts.record(
                "O8b",
                Evidence(
                    exit=ran.result.returncode,
                    output_matches=[re.escape(p) for p in promises],
                    output_forbids=[re.escape(f) for f in forbidden],
                ),
                ran.result,
            )
        finally:
            with contextlib.suppress(OSError):
                remove_tree(probe.root)
        return found

    @staticmethod
    def _durable(world) -> ArtifactSnapshotSet:
        """Every durable root a diagnostic command could write.

        The project, HOME, APM_HOME, the cache and every durable root the
        environment selects (tests/utils/isolated_apm_environment.py
        DURABLE_ENVIRONMENT_ROOTS: XDG, cache, GitHub and Azure config). A root
        inside another is covered by it.
        """
        candidates = {"project": world.project, "home": world.home, "apm_home": world.apm_home}
        if world.cache_root is not None:
            candidates["cache"] = world.cache_root
        for name in DURABLE_ENVIRONMENT_ROOTS:
            if world.env.get(name):
                candidates[name.lower()] = Path(world.env[name])
        resolved = {name: path.resolve() for name, path in candidates.items()}
        roots: dict[str, Path] = {}
        for name, path in sorted(resolved.items(), key=lambda item: len(item[1].parts)):
            if not any(path.is_relative_to(kept) for kept in roots.values()):
                roots[name] = path
        return ArtifactSnapshotSet.capture(roots)

    def _hint(self, hint: Mapping) -> tuple[str | None, str]:
        """The command an earlier step printed for *hint*, as printed (#6277 lane 3).

        Each placeholder slot of ``hint.advice`` takes what the CLI printed there; a
        placeholder the CLI printed (``<value>``) takes the journey's value, and
        anything else (``[REDACTED]``) runs as printed, as a user would run it.
        """
        advice = _sub(hint["advice"])
        values = {str(k): str(v) for k, v in (hint.get("values") or {}).items()}
        slots = "|".join(re.escape(name) for name in values)
        parts = re.split(f"({slots})", advice) if slots else [advice]
        regex = "".join(
            _slot_regex("".join(parts[:index])) if part in values else re.escape(part)
            for index, part in enumerate(parts)
        )
        # The whole printed command: it ends at a closing quote, or at the end of the
        # line or a " (" aside, so 'apm install' is not the head of 'apm install
        # --no-frozen' and no trailing argument is dropped.
        regex = rf"(?<![\w./-]){regex}(?=['\"`]|[.,;)]?(?:[ \t]*$|[ \t]+\())"
        found = re.search(regex, self._printed(hint["from"]), re.M)
        if found is None:
            return None, f"step {hint['from']} does not print the advice {advice!r}"
        # The line is shlex-split later: an unquoted slot value is quoted so it
        # stays one argv token, native separators included (C:\\...\\AGENTS.md).
        captured = iter(found.groups())
        line = "".join(
            _slot_token(next(captured), "".join(parts[:index])) if part in values else part
            for index, part in enumerate(parts)
        )
        return _hint_filled(line, hint), ""

    def _remediate(self, world, actions, text: str) -> list[str]:
        found = []
        for action in actions:
            if "delete" in action:
                paths = re.findall(action["delete"], text, re.M)
                if not paths:
                    found.append(f"the output lists no file for {action['delete']!r}")
                for path in paths:
                    (world.project / path).unlink()
            else:
                advice = _sub(action["advice"])
                if f"'{advice}'" not in text:
                    found.append(f"advice '{advice}' is not printed")
                # A printed <slot> runs filled, as hint advice does (#6745); a value for
                # a slot the advice never printed is refused, never run (QL rule (e)).
                refused = _slot_problems(advice, action)
                if refused:
                    found += refused
                    continue
                advice = _hint_filled(advice, action)
                result = self._execute(advice, world).result
                if result.returncode != 0:
                    tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-6:])
                    found.append(f"advice {advice!r} exited {result.returncode}:\n{tail}")
                found += _outcome_problems(world, action.get("outcome"), advice)
        return found

    def _o9(self, facts: _StepFacts) -> list[str]:
        patterns = [str(p) for p in facts.step.get("files") or ()]
        found = [
            f"unexpected change {path}"
            for path in sorted(facts.delta)
            if not any(_matches(path, p) for p in patterns)
        ]
        found += [
            f"expected change {pattern} did not happen"
            for pattern in patterns
            if not any(_matches(path, pattern) for path in facts.delta)
        ]
        status = ""
        if facts.step.get("git_clean"):
            status = self._shell("git status --porcelain").stdout.strip()
            if status:
                found.append(f"git status --porcelain is not empty: {status.splitlines()}")
        facts.record(
            "O9",
            Evidence(
                present={"project": _added(facts)},
                absent={"project": _removed(facts)},
                expected=sorted(patterns),
                observed=sorted(p for p in patterns if any(_matches(d, p) for d in facts.delta)),
            ),
        )
        return found

    def _o12(self, facts: _StepFacts) -> list[str]:
        log = self.world.services.egress_log()
        refused = sorted({entry["host"] for entry in log if entry["status"] == 502})
        # The fact: no request went to a host the world refuses (502).
        facts.record("O12", Evidence(egress=tuple(log), expected=[], observed=refused))
        return [f"contacted a host the world does not serve: {host}" for host in refused]

    def _o13(self, facts: _StepFacts) -> list[str]:
        docs = facts.step.get("docs")
        if not docs or not docs.get("commands"):
            return ["the step runs no command taken from a docs fence"]
        runs = [_sub(line) for line in facts.step["run"]]
        found = list(docs_problems(docs))
        for command in docs["commands"]:
            for part in _sub(command).split(" && "):
                ran = (
                    part[3:] == facts.step.get("chdir") if part.startswith("cd ") else part in runs
                )
                if not ran:
                    found.append(f"docs command {part!r} is not run literally")
        facts.record("O13", Evidence(expected=[], observed=list(found)))
        return found

    # settle -----------------------------------------------------------------

    def settle(self, n: int, violations: list[tuple[str, str]]) -> None:
        cells = [
            c
            for c in self.journey.get("known_cells") or ()
            if c["step"] == n and c["law"] in _O_LAWS
        ]
        unexpected = []
        for law, message in violations:
            owner = next(
                (c for c in cells if c["law"] == law and re.search(c["match"], message)), None
            )
            if owner is None:
                unexpected.append(f"{law}: {message}")
            else:
                self.seen.add(_label(owner))
        for cell in cells:
            if _label(cell) not in self.seen:
                unexpected.append(f"strict expected failure {_label(cell)} now passes; remove it")
        if unexpected:
            evidence = "\n".join(
                f"$ {c.line} [exit {c.result.returncode}]\n{c.stdout}\n{c.stderr}"
                for c in self.outputs.get(n, ())
            )
            pytest.fail(
                f"{_journey_label(self.journey)} step {n}:\n"
                + "\n".join(unexpected)
                + f"\n---\n{evidence}"
            )
        for law, evidence, result, facts in self._pending.pop(n, ()):
            step_env = facts.step.get("env") or {}
            check_obligation(
                f"J|{_journey_label(self.journey)}|{n}|{law}",
                strength="e2e",
                before=facts.before,
                after=facts.after,
                result=result,
                evidence=evidence,
                # A step of several commands: each had its own Law C window (_checked).
                single_command=len(facts.commands) == 1,
                injected_fault=law_c.injected_fault(
                    {**self.world.env, **{k: str(v) for k, v in step_env.items()}}
                ),
                actor_paths=[f"project:{p}" for p in facts.step.get("user_writes") or ()],
            )

    def check_seen(self) -> None:
        strict = {_label(c) for c in self.journey.get("known_cells") or ()}
        missing = sorted(strict - self.seen)
        assert not missing, f"strict expected failures that no longer fail: {missing}"


# -- O11 recorded vendor shapes ------------------------------------------------
# Minimal shapes from each vendor's published format: required keys and, for
# Markdown primitives, the frontmatter keys the vendor reads.


def _json_object(text: str) -> tuple[dict, list[str]]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        return {}, [f"not valid JSON: {exc}"]
    return (data, []) if isinstance(data, dict) else ({}, ["not a JSON object"])


def _sarif_shape(text: str) -> list[str]:
    """SARIF 2.1.0: version, runs[].tool.driver.name, results[].message.text."""
    data, problems = _json_object(text)
    if problems:
        return problems
    if data.get("version") != "2.1.0":
        problems.append(f"version {data.get('version')!r} is not 2.1.0")
    runs = data.get("runs")
    if not isinstance(runs, list) or not runs:
        return [*problems, "runs must be a non-empty list"]
    for run in runs:
        if not (run.get("tool") or {}).get("driver", {}).get("name"):
            problems.append("a run lacks tool.driver.name")
        for result in run.get("results") or ():
            if not (result.get("message") or {}).get("text"):
                problems.append("a result lacks message.text")
    return problems


def _claude_marketplace_shape(text: str) -> list[str]:
    """Claude Code marketplace.json: name, owner.name, plugins[] with name and source."""
    data, problems = _json_object(text)
    if problems:
        return problems
    if not isinstance(data.get("name"), str):
        problems.append("name must be a string")
    if not (data.get("owner") or {}).get("name"):
        problems.append("owner.name is required")
    plugins = data.get("plugins")
    if not isinstance(plugins, list):
        return [*problems, "plugins must be a list"]
    problems += [
        f"plugin {index} needs name and source"
        for index, plugin in enumerate(plugins)
        if not (isinstance(plugin, dict) and plugin.get("name") and plugin.get("source"))
    ]
    return problems


def _claude_plugin_shape(text: str) -> list[str]:
    """Claude Code plugin.json: a string name."""
    data, problems = _json_object(text)
    return problems or ([] if isinstance(data.get("name"), str) else ["name must be a string"])


def _mcp_json_shape(text: str) -> list[str]:
    """.mcp.json: mcpServers maps names to a command or a url."""
    data, problems = _json_object(text)
    servers = data.get("mcpServers")
    if problems or not isinstance(servers, dict):
        return problems or ["mcpServers must be an object"]
    return [
        f"server {name} needs command or url"
        for name, server in servers.items()
        if not (isinstance(server, dict) and (server.get("command") or server.get("url")))
    ]


def _frontmatter(text: str) -> dict | None:
    if not text.startswith("---\n"):
        return None
    try:
        data = yaml.safe_load(text.split("---\n", 2)[1])
    except (yaml.YAMLError, IndexError):
        return None
    return data if isinstance(data, dict) else None


def _markdown_shape(required: frozenset[str], allowed: frozenset[str] | None):
    def check(text: str) -> list[str]:
        front = _frontmatter(text)
        if front is None:
            return ["no YAML frontmatter"] if required else []
        problems = [f"frontmatter lacks {key}" for key in sorted(required - set(front))]
        if allowed is not None:
            problems += [
                f"frontmatter key {key!r} is not read" for key in sorted(set(front) - allowed)
            ]
        return problems

    return check


_CLAUDE_COMMAND_SHAPE = _markdown_shape(
    frozenset(), frozenset({"allowed-tools", "argument-hint", "description", "input", "model"})
)
_CLAUDE_AGENT_SHAPE = _markdown_shape(frozenset({"name", "description"}), None)
_VENDOR_SHAPES = (
    ("*.sarif", _sarif_shape),
    ("*.claude-plugin/marketplace.json", _claude_marketplace_shape),
    ("*.claude-plugin/plugin.json", _claude_plugin_shape),
    (".mcp.json", _mcp_json_shape),
    # Agent Skills: SKILL.md needs name and description.
    ("*skills/*/SKILL.md", _markdown_shape(frozenset({"name", "description"}), None)),
    (".claude/commands/*.md", _CLAUDE_COMMAND_SHAPE),
    (".claude/agents/*.md", _CLAUDE_AGENT_SHAPE),
    # A native Claude plugin keeps the same command and agent shapes in its own tree
    # (#6513: O11 checks the plugin folder an inspecting command names).
    (".agents/plugins/*/commands/*.md", _CLAUDE_COMMAND_SHAPE),
    (".agents/plugins/*/agents/*.md", _CLAUDE_AGENT_SHAPE),
)


def _unreachable(services) -> set[str]:
    """Served ``owner/repo`` slugs that answer 503 (an outage), wrapping the handlers once."""
    slugs = getattr(services, "journey_unreachable", None)
    if slugs is not None:
        return slugs
    slugs = services.journey_unreachable = set()
    handlers = services.proxy._server.handlers
    for host in ("github.com", "api.github.com", "raw.githubusercontent.com"):
        original = handlers[host]

        def handler(request, original=original):
            parts = [p for p in request.path.split("/") if p]
            if parts[:1] == ["repos"]:
                parts = parts[1:]
            slug = "/".join(parts[:2]).removesuffix(".git")
            if slug in slugs:
                return ScriptedResponse(503, {"Content-Type": "text/plain"}, b"unavailable")
            return original(request)

        handlers[host] = handler
    return slugs


def _label(cell: Mapping) -> str:
    return f"{cell['id']} (tracking {cell['tracking']})"


def _edit_lockfile(path: Path, edit: Mapping) -> None:
    """Restamp a lockfile and add fields to it and to every row (a newer writer's file)."""
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    data = load_yaml(path)
    assert isinstance(data, dict), path
    if "apm_version" in edit:
        assert "apm_version" in data, f"edit: {path.name} records no apm_version"
        data["apm_version"] = str(edit["apm_version"])
    data.update(edit.get("top") or {})
    for section in ("dependencies", "deployments"):
        rows = data.get(section) or []
        assert rows or not edit.get(section), f"edit: {path.name} has no {section} rows"
        for row in rows:
            row.update(edit.get(section) or {})
    dump_yaml(data, path)


def _rendered_by(world, edit: Mapping) -> None:
    """Leave a deployed file as an older apm rendered it, its recorded hashes with it.

    Every lock, ledger and receipt value equal to the file's current hash takes
    the hash of the new bytes, and the lock records the older writer.
    """
    from apm_cli.utils.content_hash import compute_file_hash
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    path = _world_path(world, edit["path"])
    old = compute_file_hash(path)
    path.write_text(_sub(edit["text"]), encoding="utf-8")
    new = compute_file_hash(path)

    def swap(value):
        if isinstance(value, dict):
            return {key: swap(item) for key, item in value.items()}
        if isinstance(value, list):
            return [swap(item) for item in value]
        return new if value == old else value

    lock_root = world.apm_home if str(edit["path"]).startswith(("$HOME/", "$APM_HOME/")) else None
    lock_path = (lock_root or world.project) / "apm.lock.yaml"
    lock = swap(load_yaml(lock_path))
    lock["apm_version"] = str(edit["rendered_by"])
    dump_yaml(lock, lock_path)
    for root in {world.home, world.apm_home}:
        for receipt in root.rglob("deployment-receipts/*.json"):
            data = json.loads(receipt.read_text(encoding="utf-8"))
            receipt.write_text(json.dumps(swap(data), indent=2), encoding="utf-8")


def _record_current_hash(world, relative: str) -> None:
    """Record *relative*'s current bytes as deployed: the lock and this machine's receipts
    (a teammate committed an edited deployed file together with its lock hash)."""
    import json

    from apm_cli.utils.content_hash import compute_file_hash
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    digest = compute_file_hash(world.project / relative)
    lock_path = world.project / "apm.lock.yaml"
    data = load_yaml(lock_path)
    found = 0
    for row in data.get("dependencies") or []:
        hashes = row.get("deployed_file_hashes") or {}
        if relative in hashes:
            hashes[relative], found = digest, found + 1
    for row in data.get("deployments") or []:
        if row.get("value") == relative:
            row["content_hash"], found = digest, found + 1
    assert found, f"edit: {lock_path.name} records no hash for {relative}"
    dump_yaml(data, lock_path)
    for receipt in Path(world.apm_home).rglob("deployment-receipts/*.json"):
        state = json.loads(receipt.read_text(encoding="utf-8"))
        for record in state.get("records") or []:
            if record.get("value") == relative:
                record["content_hash"] = digest
        receipt.write_text(json.dumps(state, indent=2), encoding="utf-8")


# -- harness variants ----------------------------------------------------------
# A journey whose lines name a harness set declares ``harness_variants`` in its file:
#   targets: [<registry key>]       # data: each one replays the journey on the release tier
#   replace: {<old text>: <new>}    # applied to every string of the world and the steps
#   steps: {<n>: {<step key>: ...}} # per-step fields that differ for a variant
#   known_cells: [...]              # the variant's own strict expected failures
# ``{harness}``, ``{harness_root}``, ``{harness:<primitive>}`` (that primitive's
# project deploy dir) and ``{harness_user:<primitive>}`` (its user-scope dir, relative
# to HOME) in ``replace`` values and step overrides come from the variant's
# registry profile (KNOWN_TARGETS), so no harness name or path lives in code.
# A variant drops the oracles bound to the baseline's docs and goldens (O1, O2, O13).

_VARIANT_DROPPED = frozenset({"O1", "O2", "O13"})
_VARIANT_KEYS = frozenset({"targets", "replace", "steps", "known_cells"})


_HARNESS_PRIMITIVE = re.compile(r"\{harness(_user)?:(\w+)\}")


def _deploy_dir(profile, primitive: str) -> str:
    """Project directory *profile* deploys *primitive* to (``{harness:<primitive>}``)."""
    mapping = profile.primitives[primitive]
    return f"{mapping.deploy_root or profile.root_dir}/{mapping.subdir}"


def _journey_label(journey: dict) -> str:
    harness = journey.get("harness")
    return f"{journey['id']}@{harness}" if harness else journey["id"]


def _fill(value: object, harness: str, pairs: tuple[tuple[str, str], ...] = ()) -> object:
    """*value* with each *pairs* substitution, then the harness placeholders, applied."""
    if isinstance(value, str):
        for old, new in pairs:
            value = value.replace(old, new)
        profile = KNOWN_TARGETS[harness]
        value = _HARNESS_PRIMITIVE.sub(
            lambda m: _deploy_dir(profile.for_scope(user_scope=bool(m.group(1))), m.group(2)),
            value,
        )
        return value.replace("{harness_root}", profile.root_dir).replace("{harness}", harness)
    if isinstance(value, list):
        return [_fill(item, harness, pairs) for item in value]
    if isinstance(value, dict):
        return {key: _fill(item, harness, pairs) for key, item in value.items()}
    return value


def journey_variant(journey: dict, harness: str) -> dict:
    """*journey* replayed for *harness*: its declared substitutions and step overrides."""
    spec = journey.get("harness_variants") or {}
    if harness not in (spec.get("targets") or ()):
        return journey
    pairs = tuple(
        (str(old), str(_fill(new, harness))) for old, new in (spec.get("replace") or {}).items()
    )
    overrides = spec.get("steps") or {}
    steps = []
    for step in journey["steps"]:
        derived = {k: _fill(v, harness, pairs) for k, v in step.items() if k != "docs"}
        derived.update(_fill(overrides.get(step["n"]) or {}, harness))
        steps.append(derived)
    return {
        **journey,
        "harness": harness,
        "world": _fill(journey.get("world") or {}, harness, pairs),
        "steps": steps,
        "known_cells": list(spec.get("known_cells") or ()),
    }


def harness_variant_problems(journey: dict) -> list[str]:
    """Schema problems of a journey's ``harness_variants`` block."""
    spec = journey.get("harness_variants")
    if spec is None:
        return []
    jid = journey["id"]
    unknown_keys = sorted(set(spec) - _VARIANT_KEYS)
    problems = [f"{jid}: harness_variants keys {unknown_keys} unknown"] if unknown_keys else []
    problems += [
        f"{jid}: harness variant {t!r} is not a registered target"
        for t in spec.get("targets") or ()
        if t not in KNOWN_TARGETS
    ]
    numbers = {step["n"] for step in journey["steps"]}
    for n, override in (spec.get("steps") or {}).items():
        if n not in numbers:
            problems.append(f"{jid}: harness_variants overrides unknown step {n}")
        unknown = set(override) - _STEP_KEYS
        if unknown:
            problems.append(f"{jid}: harness_variants step {n}: unknown keys {sorted(unknown)}")
    return problems


def _outcome_problems(world, outcome: Mapping | None, advice: str) -> list[str]:
    """The durable state a remediation advice promises, checked after it runs (#6277).

    Paths are project-relative; ``$APM_HOME/<path>`` names user configuration,
    ``$HOME/<path>`` a user-scope file outside it (``~/.codex/AGENTS.md``) and
    ``$RELEASED_RECORD/<user|project>`` the released-source record.
    """
    if outcome is None:
        return []
    lines = [
        line for key in ("has", "lacks") for v in (outcome.get(key) or {}).values() for line in v
    ]
    if not lines and not outcome.get("absent"):
        return [f"the outcome of {advice!r} asserts nothing"]

    def resolve(path: str) -> Path:
        return _world_path(world, path)

    found = [
        f"after {advice!r} {path} still exists"
        for path in outcome.get("absent") or ()
        if os.path.lexists(resolve(path))  # a dangling symlink is still an entry
    ]
    for path, lines in (outcome.get("has") or {}).items():
        target = resolve(path)
        if not target.is_file():
            found.append(f"after {advice!r} {path} is missing")
            continue
        text = target.read_text(encoding="utf-8")
        found += [
            f"after {advice!r} {path} lacks {line!r}"
            for line in map(_sub, lines)
            if line not in text
        ]
    for path, lines in (outcome.get("lacks") or {}).items():
        target = resolve(path)
        text = target.read_text(encoding="utf-8") if target.is_file() else ""
        found += [
            f"after {advice!r} {path} still has {line!r}"
            for line in map(_sub, lines)
            if line in text
        ]
    return found


def _released_record(world, scope: str) -> Path:
    """The *scope* (``user`` or ``project``) released-source record of *world* (#6571)."""
    from unittest import mock

    from apm_cli.core.released_sources import _record_path

    home = Path(world.env["HOME"])
    env = {"HOME": str(home), "APM_HOME": world.env.get("APM_HOME") or str(world.apm_home)}
    with mock.patch.dict(os.environ, env):
        return _record_path(home if scope == "user" else world.project, scope == "user")


def _corrupt_released_record(world, scope: str, text: str) -> None:
    """Write *text* as the *scope* released-source record, keeping a valid roots list (#6571)."""
    from apm_cli.core.released_sources import _roots_path

    record = _released_record(world, scope)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(text, encoding="utf-8")
    roots = _roots_path(record)
    if not roots.is_file():
        roots.write_text('{"roots": [], "version": 1}\n', encoding="utf-8")


def _world_path(world, path: str) -> Path:
    """A journey path: project-relative, ``$APM_HOME/<path>``, ``$HOME/<path>`` or
    ``$RELEASED_RECORD/<user|project>`` (the released-source record)."""
    if path.startswith("$RELEASED_RECORD/"):
        return _released_record(world, path.removeprefix("$RELEASED_RECORD/"))
    for prefix, root in (("$APM_HOME/", "apm_home"), ("$HOME/", "home")):
        if path.startswith(prefix):
            return getattr(world, root) / path.removeprefix(prefix)
    return world.project / path


def _step_env(world, step: Mapping) -> dict[str, str]:
    """A step's ``env``; a ``$HOME/`` or ``$APM_HOME/`` value names that world path."""
    return {
        k: str(_world_path(world, str(v)))
        if str(v).startswith(("$HOME/", "$APM_HOME/"))
        else str(v)
        for k, v in (step.get("env") or {}).items()
    }


def _sub(text: str) -> str:
    return str(text).replace("{release}", RELEASE_TAG)


def _warns_with_remedy(step: Mapping) -> bool:
    """A step that warns with 'apm ...' advice, declaring the remedy and the rerun it clears."""
    return bool(step.get("remediate")) and bool(step.get("rerun"))


def _follows_advice(step: Mapping) -> bool:
    """O8a beyond a red step: a warning step with its remedy, a step running the advice
    an earlier step printed (``hint``) or one of its own commands printed
    (``advice_in_step``) (#6510)."""
    return _warns_with_remedy(step) or bool(step.get("hint") or step.get("advice_in_step"))


def _advice_lines(text: str, actions) -> list[str]:
    """The output lines that print a remedy's 'apm ...' advice, as printed (#6510)."""
    advice = [_sub(a["advice"]) for a in actions or () if isinstance(a, dict) and "advice" in a]
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and any(f"'{a}'" in line for a in advice)
    ]


def _exits(step: dict) -> list[int]:
    expected = step["exit"]
    return list(expected) if isinstance(expected, list) else [expected] * len(step["run"])


# A project-scope native marketplace name ends in a hash of the project path (#6511).
_PROJECT_MARKETPLACE_ID = re.compile(r"\bapm-p-[0-9a-f]{8}\b")


def _o2_form(line: str) -> str:
    """A line as O2 compares it: normalized as goldens are, then the project's marketplace
    id masked as ``apm-p-<id>`` (how a docs page shows it) and every number as <N>."""
    text = _PROJECT_MARKETPLACE_ID.sub("apm-p-<id>", norm.normalize_text(line, {}))
    return re.sub(r"\d+(?:\.\d+)?", "<N>", text).rstrip()


def _o2_regex(line: str) -> str:
    """A docs line (O2 form) as a regex over the O2-form output: <N> stands for a number."""
    return re.escape(line).replace(re.escape("<N>"), "<N>")


def _o2_text(facts: _StepFacts, stream: str) -> str:
    return "\n".join(_o2_form(line) for c in facts.apm for line in getattr(c, stream).splitlines())


def _help_root(facts: _StepFacts) -> bool:
    return any(driver.command_args(c.line) == ("--help",) for c in facts.apm)


def _named_folder_files(project: Path, text: str) -> set[str]:
    """Files under each project folder a command's output names (``.agents/plugins``)."""
    found: set[str] = set()
    for token in re.findall(r"(?<![\w./-])(\.?[\w-]+(?:/[\w.-]+)+)/?", text):
        folder = project / token.rstrip("/.:")
        if folder.is_dir() and not folder.is_symlink():
            found.update(
                p.relative_to(project).as_posix() for p in folder.rglob("*") if p.is_file()
            )
    return found


def _added(facts: _StepFacts) -> list[str]:
    diff = facts.before.snapshot("project").diff(facts.after.snapshot("project"))
    return sorted(p for p in diff.added if p.split("/")[0] not in _UNTRACKED_ROOTS)


def _changed(facts: _StepFacts) -> set[str]:
    diff = facts.before.snapshot("project").diff(facts.after.snapshot("project"))
    return {p for p in diff.changed if p.split("/")[0] not in _UNTRACKED_ROOTS}


def _removed(facts: _StepFacts) -> list[str]:
    diff = facts.before.snapshot("project").diff(facts.after.snapshot("project"))
    return sorted(p for p in diff.removed if p.split("/")[0] not in _UNTRACKED_ROOTS)


def _kind_destination(child: str) -> tuple[str, str] | None:
    match = re.match(r"\s*\|--\s+(?:\d+\s+)?(.+?)\s+(?:integrated|adopted)\s+->\s+(.+)$", child)
    return (match.group(1), match.group(2)) if match else None


def _raw_changes(before: ArtifactSnapshotSet, after: ArtifactSnapshotSet) -> list[str]:
    """Every entry added, removed or changed in any root, unfiltered (no bookkeeping exempt)."""
    found = []
    for root_id, snapshot in before.snapshots:
        end = after.snapshot(root_id)
        if snapshot.root_existed != end.root_existed:
            # An empty root created or removed has no entries for diff() to report.
            found.append(f"{root_id}:<root {'created' if end.root_existed else 'removed'}>")
            continue
        diff = snapshot.diff(end)
        found += [f"{root_id}:{path}" for path in diff.added | diff.removed | diff.changed]
    return sorted(found)


def _delta(start: ArtifactSnapshot, end: ArtifactSnapshot) -> set[str]:
    """Changed project files; ``apm_modules`` collapses to one entry.

    ``.git`` and ``.apm-local`` (APM's self-ignored project bookkeeping) are not
    part of the delta; ``git_clean`` checks that they stay out of git status.
    """
    diff = start.diff(end)
    kinds = {e.relative_path: e.kind for e in (*start.entries, *end.entries)}
    paths = set()
    for path in diff.added | diff.removed | diff.changed:
        if path.split("/")[0] in _UNTRACKED_ROOTS or kinds.get(path) == "directory":
            continue
        paths.add("apm_modules/" if path.startswith("apm_modules/") else path)
    return paths


def _matches(path: str, pattern: str) -> bool:
    if pattern.endswith("/"):
        return path.startswith(pattern)
    return fnmatch.fnmatchcase(path, pattern)


def _announced(path: str, text: str) -> bool:
    """An output line names *path* or one of its parent directories. MCP cleanup
    lines name the config file itself (#6986), so no harness label branch is needed."""
    parts = path.split("/")
    names = [path] + ["/".join(parts[:k]) + "/" for k in range(2, len(parts))]
    return any(name in text for name in names)


def _declared(path: str, step: dict) -> bool:
    """The command's own write set: manifest, lock, .gitignore, apm_modules, -o outputs."""
    outputs = {
        args[i + 1]
        for line in step["run"]
        for args in [shlex.split(_sub(line))]
        for i, arg in enumerate(args[:-1])
        if arg in ("-o", "--output")
    }
    return any(_matches(path, p) for p in _DECLARED_WRITES) or path in outputs


# -- tests -------------------------------------------------------------------


_ALWAYS_RECORDED = frozenset({"O1", "O3", "O4", "O5", "O6", "O7", "O9", "O10", "O11", "O12"})
_NODE = "tests/lifecycle/journeys/test_journeys.py::test_journey[{}]"
# Journey oracle cells the runner cannot check yet (#5510 close-out). Each is a
# known-failing id citing the open issue that makes it checkable. journey_witnesses
# refuses a row the runner now credits (drop the row when its issue lands) and a
# row that names no catalogue cell.
_UNCHECKED: dict[str, str] = {}


def _credited(step: dict, law: str) -> bool:
    """Whether a green run credits *law* on *step* (mirrors ``_step_oracles`` and ``_credits``)."""
    if not step.get("run"):
        return False
    docs = step.get("docs") or {}
    if law in ORACLE_LAWS or law in _ALWAYS_RECORDED:
        return True
    if law == "O2":
        return any(str(line).strip() != "..." for line in docs.get("output") or ())
    if law == "O8a" and _follows_advice(step):
        return True
    if law in _ADVICE_LAWS:
        return any(
            line.split()[0] == "apm" and code != 0
            for line, code in zip(step["run"], _exits(step), strict=True)
        )
    if law == "O13":
        return bool(docs.get("commands"))
    return False


def journey_witnesses() -> tuple[dict[str, str], dict[str, str]]:
    """``(required, known_failing)`` journey obligation ids, decided statically.

    required: ``J|<J>|<n>|<O>`` ids a green run of ``test_journey[<J>]`` credits,
    mapped to that node. known_failing: ids owned by a strict known cell of the
    same law with a public issue (``#<n>``, n > 0), mapped to the issue. Cells
    tracked as ``#0`` and oracles the runner cannot credit stay in the baseline.
    """
    index = {j["id"]: j for j in load_index()["journeys"]}
    required: dict[str, str] = {}
    known: dict[str, str] = {}
    for path in journey_files():
        journey = load_journey(path)
        jid = journey["id"]
        cells = journey.get("known_cells") or ()
        for step, spec in zip(journey["steps"], index[jid]["steps"], strict=True):
            n = step["n"]
            cell_laws = {c["law"] for c in cells if c["step"] == n}
            for law in sorted(effective_oracles(index[jid], spec)):
                key = f"J|{jid}|{n}|{law}"
                if key in _UNCHECKED:
                    assert not _credited(step, law), f"{key} is credited now; drop its row"
                    known[key] = _UNCHECKED[key]
                    continue
                owners = [c for c in cells if c["step"] == n and c["law"] == law]
                public = [
                    c["tracking"] for c in owners if re.fullmatch(r"#[1-9]\d*", c["tracking"])
                ]
                if public:
                    known[key] = public[0]
                elif law not in cell_laws and _credited(step, law):
                    required[key] = _NODE.format(jid)
    stale = sorted(set(_UNCHECKED) - set(known))
    assert not stale, f"_UNCHECKED rows name no catalogue cell: {stale}"
    return dict(sorted(required.items())), dict(sorted(known.items()))


# Strict Windows-only expected failures of whole journeys, each tracked by an issue.
_WINDOWS_KNOWN: dict[str, KnownFailure] = {}


def _variant_params() -> list:
    """One node per (journey, declared harness variant); release tier, never lifecycle_smoke."""
    params = []
    for path in journey_files():
        journey = load_journey(path)
        for harness in (journey.get("harness_variants") or {}).get("targets") or ():
            params.append(pytest.param(path, harness, id=f"{journey['id']}-{harness}"))
    return params


def _params() -> list:
    golden = {j["id"] for j in load_index()["journeys"] if j.get("golden")}
    params = []
    for path in journey_files():
        jid = load_journey(path)["id"]
        marks = [pytest.mark.lifecycle_smoke] if jid in golden else []
        if jid in _WINDOWS_KNOWN and os.name == "nt":
            marks.append(_WINDOWS_KNOWN[jid].mark())
        params.append(pytest.param(path, id=jid, marks=marks))
    return params


def _twins_root(twins: Mapping[str, Path]) -> Path | None:
    """The directory holding every published twin (masked as ``<TWINS>`` in transcripts)."""
    return Path(os.path.commonpath([str(p) for p in twins.values()])) if twins else None


def test_journey_files_agree_with_the_index() -> None:
    index = load_index()
    problems = [p for path in journey_files() for p in check_journey_file(path, index)]
    problems += [
        p for path in journey_files() for p in harness_variant_problems(load_journey(path))
    ]
    for path in journey_files():
        for step in load_journey(path)["steps"]:
            if step.get("docs"):
                problems += [
                    f"{path.stem} step {step['n']}: {p}" for p in docs_problems(step["docs"])
                ]
    assert problems == []


@pytest.mark.parametrize("variable", ["APM_CACHE_DIR", "XDG_CONFIG_HOME", "GH_CONFIG_DIR"])
def test_o8b_sees_a_write_under_an_environment_root_outside_home(
    lifecycle_world, variable: str
) -> None:
    """O8b's no-write check covers every durable root the environment selects.

    The probe selects its own root outside HOME: the world's XDG_CONFIG_HOME is
    the HOME default (#5844), so a world value cannot show an outside root.
    """
    world = lifecycle_world
    selected = world.root / variable.lower()
    selected.mkdir(parents=True, exist_ok=True)
    probe = replace(world, env={**world.env, variable: str(selected)})
    assert not selected.resolve().is_relative_to(world.home.resolve()), "a root outside HOME"
    written = selected / "written-by-advice.txt"
    assert not written.exists(), "the root starts without the file"
    before = JourneyRun._durable(probe)
    written.write_text("x\n", encoding="ascii")
    after = JourneyRun._durable(probe)

    changes = _raw_changes(before, after)
    assert any(path.endswith("written-by-advice.txt") for path in changes), changes


@pytest.mark.lifecycle_smoke
def test_o8b_no_write_check_sees_an_empty_durable_root_created(lifecycle_world) -> None:
    """Creating an empty durable root is a write, though it adds no entry."""
    world = lifecycle_world
    selected = world.root / "gh-config-created-by-advice"
    probe = replace(world, env={**world.env, "GH_CONFIG_DIR": str(selected)})
    assert not selected.exists(), "the root starts absent"
    before = JourneyRun._durable(probe)
    selected.mkdir()
    after = JourneyRun._durable(probe)

    changes = _raw_changes(before, after)
    assert any(path.endswith(":<root created>") for path in changes), changes


def test_an_in_place_remediation_failure_fails_the_executing_step(tmp_path: Path) -> None:
    """remediate_from runs the source step's advice in place; its failed outcome is reported."""
    from types import SimpleNamespace

    (tmp_path / "kept.txt").write_text("x\n", encoding="ascii")
    ran = SimpleNamespace(result=SimpleNamespace(returncode=0, stdout="", stderr=""))
    stub = SimpleNamespace(
        world=SimpleNamespace(project=tmp_path, apm_home=tmp_path / "apm-home", env={}),
        journey={
            "steps": [
                {
                    "n": 1,
                    "remediate": [{"advice": "apm install", "outcome": {"absent": ["kept.txt"]}}],
                }
            ]
        },
        _text=lambda n: "run 'apm install' to restore it",
        _execute=lambda line, world=None: ran,
    )
    stub._remediate = lambda world, actions, text: JourneyRun._remediate(stub, world, actions, text)
    problems = JourneyRun._prepare(stub, {"n": 2, "remediate_from": 1})
    # The outcome failed on disk, and the step reports it instead of discarding it.
    assert (tmp_path / "kept.txt").read_text(encoding="ascii") == "x\n"
    assert problems == ["after 'apm install' kept.txt still exists"]


def test_o8a_follows_the_advice_under_the_failing_steps_environment(tmp_path: Path) -> None:
    """A CI-context remedy is credited only when it runs, and its rerun passes, under the
    step's own environment: a frozen-context restore must observe CI=true (#6699)."""
    from types import SimpleNamespace

    from tests.lifecycle.world.contract import World

    root = tmp_path / "world"
    project, home = root / "project", root / "home"
    project.mkdir(parents=True)
    (home / ".apm").mkdir(parents=True)
    ran = tmp_path / "ran.log"  # what each command observed, as durable state

    def execute(line, world=None):
        with ran.open("a", encoding="ascii") as log:
            log.write(f"{line} CI={world.env.get('CI')}\n")
        return SimpleNamespace(result=SimpleNamespace(returncode=0, stdout="", stderr=""))

    def remediate(world, actions, text):
        for action in actions:
            execute(action["advice"], world)
        return []

    stub = SimpleNamespace(
        world=World(root, project, home, home / ".apm", {"HOME": str(home)}, {}, None),
        journey={"id": "J0"},
        _remediate=remediate,
        _execute=execute,
    )
    step = {
        "n": 1,
        "env": {"CI": "true"},
        "remediate": [{"advice": "apm install --no-frozen"}],
        "rerun": ["apm install --frozen"],
    }
    # The step failed (#6510: a step with no failing command is a warning step).
    red = SimpleNamespace(result=SimpleNamespace(returncode=1))
    facts = SimpleNamespace(step=step, text="", apm=[red], record=lambda *_args: None)

    assert JourneyRun._o8a(stub, facts) == []
    assert ran.read_text(encoding="ascii").splitlines() == [
        "apm install --no-frozen CI=true",
        "apm install --frozen CI=true",
    ]
    assert "CI" not in stub.world.env


_WARNING = "[!] Skipped 1 untrusted project script(s). Run 'apm lifecycle trust' to allow them."


@pytest.mark.parametrize(
    ("works", "expected"),
    [(True, 0), (False, 1), ("recount", 1)],
    ids=["True-0", "False-1", "recount"],
)
def test_o8a_on_a_warning_step_requires_the_advice_to_clear_the_warning(
    tmp_path: Path, works: bool | str, expected: int
) -> None:
    """#6510: following a warning step's advice counts only when the rerun no longer warns;
    a remedy that changes nothing still exits 0, so exit 0 alone proves nothing."""
    from types import SimpleNamespace

    from tests.lifecycle.world.contract import World

    root = tmp_path / "world"
    project, apm_home = root / "project", root / "home" / ".apm"
    project.mkdir(parents=True)
    apm_home.mkdir(parents=True)
    world = World(root, project, root / "home", apm_home, {"APM_HOME": str(apm_home)}, {}, None)
    live_trust = apm_home / "scripts-trust.json"
    live_trust.write_bytes(b'{"projects": {}}\n')  # the journey's own trust state

    def execute(line, world=None):
        # Like 'apm lifecycle trust': the trust record lives in APM_HOME, not the project.
        trust = Path(world.env["APM_HOME"]) / "scripts-trust.json"
        if line == "apm lifecycle trust" and works:
            trust.write_text(str(world.project), encoding="utf-8")
        warns = not trust.exists() or trust.read_text(encoding="utf-8") != str(world.project)
        out = _WARNING if warns else "[*] Installed 1 APM dependency."
        if works == "recount" and line == "apm install":
            # The same remedy under a changed count: not cleared (#6746 review).
            out = _WARNING.replace("Skipped 1", "Skipped 2")
        result = SimpleNamespace(returncode=0, stdout=out, stderr="")
        return SimpleNamespace(result=result, stdout=out, stderr="")

    def remediate(world, actions, text):
        for action in actions:
            execute(action["advice"], world)
        return []

    stub = SimpleNamespace(
        world=world,
        journey={"id": "P0"},
        _remediate=remediate,
        _execute=execute,
    )
    step = {
        "n": 3,
        "remediate": [{"advice": "apm lifecycle trust"}],
        "rerun": ["apm install"],
    }
    green = SimpleNamespace(result=SimpleNamespace(returncode=0))
    facts = SimpleNamespace(step=step, text=_WARNING, apm=[green], record=lambda *_a: None)

    problems = JourneyRun._o8a(stub, facts)

    assert len(problems) == expected, problems
    assert all("still warns" in problem for problem in problems), problems
    assert live_trust.read_bytes() == b'{"projects": {}}\n', "the probe is restored"


def test_a_hint_runs_the_printed_path_not_the_normalized_transcript(tmp_path: Path) -> None:
    """A hint slot takes what the CLI printed; ``<PROJECT>`` would run a path that does not exist."""
    from types import SimpleNamespace

    root = str(tmp_path / "work" / "project")
    printed = f"\x1b[1m[i] Run 'apm install --root {root} --no-frozen' to re-lock.\x1b[0m\r\n"
    command = SimpleNamespace(
        result=SimpleNamespace(stdout=printed, stderr=""),
        stdout=printed.replace(root, "<PROJECT>"),  # the normalized transcript
        stderr="",
    )
    stub = SimpleNamespace(outputs={1: [command]})
    stub._printed = lambda n: JourneyRun._printed(stub, n)
    stub._text = lambda n: JourneyRun._text(stub, n)
    hint = {"from": 1, "advice": "apm install --root <root> --no-frozen", "values": {"<root>": "x"}}
    assert "--root <PROJECT>" in command.stdout  # what the transcript holds
    assert f"--root {root} --no-frozen'" in command.result.stdout  # what the CLI printed
    line, missing = JourneyRun._hint(stub, hint)
    assert missing == ""
    # Parsed, as the runner runs it: a native path is quoted (#6575), the argv is the same.
    assert driver.command_args(line) == ("install", "--root", root, "--no-frozen")


@pytest.mark.parametrize("path", _params())
def test_journey(path: Path, lifecycle_world, journey_twins) -> None:
    index = load_index()
    assert check_journey_file(path, index) == []
    journey = load_journey(path)
    entry = next(j for j in index["journeys"] if j["id"] == journey["id"])
    run_journey(lifecycle_world, journey, entry, twins=journey_twins)


def run_journey(
    world,
    journey: dict,
    entry: dict,
    record: Path | None = None,
    *,
    twins: Mapping[str, Path] | None = None,
) -> JourneyRun:
    """Replay *journey* (its index *entry*) in *world*, every step under its oracles.

    Without *record*, ``APM_JOURNEY_RECORD_DIR`` decides, so ``regen_goldens.py``
    re-records every caller's transcripts. *twins* (``journey_twins``) masks the
    content twins' root in transcripts.
    """
    if record is None and os.environ.get(RECORD_ENV):
        record = Path(os.environ[RECORD_ENV])
    run = JourneyRun(world, journey, entry, record)
    run.twins_root = _twins_root(twins or {})
    run.twin_origins = dict(twins or {})
    try:
        run.start()
        for step, spec in zip(journey["steps"], entry["steps"], strict=True):
            run.settle(step["n"], run.run_step(step, set(effective_oracles(entry, spec))))
        run.check_seen()
    finally:
        run.close()
    return run


@pytest.mark.lifecycle_smoke
def test_closing_a_journey_fails_when_a_serve_edit_survives(
    lifecycle_world, journey_twins, monkeypatch
) -> None:
    """The closed-world check turns red when a ``serve:`` edit outlives its journey."""
    del journey_twins
    services = lifecycle_world.services
    run = JourneyRun(lifecycle_world, {"id": "NC", "steps": []}, {}, None)
    run._serve("contoso/.github", "apm-policy.yml", "name: leaked\n", 1)
    try:
        monkeypatch.setattr(services, "restore_revisions", lambda: None)
        with pytest.raises(AssertionError, match=r"outlived journey NC: \['contoso/.github'\]"):
            run.close()
    finally:
        monkeypatch.undo()
        services.restore_revisions()
    repository = services.served_repository("contoso/.github")
    assert snapshot_refs(repository) == run._served["contoso/.github"]


def _next_world(lifecycle_world, lifecycle_template):
    """A second world cloned beside *lifecycle_world*, under the fixture's (short) root.

    On Windows ``_world_dir`` places worlds under a short root that it also
    cleans up; ``tmp_path`` would exceed Git for Windows' path limit.
    """
    world = clone(lifecycle_template, lifecycle_world.root.parent / "next")
    world.services.reset()
    return world


def test_the_next_world_clones_beside_the_fixture_world(lifecycle_template, tmp_path: Path):
    """The second world follows the fixture world's root, never ``tmp_path`` (#6385).

    On Windows ``_world_dir`` roots worlds under a short directory outside
    ``tmp_path``; here a fixture world rooted outside ``tmp_path`` stands in
    for it, so a clone placed under ``tmp_path`` turns this red on any OS.
    """
    short = Path(tempfile.mkdtemp(prefix="lw")).resolve()  # /var vs /private/var on macOS
    try:
        fixture_world = clone(lifecycle_template, short / "world")
        world = _next_world(fixture_world, lifecycle_template)
        assert world.root.parent == fixture_world.root.parent == short
        assert not world.root.is_relative_to(tmp_path)
        assert (world.project / "apm.yml").is_file()
    finally:
        remove_tree(short)


@pytest.mark.lifecycle_smoke
def test_a_journey_after_e01_starts_from_the_published_policy(
    lifecycle_world, lifecycle_template, journey_twins
) -> None:
    """No journey sees an earlier journey's upstream edit (#6385).

    E01 step 4 commits ``enforcement: block`` to the contoso/.github twin. The
    next journey on the worker, E01's first three steps in a fresh world, must
    see the published ``enforcement: warn`` policy: its setup install and its
    warn-only ``audit --ci`` pass only then.
    """
    e01 = journey_by_id("E01")
    entry = next(j for j in load_index()["journeys"] if j["id"] == "E01")
    run_journey(lifecycle_world, e01, entry, twins=journey_twins)
    world = _next_world(lifecycle_world, lifecycle_template)
    head = run_journey(
        world,
        {**e01, "steps": e01["steps"][:3]},
        {**entry, "steps": entry["steps"][:3]},
        twins=journey_twins,
    )
    audit = head.outputs[3][-1]
    output = f"{audit.stdout}\n{audit.stderr}"
    assert audit.result.returncode == 0, output
    assert "enforcement=warn" in output, output


@pytest.mark.parametrize(("path", "harness"), _variant_params())
def test_journey_harness_variant(path: Path, harness: str, lifecycle_world, journey_twins) -> None:
    """The journey replayed for another registered harness (contract section 4, step 5)."""
    index = load_index()
    journey = journey_variant(load_journey(path), harness)
    entry = next(j for j in index["journeys"] if j["id"] == journey["id"])
    run = JourneyRun(lifecycle_world, journey, entry, None)
    run.twins_root = _twins_root(journey_twins)
    run.twin_origins = dict(journey_twins)
    try:
        run.start()
        for step, spec in zip(journey["steps"], entry["steps"], strict=True):
            run.settle(
                step["n"],
                run.run_step(step, set(effective_oracles(entry, spec)) - _VARIANT_DROPPED),
            )
        run.check_seen()
    finally:
        run.close()


@pytest.mark.live
@pytest.mark.parametrize("slug", sorted(TWINS))
def test_twin_fidelity_o10(slug: str, tmp_path: Path) -> None:
    """O10 (nightly, network): the real upstream at the documented ref has the layout
    the PR tier checks twins against (``twins.twin_layouts.json``), or, for a twin
    served from this repository, the files this repository serves."""
    twin = TWINS[slug]
    upstream = tmp_path / "upstream"
    twin_layouts.clone_upstream(slug, twin.ref, upstream)
    if twin.copy_from:
        want = {
            p.relative_to(REPO / twin.copy_from).as_posix()
            for p in (REPO / twin.copy_from).rglob("*")
            if p.is_file()
        }
        got = {
            p.relative_to(upstream / twin.copy_to).as_posix()
            for p in (upstream / twin.copy_to).rglob("*")
            if p.is_file()
        }
        assert got == want
        return
    recorded = twin_layouts.recorded_layouts()[slug]
    real = twin_layouts.primitive_layout(twin_layouts.tree_files(upstream, twin.scope), twin.scope)
    assert recorded["ref"] == twin.ref
    assert twin_layouts.twin_layout_diff(recorded["layout"], real) == [], (
        f"{slug}@{twin.ref} moved: re-record with python -m tests.lifecycle.journeys.twins --record"
    )


@pytest.mark.live
def test_marketplace_twin_catalog_is_the_real_one(tmp_path: Path) -> None:
    """Nightly, network: the claude-code-plugins catalog at the tag the pages pin lists
    exactly the plugins the J05 twin records as upstream (the count the pages show)."""
    from tests.lifecycle.journeys import twins_consumer_a as consumer

    upstream = tmp_path / "upstream"
    twin_layouts.clone_upstream(consumer.CLAUDE_CODE.slug, consumer.MARKETPLACE_TAG, upstream)
    catalog = json.loads((upstream / ".claude-plugin/marketplace.json").read_text("utf-8"))
    real = [plugin["name"] for plugin in catalog["plugins"]]

    assert sorted(real) == sorted(consumer.UPSTREAM_PLUGINS), real


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX file permissions")
def test_append_preserves_existing_permissions(tmp_path: Path) -> None:
    """Append sets modes only on newly created entries under umask 002 (#7424)."""
    existing_dir = tmp_path / "existing"
    existing_dir.mkdir()
    existing_dir.chmod(0o700)

    existing_file = existing_dir / "existing.txt"
    existing_file.write_text("original", encoding="utf-8")
    existing_file.chmod(0o600)

    step = {
        "edit": [
            {"append": "$HOME/existing/existing.txt", "text": " updated"},
            {"append": "$HOME/existing/new/nested/file.txt", "text": "new"},
        ]
    }

    # Isolate the umask so the pytest worker remains unaffected.
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json, sys\n"
                "from pathlib import Path\n"
                "from types import SimpleNamespace\n"
                "from tests.lifecycle.journeys.test_journeys import JourneyRun\n"
                "world = SimpleNamespace(home=Path(sys.argv[1]))\n"
                "run = JourneyRun(world=world, journey={}, index_entry={})\n"
                "assert run._prepare(json.loads(sys.argv[2])) == []\n"
            ),
            str(tmp_path),
            json.dumps(step),
        ],
        umask=0o002,
        check=True,
        timeout=60,
    )

    new_dir = existing_dir / "new"
    nested_dir = new_dir / "nested"
    new_file = nested_dir / "file.txt"

    assert stat.S_IMODE(existing_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(existing_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(new_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(nested_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(new_file.stat().st_mode) == 0o644
    assert existing_file.read_text(encoding="utf-8") == "original updated"
    assert new_file.read_text(encoding="utf-8") == "new"
