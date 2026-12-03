"""``apm list`` renderer: text goldens, the JSON envelope and the CI predicate.

Oracles compare exact lines and parsed JSON fields (S137): no regex or
substring checks for positive assertions.
"""

from __future__ import annotations

import json

import pytest

from apm_cli.lens import render
from apm_cli.lens.ci_scope import is_ci
from apm_cli.lens.model import CoverageCell, Evidence, HarnessRef, Inventory, Item

from ._list_fixtures import (
    BANNED,
    FOUND,
    P,
    _apm,
    _context,
    _loc,
    _opts,
    _refs,
    _s1,
    _unrecorded,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-LAW-list.json_contract",
        "P-LAW-list.honesty_vocabulary",
        "P-LAW-list.text_json_agree",
    ),
]


def test_default_view_matches_the_s1_golden():
    assert render.text(_s1(), _opts()).splitlines() == [
        "Agent config for ~/src/billing-api (project + user + system scope)",
        "Harnesses: claude, codex, copilot; profile: personal:review",
        "",
        "  NAME              SCOPE    SOURCE                           HARNESSES       STATE",
        "Skills (5)",
        "  brainstorming     user     apm obra/superpowers             claude,copilot  ok",
        "  pr-review         project  apm acme-eng/review-kit          all             ok",
        "  pr-review         user     unrecorded: ~/.claude/skills     claude          -",
        "  refactor-plan     project  reported github/awesome-copilot  codex,copilot   -",
        "  review-checklist  project  personal:review                  all             ok",
        "Agents (1)",
        "  reviewer          project  apm acme-eng/review-kit          copilot         ok",
        "MCP servers (2)",
        "  datadog           project  unrecorded: .mcp.json            claude,copilot  -",
        "  github            project  apm (apm.yml)                    claude,copilot  ok",
        "Plugins (1)",
        "  code-review       project  claude plugin                    claude          -",
        "",
        "9 items in 12 locations: 5 managed by APM (all ok), 4 not installed by APM",
        "[i] Same name in more than one place: pr-review",
        "[>] Compare copies for one harness: apm list pr-review --target claude",
        "[i] Not visible to APM: claude server-managed settings (apm list -v). Org files read:"
        " /etc/claude-code/managed-settings.json. They do not establish which policy applies.",
    ]


def test_ci_scope_not_read_and_audit_hint_are_rendered():
    inv = _s1(
        scopes=["project"],
        scopes_not_read=[{"scope": "user", "reason": "ci"}, {"scope": "system", "reason": "ci"}],
    )
    modified = Item(
        "skill",
        "test-writer",
        "project",
        _apm("acme/team-skills"),
        "modified",
        (_loc(f"{P}/.agents/skills/test-writer", _refs("codex"), Evidence(content="modified")),),
    )
    inv = Inventory(inv.context, (modified,), (), inv.not_visible)
    out = render.text(inv, _opts(ci=True)).splitlines()
    assert out[0] == (
        "Agent config for ~/src/billing-api (project scope; user and system not read: CI)"
    )
    assert out[-4:] == [
        "1 item in 1 location: 1 managed by APM (1 modified)",
        "[>] Inspect the edit: apm view --file .agents/skills/test-writer/SKILL.md",
        "[>] To gate on this, run 'apm audit --ci'",
        "[i] Not read: user and system scope (CI). Not visible to APM: claude server-managed"
        " settings (apm list -v)",
    ]


def test_single_target_replaces_harnesses_with_documented_order():
    upper = Item(
        "skill",
        "pr-review",
        "project",
        _unrecorded(".opencode/skills"),
        "found",
        (
            _loc(
                f"{P}/.opencode/skills/pr-review",
                (HarnessRef("opencode", True, "higher", 1),),
            ),
        ),
    )
    lower = Item(
        "skill",
        "pr-review",
        "project",
        _apm("acme-eng/review-kit"),
        "ok",
        (_loc(f"{P}/.agents/skills/pr-review", (HarnessRef("opencode", True, "lower", 2),)),),
    )
    rule = {"skill": {"url": "https://opencode.ai/docs/skills/", "text": "opencode rule"}}
    inv = Inventory(
        _context(harnesses=["opencode"], target="opencode", order_rules={"opencode": rule}),
        (upper, lower),
    )
    out = render.text(inv, _opts()).splitlines()
    assert out[1] == "Harness: opencode (--target); profile: personal:review"
    assert out[3:7] == [
        "  NAME       SCOPE    SOURCE                        ORDER   STATE",
        "Skills (2)",
        "  pr-review  project  apm acme-eng/review-kit       lower   ok",
        "  pr-review  project  unrecorded: .opencode/skills  higher  -",
    ]
    assert out[-1] == "[i] opencode rule (https://opencode.ai/docs/skills/)"


def test_verbose_adds_detail_lines_and_blocks():
    out = render.text(_s1(), _opts(verbose=True)).splitlines()
    row = out.index(
        "  pr-review         project  apm acme-eng/review-kit          all             ok"
    )
    assert out[row + 1 : row + 4] == [
        "      .github/skills/pr-review/  2.1.0 @9f8e7d6c",
        "      .claude/skills/pr-review/  2.1.0 @9f8e7d6c",
        "      .agents/skills/pr-review/  2.1.0 @9f8e7d6c",
    ]
    assert out[-7:] == [
        "[i] Org files read: /etc/claude-code/managed-settings.json. They do not establish"
        " which policy applies.",
        "",
        "Sources read",
        "  claude  system  read  /etc/claude-code/managed-settings.json",
        "",
        "Not visible to APM",
        "  claude  server-managed settings  https://example.test/a",
    ]


def test_item_drilldown_and_no_match():
    out = render.text(_s1(), _opts(name="PR-REVIEW")).splitlines()
    assert out[0] == "skill pr-review (2 items, 4 locations)"
    assert out[2:6] == [
        "  project  .github/skills/pr-review/",
        "    Source     apm acme-eng/review-kit 2.1.0 @9f8e7d6c, declared in apm.yml",
        "    Content    matches",
        "    Harnesses  copilot",
    ]
    assert out[-2:] == [
        "2 items: 1 ok, 1 not installed by APM",
        "[>] Compare copies for one harness: apm list pr-review --target claude",
    ]
    assert render.text(_s1(), _opts(name="nope")).splitlines() == [
        "No item, package or profile named 'nope' in the sources read "
        "(project + user + system scope)."
    ]


def test_package_drilldown_by_short_name():
    out = render.text(_s1(), _opts(name="review-kit")).splitlines()
    assert out == [
        "apm acme-eng/review-kit 2.1.0 @9f8e7d6c (project; declared in apm.yml)",
        "",
        "  NAME       KIND   HARNESSES  STATE",
        "  pr-review  skill  all        ok",
        "  reviewer   agent  copilot    ok",
        "",
        "2 items in 4 locations from acme-eng/review-kit: 2 ok",
        "",
        "[>] Remove with: apm uninstall acme-eng/review-kit",
    ]


def test_json_envelope_summary_and_nondisclosure():
    doc = render.json(_s1(), apm_version="9.9.9")
    assert {k: doc[k] for k in ("schema_version", "command", "apm_version", "ok")} == {
        "schema_version": 1,
        "command": "list",
        "apm_version": "9.9.9",
        "ok": True,
    }
    summary = doc["summary"]
    assert summary == {
        "items": 9,
        "locations": 12,
        "apm": {"ok": 5, "modified": 0, "missing": 0, "orphaned": 0, "unverifiable": 0},
        "not_apm": 4,
        "not_checked": 0,
    }
    assert summary["items"] == sum(summary["apm"].values()) + summary["not_apm"]
    datadog = next(i for i in doc["items"] if i["name"] == "datadog")
    assert datadog["mcp"] == {"transport": "stdio", "arg_count": 1, "env_keys": ["DD_KEY"]}
    assert doc["duplicates"] == [{"kind": "skill", "name": "pr-review", "count": 2}]
    assert doc["context"]["target"] is None
    assert set(doc["context"]) == {
        "roots",
        "scopes",
        "scopes_not_read",
        "harnesses",
        "skipped",
        "target",
        "profiles_applied",
        "name",
    }


def test_rendered_words_avoid_the_banned_vocabulary():
    def words(text: str) -> set[str]:
        return {w.strip(".,;:()[]'\"").lower() for w in text.split()}

    outputs = [render.text(_s1(), _opts(verbose=v)) for v in (False, True)]
    outputs.append(json.dumps(render.json(_s1(), apm_version="0")))
    for output in outputs:
        assert words(output).isdisjoint(BANNED)


def test_hostile_names_render_as_printable_ascii():
    hostile = Item(
        "skill",
        "\x1b[31mevil[bold]\u202e",
        "project",
        _unrecorded(".agents/skills"),
        "found",
        (_loc(f"{P}/.agents/skills/x", _refs("codex"), FOUND),),
        description="ok\x07" + "d" * 2000,
    )
    inv = Inventory(_context(harnesses=["codex"]), (hostile,))
    out = render.text(inv, _opts())
    assert all(ch == "\n" or 0x20 <= ord(ch) <= 0x7E for ch in out)
    assert render.json(inv, apm_version="0")["items"][0]["description"] == "ok" + "d" * 1022


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, False),
        ({"CI": "0"}, False),
        ({"CI": " False "}, False),
        ({"CI": "true"}, True),
        ({"CI": "false", "GITHUB_ACTIONS": "true"}, True),
        ({"TF_BUILD": "True"}, True),
        ({"TRAVIS": "1"}, True),
    ],
)
def test_is_ci(env, expected):
    assert is_ci(env) is expected


def test_undocumented_reader_target_is_named_once_and_listed_from_the_ledger():
    deployed = Item(
        "skill",
        "pr-review",
        "project",
        _apm("acme-eng/review-kit"),
        "ok",
        (_loc(f"{P}/.grok/skills/pr-review", (), targets=("grok-cloud",)),),
    )
    inv = Inventory(
        _context(harnesses=["grok-build", "kiro"], skipped=["grok-cloud"], profiles_applied=[]),
        (deployed,),
    )
    out = render.text(inv, _opts()).splitlines()
    assert out[1] == "Harnesses: grok-build, kiro; skipped: grok-cloud"
    assert out[5] == "  pr-review  project  apm acme-eng/review-kit  -          ok"
    assert out[-1] == "[i] Not read: grok-cloud (no documented sources yet)"
    verbose = render.text(inv, _opts(verbose=True)).splitlines()
    assert verbose[6] == "      .grok/skills/pr-review/  deployed for: grok-cloud"


def test_terminal_width_wraps_notices_and_pipes_never_wrap():
    piped = render.text(_s1(), _opts()).splitlines()
    notice = [line for line in piped if line.startswith("[i] Not visible to APM:")]
    assert len(notice) == 1
    assert all(not line.startswith("    ") for line in piped)
    tty = render.text(_s1(), _opts(width=80)).splitlines()
    assert tty[-3:] == [
        "[i] Not visible to APM: claude server-managed settings (apm list -v). Org",
        "    files read: /etc/claude-code/managed-settings.json. They do not establish",
        "    which policy applies.",
    ]


def test_recorded_rows_apm_cannot_list_get_one_line_each_without_the_raw_path():
    canary = "../../escape-7f3c9e1a5b2d4c6e8f0a1b3c5d7e9f11"
    cells = (
        CoverageCell(
            "copilot",
            "project",
            ".github/odd/thing.md",
            "unsupported",
            reason="recorded path matches no copilot primitive layout",
        ),
        CoverageCell(
            "copilot",
            "project",
            canary,
            "unreadable",
            reason=f"recorded path outside or not confined to {P}",
        ),
    )
    inv = Inventory(_context(), (), cells)
    out = render.text(inv, _opts(verbose=True)).splitlines()
    assert out[3:5] == [
        "[!] Not listed: .github/odd/thing.md (copilot): recorded path matches no copilot"
        " primitive layout",
        f"[!] Not listed: a copilot project record: recorded path outside or not confined to {P}",
    ]
    document = json.dumps(render.json(inv, apm_version="0"))
    for output in (*out, document):
        assert canary not in output


def test_ancestor_manifest_clause_from_a_posix_relative_path():
    inv = Inventory(_context(ancestor_manifest="../../apm.yml", harnesses=["codex"]), ())
    assert render.text(inv, _opts()).splitlines()[-1] == (
        "[i] Not read: ../../apm.yml and skill folders above this one (run 'apm list' in ~)"
    )


def test_one_unreadable_file_read_by_two_harnesses_is_reported_once():
    source = f"{P}/.claude/settings.json"
    cells = tuple(
        CoverageCell(harness, "project", source, "unreadable", reason="invalid JSON")
        for harness in ("claude", "copilot")
    )
    out = render.text(Inventory(_context(), (), cells), _opts()).splitlines()
    assert [line for line in out if line.startswith("[!]")] == [
        "[!] Could not read .claude/settings.json (invalid JSON); its items are not listed"
    ]


def test_home_aliases_shorten_paths_recorded_under_another_home_spelling():
    cell = CoverageCell("apm", "user", "/alias/home/.apm/apm.lock.yaml", "read")
    inv = Inventory(_context(), (), (cell,))
    out = render.text(inv, _opts(verbose=True, home_aliases=("/alias/home",))).splitlines()
    assert out[-1] == "  apm  user  read  ~/.apm/apm.lock.yaml"


def test_missing_items_hint_is_the_catalog_sentence():
    missing = tuple(
        Item(
            "skill",
            name,
            "project",
            _apm("acme-eng/review-kit"),
            "missing",
            (_loc(f"{P}/.agents/skills/{name}", _refs("codex"), Evidence(present="no")),),
        )
        for name in ("pr-review", "test-writer")
    )
    out = render.text(Inventory(_context(harnesses=["codex"]), missing), _opts()).splitlines()
    assert out[-1] == "[>] Run 'apm install' to deploy 2 missing items"
