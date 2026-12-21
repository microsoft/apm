"""Architecture guard for read-only bundle lockfile resolution."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.inventory import build_inventory
from scripts.architecture_linter.registry import load_registry
from scripts.architecture_linter.runner import registered_rules, run_selected_rules

pytestmark = pytest.mark.component

ROOT = Path(__file__).resolve().parents[2]
RULE_ID = "contracts-tooling-lockfile-read"
OWNER = "src/apm_cli/deps/lockfile.py"
# #4067 registered the lock-row lookup beside the lockfile owner.
LOOKUP = "src/apm_cli/deps/lockfile_lookup.py"
# The 0.39.3 length-cap extraction moved lockfile helpers beside the owner.
SUPPORT = "src/apm_cli/deps/lockfile_support.py"
# #5619 registered the regular-file lockfile reader beside the lockfile owner.
REGULAR = "src/apm_cli/deps/lockfile_regular.py"
# #5838 keeps one snapshot of each read lockfile version beside the owner.
READ_MEMO = "src/apm_cli/deps/lockfile_read_memo.py"
# #7443: every bundle format reads the lock it packs from through one reader.
PACK_LOCK = "src/apm_cli/bundle/pack_lock.py"


def test_bundle_lockfile_reads_have_one_registered_owner() -> None:
    """The registry and executable rule agree on the read-only path owner."""
    registry = load_registry(
        ROOT / ".apm/architecture/owners",
        build_inventory(ROOT).files,
    )
    owner = next(entry for entry in registry.owners if entry.id == "read-only-lockfile-path")
    rule = next(entry for entry in registered_rules() if entry.id == RULE_ID)

    report = run_selected_rules(ROOT, (RULE_ID,))

    assert owner.selectors == (OWNER, LOOKUP, SUPPORT, REGULAR, READ_MEMO, PACK_LOCK)
    assert RULE_ID in owner.guards
    assert rule.guard_ids == (RULE_ID,)
    assert report.failures == ()
    assert report.violations == ()


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Trailing newline pins the read-only resolver clause; the migration
        # guard repeats it mid-line and must not satisfy the rule.
        ("and not new_path.is_symlink()\n", "and True\n"),
        ("legacy_path.exists() or legacy_path.is_symlink()", "legacy_path.exists()"),
        ("not path.exists() and not path.is_symlink()", "not path.exists()"),
    ],
)
def test_lockfile_owner_preserves_present_symlink_metadata(before: str, after: str) -> None:
    source = (ROOT / OWNER).read_text(encoding="utf-8")
    assert source.count(before) == 1
    report = run_selected_rules(
        ROOT, (RULE_ID,), source_overrides={OWNER: source.replace(before, after)}
    )
    assert report.failures == ()
    assert any(v.rule_id == RULE_ID for v in report.violations)


def test_lockfile_read_rule_rejects_disabled_read_only_guard() -> None:
    """The registered rule catches a migration restored under read-only mode."""
    source = (ROOT / OWNER).read_text(encoding="utf-8")
    mutated = source.replace("    if read_only:\n", "    if False and read_only:\n", 1)
    assert mutated != source

    report = run_selected_rules(
        ROOT,
        (RULE_ID,),
        source_overrides={OWNER: mutated},
    )

    assert report.failures == ()
    assert any(violation.rule_id == RULE_ID for violation in report.violations)


def test_lockfile_read_rule_rejects_installed_path_fallback_duplication() -> None:
    """The installed-path reader cannot bypass and re-derive the owner."""
    source = (ROOT / OWNER).read_text(encoding="utf-8")
    delegated = "lockfile_path = resolve_lockfile_path_for_read(project_root, read_only=True)"
    duplicated = """lockfile_path = get_lockfile_path(project_root)
            if not lockfile_path.exists():
                legacy_path = project_root / LEGACY_LOCKFILE_NAME
                if legacy_path.exists():
                    lockfile_path = legacy_path"""
    mutated = source.replace(delegated, duplicated, 1)
    assert mutated != source

    report = run_selected_rules(
        ROOT,
        (RULE_ID,),
        source_overrides={OWNER: mutated},
    )

    assert report.failures == ()
    assert any(violation.rule_id == RULE_ID for violation in report.violations)


def test_lockfile_read_rule_accepts_reformatted_consumer_call() -> None:
    """AST routing survives a harmless multiline formatter change."""
    consumer = PACK_LOCK
    source = (ROOT / consumer).read_text(encoding="utf-8")
    one_line = "resolve_lockfile_path_for_read(project_root, read_only=dry_run)"
    multiline = """resolve_lockfile_path_for_read(
        project_root,
        read_only=dry_run,
    )"""
    mutated = source.replace(one_line, multiline, 1)
    assert mutated != source

    report = run_selected_rules(
        ROOT,
        (RULE_ID,),
        source_overrides={consumer: mutated},
    )

    assert report.failures == ()
    assert report.violations == ()


@pytest.mark.parametrize(
    "consumer",
    ["src/apm_cli/commands/outdated.py", "src/apm_cli/commands/lock.py"],
)
@pytest.mark.parametrize(
    "replacement",
    [
        "get_lockfile_path(project_root)",
        "resolve_lockfile_path_for_read(project_root, read_only=False)",
    ],
)
def test_commands_cannot_bypass_read_only_lockfile_owner(consumer: str, replacement: str) -> None:
    """Reject a parallel fallback or migration restored in the reporting command."""
    source = (ROOT / consumer).read_text(encoding="utf-8")
    mutated = source.replace(
        "resolve_lockfile_path_for_read(project_root, read_only=True)", replacement, 1
    )
    assert mutated != source

    report = run_selected_rules(ROOT, (RULE_ID,), source_overrides={consumer: mutated})

    assert report.failures == ()
    assert any(v.rule_id == RULE_ID and v.path == consumer for v in report.violations)


@pytest.mark.parametrize(
    "replacement",
    ["LockFile.from_yaml(lockfile_path.read_text(encoding='utf-8'))", "None"],
)
def test_export_cannot_bypass_canonical_lockfile_loading(replacement: str) -> None:
    """Export must not sidestep the loader's conflict diagnosis."""
    consumer = "src/apm_cli/commands/lock.py"
    source = (ROOT / consumer).read_text(encoding="utf-8")
    mutated = source.replace("LockFile.read(lockfile_path)", replacement, 1)
    assert mutated != source

    report = run_selected_rules(ROOT, (RULE_ID,), source_overrides={consumer: mutated})

    assert report.failures == ()
    assert any(v.rule_id == RULE_ID and v.path == consumer for v in report.violations)
