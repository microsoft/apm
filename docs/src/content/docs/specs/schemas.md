---
title: Published JSON schemas
description: The JSON Schemas APM publishes for apm.yml, apm.lock.yaml, apm-policy.yml and the apm audit --ci report, which one to pin, and which ones APM 1.x keeps stable.
sidebar:
  order: 0
---

Your CI job or internal tool reads APM files and reports. To keep a minor APM
release from breaking it, pin a published schema. Every file on this page
keeps its URL and its bytes forever. A change ships as a new file. The
release rules behind that promise are in [Compatibility guarantees](../../reference/compatibility-guarantees/).

All schemas are JSON Schema Draft 2020-12, served from
`https://microsoft.github.io/apm/specs/schemas/<file>`. That URL is also the
file's `$id`, called the schema id below.

## Which schema to pin

For a CI gate, pin `audit-ci-output-v1`: it is the contract APM 1.x keeps stable
for the report `apm audit --ci -f json` writes.

| Schema | Describes | Status | Rule |
|---|---|---|---|
| [`audit-ci-output-v1`](/apm/specs/schemas/audit-ci-output-v1.schema.json) | `apm audit --ci -f json` report, `schema_version: 1` | Current | Stable for APM 1.x. A breaking change ships in a major release as a new schema with `schema_version: 2`. |
| [`manifest-1.0.0-rc.1`](/apm/specs/schemas/manifest-1.0.0-rc.1.schema.json) | `apm.yml`, OpenAPM 1.0.0-rc.1 | Release candidate | Same constraints as `manifest-v0.1.48`. APM also reads a later OpenAPM 1.x id and prints a note. |
| [`manifest-v0.1.89`](/apm/specs/schemas/manifest-v0.1.89.schema.json) | `apm.yml`, OpenAPM v0.1 revision 0.1.89 | Current | Admits `targets: []`. APM matches this id exactly. |
| [`manifest-v0.1.48`](/apm/specs/schemas/manifest-v0.1.48.schema.json) | `apm.yml`, revision 0.1.48 | Superseded | Still accepted; rejects `targets: []`. |
| [`manifest-v0.1.41`](/apm/specs/schemas/manifest-v0.1.41.schema.json), [`manifest-v0.1`](/apm/specs/schemas/manifest-v0.1.schema.json) | `apm.yml`, earlier v0.1 revisions | Superseded | Still accepted. See [manifest schema](../../reference/manifest-schema/) for what they reject. |
| [`manifest-source-replacements-v1`](/apm/specs/schemas/manifest-source-replacements-v1.schema.json) | `apm.yml` with source replacements | Proposed | Unratified opt-in proposal. |
| [`lockfile-v0.1.68`](/apm/specs/schemas/lockfile-v0.1.68.schema.json) | `apm.lock.yaml`, `lockfile_version` 1, 2 and 4 | Current | The only lockfile schema that admits version 4, which a new lockfile carries once it records package hashes or local deployed-file hashes. |
| [`lockfile-v0.1.60`](/apm/specs/schemas/lockfile-v0.1.60.schema.json), [`v0.1.46`](/apm/specs/schemas/lockfile-v0.1.46.schema.json), [`v0.1.41`](/apm/specs/schemas/lockfile-v0.1.41.schema.json), [`v0.1`](/apm/specs/schemas/lockfile-v0.1.schema.json) | `apm.lock.yaml`, `lockfile_version` 1 and 2 | Superseded | Valid for lockfiles at version 1 or 2. |
| [`lockfile-source-replacements-v1`](/apm/specs/schemas/lockfile-source-replacements-v1.schema.json) | `apm.lock.yaml`, `lockfile_version` 3 | Proposed | Unratified opt-in proposal. |
| [`policy-1.0.0-rc.2`](/apm/specs/schemas/policy-1.0.0-rc.2.schema.json) | `apm-policy.yml`, OpenAPM 1.0.0-rc.2 | Release candidate | Same constraints as `policy-v0.1.92`. |
| [`policy-v0.1.92`](/apm/specs/schemas/policy-v0.1.92.schema.json) | `apm-policy.yml`, revision 0.1.92 | Current | Documents `$schema` and `schema_required`. APM reads it as `policy-v0.1`. |
| [`policy-v0.1`](/apm/specs/schemas/policy-v0.1.schema.json) | `apm-policy.yml`, OpenAPM v0.1 | Current | The major-0 id APM error messages suggest. APM reads any `policy-v0.1.N` id as this one. |
| [`requirements-v0.1`](/apm/specs/schemas/requirements-v0.1.schema.json) | The OpenAPM v0.1 [requirements manifest](/apm/specs/manifests/openapm-v0.1.requirements.yml) | Current | For conformance tooling. |

- **Current:** the revision to pin today.
- **Release candidate:** part of an OpenAPM 1.0.0 release candidate. The
  compatibility guarantee starts at OpenAPM 1.0.0, not before.
- **Superseded:** a newer revision exists. The old id and bytes never change.
- **Proposed:** an unratified opt-in proposal, outside the compatibility
  guarantee.

APM records each file's SHA-256 in a ledger. APM's own CI fails if a published
file is edited or removed
([`test_published_schema_bytes.py`](https://github.com/microsoft/apm/blob/main/tests/spec_conformance/test_published_schema_bytes.py)).

## How APM reads `$schema`

`apm.yml` and `apm-policy.yml` can name their schema in `$schema`. The major
version is the first number, such as the 1 in 1.0.0. APM loads a file that
names a newer version of a major version it reads. It fails on a major
version it does not know.

In `apm.yml`, a later OpenAPM 1.x id still installs and prints one line:

```text frame="none"
[i] /work/demo/apm.yml targets OpenAPM 1.1.0, newer than OpenAPM 1.0.0-rc.1, the newest version this APM reads. It is read under 1.0.0-rc.1 rules; fields this APM does not know are ignored and kept.
```

An unknown major version fails before APM writes anything:

```text frame="none"
[x] Failed to parse apm.yml: Unsupported apm.yml $schema contract: 'https://microsoft.github.io/apm/specs/schemas/manifest-2.0.0.schema.json'. It names OpenAPM 2.0.0, major 2; this APM reads OpenAPM major 1 (1.0.0-rc.1 or a later version of that major). Upgrade APM to read this manifest. ...
```

In `apm.yml`, APM matches a 0.x id only exactly, because a 0.x minor release
may break compatibility. In `apm-policy.yml`, a newer id prints a warning, and
`schema_required: true` turns that warning into a refusal.

`apm.lock.yaml` has no `$schema`: its `lockfile_version` decides which APM
versions can read it.

Details: [Newer OpenAPM manifest versions](../../reference/compatibility/#newer-openapm-manifest-versions),
[policy contract pin](../../reference/policy-schema/#contract-pin-schema) and
[lockfile compatibility](../../reference/compatibility/).

## Validate an `audit --ci` report

`apm audit --ci -f json -o audit.json` writes the report whether the audit
passes or fails. Validate it with any Draft 2020-12 validator. In GitHub
Actions:

```yaml
- run: apm install    # frozen when CI is set and apm.lock.yaml exists
- run: apm audit --ci -f json -o audit.json
- if: always()
  run: >-
    pipx run check-jsonschema
    --schemafile https://microsoft.github.io/apm/specs/schemas/audit-ci-output-v1.schema.json
    audit.json
```

```text frame="none"
[*] CI audit report written to audit.json
ok -- validation done
```

Then read it with your own tooling. This lists the failed checks:

```bash
jq -r '.checks[] | select(.passed == false) | "\(.name): \(.message)"' audit.json
```

```text frame="none"
lockfile-exists: Lockfile missing -- run 'apm install' to generate apm.lock.yaml
```

Read `schema_version` first, and ignore keys you do not know. APM 1.x may add
fields at any level, but never the top-level keys `ok`, `errors`, `findings`
or `exit_code`. The schema does not cover the default-mode (non-`--ci`) report or
the error envelope; see [`apm audit`](../../reference/cli/audit/).

## Relationship to OpenAPM 1.0

These files are the machine-readable half of the OpenAPM specification, which
defines what each field means: [OpenAPM v0.1](../openapm-v01/) is published, and
the 1.0 release-candidate notes are in the [editor's draft](../openapm-editors-draft/). If a schema and the specification prose disagree, the prose
wins. [Compatibility guarantees](../../reference/compatibility-guarantees/)
lists what APM 1.x keeps stable and the tests that enforce it.
