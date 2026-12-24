"""Install's carry-forward drops a stale claim only when the evidence disproves it (#5865).

The decision is ``DeploymentEvidence.drops``, active only on the explicit view
``dropping_disproved_claims(targets)`` that install's cleanup loops pass. A claim is
dropped (file kept, one notice, not retained) only when the receipts were read
without error and none names the file, it is not a kept value, and the locked
render ran without it. Every other case keeps today's retention.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
from apm_cli.integration.cleanup_support import refusal_reason
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.diagnostics import DiagnosticCollector

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-file-level-deploy-sync-cleanup")]

_PATH = ".github/instructions/notes.instructions.md"
_TARGETS = [KNOWN_TARGETS["copilot"]]  # the install renders copilot, which governs .github/
_NOTICE = (
    f"Dropped lock claim for {_PATH}: APM did not write it; the file is kept. "
    "Delete it if you no longer need it."
)


def _evidence(root: Path, render_dir: Path, case: str) -> DeploymentEvidence:
    user = root / _PATH
    receipts = {}
    if case == "receipt-differs":
        receipts = {user.resolve().as_posix(): "sha256:" + "0" * 64}
    # The lock row's hash: the user's bytes (a forged row), else other bytes
    # (a deployed file the user edited since the row was written).
    recorded = "sha256:" + "1" * 64 if case == "edited-since-recorded" else compute_file_hash(user)
    return DeploymentEvidence(
        deploy_root=root,
        receipts=receipts,
        recorded_hashes={_PATH: frozenset({recorded})},
        render=None if case == "render-unavailable" else (lambda _owner: render_dir),
        kept=(_PATH,) if case == "kept-value" else (),
        receipts_readable=case != "receipts-unreadable",
    )


@pytest.mark.parametrize(
    ("case", "view", "dropped"),
    [
        ("disproved", True, True),
        ("disproved", False, False),
        ("receipts-unreadable", True, False),
        ("render-unavailable", True, False),
        ("receipt-differs", True, False),
        ("kept-value", True, False),
        ("edited-since-recorded", True, False),
    ],
)
def test_only_a_disproved_claim_leaves_the_lock(
    tmp_path: Path, case: str, view: bool, dropped: bool
) -> None:
    root = tmp_path / "project"
    user = root / _PATH
    user.parent.mkdir(parents=True)
    user.write_text("---\napplyTo: '**'\n---\n# My own notes\n", encoding="utf-8")
    before = user.read_bytes()
    render_dir = tmp_path / "render"
    (render_dir / ".github" / "instructions").mkdir(parents=True)
    evidence = _evidence(root, render_dir, case)
    diagnostics = DiagnosticCollector()

    result = remove_stale_deployed_files(
        [_PATH],
        root,
        dep_key="owner/pkg",
        targets=None,
        diagnostics=diagnostics,
        evidence=evidence.dropping_disproved_claims(_TARGETS) if view else evidence,
        recorded_hashes={_PATH: compute_file_hash(user)},
        receipt_retirements=[],
    )

    messages = [d.message for d in diagnostics._diagnostics]
    assert user.read_bytes() == before
    assert result.deleted == []
    assert (result.disproved == [_PATH]) is dropped
    assert (_PATH in result.retained) is not dropped
    assert messages.count(_NOTICE) == (1 if dropped else 0), messages
    assert not evidence._drops_disproved_claims, "the view never switches the shared evidence"


@pytest.mark.parametrize(("rendered_owners", "dropped"), [(("a", "b"), True), (("a",), False)])
def test_a_shared_claim_needs_every_owners_render(
    tmp_path: Path, rendered_owners: tuple[str, ...], dropped: bool
) -> None:
    """Without the whole locked render, each owner of the claim must render it out."""
    root = tmp_path / "project"
    user = root / _PATH
    user.parent.mkdir(parents=True)
    user.write_text("---\napplyTo: '**'\n---\n# Shared\n", encoding="utf-8")
    render_dir = tmp_path / "render"
    render_dir.mkdir()
    evidence = DeploymentEvidence(
        deploy_root=root,
        receipts={},
        render=lambda owner: render_dir if owner in rendered_owners else None,
        owners={_PATH: ("a", "b")},
        default_owners={_PATH: ("a", "b")},
        kept=(),
    )
    diagnostics = DiagnosticCollector()

    result = remove_stale_deployed_files(
        [_PATH],
        root,
        dep_key="a",
        targets=None,
        diagnostics=diagnostics,
        evidence=evidence.dropping_disproved_claims(_TARGETS),
        recorded_hashes={_PATH: compute_file_hash(user)},
        receipt_retirements=[],
    )

    assert user.read_text(encoding="utf-8").endswith("# Shared\n")
    assert (result.disproved == [_PATH]) is dropped
    assert (_PATH in result.retained) is not dropped


_MEMBER = ".github/skills/notes/SKILL.md"


@pytest.mark.parametrize(
    ("directory_owner_render", "dropped"),
    [("lacks-path", True), ("has-path", False), ("unavailable", False)],
)
def test_a_member_claim_needs_its_skill_directory_owners_render(
    tmp_path: Path, directory_owner_render: str, dropped: bool
) -> None:
    """Without the whole locked render, an enclosing skill directory's owner counts too."""
    root = tmp_path / "project"
    user = root / _MEMBER
    user.parent.mkdir(parents=True)
    user.write_text("# My own skill\n", encoding="utf-8")
    lacks = tmp_path / "render-a"
    lacks.mkdir()
    has = tmp_path / "render-b"
    (has / _MEMBER).parent.mkdir(parents=True)
    (has / _MEMBER).write_text("# Rendered\n", encoding="utf-8")
    renders = {
        "a": lacks,
        "b": {"lacks-path": lacks, "has-path": has, "unavailable": None}[directory_owner_render],
    }
    evidence = DeploymentEvidence(
        deploy_root=root,
        receipts={},
        render=lambda owner: renders.get(owner) if owner is not None else None,
        owners={_MEMBER: ("a",), ".github/skills/notes": ("b",)},
        default_owners={_MEMBER: ("a",)},
        kept=(),
    )

    result = remove_stale_deployed_files(
        [_MEMBER],
        root,
        dep_key="a",
        targets=None,
        diagnostics=DiagnosticCollector(),
        evidence=evidence.dropping_disproved_claims(_TARGETS),
        recorded_hashes={_MEMBER: compute_file_hash(user)},
        receipt_retirements=[],
    )

    assert user.read_text(encoding="utf-8") == "# My own skill\n"
    assert (result.disproved == [_MEMBER]) is dropped
    assert (_MEMBER in result.retained) is not dropped


@pytest.mark.parametrize(("other_hash", "dropped"), [(False, True), (True, False)])
def test_conflicting_recorded_hashes_keep_the_claim(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], other_hash: bool, dropped: bool
) -> None:
    """Owners that record different hashes for the path cannot disprove it (req-lk-024)."""
    root = tmp_path / "project"
    user = root / _PATH
    user.parent.mkdir(parents=True)
    user.write_text("---\napplyTo: '**'\n---\n# Shared\n", encoding="utf-8")
    before = user.read_bytes()
    render_dir = tmp_path / "render"
    render_dir.mkdir()
    recorded = {compute_file_hash(user)}
    if other_hash:
        recorded.add("sha256:" + "2" * 64)
    evidence = DeploymentEvidence(
        deploy_root=root,
        receipts={},
        recorded_hashes={_PATH: frozenset(recorded)},
        render=lambda _owner: render_dir,
        kept=(),
    )

    diagnostics = DiagnosticCollector()

    result = remove_stale_deployed_files(
        [_PATH],
        root,
        dep_key="a",
        targets=None,
        diagnostics=diagnostics,
        evidence=evidence.dropping_disproved_claims(_TARGETS),
        recorded_hashes={_PATH: compute_file_hash(user)},
        receipt_retirements=[],
    )
    diagnostics.render_summary()
    printed = " ".join("".join(capsys.readouterr()).split())

    assert user.read_bytes() == before
    assert printed.count(f"Dropped lock claim for {_PATH}") == (1 if dropped else 0), printed
    assert (result.disproved == [_PATH]) is dropped
    assert (_PATH in result.retained) is not dropped


def test_a_disproved_member_does_not_hold_its_stale_skill_directory(tmp_path: Path) -> None:
    """A disproved member is user content: the directory claim goes, the member is named once."""
    skill = ".github/skills/notes"
    root = tmp_path / "project"
    user = root / _MEMBER
    user.parent.mkdir(parents=True)
    user.write_text("# My own skill\n", encoding="utf-8")
    before = user.read_bytes()
    render_dir = tmp_path / "render"
    render_dir.mkdir()
    evidence = DeploymentEvidence(
        deploy_root=root,
        receipts={},
        recorded_hashes={_MEMBER: frozenset({compute_file_hash(user)})},
        render=lambda _owner: render_dir,
        kept=(),
    )
    diagnostics = DiagnosticCollector()

    result = remove_stale_deployed_files(
        [skill, _MEMBER],
        root,
        dep_key="owner/gone",
        targets=None,
        diagnostics=diagnostics,
        evidence=evidence.dropping_disproved_claims(_TARGETS),
        recorded_hashes={_MEMBER: compute_file_hash(user)},
        failed_path_retained=False,  # orphan cleanup, as install passes it
        receipt_retirements=[],
    )

    messages = [d.message for d in diagnostics._diagnostics]
    # ownership.preserve_unowned: only APM's lock claims leave; the directory and
    # the user's bytes stay exactly as they were.
    assert (root / skill).is_dir()
    assert user.read_bytes() == before
    assert result.deleted == [] and result.deleted_directories == []
    assert result.disproved == [_MEMBER]
    assert skill in result.released, (result.released, result.skipped_unmanaged)
    assert skill not in result.skipped_unmanaged
    assert skill not in result.retained and _MEMBER not in result.retained
    assert sum(_MEMBER in message for message in messages) == 1, messages


def test_two_owners_of_one_disproved_path_name_it_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each orphaned owner drops its claim, but the path is named once per install."""
    root = tmp_path / "project"
    user = root / _PATH
    user.parent.mkdir(parents=True)
    user.write_text("---\napplyTo: '**'\n---\n# Shared\n", encoding="utf-8")
    before = user.read_bytes()
    render_dir = tmp_path / "render"
    render_dir.mkdir()
    evidence = DeploymentEvidence(
        deploy_root=root,
        receipts={},
        recorded_hashes={_PATH: frozenset({compute_file_hash(user)})},
        render=lambda _owner: render_dir,
        kept=(),
    ).dropping_disproved_claims(_TARGETS)
    diagnostics = DiagnosticCollector()

    results = [
        remove_stale_deployed_files(
            [_PATH],
            root,
            dep_key=dep_key,
            targets=None,
            diagnostics=diagnostics,
            evidence=evidence,
            recorded_hashes={_PATH: compute_file_hash(user)},
            receipt_retirements=[],
        )
        for dep_key in ("owner/a", "owner/b")
    ]

    diagnostics.render_summary()
    printed = " ".join("".join(capsys.readouterr()).split())

    assert user.read_bytes() == before
    assert all(result.disproved == [_PATH] for result in results)
    assert printed.count(f"Dropped lock claim for {_PATH}") == 1, printed


def test_a_released_skill_directory_leaves_no_apm_file_unclaimed(tmp_path: Path) -> None:
    """Before releasing the directory, its render-proven APM members are removed (#5865)."""
    skill = ".github/skills/notes"
    sibling = f"{skill}/helper.md"
    root = tmp_path / "project"
    user = root / _MEMBER
    user.parent.mkdir(parents=True)
    user.write_text("# My own skill\n", encoding="utf-8")
    before = user.read_bytes()
    (root / sibling).write_text("# Deployed helper\n", encoding="utf-8")
    render_dir = tmp_path / "render"
    (render_dir / sibling).parent.mkdir(parents=True)
    (render_dir / sibling).write_text("# Deployed helper\n", encoding="utf-8")
    evidence = DeploymentEvidence(
        deploy_root=root,
        receipts={},
        recorded_hashes={_MEMBER: frozenset({compute_file_hash(user)})},
        render=lambda _owner: render_dir,
        kept=(),
    )

    result = remove_stale_deployed_files(
        [skill, _MEMBER],
        root,
        dep_key="owner/gone",
        targets=None,
        diagnostics=DiagnosticCollector(),
        evidence=evidence.dropping_disproved_claims(_TARGETS),
        recorded_hashes={_MEMBER: compute_file_hash(user)},
        failed_path_retained=False,  # orphan cleanup, as install passes it
        receipt_retirements=[],
    )

    # The user's member stays byte-identical; APM's proven sibling is gone, so a
    # released directory leaves nothing APM deployed on disk without a claim.
    assert user.read_bytes() == before
    assert not (root / sibling).exists()
    assert (root / skill).is_dir()
    assert skill in result.released, (result.released, result.skipped_unmanaged)
    assert skill not in result.retained and _MEMBER not in result.retained


@pytest.mark.parametrize("recorded_is_disk", [True, False])
def test_recorded_bytes_that_differ_from_the_render_are_never_called_edited(
    tmp_path: Path, recorded_is_disk: bool
) -> None:
    """A hook file equal to its lock hash but not today's render is named for what it is."""
    hook = ".github/hooks/hookpkg-hooks.json"
    root = tmp_path / "project"
    user = root / hook
    user.parent.mkdir(parents=True)
    user.write_text('{"version":1,"hooks":{"preToolUse":[{"bash":"./a.sh"}]}}', encoding="utf-8")
    before = user.read_bytes()
    render_dir = tmp_path / "render"
    (render_dir / ".github" / "hooks").mkdir(parents=True)
    (render_dir / hook).write_text('{"version":1,"hooks":{}}', encoding="utf-8")
    recorded = compute_file_hash(user) if recorded_is_disk else "sha256:" + "1" * 64
    evidence = DeploymentEvidence(
        deploy_root=root,
        receipts={},
        recorded_hashes={hook: frozenset({recorded})},
        render=lambda _owner: render_dir,
        kept=(),
    )
    diagnostics = DiagnosticCollector()

    remove_stale_deployed_files(
        [hook],
        root,
        dep_key="test/hookpkg",
        targets=None,
        diagnostics=diagnostics,
        evidence=evidence,
        recorded_hashes={hook: recorded},
        receipt_retirements=[],
    )

    messages = [d.message for d in diagnostics._diagnostics]
    assert user.read_bytes() == before
    recorded_line = (
        f"Kept {hook}: it is the file APM recorded, but not what this version of APM would "
        f"write, and any hook in it still runs. If you do not want it to run, delete {hook}."
    )
    assert (recorded_line in messages) is recorded_is_disk, messages
    assert any("edited since APM deployed it" in m for m in messages) is not recorded_is_disk
    # The uninstall refusal row reads the same verdict.
    assert refusal_reason(evidence.verdict(hook, user)) == (
        "it is the file APM recorded, but not what this version of APM would write"
        if recorded_is_disk
        else "edited since APM deployed it"
    )
