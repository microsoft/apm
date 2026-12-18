---
title: Compatibility guarantees
description: What APM 1.x keeps stable, which checks enforce it, and how deprecations are retired.
sidebar:
  order: 4
---

From APM 1.0.0, the surfaces on this page follow Semantic Versioning: no 1.x
release removes or breaks them.

## The rules

- **Patch release (1.0.x):** fixes only. A frozen surface changes only to
  restore its documented behavior.
- **Minor release (1.x.0):** additions only, such as new commands, flags,
  optional fields or targets. A deprecated surface keeps working and warns,
  naming its replacement.
- **Major release (2.0.0):** the only release that removes a deprecated
  surface or changes one incompatibly, after it has warned in at least two
  minor releases and not before the date its warning names. Example: the
  singular `target:` key goes in v2.0.0 or later, not before 2027-02-17.
  Below, "follows the major rule" means this.
- **OpenAPM:** the OpenAPM changes APM adopts within 1.x are additive; see
  [newer OpenAPM versions](../compatibility/#newer-openapm-manifest-versions).
- **Excluded:** anything documented as experimental, including the features
  behind [`apm experimental`](../experimental/), APM's internal Python modules,
  and changes harness vendors make on their side. Experimental targets,
  configuration keys and options marked `[experimental]` stay behind their
  opt-in; checked by
  [`test_experimental_gates_lifecycle.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_experimental_gates_lifecycle.py).

The [deprecations table](../#deprecations) lists every deprecated surface and
the removal its warning announces. A surface whose announced removal version
has passed keeps working until a major release. [Context files](../primitive-types/#reference-files)
are no longer deprecated: they are reference files linked from instructions, and
no removal is planned ([#6035](https://github.com/microsoft/apm/issues/6035)).

Current and planned checks:

- Most deprecation warnings the installed CLI prints have their text and output
  stream pinned:
  [`test_deprecation_warnings_installed_cli.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_deprecation_warnings_installed_cli.py).
- During release prep, `changelog_fragments.py` (`render --version` and
  `assemble`) rejects `Added`, `Removed`, `Breaking changes` and
  `Upgrade notes` entries in a patch release. It refuses to drop a deprecation
  in a patch, before the removal version or date its warning announced, or
  before it has warned in two minor releases (removals announced before 0.41.0
  are exempt from that count). It does not refuse a removal in a minor
  release. See
  [`test_changelog_fragments.py`](https://github.com/microsoft/apm/blob/main/tests/unit/scripts/test_changelog_fragments.py)
  and [`test_release_policy_removals.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_release_policy_removals.py).
- Planned: tests install with the previous release, upgrade, and check that
  every frozen surface still works
  ([#6277](https://github.com/microsoft/apm/issues/6277)).

## Frozen surfaces

### `apm.yml`

- **Covers:** every field in the [manifest schema](../manifest-schema/).
- **Rule:** existing fields keep their meaning. New optional fields arrive in
  minor releases. An unknown top-level key warns and does not fail, and
  `apm install` keeps unknown keys when it rewrites the file.
- **Enforced by:**
  [`test_manifest_behavior_reqs.py`](https://github.com/microsoft/apm/blob/main/tests/spec_conformance/test_manifest_behavior_reqs.py),
  [`test_manifest_cli_behavior_reqs.py`](https://github.com/microsoft/apm/blob/main/tests/spec_conformance/test_manifest_cli_behavior_reqs.py),
  [`test_manifest_extension_keys.py`](https://github.com/microsoft/apm/blob/main/tests/unit/test_manifest_extension_keys.py).
  Planned: an upgrade test that installs an existing `apm.yml` with the next
  release ([#6277](https://github.com/microsoft/apm/issues/6277)).

### `apm.lock.yaml`

- **Covers:** the lockfile format.
- **Rule:** the [lockfile compatibility rules](../compatibility/) apply and
  stay authoritative: the `lockfile_version` decides which APM can read the
  file, a newer writer only warns, and unknown fields survive a rewrite
  unless they may describe content, dependencies or ownership that changed.
- **Enforced by:**
  [`test_lockfile_field_registry.py`](https://github.com/microsoft/apm/blob/main/tests/unit/deps/test_lockfile_field_registry.py),
  [`test_lockfile_unknown_fields.py`](https://github.com/microsoft/apm/blob/main/tests/unit/deps/test_lockfile_unknown_fields.py),
  [`test_lockfile_compatibility_command_matrix.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_lockfile_compatibility_command_matrix.py),
  [`test_unsupported_lockfile_version_lifecycle.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_unsupported_lockfile_version_lifecycle.py),
  [`test_lockfile_reqs.py`](https://github.com/microsoft/apm/blob/main/tests/spec_conformance/test_lockfile_reqs.py).

### CLI commands, flags and exit codes

- **Covers:** the commands and flags documented under
  [CLI commands](../cli/install/), and the exit codes each command page
  documents. Commands and flags marked experimental, such as
  [`apm runtime`](../cli/runtime/), are excluded.
- **Rule:** a documented command or flag keeps its name and meaning. A
  documented exit code keeps its meaning. Renaming or removing either one
  follows the major rule; `apm deps update`, for example, still works and
  warns in favor of `apm update`.
- **Enforced by:**
  [`test_cli_docs_surface.py`](https://github.com/microsoft/apm/blob/main/tests/quality/test_cli_docs_surface.py)
  (the documented commands and flags match the CLI),
  [`test_deprecation_warnings_installed_cli.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_deprecation_warnings_installed_cli.py).
  Some commands' own tests check their exit codes. Planned: one upgrade
  check of exit codes across commands
  ([#6277](https://github.com/microsoft/apm/issues/6277)).

### `--json` output

- **Covers:** the JSON that commands print with `--json` or `--format json`.
- **Rule:** every JSON document whose top level is an object carries
  `schema_version` (today `1`). Adding a field keeps the version. A breaking
  shape ships as a new `schema_version`, only in a major release.
- **Array outputs:** `apm targets --json` and `apm experimental list --json`
  print a JSON array. They keep that shape, as an implicit schema version 1.
  Wrapping either in an object is a breaking change: it ships only in a major
  release, as schema version 2.
- **Published schema:** `apm audit --ci --format json` reports validate
  against
  [`audit-ci-output-v1.schema.json`](/apm/specs/schemas/audit-ci-output-v1.schema.json)
  ([example](/apm/specs/examples/audit-ci-output-v1.example.json)).
  Its bytes never change: a removed or renamed key, a changed type or a new
  enum value ships in a major release as a new schema at a new URL, with
  `schema_version` 2.
- **Enforced by:**
  [`test_json_output_shapes.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_json_output_shapes.py)
  pins the keys, value types and `schema_version` of every JSON output,
  success and error payloads alike, plus
  [`test_list_conformance.py`](https://github.com/microsoft/apm/blob/main/tests/lifecycle/scenarios/test_list_conformance.py).

### Primitive file formats

- **Covers:** the files package authors write and APM reads, as listed in
  [Write primitives](../../producer/write-primitives/): skills, agents,
  instructions, prompts, hooks and MCP server config.
- **Rule:** a file that installs today keeps installing. New optional fields
  and formats arrive in minor releases. Dropping a field or format follows the
  major rule.
- **Enforced by:**
  [`test_discovery_parser.py`](https://github.com/microsoft/apm/blob/main/tests/unit/primitives/test_discovery_parser.py)
  and
  [`test_primitives.py`](https://github.com/microsoft/apm/blob/main/tests/unit/primitives/test_primitives.py)
  (skills, agents, instructions),
  [`test_prompt_integrator.py`](https://github.com/microsoft/apm/blob/main/tests/unit/integration/test_prompt_integrator.py)
  (prompts),
  [`test_hook_integrator.py`](https://github.com/microsoft/apm/blob/main/tests/unit/integration/test_hook_integrator.py)
  (hooks),
  [`test_mcp_overlays.py`](https://github.com/microsoft/apm/blob/main/tests/unit/test_mcp_overlays.py)
  (MCP server config).
  Planned: an upgrade test over existing packages
  ([#6277](https://github.com/microsoft/apm/issues/6277)).

### What APM writes for each harness

- **Covers:** the paths and file formats APM writes for each supported target
  in the [targets matrix](../targets-matrix/). Whether a harness reads those
  files is the harness vendor's behavior and is not covered.
- **Rule:** a target keeps the paths and formats it writes. New targets and new
  output files arrive in minor releases. Moving or renaming an output follows
  the major rule. Experimental targets (`copilot-app`, `copilot-cowork`,
  `grok-cloud`, `openclaw`) are excluded.
- **Enforced by:**
  [`test_manifest_reqs.py`](https://github.com/microsoft/apm/blob/main/tests/spec_conformance/test_manifest_reqs.py)
  (the documented deploy roots, plus output paths for selected targets),
  [`test_primitive_target_covering_array.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_primitive_target_covering_array.py).
  Planned: upgrade and real-harness checks
  ([#6277](https://github.com/microsoft/apm/issues/6277)).

### `apm-policy.yml`

- **Covers:** every field in the [policy schema](../policy-schema/), including
  the `$schema` [contract pin](../policy-schema/#contract-pin-schema) and
  `schema_required`.
- **Rule:** existing fields keep their meaning. New optional fields arrive in
  minor releases. Removing a field or changing its meaning follows the major
  rule. A `$schema` naming a newer version of a major this APM reads loads
  with a warning; under `schema_required: true`, APM refuses it. An unknown
  major is refused.
- **Partial coverage:**
  [`test_policy_reqs.py`](https://github.com/microsoft/apm/blob/main/tests/spec_conformance/test_policy_reqs.py#L227-L244)
  validates a sample against the v0.1 schema and checks selected properties:
  the schema includes `name` and declares `extends` as a string. It does not
  check every field and type. Planned: an upgrade test over existing policies
  ([#6277](https://github.com/microsoft/apm/issues/6277)).

## Related

- [Compatibility](../compatibility/): lockfile versions, newer OpenAPM
  manifests and upgrade order.
- [Experimental](../experimental/): what is not frozen.
- [Published JSON schemas](../../specs/schemas/): which schema to pin and its
  status.
- [Performance budget](../performance-budget/): each stable release is
  benched against the previous one.
