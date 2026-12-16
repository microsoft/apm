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
| 0.1.97 | #3703 ([scope record](https://github.com/microsoft/apm/issues/3703#issuecomment-7755772195)) | Normative addition, non-breaking (Section 9.2: a new optional policy layer and an optional `required` field) | One new governance MUST (ID allocated at adoption); [req-pl-004](/apm/specs/openapm-v01/#req-pl-004) applies to the admin leaf, text unchanged | Proposed, not adopted |

## Amendment text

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

## OpenAPM 1.0.0-rc.1 notes
