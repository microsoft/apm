"""The git-ignored, untracked paths compile placement skips (#7446).

Runs real git against a throwaway checkout and compiles it in process: an ignored,
untracked folder never gets an AGENTS.md, a tracked file inside an ignored folder
still places one, a project outside git keeps every file, and the compile reads
the checkout through one git listing.
"""

from __future__ import annotations

import shutil
import subprocess
import unicodedata
from pathlib import Path

import pytest

from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.install.checkout_listing import share_checkout_listing

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-compile-nested-git-boundary")]

_HTML_RULE = "Use semantic HTML."


def _write(root: Path, relative_path: str, text: str = "x\n") -> None:
    path = root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(root), *args],
        check=True,
        capture_output=True,
    )


def _project(root: Path, *, git: bool = True) -> Path:
    """A project whose public/ and out/ hold HTML; git ignores both when *git*."""
    _write(root, "apm.yml", "name: p\nversion: 1.0.0\ntargets: [codex]\n")
    for name, applies, body in (
        ("general", "**", "Be concise."),
        ("html", "**/*.html", _HTML_RULE),
    ):
        _write(
            root,
            f".apm/instructions/{name}.instructions.md",
            f"---\ndescription: {name}\napplyTo: '{applies}'\n---\n\n{body}\n",
        )
    _write(root, "src/app.py")
    _write(root, "public/tracked/index.html", "<html></html>\n")
    _write(root, "public/generated/index.html", "<html></html>\n")
    _write(root, "out/deep/page.html", "<html></html>\n")
    if git:
        _git(root, "init", "-q")
        _write(root, ".gitignore", "public/\nout/\n")
        _git(root, "add", ".gitignore", "apm.yml", "src/app.py", ".apm")
        _git(root, "add", "-f", "public/tracked/index.html")
    return root


def _compile(root: Path) -> None:
    config = CompilationConfig.from_apm_yml(root, target=frozenset({"agents"}))
    result = AgentsCompiler(str(root)).compile(config)
    assert result.success, result.errors


def test_an_ignored_untracked_folder_never_places_and_a_tracked_file_does(tmp_path) -> None:
    root = _project(tmp_path)

    _compile(root)

    assert not (root / "out" / "deep" / "AGENTS.md").exists()
    assert not (root / "public" / "generated" / "AGENTS.md").exists()
    assert _HTML_RULE in (root / "public" / "tracked" / "AGENTS.md").read_text(encoding="utf-8")
    assert _HTML_RULE not in (root / "AGENTS.md").read_text(encoding="utf-8")


def test_a_project_outside_git_keeps_every_file(tmp_path) -> None:
    root = _project(tmp_path / "plain", git=False)

    _compile(root)

    # HTML in three folders: the rule covers them from the root, as on main.
    assert _HTML_RULE in (root / "AGENTS.md").read_text(encoding="utf-8")
    assert not (root / "public" / "tracked" / "AGENTS.md").exists()


def test_a_project_inside_an_ignored_folder_keeps_every_file(tmp_path) -> None:
    _git(tmp_path, "init", "-q")
    _write(tmp_path, ".gitignore", "generated/\n")
    root = _project(tmp_path / "generated" / "project", git=False)

    _compile(root)

    assert _HTML_RULE in (root / "AGENTS.md").read_text(encoding="utf-8")
    assert not (root / "public" / "tracked" / "AGENTS.md").exists()


def test_a_shared_compile_lists_the_checkout_once(tmp_path, monkeypatch) -> None:
    """Placement and the tracked-path questions read one ``git ls-files``."""
    from apm_cli.install.overlay_state import tracked_paths

    root = _project(tmp_path)
    spawns: list[list[str]] = []
    real_run = subprocess.run

    def counted(argv, *args, **kwargs):
        spawns.append([str(part) for part in argv])
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counted)
    with invocation_scope():
        share_checkout_listing()
        _compile(root)
        _compile(root)
        tracked = tracked_paths(root, ["public/tracked", "public/generated", "out"])

    listings = [argv for argv in spawns if "ls-files" in argv]
    assert len(listings) == 1, listings
    assert tracked == frozenset({"public/tracked"})
    assert not (root / "public" / "generated" / "AGENTS.md").exists()


def test_a_project_not_yet_committed_inside_a_repository_keeps_every_file(tmp_path) -> None:
    """git lists such a project as ``? ./``: nothing in it is ignored, so placement is
    main's (red at 754ff0d8: every file read as ignored, all rules in the root file)."""
    _git(tmp_path, "init", "-q")
    _write(tmp_path, "README.md", "seed\n")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-q", "-m", "seed")
    root = tmp_path / "newproject"
    _write(root, "apm.yml", "name: p\nversion: 1.0.0\ntargets: [codex]\n")
    _write(
        root,
        ".apm/instructions/html.instructions.md",
        f"---\ndescription: html\napplyTo: '**/*.html'\n---\n\n{_HTML_RULE}\n",
    )
    _write(root, "src/app.py")
    _write(root, "src/pages/index.html", "<html></html>\n")

    _compile(root)

    assert _HTML_RULE in (root / "src" / "pages" / "AGENTS.md").read_text(encoding="utf-8")


def test_an_ignored_subtree_under_an_untracked_folder_is_skipped(tmp_path) -> None:
    """git collapses an uncommitted newsrc/ to ``? newsrc/``; its ignored public/ still
    never places, so the output equals the committed state's (#7478 review)."""
    root = tmp_path
    _git(root, "init", "-q")
    _write(root, "apm.yml", "name: p\nversion: 1.0.0\ntargets: [codex]\n")
    _write(
        root,
        ".apm/instructions/html.instructions.md",
        f"---\ndescription: html\napplyTo: '**/*.html'\n---\n\n{_HTML_RULE}\n",
    )
    _write(root, ".gitignore", "public/\n")
    _write(root, "newsrc/app.py")
    _write(root, "newsrc/public/index.html", "<html></html>\n")
    _git(root, "add", ".gitignore", "apm.yml", ".apm")
    _git(root, "commit", "-q", "-m", "team")

    _compile(root)
    assert (root / "AGENTS.md").exists(), "the HTML rule placed under the ignored subtree"
    untracked = (root / "AGENTS.md").read_bytes()
    _git(root, "add", "newsrc/app.py")
    _git(root, "commit", "-q", "-m", "newsrc")
    _compile(root)

    assert not (root / "newsrc" / "public" / "AGENTS.md").exists()
    assert not (root / "newsrc" / "AGENTS.md").exists()
    assert (root / "AGENTS.md").read_bytes() == untracked


@pytest.mark.parametrize(
    ("folder", "listings"),
    [("newsrc", 2), (".codex", 1)],
    ids=["untracked-source-folder", "apm-output-folder"],
)
def test_an_untracked_folder_costs_a_second_listing_only_when_it_holds_sources(
    tmp_path, monkeypatch, folder: str, listings: int
) -> None:
    """A committed checkout with one untracked folder: a source folder (newsrc/, with a
    file an applyTo matches) adds exactly one ``ls-files -o -i``; APM's own hidden
    output folder (.codex/) adds none (#7478 review, the perf row stays at one)."""
    root = tmp_path
    _git(root, "init", "-q")
    _write(root, "apm.yml", "name: p\nversion: 1.0.0\ntargets: [codex]\n")
    _write(
        root,
        ".apm/instructions/html.instructions.md",
        f"---\ndescription: html\napplyTo: '**/*.html'\n---\n\n{_HTML_RULE}\n",
    )
    _write(root, ".gitignore", "public/\n")
    _git(root, "add", ".gitignore", "apm.yml", ".apm")
    _git(root, "commit", "-q", "-m", "team")
    _write(root, f"{folder}/page.html", "<html></html>\n")
    _write(root, f"{folder}/public/index.html", "<html></html>\n")
    spawns: list[list[str]] = []
    real_run = subprocess.run

    def counted(argv, *args, **kwargs):
        spawns.append([str(part) for part in argv])
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counted)
    with invocation_scope():
        share_checkout_listing()
        _compile(root)

    assert len([argv for argv in spawns if "ls-files" in argv]) == listings, spawns
    assert not (root / folder / "public" / "AGENTS.md").exists()


def test_an_ignored_primitive_in_an_untracked_apm_folder_never_compiles(
    tmp_path, monkeypatch
) -> None:
    """A fresh project before its first commit: .apm/ is untracked and git ignores one
    instruction in it. That folder holds sources, so it is asked (exactly 2 listings),
    and the ignored instruction is not compiled; the other one is."""
    root = tmp_path
    _git(root, "init", "-q")
    _write(root, "apm.yml", "name: p\nversion: 1.0.0\ntargets: [codex]\n")
    _write(root, ".gitignore", ".apm/instructions/private.instructions.md\n")
    _git(root, "add", ".gitignore", "apm.yml")
    _git(root, "commit", "-q", "-m", "team")
    for name, body in (("team", "Team rule."), ("private", "Private rule.")):
        _write(
            root,
            f".apm/instructions/{name}.instructions.md",
            f"---\ndescription: {name}\napplyTo: '**'\n---\n\n{body}\n",
        )
    spawns: list[list[str]] = []
    real_run = subprocess.run

    def counted(argv, *args, **kwargs):
        spawns.append([str(part) for part in argv])
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counted)
    with invocation_scope():
        share_checkout_listing()
        _compile(root)

    agents = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert "Team rule." in agents
    assert "Private rule." not in agents
    assert len([argv for argv in spawns if "ls-files" in argv]) == 2, spawns


_NFC, _NFD = (unicodedata.normalize(form, "caf\u00e9") for form in ("NFC", "NFD"))


def _aliased(root: Path, name: str, twin: str) -> bool:
    (root / name).write_text("", encoding="ascii")
    try:
        return (root / twin).exists()
    finally:
        (root / name).unlink()


@pytest.mark.parametrize(("kept", "twin"), [(_NFC, _NFD), ("lib", "Lib")], ids=["unicode", "case"])
def test_an_ignored_twin_folder_never_hides_its_unignored_twin(tmp_path, kept, twin) -> None:
    """Where the file system keeps NFC and NFD cafe/ (or lib/ and Lib/) apart, only the
    twin's gen/ is ignored, so the unignored gen/b.go counts and the Go rule places at
    the root, as without the twin. Real case twins +A.md and +a.MD sort first, so a
    probe that trusted existence would turn case folding on (5d5ebc1e merged the twin
    names, dropped b.go and placed the rule in src/ only)."""
    root = tmp_path
    if _aliased(root, kept, twin):
        pytest.skip(f"{twin!a} and {kept!a} are one entry on this file system")
    _git(root, "init", "-q")
    _write(root, "apm.yml", "name: p\nversion: 1.0.0\ntargets: [codex]\n")
    _write(
        root,
        ".apm/instructions/go.instructions.md",
        "---\ndescription: go\napplyTo: '**/*.go'\n---\n\nGo rule.\n",
    )
    _write(root, "src/a.go", "package a\n")
    _write(root, "+A.md")
    _write(root, "+a.MD")
    _write(root, ".gitignore", f"{twin}/gen/\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "team")
    _write(root, f"{kept}/gen/b.go", "package b\n")
    _write(root, f"{twin}/gen/gen.go", "package g\n")
    _write(root, f"{twin}/notes.txt")

    _compile(root)
    assert (root / "AGENTS.md").exists(), "the Go rule did not place at the root"
    with_twin = (root / "AGENTS.md").read_bytes()
    shutil.rmtree(root / twin)
    _compile(root)

    assert b"Go rule." in with_twin
    assert (root / "AGENTS.md").read_bytes() == with_twin
    assert not (root / "src" / "AGENTS.md").exists()
