"""Installed-CLI regressions for global native-rule deduplication.

Claude (#2792/#3119) omits instructions already in native rules. Copilot
(#5553) has no user-scope root-context reader at all, so compile -g never
writes ~/.copilot/AGENTS.md and --clean retires only an unchanged copy.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.compilation.constants import AGENTS_MD_GENERATED_MARKER
from apm_cli.compilation.user_root_context import _generate_content, discover_global_instructions
from apm_cli.primitives.discovery import clear_discovery_cache
from apm_cli.utils.yaml_io import dump_yaml_roundtrip, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise(
        "P-OWN-distributed-agents-output-preparation",
        "P-LAW-routing.authorized_targets_only",
        "P-LAW-ownership.preserve_unowned",
        "P-INV-I2",
        "P-INV-I5",
    ),
]

_STYLE = "GLOBAL-STYLE-SENTINEL"
_WORKFLOW = "GLOBAL-WORKFLOW-SENTINEL"


@dataclass
class _Lifecycle:
    """Keep each real-CLI lifecycle's roots and process inputs together."""

    isolated: IsolatedApmEnvironment
    environment: dict[str, str]
    runner: ApmLifecycleRunner
    claude_root: Path
    package: Path

    @property
    def memory(self) -> Path:
        """Return the selected global Claude memory path."""
        return self.claude_root / "CLAUDE.md"

    @property
    def rules(self) -> Path:
        """Return the selected global Claude rule directory."""
        return self.claude_root / "rules"

    @property
    def codex(self) -> Path:
        """Return the independent Codex global output."""
        return self.isolated.home / ".codex" / "AGENTS.md"

    def run(
        self, *arguments: str, cwd: Path | None = None, expected_returncode: int = 0
    ) -> CommandResult:
        """Execute a command with its expected status and complete failure evidence."""
        result = self.runner.run(
            arguments,
            scenario_id="global-claude-native-rule-dedup",
            cwd=cwd or self.isolated.work_root,
            env=self.environment,
        )
        assert result.returncode == expected_returncode, f"{result.stdout}\n{result.stderr}"
        return result

    def install(self) -> None:
        """Install only a local package into the isolated user scope."""
        self.run(
            "install",
            "-g",
            str(self.package),
            "--target",
            "claude,codex",
            "--no-policy",
            "--parallel-downloads",
            "0",
        )

    def stale_memory(self) -> bytes:
        """Obtain a genuine generated baseline before native rules are visible."""
        hidden = self.claude_root / "hidden-rules"
        self.rules.rename(hidden)
        try:
            self.run("compile", "-g")
            content = self.memory.read_bytes()
            assert AGENTS_MD_GENERATED_MARKER.encode() in content
            assert b"Build ID:" in content
            assert _STYLE.encode() in content
            assert _WORKFLOW.encode() in content
            return content
        finally:
            hidden.rename(self.rules)


def _create_lifecycle(
    tmp_path: Path, apm_binary_path: Path, *, external: bool = False
) -> _Lifecycle:
    """Install real local instructions without network or user-home access."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "lifecycle", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    environment["APM_NO_CACHE"] = "1"
    environment.pop("CLAUDE_CONFIG_DIR", None)
    claude_root = isolated.home / ".claude"
    if external:
        claude_root = isolated.root / "external-claude"
        environment["CLAUDE_CONFIG_DIR"] = str(claude_root)
    factory = LocalPackageFactory(isolated.package_root)
    package = factory.create("global-rules", targets=("claude", "codex"))
    factory.add_instruction(
        package,
        "style",
        f"---\ndescription: Style conventions\n---\n# Style\n{_STYLE}\n",
    )
    factory.add_instruction(
        package,
        "workflow",
        f"---\ndescription: Workflow conventions\n---\n# Workflow\n{_WORKFLOW}\n",
    )
    lifecycle = _Lifecycle(
        isolated,
        environment,
        ApmLifecycleRunner((str(apm_binary_path),)),
        claude_root,
        package.root,
    )
    lifecycle.install()
    assert _STYLE in (lifecycle.rules / "style.md").read_text(encoding="utf-8")
    assert _WORKFLOW in (lifecycle.rules / "workflow.md").read_text(encoding="utf-8")
    return lifecycle


@pytest.mark.parametrize("external", [False, True], ids=["default-home", "external-config"])
def test_matching_native_rules_avoid_duplicate_memory_and_leave_codex_unchanged(
    tmp_path: Path, apm_binary_path: Path, external: bool
) -> None:
    """Native Claude rules replace only Claude fallback, including on replay."""
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path, external=external)
    native_before = {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")}
    roots = {"claude": lifecycle.claude_root, "codex": lifecycle.codex.parent}
    before_dry_run = ArtifactSnapshotSet.capture(roots)

    lifecycle.run("compile", "-g", "--clean", "--dry-run")

    assert ArtifactSnapshotSet.capture(roots) == before_dry_run

    lifecycle.run("compile", "-g")

    assert not lifecycle.memory.exists()
    codex_before = lifecycle.codex.read_bytes()
    assert _STYLE.encode() in codex_before
    assert _WORKFLOW.encode() in codex_before
    lifecycle.install()
    lifecycle.run("compile", "-g")
    assert not lifecycle.memory.exists()
    assert lifecycle.codex.read_bytes() == codex_before
    assert {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")} == native_before
    if external:
        assert not (lifecycle.isolated.home / ".claude" / "CLAUDE.md").exists()


@pytest.mark.parametrize("external", [False, True], ids=["default-home", "external-config"])
def test_stale_generated_memory_requires_explicit_clean_and_dry_run_is_read_only(
    tmp_path: Path, apm_binary_path: Path, external: bool
) -> None:
    """Normal compile explains cleanup; only a real clean deletes intact output."""
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path, external=external)
    stale = lifecycle.stale_memory()
    codex_before = lifecycle.codex.read_bytes()
    native_before = {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")}

    result = lifecycle.run("compile", "-g")

    assert lifecycle.memory.read_bytes() == stale
    message = " ".join((result.stdout + result.stderr).split())
    assert "CLAUDE.md" in "".join(message.split())
    assert "--clean" in message
    assert "compile" in message
    roots = {
        "claude": lifecycle.claude_root,
        "codex": lifecycle.codex.parent,
        "apm": lifecycle.isolated.config_root,
    }
    before_dry_run = ArtifactSnapshotSet.capture(roots)
    lifecycle.run("compile", "-g", "--clean", "--dry-run")
    assert ArtifactSnapshotSet.capture(roots) == before_dry_run
    assert lifecycle.memory.read_bytes() == stale
    assert lifecycle.codex.read_bytes() == codex_before
    assert {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")} == native_before

    cleaned = lifecycle.run("compile", "-g", "--clean")

    assert not lifecycle.memory.exists()
    assert "No user-scope root context files changed." not in " ".join(
        (cleaned.stdout + cleaned.stderr).split()
    )
    assert lifecycle.codex.read_bytes() == codex_before
    assert {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")} == native_before
    lifecycle.run("compile", "-g", "--clean")
    lifecycle.install()
    lifecycle.run("compile", "-g")
    assert not lifecycle.memory.exists()
    assert lifecycle.codex.read_bytes() == codex_before


@pytest.mark.parametrize(
    "mutation", ["missing", "unrelated", "changed-content", "scoped", "duplicate-filename"]
)
def test_only_the_individually_matching_instruction_is_suppressed(
    tmp_path: Path, apm_binary_path: Path, mutation: str
) -> None:
    """Unusable style rules must not suppress style or retain matching workflow."""
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path)
    style = lifecycle.rules / "style.md"
    original = style.read_bytes()
    style.unlink()
    if mutation == "unrelated":
        (lifecycle.rules / "unrelated.md").write_bytes(original)
    elif mutation == "changed-content":
        style.write_bytes(original.replace(_STYLE.encode(), b"CHANGED-NATIVE-STYLE"))
    elif mutation == "scoped":
        style.write_bytes(b"---\npaths:\n  - 'src/**/*.py'\n---\n" + original)
    elif mutation == "duplicate-filename":
        duplicate = lifecycle.rules / "nested" / "style.md"
        duplicate.parent.mkdir()
        duplicate.write_bytes(original)

    lifecycle.run("compile", "-g", "--clean")

    fallback = lifecycle.memory.read_text(encoding="utf-8")
    assert _STYLE in fallback
    assert _WORKFLOW not in fallback
    assert "CHANGED-NATIVE-STYLE" not in fallback
    codex = lifecycle.codex.read_text(encoding="utf-8")
    assert _STYLE in codex
    assert _WORKFLOW in codex


def test_no_matching_native_rules_keeps_all_fallback_instructions(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An unrelated rules directory is not proof of either native instruction."""
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path)
    for path in lifecycle.rules.glob("*.md"):
        path.unlink()
    (lifecycle.rules / "unrelated.md").write_text("# Personal unrelated rule\n", encoding="utf-8")

    lifecycle.run("compile", "-g", "--clean")

    fallback = lifecycle.memory.read_text(encoding="utf-8")
    assert _STYLE in fallback
    assert _WORKFLOW in fallback
    assert "Personal unrelated rule" not in fallback
    lifecycle.run("compile", "-g", "--clean")
    assert lifecycle.memory.read_text(encoding="utf-8") == fallback


def test_canonical_native_content_accepts_platform_newlines(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """CRLF serialization does not turn an equivalent native rule into a fallback."""
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path)
    style = lifecycle.rules / "style.md"
    style.write_bytes(style.read_bytes().replace(b"\n", b"\r\n"))
    native_before = style.read_bytes()

    lifecycle.run("compile", "-g")

    assert not lifecycle.memory.exists()
    assert style.read_bytes() == native_before


@pytest.mark.parametrize(
    ("flags", "hidden", "expected_returncode"),
    [
        ((), "\u202e", 1),
        (("--clean",), "\u202e", 1),
        (("--clean", "--dry-run"), "\u202e", 1),
        ((), "\u200b", 0),
    ],
    ids=["critical", "critical-clean", "critical-preview", "warning-only"],
)
def test_matching_native_rules_cannot_bypass_compiled_output_policy(
    tmp_path: Path,
    apm_binary_path: Path,
    flags: tuple[str, ...],
    hidden: str,
    expected_returncode: int,
) -> None:
    """Native coverage preserves blocking errors and actionable noncritical warnings."""
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path)
    lifecycle.stale_memory()
    manifest_path = lifecycle.isolated.home / ".apm" / "apm.yml"
    manifest = load_yaml(manifest_path)
    assert manifest is not None
    manifest["target"] = "claude"
    manifest.pop("targets", None)
    dump_yaml_roundtrip(manifest, manifest_path)
    sources = list(
        (lifecycle.isolated.home / ".apm" / "apm_modules").rglob("style.instructions.md")
    )
    assert len(sources) == 1
    native = lifecycle.rules / "style.md"
    for path in (sources[0], native):
        path.write_text(
            path.read_text(encoding="utf-8").replace(_STYLE, f"{_STYLE}{hidden}"),
            encoding="utf-8",
        )
    roots = {"claude": lifecycle.claude_root, "codex": lifecycle.codex.parent}
    before = ArtifactSnapshotSet.capture(roots)

    result = lifecycle.run("compile", "-g", *flags, expected_returncode=expected_returncode)

    message = " ".join((result.stdout + result.stderr).split())
    if expected_returncode:
        assert "critical hidden characters" in message
    else:
        assert "hidden characters" in message
        assert "apm audit" in message
    assert ArtifactSnapshotSet.capture(roots) == before


@pytest.mark.parametrize(
    "ownership", ["hand-authored", "edited-generated", "valid-prior-generation"]
)
def test_clean_preserves_personal_memory_bytes(
    tmp_path: Path, apm_binary_path: Path, ownership: str
) -> None:
    """Neither a missing marker nor a retained marker authorizes deleting edits."""
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path)
    content = b"# Personal memory\nKeep my manual instructions.\n"
    if ownership == "edited-generated":
        content = lifecycle.stale_memory() + b"\n# Personal edit\nNever delete this addition.\n"
    elif ownership == "valid-prior-generation":
        content = lifecycle.stale_memory()
        source = lifecycle.package / ".apm" / "instructions" / "style.instructions.md"
        source.write_text(
            source.read_text(encoding="utf-8").replace(_STYLE, "UPDATED-STYLE-SENTINEL"),
            encoding="utf-8",
        )
        lifecycle.install()
        assert "UPDATED-STYLE-SENTINEL" in (lifecycle.rules / "style.md").read_text(
            encoding="utf-8"
        )
    lifecycle.memory.write_bytes(content)
    native_before = {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")}

    result = lifecycle.run("compile", "-g")
    assert lifecycle.memory.read_bytes() == content
    assert "retained redundant" not in result.stdout
    assert "--clean --dry-run" not in result.stdout
    expected = "hand-authored" if ownership == "hand-authored" else "edited or unverifiable"
    assert expected in result.stdout
    roots = {"claude": lifecycle.claude_root, "codex": lifecycle.codex.parent}
    before_preview = ArtifactSnapshotSet.capture(roots)
    lifecycle.run("compile", "-g", "--clean", "--dry-run")
    assert ArtifactSnapshotSet.capture(roots) == before_preview
    lifecycle.run("compile", "-g", "--clean")
    assert lifecycle.memory.read_bytes() == content
    assert {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")} == native_before


def _foreign_owned(lifecycle, *paths: Path) -> None:
    """Fake another owner for *paths* through the -g link-policy test seam (R104b)."""
    lifecycle.environment["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(
        dict.fromkeys(s for p in paths for s in (str(p), str(p.resolve())))
    )


@pytest.mark.parametrize(
    ("escaped", "owner"),
    [(False, "user"), (True, "user"), (True, "foreign")],
    ids=["within-config", "outside-config-user", "outside-config-foreign"],
)
def test_clean_preserves_symlinked_memory_and_its_destination(
    tmp_path: Path, apm_binary_path: Path, escaped: bool, owner: str
) -> None:
    """Even an untouched generated destination cannot authorize unlinking a link.

    R104b (#5578): a link the user owns end to end is the user's own file, kept and
    named (exit 0); one leaving the config root to another owner's file is refused.
    """
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path)
    content = lifecycle.stale_memory()
    destination_root = lifecycle.isolated.work_root if escaped else lifecycle.claude_root
    destination = destination_root / "personal-memory.md"
    lifecycle.memory.rename(destination)
    try:
        lifecycle.memory.symlink_to(destination)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    if owner == "foreign":
        _foreign_owned(lifecycle, lifecycle.memory, destination)

    result = lifecycle.run("compile", "-g", "--clean", expected_returncode=int(owner == "foreign"))

    assert lifecycle.memory.is_symlink()
    assert lifecycle.memory.readlink() == destination
    assert destination.read_bytes() == content
    if owner == "foreign":
        assert "outside" in result.stdout + result.stderr
    assert "Traceback" not in result.stdout + result.stderr


@pytest.mark.parametrize("owner", ["user", "foreign"])
@pytest.mark.parametrize("link_kind", ["rule-inside", "rule-outside", "rules-directory"])
def test_symlinked_native_rules_retain_fallback_and_preserve_destination(
    tmp_path: Path, apm_binary_path: Path, link_kind: str, owner: str
) -> None:
    """A symlinked native rule never loses its destination bytes or its link.

    R104b (#5578): a link the user owns end to end is read as the user's own rule,
    so its bytes may suppress the fallback; equivalent bytes behind a link another
    user owns cannot authorize suppression, so the fallback keeps them.
    """
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path)
    native_before = {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")}
    style = lifecycle.rules / "style.md"
    if link_kind == "rules-directory":
        link = lifecycle.rules
        destination = lifecycle.isolated.work_root / "saved-rules"
        link.rename(destination)
    else:
        link = style
        destination_root = (
            lifecycle.rules if link_kind == "rule-inside" else lifecycle.isolated.work_root
        )
        destination = destination_root / "saved-style.md"
        link.rename(destination)
    try:
        link.symlink_to(destination, target_is_directory=link_kind == "rules-directory")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    if owner == "foreign":
        _foreign_owned(lifecycle, link, destination)
    linked_before = {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")}

    lifecycle.run("compile", "-g", "--clean")

    if link_kind == "rules-directory":
        assert {path.name: path.read_bytes() for path in destination.glob("*.md")} == native_before
    else:
        assert destination.read_bytes() == native_before["style.md"]
    assert link.is_symlink()
    assert link.readlink() == destination
    assert {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")} == linked_before
    if owner == "foreign":
        fallback = lifecycle.memory.read_text(encoding="utf-8")
        assert _STYLE in fallback
        assert (_WORKFLOW in fallback) is (link_kind == "rules-directory")
    else:
        fallback = lifecycle.memory.read_text(encoding="utf-8") if lifecycle.memory.exists() else ""
        assert _STYLE not in fallback, fallback


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX directory permissions require an unprivileged process",
)
def test_cleanup_permission_failure_preserves_output_and_reports_the_problem(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An unlink failure must be a safe diagnostic, not lost content or a traceback."""
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path)
    content = lifecycle.stale_memory()
    original_mode = lifecycle.claude_root.stat().st_mode
    lifecycle.claude_root.chmod(0o555)
    try:
        result = lifecycle.runner.run(
            ("compile", "-g", "--clean"),
            scenario_id="global-claude-clean-permission-denied",
            cwd=lifecycle.isolated.work_root,
            env=lifecycle.environment,
        )
        assert result.returncode == 1, f"{result.stdout}\n{result.stderr}"
        assert lifecycle.memory.read_bytes() == content
        message = result.stdout + result.stderr
        assert "CLAUDE.md" in message
        assert "permission" in message.lower() or "denied" in message.lower()
        assert "Traceback" not in message
    finally:
        lifecycle.claude_root.chmod(original_mode)


def test_project_and_global_native_rules_do_not_cross_scope(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Project compilation remains unchanged and neither scope borrows rule evidence."""
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path)
    project = LocalPackageFactory(lifecycle.isolated.work_root).create(
        "consumer", targets=("claude", "codex")
    )
    lifecycle.run(
        "install",
        str(lifecycle.package),
        "--target",
        "claude,codex",
        "--no-policy",
        "--parallel-downloads",
        "0",
        cwd=project.root,
    )
    project_rules = project.root / ".claude" / "rules"
    # No compiled AGENTS.md carries it yet, so the project keeps the rule (#5343).
    assert (project_rules / "style.md").is_file()
    for path in project_rules.glob("*.md"):
        path.unlink()

    lifecycle.run("compile", "--target", "claude,codex", cwd=project.root)

    assert "@AGENTS.md" in (project.root / "CLAUDE.md").read_text(encoding="utf-8").splitlines()
    project_memory = project.root / "AGENTS.md"
    project_before = project_memory.read_bytes()
    assert _STYLE.encode() in project_before
    assert _WORKFLOW.encode() in project_before
    project_rules.mkdir(parents=True, exist_ok=True)
    for path in lifecycle.rules.glob("*.md"):
        (project_rules / path.name).write_bytes(path.read_bytes())
    for path in lifecycle.rules.glob("*.md"):
        path.unlink()

    lifecycle.run("compile", "-g", "--clean", cwd=project.root)

    global_memory = lifecycle.memory.read_bytes()
    assert _STYLE.encode() in global_memory
    assert _WORKFLOW.encode() in global_memory
    assert project_memory.read_bytes() == project_before
    lifecycle.run(
        "compile",
        "--target",
        "claude,codex",
        "--clean",
        "--force-instructions",
        cwd=project.root,
    )
    assert project_memory.read_bytes() == project_before
    assert lifecycle.memory.read_bytes() == global_memory


# ---------------------------------------------------------------------------
# Copilot (#5553): no supported reader loads ~/.copilot/AGENTS.md
# ---------------------------------------------------------------------------

_COPILOT = "GLOBAL-COPILOT-SENTINEL"
_COMPILE_HINT = re.compile(r"Run 'apm compile -g' to update root context files for ([^.]*)\.")


@dataclass
class _CopilotLifecycle:
    """Issue #5553 world: one global instruction, targets copilot, codex, claude."""

    isolated: IsolatedApmEnvironment
    environment: dict[str, str]
    runner: ApmLifecycleRunner
    project: Path

    @property
    def home(self) -> Path:
        return self.isolated.home

    @property
    def root(self) -> Path:
        return self.home / ".copilot" / "AGENTS.md"

    @property
    def native(self) -> Path:
        return self.home / ".copilot" / "instructions" / "general.instructions.md"

    @property
    def codex(self) -> Path:
        return self.home / ".codex" / "AGENTS.md"

    def roots(self) -> dict[str, Path]:
        return {
            "copilot": self.home / ".copilot",
            "codex": self.home / ".codex",
            "claude": self.home / ".claude",
            "project": self.project,
        }

    def run(self, *arguments: str) -> str:
        """Run from a project directory; assert exit 0, ASCII and no duplicate status lines."""
        result = self.runner.run(
            arguments,
            scenario_id="global-copilot-root-dedup",
            cwd=self.project,
            env=self.environment,
        )
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert output.isascii(), output
        assert "Traceback" not in output
        lines = [line for line in result.stdout.splitlines() if line.lstrip().startswith("[")]
        assert len(lines) == len(set(lines)), output
        return " ".join(output.split())

    def legacy_root(self) -> bytes:
        """Write the exact ~/.copilot/AGENTS.md that compile -g produced before #5553."""
        clear_discovery_cache()
        try:
            instructions = discover_global_instructions(self.home / ".apm")
        finally:
            clear_discovery_cache()
        assert [path.file_path.name for path in instructions] == ["general.instructions.md"]
        content = _generate_content(instructions).encode("utf-8")
        assert content.startswith(AGENTS_MD_GENERATED_MARKER.encode())
        self.root.write_bytes(content)
        return content


def _create_copilot_lifecycle(tmp_path: Path, apm_binary_path: Path) -> _CopilotLifecycle:
    """Replay the issue script: manifest targets, policy on, global (no applyTo) rule."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "lifecycle", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    environment["APM_NO_CACHE"] = "1"
    for variable in (
        "COPILOT_HOME",
        "COPILOT_CUSTOM_INSTRUCTIONS_DIRS",
        "CODEX_HOME",
        "CLAUDE_CONFIG_DIR",
    ):
        environment.pop(variable, None)
    factory = LocalPackageFactory(isolated.package_root)
    package = factory.create("user-primitives")
    factory.add_instruction(
        package, "general", f"## Global instructions\n\n- Prefer concise output. {_COPILOT}\n"
    )
    apm_home = isolated.home / ".apm"
    apm_home.mkdir(parents=True, exist_ok=True)
    (apm_home / "apm.yml").write_text(
        "name: global-config\nversion: 0.1.0\n"
        "targets:\n  - copilot\n  - codex\n  - claude\n"
        f"dependencies:\n  apm:\n    - {package.root.as_posix()}\n",
        encoding="utf-8",
    )
    project = LocalPackageFactory(isolated.work_root).create("consumer").root
    lifecycle = _CopilotLifecycle(
        isolated, environment, ApmLifecycleRunner((str(apm_binary_path),)), project
    )
    installed = lifecycle.run("install", "--global", "--parallel-downloads", "0")
    hinted = _COMPILE_HINT.search(installed)
    assert hinted is not None, installed
    assert [name.strip() for name in hinted.group(1).split(",")] == ["codex", "claude"]
    assert _COPILOT in lifecycle.native.read_text(encoding="utf-8")
    assert not lifecycle.root.exists()
    return lifecycle


@pytest.mark.lifecycle_smoke
def test_copilot_compile_global_writes_codex_but_never_the_unread_copilot_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The issue script: install hint and compile agree that Copilot needs no root."""
    lifecycle = _create_copilot_lifecycle(tmp_path, apm_binary_path)
    before = ArtifactSnapshotSet.capture(lifecycle.roots())

    output = lifecycle.run("compile", "--global", "--clean")

    assert not lifecycle.root.exists()
    assert _COPILOT in lifecycle.codex.read_text(encoding="utf-8")
    assert "copilot" not in output
    after = ArtifactSnapshotSet.capture(lifecycle.roots())
    for unchanged in ("copilot", "claude", "project"):
        assert after.snapshot(unchanged) == before.snapshot(unchanged)
    lifecycle.run("compile", "--global")
    lifecycle.run("install", "--global", "--frozen", "--parallel-downloads", "0")
    lifecycle.run("compile", "--global")
    assert ArtifactSnapshotSet.capture(lifecycle.roots()) == after


@pytest.mark.lifecycle_smoke
def test_copilot_unchanged_generated_root_is_removed_only_by_clean(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A legacy generated copy is kept with a hint; each hinted command does what it says."""
    lifecycle = _create_copilot_lifecycle(tmp_path, apm_binary_path)
    lifecycle.run("compile", "-g")
    codex_before = lifecycle.codex.read_bytes()
    legacy = lifecycle.legacy_root()

    output = lifecycle.run("compile", "-g")

    assert lifecycle.root.read_bytes() == legacy
    assert "copilot: retained redundant ~/.copilot/AGENTS.md" in output
    assert "Run 'apm compile -g --clean --dry-run' to preview safe cleanup." in output
    before_preview = ArtifactSnapshotSet.capture(lifecycle.roots())
    preview = lifecycle.run("compile", "-g", "--clean", "--dry-run")
    assert ArtifactSnapshotSet.capture(lifecycle.roots()) == before_preview
    assert "copilot: would remove redundant ~/.copilot/AGENTS.md (dry-run)" in preview

    cleaned = lifecycle.run("compile", "-g", "--clean")

    assert not lifecycle.root.exists()
    assert "copilot: removed redundant ~/.copilot/AGENTS.md" in cleaned
    assert lifecycle.native.is_file()
    assert lifecycle.codex.read_bytes() == codex_before
    after = ArtifactSnapshotSet.capture(lifecycle.roots())
    assert after.snapshot("project") == before_preview.snapshot("project")
    lifecycle.run("compile", "-g", "--clean")
    assert ArtifactSnapshotSet.capture(lifecycle.roots()) == after


@pytest.mark.lifecycle_smoke
@pytest.mark.parametrize("ownership", ["hand-authored", "edited-generated", "custom-dirs-reader"])
def test_copilot_clean_never_removes_a_personal_root(
    tmp_path: Path, apm_binary_path: Path, ownership: str
) -> None:
    """A missing marker, an edited copy or a configured reader each forbid deletion."""
    lifecycle = _create_copilot_lifecycle(tmp_path, apm_binary_path)
    if ownership == "hand-authored":
        lifecycle.root.write_bytes(b"# My Copilot notes\nKeep these.\n")
    elif ownership == "edited-generated":
        lifecycle.root.write_bytes(lifecycle.legacy_root() + b"\n# My edit\n")
    else:
        lifecycle.legacy_root()
        lifecycle.environment["COPILOT_CUSTOM_INSTRUCTIONS_DIRS"] = str(lifecycle.root.parent)
    content = lifecycle.root.read_bytes()

    output = lifecycle.run("compile", "-g")
    lifecycle.run("compile", "-g", "--clean", "--dry-run")
    cleaned = lifecycle.run("compile", "-g", "--clean")

    assert lifecycle.root.read_bytes() == content
    expected = {
        "hand-authored": "hand-authored",
        "edited-generated": "edited or unverifiable",
        "custom-dirs-reader": (
            "copilot: kept ~/.copilot/AGENTS.md because COPILOT_CUSTOM_INSTRUCTIONS_DIRS "
            "lists its directory, so Copilot CLI reads it."
        ),
    }[ownership]
    assert expected in output
    assert expected in cleaned
    assert "retained redundant" not in output
    assert _COPILOT in lifecycle.codex.read_text(encoding="utf-8")


def _link_rules_to_dotfiles(lifecycle) -> tuple[Path, Path, bytes]:
    """Move ~/.claude/rules to a dotfiles dir holding one user rule; link it back."""
    destination = lifecycle.isolated.work_root / "dotfiles-rules"
    lifecycle.rules.rename(destination)
    mine = b"# My own rule\nKeep me.\n"
    (destination / "mine.md").write_bytes(mine)
    try:
        lifecycle.rules.symlink_to(destination, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    return destination, Path(os.readlink(lifecycle.rules)), mine


def _locked_rule_files(lifecycle) -> set[str]:
    lock = load_yaml(lifecycle.isolated.config_root / "apm.lock.yaml") or {}
    return {
        path
        for row in lock.get("dependencies") or []
        for path in row.get("deployed_files") or []
        if "/rules/" in f"/{path}" and path.endswith(".md")
    }


@pytest.mark.skipif(os.name == "nt", reason="-g follows no user link on Windows (#5578)")
@pytest.mark.parametrize("owner", ["user", "foreign"])
def test_a_rules_directory_link_delivers_each_rule_exactly_once(
    tmp_path: Path, apm_binary_path: Path, owner: str
) -> None:
    """R193 (R104b, #5578): ~/.claude/rules linked to the user's own dotfiles directory.

    User-owned: install -g deploys the rules THROUGH the link (destination bytes equal
    the package's, recorded in the lock), compile -g emits no CLAUDE.md fallback, and
    uninstall -g removes exactly APM's rules, keeping the user's file and the link.
    Foreign-owned: the write-through is refused once with its remedy, the destination
    stays byte-identical, and compile -g keeps the fallback.
    """
    lifecycle = _create_lifecycle(tmp_path, apm_binary_path)
    native = {path.name: path.read_bytes() for path in lifecycle.rules.glob("*.md")}
    destination, pointer, mine = _link_rules_to_dotfiles(lifecycle)
    for path in destination.glob("*.md"):
        if path.name != "mine.md":
            path.unlink()
    if owner == "foreign":
        _foreign_owned(lifecycle, lifecycle.rules, destination)
    before = {path.name: path.read_bytes() for path in destination.iterdir()}

    installed = lifecycle.runner.run(
        ("install", "-g", str(lifecycle.package), "--target", "claude,codex", "--no-policy"),
        scenario_id="rules-link-install",
        cwd=lifecycle.isolated.work_root,
        env=lifecycle.environment,
    )

    text = " ".join((installed.stdout + installed.stderr).split())
    assert lifecycle.rules.is_symlink() and Path(os.readlink(lifecycle.rules)) == pointer
    if owner == "foreign":
        assert installed.returncode == 1, text
        assert {path.name: path.read_bytes() for path in destination.iterdir()} == before
        assert sorted(p.name for p in destination.rglob("*")) == sorted(before), text
        named = {f"-> {destination}", f"-> {pointer}"}
        assert sum(text.count(name) for name in named) == 1, text  # named once (I9)
        lifecycle.run("compile", "-g")
        fallback = lifecycle.memory.read_text(encoding="utf-8")
        assert fallback.count(_STYLE) == 1 and fallback.count(_WORKFLOW) == 1, fallback
        assert {path.name: path.read_bytes() for path in destination.iterdir()} == before
        return
    assert installed.returncode == 0, text
    delivered = {path.name: path.read_bytes() for path in destination.glob("*.md")}
    assert delivered == {**native, "mine.md": mine}, sorted(delivered)
    assert {Path(path).name for path in _locked_rule_files(lifecycle)} >= set(native), (
        _locked_rule_files(lifecycle)
    )
    lifecycle.run("compile", "-g")
    fallback = lifecycle.memory.read_text(encoding="utf-8") if lifecycle.memory.exists() else ""
    assert _STYLE not in fallback and _WORKFLOW not in fallback, fallback  # exactly once

    lifecycle.run("uninstall", "-g", str(lifecycle.package))

    assert lifecycle.rules.is_symlink() and Path(os.readlink(lifecycle.rules)) == pointer
    assert {path.name: path.read_bytes() for path in destination.iterdir()} == {"mine.md": mine}
