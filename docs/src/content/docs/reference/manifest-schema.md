---
title: "Manifest Schema"
description: "The apm.yml format -- top-level fields, dependencies, marketplace block, and integrator contract."
sidebar:
  order: 1
---

> **Contract:** this page states the `apm.yml` format that APM 1.x keeps stable; see [Compatibility guarantees](../compatibility-guarantees/).

<dl>
<dt>Status</dt><dd>Stable for APM 1.x</dd>
<dt>Editors</dt><dd>Daniel Meppiel (Microsoft)</dd>
<dt>Repository</dt><dd>https://github.com/microsoft/apm</dd>
<dt>Format</dt><dd>YAML 1.2</dd>
</dl>

## Status of This Document

This page is stable for APM 1.x: changes within 1.x only add, as the [compatibility guarantees](../compatibility-guarantees/) describe.

This specification defines the manifest format (`apm.yml`) used by the Agent Package Manager (APM). Feedback is welcome via [GitHub Issues](https://github.com/microsoft/apm/issues).

## APM 1.x filenames

APM uses the exact filenames `apm.yml` for the project manifest and `apm-policy.yml` for the organization policy, while the lockfile is named `apm.lock.yaml`. The `.yml` and `.yaml` suffixes are both valid YAML extensions; they do not represent different YAML formats. These names are the fixed filenames defined by the APM 1.x contract and are not interchangeable.

---

## Abstract

The `apm.yml` manifest declares the full closure of agent primitive dependencies, MCP servers, scripts, compilation settings, consumer-side policy controls, and (optionally) marketplace authoring metadata for a project. It is the contract between package authors, runtimes, and integrators: any conforming resolver can consume this format to install, compile, run, and pack agentic workflows.

---

## 1. Conformance

The key words "MUST", "MUST NOT", "REQUIRED", "SHALL", "SHALL NOT", "SHOULD", "SHOULD NOT", "RECOMMENDED", "MAY", and "OPTIONAL" in this document are to be interpreted as described in [RFC 2119](https://datatracker.ietf.org/doc/html/rfc2119).

A conforming manifest is a YAML 1.2 document that satisfies all MUST-level requirements in this specification. A conforming resolver is a program that correctly parses conforming manifests and performs dependency resolution as described herein.

---

## 2. Document Structure

A conforming manifest MUST be a YAML mapping at the top level with the following shape:

```yaml
# apm.yml
$schema:       <uri>                     # OPTIONAL contract selector
name:          <string>                  # REQUIRED
displayName:   <string>                  # OPTIONAL; plugin UI title, see 3.16
version:       <string>                  # REQUIRED
description:   <string>
author:        <string>
license:       <string>
targets:       <list<enum>>               # 'target:' is deprecated
type:          <enum>
scripts:       <map<string, string>>
includes:      <enum | list<string>>
registries:    <map<string, RegistryEntry> & {default?: <string>}>
default_host:  <string>                  # OPTIONAL; host for shorthand deps, see 3.15
dependencies:
  apm:         <list<ApmDependency>>
  mcp:         <list<McpDependency>>
  lsp:         <list<LspDependency>>
devDependencies:
  apm:         <list<ApmDependency>>
  mcp:         <list<McpDependency>>
  lsp:         <list<LspDependency>>
compilation:   <CompilationConfig>
policy:        <PolicyConfig>
marketplace:   <MarketplaceConfig>       # OPTIONAL; marketplace authoring
replace:       <list<ReplacementRule>>    # candidate; explicit selector required
marketplaces:  <list<MarketplaceEntry>>   # user manifest or root project; see 3.14
executables:   <ExecutablesConfig>       # OPTIONAL; dependency executable trust, see apm approve
lifecycle:     <LifecycleConfig>         # OPTIONAL; lifecycle scripts
x-[a-z][a-z0-9-]*: <any>             # OPTIONAL vendor extensions
```

Two fields are REQUIRED at parse time: `name` and `version`. All other fields are OPTIONAL. A top-level key MUST NOT appear twice; the CLI refuses such a manifest (for example two `dependencies:` blocks left by a merge) before changing any file, naming the key and both lines. YAML anchors and aliases (`&name`, `*name`) are refused the same way, naming the file and line ([req-mf-020](../../specs/openapm-v01/#req-mf-020)). Unknown top-level keys MUST be preserved by writers. The CLI keeps keys matching `x-[a-z][a-z0-9-]*` and warns, without failing, on any other unknown top-level key. See [Extension keys](#312-extension-keys).

The standard `$schema` key selects the manifest contract; omission selects
APM's current working draft. The corrected OpenAPM v0.1 candidate uses
`https://microsoft.github.io/apm/specs/schemas/manifest-v0.1.89.schema.json`
(0.1.48 also remains accepted; it rejects `targets: []`).
Adopt that explicit URL only after the resource is published and with a CLI
version that recognizes it; its presence in this reference does not announce
either event. Unknown identities fail closed, not
back to the working draft. From OpenAPM 1.0.0-rc.1
(`manifest-1.0.0-rc.1.schema.json`), a `$schema` naming a later version of a
major this APM reads loads under the newest version it knows, with one `[i]`
line, and an unknown major fails before any write; see
[Newer OpenAPM manifest versions](../compatibility/#newer-openapm-manifest-versions). Explicit OpenAPM v0.1 uses the normative
string-or-object `registries` map, not the working draft's named map plus
`default` selector.

Both older URLs, `manifest-v0.1.schema.json` and
`manifest-v0.1.41.schema.json`, keep their original IDs and bytes. Validators
pinned to them still reject Git objects with `path`, registry objects with
both `id` and `registry`, and self-defined MCP objects with `registry: false`.
The corrected candidate accepts those existing forms in both `dependencies`
and `devDependencies`, while checking source identity conflicts, required
fields, field types and MCP transport/command/URL rules. It retains the
alias-aware shape; it does not add dependency features or bypass runtime,
local-path, target, experimental-feature or policy checks.

Schema-less manifests remain working drafts, not implicit opt-ins to this
published-contract subset. There is no published working-draft schema to
assign automatically to all `apm.yml` files.

The `marketplace:` block is the source for `apm pack`'s marketplace output. Repositories that do not publish a marketplace omit it entirely. See [Section 7](#7-marketplace-authoring-block).

The `executables:` block holds `allow` and `deny` maps keyed by package. `hooks` and `mcp` map each hook file or server name to a `sha256:<64 hex>` fingerprint; `plugin` pins a native plugin's whole root to one fingerprint; `true` approves a type for any content. `apm approve` writes it; see [Store format](../cli/approve/#store-format).

Newly initialised projects (`apm init`) are scaffolded by the CLI; see [`apm init`](../cli/init/) for the templates.

---

## 3. Top-Level Fields

### 3.1. `name`

| | |
|---|---|
| **Type** | `string` |
| **Required** | MUST be present |
| **Description** | Package identifier. Free-form string (no pattern enforced at parse time). Convention: alphanumeric, dots, hyphens, underscores. Normalised to kebab-case in the compiled `marketplace.json` -- see [7.2](#72-block-fields). |

### 3.2. `version`

| | |
|---|---|
| **Type** | `string` |
| **Required** | MUST be present |
| **Pattern** | `^\d+\.\d+\.\d+` (semver; pre-release/build suffixes allowed) |
| **Description** | Semantic version. A value that does not match the pattern SHOULD produce a validation warning (non-blocking). |

### 3.3. `description`

| | |
|---|---|
| **Type** | `string` |
| **Required** | OPTIONAL |
| **Description** | Brief human-readable description. Inherited by the `marketplace:` block when not overridden. |

### 3.4. `author`

| | |
|---|---|
| **Type** | `string` |
| **Required** | OPTIONAL |
| **Description** | Package author or organization. |

### 3.5. `license`

| | |
|---|---|
| **Type** | `string` |
| **Required** | OPTIONAL |
| **Description** | SPDX license expression (e.g. `MIT`, `Apache-2.0`, `(MIT OR Apache-2.0)`) declaring the package license. |

The value is recorded verbatim into a consumer's lockfile as
[`declared_license`](../lockfile-spec/) at resolve time, syntax-validated
offline against the bundled SPDX id set, and surfaced by
[`apm lock export`](../cli/lock/#export-sbom-inventory). Special tokens
(`UNLICENSED`, `SEE LICENSE IN <file>`) and unrecognized strings are accepted
and recorded as a named license -- a declaration is never rejected and never
blocks packing or publishing. APM records what the manifest *declares*; it
never reads or concludes a license from `LICENSE` file text. When omitted, the
SBOM marks the component unknown -- CycloneDX omits the license entry and SPDX
writes the literal `NOASSERTION` -- and `apm pack` / `apm publish` print an
actionable nudge (the authoring path only).

### 3.6. `target` and `targets`

| | |
|---|---|
| **Type** | `target`: `string` or `list<string>`; `targets`: `list<string>` (a scalar is accepted as one-item compatibility input) |
| **Required** | OPTIONAL |
| **Default** | Auto-detect from filesystem signals (see below). [`apm compile -g`](../cli/compile/#global-compilation) instead writes every supported user-scope target when both fields are omitted. |
| **Allowed values** | `copilot`, `claude`, `grok-build`, `cursor`, `opencode`, `codex`, `gemini`, `antigravity`, `windsurf`, `kiro`, `pi`, `hermes`, `grok-bot`, `agent-skills` |

Controls which output targets are generated during compilation, installation, and packing. Accepts a single string or a YAML list. Unknown values MUST raise a parse error at load time, naming the offending token.

A vendor target id of the form `x-<vendor>-<name>` (for example `x-acme-foo`) parses ([req-tg-004](../../specs/openapm-v01/#req-tg-004)). APM registers no vendor handlers: your project `apm.yml` prints one warning naming each such id, and APM deploys only the other targets. `--target x-...` is refused with exit 2.

:::caution[Deprecated: the singular `target:` key]
`target:` is deprecated in favor of `targets:` (a YAML list) and will be removed in v2.0.0 or later (not before 2027-02-17).
When your project `apm.yml` (or `~/.apm/apm.yml`) uses it, APM prints one warning per run
on stderr naming the exact replacement; exit codes do not change. Dependency manifests never
trigger the warning. The suggested replacement deploys the same files and MCP configuration:

| `target:` | Replace with |
|---|---|
| `claude,cursor` or `[claude, cursor]` | `targets: [claude, cursor]` |
| `vscode` or `agents` | `targets: [copilot]` |
| `agy` | `targets: [antigravity]` |
| `all` | the explicit list `apm install` expands it to (the warning prints it, e.g. `targets: [claude, codex, copilot, cursor, gemini, grok-build, kiro, opencode, pi, windsurf]`); remove the ones you do not use. Not `targets: [all]`, which means omitted (auto-detect) |
| empty | delete the key |
| `all` in `~/.apm/apm.yml`, `intellij`, an experimental target whose flag is disabled (such as `copilot-app`) | no list deploys identically; write a `targets:` list of the targets you use. Pass MCP-only targets with `--target <name>` to `apm install`, and enable an experimental target before listing it |
:::

**Deprecated: `all`.** Manifests published before the canonical target catalog could declare `all`, meaning "no restriction". The value is deprecated: parsers treat a field containing `all` as if the field were omitted (auto-detect / `--target` decide; any sibling targets listed alongside `all` are ignored, though they are still validated) and emit a deprecation warning once per run. Remove the field to keep this behavior permanently; `all` will become a hard parse error in a future release.

The exception is `target: all` on its own: `apm install` and `apm compile` select every supported target, and `compilation.target` policy judges that full set.

For project-scope commands, when both fields are omitted, APM auto-detects from the
[documented filesystem signals](../cli/targets/#detection-signals).
Once set, the field is authoritative.
An org policy can require the declaration: with
[`manifest.require_explicit_targets`](../policy-schema/#manifest), `apm audit --ci`
fails unless `apm.yml` has a valid `targets:` declaration, including an explicit empty
list. Install and compile still auto-detect.

```yaml
# Single target
targets: [copilot]

# Multiple targets (flow-list form)
targets: [claude, copilot]

# Multiple targets (block-list form, equivalent)
targets:
  - claude
  - copilot
```

When a list is specified, only those targets are compiled, installed, and packed; no output is generated for unlisted targets.

`targets: []` declares that the team commits no harness files: every harness is
the developer's own ([req-mf-030](../../specs/openapm-editors-draft/#req-mf-030)). `apm install`
locks the dependencies and deploys nothing for the team. A harness of your own
(saved for this clone, in your home folder, or an untracked project folder) gets
the team's content as personal output: kept out of git and out of
`apm.lock.yaml`, with native plugins deployed loose. With no harness of your own
(CI, a fresh clone) the install prints
`Targets: none, the team commits no harness files`. A lockfile written earlier keeps
its records and files until you remove the last team harness with
`apm targets remove <harness>`; after a hand edit to `[]`, name a harness the
lockfile still records. An empty list in `~/.apm/apm.yml`, and `targets: null`
or `""`, are parse errors. The empty list needs the first APM release that
implements req-mf-030; older releases refuse it before writing anything.

Use `targets:` with a YAML list in new manifests. A scalar remains accepted
as a one-item compatibility input. Declaring both fields is a parse error.
The deprecated `target:` key still works. `vscode` is a deprecated alias of `copilot` in either
form: it selects exactly what `copilot` selects, including the project MCP file (root `.mcp.json`),
is recorded as `copilot` in `apm.lock.yaml`, and prints one warning per run
(`` apm.yml: replace `vscode` with `copilot` ``). `agents` is accepted only under singular `target:`;
the `--target agents` flag was removed in v1.0.0.
MCP-only `--target` values such as `intellij` are not manifest targets:
`apm install` rejects them in `apm.yml` before writing any file. An
experimental target (such as `openclaw`, `grok-cloud` or `copilot-cowork`) is
accepted in `apm.yml` only while its flag is enabled
(`apm experimental enable <name>`), exactly as `--target` accepts it; while the
flag is disabled, every command that reads the manifest rejects it as an
unknown target. With its flag enabled, an experimental target not listed in
`targets:` is reconciled like a stable one: files an earlier
`apm install --target <name>` deployed for it are removed by the next plain
`apm install`. While its flag is disabled, those files and lockfile entries
are kept.

| Value | Effect |
|---|---|
| `copilot` | Emits `AGENTS.md` at the project root (and per-directory files in distributed mode). |
| `claude` | Emits `CLAUDE.md` at the project root. |
| `grok-build` | Emits `AGENTS.md` and deploys to `.grok/rules/`, `.grok/agents/`, `.grok/commands/`, `.grok/skills/`. |
| `cursor` | Emits to `.cursor/rules/`, `.cursor/agents/`, and `.agents/skills/`. |
| `opencode` | Emits `AGENTS.md`, `.opencode/agents/`, `.opencode/commands/`, and `.agents/skills/`. |
| `codex` | Emits `AGENTS.md` and deploys skills to `.agents/skills/`, agents to `.codex/agents/`. |
| `gemini` | Emits `GEMINI.md` and deploys to `.gemini/agents/`, `.gemini/commands/`, `.agents/skills/`, `.gemini/settings.json`. |
| `antigravity` | Emits `AGENTS.md` and deploys rules, skills, hooks, and MCP config under `.agents/`. |
| `windsurf` | Emits `AGENTS.md` and deploys to `.windsurf/rules/`, `.agents/skills/`, `.windsurf/workflows/` (no hooks: Windsurf never read the file APM wrote). |
| `kiro` | Emits `AGENTS.md` and deploys to `.kiro/steering/`, `.kiro/skills/`, `.kiro/hooks/`, `.kiro/settings/mcp.json`. |
| `pi` | Emits `AGENTS.md` and deploys to `.pi/prompts/` and `.agents/skills/`. See [pi](../targets-matrix/#pi). |
| `agent-skills` | Deploys Agent Skills under `.agents/skills/`. |
| `hermes` | Emits `AGENTS.md` and deploys skills to `.agents/skills/`. Explicit-only; see [hermes](../targets-matrix/#hermes). |
| `grok-bot` | Deploys skills to `agent-data/workflows/`. Explicit-only; see [grok-bot](../targets-matrix/#grok-bot). |

:::tip[Deterministic committed output]
The files `apm compile` generates are committed
([what to commit](../../concepts/how-apm-works/#what-to-commit)), which raises a consistency problem:
without `target:` or `targets:` set, auto-detection decides which files to produce
based on which tool folders exist on the local machine. The committed set silently tracks
whoever last ran `apm compile`. Setting `targets:` makes the output deterministic
for every developer, CI runner, and cloud agent that relies on the checked-in
generated files without running `apm compile` locally. See
[Pin committed output with targets:](../cli/compile/#pin-committed-output-with-targets).
:::

### 3.7. `type`

| | |
|---|---|
| **Type** | `enum<string>` |
| **Required** | OPTIONAL |
| **Default** | None (behaviour driven by package content; synthesized plugin manifests use `hybrid`). |
| **Allowed values** | `instructions`, `skill`, `hybrid`, `prompts` |

Declares how the package's content is processed during install and compile. Today behaviour is driven by package content (presence of `SKILL.md`, component directories, etc.); this field is reserved for future explicit overrides.

| Value | Behaviour |
|---|---|
| `instructions` | Compiled into `AGENTS.md` only. No skill directory created. |
| `skill` | Installed as a native skill only. No `AGENTS.md` output. |
| `hybrid` | Both `AGENTS.md` compilation and skill installation. |
| `prompts` | Commands/prompts only. No instructions or skills. |

### 3.8. `scripts`

| | |
|---|---|
| **Type** | `map<string, string>` |
| **Required** | OPTIONAL |
| **Key** | Script name (free-form string). |
| **Value** | Shell command string. |

Named commands executed via `apm run <name>`. The script body MUST support `--param key=value` substitution (`{key}` placeholders in the command string are replaced before execution).

The script name `start` is the default invoked by a bare `apm run` (no name given) and SHOULD be present in publishable packages so consumers have a one-command entry point.

```yaml
scripts:
  start:  "copilot -p 'README.prompt.md'"
  review: "copilot -p 'code-review.prompt.md'"
  impl:   "copilot -p 'implement-feature.prompt.md'"
```

### 3.9. `includes`

| | |
|---|---|
| **Type** | `string` (literal `auto`) or `list<string>` |
| **Required** | OPTIONAL |
| **Default** | Undeclared (legacy implicit auto-publish; flagged by `apm audit`). |
| **Allowed values** | `auto` or a list of paths relative to the project root. |

Records consent to publish local content during deployment and controls local
content selection when producing plugin bundles with `apm pack`. This field
does not select the source layout: `.apm/` presence makes the APM-native layout
authoritative, while its absence preserves supported plugin-native root
sources. Three forms are supported:

1. **Undeclared** (field omitted). Legacy implicit consent for content in the
   selected source layout. `apm audit` emits an `includes-consent` advisory
   whenever local content is deployed under this form.
2. **`includes: auto`**. Explicit consent to publish all local content from the
   selected source layout. No path enumeration required. Default for newly
   initialised projects.
3. **`includes: [<path>, ...]`**. Explicit consent list for deployment and the
   exhaustive allow-list for plugin packing. Listed paths may be under `.apm/`
   or a plugin-native root directory. Missing, unsafe, symlinked, or unpackable
   paths stop `apm pack`; no implicit source fallback occurs. During
   `apm install`, the list satisfies explicit-consent policy but does not filter
   integrator discovery.

```yaml
# Form 1: undeclared (legacy; audit advisory)
# includes: <omitted>

# Form 2: explicit auto-publish (default for new projects)
includes: auto

# Form 3: explicit path list (strongest governance)
# includes:
#   - .apm/instructions/
#   - .apm/skills/my-skill/
```

For plugin packing, `includes:` is allow-list only. There is no `exclude:`
form. To keep maintainer-only primitives out of shipped artifacts, author them
outside the selected source layout and reference them via a local-path
devDependency. See [Dev-only Primitives](../../producer/test-packages/#keep-maintainer-dependencies-out-of-your-release).

Compile discovery independently stops at nested Git repositories and linked
worktrees. This active-checkout boundary applies whether `includes` is `auto`,
an explicit list, or omitted.

When `policy.manifest.require_explicit_includes` is `true` (see [Policy reference](../policy-schema/)), only form 3 passes; `auto` and undeclared are rejected at install/audit time by the `explicit-includes` check (not at YAML parse time).

### 3.10. `policy`

| | |
|---|---|
| **Type** | `map<string, string>` |
| **Required** | OPTIONAL |
| **Description** | Consumer-side controls for org policy discovery and verification. All sub-keys are optional; defaults preserve current fail-open install behaviour. |

```yaml
policy:
  fetch_failure_default: warn      # warn | block (default warn)
  hash: "sha256:<hex>"             # optional consumer-side pin on the org policy bytes
  hash_algorithm: sha256           # sha256 (default) | sha384 | sha512
```

| Sub-key | Type | Default | Allowed values | Semantic |
|---|---|---|---|---|
| `fetch_failure_default` | `string` | `warn` | `warn`, `block` | Posture when no enforceable policy is available (fetch failures or no-policy outcomes). `warn` keeps installs unblocked; `block` opts into fail-closed semantics for both `apm install` and `apm audit --ci`. With `apm audit --ci --policy org`, it applies only to fetch failures; `absent`, `no_git_remote`, and `empty` pass through, unless `--policy org` replaces a set `APM_POLICY_SOURCE`, which then fails closed. An explicit `apm audit --ci --policy <path\|url\|owner/repo>` always fails closed and ignores this field. |
| `hash` | `string` | unset | `<algo>:<hex-digest>` | Pin on the raw bytes of the fetched leaf org policy. Verified before YAML parsing; mismatch is always fail-closed regardless of `fetch_failure_default`. |
| `hash_algorithm` | `string` | `sha256` | `sha256`, `sha384`, `sha512` | Digest algorithm for `policy.hash`. Inferred from the `<algo>:` prefix when present. MD5 and SHA-1 are rejected at parse time. |

Under `apm install -g`, these keys are read from the user manifest (`$APM_HOME/apm.yml`, default `~/.apm/apm.yml`), never from `~/apm.yml`. User scope has no git remote: it enforces the policy named by `apm config set policy-source <file|https-url>`, and without one discovers no org policy (outcome `no_git_remote`). An administrator's machine policy file applies at both scopes.

Full semantics (network failure matrix, hash pin verification, policy precedence) live in the [Policy reference](../policy-schema/).

### 3.11. `registries`

::::caution[Experimental]
The `registries:` field and registry-routed APM dependency forms require `apm experimental enable registries`.
::::

| | |
|---|---|
| **Type** | `map<string, RegistryEntry>` with optional `default: <string>` key |
| **Required** | OPTIONAL |
| **Description** | Declares REST-based APM registries for the project. Strictly additive - absent or empty block leaves Git resolution unchanged unless a default registry is configured in `~/.apm/config.json`. URLs from all layers are merged at install time; see the [Registries guide](../registries/#precedence-chains). |

```yaml
registries:
  jf-skills:
    url: https://artifactory.example.com/artifactory/api/skills/jf-skills-local
  default: jf-skills           # OPTIONAL - name of one of the configured entries
```

| Sub-key | Type | Required | Constraint | Semantic |
|---|---|---|---|---|
| `<name>` | `RegistryEntry` | at least one when block is non-empty | Non-empty string. Use letters, digits, `.`, `_` and `-` so `apm config set registry.<name>.*` can address it | Registered registry. |
| `<name>.url` | `string` | REQUIRED per entry | MUST start with `https://` or `http://`; no trailing slash required | Base URL the client appends `/v1/...` paths to. |
| `<name>.insecure` | `boolean` | OPTIONAL | `true` only | Allows an `http://` URL to a non-local host. Without it, `http://` is a parse error unless the host is loopback or an RFC 1918 private address. |
| `default` | `string` | OPTIONAL | MUST name one of the configured entries | When set, plain string-shorthand APM deps and object-form deps without an explicit `registry:` key route through this registry. Project value wins over `registry.<name>.default` in `~/.apm/config.json`. |

Unknown keys under a registry entry MUST be rejected at parse time (typo guard); `x-` extension keys are ignored.

**Effective default registry:** project `registries.default` if present; otherwise the registry marked `"default": true` in `~/.apm/config.json` (via `apm config set registry.<name>.default true`). Only one default is active at a time.

A project's `registries.default` routes only that manifest's own shorthand dependencies; a transitive shorthand uses the registry only if its intermediate package's `apm.yml` declares `registries.default`, or a user-scope default (`apm config set registry.<name>.default true`) is set, which applies to direct and transitive dependencies alike.

For full client semantics - auth, lockfile fields, and routing rules - see the [Registries guide](../registries/). For the wire contract servers implement, see the [Registry HTTP API](../registry-http-api/).

### 3.12. Extension keys

Any top-level key matching `x-[a-z][a-z0-9-]*` is a vendor extension. The CLI keeps these keys, in declaration order, on the parsed package. It does not validate or interpret the values. Normative contract: [req-ext-001](../../specs/openapm-v01/#req-ext-001) and [req-ext-003](../../specs/openapm-v01/#req-ext-003).

When a dependency's `apm.yml` declares keys matching `x-[a-z][a-z0-9-]*`, `apm lock` records them on that dependency's entry in `apm.lock.yaml` under `extensions`. The field is omitted when the dependency declares none, so existing lockfiles stay unchanged.

An `x-` key inside an object-form `dependencies.apm[]` entry is also kept and ignored; any other unknown key in such an entry fails the parse.

Any other unknown top-level key is ignored. The CLI prints one warning that names each ignored key and does not fail because of that key. An install dry-run reports the source manifest's warning once, not again for its prospective dependency edit. Warning paths use forward slashes on Windows too. Rename the key to match `x-[a-z][a-z0-9-]*` to keep it, or remove it.

```yaml
name: my-package
version: 1.0.0
x-team: platform
x-internal:
  ticket: ABC-1
```

---

### 3.13. `replace` (candidate)

This is an **unratified implementation candidate**, not an extension to the
released OpenAPM schemas. A feature-capable development build requires the exact
`$schema` identity
`https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json`
whenever `replace` is present, including an empty list. This URI is a candidate
contract selector. Its [proposed schema](/apm/specs/schemas/manifest-source-replacements-v1.schema.json)
is staged with [proposal 0.1.54](../../specs/openapm-v01/#481-root-source-replacements-proposed-capability);
neither ratification nor a first supported release is claimed.
Existing manifests without `replace` keep their current contract.

| Field | Shape | Meaning |
|---|---|---|
| `replace` | List of rules | Consumer-root rules; not inherited from dependencies. |
| `for` | `{git: <explicit-host Git locator>, path?: <package subdirectory>}` | Exact normalized host, endpoint, repository and subpath. No ref, alias, wildcard, single-file primitive, registry or marketplace selector. |
| `with` (local) | `{path: <local path>}` | Complete source substitution, anchored to the consumer manifest. |
| `with` (Git) | `{git: <explicit HTTPS/SSH URL or SCP-style locator>, path?: <subdirectory>, ref: <ref>}` | Complete source/ref substitution. `ref` is required; omitted `path` means repository root. HTTP, `owner/repo` shorthand and scheme-free `host/repo` shorthand are rejected. |

Unknown rule fields and duplicate normalized selectors fail. Original alias,
skill/target subset and dev-selection semantics are preserved. Rules bind
original requirements before graph selection; selected sources are not chained
through other rules. Their own dependency declarations are new requirements.
Cycles and ambiguous materialization slots fail rather than selecting a winner.
An unused rule warns without reading its source, but remains part of frozen
comparison.

The explicit selector is essential: older readers can silently ignore an
additive `replace` key. Verified v0.25.0, v0.32.0 and v0.33.0 readers reject this
selector and lock version `"3"`; v0.24.1 does not. Rejection is not feature support,
and untested clients are not qualified. See the
[usage and compatibility warning](../../producer/test-packages/#swap-your-copy-in-across-the-graph).

---

### 3.14. `marketplaces`

| | |
|---|---|
| **Type** | `list<MarketplaceEntry>` |
| **Required** | OPTIONAL |
| **Scope** | The user manifest (`$APM_HOME/apm.yml`, default `~/.apm/apm.yml`) and the root project `apm.yml`. A dependency's `apm.yml` that contains the key is refused at install. |
| **Description** | In the user manifest: marketplaces that `apm install -g` registers for discovery. It registers missing entries, updates changed ones, and removes entries it registered earlier that are no longer listed. Registrations made with `apm marketplace add` are never overwritten or removed. In the root project: the marketplaces that project's `marketplace: <name>` entries resolve through, with no registration; the map is never registered, wins over a same-named registration and over a lock row recorded from another catalog (`apm install --frozen` refuses that row), and is the only set of names a transitive `marketplace: <name>` may use. |

```yaml
marketplaces:
  - name: acme
    source: https://github.com/acme-org/agent-marketplace#v1.2.0
  - name: internal
    source: git@gitea.example.com:platform/marketplace.git
    ref: v3.0.0
```

| Sub-key | Type | Required | Constraint |
|---|---|---|---|
| `name` | `string` | REQUIRED | Letters, digits, `.`, `_` and `-`; unique (case-insensitive) in the list. Used as `PKG@NAME`. |
| `source` | `string` | REQUIRED | Any SOURCE form accepted by [`apm marketplace add`](../cli/marketplace/#apm-marketplace-add). No `--host` equivalent; use a full URL for non-default hosts. Local paths must be absolute or start with `~/`. |
| `ref` | `string` | OPTIONAL | Same as `--ref`. Cannot be combined with a `#ref` in `source`. |

Unknown entry keys are rejected. Declaring a marketplace does not install
packages or grant trust; org policy `marketplace.allow` can restrict project
declarations. See
[Declare marketplaces in your user manifest](../../consumer/installing-from-marketplaces/#declare-marketplaces-in-your-user-manifest)
and [Declare marketplaces in a project](../../consumer/installing-from-marketplaces/#declare-marketplaces-in-a-project).

### 3.15. `default_host`

| | |
|---|---|
| **Type** | `string` (bare hostname, e.g. `gitlab.com`) |
| **Required** | OPTIONAL |
| **Default** | The `GITHUB_HOST` environment variable, or `github.com` when it is unset. |
| **Description** | Host that shorthand `owner/repo` dependencies in this manifest resolve against. When APM writes a dependency into this manifest, it shortens URLs on this host to `owner/repo` and keeps the FQDN of every other host. |

```yaml
default_host: gitlab.com
dependencies:
  apm:
    - acme/standards            # https://gitlab.com/acme/standards
    - github.com/acme/skills    # host-qualified entries are unaffected
```

The value MUST be a bare hostname: no scheme, port, or path. Each manifest uses its own value, so a dependency's `apm.yml` without `default_host:` falls back to the default above, not to the consumer's value. Normative contract: [req-mf-019](../../specs/openapm-v01/#req-mf-019).

### 3.16. `displayName`

| | |
|---|---|
| **Type** | `string` |
| **Required** | OPTIONAL |
| **Description** | Title a plugin UI shows instead of `name`. It may contain spaces and any casing. It is never used for lookup or namespacing; `name` stays the identifier. |

`apm pack` writes it as `displayName` in the Claude `plugin.json` (the bundle and `.claude-plugin/plugin.json`) and as `interface.displayName` in `.codex-plugin/plugin.json`. The Copilot `plugin.json` and the Agent Plugin bundle have no such field, so it is left out there. When a `marketplace:` block lists the package, its entry in the Claude `marketplace.json` carries it too (see [7.5](#75-marketplacepackages)). Without `displayName:`, the generated files are unchanged.

```yaml
name: acme-review-tools
displayName: Acme Review Tools
```

---

## 4. Dependencies

| | |
|---|---|
| **Type** | `object` |
| **Required** | OPTIONAL |
| **Known keys** | `apm`, `mcp`, `lsp` |

Contains three OPTIONAL lists: `apm` for agent primitive packages, `mcp` for MCP servers, and `lsp` for LSP servers. Each list entry is either a string shorthand or a typed object. Additional keys MAY be present for future dependency types; conforming resolvers MUST ignore unknown keys for resolution but MUST preserve them when reading and rewriting manifests.

An `apm` or `mcp` value that is not a list, such as a single string (`apm: ./pkg`) or a mapping, is refused, naming the field, its line and the fix: write it as a list (`apm: ["./pkg"]`). An empty value (`apm:`, `[]` or `{}`) declares nothing. These commands read `apm.yml` through the manifest reader and refuse such a value before they write anything: `apm approve`, `apm audit`, `apm compile`, `apm config`, `apm deny`, `apm deps list`, `apm deps tree`, `apm deps update`, `apm install`, `apm lock`, `apm mcp install`, `apm pack`, `apm preview`, `apm prune`, `apm targets`, `apm targets add`, `apm targets remove`, `apm uninstall` and `apm update`. They exit 1, except these, which exit 2 through their usage-error path: `apm mcp install`, `apm targets`, `apm targets add` and `apm targets remove`; with its `--mcp` option, install also exits 2, a usage error as in 1.0.0. `apm deps list` refuses it only once the project has been installed (`apm_modules/` exists); a never-installed project reports no dependencies installed and exits 0. `apm pack` reads `devDependencies` raw and never ships them, so an invalid dev bucket is not checked there.

---

### 4.1. `dependencies.apm` -- `list<ApmDependency>`

Each element MUST be one of two forms: **string** or **object**.

#### 4.1.1. String Form

Grammar (ABNF-style):

```
dependency      = url_form / shorthand_form / local_path_form
url_form        = ("https://" / "http://" / "ssh://git@" / "git@") clone-url
shorthand_form  = [host [":" port] "/"] owner "/" repo ["/" virtual_path] ["#" ref]
local_path_form = ("./" / "../" / "/" / "~/" / ".\\" / "..\\" / "~\\") path
```

A `local_path_form` that begins with `.\`, `..\` or `~\` is normalised to POSIX
form on read: `.\pkg`, `..\pkg` and `~\pkg` resolve, lock and deploy exactly
like `./pkg`, `../pkg` and `~/pkg` on every platform, and pass the same checks.
Windows drive-letter (`C:\pkg`) and UNC (`\\server\share`) paths are not
normalised.

The `host:port` shorthand resolves as HTTPS. SSH custom ports require the
`ssh://` URL form.

When a default registry is configured - via `registries.default` in `apm.yml` or `registry.<name>.default true` in `~/.apm/config.json` - plain `shorthand_form` entries with a `#<selector>` route through that registry instead of Git.

A project's `registries.default` routes only that manifest's own shorthand dependencies; a transitive shorthand uses the registry only if its intermediate package's `apm.yml` declares `registries.default`, or a user-scope default (`apm config set registry.<name>.default true`) is set, which applies to direct and transitive dependencies alike.

`clone-url` MAY include a `:port` segment on `https://`, `http://`, and `ssh://git@` forms (e.g. `ssh://git@host:7999/owner/repo.git`). The SCP shorthand `git@host:path` cannot carry a port - `:` is the path separator in that form. When a port is present, APM preserves it across all clone attempts: the SSH attempt uses `ssh://host:PORT/...` and the HTTPS fallback uses `https://host:PORT/...` (same port on both protocols). For HTTPS custom-port dependencies, APM writes the scheme-free shorthand `host:PORT/owner/repo[#ref]` to `apm.yml` and can parse that form on the next run; an `ssh://` dependency with a port keeps its `ssh://` URL (`git:` form), so the next run uses SSH again. A manifest that `apm install ssh://host:PORT/...` wrote before 1.0.1 holds the shorthand `host:PORT/...` instead: re-add that dependency with its `ssh://` URL. The shorthand port `:443` normalizes to no port.

| Segment | Required | Pattern | Description |
|---|---|---|---|
| `host` | OPTIONAL | FQDN (e.g. `gitlab.com`) | Git host. Defaults to the manifest's [`default_host`](#315-default_host), else `GITHUB_HOST`, else `github.com`. |
| `port` | OPTIONAL | `1`-`65535` | Non-default port on `ssh://`, `https://`, `http://` clone URLs. Also accepted in HTTPS shorthand as `host:PORT/owner/repo`; `:443` normalizes to no port. Not expressible in SCP shorthand. |
| `owner/repo` | REQUIRED | 2+ path segments of `[a-zA-Z0-9._~-]+` on non-Azure-DevOps hosts; `[a-zA-Z0-9._\- ]+` (allows spaces, not tilde) on Azure DevOps | Repository path. GitHub uses exactly 2 segments. Non-GitHub hosts MAY use nested groups (e.g. `gitlab.com/group/sub/repo`). Tilde supports Bitbucket Data Center personal-repo segments (`/scm/~user/repo.git`) and Sourcehut `~user` paths. |
| `virtual_path` | OPTIONAL | Path segments after repo | Subdirectory or file within the repo. See Section 4.1.3. |
| `ref` | OPTIONAL | Branch, tag, or commit SHA | Git reference. Commit SHAs matched by `^[a-f0-9]{7,40}$`. Semver tags matched by `^v?\d+\.\d+\.\d+`. |

A git `ref` names a branch or tag of the source repository exactly (`refs/heads/<ref>` or `refs/tags/<ref>`); a name that is both a branch and a tag needs the full form. A tail match (`feature` for `team/feature`) and names that are no branch or tag, such as `head`, `pull/7/head` or `refs/pull/7/head`, are refused. For Git-origin dependencies, APM verifies that a pinned SHA, including a lockfile commit, is reachable from an origin branch or tag. The first install of such a commit that is not a tip checks this once over the network, and an offline first install fails closed. On explicit or transparent Artifactory routes, APM does not perform this check; it trusts the proxy's upstream configuration.

**Examples:**

```yaml
dependencies:
  apm:
    # GitHub shorthand (default host); each line shows a syntax variant
    - microsoft/apm-sample-package                # latest (lockfile pins commit SHA)
    - microsoft/apm-sample-package#v1.0.0         # release tag; the lockfile pins the commit
    - microsoft/apm-sample-package#main           # branch ref (may change over time)

    # Non-GitHub hosts (FQDN preserved)
    - gitlab.com/acme/coding-standards
    - bitbucket.org/team/repo#main

    # Full URLs
    - https://github.com/microsoft/apm-sample-package.git
    - http://github.com/microsoft/apm-sample-package.git
    - git@github.com:microsoft/apm-sample-package.git
    - ssh://git@github.com/microsoft/apm-sample-package.git

    # Custom ports (e.g. Bitbucket Datacenter, self-hosted GitLab)
    - ssh://git@bitbucket.example.com:7999/project/repo.git
    - https://git.internal:8443/team/repo.git
    - git.internal:8443/team/repo#main        # HTTPS shorthand: accepted and written by APM

    # Virtual packages
    - ComposioHQ/awesome-claude-skills/brand-guidelines   # subdirectory
    - contoso/prompts/review.prompt.md                    # single file

    # Azure DevOps
    - dev.azure.com/org/project/_git/repo

    # Local path (development only)
    - ./packages/my-shared-skills          # relative to project root
    - ../sibling-repo/my-package           # parent directory
```

#### 4.1.2. Object Form

REQUIRED when the shorthand is ambiguous (e.g. direct nested-group repos with virtual paths). NOT required for nested-group deps that route through a registry proxy (explicit `host/artifactory/<key>/...` FQDN, or bare shorthand under `PROXY_REGISTRY_URL` + `PROXY_REGISTRY_ONLY=1`): the install-time boundary probe HEAD-walks candidate splits against the proxy and locks in the first one whose archive responds. See [Registry proxy guide](../../enterprise/registry-proxy/#nested-group-repos-gitlab-subgroups-behind-the-proxy).

| Field | Type | Required | Pattern / Constraint | Description |
|---|---|---|---|---|
| `git` | `string` | REQUIRED (remote) | HTTPS URL, SSH URL, or FQDN shorthand | Clone URL of the repository. Required for remote dependencies. |
| `path` | `string` | OPTIONAL / REQUIRED (local) | Relative path within the repo, or local filesystem path | When `git` is present: subdirectory or file (virtual package). When `git` is absent: local filesystem path (must start with `./`, `../`, `/`, or `~/`). |
| `ref` | `string` | OPTIONAL | Branch, tag, or commit SHA | Git reference to checkout. |
| `alias` | `string` | OPTIONAL | `^[a-zA-Z0-9._-]+$`; excludes exactly `.` and `..` | Names the destination directory, not the source; local `../` paths remain supported. Valid: `.safe`, `safe.`, `foo..bar`, `my-skill.v2`. [Migration](../../getting-started/coming-from/). |
| `type` | `string` | OPTIONAL (remote Git only) | `gitlab` | Treat a bespoke hostname as self-managed GitLab. |
| `allow_insecure` | `boolean` | OPTIONAL (remote Git only) | `true` or `false` | Manifest-side approval for an `http://` dependency; the install command still requires its separate insecure-host opt-in. |
| `skills` | `list<string>` | OPTIONAL | Non-empty skill names, or `["*"]` alone (`"*"` cannot be mixed with names; no globs) | Installs only the selected skills from a dependency that exposes selectable skills. `["*"]` installs every skill the package ships, including skills added in later releases. At project scope a selection deploys a Claude-format plugin's skills loose instead of as a [native plugin](../../consumer/install-plugins/#native-plugins); with `-g` it parks the plugin, and an Agent Plugin stays native. |
| `targets` | `list<string>` | OPTIONAL | Target slugs. Stable: `copilot`, `claude`, `grok-build`, `cursor`, `kiro`, `pi`, `opencode`, `gemini`, `antigravity`, `codex`, `windsurf`, `agent-skills`, `hermes`, `grok-bot`. Experimental: `grok-cloud`, `openclaw`, `copilot-cowork`, `copilot-app`. `vscode` is accepted as a deprecated alias and recorded as `copilot`. | Restricts which install targets receive this dependency's target-scoped primitives. Omitted = all active install targets. Effective reach = install targets INTERSECT this list; `agent-skills` is also accepted by the `grok-bot` target. |

Unknown object-form fields are rejected. On a Git object, `version` reports an
actionable error to use `ref` for a branch, tag, or commit; `version` belongs
to registry and marketplace dependency objects.

`targets:` on a dependency is intersected with the active install targets
(`--target`, config default, package-level `targets:`, or auto-detect).
Listing a harness the install did not select does not add it; omitting
`targets:` means the dependency reaches every active install target. An empty
list `targets: []` is rejected at parse time -- omit the key to mean
"all".

`apm_modules/` paths do not include the host, so `acme/tool` and
`gitlab.example.com/acme/tool` (or two dependencies with the same `alias:`)
would share `apm_modules/acme/tool`. Install fails before fetching and names
both declarations; remove one, or set `alias:` on one of them.
Two local paths with one directory name (`./a/review`, `./b/review`) would
share `apm_modules/_local/review` and fail the same way; set `alias:` on one.

When several manifests declare the same dependency (your `apm.yml` and one or
more parent packages), APM installs it once. Each declaration's `skills:` reach
only that declaration's `targets:`: a skill deploys to a harness only when one
declaration selects both, and a declaration that omits a field selects
everything on it. Order of declaration does not matter. `apm.lock.yaml` records
the unions as `skill_subset` and `target_subset` (canonical target names), plus `subset_pairings` when
needed. If the declarations use different `alias:` values, the shallowest
declaration wins and APM prints a warning.

```yaml
- git: my-team/review-hooks
  targets: [copilot, claude]
```

Remote dependency (git URL plus sub-path):

```yaml
- git: https://gitlab.com/acme/repo.git
  path: instructions/security
  ref: v2.0
  alias: acme-sec
```

`ref:` accepts either a literal git ref (`main`, `v2.0`, a 40-char commit SHA) or a **semver range** (`^1.2.0`, `~1.4`, `>=2.0 <3`, `1.5.x`). When `ref:` is a semver range, APM resolves it against the remote's tags at install time, matching against `v{version}`, `{name}--v{version}` and `{name}-v{version}` patterns (with `{version}` as a bare-tag fallback) and selecting the highest tag that satisfies the range. Partial versions read as the [OpenAPM range table](../../specs/openapm-v01/#731-semver-dialect-normative): `^2.0` is `>=2.0.0 <3.0.0` and `~1.4` is `>=1.4.0 <1.5.0`; `^1 || ^2` and `1.2 - 2.3` also work. A bare partial with no operator, such as `1.4`, is a literal branch or tag.

The lockfile records the original `constraint`, the `resolved_tag`, the resolved `version`, the `resolved_commit`, and a `resolved_at` timestamp so subsequent installs replay the same tag deterministically -- only `apm update` or a manifest change re-resolves. When no remote tag satisfies the range, APM surfaces `NoMatchingTagError` with the inspected patterns.

Local path dependency (development only):

```yaml
- path: ./packages/my-shared-skills
- path: ./ai/agents/xyz.agent.md
```

Local `path:` and string entries accept directory packages or one file ending
in `.agent.md`, `.instructions.md`, or `.prompt.md`. Single-file packages contain
only that file; companion assets require a directory package. Relative paths
resolve against the declaring local package, even when that lands outside
the project root (e.g. `../shared-skills`). At user scope, an entry in
`~/.apm/apm.yml` must be absolute or `~/...`. Single-file symlinks, and links
inside a package that point outside it, are rejected.

When the declaring package came from a remote repo, `path:` remains scoped to
that same repo only. The resolved path must stay inside the parent's cloned repo
root; APM expands it to the same remote host/repo and fetches it at the commit
the parent package resolved at, so the lockfile pins each such file to its
parent's commit. Absolute paths, paths that escape the repo root, and cross-repo
local paths are rejected.

Monorepo sibling reference (`git: parent`):

```yaml
# In agents/pkg-a/apm.yml inside org/monorepo
- git: parent
  path: skills/shared
```

The literal sentinel `git: parent` is valid only inside a transitively resolved package whose clone coordinates are known to the resolver. APM expands `parent` to the consumer's `host`, `repo_url`, and resolved `ref`, with `virtual_path` set from `path`. The lockfile records the **expanded** coordinates: `parent` MUST NOT appear as durable identity (`repo_url` / `source`). `path` is REQUIRED for `git: parent` and is normalised to a single relative path; absolute paths and `..` traversal are refused. Only `git`, `path`, `ref`, and `alias` are accepted on this form. When `ref` is omitted the parent's resolved ref is inherited.

For before/after manifests and a feature-branch review workflow, see
[Make sibling dependencies follow the review branch](../../producer/publish-to-a-marketplace/#choose-a-repository-shape).

Marketplace dependency (resolved at install time):

```yaml
- name: sec-check
  marketplace: acme-plugins

- name: secrets-vault
  marketplace: acme-plugins
  version: "~2.1.0"
```

| Field | Type | Required | Pattern / Constraint | Description |
|---|---|---|---|---|
| `name` | `string` | REQUIRED | `^[a-zA-Z0-9._-]+$` | Plugin identifier within the marketplace. |
| `marketplace` | `string` | REQUIRED | `^[a-zA-Z0-9._-]+$` | Registered marketplace name. |
| `version` | `string` | OPTIONAL | Semver range or exact version (e.g. `~2.1.0`, `^2.0`, `>=1.4`, `2.1.0`) | Version constraint resolved against git tags on the marketplace repository. When omitted the marketplace entry's default ref is used. A value that looks like a range but does not parse, or a bare partial such as `1.4` (write `=1.4.0`, `~1.4` or `^1.4`), is refused when `apm.yml` is read. |

The `marketplace` key is mutually exclusive with `git`, `path`, `registry`, and `id`; combining them raises a parse error. Unknown keys in a marketplace entry are rejected. During dependency resolution the resolver calls `resolve_marketplace_plugin()`. A plugin entry that declares `registry` plus a semver `version` becomes a registry-sourced dependency using its declared owner/repo repository identity; `apm install plugin@catalog` writes it to `apm.yml` in registry form (`id`, `registry`, `version`), and its lock row replays from the exact `version`, `resolved_url` and `resolved_hash`, with no commit. Other entries become concrete Git coordinates (owner/repo, ref, and optional virtual path).

When `version` is a semver range or bare version number (for example
`~2.1.0`, `^2.0`, or `2.1.0`), the resolver uses the plugin source's
`tag_pattern`. `apm pack` emits that effective pattern from the package's
`tag_pattern` override, then `marketplace.build.tagPattern`. The Copilot CLI
catalog (`.github/plugin/marketplace.json`) has no `tag_pattern` key, so `apm pack`
writes the resolved plugin `version` next to the rendered source `ref`. The
resolver then derives the pattern from them (`ref: review-v1.0.0` with
`version: 1.0.0` gives `review-v{version}`). A source with no `tag_pattern` falls
back to the legacy `{name}--v{version}` consumer convention when its `ref` is a
branch (contains `/`) or a commit SHA, or does not end with the plugin `version` as
a whole version (for example `review--v1.0.0-rc.1` for `1.0.0`), so a tag pattern
with text after `{version}` is not recovered from a Copilot catalog. A pattern must contain exactly one
`{version}` placeholder; `{name}` is optional. Unsupported or malformed
patterns, and ranges or bare versions with no matching tags, fail without
falling back to a raw ref. Pre-release versions are excluded from range resolution; target them
explicitly as raw git refs. Raw refs such as `v2.0.0`, `main`, or a commit SHA
bypass tag resolution.

`source.tag_pattern` is validated while the catalog is loaded. One malformed
pattern makes `apm marketplace add` or `apm marketplace update` reject the
entire marketplace, so consumers never resolve against a partially accepted
catalog.

Resolution failures stop the install instead of silently skipping the dependency. The lockfile records the **resolved** coordinates and pinned commit, not the marketplace placeholder. Later installs, including `--frozen`, replay those coordinates without contacting the marketplace while `name`, `marketplace` and `version` are unchanged; `apm update` resolves again. The exception is a package whose MCP or LSP servers the lock records but which has no `apm_modules/` copy: install reads the marketplace for it, because only the marketplace holds those inline server definitions. Unresolved marketplace dependencies cannot compute install paths or serialize back to `apm.yml`.

Registry dependency (whole package or virtual sub-path):

```yaml
# Whole package via the default registry
- id: acme/toolkit
  version: ^2.0.0

# Whole package routed to a named registry
- registry: jf-skills              # OPTIONAL - defaults to the effective default registry
  id: acme/toolkit                 # REQUIRED - owner/repo identity at the registry
  version: ^2.0.0                  # REQUIRED - opaque version selector (semver when supported)

# Virtual package (sub-path inside a published package)
- registry: jf-skills
  id: acme/prompt-pack
  path: prompts/review.prompt.md   # OPTIONAL - omit to install the whole package
  version: 1.4.0
  alias: review                    # OPTIONAL

# Skill and target subset install from a registry package
- id: acme/toolkit
  registry: jf-skills
  version: ^2.0.0
  skills: [deploy, lint]           # OPTIONAL - install only named skills (same as git-longhand)
  targets: [claude]                # OPTIONAL - restrict deployment targets
```

`id:` (or `registry:`) and `git:` are mutually exclusive on the same entry. `version:` MUST be a non-empty string - opaque selectors such as `stable`, `main`, or commit pins are valid; semver ranges (`^1.2.3`) are interpreted as ranges when the registry publishes semver-tagged versions. Range selection skips pre-release versions unless the range itself names a pre-release on the same `major.minor.patch` (for example `>=1.2.0-alpha <1.3.0` admits `1.2.0-beta` but not `1.3.0-beta`); an exact `version:` such as `1.3.0-beta.1` still selects that release. When `registry:` is omitted, a default registry MUST be configured - in project `apm.yml` or via `registry.<name>.default true` in `~/.apm/config.json`; APM hard-fails otherwise.

#### 4.1.3. Virtual Packages

A dependency MAY target a subdirectory or a file within a repository rather than the whole repo. Conforming resolvers MUST classify virtual packages using the following rules, evaluated in order:

| Kind | Detection rule | Example |
|---|---|---|
| **File** | `virtual_path` ends in `.prompt.md`, `.instructions.md`, or `.agent.md` | `owner/repo/prompts/review.prompt.md` |
| **Subdirectory** | `virtual_path` does not match any file extension above | `owner/repo/skills/security` |

Classification is by extension only, never by path segment. A path like `owner/repo/collections/security` (no extension) is a **Subdirectory**: the on-disk shape (APM package with `apm.yml`, skill bundle, or plugin) is resolved at fetch time by probing for `apm.yml` first.

> **Removed (#1094):** the legacy `.collection.yml` / `.collection.yaml` virtual-package form is no longer supported. Convert any such reference to an `apm.yml` with a `dependencies:` section, then reference the resulting subdirectory as a regular subdirectory virtual package.

#### 4.1.4. Canonical Normalisation

Conforming writers MUST normalise entries to canonical form on write. `github.com` is the default host and MUST be stripped; all other hosts MUST be preserved as FQDN.

| Input | Canonical form |
|---|---|
| `https://github.com/microsoft/apm-sample-package.git` | `microsoft/apm-sample-package` |
| `git@github.com:microsoft/apm-sample-package.git` | `microsoft/apm-sample-package` |
| `gitlab.com/acme/repo` | `gitlab.com/acme/repo` |

---

### 4.2. `dependencies.mcp` -- `list<McpDependency>`

Each element MUST be one of two forms: **string** or **object**.

#### 4.2.1. String Form

A plain registry reference: `io.github.github/github-mcp-server`.

#### 4.2.2. Object Form

| Field | Type | Required | Constraint | Description |
|---|---|---|---|---|
| `name` | `string` | REQUIRED | `^[a-zA-Z0-9@_][a-zA-Z0-9._@/:=-]{0,127}$`; no `..` segments; neither the name nor the config key it is written under (a registry name `owner/server` writes under `server`) may be `__proto__`, `constructor` or `prototype` (any case) | Server identifier (registry name or custom name). |
| `transport` | `enum<string>` | Conditional | `stdio`, `sse`, `http`, `streamable-http` | Transport protocol. REQUIRED when `registry: false`. Values are MCP transport names, not URL schemes; remote variants connect over HTTPS. |
| `env` | `map<string, string>` | OPTIONAL | | Environment variable overrides. Values may contain `${VAR}` or `${env:VAR}` references; see Section 4.2.4. |
| `args` | `dict` or `list` | OPTIONAL | | Dict for overlay variable overrides (registry); list for positional args (self-defined). |
| `version` | `string` | OPTIONAL | | Pin to a specific server version. |
| `registry` | `bool` or `string` | OPTIONAL | Default: `true` (public registry) | `false` = self-defined (private) server. String = custom registry URL. |
| `package` | `enum<string>` | OPTIONAL | `npm`, `pypi`, `oci` | Package manager type hint. |
| `headers` | `map<string, string>` | OPTIONAL | | Custom HTTP headers for remote endpoints. Same variable syntax as `env`. |
| `tools` | `list<string>` | OPTIONAL | Default: `["*"]` | Restrict which tools are exposed. |
| `url` | `string` | Conditional | | Endpoint URL. REQUIRED when `registry: false` and `transport` is `http`, `sse`, or `streamable-http`. |
| `command` | `string` | Conditional | Single binary path; no embedded whitespace unless `args` is also present | Binary path. REQUIRED when `registry: false` and `transport` is `stdio`. |
| `enabled` | any JSON value | OPTIONAL | OpenCode only | Passed unchanged to OpenCode's `opencode.json` entry. When omitted, APM keeps its existing `true` default. APM does not validate the value; OpenCode interprets it. In the OpenCode 2 `mcp.servers` layout, `false` becomes `disabled: true`, `true` writes no field, and other values warn and leave the file unchanged; see [OpenCode 2 configuration](../../consumer/install-mcp-servers/#opencode-2-configuration). Other targets ignore this field. |
| `targets` | `list<string>` | OPTIONAL | Non-empty; known target names | Targets that receive this server: effective reach is the install targets intersected with this list. Omitted = every install target. No overlap = skipped with a warning. Never written to native config. A `--target` install keeps the server in other targets it lists; an untargeted server follows `--target`. Dropping a target from this list, or from the manifest `targets:`, removes the server there on the next install. In project scope `claude` and `copilot` share `.mcp.json`, so naming either one makes the server visible to both. |

Any additional keys not listed above are preserved as **extra passthrough fields** and round-tripped verbatim into the generated target manifests. This allows harness-specific configuration (e.g. Claude Code's `oauth` block for remote-MCP OAuth client config) to be declared in `apm.yml` and appear in the generated config without modification. A warning is emitted at parse time naming each non-standard key.

Two guardrails apply:

- **Reserved keys are rejected.** A passthrough key whose name collides with a modeled field above -- `name`, `transport`/`type`, `command`, `url`, `headers`, `env`, `args`, `tools`, `version`, `registry`, `package`, `enabled`, `targets` -- or with an adapter-owned field (`http_headers`, `env_http_headers`, `bearer_token_env_var`, `environment`, `id`, `httpUrl`, `serverUrl`) is dropped with a warning. This prevents a passthrough value from shadowing or redirecting a modeled field. Extra keys also never overwrite a value the target adapter set itself. The top-level `enabled` field is the OpenCode-only exception: it is forwarded only to OpenCode, and an `extra.enabled` value remains reserved.
- **Extra keys broadcast to every target.** Passthrough keys are written uniformly into the generated config for **all** installed harnesses, not just the one that understands them. A Claude Code `oauth` block (`clientId`/`callbackPort`), for example, is emitted into every target's server entry; harnesses that do not recognise the key ignore it. Per-harness scoping is tracked as a future enhancement (see issue #1806).

> A future release may require passthrough keys to be nested under an explicit `extra:` block and stop auto-capturing bare top-level keys (fail-closed), via a deprecation path. See issue #1806.

#### 4.2.3. Validation Rules for Self-Defined Servers

When `registry` is `false`, the following constraints apply:

1. `transport` MUST be present.
2. If `transport` is `stdio`, `command` MUST be present.
3. If `transport` is `http`, `sse`, or `streamable-http`, `url` MUST be present.
4. If `transport` is `stdio`, `command` MUST be a single binary path with no embedded whitespace. APM does not split `command` on whitespace; use `args` for additional arguments. A path that legitimately contains spaces (e.g. `/opt/My App/server`) is allowed when `args` is also provided (including an explicit empty list `args: []`), signaling the author has taken responsibility for the shape.

```yaml
dependencies:
  mcp:
    # Registry reference (string)
    - io.github.github/github-mcp-server

    # Registry with overlays (object)
    - name: io.github.github/github-mcp-server
      tools: ["repos", "issues"]
      env:
        GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}

    # Self-defined server (object, registry: false)
    - name: my-private-server
      registry: false
      transport: stdio
      command: ./bin/my-server
      args: ["--port", "3000"]
      env:
        API_KEY: ${{ secrets.KEY }}

    # Self-defined remote server with harness-specific extra keys
    - name: slack
      registry: false
      transport: http
      url: https://mcp.slack.com/mcp
      oauth:
        clientId: "<pre-registered-client-id>"
        callbackPort: 3118
```

#### 4.2.4. Variable References in `headers` and `env`

Values in `headers` and `env` may contain three placeholder syntaxes. APM resolves them per-target so secrets stay out of generated config files where possible.

For recognized GitHub MCP servers, automatic authentication follows the
same target capability: runtime-capable targets write a native reference
to the selected token environment variable, while literal-only targets
retain their existing automatic-token behavior. A manifest-supplied nonempty
string `Authorization` value takes precedence over automatic authentication.
See [Token injection: GitHub MCP server](../../consumer/install-mcp-servers/#token-injection-github-mcp-server)
for the selection order and guidance for repairing existing generated
configurations.

| Syntax | Source | JetBrains Copilot | Copilot / Kiro | Codex / Gemini | Cursor |
|---|---|---|---|---|---|
| `${VAR}` | host environment | Translated to `${env:VAR}` | Native; passed through verbatim | Gemini: kept as `${VAR}`. Codex `env`: forwarded by name when written as `KEY: ${KEY}`. Codex `headers`: see note below | Translated to `${env:VAR}`; resolved by Cursor at runtime |
| `${env:VAR}` | host environment | Native; passed through verbatim | Translated to `${VAR}` | Gemini: translated to `${VAR}`. Codex `env`: as `${VAR}`. Codex `headers`: see note below | Native; passed through verbatim and resolved at runtime |
| `${input:<id>}` | user prompt | Not supported; use `${VAR}` or `${env:VAR}` instead | Not supported; use `${VAR}` or `${env:VAR}` instead | Not supported; use `${VAR}` or `${env:VAR}` instead | Not supported; use `${VAR}` or `${env:VAR}` instead |
| `<VAR>` | -- | Removed in v1.0.0: install fails and names the server, field and `${VAR}` fix | same | same | same |

- **JetBrains Copilot** has native `${env:VAR}` interpolation in `mcp.json`; APM normalizes `${VAR}` to `${env:VAR}`.
- **Copilot (project `.mcp.json` and user `mcp-config.json`) and Kiro** have native `${VAR}` interpolation in their MCP config files; APM normalizes `${env:VAR}` to `${VAR}`.
- **Gemini** expands `$VAR` and `${VAR}` in every settings string value when it loads them, so APM writes `${VAR}` (normalizing `${env:VAR}`) and never writes a referenced value. Static values stay as authored, except a registry server's `env:` values (see **Registry-backed servers** below).
- **Codex** has no interpolation: it forwards a variable from the launching environment when its name is listed in `env_vars`. APM writes an `env` entry authored as `KEY: ${KEY}` (or `${env:KEY}`) as `env_vars = ["KEY"]` at project and user scope. Any other `env` reference (another variable's name, or a reference inside text) cannot be forwarded, so the server is skipped for Codex with a warning naming the keys; APM does not write resolved values. Static values stay as authored.
- **Claude Code** expands `${VAR}` and `${VAR:-default}` in `command`, `args`, `env`, `url` and `headers` of the project-scoped `.mcp.json` when it starts a server. An unset variable without a default stays as literal text, and `claude mcp list` warns about it. At project scope APM keeps these references, normalizing `${env:VAR}` to `${VAR}`, keeps static values as authored (except a registry server's `env:` values, see **Registry-backed servers** below), and never writes referenced values into `.mcp.json` or `apm.lock.yaml`. Reinstall replaces values an earlier APM release expanded into `.mcp.json` when APM can confirm it wrote them; otherwise the entry is kept and install names the affected fields. User-scope installs (`-g`, `~/.claude.json`) write the same references; the next `apm install -g` rewrites entries an earlier release wrote with resolved values and keeps keys you added by hand. Set each variable in the environment Claude Code starts in. See [MCP variable compatibility](../mcp-variable-compatibility/) for every harness.
- **Cursor** resolves `${env:VAR}` references at runtime. APM translates `${VAR}` into that native form in `env`, `args`, and `headers`, so referenced values are not written into the project-local Cursor config. This normalization does not cover `command` or `url`; their existing behavior is unchanged.
- **Codex `headers` are the exception.** Codex does read a remote server's headers from the environment, through dedicated fields rather than from inside `http_headers`, which it documents as static values. APM writes `Authorization: "Bearer ${VAR}"` as `bearer_token_env_var` and a value that is exactly `${VAR}` as `env_http_headers`; Codex resolves both at server start, so no token is written to `config.toml`. A value Codex cannot express that way -- literal text around the reference, or a shell-style default such as `${VAR:-}` -- is skipped with a warning instead of being written as static text.
- **OpenCode** translates `${VAR}` and `${env:VAR}` to native `{env:VAR}` in remote `headers`, local `environment` (manifest `env`), and command arguments. Already-native references, authored static values, command executables, and URLs stay unchanged. Registry `env` overlays preserve authored values only for declared, emitted keys. Export referenced variables when launching OpenCode: APM writes references, not their resolved values. Keep secrets out of authored static values. See [OpenCode config substitution](https://opencode.ai/docs/config/#env-vars).
- **`<VAR>` was removed in v1.0.0.** In your own `apm.yml` it fails the install before anything is written; write `${VAR}` instead. A dependency's server that still uses it is held back with one warning, and the rest of the install proceeds. Values an MCP registry returns are unchanged.
- **Registry-backed servers** - APM auto-generates input prompts from registry metadata only for required variables. Optional variables do not generate prompts or runtime config entries when no value is available. APM reads the registry's `isRequired` marker, then `is_required`, then `required`; when they disagree, `isRequired` decides and install prints one warning for the server. If a user has already edited an optional value in runtime config, reinstall preserves that value rather than overwriting it. An `env:` value you set in `apm.yml` for a registry server is written as authored only by OpenCode, in its `environment` block; for a Docker package OpenCode writes a `{env:VAR}` reference in the `-e` argument instead. Codex, Hermes Agent and Windsurf write the `apm.yml` value as the override install collects for the server, and so does Antigravity at user scope; at project scope Antigravity skips the server. Claude Code, Copilot, Cursor, Gemini, JetBrains Copilot, Kiro and Pi write a reference that resolves at runtime, in `env` or a Docker package's `-e` argument (Pi skips a Docker package instead). For these targets, and for an OpenCode Docker package, export the variable before starting the harness. When it is not set, the Claude Code and Copilot install warning about variables resolved at runtime says the `apm.yml` value was not written. VS Code (`--target vscode`) writes what Copilot writes: a `${VAR}` reference in `.mcp.json`, resolved at runtime, with the same warning. Writing the authored value for every target is tracked in #7206.

APM does not evaluate GitHub Actions templates (`${{ ... }}`). Codex skips remote headers containing them with a warning.

**Existing Codex configurations:** An unchanged `apm install` preserves an already-configured server, including literal placeholders written by older APM versions. For an APM-managed server, switch its header declaration between the equivalent `${VAR}` and `${env:VAR}` spellings, then rerun the original install command with the same scope and targets. This intentional declaration change reapplies the affected server; review and back up any manual edits to that entry first. Unrelated servers and settings are preserved.

```yaml
dependencies:
  mcp:
    - name: my-server
      registry: false
      transport: http
      url: https://my-server.example.com/mcp/
      headers:
        Authorization: "Bearer ${MY_SECRET_TOKEN}"      # bare env-var
        X-Tenant: "${env:TENANT_ID}"                    # env-prefixed
```

---

### 4.3. `dependencies.lsp` -- `list<LspDependency>`

LSP (Language Server Protocol) server dependencies give supported runtimes real-time code intelligence -- diagnostics, go-to-definition, and type information. APM currently writes LSP config for Claude Code, GitHub Copilot CLI and OpenCode while keeping this manifest schema runtime-neutral.

Each element MUST be one of two forms: **string** or **object**.

#### 4.3.1. String Form

A plain server name reference: `gopls`. String-form entries carry only a name and are resolved from transitive packages or plugin `.lsp.json` files. They bypass strict validation (no `command` or `extensionToLanguage` required).

#### 4.3.2. Object Form

| Field | Type | Required | Constraint | Description |
|---|---|---|---|---|
| `name` | `string` | REQUIRED | `^[a-zA-Z0-9@_][a-zA-Z0-9._@/:=-]{0,127}$`; no `..` segments; not `__proto__`, `constructor` or `prototype` (any case) | Server identifier. |
| `command` | `string` | REQUIRED | No `..` path segments | Binary to execute (must be on `$PATH` or a relative path). |
| `extensionToLanguage` | `map<string, string>` | REQUIRED | Non-empty dict | Maps file extensions to LSP language identifiers (e.g. `".go": "go"`). |
| `args` | `list<string>` | OPTIONAL | | Command-line arguments for the server. |
| `transport` | `enum<string>` | OPTIONAL | `stdio`, `socket` | Communication transport. Defaults to `stdio`. |
| `env` | `map<string, string>` | OPTIONAL | | Environment variables set when starting the server. |
| `initializationOptions` | `any` | OPTIONAL | | Options passed to the server during LSP initialization. |
| `settings` | `any` | OPTIONAL | | Settings passed via `workspace/didChangeConfiguration`. |
| `workspaceFolder` | `string` | OPTIONAL | | Workspace folder path for the server. |
| `startupTimeout` | `int` | OPTIONAL | | Max time (ms) to wait for server startup. |
| `shutdownTimeout` | `int` | OPTIONAL | | Max time (ms) to wait for graceful shutdown. |
| `restartOnCrash` | `bool` | OPTIONAL | | Whether to automatically restart on crash. |
| `maxRestarts` | `int` | OPTIONAL | | Maximum restart attempts before giving up. |

Both `command` and `extensionToLanguage` are REQUIRED in the object form. A missing or empty value for either is a validation error.

#### 4.3.3. Validation Rules

1. `name` MUST match the pattern above and MUST NOT contain `..` path segments.
2. `command` MUST be a string and MUST NOT contain `..` path traversal.
3. `transport`, when present, MUST be `stdio` or `socket`.
4. `extensionToLanguage` MUST be a non-empty dict mapping string keys to string values.

Manifest keys use camelCase (`extensionToLanguage`, `initializationOptions`, `workspaceFolder`, `startupTimeout`, `shutdownTimeout`, `restartOnCrash`, `maxRestarts`). Snake_case aliases are accepted on input for ergonomics but camelCase is canonical.

```yaml
dependencies:
  lsp:
    # String form
    - gopls

    # Object form
    - name: pyright
      command: pyright-langserver
      args: ["--stdio"]
      extensionToLanguage:
        ".py": python
        ".pyi": python
      transport: stdio
      env:
        PYTHONPATH: "./src"
      startupTimeout: 10000

    - name: rust-analyzer
      command: rust-analyzer
      extensionToLanguage:
        ".rs": rust
      restartOnCrash: true
      maxRestarts: 3
```

#### 4.3.4. What Gets Written

`apm install` writes LSP server configs to detected runtime targets. Claude
Code uses the `lspServers` section in
`.claude/skills/apm-lsp/.claude-plugin/plugin.json` at project scope or
`~/.claude/skills/apm-lsp/.claude-plugin/plugin.json` at user scope. GitHub Copilot CLI uses `.github/lsp.json` at
project scope or `~/.copilot/lsp-config.json` at user scope. OpenCode uses the
`lsp` key of `opencode.json` or `~/.config/opencode/opencode.json`; it skips
`socket` servers and does not write `startupTimeout`, `shutdownTimeout`,
`restartOnCrash`, `maxRestarts`, `workspaceFolder` or `settings` (see
[OpenCode limitations](../../consumer/install-mcp-servers/#lsp-servers)).
See [Install LSP servers](../../consumer/install-mcp-servers/#lsp-servers) for output formats
and lifecycle details.

---

## 5. devDependencies

| | |
|---|---|
| **Type** | `object` |
| **Required** | OPTIONAL |
| **Known keys** | `apm`, `mcp`, `lsp` |

Development-only dependencies installed locally but excluded from plugin bundles produced by [`apm pack`](../cli/pack/) (plugin format is the default). Uses the same structure as [`dependencies`](#4-dependencies).

```yaml
devDependencies:
  apm:
    - owner/test-helpers
    - owner/lint-rules#v2.0.0
```

Created automatically by [`apm plugin init`](../cli/plugin/). Use [`apm install --dev`](../cli/install/) to add packages:

```bash
apm install --dev owner/test-helpers
```

Once this section contains an APM or MCP dependency, the root `apm.yml`
becomes eligible and direct installs select the APM package layout over a
co-located `plugin.json`. Keep the section empty when direct installs should
select the plugin layout.

Plain `apm install` (no flag) deploys both `dependencies` and
`devDependencies`. There is no `--omit=dev` flag today; the dev/prod separation
kicks in at `apm pack` (plugin format, the default). The local-content scanner
uses `.apm/` when present, otherwise supported plugin-native root directories;
it does not consult the devDep marker. To keep maintainer-only primitives out
of shipped artifacts, author them outside the selected source layout and
reference them via a local-path devDependency. See [Dev-only
Primitives](../../producer/test-packages/#keep-maintainer-dependencies-out-of-your-release).

Local-path devDependency example:

```yaml
devDependencies:
  apm:
    - path: ./dev/skills/release-checklist
```

---

## 6. Compilation

The `compilation` key is OPTIONAL. It controls [`apm compile`](../cli/compile/) behaviour. All fields have sensible defaults; omitting the entire section is valid.

| Field | Type | Default | Constraint | Description |
|---|---|---|---|---|
| `target` | `enum<string>` | unset | Same values as Section 3.6 | **Deprecated and ignored.** `apm compile` always uses the targets resolved from `--target`, `targets:` (Section 3.6), or auto-detection. APM warns when the project or user manifest sets it; remove it. A future release will reject it. |
| `strategy` | `enum<string>` | `distributed` | `distributed`, `single-file` | `distributed` generates per-directory target files (e.g. `AGENTS.md`, `CLAUDE.md`). `single-file` generates one monolithic file at `output`. |
| `single_file` | `bool` | `false` | | Legacy alias. When `true`, overrides `strategy` to `single-file`. |
| `output` | `string` | `AGENTS.md` | File path | Custom output path for the compiled file. |
| `chatmode` | `string` | unset | | Chatmode filter for compilation. |
| `resolve_links` | `bool` | `true` | | Resolve relative Markdown links in primitives. |
| `source_attribution` | `bool` | `false` | | Include the cosmetic compile annotations -- source-file origin comments, the APM version comment, and the generated-by footer -- in compiled output (opt-in). Applies to every compile target, including `AGENTS.md` targets. |
| `exclude` | `list<string>` or `string` | `[]` | Glob patterns | Directories to skip during compilation (e.g. `apm_modules/**`). |
| `placement` | `object` | unset | | Placement tuning. See Section 6.1. |
| `agents_md` | `object` | unset | | AGENTS.md output tuning. See Section 6.2. |

### 6.1. `compilation.placement`

| Field | Type | Default | Description |
|---|---|---|---|
| `min_instructions_per_file` | `int` | `1` | Minimum instruction count to warrant a separate `AGENTS.md` file. |

```yaml
compilation:
  strategy: distributed
  source_attribution: true
  exclude:
    - "apm_modules/**"
    - "tmp/**"
  placement:
    min_instructions_per_file: 1
```

### 6.2. `compilation.agents_md`

Controls how `apm compile` writes `AGENTS.md` output files. All fields are OPTIONAL; omitting the entire sub-object keeps full-file replacement for APM-generated files. An unmarked `AGENTS.md`, at the project root or in a distributed subdirectory, is retained with a warning. Use `managed_section` mode to update an APM-owned block inside that hand-authored file. In distributed compile mode, managed-section behavior applies to every generated `AGENTS.md` outside nested Git repositories.

| Field | Type | Default | Constraint | Description |
|---|---|---|---|---|
| `mode` | `enum<string>` | `full` | `full`, `managed_section` | `full` replaces the entire APM-generated file on every compile but retains unmarked project-root files. `managed_section` replaces only the block between `start_marker` and `end_marker`, leaving surrounding content untouched. New distributed placements are created with a managed block for later recompiles. |
| `start_marker` | `string` | `<!-- apm:start -->` | Non-empty, distinct from `end_marker` | Opening HTML comment that delimits the APM-managed block. Required in the output file when `mode: managed_section`. |
| `end_marker` | `string` | `<!-- apm:end -->` | Non-empty, distinct from `start_marker` | Closing HTML comment that delimits the APM-managed block. Required in the output file when `mode: managed_section`. |

Both markers must appear **exactly once** in every existing managed target file; a missing or duplicate marker raises `ManagedSectionError` rather than silently overwriting content. Compile excludes primitives and distributed placements in a nested Git repository (a `.git` directory or gitfile), including descendants of that repository. Use `apm compile --dry-run` to preview the same eligible placement set before writing files.

See [`apm compile`](../cli/compile/#description) for how compilation treats existing context files.

```yaml
compilation:
  agents_md:
    mode: managed_section
    start_marker: "<!-- apm:start -->"
    end_marker: "<!-- apm:end -->"
```

---

## 7. Marketplace Authoring Block

The OPTIONAL `marketplace:` block declares the metadata `apm pack` needs to emit a Claude-Code-compatible plugin marketplace (`marketplace.json`). It is read by `apm marketplace` subcommands and ignored by everything else. Repositories that do not publish a marketplace omit it entirely.

The block was previously a standalone `marketplace.yml` file (still loadable for back-compat); the in-`apm.yml` form is canonical and is what [`apm marketplace init`](../cli/marketplace/) scaffolds.

### 7.1. Inheritance

Three keys are inherited from the top-level manifest unless explicitly overridden inside `marketplace:`:

| Key | Inherited from |
|---|---|
| `name` | top-level `name` |
| `description` | top-level `description` |
| `version` | top-level `version` |

Overrides exist for the rare case where the published marketplace identity differs from the package identity. Inherited values are omitted from the generated `marketplace.json` per the Claude-Code convention.

### 7.2. Block Fields

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `name` | `string` | OPTIONAL (override) | inherited | Override of top-level `name`. Normalised to kebab-case (lowercase, non-alphanumeric -> hyphen) in the compiled `marketplace.json` for Copilot App compatibility; the raw value is retained internally and, for Codex, as `interface.displayName`. |
| `description` | `string` | OPTIONAL (override) | inherited | Override of top-level `description`. |
| `version` | `string` | OPTIONAL (override) | inherited | Override of top-level `version`. Validated as semver. |
| `owner` | `Owner` | REQUIRED | -- | Marketplace publisher identity. See Section 7.3. |
| `sourceBase` | `string` | OPTIONAL | unset | HTTPS git base that relative `packages[].source` values compose onto. See Section 7.5. |
| `output` | `string` | OPTIONAL | `.claude-plugin/marketplace.json` | Shorthand for `claude.output`; the `claude` block wins when both are set. |
| `outputs` | `map` | OPTIONAL | `{claude: {}}` | Marketplace formats to emit: `claude`, `codex`, `copilot`. Each entry may set `path`. The list form (`[claude, codex]`) still parses; `apm pack` and `apm marketplace check` print a deprecation warning. See [Publish to a marketplace](../../producer/publish-to-a-marketplace/). |
| `claude` / `codex` / `copilot` | `{output: string}` | OPTIONAL | `.claude-plugin/marketplace.json` / `.agents/plugins/marketplace.json` / `.github/plugin/marketplace.json` | Per-format output path. Wins over `outputs.<name>.path`. |
| `versioning` | `{strategy: enum}` | OPTIONAL | `lockstep` | `lockstep`, `tag_pattern`, or `per_package`. See [Versioning strategies](../../producer/release-a-version/). |
| `metadata` | `object` | OPTIONAL | `{}` | Free-form metadata forwarded verbatim to `marketplace.json` (e.g. `homepage`, `support`). |
| `build` | `Build` | OPTIONAL | `tagPattern: "v{version}"` | Build configuration for resolving package refs. See Section 7.4. |
| `packages` | `list<Package>` | OPTIONAL | `[]` | Packages exposed in the marketplace. See Section 7.5. |

Unknown keys inside `marketplace:` are rejected at parse time.

### 7.3. `marketplace.owner`

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | `string` | REQUIRED | Owner display name (org or person). |
| `email` | `string` | OPTIONAL | Contact email. |
| `url` | `string` | OPTIONAL | Owner homepage. |

```yaml
marketplace:
  owner:
    name: contoso
    url:  https://github.com/contoso
    email: maintainers@contoso.example
```

### 7.4. `marketplace.build`

| Field | Type | Default | Description |
|---|---|---|---|
| `tagPattern` | `string` | `v{version}` | Pattern used to construct git tags for packages. MUST contain exactly one `{version}`; `{name}` is optional. Per-package overrides live on `packages[].tag_pattern`. |

### 7.5. `marketplace.packages`

Each entry MUST be a mapping. Unknown keys are rejected.

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | `string` | REQUIRED | Package identifier as it appears in the marketplace. |
| `source` | `string` | REQUIRED | One of: `<owner>/<repo>` (remote on the default host), `<host.tld>/<owner>/<repo>` (remote on a non-default host such as GitHub Enterprise or self-hosted GitLab -- shorthand), `https://<host.tld>/<path>/<to>/<repo>[.git]` (full URL form with two or more repository path segments on any supported host, including `github.com`; a trailing `.git` is stripped), `./<path>` (local), or a relative path when `marketplace.sourceBase` is set. Must match the source pattern; path traversal (`..`) is refused, and URL forms with userinfo (`user@host`), ports, query strings, or non-`https` schemes are rejected. |
| `subdir` | `string` | OPTIONAL | Subdirectory inside the source repo. Path-traversal-validated. Ignored for local sources. |
| `version` | `string` | Conditional | Semver range (e.g. `^1.0.0`, `~2.1.0`, `>=3.0`). Stored as a string; resolution happens at pack time. REQUIRED for remote packages unless `ref` is given; when omitted in that case, the displayed version can fall back to the package's own `apm.yml` (see note below). |
| `ref` | `string` | Conditional | Explicit git ref (SHA, tag, or branch). Overrides `version` range when both are present. REQUIRED for remote packages unless `version` is given. |
| `tag_pattern` | `string` | OPTIONAL | Per-package override of `build.tagPattern`. Same placeholder rule. |
| `include_prerelease` | `bool` | `false` | Whether semver pre-release tags are eligible for resolution. |
| `description` | `string` | OPTIONAL | Pass-through to `marketplace.json`; falls back to the package's own `apm.yml` when omitted (see note below). |
| `homepage` | `string` | OPTIONAL | Pass-through to `marketplace.json`. |
| `tags` | `list<string>` | OPTIONAL | Pass-through to `marketplace.json`. Limited to 50 tags, 100 chars each. |
| `keywords` | `list<string>` | OPTIONAL | Alias merged into `tags` (deduplicated). |
| `author` | `string` or `object` | OPTIONAL | Either a non-empty string (treated as `name`) or an object with `name` (REQUIRED), `email`, `url`. |
| `license` | `string` | OPTIONAL | Pass-through (SPDX identifier). |
| `repository` | `string` | OPTIONAL | Pass-through. |
| `category` | `string` | Conditional | Pass-through to `marketplace.json` for both the Claude and Codex outputs when set. REQUIRED when `marketplace.outputs` includes `codex`. |

Remote packages MUST declare at least one of `version` or `ref`. Local packages (sources beginning with `./`) skip git resolution and have no version requirement.

When `description` is omitted, or when a remote entry has no displayable `version`, `apm pack` reads the matching field from the referenced package's own `apm.yml` and uses it in the generated `marketplace.json`. Remote GitHub-class packages (`github.com`, GHES, or authenticated GHE Cloud) are fetched over HTTPS (skipped under `--offline` and for other hosts); local packages are read from disk under the project root. A `description` or display `version` set on the `packages[]` entry still wins. `apm pack` also copies a [`displayName`](#316-displayname) set in that `apm.yml` into the package's Claude `marketplace.json` entry; a remote entry that sets both `description` and a display `version` is not fetched, so it carries none. For remote packages, semver ranges such as `^1.0.0` are used for resolution, not emitted as the displayed version, so the package `apm.yml` version is emitted when available.

The first three `source` forms target a remote git host. The second names a non-default host (e.g. GitHub Enterprise or self-hosted GitLab) as a shorthand; the third is a full HTTPS URL on any supported host, including `github.com`, with an optional `.git` suffix normalized away. Path traversal (`..`) in local paths, userinfo (`user@host`), ports, query strings, and non-`https` URL schemes are rejected at parse time.

When `sourceBase` is set, relative package sources compose onto that base. For example, `sourceBase: https://gitlab.corp.example.com/platform/agent-marketplace` plus `source: review` emits `https://gitlab.corp.example.com/platform/agent-marketplace/review`. This includes two-segment `owner/repo` values and deeper relative paths; only host-prefixed sources, full HTTPS URLs, and local `./` sources are overrides that ignore `sourceBase`. Without `sourceBase`, existing `owner/repo` behavior is unchanged and single-segment relative sources are rejected.

`sourceBase` works with any supported host. An Azure DevOps base such as `sourceBase: https://dev.azure.com/contoso/platform/_git` plus `source: agent-skills` emits `https://dev.azure.com/contoso/platform/_git/agent-skills`; the `dev.azure.com` host is preserved through to the consumer, which resolves it as an Azure DevOps dependency rather than rewriting it onto the default host.

A relative `source` may use arbitrary path depth. A value whose leading segments form a host-prefixed shape (`<host.tld>/<owner>/<repo>`) or a full `https://` URL is always treated as a per-entry override and ignores `sourceBase`. A value that looks like it is trying to name a host (a dotted, FQDN-like first segment) but does **not** form a valid override shape is rejected at parse time rather than silently composed onto the base -- this avoids a confused-deputy footgun. To target a different host, use an explicit host-prefixed override or a full `https://` URL instead of a relative source.

`sourceBase` must start with `https://`, use a FQDN host, include at least one path segment, and omit userinfo, ports, query strings, fragments, and a trailing `.git`. Path segments may percent-encode UTF-8 bytes, such as `My%20Projects`. Empty, `.`, `..`, malformed escapes, encoded separators, and recursive encodings are refused. Full HTTPS `packages[].source` paths follow the same safe percent-encoding rules. APM keeps the encoded URL in generated output while using decoded ADO coordinates for repository and authentication lookup.

Non-default hosts -- GitHub Enterprise, self-hosted GitLab, and Azure DevOps
-- authenticate via the standard APM token chain -- see the
[authentication guide](../../getting-started/authentication/) for the
per-host-class lookup order. A token resolved for one host class is never
forwarded to another. `ADO_APM_PAT`, for example, is offered only to Azure
DevOps Services and to Azure DevOps Server hosts explicitly trusted through
`ADO_HOST` or `APM_ADO_HOSTS`.

### 7.6. Complete Marketplace Block

```yaml
marketplace:
  # name, description, version inherit from top-level apm.yml
  owner:
    name: contoso
    url:  https://github.com/contoso

  # Optional: packages can name repos relative to this git base.
  sourceBase: https://gitlab.corp.example.com/platform/agent-marketplace

  output: .claude-plugin/marketplace.json

  metadata:
    homepage: https://contoso.example/marketplace

  build:
    tagPattern: "v{version}"

  packages:
    - name: code-review
      source: code-review                    # resolves under sourceBase
      version: "^1.0.0"
      description: AI code-review skills
      tags: [review, quality]

    - name: pinned-helper
      source: contoso/pinned-helper          # also resolves under sourceBase
      ref: main                              # explicit ref overrides version
      tag_pattern: "pinned-helper-v{version}"

    - name: local-tool                       # local-path package
      source: ./packages/local-tool
      description: Vendored tool

    - name: enterprise-agents                # GHE shorthand
      source: ghe.corp.example.com/platform/agents
      version: "^0.3.0"

    - name: gitlab-helper                    # full URL form
      source: https://gitlab.corp.example.com/team/helper.git
      ref: v1.2.0
```

The legacy standalone `marketplace.yml` (top-level keys, no `marketplace:` wrapper) is still loadable but deprecated; new repositories SHOULD use the in-`apm.yml` form scaffolded by `apm marketplace init`.

---

## 8. Lockfile (`apm.lock.yaml`)

After successful dependency resolution, a conforming resolver MUST write a lockfile capturing the exact resolved state. The lockfile MUST be a YAML file named `apm.lock.yaml` at the project root and SHOULD be committed to version control.

The full lockfile schema is specified in the [Lockfile specification](../lockfile-spec/). At a minimum, every resolver MUST record `lockfile_version`, `dependencies[].repo_url`, `dependencies[].resolved_commit`, and `dependencies[].deployed_files` so subsequent installs are reproducible and `apm uninstall` can remove every placed file.

Resolver behaviour:

1. **First install** -- Resolve all dependencies, write `apm.lock.yaml`.
2. **Subsequent installs** -- Read `apm.lock.yaml`, use locked commit SHAs. A resolver SHOULD skip download when the local checkout already matches.
3. **`apm update`** (or the deprecated `apm install --update`) -- Re-resolve from `apm.yml`, overwrite the lockfile.

---

## 9. Integrator Contract

Any runtime adopting this format (e.g. GitHub Agentic Workflows, CI systems, IDEs) MUST implement these steps:

1. **Parse** -- Read `apm.yml` as YAML. Validate the two REQUIRED fields (`name`, `version`) and the `dependencies` object shape.
2. **Resolve `dependencies.apm`** -- For each entry, clone or fetch the git repo (respecting `ref`), locate the `.apm/` directory (or virtual path), and extract primitives.
3. **Resolve `dependencies.mcp`** -- For each entry, resolve from the MCP registry or validate self-defined transport config per Section 4.2.3.
4. **Transitive resolution** -- Resolved packages MAY contain their own `apm.yml` with further dependencies, forming a dependency tree. Resolvers MUST resolve transitively. Conflicts are merged at instruction level (by `applyTo` pattern), not file level.
5. **Write lockfile** -- Record exact commit SHAs and deployed file paths in `apm.lock.yaml` per Section 8 and the [Lockfile specification](../lockfile-spec/).

---

## Appendix A. Complete Example

```yaml
name: my-project
version: 1.0.0
description: AI-native web application
author: Contoso
license: MIT
targets: [claude, copilot]
type: hybrid
includes: auto

scripts:
  start:  "copilot -p 'README.prompt.md'"
  review: "copilot -p 'code-review.prompt.md'"
  impl:   "copilot -p 'implement-feature.prompt.md'"

dependencies:
  apm:
    - microsoft/apm-sample-package#v1.0.0
    - gitlab.com/acme/coding-standards#main
    - git: https://gitlab.com/acme/repo.git
      path: instructions/security
      ref: v2.0
  mcp:
    - io.github.github/github-mcp-server
    - name: my-private-server
      registry: false
      transport: stdio
      command: ./bin/my-server
      env:
        API_KEY: ${{ secrets.KEY }}
  lsp:
    - name: pyright
      command: pyright-langserver
      args: ["--stdio"]
      extensionToLanguage:
        ".py": python
        ".pyi": python

devDependencies:
  apm:
    - owner/test-helpers

compilation:
  strategy: distributed
  exclude:
    - "apm_modules/**"
  placement:
    min_instructions_per_file: 1

policy:
  fetch_failure_default: warn

marketplace:
  owner:
    name: contoso
    url:  https://github.com/contoso
  packages:
    - name: code-review
      source: contoso/code-review
      version: "^1.0.0"
      tags: [review, quality]
```

---

## Appendix B. Revision History

| Version | Date | Changes |
|---|---|---|
| 0.1 | 2026-03-06 | Initial Working Draft. |
| 0.2 | 2026-05-10 | Added Section 7 (Marketplace authoring block). Documented `scripts.start` as the default `apm run` entry point. Cross-links updated to reference CLI paths. ASCII-only enforcement. |
| 0.3 | 2026-05-20 | Added Section 4.3 (`dependencies.lsp`). LSP servers as a third dependency kind. Updated document structure, devDependencies known keys, and Appendix A. |
| 0.4 | 2026-06-11 | Added `marketplace.sourceBase` and Section 7.5 source composition semantics. |
