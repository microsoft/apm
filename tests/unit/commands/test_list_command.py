"""``apm list`` command boundary: exit codes, streams, scope flags, offline bypass.

Oracles compare exact lines and parsed JSON fields (S137). The inventory
producer is replaced by a synthetic one at its lookup path.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.lens.model import CoverageCell, Evidence, Inventory, Item, Location, Source

from ..lens._list_fixtures import _s1

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise(
        "P-LAW-list.exit_contract",
        "P-LAW-list.json_contract",
        "P-LAW-list.read_only",
        "P-LAW-list.scripts_transition",
    ),
]

_BUILD = "apm_cli.lens.inventory.build"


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
    monkeypatch.setattr(_BUILD, lambda ctx: _s1(roots={"project": str(proj)}))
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
    lines = result.stdout.splitlines()
    assert lines[-2] == "[>] A ticket:                   apm list -f json"
    assert sum(1 for line in lines if line.endswith(("copy)", "copies)"))) == 8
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


def test_existing_relative_folder_with_slashes_filters_the_inventory(project, monkeypatch):
    folder = project / "docs" / "reference"
    folder.mkdir(parents=True)
    item = Item(
        "skill",
        "demo",
        "project",
        Source("unrecorded", "none", "reads"),
        "found",
        (Location(str(folder / "demo"), None, (), (), Evidence()),),
    )
    monkeypatch.setattr(
        _BUILD, lambda ctx: Inventory(context={"roots": {"project": str(project)}}, items=(item,))
    )

    result = _invoke("docs/reference", "-f", "json")

    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert document["context"]["name"] is None
    assert [entry["name"] for entry in document["items"]] == ["demo"]


def test_slash_containing_package_name_stays_a_name_when_not_a_folder(project):
    result = _invoke("acme-eng/review-kit", "-f", "json")

    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert document["context"]["name"] == "acme-eng/review-kit"
    assert document["items"]


def test_internal_error_keeps_the_json_envelope(project, monkeypatch):
    def boom(ctx):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(_BUILD, boom)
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
    monkeypatch.setattr(_BUILD, lambda ctx: seen.append(ctx) or Inventory(context={}, items=()))

    def context(*args: str) -> dict:
        result = _invoke(*args, "-f", "json")
        assert result.exit_code == 0
        return json.loads(result.stdout)["context"]

    default = context("-t", "claude,codex", "-t", "claude")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("CI", "false")
    in_ci = context()
    global_ci = context("-g")
    assert [(c["scopes"], c["scopes_not_read"]) for c in (default, in_ci, global_ci)] == [
        (["project", "user", "system"], []),
        (["project"], [{"scope": "user", "reason": "ci"}, {"scope": "system", "reason": "ci"}]),
        (["user", "system"], []),
    ]
    assert "project" not in global_ci["roots"]
    assert [c["harnesses"] for c in seen] == [["claude", "codex"], None, None]


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_newer_lockfile_warning_goes_to_stderr(tmp_path, monkeypatch, fmt):
    monkeypatch.setattr("apm_cli.deps.lockfile_generator._warned", set())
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


def test_piped_text_keeps_each_notice_on_one_line(project, monkeypatch):
    unreadable = CoverageCell(
        "claude",
        "project",
        str(project / ".claude" / "settings.json"),
        "unreadable",
        reason="invalid JSON",
    )
    inv = _s1(roots={"project": str(project)})
    monkeypatch.setattr(_BUILD, lambda ctx: replace(inv, coverage=(unreadable,)))
    result = _invoke()
    assert result.exit_code == 0
    lines = result.stdout.splitlines()
    summary = lines.index(
        "[+] 8 copies from APM packages checked: 8 locked, 0 modified, 0 missing."
    )
    assert lines[summary - 2 : summary] == [
        "[!] Could not read .claude/settings.json (invalid JSON); its items are not",
        "    listed",
    ]
    assert all(len(line) <= 80 for line in lines if line.startswith("["))


def test_the_folder_hint_works_when_home_is_reached_through_a_link(project, tmp_path, monkeypatch):
    """QA BUG 1: ~ through a link (macOS /tmp, linked homes) must still match."""
    from apm_cli.lens.model import Evidence, Item, Location, Source

    real_home = tmp_path / "real-home"
    skill = real_home / ".agents" / "skills" / "pdf"
    skill.mkdir(parents=True)
    link_home = tmp_path / "link-home"
    link_home.symlink_to(real_home, target_is_directory=True)
    loc = Location(str(skill), None, (), (), Evidence())
    item = Item("skill", "pdf", "user", Source("unrecorded", "none", "reads"), "found", (loc,))
    inv = Inventory({"harnesses": ["claude"]}, (item,))
    monkeypatch.setattr(_BUILD, lambda ctx: inv)
    monkeypatch.setenv("HOME", str(link_home))
    monkeypatch.setenv("USERPROFILE", str(link_home))
    bare = CliRunner().invoke(cli, ["list"])
    assert bare.exit_code == 0, bare.output
    hint = next(line for line in bare.stdout.splitlines() if line.startswith("[>] One folder"))
    folder = hint.rpartition("apm list ")[2]
    assert folder == "~/.agents/skills"
    shown = CliRunner().invoke(cli, ["list", str(link_home) + folder[1:]])
    assert shown.exit_code == 0, shown.output
    assert shown.stdout.splitlines()[:2] == ["Everything in ~/.agents/skills (user scope)", ""]
