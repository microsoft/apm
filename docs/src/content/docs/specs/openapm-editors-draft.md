---
title: OpenAPM editor's draft
description: Proposed amendments to OpenAPM, collected for the next release cut. Not a published version.
sidebar:
  order: 2
---

Editor's draft, not a published version, no guarantee.

> **OpenAPM 1.0.0 is published** at [/apm/specs/openapm-v100/](/apm/specs/openapm-v100/)
> (exact URL `/spec/v1.0.0`). It was cut on 2026-12-18 from OpenAPM v0.1 and the
> amendments this page marks adopted for 1.0.0, plus 0.1.87, 0.1.89, 0.1.91,
> 0.1.92, 0.1.94 to 0.1.96, 0.1.99, 0.1.100, 0.1.103, 0.1.104, 0.1.105, 0.1.107 and 0.1.108 (see the 1.0.0 row of its
> Appendix D). 0.1.88, 0.1.97 and 0.1.98 were not adopted. The entries below are
> kept as the record of that cut. New amendments are numbered against the next
> version and published only in a later version.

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
| 0.1.48 | #3223 | Substantive, not behavior-neutral (Section 9.2): structural validator outcomes change; prose requirement text unchanged | [req-mf-011](/apm/specs/openapm-v01/#req-mf-011), [req-mf-012](/apm/specs/openapm-v01/#req-mf-012) (validator outcomes only) | Adopted for OpenAPM 1.0.0 final by maintainer decision, 2026-12-16; no Section 9.3 panel or comment period (review panels are not run before 1.0) |
| 0.1.87 | #5772 | Substantive, not behavior-neutral (Section 9.2) | req-mf-005, req-tg-008, req-tg-001 (verdicts only, no text change) | Proposed, not adopted |
| 0.1.88 | #5542 | Additive: optional policy field `mcp.require_pinned_version` | None (no requirement ID, keyword or statement count changes) | Proposed; pending editor decision, not adopted |
| 0.1.89 | #6615 (epic #6609) | Substantive, not behavior-neutral (Section 9.2) | [req-mf-030](#req-mf-030) (new); [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) (revised in place); back-references in [req-lk-020](/apm/specs/openapm-v01/#req-lk-020), [req-lk-021](/apm/specs/openapm-v01/#req-lk-021), [req-na-002](/apm/specs/openapm-v01/#req-na-002), [req-tg-011](/apm/specs/openapm-v01/#req-tg-011) and Section 8.4 | Proposed, not adopted; amendment-ahead in APM |
| 0.1.90 | [#4864](https://github.com/microsoft/apm/issues/4864) | Informative note (pre-1.0 bug fix) | None | Proposed in [#6655](https://github.com/microsoft/apm/pull/6655); accepted by the editor, 2026-12-15 |
| 0.1.91 | #6300 | Errata, behavior-neutral (Section 9.4) | None (informative note after Section 8.3.1) | Adopted by the editor, 2026-12-15 |
| 0.1.92 | #6626, #6638 | minor | [req-pl-009](/apm/specs/openapm-v01/#req-pl-009) | Proposed |
| 0.1.93 | [#2818](https://github.com/microsoft/apm/issues/2818) | Substantive, not behavior-neutral (Section 9.2) | [req-mf-016](/apm/specs/openapm-v01/#req-mf-016) | Adopted for OpenAPM 1.0.0 final by maintainer decision, 2026-12-16; no Section 9.3 panel or comment period (review panels are not run before 1.0) |
| 0.1.94 | #6608 (epic #6609) | Substantive, not behavior-neutral (Section 9.2) | req-tg-001 (revised in place); one new consumer statement in Section 8.4; consistent with proposed 0.1.89 req-mf-030 | Proposed, not adopted; amendment-ahead in APM |
| 0.1.95 | #6659 (#3703) | Substantive, not behavior-neutral (Section 9.2) | [req-pl-001](/apm/specs/openapm-v01/#req-pl-001) (revised in place); [req-pl-021](/apm/specs/openapm-v01/#req-pl-021), [req-pl-022](/apm/specs/openapm-v01/#req-pl-022) cited | Proposed, not adopted; amendment-ahead in APM |
| 0.1.96 | none (PR-keyed under #6299) | Errata, behavior-neutral (Section 9.4) | None ([req-rs-007](/apm/specs/openapm-v01/#req-rs-007) text unchanged; Section 7.3.1 dialect statement clarified) | Proposed, not adopted |
| 0.1.97 | #3703 ([scope record](https://github.com/microsoft/apm/issues/3703#issuecomment-7755772195)) | Normative addition, non-breaking (Section 9.2: a new optional policy layer and an optional `required` field) | One new governance MUST (ID allocated at adoption); [req-pl-004](/apm/specs/openapm-v01/#req-pl-004) applies to the admin leaf, text unchanged | Proposed, not adopted |
| 0.1.98 | #3703 ([scope record](https://github.com/microsoft/apm/issues/3703#issuecomment-7755772195)) | Normative addition, non-breaking (Section 9.2: composition order of the 0.1.97 layer and a path rule for an optional block) | 0.1.97's machine policy statement (composition beneath every source); Section 6.3.5 `unmanaged_files.directories` (client roots outside the scope root); [req-pl-006](/apm/specs/openapm-v01/#req-pl-006) and [req-pl-015](/apm/specs/openapm-v01/#req-pl-015) text unchanged | Proposed, not adopted |
| 0.1.99 | #6298 | Deprecation notice (deprecated in 1.0.0; removed no earlier than OpenAPM 2.0.0, and not before the later of 2027-02-17 and 90 days after 1.0.0 is published) | [req-mf-005](/apm/specs/openapm-v01/#req-mf-005), [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) (Sections 4.2, 4.2.1 and 8.5.3 `target:`); [req-mf-006](/apm/specs/openapm-v01/#req-mf-006) (reconciled at the cut) | Proposed, not adopted |
| 0.1.100 | #6299, #6626 | Substantive, not behavior-neutral (Section 9.2) | New [req-sid-001](#req-sid-001), [req-sid-002](#req-sid-002) (MUST) and [req-sid-003](#req-sid-003) (SHOULD), proposed Section 9.6 | Proposed, not adopted |
| 0.1.101 | #6797 | Substantive, not behavior-neutral (Section 9.2) | [req-rs-001](/apm/specs/openapm-v01/#req-rs-001) (clauses 1 and 2 revised in place; its Cycles rule revised after adoption, #6891, PR #6908); [req-rs-010](/apm/specs/openapm-v01/#req-rs-010) (consequential: every range named); [req-lk-009](/apm/specs/openapm-v01/#req-lk-009) and [req-rs-004](/apm/specs/openapm-v01/#req-rs-004) (consequential: multi-chain replay); no count change | Adopted for OpenAPM 1.0.0 final by maintainer decision, 2026-12-16; no Section 9.3 panel or comment period (review panels are not run before 1.0) |
| 0.1.103 | #6616 (#5955) | Substantive, not behavior-neutral (Section 9.2) | [req-tg-001](/apm/specs/openapm-v01/#req-tg-001) (revised in place: the team target set of a project without `targets:`) | Adopted for OpenAPM 1.0.0 final by maintainer decision (D2), 2026-12-17; no Section 9.3 panel or comment period (review panels are not run before 1.0) |
| 0.1.104 | #3110 | Substantive, not behavior-neutral (Section 9.2) | [req-sc-004](/apm/specs/openapm-v01/#req-sc-004) (clause (d) revised in place), [req-sc-002](/apm/specs/openapm-v01/#req-sc-002) (revised in place); no count change | Adopted for OpenAPM 1.0.0 final by editor decision, 2026-12-17, on the CEO ruling relayed by the Regent (scope record https://github.com/microsoft/apm/issues/3110#issuecomment-7805992056); no Section 9.3 panel (review panels are not run before 1.0) |
| 0.1.105 | #6981 (epic #6609) | Substantive clarification of a proposed requirement (Section 9.2); no requirement ID, keyword or statement count changes | [req-mf-030](#req-mf-030) as proposed by 0.1.89 (one sentence appended; clarifies req-mf-030 as proposed by 0.1.89) | Adopted for OpenAPM 1.0.0 final by maintainer decision, 2026-12-17, together with 0.1.89; no Section 9.3 panel or comment period (review panels are not run before 1.0) |
| 0.1.107 | PR #7005 | Substantive, not behavior-neutral (Section 9.2) | [req-pl-018](/apm/specs/openapm-v01/#req-pl-018) (clause (a) revised in place; the Section 6.3.1 `deny` row); no count change | Adopted for OpenAPM 1.0.0 final by editor decision, 2026-12-18; no Section 9.3 panel (review panels are not run before 1.0) |

## Proposed for OpenAPM 1.1

Amendments to the published OpenAPM 1.0.0, numbered `1.1-NN`.

| Number | Issue | Class | Requirement IDs affected | Status |
|--------|-------|-------|--------------------------|--------|
| 1.1-02 | #6989 ([scope record](https://github.com/microsoft/apm/issues/879#issuecomment-7822270249)) | Minor; Experimental, outside the guarantee (Appendix F); Section 9.1 exception 2 for the top-level `oci` policy key. No verdict on a 1.0.0-conforming document changes. Verdict classes changed only for a consumer providing the capability: (a) `oci-form` strings, rejected under [req-mf-007](/apm/specs/openapm-v100/#req-mf-007), are accepted; (b) a `source: oci` lockfile entry, refused under req-lk-027 (amendment 1.1-03, unimplemented `source` values), is accepted; (c) the top-level `oci` policy block, warned under [req-pl-009](/apm/specs/openapm-v100/#req-pl-009), is evaluated | New: req-oci-001 to req-oci-020 (+20: 18 MUST, 2 SHOULD; Section 7.1.1, Appendix C, Section 11.3.2). Unchanged, scoped out for `source: oci`: [req-mf-007](/apm/specs/openapm-v100/#req-mf-007), [req-rs-008](/apm/specs/openapm-v100/#req-rs-008), [req-lk-002](/apm/specs/openapm-v100/#req-lk-002), [req-lk-003](/apm/specs/openapm-v100/#req-lk-003), [req-lk-005](/apm/specs/openapm-v100/#req-lk-005), [req-lk-013](/apm/specs/openapm-v100/#req-lk-013), [req-pl-006](/apm/specs/openapm-v100/#req-pl-006), [req-pl-009](/apm/specs/openapm-v100/#req-pl-009), [req-rs-009](/apm/specs/openapm-v100/#req-rs-009), Section 7.9, Section 10.12. Informative pointer added: Section 1.1. Sections touched: Section 7.1.1, Section 7.11, Section 9.6, Appendix C, Section 11.3.2, Section 11.3.4, requirements manifest | Proposed for 1.1; Section 9.3 panel and 14-day comment period pending. Depends on amendment 1.1-03 (#7045, drafted; not yet in this draft; req-lk-026, req-lk-027: the shared lockfile version "5" and the refusal of an unimplemented `source` value): adopted together with 1.1-03, or after it |

## Amendment text

### 0.1.48: corrected manifest schema candidate

Amendment for issue #3223 (scope record
https://github.com/microsoft/apm/issues/3223#issuecomment-6303079384).
Status: adopted for OpenAPM 1.0.0 final by maintainer decision of
2026-12-16. Review panels are not run before 1.0, so no Section 9.3
panel or public comment period was held for it. The resource it selects,
[`schemas/manifest-v0.1.48.schema.json`](/apm/specs/schemas/manifest-v0.1.48.schema.json),
is already published and keeps its bytes. The OpenAPM 1.0.0-rc.2 cut
carried it marked "pending Section 9.3 panel; not adopted".

Amendment text, as recorded in OpenAPM v0.1 Appendix D (proposed
2026-10-21):

Schema correction candidate for issue #3223; existing prose requirement text (req-mf-011, req-mf-012) and statement count are unchanged. The structural validator validation outcomes change as described below. Selects a distinct manifest resource for Sections 4.3.2, 4.3.6 and 4.4. Compared with the old structural validators, Git plus subpath, registry ID plus registry/version, registry MCP objects and valid self-defined MCP objects can newly pass; incomplete registry identities, empty source fields, invalid MCP field types and missing transport/command/URL or whitespace-command violations can newly fail. Git/id conflicts remain rejected. These are observable validator changes, not behavior-neutral schema errata under Section 9.4. The old v0.1 and 0.1.41 URLs, IDs and bytes remain unchanged; no field or feature is removed from the prose contract. Existing requirements, statement count (129: 124 MUST, 5 SHOULD), working-draft behavior and runtime safeguards are unchanged. Section 9.3 non-author review and the subsequent 14-day public comment period remain pending; product scope acceptance is not ratification. Section 9.2 classification of this correction is pending human determination under the Section 9.3 amendment process. In-tree selection proves neither public deployment nor released CLI support.

At adoption the editor records what the panel would have determined:

- Class: substantive under Section 9.2, because structural validator
  outcomes change in both directions. The prose requirement text, every
  requirement verdict and the statement count are unchanged, so a
  consumer that conforms to the req-mf-011 and req-mf-012 prose is
  unaffected, and the Section 9.5 migration window does not apply.
- The Appendix D row above reads, at the cut, with its sentences on
  pending Section 9.3 review and pending classification replaced by this
  adoption status.
- A later withdrawal is no longer open for 1.0.0; `manifest-v0.1.48`
  keeps its bytes and its `$id`.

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

### 0.1.89: an empty `targets:` list declares no team harness (proposed)

Proposed 2026-12-15 in pull request #6613 for accepted issue #6615 (scope
record https://github.com/microsoft/apm/issues/6615#issuecomment-7741143966;
part of epic #6609). Pending editor decision; the number is provisional. On
adoption the published text changes as follows; until then OpenAPM v0.1,
its requirements manifest and its schemas keep their bytes, and a v0.1
consumer still rejects an empty `targets:` list.

**Section 4.2, `targets` row of the field table**, replaced by:

| Field | Required | Type |
|-------|----------|------|
| `targets`       | no       | string or list of lowercase canonical identifiers, the alias `vscode` (deprecated by amendment 0.1.61, adopted 2026-11-19; denotes `copilot`), or `all`; an empty list declares no team harness in a project manifest and adds no package-side restriction in a dependency (see [req-mf-030](#req-mf-030)); mutually exclusive with `target` (see [Section 4.2.1](/apm/specs/openapm-v01/#421-target) and [req-tg-008](/apm/specs/openapm-v01/#req-tg-008)) |

**Section 4.2.1, new statement** (consumer MUST, after the `targets` text):

<a id="req-mf-030"></a>
**[req-mf-030]** A conforming **consumer** implementation MUST accept an
empty list under `targets:` in a project manifest as a declared, empty
team target set: the team commits no harness files, and every harness is
the individual developer's own. For such a project the consumer MUST
meet clauses (a) to (f); clause (g) governs user scope. (a) It MUST NOT
read the empty list as an omitted field: it MUST NOT select a team
target from auto-detection, from the expansion of `all`, or from the
`minimal` fallback ([req-tg-001](/apm/specs/openapm-v01/#req-tg-001)); a manifest with neither
`targets:` nor `target:` keeps its omitted-field meaning, and a null
`targets:` value stays invalid under [req-tg-008](/apm/specs/openapm-v01/#req-tg-008). (b) A
lockfile it writes MUST NOT add a deployed harness output record that
the prior lockfile does not hold, and MUST omit such a field when it
would be empty ([req-lk-011](/apm/specs/openapm-v01/#req-lk-011)); dependency resolution and
integrity state are recorded as for any other project. Deployed harness
output is every lockfile field that records a deployed file or a
deployed root: at this revision `deployed_files`,
`local_deployed_files`, `deployed_file_hashes`,
`local_deployed_file_hashes` and `native_plugin`; `mcp_servers`,
`mcp_configs`, `target_subset` and every other field are resolution and
integrity state. (c) It MUST preserve unchanged a deployed harness
output record the prior lockfile holds (a path with its hash entry, a
`native_plugin` mapping byte for byte) as one whose governing target it
cannot determine under [req-lk-020](/apm/specs/openapm-v01/#req-lk-020), and MUST treat a
consumer-owned merge-based hook entry or ownership record that a prior
install wrote for a team target as indeterminate under
[req-lk-021](/apm/specs/openapm-v01/#req-lk-021). It MUST NOT deploy, restore or natively
activate anything, or write a [req-na-004](/apm/specs/openapm-v01/#req-na-004) enable value, as
team output because a prior lockfile records it, and MUST NOT delete or
modify the file of a preserved record except under clause (d) or, when
the owning dependency itself is removed, under
[req-lk-024](/apm/specs/openapm-v01/#req-lk-024). (d) The conforming migration of preserved
records is an explicit, user-invoked operation that removes the last
declared team target or, for a manifest that already declares the empty
list, the team targets the lockfile still records. That operation MUST
leave the empty list declared; MUST delete a team output file only when
the evidence of [req-lk-024](/apm/specs/openapm-v01/#req-lk-024), never a lockfile hash alone,
shows that the bytes on disk are the ones the consumer deployed; MUST
keep every other such file and name each kept file once with its manual
resolution; MUST apply [req-lk-021](/apm/specs/openapm-v01/#req-lk-021) to the merge-based hook
state that clause (c) preserved as for a removed target; and MUST drop
every deployed harness output record, with its hash entry, from the
lockfile. (e) Deployment for a harness that the individual developer
selects (for example one the consumer detects in that developer's
environment) is personal output: the consumer MUST NOT record it in the
lockfile, and MUST write it only to a path that the project's version
control does not track and that a rule which is not itself
version-controlled excludes (a version-controlled rule does not qualify,
because a later commit can withdraw it; in a project without version
control every path is eligible). When a path is not eligible, or the
consumer cannot establish that it is, the consumer MUST NOT write it and
MUST emit a diagnostic naming it. (f) It MUST NOT natively activate a
plugin at project scope under [Section 8.5.11](/apm/specs/openapm-v01/#8511-native-plugin-activation-profile): it MUST NOT deploy a plugin
root under the project profile root, generate or change the project
marketplace file, or write a project-scope activation entry, except
removal under clause (d) or [req-lk-024](/apm/specs/openapm-v01/#req-lk-024). Notwithstanding
[req-na-004](/apm/specs/openapm-v01/#req-na-004), a `native_plugin` record that clause (c) preserves adds
nothing to the set of plugins activated at project scope, the next
lockfile requires nothing because of it, and the consumer removes the
plugin root, marketplace entry and activation entries that it names
only under clause (d) or req-lk-024. A plugin's content for a harness
the developer selects is personal output under clause (e). For a
schema-bearing Agent Plugins v1 dependency,
[req-tg-011](/apm/specs/openapm-v01/#req-tg-011) governs that output:
the consumer registers the dependency under
[req-tg-013](/apm/specs/openapm-v01/#req-tg-013) only where the
registration writes solely to paths that clause (e) admits, and
otherwise skips its deployment with the req-tg-011 diagnostic. (g) In a user-scope manifest, the
consumer MUST reject an empty `targets:` list before any write, with a
diagnostic naming the declaration.

> **Compatibility note (non-normative).** Before amendment 0.1.89,
> [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) required a consumer to reject an empty
> `targets:` list, and consumers built to that text (APM releases before
> the one that ships this amendment) refuse such a manifest before any write. The refusal fails
> closed, so an older consumer never mistakes an empty team for
> auto-detection, but it cannot install the project. A project that
> declares `targets: []` is expected to state the minimum consumer
> version it needs where its contributors read install instructions, and
> a consumer that refuses a manifest shape that a later revision admits
> is expected to name the upgrade in its diagnostic. The same refusal
> applies when a dependency package declares `targets: []`: an older
> consumer refuses every project that depends on it. Because an empty
> list in a dependency adds no package-side restriction, a package meant
> to install on older consumers omits the field, which has the same
> effect. Omitting the field also restores its omitted-field meaning,
> auto-detection included, for the package's own repository, so a
> package that also declares no team harness for its own contributors
> cannot do both until those contributors run a consumer that admits
> the empty list.

**Section 8.5.3, [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) revised in place.** The
sentences that read:

> A null value under singular `target:` is treated as field omission for
> legacy compatibility; a consumer MUST reject an empty string or empty
> list. A declaration with both fields (even when either value is null),
> a null or empty `targets:` value, a `targets:` token that is not
> canonical, `vscode`, or `all`, or a `target:` token that does not satisfy
> [req-mf-005](/apm/specs/openapm-v01/#req-mf-005) MUST be rejected before target-scoped
> deployment with a diagnostic naming the invalid declaration or token.
>
> When no explicit package field exists, a consumer MAY infer an
> additional legacy hook-only restriction from the final path component.

read instead:

> A null value under singular `target:` is treated as field omission for
> legacy compatibility; a consumer MUST reject an empty string or empty
> list under singular `target:`. In a dependency package's declaration, an
> empty `targets:` list states that package's own team choice under
> [req-mf-030](#req-mf-030) and adds no package-side restriction. For a
> project manifest that declares an empty `targets:` list, term (a) is the
> set of harnesses the developer selects under clause (e) of
> [req-mf-030](#req-mf-030). An
> empty `targets:` list in a user-scope manifest is rejected under
> [req-mf-030](#req-mf-030). A declaration with both fields (even when either value is null),
> a null or empty-string `targets:` value, a `targets:` token that is not
> canonical, `vscode`, or `all`, or a `target:` token that does not satisfy
> [req-mf-005](/apm/specs/openapm-v01/#req-mf-005) MUST be rejected before target-scoped
> deployment with a diagnostic naming the invalid declaration or token.
>
> When no explicit package field exists (for this inference an empty
> `targets:` list counts as none), a consumer MAY infer an
> additional legacy hook-only restriction from the final path component.

**Back-references, in place.** [req-lk-020](/apm/specs/openapm-v01/#req-lk-020) gains:

> For a project manifest that declares an empty `targets:` list, prior
> records are preserved and migrated under clauses (c) and (d) of
> [req-mf-030](#req-mf-030).

[req-lk-021](/apm/specs/openapm-v01/#req-lk-021) gains:

> For a project manifest that declares an empty `targets:` list, clause
> (c) of [req-mf-030](#req-mf-030) treats merge-based hook state that a
> prior install wrote for a team target as indeterminate, and clause (d)
> retires it.

[req-na-002](/apm/specs/openapm-v01/#req-na-002) gains:

> For a project manifest that declares an empty `targets:` list, clause
> (f) of [req-mf-030](#req-mf-030) forbids project-scope native activation,
> and clause (c) preserves a prior `native_plugin` record byte for byte;
> the deployed plugin roots and the generated marketplace file that such a
> record names stay project files under this requirement. Until clause
> (d) of [req-mf-030](#req-mf-030) or [req-lk-024](/apm/specs/openapm-v01/#req-lk-024) removes the record, the consumer MUST
> apply the root-digest drift check of this requirement to the plugin
> roots it names, without writing to them, and MUST report a mismatch
> with the drift diagnostic this requirement defines.

[req-tg-011](/apm/specs/openapm-v01/#req-tg-011) gains:

> For a project manifest that declares an empty `targets:` list, the
> consumer retires a registration that an earlier operation made for a
> team target only under clause (d) of [req-mf-030](#req-mf-030) or
> [req-lk-024](/apm/specs/openapm-v01/#req-lk-024); until then clause (c)
> of req-mf-030 preserves it, and the retirement duty above does not apply
> to it.

The req-na-002 lockfile-only derivation, its ignore-file prohibition and
its requirements-manifest note are unchanged, as are
[req-na-003](/apm/specs/openapm-v01/#req-na-003),
[req-na-004](/apm/specs/openapm-v01/#req-na-004) and Section 10.18.

[Section 8.4](/apm/specs/openapm-v01/#84-target-detection-signals-normative), opening sentence, reads:

> When the user has not specified a target via `--target` or in the
> manifest's `targets:` or `target:` field, the consumer auto-detects from
> filesystem signals. A declared empty `targets:` list is specified:
> auto-detection selects no team target for it ([req-mf-030](#req-mf-030)
> clause (a)), and a harness detected in the developer's environment is
> personal output under clause (e).

**Appendix A.** A distinct manifest resource,
[`schemas/manifest-v0.1.89.schema.json`](/apm/specs/schemas/manifest-v0.1.89.schema.json)
(the 0.1.48 contract without `minItems` on the `targets` list), is selected;
the v0.1, 0.1.41 and 0.1.48 resources keep their IDs and bytes and still
reject the empty list. The schema note gains:

> Amendment 0.1.89
> selects a further manifest resource that admits an empty `targets` list
> ([req-mf-030](#req-mf-030)) on the 0.1.48 contract. All use distinct `$id`
> URLs. The earlier v0.1, 0.1.41 and 0.1.48 manifest resources and the 0.1.41,
> 0.1.46 and 0.1.60 lockfile resources remain available with unchanged IDs
> and bytes.

The manifest row of the schema table becomes:

| Manifest (`apm.yml`)  | [`schemas/manifest-v0.1.89.schema.json`](/apm/specs/schemas/manifest-v0.1.89.schema.json) (JSON Schema 2020-12; proposed). |

and the validator paragraph reads:

> Consumers checking the structural constraints for [req-mf-025](/apm/specs/openapm-v01/#req-mf-025)
> can use the 0.1.41 resources (noting their known rejections of valid dependency
> forms described below) or the selected 0.1.89 manifest resource, the corrected 0.1.48 contract
> that also admits an empty `targets` list ([req-mf-030](#req-mf-030)).
> The latter checks Git subpaths, registry identities and the MCP forms already
> defined in Sections 4.3.2 and 4.3.6, including [req-mf-011](/apm/specs/openapm-v01/#req-mf-011) and
> [req-mf-012](/apm/specs/openapm-v01/#req-mf-012), in both dependency blocks. Consumers checking
> dependency source-identity constraints under req-mf-011 and MCP transport
> obligations under req-mf-012 should validate against the 0.1.89 resource (or the 0.1.48 resource, which
> additionally rejects an empty `targets` list) or the prose directly; the older resources reject valid forms for those
> requirements.

**Appendix C** gains the row below, Sections 4.9 and 11.3.2 list
[req-mf-030](#req-mf-030), and the statement count rises to 154 (149 MUST,
5 SHOULD):

| Requirement ID | Keyword | Section | Class |
|----------------|---------|---------|-------|
| [req-mf-030](#req-mf-030)                | MUST    | 4.2.1   | consumer    |

**Appendix D** gains this row:

| Version | Date | Change |
|---------|------|--------|
| 0.1.89 (proposed) | 2026-12-15 | Amendment for accepted issue #6615 (scope record https://github.com/microsoft/apm/issues/6615#issuecomment-7741143966; part of epic #6609, team model: the lockfile is the team's, your harness is yours). Pending editor decision; the number is provisional. Added [req-mf-030](#req-mf-030) (Section 4.2.1, consumer MUST, one statement with lettered clauses): `targets: []` in a project manifest is a declared, empty team target set; the team commits no harness files and every harness is the individual developer's own. (a) It is never read as an omitted field (no team target from auto-detection, `all` or `minimal`); an absent field keeps its auto-detection meaning and null stays invalid. (b) The lockfile adds no deployed harness output record (`deployed_files`, `local_deployed_files`, `deployed_file_hashes`, `local_deployed_file_hashes`, `native_plugin`) and omits such a field when empty; `mcp_servers`, `mcp_configs` and `target_subset` stay resolution and integrity state. (c) Prior records are preserved unchanged (paths with hash entries, `native_plugin` byte for byte) under the [req-lk-020](/apm/specs/openapm-v01/#req-lk-020) indeterminate branch, and merge-hook state under [req-lk-021](/apm/specs/openapm-v01/#req-lk-021); nothing is deployed, restored, natively activated or enabled as team output from a prior record, and a preserved file is deleted or modified only by the migration or by removal of its dependency. (d) The conforming migration is the explicit, user-invoked operation that removes the last declared team target, or the recorded team targets of a manifest that already declares the empty list: it deletes only files the [req-lk-024](/apm/specs/openapm-v01/#req-lk-024) evidence proves unchanged, keeps and names edited ones, retires merge-hook state and drops every harness output record. (e) Personal output stays out of the lockfile and is written only to an untracked path excluded by a rule that is not itself version-controlled, else withheld with a diagnostic naming the path. (f) Nothing is natively activated at project scope; a plugin's content for a developer-selected harness is personal output under (e). (g) A user-scope `targets: []` is rejected before any write. Revised [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) (Section 8.5.3) in place: an empty `targets:` list is no longer rejected in a dependency package's declaration and adds no package-side restriction there, for a project that declares the empty list its term (a) is the set of harnesses the developer selects under clause (e), and for the legacy hook filename inference it counts as no explicit field; a null or empty-string `targets:` value and an empty singular `target:` stay rejected. In-place back-references in [req-lk-020](/apm/specs/openapm-v01/#req-lk-020), [req-lk-021](/apm/specs/openapm-v01/#req-lk-021), [req-na-002](/apm/specs/openapm-v01/#req-na-002) and [req-tg-011](/apm/specs/openapm-v01/#req-tg-011) point to clauses (c), (d) and (f), req-tg-011 retiring a prior team registration only under clause (d) or req-lk-024; the req-na-002 back-reference states that clause (f) forbids project-scope native activation and that a prior `native_plugin` record and the files it names stay project files, and req-na-002, req-na-003 and req-na-004 are otherwise unchanged. The Section 8.4 opening sentence names `targets:` and states that auto-detection selects no team target for a declared empty list (clause (a)), a harness detected in the developer's environment being personal output under clause (e). The Section 4.2 field table drops the non-empty constraint on `targets`, and Appendix A selects a distinct manifest resource, `manifest-v0.1.89.schema.json` (the 0.1.48 contract without `minItems` on the `targets` list), named in its validator paragraph and in E.5; the v0.1, 0.1.41 and 0.1.48 resources keep their IDs and bytes and still reject the empty list. This change is not in the Section 9.2 non-breaking list: it relaxes a fail-closed rejection and adds a consumer MUST; it is proposed within the v0.1 working draft before 1.0 under Section 9.3, and the version skew (consumers built to the earlier text, APM releases before the one that ships this amendment, refuse a project or dependency that declares the empty list, before any write) is named by the Section 4.2.1 compatibility note. Appendix C, Sections 4.9 and 11.3.2, the requirements manifest and conformance coverage are updated; the statement count rises to 154 (149 MUST, 5 SHOULD). `lockfile_version` is unchanged. |

### 0.1.90: a kept MCP entry's write hash stays as a pending removal

Scope record: https://github.com/microsoft/apm/issues/4864#issuecomment-7742754702.
Revises the informative MCP destination note in
[Section 4.2.1](/apm/specs/openapm-v01/#421-target) of OpenAPM v0.1. After
its sentence "A consumer that wrote entries to a retired destination is expected
to remove only the entries it can show it wrote, in the sense of req-mf-026, and
to report the rest.", add:

> When a consumer stops selecting a server for a target and keeps that target's
> entry because it differs from what the consumer wrote there, it is expected to
> keep the native write hash it recorded for that entry in the lockfile, outside
> the target's selections, as a pending removal: any later complete install, on
> any machine, may then remove the entry once it matches that hash again, and
> keeps and reports it until then. The pending removal is judged by that recorded
> hash only, never by a render of the current declaration. A consumer that does
> not recognise such a record leaves the entry unchanged.

The record reuses the existing per-entry ownership rows; no lockfile key or field
is added. Appendix C, schema bytes and `lockfile_version` are unchanged. No
requirement ID, keyword or statement count changes.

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
> When it does, an implementation whose newest known version of that
> schema's major orders before the named version (in major 0 by MAJOR.MINOR
> only; from major 1 by the schema identity order) MUST refuse to evaluate
> the policy and fail closed, naming the required schema and the upgrade,
> without any network request; and an
> implementation MUST fail closed on any unknown top-level or nested key of
> that policy, vendor-extension keys excepted.

Requirements-manifest note for req-pl-009, carried at the cut: an unknown
key nested inside a known policy block warns like an unknown top-level key
(vendor-extension keys silent); a policy MAY name its schema in `$schema` and
set `schema_required: true`, and then a reader whose newest known version of
that major orders before the named version (in major 0 by MAJOR.MINOR only;
from major 1 by the schema identity order) refuses the policy and fails closed offline, naming the required
schema and the upgrade, and any unknown top-level or nested key of that
policy fails closed. The statement count is unchanged. The APM CLI reports
req-pl-009 as partial until the cut (amendment ahead).

Published schema revision: [`schemas/policy-v0.1.92.schema.json`](/apm/specs/schemas/policy-v0.1.92.schema.json)
is the v0.1 policy schema with `$schema` and `schema_required` named and
described, and `schema_required` valid only with `$schema`. Its bytes are
final at this `$id` and pinned by sha256 in
`tests/spec_conformance/published_schema_digests.json`. If 0.1.92 is
adopted with different policy schema constraints, a new revision is
published and this `$id` is never reassigned. In a schema revision
identity such as `policy-v0.1.92` or `manifest-v0.1.48`, the third
component is an amendment serial, not a semver patch, and each reader
applies its own rule. The policy reader maps a policy identity to its
major and minor only, so APM reads `policy-v0.1.92` as policy 0.1 and
enforces a policy naming it exactly as the same file without `$schema`.
The manifest reader matches 0.x identities exactly, so the serial
decides support: `manifest-v0.1.48` loads and an unpublished
`manifest-v0.1.49` is refused. The `$schema` and `schema_required`
descriptions in `policy-v0.1.92` and `policy-1.0.0-rc.2` are identical, and
their 'older minor' wording is read under this prose, which is authoritative.

The schema identity grammar these readers share is normative in
[0.1.100](#01100-proposed-section-96-schema-identity).

The published policy resource of the 1.0.0-rc.2 release candidate is
described in [OpenAPM 1.0.0-rc.2 notes](#openapm-100-rc2-notes).

### 0.1.93 (proposed): req-mf-016 local-path trust model

Proposed amendment for accepted issue #2818 (scope record
https://github.com/microsoft/apm/issues/2818#issuecomment-7781376821).
Status: adopted for OpenAPM 1.0.0 final by maintainer decision of
2026-12-16. Review panels are not run before 1.0, so no Section 9.3
panel or public comment period was held for it. OpenAPM v0.1 keeps the
current req-mf-016 text; OpenAPM 1.0.0 final carries this amendment.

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
  from, never where it is written. Two local entries whose sources
  (the package directory, or the file itself for a single-file
  primitive) differ MUST NOT share a materialization destination. The
  consumer MUST refuse the install with a diagnostic naming both
  declared paths, unless an alias
  ([req-mf-025](/apm/specs/openapm-v01/#req-mf-025)) separates them.
- (h) **Lock and identity.** The identity of a local-path dependency is
  its anchored path, spelled from the real (fully resolved) paths of its
  source (the package directory, or the file itself for a single-file
  primitive) and of the consumer project root, relative to that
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
  personal output whose bytes match what the consumer recorded writing.
  This does not relax organization policy: a policy that governs files
  the lockfile does not record (for example an `unmanaged_files` deny)
  applies to a personal output the user has edited, and to one withheld
  under (a), as to any other such file, and MAY fail the install; the
  team output is never changed;
- (f) when a personal target is removed or its dependency uninstalled,
  delete only files whose bytes match what the consumer recorded writing,
  and keep and name edited ones, under the [req-lk-024](/apm/specs/openapm-v01/#req-lk-024)
  evidence; native activation for a personal target follows 0.1.89
  clause (f).

Through that cross-reference, adopting 0.1.94 forbids project-scope
native activation for the personal targets of any team, not only an
empty one (accepted by the #6608 scope owner, INT, 16 Dec), and the
[req-na-002](/apm/specs/openapm-v01/#req-na-002) back-reference of 0.1.89
adds "or a personal target under amendment 0.1.94". Under
[req-tg-008](/apm/specs/openapm-v01/#req-tg-008), term (a) also includes
the personal targets that 0.1.94 admits beside any team target set.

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

Final-cut fallback: if OpenAPM 1.0.0 is cut without 0.1.94, the
conformance statement carries for req-tg-001, in place of its
amendment-ahead note: "Beside a declared or inferred team target set in a
git working copy, APM deploys a personal target chosen by `--target`
naming a target outside the team set, a choice saved for the working copy
outside version control, the user's configured default, the session
marker of a harness installed in the user's home, a harness folder in the
user's home, or an untracked project folder; OpenAPM 1.0.0 req-tg-001
admits none of these as a selection signal (amendment 0.1.94, not adopted
in 1.0.0). APM records no personal output in the lockfile, writes it only
to paths that a rule which is not itself version-controlled excludes, and
still activates a team target only by its registered detection
predicate."

### 0.1.95 (proposed): user-scope operator-selected policy source

Extends proposed amendment 0.1.85 (#5547), which revised
[req-pl-001](/apm/specs/openapm-v01/#req-pl-001),
[req-pl-021](/apm/specs/openapm-v01/#req-pl-021) and
[req-pl-022](/apm/specs/openapm-v01/#req-pl-022) for an operator-selected
policy source on project operations. 0.1.95 revises req-pl-001 in place so
that an implementation MAY also offer an operator-selected policy source for
user-scope operations (an install, update or uninstall of the user-scope
manifest):

- For user-scope operations, an operator-selected user-scope source takes
  position (2) of the req-pl-001 order, after an explicit `--policy <ref>`,
  which still wins. While it applies, no discovery provider is invoked, no
  policy request is derived from a git remote, and the source is named as
  the active policy source.
- A project operator-selected source never applies to a user-scope
  operation, and a user-scope source never applies to a project operation.
- An install or update that also accepts an explicit policy source composes
  it on top of the user-scope source under
  [req-pl-022](/apm/specs/openapm-v01/#req-pl-022), as 0.1.85 states for
  project operations.
- It fails closed like 0.1.85's operator-selected source under
  [req-pl-021](/apm/specs/openapm-v01/#req-pl-021): a source that cannot be
  resolved, fetched or parsed, or that does not match the user-scope
  manifest's `policy.hash` pin, terminates the operation non-zero, naming
  the ref and the cause, with no fallback to discovery; a cache entry past
  its freshness window does not count as resolved for it.

> **Note (non-normative).** In the APM CLI the user-scope source is the
> `policy-source` key of `apm config`; the project source is
> `APM_POLICY_SOURCE`. A `-g` command run with only `APM_POLICY_SOURCE` set
> names the ignored variable once, as an informational line. With no
> user-scope source set, discovery proceeds as
> [req-pl-001](/apm/specs/openapm-v01/#req-pl-001) (3) states; the APM CLI's
> git-remote provider finds no project at user scope, so no policy applies.

Under Section 9.2 this relaxes a restriction by adding a MAY: a consumer
that offers no user-scope source conforms as before, and one that offers it
but falls back to discovery, or does not fail closed, does not. Version
skew: a consumer built to v0.1 ignores the key. req-pl-001 is revised in
place; no requirement ID, keyword or statement count changes. The APM CLI
reports req-pl-001 as partial until the cut (amendment ahead);
project-operation behavior under v0.1 is unchanged.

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

### 0.1.97: machine (admin) policy file

Add to Section 6.1, after the explicit-source requirements:

> A conforming **governance** implementation that supports a machine
> policy file MUST read it from one fixed, administrator-owned path per
> operating system and apply it to user-scope and project operations as
> the base of the policy chain: every other source composes on top of it
> under the tighten-only merge of [req-pl-006](/apm/specs/openapm-v01/#req-pl-006).
> It MUST refuse the file, and stop the operation, when the file is a
> link, is writable by a non-administrator, or cannot be read or parsed,
> and MUST open it without following links. The file is a local leaf:
> per [req-pl-004](/apm/specs/openapm-v01/#req-pl-004) its `extends:` MUST
> name only a local file, and any other reference MUST be rejected at
> parse time, before any fetch. When the file sets `required: true`, a
> policy that cannot be resolved MUST fail closed with one error naming
> the file, and every bypass of policy enforcement MUST be refused.

The file is optional: with no file at the path, behaviour is unchanged.
No existing requirement text, schema or conformance fixture changes.

### 0.1.98: the machine policy layer beneath every source; client roots in `unmanaged_files`

For issue #3703 slice 3 (scope record
https://github.com/microsoft/apm/issues/3703#issuecomment-7755772195).
It builds on 0.1.97 and reads with it.

Add to 0.1.97's statement:

> Every other policy source the operation resolves (the discovered
> organization policy, an explicitly selected source such as `--policy`,
> and a user-scope source) composes on top of the machine policy file in
> that order, under the tighten-only merge of
> [req-pl-006](/apm/specs/openapm-v01/#req-pl-006); no source MAY lower a
> rule the machine policy file sets. A source that cannot be loaded and
> does not block leaves the machine policy file's rules in force.

Add to Section 6.3.5, after the `directories` sentence:

> A target directory whose harness reads it from a client root that an
> environment variable configures outside the scope root (for example
> `CODEX_HOME`) is judged by its absolute path under that client root:
> an `unmanaged_files.directories` or `unmanaged_files.exclude` entry for
> it names the absolute path, and a lockfile entry claims it by the same
> absolute path. A path outside both the scope root and every configured
> client root remains refused.

Informative: `apm policy status` lists every composed layer (machine
policy file, user-scope source, project discovery or `--policy`) with
its source and whether it loaded. No requirement ID, keyword or
statement count changes; req-pl-015's completeness guarantees apply to
client-root paths unchanged.

### 0.1.99 (deprecation): singular `target:` is deprecated in 1.0.0 and removed no earlier than 2.0.0

For issue #6298 (scope record
https://github.com/microsoft/apm/issues/6298#issuecomment-7712989407).
OpenAPM v0.1 Section 4.2.1 deprecates the singular `target:` field in
favor of `targets:` (amendment 0.1.61). Its migration window under
Section 9.5 opened on 2026-11-19, and the text says that "no removal is
scheduled". This entry schedules the removal:

- `target:` is deprecated in OpenAPM 1.0.0: it stays deprecated in every
  1.0.0 release candidate and in 1.0.0 final, and a 1.0.0 reader keeps
  reading `target:` as Section 4.2.1 states. Release-candidate manifest
  resources published from rc.2 on admit `target:` and annotate it with
  the JSON Schema `deprecated: true` keyword; the published
  `manifest-1.0.0-rc.1.schema.json` keeps its bytes.
- `target:` is removed no earlier than OpenAPM 2.0.0: Section 9.1 keeps
  every 1.x minor strictly additive, and Section 9.2 lists removing a
  field as a breaking change. The removal also waits for the later of
  2027-02-17 (90 days after the Section 9.5 window opened on 2026-11-19)
  and 90 days after OpenAPM 1.0.0 is published. Under Section 9.5 the
  announcement goes in the revision history of the minor before the
  removing release, so OpenAPM 1.0.0's Appendix D carries it and each
  later 1.x minor keeps it, and at least 90 days must elapse between that
  announcement and the removal. The normative removal text lands as its
  own amendment in the removing release. That amendment states the rule as
  a consumer-class requirement; scopes rejection to manifests evaluated
  under that release's contract (root, packed and published manifests);
  states how a locked dependency manifest that still sets `target:` is
  handled (rejected with a diagnostic naming the dependency, its resolved
  revision and the `targets:` replacement, or read under the 1.0.0 rule)
  so that every consumer reaches the same resolved graph and lock state;
  never reads a set `target:` as no target restriction; and reconciles the
  [req-mf-006](/apm/specs/openapm-v01/#req-mf-006) unknown-key
  preservation.
- The removal is conditional on the reference implementation having
  emitted the deprecation warning in at least two shipped minor releases
  before the removing release, as the #6299 deprecation rule requires.
  Informative: the APM CLI already warns that `target:` "will be removed
  in v2.0.0 or later (not before 2027-02-17)".
- The legacy aliases in Section 4.2.1 are unchanged by this entry.

Class: deprecation notice (Section 9.5). No v0.1 byte, requirement ID,
keyword or statement count changes. OpenAPM 1.0.0 keeps the `target:`
clauses of [req-mf-005](/apm/specs/openapm-v01/#req-mf-005) and
[req-tg-008](/apm/specs/openapm-v01/#req-tg-008); the removal revises them
only in the removing release.

### 0.1.100 (proposed): Section 9.6 schema identity

For issues #6299 and #6626 (follow-ups F12 to F15 of the spec-guardian
panel on PR #6769). It makes the schema identity grammar normative for
every `$schema` reader. It restates the policy pin outcomes that
https://github.com/microsoft/apm/issues/6626#issuecomment-7762636920
(Amendment 2) and #6625 (manifest) already decide. Class: substantive
under Section 9.2. It adds two MUST statements and one SHOULD, so on its
own the statement count rises by 3, from 153 (148 MUST, 5 SHOULD) to 156
(150 MUST, 6 SHOULD). At the cut, req-sid-001 to req-sid-003 are added
to the Section 11 consumer and governance class lists, Appendix C, the
Section 1.3 count, the requirements manifest and Appendix D. No record
for #6299 or #6626 demands the Section 9.3 panel for it, so it is
adopted at the cut in the normal way.

Proposed new Section 9.6, after Section 9.5:

> **9.6 Schema identity.** A version-negotiated schema `$id` is
> `https://microsoft.github.io/apm/specs/schemas/<kind>-<version>.schema.json`,
> where `<kind>` is one of `manifest`, `lockfile`, `policy` or
> `requirements` and `<version>` is `[v]MAJOR.MINOR[.PATCH][-rc.N]`.
> MAJOR, MINOR and PATCH are each `0` or a decimal integer of at most 9
> digits with no leading zero; N is a decimal integer from 1 with at
> most 9 digits and no leading zero. Versions order by MAJOR, MINOR and
> PATCH compared as integers (a missing PATCH as 0); a release candidate
> orders before its release, and candidates order by N as an integer;
> the `v` prefix does not affect order. Exact-URL capability selectors,
> such as `manifest-source-replacements-v1` and
> `lockfile-source-replacements-v1`, are outside this grammar and are
> matched by exact URL
> ([req-rpl-001](/apm/specs/openapm-v01/#req-rpl-001)); no selector
> remainder (such as `source-replacements-v1`) matches `<version>`. The
> `<kind>` list is closed: a new kind is added only by amendment, and
> other schema resources, such as `audit-ci-output-v1`, are not
> version-negotiated. The published identities are those whose resources
> this specification publishes under `specs/schemas/`; the digest ledger
> `tests/spec_conformance/published_schema_digests.json` is the one list
> a reader is checked against.
>
> <a id="req-sid-001"></a>**[req-sid-001]** A conforming **consumer** or
> **governance** implementation that reads `$schema` MUST, wherever an
> outcome depends on whether a value is a published identity, decide it
> by exact ASCII string comparison with the published identities, with
> no URL normalization, and MUST refuse as an unsupported schema any
> other value outside this grammar (a longer numeric component included)
> or naming another `<kind>` than the one it reads, an exact-URL
> capability selector it supports excepted
> ([req-rpl-001](/apm/specs/openapm-v01/#req-rpl-001)); it MUST NOT fail
> on such a value in any other way. A `$schema` that the reader of that
> kind reads as absent is not a value under this statement: a manifest
> reader reads a null `$schema` as absent, and a policy reader refuses a
> null `$schema` as an unsupported schema.
>
> A version equivalence a reader states over in-grammar ids (policy
> major 0 reads any id at or below 0.1 as 0.1, published or not) is not
> URL normalization. An absent `$schema` is not a value under
> req-sid-001. Whether a manifest reader keeps reading a null `$schema`
> as absent is still open (round-1 follow-up F13). At major 0, a
> manifest reader matches a published id only exactly (manifest-v0.9 is
> refused), and a policy reader compares MAJOR.MINOR as stated above.
>
> <a id="req-sid-002"></a>**[req-sid-002]** From major 1, a published
> identity is `MAJOR.MINOR.PATCH[-rc.N]` with no `v` prefix. A
> conforming **consumer** or **governance** implementation MUST refuse
> as not published (a) a major-1 or later identity that has a `v` prefix
> or lacks PATCH, whatever its order, and (b) a major-1 or later
> identity in the published form that orders at or below the newest
> version it reads of that major but is not published. Refusing an
> identity of a major it does not read, as an unsupported major,
> satisfies this statement.
>
> A later identity of a known major in the published form is not refused
> by (b); its outcome is set by the reader of that kind (for policy,
> [req-pl-009](/apm/specs/openapm-v01/#req-pl-009) as revised by
> 0.1.92). That outcome is provisional: a later reader whose newest
> known version orders at or after it refuses it under (b) if it was
> never published.
>
> <a id="req-sid-003"></a>**[req-sid-003]** A conforming **consumer** or
> **governance** implementation SHOULD name, in a refusal under
> req-sid-001 or req-sid-002 other than one for a major it does not
> read, and in a notice for a later version of a major it reads, the
> full published `$id` of at least one identity of that kind it reads
> (of that major, when the value names a major it reads), so the remedy
> works without an upgrade. A refusal for a major it does not read
> SHOULD name an upgrade first, and if it also names a published
> identity, SHOULD say the pin is safe only if the document uses nothing
> beyond that version.

Policy pin outcomes, restated from record 7762636920 (Amendment 2) and
#6625; this entry adds no outcome. A policy `$schema` naming an unknown
major, a malformed identity, or (from major 1) an identity with a `v`
prefix or without PATCH, or one in the published form that is
unpublished and at or below the newest version the reader knows, is
refused. Policy major 0 compares MAJOR.MINOR only: any in-grammar id at
or below 0.1 reads as 0.1, published or not, and a 0.1.x revision such
as `policy-v0.1.92` gives no notice. A later version of a known major
(for major 1, only in the published form) with `schema_required: true`
is refused, and without it the policy loads under the reader's rules
plus forward compatibility, with one notice. The newest version the
reader knows (`1.0.0-rc.2` for policy major 1) is the newest known
version, not an upper bound. A release candidate carries no
compatibility guarantee, and this boundary does not fail open: unknown
keys warn once (req-pl-009) and fail closed under `schema_required`, so
a policy written for a later version cannot silently lose a rule under a
key this reader does not know. A key this reader knows whose meaning
changes in a later version is read under this reader's rules; set
`schema_required: true` to fail closed instead.

Conformance cells (amendment-ahead, promise markers only, no v0.1
requirement marker):

- req-sid-001:
  `tests/unit/models/test_openapm_schema_id.py::test_anything_else_is_not_a_manifest_id`
  (parser level: the selector is not a version id),
  `::test_an_overlong_numeric_component_is_not_an_id`,
  `tests/unit/policy/test_policy_schema_id_owner.py::test_an_id_outside_the_shared_grammar_refuses`,
  and `tests/spec_conformance/test_source_replacement_reqs.py::test_explicit_contract_binds_each_original_request_once`
  (reader level: a supported selector is accepted).
- req-sid-002:
  `tests/unit/policy/test_policy_schema_id_owner.py::test_a_major_1_id_outside_the_published_form_refuses_as_not_published`
  and `tests/spec_conformance/test_published_policy_schema.py::test_the_reader_knows_exactly_the_ledgered_major_1_policy_ids`.
- req-sid-003:
  `tests/unit/policy/test_policy_schema_id_owner.py::test_a_not_published_refusal_names_the_published_pins`, `::test_a_major_1_newer_notice_names_the_major_1_pin`,
  `::test_the_notice_pin_is_a_runnable_schema` and
  `::test_an_unknown_major_refusal_names_the_upgrade_before_any_pin`. The
  manifest reader's refusal already lists the contracts it reads,
  including the exact-URL capability selector
  `manifest-source-replacements-v1`
  ([req-rpl-001](/apm/specs/openapm-v01/#req-rpl-001)), which is not a
  version id. Its resource is published under `specs/schemas/`, and its
  requirement sits in the experimental appendix. Its unknown-major
  refusal names the upgrade first and says a listed contract is safe only
  if the manifest uses nothing beyond what that contract supports
  (`tests/unit/models/test_openapm_schema_id.py::test_an_unknown_major_manifest_refusal_cautions_before_its_contract_list`).
  One SHOULD gap is recorded here and closes before the 1.0.0-rc.2 cut:
  the manifest reader's newer-version notice
  (`announce_newer_manifest_contract`) names no published pin.

Deferred to the next policy resource (PR #6769 panel follow-up F15): the
next new policy schema resource (rc.3 or 1.0.0, never a published one)
tightens `$schema` to the policy identity pattern and drops the no-op
nested `x-` pattern properties, or states why they stay.

### 0.1.101 (proposed): req-rs-001 intersection pick (#6797)

Scope record:
https://github.com/microsoft/apm/issues/6797#issuecomment-7781387133.
Revises req-rs-001 (Section 7.2, consumer MUST) clauses 1 and 2 in place,
with consequential edits to req-rs-010, req-lk-009 and req-rs-004; clause
3 (nest mode) is unchanged. Class: substantive under Section 9.2, because
it restates which release is selected when ranges meet, which chain
`resolved_by` names, when a multi-chain row is replayed, and the
fail-closed diagnostic. The statement count is unchanged.

Status: adopted for OpenAPM 1.0.0 final by maintainer decision of
2026-12-16. Review panels are not run before 1.0, so no Section 9.3
panel or public comment period was held for it. Under Section 9.2 the
change is additive for installs that work today: they resolve the same
releases, commits and deployments, only installs that fail today may now
succeed, and a lockfile row may have its `resolved_by`, `constraint` or
`depth` repaired. It removes nothing and makes no succeeding install
fail, so the Section 9.5 migration window does not apply.

Revision after adoption (#6891, PR #6908): the **Cycles** rule moves from
the final pass's traversal to the final selection. A cycle reached only
through a losing duplicate's subtree, whose release is not selected, no
longer refuses; a cycle among the selected releases' edges still does.
This relaxes the MUST: an install that refused only on such a cycle may
now succeed, and no succeeding install fails, so it stays additive under
Section 9.2 and the Section 9.5 migration window does not apply. The
statement count is unchanged.

Determinism check, done by the editor in place of the panel: (a) for a
fresh resolution (no lockfile), or for identical lockfile state, and for
a given root manifest (with its declaration order), release manifests and
candidate tag lists, clause 1 fixes every pass, its excluding edge, each selection, the final pass's chain order and the attributable chain, so two conforming
implementations record identical selected releases and identical
`resolved_by` values; a different declaration order can select
differently through re-selection, and Replay keeps a locked release that
a fresh resolution might not select, both by design; (b) an OpenAPM
v0.1 `apm.lock.yaml` replays under `--frozen` with the same result,
because Replay forbids remote re-resolution and a frozen failure solely
on a `resolved_by`, `constraint` or `depth` that differs; (c) a deeper
bounding range that is not recorded cannot make a frozen replay differ:
replay rebuilds the considered constraints from the manifests of the
locked releases, which still declare that range, and the locked release
satisfies it because it was selected under it.

Clauses 1 and 2 of req-rs-001 to read:

> 1. **Intersection-pick (default).** The constraints considered for an
>    identity are the version ranges on every edge to it that the install
>    has seen in any pass, including an edge declared by a release later
>    re-selected away or by an identity outside the final resolution. A
>    range, once seen, stays considered for the rest of the install. For
>    an identity that at least one range edge reaches, a release is a
>    candidate tag (Section 7.3,
>    [req-rs-002](/apm/specs/openapm-v01/#req-rs-002)). An identity
>    reached only by literal requirements lists no candidate tags: it
>    resolves as a git literal does, to the commit its literals name (a
>    tag, including a non-semver tag, or a commit no tag names), and
>    literals that name one commit select that commit. The consumer MUST
>    list an identity's candidate tags at most once per install and MUST
>    use that one list for its first selection and for every re-selection.
>    A pre-release candidate satisfies a constraint only when that
>    constraint's own edge opts in under the Section 7.3.1 pre-release
>    rule; one edge's opt-in does not extend to another edge. When at
>    least one release satisfies every considered constraint, the consumer
>    MUST select the highest such release (Section 7.3.1 precedence, with
>    ties broken per [req-rs-014](/apm/specs/openapm-v01/#req-rs-014)).
>
>    **Traversal.** The install runs as one or more passes. Each pass is a
>    breadth-first traversal over one first-in, first-out queue of edges,
>    starting from the root manifest's edges, which are enqueued first in
>    declaration order. When a dequeued edge reaches an identity with no
>    selected release in the pass, the consumer MUST select that identity
>    at that point from the constraints considered so far, or, for an
>    identity re-selected in an earlier pass, MUST take its re-selected
>    release; it then enqueues the selected release's manifest edges, in
>    declaration order, at the tail of the queue. A pass ends when its
>    queue is empty. The queue order MUST NOT depend on fetch completion
>    order or concurrency. After a pass, the consumer checks the pass's
>    range and literal edges in queue order: the first edge whose range or
>    literal excludes its identity's selected release is the pass's
>    **excluding edge**. An edge is **seen** in a pass when its queue
>    position is at or before the pass's excluding edge, or, in a pass
>    with no excluding edge, when the pass dequeues it; an edge after the
>    excluding edge is not seen in that pass. Note (informative):
>    exclusions are checked after each pass, so an unavailable dependency
>    of a release that a later re-selection would drop fails the install
>    closed; checking exclusions as edges are dequeued is a possible
>    additive loosening after 1.0.
>
>    **Cycles.** Cycle detection applies to the final selection: when the
>    final pass's edges among the selected releases form a cycle, the
>    consumer MUST refuse the install with a diagnostic naming the cycle,
>    including when two root-declared identities each require the other.
>    A cycle that appears only in an earlier pass, or only in the subtree
>    of a node for an edge to an identity whose selection another edge's
>    node wins (a losing duplicate, whose release is not selected), does
>    not refuse.
>
>    **Literal requirements.** An edge that names a tag or a commit
>    instead of a range is a literal requirement on the identity; once
>    seen in any pass, it stays considered like a range. It admits only
>    the release that tag names, or the release whose commit it names
>    (compared by commit). Every selection and re-selection MUST honour
>    every literal requirement seen so far as well as every considered
>    range. When no candidate satisfies all of them, or the literals on an
>    identity reached only by literals name different commits, the install
>    MUST fail closed under clause 2, naming each range and literal with
>    its chain.
>
>    **Re-selection.** When a pass has an excluding edge, the consumer
>    MUST re-select that edge's identity alone: it selects the highest
>    release satisfying every considered constraint, that is, every range
>    and literal seen in this pass and in every earlier pass, and that
>    release is strictly lower than the previous selection. The consumer
>    then MUST start a new pass from the root manifest's edges, with every
>    identity re-selected so far held at its re-selected release. After a
>    pass with no excluding edge, the consumer MUST also check every
>    selection against every range considered from earlier passes, and a
>    selection such a range excludes is re-selected the same way. A
>    release selected under a literal requirement, and any release in a
>    frozen install, is never re-selected: an excluding edge for it fails
>    the install closed under clause 2. Because the candidate tag list is
>    fixed for the install, the considered constraints only grow and the
>    previous release is now excluded, each re-selection selects a
>    strictly lower release. A release replayed from the lockfile
>    ([req-lk-009](/apm/specs/openapm-v01/#req-lk-009)) is not selected
>    under this clause: when an excluding edge or a considered range
>    excludes it, its replay ends (see Replay), and a non-frozen install
>    then selects the identity under this clause, which can select a
>    higher release. That happens at most once per identity, and every
>    later re-selection is strictly lower, so the passes terminate and
>    never loop. Re-selection does not search another identity's releases;
>    another identity is re-selected only when, by this same rule, it is
>    the identity of a later pass's excluding edge. The install ends with
>    the first pass that has no excluding edge and in which every
>    selection satisfies every considered constraint, so every range and
>    literal edge of that **final pass** admits its identity's selected
>    release. Each selection and re-selection applies the Section 7.3.1
>    selection function to the constraints considered at that point. Under
>    this schedule, for a given root manifest, release manifests and
>    candidate tag lists, the selected releases, and whether the install
>    succeeds, MUST NOT depend on fetch order or on the spelling of
>    equivalent ranges; this covers selection under this clause, while
>    replay equality (below) compares ranges character by character, as
>    req-rs-004 does. Note (informative): restarting from the roots
>    differs from continuing one queue. With root ranges `>=1.0.0` on A
>    and then B, where A@2 requires A `<2.0.0`, A@1 requires B `<2.0.0`
>    and B@2 requires A `>=2.0.0`, the first pass re-selects A to A@1, the
>    second pass re-selects B to B@1 (its excluding edge, A@1's B
>    `<2.0.0`, comes before B@2's A `>=2.0.0`, which is not seen), and the
>    third pass ends the install with A@1 and B@1. Declaring B first
>    instead fails closed under clause 2: B@2's A `>=2.0.0` and A@2's A
>    `<2.0.0` leave no release of A that satisfies every range (`>=1.0.0`,
>    `>=2.0.0`, `<2.0.0`). Declaration order can change which edges are
>    seen, and so the outcome: with root ranges `>=1.0.0` on A and B,
>    where A@2 requires B `<2.0.0` and B@2 requires A `<2.0.0`, declaring
>    A first selects A@2 and B@1, and declaring B first selects A@1 and
>    B@2.
>
>    **Final resolution.** The **final resolution** is the set of
>    identities the final pass reaches, each at its selected release. A
>    chain is **live** when every edge on it is an edge of the final pass;
>    a range on an edge that is on no live chain is a **discarded range**.
>    An identity selected in an earlier pass but not reached by the final
>    pass MUST NOT be deployed, MUST NOT be recorded in the lockfile and
>    MUST NOT be named as any row's `resolved_by`. Every range seen,
>    including a discarded range and a range an excluded identity's
>    release declared, stays considered for selection. Note (informative):
>    a range seen only through such an identity can still fail the install
>    under clause (2).
>
>    **Forcing chain.** Chain order is the order in which the traversal
>    above dequeues each chain's final edge (for attribution, in the final
>    pass), over every chain whose final edge was seen, and "shallowest,
>    then first" names the earliest chain in that order. Only live chains
>    are attributed, and of those only the **attributable chains** of an
>    entry: the live chains whose final edge is declared by the selected
>    release of an identity whose `depth` is one less than the entry's
>    `depth`, so that following `resolved_by` from any entry reaches a
>    root-declared entry ([req-pl-018](/apm/specs/openapm-v01/#req-pl-018)
>    clause (g)), even in a cyclic graph. Let N be the lowest-precedence
>    release above the selected release that satisfies the final-edge
>    range of at least one attributable chain. The **forcing chain** is
>    the shallowest, then first, live chain whose final-edge range
>    excludes N, counting only attributable chains; when no such N exists,
>    or no attributable chain's final-edge range excludes it, it is the
>    shallowest, then first, attributable chain. A discarded range
>    constrains selection but MUST NOT be recorded as `constraint`, and
>    its chain MUST NOT be the forcing chain. Choosing the forcing chain
>    never changes the selected release: the forcing-chain rule decides
>    attribution only, and the selected release is deterministic given the
>    declaration order (see the note under Re-selection). For a transitive
>    entry the consumer MUST record the forcing chain's parent `repo_url`
>    as `resolved_by` (Section 5.2) and the forcing chain's final-edge
>    range, verbatim, as `constraint`, so that the two name the same
>    chain. A root-declared entry records no `resolved_by` and records as
>    `constraint` the range of its first root manifest edge in queue order
>    (its own declared range), even when a deeper range forces the
>    selected release. A row selected under a literal requirement keeps
>    the git-literal lock shape of Section 5.6 (its ref, with no
>    `constraint` and no `resolved_by`), whatever ranges also admit the
>    release; the recording rules above apply only to a range-selected
>    row. In both cases `depth` (Section 5.2) is the identity's shallowest
>    reach in the final resolution, not the forcing chain's depth. Note
>    (informative): a discarded range can hold a release below what the
>    attributable chains alone would select, and so can a range on a
>    deeper chain; the row then names an attributable chain that admits
>    the release.
>
>    **Replay** ([req-lk-009](/apm/specs/openapm-v01/#req-lk-009),
>    [req-rs-004](/apm/specs/openapm-v01/#req-rs-004)): on replay, the
>    considered constraints for an identity are rebuilt from the root
>    manifest and the manifests of the releases the install selects,
>    locked or newly selected; ranges discarded by the install that wrote
>    the lockfile are not reconstructed. For an identity reached by more
>    than one chain, the locked `constraint` equals the current constraint
>    when it is character-equal to the final-edge range of some live chain
>    and the locked `resolved_tag` satisfies every considered constraint.
>    A replayed row's locked `resolved_tag` is its identity's selected
>    release; when a range seen later in the same install excludes it, the
>    row is not replayed: a non-frozen install re-selects the identity
>    under this clause, and a frozen install
>    ([req-lk-006](/apm/specs/openapm-v01/#req-lk-006)) MUST fail closed.
>    A consumer MUST NOT re-resolve against the remote, and a frozen
>    install MUST NOT fail, solely because a locked row's `resolved_by`,
>    `constraint` or `depth` differs from what this clause records.
>    [req-rs-004](/apm/specs/openapm-v01/#req-rs-004) continues to govern
>    root manifest entries: a root-declared range that is not
>    character-equal to the locked constraint is drift and is re-resolved;
>    this clause's no-re-resolution rule applies to the constraint
>    recorded for an identity reached only transitively, or recorded from
>    a chain other than the first root edge. When such a row is replayed
>    (req-lk-009 otherwise holds for it), a non-frozen install that writes
>    the lockfile MUST keep its `resolved_tag`, `resolved_commit` and
>    `resolved_at` unchanged and MUST repair its other fields from the
>    lockfile and manifests alone, without the candidate tag list: a pair
>    that already names one attributable chain is kept, even if another
>    chain would also qualify as the forcing chain; any other transitive
>    pair, including one that names two different chains or one live chain
>    that is not attributable, takes `constraint` from the shallowest,
>    then first, live chain whose parent is the locked `resolved_by` and
>    that is attributable, or, when no attributable chain has that parent,
>    is rewritten to the shallowest, then first, attributable chain; a
>    root-declared row drops `resolved_by` and takes the range of its
>    first root manifest edge in queue order; `depth` becomes the
>    shallowest reach. These repair rules apply only to a range-selected
>    row; a literal-selected row keeps the git-literal lock shape of
>    Section 5.6. A frozen replay checks every considered range against
>    the locked release, a literal-selected row included, and a mismatch
>    fails closed under clause 2. N-based attribution applies when the
>    identity is resolved, not when it is replayed. A row that is not
>    replayed is resolved and recorded as this clause states.
>
>    Note (informative): the highest release the shallowest, then first,
>    chain admits on its own is the selected release whenever it satisfies
>    every considered constraint; that chain then excludes N, so it is
>    also the forcing chain. A diamond that this chain already satisfies
>    therefore resolves to the same release as breadth-first traversal
>    alone.
> 2. **Empty-intersection fail-closed.** If no release satisfies every
>    considered constraint, at the first selection or at a re-selection,
>    the install MUST fail with a diagnostic stating that no release
>    satisfies every range and naming every considered range with its
>    root-to-conflict chain, in chain order, and marking each discarded
>    range as discarded with the release that declared it, as
>    `<owner>/<repo>@<tag>`
>    ([req-rs-010](/apm/specs/openapm-v01/#req-rs-010)). Because the
>    diagnostic can be required before the traversal ends, "discarded" in
>    it means declared by a release that, at the point of failure, is no
>    longer the selected release of its identity; an identity still queued
>    and unselected declares no range. The quoted phrase fixes the
>    diagnostic's meaning, not its literal text. Silent first-wins
>    resolution MUST NOT be substituted.

At the cut, the Section 7.4 lockfile fragment and its lead-in are
replaced, because under clause 1 the current fragment (a root-declared
`acme/foo` recording `~1.7.0`, a chain string as `resolved_by`, and depth
3) does not conform. The lead-in reads: "Lockfile fragment for a
transitive two-chain case (per req-rs-001 clause (1), `resolved_by` and
`constraint` name the forcing chain):". The fragment reads:

```yaml
# Two chains reach acme/foo; the root does not declare it:
#   root -> acme/bar#^2.0.0 -> acme/foo#^1.5.0    (depth 2)
#   root -> acme/qux#^1.0.0 -> acme/foo#~1.7.0    (depth 2)
# Tags: v1.7.4, v1.8.0. The ^1.5.0 edge is dequeued first: acme/foo is
# first selected at v1.8.0, then the ~1.7.0 edge excludes it and it is
# re-selected. Intersection: [>=1.7.0, <1.8.0); select v1.7.4.
# A new pass starts from the roots with acme/foo held at v1.7.4, so
# acme/foo v1.8.0's own edges, if any, are not edges of the final pass.
# The next higher release, v1.8.0, satisfies ^1.5.0 but not ~1.7.0,
# so the forcing chain is the one through acme/qux (depth 1).
# depth is the shallowest reach (2).
dependencies:
  - repo_url: github.com/acme/foo
    resolved_tag: v1.7.4
    constraint: "~1.7.0"
    resolved_by: github.com/acme/qux
    depth: 2
```

In the narrative example above it, `[>=1.5.0, <2.0.0]` is corrected to
`[>=1.5.0, <2.0.0)`; its text is otherwise unchanged.

Compatibility note (informative), restated from the scope record: installs
that succeed today resolve the same releases, commits and deployments.
Their lockfiles are byte-identical, except that a row whose `resolved_by`
and `constraint` do not name one attributable chain, a root-declared row
that records a deeper range or a `resolved_by`, or a row whose `depth` is
not the identity's shallowest reach is repaired by the next non-frozen
install that writes the lockfile; a pair that already names one
attributable chain is kept. A replayed row and a freshly resolved row for
the same release can name different qualifying live chains in
`resolved_by` and `constraint`; `resolved_tag`, `resolved_commit` and
deployments are the same. An identity that a re-selection leaves
outside the final resolution is no longer deployed or locked. Clause 1
fixes replay, repair and frozen behavior for such a row normatively.
Installs that fail today may now succeed when a release satisfies every
range seen in the install, including after a re-selection. Out of scope:
re-picking releases for diamonds that resolve today, a general constraint
solver or backtracking across packages,
level-complete (all-edges-first) selection, and ranges for dependencies
without version tags.

Requirements-manifest note for req-rs-001, carried at the cut. Clause 1: each pass is a breadth-first traversal from the roots that sees edges in queue order, never in fetch order.
An identity is selected when its first edge is dequeued. Every range seen
stays considered. The selected release is the highest satisfying every
considered range (per-edge pre-release opt-in; req-rs-014 ties). A later range that excludes it re-selects that identity alone, to a strictly lower release, and a new pass starts from the roots with it held there. Candidate tags are listed once per install, so the install
terminates. Only the final resolution, the identities the final pass reaches, is deployed and locked. A transitive
entry records the forcing chain, an attributable live chain whose parent
is one level shallower, as `resolved_by` and `constraint`. A root-declared
entry records its own range and no `resolved_by`. `depth` is the
shallowest reach. A replayed row keeps its release and is repaired from
local data; a frozen install fails closed when a later range excludes it.
Fresh selections do not depend on fetch order or range spelling (replay
equality stays character-based); declaration order can change them,
through re-selection. Clause 2 fails closed when no release satisfies
every range, naming every range and its chain, discarded ranges marked.
Requirements-manifest note for req-rs-010: every range clause 2 names is
listed, in chain order, discarded ranges marked with the declaring
release. Requirements-manifest note for req-lk-009 and req-rs-004:
multi-chain replay equality is as req-rs-001 clause 1 defines. The
statement count is unchanged.

req-rs-010 to read, at the cut, with its sentence "Both chains MUST be
named;" replaced by: "Every range that req-rs-001 clause (2) names MUST be
listed with its chain, in the chain order req-rs-001 clause (1) defines,
and a discarded range MUST be marked as discarded with the
`<owner>/<repo>@<tag>` of the release that declared it;". The rest of
req-rs-010 is unchanged.

req-lk-009 to read, at the cut, with this sentence appended: "For an
identity reached by more than one chain, the current constraint, its
equality with the locked `constraint`, and the frozen-install outcome are
as [req-rs-001](/apm/specs/openapm-v01/#req-rs-001)
clause (1) Replay defines." req-rs-004 to read, at the cut, with this
sentence appended: "For an identity reached by more than one chain, the
manifest's current range is as
[req-rs-001](/apm/specs/openapm-v01/#req-rs-001)
clause (1) Replay defines, and a difference that clause permits in
`resolved_by`, `constraint` or `depth` MUST NOT trigger re-resolution."
The rest of each requirement is unchanged.

### 0.1.103: req-tg-001 team target set inferred from git (#6616)

For pull request #6616 (issue #5955, maintainer decision D2). It revises
[req-tg-001](/apm/specs/openapm-v01/#req-tg-001) (Section 8.4, consumer,
MUST) in place for a project that declares neither `targets:` nor
`target:`. Class: substantive under Section 9.2: such a project's team
target set no longer comes from the registered detection predicates alone.
The statement count is unchanged.

Status: adopted for OpenAPM 1.0.0 final by maintainer decision of
2026-12-17 (D2). Review panels are not run before 1.0, so no Section 9.3
panel or public comment period was held for it. If #6616 does not land,
this amendment is withdrawn and its number is never reused.

Add to req-tg-001:

> When a project manifest declares neither `targets:` nor `target:`, the
> project is a git working copy and the install is at project scope, the
> consumer MUST derive the team target set from what the project already
> shares through git, instead of from auto-detection: every target the
> project-scope deployment records of the committed lockfile name (the
> lockfile at `HEAD`; the working-tree lockfile only while `HEAD` holds
> none), plus every target whose registered detection predicate fires on
> a root marker that git tracks. A marker git does not track never adds a
> team target, and a target a committed lockfile records is never dropped.
> An empty derived set is authoritative: no team target is selected from
> auto-detection or a configured default. When these inputs exist but
> cannot be read (git cannot run or report what it tracks, or the
> committed lockfile cannot be parsed), the consumer MUST NOT guess a
> team set: it selects as if this paragraph did not apply, deploys no
> personal target, and says so. While no lockfile exists in the working
> copy or at `HEAD`, targets the user names explicitly for the install
> are the team set. Outside a git working copy, and whenever `targets:`
> or `target:` is declared (`targets: []` included), selection is
> unchanged.

**Requirement-level revision history.** req-tg-001 (Section 8.4,
consumer, MUST): for a project without `targets:` or `target:` in a git
working copy, the team target set is derived from the committed
lockfile's records and git-tracked root markers, not from auto-detection.
Keyword, section and conformance class are unchanged; no normative
statement is added (the count stays as in OpenAPM v0.1). Recorded in
Appendix D at the cut.

Version skew: a consumer built to v0.1 auto-detects from the registered
predicates; for a project whose committed lockfile and tracked markers
name the same harnesses that detection finds, both select the same team.

### 0.1.104: archive links within the archive are materialized as copies (#3110)

Amendment for issue #3110 (scope record
https://github.com/microsoft/apm/issues/3110#issuecomment-7805992056), by
editor decision on the CEO ruling of 2026-12-17 that #3110 parity is in 1.0,
relayed by the Regent. Status: adopted for OpenAPM 1.0.0 final. Review panels
are not run before 1.0, so no Section 9.3 panel or public comment period was
held for it. OpenAPM v0.1 keeps its bytes; the OpenAPM 1.0.0 cut carries this
text. Under Section 9.2 it changes evaluations defined by normative
statements, so it is an amendment, not errata: an archive refused only for
in-tree links is now extracted with copies, and escaping, absolute, dangling
and cyclic links still fail closed. No requirement ID, keyword or statement
count changes.

**Section 10.5, [req-sc-004](/apm/specs/openapm-v01/#req-sc-004)**, clause (d) reads, at the cut:

(d) extraction MUST refuse any entry whose path would traverse
outside the destination, any absolute path and any duplicate entry
path (see also [req-sc-002](/apm/specs/openapm-v01/#req-sc-002)), and MUST NOT create a
symbolic or hard link: a link entry whose target resolves, within
the archive's root, to a regular file or directory entry of the same
archive (a directory implied by another entry's path, as in a `zip`
without directory entries, counts as an entry) is materialized as a
copy of that content at the link's path (a directory link expanded
recursively), and a link whose target is absolute (it starts with
`/`, or has a drive or UNC prefix such as `C:` or `\\server\share`),
resolves outside the archive's root, names no entry of the archive,
or forms a cycle MUST be refused. A consumer MAY also refuse, as
unresolvable, a link chain longer than 40 hops, a link whose
materialization would write more than 100,000 entries, link text
longer than 4,096 bytes, or a target containing `:` or `\`, which
is not portable to every host. When only a subdirectory of the archive is
extracted, a link entry outside that subdirectory is not extracted
and creates nothing, while its path is still checked as above. The
caps in (b) and (c) count materialized content: each copy adds its
bytes to the uncompressed size and its entries to the entry count.
Materialized copies are regular files of the package tree, for
its `content_hash` ([req-lk-016](/apm/specs/openapm-v01/#req-lk-016)) and for
[req-sc-015](/apm/specs/openapm-v01/#req-sc-015), as on the git route. The same limit set, (b) through (d), applies identically to
`tar.gz` and `zip`. Violations MUST fail
closed, and no entry of a violating archive may remain extracted.

**Section 10.9, [req-sc-002](/apm/specs/openapm-v01/#req-sc-002)** reads, at the cut:

**[req-sc-002]** A conforming **consumer** implementation MUST
reject any archive entry whose extracted path would contain `..`
segments or would be absolute, and any symbolic or hard link entry
that [req-sc-004](/apm/specs/openapm-v01/#req-sc-004) clause (d) does not materialize as a
copy. Extraction MUST fail closed on such an entry before writing
it; link entries are resolved together, so the diagnostic names the
first failing link in path order rather than archive order. Partial
extractions MUST be cleaned up. The archive container, size, and
entry-count limits of [req-sc-004](/apm/specs/openapm-v01/#req-sc-004) MUST be enforced
in addition.

**Appendix D** gains this row:

| Version | Date | Change |
|---------|------|--------|
| 0.1.104 | 2026-12-17 | Amendment for issue #3110 (registry archive links), by editor decision on the CEO ruling of 2026-12-17 that #3110 parity is in 1.0 ("a spec change before we tag 1.0 is ok ... as long as symlinks are contained within the archive, same as when we are not in a proxy"), relayed by the Regent (scope record https://github.com/microsoft/apm/issues/3110#issuecomment-7805992056). Revised [req-sc-004](/apm/specs/openapm-v01/#req-sc-004) (Section 10.5, consumer MUST) clause (d) in place: extraction never creates a symbolic or hard link; a link entry whose target resolves, within the archive's root, to a regular file or directory entry of the same archive is materialized as a copy of that content at the link's path, a directory link expanded recursively (links contained within the archive, as on the non-proxy route, whose copies are regular files of the package tree for its `content_hash` ([req-lk-016](/apm/specs/openapm-v01/#req-lk-016)) and for [req-sc-015](/apm/specs/openapm-v01/#req-sc-015)), for both `tar.gz` and `zip`, and a link whose target is absolute, resolves outside the archive's root, names no entry of the archive, or forms a cycle is refused and fails closed with nothing extracted (absolute includes drive and UNC prefixes; an implied parent directory counts as an entry; a consumer MAY refuse beyond 40 hops, 100,000 materialized entries, 4,096 bytes of link text, or a target containing `:` or `\`). When only a subdirectory of the archive is extracted, a link entry outside it is not extracted and creates nothing, its path still checked. The (b) size and (c) entry caps count materialized content. Revised [req-sc-002](/apm/specs/openapm-v01/#req-sc-002) (Section 10.9, consumer MUST) in place to match: it refuses a link entry only when req-sc-004 clause (d) does not materialize it. Under Section 9.2 this changes evaluations defined by normative statements, so it is an amendment, not errata: an archive refused only for in-tree links is now extracted with copies, and a consumer that still refuses it no longer conforms; escaping, absolute, dangling and cyclic links still fail closed. Adopted into 1.0.0 on 2026-12-17 by editor decision, without the Section 9.3 reviewer-panel approval and public comment period (precedents 0.1.70 and 0.1.86). No statement added; the count remains 153 (148 MUST, 5 SHOULD). |

### 0.1.105: `AGENTS.md` content stays team content under an empty `targets:` list

Amendment for issue #6981 (scope record
https://github.com/microsoft/apm/issues/6981#issuecomment-7831882433; part of
epic #6609). Status: adopted for OpenAPM 1.0.0 final by maintainer decision
of 2026-12-17, together with 0.1.89. Review panels are not run before 1.0,
so no Section 9.3 panel or public comment period was held for it. It
appends one sentence to [req-mf-030](#req-mf-030) as 0.1.89 proposes it, in this
draft only: OpenAPM v0.1 keeps its bytes, and the cut that adopts 0.1.89 carries
this sentence with it. No requirement ID, keyword or statement count changes.

**Section 4.2.1, [req-mf-030](#req-mf-030)**, gains this sentence after clause (g):

The consumer-owned content of the project-root `AGENTS.md` (the whole file
when the consumer generated it, otherwise the section between its start and
end markers) is harness-neutral team content, not deployed harness output:
under the empty list, a compile the developer does not restrict to a harness
(no `--target`) MUST write it to the project root as team content, and
clauses (b) and (e) do not apply to it, while every harness-native file stays
personal output under clause (e).

> **Rationale (non-normative).** The consumer-owned `AGENTS.md` content is
> derived only from the project's instruction sources (its own and its declared
> dependencies'), is the same for every developer and is read by more than one
> harness, so it is shared project content like `apm.yml`. Harness-native files
> are the output of a harness the developer selects, so under the empty list
> install and frozen install still deploy none as team output (clauses (b) and
> (e)).

> **Note (non-normative).** A hand-written `AGENTS.md` without markers holds
> no consumer-owned content, so this sentence never lets a consumer overwrite
> it. The content does not depend on `--target` or on the developer's local
> harness folders, so two teammates compiling from the same sources produce
> the same bytes.

**Appendix D** gains this row:

| Version | Date | Change |
|---------|------|--------|
| 0.1.105 | 2026-12-17 | Amendment for accepted issue #6981 (part of epic #6609). Adopted for OpenAPM 1.0.0 final by maintainer decision, together with 0.1.89; no Section 9.3 panel (review panels are not run before 1.0). Appended one sentence to [req-mf-030](#req-mf-030): under `targets: []`, the consumer-owned content of the project-root `AGENTS.md` is harness-neutral team content that a compile without `--target` MUST write; harness-native files stay personal output under clause (e). No requirement ID, keyword or statement count changes. |

### 0.1.107: a policy `deny` also matches the repository coordinate of a virtual-path package

Amendment from PR #7005. Status: adopted for OpenAPM 1.0.0 final by editor
decision of 2026-12-18. Review panels are not run before 1.0, so no Section
9.3 panel or public comment period was held for it. OpenAPM v0.1 keeps its
bytes; the OpenAPM 1.0.0 cut carries this text. No requirement ID, keyword or
statement count changes.

**Section 6.3.1, [req-pl-018](/apm/specs/openapm-v01/#req-pl-018)**, clause (a) reads, at the cut:

(a) The match subject is the canonical dependency package path, which
omits the host: its repository coordinate plus any virtual
in-repository path, with any `#` reference suffix excluded. For a
`dependencies.deny` pattern, a package at a virtual in-repository path
has a second match subject, its repository coordinate alone, and the
pattern matches when it matches either subject, so a deny naming a
repository denies every package in it. A `dependencies.allow` pattern
has the full package path as its only match subject. A
host-qualified pattern additionally constrains the host under clause
(g); a hostless `allow` or `deny` pattern matches the path on every
host, and a `require` entry is host-bound under clause (g). A registry
name is never part of this match subject and is compared literally
wherever it appears in policy operands. This
statement governs glob matching for `dependencies.allow` and
`dependencies.deny`, plus exact identity matching for
`dependencies.require`. A `require` entry is exact: `*` characters
are literal, and its package portion is the text before the first
`#`. Apart from the second `deny` match subject above, this statement
changes case treatment only; it does not change which subject string
is matched. Normalization under this statement
applies at match time only. Policy-chain intersection, union, and
deduplication under [Section 6.4](/apm/specs/openapm-v01/#64-inheritance-and-merge-rules)
compare authored entries byte-exactly.

**Section 6.3.1**, the `dependencies` field table's `deny` row reads, at the cut:

| Field                  | Semantic |
|------------------------|----------|
| `deny`                 | Always wins over `allow`; a package at a virtual path is also matched by its repository coordinate per [req-pl-018](/apm/specs/openapm-v01/#req-pl-018) clause (a); host-qualified pattern matching per [req-pl-018](/apm/specs/openapm-v01/#req-pl-018) clause (g); case treatment per [req-pl-018](/apm/specs/openapm-v01/#req-pl-018). |

**Appendix D** gains this row:

| Version | Date | Change |
|---------|------|--------|
| 0.1.107 | 2026-12-18 | Policy `deny` also matches the repository coordinate of a virtual-path package. Revised [req-pl-018](/apm/specs/openapm-v01/#req-pl-018) (Section 6.3.1, governance MUST) clause (a) in place: a `dependencies.deny` pattern also matches a package at a virtual in-repository path by its repository coordinate alone, so a deny naming a repository denies every package in it; a `dependencies.allow` pattern still matches the full package path only. The Section 6.3.1 `deny` row cites the new subject. Adopted into OpenAPM 1.0.0 on 2026-12-18 by editor decision (no Section 9.3 panel before 1.0). No statement is added; the count is unchanged. |

## OpenAPM 1.0.0-rc.2 cut: migration ledger (seed)

The #6299 decision
(https://github.com/microsoft/apm/issues/6299#issuecomment-7762143608)
requires each release cut to carry a migration ledger covering every
requirement ID. The first 1.0.0 release candidate is **rc.2**. It is
planned to adopt 0.1.89 (`targets: []`), which the published
`manifest-1.0.0-rc.1.schema.json` rejects. Under the [rc.1 note below](#openapm-100-rc1-notes), that
resource stays published but is not listed in the cut, its `$id` is never
reassigned, and rc.2 publishes `manifest-1.0.0-rc.2.schema.json` instead.
This seed lists all 153 OpenAPM v0.1 requirements, req-mf-030 (the new
requirement that proposed amendment 0.1.89 adds) and req-sid-001 to
req-sid-003 (proposed amendment 0.1.100). The IDs are provisional; if an
amendment is withdrawn, its IDs are retired and never reassigned. The
editor completes the ledger before the cut.

The table below is the canonical form of this ledger. Its Disposition
values are the closed vocabulary defined in the legend. Rows follow
requirements-manifest order, with new IDs last. The rows are a
projection of the OpenAPM v0.1 requirements manifest plus the new IDs
the planned amendments add, and the editor regenerates them at the cut.
Amendments after the freeze that name no requirement ID and so have no
ledger row: [0.1.88](#0188-mcprequire_pinned_version-5542) and
[0.1.91](#0191-errata-section-83-shared-skill-note). The editor decides
them at the cut. 0.1.96 leaves the text of req-rs-007 unchanged and is
recorded on that row.

- **Carried unchanged:** no amendment after the freeze touches it, and no
  v0.1 PROPOSED row names it.
- **Carried; verdict note:** its text is unchanged, but an amendment
  planned for the cut changes or clarifies what conforms.
- **Revised** or **new:** an amendment changes or adds its text.
- **Revised; to settle:** an amendment changes its text, and an older
  v0.1 PROPOSED row also names it; the open amendment does not settle
  that row.
- **To settle:** a v0.1 Appendix D row still marked (proposed) names it,
  and the editor has not yet ruled on that row. In the PROPOSED column a
  ruled row carries its ruling: (adopted), (experimental appendix) or
  (held for panel, until the 2026-12-16 decision below); rulings are
  recorded on issue #6299. Every v0.1
  PROPOSED row is now ruled (ruling sheets
  https://github.com/microsoft/apm/issues/6299#issuecomment-7764437687 and
  https://github.com/microsoft/apm/issues/6299#issuecomment-7764976008), so
  no row is to settle. Where several adopted rows revise one requirement,
  they apply in amendment-number order.
  The editor adopts or withdraws each such row before the cut. Each such
  row resolves at the cut to exactly one of carried unchanged, carried;
  verdict note, revised, held for its Section 9.3 panel, experimental
  appendix or withdrawn.
- **Withdrawn:** the requirement is retired at the cut; its ID is never
  reassigned.
- **Held for its Section 9.3 panel:** a row whose scope record demanded
  the Section 9.3 panel and public comment. The rc.2 cut carried 0.1.48,
  0.1.93 and 0.1.101 marked "pending Section 9.3 panel; not adopted". By
  maintainer decision of 2026-12-16, review panels are not run before
  1.0, so all three are adopted for OpenAPM 1.0.0 final without a Section
  9.3 panel or comment period, and no row is held at the final cut.
- **Experimental appendix:** adopted into the appendix outside the
  compatibility guarantee (0.1.54, source replacements); readers keep
  their current behavior.

A ruling may carry a qualifier: 0.1.68's bare-hex tolerance is adopted as
a deprecation, removable at 2.0. 0.1.79 is adopted with its PARTIAL
conformance note for rc.2 (a release candidate carries no guarantee).
OpenAPM 1.0.0 final carries no unexplained PARTIAL on a MUST, so before the
final cut the text of req-rs-015 states the proxy-route exemption decided on
#5021: commit-reachability verification applies to Git-origin dependencies,
and an explicit or transparent proxy route trusts the proxy's upstream
configuration. #6057 documents that behaviour in the reference pages but
changes no spec text and no code, so it does not discharge the PARTIAL.
The remaining deviation is that v0.1 exempts only a route the consumer's
own proxy configuration selects, while APM also exempts a dependency
reference that itself names a proxy route; the cells
`tests/unit/deps/test_github_downloader_single_file_sha.py::TestProxyRouteResidual`
pin it.

**Final-cut deviation texts.** Four MUST rows are partial in the APM
conformance statement because APM ships an amendment before its adoption
(ruling R-AHEAD). Each partial ends at the cut that adopts its amendment,
provided APM then meets the adopted text. If OpenAPM 1.0.0 final is cut
without that amendment, or APM still falls short of it, the conformance
statement carries the deviation text below in place of its amendment-ahead
note. A partial is explained when the conformance statement carries, in
place of its note, a deviation text stated here or a revision of the
requirement's own text, as for req-rs-015 above. No amendment-ahead
partial on a MUST then stays unexplained. Other partial MUST rows, such as
req-rs-001, are outside this paragraph and need their own text before the
cut. If a withdrawn amendment turns a passing MUST row partial, as
withdrawing 0.1.87 would for req-tg-001, that row takes a deviation text
under the same rule. A deviation text describes what APM does; it does not
permit any implementation to deviate. This paragraph is the canonical copy
of each text, and the conformance generator copies it verbatim at the cut.
A text names an amendment the cut did not adopt as "amendment 0.1.NN, not
adopted in 1.0.0".

- [req-mf-005](/apm/specs/openapm-v01/#req-mf-005) (0.1.87). The partial
  ends when 0.1.87 adds `kiro`, `grok-build` and `pi` to the Section 4.2.1
  canonical set. Deviation: "APM does not reject `kiro`, `grok-build` and
  `pi` under `target:`, which OpenAPM 1.0.0 does not register (amendment
  0.1.87, not adopted in 1.0.0); it rejects every other value outside the
  canonical set, its recognised aliases and the `x-<vendor>-<name>` form,
  except an experimental target, which it accepts only while that target's
  experimental feature flag is enabled."
- [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) (0.1.87, and 0.1.89
  (pending registry entry, PR #6613)). The partial ends when both are
  adopted. The deviation is the clause for each amendment not adopted, in
  amendment order, followed by the closing sentence:
  - 0.1.87: "APM accepts `kiro`, `grok-build` and `pi` as canonical
    `targets:` tokens, which OpenAPM 1.0.0 does not register (amendment
    0.1.87, not adopted in 1.0.0)."
  - 0.1.89: "APM accepts an empty `targets:` list in a project manifest,
    as a declared empty team, and in a dependency package's manifest, as
    no package-side restriction, which OpenAPM 1.0.0 rejects (amendment
    0.1.89, not adopted in 1.0.0)."
  - Closing sentence: "APM rejects every other token outside the canonical
    set, its recognised aliases and the `x-<vendor>-<name>` form, except
    an experimental target, which it accepts only while that target's
    experimental feature flag is enabled; it also rejects a null or
    empty-string `targets:`, an empty singular `target:` and an empty
    `targets:` list in a user-scope manifest."

  The 0.1.89 clause lands with PR #6613; until then the conformance
  statement note covers 0.1.87 only.
- [req-pl-009](/apm/specs/openapm-v01/#req-pl-009) (0.1.92 and 0.1.100).
  The partial ends when 0.1.92 replaces the req-pl-009 text and 0.1.100
  adds req-sid-001 to req-sid-003. The deviation is the clause for each
  amendment not adopted, in amendment order, followed by the closing
  sentence:
  - 0.1.92: "In a policy that sets `schema_required: true` with an
    accepted `$schema` pin, APM fails closed on any unknown top-level key,
    where OpenAPM 1.0.0 requires a warning, and on any unknown nested key;
    vendor-extension keys are excepted from both. It also refuses that
    policy when `$schema` names a newer policy schema version than APM
    reads, and fails closed on `schema_required` set without `$schema`
    (amendment 0.1.92, not adopted in 1.0.0)."
  - 0.1.100: "APM fails closed on a malformed, foreign-kind, unknown-major
    or null `$schema`; on a major-1 identity with a `v` prefix or without
    PATCH, whatever its order (req-sid-002 (a)); and on a major-1 identity
    in the published form that is not published and orders at or below the
    newest version APM reads (req-sid-002 (b)); in each case whether or
    not the policy sets `schema_required`. It accepts any other
    well-formed pin, including a major-0 identity and a later major-1
    identity in the published form, except that under `schema_required` it
    refuses a pin newer than it reads, as the 0.1.92 clause states
    (amendment 0.1.100, not adopted in 1.0.0)."
  - Closing sentence: "Otherwise, unknown keys warn and never fail
    parsing."
- [req-mf-016](/apm/specs/openapm-v01/#req-mf-016) (0.1.93, adopted for
  OpenAPM 1.0.0 final by maintainer decision of 2026-12-16, without a
  Section 9.3 panel). The partial ends only when APM meets every clause
  (a) to (h) and a passing cell evidences each one. PR #6781 (landed)
  closed clause (e)(4) (a declarer whose Section 7.1 kind is unknown fails
  closed), the clause (e) diagnostic and its non-zero exit on a refused
  local path, the clause (e)(2) symbolic-ref fallback and the clause (h)
  disclosure, and PR #6818 (landed) made a frozen install compare a
  parent-pinned same-repository child's locked commit with its parent's
  (clause (e)(2)), so they carry no deviation text. Each conformance gap
  still open at the cut is listed as: "APM does not yet meet req-mf-016 as
  amended by 0.1.93:" followed by the open items among these:
  - a frozen install does not recompute a local entry's anchor from its
    `local_path` and the source directory of its `declaring_parent` (or the
    root manifest directory when that field is absent), or fail closed,
    naming the entry, when the anchor cannot be recomputed or differs from
    the recorded `anchored_local_path` (clause (h)); tracked for 1.0.1 in
    #7048.

  Each evidence gap still open at the cut is listed as:
  "No passing cell yet evidences req-mf-016 as amended by 0.1.93 for:"
  followed by the open items among these:
  - marketplace classification through marketplace resolution (clause
    (e)(3)).

OpenAPM 1.0.0 keeps singular `target:` deprecated (0.1.99 removes it no earlier than OpenAPM 2.0.0, and not before the later of 2027-02-17 and 90 days after 1.0.0 is published), so the req-mf-005 and
req-tg-008 texts keep their clauses about singular `target:` at the 1.0.0
cut. At the release that removes it, the editor recomputes both texts
against the revised rows and drops every clause about singular `target:`;
a req-mf-005 text that then states nothing APM does differently is
dropped, and the row carries no deviation.

Dispositions assume every amendment listed in a row is adopted at the
cut. If one is withdrawn, the editor recomputes that row as if the
amendment did not exist. In the "Amendments after the freeze" column,
"pending registry entry (PR #N)" means the amendment's row and text land
with that PR, which flips the cell to the plain number. It is a
qualifier, not a disposition.

Seed totals:

| Disposition | Rows |
|---|---:|
| carried unchanged | 131 |
| to settle | 0 |
| revised | 13 |
| revised; to settle | 0 |
| carried; verdict note | 5 |
| held for its Section 9.3 panel | 0 |
| experimental appendix | 4 |
| new | 4 |
| Total | 157 |

| Requirement | Keyword | Section | Class | Amendments after the freeze | v0.1 PROPOSED rows naming it | Disposition in the cut |
|---|---|---|---|---|---|---|
| [req-mf-001](/apm/specs/openapm-v01/#req-mf-001) | MUST | 4.1 | producer | - | - | carried unchanged |
| [req-mf-002](/apm/specs/openapm-v01/#req-mf-002) | MUST | 4.1 | producer | - | - | carried unchanged |
| [req-mf-003](/apm/specs/openapm-v01/#req-mf-003) | MUST | 4.1 | producer | - | - | carried unchanged |
| [req-mf-004](/apm/specs/openapm-v01/#req-mf-004) | SHOULD | 4.1 | producer | - | - | carried unchanged |
| [req-mf-005](/apm/specs/openapm-v01/#req-mf-005) | MUST | 4.2.1 | producer | 0.1.87 (verdict only); 0.1.99 (deprecation; text change no earlier than 2.0.0 and not before the later of 2027-02-17 and 90 days after 1.0.0, none in 1.0.0) | - | carried; verdict note |
| [req-mf-006](/apm/specs/openapm-v01/#req-mf-006) | MUST | 4.1 | consumer | 0.1.99 (deprecation; reconciled in the removing release, no text change in 1.0.0) | 0.1.46 (adopted) | carried unchanged |
| [req-mf-007](/apm/specs/openapm-v01/#req-mf-007) | MUST | 4.3.1 | consumer | - | - | carried unchanged |
| [req-mf-008](/apm/specs/openapm-v01/#req-mf-008) | MUST | 4.3.3 | consumer | - | - | carried unchanged |
| [req-mf-009](/apm/specs/openapm-v01/#req-mf-009) | MUST | 4.3.4 | consumer | - | - | carried unchanged |
| [req-mf-010](/apm/specs/openapm-v01/#req-mf-010) | MUST | 4.3.2 | consumer | - | - | carried unchanged |
| [req-mf-011](/apm/specs/openapm-v01/#req-mf-011) | MUST | 4.3.2 | consumer | - | 0.1.48 (adopted without a panel, 2026-12-16; validator outcomes only) | carried; verdict note |
| [req-mf-012](/apm/specs/openapm-v01/#req-mf-012) | MUST | 4.3.6 | consumer | - | 0.1.48 (adopted without a panel, 2026-12-16; validator outcomes only) | carried; verdict note |
| [req-mf-013](/apm/specs/openapm-v01/#req-mf-013) | MUST | 4.5 | consumer | - | - | carried unchanged |
| [req-mf-014](/apm/specs/openapm-v01/#req-mf-014) | MUST | 4.2.3 | producer | - | - | carried unchanged |
| [req-mf-015](/apm/specs/openapm-v01/#req-mf-015) | MUST | 4.2.3 | producer | - | - | carried unchanged |
| [req-mf-016](/apm/specs/openapm-v01/#req-mf-016) | MUST | 4.3.5 | consumer | 0.1.93: changed MUST | - | revised |
| [req-mf-017](/apm/specs/openapm-v01/#req-mf-017) | MUST | 4.7 | producer | - | - | carried unchanged |
| [req-mf-018](/apm/specs/openapm-v01/#req-mf-018) | MUST | 4.6.1 | consumer | - | - | carried unchanged |
| [req-mf-019](/apm/specs/openapm-v01/#req-mf-019) | MUST | 4.2.4 | consumer | - | 0.1.67 (adopted) | carried unchanged |
| [req-mf-020](/apm/specs/openapm-v01/#req-mf-020) | MUST | 4.1 | consumer | - | - | carried unchanged |
| [req-mf-021](/apm/specs/openapm-v01/#req-mf-021) | MUST | 4.8 | producer | - | - | carried unchanged |
| [req-mf-022](/apm/specs/openapm-v01/#req-mf-022) | MUST | 4.3.2 | consumer | - | 0.1.47 (adopted) | carried unchanged |
| [req-mf-023](/apm/specs/openapm-v01/#req-mf-023) | MUST | 4.5 | consumer | - | - | carried unchanged |
| [req-mf-024](/apm/specs/openapm-v01/#req-mf-024) | MUST | 4.3.2 | consumer | - | - | carried unchanged |
| [req-mf-025](/apm/specs/openapm-v01/#req-mf-025) | MUST | 4.3.2 | consumer | - | - | carried unchanged |
| [req-mf-026](/apm/specs/openapm-v01/#req-mf-026) | MUST | 4.5 | consumer | - | 0.1.57 (adopted) | carried unchanged |
| [req-mf-027](/apm/specs/openapm-v01/#req-mf-027) | MUST | 4.5 | consumer | - | - | carried unchanged |
| [req-mf-028](/apm/specs/openapm-v01/#req-mf-028) | MUST | 4.2.5 | consumer | - | 0.1.73 (adopted) | carried unchanged |
| [req-mf-029](/apm/specs/openapm-v01/#req-mf-029) | MUST | 4.2.5 | consumer | - | 0.1.73 (adopted) | carried unchanged |
| [req-ext-001](/apm/specs/openapm-v01/#req-ext-001) | MUST | 4.1 | consumer | - | - | carried unchanged |
| [req-ext-002](/apm/specs/openapm-v01/#req-ext-002) | MUST | 4.1 | producer | - | - | carried unchanged |
| [req-ext-003](/apm/specs/openapm-v01/#req-ext-003) | MUST | 4.6.2 | consumer | - | 0.1.46 (adopted) | carried unchanged |
| [req-lk-001](/apm/specs/openapm-v01/#req-lk-001) | MUST | 5.1 | consumer | - | - | carried unchanged |
| [req-lk-002](/apm/specs/openapm-v01/#req-lk-002) | MUST | 5.4 | consumer | - | - | carried unchanged |
| [req-lk-003](/apm/specs/openapm-v01/#req-lk-003) | MUST | 5.2 | consumer | - | 0.1.81 (adopted) | carried unchanged |
| [req-lk-004](/apm/specs/openapm-v01/#req-lk-004) | MUST | 5.4 | consumer | - | 0.1.68 (adopted; its bare-hex tolerance is a deprecation, removable at 2.0) | carried unchanged |
| [req-lk-005](/apm/specs/openapm-v01/#req-lk-005) | MUST | 5.5 | consumer | - | - | carried unchanged |
| [req-lk-006](/apm/specs/openapm-v01/#req-lk-006) | MUST | 5.5 | consumer | - | 0.1.56 (adopted), 0.1.80 (adopted) | carried unchanged |
| [req-lk-007](/apm/specs/openapm-v01/#req-lk-007) | SHOULD | 5.5 | consumer | - | - | carried unchanged |
| [req-lk-008](/apm/specs/openapm-v01/#req-lk-008) | MUST | 5.6 | consumer | - | - | carried unchanged |
| [req-lk-009](/apm/specs/openapm-v01/#req-lk-009) | MUST | 5.6 | consumer | 0.1.101: revised MUST, multi-chain replay | - | revised |
| [req-lk-010](/apm/specs/openapm-v01/#req-lk-010) | MUST | 5.6 | consumer | - | - | carried unchanged |
| [req-lk-011](/apm/specs/openapm-v01/#req-lk-011) | MUST | 5.2 | consumer | - | - | carried unchanged |
| [req-lk-012](/apm/specs/openapm-v01/#req-lk-012) | MUST | 5.2 | consumer | - | 0.1.56 (adopted), 0.1.77 (adopted), 0.1.80 (adopted) | carried unchanged |
| [req-lk-013](/apm/specs/openapm-v01/#req-lk-013) | MUST | 5.2 | consumer | - | - | carried unchanged |
| [req-lk-014](/apm/specs/openapm-v01/#req-lk-014) | MUST | 5.2 | consumer | - | - | carried unchanged |
| [req-lk-015](/apm/specs/openapm-v01/#req-lk-015) | MUST | 5.6.4 | consumer | - | - | carried unchanged |
| [req-lk-016](/apm/specs/openapm-v01/#req-lk-016) | MUST | 5.2 | consumer | - | 0.1.68 (adopted; its bare-hex tolerance is a deprecation, removable at 2.0), 0.1.77 (adopted) | carried unchanged |
| [req-lk-017](/apm/specs/openapm-v01/#req-lk-017) | MUST | 5.2 | consumer | - | 0.1.56 (adopted), 0.1.80 (adopted) | carried unchanged |
| [req-lk-018](/apm/specs/openapm-v01/#req-lk-018) | SHOULD | 5.5 | consumer | - | - | carried unchanged |
| [req-lk-019](/apm/specs/openapm-v01/#req-lk-019) | MUST | 5.2 | consumer | - | - | carried unchanged |
| [req-lk-020](/apm/specs/openapm-v01/#req-lk-020) | MUST | 5.2 | consumer | 0.1.89 pending registry entry (PR #6613): back-reference | - | revised |
| [req-lk-021](/apm/specs/openapm-v01/#req-lk-021) | MUST | 5.2 | consumer | 0.1.89 pending registry entry (PR #6613): back-reference | - | revised |
| [req-lk-022](/apm/specs/openapm-v01/#req-lk-022) | MUST | 5.2 | consumer | - | - | carried unchanged |
| [req-lk-023](/apm/specs/openapm-v01/#req-lk-023) | MUST | 5.2.1 | consumer | - | 0.1.52 (adopted) | carried unchanged |
| [req-lk-024](/apm/specs/openapm-v01/#req-lk-024) | MUST | 5.2 | consumer | - | 0.1.77 (adopted), 0.1.84 (adopted) | carried unchanged |
| [req-lk-025](/apm/specs/openapm-v01/#req-lk-025) | MUST | 5.2 | consumer | - | 0.1.83 (adopted) | carried unchanged |
| [req-pl-001](/apm/specs/openapm-v01/#req-pl-001) | MUST | 6.1 | governance | 0.1.95 pending registry entry (PR #6659): revised | 0.1.55 (adopted), 0.1.85 (adopted) | revised |
| [req-pl-002](/apm/specs/openapm-v01/#req-pl-002) | MUST | 6.2 | governance | - | - | carried unchanged |
| [req-pl-003](/apm/specs/openapm-v01/#req-pl-003) | MUST | 6.4 | governance | - | - | carried unchanged |
| [req-pl-004](/apm/specs/openapm-v01/#req-pl-004) | MUST | 6.4 | governance | - | - | carried unchanged |
| [req-pl-005](/apm/specs/openapm-v01/#req-pl-005) | MUST | 6.5 | governance | - | - | carried unchanged |
| [req-pl-006](/apm/specs/openapm-v01/#req-pl-006) | MUST | 6.4 | governance | - | - | carried unchanged |
| [req-pl-007](/apm/specs/openapm-v01/#req-pl-007) | MUST | 6.3.1 | governance | - | - | carried unchanged |
| [req-pl-008](/apm/specs/openapm-v01/#req-pl-008) | MUST | 6.3.1 | governance | - | - | carried unchanged |
| [req-pl-009](/apm/specs/openapm-v01/#req-pl-009) | MUST | 6.6 | governance | 0.1.92 (revised) | - | revised |
| [req-pl-010](/apm/specs/openapm-v01/#req-pl-010) | MUST | 6.2 | governance | - | - | carried unchanged |
| [req-pl-011](/apm/specs/openapm-v01/#req-pl-011) | MUST | 6.1.1 | governance | - | - | carried unchanged |
| [req-pl-012](/apm/specs/openapm-v01/#req-pl-012) | MUST | 6.1.1 | governance | - | - | carried unchanged |
| [req-pl-013](/apm/specs/openapm-v01/#req-pl-013) | MUST | 6.8 | governance | - | - | carried unchanged |
| [req-pl-014](/apm/specs/openapm-v01/#req-pl-014) | MUST | 6.8 | governance | - | - | carried unchanged |
| [req-pl-015](/apm/specs/openapm-v01/#req-pl-015) | MUST | 6.3.5 | governance | - | - | carried unchanged |
| [req-pl-016](/apm/specs/openapm-v01/#req-pl-016) | MUST | 6.8 | governance | - | - | carried unchanged |
| [req-pl-017](/apm/specs/openapm-v01/#req-pl-017) | MUST | 6.8 | governance | - | - | carried unchanged |
| [req-pl-018](/apm/specs/openapm-v01/#req-pl-018) | MUST | 6.3.1 | governance | - | 0.1.59 (adopted), 0.1.67 (adopted), 0.1.82 (adopted) | carried unchanged |
| [req-pl-019](/apm/specs/openapm-v01/#req-pl-019) | MUST | 6.8.1 | governance | - | 0.1.42 (adopted) | carried unchanged |
| [req-pl-020](/apm/specs/openapm-v01/#req-pl-020) | MUST | 6.8.1 | governance | - | 0.1.42 (adopted) | carried unchanged |
| [req-pl-021](/apm/specs/openapm-v01/#req-pl-021) | MUST | 6.1 | governance | - | 0.1.55 (adopted), 0.1.85 (adopted) | carried unchanged |
| [req-pl-022](/apm/specs/openapm-v01/#req-pl-022) | MUST | 6.1 | governance | - | 0.1.85 (adopted) | carried unchanged |
| [req-rs-001](/apm/specs/openapm-v01/#req-rs-001) | MUST | 7.2 | consumer | 0.1.101: revised MUST, clauses 1 and 2; Cycles evidence (PR #6803): an earlier-pass-only cycle does not refuse, `tests/unit/deps/test_immutable_requirement_conflicts.py::test_the_cross_required_ab_graph_installs_a_consistent_pair[a-first]`; a cycle only in a losing duplicate's subtree does not refuse, `tests/unit/deps/test_immutable_requirement_conflicts.py::test_a_cycle_only_in_a_losing_duplicate_no_longer_refuses` (PR #6908); a cycle in the selected graph refuses, `tests/unit/deps/test_immutable_requirement_conflicts.py::test_a_cycle_in_the_selected_graph_refuses` (PR #6908); self-edge seed `@example(world=_AB)` of `tests/unit/deps/test_range_restart_differential.py::test_the_resolver_matches_the_adopted_restart_text`; a cycle among root-declared identities refuses, `tests/unit/deps/test_immutable_requirement_conflicts.py::test_a_cycle_among_root_declared_identities_refuses_the_install`. Literal-only evidence: agreeing literals on one untagged commit install, `tests/unit/deps/test_immutable_requirement_conflicts.py::test_a_literal_only_diamond_on_one_untagged_commit_installs`; on one non-semver tag, with no tag listing, `tests/unit/deps/test_immutable_requirement_conflicts.py::test_identical_requirements_need_no_remote_check`; different commits fail closed, `tests/unit/deps/test_immutable_requirement_conflicts.py::test_conflicting_commit_requirements_fail_with_both_chains` | - | revised |
| [req-rs-002](/apm/specs/openapm-v01/#req-rs-002) | MUST | 7.3 | consumer | - | - | carried unchanged |
| [req-rs-003](/apm/specs/openapm-v01/#req-rs-003) | MUST | 7.3 | consumer | - | - | carried unchanged |
| [req-rs-004](/apm/specs/openapm-v01/#req-rs-004) | MUST | 7.5 | consumer | 0.1.101: revised MUST, multi-chain replay | 0.1.79 (adopted) | revised |
| [req-rs-005](/apm/specs/openapm-v01/#req-rs-005) | MUST | 7.6 | consumer | - | - | carried unchanged |
| [req-rs-006](/apm/specs/openapm-v01/#req-rs-006) | MUST | 7.2 | consumer | - | - | carried unchanged |
| [req-rs-007](/apm/specs/openapm-v01/#req-rs-007) | MUST | 7.3 | consumer | 0.1.96 (errata, text unchanged) | - | carried; verdict note |
| [req-rs-008](/apm/specs/openapm-v01/#req-rs-008) | MUST | 7.1 | consumer | - | - | carried unchanged |
| [req-rs-009](/apm/specs/openapm-v01/#req-rs-009) | MUST | 7.5.1 | consumer | - | - | carried unchanged |
| [req-rs-010](/apm/specs/openapm-v01/#req-rs-010) | MUST | 7.2 | consumer | 0.1.101: revised MUST, every range named | - | revised |
| [req-rs-011](/apm/specs/openapm-v01/#req-rs-011) | MUST | 7.7 | consumer | - | - | carried unchanged |
| [req-rs-012](/apm/specs/openapm-v01/#req-rs-012) | MUST | 7.7 | consumer | - | - | carried unchanged |
| [req-rs-013](/apm/specs/openapm-v01/#req-rs-013) | MUST | 7.2 | consumer | - | - | carried unchanged |
| [req-rs-014](/apm/specs/openapm-v01/#req-rs-014) | MUST | 7.3.1 | consumer | - | - | carried unchanged |
| [req-rs-015](/apm/specs/openapm-v01/#req-rs-015) | MUST | 7.5 | consumer | - | 0.1.79 (adopted; PARTIAL in rc.2: an explicit proxy route is exempt from reachability verification, decided on #5021 and documented by #6057; the 1.0.0 final text states it) | carried; verdict note |
| [req-rs-016](/apm/specs/openapm-v01/#req-rs-016) | MUST | 7.2 | consumer | - | - | carried unchanged |
| [req-rs-017](/apm/specs/openapm-v01/#req-rs-017) | MUST | 7.7 | consumer | - | - | carried unchanged |
| [req-rs-018](/apm/specs/openapm-v01/#req-rs-018) | MUST | 7.4.1 | consumer | - | 0.1.60 (adopted) | carried unchanged |
| [req-pr-001](/apm/specs/openapm-v01/#req-pr-001) | MUST | 8.2 | consumer | - | - | carried unchanged |
| [req-pr-002](/apm/specs/openapm-v01/#req-pr-002) | MUST | 8.3 | consumer | - | - | carried unchanged |
| [req-pr-003](/apm/specs/openapm-v01/#req-pr-003) | MUST | 8.3 | consumer | - | - | carried unchanged |
| [req-pr-004](/apm/specs/openapm-v01/#req-pr-004) | MUST | 7.8 | producer | - | - | carried unchanged |
| [req-pr-005](/apm/specs/openapm-v01/#req-pr-005) | SHOULD | 7.8 | producer | - | - | carried unchanged |
| [req-tg-001](/apm/specs/openapm-v01/#req-tg-001) | MUST | 8.4 | consumer | 0.1.87 (verdict only); 0.1.94 pending registry entry (PR #6608): revised; 0.1.103 (adopted, PR #6616): revised | 0.1.45 (adopted) | revised |
| [req-tg-002](/apm/specs/openapm-v01/#req-tg-002) | MUST | 8.5 | consumer | - | - | carried unchanged |
| [req-tg-003](/apm/specs/openapm-v01/#req-tg-003) | MUST | 8.5 | consumer | - | - | carried unchanged |
| [req-tg-004](/apm/specs/openapm-v01/#req-tg-004) | MUST | 4.2.1 | consumer | - | - | carried unchanged |
| [req-tg-005](/apm/specs/openapm-v01/#req-tg-005) | MUST | 8.5 | consumer | - | 0.1.56 (adopted), 0.1.80 (adopted) | carried unchanged |
| [req-tg-006](/apm/specs/openapm-v01/#req-tg-006) | MUST | 8.5 | consumer | - | - | carried unchanged |
| [req-tg-007](/apm/specs/openapm-v01/#req-tg-007) | MUST | 8.5 | consumer | - | - | carried unchanged |
| [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) | MUST | 8.5.3 | consumer | 0.1.87 (verdict only); 0.1.89 pending registry entry (PR #6613): revised; 0.1.99 (deprecation; text change no earlier than 2.0.0 and not before the later of 2027-02-17 and 90 days after 1.0.0, none in 1.0.0) | - | revised |
| [req-tg-009](/apm/specs/openapm-v01/#req-tg-009) | MUST | 8.5.1 | consumer | - | - | carried unchanged |
| [req-tg-010](/apm/specs/openapm-v01/#req-tg-010) | MUST | 8.5.4 | consumer | - | - | carried unchanged |
| [req-tg-011](/apm/specs/openapm-v01/#req-tg-011) | MUST | 8.5.5 | consumer | 0.1.89 pending registry entry (PR #6613): back-reference (reconciliation, PR #6805) | - | revised |
| [req-tg-012](/apm/specs/openapm-v01/#req-tg-012) | MUST | 8.5.6 | consumer | - | - | carried unchanged |
| [req-tg-013](/apm/specs/openapm-v01/#req-tg-013) | MUST | 8.5.7 | consumer | - | 0.1.74 (adopted) | carried unchanged |
| [req-tg-014](/apm/specs/openapm-v01/#req-tg-014) | MUST | 8.5.8 | consumer | - | - | carried unchanged |
| [req-tg-015](/apm/specs/openapm-v01/#req-tg-015) | MUST | 8.5.1 | consumer | - | 0.1.43 (adopted) | carried unchanged |
| [req-tg-016](/apm/specs/openapm-v01/#req-tg-016) | MUST | 8.5.9 | consumer | - | 0.1.44 (adopted) | carried unchanged |
| [req-tg-017](/apm/specs/openapm-v01/#req-tg-017) | MUST | 8.5.9 | consumer | - | 0.1.44 (adopted) | carried unchanged |
| [req-tg-018](/apm/specs/openapm-v01/#req-tg-018) | MUST | 8.5.10 | consumer | - | 0.1.58 (adopted) | carried unchanged |
| [req-na-001](/apm/specs/openapm-v01/#req-na-001) | MUST | 8.5.11 | consumer | - | - | carried unchanged |
| [req-na-002](/apm/specs/openapm-v01/#req-na-002) | MUST | 8.5.11 | consumer | 0.1.89 pending registry entry (PR #6613): back-reference | 0.1.66 (adopted), 0.1.74 (adopted) | revised |
| [req-na-003](/apm/specs/openapm-v01/#req-na-003) | MUST | 8.5.11 | consumer | - | - | carried unchanged |
| [req-na-004](/apm/specs/openapm-v01/#req-na-004) | MUST | 8.5.11 | consumer | - | 0.1.66 (adopted), 0.1.74 (adopted) | carried unchanged |
| [req-na-005](/apm/specs/openapm-v01/#req-na-005) | MUST | 8.5.11 | consumer | - | 0.1.66 (adopted), 0.1.74 (adopted) | carried unchanged |
| [req-na-006](/apm/specs/openapm-v01/#req-na-006) | MUST | 8.5.11 | consumer | - | - | carried unchanged |
| [req-na-007](/apm/specs/openapm-v01/#req-na-007) | MUST | 8.5.11 | consumer | - | - | carried unchanged |
| [req-pr-006](/apm/specs/openapm-v01/#req-pr-006) | MUST | 8.1 | consumer | - | - | carried unchanged |
| [req-pr-007](/apm/specs/openapm-v01/#req-pr-007) | MUST | 8.1 | consumer | - | - | carried unchanged |
| [req-pr-008](/apm/specs/openapm-v01/#req-pr-008) | MUST | 8.3.1 | consumer | - | 0.1.53 (adopted) | carried unchanged |
| [req-sc-001](/apm/specs/openapm-v01/#req-sc-001) | MUST | 10.4 | consumer | - | - | carried unchanged |
| [req-sc-002](/apm/specs/openapm-v01/#req-sc-002) | MUST | 10.9 | consumer | - | 0.1.104 (adopted) | carried unchanged |
| [req-sc-003](/apm/specs/openapm-v01/#req-sc-003) | MUST | 10.3 | consumer | - | - | carried unchanged |
| [req-sc-004](/apm/specs/openapm-v01/#req-sc-004) | MUST | 10.5 | consumer | - | 0.1.104 (adopted) | carried unchanged |
| [req-sc-005](/apm/specs/openapm-v01/#req-sc-005) | MUST | 10.3 | consumer | - | - | carried unchanged |
| [req-sc-006](/apm/specs/openapm-v01/#req-sc-006) | MUST | 4.2.3 | consumer | - | - | carried unchanged |
| [req-sc-007](/apm/specs/openapm-v01/#req-sc-007) | MUST | 10.3 | consumer | - | - | carried unchanged |
| [req-sc-008](/apm/specs/openapm-v01/#req-sc-008) | SHOULD | 10.3 | consumer | - | - | carried unchanged |
| [req-sc-009](/apm/specs/openapm-v01/#req-sc-009) | MUST | 10.13 | consumer | - | - | carried unchanged |
| [req-sc-010](/apm/specs/openapm-v01/#req-sc-010) | MUST | 10.13 | consumer | - | 0.1.64 (adopted) | carried unchanged |
| [req-sc-011](/apm/specs/openapm-v01/#req-sc-011) | MUST | 10.14 | consumer | - | 0.1.64 (adopted) | carried unchanged |
| [req-sc-012](/apm/specs/openapm-v01/#req-sc-012) | MUST | 10.14 | consumer | - | - | carried unchanged |
| [req-sc-013](/apm/specs/openapm-v01/#req-sc-013) | MUST | 10.3 | consumer | - | - | carried unchanged |
| [req-sc-014](/apm/specs/openapm-v01/#req-sc-014) | MUST | 10.15 | consumer | - | - | carried unchanged |
| [req-sc-015](/apm/specs/openapm-v01/#req-sc-015) | MUST | 10.16 | consumer | - | - | carried unchanged |
| [req-sc-016](/apm/specs/openapm-v01/#req-sc-016) | MUST | 10.13 | consumer | - | 0.1.64 (adopted), 0.1.76 (adopted) | carried unchanged |
| [req-rg-001](/apm/specs/openapm-v01/#req-rg-001) | MUST | 11.3.3 | registry | - | - | carried unchanged |
| [req-cf-001](/apm/specs/openapm-v01/#req-cf-001) | MUST | 12.5 | consumer | - | - | carried unchanged |
| [req-cf-002](/apm/specs/openapm-v01/#req-cf-002) | MUST | 12.3 | consumer | - | - | carried unchanged |
| [req-rpl-001](/apm/specs/openapm-v01/#req-rpl-001) | MUST | 4.8.1 | consumer | - | 0.1.54 (experimental appendix) | experimental appendix |
| [req-rpl-002](/apm/specs/openapm-v01/#req-rpl-002) | MUST | 4.8.1 | consumer | - | 0.1.54 (experimental appendix), 0.1.67 (adopted) | experimental appendix |
| [req-rpl-003](/apm/specs/openapm-v01/#req-rpl-003) | MUST | 4.8.1 | consumer | - | 0.1.54 (experimental appendix) | experimental appendix |
| [req-rpl-004](/apm/specs/openapm-v01/#req-rpl-004) | MUST | 4.8.1 | consumer | - | 0.1.54 (experimental appendix) | experimental appendix |
| req-mf-030 (new) | MUST | 4.2.1 | consumer | 0.1.89 pending registry entry (PR #6613): new | - | new |
| [req-sid-001](#req-sid-001) (new) | MUST | 9.6 | consumer, governance | 0.1.100: new | - | new |
| [req-sid-002](#req-sid-002) (new) | MUST | 9.6 | consumer, governance | 0.1.100: new | - | new |
| [req-sid-003](#req-sid-003) (new) | SHOULD | 9.6 | consumer, governance | 0.1.100: new | - | new |

### 0.1.89 adoption path (ruling R-6613)

Release blocker (INT ruling R-6613, 15 Dec): no tag ships #6613's
`targets: []` acceptance unless the cut adopting 0.1.89 is on main or the
release notes state the deviation; until adoption, CONFORMANCE marks
req-tg-008 PARTIAL with an amendment-ahead note, and conformance cells pin
`targets: []` accepted in project and dependency manifests and every other
empty declaration (null or empty-string `targets:`, empty singular
`target:`, and `targets: []` at user scope) rejected. The deviation is
stated below. This entry records what adoption still needs, the registry
row the editor applies at adoption, and the v0.1 text that 0.1.89 must
reconcile beyond what its own entry revises.

**Panel status.** The #6615 scope record
(https://github.com/microsoft/apm/issues/6615#issuecomment-7741143966)
asks for the spec-guardian advisory panel and keeps ratification out of
scope; it does not ask for the Section 9.3 panel and public comment. The
panel ran on PR #6613 for two rounds and recommended fold-and-ship at 7.5
(https://github.com/microsoft/apm/pull/6613#issuecomment-7742058914), and
the signer's dispositions follow it
(https://github.com/microsoft/apm/pull/6613#issuecomment-7742087918). So
no ledger row is held for 0.1.89: req-mf-030 is new, and req-tg-008,
req-lk-020, req-lk-021, req-na-002 and req-tg-011 are revised.

**Still needed for adoption.**

1. PR #6613 lands. The 0.1.89 registry row and amendment text land with
   it, and each ledger cell "0.1.89 pending registry entry (PR #6613)"
   flips to "0.1.89".
2. The editor adopts 0.1.89 at the rc.2 cut, with the reconciliation below
   folded into its text.
3. The cut publishes `manifest-1.0.0-rc.2.schema.json` with the
   constraints of `manifest-v0.1.89.schema.json` (the 0.1.48 contract
   without `minItems` on the `targets` list; a null `targets:` value still
   fails) and records the sha256 of its bytes in
   `tests/spec_conformance/published_schema_digests.json`, where PR #6613
   pins `manifest-v0.1.89.schema.json`. The two resources accept and
   reject the same instances; only their `$id`, `title`, `description` and
   `$comment` annotations differ, plus the `deprecated: true` annotation on
   `target` that amendment 0.1.99 requires of release-candidate manifest
   resources from rc.2 on (an annotation only; it changes no validation
   outcome). `manifest-v0.1.89.schema.json`,
   `manifest-1.0.0-rc.1.schema.json` and the v0.1, 0.1.41 and 0.1.48
   manifest resources keep their IDs and bytes, and all but
   `manifest-v0.1.89.schema.json` still reject `targets: []`. The lockfile
   resources and `lockfile_version` are unchanged.
4. The requirements manifest gains req-mf-030, and CONFORMANCE drops its
   amendment-ahead note for 0.1.89.
5. INT confirms on #6299, at the cut, that ruling R-6613 (stated in the
   first paragraph of this entry; an internal INT ruling with no public
   comment of its own) is discharged by items 1 to 4, 6 and 7.
6. The editor rules on the req-mf-027 question below and records the
   ruling on #6299; the ruled text replaces the paragraph that begins
   "Open for the editor before adoption".
7. The editor checks the APM release that the cut names against the two
   duties that reconciliation item 2 adds beyond the PR #6613 tests: the
   read-only req-na-002 drift check on the roots that a preserved
   `native_plugin` record names, and the req-tg-011 and req-tg-013
   handling of a schema-bearing Agent Plugins v1 dependency of an empty
   team. If that release lacks the drift check, the editor deletes the
   drift-check sentence from the req-na-002 back-reference, replaces "as
   are req-na-003, req-na-004 and Section 10.18" with "as are req-na-003
   and req-na-004", replaces the Section 10.18 checked bullet with "-
   Section 10.18: activation still derives only from the lockfile and
   clause (f) adds no activation path; its Residual gains the sentence
   below;", and adds to the Section 10.18 Residual: "For a project
   manifest that declares an empty `targets:` list, a committed plugin
   root that a preserved `native_plugin` record names is not checked
   against its root digest until clause (d) of req-mf-030 or req-lk-024
   removes the record." If its schema-bearing handling differs, the
   release notes state the difference as a deviation.

Items 1 to 7 are one gate. For R-6613 the adopting cut is on main only
when all seven are done; until then 0.1.89 is not adopted, and every tag
that ships #6613 states the deviation below. If 0.1.89 is withdrawn
instead, req-mf-030 is retired and never reassigned, the "0.1.89 pending
registry entry (PR #6613)" cells are removed at the cut, and the deviation
applies to any tag that still ships #6613.

**Registry row at adoption** (replaces the proposed 0.1.89 row; the editor
fills the date):

| Amendment | Issue | Class | Requirements affected | Status |
|--------|-------|-------|--------------------------|--------|
| 0.1.89 | #6615 (epic #6609) | Substantive, not behavior-neutral (Section 9.2) | req-mf-030 (new); [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) (revised in place); back-references in [req-lk-020](/apm/specs/openapm-v01/#req-lk-020), [req-lk-021](/apm/specs/openapm-v01/#req-lk-021), [req-na-002](/apm/specs/openapm-v01/#req-na-002) and [req-tg-011](/apm/specs/openapm-v01/#req-tg-011); Section 8.4 lead sentence (revised in place; adding `targets:` is verdict-neutral) | Adopted by the editor at the rc.2 cut, YYYY-MM-DD; advisory panels PR #6613 (amendment) and PR #6805 (adoption reconciliation) |

With 0.1.89 alone the statement count is 154 (149 MUST, 5 SHOULD). With
0.1.100 also adopted at the cut it is 157 (151 MUST, 6 SHOULD), and the
editor sets it at every count site: Section 1.3, the Appendix C total, the
Appendix D statement-count note and the requirements manifest.

**Reconciliation, folded into the 0.1.89 text at adoption.** 0.1.89
already revises the three places in v0.1 that reject an empty list: the
Section 4.2 `targets` row ("non-empty list"), req-tg-008 ("a null or empty
`targets:` value ... MUST be rejected") and Appendix A, which selects
`manifest-v0.1.89.schema.json` in place of the resources whose `targets`
list carries `minItems: 1`. Four passages still conflict with `targets:
[]`:

1. Section 8.4, opening sentence: "When the user has not specified a
   target via `--target` or in the manifest's `target:` field, the
   consumer auto-detects from filesystem signals." Read literally, a
   manifest that declares `targets: []` names nothing under `target:`, so
   the consumer would auto-detect a team target, which req-mf-030 clause
   (a) forbids. At adoption the sentence reads: "When the user has not
   specified a target via `--target` or in the manifest's `targets:` or
   `target:` field, the consumer auto-detects from filesystem signals. A
   declared empty `targets:` list is specified: auto-detection selects no
   team target for it (req-mf-030 clause (a)), and a harness detected in
   the developer's environment is personal output under clause (e)."
   Adding `targets:` is a verdict-neutral repair for every manifest, since
   Section 4.2.1 already treats a declared `targets:` list as specified.
   The same repair applies to the phrase "via the manifest's `target:`
   field" in req-tg-001, folded into the 0.1.94 revision of req-tg-001. If
   0.1.94 is not adopted at the rc.2 cut, the repair is folded into the
   0.1.89 text instead, and the registry row's "Requirements affected"
   cell adds "[req-tg-001](/apm/specs/openapm-v01/#req-tg-001) (revised in
   place; adding `targets:` is verdict-neutral)".
2. req-mf-030 clause (f), as proposed, lets a consumer natively activate a
   plugin at project scope for an empty team if it keeps a local
   deployment record outside version control. That record is an ownership
   file, which [req-na-004](/apm/specs/openapm-v01/#req-na-004) forbids
   ("MUST NOT create a receipt, ledger, or other ownership file for native
   activation"), and the activation entries go into the project settings
   file that [req-na-003](/apm/specs/openapm-v01/#req-na-003) names, a
   tracked file that clause (e) does not admit. At adoption clause (f)
   reads: "(f) It MUST NOT natively activate a plugin at project scope
   under [Section
   8.5.11](/apm/specs/openapm-v01/#8511-native-plugin-activation-profile):
   it MUST NOT deploy a plugin root under the project profile root,
   generate or change the project marketplace file, or write a
   project-scope activation entry, except removal under clause (d) or
   [req-lk-024](/apm/specs/openapm-v01/#req-lk-024). Notwithstanding
   req-na-004, a `native_plugin` record that clause (c) preserves adds
   nothing to the set of plugins activated at project scope, the next
   lockfile requires nothing because of it, and the consumer removes the
   plugin root, marketplace entry and activation entries that it names
   only under clause (d) or req-lk-024. A plugin's content for a harness
   the developer selects is personal output under clause (e). For a
   schema-bearing Agent Plugins v1 dependency,
   [req-tg-011](/apm/specs/openapm-v01/#req-tg-011) governs that output:
   the consumer registers the dependency under
   [req-tg-013](/apm/specs/openapm-v01/#req-tg-013) only where the
   registration writes solely to paths that clause (e) admits, and
   otherwise skips its deployment with the req-tg-011 diagnostic." The
   [req-na-002](/apm/specs/openapm-v01/#req-na-002) back-reference then
   reads: "For a project manifest that declares an empty `targets:` list,
   clause (f) of req-mf-030 forbids project-scope native activation, and
   clause (c) preserves a prior `native_plugin` record byte for byte; the
   deployed plugin roots and the generated marketplace file that such a
   record names stay project files under this requirement. Until clause
   (d) of req-mf-030 or req-lk-024 removes the record, the consumer MUST
   apply the root-digest drift check of this requirement to the plugin
   roots it names, without writing to them, and MUST report a mismatch
   with the drift diagnostic this requirement defines." The req-na-002
   lockfile-only derivation, its ignore-file prohibition and its
   requirements-manifest note are unchanged, as are req-na-003, req-na-004
   and Section 10.18. In the 0.1.89 Appendix D row, "(f) Project-scope
   native activation needs a local root-digest record with the req-na-002
   drift check." reads "(f) Nothing is natively activated at project
   scope; a plugin's content for a developer-selected harness is personal
   output under (e)." Shipped APM conforms to the activation prohibition:
   with an empty team no harness evaluates a native plugin row, and a
   personal target never receives a native plugin or a merged-settings
   declaration (PR #6613). Gate item 7 checks the drift-check and
   schema-bearing sentences against the release that the cut names.
   Because clause (f) of proposed 0.1.94 (PR #6608) reads "native
   activation for a personal target follows 0.1.89 clause (f)", adopting
   0.1.94 forbids project-scope native activation for the personal targets
   of any team, not only an empty one. The 0.1.94 entry records that
   effect, and it was accepted by the #6608 scope owner, INT, 16 Dec. The
   req-na-002 back-reference then adds "or a personal target under
   amendment 0.1.94".
3. req-tg-008 term (a), "the project's currently active targets", names no
   target for an empty team. The effective target intersection would then
   be empty for the personal output that clause (e) permits, and a
   dependency's package-side restriction would not reach it. At adoption
   the 0.1.89 text of req-tg-008 adds: "For a project manifest that
   declares an empty `targets:` list, term (a) is the set of harnesses the
   developer selects under clause (e) of req-mf-030." When 0.1.94 is
   adopted, term (a) also includes the personal targets that 0.1.94 admits
   beside any team target set, and the 0.1.94 entry (PR #6608) states
   this.
4. req-tg-011 says that when "an earlier operation registered the
   dependency but the current effective target intersection no longer
   selects that native lifecycle, the consumer MUST retire the
   dependency's consumer-owned catalog, activation, and ownership
   entries". For a project that changes to `targets: []`, clause (c) of
   req-mf-030 instead preserves that state unchanged until the clause (d)
   migration or removal of the owning dependency, as shipped APM does (a
   prior native row is carried until the migration, PR #6613). At adoption
   req-tg-011 gains: "For a project manifest that declares an empty
   `targets:` list, the consumer retires a registration that an earlier
   operation made for a team target only under clause (d) of
   req-mf-030 or [req-lk-024](/apm/specs/openapm-v01/#req-lk-024); until then clause (c)
   of req-mf-030 preserves it, and the retirement duty above does not
   apply to it."

Checked and not in conflict:

- the Section 4.2.1 `all` and `minimal` meanings: clause (a) excludes
  both;
- the req-tg-001 `minimal` fallback: it is a MAY, clause (a)'s MUST NOT
  governs, and proposed 0.1.94 (PR #6608) revises req-tg-001;
- the Section 8.5.8 user-scope MCP precedence ("a non-empty user-scope
  manifest restriction"): clause (g) rejects a user-scope empty list;
- the req-tg-008 filter on "a non-empty set": an empty dependency list
  adds no restriction, as 0.1.89 states;
- the Section 5.2 harness output fields: req-mf-030 clause (b) omits an
  empty one, as req-lk-011 omits an unset one, and the lockfile schemas
  require only `lockfile_version` and `dependencies`;
- req-na-003 and req-na-004: under clause (f) as reconciled above, no
  project-scope activation entry, deployed plugin root, marketplace file
  or ownership record is written for an empty team. A `native_plugin`
  record that clause (c) preserves stays in the next lockfile, but clause
  (f) states, notwithstanding req-na-004, that it activates nothing and
  that the next lockfile requires nothing because of it. Its plugin root,
  marketplace entry and activation entries are removed only under clause
  (d) or req-lk-024, and the lockfile written by that removal no longer
  holds the record;
- req-tg-011 and req-tg-013: for new output, clause (f) as reconciled
  above makes req-tg-011 govern a schema-bearing Agent Plugins v1
  dependency of an empty team, and it admits a req-tg-013 registration
  only where that registration writes solely to paths that clause (e)
  admits, so no registration writes a tracked settings file for an empty
  team; the req-tg-011 retirement duty for a prior registration is
  reconciled in item 4 above;
- Section 10.18: activation still derives only from the lockfile, clause
  (f) adds no activation path, and the req-na-002 back-reference keeps the
  root-digest drift check on the committed roots that a preserved record
  names, so its Residual still holds;
- the `subset_pairings` "non-empty list": it is per-edge lock state, not
  the manifest field.

Open for the editor before adoption (gate item 6): req-mf-027 clause (c)
lets a consumer remove a shared MCP entry when no active target that
writes the file selects the server. With an empty team no team target is
active, and clause (b) of req-mf-030 classes `mcp_configs` as resolution
state, so its clause (c) does not preserve prior team MCP entries. In
req-mf-027 an active target is a member of the team target set of Section
4.2.1. A harness the developer selects under clause (e) is never one,
since personal output writes no tracked file. The suggested ruling is that
clause (c) of req-mf-030 also preserves the team MCP entries that a prior
run wrote, until the clause (d) migration, so req-mf-027 clause (c)
removes none of them before that migration.

**Release-notes deviation (R-6613 fallback).** A tag that ships #6613
before the adopting cut is on main states: "This release implements
proposed OpenAPM amendment 0.1.89 (req-mf-030, `targets: []`) ahead of its
adoption. OpenAPM v0.1 and its published manifest schemas (v0.1, 0.1.41,
0.1.48 and 1.0.0-rc.1) still reject an empty `targets:` list; only the
proposed `manifest-v0.1.89.schema.json` admits it. Other OpenAPM v0.1
consumers refuse such a manifest before target-scoped deployment, and APM
releases before the one that ships #6613 refuse it before any write. The
refusal also applies to a dependency that declares `targets: []`: such a
consumer refuses every project that depends on it." The release PR names
that release's version at cut time.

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

Dated note, 2026-12-16: under the ruling at
https://github.com/microsoft/apm/issues/6299#issuecomment-7762143608 the first
OpenAPM cut is 1.0.0-rc.2. No rc.1 cut ships, and whether
`manifest-1.0.0-rc.1` is listed is decided by the rc.2 release-ledger entry.

## OpenAPM 1.0.0-rc.2 notes

Schema resource row proposed for the
[Appendix A](/apm/specs/openapm-v01/#appendix-a-normative-json-schemas-inline) table of
OpenAPM v0.1; the row and the note below are not part of v0.1:

| Schema                | Authoritative source (in-tree)                                                                       |
|-----------------------|------------------------------------------------------------------------------------------------------|
| OpenAPM 1.0.0-rc.2 policy (proposed; outside the v0.1 contract) | [`schemas/policy-1.0.0-rc.2.schema.json`](/apm/specs/schemas/policy-1.0.0-rc.2.schema.json) (JSON Schema 2020-12); see the note below. |

The OpenAPM 1.0.0-rc.2 file set is fixed by its release-ledger entry.
`policy-1.0.0-rc.2.schema.json` is published. The manifest and lockfile
members are pending (#6613).

Published policy resource of a 1.0.0 release candidate:
[`schemas/policy-1.0.0-rc.2.schema.json`](/apm/specs/schemas/policy-1.0.0-rc.2.schema.json).
Its constraints equal `policy-v0.1.92.schema.json`; only its top-level `$id`,
`title` and `description` differ, and its nested descriptions are inherited
verbatim from 0.1.92. Its bytes are final at this `$id`, pinned by sha256 in
`tests/spec_conformance/published_schema_digests.json`, and it carries no
compatibility guarantee (the guarantee starts at 1.0.0). The published
major-1 policy identities are exactly the policy `$id`s pinned in the digest
ledger. From major 1 on, the policy reader knows only those identities: it
enforces a policy naming `policy-1.0.0-rc.2` exactly as the same file
without `$schema`, refuses an unpublished major-1 identity that orders at or
below it (such as `policy-1.0.0-rc.1`), and treats a later major-1 identity
(such as `policy-1.0.0-rc.3` or `policy-1.1.0`) as a newer version of a
known major under req-pl-009.

A later major-1 identity loads only provisionally: a later APM that knows a
newer published version refuses an identity that was never published and
orders at or below that version. Pin a published identity. A release
candidate carries no compatibility guarantee, so a policy that must not load
under rc.2 rules when it names a later major-1 identity should set
`schema_required: true`.

If the rc.2 cut adopts 0.1.92 with different policy constraints, this
resource is not listed in its release-ledger entry, the cut's policy ships
under a new `$id`, and this `$id` is never reassigned. Until the rc.2 cut
publishes its prose, the 0.1.92 amendment as revised in this draft is the
prose this resource's description calls authoritative.

## OpenAPM 1.0.0 final cut: conformance sweep (2026-12-16)

One line for every MUST row that the APM conformance statement reports
as partial on main at 6bc5a94b, plus req-lk-018 (a SHOULD), req-tg-001,
which PR #6613 makes partial (0.1.94), and req-mf-030, the new requirement
0.1.89 adds, which APM meets only in part. Each line names the change that
discharges the partial: a landed fix, a fix PR, or a PR that states the
requirement's final-cut deviation text. Status is landed, approved and
awaiting merge, or open. The last column says whether the row holds the
1.0.0 final cut.

| Requirement | Fix or deviation-text PR | Status | Blocks the final cut |
|---|---|---|---|
| [req-rs-001](/apm/specs/openapm-v01/#req-rs-001) | Fix #6803 (resolver); amendment 0.1.101 text #6799, adopted at the cut | #6803 open; #6799 approved, awaiting merge, paired with #6803 | y until #6803 and #6799 land (no panel; adopted at the cut) |
| [req-rs-015](/apm/specs/openapm-v01/#req-rs-015) | Deviation text #6796 (named proxy-route exemption; the req-rs-015 text states it at the cut) | Approved, awaiting merge | n |
| [req-mf-016](/apm/specs/openapm-v01/#req-mf-016) | Fix #6781 (clause (e) non-zero exit, clause (e)(4) kind classification); 0.1.93 text #4660; deviation text #6806 for the remaining clause (e)(2), (e) and (h) gaps | #6781 approved, awaiting merge; #4660 landed; #6806 open; 0.1.93 adopted at the cut | y until #6781 lands and either #6806 (its deviation text) or the clause (e)(2), (e) and (h) fixes land (the clause (e) exit closes before the cut; no panel) |
| [req-tg-008](/apm/specs/openapm-v01/#req-tg-008) | 0.1.87: deviation text #6806; 0.1.89: amendment #6613 and adoption path #6805 (R-6613) | All open; #6805 lands paired with #6613 | n |
| [req-mf-005](/apm/specs/openapm-v01/#req-mf-005) | 0.1.87: deviation text #6806 | Open | n |
| [req-pl-009](/apm/specs/openapm-v01/#req-pl-009) | 0.1.92 and 0.1.100: deviation text #6806; conformance note #6808 | Both open | n |
| [req-tg-001](/apm/specs/openapm-v01/#req-tg-001) | 0.1.94 amendment-ahead in #6613; final-cut fallback deviation text in its 0.1.94 entry (218bc4cb) | Open | y until #6613 lands with the fallback text (text needed) |
| req-mf-030 (new, 0.1.89) | Fix #6885 (PR #6761): under `targets: []`, `apm compile --local-only` for a harness the developer selects no longer writes `CLAUDE.md` or `AGENTS.md` to a path version control can stage, so clause (e) is met for compile output; the former strict known failure `tests/lifecycle/scenarios/test_team_empty.py::test_a_personal_compile_under_an_empty_team_is_never_stageable` is a passing cell | Lands in 1.0.0 | n |
| [req-lk-018](/apm/specs/openapm-v01/#req-lk-018) (SHOULD) | None; the partial note stands (frozen by default in CI only when a lockfile exists) | - | n (a SHOULD, outside the no-unexplained-partial rule) |

Every MUST row now has a fix or a deviation-text PR. "Approved,
awaiting merge" means review is complete; "landed" means the change is
on main.

**Adoption basis for the amendments held for Section 9.3.** By
maintainer decision of 2026-12-16, review panels are not run before 1.0:
0.1.48, 0.1.93 and 0.1.101 are adopted for OpenAPM 1.0.0 final without a
Section 9.3 panel or comment period, and none of them gates the cut on a
panel. The 0.1.48, 0.1.93 and 0.1.101 registry rows above carry this status, and
the ledger rows and seed totals above give their dispositions. The
registry rows the editor applies at the cut (0.1.48's row and entry are
folded in from PR #6759, which closes unmerged):

| Amendment | Issue | Class | Requirements affected | Status |
|--------|-------|-------|--------------------------|--------|
| 0.1.48 | #3223 | Substantive, not behavior-neutral (Section 9.2): structural validator outcomes change; prose requirement text unchanged | [req-mf-011](/apm/specs/openapm-v01/#req-mf-011), [req-mf-012](/apm/specs/openapm-v01/#req-mf-012) (validator outcomes only) | Adopted for OpenAPM 1.0.0 final by maintainer decision, 2026-12-16; no Section 9.3 panel or comment period (review panels are not run before 1.0) (text folded from PR #6759) |
| 0.1.93 | [#2818](https://github.com/microsoft/apm/issues/2818) | Substantive, not behavior-neutral (Section 9.2) | [req-mf-016](/apm/specs/openapm-v01/#req-mf-016) | Adopted for OpenAPM 1.0.0 final by maintainer decision, 2026-12-16; no Section 9.3 panel or comment period (review panels are not run before 1.0) (text PR #4660; record https://github.com/microsoft/apm/issues/2818#issuecomment-7781376821) |
| 0.1.101 | #6797 | Substantive, not behavior-neutral (Section 9.2) | [req-rs-001](/apm/specs/openapm-v01/#req-rs-001) (clauses 1 and 2 revised in place; its Cycles rule revised after adoption, #6891, PR #6908); [req-rs-010](/apm/specs/openapm-v01/#req-rs-010) (consequential: every range named); [req-lk-009](/apm/specs/openapm-v01/#req-lk-009) and [req-rs-004](/apm/specs/openapm-v01/#req-rs-004) (consequential: multi-chain replay); no count change | Adopted for OpenAPM 1.0.0 final by maintainer decision, 2026-12-16; no Section 9.3 panel or comment period (review panels are not run before 1.0) (text PR #6799; record https://github.com/microsoft/apm/issues/6797#issuecomment-7781387133) |

Each amendment's Appendix D row cites the same decision in place of a
panel approval.

### 0.1.108: unmanaged-file exclusions never suppress an ancestor layer's finding (#7084)

Amendment for issue #7084 (scope record
https://github.com/microsoft/apm/issues/7084#issuecomment-7845466003; maintainer
decision, option B). Status: adopted for OpenAPM 1.0.0 final, before the tag.
Review panels are not run before 1.0, so no Section 9.3 panel or public comment
period was held for it. OpenAPM v0.1 keeps its bytes; the OpenAPM 1.0.0 cut
carries this text. Class: substantive, not behavior-neutral (Section 9.2): it
changes a specified evaluation. A child or explicit policy's
`unmanaged_files.exclude` entries no longer suppress an ancestor layer's
unmanaged-file finding; an ancestor's own exclusions still suppress, and a
single-layer policy is unchanged. No requirement ID, keyword or statement
count changes.

Registry row:

| Number | Issue | Class | Requirement IDs affected | Status |
|--------|-------|-------|--------------------------|--------|
| 0.1.108 | #7084 | Substantive, not behavior-neutral (Section 9.2) | [req-pl-006](/apm/specs/openapm-v01/#req-pl-006) (`unmanaged_files.exclude` row), [req-pl-015](/apm/specs/openapm-v01/#req-pl-015) (clauses (a) and (c) revised in place), [req-pl-022](/apm/specs/openapm-v01/#req-pl-022) (clause (a) clarified); no count change | Adopted for OpenAPM 1.0.0 final by maintainer decision, 2026-12-18; no Section 9.3 panel (review panels are not run before 1.0) |

**Section 6.4, [req-pl-006](/apm/specs/openapm-v01/#req-pl-006)**, the `unmanaged_files.exclude` row reads, at the cut:

| Field family                          | Merge rule |
|---------------------------------------|------------|
| `unmanaged_files.exclude`             | Union, deduplicated (byte-exact on each pattern's UTF-8 string), parent order preserved (additive: a child adds exclusions and cannot clear a parent's; `null` and `[]` both preserve the parent list). The union does not relax an ancestor: [req-pl-015](/apm/specs/openapm-v01/#req-pl-015) clause (c) also evaluates every layer the policy extends under that layer's own effective unmanaged policy, so a child's exclusions never suppress an ancestor's finding. |

**Section 6.3.5, [req-pl-015](/apm/specs/openapm-v01/#req-pl-015)**, clause (a) reads, at the cut:

(a) It MUST surface every file under a managed primitive target
directory that is neither recorded in `apm.lock.yaml` nor excluded
under clause (c).

Clause (c) reads, at the cut:

(c) Each layer of the policy chain, from the root policy to the
effective policy, is evaluated under its own effective unmanaged
policy: its `unmanaged_files.action` escalated stricter-wins over
itself and every layer it extends, and its `unmanaged_files.directories`
and `unmanaged_files.exclude` each the union over itself and every
layer it extends ([Section 6.4](/apm/specs/openapm-v01/#64-inheritance-and-merge-rules)). An
explicit policy source ([req-pl-022](/apm/specs/openapm-v01/#req-pl-022)) is a layer that
extends the discovered effective policy. A path matched by a layer's
effective exclusions MUST NOT be surfaced for that layer, even when it
also matches a deny pattern. A path is excluded only when every layer
whose effective action is not `ignore` and whose effective directories
cover it excludes it; otherwise it MUST be surfaced, and its result is
the most severe effective action among the layers that surface it. For
a policy with a single layer this is the evaluation of its own
`unmanaged_files` block.

and its closing paragraph's "remains governed by `unmanaged_files.action`
per the merge table in Section 6.4" reads "audit result remains governed by the effective `unmanaged_files.action` of the layers that surface it, per clause (c) and [Section 6.4](/apm/specs/openapm-v01/#64-inheritance-and-merge-rules), so req-pl-015 is not an enforcement claim."

**Section 6.1, [req-pl-022](/apm/specs/openapm-v01/#req-pl-022)** clause (a) reads "...can add constraints but never relax, remove, or replace a discovered one (its `unmanaged_files.exclude` entries never suppress a discovered layer's unmanaged finding, per [req-pl-015](/apm/specs/openapm-v01/#req-pl-015) clause (c));".

**Appendix D** gains this row:

| Version | Date | Change |
|---------|------|--------|
| 0.1.108 | 2026-12-18 | Amendment for issue #7084 (maintainer decision, option B). Revised the [req-pl-006](/apm/specs/openapm-v01/#req-pl-006) `unmanaged_files.exclude` merge row and [req-pl-015](/apm/specs/openapm-v01/#req-pl-015) clauses (a) and (c) (Section 6.3.5, governance MUST) in place, and clarified [req-pl-022](/apm/specs/openapm-v01/#req-pl-022) clause (a): every layer of the policy chain, an explicit policy source included, is also evaluated under its own effective unmanaged policy (action stricter-wins, directories and exclusions unioned over itself and the layers it extends); a path is excluded only when every covering layer with a non-`ignore` action excludes it, and its result is the most severe action among the layers that surface it. A child's exclusions never suppress an ancestor's finding; a single-layer policy is unchanged. Adopted into OpenAPM 1.0.0 on 2026-12-18 (no Section 9.3 panel before 1.0). No statement is added; the count is unchanged. |

## Amendment text for OpenAPM 1.1

### 1.1-02 (proposed): read-only OCI source

Scope record:
https://github.com/microsoft/apm/issues/879#issuecomment-7822270249;
specification issue #6989.

Class: minor; Experimental, outside the guarantee
([Appendix F](/apm/specs/openapm-v100/#appendix-f-experimental-outside-the-guarantee)).
The top-level `oci` policy key uses
[Section 9.1](/apm/specs/openapm-v100/#91-spec-versioning) exception 2 (a
non-`x-` key no published version defines is reserved). No verdict on a
1.0.0-conforming document changes. Three verdict classes change, only for
a consumer providing the OCI source capability and only outside the
guaranteed domain:

- (a) `oci-form` strings, rejected under
  [req-mf-007](/apm/specs/openapm-v100/#req-mf-007), are accepted;
- (b) a lockfile entry with `source: oci`, refused under req-lk-027
  (amendment 1.1-03, #7045, drafted; not yet in this draft; unimplemented
  `source` values), is accepted;
- (c) the top-level `oci` policy block, warned under
  [req-pl-009](/apm/specs/openapm-v100/#req-pl-009), is evaluated.

A lockfile with a `source: oci` entry declares `lockfile_version: "5"`
(Section 5.4, amendment 1.1-03). A consumer conforming to 1.0.0 refuses
it under [req-lk-004](/apm/specs/openapm-v100/#req-lk-004), and a 1.1
consumer without this capability refuses the `source: oci` entry under
req-lk-027 (amendment 1.1-03), rather than misreading either. Nothing
changes for manifests without an `oci://` entry.

Statement count: +20 (18 MUST, 2 SHOULD), req-oci-001 to req-oci-020. The
`req-oci-` prefix is unused in 1.0.0. The IDs are provisional and are
fixed at adoption.

**Section 7.1.1 (new): OCI registry source (Experimental, outside the
guarantee).** Sections 7.1.1.1 to 7.1.1.7 below are its text.

> **Experimental.** This section and req-oci-001 to req-oci-020
> (amendment 1.1-02) are adopted outside the compatibility guarantee; see
> Appendix F. A consumer that does not provide this capability keeps its
> current behavior: [req-mf-007](/apm/specs/openapm-v100/#req-mf-007),
> [req-rs-008](/apm/specs/openapm-v100/#req-rs-008),
> [req-lk-002](/apm/specs/openapm-v100/#req-lk-002),
> [req-lk-003](/apm/specs/openapm-v100/#req-lk-003),
> [req-lk-005](/apm/specs/openapm-v100/#req-lk-005),
> [req-lk-013](/apm/specs/openapm-v100/#req-lk-013),
> [req-pl-006](/apm/specs/openapm-v100/#req-pl-006) and
> [req-pl-009](/apm/specs/openapm-v100/#req-pl-009) apply to it unchanged.

The capability adds Consumer obligations, including how the consumer
composes the `oci` policy block, plus one SHOULD on a policy document
(req-oci-013). It adds no Producer or Registry-class obligation, and an
OCI registry is not a Registry-class implementation. External specifications are cited by version: the OCI
Distribution Specification v1.1.1, the OCI Image Format Specification
v1.1.1, and the Agent Package Specification with config schema
`agent.package/v1` (github.com/NVIDIA/agent-package-spec,
`spec/agent-package.md` at commit
`697872570744c8cfc1cf6b1d72e04db66e1a2c83`, Sections 6, 8, 12 and
13).

#### 7.1.1.1 Reference form

```
oci-form         = %s"oci://" host [ ":" port ] "/" repository
                   [ ":" tag ] %s"@sha256:" 64LOWHEX
repository       = path-component *( "/" path-component )
path-component   = 1*alnum-lower *( separator 1*alnum-lower )
alnum-lower      = %x61-7A / DIGIT
separator        = "." / "_" / "__" / 1*"-"
tag              = ( ALPHA / DIGIT / "_" )
                   0*127( ALPHA / DIGIT / "_" / "." / "-" )
LOWHEX           = DIGIT / %x61-66
```

`host` and `port` are as in
[Section 4.3.1](/apm/specs/openapm-v100/#431-string-form). `repository`
and `tag` are the OCI Distribution Specification v1.1.1 name and tag
rules. `%s` marks a case-sensitive string (RFC 7405).

<a id="req-oci-001"></a>
**[req-oci-001]** A consumer providing the OCI source capability MUST
test a `dependencies.apm` or `devDependencies.apm` string (Section 4.4)
against `oci-form` before the other
Section 4.3.1 productions, and decide it from the string alone. It MUST
refuse, before any network request, a string that starts with `oci://`
and does not match `oci-form`, including one without the digest. When
`userinfo` precedes the host, it MUST refuse the string without echoing
the userinfo. When the digest is present, it MUST NOT resolve the tag.

<a id="req-oci-002"></a>
**[req-oci-002]** A consumer providing the OCI source capability MUST
refuse, as reserved forms: an object-form entry carrying an `oci` key,
and a `git:` value that starts with `oci://`.

<a id="req-oci-003"></a>
**[req-oci-003]** A consumer providing the OCI source capability MUST
NOT write credential material into any diagnostic, lockfile, outcome,
override or audit record (as
[req-sc-007](/apm/specs/openapm-v100/#req-sc-007) requires for other
sources).

#### 7.1.1.2 Lockfile entry and version

Section 5.2 gains, in the `source` row: `oci` (Experimental, Section
7.1.1). An entry with `source: oci` records:

| Field | Value |
|-------|-------|
| `host` | REQUIRED; the registry host as written, lowercased, with no alias resolution |
| `port` | The registry port; absent when it is `443` |
| `repo_url` | The repository, byte-exact |
| `resolved_url` | `oci://<host>[:<port>]/<repository>@sha256:<hex>`, the canonical origin, never a mirror |
| `resolved_hash` | The manifest digest, `sha256:<hex>` |
| `depth`, `resolved_by`, `package_type`, `is_dev`, `deployed_files`, `deployed_file_hashes` | As for any other entry |
| `evidence` | Required, Section 7.1.1.4 |

`resolved_commit` and `content_hash` are absent for `source: oci`: the
manifest digest, the descriptor digests and `deployed_file_hashes`
already anchor integrity. `resolved_hash` equals the digest in
`resolved_url`, and `host`, `port` and `repo_url` equal its origin
(req-oci-005).

<a id="req-oci-004"></a>
**[req-oci-004]** A consumer providing the OCI source capability MUST
use the canonical origin `host[:port]/repository` (the entry's `host`,
`port` and `repo_url`, as for git and registry entries) as the identity
of an OCI entry for deduplication under
[req-rs-001](/apm/specs/openapm-v100/#req-rs-001) and cache isolation
under [req-rs-016](/apm/specs/openapm-v100/#req-rs-016). Two entries with
one identity and different digests MUST fail closed. An oci-form
dependency and a dependency of any other source never share an identity:
when one install reaches both for the same `host[:port]/repository`, a
consumer providing the OCI source capability MUST fail closed before any
write, with a diagnostic naming both declarations. Sharing one identity
across sources is reserved for a later version. Ordering follows
[req-lk-005](/apm/specs/openapm-v100/#req-lk-005) unchanged, on
(`repo_url`, `virtual_path`); a consumer providing the OCI source
capability orders entries whose keys are equal by `host`, then by `port`
(absent first). The tag is never identity, and a change of tag alone is
not drift. An OCI payload contributes no dependency edges in this
version.

The lockfile version is owned by amendment 1.1-03: a lockfile that holds
a `source: oci` entry is something version `"4"` cannot carry, so it is
written as `"5"` (Section 5.4, req-lk-026, amendment 1.1-03), and it may
return to `"4"` under that amendment's rule when no such content remains.
This amendment defines no lockfile version.

req-lk-013 continues to govern registry archives only.

#### 7.1.1.3 Fetch and verification before writing

<a id="req-oci-005"></a>
**[req-oci-005]** For an entry with `source: oci`, a consumer providing
the OCI source capability MUST, before writing anything, verify the
manifest bytes against `resolved_hash` and every descriptor, whether
fetched from a registry or a mirror or read from a local cache, against
its digest and size. It MUST compute every digest locally, ignore
server-supplied digest headers and stop reading at the declared size. On
a mismatch it MUST fail closed with no partial write and a diagnostic
naming the entry and the expected and actual digests. Before any network
request, it MUST refuse an entry whose `resolved_hash` differs from the
digest in its `resolved_url`, or whose `host`, `port` or `repo_url`
differs from the origin in its `resolved_url`. When the digest an
oci-form declaration names differs from the entry's `resolved_hash`, the
entry is drifted: a non-frozen install fetches the declared digest and
rewrites the entry; a frozen install MUST fail before any write
([req-lk-006](/apm/specs/openapm-v100/#req-lk-006)); and a conformance
audit MUST treat the mismatch as a consistency failure, as
[req-lk-003](/apm/specs/openapm-v100/#req-lk-003) does for a full commit
SHA. A replay MUST fetch the declared digest, which equals
`resolved_hash`, and MUST NOT read the tag.

<a id="req-oci-006"></a>
**[req-oci-006]** A consumer providing the OCI source capability MUST
refuse a digest that does not name an image manifest; an image index is
refused unless a known profile allows it, and none does in this version.
The verified closure is the config plus the layers. It MUST stop reading
a manifest, a referrers response or a token response at a configured cap
and refuse it when the cap is reached, whatever Content-Length says.
Before fetching, it MUST refuse a descriptor whose declared size exceeds
the configured blob cap, a layer count above a configured cap, and a
descriptor digest algorithm other than `sha256`
(`sha512` is reserved for a later version). Payload extraction is subject
to [req-sc-002](/apm/specs/openapm-v100/#req-sc-002) and to the
[req-sc-004](/apm/specs/openapm-v100/#req-sc-004) container, size and
entry-count limits, in addition to the profile checks.

Known profiles (a closed list in this version):

| Profile | `artifactType` | Config `mediaType` | Layer `mediaType` set | Content-only binding |
|---------|----------------|--------------------|-----------------------|----------------------|
| skill | `application/vnd.agentpackage.skill.v1` | `application/vnd.agentpackage.config.v1+json` | one layer, `application/vnd.agentpackage.skill.payload.v1.tar+gzip` | a signed `SKILL.md` at the payload root; payload `id` equals the signature subject name |
| plugin | `application/vnd.agentpackage.plugin.v1` | `application/vnd.agentpackage.config.v1+json` | one layer, `application/vnd.agentpackage.plugin.payload.v1.tar+gzip` | none in this version; content-only evidence admits only the skill profile |

The payload `kind` is `agent-skill` or `agent-plugin` respectively. A
later version may add a namespace once the media types settle.

<a id="req-oci-007"></a>
**[req-oci-007]** Whatever the evidence class, a consumer providing the
OCI source capability MUST refuse a manifest whose `artifactType`,
config `mediaType` or layer `mediaType` set does not exactly identify a
known profile.

<a id="req-oci-008"></a>
**[req-oci-008]** For a known profile, a consumer providing the OCI
source capability MUST apply these checks in memory before writing: (a)
the config is a JSON object with `schemaVersion: agent.package/v1`, and its
payload `kind` matches the profile; (b) every file the payload holds is
listed in the config inventory, and every listed file is present; (c)
every file's digest matches the inventory; (d) no path is absolute,
traverses outside the payload root, or names a non-portable or
duplicate entry, and no entry is a link or special file; (e) entry
count, uncompressed size and compression ratio stay within the
consumer's limits. It then projects the payload into each target under
[req-tg-001](/apm/specs/openapm-v100/#req-tg-001), as for any other
source.

#### 7.1.1.4 Evidence

An **applicable signature** is a signature over the manifest digest, in
a format the consumer supports, that verifies to a policy trust anchor
in scope for the canonical origin. A key anchor's fingerprint is
`sha256` over its DER SubjectPublicKeyInfo; a root anchor's fingerprint
is `sha256` over its DER certificate. Policy evidence `manifest` is
recorded as lockfile class `manifest-signature`, and `oms-payload` as
`content-only`.

<a id="req-oci-009"></a>
**[req-oci-009]** For manifest-signature evidence, a consumer providing
the OCI source capability MUST verify an applicable signature before
fetching the config or payload blobs. It MUST query the referrers API
and MAY fall back to the referrers tag schema (`sha256-<hex>`); it
declares in its conformance statement whether it does. Discovery results are untrusted until the
signature verifies and its signature subject equals the pulled manifest
digest.
If no applicable evidence verifies, the outcome is `missing-evidence`
and nothing is written.

<a id="req-oci-010"></a>
**[req-oci-010]** When policy accepts content-only evidence (a
signature over the payload files, carried inside the payload) for an
origin and only that evidence applies, a consumer providing the OCI
source capability MUST NOT act on manifest or config annotations;
their presence is not a refusal. It MUST refuse with `missing-evidence` before
writing when `artifactType`, config `mediaType`, payload `kind`, layer
`mediaType`s or their order are not bound (equal to a value in the
signed payload, or derived only from signed payload bytes), or when the
config carries a field the profile does not define. Under content-only
evidence, the files the signature covers MUST equal the payload files,
excluding the signature file, by path and by digest; the config
inventory is checked against the signed set and never replaces it. It
records `evidence.class: content-only`: the manifest was not
authenticated.

The **signed content digest** of content-only evidence is the digest
that its signature names as its signature subject over the covered
payload files. It does not change when the same files are re-packed into
a new layer. The consumer MUST verify that the signature subject digest
equals `sha256` over the concatenation of the covered files' raw
`sha256` digests, ordered by path compared as UTF-8 bytes, and MUST
refuse with `missing-evidence` otherwise.

The `evidence` object (required on every `source: oci` entry; it records
the strongest class that verified) has `class: manifest-signature |
content-only` and, for `content-only`, a REQUIRED `signed_content_digest`
(`sha256:<hex>`) and `payload_digests` (the payload layer digests).
`evidence.signer`, a key fingerprint, MAY be recorded for audit only. It
is never a trust input.
The reserved `attestations:` key stays reserved and is not filled.

<a id="req-oci-011"></a>
**[req-oci-011]** On a frozen replay, a consumer providing the OCI
source capability MUST re-verify evidence against the current user and
organization trust anchors, and MUST fail closed when the evidence
available is of a weaker class than the class the lockfile records.
`manifest-signature` is stronger than `content-only`. An entry without
`evidence` fails closed.

#### 7.1.1.5 Trust policy and mirrors

The trust policy is the top-level `oci` block of a policy file (a new
Section 6.3.7 `oci`, Experimental, Appendix F) and the user's own
configuration outside the project. The block holds:

- `trust`: rules of `path` (a pattern in the Section 6.5 grammar:
  anchored at both ends, `*` does not cross `/`, `**` does, every other
  character is literal; matched case-sensitively against the whole
  canonical origin `host[:port]/repository`, host lowercased and `:443`
  omitted), `evidence` (`manifest` or `oms-payload`, the latter being
  content-only evidence), `keys` or `roots` by fingerprint, optional
  `signer_subjects`, and `key_pem` and `root_pem` (inline PEM material,
  used only when its fingerprint is listed in the same rule's `keys` or
  `roots`);
- `allow_oms_payload` (enables content-only evidence) and
  `allow_overrides`;
- `status`: `on_unknown` (`warn` or `block`), `operator_keys`,
  `publisher_keys`, `status.key_pem` (inline PEM for status keys, used
  only when its fingerprint is listed), and `sources`, a list of
  `{match, url}` where `match` is a pattern in the same grammar and `url`
  is an https URL template in which `{digest}` is replaced by the digest
  queried; the first entry whose `match` matches the origin is used.

All scope matching uses the canonical origin in `resolved_url`, never
the serving location.

<a id="req-oci-012"></a>
**[req-oci-012]** Only the user's configuration and the organization
policy chain (the discovered or operator-selected policy of Section 6.1
and [req-pl-001](/apm/specs/openapm-v100/#req-pl-001), with the policies it extends) MAY add a trust
anchor, a status key (`status.operator_keys`, `status.publisher_keys`)
or a status source, or enable content-only evidence. A consumer
providing the OCI source capability MUST NOT let an explicit policy
source ([req-pl-022](/apm/specs/openapm-v100/#req-pl-022)) or the manifest policy block of Section 4.6.1
do any of these; those layers MAY only narrow or disable. A consumer
providing the OCI source capability MUST compose the `oci` block across
the policy layers and the user configuration per the table below.

Merge rules for the `oci` block (Section 6.4 and its req-pl-006 table
are unchanged):

| Key | Merge rule |
|-----|------------|
| `oci.trust` | Intersect: when both layers set it, a child keeps only rules whose `path` and `evidence` are byte-equal to a parent rule's, with `keys`, `roots` and `signer_subjects` narrowed to the intersection; a rule whose `keys` and `roots` both narrow to empty is dropped and never becomes unrestricted; an unset layer has no opinion |
| `oci.status.operator_keys`, `oci.status.publisher_keys` | Intersect when both layers set it; an unset layer has no opinion; a narrowing layer never adds |
| `oci.status.sources` | The layer nearest the top of the extends chain that sets it wins; a narrowing layer never adds, replaces or removes an entry |
| `oci.allow_oms_payload`, `oci.allow_overrides` | `false` in any layer is `false`; a `true` from a narrowing layer is ignored; unset is no opinion |
| `oci.status.on_unknown` | `block` wins over `warn` |
| `key_pem`, `root_pem`, `status.key_pem` | Kept only for fingerprints that survive the merge |

A content-only trust rule from the organization policy chain takes effect
only when the chain's effective `allow_oms_payload` is true; one from the
user's configuration takes effect unless that value is false. The user's
configuration composes with the organization result by union:
organization trust rules come first and, for an origin both cover, the
first matching rule decides; status keys are united; organization status
sources are consulted before the user's; and `on_unknown` `block` wins.

Section 9.6 gains: `policy-oci-v1` and `lockfile-oci-v1` (amendment
1.1-02, Appendix F) are exact-URL capability selectors, matched by exact
URL. A reader providing the capability reads them as
`policy-1.0.0-rc.2` and `lockfile-v0.1.68` respectively, plus this
capability. A reader without it refuses them as an unsupported schema
under [req-sid-001](/apm/specs/openapm-v100/#req-sid-001).

<a id="req-oci-013"></a>
**[req-oci-013]** A policy that carries `oci.trust` SHOULD name the
`policy-oci-v1` schema in `$schema` and set `schema_required: true`, so
that a governance implementation without this capability refuses the
policy under [req-sid-001](/apm/specs/openapm-v100/#req-sid-001) instead
of warning on the `oci` key under
[req-pl-009](/apm/specs/openapm-v100/#req-pl-009).

<a id="req-oci-014"></a>
**[req-oci-014]** A consumer providing the OCI source capability MAY
serve a fetch from a mirror the user configured, when every digest
verifies (the OCI analogue of
[req-rs-009](/apm/specs/openapm-v100/#req-rs-009)). A serving location
that differs from `resolved_url` MUST NOT fail the install, and the
mirror MUST NOT be recorded in the lockfile. Evidence discovery MAY query
the canonical origin when a mirror served the bytes; the result is bound
to the manifest digest either way.

<a id="req-oci-015"></a>
**[req-oci-015]** A consumer providing the OCI source capability MUST
NOT present a credential resolved for registry R to any origin other
than R and the https token realm named in R's own challenge. It MUST NOT
forward a bearer token for R on a redirect to another origin, and MUST
NOT send either over a non-https transport except where
[req-sc-008](/apm/specs/openapm-v100/#req-sc-008) permits (see also
[req-sc-003](/apm/specs/openapm-v100/#req-sc-003)).

#### 7.1.1.6 Withdrawal

[Section 7.9](/apm/specs/openapm-v100/#79-version-withdrawal-reserved-for-a-later-version)
stays reserved for the general withdrawal surface. This capability
defines withdrawal for `source: oci` only, and for that source it is
stricter than the Section 7.9 sketch: a withdrawn digest is refused
under frozen replay. A status record is **stale** when its signed
expiry has passed. A record is a **rollback** when its sequence is below
the high-water mark the consumer persists for that canonical origin and
subject digest; all authorities for one digest share one sequence space. The status record
format is reserved for a later version; conformance fixtures use APM's
informative test format.

<a id="req-oci-016"></a>
**[req-oci-016]** When a status source is configured, a consumer
providing the OCI source capability MUST NOT install an entry whose
manifest digest, or (when content-only evidence applies) whose
signed content digest or payload layer digest, the source reports
withdrawn.
This holds even when the entry is pinned, under a frozen replay (which
reads `signed_content_digest` and `payload_digests` from the `evidence`
object before any fetch), and regardless of the repository, tag,
`artifactType` or kind under which it was reached, except under an
override recorded per req-oci-019. Withdrawal is checked against the
digests verified on this fetch; recorded digests add a pre-fetch check
and never replace it.

<a id="req-oci-017"></a>
**[req-oci-017]** A consumer providing the OCI source capability MUST
persist that high-water mark, and MUST block with the outcome
`status-invalid`, which no override waives, on a rollback, a conflicting
record, a bad signature, or a record signed by an authority not entitled
to the state it asserts. A publisher's record can only withdraw. A
remembered withdrawal persists until a fresh, valid record from an
entitled authority restores the digest. A record counts only when its
signed subject equals the digest queried; a record for another digest is
malformed (`unknown`), never clear. When no current record is
obtainable, including a stale, future-dated or malformed one, the
consumer MUST report `unknown` and MUST NOT report clear; policy
(`on_unknown`) decides whether that warns or blocks. A configured status
source whose location is not https (http to a loopback host excepted)
blocks the install with no override; its outcome is `unknown`, or `withdrawn` when a
withdrawal is remembered.

<a id="req-oci-018"></a>
**[req-oci-018]** A consumer providing the OCI source capability SHOULD
remember a verified withdrawal even when the install that saw it is
refused, keyed on the manifest digest, the payload layer digest and the
signed content digest (the last two on the digest alone, not the
origin), and SHOULD persist nothing else from a refused install. A
record that restores a digest persists only on a committed install.

#### 7.1.1.7 Overrides and outcomes

<a id="req-oci-019"></a>
**[req-oci-019]** A consumer providing the OCI source capability MAY,
unless the effective `oci.allow_overrides` is false, offer a local
override for a `withdrawn` or `unknown` outcome of one digest, except an
outcome that req-oci-017 makes non-overridable, and for no other
outcome. When it does, it MUST record who,
when, which digest and why, durably and locally, before anything is
activated, and MUST NOT write the override into the manifest or the
lockfile.

<a id="req-oci-020"></a>
**[req-oci-020]** A consumer providing the OCI source capability MUST
NOT contact a status source that policy did not configure, and MUST
send only digests in a status request. A status request MUST carry
no credential resolved for a registry and no user or machine identifier.

**Outcomes (informative).** A refused install exits non-zero without
rewriting the lockfile. Mode, status and overrides are never written to
the manifest or the lockfile. A machine-readable outcome per entry uses
the vocabulary `withdrawn`, `unknown`, `missing-evidence`,
`override-recorded` and `status-invalid`. APM reports it on the
refusal's error line and, when asked, in a report file; this amendment
names no fixed path for it.

**Section 1.1** signature non-goal gains: "except the Experimental OCI
source capability (Appendix F)". Section 10.12 is unchanged and stays
reserved.

**Section 10.19 (new): OCI source threats (informative).** Three
threats specific to this capability:

1. *Manifest re-wrap under content-only evidence.* A registry can serve
   a new manifest around a signed payload, changing its type, kind or
   config. req-oci-007 and req-oci-010 refuse every field that is not
   bound to signed content; req-oci-016 keys withdrawal on the
   signed content digest, so neither a re-wrap nor a re-pack of the same signed
   files evades it.
2. *Status rollback and the freeze window.* A mirror can replay an old
   clear record. req-oci-017 refuses a rollback below the high-water
   mark; a client that never saw the withdrawal reports `unknown` once
   the record is stale. The residual window is the record's validity. A
   configured status source learns which digests are installed and when;
   only the layers of req-oci-012 may configure one.
3. *Cross-origin token forwarding.* A redirect or a token realm on
   another origin could receive a registry credential. req-oci-015
   limits where a credential goes.

**Section 10.11** gains rows:

| # | Attack surface | Mitigation requirement(s) | Posture |
|---|----------------|---------------------------|---------|
| 28 | OCI manifest re-wrap under content-only evidence | req-oci-007, req-oci-010, req-oci-016 | Consumer-default when the OCI source capability is provided |
| 29 | OCI status rollback or replay | req-oci-016, req-oci-017, req-oci-018 | Consumer-default when the OCI source capability is provided |
| 30 | OCI registry token forwarded across origins | req-oci-015, req-oci-003 | Consumer-default when the OCI source capability is provided |

**Appendix A** gains two rows, both Experimental (Appendix F):

| Resource | Schema |
|----------|--------|
| OCI source lock entries (Experimental, Appendix F) | `schemas/lockfile-oci-v1.schema.json`: the `source: oci` entry shape and the `evidence` object, over `lockfile-v0.1.68` with `"5"` admitted; a later resource with a new `$id` re-bases it on the 1.1-03 lockfile resource, and `lockfile-oci-v1` keeps its bytes |
| OCI source policy block (Experimental, Appendix F) | `schemas/policy-oci-v1.schema.json`: types the top-level `oci` block |

The published lockfile and policy resources are unchanged. Both new
resources are staged candidates. A change after publication takes a new
`$id`; published bytes are never edited.

**Appendix F** gains this row, and the sentence after the table:

| Section | Requirements | Amendment |
|---------|--------------|-----------|
| 7.1.1 OCI registry source | req-oci-001 to req-oci-020 | 1.1-02 |

> The `source: oci` entry, the `lockfile-oci-v1` and `policy-oci-v1`
> schema resources and the top-level `oci` policy block belong to this
> capability and are outside the guarantee with it. Lockfile version
> `"5"` is defined by amendment 1.1-03, not by this capability.

**Section 1.3 and the Appendix C trailer:** 158 -> 178 (170 MUST, 8
SHOULD), reconciled at adoption with the other 1.1 amendments. The
trailer gains: "The twenty req-oci rows are Experimental, outside the
compatibility guarantee (Appendix F)." Appendix C rows: req-oci-001 to
003 Section 7.1.1.1; 004 Section 7.1.1.2; 005 to 008 Section 7.1.1.3;
009 to 011 Section 7.1.1.4; 012 to 015 Section 7.1.1.5; 016 to 018
Section 7.1.1.6; 019 and 020 Section 7.1.1.7; class consumer, except
req-oci-013 (governance); MUST, except req-oci-013 and req-oci-018
(SHOULD). **Section 7.11** gains: Consumer (conditional on providing the
Experimental OCI source capability, Appendix F): req-oci-001 to
req-oci-020 except req-oci-013. **Section 11.3.2** gains: Consumers
providing the Experimental OCI source capability (Appendix F)
additionally conform to req-oci-001 to req-oci-020, except req-oci-013.
**Section 11.3.4** gains req-oci-013 (SHOULD). The
requirements manifest gains req-oci-001 to req-oci-020 with these sections and
classes, each with the note "Experimental, outside the compatibility
guarantee (Appendix F; amendment 1.1-02)", as for req-rpl-001 to
req-rpl-004.

> **Note (non-normative).** Publishing stays with general-purpose OCI
> tooling and the registries; this amendment defines no publish client.

| Version | Date | Change |
|---------|------|--------|
| 1.1-02 r1 | 2026-12-18 | Re-drafted after spec-guardian round 1 (F1 to F24): renumbered from its pre-1.0 number to 1.1-02; Appendix F placement; new req-oci IDs instead of in-place meaning changes to req-lk-003 and req-lk-013; lockfile version left to amendment 1.1-03; entry identity and fields; evidence record and replay no-downgrade; content-only binding; known-profile table; payload-digest withdrawal keying; status semantics with status-invalid; credential scope; ABNF; pinned external specifications; Section 10.19 threats. |
| 1.1-02 r2 | 2026-12-18 | Folded spec-guardian round 2 (F35 to F54): Section 6.5 pattern grammar for trust and status scope; signed content digest recorded and keyed for content-only withdrawal; cross-source identity refusal; declared-digest drift and entry self-consistency; oci merge rules kept out of req-pl-006 and completed for status keys, sources and switches; overrides honour allow_overrides; root fingerprint over the DER certificate; sha256 only; evidence required; host/port tie-break; content-only binding rules and profile binding column; rollback per origin and digest; Section 9.6 capability selectors; staged schema resources; Appendix C, Section 7.11, 11.3.2, 11.3.4 and requirements-manifest totals. Statement count unchanged (+20). |
| 1.1-02 r3 | 2026-12-18 | Folded the F36 security re-read follow-ups: the signed content digest's computation is normative (appended to existing text, no new ID); remembered payload and signed-content withdrawals are keyed on the digest alone; "signature subject" used consistently. Statement count unchanged (+20). |
