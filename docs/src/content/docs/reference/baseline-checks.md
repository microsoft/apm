---
title: Baseline CI checks
description: Reference list of every check that apm audit --ci runs against a project, with failure conditions, exit-code impact, and remediation.
sidebar:
  order: 7
---

`apm audit --ci` runs a fixed set of baseline checks against the project on
disk. Baseline checks are always on -- they need no `apm-policy.yml`. With
policy discovery active, the org policy contributes additional checks on
top (see [`apm policy`](../cli/policy/) and the
[policy schema](../policy-schema/)).

This page documents the baseline set defined in
`src/apm_cli/policy/ci_checks.py`. For the command surface, see
[`apm audit`](../cli/audit/). For the CI wiring, see
[Enforce in CI](../../enterprise/enforce-in-ci/).

## Exit-code contract

| Outcome | Exit code |
|---|---|
| All baseline checks pass (and any policy + drift checks pass) | `0` |
| Any baseline, policy, or drift check fails | `1` |
| Usage error, such as `--policy` with `--no-policy` | `2` |

`--no-fail-fast` runs every check before exiting; the default stops at the
first failure to skip expensive I/O.

## At a glance

| ID | Severity | Source | Always on? |
|---|---|---|---|
| `manifest-parse` | block | `ci_checks.py` | only when `apm.yml` cannot be parsed |
| `manifest-missing` | block in `--ci`, advisory otherwise | `ci_checks.py` | only when `apm.yml` is absent |
| `removed-mcp-placeholders` | block | `ci_checks_support.py` | only when an `apm.yml` MCP server uses a `<VAR>` placeholder |
| `lockfile-exists` | block | `ci_checks.py` | yes |
| `ref-consistency` | block | `ci_checks.py` | yes |
| `deployment-ledger-owners` | block | `ci_checks.py` | yes |
| `lockfile-mirror-consistent` | block | `lock_mirror_check.py` | yes |
| `lockfile-records-deployments` | block | `lock_completeness_check.py` | only when it fails |
| `deployed-files-present` | block | `ci_checks.py` | yes |
| `exec-status-current` | block | `ci_checks.py` | yes |
| `no-orphaned-packages` | block | `ci_checks.py` | yes |
| `lockfile-targets-current` | block | `ci_checks.py` | yes |
| `skill-subset-consistency` | block | `ci_checks.py` | yes |
| `config-consistency` | block | `ci_checks.py` | yes |
| `native-mcp-ownership` | block | `ci_checks.py` | yes |
| `native-mcp-drift` | block | `ci_checks.py` | only when a recorded self-defined native MCP entry was edited |
| `kept-mcp-entries` | block | `ci_checks.py` | only when install kept an MCP entry it no longer deploys |
| `shared-mcp-entries` | warn | `shared_mcp_audit.py` | only when an entry this project's install wrote or adopted on this machine in a shared user-wide MCP config is missing there, or that config cannot be read |
| `content-integrity` | block | `ci_checks.py` | yes |
| `local-bundle-hooks` | block | `ci_checks.py` | yes |
| `hook-approval-pins` | block | `ci_checks.py` | yes |
| `includes-consent` | advisory | `ci_checks.py` | yes (advisory; promotable by policy) |
| `drift` | block | `_check_drift` in `ci_checks.py`, invoked from `commands/audit.py` | yes, unless `--no-drift` |
| `agents-md-current` | block (`apm audit --ci` only) | `compilation/agents_md_check.py` | only when a team target reads `AGENTS.md`; fails when the APM-owned content (a generated file or its managed section) differs from what `apm compile` writes; a hand-written `AGENTS.md` is never judged; when the root `AGENTS.md` holds a single-file compile (`apm compile --single-agents`), the finding names `compilation: {strategy: single-file}` in `apm.yml` instead of `apm compile`, unless the org policy enforces another strategy; cost: one dry-run compile, two when it fails |

Policy checks (`dependency-allowlist`, `dependency-denylist`,
`required-packages`, `required-packages-deployed`,
`required-package-version`, `transitive-depth`, and others in
`policy/policy_checks.py`) only run when an `apm-policy.yml` is resolved
through discovery or `--policy`. They are out of scope for this page; see
the [policy schema](../policy-schema/).

## Baseline checks

### `manifest-parse`

- **What it verifies.** That `apm.yml`, if present, is valid YAML and a valid APM manifest.
- **Fails when.** The file exists but cannot be parsed (`yaml.YAMLError`, `ValueError`, or `OSError`).
- **Effect.** Skips every other check and exits `1`. With `removed-mcp-placeholders`, it is one of the two checks that run before the lockfile gate.
- **Remediation.** Fix the YAML syntax error reported in the message and re-run.

### `removed-mcp-placeholders`

- **What it verifies.** That no MCP server in `apm.yml` uses the `<VAR>` placeholder syntax removed in v1.0.0, in `env`, `headers`, `args` or `url`.
- **Fails when.** A server still uses it. The message is the one `apm install` refuses with, for example `MCP server 'srv' in apm.yml uses '<TOKEN>' in env.TOK; <VAR> placeholders were removed in v1.0.0. Write '${TOKEN}' instead.`
- **Effect.** Runs before the lockfile gate, as `apm install` refuses before it reads the lockfile.
- **Remediation.** Write `${VAR}` instead of `<VAR>`, then run `apm install`.

### `manifest-missing`

- **What it verifies.** That the current directory holds the `apm.yml` to audit. APM does not search parent directories.
- **Fails when.** In `--ci` mode, `apm.yml` is absent: from a subdirectory or a wrong checkout path the gate would otherwise pass without auditing anything. Without `--ci` it is an advisory warning, shown only when `.apm/`, `apm.lock.yaml` or `apm.lock` suggests a deleted manifest.
- **Remediation.** Run `apm audit --ci` from the project root that contains `apm.yml`, or restore the deleted manifest. In your home directory, where `apm install -g` keeps user-scope state, the finding says `apm audit` checks a project and does not cover user-scope installs.

### `lockfile-exists`

- **What it verifies.** That `apm.lock.yaml` is present whenever the project has APM, MCP or LSP dependencies (including `devDependencies`), or whenever an existing lockfile records local content under the synthesized self-entry. With none declared, `apm install` writes no lockfile, and both this check and `apm install --frozen` accept its absence.
- **Fails when.** `apm.yml` declares dependencies (production or dev) but no lockfile is on disk.
- **Effect.** Subsequent checks are skipped (the lockfile is required input).
- **Remediation.** Run `apm install` to generate `apm.lock.yaml` and commit it.

### `ref-consistency`

- **What it verifies.** That every dependency's `reference` in `apm.yml` (both `dependencies.apm` and `devDependencies.apm`) matches the `resolved_ref` recorded in the lockfile.
- **Fails when.** A manifest ref differs from the lockfile entry, or the manifest declares a dependency that is missing from the lockfile.
- **Marketplace declarations.** Object-form `name` + `marketplace` entries match
  one locked dependency through recorded marketplace/plugin provenance. Missing
  or ambiguous provenance fails; APM does not guess from package names or paths.
  Version selections require the locked selected version and tag to satisfy the
  requested range; literal refs and full commit pins must match their locked
  evidence. A package's display version or a repeated selector alone is not proof.
  Audit reads this evidence without fetching today's catalog or changing the
  manifest, lockfile, or deployment. An unavailable catalog does not invalidate
  an otherwise valid installed dependency.
- **Remediation.** Run the command the check message names: `apm update`
  when the lockfile already holds a resolution that must be refreshed or re-keyed
  (the source-identity rewrite and commit-pin mismatch cases), or plain `apm install`
  for a first resolution -- so the lockfile re-resolves to the manifest, then commit
  `apm.lock.yaml`.
- **Runs before `deployment-ledger-owners`.** This external manifest-versus-lockfile
  identity check is evaluated ahead of the internal ledger-owner check on purpose.
  A source-identity tamper (a rewritten dependency `host`/`repo_url` in the lockfile)
  trips both, but only `ref-consistency` points at the safe fix -- re-resolving from
  the trusted manifest via `apm update`. The ledger-owner remedy (`apm prune`)
  reconciles ownership toward the *current* lockfile, so it must never be the surfaced
  cause when the manifest and lockfile disagree about a dependency's identity.

### `deployment-ledger-owners`

- **What it verifies.** That every canonical `deployments` row's `owners` and
  `active_owner` resolve to a member of the valid owner universe: a current
  key in `apm.lock.yaml`'s `dependencies`, the workspace self-owner `.`, or
  `local-bundle`.
- **Fails when.** A row references a dependency key that has since been
  removed from the lockfile (a stale, "ghost" owner), or `active_owner`
  itself is invalid. This is a hard integrity failure, distinct from
  ordinary drift -- unlike hand-edits or missing files, it fails in both
  bare `apm audit` and `apm audit --ci`.
- **Effect.** Findings render in text, JSON, SARIF, and markdown output
  alike, naming the locator and its invalid owner(s). `apm audit --strip`
  refuses to modify content while any reference is invalid.
- **Remediation.** Run `apm prune`, then rerun `apm audit`. Prune repairs
  the stale ownership metadata; it does not delete files based on a ghost
  row alone. See [`apm prune`](../cli/prune/#canonical-deployment-ownership)
  and [Lockfile spec](../lockfile-spec/#canonical-deployment-rows).


### `lockfile-mirror-consistent`

- **What it verifies.** That the legacy hash mirror in `apm.lock.yaml` (each
  dependency's `deployed_file_hashes` and the project's
  `local_deployed_file_hashes`) holds exactly the hashes the canonical
  `deployments` rows record. Older readers trust that mirror.
- **Fails when.** A mirror hash was edited, added or dropped so that it
  disagrees with `deployments`. Each finding names the file, the mirror
  hash and the `deployments` hash. A lockfile without a `deployments`
  ledger is not compared. It never stops the run under fail-fast: the
  checks after it still report, so a mirror finding never hides a
  `content-integrity` one.
- **Remediation.** Restore `apm.lock.yaml` from version control, or run
  the rewrite the check prints for its scope. It rewrites the mirror from
  the `deployments` ledger:
  - Project: `Run 'apm install' to rewrite the lockfile mirror.`
  - Project with `CI` set (a plain install resolves frozen there):
    `Run 'apm install --no-frozen' to rewrite the lockfile mirror, then commit apm.lock.yaml.`
  - User scope (an audit run from `$APM_HOME`):
    `Run 'apm install --global' to rewrite the lockfile mirror.`
  - User scope with `CI` set (the user lockfile is not committed):
    `Run 'apm install --global --no-frozen' to rewrite the lockfile mirror.`

### `lockfile-records-deployments`

- **What it verifies.** That `deployed_files` records every row `apm install`
  writes for a dependency: each file a dependency hashes, and the folder of each
  hashed `SKILL.md` a dependency deploys under a skills folder of a target. A
  prompt, agent, rule or hook file named `SKILL.md` is a file, not a skill
  folder. `apm install --frozen` refuses such a lockfile too, except for the
  limits below. A recorded folder row `X/` counts as `X`. The check is listed
  only when it fails, so a passing audit prints the same table as before.
- **Fails when.** A dependency's file or skill-folder row is missing, for
  example after a hand edit or a bad merge of `apm.lock.yaml`. Each finding
  names the path. A missing folder row is not reported when the folder holds an
  entry the lockfile does not record (`__pycache__` and other `filecmp`
  defaults aside); install treats such a folder as yours.
- **Remediation.** `Run 'apm install --no-frozen' to record what this install
  deployed in apm.lock.yaml (keeping --root DIR or --global if specified), then
  commit the deployed files and apm.lock.yaml. If these paths are still
  reported after that, move them aside (for a skill, its whole folder) and run
  that install again.` That install is `apm install --no-frozen`, with the
  same `-g` or `--root` you used. The reinstall keeps files you edited or
  added, but may remove APM's own files in that folder, and
  `apm audit --ci` can still fail until you move the paths aside and reinstall.
- **Limits.** If install rewrote a skill's links and that skill's folder row
  is missing from `apm.lock.yaml`, `apm audit --ci` can fail while
  `apm install --frozen` still accepts the lockfile. On 1.0.0, `apm audit --ci`
  passed when only the folder row was missing, and `apm audit --ci --no-drift`
  passed even when the skill's file rows were missing too. The steps above
  clear it. With `--no-drift`, do the move-aside step even if the audit passes
  after the first install: that install may have removed APM's own files in
  the folder. A shipped file the ledger still records is reported by
  `deployed-files-present` under `--no-drift` too (#7760); a file no lock
  record names is only caught by the drift replay.
  This check does not report a missing row for the project's own `.apm`
  content, which `apm install --frozen` still refuses as on 1.0.0, or for files
  from a local bundle, which neither command reports (#7684).

### `deployed-files-present`

- **What it verifies.** That every path in each lockfile entry's `deployed_files` exists on disk under the project root, and that every file the `deployments` ledger records inside a deployed skill folder is present too. A deployed skill whose shipped files are missing is a presence failure, not drift, so this check runs and fails under `--no-drift` as well; the failure line names the skill and the missing file. Gitignored paths are considered expected-absent and do not cause a failure. A skill removed through `apm uninstall` has no ledger rows left and is not reported.
- **Fails when.** One or more non-gitignored deployed files are missing (e.g. a developer ran `apm install` then deleted integrated files, or skipped install entirely), including a skill's shipped file whose `deployed_files` rows were lost while the ledger still records it.
- **Remediation.** Run `apm install` to restore integrated files. When
  `apm.yml` declares targets, install also removes stale entries outside the
  declared, gated, and dynamic target set. Then commit the updated lockfile:
  `git add apm.lock.yaml && git commit`.

### `exec-status-current`

- **What it verifies.** That each locked package's recorded `exec_status` is still the executables gate's decision under the current `apm.yml` and org policy. It uses the same staleness test as `apm update` and `apm install --frozen`.
- **Fails when.** `apm deny` or an org policy change gates a package the lockfile records with a different decision, for example `recorded deployed, now denied`. This includes Claude `settings.json` hooks, where no recorded file goes missing. The decision depends on org policy, so the check is not evaluated under `--no-policy` (without `--policy`), and an org policy that cannot be resolved (for example no cache and an unreachable source) or an unreadable package reports it as not verified instead of failing.
- **Remediation.** Run `apm install` (without `--frozen`) and commit `apm.lock.yaml`.

### `no-orphaned-packages`

- **What it verifies.** That every dependency in the lockfile is still declared in `apm.yml` (in either `dependencies.apm` or `devDependencies.apm`). The synthesized self-entry is excluded.
- **Fails when.** The lockfile holds a package that the manifest no longer lists.
- **Marketplace declarations.** Only the uniquely associated locked coordinate
  counts as declared. Marketplace provenance does not exempt other entries from
  orphan detection.
- **Remediation.** Run `apm install` to prune the orphan, then commit `apm.lock.yaml`.

### `lockfile-targets-current`

- **What it verifies.** That `apm.lock.yaml` records no deployed file of a target `apm.yml` no longer declares in `targets:`. Projects that declare no targets (auto-detect) always pass.
- **Fails when.** `apm.yml` dropped a target but the lockfile still records that target's files. `apm install --frozen` refuses the same state, with no writes.
- **Remediation.** Run `apm install` (without `--frozen`) to retire the dropped target and update `apm.lock.yaml`, then commit it.

### `skill-subset-consistency`

- **What it verifies.** That each locked dependency's `skill_subset`, `target_subset` and `subset_pairings` equal the merge of every `skills:`/`targets:` declaration in `apm.yml` and the installed dependency manifests, and that every recorded skill path exists in the resolved package tree. When CI audit has prepared a lock-pinned scratch replay, this check uses its dependency tree instead of checkout-local `apm_modules/`; no checkout install is required.
- **Fails when.** The merged declarations differ from the recorded selection, `subset_pairings` is malformed or disagrees with the flat fields, a declaring manifest cannot be read, or a recorded subset path does not map to a deployable skill in the dependency tree being checked.
- **Remediation.** Run `apm install` to regenerate the lockfile against the current selection.

### `config-consistency`

- **What it verifies.** That MCP server configs derived from the root `dependencies.mcp` and `devDependencies.mcp`, plus `dependencies.mcp` from every current local or installed-remote package manifest bounded by the lockfile, match the `mcp_configs` baseline. Dependency-package `devDependencies.mcp` is author-only and is excluded from the consumer baseline. It does not read the deployed MCP config files (`.mcp.json` and the other client configs): audit reports that comparison as not run (`not_run` in CI JSON), and `native-mcp-drift` judges the self-defined entries the lockfile records.
- **Fails when.** A server's resolved config differs from the lockfile, a server exists on only one side, or a locked package manifest is unreadable. In `apm audit --ci`, when `apm_modules/` is absent but the lockfile is present, APM first self-hydrates a lock-pinned scratch install and derives the current MCP truth from that isolated modules tree; if the scratch replay itself fails, `config-consistency` fails closed with the replay error. A missing manifest also fails unless the lockfile records a skill bundle, or records a remote Claude skill at a repository root or subdirectory. Before remote materialization the locked type is authoritative; once materialized, the on-disk shape and lock metadata must both identify a Claude skill. Present local paths use the same shape-and-lock check, while a missing local path still fails. `mcp_config_provenance` identifies the package in lock-only diagnostics but never exempts a removed declaration.
- **Pending retirement.** A lockfile MCP row outside `mcp_target_servers` that keeps a fingerprint is a refused deselection's pending retirement. While its entry still matches, the check passes with one note per entry: `MCP server '<name>' in <file> (<runtime>): pending retirement -- apm.lock.yaml keeps the fingerprint APM last wrote there and the entry still matches it; the next install removes it`. Any other MCP row outside the claims fails with `apm.lock.yaml records a deployment that no claim and no pending retirement covers`; the remedy is `apm install` (`apm install -g` for the user lockfile).
- **Consent.** Audit re-evaluates [admission](../cli/approve/#pinned-approvals) from `apm.yml` and org policy, never from the lockfile or the personal `--user` store. A server the lockfile admitted that `apm.yml` does not approve, for example after a one-off `--trust-transitive-mcp` run or a hand edit, fails with `admitted in apm.lock.yaml but not approved in apm.yml (<reason>); run 'apm approve <pkg>' and re-run 'apm install'`. A denied server fails with `admitted in apm.lock.yaml but the executables gate now parks it (denied)`, pointing at `apm policy explain <pkg>`. A passing check names servers parked because their definition changed since approval (`Review: apm approve --pending`).
- **Intentional omissions.** Install and update record dependency MCP omitted by `--only apm`, by the default refusal of unapproved transitive MCP (including retiring one a previous run trusted with `--trust-transitive-mcp`), or by the executables gate while the declaring package is not approved, is denied, or no longer matches its pin. Audit excludes only the exact dependency and authored declaration covered by that evidence; expanding `${CLAUDE_PLUGIN_ROOT}` at a different materialization path does not change it. This applies to project and global installs, including `agent-skills`. After direct MCP admission, obsolete omission evidence no longer affects that server: its admitted configuration participates in normal drift checks. Root declarations and previously admitted MCP configurations remain checked; a later skills-only install preserves their baseline. If removing a server fails, the previous baseline is kept and no omission is recorded.
- **Frozen skills-only replay.** `apm install --only apm --frozen` accepts matching `only-apm` omission evidence and preserves the admitted MCP baseline and exact lockfile and native-configuration bytes. Missing, damaged or stale omission evidence still fails. Existing frozen source and consent checks still apply: a baseline that already admitted transitive MCP requires an approval in `apm.yml` or the same explicit `--trust-transitive-mcp`. `--only apm` still prevents native MCP integration; omission evidence never grants consent.
- **Remediation.** Repeat the intended install selection or restore an unreadable package source. For skills-only use `apm install --only apm`, or `apm install --global --target agent-skills --only apm` for the global skills-only case. Older lockfiles, empty MCP fields, and missing, damaged or stale omission evidence do not establish intent: audit reports unknown selection rather than assuming success. Do not enable MCP or add `--trust-transitive-mcp` merely to clear the finding; for a consent failure, approve the package. Audit itself does not reconcile or write configuration.

### `native-mcp-ownership`

- **What it verifies.** That no MCP runtime the declaration targets holds a same-name entry that differs from a self-defined declared server whose ownership the lockfile does not record. `apm install --frozen` refuses the same entry, so both commands reach one verdict. A runtime the declaration's `targets:` excludes is never judged here; an entry kept there after a refused deselection is reported by `kept-mcp-entries`.
- **Fails when.** Such an entry exists. The detail names the server and the target. An entry equal to the declaration, including one switched off with `enabled = false`, passes and stays the user's.
- **Remediation.** Make the entry match the declaration or remove it, then run `apm install`. Audit does not change the native configuration.

### `native-mcp-drift`

- **What it verifies.** That every native MCP entry the lockfile records APM writing for a self-defined server, with its recorded fingerprint, still matches that write (for example in `.mcp.json` or `~/.claude.json`). It appears only when such an entry changed. Entries the lockfile does not record are covered by `native-mcp-ownership`; registry servers are not compared.
- **Fails when.** A recorded entry was edited by hand. The detail names the server, the config file and the runtime. `apm install` preserves the same entry and refuses to overwrite it.
- **Remediation.** Undo your edit to the entry or remove it, then run `apm install` (`apm install -g` for a user-scope entry). Audit does not change the native configuration.

### `kept-mcp-entries`

- **What it verifies.** That no MCP entry is left over that an install without `apm.lock.yaml` kept because it could not confirm the entry is the one APM wrote for a server it no longer deploys (the entry changed since, or this machine's record of it is unusable), or kept for a runtime the manifest's `targets:` no longer select while its server stays declared. It appears only when such an entry exists.
- **Fails when.** A kept entry is still in the selected config and the lockfile does not manage its server (or, for an entry kept for a runtime no longer targeted, no install has targeted that runtime again), or this machine's MCP write record cannot be used (without a lockfile, or once an install without a lockfile met it, also after the lockfile is rewritten). The detail names the server, the config file and the runtime, or the unusable record file.
- **Remediation.** Remove each entry you no longer use, or declare the server or target its runtime again, and remove an unusable record file, then run `apm install`. Audit does not change the native configuration.
- **Refused deselection.** When an install refuses to remove an entry because the user edited it, the lockfile keeps claiming it for a runtime the server's `targets:` no longer select. While that entry is still in its file, or the file is absent from this environment (for example a user-wide config on a CI runner), audit and `apm install --frozen` both fail with exit 1 and print the same lines: `N kept MCP entries APM cannot prove it wrote -- remove each from its file, then run 'apm install' to confirm no kept MCP entry remains`, then one `Kept MCP server '<name>' in <file> (<runtime>)` line per entry. Frozen install writes nothing. If the entry is already gone, the lockfile is only out of date: `config-consistency` reports it and `apm install` updates it. A config APM cannot read gets its own `cannot read <file>` line and no removal remedy.
- **Pending retirement.** When the refused entry's declaration also changed and moved to another runtime, the lockfile keeps the fingerprint APM last wrote there as a pending-retirement row, so the committed lockfile alone judges the entry on any machine. An entry that still matches is a passing note under `config-consistency` and the next complete install removes it; an edited entry, or one that is no longer an object, fails here with `cannot confirm it is the entry APM wrote` and install keeps it with a warning. A config that cannot be read fails `config-consistency` with `cannot read <file>`, never as an absent entry.
- **Limit.** Without this machine's MCP write records (for example in CI), these checks cannot tell why an entry was kept and cannot see a user-wide config that is absent there. In every case they detect, the printed remedy converges.

### `shared-mcp-entries`

- **What it verifies.** That every declared MCP server this project's install wrote, or adopted, on this machine for a runtime with no workspace config (Windsurf, Hermes, IntelliJ: one user-wide file every project shares) is still in that file. It appears only when such an entry is missing or the file cannot be read. Only servers the current declarations still select and admit count: a lock claim alone (a server apm.yml no longer declares), a server the trust or executables gate withholds, and a deliberately omitted server are not checked; a user-scope audit (`-g`) is not judged here.
- **Limit.** Only this machine's MCP records for the config the runtime selects now count as evidence (a record of another profile, after `HERMES_HOME` or `XDG_CONFIG_HOME` changes, does not). An entry the install found already there, identical, is recorded as adopted: it is never this project's write, so APM never removes it on this project's behalf, and the record is dropped once the entry is gone or this project writes it. Without these records (a fresh clone, a CI runner) or with the shared file absent, nothing is judged. A server wired by a local bundle (`apm install <bundle>`) is not judged, since plain `apm install` does not redeploy it.
- **Warns when.** A declared server's entry is missing from the shared file (the detail names the server, the runtime and the file), or the file cannot be read (it is reported as unusable, never as a config without servers). The check is warn-only: it never fails the audit or changes its exit code. The summary line counts it as an advisory check that never fails the run, not as a policy warning.
- **Remediation.** Fix or remove an unreadable file, then run `apm install` to write this project's entries again (when IntelliJ is involved, the printed command names it with `--target` alongside the project's own targets, since plain `apm install` does not write IntelliJ and a narrower `--target` would deselect the others; for an adopted entry it adds `--no-frozen`, since a frozen install, the default with CI set, cannot write it). Audit does not change the native configuration.

### `content-integrity`

- **What it verifies.** Two independent signals, including local `.apm/` deployments recorded through the synthesized self-entry:
  1. Critical hidden Unicode in recognized prompt documents and decoded native prompt fields. Discovery uses each resolved target's filenames and primitive patterns, including untracked files and shared hook settings. Recorded paths use the same applicability rules: tracking a command or script does not turn it into prompt text. Hook definitions remain visible even when their command-only content is not applicable to Unicode prompt checks. Session transcripts, history, caches, command strings and referenced executables are not scanned. See [Discovery and prompt coverage](../cli/audit/#discovery-and-prompt-coverage) for the format boundaries.
  2. SHA-256 drift between the on-disk content and the hash recorded in `deployed_file_hashes` at install time. Necessarily lockfile-scoped: an unrecorded file has no baseline to compare against. Local bundle instructions staged for `apm compile` are checked the same way against `local_staged_file_hashes`; staged paths without a recorded hash (older lockfiles) are skipped.
- **Fails when.** An applicable prompt contains critical Unicode, recognized content is unreadable or unsupported (incomplete coverage), a recorded hash differs, or a legacy hash lacks canonical ownership metadata. Missing files are reported by `deployed-files-present`; unrecorded files have no hash baseline. Existing path and symlink protections still apply.
- **Remediation.** Review the reported format or access error for incomplete coverage. Use `apm audit --strip` only for supported regular prompt documents; structured/shared settings and external-root findings require manual review. Run `apm install` to restore hash-drifted files; for drifted staged bundle files, reinstall the bundle with `apm install <bundle> --force`. Discovery does not grant ownership or permission to rewrite user configuration.

### `local-bundle-hooks`

Fails when a local bundle's deployed hooks (or canvas extensions) are no longer
admitted by the current executables trust, and when a bundle hook entry in a
merged hook config was changed outside APM (for example a new `matcher`), or
its ownership record (`apm-hooks.json` beside the config) is unreadable or
missing: APM can no longer match the entry to its recorded content, so the check
names it instead of losing track of the bundle's hooks. Restore the recorded entry first: `apm
uninstall` refuses while an edited entry still runs the bundle's script. Keep
your own changes in a separate hook entry.

### `hook-approval-pins`

- **What it verifies.** That every hook file the lockfile records as deployed is still admitted by its pinned approval in `apm.yml` (see [pinned approvals](../cli/approve/#pinned-approvals)). It runs after `content-integrity` and uses the same check as `apm install --frozen`, so both reach one verdict.
- **Fails when.** A pinned hook file's content no longer matches its pin, or its pin was removed, while `exec_status` still records the hooks as deployed. A deny is reported by the deny checks instead. It also fails when a file the lockfile does not record sits at one of a package's own hook destinations (such as `.github/hooks/<package>-<name>.json`) while the executables gate withholds that package's hooks (denied or not approved); the detail names the path. For targets that merge hooks into one config file (such as `.claude/settings.json`, `.cursor/hooks.json`, `.codex/hooks.json`), it fails on an entry that matches such a package's own hook and that no ownership record attributes to another source; the detail names the file and the event. `apm install` keeps such a file or entry and warns naming it, because no lock record proves APM wrote it.
- **Remediation.** Re-approve the package with `apm approve <package>`, or run `apm install` to retire the hook, then commit `apm.yml` and `apm.lock.yaml`. For an unrecorded file at a withheld package's hook path, delete it if you did not write it yourself, then run `apm audit --ci`; for a named merged-config entry, remove the entry if you did not add it yourself.

### `includes-consent`

- **What it verifies.** That projects deploying local content (the lockfile's `local_deployed_files` is non-empty) declare an `includes:` field in `apm.yml` for explicit governance.
- **Fails when.** Never -- this check is advisory and always passes. The message advises adding `includes: auto` (or an explicit list) when local content is deployed without a declaration.
- **Promote to a block.** Set `manifest.require_explicit_includes` in `apm-policy.yml` to make missing `includes:` fail the policy layer.
- **Remediation.** Add `includes: auto` to `apm.yml`, or list the paths explicitly.

### `drift`

- **What it verifies.** That the working tree matches what an install from the current lockfile would produce. The check replays the install pipeline into a scratch tree and diffs the result against the project.
- **Fails when.** Any deployed file differs from the replay output (hand-edits, missing integrations, orphaned files). For shared hook configuration files, the comparison covers only APM-owned hook entries; user-owned hooks are preserved and do not create drift. The complete APM-owned sidecar is compared as JSON, ignoring object-key order and formatting but preserving all fields and list order; changed content, malformed JSON, duplicate keys, and non-JSON constants (`NaN`, `Infinity`, `-Infinity`) still fail. In `apm audit --ci`, a cold cache no longer yields a green skip: if `apm_modules/` is absent, APM self-hydrates a lock-pinned scratch install first and then diffs against the checkout. If that scratch replay cannot be materialized, the drift check fails closed with the replay error.
- **Skips when.** Only in bare `apm audit`, where the replay remains cache-only and a missing cache yields an informational skip advising the user to run `apm install` first.
- **Skip with.** `apm audit --ci --no-drift` (reduces coverage; reserve for performance-constrained CI loops).
- **Remediation.** Run `apm install` to restore the deployed state, or revert the hand-edit. For a cache-miss skip, the same `apm install` warms the cache and enables the check on the next run.

## Run order and fail-fast

The aggregate runner in `run_baseline_checks` evaluates checks in this order: `manifest-parse` (only when `apm.yml` is unparseable), `removed-mcp-placeholders` (only when reported), `lockfile-exists`, `ref-consistency`, `deployment-ledger-owners`, `lockfile-mirror-consistent`, `lockfile-records-deployments` (only when reported), `deployed-files-present`, `no-orphaned-packages`, `lockfile-targets-current`, `skill-subset-consistency`, `config-consistency`, `native-mcp-ownership`, `native-mcp-drift` (only when reported), `kept-mcp-entries` (only when reported), `shared-mcp-entries` (only when reported), `content-integrity`, `local-bundle-hooks`, `hook-approval-pins`, `exec-status-current`, `includes-consent`. Drift is invoked separately by the audit command after the baseline batch, but in `--ci` mode it shares the same cold-cache scratch materialization with `skill-subset-consistency` and `config-consistency`.

With fail-fast on (the default), the runner stops at the first failing check, except `lockfile-mirror-consistent`, which reports and lets the run continue. `apm audit --ci --no-fail-fast` evaluates every check so the report lists every problem at once.

## Related

- [`apm audit`](../cli/audit/) -- the command surface and modes.
- [`apm prune`](../cli/prune/) -- reconciles `deployment-ledger-owners` findings.
- [`apm policy`](../cli/policy/) -- inspect, validate, and resolve org policy.
- [Policy schema](../policy-schema/) -- the policy-gated checks layered on top of this baseline.
- [Enforce in CI](../../enterprise/enforce-in-ci/) -- wiring the gate into branch protection.
