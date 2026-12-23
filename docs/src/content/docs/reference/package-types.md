---
title: "Package Types"
sidebar:
  order: 4
---

APM supports these source layouts plus catalog-only marketplace packages.
Pick the form that matches the author's intent -- APM preserves it.

## Layout summary

| Package signal | Author intent | Install semantic |
|---|---|---|
| `.apm/` (with or without apm.yml) | "I have N independent primitives" | Hoist each primitive into the target's runtime dirs |
| `SKILL.md` (alone or with apm.yml -- HYBRID) | "I am one skill bundle" | Copy the whole bundle to `<target>/skills/<name>/` |
| `skills/<name>/SKILL.md` (nested) | "I ship many skills in one repo" | Promote each nested skill to `<target>/skills/<name>/` |
| `hooks/*.json` or `.apm/hooks/*.json` only (no apm.yml or SKILL.md) | "I ship a set of harness hooks" | Register hooks and referenced resources for the selected targets |
| `plugin.json` (no `$schema`, or unrecognized `$schema`) / `.claude-plugin/` | Claude plugin collection | Artifact mapping; [eligible Claude user plugins](#plugin-collection-pluginjson) register intact |
| `plugin.json` with the recognized Agent Plugins `$schema` | Portable Agent Plugin | Installed whole and registered when the effective targets include Copilot |
| `.codex-plugin/plugin.json` without higher-precedence package intent | Codex compatibility bundle | Complete native registration with Codex CLI 0.163.0 or later at user scope only |
| Marketplace entry with inline `lspServers` or `mcpServers` | Catalog owns server metadata | Synthesize and validate `apm.yml`, then deploy servers |

When plugin signals coexist with an eligible `apm.yml`, the APM layout wins.
An `apm.yml` is eligible when the root also has `.apm/` or the manifest
declares APM or MCP dependencies. To intentionally select a plugin layout,
omit `apm.yml` or keep it metadata-only, without `.apm/` or dependencies.

Root `plugin.json` and `.claude-plugin/plugin.json` also take precedence
over a co-located Codex compatibility overlay.

A root `plugin.json` with the recognized Agent Plugins `$schema` also takes
precedence over a co-located `.claude-plugin/plugin.json`, unless the package
has an `apm.yml` with an `.apm/` folder or declared dependencies. APM then
installs the package only as a [portable Agent Plugin](#agent-plugin-pluginjson-with-an-agent-plugins-schema):
only the `copilot` target receives it; `claude`, `codex` and other targets
receive nothing from it, even when `.claude-plugin/plugin.json` is valid.
Without the root `plugin.json`, the same package installs as a Claude plugin
collection.

## Codex compatibility bundle

Use `apm install -g <package> --target codex` with Codex CLI **0.163.0 or later**
on `PATH`. APM preserves the full `.codex-plugin/plugin.json` bundle and
its manifest-referenced MCP resources, without loose skill/MCP registration
or translation for other targets. With the executables approval gate off
(the default), APM registers the bundle without an approval (a bundle that
ships `bin/` also needs `--trust-bin` in a non-interactive run, or it is
parked); with it on, the bundle is parked until `apm approve -g <package>`
approves it. Either way,
fresh registrations stay disabled and existing native settings are preserved.
Native qualification was measured on macOS arm64 only.

The qualified shape needs a native-discoverable skill with an unambiguous
installed path, plus either inline MCP servers or a package-relative JSON
file containing `mcpServers`. Project scope, other versions, skill subsets,
symlinks, and unsupported shapes fail explicitly. This does not change
`apm pack` output or certify MCP execution/authentication. See the
[native lifecycle and ownership limits](../../consumer/installing-from-marketplaces/#codex-compatibility-bundles-through-apm).

## APM package (`.apm/` directory)

The classic APM layout. Primitives live under `.apm/` in typed subdirectories.
`apm install` hoists each primitive into the consumer's runtime directories
individually.

```
my-package/
+-- apm.yml
+-- .apm/
    +-- skills/
    |   +-- pr-description/SKILL.md
    +-- agents/
    |   +-- reviewer.agent.md
    +-- instructions/
        +-- team-standards.instructions.md
```

**What gets installed:** each skill, agent, and instruction is copied to its
corresponding runtime directory (e.g. `.github/skills/`, `.github/agents/`).

**When to choose:** you are shipping multiple independent primitives that
consumers may override or extend individually.

## Skill bundle (`SKILL.md` at root)

A single skill with co-located resources. The presence of `SKILL.md` at the
package root tells APM: "this entire directory is one skill -- install it as
a unit."

An optional `apm.yml` alongside `SKILL.md` makes this a **HYBRID** package.
APM still installs it as a skill bundle, but gains dependency resolution,
version metadata, and script support from the manifest.

```
code-review-skill/
+-- SKILL.md
+-- agents/
|   +-- reviewer.agent.md
+-- assets/
|   +-- checklist.md
+-- scripts/
|   +-- lint-check.sh
+-- apm.yml            # optional -- enables dependencies and scripts
```

**What gets installed:** the entire directory tree is copied to
`<target>/skills/<name>/`, preserving internal structure.

**When to choose:** you are shipping one cohesive skill that bundles its own
agents, assets, or scripts. The skill's internal layout is part of its
contract -- APM will not rearrange it.

### Metadata model (HYBRID packages)

`apm.yml` and `SKILL.md` each own their `description` field
**independently** -- APM never merges or backfills one from the other.
The two strings serve different consumers:

- `apm.yml.description` is a short human-facing tagline rendered by
  `apm view`, `apm search`, `apm deps list`, and registry/marketplace
  listings.
- `SKILL.md` `description` (frontmatter) is the agent-runtime
  invocation matcher consumed by Claude, Copilot, and other runtimes
  per the agentskills.io spec. APM copies `SKILL.md` byte-for-byte
  into `<target>/skills/<name>/` and never reads or mutates this
  field.

Other apm.yml fields (`name`, `version`, `license`, `dependencies`,
`scripts`) are owned exclusively by `apm.yml` -- there is no
SKILL.md-side equivalent and nothing to merge. `allowed-tools` lives
exclusively in `SKILL.md` frontmatter and is consumed by the agent
runtime.

When you ship a HYBRID package, populate both descriptions
independently: keep `apm.yml.description` to a short tagline (under
~80 characters) and write `SKILL.md` in whatever length and tone the
agent runtime expects. `apm pack` warns when `apm.yml.description` is
missing so the human-facing surfaces do not degrade silently while
the agent runtime keeps working.

## Skill collection (`skills/<name>/SKILL.md`)

A multi-skill package following the [agentskills.io](https://agentskills.io) /
`npx skills` convention. Each skill lives in its own subdirectory under
`skills/` with its own `SKILL.md`.

A Git repo with `skills/<name>/SKILL.md` needs neither root `apm.yml` nor
root `SKILL.md` for `skills: [name]`. An optional root `apm.yml` supplies
metadata and dependencies; otherwise APM synthesizes minimal metadata.

Without `apm.yml`, APM also finds skills where `npx skills add` does: in agent
folders such as `.claude/skills/` and `.agents/skills/`, in `skills/<group>/`
up to three levels, and, when none of those holds a skill, in any folder up to
five levels deep. See [Coming from npx skills](../../getting-started/coming-from/#from-npx-skills)
for the order and where APM differs.

```
azure-skills/
+-- skills/
|   +-- cosmos-db/
|   |   +-- SKILL.md
|   |   +-- examples/
|   +-- functions/
|   |   +-- SKILL.md
|   +-- aks/
|       +-- SKILL.md
+-- apm.yml            # optional
```

**What gets installed:** each `skills/<name>/` directory is promoted to
`<target>/skills/<name>/`, preserving internal structure.

**Selective install:** use `--skill <name>` to install only specific skills
from the bundle (repeatable). The selection is **persisted** in `apm.yml`
(as a `skills:` field) and `apm.lock.yaml` (as `skill_subset`), so
subsequent bare `apm install` commands are deterministic.
If two packages you depend on both declare the same bundle with different
`skills:`, APM deploys the union of both selections; a declaration without
`skills:` deploys the whole bundle.
Selection controls deployed skills, not sparse checkout or the package root;
use `path` to select a subdirectory instead.
For nested skill bundles, the selector must match a deployable skill path;
for example, use `productivity/grill-me`, not an invented prefix.
Use `--skill '*'` to reset and install all skills. `--skill` is additive
across separate installs (a later `--skill X` unions onto the existing pin
and never removes already-deployed skills) -- see
[apm install](../cli/install/).

```bash
# Install only two skills (persisted to apm.yml):
apm install microsoft/azure-skills --skill cosmos-db --skill functions

# Bare reinstall respects the persisted selection:
apm install

# Reset to all skills:
apm install microsoft/azure-skills --skill '*'
```

The `apm.yml` entry is promoted to dict form with a `skills:` list:

```yaml
dependencies:
  apm:
    - git: microsoft/azure-skills
      skills:
        - cosmos-db
        - functions
```

The sibling per-dependency `targets:` list uses the same object form to
limit which active harnesses receive a dependency's target-scoped
primitives.

**Validation rules:**
- Frontmatter `name` field (if present) should match the directory name (warning if not; APM deploys under the directory name).
- Frontmatter `description` should be present (warning if absent).
- Frontmatter values should be ASCII-only (warning if not).
- Directory names must pass path-traversal checks (error).

**When to choose:** you maintain a curated collection of independent skills
in one repository (e.g. all Azure skills, all Firebase skills). Consumers
can install the full set or cherry-pick with `--skill`.

## Hook package (`hooks/*.json` or `.apm/hooks/*.json`)

A package containing `hooks/*.json` or `.apm/hooks/*.json` but no
`apm.yml`, `SKILL.md`, or `plugin.json` needs no generated manifest or
placeholder skill. Use a Git dependency's `path` to select the package
directory, not its inner hooks directory:

```yaml
dependencies:
  apm:
    - git: acme/agent-packages
      path: packages/my-hooks
      ref: v1.0.0
```

Here, `packages/my-hooks/hooks/lint.json` or
`packages/my-hooks/.apm/hooks/lint.json` declares the hooks.
Discovery is non-recursive; arbitrary directories are not packages.

**What gets installed:** hook registrations and referenced script bundles
follow the selected targets and existing executable approval rules. Claude
and Codex use their native configuration files; Copilot uses `.github/hooks/`.
Installation does not execute the hooks. See
[hook authoring](../../producer/write-primitives/#hooks-and-commands)
for command paths, resource selection, and target restrictions.

`apm install` restores the locked revision; `apm update` refreshes it.
`apm update <package>` and `apm install <package> --refresh` preserve unrelated
installed hook packages, despite invalid upstream descriptors.
Malformed hook JSON or an invalid replacement package fails before activation,
leaving the previous installation, lockfile, and deployment ownership intact.
This also applies to `apm install plugin@marketplace --refresh` when a catalog
selects a versioned hook-package directory, such as `plugins/hooks-1.2.3`.
`apm uninstall` removes the package's managed hooks and resources.

**When to choose:** you ship a set of harness hooks with no other
primitives. If you also ship skills or instructions, prefer the `.apm/`
layout and put your hooks under `.apm/hooks/` so they install alongside
the rest.

## Catalog-only marketplace package

A marketplace entry can supply a package's only APM metadata. When its
downloaded source has no `apm.yml`, `SKILL.md`, or plugin manifest, APM uses one
or both inline `lspServers` and `mcpServers` fields. It admits only `name`,
`description`, `version`, `lspServers`, and `mcpServers`; unrelated catalog
fields, including dependency fields, cannot add APM dependencies.

APM stages and validates a synthesized `apm.yml` before committing it. Every
declared server must validate. Any failure rejects the package and removes its
download. A symlinked package path, `apm.yml`, or `.apm` path also fails closed.
On warm installs, APM rematerializes the manifest when the admitted catalog
metadata variant changes.

## Plugin collection (`plugin.json`)

APM detects a Claude plugin collection by structure when `plugin.json` omits
`$schema` or declares an unrecognized schema (a warning). Only the recognized
Agent Plugins schema selects the portable Agent Plugin route.

APM normally maps artifacts to runtime directories. For the `claude` target
(and `copilot` at project scope), APM deploys the plugin intact to
`.agents/plugins/` instead, which requires `.claude-plugin/plugin.json`. A
root-only `plugin.json` (an `apm pack` bundle) or a dependency with a `skills:`
selection is mapped to runtime directories at project scope and parked with
`--global`. Native admission failures park the
plugin and do not fall back to loose files. See
[Native plugins](../../consumer/install-plugins/#native-plugins)
for capability and runtime qualification limits.

```
my-plugin/
+-- plugin.json
+-- agents/
|   +-- helper.agent.md
+-- skills/
    +-- search/SKILL.md
```

**What gets installed:** by default, APM maps declared artifacts to runtime
directories; `--skill` selects skills by leaf name or source-relative path
under `skills/` (for example, `productivity/grill-me`).

On the native route, APM deploys the complete plugin without duplicate loose
commands or hooks. Partial skill selections are parked; `--skill '*'` resets to
complete selection, not a subset. Standalone APM content and other selected
targets keep their existing routes.

A declared key is authoritative for its primitive: it replaces the default
directory scan rather than adding to it. `"skills": ["./skills/search"]`
deploys `search` and nothing else, and a skill declared outside `skills/`
deploys even though no scan would have found it. Only an omitted key falls
back to scanning the conventional directory.

This is a migration point for existing plugin authors. A string or list is
exhaustive after normalization, including a declared container with one skill
per immediate child. `"skills": []` intentionally deploys no skills. When that
empty declaration shadows root `skills/` entries, APM emits one diagnostic that
names the package and tells you to declare the skills (or their container), or
remove the key to restore discovery.

**Marketplace version checks:** a local Plugin collection may omit `apm.yml`.
For `apm pack --check-versions`, APM uses `plugin.json`'s `version` only when
`apm.yml` is absent. See [Versioning strategies](../../producer/release-a-version/)
for manifest precedence, failure behavior, and a plugin-only example.

Declared component paths are requirements, not hints. If an `agents`,
`skills`, `commands`, or `hooks` entry is missing or escapes the plugin
root, install exits non-zero before deployment or lockfile commit. Likewise,
`--skill` exits non-zero when none of the manifest-declared skill paths match.
Omit an optional field or use an empty list when the plugin has no component
of that type.

**Native admission of manifest fields:** on the native route, APM checks every
`.claude-plugin/plugin.json` key against a fixed list:

| Class | Fields | Rule |
|---|---|---|
| Descriptive | `$schema`, `name`, `version`, `description`, `author`, `homepage`, `repository`, `license`, `keywords`, `icon`, `types`, `metadata`, `engines`, `network`, `defaultEnabled` | Admitted; Claude Code validates the `icon` and `types` paths itself |
| Descriptive text | `displayName`, `documentationUrl`, `supportUrl`, `privacyPolicyUrl`, `termsOfServiceUrl` | Admitted when the value is a string |
| Component | `commands`, `agents`, `skills`, `hooks`, `mcpServers`, `lspServers` | Admitted when every path stays inside the plugin; executables still need approval |
| Effect-bearing | `dependencies`, `outputStyles`, `settings`, `monitors`, `workflows`, `userConfig`, `channels`, `experimental` | Parks the plugin |

Effect-bearing keys make Claude Code run or change something your org policy
must control, so they park. Any other key Claude Code does not document parks
too. The warning names each field, and the same rules apply to every harness
that reads the plugin root (Claude Code and, at project scope, Copilot).

**When to choose:** you already have a Claude plugin and want APM to
consume it without restructuring. This is still the no-flag default output
of `apm pack` and `apm plugin init`.

## Agent Plugin (`plugin.json` with an Agent Plugins schema)

A `plugin.json` that declares the exact Agent Plugins v1 `"$schema"` is a
distinct package type from the Claude plugin collection above. Other schema
identifiers are identification misses: APM warns, then classifies by structure.
A non-string `$schema` remains a manifest error.

```
my-plugin/
+-- plugin.json          # "$schema": ".../1.0.0/plugin.schema.json"
+-- skills/
|   +-- search/SKILL.md
+-- mcp.json
```

**What gets installed:** nothing is dissected. With `--target copilot`, APM
deploys the plugin whole to `.agents/plugins/<plugin>/` and declares it in
`.github/copilot/settings.json`. APM does not require or inspect a Copilot
binary during install. Stable Copilot CLI 1.0.81 or newer is the supported
runtime for loading it. See
[Native plugins](../../consumer/install-plugins/#native-plugins).

:::caution[Runtime compatibility and other targets]
Any target set that excludes Copilot refuses this native install rather than
falling back to the Claude plugin artifact mapping above -- APM never partially
dissects a recognized Agent Plugin through its normal primitive integrators.
Older Copilot clients may copy plugins into private state outside APM ownership,
so APM cannot guarantee cleanup of those client-created copies.

On non-dry-run installs, target exclusion exits `1` only when no package
deploys; mixed installs that deploy another package still exit `0`.
`--dry-run` remains a successful preview, not proof of real install success.
See [`apm install` notes](../cli/install/#notes) for recovery commands and
dry-run diagnostic behavior. Publishers can also provide a Claude-compatible
package (`apm pack --claude-plugin`) for non-Copilot targets.
:::

**When to choose:** you are producing a portable package with
`apm pack --format agent-plugin` for GitHub Copilot and other
Agent-Plugin-aware hosts that read the Agent Plugins v1 schema directly.
See [apm pack](../cli/pack/#agent-plugin-bundle---format-agent-plugin).

## See also

- [Your First Package](../../producer/create-a-package/) -- hands-on
  walkthrough for scaffolding and publishing.
- [`apm install`](../cli/install/) and [`apm pack`](../cli/pack/) -- install,
  package, and validation options.
- [Manifest Schema](../manifest-schema/) -- full `apm.yml` field reference.
