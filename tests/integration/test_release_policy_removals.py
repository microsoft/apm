"""Release prep refuses removing a deprecation before it has warned for two minor releases.

The policy is docs/src/content/docs/reference/compatibility.md, "Versions and
deprecations": a removal is a ``src/apm_cli/core/deprecations.py`` catalog key
present at the previous release tag and gone from the release tree.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from apm_cli.utils.git_env import get_git_executable, git_subprocess_env

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / ".apm/skills/cut-release/scripts/changelog_fragments.py"
CHANGELOG = "# Changelog\n\n## [Unreleased]\n\n## [0.1.0] - 2026-01-01\n"
FIX = "- `apm list` prints paths relative to the project. (#12)\n"


def _load(script: Path = SCRIPT, name: str = "cut_release_changelog_policy") -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


fragments = _load()


def _render(root: Path, capsys: pytest.CaptureFixture[str], version: str) -> str:
    code = fragments.main(
        ["--root", str(root), "render", "--version", version, "--date", "2026-02-02"]
    )
    out = capsys.readouterr().out
    assert code == 0, out
    return out


CATALOG = "src/apm_cli/core/deprecations.py"


def _git(root: Path, *args: str) -> None:
    result = subprocess.run(
        [get_git_executable(), *args],
        cwd=root,
        env=git_subprocess_env(),
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _released_catalog(root: Path, tag: str, entries: str | None) -> Path:
    """A git repository whose tag ``tag`` ships a catalog with ``entries`` (None: no catalog)."""
    (root / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    (root / "changelog.d").mkdir()
    (root / "changelog.d" / "12.fixed.md").write_text(FIX, encoding="ascii")
    catalog = root / CATALOG
    catalog.parent.mkdir(parents=True)
    if entries is not None:
        catalog.write_text(f"_CATALOG = (\n{entries})\n", encoding="utf-8")
    else:
        (root / "README.md").write_text("fixture\n", encoding="ascii")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "fixture@example.invalid")
    _git(root, "config", "user.name", "Fixture")
    _tag_release(root, tag)
    return catalog


def _tag_release(root: Path, tag: str) -> None:
    """Record another release even if its catalog is unchanged."""
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", tag)
    _git(root, "tag", tag)


@pytest.mark.parametrize(
    ("entry", "base", "version", "problem"),
    [
        (
            'Deprecation("old-flag", "flag", "new", "use new", since="0.41.0")',
            "v0.41.0",
            "0.42.0",
            "earliest removal: 0.43.0",
        ),
        (
            'Deprecation(key="old-flag", removal="0.43.0")',
            "v0.42.0",
            "0.43.0",
            "warning's age is unknown",
        ),
        (
            'Deprecation(key="old-flag", since="0.43.0", removal="1.0")',
            "v0.43.0",
            "1.0.0",
            "must warn for 2 minor releases",
        ),
        (
            'Deprecation(key="old-flag", since="0.40.3", removal="0.43.0")',
            "v0.42.0",
            "0.43.0",
            "must warn for 2 minor releases",
        ),
        (
            'Deprecation(key="old-flag", since="0.41.0")',
            "v0.41.0",
            "0.42.0",
            "warning first shipped in 0.41.0; it must warn for 2 minor releases first "
            "(earliest removal: 0.43.0)",
        ),
        (
            'Deprecation(key="old-flag", since="0.40.3")',
            "v0.40.3",
            "0.41.0",
            "earliest removal: 0.42.0",
        ),
        ('Deprecation(key="old-flag")', "v0.42.0", "0.44.0", "has no 'since'"),
        (
            'Deprecation(key="old-flag", since="0.41.0", removal="0.45.0")',
            "v0.44.0",
            "0.44.0",
            "before its announced removal in 0.45.0",
        ),
        (
            'Deprecation(key="old-flag", since="0.30.0")',
            "v0.43.0",
            "0.43.1",
            "removals ship only in minor releases",
        ),
    ],
)
def test_release_refuses_a_removal_without_two_minors_of_warning(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    entry: str,
    base: str,
    version: str,
    problem: str,
) -> None:
    catalog = _released_catalog(tmp_path, base, f"    {entry},\n")
    catalog.write_text("_CATALOG = ()\n", encoding="utf-8")

    code = fragments.main(
        ["--root", str(tmp_path), "assemble", "--version", version, "--date", "2026-02-02"]
    )

    assert code == 1
    out = capsys.readouterr().out
    assert f"[x] {version} removes deprecation 'old-flag'" in out
    assert problem in out
    assert (tmp_path / "changelog.d" / "12.fixed.md").exists()
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == CHANGELOG


@pytest.mark.parametrize("command", ["render", "assemble"])
@pytest.mark.parametrize("base", ["v0.44.0", "v0.44.1"])
def test_claimed_since_is_not_a_shipped_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str, base: str
) -> None:
    catalog = _released_catalog(tmp_path, "v0.43.0", "")
    catalog.write_text('_CATALOG = (Deprecation(key="trial", since="0.43.0"),)\n', encoding="utf-8")
    _tag_release(tmp_path, "v0.44.0")
    if base != "v0.44.0":
        _tag_release(tmp_path, base)
    catalog.write_text("_CATALOG = ()\n", encoding="utf-8")

    def snapshot() -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    before = snapshot()
    code = fragments.main(
        [
            *("--root", str(tmp_path), command, "--version", "1.0.0"),
            *("--date", "2026-02-02", "--base-ref", base),
        ]
    )

    assert code == 1
    out = capsys.readouterr().out
    assert "[x] 1.0.0 removes deprecation 'trial'" in out
    assert "must warn for 2 minor releases" in out
    assert snapshot() == before


@pytest.mark.parametrize(
    ("entry", "tags", "version"),
    [
        ('Deprecation(key="old-flag", since="0.41.0")', ("v0.41.0", "v0.42.0"), "0.43.0"),
        ('Deprecation(key="old-flag", since="0.40.3", removal="0.41.0")', ("v0.40.3",), "0.41.0"),
        ('Deprecation(key="old-flag", removal="0.41.0")', ("v0.40.3",), "0.41.0"),
        (
            'Deprecation(key="old-flag", since="0.12.0", removal="1.0")',
            ("v0.40.3", "v0.45.0"),
            "1.0.0",
        ),
        ('Deprecation(key="trial", since="0.43.0")', ("v0.43.0", "v0.44.0"), "1.0.0"),
        # #6297 removes this entry in 1.0.0, with its v0.41.0 catalog fields (no 'since').
        ('Deprecation(key="mcp-angle-var", removal="1.0")', ("v0.40.3", "v0.41.0"), "1.0.0"),
        # #6296 removes this entry in 1.0.0, with its v0.41.0 catalog fields.
        (
            'Deprecation(key="target-agents", since="0.12.0", removal="1.0")',
            ("v0.40.3", "v0.41.0"),
            "1.0.0",
        ),
    ],
    ids=[
        "two-minors",
        "announced-before-policy",
        "no-since-announced",
        "major",
        "two-before-1",
        "mcp-angle-var-6297",
        "target-agents-6296",
    ],
)
def test_release_accepts_a_removal_the_policy_allows(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    entry: str,
    tags: tuple[str, ...],
    version: str,
) -> None:
    catalog = _released_catalog(tmp_path, tags[0], f"    {entry},\n")
    for tag in tags[1:]:
        _tag_release(tmp_path, tag)
    catalog.write_text("_CATALOG = ()\n", encoding="utf-8")

    out = _render(tmp_path, capsys, version)

    assert out.startswith(f"## [{version}] - 2026-02-02\n")


@pytest.mark.parametrize("copy", [".apm", ".agents"])
@pytest.mark.parametrize(
    ("date", "refused"), [("2027-02-16", True), ("2027-02-17", False)], ids=["early", "on-floor"]
)
def test_a_removal_waits_for_its_announced_floor_date(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], copy: str, date: str, refused: bool
) -> None:
    """'v0.43.0 or later (not before 2027-02-17)': two warned minors are not enough before then."""
    script = _load(
        ROOT / copy / "skills/cut-release/scripts/changelog_fragments.py",
        f"cut_release_changelog_policy_{copy[1:]}",
    )
    entry = (
        'Deprecation(key="old-flag", since="0.41.0", removal="0.43.0", removal_floor="2027-02-17")'
    )
    catalog = _released_catalog(tmp_path, "v0.41.0", f"    {entry},\n")
    _tag_release(tmp_path, "v0.42.0")
    catalog.write_text("_CATALOG = ()\n", encoding="utf-8")

    code = script.main(["--root", str(tmp_path), "assemble", "--version", "0.43.0", "--date", date])

    out = capsys.readouterr().out
    assert code == (1 if refused else 0), out
    changelog = (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8")
    if refused:
        assert "[x] 0.43.0 removes deprecation 'old-flag'" in out
        assert "not before 2027-02-17" in out
        assert changelog == CHANGELOG
    else:
        assert f"## [0.43.0] - {date}" in changelog


def test_a_kept_deprecation_is_not_a_removal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _released_catalog(tmp_path, "v0.41.0", '    Deprecation(key="old-flag", since="0.41.0"),\n')

    out = _render(tmp_path, capsys, "0.41.1")

    assert out.startswith("## [0.41.1] - 2026-02-02\n")


def test_deleting_the_catalog_removes_every_entry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    catalog = _released_catalog(
        tmp_path, "v0.41.0", '    Deprecation(key="old-flag", since="0.41.0"),\n'
    )
    catalog.unlink()

    code = fragments.main(
        ["--root", str(tmp_path), "assemble", "--version", "0.42.0", "--date", "2026-02-02"]
    )

    assert code == 1
    out = capsys.readouterr().out
    assert "[x] 0.42.0 removes deprecation 'old-flag'" in out
    assert "earliest removal: 0.43.0" in out
    assert (tmp_path / "changelog.d" / "12.fixed.md").exists()
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == CHANGELOG


def test_a_base_ref_that_does_not_resolve_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _released_catalog(tmp_path, "v0.41.0", '    Deprecation(key="old-flag", since="0.41.0"),\n')

    code = fragments.main(
        [
            *("--root", str(tmp_path), "assemble", "--version", "0.42.0"),
            *("--date", "2026-02-02", "--base-ref", "v0.4l.0"),
        ]
    )

    assert code == 1
    out = capsys.readouterr().out
    assert "[x] cannot check removals: --base-ref 'v0.4l.0' is not a commit here" in out
    assert (tmp_path / "changelog.d" / "12.fixed.md").exists()
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == CHANGELOG


def test_a_base_release_without_a_catalog_has_no_removals(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    catalog = _released_catalog(tmp_path, "v0.40.0", None)
    catalog.write_text('_CATALOG = (Deprecation(key="new", since="0.41.0"),)\n', encoding="utf-8")

    out = _render(tmp_path, capsys, "0.41.0")

    assert out.startswith("## [0.41.0] - 2026-02-02\n")
