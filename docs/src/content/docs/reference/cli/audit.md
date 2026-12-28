---
title: apm audit
description: Scan installed primitives for hidden Unicode, drift, and lockfile/policy violations.
sidebar:
  order: 14
---

## Synopsis

```bash
apm audit [PACKAGE] [OPTIONS]
```

## Description

`apm audit` is the explicit security and integrity tool. It runs in two modes:

- **Content scan mode** (default). Discovers recognized deployed primitives and checks applicable prompt content for hidden Unicode, including untracked primitives and recorded files outside currently selected target directories. It replays the install pipeline into a scratch tree to detect drift (hand-edits to deployed files, missing integrations, orphaned files vs the lockfile). Can also remediate regular prompt documents with `--strip` or scan an arbitrary file with `--file`.
- **CI gate mode** (`--ci`). Runs lockfile consistency checks plus drift in machine-readable form (text, JSON, or SARIF) suitable for branch-protection gates. In a project checkout with `apm.yml` and `apm.lock.yaml` but no `apm_modules/`, CI mode prepares a lock-pinned scratch install for `skill-subset-consistency`, `config-consistency`, and drift without mutating the checkout. Local dependencies must remain available at their declared paths. Windows long and native 8.3 spellings of the same project use the same project scope. Auto-discovers org policy from your project's git remote unless `--no-policy` is set.

Global audit also checks resolved external deployment roots such as
`HERMES_HOME`, `CLAUDE_CONFIG_DIR` and `COPILOT_HOME`. Default audit compares tracked files in
those roots for drift. `apm audit --ci` also scans target-governed external
subtrees for content integrity. Neither mode modifies those roots.
Auditing the user metadata workspace (`~/.apm`) still requires its installed
`apm_modules/` when `apm.lock.yaml` records packages or local bundle staging;
if missing, restore it with `apm install --global`. A user lockfile with only MCP/LSP servers or your
own `~/.apm` content needs no `apm_modules/`, so `apm audit --ci` passes after
`apm update -g` as it does after `apm install -g`. Project scratch replay does
not enable cold replay for global installations.
Scratch replay preserves each scope's installed-source layout so relative
links, including Kiro prompt links, compare against their deployed equivalents.
Replay deploys a package's `bin/` files when the lockfile records them (an
`apm install --trust-bin` run), so they are compared with the package source,
not reported as orphaned; org policy that denies them still fails the audit.

Both modes also enforce the lockfile's canonical deployment ownership; see
[Deployment-owner integrity](#deployment-owner-integrity).

Drift reports distinguish a differing file that no lockfile entry claims
(`unmanaged-conflict`: a skipped user-authored file, a refused skill, or a
case-only name variant) from an edited managed file (`modified`). Ordinary
reinstall skips or refuses the former and never offers `apm export-patch` for
it: rename the local file or correct the dependency's existing skill/target
selection first. Audit does not adopt, overwrite, or delete either file.
JSON retains the finding's path and kind; SARIF uses
`apm/drift/unmanaged-conflict` with error severity.

When `modified` findings belong to remote (non-local) dependencies, the text output adds a hint
such as `[i] 2 local edit(s) to managed files; run 'apm export-patch' to export
them as upstream patches before the next install overwrites them`. See
[`apm export-patch`](../export-patch/). A `modified` file whose bytes still
match its locked hash is not a local edit: this APM version renders it
differently. Audit reports it with a hint to run `apm install` and commit the
result, not with the export-patch hint.

Replay and coverage use the current `apm.yml` target declaration when present,
otherwise the concrete target identities recorded by install. An unrelated
`.github/workflows/` file does not add a Copilot deployment to a recorded
Grok Cloud installation, and `.grok/` alone does not relabel it as Grok Build.
Older lockfiles without a recorded `deployments` section retain directory
discovery; identities inferred from legacy file paths do not narrow it.
The saved `target` config value (`apm config set target`) is an
install/update default, not a request to retarget an existing installation
during audit.

Experimental targets remain opt-in. If a selected target's experiment is
disabled, audit exits with code `3` and an enable instruction on stderr, such
as `apm experimental enable grok-cloud`, instead of silently skipping verification.
Configuration errors do not produce a JSON audit report.
Changing the manifest can still expose missing requested output; the existing
[drift exit rules](#drift-detection) apply. Audit does not install, repair, or
rewrite that state. Retained paths recorded under a previous target remain
eligible for [CI presence and recorded-hash checks](../../baseline-checks/),
subject to those checks' existing exclusions and hash baselines, even when
that target is no longer selected for replay.

For a native Agent Plugin installed with the `copilot` target, replay uses the
same package interpretation as install. A plugin does not need an accompanying
`apm.yml`; reinstalling and auditing a clean plugin remains supported. Select
targets in the project's `apm.yml` (`targets: [copilot]`), not an audit
`--target` option. Invalid native manifests fail replay rather than falling back
to legacy conversion. Audit does not modify plugin sources or live harness state.

Native plugins stay whole, rather than becoming loose managed skills. Audit
checks both the `apm_modules/` source and the deployed copy under
`.agents/plugins/<plugin>/` against the lockfile's `native_plugin` fingerprint.
At project scope that fingerprint covers paths and bytes only, so a checkout
without exec bits (Windows, `core.fileMode=false`) still passes. Replay
compares admitted local plugins with a scratch copy of their original source.
Modified or missing files fail audit; run `apm install` to restore them. Remote
native plugins use their recorded package content hash, including in cold-cache
CI; a missing hash requires reinstalling to establish that baseline. Settings
files are not covered by this content comparison. See
[Native plugins](../../../consumer/install-plugins/#native-plugins).

This is the explicit power tool. Built-in protection against critical Unicode findings already runs automatically in `apm install`, `apm compile`, and `apm unpack`; you do not need to call `apm audit` to be safe by default. See [Drift and secure by default](../../../enterprise/drift-detection/) for the consumer-side overview and [Enforce in CI](../../../enterprise/enforce-in-ci/) for the gating workflow. For marketplace plugin transitive-dependency pinning, see [`apm marketplace audit`](../marketplace/#apm-marketplace-audit-name).

`PACKAGE`, when supplied, scans one installed dependency, so only files recorded for that package are included. Pass the dependency key from `apm.lock.yaml` (`owner/repo` for GitHub, `host/owner/repo` for other hosts) or any form `apm uninstall` accepts, such as `https://github.com/owner/repo`, `github.com/owner/repo`, `owner/repo#ref`, `plugin@marketplace` or the `_local/<name>` key `apm deps list` prints; APM selects it offline, exactly as uninstall does, and normalizes it to the lockfile key. A package that matches no installed dependency fails with exit `1`, so a typo in a CI gate cannot pass silently:

```text
[x] Package 'test/typo-pkg' is not installed: no matching dependency in apm.lock.yaml. Run 'apm deps list' to see installed packages.
```

Omit `PACKAGE` to scan deployed files across the whole project. See [Baseline CI checks](../../baseline-checks/#content-integrity) for the exact lockfile, target-directory, symlink, and `.apm/` scope boundaries.

## Options

### Content scan

| Flag | Default | Description |
|---|---|---|
| `--file PATH` | unset | Scan an arbitrary file instead of installed packages. Bypasses drift detection. |
| `--strip` | off | Remove critical and warning severity characters in place. Preserves emoji and ZWJ inside emoji sequences. |
| `--dry-run` | off | Preview what `--strip` would remove without modifying files. |
| `--no-drift` | off | Skip the install-replay drift check (reduces coverage). Mutually exclusive with `--strip` and `--file`. |
| `--verbose`, `-v` | off | Show info-level findings and per-file detail. No effect in `--ci` mode. |

### External scanners (experimental)

Gated by the `external-scanners` experimental flag (`apm experimental enable external-scanners`). Folds findings from any SARIF 2.1.0 scanner into the report. CLI-driven and install-method-neutral — no pip extra; works with the APM binary. See [External scanners](../../../integrations/external-scanners/).

| Flag | Default | Description |
|---|---|---|
| `--external NAME` | unset | Ingest findings from an external SARIF-native scanner (repeatable). Names: `skillspector` (invokes the CLI on `PATH`), `sarif` (ingests a file via `--external-sarif`). Cannot be combined with `--strip`, `--dry-run`, or `--ci`. |
| `--external-sarif PATH` | unset | SARIF file to ingest for `--external sarif`. |
| `--external-llm` / `--no-external-llm` | adapter default | Force a scanner's LLM-powered analysis on or off for this run (overrides config). SkillSpector default is offline `--no-llm`. LLM mode makes outbound API calls and needs `OPENAI_API_KEY` or `NVIDIA_INFERENCE_KEY`; missing the key fails closed. Requires `--external`. |
| `--external-args TEXT` | unset | Extra scanner CLI flags as a single shlex-split string (e.g. `"--model gpt-4o"`). Allowlist-validated per adapter; secret-looking or out-of-cwd tokens are rejected fail-closed. Overrides config args. Requires `--external`. |

When LLM mode is active APM prints a `[!]` egress banner before the scan noting that outbound API calls will be made. `--external-llm` / `--external-args` used without `--external <name>` raise a usage error (exit 2).

### Output

| Flag | Default | Description |
|---|---|---|
| `--format`, `-f text\|json\|sarif\|markdown` | `text` | Output format. `sarif` targets GitHub Code Scanning. `markdown` is for GitHub step summaries and is not allowed with `--ci`. |
| `--output`, `-o PATH` | stdout | Write the report to a file. Format is auto-detected from extension (`.sarif`, `.sarif.json`, `.json`, `.md`) when `--format` is omitted. |

Every JSON document, in default and `--ci` mode and for an unexpected error,
carries a top-level `schema_version` (`1`); the scan report keeps its
`"version": "1"` field.
A `--ci` JSON report, on stdout or in an `-o *.json` file, validates against
the published JSON Schema
[`audit-ci-output-v1.schema.json`](/apm/specs/schemas/audit-ci-output-v1.schema.json)
(Draft 2020-12); see the
[example report](/apm/specs/examples/audit-ci-output-v1.example.json).
New fields can appear at any level except the reserved top-level keys `ok`,
`errors`, `findings` and `exit_code`, so ignore keys you do not know. A removed
or renamed key, a changed type or a new enum value ships as a new schema at a
new URL with a new `schema_version`. An
ordinary report always carries `policy`; a lockfile that records fields this
APM cannot certify yields a report with only the failed
`lockfile-fields-certifiable` check and no `policy` or `drift`. The schema
does not cover the default-mode scan report or the error envelope.
`-f json` in default (non-`--ci`) mode includes a top-level `"passed"`
boolean alongside the existing `summary` and finding list. It is true only when
`exit_code` is 0, no drift was found and the drift check did not fail to run,
so it can be false at exit `0` while drift is advisory. Drift is listed under
`drift`, in the same shape as `--ci`; the key is absent when none was found.
A drift check that could not run, or that a cold install cache skipped, makes
`coverage.complete` false and is named in `coverage.not_run` (`subject`, `reason`).
A skip alone leaves `passed` true, so read `coverage.complete` as well.
`--no-drift`, `--file` and explicit `PACKAGE` audits do not attempt drift and
retain their existing content-scan verdict. Deployment-owner integrity findings
render in every format --
text, JSON, SARIF, and markdown -- as a `deployment-owner` category entry
naming the locator, its invalid owner(s), and the remediation.

Non-CI JSON also includes `coverage.complete` and `coverage.primitives`.
Each entry identifies its file, target, primitive kind, structured pointer,
file-level `tracked` status and prompt-check status (`checked`,
`not-applicable`, or `incomplete`). Structured findings include their prompt
pointer. JSON uses `coordinate_space: decoded-prompt`, `decoded_line` and
`decoded_column` for structured values instead of physical `line`/`column`;
text and Markdown label these offsets as decoded. SARIF omits a physical region.
CI JSON stores inventory in `content-integrity.primitive_coverage`, separate
from violation `details`. SARIF retains it in invocation `primitiveCoverage`
properties, and text shows discovered hooks even when all checks pass.
CI `content_findings` identifies each critical finding's actual file and prompt
pointer separately from inventory; SARIF uses that file, not the lockfile.
Under `enforcement: warn`, a violated check stays `"passed": true` in CI JSON
and also carries `"warned": true`; `summary.warned` counts those checks (0 on
a clean run). SARIF reports each one as a result at level `warning`, with the
same rule ID and artifact it uses when it fails; the verdict and exit code do
not change.
A check never claims what it did not examine: such a part is listed in CI JSON
under the check's `not_run` (`subject`, `reason`), counted in `summary.not_run`,
and makes the top-level `complete` false (so does incomplete primitive coverage,
which SARIF reports as `executionSuccessful: false`); text prints one
`<check>: not run -- <subject>: <reason>` line and SARIF one `note`-level
`toolExecutionNotifications` entry on the invocation (never a result, so no
alert). `passed` and the exit code keep their meaning. For example,
`config-consistency` reports the deployed MCP config files as not run.
`complete` is false when any part went unexamined: a check's not-run part (the
deployed MCP config files; a drift replay skipped for a cold install cache; a
comparison whose install replay failed), the checks a stop left unrun (after a
failure under the default fail-fast, listed in the report-level `not_run`; or
after a lockfile the rest needs was refused), or incomplete primitive coverage.
Automatic `--strip` also refuses user-scoped prompt files when auditing from
`~/.apm`, even though the traversal root is the home directory. The explicit
single-file `--file` operation is unchanged.

In default mode without `security.audit.fail_on_drift`, `apm audit -f json`
keeps `passed` and `coverage.complete` `true` when a deployed file drifted or
the drift check could not run: a drifted file is not mentioned in the JSON, and
a check that could not run shows only as a warning on stderr. To gate CI, use
`apm audit --ci`, which fails on drift and when the drift replay fails. A
replay skipped because the install cache is empty does not fail it; the drift
check lists that skip under `not_run`, so run `apm install` first.

### CI gate

| Flag | Default | Description |
|---|---|---|
| `--ci` | off | Run lockfile consistency checks and drift as a CI gate. Run it from the project root: without an `apm.yml` in the current directory it fails `manifest-missing` (exit 1) instead of passing an empty audit. Cannot be combined with `--strip`, `--dry-run`, `--file`, or `PACKAGE`. |
| `--policy SOURCE` | auto | Policy source for `--ci`. Accepts `org` (auto-discover from the project's git remote), `owner/repo`, an `https://` URL, or a local file path. A local policy file is passed as `./path`; a bare `owner/repo` or `host/path` is a repository reference. A path, URL, or `owner/repo` that cannot be loaded (missing, unreachable, malformed) fails the gate with exit 1; `org` keeps the discovery default (warn unless `policy.fetch_failure_default: block`). Without `--ci` it is ignored with a warning. Under `enforcement: warn`, violating checks pass (exit 0) but show `[!]` with the dependencies or servers they name. |
| `--policy-add REF` | none | With `--ci`, add a local policy file, `https://` URL or `owner/repo` to the discovered policy or the base selected by `--policy`. Repeat to tighten in order. `org` adds nothing. An unavailable addition fails the gate (exit 1), even when discovery failures only warn. A blank ref, use without `--ci`, or combining with `--no-policy` is a usage error (exit 2). `APM_POLICY_DISABLE=1` disables all layers with a warning. |
| `--no-policy` | off | Skip policy discovery and enforcement. Not valid with `--policy` (a usage error, exit 2); under a required admin policy file it is refused (exit 1). `APM_POLICY_DISABLE=1` also disables enforcement, but it is not overridden by `--policy`: audit prints a `[!]` warning that the explicit policy was not enforced and reports `policy.enforced: false`. With `APM_POLICY_SOURCE` set and no `--policy`, a usage error (exit 2); `--policy` replaces the selected source for that audit, and the output names both. |
| `--no-cache` | off | Force a fresh policy fetch (skip the policy cache). Only relevant with policy discovery active. |
| `--no-fail-fast` | off | Run every check even after the first failure, for a full diagnostic report. |

## Examples

### Default audit (content scan plus drift)

```bash
apm audit
```

### Scan a specific installed package

```bash
apm audit owner/repo
```

### Scan an arbitrary file outside APM

```bash
apm audit --file .cursorrules
```

### Remediate findings

```bash
# Preview what --strip would remove
apm audit --strip --dry-run

# Strip critical and warning severity characters in place
apm audit --strip

# In CI, remediate first and then rerun the gate
apm audit --strip
apm audit --ci --no-drift
```

### Reports

```bash
# SARIF to stdout (for GitHub Code Scanning upload)
apm audit -f sarif

# JSON to a file
apm audit -f json -o results.json

# Markdown for a GitHub Actions step summary
apm audit -f markdown -o "$GITHUB_STEP_SUMMARY"

# Auto-detect format from extension
apm audit -o report.sarif
```

### External scanners

```bash
# Invoke SkillSpector on PATH (offline by default)
apm audit --external skillspector

# Opt into LLM-powered analysis (needs an API key; makes network calls)
apm audit --external skillspector --external-llm

# Pass allowlisted scanner flags
apm audit --external skillspector --external-args "--model gpt-4o"

# Ingest a SARIF file from any scanner
apm audit --external sarif --external-sarif report.sarif
```

### CI gate

```bash
# Default CI gate (auto-discovers org policy)
apm audit --ci

# CI gate, baseline checks only (no policy)
apm audit --ci --no-policy

# CI gate with an explicit policy source
apm audit --ci --policy org
apm audit --ci --policy ./apm-policy.yml

# Keep the discovered policy and add two stricter layers, in order
apm audit --ci --policy-add ./code.yml --policy-add ./release.yml

# Full diagnostic report (don't stop at first failure)
apm audit --ci --no-fail-fast

# CI gate as JSON or SARIF
apm audit --ci -f json
apm audit --ci -f sarif -o audit.sarif
```

For the full workflow, see [Enforce in CI](../../../enterprise/enforce-in-ci/).

## Behavior

### Discovery and prompt coverage

Whole-project audit discovers recognized primitives even without a lockfile.
Discovery is not a safety verdict: command-only hooks are listed as
discovered/untracked when appropriate, without failing the prompt check.
Each line names its ownership evidence: `recorded-file` (the lockfile claims
the file), `apm-owned-entry` (APM merged that entry into a shared hook config
such as `.claude/settings.json`), or `untracked`. A JSON field renders as
`<file> at <pointer>`. Hash and ownership checks remain independent.

User-scope replay preserves the `~/.apm/apm_modules/` layout in relative
asset links, so intact global prompts do not report drift from a scratch-path difference.

The target registry supplies the following project patterns. Patterns are
recursive inside their named directory; skill entry points are `SKILL.md`,
not every file in a skill bundle.

| Target | Prompt documents/fields | Hook definitions |
|---|---|---|
| Copilot | `.github/instructions/*.instructions.md`, `prompts/*.prompt.md`, `agents/*.agent.md`, `.github/copilot-instructions.md`; shared skills | `.github/hooks/*.json`; commands are non-prompt; flat `sessionStart` prompt handlers' `prompt` field (prompt handlers on other events are unsupported) |
| Claude | `.claude/rules/*.md`, `agents/*.md`, `commands/*.md`, `skills/**/SKILL.md` | `.claude/hooks/*.json`, `.claude/settings.json`; nested `prompt`/`agent` handlers' `prompt` field |
| Cursor | `.cursor/rules/*.mdc`, `agents/*.md`, `commands/*.md`; shared skills | `.cursor/hooks/*.json`, `.cursor/hooks.json`; flat command handlers and prompt handlers' `prompt` field; nested handlers are unsupported |
| Kiro | `.kiro/steering/*.md`, `agents/*.md`, `prompts/*.md`, `skills/**/SKILL.md` | `.kiro/hooks/*.json`; v1 `hooks[].action.prompt` for agent actions |
| Gemini | `.gemini/agents/*.md`, `commands/*.toml`: `prompt`; shared skills | `.gemini/hooks/*.json`, `.gemini/settings.json`; nested command handlers |
| Codex | `.codex/agents/*.toml`: `developer_instructions`; shared skills | `.codex/hooks.json`; nested command handlers |
| Antigravity | `.agents/rules/*.md`, skills | `.agents/hooks.json`; named containers, nested tool events and flat other events |
| Windsurf | `.windsurf/rules/*.md`, `workflows/*.md`; shared skills | none: Windsurf hooks are not supported |
| OpenCode | `.opencode/agents/*.md`, `commands/*.md`; shared skills | None |
| Grok Build / Cloud | `.grok/skills/**/SKILL.md`; Build also `rules/*.md`, `agents/*.md`, `commands/*.md` | None |
| Agent Skills, OpenClaw, Hermes | `.agents/skills/**/SKILL.md` | None |
| Copilot Cowork | `**/SKILL.md` directly under the resolved managed skills root | None |
| Copilot App | Deployed workflow prompts are SQLite rows, not filesystem primitives; this scan does not cover them | None |

Directory shorthand in a row stays under that row's target root. Shared skills
use `.agents/skills/**/SKILL.md`. A target's generated context files and
compile-family root file (`AGENTS.md`, `CLAUDE.md`, or `GEMINI.md`) are also
recognized. Global audit uses scope-resolved profiles instead: for example
Copilot's root becomes `~/.copilot` with per-file modular
`instructions/*.instructions.md` (mirroring the project-scope layout; the
legacy concatenated `copilot-instructions.md` is not tracked at user scope),
and Claude/Hermes respect their configured external roots. Primitives
unsupported in user scope are not discovered there.

Only documented prompt fields are decoded and checked in structured formats.
Command strings, referenced scripts, unrelated settings, ownership sidecars,
transcripts, history and caches are excluded from prompt scanning; hooks are
never executed. A recorded script remains non-prompt. A hook bundle's
`package.json` holding only `{"type": "commonjs"}` or `{"type": "module"}` is
Node module metadata, not a hook definition, while it still matches the hash
`apm install` recorded for it; an edited or unrecorded `package.json`, or any
other `.json` file under a hooks directory, is still read as one. Recognized unreadable,
malformed or unsupported content produces **incomplete coverage and exit 1**,
not a malicious-content finding or a clean result. This also applies with
`--no-drift` and `--no-policy`.

`--strip` refuses automatic remediation when findings involve structured/shared
configuration or external-root content, or coverage is incomplete; it leaves
all files unchanged. Review those files manually. Explicit `--file` retains
its user-directed whole-file scan and remediation behavior.

### Severity levels (content scan)

| Severity | Examples | Effect |
|---|---|---|
| Critical | Tag characters (U+E0001-E007F), bidi overrides (U+202A-E, U+2066-9), variation selectors 17-256 (U+E0100-E01EF, the Glassworm vector) | Exit `1`. Removed by `--strip`. Blocks `apm install` / `apm compile` / `apm unpack` by default. |
| Warning | Zero-width spaces and joiners (U+200B-D), variation selectors 1-15 (U+FE00-FE0E), bidi marks (U+200E-F, U+061C), invisible operators (U+2061-4), annotation markers (U+FFF9-B), deprecated formatting (U+206A-F), soft hyphen (U+00AD), mid-file BOM | Exit `2` if no critical findings. Removed by `--strip`. |
| Info | Non-breaking and unusual whitespace, emoji presentation selector (U+FE0F), ZWJ between emoji characters | Exit `0`. Shown only with `--verbose`. Preserved by `--strip`. |

### Drift detection

The default audit replays the install pipeline into a scratch tree and diffs
the result against the working tree. It catches hand-edits, missing
integrations, orphaned files, and `unrecorded` files. `orphaned` also covers a
file this machine's deployment receipt lists that no lock entry claims and that
still holds the bytes APM wrote; `apm install` or `apm prune` removes it, and
audit never modifies it. `unrecorded` applies when
replay produced the same normalized bytes as the project but no exact or
directory `deployed_files` claim covers the path. For shared merge-hook
targets, audit compares only APM-owned hook entries; user-owned hooks do not
create drift. An entry of yours identical to a package's hook counts as that
hook, unless `apm install` would adopt it; an entry that differs in any way
does not. The APM-owned sidecar is compared as JSON, ignoring object-key
order and formatting while retaining every field and list order. Changed
commands, ownership markers, or execution order still report `modified`, as
do malformed JSON, duplicate keys, and non-JSON constants (`NaN`, `Infinity`,
`-Infinity`). Install writes APM's hook entries in one order, sorted by
owning package in the slots they hold, whatever order the packages were
added, so incremental `apm install <pkg>` runs match a full install; your
own entries and events keep their places. `unrecorded` findings fail
`--ci`; run `apm install`, then commit the regenerated `apm.lock.yaml`.

A file an older APM rendered in a shape a newer release replaced is
**stale**, not drift: for example, a Copilot hook file APM 0.39.x wrote as
nested groups before the flat entry shape. Audit reports a file as stale only
when its lock hash matches its bytes **and** its bytes equal a retired
renderer's output for the same locked inputs; a matching lock hash alone is
never enough, since one commit can edit a file and its lock hash together.
`apm audit --ci` prints one warning per stale file,
`<path>: rendered by an older apm; run 'apm install' to render it in the current shape`,
in a `stale-render` check that passes with `"warned": true`, so a stale file
alone does not fail the gate (SARIF omits it, although it reports other warn-mode checks).
`apm install --frozen` keeps such a file unchanged in the same way. Run `apm install` to re-render it. Edited bytes,
a missing lock entry, or a shape no retired renderer produces stay failing
drift.

Drift is whole-project only; `--file` and explicit `PACKAGE` runs skip it.
Use `--no-drift` to opt out with reduced coverage. In bare `apm audit`, drift
findings are advisory by default and render as `[!] Drift detected`. With
`security.audit.fail_on_drift: true`, a failed drift check (including one that
could not run) promotes the audit to exit `1` and drift renders as `[x]`. An advisory cache-miss skip remains non-failing
(see [Exit codes](#exit-codes)).
When drift fails and the org policy cannot be resolved, the audit says so:
`[x] Org policy could not be resolved; fail_on_drift could not be applied: <cause>`
with exit `1` when the project requires the policy (`policy.fetch_failure_default: block`).
Some outcomes always exit `1`, even under `warn`: a rejected inheritance chain
(cycle, cross-host `extends`, or too deep), a policy hash mismatch, and an
ambiguous git remote. Any other unresolved policy prints a `[!]` notice and
drift stays advisory.

Bare `apm audit` keeps replay cache-only, so a cache miss produces an
informational skip. `apm audit --ci` instead self-hydrates one lock-pinned
scratch replay through `install/audit_replay.py`; materialization failures
fail closed without mutating the checkout. Replay fetches each Git dependency
over the transport its declaring `apm.yml` states, as install does: a
`git@host:...` or `ssh://` dependency replays over SSH, and shorthand follows
the usual [transport selection](../../../consumer/install-packages/#transport-selection).

### Missing apm_modules link targets

In text output, a deployed file that links into `apm_modules/` at a missing target
(for example after a fresh clone) gets one warning naming the file, the target and
the remedy, `apm install`. It does not change the exit code.

### Deployment-owner integrity

Before content scanning or drift, both modes validate the lockfile's
canonical `deployments` rows: every `owners` entry and the `active_owner`
must resolve to a current lock dependency key, the workspace self-owner
(`.`), or `local-bundle`. A stale reference -- typically left behind when a
dependency was removed without running `apm prune` -- is a hard failure,
not drift: it always exits `1`, in bare `apm audit` and `--ci` alike, and
is reported under the `deployment-ledger-owners` check ID in `--ci` output.
The finding names the owning locator and its invalid owner(s) with one
remediation: `Run 'apm prune' to repair the invalid deployment ownership
records, then rerun 'apm audit'.` `--strip` refuses to
modify content while any owner reference is invalid. Stale owner rows never
authorize deleting files -- only `apm prune` reconciles them, and only ever
as metadata repair; see [`apm prune`](../prune/#canonical-deployment-ownership).

### Generated-file marking

In a git repository, both modes compare the APM block in the repository-root
`.gitattributes` with the files `apm.lock.yaml` records as deployed. A stale or
damaged block, or a missing one in a repository opted in with
`# apm: generated-marking on`, is reported as one `generated-marking` warning: a `[!]`
line in text mode, a `"warned": true` check in `--ci` JSON and a
`warning`-level result in SARIF. It never changes the exit code. Run
`apm install` to refresh the block; a repository whose `.gitattributes` holds
`# apm: generated-marking off` gets no finding. See
[Mark deployed files as generated](../../../consumer/install-packages/#mark-deployed-files-as-generated).

### CI checks (`--ci`)

`--ci` runs the baseline lockfile consistency checks defined in `src/apm_cli/policy/ci_checks.py`: removed `<VAR>` MCP placeholders in `apm.yml` (the same refusal as `apm install`), lockfile presence, canonical deployment-owner integrity (`deployment-ledger-owners`), legacy hash mirror agreement with the `deployments` ledger (`lockfile-mirror-consistent`), ref consistency, every dependency's deployed files and skill folders recorded (`lockfile-records-deployments`, listed only when it fails), deployed-files presence, no orphaned packages, skill-subset consistency, MCP config consistency, content integrity, and an advisory `includes` consent check. A lockfile is required when `apm.yml` declares APM or MCP dependencies. For an MCP-only project, normal [`apm install`](../install/#behavior) creates or repairs the resolved MCP lock state; frozen install fails without writing when that state is missing or stale. Content integrity scans hidden Unicode across the whole-project deployed-file scope and checks SHA-256 drift only where the lockfile provides a baseline. Drift replay runs alongside and contributes to the exit code unless `--no-drift` is set; `--no-drift` never disables hidden-Unicode scanning. On a cold cache, CI mode self-hydrates a scratch install from the lockfile pins instead of reporting a green skip, so setup-only CI can still catch stale committed deployed files without rewriting the checkout. Audit also reports `unrecorded` drift when replay produces governed files that no lockfile entry claims. Missing gitignored deployed outputs do not fail `deployed-files-present`; audit-only CI can pass without them, but lacks deployed-byte integrity and drift coverage when no outputs are committed. Use full-install CI when those outputs need to be materialized. With policy discovery active, declared policy rules are evaluated against the resolved manifest. See [Baseline CI checks](../../baseline-checks/) for the full reference.

### Mutual exclusions

- `--no-drift` cannot be combined with `--strip` or `--file`.
- `--ci` cannot be combined with `--strip`, `--dry-run`, `--file`, or `PACKAGE`.
- `--ci` does not support `--format markdown`.
- `--format json`, `sarif` or `markdown` (including a format inferred from `--output`) cannot be combined with `--strip` or `--dry-run`.
- `--external` cannot be combined with `--strip`, `--dry-run`, or `--ci`; `--external-sarif` requires `--external sarif`; `--external-llm` / `--no-external-llm` and `--external-args` require `--external`.

## Exit codes

### Content scan mode

| Code | Meaning |
|---|---|
| `0` | Clean, info-only findings, advisory drift without `security.audit.fail_on_drift`, an advisory cache-miss skip, or successful `--strip`. |
| `1` | Critical findings, `PACKAGE` not installed, incomplete primitive coverage (including unreadable parents), refused `--strip` remediation, invalid canonical deployment-owner references, drift-check failures promoted by `security.audit.fail_on_drift` or by a required org policy that cannot be resolved, or (except with `--file`) an `apm.lock.yaml` in an unsupported lockfile format. A lockfile written by a newer APM in a supported format only warns. Also an unexpected error; with `--format json` it prints the JSON error document below. |
| `2` | Warning-only findings, or usage error (mutually exclusive flags). |
| `3` | Configuration or infrastructure error (feature not enabled, scanner not found, malformed SARIF). |

### CI gate mode (`--ci`)

| Code | Meaning |
|---|---|
| `0` | All checks passed. Warned checks, such as `stale-render`, do not fail the gate. |
| `1` | An interrupted install is not settled yet (the message names the one command that finishes it), one or more checks failed (including deployment-owner integrity, drift, hash drift, or policy violations), an explicit `--policy` source could not be loaded, a required org policy (`policy.fetch_failure_default: block`) could not be resolved, `apm.lock.yaml` is in an unsupported lockfile format, or a newer APM wrote fields to `apm.lock.yaml` that this APM does not know (the message names them). Also an unexpected error; with `--format json` it prints the JSON error document below. |
| `2` | Usage error, such as `--policy` with `--no-policy`, `--ci` with `--strip`, or `--no-policy` while `APM_POLICY_SOURCE` selects the source. |

**Lockfile written by a newer APM.** Plain `apm audit` warns once and evaluates. `apm audit --ci` exits 1 when the newer APM wrote fields this APM does not know, and names them: an older APM cannot certify data it does not understand. Upgrade APM in CI; see [Compatibility](../../compatibility/).

With `--format json`, an error that ends the audit before it writes a report prints one JSON document on stdout instead of plain text and keeps its exit code (1, or 3 for an external-scanner error), including a lockfile APM refuses to read and an explicit `--policy` that cannot load: `{"schema_version": 1, "ok": false, "errors": [{"code": "<error type>", "message": "<message>"}]}`. A usage error (exit 2) prints plain usage text, and a report whose checks fail is that report, not an error document.

CI JSON includes a top-level `policy` object (`enforced`, `source`, `enforcement`); SARIF has it under `runs[0].invocations[0].properties.policy`. `enforced: false` means no policy checks ran.

A CI JSON check with failed or warned policy violations (including a warning a check passes with, such as `mcp.self_defined: warn`) carries `policy_attribution`: one row per violation and triggering rule, in detail order. Each row has:

- `detail_index`: index into the check's `details`, or `null` for a check-level violation.
- `rule`: the policy field, such as `dependencies.deny`.
- `basis` and `sources`: `sources` are positions in `policy.chain` (root first, each `--policy-add` layer after the base), or `[0]` for a single `policy.source`. `direct` names the policies that authored the exact `deny`/`require` entry, the winning value of a limit or switch (every tie), or each allow list that rejects the subject on its own. `joint` names every allow list when only their intersection rejects it. `default` means a built-in default decided it; `unknown` means APM cannot prove the author, for example a composition reported without `policy.chain` or a policy cached by an older APM. Both have empty `sources`.

Clean, skipped and non-policy checks have no `policy_attribution`. Text and SARIF output are unchanged.

A failing CI JSON check can carry `remediation`: the structured advice that clears it, with `id`, `command` (the exact `apm` command line), `fixes` (the state it clears) and optional `before` (a manual step first, such as deleting edited files) and `then` (a step after it succeeds). `remediations` lists every applicable remediation; `remediation` is the first. The text message renders the same advice.

```json
{"name": "lockfile-exists", "passed": false, "remediation": {"id": "lockfile-missing", "command": "apm install", "fixes": "generate apm.lock.yaml"}}
```

## Related

- [`apm install`](../install/) -- the built-in scan that blocks critical findings before deployment.
- [`apm export-patch`](../export-patch/) -- turn the `modified` drift this reports into upstream patches.
- [`apm prune`](../prune/) -- reconciles the canonical deployment-owner references this check validates.
- [Drift and secure by default](../../../enterprise/drift-detection/) -- consumer-side overview of the two-layer security model.
- [Enforce in CI](../../../enterprise/enforce-in-ci/) -- wiring `apm audit --ci` into branch protection.
