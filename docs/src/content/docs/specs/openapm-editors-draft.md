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
| 0.1.93 | [#2818](https://github.com/microsoft/apm/issues/2818) | Substantive, not behavior-neutral (Section 9.2) | [req-mf-016](/apm/specs/openapm-v01/#req-mf-016) | Proposed: Section 9.3 panel and public comment pending |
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

### 0.1.93 (proposed): req-mf-016 local-path trust model

Proposed amendment for accepted issue #2818 (scope record
https://github.com/microsoft/apm/issues/2818#issuecomment-6278511521).
Status: proposed. The Section 9.3 panel of two qualified non-author
reviewers (implementation, and consumer and integrator experience) and
the 14-day public comment period are pending; neither is waived, and
issue-scope acceptance is not specification adoption. OpenAPM v0.1
keeps the current req-mf-016 text until a published version adopts
this amendment.

Proposed replacement for Section 4.3.5 of OpenAPM v0.1:

A local-path entry is resolved against a **source anchor**: the
directory of the manifest that declared it. The trust boundary is the
declaring manifest, not the consumer project root. A developer who
declares a local path, directly or through a local package they
added, trusts that layout, so an anchored path may leave the consumer
project root (for example `/work/app` depending on
`../shared-skills`). Containment boundaries apply where content is not
under that developer's control: packages that are not local, symbolic
links inside a copied package, and the consumer's own write
destinations.

Terms used below:

- **Local package**: a dependency that Section 7.1 classifies as local,
  or a marketplace entry that resolves to a local source through a
  catalog that is itself on the consumer filesystem and that the
  consumer registered (clause (e)(3)); in either case declared by the
  root manifest or by another local package.
- **Non-local package**: any declaring package that is not a local
  package, whatever its source (for example a git repository, a registry
  archive declared with `id:`, or a marketplace resolution). Clause (e)
  classifies it by the Section 7.1 kind of the reference through which
  it was fetched.
- **Source directory**: the directory that a local package's anchored
  path resolves to on the consumer filesystem, before materialization.
- **Supported single-file primitive**: a single file whose name ends
  in `.agent.md`, `.instructions.md` or `.prompt.md`.
- **Dependency directory**: `apm_modules/` under the installation
  scope root.

**[req-mf-016]** A conforming **consumer** implementation MUST
satisfy each of the following clauses for local-path entries:

- (a) **Recognition.** It MUST recognise dependency strings beginning
  with `./`, `../`, `/`, `~/`, `.\`, `..\`, or `~\`, and object entries
  that carry `path:` with neither `git:` nor `id:`, as Section 7.1
  classifies them, as local-path entries. Where a recognised entry's
  path is a Windows drive-letter path (for example `C:\` or `C:/`) or a
  UNC path (`\\server\share`), clauses (b) to (h) treat it as absolute;
  this clause adds no string prefix to the Section 4.3 local-path
  grammar.
- (b) **Source anchor.** Except as clause (e) requires, it MUST
  resolve a relative local path against its source anchor: for an
  entry declared by a local package, that package's source directory
  (not its materialized copy), at every installation scope; for a
  direct entry at project scope, the directory containing the root
  manifest. An absolute path, or a home-relative path after `~`
  expansion, is not resolved against the source anchor.
- (c) **Trusted-local admission.** Except as clause (e) requires, it
  MUST NOT refuse an anchored local path solely because the resolved
  directory lies outside the consumer project root. A path that does
  not resolve to an existing package or supported single-file
  primitive MUST fail the install with a diagnostic naming the
  declared path.
- (d) **Unanchored user-scope input.** At user scope a direct entry
  has no source anchor. The consumer MUST refuse a relative direct
  entry at user scope with a diagnostic naming the path, and MUST
  NOT resolve it against the current working directory, the user
  manifest directory, or any other implicit location.
- (e) **Non-local declarers.** The consumer MUST NOT resolve a
  local-path entry declared by a non-local package against the consumer
  filesystem. It MUST classify the declarer by the Section 7.1 kind of
  the reference through which the declarer was fetched, after
  marketplace resolution, and never by the declarer's own content or
  source string. (1) Registry: the consumer MUST refuse every local-path
  entry the declarer declares. (2) Git (git-semver or git-literal): the
  consumer MUST resolve a relative path inside the declarer's
  repository, relative to the declaring package's directory within that
  repository (its virtual path, if any), as a same-repository git
  dependency. It MUST fetch that dependency at the resolved commit
  recorded for the declaring package, MUST NOT re-resolve a symbolic ref
  independently, and MUST record that commit as the dependency's
  `resolved_commit`; a frozen install MUST fail closed, naming the
  entry, when the two locked commits differ. When no full resolved
  commit is available for the declaring package, the consumer MUST
  resolve the entry from the same fetched snapshot as the declaring
  package or refuse it, and MUST NOT fall back to the declaring
  package's symbolic ref. The consumer MUST refuse an absolute path, a
  home-relative path, or a relative path that leaves the repository
  root. (3) Marketplace: the declarer takes the Section 7.1 kind of the
  source its marketplace entry resolves to, and leg (1), (2) or (4)
  applies to that kind. A declarer whose entry resolves to a local
  source is a local package (see Terms) only when the catalog is itself
  on the consumer filesystem and the consumer registered it (the root
  manifest `marketplaces:` list under
  [req-mf-028](/apm/specs/openapm-v01/#req-mf-028), or the consumer's
  own configuration); otherwise the consumer MUST refuse every
  local-path entry the declarer declares. (4) Any other kind, including
  a kind that a later version defines: the consumer MUST refuse every
  local-path entry the declarer declares. Each refusal MUST fail the
  install with a non-zero exit, as clause (c) does. Its diagnostic MUST
  name the declared path and the declaring package, and MUST NOT include
  a resolved filesystem location.
- (f) **Symlink containment.** (1) Containment is measured against the
  real (fully resolved) path of the package directory. If the declared
  path is itself a link, it is resolved to its real target before
  clauses (c) and (f) are evaluated. Windows junctions and other reparse
  points count as symbolic links. (A hard link cannot be told apart from
  a regular file and is copied as a regular file.) When copying a local
  directory package, the consumer MUST copy each link inside it as the
  content of its target only when that target resolves inside the real
  package directory. Repository metadata is exempt from this copy: a
  `.git` entry at any depth, and any link that resolves into one, is not
  copied, and every other link keeps this containment rule. A link that
  resolves outside the real package directory, is broken or forms a
  cycle, or an entry that is a FIFO, socket or device file, MUST fail
  the install of that package, naming the entry; on failure the
  destination MUST be left as it was before the install, or absent. (2)
  A single-file local dependency whose declared path is a symbolic link
  MUST be refused. req-sc-015 applies to the materialized copy.
- (g) **Destination safety.** The materialization destination of a local
  package MUST be derived inside the consumer's dependency directory
  independently of the source location, and an entry whose destination
  name would escape that directory MUST be refused. Deployment of a
  local package's primitives MUST apply the same destination containment
  as any other dependency. Clause (c) widens only where content is read
  from, never where it is written. Two local entries whose source
  directories differ MUST NOT share a materialization destination. The
  consumer MUST refuse the install with a diagnostic naming both
  declared paths, unless an alias
  ([req-mf-025](/apm/specs/openapm-v01/#req-mf-025)) separates them.
- (h) **Lock and identity.** The identity of a local-path dependency is
  its anchored path, spelled from the real (fully resolved) paths of its
  source directory and of the consumer project root, relative to that
  root, in forward-slash form and without a leading `./`. Two entries
  with the same identity are the same dependency for deduplication and
  cycle detection. The lock entry MUST record `anchored_local_path`, the
  anchor of record. It MUST record `declaring_parent` (the lock key of
  the declaring local package) if and only if a local package, not the
  root manifest, declared the entry; when several local packages declare
  one identity, `declaring_parent` names the first in
  [req-rs-001](/apm/specs/openapm-v01/#req-rs-001) order. A frozen
  install MUST recompute each entry's anchor from its `local_path` and
  the source directory of its `declaring_parent` (or the root manifest
  directory when that field is absent), and MUST fail closed, naming the
  entry, when the anchor cannot be recomputed or differs from the
  recorded `anchored_local_path`. A lock entry written before this
  amendment that lacks both fields MUST NOT fail a frozen install for
  their absence alone. `anchored_local_path` MUST be relative to the
  project root when the source directory and the project root lie in one
  repository, or when neither lies in a repository and their nearest
  common ancestor is neither a filesystem or drive root nor the user's
  home directory or one of its ancestors. Otherwise it MAY be the
  absolute path, and the consumer MUST disclose each absolute anchored
  path in install output.

Note (informative): this amendment defines no workspace semantics;
Section 4.8 remains reserved, and req-mf-021 is unchanged.

**Proposed Section 5.2 rows.** The per-entry lock field table gains
these rows; the new fields are OPTIONAL additions under Section 9.2
"Adding a new OPTIONAL field", and lockfile_version is not bumped.

| Field | Required | Meaning |
|-------|----------|---------|
| `declaring_parent` | OPTIONAL (additive) | Lock key of the local package that declared this local entry; present if and only if a local package declared it, and when several did, the first in req-rs-001 order. See req-mf-016 (h). |
| `anchored_local_path` | OPTIONAL (additive) | The anchor of record: the entry's identity under req-mf-016 (h), relative to the consumer project root except where (h) permits an absolute path. |
| `local_path` | unchanged | Path as declared, relative to its source anchor; see req-mf-016 (h). |

**Proposed Section 10 addition (informative): Local-path escape from an
untrusted declaring package.** A non-local package could use a local
path to read consumer files, and a copied package could use a symbolic
link to expose content outside it or a destination name to write outside
the dependency directory. Clause (e) refuses every local path declared
by a registry package or by a package of a kind it does not recognise,
and confines a git declarer's local paths to its own repository at its
resolved commit; clause (f) contains links, clause (g) contains
destinations, clause (h) keeps a developer's absolute layout out of the
lockfile wherever a portable spelling exists, and clause (d) removes any
implicit anchor. Proposed Section 10.11 row:

| # | Attack surface | Mitigation requirement(s) | Posture |
|---|----------------|---------------------------|---------|
| 27 | Local-path escape from an untrusted declaring package | [req-mf-016](/apm/specs/openapm-v01/#req-mf-016) (d) to (h), [req-sc-015](/apm/specs/openapm-v01/#req-sc-015) | Consumer-default |

**Version treatment.** Classified against the OpenAPM v0.1 text only:
reversing the v0.1 refusal of `..` segments that escape the project
root ("MUST refuse" becomes "MUST NOT refuse" for anchored paths) and
adding the MUST obligations in clauses (d) to (h) is
breaking under Section 9.2. It requires a minor version bump and the Section 9.5
migration window, and this entry is the Section 9.5 announcement. No
removal or enforcement takes effect earlier than 90 days after that
announcement. It is a normative amendment and needs the full Section
9.3 process.

**Requirement-level revision history.** req-mf-016 (Section 4.3.5,
consumer, MUST): the former second sentence, which required refusing any
local-path entry whose `..` segments escape the project root, is
replaced by clauses (a) to (h). Clause (a) keeps the recognition rule
and also names `path:` object entries, which Section 7.1 already
classifies as local. Keyword, section and conformance class are
unchanged; no normative statement is added (the count stays as in
OpenAPM v0.1).

**Migration.** Once a published version adopts this amendment:

- Newly conforming: consumers that admit anchored sibling paths.
- Newly nonconforming: consumers that refuse anchored sibling paths;
  consumers that read paths declared by non-local packages from the
  consumer filesystem; consumers that resolve user-scope relative
  entries against the current working directory; consumers that copy
  escaping symbolic links; and consumers that record no recomputable
  lock anchor for a local entry.

An implementation that implemented the former refusal needs to admit
anchored sibling paths to conform after adoption.

**Conformance until adoption.** The reference implementation already
admits trusted-local sibling paths, as this amendment proposes. Its
conformance statement therefore reports req-mf-016 as partial with an
amendment-ahead note naming 0.1.93, cells bound to clauses (b) to (h)
carry no OpenAPM v0.1 requirement marker, and that partial note names
each clause or leg the implementation does not yet meet or no passing
cell evidences.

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
