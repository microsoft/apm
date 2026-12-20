---
applyTo: "CHANGELOG.md,changelog.d/**"
description: "Changelog format and conventions based on Keep a Changelog"
---

# Changelog Format

This project follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/) and [Semantic Versioning](https://semver.org/).

## One change, one line, one section

Each user-visible change appears exactly once in a version: one line, in one section. Never restate it in a second section.

- A true breaking change goes ONLY under `### Breaking changes`, starting with `**BREAKING:**` and carrying the migration. Only a minor or major release has this section; a patch never does.
- A fix that restores documented or promised behaviour goes under `Fixed` (a security fix under `Security`), even when input that used to pass now fails or users have a one-time step such as re-running `apm install`. Put the step in the same line. It is neither a breaking change nor an upgrade note. For a `Security` line, an exposure remedy is a user step and stays in the line, stated neutrally: for example, rotate a credential that an earlier version could have printed or deployed, and name the command that removes what it left behind. Only the history of how the bug happened moves to the PR.
- A patch release has no Breaking changes or Upgrade notes section, and from 0.41.0 it carries fixes only: no Added or Removed section either; from 1.0.0 it has only Highlights, Fixed and Security. A fix with a user step goes under Fixed with the step inline. Drop no step. In a minor or major release, `### Upgrade notes` is rare: only a change that is not a fix and that users must act on, such as a deprecation that needs action or a new required setting, with the action in the same line.
- Do not repeat any of these under `Added`, `Changed` or `Deprecated`. Everything else goes under exactly one type section: `Added`, `Changed`, `Deprecated` (no action needed yet), `Removed`, `Fixed`, `Security`.
- No release has a `Known issues` section: a known issue is fixed before the release, never listed.
- PRs never write `### Highlights`. `cut-release` adds 2-4 short Highlights pointers when it cuts the release.

## Structure

- New entries are fragments, not `CHANGELOG.md` edits: each PR adds one file per section, `changelog.d/<pr>.<section>.md`, holding exactly one entry line (format in `changelog.d/README.md`). `<section>` is the lowercase, hyphenated section name, such as `fixed`, `upgrade-notes` or `breaking-changes`. Concurrent PRs then never edit the same lines.
- Do not add lines under `## [Unreleased]`. Bullets already there stay until the next release, and editing one is fine.
- `python .apm/skills/cut-release/scripts/changelog_fragments.py` checks this: `check` validates fragments, `render` previews the release block, and `check-unreleased --base-ref origin/main` rejects a net-new `[Unreleased]` bullet, and `release-check --version X.Y.Z` checks the written block (no Known issues; a 1.x patch at most 10 bullets) and prints the sha256 that is approved before the tag. It also rejects a `Breaking changes` line without `**BREAKING:**`, a `**BREAKING:**` line in any other section, a patch release with `Breaking changes` (from 0.41.0 also `Added`, `Removed` or `Upgrade notes`; from 1.0.0 also `Changed` or `Deprecated`), and a release that removes a `src/apm_cli/core/deprecations.py` entry before it has warned for two minor releases (see [Versions and deprecations](../../docs/src/content/docs/reference/compatibility.md#versions-and-deprecations)).
- Released versions use `## [X.Y.Z] - YYYY-MM-DD`.
- Section order: `Highlights` (release only), `Breaking changes`, `Upgrade notes`, `Added`, `Changed`, `Deprecated`, `Removed`, `Fixed`, `Security`. Omit empty sections.

## Entry format

- User-visible effect first, 25 words or fewer, ending with `(#PR_NUMBER)`. No implementation detail; that belongs in the PR.
- Combine related PRs into one line: `(#251, #256, #258)`. Use `(closes #N, #PR)` when the PR closes an issue.
- Credit external contributors inline: `-- by @username (#PR_NUMBER)`.
- Use backticks for code references: commands, file names, config keys, classes.
- Keep caveats that matter to users (for example, an unverified environment) in the same line. Describe security hardening neutrally.
- ASCII only.

## Rules

- Before adding a fragment, search `changelog.d/` and `[Unreleased]` for your PR number. If a line already describes your change, edit that line; never add another.
- A PR with several user-visible fixes groups them by theme into as few lines as stay clear (for example, one line for all `apm audit` fixes).
- Every merged PR with a user-visible effect gets an entry. Internal-only PRs (CI, tests, refactors, maintainer skills) get none.
- Do NOT include version-bump or release-machinery PRs (e.g., "chore: bump to vX.Y.Z").
- When releasing, `cut-release` assembles the fragments and any `[Unreleased]` entries into a new versioned section and deletes the fragments; never drop an entry. It re-sanitizes the block into this shape.

## Examples

Good:

- `apm uninstall` keeps a surviving package's `skills:` selection instead of redeploying all its skills. (#3784)
- GitHub Enterprise Server paths keep their case, so their lockfiles load with or without `GITHUB_HOST`. (#5980)
  -- a fix with a one-time step for some users: `Fixed`, not `Upgrade notes`.
- Installs requiring one package through incompatible ranges, such as `^1.0.0` beside `^2.0.0`, now fail; align the ranges. (#5969)
  -- a fix to promised behaviour: `Fixed`, not `Breaking changes`, even though such installs used to pass.

Bad:

- The same change in three sections: a Highlights line "Org policy `mcp.transport.allow` checks the transport APM actually writes. (#3788)", an upgrade note about newly blocked servers (#3788), and a `Changed` line restating the check (#3788).
  -- keep one line, in the section the change belongs to.
- An `Upgrade notes` section listing fixes, each with "run `apm install` once" or "earlier versions could ..." (v0.40.2 shipped 9 such notes).
  -- each is a `Fixed` or `Security` line with its step inline; history of the bug belongs in the PR, but an exposure remedy stays in its `Security` line.
- The MCP retired-shape heal lifecycle test now asserts the 0.37 `mcp.transport.allow` contract. (#3877)
  -- test-only change; no entry.
