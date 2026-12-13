# L1 (B): fresh local plugin apply -- design v2 (architect + AUD conditions folded) (#5838)

Status: design, pre-build. Branch base: car 2 head 692756c0 (cars 1+2 on #5877 9785023a).
Evidence: oracle C 6270e2da, install-g-14 paired 0.400 Linux / 0.371 macOS (runs 49040385830 /
49040402575), deployed tree + lockfile equal; cars 1+2 alone reach 0.893 (run 49056365977).

## 1. Shape (everything else falls through to run_install_pipeline, before any write)

Serves `apm install -g <paths>` only when ALL hold:
- POSIX (os.name != "nt"); user scope; not --dry-run, --frozen, --update/--refresh, --force,
  --lockfile-only, skill subset, --mcp; exactly the named only_packages, each a LOCAL path
  dependency that is NEW (no lock row, no apm_modules image, no destination skill dir).
- Each source is a plain legacy Claude plugin, skills-only (`_plain_legacy_plugin`,
  `_skills_only`), its manifest names itself, and its strict scan models it
  (`local_image_build._modelled`: regular, singly-linked, no VCS metadata).
- One effective target, resolved by the target owner; no org policy present (policy gate owner
  returns no policy); ContentScanner finds nothing critical; validator verdict valid with no
  warnings; no MCP/LSP/hooks declared; no lifecycle scripts.
Decline = return None before the first write; the caller runs the full pipeline unchanged.

## 2. Owners called (no re-implementation; each row is a durable decision)

| Decision | Existing owner called |
|---|---|
| Install entry + transaction, rollback | install/service.py `_run_pipeline` dispatch; `transaction.transactional_pipeline` wraps the fast path exactly as it wraps run_install_pipeline (same InstallTransaction, same deploy journal) |
| Policy | install/phases/policy_gate.run (as install/fast_output.run_policy_gate does) |
| Targets / scope | core/target_detection.resolve_effective_target_decision + TargetProfile registry |
| Local source admission | install/phases/local_content.read_local_package_source |
| Image bytes, digests, seal | install/local_image_build.build_image_from_source (strict one-read scan) + local_plugin_image._seal_fresh_image + utils/sealed_files |
| Normalization synthesis | deps/plugin_parser.expected_skills_only_normalization (text core of synthesize_apm_yml_from_plugin) |
| Validation verdict | models/validation.validate_apm_package gains `tree=` (the sealed in-memory tree); same rule functions, same messages |
| Hidden-character scan | security/gate SecurityGate verdict over ContentScanner.scan_text, once per UTF-8 member |
| Deployed writes | integration/write_seam + integration/fresh_tree.build_fresh_directory (dir created under a temp sibling, one rename, journaled before write, sealed with written digests) |
| Image writes | same FreshTree primitive under apm_modules/_local (one rename per image) |
| Deploy store blobs + records | cache/deploy_store.stage/commit_staged; install/phases/lockfile_deploy_records.stage_deployed_path + stage_package_records |
| Lock rows + ledger | deps/lockfile LockedDependency/LockFile.write; core/deployment_ledger DeploymentLedgerCodec for deployment rows |
| Receipt | core/deployment_ledger DeploymentMaterializationSession.record + flush |
| Normalized-image stamp | install/local_plugin_image.stamp_normalized_image (last) |
| Output | the install logger + install/diff_apply.capture_body (same lines as the full run) |
| Lockfile shape (arch 1) | install/phases/lockfile.py LockfileBuilder (or a pure row function extracted from it, from_installed_packages / content-hash stream / promotion / orphan owner) + install/source_helpers.record_package_digests; never the LockedDependency constructor directly |
| Where each skill lands (arch 2) | install/package_resolution.effective_dependency_selection, install/target_filter.resolve_effective_package_targets, integration/skill_discovery.discover_skills, integration/skill_layout.resolve_skill_layout, integration/targets.skills_deploy_path, install/deployment_plan.prepare_package_deployment (DeployableSourcePlan); FreshTree only executes that plan |
| Commit order (arch 3) | install/commit_gate.check_before_deploy then check_before_lockfile; core/deployment_ledger bind_committed_claims after the lockfile commit; install/deployed_paths.deployed_path_entry for receipt keys; install/outcome.py; in pipeline.py order |
| Link rewriting (AUD D1) | integration/base_integrator.init_link_resolver once per run + the skill markdown renderer; link-crossing cell pins it |
| Global manifest (AUD D5) | the manifest owner that writes ~/.apm/apm.yml today (unchanged CLI step); the differential compares its bytes |

## 3. The one duplicated authority and how it is fenced

It duplicates the INSTALL ORCHESTRATION (phase order) for this shape only. Precedent: the locked
fast path (install/fast_entry.py -> install/diff_apply.py) in owner record
`install-entry-routing`. Fence:
- Owner record `install-entry-routing` gains the exception text and selector
  `src/apm_cli/install/local_plugin_apply.py`.
- New static guard rule (arch 4, AUD D7): a CLOSED IMPORT ALLOWLIST for local_plugin_apply.py
  (only the owner modules in s2); a ban on write-family names (open, os.open/write/mkdir/rename/
  replace/unlink, shutil.*, rmtree) and on the LockedDependency( constructor; REQUIRED SNIPPETS
  (check_before_deploy(, check_before_lockfile(, LockfileBuilder, bind_committed_claims(,
  session.flush(), journal_deploy_writes(); a REVERSE-IMPORT check (only install/service.py
  imports it); registration in COMMIT_SITES / FLUSH_SITES. One MutationCase per clause. Frozen inventory row in
  tests/unit/scripts/test_architecture_runner.py; sorted MutationCase in
  tests/integration/test_architecture_owner_rule_mutations.py (a mutant that writes a file
  directly, and one that imports the module from commands/, both turn the guard red).
- Engagement counter `calls.local_image_fast_path` (counted by the perf calls table).

## 4. Safety (AUD rulings 2, 6, 7, 8, 9, 10, 11)

- dir-fd: FreshTree builds each new directory from a held parent fd under a sibling temp name
  (O_CREAT|O_EXCL|O_NOFOLLOW files, short-write check), ONE rename per fresh dir with a no-replace
  check; EEXIST/ENOTEMPTY or any link on the path -> decline before writes, or raise and roll back
  after (the journal recorded the directory first, rollback removes it whole).
- Seal: every deployed byte is the one-read verified buffer; readers take served bytes.
- Rollback: InstallTransaction deploy journal (on-disk, replayable after SIGKILL); stale temp
  siblings swept by the next run (cell).
- Records, receipt, lock rows: real owners, real fields (body, policy fingerprint).
- Policy and targets decided by their owners BEFORE any write.

## 5. Cells (permanent CI differential, on every PR touching src/apm_cli/install/**)

- Differential: same inputs through fast path and through the full pipeline (fast path declined
  by a test-only seam that forces the decline), byte-equal deployed tree, apm_modules image,
  lockfile, receipt, deploy-store records, stdout, exit code; journeys: install-g-14 world,
  1 plugin, CRLF/non-ASCII, exec bit, read-only source.
- S93 input mutation, one cell per input the fast path reads (each must fall through or yield the
  full path's bytes): plugin.json name/version/components, skills/ tree add/remove/edit, a link,
  a hard link, .git, an existing lock row, an existing image, an existing skill dir, a user file
  in the skills root, org policy present, a second target, MCP declared, lifecycle script.
- Engagement: calls.local_image_fast_path == 14 on install-g-14; 0 on every fall-through cell.
- AUD cells: racing-writer parent swap, crash at file N (SIGKILL) then converge, pre-existing
  wrong blob, link-crossing, malformed-plugin corpus byte-identical errors/warnings/exit.

## 5b. Added cells (conditions)

- Differential with a POPULATED v3 and v4 user lock; one cell per target profile and one for
  --legacy-skill-paths (all must fall through or match the full path byte for byte).
- Malformed corpus through validate_apm_package in path mode AND tree= mode, identical results.
- AUD D2/D3/D6/D8/D9: openat fd chain O_DIRECTORY|O_NOFOLLOW per component (a link anywhere ->
  decline before writes); directory renames via renameat2 RENAME_NOREPLACE / renamex_np
  RENAME_EXCL, ENOTEMPTY -> raise and roll back; rollback via held fds; a created dir swapped for a
  link + SIGKILL then the sweep removes only the temp sibling; a decline-before-write cell per
  decline reason; declines ordered cheap-first; a DECLINED-journey bench row (one plugin declares a
  hook) within +5% of base, else hand the sealed buffers to the full path.

## Build status (04:30)

Build step 1 e0a0557b (car 2 branch): fast path engaged; local differential vs #5877 head equal
on skills tree, apm_modules image, lockfile bytes, deploy-store records and receipt (installation
ids normalized); stdout differs (no per-package Resolving lines, no targets-phase warning, no
user-scope local block). Not yet owner-faithful on arch 1-3 (lock rows via
LockedDependency.from_dependency_ref, skill destinations from the shape, commit order implicit),
validator in path mode over the published image, guard and differential not built.

## 6. Budget and plan

New module install/local_plugin_apply.py (~250 lines) + validation tree= (~60) + guard (~60) +
cells. service.py net 0 lines (1000 budget). Bench at 05:00 vs #5877; kill 06:00 if < 2x on
Linux AND macOS.
