"""Remediation catalog entries for lockfile and deployed state, install and policy (W4).

Part of the single remediation owner, ``core/remediation.py``: that module
imports this one at its end and re-exports every name, so every
``remediation.NAME`` is unchanged. Import these names from
``apm_cli.core.remediation``, never from here.
"""

from __future__ import annotations

from .remediation import Remediation, _entry

# -- Lockfile and deployed state (apm audit, apm install) --------------------

# The one SSH key remedy: it loads the key, so running it converges (#7307 B5).
SSH_KEY_REMEDY = (
    "Verify that the key is available to SSH. For a passphrase-protected key, "
    "unlock it before running APM (for example, with 'ssh-add <key-file>'). "
    "In CI, load a dedicated deploy key non-interactively, or switch the "
    "dependency to token-backed HTTPS. APM does not open an interactive "
    "passphrase prompt during clone."
)
# Files a local bundle deployed are restored only by reinstalling that bundle (#3994),
# and APM records no install arguments for a bundle: the step names the command the
# user ran, never a command that cannot restore the file or a placeholder (#7522).
BUNDLE_EDITS_RESTORE = (
    "move the edited bundle files aside, then rerun the install command you used for "
    "that bundle to restore them (APM keeps no record of the bundle's path)"
)

LOCKFILE_MISSING = _entry("lockfile-missing", "apm install", "generate apm.lock.yaml")
DEPLOYED_FILES_MISSING = _entry(
    "deployed-files-missing", "apm install", "restore the missing deployed files"
)
ORPHANED_PACKAGES = _entry(
    "orphaned-packages", "apm install", "remove packages apm.yml no longer declares"
)
RESYNC_DEPLOYED = _entry("drift-resync", "apm install", "re-sync deployed files with the lockfile")
# A named pipe, socket or device at a path install reads or writes (#7554).
DEPLOYED_PATH_NOT_REGULAR = _entry(
    "deployed-path-not-regular",
    "apm install",
    "finish the install",
    before="move it aside",
)
# The same, where links in the package lead to it: moved aside, it leaves them dangling (#7554).
LINKED_FILE_NOT_REGULAR = _entry(
    "linked-file-not-regular",
    "apm install",
    "finish the install",
    before="replace {path} with a regular file",
)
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


# -- install/policy (W4) -------------------------------------------------------
# -- W4 frozen-policy --
# Advice printed by policy/ and install/{service,integrity,errors,local_edits}.py
# and install/phases/content_hash_stream.py. Keep W4 frozen-policy additions here.
# With CI set, plain `apm install` is frozen again, so frozen remedies name --no-frozen (#5549).
_KEEP_SCOPE = "keeping --root DIR or --global if specified"
FROZEN_LOCK_STATE_DRIFT = _entry(
    "frozen-lock-state-drift",
    "apm install --no-frozen",
    f"resolve and update apm.lock.yaml ({_KEEP_SCOPE})",
)
FROZEN_SELECTIONS_CHANGED = _entry(
    "frozen-selections-changed",
    "apm install --no-frozen",
    f"record the resolved dependency selections ({_KEEP_SCOPE})",
    then="commit apm.lock.yaml",
)
DEPENDENCY_SELECTION_CHANGED = _entry(
    "dependency-selection-changed",
    "apm install",
    "record the resolved selection",
    then="commit apm.lock.yaml",
)
FROZEN_OPERATION_REJECTED = _entry(
    "frozen-operation-rejected",
    "apm install --no-frozen",
    "refresh apm.lock.yaml",
    before="update apm.yml first",
    then="retry the frozen install",
)
FROZEN_LOCAL_CONTENT_CHANGED = _entry(
    "frozen-local-content-changed",
    "apm install --no-frozen",
    "accept and record the local content change",
)
# A frozen install meets a special file in a local package's source: moved aside or
# replaced, it leaves content the same frozen check refuses again (#7554).
FROZEN_LOCAL_SPECIAL_FILE = _entry(
    "frozen-local-special-file",
    "apm install",
    "finish the install",
    before="restore the locked local content",
)
FROZEN_TARGET_DROPPED = _entry(
    "frozen-target-dropped",
    "apm install --no-frozen",
    f"retire the dropped target and update apm.lock.yaml ({_KEEP_SCOPE})",
    then="commit apm.lock.yaml",
)
FROZEN_VCS_METADATA_DEPLOYED = _entry(
    "frozen-vcs-metadata-deployed",
    "apm install --no-frozen",
    "remove the deployed .git metadata and update apm.lock.yaml",
    then="commit apm.lock.yaml",
)
FROZEN_RENDERING_CHANGED = _entry(
    "frozen-rendering-changed",
    "apm install --no-frozen",
    f"adopt the new rendering ({_KEEP_SCOPE})",
    then="commit the result",
)
FROZEN_LOCKFILE_WITHHELD = _entry(
    "frozen-lockfile-withheld",
    "apm install --no-frozen",
    f"record what this install deployed in apm.lock.yaml ({_KEEP_SCOPE})",
    then="commit the deployed files and apm.lock.yaml",
)
# Printed after FROZEN_LOCKFILE_WITHHELD by the --frozen unrecorded-deployment refusal
# and audit's lockfile-records-deployments check (#7678). Not a catalog entry: the
# hash-drift tip reuses FROZEN_LOCKFILE_WITHHELD without it. It names no command, so it
# holds at project, --root and -g scope alike (#7365).
FROZEN_LOCKFILE_STILL_REPORTED = (
    "If these paths are still reported after that, move them aside "
    "(for a skill, its whole folder) and run that install again."
)
LOCAL_EDITS_EXPORT = _entry(
    "local-edits-export", "apm export-patch", "export the local edits as upstream patches"
)
RENDERING_CHANGED = _entry(
    "rendering-changed",
    "apm install",
    "adopt the new rendering",
    then="commit the result",
)
CONTENT_HASH_UNVERIFIED = _entry(
    "content-hash-unverified",
    "apm install",
    "record verified content hashes in apm.lock.yaml",
    before="reinstall {package} so its bytes are verified",
)
DEPLOYMENT_OWNERSHIP_MISSING = _entry(
    "deployment-ownership-missing", "apm install", "record the missing deployment ownership"
)
MANAGED_PATHS_UNRESOLVED = _entry(
    "managed-paths-unresolved", "apm install", "restore the unsafe or unresolved managed paths"
)
LOCAL_DEPENDENCY_GRAPH_CORRUPT = _entry(
    "local-dependency-graph-corrupt",
    "apm install",
    "regenerate the local dependency graph in apm.lock.yaml",
)
DRIFT_CACHE_UNPOPULATED = _entry(
    "drift-cache-unpopulated", "apm install", "populate the install cache drift replay reads"
)
BUNDLE_HOOKS_UNADMITTED = _entry(
    "bundle-hooks-unadmitted",
    "apm install",
    "retire the unadmitted bundle hooks and canvas extensions",
)
BUNDLE_HOOKS_APPROVED = _entry(
    "bundle-hooks-approved",
    "apm install <bundle>",
    "redeploy the bundle with its approved executables",
    before="approve the bundle",
)
REQUIRED_PACKAGE_UNLOCKED = _entry(
    "required-package-unlocked",
    "apm install",
    "record the required packages in the lockfile",
)
UNMANAGED_FILE_TRACK = _entry("unmanaged-file-track", "apm install <ref>", "track a flagged file")
CONTENT_HASHES_MISSING = _entry(
    "content-hashes-missing", "apm install", "regenerate the missing content hashes"
)
# {packages}: the apm.yml entries that bring in the denied dependencies;
# {subject}: "the dependency" or "the N dependencies" (#4570).
DEPENDENCY_NOT_ALLOWED = _entry(
    "dependency-not-allowed",
    "apm uninstall {packages}",
    "remove {subject} outside the org allow list",
)
FROZEN_HOOK_PINS_STALE = _entry(
    "frozen-hook-pins-stale",
    "apm install --no-frozen",
    "retire the hooks their approval no longer admits",
    then="commit apm.yml and apm.lock.yaml",
)
# The way out of an org-enforced fail-closed block; never advertise a bypass.
# {source} binds to " (<source>)" when discovery named the source it tried, else "".
POLICY_FETCH_FAILURE_BLOCKED = _entry(
    "policy-fetch-failure-blocked",
    "apm policy status",
    "check that the org policy source{source} is reachable",
    then="retry, or ask your org admin",
)
# A -g command with only APM_POLICY_SOURCE set: user scope reads the config key (#3703).
USER_POLICY_SOURCE_UNSET = _entry(
    "user-policy-source-unset",
    "apm config set policy-source <file-or-https-url>",
    "enforce an org policy on user-scope (-g) commands",
)
# apm compile while org policy denies an installed dependency (its content
# would be rendered into agent context).
COMPILE_DEPENDENCY_DENIED = _entry(
    "compile-dependency-denied",
    "apm install",
    "drop the denied package's installed content",
    before="remove or replace the blocked dependencies in apm.yml",
    then="re-run apm compile ('apm policy status' shows the active policy)",
)
# apm run / apm preview reading a prompt from a package the org policy denies.
RUN_DEPENDENCY_DENIED = _entry(
    "run-dependency-denied",
    "apm install",
    "drop the denied package's installed content",
    before="remove or replace the blocked dependency in apm.yml",
    then="run another prompt ('apm policy status' shows the active policy)",
)
FROZEN_KEPT_ADOPTED = _entry(
    "frozen-kept-adopted",
    "apm install --frozen",
    "retry the frozen install",
    before="delete or move it aside if it is not yours to keep",
)
FROZEN_KEPT_EDITED = _entry(
    "frozen-kept-edited",
    "apm install --frozen",
    "retry the frozen install",
    before="move it aside",
)
FROZEN_KEPT_UNREMOVABLE = _entry(
    "frozen-kept-unremovable",
    "apm install --frozen",
    "retry the frozen install",
    before="delete it",
)
NATIVE_MCP_OWNERSHIP_UNRECORDED = _entry(
    "native-mcp-ownership-unrecorded",
    "apm install",
    "record the native MCP entries' ownership in apm.lock.yaml",
    before="make each entry match its declaration or remove it",
)
SHARED_MCP_ENTRY_MISSING = _entry(
    "shared-mcp-entry-missing",
    "apm install",
    "write each missing MCP entry to the shared user-wide config again",
)
SHARED_MCP_CONFIG_UNUSABLE = _entry(
    "shared-mcp-config-unusable",
    "apm install",
    "write this project's MCP entries to the shared user-wide config again",
    before="fix or remove the unreadable shared MCP config",
)
NATIVE_MCP_ENTRY_EDITED = _entry(
    "native-mcp-entry-edited",
    "apm install",
    "write each removed MCP entry again as APM recorded it",
    before="undo your edit to each entry or remove the entry",
)
KEPT_MCP_CLAIM_STALE = _entry("kept-mcp-claim-stale", "apm install", "update apm.lock.yaml")
MCP_ROW_UNCLAIMED = _entry("mcp-row-unclaimed", "apm install", "rewrite apm.lock.yaml")
# The user-scope step an MCP skip notice prints (#6673); the call site binds the
# command with its flags (mcp_env_reference.user_scope_remedy owns which shape).
MCP_USER_SCOPE_INSTALL = _entry(
    "mcp-user-scope-install", "apm install -g {flags}", "install it at user scope"
)
MCP_USER_SCOPE_DECLARED = _entry(
    "mcp-user-scope-declared",
    "apm install -g --target {target}",
    "install it at user scope",
    before="copy the server's declaration under dependencies.mcp into {manifest}",
)
KEPT_MCP_ENTRY_UNPROVEN = _entry(
    "kept-mcp-entry-unproven",
    "apm install",
    "confirm no kept MCP entry remains",
    # Only the branch that converges: re-declaring collides with the kept entry (#4864 G1).
    before="remove each from its file",
)
KEPT_MCP_ENTRIES = _entry(
    "kept-mcp-entries",
    "apm install",
    "forget the record of each kept MCP entry",
    before=(
        "remove each kept entry you no longer use, or declare its server or target its "
        "runtime again"
    ),
)
WITHHELD_HOOK_FILE_UNRECORDED = _entry(
    "withheld-hook-file-unrecorded",
    "apm audit --ci",
    "confirm no unrecorded file remains at a withheld package's hook path",
    before="delete each named file you did not write yourself",
)
WITHHELD_HOOK_ENTRY_UNRECORDED = _entry(
    "withheld-hook-entry-unrecorded",
    "apm audit --ci",
    "confirm no unattributed entry matching a withheld package's hook remains",
    before="remove each named hook entry you did not add yourself",
)
WITHHELD_HOOK_PATHS_UNCHECKED = _entry(
    "withheld-hook-paths-unchecked",
    "apm audit --ci",
    "check the withheld package's hook paths again",
    before="fix the reported read error or directory location",
)
FROZEN_EXEC_DECISIONS_STALE = _entry(
    "frozen-exec-decisions-stale",
    "apm install --no-frozen",
    f"record the executables decisions the gate makes now ({_KEEP_SCOPE})",
    then="commit apm.lock.yaml",
)
# -- end W4 frozen-policy --
# -- W4 drift-trust --
# Advice printed by install/ drift replay, audit replay, cache pins, executable
# gates, local bundles, native plugin admission, install/mcp and install/helpers.
REPLACEMENT_SOURCES_UNRECORDED = _entry(
    "replacement-sources-unrecorded",
    "apm install",
    "record the selected sources in apm.lock.yaml",
)
USER_PACKAGE_COPIES_STALE = _entry(
    "user-package-copies-stale",
    "apm install --global",
    "refresh the user-scope package copies from apm.lock.yaml",
)
USER_PACKAGE_MATERIALIZATION_MISSING = _entry(
    "user-package-materialization-missing",
    "apm install --global",
    "restore the user-scope package materialization",
)
REMOTE_DEPENDENCY_UNPINNED = _entry(
    "remote-dependency-unpinned",
    "apm install",
    "record its resolved commit in apm.lock.yaml",
    before="pin the dependency to a commit, tag, or specific branch HEAD",
)
REPLAY_CACHE_MISSING = _entry(
    "replay-cache-missing", "apm install", "populate the apm_modules cache"
)
REPLAY_CACHE_STALE = _entry(
    "replay-cache-stale", "apm install", "refresh the apm_modules cache to the locked commit"
)
REPLAY_CACHE_CONTENT_STALE = _entry(
    "replay-cache-content-stale",
    "apm install",
    "refresh the apm_modules cache to the locked content",
)
CACHED_CHECKOUT_TAMPERED = _entry(
    "cached-checkout-tampered",
    "apm install",
    "rebuild the cached copy from the locked commit",
)
HOOKS_UNAPPROVED = _entry("hooks-unapproved", "apm approve {package}", "approve its hooks")
BIN_EXECUTABLES_UNAPPROVED = _entry(
    "bin-executables-unapproved",
    "apm approve {package}",
    "approve its bin/ executables",
)
BIN_EXECUTABLES_UNTRUSTED = _entry(
    "bin-executables-untrusted",
    "apm install --trust-bin {package}",
    "deploy its bin/ executables",
)
BIN_EXECUTABLES_NOT_RETRUSTED = _entry(
    "bin-executables-not-retrusted",
    "apm install --trust-bin {package}",
    "restore its bin/ executables",
)
ABSENCE_UNCONFIRMED = _entry(
    "absence-unconfirmed",
    "apm install",
    "confirm the absence and release its ownership",
    before="check the path permissions",
)
AGENT_SOURCE_SYMLINKED = _entry(
    "agent-source-symlinked",
    "apm install",
    "deploy the agent sources",
    before="use real files and directories in .apm/agents/ (or real *.agent.md files at "
    "the package root)",
)
CLAUDE_PLUGIN_CACHE_INVALID = _entry(
    "claude-plugin-cache-invalid",
    "apm deps clean --yes",
    "remove every cached dependency",
    then="retry",
)
BUNDLE_INSTRUCTIONS_STAGED = _entry(
    "bundle-instructions-staged",
    "apm compile",
    "merge the staged instructions into AGENTS.md / GEMINI.md / equivalent",
)
# An edited bundle hook config a trust revocation moved aside (#5667): restore,
# never auto-restore and never delete.
BUNDLE_HOOK_CONFIG_RESTORE = _entry(
    "bundle-hook-config-restore",
    "apm install <bundle>",
    "redeploy its hooks",
    before="approve the bundle again",
    then="copy your edits back from {aside}",
)
BUNDLE_HOOKS_RETIRED = _entry(
    "bundle-hooks-retired",
    "apm install <bundle>",
    "redeploy its hooks",
    before="approve the bundle",
)
LOCAL_BUNDLE_EXECUTABLES_UNAPPROVED = _entry(
    "local-bundle-executables-unapproved",
    "apm approve {key}",
    "approve this exact local bundle's {exec_type}",
    then="rerun '{install}'",
)
LOCAL_BUNDLE_EXECUTABLES_DENIED = _entry(
    "local-bundle-executables-denied",
    "apm approve {key}",
    "lift your deny of this exact local bundle's {exec_type}",
    then="rerun '{install}'",
)
MCP_UPDATE_FLAG = _entry("mcp-update-flag", "apm update", "update MCP entries")
MCP_REGISTRY_URL_INVALID = _entry(
    "mcp-registry-url-invalid",
    "apm config unset mcp-registry-url",
    "drop the invalid configured registry URL",
    then="retry",
)
AGENT_PLUGIN_EXECUTABLES_UNAPPROVED = _entry(
    "agent-plugin-executables-unapproved",
    "apm approve {package}",
    "trust its executables for GitHub Copilot registration",
)
NATIVE_PLUGIN_HASH_MISSING = _entry(
    "native-plugin-hash-missing", "apm install", "regenerate its integrity baseline"
)
NATIVE_PLUGIN_CACHE_DIFFERS = _entry(
    "native-plugin-cache-differs", "apm install", "restore the package"
)
LOCAL_BUNDLE_EXECUTABLES_PARKED = _entry(
    "local-bundle-executables-parked",
    "apm approve --pending",
    "list the approval key of each parked local bundle executable",
    then="add it under executables.allow and reinstall the bundle",
)
# -- end W4 drift-trust --
# -- W4 phases-targets --
# Advice printed by install/phases, install/presentation and the install
# target, staging and source helpers.
SECURITY_FINDINGS_REVIEW = _entry(
    "security-findings-review",
    "apm audit",
    "review the critical findings, then drop or replace the dependency or contact its author",
)
CODEX_ADMISSION_STALE = _entry(
    "codex-admission-stale",
    "apm install",
    "admit the Codex native plugins again",
    before="review the executables approval",
)
CODEX_NATIVE_LOOSE_FILES = _entry(
    "codex-native-loose-files",
    "apm install -g --target codex",
    "register the Codex native plugin",
    before="preserve or relocate your edits and resolve the cleanup conflicts",
)
ROOT_CONTEXT_COMPILE = _entry("root-context-compile", "apm compile", "update {outputs}")
USER_ROOT_CONTEXT_COMPILE = _entry(
    "user-root-context-compile", "apm compile -g", "update root context files for {targets}"
)
# compile -g writes only declared targets (#2772): {change} adds or respells one (#6572).
USER_ROOT_CONTEXT_DECLARE = _entry("user-root-context-declare", "apm compile -g", "update root context files for {targets}", before="{change} in {manifest}")  # fmt: skip
EXECUTABLES_PARKED = _entry(
    "executables-parked",
    "apm approve {package}",
    "trust its executables",
    then="run 'apm install' to deploy them",
)
LOCAL_PACKAGE_PATH_MISSING = _entry(
    "local-package-path-missing",
    "apm install",
    "materialize the local package",
    before="restore the source or correct the dependency path",
)
LOCAL_PACKAGE_UNREADABLE = _entry(
    "local-package-unreadable",
    "apm install",
    "materialize the local package",
    before="check the source permissions and symlink target",
)
LOCAL_PACKAGE_CONTENT_INVALID = _entry(
    "local-package-content-invalid",
    "apm install",
    "materialize the local package",
    before="use UTF-8 Markdown with valid YAML frontmatter",
)
REPLACEMENT_RULES_PARTIAL_INSTALL = _entry(
    "replacement-rules-partial-install",
    "apm install",
    "apply the complete replacement table (a partial install with package selectors cannot)",
)
COWORK_SKILLS_DIR_REQUIRED = _entry(
    "cowork-skills-dir-required",
    "apm config set copilot-cowork-skills-dir <path>",
    "point APM at the Cowork skills directory",
)
COWORK_TARGET_USER_SCOPE = _entry(
    "cowork-target-user-scope",
    "apm install --target copilot-cowork --global",
    "deploy to Copilot Cowork at user scope",
)
COWORK_PERSONAL_USER_SCOPE = _entry(
    "cowork-personal-user-scope",
    "apm install --target copilot-cowork --global --only=apm",
    "deploy its skills to Copilot Cowork at user scope",
)
COWORK_PERSONAL_PACKAGE = _entry(
    "cowork-personal-package",
    "apm install <package> --target copilot-cowork --global --only=apm",
    "deploy a package your user manifest does not hold yet",
)
AGENT_SOURCE_UNREADABLE = _entry(
    "agent-source-unreadable",
    "apm install",
    "deploy the agent",
    before="fix the file permissions",
)
AGENT_SOURCE_NOT_UTF8 = _entry(
    "agent-source-not-utf8",
    "apm install",
    "deploy the agent",
    before="re-save it as UTF-8",
)
AGENT_SOURCE_ASSET_SKIPPED = _entry(
    "agent-source-asset-skipped",
    "apm install",
    "deploy the agents without skipping the asset",
    before="move the asset to a supported package surface or inline the content",
)
CASING_MIGRATION_SOURCE_MISSING = _entry(
    "casing-migration-source-missing", "apm install", "materialize the package again"
)
CLAUDE_NATIVE_SWITCH_LOOSE_HOOKS = _entry(
    "claude-native-switch-loose-hooks",
    "apm uninstall --global {package}",
    "remove the loose hook deployment",
    then="run 'apm install --global {package}' to activate it as a native Claude plugin",
)
CLAUDE_NATIVE_SWITCH_LOOSE_HOOKS_PROJECT = _entry(
    "claude-native-switch-loose-hooks-project",
    "apm uninstall {package}",
    "remove the loose hook deployment",
    then="run 'apm install {package}' to activate it as a native plugin",
)


def claude_native_switch_loose_hooks(*, user_scope: bool) -> Remediation:
    """The loose-hooks switch remedy for the scope the install runs at."""
    return (
        CLAUDE_NATIVE_SWITCH_LOOSE_HOOKS if user_scope else CLAUDE_NATIVE_SWITCH_LOOSE_HOOKS_PROJECT
    )


SKILL_PATH_MIGRATION_CONFLICT = _entry(
    "skill-path-migration-conflict",
    "apm install",
    "migrate the skills to .agents/skills/",
    before="remove the conflicting file(s)",
)
SKILL_PATH_MIGRATION_LEGACY = _entry(
    "skill-path-migration-legacy",
    "apm install --legacy-skill-paths",
    "keep per-client skill paths",
)
# Integrity refusals only restore: never a lock edit or a whole-lock move-aside.
CONTENT_HASH_CACHE_CLEAN = _entry(
    "content-hash-cache-clean",
    "apm cache clean --yes",
    "discard the cached package copies",
    then="retry",
)
# The refusal cannot tell a changed copy from a changed lock, so it offers a
# restore path for each; the lock is restored whole, never edited (#4385).
CONTENT_HASH_LOCK_RESTORE = _entry(
    "content-hash-lock-restore",
    "apm install",
    "verify the dependency against the committed lockfile",
    before="restore {lockfile} from version control (for example 'git checkout -- {lockfile}')",
)
# A package holding a nested package (its own subfolder, #7330) is fetched again
# only with the nested one, so its folder is removed whole before the install.
CONTENT_HASH_NESTED_COPY = _entry(
    "content-hash-nested-copy",
    "apm install",
    "fetch it and the package nested in it again",
    before="remove {package_dir}",
)
CONTENT_HASH_LOCK_RESTORE_GLOBAL = _entry(
    "content-hash-lock-restore-global",
    "apm install -g",
    "verify the dependency against the saved lockfile",
    before="restore {lockfile} from your backup",
)
MATERIALIZED_MANIFEST_INVALID = _entry(
    "materialized-manifest-invalid",
    "apm install",
    "materialize the dependency again",
    before="restore valid dependency metadata",
)
SEALED_IMAGE_CHANGED = _entry(
    "sealed-image-changed",
    "apm install",
    "reinstall the plugin from its source",
)
HOOK_RECONCILE_INCOMPLETE = _entry(
    "hook-reconcile-incomplete", "apm install", "finish reconciling these hook configs"
)
HOOKS_SKIPPED_UNAPPROVED = _entry(
    "hooks-skipped-unapproved",
    "apm approve {package}",
    "approve its hooks",
    then="run 'apm install' to deploy them",
)
CANVAS_SKIPPED_UNAPPROVED = _entry(
    "canvas-skipped-unapproved",
    "apm approve {package}",
    "approve its canvas extensions",
    then="run 'apm install' to deploy them",
)
REPOSITORY_NOT_FOUND = _entry(
    "repository-not-found", "apm uninstall {package}", "remove it from apm.yml"
)
LOCAL_BUNDLE_UPDATE = _entry(
    "local-bundle-update", "apm install <newer-bundle-file>", "update a bundle"
)
# A packed bundle's plugin-root MCP server installs whole only as a declared
# local dependency (#6823); the bundle route refuses instead of writing the
# unresolved placeholder. {steps} extracts an archive when needed and declares
# the folder in the scope manifest.
PACKED_BUNDLE_PLUGIN_ROOT_MCP = _entry(
    "packed-bundle-plugin-root-mcp",
    "apm install --target claude",
    "install the plugin whole, including MCP server {servers}",
    before="{steps}",
)
# A local bundle is not in apm.yml, so it is uninstalled apart from packages (#3700).
LOCAL_BUNDLE_UNINSTALL_APART = _entry(
    "local-bundle-uninstall-apart",
    "apm uninstall <bundle>",
    "remove a local bundle's hooks",
    then="uninstall the other packages in a separate command",
)
LOCAL_BUNDLE_UNINSTALL_BY_NAME = _entry(
    "local-bundle-uninstall-by-name",
    "apm uninstall <installed-name>",
    "remove one installed local bundle's hooks",
)
# A bundle path whose slot another bundle now holds (#7243, #7261): uninstall it by name.
LOCAL_BUNDLE_UNINSTALL_SLOT = _entry(
    "local-bundle-uninstall-slot",
    "apm uninstall {name}",
    "uninstall the bundle installed as '{name}' instead",
)
# The name step when a bundle-shaped ./<name> would be selected as a path first (#7277).
LOCAL_BUNDLE_UNINSTALL_SLOT_MOVE = _entry(
    "local-bundle-uninstall-slot-move",
    "apm uninstall {name}",
    "uninstall the bundle installed as '{name}' instead",
    before="rename or move ./{name}",
)
# The same step when the slot's source is known but no longer on disk: it names the
# bundle the step removes.
LOCAL_BUNDLE_UNINSTALL_SLOT_FROM = _entry(
    "local-bundle-uninstall-slot-from",
    "apm uninstall {name}",
    "uninstall the bundle installed as '{name}' (from {source}) instead",
)
NATIVE_PLUGIN_UPDATE_HELD = _entry(
    "native-plugin-update-held", "apm install", "update it", before="drop --target"
)
# A FIFO, socket or device in an installed package copy is never read (#6397).
PACKAGE_FILE_NOT_REGULAR = _entry(
    "package-file-not-regular", "apm install", "finish the install", before="remove it"
)
# A personal harness kept files APM cannot prove it wrote (#7712): the way past them for
# that harness alone, never 'apm targets add' (it changes the team's targets) and never
# --force (it also deploys despite critical findings, RA-008). {aside} names each skill
# folder (a skill installs only into a folder APM owns); {flags} repeats the install's
# '--legacy-skill-paths' and '--root DIR', so the command deploys where it kept them.
PERSONAL_KEPT_REPLACE = _entry(
    "personal-kept-replace",
    "apm install --target {harness}{flags}",
    "replace {them} with the package's copy for {harness} only",
    before="move {aside} aside",
    project_only=True,  # a personal harness is a project overlay
)
# The kept-file notice names this many files and folders; --verbose lists every one.
_KEPT_SHOWN = 5


def _kept_list(items: list[str]) -> str:
    more = len(items) - _KEPT_SHOWN
    return ", ".join(items[:_KEPT_SHOWN] + [f"and {more} more (--verbose lists them)"] * (more > 0))


def personal_kept_notice(
    harness: str, entries: list[tuple[str, str | None]], *, team: str, legacy: bool = False
) -> tuple[str, list[str]]:
    """The one line for personal *harness* withheld over files APM did not write, and the
    ``--verbose`` lines listing every file and folder that line shortens (#7712).

    *entries* pairs each kept path with its skill folder (``None`` outside a skill). Under
    ``apm install --root DIR`` the install runs in DIR, so the folders and the command
    name DIR; *legacy* is the install's ``--legacy-skill-paths``.
    """
    from pathlib import Path

    from apm_cli.core.remediation import bound_root_word
    from apm_cli.core.scope import get_source_root_override

    root = Path.cwd() if get_source_root_override() is not None else None
    files = sorted({path for path, _ in entries})
    aside = sorted({f"{folder.rstrip('/')}/" if folder else path for path, folder in entries})
    if root is not None:
        aside = [(root / a).as_posix() + ("/" if a.endswith("/") else "") for a in aside]
    flags = " --legacy-skill-paths" if legacy else ""
    # The redirect's bound word: one that survives the shell, or a placeholder and its step.
    flags += f" --root {bound_root_word()}" if root is not None and bound_root_word() else ""
    way = PERSONAL_KEPT_REPLACE.bind(
        harness=harness,
        them="it" if len(aside) == 1 else "them",
        aside=_kept_list(aside),
        flags=flags,
    )
    if len(files) == 1:
        kept = f"{files[0]} already exists and APM did not write it, so it is kept"
    else:
        kept = f"{len(files)} files already exist and APM did not write them, so they are kept: {_kept_list(files)}"
    details = [f"    kept: {path}" for path in files] if len(files) > _KEPT_SHOWN else []
    details += [f"    move aside: {path}" for path in aside] if len(aside) > _KEPT_SHOWN else []
    return f"Not deploying your {harness}: {kept}. {way.sentence()} {team}", details


# A local bundle install refused for flags it does not take: the same line without them (#7538).
LOCAL_BUNDLE_WITHOUT_FLAGS = _entry(
    "local-bundle-without-flags", "apm install {args}", "install the bundle without {flags}"
)
# -- end W4 phases-targets --
# -- end install/policy (W4) ---------------------------------------------------
