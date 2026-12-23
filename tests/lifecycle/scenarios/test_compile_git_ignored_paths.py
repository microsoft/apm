"""``apm compile`` places instructions only by files every checkout has (#7446).

PROMISE: P-OWN-compile-nested-git-boundary -- compile placement and coverage skip
paths git ignores and does not track (a generated ``public/``), through the one
compile inventory that ``apm compile`` and ``apm audit --ci``'s ``agents-md-current``
both read, so a checkout with the folder writes the same bytes as one without it and
``audit --ci`` passes in CI; a file git tracks still counts inside an ignored-looking
folder; a project that is not a git repository is unchanged (source: #7446 scope
record v2, issuecomment 7910206097).
PROMISE: P-INV-I2 -- on a stale AGENTS.md the printed ``apm compile`` remedy, run
verbatim, converges and a second compile changes no bytes.

CELL: OP=compile|audit GATE=ci SCOPE=project TGT=codex|claude|copilot
POLICY=allow (served) | admin-file (non-git) IGNORED=public|none TRACKED=force-added
GIT=repo|none.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import unicodedata
from pathlib import Path

import pytest
import yaml

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.scenarios._kit import Scenario
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.services import policy_documents

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-OWN-compile-nested-git-boundary", "P-INV-I2"),
]

_PACKAGE = "p-skill"
_HTML_RULE = "Use semantic HTML."
_CONTEXT_FILES = ("AGENTS.md", "CLAUDE.md")


def _git(world, *args: str) -> None:
    subprocess.run(
        ("git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(world.project), *args),
        env=world.env,
        check=True,
        capture_output=True,
    )


def _admin_policy(world) -> None:
    """Policy on without a git remote: the admin policy file governs the project."""
    path = world.root / "admin" / "admin-policy.yml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(policy_documents()["allow"]), encoding="utf-8")
    world.env["APM_TEST_ADMIN_POLICY_FILE"] = str(path)


def _project(world, target: str = "codex", *, git: bool = True, ignore: str = "public/\n"):
    """A project with a root rule, a Python rule and an HTML rule; public/ holds HTML."""
    assert target in KNOWN_TARGETS, target
    if git:
        use_policy(world, "allow")
    else:
        _admin_policy(world)
    scenario = Scenario(
        world, [_PACKAGE], kinds={_PACKAGE: ("skill",)}, targets=(target,), policy="allow"
    )
    project = world.project
    rules = project / ".apm" / "instructions"
    rules.mkdir(parents=True)
    for name, applies, body in (
        ("general", "**", "Be concise."),
        ("python", "**/*.py", "Use type hints."),
        ("html", "**/*.html", _HTML_RULE),
    ):
        (rules / f"{name}.instructions.md").write_text(
            f"---\ndescription: {name}\napplyTo: '{applies}'\n---\n\n{body}\n", encoding="ascii"
        )
    (project / "src").mkdir()
    (project / "src" / "app.py").write_text("x = 1\n", encoding="ascii")
    (project / "main.py").write_text("y = 2\n", encoding="ascii")
    (project / ".gitignore").write_text(ignore, encoding="ascii")
    for folder in ("public", "public/a", "public/b"):
        (project / folder).mkdir(parents=True, exist_ok=True)
        (project / folder / "index.html").write_text("<html></html>\n", encoding="ascii")
    scenario.run(f"install {_PACKAGE}")
    return scenario


def _context_files(root: Path) -> dict[str, bytes]:
    """Every compiled context file in the project, by relative path."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for name in _CONTEXT_FILES
        for path in sorted(root.rglob(name))
        if ".git" not in path.relative_to(root).parts
    }


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:10]


def _row(output: str, name: str) -> dict | None:
    return next((c for c in json.loads(output)["checks"] if c["name"] == name), None)


def test_an_ignored_generated_folder_never_changes_the_compiled_bytes(lifecycle_world):
    """#7446 repro: compile with public/ present equals compile without it, and
    ``audit --ci`` passes after ``rm -rf public/`` (main: exit 1, AGENTS.md out of date)."""
    scenario = _project(lifecycle_world)
    project = lifecycle_world.project
    scenario.run("compile")
    with_public = _context_files(project)
    scenario.run("audit --ci", read_only=True, exit=0)

    shutil.rmtree(project / "public")  # what a CI checkout holds
    audited = scenario.run("audit --ci -f json", read_only=True, exit=0)  # main: exit 1
    recompiled = scenario.run("compile")

    assert _row(audited.result.stdout, "agents-md-current")["passed"] is True, audited.output
    assert "AGENTS.md" in with_public, with_public
    assert not [path for path in with_public if path.startswith("public/")], with_public
    assert recompiled.changed == frozenset(), recompiled.changed
    assert _context_files(project) == with_public
    scenario.finish()


def test_the_printed_compile_remedy_converges_with_the_ignored_folder_present(lifecycle_world):
    """A stale AGENTS.md: the printed remedy, run verbatim, passes the audit; a second
    compile changes no bytes, and nothing is written inside the ignored folder."""
    scenario = _project(lifecycle_world)
    project = lifecycle_world.project
    scenario.run("compile")
    rule = project / ".apm" / "instructions" / "general.instructions.md"
    rule.write_text(rule.read_text(encoding="ascii") + "Be precise.\n", encoding="ascii")

    audited = scenario.run("audit --ci -f json", read_only=True, exit=1)
    remedy = _row(audited.result.stdout, "agents-md-current")["remediation"]["command"]
    assert remedy == "apm compile", audited.result.stdout

    scenario.run(remedy.removeprefix("apm "))  # the printed hint, verbatim
    scenario.run("audit --ci", read_only=True, exit=0)
    again = scenario.run("compile")

    assert again.changed == frozenset(), again.changed
    assert not [p for p in _context_files(project) if p.startswith("public/")]
    scenario.finish()


def test_a_tracked_file_inside_an_ignored_folder_still_places(lifecycle_world):
    """Control (tracked wins): a force-added public/index.html counts, as on main."""
    scenario = _project(lifecycle_world)
    _git(lifecycle_world, "add", "-f", "public/index.html")
    scenario.run("compile")

    public = lifecycle_world.project / "public"

    assert _HTML_RULE in (public / "AGENTS.md").read_text(encoding="ascii")
    assert not (public / "a" / "AGENTS.md").exists()
    assert not (public / "b" / "AGENTS.md").exists()
    scenario.run("audit --ci", read_only=True, exit=0)
    scenario.finish()


def test_a_project_that_is_not_a_git_repository_is_unchanged(lifecycle_world):
    """Control (non-git): every file counts, so public/ places the HTML rule, as on main."""
    scenario = _project(lifecycle_world, git=False)
    assert not (lifecycle_world.project / ".git").exists()
    scenario.run("compile")

    placed = _context_files(lifecycle_world.project)

    assert _HTML_RULE in placed["public/AGENTS.md"].decode("ascii"), placed
    scenario.run("audit --ci", read_only=True, exit=0)
    scenario.finish()


def test_an_apply_to_folder_git_ignores_never_receives_the_placement(lifecycle_world):
    """``applyTo: 'public/**/*.html'`` names the ignored folder itself: compile writes the
    same bytes with and without public/, and ``audit --ci`` agrees (#7478 review)."""
    scenario = _project(lifecycle_world)
    project = lifecycle_world.project
    rule = project / ".apm" / "instructions" / "site.instructions.md"
    rule.write_text(
        "---\ndescription: site\napplyTo: 'public/**/*.html'\n---\n\nShip static pages.\n",
        encoding="ascii",
    )
    scenario.run("compile")
    with_public = _context_files(project)

    shutil.rmtree(project / "public")
    audited = scenario.run("audit --ci", read_only=True, exit=0)
    recompiled = scenario.run("compile")

    assert audited.result.returncode == 0, audited.output
    assert not (project / "public").exists()
    assert recompiled.changed == frozenset(), recompiled.changed
    assert _context_files(project) == with_public
    assert not [path for path in with_public if path.startswith("public/")], with_public
    scenario.finish()


def test_a_claude_directory_rule_for_an_ignored_folder_is_never_pinned_there(lifecycle_world):
    """Claude pins each directory rule compile renders to ``<dir>/AGENTS.md``; for the
    ignored public/, ``applyTo: 'public/**'`` is placed as for a checkout without it (a
    warning, no file), so no AGENTS.md or CLAUDE.md lands in public/ and the compiled
    bytes match a checkout without public/ (bbb8ca67 wrote both into public/)."""
    scenario = _project(lifecycle_world, "claude")
    project = lifecycle_world.project
    rule = project / ".apm" / "instructions" / "site.instructions.md"
    rule.write_text(
        "---\ndescription: site\napplyTo: 'public/**'\n---\n\nShip static pages.\n",
        encoding="ascii",
    )
    compiled = scenario.run("compile")
    with_public = _context_files(project)

    shutil.rmtree(project / "public")  # what a CI checkout holds
    recompiled = scenario.run("compile")

    assert not [path for path in with_public if path.startswith("public/")], with_public
    assert "applyTo 'public/**' names no directory" in compiled.output, compiled.output
    assert recompiled.changed == frozenset(), recompiled.changed
    assert _context_files(project) == with_public
    scenario.finish()


def _case_insensitive(path: Path) -> bool:
    probe = path / "CaseProbe"
    probe.write_text("", encoding="ascii")
    try:
        return (path / "caseprobe").exists()
    finally:
        probe.unlink()


def test_a_case_only_rename_of_a_tracked_rule_still_compiles(lifecycle_world):
    """On a case-insensitive checkout git still lists a renamed rule under its old case;
    the rule is compiled as on main, never dropped as ignored (0f148bfa dropped it)."""
    if not _case_insensitive(lifecycle_world.project):
        pytest.skip("a case-only rename keeps both names on a case-sensitive file system")
    scenario = _project(lifecycle_world)
    project = lifecycle_world.project
    rules = project / ".apm" / "instructions"
    (rules / "Guide.instructions.md").write_text(
        "---\ndescription: guide\napplyTo: 'src/**'\n---\n\nFollow the guide.\n",
        encoding="ascii",
    )
    _git(lifecycle_world, "add", "-A")
    _git(lifecycle_world, "commit", "-q", "-m", "guide")
    (rules / "Guide.instructions.md").rename(rules / "tmp.md")
    (rules / "tmp.md").rename(rules / "guide.instructions.md")
    scenario.source_moved()

    scenario.run("compile")

    compiled = _context_files(project)
    assert "Follow the guide." in (project / "src" / "AGENTS.md").read_text(encoding="utf-8")
    assert any(b"Follow the guide." in data for data in compiled.values()), sorted(compiled)
    scenario.finish()


def _tracked_rule(lifecycle_world, name: str, apply_to: str, source: str):
    """The project plus a committed rule *name* for *apply_to* and a source at *source*."""
    scenario = _project(lifecycle_world)
    project = lifecycle_world.project
    (project / ".apm" / "instructions" / name).write_text(
        f"---\ndescription: class\napplyTo: '{apply_to}'\n---\n\nClass rule.\n",
        encoding="utf-8",
    )
    (project / source).parent.mkdir(parents=True, exist_ok=True)
    (project / source).write_text("x = 1\n", encoding="ascii")
    _git(lifecycle_world, "add", "-A")
    _git(lifecycle_world, "commit", "-q", "-m", "class")
    scenario.source_moved()
    return scenario, project


def _placed(project: Path) -> list[str]:
    return sorted(path for path, data in _context_files(project).items() if b"Class rule." in data)


def test_a_rule_whose_name_is_nfd_on_disk_still_compiles(lifecycle_world):
    """A tracked rule named in NFD (as macOS may store it) while git lists it in NFC: it
    compiles as on main (0f148bfa dropped it as ignored)."""
    nfd = unicodedata.normalize("NFD", "caf\u00e9.instructions.md")
    scenario, project = _tracked_rule(lifecycle_world, nfd, "src/**", "src/app.py")

    scenario.run("compile")

    assert _placed(project) == ["src/AGENTS.md"], _context_files(project).keys()
    assert "Class rule." in (project / "src" / "AGENTS.md").read_text(encoding="utf-8")
    scenario.finish()


def test_a_rule_for_a_non_ascii_folder_places_there(lifecycle_world):
    """Git lists a non-ASCII path unescaped (-z): its folder still places (control)."""
    scenario, project = _tracked_rule(
        lifecycle_world, "demo.instructions.md", "d\u00e9mo/**", "d\u00e9mo/app.py"
    )

    scenario.run("compile")

    assert _placed(project) == ["d\u00e9mo/AGENTS.md"], _context_files(project).keys()
    assert "Class rule." in (project / "d\u00e9mo" / "AGENTS.md").read_text(encoding="utf-8")
    scenario.finish()


def test_a_folder_renamed_only_in_case_still_places_its_rule(lifecycle_world):
    """Git tracks Lib/ while the disk holds lib/ (a case-only folder rename): the folder
    is never read as ignored, so the rule places in lib/ (0f148bfa: root only)."""
    if not _case_insensitive(lifecycle_world.project):
        pytest.skip("a case-only rename keeps both names on a case-sensitive file system")
    scenario, project = _tracked_rule(
        lifecycle_world, "lib.instructions.md", "lib/**", "Lib/app.py"
    )
    (project / "Lib").rename(project / "tmpdir")
    (project / "tmpdir").rename(project / "lib")

    scenario.run("compile")

    assert _placed(project) == ["lib/AGENTS.md"], _context_files(project).keys()
    assert "Class rule." in (project / "lib" / "AGENTS.md").read_text(encoding="utf-8")
    scenario.finish()


def test_a_folder_renamed_in_case_beside_an_untracked_sibling_still_places(lifecycle_world):
    """Git tracks Lib/page.html while the disk holds lib/ with an untracked notes.txt:
    git never names lib/page.html as ignored, so the HTML rule places in lib/
    (9843781a took the two spellings for twins and dropped the tracked file)."""
    if not _case_insensitive(lifecycle_world.project):
        pytest.skip("a case-only rename keeps both names on a case-sensitive file system")
    scenario, project = _tracked_rule(
        lifecycle_world, "page.instructions.md", "**/*.html", "Lib/page.html"
    )
    (project / "Lib").rename(project / "tmpdir")
    (project / "tmpdir").rename(project / "lib")
    (project / "lib" / "notes.txt").write_text("kept\n", encoding="ascii")
    scenario.source_moved()

    scenario.run("compile")

    assert _placed(project) == ["lib/AGENTS.md"], _context_files(project).keys()
    assert "Class rule." in (project / "lib" / "AGENTS.md").read_text(encoding="utf-8")
    scenario.finish()


def test_a_case_renamed_rule_compiles_when_another_tracked_file_is_deleted(lifecycle_world):
    """A tracked +Gone.md (first in git's order) deleted from disk and a tracked rule
    renamed only in case: the rule is not named as ignored, so it compiles (9843781a's
    case probe asked the deleted file first, turned folding off and dropped the rule)."""
    if not _case_insensitive(lifecycle_world.project):
        pytest.skip("a case-only rename keeps both names on a case-sensitive file system")
    scenario, project = _tracked_rule(
        lifecycle_world, "Guide.instructions.md", "src/**", "src/app.py"
    )
    (project / "+Gone.md").write_text("gone\n", encoding="ascii")
    _git(lifecycle_world, "add", "-A")
    _git(lifecycle_world, "commit", "-q", "-m", "gone")
    (project / "+Gone.md").unlink()
    rules = project / ".apm" / "instructions"
    (rules / "Guide.instructions.md").rename(rules / "tmp.md")
    (rules / "tmp.md").rename(rules / "guide.instructions.md")
    scenario.source_moved()

    scenario.run("compile")

    assert "Class rule." in (project / "src" / "AGENTS.md").read_text(encoding="utf-8")
    assert _placed(project) == ["src/AGENTS.md"], _context_files(project).keys()
    scenario.finish()


def test_a_project_opened_through_a_linked_folder_places_as_before(lifecycle_world):
    """The project reached through a symlinked parent folder: git and compile see one
    checkout, so the tracked rule places as on main (control)."""
    from tests.lifecycle.driver import driver_command, driver_env
    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

    _, project = _tracked_rule(lifecycle_world, "linked.instructions.md", "src/**", "src/app.py")
    link = project.parent.parent / "linked-parent"
    link.symlink_to(project.parent, target_is_directory=True)

    result = ApmLifecycleRunner(driver_command()).run(
        ("compile",), cwd=link / project.name, env=driver_env(lifecycle_world.env)
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert _placed(project) == ["src/AGENTS.md"], _context_files(project).keys()


def test_a_tracked_file_wins_over_an_ignored_twin_differing_in_case(lifecycle_world):
    """The accepted limit (option C): a case-sensitive checkout with a tracked
    lib/page.html and an untracked Lib/ holding an ignored Lib/page.html. A tracked file
    could be Lib/page.html under another case, so the twin counts as in 1.0.0 and the
    output is exactly what v1.0.0 writes for that tree: AGENTS.md alone, the class rule
    at the root (probed with the v1.0.0 binary). Without Lib/, the tracked page.html
    places the rule in lib/AGENTS.md (public/ is ignored)."""
    if _case_insensitive(lifecycle_world.project):
        pytest.skip("Lib/ and lib/ are one folder on a case-insensitive file system")
    scenario, project = _tracked_rule(
        lifecycle_world, "lib.instructions.md", "**/*.html", "lib/app.py"
    )
    (project / "lib" / "page.html").write_text("<html></html>\n", encoding="ascii")
    (project / ".gitignore").write_text("public/\nLib/page.html\n", encoding="ascii")
    _git(lifecycle_world, "add", "-A")
    _git(lifecycle_world, "commit", "-q", "-m", "page")
    (project / "Lib").mkdir()
    (project / "Lib" / "page.html").write_text("<html></html>\n", encoding="ascii")
    (project / "Lib" / "notes.txt").write_text("kept\n", encoding="ascii")
    scenario.source_moved()

    scenario.run("compile")
    with_twin = _context_files(project)
    assert sorted(with_twin) == ["AGENTS.md"], sorted(with_twin)
    assert _sha(with_twin["AGENTS.md"]) == "eb4e21c46c"  # v1.0.0's bytes for this tree
    assert "Class rule." in (project / "AGENTS.md").read_text(encoding="utf-8")

    shutil.rmtree(project / "Lib")
    scenario.source_moved()
    scenario.run("compile")

    assert sorted(_context_files(project)) == ["AGENTS.md", "lib/AGENTS.md"]
    assert "Class rule." in (project / "lib" / "AGENTS.md").read_text(encoding="utf-8")
    scenario.finish()


def test_an_ignored_case_twin_folder_never_hides_unignored_sources(lifecycle_world):
    """Case-sensitive checkout, lib/ and Lib/ both untracked, Lib/gen/ ignored: the
    unignored lib/gen/b.go counts beside the tracked src/a.go, so the Go rule places
    at their common root as on v1.0.0, with or without Lib/ (62246488 folded Lib/gen/
    onto lib/gen/, dropped b.go and placed the rule in src/ only)."""
    if _case_insensitive(lifecycle_world.project):
        pytest.skip("Lib/ and lib/ are one folder on a case-insensitive file system")
    scenario, project = _tracked_rule(lifecycle_world, "go.instructions.md", "**/*.go", "src/a.go")
    (project / ".gitignore").write_text("public/\nLib/gen/\n", encoding="ascii")
    (project / "lib" / "gen").mkdir(parents=True)
    (project / "lib" / "gen" / "b.go").write_text("package b\n", encoding="ascii")
    (project / "Lib" / "gen").mkdir(parents=True)
    (project / "Lib" / "gen" / "gen.go").write_text("package g\n", encoding="ascii")
    (project / "Lib" / "notes.txt").write_text("kept\n", encoding="ascii")
    scenario.source_moved()
    scenario.run("compile")
    with_twin = _context_files(project)

    shutil.rmtree(project / "Lib")
    scenario.source_moved()
    scenario.run("compile")

    assert "Class rule." in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert (
        not (project / "src" / "AGENTS.md").exists()
        or b"Class rule." not in (project / "src" / "AGENTS.md").read_bytes()
    )
    assert _context_files(project) == with_twin
    scenario.finish()


def test_a_rule_for_an_ignored_case_twin_folder_keeps_the_1_0_0_output(lifecycle_world):
    """The accepted limit (option C), with its control. Case-sensitive checkout, a rule
    for 'Lib/**' and an ignored, untracked Lib/. Without a tracked lib/, git's ignored
    Lib/ is left out: no context file under Lib/ (v1.0.0 writes Lib/AGENTS.md there).
    Once lib/app.py is tracked, a tracked file could be Lib/ under another case, so Lib/
    counts as in 1.0.0: Lib/AGENTS.md carries v1.0.0's exact bytes (probed with the
    v1.0.0 binary); the only other difference from v1.0.0 is the #7446 fix itself, no
    AGENTS.md in the ignored public/."""
    if _case_insensitive(lifecycle_world.project):
        pytest.skip("Lib/ and lib/ are one folder on a case-insensitive file system")
    scenario, project = _tracked_rule(
        lifecycle_world, "twin.instructions.md", "Lib/**", "src/app.py"
    )
    (project / ".gitignore").write_text("public/\nLib/\n", encoding="ascii")
    (project / "Lib").mkdir()
    (project / "Lib" / "gen.py").write_text("g = 4\n", encoding="ascii")
    scenario.source_moved()

    scenario.run("compile")

    assert sorted(_context_files(project)) == ["AGENTS.md"], sorted(_context_files(project))
    assert not (project / "Lib" / "AGENTS.md").exists()

    (project / "lib").mkdir()
    (project / "lib" / "app.py").write_text("x = 1\n", encoding="ascii")
    _git(lifecycle_world, "add", "-A")
    _git(lifecycle_world, "commit", "-q", "-m", "lib")
    scenario.source_moved()
    scenario.run("compile")

    compiled = _context_files(project)
    assert sorted(compiled) == ["AGENTS.md", "Lib/AGENTS.md"], sorted(compiled)
    assert _sha(compiled["Lib/AGENTS.md"]) == "e7ec0fa3d0"  # v1.0.0's bytes for this tree
    assert "Class rule." in (project / "Lib" / "AGENTS.md").read_text(encoding="utf-8")
    assert not (project / "public" / "AGENTS.md").exists()
    assert (project / "lib" / "app.py").read_bytes() == b"x = 1\n"
    assert (project / "Lib" / "gen.py").read_bytes() == b"g = 4\n"
    scenario.finish()


def _normalisation_insensitive(path: Path) -> bool:
    probe = path / unicodedata.normalize("NFC", "probe\u00e9")
    probe.write_text("", encoding="ascii")
    try:
        return (path / unicodedata.normalize("NFD", "probe\u00e9")).exists()
    finally:
        probe.unlink()


def test_real_case_twin_names_never_turn_case_folding_on(lifecycle_world):
    """Case-sensitive checkout whose first case-probe names are real twins (+A.py and
    +a.PY): the fold stays off, so the unignored lib/gen/b.go counts beside an ignored
    Lib/gen/ and the Go rule places at the root as without Lib/ (5d5ebc1e took the
    twins for one file, folded Lib/gen/ onto lib/gen/ and dropped b.go)."""
    if _case_insensitive(lifecycle_world.project):
        pytest.skip("+A.py and +a.PY are one file on a case-insensitive file system")
    scenario, project = _tracked_rule(lifecycle_world, "go.instructions.md", "**/*.go", "src/a.go")
    (project / "+A.py").write_text("a = 1\n", encoding="ascii")
    (project / "+a.PY").write_text("a = 2\n", encoding="ascii")
    (project / ".gitignore").write_text("public/\nLib/gen/\n", encoding="ascii")
    _git(lifecycle_world, "add", "-A")
    _git(lifecycle_world, "commit", "-q", "-m", "twins")
    (project / "lib" / "gen").mkdir(parents=True)
    (project / "lib" / "gen" / "b.go").write_text("package b\n", encoding="ascii")
    (project / "Lib" / "gen").mkdir(parents=True)
    (project / "Lib" / "gen" / "gen.go").write_text("package g\n", encoding="ascii")
    (project / "Lib" / "notes.txt").write_text("kept\n", encoding="ascii")
    scenario.source_moved()
    scenario.run("compile")
    with_twin = _context_files(project)

    shutil.rmtree(project / "Lib")
    scenario.source_moved()
    scenario.run("compile")

    assert "Class rule." in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert _context_files(project) == with_twin
    scenario.finish()


def test_unicode_twin_folders_stay_apart(lifecycle_world):
    """Normalisation-sensitive checkout (Linux) with an NFC and an NFD cafe/ folder,
    only the NFD one's generated/ ignored: the NFC generated/b.go counts, so the Go rule
    places at the root as without the NFD folder (5d5ebc1e merged both names under NFC
    and dropped b.go)."""
    if _normalisation_insensitive(lifecycle_world.project):
        pytest.skip("NFC and NFD names are one entry on this file system")
    nfc, nfd = (unicodedata.normalize(form, "caf\u00e9") for form in ("NFC", "NFD"))
    scenario, project = _tracked_rule(lifecycle_world, "go.instructions.md", "**/*.go", "src/a.go")
    (project / ".gitignore").write_text(f"public/\n{nfd}/generated/\n", encoding="utf-8")
    _git(lifecycle_world, "add", "-A")
    _git(lifecycle_world, "commit", "-q", "-m", "ignore")
    (project / nfc / "generated").mkdir(parents=True)
    (project / nfc / "generated" / "b.go").write_text("package b\n", encoding="ascii")
    (project / nfd / "generated").mkdir(parents=True)
    (project / nfd / "generated" / "gen.go").write_text("package g\n", encoding="ascii")
    (project / nfd / "notes.txt").write_text("kept\n", encoding="ascii")
    scenario.source_moved()
    scenario.run("compile")
    with_twin = _context_files(project)

    shutil.rmtree(project / nfd)
    scenario.source_moved()
    scenario.run("compile")

    assert "Class rule." in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert _context_files(project) == with_twin
    scenario.finish()


@pytest.mark.parametrize("target", ["copilot", "claude", "codex"])
def test_an_ignore_file_with_no_matches_changes_nothing(lifecycle_world, target):
    """Control: when git ignores none of the project's files, removing .gitignore
    leaves every compiled byte as it was."""
    scenario = _project(lifecycle_world, target, ignore="*.log\n")
    project = lifecycle_world.project
    scenario.run("compile")
    compiled = _context_files(project)

    (project / ".gitignore").unlink()
    again = scenario.run("compile")

    assert again.result.returncode == 0, again.output
    assert again.changed == frozenset(), again.changed
    assert _context_files(project) == compiled
    scenario.finish()
