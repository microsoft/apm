"""Remediation catalog entries for the lockfile and deployed state.

Part of the single remediation owner, ``core/remediation.py``: that module
imports this one where the block stood and re-exports every name, so the
catalog order and every ``remediation.NAME`` are unchanged. Import these names
from ``apm_cli.core.remediation``, never from here.
"""

from __future__ import annotations

from .remediation import _entry

# -- Lockfile and deployed state (apm audit, apm install) --------------------

# The one SSH key remedy: it loads the key, so running it converges (#7307 B5).
SSH_KEY_REMEDY = (
    "Verify that the key is available to SSH. For a passphrase-protected key, "
    "unlock it before running APM (for example, with 'ssh-add <key-file>'). "
    "In CI, load a dedicated deploy key non-interactively, or switch the "
    "dependency to token-backed HTTPS. APM does not open an interactive "
    "passphrase prompt during clone."
)

LOCKFILE_MISSING = _entry("lockfile-missing", "apm install", "generate apm.lock.yaml")
DEPLOYED_FILES_MISSING = _entry(
    "deployed-files-missing", "apm install", "restore the missing deployed files"
)
ORPHANED_PACKAGES = _entry(
    "orphaned-packages", "apm install", "remove packages apm.yml no longer declares"
)
RESYNC_DEPLOYED = _entry("drift-resync", "apm install", "re-sync deployed files with the lockfile")
# apm audit's ref-consistency: a newly declared dependency locks on install; a
# rewritten identity re-resolves everything (#7471).
REF_MISMATCH_INSTALL = _entry("ref-mismatch-install", "apm install", "update lockfile")
REF_MISMATCH_UPDATE = _entry("ref-mismatch-update", "apm update", "update lockfile")
TEAM_TARGETS_DECLARE = _entry(  # apm.yml targets: undeclared, or a --target outside (#5955)
    "team-targets-declare", "apm targets add <harness>", "record the team's harnesses in apm.yml"
)
# Sharing a harness converges only once the lock records it: install, then commit both.
TEAM_HARNESS_SHARE = _entry(
    "team-harness-share",
    "apm targets add {harnesses}",
    "record the team's harnesses in apm.yml",
    then="run 'apm install' and commit apm.yml and apm.lock.yaml",
    project_only=True,  # sharing with a team is a project step
)
# User scope has no team to declare: the run's own selection must hold the enforced one.
USER_TARGETS_SELECT = _entry(
    "user-targets-select", "apm install -g --target <harness>", "select the enforced harness"
)
# Outside git, an auto-detected compile renders more than the policy allows (#7520).
COMPILE_TARGETS_ALLOWED = _entry(
    "compile-targets-allowed",
    "apm compile --target <harness>",
    "compile only the targets the policy allows",
)
LOCK_MIRROR_REWRITE = _entry("lock-mirror", "apm install", "rewrite the lockfile mirror")
# With CI set, plain `apm install` is frozen and never rewrites the mirror (#5549).
LOCK_MIRROR_REWRITE_FROZEN = _entry(
    "lock-mirror-frozen",
    "apm install --no-frozen",
    "rewrite the lockfile mirror",
    then="commit apm.lock.yaml",
)
# At user scope (an audit run in APM_HOME) the rewrite is the user installation's (#6609).
LOCK_MIRROR_REWRITE_GLOBAL = _entry(
    "lock-mirror-global", "apm install --global", "rewrite the lockfile mirror"
)
LOCK_MIRROR_REWRITE_FROZEN_GLOBAL = _entry(
    "lock-mirror-frozen-global", "apm install --global --no-frozen", "rewrite the lockfile mirror"
)
# A locked local dependency whose parent is missing, so cleanup fails closed (#6553).
LOCKFILE_LOCAL_UNRESOLVED = _entry(
    "lockfile-local-unresolved", "apm install", "re-resolve the lockfile's local dependencies"
)
# A file an older apm rendered in a shape this release retired (#6382).
STALE_RENDER_REFRESH = _entry(
    "stale-render-refresh", "apm install", "render it in the current shape"
)
# Adopt the current shape where a frozen install keeps a stale render (#6382).
STALE_RENDER_ADOPT = _entry(
    "stale-render-adopt",
    "apm install --no-frozen",
    "render it in the current shape",
    then="commit the result",
)
# A hook entry no locked or declared dependency accounts for, which install keeps (#6260).
KEPT_HOOK_ENTRY_REMOVE = _entry(
    "kept-hook-entry-remove",
    "apm install",
    "retire its record",
    before="remove that hook entry from {config} by hand",
)
KEPT_HOOK_ENTRIES_REMOVE = _entry(
    "kept-hook-entries-remove",
    "apm install",
    "retire their records",
    before="remove those {count} hook entries from {config} by hand",
)
# The next install restored the apm.yml a killed ``apm install <package>`` left (#5454).
# The record's own retry: it repeats the killed command's scope options (--global,
# --root DIR), never the reader's (#7721).
INTERRUPTED_ADD_RETRY = _entry(
    "interrupted-add-retry", "apm install {packages}", "add it again", project_only=True
)
# ... and the apm.yml a killed migrating ``apm update`` left (#5676).
INTERRUPTED_UPDATE_RETRY = _entry(
    "interrupted-update-retry", "apm update", "apply it again", project_only=True
)
# ... or kept it because it changed after the kill.
INTERRUPTED_ADD_KEPT = _entry("interrupted-add-kept", "apm install", "lock what apm.yml declares")
# ... or could not be restored because its source directory is gone.
INTERRUPTED_ADD_ORPHANED = _entry("interrupted-add-orphaned", "apm install", "continue")
# ... or is still pending for another source that shares the --root workspace.
INTERRUPTED_ADD_PENDING = _entry(
    "interrupted-add-pending",
    "apm install",
    "restore that apm.yml first",
    before="change to {source}",
)
CLAUDE_MARKETPLACE_TRUST = _entry(
    "claude-marketplace-trust",
    "apm install",
    "list the project's marketplace for Claude Code",
    before="open the folder in Claude and accept the trust prompt",
)
CLAUDE_SHARED_MARKETPLACE = _entry(
    "claude-shared-marketplace",
    "apm install",
    "have Claude Code resolve the marketplace from this checkout",
    before="{remove}",
)
RESYNC_UNRECORDED = _entry(
    "drift-unrecorded",
    "apm install",
    "record the deployed files in apm.lock.yaml",
    then="commit apm.lock.yaml to restore content-integrity coverage",
)
# An edited managed file is restored without destroying the edit (RA-044): the
# same move-aside step as the Kept line, never a delete.
RESTORE_EDITED = _entry(
    "drift-restore-edited",
    "apm install",
    "restore the locked content",
    before="move {subject} aside",
)
# One local package directory locked under two keys after the #5418 re-key.
LOCAL_IDENTITY_DUPLICATE = _entry(
    "local-identity-duplicate",
    "apm install",
    "record the package once",
    before="remove the duplicate entry from apm.yml",
)
# An apm_modules copy a rolled-back #5418 re-key could not move back.
LOCAL_SLOT_RESTORE = _entry(
    "local-slot-restore",
    "apm install",
    "rebuild apm_modules",
    before="close programs using it",
)
# A managed file install kept because it may hold local edits (#4360, #4504).
# Never 'apm install --force': it also deploys despite critical findings (RA-008).
KEPT_FILE_RESTORE = _entry("kept-file-restore", "apm install", "restore it", before="move it aside")
# A managed config entry (an LSP server) install kept the same way (#4626).
KEPT_ENTRY_RESTORE = _entry(
    "kept-entry-restore", "apm install", "restore it", before="remove the entry"
)
# A skill copy a --target-narrowed install kept stale in an inactive target (#4692).
KEPT_SKILL_REFRESH = _entry("kept-skill-refresh", "apm install --target {targets}", "refresh it")
# Files an APM before 0.37 rendered, kept as committed by a frozen replay (#4398).
LEGACY_RENDER_MIGRATE = _entry(
    "legacy-render-migrate",
    "apm install",
    "re-render them for this version",
)
RESTORE_BUNDLE_EDITED = _entry(
    "drift-restore-bundle-edited",
    "apm install <bundle-path>",
    "reinstall the bundle that deployed them",
    before="move {subject} aside",
    then="commit the result",
)
RESYNC_AFTER_UNMANAGED_CONFLICT = _entry(
    "drift-resync-after-conflict",
    "apm install",
    "re-sync the other findings",
    before="resolve the ownership conflicts",
)
HOOK_RETIREMENTS_NOT_PREVIEWED = _entry(
    "dry-run-hook-retirements-not-previewed",
    "apm install",
    "apply it and see the hook entries it retires",
)
