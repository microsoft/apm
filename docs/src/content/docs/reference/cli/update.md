---
title: apm update
description: Re-resolve dependencies in apm.yml against the latest matching versions or Git refs, with a plan and consent gate before writing.
sidebar:
  order: 4
---

Refresh the dependencies declared in `apm.yml` to the latest matching versions or Git refs, after showing you the plan and asking for consent.

## Synopsis

```bash
apm update [OPTIONS] [PACKAGES...]
```

## Description

`apm update` re-resolves every dependency in your project's `apm.yml` against the newest version or Git ref allowed by its constraint, prints a structured plan -- **added**, **updated**, **removed**, **unchanged** -- and prompts before changing refs. Full-SHA revision pins are refreshed by resolving the latest annotated semver tag from the authoritative upstream, then rewriting the SHA in `apm.yml` with a tag annotation after you accept the plan (for example `# v2.0.0`). Decline the prompt and APM exits cleanly: no manifest rewrite, no lockfile write, no filesystem changes.

For each updated dependency, the plan lists the primitives the new version adds (`+`), removes (`-`) and changes (`~`), one line per kind:

```text
  [~] acme/toolkit
      ref: main (0f677d2 -> dabd82c)
      skills: +new-skill
      agents: -old-agent
      instructions: ~rules
```

A bump that changes no skill, agent, instruction, prompt, hook or MCP server prints `no primitive changes`. APM compares the copy already in `apm_modules/` with the one it just fetched, so the list costs no extra download. APM uses that copy only when it matches the hash `apm.lock.yaml` records. When it is missing (for example a fresh clone) or edited, the names come from `apm.lock.yaml` and the plan says `local copy differs from apm.lock.yaml; listing by name`. `apm.lock.yaml` has no name to match for a hook (it deploys under a target-specific name) or an MCP server (a config entry, not a file), so that listing says `hooks: not compared` or `MCP servers: not compared` instead of naming them. `--verbose` also lists the deployed files.

When every ref is already current but the locked `apm_modules/` cache is empty, `apm update` restores the cache from the same resolved refs without prompting. It uses the normal dependency materialization path without changing `apm.yml` or `apm.lock.yaml`. `--dry-run` remains read-only and does not restore files.

Pass one or more `PACKAGES` to refresh only those dependencies, or `-g/--global` to refresh the user-scope dependencies under the APM home (`$APM_HOME`, default `~/.apm`) instead of the current project. Target files do not move; see the [`APM_HOME` path contract](../../environment-variables/#apm_home-path-contract). With these flags `apm update` is a strict superset of the deprecated [`apm deps update`](../deps/#apm-deps-update).

Partial updates retain deployment targets in `apm.lock.yaml` for both refreshed
and untouched packages, including skills deployed under the shared
`.agents/skills/` directory. A follow-up `apm install` is not needed to restore
target records.

This command refreshes dependencies, not the CLI. For CLI upgrades, use your
package manager (`brew upgrade apm` for Homebrew), or
[`apm self-update`](../self-update/) for standalone installs.

:::note[Consent gate]
The interactive prompt for ref changes defaults to **No**. In non-interactive contexts (CI, piped stdin) you must pass `--yes` to apply ref changes. Restoring an empty cache from unchanged locked refs does not require consent.
:::

For a read-only install that pins to whatever is already in `apm.lock.yaml` -- the right command for CI -- use [`apm install --frozen`](../install/).

On a fresh clone or CI runner without local deployment receipts (for example a scheduled update), `apm update --yes` replaces committed skill files that match what the currently locked version renders, fetched from its locked commit. Lockfile hashes are never that proof. The same evidence governs files the new version no longer ships: they are removed only when a receipt or the locked render matches them, and otherwise kept with a warning naming them. If any of those files was edited locally, the update exits nonzero before writing any deployed file or `apm.lock.yaml`; move the file aside and retry.

`apm update` accepts new package content only for a dependency whose resolved commit moved (or that records no commit, such as a registry dependency). It reports how many dependencies got new locked content; `--verbose` lists each new `content_hash`. A dependency whose commit did not change must still match its locked `content_hash`; a mismatch fails closed and leaves `apm.lock.yaml` untouched. Run `apm cache clean` and retry first. To re-pin deliberately, remove that dependency's entry from `apm.lock.yaml` (`$APM_HOME/apm.lock.yaml` with `-g`) and run `apm install` (`apm install -g`).

## Arguments

| Argument | Description |
| --- | --- |
| `PACKAGES...` | Optional. One or more dependency names to refresh (short name like `compliance-rules`, canonical `owner/repo`, or `plugin@marketplace`). A dependency's exact key always selects that dependency, before any short name or alias. Omit to refresh everything. Unknown names exit 1 with the available list, also when `apm.yml` declares no APM dependencies. |

## Options

| Flag | Default | Description |
| --- | --- | --- |
| `--yes`, `-y` | off | Skip the interactive prompt and accept the plan. Required for non-interactive use. |
| `--dry-run` | off | Compute and print the plan without prompting, without writing the manifest, lockfile, or filesystem, and without running lifecycle scripts. |
| `--verbose`, `-v` | off | Show per-dependency resolution detail (old ref, new ref, source) and full error context. |
| `--global`, `-g` | off | Refresh user-scope dependencies under `$APM_HOME` (default `~/.apm`) instead of the current project (mirrors `apm install -g`). |
| `--force` | off | Overwrite locally-authored files and deploy despite critical security findings. It does not change ref freshness: update still requires current upstream refs. Use only after independent verification. |
| `--parallel-downloads N` | `4` | Max concurrent package downloads. `0` disables parallelism. |
| `--trust-transitive-mcp` | off | Deploy unapproved transitive MCP servers for this run only, as with [`apm install`](../install/). Neither `apm.yml` nor `apm.lock.yaml` carries this consent; to keep a server, run [`apm approve`](../approve/) on its package. |
| `--policy SOURCE` | none | Also enforce this policy, as with [`apm install --policy`](../install/#policy-and-trust). It combines with auto-discovered org policy and can only add constraints; a source that cannot be loaded fails the command before anything is written. Not valid with `--global`. |
| `--target TARGET`, `-t TARGET` | resolution chain | Agent harness(es) to update for. Accepts the same target values and comma-separated lists as [`apm install --target`](../install/#target-selection). Resolution is `--target` > `apm.yml targets:` > `apm config set target ...` > auto-detect. In a git checkout, a `--target` outside `apm.yml targets:` deploys as a personal harness, as with `apm install --target`. |
| `--legacy-skill-paths` | off | Keep refreshed skills in per-client paths (`.cursor/skills/`, `.github/skills/`, ...) instead of the converged `.agents/skills/`. Pass it when the project was installed with `apm install --legacy-skill-paths`. Env: `APM_LEGACY_SKILL_PATHS=1`. |
| `--format`, `-f` | `text` | `json` writes one versioned document to stdout; see [JSON output](#json-output). It never prompts: applying still needs `--yes`. |

## Examples

Preview what would change, without prompting or writing:

```bash
apm update --dry-run
```

Interactively review and accept the plan:

```bash
apm update
# prints plan, prompts: Apply these changes? [y/N]
```

Accept non-interactively (CI, scripts):

```bash
apm update --yes
```

Refresh only specific packages:

```bash
apm update org/pkg-a org/pkg-b
```

Refresh user-scope dependencies installed with `apm install -g`:

```bash
apm update -g
```

Decline the prompt -- nothing is written:

```bash
apm update
# Apply these changes? [y/N] n
# No changes applied.
```

## Behavior

- **Re-resolve every dep.** Each entry in `apm.yml` is resolved against its remote source for the newest version or ref allowed by the constraint (registry version, branch tip, latest matching tag, etc.). Full-SHA revision pins move only to the commit behind the latest annotated semver tag; branch refs and lightweight tags are refused. Local-path deps are re-snapshotted, as `apm install` does: a changed local package is redeployed and its lock row updated, and an unchanged one is a no-op. A missing local source (direct or transitive) fails the update with exit 1 and names the fix; nothing is written.
- **Refreshes preserve the active package.** Replacement content downloads and
  passes package validation in an isolated transaction path before publication.
  Failed downloads or validation keep the previous package active. Failed
  activation attempts restoration without changing the lockfile. If
  restoration is also denied, preserve the reported backups and follow
  [recovery guidance](../../../troubleshooting/install-failures/#windows-file-locks-and-incomplete-recovery)
  before rerunning `apm update`; the prior package may not be active.
- **Marketplace catalogs are revalidated.** Each catalog behind a `name` + `marketplace` dependency is fetched once per run instead of trusting the cached copy. If it cannot be verified, the update fails with no changes. `plugin@marketplace` selects that dependency. If a marketplace name now points at a different origin than `apm.lock.yaml` recorded (`source_url`), the update fails naming both origins and changes nothing.
- **Unsupported lockfile formats are refused.** `apm update` refuses an unsupported lockfile format: it exits 1 before changing anything and says how to upgrade. A lockfile written by a newer APM in a supported format prints one warning, and fields this APM does not know are kept; see [Compatibility](../../compatibility/).
- **Registry-only proxies.** Under `PROXY_REGISTRY_ONLY=1`, `apm update` re-resolves dependencies locked to direct VCS sources through the registry; a targeted update still requires the entries it keeps to be registry-routed.
- **Mutable refs require upstream freshness.** APM resolves mutable Git refs through the authenticated upstream. If upstream resolution fails, the update fails instead of silently substituting a ref from the local bare Git cache. Content already cached for the freshly resolved SHA may still be reused.
- **Registry deps.** Updates stay within the manifest constraint and use the configured registry. An exact `1.7.0` or `=1.7.0` pin remains **unchanged** even when `apm outdated` reports `Latest` as `1.8.0`. To take an outside-constraint release, [select it explicitly](../outdated/#registry-reporting). Unlike read-only `outdated`, `update` can write the manifest, lockfile, modules, and deployed files.
- **Structured plan.** Output is grouped into four sections:
  - **added** -- present in the new resolution but not in the previous lockfile.
  - **updated** -- ref or version moved.
  - **removed** -- previously locked, no longer required by `apm.yml`.
  - **unchanged** -- already at the latest matching version or ref.
- **Consent gate.** The prompt defaults to **No**. Without `--yes`, declining (or running in a non-interactive context) aborts with a clean exit; the manifest, lockfile, and workspace are untouched.
- **No partial consent.** A single prompt covers both revision-pin manifest rewrites and the normal update plan; declining leaves everything unchanged.
- **Pre scripts run after consent.** When the plan has changes, `pre-update` and then `pre-install` scripts run only after you approve (answer yes, or pass `--yes`), once each, before anything is applied. A run declined or stopped at the consent gate runs neither. A run with no changes to apply runs them as before. An update with no changes fires `pre-update` and `pre-install` only; `post-install` and `post-update` fire only when something changed. The order is `pre-update`, `pre-install`, `post-install`, `post-update`.
- **`--dry-run` skips the prompt.** It computes and prints the plan, including revision-pin SHA/tag rewrites, but never writes, never asks, and runs no `pre-update`, `pre-install`, `post-install` or `post-update` script.
- **Target contraction is reconciled.** A successful update removes unchanged dependencies' deployed files, lockfile ownership, and merge-hook config/sidecar entries for targets no longer declared in `apm.yml`, even when no dependency ref changes -- same contract as [`apm install`'s target-contraction note](../install/#notes); see [Hooks and commands](../../../producer/write-primitives/#hooks-and-commands) for what the merge-hook config/sidecar files are.
- **One target decision covers services.** The effective target used for package deployment is reused for MCP and LSP reconciliation. Saved config targets are not re-detected or dropped after package updates. Required native config failures exit non-zero.
- **No-op and service-only repair.** An accepted update with no dependency ref changes still reconciles missing MCP/LSP config. A manifest with only MCP/LSP dependencies also uses `apm update` as a configuration repair pass; `--dry-run` previews this without writing.
- **Empty caches are restored.** If the lockfile expects dependencies but `apm_modules/` has no materialized packages, an otherwise unchanged update restores the cache from the same refs and reports `Restored dependency cache without changing refs.` No confirmation is required because dependency refs do not move.

### Roll back a user-scope update

A project rolls back through git: check out the earlier `apm.yml` and
`apm.lock.yaml`, then run `apm install --no-frozen`. The user scope is usually
not in git, so when `apm install -g`, `apm update -g` or `apm uninstall -g`
commits a changed `$APM_HOME/apm.lock.yaml`, APM keeps the pair it started
from in `$APM_HOME/previous/`. One generation is kept: the next changing
command replaces it. A failed or unchanged run, and every project command,
leaves it as it was.

```bash
cp ~/.apm/previous/apm.yml ~/.apm/previous/apm.lock.yaml ~/.apm/
apm install -g
```

The reinstall deploys the earlier locked versions, from the cache when they
are still there.

### Missing annotated revision-pin tags

When a revision-pinned dependency has no eligible stable annotated semver tag,
APM emits one summary warning and retains its current SHA while continuing with
unrelated updates. Use `--verbose` to list each retained pin. Transport failures
and malformed or ambiguous tag records still fail the update before writes.

## JSON output

`apm update --format json` runs the same update and writes exactly one JSON
document to stdout for every handled outcome: preview, refusal, apply,
no-op and handled failure. The plan, progress, lifecycle-script output and
warnings go to stderr. The envelope matches `apm list -f json` and
`apm outdated -f json`.

```json
{
  "schema_version": 1, "command": "update", "apm_version": "0.41.0", "ok": true,
  "data": {
    "scope": "project",
    "selected": [],
    "dry_run": false,
    "assume_yes": true,
    "outcome": "applied",
    "plan": {
      "available": true,
      "unchanged": 3,
      "changes": [{
        "package": "acme/agent-skills", "lock_key": "acme/agent-skills", "action": "update",
        "from": {"ref": "main", "commit": "<old sha>"},
        "to": {"ref": "main", "commit": "<new sha>"},
        "observed": "applied"
      }]
    },
    "observed": {"applied": 1, "not-applied": 0, "unknown": 0, "attempted": true},
    "cache_restored": false
  }
}
```

| Field | Meaning |
|---|---|
| `outcome` | `preview` (`--dry-run`), `applied`, `no-changes`, `no-plan` (nothing to resolve, for example no APM dependencies), or `failed`. |
| `plan.changes[].action` | `add`, `update`, `remove`, or `revision-pin` (a full-SHA pin moved to an annotated tag; `to.ref` is the tag). |
| `plan.changes[].observed` | Read back from `apm.lock.yaml` after the run by comparing the planned ref, commit and (for local packages) content hash: `applied`, `not-applied` or `unknown`. Always `null` for a preview or when nothing was attempted. |
| `observed.attempted` | `true` once consent was given and changes were applied. |
| `cache_restored` | The lockfile was unchanged and missing or stale `apm_modules/` copies were restored by a run that succeeded. |
| `errors` | Present when `ok` is `false`: `code` and `message`. |

JSON output never asks for consent and never waits on any prompt, including
executable-approval prompts; the run behaves as if `APM_NON_INTERACTIVE=1`:

| Situation | Result |
|---|---|
| Changes planned, no `--yes` | Exit `1`, `consent-required`, nothing written. Add `--yes` to apply. |
| No project `apm.yml` | Exit `1`, `project-scope-required`. Run `apm update --dry-run --format json` inside a project (or pass `--global`); to apply, remove `--dry-run` and add `--yes`. |
| `--check`, with or without `--global` | Exit `1`, `self-update-forward-refused`. Use `--dry-run` to preview. |
| `--global` without `$APM_HOME/apm.yml` | Exit `1`, `manifest-not-found`. |
| Any other failure, including a refused lockfile | The text-mode exit code, `update-failed`, details on stderr. |

A failed update does not mean every planned change failed, or that anything
was rolled back. Read each change's `observed` value. An unknown package name
is a handled failure (`update-failed`, exit `1`). Click usage errors, such as an
unknown option, print plain text to stderr and exit `2` before a report can be
built.

Preview in CI, then apply:

```bash
apm update --dry-run -f json | jq '.data.plan.changes[] | {lock_key, from, to}'
apm update --yes -f json | jq -e '.ok and ([.data.plan.changes[] | select(.observed != "applied")] | length == 0)'
```

## Back-compat: `apm update` used to be the self-updater

In earlier releases, `apm update` self-updated the **APM CLI binary**. That behavior moved to [`apm self-update`](../self-update/) and `apm update` was repurposed as the dependency updater described above.

For one release after the rename, running `apm update` from a directory **without an `apm.yml`** prints a deprecation banner and forwards to `apm self-update`. This shim is removed in the next minor release. Use your package manager for CLI upgrades, or `apm self-update` for standalone installs.

`apm update` never uses an `apm.yml` in or above your home directory from a folder below it, and never forwards that case to `apm self-update`: it exits 1 naming the file and writes nothing. Run `apm init --yes` to start a project in this folder, `apm install -g <org/repo>` and then `apm update -g` for the user scope, or run `apm update` from that file's directory.

## Related

- [`apm install --frozen`](../install/) -- read-only install pinned to `apm.lock.yaml`; fails on drift. Use this in CI.
- [CLI upgrades](../../../consumer/update-and-refresh/#update-the-apm-cli-binary) -- package-manager and standalone update paths.
- [`apm outdated`](../outdated/) -- report dependencies with newer refs available, without changing anything.
- [Manage dependencies (consumer guide)](../../../consumer/install-packages/) -- task-oriented walkthrough.
- [Update and refresh](../../../consumer/update-and-refresh/) -- when to use `update`, `install --frozen`, and `self-update`.
