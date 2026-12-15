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

## OpenAPM 1.0.0-rc.1 notes
