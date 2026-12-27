---
title: apm prune
description: Remove packages absent from the resolved dependency graph
sidebar:
  order: 7
---

Remove installed packages from `apm_modules/` that are neither declared in
`apm.yml` nor retained as transitive nodes in `apm.lock.yaml`. The command also
removes their deployed integration files, listing each removed path, and
updates the lockfile.

## Synopsis

```bash
apm prune [--dry-run]
```

:::note[Coming from npm?]
`apm prune` mirrors `npm prune`: it removes installed packages that are not in
the manifest's resolved dependency graph. Unlike npm, it also removes the
harness-deployed files those packages produced (prompts, agents, hooks, MCP
and LSP wiring) and rewrites the lockfile.
:::

## Description

`apm prune` reconciles three states:

1. Packages declared in `apm.yml` (both `dependencies.apm` and `devDependencies.apm`)
2. Packages installed under `apm_modules/`
3. Packages recorded in `apm.lock.yaml`, including their `deployed_files` and
   canonical deployment ownership rows

An installed package is **orphaned** when it is neither declared in either
dependency list nor needed by a retained package. This preserves transitive
dependencies, bundled skills, and whole roots containing a needed nested
package. An unrelated sibling root can still be pruned.

A package removed from `apm.yml` by hand that another installed package still
declares is kept; the next `apm install` records it as transitive. A
transitive local package that no remaining package declares is orphaned: its
lock entry goes, and its deployed files go only where APM can prove it wrote
them. If a retained package's manifest cannot be read, prune keeps such
packages rather than guess, and names each one it kept.

When prune removes the package a survivor was recorded under, and the
survivor now resolves under another identity (`apm.yml` declares it directly,
its remaining parent reaches it through a symlinked directory name, or the
lock keys it by an older absolute path), prune moves its lock entry,
`apm_modules/` copy and deployment owners to the identity `apm install`
records, so `apm install --frozen` accepts the result. Its former parents that no
remaining package declares or needs are then orphans and are pruned with it.

When prune removes anything, a package `apm.yml` now declares directly is
recorded as a direct dependency even if its former parent stays, and the
packages it is now the nearest parent of move under it, as `apm install`
records them. A following `apm install` leaves `apm.lock.yaml` unchanged.

Prune promotes such a package only when it can prove the row `apm install`
would record. Otherwise the package stays recorded under its parent: for
example when the declaration carries an alias or a selection the lock row
lacks, when one of the package's own dependencies is reached through a
symlinked name, or when a package prune keeps for it leaves nothing to remove.
Prune names each package it left this way in one `[!]` line, also under
`--dry-run`. Run `apm install --no-frozen` to record it as a direct
dependency; until then `apm install --frozen` exits 1.

Switching a whole-repository dependency such as `owner/repo` to `path:`
dependencies on the same repository needs no prune: the next `apm install` or
`apm update` trims the old checkout to the requested subdirectories.

GitHub owner and repository names are compared case-insensitively: changing
`microsoft/apm` to `Microsoft/APM` does not orphan the installed package.
Prune preserves its existing directory spelling; it does not rename packages.
Case-sensitive hosts, local paths, aliases, and paths inside repositories
retain their existing casing rules. Distinct repositories such as
`Microsoft/APM` and `microsoft/Other` can coexist. Multiple case-equivalent
paths for the same package stop cleanup with an error naming the conflicting
paths under `apm_modules/`; inspect the duplicates and run `apm install` after
keeping the intended package.

Recognized roots under `apm_modules/`, including manifestless `SKILL.md`
packages, are managed installation content. Pruning an eligible root removes
its contents, including manually copied packages and personal files. Keep
personal source outside `apm_modules/`; preview cleanup with `apm prune --dry-run`.
Neither a surviving lock entry nor an `.apm-pin` cache marker is required.

`apm prune` removes the orphan's directory under `apm_modules/`, cleans up its
owned harness deployments using the protections below, removes its entry from
`apm.lock.yaml`, and cleans up empty parent directories. A deployed file is
deleted only with evidence that APM wrote its current bytes: a local deployment
receipt, or byte equality with the locked version's render, taken before the
package directory is removed. Files without evidence are kept and each is named once in a `[!]` line with a next step; prune still exits 0.
The orphan's MCP and LSP server entries go in the same run, through the same
cleanup `apm uninstall` uses: only entries the lockfile records as APM-owned
are removed, and user-authored entries stay. If an LSP config cannot be
updated, it is left as is, its lockfile records stay, and prune exits 1; fix
the config, then run `apm install`.

Prune also removes deployed files that this machine's deployment receipt
lists but no lock entry claims any more, for example after a `git pull`
dropped their package from `apm.yml` and `apm.lock.yaml`, when they still hold
the bytes APM wrote. Only the targets `apm.yml` deploys are cleaned, and a hook
script a merged hook config still runs stays. An edited file is kept with a
warning naming it; delete it manually if no longer needed.

`apm prune` also parses and reconciles the lockfile's canonical deployment
ownership metadata on every run, even when `apm_modules/` does not exist or
no package is orphaned. It also removes stale direct-dependency records whose
package directory is already absent or retained for a needed nested package,
allowing a retry to finish after an earlier lockfile write failed. Retained
source content does not preserve an undeclared package's deployment ownership.
A stale dependency or owner reference is not
"nothing to prune." If `apm.yml` is missing, the command exits with an error.

If pruning a package would require rebuilding another package's merged hooks
and its directory is missing from `apm_modules/`, prune exits 1 before making
changes. Run `apm install` and retry.

Before it changes anything, prune checks that the lockfile it would write is
valid. Removing the only package that declares a dependency redirected by a
`replace` entry would leave that dependency without its parent, so prune (and
`apm prune --dry-run`) exits 1, names the package and the dependency, and
changes nothing. To prune it, remove the `replace` entry from `apm.yml` (or
keep the declaring package), run `apm install` to rebuild the lockfile, then
run `apm prune` again.

## Options

| Option      | Description                                       |
|-------------|---------------------------------------------------|
| `--dry-run` | List orphaned packages, ownership repairs and native plugins that would be removed, without changing anything. |

## Examples

Remove orphaned packages:

```bash
apm prune
```

Preview what would be removed:

```bash
apm prune --dry-run
```

Typical workflow after editing `apm.yml`:

```bash
# Remove a dependency from apm.yml, then:
apm install   # installs the new state
apm prune     # cleans up what is no longer declared
```

## Behavior

For each orphaned package, `apm prune`:

1. Removes the orphan's installed directory under `apm_modules/`, including flat [alias directories](../../lockfile-spec/#per-entry-fields), using a path-traversal-safe delete.
2. Reads `deployed_files` from the lockfile entry and deletes each deployed file or directory inside the project root.
3. Removes the entry from `apm.lock.yaml`.
4. Cleans up empty parent directories under both `apm_modules/` and the harness deploy roots.
5. Keeps `apm.lock.yaml` empty if pruning leaves it with zero dependencies, as `apm uninstall` does.

### Canonical deployment ownership

`apm prune` also reconciles the canonical `deployments` rows in
`apm.lock.yaml` (see [Lockfile spec](../../lockfile-spec/#canonical-deployment-rows)):

- **Trusted deletion authority.** Only a pruned dependency's own
  pre-transition `deployed_files` and `deployed_file_hashes` -- captured
  before that dependency's entry is removed this run -- authorize deleting
  its bytes. Paths still claimed by a surviving owner after reconciliation
  are subtracted from that claim first and are never deleted, including
  external URI deployments such as `cowork://` skills.
- **Ghost rows are metadata-only repair.** A canonical row referencing an
  owner that no longer exists in the lockfile is repaired in the ledger, but
  that repair never authorizes deleting the file the row points at. Existing
  bytes that no trusted claim covers are preserved; `apm prune` logs a
  warning naming the path and asking you to inspect and remove it manually.
- **User-edited, failed, or unmanaged files** follow the same rule: prune
  removes the stale ownership record, never the untrusted bytes.
- **`--dry-run`** previews both the packages that would be removed and the
  ownership records that would be repaired, without mutating anything.
- Rerunning `apm prune` after a partial or interrupted run converges to the
  same clean state (idempotent), even when package deletion succeeded before
  the prior run failed to write `apm.lock.yaml`.

After processing all orphaned packages, `apm prune` also reconciles merged
hook configuration (`.claude/settings.json`, `.cursor/hooks.json`, and
similar merge targets, plus their `apm-hooks.json` ownership sidecars):
entries owned by a pruned package are removed, while entries owned by
packages that remain in the post-prune lockfile -- direct *and*
transitive -- and any manually authored entries are preserved and
rewritten back. This orchestrates the same ownership-aware cleanup
`apm uninstall` uses; it does not duplicate the filtering logic.
Before any change, prune refuses (exit 1, nothing changed) when a merged
hook config it would rewrite, or a directory above it in the project, is a
symlink, naming the link and its target; project scope never writes through
a link, including a project rooted at your home directory. Prune also refuses
before any change (exit 1) when such a config cannot be read as a hook config:
malformed JSON, a directory, a FIFO, or permission denied. Each refused config
is named on its own line with the remedy: repair the hook config, or replace a
linked one with a regular file, then rerun `apm prune`. Otherwise hook
reconciliation is best-effort: a failure is logged as a warning but does not
abort the run, since package and lockfile cleanup has already completed by
that point. If reconciliation logs a warning, run `apm
install` to rebuild hook configuration from the current dependency set.
To clean up hooks left by a target removed from `targets:` in `apm.yml`,
run `apm install` (or `apm compile` / `apm update`); `apm prune` only
reconciles hooks for packages and targets still declared.

A native plugin under `.agents/plugins/` that the current approvals or policy
no longer allow (for example, after its `executables.allow` entry is removed)
is retired as one unit: prune removes its root and its declarations in the
harness settings files; a root edited since deploy is kept for you to remove.
`--dry-run` lists each such plugin with its root and settings files and
changes nothing, including your personal approvals. If prune cannot evaluate approvals and policy for locked native
plugins, it exits `1` with an error before removing packages or native plugins.

Notes:

- Manifestless installs containing `SKILL.md` are detected even after `apm install`
  removes their lockfile entry. Skills inside a declared or retained transitive
  package remain part of that package and are preserved.
- A recognized ancestor containing a declared direct/dev or retained transitive
  dependency is kept intact and reported as retained, not removed.
- Unrecognized directories are not package-removal candidates. Files deployed
  outside `apm_modules/` retain the ownership protections described above.
- A manifest embedded at any depth inside an installed package is owned by that
  package. It is not an independent dependency, orphan, or prune candidate.
- Deploy paths are validated before deletion; entries that escape the project root are skipped.
- The command does not network. It only inspects local state.

## Exit codes

| Code | Meaning                                                                       |
|------|--------------------------------------------------------------------------------|
| 0    | Prune completed with no orphan deletion failures (including "nothing to prune"). |
| 1    | An orphan deletion failed, the native plugin approval check could not run, `apm.yml` is missing, `apm.lock.yaml` is in an unsupported lockfile format (refused before any change), parsing or lockfile writing failed, or an unhandled error occurred. |

Orphan deletion failures are logged without stopping the remaining packages.
The final error reports how many packages were removed and how many failed.
Successful deletions are not rolled back; failed deletions can leave partial
content, and their lockfile entries are retained. Resolve the reported removal
errors, then rerun `apm prune`. Best-effort hook warnings alone do not change
the exit status.

A lockfile write failure after filesystem cleanup has started also exits `1`
with a partial-cleanup warning: rerun `apm prune`, then run `apm audit` to
confirm the resulting state.

## Related

- [`apm install`](../install/) -- install declared dependencies
- [`apm uninstall`](../uninstall/) -- remove a declared dependency (shares this command's hook-reconciliation owner)
- [`apm deps list`](../deps/#apm-deps-list) -- inspect what is installed
- [Lockfile spec](../../lockfile-spec/) -- `deployed_files` schema
- [Package anatomy](../../../producer/create-a-package/) -- what gets deployed where
