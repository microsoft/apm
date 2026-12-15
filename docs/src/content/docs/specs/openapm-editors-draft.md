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
| 0.1.93 | [#2818](https://github.com/microsoft/apm/issues/2818) | Normative amendment (changed MUST) | [req-mf-016](/apm/specs/openapm-v01/#req-mf-016) | Proposed: Section 9.3 panel and public comment pending |

### 0.1.93: req-mf-016 local-path trust model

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
added, trusts that layout, so an anchored path MAY leave the consumer
project root (for example `/work/app` depending on
`../shared-skills`). Containment boundaries apply where content is not
under that developer's control: remote repositories, symbolic links
inside a copied package, and the consumer's own write destinations.

**[req-mf-016]** A conforming **consumer** implementation MUST
satisfy each of the following clauses for local-path entries:

- (a) **Recognition.** It MUST recognise dependency strings beginning
  with `./`, `../`, `/`, `~/`, `.\`, `..\`, or `~\`, and object
  entries whose only source key is `path:`, as local-path entries.
- (b) **Source anchor.** It MUST resolve a relative local path
  against its source anchor: for an entry declared by a local
  package, that package's source directory (not its materialized
  copy), at every installation scope; for a direct entry at project
  scope, the directory containing the root manifest. A path that is
  absolute, or home-relative (`~/`, `~\`) after expansion, is used
  as written.
- (c) **Trusted-local admission.** It MUST NOT refuse an anchored
  local path solely because the resolved directory lies outside the
  consumer project root. A path that does not resolve to an existing
  package or supported single-file primitive MUST fail the install
  with a diagnostic naming the declared path.
- (d) **Unanchored user-scope input.** At user scope a direct entry
  has no source anchor. The consumer MUST refuse a relative direct
  entry at user scope with a diagnostic naming the path, and MUST
  NOT resolve it against the current working directory, the user
  manifest directory, or any other implicit location.
- (e) **Remote containment.** A relative local path declared by a
  package fetched from a remote repository MUST resolve inside that
  repository's authenticated root and MUST be fetched from the same
  origin and resolved ref as a path within that repository, never
  read from the consumer filesystem. An absolute or home-relative
  path, or a relative path that resolves outside that root, MUST be
  refused with a diagnostic naming the path and the declaring
  package.
- (f) **Symlink containment.** When copying a local directory
  package, the consumer MUST copy each symbolic link inside it as the
  content of its target only when the target resolves inside that
  package directory. A link that resolves outside the package, is
  broken, or forms a cycle MUST fail the install of that package,
  naming the link, and MUST NOT leave a partial copy. A single-file
  local dependency that is itself a symbolic link MUST be refused.
- (g) **Destination safety.** The materialization destination of a
  local package MUST be derived inside the consumer's dependency
  directory independently of the source location, and an entry whose
  destination name would escape that directory MUST be refused.
  Deployment of a local package's primitives MUST apply the same
  destination containment as any other dependency. Clause (c)
  widens only where content is read from, never where it is written.

**Version treatment.** This changes the evaluation of an existing MUST,
so it is not editorial errata under Section 9.4. Under Section 9.2 it
loosens a refusal obligation (a consumer that refused anchored sibling
paths would no longer conform) and pins clauses (b) and (d) to (g),
which the reference implementation already meets. It is a normative
amendment and needs the full Section 9.3 process.

**Requirement-level revision history.** req-mf-016 (Section 4.3.5,
consumer, MUST): the former second sentence, which required refusing any
local-path entry whose `..` segments escape the project root, is
replaced by clauses (a) to (g). Clause (a) keeps the recognition rule
and also names `path:`-only object entries, which Section 7.1 already
classifies as local. Keyword, section and conformance class are
unchanged; no normative statement is added (the count stays as in
OpenAPM v0.1).

**Migration.** No manifest, lockfile or policy form is removed or newly
refused for a manifest the reference implementation accepts, so no
Section 9.5 deprecation window opens. An implementation that implemented
the former refusal must admit anchored sibling paths to conform once a
published version adopts this amendment; this entry is that
announcement.

**Conformance until adoption.** The reference implementation already
admits trusted-local sibling paths, as this amendment proposes. Its
conformance statement therefore reports req-mf-016 as partial with an
amendment-ahead note naming 0.1.93, and the cells for clauses (b) to (g)
carry no OpenAPM v0.1 requirement marker.

## OpenAPM 1.0.0-rc.1 notes
