---
title: OpenAPM 1.0.0
description: OpenAPM 1.0.0, the normative specification for the Agent Package Manager (APM) format and conformance, with a compatibility guarantee.
sidebar:
  order: 1
---

OpenAPM 1.0.0 is the normative specification of the APM package format, manifest, lockfile, and policy semantics. It is the contract implementers, conformance testers, and enterprise reviewers build against. If you are learning how to USE APM, start with the consumer, producer, or enterprise guides -- this page defines what APM IS, not how to operate it.

## Status of This Document

This document is **OpenAPM 1.0.0**, a published version. Its text is
immutable: errata and additions are published as later versions, never as
edits to this file. It supersedes the OpenAPM v0.1 Working Draft, which
stays published, unchanged, at its own URL.

OpenAPM is published under the **Apache License 2.0**.

The compatibility guarantee in [Section 9.1](#91-spec-versioning) starts
with this version: within major version 1, a later 1.y version preserves
every behavior this version specifies, except as Section 9.1 states.

This version is the cut of OpenAPM v0.1 and the amendments adopted for
1.0.0 under the versioning decision on issue #6299
(https://github.com/microsoft/apm/issues/6299#issuecomment-7837485795). Before
1.0.0, amendments were adopted by the editor under that recorded decision,
without a Section 9.3 panel or comment period.
[Appendix D](#appendix-d-revision-history) lists the changes since v0.1.

**Conformance statement.** The CONFORMANCE statement published with the APM
CLI attests the OpenAPM v0.1 profile. Retargeting it to OpenAPM 1.0.0 is
tracked for a 1.0.1 release; until then, nothing in this document or the
CLI release certifies the APM CLI against OpenAPM 1.0.0.

Editors track feedback in `microsoft/apm`. Amendments land in the
[editor's draft](/apm/specs/openapm-editors-draft/) and are published only
in a later version, per [Section 9.3](#93-amendment-process).

## Abstract

OpenAPM defines the on-disk file formats, dependency-resolution semantics,
primitive type system, deployment matrix, and governance policy format used
by the Agent Package Manager (APM). A conforming producer authors an
`apm.yml` manifest; a conforming consumer resolves the declared
dependencies, writes an `apm.lock.yaml` lockfile, and deploys primitives
to the directories the targets matrix specifies; a conforming governance
implementation evaluates an `apm-policy.yml` policy against the install
plan before any byte is written to disk. The wire contract between
consumers and registry servers is **not normative in this version** and
is reserved for a later version (see [Appendix B](#appendix-b-registry-http-api-reserved-for-a-later-version)).

## Table of Contents

1. [Introduction](#1-introduction)
2. [Conventions](#2-conventions)
3. [Terminology](#3-terminology)
4. [Manifest format (apm.yml)](#4-manifest-format-apmyml)
5. [Lockfile format (apm.lock.yaml)](#5-lockfile-format-apmlockyaml)
6. [Policy format (apm-policy.yml)](#6-policy-format-apm-policyyml)
7. [Dependency resolution](#7-dependency-resolution)
8. [Primitive type system and target matrix](#8-primitive-type-system-and-target-matrix)
9. [Versioning and amendment process](#9-versioning-and-amendment-process)
10. [Security considerations](#10-security-considerations)
11. [Conformance](#11-conformance)
12. [Conformance test methodology](#12-conformance-test-methodology)
13. [Appendix A: Normative JSON Schemas (inline)](#appendix-a-normative-json-schemas-inline)
14. [Appendix B: Registry HTTP API (reserved for a later version)](#appendix-b-registry-http-api-reserved-for-a-later-version)
15. [Appendix C: Index of normative statements](#appendix-c-index-of-normative-statements)
16. [Appendix D: Revision history](#appendix-d-revision-history)
17. [Appendix E: Editorial reconciliation notes](#appendix-e-editorial-reconciliation-notes)
18. [Appendix F: Experimental (outside the guarantee)](#appendix-f-experimental-outside-the-guarantee)

---

## 1. Introduction

### 1.1 Goals and non-goals

**Goals.**

- Define an interoperable on-disk format (`apm.yml`, `apm.lock.yaml`,
  `apm-policy.yml`) that any conformant tool can read and write.
- Specify dependency resolution semantics precisely enough that two
  independent implementations produce equivalent lockfiles from the
  same manifest and remote state.
- Specify a target-matrix contract (detection signals and deploy
  directories) so consumers can pin deploy paths against the spec
  rather than against a single implementation.
- Specify a governance policy format that lets organisations gate
  installs without forking the consumer toolchain.

**Non-goals (1.0.0).**

- The registry HTTP wire contract. The companion document
  [registry-http-api.md](../../reference/registry-http-api/) is
  **informational** in 1.0.0 and is reserved for normative inclusion
  in a later version once independent server implementations exist.
- The on-disk format of any third-party plugin distribution channel
  (such as the Claude-Code plugin marketplace). The OPTIONAL
  `marketplace:` block in the manifest is normative as **input**;
  the generated `marketplace.json` artifact is governed externally
  and tracked additively.
- The runtime API of any harness or IDE. OpenAPM describes what is
  written to disk and where; it does not describe what a harness
  reads from that disk.
- Account, billing, identity, or audit-log semantics for hosted
  registries.
- Publisher identity, signature verification, and attestation
  envelopes are out of scope for OpenAPM 1.0.0 and reserved for a later version.
  See [Section 10.12](#1012-publisher-provenance-and-attestations-reserved-for-a-later-version).
- Reproducible-build determinism of registry archives
  (mtime/uid/gid normalisation, tar member ordering beyond
  filesystem-natural order) is out of scope for OpenAPM 1.0.0 and
  reserved for a later version.
- Version withdrawal (yank, deprecate, supersede) for published
  versions is out of scope for OpenAPM 1.0.0 and reserved for a later version.
  See [Section 7.9](#79-version-withdrawal-reserved-for-a-later-version).
- Workspace / monorepo composition (shared lockfile across sibling
  packages, intra-workspace resolve-to-local, workspace publish) is
  out of scope for OpenAPM 1.0.0 and reserved for a later version; current
  monorepo usage is supported via local-path dependencies per
  [Section 4.3.5](#435-local-path-dependencies). See
  [Section 4.8](#48-workspaces-reserved-for-a-later-version).
- The 1.0.0 consumer-side integrity model is self-sufficient against
  a non-conforming registry (hash-verify-before-extract,
  re-verify-on-frozen); residual gaps (availability,
  version-immutability, publisher identity) are closed normatively
  in a later version.

### 1.2 Relationship to existing APM reference documentation

The reference pages under `docs/src/content/docs/reference/` are
**non-normative companions** to this specification:

| Companion page                                                                       | Role                              |
|--------------------------------------------------------------------------------------|-----------------------------------|
| [`manifest-schema.md`](../../reference/manifest-schema/)                              | Field reference and examples for [Section 4](#4-manifest-format-apmyml). |
| [`lockfile-spec.md`](../../reference/lockfile-spec/)                                  | Lifecycle table and examples for [Section 5](#5-lockfile-format-apmlockyaml). |
| [`policy-schema.md`](../../reference/policy-schema/)                                  | Field reference and examples for [Section 6](#6-policy-format-apm-policyyml). |
| [`primitive-types.md`](../../reference/primitive-types/)                              | Conceptual model for [Section 8](#8-primitive-type-system-and-target-matrix). |
| [`package-types.md`](../../reference/package-types/)                                  | Producer-side layout decision tree for [Section 8](#8-primitive-type-system-and-target-matrix). |
| [`targets-matrix.md`](../../reference/targets-matrix/)                                | Per-target support matrix; informational supplement to [Section 8](#8-primitive-type-system-and-target-matrix). |
| [`registry-http-api.md`](../../reference/registry-http-api/)                          | Reserved; a later version normative surface, 1.0.0 informational only. |

Where a companion describes behaviour, this specification binds it.
Where a companion and this specification disagree, **this specification
wins**. Editorial notes in this document call out reconciliations
between the companion corpus and the implementation.

### 1.3 Document conventions

- OpenAPM 1.0.0 carries **158 normative statements (152 MUST, 6 SHOULD)** indexed in
  [Appendix C](#appendix-c-index-of-normative-statements).
- All on-disk files defined by this specification are **YAML 1.2**
  parsed under the safe subset defined in
  [req-mf-020](#req-mf-020). A complete YAML safe-subset profile
  (anchor/alias handling, tag whitelist, octal-coercion treatment)
  is reserved for a later version.
- Field names are `snake_case` unless they mirror an external
  contract (such as `tagPattern` in the OPTIONAL marketplace block).
- All examples in this document are ASCII-only. Implementations
  encountering non-ASCII bytes in OpenAPM files MUST treat them as
  UTF-8 and either preserve them on round-trip or reject them at
  parse time with a diagnostic. Unicode normalisation (NFC), IDNA
  for hosts, bidi-safe rendering, and locale-of-diagnostics are
  out of scope for 1.0.0 and reserved for a later version (see
  [Section 1.4](#14-terminology-preliminaries)).
- "Implementation" means any program that produces, consumes, or
  evaluates an OpenAPM file. A given implementation MAY claim more
  than one conformance class.

### 1.4 Terminology preliminaries

OpenAPM 1.0.0 distinguishes two host-related concepts that earlier
drafts conflated:

- **Implementation-default host** -- the host an implementation uses
  when the manifest omits `default_host:` (see
  [Section 4.2.4](#424-default_host)). This is an implementation
  choice, not a spec mandate; the reference APM CLI's
  implementation-default host is `github.com`.
- **Wire-format host** -- the host literal that appears in a
  dependency identifier or lockfile entry. Canonical normalisation
  (see [req-mf-009](#req-mf-009)) strips the project's
  `default_host:` only.

**Internationalization considerations (reserved for a later version).** 1.0.0
does not normatively specify IDNA normalisation for hosts, Unicode
normalisation form (NFC) for package or owner names, bidi-safe
rendering of identifiers, or diagnostic locale. a later version will close
this gap. 1.0.0 implementations SHOULD compare names byte-for-byte
after the canonical normalisation defined in
[req-mf-009](#req-mf-009).

---

## 2. Conventions

The key words "**MUST**", "**MUST NOT**", "**REQUIRED**", "**SHALL**",
"**SHALL NOT**", "**SHOULD**", "**SHOULD NOT**", "**RECOMMENDED**",
"**MAY**", and "**OPTIONAL**" in this document are to be interpreted
as described in BCP 14
([RFC 2119](https://datatracker.ietf.org/doc/html/rfc2119),
[RFC 8174](https://datatracker.ietf.org/doc/html/rfc8174)) when, and
only when, they appear in all capitals.

Lowercase variants of these words ("must", "should", and so on) carry
no normative weight and are descriptive prose.

Every normative statement in this document carries a stable identifier
of the form `req-<group>-<NNN>` (for example `req-mf-001`) anchored
directly above the statement. These identifiers are stable across
errata; a renumbering requires a major version bump as defined in
[Section 9.1](#91-spec-versioning).

Conformance classes are defined normatively in
[Section 11.1](#111-conformance-classes-normative); the four roles are
**Producer**, **Consumer**, **Registry** (one MUST applies in
1.0.0; the wire contract remains reserved), and **Governance**.
An implementation MUST declare which conformance class(es) it
claims when asserting OpenAPM conformance (see
[Section 11.2](#112-how-to-claim-conformance)).

---

## 3. Terminology

This section defines the terms used throughout this document. Where a
term has a separate normative definition (for example "primitive
type"), the definition section is cross-linked.

| Term | Definition |
|---|---|
| **Manifest** | The `apm.yml` file for one package or installation scope. Defined in [Section 4](#4-manifest-format-apmyml). |
| **Lockfile** | The `apm.lock.yaml` file recording one installation scope's resolved state. Defined in [Section 5](#5-lockfile-format-apmlockyaml). |
| **Installation scope** | The isolated manifest, lockfile, and target-configuration boundary for an install. A project scope is rooted at the consumer project. A user scope is independent of any project root and uses an implementation-defined user location disclosed by the consumer's conformance statement. |
| **Policy** | An `apm-policy.yml` file evaluated by a Governance implementation. Defined in [Section 6](#6-policy-format-apm-policyyml). |
| **Package** | A unit identified by a manifest (`apm.yml`) or by a recognised package layout (see [Section 8.1](#81-primitive-types)). |
| **Primitive** | A typed unit of agent configuration (instruction, prompt, agent, skill, command, hook, or mcp server). Defined in [Section 8.1](#81-primitive-types). |
| **Target** | A named runtime harness (for example `copilot`, `claude`, `cursor`). Defined in [Section 8.4](#84-target-detection-signals-normative). |
| **Deploy directory** | The on-disk root under which a target's primitives are placed by `apm install`. Defined in [Section 8.5](#85-deploy-directory-contract-normative). |
| **Source-declared capability restriction** | An agent-primitive field whose documented purpose is to narrow the tools, actions, or resources the converted agent may invoke (for example, a `tools` allowlist). |
| **Direct dependency** | A dependency declared in the consumer's own `apm.yml`. |
| **Transitive dependency** | A dependency declared in the `apm.yml` of a resolved package, not in the consumer's own `apm.yml`. |
| **Virtual package** | A dependency targeting a subdirectory or file within a repository rather than the whole repository. Defined in [Section 4.3.3](#433-virtual-packages). |
| **Registry** | A remote service that serves package archives over HTTP. The wire contract is reserved for a later version. |
| **git-semver** | A dependency form whose `ref:` is a semver range matched against remote git tags. Defined in [Section 7.3](#73-git-semver-resolution). |
| **Constraint** | The version selector recorded for a dependency (a semver range, a literal tag, a branch name, a commit SHA, or `None`). |
| **Drift** | A divergence between the lockfile and either the manifest (declaration drift) or the deployed files on disk (integrity drift). |
| **Self-entry** | The synthesized lockfile entry that accounts for primitives the project itself contributes. Defined in [Section 5.3](#53-self-entry-semantics). |
| **Frozen install** | An install operation that refuses to write or rewrite the lockfile, fails on any missing package pin or MCP declaration mismatch, and gates validation before any lockfile, target-configuration, deployment, or cache write. Defined in [Section 5.5](#55-drift-and-integrity-model). |
| **Host class** | The equivalence set of network hosts that share a single credential scope (see [Section 10.3](#103-token-leakage-across-hosts)). Two hosts are in the same class **iff** their registrable domain (the eTLD+1 per the Public Suffix List) is identical, OR they are explicitly aliased via `registries.<name>.aliases:` (see [Section 4.2.3](#423-registries)). For example, `github.contoso.com` shares a host class with `contoso.com`, not with `github.com`. Implementation-specific operator overrides to this default assignment are governed by [req-sc-013](#req-sc-013). |
| **Configuration signal** | Any manifest declaration or implementation-specific operator setting that binds a hostname to a host class. Defined in [req-sc-013](#req-sc-013). |
| **Implementation-default host** | The host an implementation uses when the manifest omits `default_host:`. The choice is implementation-defined; see [Section 1.4](#14-terminology-preliminaries). |
| **Wire-format host** | The host literal as it appears in a dependency identifier or lockfile entry after canonical normalisation. |
| **Hash envelope** | A digest serialised as `<algo>:<hex>` (for example `sha256:abcd...`). See [req-lk-016](#req-lk-016). |
| **Conformance class** | One of the four roles defined in [Section 11.1](#111-conformance-classes-normative). |
| **Conformant** | Satisfies all MUST-level requirements for a claimed conformance class. |
| **Conforming file** | An OpenAPM file that parses without error under the rules of [Sections 4](#4-manifest-format-apmyml)-[6](#6-policy-format-apm-policyyml). |

---

## 4. Manifest format (apm.yml)

### 4.1 Document structure and required fields

The project-scope manifest is a single YAML 1.2 document located at the
project root, filename `apm.yml`. A user-scope manifest, when supported,
uses the user location declared under [req-tg-014](#req-tg-014).

<a id="req-mf-001"></a>
**[req-mf-001]** A conforming **producer** implementation MUST emit a
manifest whose top-level document node is a YAML 1.2 mapping. A
conforming **consumer** implementation MUST reject any manifest whose
top-level node is not a mapping, with a diagnostic naming the file.

<a id="req-mf-002"></a>
**[req-mf-002]** A conforming **producer** implementation MUST include
a top-level field `name` whose value is a non-empty string.

<a id="req-mf-003"></a>
**[req-mf-003]** A conforming **producer** implementation MUST include
a top-level field `version` whose value is a string.

<a id="req-mf-004"></a>
**[req-mf-004]** A conforming **producer** implementation SHOULD emit
a `version` value matching the official semver 2.0.0 reference
regular expression (semver 2.0.0 Section 9):

```
^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$
```

A conforming **consumer** SHOULD emit a non-blocking diagnostic
when `version` does not match this pattern. Numeric-looking version
strings MUST be quoted in YAML to prevent integer/float coercion.

<a id="req-mf-006"></a>
**[req-mf-006]** A conforming **consumer** implementation MUST
preserve unknown top-level keys when rewriting the manifest, so that
manifests authored against a later revision of this specification
round-trip through an older consumer without data loss.

<a id="req-mf-020"></a>
**[req-mf-020]** A conforming **consumer** implementation MUST parse
manifest, lockfile, and policy documents under the YAML safe
subset: (a) scalars are strings unless explicitly typed via the
canonical YAML 1.2 tags `!!int`, `!!float`, or `!!bool`; (b)
`&anchor` / `*alias` constructs MUST be rejected with a diagnostic;
(c) custom (non-`!!`) tags MUST be rejected; (d) YAML 1.1 octal
coercion (`0NN` interpreted as base-8) MUST NOT be applied. The
complete safe-subset profile is reserved for a later version; 1.0.0 implementations
MUST at minimum enforce clauses (a)-(d).

<a id="req-ext-001"></a>
**[req-ext-001]** A conforming **consumer** implementation MUST
treat any mapping key matching the pattern `x-[a-z][a-z0-9-]*` at
any nesting level of a manifest, lockfile, or policy document as a
**vendor-extension key**. Vendor-extension keys MUST be ignored
during semantic interpretation, MUST NOT cause parse-time errors,
and MUST be preserved byte-equivalent on round-trip. The same rule
applies to vendor-extension keys inside `dependencies.apm[]`,
`dependencies.mcp[]`, lockfile per-entry mappings, and policy
sub-blocks. See [Section 4.6.2](#462-vendor-extensions).

<a id="req-ext-002"></a>
**[req-ext-002]** This specification and all future revisions of
OpenAPM MUST NOT define normative keys beginning with the prefix
`x-`. The namespace is reserved exclusively for vendor extensions.

A minimal conforming manifest:

```yaml
name: my-project
version: 1.0.0
```

### 4.2 Field reference

The manifest top-level fields are:

| Field           | Required | Type                                                                                          |
|-----------------|----------|-----------------------------------------------------------------------------------------------|
| `name`          | yes      | string                                                                                        |
| `version`       | yes      | string (semver 2.0.0 per [req-mf-004](#req-mf-004))                                           |
| `description`   | no       | string                                                                                        |
| `author`        | no       | string                                                                                        |
| `license`       | no       | string (SPDX identifier RECOMMENDED)                                                          |
| `default_host`  | no       | string; see [Section 4.2.4](#424-default_host) and [req-mf-019](#req-mf-019)                  |
| `target`        | no       | string, list of strings, or null; deprecated in favor of `targets` by amendment 0.1.61 (adopted 2026-11-19; see [Appendix D](#appendix-d-revision-history)) and removed no earlier than OpenAPM 2.0.0 (amendment 0.1.99; see [Section 4.2.1](#421-target)); mutually exclusive with `targets` (see [req-tg-008](#req-tg-008)) |
| `targets`       | no       | string or list of lowercase canonical identifiers, the alias `vscode` (deprecated by amendment 0.1.61, adopted 2026-11-19; denotes `copilot`), or `all`; an empty list declares no team harness in a project manifest and adds no package-side restriction in a dependency (see [req-mf-030](#req-mf-030)); mutually exclusive with `target` (see [Section 4.2.1](#421-target) and [req-tg-008](#req-tg-008)) |
| `type`          | no       | string (advisory, see [Section 4.2.2](#422-type-advisory))                                    |
| `scripts`       | no       | mapping `string -> string`                                                                    |
| `includes`      | no       | literal `auto` or list of paths                                                               |
| `registries`    | no       | mapping; see [Section 4.2.3](#423-registries)                                                 |
| `dependencies`  | no       | mapping with OPTIONAL keys `apm`, `mcp`, `conflict_resolution`                                |
| `devDependencies` | no     | mapping with OPTIONAL keys `apm`, `mcp`                                                       |
| `compilation`   | no       | mapping                                                                                       |
| `policy`        | no       | mapping; consumer-side policy hooks                                                           |
| `marketplace`   | no       | mapping; producer authoring block, see [Section 4.7](#47-marketplace-authoring-block-normative-input) |
| `marketplaces`  | no       | list; root project marketplace map, see [Section 4.2.5](#425-marketplaces) |
| `x-<name>`      | no       | vendor extension, see [Section 4.6.2](#462-vendor-extensions)                                 |

#### 4.2.1 `target`

The canonical set of `target` identifiers registered by this
specification at 1.0.0 is:

```
copilot, claude, cursor, codex, gemini, antigravity, opencode, windsurf, kiro, grok-build, pi, agent-skills, hermes, grok-bot, all
```

> **Note (non-normative).** `kiro`, `grok-build` and `pi` joined this set
> in OpenAPM 1.0.0 (amendment 0.1.87; see [Appendix D](#appendix-d-revision-history)). The
> OpenAPM Target Registry companion lists detection predicates for them,
> so they are auto-detectable targets and members of `all`; the
> explicit-only set below is unchanged. Identifiers the companion lists
> outside this block, such as the MCP-only `intellij` and the
> experimental-flag gated targets, are not spec-registered and are not
> members of `all`; the `intellij` MCP runtime discovery signal is not a
> detection predicate in the sense used below. A stable target the
> companion adds joins this set only through an amendment to this
> section.

The legacy alias `agents` MAY appear under `target:` in input manifests; when the manifest is rewritten it MUST be normalised to `copilot`, and it is not admitted under `targets:`. The legacy alias `vscode` is deprecated: it MAY appear under `target:` and under `targets:` wherever a target identifier is accepted, including dependency-entry `targets` subsets and user-scope manifests; it denotes the `copilot` target with no MCP configuration destination of its own; and a conforming consumer MUST treat it exactly as `copilot`, including in target selection, in the [req-tg-008](#req-tg-008) effective target intersection, in the MCP configuration destination, and in recorded lockfile state. A consumer that writes a lock entry MUST record `copilot`, never `vscode`, in `target_subset` and `subset_pairings`; a consumer that reads a lock entry recording `vscode` MUST read it as `copilot`, dropping any resulting duplicate and restoring the canonical sort order, before the [req-rs-018](#req-rs-018) consistency and frozen-replay comparisons, so a recorded `vscode` alone is not a selection change. When normalising `agents` or `vscode`, an implementation that rewrites a manifest MUST replace the alias in place with `copilot` and drop any resulting duplicate, keeping the first occurrence. A consumer may emit a deprecation warning for `vscode` during the [Section 9.5](#95-migration-windows-for-consumers) window, typically for manifests the user authors, and may omit it for dependency manifests; the warning does not affect target selection. Singular `target:` is likewise deprecated in favor of `targets:`. The [Section 9.5](#95-migration-windows-for-consumers) migration window for both deprecations started on 2026-11-19, when amendment 0.1.61 was adopted. Singular `target:` is deprecated in OpenAPM 1.0.0, and a 1.0.0 consumer reads it as this section states; it is removed no earlier than OpenAPM 2.0.0, and not before the later of 2027-02-17 (90 days after the Section 9.5 window opened) and 90 days after OpenAPM 1.0.0 is published. The removal lands as its own amendment in the removing release. No removal is scheduled for `vscode`: its window stays open until a later revision removes it, subject to the Section 9.5 minimum of 90 days. (Amendment 0.1.61, adopted 2026-11-19; amendment 0.1.99, adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

> **Note (non-normative).** The manifest alias `agents` under `target:` is unchanged in 1.0.0. Command-line target flags are outside this specification; an implementation may retire a command-line alias such as `--target agents` without affecting manifests.

> **Note (non-normative).** Per-target MCP configuration destinations are published in the OpenAPM Target Registry v0.1 companion. At this revision `copilot` (and therefore `vscode`) writes project MCP servers to the workspace-root `.mcp.json`, the same project file the `claude` target writes. Earlier companion revisions listed `.github/mcp.json` for `copilot` and `.vscode/mcp.json` for `vscode`. Because the file is shared, [req-mf-026](#req-mf-026) applies to every write to it whichever target selected the server, and entry ownership is per file under [req-mf-027](#req-mf-027): deactivating one target does not remove entries that another active target still selects. A consumer that wrote entries to a retired destination is expected to remove only the entries it can show it wrote, in the sense of req-mf-026, and to report the rest.

The internal fallback value `minimal` MUST NOT be set explicitly in a
manifest; it is reserved for the auto-detection fallback described in
[Section 8.4](#84-target-detection-signals-normative). In an
auto-detect context, `minimal` denotes the no-target-detected profile
that emits `AGENTS.md` only; `all` denotes the union of every
registered **auto-detectable** target (see
[Section 8.4](#84-target-detection-signals-normative)). A target is
**auto-detectable** when the OpenAPM Target Registry publishes at
least one detection predicate for it; a target registered without a
detection predicate is **explicit-only** and MUST be selected
explicitly. At 1.0.0 the explicit-only targets are `agent-skills`,
`antigravity`, `hermes`, and `grok-bot`, so `all` excludes them.

Concrete per-target detection signals and deploy roots are documented
in the non-normative companion **"OpenAPM Target Registry v0.1"**
(see [Section 8](#8-primitive-type-system-and-target-matrix)); the
companion holds the table contents and is amended additively, except
where an Appendix D row announces a change to an existing entry (as
amendment 0.1.61 does for the `copilot` project MCP
configuration destination); this specification binds the schema only.

<a id="req-mf-005"></a>
**[req-mf-005]** A conforming **producer** implementation MUST reject
any value of `target` (or any element of a `target` list) that is not
either: (a) a member of the canonical set or a recognised alias; OR
(b) a vendor-extension identifier matching
`x-[a-z][a-z0-9-]*-[a-z][a-z0-9-]*` (the
`x-<vendor>-<name>` form). The diagnostic MUST name the offending
token.

<a id="req-tg-004"></a>
**[req-tg-004]** A conforming **consumer** implementation MUST accept
target identifiers matching `x-[a-z][a-z0-9-]*-[a-z][a-z0-9-]*` at
parse time and MUST route detection, deployment, and conformance
evaluation for such identifiers to a vendor-registered handler. In
the absence of a registered handler, the consumer MUST emit a
diagnostic naming the unsupported identifier and MUST NOT silently
ignore the entry. Vendors MAY register new targets without spec
amendment via this namespace.

<a id="req-mf-030"></a>
**[req-mf-030]** A conforming **consumer** implementation MUST accept an
empty list under `targets:` in a project manifest as a declared, empty
team target set: the team commits no harness files, and every harness is
the individual developer's own. For such a project the consumer MUST
meet clauses (a) to (f); clause (g) governs user scope. (a) It MUST NOT
read the empty list as an omitted field: it MUST NOT select a team
target from auto-detection, from the expansion of `all`, or from the
`minimal` fallback ([req-tg-001](#req-tg-001)); a manifest with neither
`targets:` nor `target:` keeps its omitted-field meaning, and a null
`targets:` value stays invalid under [req-tg-008](#req-tg-008). (b) A
lockfile it writes MUST NOT add a deployed harness output record that
the prior lockfile does not hold, and MUST omit such a field when it
would be empty ([req-lk-011](#req-lk-011)); dependency resolution and
integrity state are recorded as for any other project. Deployed harness
output is every lockfile field that records a deployed file or a
deployed root: at this revision `deployed_files`,
`local_deployed_files`, `deployed_file_hashes`,
`local_deployed_file_hashes` and `native_plugin`; `mcp_servers`,
`mcp_configs`, `target_subset` and every other field are resolution and
integrity state. (c) It MUST preserve unchanged a deployed harness
output record the prior lockfile holds (a path with its hash entry, a
`native_plugin` mapping byte for byte) as one whose governing target it
cannot determine under [req-lk-020](#req-lk-020), and MUST treat a
consumer-owned merge-based hook entry or ownership record that a prior
install wrote for a team target as indeterminate under
[req-lk-021](#req-lk-021). It MUST NOT deploy, restore or natively
activate anything, or write a [req-na-004](#req-na-004) enable value, as
team output because a prior lockfile records it, and MUST NOT delete or
modify the file of a preserved record except under clause (d) or, when
the owning dependency itself is removed, under
[req-lk-024](#req-lk-024). (d) The conforming migration of preserved
records is an explicit, user-invoked operation that removes the last
declared team target or, for a manifest that already declares the empty
list, the team targets the lockfile still records. That operation MUST
leave the empty list declared; MUST delete a team output file only when
the evidence of [req-lk-024](#req-lk-024), never a lockfile hash alone,
shows that the bytes on disk are the ones the consumer deployed; MUST
keep every other such file and name each kept file once with its manual
resolution; MUST apply [req-lk-021](#req-lk-021) to the merge-based hook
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
plugin at project scope under
[Section 8.5.11](#8511-native-plugin-activation-profile): it MUST NOT
deploy a plugin root under the project profile root, generate or change
the project marketplace file, or write a project-scope activation entry,
except removal under clause (d) or [req-lk-024](#req-lk-024).
Notwithstanding [req-na-004](#req-na-004), a `native_plugin` record that
clause (c) preserves adds nothing to the set of plugins activated at
project scope, the next lockfile requires nothing because of it, and the
consumer removes the plugin root, marketplace entry and activation
entries that it names only under clause (d) or req-lk-024. A plugin's
content for a harness the developer selects is personal output under
clause (e). For a schema-bearing Agent Plugins v1 dependency,
[req-tg-011](#req-tg-011) governs that output: the consumer registers the
dependency under [req-tg-013](#req-tg-013) only where the registration
writes solely to paths that clause (e) admits, and otherwise skips its
deployment with the req-tg-011 diagnostic. (g) In a user-scope manifest,
the consumer MUST reject an empty `targets:` list before any write, with
a diagnostic naming the declaration. The consumer-owned content of the
project-root `AGENTS.md` (the whole file when the consumer generated it,
otherwise the section between its start and end markers) is
harness-neutral team content, not deployed harness output: under the
empty list, a compile the developer does not restrict to a harness (no
`--target`) MUST write it to the project root as team content, and
clauses (b) and (e) do not apply to it, while every harness-native file
stays personal output under clause (e). (Amendments 0.1.89 and 0.1.105,
adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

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

> **Compatibility note (non-normative).** Before amendment 0.1.89,
> [req-tg-008](#req-tg-008) required a consumer to reject an empty
> `targets:` list, and consumers built to that text (APM releases before
> the one that ships this amendment) refuse such a manifest before any
> write. The refusal fails closed, so an older consumer never mistakes an
> empty team for auto-detection, but it cannot install the project. A
> project that declares `targets: []` is expected to state the minimum
> consumer version it needs where its contributors read install
> instructions, and a consumer that refuses a manifest shape that a later
> revision admits is expected to name the upgrade in its diagnostic. The
> same refusal applies when a dependency package declares `targets: []`:
> an older consumer refuses every project that depends on it. Because an
> empty list in a dependency adds no package-side restriction, a package
> meant to install on older consumers omits the field, which has the same
> effect. Omitting the field also restores its omitted-field meaning,
> auto-detection included, for the package's own repository, so a
> package that also declares no team harness for its own contributors
> cannot do both until those contributors run a consumer that admits the
> empty list.

> **Editorial note.** Editorial reconciliation between the canonical
> set above and the legacy aliases is consolidated in
> [Appendix E](#appendix-e-editorial-reconciliation-notes).

#### 4.2.2 `type` (advisory)

The `type` field MAY take one of the values `instructions`, `skill`,
`hybrid`, or `prompts`. Its semantic content is **advisory** in 1.0.0:
package behaviour is driven by the on-disk layout recognised in
[Section 8.1](#81-primitive-types), not by this field. Future
revisions MAY assign behavioural meaning; conformant consumers MUST
NOT reject a manifest solely on the basis of the `type` field's value
when that value is one of the four listed above. Editorial
reconciliation with the companion is in
[Appendix E](#appendix-e-editorial-reconciliation-notes).

#### 4.2.3 `registries`

The `registries` block MAY declare REST-based registries the project
consumes. The block is OPTIONAL; absence of the block means
git-resolution-only.

<a id="req-mf-014"></a>
**[req-mf-014]** A conforming **producer** implementation MUST ensure
that every `registries.<name>.url` value begins with `https://` or
`http://`. Other URL schemes MUST be rejected at parse time.

<a id="req-mf-015"></a>
**[req-mf-015]** A conforming **producer** implementation MUST reject
unknown keys inside any `registries.<name>` entry at parse time,
**except** for vendor-extension keys matching `x-[a-z][a-z0-9-]*`
(see [req-ext-001](#req-ext-001)). This constraint is a typo guard
and prevents silent acceptance of mistyped keys.

<a id="req-sc-006"></a>
**[req-sc-006]** A conforming **consumer** implementation MUST treat
any `registries.<name>.url` that uses the `http://` scheme as a
parse-time error **unless** one of the following is true: (a) the
entry sets `insecure: true` explicitly; OR (b) the host is the
loopback address (`127.0.0.0/8`, `::1`) or an RFC 1918 private
address (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`). The
diagnostic MUST name the offending registry.

Optional fields on a `registries.<name>` mapping:

| Field      | Type      | Notes                                                                 |
|------------|-----------|-----------------------------------------------------------------------|
| `url`      | string    | REQUIRED; scheme constrained by [req-mf-014](#req-mf-014).            |
| `insecure` | boolean   | When `true`, allows `http://`. See [req-sc-006](#req-sc-006).         |
| `aliases`  | string[]  | Additional host names that share this registry's host class. See [Section 10.3](#103-token-leakage-across-hosts). |

Example:

```yaml
registries:
  internal:
    url: https://artifactory.example.com/artifactory/api/skills/internal
    aliases:
      - mirror.example.com
  default: internal
```

#### 4.2.4 `default_host`

The OPTIONAL `default_host:` top-level field selects the host that
canonical normalisation strips from shorthand dependency identifiers
(see [Section 4.3.4](#434-canonical-normalisation-writer-requirements)).
When omitted, the consumer uses its implementation-default host;
this specification does not mandate `github.com` or any other value
for the implementation-default.

<a id="req-mf-019"></a>
**[req-mf-019]** A conforming **consumer** implementation that
encounters a `default_host:` value MUST treat that value as the only
host stripped by canonical normalisation per
[req-mf-009](#req-mf-009). When the manifest omits `default_host:`,
the consumer MAY apply its implementation-default host but MUST
document that choice in its conformance statement (see
[Section 11.2](#112-how-to-claim-conformance)). A consumer MUST NOT
strip any host other than the one selected by `default_host:` or the
declared implementation-default.

#### 4.2.5 `marketplaces`

The OPTIONAL top-level `marketplaces:` list binds the marketplace names
that a project's marketplace references (object entries with `name`
and `marketplace` keys) resolve through. Each entry is a mapping with a
REQUIRED `name` (ASCII letters, digits, `.`, `_` and `-`), a REQUIRED
`source` (a catalog location: a Git repository URL or shorthand, a
direct catalog URL, or a local path) and an OPTIONAL `ref`. Marketplace
references remain non-normative in 1.0.0 (see
[Section 7.1](#71-reference-kinds)); the requirements below apply to a
consumer that resolves them.

```yaml
marketplaces:
  - name: contoso
    source: https://github.com/contoso/agent-marketplace
    ref: main
dependencies:
  apm:
    - { name: security-review, marketplace: contoso }
```

<a id="req-mf-028"></a>
**[req-mf-028]** A conforming **consumer** implementation that resolves
marketplace references MUST accept a `marketplaces:` list in the root
project manifest and MUST: (a) reject, with a diagnostic naming the
manifest and the entry index, an entry that is not a mapping, lacks
`name` or `source`, carries an unknown key, or repeats a `name`
(compared case-insensitively); (b) while resolving that project, resolve
a reference whose marketplace name the list declares through the
declared entry, never through a same-named catalog registered in user
or machine configuration; (c) treat declared names as local to the
manifest and record, for every marketplace reference it resolves from a
remote catalog, the catalog origin (not the name) and the resolved
commit in the lockfile; and (d) never persist a declared entry to any
user-level or machine-level marketplace registry.

<a id="req-mf-029"></a>
**[req-mf-029]** A conforming **consumer** implementation that resolves
marketplace references MUST refuse to install a dependency whose own
manifest declares `marketplaces:`, with a diagnostic naming the
dependency. When the root project manifest declares `marketplaces:`,
the consumer MUST also fail resolution of a transitive marketplace
reference whose marketplace name the root list does not declare, with a
diagnostic naming that marketplace and the root manifest entry to add.

> **Note (non-normative).** A declared catalog is reviewed intent of the
> same kind as a committed Git URL; declaring it grants no trust beyond
> the consumer's policy. The reference implementation offers an
> organization policy allow-list for declared catalog origins; that
> policy key is implementation-defined in 1.0.0.

### 4.3 Dependencies block (apm + mcp)

The OPTIONAL `dependencies` block has two OPTIONAL list-valued keys:
`apm` for agent primitive packages, and `mcp` for MCP servers.
Implementations MAY encounter unknown sibling keys (such as future
dependency kinds) and MUST preserve them on rewrite per
[req-mf-006](#req-mf-006).

#### 4.3.1 String form

Each `dependencies.apm` entry MAY be a string conforming to the
following grammar (RFC 5234 ABNF):

```
dependency       = url-form / shorthand-form / local-path-form

url-form         = url-scheme clone-url
url-scheme       = "https://" / "http://" / "ssh://git@" / "git@"
clone-url        = host [ ":" port ] "/" owner "/" repo
                   [ "/" virtual-path ] [ "#" ref ]

shorthand-form   = [ host "/" ] owner "/" repo
                   [ "/" virtual-path ] [ "#" ref ]

local-path-form  = local-prefix path-tail
local-prefix     = "./" / "../" / "/" / "~/" / ".\" / "..\" / "~\"
path-tail        = 1*pchar

host             = 1*( ALPHA / DIGIT / "-" / "." )
port             = 1*DIGIT       ; range 1-65535
owner            = 1*( ALPHA / DIGIT / "-" / "_" )
repo             = 1*( ALPHA / DIGIT / "-" / "_" / "." )
virtual-path     = segment *( "/" segment )
segment          = 1*( ALPHA / DIGIT / "-" / "_" / "." )
ref              = 1*VCHAR
pchar            = ALPHA / DIGIT / "/" / "\" / ":" / "." / "-" / "_" / "~"
```

`clone-url` MAY include a `:port` segment on `https://`, `http://`,
and `ssh://git@` forms. `local-path-form` paths beginning with a
backslash-prefixed `local-prefix` are normalised to POSIX form on
read; see [Section 4.3.4](#434-canonical-normalisation-writer-requirements).

ABNF productions are interpreted per RFC 5234. `ALPHA`, `DIGIT`, and
`VCHAR` are the core rules from RFC 5234 Appendix B.1.

<a id="req-mf-007"></a>
**[req-mf-007]** A conforming **consumer** implementation MUST parse
string-form `dependencies.apm` entries per the grammar above.
Implementations MUST reject any string that does not satisfy one of
the three productions, with a diagnostic identifying the offending
entry.

#### 4.3.2 Object form

An object-form entry uses one of two identity keys, `git:` or `id:`,
and MUST NOT use both on the same entry.

| Field    | Required                                | Notes                                                                 |
|----------|-----------------------------------------|-----------------------------------------------------------------------|
| `git`    | yes for git-sourced; mutually excl. `id`| Clone URL or shorthand. Special value `parent` defined below.         |
| `id`     | yes for registry-sourced; mutually excl. `git` | `<owner>/<repo>` registry identity.                            |
| `registry` | no                                    | Registry name; defaults to project default if omitted.                |
| `version`| yes (registry form)                     | Opaque version selector; semver range when registry publishes semver. |
| `ref`    | no                                      | Branch, tag, semver range, or commit SHA (git form).                  |
| `path`   | no / yes (local form)                   | Subpath within repo, or local filesystem path.                        |
| `alias`  | no                                      | Local install-directory override; see [req-mf-025](#req-mf-025).        |
| `skills` | no                                      | Skill-subset selection for dependencies that expose selectable skills (see [Section 8.1](#81-primitive-types)); merged across edges per [req-rs-018](#req-rs-018). |

<a id="req-mf-025"></a>
**[req-mf-025]** A conforming **consumer** implementation that supports
dependency aliases MUST validate a supplied alias, after trimming surrounding
whitespace, as a non-empty string containing only ASCII letters, digits,
periods, underscores, and hyphens, excluding the reserved names `.` and `..`.
It MUST reject an invalid alias with a diagnostic identifying the alias.
Names such as `.safe`, `safe.`, `foo..bar`, and `my-skill.v2` remain valid.
The alias selects a directory directly below `apm_modules`; before using
that destination, the consumer MUST reject a path that resolves, including
through symlinks, to `apm_modules` itself or outside it.

An alias changes placement, not repository identity, source path, or revision.
The validated, trimmed token, preserving ASCII case and periods, is the
canonical alias used for placement and lock emission. Trimming is permitted
canonicalization under [req-cf-001](#req-cf-001); subsequent round trips preserve
the canonical token. The lock-entry schema describes canonical writer output;
readers trim input before validation.
Consumers MUST preserve the resolved dependency reference's canonical alias in its lock entry and
restore it for subsequent materialization, replay, and removal. Lock readers
MUST apply the same alias validation. An absent alias retains the existing
unaliased layout; consumers MUST NOT infer an alias from package inventory
such as `name`. Local source references, including `../sibling`, retain
their declaring source anchor independently of alias placement. This
requirement does not expand source-path permissions; repository-relative
references in remote packages remain bounded by the authenticated clone root.

Alias support follows the optional-feature disclosure in
[Section 11.2](#112-how-to-claim-conformance). Older readers may preserve
the unknown `alias` field without implementing its placement semantics;
field preservation alone does not establish alias lifecycle support.

<a id="req-mf-011"></a>
**[req-mf-011]** A conforming **consumer** implementation MUST reject
any object-form entry that sets both `id:` and `git:` on the same
entry. The diagnostic MUST name the entry and the conflicting keys.

<a id="req-mf-022"></a>
**[req-mf-022]** A conforming **consumer** implementation that applies
a non-empty `skills:` subset to a dependency that exposes selectable
skills (see [Section 8.1](#81-primitive-types)) and deploys zero skills
from that dependency because no selected name matches an available
skill MUST emit a default-visible diagnostic before the install
operation returns. The diagnostic MUST identify the dependency, the
requested skill names, and the available skill names (or state that
none are available). The consumer MUST fail the install operation with
a nonzero status and MUST preserve previously deployed skill files and
their ownership records for that dependency. It MUST NOT interpret an
unsatisfied selection as an intentional request to remove those files.

<a id="req-mf-010"></a>
**[req-mf-010]** A conforming **consumer** implementation MUST treat
the literal sentinel `git: parent` as valid **only** inside a
transitively resolved package whose clone coordinates are known to
the resolver. The resolver MUST expand `parent` to the parent
package's `host`, `repo_url`, and resolved `ref`, with `virtual_path`
taken from `path`. The literal `parent` MUST NOT appear in the
lockfile as durable identity (`repo_url` or `source`).

<a id="req-mf-024"></a>
**[req-mf-024]** A conforming **consumer** implementation MUST NOT
silently rewrite an existing `id:`-form (registry-sourced) manifest
entry into a `git:`-form entry when persisting a subsequent CLI-driven
manifest update (e.g. an additive `--skill` pin) for the same
dependency identity. When a CLI-parsed reference is ambiguous about
its source (git vs. registry) but an existing manifest entry for the
same identity already resolves to the `registry` source, the
implementation MUST honor the existing entry's source when
serializing the updated entry. If an update would otherwise replace a
registry-sourced entry with a non-registry-shaped entry, the
implementation MUST reject the update with a diagnostic naming the
identity, rather than silently converting it.

#### 4.3.3 Virtual packages

A dependency MAY target a subdirectory or a file within a repository
rather than the whole repository.

<a id="req-mf-008"></a>
**[req-mf-008]** A conforming **consumer** implementation MUST
classify virtual packages by **file extension only** and MUST NOT
infer kind from path segments. A `virtual_path` ending in
`.prompt.md`, `.instructions.md`, or `.agent.md` is a
file; any other path is a subdirectory. On-disk shape of a
subdirectory virtual package is resolved by probing for `apm.yml`
first.

#### 4.3.4 Canonical normalisation (writer requirements)

<a id="req-mf-009"></a>
**[req-mf-009]** A conforming **consumer** implementation MUST
normalise dependency entries to canonical form when rewriting the
manifest. The canonical form strips **only** the host that matches
the project's `default_host:` value (per
[req-mf-019](#req-mf-019)) or, if `default_host:` is omitted, the
consumer's declared implementation-default host. SCP-style git
URLs (`git@host:owner/repo.git`) and `https://` URLs targeting the
selected default host MUST be normalised to the shorthand form
`owner/repo`. Non-default hosts MUST retain their FQDN. A consumer
MUST NOT hard-code stripping of any specific host literal; the
selection is configured per project.

#### 4.3.5 Local-path dependencies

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

- **Local package**: a dependency that [Section 7.1](#71-reference-kinds) classifies as local,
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

<a id="req-mf-016"></a>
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
  [req-mf-028](#req-mf-028), or the consumer's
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
  ([req-mf-025](#req-mf-025)) separates them.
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
  [req-rs-001](#req-rs-001) order. A frozen
  install MUST recompute each entry's anchor from its `local_path` and
  the source directory of its `declaring_parent` (or the root manifest
  directory when that field is absent), and MUST fail closed, naming the
  entry, when the anchor cannot be recomputed or differs from the
  recorded `anchored_local_path`. A lock entry written before OpenAPM
  1.0.0 that lacks both fields MUST NOT fail a frozen install for
  their absence alone. `anchored_local_path` MUST be relative to the
  project root when the source directory and the project root lie in one
  repository, or when neither lies in a repository and their nearest
  common ancestor is neither a filesystem or drive root nor the user's
  home directory or one of its ancestors. Otherwise it MAY be the
  absolute path, and the consumer MUST disclose each absolute anchored
  path in install output.

Note (informative): this section defines no workspace semantics;
[Section 4.8](#48-workspaces-reserved-for-a-later-version) remains reserved, and
[req-mf-021](#req-mf-021) still applies.

(Amendment 0.1.93, adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

#### 4.3.6 MCP dependencies

The OPTIONAL `dependencies.mcp` list declares MCP servers. Each entry
is either a registry string or an object. Object-form fields are
defined in [`manifest-schema.md` Section 4.2](../../reference/manifest-schema/#42-dependenciesmcp--listmcpdependency).

<a id="req-mf-012"></a>
**[req-mf-012]** A conforming **consumer** implementation MUST reject
any self-defined MCP server entry (one where `registry: false`) that:
(a) omits `transport`; (b) sets `transport: stdio` but omits
`command`; (c) sets `transport` to `http`, `sse`, or `streamable-http`
but omits `url`. When `transport: stdio` is in effect, the `command`
value MUST be a single binary path with no embedded whitespace
**unless** the entry also supplies an `args` key (including an
explicit empty list); a path containing spaces without an `args`
sibling MUST be rejected at parse time.

### 4.4 devDependencies

The OPTIONAL `devDependencies` block has the same structure as
`dependencies`. Entries declared under `devDependencies` are
installed locally but excluded from packed plugin bundles produced
by the producer toolchain.

### 4.5 Variable references in MCP env/headers and runtime arguments

Values inside `mcp[].env` and `mcp[].headers` MAY contain three
placeholder syntaxes:

| Syntax            | Source                | Resolution                                                              |
|-------------------|-----------------------|-------------------------------------------------------------------------|
| `${VAR}`          | host environment      | Normalised to `${env:VAR}` for native interpolation (`{env:VAR}` for OpenCode; kept as `${VAR}` in project-scoped Claude Code configuration, see [req-mf-026](#req-mf-026)); resolved at install for others. |
| `${env:VAR}`      | host environment      | Translated to `{env:VAR}` for OpenCode and to `${VAR}` in project-scoped Claude Code configuration; passed through where natively supported; resolved at install otherwise. |
| `${input:<id>}`   | interactive prompt    | Native where supported; otherwise the placeholder MUST NOT be silently rendered as literal text. |

GitHub Actions templates (`${{ ... }}`) MUST be left untouched.

> **Note (non-normative).** `<VAR>` (a name in angle brackets) is not an OpenAPM placeholder syntax. A manifest that relies on it for `env` or `headers` values is not portable; write `${VAR}` instead.

<a id="req-mf-013"></a>
**[req-mf-013]** A conforming **consumer** implementation MUST
resolve `${VAR}`, `${env:VAR}`, and `${input:<id>}` placeholders per
the dispatch matrix above and MUST NOT emit a generated config file
in which an unsupported placeholder is silently passed through as
literal text. When an unsupported placeholder is encountered for the
active target, the consumer MUST emit a diagnostic and MAY refuse to
write the generated config.

Registry OCI/Docker package `runtime_arguments` and `package_arguments`
entries MAY contain bare `{name}` templates in their `value` or `default`
fields. An entry's `variables` map declares metadata for variable names
across the package; `isSecret: true` marks a name secret. This syntax is
distinct from the `${...}` env/header forms above.

<a id="req-mf-023"></a>
**[req-mf-023]** A conforming **consumer** implementation that renders
a registry OCI/Docker MCP package to VS Code configuration MUST apply a
resolved non-secret variable value to every `{name}` occurrence across
the package's runtime and package arguments, including an occurrence
whose argument does not repeat the variable metadata. Secret
classification is package-scoped: once any entry declares a name with
`isSecret: true`, the consumer MUST use the VS Code secret input
reference for every occurrence of that name rather than write the
resolved secret value into generated configuration bytes. The consumer
MUST NOT write a literal unresolved `{name}` template to generated VS
Code configuration; when a required runtime-argument variable cannot
be resolved, it MUST emit a diagnostic and MAY decline that package's
target configuration.

<a id="req-mf-026"></a>
**[req-mf-026]** A conforming **consumer** implementation that writes
an MCP server to a project-scoped Claude Code `.mcp.json` MUST write
each `${VAR}` or `${env:VAR}` reference that the rendered server
places in `command`, `args`, `env`, `url` or `headers` as the native
`${VAR}` reference, and MUST NOT write the variable's resolved value
there. Static values and `${VAR:-default}` references MUST be written
as declared. When an existing entry for the same server holds values
where the rendered server has references, the consumer MUST replace
that entry only if it can show that it wrote it: the entry matches the
native write hash the consumer recorded for it, or expanding the
declared references from the current environment reproduces it
exactly. Otherwise the consumer MUST leave the entry unchanged, MUST
end the install with a non-zero result, and MUST emit a diagnostic
naming the affected fields. Diagnostics about these references MUST
name variables and fields only, never their values. User-scoped Claude
Code configuration is outside this requirement.

<a id="req-mf-027"></a>
**[req-mf-027]** When two or more targets write project-scoped MCP
servers to the same configuration file (for example, at this revision
the Target Registry v0.1 companion lists the workspace-root `.mcp.json`
for both `claude` and `copilot`), a conforming **consumer**
implementation attributes each entry it wrote in that
file to the file, not only to the target that selected the server:

- (a) It MUST treat an entry it recorded as written for one of those
  targets as its own, not as a foreign entry, when another of those
  targets selects the same server, and MUST apply to that entry the
  checks it applies to its own entries, including
  [req-mf-026](#req-mf-026).
- (b) When it stops selecting a server for one of those targets, for
  example because that target is deactivated, it MUST NOT remove the
  entry while another active target that writes the same file still
  selects the server, and it MUST treat the entry as owned for that
  remaining target from then on, retaining a native write hash
  recorded for the entry where one exists.
- (c) When no active target that writes the file selects the server,
  the consumer MAY remove the entry, subject to its other ownership
  rules, including [req-mf-026](#req-mf-026).

Entries the consumer did not write, user-scoped MCP configuration, and
targets whose project MCP configuration files are distinct are outside
[req-mf-027](#req-mf-027).

### 4.6 Manifest extension surfaces

#### 4.6.1 `policy` (consumer-side controls)

The OPTIONAL `policy` block records consumer-side controls for
governance integration (such as a pinned hash of the leaf
`apm-policy.yml`). Its sub-fields are documented in the companion
page and are enforced normatively in [Section 6](#6-policy-format-apm-policyyml).
The manifest `policy:` block pins the **discovered** policy bytes
by hash, defending against MITM or registry-side rewrite between
discovery and evaluation; see [Section 6.1](#61-loading-and-discovery).

<a id="req-mf-018"></a>
**[req-mf-018]** A conforming **consumer** implementation MUST accept
only `sha256`, `sha384`, or `sha512` as the value of
`policy.hash_algorithm`. Values of `md5`, `sha1`, or any other
algorithm MUST be rejected at parse time. When `policy.hash` is set
and `policy.hash_algorithm` is omitted, the algorithm MUST be
inferred from the `<algo>:` prefix of the digest value. The
algorithm allow-list applies to the digest of the discovered policy
bytes, not to a recursive hash of the manifest field itself.

#### 4.6.2 Vendor extensions

OpenAPM reserves the key prefix `x-` (lowercase ASCII) for
vendor-defined extensions at every mapping level of every document
this specification defines: manifest top-level, every nested
mapping within `dependencies`, `devDependencies`, `registries`,
`policy`, `compilation`, `marketplace`; lockfile top-level and
per-entry mappings (see [Section 5.2](#52-per-entry-fields)); and
policy top-level and every nested mapping (see
[Section 6](#6-policy-format-apm-policyyml)).

Key shape is `x-[a-z][a-z0-9-]*`. Vendors SHOULD further namespace
their keys as `x-<vendor>-<name>` (for example
`x-acme-telemetry`) to avoid collision between independent vendors.

[req-ext-001](#req-ext-001), [req-ext-002](#req-ext-002), and
[req-ext-003](#req-ext-003) govern reader and writer behaviour for
this namespace. Round-trip preservation is the load-bearing
guarantee: a manifest authored with `x-acme-telemetry:` MUST
survive a `read -> mutate -> write` cycle through any conforming
consumer byte-equivalent, even if the consumer ascribes no
semantics to the key.

<a id="req-ext-003"></a>
**[req-ext-003]** A conforming **consumer** implementation MUST
treat every top-level manifest key whose name matches `x-[a-z][a-z0-9-]*`
as a vendor extension, as defined by [req-ext-001](#req-ext-001). The consumer MUST preserve
each such key and its value on the parsed package in declaration
order, MUST NOT validate or interpret the value, and MUST NOT
fail parse because of it. When the consumer records a dependency
resolved from that manifest, it MUST copy those keys onto that
dependency's lockfile entry under the optional `extensions`
mapping, preserving declaration order, and MUST omit
`extensions` when the mapping is empty so an entry that declares
no extensions stays byte-identical to one written without the
field. YAML mapping key order is normative for this field: the
serialized `extensions` mapping follows the source declaration order.
For any other top-level key it does not recognise, the consumer
MUST produce a non-failing warning naming that key and MUST NOT
fail parse or install solely because that key is unknown. This warning
does not waive independent validation, policy, or security failures.
This warning does not relax
[req-mf-006](#req-mf-006): a writer that rewrites the manifest
MUST still preserve unknown top-level keys. Recorded extension
values are not a trust anchor and MUST NOT change
`lockfile_version`.

### 4.7 Marketplace authoring block (normative input)

The OPTIONAL `marketplace` block declares the producer's marketplace
authoring metadata. The on-disk shape of the `marketplace.json`
artifact that a producer toolchain emits from this block is
**outside the scope** of this specification; the input format defined
here is normative.

<a id="req-mf-017"></a>
**[req-mf-017]** A conforming **producer** implementation MUST
validate every `marketplace.packages[].source` value against the
following rules and MUST reject any entry that fails them at parse
time: (a) `..` path segments are refused; (b) URL forms with
userinfo (`user@host`), ports, or query strings are refused;
(c) URL schemes other than `https://` are refused for remote
sources; (d) local sources MUST begin with `./`.

### 4.8 Workspaces (reserved for a later version)

Workspace / monorepo composition (shared lockfile across sibling
packages, intra-workspace resolve-to-local, workspace publish) is
**out of scope for 1.0.0 and reserved for a later version**. Current monorepo
usage is fully supported in 1.0.0 via local-path dependencies per
[Section 4.3.5](#435-local-path-dependencies). A later version
surface will reserve a top-level `workspaces:` glob list, declare
the root `apm.yml` lockfile as single source of truth, and
normatively pin intra-workspace deps to local paths.

<a id="req-mf-021"></a>
**[req-mf-021]** In 1.0.0, a conforming **producer** MUST NOT
declare a top-level `workspaces:` key in `apm.yml`. A conforming
**consumer** encountering a top-level `workspaces:` key in a 1.0.0
manifest MUST emit a non-blocking diagnostic naming the key as
reserved for a later version and MUST NOT attach any semantics to its value.
The diagnostic MUST NOT fail install.

### 4.8.1 Root source replacements (Experimental, outside the guarantee)

> **Experimental.** This section and [req-rpl-001](#req-rpl-001) to
> [req-rpl-004](#req-rpl-004) (amendment 0.1.54) are adopted outside the
> compatibility guarantee; see
> [Appendix F](#appendix-f-experimental-outside-the-guarantee). A consumer
> that does not provide this capability keeps its current behavior.

This is an opt-in capability for issue #3180, not workspace
composition or a change to the reserved `workspaces:` key. Consumers not
providing this capability acquire no new mandatory feature.

The manifest selector is
`https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json`.
The following obligations apply to consumers providing this capability.

<a id="req-rpl-001"></a>
**[req-rpl-001]** A conforming **consumer** providing root source
replacements MUST require the explicit manifest selector above before
accepting a `replace:` key, and MUST validate its list of rules and bind
them as follows:

- Each rule has exactly `for` and `with`. `for` contains a nonempty
  explicit-host Git locator and optional package-directory `path`.
  `with` is either a nonempty local `path`, or an explicit Git locator
  with a required nonempty `ref` and optional package-directory `path`.
  Unknown fields, shorthand Git locators, embedded refs, query strings,
  HTTP credentials and single-primitive selectors are rejected.
  HTTPS, SSH and SCP-style Git locators are supported; an original HTTP
  selector can redirect to a secure source, but an HTTP selected source
  is rejected.
- Match the original (normalized host, port, repository, package subpath)
  exactly, using the existing dependency-coordinate normalization.
  Ref, alias and display name are not selector dimensions. Duplicate
  normalized selectors are rejected. Local, registry, marketplace and
  parent-inheritance references do not match.
- Apply the root table once to every original edge, including direct,
  transitive and diamond requests, before graph deduplication and
  immutable-source admission. A selected source does not trigger another
  replacement. Dependency-owned rules do not redirect the consumer.
  Incompatible original identities sharing an existing materialization
  slot, and logical or physical dependency cycles, are refused rather
  than resolved by arbitrary winner selection.

<a id="req-rpl-002"></a>
**[req-rpl-002]** A conforming **consumer** providing this capability MUST
keep original identity as graph, lock-entry and materialization ownership,
including alias, skill and target selections and every incoming request,
while using the selected source for transport, authentication, ref
resolution, cache acquisition, content scanning, integrity and policy
evaluation. Replacement MUST NOT grant executable consent or bypass
existing security checks. Policy matching, including the effective host
under [req-pl-018](#req-pl-018) clause (g), evaluates the selected package,
not the original package.
Original ref constraints are provenance, not constraints on the fully
substituted source; immutable obligations introduced by the selected
source's own dependencies still apply.

Relative selected local paths are anchored to the root manifest directory,
including intentional siblings; explicit absolute and home-relative paths
retain their normal local-path meaning. Nested local dependencies resolve
relative to their selected parent's source. Missing selected content MUST NOT
fall back upstream. Install and update MUST use the selected source; update
MUST retain an explicit fork SHA and refresh a mutable fork ref. Removing a
rule returns that identity upstream on the next non-frozen resolution.
Audit MUST verify selected-source evidence without repair; outdated MUST query
the selected fork and reports a local replacement as not remotely
comparable. Dry-run MUST remain read-only and may return its existing
successful but explicitly incomplete preview for unavailable metadata.
Uninstall MUST use surviving selected-source manifests, preserve shared
dependencies, and refuse destructive cleanup if reachability is incomplete.

<a id="req-rpl-003"></a>
**[req-rpl-003]** A conforming **consumer** providing this capability MUST
write `lockfile_version: "3"` when a root replacement table
is present, including `replace: []`, and record its complete normalized
table as top-level `replacements`, including dormant rules. The written
table MUST preserve manifest declaration order. Each matched
Git-owned entry retains its original coordinates and records
`replacement: {source: ..., requests: [...]}`. A matched entry MUST NOT
carry entry-level `source` or `local_path`; `replacement.source` is its
sole selected-source record. `source` has the selected
`with` shape. Each nonempty incoming-request record contains `parent`,
`ref`, `skills`, `targets`, `dev` and `alias`; nullable fields and explicit
empty selections remain distinguishable. Parent values are exact original
lock keys. Existing resolved-commit/tag and content-hash fields describe
selected bytes; a local replacement has no fabricated Git commit.
Git-fork content retains the existing [req-lk-015](#req-lk-015) integrity
obligation over selected bytes; this proposal does not claim to discharge
any implementation's existing conformance debt. Local `content_hash`
retains the documented implementation-specific tree convention under the
a later version canonical-tree reservation; [req-rpl-004](#req-rpl-004) requires a
trustworthy baseline using that convention, not a newly invented algorithm.
Malformed evidence, evidence inconsistent with the recorded table, or a
matched entry missing its evidence is rejected on read.

The capability does not reinterpret version `"1"` or `"2"`. Without a
replacement table, their existing rules apply; removal of the table
permits returning from `"3"` to `"2"`, not a downgrade from `"2"` to `"1"`.
Unknown-version refusal remains governed by [req-lk-004](#req-lk-004).
Neither an additive field nor this proposal can retrofit support into an
older client. Tested v0.25.0, v0.32.0 and v0.33.0 refuse this candidate;
v0.24.1 can ignore replacement intent and is unsafe for these manifests
and lockfiles. No universal minimum-safe-version claim follows.

<a id="req-rpl-004"></a>
**[req-rpl-004]** A conforming **consumer** providing this capability MUST
compare the complete normalized manifest and locked replacement tables
before a frozen install mutates state, including dormant rules and the
distinction between absent and explicitly empty tables. A changed table
is refused. For reachable selected local sources and their local
dependencies, frozen verification requires trustworthy locked content
evidence and current source bytes under the existing local-content
verification contract; missing baseline, missing source and changed content
are refused without lock, deployment or cache mutation. Comparison uses
the normalized set of rules, not serialization order. Equivalent locator
spelling does not create a table change when canonical normalization
produces the same rule. This extends [req-lk-006](#req-lk-006); it does
not permit frozen resolution to accept changed replacement intent.

### 4.9 Conformance requirements (manifest)

This section's normative statements are:

- Producer: [req-mf-001](#req-mf-001), [req-mf-002](#req-mf-002),
  [req-mf-003](#req-mf-003), [req-mf-005](#req-mf-005),
  [req-mf-014](#req-mf-014), [req-mf-015](#req-mf-015),
  [req-mf-017](#req-mf-017), [req-mf-021](#req-mf-021).
- Producer (SHOULD): [req-mf-004](#req-mf-004).
- Consumer: [req-mf-006](#req-mf-006), [req-mf-007](#req-mf-007),
  [req-mf-008](#req-mf-008), [req-mf-009](#req-mf-009),
  [req-mf-010](#req-mf-010), [req-mf-011](#req-mf-011),
  [req-mf-012](#req-mf-012), [req-mf-013](#req-mf-013),
  [req-mf-016](#req-mf-016), [req-mf-018](#req-mf-018),
  [req-mf-019](#req-mf-019), [req-mf-020](#req-mf-020),
  [req-mf-021](#req-mf-021), [req-mf-022](#req-mf-022),
  [req-mf-023](#req-mf-023), [req-mf-024](#req-mf-024),
  [req-mf-025](#req-mf-025), [req-mf-026](#req-mf-026),
  [req-mf-027](#req-mf-027), [req-mf-028](#req-mf-028),
  [req-mf-029](#req-mf-029), [req-mf-030](#req-mf-030),
  [req-ext-001](#req-ext-001),
  [req-ext-002](#req-ext-002),
  [req-ext-003](#req-ext-003),
  [req-tg-004](#req-tg-004), [req-sc-006](#req-sc-006).
- Consumer (conditional on providing the Experimental root-source-replacement
  capability, [Appendix F](#appendix-f-experimental-outside-the-guarantee)): [req-rpl-001](#req-rpl-001), [req-rpl-002](#req-rpl-002),
  [req-rpl-003](#req-rpl-003), [req-rpl-004](#req-rpl-004).

---

## 5. Lockfile format (apm.lock.yaml)

### 5.1 Top-level structure

The project-scope lockfile is a single YAML 1.2 document at the project
root, filename `apm.lock.yaml`. A user-scope lockfile, when supported,
uses the user location declared under [req-tg-014](#req-tg-014). A
lockfile records the pinned resolved state of every dependency the
consumer has resolved from the manifest, plus the set of files the
consumer itself contributes (the self-entry).

<a id="req-lk-001"></a>
**[req-lk-001]** A conforming **consumer** implementation MUST emit a
lockfile whose top-level document node is a YAML 1.2 mapping with at
minimum the keys `lockfile_version` (string) and `dependencies`
(list). Additional top-level keys defined by this specification are
`generated_at`, `apm_version`, `mcp_servers`, `mcp_configs`,
`local_deployed_files`, `local_deployed_file_hashes`, and
`attestations` (the last reserved for a later version per
[Section 10.12](#1012-publisher-provenance-and-attestations-reserved-for-a-later-version)).
Vendor-extension top-level keys (`x-*`) are permitted per
[req-ext-001](#req-ext-001).

Example (informative, minimal):

```yaml
lockfile_version: "1"
apm_version: "0.6.4"
dependencies:
  - repo_url: github.com/octocat/example
    resolved_commit: "7f3c9a4d2e1b8c7f0a9e6d5c4b3a2918f7e6d5c4"
    resolved_ref: v1.2.0
    content_hash: "sha256:a1b2c3d4e5f60718293a4b5c6d7e8f90112233445566778899aabbccddeeff00"
    depth: 1
    deployed_files:
      - .github/instructions/example.instructions.md
```

### 5.2 Per-entry fields

Each element of `dependencies` describes one resolved package. The
following fields are recognised by this specification; producers and
consumers MUST emit only fields whose values are set and MUST preserve
unknown fields on round-trip. Field availability is **monotonic** in
`lockfile_version`: a field defined here is valid in both `"1"` and
`"2"`. The `"v2 only"` annotation used in earlier drafts is removed
(see [req-lk-002](#req-lk-002)).

| Field                     | Notes                                                                           |
|---------------------------|---------------------------------------------------------------------------------|
| `repo_url`                | Canonical repo identity. REQUIRED for git-sourced entries. Cache isolation additionally follows [req-rs-016](#req-rs-016). |
| `materialization_repo_url` | Optional source-cased repository identifier following the same host/owner/repo-path grammar as `repo_url`, used to reconstruct materialization and generated-link paths. See [req-lk-022](#req-lk-022). |
| `alias`                   | Optional validated install-directory override, independent of source identity and inventory `name`. See [req-mf-025](#req-mf-025). |
| `host`                    | FQDN when not inferable from `repo_url`.                                        |
| `port`                    | Non-standard port. Validated to `1..65535` on read.                             |
| `registry_prefix`         | Path prefix when resolved via registry proxy.                                   |
| `resolved_ref`            | User-supplied ref (branch, tag, SHA).                                           |
| `resolved_commit`         | Exact 40-character lowercase hexadecimal commit SHA-1.                          |
| `tree_sha256`             | Reserved for a later version: hash envelope over the canonical git tree ([Section 5.6.4](#564-git-source-tree-integrity-hash)). Not the 1.0.0 integrity anchor; see `content_hash`. |
| `version`                 | Registry entries carry the registry-resolved selector for reinstall; git/local entries MAY carry a dependency-`apm.yml`-derived inventory value per [req-lk-019](#req-lk-019). |
| `virtual_path`            | Subpath inside repo for virtual packages.                                       |
| `is_virtual`              | Boolean.                                                                        |
| `depth`                   | Tree depth (0 = self, 1 = direct, >1 = transitive).                             |
| `resolved_by`             | `repo_url` of the parent that pulled this transitive dep.                       |
| `package_type`            | One of `apm_package`, `skill_bundle`, etc.                                      |
| `skill_subset`            | Selected skill names for dependencies that expose selectable skills (see [Section 8.1](#81-primitive-types)); the union over all declaring edges per [req-rs-018](#req-rs-018). |
| `target_subset`           | Consumer-side per-dependency target subset; the union over all declaring edges per [req-rs-018](#req-rs-018). |
| `subset_pairings`         | Optional exact per-target skill selection, present only when `skill_subset` x `target_subset` would over-select. See [req-rs-018](#req-rs-018). |
| `skill_paths`             | Optional map from each deployed skill name to the package-relative folder that holds its `SKILL.md`, present only when the discovered skills differ from the legacy lookup. See [req-lk-025](#req-lk-025). |
| `deployed_files`          | Project-relative paths the consumer wrote for this entry.                       |
| `deployed_file_hashes`    | `path -> <algo>:<hex>` for the files in `deployed_files`.                       |
| `source`                  | `local` for path deps, `registry` for registry deps; absent for git.            |
| `resolved_url`            | Registry archive download URL (advisory; see [req-rs-009](#req-rs-009)).        |
| `resolved_hash`           | Hash envelope (`sha256:<hex>`) of the registry archive bytes. Trust anchor.     |
| `local_path`              | Path as declared, relative to its source anchor; see [req-mf-016](#req-mf-016) (h). |
| `declaring_parent`        | Optional lock key of the local package that declared this local entry; present if and only if a local package declared it, and when several did, the first in [req-rs-001](#req-rs-001) order. See [req-mf-016](#req-mf-016) (h). (Amendment 0.1.93.) |
| `anchored_local_path`     | Optional anchor of record: the entry's identity under [req-mf-016](#req-mf-016) (h), relative to the consumer project root except where (h) permits an absolute path. (Amendment 0.1.93.) |
| `content_hash`            | Hash envelope (`sha256:<hex>`) of a package's tree; its byte stream follows `lockfile_version` per [req-lk-016](#req-lk-016). REQUIRED for git-sourced entries as their integrity anchor ([req-lk-015](#req-lk-015)). |
| `is_dev`                  | True when declared under `devDependencies`.                                     |
| `constraint`              | git-semver discriminator: the original semver range from the manifest (verbatim). |
| `resolved_tag`            | git-semver selected tag, or advisory tag provenance for a full-SHA git-literal update under [req-rs-017](#req-rs-017). |
| `resolved_at`             | git-semver: ISO 8601 UTC timestamp; advisory (see [Section 7.3](#73-git-semver-resolution)). |
| `name`                    | Self-asserted display/inventory name; non-identity (see [req-lk-019](#req-lk-019)). |
| `extensions`              | Optional mapping of top-level keys matching `x-[a-z][a-z0-9-]*` from the dependency manifest, in declaration order. Omitted when empty. Values are not interpreted (see [req-ext-003](#req-ext-003)). Manifest-origin metadata, distinct from per-entry `x-<name>` keys. |
| `native_plugin`           | Optional mapping, present only when the consumer natively activated this entry's plugin under [Section 8.5.11](#8511-native-plugin-activation-profile): `name` (declared plugin name), `root` (deployed plugin root as a POSIX path relative to the deploy root of its scope, the project root or the user home at user scope: `.agents/plugins/<name>`), `fingerprint` (the [req-na-002](#req-na-002) root digest, without the executable-bit byte at project scope, a `sha256:<hex-lowercase>` envelope per [req-lk-016](#req-lk-016); not the [req-na-005](#req-na-005) approval digest, and not itself an approval), and `marketplace` (`{name, path}`: the binding its activation entries were declared under, which a later run reads as the previous binding under [req-na-004](#req-na-004)). Informative: install, including a frozen install (`--frozen` or equivalent), records it only after the lockfile gates pass and then reconciles settings from it; a restore redeploys only bytes whose root digest equals `fingerprint`; audit recomputes the root digest on the materialized source and on the deployed root without writing (see [req-na-002](#req-na-002), [req-na-005](#req-na-005) and [Section 5.5](#55-drift-and-integrity-model)). A consumer MAY record beside it `native_declared`, the targets whose settings held its `true` enable value when the lock was written, to tell its own [req-na-004](#req-na-004) values from user edits; it is advisory and not trust-bearing: it is not an approval and has no identity, replay or ownership role. (Amendments 0.1.65, 0.1.66 and 0.1.74.) |
| `attestations`            | Reserved for a later version (publisher provenance).                                       |
| `x-<name>`                | Vendor extension (per [req-ext-001](#req-ext-001)).                             |

<a id="req-lk-003"></a>
**[req-lk-003]** A conforming **consumer** implementation MUST record
both `repo_url` and `resolved_commit` for every git-sourced
dependency entry. For every registry-sourced dependency entry the
consumer MUST instead record `resolved_url` and `resolved_hash`
(in addition to `repo_url`, which carries package identity).
When the manifest reference is a full 40-character commit SHA, a
conformance audit MUST treat a different lockfile `resolved_commit` as
a consistency failure. The `resolved_commit` rule holds on every Git
host. When the manifest reference is not a full 40-character commit SHA
and the consumer cannot resolve it to a commit by any route it uses (for
example a host commit-resolution API, the origin's ref listing, or the
fetched source), the consumer MUST exit non-zero with a message naming
the dependency and MUST NOT rewrite the lockfile. A commit taken from a
ref listing for a tag MUST be the tag's peeled commit. A git-sourced
entry that the consumer's own configuration routes through a registry
proxy, so that the consumer contacts no Git origin for it, is exempt
from recording `resolved_commit` and from this failure rule; such an
entry records `registry_prefix`, and its `content_hash` (req-lk-015)
remains its integrity anchor. When a host commit-resolution API is rate
limited, a consumer that falls back to the origin's ref listing MUST
send that listing only to the dependency's own Git origin host (the host
whose commit-resolution API was rate limited; an API endpoint derived
from that host counts as the same host), and MUST NOT obtain or present
a credential because of the rate limit; it MAY present the credential
the rate-limited request already carried, and MAY obtain one only after
the listing itself receives an authentication challenge (req-sc-013).
Diagnostics are redacted per req-sc-007.

<a id="req-lk-011"></a>
**[req-lk-011]** A conforming **consumer** implementation MUST omit
fields whose values are unset (no `null` placeholders) and MUST
preserve fields it does not recognise when round-tripping a lockfile.
This includes vendor-extension keys per [req-ext-001](#req-ext-001).

<a id="req-lk-012"></a>
**[req-lk-012]** A conforming **consumer** implementation MUST
compute `deployed_file_hashes` and `local_deployed_file_hashes` as
SHA-256 hash envelopes (`sha256:<hex-lowercase>`) over the *canonical
content* of each deployed file. The canonical content is defined as
follows: if the file's bytes decode as UTF-8 and contain no NUL
(`0x00`) byte (a *text* file), the canonical content is those bytes
with every `\r\n` sequence replaced by `\n` (a lone `\r` is left
unchanged); otherwise (a *binary* file) the canonical content is the
raw bytes as written to disk. Directory entries (paths ending in `/`)
MUST NOT have a hash entry. The hash envelope `<algo>:<hex>` form
defined by [req-lk-016](#req-lk-016) applies uniformly.

The text-file line-ending normalization makes the recorded hash
*platform-invariant*: a file that git materializes with `\r\n` on a
`core.autocrlf=true` checkout and with `\n` on a POSIX checkout yields
one identical hash, so the record side (install) and the verify side
([req-lk-017](#req-lk-017), `apm audit`) agree across operating
systems (apm#1952). Preserving a lone `\r` is deliberate: only the
benign `\r\n` -> `\n` platform difference is made hash-invisible,
while a bare carriage return -- which a terminal or parser may treat
as an overwrite -- still changes the hash. This domain matches the
drift-replay normalizer, so the two integrity surfaces agree on what
constitutes a content change.

<a id="req-lk-013"></a>
**[req-lk-013]** A conforming **consumer** implementation MUST verify
the `resolved_hash` against the actual SHA-256 of the registry
archive bytes **before** extracting the archive to disk. On
mismatch, the install MUST fail closed with a diagnostic naming the
entry, the expected hash, and the actual hash, and MUST NOT extract
or partially extract the archive.

<a id="req-lk-014"></a>
**[req-lk-014]** A conforming **consumer** implementation MUST
preserve vendor-extension keys (`x-[a-z][a-z0-9-]*`) at every
mapping level of the lockfile -- top-level and per-entry -- on
round-trip. See [req-ext-001](#req-ext-001).

<a id="req-lk-019"></a>
**[req-lk-019]** A conforming **consumer** implementation MUST treat
the optional `name` field, and any dependency-`apm.yml`-derived
`version` value, as **self-asserted inventory metadata** only --
recorded to support human-readable listing and audit reporting,
never as a trust anchor. A consumer MUST preserve both fields on
round-trip per [req-lk-011](#req-lk-011), and MUST NOT derive any
identity or deduplication decision from them. For git/local entries,
a dependency-`apm.yml`-derived `version` MUST NOT drive frozen
replay; replay derives from `resolved_ref`, `resolved_commit`,
`resolved_tag`/`constraint`, and the recorded hash envelopes (see
[req-lk-003](#req-lk-003), [req-lk-008](#req-lk-008)). For registry
entries, the registry-resolved `version` MAY remain the exact
registry selection used for reinstall, but the integrity anchor is
the recorded `resolved_hash` required by [req-lk-013](#req-lk-013).
The presence of `name` or dependency-`apm.yml`-derived `version` is
additive and MUST NOT change `lockfile_version` (both are valid in
`"1"` and `"2"`).

<a id="req-lk-022"></a>
**[req-lk-022]** A conforming **consumer** implementation that
case-folds any component of a repository identifier (authority or
path) for identity comparison and retains a different source spelling
MUST record that spelling in the optional
`materialization_repo_url` field. The consumer MUST validate that
`materialization_repo_url`, under the same host-specific repository
normalization rule defined by [req-rs-016](#req-rs-016), identifies
the same package as `repo_url`; a mismatch MUST fail closed. It MUST
NOT use `materialization_repo_url` as an identity, deduplication,
cache, sort, or trust key, and its presence MUST NOT change
`lockfile_version`.

> **Note:** When `materialization_repo_url` is absent the consumer
> derives materialization paths from `repo_url` directly;
> absence is not an error.

When reconstructing a dependency, materializing it under
`apm_modules/`, or generating a relative link back to that
materialization, the consumer MUST prefer the retained source
spelling. Case-folding applies only to repository-identity path
components; an in-repository `virtual_path` and virtual-file leaf
remain case-sensitive. If exactly one existing package path differs
only in case-foldable repository components, the consumer MUST either
migrate it transactionally to the retained spelling or fail without
creating a duplicate. If multiple physical paths match one identity,
the consumer MUST fail closed without deleting any candidate path.

For this requirement, a transactional migration completes every
case-only rename before the retained path is used, journals each
completed rename, and restores the original spelling before returning
from any caught failure. A consumer MAY use a temporary sibling path
when its filesystem cannot apply a case-only rename directly; the
temporary path MUST remain inside the materialization root and MUST
NOT be treated as an installed package. This rollback contract does
not claim process-crash atomicity; an interrupted temporary path is
recovery state that a consumer MUST preserve for inspection rather
than delete without verification.

<a id="req-lk-020"></a>
**[req-lk-020]** When an install that is not frozen under
[req-lk-006](#req-lk-006) rewrites `deployed_files` or
`local_deployed_files` and the manifest declares a `target` field, a
conforming **consumer** implementation MUST preserve paths attributable
to (a) the current install targets, (b) another declared target, or
(c) an implementation-recognized target whose activation is outside
the manifest target field. A path is attributable to a target when its
top-level deploy root, Registry-documented filename pattern, or
target-specific URI scheme identifies that target; shared deploy roots
are partitioned by the filename patterns required by
[req-tg-002](#req-tg-002). It MUST remove a prior path attributable to
none of those targets. This reconciliation applies identically to
per-entry `deployed_files` and top-level `local_deployed_files`, and the
consumer MUST apply each preserve-or-remove decision to the
corresponding `deployed_file_hashes` or `local_deployed_file_hashes`
entry. If the manifest does not declare a `target` field, or the
consumer cannot determine which target governs a prior path, the
consumer MUST preserve that path and its corresponding hash entry
rather than remove it solely because it was not written by the current
install.
During orphan cleanup, the consumer MUST preserve any path freshly
deployed by an active dependency in the current install, even when the
same path is also recorded by a prior lockfile entry under a different
dependency identity.
A prior path that a target attribution would preserve, and that the
install neither deploys nor keeps in place of a deployment it declined,
MAY be removed from `deployed_files` or `local_deployed_files`, with its
hash entry, only when the evidence of
[req-lk-024](#req-lk-024) disproves that the consumer deployed it: the
consumer read its local deployment records without error and they hold
nothing for the path, the consumer produced the render of the locked
version of the owning dependency (of every owning dependency, when the
path has more than one) for the current install target the path is
attributable to and that render does not produce the path, and
the file at the path, when the entry records a content hash for it,
still matches that hash. A render covers only the current install
targets, so a path attributable only to another declared target or to
an implementation-recognized target outside the manifest target field
(clause (b) or (c) above) is not disproved, and the consumer MUST
preserve it and its hash entry. Inconclusive evidence (a record store that
exists but cannot be read or parsed, or a render the consumer could not
produce) and a file edited since its entry was written do not disprove
the path, and the consumer MUST preserve it and its hash entry. Removing
such a path never removes or modifies the file at it; the consumer MUST
name each removed path once with its manual resolution.
For a project manifest that declares an empty `targets:` list, prior
records are preserved and migrated under clauses (c) and (d) of
[req-mf-030](#req-mf-030). (Amendment 0.1.89, adopted in OpenAPM 1.0.0;
see [Appendix D](#appendix-d-revision-history).)

<a id="req-lk-021"></a>
**[req-lk-021]** When a non-frozen install, compile, or update
rewrites deployed state and the implementation maintains merge-based
hook configuration (a shared,
non-per-file configuration document for a target that supports the
`hooks` primitive type, together with an ownership record identifying
which entries the consumer itself wrote), a conforming **consumer**
implementation MUST apply the same preserve-or-remove decision defined
by [req-lk-020](#req-lk-020) to that merge-based hook configuration.
For a consumer-owned entry attributable to a specific dependency,
"current install targets" in clause (a) below means that dependency's
effective intersection under
[req-tg-008](#req-tg-008).
It MUST remove only the consumer-owned entries -- and any ownership
record left empty by that removal -- attributable to a target that is
not attributable to (a) the current install targets, (b) another
declared target, or (c) an implementation-recognized target whose
activation is outside the manifest target field. It MUST preserve
every entry that does not carry the consumer's own ownership
attribution, regardless of target, and every consumer-owned entry for
a target that remains attributable under (a)-(c).

A well-formed ownership attribution to a foreign or unresolvable owner
identity does not identify an entry as consumer-owned and MUST be
preserved. If the manifest does
not declare a `target` field, or the consumer cannot determine which
target governs a prior entry, the consumer MUST preserve that entry
and its ownership attribution, mirroring
[req-lk-020](#req-lk-020)'s indeterminate case.
If the merge-based hook configuration document is already absent for a
target while its ownership record remains, a conforming consumer MUST
still apply this requirement's preserve-or-remove decision to that
orphaned ownership record: after verifying the record is well-formed,
it MUST remove a record attributable to none of (a)-(c) above, and MUST
preserve a record attributable to a target that remains attributable
under (a)-(c). A consumer that encounters a merge-based hook
configuration document or ownership record that is malformed or
cannot be parsed MUST leave that document or record unmodified and
emit an actionable diagnostic naming the affected path, rather than
partially or silently repairing it. This requirement does not mandate
how ownership is recorded (inline marker vs. a separate ownership
record) or which merge-hook targets exist; it binds only the
preserve-or-remove decision once ownership is determinate.
For a project manifest that declares an empty `targets:` list, clause
(c) of [req-mf-030](#req-mf-030) treats merge-based hook state that a
prior install wrote for a team target as indeterminate, and clause (d)
retires it. (Amendment 0.1.89, adopted in OpenAPM 1.0.0;
see [Appendix D](#appendix-d-revision-history).)

<a id="req-lk-024"></a>
**[req-lk-024]** When a conforming **consumer** implementation deletes a
deployed file because the lockfile lists it (cleanup of paths a dependency
no longer deploys, of dependencies no longer declared, or of paths an
uninstall or prune removes), it MUST delete that file only when evidence
shows the consumer deployed the bytes currently on disk: either a local
deployment record, written by the consumer on this installation when it
wrote the file, whose content hash matches the file, or byte equality,
over the canonical content domain of [req-lk-012](#req-lk-012), with what
the locked version of the owning dependency renders for that path. Except
under the consent exception below, a lockfile content hash alone MUST NOT
authorize the deletion: it proves content, not that the consumer deployed
it. Without such evidence, or when the file differs from it, the consumer
MUST keep the file and emit a diagnostic naming its path and the manual
resolution, except as the consent exception below permits. A consumer that
needs the dependency's source to establish the render MUST establish it
before removing that source. Removing a consumer-managed final symbolic
link removes no file content and is outside this requirement.
One consent exception applies, only to an uninstall the user explicitly
consents to on that invocation. It covers a file that lacks evidence
because the consumer read its local deployment records without error and
holds none for the file (an absent record store holds none; a store that
exists but cannot be read or parsed does not qualify), and because the
consumer attempted, and failed, to produce any render of the locked
dependencies that own the path. For such a file the consumer MAY delete it
when its content hash, over the canonical domain of
[req-lk-012](#req-lk-012), equals the one distinct content hash the
lockfile records for that path across all its owning dependencies,
compared per [req-lk-016](#req-lk-016) (a bare hexadecimal value reads as
`sha256`; a value naming another algorithm does not match). The consumer
MUST re-evaluate every condition of this exception immediately before
removing the file, and MUST name each file so deleted and state that its
lockfile hash was the basis. The consumer MUST NOT apply the exception to
a path that a dependency remaining after the uninstall also lists, when a
deployment record or a render shows different bytes, when a render lacks
the path, when the lockfile records no hash or two or more distinct hashes
for the path, or when the file is unreadable or is not a regular file (a
symbolic link included), and MUST NOT infer consent from another option,
an environment variable, configuration, or manifest or lockfile content.

A consumer MAY also delete a deployed file that no current lockfile entry
claims, but only when a local deployment record that this installation
wrote for the same project root lists the path, the file still holds
exactly the recorded bytes, the record attributes the file to a
dependency (not to the project itself or a local bundle), the file is not
a hook or extension of a dependency still in the lockfile, neither a
current lockfile entry nor a file the operation itself deploys claims the
path, and the operation is a
complete, successful install or prune of the whole manifest that started
from a lockfile, never one narrowed to selected dependencies. Without a
lockfile nothing proves ownership: such files are reported, never
deleted. A manifest that declares no dependency
is still such an operation. Only a path where a target the operation
deploys reads native input, legacy locations included, is a candidate:
there is no recursive directory sweep, and a target the operation does
not deploy keeps its files. A configuration file several dependencies
merge into (hook or settings files) is never deleted whole, and a file
such a kept configuration still references counts as claimed. A lockfile,
a copied or moved checkout, or a record written for another project root
never authorizes such a deletion. When the file differs from the recorded
bytes, the consumer MUST keep it and its record and emit a diagnostic
naming its path and the manual resolution.
An audit MUST report such a file as orphaned without modifying it or the
record.

<a id="req-lk-025"></a>
**[req-lk-025]** A conforming **consumer** implementation that finds a
dependency's skills outside the legacy lookup (a root `SKILL.md`, else
each `skills/<name>/SKILL.md`) MUST record the selected set in the lock
entry's `skill_paths` field: a mapping from each deployed skill name to
the folder that holds its `SKILL.md`, relative to the package root (inside
`virtual_path` when present). Writers MUST omit the field when the
selected set equals the legacy lookup's, so such lock entries are
unchanged. Each value MUST be a relative POSIX path of 1 to 8 segments of
printable ASCII, with no empty, `.` or `..` segment, no segment ending in
a dot or a space, no Windows device name (`CON`, `PRN`, `AUX`, `NUL`,
`COM1`-`COM9`, `LPT1`-`LPT9`, with or without an extension), and no
backslash or `:`. Each key MUST equal the deployed name the consumer
derives from the value's last segment. A reader MUST treat a value or
key that breaks these rules as invalid lock state, and install, frozen
install and audit MUST fail with the same diagnostic naming the
dependency, the skill and the folder, before any write. When a lock
entry applies to the resolved commit (and always under frozen install),
the consumer MUST deploy exactly the recorded folders without searching
the package again, and an entry without `skill_paths` MUST deploy the
legacy lookup's set: an install that does not re-resolve the dependency
MUST NOT add skills to a locked entry. Before deploying a recorded folder
the consumer MUST verify that every segment of its path is a directory
and not a symbolic link, and that it holds a regular `SKILL.md`;
otherwise it MUST fail naming the skill and folder, and MUST NOT write.

<a id="req-lk-016"></a>
**[req-lk-016]** A conforming **consumer** implementation MUST emit
hash values as `<algo>:<hex>` envelopes (for example
`sha256:abcd...`) in every position where this specification records
a digest: `resolved_hash`, `deployed_file_hashes` (each value),
`local_deployed_file_hashes` (each value), `content_hash`,
`tree_sha256`, and any future hash field. The `<algo>` token MUST
be one of `sha256`, `sha384`, or `sha512` per
[req-mf-018](#req-mf-018). Readers MUST accept bare 64-character
lowercase hexadecimal values as `sha256:<hex>` for 1.0.0
backward-compatibility; writers MUST emit the explicit envelope
form. Bare-hex reader-tolerance is retained for 1.0.0
backward-compat only. The tolerance is deprecated in OpenAPM 1.0.0
and may be removed no earlier than OpenAPM 2.0.0, which would then
require the `sha256:` envelope unconditionally. 1.0.0 Writers
SHOULD already emit the envelope on every hash field for forward
compatibility (this deprecation horizon supersedes earlier drafts
that left the bare-hex form open-ended). The byte stream a package
`content_hash` digests is named by `lockfile_version`. In a version
`"4"` lockfile it is the SHA-256 of the concatenation, over every
regular file of the package tree that the implementation's tree
convention selects, taken in ascending byte-wise order of the file's
POSIX relative path encoded as UTF-8, of: that relative path, one NUL
(0x00) byte, and the 32-byte raw SHA-256 digest of the file's bytes
(the framing of [Section 8.5.11](#8511-native-plugin-activation-profile)
without its executable-bit byte). In versions `"1"` to `"3"` it is the
implementation's legacy tree stream. A consumer MUST verify every
`content_hash` with the stream its lockfile's version names. A consumer
that rewrites a version `"1"` to `"3"` lockfile during a writable
install MAY promote it to `"4"`, and then MUST re-hash every package
`content_hash` with the version `"4"` stream from bytes that verified
against the recorded value or that it fetched and accepted in that same
operation; when any package row cannot be so re-hashed it MUST keep the
lockfile's version and every recorded `content_hash` unchanged. A frozen
install ([req-lk-006](#req-lk-006)), `apm audit`, and any operation
that does not otherwise write the lockfile MUST NOT promote it or
rewrite any `content_hash`. (Amendment 0.1.68, adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

<a id="req-lk-017"></a>
**[req-lk-017]** A conforming **consumer** implementation
executing a frozen install (see
[req-lk-006](#req-lk-006)) MUST re-verify every entry in
`deployed_file_hashes` and `local_deployed_file_hashes` against the
on-disk content, hashed over the canonical domain defined by
[req-lk-012](#req-lk-012), and MUST fail closed on mismatch. The
diagnostic MUST name the offending path, the expected envelope, and
the observed envelope. The same re-verification MUST run on `apm
audit`.

#### 5.2.1 Staged replacement recovery

> Amendment 0.1.52 (issue #3293), adopted in OpenAPM 1.0.0. This section
> applies only to a consumer that provides staged dependency replacement.

For this section, staged dependency replacement means preparing a candidate
outside its final package-materialization path before atomically creating
or replacing that path. Direct writes without a separate candidate are
outside this capability.

<a id="req-lk-023"></a>
**[req-lk-023]** A conforming **consumer** implementation providing staged
dependency replacement MUST preserve the following recovery guarantees:

1. Candidate download or activation failure produces a nonzero install
   result identifying the failed operation, affected path, and original
   error, including the actual filesystem error where applicable. A later
   rollback or cleanup failure is reported alongside that original failure,
   not substituted for it.
2. Such failure, before committing the replacement, preserves existing
   lockfile bytes and restores the prior package and manifest through the
   implementation's transaction mechanism where filesystem access permits.
   If restoration is denied, the consumer retains available prior data or
   backups and identifies their recovery locations and the denied operation;
   it does not claim that rollback completed.
3. A failed recovery of one package does not prevent independent package
   or manifest restoration attempts. Cleanup preserves active staging,
   unknown or legacy roots, and retained prior-data backups; it removes only
   paths established as safe, inactive, implementation-owned staging without
   following symlinked staging roots or deleting outside the authorized
   staging boundary. A later retry after the obstruction clears uses a fresh
   candidate, not an incomplete clone target.
4. Once replacement is committed, backup-disposal failure is reported with
   residual paths, without rolling the validated replacement back to an old
   backup that disposal may already have partially removed.

This proposal does not extend transaction coverage to arbitrary lifecycle
scripts or promise successful filesystem operations under persistent OS or
endpoint-policy denial. Validation-before-activation, pin verification,
atomic replacement, and existing security requirements remain unchanged,
including [req-lk-013](#req-lk-013) and [req-lk-015](#req-lk-015) on retries.
Under Section 9.2 this adds a conditional recovery obligation, not
behavior-neutral errata; consumers without staged replacement acquire no
new replacement capability.
The optional-feature disclosure in Section 11.2 item 3 covers this capability.

### 5.3 Self-entry semantics

A project that ships its own primitives records the files it deploys
under `local_deployed_files` and `local_deployed_file_hashes` at the
top level. When the lockfile is loaded, consumers MAY synthesize an
in-memory virtual dependency entry keyed by `"."` for uniform
iteration over owned files. The synthesized entry MUST NOT be written
back to YAML; the flat `local_deployed_*` fields are the on-disk
source of truth.

The synthesized entry, when present in memory, has:

- `repo_url: <self>`
- `source: local`
- `local_path: "."`
- `depth: 0`
- `is_dev: true`

This isolation prevents the orphan-cleanup logic of one dependency
from removing files attributed to another (see
[Section 10.7](#107-unverified-content-cleanup-file-integrators)).

### 5.4 Lockfile versions (1, 2, 4) and bumping rules

This specification defines two lockfile schema versions, `"1"` and
`"2"`. Both are valid on-disk formats; `"2"` is a strict superset of
`"1"`. Editorial reconciliation with the companion is consolidated
in [Appendix E](#appendix-e-editorial-reconciliation-notes).

Version `"4"` (amendment 0.1.68) admits every field of the earlier
versions, including the version `"3"` replacement state below, and
changes only the byte stream a package `content_hash` digests, as
defined by [req-lk-016](#req-lk-016). A consumer that does not
recognise `"4"` refuses the lockfile under [req-lk-004](#req-lk-004);
it never verifies a version `"4"` digest with an earlier stream.

The Experimental opt-in source-replacement capability
([Appendix F](#appendix-f-experimental-outside-the-guarantee)) uses `"3"`
under [req-rpl-003](#req-rpl-003). It is not part of the base version set.

<a id="req-lk-002"></a>
**[req-lk-002]** A conforming **consumer** implementation MUST set
`lockfile_version: "2"` when at least one entry in `dependencies`
has `source: registry`. When no entry has `source: registry`, the
consumer MAY emit either `"1"` or `"2"`. The version is
**monotonic**: once a consumer writes `lockfile_version: "2"` to a
given lockfile, subsequent rewrites of that lockfile by any
conforming consumer MUST NOT demote the version to `"1"`, even if
the registry-sourced entry is removed. A consumer SHOULD tolerate
reading either `"1"` or `"2"` regardless of which version it
prefers on write.

<a id="req-lk-004"></a>
**[req-lk-004]** A conforming **consumer** implementation MUST refuse
to operate on a lockfile whose `lockfile_version` value is not one
of the versions it recognises, with a diagnostic that explicitly
offers the user a choice of either upgrading the consumer or
regenerating the lockfile from the manifest.

### 5.5 Drift and integrity model

The lockfile is the contract `apm audit` validates the workspace
against.

<a id="req-lk-005"></a>
**[req-lk-005]** A conforming **consumer** implementation MUST treat
two lockfiles as semantically equivalent if they differ only in the
presence or values of `generated_at` and `apm_version`. A no-op
install operation MUST NOT rewrite a lockfile whose only changed
fields would be these two. `generated_at` is optional, advisory
metadata. Consumers MUST omit `generated_at` from newly created
lockfiles unless explicit user or deployment configuration requests
it. When an existing lockfile omits `generated_at`, a consumer MUST
NOT reintroduce it solely as metadata during a later write unless
that configuration opts in. Consumers operating in privacy-sensitive
deployments SHOULD omit both provenance fields to avoid leaking tool
version or build-time information. When a consumer writes a
lockfile, the `dependencies` list MUST be
ordered ascending lexicographically by the tuple (`repo_url`,
`virtual_path`); entries without `virtual_path` sort as if
`virtual_path` were the empty string. Two lockfiles differing
only in entry order are semantically equivalent under this
requirement, but a write-back MUST canonicalise to the pinned
order so frozen-install diffs are stable across implementations.

<a id="req-lk-006"></a>
**[req-lk-006]** A conforming **consumer** implementation MUST
support a frozen-install mode in which the lockfile is never written
or rewritten. Before any lockfile, target configuration, deployment,
or cache mutation (target configuration means on-disk state a
target-deploy step may write per
[Section 8.5](#85-deploy-directory-contract-normative); cache mutation
means persistent resolver or materialiser state per
[Section 7.2](#72-resolution-algorithm)), the install MUST fail when
the lockfile is absent, when any direct package dependency has no pin,
or when the manifest's direct MCP declarations differ from the
lockfile's recorded MCP server names or configurations. Direct MCP
declarations comprise entries under both `dependencies.mcp` and
`devDependencies.mcp`. A mismatch exists when the set of declared MCP
names differs from either the names in `mcp_servers` or the keys in
`mcp_configs`, or when a shared name's derived configuration is not
key-order-insensitive structurally equal to its `mcp_configs` value.
Variable placeholders are compared as literal strings, not expanded.
An operation whose effect would insert, remove, or modify a manifest
dependency entry MUST be rejected in frozen mode before that
modification takes effect. The frozen-install operation is opt-in in
1.0.0 via `--frozen` (or equivalent). Making "frozen when a lockfile is
present" the default changes a specified evaluation, so it requires a
major version ([Section 9.1](#91-spec-versioning)).

<a id="req-lk-018"></a>
**[req-lk-018]** A conforming **consumer** implementation SHOULD
default to frozen-install behaviour when the `CI` environment
variable is truthy (defined as: present and not the literal strings
`""`, `"0"`, `"false"`, case-insensitive). The user MAY override
the SHOULD-default via explicit non-frozen invocation. This
SHOULD-on-CI rule is a transition step toward a default flip in
[req-lk-006](#req-lk-006), which requires a major version.

<a id="req-lk-007"></a>
**[req-lk-007]** A conforming **consumer** implementation SHOULD
skip the download step when a local checkout already matches the
locked commit. This optimisation MUST NOT change observable
behaviour; the post-install workspace state MUST be identical to a
fresh install.

### 5.6 git-semver fields (constraint, resolved_tag, resolved_at)

When the resolver picks a git tag from a semver range (see
[Section 7.3](#73-git-semver-resolution)), it records three
additional fields on the resolved entry. These fields are valid in
both `lockfile_version: "1"` and `"2"` (see [req-lk-002](#req-lk-002)).
The presence of `constraint` identifies the git-semver shape. A
git-literal entry updated under [req-rs-017](#req-rs-017) has no
`constraint`; its optional `resolved_tag` is advisory provenance and
does not change replay or trust semantics.

<a id="req-lk-008"></a>
**[req-lk-008]** A conforming **consumer** implementation MUST
record `constraint`, `resolved_tag`, and `resolved_at` on every
git-semver lockfile entry. `constraint` MUST be the original semver
range from the manifest (verbatim). `resolved_tag` MUST be the
literal tag string the range resolved to. `resolved_at` MUST be an
ISO 8601 UTC timestamp of the resolution event and is advisory; it
MUST NOT be used as a tie-breaker in replay.

<a id="req-lk-009"></a>
**[req-lk-009]** A conforming **consumer** implementation MUST
replay a previously locked git-semver resolution (reusing the
locked `resolved_tag`) when the manifest's current semver constraint
is **equal** to the locked `constraint`. A different manifest
constraint MUST trigger re-resolution against the remote.
For an identity reached by more than one chain, the current
constraint, its equality with the locked `constraint`, and the
frozen-install outcome are as [req-rs-001](#req-rs-001) clause (1)
Replay defines. (Amendment 0.1.101, adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

<a id="req-lk-010"></a>
**[req-lk-010]** A conforming **consumer** implementation MUST, when
performing an explicit update operation against a direct git-semver
dependency, purge the dependency's install path before re-resolving
so that the download callback re-runs even when the resolved tag is
unchanged. This guards against the regression where a cached
install path masks a re-resolution event.

#### 5.6.4 Git-source tree integrity hash

`resolved_commit` is a SHA-1 identifier and serves as a stable
content pointer in 1.0.0, but SHA-1 alone is below the 2026
collision-resistance floor and MUST NOT be relied on as the sole
integrity anchor. To close the SHA-1 gap, every git-sourced lockfile
entry carries a `content_hash` envelope over the package tree
([req-lk-015](#req-lk-015)); its byte stream follows
`lockfile_version` per [req-lk-016](#req-lk-016).

The **canonical git tree hash**, recorded as `tree_sha256`, is reserved
for a later version. Its candidate definition (informative in 1.0.0) is the SHA-256
over the following byte representation of the resolved tree:

```
<line>           ::= <mode-octal> SP <name-utf8> SP <blob-sha256-hex> LF
<canonical-tree> ::= <line>*   (entries sorted lexicographically by name)
```

`<mode-octal>` is the four- or six-digit POSIX-style file mode
(`100644`, `100755`, `120000`, `040000`); `<name-utf8>` is the
filesystem name; `<blob-sha256-hex>` is the lowercase hexadecimal
SHA-256 of the blob bytes. Subdirectories recurse: a subdirectory
entry uses mode `040000` and its blob-sha256 is itself the SHA-256
of the subdirectory's canonical tree representation. Lines are
LF-terminated and UTF-8 encoded; entries are sorted byte-wise by
name.

<a id="req-lk-015"></a>
**[req-lk-015]** A conforming **consumer** implementation MUST
compute and record `content_hash`, a `sha256` envelope over the
package tree ([req-lk-016](#req-lk-016)), for every git-sourced
lockfile entry. On a frozen install (see [req-lk-006](#req-lk-006))
and on `apm audit`, the consumer MUST re-compute `content_hash` from
the package tree at `resolved_commit` and MUST fail closed when the
recomputed value differs from the recorded value. The diagnostic
MUST name the entry, the expected envelope, and the observed
envelope. A 1.0.0 lockfile may also carry `tree_sha256`; it does not
replace `content_hash`.

> **Editorial note.** `resolved_commit` is a SHA-1 identifier. The
> git project's SHA-1-to-SHA-256 object-format transition is
> ongoing; until SHA-1 collisions are observed in the wild against
> the git object format, `resolved_commit` is retained as the
> canonical pointer, with `content_hash` providing collision-resistant
> integrity in 1.0.0 and the canonical `tree_sha256` reserved for a later version.
> A future revision will track `resolved_commit_sha256`
> once git's SHA-256 object-format is widely deployed.

> **Editorial note.** Canonical-tree definition for local-path
> `content_hash` is reserved for a later version; 1.0.0 consumers MAY use
> platform-native walk order but MUST document their choice in their
> conformance statement.

### 5.7 Conformance requirements (lockfile)

This section's normative statements are:

- Consumer: [req-lk-001](#req-lk-001), [req-lk-002](#req-lk-002),
  [req-lk-003](#req-lk-003), [req-lk-004](#req-lk-004),
  [req-lk-005](#req-lk-005), [req-lk-006](#req-lk-006),
  [req-lk-008](#req-lk-008), [req-lk-009](#req-lk-009),
  [req-lk-010](#req-lk-010), [req-lk-011](#req-lk-011),
  [req-lk-012](#req-lk-012), [req-lk-013](#req-lk-013),
  [req-lk-014](#req-lk-014), [req-lk-015](#req-lk-015),
  [req-lk-016](#req-lk-016), [req-lk-017](#req-lk-017),
  [req-lk-019](#req-lk-019), [req-lk-020](#req-lk-020),
  [req-lk-021](#req-lk-021), [req-lk-022](#req-lk-022),
  [req-lk-023](#req-lk-023) (staged-replacement capability),
  [req-lk-024](#req-lk-024).
- Consumer (SHOULD): [req-lk-007](#req-lk-007),
  [req-lk-018](#req-lk-018).

---

## 6. Policy format (apm-policy.yml)

### 6.1 Loading and discovery

A Governance implementation reads zero or one discovered
`apm-policy.yml` file per install operation. An implementation MAY let
the operator select one policy source outside the command line (an
**operator-selected policy source**, for example an environment
variable naming a local file or an `https://` URL); for project
operations it then replaces discovery. An implementation MAY also
offer a separate operator-selected source for user-scope operations
(an install, update or uninstall of the user-scope manifest), which
then replaces discovery for those operations. An install or update operation
that also accepts an explicit policy source composes it with the
discovered or operator-selected policy under [req-pl-022](#req-pl-022).

<a id="req-pl-001"></a>
**[req-pl-001]** A conforming **governance** implementation MUST
discover the active policy in the following priority order: (1) an
explicit `--policy <ref>` argument provided by the user; (2) an
operator-selected policy source, when the implementation supports one
and the operator set it: for project operations, a project
operator-selected source, and for user-scope operations (an install,
update or uninstall of the user-scope manifest), a user-scope
operator-selected source; (3) any registered
**discovery provider** invoked in the configured order (see
[Section 6.1.1](#611-discovery-providers) and
[req-pl-011](#req-pl-011)). A project operator-selected source never
applies to a user-scope operation, and a user-scope operator-selected
source never applies to a project operation. While an
operator-selected source applies,
the implementation MUST NOT invoke a discovery provider or send any
policy request derived from a git remote (requests for
the selected source itself and for the parents it names are not
derived from the remote), and MUST name that source as the active
policy source. An operator-selected source, project or user-scope,
fails closed under [req-pl-021](#req-pl-021): a source that cannot be
resolved, fetched or parsed, or that does not match the `policy.hash`
pin of the manifest the operation reads (the user-scope manifest for a
user-scope source), terminates the operation non-zero, naming the ref
and the cause, with no fallback to discovery; a cache entry past its
freshness window does not count as resolved for it. No other
discovery mechanism MAY be
substituted for this order. When no provider yields a policy, no
discovered policy is applied.
An install or update operation that also accepts
an explicit policy source composes it on top of the discovered or
operator-selected policy (project or user-scope) under
[req-pl-022](#req-pl-022). (Amendment 0.1.95, adopted in OpenAPM
1.0.0; see [Appendix D](#appendix-d-revision-history).)

> **Note (non-normative).** In the APM CLI the user-scope source is the
> `policy-source` key of `apm config`; the project source is
> `APM_POLICY_SOURCE`. A `-g` command run with only `APM_POLICY_SOURCE` set
> names the ignored variable once, as an informational line. With no
> user-scope source set, discovery proceeds as
> [req-pl-001](#req-pl-001) (3) states; the APM CLI's
> git-remote provider finds no project at user scope, so no policy applies.

<a id="req-pl-021"></a>
**[req-pl-021]** A conforming **governance** implementation MUST,
when an explicit `--policy <ref>` argument names a concrete policy
source (rather than requesting discovery), or an operator-selected
policy source applies, and that source cannot be resolved, fetched,
or parsed into a valid policy, or (for an operator-selected source,
which the manifest `policy.hash` pin covers) does not match that pin,
terminate the
governance operation non-zero with a diagnostic that names the ref
and the cause. It MUST NOT fall back to discovery or proceed as
though no policy applies, and the effective `fetch_failure` default
MUST NOT relax this outcome. A previously fetched valid policy that
the implementation serves from cache under its documented
stale-cache rules counts as resolved, except for an operator-selected
source, which counts as resolved only when fetched or served from a
cache entry still inside its freshness window. An operator-level switch that
disables policy enforcement for the whole invocation is outside this
requirement, because the ref is never loaded; an implementation that
honours such a switch MUST state in its diagnostics that the explicit
ref was not enforced.

<a id="req-pl-022"></a>
**[req-pl-022]** A conforming **governance** implementation that
accepts an explicit policy source on an install or update operation
in addition to discovery MUST: (a) evaluate the operation against the
merge of the discovered effective policy (or, when an
operator-selected policy source applies, that source's effective
policy), as parent, and the explicit
policy, as child, under the tighten-only rules of Section 6.4
([req-pl-006](#req-pl-006)), so the explicit source can add
constraints but never relax, remove, or replace a discovered one (its
`unmanaged_files.exclude` entries never suppress a discovered layer's
unmanaged finding, per [req-pl-015](#req-pl-015) clause (c));
(b) when no policy is discovered, evaluate the operation against the
explicit policy alone; (c) when the explicit source cannot be
resolved, fetched, or parsed into a valid policy, or publishes none,
terminate the operation non-zero before any deployment write, with a
diagnostic that names the source (credentials redacted) and the
cause, whatever the consumer `policy.fetch_failure_default`
(Section 4.6.1) says; a failure of the discovered policy keeps its
own routing; and (d) report every policy source in effect for the
operation. A previously fetched valid policy served from cache under
the documented stale-cache rules counts as resolved. The manifest
`policy.hash` pin (Section 4.6.1) continues to cover only the
discovered policy, or the operator-selected source when one applies. An operator-level switch that disables policy
enforcement for the whole invocation is outside this requirement.

#### 6.1.1 Discovery providers

OpenAPM 1.0.0 defines discovery as a **pluggable extension point**.
A discovery provider is a named function that, given a project's
remote git context, MAY return a policy reference (URL or local
path). The reference initial provider registered by this
specification is `github-owner-dotgithub`, which fetches
`<owner>/.github/apm-policy.yml` from the same host as the
project's remote when the remote host matches the consumer's
implementation-default host. Additional providers (for example
`gitlab-project-yml`, `local-fallback`) are registered in the
non-normative **"OpenAPM Discovery Provider Registry v0.1"**
companion document.

<a id="req-pl-011"></a>
**[req-pl-011]** A conforming **governance** implementation MUST
expose discovery as a registered, ordered list of providers (the
default order is implementation-defined and MUST be documented in
the conformance statement). Providers MUST be selectable per
project via the policy `discovery:` block. A consumer MUST NOT
hard-code a host-specific discovery convention as the sole
discovery path. The `github-owner-dotgithub` provider is the
registered 1.0.0 default, NOT a specification-mandated discovery
mechanism.

<a id="req-pl-012"></a>
**[req-pl-012]** A conforming **governance** implementation that
needs to identify the "project's remote" for discovery MUST select
the git remote named `origin` if present; if `origin` is absent but
exactly one git remote exists, that remote MUST be used; if
multiple non-`origin` remotes exist, discovery MUST fail closed
with a diagnostic naming the candidates; if no remote exists, no
discovery is attempted.

#### 6.1.2 Interoperability note (informative)

Because the default discovery host is implementation-defined (see
[req-mf-019](#req-mf-019)), two conformant Consumers MAY yield
different policy discoveries for the same project when they
default to different hosts (for example, one defaults to
`github.com`, another to `gitlab.com`). Projects wanting
deterministic discovery across heterogeneous Consumers SHOULD (a)
declare `default_host:` explicitly in `apm.yml`, and (b) select
the discovery provider explicitly in `apm-policy.yml`'s
`discovery:` block. No new normative statement is added by this
note; it is interpretive guidance for the existing MUSTs in
[Section 6.1.1](#611-discovery-providers).

### 6.2 Enforcement modes

A policy declares an `enforcement` value of `off`, `warn`, or `block`.

| Mode    | Behaviour                                                                    |
|---------|------------------------------------------------------------------------------|
| `off`   | Policy is reported but never gates an operation.                             |
| `warn`  | Violations print warnings, exit code remains 0. Default.                     |
| `block` | Violations print errors and exit non-zero; install aborts before disk write. |

When `fetch_failure` is unset, the effective value is `warn`. The
default applies independently of the `enforcement` mode default and
is the value a conforming governance implementation MUST use when
the field is absent from the policy document.

<a id="req-pl-002"></a>
**[req-pl-002]** A conforming **governance** implementation MUST, when
the effective `enforcement` value is `block` and at least one
violation is detected, cause the install operation to abort
**before** any byte is written to disk for the proposed install.

<a id="req-pl-010"></a>
**[req-pl-010]** A conforming **governance** implementation MUST,
when the effective `fetch_failure` value is `block` and the policy
cannot be fetched or parsed, abort the install operation with a
fail-closed diagnostic. The same MUST hold when `fetch_failure` is
`block` and a transitively `extends:`'d policy fails to fetch.

### 6.3 Field reference

#### 6.3.1 `dependencies`

The `dependencies` policy block governs APM dependency declarations.

| Field                  | Semantic                                                                                  |
|------------------------|-------------------------------------------------------------------------------------------|
| `allow`                | List of patterns matched against the canonical dependency package path: repository coordinate plus any virtual path, with the `#` suffix excluded; a host-qualified pattern also requires the effective host per [req-pl-018](#req-pl-018) clause (g). Tri-state (see [Section 6.5](#65-allow-list--deny-list-tri-state-semantics)); case treatment per [req-pl-018](#req-pl-018). |
| `deny`                 | Always wins over `allow`; a package at a virtual path is also matched by its repository coordinate per [req-pl-018](#req-pl-018) clause (a); host-qualified pattern matching per [req-pl-018](#req-pl-018) clause (g); case treatment per [req-pl-018](#req-pl-018). |
| `require`              | Exact packages every consumer's resolved dependency graph must contain, directly declared or brought in transitively by a declared dependency (see [req-pl-018](#req-pl-018) clause (g)); host matching per [req-pl-018](#req-pl-018) clause (g); case treatment per [req-pl-018](#req-pl-018). |
| `require_resolution`   | `project-wins` / `policy-wins` / `block` for required-package version conflicts. Default `project-wins` when unset. |
| `max_depth`            | Maximum transitive dependency depth. Default 50.                                          |
| `require_pinned_constraint` | When true, flags unbounded direct deps as violations.                                 |

<a id="req-pl-007"></a>
**[req-pl-007]** A conforming **governance** implementation that
honours `require_pinned_constraint: true` MUST flag, as a violation
routed through the active `enforcement` value, every **direct** APM
dependency whose constraint is one of: (a) no `ref` at all; (b) the
literal `*`; (c) a bare branch name; (d) an unbounded lower-bound
range such as `>=X.Y` without an upper bound. Transitive dependencies
MUST NOT be flagged by this rule.

<a id="req-pl-008"></a>
**[req-pl-008]** A conforming **governance** implementation that
honours `require_pinned_constraint: true` MUST classify the following
as **pinned** (no violation): (a) a 40-character commit SHA; (b) a
literal semver tag matching `v?\d+\.\d+\.\d+`; (c) a bounded semver
range (containing an upper bound); (d) a dependency with
`source: registry`; (e) a local-path dependency.

<a id="req-pl-018"></a>
**[req-pl-018]** A conforming **governance** implementation MUST apply
the following dependency-policy identity rules:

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
deduplication under [Section 6.4](#64-inheritance-and-merge-rules)
compare authored entries byte-exactly.

(b) A Governance implementation MUST apply to policy operands the
repository path case rule disclosed under
[Section 11.2 item 6](#conformance-statement-case-rule). This is the same
rule governed by [req-rs-016](#req-rs-016) clause (3) where the
implementation also claims the Consumer class. A
registry-sourced dependency, including one resolved through a
registry prefix, has case-insensitive repository-coordinate segments;
this source rule applies regardless of the case rule for its host.
Local-path and marketplace dependencies, plus dependencies on every
host not documented as case-insensitive under
[Section 11.2](#112-how-to-claim-conformance), remain case-sensitive.
The Governance implementation MUST NOT substitute a different case
rule from the one disclosed for that host or registry source, with one
exception: for `dependencies.deny` only, it MAY compare the
repository-coordinate segments of a git dependency on a case-sensitive
host case-insensitively (local and marketplace dependencies keep the
disclosed rule), so that a respelled dependency cannot avoid a deny.
It MUST NOT widen `dependencies.allow` or `dependencies.require` this
way; those keep the disclosed rule. An implementation that widens deny
MUST disclose it under
[Section 11.2 item 6](#conformance-statement-case-rule).

(c) The dependency subject determines a repository-coordinate segment
count N, before any virtual in-repository path. The same N bounds both
operands: only the first N U+002F-separated segments of the subject and
pattern are eligible for case-insensitive comparison. Normalization
maps only U+0041 through U+005A to U+0061 through U+007A. Every other
code point is compared literally; Unicode
case folding, locale-sensitive mapping, and normalization forms are
outside 1.0.0 per [Section 1.4](#14-terminology-preliminaries).
For the avoidance of doubt, this statement never applies outside the
fields named in clause (a): normalization MUST NOT extend into a
virtual in-repository path, a reference suffix after `#`, a registry
name, an MCP server name, or an unmanaged-file workspace path.

(d) For a glob pattern, the eligible prefix from clause (c) is further
truncated to the segments strictly before the first pattern segment
that contains `**`. The effective case-insensitive prefix is therefore
the lesser of N and that segment index; every remaining segment on
both operands is compared byte-exactly. A fused `**` is a `**` token
sharing a segment with one or more other characters, for example
`Sec**`.

(e) `dependencies.deny` MUST retain precedence over
`dependencies.allow` after normalization. Where clause (b) or clause
(d) requires byte-exact matching, a deny pattern that differs only in
case does not match. Policy authors who intend to deny multiple
distinct spellings on such a source or after such a truncation must
enumerate those spellings. The residual security boundary is described
in [Section 10.8](#108-policy-bypass-via-crafted-manifest).

(f) A conforming governance implementation MUST evaluate every
pattern-bearing policy field named in
[Section 6.5](#65-allow-list--deny-list-tri-state-semantics) under that
section's pattern grammar. It MUST NOT add character-class, brace, or
escape expansion.

(g) A `dependencies.allow` or `dependencies.deny` pattern whose first
U+002F-separated segment contains U+002E and does not begin with
U+002E is host-qualified; a pattern beginning with `./` or `../` is
therefore a hostless local-path pattern. That segment, with any
trailing colon followed by one to five ASCII digits (U+0030 through
U+0039) removed, and any single trailing U+002E removed, names a host;
the remaining segments are the path pattern matched under clauses (a)
through (f). A host-qualified pattern matches a dependency only when
the dependency's effective host equals the named host after mapping
only U+0041 through U+005A to U+0061 through U+007A. The effective
host is the host written in the dependency reference or, when none is
written, the host resolution selects for it: the `default_host:` of
the manifest that declares the dependency, when declared
([Section 4.2.4](#424-default_host)), otherwise the
implementation-default host
([Section 1.4](#14-terminology-preliminaries)), with any trailing colon
followed by one to five ASCII digits (U+0030 through U+0039) removed,
and any single trailing U+002E removed. Ports are ignored on both
sides; the host segment is compared literally with no wildcard
expansion, and no other host (including a subdomain or a longer name
sharing a prefix) matches. Local-path dependencies have no host and
never match a host-qualified pattern. Shorthand, HTTPS and SSH
references to the same repository MUST yield the same result. This
clause applies to direct and transitive dependencies wherever
`dependencies.allow` and `dependencies.deny` are evaluated. A
`dependencies.require` entry splits its host under the same rule and
names exactly one host, using the same effective host and the same
ASCII mapping: a host-qualified entry identifies a dependency only when
the dependency's effective host equals the named host, and a hostless
entry identifies a dependency only when the dependency's effective host
is the implementation-default host of the evaluating governance
implementation; a consumer manifest `default_host:` never changes the
host a hostless entry names. A local-path dependency has no host and is
identified by a hostless entry. A dependency whose effective host
contains no U+002E and is not the implementation-default host cannot
be identified by a `require` entry at this revision, because no entry
can name that host. A `require` entry is evaluated against the
consumer's resolved dependency graph: the dependencies the consumer
manifest declares (after source replacement), followed by every
dependency they bring in transitively. During an install that graph is
the install's whole resolution result, even when the install writes only
a selected subtree, and lock entries do not contribute to it. For
`--frozen`, audit, and an install that resolves nothing it is the lock
entries reachable from a declared dependency through `resolved_by`
(Section 5.2) that record a `resolved_commit`, a `resolved_hash`
(registry), a local path, or a `content_hash` for a registry-proxy
archive or a replacement source; a lock entry no declared dependency
reaches, a declared dependency without a lock entry, or a remote entry
recording none of these does not satisfy an entry. A bare repository
path in `resolved_by` names a parent only when no other host's entry has
that path. A replaced dependency is present under the identity its
replacement selects, once; the original it replaces is not a second
presence. When an entry identifies more
than one evaluated dependency (for example the same path on one host
with different ports), the first in evaluation order is the one
identified: declared dependencies first, in declaration order, then
transitive dependencies in breadth-first order from the declared ones;
a later dependency the entry also identifies is not evaluated for that
entry. Every check that evaluates a `require` entry MUST resolve it to
that same dependency on the manifest and the lockfile side, reading the
lock entry by that dependency's own lockfile identity
([Section 5.2](#52-per-entry-fields)), not by re-matching the entry text
against lockfile fields. An entry's `#` reference is judged against the
identified dependency's resolved reference whether it is direct or
transitive, and `require_resolution` governs a mismatch the same way
for both. It MUST treat an entry that identifies no dependency in the
whole resolved graph as a violation routed through the active
`enforcement` value ([Section 6.2](#62-enforcement-modes)), and MUST
NOT skip such an entry.

#### 6.3.2 `mcp`

The `mcp` block governs MCP server declarations, including
transitive ones.

#### 6.3.3 `compilation`

The `compilation` block governs `apm compile` outputs. Sub-field
semantics are documented in the companion `policy-schema.md` and
are non-normative in 1.0.0; the merge rules in
[Section 6.4](#64-inheritance-and-merge-rules) reference only the
field family `compilation.*`.

#### 6.3.4 `manifest`

The `manifest` block governs the shape of the consumer manifest
itself (required fields, scripts allow/deny, explicit-includes
requirement).

#### 6.3.5 `unmanaged_files`

The `unmanaged_files` block governs files in primitive target
directories that are not recorded in `apm.lock.yaml`. `directories`
names the managed primitive target trees to scan, `action` selects
the response (`ignore` | `warn` | `deny`), and `exclude` is a glob
allow-list of workspace paths to suppress from the report. Its glob
patterns use the syntax in
[Section 6.5](#65-allow-list--deny-list-tri-state-semantics), but
workspace paths remain byte-exact and case-sensitive; dependency
identity normalization under [req-pl-018](#req-pl-018) does not apply.

<a id="req-pl-015"></a>
**[req-pl-015]** A conforming **governance** implementation MUST,
when it evaluates policy over a populated primitive target tree (for
example during an audit), report unmanaged artifacts with the
following completeness guarantees:

(a) It MUST surface every file under a managed primitive target
directory that is neither recorded in `apm.lock.yaml` nor excluded
under clause (c).

(b) Each surfaced path MUST be reported with the reason it is
unmanaged (that it is not tracked in `apm.lock.yaml`). Where the path
also matches a configured dependency or MCP deny pattern, the report
MUST additionally carry a supplemental conflict note naming that
pattern; this note is enrichment only and never itself causes a
tracked path to be surfaced. Where the primitive type is
determinable, the surfaced entry MUST carry its
inferred primitive type; where it is not determinable, the type
annotation MUST be omitted.

(c) Each layer of the policy chain, from the root policy to the
effective policy, is evaluated under its own effective unmanaged
policy: its `unmanaged_files.action` escalated stricter-wins over
itself and every layer it extends, and its `unmanaged_files.directories`
and `unmanaged_files.exclude` each the union over itself and every
layer it extends ([Section 6.4](#64-inheritance-and-merge-rules)). An
explicit policy source ([req-pl-022](#req-pl-022)) is a layer that
extends the discovered effective policy. A path matched by a layer's
effective exclusions MUST NOT be surfaced for that layer, even when it
also matches a deny pattern. A path is excluded only when every layer
whose effective action is not `ignore` and whose effective directories
cover it excludes it; otherwise it MUST be surfaced, and its result is
the most severe effective action among the layers that surface it. For
a policy with a single layer this is the evaluation of its own
`unmanaged_files` block.

This requirement governs the **completeness** of unmanaged-artifact
reporting only: whether a surfaced artifact yields a non-passing
audit result remains governed by the effective
`unmanaged_files.action` of the layers that surface it, per clause (c)
and [Section 6.4](#64-inheritance-and-merge-rules), so req-pl-015 is
not an enforcement claim.

#### 6.3.6 `security`

The `security` block declares opt-in supply-chain controls. Every
key defaults to `false` (off), so a policy that omits the block
behaves exactly as it did before these keys existed.

- `security.integrity.require_hashes` (boolean, default `false`):
  when `true`, the install operation fails closed if any resolved
  non-local dependency selected for installation lacks a recorded
  content hash (the `content_hash` lockfile field) in `apm.lock.yaml`.
  Local dependencies are exempt (they are anchored by deployed-file
  hashes, not a package digest).
- `security.audit.fail_on_drift` (boolean, default `false`): when
  `true`, a bare `apm audit` exits non-zero if lockfile drift is
  detected or the drift check cannot complete.

The normative behaviour for both keys is specified in
[Section 6.8](#68-integrity-controls-governance). Both merge by
logical OR across an `extends:` chain (see
[Section 6.4](#64-inheritance-and-merge-rules)): once any ancestor
sets a key to `true`, a descendant cannot relax it back to `false`.

### 6.4 Inheritance and merge rules

Policies form a chain via `extends:`.

<a id="req-pl-003"></a>
**[req-pl-003]** A conforming **governance** implementation MUST
limit the `extends:` chain depth to **5** layers maximum and MUST
reject cycles in the chain with a diagnostic naming the cycle
members.

<a id="req-pl-004"></a>
**[req-pl-004]** A conforming **governance** implementation MUST
pin an `extends:` reference to the host class (see
[Section 10.3](#103-token-leakage-across-hosts)) of the **leaf**
policy. A policy fetched from one host class MUST NOT extend a
policy fetched from any other host class; cross-host-class
`extends:` MUST be rejected at parse time.

<a id="req-pl-006"></a>
**[req-pl-006]** A conforming **governance** implementation MUST
merge a policy chain per the following table:

| Field family                          | Merge rule                                                             |
|---------------------------------------|------------------------------------------------------------------------|
| `enforcement`                         | Stricter wins (`block` > `warn` > `off`).                              |
| `fetch_failure`                       | Stricter wins (`block` > `warn`; unset is the `warn` default).         |
| `*.allow` lists                       | Set intersection, byte-exact on each entry's UTF-8 text. `null` is transparent. |
| `*.deny` lists                        | Union, deduplicated byte-exact, parent order preserved.                |
| `*.require` lists                     | Union, deduplicated byte-exact, parent order preserved.                |
| `dependencies.max_depth`              | `min(parent, child)`.                                                  |
| `dependencies.require_resolution`     | Stricter wins (`block` > `policy-wins` > `project-wins`).              |
| `mcp.self_defined`                    | Stricter wins (`deny` > `warn` > `allow`).                             |
| `mcp.trust_transitive`                | Logical AND.                                                           |
| `manifest.scripts`                    | Stricter wins (`deny` > `allow`).                                      |
| `unmanaged_files.action`              | Stricter wins (`deny` > `warn` > `ignore`).                            |
| `unmanaged_files.exclude`             | Union, deduplicated (byte-exact on each pattern's UTF-8 string), parent order preserved (additive: a child adds exclusions and cannot clear a parent's; `null` and `[]` both preserve the parent list). The union does not relax an ancestor: [req-pl-015](#req-pl-015) clause (c) also evaluates every layer the policy extends under that layer's own effective unmanaged policy, so a child's exclusions never suppress an ancestor's finding. |
| `security.integrity.require_hashes`   | Logical OR (once `true`, stays `true`).                                |
| `security.audit.fail_on_drift`        | Logical OR (once `true`, stays `true`).                                |

These merge operations compare authored entries before dependency
evaluation. Case-variant entries remain distinct during union and
deduplication, and case-variant `allow` entries can intersect to an
empty list. [req-pl-018](#req-pl-018) normalization applies only when
the merged policy is matched against a dependency subject.

### 6.5 Allow-list / deny-list tri-state semantics

<a id="req-pl-005"></a>
**[req-pl-005]** A conforming **governance** implementation MUST
treat list-valued allow/deny/require fields as a three-state value:
(a) field omitted (or explicit `null`) means "no opinion" and is
transparent during merge; (b) explicit empty list `[]` means
"explicitly empty": an allow list intersects to no entries, while a deny
or require list adds no entries and removes none it inherits, so a child
`deny: []` never clears a parent's deny (Section 6.4); (c)
non-empty list `[...]` carries the listed entries and merges per the
table in [Section 6.4](#64-inheritance-and-merge-rules).

**Pattern grammar (normative through [req-pl-018](#req-pl-018)
clause (f)).** Pattern-bearing `dependencies.allow`,
`dependencies.deny`, MCP allow/deny, and `unmanaged_files.exclude`
entries are matched against the whole subject and are anchored at
both ends. `*` matches zero or more characters other than U+002F
(`/`). `**` matches zero or more characters including U+002F,
including when fused with other characters in one segment. Every
other character is literal; there is no character-class, brace,
or escape expansion. [req-pl-018](#req-pl-018) changes only case
treatment for dependency identities and does not change this grammar.

### 6.6 Forward compatibility

<a id="req-pl-009"></a>
**[req-pl-009]** A conforming **governance** implementation MUST
emit a warning (never a parse error) when it encounters an unknown
top-level key in `apm-policy.yml`, or an unknown key nested inside a
known policy block. This guarantees newer policy
files load on older clients without breaking the install.
Vendor-extension keys matching `x-[a-z][a-z0-9-]*` are recognised
per [req-ext-001](#req-ext-001) and MUST NOT produce a warning;
they are preserved silently. A policy MAY name the policy schema it
targets in `$schema` and MAY set `schema_required: true` (valid only
with `$schema`). When it does, an implementation whose newest known
version of that schema's major orders before the named version (in
major 0 by MAJOR.MINOR only; from major 1 by the schema identity
order of [Section 9.6](#96-schema-identity)) MUST refuse to evaluate
the policy and fail closed, naming the required schema and the
upgrade, without any network request; and an implementation MUST fail
closed on any unknown top-level or nested key of that policy,
vendor-extension keys excepted. The schema identity grammar and the
outcomes for a `$schema` value outside it are stated in
[Section 9.6](#96-schema-identity) ([req-sid-001](#req-sid-001) to
[req-sid-003](#req-sid-003)). See also
[req-ext-001](#req-ext-001). (Amendment 0.1.92, adopted in OpenAPM
1.0.0, with the Section 9.6 cross-reference of amendment 0.1.100;
see [Appendix D](#appendix-d-revision-history).)

### 6.7 Worked example (informative)

A small policy chain:

```yaml
# .github/apm-policy.yml in contoso/.github
name: contoso-baseline
extends: contoso-enterprise/policy
enforcement: block
fetch_failure: block

dependencies:
  allow:
    - contoso/*
    - microsoft/apm-skills-*
  deny:
    - "*/legacy-*"
  require:
    - contoso/security-baseline
  require_pinned_constraint: true
  max_depth: 25

manifest:
  scripts: deny
  required_fields:
    - description
    - license
```

### 6.8 Integrity controls (governance)

The `security.integrity` and `security.audit` blocks declare opt-in,
fail-closed controls. [req-pl-013](#req-pl-013) and
[req-pl-014](#req-pl-014) are default-off; a policy that omits these
two controls is unaffected by them. [req-pl-016](#req-pl-016) is an
exception: it defines an unconditional integrity invariant that
applies regardless of policy configuration, independent of any
`security.audit` control.

<a id="req-pl-013"></a>
**[req-pl-013]** A conforming **governance** implementation that
honours `security.integrity.require_hashes: true` MUST fail the
install operation with a fail-closed diagnostic when any resolved
non-local dependency selected for installation lacks a recorded
content hash (the `content_hash` lockfile field) in `apm.lock.yaml`.
The same fail-closed behaviour
MUST hold when the lockfile is absent or unreadable at the point of
the check. Local dependencies are exempt; they are anchored by
deployed-file hashes rather than a package content hash.

<a id="req-pl-014"></a>
**[req-pl-014]** A conforming **governance** implementation that
honours `security.audit.fail_on_drift: true` MUST cause the audit
operation to terminate with a non-zero exit status when lockfile
drift is detected, or when the drift check fails to complete (for
example, an unreadable or corrupt local dependency graph). A drift
check that is merely skipped for an advisory reason, such as a cache
miss, does not by itself alter the exit status. When
`security.audit.fail_on_drift` is absent or `false`, detected drift
MUST be reported without, by itself, altering the audit exit status.

<a id="req-pl-016"></a>
**[req-pl-016]** A conforming **governance** implementation MUST treat
a canonical deployment-ledger owner (a dependency-identity reference
recorded as an owner of a deployment row in `apm.lock.yaml`) that does
not resolve to a dependency entry in `apm.lock.yaml` as a
**hard integrity failure**, independent of the `security.audit.fail_on_drift` control. This
failure is distinct from the ordinary deployed-file drift governed by
[req-pl-014](#req-pl-014): an owner is a durable ownership record
carried in the lockfile, not an edit to a deployed file, so a stale
owner MUST surface even when `security.audit.fail_on_drift` is absent
or `false`. When at least one such stale ownership record is present,
an audit operation MUST terminate with a non-zero exit status in
**both** its default and CI modes, and MUST NOT mutate any deployed
byte (for example under a strip operation) while the ownership record
remains invalid. When a deployment locator (the target-qualified
identifier of a single tracked deployment row in the ledger) resolves
to more than one owner and any one of those owners does not resolve in
`apm.lock.yaml`, the hard-failure and mutation-block obligations apply
to the entire audit operation, not only to the paths co-owned by the
stale owner. The diagnostic MUST name each affected deployment locator
together with its invalid owner reference(s), and MUST carry a single
remediation directing the operator to reconcile ownership (prune the
departed owners, then re-audit).

<a id="req-pl-017"></a>
**[req-pl-017]** A conforming **governance** implementation discovering
an organization policy from Azure DevOps MUST request
`apm/apm-policy` as its primary project and repository coordinate. It
MAY use a fresh cache entry for that primary coordinate; primary and
legacy cache entries MUST remain distinct. It MAY request or use the
legacy `_apm/_apm` coordinate only when the primary request received
an HTTP 404 response. It MUST NOT try that legacy coordinate after
authentication, authorization, network, timeout, rate-limit,
malformed-response, or other non-404 failures. When the legacy
coordinate supplies a policy, the implementation MUST emit one
actionable migration warning naming `apm/apm-policy`.

#### 6.8.1 Optional deployed-prompt audit

`deployed-prompt-audit` is an OPTIONAL governance capability, distinct
from policy unmanaged-file evaluation ([req-pl-015](#req-pl-015)),
source materialization scanning ([req-sc-015](#req-sc-015)), and
drift checking ([req-pl-014](#req-pl-014)). Concrete paths, native keys, check algorithms
and output serialization are implementation-defined; the following
requirements govern the declared scope, not arbitrary filesystem content.

<a id="req-pl-019"></a>
**[req-pl-019]** A conforming **governance** implementation claiming
`deployed-prompt-audit` MUST identify its supported targets, project
or user scopes, recognized primitive locations and native formats,
prompt checks and intentional exclusions in its conformance statement.
The declared profile MUST include at least one prompt-bearing location
or field and one specified content check. A workspace with no matching
content may nevertheless have complete, empty coverage.
Within that declared profile, the implementation MUST:

(a) discover recognized deployed primitives independently of ownership
records, including untracked content and shared native configuration in
the declared scope, using the same target location and format definitions
as the Consumer deployment implementation identified by its conformance
statement. A Governance implementation may consume those definitions
from another implementation; claiming this capability does not require
implementing deployment or claiming the Consumer class;

(b) distinguish discovery from prompt-check applicability: check
prompt-bearing text, including decoded native prompt fields, while
reporting recognized command-only hooks as not applicable to prompt
checks, without treating their commands or executable bodies as prompts;

(c) report incomplete coverage, with an affected location and reason,
when a recognized surface cannot be read or interpreted, including an
unsupported native format or version; terminate the audit non-zero for
incomplete coverage in default and CI modes, even without policy; and

(d) distinguish coverage from content findings in its reports, identify
native prompt findings by field location, distinguish decoded prompt
coordinates from physical file coordinates, and render untrusted
locations and diagnostics as literal text rather than active markup
or display-control characters in human-facing output.

A valid non-prompt entry does not fail this capability by itself.
Unrelated files outside the declared primitive scope are not incomplete
coverage merely because they were not inspected. These rules do not
change hash verification, executable trust or drift policy.

<a id="req-pl-020"></a>
**[req-pl-020]** A conforming **governance** implementation claiming
`deployed-prompt-audit` MUST treat discovery as read-only evidence, not
as ownership, execution approval or permission to remediate. It MUST
NOT execute hooks, follow symlink files or directories, or widen traversal
to unrelated transcripts or user configuration to perform that audit.
If it offers automatic prompt-content remediation, it MUST preserve
shared native configuration, user-scoped prompt content, and content
outside the project root rather
than rewriting or deleting them, report affected protected locations
for manual review, and fail a remediation request that would touch such
content before writing any selected content. User-scoped content remains
protected even when the user's home directory is the deployment traversal
root. This automatic-discovery capability does not redefine a separately
documented operation on an explicitly selected individual file.
Existing ownership and
integrity checks, including [req-pl-016](#req-pl-016), remain applicable;
this capability grants no additional mutation authority.

### 6.9 Conformance requirements (governance)

This section's normative statements are:

- Governance: [req-pl-001](#req-pl-001), [req-pl-002](#req-pl-002),
  [req-pl-003](#req-pl-003), [req-pl-004](#req-pl-004),
  [req-pl-005](#req-pl-005), [req-pl-006](#req-pl-006),
  [req-pl-007](#req-pl-007), [req-pl-008](#req-pl-008),
  [req-pl-009](#req-pl-009), [req-pl-010](#req-pl-010),
  [req-pl-011](#req-pl-011), [req-pl-012](#req-pl-012),
  [req-pl-013](#req-pl-013), [req-pl-014](#req-pl-014),
  [req-pl-015](#req-pl-015), [req-pl-016](#req-pl-016),
  [req-pl-017](#req-pl-017), [req-pl-018](#req-pl-018),
  [req-pl-019](#req-pl-019), [req-pl-020](#req-pl-020),
  [req-pl-021](#req-pl-021), [req-pl-022](#req-pl-022).

---

## 7. Dependency resolution

### 7.1 Reference kinds

A consumer MUST classify every dependency declaration into exactly
one of the following five reference kinds, evaluated in the order
listed:

1. **local** -- `local-path-form` strings or object entries lacking
   a `git:` and `id:` key with a `path:` to the filesystem.
2. **registry** -- object entries with `id:` and (implicit or
   explicit) `registry:`.
3. **git-semver** -- object or string entries whose `ref:` value
   matches a semver-range pattern (for example `^1.2.0`, `~2.0`,
   `>=1.0,<2.0`).
4. **git-literal** -- git URL or shorthand with a literal `ref:`
   (commit SHA, tag, branch).
5. **marketplace** -- non-normative in 1.0.0; producer-side
   authoring artifact only. A consumer that resolves marketplace
   references binds their names per [Section 4.2.5](#425-marketplaces).

<a id="req-rs-008"></a>
**[req-rs-008]** A conforming **consumer** implementation MUST
classify every dependency by the priority above as a deterministic
function of the entry alone (no remote calls, no implementation
defaults). Two conforming consumers presented with the same entry
MUST produce the same kind classification.

### 7.2 Resolution algorithm

<a id="req-rs-001"></a>
**[req-rs-001]** A conforming **consumer** implementation MUST
resolve dependencies by **breadth-first** traversal of the
dependency tree, in the **declaration order** of each manifest.
When the same package identity (`<owner>/<repo>` or registry
identity) is reached via multiple constraint paths (a "diamond"),
the consumer MUST apply the following tri-modal policy:

1. **Intersection-pick (default).** The constraints considered for an
   identity are the version ranges on every edge to it that the install
   has seen in any pass, including an edge declared by a release later
   re-selected away or by an identity outside the final resolution. A
   range, once seen, stays considered for the rest of the install. For
   an identity that at least one range edge reaches, a release is a
   candidate tag (Section 7.3,
   [req-rs-002](#req-rs-002)). An identity
   reached only by literal requirements lists no candidate tags: it
   resolves as a git literal does, to the commit its literals name (a
   tag, including a non-semver tag, or a commit no tag names), and
   literals that name one commit select that commit. The consumer MUST
   list an identity's candidate tags at most once per install and MUST
   use that one list for its first selection and for every re-selection.
   A pre-release candidate satisfies a constraint only when that
   constraint's own edge opts in under the Section 7.3.1 pre-release
   rule; one edge's opt-in does not extend to another edge. When at
   least one release satisfies every considered constraint, the consumer
   MUST select the highest such release (Section 7.3.1 precedence, with
   ties broken per [req-rs-014](#req-rs-014)).

   **Traversal.** The install runs as one or more passes. Each pass is a
   breadth-first traversal over one first-in, first-out queue of edges,
   starting from the root manifest's edges, which are enqueued first in
   declaration order. When a dequeued edge reaches an identity with no
   selected release in the pass, the consumer MUST select that identity
   at that point from the constraints considered so far, or, for an
   identity re-selected in an earlier pass, MUST take its re-selected
   release; it then enqueues the selected release's manifest edges, in
   declaration order, at the tail of the queue. A pass ends when its
   queue is empty. The queue order MUST NOT depend on fetch completion
   order or concurrency. After a pass, the consumer checks the pass's
   range and literal edges in queue order: the first edge whose range or
   literal excludes its identity's selected release is the pass's
   **excluding edge**. An edge is **seen** in a pass when its queue
   position is at or before the pass's excluding edge, or, in a pass
   with no excluding edge, when the pass dequeues it; an edge after the
   excluding edge is not seen in that pass. Note (informative):
   exclusions are checked after each pass, so an unavailable dependency
   of a release that a later re-selection would drop fails the install
   closed; checking exclusions as edges are dequeued is a possible
   additive loosening after 1.0.

   **Cycles.** Cycle detection applies to the final selection: when the
   final pass's edges among the selected releases form a cycle, the
   consumer MUST refuse the install with a diagnostic naming the cycle,
   including when two root-declared identities each require the other.
   A cycle that appears only in an earlier pass, or only in the subtree
   of a node for an edge to an identity whose selection another edge's
   node wins (a losing duplicate, whose release is not selected), does
   not refuse.

   **Literal requirements.** An edge that names a tag or a commit
   instead of a range is a literal requirement on the identity; once
   seen in any pass, it stays considered like a range. It admits only
   the release that tag names, or the release whose commit it names
   (compared by commit). Every selection and re-selection MUST honour
   every literal requirement seen so far as well as every considered
   range. When no candidate satisfies all of them, or the literals on an
   identity reached only by literals name different commits, the install
   MUST fail closed under clause 2, naming each range and literal with
   its chain.

   **Re-selection.** When a pass has an excluding edge, the consumer
   MUST re-select that edge's identity alone: it selects the highest
   release satisfying every considered constraint, that is, every range
   and literal seen in this pass and in every earlier pass, and that
   release is strictly lower than the previous selection. The consumer
   then MUST start a new pass from the root manifest's edges, with every
   identity re-selected so far held at its re-selected release. After a
   pass with no excluding edge, the consumer MUST also check every
   selection against every range considered from earlier passes, and a
   selection such a range excludes is re-selected the same way. A
   release selected under a literal requirement, and any release in a
   frozen install, is never re-selected: an excluding edge for it fails
   the install closed under clause 2. Because the candidate tag list is
   fixed for the install, the considered constraints only grow and the
   previous release is now excluded, each re-selection selects a
   strictly lower release. A release replayed from the lockfile
   ([req-lk-009](#req-lk-009)) is not selected
   under this clause: when an excluding edge or a considered range
   excludes it, its replay ends (see Replay), and a non-frozen install
   then selects the identity under this clause, which can select a
   higher release. That happens at most once per identity, and every
   later re-selection is strictly lower, so the passes terminate and
   never loop. Re-selection does not search another identity's releases;
   another identity is re-selected only when, by this same rule, it is
   the identity of a later pass's excluding edge. The install ends with
   the first pass that has no excluding edge and in which every
   selection satisfies every considered constraint, so every range and
   literal edge of that **final pass** admits its identity's selected
   release. Each selection and re-selection applies the Section 7.3.1
   selection function to the constraints considered at that point. Under
   this schedule, for a given root manifest, release manifests and
   candidate tag lists, the selected releases, and whether the install
   succeeds, MUST NOT depend on fetch order or on the spelling of
   equivalent ranges; this covers selection under this clause, while
   replay equality (below) compares ranges character by character, as
   req-rs-004 does. Note (informative): restarting from the roots
   differs from continuing one queue. With root ranges `>=1.0.0` on A
   and then B, where A@2 requires A `<2.0.0`, A@1 requires B `<2.0.0`
   and B@2 requires A `>=2.0.0`, the first pass re-selects A to A@1, the
   second pass re-selects B to B@1 (its excluding edge, A@1's B
   `<2.0.0`, comes before B@2's A `>=2.0.0`, which is not seen), and the
   third pass ends the install with A@1 and B@1. Declaring B first
   instead fails closed under clause 2: B@2's A `>=2.0.0` and A@2's A
   `<2.0.0` leave no release of A that satisfies every range (`>=1.0.0`,
   `>=2.0.0`, `<2.0.0`). Declaration order can change which edges are
   seen, and so the outcome: with root ranges `>=1.0.0` on A and B,
   where A@2 requires B `<2.0.0` and B@2 requires A `<2.0.0`, declaring
   A first selects A@2 and B@1, and declaring B first selects A@1 and
   B@2.

   **Final resolution.** The **final resolution** is the set of
   identities the final pass reaches, each at its selected release. A
   chain is **live** when every edge on it is an edge of the final pass;
   a range on an edge that is on no live chain is a **discarded range**.
   An identity selected in an earlier pass but not reached by the final
   pass MUST NOT be deployed, MUST NOT be recorded in the lockfile and
   MUST NOT be named as any row's `resolved_by`. Every range seen,
   including a discarded range and a range an excluded identity's
   release declared, stays considered for selection. Note (informative):
   a range seen only through such an identity can still fail the install
   under clause (2).

   **Forcing chain.** Chain order is the order in which the traversal
   above dequeues each chain's final edge (for attribution, in the final
   pass), over every chain whose final edge was seen, and "shallowest,
   then first" names the earliest chain in that order. Only live chains
   are attributed, and of those only the **attributable chains** of an
   entry: the live chains whose final edge is declared by the selected
   release of an identity whose `depth` is one less than the entry's
   `depth`, so that following `resolved_by` from any entry reaches a
   root-declared entry ([req-pl-018](#req-pl-018)
   clause (g)), even in a cyclic graph. Let N be the lowest-precedence
   release above the selected release that satisfies the final-edge
   range of at least one attributable chain. The **forcing chain** is
   the shallowest, then first, live chain whose final-edge range
   excludes N, counting only attributable chains; when no such N exists,
   or no attributable chain's final-edge range excludes it, it is the
   shallowest, then first, attributable chain. A discarded range
   constrains selection but MUST NOT be recorded as `constraint`, and
   its chain MUST NOT be the forcing chain. Choosing the forcing chain
   never changes the selected release: the forcing-chain rule decides
   attribution only, and the selected release is deterministic given the
   declaration order (see the note under Re-selection). For a transitive
   entry the consumer MUST record the forcing chain's parent `repo_url`
   as `resolved_by` (Section 5.2) and the forcing chain's final-edge
   range, verbatim, as `constraint`, so that the two name the same
   chain. A root-declared entry records no `resolved_by` and records as
   `constraint` the range of its first root manifest edge in queue order
   (its own declared range), even when a deeper range forces the
   selected release. A row selected under a literal requirement keeps
   the git-literal lock shape of Section 5.6 (its ref, with no
   `constraint`), whatever ranges also admit the release; when it is
   transitive it records `resolved_by` (Section 5.2) like any other
   transitive row, and [req-pl-018](#req-pl-018) walks it. The range
   recording rules above apply only to a range-selected row. In both cases `depth` (Section 5.2) is the identity's shallowest
   reach in the final resolution, not the forcing chain's depth. Note
   (informative): a discarded range can hold a release below what the
   attributable chains alone would select, and so can a range on a
   deeper chain; the row then names an attributable chain that admits
   the release.

   **Replay** ([req-lk-009](#req-lk-009),
   [req-rs-004](#req-rs-004)): on replay, the
   considered constraints for an identity are rebuilt from the root
   manifest and the manifests of the releases the install selects,
   locked or newly selected; ranges discarded by the install that wrote
   the lockfile are not reconstructed. For an identity reached by more
   than one chain, the locked `constraint` equals the current constraint
   when it is character-equal to the final-edge range of some live chain
   and the locked `resolved_tag` satisfies every considered constraint.
   A replayed row's locked `resolved_tag` is its identity's selected
   release; when a range seen later in the same install excludes it, the
   row is not replayed: a non-frozen install re-selects the identity
   under this clause, and a frozen install
   ([req-lk-006](#req-lk-006)) MUST fail closed.
   A consumer MUST NOT re-resolve against the remote, and a frozen
   install MUST NOT fail, solely because a locked row's `resolved_by`,
   `constraint` or `depth` differs from what this clause records.
   [req-rs-004](#req-rs-004) continues to govern
   root manifest entries: a root-declared range that is not
   character-equal to the locked constraint is drift and is re-resolved;
   this clause's no-re-resolution rule applies to the constraint
   recorded for an identity reached only transitively, or recorded from
   a chain other than the first root edge. When such a row is replayed
   (req-lk-009 otherwise holds for it), a non-frozen install that writes
   the lockfile MUST keep its `resolved_tag`, `resolved_commit` and
   `resolved_at` unchanged and MUST repair its other fields from the
   lockfile and manifests alone, without the candidate tag list: a pair
   that already names one attributable chain is kept, even if another
   chain would also qualify as the forcing chain; any other transitive
   pair, including one that names two different chains or one live chain
   that is not attributable, takes `constraint` from the shallowest,
   then first, live chain whose parent is the locked `resolved_by` and
   that is attributable, or, when no attributable chain has that parent,
   is rewritten to the shallowest, then first, attributable chain; a
   root-declared row drops `resolved_by` and takes the range of its
   first root manifest edge in queue order; `depth` becomes the
   shallowest reach. These repair rules apply only to a range-selected
   row; a literal-selected row keeps the git-literal lock shape of
   Section 5.6 and its `resolved_by`. A frozen replay checks every considered range against
   the locked release, a literal-selected row included, and a mismatch
   fails closed under clause 2. N-based attribution applies when the
   identity is resolved, not when it is replayed. A row that is not
   replayed is resolved and recorded as this clause states.

   Note (informative): the highest release the shallowest, then first,
   chain admits on its own is the selected release whenever it satisfies
   every considered constraint; that chain then excludes N, so it is
   also the forcing chain. A diamond that this chain already satisfies
   therefore resolves to the same release as breadth-first traversal
   alone.
2. **Empty-intersection fail-closed.** If no release satisfies every
   considered constraint, at the first selection or at a re-selection,
   the install MUST fail with a diagnostic stating that no release
   satisfies every range and naming every considered range with its
   root-to-conflict chain, in chain order, and marking each discarded
   range as discarded with the release that declared it, as
   `<owner>/<repo>@<tag>`
   ([req-rs-010](#req-rs-010)). Because the
   diagnostic can be required before the traversal ends, "discarded" in
   it means declared by a release that, at the point of failure, is no
   longer the selected release of its identity; an identity still queued
   and unselected declares no range. The quoted phrase fixes the
   diagnostic's meaning, not its literal text. Silent first-wins
   resolution MUST NOT be substituted.
3. **Nest mode (opt-in).** The manifest MAY declare
   `dependencies.conflict_resolution: nest`, which instructs the
   consumer to allow multiple versions of the same identity
   co-existing under distinct deploy paths (npm-style nesting).
   Nest mode is OPTIONAL in 1.0.0; its on-disk layout normative pin
   is reserved for a later version. In 1.0.0, the on-disk deploy layout for
   `conflict_resolution: nest` is reserved (see
   [Section 4.8](#48-workspaces-reserved-for-a-later-version) and the future
   workspaces semantics). A conforming **consumer** encountering
   `dependencies.conflict_resolution: nest` in a 1.0.0 manifest
   MUST refuse the install with a normative diagnostic naming the
   key as reserved-for-v0.2 and citing this section.

(Amendment 0.1.101, adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

<a id="req-rs-013"></a>
**[req-rs-013]** A conforming **consumer** implementation MUST
refuse to install a 1.0.0 manifest declaring
`dependencies.conflict_resolution: nest`, emitting a normative
diagnostic that names the `conflict_resolution: nest` key as
reserved for a later version and cites
[Section 7.2](#72-resolution-algorithm) clause (3).

<a id="req-rs-010"></a>
**[req-rs-010]** A conforming **consumer** implementation
producing an empty-intersection diagnostic per
[req-rs-001](#req-rs-001) clause (2) MUST format the diagnostic
so that it lists, for each chain, the ordered sequence of
`<owner>/<repo>@<constraint>` entries from the root manifest to
the conflicting entry, separated by `->`. Every range that
[req-rs-001](#req-rs-001) clause (2) names MUST be listed with its
chain, in the chain order [req-rs-001](#req-rs-001) clause (1)
defines, and a discarded range MUST be marked as discarded with the
`<owner>/<repo>@<tag>` of the release that declared it; the
diagnostic MUST be deterministic for a given install plan.
(Amendment 0.1.101, adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

<a id="req-rs-016"></a>
**[req-rs-016]** A conforming **consumer** implementation MUST
preserve a **minimum safe repository identity** through dependency
resolution, every in-memory or persistent cache layer, shared clone
reuse, and materialisation. This identity is an implementation-private
safety boundary, not a wire artifact. It consists of:

1. the literal authority hostname, compared case-insensitively after
   ASCII lowercasing and independently of the Host class or `aliases:`
   equivalence used for credential scope;
2. an explicit non-default port, where `:443` for HTTPS, `:22` for
   SSH, `:80` for HTTP, and `:9418` for git transport are equivalent
   to an absent port; and
3. the complete repository path after first removing all trailing
   U+002F (`/`) characters and then removing at most one trailing
   literal `.git` suffix. Path comparison MUST be case-sensitive by
   default. A dependency with `source: registry`, including one resolved
   through a registry prefix, has case-insensitive
   repository-coordinate segments regardless of host documentation;
   the source rule takes precedence over the host rule. A consumer MUST
   apply that registry rule at every cache layer. For every other source,
   a consumer MAY case-fold paths for a host it documents as
   case-insensitive in its conformance statement (see
   [Section 11.2](#112-how-to-claim-conformance)) only when every cache
   layer applies the same rule. The same source and host rules govern
   policy operands under [req-pl-018](#req-pl-018); repository identity
   and policy matching MUST NOT diverge. Before comparison, a consumer
   MUST NOT percent-decode the path, collapse `.` or `..` segments, or
   coalesce repeated internal slashes; traversal-bearing dependency
   paths remain subject to parse-time rejection.

Credential material in URL userinfo, query strings, and fragments MUST
NOT contribute to repository identity; credential handling remains
subject to [req-sc-007](#req-sc-007). An implementation MAY
over-partition its private cache by non-credential transport context
(for example scheme or SSH username), but MUST NOT omit any minimum
identity component above. This cache identity is distinct from the
manifest canonicalisation in [req-mf-009](#req-mf-009).

Two dependency declarations whose minimum identities differ MUST NOT
share cached source material solely because they use the same ref or
have a common repository-path prefix. A consumer MAY reuse cached
source material only when minimum identity and resolved commit are
equal, or, before a commit is known within one resolution operation,
when the literal ref tokens are character-equal. Identity and ref
equality MUST NOT override a failed integrity check; the consumer MUST
discard or re-fetch material that fails the applicable integrity
obligations in [req-lk-013](#req-lk-013) and
[req-lk-015](#req-lk-015).

<a id="req-rs-006"></a>
**[req-rs-006]** A conforming **consumer** implementation MUST stop
transitive resolution at a configurable depth cap whose default value
is **50**. The Governance class MAY tighten this cap via
`policy.dependencies.max_depth` (see [Section 6.3.1](#631-dependencies)).
Exceeding the cap MUST cause the install to fail with a diagnostic
naming the chain at which the cap was reached.

### 7.3 git-semver resolution

<a id="req-rs-003"></a>
**[req-rs-003]** A conforming **consumer** implementation MUST
classify the `ref:` of any git dependency into one of three kinds:
(a) `semver` -- the ref value parses as a semver range per
[Section 7.3.1](#731-semver-dialect-normative); (b)
`literal` -- the ref value is a commit SHA, a literal tag (matching
`v?\d+\.\d+\.\d+` or a non-semver tag), or a branch name; (c)
`none` -- the entry has no `ref:` at all.

<a id="req-rs-002"></a>
**[req-rs-002]** A conforming **consumer** implementation MUST,
when resolving a git-semver dependency, list the remote git tags of
the repository, dereference annotated tags to their peeled commit
object (lightweight and annotated tags are treated equivalently
thereafter), discard any tag whose name fails to parse under the
semver dialect of [Section 7.3.1](#731-semver-dialect-normative)
without diagnostic, filter the remainder to those matching the
manifest's semver range under the same dialect, and pin the
**highest** matching tag in the lockfile. Pre-release tags MUST be
excluded from selection unless explicit opt-in is signalled per
[Section 7.3.1](#731-semver-dialect-normative). The selected tag,
the original constraint, and the resolution timestamp MUST be
written per [req-lk-008](#req-lk-008).

<a id="req-rs-007"></a>
**[req-rs-007]** A conforming **consumer** implementation MUST
evaluate every semver range expression in a manifest or lockfile
under the **node-semver** dialect as pinned in
[Section 7.3.1](#731-semver-dialect-normative). No
implementation-defined hedging is permitted.

#### 7.3.1 Semver dialect (normative)

OpenAPM 1.0.0 pins the semver-range dialect to **node-semver**
([https://github.com/npm/node-semver](https://github.com/npm/node-semver))
as its normative reference, with version precedence and pre-release
ordering inherited from **Semantic Versioning 2.0.0** Section 11
([https://semver.org/spec/v2.0.0.html](https://semver.org/spec/v2.0.0.html)).
The conformance oracle for this section is
`tests/fixtures/spec-conformance/resolution/semver-dialect.json`
(see [Section 12.4](#124-fixture-layout-informative)).
The dialect is node-semver with one extension: within a range list, a
comma (with optional surrounding whitespace) separates comparators
exactly as whitespace does, so `A, B` is read as `A B`. Every other
range form follows node-semver. (Errata 0.1.96, adopted in OpenAPM
1.0.0; [req-rs-007](#req-rs-007) is unchanged; see
[Appendix D](#appendix-d-revision-history).)

**Range operators (normative).**

| Operator   | Semantics                                                                                              |
|------------|--------------------------------------------------------------------------------------------------------|
| `^x.y.z`   | Compatible-with-X: matches `>= x.y.z, < (x+1).0.0` when `x > 0`; `>= 0.y.z, < 0.(y+1).0` when `x == 0` and `y > 0`; `>= 0.0.z, < 0.0.(z+1)` when `x == 0` and `y == 0`. |
| `~x.y.z`   | Approximately equivalent: `>= x.y.z, < x.(y+1).0`. `~x.y` (no patch) is equivalent to `>= x.y.0, < x.(y+1).0`. |
| `>=`, `>`, `<=`, `<`, `=` | Comparator-form: standard inequality on semver precedence.                               |
| `x.y.z`, `*` | Wildcard: any version (subject to pre-release exclusion).                                  |
| Range list (comma or whitespace) | Logical AND: `>=1.0.0, <2.0.0` matches versions satisfying both comparators.     |
| `\|\|`     | Logical OR: `^1 \|\| ^2` matches versions satisfying either range list.                                 |
| `x.y.z - a.b.c` | Hyphen range: equivalent to `>= x.y.z, <= a.b.c`.                                                 |

**Build metadata.** Build metadata (anything after `+` in a
version) MUST be ignored for precedence comparisons per semver
2.0.0 Section 10. Two versions differing only in build metadata
compare as equal.

<a id="req-rs-014"></a>
**[req-rs-014]** When two candidate tags have equal precedence
under semver 2.0.0 Section 11 (i.e. they differ only in
build-metadata identifier), a conforming **consumer** MUST select
the tag whose name compares highest under bytewise ASCII ordering
of the full tag string. This rule eliminates non-determinism in
build-metadata ties.

**Pre-release ordering.** Pre-release ordering follows semver
2.0.0 Section 11: numeric identifiers compare numerically, ASCII
alphanumeric identifiers compare lexicographically in ASCII order,
numeric identifiers always have lower precedence than alphanumeric
identifiers, and a larger set of pre-release fields has higher
precedence than a smaller set when all preceding fields are equal.

**Pre-release opt-in (normative).** A pre-release tag (per semver
2.0.0 Section 9) MAY be selected only when **at least one** of the
following is true:

1. The manifest range expression itself contains a pre-release
   identifier on the same `[major, minor, patch]` tuple as the
   candidate tag (node-semver "include-prerelease in same range"
   semantics). For example, `>=1.2.0-alpha <1.3.0` permits
   `1.2.0-beta` and `1.2.0`, but does NOT permit `1.3.0-alpha`.
2. The manifest dependency entry declares `prerelease: true`
   (explicit opt-in across the whole range).

When neither (1) nor (2) holds, every candidate tag with a
non-empty pre-release identifier MUST be discarded from the
candidate set before highest-match selection.

**`0.x` quirk.** Per semver 2.0.0 Section 4, anything `0.x.y` is
considered unstable; the caret operator narrows accordingly as
defined above (`^0.2.3` matches `>= 0.2.3, < 0.3.0`, NOT
`>= 0.2.3, < 1.0.0`). This is the node-semver convention and is
adopted normatively.

**Determinism.** The selection function is a deterministic
function of (range expression, candidate-tag set, opt-in
signal). Two conforming consumers presented with the same inputs
MUST select the same tag.

### 7.4 Transitive resolution and conflict policy

Conflicts at the **primitive** level (multiple sources providing a
primitive with the same name) are governed by
[Section 8.3](#83-priority-and-conflict-resolution). Conflicts at
the **package** level (multiple resolution paths reaching the same
package identity at different constraints) are governed by
[req-rs-001](#req-rs-001)'s tri-modal policy.

> **Design rationale (non-normative).** The tri-modal policy
> replaces v0's silent first-wins behaviour. Empty-intersection
> fail-closed is the correctness default: a consumer that
> downgrades a dep silently to satisfy a transitive constraint
> produces audit drift the workspace owner did not author. The
> intersection-pick default is conservative; nest-mode is the
> escape hatch for ecosystems that cannot live without parallel
> versions. A later version may introduce
> `policy.dependencies.resolver:` to let Governance pick the mode
> centrally.

A worked example showing primitive- and package-level conflicts
composing:

```yaml
# Manifest:
dependencies:
  apm:
    - acme/foo#^1.2.0     # direct: depth 1, constraint ^1.2.0
    - acme/bar#^2.0.0     # direct: depth 1, constraint ^2.0.0
# acme/bar transitively pulls acme/foo#^1.5.0 (depth 2).
# Intersection of ^1.2.0 and ^1.5.0 is [>=1.5.0, <2.0.0): pick highest
# tag in [1.5.0, 2.0.0) per req-rs-001 clause (1).
# If acme/bar instead pulled acme/foo#^2.0.0, intersection is empty
# and install fails closed per req-rs-001 clause (2).
```

Lockfile fragment for a transitive two-chain case (per
[req-rs-001](#req-rs-001) clause (1), `resolved_by` and `constraint`
name the forcing chain):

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

#### 7.4.1 Per-edge subset merging

Several **edges** can reach one dependency identity: a root manifest
entry plus transitive manifest entries, or several transitive entries.
Each edge can narrow what the consumer deploys from that dependency
with an object-form `skills:` subset ([Section 4.3.2](#432-object-form))
and a consumer-side per-dependency target subset (item (b) of
[req-tg-008](#req-tg-008)). An edge's **selection** is the product of
its skill set and its target set. An omitted skill subset selects every
selectable skill; an omitted target subset selects every target.

<a id="req-rs-018"></a>
**[req-rs-018]** A conforming **consumer** implementation that supports
per-dependency skill or target subsets MUST derive the deployment
selection of a dependency reached by more than one edge from all of
those edges:

1. **Exact pairing.** A selectable skill is selected for a target if
   and only if at least one edge selects both that skill and that
   target. The consumer MUST NOT deploy a skill into a target that no
   single edge pairs with it, even when one edge selects the skill and
   another edge selects the target. It MUST NOT omit a skill-target
   pair that any edge selects.
2. **All absorbs.** An edge that omits an axis selects everything on
   that axis for that edge. A narrower selection on another edge MUST
   NOT reduce it.
3. **Order independence.** The derived selection, and the lock fields
   that record it (`skill_subset`, `target_subset`, and
   `subset_pairings`), MUST be identical for every manifest declaration
   order, edge discovery order, and edge depth. The consumer MUST NOT
   substitute a first-wins or last-wins choice among edges.
4. **Lock recording.** The lock entry MUST record the derived selection
   so that replay, audit, and removal can reconstruct each target's
   skills without re-reading manifests. `skill_subset` records the
   union of selected skill names and `target_subset` the union of
   selected targets; each is omitted when any edge selects all on that
   axis. When those two fields, read as a product, would select a pair
   that no edge selects, the entry MUST also carry `subset_pairings` in
   the canonical form below. Writers MUST omit `subset_pairings` when
   the product of the two fields is exact.
5. **Consistency.** A reader MUST treat a malformed `subset_pairings`
   value, or one whose skill and target unions differ from
   `skill_subset` and `target_subset`, as invalid lock state: a
   non-frozen install re-derives the selection, while frozen install
   and audit fail with a diagnostic naming the dependency. An entry
   without `subset_pairings` denotes the product of its two flat
   fields.
6. **Frozen replay.** Under frozen install, when the selection derived
   from the current manifests differs from the recorded selection, the
   consumer MUST fail before deployment with a diagnostic naming the
   dependency and stating that its subset selection changed. It MUST
   NOT deploy either selection.

**Canonical `subset_pairings` form.** Each element is a mapping with
optional `skills` and `targets` keys, each a non-empty list sorted in
ascending code-point order; an omitted key means all on that axis. The
union of the elements' products equals the derived selection. When the
derived selection includes skills that apply to every target (because
at least one edge omits its target subset), the first element has no
`targets` key and carries those skills. Each further element carries
one complete skill set that some target receives when that set differs
from the first element's skills (or every distinct set, when there is
no such first element), with the sorted list of exactly the targets
that receive it. Elements with a `targets` key are ordered
lexicographically by their `targets` lists (element-wise ascending
code-point comparison; a shorter list sorts before a longer list it
prefixes). Two equal selections therefore canonicalize to identical
data structures. Vendor-extension keys ([req-ext-001](#req-ext-001))
inside `subset_pairings` elements are not part of the canonical form:
writers MUST NOT emit them, and readers MUST treat their presence as a
malformed value under clause 5.

The derived target union is item (b) of [req-tg-008](#req-tg-008);
items (a) and (c) still narrow it, and within the resulting effective
target intersection each target receives only the skills paired with
it. A `skills:` subset narrows skills only. This requirement does not
change dependency identity ([req-rs-016](#req-rs-016)), deduplication,
or `resolved_by` ([req-rs-010](#req-rs-010)). Per-dependency subset
selection support follows the optional-feature disclosure in
[Section 11.2](#112-how-to-claim-conformance).

Example (informative): `acme/a` declares `acme/bundle` with
`skills: [alpha]` and `targets: [claude]`, and `acme/b` declares it with
`skills: [gamma]` and `targets: [copilot]`. `alpha` deploys only for
`claude` and `gamma` only for `copilot`:

```yaml
- repo_url: github.com/acme/bundle
  skill_subset: [alpha, gamma]
  target_subset: [claude, copilot]
  subset_pairings:
    - skills: [alpha]
      targets: [claude]
    - skills: [gamma]
      targets: [copilot]
```

### 7.5 Lockfile replay semantics

<a id="req-rs-004"></a>
**[req-rs-004]** A conforming **consumer** implementation MUST treat
a manifest entry whose `ref:` is a semver range as equivalent to its
locked counterpart (no drift) when, and only when, the locked
`constraint` value is character-equal to the manifest's current
range. Any difference, including whitespace, MUST trigger
re-resolution. For an identity reached by more than one chain, the
manifest's current range is as [req-rs-001](#req-rs-001) clause (1)
Replay defines, and a difference that clause permits in
`resolved_by`, `constraint` or `depth` MUST NOT trigger
re-resolution. (Amendment 0.1.101, adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

<a id="req-rs-015"></a>
**[req-rs-015]** A conforming **consumer** implementation performing a
non-update install (that is, not an `apm update` and not an explicit
`--refresh`/re-resolution invocation) MUST replay a lockfile entry
that records a `resolved_commit` for a git-literal or untagged-branch
entry per [req-rs-003](#req-rs-003) by reusing that recorded commit as the
resolution result WITHOUT issuing a network ref-resolution -- no
commits-API query, no `git ls-remote`, and no clone for ref discovery
(illustrative, not exhaustive) -- for that entry, provided drift
detection against the manifest reference does not require
re-resolution. An advisory `resolved_tag` recorded under
[req-rs-017](#req-rs-017) does not change this requirement's
applicability. Object fetch to materialise content at the
already-resolved commit is not constrained by this requirement. When
the manifest reference for the entry has changed so that the recorded
pin no longer matches (drift -- defined for entries scoped by this
requirement as: the manifest `ref` value is not character-equal to the
lockfile `resolved_ref` for that entry, or the entry has been removed
from the manifest; semver-range drift is governed separately by
[req-rs-004](#req-rs-004)), or under an explicit `apm update` /
`--refresh` invocation ([req-rs-011](#req-rs-011),
[req-rs-012](#req-rs-012)), the consumer MUST re-resolve the reference
over the network as usual. The recorded `resolved_commit` is the
lockfile's resolution anchor ([req-lk-003](#req-lk-003)); content
integrity remains subject to `content_hash` ([req-lk-015](#req-lk-015))
and `resolved_hash` ([req-lk-013](#req-lk-013)).
Notwithstanding the prohibition above, a consumer that holds no
recorded outcome of the reachability verification described here for
the entry's repository identity, the endpoint it would contact and the
commit MUST, before reusing the recorded commit, verify once that the
recorded commit is reachable from a branch or tag of the entry's
origin; the verification MAY use more than one request to the origin,
such as a ref advertisement followed by a fetch limited to commit
objects. Reachable means the recorded commit is the peeled target of,
or an ancestor of, a ref the origin advertises under `refs/heads/` or
`refs/tags/`; no other ref namespace counts, and neither fetchability
of the commit by its identifier nor objects the consumer already holds
establish reachability. When the consumer's own configuration rewrites
the origin URL to another endpoint (Section 7.5.1), that endpoint's
advertised branches and tags answer the verification and the outcome
stands only for that endpoint; an offline cache is not an endpoint for
this purpose. This verification is not a ref-resolution, and not a
remote tag enumeration, for the purposes of this requirement
(including the replay rule of [req-rs-017](#req-rs-017) that cites
it), even when it uses a ref advertisement, and MUST NOT select a
commit other than the recorded one. When the origin is contacted and
no branch or tag of it reaches the recorded commit, the consumer MUST
refuse the entry before fetching or deploying its content, with a
message naming the entry, the commit and a remedy (for example pinning
a commit that a branch or tag of the origin reaches), and MUST NOT
record the commit as verified; refusing an entry is not a change of
the resolution result. When the origin cannot be contacted, the
consumer MUST refuse the entry (fail closed) with a message naming the
entry and stating that one verification with access to its origin is
required, and MUST NOT treat the commit as verified. Refusing an entry
under this requirement fails the operation: the consumer MUST exit
non-zero and MUST NOT rewrite the lockfile. This verification
applies to dependencies fetched from their Git origin. An entry fetched
through a proxy route, whether the dependency reference names the proxy
explicitly or the consumer's own registry proxy configuration routes it
transparently, so that the consumer contacts no Git origin for it, is
exempt from this verification: that route trusts the proxy's upstream
configuration. After a verification that finds the commit reachable, in
an operation that completes and is not a preview, dry-run or read-only
operation, the consumer MUST record the outcome, so that later
non-update replays of that entry issue no ref-resolution or
reachability-verification request for it. The consumer MUST keep the
recorded outcome in consumer-local state keyed by the full commit
identifier, the entry's repository identity
([req-rs-016](#req-rs-016)) and the endpoint contacted (for lookup,
the endpoint the consumer would contact for the entry under its
configuration); it MUST NOT store the outcome in, or read it from, the
lockfile, the manifest or any other file distributed with the project,
and an outcome recorded for one origin or endpoint MUST NOT admit the
same commit for another. A preview, dry-run or read-only operation MAY
verify without recording, and an operation that fails MUST NOT record
an outcome. (Amendment 0.1.79 with the proxy-route
exemption decided on #5021, adopted in OpenAPM 1.0.0; see
[Appendix D](#appendix-d-revision-history).)

> **NOTE (non-normative).** This requirement makes a warm install of
> an already-locked, already-verified reference network-free at the
> resolution step, which is what permits reproducible and
> offline-capable resolution for commit-pinned and branch-tracking
> entries not covered by the semver-range equivalence of
> [req-rs-004](#req-rs-004). For entries scoped by this requirement,
> the reachability verification keeps a replay from pinning a commit
> that no branch or tag of its origin contains; a commit reused under
> [req-rs-004](#req-rs-004), and a commit taken from the manifest when
> the entry is re-resolved, are outside this verification in this
> revision. The recorded outcome reflects the origin at verification
> time and is not revisited. It is local to the consumer: an
> environment without it, such as a fresh CI runner or a cache created
> before this revision, contacts the origin once per origin, contacted
> endpoint and commit, so offline replay needs one earlier replay with
> origin access on that consumer state, or a registry proxy route that
> the consumer's own configuration sets. Discarding the consumer-local
> state makes the next replay verify again.

#### 7.5.1 Mirror resolution

OpenAPM 1.0.0 anchors trust on the recorded `resolved_hash`, not on
the recorded `resolved_url`. This permits enterprise mirrors,
content-addressable proxies, and offline caches to substitute for
the origin URL without lockfile churn.
The first replay of an unverified git commit still needs the contact
that [req-rs-015](#req-rs-015) requires; an offline cache does not
satisfy it.

Registry-class implementations participating in mirror resolution
MUST satisfy [req-rg-001](#req-rg-001) (Registry-class trust
anchor).

<a id="req-rs-009"></a>
**[req-rs-009]** A conforming **consumer** implementation MUST
permit the fetch of a registry-sourced dependency to be satisfied
by **any** registry declared in the project's `apm.yml`
`registries:` block, or by any policy-declared mirror, **provided
that** the bytes returned by the mirror hash to the lockfile's
recorded `resolved_hash`. The `resolved_url` field is advisory in
1.0.0: a mismatch between the mirror URL and `resolved_url` MUST
NOT fail the install when the hash matches. A hash mismatch MUST
fail closed per [req-lk-013](#req-lk-013), regardless of which
registry served the bytes.

> **Editorial note (non-normative).** The mirror-tolerance
> property of [req-rs-009](#req-rs-009) holds against the recorded
> `resolved_hash`, not against bytes reconstructed from the
> upstream source. Mirror operators MUST replicate the original
> archive bytes verbatim; rebuilding the archive on the mirror
> (even from the same source revision) will produce a different
> `resolved_hash` and break the mirror-tolerance guarantee until
> a later version introduces reproducible-build determinism (see
> [Section 1.1](#11-goals-and-non-goals) non-goals).

### 7.6 Diagnostic surface (`deps why`)

<a id="req-rs-005"></a>
**[req-rs-005]** A conforming **consumer** implementation that
exposes a "why is this dependency present" diagnostic command MUST
compute the answer by walking the lockfile **bottom-up** from the
target entry to the root, returning the set of root-to-target chains
that include the target. Chains MUST be returned in lexicographic
order of the root-to-target path tuple. The walker MUST operate
offline against the lockfile alone, MUST be safe against cycles (no
infinite recursion), and MUST produce deterministic output for a
given lockfile.

### 7.7 Update operation

OpenAPM 1.0.0 defines the semantics of an explicit "update"
operation so that two conforming consumers produce the same lockfile
delta from the same inputs.

<a id="req-rs-011"></a>
**[req-rs-011]** A conforming **consumer** implementation that
exposes an `apm update` (or equivalent) command MUST, when invoked
without a package argument, re-resolve every direct dependency.
Dependencies other than full-SHA git-literal entries MUST resolve
against their **current** manifest constraint while leaving that
constraint unchanged, and the consumer MUST rewrite their lockfile
pins to the new highest matching version. A full-SHA git-literal entry
follows [req-rs-017](#req-rs-017) when the consumer offers that update
extension. The consumer MUST re-resolve all transitive dependencies as
a side-effect and MUST honour the active Governance policy's
`require_pinned_constraint` rule ([req-pl-007](#req-pl-007)).

<a id="req-rs-012"></a>
**[req-rs-012]** A conforming **consumer** implementation that
exposes `apm update <name>` MUST scope re-resolution to the named
package and its subtree only, MUST hold every other resolved entry
at its prior pin, and MUST refuse to operate on a frozen install
(see [req-lk-006](#req-lk-006)) without an explicit override
flag. When the named package is a direct full-SHA git-literal entry
and the consumer offers the [req-rs-017](#req-rs-017) extension, that
entry follows req-rs-017; the consumer MUST NOT rewrite a transitive
package manifest.

<a id="req-rs-017"></a>
**[req-rs-017]** A conforming **consumer** implementation that offers
an update extension for a git-literal dependency pinned to a full
hexadecimal commit ID MUST form one candidate set from annotated tags
whose peeled object has been verified as a commit and whose parsed
semantic version has an empty pre-release identifier under
[Section 7.3.1](#731-semver-dialect-normative). A `0.x.y` version with
an empty pre-release identifier remains eligible. The consumer MUST NOT
select a branch or lightweight tag.

A candidate tag name MUST use one of `v{version}`,
`{name}--v{version}`, `{name}-v{version}`, or the bare `{version}`.
For a repository dependency, `name` is the final repository path
component after removing at most one trailing `.git`; for a selected
virtual subdirectory, it is the final non-empty virtual-path component.
The consumer MUST select the candidate with the highest version under
Section 7.3.1 precedence. When candidates have equal precedence, it
MUST apply the bytewise ASCII full-tag-string tie break in
[req-rs-014](#req-rs-014), independently of remote record order. A
winning candidate whose peeled commit equals the current pin is a
no-op.

When the authoritative upstream contains no eligible tag, the consumer
MUST retain the current commit ID, emit a default-visible diagnostic,
and continue resolving other dependencies in the requested update
scope. A transport failure, an invalid or all-zero object ID, an invalid
tag refname, a duplicate tag ref record, or a peeled tag record without
its base record MUST fail the update before any manifest or lockfile
write. An otherwise eligible annotated tag that peels to a tree, blob,
or other non-commit object is also a fatal outcome, not an ignored
candidate. These failures MUST NOT be converted into the retained-pin
outcome.

For a successful replacement, the consumer MUST rewrite only the
direct root-manifest entry's `ref` to the selected peeled commit. The
matching lockfile entry MUST record that same commit in `resolved_ref`
and `resolved_commit`, and MUST record the selected tag in
`resolved_tag` as advisory provenance. The tag does not change the
entry's git-literal reference kind and does not become a trust anchor.
A later non-update install MUST replay the full commit without remote
tag enumeration under [req-rs-015](#req-rs-015). A retained-pin outcome
MUST leave the direct manifest entry and its resolved lock values
unchanged.

A no-argument update applies this rule to every direct full-SHA
git-literal entry. A package-scoped update applies it only to the named
direct entry; ordinary subtree resolution continues, but transitive
package manifests MUST NOT be rewritten. The consumer MUST finish
candidate validation for every scoped direct entry before writing
either the manifest or lockfile. A retained-pin outcome is entry-local
and does not stop unrelated scoped updates. Any fatal outcome named
above aborts the requested update scope and leaves both files
unchanged.

Range-widening update modes (for example `apm update --aggressive`,
which would mutate the manifest's range upper bounds) are
**reserved for a later version**.

### 7.8 Producer release contract

OpenAPM 1.0.0 defines a minimal producer release contract so that
git-semver resolvers ([req-rs-002](#req-rs-002)) bind to the same
artifact every consumer sees.

<a id="req-pr-004"></a>
**[req-pr-004]** A conforming **producer** publishing a git tag
intended for consumption via git-semver MUST ensure that the tag
points at a commit whose `apm.yml` `version` field is equal to the
tag (modulo an OPTIONAL leading `v` prefix). For example, the tag
`v2.3.1` MUST point at a commit whose `apm.yml` contains
`version: "2.3.1"`. The tag name MUST match
`^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-((0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(\.(0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(\+([0-9a-zA-Z-]+(\.[0-9a-zA-Z-]+)*))?$`
(this matches the semver.org 2.0.0 regex modulo the optional
leading `v`). A conforming **consumer** SHOULD verify this
alignment after `git checkout` of the resolved tag and SHOULD emit
a non-blocking diagnostic on mismatch.

<a id="req-pr-005"></a>
**[req-pr-005]** A conforming **producer** publishing release tags
SHOULD sign tags via a publicly verifiable mechanism (for example
sigstore, GPG, or SSH-signed git tags). Signature verification is
not enforced by 1.0.0 consumers; the SHOULD is advisory and feeds
the later-version provenance work (see
[Section 10.12](#1012-publisher-provenance-and-attestations-reserved-for-a-later-version)).

Release publication itself is **out of scope** for the 1.0.0 CLI
surface. The canonical publication flow is whichever tag-and-release
mechanism the producer's git host provides; on GitHub, that is
`gh release create` or the `microsoft/apm-action mode: release`
workflow. No `apm pack --create-tag` or `apm pack --push` surface
is defined by 1.0.0; producers MUST NOT depend on such a surface.

### 7.9 Version withdrawal (reserved for a later version)

Version withdrawal (yank, deprecate, supersede) for published
versions is **out of scope for OpenAPM 1.0.0 and reserved for a later version**.
A future surface will define: `yanked: true` (consumers MUST NOT
select for fresh resolution, MAY honour for existing locks with
SHOULD-warn), `superseded_by: <version>`, and Governance
`refuse_yanked: block | warn | off`. Producers needing withdrawal
semantics in 1.0.0 MUST rely on out-of-band advisories.

### 7.10 Worked example (informative)

A consumer with the manifest:

```yaml
name: web-app
version: "1.0.0"
default_host: github.com
dependencies:
  apm:
    - contoso/security-baseline#^2.0
    - git: https://gitlab.example.com/acme/coding-standards.git
      ref: main
```

resolves to the lockfile:

```yaml
lockfile_version: "2"
apm_version: "0.7.0"
dependencies:
  - repo_url: github.com/contoso/security-baseline
    resolved_commit: "a1b2c3d4e5f6789012345678901234567890abcd"
    resolved_ref: "^2.0"
    constraint: "^2.0"
    resolved_tag: v2.3.1
    resolved_at: "2026-05-10T20:14:00+00:00"
    content_hash: "sha256:0102030405060708091011121314151617181920212223242526272829303132"
    depth: 1
  - repo_url: gitlab.example.com/acme/coding-standards
    resolved_commit: "f6e5d4c3b2a1098765432109876543210fedcba9"
    resolved_ref: main
    content_hash: "sha256:abcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcd"
    depth: 1
```

The example uses `lockfile_version: "2"` even though no
registry-sourced entry is present; per [req-lk-002](#req-lk-002),
this is permitted. Once written as `"2"`, this lockfile MUST NOT
be demoted to `"1"` on subsequent rewrites.

### 7.11 Conformance requirements (resolution)

This section's normative statements are:

- Consumer: [req-rs-001](#req-rs-001), [req-rs-002](#req-rs-002),
  [req-rs-003](#req-rs-003), [req-rs-004](#req-rs-004),
  [req-rs-005](#req-rs-005), [req-rs-006](#req-rs-006),
  [req-rs-007](#req-rs-007), [req-rs-008](#req-rs-008),
  [req-rs-009](#req-rs-009), [req-rs-010](#req-rs-010),
  [req-rs-011](#req-rs-011), [req-rs-012](#req-rs-012),
  [req-rs-013](#req-rs-013), [req-rs-014](#req-rs-014),
  [req-rs-015](#req-rs-015), [req-rs-016](#req-rs-016),
  [req-rs-017](#req-rs-017), [req-rs-018](#req-rs-018).
- Producer: [req-pr-004](#req-pr-004).
- Producer (SHOULD): [req-pr-005](#req-pr-005).

---

## 8. Primitive type system and target matrix

### 8.1 Primitive types

This specification recognises **seven** primitive types: `instructions`,
`prompts`, `agents`, `skills`, `commands`, `hooks`, and `mcp`. A
primitive is a typed unit of agent configuration sourced from one of
the recognised package layouts:

- **APM package** (`.apm/` directory). Primitives live under typed
  subdirectories (`.apm/skills/`, `.apm/agents/`, ...) and are
  hoisted individually into deploy directories.
- **Skill bundle** (`SKILL.md` at root, optionally with `apm.yml` =
  hybrid). The whole directory is copied to
  `<deploy>/skills/<name>/`.
- **Skill collection** (`skills/<name>/SKILL.md` nested). Each
  nested skill is promoted to `<deploy>/skills/<name>/`.
- **Plugin collection** (`plugin.json` / `.claude-plugin/`).
  Artifacts are mapped into deploy directories per the plugin manifest.

<a id="req-pr-006"></a>
**[req-pr-006]** For a Plugin collection, a conforming **consumer**
MUST resolve `plugin.json` `skills` as follows. Only an omitted
`skills` key permits conventional `skills/<name>/SKILL.md` discovery.
A present key MUST be a string or a list of strings and replaces that
discovery: an explicit empty list contributes no skills. The plugin root
is the collection root containing `.claude-plugin/`, not the manifest
directory. Each declared path MUST be relative to that root; every
traversed path component, derived child, and `SKILL.md` MUST remain
within that root and MUST NOT be a symlink. A declared directory
containing a regular `SKILL.md` is one skill named by its final path
component; a declared directory without `SKILL.md` contributes only
immediate child directories containing a regular `SKILL.md`, each named
by its final path component. A missing, unreadable, malformed, escaping,
or symlinked entry MUST contribute no skill, and a consumer MUST NOT
fall back to undeclared root discovery. Consumers MUST canonicalize
accepted paths relative to the plugin root: repeated spellings of one
canonical source deduplicate to one leaf, while every contribution whose
derived leaf name maps to more than one canonical source contributes no
skill. Only the resulting names are eligible for enumeration, selection,
or deployment.

<a id="req-pr-007"></a>
**[req-pr-007]** A conforming **consumer** implementation MUST, when
copying a declared Plugin collection component source, canonicalize the
non-symlink source root selected for that component. A consumer-generated
staging subtree is the materialization root created by the current operation
and every descendant of that root. The consumer MUST prune every such staging
subtree before traversing the source.

A package **exposes selectable skills** when layout resolution identifies a
container for individually addressable named skill entries, whether that
container currently yields zero or more entries. This includes an APM package
with a `.apm/skills/` container, a skill collection, and a plugin collection
with a named-skills container. A skill bundle with `SKILL.md` at its root
deploys as a unit and does not expose selectable skills.

### 8.2 Discovery and source tracking

<a id="req-pr-001"></a>
**[req-pr-001]** A conforming **consumer** implementation MUST
attach a source attribution to every discovered primitive. The
attribution MUST be `local` for primitives sourced from the
project's own `.apm/` directory and MUST be of the form
`dependency:<name>` for primitives sourced from a resolved
dependency.

### 8.3 Priority and conflict resolution

<a id="req-pr-002"></a>
**[req-pr-002]** A conforming **consumer** implementation MUST cause
local primitives to override dependency primitives of the same name
and same primitive type. The conflict MUST be recorded in the
consumer's diagnostic surface and MUST be inspectable by the user.

<a id="req-pr-003"></a>
**[req-pr-003]** A conforming **consumer** implementation MUST
process dependencies in the order they are declared in the manifest
(direct deps first, transitive deps appended in lockfile order).
When two dependencies provide primitives with the same name and
same type, the **first declared** dependency wins; later
dependencies' versions MUST NOT replace the resolved primitive.

#### 8.3.1 Unmanaged skill-file preflight

<a id="req-pr-008"></a>
**[req-pr-008]** A conforming **consumer** that deploys skills as files
MUST, by default and without requiring an opt-in flag, refuse an install
with a nonzero result per clause (b) when its complete effective selected
skill-deployment plan (all skill files the consumer would write during
this install, computed by clause (a)) contains a differing unmanaged
destination file. A differing unmanaged destination
file is an existing file that the consumer's deployment-ownership rules
do not establish as managed and whose raw bytes differ from the exact
bytes the consumer would write at deployment after applying the same
target-specific rendering transforms used for that destination.
A shared directory or skill name alone MUST NOT establish either file
ownership or this conflict.

(a) The consumer MUST inspect the complete selected plan at its
preparation/selection boundary (source selection and effective-target
resolution are complete but native deployment has not begun), including
standalone skills, package
subskills and selected project-local skills, every selected physical
destination, and every supported selected scope. Source selection,
effective targets and authorization decisions MUST be the same for
inspection and deployment. The result MUST NOT depend on target order;
targets sharing one physical destination do not create independent
ownership. Excluded or withheld sources MUST NOT enter the inspected
deployment plan.

(b) A known conflict MUST cause a nonzero result before any native
deployment from the plan, any manifest or lockfile write representing
successful installation of that plan, or collateral cleanup attributable
to the rejected install operation, including retirement of selected or
obsolete dependencies' deployed files. This
preserves the conflicting user file, earlier native bytes, manifest
intent and existing ownership/hash records, including prior partial
installations and repeated attempts. Acquisition and cache/materialization
preparation MAY remain; this requirement does not promise rollback for
arbitrary scripts, later races or unrelated failures. Frozen operations
remain subject to [req-lk-006](#req-lk-006).

(c) The ordinary diagnostic MUST identify the skill, dependency or local
source, conflicting path and affected targets, state refusal and offer
a viable nondestructive correction: for example, renaming the local skill
or an existing valid selection that excludes the conflict. A consumer
auditing this condition MUST distinguish unresolved ownership conflict
from modification of a managed file, preserve native bytes and recorded
state, and MUST NOT recommend an ordinary reinstall as if it could resolve
the unchanged conflict. When the consumer emits machine-readable findings,
they MUST retain that distinction using a distinguishing category or type
in its existing structured output.

This requirement does not prohibit existing identical-content recovery,
grant ownership over ambiguous legacy state, or redefine managed
primitive priority under [req-pr-002](#req-pr-002) and
[req-pr-003](#req-pr-003). Existing explicit destructive replacement
remains an operator choice, not default recovery advice; this amendment
adds no replacement permission or security-scan bypass. It does not
change native-plugin registration, MCP policy, or collision policy for
agents, prompts or instructions.

> **Migration note (non-normative).** Amendment 0.1.53 (issue #3202),
> adopted in OpenAPM 1.0.0, turned warning-and-success on a known
> differing unmanaged skill file into whole-plan refusal; it is not an
> interpretation of the audit-only [req-pl-015](#req-pl-015). Valid
> narrowing or renaming the local skill is the nondestructive migration
> path.

#### Shared-skill preservation (informative)

PR #3313 implements the accepted repair in issue #3288: reinstalling
one package preserves another package's separately owned files in a
shared skill directory. For the exact overlapping managed file, a
direct dependency declared first wins, and among transitive
dependencies the one first in lockfile order (depth, then repository
URL) wins, as [req-pr-003](#req-pr-003) requires (issue #6300); a
frozen install keeps the recorded winner, and a change of winner
prints one notice. Accepting the repair does not adopt a
specification exception. [Errata 2026-12-15]

### 8.4 Target detection signals (normative)

When the user has not specified a target via `--target` or in the
manifest's `targets:` or `target:` field, the consumer auto-detects from
filesystem signals. A declared empty `targets:` list is specified:
auto-detection selects no team target for it ([req-mf-030](#req-mf-030)
clause (a)), and a harness detected in the developer's environment is
personal output under clause (e). The concrete table of per-target detection
signals and deploy roots is published in the non-normative
**"OpenAPM Target Registry v0.1"** companion document (see
[targets-matrix.md](../../reference/targets-matrix/)). Vendors MAY
register new targets without a spec amendment via the
`x-<vendor>-<name>` extension namespace (see
[req-tg-004](#req-tg-004)).

<a id="req-tg-001"></a>
**[req-tg-001]** A conforming **consumer** implementation MUST
honour the per-target detection predicate published in the
registered OpenAPM Target Registry for every spec-registered target
identifier and for every vendor-registered identifier
([req-tg-004](#req-tg-004)). Auto-detection MUST activate a target
**only** when its registered predicate fires; no other filesystem
signal MAY substitute for, or augment, the registered predicate.
A target registered without a detection predicate
MUST NOT be auto-detected and MUST be excluded from the expansion of
`all`; such an **explicit-only** target MUST be selected explicitly
via `--target <name>` or via the manifest's `targets:` or `target:`
field. At 1.0.0 the explicit-only targets are `agent-skills`, `antigravity`, `hermes`,
and `grok-bot`. When no detection signal fires, the consumer MAY fall
back to a `minimal` profile that emits `AGENTS.md` only. The
personal-target sources of [req-tg-019](#req-tg-019) (`--target` naming a
target outside the team set, a choice saved for the working copy outside
version control, the user's configured default, the session marker of a
harness installed in the user's home, a harness folder in the user's
home, and an untracked project folder) are not auto-detection signals:
they select a personal target only, never a team target.

When a project manifest declares neither `targets:` nor `target:`, the
project is a git working copy and the install is at project scope, the
consumer MUST derive the team target set from what the project already
shares through git, instead of from auto-detection: every target the
project-scope deployment records of the committed lockfile name (the
lockfile at `HEAD`; the working-tree lockfile only while `HEAD` holds
none), plus every target whose registered detection predicate fires on
a root marker that git tracks. A marker git does not track never adds a
team target, and a target a committed lockfile records is never dropped.
An empty derived set is authoritative: no team target is selected from
auto-detection or a configured default. When these inputs exist but
cannot be read (git cannot run or report what it tracks, or the
committed lockfile cannot be parsed), the consumer MUST NOT guess a
team set: it selects as if this paragraph did not apply, deploys no
personal target, and says so. While no lockfile exists in the working
copy or at `HEAD`, targets the user names explicitly for the install
are the team set. Outside a git working copy, and whenever `targets:`
or `target:` is declared (`targets: []` included), selection is
unchanged. (Amendments 0.1.89, 0.1.94 and 0.1.103, adopted in OpenAPM
1.0.0; see [Appendix D](#appendix-d-revision-history).)

<a id="req-tg-019"></a>
**[req-tg-019]** When a project's team target set is declared by
`targets:` (the empty list of [req-mf-030](#req-mf-030) included) or
inferred from its committed lockfile and tracked harness folders
([req-tg-001](#req-tg-001)), and the project is a git working copy, a
conforming **consumer** implementation MAY also deploy to targets outside
that set that belong to this developer (personal targets). A personal
target is chosen, first source that names any: `--target` naming a target
outside the team set; a choice saved for this working copy outside
version control; the user's configured default; the session marker of a
harness installed in the user's home; a harness folder in the user's
home; an untracked project folder. A tracked project folder is the team's
signal and never selects a personal target, and a session marker alone
never does. When a consumer deploys personal targets it MUST:

- (a) plan team and personal outputs together before any write; the team
  output wins every collision of destination, native entry or
  harness-visible skill name, and an identical team output is reused, not
  written twice;
- (b) withhold, and name with its fix, a personal output whose destination
  git tracks (merged files included), that would add content to a folder a
  team harness reads, or whose harness does not load git-ignored files;
- (c) write personal output only to a path excluded by a rule that is not
  itself version-controlled, and never edit a shared file, as clause (e)
  of [req-mf-030](#req-mf-030) requires;
- (d) record no personal output in the lockfile, which records the team
  set only (as clause (b) of req-mf-030 does for the empty set); personal
  records live outside version control, per working copy, bound to its
  root identity;
- (e) never change a team verdict (policy, audit, drift) because of a
  personal output whose bytes match what the consumer recorded writing.
  This does not relax organization policy: a policy that governs files
  the lockfile does not record (for example an `unmanaged_files` deny)
  applies to a personal output the user has edited, and to one withheld
  under (a), as to any other such file, and MAY fail the install; the
  team output is never changed;
- (f) when a personal target is removed or its dependency uninstalled,
  delete only files whose bytes match what the consumer recorded writing,
  and keep and name edited ones, under the [req-lk-024](#req-lk-024)
  evidence; native activation for a personal target follows clause (f) of
  [req-mf-030](#req-mf-030).

Outside a git working copy, or with no team target set, there are no
personal targets and selection is as the rest of this section states.
(Amendment 0.1.94, adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

### 8.5 Deploy directory contract (normative)

OpenAPM 1.0.0 establishes `.agents/` as an **ecosystem convention**:
the cross-tool deploy root for primitives shared between targets
that opt into convergence. Per-target deploy roots are published in
the non-normative OpenAPM Target Registry v0.1 companion.

<a id="req-tg-002"></a>
**[req-tg-002]** A conforming **consumer** implementation MUST
deploy primitives only under the deploy root(s) registered for the
active target in the OpenAPM Target Registry. No target's
installer MAY write files outside its registered root(s); writing
outside the registered root MUST be treated as an implementation
defect, not a runtime warning. When two targets register the same
deploy root (for example two targets that both share `.agents/`),
each target OWNS only the file-name patterns documented for that
target in the Registry; `.agents/` is partitioned by subdirectory
(`.agents/skills/`, `.agents/commands/`, `.agents/prompts/`,
`.agents/rules/`, ...)
so that distinct targets do not contend for the same on-disk
patterns.

<a id="req-tg-003"></a>
**[req-tg-003]** A conforming **consumer** implementation MUST
deploy skills to `.agents/skills/<name>/SKILL.md` for every target
that supports the `skills` primitive type, unless the user has
explicitly opted out of skill-convergence via the documented
opt-out switch. This cross-tool convergence ensures a single skill
bundle serves every harness without per-target duplication.

<a id="req-tg-005"></a>
**[req-tg-005]** A conforming **consumer** implementation that deploys
target-native per-file instruction rules MUST honour the registered
rule filename pattern and frontmatter mapping for the active target.
For the `antigravity` target, instruction rules MUST be written under
`.agents/rules/<name>.md`; when the source instruction's `applyTo`
resolves to one or more patterns, the emitted frontmatter MUST represent
those patterns as `trigger: glob` plus a `globs` field, unless the
resolved list is a sole universal pattern. A resolved list is a sole
universal pattern when it contains exactly one pattern and that pattern,
compared before the re-encoding below, is exactly the string `**` or
exactly the string `**/*`; no other pattern is universal, and a list of
two or more patterns is never a sole universal pattern, even when every
pattern in it is `**` or `**/*`. To reduce sources of divergence
in deployed-file content hashes across conforming implementations
(contributing to the canonical-content equivalence check of
[req-lk-012](#req-lk-012)), `globs` MUST be
emitted as a single YAML double-quoted string scalar, whether `applyTo`
resolves to one glob pattern or to several, whose value joins the
resolved patterns in declaration order, duplicates retained, with the
two-character separator `, ` (comma, space); before joining, each
resolved pattern is re-encoded so that every backslash outside a bracket
character class `[...]` is written as two backslashes and every comma
outside brace alternation `{...}` and outside a bracket character class
is written as `\,`, and all other characters, including commas inside
`{...}` or `[...]`, are emitted unchanged; `globs` MUST NOT be emitted as a YAML
sequence. The emitted frontmatter block MUST consist of exactly a `---`
line, the `trigger` line, the `globs` line when present (after
`trigger`), and a closing `---` line, with no other keys, followed by
one empty line and then the instruction body with its leading line
breaks removed. Within the `globs` value every code point above U+007F
MUST be written as a lowercase-hex `\uXXXX` escape (a UTF-16 surrogate
pair above U+FFFF). When `applyTo` is absent or resolves to zero patterns
(for example an empty or whitespace-only string, a separators-only
string such as `,`, or an empty sequence), or is a sole universal
pattern, the emitted rule file MUST
carry a frontmatter block declaring `trigger: always_on` and no `globs`
field. Compile-time deduplication MUST treat
only those files whose names derive from the currently-resolved
instruction primitives (specifically, for each resolved instruction
primitive of name N the derived filename is `.agents/rules/N.md`; the
authoritative set is the lockfile `deployed_files` list when a
lockfile is present, falling back to manifest instruction entries on
first install) as deployed rules; any other `.md` file under
`.agents/rules/` MUST NOT be treated as a deployed rule and MUST NOT
suppress instruction content in `AGENTS.md`.

> **Editorial note.** [req-tg-005](#req-tg-005) names the `antigravity` deploy path,
> frontmatter keys, `trigger` values and `globs` encoding in the normative text rather than delegating
> them to the non-normative Target Registry companion (contrast
> [req-tg-002](#req-tg-002)). This is a deliberate, scoped exception:
> the `antigravity` rules directory shares the `.agents/` root that
> [req-tg-002](#req-tg-002) partitions, so the deduplication and
> non-suppression guarantees above require normative precision about
> the filename derivation. A future revision MAY relocate the concrete
> `antigravity` filename pattern and frontmatter mapping to the
> Registry companion once a cross-target instruction-rule schema is
> registered, retaining only the target-agnostic honour and dedup
> MUSTs here. The `trigger: always_on` block for unscoped rules exists
> because the target discards rule files without a valid `trigger`
> (target rule documentation: https://antigravity.google/docs/rules);
> a sole universal pattern is likewise emitted as `trigger: always_on`
> because the same documentation defines `trigger: glob` as activating
> only when the agent interacts with a file matching a pattern, not on
> every turn as `trigger: always_on` does, and a rule with `globs: "**"`
> was observed not to load as always-on (issue #5551);
> the single-string `globs` encoding tracks that published schema and
> is pinned for [req-lk-012](#req-lk-012) hash reproducibility, so a
> change upstream is handled by amendment under Section 9.
> The target documents no escape for a comma inside a pattern; patterns
> containing brace alternation or an escaped literal comma are emitted
> as specified above, but how the target matches them is not guaranteed
> by this specification.

#### 8.5.1 Lossy agent conversion

<a id="req-tg-006"></a>
**[req-tg-006]** A conforming **consumer** implementation that converts
an agent primitive into a target-native format MUST either preserve each
[source-declared capability restriction](#3-terminology) semantically or
emit an actionable diagnostic. Semantic preservation requires the same
effective capability ceiling (the maximal set of tools, actions, or resources
the restriction permits); a translation that widens, narrows, or cannot
represent the restriction exactly is non-preserving. The diagnostic MUST
identify the source agent and each discarded field and MUST state that exact
preservation failed. For a widening or an unrepresentable restriction, it
MUST state that the generated agent may have broader capability access; for a
verified narrowing, it MUST state that access is narrower than declared. When
several fields are discarded, one diagnostic enumerating all of them or
separate diagnostics for each field MAY be used. The diagnostic MUST appear
in the consumer's default (non-verbose) output and MUST be rendered before
the overall operation returns; this requirement does not mandate a nonzero
exit status. If source agent frontmatter cannot be parsed as a mapping, the
consumer MUST instead emit a default-visible diagnostic stating that
capability restrictions could not be verified before the overall operation
returns.

> **Editorial note.** Concrete target-native encodings for capability
> restrictions are intentionally unspecified in 1.0.0. A future revision
> may register them through the Target Registry companion or the amendment
> process in [Section 9.3](#93-amendment-process) without weakening the
> preservation-or-diagnostic contract above.

<a id="req-tg-009"></a>
**[req-tg-009]** A conforming **consumer** implementation that deploys an
agent primitive into a target-native format with a fixed, enumerable
capability vocabulary MUST fail closed: if any source-declared tool falls
outside the target's approved capability set, the implementation MUST NOT
write the agent's target artifact (zero bytes, no partial file) and MUST
emit an actionable diagnostic identifying the unsupported tool value(s) and
the approved set. This fail-closed evaluation MUST be performed prior to any
content-identity adoption fast-path; an existing on-disk artifact whose bytes
match the source MUST NOT cause an agent with unrepresentable capabilities to
be adopted or retained in the deployed-files record. This gate is evaluated
per agent primitive independently; failure for one agent MUST NOT prevent
deployment of other, vocabulary-conformant agent primitives from the same
dependency or install operation. This evaluation applies only to agents whose
target is included in the effective intersection computed under
[req-tg-008](#req-tg-008); agents whose target is already excluded by that
intersection are not subject to this gate.

> **Editorial note.** The approved capability set for each target is the
> vocabulary enumerated in the OpenAPM Target Registry companion entry for
> that target at the spec version the consumer declares conformance to. A
> conformance test suite MUST pin the exact companion version it validates
> against. A future revision may promote this pinning to a standalone
> normative requirement and define a machine-readable vocabulary schema;
> until then, conformance testing is scoped to the sets published in the
> companion.

<a id="req-tg-015"></a>
**[req-tg-015]** A conforming **consumer** implementation providing the
Codex-native agent conversion capability MUST preserve a
source-declared `model` or `model_reasoning_effort` string value in
its native top-level placement (top-level TOML key) in the generated
Codex agent file, and
MUST leave either field absent from the generated file when it is
absent from the source. This clause does not require or imply
preservation of any other `config.toml`-native key, and does not
define behavior for any other conversion target. A source-declared
`model` or `model_reasoning_effort` value that is not a YAML string
scalar is not subject to preservation under this clause, and the
consumer MUST still emit a diagnostic for it. That diagnostic MUST
identify the field name but MUST NOT include the rejected value.

When that same consumer, converting to the Codex-native format, drops
a declared frontmatter field that is neither a
[req-tg-006](#req-tg-006) capability restriction nor one of the two
fields named above, it MUST emit a diagnostic naming the source agent,
and MUST bound both (a) the number of dropped field names it names
explicitly, and (b) the displayed length of each named field name,
each to a finite, implementation-documented limit (the named-field-name
limit MUST be at least one when at least one field was dropped); each
named field name MUST be sanitized to printable ASCII (U+0020 through
U+007E), replacing or escaping any byte outside that range before
display; the diagnostic MUST NOT include the dropped field's value.
[req-tg-006](#req-tg-006)'s existing capability-restriction diagnostic
is unaffected and continues to apply on its own terms.

> **Editorial note.** `model` and `model_reasoning_effort` select a
> model or reasoning-effort level, not a tool, action, or resource
> ceiling, so they fall outside [req-tg-006](#req-tg-006)'s
> [capability-restriction](#3-terminology) scope and its
> widening/narrowing diagnostic framing. This requirement is scoped to
> consumers that already provide Codex-native agent conversion; it does
> not standardize dropped-metadata handling for any other target, and
> does not introduce a new vendor-namespaced metadata system.
> The two fields are native Codex agent settings; their string values
> are opaque to this specification. This clause does not prescribe
> TOML field ordering or a cross-target diagnostic-output contract.

#### 8.5.2 Post-install compilation guidance

<a id="req-tg-007"></a>
**[req-tg-007]** A conforming **consumer** implementation that completes a
non-dry-run, project-scope install MUST emit a default-visible, actionable
diagnostic before returning when all of the following are true: (a) at least
one package was installed during this operation; (b) the full installed
dependency tree, including packages installed during earlier operations,
contains an instruction primitive; and (c) at least one active target is
classified as requiring post-install root-context compilation in the companion
[target support matrix](../../reference/targets-matrix/#post-install-instruction-compilation).
The diagnostic MUST name the follow-up compilation operation (for example,
`apm compile` or an equivalent) and only the applicable root context output
classes (for example, `AGENTS.md`, `CLAUDE.md`, or `GEMINI.md`) for the active
targets. The consumer MUST NOT emit this diagnostic for a dry run, an
install that installed no package, an installed dependency tree without
instruction primitives, or a target set with no active target classified as
requiring post-install root-context compilation. An unclassified target MUST
NOT trigger the diagnostic by itself.

> **Editorial note.** The presence check covers the consumer's complete
> installed dependency store because a later install can make instructions
> from an earlier dependency newly relevant to an active target. The
> requirement does not prescribe a lockfile field for this check:
> compile-only instruction sources are not necessarily deployed outputs.

#### 8.5.3 Package-declared target restrictions

<a id="req-tg-008"></a>
**[req-tg-008]** For each dependency, a conforming **consumer**
implementation MUST integrate target-scoped primitives only into the
intersection of (a) the project's currently active targets, (b) the
target subset authorized by the consumer for that dependency, and (c)
the dependency package's declared `target:` or `targets:` set when that
set is restrictive. This computed set is the dependency's **effective target
intersection**. The mechanism for (b) is implementation-defined;
when the consumer has no explicit per-dependency authorization
mechanism or subset, (b) adds no restriction.

The package set is restriction-only: it MUST NOT activate a target or
expand either (a) or (b). Omitting both package fields, or including the
universal `all` value, adds no package-side restriction. Scalar and list
spellings under `target:` accept the aliases defined in
[Section 4.2.1](#421-target); `targets:` accepts lowercase identifiers
from the canonical set in Section 4.2.1, the deprecated alias `vscode`
(which a consumer treats exactly as `copilot`, including in recorded
lockfile state, per Section 4.2.1), and the literal `all` sentinel. In
the effective target intersection, a declared set containing `vscode`
restricts deployment exactly as the same set with `vscode` replaced by
`copilot` would, and `vscode` does not activate, add, or remove any
other target.
The `all` token remains a literal no-restriction sentinel and MUST NOT
be expanded to the auto-detectable target set during this intersection.
A null value under singular `target:` is treated as field omission for
legacy compatibility; a consumer MUST reject an empty string or empty
list under singular `target:`. In a dependency package's declaration, an
empty `targets:` list states that package's own team choice under
[req-mf-030](#req-mf-030) and adds no package-side restriction. For a
project manifest that declares an empty `targets:` list, term (a) is the
set of harnesses the developer selects under clause (e) of
[req-mf-030](#req-mf-030). Term (a) also includes the personal targets
that [req-tg-019](#req-tg-019) admits beside any team target set. An
empty `targets:` list in a user-scope manifest is rejected under
[req-mf-030](#req-mf-030). A declaration with both fields (even when
either value is null), a null or empty-string `targets:` value, a
`targets:` token that is not canonical, `vscode`, or `all`, or a
`target:` token that does not satisfy [req-mf-005](#req-mf-005) MUST be
rejected before target-scoped deployment with a diagnostic naming the
invalid declaration or token.

When no explicit package field exists (for this inference an empty
`targets:` list counts as none), a consumer MAY infer an
additional legacy hook-only restriction from the final path component.
The consumer strips the final extension, lowercases the ASCII stem, and
matches either `hooks-<token>` or a contiguous rightmost sequence of
hyphen-delimited tokens immediately before `-hooks`. It resolves that
sequence from right to left against its registered filename-target token
table; unmatched segments terminate the sequence. This filename filter
is applied after the effective intersection and MUST only narrow it. A
consumer MUST NOT infer a package restriction from a generic or otherwise
unmatched filename. Producers SHOULD migrate to explicit `target:` or
`targets:` declarations.
When an update narrows the intersection, consumer-owned merge-based
hook entries and their ownership record MUST be reconciled under
[req-lk-021](#req-lk-021), while entries without the consumer's own
ownership attribution remain preserved. (Amendments 0.1.89 and 0.1.94,
adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

> **Note (non-normative).** Singular `target:` is deprecated (see
> [Section 4.2.1](#421-target)). OpenAPM 1.0.0 keeps the `target:`
> clauses of this requirement and of [req-mf-005](#req-mf-005); the
> removal, no earlier than OpenAPM 2.0.0 and not before the later of
> 2027-02-17 and 90 days after OpenAPM 1.0.0 is published, revises them
> only in the removing release. (Amendment 0.1.99, adopted in OpenAPM
> 1.0.0; see [Appendix D](#appendix-d-revision-history).)

#### 8.5.4 Project-scoped native hook execution

<a id="req-tg-010"></a>
**[req-tg-010]** A conforming **consumer** implementation that deploys a
project-scoped hook into a target-native configuration whose hook command may
be launched with a working directory outside the consumer project MUST anchor
the generated command to the consumer project through that target's portable
project-directory environment variable. The command MUST execute successfully
when that variable identifies the consumer project, MUST preserve the hook's
relative path beneath that project, and MUST NOT embed an absolute consumer
checkout path. For Claude project hooks, such a consumer MUST reject a
hook path containing a dollar sign or backtick, because either character can
cause the target shell to reinterpret a path component.

> **Editorial note.** For Claude project hooks, the portable variable is
> `CLAUDE_PROJECT_DIR` in POSIX commands and `$env:CLAUDE_PROJECT_DIR` in
> PowerShell commands. This requirement permits target-specific command syntax;
> it does not prescribe a shell for other targets.

#### 8.5.5 Agent Plugins v1 native-lifecycle deployment boundary

<a id="req-tg-011"></a>
**[req-tg-011]** A conforming **consumer** implementation MUST treat a
schema-bearing Agent Plugins v1 dependency as opaque at the deployment
boundary unless an applicable target-native lifecycle admits it. Dependency
acquisition, materialization beneath the resolved dependency root, and lock
identity recording MAY occur before that boundary. When the effective target
intersection computed under [req-tg-008](#req-tg-008) does not select an
applicable native lifecycle, the consumer MUST skip deployment of that
dependency and emit one actionable diagnostic, MUST NOT run a legacy primitive
integrator for it, and MUST NOT create target-native registration, settings,
catalog, or ownership state for it. The materialized package and lock state MAY
remain. This skip is
dependency-scoped: ordinary dependencies in the same install MUST remain
eligible for their normal deployment, and a `--dry-run` invocation MUST report
the same per-dependency deployment decision without mutating state.
If an earlier operation registered the dependency but the current effective
target intersection no longer selects that native lifecycle, the consumer MUST
retire the dependency's consumer-owned catalog, activation, and ownership
entries through the rollback unit in [req-tg-013](#req-tg-013).
For a project manifest that declares an empty `targets:` list, the
consumer retires a registration that an earlier operation made for a
team target only under clause (d) of [req-mf-030](#req-mf-030) or
[req-lk-024](#req-lk-024); until then clause (c) of req-mf-030 preserves
it, and the retirement duty above does not apply to it. (Amendment
0.1.89, adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

> **Editorial note.** This requirement governs the deployment boundary
> only. A machine-verifiable consumer lifecycle now exists:
> [req-tg-013](#req-tg-013) defines native registration for a consumer
> that exposes one. "Applicable" is determined from successful Agent Plugins
> schema parsing, the effective target intersection in
> [req-tg-008](#req-tg-008), and the admission gates referenced by
> [req-tg-013](#req-tg-013), not from whether a host binary happens to be
> installed. This requirement still does not itself define that lifecycle, and
> it does not mandate any preferred-default change.

#### 8.5.6 Plugin-root hook command resolution

<a id="req-tg-012"></a>
**[req-tg-012]** When a conforming **consumer** implementation resolves an
implementation-defined plugin-root placeholder in a hook command, it MUST treat
a placeholder enclosed in matching quotation marks and followed by a forward
slash (`/`) or backslash (`\`) path separator outside the closing quote as
equivalent to the placeholder and path enclosed together in one double-quoted
span, regardless of the source quote character. The generated command MUST
preserve balanced quoting, and any environment-variable expression retained in
that command MUST remain live for target expansion. If any
implementation-defined plugin-root placeholder remains unresolved, the consumer
MUST emit a default-visible diagnostic before the operation returns; it MUST
NOT silently deploy the unresolved command.

> **Editorial note.** A plugin-root placeholder has the form `${NAME}`; each
> consumer documents the fixed set of names it recognizes for its targets.
> `${PLUGIN_ROOT}` is an illustrative spelling. For example,
> `"${PLUGIN_ROOT}"/hooks/probe.py` normalizes to
> `"${PLUGIN_ROOT}/hooks/probe.py"`.

#### 8.5.7 Agent Plugins v1 native-lifecycle registration

<a id="req-tg-013"></a>
**[req-tg-013]** A conforming **consumer** implementation that exposes a
machine-verifiable native lifecycle for a schema-bearing Agent Plugins v1
dependency MAY register that dependency with a target-native plugin host when
the acquired and materialized dependency has passed Agent Plugins schema
parsing, the effective target intersection computed under
[req-tg-008](#req-tg-008) selects that host, and the applicable lock-integrity
obligations ([req-lk-013](#req-lk-013), [req-lk-015](#req-lk-015)),
authorized source-plan scan ([req-sc-015](#req-sc-015)), and executable
authorization ([req-sc-009](#req-sc-009), [req-sc-010](#req-sc-010),
[req-sc-011](#req-sc-011), and [req-sc-014](#req-sc-014)) admit the
package. Admission during install,
update, restore, uninstall, and prune MUST NOT locate, invoke, or version-check
the target-native host binary. When the dependency is registered, the consumer
MUST NOT additionally project that package's primitives, so a single dependency
is deployed exactly once. The consumer MUST NOT copy the package into the
target's private plugin state; the registration MUST reference the materialized
package in place beneath the resolved dependency root. A single aggregate
registration per install scope MUST cover both directly declared and
transitively resolved Agent Plugin dependencies that passed the admission
conditions above, without changing their
`depth` and `resolved_by` lockfile fields defined in
[Section 5.2](#52-per-entry-fields).

A consumer MUST exclude from plugin-name claimant selection every Agent Plugin
dependency that did not pass the admission conditions above. It MUST NOT
register such a dependency. Among admitted dependencies that declare the same
plugin name, a directly declared dependency MUST win over a transitive
dependency. Two admitted claimants at the same precedence MUST cause the
aggregate registration to fail with an actionable diagnostic naming both
claimants. A consumer MUST NOT silently repoint a ledger-recorded owner to a
different admitted transitive claimant. An admitted directly declared claimant
MAY replace a recorded transitive owner under the direct-precedence rule, but
the ownership record and registration MUST update in the same rollback unit.
A post-lifecycle reconciliation after uninstall, prune, or restore MAY
downgrade a residual same-precedence or transitive-repoint collision to an
actionable diagnostic so cleanup can continue, but it MUST omit every ambiguous
or changed-owner entry and MUST NOT commit a new owner for that plugin name.

The consumer MUST record registration ownership in consumer-owned state. A
consumer that reserves a marketplace identifier and activation-key suffix for
its generated registration MAY treat that namespace as consumer-owned only
while its exact expected directory-marketplace entry is present or being
created. It MUST refuse an existing conflicting entry that uses the reserved
marketplace identifier before treating the activation-key suffix as owned. Its
ownership record is the primary evidence for later reconciliation and removal.
If that record is missing, the consumer MAY re-adopt an existing entry only
when it is exactly the directory-marketplace entry the consumer would generate.
It MAY then reconcile the reserved activation-key suffix from the aggregate
registration. Its conformance statement MUST identify any reserved marketplace
identifier and activation-key suffix. Registration and removal MUST preserve
unrelated host JSON keys and values semantically; stable JSON serialization MAY
reformat the document. Invalid JSON, including JSONC comments, MUST fail closed
before overwrite. Catalog, ownership-record, and settings writes MUST commit as
one rollback unit so a failed write leaves no partial new registration.
Removal MUST retire only entries in that consumer-owned rollback unit and MUST
preserve settings outside the reserved marketplace identifier and activation
suffix.

> **Editorial note.** "Machine-verifiable" qualifies the consumer lifecycle,
> not the runtime present on an operator's machine. A consumer can qualify
> compatibility at release or build time with a pinned real-host lifecycle
> suite; this implementation uses
> `tests/integration/test_copilot_native_plugin_binary_lifecycle.py`. Operators
> remain responsible for supplying a compatible runtime. In this implementation
> the host is GitHub Copilot CLI, the reserved marketplace identifier is `apm`,
> activation keys use the `@apm` suffix, and the ownership ledger lives under
> `apm_modules`. Manual `*@apm` activation keys are unsupported while the exact
> APM directory-marketplace entry is present because reconciliation owns that
> reserved namespace. This requirement does not prescribe that host, namespace,
> or compatibility version for other consumers.
> A directory-marketplace entry points the host at a generated catalog rooted in
> the materialized dependency directory; it does not copy package content into
> the host's private plugin state.

> **Editorial note (amendment 0.1.65).** For a dependency natively activated
> under the profile in [Section 8.5.11](#8511-native-plugin-activation-profile),
> [req-na-002](#req-na-002) replaces the placement beneath the resolved
> dependency root with the deployed plugin root, and [req-na-004](#req-na-004)
> makes the lockfile the ownership record. All other obligations of this
> requirement still apply.

#### 8.5.8 User-scoped MCP target selection

<a id="req-tg-014"></a>
**[req-tg-014]** A conforming **consumer** implementation that supports a user
installation scope MUST disclose in its conformance statement the user-scope
manifest and lockfile locations and the versioned target-capability declaration
it uses to determine user-scope MCP support. The consumer MUST treat a target
without that declared capability as unsupported.

When the consumer installs an MCP server into a user scope, it MUST resolve the
effective target selection from the first applicable source in this order: an
explicit target selection; a non-empty user-scope manifest restriction that
does not contain the literal no-restriction sentinel `all`; a configured user
default; then user-scope runtime discovery. Once a source selects one or more
targets, the consumer MUST NOT consult a lower-precedence source. Project-scoped
target-detection signals outside the user scope MUST NOT constrain the discovery
step. A manifest `all` token is treated as no restriction and therefore does
not suppress lower-precedence user-scope defaults or discovery.

Before creating or modifying the user-scope manifest, lockfile, or target
configuration for the attempted MCP entry, the consumer MUST partition the
selected targets by the declared user-scope MCP capability. If no supported
target remains, it MUST emit an actionable diagnostic and MUST NOT make a
persistent mutation or fall back to discovery. For a mixed set, the supported
subset MUST become the effective target set; the consumer MUST diagnose every
unsupported target, MUST NOT write its target configuration, and MUST NOT fall
back to discovery. If it persists an explicit mixed selection as a user-scope
manifest restriction, it MUST serialize only the supported subset using target
identifiers whose replay selects the same runtimes; it MUST NOT persist an
unsupported member or remap one to a different supported runtime.

#### 8.5.9 Cursor-native hook installation: fail-closed validation and Claude-import coexistence

<a id="req-tg-016"></a>
**[req-tg-016]** A conforming consumer implementation that provides Cursor-native
hook installation MUST fail closed when converting a source-declared hook
configuration into that Cursor-native format: if any source-declared event,
top-level configuration key, or handler field falls outside the vocabulary of
events, top-level keys, and handler fields the implementation accepts for
Cursor-native hooks, the implementation MUST NOT write the Cursor-native hook
artifact (zero bytes, no partial file) and MUST emit an actionable diagnostic
naming the unrecognized value(s). Implementations SHOULD document or
programmatically expose the set of accepted source-format identifiers so that
conformance claims are independently verifiable.

<a id="req-tg-017"></a>
**[req-tg-017]** A conforming consumer implementation that provides Cursor-native
hook installation, when the project or user scope also has a Claude-settings
hook import in effect for the same scope, MUST detect before writing whether
installing or retaining the Cursor-native hook configuration would create or
extend an observable overlap with that Claude-imported hook configuration, for
both install orders (Claude-import-first and Cursor-native-first). On a
detected overlap the implementation MUST reject the write with an actionable
diagnostic rather than merge, redirect, or broaden either side's accepted
input, and MUST NOT alter the Claude import's own settings.

(a) For the purposes
of this requirement, "observable overlap" is a non-empty intersection, after
alias normalization, between the set of (event identifier, handler kind,
handler content) tuples claimed by the Cursor-native configuration and those
claimed by the in-effect Claude-settings import.

(b) Alias normalization maps
each side's source-declared event identifier to the vocabulary of event
identifiers this implementation accepts for Cursor-native hooks (see
[req-tg-016](#req-tg-016)); req-tg-016 leaves that accepted vocabulary
implementation-defined, so this clause does not assert that req-tg-016
itself fixes a concrete alias-to-identifier mapping.

(c) Two entries for the
same event identifier but a different handler kind or different handler
content are not an overlap, since the same event MAY legitimately carry
distinct, independently-triggered handlers on each side; handler-content
comparison is a literal-string comparison performed after this
implementation's existing deployed-package-root substitutions, and it does
not trim whitespace or infer executable- or matcher-level equivalence
between differently-formatted handler commands.

(d) Declared source package
ownership is the exception to that content comparison: when the
installing implementation's own internal provenance marker (recorded for
later reinstall/removal cleanup and never written into the Claude side)
already attributes an entry on the Cursor-native side and an entry on the
Claude-imported side to the SAME source package for the same event, that
pairing counts as an overlap regardless of handler kind or handler
content, because that package would otherwise claim two
independently-activated copies of its own hook for the same event.

(e) This
provenance check and the rest of the tuple comparison both apply
identically for both install orders; neither is evaluated only for
Cursor-native-first or only for Claude-import-first.

(f) Absence of a
provenance marker on an entry (for example, because the entry predates
this implementation's tracking, or an externally edited settings file
dropped the sidecar) is not itself malformed configuration and is not
redefined as an overlap; without an established same-package attribution
on both sides, the event falls back to the ordinary (event identifier,
handler kind, handler content) tuple comparison like any other entry.
This implementation's existing fail-closed handling for an actually
unreadable or structurally invalid configuration document is unrelated to,
and not triggered by, ordinary marker absence. This is an APM
consumer-side coexistence policy choice, not a bare event-identifier-only
comparison.

> **Editorial note.** The event vocabulary, the Claude-to-Cursor event
> aliases, and the two-key (`version`, `hooks`) top-level shape this
> implementation validates are drawn from Cursor's own hook reference and
> third-party-hook reference as published at
> `https://cursor.com/docs/hooks` and
> `https://cursor.com/docs/reference/third-party-hooks` (fetched 2026-10-03).
> As with [req-tg-009](#req-tg-009)'s target-native capability encodings, these concrete
> vendor-specific vocabularies are intentionally kept out of the normative
> text above; a future harness implementing the same Cursor-native capability
> may accept a different, equally fail-closed vocabulary as the vendor
> surface evolves. The vendor reference also documents a `prompt` handler
> kind alongside `command`; this note does not assert that the accepted
> vocabulary covers every hook feature Cursor documents, only that whatever
> vocabulary an implementation does accept is enforced fail-closed. The
> rejection in [req-tg-017](#req-tg-017) is an APM consumer-side safety policy, not a
> reflection of Cursor's own documented default: the vendor's third-party-hook
> reference states that when hooks exist in multiple locations "All matching
> hooks from every source run" (merge, not reject). Likewise, the unknown-key
> rejection in [req-tg-016](#req-tg-016) is this implementation's own conservative
> conversion policy; the cited vendor example shows only `version` and
> `hooks` as top-level keys but does not itself document the top-level shape
> as closed to extension.

#### 8.5.10 Cursor universal instruction intent

<a id="req-tg-018"></a>
**[req-tg-018]** A conforming **consumer** implementation that deploys an
instruction primitive for the `cursor` target at project or user scope MUST
write the target-native rule as `<name>.mdc` under the target's `rules/`
directory. When the source instruction's normalized `applyTo` value resolves
to exactly one universal `**` pattern (whether written as a scalar, a
whitespace-padded scalar, or a single-item YAML sequence), the emitted
frontmatter MUST contain `alwaysApply: true` and MUST NOT contain a `globs`
field. For any other non-empty `applyTo` set, including a set that combines
`**` with scoped patterns, the emitted frontmatter MUST NOT contain
`alwaysApply` and MUST encode the source patterns in `globs`. When `applyTo`
is absent, empty, or null, the emitted frontmatter MUST omit both
`alwaysApply` and `globs`.

> **Editorial note.** This requirement pins when a Cursor rule applies, not
> how scoped patterns are serialized; the `globs` representation remains the
> deliberate comma-joined Cursor form. It adds no source frontmatter field and
> does not infer always-on intent from mixed or missing patterns. Native
> semantics follow Cursor's rules documentation
> (`https://cursor.com/docs/rules`): `alwaysApply: true` includes a rule in
> every chat, while `globs` attaches it to matching files.

#### 8.5.11 Native plugin activation profile

This subsection defines when a consumer may install a whole plugin by
declaring it to a target's own plugin loader, instead of projecting the
plugin's primitives into target directories. Part A states what a target needs to offer. Part B states what a consumer that activates plugins this way
guarantees. Part C records, informatively, how known targets qualify.

Terms used in this subsection:

- **Plugin root**: the directory of a resolved dependency that holds the
  plugin manifest and every resource the plugin references by a path
  relative to that directory.
- **Profile root**: `.agents/plugins/` in the project directory at project
  scope, and `.agents/plugins/` in the user's home directory at user scope.
  This is a subdirectory partition of `.agents/` in the sense of
  [req-tg-002](#req-tg-002).
- **Activation entries**: the target's documented marketplace declaration
  (for the native-eligible targets in Part C, Claude Code and GitHub
  Copilot CLI, an `extraKnownMarketplaces` entry) and its documented
  per-plugin enable switch (for those targets, an `enabledPlugins` key of
  the form `<plugin>@<marketplace>`).
- **Natively activate**: deploy a plugin root under the profile root and
  write activation entries so that the target loads that plugin itself.
- **Split install**: deploy a plugin's primitives through the consumer's
  ordinary per-primitive deployment for the target (the per-primitive rules of Section 8 outside this subsection),
  without activation entries.

##### 8.5.11.1 Part A: target requirements (normative)

A target **qualifies** for a scope (project or user) and a client version
when its published documentation, for that scope and version, establishes
all five criteria below. Observed behavior, source code, and undocumented
files are evidence for Part C; they do not establish a criterion.
Published documentation means vendor documentation at a stable URL, or help
text shipped in a cited client version.

- <a id="na-crit-a1"></a>**A1. Documented settings scopes.** The target documents a settings file
  at user scope and at project scope that accepts the activation entries,
  and documents the precedence between those files and any local or managed
  settings layer.
- <a id="na-crit-a2"></a>**A2. In-place directory marketplace.** The target documents a
  marketplace source of type local directory whose listed plugins load from
  their path inside that directory, without being copied into the target's
  private state, and accepts a plugin source path relative to the
  marketplace directory when the marketplace is declared at project scope,
  and, at project scope, documents how a relative directory path in the
  marketplace declaration resolves.
- <a id="na-crit-a3"></a>**A3. Declarative enable.** The target documents a per-plugin enable
  switch keyed by plugin and marketplace, such that a plugin listed by a
  declared A2 marketplace and switched on loads at a session start in a
  trusted scope, with no install command, RPC call, or interactive step
  other than the target's own trust prompt.
- <a id="na-crit-a4"></a>**A4. No automatic update of directory sources.** The target documents
  that it does not fetch, refresh, or replace plugin content from a local
  directory source on its own. Loaded content changes only when the
  directory content changes.
- <a id="na-crit-a5"></a>**A5. Documented cross-target reading.** When the target reads settings
  or catalog files at a scope that another target also reads, the target
  documents which of those files it reads and the precedence between them
  and its own files. A target that reads no other target's files at that
  scope meets A5. At project scope, a target that documents which other
  target's files it reads but not the precedence also meets A5 for a
  consumer that discloses, in its conformance statement, the file priority
  it verified against a cited client version, with a conformance test that
  runs that client where it is installed and skips where it is not
  (amendment 0.1.74).

<a id="req-na-001"></a>
**[req-na-001]** A conforming **consumer** implementation that natively
activates plugins MUST do so only for a target that the effective target
intersection of
[req-tg-008](#req-tg-008) selects, and only at a scope and client version for which
that target qualifies under criteria A1 to A5. A target whose qualification
is unknown does not qualify. The consumer MUST disclose in its conformance
statement each target and scope it natively activates, the oldest client
version it qualified, and the published source it relies on for each
criterion. The consumer qualifies the client versions it discloses, and the
operator supplies a compatible client; the consumer is not required to
detect the installed client version, and [req-na-003](#req-na-003) forbids
doing so during lifecycle operations.

> **Editorial note.** Each criterion names a capability that at least one
> target already documents:
> A1, Claude Code settings precedence
> (`https://code.claude.com/docs/en/settings-reference`) and GitHub Copilot
> CLI settings files (`https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference`);
> A2, Claude Code in-place plugins
> (`https://code.claude.com/docs/en/plugins/loading`, "In-place and copied
> plugins") and Copilot CLI path-sourced plugins that "load live from their
> real directory"
> (`https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-plugin-reference`);
> A3, Claude Code project marketplaces, where contributors need no install
> when a local `directory` or `file` marketplace lists the plugin with a
> relative-path source (`https://code.claude.com/docs/en/plugins/org`), and
> Copilot repository settings, where plugins "are installed if missing and
> turned on" once the folder is trusted (`copilot help config`, GitHub
> Copilot CLI 1.0.114);
> A4, Claude Code in-place plugins, which load the current source files at
> every session start (`https://code.claude.com/docs/en/plugins/loading`),
> and Copilot CLI, which auto-updates only the built-in `awesome-copilot`
> marketplace and ignores a repository-level `autoUpdate`
> (`https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-plugin-reference`);
> A5, Copilot CLI, which documents that it reads a repository's
> `.claude/settings.json` and `.claude/settings.local.json` and never
> `~/.claude/settings.json`
> (`https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference`).
> Sources were read on 2026-11-19.

##### 8.5.11.2 Part B: consumer guarantees (normative)

<a id="req-na-002"></a>
**[req-na-002]** A conforming **consumer** implementation that natively
activates plugins under [req-na-001](#req-na-001) MUST derive the set of
activated plugins at a scope only from the lockfile it writes or replays
for that scope. For each activated plugin it MUST deploy exactly the plugin
root covered by the approval in [req-na-005](#req-na-005), copied from the
locked and materialized bytes, to `<profile root>/<plugin>/`, where
`<plugin>` is the plugin's declared name. The consumer MUST refuse, before
any write and with an actionable diagnostic naming the plugin, a declared
name that is empty, begins with `.` (which covers `.`, `..`, `.git`, and
`.claude-plugin`), ends with `.` or a space, or contains `/`, `\`, `@`,
`:`, or a byte in the range 0x00 to 0x1F or equal to 0x7F, and two plugins
activated at one scope whose names are equal under Unicode default case
folding. Among plugins activated at one scope that
declare the same name, the claimant selection of [req-tg-013](#req-tg-013)
applies whatever the plugin format. The consumer MUST verify, without
following symbolic links, that each deployed path resolves inside the
profile root. A plugin whose manifest references a path that resolves
outside its directory has no plugin root and MUST NOT be natively
activated. It MUST record in the lock entry (the `native_plugin` field of
[Section 5.2](#52-per-entry-fields))
the deployed plugin root and one root digest covering the path, bytes, and
executable bit of every file in that root, and MUST treat a deployed root
whose recomputed digest differs from the recorded one as drift under [Section 5.5](#55-drift-and-integrity-model); its drift
diagnostic MUST name the plugin and the expected and observed root digests.
The root digest is a hash envelope of the form `sha256:<hex-lowercase>`
defined by [req-lk-016](#req-lk-016). It is the SHA-256 of the
concatenation, over every regular file in the plugin root except any file
whose relative path has a component equal to `.git`, at any depth, and
except every file whose relative path has a first component equal to `apm.yml` or `.apm` (which covers a root `apm.yml` file and every file under a root `.apm/` directory),
whether or not the consumer generated them, taken in ascending byte-wise order of the file's POSIX relative
path encoded as UTF-8, with no Unicode normalization, of: that relative
path, one NUL (0x00) byte, one byte `x` (0x78) when the file is
owner-executable or `-` (0x2D) otherwise, and the 32-byte raw SHA-256 digest
of the file's bytes. File bytes are not line-ending normalized, unlike
[req-lk-012](#req-lk-012). At project scope, where the deployed plugin
roots and the lockfile are project files shared between machines, the
recorded root digest MUST omit the executable-bit byte, so it equals the
approval digest construction of [req-na-005](#req-na-005); the consumer
MUST still compare the deployed root with the materialized source under the
executable-bit-including construction on the machine that deploys it,
before it writes activation entries, and MUST NOT record that comparison in
the lockfile (amendment 0.1.74). Files so excluded MUST NOT be deployed under the
profile root, and a plugin whose manifest references an excluded path MUST
NOT be natively activated. A symbolic link anywhere in the
plugin root makes that root ineligible for native activation. A plugin
that is ineligible under this requirement MUST be handled as
[req-na-006](#req-na-006) handles a target that does not qualify: it is
split-installed or refused, subject to [req-tg-011](#req-tg-011), with a
default-visible diagnostic that names the plugin and the reason, and never
skipped silently. It MUST NOT
deploy other content of the resolved package there. It MUST generate `<profile root>/.claude-plugin/marketplace.json`
listing exactly the activated plugins at that scope, each with a source
path relative to the profile root and no remote source. The consumer MUST
NOT declare the resolved dependency root to a target as a marketplace for
such a plugin. At project scope the deployed plugin roots and the generated
marketplace file are project files, and the consumer MUST NOT add them to a
version-control ignore file. For a schema-bearing Agent Plugins v1
dependency activated under this subsection, the deployed plugin root takes
the place of the materialized package beneath the resolved dependency root
in the in-place reference obligation of [req-tg-013](#req-tg-013).
For a project manifest that declares an empty `targets:` list, clause
(f) of [req-mf-030](#req-mf-030) forbids project-scope native activation,
as it does for a personal target under [req-tg-019](#req-tg-019)
(amendment 0.1.94), and clause (c) preserves a prior `native_plugin`
record byte for byte; the deployed plugin roots and the generated
marketplace file that such a record names stay project files under this
requirement. Until clause (d) of [req-mf-030](#req-mf-030) or
[req-lk-024](#req-lk-024) removes the record, the consumer MUST apply the
root-digest drift check of this requirement to the plugin roots it names,
without writing to them, and MUST report a mismatch with the drift
diagnostic this requirement defines. (Amendments 0.1.89 and 0.1.94,
adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

> **Editorial note.** The root digest is computed over raw bytes, so a
> checkout filter that rewrites line endings in a committed project-scope
> plugin root is reported as drift. At project scope the recorded digest
> omits the executable bit (amendment 0.1.74), so a teammate's checkout on
> a file system that does not carry the bit, or with Git's file-mode
> tracking off, still matches the committed lock; the bit is compared on
> the deploying machine between the materialized source and the deployed
> root instead. At user scope the lock is per-machine and the recorded
> digest keeps the bit.

<a id="req-na-003"></a>
**[req-na-003]** A conforming **consumer** implementation that natively
activates plugins MUST declare them only by writing the target's
documented activation entries into the settings file the target documents
for that scope under A1. The marketplace declaration MUST be a local
directory source that points at the profile root. At project scope the
declaration MUST use a relative path, resolved as the target documents
under A2, and MUST NOT use an absolute path. The consumer MUST NOT
write any other settings key for this purpose, MUST NOT write the target's
private state (including plugin caches and installed-plugin or
known-marketplace registries), and MUST NOT write trust decisions or update
settings such as `autoUpdate`. During install, update, restore, uninstall,
and prune, it MUST NOT locate, invoke, or version-check a target-native
binary, CLI, or RPC endpoint in order to activate, register, or remove a
plugin.

<a id="req-na-004"></a>
**[req-na-004]** A conforming **consumer** implementation that natively
activates plugins MUST compute the activation entries, deployed plugin
roots, and generated marketplace entries it owns at a scope only from the
previous and the next lockfile for that scope, together with the expected
marketplace source binding (the marketplace name and the profile-root path
it points at). It MUST add what the next lockfile requires and MUST remove
only what the previous lockfile produced with the same binding. It MUST
preserve every other settings key and value semantically, MUST write an
enable value of `true` only when that key is absent, and MUST NOT change an
existing `false` enable value or remove a key whose value is `false`, except
that at project scope, in the settings file of a target that also reads
another target's settings file at lower priority, the enable key of a
plugin the consumer declares to that other target is the consumer's own:
it writes `false` there when the plugin's effective targets exclude the
reading target, and changes or removes that key as those targets or the
lockfile change (cross-target suppression, amendment 0.1.74). When
the previous lockfile is missing or unreadable and the settings file
already holds an entry under the consumer's marketplace name, the consumer
MUST report that in an actionable diagnostic, MUST NOT remove any existing
activation entry, and MAY add what the next lockfile requires; a first
activation with no such entry needs no diagnostic. When the binding has
moved (the expected marketplace name or profile-root path differs from the
binding the previous lockfile's entries were produced under, recorded as
`native_plugin.marketplace` per [Section 5.2](#52-per-entry-fields)), or an entry
under the consumer's marketplace name points at a different source, the
consumer MUST report the conflict in an actionable diagnostic, MUST NOT
write, delete, or overwrite any activation entry under either name, and
MUST NOT declare another marketplace that points at the same profile root
while an entry under the previous binding remains. A settings file the consumer
cannot parse MUST fail closed before any overwrite. Settings, generated
marketplace, and deployed-root writes for one operation MUST commit as one
rollback unit, so a failed operation leaves no partial new activation. The
consumer MUST NOT create a receipt, ledger, or other ownership file for
native activation; for a dependency in scope of [req-tg-013](#req-tg-013),
the lockfile is the consumer-owned ownership record that requirement
names. Under the profile root the consumer owns only the plugin roots that
the previous or next lockfile produced and the generated marketplace file;
it MUST NOT modify or remove any other entry there. A directory at
`<profile root>/<plugin>/` that the previous lockfile did not produce is not
owned: the consumer MUST NOT overwrite it unless its recomputed root digest
equals the one the next lockfile records, and otherwise MUST refuse, before
any write, with an actionable diagnostic that names the plugin and the
path.

<a id="req-na-005"></a>
**[req-na-005]** A conforming **consumer** implementation that natively
activates plugins MUST write an
enable value of `true` for a natively activated plugin only when an
approval covers the content of its plugin root, identified by the approval
digest of that root rather than by package name, version label, or source
location, and the lock-integrity obligations
([req-lk-013](#req-lk-013), [req-lk-015](#req-lk-015)), the authorized
source-plan scan ([req-sc-015](#req-sc-015)), and executable authorization
([req-sc-009](#req-sc-009), [req-sc-010](#req-sc-010),
[req-sc-011](#req-sc-011), and [req-sc-014](#req-sc-014)) admit it, whether
or not it is a schema-bearing Agent Plugins v1 dependency. The approval
mechanism is the consumer's own; it MUST be bound to the approval digest and
disclosed in the consumer's conformance statement. The approval digest is
the [req-na-002](#req-na-002) root digest construction over the same file
set, order and encoding, with the executable-bit byte omitted: for each file,
its relative path, one NUL (0x00) byte, and the 32-byte raw SHA-256 digest of
its bytes. Like the root digest, it is a `sha256:<hex-lowercase>` envelope as defined by [req-lk-016](#req-lk-016); it is distinct from the root digest recorded as `native_plugin.fingerprint` ([Section 5.2](#52-per-entry-fields)), and a recorded root digest is not an approval. Files that [req-na-002](#req-na-002) excludes from the root digest are outside the approval digest as well, so an approval never covers them. It binds paths and bytes only, so an approval recorded on one
operating system still covers the same content on another whose file system
does not carry the executable bit. The [req-na-002](#req-na-002) root digest,
which includes that bit, still gates integrity between the materialized
source, the deployed root, and the lock. When no such approval
covers the content of a plugin the consumer would natively activate, the
consumer MUST NOT deploy that content under the profile root,
MUST NOT declare it to any target, MUST NOT declare it in a disabled state,
and MUST emit a default-visible diagnostic that names the plugin. It MUST
NOT replace a deployed plugin root with content the approval does not
cover. When the next lockfile would pin content that no approval covers for a
previously activated plugin, the consumer MUST either keep that plugin's
previous lock entry (including its recorded plugin root and root digest),
the previously deployed root, and its activation entries unchanged, and
emit a default-visible diagnostic that names the plugin and states that the
update was not applied; or retire the deployed root and its activation
entries in the same rollback unit as the lock write. The written lock MUST NOT record a root digest, or an approval digest if the consumer records one there, for content the consumer did not deploy.

<a id="req-na-006"></a>
**[req-na-006]** A conforming **consumer** implementation that natively
activates plugins under [req-na-001](#req-na-001) MUST NOT natively
activate a plugin for a target and scope that does not qualify under
[req-na-001](#req-na-001), and MUST NOT write that target's private state
or activation entries for it under this subsection. For a plugin it would
otherwise natively activate at such a target and scope, it MUST either
split-install the plugin or refuse it, and in both cases MUST emit a
default-visible diagnostic that names the target, the scope, and the criterion that is
unmet or unknown, identified by its label ([A1](#na-crit-a1) to
[A5](#na-crit-a5)). It MUST NOT split-install a plugin silently, and a
`--dry-run` invocation MUST report the same decision without mutating
state. Where [req-tg-011](#req-tg-011) makes a dependency opaque at the
deployment boundary, that requirement governs instead of split install.
This requirement does not restrict a registration made under
[req-tg-013](#req-tg-013) without native activation as this subsection
defines it, nor a consumer that does not natively activate plugins.

<a id="req-na-007"></a>
**[req-na-007]** A conforming **consumer** implementation that natively
activates plugins MUST give its generated marketplace a name that is
deterministic, stable across clones of the same project at project scope,
where the project is identified by a project identity the consumer
discloses in its conformance statement, different between different
projects, and different between project scope and user scope; at project
scope the name MUST NOT depend on the user, the host, or the absolute
checkout path. Before writing activation entries, it MUST refuse to use a
marketplace name that an existing entry in the target's settings files at
that scope already declares with a different source, and MUST emit an
actionable diagnostic naming that entry.

> **Editorial note.** Claude Code keeps one marketplace registry per user,
> keyed by name. In the 2026-11-19 study, two repositories that declared the
> same marketplace name ran the other repository's SessionStart hook after a
> project switch, which is why [req-na-007](#req-na-007) requires names that
> differ per project. This subsection does not prescribe how the name is
> derived.

##### 8.5.11.3 Part C: target qualification (informative)

The table records how every target in the consumer's target catalog
measures against Part A, from vendor documentation and isolated runs on
2026-11-19: Claude Code, GitHub Copilot CLI and Codex from issue #3094 (see the
[design record](https://github.com/microsoft/apm/issues/3094#issuecomment-7009780973)),
and the other targets from the issue #3922 survey. Catalog target names are in
parentheses where the product name differs.
It is not normative and does not qualify a target for a consumer; a
consumer's conformance statement does that under [req-na-001](#req-na-001).

| Target (client version) | A1 | A2 | A3 | A4 | A5 | Classification |
|---|---|---|---|---|---|---|
| Claude Code (2.1.322) | Met: user, project and local settings files with documented precedence | Met: `directory` marketplaces load in place; relative paths at project scope | Met: relative-path plugins in a local marketplace need no install; a user-scope declaration loaded and ran its SessionStart hook in the first session, with no `claude` command | Met: in-place plugins load current source at every session start | Met: Claude reads no other target's settings | Native-eligible. User scope is delivered by #3290; project scope by #3921 |
| GitHub Copilot CLI (1.0.114) | Met: `~/.copilot/settings.json` and `.github/copilot/settings.json` (and `.local`), with managed settings taking precedence | Met: path-sourced plugins in a local directory marketplace load live | Met: repository plugins are installed if missing and turned on after folder trust | Met: auto-update applies only to `awesome-copilot`; repository `autoUpdate` is ignored | User scope: met. Project scope: Copilot documents reading `.claude/settings.json` and `.claude/settings.local.json` but not the same-key precedence against `.github/copilot/settings*.json`; met under the amended A5 for a consumer that discloses the order `.claude/settings.json` < `.claude/settings.local.json` < `.github/copilot/settings.json` < `.github/copilot/settings.local.json` (later wins), verified against Copilot CLI 1.0.112, an earlier client than the 1.0.114 cited for A1 to A4 (the test skips without the client) | Native-eligible at user scope, and at project scope under the A5 file-priority test (#3921) |
| OpenAI Codex CLI (0.170.0) | Met: user and trusted-project `config.toml` | Not met: Codex installs plugins into its own cache rather than loading them in place | **Not met** (see below) | Unknown | Unknown | Split (fails A3; A2 also not met) |
| Cursor (`cursor`; IDE 3.30.14, agent CLI 2026.11.19) | Not met: plugins are installed into a project or user scope from the UI; the only settings key, user-scope `enabled_plugins` in `~/.cursor/settings.json`, appears only in a CLI changelog entry, with no schema or precedence | Not met: marketplaces are git repositories; local plugins are copied into `~/.cursor/plugins/local` | Not met: marketplace plugins need an Install step; `enabled_plugins` is keyed by folder path, not by plugin and marketplace | Unknown: refresh is documented only for GitHub-imported marketplaces | Unknown for plugin catalogs: hooks read `.claude/settings*.json` and `~/.claude/settings.json`, and skills read `.agents/skills/`, with documented precedence | Split (fails A1, A2, A3) |
| Windsurf, now Devin Desktop (`windsurf`; Desktop 3.14.30825, Devin CLI 3000.14.30821) | Not met: project `.devin/config.json` documents only `permissions`, `read_config_from` and `hooks`; user plugin state is a personal manifest in Devin Cloud | Not met: `devin plugins install --local` links one folder in place, at user scope only; there is no directory marketplace | Not met: `devin plugins install` after sign-in, or an Install step in the UI | Met for `--local` links, which are live; git sources refresh | Met for the documented imports (`AGENTS.md`, `.claude/skills/`, MCP from `.claude/settings.json`, `.cursor/rules/`) under `read_config_from`; plugin catalogs are not covered | Split (fails A1, A2, A3) |
| Gemini CLI (`gemini`; 0.70.0) | Not met: user and workspace `settings.json` have documented precedence, but no key declares or enables an extension | Not met: no marketplace; `gemini extensions install` copies, and `gemini extensions link` loads one directory in place by command | Not met: only `gemini extensions install`, `link` or `enable` establish or enable an extension | Unknown: the scope of `--auto-update` for local sources is not stated | Met: reads no other target's extension or settings files | Split (fails A1, A2, A3) |
| Google Antigravity (`antigravity`; App 2.33.0, CLI `agy` 1.5.13) | Not met: `~/.gemini/antigravity-cli/settings.json` has no plugin keys, and no project settings file accepts plugin entries | Not met: only the official marketplace is accepted, and installs copy into `~/.gemini/config/plugins/`; a folder under `<workspace>/.agents/plugins/` is documented to activate in that project in place | Not met: no per-plugin enable switch; workspace plugins activate by presence | Unknown | Met: documents its reads of `.agents/`, `AGENTS.md` and `GEMINI.md`; Claude plugins are imported once by `agy plugin import`, not read live | Split (fails A1, A2, A3) |
| Kiro (`kiro`; IDE 1.4.236, CLI 3.5.0) | Not met: Powers exist at user scope only (`~/.kiro/powers/`), and no settings key declares or enables a power | Not met: a local folder is imported into Kiro's local registry by an Install step | Not met: needs the IDE Install step, `/powers install`, or `kiro-cli powers install` | Unknown: only a manual "Check for updates" against the remote is documented | Met: reads `AGENTS.md`; no other target's plugin or settings files are documented | Split (fails A1, A2, A3) |
| OpenCode (`opencode`; 2.3.2) | Not met: user, project and managed `opencode.json` have documented precedence, but they take direct `plugins` entries, not a marketplace declaration and enable switch | Not met: no marketplace concept; a local plugin directory loads in place from a path relative to its config file | Not met as defined: no switch keyed by plugin and marketplace, although a `plugins` path entry loads with no install command | Met: `opencode plugin update` skips local plugins | Met: documents reads of `.claude/skills/`, `.agents/skills/` and `CLAUDE.md` with precedence; reads no other target's plugin files | Split (fails A1, A2, A3); its plugin unit is a JavaScript or TypeScript module, not a manifest bundle |
| Grok Build (`grok-build`; 1.0.89) | User scope: met with gaps (`~/.grok/config.toml`, and `enabledPlugins` read from `~/.claude/settings.json`). Project scope: not met; `.grok/config.toml` accepts `[plugins]` names but no marketplace declaration | Not met: local `path` marketplaces exist, but installing a marketplace plugin copies it into `~/.grok/installed-plugins/` | Not met: a declared marketplace installs nothing until `grok plugin install`; in the isolated run a declared directory marketplace, `enabledPlugins` and a trusted folder loaded no plugin | Unknown: session-start auto-update is documented globally, with no statement for local sources | Not met at project scope: reads `.claude/` settings, plugins and marketplaces, `.agents/skills/` and `AGENTS.md`, without documented precedence against `.grok/` | Split (fails A1 at project scope, A2, A3, A5 at project scope) |
| Hermes Agent (`hermes`; 0.23.2) | Not met: one user-scope `~/.hermes/config.yaml`; project-local plugins are documented as not loaded | Not met: plugins are cloned into `~/.hermes/plugins/`; no directory marketplace | Not met: `hermes plugins install`, then enable; `plugins.enabled` is keyed by plugin name only | Met: plugins update only on `hermes plugins update` unless `plugins.auto_apply` is set | Met: documents its `.agents/skills/` and context-file reads with precedence | Split (fails A1, A2, A3); its plugin unit is a Python plugin (`plugin.yaml`) |
| OpenClaw (`openclaw`; 2026.11.6) | User scope: not met as defined; `~/.openclaw/openclaw.json` accepts `plugins.load.paths` and `plugins.entries.<id>.enabled`, with no other layer. Project scope: not met | Not met: marketplaces are install-time sources, and `openclaw plugins install --marketplace` copies into `~/.openclaw/extensions/` | Not met as defined: enable is keyed by plugin id only; in the isolated run a Claude-format plugin directory declared in `plugins.load.paths` and enabled loaded in place with no install command | Met for `plugins.load.paths`, which are operator-managed and skipped by `openclaw plugins update` | Met: reads Claude, Codex, Cursor and Agent Plugins manifests inside a plugin directory in a documented detection order; reads no other target's settings | Split (fails A1, A2, A3) |
| GitHub Copilot app (`copilot-app`; 1.4.3) | Unknown: the app is documented as "built on GitHub Copilot CLI", but its docs do not name the settings files it reads for plugins | Unknown: app docs add marketplaces by GitHub or Git URL; local marketplace folders appear only in the app changelog | Unknown: app docs describe a Browse and Install step | Unknown | Unknown | Unknown (A1 to A5 undocumented for the app) |
| Microsoft 365 Copilot Cowork (`copilot-cowork`; cloud service, docs of 2026-11-18) | Not met: no local settings file; plugins are managed in the Microsoft 365 admin center and a per-user toggle | Not met: plugins are uploaded app packages; Claude plugins are converted on upload | Not met: admin-center or UI upload, or `atk install` | Not applicable: no directory source | Unknown | Split (fails A1, A2, A3) |
| GitHub Copilot for JetBrains IDEs (`intellij`; plugin 1.21.1) | Unknown: managed policy supports `enabledPlugins` and `extraKnownMarketplaces`, but no user or project settings file is documented for JetBrains | Unknown: GitHub's plugin docs do not list JetBrains IDEs among plugin surfaces | Unknown | Unknown | Unknown | Unknown (A1 to A5 undocumented). The consumer's `intellij` target configures MCP only |
| Grok Cloud (`grok-cloud`) | Not applicable | Not applicable | Not applicable | Not applicable | Not applicable | Not applicable: xAI documents no separate Grok Cloud product; the `.grok/skills/` location is documented by Grok Build |
| Grok Bot (`grok-bot`; hosted) | Not applicable | Not applicable | Not applicable | Not applicable | Not applicable | Not applicable: a hosted agent whose plugins are in-app connectors; no settings files or file-based plugin loader are documented |
| Agent Skills (`agent-skills`) | Not applicable | Not applicable | Not applicable | Not applicable | Not applicable | Not applicable: a meta target for the Agent Skills format, not a client |

Codex A3 evidence, 2026-11-19, Codex 0.170.0, isolated `CODEX_HOME`,
trusted project: a hand-written `[marketplaces.<name>]` entry with
`source_type = "local"` is discovered, but `[plugins."<plugin>@<name>"]
enabled = true` leaves the plugin `installed: false`, and a real session
start does not install it. Per the Codex source and plugin documentation, a local plugin is installed
only by `codex plugin add`, a git marketplace upgrade, or the desktop or TUI
plugin browser
(`https://developers.openai.com/plugins/build/plugins`). Codex therefore
gets explicit split install under [req-na-006](#req-na-006), except for a
schema-bearing Agent Plugins v1 dependency, which [req-tg-011](#req-tg-011)
keeps opaque at the deployment boundary: it is skipped with one actionable
diagnostic rather than split-installed.

Survey detail, issue #3922, 2026-11-19. The table below records, for each
surveyed target, the native unit and format, the settings files and scopes,
whether a local source loads in place or is copied, whether enabling needs an
install step, update behaviour, and trust. It is evidence for the table above,
not a qualification.

| Target | Native unit and format | Settings files and scopes | In place or copied | Install step to enable | Update | Trust |
|---|---|---|---|---|---|---|
| `cursor` | Plugin: Agent Plugins root `plugin.json`, or `.cursor-plugin/plugin.json`; catalog `.cursor-plugin/marketplace.json` | Project or user scope chosen at install; team and enterprise layers in the dashboard; user `enabled_plugins` is undocumented beyond the changelog | Copied into `~/.cursor/plugins/local`; symlinks outside it are skipped; `--plugin-dir` loads one directory per run | Yes: UI Install, or reload after copying a local plugin | Marketplace re-index on Auto Refresh (GitHub imports) or manual Refresh | Workspace trust exists and is off by default; marketplace plugins are reviewed by Cursor |
| `windsurf` | Plugin: `.devin-plugin/plugin.json`, then `.claude-plugin/plugin.json`, then root `plugin.json` | Organization, team, session, `.devin/config.local.json`, `.devin/config.json`, `~/.config/devin/config.json`; repo-level plugin lists are documented inconsistently | `--local` links in place; remote sources are fetched | Yes: `devin plugins install` (sign-in required) or the Customize page | Git sources float to the tracked branch; `sha` pins are fixed; local links are live | Install-time trust prompt (`-y` skips it); hooks do not load in Restricted Mode |
| `gemini` | Extension: `gemini-extension.json` | System defaults, user `~/.gemini/settings.json`, workspace `.gemini/settings.json`, system overrides | `install` copies; `link` records the source path and loads it in place | Yes: `gemini extensions install`, `link` or `enable` | `--auto-update` for installed extensions | Untrusted folders cannot install or update extensions, and their MCP servers do not connect |
| `antigravity` | Plugin: root `plugin.json` or `.antigravity-plugin/plugin.json` | User `~/.gemini/antigravity-cli/settings.json` (no plugin keys); `plugins.json` discovery manifests | Installs copy into `~/.gemini/config/plugins/`; `<workspace>/.agents/plugins/<plugin>/` is read in place | Yes for marketplace plugins (`agy plugin install`); no for workspace `.agents/plugins/` | Not documented for directory sources | `trustedWorkspaces`; gating of workspace plugins is not documented |
| `kiro` | Power: Agent Plugins `plugin.json`, or legacy `POWER.md` | User `~/.kiro/` only for Powers; project `.kiro/` for MCP, steering, skills and hooks | Imported into a local registry; location not documented | Yes: IDE Install, `/powers install`, or `kiro-cli powers install` | Manual "Check for updates" | No trust prompt documented; tool calls follow Kiro permissions |
| `opencode` | Plugin: JavaScript or TypeScript package (`Plugin.define`) | User `~/.config/opencode/opencode.json`, project `opencode.json` or `.opencode/opencode.json`, managed system directory (highest) | Local paths and `.opencode/plugins/` load in place; npm and git packages are cached | No for local paths; missing packages install in the background at startup | Local plugins are not updated; unpinned packages are checked at startup | No workspace trust prompt documented; managed `policies` can deny a plugin |
| `grok-build` | Plugin: Claude-compatible `plugin.json` and `.claude-plugin/marketplace.json` (also `.grok-plugin/`) | User `~/.grok/config.toml`, `~/.claude/settings.json`; project `.grok/config.toml`, `.claude/settings.json` | Marketplace installs copy into `~/.grok/installed-plugins/`; `[plugins] paths` load in place | Yes for marketplace plugins (`grok plugin install`); no for `[plugins] paths` after folder trust | Session-start auto-update, can be pinned off | Unified folder trust |
| `hermes` | Plugin: Python package with `plugin.yaml` and `register(ctx)` | User `~/.hermes/config.yaml` only | Cloned into `~/.hermes/plugins/`; symlinks are tolerated but untracked | Yes: `hermes plugins install`, then enable (prompt defaults to no) | Manual, or opt-in `plugins.auto_apply` | Opt-in allow-list; install-time security scan and capability consent |
| `openclaw` | Plugin: `openclaw.plugin.json`, or a Claude, Codex, Cursor or Agent Plugins bundle | User `~/.openclaw/openclaw.json` only | `plugins.load.paths` and `install --link` load in place; `install` copies into `~/.openclaw/extensions/` | No for `plugins.load.paths`; yes for marketplace plugins (with capability consent) | Local paths skipped; managed plugins on `openclaw plugins update` | `plugins.allow` and `deny`; workspace-origin plugins off by default; provenance warning for config paths |
| `copilot-app` | Plugin, as in Copilot CLI | Not documented for the app; managed settings list the app as a supported client | Not documented | Yes per app docs: Browse, then Install | Not documented | Not documented |
| `copilot-cowork` | Microsoft 365 app package (`manifest.json` with `agentSkills` and `agentConnectors`) | Admin center and per-user toggle; no local file | Uploaded to the service | Yes: admin or user upload, or `atk install` | Service-managed | Admin approval |
| `intellij` | Plugin, per the JetBrains plugin changelog | Managed policy only is documented | Not documented | Not documented | Not documented | Not documented |
| `grok-cloud`, `grok-bot`, `agent-skills` | None that can be declared in a file | None | Not applicable | Not applicable | Not applicable | Not applicable |

Primary sources for the survey, read on 2026-11-19:
Cursor, `https://cursor.com/docs/plugins`, `https://cursor.com/docs/reference/plugins`,
`https://cursor.com/docs/cli/changelog` and `https://cursor.com/docs/reference/third-party-hooks`;
Windsurf, `https://docs.devin.ai/cli/extensibility/plugins/overview`,
`https://docs.devin.ai/cli/reference/configuration/global-vs-local` and
`https://docs.devin.ai/cli/reference/configuration/read-config-from`;
Gemini CLI, `https://github.com/google-gemini/gemini-cli/blob/main/docs/extensions/reference.md`
and `https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/configuration.md`;
Antigravity, `https://antigravity.google/docs/plugins`,
`https://antigravity.google/docs/customization-discovery` and `https://antigravity.google/docs/settings`;
Kiro, `https://kiro.dev/docs/powers/installation` and `https://kiro.dev/docs/configuration`;
OpenCode, `https://opencode.ai/docs/plugins/` and `https://opencode.ai/docs/config/`;
Grok Build, `https://docs.x.ai/build/features/skills-plugins-marketplaces` and
`https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/09-plugins.md`;
Hermes Agent, `https://hermes-agent.nousresearch.com/docs/user-guide/features/plugins`
and `https://hermes-agent.nousresearch.com/docs/user-guide/configuration`;
OpenClaw, `https://docs.openclaw.ai/tools/plugin`, `https://docs.openclaw.ai/plugins/bundles`
and `https://docs.openclaw.ai/cli/plugins/uninstall-and-update`;
GitHub Copilot app, `https://docs.github.com/en/copilot/concepts/copilot-surfaces/github-copilot-app`
and `https://docs.github.com/en/copilot/how-tos/github-copilot-app/customize-github-copilot-app`;
Copilot Cowork, `https://learn.microsoft.com/en-us/copilot/cowork/cowork-plugins` and
`https://learn.microsoft.com/en-us/copilot/cowork/cowork-manage-plugins`;
JetBrains, `https://docs.github.com/en/copilot/concepts/customizations/plugins` and
`https://docs.github.com/en/copilot/reference/enterprise-administrators/enterprise-managed-settings`;
Grok Bot, `https://docs.x.ai/grok-bot/overview`, and for Grok Cloud no match in `https://docs.x.ai/llms-full.txt`;
Agent Skills, `https://agentskills.io/specification`.

Isolated runs used a throwaway home directory and no credentials:
Gemini CLI 0.70.0 (`gemini extensions link` records the source path in a stub
file rather than a symbolic link, and `install` copies); Antigravity `agy`
1.5.13 (`agy plugin validate` reports that a directory with only
`.claude-plugin/plugin.json` "doesn't load as is"); OpenCode 2.3.2 (a
`plugins` path entry and a `.opencode/plugins/` directory loaded in place);
Grok Build 1.0.89 (see A3 above); OpenClaw 2026.11.6 (see A3 above). Cursor
agent CLI 2026.11.19 and Devin CLI 3000.14.30821 were installed, but their
plugin commands need sign-in, so no plugin load was observed.

Cross-target evidence relevant to [A5](#na-crit-a5) for the native-eligible
targets: Antigravity documents that a plugin folder under
`<workspace>/.agents/plugins/` activates in that project, which is the
project-scope profile root of this subsection, and Grok Build's shipped
documentation says it reads marketplaces declared in a project
`.claude/settings.json`. Whether either target loads a plugin root deployed
for another target is format dependent and is not settled here.

Known residuals that do not fail Part A for Claude Code: its per-user
marketplace registry (addressed by [req-na-007](#req-na-007)); worktrees
resolve a relative `directory` path against the main checkout; and with a
relative path, a project-scope plugin loads from the second session onward.
The GitHub Copilot implementation route described in
[req-tg-013](#req-tg-013) moved to this profile under #3921, and
registrations recorded in its earlier ownership ledger are migrated.
Because Copilot also reads a repository's `.claude/settings.json`, a
consumer that activates a plugin at project scope for Claude Code alone
writes a `false` enable value for it in `.github/copilot/settings.json`,
which Copilot reads later, so Copilot leaves it off; that value is the
consumer's own entry under [req-na-004](#req-na-004).

### 8.6 Per-target primitive support (informational)

The matrix of which primitive types each target supports is
informational and additive: new harness adapters MAY add support
without a spec revision. The current matrix is in the companion
[targets-matrix.md](../../reference/targets-matrix/).

### 8.7 Conformance requirements (primitives and targets)

- Consumer: [req-pr-001](#req-pr-001), [req-pr-002](#req-pr-002),
  [req-pr-003](#req-pr-003), [req-tg-001](#req-tg-001),
  [req-tg-002](#req-tg-002), [req-tg-003](#req-tg-003),
  [req-tg-004](#req-tg-004), [req-tg-005](#req-tg-005),
  [req-tg-006](#req-tg-006), [req-tg-007](#req-tg-007),
  [req-tg-008](#req-tg-008), [req-tg-009](#req-tg-009),
  [req-tg-010](#req-tg-010), [req-tg-011](#req-tg-011),
  [req-tg-012](#req-tg-012), [req-tg-013](#req-tg-013),
  [req-tg-014](#req-tg-014), [req-tg-015](#req-tg-015),
  [req-pr-006](#req-pr-006),
  [req-pr-007](#req-pr-007), [req-pr-008](#req-pr-008),
  [req-tg-016](#req-tg-016),
  [req-tg-017](#req-tg-017),
  [req-tg-018](#req-tg-018), [req-tg-019](#req-tg-019),
  [req-na-001](#req-na-001), [req-na-002](#req-na-002),
  [req-na-003](#req-na-003), [req-na-004](#req-na-004),
  [req-na-005](#req-na-005), [req-na-006](#req-na-006),
  [req-na-007](#req-na-007).

---

## 9. Versioning and amendment process

### 9.1 Spec versioning

A version is identified as `OpenAPM MAJOR.MINOR.PATCH`, at document level
and independent of any implementation's version. A pre-release adds
`-rc.N`. Each published version is an immutable file set: this prose, its
schema resources (identified by their `$id`), its requirements manifest and
its seed fixtures. A release candidate carries no compatibility guarantee.
The guarantee below starts at 1.0.0.

**Compatibility guarantee.** Within a major version N, for every behavior
that version N.y specifies, a document that conforms to N.y conforms to
every later N.z, and its specified evaluations produce the same verdicts.
Exceptions are limited to the following, and each amendment that uses one
MUST name it and every verdict class it changes:

1. a minor may specify an evaluation that N.y left undefined (see
   [Section 9.2](#92-breaking-vs-non-breaking-change-definition));
2. a minor may define a new OPTIONAL field under a key name the
   specification reserves. Non-`x-*` keys that no version defines are
   reserved; a document that uses one is outside the guarantee, while
   `x-*` keys stay vendor-owned;
3. a patch may publish a corrected schema resource, with a new `$id`, where
   a published schema contradicts the prose. The prose is authoritative
   ([Appendix A](#appendix-a-normative-json-schemas-inline)). Older
   resources keep their bytes.

Schema validation within a major may only accept more, within the
guaranteed domain. The guaranteed domain is documents that conform to N.y
and use no reserved key. A later resource for the same artifact accepts
every such document that an earlier one accepted. Documents outside that
domain, for example ones that use a reserved key that a later minor types
under exception 2, may stop validating. The only other exception is a
correction toward the prose under exception 3.

A consumer conforming to N.y that reads a document written for a later N.z
applies the forward-compatibility rules (Section 12.5 and
[req-cf-001](#req-cf-001)): it preserves or ignores what it does not
understand, and refuses only what the specification marks unsafe to ignore.

- **Patch (N.y.z):** errata. No normative statement is added or removed,
  and no specified verdict changes, except under exception 3.
- **Minor (N.y):** additive, within the exceptions above.
- **Major (N+1):** everything else, including everything on the breaking
  list in Section 9.2: removing an enum value from a closed enumeration;
  changing a specified evaluation; changing the meaning of a requirement
  ID, reusing one, or renumbering one; changing an existing Target Registry
  entry that a frozen section relies on.

The guarantee covers every normative statement in a published 1.x version,
including the meaning of each requirement ID, not only its ID and keyword,
and the Target Registry entries (detection predicates and deploy roots) of
every target in the [Section 4.2.1](#421-target) set; minors may add new
target entries. It excludes informative text; items reserved for a later
version (the [Appendix B](#appendix-b-registry-http-api-reserved-for-a-later-version)
registry API, the YAML safe-subset profile and Section 10.12 provenance);
and everything in [Appendix F](#appendix-f-experimental-outside-the-guarantee).

A deprecation is announced in a minor; the deprecated form stays valid and
consumers SHOULD warn. It is removed only in the next major, and no earlier
than both 90 days after the release that announced it
([Section 9.5](#95-migration-windows-for-consumers)) and two shipped
minor releases of the APM CLI that warned.

This guarantee covers the specification. An implementation's own
compatibility policy, including fields it supports beyond this
specification, is published separately by that implementation.

### 9.2 Breaking vs. non-breaking change definition

**Non-breaking** (allowed within a minor):

- Adding a new OPTIONAL field to manifest, lockfile, or policy.
- Adding a new enum value to a non-conformance-critical enum (for
  example a new target name registered in the Target Registry
  companion).
- Adding a new conformance test for behaviour already required.
- Making an evaluation deterministic when no normative statement
  previously defined it, the specification already named the field
  and its purpose, no field is removed, renamed, or retyped, and no
  existing fail-closed obligation is relaxed. The Appendix D row for
  the amendment MUST name every verdict class that can change. This
  does not license changing an evaluation already defined by a
  normative statement.

**Breaking** (requires a major bump, per Section 9.1; before 1.0.0 a `0.x`
minor with a migration window):

- Removing or renaming a field.
- Changing the type or required-ness of a field.
- Tightening a SHOULD to a MUST. (Tightening introduces a new
  hard-conformance bar; it requires migration even when
  most implementations already meet the bar.)
- Loosening a MUST to a SHOULD.
- Promoting a parse-time warning to a parse-time error.
- Bumping `lockfile_version` for non-additive changes.

### 9.3 Amendment process

1. An issue is filed in `microsoft/apm` with a `spec/openapm-vN.x`
   label.
2. An editor's-draft PR amends
   `docs/src/content/docs/specs/openapm-editors-draft.md`; published
   version files never change.
3. A reviewer panel of at minimum two non-author reviewers (one
   with implementation experience, one with
   consumer/integrator experience) approves.
4. A 14-day public comment period follows panel approval.
5. Merged amendments append to [Appendix D](#appendix-d-revision-history)
   with a `req-xxx`-level diff.

### 9.4 Errata vs. new revision

**Errata** are clarifications that do not change implementation
behaviour. From 1.0.0 they are published as a later patch version, with
an `[Errata YYYY-MM-DD]` footnote and an entry at the top of that
version's [Appendix D](#appendix-d-revision-history); a published
version's file is never edited. Any change that satisfies the
breaking-change definition in [Section 9.2](#92-breaking-vs-non-breaking-change-definition)
requires a new major version ([Section 9.1](#91-spec-versioning)).

### 9.5 Migration windows for consumers

Breaking changes MUST be announced in the **previous** minor's
revision history (so integrators see the announcement while building
against the still-supported minor). A minimum of **90 days** MUST
elapse between announcement and removal. Consumers SHOULD emit
deprecation warnings during the migration window.

> **Note (non-normative).** Amendment 0.1.61, adopted on 2026-11-19,
> opened two migration windows on that date: the deprecated `vscode`
> target alias and the deprecated singular `target:` field (see
> [Section 4.2.1](#421-target)). Both forms are deprecated in 1.0.0 and
> stay valid in every 1.x version; under Section 9.1 a deprecated form
> is removed only in a major. Amendment 0.1.99 removes singular
> `target:` no earlier than OpenAPM 2.0.0, and not before the later of
> 2027-02-17 and 90 days after 1.0.0 is published. The bare-hex reader
> tolerance in [req-lk-016](#req-lk-016) is likewise deprecated and
> removable no earlier than 2.0.0.

The marketplace input block (manifest [Section 4.7](#47-marketplace-authoring-block-normative-input))
is part of the manifest format. The shape of the emitted
`marketplace.json` artifact is governed externally; this
specification tracks upstream changes additively and does not bind
the emitted artifact.

### 9.6 Schema identity

A version-negotiated schema `$id` is
`https://microsoft.github.io/apm/specs/schemas/<kind>-<version>.schema.json`,
where `<kind>` is one of `manifest`, `lockfile`, `policy` or
`requirements` and `<version>` is `[v]MAJOR.MINOR[.PATCH][-rc.N]`.
MAJOR, MINOR and PATCH are each `0` or a decimal integer of at most 9
digits with no leading zero; N is a decimal integer from 1 with at
most 9 digits and no leading zero. Versions order by MAJOR, MINOR and
PATCH compared as integers (a missing PATCH as 0); a release candidate
orders before its release, and candidates order by N as an integer;
the `v` prefix does not affect order. Exact-URL capability selectors,
such as `manifest-source-replacements-v1` and
`lockfile-source-replacements-v1`, are outside this grammar and are
matched by exact URL
([req-rpl-001](#req-rpl-001)); no selector
remainder (such as `source-replacements-v1`) matches `<version>`. The
`<kind>` list is closed: a new kind is added only by amendment, and
other schema resources, such as `audit-ci-output-v1`, are not
version-negotiated. The published identities are those whose resources
this specification publishes under `specs/schemas/`; the digest ledger
`tests/spec_conformance/published_schema_digests.json` is the one list
a reader is checked against.

<a id="req-sid-001"></a>
**[req-sid-001]** A conforming **consumer** or
**governance** implementation that reads `$schema` MUST, wherever an
outcome depends on whether a value is a published identity, decide it
by exact ASCII string comparison with the published identities, with
no URL normalization, and MUST refuse as an unsupported schema any
other value outside this grammar (a longer numeric component included)
or naming another `<kind>` than the one it reads, an exact-URL
capability selector it supports excepted
([req-rpl-001](#req-rpl-001)); it MUST NOT fail
on such a value in any other way. A `$schema` that the reader of that
kind reads as absent is not a value under this statement: a manifest
reader reads a null `$schema` as absent, and a policy reader refuses a
null `$schema` as an unsupported schema.

A version equivalence a reader states over in-grammar ids (policy
major 0 reads any id at or below 0.1 as 0.1, published or not) is not
URL normalization. An absent `$schema` is not a value under
req-sid-001. At major 0, a
manifest reader matches a published id only exactly (manifest-v0.9 is
refused), and a policy reader compares MAJOR.MINOR as stated above.

<a id="req-sid-002"></a>
**[req-sid-002]** From major 1, a published
identity is `MAJOR.MINOR.PATCH[-rc.N]` with no `v` prefix. A
conforming **consumer** or **governance** implementation MUST refuse
as not published (a) a major-1 or later identity that has a `v` prefix
or lacks PATCH, whatever its order, and (b) a major-1 or later
identity in the published form that orders at or below the newest
version it reads of that major but is not published. Refusing an
identity of a major it does not read, as an unsupported major,
satisfies this statement.

A later identity of a known major in the published form is not refused
by (b); its outcome is set by the reader of that kind (for policy,
[req-pl-009](#req-pl-009)). That outcome is provisional: a later reader
whose newest known version orders at or after it refuses it under (b)
if it was never published.

<a id="req-sid-003"></a>
**[req-sid-003]** A conforming **consumer** or
**governance** implementation SHOULD name, in a refusal under
req-sid-001 or req-sid-002 other than one for a major it does not
read, and in a notice for a later version of a major it reads, the
full published `$id` of at least one identity of that kind it reads
(of that major, when the value names a major it reads), so the remedy
works without an upgrade. A refusal for a major it does not read
SHOULD name an upgrade first, and if it also names a published
identity, SHOULD say the pin is safe only if the document uses nothing
beyond that version.

(Amendment 0.1.100, adopted in OpenAPM 1.0.0; see [Appendix D](#appendix-d-revision-history).)

---

## 10. Security considerations

This section enumerates the attack surfaces this specification
addresses, and maps each to the normative requirement(s) that
mitigate it. Attack surfaces marked **deferred to a later version** identify a
mitigation that exists in 1.0.0 but whose normative wire-level
treatment lands with the registry HTTP API.

### 10.1 Dependency confusion

**Threat.** An adversary publishes a package with the same name as
an internal package on a public registry; the consumer's resolver
fetches the public copy instead of the internal one.

**1.0.0 posture.** Absent an active Governance policy, OpenAPM 1.0.0
has **NO consumer-class mitigation** for dependency confusion: the
unprotected consumer install MUST be assumed vulnerable, and this
specification does not claim otherwise. Mitigations below are
Governance-class controls that an organisation MUST opt into.

**Mitigations (Governance-class only).** The Governance class's
allow/deny tri-state ([req-pl-005](#req-pl-005),
[req-pl-006](#req-pl-006)) lets an organisation pin acceptable
sources. The `require_pinned_constraint` rule
([req-pl-007](#req-pl-007)) forces the consumer to declare intent
explicitly, surfacing the dependency for review. A later-version
`registry_source.allow_non_registry: false` toggle closes the
bypass in-band; 1.0.0 relies on policy review.

**Consumer-default cache isolation.** Cross-repository cache
substitution is distinct from registry name confusion: a consumer
that keys cached source material by a path prefix or ref alone can
serve bytes from one repository for a different declared repository.
[req-rs-016](#req-rs-016) requires complete minimum repository
identity at every cache layer and forbids that reuse.

### 10.2 Typosquatting

**Threat.** A lookalike package name (`acm/security-baseline` instead
of `acme/security-baseline`) lures the consumer into installing a
hostile package.

**1.0.0 posture.** Absent an active Governance policy, OpenAPM 1.0.0
has **NO consumer-class mitigation** for typosquatting. Lookalike
detection, vendor-distance scoring, and registry-side
disambiguation are reserved for a later version and are explicitly out of
scope for the 1.0.0 consumer.

**Mitigations (Governance-class only).** Canonical normalisation
([req-mf-009](#req-mf-009)) collapses cosmetic differences and
makes name comparisons stable for policy authors.
`require_pinned_constraint` ([req-pl-007](#req-pl-007)) forces
explicit refs, raising review value. Allow/deny lists
([req-pl-005](#req-pl-005), [req-pl-006](#req-pl-006)) gate the
acceptable name space.

### 10.3 Token leakage across hosts

**Threat.** A credential issued for `github.com` is forwarded to
`evil.example.com` during a cross-host clone, leaking the token.

**Mitigations.**

<a id="req-sc-003"></a>
**[req-sc-003]** A conforming **consumer** implementation MUST
resolve credentials per host class (as defined in
[Section 3](#3-terminology) and as alias-extended via
[req-sc-006](#req-sc-006)), and MUST NOT forward a credential
resolved for one host class to a request targeting another host
class. Credential scope MUST be observable in the consumer's
diagnostic surface. When a fetch follows an HTTP redirect (3xx)
whose target hostname classifies into a different host class than
the originating request per [req-sc-005](#req-sc-005), the consumer
MUST drop the originating Authorization header (and any other
credential material attached for the originating host class) before
issuing the redirected request. Credentials for the destination
host class MAY be re-resolved per this requirement.

<a id="req-sc-013"></a>
**[req-sc-013]** A conforming **consumer** implementation that permits
operator configuration to assign a literal authority hostname to a host
class: (a) it MUST select exactly one effective host class before credential
resolution. For this requirement, a **configuration signal** is any
manifest declaration or implementation-specific operator setting that
binds a hostname to a host class. (b) If two or more configuration signals
claim the same literal authority hostname, the precedence MUST be
deterministic and documented in the consumer's
[conformance statement](#112-how-to-claim-conformance).

For each request and transport child process spawned to fetch or validate
the dependency (for example a git client or credential helper), the
consumer: (c) it MUST resolve, attach, and expose only credential material
belonging to the selected host class; and (d) credential material belonging
to an unselected class MUST NOT be resolved, attached, or inherited by that
child process. The consumer MUST actively suppress ambient credential
material (for example environment variables) that the child process would
otherwise inherit from a parent scope. Literal credential values remain
subject to the redaction obligation of [req-sc-007](#req-sc-007); source
descriptors MAY appear in the diagnostic surface required by
[req-sc-003](#req-sc-003).

(e) An explicit non-default port (using the protocol-default equivalences
in [req-rs-016](#req-rs-016) item (2)) in the dependency reference MUST
remain part of both the transport endpoint and credential scope. The port
narrows credential lookup within the already-selected host class; it does
not create a distinct host class.

<a id="req-sc-005"></a>
**[req-sc-005]** A conforming **consumer** implementation that
classifies two distinct hostnames as the same host class for the
purposes of credential reuse MUST do so on the basis of (a)
identical eTLD+1 per the Public Suffix List
([https://publicsuffix.org](https://publicsuffix.org)), (b) an
explicit `aliases:` entry in the project's `apm.yml`
`registries:` block (see [Section 4.2.3](#423-registries) and
[req-sc-006](#req-sc-006)), or (c) membership of both hostnames in
the built-in **GitHub-operated host class**: `github.com` and every
`*.ghe.com` host, plus a GitHub Enterprise Server host only when the
operator names it through the `GITHUB_HOST` setting, never through a
manifest. An implementation that uses (c) MUST document the class in
its [conformance statement](#112-how-to-claim-conformance) and apply
it under the determinism and precedence rules of
[req-sc-013](#req-sc-013). Basis (c) covers only those hosts; it does
not widen (a) or (b) for any other host.
Implementations MUST NOT collapse two hostnames onto the same host
class on any other basis (such as DNS CNAME chains, TLS SAN entries,
or shared HTTP redirects).
A host-class assignment produced by a configuration signal exercised
under [req-sc-013](#req-sc-013) is not subject to this prohibition.

<a id="req-sc-007"></a>
**[req-sc-007]** A conforming **consumer** implementation MUST
redact credential material (tokens, basic-auth passwords, bearer
strings) so that such material MUST NOT appear in any user-facing
diagnostic, log, error message, packed bundle, lockfile, or
persisted audit record. The diagnostic that reveals "credential X
was used for host Y" MUST identify the credential by source
descriptor (for example `GITHUB_APM_PAT environment variable`),
not by literal value. The Producer toolchain MUST refuse to pack
any file whose path matches the configurable secret-pattern set
(default patterns: `.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa`,
`id_ed25519`); the pattern set MAY be extended via policy. See
also the broader token-leakage mitigation row in
[Section 10.11](#1011-summary-table).

<a id="req-sc-008"></a>
**[req-sc-008]** A conforming **consumer** implementation SHOULD
refuse to attach a credential to a git-over-HTTP fetch whose URL
scheme is not `https://`, unless the target host is the loopback
address (`127.0.0.0/8`, `::1`) or the target registry is declared
with `insecure: true` per [req-sc-006](#req-sc-006).

### 10.4 Lockfile tampering

**Threat.** An adversary edits `apm.lock.yaml` to swap a commit SHA
or a deployed-file hash and ship a malicious payload that still
"passes" a naive integrity check.

**Mitigations.**

<a id="req-sc-001"></a>
**[req-sc-001]** A conforming **consumer** implementation MUST
compute and record a SHA-256 content hash for every deployed file
(per [req-lk-012](#req-lk-012)) and MUST re-verify those hashes on
audit. Files present in `deployed_files` whose on-disk hash does
not match the recorded hash MUST be reported as a content-integrity
violation.

In addition, [req-lk-013](#req-lk-013) verifies registry archive
bytes before extraction, and [req-lk-017](#req-lk-017) re-verifies
deployed-file hashes on every frozen install. The combination
prevents an attacker from tampering with installed files without
detection.

### 10.5 Registry impersonation

**Threat.** DNS or MITM redirection points a registry URL at an
attacker-controlled host serving a manipulated archive.

**Mitigation.** [req-lk-013](#req-lk-013) anchors trust in the
archive's SHA-256 (per the hash envelope at
[req-lk-016](#req-lk-016)), not the URL: a tampered archive fails
closed before extraction. The mirror-tolerance rule
([req-rs-009](#req-rs-009)) preserves this property: a mirror MAY
serve the bytes, but the bytes MUST still hash to the lockfile's
recorded `resolved_hash`. Registry-class implementations
participating in this trust chain MUST satisfy
[req-rg-001](#req-rg-001). A later-version normative TLS-only requirement
on the registry HTTP wire (reserved in
[Appendix B](#appendix-b-registry-http-api-reserved-for-a-later-version))
augments this in-band.

In addition:

<a id="req-sc-004"></a>
**[req-sc-004]** A conforming **consumer** implementation MUST
constrain registry archive extraction so that (a) the archive
content-type is `application/gzip` over a tar payload (`tar.gz`) or
`application/zip` (`zip`); implementations MUST reject any other
archive container in 1.0.0; (b) the uncompressed archive size MUST
NOT exceed a configurable cap whose default value is **100 MB**;
(c) the number of entries in the archive MUST NOT exceed a
configurable cap whose default value is **10,000**, counted as
entries are read rather than taken from any declared count; and
(d) extraction MUST refuse any entry whose path would traverse
outside the destination, any absolute path and any duplicate entry
path (see also [req-sc-002](#req-sc-002)), and MUST NOT create a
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
its `content_hash` ([req-lk-016](#req-lk-016)) and for
[req-sc-015](#req-sc-015), as on the git route. The same limit set, (b) through (d), applies identically to
`tar.gz` and `zip`. Violations MUST fail
closed, and no entry of a violating archive may remain extracted.

### 10.6 Malicious package execution at install time

**Threat.** A hostile package's `scripts:` block executes during
install.

**Mitigation.** This specification does **not** authorise
`apm install` to execute any `scripts:` entry. The producer-side
`scripts:` block is a named-entry registry consumed by an explicit
user invocation (such as `apm run <name>`). Governance MAY further
forbid `scripts:` declarations via `manifest.scripts: deny`. The
absence of an install-time execution path is the load-bearing
mitigation; the policy block is defence in depth.

### 10.7 Unverified content cleanup (file integrators)

**Threat.** A hostile transitive dependency claims authority over
files outside its real deployment footprint, causing the cleanup
logic to remove files belonging to another dependency or to the
project itself.

**Mitigations.** [req-tg-002](#req-tg-002) constrains each target
to its registered deploy root(s). The self-entry isolation in
[Section 5.3](#53-self-entry-semantics) prevents the cleanup logic
of one dependency from claiming the project's own files. Orphan
detection MUST scope per-dependency, not globally.
For supported dependency aliases, [req-mf-025](#req-mf-025) constrains
destinations and records canonical placement for later cleanup. Containment
alone does not establish ownership or authorize deletion of existing content.
[req-lk-024](#req-lk-024) requires deployment evidence, not a
lockfile hash alone, before a lockfile-driven deletion; its only exception
is an uninstall the user explicitly consents to per invocation, limited to
files no deployment record or render can speak for. Under that consent the
deletion rests on the provenance of the lockfile: a tampered lockfile can
direct the deletion of any file whose current bytes it records, confined
to paths the uninstall removes and named in its output, so a user consents
only for a lockfile of trusted provenance. Because a render that can be
produced takes precedence over the exception, the same uninstall can keep a
file online and delete it offline. It also requires this installation's own matching
deployment record before deleting a file no lockfile entry claims.

### 10.8 Policy bypass via crafted manifest

**Threat.** A consumer manifest exploits parser ambiguity (an
unknown key, a malformed `extends:` chain) to silently skip the
governance gate.

**Mitigations.** [req-pl-009](#req-pl-009) makes unknown policy
keys a warning, not a silent acceptance, and preserves them as
`x-*` extensions. [req-pl-010](#req-pl-010) fails closed on fetch
failure when configured. [req-pl-002](#req-pl-002) blocks before
disk write. [req-pl-003](#req-pl-003) caps `extends:` depth to
thwart amplification attacks. [req-pl-018](#req-pl-018) prevents a
case-variant repository spelling from bypassing an allow-list or
deny-list when resolution treats both spellings as one package
identity. On a case-sensitive source, differently cased repository
paths remain distinct and policy authors must enumerate the spellings
they intend to deny. The same normalization widens `dependencies.allow`
matching on a case-insensitive source, so an upgrade can admit a
case-variant spelling that previously missed. Clause (d) of
[req-pl-018](#req-pl-018) leaves segments at and after recursive-glob
ambiguity byte-exact, including on a case-insensitive source. A
hostless pattern governs the same repository path on every reachable
host; clause (g) of [req-pl-018](#req-pl-018) lets governance authors
bind a pattern to one exact host, including the default host used for
references written without one. A `require` entry that identifies a
remote dependency is bound to one host, so a same-path package on
another host cannot satisfy it. Since amendment 0.1.82 a required package
may be supplied by any dependency in the resolved graph, not only by a
declaration in the consumer manifest; deny precedence and the identity
rules of [req-pl-018](#req-pl-018), including its case treatment, are
unchanged, so a differently spelled or differently hosted transitive
package does not satisfy an entry. A dependency fetched through a
consumer-configured registry proxy keeps its declared identity, so its
provenance rests on that proxy configuration. A hostless `require`
entry names the evaluating implementation's default host, which can
differ between environments; authors of a policy evaluated across such
environments write host-qualified `require` entries.

### 10.9 Archive path-traversal (zip-slip / symlink escape)

**Threat.** A crafted tarball or zip with `..` segments, absolute
paths, or symlinks writes files outside the extraction root.

**Mitigation.**

<a id="req-sc-002"></a>
**[req-sc-002]** A conforming **consumer** implementation MUST
reject any archive entry whose extracted path would contain `..`
segments or would be absolute, and any symbolic or hard link entry
that [req-sc-004](#req-sc-004) clause (d) does not materialize as a
copy. Extraction MUST fail closed on such an entry before writing
it; link entries are resolved together, so the diagnostic names the
first failing link in path order rather than archive order. Partial
extractions MUST be cleaned up. The archive container, size, and
entry-count limits of [req-sc-004](#req-sc-004) MUST be enforced
in addition.

**Local-path escape from an untrusted declaring package (informative).**
A non-local package could use a local path to read consumer files, and a
copied package could use a symbolic link to expose content outside it or
a destination name to write outside the dependency directory.
[req-mf-016](#req-mf-016) clause (e) refuses every local path declared
by a registry package or by a package of a kind it does not recognise,
and confines a git declarer's local paths to its own repository at its
resolved commit; clause (f) contains links, clause (g) contains
destinations, clause (h) keeps a developer's absolute layout out of the
lockfile wherever a portable spelling exists, and clause (d) removes any
implicit anchor. See [Section 10.11](#1011-summary-table), row 27.
(Amendment 0.1.93, adopted in OpenAPM 1.0.0.)

### 10.10 Hash-algorithm downgrade

**Threat.** A consumer's `policy.hash_algorithm` accepts a weak
digest (MD5, SHA-1) and an attacker exploits collision weakness to
serve a manipulated policy that matches the recorded digest.

**Mitigation.** [req-mf-018](#req-mf-018) restricts the allowed
algorithms to `sha256`, `sha384`, and `sha512`, rejecting weaker
choices at parse time. The lockfile hash envelope
([req-lk-016](#req-lk-016)) makes the digest algorithm explicit on
every stored hash, foreclosing algorithm-ambiguity attacks.

### 10.11 Summary table

| # | Attack surface                              | Mitigation requirement(s)                                          | Posture           |
|---|---------------------------------------------|--------------------------------------------------------------------|-------------------|
| 1 | Dependency confusion                        | [req-pl-005](#req-pl-005), [req-pl-006](#req-pl-006), [req-pl-007](#req-pl-007) | Governance-only   |
| 2 | Typosquatting                               | [req-mf-009](#req-mf-009), [req-pl-005](#req-pl-005), [req-pl-007](#req-pl-007) | Governance-only   |
| 3 | Token leakage across hosts                  | [req-sc-003](#req-sc-003), [req-sc-005](#req-sc-005), [req-sc-007](#req-sc-007), [req-sc-008](#req-sc-008), [req-sc-013](#req-sc-013) | Consumer-default  |
| 4 | Lockfile tampering                          | [req-lk-012](#req-lk-012), [req-lk-013](#req-lk-013), [req-lk-016](#req-lk-016), [req-lk-017](#req-lk-017), [req-sc-001](#req-sc-001); [req-lk-025](#req-lk-025) for recorded skill folders (name bound to folder, no symbolic link at any segment); [req-rs-018](#req-rs-018) for subset-selection scope (re-derived outside frozen mode, rejected under frozen install) | Consumer-default  |
| 5 | Registry impersonation                      | [req-lk-013](#req-lk-013), [req-rs-009](#req-rs-009), [req-sc-004](#req-sc-004); a later version TLS-only deferred | Consumer-default  |
| 6 | Malicious package execution at install time | No install-time execution path; [req-pl-006](#req-pl-006) defence  | Consumer-default  |
| 7 | Unverified content cleanup                  | [req-tg-002](#req-tg-002), [req-lk-020](#req-lk-020), [req-lk-021](#req-lk-021), [req-lk-024](#req-lk-024), [req-lk-023](#req-lk-023) when staged replacement is provided; [req-mf-025](#req-mf-025) for supported aliases; self-entry isolation | Consumer-default  |
| 8 | Policy bypass via crafted manifest          | [req-pl-002](#req-pl-002), [req-pl-009](#req-pl-009), [req-pl-010](#req-pl-010), [req-pl-018](#req-pl-018) | Governance-only   |
| 9 | Archive path-traversal                      | [req-sc-002](#req-sc-002), [req-sc-004](#req-sc-004)               | Consumer-default  |
| 10| Hash-algorithm downgrade                    | [req-mf-018](#req-mf-018), [req-lk-016](#req-lk-016)               | Consumer-default  |
| 11| Unauthorised executable primitive deployment | [req-sc-009](#req-sc-009)                                         | Consumer-default  |
| 12| Approval grant propagation via VCS           | [req-sc-010](#req-sc-010), [req-na-005](#req-na-005)              | Consumer-default  |
| 13| Org executable denial bypassed by project/user grant | [req-sc-011](#req-sc-011)                                 | Consumer-default  |
| 14| Required-package audit false-positive on withheld executable | [req-sc-012](#req-sc-012)                         | Consumer-default  |
| 15| Cross-repository cache substitution                  | [req-rs-016](#req-rs-016)                                         | Consumer-default  |
| 16| Silent capability-scope widening via lossy target conversion | [req-tg-006](#req-tg-006); default-visible conversion diagnostic | Consumer-default  |
| 17| Cross-target primitive deployment                    | [req-tg-008](#req-tg-008), [req-lk-021](#req-lk-021)               | Consumer-default  |
| 18| Case-collision materialization confusion             | [req-lk-022](#req-lk-022), [req-rs-016](#req-rs-016)               | Consumer-default  |
| 19| Executable deployment in non-interactive contexts    | [req-sc-014](#req-sc-014)                                          | Consumer-default  |
| 20| Source-only or symlinked package content materialization | [req-sc-015](#req-sc-015)                                      | Consumer-default  |
| 21| Native plugin namespace collision or ownership-ledger loss | [req-tg-013](#req-tg-013)                                      | Consumer-default  |
| 22| Silent hook passthrough or double-activation via native-format conversion | [req-tg-016](#req-tg-016), [req-tg-017](#req-tg-017) | Consumer-default |
| 23| Partial native deployment with false successful-state persistence | [req-pr-008](#req-pr-008) | Consumer-default |
| 24| Manifest-directed dependency redirection via a root replacement table | [req-rpl-001](#req-rpl-001), [req-rpl-002](#req-rpl-002), [req-rpl-004](#req-rpl-004) | Consumer-default when capability is provided |
| 25| Native activation of unlocked or unapproved plugin content, or of settings the consumer does not own | [req-na-001](#req-na-001), [req-na-002](#req-na-002), [req-na-003](#req-na-003), [req-na-004](#req-na-004), [req-na-005](#req-na-005), [req-na-006](#req-na-006), [req-na-007](#req-na-007), [req-sc-015](#req-sc-015) | Consumer-default when native activation is provided |
| 26| Transitive MCP server trusted by a lockfile edit, a persisted one-off opt-in or a changed definition | [req-sc-016](#req-sc-016), [req-sc-011](#req-sc-011) | Consumer-default |
| 27| Local-path escape from an untrusted declaring package | [req-mf-016](#req-mf-016) (d) to (h), [req-sc-015](#req-sc-015) | Consumer-default |

For Codex conversion metadata diagnostics, [req-tg-015](#req-tg-015)
separately constrains field-name display and excludes dropped values.
This diagnostic-safety contract is distinct from row 16's
capability-scope preservation.

### 10.12 Publisher provenance and attestations (reserved for a later version)

Publisher provenance (cryptographic attestations binding a
specific package version to a specific publisher identity) is
**out of scope for OpenAPM 1.0.0 and reserved for a later version**. The
lockfile's `attestations:` field (per
[req-lk-001](#req-lk-001)) and the producer-side tag-signing
SHOULD ([req-pr-005](#req-pr-005)) are reserved hooks for this
future surface. A future surface will define: in-toto / SLSA
provenance binding format; sigstore verification semantics;
Governance `policy.dependencies.require_attestation` enforcement
modes; and the registry HTTP wire envelope (alongside
[Appendix B](#appendix-b-registry-http-api-reserved-for-a-later-version)).

### 10.13 Executable primitive approval gate

**Threat.** A dependency package deploys executable code --
hooks, bin executables, MCP server configurations, or canvas
extensions -- that runs on the developer's machine without
explicit consent. A transitive dependency's MCP server can also be
trusted through lockfile state, a persisted one-off opt-in, or an
approval that survives a change to the server definition.

**Mitigations.**

<a id="req-sc-009"></a>
**[req-sc-009]** A conforming **consumer** implementation MUST,
when the consuming project's `apm.yml` contains an `allowExecutables`
block, deny deployment of any executable primitive (hooks, bin
executables, MCP server configurations, and canvas extensions)
from a dependency package unless that package is explicitly listed
in the effective approval set for the corresponding executable type.
A consumer MUST fail closed when the `allowExecutables` block is
present but the package is absent from the approval set: the
primitive MUST NOT be deployed.

<a id="req-sc-010"></a>
**[req-sc-010]** A conforming **consumer** implementation that
provides an interactive approval mechanism for executable primitives
MUST persist per-user approval decisions in a location that is
isolated from the project manifest (`apm.yml`) and is not tracked
by version control alongside project files by default. The consumer
MUST NOT write interactive approval decisions into the project
`apm.yml`, so that one developer's approval cannot propagate
implicitly to other developers who clone or share the project.

<a id="req-sc-016"></a>
**[req-sc-016]** A conforming **consumer** implementation MUST admit an
MCP server declared by a transitive dependency (a package that is not a
direct dependency of the consuming project) whose declaration is
self-defined (`registry: false`, see [req-mf-012](#req-mf-012)), names
its own registry (sets `registry` to a registry location), or overlays
configuration (sets any of `command`, `args`, `env`, `headers`, `url`,
`cwd` or an extension field on a registry reference), only
when (a) the consuming project's manifest re-declares the server, in
which case the consumer deploys the consuming manifest's declaration,
and a grant bound to the dependency's declaration does not apply;
(b) a grant in the consuming project's manifest, or in the per-user
approval location of [req-sc-010](#req-sc-010), binds the declaring
package, the server name and a
fingerprint of the server definition that matches the current
definition, the manifest grant deciding when both bind the same server;
or (c) the operator opts in for that invocation. A grant in a
dependency's own manifest MUST NOT satisfy (b). The fingerprint MUST be
a full-length `sha256:<64 lowercase hex>` digest compared in full, never
by prefix, computed from the declaration in the declaring package's
installed source (never from the lockfile) over the server name and
every field that determines what runs or where it connects: at least
`transport`, `command`, `args`, `env` and `headers` (placeholders kept
unresolved), `url`, `cwd`, `registry`, `version`, `package`, `tools`
and extension fields, plus the resolved registry entry when the
declaration names its own registry or overlays configuration. A consumer
MUST treat a fingerprint it cannot compute or does not recognize as not
matching. A consumer
MUST NOT derive that consent from the lockfile, MUST NOT persist a
per-invocation opt-in, and MUST NOT deploy the server when a bound
fingerprint no longer matches, even under (c); in that case it MUST
emit a default-visible diagnostic that names
the declaring package and the server. A grant that binds a fingerprint,
a re-declaration and an opt-in are each evaluated after the organization
denial of [req-sc-011](#req-sc-011) and never override it. An audit of
committed project state MAY disregard the per-user approval location.
When the organization policy in effect sets `mcp.trust_transitive` to
`false`, or leaves it unset while setting any restriction (a field with a
non-default value; metadata and `enforcement` alone are not
restrictions), the consumer MUST admit an MCP server declared by a transitive dependency, of any
declaration form including a plain registry reference, only when the
policy's `mcp.allow` matches the server name; a grant under (b) and an
opt-in under (c) do not override this, and a re-declaration under (a)
makes the server the consuming project's own declaration, judged as a
direct one. Under `enforcement: block` the consumer MUST fail the
operation before deploying such a server; under `enforcement: warn` it
MUST emit a default-visible diagnostic naming the server, as for an
`mcp.deny` match. An audit of committed project state MUST report each
such server as a policy violation. A policy that sets no restriction
imposes nothing here.

A grant under (b) recorded in the consuming manifest by an explicit
operator command is an authored, reviewable manifest edit that is meant
to propagate with the project; it is not an interactive approval
decision under [req-sc-010](#req-sc-010). At this revision,
content-bound grants are normative only for MCP servers; other
executable types remain governed by [req-sc-009](#req-sc-009) and
[req-sc-010](#req-sc-010). At this revision the manifest key that
records a (b) grant and the byte construction of the fingerprint input
are implementation-defined and documented by the implementation; a grant
therefore travels with the project between users of one implementation
but is not guaranteed to be recognized by another, which treats it as
not matching.

### 10.14 Executable trust precedence and audit fidelity

**Threat.** Two failure modes defeat centralized executable
governance. First, a project-level or user-level approval re-enables
an executable primitive that an organization policy has denied, or
the install-time gate and the post-install audit reach different
trust conclusions for the same primitive (a split-brain that lets a
denied primitive read as trusted, or the reverse). Second, a
governance requirement mandating that a package be present is
reported as unmet merely because that package's executable primitives
were withheld from deployment, making it impossible to both mandate a
package and let a consumer withhold its executables.

**Mitigations.**

<a id="req-sc-011"></a>
**[req-sc-011]** A conforming **consumer** implementation MUST resolve
every executable-primitive trust decision through a single deny-wins
precedence relation in which an organization policy denial (an
`executables.deny` entry or `executables.deny_all` in an applicable
`apm-policy.yml` per [Section 6](#6-policy-format-apm-policyyml))
overrides any project-level or user-level grant for the same package
and executable type. A consumer MUST reach the identical allow-or-deny
outcome for identical inputs whether the decision gates deployment at
install time, is verified by a frozen install against the lockfile, or
classifies an already-installed primitive at audit time. A consumer MUST
NOT allow a project `apm.yml` grant or a user-local approval to
re-enable an executable primitive that an applicable organization
policy denies.

<a id="req-sc-012"></a>
**[req-sc-012]** A conforming **consumer** implementation that
evaluates a governance requirement mandating the presence of a package
(per [Section 6](#6-policy-format-apm-policyyml)) MUST determine
satisfaction of that requirement from the presence of the package in
the resolved lockfile, and MUST NOT condition it on whether that
package's executable primitives were deployed. When a required package
is present but one or more of its executable primitives are withheld
from deployment by the trust resolution of
[req-sc-011](#req-sc-011), a consumer MUST treat the presence
requirement as satisfied and MUST surface each withheld executable as
a diagnostic signal distinct from any missing-package violation.

### 10.15 Per-invocation executable consent

**Threat.** An operator runs `apm install` in a non-interactive context
(piped output, CI pipeline, `--frozen` mode) and a marketplace plugin
deploys `bin/` executables to the developer tool's PATH without any
visible consent signal, because the per-invocation warning is swallowed
by log redirection.

**Mitigation.**

<a id="req-sc-014"></a>
**[req-sc-014]** A conforming **consumer** implementation that supports
a per-invocation consent flag for `bin/` executable deployment MUST deny
that deployment by default when its standard output is not connected to a
terminal (i.e., the output stream is not a TTY), unless the operator has
explicitly opted in for that invocation. An explicit per-invocation opt-in
(for example `--trust-bin`) overrides the non-interactive default and
permits deployment. An explicit per-invocation opt-out (for example
`--no-trust-bin`) overrides the non-interactive default and denies
deployment even when the output IS a terminal. The `allowExecutables`
policy gate [req-sc-009](#req-sc-009) is evaluated before per-invocation
consent and always takes precedence: a policy-level denial cannot be
overridden by a per-invocation opt-in.

### 10.16 Authorized source-plan materialization

**Threat.** A package can hide hostile content in a source-only file or a
symlink entry, then reach a primitive target through a lifecycle path that
does not reuse the authorization and scan decision made for ordinary install.

**Mitigation.**

<a id="req-sc-015"></a>
**[req-sc-015]** A conforming **consumer** implementation MUST derive exactly
one authorized source-file set after target, package-subset, and executable
authorization for every primitive-materialization lifecycle, including
install and re-integration after uninstall. The set MUST exclude symlink
files and MUST NOT traverse symlinked directories. The consumer MUST apply
any pre-deployment content security scan to the full set before any
source-derived target write and MUST materialize primitive files only from that
same set; each primitive-integrator materialization path MUST consume the
canonical set rather than derive a second classifier. If a selected file
violates a blocking scan policy, the consumer MUST reject that materialization
before writing a source-derived target file unless the operator explicitly
forces the install. The consumer MUST NOT scan or materialize a
source-only file merely because it is present in the package tree. The
executable authorization used to derive the set remains governed by
[req-sc-009](#req-sc-009).

### 10.17 Native plugin namespace and ownership recovery

**Threat.** A foreign marketplace entry captures a consumer's reserved
identifier, or loss of the consumer-owned ledger causes registration cleanup
to overwrite unrelated host settings or retain stale activation keys.

**Mitigation.** [req-tg-013](#req-tg-013) permits namespace recovery only from
the exact directory-marketplace entry the consumer would generate, refuses a
foreign collision, reconciles only the declared reserved activation-key
suffix, preserves unrelated JSON values semantically, and commits catalog,
ledger, and settings writes as one rollback unit.

### 10.18 Native plugin activation

**Threat.** Native activation loads unlocked, unapproved, or unscanned
plugin content, captures another project's marketplace name, or rewrites
settings the consumer does not own.

**Mitigation.** [Section 8.5.11](#8511-native-plugin-activation-profile)
derives activation only from the lockfile, admits content through the gates
of [req-na-005](#req-na-005) bound to the approval digest of the plugin
root, checks deployed roots against the root digest of
[req-na-002](#req-na-002), writes only documented activation entries
([req-na-003](#req-na-003)), derives ownership from the previous and next
lockfile ([req-na-004](#req-na-004)), and requires per-project marketplace
names ([req-na-007](#req-na-007)).

**Residual.** Committed project-scope plugin roots and activation entries
load at session start without a consumer run, so a clone loads the
committed bytes, which a consumer checks against the recorded root digest
only when it next runs. A per-user approval does not travel with the clone, and
the target's own trust prompt is the remaining gate. A committed `true`
enable entry is a version-control enablement path that
[req-sc-010](#req-sc-010) does not cover (see
[Section 10.11](#1011-summary-table), row 12); it is not an approval under
[req-na-005](#req-na-005) for any other user. Because the approval digest of [req-na-005](#req-na-005) omits the executable bit, a change that only sets or clears that bit on an approved plugin root stays covered by the existing approval; the lock then records the new [req-na-002](#req-na-002) root digest, and the executable-authorization gates that [req-na-005](#req-na-005) also applies ([req-sc-009](#req-sc-009), [req-sc-010](#req-sc-010), [req-sc-011](#req-sc-011), [req-sc-014](#req-sc-014)) still decide whether that content is admitted.

---

## 11. Conformance

### 11.1 Conformance classes (normative)

This specification defines four conformance classes; this section
is the **sole normative home** for them. The forward pointer in
[Section 2](#2-conventions) is editorial.

| Class        | Role                                                                                  |
|--------------|---------------------------------------------------------------------------------------|
| Producer     | Emits a conforming `apm.yml`; optionally emits a conforming `apm.lock.yaml`. Conformance hooks: tag-release contract ([req-pr-004](#req-pr-004), [req-pr-005](#req-pr-005)). |
| Consumer     | Parses `apm.yml`, resolves dependencies per [Section 7](#7-dependency-resolution), writes `apm.lock.yaml`, deploys primitives per [Section 8](#8-primitive-type-system-and-target-matrix). |
| Registry     | **Reserved for a later version.** One normative anchor in 1.0.0: see [req-rg-001](#req-rg-001) (trust-anchor expectation). |
| Governance   | Parses `apm-policy.yml`, evaluates per [Section 6](#6-policy-format-apm-policyyml), gates a Consumer install. |

An implementation MAY claim more than one class. A toolchain
component that packs a project (the "producer toolchain") typically
acts as both Producer (it writes the manifest) and single-tenant
Consumer (it validates the manifest and writes a lockfile for its
own pack).

Section-level conformance summaries
([Section 4.9](#49-conformance-requirements-manifest),
[Section 5.7](#57-conformance-requirements-lockfile),
[Section 6.9](#69-conformance-requirements-governance),
[Section 7.11](#711-conformance-requirements-resolution),
[Section 8.7](#87-conformance-requirements-primitives-and-targets))
are reader-aids that restate the Appendix C rows for the section's
class. Appendix C is the canonical source of truth; on any
conflict between a section summary and Appendix C, Appendix C
wins.

### 11.2 How to claim conformance

An implementation claiming OpenAPM 1.0.0 conformance MUST publish a
conformance statement identifying:

1. Which conformance class(es) it claims.
2. The version of the specification it conforms to (`1.0.0`).
3. The list of OPTIONAL features it implements.
4. Any limitations or non-conformance points, with rationale.
5. Any additional conformance-statement content required by a specific
   requirement, including reserved namespace disclosure under
   [req-tg-013](#req-tg-013), native activation qualification under
   [req-na-001](#req-na-001), and fixture citations under
   [req-cf-002](#req-cf-002).
6. <a id="conformance-statement-case-rule"></a>If it claims the Governance class, or documents a case-insensitive
   host under [req-rs-016](#req-rs-016), the repository-coordinate
   case rule for every such host. Registry sources are
   case-insensitive under [req-rs-016](#req-rs-016) and
   [req-pl-018](#req-pl-018); the conformance statement records that
   fixed rule rather than choosing it. The declared host rule MUST
   agree across repository identity and policy matching, except for a
   deny-only widening under [req-pl-018](#req-pl-018) clause (b), which
   this section MUST then state. In 1.0.0 this
   information is a named prose section; a machine-readable carrier for it
   is reserved for a later version (see [Section 12.6](#126-machine-readable-conformance-manifest)).

### 11.3 Enumerated requirements by class

#### 11.3.1 Producer

[req-mf-001](#req-mf-001), [req-mf-002](#req-mf-002),
[req-mf-003](#req-mf-003), [req-mf-004](#req-mf-004),
[req-mf-005](#req-mf-005), [req-mf-014](#req-mf-014),
[req-mf-015](#req-mf-015), [req-mf-017](#req-mf-017),
[req-mf-021](#req-mf-021), [req-ext-002](#req-ext-002),
[req-pr-004](#req-pr-004), [req-pr-005](#req-pr-005) (SHOULD).

#### 11.3.2 Consumer

[req-mf-006](#req-mf-006), [req-mf-007](#req-mf-007),
[req-mf-008](#req-mf-008), [req-mf-009](#req-mf-009),
[req-mf-010](#req-mf-010), [req-mf-011](#req-mf-011),
[req-mf-012](#req-mf-012), [req-mf-013](#req-mf-013),
[req-mf-016](#req-mf-016), [req-mf-018](#req-mf-018),
[req-mf-019](#req-mf-019), [req-mf-020](#req-mf-020),
[req-mf-021](#req-mf-021), [req-mf-022](#req-mf-022),
[req-mf-023](#req-mf-023), [req-mf-024](#req-mf-024),
[req-mf-025](#req-mf-025), [req-mf-026](#req-mf-026),
[req-mf-027](#req-mf-027), [req-mf-028](#req-mf-028),
[req-mf-029](#req-mf-029), [req-mf-030](#req-mf-030),
[req-ext-001](#req-ext-001), [req-ext-003](#req-ext-003),
[req-lk-001](#req-lk-001), [req-lk-002](#req-lk-002),
[req-lk-003](#req-lk-003), [req-lk-004](#req-lk-004),
[req-lk-005](#req-lk-005), [req-lk-006](#req-lk-006),
[req-lk-007](#req-lk-007) (SHOULD), [req-lk-008](#req-lk-008),
[req-lk-009](#req-lk-009), [req-lk-010](#req-lk-010),
[req-lk-011](#req-lk-011), [req-lk-012](#req-lk-012),
[req-lk-013](#req-lk-013), [req-lk-014](#req-lk-014),
[req-lk-015](#req-lk-015), [req-lk-016](#req-lk-016),
[req-lk-017](#req-lk-017), [req-lk-018](#req-lk-018) (SHOULD),
[req-lk-019](#req-lk-019), [req-lk-020](#req-lk-020),
[req-lk-021](#req-lk-021), [req-lk-022](#req-lk-022),
[req-lk-023](#req-lk-023) (staged-replacement capability),
[req-lk-024](#req-lk-024),
[req-rs-001](#req-rs-001), [req-rs-002](#req-rs-002),
[req-rs-003](#req-rs-003), [req-rs-004](#req-rs-004),
[req-rs-005](#req-rs-005), [req-rs-006](#req-rs-006),
[req-rs-007](#req-rs-007), [req-rs-008](#req-rs-008),
[req-rs-009](#req-rs-009), [req-rs-010](#req-rs-010),
[req-rs-011](#req-rs-011), [req-rs-012](#req-rs-012),
[req-rs-013](#req-rs-013), [req-rs-014](#req-rs-014),
[req-rs-015](#req-rs-015), [req-rs-016](#req-rs-016),
[req-rs-017](#req-rs-017), [req-rs-018](#req-rs-018),
[req-pr-001](#req-pr-001), [req-pr-002](#req-pr-002),
[req-pr-003](#req-pr-003), [req-tg-001](#req-tg-001),
[req-pr-006](#req-pr-006), [req-pr-007](#req-pr-007),
[req-pr-008](#req-pr-008),
[req-tg-002](#req-tg-002), [req-tg-003](#req-tg-003),
[req-tg-004](#req-tg-004), [req-tg-005](#req-tg-005),
[req-tg-006](#req-tg-006), [req-tg-007](#req-tg-007),
[req-tg-008](#req-tg-008), [req-tg-009](#req-tg-009),
[req-tg-010](#req-tg-010), [req-tg-011](#req-tg-011),
[req-tg-012](#req-tg-012), [req-tg-013](#req-tg-013),
[req-tg-014](#req-tg-014), [req-tg-015](#req-tg-015),
[req-tg-016](#req-tg-016), [req-tg-017](#req-tg-017),
[req-tg-018](#req-tg-018), [req-tg-019](#req-tg-019),
[req-na-001](#req-na-001), [req-na-002](#req-na-002),
[req-na-003](#req-na-003), [req-na-004](#req-na-004),
[req-na-005](#req-na-005), [req-na-006](#req-na-006),
[req-na-007](#req-na-007),
[req-sc-001](#req-sc-001),
[req-sc-002](#req-sc-002), [req-sc-003](#req-sc-003),
[req-sc-004](#req-sc-004), [req-sc-005](#req-sc-005),
[req-sc-006](#req-sc-006), [req-sc-007](#req-sc-007),
[req-sc-008](#req-sc-008) (SHOULD), [req-sc-009](#req-sc-009),
[req-sc-010](#req-sc-010), [req-sc-011](#req-sc-011),
[req-sc-012](#req-sc-012), [req-sc-013](#req-sc-013),
[req-sc-014](#req-sc-014), [req-sc-015](#req-sc-015),
[req-sc-016](#req-sc-016),
[req-cf-001](#req-cf-001),
[req-cf-002](#req-cf-002),
[req-sid-001](#req-sid-001), [req-sid-002](#req-sid-002),
[req-sid-003](#req-sid-003) (SHOULD).

Consumers providing the Experimental root-source-replacement capability
([Appendix F](#appendix-f-experimental-outside-the-guarantee))
additionally conform to [req-rpl-001](#req-rpl-001),
[req-rpl-002](#req-rpl-002), [req-rpl-003](#req-rpl-003),
[req-rpl-004](#req-rpl-004).

#### 11.3.3 Registry

<a id="req-rg-001"></a>
**[req-rg-001]** A conforming **Registry** implementation
(reserved for a later version wire normativity) MUST serve archive bytes
such that the SHA-256 of those bytes equals the digest the
Registry advertises for the version, and MUST NOT mutate previously
published `(name, version)` bytes. When a Registry receives a
publish request for an `(name, version)` it has previously served,
the Registry MUST either (a) reject the publish request with a
diagnostic identifying the existing version, or (b) accept it
ONLY if the submitted archive bytes are byte-identical to the
previously-served bytes (idempotent republish). A Registry MUST
NOT replace the bytes of a previously-served `(name, version)`
under any circumstance. This is the trust anchor on which
[req-lk-013](#req-lk-013) and [req-rs-009](#req-rs-009) depend;
a later version will formalise the surrounding HTTP wire envelope.

#### 11.3.4 Governance

[req-pl-001](#req-pl-001), [req-pl-002](#req-pl-002),
[req-pl-003](#req-pl-003), [req-pl-004](#req-pl-004),
[req-pl-005](#req-pl-005), [req-pl-006](#req-pl-006),
[req-pl-007](#req-pl-007), [req-pl-008](#req-pl-008),
[req-pl-009](#req-pl-009), [req-pl-010](#req-pl-010),
[req-pl-011](#req-pl-011), [req-pl-012](#req-pl-012),
[req-pl-013](#req-pl-013), [req-pl-014](#req-pl-014),
[req-pl-015](#req-pl-015), [req-pl-016](#req-pl-016),
[req-pl-017](#req-pl-017), [req-pl-018](#req-pl-018),
[req-pl-019](#req-pl-019), [req-pl-020](#req-pl-020),
[req-pl-021](#req-pl-021), [req-pl-022](#req-pl-022),
[req-sid-001](#req-sid-001), [req-sid-002](#req-sid-002),
[req-sid-003](#req-sid-003) (SHOULD).

### 11.4 Worked conformance examples (informative)

#### 11.4.1 Producer example

A minimal artifact a Producer emits:

```yaml
# apm.yml
name: contoso/security-baseline
version: "2.3.1"
description: Security baseline skills and instructions for contoso projects.
license: MIT
target: [copilot, claude]

dependencies:
  apm:
    - contoso/common-prompts#^1.0.0
```

This artifact satisfies [req-mf-001](#req-mf-001),
[req-mf-002](#req-mf-002), [req-mf-003](#req-mf-003),
[req-mf-004](#req-mf-004), [req-mf-005](#req-mf-005).

#### 11.4.2 Consumer example

A Consumer reading the manifest above produces the lockfile:

```yaml
lockfile_version: "2"
apm_version: "0.7.0"
dependencies:
  - repo_url: github.com/contoso/common-prompts
    resolved_commit: "a1b2c3d4e5f6789012345678901234567890abcd"
    resolved_ref: "^1.0.0"
    constraint: "^1.0.0"
    resolved_tag: v1.4.2
    resolved_at: "2026-05-10T20:14:00+00:00"
    content_hash: "sha256:0102030405060708091011121314151617181920212223242526272829303132"
    depth: 1
    deployed_files:
      - .github/prompts/review.prompt.md
    deployed_file_hashes:
      .github/prompts/review.prompt.md: "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
```

This artifact satisfies [req-lk-001](#req-lk-001),
[req-lk-002](#req-lk-002), [req-lk-003](#req-lk-003),
[req-lk-008](#req-lk-008), [req-lk-011](#req-lk-011),
[req-lk-012](#req-lk-012), [req-lk-015](#req-lk-015),
[req-lk-016](#req-lk-016), and (via the resolution that produced
it) [req-rs-001](#req-rs-001), [req-rs-002](#req-rs-002).

#### 11.4.3 Governance example

The following policy chain is evaluated by a Governance
implementation; an install that resolves to the lockfile in
[Section 11.4.2](#1142-consumer-example) is accepted (no
unbounded direct deps, dependency in `contoso/*` allow-list) and is
written to disk:

```yaml
name: contoso-baseline
enforcement: block
fetch_failure: block
dependencies:
  allow:
    - contoso/*
  require_pinned_constraint: true
  max_depth: 25
```

This evaluation exercises [req-pl-002](#req-pl-002),
[req-pl-005](#req-pl-005), [req-pl-007](#req-pl-007),
[req-pl-008](#req-pl-008).

#### 11.4.4 Registry example

Reserved for a later version wire-format normativity. A Registry claiming
conformance against the 1.0.0 trust-anchor requirement
([req-rg-001](#req-rg-001)) MUST publish an addendum statement
enumerating the immutability guarantees and the digest algorithm
served.

---

## 12. Conformance test methodology

### 12.1 Statement IDs

Every normative MUST, SHOULD, or MAY statement in this document
carries a stable `id="req-xxx"` anchor immediately preceding the
statement. These IDs are the contract between the specification and
its conformance suite: the test suite cites IDs, the specification
publishes them.

### 12.2 Hybrid binding (statement-anchored + fixture-anchored)

This specification adopts a **hybrid** conformance binding:

- Statement-anchored: every MUST/SHOULD/MAY carries a `req-xxx` ID.
  Conformance-suite tests reference the ID either in a docstring or
  via a pytest marker (`@pytest.mark.req("req-mf-005")`).
- Fixture-anchored: a subset of requirements that lend themselves to
  black-box file-in / file-out testing (round-trip, malicious
  archive, merge-table, semver dialect) MUST additionally carry a
  fixture directory under `tests/fixtures/spec-conformance/`. The
  seed fixture tree shipped at spec publication is enumerated in
  [Section 12.4](#124-fixture-layout-informative).

### 12.3 CI binding

A single CI job named `Spec conformance` is RECOMMENDED. The job:

1. Treats the HTML requirement anchors (`<a id="req-XXX"></a>`) in the
   spec body as the canonical statement list, and treats both the
   requirements manifest at
   [`docs/public/specs/manifests/openapm-v1.0.0.requirements.yml`](/apm/specs/manifests/openapm-v1.0.0.requirements.yml)
   (see [Section 12.6](#126-machine-readable-conformance-manifest))
   and the [Appendix C](#appendix-c-index-of-normative-statements)
   table as derived projections that MUST agree with the canonical
   anchors.
2. Walks the conformance suite for ID references (docstrings,
   markers, or fixture directory names) and builds the set of
   referenced IDs.
3. Fails if any declared ID has zero references (orphan in the
   spec) or any referenced ID is not declared (orphan in the
   tests).
4. As a guard against drift in the non-normative companions, the
   same job MAY fail when any `MUST`, `SHOULD`, or `MAY` token
   appears in `docs/src/content/docs/reference/**` (the companion
   pages SHOULD NOT carry normative keywords).

<a id="req-cf-002"></a>
**[req-cf-002]** A **Consumer** or **Producer** claiming OpenAPM
1.0.0 conformance MUST publish a conformance statement (see
[Section 11.2](#112-how-to-claim-conformance)) that cites the test
invocation exercising every `req-XXX` statement in its declared
class against the seed fixture tree under
`tests/fixtures/spec-conformance/`. The conformance statement MUST
list, for each `req-XXX` in scope, the fixture path and the
assertion that exercises it.

### 12.4 Fixture layout (informative)

The conformance seed fixture tree shipped with this specification
lives at `tests/fixtures/spec-conformance/`. Concrete on-disk
files:

```
tests/fixtures/spec-conformance/
  README.md
  manifest/
    valid-minimal.yml
    invalid-missing-name.yml
    invalid-no-source-key.yml
    x-extension-roundtrip.yml
  lockfile/
    materialization-sort-exclusion.yml
    v1-git-only.yml
    v2-with-registry.yml
    round-trip-unknown-fields.yml
  policy/
    valid-extends.yml
    invalid-extends-cycle.yml
  resolution/
    semver-dialect.json
  source-plan/
    req-sc-015.json
  native-activation/
    req-na-004.json
```

Conformance-suite expansion (additional fixtures for archive
path-traversal, merge-table cases, etc.) tracks here in subsequent
revisions; the seed set above is the 1.0.0 minimum that
implementations can run against immediately.

The lockfile fixture `materialization-sort-exclusion.yml` exercises
`materialization_repo_url` sort-exclusion while
`v1-git-only.yml` exercises transactional spelling migration and
collision refusal through the [req-lk-022](#req-lk-022) conformance
oracles.

The `source-plan/req-sc-015.json` oracle describes selected materialized
content, source-only content, and excluded symlink files and directories
for [req-sc-015](#req-sc-015). A consumer uses the oracle to demonstrate
that scanning and materialization share the same authorized source set
through both install and re-integration; each lifecycle result matches
the oracle's authorized paths.

The `native-activation/req-na-004.json` oracle gives previous and next
lockfile plugin sets with settings content before an operation, and the
settings content and conflict diagnostics expected afterwards, for
[req-na-004](#req-na-004). A consumer uses it to show that it adds only what
the next lockfile needs, removes only what the previous lockfile produced,
preserves unrelated keys, explicit `false` values and manual keys under its
marketplace name, reports a moved, renamed, or foreign binding instead of deleting it,
leaves unparseable settings untouched, and declares a relative path at
project scope.

### 12.5 Round-trip conformance (normative)

<a id="req-cf-001"></a>
**[req-cf-001]** A conforming **Consumer** implementation MUST
satisfy an **idempotent round-trip** on any conforming manifest
and lockfile: re-parsing and re-serialising either artifact MUST
produce a byte-equivalent file (modulo trailing newline and YAML
flow-style cosmetics that the implementation is permitted to
canonicalise per [Section 4.3.4](#434-canonical-normalisation-writer-requirements) and
[Section 5.2](#52-per-entry-fields)). Unknown top-level keys, `x-*`
extension entries (per [req-ext-001](#req-ext-001),
[req-lk-014](#req-lk-014)), and fields the implementation does
not understand MUST be preserved verbatim across round-trip.

### 12.6 Machine-readable conformance manifest

The requirements manifest of this version,
[`openapm-v1.0.0.requirements.yml`](/apm/specs/manifests/openapm-v1.0.0.requirements.yml),
is normative. It enumerates every requirement anchor of this document
with its keyword, section and class (`conformance_class`), and a
conformance claim names it (see
[Citing this specification](#citing-this-specification)). It is a
projection of the anchors, as the
[Appendix C](#appendix-c-index-of-normative-statements) table is: where
either disagrees with the anchors, the anchors are authoritative. The
manifest validates against
[`requirements-v0.1.schema.json`](/apm/specs/schemas/requirements-v0.1.schema.json).
A per-requirement fixture-path shape and cross-implementation result
aggregation are reserved for a later version.

The OpenAPM v0.1 companion manifest,
[`openapm-v0.1.requirements.yml`](/apm/specs/manifests/openapm-v0.1.requirements.yml),
keeps its bytes. It was informative for the v0.1 Working Draft and is not
part of this version's file set.

---

## Citing this specification

External documents, tooling, and conformance statements MUST cite
this specification using a stable URL. The published docs site provides
exact URLs and moving aliases:

| URL                                                  | Resolves to                  | Use when |
|------------------------------------------------------|------------------------------|----------|
| `https://microsoft.github.io/apm/spec/v1.0.0`       | This document (1.0.0)        | Exact URL: toolchain or test fixture pin. An exact URL never moves, never 404s and never redirects to a different version. |
| `https://microsoft.github.io/apm/spec/v0.1`         | The OpenAPM v0.1 Working Draft | Exact URL of the frozen v0.1 draft. |
| `https://microsoft.github.io/apm/spec/v1.0`         | Newest published 1.0.x       | Moving alias for prose citation. Toolchains MUST NOT pin to it. |
| `https://microsoft.github.io/apm/spec/v1`           | Newest published 1.x         | Moving alias for prose citation. Toolchains MUST NOT pin to it. |
| `https://microsoft.github.io/apm/spec/latest`       | Newest published non-rc version | Moving alias for prose citation. Toolchains MUST NOT pin to it. |
| `https://microsoft.github.io/apm/spec`              | Alias of `latest`            | Short prose citation. Same restriction as `latest`. |

A conformance claim under [req-cf-002](#req-cf-002) names the exact
version it claims, its requirements manifest
([`openapm-v1.0.0.requirements.yml`](/apm/specs/manifests/openapm-v1.0.0.requirements.yml)
for this version) and the seed fixtures it ran.

Each schema's embedded `$id` identifies it. Toolchains MUST pin to that
URL verbatim; a published schema's bytes never change. Every earlier
schema URL stays available with unchanged bytes;
[Appendix A](#appendix-a-normative-json-schemas-inline) lists the
resources this version selects.

## Appendix A. Normative JSON Schemas (inline)

The schemas below define this specification's normative structural contract.

> **History (informative).** Amendment 0.1.48 selects a corrected manifest resource;
> amendment 0.1.46 selects an independent lockfile resource that adds manifest
> extensions to the 0.1.41 lockfile contract, and amendment 0.1.60 selects a
> further lockfile resource that adds `target_subset` and `subset_pairings`
> ([req-rs-018](#req-rs-018)) to the 0.1.46 contract, and amendment 0.1.68
> selects a lockfile resource that adds version `"4"`
> ([req-lk-016](#req-lk-016)) to the 0.1.60 contract. All use distinct `$id`
> URLs. The earlier v0.1 and 0.1.41 manifest resources and the 0.1.41,
> 0.1.46 and 0.1.60 lockfile resources remain available with unchanged IDs
> and bytes.
> OpenAPM 1.0.0 adopts these selections, and amendment 0.1.89 selects the
> manifest resource that admits the empty `targets:` list. OpenAPM 1.0.0
> publishes no new schema `$id`: it selects the published resources in the
> table below.

| Schema                | Authoritative source (in-tree)                                                                       |
|-----------------------|------------------------------------------------------------------------------------------------------|
| Manifest (`apm.yml`)  | [`schemas/manifest-v0.1.89.schema.json`](/apm/specs/schemas/manifest-v0.1.89.schema.json) (JSON Schema 2020-12): the 0.1.48 constraints plus the empty `targets:` list of amendment 0.1.89. |
| Lockfile (`apm.lock.yaml`) | [`schemas/lockfile-v0.1.68.schema.json`](/apm/specs/schemas/lockfile-v0.1.68.schema.json) (JSON Schema 2020-12). |
| Policy (`apm-policy.yml`) | [`schemas/policy-1.0.0-rc.2.schema.json`](/apm/specs/schemas/policy-1.0.0-rc.2.schema.json) (JSON Schema 2020-12): the constraints of amendment 0.1.92. |
| Requirements manifest | [`schemas/requirements-v0.1.schema.json`](/apm/specs/schemas/requirements-v0.1.schema.json) (JSON Schema 2020-12), which validates [`manifests/openapm-v1.0.0.requirements.yml`](/apm/specs/manifests/openapm-v1.0.0.requirements.yml). |
| Source replacements manifest (Experimental, [Appendix F](#appendix-f-experimental-outside-the-guarantee)) | [`schemas/manifest-source-replacements-v1.schema.json`](/apm/specs/schemas/manifest-source-replacements-v1.schema.json), opt-in, outside the guarantee. |
| Source replacements lock version 3 (Experimental, [Appendix F](#appendix-f-experimental-outside-the-guarantee)) | [`schemas/lockfile-source-replacements-v1.schema.json`](/apm/specs/schemas/lockfile-source-replacements-v1.schema.json), outside the guarantee. |
| Claude-Code marketplace (informational, emitted output) | `tests/fixtures/schemas/claude-code-marketplace.schema.json`         |
| Claude-Code plugin (informational, emitted output)      | `tests/fixtures/schemas/claude-code-plugin.schema.json`              |

Consumers checking the structural constraints for [req-mf-025](#req-mf-025)
can use the 0.1.41 resources (noting their known rejections of valid dependency
forms described below) or the corrected 0.1.48 manifest candidate.
The latter checks Git subpaths, registry identities and the MCP forms already
defined in Sections 4.3.2 and 4.3.6, including [req-mf-011](#req-mf-011) and
[req-mf-012](#req-mf-012), in both dependency blocks. Consumers checking
dependency source-identity constraints under req-mf-011 and MCP transport
obligations under req-mf-012 should validate against the 0.1.48 resource or
the prose directly; the older resources reject valid forms for those
requirements. Changing prose or upgrading a CLI does not change a cached
schema's bytes. Adopting the new explicit identity requires its publication
and a supporting CLI.

The selected 0.1.46 lockfile schema additionally
checks the `extensions` mapping's key names for [req-ext-003](#req-ext-003);
its values remain unconstrained. Validation against older structural schemas
does not waive newer prose or runtime requirements.

The replacement resources stage the structural part of proposal 0.1.54.
Their semantic constraints (canonical matching, table/evidence agreement,
source verification and graph safety) are defined in Section 4.8.1 and
exercised against the consumer; schema validation alone does not establish
them. No earlier schema URL or bytes are replaced.
Offline validators load both candidate resources and their referenced
0.1.48 manifest and 0.1.46 lockfile resources; no network fetch is required.

`src/apm_cli/policy/schema.py` is a **non-normative cross-reference**;
the policy JSON Schema is authoritative. Manifest and lockfile validation
are JSON-Schema-only in this version; a reference Python validator MAY be added
in a future minor revision without normative effect.

Where a JSON Schema and the prose of this specification disagree,
the **prose** is authoritative and the schema is treated as an
errata candidate.

---

## Appendix B. Registry HTTP API (reserved for a later version)

The registry HTTP API is **non-normative** in 1.0.0.

The companion page
[`registry-http-api.md`](../../reference/registry-http-api/) is
informational. a later version of this specification will define the wire
contract normatively once independent server implementations exist.
Until then, conforming Consumers MAY implement the wire contract
described in the companion page but MUST NOT claim normative
Registry conformance against 1.0.0, with the single exception of
the trust-anchor expectation in [req-rg-001](#req-rg-001).

Reserved for inclusion in a later version (sketch only, non-normative in
1.0.0):

- Archive container binding on the registry wire (`application/gzip`
  over `tar`, or `application/zip`, under the identical limits of
  [req-sc-004](#req-sc-004)).
- Publisher attestation envelope (in-toto / SLSA; binds version to
  publisher identity; see
  [Section 10.12](#1012-publisher-provenance-and-attestations-reserved-for-a-later-version)).
- Yank / withdrawal semantics (see
  [Section 7.9](#79-version-withdrawal-reserved-for-a-later-version)).

The class slot is reserved so that a later version does not require
renumbering of conformance classes.

---

## Appendix C. Index of normative statements

Conditional requirements retain the applicability limits in their bodies.
In particular, [req-lk-023](#req-lk-023) applies only to the
staged-replacement capability, not every consumer implementation. The
consent exception of [req-lk-024](#req-lk-024) applies only to an
uninstall the user explicitly consents to on that invocation.

| ID                                       | Keyword | Section | Class       |
|------------------------------------------|---------|---------|-------------|
| [req-mf-001](#req-mf-001)                | MUST    | 4.1     | producer    |
| [req-mf-002](#req-mf-002)                | MUST    | 4.1     | producer    |
| [req-mf-003](#req-mf-003)                | MUST    | 4.1     | producer    |
| [req-mf-004](#req-mf-004)                | SHOULD  | 4.1     | producer    |
| [req-mf-005](#req-mf-005)                | MUST    | 4.2.1   | producer    |
| [req-mf-006](#req-mf-006)                | MUST    | 4.1     | consumer    |
| [req-mf-007](#req-mf-007)                | MUST    | 4.3.1   | consumer    |
| [req-mf-008](#req-mf-008)                | MUST    | 4.3.3   | consumer    |
| [req-mf-009](#req-mf-009)                | MUST    | 4.3.4   | consumer    |
| [req-mf-010](#req-mf-010)                | MUST    | 4.3.2   | consumer    |
| [req-mf-011](#req-mf-011)                | MUST    | 4.3.2   | consumer    |
| [req-mf-012](#req-mf-012)                | MUST    | 4.3.6   | consumer    |
| [req-mf-013](#req-mf-013)                | MUST    | 4.5     | consumer    |
| [req-mf-014](#req-mf-014)                | MUST    | 4.2.3   | producer    |
| [req-mf-015](#req-mf-015)                | MUST    | 4.2.3   | producer    |
| [req-mf-016](#req-mf-016)                | MUST    | 4.3.5   | consumer    |
| [req-mf-017](#req-mf-017)                | MUST    | 4.7     | producer    |
| [req-mf-018](#req-mf-018)                | MUST    | 4.6.1   | consumer    |
| [req-mf-019](#req-mf-019)                | MUST    | 4.2.4   | consumer    |
| [req-mf-020](#req-mf-020)                | MUST    | 4.1     | consumer    |
| [req-mf-021](#req-mf-021)                | MUST    | 4.8     | producer    |
| [req-mf-022](#req-mf-022)                | MUST    | 4.3.2   | consumer    |
| [req-mf-023](#req-mf-023)                | MUST    | 4.5     | consumer    |
| [req-mf-024](#req-mf-024)                | MUST    | 4.3.2   | consumer    |
| [req-mf-025](#req-mf-025)                | MUST    | 4.3.2   | consumer    |
| [req-mf-026](#req-mf-026)                | MUST    | 4.5     | consumer    |
| [req-mf-027](#req-mf-027)                | MUST    | 4.5     | consumer    |
| [req-mf-028](#req-mf-028)                | MUST    | 4.2.5   | consumer    |
| [req-mf-029](#req-mf-029)                | MUST    | 4.2.5   | consumer    |
| [req-mf-030](#req-mf-030)                | MUST    | 4.2.1   | consumer    |
| [req-ext-001](#req-ext-001)              | MUST    | 4.1     | consumer    |
| [req-ext-002](#req-ext-002)              | MUST    | 4.1     | producer    |
| [req-ext-003](#req-ext-003)              | MUST    | 4.6.2   | consumer    |
| [req-lk-001](#req-lk-001)                | MUST    | 5.1     | consumer    |
| [req-lk-002](#req-lk-002)                | MUST    | 5.4     | consumer    |
| [req-lk-003](#req-lk-003)                | MUST    | 5.2     | consumer    |
| [req-lk-004](#req-lk-004)                | MUST    | 5.4     | consumer    |
| [req-lk-005](#req-lk-005)                | MUST    | 5.5     | consumer    |
| [req-lk-006](#req-lk-006)                | MUST    | 5.5     | consumer    |
| [req-lk-007](#req-lk-007)                | SHOULD  | 5.5     | consumer    |
| [req-lk-008](#req-lk-008)                | MUST    | 5.6     | consumer    |
| [req-lk-009](#req-lk-009)                | MUST    | 5.6     | consumer    |
| [req-lk-010](#req-lk-010)                | MUST    | 5.6     | consumer    |
| [req-lk-011](#req-lk-011)                | MUST    | 5.2     | consumer    |
| [req-lk-012](#req-lk-012)                | MUST    | 5.2     | consumer    |
| [req-lk-013](#req-lk-013)                | MUST    | 5.2     | consumer    |
| [req-lk-014](#req-lk-014)                | MUST    | 5.2     | consumer    |
| [req-lk-015](#req-lk-015)                | MUST    | 5.6.4   | consumer    |
| [req-lk-016](#req-lk-016)                | MUST    | 5.2     | consumer    |
| [req-lk-017](#req-lk-017)                | MUST    | 5.2     | consumer    |
| [req-lk-018](#req-lk-018)                | SHOULD  | 5.5     | consumer    |
| [req-lk-019](#req-lk-019)                | MUST    | 5.2     | consumer    |
| [req-lk-020](#req-lk-020)                | MUST    | 5.2     | consumer    |
| [req-lk-021](#req-lk-021)                | MUST    | 5.2     | consumer    |
| [req-lk-022](#req-lk-022)                | MUST    | 5.2     | consumer    |
| [req-lk-023](#req-lk-023)                | MUST    | 5.2.1   | consumer    |
| [req-lk-024](#req-lk-024)                | MUST    | 5.2     | consumer    |
| [req-lk-025](#req-lk-025)                | MUST    | 5.2     | consumer    |
| [req-pl-001](#req-pl-001)                | MUST    | 6.1     | governance  |
| [req-pl-002](#req-pl-002)                | MUST    | 6.2     | governance  |
| [req-pl-003](#req-pl-003)                | MUST    | 6.4     | governance  |
| [req-pl-004](#req-pl-004)                | MUST    | 6.4     | governance  |
| [req-pl-005](#req-pl-005)                | MUST    | 6.5     | governance  |
| [req-pl-006](#req-pl-006)                | MUST    | 6.4     | governance  |
| [req-pl-007](#req-pl-007)                | MUST    | 6.3.1   | governance  |
| [req-pl-008](#req-pl-008)                | MUST    | 6.3.1   | governance  |
| [req-pl-009](#req-pl-009)                | MUST    | 6.6     | governance  |
| [req-pl-010](#req-pl-010)                | MUST    | 6.2     | governance  |
| [req-pl-011](#req-pl-011)                | MUST    | 6.1.1   | governance  |
| [req-pl-012](#req-pl-012)                | MUST    | 6.1.1   | governance  |
| [req-pl-013](#req-pl-013)                | MUST    | 6.8     | governance  |
| [req-pl-014](#req-pl-014)                | MUST    | 6.8     | governance  |
| [req-pl-015](#req-pl-015)                | MUST    | 6.3.5   | governance  |
| [req-pl-016](#req-pl-016)                | MUST    | 6.8     | governance  |
| [req-pl-017](#req-pl-017)                | MUST    | 6.8     | governance  |
| [req-pl-018](#req-pl-018)                | MUST    | 6.3.1   | governance  |
| [req-pl-019](#req-pl-019)                | MUST    | 6.8.1   | governance  |
| [req-pl-020](#req-pl-020)                | MUST    | 6.8.1   | governance  |
| [req-pl-021](#req-pl-021)                | MUST    | 6.1     | governance  |
| [req-pl-022](#req-pl-022)                | MUST    | 6.1     | governance  |
| [req-rs-001](#req-rs-001)                | MUST    | 7.2     | consumer    |
| [req-rs-002](#req-rs-002)                | MUST    | 7.3     | consumer    |
| [req-rs-003](#req-rs-003)                | MUST    | 7.3     | consumer    |
| [req-rs-004](#req-rs-004)                | MUST    | 7.5     | consumer    |
| [req-rs-005](#req-rs-005)                | MUST    | 7.6     | consumer    |
| [req-rs-006](#req-rs-006)                | MUST    | 7.2     | consumer    |
| [req-rs-007](#req-rs-007)                | MUST    | 7.3     | consumer    |
| [req-rs-008](#req-rs-008)                | MUST    | 7.1     | consumer    |
| [req-rs-009](#req-rs-009)                | MUST    | 7.5.1   | consumer    |
| [req-rs-010](#req-rs-010)                | MUST    | 7.2     | consumer    |
| [req-rs-011](#req-rs-011)                | MUST    | 7.7     | consumer    |
| [req-rs-012](#req-rs-012)                | MUST    | 7.7     | consumer    |
| [req-rs-013](#req-rs-013)                | MUST    | 7.2     | consumer    |
| [req-rs-014](#req-rs-014)                | MUST    | 7.3.1   | consumer    |
| [req-rs-015](#req-rs-015)                | MUST    | 7.5     | consumer    |
| [req-rs-016](#req-rs-016)                | MUST    | 7.2     | consumer    |
| [req-rs-017](#req-rs-017)                | MUST    | 7.7     | consumer    |
| [req-rs-018](#req-rs-018)                | MUST    | 7.4.1   | consumer    |
| [req-pr-001](#req-pr-001)                | MUST    | 8.2     | consumer    |
| [req-pr-002](#req-pr-002)                | MUST    | 8.3     | consumer    |
| [req-pr-003](#req-pr-003)                | MUST    | 8.3     | consumer    |
| [req-pr-004](#req-pr-004)                | MUST    | 7.8     | producer    |
| [req-pr-005](#req-pr-005)                | SHOULD  | 7.8     | producer    |
| [req-pr-006](#req-pr-006)                | MUST    | 8.1     | consumer    |
| [req-pr-007](#req-pr-007)                | MUST    | 8.1     | consumer    |
| [req-pr-008](#req-pr-008)                | MUST    | 8.3.1   | consumer    |
| [req-tg-001](#req-tg-001)                | MUST    | 8.4     | consumer    |
| [req-tg-002](#req-tg-002)                | MUST    | 8.5     | consumer    |
| [req-tg-003](#req-tg-003)                | MUST    | 8.5     | consumer    |
| [req-tg-004](#req-tg-004)                | MUST    | 4.2.1   | consumer    |
| [req-tg-005](#req-tg-005)                | MUST    | 8.5     | consumer    |
| [req-tg-006](#req-tg-006)                | MUST    | 8.5     | consumer    |
| [req-tg-007](#req-tg-007)                | MUST    | 8.5     | consumer    |
| [req-tg-008](#req-tg-008)                | MUST    | 8.5.3   | consumer    |
| [req-tg-009](#req-tg-009)                | MUST    | 8.5.1   | consumer    |
| [req-tg-010](#req-tg-010)                | MUST    | 8.5.4   | consumer    |
| [req-tg-011](#req-tg-011)                | MUST    | 8.5.5   | consumer    |
| [req-tg-012](#req-tg-012)                | MUST    | 8.5.6   | consumer    |
| [req-tg-013](#req-tg-013)                | MUST    | 8.5.7   | consumer    |
| [req-tg-014](#req-tg-014)                | MUST    | 8.5.8   | consumer    |
| [req-tg-015](#req-tg-015)                | MUST    | 8.5.1   | consumer    |
| [req-tg-016](#req-tg-016)                | MUST    | 8.5.9   | consumer    |
| [req-tg-017](#req-tg-017)                | MUST    | 8.5.9   | consumer    |
| [req-tg-018](#req-tg-018)                | MUST    | 8.5.10  | consumer    |
| [req-tg-019](#req-tg-019)                | MUST    | 8.4     | consumer    |
| [req-na-001](#req-na-001)                | MUST    | 8.5.11  | consumer    |
| [req-na-002](#req-na-002)                | MUST    | 8.5.11  | consumer    |
| [req-na-003](#req-na-003)                | MUST    | 8.5.11  | consumer    |
| [req-na-004](#req-na-004)                | MUST    | 8.5.11  | consumer    |
| [req-na-005](#req-na-005)                | MUST    | 8.5.11  | consumer    |
| [req-na-006](#req-na-006)                | MUST    | 8.5.11  | consumer    |
| [req-na-007](#req-na-007)                | MUST    | 8.5.11  | consumer    |
| [req-sc-001](#req-sc-001)                | MUST    | 10.4    | consumer    |
| [req-sc-002](#req-sc-002)                | MUST    | 10.9    | consumer    |
| [req-sc-003](#req-sc-003)                | MUST    | 10.3    | consumer    |
| [req-sc-004](#req-sc-004)                | MUST    | 10.5    | consumer    |
| [req-sc-005](#req-sc-005)                | MUST    | 10.3    | consumer    |
| [req-sc-006](#req-sc-006)                | MUST    | 4.2.3   | consumer    |
| [req-sc-007](#req-sc-007)                | MUST    | 10.3    | consumer    |
| [req-sc-008](#req-sc-008)                | SHOULD  | 10.3    | consumer    |
| [req-sc-009](#req-sc-009)                | MUST    | 10.13   | consumer    |
| [req-sc-010](#req-sc-010)                | MUST    | 10.13   | consumer    |
| [req-sc-011](#req-sc-011)                | MUST    | 10.14   | consumer    |
| [req-sc-012](#req-sc-012)                | MUST    | 10.14   | consumer    |
| [req-sc-013](#req-sc-013)                | MUST    | 10.3    | consumer    |
| [req-sc-014](#req-sc-014)                | MUST    | 10.15   | consumer    |
| [req-sc-015](#req-sc-015)                | MUST    | 10.16   | consumer    |
| [req-sc-016](#req-sc-016)                | MUST    | 10.13   | consumer    |
| [req-rg-001](#req-rg-001)                | MUST    | 11.3.3  | registry    |
| [req-cf-001](#req-cf-001)                | MUST    | 12.5    | consumer    |
| [req-cf-002](#req-cf-002)                | MUST    | 12.3    | consumer    |
| [req-rpl-001](#req-rpl-001)              | MUST    | 4.8.1   | consumer    |
| [req-rpl-002](#req-rpl-002)              | MUST    | 4.8.1   | consumer    |
| [req-rpl-003](#req-rpl-003)              | MUST    | 4.8.1   | consumer    |
| [req-rpl-004](#req-rpl-004)              | MUST    | 4.8.1   | consumer    |
| [req-sid-001](#req-sid-001)              | MUST    | 9.6     | consumer, governance |
| [req-sid-002](#req-sid-002)              | MUST    | 9.6     | consumer, governance |
| [req-sid-003](#req-sid-003)              | SHOULD  | 9.6     | consumer, governance |

**Total normative statements: 158** (152 MUST, 6 SHOULD). The four
req-rpl rows are Experimental, outside the compatibility guarantee
([Appendix F](#appendix-f-experimental-outside-the-guarantee)).

---

## Appendix D. Revision history

| Version | Date       | Changes                                                  |
|---------|------------|----------------------------------------------------------|
| 0.1     | 2026-05-10 | Initial editor's Working Draft.                          |
| 0.1-r2  | 2026-05-17 | Round-2 adversarial revision. Closed mandatory FOLDs F1-F10: pinned semver dialect (node-semver + semver 2.0.0); tri-modal transitive conflict resolution; vendor-host neutrality (default_host, pluggable policy discovery, host class via PSL+aliases); hash envelope on every stored hash; canonical git tree-hash definition; mirror-tolerant fetch; producer release contract (tag-version alignment, SHOULD-sign); update operation semantics; lockfile_version monotonicity; reserved-slot prose for 11 deferrals (workspaces, x-* extensions, machine-readable conformance, update --aggressive, frozen-default flip, target registry companion, version yank, attestations, registry HTTP, mirror-tolerance, .agents/ partition); inline JSON Schemas in Appendix A; YAML safe subset; archive container binding; credential redaction. Conformance-statement count: 56 -> 83. Companion seed fixture tree shipped under `tests/fixtures/spec-conformance/`. |
| 0.1.1   | 2026-05-24 | v1.1 editorial+defensive fold. Closed convergent round-2 followups: Section 12.3 CI-binding MUST-for-claim (req-cf-002); req-mf-019 class reclassification (producer -> consumer); three stale heading labels in req-cf-001 and Appendix E.4; depEntry oneOf source-key requirement plus new fixture `manifest/invalid-no-source-key.yml`; normative-count reconciliation across Section 1.3, Appendix C trailer, and this row; bare-hex pattern anchored to exactly 64 hex characters; req-sc-007 redaction scope extended to packed bundles, lockfiles, and audit records, plus producer secret-pattern refuse-to-pack rule; workspaces MUST-NOT-use in v0.1 (req-mf-021); nest-mode reject-in-v0.1 (req-rs-013); tag-name regex tightened to the semver.org 2.0.0 reference grammar; build-metadata tie-break rule (req-rs-014); mirror-tolerance editorial note (replicate-verbatim); req-rg-001 cross-references added in Section 7.5.1 and Section 10.5; bare-hex reader-tolerance deprecation horizon; interoperability informative note Section 6.1.2; conformance-summary precedence rule in Section 11.1; wildcard typo `x.y.x` -> `x.y.z`; resolved_by worked-example fragment in Section 7.4. Statement count: 83 -> 87. Drift-detection scaffolding lands in-spec and in-tree (informative machine-readable manifest at `docs/public/specs/manifests/openapm-v0.1.requirements.yml`; 4-way orphan_check + spec-conformance pytest suite + generated `CONFORMANCE.{md,json}` at repo root); Section 12.3 language updated to identify HTML anchors as the canonical source. No normative count change. |
| 0.1.2   | 2026-05-28 | Round-3 spec-guardian editorial fold (no new normative statements; statement count remains 87). Section 11.3.2 Consumer enumeration appended `[req-rs-014]` and `[req-cf-002]` (closing drift vs Appendix C). req-lk-005 extended: writers MUST canonicalise the `dependencies` list in ascending lexicographic order of (`repo_url`, `virtual_path`) so frozen-install diffs are stable across implementations. req-sc-003 extended: consumers MUST drop the originating Authorization header before issuing a cross-host-class redirect (closes the mirror-redirect token-leak surface in Section 10.3). req-rg-001 extended with publish-side idempotency clause: a Registry MUST either reject a republish or accept ONLY if bytes are byte-identical to the previously-served bytes. Section 6.2 + Section 6.3.1 defaults pinned: `fetch_failure` defaults to `warn` and `dependencies.require_resolution` defaults to `project-wins` (mirrored as advisory `"default"` annotations in `policy-v0.1.schema.json`). Manifest schema `conflict_resolution` enum aligned to prose: renamed `intersect` -> `intersection-pick`, dropped `nest` from the v0.1 enum (`nest` remains reserved-for-v0.2 per req-rs-013, now noted via schema `$comment`). Mode B silent-extension detector landed in `.github/workflows/spec-conformance.yml` and `tests/spec_conformance/mode_b_detector.sh`; closes the named sole-implementer rot risk by gating PRs that add substantive code under critical paths (`primitives/`, `deps/`, `policy/`, `registry/`, `runtime/`, `install/`, `integration/`) without a spec citation, with auditable `apm-spec-waiver:` opt-out. |
| 0.1.3   | 2026-06-16 | Spec-citation fold for the declarable integrity policy keys. Added two governance MUSTs under a new Section 6.8 "Integrity controls": [req-pl-013] (`security.integrity.require_hashes` -- fail-closed install when a resolved non-local dependency lacks a recorded hash in `apm.lock.yaml`, or the lockfile is absent/unreadable) and [req-pl-014] (`security.audit.fail_on_drift` -- audit exits non-zero on detected or indeterminate drift). Both keys are default-off and merge by logical OR (tighten-not-relax). Added the non-normative Section 6.3.6 `security` field reference and two merge-table rows; renumbered the governance conformance trailer 6.8 -> 6.9. Statement count: 87 -> 89 (84 MUST, 5 SHOULD). NOTE: a sibling spec-citation amendment also edits the shared count sites (Section 1.3, Appendix C trailer, this revision history); whichever lands second reconciles the cumulative total and takes the union of the added Appendix C rows. |
| 0.1.4   | 2026-06-16 | Normative addition (semver-zero `0.x` minor): added `[req-pl-015]` (Section 6.3.5, governance MUST) codifying unmanaged-artifact surfacing completeness -- a governance implementation evaluating policy over a populated primitive target tree MUST surface every file under a managed primitive target directory that is neither recorded in `apm.lock.yaml` nor matched by a configured `unmanaged_files.exclude` glob, each with its unmanaged reason and a supplemental dependency/MCP deny-conflict note where applicable; the inferred primitive type is carried where determinable and omitted otherwise; an excluded path MUST NOT be surfaced even when it also matches a deny pattern. The requirement body is structured as sub-clauses (a)/(b)/(c) so each obligation is individually citable. Added the `unmanaged_files.exclude` row to the Section 6.4 merge table (additive union, deduplicated, parent order preserved). The requirement governs reporting COMPLETENESS only; enforcement stays governed by `unmanaged_files.action`. Reconciled with the sibling 0.1.3 amendment (req-pl-013/req-pl-014): cumulative statement count 89 -> 90 (85 MUST, 5 SHOULD); Appendix C carries the union of all three new governance rows. |
| 0.1.5   | 2026-06-20 | Spec-citation fold for the executable primitive approval gate. Added new Section 10.13 "Executable primitive approval gate" with two consumer MUSTs: [req-sc-009] (deny deployment of any hook, bin, MCP server, or canvas extension from a dependency not listed in the effective `allowExecutables` approval set when the block is present -- fail closed) and [req-sc-010] (persist interactive approval decisions user-locally, not in the project `apm.yml`, so one developer's approval cannot propagate via VCS to teammates). Added rows 11 and 12 to the Section 10.11 summary table. Section 11.3.2 Consumer enumeration and Appendix C updated. Statement count: 90 -> 92 (87 MUST, 5 SHOULD). |
| 0.1.6   | 2026-06-25 | Spec-citation fold for executable trust precedence and audit fidelity. Added Section 10.14 with two consumer MUSTs: [req-sc-011] (executable trust resolves through one deny-wins precedence; an org executables.deny/deny_all overrides any project or user grant; the install gate and the audit MUST reach the identical outcome via the shared resolver) and [req-sc-012] (a required package's audit asserts lockfile presence, not executable deployment; a present-but-withheld required package satisfies the presence requirement and surfaces a distinct withheld-executable signal). Added rows 13 and 14 to the Section 10.11 summary table. Section 11.3.2 and Appendix C updated. Statement count 92 -> 94 (89 MUST, 5 SHOULD). |
| 0.1.7   | 2026-06-27 | Spec-citation fold for lockfile inventory metadata (closes the #1888 Mode-B silent-extension gate). Added [req-lk-019] (Section 5.2, consumer MUST): the optional per-entry `name` and `version` fields are self-asserted inventory metadata only -- preserved on round-trip per [req-lk-011], never a trust anchor, and never an identity, deduplication, or frozen-replay key (identity/replay derive solely from `repo_url`, `resolved_commit`, `resolved_tag`/`constraint`, and the recorded hash envelopes); their presence is additive and MUST NOT change `lockfile_version`. Added the `name` row to the Section 5.2 per-entry field table and broadened the `version` row note to non-semver sources; added `name` to the `entry` `$defs` in `lockfile-v0.1.schema.json` (sibling of `declared_license`). Section 11.3.2 Consumer enumeration and Appendix C updated. Statement count: 94 -> 95 (90 MUST, 5 SHOULD). |
| 0.1.8   | 2026-06-29 | Normative amendment (semver-zero `0.x` minor) to [req-lk-012]: redefined the `deployed_file_hashes` / `local_deployed_file_hashes` domain from "bytes as written to disk" to the *canonical content* -- UTF-8 text (decodable, no NUL byte) is hashed over its `\r\n` -> `\n` normalized form (a lone `\r` is preserved); binary is hashed raw. This makes the per-deployed-file hash platform-invariant so `apm audit --ci` no longer reports a false `content-integrity` drift when a file is checked out with `\r\n` on Windows (`core.autocrlf=true`) and `\n` on POSIX (apm#1952); it harmonizes `content-integrity` with the drift-replay normalizer. Preserving a bare `\r` keeps the carriage-return smuggling vector hash-visible. [req-lk-017] reworded to re-verify against the [req-lk-012] canonical domain rather than raw on-disk bytes (consistency, not a new obligation). Migration: lockfiles whose hashes were recorded on Windows before this amendment carry `\r\n`-domain hashes; one `apm install` re-records them in the canonical domain. No statement-count change (existing MUST modified, none added); 95 (90 MUST, 5 SHOULD). Subject to the Section 9.3 amendment panel + comment window. |
| 0.1.9   | 2026-07-04 | Spec-citation fold for network-free lockfile replay (closes the srobroek Mode-B silent-extension gate on the lockfile-seeded resolver cache). Added [req-rs-015] (Section 7.5, consumer MUST): a non-update install (not `apm update` and not `--refresh`/re-resolution) MUST replay a lockfile entry that records a `resolved_commit` by reusing that recorded commit as the resolution result without issuing any network ref-resolution -- no commits-API query, no `git ls-remote`, no clone -- for that entry, PROVIDED drift detection against the manifest reference does not require re-resolution; on drift or under an explicit `apm update`/`--refresh` ([req-rs-011], [req-rs-012]) the consumer MUST re-resolve over the network as usual. The recorded `resolved_commit` is the lockfile's resolution anchor ([req-lk-003]); replaying it is scoped to entries recording a `resolved_commit` WITHOUT a `resolved_tag` (git-literal and untagged-branch entries per [req-rs-003]), leaves content integrity subject to `tree_sha256` ([req-lk-015]) and `resolved_hash` ([req-lk-013]), and defines drift locally as the manifest `ref` no longer being character-equal to the lockfile `resolved_ref`; this makes a warm install of an already-locked reference network-free at the resolution step, extending the reproducible-and-offline resolution guarantee to commit-pinned and branch-tracking entries not covered by the semver-range equivalence of [req-rs-004]. Section 7.11 and Section 11.3.2 Consumer enumerations and Appendix C updated. Statement count: 95 -> 96 (91 MUST, 5 SHOULD). Subject to the Section 9.3 amendment panel + comment window. |
| 0.1.10  | 2026-07-04 | Spec-citation fold for Antigravity native instruction rules (closes the #1984 Mode-B silent-extension gate). Added [req-tg-005] (Section 8.5, consumer MUST): Antigravity instruction rules are deployed under `.agents/rules/<name>.md`, `applyTo` is rendered as `trigger: glob` plus `globs` (scalar or sequence), and compile-time deduplication only treats expected Antigravity rule filenames as deployed rules so unrelated `.md` files cannot suppress `AGENTS.md` content. Added `antigravity` to the Section 4.2.1 canonical target set and clarified that `all` excludes explicit-only targets. Statement count: 96 -> 97 (92 MUST, 5 SHOULD). |
| 0.1.11  | 2026-07-09 | Spec-guardian editorial+defensive fold on the Antigravity instruction-rule contract (no new normative statements; statement count remains 97 (92 MUST, 5 SHOULD)). Section 4.2.1: defined the **auto-detectable** vs **explicit-only** target taxonomy deterministically (a target is auto-detectable when the OpenAPM Target Registry publishes at least one detection predicate) and rewrote the `all` expansion to key off it, naming `agent-skills` and `antigravity` as the v0.1 explicit-only set (with a Section 8.4 cross-reference). [req-tg-001] extended: a target registered without a detection predicate MUST NOT be auto-detected and MUST be excluded from `all`, generalising the prior `agent-skills`-only clause to cover `antigravity`. [req-tg-005] extended: pinned a canonical `globs` representation (YAML scalar for exactly one glob, YAML block sequence for two or more, no frontmatter block when `applyTo` is absent) so deployed-file content hashes are reproducible across implementations; redefined the deduplication scope from "expected Antigravity rule filenames" to filenames derived from the currently-resolved instruction primitives recorded in `apm.lock.yaml` and the manifest, closing a fail-open interpretation where an unrelated `.agents/rules/*.md` file could suppress `AGENTS.md` content; lowercased the `antigravity` identifier and added an editorial note scoping the normative citation of the concrete deploy path. [req-tg-002] subdirectory-partition list updated to include `.agents/rules/`. No normative count change. |
| 0.1.12  | 2026-07-10 | Spec-citation fold for inactive-target lockfile reconciliation. Added [req-lk-020] (Section 5.2, consumer MUST): a non-frozen rewrite with a declared target set preserves paths attributable to current, another declared, or implementation-recognized targets that activate outside the manifest; removes prior paths attributable to none of them; applies the same decision to per-entry and top-level deployed-file lists and hash maps; and preserves prior paths when no target set is declared or attribution is indeterminate. Statement count: 97 -> 98 (93 MUST, 5 SHOULD). |
| 0.1.13  | 2026-07-14 | Defensive clarification of existing lockfile requirements (no new normative statements; statement count remains 98 (93 MUST, 5 SHOULD)). [req-lk-003] now requires a conformance audit to reject disagreement between a full-SHA manifest pin and `resolved_commit`. [req-lk-020] now preserves paths freshly deployed by an active dependency when orphan cleanup encounters the same path under a prior dependency identity. |
| 0.1.14  | 2026-07-15 | Spec-citation fold for complete repository identity through resolution and materialization (closes #2191). Added [req-rs-016] (Section 7.2, consumer MUST): repository identity includes normalized host, explicit port, and the complete credential-free repository path; distinct identities MUST NOT share cached source material merely because they use the same ref or a common path prefix; identical identity and ref MAY reuse cached source material. Section 7.11 and Section 11.3.2 Consumer enumerations and Appendix C updated. Statement count: 98 -> 99 (94 MUST, 5 SHOULD). |
| 0.1.15  | 2026-07-15 | Spec-citation fold for lossy agent target conversion (closes the #2181 Mode-B silent-extension gate). Added [req-tg-006] (Section 8.5, consumer MUST): target-native agent conversion either preserves source-declared capability restrictions exactly or emits a default-visible, actionable diagnostic naming the source agent, each discarded field, and the broader-access risk before the overall operation returns; malformed or non-mapping frontmatter receives an unverifiable-restriction diagnostic. The requirement does not define a target-native restriction encoding or mandate a nonzero exit status. Statement count: 99 -> 100 (95 MUST, 5 SHOULD). |
| 0.1.16  | 2026-07-17 | Spec-citation fold for dropped-target merge-hook reconciliation (closes the #2253 Mode-B silent-extension gate). Added [req-lk-021] (Section 5.2, consumer MUST): extends [req-lk-020]'s target-reconciliation preserve/remove decision to merge-based hook configuration and its ownership record, since that state is deliberately outside `deployed_files`/`local_deployed_files` tracking and so was never reachable by req-lk-020's literal text -- narrowing a project's declared target set now also reconciles the dropped target's consumer-owned merge-hook entries, while preserving entries not carrying consumer ownership and preserving state for targets still attributable per req-lk-020's own (a)-(c) test. Section 11.3.2 Consumer enumeration and Appendix C updated. Statement count: 100 -> 101 (96 MUST, 5 SHOULD). |
| 0.1.17  | 2026-07-17 | Spec-citation fold for deployment-ledger owner integrity (closes the PR #2292 Mode-B silent-extension gate on the policy engine and audit exit contract). Added [req-pl-016] (Section 6.8, governance MUST): a canonical deployment-ledger owner that does not resolve to a dependency entry in `apm.lock.yaml` is a hard integrity failure, independent of `security.audit.fail_on_drift`; an audit MUST exit non-zero in BOTH default and CI modes when such a stale ownership record is present, MUST NOT mutate deployed bytes (for example under strip) while ownership is invalid, and MUST name each affected locator with its invalid owner(s) plus one reconcile-ownership remediation. Explicitly distinguished from ordinary deployed-file drift, which stays advisory in default mode per [req-pl-014]; a durable ownership record is not a file edit, so its staleness surfaces unconditionally. Reconciled the Section 6.9 and Section 11.3.4 governance enumerations (the latter also gained the previously-missing [req-pl-015] row). Section 1.3 and Appendix C count sites updated. Statement count: 101 -> 102 (97 MUST, 5 SHOULD). |
| 0.1.18  | 2026-07-17 | Spec-citation fold for project-scope post-install compilation guidance (closes #2057). Added [req-tg-007] (Section 8.5, consumer MUST): after a non-dry-run project install adds a package, a consumer that finds dependency instruction primitives for an active root-context compilation target emits a default-visible diagnostic naming the follow-up compile operation and root context output class. The diagnostic is suppressed for dry runs, no-op installs, trees without dependency instructions, and target sets that deploy instructions as native per-file rules. Section 8.7 and Section 11.3.2 Consumer enumerations and Appendix C updated. Statement count: 102 -> 103 (98 MUST, 5 SHOULD). |
| 0.1.19  | 2026-07-18 | Spec-citation fold for stale persisted skill subsets (closes #2116). Added [req-mf-022] (Section 4.3.2, consumer MUST): when a non-empty manifest `skills:` subset matches no available skill in a dependency that exposes selectable skills, the consumer emits a default-visible diagnostic naming the dependency plus the requested and available skill names before install returns; the diagnostic does not by itself require a nonzero install status. Section 11.3.2 Consumer enumeration and Appendix C updated. Statement count: 103 -> 104 (99 MUST, 5 SHOULD). |
| 0.1.20  | 2026-07-30 | Defensive amendment of [req-lk-006] (no new normative statement; count remains 104 (99 MUST, 5 SHOULD)): frozen validation now covers direct MCP server names and configurations as well as package pins, runs before lockfile, target-config, deployment, or cache mutation, and rejects manifest dependency mutation. |
| 0.1.21  | 2026-07-31 | Spec-citation fold for package-declared target restrictions (closes #2321 Mode-B silent-extension gate). Added [req-tg-008] (Section 8.5.3, consumer MUST): a consumer MUST treat a package's declared `target:`/`targets:` field as a restriction-only filter on all target-scoped primitive integration; if the field resolves to a non-empty set that does not contain `all`, the consumer MUST NOT deliver that package's primitives to any active integration target not in the declared set; the filter composes by intersection with the consumer-side per-dependency `targets:` filter and can only narrow, never expand. Section 8.7, Section 11.3.2 Consumer enumeration, and Appendix C updated. Statement count: 104 -> 105 (100 MUST, 5 SHOULD). |
| 0.1.22  | 2026-07-31 | Spec-citation fold for deterministic configured-host credential isolation (closes #2338). Added [req-sc-013] (Section 10.3, consumer MUST): a consumer selects one effective host class before credential resolution, applies documented deterministic precedence when configuration signals overlap, exposes only credentials belonging to the selected class to requests and child processes, and preserves an explicit non-default port in both transport and credential scope. Clarified [req-sc-005] so this configured override is not prohibited by its default host-class collapse rule. Section 1.3, Section 10.11, Section 11.3.2 Consumer enumeration, and Appendix C updated. Statement count: 105 -> 106 (101 MUST, 5 SHOULD). |
| 0.1.23  | 2026-07-31 | Spec-citation fold for case-preserving dependency materialization (closes #2347). Added [req-lk-022] (Section 5.2, consumer MUST): a consumer that case-folds repository identity but retains different source spelling records `materialization_repo_url`, validates it maps to the same canonical identity, excludes it from identity/cache/sort/trust decisions, preserves exact virtual-path casing, and either transactionally migrates one stale case variant or fails closed without deleting colliding paths. Defined rollback semantics for case-only rename and preserved interrupted recovery state. Added the field to the lockfile schema and conformance fixture, plus migration and collision conformance oracles. Hardened lockfile schema: `repo_url` now carries `minLength: 1` to match the prose requirement that git-sourced entries provide a non-empty canonical identifier ([req-lk-003](#req-lk-003)). Section 5.7, Section 10.11, Section 11.3.2, and Appendix C updated. Statement count: 106 -> 107 (102 MUST, 5 SHOULD). |
| 0.1.24  | 2026-08-03 | Spec-citation fold for fail-closed Kiro agent vocabulary gate (closes #2089 Mode-B silent-extension gate). Added [req-tg-009] (Section 8.5.1, consumer MUST): a consumer deploying an agent primitive into a target with a fixed, enumerable capability vocabulary MUST fail closed -- writing zero bytes and emitting an actionable diagnostic -- if any source-declared tool falls outside the approved set; the gate fires per agent independently and does not block vocabulary-conformant sibling agents; the gate applies only to targets included in the effective intersection under [req-tg-008]; content-identity fast-paths are not exempt. Added editorial note naming the Target Registry companion as the vocabulary authority and mandating version-pinning for conformance testing. Section 8.7, Section 11.3.2 Consumer enumeration, and Appendix C updated. Statement count: 107 -> 108 (103 MUST, 5 SHOULD). |
| 0.1.25  | 2026-08-03 | Spec-citation fold for portable project-scoped Claude hooks (closes #2408 Mode-B silent-extension gate). Added [req-tg-010] (Section 8.5.4, consumer MUST): a project-scoped native hook that may launch outside the consumer project anchors its generated command through the target portable project-directory environment variable, preserves the relative hook path, executes successfully when the variable identifies the consumer project, and never embeds an absolute checkout path; shell-expansion path syntax is rejected. Claude uses `CLAUDE_PROJECT_DIR` in POSIX and `$env:CLAUDE_PROJECT_DIR` in PowerShell. Section 8.7, Section 11.3.2 Consumer enumeration, and Appendix C updated. Statement count: 108 -> 109 (104 MUST, 5 SHOULD). |
| 0.1.26  | 2026-08-03 | Spec-citation fold for VS Code OCI/Docker MCP runtime argument resolution (closes #2438). Added [req-mf-023] (Section 4.5, consumer MUST): a non-secret runtime variable resolves every `{name}` occurrence across package runtime and package arguments, an unresolved template is never written literally, and package-scoped secret metadata uses VS Code secret-input references instead of generated config bytes. Section 4.9, Section 11.3.2, and Appendix C updated. Statement count: 109 -> 110 (105 MUST, 5 SHOULD). |
| 0.1.27  | 2026-08-03 | Spec-citation fold for object-form registry identity preservation on CLI-driven manifest updates (closes the PR #2166 Mode-B silent-extension gate). Added [req-mf-024] (Section 4.3.2, consumer MUST): a consumer MUST NOT silently rewrite an existing `id:`-form (registry-sourced) manifest entry into a `git:`-form entry when persisting a subsequent CLI-driven update (e.g. an additive `--skill` pin) for the same dependency identity; when a CLI-parsed reference is ambiguous about its source but an existing manifest entry for the same identity already resolves to the `registry` source, the existing entry's source MUST be honored, and an update that would otherwise replace a registry-sourced entry with a non-registry-shaped entry MUST be rejected with a diagnostic naming the identity. Section 4.9 and Section 11.3.2 Consumer enumerations and Appendix C updated. Statement count: 110 -> 111 (106 MUST, 5 SHOULD). |
| 0.1.28  | 2026-08-06 | Spec-citation fold for per-invocation executable consent in non-interactive contexts (closes #1620 Mode-B silent-extension gate). Added [req-sc-014] (Section 10.15, consumer MUST): a consumer that supports a per-invocation consent flag for bin/ executable deployment MUST deny deployment by default when stdout is not a TTY, unless the operator has explicitly opted in for that invocation; an explicit opt-in overrides the non-interactive default and permits deployment; an explicit opt-out overrides the default and denies deployment even in a terminal; the allowExecutables policy gate [req-sc-009] is evaluated first and always takes precedence. Added row 19 to the Section 10.11 summary table. Section 11.3.2 Consumer enumeration and Appendix C updated. Statement count: 111 -> 112 (107 MUST, 5 SHOULD). |
| 0.1.29  | 2026-08-22 | Spec-citation fold for the Agent Plugins v1 native-lifecycle deployment boundary (closes #2522 Mode-B silent-extension gate). Added [req-tg-011] (Section 8.5.5, consumer MUST): a consumer treats a schema-bearing Agent Plugins v1 dependency as opaque to legacy primitive projection and requires an applicable target-native lifecycle for deployment. The original boundary wording was refined by 0.1.35 to permit acquisition, materialization, and lock recording before a dependency-scoped deployment skip, while ordinary dependencies in the same install remain eligible for deployment and `--dry-run` reports the same decision without mutation. Section 8.7 and Appendix C updated. Statement count: 112 -> 113 (108 MUST, 5 SHOULD). |
| 0.1.30  | 2026-08-23 | Spec-citation fold for plugin-root hook command resolution (closes #2639 Mode-B silent-extension gate). Added [req-tg-012] (Section 8.5.6, consumer MUST): a consumer that resolves plugin-root placeholders treats a matching quoted placeholder followed by an outside path separator equivalently to the fully quoted path, preserves balanced expandable quoting, and emits a default-visible diagnostic instead of silently deploying any supported placeholder that remains unresolved. Section 8.7, Section 11.3.2, and Appendix C updated. Statement count: 113 -> 114 (109 MUST, 5 SHOULD). |
| 0.1.31  | 2026-08-23 | Spec-citation fold for Azure DevOps organization-policy discovery. Added [req-pl-017] (Section 6.8, governance MUST): discovery uses `apm/apm-policy` first and can use legacy `_apm/_apm` only after an HTTP 404; all non-404 failures stop without fallback, and a successful legacy fallback emits one actionable migration warning. Section 6.9, Section 11.3.4, and Appendix C updated. Statement count: 114 -> 115 (110 MUST, 5 SHOULD). |
| 0.1.32  | 2026-08-23 | Spec-citation fold for authoritative legacy plugin skill declarations (closes #2537). Added [req-pr-006] (Section 8.1, consumer MUST): omitted `skills` alone enables conventional discovery; a string or list replaces discovery; explicit empty, invalid, escaping, symlinked, and duplicate-derived entries contribute no skills; declared containers contribute only immediate child skills; and only resulting names are eligible for enumeration, selection, or deployment. Section 8.7, Section 11.3.2, Appendix C, and conformance coverage updated. Statement count: 115 -> 116 (111 MUST, 5 SHOULD). |
| 0.1.33  | 2026-08-23 | Spec-citation fold for authorized pre-deployment scan scope (closes #2490 Mode-B silent-extension gate). Added [req-sc-015] (Section 10.16, consumer MUST): a consumer derives one post-authorization source-file set for every install and uninstall re-integration materialization lifecycle; excludes symlink files and does not traverse symlinked directories; scans and materializes only that set; rejects a selected blocking finding before a source-derived target write; and does not scan or materialize source-only package files. Added row 20 to the Section 10.11 summary table. Reconciled with concurrent [req-pl-017] and [req-pr-006] and retained all amendments. Section 1.3, Section 11.3.2, and Appendix C updated. Statement count: 116 -> 117 (112 MUST, 5 SHOULD). |
| 0.1.34  | 2026-08-25 | Spec-citation fold for root-declared Plugin component staging containment (closes #2556). Added [req-pr-007] (Section 8.1, consumer MUST): a consumer canonicalizes the non-symlink component-source root and prunes the current operation's materialization subtree before traversal. Section 8.7, Section 11.3.2, Appendix C, and conformance coverage updated. Statement count: 117 -> 118 (113 MUST, 5 SHOULD). |
| 0.1.35  | 2026-08-27 | Stale-spec (Mode C) amendment recording a machine-verifiable native Agent Plugins lifecycle. Added [req-tg-013] (Section 8.5.7, consumer MUST): schema, effective-target, integrity, security, and executable admission drives one aggregate direct-plus-transitive registration per scope without locating, invoking, or version-checking a host binary during lifecycle operations; packages remain materialized in place and opaque to legacy projection; direct dependencies win plugin-name collisions over transitive dependencies, same-precedence collisions fail, and recorded ownership does not silently repoint to a transitive claimant; a consumer-owned marketplace identifier and activation suffix are reserved only with the exact generated directory-marketplace entry; the ownership record is primary evidence, while missing-record recovery may re-adopt only that exact entry and reconcile the reserved namespace; foreign collisions and invalid JSON fail closed; unrelated JSON values are preserved semantically though stable serialization may reformat them; and catalog, ownership-record, and settings writes form one rollback unit. Revised [req-tg-011] to clarify that acquisition, materialization, and lock recording may precede target exclusion, which creates no target registration or primitive projection and does not block ordinary dependencies in the same batch. Compatibility is qualified at release or build time by the pinned real-host lifecycle suite; runtime availability is the operator's responsibility. Added the native plugin namespace and ownership-recovery threat to Section 10. Section 8.7, Section 11.3.2 Consumer enumeration, Appendix C, and conformance coverage updated. Statement count: 118 -> 119 (114 MUST, 5 SHOULD). |
| 0.1.36  | 2026-08-29 | Editorial and defensive alignment for [req-tg-011] and [req-tg-013]. Named the [req-tg-008] result as the effective target intersection; scoped aggregate registration and plugin-name claimant selection to dependencies that passed admission; required target contraction to retire consumer-owned native registration; required advisory uninstall, prune, and restore reconciliation to omit ambiguous or changed-owner plugin entries without blocking cleanup; restored exact removal boundaries; defined directory-marketplace entries; and added reserved namespace disclosure to Section 11.2. Added conformance coverage for direct-owner promotion, advisory collision cleanup, and transitive owner-repoint refusal. Statement count remains 119 (114 MUST, 5 SHOULD). |
| 0.1.37  | 2026-09-01 | Spec-citation fold for safe full-SHA revision-pin updates (closes #2511 Mode-B silent-extension gate). Added [req-rs-017] (Section 7.7, consumer MUST): a consumer extension may replace a full commit pin only with the peeled commit of the highest eligible non-prerelease annotated tag, including 0.x; no eligible tag retains the current commit and allows unrelated updates to continue; malformed, ambiguous, or failed remote tag resolution stops before manifest or lockfile writes. Revised [req-rs-011], [req-rs-012], and [req-rs-015] for bounded manifest rewrite, scoped operation, advisory tag provenance, and network-free replay. Section 5.2, Section 5.6, Section 7.11, Section 11.3.2, Appendix C, and conformance coverage updated. Statement count: 119 -> 120 (115 MUST, 5 SHOULD). |
| 0.1.38  | 2026-09-01 | Defensive amendment of [req-lk-005] (no new normative statement; count remains 120 (115 MUST, 5 SHOULD)): `generated_at` is optional advisory metadata, new lockfiles omit it by default, and later writes preserve an existing omission unless explicitly configured otherwise. |
| 0.1.39  | 2026-09-01 | Spec-citation fold for user-scoped direct MCP target selection (closes #2548 Mode-B silent-extension gate). Added [req-tg-014] (Section 8.5.8, consumer MUST): explicit selection, the user-scope manifest, configured user default, and user-scope runtime discovery form one precedence chain; project-only signals cannot constrain final discovery; and a selected set with no user-capable runtime fails before user manifest, lockfile, or target-config mutation. Section 8.7, Section 11.3.2, and Appendix C updated. Statement count: 120 -> 121 (116 MUST, 5 SHOULD). |
| 0.1.40  | 2026-09-07 | Spec-citation fold for dependency-policy identity casing in PR #2706. Added [req-pl-018] (Section 6.3.1, governance MUST) and extended [req-rs-016] clause (3): dependency allow, deny, and exact require operands use the documented per-host repository case rule, while registry-sourced repository coordinates are case-insensitive regardless of host; case normalization is ASCII-only, is bounded identically on both operands, stops at recursive-glob ambiguity, and does not cross virtual-path, ref, registry-name, MCP-name, unmanaged-path, or case-sensitive host/source boundaries; deny precedence is unchanged. Defined the policy glob grammar, documented byte-exact Section 6.4 merge behavior, and added the threat mapping. Classified this as a non-breaking correction of previously unspecified evaluation behavior under Section 9.2: existing lowercase workarounds remain matching; on registry sources and hosts documented as case-insensitive, case-variant allow entries can newly match, deny entries can newly enforce, and exact require entries can newly be satisfied, so those policies should be re-audited. Sections 1.3, 6.3.1, 6.3.5, 6.4, 6.5, 6.9, 7.2, 9.2, 10.8, 10.11, 11.2, and 11.3.4, Appendix C, and conformance coverage updated. Statement count: 121 -> 122 (117 MUST, 5 SHOULD). |
| 0.1.41  | 2026-09-09 | Alias containment and lock-replay contract for PR #2901. Added [req-mf-025] (Section 4.3.2, consumer MUST), the optional lock-entry `alias` field, and conformance coverage. Under Section 9.2 this is an additive optional field and a defensive definition of previously unspecified alias behavior, not behavior-neutral errata: unsafe or reserved aliases can newly fail; valid dotted aliases remain accepted; surrounding whitespace is canonicalized; recorded aliases determine replay placement; absent aliases retain the unaliased layout. Source identity and permitted local source paths are unchanged. Older readers preserving the unknown field do not thereby implement placement support. Selects distinct 0.1.41 schema publication identities without changing published v0.1 URLs or bytes; Section 9.3 remains pending (see Appendix A). Sections 1.3, 4.9, 5.2, 10.7, 10.11, 11.3.2, and Appendix C updated. Statement count: 122 -> 123 (118 MUST, 5 SHOULD). |
| 0.1.42 (proposed) | 2026-09-30 | Optional deployed-prompt audit capability for PR #2962. Added conditional governance [req-pl-019] and [req-pl-020] in Section 6.8.1, both enumerations, Appendix C, requirements manifest and behavioral conformance coverage. Under Section 9.2 this is a new opt-in conformance capability, not behavior-neutral errata or a reinterpretation of an existing obligation: implementations not claiming it acquire no new required feature. APM claims it; newly discovered prompt findings and incomplete native coverage can newly fail default and CI audits, command-only content remains non-failing, and protected remediation is refused before writes. No schema, lockfile version, existing mandatory feature, drift-policy or ownership rule changes. Section 9.3 reviewer approvals and public comment period remain pending; this proposal is not evidence of adoption. Statement count: 123 -> 125 (120 MUST, 5 SHOULD). |
| 0.1.43 (proposed) | 2026-10-03 | Codex-native agent model preservation and bounded dropped-metadata diagnostic for PR #3150 (closes #3126). Added [req-tg-015] (Section 8.5.1, consumer MUST): a conforming consumer providing the Codex-native agent conversion capability MUST preserve a source-declared `model` or `model_reasoning_effort` string value in its native top-level placement, MUST leave either field absent when absent from the source, MUST diagnose a non-string value by field name without including that value, and MUST emit a diagnostic bounded on both dropped-field count and per-field name length (never the value) for any other dropped, non-capability-restriction frontmatter field. Under Section 9.2 this is a new opt-in conformance capability scoped to consumers providing the Codex-native agent conversion capability, not behavior-neutral errata: it does not require or imply preservation of any other `config.toml`-native key and does not define behavior for any other conversion target. Implementations not providing Codex-native agent conversion acquire no new required feature. No schema, lockfile version, existing mandatory feature, drift-policy or ownership rule changes. Section 9.3 reviewer approvals and public comment period remain pending; this proposal is not evidence of adoption. Section 8.7, Section 11.3.2, and Appendix C updated. Statement count: 125 -> 126 (121 MUST, 5 SHOULD). |
| 0.1.44 (proposed) | 2026-10-03 | PR #3149 adds two consumer MUSTs in Section 8.5.9: [req-tg-016](#req-tg-016) rejects unsupported Cursor hook vocabulary; [req-tg-017](#req-tg-017) detects overlap with Claude imports before either install order writes, preserving import settings. These cite the accepted Cursor capability, not universal translation or a new mandatory feature (Section 9.2). Section 8.7, Section 11.3.2 and Appendix C are updated. Section 9.3 reviewer approvals and public comment remain pending; this proposal is not adopted. Statement count: 126 -> 128 (123 MUST, 5 SHOULD). |
| 0.1.45 (proposed) | 2026-10-09 | Editorial fold for PR #3106 (closes #3083 Mode-B silent-extension gate; no new normative statement, count remains 128 (123 MUST, 5 SHOULD)). Section 4.2.1 and [req-tg-001] (Section 8.4): the explicit-only target enumeration now names `agent-skills`, `antigravity`, `hermes`, and `grok-bot`, reflecting the already-registered `hermes` target and the new stable explicit-only `grok-bot` target (skills deploy to `agent-data/workflows/`, per the OpenAPM Target Registry v0.1 companion). |
| 0.1.46 (proposed) | 2026-10-13 | Spec-citation fold for manifest extension keys (closes #3219 Mode-B silent-extension gate). Added [req-ext-003] (Section 4.6.2, consumer MUST): top-level keys matching `x-[a-z][a-z0-9-]*` are vendor extensions preserved on the parsed package in declaration order without validating or interpreting values; a dependency lock entry records them under optional `extensions` and omits that field when empty; any other unrecognised top-level key produces a non-failing warning without failing parse or install solely because it is unknown. Independent validation, policy, and security failures still apply. The warning does not relax [req-mf-006] (writers still preserve unknown top-level keys on rewrite). Additive optional lockfile field under Section 9.2: previously silent unknown keys now warn. `extensions` added to the Section 5.2 field table and selected through the distinct proposed `lockfile-v0.1.46.schema.json`; earlier schema bytes and `lockfile_version` are unchanged. Sections 1.3, 4.9, and 11.3.2, and Appendices A and C updated. Statement count: 128 -> 129 (124 MUST, 5 SHOULD). Section 9.3 reviewer approvals and public comment remain pending; this proposal is not adopted. |
| 0.1.47 (proposed) | 2026-10-15 | Amendment for accepted issue #3204. Revised [req-mf-022] to require a nonzero install result and preservation of previously deployed skill files and ownership records for an unmatched non-empty persisted selection. This intentionally replaces permitted warning-only success; it is not behavior-neutral errata. Section 9.3 review and public-comment requirements remain pending; issue-scope acceptance is not specification adoption. Statement count remains 129 (124 MUST, 5 SHOULD). |
| 0.1.48 (proposed) | 2026-10-21 | Schema correction candidate for issue #3223; existing prose requirement text (req-mf-011, req-mf-012) and statement count are unchanged. The structural validator validation outcomes change as described below. Selects a distinct manifest resource for Sections 4.3.2, 4.3.6 and 4.4. Compared with the old structural validators, Git plus subpath, registry ID plus registry/version, registry MCP objects and valid self-defined MCP objects can newly pass; incomplete registry identities, empty source fields, invalid MCP field types and missing transport/command/URL or whitespace-command violations can newly fail. Git/id conflicts remain rejected. These are observable validator changes, not behavior-neutral schema errata under Section 9.4. The old v0.1 and 0.1.41 URLs, IDs and bytes remain unchanged; no field or feature is removed from the prose contract. Existing requirements, statement count (129: 124 MUST, 5 SHOULD), working-draft behavior and runtime safeguards are unchanged. Section 9.3 non-author review and the subsequent 14-day public comment period remain pending; product scope acceptance is not ratification. Section 9.2 classification of this correction is pending human determination under the Section 9.3 amendment process. In-tree selection proves neither public deployment nor released CLI support. |
| 0.1.52 (proposed) | 2026-10-21 | Accepted Windows staging-recovery behavior for issue #3293 / PR #3318. Adds conditional consumer [req-lk-023](#req-lk-023), Section 5.2.1: retain original and secondary failures, recover prior state where permitted, preserve residual prior data under denied restoration, protect active/unknown staging and retry with a fresh candidate, and never undo a committed replacement because backup disposal failed. This is a new recovery obligation under Section 9.2, not behavior-neutral errata. No schema, lockfile version, privilege, or arbitrary lifecycle-script rollback change. Section 9.3 review and public comment remain pending; source landing and conformance tests do not establish adoption or release. Statement count: 129 -> 130 (125 MUST, 5 SHOULD). |
| 0.1.53 (proposed) | 2026-10-21 | Amendment for accepted issue #3202 in PR #3314. Added [req-pr-008](#req-pr-008) (Section 8.3.1, consumer MUST): default refusal of a differing unmanaged skill file checks the complete effective selected plan before native deployment, success-state persistence or cleanup; preserves prior bytes and ownership; and provides truthful read-only audit and nondestructive correction. Warning/success becomes refusal, a new hard conformance obligation rather than errata. Identical-content recovery, existing explicit destructive replacement, managed-source priority, native-plugin and non-skill/MCP policies remain outside this change. No schema or lockfile-version change. Section 9.3 review/public comment and applicable Section 9.5 migration remain pending, not waived; no ratification or release is claimed. Sections 1.3, 8.7, 10.11, 11.3.2, Appendix C, requirements manifest and conformance test binding updated. Statement count: 129 -> 130 (125 MUST, 5 SHOULD). |
| 0.1.54 (proposed) | 2026-10-21 | Opt-in root source-replacement proposal for #3180 / PR #3309. Added four conditional consumer requirements [req-rpl-001] through [req-rpl-004] for exact root-owned graph binding, original ownership with selected-source lifecycle/security, proposed lock version 3 evidence, and frozen full-table/content verification. Distinct candidate schema identities preserve earlier published bytes; version 1/2 semantics remain unchanged. This is a new opt-in capability and explicit versioned lock extension, not behavior-neutral errata. Section 9.3 review/public comment and first supporting release remain pending; source staging is not adoption. Statement count: 130 -> 134 (129 MUST, 5 SHOULD). |
| 0.1.55 (proposed) | 2026-10-21 | Spec-citation fold for PR #3230 (closes #3195 Mode-B silent-extension gate on policy discovery). Added [req-pl-021](#req-pl-021) (Section 6.1, governance MUST): when an explicit `--policy <ref>` names a concrete policy source that cannot be resolved, fetched, or parsed into a valid policy, the governance operation terminates non-zero with a diagnostic naming the ref and cause; it does not fall back to discovery, proceed without policy, or honour a relaxing `fetch_failure` default. A valid stale-cache policy still counts as resolved; an operator-level enforcement-disable switch is out of scope but must be disclosed in diagnostics. Under Section 9.2 this defines previously unspecified failure behaviour for the existing [req-pl-001](#req-pl-001) explicit-ref path: explicit refs that previously passed with enforcement skipped now fail; discovery, `fetch_failure` semantics for discovered policy, and install behaviour are unchanged. Sections 6.1, 6.9, 11.3.2 and Appendix C are updated. Section 9.3 reviewer approvals and public comment remain pending; this proposal is not adopted. Adds one MUST. |
| 0.1.56 (proposed) | 2026-11-10 | Amendment for accepted issue #3472. Revised [req-tg-005](#req-tg-005) (Section 8.5, consumer MUST) to match Antigravity's documented rule schema: `globs` is now one double-quoted, comma-separated string for one or many `applyTo` patterns (never a YAML sequence, which Antigravity rejects), and an instruction without `applyTo` now carries `trigger: always_on` frontmatter instead of no frontmatter (Antigravity discards rule files without a valid `trigger`). This intentionally replaces the 0.1.11 scalar-versus-sequence and no-frontmatter representations; it is not behavior-neutral errata. Deployed-rule filenames and compile-time deduplication scope are unchanged. Keyword, section and conformance class are unchanged, so the Appendix C row and the requirements manifest entry are unchanged; no new normative statement, count remains 136 (131 MUST, 5 SHOULD). Other targets' rule formats are unaffected. The revision also pins the zero-pattern boundary, the per-pattern re-encoding and the frontmatter byte layout. Under Section 9.2 this changes an already-defined emitted target representation, not a manifest, lockfile or policy field; the replaced representations were refused or discarded by the target, so no working deployment relied on them. Migration: deployed bytes, and therefore [req-lk-012] deployed_file_hashes, change for `.agents/rules/*.md` files whose `applyTo` resolves to zero patterns or to two or more patterns, and for single-pattern rules containing a literal backslash or a top-level literal comma; other single-pattern rules are byte-identical. One non-frozen `apm install` re-renders affected files and re-records their hashes; [req-lk-006] and [req-lk-017] are unchanged by this amendment. Section 9.3 review/public comment and applicable Section 9.5 migration remain pending, not waived. |
| 0.1.57 (proposed) | 2026-11-12 | Spec-citation fold for PR #3377 (closes the #3252 Mode-B silent-extension gate on MCP install and ownership). Added [req-mf-026](#req-mf-026) (Section 4.5, consumer MUST): a project-scoped Claude Code `.mcp.json` keeps `${VAR}` references (with `${env:VAR}` written as `${VAR}`) in `command`, `args`, `env`, `url` and `headers` instead of resolved values, and keeps static values and `${VAR:-default}` as declared. An existing entry holding values where the rendered server has references is replaced only when the consumer can show it wrote it (recorded native write hash, or exact expansion of the declared references from the current environment); otherwise it is left unchanged, the install fails, and the diagnostic names the affected fields. Diagnostics name variables and fields, never values. User scope keeps install-time resolution. The Section 4.5 dispatch matrix rows for `${VAR}` and `${env:VAR}` point to the new requirement. Under Section 9.2 this changes generated bytes for the Claude Code project target only. Sections 4.5, 4.9, 11.3.2 and Appendix C are updated. Section 9.3 review and public comment remain pending; this proposal is not adopted. Adds one MUST. Statement count: 136 -> 137 (132 MUST, 5 SHOULD). |
| 0.1.58 (proposed) | 2026-11-12 | Amendment for accepted issue #1744 in PR #2030. Added [req-tg-018](#req-tg-018) (Section 8.5.10, consumer MUST): at project and user scope, a Cursor instruction whose normalized `applyTo` is exactly one universal `**` pattern (scalar, padded scalar, or single-item sequence) emits `alwaysApply: true` with no `globs`; every other non-empty set, including `**` mixed with scoped patterns, keeps `globs` and never `alwaysApply`; absent, empty, or null `applyTo` emits neither key. Under Section 9.2 this changes generated bytes for the Cursor target only: rules previously emitted as `globs: **` are replaced on reinstall. No source frontmatter field, scoped-glob serialization, or other target changes. Sections 1.3, 8.7, 11.3.2 and Appendix C, the requirements manifest and conformance test binding are updated. Section 9.3 review and public comment remain pending; this proposal is not adopted. Adds one MUST. |
| 0.1.59 (proposed) | 2026-11-12 | Amendment for accepted issue #3509 in PR #3606. Revised [req-pl-018](#req-pl-018) (Section 6.3.1, governance MUST) in place with clause (g): a `dependencies.allow` or `dependencies.deny` pattern whose first segment contains U+002E and does not begin with it is host-qualified and matches only when the dependency's effective host (written host, or the implementation-default host), after port and trailing-dot removal and ASCII case folding, equals the named host. Hostless patterns still match every host; `dependencies.require` is unchanged. Updated the Section 6.3.1 table, the source-replacement policy sentence, the Section 10.8 note and the requirements-manifest notes. No new normative statement; count unchanged at 138 (133 MUST, 5 SHOULD). Subject to the Section 9.3 amendment panel + comment window. |
| 0.1.60 (proposed) | 2026-11-17 | Amendment for accepted issue #3763. Added [req-rs-018](#req-rs-018) (new Section 7.4.1, consumer MUST): when several edges reach one dependency, its deployment selection is the union over edges of each edge's `skills` x `targets` product; omitting an axis selects all for that edge; the result and its lock entry are independent of declaration order, discovery order and depth, with no first-wins or last-wins choice; `skill_subset` and `target_subset` record the unions and a new optional `subset_pairings` lock field records the exact per-target selection in a canonical form, only when the two flat fields would over-select; a malformed or inconsistent `subset_pairings` value is invalid lock state; and frozen install fails, naming the dependency, when the derived selection differs from the recorded one. Under Section 9.2 this defines previously unspecified merge behavior, not behavior-neutral errata: a consumer that kept one edge's subsets, or unioned each field independently, now deploys different skills for divergent diamonds, and a frozen install over a lock written by such a consumer fails until the lock is regenerated when the selections differ. Locks whose flat fields are already exact are unchanged byte for byte. `subset_pairings` is additive and optional and `lockfile_version` is unchanged. The fields are typed in the distinct proposed `lockfile-v0.1.60.schema.json` (Appendix A); earlier schema bytes and IDs are unchanged, and since their entries admit additional properties, new lockfiles still validate against them. Older readers that preserve the unknown field without implementing it fall back to the flat product. Added the `target_subset` and `subset_pairings` rows to the Section 5.2 field table and req-rs-018 to the Section 10.11 lockfile-tampering row. Sections 1.3, 4.3.2, 5.2, 7.11, 10.11, 11.3.2, Appendices A and C, the requirements manifest and conformance coverage are updated. Section 9.3 review and public comment remain pending; this proposal is not adopted. Adds one MUST. |
| 0.1.61  | 2026-11-19 | Amendment for issues #3762, #3866 and #3868, introduced in PR #3801, corrected in PR #3851 (issue #3860) and revised in PR #3875 for #3866 and #3868; the earlier proposed text of this amendment, which preserved `vscode` on rewrite and gave it an MCP configuration destination of its own, is withdrawn. Revised Section 4.2.1 in place: `vscode` is a deprecated alias of `copilot`, admitted under `target:` and `targets:`; it has no MCP configuration destination of its own, a consumer treats it exactly as `copilot` (including the [req-tg-008](#req-tg-008) effective target intersection and recorded lockfile state), a lock writer records it as `copilot` and a lock reader reads a recorded `vscode` as `copilot` before [req-rs-018](#req-rs-018) comparisons, and a manifest rewrite replaces it in place with `copilot`, dropping a resulting duplicate; `agents` still normalises to `copilot` and is not admitted under `targets:`. Revised the Section 4.2 `targets` row and [req-tg-008](#req-tg-008) in place to admit `vscode` as that alias, and added `hermes` and `grok-bot` to the Section 4.2.1 canonical-set block to match its explicit-only enumeration. Under Section 9.2 this is not behavior-neutral errata: a consumer that gave `vscode` a distinct MCP configuration destination, preserved it on rewrite, or recorded it in lock state no longer conforms, and `targets:` values containing `vscode`, `hermes` or `grok-bot`, and `target:` values `hermes` and `grok-bot`, that previously had to be rejected are now accepted. Deprecation announcements under Section 9.5: the `vscode` alias and the singular `target:` field (in favor of `targets:`) are deprecated from the adoption date, 2026-11-19, on which the Section 9.5 migration window starts. The window stays open until a later revision removes the deprecated form, subject to the Section 9.5 minimum of 90 days; this amendment sets no removal date and none is scheduled. The non-normative Section 4.2.1 note records that the Target Registry companion now lists the workspace-root `.mcp.json` as the `copilot` project MCP configuration destination, replacing `.github/mcp.json` and `.vscode/mcp.json`; this changes an existing companion entry rather than adding one, and cleanup of entries a consumer wrote at the retired destinations is implementation-defined under the existing ownership rules, including [req-mf-026](#req-mf-026). Manifest JSON Schema bytes are unchanged because the `targets` pattern already admits these tokens. Proposed 2026-11-18; adopted 2026-11-19 in this Working Draft by editor decision recorded in issue #3904, without the Section 9.3 reviewer-panel approval and public comment period. Adoption does not change the status of amendment 0.1.60, which still proposes [req-rs-018](#req-rs-018) and the `subset_pairings` lock field, or of amendment 0.1.45, whose explicit-only enumeration the `hermes` and `grok-bot` canonical-set addition matches. Statement count remains 139 (134 MUST, 5 SHOULD). |
| 0.1.62  | 2026-11-19 | Amendment for issue #3847. Revised the `fetch_failure` row of the [req-pl-006](#req-pl-006) merge table (Section 6.4, governance MUST) from "Child overrides if set" to stricter wins (`block` > `warn`, an unset value being the `warn` default per Section 6.2), so a child policy can tighten but never relax the parent's fail-closed choice, matching the tighten-only inheritance principle of Section 6.4 and the `enforcement` row. Under Section 9.2 this changes an evaluation already defined by a normative statement, so it is an amendment, not behavior-neutral errata: the only verdict class that changes is a chain whose parent sets `fetch_failure: block` and whose child sets `warn` (or leaves it unset), which now merges to `block` and fails closed on a policy fetch failure instead of warning. Chains where the child is at least as strict as the parent are unchanged. The reference implementation already merges this way. No statement is added or removed; the statement count is unchanged. Proposed 2026-11-18; adopted 2026-11-19 in this Working Draft by editor decision recorded in issue #3904, without the Section 9.3 reviewer-panel approval and public comment period. |
| 0.1.63  | 2026-11-19 | Amendment for issue #3880 (shared MCP document attribution, deferred from the 0.1.61 review). Added [req-mf-027](#req-mf-027) (Section 4.5, consumer MUST): when two or more targets write project-scoped MCP servers to the same configuration file (at this revision `claude` and `copilot` share the workspace-root `.mcp.json`), each entry the consumer wrote there is attributed to the file, not only to the target that selected the server; an entry recorded for one of those targets is not foreign to another that selects the same server, subject to the same recorded-write checks; when one of those targets stops selecting the server, for example because it is deactivated, the entry is kept and owned, retaining a recorded write hash, for any other active target that writes the file and still selects it, and is removable, under the consumer's other ownership rules including [req-mf-026](#req-mf-026), only once no such target selects it. Entries the consumer did not write and distinct (including user-scoped) configuration files are outside the requirement. The non-normative Section 4.2.1 note now points to the new requirement instead of deferring it. Under Section 9.2 this defines cleanup behavior no earlier statement specified, not behavior-neutral errata: the only verdict class that changes is a consumer that removes, or treats as foreign, a shared-file entry another active target sharing that file still selects, which no longer conforms. The reference implementation already behaves this way. Sections 1.3, 4.2.1, 4.5, 4.9, 11.3.2, Appendix C, the requirements manifest and conformance coverage are updated; schema bytes are unchanged. Proposed 2026-11-19; adopted 2026-11-19 in this Working Draft by editor decision recorded in issue #3904, without the Section 9.3 reviewer-panel approval and public comment period. Adoption does not change the status of [req-mf-026](#req-mf-026), which amendment 0.1.57 still proposes. Adds one MUST. Statement count: 139 -> 140 (135 MUST, 5 SHOULD). |
| 0.1.64 (proposed) | 2026-11-19 | Amendment for accepted issue #3902 (portable, content-bound approval for transitive MCP servers). Added [req-sc-016](#req-sc-016) (Section 10.13, consumer MUST): a consumer admits a transitive dependency's self-defined, registry-naming or overlaying MCP server only when the consuming manifest re-declares it, a manifest grant binds the declaring package, the server name and a matching definition fingerprint, or the operator opts in for that invocation; consent is never derived from the lockfile, a per-invocation opt-in is never persisted, a no-longer-matching fingerprint withholds the server with a diagnostic naming the package and server even under the opt-in, and an organization denial still wins over every path. The grant may live in the consuming manifest or the per-user approval location of [req-sc-010](#req-sc-010) (the manifest deciding); a dependency's own manifest never grants. The fingerprint is a full-length `sha256` digest over the declaration as installed, covering every field that determines what runs plus any resolved registry entry; an unrecognized fingerprint does not match. Revised [req-sc-011](#req-sc-011) (Section 10.14) in place so the identical-outcome clause also covers a frozen install. Under Section 9.2 both change verdicts: a consumer that keeps a server only because the lockfile lists it, persists the opt-in, deploys a server whose bound definition changed, admits such a transitive server on a package-level or type-level grant alone, or reaches a frozen-install verdict different from install, no longer conforms; such projects re-declare the server or record a fingerprint grant. The reference implementation behaves this way. Sections 1.3, 10.11 (row 26), 10.13, 10.14, 11.3.2, Appendix C, the requirements manifest and conformance coverage are updated; schema bytes are unchanged. Adds one MUST. Statement count: 147 -> 148 (143 MUST, 5 SHOULD), counted after the adopted 0.1.65 amendment, which landed first. |
| 0.1.65  | 2026-11-19 | Amendment for issue #3919 (native plugin activation profile), from the #3094 design record accepted on 2026-11-19. Added Section 8.5.11 with seven consumer MUSTs. Part A (normative) defines target criteria A1 to A5: documented user and project settings files with precedence, an in-place local directory marketplace with relative paths at project scope, a declarative per-plugin enable switch that needs no install command once declared and trusted, no automatic update of directory sources, and documented precedence when a target reads another target's files. [req-na-001](#req-na-001) permits native activation only for a target, scope and client version that meets A1 to A5 by published documentation, with a conformance-statement disclosure. Part B (normative): [req-na-002](#req-na-002) the lockfile is the source of truth, only the approved plugin root is deployed to `.agents/plugins/<plugin>/` or `~/.agents/plugins/<plugin>/` with a generated `.claude-plugin/marketplace.json`, plugin names are safe path segments, and the lock records one root digest whose construction is pinned; [req-na-003](#req-na-003) only the documented activation entries are written, never private target state, and no target binary, CLI or RPC is called; [req-na-004](#req-na-004) ownership comes from the previous and next lockfile with no receipt file, preserving unrelated keys and explicit `false`; [req-na-005](#req-na-005) a plugin is enabled only when an implementation-defined approval bound to the root digest covers it and the [req-tg-013](#req-tg-013) admission gates admit it, and is otherwise neither deployed nor declared; [req-na-006](#req-na-006) a target that does not qualify gets explicit split install or refusal with a default-visible diagnostic, never silent; [req-na-007](#req-na-007) generated marketplace names are unique per project and per scope. Part C (informative) records Claude Code as native-eligible, GitHub Copilot as native-eligible at user scope with project scope unknown under A5, Codex as split (fails A3; A2 also not met; Codex 0.170.0, 2026-11-19) with schema-bearing Agent Plugins v1 dependencies opaque under [req-tg-011](#req-tg-011), and every other catalog target as unknown. [req-tg-013](#req-tg-013) is unchanged; a Section 8.5.7 editorial note identifies the two clauses, [req-na-002](#req-na-002) and [req-na-004](#req-na-004), that substitute for its placement and ledger clauses for a profile-activated dependency. Under Section 9.2 this adds an optional capability: the requirements bind only a consumer that natively activates plugins as Section 8.5.11 defines it, so no existing verdict changes and registrations made under [req-tg-013](#req-tg-013) alone are unaffected. No schema or lockfile-version change; the lock records the root and digest as additive entry data. Sections 1.3, 8.5.7, 8.7, 10.11, 10.18 (new), 11.2, 11.3.2, 12.4, Appendix C, the requirements manifest, a reconciliation oracle and conformance coverage are updated. Version 0.1.64 is reserved for the concurrent proposal for issue #3902; this amendment does not adopt proposed amendment 0.1.64. Proposed and adopted 2026-11-19 in this Working Draft by editor decision recorded in issue #3919, without the Section 9.3 reviewer-panel approval and public comment period. Adds seven MUSTs. Statement count: 140 -> 147 (142 MUST, 5 SHOULD). |
| 0.1.66 (proposed) | 2026-11-19 | Amendment for the portable native-plugin approval pin (issue #3919 follow-up, PR #3290; implementation in PR #3989). Revised [req-na-005](#req-na-005) in place: the approval that permits native activation is bound to the plugin root's approval digest, which is the [req-na-002](#req-na-002) root digest construction over the same file set, order and encoding with the executable-bit byte omitted, so one approval covers the same paths and bytes on operating systems whose file systems do not carry that bit; the approval digest is distinct from the root digest the lock records. The [req-na-002](#req-na-002) root digest keeps the bit and still gates integrity between the materialized source, the deployed root and the lock. Revised the [req-na-002](#req-na-002) file-set exclusion clause in place: a root `apm.yml` and a root `.apm/` are excluded whether or not the consumer generated them, so they are neither digested nor deployed under the profile root, and a plugin whose manifest references them is not natively activated. Added the `native_plugin` row to Section 5.2, documenting the lock data that [req-na-002](#req-na-002) and [req-na-004](#req-na-004) already require; both now cross-reference it. Under Section 9.2 this changes verdicts: a consumer that binds the approval to the executable-bit-including root digest, or that digests or deploys an author-shipped root `apm.yml` or `.apm/`, no longer conforms. Approvals recorded against the earlier root digest no longer match, so the plugin is withheld with the [req-na-005](#req-na-005) diagnostic until it is re-approved; a lock entry whose root digest was computed under the earlier exclusion reading is reported as drift under [Section 5.5](#55-drift-and-integrity-model). The reference implementation behaves this way. The root digest is not portable across file systems with different executable-bit semantics; the [req-na-002](#req-na-002) editorial note records this limitation pending the project-scope route (#3921). Sections 5.2, 8.5.11 and 10.18 are updated; schema bytes are unchanged. No requirement ID, keyword or statement count changes. Statement count: 148 (143 MUST, 5 SHOULD). |
| 0.1.67 (proposed) | 2026-11-19 | Amendment for accepted issue #3993. Revised [req-pl-018](#req-pl-018) (Section 6.3.1, governance MUST) in place. Clause (g) now binds a `dependencies.require` entry to one host with the same effective host and ASCII mapping as `allow` and `deny`: a host-qualified entry identifies a dependency only on the named host, and a hostless entry only on the implementation-default host of the evaluating implementation (never rebound by a consumer manifest `default_host:`); local paths still match hostless entries, dependencies on dotless hosts other than the implementation-default host cannot be identified at this revision, and the first identified dependency in the order the check evaluates dependencies (declaration order within one manifest) is the one identified. Every check evaluating a `require` entry MUST resolve it to that dependency on the manifest and lockfile side, reading the lock entry by the dependency's own lockfile identity, and MUST treat an entry that identifies no dependency as a violation routed through `enforcement`, never skipping it. Clause (g) also states that a dependency written without a host takes the `default_host:` of its declaring manifest as its effective host when declared, matching resolution under [req-mf-019](#req-mf-019); because clause (g) defines one effective host for every pattern field, this also applies to host-qualified `allow` and `deny` patterns: for a manifest declaring a non-default `default_host:`, a host-qualified pattern naming that host newly matches the manifest's shorthand dependencies and one naming the implementation-default host no longer does (the reference implementation already behaved this way). Clause (a), the Section 6.3.1 table and the Section 10.8 note were aligned. Under Section 9.2 this changes an evaluation already defined by req-pl-018 and is not behavior-neutral errata: a host-qualified entry can newly pass on any host, including one naming the implementation-default host; a hostless entry for a dependency on any other host newly fails; and an entry naming no dependency newly fails a check that verifies the entry in the lockfile. Policy authors migrate by host-qualifying `require` entries for packages off the implementation-default host; the diagnostic names the entry to write. Source replacement under [req-rpl-002](#req-rpl-002) is unchanged. The concurrent 0.1.66 proposal is independent; this amendment does not adopt it. No new normative statement; count unchanged at 148 (143 MUST, 5 SHOULD). Subject to the Section 9.3 amendment panel and comment window. |
| 0.1.68 (proposed) | 2026-11-19 | Amendment for accepted issue #4000 (hash framing hardening). Revised [req-lk-016](#req-lk-016) (Section 5.2, consumer MUST) in place: the byte stream a package `content_hash` digests is named by `lockfile_version`. A new version `"4"` digests, per file in ascending byte-wise POSIX path order, the UTF-8 relative path, one NUL byte and the raw SHA-256 of the file bytes (the [Section 8.5.11](#8511-native-plugin-activation-profile) root-digest framing without its executable-bit byte); versions `"1"` to `"3"` keep the implementation's legacy tree stream. Values keep the `sha256:<hex>` envelope; no new prefix is introduced. A consumer verifies each `content_hash` with the stream its version names; a writable install MAY promote a version `"1"` to `"3"` lockfile to `"4"` only by re-hashing every package row from verified or freshly accepted bytes, and otherwise keeps the version and every recorded value; a frozen install, `apm audit` and any operation that does not otherwise write the lockfile never promote or rewrite. Section 5.4 now names version `"4"`, which admits every earlier field including version `"3"` replacement state; a consumer that does not recognise it refuses the lockfile under [req-lk-004](#req-lk-004). Appendix A selects a new lockfile resource, `lockfile-v0.1.68.schema.json`, that adds `"4"` to the `lockfile_version` enum; the 0.1.60 resource keeps its ID and bytes. Under Section 9.2 this changes recorded values for promoted lockfiles: a consumer that does not recognise `"4"` now refuses them instead of verifying them. Lockfiles that stay at `"1"` to `"3"` verify unchanged. Keyword, section and conformance class are unchanged, so the Appendix C row is unchanged; the requirements manifest notes and conformance coverage are updated. No new normative statement; count unchanged at 148 (143 MUST, 5 SHOULD). Subject to the Section 9.3 amendment panel and comment window. |
| 0.1.69  | 2026-11-20 | Amendment for issue #3701 (deletion requires deployment evidence). Added [req-lk-024](#req-lk-024) (Section 5.2, consumer MUST): a lockfile-driven deletion of a deployed file needs a matching local deployment record or byte equality, over the [req-lk-012](#req-lk-012) canonical domain, with the locked version's render; a lockfile hash alone never authorizes it; without evidence, or on a mismatch, the file is kept with a diagnostic naming it and the manual resolution; the render is established before the dependency's source is removed; managed final symbolic links are out of scope. Under Section 9.2 this defines cleanup behavior no earlier statement specified, not behavior-neutral errata: a consumer that deletes a file on the strength of a lockfile hash alone no longer conforms. Sections 1.3, 5.7, 10.7, 10.11, 11.3.2, Appendix C, the requirements manifest and conformance coverage are updated; schema bytes and `lockfile_version` are unchanged. Proposed 2026-11-20; adopted 2026-11-20 in this Working Draft by editor decision relayed in PR #4049 (https://github.com/microsoft/apm/pull/4049#issuecomment-7035970110), without the Section 9.3 reviewer-panel approval and public comment period. Adds one MUST. Statement count: 148 -> 149 (144 MUST, 5 SHOULD). |
| 0.1.70  | 2026-11-20 | Amendment for issue #4234 (zip registry archives). Revised [req-sc-004](#req-sc-004) (Section 10.5, consumer MUST) in place: clause (a) admits `application/zip` alongside `tar.gz` and rejects every other container; (c) counts entries as they are read; a new clause (d) refuses path traversal, absolute paths, symbolic and hard links and duplicate entry paths; and the limit set (b) through (d) applies identically to both containers. A violation fails closed and leaves no entry of the archive extracted. Under Section 9.2 this changes evaluations defined by a normative statement, so it is an amendment, not errata. The reserved Appendix B archive-container item is aligned. Proposed and adopted 2026-11-20 in this Working Draft by editor decision recorded in issue #4234, without the Section 9.3 reviewer-panel approval and public comment period. No statement added; the count remains 149 (144 MUST, 5 SHOULD). |
| 0.1.71  | 2026-11-20 | Amendment from the spec-conformance linking review (Part of #4092). Revised [req-lk-015](#req-lk-015) (Section 5.6.4, consumer MUST) in place, re-anchoring git-source integrity: every git-sourced lock entry records `content_hash`, a `sha256` envelope over the package tree whose byte stream follows [req-lk-016](#req-lk-016); a frozen install and `apm audit` recompute it at `resolved_commit` and fail closed with a diagnostic naming the entry, the expected envelope and the observed envelope. The canonical git tree hash `tree_sha256` and its Section 5.6.4 byte representation are reserved for v0.2; the Section 5.2 field table, the Section 5.6.4 editorial note, the Section 7.5 lockfile-replay prose and the informative lockfile examples are aligned. Under Section 9.2 this changes the field a normative statement names, so it is an amendment, not errata; the integrity obligation itself is unchanged. Schema bytes and `lockfile_version` are unchanged. Proposed and adopted 2026-11-20 in this Working Draft by editor decision (steward ruling, issue #4092), without the Section 9.3 reviewer-panel approval and public comment period. No statement added; the count remains 149 (144 MUST, 5 SHOULD). |
| 0.1.72  | 2026-11-20 | Amendment from the spec-conformance linking review (Part of #4092). Revised [req-sc-005](#req-sc-005) (Section 10.3, consumer MUST) in place: beside identical eTLD+1 (a) and an explicit `aliases:` entry (b), a third basis (c) admits the built-in GitHub-operated host class, which is `github.com` and every `*.ghe.com` host, plus a GitHub Enterprise Server host only when the operator names it through the `GITHUB_HOST` setting, never through a manifest. An implementation that uses (c) documents the class in its conformance statement and applies it under the [req-sc-013](#req-sc-013) determinism and precedence rules. Basis (c) covers only those hosts and does not widen (a) or (b) for any other host. Under Section 9.2 this changes an evaluation defined by a normative statement, so it is an amendment, not errata. Proposed and adopted 2026-11-20 in this Working Draft by editor decision (steward ruling, issue #4092), without the Section 9.3 reviewer-panel approval and public comment period. No statement added; the count remains 149 (144 MUST, 5 SHOULD). |
| 0.1.73 (proposed) | 2026-11-21 | Amendment for accepted issue #2903 (root project marketplace map). Added Section 4.2.5 `marketplaces` and two consumer MUSTs, both conditional on resolving marketplace references, which stay non-normative in v0.1. [req-mf-028](#req-mf-028): the root project manifest may declare a `marketplaces:` list (`name`, `source`, optional `ref`); malformed, unknown-key and duplicate-name entries are rejected; a declared name resolves through its entry, never through a same-named user or machine registration; names are manifest-local and the lockfile records the catalog origin and resolved commit; a declared entry is never persisted to a user-level or machine-level registry. [req-mf-029](#req-mf-029): a dependency whose manifest declares `marketplaces:` is refused, and when the root declares the list a transitive marketplace reference must name a root-declared entry or resolution fails with a diagnostic naming the entry to add. Under Section 9.2, a consumer that resolves marketplace references and ignores a dependency's `marketplaces:` key, or lets a same-named registration override a root declaration, no longer conforms; the reference implementation previously refused the key in every project and package manifest. Sections 1.3, 4.2, 4.9, 7.1, 11.3.2, Appendix C, the requirements manifest, a conformance fixture and conformance coverage are updated; schema bytes are unchanged (the manifest schemas already admit unknown top-level keys). Adds two MUSTs. Statement count: 149 -> 151 (146 MUST, 5 SHOULD). |
| 0.1.74 (proposed) | 2026-11-20 | Amendment for issue #3921 (native plugins at project scope for Claude Code and GitHub Copilot; PR #4559, superseding #4010). Pending editor decision; the number is provisional. Revised the [req-na-002](#req-na-002) root digest clause in place: at project scope, where the deployed roots and the lockfile are shared project files, the recorded root digest omits the executable-bit byte (it equals the [req-na-005](#req-na-005) approval digest construction), and the consumer compares the deployed root with the materialized source under the executable-bit-including construction on the deploying machine before writing activation entries, without recording that comparison; the editorial note is rewritten accordingly. Revised criterion [A5](#na-crit-a5) in place: at project scope, a target that documents which other target's files it reads but not their precedence meets A5 for a consumer that discloses the file priority it verified against a cited client version, with a conformance test that runs that client where installed and skips where not. Revised [req-na-004](#req-na-004) in place: at project scope, in the settings file of a target that also reads another target's file at lower priority, the enable key of a plugin the consumer declares to that other target is the consumer's own, written `false` when the plugin's effective targets exclude the reading target (cross-target suppression) and changed or removed as targets or the lockfile change; every other `false` stays untouched. Part C (informative) records GitHub Copilot CLI as native-eligible at project scope under that test, with the order `.claude/settings.json` < `.claude/settings.local.json` < `.github/copilot/settings.json` < `.github/copilot/settings.local.json` verified against Copilot CLI 1.0.112, records that a Claude-only plugin gets the consumer's own `false` in `.github/copilot/settings.json`, and records that the Copilot route of [req-tg-013](#req-tg-013) moved to this profile. The Section 5.2 `native_plugin` row is updated and names the optional sibling `native_declared` (the targets whose settings held the consumer's `true` when the lock was written), which is advisory and not trust-bearing: it has no identity, replay or ownership role. [req-na-005](#req-na-005) is unchanged. Under Section 9.2 this changes verdicts: a project-scope consumer that records the executable bit in the committed root digest, that does not compare the bit on the deploying machine, or that lets Copilot load a plugin activated for Claude Code alone, no longer conforms; a project-scope root digest recorded with the bit is reported as drift until the next install records it without. Sections 5.2 and 8.5.11 are updated; schema bytes are unchanged. No requirement ID, keyword or statement count changes. Statement count: 151 (146 MUST, 5 SHOULD). |
| 0.1.75  | 2026-11-21 | Amendment for accepted issue #1925 (explicit policy source on install and update). Added [req-pl-022](#req-pl-022) (Section 6.1, governance MUST): an install or update operation that accepts an explicit policy source in addition to discovery evaluates the tighten-only merge of the discovered policy (parent) and the explicit policy (child) per [req-pl-006](#req-pl-006), uses the explicit policy alone when none is discovered, fails closed when the explicit source cannot be resolved, fetched or parsed into a valid policy or publishes none (non-zero before any deployment write, naming the source and the cause, whatever `policy.fetch_failure_default` says; a discovered-policy failure keeps its own routing), and reports every policy source in effect; a valid stale cached copy counts as resolved and the manifest `policy.hash` pin still covers only the discovered policy. Revised [req-pl-001](#req-pl-001) and the Section 6.1 lead sentence in place to admit the composed explicit source; [req-pl-021](#req-pl-021) is unchanged. Under Section 9.2 this adds a capability, so it is an amendment, not behavior-neutral errata; an operation that replaces discovery is unchanged. Proposed and adopted 2026-11-21 in this Working Draft by editor decision (CEO sign-off D5, issue #1925), without the Section 9.3 reviewer-panel approval and public comment period. Statement count: 151 -> 152 (147 MUST, 5 SHOULD). |
| 0.1.76 (proposed) | 2026-11-22 | Amendment from private security coordination (direction signed by the CEO). Revised [req-sc-016](#req-sc-016) (Section 10.13, consumer MUST) in place: when the organization policy sets `mcp.trust_transitive` to `false`, or leaves it unset while setting any restriction (a non-default field; metadata and `enforcement` alone are not restrictions), a transitive MCP server of any declaration form, including a plain registry reference, is admitted only when `mcp.allow` matches its name, neither a bound grant nor the per-invocation opt-in overrides that, and a root re-declaration makes it a direct declaration; `enforcement: block` fails the operation before deployment, `enforcement: warn` emits a diagnostic as for `mcp.deny`, and an audit reports each such server. A policy that sets no restriction imposes nothing. Under Section 9.2 a consumer that deploys such a server without a matching `mcp.allow` entry no longer conforms. Schema bytes are unchanged. No requirement ID, keyword or statement count changes. Statement count: 152 (147 MUST, 5 SHOULD). |
| 0.1.77 (proposed) | 2026-11-21 | Amendment for accepted issue #4295 (uninstall consent for missing evidence). Revised [req-lk-024](#req-lk-024) (Section 5.2, consumer MUST) in place with one per-invocation consent exception: on an uninstall the user explicitly consents to, a file whose local deployment records were read without error and hold none for it (an absent record store holds none; an unreadable one does not qualify), and for which the consumer attempted and failed to produce any render of its owning locked dependencies, MAY be deleted when its content hash over the [req-lk-012](#req-lk-012) domain equals the one distinct hash the lockfile records for that path across its owners, compared per [req-lk-016](#req-lk-016); every condition is re-evaluated immediately before removal, and each deletion is named with the lockfile hash as its basis. The exception never covers a path a remaining dependency also lists, a differing record or render, a render lacking the path, no or two or more distinct recorded hashes, or an unreadable file or one that is not a regular file, and consent is never inferred from another option, an environment variable, configuration, or manifest or lockfile content. Under Section 9.2 this relaxes a fail-closed obligation only under explicit per-invocation consent, so it is an amendment, not errata; a consumer that does not offer the exception still conforms, and the only verdict that changes is for a consented deletion on a lockfile hash alone, which now conforms. Without consent, behavior is unchanged. Section 10.7 and Appendix C, the requirements manifest and conformance coverage are updated; schema bytes and `lockfile_version` are unchanged. No statement added; the count remains 152 (147 MUST, 5 SHOULD). |
| 0.1.79 (proposed) | 2026-11-23 | Amendment for PR #4970 (pinned-commit reachability on replay; regent ruling). Pending editor decision; the number is provisional. Revised [req-rs-015](#req-rs-015) (Section 7.5, consumer MUST) in place. Before reusing a recorded commit that has no recorded outcome, a non-update replay verifies once that the commit is reachable from a branch or tag of its origin (refs under `refs/heads/` or `refs/tags/` only). The verification is not a ref-resolution and never selects another commit. The consumer refuses a commit that no origin branch or tag reaches. It fails closed with a named remedy when the origin cannot be contacted; entries that the consumer's own configuration routes through a registry proxy are exempt. It records a positive outcome only in consumer-local state keyed by origin, contacted endpoint and commit, never in the lockfile, so later replays issue no ref-resolution or reachability-verification request for that entry. Under Section 9.2 this changes verdicts: for an entry scoped by req-rs-015, a consumer no longer conforms if it replays a recorded commit that no branch or tag of its origin reaches, replays an unverified commit when the origin cannot be contacted outside a registry proxy route that its own configuration sets, reads a verification outcome from the lockfile or another project file, or continues the operation or rewrites the lockfile after refusing an entry. Commits reused under [req-rs-004](#req-rs-004) and commits taken from the manifest on re-resolution are unchanged. Replays with a recorded outcome are unchanged; consumer state without one, including a cache created before this revision, verifies on its first replay. The requirements manifest note and the conformance tests are updated; Appendix C, schema bytes and `lockfile_version` are unchanged. No requirement ID, keyword or statement count changes. Statement count: 152 (147 MUST, 5 SHOULD). |
| 0.1.80 (proposed) | 2026-11-30 | Amendment for accepted issue #5551 (Antigravity universal-glob rules). Pending editor decision; the number is provisional. Revised [req-tg-005](#req-tg-005) (Section 8.5, consumer MUST) in place: an instruction whose `applyTo` resolves to a sole universal pattern (exactly one pattern that is exactly `**` or `**/*`) is now emitted with `trigger: always_on` and no `globs` field, as an instruction without `applyTo` already is, instead of `trigger: glob` with `globs: "**"` or `globs: "**/*"`, which the target does not load as an always-on rule. Every other pattern list, including a list that contains `**` or `**/*` beside other patterns and a list of two or more patterns that are all `**` or `**/*` (for example `**, **`), is emitted unchanged as `trigger: glob`. Deployed-rule filenames and compile-time deduplication scope are unchanged. Keyword, section and conformance class are unchanged, so the Appendix C row and the requirements manifest entry are unchanged; no new normative statement, count remains 152 (147 MUST, 5 SHOULD). Under Section 9.2 this changes an already-defined emitted target representation, not a manifest, lockfile or policy field, and it changes one verdict: a consumer that emits `trigger: glob` for a sole universal pattern no longer conforms. No other verdict changes. Affected rules move from glob activation to always-on activation in the target. Migration: deployed bytes, and therefore [req-lk-012](#req-lk-012) deployed_file_hashes, change for `.agents/rules/*.md` files whose `applyTo` resolves to the single pattern `**` or `**/*`; other rules are byte-identical. The consumer's next non-frozen `apm install` re-renders the affected files and re-records their hashes. [req-lk-006](#req-lk-006) and [req-lk-017](#req-lk-017) are unchanged by this amendment, so until that install a frozen install against a lockfile recorded before this revision reports each affected path as a [req-lk-017](#req-lk-017) mismatch and fails closed, and an audit reports the same mismatch. Section 9.3 review/public comment and applicable Section 9.5 migration remain pending, not waived. |
| 0.1.81 (proposed) | 2026-11-30 | Amendment for PR #5591 (every-host lockfile; maintainer ruling on #5552). Pending editor decision; the number is provisional. Revised [req-lk-003](#req-lk-003) (Section 5.2, consumer MUST) in place. The existing `resolved_commit` obligation is restated as host-independent and fail-closed: when a reference that is not a full commit SHA cannot be resolved to a commit by any route, the consumer exits non-zero naming the dependency and does not rewrite the lockfile; a tag taken from a ref listing is peeled. A git-sourced entry routed through a registry proxy by the consumer's own configuration, so that no Git origin is contacted, is exempt from recording `resolved_commit`; it records `registry_prefix` and `content_hash` stays its integrity anchor. A fallback ref listing after a rate-limited commit-resolution request goes only to the dependency's own Git host and obtains or presents no credential because of the rate limit; it may present the credential the rate-limited request already carried, and may obtain one only after the listing itself receives an authentication challenge. Under Section 9.2 this changes verdicts. Newly nonconforming: a consumer that exits zero or rewrites the lockfile when such a reference cannot be resolved, that records a tag object instead of its peeled commit from a listing, or that in a rate-limit fallback contacts another host, or obtains or presents a credential the rate-limited request did not carry without an authentication challenge to the listing. Newly conforming: a proxy-routed git-sourced entry that records `registry_prefix` and no `resolved_commit`, which the 0.1.79 text did not except; this states the existing proxy-route behavior. The requirements manifest note for req-lk-003 is updated; schema bytes, `lockfile_version` and Appendix C are unchanged. No requirement ID, keyword or statement count changes. Statement count: 152 (147 MUST, 5 SHOULD). |
| 0.1.82 (proposed) | 2026-12-11 | Amendment for accepted issue #5991 (CEO ruling; scope record https://github.com/microsoft/apm/issues/5991#issuecomment-7622245264). Pending editor decision; the number is provisional. Revised [req-pl-018](#req-pl-018) clause (g) (Section 6.3, governance MUST) and the Section 6.3 `require` row in place: a `dependencies.require` entry is evaluated against the consumer's resolved dependency graph, declared dependencies first in declaration order and then transitive ones breadth-first, instead of against the consumer manifest's declarations alone; for `--frozen` and audit the graph is the lock entries a declared dependency reaches through `resolved_by` that record a `resolved_commit`, a `resolved_hash` or a local path; an entry's `#` reference and `require_resolution` apply to a transitive match as to a direct one; an entry that identifies nothing in the whole graph is still a violation routed through `enforcement`. Under Section 9.2 this is a RELAXATION of an existing governance verdict, not errata. Newly conforming: a policy evaluation that previously failed only because the required package was present transitively now passes. Newly nonconforming: an implementation that still fails such a consumer, or that counts a lock entry no declared dependency reaches. Migration: no field expresses "must be declared directly" at this revision; that obligation is not expressible and is out of scope (#5991 declines a `require_present` field). Section 10.8 gains a threat note. No statement is added; the statement count is unchanged. |
| 0.1.83 (proposed) | 2026-12-11 | Amendment for accepted issue #5990 (lock records each skill's folder; PR #6007). Pending editor decision; the number is provisional. Added [req-lk-025](#req-lk-025) (Section 5.2, consumer MUST) and the optional lock-entry field `skill_paths`: a consumer that finds a dependency's skills outside the legacy lookup (a root `SKILL.md`, else `skills/<name>/SKILL.md`) records each deployed skill name with its package-relative folder, and omits the field when the set equals the legacy lookup's, so existing lock entries are unchanged byte for byte. Each key is bound to its folder's last segment and each folder follows a fixed path grammar; a violation is invalid lock state that install, frozen install and audit refuse with one diagnostic before any write. A lock entry that applies replays exactly the recorded folders (or the legacy set when the field is absent) without searching again, an install that does not re-resolve never adds skills, and every segment of a recorded folder must be a real directory holding `SKILL.md`. Under Section 9.2 this is an additive optional field; `lockfile_version` is unchanged. Older readers that preserve unknown fields keep the field but do not implement it, and an older reader that refuses to certify unknown fields names it. No new schema resource: lock entries in the 0.1.68 lockfile resource admit additional properties, so lockfiles carrying `skill_paths` still validate. Added the `skill_paths` row to the Section 5.2 field table and req-lk-025 to the Section 10.11 lockfile-tampering row. Sections 5.2, 10.11 and Appendix C, the requirements manifest and conformance coverage are updated. Section 9.3 review and public comment remain pending; this proposal is not adopted. Adds one MUST. |
| 0.1.84 (proposed) | 2026-12-12 | Amendment for accepted issue #3188 (scope record https://github.com/microsoft/apm/issues/3188#issuecomment-7660387113) (files of a removed package orphaned after a git pull). Revised [req-lk-024](#req-lk-024) (Section 5.2, consumer MUST) in place: beside lockfile-driven deletion, a consumer MAY delete a deployed file that no current lockfile entry claims, but only when a local deployment record this installation wrote for the same project root lists the path, the file still holds exactly the recorded bytes, the record attributes the file to a dependency (not the project or a local bundle), the file is not a hook or extension of a dependency still in the lockfile, neither a current lockfile entry nor a file the operation itself deploys claims the path, and the operation is a complete, successful install or prune of the whole manifest that started from a lockfile, never one narrowed to selected dependencies (a manifest declaring no dependency included; without a lockfile such files are reported, never deleted). Candidates are only paths where a target the operation deploys reads native input, legacy locations included, with no recursive directory sweep; a target the operation does not deploy keeps its files; a configuration file several dependencies merge into is never deleted whole, and a file such a kept configuration references counts as claimed. A lockfile, a copied or moved checkout, or a record written for another project root never authorizes the deletion. A file that differs from its record is kept with its record and named, with the manual resolution, in a diagnostic; an audit reports such a file as orphaned without modifying it or the record. Under Section 9.2, a consumer that leaves an unclaimed, unedited file it recorded deploying conforms as before, because the deletion is permitted, not required; a consumer that deletes an unclaimed file on other evidence, keeps it silently when it differs, or lets an audit modify it no longer conforms. Section 10.7, the requirements manifest and conformance coverage are updated; schema bytes and `lockfile_version` are unchanged. Pending editor decision; the number is provisional. |
| 0.1.85 (proposed) | 2026-12-14 | Amendment for accepted issue #5547 (scope record https://github.com/microsoft/apm/issues/5547#issuecomment-7713060807) (operator-selected policy source). Revised [req-pl-001](#req-pl-001), [req-pl-021](#req-pl-021) and [req-pl-022](#req-pl-022) (Section 6.1, governance MUST) in place: an implementation MAY offer an operator-selected policy source; for project operations it takes the place of the discovery providers, after an explicit `--policy` and before any provider, with no provider invoked and no policy request derived from the project's git remote, and it is named as the active source. It fails closed like an explicit source, a pin mismatch included, and a cache entry past its freshness window does not count as resolved for it. Install and update compose an explicit `--policy` on top of it; the manifest `policy.hash` pin covers it. Section 6.1 introduction, the requirements manifest and conformance coverage are updated; the statement count is unchanged. Pending editor decision; the number is provisional. |
| 0.1.86  | 2026-12-15 | Amendment for accepted issue #5865 (scope record https://github.com/microsoft/apm/issues/5865#issuecomment-7729257593) (install keeps lockfile entries for files it cannot show it deployed). Proposed 2026-12-14 in pull request #6375; adopted by the editor, 2026-12-15, before 1.0. Revised [req-lk-020](#req-lk-020) (Section 5.2, consumer MUST) in place: a prior `deployed_files` or `local_deployed_files` path that a target attribution would preserve, and that the install neither deploys nor keeps in place of a deployment it declined, MAY leave the entry with its hash only when the [req-lk-024](#req-lk-024) evidence disproves that the consumer deployed it: the local deployment records were read without error and hold nothing for the path, the render of the locked version of every owning dependency was produced for the current install target the path is attributable to and does not produce the path, and the file, when the entry records a hash for it, still matches that hash. A path attributable only to another declared target or an implementation-recognized target (clause (b) or (c)) is not rendered, so it is not disproved and keeps its hash entry. Inconclusive evidence (an unreadable or unparsable record store, a render that could not be produced) and a file edited since its entry was written keep the path and its hash entry. The file is never removed or modified on this evidence, and each removed path is named once with its manual resolution. Under Section 9.2 this relaxes a preserve obligation only on a clean disproof: a consumer that keeps such a path conforms as before, a consumer that removes it on that evidence now conforms, and a consumer that removes it on inconclusive evidence, or that removes or modifies the file, does not. Deletion verdicts under req-lk-024 are unchanged. The requirements manifest note and conformance coverage are updated; Appendix C, schema bytes and `lockfile_version` are unchanged. No requirement ID, keyword or statement count changes. |
| 1.0.0   | 2026-12-18 | First published version with the compatibility guarantee (Section 9.1), cut from OpenAPM v0.1 under the #6299 decision (https://github.com/microsoft/apm/issues/6299#issuecomment-7837485795); no Section 9.3 panel or comment period before 1.0. Changes since v0.1: (1) every v0.1 row above marked (proposed) is adopted under the #6299 ruling sheets (https://github.com/microsoft/apm/issues/6299#issuecomment-7764437687 and https://github.com/microsoft/apm/issues/6299#issuecomment-7764976008), except 0.1.54, adopted into Appendix F outside the guarantee; 0.1.68's bare-hex tolerance is a deprecation removable at 2.0; (2) editor's-draft amendments adopted: 0.1.48 (validator outcomes; [req-mf-011](#req-mf-011), [req-mf-012](#req-mf-012)), 0.1.87 (`kiro`, `grok-build` and `pi` registered), 0.1.89 (new [req-mf-030](#req-mf-030), the empty `targets:` list; [req-tg-008](#req-tg-008) revised; back-references in [req-lk-020](#req-lk-020), [req-lk-021](#req-lk-021), [req-na-002](#req-na-002), [req-tg-011](#req-tg-011) and Section 8.4), 0.1.91 (errata, Section 8.3 note), 0.1.92 ([req-pl-009](#req-pl-009) revised), 0.1.93 ([req-mf-016](#req-mf-016) revised), 0.1.94 ([req-tg-001](#req-tg-001) revised; new [req-tg-019](#req-tg-019), personal targets beside the team set) and 0.1.103 ([req-tg-001](#req-tg-001) revised), 0.1.95 ([req-pl-001](#req-pl-001) revised), 0.1.96 (errata, Section 7.3.1), 0.1.99 (singular `target:` deprecated, removal no earlier than 2.0.0), 0.1.100 (new Section 9.6, [req-sid-001](#req-sid-001) to [req-sid-003](#req-sid-003)) and 0.1.101 ([req-rs-001](#req-rs-001), [req-rs-010](#req-rs-010), [req-lk-009](#req-lk-009), [req-rs-004](#req-rs-004) revised), 0.1.104 ([req-sc-004](#req-sc-004) clause (d) and [req-sc-002](#req-sc-002) revised: an archive link whose target resolves within the archive to an entry of the same archive is materialized as a copy, and an absolute, escaping, dangling or cyclic link is refused), 0.1.105 (one sentence appended to [req-mf-030](#req-mf-030): under `targets: []` the consumer-owned project-root `AGENTS.md` content is team content that a compile without `--target` MUST write) and 0.1.107 ([req-pl-018](#req-pl-018) clause (a) revised: a `dependencies.deny` pattern also matches a package at a virtual in-repository path by its repository coordinate alone) and 0.1.108 ([req-pl-006](#req-pl-006) `unmanaged_files.exclude` row and [req-pl-015](#req-pl-015) clauses (a) and (c) revised, [req-pl-022](#req-pl-022) (a) clarified: every policy layer, an explicit policy source included, is also evaluated under its own effective unmanaged policy, so a child's exclusions never suppress an ancestor's finding); [req-rs-015](#req-rs-015) states the proxy-route exemption; (3) Sections 9.1 and 9.2 replaced by the compatibility guarantee; the Citing table separates exact URLs from moving aliases; Appendix A selects published resources and adds no new schema `$id`; proposals not adopted (the req-pl-022 `--policy-add` extension and the obsolete dependency-claim repair) are dropped and stay in the editor's draft process. 0.1.88, 0.1.97 and 0.1.98 are not adopted. Statement count 158 (152 MUST, 6 SHOULD); requirements manifest `openapm-v1.0.0.requirements.yml`. The published CONFORMANCE statement attests the v0.1 profile; retargeting it to 1.0.0 is tracked for 1.0.1. |

In the Date column, a row marked (proposed) gives its proposal date and any other row gives the date its change took effect in this working draft; for 0.1.61, 0.1.62, 0.1.63, 0.1.65 and 0.1.69 that is the adoption date, and each of those rows states its proposal date.
Version 0.1.74 is reserved for a concurrently proposed amendment (open pull request #4559) and has no row in this working draft.
Version 0.1.78 is reserved for a concurrently proposed amendment (open pull request #5001) and has no row in this working draft.
The independently drafted 0.1.52, 0.1.53, 0.1.55, 0.1.57, 0.1.58 and
0.1.60 proposals, the adopted 0.1.63, 0.1.69 and 0.1.75 amendments and the 0.1.64 and 0.1.83 proposals each add one MUST; 0.1.54 adds four; the 0.1.73 proposal adds two; the adopted 0.1.65 amendment adds seven; 0.1.56 revises [req-tg-005](#req-tg-005) in place, 0.1.59 revises [req-pl-018](#req-pl-018) in place, the 0.1.67 proposal revises it again in place, the adopted 0.1.61 amendment revises Section 4.2.1 and [req-tg-008](#req-tg-008) in place, the adopted 0.1.62 amendment revises the [req-pl-006](#req-pl-006) merge-table `fetch_failure` row in place, and the 0.1.66 proposal revises [req-na-005](#req-na-005) and the [req-na-002](#req-na-002) file-set exclusion clause in place, the 0.1.68 proposal revises [req-lk-016](#req-lk-016) in place, and the 0.1.74 proposal revises the [req-na-002](#req-na-002) root digest clause, the [req-na-004](#req-na-004) `false` rule and criterion [A5](#na-crit-a5) in place, the 0.1.76 proposal revises [req-sc-016](#req-sc-016) in place, the 0.1.77 proposal revises [req-lk-024](#req-lk-024) in place, the 0.1.79 proposal revises [req-rs-015](#req-rs-015) in place, the 0.1.80 proposal revises [req-tg-005](#req-tg-005) again in place, the 0.1.82 proposal revises [req-pl-018](#req-pl-018) clause (g) in place, the 0.1.84 proposal revises [req-lk-024](#req-lk-024) again in place, and the adopted 0.1.86 amendment revises [req-lk-020](#req-lk-020) in place; none adds a statement. Together, this
working draft
contains 153 statements (148 MUST, 5 SHOULD). Combining the proposals does not establish
Section 9.3 adoption or CLI release. Amendments 0.1.61, 0.1.62 and 0.1.63 were adopted on 2026-11-19 by editor decision (issue #3904), amendment 0.1.65 on the same date by editor decision (issue #3919), and amendment 0.1.69 on 2026-11-20 by editor decision (issue #3701), not through the Section 9.3 reviewer-panel approval and public comment period. Where adopted text cites a field or requirement that a still-proposed amendment adds (for example `subset_pairings` and [req-rs-018](#req-rs-018) from 0.1.60, and [req-mf-026](#req-mf-026) from 0.1.57), the citation is a cross-reference to that text as it reads in this working draft and does not adopt it.

Amendments 0.1.70, 0.1.71 and 0.1.72 were adopted on 2026-11-20 by editor decision (issues #4234 and #4092); their Date is the adoption date. They revise [req-sc-004](#req-sc-004), [req-lk-015](#req-lk-015) and [req-sc-005](#req-sc-005) in place and add no statement. Amendment 0.1.75 was adopted on 2026-11-21 by editor decision (CEO sign-off D5, issue #1925); its Date is the adoption date. It adds [req-pl-022](#req-pl-022) and revises [req-pl-001](#req-pl-001) in place. Amendment 0.1.86 was adopted by the editor, 2026-12-15, before 1.0 (issue #5865, scope record https://github.com/microsoft/apm/issues/5865#issuecomment-7729257593), not through the Section 9.3 reviewer-panel approval and public comment period; its Date is the adoption date. It revises [req-lk-020](#req-lk-020) in place and adds no statement.

Errata:

- **2026-11-19, Section 8.5.11.3** (#3922). Informative only. Part C now has a row for every catalog target, replacing the single "Every other catalog target: Unknown" row, plus survey detail, primary sources and isolated-run evidence. The "Activation entries" definition in Section 8.5.11 now names the native-eligible Part C targets (Claude Code, GitHub Copilot CLI) in its informative parenthetical. No target is newly classified native-eligible. No requirement ID, keyword, or statement count changes.
- **2026-11-17, Section 4.2.1** (#3762), withdrawn 2026-11-18. This entry was published in PR #3801 as behavior-neutral errata that preserved the legacy `vscode` alias on manifest rewrite. It is withdrawn and reclassified as amendment 0.1.61 (adopted 2026-11-19), because the same change admits `vscode` under `targets:` and is therefore not behavior-neutral under Section 9.2 (corrected in PR #3851, issue #3860). Withdrawing it changes no requirement ID, keyword, or statement count.

---

## Appendix E. Editorial reconciliation notes

This appendix collects editorial notes that were inlined in the
v0.1 first draft. They are non-normative; the section bodies they
reference remain authoritative.

**E.1 Manifest top-level `type` field.** [Section 4.2.2](#422-type-advisory)
defines `type` (with values `instructions`, `skill`, `hybrid`, or
`prompts`) as informational in v0.1; it exists so future minor
revisions can attach normative semantics (for example, packaging
filters per type) without a breaking schema change. v0.1 consumers
MUST ignore the value.

**E.2 Target identifier reservation.** The target identifiers
enumerated in the OpenAPM Target Registry companion are reserved
in the v0.1 namespace; vendor extensions MUST use the
`x-<vendor>-<name>` pattern of [req-tg-004](#req-tg-004) to avoid
collision.

**E.3 Lockfile `lockfile_version: "2"` adoption.** Once a
conforming consumer has written `"2"`, it MUST NOT demote to
`"1"` on subsequent rewrites (see
[req-lk-002](#req-lk-002)). The motivation is auditability: a
silently-demoted lockfile would lose the registry-binding
metadata that prompted the v2 upgrade.

**E.4 `resolved_at` non-stability.** The lockfile field
`resolved_at` is advisory and MAY vary across re-resolutions; it
is excluded from canonical-emission stability checks per
[Section 5.6](#56-git-semver-fields-constraint-resolved_tag-resolved_at). Round-
trip conformance ([req-cf-001](#req-cf-001)) treats this field as
permitted-to-vary.

**E.5 Legacy target aliases.** [Section 4.2.1](#421-target) admits two legacy aliases. `agents` is admitted under `target:` only and is normalised to `copilot` on manifest rewrite. `vscode` is deprecated by amendment 0.1.61 (adopted 2026-11-19): it is admitted under `target:` and `targets:`, it denotes `copilot` with no MCP configuration destination of its own, it is recorded as `copilot` in lock state, and on rewrite it is replaced in place with `copilot`, a resulting duplicate being dropped. Some implementations accept further spellings, such as `agy` for `antigravity`; this specification does not yet register them, and a normative alias table is planned for a later 0.1.x revision. The manifest JSON Schema `targets` pattern is intentionally permissive: a value that validates against the schema is not therefore accepted under [req-tg-008](#req-tg-008), which also rejects any `targets:` token that is not canonical, `vscode`, or `all` (for example `agents`). The `targets` description in the published manifest JSON Schemas ("Canonical target restriction set or all sentinel") predates the `vscode` alias and is not normative; the schema bytes are unchanged, and a later schema revision may mark `vscode` with a deprecation annotation.

---

## Appendix F. Experimental (outside the guarantee)

The sections listed here are adopted, but outside the compatibility
guarantee of [Section 9.1](#91-spec-versioning). A later 1.x version may
change or withdraw them without a major version, and a consumer that does
not provide one keeps its current behavior. Their text stays where it is
defined; this appendix marks its status.

| Section | Requirements | Amendment |
|---------|--------------|-----------|
| [4.8.1 Root source replacements](#481-root-source-replacements-experimental-outside-the-guarantee) | [req-rpl-001](#req-rpl-001), [req-rpl-002](#req-rpl-002), [req-rpl-003](#req-rpl-003), [req-rpl-004](#req-rpl-004) | 0.1.54 (and 0.1.67 for req-rpl-002) |

The source-replacement schema resources and lockfile version `"3"` belong
to this capability and are outside the guarantee with it.
