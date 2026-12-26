---
title: "Development Guide"
description: "APM development setup, testing, coding guardrails, and extension recipes."
sidebar:
  order: 1
---

Start with [CONTRIBUTING.md](https://github.com/microsoft/apm/blob/main/CONTRIBUTING.md)
for issue-first scope approval, PR eligibility, small corrections, private
security reporting, and the transition for existing contributions. To list your
organization, follow
[Adding your organization to ADOPTERS.md](https://github.com/microsoft/apm/blob/main/CONTRIBUTING.md#adding-your-organization-to-adoptersmd):
no issue or scope record needed.
[GOVERNANCE.md](https://github.com/microsoft/apm/blob/main/GOVERNANCE.md) names
the responsible human maintainers and explains decisions and responsibilities.
The [public maintainer roster](https://github.com/microsoft/apm/blob/main/MAINTAINERS.md)
lists names, GitHub IDs, and affiliations. See
[contributor credit](https://github.com/microsoft/apm/blob/main/CONTRIBUTING.md#contributors)
in the contribution guide.
The [roadmap and release planning model](https://github.com/microsoft/apm/blob/main/GOVERNANCE.md#roadmap-and-release-planning)
separates priorities from scope approval and release targets. Follow the public
[Roadmap](https://github.com/orgs/microsoft/projects/2304/views/5) for current
Now / Next / Later priorities, organized by pillar (Consume, Produce, Govern,
Open ecosystem, Foundations) and epic.
Those root documents own contribution policy; this guide covers technical work
within the approved scope. Reporting and investigation need no prior permission.

## Development Environment

This project uses uv to manage Python environments and dependencies:

```bash
# Clone the repository
git clone https://github.com/microsoft/apm.git
cd apm

# Install all dependencies (creates .venv automatically)
uv sync --extra dev
```

For binary builds, install the locked build tools with
`uv sync --frozen --extra dev --extra build`. PyInstaller 6.17 or newer is
required for compatibility with setuptools 83, which no longer provides
`pkg_resources`.

## Optional agent tools

No AI tool, harness, or repository skill is required to contribute. APM
dogfoods its own primitives from
[`.apm/skills/`](https://github.com/microsoft/apm/tree/main/.apm/skills) and
[`.apm/agents/`](https://github.com/microsoft/apm/tree/main/.apm/agents), with
local package dependencies declared in
[`apm.yml`](https://github.com/microsoft/apm/blob/main/apm.yml).
Automated recommendations are advisory, not scope approval or a substitute
for human review.

Issue triage produces a recommendation and a **proposed** scope, done-when,
exclusions, and review-needs brief. Maintainers still decide acceptance,
priority, contributor invitations, and milestones. The
[triage label contract](https://github.com/microsoft/apm/blob/main/packages/autopilot/autopilot-issue-triage-worker/assets/label-contract.json)
separates those decisions from advisory processing. During compatibility
rollout, both `status/triaged` and `triage/recommended` mean completed
automated advice, not human review. Sweep fetch excludes those labels
so already-advised open issues and PRs are not re-listed. The new writer
uses `triage/recommended` after the canonical label is provisioned and
this code is deployed. Do not write `status/triaged`.
`status/needs-triage` can remain after advice while awaiting a human decision.
No label or milestone migration is performed by the advisory workflow.
PR triage may recommend deferral in its advisory comment, but applying
`status/deferred` remains a human decision. Issue-triage and PR-review workers
also stop and report missing active companion personas under
`.github/agents/` rather than silently omitting a required lens.

A maintainer applies the `regression` label only after a human confirms the
issue worked in the previous release and broke in this one, with an evidence
link in the issue; automated triage never applies it. The 1.0 scorecard
(`scripts/release_scorecard.py`) counts only labelled issues as regressions.
A filled "Last working release" line makes an issue a candidate, not a
regression.

The scheduled Triage Panel (also used by a blank manual dispatch) fetches
labels and complete comments before selecting at most five issues. It
excludes accepted/declined issues and any issue with an `apm-scope:v1`
marker, uses the repository default Copilot model
(`GH_AW_MODEL_AGENT_COPILOT`, else `auto`), and must account for every selected issue
within the 30-minute job timeout. Read failures stop selection rather than
turning incomplete evidence into an empty queue. Explicit `triage/requested`
and numbered dispatches retain their existing behavior. Deterministic
selection tests do not establish model reliability: acceptance of this
repair still requires a week of real scheduled outcomes after deployment.
Run logs include scanned and selected counts: the five-item cap limits
selection, not the evidence reads needed to find eligible issues.

PR review is the same shape: `panel-review` requests a fresh
advisory pass (`autopilot-pr-review-worker`). `status/accepted`
(on the PR or a linked issue) is the human action flag -- no
accepted, no review. If acceptance is missing, scheduler and
review-worker stop with no comment. The worker may clear
`panel-review`; the scheduler does not comment or change labels.
The review is advisory and does not gate merge. Drive-to-merge
(`autopilot-pr-merge-worker`) is summoned by name and is never
composed by the review scheduler.

### Eligibility evidence and automation

The [scope record format](https://github.com/microsoft/apm/blob/main/CONTRIBUTING.md#scope-record-format)
provides explicit human evidence on an issue. The deterministic
`PR eligibility (advisory only)` check is always neutral: `record-present`,
`withdrawn`, `needs-evidence`, or `error` are not implementation permission.
Private security/dependency tracking and claimed trivial corrections receive
manual-review states. Real issue references are checked through GitHub, not
inferred from arbitrary numbers, PR links, upstream references, or labels.
Humans still decide whether the change matches the linked scope.

After the workflow reaches the default branch, PR updates and relevant
issue/comment changes refresh evidence without invoking an LLM panel.
Forks and stacked PRs use default-branch governance and code, never the head
or a feature-branch approval roster. A permissionless queue signal wakes the
default-branch reporter through `workflow_run`; the reporter verifies GitHub's
run, repository, event, and workflow metadata without consuming artifacts or
contributor code. Commit associations do not prove complete queue membership;
missing association/read access is reported as unknown/error. The check is
not part of the required merge gate, and this PR does not deploy itself.
Native event delivery and queue limits still apply. Maintainers can request a
default-branch recheck without selecting a branch-controlled workflow definition:

```bash
gh api --method POST repos/microsoft/apm/dispatches \
  -f event_type=pr-eligibility-recheck -F 'client_payload[pr_number]=123'
```

There is no `workflow_dispatch` entrypoint. These workflow-definition
guarantees target GitHub.com, not older GitHub Enterprise Server versions.

For a read-only local assessment, run the tool from a trusted default-branch
checkout with Node.js and an authenticated `gh` installed outside the project.
The tool excludes project PATH entries and symlinks back into the project:

```bash
node scripts/governance/eligibility.cjs --repo microsoft/apm --pr 123
node scripts/governance/eligibility.cjs --help
```

The tool reads current policy from the default branch. Until the new roster
format is deployed there, it deliberately reports a policy error rather than
using a feature branch as authority. A snapshot cannot recover deleted
withdrawals. The issue delivery worker may treat a current unedited
roster-authored record as its grant when no review-contact confirmation
is pending.
Other manual automation still requires fresh responsible-human
confirmation of the bounded issue scope. No historical acceptance is restored.

Each assessment is bounded: 100 visible unique issue references per PR (enough
for a landing train's member table), 10 metadata pages per collection, 100
matched PR targets, 500 total metadata reads, and 32 MiB of metadata per
operation. Issue events may inspect more than 100
open PRs; only matched targets count toward that cap. A full final page is incomplete evidence.
Exceeding a bound reports `error`, never a truncated `record-present` result,
and names the limit hit in `budget` and in the check failure ("budget exceeded").
Only a genuine metadata read failure reports that evidence is unknown.
Reads are cached only within one operation; the final PR head/body refresh
bypasses that cache. This accommodates the current 62-PR policy refresh while
bounding genuinely oversized operations. Hidden HTML comments are not issue
traceability or approval nominations.

Once deployed, Daily Docs Updater runs discovery only, without issue/PR creation
or auto-merge capabilities. Scheduled and manual runs stop at a human handoff.
A docs-sync confirmation label likewise requests consideration; it cannot
authorize a companion PR. Bug sweeps read canonical and legacy bug labels once
per issue, then require the same human checkpoint before implementation.
During rollout, keep Daily Docs disabled until the replacement source and
compiled capabilities are deployed and verified. Opening or merging the PR
does not authorize resuming the disabled workflow; a maintainer does that
separately.

The eligibility workflow verifies that `main` is still the repository default
branch before checking out that literal ref, then uses the checked-out commit
for both implementation and policy. A default-branch rename stops the workflow
until maintainers review this boundary; it never falls back to a PR or event ref.

### Installing optional skills

To use these tools, [install APM](../../getting-started/installation/) if needed,
then run from the repository root:

```bash
apm install
```

The manifest's `includes: auto` picks up `.apm/`. Its pinned `copilot` target
deploys to the committed `.github/` and `.agents/skills/` tree, regardless of
which harness your machine detects. Your harness can then discover and invoke
the installed skills by name.

For a different harness, exclude its generated roots locally before overriding
the pinned target. For example, with Claude Code:

```bash
printf '.claude/\n' >> "$(git rev-parse --git-path info/exclude)"
apm install --target claude
```

The local exclusion avoids changing repository-wide ignore rules. This install
also adds deploy paths to `apm.lock.yaml`; leave that local override uncommitted.
Check the [target catalogue](../../reference/targets-matrix/)
for other targets; some write to more than one root.

## Testing

After setup, use pytest for focused feedback:

```bash
# Unit suite
uv run pytest tests/unit tests/test_console.py -x

# Focused file; replace with the test relevant to your change
uv run pytest tests/test_console.py -x

# Full suite, including integration and acceptance tests
uv run pytest

# Verbose unit results
uv run pytest tests/unit -x -v
```

`pytest-xdist` is available: add `-n auto` for parallel execution or `-n0`
to force serial execution. The default selection in `pyproject.toml` excludes
`benchmark` and `live` tests.

Every pytest session fails if it changes your real home's harness
directories (`~/.copilot`, `~/.claude`, `~/.apm` and the other user-scope
roots). The guard only reads them, and its report names paths, never file
contents. If a CLI you run alongside the suite writes those files, set
`APM_REAL_HOME_GUARD=0` for that local run. CI ignores the opt-out.

For performance changes, prefer deterministic operation-count regressions over
wall-clock thresholds. Run the consolidated scan regressions with
`uv run --extra dev pytest -q tests/unit/test_performance_scan_regressions.py tests/integration/test_performance_scan_regressions.py`.
They check deferred error-only imports, at most two indexed ZIP member lookups,
and uninstall deduplication without comparing previously selected entries.
Archive parsing and canonical dependency matching retain their existing costs.
Deferring a direct import does not prove a cold-start speedup: other modules may
still load the same dependency transitively.

To measure end-to-end user journeys (install cold, warm and `--frozen`, update,
compile, audit, pack) on realistic dependency trees and monorepos, use the
seeded fixtures and the harness described in
[`tests/fixtures/perf/README.md`](https://github.com/microsoft/apm/blob/main/tests/fixtures/perf/README.md).
For example, `uv run python -m tests.benchmarks.journeys run --fixtures tree-10 --runs 1 --rtt 0`.
The harness runs offline against a local mirror with an injectable round-trip
time and counts requests per command.

Without `uv`, use a standard Python venv and pip:

```bash
# create and activate a venv (POSIX / WSL)
python -m venv .venv
source .venv/bin/activate

# install this package in editable mode and test deps
pip install -U pip
pip install -e '.[dev]'

# run unit tests
pytest tests/unit tests/test_console.py -x
```

### Running integration tests

Tests under `tests/integration/` declare preconditions with `requires_*`
markers. The `_MARKER_CHECKS` registry in `tests/integration/conftest.py`
skips tests with missing prerequisites at collection time and reports why.
Use the [marker registry](../integration-testing/#the-marker-registry) to
find the token, runtime setup command, or opt-in flag each family needs.

```bash
# Run tests whose prerequisites your environment satisfies
uv run pytest tests/integration -v

# Select a prerequisite family
uv run pytest tests/integration -m requires_github_token -v
```

When adding a precondition, add its check to `_MARKER_CHECKS` and declare the
marker in `pyproject.toml`; do not duplicate the check in each test. For install,
compile, pack, or audit lifecycle changes, reuse the
[hermetic lifecycle fixtures](../integration-testing/#hermetic-lifecycle-fixtures)
to exercise the real CLI with a sanitized child environment and reviewed local
Git sources.

### Coverage policy

Both suites have hard CI coverage gates that must pass before merge:

| Suite | Gate | Enforced in |
| --- | --- | --- |
| Unit | 80% | `pyproject.toml` (`fail_under`) and combined coverage in `.github/workflows/ci.yml` |
| Integration | 70% | Combined coverage in `.github/workflows/ci-integration.yml` (`--fail-under`) |

Gates only move upward. When actual coverage exceeds the gate by at least
5 percentage points, raise the gate to `actual - 3` in the next release PR.
CI's coverage summaries include a "Lowest-coverage files" section, rendered by
`scripts/coverage-summary.py`, to identify where new tests would help.

### Mutation testing owner modules

`scripts/run_mutation_pilot.py` mutation-tests canonical owner modules. Each
owner names one source file, the functions to mutate and the unit-test seams
that must kill them (`OWNERS`). The five original pilot owners (subset
selection, update plans, policy serialization, link projection, lockfile
normalization) are joined by the 0.37 owner moves: policy-outcome routing,
executable trust context, install entry routing, install commit order,
lockfile write authority, APM home resolution, egress routing and
remediation advice (#4121). mutmut 3.6.0 cannot mutate a method of a
`@dataclass` or any function with a decorator other than `staticmethod` or
`classmethod`, so those owners cover the plain functions their decorated
entry points call.

`.github/workflows/mutation-pilot.yml` runs nightly, or by manual dispatch,
with one shard per owner. It is not required PR CI. Run one owner locally:

```bash
uv run --frozen --extra dev python scripts/run_mutation_pilot.py \
  --owner egress-route-policy --negative-control --output mutation-report.json
```

Omit `--owner` to run every owner. A run fails on a mutant that survives
without being recorded, on a kill rate below the owner's floor, and on
timeouts, suspicious results, unchecked mutants or other incomplete outcomes.
`--negative-control` also proves that losing one killed mutant would fail
the floor. The report is sorted and timestamp-free, and it is written even
when the comparison fails. Use `--report-only` to read existing mutmut
metadata, and `--reuse-cache` only when the owner source, seams,
configuration, runner and lockfile are unchanged.

[`tests/mutation/baseline.json`](https://github.com/microsoft/apm/blob/main/tests/mutation/baseline.json)
records, per owner, its `kill_rate_floor` and its survivors:

- `equivalent_survivors` maps each mutant no test can kill to the reason it
  behaves like the original code. An entry written as
  `{"reason": ..., "diff_sha256": ...}` also pins the digest of the mutant's diff
  lines (file headers and line offsets left out). While the digest matches, the
  survivor leaves the adjusted kill rate that the floor is held against. Once the
  function changes, the entry is stale, and the survivor counts again until it is
  re-argued. The report prints both the raw and the adjusted rate.
- `accepted_survivors` is an unexplained allowlist kept only for the five
  original pilot owners; every other owner must leave it empty.

Do not update the baseline to make a run green. Review each surviving diff
with `mutmut show <name>`, then add a behavioral test to the owner's seam, or
record the mutant as equivalent with its reason. Seams must not `chdir`: mutmut
resolves its source paths against the process working directory, so patch
`Path.cwd` and `HOME` instead. Mutant numbers shift when a function changes;
compare old and new diffs before replacing an ID. `--update-baseline` runs
every owner, keeps recorded reasons, refuses a new owner's survivor that has
neither a test nor a reason, and resets each floor to the measured adjusted rate, so losing one kill fails it:

```bash
uv run --frozen --extra dev python scripts/run_mutation_pilot.py \
  --update-baseline --output mutation-report.json
```

Other fault-injection harnesses (#4514) reuse `run_owners()` with their own
`Owner` entries.

## Coding Style

APM follows [PEP 8](https://pep8.org/) and uses
[Ruff](https://docs.astral.sh/ruff/) for linting and formatting. Follow the
canonical [lint contract](https://github.com/microsoft/apm/blob/main/.apm/instructions/linting.instructions.md)
for local commands, auto-fixes, and common diagnostics. The actual
[`Lint` job in `ci.yml`](https://github.com/microsoft/apm/blob/main/.github/workflows/ci.yml)
defines the complete enforced step list; mirror it before pushing or claiming
green CI.

Ruff lint and format are only part of that job. It also checks YAML I/O,
file length, portable relative paths, duplication, complexity, auth-protocol
boundaries, and architecture boundaries. Its Python scope includes the architecture-linter
scripts as well as `src/` and `tests/`. CI checks the PR merge result, so changes
on `main` can introduce failures even when the branch alone passes.

### Complexity ratchet

New and changed functions must meet the Stage 2 limits: at most 120
statements, 40 branches, McCabe complexity 35, 12 arguments and 8 returns.
Functions that already exceeded them are listed in
[`tests/quality/complexity_baseline.json`](https://github.com/microsoft/apm/blob/main/tests/quality/complexity_baseline.json),
keyed by file and function qualname. The list can only shrink.

```bash
git fetch origin main
uv run --frozen --extra dev python scripts/check_complexity_ratchet.py --base-ref origin/main
```

The check fails when:

- a function outside the baseline exceeds a limit (`# noqa` does not exempt it);
- the baseline gains an entry compared with the base branch (needs `--base-ref`,
  which CI always passes);
- a listed function is now within limits but still in the baseline.

Fix a new violation by splitting the function, not by editing the baseline.
Renaming a grandfathered function, or moving it to another file or class,
counts as new code unless you declare the move. Append
`{"from": "path::qualname", "to": "path::qualname"}` to
`tests/quality/complexity_moves.json` (append-only), then run
`uv run --frozen --extra dev python scripts/check_complexity_ratchet.py --base-ref origin/main --apply-moves`.
The ratchet proves the move against the base ref: the old function is gone,
and the moved one has the same Ruff metrics and the same AST (body, docstring,
decorators); only its name may change. That proof covers complexity only:
behaviour in the new module is for CI to test. After you bring a grandfathered
function within limits,
prune its entry:

```bash
uv run --frozen --extra dev python scripts/check_complexity_ratchet.py --update-baseline
```

`--update-baseline` only removes entries; it refuses to add new ones.

### Architecture guardrails

Durable architecture decisions have one canonical owner. Executable owner metadata
lives in `.apm/architecture/owners/index.json` and the six shards it lists:

- `core-runtime.json`
- `install-deployment.json`
- `hooks-integrations.json`
- `transport-auth-platform.json`
- `marketplace-plugins.json`
- `contracts-tooling.json`

For an ordinary owner addition, edit the appropriate shard. Do not edit
`.apm/instructions/architecture.instructions.md`, `.github/instructions/...`
files, or `apm.lock.yaml`. Each owner entry has `id`, `decision`, `owner`,
`selectors`, and `guards` fields; this metadata is an ownership registry, not a
rule DSL.

When centralizing behavior, add a behavioral test and register a semantic static
guard. Run the stable architecture check with:

```bash
bash scripts/lint-architecture-boundaries.sh
```

The check fails closed when metadata is malformed, missing, or not listed in the
index. It runs the rule groups in up to four worker processes (half the CPU
count) and prints the same findings as one process; set
`APM_ARCH_LINT_WORKERS=1` to force a single process.

Every module under `src/apm_cli/` must match one owner's `selectors` or appear in
`.apm/architecture/unowned-modules.json`. That list only shrinks: a new module
needs an owner, and when you give a listed module an owner, remove its entry and
lower `UNOWNED_MODULE_CEILING` in
`scripts/architecture_linter/checks/registry_module_ownership.py` to match.

Every CLI command must be classified in
`scripts/architecture_linter/checks/install_lifecycle_serialization.py`. A command
that writes lifecycle state uses `@serialized_lifecycle` (or its `_unless` /
`_when` variants) and is listed in `SERIALIZED_LIFECYCLE_ROUTES`. A command that
writes no lifecycle state is listed as exempt, with the reason.

`InstallTransaction` owns one acquisition of the shared lifecycle `FileLock`.
Commit, rollback, and context exit are the normal release paths; explicit release
invokes the same `weakref.finalize` callback used for abandoned transactions.
This fallback releases only the transaction's outstanding acquisition, never
runs filesystem rollback, and leaves other owners' acquisitions intact. Keep
transaction lifetime and completion on the acquiring thread: filelock uses
thread-local state, so there is no cross-thread lifecycle guarantee. In lifecycle
release regression tests, retain the shared lock handle so `FileLock` destruction
cannot mask a missed release.

### Optional: local pre-commit hooks

For instant feedback before pushing, install the pre-commit hooks:

```bash
uvx pre-commit install
```

This is optional -- CI is the authoritative gate. The pre-commit hook rev may lag behind the CI version; check `.pre-commit-config.yaml` against `uv.lock` if you see discrepancies.

The `restored-backup` hook refuses a staged `src/` or `tests/` change that is a byte copy of another tracked file or of a fixed-name `/tmp` backup (`*.bak`, `*.orig`, `*.o`), and refuses any commit while `refs/stash` holds an entry, since every worktree shares one stash; CI runs the tracked-file half. Back files up with `mktemp` or `git checkout <sha> -- <paths>`, never a fixed `/tmp` name or `git stash`.

## CI and merging

### How merging works

A maintainer adds an approved PR to GitHub's native merge queue. The queue
builds a tentative merge against the latest `main`, runs checks including the
integration suite, and merges on success or ejects the PR on failure.
There is no manual "Update branch" step just to enter the queue. If a real
failure ejects your PR, push a fix and ask a maintainer to re-queue it.

Fast unit and build checks (Tier 1) run on PR updates. The required Lifecycle
Smoke check also runs on PRs and merge-queue commits. It selects
`lifecycle_smoke and not lifecycle_merge_group` contracts with no network,
credentials, or frozen binary required. See
[Integration Testing](../integration-testing/) for the bounded selection,
timeout, prerequisites, and local command.
The full integration suite (Tier 2) runs in the queue rather than on every
WIP push.

### Workflow dependency updates

When updating actions in generated `.github/workflows/*.lock.yml` files,
align `gh-aw-manifest` headers, action lists, and `.github/aw/actions-lock.json`
entries with runtime `uses:` pins. Dependabot does not update this metadata.
Preserve compiler versions and source hashes for dependency-only edits.
For source changes, including comments, run `gh aw compile` with the repository's
pinned compiler version from `.github/workflows/copilot-setup-steps.yml`.
Commit source and regenerated lock together; do not edit compiler metadata by hand.

Run `uv run --frozen --extra dev pytest tests/unit/test_triage_panel_lock.py tests/unit/test_shared_apm_workflow_contract.py`
to check triage/review source freshness across line endings, compiler-header
consistency with the repository pin, and action-pin consistency.

### Code scanning on pull requests and merge queues

The CodeQL workflow runs Python and GitHub Actions analysis on pull requests,
pushes to `main`, merge-queue `checks_requested` events, and the weekly schedule.
Python uses a standard Ubuntu ARM64 runner; Actions analysis stays on x86_64.
Keep the workflow path, `analyze` job ID, and language matrix stable: they
identify the analysis configurations GitHub compares against the base branch.
PR results do not replace results for the merge queue's separate commit.

If both analysis jobs succeed but Code scanning still reports a missing
configuration, inspect the CodeQL check summary. An additional `API upload`
configuration on the base branch belongs to a separate upload producer;
rerunning this workflow cannot supply that producer's results. Coordinate
matching PR and queue uploads with its owner rather than deleting findings,
renaming categories, or weakening the code-scanning ruleset.

### Release scorecard

`scripts/release_scorecard.py` measures each release against the 1.0 criteria
(#6272). It reads `CHANGELOG.md`, the `vX.Y.Z` tags and, unless `--offline`,
GitHub through an authenticated `gh`:

```bash
python scripts/release_scorecard.py --from v0.38.0 --to v0.40.3   # per-release table
python scripts/release_scorecard.py --from v0.40.3 --to v0.41.0 --scorecard
```

- B: bullets under a breaking-change or upgrade-note heading.
- F: Added, Changed or Deprecated bullets in a patch release.
- K: rollbacks in the next patch (revert PRs and "as in X.Y.Z" restores,
  checked against tag ancestry).
- R: issues labelled `regression`, each linked on the scorecard. Bug reports
  whose "Last working release" line names a release are listed separately as
  candidates and never counted. R confirmed 0 does not mean no regressions:
  a regression without a labelled issue shows only as K.
- Criterion 7 (#6278): the scorecard prints "oldest untriaged repository
  advisory: N days" from the repository security advisories in triage state
  (GitHub repository security advisories API), read when the script runs, so
  run it at release time. It requests only each advisory's creation date and
  prints no identifier, title or detail. More than 14 days is not met; no
  advisory in triage is 0 days; a token that cannot read advisories prints
  "not measured", never 0. Reports routed to MSRC through `SECURITY.md`
  follow MSRC's own timeline and are not counted. Its clock starts at the
  1.0.0 release; criterion 7 is met after 3 consecutive releases from 1.0.0,
  with no retroactive audit of earlier reports.

After each release, post the `--scorecard` table on #6272. It marks each
criterion met, not met, pending or not yet measurable, with an evidence link.

## Documentation

If your changes affect how users interact with the project, update the documentation accordingly.
Public top-level CLI commands and rendered reference pages are a matched contract. When you add,
remove, or rename a command, create, remove, or rename its matching page under
`docs/src/content/docs/reference/cli/` and update the command table in
`docs/src/content/docs/reference/index.md`, then run:

```bash
npm --prefix docs run build
uv run --frozen python scripts/check_cli_docs.py docs/dist
```

## Extending APM

### Adding a new tool (target)

A new tool joins APM as data, not as tool-specific code:

- Add the tool's own entries to the shared registry tables: its profile in
  `KNOWN_TARGETS` (`src/apm_cli/integration/targets.py`), and its rows in the
  target catalog, user-root, reader and MCP tables where the tool needs them.
- If the tool needs something no table can express yet, add a small shared
  mechanism that any target can use, driven by a data field and covered by
  tests, with a control for each existing target it touches.
- No code path names the tool. Anything beyond this (a new primitive, a
  tool-specific adapter or behaviour) is its own design decision: open an
  issue first.
- Before it merges, the tool is wired into the lifecycle test engine (see
  [Lifecycle family](../integration-testing/#lifecycle-family-add-a-row-or-a-machine-rule)):
  it appears in the engine's generated cells and has its own lifecycle
  scenario under `tests/lifecycle/scenarios/` (see `test_pi_target.py` for
  the shape). Maintainers can help with this part.

### Adding or modifying an MCP client adapter

Adapters in `src/apm_cli/adapters/client/` inherit shared utilities from
`MCPClientAdapter` in `base.py`:

- Reuse `_apply_pypi_homebrew_generic_config`, `_apply_auth_and_headers_impl`,
  and `_resolve_env_vars_with_prompting` rather than copying sibling adapters.
- The pylint R0801 similarity threshold is 10 lines; duplicated blocks fail CI.
- For marketplace tag parsing, use `marketplace._shared.iter_semver_tags`
  rather than reimplementing the refs-iteration loop.

### How to add an experimental feature flag

Use an experimental flag for a user-visible behavior change that needs early
adopter feedback, not a bug fix, internal refactor, or change that should ship
as the default. Flags are ergonomic/UX toggles only. They MUST NOT gate
security-critical behavior: content scanning, path validation, lockfile
integrity, token handling, MCP trust, or collision detection.

1. Register the flag in `src/apm_cli/core/experimental.py`'s `FLAGS` dict with
   a frozen `ExperimentalFlag(name=..., description=..., default=False, hint=...)`.
2. Import and call `is_enabled` at function scope to avoid import cycles and
   config I/O at module import time. For example, the existing `verbose_version`
   flag can be checked with:

   ```python
   def show_runtime_details():
       from apm_cli.core.experimental import is_enabled

       return is_enabled("verbose_version")
   ```

3. Test both enabled and disabled paths.
4. Update the [experimental command reference](../../reference/experimental/).

Use `snake_case` in the registry and config, and `kebab-case` for display and
other user-facing strings. The CLI accepts both forms on input. Persist flag
state only in `~/.apm/config.json` through `update_config`.

When a flag graduates to the default, remove its gate and `FLAGS` entry in the
same PR. Add one changelog fragment: `changelog.d/<pr>.changed.md`, or, if users
must act because the previous default differed, only
`changelog.d/<pr>.upgrade-notes.md` with the migration.

## Adding or changing a normative requirement (OpenAPM v0.1)

The [OpenAPM v0.1 specification](../../specs/openapm-v01/) and APM's
implementation evolve together. Every normative change MUST include three
coupled edits in the same PR:

1. **Spec:** add or change a `<a id="req-XXX"></a>` anchor and its prose in
   `docs/src/content/docs/specs/openapm-v0.1.md`, plus the matching Appendix C row.
2. **Manifest:** update
   `docs/public/specs/manifests/openapm-v0.1.requirements.yml`
   to remain a byte-equivalent projection of the canonical anchors.
3. **Test:** add or extend a `@pytest.mark.req("req-XXX")` test. The marker
   binds from any test under `tests/` (an installed-CLI test in
   `tests/integration/` counts); `tests/spec_conformance/` holds the
   requirement-specific ones. If a real assertion is not yet possible, call
   `waive("...")` from `_helpers.py` with a one-line rationale. The waiver
   appears in `CONFORMANCE.md` as visible debt, not test coverage.
   Only a behavioral test counts as coverage: one that reaches `apm_cli`
   (not its constants or YAML helpers), `tests.integration`, `tests.unit` or
   the CLI runner `tests.utils.apm_lifecycle_runner`, or takes the
   `apm_binary_path` fixture. A requirement whose tests only assert spec text or
   fixture shape is reported `text-only` (rule:
   `tests/spec_conformance/_test_kind.py`).

Regenerate the conformance statement after these edits (the full collect-only
run over `tests/` writes the coverage map):

```bash
uv run --extra dev pytest tests --collect-only -q -p no:xdist
uv run --extra dev python -m tests.spec_conformance.gen_statement
```

Include the resulting root `CONFORMANCE.md` and `CONFORMANCE.json` in the
same PR; CI requires a clean generated diff.

The workflow distinguishes three modes:

- **Mode A (silent regression):** a code change breaks an assertion bound to
  a `req-XXX`. The spec-conformance pytest job fails. Fix the code, not the spec.
- **Mode B (silent extension):** new behavior under a normative critical path
  lacks a spec citation. The four-way `orphan_check` catches a requirement
  marker missing its anchor, manifest row, or Appendix C row. The Mode B
  detector catches substantive critical-path code with no spec artifacts at
  all. Add the anchor, manifest row, and marker, with the Appendix C row as
  above. For a true refactor, performance rewrite, or internal cleanup with
  no observable behavior change, add `apm-spec-waiver: <one-line rationale>`
  at the start of a line (column 0, with no backticks or leading punctuation)
  to a commit message (and optionally the PR body). Because `merge_group`
  runs do not receive the pull request body, a waiver placed only in the PR
  body passes PR checks but fails in the merge queue. The rationale must be
  at least 16 characters; CI echoes the waiver verbatim for reviewer
  inspection.
  The critical-path allowlist lives in
  `tests/spec_conformance/critical_paths.txt`; changes to that list are
  themselves critical-path edits.
- **Mode C (stale spec):** the prose misstates intended behavior. Amend the
  anchor, Appendix C row, and manifest entry, with a test proving the intended
  behavior in the same PR.

These checks cannot detect every semantic drift. Choosing the appropriate
mode remains a human decision; the harness exposes the choice, not the answer.

The same limit applies to the `apm-spec-guardian` skill's review panel. Its
synthesizer-return schema validates that a `defer_v0_2` entry's
`reserved_slot_anchor` field is **present and of type string** -- a
structural, type-only check. It does not verify that the cited anchor is one of
the spec's actual reserved-for-v0.2 sections (for example Section 4.8
workspaces, Section 7.9 version withdrawal, Section 10.12 publisher
attestations, or Appendix B). Confirming that a cited anchor genuinely
reserves the space it claims remains a human/panel judgment, not something
schema validation can substitute for.
