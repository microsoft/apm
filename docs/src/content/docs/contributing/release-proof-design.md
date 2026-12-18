---
title: "Release proof design"
description: "Design for the target-acceptance, upgrade-from-last-tag, remedy-execution and evidence-validity lanes that prove every frozen surface on each release (#6277)."
sidebar:
  order: 4
---

This page is the design that
[#6277](https://github.com/microsoft/apm/issues/6277) requires before any lane
code lands
([scope record](https://github.com/microsoft/apm/issues/6277#issuecomment-7698686964)).
It says, for every frozen surface, which test proves it on a release, what each
test asserts, and which past defect each lane must catch first.

- **Frozen surfaces** are the seven listed on the compatibility guarantees page
  ([#6273](https://github.com/microsoft/apm/issues/6273), PR
  [#6301](https://github.com/microsoft/apm/pull/6301),
  `docs/src/content/docs/reference/compatibility-guarantees.md`).
- **Out of scope:** new product behavior, experimental and other non-frozen
  surfaces (`copilot-app`, `copilot-cowork`, `grok-cloud`, `openclaw`, `apm
  experimental`), performance budgets
  ([#6279](https://github.com/microsoft/apm/issues/6279)) and OpenAPM
  specification conformance.
- **Status:** design. Each lane lands in its own PR, in the order at the end of
  this page, with red-first evidence on its named defect.

## The four lanes

```mermaid
flowchart LR
  C[Candidate build<br/>wheel or packaged binary] --> L[tests/utils/apm_launcher.py<br/>apm_command]
  P[Previous release<br/>verified wheel or binary] --> L
  L --> A[Lane 1<br/>target acceptance]
  L --> U[Lane 2<br/>upgrade from last tag]
  L --> R[Lane 3<br/>remedy execution]
  A --> E[Lane 4<br/>evidence validity:<br/>cell counts + negative controls]
  U --> E
  R --> E
  E --> V[release-proof.json<br/>attached to the release]
  V --> S[1.0 scorecard<br/>issue 6272]
```

| Lane | Question it answers | Runs on | Fails when |
|---|---|---|---|
| 1. Target acceptance | Does each supported harness, at its load-tested floor, load what APM deployed? | PR (path filter, listing cells), nightly on main, release | a cell diverges from `expected.json`, a pinned CLI is missing, or a release cell is `BLOCKED` |
| 2. Upgrade from last tag | Does state written by the previous release survive `apm install`, `apm update` and `apm audit --ci` on the candidate, and match a fresh install? | PR (one world), nightly (all worlds x OS), release | any oracle U1 to U4 fails outside the reviewed allowlist |
| 3. Remedy execution | Does every remedy the CLI prints run and reach its stated outcome? | PR (journeys), nightly, release | an inventoried remedy has no executing step, or its step fails |
| 4. Evidence validity | Did the other lanes actually run, and can their oracles go red? | every run of lanes 1 to 3 | executed cells are zero or fewer than expected, or a negative control stays green |

## Shared rules

**Launch.** Every lane starts APM through `apm_command()` in
`tests/utils/apm_launcher.py` (PR
[#6346](https://github.com/microsoft/apm/pull/6346) for
[#6295](https://github.com/microsoft/apm/issues/6295), not merged yet). Never
`python -m apm_cli.cli`, never `PATH`.

- **Candidate:** the packaged binary through `APM_BINARY_PATH` on release and
  nightly runs; the checked console script of the `uv` environment on PRs.
- **Previous release:** `apm_command(venv=...)` on a clean venv holding the
  PyPI wheel of that tag, or `apm_command(env={"APM_BINARY_PATH": ...})` on the
  release binary, verified against the release's own `.sha256` asset (as
  `tests/integration/test_lock_v4_previous_release_refusal_lifecycle.py` does
  for 0.36.1).
- **Fault injection** for negative controls: `apm_command(instrumented=True)`
  with `preloaded_env()`, so a seeded defect still enters through the shipped
  entrypoint and never writes a verdict record.
- **Gap to close first:** `scripts/real_harness/probe.py` (lines 353 and 832)
  reads `APM_BIN` and falls back to `apm` on `PATH`. PR #6346 does not touch
  it. The first follow-up PR moves it onto the launcher, and the architecture
  rule `contracts-tests-shipped-entrypoint-launch` covers `scripts/real_harness/`
  with no allowlist entry.

**Hermetic worlds.** Isolated `HOME` and `APM_HOME`, local git remotes and local
marketplaces, policy on (no `--no-policy` unless policy is the subject), as the
lifecycle skill requires (`.apm/skills/apm-lifecycle-tests/SKILL.md`, Step 4).
Real harness credentials follow the existing trust model: Copilot session cells
use the run's `GITHUB_TOKEN` only on main and release runs (PR
[#6326](https://github.com/microsoft/apm/pull/6326)); Claude Code never reaches
a model.

**Required, not optional.** A missing pinned CLI fails the cell, as
`APM_REQUIRE_CODEX` already does in the full lifecycle job
(`.github/workflows/lifecycle-journeys.yml`, step "Install the pinned Codex
CLI"; `tests/lifecycle/world/test_world.py`, `_use_qualified_codex`). `BLOCKED`
(no credential) is tolerated only on PR runs, where the trust model forbids the
token; on nightly and release runs the check runs with `--fail-blocked` (#6326).
The release workflow (`build-release.yml`) gets a `release-proof` job that runs
lanes 1 to 3 against the exact release binary; publishing needs it green.

## Frozen surface x lane

| Frozen surface | Lane 1: harness loads | Lane 2: upgrade oracle | Lane 3: remedies | Lane 4: seeded defect |
|---|---|---|---|---|
| `apm.yml` | n/a (harnesses do not read it) | U1: bytes unchanged after `apm install`, unknown top-level key kept | hints that edit the manifest (for example `--skill` remedies) | candidate drops an unknown key |
| `apm.lock.yaml` | n/a | U1: equal modulo the allowlist; U4: the previous release reads the candidate's lock | drift and frozen remedies (`apm install`, `apm install --frozen`) | candidate writes a field outside the allowlist |
| CLI commands, flags, exit codes | n/a | U3: `install`, `install --frozen`, `update`, `audit --ci`, `list` exit as under the previous release | every printed `apm ...` remedy runs as printed | one word changed at an emit site |
| `--json` output | n/a | U3: `apm list --format json` parses with the same shape and `schema_version` | n/a | `schema_version` bumped in a patch |
| Primitive formats | skills, hooks, MCP servers, instructions load | U1: deployed bytes equal for every primitive | n/a | one primitive deployed in the wrong shape |
| What APM writes per harness | core of the lane, per target below | U1 + U2: deployed paths and bytes equal per target, and equal to the fresh control | target-specific hints (for example the post-install compile reminder) | revert of #6162 (Copilot hook shape) |
| `apm-policy.yml` | n/a (harness managed settings are #5750, not APM policy) | U3: `audit --ci` verdict and exit equal on a policy world | policy remedy lines | a policy field ignored by the candidate |

## Lane 1: target acceptance

Extends the existing real-harness lane (`.github/workflows/real-harness.yml`,
`scripts/real_harness/probe.py`, `scripts/real_harness/expected.json`; epic
[#5197](https://github.com/microsoft/apm/issues/5197),
[record](https://github.com/microsoft/apm/issues/5197#issuecomment-7116758241)).
Today it proves that native plugins load (a SessionStart hook marker, an MCP
JSON-RPC log, the skill in a listing). It does not cover ordinary package
primitives deployed into target roots, which is where #6061 escaped.

**What changes.**

- A second fixture package, `rh-deploy`, with one skill, one hook, one stdio MCP
  server and one instruction, each carrying a unique nonce. APM installs it the
  ordinary way (`apm install`, no plugin format) into each target's root.
  Install never writes root context files (`CLAUDE.md`, `AGENTS.md`,
  `GEMINI.md`; `src/apm_cli/install/phases/finalize.py`,
  `_hint_project_compile_needed`), so instruction cells run a scope-matched
  `apm compile` through the launcher first.
- A new cell family `<target>-deploy-<primitive>-<scope>` in `expected.json`,
  next to today's plugin cells.
- One owner file, `scripts/real_harness/targets.json`: per target the CLI, the
  package and lockfile pin directory, the load-tested floor and the latest pin.
  The load-tested floor is the lane's oldest pin, re-proven on each release
  (claude 2.1.323, copilot 1.0.106, pi 1.6.0 today); the targets matrix says
  "tested at" that version. It is not a minimum-supported version and adds no
  frozen surface. Codex keeps its code-declared minimum
  (`MINIMUM_CODEX_VERSION = "0.163.0"`, `src/apm_cli/codex_plugins/client.py:22`)
  as its floor.
- Each target runs at its load-tested floor (required) and its latest pin (required). A
  log-only "npm latest" leg, as Pi has today, warns before a pin bump.

**Load signals per target.** "Existing" means `probe.py` already asserts it
for plugins; "new" means this lane adds it; "to confirm" means the lane PR must
show the signal works at the load-tested floor before the cell counts.

| Target | Pinned CLI | Skills | Hooks | MCP servers | Instructions |
|---|---|---|---|---|---|
| claude | `@anthropic-ai/claude-code` (npm lockfile pin) | init event lists the skill (existing) | SessionStart marker (existing) | JSON-RPC handshake log (existing) | new: a local stub at `ANTHROPIC_BASE_URL` captures the request; the `CLAUDE.md` nonce is in the system prompt |
| copilot | `@github/copilot` (npm lockfile pin) | `copilot skill list` (existing) | new: sessionStart marker from `.github/hooks/<pkg>-<file>.json` (#6061) | JSON-RPC log (existing, session cell) | new: session cell, the model echoes the instruction nonce (token from #6326) |
| pi | `@earendil-works/pi-coding-agent` (npm lockfile pin) | RPC `get_commands` (existing) | n/a (target has no hooks) | to confirm: `mcp.json` server starts | to confirm: compiled `AGENTS.md` nonce (`compile_family="agents"`, `src/apm_cli/core/target_catalog.py`) |
| codex | `@openai/codex` at 0.163.0 | to confirm | to confirm: hook marker | to confirm: JSON-RPC log | to confirm: request capture through a provider `base_url` |
| gemini | `@google/gemini-cli` | to confirm | to confirm | to confirm | to confirm: request capture |
| opencode | `opencode-ai` | to confirm | n/a | to confirm | to confirm: compiled `AGENTS.md` nonce (`compile_family="agents"`) |

**Limits (no pinnable CLI today).** Each is named on the targets matrix as
"not load-tested":

| Target | Why |
|---|---|
| windsurf, antigravity | IDE only; no headless CLI to pin |
| intellij | IDE plugin; APM configures MCP only |
| agent-skills | a directory convention, not a harness; covered through the harnesses that read `.agents/skills/` |
| grok-bot | hosted agent; no local CLI |
| cursor, kiro, grok-build, hermes | no vendor-published, version-pinnable package verified yet (npm names found are not vendor-owned or not verified). Each becomes a lane target when a pin is verified, and stays a limit until then |
| copilot in VS Code | the `copilot` target is load-tested through Copilot CLI only |

**Red-first evidence: #6061.** Dispatch the lane with candidate = v0.40.1 (the
release binary, through the launcher). The cell `copilot-deploy-hook-project`
must report DOES NOT LOAD while a vendor-format control hook in the same folder
LOADS, so the lane fails. With the candidate at or after #6162 (flat Copilot
hook entries) the cell LOADS. Both runs are linked in the lane PR.

**Negative controls.** (a) The vendor control hook proves the cell can see a
load. (b) An instrumented candidate that writes the Claude nested hook shape for
Copilot (a `preloaded_env` patch of the hook writer) must turn the cell red.

**Children of #5197 closed by this lane.**

| Issue | Delivered as |
|---|---|
| [#5752](https://github.com/microsoft/apm/issues/5752) durable evidence | each run writes `release-proof.json` (artifact digest, harness version, format, scope, conditions, run id, verdict) and the release job attaches it to the release |
| [#5751](https://github.com/microsoft/apm/issues/5751) `apm list` agrees | a cross-check oracle per cell: `apm list -f json` path, version and digest against what the harness reports; `unknown` never counts as a mismatch |
| [#5750](https://github.com/microsoft/apm/issues/5750) strict mode | a `policy` cell dimension (permissive, remote-only, managed-disabled) with a vendor positive control |
| [#5749](https://github.com/microsoft/apm/issues/5749) upgrade and rollback | session cells after each step of a v1 -> v2 -> rollback journey, reusing lane 2's producer worlds |

## Lane 2: upgrade from last tag

Delivers O17 from [#5515](https://github.com/microsoft/apm/issues/5515). O18
(kill points per journaled phase) is crash safety, not upgrade, and stays open
on #5515 outside this design.

**Producers.** A script resolves, from the candidate version, the previous
release tag (N-1) and the last patch of the previous minor. Once 0.41.0 ships,
the first frozen release joins the matrix. PRs run N-1 on Linux with one world;
nightly and release run every producer x world on Linux, macOS and Windows.

**Worlds.** One hermetic project per frozen surface, under
`tests/lifecycle/upgrade/worlds/`, each with a project and a user-scope (`-g`)
variant so receipts and records in `APM_HOME` are written too:

| World | Holds |
|---|---|
| `manifest` | `apm.yml` using every schema field plus an unknown top-level key |
| `primitives` | a package with skills, agents, instructions, prompts, hooks and MCP config |
| `targets` | `targets:` naming every supported, non-experimental target |
| `skills-repo` | a skill repository with `skills/<name>/`, `.claude/skills/` and a nested same-name copy (the 0.40.2 trap) |
| `policy` | an `apm-policy.yml` using every policy field |

**Run.**

The same command sequence runs everywhere, each command on its own copy of the
state it starts from, recording exit code, stdout and stderr: `apm install`,
`apm install --frozen`, `apm update`, `apm audit --ci` and
`apm list --format json`.

1. The producer runs `apm install`, then the sequence on copies of its own
   state. This is the baseline.
2. The candidate runs the sequence on copies of the producer's state.
3. Control: a fresh copy of the same `apm.yml` and remotes; the candidate runs
   the sequence.
4. The producer runs `apm install --frozen` and `apm audit --ci` on the
   candidate's state.

**Oracles.**

| Id | Asserts |
|---|---|
| U1 no churn | after the candidate's `apm install`, `apm.yml` bytes are equal; `apm.lock.yaml` is equal except for fields in the allowlist; every deployed file has the same bytes and none is added or removed |
| U2 control equality | the upgraded state equals the fresh control: deployed paths and bytes per target, lockfile semantic content |
| U3 exit parity | each command in step 2 exits as the same command did in step 1; `apm audit --ci` exits 0; the `apm list --format json` payloads have the same shape and `schema_version` |
| U4a frozen tolerance | in step 4, the producer's `apm install --frozen` exits 0, or, when `lockfile_version` advanced, exits 1 with the documented "Unsupported lockfile version" refusal and writes nothing (the compatibility page rules) |
| U4b audit certification | in step 4, the producer's `apm audit --ci` exits 0; or exits 1 with the documented "cannot certify ... records fields this APM does not know" refusal (`certification_refusal`, `src/apm_cli/deps/lockfile_generator.py`) naming only fields the allowlist marks as reviewed additive deltas; or, under the U4a condition (`lockfile_version` advanced), exits 1 with the "Unsupported lockfile version" refusal and writes nothing, since a producer that cannot read the format never reaches the field check (`tests/integration/test_unsupported_lockfile_version_lifecycle.py`) |

The allowlist, `tests/lifecycle/upgrade/allowed_deltas.yaml`, names each field
or path, the reason, the release and whether it is an additive lock field
(the only kind U4b tolerates). It cannot grow without review: a ratchet
like `scripts/check_obligation_status_ratchet.py` compares it to the base ref.

**Red-first evidence: the 0.40.2 skills change.** Producer v0.40.1, candidate
v0.40.2, world `skills-repo`: U1 fails (the deployed skill set grows with
`.claude/skills/` and nested skills, and the nested copy removes or blocks
`skills/foo`), and U4b fails (v0.40.1 cannot certify a lock that records
`skill_paths`, which no reviewed allowlist entry covers). With candidate v0.40.3 (fix in
[#6105](https://github.com/microsoft/apm/pull/6105)) both pass. The pair
(v0.40.1, v0.40.2) stays in the nightly matrix as an expected-red cell, so the
oracle keeps proving it can fail.

## Lane 3: remedy execution

The journey runner already executes advice: a red step's `remediate` actions
(O8a) and `diagnose` advice (O8b), with `remediate_from` for advice printed by
an earlier step (`tests/lifecycle/journeys/test_journeys.py`, `_advice_problems`
and `_remediate`; example `consumer/J12-drift-recovery.yaml`). What is missing
is the inventory: nothing says which remedies exist, so a new one ships
unexecuted.

**Inventory, mechanically.**

- `scripts/remedy_inventory.py` walks the AST of `src/apm_cli/` from three
  sources, independent of the words that introduce a command:
  - the remediation catalog (`src/apm_cli/core/remediation.py`, `catalog()`):
    each catalog id, and every site that renders it (for example
    `LOCKFILE_MISSING.clause()`);
  - the arguments of console and logging helpers (`_rich_info`,
    `_rich_warning`, `_rich_error`, `_rich_echo`, `CommandLogger` methods,
    `DiagnosticCollector` entries) and Rich markup, after stripping markup tags;
  - every other string constant, f-string and `.format()` template.

  A row is any emitted template that contains a command starting with `apm `,
  whatever its lead (`Run`, `Execute with`, `Review:`, `Approve them:` as in
  `src/apm_cli/commands/approve.py`, `[>]` advice). A crude `grep` today finds
  about 80 candidate lines in 24 modules; the AST walk replaces it.
- It writes `tests/quality/remedy_inventory.json`: one row per emit site
  (`file::qualname`, command template, placeholders such as `<value>`), plus
  the executing step (`journey id:step` or test node) and the stated outcome
  (for example "deployed set gains NAME and keeps the others").
- A quality test regenerates the inventory and fails on drift, and fails when
  a row has neither an executing step nor a `known` entry citing an open issue
  (the `tests/quality/known_cell_issues.py` mechanism). The unmapped count is
  recorded by the inventory's first run and ratcheted from then on at the base
  ref: it can only fall.

**Execution.** Each journey `advice` is matched to its inventory row and runs
as printed, with placeholders replaced by journey-declared values. The step
then asserts the row's stated outcome on durable state, not on output text, and
the oracle emits a receipt that credits the row.

**Red-first evidence: the run hint fixed in
[#6287](https://github.com/microsoft/apm/pull/6287).** At the parent of the fix,
`apm preview` printed `Execute with: apm run review --param 'target=[REDACTED]'`.
The inventory row for that emit site (`src/apm_cli/commands/run.py`) maps to a
step in `consumer/J13-run-scripts.yaml`; executing the hint runs the script
with the literal `[REDACTED]` value, so its outcome assertion fails. At the fix,
the hint prints `<value>`, the journey replaces it and the outcome holds.
`apm run` is experimental, so its rows prove the inventory mechanism only; the
rows that count for the frozen CLI surface are the non-experimental commands.

**Negative controls.** (a) An emit-site mutation (one word of the printed
command changed) turns the step red with no receipt, as `references/oracles.md`
in the lifecycle skill requires for diagnostics. (b) A fixture module with an
unmapped remedy turns the inventory check red.

## Lane 4: evidence validity

**Executed cell counts.** Every lane writes `cells.json`: expected, executed,
passed, known-red and blocked counts, and the list of expected cells that did
not run. The expected set comes from committed sources, never from what ran:
`expected.json` x the pins in `targets.json` for lane 1; producers x worlds x OS
for lane 2; the inventory rows for lane 3. The lane fails when executed is zero,
when it is lower than expected, or when an expected cell is missing. The summary
line is the same everywhere: `[i] cells: expected N, executed N, passed N,
known-red N, blocked N`.

Today's gap, closed in the first follow-up PR: `probe.py check`
(`scripts/real_harness/probe.py`, `check`) iterates only over the `cell.json`
files a run produced, so a run that produced none, or skipped a harness,
passes.

**Negative controls.** Every oracle registers at least one seeded defect that
must turn it red:

| Oracle | Seeded defect |
|---|---|
| Lane 1 load cells | candidate patched to write the wrong hook shape; a primitive omitted from the fixture |
| Lane 1 count check | one expected cell deleted from the run output |
| U1 to U4 | candidate patched to rewrite one deployed file, drop an unknown key, or add an unlisted lock field; the kept (v0.40.1, v0.40.2) pair |
| Lane 3 remedies | one word changed at an emit site; an unmapped remedy fixture |
| Lifecycle journey oracles | [#5511](https://github.com/microsoft/apm/issues/5511) seed corpus (escaped bugs re-applied as patches) |

Controls run on the PR tier for the oracle they cover and nightly for all of
them, reusing the survivor baseline and `--negative-control` mode of
`scripts/run_mutation_pilot.py`. A control that stays green fails the run.
[#5510](https://github.com/microsoft/apm/issues/5510) supplies the single owner
of which oracles apply to a journey step (`effective_oracles`), which the
lifecycle-based lanes 2 and 3 use as their expected count.

## Issue map

| Issue | Lane that closes it |
|---|---|
| [#5510](https://github.com/microsoft/apm/issues/5510) promise engine foundation | Lane 4 (expected oracle set and baseline ceiling) |
| [#5511](https://github.com/microsoft/apm/issues/5511) oracle adequacy gate | Lane 4 (negative controls, receipt dimensions) |
| [#5515](https://github.com/microsoft/apm/issues/5515) upgrade and crash promises | Lane 2 (O17); O18 stays open |
| [#5749](https://github.com/microsoft/apm/issues/5749) plugin upgrade and rollback | Lane 1 on lane 2 worlds |
| [#5750](https://github.com/microsoft/apm/issues/5750) strict-mode cells | Lane 1 |
| [#5751](https://github.com/microsoft/apm/issues/5751) `apm list` agrees with harnesses | Lane 1 |
| [#5752](https://github.com/microsoft/apm/issues/5752) durable evidence per packed plugin | Lane 1 (release attachment) |

## Follow-up PRs, in order

Each PR lands with its red-first evidence and its negative control. All depend
on #6346 merging.

| # | Issue | PR delivers | Needs |
|---|---|---|---|
| 1 | #6277 | real-harness on the launcher; `cells.json` and the missing-cell check in `probe.py check` | #6346 |
| 2 | #5510 | `effective_oracles` owner and baseline ceiling | none |
| 3 | #5511 | negative-control registry and adequacy report | 2 |
| 4 | #6277 | lane 1: `rh-deploy` fixture, `targets.json` load-tested floors, Codex pin, red-first on #6061 | 1 |
| 5 | #5515 | lane 2: producers, worlds, U1 to U4, allowlist, red-first on 0.40.2 | 3 |
| 6 | #6277 | lane 3: remedy inventory and journey mapping, red-first on #6287 | 3 |
| 7 | #5752 | `release-proof.json` and the `release-proof` job in `build-release.yml` | 4, 5, 6 |
| 8 | #5751 | `apm list` cross-check oracle | 4 |
| 9 | #5749 | upgrade and rollback session cells | 4, 5 |
| 10 | #5750 | strict-mode policy cells | 4 |
| 11 | #6277 | gemini and opencode pins, link the lanes from the #6272 scorecard | 4 |

#6277 closes when PR 11 lands and QL signs, per the scope record.
