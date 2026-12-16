---
title: OpenAPM editor's draft
description: Proposed amendments to OpenAPM, collected for the next release cut. Not a published version.
sidebar:
  order: 2
---

Editor's draft, not a published version, no guarantee.

This page collects amendments proposed after OpenAPM v0.1 was frozen. Under
the versioning decision on issue #6299
(https://github.com/microsoft/apm/issues/6299#issuecomment-7741872899),
[OpenAPM v0.1](/apm/specs/openapm-v01/), its requirements manifest and every
published schema keep their bytes. Amendments land here, and a release is
a cut of adopted amendments. Nothing on this page is normative until a
published version adopts it. Implementations and tooling MUST NOT pin to
this page; pin to an exact published version.

Amendment numbers continue the [Appendix D](/apm/specs/openapm-v01/#appendix-d-revision-history)
sequence of OpenAPM v0.1 until the next cut.

## Proposed amendments

| Number | Issue | Class | Requirement IDs affected | Status |
|--------|-------|-------|--------------------------|--------|
| 0.1.87 | #5772 | Substantive, not behavior-neutral (Section 9.2) | req-mf-005, req-tg-008, req-tg-001 (verdicts only, no text change) | Proposed, not adopted |
| 0.1.88 | #5542 | Additive: optional policy field `mcp.require_pinned_version` | None (no requirement ID, keyword or statement count changes) | Proposed; pending editor decision, not adopted |
| 0.1.91 | #6300 | Errata, behavior-neutral (Section 9.4) | None (informative note after Section 8.3.1) | Adopted by the editor, 2026-12-15 |
| 0.1.92 | #6626, #6638 | minor | [req-pl-009](/apm/specs/openapm-v01/#req-pl-009) | Proposed |
| 0.1.94 | #6608 (epic #6609) | Substantive, not behavior-neutral (Section 9.2) | req-tg-001 (revised in place); one new consumer statement in Section 8.4; consistent with proposed 0.1.89 req-mf-030 | Proposed, not adopted; amendment-ahead in APM |
| 0.1.96 | none (PR-keyed under #6299) | Errata, behavior-neutral (Section 9.4) | None ([req-rs-007](/apm/specs/openapm-v01/#req-rs-007) text unchanged; Section 7.3.1 dialect statement clarified) | Proposed, not adopted |

### 0.1.87 (proposed): Section 4.2.1 canonical target set

Proposed 2026-12-14. Replaces the Section 4.2.1 canonical-set block of
[OpenAPM v0.1](/apm/specs/openapm-v01/#421-target) with:

```
copilot, claude, cursor, codex, gemini, antigravity, opencode, windsurf, kiro, grok-build, pi, agent-skills, hermes, grok-bot, all
```

> **PROPOSED amendment 0.1.87.** `kiro`, `grok-build` and `pi` are
> proposed for addition to this block by amendment 0.1.87, an editor's
> draft proposed for issue #5772 and **not adopted**: it awaits the
> [Section 9.3](/apm/specs/openapm-v01/#93-amendment-process) review and public comment
> period (see [Appendix D](/apm/specs/openapm-v01/#appendix-d-revision-history)). The three
> identifiers are already listed, with detection predicates, in the
> [OpenAPM Target Registry v0.1 companion](../../reference/targets-matrix/);
> the explicit-only set below is unchanged. Without 0.1.87 the block
> reads: copilot, claude, cursor, codex, gemini, antigravity, opencode,
> windsurf, agent-skills, hermes, grok-bot, all. Inclusion of these
> three identifiers in the block, the requirements index or conformance
> tests is not evidence of adoption. Identifiers the companion lists
> outside this block, such as the MCP-only `intellij` and the
> experimental-flag gated targets, are not spec-registered and are not
> members of `all`; the `intellij` MCP runtime discovery signal is not a
> detection predicate in the sense used below. A stable target the
> companion adds joins this set only through an amendment to this
> section.

Revision-history entry: Editor's draft for accepted issue #5772 (scope record https://github.com/microsoft/apm/issues/5772#issuecomment-7713030709); not adopted. Pending editor decision; the number is provisional. Section 4.2.1: the canonical-set block now also names `kiro`, `grok-build` and `pi`, the three stable auto-detectable targets the OpenAPM Target Registry v0.1 companion already lists with detection predicates (the predicates the companion publishes for them at this revision), so the block matches the companion's 14 stable target rows other than the MCP-only `intellij`: 10 auto-detectable and 4 explicit-only. The explicit-only enumeration in Section 4.2.1 and [req-tg-001](/apm/specs/openapm-v01/#req-tg-001) (`agent-skills`, `antigravity`, `hermes`, `grok-bot`) is unchanged; aliases, the MCP-only `intellij` value and experimental-flag gated values stay outside the canonical set. Affected validation rules: under [req-mf-005](/apm/specs/openapm-v01/#req-mf-005) a producer is no longer required to reject `kiro`, `grok-build` or `pi` under `target:`; under [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) these three `targets:` tokens are canonical, so a consumer that rejects them no longer conforms and one that accepts them now does; under [req-tg-001](/apm/specs/openapm-v01/#req-tg-001) they are spec-registered auto-detectable targets, activated only by their registered predicates; user-scope MCP runtime selection in the reference implementation (an unconditional `kiro` selection, and `~/.pi/agent/` or `$PI_CODING_AGENT_DIR` for `pi`) is not a registered predicate and is recorded as a known gap for follow-up; and they are included in the expansion of `all`. Under Section 9.2 this is not behavior-neutral errata and not the companion-only enum addition listed as non-breaking: `targets:` and `target:` values naming `kiro`, `grok-build` or `pi` that previously had to be rejected are now accepted. Newly nonconforming: a consumer that rejects these tokens under [req-tg-008](/apm/specs/openapm-v01/#req-tg-008), or under [req-tg-001](/apm/specs/openapm-v01/#req-tg-001) does not activate them when their predicate fires or leaves them out of `all`. A package that declares them fails closed on a consumer implementing an earlier revision. [req-mf-005](/apm/specs/openapm-v01/#req-mf-005) binds `target:` only. No requirement text, keyword, section or conformance class changes, so Appendix C and the requirements manifest are unchanged; manifest JSON Schema bytes are unchanged because the `targets` pattern already admits these tokens. No new normative statement; the count is unchanged. Section 9.3 review and public comment remain pending, not waived.

Statement-count note: the 0.1.87 proposal adds three identifiers to the Section 4.2.1 canonical set, changing [req-mf-005](/apm/specs/openapm-v01/#req-mf-005) and [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) verdicts without revising their text.

### 0.1.88: `mcp.require_pinned_version` (#5542)

Amendment for accepted issue #5542 (scope record https://github.com/microsoft/apm/issues/5542#issuecomment-7714389090) (pinned versions for registry MCP servers). Pending editor decision; the number is provisional. Added the optional policy field `mcp.require_pinned_version` (boolean, default `false`) to the Section 6.3.2 `mcp` field reference and its logical OR merge rule to Section 6.4: when `true`, every registry MCP server declared in the root `apm.yml` must declare an exact `version`; a missing or empty value, `latest`, a range or a wildcard is a violation routed through the active `enforcement` value, and an exact pin, including a pre-release version, passes. Self-defined servers and MCP servers declared only by dependencies are not judged. Per the revised scope record (https://github.com/microsoft/apm/issues/5542#issuecomment-7738673137), the published policy schema stays byte-identical, because the open `mcp` object already admits the key; a typed schema resource for it is deferred to ratification. No requirement ID, keyword or statement count changes. Section 9.3 review and public comment remain pending; this proposal is not adopted.

Section 6.3.2 (`mcp` field reference) gains this row:

| Field                    | Semantic                                                                                                  |
|--------------------------|-----------------------------------------------------------------------------------------------------------|
| `require_pinned_version` | Proposed amendment 0.1.88 (issue #5542), not adopted. Boolean, default `false`. When `true`, every registry MCP server declared in the root `apm.yml` must declare an exact `version`: a missing, empty or non-string value, `latest`, a range, a wildcard or any other value that is not one exact semver 2.0.0 version (such as `1.2`; one leading `v` is accepted) is a violation routed through the active `enforcement` value. An exact pin, including a pre-release version, passes. The key judges the declared version string only, so it is not a fetch pin: an implementation still resolves the server from the registry by name. Self-defined servers (`registry: false`) and MCP servers declared only by dependencies are not judged. Under [Section 6.4](/apm/specs/openapm-v01/#64-inheritance-and-merge-rules) the field merges by logical OR, so a child policy cannot turn off a parent that sets it. |

Section 6.4 (merge rules) gains this row:

| Field family                          | Merge rule                                                             |
|---------------------------------------|------------------------------------------------------------------------|
| `mcp.require_pinned_version`          | Logical OR (once `true`, stays `true`). Proposed amendment 0.1.88.     |

Security considerations:

Proposed amendment 0.1.88 adds `mcp.require_pinned_version`, which
narrows which registry release a root manifest names but does not bind
content: a registry entry or the package it references can change under
the same version string, a remote server is not versioned by the
declaration, the pin is relative to the registry the entry names, and
v0.1 records no MCP server version or digest in the lockfile. Because
the key is nested under `mcp`, an implementation that predates it may
ignore it without a diagnostic ([req-pl-009](/apm/specs/openapm-v01/#req-pl-009) covers only
top-level keys).

### 0.1.91 (errata): Section 8.3 shared-skill note

Replaces this informative paragraph after
[Section 8.3.1](/apm/specs/openapm-v01/#831-unmanaged-skill-file-preflight-proposed) of OpenAPM v0.1:

PR #3313 implements the accepted repair in issue #3288: reinstalling
one package preserves another package's separately owned files in a
shared skill directory. It retains APM's existing last-writer behavior
for the exact overlapping managed file. This differs from the
first-declared rule in [req-pr-003](/apm/specs/openapm-v01/#req-pr-003); accepting the repair
does not adopt a specification exception or establish conformance to
that rule.

with:

PR #3313 implements the accepted repair in issue #3288: reinstalling
one package preserves another package's separately owned files in a
shared skill directory. For the exact overlapping managed file, a direct dependency declared first wins, and among transitive dependencies the one first in lockfile order (depth, then repository URL) wins, as [req-pr-003](/apm/specs/openapm-v01/#req-pr-003) requires (issue #6300); a frozen install keeps the recorded winner, and a change of winner prints one notice. Accepting the repair does not adopt a
specification exception. [Errata 2026-12-15]

Revision-history entry: Errata for issue #6300, adopted by the editor on 2026-12-15, before 1.0, with the fix in pull request #6662. The informative shared-skill preservation note after Section 8.3.1 said APM's winner for an exact overlapping managed skill file differs from [req-pr-003](/apm/specs/openapm-v01/#req-pr-003). It now says that for that file a direct dependency declared first wins, and among transitive dependencies the one first in lockfile order (depth, then repository URL) wins, as req-pr-003 requires; a frozen install keeps the recorded winner, and a change of winner prints one notice. Behavior-neutral under Section 9.4: no normative statement, requirement ID, keyword, schema or conformance fixture changes; the count stays 153 (148 MUST, 5 SHOULD).

Errata entry: **2026-12-15, Section 8.3 shared-skill note** (#6300, amendment 0.1.91). Informative only. The note on PR #3313 now says that for an exact overlapping managed skill file a direct dependency declared first wins, and among transitive dependencies the one first in lockfile order (depth, then repository URL) wins, as [req-pr-003](/apm/specs/openapm-v01/#req-pr-003) requires; a frozen install keeps the recorded winner, and a change of winner prints one notice.

### 0.1.92: policy contract pin

Scope record: https://github.com/microsoft/apm/issues/6626#issuecomment-7748858145.
Revises req-pl-009 (Section 6.6, governance MUST) in place, to read:

> A conforming **governance** implementation MUST emit a warning (never a
> parse error) when it encounters an unknown top-level key in
> `apm-policy.yml`, or an unknown key nested inside a known policy block.
> This guarantees newer policy files load on older clients without breaking
> the install. Vendor-extension keys matching `x-[a-z][a-z0-9-]*` are
> recognised per req-ext-001 and MUST NOT produce a warning; they are
> preserved silently. A policy MAY name the policy schema it targets in
> `$schema` and MAY set `schema_required: true` (valid only with `$schema`).
> When it does, an implementation that reads an older minor of that schema's
> major MUST refuse to evaluate the policy and fail closed, naming the
> required schema and the upgrade, without any network request; and an
> implementation MUST fail closed on any unknown top-level or nested key of
> that policy, vendor-extension keys excepted.

Requirements-manifest note for req-pl-009, carried at the cut: an unknown
key nested inside a known policy block warns like an unknown top-level key
(vendor-extension keys silent); a policy MAY name its schema in `$schema` and
set `schema_required: true`, and then a reader of an older minor of that
major refuses the policy and fails closed offline, naming the required
schema and the upgrade, and any unknown top-level or nested key of that
policy fails closed. The statement count is unchanged. The APM CLI reports
req-pl-009 as partial until the cut (amendment ahead).

### 0.1.94 (proposed): personal harness overlay

Proposed 2026-12-15 for pull request #6608 (team model, epic #6609). The
team decides what a project installs (`apm.yml`, `apm.lock.yaml`) and may
declare its harnesses in `targets:`; each developer may add a harness of
their own as a personal overlay that never edits a shared file. This
entry extends the personal-output rule of proposed amendment 0.1.89
(req-mf-030 clause (e), `targets: []`) to every
project with a team target set; the two do not differ where both apply.

Proposed Section 8.4 statement (consumer):

When a project's team target set is declared by `targets:` (the empty
list of 0.1.89 included) or inferred from its committed lockfile and
tracked harness folders, and the project is a git working copy, a
conforming **consumer** MAY also deploy to targets outside that set that
belong to this developer (personal targets). A personal target is chosen,
first source that names any: `--target` naming a target outside the team
set; a choice saved for this working copy outside version control; the
user's configured default; the session marker of a harness installed in
the user's home; a harness folder in the user's home; an untracked
project folder. A tracked project folder is the team's signal and never
selects a personal target, and a session marker alone never does. When a
consumer deploys personal targets it MUST:

- (a) plan team and personal outputs together before any write; the team
  output wins every collision of destination, native entry or
  harness-visible skill name, and an identical team output is reused, not
  written twice;
- (b) withhold, and name with its fix, a personal output whose destination
  git tracks (merged files included), that would add content to a folder a
  team harness reads, or whose harness does not load git-ignored files;
- (c) write personal output only to a path excluded by a rule that is not
  itself version-controlled, and never edit a shared file, as 0.1.89
  clause (e) requires;
- (d) record no personal output in the lockfile, which records the team
  set only (as 0.1.89 clause (b) does for the empty set); personal records
  live outside version control, per working copy, bound to its root
  identity;
- (e) never change a team verdict (policy, audit, drift) because of a
  personal output;
- (f) when a personal target is removed or its dependency uninstalled,
  delete only files whose bytes match what the consumer recorded writing,
  and keep and name edited ones, under the [req-lk-024](/apm/specs/openapm-v01/#req-lk-024)
  evidence; native activation for a personal target follows 0.1.89
  clause (f).

Outside a git working copy, or with no team target set, there are no
personal targets and selection is as in OpenAPM v0.1 Section 8.4.

[req-tg-001](/apm/specs/openapm-v01/#req-tg-001) is revised in place so
that the personal-target sources above are not auto-detection signals:
they select a personal target only, never a team target. Under Section
9.2 this relaxes a restriction: a consumer that deploys no personal
target conforms as before, and one that deploys a personal target
without (a) to (f) does not. Version skew: a consumer built to v0.1
ignores the personal choice and deploys the team set only. APM ships
this ahead of adoption (ruling R-AHEAD): CONFORMANCE reports req-tg-001
partial with an amendment-ahead 0.1.94 note until the cut adopts it.

### 0.1.96 (errata): Section 7.3.1 comma range list

[Section 7.3.1](/apm/specs/openapm-v01/#731-semver-dialect-normative) of
OpenAPM v0.1 pins the semver-range dialect to node-semver, and its range
operator table also defines a comma-separated range list as logical AND
(`>=1.0.0, <2.0.0`). node-semver has no comma form: its only AND separator
is whitespace. The two statements therefore disagree on what "the
node-semver dialect" admits.

This errata states the table's rule as the one explicit OpenAPM extension
to the node-semver dialect. Append to the first paragraph of Section 7.3.1:

> The dialect is node-semver with one extension: within a range list, a
> comma (with optional surrounding whitespace) separates comparators
> exactly as whitespace does, so `A, B` is read as `A B`. Every other
> range form follows node-semver.

Behavior-neutral under Section 9.4: it restates what the Section 7.3.1
table already requires and changes no requirement ID, keyword, statement
count, schema or conformance fixture. The `comma-and` case of
`tests/fixtures/spec-conformance/resolution/semver-dialect.json` stays as
it is.

## OpenAPM 1.0.0-rc.1 notes

Schema resource row proposed for the
[Appendix A](/apm/specs/openapm-v01/#appendix-a-normative-json-schemas-inline) table of
OpenAPM v0.1; the row and the note below are not part of v0.1:

| Schema                | Authoritative source (in-tree)                                                                       |
|-----------------------|------------------------------------------------------------------------------------------------------|
| OpenAPM 1.0.0-rc.1 manifest (proposed; outside the v0.1 contract) | [`schemas/manifest-1.0.0-rc.1.schema.json`](/apm/specs/schemas/manifest-1.0.0-rc.1.schema.json) (JSON Schema 2020-12); see the note below. |

> **OpenAPM 1.0.0-rc.1 manifest resource (proposed; outside the v0.1 contract).**
> The versioning decision on issue #6299
> (https://github.com/microsoft/apm/issues/6299#issuecomment-7741872899) starts
> the compatibility guarantee at 1.0.0 and fixes the membership of the OpenAPM
> 1.0.0-rc.1 file set by that release candidate's release-ledger entry;
> `manifest-1.0.0-rc.1.schema.json` is the first member published. Under that
> decision the rc.1 cut takes the constraints of the proposed 0.1.48 manifest
> candidate; only the resource's `$id`, `title`, `description` and one
> `$comment` differ from it. The cut therefore adopts no manifest-structure
> amendment these constraints reject; such an amendment enters a later release
> candidate under a new `$id`. If the cut does not take exactly these
> constraints, this resource is not listed in its release-ledger entry, the cut
> is numbered rc.2 or later, and this `$id` is never reassigned. The bytes are
> final at this `$id`, are pinned by sha256 in
> `tests/spec_conformance/published_schema_digests.json`, and stay unchanged
> when a later release candidate or 1.0.0 supersedes the resource. It carries no
> compatibility guarantee: a later 1.x resource need not accept every manifest
> this one accepts, each later APM release decides whether it still accepts a
> manifest naming this `$id`, and projects naming it are expected to move to the
> 1.0.0 resource. It does not change what this v0.1 Working Draft requires.
> Adopting it in `$schema` needs an APM release that recognises its `$id`; a
> manifest naming it does not name the Section 4.8.1 replacement selector, so
> [req-rpl-001](/apm/specs/openapm-v01/#req-rpl-001) does not admit `replace:` under it.
