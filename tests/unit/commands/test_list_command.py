"""``apm list``: rendering goldens, the JSON envelope and the command contract.

Oracles compare exact lines and parsed JSON fields (S137): no regex or
substring checks for positive assertions.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.lens import inventory as lens_inventory
from apm_cli.lens import render
from apm_cli.lens.ci_scope import is_ci
from apm_cli.lens.model import (
    CoverageCell,
    Evidence,
    HarnessRef,
    Inventory,
    Item,
    Location,
    NotVisible,
    Source,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise(
        "P-LAW-list.exit_contract",
        "P-LAW-list.json_contract",
        "P-LAW-list.read_only",
        "P-LAW-list.scripts_transition",
        "P-LAW-list.honesty_vocabulary",
    ),
]

H = "/w/home"
P = "/w/home/src/billing-api"
OK = Evidence(declared="yes", content="matches", content_check="hash")
FOUND = Evidence()
BANNED = (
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
)


def _refs(*names: str, detected: bool = True) -> tuple[HarnessRef, ...]:
    return tuple(HarnessRef(name, detected) for name in names)


def _loc(path, harnesses, evidence=OK, *, entry=None, targets=()):
    return Location(path=path, entry=entry, harnesses=harnesses, targets=targets, evidence=evidence)


def _apm(package, layer="apm-project", locked=None):
    return Source(layer, "team", "knows", package=package, locked=locked, declared_in="apm.yml")


def _unrecorded(where):
    return Source("unrecorded", "none", "reads", where=where)


def _s1_items() -> tuple[Item, ...]:
    kit = _apm("acme-eng/review-kit", locked={"version": "2.1.0", "commit": "9f8e7d6c1b2a"})
    return (
        Item(
            "skill",
            "brainstorming",
            "user",
            _apm("obra/superpowers", "apm-user"),
            "ok",
            (
                _loc(f"{H}/.claude/skills/brainstorming", _refs("claude")),
                _loc(f"{H}/.copilot/skills/brainstorming", _refs("copilot")),
            ),
        ),
        Item(
            "skill",
            "pr-review",
            "project",
            kit,
            "ok",
            (
                _loc(f"{P}/.github/skills/pr-review", _refs("copilot")),
                _loc(f"{P}/.claude/skills/pr-review", _refs("claude", "copilot")),
                _loc(f"{P}/.agents/skills/pr-review", _refs("codex", "copilot")),
            ),
        ),
        Item(
            "skill",
            "pr-review",
            "user",
            _unrecorded("~/.claude/skills"),
            "found",
            (_loc(f"{H}/.claude/skills/pr-review", _refs("claude"), FOUND),),
        ),
        Item(
            "skill",
            "refactor-plan",
            "project",
            Source("self-reported", "none", "self-reported", package="github/awesome-copilot"),
            "found",
            (_loc(f"{P}/.agents/skills/refactor-plan", _refs("codex", "copilot"), FOUND),),
        ),
        Item(
            "skill",
            "review-checklist",
            "project",
            Source("apm-profile", "you", "knows", profile="personal:review"),
            "ok",
            (_loc(f"{P}/.agents/skills/review-checklist", _refs("claude", "codex", "copilot")),),
        ),
        Item(
            "agent",
            "reviewer",
            "project",
            kit,
            "ok",
            (_loc(f"{P}/.github/agents/reviewer.agent.md", _refs("copilot")),),
        ),
        Item(
            "mcp",
            "datadog",
            "project",
            _unrecorded(".mcp.json"),
            "found",
            (
                _loc(
                    f"{P}/.mcp.json", _refs("claude", "copilot"), FOUND, entry="mcpServers.datadog"
                ),
            ),
            mcp={"transport": "stdio", "arg_count": 1, "env_keys": ["DD_KEY"], "command": "CANARY"},
        ),
        Item(
            "mcp",
            "github",
            "project",
            Source("apm-project", "team", "knows", declared_in="apm.yml"),
            "ok",
            (_loc(f"{P}/.mcp.json", _refs("claude", "copilot"), entry="mcpServers.github"),),
        ),
        Item(
            "plugin",
            "code-review",
            "project",
            Source("harness-plugin", "none", "reads", record_kind="claude plugin"),
            "found",
            (_loc(f"{P}/.claude/plugins/code-review", _refs("claude"), FOUND),),
        ),
    )


def _context(**overrides) -> dict:
    ctx = {
        "roots": {"project": P, "user": H},
        "scopes": ["project", "user", "system"],
        "scopes_not_read": [],
        "harnesses": ["claude", "codex", "copilot"],
        "skipped": [],
        "target": None,
        "profiles_applied": ["personal:review"],
        "has_manifest": True,
        "order_rules": {"claude": {"skill": {"url": "https://example.test/claude", "text": "r"}}},
    }
    ctx.update(overrides)
    return ctx


def _s1(**overrides) -> Inventory:
    return Inventory(
        context=_context(**overrides),
        items=_s1_items(),
        coverage=(
            CoverageCell("claude", "system", "/etc/claude-code/managed-settings.json", "read"),
        ),
        not_visible=(
            NotVisible("claude", "server-managed settings", (), "https://example.test/a"),
            NotVisible("copilot", "MDM settings", ("macos", "windows"), "https://example.test/b"),
        ),
    )


def _opts(**kwargs) -> render.RenderOptions:
    return render.RenderOptions(home=H, os_name="linux", **kwargs)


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
        "[i] Not visible to APM: claude server-managed settings (apm list -v). Org",
        "    files read: /etc/claude-code/managed-settings.json. They do not establish",
        "    which policy applies.",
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
    assert out[-5:] == [
        "1 item in 1 location: 1 managed by APM (1 modified)",
        "[>] Inspect the edit: apm view --file .agents/skills/test-writer/SKILL.md",
        "[>] To gate on this, run 'apm audit --ci'",
        "[i] Not read: user and system scope (CI). Not visible to APM: claude",
        "    server-managed settings (apm list -v)",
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
    assert out[-8:] == [
        "[i] Org files read: /etc/claude-code/managed-settings.json. They do not",
        "    establish which policy applies.",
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


# -- command boundary ------------------------------------------------------------


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for var in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "JENKINS_URL", "BUILD_ID", "GITLAB_CI"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(proj)
    monkeypatch.setattr(lens_inventory, "build", lambda ctx: _s1(roots={"project": str(proj)}))
    return proj


def _invoke(*args: str):
    return CliRunner().invoke(cli, ["list", *args])


def test_bare_list_prints_inventory_and_one_scripts_notice(project):
    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\nscripts:\n  start: echo a\n  b: echo b\n", encoding="utf-8"
    )
    result = _invoke()
    assert result.exit_code == 0
    assert result.stderr.splitlines() == [
        "[i] Scripts moved: 'apm run --list' shows the 2 scripts in apm.yml."
    ]
    assert result.stdout.splitlines()[4] == "Skills (5)"
    assert _invoke("-v").stderr == ""


def test_json_mode_is_one_document_without_notices(project):
    (project / "apm.yml").write_text("name: p\nscripts:\n  start: echo a\n", encoding="utf-8")
    result = _invoke("-f", "json")
    assert result.exit_code == 0
    assert result.stderr == ""
    assert json.loads(result.stdout)["summary"]["items"] == 9


def test_exit_codes(project):
    assert _invoke("nope").exit_code == 1
    no_match = json.loads(_invoke("nope", "-f", "json").stdout)
    assert (no_match["ok"], no_match["items"]) == (True, [])
    bad = _invoke("-t", "no-such-harness", "-f", "json")
    assert bad.exit_code == 2
    assert json.loads(bad.stdout)["errors"] == [
        {"code": "unknown-target", "message": "Unknown target: no-such-harness (see 'apm targets')"}
    ]
    assert _invoke("-f", "yaml").exit_code == 2


def test_internal_error_keeps_the_json_envelope(project, monkeypatch):
    def boom(ctx):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(lens_inventory, "build", boom)
    result = _invoke("-f", "json")
    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert (doc["schema_version"], doc["ok"], doc["errors"][0]["code"]) == (
        1,
        False,
        "internal-error",
    )


def test_list_skips_the_update_check_and_creates_no_apm_home(project, monkeypatch):
    import apm_cli.cli as cli_module

    def no_update_check():
        raise AssertionError("apm list must not run the update check")

    monkeypatch.setattr(cli_module, "_check_and_notify_updates", no_update_check)
    assert _invoke().exit_code == 0
    assert not (Path(os.environ["HOME"]) / ".apm").exists()


def test_list_context_follows_scope_flags(project, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(lens_inventory, "build", lambda ctx: seen.append(ctx) or _s1())
    _invoke("-t", "claude,codex", "-t", "claude")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("CI", "false")
    _invoke()
    _invoke("-g")
    assert [(c["scopes"], c["harnesses"], c["ci"]) for c in seen] == [
        (["project", "user", "system"], ["claude", "codex"], False),
        (["project"], None, True),
        (["user", "system"], None, True),
    ]
    assert seen[1]["scopes_not_read"] == [
        {"scope": "user", "reason": "ci"},
        {"scope": "system", "reason": "ci"},
    ]
    assert seen[2]["cwd"] is None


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


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_newer_lockfile_warning_goes_to_stderr(tmp_path, monkeypatch, fmt):
    from apm_cli.deps import lockfile_generator

    monkeypatch.setattr(lockfile_generator, "_warned", set())
    home = tmp_path / "home"
    home.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    (proj / "apm.lock.yaml").write_text(
        'lockfile_version: "1"\ngenerated_at: "2026-01-01T00:00:00Z"\n'
        "apm_version: 99.0.0\ndependencies: []\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for var in ("CI", "GITHUB_ACTIONS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(proj)
    result = _invoke("-f", fmt)
    assert result.exit_code == 0
    warning = [line for line in result.stderr.splitlines() if line.startswith("[!]")]
    assert len(warning) == 1
    assert warning[0].split(" newer than ")[0] == ("[!] apm.lock.yaml was written by APM 99.0.0,")
    assert all(not line.startswith("[!]") for line in result.stdout.splitlines())
    if fmt == "json":
        assert json.loads(result.stdout)["ok"] is True
