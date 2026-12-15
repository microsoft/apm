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
| 0.1.95 | #6659 (#3703) | Substantive, not behavior-neutral (Section 9.2) | [req-pl-001](/apm/specs/openapm-v01/#req-pl-001) (revised in place); [req-pl-021](/apm/specs/openapm-v01/#req-pl-021), [req-pl-022](/apm/specs/openapm-v01/#req-pl-022) cited | Proposed, not adopted; amendment-ahead in APM |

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

## OpenAPM 1.0.0-rc.1 notes
