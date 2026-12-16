"""Compile keeps compiled output inside the project when a deploy directory is a link.

``apm compile`` writes ``.github/copilot-instructions.md`` for the Copilot
target. When ``.github`` is a symlink to a directory outside the project,
compile refuses, exits non-zero and leaves the link target byte-identical,
matching the install-time refusal for linked deploy directories.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from tests.integration._containment_kit import (
    build_containment_kit,
    output,
    snapshot,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows"),
    pytest.mark.e2e,
    pytest.mark.promise(
        "P-OWN-compiled-output-writes",
        "P-LAW-filesystem.regular_files_only",
        "P-LAW-transaction.failed_command_preserves_state",
    ),
]

_GLOBAL_RULE = "---\ndescription: Global rule\n---\nGlobal body.\n"
_DOCS_RULE = '---\napplyTo: "docs/**"\ndescription: Docs rule\n---\nDocs body.\n'


def _write_compile_project(project: Path) -> None:
    (project / "apm.yml").write_text(
        "name: consumer\nversion: 0.0.1\ntargets: [copilot]\n", encoding="utf-8"
    )
    rule = project / ".apm/instructions/global.instructions.md"
    rule.parent.mkdir(parents=True)
    rule.write_text(_GLOBAL_RULE, encoding="utf-8")


@pytest.mark.parametrize("link_kind", ["absolute", "relative", "dangling"])
def test_compile_refuses_linked_github_directory(
    tmp_path: Path, apm_binary_path: Path, link_kind: str
) -> None:
    kit = build_containment_kit(tmp_path, apm_binary_path)
    _write_compile_project(kit.project)
    (kit.outside / "existing.md").write_text("outside content\n", encoding="utf-8")
    link = kit.project / ".github"
    link_target = {
        "absolute": str(kit.outside),
        "relative": "../outside",
        "dangling": str(kit.outside / "missing"),
    }[link_kind]
    os.symlink(link_target, link, target_is_directory=True)
    before = snapshot(kit.outside)

    result = kit.run("compile")

    assert result.returncode != 0, output(result)
    assert "Refusing deployment through a symlinked path component" in output(result)
    assert ".github/copilot-instructions.md" in output(result)
    assert snapshot(kit.outside) == before
    assert not (kit.outside / "missing").exists()
    assert link.is_symlink()


@pytest.mark.parametrize("link_scope", ["outside", "inside"])
def test_compile_refuses_distributed_output_through_linked_directory(
    tmp_path: Path, apm_binary_path: Path, link_scope: str
) -> None:
    kit = build_containment_kit(tmp_path, apm_binary_path)
    (kit.project / "apm.yml").write_text(
        "name: consumer\nversion: 0.0.1\ntargets: [copilot]\n", encoding="utf-8"
    )
    rule = kit.project / ".apm/instructions/docs.instructions.md"
    rule.parent.mkdir(parents=True)
    rule.write_text(_DOCS_RULE, encoding="utf-8")
    linked_dir = kit.outside if link_scope == "outside" else kit.project / "real-docs"
    linked_dir.mkdir(exist_ok=True)
    (linked_dir / "guide.md").write_text("# Guide\n", encoding="utf-8")
    os.symlink(linked_dir, kit.project / "docs", target_is_directory=True)
    before = snapshot(linked_dir)

    result = kit.run("compile")

    assert result.returncode != 0, output(result)
    assert snapshot(linked_dir) == before
    assert not (linked_dir / "AGENTS.md").exists()
    if link_scope == "inside":
        assert (
            f"Refusing deployment through a symlinked path component: docs -> {linked_dir}. "
            in output(result)
        )


def test_compile_writes_into_regular_github_directory(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    kit = build_containment_kit(tmp_path, apm_binary_path)
    _write_compile_project(kit.project)

    result = kit.run("compile")

    assert result.returncode == 0, output(result)
    written = kit.project / ".github/copilot-instructions.md"
    assert "Global body." in written.read_text(encoding="utf-8")
    assert snapshot(kit.outside) == {}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
@pytest.mark.parametrize(
    ("output_rel", "args"),
    [
        ("AGENTS.md", ("compile",)),
        (".github/copilot-instructions.md", ("compile",)),
        (".github/copilot-instructions.md", ("compile", "--target", "codex")),
        ("AGENTS.md", ("compile", "--single-agents")),
    ],
    ids=["distributed", "copilot-root", "copilot-root-cleanup", "single-agents"],
)
@pytest.mark.parametrize("via_link", [False, True], ids=["fifo", "link-to-fifo"])
def test_compile_refuses_a_fifo_at_an_output_path_without_blocking(
    tmp_path: Path, apm_binary_path: Path, output_rel: str, args: tuple[str, ...], via_link: bool
) -> None:
    """A FIFO at an output path, or a link to one, is refused by name; compile never
    reads or replaces it (#5187)."""
    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

    kit = build_containment_kit(tmp_path, apm_binary_path)
    _write_compile_project(kit.project)
    output_path = kit.project / output_rel
    output_path.parent.mkdir(exist_ok=True)
    fifo = kit.project / "pipe" if via_link else output_path
    os.mkfifo(fifo)
    if via_link:
        output_path.symlink_to(fifo)
    env = kit.isolated.subprocess_env(overrides={"NO_COLOR": "1"})

    result = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=30).run(
        args, cwd=kit.project, env=env, scenario_id="compile-fifo-output"
    )

    assert fifo.is_fifo()
    assert output_path.is_symlink() is via_link
    if via_link and args != ("compile", "--single-agents") and output_rel == "AGENTS.md":
        # A linked root AGENTS.md is a hand-authored file: retained, never read.
        assert result.returncode == 0, output(result)
        assert "retained 1 hand-authored context file" in output(result), output(result)
        return
    if via_link and "--target" in args:
        # Stale cleanup never reads or removes a link: it is retained.
        assert result.returncode == 0, output(result)
        assert "symbolic links are not removed" in output(result), output(result)
        return
    assert result.returncode != 0, output(result)
    assert f"{output_rel} is not a regular file" in output(result), output(result)


def _special_aware_snapshot(root: Path) -> dict[str, object]:
    """Every entry below *root*: bytes for a regular file, its kind otherwise."""
    entries: dict[str, object] = {}
    for directory, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(directory) / name
            mode = path.lstat().st_mode
            key = path.relative_to(root).as_posix()
            if stat.S_ISREG(mode):
                entries[key] = path.read_bytes()
            elif not stat.S_ISDIR(mode):
                entries[key] = stat.S_IFMT(mode)
    return entries


def _user_root_context_files(home: Path) -> dict[Path, list[str]]:
    """Each user-scope root context file ``apm compile -g`` reads, from KNOWN_TARGETS."""
    from apm_cli.compilation.user_root_context import _ROOT_FILENAME
    from apm_cli.integration.targets import KNOWN_TARGETS

    files: dict[Path, list[str]] = {}
    for name, profile in KNOWN_TARGETS.items():
        if profile.user_root_resolver is not None:
            continue
        scoped = profile.for_scope(user_scope=True)
        if scoped is None or scoped.compile_family not in _ROOT_FILENAME:
            continue
        path = home / scoped.root_dir / _ROOT_FILENAME[scoped.compile_family]
        files.setdefault(path, []).append(name)
    return files


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
@pytest.mark.parametrize(
    "mode",
    ["compile", "dry-run", "mixed", "regular-control"],
    ids=["compile", "dry-run", "mixed", "control"],
)
def test_global_compile_refuses_a_fifo_user_root_context_without_blocking(
    tmp_path: Path, apm_binary_path: Path, mode: str
) -> None:
    """``apm compile -g`` refuses a FIFO at every target's user root context file by
    name: exit 1, no hang, nothing read, written or removed (#5627, R106-6).

    The mixed cell puts a FIFO at windsurf's root only, every other root
    missing: no healthy root is created before the refusal. The control keeps
    regular files and still compiles every root.
    """
    import yaml

    from apm_cli.integration.targets import USER_ROOT_ENV_VARS
    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
    from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

    isolated = IsolatedApmEnvironment.create(tmp_path / "global", base_env=dict(os.environ))
    env = isolated.subprocess_env(overrides={"NO_COLOR": "1"})
    for variable in USER_ROOT_ENV_VARS.values():
        env.pop(variable, None)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=30)
    package = isolated.work_root / "global-rules"
    package.mkdir()
    _write_compile_project(package)
    (package / "apm.yml").write_text("name: global-rules\nversion: 1.0.0\n", encoding="utf-8")
    installed = runner.run(
        ("install", "-g", str(package), "--target", "claude"),
        cwd=isolated.work_root,
        env=env,
        scenario_id="compile-global-fifo-setup",
    )
    assert installed.returncode == 0, output(installed)
    # No declared targets: compile -g reads every target's user root.
    manifest = Path(env["APM_HOME"]) / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.pop("targets", None)
    data.pop("target", None)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    roots = _user_root_context_files(isolated.home)
    assert any("windsurf" in names for names in roots.values()), roots
    if mode == "regular-control":
        compiled = runner.run(
            ("compile", "-g"), cwd=isolated.work_root, env=env, scenario_id="compile-global"
        )
        assert compiled.returncode == 0, output(compiled)
        windsurf = next(path for path, names in roots.items() if "windsurf" in names)
        assert "Global body." in windsurf.read_text(encoding="utf-8")
        return
    if mode == "mixed":
        roots = {path: names for path, names in roots.items() if "windsurf" in names}
    for path in roots:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        os.mkfifo(path)
    before = _special_aware_snapshot(isolated.root)

    result = runner.run(
        ("compile", "-g", *(("--dry-run",) if mode == "dry-run" else ())),
        cwd=isolated.work_root,
        env=env,
        scenario_id="compile-global-fifo",
    )

    text = output(result)
    assert result.returncode == 1, text
    assert text.isascii(), text
    for path, names in roots.items():
        shown = f"~/{path.relative_to(isolated.home).as_posix()}"
        assert f"Refusing to compile: {shown} is not a regular file" in text, (names, text)
        assert path.is_fifo(), names
    assert _special_aware_snapshot(isolated.root) == before


def _project_root_context_cells() -> list[tuple[str, str]]:
    """(target, root file): one target per compile family that writes a project root file.

    Derived from KNOWN_TARGETS and the compiler's own family-to-root map, so a
    new family or root file is covered without editing this list (#5627).
    """
    from apm_cli.compilation.user_root_context import _ROOT_FILENAME
    from apm_cli.integration.targets import KNOWN_TARGETS

    cells: dict[str, tuple[str, str]] = {}
    for name in sorted(KNOWN_TARGETS):
        family = KNOWN_TARGETS[name].compile_family
        if family in _ROOT_FILENAME and family not in cells:
            cells[family] = (name, _ROOT_FILENAME[family])
    return [cells[family] for family in sorted(cells)]


_PROJECT_ROOT_CELLS = _project_root_context_cells()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
@pytest.mark.parametrize(
    ("target", "root_file"),
    _PROJECT_ROOT_CELLS,
    ids=[f"{target}-{root}" for target, root in _PROJECT_ROOT_CELLS],
)
def test_project_compile_refuses_a_fifo_root_context_without_blocking(
    tmp_path: Path, apm_binary_path: Path, target: str, root_file: str
) -> None:
    """Project scope: a FIFO at any compiled root-context file is refused by name (#5627)."""
    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

    kit = build_containment_kit(tmp_path, apm_binary_path)
    _write_compile_project(kit.project)
    fifo = kit.project / root_file
    os.mkfifo(fifo)
    before = _special_aware_snapshot(kit.project)
    env = kit.isolated.subprocess_env(overrides={"NO_COLOR": "1"})

    result = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=30).run(
        ("compile", "--target", target), cwd=kit.project, env=env, scenario_id="compile-fifo-root"
    )

    assert result.returncode == 1, output(result)
    assert f"{fifo.name} is not a regular file" in output(result), output(result)
    assert fifo.is_fifo()
    assert _special_aware_snapshot(kit.project) == before


def _agents_target_without_copilot_root() -> str:
    """An AGENTS.md target whose batch only cleans a stale copilot-instructions.md (owner)."""
    from apm_cli.core.target_detection import (
        should_compile_agents_md,
        should_compile_copilot_instructions_md,
    )
    from apm_cli.integration.targets import KNOWN_TARGETS

    cleaning = [
        name
        for name in sorted(KNOWN_TARGETS)
        if should_compile_agents_md(name) and not should_compile_copilot_instructions_md(name)
    ]
    return "codex" if "codex" in cleaning else cleaning[0]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
@pytest.mark.parametrize(
    ("target", "args"),
    [
        ("copilot", ("--single-agents",)),
        ("copilot", ()),
        (_agents_target_without_copilot_root(), ("--single-agents",)),
    ],
    ids=["single-agents", "distributed", "cleaning-target-single-agents"],
)
def test_compile_refuses_a_fifo_copilot_root_before_writing_agents_md(
    tmp_path: Path, apm_binary_path: Path, target: str, args: tuple[str, ...]
) -> None:
    """Only .github/copilot-instructions.md is a FIFO: compile refuses it before any
    write, so AGENTS.md is never created and the tree is unchanged (#5627, class 1). A
    target that only cleans a stale copy refuses it up front too (#5622 review)."""
    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

    kit = build_containment_kit(tmp_path, apm_binary_path)
    _write_compile_project(kit.project)
    fifo = kit.project / ".github" / "copilot-instructions.md"
    fifo.parent.mkdir(exist_ok=True)
    os.mkfifo(fifo)
    before = _special_aware_snapshot(kit.project)
    env = kit.isolated.subprocess_env(overrides={"NO_COLOR": "1"})

    result = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=30).run(
        ("compile", "--target", target, *args),
        cwd=kit.project,
        env=env,
        scenario_id="compile-fifo-copilot-root",
    )

    assert result.returncode == 1, output(result)
    assert ".github/copilot-instructions.md is not a regular file" in output(result), output(result)
    assert fifo.is_fifo()
    assert not (kit.project / "AGENTS.md").exists(), output(result)
    assert _special_aware_snapshot(kit.project) == before
