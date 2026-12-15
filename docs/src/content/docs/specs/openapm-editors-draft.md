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
| 0.1.90 | [#4864](https://github.com/microsoft/apm/issues/4864) | Informative note (pre-1.0 bug fix) | None | Proposed in [#6655](https://github.com/microsoft/apm/pull/6655); accepted by the editor, 2026-12-15 |
| 0.1.92 | #6626, #6638 | minor | [req-pl-009](/apm/specs/openapm-v01/#req-pl-009) | Proposed |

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
