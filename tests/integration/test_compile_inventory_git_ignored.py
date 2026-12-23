"""The git-ignored, untracked paths compile placement skips (#7446).

Runs real git against a throwaway checkout and compiles it in process: an ignored,
untracked folder never gets an AGENTS.md, a tracked file inside an ignored folder
still places one, a project outside git keeps every file, and the compile reads
the checkout through one git listing.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import unicodedata
from pathlib import Path, PurePosixPath

import pytest

from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig
from apm_cli.compilation.git_ignored import git_ignored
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


def test_a_shared_compile_asks_each_listing_once(tmp_path, monkeypatch) -> None:
    """Two compiles and a tracked-path question in one invocation: one ignored listing
    (``-i``) for placement and one tracked listing, each asked once."""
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
    assert len([argv for argv in listings if "-i" in argv]) == 1, listings
    assert len(listings) == 2, listings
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
    "folder", ["newsrc", ".codex"], ids=["untracked-source-folder", "apm-output-folder"]
)
def test_a_compile_with_an_untracked_folder_asks_each_listing_once(
    tmp_path, monkeypatch, folder: str
) -> None:
    """A committed checkout with one untracked folder, a source folder (newsrc/) or
    APM's own output (.codex/): one batched ignored listing names its ignored public/,
    and the tracked listing is read once because git names something ignored (no
    tracked file may be that path under another spelling): two listings in all."""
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

    assert len([argv for argv in spawns if "ls-files" in argv]) == 2, spawns
    assert not (root / folder / "public" / "AGENTS.md").exists()


def test_an_ignored_primitive_still_compiles_as_on_v1(tmp_path, monkeypatch) -> None:
    """A fresh project before its first commit: .apm/ is untracked and git ignores one
    instruction in it. Sources are discovered as on v1.0.0 (only placement reads git's
    ignored listing), so both instructions compile; git names the ignored one, so the
    tracked listing is read too: two listings."""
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
    assert "Private rule." in agents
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


def _identity(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.lstat()
    except OSError:
        return None
    return (stat.st_dev, stat.st_ino) if stat.st_ino else None


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _git_says_ignored(root: Path, path: str) -> bool:
    """The oracle: git calls *path* ignored and untracked both in ``check-ignore`` and in
    the user's own view (``git status --ignored``), and no index entry, under any
    spelling, is that very entry on disk. Where git contradicts itself (core.ignorecase
    set against the disk's case rules) the path counts, as on v1.0.0."""
    done = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-q", "--", path], capture_output=True
    )
    if done.returncode != 0:
        return False
    status = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "-z", "--ignored", "-uall"],
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    shown = [_nfc(entry[3:]) for entry in status.split("\0") if entry.startswith("!! ")]
    named = _nfc(path)  # git status lists macOS names precomposed
    if not any(named == item or (item.endswith("/") and named.startswith(item)) for item in shown):
        return False
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "-c", "--", f":(icase){path}"],
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    here = _identity(root / path)
    return not any(
        here is not None and here == _identity(root / spelled)
        for spelled in listed.split("\0")
        if spelled
    )


def _tracked_under_another_case(root: Path, path: str) -> bool:
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "-c", "--", f":(icase){path}"],
        capture_output=True,
        check=True,
    ).stdout
    return bool(listed)


def _renamed_world(
    root: Path, state: str, rename: str, sibling: str, candidate: str, ignorecase: str
) -> str:
    """A committed checkout whose path X (*state*) was renamed in case only, as a file
    or with its folder; returns X's spelling on disk. ``+Gone.md`` sorts before every
    other path, so 9843781a's case probe asked it first; *candidate* deletes it."""
    old, new = ("Page.md", "page.md") if rename == "file" else ("Doc/page.md", "doc/page.md")
    _git(root, "init", "-q")
    _git(root, "config", "core.ignorecase", ignorecase)
    _write(root, "+Gone.md")
    _write(root, "src/a.py")
    _write(
        root,
        ".gitignore",
        {"file": "page.md\n", "folder": "doc/\n"}[rename] if state == "ignored" else "*.log\n",
    )
    _write(root, old)
    _git(root, "add", ".gitignore", "+Gone.md", "src/a.py", *([old] if state == "tracked" else []))
    _git(root, "commit", "-q", "-m", "seed")
    first = old.split("/")[0]
    (root / first).rename(root / "renaming")
    (root / "renaming").rename(root / new.split("/")[0])
    if sibling == "sibling":
        _write(root, str(PurePosixPath(new).with_name("notes.txt")))
    if candidate == "deleted":
        (root / "+Gone.md").unlink()
    return new


@pytest.mark.parametrize("ignorecase", ["true", "false"])
@pytest.mark.parametrize("candidate", ["live", "deleted"])
@pytest.mark.parametrize("sibling", ["sibling", "alone"])
@pytest.mark.parametrize("rename", ["file", "folder"])
@pytest.mark.parametrize("state", ["tracked", "untracked", "ignored"])
def test_a_path_is_left_out_only_when_git_names_it_ignored(
    tmp_path, state: str, rename: str, sibling: str, candidate: str, ignorecase: str
) -> None:
    """The class table (#7478 review): after a case-only rename, on whatever file
    system this runs, compile leaves X out exactly when git says it is ignored and
    untracked (9843781a dropped tracked X: T-A with a sibling, T-B with a deleted
    probe candidate)."""
    path = _renamed_world(tmp_path, state, rename, sibling, candidate, ignorecase)
    assert (tmp_path / path).exists(), path

    expected = _git_says_ignored(tmp_path, path)
    actual = git_ignored(tmp_path).covers_file(PurePosixPath(path).parts)

    assert actual == expected, f"expected={expected} actual={actual}"
    assert expected == (state == "ignored")


_NFC_NAME, _NFD_NAME = (unicodedata.normalize(form, "caf\u00e9") for form in ("NFC", "NFD"))


# A tracked file renamed only in case, then named by an ignore rule for its new
# spelling: (rename (old, new), .gitignore, tracked paths, path on disk).
_RENAMED_THEN_NAMED = {
    "tracked-file-renamed-in-case-a-file-rule-names": (
        ("docs/Gen.md", "docs/gen.md"),
        "gen.md\n",
        ("docs/Gen.md",),
        "docs/gen.md",
    ),
    "tracked-folder-renamed-in-case-a-glob-names": (
        ("Lib", "lib"),
        "lib/*\n",
        ("Lib/p.md",),
        "lib/p.md",
    ),
    "tracked-files-in-a-folder-renamed-in-case-a-file-rule-names": (
        ("Lib", "lib"),
        "p.md\n",
        ("Lib/p.md", "Lib/k.txt"),
        "lib/p.md",
    ),
}


def _extra_world(root: Path, row: str, ignorecase: str) -> str:
    _git(root, "init", "-q")
    _git(root, "config", "core.ignorecase", ignorecase)
    _write(root, "src/a.py")
    if row == "tracked-file-an-ignore-rule-matches":
        _write(root, ".gitignore", "*.log\n")
        _write(root, "build.log")
        _git(root, "add", "-f", "build.log")
        path = "build.log"
    elif row in {"tracked-file-in-an-ignored-folder", "untracked-file-beside-it"}:
        _write(root, ".gitignore", "public/\n")
        _write(root, "public/keep.html")
        _write(root, "public/gen.html")
        _git(root, "add", "-f", "public/keep.html")
        path = "public/keep.html" if row.startswith("tracked") else "public/gen.html"
    elif row == "unignored-nfd-twin-of-an-ignored-nfc-folder":
        _write(root, ".gitignore", f"{_NFC_NAME}/gen/\n")
        _write(root, f"{_NFC_NAME}/gen/x.go")
        if (root / _NFD_NAME).exists():
            pytest.skip("NFC and NFD names are one entry on this file system")
        _write(root, f"{_NFD_NAME}/gen/y.go")
        path = f"{_NFD_NAME}/gen/y.go"
    elif row in _RENAMED_THEN_NAMED:
        renamed, ignore, tracked, path = _RENAMED_THEN_NAMED[row]
        _write(root, ".gitignore", ignore)
        for name in tracked:
            _write(root, name)
        _git(root, "add", "-f", *tracked)
        _git(root, "add", ".gitignore", "src/a.py")
        _git(root, "commit", "-q", "-m", "seed")
        old, new = renamed
        (root / old).rename(root / "renaming")
        (root / "renaming").rename(root / new)
        return path
    elif row == "tracked-file-in-a-folder-renamed-in-case-then-ignored":
        _write(root, ".gitignore", "lib/\n")
        _write(root, "Lib/p.md")
        _git(root, "add", "-f", "Lib/p.md")
        _git(root, "add", ".gitignore", "src/a.py")
        _git(root, "commit", "-q", "-m", "seed")
        (root / "Lib").rename(root / "renaming")
        (root / "renaming").rename(root / "lib")
        _write(root, "lib/gen.md")
        return "lib/p.md"
    else:  # "nfd-name-on-disk-of-an-ignored-folder"
        _write(root, ".gitignore", f"{_NFC_NAME}/gen/\n")
        _write(root, f"{_NFD_NAME}/gen/x.go")
        path = f"{_NFD_NAME}/gen/x.go"
    _git(root, "add", ".gitignore", "src/a.py")
    _git(root, "commit", "-q", "-m", "seed")
    return path


@pytest.mark.parametrize(
    "row",
    [
        "tracked-file-an-ignore-rule-matches",
        "tracked-file-in-an-ignored-folder",
        "untracked-file-beside-it",
        "unignored-nfd-twin-of-an-ignored-nfc-folder",
        "nfd-name-on-disk-of-an-ignored-folder",
        "tracked-file-in-a-folder-renamed-in-case-then-ignored",
        *_RENAMED_THEN_NAMED,
    ],
)
@pytest.mark.parametrize("ignorecase", ["true", "false"])
def test_git_names_what_is_ignored_and_tracked_wins(tmp_path, row: str, ignorecase: str) -> None:
    """Rows beside the class table: a tracked file an ignore rule matches, or inside an
    ignored folder, counts; an NFD twin of an ignored NFC folder counts unless both
    names are one entry (macOS), exactly as git says."""
    path = _extra_world(tmp_path, row, ignorecase)
    assert (tmp_path / path).exists(), path

    expected = _git_says_ignored(tmp_path, path)
    actual = git_ignored(tmp_path).covers_file(PurePosixPath(path).parts)

    if row == "nfd-name-on-disk-of-an-ignored-folder":
        expected = False  # only git's exact spelling is left out: counts, as in 1.0.0
    if expected and not actual:  # the accepted limit: a tracked file may be this path
        assert _tracked_under_another_case(tmp_path, path), path
    else:
        assert actual == expected, f"expected={expected} actual={actual}"
    assert not expected or row in {
        "untracked-file-beside-it",
        "nfd-name-on-disk-of-an-ignored-folder",
        "tracked-file-in-a-folder-renamed-in-case-then-ignored",
        *_RENAMED_THEN_NAMED,
    }


# A tracked file reached through another spelling under git's DEFAULT settings:
# (tracked path, rename (old, new), .gitignore, path on disk).
_TRACKED_SPELLED_ELSEWHERE = {
    "accented-folder-renamed-in-case": (
        "Caf\u00e9/p.md",
        ("Caf\u00e9", "caf\u00e9"),
        "caf\u00e9/\n",
        "caf\u00e9/p.md",
    ),
    "nfd-parent-and-a-folder-renamed-in-case": (
        f"{_NFD_NAME}/Lib/p.md",
        (f"{_NFD_NAME}/Lib", f"{_NFD_NAME}/lib"),
        f"{_NFC_NAME}/lib/\n",
        f"{_NFD_NAME}/lib/p.md",
    ),
    "dotless-i-folder": ("DIR/p.md", ("DIR", "d\u0131r"), "d\u0131r/\n", "d\u0131r/p.md"),
}


def _spelled_elsewhere_world(root: Path, row: str) -> str:
    tracked, (old, new), ignore, path = _TRACKED_SPELLED_ELSEWHERE[row]
    _git(root, "init", "-q")
    _write(root, tracked)
    _write(root, ".gitignore", ignore)
    _git(root, "add", "-f", tracked)
    _git(root, "add", ".gitignore")
    _git(root, "commit", "-q", "-m", "seed")
    (root / old).rename(root / "renaming")
    (root / "renaming").rename(root / new)
    return path


@pytest.mark.parametrize("row", list(_TRACKED_SPELLED_ELSEWHERE))
def test_a_tracked_file_reached_through_another_spelling_counts(tmp_path, row: str) -> None:
    """Default git settings: a tracked file whose folder is renamed only in case (also
    under an NFD parent, or to a dotless i) and then named by an ignore rule counts; a
    tracked file any loose spelling of the ignored name could be is a doubt (30f3e904
    left some of them out)."""
    path = _spelled_elsewhere_world(tmp_path, row)

    assert (tmp_path / path).exists(), path
    assert not git_ignored(tmp_path).covers_file(PurePosixPath(path).parts)


def _hard_link_world(root: Path) -> str:
    _git(root, "init", "-q")
    _write(root, f"{_NFD_NAME}.md")
    if (root / f"{_NFC_NAME}.md").exists():
        pytest.skip("NFC and NFD names are one entry on this file system")
    os.link(root / f"{_NFD_NAME}.md", root / f"{_NFC_NAME}.md")
    _write(root, ".gitignore", f"{_NFC_NAME}.md\n")
    _git(root, "add", f"{_NFD_NAME}.md", ".gitignore")
    _git(root, "commit", "-q", "-m", "seed")
    return f"{_NFD_NAME}.md"


def test_a_tracked_file_hard_linked_to_an_ignored_name_counts(tmp_path) -> None:
    """Linux keeps NFC and NFD names apart: a tracked NFD file hard-linked to an ignored
    NFC name is one inode, and the tracked name still counts (30f3e904 retried the
    precomposed name, matched the ignored link by inode and left it out)."""
    path = _hard_link_world(tmp_path)

    assert path == f"{_NFD_NAME}.md"
    assert (tmp_path / f"{_NFC_NAME}.md").exists()
    assert _git_says_ignored(tmp_path, f"{_NFC_NAME}.md")
    assert not git_ignored(tmp_path).covers_file((f"{_NFD_NAME}.md",))
