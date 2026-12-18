"""Negative controls of the journey oracles: seeded faults each must turn red (#5511).

Every journey oracle registers at least one :class:`Control`. A control is one
scripted step in two runs: ``clean`` (what APM prints and writes when it keeps
the promise) and ``faulted`` (the same step with one seeded defect). The
oracle must pass the clean run and report a violation on the faulted one; a
control whose faulted run stays green is a survivor and fails the PR tier
(``test_negative_controls.py``).

The seed corpus is the escaped bugs of #5511, each re-introduced as the patch
of the step's observed output or project tree that the bug produced. Product
patches through the instrumented launcher wait for #6346 (design doc, lane 4).

The expected oracle set comes from committed sources (the journey catalog and
journey files, through ``journey_witnesses``), never from what ran: an oracle
with no control is red.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

# The escaped bugs #5511 names; each must seed at least one control.
SEED_CORPUS = ("#5448", "#5451", "#5453", "#5474", "#5482", "#5484", "#5485", "#5487", "#5497")

# Seed bugs whose symptom no journey step shows, each with the node that kills it.
GUARDED_SEEDS = {
    # The fast path not serving a no-op install: the receipt's ``served`` dimension.
    "#5451": "tests/quality/test_promise_obligations.py"
    "::test_a_cell_earns_no_credit_for_a_dimension_that_did_not_vary",
    # Leaked git-credential helpers: the session guard and its own control.
    "#5474": "tests/integration/test_credential_helper_isolation.py"
    "::test_guard_fails_the_session_that_leaves_a_credential_helper",
}


@dataclass(frozen=True)
class Scripted:
    """What one command printed and how it exited."""

    exit: int = 0
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True)
class Scenario:
    """One journey step as APM ran it: the step spec, the command results and the writes.

    ``replies`` answers the commands an oracle runs itself (advice, reruns,
    ``apm --help``), in order per line; an unscripted command fails the control.
    """

    step: Mapping[str, object]
    outputs: tuple[Scripted, ...]
    # Project-relative paths, or HOME-relative under ``~/``.
    writes: Mapping[str, str] = field(default_factory=dict)
    # Project files before the step; None removes one the world starts with.
    seed_files: Mapping[str, str | None] = field(default_factory=dict)
    replies: Mapping[str, tuple[Scripted, ...]] = field(default_factory=dict)
    journey: Mapping[str, object] = field(default_factory=dict)
    egress: tuple[Mapping[str, object], ...] = ()
    # Content twins the world serves (O10): slug -> edits of its authored files
    # (None removes one); ``{}`` serves the twin as authored.
    twins: Mapping[str, Mapping[str, str | None]] = field(default_factory=dict)


@dataclass(frozen=True)
class Control:
    id: str
    oracle: str
    seed: str  # an escaped bug of SEED_CORPUS, or "design[-<variant>]" for a design-doc control
    fault: str
    clean: Scenario
    faulted: Scenario
    # A known survivor: why the oracle cannot kill this fault yet. It is reported,
    # never counted as killed, and fails the gate once the oracle starts killing it.
    survivor: str = ""


_HELP = Scripted(0, "Commands:\n  install   Install packages\n  lab   Try things (experimental)\n")
_INSTALL = "apm install"
# J01 step 4: the documented first install (consumer/install-packages.md).
_SAMPLE = "apm install microsoft/apm-sample-package#v1.0.0"
_SAMPLE_DOCS = {"page": "consumer/install-packages.md", "commands": [_SAMPLE]}
_FROZEN = "apm install --frozen"
# The --help after `--` belongs to the MCP server; APM's own output is still checked.
_FORWARDED_HELP = "apm install --mcp demo -- server --help"
_INSTALLED = "[+] acme/skills #v1.0.0\n[*] Installed 1 APM dependency.\n"
_LOCK_OK = "dependencies:\n- repo_url: acme/skills\n  local_path: ../sibling\n"


def _step(n: int = 1, run: tuple[str, ...] = (_INSTALL,), **fields: object) -> dict:
    return {"n": n, "run": list(run), "exit": 0, **fields}


def _golden(journey: str, n: int, edit: tuple[str, str] | None = None) -> Scenario:
    """The committed golden transcript of *journey* step *n*, replayed as its outputs."""
    from tests.lifecycle.journeys import normalize as norm

    text = norm.golden_path(journey, n).read_text(encoding="ascii")
    if edit is not None:
        assert edit[0] in text, f"{journey} step {n} golden lacks {edit[0]!r}"
        text = text.replace(*edit)
    run: list[str] = []
    outputs: list[Scripted] = []
    streams: dict[str, list[str]] = {}
    stream = ""
    for line in text.splitlines()[1:]:
        if line.startswith("$ "):
            run.append(line[2:])
            streams = {"stdout": [], "stderr": []}
            outputs.append(Scripted())
        elif line.startswith("[exit ") and not stream:
            outputs[-1] = replace(outputs[-1], exit=int(line[6:-1]))
        elif line in ("--- stdout", "--- stderr"):
            stream = line[4:]
            continue
        else:
            streams[stream].append(line)
            outputs[-1] = replace(
                outputs[-1], **{key: "\n".join(value) for key, value in streams.items()}
            )
        if line.startswith("$ "):
            stream = ""
    return Scenario(_step(n, tuple(run)), tuple(outputs), journey={"id": journey, "golden": True})


def _control(
    oracle: str, seed: str, fault: str, clean: Scenario, survivor: str = "", **faulted: object
) -> Control:
    faulted_scenario = replace(clean, **faulted)
    return Control(f"{oracle}:{seed}", oracle, seed, fault, clean, faulted_scenario, survivor)


# A prose line holding the project path (N4 unwraps such lines for transcripts).
_AGENT_CONFIG = "Agent config for <PROJECT> is up to date.\n"
_AUDIT = "apm audit --ci"
_AUDIT_RED = "[x] lockfile-exists: apm.lock.yaml is missing. Run 'apm install' to create it.\n"
_AUDIT_GREEN = "[+] All 6 checks passed.\n"

_UNMANAGED_DENY = (
    "[x] Policy refuses 1 unmanaged file: .kiro/settings/mcp.json\n"
    "Next: run 'apm install <ref>' to track a flagged file.\n"
)
_LOCK_UNREADABLE = (
    "[x] apm.lock.yaml is not valid YAML.\n"
    "Move apm.lock.yaml aside, then run 'apm install' to regenerate apm.lock.yaml.\n"
)
_OUT_OF_SYNC = "[x] apm.yml and apm.lock.yaml are out of sync: acme/skills has no lock row.\n"

CONTROLS: tuple[Control, ...] = (
    # #5485: a monorepo sibling recorded with its absolute checkout path.
    _control(
        "KEY",
        "#5485",
        "lockfile records the sibling's absolute path",
        Scenario(
            _step(file_lines={"apm.lock.yaml": ["local_path: ../sibling"]}),
            (Scripted(0, _INSTALLED),),
            writes={"apm.lock.yaml": _LOCK_OK},
        ),
        writes={"apm.lock.yaml": _LOCK_OK.replace("../sibling", "/home/u/repo/sibling")},
    ),
    # #5484: the unparseable-lock error no longer names the exact fix.
    _control(
        "FORBID",
        "#5484",
        "the lock error falls back to the vague 'use a commit SHA' wording",
        Scenario(
            _step(run=(_FROZEN,), exit=1, forbidden_lines=["use a commit SHA"]),
            (Scripted(1, "", _LOCK_UNREADABLE),),
        ),
        outputs=(Scripted(1, "", "[x] apm.lock.yaml is not valid YAML; use a commit SHA.\n"),),
    ),
    # #5484 at an emit site of a golden step: one word of the transcript changed.
    _control(
        "O1",
        "#5484",
        "one word changed at an emit site of a golden transcript",
        _golden("J01", 4),
        outputs=_golden("J01", 4, edit=("Updated apm.yml", "Wrote apm.yml")).outputs,
    ),
    # #5510 wave 2: O1 derived on every golden command step, not only hand-listed ones.
    _control(
        "O1",
        "design",
        "one word changed in the golden of a derived (not hand-listed) O1 step",
        _golden("J07", 6),
        outputs=_golden("J07", 6, edit=("Checking for updates", "Checking for update")).outputs,
    ),
    _control(
        "O2",
        "#5484",
        "the documented fix line is reworded",
        Scenario(
            _step(run=(_FROZEN,), exit=1, docs={"output": _LOCK_UNREADABLE.splitlines()}),
            (Scripted(1, "", _LOCK_UNREADABLE),),
        ),
        outputs=(Scripted(1, "", _LOCK_UNREADABLE.replace("Move", "Remove")),),
    ),
    _control(
        "O3",
        "design",
        "a Rich fallback prints a non-ASCII check mark",
        Scenario(_step(), (Scripted(0, _INSTALLED),)),
        outputs=(Scripted(0, _INSTALLED.replace("[+]", "\u2714")),),
    ),
    _control(
        "O4",
        "design",
        "a diagnostic is printed twice",
        Scenario(_step(), (Scripted(0, _INSTALLED),)),
        outputs=(Scripted(0, _INSTALLED + "[*] Installed 1 APM dependency.\n"),),
    ),
    _control(
        "O4",
        "design-forwarded-help",
        "a diagnostic is printed twice by an install that forwards --help to its MCP server",
        Scenario(_step(run=(_FORWARDED_HELP,)), (Scripted(0, _INSTALLED),)),
        outputs=(Scripted(0, _INSTALLED + "[*] Installed 1 APM dependency.\n"),),
    ),
    _control(
        "O4",
        "design-wrapped",
        "a prose line naming a path is printed twice around another prose line",
        Scenario(_step(), (Scripted(0, _INSTALLED + _AGENT_CONFIG),)),
        outputs=(Scripted(0, _INSTALLED + _AGENT_CONFIG + "Harnesses: claude\n" + _AGENT_CONFIG),),
    ),
    # #5453: the unmanaged-files gate misses the MCP config an install writes.
    _control(
        "O5",
        "#5453",
        "a deny policy admits an install that writes an unmanaged MCP config",
        Scenario(_step(exit=1), (Scripted(1, "", _UNMANAGED_DENY),)),
        outputs=(Scripted(0, _INSTALLED),),
        writes={".kiro/settings/mcp.json": "{}\n"},
    ),
    # #5482: deny refuses Claude Code's own .claude/settings.local.json.
    _control(
        "O5",
        "#5482",
        "a deny policy refuses the harness-local .claude/settings.local.json",
        Scenario(_step(), (Scripted(0, _INSTALLED),)),
        outputs=(
            Scripted(
                1,
                "",
                _UNMANAGED_DENY.replace(".kiro/settings/mcp.json", ".claude/settings.local.json"),
            ),
        ),
    ),
    # #5487: a killed install left apm.yml without its lock row; --frozen then fails.
    _control(
        "O5",
        "#5487",
        "apm.yml keeps a package with no lock row after a killed install",
        Scenario(_step(run=(_FROZEN,)), (Scripted(0, _INSTALLED),)),
        outputs=(Scripted(1, "", _OUT_OF_SYNC),),
    ),
    _control(
        "O6",
        "design",
        "a step writes a file no output line announces",
        Scenario(
            _step(),
            (Scripted(0, _INSTALLED + "[+] .claude/skills/x/SKILL.md\n"),),
            writes={".claude/skills/x/SKILL.md": "---\nname: x\n---\n"},
        ),
        outputs=(Scripted(0, _INSTALLED),),
    ),
    # #5487: a failed install leaves apm.yml changed. Its error names apm.yml, and
    # apm.yml is in the command's generic write set; neither excuses a failing step.
    _control(
        "O6",
        "#5487",
        "a refused install leaves apm.yml changed while its error names apm.yml",
        Scenario(_step(run=(_FROZEN,), exit=1), (Scripted(1, "", _OUT_OF_SYNC),)),
        writes={"apm.yml": "name: p\ndependencies:\n  apm: [acme/skills]\n"},
    ),
    _control(
        "O7",
        "design",
        "an output suggests an experimental command",
        Scenario(_step(), (Scripted(0, _INSTALLED),), replies={"apm --help": (_HELP,)}),
        outputs=(Scripted(0, _INSTALLED + "[i] Try 'apm lab' next.\n"),),
    ),
    # #5484: the frozen refusal no longer names 'apm install' as the fix.
    _control(
        "O8a",
        "#5484",
        "the red step's remedy line is dropped",
        Scenario(
            _step(run=(_FROZEN,), exit=1, remediate=[{"advice": _INSTALL}]),
            (Scripted(1, "", _LOCK_UNREADABLE),),
            replies={_INSTALL: (Scripted(0, _INSTALLED),), _FROZEN: (Scripted(0, _INSTALLED),)},
        ),
        outputs=(Scripted(1, "", _LOCK_UNREADABLE.splitlines()[0] + "\n"),),
    ),
    _control(
        "O8b",
        "#5484",
        "the diagnostic advice no longer prints the information it promises",
        Scenario(
            _step(
                run=(_FROZEN,),
                exit=1,
                diagnose={"advice": "apm deps list", "promises": ["acme/skills  v1.0.0"]},
            ),
            (Scripted(1, "", _OUT_OF_SYNC + "Run 'apm deps list' to see the locked packages.\n"),),
            replies={
                "apm deps list": (Scripted(0, "acme/skills  v1.0.0\n"),),
                _FROZEN: (Scripted(1, "", _OUT_OF_SYNC),),
            },
        ),
        replies={
            "apm deps list": (Scripted(0, "No dependencies.\n"),),
            _FROZEN: (Scripted(1, "", _OUT_OF_SYNC),),
        },
    ),
    # #5487: a killed install left apm.yml without its lock row; audit --ci sees it,
    # install --frozen (paired in the same state) must refuse too.
    _control(
        "I3",
        "#5487",
        "install --frozen succeeds where audit --ci fails",
        Scenario(
            _step(run=(_AUDIT,), exit=1),
            (),
            replies={
                _AUDIT: (Scripted(1, _AUDIT_RED),),
                _FROZEN: (Scripted(1, "", _OUT_OF_SYNC + "Run 'apm install' to repair it.\n"),),
            },
        ),
        replies={_AUDIT: (Scripted(1, _AUDIT_RED),), _FROZEN: (Scripted(0, _INSTALLED),)},
    ),
    # #5448: a project-scope install writes into HOME (it adopted ~/apm.yml).
    _control(
        "I5",
        "#5448",
        "a project-scope install edits ~/apm.yml",
        Scenario(_step(), (), replies={_INSTALL: (Scripted(0, _INSTALLED),)}),
        writes={"~/apm.yml": "name: home\n"},
    ),
    # #5453: a deny policy admits an install, so a surface the gate forbids stays deployed.
    _control(
        "I4",
        "#5453",
        "a surface the gate does not allow stays deployed after the install",
        Scenario(_step(), (), replies={_INSTALL: (Scripted(0, _INSTALLED),)}),
        writes={".kiro/settings/mcp.json": '{"mcpServers": {"x": {}}}\n'},
    ),
    # #5448 / #5497: a project install under HOME adopts ~/apm.yml and writes there.
    _control(
        "O9",
        "#5448",
        "the install edits ~/apm.yml instead of creating ./apm.yml",
        Scenario(
            _step(run=("apm install acme/skills",), files=["apm.yml"]),
            (Scripted(0, _INSTALLED),),
            writes={"apm.yml": "name: p\n"},
            seed_files={"apm.yml": None},
        ),
        writes={},
    ),
    _control(
        "O9",
        "#5497",
        "a project install writes user-scope files into the project",
        Scenario(
            _step(files=["apm.lock.yaml"]),
            (Scripted(0, _INSTALLED),),
            writes={"apm.lock.yaml": _LOCK_OK},
        ),
        writes={"apm.lock.yaml": _LOCK_OK, ".claude/settings.json": "{}\n"},
    ),
    # #6512: a served twin drifts from its upstream's recorded primitive layout.
    _control(
        "O10",
        "design",
        "the sample-package twin's design-review prompt loses its mode key",
        Scenario(
            _step(),
            (Scripted(0, _INSTALLED),),
            twins={"microsoft/apm-sample-package": {}},
        ),
        twins={
            "microsoft/apm-sample-package": {
                ".apm/prompts/design-review.prompt.md": (
                    '---\ndescription: "Review code for design compliance"\n---\n\n'
                    "# Design Review\n\nReview the code.\n"
                )
            }
        },
    ),
    _control(
        "O11",
        "design",
        "one primitive deployed in the wrong shape (SKILL.md without description)",
        Scenario(
            _step(),
            (Scripted(0, _INSTALLED),),
            writes={".claude/skills/x/SKILL.md": "---\nname: x\ndescription: d\n---\n"},
        ),
        writes={".claude/skills/x/SKILL.md": "---\nname: x\n---\n"},
    ),
    # #6513: an inspecting command writes nothing; O11 checks the folder it names.
    _control(
        "O11",
        "design-named-folder",
        "the plugin tree a command names holds a plugin.json without a name",
        Scenario(
            _step(run=("apm deps list",)),
            (Scripted(0, "[i] 1 native plugin(s) activated from .agents/plugins: p\n"),),
            seed_files={".agents/plugins/p/.claude-plugin/plugin.json": '{"name": "p"}\n'},
        ),
        seed_files={".agents/plugins/p/.claude-plugin/plugin.json": '{"version": "1"}\n'},
    ),
    # #6513 (VL): a native plugin command under the named folder is checked as a
    # Claude command, so unsupported frontmatter there is never skipped.
    _control(
        "O11",
        "design-plugin-command",
        "a native plugin command carries frontmatter Claude Code does not read",
        Scenario(
            _step(run=("apm deps list",)),
            (Scripted(0, "[i] 1 native plugin(s) activated from .agents/plugins: p\n"),),
            seed_files={
                ".agents/plugins/p/.claude-plugin/plugin.json": '{"name": "p"}\n',
                ".agents/plugins/p/commands/go.md": "---\ndescription: Go\n---\nGo.\n",
            },
        ),
        seed_files={
            ".agents/plugins/p/.claude-plugin/plugin.json": '{"name": "p"}\n',
            ".agents/plugins/p/commands/go.md": "---\ndescription: Go\nbogus: 1\n---\nGo.\n",
        },
    ),
    # #6513: an output that names no folder never passes O11 by checking nothing.
    _control(
        "O11",
        "design-silent-output",
        "the inspecting command prints no folder, so O11 has nothing to check",
        Scenario(
            _step(run=("apm deps list",)),
            (Scripted(0, "[i] 1 native plugin(s) activated from .agents/plugins: p\n"),),
            seed_files={".agents/plugins/p/.claude-plugin/plugin.json": '{"name": "p"}\n'},
        ),
        outputs=(Scripted(0, "[i] 1 native plugin(s) activated: p\n"),),
    ),
    _control(
        "O12",
        "design",
        "a request reaches a host the world does not serve",
        Scenario(
            _step(), (Scripted(0, _INSTALLED),), egress=({"host": "github.com", "status": 200},)
        ),
        egress=({"host": "github.com", "status": 200}, {"host": "evil.example", "status": 502}),
    ),
    _control(
        "O13",
        "design",
        "the docs fence command is not the command the step runs",
        Scenario(_step(run=(_SAMPLE,), docs=_SAMPLE_DOCS), (Scripted(0, _INSTALLED),)),
        step=_step(run=(_SAMPLE + " --update",), docs=_SAMPLE_DOCS),
    ),
)
