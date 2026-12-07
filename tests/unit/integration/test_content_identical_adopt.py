"""Regression tests: silently adopt byte-identical pre-existing files.

Closes the catch-22 where a degraded lockfile (missing ``deployed_files``
for non-skill packages) could never self-heal because the per-file loops
in ``agent_integrator``, ``instruction_integrator``, ``prompt_integrator``
and ``command_integrator`` treated content-identical files as
"user-authored" collisions, skipped them, and emitted an empty
``deployed_files`` -- which then tripped ``required-packages-deployed``
on the next install.

``skill_integrator._promote_sub_skills`` already had this short-circuit
(``target.exists()`` + ``is_skill_dir_identical_to_source``). These tests
lock in the symmetric behavior across non-skill primitives.

Scenarios per integrator:
    1. Pre-existing target byte-identical to source + ``managed_files=None``
       -> silently adopted (target_path appended, files_skipped == 0).
    2. Pre-existing target with DIFFERENT content + ``managed_files=None``
       -> still treated as user-authored collision (existing behavior).
    3. Pure helper: ``BaseIntegrator.is_content_identical_to_source``
       returns the right answer for present/absent/identical/divergent
       file pairs.
"""

import os
from datetime import datetime
from pathlib import Path

import pytest

from apm_cli.integration.agent_integrator import AgentIntegrator
from apm_cli.integration.base_integrator import (
    BaseIntegrator,
    _read_bytes_no_follow,
    _SymlinkRaceError,
)
from apm_cli.integration.command_integrator import CommandIntegrator
from apm_cli.integration.instruction_integrator import InstructionIntegrator
from apm_cli.integration.prompt_integrator import PromptIntegrator
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.apm_package import (
    APMPackage,
    GitReferenceType,
    PackageInfo,
    ResolvedReference,
)
from apm_cli.utils.path_security import NotRegularFileError

pytestmark = pytest.mark.component


def _make_package_info(package_dir: Path, name: str = "test-pkg") -> PackageInfo:
    package = APMPackage(
        name=name,
        version="1.0.0",
        package_path=package_dir,
        source=f"github.com/test/{name}",
    )
    resolved_ref = ResolvedReference(
        original_ref="main",
        ref_type=GitReferenceType.BRANCH,
        resolved_commit="abc123",
        ref_name="main",
    )
    return PackageInfo(
        package=package,
        install_path=package_dir,
        resolved_reference=resolved_ref,
        installed_at=datetime.now().isoformat(),
    )


# ---------------------------------------------------------------------------
# Pure helper
# ---------------------------------------------------------------------------


class TestIsContentIdenticalToSource:
    def test_identical_files_return_true(self, tmp_path: Path) -> None:
        a = tmp_path / "a"
        b = tmp_path / "b"
        a.write_bytes(b"hello world\n")
        b.write_bytes(b"hello world\n")
        assert BaseIntegrator.is_content_identical_to_source(a, b) is True

    def test_divergent_files_return_false(self, tmp_path: Path) -> None:
        a = tmp_path / "a"
        b = tmp_path / "b"
        a.write_bytes(b"hello world\n")
        b.write_bytes(b"different bytes\n")
        assert BaseIntegrator.is_content_identical_to_source(a, b) is False

    def test_lf_normalized_deploy_adopts_crlf_source(self, tmp_path: Path) -> None:
        """apm#1916: under an LF-normalizing deployer a CRLF source (Windows
        text write / autocrlf) must adopt against the always-LF deployed
        target instead of re-integrating."""
        target = tmp_path / "target"
        source = tmp_path / "source"
        target.write_bytes(b"# Fixture\nbody\n")
        source.write_bytes(b"# Fixture\r\nbody\r\n")
        assert (
            BaseIntegrator.is_content_identical_to_source(target, source, lf_normalized_deploy=True)
            is True
        )

    def test_lf_normalized_deploy_stale_crlf_target_not_adopted(self, tmp_path: Path) -> None:
        """apm#1889: under an LF-normalizing deployer a stale CRLF target left
        by a pre-LF install must NOT be adopted against an LF source; it should
        mismatch so the caller rewrites it to LF."""
        target = tmp_path / "target"
        source = tmp_path / "source"
        target.write_bytes(b"# Fixture\r\nbody\r\n")
        source.write_bytes(b"# Fixture\nbody\n")
        assert (
            BaseIntegrator.is_content_identical_to_source(target, source, lf_normalized_deploy=True)
            is False
        )

    def test_lf_normalized_deploy_stale_crlf_target_with_crlf_source_not_adopted(
        self, tmp_path: Path
    ) -> None:
        """apm#1889: the dangerous case -- a stale CRLF target whose raw bytes
        equal a CRLF source (Windows checkout with ``core.autocrlf``) must
        still NOT be adopted under an LF-normalizing deployer, because
        ``write_text_lf`` would emit LF. There is deliberately no raw-byte
        short-circuit that would wrongly adopt it."""
        target = tmp_path / "target"
        source = tmp_path / "source"
        target.write_bytes(b"# Fixture\r\nbody\r\n")
        source.write_bytes(b"# Fixture\r\nbody\r\n")
        assert (
            BaseIntegrator.is_content_identical_to_source(target, source, lf_normalized_deploy=True)
            is False
        )

    def test_byte_preserving_deploy_requires_raw_identity(self, tmp_path: Path) -> None:
        """Byte-preserving deployers (hook / kiro-hook / canvas copy the source
        verbatim) must compare raw bytes: a CRLF source against an LF target is
        NOT identical (the copy would write CRLF), but two CRLF files are."""
        target = tmp_path / "target"
        source = tmp_path / "source"
        # CRLF source vs LF target -> byte-preserving copy would differ.
        target.write_bytes(b"# Fixture\nbody\n")
        source.write_bytes(b"# Fixture\r\nbody\r\n")
        assert BaseIntegrator.is_content_identical_to_source(target, source) is False
        # Two raw-identical CRLF files -> adopt (no rewrite for byte copy).
        target.write_bytes(b"# Fixture\r\nbody\r\n")
        assert BaseIntegrator.is_content_identical_to_source(target, source) is True

    def test_non_utf8_source_only_raw_byte_match_adopts(self, tmp_path: Path) -> None:
        """Binary/non-UTF-8 sources cannot be line-normalized: in both deploy
        modes only an exact raw byte match adopts; any difference falls through
        to skip/rewrite."""
        target = tmp_path / "target"
        source = tmp_path / "source"
        target.write_bytes(b"\xff\xfe\x00bytes")
        source.write_bytes(b"\xff\xfe\x00bytes")
        assert BaseIntegrator.is_content_identical_to_source(target, source) is True
        assert (
            BaseIntegrator.is_content_identical_to_source(target, source, lf_normalized_deploy=True)
            is True
        )
        source.write_bytes(b"\xff\xfe\x00OTHER")
        assert BaseIntegrator.is_content_identical_to_source(target, source) is False
        assert (
            BaseIntegrator.is_content_identical_to_source(target, source, lf_normalized_deploy=True)
            is False
        )

    def test_target_missing_returns_false(self, tmp_path: Path) -> None:
        a = tmp_path / "missing"
        b = tmp_path / "present"
        b.write_bytes(b"x")
        assert BaseIntegrator.is_content_identical_to_source(a, b) is False

    def test_source_missing_returns_false(self, tmp_path: Path) -> None:
        a = tmp_path / "present"
        b = tmp_path / "missing"
        a.write_bytes(b"x")
        assert BaseIntegrator.is_content_identical_to_source(a, b) is False


# ---------------------------------------------------------------------------
# try_adopt_identical -- deploy-mode contract for byte-preserving integrators
# ---------------------------------------------------------------------------


class TestTryAdoptIdenticalDeployMode:
    """Pins the ``try_adopt_identical`` deploy-mode contract that the
    byte-preserving integrators (hook / kiro-hook / canvas) depend on.

    Those integrators call ``try_adopt_identical`` WITHOUT
    ``lf_normalized_deploy`` and then deploy with ``shutil.copy2`` (verbatim),
    so a CRLF source must NOT be adopted against an LF target -- a verbatim
    copy would leave CRLF on disk and churn the lockfile. The LF-normalizing
    integrators pass ``lf_normalized_deploy=True`` and DO adopt the same pair.
    This pins the byte-preserving reject path at the wrapper that
    ``hook_integrator`` actually calls, complementing the helper-level tests
    on :meth:`is_content_identical_to_source`.
    """

    def test_byte_preserving_default_rejects_crlf_against_lf(self, tmp_path: Path) -> None:
        target = tmp_path / "hook.sh"
        source = tmp_path / "src.sh"
        target.write_bytes(b"#!/bin/sh\necho hi\n")
        source.write_bytes(b"#!/bin/sh\r\necho hi\r\n")
        adopted: list[Path] = []
        # Default mode is how hook_integrator calls it: no adopt, no append.
        assert BaseIntegrator.try_adopt_identical(target, source, adopted) is False
        assert adopted == []

    def test_byte_preserving_default_adopts_raw_identical(self, tmp_path: Path) -> None:
        target = tmp_path / "hook.sh"
        source = tmp_path / "src.sh"
        target.write_bytes(b"#!/bin/sh\r\necho hi\r\n")
        source.write_bytes(b"#!/bin/sh\r\necho hi\r\n")
        adopted: list[Path] = []
        assert BaseIntegrator.try_adopt_identical(target, source, adopted) is True
        assert adopted == [target]

    def test_lf_normalized_flag_adopts_crlf_against_lf(self, tmp_path: Path) -> None:
        """Contrast: the SAME CRLF-source/LF-target pair the byte-preserving
        default rejects IS adopted when the caller opts into LF normalization
        (instruction/agent/prompt/command)."""
        target = tmp_path / "x.md"
        source = tmp_path / "src.md"
        target.write_bytes(b"# h\nbody\n")
        source.write_bytes(b"# h\r\nbody\r\n")
        adopted: list[Path] = []
        assert (
            BaseIntegrator.try_adopt_identical(target, source, adopted, lf_normalized_deploy=True)
            is True
        )
        assert adopted == [target]


# ---------------------------------------------------------------------------
# is_content_identical_to_text -- rendered-content adoption primitive (#3722)
# ---------------------------------------------------------------------------


class TestIsContentIdenticalToText:
    """Edge cases of the comparison behind ``_check_adopt_or_skip(expected_content=...)``.

    Every agent writer (and the prompt/instruction writers) adopts by
    comparing the on-disk target with the text it would write, so this
    primitive decides "adopted" versus "skipped" for rendered output.
    """

    @pytest.mark.parametrize(
        ("target_bytes", "expected", "lf_normalized", "identical"),
        [
            (b"a\nb\n", "a\nb\n", True, True),
            (b"a\nb\n", "a\r\nb\r\n", True, True),
            (b"a\nb\n", "a\r\nb\r\n", False, False),
            # A stale CRLF target is rewritten to LF, never adopted (apm#1889).
            (b"a\r\nb\r\n", "a\r\nb\r\n", True, False),
            (b"a\nb\n", "a\nc\n", True, False),
        ],
    )
    def test_compares_target_with_what_would_be_written(
        self,
        tmp_path: Path,
        target_bytes: bytes,
        expected: str,
        lf_normalized: bool,
        identical: bool,
    ) -> None:
        target = tmp_path / "agent.toml"
        target.write_bytes(target_bytes)
        assert (
            BaseIntegrator.is_content_identical_to_text(
                target, expected, lf_normalized_deploy=lf_normalized
            )
            is identical
        )

    def test_missing_target_is_not_identical(self, tmp_path: Path) -> None:
        assert BaseIntegrator.is_content_identical_to_text(tmp_path / "absent.md", "x\n") is False

    def test_symlink_target_is_not_identical(self, tmp_path: Path) -> None:
        decoy = tmp_path / "decoy.md"
        decoy.write_text("x\n", encoding="utf-8")
        target = tmp_path / "agent.md"
        target.symlink_to(decoy)
        assert (
            BaseIntegrator.is_content_identical_to_text(target, "x\n", lf_normalized_deploy=True)
            is False
        )

    def test_unreadable_target_is_not_identical(self, tmp_path: Path) -> None:
        target = tmp_path / "agent.md"
        target.mkdir()
        assert BaseIntegrator.is_content_identical_to_text(target, "x\n") is False


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO and O_NOFOLLOW")
class TestReadBytesNoFollowOwnerTable:
    """The byte-compare reader's contract, unchanged by routing it through
    ``path_security.open_regular_file`` (R122): bytes of a regular file; a FIFO
    refused on its descriptor, never waited on; a final link refused as a race;
    a directory or missing path is an OSError."""

    def test_regular_file_bytes_are_returned_raw(self, tmp_path: Path) -> None:
        target = tmp_path / "agent.md"
        target.write_bytes(b"a\r\nb\x00\n")
        assert _read_bytes_no_follow(target) == b"a\r\nb\x00\n"

    def test_fifo_is_refused_without_blocking(self, tmp_path: Path) -> None:
        target = tmp_path / "agent.md"
        os.mkfifo(target)
        with pytest.raises(NotRegularFileError):
            _read_bytes_no_follow(target)

    def test_final_link_is_refused_as_a_race(self, tmp_path: Path) -> None:
        decoy = tmp_path / "decoy.md"
        decoy.write_bytes(b"x\n")
        target = tmp_path / "agent.md"
        target.symlink_to(decoy)
        with pytest.raises(_SymlinkRaceError):
            _read_bytes_no_follow(target)

    @pytest.mark.parametrize("kind", ["directory", "missing"])
    def test_directory_or_missing_path_is_an_os_error(self, tmp_path: Path, kind: str) -> None:
        target = tmp_path / "agent.md"
        if kind == "directory":
            target.mkdir()
        with pytest.raises(OSError):
            _read_bytes_no_follow(target)


class TestOverwritePlanSkipsReceiptOnIdentical:
    """The #4381 write plan never keeps an identical file, so it skips the receipt lookup."""

    def _decide(self, tmp_path: Path, on_disk: str, plan: list | None):
        integrator = PromptIntegrator()
        integrator._overwrite_plan = plan
        lookups: list[Path] = []
        integrator.receipted_unchanged = lambda path: lookups.append(path) or False
        target = tmp_path / "review.prompt.md"
        target.write_bytes(on_disk.encode("utf-8"))
        target_paths: list[Path] = []
        decision = integrator._check_adopt_or_skip(
            target,
            tmp_path / "src.prompt.md",
            "review.prompt.md",
            None,
            False,
            None,
            target_paths,
            expected_content="rendered\n",
        )
        return decision, lookups, target_paths, target

    def test_planning_an_identical_file_skips_without_reading_its_receipt(
        self, tmp_path: Path
    ) -> None:
        plan: list = []
        decision, lookups, target_paths, target = self._decide(tmp_path, "rendered\n", plan)
        assert decision == (True, False)
        assert lookups == []
        assert plan == []
        assert target_paths == [target]
        assert target.read_bytes() == b"rendered\n"

    def test_the_real_run_still_reads_the_receipt_of_an_identical_file(
        self, tmp_path: Path
    ) -> None:
        decision, lookups, _, target = self._decide(tmp_path, "rendered\n", None)
        assert decision == (True, True)
        assert lookups == [target]
        assert target.read_bytes() == b"rendered\n"


# ---------------------------------------------------------------------------
# Instruction integrator -- the user's reproducer (zava-storefront)
# ---------------------------------------------------------------------------


class TestInstructionIntegratorAdopt:
    """Covers the secure-baseline scenario reported by zava-storefront."""

    def _build(self, tmp_path: Path, source_bytes: bytes) -> tuple[Path, Path, PackageInfo]:
        pkg_dir = tmp_path / "pkg"
        inst_dir = pkg_dir / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        source = inst_dir / "secure-coding.instructions.md"
        source.write_bytes(source_bytes)

        deploy_dir = tmp_path / ".github" / "instructions"
        deploy_dir.mkdir(parents=True)
        target = deploy_dir / "secure-coding.instructions.md"

        return source, target, _make_package_info(pkg_dir)

    def test_identical_pre_existing_file_is_adopted_when_managed_none(self, tmp_path: Path) -> None:
        """Lockfile lost deployed_files -> next install must adopt, not skip.

        This is the exact catch-22: file already on disk, byte-identical
        to source, but absent from managed_files. Pre-fix: skipped, empty
        deployed_files -> policy block. Post-fix: adopted, target_paths
        populated -> deployed_files restored.
        """
        body = b"---\napplyTo: '**/*.py'\n---\n# Secure coding base\n"
        _, target, pkg_info = self._build(tmp_path, body)
        target.write_bytes(body)  # pre-existing, byte-identical

        result = InstructionIntegrator().integrate_instructions_for_target(
            KNOWN_TARGETS["copilot"],
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,  # <-- the degraded-lockfile state
        )

        assert target in result.target_paths, (
            "Byte-identical pre-existing file must be adopted into target_paths "
            "so apm.lock.deployed_files repopulates and policy gate passes."
        )
        assert result.files_skipped == 0, (
            "Adopted file must NOT count as skipped (would mislead users)."
        )
        # Bytes preserved (no-op write or no write at all -- both acceptable).
        assert target.read_bytes() == body

    def test_crlf_source_adopts_against_lf_target_when_managed_none(self, tmp_path: Path) -> None:
        """apm#1916 end-to-end: a CRLF source (Windows text-mode checkout /
        ``core.autocrlf``) against the LF target that ``write_text_lf`` already
        deployed must be ADOPTED, not re-integrated.

        Deterministically reproduces the Windows-only no-op-reinstall churn on
        any OS by writing explicit CRLF source bytes. Guards
        ``_check_adopt_or_skip(lf_normalized_deploy=True)``: drop that flag and
        the CRLF source no longer matches the LF target, so the file is skipped
        as user-authored and this test fails.
        """
        crlf_source = b"---\r\napplyTo: '**/*.py'\r\n---\r\n# Secure coding base\r\n"
        lf_target = b"---\napplyTo: '**/*.py'\n---\n# Secure coding base\n"
        _, target, pkg_info = self._build(tmp_path, crlf_source)
        target.write_bytes(lf_target)  # what write_text_lf already deployed

        result = InstructionIntegrator().integrate_instructions_for_target(
            KNOWN_TARGETS["copilot"],
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        assert target in result.target_paths, (
            "CRLF source must adopt against the LF-deployed target so the file "
            "is not endlessly re-integrated on Windows reinstalls (apm#1916)."
        )
        assert result.files_skipped == 0
        assert result.files_integrated == 0, (
            "Adopt must not re-report the file as freshly integrated."
        )

    def test_divergent_pre_existing_file_is_still_skipped(self, tmp_path: Path) -> None:
        """User-authored content with different bytes keeps the existing
        protection: skipped, content preserved."""
        source_body = b"---\napplyTo: '**/*.py'\n---\n# APM-provided\n"
        user_body = b"# my hand-rolled rules\n"
        _, target, pkg_info = self._build(tmp_path, source_body)
        target.write_bytes(user_body)

        result = InstructionIntegrator().integrate_instructions_for_target(
            KNOWN_TARGETS["copilot"],
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        assert target not in result.target_paths
        assert result.files_skipped >= 1
        assert target.read_bytes() == user_body, "User-authored content must not be overwritten."


# ---------------------------------------------------------------------------
# Agent integrator -- secure-baseline ships .agent.md too
# ---------------------------------------------------------------------------


class TestAgentIntegratorAdopt:
    def _build(self, tmp_path: Path, body: bytes) -> tuple[Path, Path, PackageInfo]:
        pkg_dir = tmp_path / "pkg"
        agents_dir_src = pkg_dir / ".apm" / "agents"
        agents_dir_src.mkdir(parents=True)
        source = agents_dir_src / "security.agent.md"
        source.write_bytes(body)

        deploy_dir = tmp_path / ".github" / "agents"
        deploy_dir.mkdir(parents=True)
        # copilot keeps the .agent.md suffix (no rename for primary target)
        target = deploy_dir / "security.agent.md"

        return source, target, _make_package_info(pkg_dir)

    def test_identical_pre_existing_agent_is_adopted(self, tmp_path: Path) -> None:
        body = b"---\nname: security\n---\n# Security agent\n"
        _, target, pkg_info = self._build(tmp_path, body)
        target.write_bytes(body)

        result = AgentIntegrator().integrate_agents_for_target(
            KNOWN_TARGETS["copilot"],
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        assert target in result.target_paths
        assert result.files_skipped == 0
        assert target.read_bytes() == body


# ---------------------------------------------------------------------------
# Prompt integrator
# ---------------------------------------------------------------------------


class TestPromptIntegratorAdopt:
    def test_identical_pre_existing_prompt_is_adopted(self, tmp_path: Path) -> None:
        pkg_dir = tmp_path / "pkg"
        prompts_src = pkg_dir / ".apm" / "prompts"
        prompts_src.mkdir(parents=True)
        body = b"---\nmode: agent\n---\n# Sample prompt\n"
        (prompts_src / "sample.prompt.md").write_bytes(body)

        deploy_dir = tmp_path / ".github" / "prompts"
        deploy_dir.mkdir(parents=True)
        target = deploy_dir / "sample.prompt.md"
        target.write_bytes(body)

        pkg_info = _make_package_info(pkg_dir)
        result = PromptIntegrator().integrate_prompts_for_target(
            KNOWN_TARGETS["copilot"],
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        assert target in result.target_paths
        assert result.files_skipped == 0


# ---------------------------------------------------------------------------
# Symlink-rejection guard (TOCTOU defense in is_content_identical_to_source)
# ---------------------------------------------------------------------------


class TestIsContentIdenticalSymlinkGuard:
    """The adopt branch fires *before* check_collision's containment
    guard. Without symlink rejection, a co-tenant who pre-places a
    symlink at the deploy path -- pointing to an out-of-project file
    whose bytes match source -- could slip the symlink target into
    ``deployed_files``. These tests lock in the guard.
    """

    def test_target_is_symlink_returns_false(self, tmp_path: Path) -> None:
        body = b"identical bytes\n"
        source = tmp_path / "source"
        source.write_bytes(body)
        # Pre-place a symlink at target whose link-target is byte-identical
        decoy = tmp_path / "decoy_outside"
        decoy.write_bytes(body)
        target = tmp_path / "target"
        target.symlink_to(decoy)

        # Both files exist; both have identical bytes when followed.
        # Guard MUST refuse to adopt the symlink.
        assert BaseIntegrator.is_content_identical_to_source(target, source) is False

    def test_source_is_symlink_returns_false(self, tmp_path: Path) -> None:
        body = b"identical bytes\n"
        target = tmp_path / "target"
        target.write_bytes(body)
        decoy = tmp_path / "decoy_outside"
        decoy.write_bytes(body)
        source = tmp_path / "source"
        source.symlink_to(decoy)

        assert BaseIntegrator.is_content_identical_to_source(target, source) is False

    def test_identical_regular_files_still_adopt(self, tmp_path: Path) -> None:
        """Regression trap: the symlink guard must not block the happy path."""
        body = b"identical bytes\n"
        source = tmp_path / "source"
        target = tmp_path / "target"
        source.write_bytes(body)
        target.write_bytes(body)
        assert BaseIntegrator.is_content_identical_to_source(target, source) is True


# ---------------------------------------------------------------------------
# files_adopted counter -- visibility of silent-adopt work
# ---------------------------------------------------------------------------


class TestFilesAdoptedCounter:
    """Pre-fix the adopt branch was invisible: target_paths grew but no
    counter incremented and the install summary printed nothing in
    adopt-only runs. These tests lock in the visibility contract.
    """

    def test_instruction_adopt_increments_files_adopted(self, tmp_path: Path) -> None:
        body = b"---\napplyTo: '**/*.py'\n---\n# rule\n"
        pkg_dir = tmp_path / "pkg"
        inst_dir = pkg_dir / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "x.instructions.md").write_bytes(body)
        deploy_dir = tmp_path / ".github" / "instructions"
        deploy_dir.mkdir(parents=True)
        (deploy_dir / "x.instructions.md").write_bytes(body)

        result = InstructionIntegrator().integrate_instructions_for_target(
            KNOWN_TARGETS["copilot"],
            _make_package_info(pkg_dir),
            tmp_path,
            force=False,
            managed_files=None,
        )

        assert result.files_adopted == 1
        assert result.files_integrated == 0
        assert result.files_skipped == 0

    def test_prompt_adopt_increments_files_adopted(self, tmp_path: Path) -> None:
        body = b"---\nmode: agent\n---\n# p\n"
        pkg_dir = tmp_path / "pkg"
        src = pkg_dir / ".apm" / "prompts"
        src.mkdir(parents=True)
        (src / "p.prompt.md").write_bytes(body)
        deploy = tmp_path / ".github" / "prompts"
        deploy.mkdir(parents=True)
        (deploy / "p.prompt.md").write_bytes(body)

        result = PromptIntegrator().integrate_prompts_for_target(
            KNOWN_TARGETS["copilot"],
            _make_package_info(pkg_dir),
            tmp_path,
            force=False,
            managed_files=None,
        )
        assert result.files_adopted == 1
        assert result.files_integrated == 0

    def test_agent_adopt_increments_files_adopted(self, tmp_path: Path) -> None:
        body = b"---\nname: a\n---\n# a\n"
        pkg_dir = tmp_path / "pkg"
        src = pkg_dir / ".apm" / "agents"
        src.mkdir(parents=True)
        (src / "a.agent.md").write_bytes(body)
        deploy = tmp_path / ".github" / "agents"
        deploy.mkdir(parents=True)
        (deploy / "a.agent.md").write_bytes(body)

        result = AgentIntegrator().integrate_agents_for_target(
            KNOWN_TARGETS["copilot"],
            _make_package_info(pkg_dir),
            tmp_path,
            force=False,
            managed_files=None,
        )
        assert result.files_adopted == 1
        assert result.files_integrated == 0


# ---------------------------------------------------------------------------
# Legacy multi-target adopt: integrate_package_agents (cursor + claude)
# ---------------------------------------------------------------------------


class TestIntegratePackageAgentsAdopt:
    """The legacy ``integrate_package_agents`` auto-fans agents to
    .claude/agents/ and .cursor/agents/ when those dirs exist. Each fan
    site has its own adopt branch; pre-fix none were tested. These
    tests lock in the secondary adopt sites and the new
    ``ensure_path_within`` containment guard added at each.
    """

    def _make_pkg(self, tmp_path: Path, body: bytes) -> tuple[Path, PackageInfo]:
        pkg_dir = tmp_path / "pkg"
        src = pkg_dir / ".apm" / "agents"
        src.mkdir(parents=True)
        (src / "sec.agent.md").write_bytes(body)
        return pkg_dir, _make_package_info(pkg_dir)

    def test_claude_secondary_adopt_fires_for_byte_identical(self, tmp_path: Path) -> None:
        body = b"---\nname: sec\n---\n# sec\n"
        _pkg_dir, pkg_info = self._make_pkg(tmp_path, body)

        # Pre-create .claude/agents/ with byte-identical pre-existing file
        claude_agents = tmp_path / ".claude" / "agents"
        claude_agents.mkdir(parents=True)
        claude_target = claude_agents / "sec.md"  # claude strips .agent.md
        claude_target.write_bytes(body)

        # Need the copilot deploy dir too (primary target)
        (tmp_path / ".github" / "agents").mkdir(parents=True)

        result = AgentIntegrator().integrate_package_agents(
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        assert claude_target in result.target_paths, (
            "Claude secondary adopt branch must fire for byte-identical pre-existing file"
        )
        assert result.files_adopted >= 1

    def test_cursor_secondary_adopt_fires_for_byte_identical(self, tmp_path: Path) -> None:
        body = b"---\nname: sec\n---\n# sec\n"
        _pkg_dir, pkg_info = self._make_pkg(tmp_path, body)

        cursor_agents = tmp_path / ".cursor" / "agents"
        cursor_agents.mkdir(parents=True)
        cursor_target = cursor_agents / "sec.md"
        cursor_target.write_bytes(body)

        (tmp_path / ".github" / "agents").mkdir(parents=True)

        result = AgentIntegrator().integrate_package_agents(
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        assert cursor_target in result.target_paths, (
            "Cursor secondary adopt branch must fire for byte-identical pre-existing file"
        )
        assert result.files_adopted >= 1

    def test_claude_secondary_skips_user_authored_divergent(self, tmp_path: Path) -> None:
        body = b"---\nname: sec\n---\n# sec\n"
        user_body = b"# user-authored claude agent\n"
        _pkg_dir, pkg_info = self._make_pkg(tmp_path, body)

        claude_agents = tmp_path / ".claude" / "agents"
        claude_agents.mkdir(parents=True)
        claude_target = claude_agents / "sec.md"
        claude_target.write_bytes(user_body)

        (tmp_path / ".github" / "agents").mkdir(parents=True)

        AgentIntegrator().integrate_package_agents(
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        # User content preserved -- adopt didn't fire (divergent), and
        # check_collision's force=False kept the file.
        assert claude_target.read_bytes() == user_body


# ---------------------------------------------------------------------------
# try_adopt_identical helper -- BaseIntegrator refactor (issue #1314, item 3)
# ---------------------------------------------------------------------------


class TestTryAdoptIdentical:
    """``try_adopt_identical`` is a static helper that encapsulates the
    is_content_identical_to_source + append + return-True pattern so all
    call sites collapse to a single predicate call.
    """

    def test_identical_files_appends_and_returns_true(self, tmp_path: Path) -> None:
        body = b"# identical\n"
        source = tmp_path / "source"
        target = tmp_path / "target"
        source.write_bytes(body)
        target.write_bytes(body)

        target_paths: list[Path] = []
        result = BaseIntegrator.try_adopt_identical(target, source, target_paths)

        assert result is True
        assert target in target_paths

    def test_divergent_files_returns_false_and_does_not_append(self, tmp_path: Path) -> None:
        source = tmp_path / "source"
        target = tmp_path / "target"
        source.write_bytes(b"source bytes\n")
        target.write_bytes(b"different bytes\n")

        target_paths: list[Path] = []
        result = BaseIntegrator.try_adopt_identical(target, source, target_paths)

        assert result is False
        assert target_paths == []

    def test_missing_target_returns_false(self, tmp_path: Path) -> None:
        source = tmp_path / "source"
        source.write_bytes(b"x\n")
        missing = tmp_path / "missing"

        target_paths: list[Path] = []
        result = BaseIntegrator.try_adopt_identical(missing, source, target_paths)

        assert result is False
        assert target_paths == []


# ---------------------------------------------------------------------------
# CommandIntegrator copilot-target adopt (issue #1314, item 6)
# ---------------------------------------------------------------------------


class TestCommandIntegratorAdopt:
    """The adopt check in ``integrate_commands_for_target`` fires *before*
    format dispatch. When the on-disk file happens to be byte-identical to
    the source (e.g. user manually placed the file, or a future copy-through
    format is added), adopt fires and the file is NOT re-written.

    This test class mirrors ``TestPromptIntegratorAdopt`` for commands.
    """

    def _build(self, tmp_path: Path, body: bytes) -> tuple[Path, Path, PackageInfo]:
        pkg_dir = tmp_path / "pkg"
        prompts_src = pkg_dir / ".apm" / "prompts"
        prompts_src.mkdir(parents=True)
        (prompts_src / "cmd.prompt.md").write_bytes(body)

        commands_dir = tmp_path / ".claude" / "commands"
        commands_dir.mkdir(parents=True)
        target = commands_dir / "cmd.md"

        return pkg_dir, target, _make_package_info(pkg_dir)

    def test_adopt_fires_when_the_target_holds_the_rendered_command(self, tmp_path: Path) -> None:
        """An unrecorded command file holding the rendered command is adopted."""
        body = b"---\ndescription: cmd\n---\n# Cmd\n"
        _pkg_dir, target, pkg_info = self._build(tmp_path, body)
        CommandIntegrator().integrate_commands_for_target(
            KNOWN_TARGETS["claude"], pkg_info, tmp_path, force=False, managed_files=None
        )
        rendered = target.read_bytes()
        assert rendered != body

        result = CommandIntegrator().integrate_commands_for_target(
            KNOWN_TARGETS["claude"],
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        assert target in result.target_paths
        assert result.files_adopted == 1
        assert result.files_integrated == 0
        assert target.read_bytes() == rendered

    def test_raw_prompt_bytes_are_not_adopted_as_a_command(self, tmp_path: Path) -> None:
        """A file holding the raw prompt is not the rendered command, so it is skipped."""
        body = b"---\ndescription: cmd\n---\n# Cmd\n"
        _pkg_dir, target, pkg_info = self._build(tmp_path, body)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)

        result = CommandIntegrator().integrate_commands_for_target(
            KNOWN_TARGETS["claude"],
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        assert result.files_adopted == 0
        assert target.read_bytes() == body

    def test_divergent_content_skipped_not_adopted(self, tmp_path: Path) -> None:
        """When on-disk bytes differ from source, adopt does not fire."""
        body = b"---\ndescription: cmd\n---\n# Cmd\n"
        user_body = b"# User-authored command\n"
        _pkg_dir, target, pkg_info = self._build(tmp_path, body)
        target.write_bytes(user_body)

        result = CommandIntegrator().integrate_commands_for_target(
            KNOWN_TARGETS["claude"],
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        # User content preserved; adopt did not fire.
        assert target.read_bytes() == user_body
        assert result.files_adopted == 0


def test_gemini_command_adopts_its_rendered_toml(tmp_path: Path) -> None:
    """A Gemini command is transformed to TOML; adopt compares that render (#4360)."""
    pkg_dir = tmp_path / "pkg"
    source = pkg_dir / ".apm" / "prompts" / "cmd.prompt.md"
    source.parent.mkdir(parents=True)
    source.write_text(
        "---\ndescription: cmd\ninput: [x]\n---\n# Cmd $ARGUMENTS\n", encoding="utf-8"
    )
    target = tmp_path / ".gemini" / "commands" / "cmd.toml"
    target.parent.mkdir(parents=True)
    target.write_text(
        CommandIntegrator._gemini_command_text(source), encoding="utf-8", newline="\n"
    )

    result = CommandIntegrator().integrate_commands_for_target(
        KNOWN_TARGETS["gemini"],
        _make_package_info(pkg_dir),
        tmp_path,
        force=False,
        managed_files=None,
    )

    assert result.files_adopted == 1
    assert result.files_integrated == 0
    assert target.read_text(encoding="utf-8") == CommandIntegrator._gemini_command_text(source)


class TestCommandFilesDeployLfOnEveryPlatform:
    """Command files deploy LF everywhere, so a reinstall adopts them (#4468).

    ``_crlf_text_open`` gives text-mode writes Windows newline translation on any
    OS; only a writer that leaves newlines to the platform is affected by it.
    """

    @staticmethod
    def _crlf_text_open(file, mode="r", *args, **kwargs):
        if "w" in mode and "b" not in mode and kwargs.get("newline") is None:
            kwargs["newline"] = "\r\n"
        return open(file, mode, *args, **kwargs)

    @staticmethod
    def _deploy(root: Path, target_name: str) -> tuple[Path, PackageInfo]:
        pkg_dir = root / "pkg"
        prompts_src = pkg_dir / ".apm" / "prompts"
        prompts_src.mkdir(parents=True)
        (prompts_src / "cmd.prompt.md").write_bytes(
            b"---\ndescription: cmd\n---\n# Cmd\n\nRun it.\n"
        )
        pkg_info = _make_package_info(pkg_dir)
        (root / KNOWN_TARGETS[target_name].root_dir).mkdir(parents=True)
        result = CommandIntegrator().integrate_commands_for_target(
            KNOWN_TARGETS[target_name], pkg_info, root, force=False, managed_files=None
        )
        assert result.files_integrated == 1
        (target,) = result.target_paths
        return target, pkg_info

    @pytest.mark.parametrize("target_name", ["claude", "cursor"])
    def test_deployed_command_is_lf_and_a_reinstall_adopts_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_name: str
    ) -> None:
        reference, _ = self._deploy(tmp_path / "reference", target_name)
        lf_render = reference.read_bytes().replace(b"\r\n", b"\n")

        from apm_cli.integration import command_integrator

        monkeypatch.setattr(command_integrator, "open", self._crlf_text_open, raising=False)
        root = tmp_path / "project"
        target, pkg_info = self._deploy(root, target_name)
        deployed = target.read_bytes()
        assert b"\r\n" not in deployed
        assert deployed == lf_render

        again = CommandIntegrator().integrate_commands_for_target(
            KNOWN_TARGETS[target_name], pkg_info, root, force=False, managed_files=None
        )
        assert again.files_adopted == 1
        assert again.files_integrated == 0
        assert target.read_bytes() == deployed
