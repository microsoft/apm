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
| 0.1.95 | #6659 (#3703) | Substantive, not behavior-neutral (Section 9.2) | [req-pl-001](/apm/specs/openapm-v01/#req-pl-001) (revised in place); [req-pl-021](/apm/specs/openapm-v01/#req-pl-021) cited | Proposed, not adopted; amendment-ahead in APM |

## Amendment text

### 0.1.95 (proposed): user-scope operator-selected policy source

Extends proposed amendment 0.1.85 (#5547), which revised
[req-pl-001](/apm/specs/openapm-v01/#req-pl-001),
[req-pl-021](/apm/specs/openapm-v01/#req-pl-021) and
[req-pl-022](/apm/specs/openapm-v01/#req-pl-022) for an operator-selected
policy source on project operations. 0.1.95 revises req-pl-001 in place so
that an implementation MAY also offer an operator-selected policy source for
user-scope operations (an install, update or uninstall of the user-scope
manifest):

- The user-scope source is selected separately from the project one. In the
  APM CLI it is the `policy-source` key of `apm config`; the project
  operator-selected source (`APM_POLICY_SOURCE`) never applies to a
  user-scope operation, and the `policy-source` key never applies to a
  project operation.
- While a user-scope source applies, it takes the place of the discovery
  providers for that operation, exactly as 0.1.85 states for a project
  operation: no provider is invoked, no policy request is derived from a git
  remote, and the source is named as the active policy source.
- It fails closed like 0.1.85's operator-selected source under
  [req-pl-021](/apm/specs/openapm-v01/#req-pl-021): a source that cannot be
  resolved, fetched or parsed terminates the operation non-zero, naming the
  ref and the cause, with no fallback to discovery.
- With no user-scope source set, a user-scope operation applies no
  discovered policy, as today (the APM CLI names an ignored project source
  once, as an informational line).

No requirement ID, keyword or statement count changes. The APM CLI reports
req-pl-001 as partial until the cut (amendment ahead); project-operation
behavior under v0.1 is unchanged.

## OpenAPM 1.0.0-rc.1 notes
