"""``apm list`` renderer: text goldens, the JSON envelope and the CI predicate.

Oracles compare exact lines and parsed JSON fields (S137): no regex or
substring checks for positive assertions.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from apm_cli.lens import render
from apm_cli.lens.ci_scope import CI_ENV_VARS, is_ci
from apm_cli.lens.model import CoverageCell, Evidence, Inventory, Item

from ._list_fixtures import (
    BANNED,
    FOUND,
    H,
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


def _classed(inv: Inventory, classes: dict[str, int]) -> Inventory:
    """Give every copy of the named items a content class (as inventory.build does)."""
    items = tuple(
        replace(
            item,
            locations=tuple(
                replace(loc, content_class=classes.get(f"{item.name}:{item.scope}"))
                for loc in item.locations
            ),
        )
        for item in inv.items
    )
    return replace(inv, items=items)


_S1_ROWS = [
    "Agent config for ~/src/billing-api (project scope) and ~ (user scope)",
    "Harnesses: claude, codex, copilot; profile: personal:review",
    "One harness, e.g.: apm list -t claude   One name, e.g.: apm list pr-review",
    "",
    "./.agents/skills (3 copies)",
    "  NAME              KIND   SCOPE    STATUS                           PACKAGE@PIN",
    "  pr-review         skill  project  locked                    review-kit@9f8e7d6",
    "  refactor-plan     skill  project  untracked                     no APM package",
    "  review-checklist  skill  project  locked                       personal:review",
    "",
    "./.claude/plugins (1 copy)",
    "  NAME         KIND    SCOPE    STATUS                               PACKAGE@PIN",
    "  code-review  plugin  project  untracked                         no APM package",
    "",
    "./.claude/skills (1 copy)",
    "  NAME       KIND   SCOPE    STATUS                                  PACKAGE@PIN",
    "  pr-review  skill  project  locked                           review-kit@9f8e7d6",
    "",
    "./.github/agents (1 copy)",
    "  NAME               KIND   SCOPE    STATUS                          PACKAGE@PIN",
    "  reviewer.agent.md  agent  project  locked                   review-kit@9f8e7d6",
    "",
    "./.github/skills (1 copy)",
    "  NAME       KIND   SCOPE    STATUS                                  PACKAGE@PIN",
    "  pr-review  skill  project  locked                           review-kit@9f8e7d6",
    "",
    "./.mcp.json (2 copies)",
    "  NAME     KIND        SCOPE    STATUS                               PACKAGE@PIN",
    "  datadog  MCP server  project  untracked                         no APM package",
    "    runs: a local program (stdio)",
    "  github   MCP server  project  locked                              this project",
    "    runs: a local program (stdio)",
    "",
    "~/.claude/skills (2 copies)",
    "  NAME           KIND   SCOPE  STATUS                                PACKAGE@PIN",
    "  brainstorming  skill  user   locked                                superpowers",
    "  pr-review      skill  user   untracked                          no APM package",
    "",
    "~/.copilot/skills (1 copy)",
    "  NAME           KIND   SCOPE  STATUS                                PACKAGE@PIN",
    "  brainstorming  skill  user   locked                                superpowers",
]
_S1_FOOTER = [
    "",
    "[+] 8 copies from APM packages checked: 8 locked, 0 modified, 0 missing.",
    "    4 untracked (no APM package).",
    "[>] One name, e.g.:             apm list pr-review",
    "[>] One folder, e.g.:           apm list ./.agents/skills",
    "[>] One harness, e.g.:          apm list -t claude",
    "[>] Copies compared by content: apm list -v",
    "[>] A ticket:                   apm list -f json",
    "[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible",
]


def test_default_view_groups_every_copy_by_folder():
    assert render.text(_s1(), _opts()).splitlines() == _S1_ROWS + _S1_FOOTER


def test_every_copy_is_one_row_under_its_folder():
    inv = _s1()
    out = render.text(inv, _opts()).splitlines()
    rows = [
        line for line in out if line[:2] == "  " and line[2] != " " and "PACKAGE@PIN" not in line
    ]
    assert len(rows) == sum(len(item.locations) for item in inv.items) == 12


def test_no_reader_claims_in_any_text_view():
    inv = _classed(_s1(), {"pr-review:project": 0, "pr-review:user": 0})
    views = [
        _opts(),
        _opts(verbose=True),
        _opts(name="pr-review"),
        _opts(name="review-kit"),
        _opts(folder=f"{H}/.claude/skills"),
        _opts(target_folders=(f"{H}/.claude",), harness_homes=(f"{H}/.claude",)),
    ]
    for opts in views:
        out = render.text(inv, opts)
        for phrase in ("read by", "who reads", "its readers", "load order", "HARNESSES", "ORDER"):
            assert phrase not in out, (phrase, out)
        assert all(len(line) <= 80 for line in out.splitlines())


def test_verbose_adds_only_the_files_line_under_each_row():
    inv = _classed(_s1(), {"pr-review:project": 0, "pr-review:user": 0, "brainstorming:user": 1})
    plain = render.text(inv, _opts()).splitlines()
    verbose = render.text(inv, _opts(verbose=True)).splitlines()
    added = [line for line in verbose if line not in plain]
    assert all(line.startswith("    files: ") for line in added)
    assert len(added) == 12
    row = verbose.index(
        "  pr-review      skill  user   untracked                          no APM package"
    )
    assert verbose[row + 1] == "    files: same as review-kit@9f8e7d6"
    assert verbose.count("    files: only copy") == 6


def test_name_view_compares_every_copy_and_makes_no_load_claim():
    inv = _classed(_s1(), {"pr-review:project": 0, "pr-review:user": 1})
    assert render.text(inv, _opts(name="PR-REVIEW")).splitlines() == [
        "pr-review (skill): 4 copies, 2 different sets of files",
        "",
        "  NAME       KIND   SCOPE    STATUS     FILES",
        "    PATH                                                             PACKAGE@PIN",
        "  pr-review  skill  project  locked     as installed",
        "    ./.agents/skills/pr-review                                review-kit@9f8e7d6",
        "    from acme-eng/review-kit, in ./apm.yml",
        "  pr-review  skill  project  locked     as installed",
        "    ./.claude/skills/pr-review                                review-kit@9f8e7d6",
        "    from acme-eng/review-kit, in ./apm.yml",
        "  pr-review  skill  project  locked     as installed",
        "    ./.github/skills/pr-review                                review-kit@9f8e7d6",
        "    from acme-eng/review-kit, in ./apm.yml",
        "  pr-review  skill  user     untracked  different from review-kit@9f8e7d6",
        "    ~/.claude/skills/pr-review                                    no APM package",
        "    who put it there is unknown",
        "",
        "[i] Which copy a harness loads is up to that harness: see its docs",
        "[>] Only one harness's folders, e.g.: apm list pr-review -t claude",
        "[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible",
    ]


def test_name_view_with_target_keeps_that_harness_folders():
    inv = _classed(_s1(target="claude"), {"pr-review:project": 0, "pr-review:user": 0})
    out = render.text(
        inv,
        _opts(name="pr-review", target_folders=(f"{H}/.claude", f"{P}/.claude/skills")),
    ).splitlines()
    assert out[0] == "pr-review (skill): 2 copies in claude's folders, all with the same files"
    assert [line for line in out if line.startswith("    ./") or line.startswith("    ~/")] == [
        "    ./.claude/skills/pr-review                                review-kit@9f8e7d6",
        "    ~/.claude/skills/pr-review                                    no APM package",
    ]
    assert "[i] same as: identical bytes to that package's copy; not proof of origin" in out
    assert not any(line.startswith("[>] Only one harness") for line in out)


def test_no_match_screen():
    assert render.text(_s1(), _opts(name="nope")).splitlines() == [
        "nope: not found",
        "  NAME  KIND  SCOPE          STATUS     PACKAGE@PIN",
        "  nope  any   project, user  not found  none",
        "[i] Searched every folder above for: claude, codex, copilot",
        "[i] ./apm.yml does not declare a package with it",
        "[>] Everything in one harness, e.g.: apm list -t claude",
        "[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible",
    ]


def test_package_view_by_short_name():
    out = render.text(_s1(), _opts(name="review-kit")).splitlines()
    assert out[0] == "APM package acme-eng/review-kit: 4 copies"
    assert out[-3:] == [
        "[+] 4 copies from APM packages checked: 4 locked, 0 modified, 0 missing.",
        "    0 untracked (no APM package).",
        "[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible",
    ]


def test_folder_view_compares_each_copy_with_the_others():
    inv = _classed(_s1(), {"pr-review:project": 0, "pr-review:user": 1, "brainstorming:user": 2})
    assert render.text(inv, _opts(folder=f"{H}/.claude/skills")).splitlines() == [
        "Everything in ~/.claude/skills (user scope)",
        "",
        "~/.claude/skills (2 copies)",
        "  NAME           KIND   SCOPE  STATUS                                PACKAGE@PIN",
        "  brainstorming  skill  user   locked                                superpowers",
        "    other copies, compared with this one:",
        "      ~/.copilot/skills/brainstorming  superpowers, same files",
        "  pr-review      skill  user   untracked                          no APM package",
        "    other copies, compared with this one:",
        "      ./.agents/skills/pr-review  review-kit@9f8e7d6, different files",
        "      ./.claude/skills/pr-review  review-kit@9f8e7d6, different files",
        "      ./.github/skills/pr-review  review-kit@9f8e7d6, different files",
        "",
        "[+] 1 copy from APM packages checked: 1 locked, 0 modified, 0 missing.",
        "    1 untracked (no APM package).",
        "[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible",
    ]
    under = render.text(inv, _opts(folder=H)).splitlines()
    assert under[0] == "Everything under ~ (project and user scope)"


def test_target_view_filters_copies_by_folder():
    inv = _classed(_s1(target="claude"), {"pr-review:project": 0, "pr-review:user": 0})
    out = render.text(
        inv,
        _opts(
            target_folders=(f"{H}/.claude", f"{P}/.claude/skills"),
            harness_homes=(f"{H}/.claude",),
        ),
    ).splitlines()
    assert out[:2] == [
        "Harness: claude. Everything under ~/.claude, plus the folders APM deploys to for",
        "claude, in ~/src/billing-api (project scope) and ~ (user scope)",
    ]
    assert out[-2] == "[>] One name, only claude folders: apm list pr-review -t claude"
    heads = [line for line in out if line.endswith(("copy)", "copies)"))]
    assert heads == ["./.claude/skills (1 copy)", "~/.claude/skills (2 copies)"]
    assert "[i] In more than one folder here: pr-review (same files)" in out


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
        (
            _loc(
                f"{P}/.agents/skills/test-writer",
                _refs("codex"),
                Evidence(declared="yes", content="modified"),
            ),
        ),
    )
    inv = Inventory(inv.context, (modified,), (), inv.not_visible)
    out = render.text(inv, _opts(ci=True)).splitlines()
    assert f"{out[0]} {out[1].strip()}" == (
        "Agent config for ~/src/billing-api (project scope); user and system scope not read (CI)"
    )
    assert "[>] To gate on this, run 'apm audit --ci'" in out
    assert "  test-writer  skill  project  modified                              team-skills" in out
    named = render.text(inv, _opts(ci=True, name="test-writer")).splitlines()
    assert named[-5:-2] == [
        "[i] modified: apm install will not overwrite your edit; it keeps it and says so",
        "[>] Send the edit upstream: apm export-patch",
        "[>] To gate on this, run 'apm audit --ci'",
    ]
    assert not any("apm view" in line for line in named)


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
        "copies": {
            "total": 12,
            "locked": 8,
            "personal": 0,
            "modified": 0,
            "missing": 0,
            "orphaned": 0,
            "edits_not_tracked": 0,
            "untracked": 4,
            "kept": 0,
            "not_checked": 0,
            "project_scope": 9,
            "user_scope": 3,
        },
    }
    assert summary["items"] == sum(summary["apm"].values()) + summary["not_apm"]
    datadog = next(i for i in doc["items"] if i["name"] == "datadog")
    assert datadog["mcp"] == {"transport": "stdio", "arg_count": 1, "env_keys": ["DD_KEY"]}
    profile = next(i for i in doc["items"] if i["name"] == "review-checklist")
    assert profile["source"] == {
        "layer": "apm-profile",
        "owner": "you",
        "tier": "knows",
        "profile": "personal:review",
    }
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


def test_json_adds_copy_fields_and_keeps_harnesses():
    inv = _classed(_s1(), {"pr-review:project": 0, "pr-review:user": 1})
    first = inv.items[1]
    inv = replace(
        inv,
        items=(
            inv.items[0],
            replace(
                first,
                locations=(
                    replace(first.locations[0], targets=("copilot", "legacy")),
                    *first.locations[1:],
                ),
            ),
            *inv.items[2:],
        ),
    )
    doc = render.json(inv, apm_version="0")
    review = [i for i in doc["items"] if i["name"] == "pr-review"]
    kit = next(i for i in review if i["scope"] == "project")["locations"][0]
    assert {k: kit[k] for k in ("status", "package", "files", "lock_target", "origin")} == {
        "status": "locked",
        "package": "review-kit@9f8e7d6",
        "files": "as installed",
        "lock_target": ["copilot"],
        "origin": "apm-lock-record",
    }
    assert kit["harnesses"] == [
        {"harness": "copilot", "detected": True, "order": None, "order_rank": None}
    ]
    user = next(i for i in review if i["scope"] == "user")["locations"][0]
    assert (user["package"], user["files"], user["lock_target"], user["origin"]) == (
        None,
        "different from review-kit@9f8e7d6",
        None,
        "unknown",
    )
    assert doc["different_files"] == ["pr-review"]
    assert "content_digest" not in json.dumps(doc)
    assert "content_class" not in json.dumps(doc)
    counts = doc["summary"]["copies"]
    text = render.text(inv, _opts()).splitlines()
    assert (
        f"[+] {counts['locked']} copies from APM packages checked: {counts['locked']} locked,"
        f" {counts['modified']} modified, {counts['missing']} missing."
    ) in text
    assert f"    {counts['untracked']} untracked (no APM package)." in text


def test_header_wraps_at_80_without_splitting_a_scope():
    project = "/w/home/src/" + "a-very-long-project-folder-name-for-wrapping"
    inv = _s1(roots={"project": project, "user": H})
    out = render.text(inv, _opts()).splitlines()
    assert out[:2] == [
        "Agent config for ~/src/a-very-long-project-folder-name-for-wrapping",
        "(project scope) and ~ (user scope)",
    ]


def test_json_carries_the_scope_note():
    doc = render.json(_s1(), apm_version="0")
    assert doc["scope_note"] == "local files only; not the effective org-managed policy"


_LEFT = "  review  skill  project  locked"
_BRANCH = "feature-branch-for-the-release-kit-12345"


@pytest.mark.parametrize(
    ("ref", "rows"),
    [
        pytest.param(
            "c9663563" + "ab" * 16,
            [_LEFT + "release-kit@c966356".rjust(80 - len(_LEFT))],
            id="sha1-40-hex-shortened",
        ),
        pytest.param(
            "c9663563" + "ab" * 28,
            [_LEFT + "release-kit@c966356".rjust(80 - len(_LEFT))],
            id="sha256-64-hex-shortened",
        ),
        pytest.param(
            _BRANCH,
            [_LEFT, " " * 28 + "release-kit@" + _BRANCH],
            id="40-char-branch-whole",
        ),
        pytest.param(
            "v1.2.3-rc.10",
            [_LEFT + "release-kit@v1.2.3-rc.10".rjust(80 - len(_LEFT))],
            id="tag-whole",
        ),
    ],
)
def test_a_commit_pin_prints_as_seven_characters_and_other_refs_whole(ref, rows):
    pinned = Item(
        "skill",
        "review",
        "project",
        _apm("acme/release-kit", locked={"ref": ref, "commit": ref}),
        "ok",
        (_loc(f"{P}/.agents/skills/review", _refs("codex")),),
    )
    other = replace(pinned, name="triage", locations=(_loc(f"{P}/.agents/skills/triage", ()),))
    inv = Inventory(_context(harnesses=["codex"]), (pinned, other))
    out = render.text(inv, _opts()).splitlines()
    at = out.index(rows[0])
    assert out[at : at + len(rows)] == rows
    shown = rows[0].split()[-1] if len(rows) == 1 else rows[1].strip()
    if len(rows) == 1:
        filled = [line for line in out if line]
        assert len(filled) == len(set(filled))
    doc = render.json(inv, apm_version="0")
    assert doc["items"][0]["source"]["locked"]["ref"] == ref
    assert doc["items"][0]["locations"][0]["package"] == shown


def test_a_folder_with_no_agent_config_names_the_cause():
    out = render.text(_s1(), _opts(folder=f"{H}/no-such-folder")).splitlines()
    assert out == [
        "[x] No agent config found in ~/no-such-folder",
        "[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible",
    ]


def test_rendered_words_avoid_the_banned_vocabulary():
    def words(text: str) -> set[str]:
        return {w.strip(".,;:()[]'\"").lower() for w in text.split()}

    outputs = [render.text(_s1(), _opts(verbose=v)) for v in (False, True)]
    doc = render.json(_s1(), apm_version="0")
    # The one negated disclaimer the CEO asked for, pinned verbatim; never a claim.
    assert doc.pop("scope_note") == "local files only; not the effective org-managed policy"
    outputs.append(json.dumps(doc))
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


@pytest.mark.parametrize("name", CI_ENV_VARS)
def test_every_ci_env_var_makes_is_ci_true(name):
    """is_ci reads exactly the variables CI_ENV_VARS names (one source)."""
    assert is_ci({name: "true"}) is True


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
    assert out[4:8] == [
        "[!] Not listed: .github/odd/thing.md (copilot): recorded path matches no copilot",
        "    primitive layout",
        "[!] Not listed: a copilot project record: recorded path outside or not confined",
        f"    to {P}",
    ]
    assert out[8] == "[i] No copies from APM packages here."
    document = json.dumps(render.json(inv, apm_version="0"))
    for output in (*out, document):
        assert canary not in output


def test_one_unreadable_file_read_by_two_harnesses_is_reported_once():
    source = f"{P}/.claude/settings.json"
    cells = tuple(
        CoverageCell(harness, "project", source, "unreadable", reason="invalid JSON")
        for harness in ("claude", "copilot")
    )
    out = render.text(Inventory(_context(), (), cells), _opts()).splitlines()
    start = next(i for i, line in enumerate(out) if line.startswith("[!]"))
    assert out[start : start + 3] == [
        "[!] Could not read .claude/settings.json (invalid JSON); its items are not",
        "    listed",
        "[i] No copies from APM packages here.",
    ]


def test_home_aliases_shorten_paths_recorded_under_another_home_spelling():
    item = Item(
        "skill",
        "pdf",
        "user",
        _unrecorded("skills"),
        "found",
        (_loc("/alias/home/.claude/skills/pdf", _refs("claude"), FOUND),),
    )
    inv = Inventory(_context(), (item,))
    out = render.text(inv, _opts(home_aliases=("/alias/home",))).splitlines()
    assert "~/.claude/skills (1 copy)" in out


def test_missing_items_hint_is_the_catalog_sentence():
    missing = tuple(
        Item(
            "skill",
            name,
            "project",
            _apm("acme-eng/review-kit"),
            "missing",
            (
                _loc(
                    f"{P}/.agents/skills/{name}",
                    _refs("codex"),
                    Evidence(declared="yes", present="no"),
                ),
            ),
        )
        for name in ("pr-review", "test-writer")
    )
    out = render.text(Inventory(_context(harnesses=["codex"]), missing), _opts()).splitlines()
    assert "[>] Run 'apm install' to deploy 2 missing items" in out
    assert "[+] 2 copies from APM packages checked: 0 locked, 0 modified, 2 missing." in out
