"""CHANGELOG fragments: the check, render and assemble commands on real files.

Fixtures are written in text mode, so on Windows they carry CRLF line endings,
as a Windows editor would save them.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]

ROOT = Path(__file__).parents[3]
SCRIPT = ROOT / ".apm/skills/cut-release/scripts/changelog_fragments.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cut_release_changelog_fragments", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


fragments = _load()
_REAL_GIT = fragments._git


@pytest.fixture(autouse=True)
def _previous_release_without_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer the removal check's git calls: release v0.1.0 has no catalog."""
    answers = {"describe": "v0.1.0\n", "rev-parse": "0" * 40 + "\n", "ls-tree": ""}

    def git(_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, answers[args[0]], "")

    monkeypatch.setattr(fragments, "_git", git)


PREAMBLE = "# Changelog\n\nIntro.\n\n"
PREVIOUS = "## [0.1.0] - 2026-01-01\n\n### Fixed\n\n- Old fix. (#1)\n"
FIXTURE = {
    "4120.fixed.md": "- `apm audit --ci` reports a missing lockfile entry once. (#4120)\n",
    "4107.added.md": "- `apm install --frozen` replays registry packages. (closes #4100, #4107)\n",
    "4133.fixed.md": "- Repository names ending in `g` install again. -- by @someone (#4133)\n",
    "4111.breaking-changes.md": (
        "- **BREAKING:** `apm pack` drops `--legacy`; use `--format apm`. (#4111)\n"
    ),
    "4150.security.md": "- Release CI refuses tags outside `main`. (#4150)\n",
}
# The block cut-release writes today: section order, one blank line around
# every heading, bullets by PR number within a section.
EXPECTED_BLOCK = """### Breaking changes

- **BREAKING:** `apm pack` drops `--legacy`; use `--format apm`. (#4111)

### Added

- `apm install --frozen` replays registry packages. (closes #4100, #4107)

### Fixed

- `apm audit --ci` reports a missing lockfile entry once. (#4120)
- Repository names ending in `g` install again. -- by @someone (#4133)

### Security

- Release CI refuses tags outside `main`. (#4150)
"""


def _project(root: Path, unreleased: str = "", files: dict[str, str] = FIXTURE) -> Path:
    (root / "CHANGELOG.md").write_text(
        f"{PREAMBLE}## [Unreleased]\n\n{unreleased}{PREVIOUS}", encoding="utf-8"
    )
    directory = root / "changelog.d"
    directory.mkdir()
    (directory / "README.md").write_text("# fragments\n", encoding="ascii")
    for name, text in files.items():
        (directory / name).write_text(text, encoding="ascii")
    return root


def _check(root: Path, name: str, data: bytes) -> int:
    directory = root / "changelog.d"
    directory.mkdir()
    (directory / name).write_bytes(data)
    return fragments.main(["--root", str(root), "check"])


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("12.fixed.md", "- Effect. (#12)"),
        ("12.upgrade-notes.md", "- Effect. (closes #3, #12)"),
        ("12.breaking-changes.md", "- **BREAKING:** Effect; migrate. (#12)"),
        ("12.breaking-changes-and-upgrade-notes.md", "- Effect. (#12)"),
        ("12.security.md", "- Effect. (#10, #11, #12)"),
        ("12.added.md", "- Effect. -- by @user (#12)"),
        ("12.fixed.md", "- Effect. (#12)\n<!-- ledger: n/a test-infra: a flaky shard -->"),
    ],
)
@pytest.mark.parametrize("ending", ["", "\n", "\r\n"], ids=["no-eol", "lf", "crlf"])
def test_valid_fragments_pass_check_with_any_line_ending(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, line: str, ending: str
) -> None:
    assert _check(tmp_path, name, (line + ending).encode("ascii")) == 0

    assert capsys.readouterr().out == "[+] 1 changelog fragment(s) valid\n"


@pytest.mark.parametrize(
    ("name", "text", "problem"),
    [
        ("fix-12.md", "- Effect. (#12)\n", "name must be"),
        ("12.highlights.md", "- Effect. (#12)\n", "unknown section 'highlights'"),
        ("12.fixes.md", "- Effect. (#12)\n", "unknown section 'fixes'"),
        ("12.fixed.md", "- One. (#12)\n- Two. (#12)\n", "exactly one bullet line"),
        ("12.fixed.md", "- One. (#12)\r\n- Two. (#12)\r\n", "exactly one bullet line"),
        ("12.fixed.md", "- One. (#12)\n<!-- ledger: n/a -->\n", "exactly one bullet line"),
        ("12.fixed.md", "- One. (#12)\nledger: n/a test-infra: x\n", "exactly one bullet line"),
        (
            "12.fixed.md",
            "- One. (#12)\n<!-- ledger: n/a test-infra: x -->\nx\n",
            "exactly one bullet line",
        ),
        ("12.fixed.md", "- One. (#12)\r", "printable ASCII"),
        ("12.fixed.md", "", "exactly one bullet line"),
        ("12.fixed.md", "- Effect \u2014 done. (#12)\n", "printable ASCII"),
        ("12.fixed.md", "Effect. (#12)\n", "single '- ' bullet"),
        ("12.fixed.md", "- Effect. (#12) \n", "single '- ' bullet"),
        ("12.fixed.md", "- Effect. (#13)\n", "(#12)"),
        ("12.fixed.md", "- Effect. (#12, #13)\n", "(#12)"),
        ("12.fixed.md", "- Effect.\n", "(#12)"),
        ("12.breaking-changes.md", "- Fix to promised behaviour. (#12)\n", "must start with"),
        ("12.fixed.md", "- **BREAKING:** Effect. (#12)\n", "goes only in Breaking"),
        ("12.upgrade-notes.md", "- **BREAKING:** Effect. (#12)\n", "goes only in Breaking"),
        (
            "12.breaking-changes-and-upgrade-notes.md",
            "- Effect, **BREAKING:** later. (#12)\n",
            "goes only in Breaking",
        ),
    ],
)
def test_invalid_fragments_name_the_broken_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, text: str, problem: str
) -> None:
    assert _check(tmp_path, name, text.encode("utf-8")) == 1

    out = capsys.readouterr().out
    assert out.startswith(f"[x] changelog.d/{name}: ")
    assert problem in out


def _render(root: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> str:
    assert fragments.main(["--root", str(root), "render", *extra]) == 0
    return capsys.readouterr().out


def test_render_of_fixture_fragments_matches_todays_block(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path)

    assert _render(root, capsys) == EXPECTED_BLOCK
    assert _render(root, capsys, "--version", "0.2.0", "--date", "2026-02-02") == (
        f"## [0.2.0] - 2026-02-02\n\n{EXPECTED_BLOCK}"
    )


def test_render_puts_legacy_unreleased_bullets_before_fragments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy = "### Fixed\n\n- Legacy fix. (#4000)\n\n### Removed\n\n- Legacy removal. (#4001)\n\n"
    root = _project(tmp_path, legacy, {"4120.fixed.md": FIXTURE["4120.fixed.md"]})

    assert _render(root, capsys) == (
        "### Removed\n\n- Legacy removal. (#4001)\n\n"
        "### Fixed\n\n- Legacy fix. (#4000)\n"
        "- `apm audit --ci` reports a missing lockfile entry once. (#4120)\n"
    )


def test_legacy_combined_section_is_split_by_the_breaking_marker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy = "### Breaking changes and upgrade notes\n\n- Set `transport:`. (#4001)\n\n"
    files = {
        "4111.breaking-changes-and-upgrade-notes.md": FIXTURE["4111.breaking-changes.md"],
        "4112.breaking-changes-and-upgrade-notes.md": "- Rename `x` to `y`. (#4112)\n",
    }
    root = _project(tmp_path, legacy, files)

    assert _render(root, capsys) == (
        "### Breaking changes\n\n"
        "- **BREAKING:** `apm pack` drops `--legacy`; use `--format apm`. (#4111)\n\n"
        "### Upgrade notes\n\n- Set `transport:`. (#4001)\n- Rename `x` to `y`. (#4112)\n"
    )


FIXES_ONLY = {
    "4120.fixed.md": FIXTURE["4120.fixed.md"],
    "4121.changed.md": "- `apm list` prints paths relative to the project. (#4121)\n",
    "4122.deprecated.md": "- `apm foo` is deprecated; use `apm bar`. (#4122)\n",
    "4150.security.md": FIXTURE["4150.security.md"],
}


def test_patch_release_with_fixes_only_renders(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path, files=FIXES_ONLY)

    out = _render(root, capsys, "--version", "0.41.1", "--date", "2026-02-02")

    assert out.startswith("## [0.41.1] - 2026-02-02\n\n### Changed\n")
    assert "### Security" in out


@pytest.mark.parametrize(
    ("name", "line", "section"),
    [
        ("12.added.md", "- `apm new` scaffolds a package. (#12)", "Added"),
        ("12.removed.md", "- `apm old` is gone. (#12)", "Removed"),
        ("12.upgrade-notes.md", "- Set `transport:` in `apm.yml`. (#12)", "Upgrade notes"),
        ("12.breaking-changes.md", "- **BREAKING:** Drop `--x`; use `--y`. (#12)", "Breaking"),
    ],
)
def test_patch_release_refuses_anything_but_fixes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, line: str, section: str
) -> None:
    root = _project(tmp_path, files={**FIXES_ONLY, name: f"{line}\n"})
    before = (root / "CHANGELOG.md").read_text(encoding="utf-8")

    code = fragments.main(
        ["--root", str(root), "assemble", "--version", "0.41.1", "--date", "2026-02-02"]
    )

    assert code == 1
    out = capsys.readouterr().out
    assert f"[x] 0.41.1 is a patch release but has {section}" in out
    assert "a patch carries fixes only" in out
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == before
    assert (root / "changelog.d" / name).exists()
    assert _render(root, capsys, "--version", "0.42.0", "--date", "2026-02-02").startswith(
        "## [0.42.0]"
    )


@pytest.mark.parametrize(
    ("version", "name", "line"),
    [
        ("0.40.3", "6158.upgrade-notes.md", "- Run `apm install` once to refresh pins. (#6158)"),
        ("0.40.2", "6100.removed.md", "- `apm old` is gone. (#6100)"),
        (
            "0.40.4",
            "6303.added.md",
            "- The compatibility page states the release policy: patch releases carry fixes "
            "only, and a breaking change needs two minor releases of deprecation warning "
            "first. (#6303)",
        ),
    ],
)
def test_patches_before_the_policy_starts_still_render(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], version: str, name: str, line: str
) -> None:
    root = _project(tmp_path, files={**FIXES_ONLY, name: f"{line}\n"})

    out = _render(root, capsys, "--version", version, "--date", "2026-02-02")

    assert out.startswith(f"## [{version}] - 2026-02-02\n")
    assert line in out


def test_assemble_writes_the_version_block_and_deletes_fragments(tmp_path: Path) -> None:
    root = _project(tmp_path, "### Changed\n\n- Legacy change. (#4001)\n\n")

    removed = fragments.assemble(root, "0.2.0", "2026-02-02")

    assert sorted(path.name for path in removed) == sorted(FIXTURE)
    assert [path.name for path in (root / "changelog.d").iterdir()] == ["README.md"]
    block = EXPECTED_BLOCK.replace(
        "### Fixed", "### Changed\n\n- Legacy change. (#4001)\n\n### Fixed"
    )
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == (
        f"{PREAMBLE}## [Unreleased]\n\n## [0.2.0] - 2026-02-02\n\n{block}\n{PREVIOUS}"
    )
    assert b"\r" not in (root / "CHANGELOG.md").read_bytes()


@pytest.mark.parametrize(
    ("version", "date", "extra", "message"),
    [
        ("0.1.0", "2026-02-02", {}, "already has"),
        ("v0.2.0", "2026-02-02", {}, "X.Y.Z"),
        ("0.2.0", "02/02/2026", {}, "YYYY-MM-DD"),
        ("0.1.1", "2026-02-02", {}, "patch release but has Breaking changes"),
        ("0.41.1", "2026-02-02", {}, "patch release but has Breaking changes"),
        ("1.0.1-rc1", "2026-02-02", {}, "patch release but has Breaking changes"),
        ("0.2.0", "2026-02-02", {"9.fixed.md": "- Two\n- lines (#9)\n"}, "9.fixed.md"),
    ],
)
def test_assemble_refuses_without_writing(
    tmp_path: Path, version: str, date: str, extra: dict[str, str], message: str
) -> None:
    root = _project(tmp_path, files={**FIXTURE, **extra})
    before = (root / "CHANGELOG.md").read_text(encoding="utf-8")

    with pytest.raises(fragments.ChangelogError, match=message):
        fragments.assemble(root, version, date)

    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == before
    assert len(list((root / "changelog.d").iterdir())) == len(FIXTURE) + len(extra) + 1


def test_check_command_reports_every_bad_fragment(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path, files={"5.fixed.md": "- Ok. (#6)\n", "x.md": "- Ok. (#7)\n"})

    assert fragments.main(["--root", str(root), "check"]) == 1

    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in lines] == [
        "[x] changelog.d/5.fixed.md",
        "[x] changelog.d/x.md",
    ]


def test_a_ledger_not_applicable_comment_never_reaches_the_changelog(tmp_path: Path) -> None:
    # Text mode, like every fixture here: CRLF on Windows, so both endings are covered.
    marked = "- `apm audit --ci` reports a missing lockfile entry once. (#4120)\n"
    files = {**FIXTURE, "4120.fixed.md": marked + "<!-- ledger: n/a test-infra: a flake -->\n"}
    root = _project(tmp_path, files=files)

    fragments.assemble(root, "0.2.0", "2026-02-02")

    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "ledger: n/a" not in changelog
    assert f"## [0.2.0] - 2026-02-02\n\n{EXPECTED_BLOCK}\n" in changelog


@pytest.mark.parametrize(("version", "allowed"), [("1.0.1", False), ("0.41.1", True)])
@pytest.mark.parametrize("name", ["12.changed.md", "12.deprecated.md"])
def test_patch_from_the_release_bar_refuses_changed_and_deprecated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], version: str, allowed: bool, name: str
) -> None:
    root = _project(
        tmp_path, files={"4120.fixed.md": FIXTURE["4120.fixed.md"], name: "- X. (#12)\n"}
    )

    code = fragments.main(
        ["--root", str(root), "render", "--version", version, "--date", "2026-02-02"]
    )

    out = capsys.readouterr().out
    if allowed:
        assert code == 0 and out.startswith(f"## [{version}] - 2026-02-02\n")
    else:
        assert code == 1
        assert f"[x] {version} is a patch release but has" in out
        assert "move a fix to Fixed (or Security)" in out
        assert "Fixed or Changed" not in out


# The shape of the 1.0.1 block whose tag was deleted: a Changed section, a
# Known issues section and more than ten bullets.
REFUSED_1_0_1 = (
    "## [1.0.1] - 2026-12-19\n\n### Highlights\n\n- Known issues fixed. (#6655)\n\n"
    "### Changed\n\n- Docs pages added. (#7073)\n\n### Fixed\n\n"
    + "".join(f"- Fix {n}. (#{n})\n" for n in range(7100, 7108))
    + "\n### Known issues\n\n- A bundle deploys file by file. (#6823)\n"
)
CLEAN_1_0_1 = (
    "## [1.0.1] - 2026-12-19\n\n### Highlights\n\n- The 1.0.0 issues are fixed. (#6655)\n\n"
    "### Fixed\n\n- `apm uninstall` removes MCP servers. (#7120)\n\n"
    "### Security\n\n- The stricter policy action wins. (#7104)\n"
)


def _release_check(
    root: Path, capsys: pytest.CaptureFixture[str], block: str, version: str, *extra: str
) -> tuple[int, str]:
    # Text mode: CRLF on Windows; the digest is of the LF-normalized block.
    (root / "CHANGELOG.md").write_text(
        f"{PREAMBLE}## [Unreleased]\n\n{block}\n\n{PREVIOUS}", encoding="utf-8"
    )
    code = fragments.main(["--root", str(root), "release-check", "--version", version, *extra])
    return code, capsys.readouterr().out


def test_release_check_refuses_the_deleted_1_0_1_block_with_every_problem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _release_check(tmp_path, capsys, REFUSED_1_0_1, "1.0.1")

    assert code == 1
    assert "[x] 1.0.1 lists known issues: known issues are fixed before the tag" in out
    assert "[x] 1.0.1 is a patch but has Changed" in out
    assert "[x] 1.0.1 has 11 bullets; a patch has at most 10" in out
    assert "[+]" not in out
    assert f"[i] sha256 {fragments.block_digest(REFUSED_1_0_1)}" in out


def test_release_check_passes_a_clean_patch_and_binds_the_approved_digest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    digest = hashlib.sha256(CLEAN_1_0_1.encode("utf-8")).hexdigest()

    code, out = _release_check(tmp_path, capsys, CLEAN_1_0_1, "1.0.1")
    assert code == 0
    assert "[+] 1.0.1: release bar met (3 bullets, sections: Highlights, Fixed, Security)" in out
    assert f"[i] sha256 {digest}" in out
    assert "[!] no --approved-sha256" in out

    code, out = _release_check(
        tmp_path, capsys, CLEAN_1_0_1, "1.0.1", "--approved-sha256", "0" * 64
    )
    assert code == 1
    assert "differs from the approved" in out

    code, out = _release_check(tmp_path, capsys, CLEAN_1_0_1, "1.0.1", "--approved-sha256", digest)
    assert code == 0
    assert "[!]" not in out


@pytest.mark.parametrize("heading", ["### Known issues", "## Known Issues", "#### Known issue"])
def test_release_check_refuses_known_issues_on_a_minor_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], heading: str
) -> None:
    block = (
        "## [1.1.0] - 2026-12-20\n\n### Changed\n\n- `apm x` is faster. (#1)\n\n"
        f"{heading}\n\n- Y is broken. (#2)\n"
    )

    code, out = _release_check(tmp_path, capsys, block, "1.1.0")

    assert code == 1
    assert out.splitlines()[0] == (
        "[x] 1.1.0 lists known issues: known issues are fixed before the tag, never listed"
    )
    assert _release_check(tmp_path, capsys, block.split(heading)[0].rstrip(), "1.1.0")[0] == 0
    assert (
        "has no '## [9.9.9] - DATE' block"
        in _release_check(tmp_path, capsys, CLEAN_1_0_1, "9.9.9")[1]
    )


@pytest.mark.parametrize(
    "heading",
    ["   ### Known issues", "# Known issues", "Known issues\n---", "Known issues\n==="],
    ids=["atx-indent-3", "atx-level-1", "setext-dash", "setext-equals"],
)
def test_release_check_reads_every_known_issues_heading_spelling(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], heading: str
) -> None:
    block = (
        f"## [1.1.0] - 2026-12-20\n\n### Fixed\n\n- `apm x` works. (#1)\n\n{heading}\n\n- Y. (#2)\n"
    )

    code, out = _release_check(tmp_path, capsys, block, "1.1.0")

    assert code == 1
    assert "[x] 1.1.0 lists known issues: known issues are fixed before the tag" in out


@pytest.mark.parametrize(
    "heading",
    [
        "## Changed",
        "#### Changed",
        "###\tChanged",
        "   ### Changed",
        "### Changed ###",
        "Changed\n-------",
    ],
    ids=["atx-level-2", "atx-level-4", "atx-tab", "atx-indent-3", "atx-closing-hashes", "setext"],
)
def test_release_check_reads_every_patch_section_heading_spelling(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], heading: str
) -> None:
    block = f"{CLEAN_1_0_1}\n{heading}\n\n- `apm list` output is shorter. (#7)\n"

    code, out = _release_check(tmp_path, capsys, block, "1.0.1")

    assert code == 1
    assert "[x] 1.0.1 is a patch but has Changed; a patch has only" in out


@pytest.mark.parametrize(
    "marker", ["* ", "+ ", "-\t", "   * "], ids=["star", "plus", "dash-tab", "star-indent-3"]
)
def test_release_check_counts_every_list_item_spelling(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], marker: str
) -> None:
    items = "".join(f"{marker}Fix {n}. (#{n})\n" for n in range(11))
    block = f"## [1.0.1] - 2026-12-19\n\n### Fixed\n\n{items}\n* * *\n"

    code, out = _release_check(tmp_path, capsys, block, "1.0.1")

    assert code == 1
    assert "[x] 1.0.1 has 11 bullets; a patch has at most 10" in out


@pytest.mark.parametrize(
    "block",
    [
        "   " + CLEAN_1_0_1,
        f"{CLEAN_1_0_1}\n   ## [1.0.0] - 2026-12-18\n\n### Known issues\n\n- Old. (#1)\n",
    ],
    ids=["start-heading-indent-3", "end-heading-indent-3"],
)
def test_release_check_bounds_the_block_by_indented_version_headings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], block: str
) -> None:
    code, out = _release_check(tmp_path, capsys, block, "1.0.1")

    assert code == 0
    assert "[+] 1.0.1: release bar met (3 bullets, sections: Highlights, Fixed, Security)" in out


CLEAN_BODY = (
    "### Highlights\n\n- The 1.0.0 issues are fixed. (#6655)\n\n"
    "### Fixed\n\n- `apm uninstall` removes MCP servers. (#7120)\n\n"
    "### Security\n\n- The stricter policy action wins. (#7104)\n"
)
DIGEST_LINE = f"approved-sha256: {hashlib.sha256(CLEAN_1_0_1.encode('utf-8')).hexdigest()}"


@pytest.mark.parametrize(
    ("tag_args", "problem"),
    [
        (["-a", "-m", f"Release 1.0.1\n\n{DIGEST_LINE}"], None),
        (["-a", "-m", f"approved-sha256: {'0' * 64}"], "differs from the digest approved in tag"),
        (["-a", "-m", "Release 1.0.1"], "needs exactly one line 'approved-sha256: <64 hex>'"),
        ([], "is lightweight; the approved digest travels in an annotated tag"),
        (None, "tag v1.0.1 does not exist"),
    ],
    ids=[
        "annotated-approved",
        "annotated-other-digest",
        "annotated-no-digest",
        "lightweight",
        "missing",
    ],
)
def test_release_check_reads_the_approved_digest_from_the_annotated_tag(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tag_args: list[str] | None,
    problem: str | None,
) -> None:
    monkeypatch.setattr(fragments, "_git", _REAL_GIT)
    identity = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid"}
    identity |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    env = {**os.environ, **identity, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "release"]):
        subprocess.run(["git", "-C", str(tmp_path), *args], env=env, check=True)
    if tag_args is not None:
        subprocess.run(
            ["git", "-C", str(tmp_path), "tag", *tag_args, "v1.0.1"], env=env, check=True
        )
    body = tmp_path / "notes.md"

    code, out = _release_check(
        tmp_path,
        capsys,
        CLEAN_1_0_1,
        "1.0.1",
        "--approved-sha256-from-tag",
        "v1.0.1",
        "--body-out",
        str(body),
    )

    if problem is None:
        assert code == 0
        assert "[+] 1.0.1: release bar met" in out and "[!]" not in out
        assert body.read_text(encoding="utf-8") == CLEAN_BODY
    else:
        assert code == 1
        assert problem in out
        assert [line for line in out.splitlines() if line.startswith("[x]")] == [
            line for line in out.splitlines() if problem in line
        ]
        assert not body.exists()


def test_release_notes_writes_the_body_without_the_bar(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "CHANGELOG.md").write_text(f"{PREAMBLE}{CLEAN_1_0_1}\n{PREVIOUS}", encoding="utf-8")
    body = tmp_path / "notes.md"

    code = fragments.main(
        ["--root", str(tmp_path), "release-notes", "--version", "1.0.1", "--out", str(body)]
    )

    assert code == 0
    assert body.read_text(encoding="utf-8") == CLEAN_BODY
    assert f"[i] sha256 {fragments.block_digest(CLEAN_1_0_1)}" in capsys.readouterr().out
