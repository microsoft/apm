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
| 0.1.88 | #5542 | Additive: optional policy field `mcp.require_pinned_version` | None (no requirement ID, keyword or statement count changes) | Proposed; pending editor decision, not adopted |
| 0.1.90 | [#4864](https://github.com/microsoft/apm/issues/4864) | Informative note (pre-1.0 bug fix) | None | Proposed in [#6655](https://github.com/microsoft/apm/pull/6655); accepted by the editor, 2026-12-15 |
| 0.1.92 | #6626, #6638 | minor | [req-pl-009](/apm/specs/openapm-v01/#req-pl-009) | Proposed |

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

## OpenAPM 1.0.0-rc.1 notes
