"""A local package copy never carries version-control metadata.

PROMISE: P-INV-I5 -- each command writes only its declared write set (source:
.agents/skills/apm-lifecycle-tests/SKILL.md, cross-cutting invariants). A local
package's ``.git`` (a directory, a worktree or submodule gitlink file, at any
depth, in any spelling Windows or macOS would treat as ``.git``) is the
user's repository state, not package content: it must reach neither
``apm_modules/_local`` nor any target skill folder, where it would be
committed with the project.

CELL: OP=install SRC=local(git checkout | worktree | nested submodule)
PRIM=skill SCOPE=project TGT=claude,copilot LOCK=absent|pre-fix. Every git
remote of the source carries a credential-shaped marker; after install no
file outside the source holds it.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.utils.apm_launcher import apm_command

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I2", "P-INV-I5"),
]

MARKER = "VCS-MARKER-7f3a"
REMOTE = f"https://user:{MARKER}@github.com/acme/skills.git"
TARGETS = ("claude", "copilot")


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", "-c", "user.name=APM Test", "-c", "user.email=apm@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: {name} skill\n---\n\n{name} body\n"


def _repository(path: Path, files: dict[str, str]) -> Path:
    for relative, body in files.items():
        (path / relative).parent.mkdir(parents=True, exist_ok=True)
        (path / relative).write_text(body, encoding="ascii")
    _git("init", "-q", "-b", "main", str(path), cwd=path.parent)
    _git("add", "-A", cwd=path)
    _git("commit", "-qm", "init", cwd=path)
    _git("remote", "add", "origin", REMOTE, cwd=path)
    return path


@dataclass
class _World:
    root: Path
    project: Path
    env: dict[str, str]

    def run(self, argv: str):
        return driver.run(self, argv)


def _world(tmp_path: Path) -> _World:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("", encoding="ascii")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GIT_", "APM_", "GITHUB_", "GH_", "GITLAB_", "ADO_"))
    }
    env.update(
        {
            "HOME": str(home),
            "APM_HOME": str(home / ".apm"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(home / ".gitconfig"),
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    project = tmp_path / "project"
    project.mkdir()
    manifest = {"name": "consumer", "version": "1.0.0", "targets": list(TARGETS)}
    (project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return _World(tmp_path, project, env)


def _checkout(root: Path) -> Path:
    return _repository(root / "pkg", {"SKILL.md": _skill("pkg")})


def _worktree(root: Path) -> Path:
    main = _repository(root / "pkg-main", {"SKILL.md": _skill("pkg")})
    _git("worktree", "add", "-q", str(root / "pkg"), "-b", "wt", cwd=main)
    return root / "pkg"


def _nested(root: Path) -> Path:
    pkg = _repository(root / "pkg", {"SKILL.md": _skill("pkg"), "docs/guide.md": "guide\n"})
    # A repository nested inside the skill folder (a submodule checkout or a
    # vendored clone), plus spellings that are .git on Windows and macOS.
    _repository(pkg / "docs" / "vendor", {"notes.md": "vendored\n"})
    (pkg / "docs" / ".GIT").mkdir()
    (pkg / "docs" / ".GIT" / "config").write_text(
        f'[remote "origin"]\n\turl = {REMOTE}\n', encoding="ascii"
    )
    (pkg / "docs" / ".git.").write_text(f"gitdir: {MARKER}\n", encoding="ascii")
    return pkg


def _linked(root: Path) -> Path:
    pkg = _repository(root / "pkg", {"SKILL.md": _skill("pkg"), "docs/guide.md": "guide\n"})
    # In-package links whose targets are repository state: the name check alone
    # would dereference them into ordinary files and directories (#6016).
    (pkg / "repo-info").symlink_to(".git", target_is_directory=True)
    (pkg / "config-copy").symlink_to(Path(".git") / "config")
    (pkg / "docs" / "upstream").symlink_to(Path("..") / ".git", target_is_directory=True)
    return pkg


def _vcs_entries(root: Path) -> list[str]:
    """Every path under *root* with a component Windows or macOS reads as ``.git``."""
    found = []
    for path in root.rglob("*"):
        for part in path.relative_to(root).parts:
            name = part.lower()
            if name.rstrip(". ") == ".git" or name == "git~1":
                found.append(path.relative_to(root).as_posix())
                break
    return sorted(found)


def _marker_files(root: Path) -> list[str]:
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink() and MARKER.encode() in path.read_bytes()
    )


@pytest.mark.parametrize(
    "layout", [_checkout, _worktree, _nested, _linked], ids=lambda f: f.__name__
)
def test_local_install_copies_no_version_control_metadata(tmp_path: Path, layout) -> None:
    world = _world(tmp_path)
    source = layout(tmp_path)

    result = world.run(f"apm install {source.as_posix()}")
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert any((world.project / ".claude" / "skills").rglob("SKILL.md")), output

    assert _vcs_entries(world.project) == []
    assert _marker_files(world.project) == []
    assert _marker_files(tmp_path / "home") == []
    assert MARKER not in output
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "/.git" not in lock.lower()
    assert "repo-info" not in lock and "config-copy" not in lock and "upstream" not in lock

    # I2: a converged install changes nothing.
    before = sorted(p.relative_to(world.project).as_posix() for p in world.project.rglob("*"))
    again = world.run("apm install")
    assert again.returncode == 0, again.stdout + again.stderr
    after = sorted(p.relative_to(world.project).as_posix() for p in world.project.rglob("*"))
    assert after == before


_PRE_FIX_SHIM = (
    "import apm_cli.security.gate as gate\ngate.is_vcs_metadata_name = lambda name: False\n"
)


def _install_as_before_the_fix(world: _World, source: Path | None, *flags: str) -> None:
    """Install with the version-control exclusion reverted, as APM 0.40.1 behaved.

    Every copy and plan reads the exclusion from one predicate, so reverting it
    through a ``sitecustomize`` shim reproduces the earlier deployment, with its
    real lock rows and deployment receipts. Only this setup step uses the shim.
    """
    shim = world.root / "pre-fix-shim"
    shim.mkdir(exist_ok=True)
    (shim / "sitecustomize.py").write_text(_PRE_FIX_SHIM, encoding="ascii")
    env = {**world.env, "PYTHONPATH": os.pathsep.join(filter(None, [str(shim), *sys.path]))}
    result = subprocess.run(
        [
            *apm_command(instrumented=True),
            "install",
            *flags,
            *([source.as_posix()] if source is not None else []),
        ],
        cwd=world.project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_next_install_removes_previously_deployed_metadata(tmp_path: Path) -> None:
    """F2: an install after the fix removes the .git an earlier install deployed."""
    world = _world(tmp_path)
    source = _checkout(tmp_path)
    _install_as_before_the_fix(world, source)
    assert ".claude/skills/pkg/.git" in _vcs_entries(world.project)
    assert "apm_modules/_local/pkg/.git" in _vcs_entries(world.project)

    result = world.run("apm install")
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _vcs_entries(world.project) == [], output
    assert _marker_files(world.project) == []
    assert "/.git" not in (world.project / "apm.lock.yaml").read_text(encoding="utf-8").lower()
    assert (world.project / ".claude" / "skills" / "pkg" / "SKILL.md").read_text(
        encoding="ascii"
    ) == _skill("pkg")
    # One info line names the removal; each target's .git folder is listed once.
    lines = result.stdout.splitlines()
    headers = [line for line in lines if line.startswith("[i] Cleaned ")]
    assert headers == ["[i] Cleaned 2 stale deployed paths for _local/pkg:"], output
    listed = {line.strip()[2:] for line in lines if line.startswith("  - ")}
    assert listed == {".agents/skills/pkg/.git/", ".claude/skills/pkg/.git/"}, output
    assert MARKER not in output


# --frozen and audit --ci name --no-frozen: with CI set, plain `apm install` is frozen again (#6016).
FROZEN_REMEDY = (
    "Run 'apm install --no-frozen' to remove the deployed .git metadata and update "
    "apm.lock.yaml, then commit apm.lock.yaml."
)


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


# A path inside a .git folder (I9: output names the folder, never its files).
INSIDE_VCS = re.compile(r"\.git/[A-Za-z0-9_]")


def test_upgraded_project_frozen_and_audit_agree_until_install(tmp_path: Path) -> None:
    """AUD S1/S2, QL I3: after an upgrade, --frozen and audit --ci both refuse, then converge."""
    world = _world(tmp_path)
    _install_as_before_the_fix(world, _checkout(tmp_path))
    folders = [".agents/skills/pkg/.git/", ".claude/skills/pkg/.git/"]
    before = _tree(world.project)

    frozen = world.run("apm install --frozen")
    audit = world.run("apm audit --ci")
    frozen_out, audit_out = frozen.stdout + frozen.stderr, audit.stdout + audit.stderr
    assert (frozen.returncode, audit.returncode) == (1, 1), (frozen_out, audit_out)
    assert _tree(world.project) == before, "a refused --frozen or audit wrote files"
    for output in (frozen_out, audit_out):
        assert FROZEN_REMEDY in output, output
        assert MARKER not in output
        assert INSIDE_VCS.search(output) is None, output
    assert [line.strip() for line in frozen_out.splitlines() if ".git/" in line] == [
        f"- {folder}" for folder in folders
    ], frozen_out
    for folder in folders:
        assert folder in audit_out, audit_out

    # The printed remedy converges: install removes the metadata, then both pass.
    fixed = world.run("apm install")
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    assert _vcs_entries(world.project) == []
    for argv in ("apm install --frozen", "apm audit --ci"):
        result = world.run(argv)
        assert result.returncode == 0, (argv, result.stdout + result.stderr)
    settled = _tree(world.project)
    again = world.run("apm install")
    assert again.returncode == 0, again.stdout + again.stderr
    assert _tree(world.project) == settled


def test_user_scope_upgrade_refuses_frozen_and_converges(tmp_path: Path) -> None:
    """AUD S4: the same verdict for -g (user-scope roots under HOME)."""
    world = _world(tmp_path)
    home = tmp_path / "home"
    source = _checkout(tmp_path)
    _install_as_before_the_fix(world, source, "-g")
    assert _vcs_entries(home) != []
    before = _tree(home)

    frozen = world.run("apm install -g --frozen")
    output = frozen.stdout + frozen.stderr
    assert frozen.returncode == 1, output
    assert "Run 'apm install" in output and MARKER not in output, output
    assert _tree(home) == before, "a refused --frozen wrote files"
    listed = [line.strip() for line in output.splitlines() if ".git/" in line]
    assert listed and all(line.startswith("- ") and line.endswith(".git/") for line in listed)
    assert INSIDE_VCS.search(output) is None, output

    fixed = world.run("apm install -g")
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    assert _vcs_entries(home) == []
    refrozen = world.run("apm install -g --frozen")
    assert refrozen.returncode == 0, refrozen.stdout + refrozen.stderr


def test_root_project_content_frozen_and_audit_agree_until_install(tmp_path: Path) -> None:
    """The project's own .apm skill with a nested repository: same verdict, same remedy."""
    world = _world(tmp_path)
    skill = world.project / ".apm" / "skills" / "own"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(_skill("own"), encoding="ascii")
    _repository(skill / "vendor", {"notes.md": "vendored\n"})
    _install_as_before_the_fix(world, None)
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert any("/.git/" in path for path in lock.get("local_deployed_files", [])), lock
    before = _tree(world.project)

    frozen = world.run("apm install --frozen")
    audit = world.run("apm audit --ci")
    frozen_out, audit_out = frozen.stdout + frozen.stderr, audit.stdout + audit.stderr
    assert (frozen.returncode, audit.returncode) == (1, 1), (frozen_out, audit_out)
    assert _tree(world.project) == before, "a refused --frozen or audit wrote files"
    for output in (frozen_out, audit_out):
        assert FROZEN_REMEDY in output, output
        assert MARKER not in output
        assert INSIDE_VCS.search(output) is None, output
    assert ".claude/skills/own/vendor/.git/" in frozen_out, frozen_out

    fixed = world.run("apm install")
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    deployed_vcs = [p for p in _vcs_entries(world.project) if not p.startswith(".apm/")]
    assert deployed_vcs == []
    for argv in ("apm install --frozen", "apm audit --ci"):
        result = world.run(argv)
        assert result.returncode == 0, (argv, result.stdout + result.stderr)


def test_native_plugin_copy_and_scan_leave_out_every_git_spelling(tmp_path: Path) -> None:
    """A native plugin's deployed root and its pre-deploy scan read one .git predicate.

    ``.GIT`` and the 8.3 name ``git~1`` are ``.git`` on Windows or macOS; the
    scan already skipped them, so a copy that kept them would deploy unscanned
    repository state (#6016).
    """
    world = _world(tmp_path)
    plugin = tmp_path / "plugin"
    files = {
        ".claude-plugin/plugin.json": '{"name": "plug", "version": "1.0.0", "description": "d"}',
        "skills/check/SKILL.md": _skill("check"),
        ".GIT/config": f'[remote "origin"]\n\turl = {REMOTE}\n',
        "git~1/config": f'[remote "origin"]\n\turl = {REMOTE}\n',
        "skills/check/.Git/config": f'[remote "origin"]\n\turl = {REMOTE}\n',
    }
    for relative, body in files.items():
        (plugin / relative).parent.mkdir(parents=True, exist_ok=True)
        (plugin / relative).write_text(body, encoding="ascii")

    result = world.run(f"apm install {plugin.as_posix()}")
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = [r for r in lock["dependencies"] if r.get("native_plugin")]
    deployed = world.project / row["native_plugin"]["root"]
    assert sorted(
        p.relative_to(deployed).as_posix() for p in deployed.rglob("*") if p.is_file()
    ) == [".claude-plugin/plugin.json", "skills/check/SKILL.md"], output
    assert _vcs_entries(world.project) == []
    assert _marker_files(world.project) == []
    assert MARKER not in output
    assert "git~1" not in yaml.safe_dump(lock).lower()


_PRINTED_REMEDY = re.compile(r"Run '(apm install[^']*)'")


@pytest.mark.parametrize("scope", ["project", "global", "root"])
def test_the_printed_frozen_remedy_runs_under_ci(tmp_path: Path, scope: str) -> None:
    """With CI set, plain install is frozen again: the refusal's remedy must not loop.

    The printed command names --no-frozen and keeps --global or --root, and
    executing it verbatim (CI still set) converges the same installation.
    """
    world = _world(tmp_path)
    source = _checkout(tmp_path)
    deploy = tmp_path / "deploy"
    flags = {"project": (), "global": ("-g",), "root": ("--root", deploy.as_posix())}[scope]
    base = {"project": world.project, "global": tmp_path / "home", "root": deploy}[scope]
    _install_as_before_the_fix(world, source, *flags)
    assert _vcs_entries(base) != []
    ci = _World(world.root, world.project, {**world.env, "CI": "1"})

    refused = ci.run(["apm", "install", *flags])
    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert "installing as --frozen" in output, output
    (printed,) = _PRINTED_REMEDY.findall(output)
    assert "--no-frozen" in printed, output
    if scope != "root":
        # audit --ci prints the same remedy; it audits user scope from APM_HOME and has no --root.
        auditor = (
            ci if scope == "project" else _World(world.root, tmp_path / "home" / ".apm", ci.env)
        )
        audit = auditor.run("apm audit --ci")
        audit_out = audit.stdout + audit.stderr
        assert audit.returncode == 1, audit_out
        assert _PRINTED_REMEDY.findall(audit_out) == [printed], audit_out

    fixed = ci.run(printed)
    assert fixed.returncode == 0, (printed, fixed.stdout + fixed.stderr)
    assert _vcs_entries(base) == [], printed
    # The pre-fix run's per-machine deploy cache (never deployed or committed) is out of scope.
    assert [path for path in _marker_files(base) if "deploy_v1/" not in path] == []
    again = ci.run(["apm", "install", *flags])
    assert again.returncode == 0, again.stdout + again.stderr
