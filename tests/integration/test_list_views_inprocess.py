"""``apm list`` v25 journeys, in process, on a real hermetic install (#5916).

A real ``apm install`` (subprocess) deploys one local package of two skills for
claude and copilot at project scope. Hand-made copies in the user folders give
every comparison outcome: identical bytes, different bytes, and a copy holding
a link (never compared). ``apm list`` then runs in this process through the CLI
entry point, so the lens and renderer run under coverage, and every view is
read with the one ``apm list`` parser.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.cli import cli
from tests.lifecycle import list_oracle
from tests.utils.apm_launcher import guarded_env
from tests.utils.artifact_snapshot import ArtifactSnapshotSet, assert_snapshot_set_unchanged
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-LAW-list.read_only",
        "P-LAW-list.json_contract",
        "P-LAW-list.text_json_agree",
        "P-LAW-list.exit_contract",
    ),
]

_SKILLS = {"pdf": "pdf body\n", "notes": "notes body\n"}
_NOT_VISIBLE = "[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible"


class _World:
    def __init__(self, root: Path, engine: tuple[str, ...]) -> None:
        self.env = IsolatedApmEnvironment.create(root, base_env=os.environ)
        self.home = self.env.home
        self.kit = self.env.package_root / "kit"
        for name, body in _SKILLS.items():
            skill = self.kit / ".apm" / "skills" / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: {name} skill\n---\n{body}", encoding="utf-8"
            )
        (self.kit / "apm.yml").write_text("name: kit\nversion: 1.2.0\n", encoding="utf-8")
        self.project = self.env.work_root / "project"
        self.project.mkdir()
        (self.project / "apm.yml").write_text(
            "name: demo\nversion: 1.0.0\ntargets: [claude, copilot]\n"
            f"dependencies:\n  apm: [{self.kit.as_posix()}]\n",
            encoding="utf-8",
        )
        for harness in (".claude", ".copilot"):
            (self.home / harness).mkdir()
        installed = subprocess.run(
            [*engine, "install", "--no-policy"],
            cwd=self.project,
            env=guarded_env(self.env.subprocess_env()),
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        assert installed.returncode == 0, installed.stdout[-2000:] + installed.stderr[-2000:]
        deployed = self.project / ".claude" / "skills" / "pdf" / "SKILL.md"
        # Identical bytes to the APM copy; different bytes; a copy holding a link.
        same = self.home / ".claude" / "skills" / "pdf"
        same.mkdir(parents=True)
        shutil.copyfile(deployed, same / "SKILL.md")
        mine = self.home / ".copilot" / "skills" / "notes"
        mine.mkdir(parents=True)
        (mine / "SKILL.md").write_text(
            "---\nname: notes\ndescription: mine\n---\nmy own notes\n", encoding="utf-8"
        )
        linked = self.home / ".copilot" / "skills" / "pdf"
        linked.mkdir(parents=True)
        shutil.copyfile(deployed, linked / "SKILL.md")
        (linked / "extra.md").symlink_to(deployed)

    @property
    def package(self) -> str:
        return f"{self.kit.as_posix()}@1.2.0"


@dataclass(frozen=True)
class _Run:
    """One in-process ``apm list`` run: its exit code and stdout."""

    exit_code: int
    output: str


@pytest.fixture(scope="module")
def world(tmp_path_factory, apm_engine_command) -> _World:
    return _World(tmp_path_factory.mktemp("list-views") / "world", apm_engine_command)


@pytest.fixture
def apm_list(world: _World, monkeypatch, capsys):
    monkeypatch.chdir(world.project)
    for name in ("HOME", "USERPROFILE", "APM_HOME", "APM_CACHE_DIR", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, world.env.process_environment[name])
    for name in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "JENKINS_URL", "BUILD_ID", "GITLAB_CI"):
        monkeypatch.delenv(name, raising=False)

    def run(*args: str) -> _Run:
        capsys.readouterr()
        try:
            cli.main(["list", *args], prog_name="apm", standalone_mode=False)
            code = 0
        except SystemExit as exc:
            code = int(exc.code or 0)
        return _Run(code, capsys.readouterr().out)

    return run


def _rows(text: str) -> set[tuple[str, ...]]:
    return set(list_oracle.rows(text))


def test_bare_list_groups_every_copy_by_folder(world: _World, apm_list) -> None:
    run = apm_list()
    code, text = run.exit_code, run.output
    assert code == 0
    pkg = world.package
    assert _rows(text) == {
        ("./.agents/skills", "notes", "skill", "project", "locked", pkg),
        ("./.agents/skills", "pdf", "skill", "project", "locked", pkg),
        ("./.claude/skills", "notes", "skill", "project", "locked", pkg),
        ("./.claude/skills", "pdf", "skill", "project", "locked", pkg),
        ("~/.claude/skills", "pdf", "skill", "user", "untracked", "no APM package"),
        ("~/.copilot/skills", "notes", "skill", "user", "untracked", "no APM package"),
        ("~/.copilot/skills", "pdf", "skill", "user", "untracked", "no APM package"),
    }
    assert list_oracle.footer(text) == [
        "    3 untracked (no APM package).",
        "[i] Copies with different files (project and user-scope skills): notes",
        "[>] One name, e.g.:             apm list pdf",
        "[>] One folder, e.g.:           apm list ./.agents/skills",
        "[>] One harness, e.g.:          apm list -t claude",
        "[>] Copies compared by content: apm list -v",
        "[>] A ticket:                   apm list -f json",
        _NOT_VISIBLE,
    ]
    # Only a line holding this world's long temp path may exceed 80 columns.
    stems = (world.env.root.as_posix(), os.path.realpath(world.env.root))
    assert all(len(line) <= 80 for line in text.splitlines() if not any(s in line for s in stems))


def test_verbose_compares_copies_by_content(world: _World, apm_list) -> None:
    run = apm_list("-v")
    code, text = run.exit_code, run.output
    assert code == 0
    files = {
        (row[0], row[1]): sub for row, sub in list_oracle.details(text) if row[0].startswith("~")
    }
    assert files == {
        ("~/.claude/skills", "pdf"): (f"files: same as {world.package}",),
        ("~/.copilot/skills", "notes"): (f"files: different from {world.package}",),
        ("~/.copilot/skills", "pdf"): ("files: not compared",),
    }
    project = [sub for row, sub in list_oracle.details(text) if row[0].startswith("./")]
    assert project == [("files: as installed",)] * 4


def test_name_view_lists_every_copy_and_makes_no_load_claim(world: _World, apm_list) -> None:
    run = apm_list("pdf")
    code, text = run.exit_code, run.output
    lines = text.splitlines()
    assert code == 0
    assert lines[0] == "pdf (skill): 4 copies, not all compared by content"
    assert lines[-4:] == [
        "[i] same as: identical bytes to that package's copy; not proof of origin",
        "[i] Which copy a harness loads is up to that harness: see its docs",
        "[>] Only one harness's folders, e.g.: apm list pdf -t claude",
        _NOT_VISIBLE,
    ]
    assert "    who put it there is unknown" in lines


def test_name_view_with_a_target_keeps_that_harness_folders(world: _World, apm_list) -> None:
    run = apm_list("notes", "-t", "copilot")
    code, text = run.exit_code, run.output
    lines = text.splitlines()
    assert code == 0
    assert lines[0] == "notes (skill): 2 copies in copilot's folders, 2 different sets of files"
    assert [line.split()[0] for line in lines if line.startswith(("    ./", "    ~/"))] == [
        "./.agents/skills/notes",
        "~/.copilot/skills/notes",
    ]


def test_folder_view_compares_each_copy_with_the_others(world: _World, apm_list) -> None:
    run = apm_list(str(world.home / ".claude" / "skills"))
    code, text = run.exit_code, run.output
    lines = text.splitlines()
    assert code == 0
    assert lines[0] == "Everything in ~/.claude/skills (user scope)"
    start = lines.index("    other copies, compared with this one:")
    assert lines[start + 1 : start + 4] == [
        f"      ./.agents/skills/pdf  {world.package}, same files",
        f"      ./.claude/skills/pdf  {world.package}, same files",
        "      ~/.copilot/skills/pdf  no APM package, not compared",
    ]
    assert apm_list(str(world.home / "no-such-folder")).exit_code == 1


def test_relative_folder_without_a_dot_prefix_is_a_folder(
    world: _World, apm_list, monkeypatch
) -> None:
    # #6032: from the world root, home/.claude/skills is an existing relative folder.
    monkeypatch.chdir(world.home.parent)
    folder = f"{world.home.name}/.claude/skills"
    bare = apm_list(folder, "-f", "json")
    dotted = apm_list(f"./{folder}", "-f", "json")
    assert (bare.exit_code, dotted.exit_code) == (0, 0)
    bare_doc, dotted_doc = json.loads(bare.output), json.loads(dotted.output)
    assert bare_doc["context"]["name"] is None
    assert [item["name"] for item in bare_doc["items"]] == ["pdf"]
    assert bare_doc["items"] == dotted_doc["items"]
    tilde = apm_list("~/.claude/skills", "-f", "json")
    assert json.loads(tilde.output)["items"] == bare_doc["items"]
    missing = apm_list(f"{world.home.name}/no-such-folder", "-f", "json")
    assert missing.exit_code == 1
    assert json.loads(missing.output)["context"]["name"] == f"{world.home.name}/no-such-folder"
    # A bare name stays a name even where a directory of that name exists.
    monkeypatch.chdir(world.home / ".claude" / "skills")
    assert (Path.cwd() / "pdf").is_dir()
    assert json.loads(apm_list("pdf", "-f", "json").output)["context"]["name"] == "pdf"


def test_target_view_filters_to_the_harness_folders(world: _World, apm_list) -> None:
    run = apm_list("-t", "copilot")
    code, text = run.exit_code, run.output
    assert code == 0
    assert {row[0] for row in list_oracle.rows(text)} == {"./.agents/skills", "~/.copilot/skills"}
    assert list_oracle.footer(text)[-3:] == [
        "[i] In more than one folder here: notes (different files), pdf (not compared)",
        "[>] One name, only copilot folders: apm list notes -t copilot",
        _NOT_VISIBLE,
    ]


def test_package_and_no_match_views(world: _World, apm_list) -> None:
    run = apm_list("kit")
    code, text = run.exit_code, run.output
    assert code == 0
    assert text.splitlines()[0] == f"APM package {world.kit.as_posix()}: 4 copies"
    run = apm_list("nope")
    code, text = run.exit_code, run.output
    assert code == 1
    assert text.splitlines()[:3] == [
        "nope: not found",
        "  NAME  KIND  SCOPE          STATUS     PACKAGE@PIN",
        "  nope  any   project, user  not found  none",
    ]


def test_json_agrees_with_the_text_and_publishes_labels_only(world: _World, apm_list) -> None:
    run = apm_list("-f", "json")
    code, raw = run.exit_code, run.output
    assert code == 0
    doc = list_oracle.document(raw)
    run = apm_list()
    _, text = run.exit_code, run.output
    assert doc["summary"]["copies"] == list_oracle.summary(text)
    labels = {
        (location["path"], location["status"], location["files"])
        for item in doc["items"]
        for location in item["locations"]
        if item["scope"] == "user"
    }
    home = os.path.realpath(world.home)
    assert {(os.path.realpath(path), status, files) for path, status, files in labels} == {
        (f"{home}/.claude/skills/pdf", "untracked", f"same as {world.package}"),
        (f"{home}/.copilot/skills/notes", "untracked", f"different from {world.package}"),
        (f"{home}/.copilot/skills/pdf", "untracked", "not compared"),
    }
    assert doc["different_files"] == ["notes"]
    assert "digest" not in raw and "content_class" not in raw


def test_no_view_changes_a_byte(world: _World, apm_list) -> None:
    roots = {"project": world.project, "home": world.home}
    before = ArtifactSnapshotSet.capture(roots)
    codes = [
        apm_list(*args).exit_code
        for args in ((), ("-v",), ("pdf",), ("-t", "copilot"), ("-f", "json"), ("nope",))
    ]
    codes.append(apm_list(str(world.home / ".claude" / "skills")).exit_code)
    assert codes == [0, 0, 0, 0, 0, 1, 0]
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))


def test_a_modified_copy_and_the_user_scope_views(world: _World, apm_list) -> None:
    edited = world.project / ".agents" / "skills" / "notes" / "SKILL.md"
    original = edited.read_bytes()
    edited.write_bytes(original + b"\nlocal edit\n")
    try:
        run = apm_list("notes")
        code, text = run.exit_code, run.output
        lines = text.splitlines()
        assert code == 0
        assert ("./.agents/skills", "notes") in {
            (row[0], row[1]) for row in list_oracle.rows(apm_list().output) if row[4] == "modified"
        }
        assert lines[-3:] == [
            "[>] Send the edit upstream: apm export-patch",
            "[>] Only one harness's folders, e.g.: apm list notes -t claude",
            _NOT_VISIBLE,
        ]
        assert (
            "[i] modified: apm install will not overwrite your edit; it keeps it and says so"
            in lines
        )
    finally:
        edited.write_bytes(original)
    run = apm_list("-g")
    code, text = run.exit_code, run.output
    assert code == 0
    assert text.splitlines()[0] == (
        "Agent config in your user folders (~, user scope); this project is skipped"
    )
    assert {row[3] for row in list_oracle.rows(text)} == {"user"}
    run = apm_list("-f", "json", "-t", "copilot")
    code, raw = run.exit_code, run.output
    assert code == 0
    assert list_oracle.document(raw)["context"]["target"] == "copilot"
