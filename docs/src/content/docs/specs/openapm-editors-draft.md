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
| 0.1.91 | #6300 | Errata, behavior-neutral (Section 9.4) | None (informative note after Section 8.3.1) | Adopted by the editor, 2026-12-15 |

## Amendment text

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

## OpenAPM 1.0.0-rc.1 notes
