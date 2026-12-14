---
title: Compatibility guarantees
description: What APM keeps stable from 0.41.0 on, which checks run today and which are planned.
sidebar:
  order: 4
---

Starting with APM 0.41.0, the surfaces on this page are frozen.

## The rules

These three rules apply to every surface below:

- **Patch release (for example 0.41.2):** fixes only. A frozen surface changes
  only to restore its documented behavior.
- **Minor release (for example 0.42.0):** additions, such as new commands,
  flags, optional fields or targets. A breaking change requires a warning
  naming the replacement in at least two earlier minor releases. Only a
  removal version already announced before 0.41.0 is exempt. An earlier
  warning without a removal version does not qualify. Longer compatibility
  windows still apply.
- **Excluded:** anything documented as experimental, including the features
  behind [`apm experimental`](../experimental/), APM's internal Python modules,
  and changes harness vendors make on their side. Planned: a check that
  experimental commands and flags stay behind the opt-in
  ([#6302](https://github.com/microsoft/apm/issues/6302)).

Earlier deprecations keep their [announced removal targets](../#deprecations),
subject to their release conditions. For example, the 0.40.3 warning names
0.41.0 for context files (`*.context.md`, `*.memory.md`).
[Removal in 0.41.0](https://github.com/microsoft/apm/issues/6035#issuecomment-7698490841)
requires `apm compile` to rewrite plain relative links, a decision on
reclassifying context files, a reviewed scope that supersedes the original
and migration notes (see [#6272](https://github.com/microsoft/apm/issues/6272)).
Otherwise, context files keep working and APM must revise the warning.

Current and planned checks:

- Most deprecation warnings the installed CLI prints have their text and output
  stream pinned:
  [`test_deprecation_warnings_installed_cli.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_deprecation_warnings_installed_cli.py).
- During release prep, `changelog_fragments.py` rejects patch entries for
  new features or breaking changes and catalog removals that violate the
  warning period. Both `render --version` and `assemble` run these checks. See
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
  follows the minor rule, as `apm deps update` did when it was deprecated in
  favor of `apm update`.
- **Enforced by:**
  [`test_cli_docs_surface.py`](https://github.com/microsoft/apm/blob/main/tests/quality/test_cli_docs_surface.py)
  (the documented commands and flags match the CLI),
  [`test_deprecation_warnings_installed_cli.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_deprecation_warnings_installed_cli.py).
  Some commands' own tests check their exit codes. Planned: one upgrade
  check of exit codes across commands
  ([#6277](https://github.com/microsoft/apm/issues/6277)).

### `--json` output

- **Covers:** the JSON that commands print with `--json` or `--format json`.
- **Rule:** a JSON document that carries `schema_version` changes that version
  only in a minor release. Adding a field keeps the version. Today
  `apm list --format json` carries `schema_version: 1`.
- **Array outputs:** `apm targets --json` and `apm experimental list --json`
  print a JSON array. They keep that shape, as an implicit schema version 1.
  Wrapping either in an object is a breaking change: it follows the minor
  rule, and the new shape is schema version 2.
- **Partial coverage:** tests check `schema_version` for `apm list` on
  [success](https://github.com/microsoft/apm/blob/main/tests/lifecycle/scenarios/test_list_conformance.py#L68)
  and [internal error](https://github.com/microsoft/apm/blob/main/tests/unit/commands/test_list_command.py#L129).
  Other checks cover [row keys and types for `experimental list`](https://github.com/microsoft/apm/blob/main/tests/unit/commands/test_experimental_command.py#L410-L429),
  [the `targets` array and selected fields](https://github.com/microsoft/apm/blob/main/tests/unit/commands/test_targets_command.py#L178-L192)
  and [top-level keys for `pack --dry-run`](https://github.com/microsoft/apm/blob/main/tests/unit/commands/test_pack_cli_surface.py#L181-L188).
- **Enforced today:** [`test_json_output_shapes.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_json_output_shapes.py)
  runs the installed CLI and checks the keys and types in JSON success and
  error responses.
- **Planned:** [#6310](https://github.com/microsoft/apm/issues/6310#issuecomment-7699490217)
  adds `schema_version: 1` to JSON objects that lack it, leaving arrays unchanged.

### Primitive file formats

- **Covers:** the files package authors write and APM reads, as listed in
  [Write primitives](../../producer/write-primitives/): skills, agents,
  instructions, prompts, hooks and MCP server config.
- **Rule:** a file that installs today keeps installing. New optional fields
  and formats arrive in minor releases. Dropping a field or format follows the
  minor rule.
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
  the minor rule. Experimental targets (`copilot-app`, `copilot-cowork`,
  `grok-cloud`, `openclaw`) are excluded.
- **Enforced by:**
  [`test_manifest_reqs.py`](https://github.com/microsoft/apm/blob/main/tests/spec_conformance/test_manifest_reqs.py)
  (the documented deploy roots, plus output paths for selected targets),
  [`test_primitive_target_covering_array.py`](https://github.com/microsoft/apm/blob/main/tests/integration/test_primitive_target_covering_array.py).
  Planned: upgrade and real-harness checks
  ([#6277](https://github.com/microsoft/apm/issues/6277)).

### `apm-policy.yml`

- **Covers:** every field in the [policy schema](../policy-schema/).
- **Rule:** existing fields keep their meaning. New optional fields arrive in
  minor releases. Removing a field or changing its meaning follows the minor
  rule.
- **Partial coverage:**
  [`test_policy_reqs.py`](https://github.com/microsoft/apm/blob/main/tests/spec_conformance/test_policy_reqs.py#L227-L244)
  validates a sample against the v0.1 schema and checks selected properties:
  the schema includes `name` and declares `extends` as a string. It does not
  check every field and type. Planned: an upgrade test over existing policies
  ([#6277](https://github.com/microsoft/apm/issues/6277)).

## Related

- [Compatibility](../compatibility/): lockfile versions and upgrade order.
- [Experimental](../experimental/): what is not frozen.
