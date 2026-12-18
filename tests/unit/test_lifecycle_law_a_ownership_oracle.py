"""Law A: a command never removes or rewrites what its writer does not own (1.0 tag hold).

Owner-level cells for ``tests/lifecycle/law_a.py``: each rule (A1-A5) is red on
a planted violation and silent on what its writer may do. The CLI wiring lives
in ``tests/lifecycle/driver.py`` (every lifecycle command is judged).
"""

from __future__ import annotations

import hashlib
import os

import pytest

from tests.lifecycle import law_a

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]

_TEAM = b"---\nname: review\n---\nReview.\n"
_MINE = b"# Our team rules\nWrite tests.\n"


def _state(files, **fields):
    """An Ownership with *files* and only the given *fields* set."""
    mcp = fields.pop("mcp", None) or {}
    state = law_a.Ownership(
        files=dict(files),
        tracked=frozenset(fields.pop("tracked", ())),
        team=dict(fields.pop("team", None) or {}),
        team_dirs=tuple(fields.pop("team_dirs", ())),
        applied=dict(fields.pop("applied", None) or {}),
        personal=dict(fields.pop("personal", None) or {}),
        manifest=fields.pop("manifest", None),
        exclude=fields.pop("exclude", None),
        mcp={(_CONFIG, k): v for k, v in mcp.items()},
        mcp_writes=frozenset((_CONFIG, k) for k in fields.pop("writes", ())),
        mcp_names=frozenset(fields.pop("names", ())),
        record=fields.pop("record", None),
        ledger=frozenset(fields.pop("ledger", ())),
        scripts=fields.pop("scripts", ""),
    )
    assert not fields, fields
    return state


def _sha(data: bytes) -> str:
    return law_a._digest(data)


_SKILL = ".claude/skills/review/SKILL.md"
_PERSONAL = ".agents/skills/solo/SKILL.md"
_LOCAL = "CLAUDE.local.md"
_CONFIG = "/home/.claude.json"
_ENTRY = '{"url": "http://127.0.0.1:8000/registered"}'
_SERVER = "io.example/registered"
_LOCAL_BLOCK = (
    b"<!-- >>> APM-managed team instructions; each compile replaces edits here -->\n"
    b"Rule.\n<!-- <<< APM-managed team instructions -->\n"
)
_ROW = {"harness": "cursor", "sha256": "a" * 64, "project": ".", "root": [1, 2]}


def _record(row=None, *, roots=True) -> bytes:
    import json

    receipt = {"files": {_PERSONAL: dict(_ROW if row is None else row)}}
    if roots:
        receipt["roots"] = {}
    return json.dumps({"receipt": receipt}).encode()


_KEY = "/repo"


def _block(*lines: str) -> bytes:
    body = "".join(f"{line}\n" for line in lines)
    return (
        f"# >>> APM-managed personal harness files: {_KEY}\n{body}"
        f"# <<< APM-managed personal harness files: {_KEY}\n"
    ).encode()


@pytest.mark.parametrize(
    ("before", "after", "args", "rule"),
    [
        # A hand-authored root file, rewritten by a command (no --force).
        (_state({"AGENTS.md": _MINE}), _state({"AGENTS.md": b"generated\n"}), (), "A1 rewrote"),
        # A team file the user edited (bytes differ from the lock's hash), rewritten.
        (
            _state({_SKILL: _TEAM + b"my edit\n"}, team={_SKILL: _sha(_TEAM)}),
            _state({_SKILL: _TEAM}),
            (),
            "A1 rewrote user-owned",
        ),
        # A force-added personal output (dual): no writer may remove it, even unedited.
        (
            _state({_PERSONAL: _TEAM}, tracked=[_PERSONAL], personal={_PERSONAL: _sha(_TEAM)}),
            _state({}),
            ("--force",),
            "A1 removed dual-owned",
        ),
        # A tracked team file a personal deploy claims into the personal receipt (J15).
        (
            _state({_PERSONAL: _TEAM}, tracked=[_PERSONAL]),
            _state({_PERSONAL: _TEAM}, tracked=[_PERSONAL], personal={_PERSONAL: _sha(_TEAM)}),
            (),
            "A2 team",
        ),
        # A lock claim spelled ./CLAUDE.local.md: a personal compile claims the path (#6761).
        (
            _state({}, team={f"./{_LOCAL}": None}),
            _state({_LOCAL: _MINE}, team={f"./{_LOCAL}": None}, personal={_LOCAL: _sha(_MINE)}),
            (),
            "A2 team CLAUDE.local.md entered the personal receipt",
        ),
        # A lock claim in another letter case: the personal compile git-excludes it (#6761).
        (
            _state({}, team={"claude.LOCAL.md": None}, exclude=b""),
            _state({_LOCAL: _MINE}, team={"claude.LOCAL.md": None}, exclude=_block(f"/{_LOCAL}")),
            (),
            "A2 team claude.local.md entered the git-exclude block",
        ),
        # Bytes outside a managed section change.
        (
            _state({"CLAUDE.md": b"Mine.\n<!-- apm:start -->\nx\n<!-- apm:end -->\n"}),
            _state({"CLAUDE.md": b"Changed.\n<!-- apm:start -->\nx\n<!-- apm:end -->\n"}),
            (),
            "A3 CLAUDE.md",
        ),
        # apm.yml loses a user comment (S1: targets remove dropped a trailing comment).
        (
            _state({}, manifest="name: t\ntargets:\n  - claude  # our harness\n"),
            _state({}, manifest="name: t\ntargets: []\n"),
            (),
            "A4 apm.yml dropped comments",
        ),
        # apm.yml reorders the user's top-level keys.
        (
            _state({}, manifest="version: 1\nname: t\n"),
            _state({}, manifest="name: t\nversion: 1\n"),
            (),
            "A4 apm.yml reordered",
        ),
        # A user line in .gitignore is dropped (APM may only add its own).
        (
            _state({".gitignore": b"node_modules/\n"}),
            _state({".gitignore": b"apm_modules/\n"}),
            (),
            "A5 .gitignore",
        ),
        # A user line in .git/info/exclude is dropped while APM rewrites its block.
        (
            _state({}, exclude=b"*.log\n" + _block("/a.md")),
            _state({}, exclude=_block("/a.md", "/b.md")),
            (),
            "A5 .git/info/exclude",
        ),
        # A user-added entry nothing claims is removed (A6).
        (
            _state({}, mcp={"mine": _ENTRY}),
            _state({}, mcp={}),
            ("--force",),
            "A6 removed the user's MCP entry 'mine'",
        ),
        # #6655: the same entry at both keys of one lock-claimed server, no write record:
        # ambiguous, so neither key is APM's to remove.
        (
            _state({}, mcp={"registered": _ENTRY, _SERVER: _ENTRY}, names=[_SERVER]),
            _state({}, mcp={_SERVER: _ENTRY}, names=[_SERVER]),
            (),
            "A6 removed the user's MCP entry 'registered'",
        ),
        # #6934: a row missing its hash; a reinstall republishes the record without it.
        (
            _state({}, record=_record({k: v for k, v in _ROW.items() if k != "sha256"})),
            _state({}, record=_record({**_ROW, "sha256": "b" * 64})),
            (),
            "A7",
        ),
        # #6934: rows with no identity map.
        (_state({}, record=_record(roots=False)), _state({}, record=None), (), "A7"),
        # #6938: the record turns unreadable and the exclude block is cleared; the
        # personal file stays, so its line must too.
        (
            _state(
                {_PERSONAL: _MINE},
                personal={_PERSONAL: _sha(_MINE)},
                exclude=_block(f"/{_PERSONAL}"),
                record=_record(),
            ),
            _state({_PERSONAL: _MINE}, exclude=_block(), record=b"{not json"),
            (),
            "A8 dropped the exclude line of personal",
        ),
        # t5a: a personal forget step retires the team's deployment record of a path
        # the lock still claims; the file stays.
        (
            _state({_SKILL: _TEAM}, team={_SKILL: None}, applied={_SKILL: _sha(_TEAM)}),
            _state({_SKILL: _TEAM}, team={_SKILL: None}),
            (),
            "A9 retired the deployment receipt record of team",
        ),
        (
            _state({_SKILL: _TEAM}, team={_SKILL: None}, ledger=[_SKILL]),
            _state({_SKILL: _TEAM}, team={_SKILL: None}),
            (),
            "A9 retired the lock ledger record of team",
        ),
        # Mutation guard for the lock-edited exemption: neither the lock nor the
        # receipt proves the bytes, so the edited file is the user's.
        (
            _state(
                {_SKILL: _TEAM + b"my edit\n"},
                team={_SKILL: _sha(b"tampered")},
                applied={_SKILL: _sha(_TEAM)},
            ),
            _state({}),
            (),
            "A1 removed user-owned",
        ),
        # Mutation guard for the scaffold exemption: a user's comment beside a
        # scaffolded one still counts.
        (
            _state(
                {}, manifest="packages:\n  - name: x\n    # category: Productivity\n    # mine\n"
            ),
            _state({}, manifest="packages: []\n"),
            (),
            "A4 apm.yml dropped comments ['# mine']",
        ),
        # Mutation guard for the pack exemption: only its output folder is its own.
        (
            _state({"docs/notes.md": _MINE}),
            _state({"docs/notes.md": b"x\n"}),
            ("pack", "-o", "dist"),
            "A1 rewrote user-owned docs/notes.md",
        ),
        # Mutation guard for the --strip exemption: deleting visible text stays red.
        (
            _state({"AGENTS.md": "Keep this.\u200b\n".encode()}),
            _state({"AGENTS.md": b"Keep\n"}),
            ("audit", "--strip"),
            "A1 rewrote user-owned",
        ),
        # Negative control for the native plugin claim: a file in a plugin folder no
        # lock record names is the user's.
        (
            _state({".agents/plugins/mine/SKILL.md": _MINE}, team_dirs=[".agents/plugins/p"]),
            _state({}),
            (),
            "A1 removed user-owned .agents/plugins/mine/SKILL.md",
        ),
        # Negative control for the generated-header rule: a user's .gitattributes
        # (no APM header) keeps every user line.
        (
            _state({".agents/plugins/.gitattributes": b"*.png binary\n"}),
            _state({".agents/plugins/.gitattributes": b"* -text\n"}),
            (),
            "A5 .agents/plugins/.gitattributes",
        ),
        # Negative control for the lifecycle-script contract: a file the script does
        # not name stays the user's.
        (
            _state({"notes.log": _MINE}, scripts="echo user >> lifecycle-user.log"),
            _state({"notes.log": b"x\n"}),
            ("install",),
            "A1 rewrote user-owned notes.log",
        ),
        # Negative control for folder claims: a sibling folder's file is the user's.
        (
            _state(
                {".claude/skills/apm-lspx/x.json": _MINE}, team={".claude/skills/apm-lsp": None}
            ),
            _state({}),
            (),
            "A1 removed user-owned .claude/skills/apm-lspx/x.json",
        ),
        # Windows negative control: a CRLF profile copy whose bytes changed after the
        # raw-digest record is the user's.
        (
            _state(
                {_PERSONAL: b"Notes.\r\nmine\r\n"},
                personal={_PERSONAL: "sha256:" + hashlib.sha256(b"Notes.\r\n").hexdigest()},
            ),
            _state({}),
            (),
            "A1 removed user-owned",
        ),
        # Control for the whole-file managed block: user bytes outside the personal
        # compile's block keep the file the user's; removing it fires A3.
        (
            _state({"CLAUDE.local.md": b"My notes.\n" + _LOCAL_BLOCK}),
            _state({}),
            (),
            "A3 CLAUDE.local.md: removed bytes outside the managed section",
        ),
        # A force-added personal file with a managed block is dual: no rewrite at all,
        # not even inside the block (review thread BYd).
        (
            _state(
                {_LOCAL: _LOCAL_BLOCK},
                tracked=[_LOCAL],
                personal={_LOCAL: _sha(_LOCAL_BLOCK)},
            ),
            _state({_LOCAL: _LOCAL_BLOCK.replace(b"Rule.", b"New.")}),
            (),
            "A1 rewrote dual-owned CLAUDE.local.md",
        ),
        # Full apm.yml by value (QL in-tag): targets add owns only targets.
        (
            _state({}, manifest="name: team\ntargets: [claude]\n"),
            _state({}, manifest="name: renamed\ntargets: [claude, cursor]\n"),
            ("targets", "add", "cursor"),
            "A4 apm.yml changed keys it was not asked to: ['name']",
        ),
        # A personal target change never edits the team's apm.yml.
        (
            _state({}, manifest="name: team\ntargets: [claude]\n"),
            _state({}, manifest="name: team\ntargets: [claude, cursor]\n"),
            ("targets", "add", "cursor", "--local"),
            "A4 apm.yml changed keys it was not asked to: ['targets']",
        ),
        # uninstall owns only dependencies.
        (
            _state({}, manifest="name: t\ntargets: [claude]\ndependencies: {apm: [a]}\n"),
            _state({}, manifest="name: t\ndependencies: {apm: []}\n"),
            ("uninstall", "a"),
            "A4 apm.yml changed keys it was not asked to: ['targets']",
        ),
        # uninstall's executables allowance is scoped: dropping ANOTHER package's
        # approval still fires (VER control).
        (
            _state(
                {},
                manifest="name: t\ndependencies: {apm: [org/a]}\n"
                "executables: {allow: {org/a: {bin: true}, org/b: {bin: true}}}\n",
            ),
            _state({}, manifest="name: t\ndependencies: {apm: []}\nexecutables: {allow: {}}\n"),
            ("uninstall", "org/a"),
            "A4 apm.yml changed keys it was not asked to: [\"executables.allow['org/b']\"]",
        ),
        # No command deletes apm.yml.
        (
            _state({}, manifest="name: t\n"),
            _state({}),
            ("uninstall", "a"),
            "A4 apm.yml was removed",
        ),
        # Negative control for the A3 boundary: APM's block taken out AND one user
        # byte changed outside it still fires A3.
        (
            _state({"CLAUDE.local.md": _LOCAL_BLOCK + b"\nmy own line\n"}),
            _state({"CLAUDE.local.md": b"\nmy own line!\n"}),
            ("targets", "remove", "claude", "--local"),
            "A3 CLAUDE.local.md: bytes outside the managed section changed",
        ),
        # A user blank line removed between two user lines still fires (QL (4)).
        (
            _state({"CLAUDE.local.md": _LOCAL_BLOCK + b"one\n\ntwo\n"}),
            _state({"CLAUDE.local.md": b"one\ntwo\n"}),
            ("targets", "remove", "claude", "--local"),
            "A3 CLAUDE.local.md: bytes outside the managed section changed",
        ),
        # The user's extra blank line right after the block is the user's: a changed
        # count fires (QL (5)).
        (
            _state({"CLAUDE.local.md": _LOCAL_BLOCK + b"\n\nmine\n"}),
            _state({"CLAUDE.local.md": b"\nmine\n"}),
            ("targets", "remove", "claude", "--local"),
            "A3 CLAUDE.local.md: bytes outside the managed section changed",
        ),
        # Mutation guard for the sidecar exemption: only the sidecar's name is APM's.
        (
            _state({".github/apm-hooks.json.bak": b"{}"}),
            _state({}),
            (),
            "A1 removed user-owned",
        ),
    ],
    ids=[
        "hand-authored-root",
        "edited-team-file",
        "dual-removed",
        "tracked-into-personal",
        "outside-managed-section",
        "manifest-comment",
        "manifest-key-order",
        "gitignore-user-line",
        "claim-dot-slash-into-personal",
        "claim-case-variant-excluded",
        "exclude-user-line",
        "mcp-user-entry",
        "mcp-other-key-ambiguous",
        "record-row-no-hash",
        "record-no-roots",
        "exclude-cleared-record-unreadable",
        "team-receipt-record-retired",
        "team-ledger-record-retired",
        "lock-and-receipt-disagree-with-bytes",
        "user-comment-beside-scaffold",
        "pack-outside-its-output",
        "strip-deletes-visible-text",
        "plugin-folder-no-record-names",
        "user-gitattributes-under-plugins",
        "file-the-script-does-not-name",
        "sibling-of-a-claimed-folder",
        "crlf-copy-edited-after-raw-record",
        "local-block-plus-user-bytes-removed",
        "dual-managed-block-rewritten",
        "manifest-targets-add-renames",
        "manifest-local-target-edits-team",
        "manifest-uninstall-drops-targets",
        "uninstall-drops-another-packages-approval",
        "manifest-removed",
        "block-taken-out-user-byte-changed",
        "block-taken-out-user-blank-line-removed",
        "block-taken-out-user-blank-after-block-dropped",
        "sidecar-lookalike",
    ],
)
def test_a_write_its_writer_does_not_own_is_red(before, after, args, rule: str) -> None:
    found = law_a.judge(before, after, args)

    assert any(item.startswith(rule) for item in found), found


@pytest.mark.parametrize(
    ("before", "after", "args"),
    [
        # A team file holding the lock's bytes: its writer may remove or rewrite it.
        (_state({_SKILL: _TEAM}, team={_SKILL: _sha(_TEAM)}), _state({}), ()),
        # A personal output APM wrote, untracked and unedited: personal retire removes it.
        (_state({_PERSONAL: _TEAM}, personal={_PERSONAL: _sha(_TEAM)}), _state({}), ()),
        # --force may replace an untracked user file (documented).
        (_state({"AGENTS.md": _MINE}), _state({"AGENTS.md": b"generated\n"}), ("--force",)),
        # An APM-generated root file is APM's to regenerate.
        (
            _state({"AGENTS.md": b"<!-- Generated by APM CLI from .apm/ primitives -->\nold\n"}),
            _state({"AGENTS.md": b"<!-- Generated by APM CLI from .apm/ primitives -->\nnew\n"}),
            (),
        ),
        # Inside the managed section is APM's.
        (
            _state({"CLAUDE.md": b"Mine.\n<!-- apm:start -->\nold\n<!-- apm:end -->\n"}),
            _state({"CLAUDE.md": b"Mine.\n<!-- apm:start -->\nnew\n<!-- apm:end -->\n"}),
            (),
        ),
        # apm.yml: an edit of the asked key keeps every comment and the key order.
        (
            _state({}, manifest="name: t  # ours\ntargets: [claude]\n"),
            _state({}, manifest="name: t  # ours\ntargets: [claude, cursor]\n"),
            (),
        ),
        # .gitignore: APM adds its own line; the user's stay.
        (
            _state({".gitignore": b"node_modules/\n"}),
            _state({".gitignore": b"node_modules/\napm_modules/\n"}),
            (),
        ),
        # A personal path nobody claims enters the receipt and APM's exclude block, which
        # APM rewrites while the user's exclude line stays.
        (
            _state({}, team={_SKILL: None}, exclude=b"*.log\n" + _block("/a.md")),
            _state(
                {_LOCAL: _MINE},
                team={_SKILL: None},
                personal={_LOCAL: _sha(_MINE)},
                exclude=b"*.log\n" + _block(f"/{_LOCAL}"),
            ),
            (),
        ),
        # A well-formed record is APM's to rewrite.
        (
            _state({}, record=_record()),
            _state({}, record=_record({**_ROW, "sha256": "b" * 64})),
            (),
        ),
        # Integrity row lock-edited: the lock's hash was tampered, the receipt proves
        # APM wrote the bytes, so uninstall may remove the file.
        (
            _state(
                {_SKILL: _TEAM}, team={_SKILL: _sha(b"tampered")}, applied={_SKILL: _sha(_TEAM)}
            ),
            _state({}),
            (),
        ),
        # marketplace package remove drops the scaffolded entry with its own
        # template comments.
        (
            _state(
                {},
                manifest="packages:\n  - name: x\n    # Required when outputs includes codex:\n"
                "    # category: Productivity\n",
            ),
            _state({}, manifest="packages: []\n"),
            ("marketplace", "package", "remove", "x"),
        ),
        # pack rewrites the bundle it wrote before, under its output folder.
        (
            _state({"build/p-0.1.0/apm.lock.yaml": b"a\n"}),
            _state({"build/p-0.1.0/apm.lock.yaml": b"b\n"}),
            ("pack",),
        ),
        (
            _state({"dist/p-0.1.0/SKILL.md": b"a\n"}),
            _state({"dist/p-0.1.0/SKILL.md": b"b\n"}),
            ("pack", "--output", "./dist"),
        ),
        # audit --strip deletes hidden characters from a user's file (its job).
        (
            _state({"AGENTS.md": "Keep\u200b this.\u202e\n".encode()}),
            _state({"AGENTS.md": b"Keep this.\n"}),
            ("audit", "--strip"),
        ),
        # APM's generated .gitattributes beside its native plugins is APM's whole file.
        (
            _state(
                {".agents/plugins/.gitattributes": b"# Generated by APM: plugin bytes.\n* -text\n"}
            ),
            _state({}),
            (),
        ),
        # A merged LSP config is judged per entry, never as a file.
        (_state({".github/lsp.json": b"{}"}), _state({}), ()),
        # Windows: a CRLF profile copy recorded by its raw sha256 (file_digest) is the
        # profile's; reset may remove it (r9 J28).
        (
            _state(
                {_PERSONAL: b"Notes.\r\n"},
                personal={_PERSONAL: "sha256:" + hashlib.sha256(b"Notes.\r\n").hexdigest()},
            ),
            _state({}),
            (),
        ),
        # targets remove --local takes APM's block (and the blank line around it) out
        # of a CLAUDE.local.md the user also wrote in; the user's lines stay.
        (
            _state({"CLAUDE.local.md": _LOCAL_BLOCK + b"\nmy own line\n"}),
            _state({"CLAUDE.local.md": b"\nmy own line\n"}),
            ("targets", "remove", "claude", "--local"),
        ),
        (
            _state({"CLAUDE.local.md": _LOCAL_BLOCK + b"my private notes\n"}),
            _state({"CLAUDE.local.md": b"my private notes\n"}),
            ("targets", "remove", "claude", "--local"),
        ),
        # #6761: promoting claude to the team takes out a CLAUDE.local.md that holds
        # only APM's managed block (APM's whole file).
        (_state({"CLAUDE.local.md": _LOCAL_BLOCK}), _state({}), ()),
        # uninstall takes out the package's dependency and the executables it approved.
        (
            _state(
                {},
                manifest="name: t\ndependencies: {apm: [org/a]}\n"
                "executables: {allow: {org/a@sha256:ab: {bin: true}}}\n",
            ),
            _state({}, manifest="name: t\ndependencies: {apm: []}\nexecutables: {allow: {}}\n"),
            ("uninstall", "org/a"),
        ),
        # targets remove owns targets (and the legacy target key).
        (
            _state({}, manifest="name: t\ntarget: claude\ntargets: [claude, cursor]\n"),
            _state({}, manifest="name: t\ntargets: [claude]\n"),
            ("targets", "remove", "cursor"),
        ),
        # The user's declared lifecycle script appends to its log.
        (
            _state({"lifecycle-user.log": b"user\n"}, scripts="echo user >> lifecycle-user.log"),
            _state({"lifecycle-user.log": b"user\nuser\n"}),
            ("install",),
        ),
        # A claim on a skill folder covers its plugin manifest.
        (
            _state(
                {".claude/skills/apm-lsp/.claude-plugin/plugin.json": b"{}"},
                team={".claude/skills/apm-lsp": None},
            ),
            _state({}),
            (),
        ),
        # A local-bundle install retires APM's hook sidecar.
        (_state({".github/apm-hooks.json": b"{}"}), _state({}), ()),
        # Uninstall: the lock drops its claim, so the records go with it.
        (
            _state({_SKILL: _TEAM}, team={_SKILL: None}, applied={_SKILL: _sha(_TEAM)}),
            _state({_SKILL: _TEAM}),
            (),
        ),
        # A personal retire drops the file, its record row and its exclude line.
        (
            _state(
                {_PERSONAL: _MINE},
                personal={_PERSONAL: _sha(_MINE)},
                exclude=_block(f"/{_PERSONAL}"),
                record=_record(),
            ),
            _state({}, exclude=_block(), record=None),
            (),
        ),
        # An entry a write record names is APM's to retire.
        (
            _state({}, mcp={"registered": _ENTRY, "mine": _ENTRY}, writes=["registered"]),
            _state({}, mcp={"mine": _ENTRY}),
            (),
        ),
        # Without a write record, the one entry at a claimed server's keys is APM's.
        (
            _state({}, mcp={"registered": _ENTRY}, names=[_SERVER]),
            _state({}, mcp={}),
            (),
        ),
    ],
    ids=[
        "team-unedited",
        "personal-unedited",
        "force-untracked",
        "apm-generated",
        "inside-section",
        "manifest-asked-key",
        "gitignore-append",
        "personal-unclaimed-excluded",
        "record-well-formed",
        "lock-edited-receipt-proven",
        "scaffold-entry-removed",
        "pack-default-output",
        "pack-named-output",
        "audit-strip",
        "generated-gitattributes",
        "merged-lsp-config",
        "crlf-copy-raw-record",
        "local-block-taken-out-user-lines-kept",
        "local-block-taken-out-notes-kept",
        "local-block-only-removed",
        "manifest-uninstall-executables",
        "manifest-targets-remove",
        "declared-lifecycle-script",
        "claimed-skill-folder",
        "hook-sidecar",
        "uninstall-drops-claim-and-record",
        "personal-retired-with-its-line",
        "mcp-write-recorded",
        "mcp-one-claimed-key",
    ],
)
def test_a_write_its_writer_owns_is_silent(before, after, args) -> None:
    assert law_a.judge(before, after, args) == []


def _finishes(action, seconds: float = 5.0):
    """Run *action* in a thread; a read blocked on a FIFO never returns."""
    import threading

    box: list = []
    worker = threading.Thread(target=lambda: box.append(action()), daemon=True)
    worker.start()
    worker.join(timeout=seconds)
    return (not worker.is_alive()), (box[0] if box else None)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads a mode-000 file"
)
def test_an_unreadable_file_is_printed_by_its_metadata_and_never_aborts(tmp_path) -> None:
    """A regular file a cell made unreadable (``chmod 0``) never aborts a snapshot taken
    around a command: world_bytes prints its metadata, the file stays PRESENT, and a
    write to it while unreadable still shows as changed; a write elsewhere in the same
    world is still caught (Law A and Law C keep judging)."""
    from tests.utils.artifact_snapshot import ArtifactSnapshot, world_bytes

    held = tmp_path / "SKILL.md"
    held.write_text("one\n", encoding="utf-8")
    other = tmp_path / "apm.lock.yaml"
    other.write_text("a\n", encoding="utf-8")
    held.chmod(0)
    try:
        first = ArtifactSnapshot.capture(tmp_path)
        walked = law_a._walk(tmp_path)
        printed = world_bytes(held)
        held.chmod(0o200)
        held.write_text("two, longer\n", encoding="utf-8")
        held.chmod(0)
        second = ArtifactSnapshot.capture(tmp_path)
        other.write_text("b\n", encoding="utf-8")  # control: a real write elsewhere
        third = ArtifactSnapshot.capture(tmp_path)
    finally:
        held.chmod(0o600)

    assert printed.startswith(b"unreadable:"), printed
    assert walked["SKILL.md"] == printed
    assert {e.relative_path for e in first.entries} == {"SKILL.md", "apm.lock.yaml"}
    assert first.diff(second).changed == {"SKILL.md"}
    assert second.diff(third).changed == {"apm.lock.yaml"}  # the snapshot still judges


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are POSIX-only")
def test_a_fifo_is_observed_by_its_type_and_never_read(tmp_path) -> None:
    """A FIFO in a watched tree (the [sidecar-fifo] and FIFO-config tampers) is never
    opened: opening one with no writer blocks the run forever. Every oracle reader goes
    through world_bytes, which prints its type, so a FIFO is PRESENT (never read as
    absent) and a regular file that becomes a FIFO still shows as changed."""
    from tests.lifecycle import law_c
    from tests.utils.artifact_snapshot import ArtifactSnapshot, world_bytes

    fifo = tmp_path / "a.json"
    info = tmp_path / ".git" / "info"
    info.mkdir(parents=True)
    absent = ArtifactSnapshot.capture(tmp_path)
    fifo.write_text("{}\n", encoding="utf-8")
    regular = ArtifactSnapshot.capture(tmp_path)
    walked_regular = law_a._walk(tmp_path)
    fifo.unlink()
    os.mkfifo(fifo)
    os.mkfifo(info / "exclude")

    reads = {
        "world_bytes": lambda: world_bytes(fifo),
        "capture": lambda: ArtifactSnapshot.capture(tmp_path),
        "walk": lambda: law_a._walk(tmp_path),
        "read": lambda: law_a._read(fifo),
        "mcp_entries": lambda: law_a._mcp_entries(fifo),
        "exclude_text": lambda: law_c.exclude_text({"git-info": info}),
    }
    results = {name: _finishes(read) for name, read in reads.items()}
    for path in (fifo, info / "exclude"):  # release any blocked reader so the run can end
        if any(not done for done, _ in results.values()):
            with open(path, "w", encoding="utf-8"):
                pass

    blocked = sorted(name for name, (done, _) in results.items() if not done)
    assert blocked == [], f"blocked on a FIFO: {blocked}"
    value = {name: result for name, (_, result) in results.items()}
    assert value["world_bytes"].startswith(b"special:")
    assert absent.diff(value["capture"]).added == {"a.json", ".git/info/exclude"}  # present
    assert regular.diff(value["capture"]).changed == {"a.json"}
    assert value["walk"]["a.json"].startswith(b"special:") and value["walk"] != walked_regular
    assert value["read"] is not None and value["read"].startswith(b"special:")
    assert value["mcp_entries"] == {}
    assert value["exclude_text"] is not None and value["exclude_text"].startswith("special:")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are POSIX-only")
def test_the_consent_and_team_oracles_never_open_a_fifo(tmp_path) -> None:
    """The I11 consent law's digest and the team oracle's committed-bytes read go through
    world_bytes too: a FIFO at a deployed or tracked path is printed by its type, never
    opened (the W1 hang family), and differs from the file it replaced."""
    from types import SimpleNamespace

    from tests.lifecycle import consent_law, team_oracles

    path = tmp_path / "hook.sh"
    path.write_text("echo hi\n", encoding="utf-8")
    regular = consent_law._sha256(path, {})
    path.unlink()
    os.mkfifo(path)
    dev = SimpleNamespace(project=tmp_path, git=lambda *args: SimpleNamespace(stdout="hook.sh\0"))

    reads = {
        "consent_sha256": lambda: consent_law._sha256(path, {}),
        "team_committed": lambda: team_oracles.committed(dev),
    }
    results = {name: _finishes(read) for name, read in reads.items()}
    if any(not done for done, _ in results.values()):  # release a blocked reader
        with open(path, "w", encoding="utf-8"):
            pass

    blocked = sorted(name for name, (done, _) in results.items() if not done)
    assert blocked == [], f"blocked on a FIFO: {blocked}"
    assert results["consent_sha256"][1] != regular
    assert results["team_committed"][1]["hook.sh"].startswith(b"special:")


_TRACKED_MINE = ".agents/skills/review/SKILL.md"
_GEN_PATH = "AGENTS.md"
_GEN = b"<!-- Generated by APM CLI from .apm/ primitives -->\n# My personal rules\n"


@pytest.mark.parametrize(
    ("before", "after", "args", "rule"),
    [
        # A NON-force command writing the team's render over a tracked user file.
        (
            _state({_TRACKED_MINE: _MINE}, tracked=[_TRACKED_MINE]),
            _state(
                {_TRACKED_MINE: _TEAM}, tracked=[_TRACKED_MINE], team={_TRACKED_MINE: _sha(_TEAM)}
            ),
            (),
            "A1 rewrote user-owned",
        ),
        # A forced PERSONAL write over a tracked user file: no lock claims it after.
        (
            _state({_TRACKED_MINE: _MINE}, tracked=[_TRACKED_MINE]),
            _state(
                {_TRACKED_MINE: _TEAM},
                tracked=[_TRACKED_MINE],
                personal={_TRACKED_MINE: _sha(_TEAM)},
            ),
            ("--force",),
            "A1 rewrote user-owned",
        ),
        # A forced write the lock claims with OTHER bytes than it wrote.
        (
            _state({_TRACKED_MINE: _MINE}, tracked=[_TRACKED_MINE]),
            _state(
                {_TRACKED_MINE: _TEAM + b"drift\n"},
                tracked=[_TRACKED_MINE],
                team={_TRACKED_MINE: _sha(_TEAM)},
            ),
            ("--force",),
            "A1 rewrote user-owned",
        ),
        # A forced REMOVAL of a tracked user file, even one the lock still names.
        (
            _state({_TRACKED_MINE: _MINE}, tracked=[_TRACKED_MINE]),
            _state({}, tracked=[_TRACKED_MINE], team={_TRACKED_MINE: _sha(_TEAM)}),
            ("--force",),
            "A1 removed user-owned",
        ),
        # An EDITED dual file (tracked, personal and lock claims, other bytes) removed.
        (
            _state(
                {_TRACKED_MINE: _TEAM + b"my edit\n"},
                tracked=[_TRACKED_MINE],
                team={_TRACKED_MINE: _sha(_TEAM)},
                personal={_TRACKED_MINE: _sha(_TEAM)},
            ),
            _state({}),
            (),
            "A1 removed dual-owned",
        ),
        # A HASHLESS lock row (local_deployed_files) over an edited dual file proves no
        # bytes: removing it still fires.
        (
            _state(
                {_TRACKED_MINE: _TEAM + b"my edit\n"},
                tracked=[_TRACKED_MINE],
                team={_TRACKED_MINE: None},
                personal={_TRACKED_MINE: _sha(_TEAM)},
            ),
            _state({}),
            (),
            "A1 removed dual-owned",
        ),
        # QL 13:21 (d): an applied-receipt claim alone (no lock row) never wins ...
        (
            _state(
                {_TRACKED_MINE: _TEAM},
                tracked=[_TRACKED_MINE],
                applied={_TRACKED_MINE: _sha(_TEAM)},
                personal={_TRACKED_MINE: _sha(_TEAM)},
            ),
            _state({}),
            (),
            "A1 removed dual-owned",
        ),
        # ... (e) nor does a folder claim alone (team_dirs, no row for the file).
        (
            _state(
                {_TRACKED_MINE: _TEAM},
                tracked=[_TRACKED_MINE],
                team_dirs=[".agents/skills"],
                personal={_TRACKED_MINE: _sha(_TEAM)},
            ),
            _state({}),
            (),
            "A1 removed dual-owned",
        ),
        # QL 13:15: a tracked personal file with APM's header and NO lock row is not the
        # team's: removing it fires ...
        (
            _state({_GEN_PATH: _GEN}, tracked=[_GEN_PATH], personal={_GEN_PATH: _sha(_GEN)}),
            _state({}),
            ("--force",),
            "A1 removed dual-owned",
        ),
        # ... and so does a forced overwrite of it.
        (
            _state({_GEN_PATH: _GEN}, tracked=[_GEN_PATH], personal={_GEN_PATH: _sha(_GEN)}),
            _state({_GEN_PATH: _GEN + b"new\n"}, tracked=[_GEN_PATH]),
            ("--force",),
            "A1 rewrote dual-owned",
        ),
        # A forced rewrite of a tracked user file into a header render no lock row claims.
        (
            _state({_TRACKED_MINE: _MINE}, tracked=[_TRACKED_MINE]),
            _state({_TRACKED_MINE: _GEN}, tracked=[_TRACKED_MINE]),
            ("--force",),
            "A1 rewrote user-owned",
        ),
    ],
    ids=[
        "non-force-lock-claimed",
        "forced-personal",
        "forced-other-bytes",
        "forced-removal",
        "edited-dual-removed",
        "hashless-row-edited-dual-removed",
        "receipt-only-dual-removed",
        "folder-claim-only-dual-removed",
        "header-dual-removed",
        "header-dual-forced",
        "forced-unlocked-header-render",
    ],
)
def test_a_tracked_file_the_team_render_does_not_own_stays_red(before, after, args, rule) -> None:
    """QL 13:09 rulings 1 and 2, negative controls: --force releases a tracked user file
    only into a render the team lock claims with exactly its bytes, and the lock wins a
    dual claim only on its own recorded bytes."""
    found = law_a.judge(before, after, args)

    assert any(item.startswith(rule) for item in found), found


@pytest.mark.parametrize(
    ("before", "after", "args"),
    [
        # QL #6608 F-E: a team target's --force overwrites a tracked unmanaged file.
        (
            _state({_TRACKED_MINE: _MINE}, tracked=[_TRACKED_MINE]),
            _state(
                {_TRACKED_MINE: _TEAM}, tracked=[_TRACKED_MINE], team={_TRACKED_MINE: _sha(_TEAM)}
            ),
            ("--force",),
        ),
        # QL t5a: the lock wins its own unedited render that a personal record also claims.
        (
            _state(
                {_TRACKED_MINE: _TEAM},
                tracked=[_TRACKED_MINE],
                team={_TRACKED_MINE: _sha(_TEAM)},
                personal={_TRACKED_MINE: _sha(_TEAM)},
            ),
            _state({}),
            (),
        ),
    ],
    ids=["forced-team-render", "lock-wins-unedited"],
)
def test_the_team_render_a_ruling_releases_is_silent(before, after, args) -> None:
    assert law_a.judge(before, after, args) == []


def test_a_subproject_reads_only_its_own_receipt_rows(tmp_path) -> None:
    """QL ruling 4 (#6683): the personal receipt is the checkout's, keyed from its root;
    a subproject owns only the rows under its own prefix, never a sibling's."""
    import json

    clone = tmp_path / "moved"
    (clone / ".git" / "apm").mkdir(parents=True)
    (clone / "api").mkdir()
    rows = {
        "api/.agents/skills/api-kit/SKILL.md": {"sha256": _sha(_TEAM)},
        "web/.agents/skills/web-kit/SKILL.md": {"sha256": _sha(_TEAM)},
    }
    (clone / ".git" / "apm" / "harness-overlay.json").write_text(
        json.dumps({"receipt": {"files": rows}}), encoding="utf-8"
    )

    personal = law_a._personal(clone / "api")

    assert personal == {".agents/skills/api-kit/SKILL.md": _sha(_TEAM)}
    sibling = ".agents/skills/web-kit/SKILL.md"
    before = _state({sibling: _TEAM, **dict.fromkeys(personal, _TEAM)}, personal=personal)
    found = law_a.judge(before, _state({}), ())
    assert found == [f"A1 removed user-owned {sibling}"], found
