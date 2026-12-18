---
title: apm-policy.yml schema
description: Canonical field reference for apm-policy.yml -- the file org admins publish to govern apm install, apm audit --ci, and related commands.
sidebar:
  order: 5
---

> **Contract:** this page states the `apm-policy.yml` format that APM 1.x keeps stable; see [Compatibility guarantees](../compatibility-guarantees/).

The `apm-policy.yml` schema. One file per org or repo. Loaded by `apm install`, `apm audit --ci`, `apm policy status`, and the install preflight before any package is written to disk.

For the workflow (where to put the file, how to roll it out), see [Govern with apm-policy.yml](../../enterprise/apm-policy/). For CLI usage of `apm policy status`, see [apm policy](../cli/policy/). For the wider governance picture (rulesets, registry proxy, CI gating), see [Governance deep-dive](../../enterprise/security/).

## What apm-policy.yml governs

`apm-policy.yml` is the **install policy** for agent primitives. In plain terms it decides:

- **Which sources are trusted** -- which dependencies and MCP servers `apm install` will accept (the `allow` / `deny` / `registry_source` rules).
- **Which versions install** -- whether refs must be pinned to bounded constraints, and how version conflicts on required packages resolve.
- **What the lockfile records and verifies** -- which artifacts the lockfile records, and what the install-time audit pass checks over them once written.

`apm install` enforces the dependency and MCP source rules, `dependencies.max_depth`, `manifest.scripts` and `unmanaged_files.action: deny` during install; `manifest.scripts` and `unmanaged_files` are judged the same way for a dependency install, `--mcp` and a local bundle (`enforcement: warn` warns, `--dry-run` previews each verdict without writing); `apm audit --ci` evaluates every rule on this page. Together they govern what gets installed -- not what a running agent is later allowed to do.

## What apm-policy.yml does NOT govern

`apm-policy.yml` is not a runtime permission system. It does not control:

- **Runtime permissions** -- what an agent may read, write, or call once it is running.
- **Sandboxing** -- process isolation or resource limits for a running agent.
- **Agent behavior** -- what a running agent actually does with the primitives it was given.
- **Marketplace enablement** -- which tools or extensions a harness exposes to the agent.

Those controls are owned by the **agent harness** that runs your agents, not by APM. APM stops at install: it decides what reaches disk, and the harness decides what runs.

## File location

Discovery order, in priority:

1. Explicit policy source. `apm audit --ci --policy <ref>` replaces discovery for that audit and fails closed when `<ref>` cannot load. `apm install --policy <ref>` and `apm update --policy <ref>` add a tighter policy on top of discovery. `apm policy status --policy-source <ref>` inspects `<ref>`. `apm install` also supports `--no-policy`.
2. `APM_POLICY_SOURCE`: a local file or `https://` URL that replaces git-remote discovery for project-scope install, update, audit and policy status. `apm audit --ci --policy <ref>` replaces it for that audit; `apm install --policy` and `apm update --policy` add a tighter policy on top of it. `apm audit --ci --policy org` replaces it with git-remote discovery and fails closed (exit 1) when discovery resolves no org policy. Without `APM_POLICY_SOURCE`, `--policy org` is plain discovery: `policy.fetch_failure_default` decides fetch failures, and `absent`, `no_git_remote` and `empty` pass through.
3. Auto-discovery from the project's git remote -- checks the org policy repo cascade (`.github-private`, `.github`, `.apm`, `_apm`; Azure DevOps uses repository `apm-policy` in project `apm`, then falls back to legacy `_apm/_apm` only after a 404). When no candidate has a policy, the install proceeds silently; `apm policy status` reports outcome `absent` (see [output fields](../cli/policy/#output-fields)). On GitHub, if `.github-private` returned 404, the status adds a hint that the credential may lack read access, because GitHub also answers 404 for private repositories you cannot read. Offline, an unreachable earlier candidate does not hide a policy cached from a later one: a cached policy up to 7 days old is applied, and output names it as stale. An authentication error still fails closed.

User scope (`-g`) has no git remote and ignores `APM_POLICY_SOURCE`: `apm install`, `update` and `uninstall` with `-g` enforce the policy named by `apm config set policy-source <file|https-url>`.

An administrator's machine policy file (`/etc/apm/policy.yml`; macOS `/Library/Application Support/apm/policy.yml`; Windows `%ProgramData%\apm\policy.yml`) sits beneath every policy at user and project scope; other policies only tighten it, and `required: true` in it refuses `--no-policy` and `APM_POLICY_DISABLE=1`. `apm policy status` lists each layer.

The `<ref>` accepts:

- A local file path.
- An `https://` URL (plain `http://` is rejected).
- The literal string `org` (force git-remote auto-discovery).
- `<owner>/<repo>` shorthand (defaults to `github.com`).
- `<host>/<owner>/<repo>` for GHES or other hosts.

Do not embed credentials in direct policy URLs. APM strips URL userinfo,
query strings, and fragments from policy cache metadata and diagnostics; use
the repository forms above with the normal host authentication chain when
possible.

## Top-level fields

| Field              | Type                | Default          | Required | Notes                                                                             |
|--------------------|---------------------|------------------|----------|-----------------------------------------------------------------------------------|
| `$schema`          | string              | none             | no       | The published policy schema the file targets. See [Contract pin](#contract-pin-schema). |
| `schema_required`  | bool                | `false`          | no       | Require the `$schema` minor and read the policy strictly. See [Contract pin](#contract-pin-schema). |
| `name`             | string              | `""`             | no       | Human label. Surfaces in `apm policy status`.                                     |
| `version`          | string              | `""`             | no       | Free-form. Useful for change tracking.                                            |
| `extends`          | string or null      | `null`           | no       | Parent policy reference. See [Inheritance](#inheritance).                         |
| `enforcement`      | enum                | `warn`           | no       | `off` / `warn` / `block`. See [Enforcement modes](#enforcement-modes).            |
| `fetch_failure`    | enum                | `warn`           | no       | `warn` / `block`. Behavior when a remote policy cannot be fetched or parsed.      |
| `cache`            | object              | `{ttl: 3600}`    | no       | Cache settings for remote policy fetches. `ttl` is capped at 86400 (24 hours).    |
| `dependencies`     | object              | see section      | no       | Rules over APM dependencies.                                                       |
| `mcp`              | object              | see section      | no       | Rules over MCP servers (direct and transitive).                                   |
| `compilation`      | object              | see section      | no       | Rules over `apm compile` outputs.                                                 |
| `manifest`         | object              | see section      | no       | Rules over `apm.yml` content.                                                     |
| `unmanaged_files`  | object              | see section      | no       | Rules over files in target directories not tracked by the lockfile.               |
| `security`         | object              | see section      | no       | Rules over APM's security checks: install-time audit and external scanners (require the `external-scanners` flag), lockfile hashes and drift. |
| `registry_source`  | object              | see section      | no       | Mandate registry usage and block non-registry sources (requires `registries` flag). |
| `marketplace`      | object              | see section      | no       | Restrict the marketplace catalogs a project `apm.yml` may declare. See [marketplace](#marketplace). |
| `executables`      | object              | see section      | no       | Org ceiling for executable-primitive trust (hooks, bin, self-defined MCP, LSP, canvas). See [executables](#executables). |
| `bin_deploy`       | object              | see section      | no       | DEPRECATED alias folded into `executables.deny` (bin-scoped). See [bin_deploy](#bin_deploy). |
| `oci`              | object              | see section      | no       | Org trust anchors, withdrawal status and overrides for `oci://` dependencies. See [oci](#oci). |

Unknown top-level keys, and unknown keys inside a known block (for example
`mcp.transpot`), produce a warning, never an error -- so newer policy
files load on older clients. The exception is a policy that sets
`schema_required: true`: see [Contract pin](#contract-pin-schema). `apm policy status --json` returns these in the
`warnings` array. Known fields with the wrong native YAML type are rejected
instead of being silently replaced by defaults.

### Contract pin (`$schema`)

`$schema` names the published OpenAPM policy schema the file was written for:

```yaml
$schema: https://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json
```

This APM reads policy major `0` (newest: `policy-v0.1`, any `0.1.x` revision such as
`policy-v0.1.92` included) and policy major `1` (newest: `policy-1.0.0-rc.2`;
only published major-1 ids are known). The release-candidate resource
[`policy-1.0.0-rc.2.schema.json`](/apm/specs/schemas/policy-1.0.0-rc.2.schema.json)
has the same constraints as `policy-v0.1.92`, and this APM enforces a policy
naming it exactly as the same file without `$schema`; it carries no
compatibility guarantee before OpenAPM 1.0.0.
The published schema revision
[`policy-v0.1.92.schema.json`](/apm/specs/schemas/policy-v0.1.92.schema.json)
documents `$schema` and `schema_required`; naming it is the same as naming
`policy-v0.1`. APM reads any `policy-v0.1.N` identity as policy 0.1, published
or not, so `schema_required: true` gives no protection between 0.1.N
revisions.

| `$schema` | Result |
|---|---|
| absent | Same as before the field existed. |
| `policy-v0.1` (or a `0.1.x` revision such as `policy-v0.1.92`), or `policy-1.0.0-rc.2` | Enforced exactly as the same file without `$schema`. In major 0, any in-grammar id at or below 0.1 reads as 0.1, published or not (for example `policy-0.1.0-rc.1`); PATCH and rc are ignored. |
| a later version of a known major, for example `policy-v0.2` or `policy-1.1.0` | Enforced under the newest rules this APM reads for that major. Unknown keys warn and are ignored. Every command that enforces policy warns once, naming the newer version and the full URL of a published schema this APM reads (for example `https://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json`) to pin instead. For major 1 this is provisional: a later APM that knows a newer published version refuses an id that was never published, so pin a published id, or set `schema_required: true` to fail closed instead. |
| another major (`policy-2.0.0`), an unpublished major-1 id at or below the newest (`policy-1.0.0-rc.1`), a major-1 id with a `v` prefix or without PATCH (`policy-v1.1.0`, `policy-1.0`), or a value outside the schema identity grammar | The policy is not loaded. Outcome `unsupported_schema` blocks every command that reads policy, whatever `policy.fetch_failure_default` says. The message names the supported majors and a published schema URL of each major this APM reads, to pin only if the policy uses nothing beyond that version; for another major, the message names upgrading APM first. `--no-policy` and `APM_POLICY_DISABLE=1` still skip policy. |

Set `schema_required: true` (only with `$schema`) to make the pinned version
required. An APM whose newest known version of that major orders before the
pinned one then refuses the policy (outcome
`unsupported_schema`, always blocks, no network needed) and says which APM to
install. A required policy is also read strictly: any unknown top-level or
nested key refuses the policy, so a typo never drops a rule. `x-` keys stay
silent.

```yaml
$schema: https://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json
schema_required: true
```

`apm policy status` shows the pin as `Schema pin` (`schema_pin` in `--json`).
In an `extends:` chain every file is checked, and the nearest file's pin is
the one shown.

## Enforcement modes

`enforcement` is the global outcome dial. Per-rule severities feed into this dial:

| Mode    | Behavior                                                                                       |
|---------|------------------------------------------------------------------------------------------------|
| `off`   | Policy is loaded and reported, but never blocks. Useful during rollout.                        |
| `warn`  | Violations print `[!]` warnings but exit code stays 0. Default.                                |
| `block` | Violations print `[x]` errors and exit non-zero. `apm install` aborts before writing to disk. |

`fetch_failure` controls fail-closed behavior on the policy fetch itself (network down, malformed YAML, host mismatch). Set to `block` in production CI to refuse to run when policy cannot be loaded.

## cache

| Field | Type    | Default | Notes                                                                  |
|-------|---------|---------|------------------------------------------------------------------------|
| `ttl` | integer | `3600`  | Seconds. Must be `> 0`. Applies to remote `extends:` and URL fetches. |

## dependencies

Rules over the `dependencies:` and `mcp:` blocks declared in consumer `apm.yml` files.

When a dependency matches `deny`, `apm install` will **not download or deploy that artifact**. With `enforcement: block`, the install aborts before the denied package is downloaded or deployed. `deny` is an install-time decision, not a runtime block: it stops a denied artifact from being installed, and does not constrain what an already-installed or otherwise-present artifact does at runtime.

`deny` also covers local bundles and `apm pack`. `apm install <bundle>` checks the bundle's own package name as `_local/<name>` (so `**/<name>` matches it) and every package its embedded `apm.lock.yaml` records. `apm pack` refuses when a declared dependency or a package in the project's `apm.lock.yaml` is denied; pack applies no other dependency rule.

`allow` judges a local bundle by the packages its embedded `apm.lock.yaml` records, with the same matching as remote dependencies. It never matches the bundle's own name (`_local/<name>`), which the bundle author chooses. Under an allow list, a bundle that records no packages is a violation. With `enforcement: block`, a bundle with any `allow` violation is refused before any file is written; `warn` reports it and installs, and `off` skips the check. Without an allow list, bundle installs are unchanged.

| Field                | Type                  | Default          | Notes                                                                                       |
|----------------------|-----------------------|------------------|---------------------------------------------------------------------------------------------|
| `allow`              | list of patterns or null | `null`        | `null` = no opinion. `[]` = nothing allowed. `[...]` = only these.                          |
| `deny`               | list of patterns or null | `null`        | `null` = no opinion (transparent during merge). `[]` = adds nothing; inherited entries still apply. Always wins over `allow`. |
| `require`            | list of refs or null  | `null`           | `null` = no opinion (transparent during merge). `[]` = adds nothing; inherited entries still apply. Packages every consumer's resolved dependency graph must contain, declared directly or brought in by a declared dependency. Exact and host-bound; see below. |
| `require_resolution` | enum                  | `project-wins`   | `project-wins` / `policy-wins` / `block` -- how to resolve version conflicts on required packages. |
| `max_depth`          | integer               | `50`             | Maximum depth in the resolved dependency graph. Canonical source identities are ref-insensitive and first-wins: later edges reuse the same dependency at its existing depth, even with a different ref, while a different origin remains distinct. Must be `> 0`. Under `enforcement: block`, `apm install` stops resolving at the limit and refuses the deeper chain before fetching past it; under `warn` it warns. |
| `require_pinned_constraint` | boolean        | `false`          | When `true`, every direct APM dep declared in `apm.yml` must use a bounded constraint (exact, `^`/`~`/bounded range, literal tag such as `v1.2.3` or `pkg-a-v1.2.3` for a package named `pkg-a`, exact package release tag such as `name@1.2.3` or `@scope/name@1.2.3`, or SHA). The declared constraint is judged, not the tag a range resolved to; transitive deps are not evaluated. Unbounded refs (missing ref, `*`, bare branch, bare `>=X.Y`) are routed through `policy.enforcement` (`warn` / `block`). **Enabling on existing projects will likely surface violations; roll out with `enforcement: warn` first.** |

### `require_pinned_constraint` reference

Examples (with `require_pinned_constraint: true` and `enforcement: block`):

```yaml
# apm.yml
dependencies:
  apm:
    - acme/skills              # FAIL: no ref (NO_REF)
    - other/lib#>=1.0.0        # FAIL: unbounded upper (OPEN_UPPER)
    - third/lib#*              # FAIL: wildcard (WILDCARD)
    - acme/lib#main            # FAIL: bare branch (BARE_BRANCH)
    - fourth/lib#^1.2.0        # OK: caret range
    - fifth/lib#~1.2.3         # OK: tilde range
    - sixth/lib#1.5.3          # OK: exact version (bare)
    - sixth_eq/lib#=1.5.3      # OK: exact version (npm/cargo explicit equality)
    - sixth_pip/lib#==1.5.3    # FAIL: pip-style operator not supported (BARE_BRANCH)
    - seventh/lib#v1.5.3       # OK: literal tag
    - ninth/lib#v01.5.3        # FAIL: leading zero is not SemVer (BARE_BRANCH)
    - acme/mono/packages/pkg-a#pkg-a-v1.5.3  # OK: this package's own release tag
    - shadcn/ui#shadcn@4.12.0  # OK: exact package release tag (name@X.Y.Z)
    - acme/mono/packages/pkg-a#pkg-b-v1.5.3  # FAIL: another package's tag (BARE_BRANCH)
    - eighth/lib#aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  # OK: SHA
    - ./packages/local         # OK: local-path dep (no version surface)
```

Diagnostic shape (ASCII-only, ``[x]`` for block, ``[!]`` for warn):

```text
[x] Policy violation: acme/lib -- bare branch 'main' tracks a moving tip
  Blocked by org policy at org:contoso/.github (dependency-pinned-constraint). Nothing was changed. Pin `acme/lib` to a semver range, tag, or SHA in apm.yml, or contact your policy admin to allow it. Run `apm policy status` to see the active policy.
[x] Policy violation: acme/skills -- no ref; resolves to default branch
  Blocked by org policy at org:contoso/.github (dependency-pinned-constraint). Nothing was changed. Pin `acme/skills` to a semver range, tag, or SHA in apm.yml, or contact your policy admin to allow it. Run `apm policy status` to see the active policy.
```

`apm audit --ci` lists the same dependencies under `dependency-pinned-constraint details:`.

A range is classified as the author wrote it: `fourth/lib#^1.2.0` stays `OK` after the install selects `v1.4.0` for it, and `acme/lib#main` stays `FAIL` whatever commit it resolves to. The package name used for `{name}-v{version}` and `{name}--v{version}` tags is the final path segment of a subdirectory dependency, otherwise the repository name. An exact `name@X.Y.Z` or `@scope/name@X.Y.Z` tag (optional `v`, semver prerelease/build allowed, at most one scope segment) counts for any name, because monorepo tags often name the published package rather than the directory. `release@next`, `feature/x@1.2.3`, `name@^1.2.0` and `name@1.x` are not exact releases and still fail. The check judges declared release intent, not immutability: a tag can be moved. Replaying a committed lockfile with `apm install --frozen` installs the locked commit; [`security.integrity.require_hashes`](#integrity-and-drift-enforcement) only requires every locked entry to carry a content hash, so an update can still record a moved tag's new commit.

Patterns are matched against `<owner>/<repo>` (hostless, any host) or `<host>/<owner>/<repo>` (that host only; see [Allow-list semantics](#allow-list-semantics)). Wildcards via shell-style globs, e.g. `contoso/*`. For a package at a subpath of a repository (`<owner>/<repo>/<path>`), a `deny` pattern matches either the repository or the full path, so denying a repository denies every package in it; an `allow` pattern matches the full path only (use `<owner>/<repo>/**` to allow the packages under a repository).

`require` entries are exact and name one host. A hostless entry names the default host (`GITHUB_HOST`, else `github.com`); a package on any other host (GitLab, GHES, Gitea) must be written with its host:

```yaml
dependencies:
  require:
    - contoso/baseline                      # on the default host
    - gitlab.example.com/platform/sub/pkg   # on a self-managed GitLab
```

A required package can be declared in `apm.yml` or arrive transitively: a project that declares `acme/eng-tier`, which itself depends on `contoso/baseline`, satisfies `require: [contoso/baseline]`. `apm install`, `apm install --mcp`, `--dry-run`, `--frozen` and `apm audit --ci` all judge the same resolved graph. For `--frozen` and audit that graph is the `apm.lock.yaml` entries a declared dependency reaches; a lock entry nothing in `apm.yml` reaches does not count.

`required-packages` (in the resolved graph) and `required-packages-deployed` (present in `apm.lock.yaml`) compare the same identity. An entry that matches nothing in the resolved graph fails both checks; when the package is declared on another host, the message names that host and the policy entry that would match it, so you can either move the dependency or, for a trusted host, change the entry.

A dependency written as an explicit registry-proxy path (`art.example.com/artifactory/github/acme/tools`) is identified by the proxy host: require it as `art.example.com/acme/tools`. Both checks pass, because `apm.lock.yaml` records that package under the same host. To keep default-host entries matching instead, set `PROXY_REGISTRY_URL` and keep plain shorthand.

A project's `default_host:` does not change what a hostless entry names, and `GITHUB_HOST` can differ between machines: for an org-wide policy, write every `require` entry with its host. Ports are ignored, as for `deny`.

Required-package matching follows source replacement. When a root `replace:` rule swaps `example-org/app` for `fork-org/app-fork`, an entry identifies the selected package. Write `fork-org/app-fork` (with its host, if that is not the default). `required-packages-deployed` reads the lock entry, which stays recorded under `example-org/app`. `apm install` and `apm audit --ci` match the same way, and both judge `registry_source` against the selected source.

## mcp

Rules over MCP server references, including transitive ones declared by deep dependencies.

| Field              | Type                  | Default | Notes                                                                                |
|--------------------|-----------------------|---------|--------------------------------------------------------------------------------------|
| `allow`            | list or null          | `null`  | Same null/empty/list semantics as `dependencies.allow`.                              |
| `deny`             | list                  | `[]`    | Always wins.                                                                         |
| `transport.allow`  | list or null          | `null`  | Allowed transports: `stdio`, `streamable-http`, `sse` (`http` is an alias of `streamable-http`). Checked against the effective transport APM writes, including registry servers, by install, update and `apm audit --ci`; a registry server whose transport cannot be resolved is a violation (blocked under `enforcement: block`, a warning under the default `warn`). `null` = no opinion. |
| `self_defined`     | enum                  | `warn`  | `allow` / `warn` / `deny` -- treatment of MCP servers defined inline in `apm.yml`.   |
| `trust_transitive` | boolean               | `false` | When `false`, transitive MCP servers must be explicitly allow-listed.                |
| `require_pinned_version` | boolean         | `false` | When `true`, every registry MCP server declared under `dependencies.mcp` or `devDependencies.mcp` in the root `apm.yml` must name an exact semver version (`1.2.3` or `v1.2.3`; pre-release and build parts such as `2.0.0-rc.1` are allowed). A missing or empty version, `latest`, a partial version such as `1.2`, a range (`^`, `~`, `>=`, `\|\|`) or a wildcard (`x`, `*`) is reported as `mcp-pinned-version` and routed through `policy.enforcement` by install, update and `apm audit --ci`. Self-defined servers and servers a dependency brings in are not judged. The key judges the declared version string only and is not a fetch pin: install still fetches the server from the registry by name. Enabling it on existing projects will likely surface violations; roll out with `enforcement: warn` first. |

An unknown key under `mcp:`, such as a misspelled `require_pinned_version`, is reported as a warning that names the closest known key, for example `Unknown policy key: 'mcp.require_pined_version' (ignored; did you mean 'mcp.require_pinned_version'?)`. `x-` extension keys are ignored without a warning.

## compilation

| Field                  | Type                  | Default | Notes                                                                          |
|------------------------|-----------------------|---------|--------------------------------------------------------------------------------|
| `target.allow`         | list or null          | `null`  | Allowed targets, e.g. `copilot`, `claude`. Aliases resolve (`vscode` is `copilot`); `all` allows every target. |
| `target.enforce`       | string or null        | `null`  | If set, the target selection must include this target. An `apm.yml` that declares `targets: []` fails it (`apm audit --ci`, and `apm install` under `enforcement: block`; remedy `apm targets add <X>`); no `targets:` key is judged as before. Personal harnesses are judged by `target.allow` only. |
| `strategy.enforce`     | enum or null          | `null`  | `distributed` / `single-file`. Pins the compilation strategy.                  |
| `source_attribution`   | boolean               | `false` | Require source-attribution headers in compiled outputs.                        |

Under `enforcement: block`, a detected or saved [personal harness](../cli/targets/#personal-harnesses---local) that `target.allow` refuses is not deployed (one `[!]` line names it) and the team install proceeds; a harness named with `--target` or `--runtime` refuses the install.

## manifest

| Field                       | Type                    | Default | Notes                                                                  |
|-----------------------------|-------------------------|---------|------------------------------------------------------------------------|
| `required_fields`           | list of strings         | `[]`    | Top-level keys every `apm.yml` must declare (e.g. `description`, `license`). |
| `scripts`                   | enum                    | `allow` | `allow` / `deny` -- whether `scripts:` blocks are permitted. `apm install` refuses (`block`) a `scripts:` block in the manifest it installs (`--root`, `--mcp` and local bundles included) before fetching or writing anything, or warns (`warn`); `apm audit --ci` fails it too. `apm run` does not consult it. |
| `content_types`             | object or null          | `null`  | `{allow: [...]}`. Restricts primitive content types (e.g. `skill`, `prompt`). |
| `require_explicit_includes` | boolean                 | `false` | When `true`, manifests must declare an explicit `includes:` list rather than rely on directory globs. |
| `require_explicit_targets`  | boolean                 | `false` | When `true`, `apm audit --ci` fails (`explicit-targets`) unless the consumer `apm.yml` declares a valid `targets:` (including an explicit empty list, the team that commits no harness files) or `target:` (list or CSV). A missing declaration or legacy `all` fails; harness marker directories, a saved `apm config` target and lockfile targets do not count. Audit-time only: `apm install` and `apm compile` still autodetect. `required_fields: [targets]` checks only that the key is present. |

## unmanaged_files

Files in primitive target directories that are not recorded in `apm.lock.yaml`.

The check also counts the MCP and LSP server config files an install would create or edit in a governed directory, such as `.kiro/settings/mcp.json`, `.github/lsp.json`, `opencode.json` or `.claude/skills/apm-lsp/.claude-plugin/plugin.json`: they carry server ownership records, not lockfile rows, so under `deny` the install refuses before writing them. Add the file to `unmanaged_files.exclude`, or set `action: warn`, to keep installing. Installs that pass today can be refused after upgrading.

| Field         | Type           | Default  | Notes                                                                            |
|---------------|----------------|----------|----------------------------------------------------------------------------------|
| `action`      | enum           | `ignore` | `ignore` / `warn` / `deny`. `deny` blocks installs that would leave drift: under `enforcement: block`, `apm install` refuses when a governed directory would hold a file no lockfile row claims. `--mcp` and a local bundle refuse before writing anything; an install that deploys packages or local `.apm/` content restores every file it deployed and its lockfile; `--dry-run` previews it; `apm audit --ci` fails the same state. Known limit: this verdict needs the deployed files, so an install killed between deploy and restore leaves them unrecorded. |
| `directories` | list of paths  | `[]`     | Subset of target directories (or single files) to check, relative to the project root. A client root that an environment variable places outside the project (for example `CODEX_HOME`) is named, and judged, by its absolute path; any other entry outside the project is refused. Empty = all known target directories.     |
| `exclude`     | list of globs  | `null`   | Workspace path globs to suppress from the report. Use to silence known harness-managed artifacts. Excluded paths are never reported. `null` = no opinion (transparent in the `extends:` merge); merges as a union down the chain. |

Each reported file is a divergence-visibility finding, not a security verdict
-- `apm.lock.yaml` is hand-editable YAML, so this surfaces drift rather than
proving a supply-chain attack. Every finding is enriched in place:

- a factual reason -- `not tracked in apm.lock.yaml`;
- a lazy primitive-type tag (`[type: skill|agent|instruction|mcp]`) classified
  only for the already-flagged file, never the whole tree;
- a deny-conflict note -- `matches deny rule (<pattern>)` -- when the path
  matches this policy's own `dependencies.deny` or `mcp.deny`. This is surfaced
  for a human to resolve; APM never removes or blocks the file on this basis.

```text
[!] .github/agents/rogue.agent.md [type: agent] -- not tracked in apm.lock.yaml; matches deny rule (**/rogue*)
```

A merged hook config (for example `.claude/settings.json`) and its
`apm-hooks.json` sidecar count as managed only while their ownership is
attested by the committed lock or the committed apm.yml approval. Every entry
the sidecar records must name a dependency the lock records, or a local
bundle whose exact approval key apm.yml grants `hooks: true`, and the config's
hooks must be exactly those entries. Any user-authored hook in the file, or a
linked, unreadable or hand-edited file, leaves both files unmanaged. Other
keys in the config are covered at file granularity. A special file (such as a
FIFO) in a governed directory is always reported.
With no executables block, bundle hook files count as unmanaged; approve them to attest.

Claude Code's per-user local settings file, `.claude/settings.local.json`, is
skipped by default: Claude Code writes it and it is not committed. When it is
present, install and text-format `apm audit` print one line:

```text
[i] Skipped .claude/settings.local.json: Claude Code's per-user local settings (excluded by default; name it in unmanaged_files.directories to govern it)
```

To govern it, list the file in `directories` (for example
`[.claude, .claude/settings.local.json]`). The skip matches that exact,
case-sensitive path only; a same-named file elsewhere, a respelling such as
`.claude/Settings.Local.JSON`, or the file a symlink there points to is still
reported.

## security

Rules over APM's security checks. The `audit.on_install`, `audit.external`
and `audit.scanners` keys take effect only when the `external-scanners`
experimental flag is enabled; they are ignored otherwise.
`audit.fail_on_drift` and `integrity.require_hashes` always apply.

| Field                | Type            | Default | Notes                                                                            |
|----------------------|-----------------|---------|----------------------------------------------------------------------------------|
| `audit.on_install`   | enum or null    | `null`  | `off` / `warn` / `block`. Minimum install-time audit mode (a **floor**). `null` = no opinion. `warn` records findings; `block` halts installs on critical findings. |
| `audit.external`     | list of strings | `null`  | External SARIF scanner names (e.g. `skillspector`) that MUST run during the install audit. A required scanner that is unavailable fails the install closed. |
| `audit.scanners`     | mapping or null | `null`  | Per-scanner governance, keyed by scanner name. Each value accepts `allow_args` (boolean). **Restrict-only**: see below. Unknown scanner names are a warning, not an error (forward-compat). |
| `audit.fail_on_drift` | boolean        | `false` | When `true`, a bare `apm audit` exits non-zero if the workspace content has drifted from the lockfile. Default-off keeps drift advisory (rendered, exit 0). Only changes the exit code -- the drift scan itself is unchanged. `apm audit --ci` already gates on drift regardless of this key. |
| `integrity.require_hashes` | boolean   | `false` | When `true`, every non-local lockfile entry MUST carry a content hash; a missing or empty hash **fails the install closed**. Default-off preserves current behavior. Asserts hash-presence on the lockfile entry (no second hashing pass). Local dependencies are exempt (verified via deployed-file hashes). |

### Per-scanner governance (`audit.scanners`)

```yaml
security:
  audit:
    scanners:
      skillspector:
        allow_args: false      # forbid extra-args passthrough at install time
```

`audit.scanners` is **restrict-only**. A policy may tighten a scanner's
behaviour but can never expand it:

- `allow_args: false` strips any user/CLI `external.<name>.args` (and
  `--external-args`) for that scanner at install time, locking it to a vetted
  invocation. `true` / omitted leaves the user's args in place (still
  allowlist-validated by the adapter).
- Policy **never contributes argv tokens** itself and **never forces LLM mode
  on**. LLM opt-in stays a local user decision (`--external-llm` or
  `external.<name>.llm`). This removes any project-policy argv-injection or
  egress-coercion surface.

The floor is enforced during `apm install` (where org policy is loaded). A bare
`apm audit --external` run does not load org policy and relies on the adapter's
allowlist validation for arg safety.

`audit.on_install` is a floor: it can only raise the effective mode chosen by
`apm install --audit` / `apm config set audit-on-install`, never relax it. `apm
install --force` downgrades a `block` to `warn` for that invocation; `apm
install --no-policy` skips the policy floor entirely.

### Integrity and drift enforcement

```yaml
security:
  integrity:
    require_hashes: true    # fail the install if any locked entry lacks a hash
  audit:
    fail_on_drift: true     # `apm audit` exits non-zero on workspace drift
```

Both keys are additive, optional, and default off. `require_hashes` is
enforced during `apm install` (the lockfile must record a content hash for
every non-local entry, or the install fails closed). `fail_on_drift` is
enforced by `apm audit`: when drift is detected it escalates the exit code to
`1`. Both keys only ever tighten -- a child policy cannot relax a parent that
turned them on.

## Inheritance

`extends:` resolves a parent policy. Maximum chain depth is **5**; cycles are rejected.

`extends:` accepts:

- `org` -- the same org's auto-discovered policy repo.
- `<owner>/<repo>` -- another repo on the same host.
- `https://...` -- a direct URL.

For supply-chain safety, `extends:` references are pinned to the **leaf policy's host** -- a policy fetched from `github.com` cannot extend one on `evil.example.com`.
If any parent is unreachable, the chain is incomplete and enforcement fails
closed. APM never applies the weaker subset that happened to resolve.

### Merge rules

A child can add restrictions but never remove a parent's. A child `[]` on a
`deny` or `require` list adds nothing and does not clear the inherited
entries. `unmanaged_files.exclude` entries are unioned into the merged rule,
but each policy in the chain is still checked with its own exclusions: a
child's exclusion never hides a file the parent's check flags. A file is
reported with the strictest action among the policies that flag it. Put an
exclusion the whole chain needs in the parent policy.

| Field family                | Merge rule                                                                       |
|-----------------------------|----------------------------------------------------------------------------------|
| `enforcement`               | Stricter wins (`block` > `warn` > `off`).                                        |
| `fetch_failure`             | Stricter wins (`block` > `warn`).                                                |
| `cache.ttl`                 | `min(parent, child)`.                                                            |
| `*.allow` lists             | Set intersection. `null` is transparent (no opinion).                            |
| `*.deny` / `require` lists  | Union, deduplicated, parent order preserved. Omitting the field, `null` and `[]` all leave the parent list unchanged; a child cannot drop a parent entry. |
| `dependencies.max_depth`    | `min(parent, child)`.                                                            |
| `manifest.require_explicit_includes` | Logical OR; once enabled, descendants cannot relax it.                 |
| `manifest.require_explicit_targets` | Logical OR; once enabled, descendants cannot relax it.                  |
| `dependencies.require_resolution` | Stricter wins (`block` > `policy-wins` > `project-wins`).                  |
| `dependencies.require_pinned_constraint` | Logical OR -- once a parent enables it, child cannot relax.            |
| `mcp.self_defined`          | Stricter wins (`deny` > `warn` > `allow`).                                       |
| `mcp.trust_transitive`      | Logical AND (`true` only if both sides true).                                    |
| `mcp.require_pinned_version` | Logical OR -- once a parent enables it, child cannot relax.                     |
| `manifest.scripts`          | Stricter wins (`deny` > `allow`).                                                |
| `unmanaged_files.action`    | Stricter wins (`deny` > `warn` > `ignore`).                                      |
| `unmanaged_files.exclude`   | Union, deduplicated; `null` and `[]` both preserve the parent list. A child's entries never suppress a file the parent's own check flags. |
| `security.audit.on_install` | Stricter wins (`block` > `warn` > `off`). `null` is transparent.                 |
| `security.audit.external`   | Union, deduplicated. `null` is transparent.                                      |
| `security.audit.scanners`   | Union of scanner names; per scanner `allow_args` is AND-merged (any ancestor `false` wins -- tightening). `null` is transparent.                  |
| `security.audit.fail_on_drift` | Logical OR -- once a parent enables it, a child cannot relax.                  |
| `security.integrity.require_hashes` | Logical OR -- once a parent enables it, a child cannot relax.             |
| `executables.deny_all`      | Logical OR -- any ancestor kill-switch (`true`) sticks.                           |
| `executables.deny` / `require` / `recommend` / `enforce` | Union, deduplicated. A child adds packages but never drops a parent's. |
| `compilation.*.enforce`     | First non-null wins (parent precedence).                                         |
| `oci.trust`, `oci.status.operator_keys` / `publisher_keys` | Narrowed like an allow-list: `null` is transparent, otherwise a child keeps only the parent's anchors it repeats. A child never adds a key, root or path. |
| `oci.status.on_unknown`     | Stricter wins (`block` > `warn`).                                                |
| `oci.status.sources`        | First non-null wins (parent precedence).                                         |
| `oci.allow_overrides` / `allow_oms_payload` | Logical AND; any ancestor `false` sticks.                        |
| `compilation.source_attribution` | Logical OR.                                                                 |

A merged chain is reported by `apm policy status` with each layer's source attributed.

## Allow-list semantics

For every `allow:` field, the three states are distinct:

| Value    | Meaning                                      | Inheritance behavior            |
|----------|----------------------------------------------|---------------------------------|
| omitted  | "no opinion"                                 | Transparent during merge.       |
| `[]`     | "explicitly nothing"                         | Intersects to nothing downstream. |
| `[...]`  | "only these patterns"                        | Intersected with child list.    |

`deny` and `require` lists distinguish the same three values, but merge by union, so no value removes a parent entry:

| Value    | Meaning                    | Inheritance behavior                                     |
|----------|----------------------------|----------------------------------------------------------|
| omitted / `null` | "no opinion"     | Transparent during merge  --  parent value passes through. |
| `[]`     | "nothing to add"           | Adds nothing; parent entries still apply.               |
| `[...]`  | "these entries"            | Unioned with parent list (parent order preserved).      |

### Identity casing

`allow`, `deny`, and exact `require` patterns match on each dependency's canonical identity casing, not the pattern's literal case. Owner/repository identities on `github.com` and `*.ghe.com`, and registry-backed identities (already canonicalized that way), compare case-insensitively -- `Contoso/Repo` and `contoso/repo` are the same package. GitHub Enterprise Server hosts, other git hosts, ADO, local paths, marketplace identities, virtual in-repository subpaths (the path segment after `owner/repo`), Git refs/version strings (after `#`), MCP server names, and registry *names* stay case-sensitive; `GITHUB_HOST` never changes this.

On those case-sensitive hosts, a `deny` pattern still matches the owner/repository segments in any case, so a respelled dependency cannot avoid it. `allow` and `require` match the case exactly there: spell them as `apm.yml` declares the package.

A hostless `allow` or `deny` pattern such as `owner/repo` matches that package on any host (a hostless `require` entry names the default host only); a host-qualified pattern such as `github.com/owner/**` matches only dependencies whose effective host (written, or `GITHUB_HOST`/`github.com` by default) is that host. Hosts compare case-insensitively and exactly. Put the owner/repository segments before recursive `**`; when a leading or fused `**` makes their position ambiguous, later literal segments remain case-sensitive. `deny` takes precedence whenever a pattern matches.

For example, a mixed-case `deny` written as `**/Secure-Baseline` does not fire against the canonical lowercase repository name; write the owner/repository prefix first. A mixed-case owner-prefix deny that older releases failed to match can correctly surface new violations after upgrade.

Lowercase owner/repository patterns match before and after this fix. APM 0.30.0 and earlier match patterns byte-exactly, so lowercase duplicates added as a workaround stay necessary until every runner runs a release whose notes carry this fix.

Upgrading can also broaden `allow` matches on case-insensitive sources when a
case-variant entry previously missed. Re-audit allow lists alongside deny and
require entries during rollout.

## Complete example

```yaml
# .github/apm-policy.yml -- shipped from the first auto-discovered policy repo
name: contoso-baseline
version: "2025.05"
extends: contoso-enterprise/policy

enforcement: block
fetch_failure: block

cache:
  ttl: 1800

dependencies:
  allow:
    - contoso/*
    - microsoft/apm-skills-*
  deny:
    - "*/legacy-*"
  require:
    - contoso/security-baseline
  require_resolution: policy-wins
  max_depth: 25

mcp:
  allow:
    - github/github-mcp-server
    - contoso/internal-mcp-*
  transport:
    allow:
      - stdio
      - streamable-http
  self_defined: deny
  trust_transitive: false
  require_pinned_version: true

compilation:
  target:
    allow:
      - copilot
      - claude
  strategy:
    enforce: distributed
  source_attribution: true

manifest:
  required_fields:
    - description
    - license
  scripts: deny
  content_types:
    allow:
      - skill
      - prompt
      - instruction
  require_explicit_includes: true
  require_explicit_targets: true

unmanaged_files:
  action: deny
  directories:
    - .github/instructions
    - .github/prompts
  exclude:
    - .github/copilot-instructions.md
```

## registry_source

::::caution[Experimental]
Requires `apm experimental enable registries`. Ignored on clients without the flag enabled.
::::

Mandate that APM dependencies come from configured registries. Checks apply transitively (including transitive deps pulled in by registry packages).

| Field | Type | Default | Description |
|---|---|---|---|
| `require` | `list<string>` | `[]` | Registry names that MUST be reachable. APM **fails-closed** if a listed name has no URL in the merged registry map (from project `apm.yml`, workspace `~/.apm/apm.yml`, or `~/.apm/config.json`) — this is intentional: a missing registry config is treated as a policy violation, not a no-op. `apm install --mcp` judges against the same merged map, and so does a block-mode install of an `apm.yml` with only MCP servers. |
| `allow_non_registry` | `bool` | `true` | When `false`, APM blocks installation of any dependency not routed through a configured registry. |

```yaml
registry_source:
  require:
    - jf-skills
  allow_non_registry: false
```

## marketplace

Restrict the marketplace catalogs a root project `apm.yml` may declare under
[`marketplaces:`](../manifest-schema/#314-marketplaces), and the catalogs its
marketplace packages are installed from: the catalog origin `apm.lock.yaml`
records (`source_url`) and that of each fresh resolution, whether it came
through the map or a registration. A locked package with no recorded origin
is refused. Checked by the install policy gate and `apm audit --ci`. To clear
a refused package, remove its `apm.yml` entry and run `apm install`, then add
it back from an allowed catalog (`apm update` keeps the recorded catalog).

| Field | Type | Default | Description |
|---|---|---|---|
| `allow` | `list<string>` or null | `null` | Catalog origins every declared marketplace and every locked or resolved marketplace package must match, as `host/path` globs (`*` = one segment, `**` = any depth). A scheme, userinfo, `.git` and host case are ignored. `null` = no opinion; `[]` = no project may declare or install from a marketplace. A local-path catalog never matches. |

```yaml
marketplace:
  allow:
    - github.com/contoso/*
    - gitlab.example.com/platform/agent-marketplace
```

## oci

Org settings for [`oci://` dependencies](../../consumer/install-from-oci-registries/).
Trust anchors come only from user scope (`$APM_HOME/oci.yml`) or this block.
Org rules and user rules are combined: org rules are checked first, so when
both cover an origin, the org rule decides. A project-level layer
(`apm install --policy <file>`) can narrow this block but never adds a key,
root, path, status key or status source. The block applies under
`enforcement: warn` and `block`; `off`, `--no-policy` and
`APM_POLICY_DISABLE=1` ignore it.

| Field | Type | Default | Description |
|---|---|---|---|
| `trust` | list or null | `null` | Trust rules, as in `oci.yml`: `path` (pattern over `host[:port]/repository`: `*` stays within one `/` segment, `**` crosses segments), `evidence` (`manifest` or `oms-payload`), `keys` / `roots` (`sha256:` fingerprints), optional `signer_subjects`. Optional `key_pem` / `root_pem` carry the PEM inline; each must hash to a fingerprint the same rule lists. A fingerprint without inline PEM is read from `$APM_HOME/oci-trust/`. Key material is never fetched. |
| `status.on_unknown` | `warn` / `block` or null | `null` | The stricter of this and the user's `on_unknown` applies. |
| `status.operator_keys` / `publisher_keys` | list or null | `null` | Status signing keys, added to the user's. `status.key_pem` carries their PEM inline. |
| `status.sources` | list or null | `null` | `{match, url}` status endpoints (`url` contains `{digest}`), asked before the user's. |
| `allow_overrides` | bool or null | `null` (allowed) | `false` refuses `apm install --override` with exit 1, naming this policy. |
| `allow_oms_payload` | bool or null | `null` | Org rules may use `evidence: oms-payload` only with `true`. `false` also refuses user `oms-payload` rules: an origin they cover fails with `missing-evidence`, naming this policy. |

A wrong type, a bad fingerprint, or a PEM that does not match its rule makes
the policy malformed (see [Enforcement modes](#enforcement-modes)). The
schema resource `policy-oci-v1.schema.json` types this block. Pin it as
`$schema` with `schema_required: true` so that an APM without OCI support
refuses the policy instead of ignoring `oci:`; APM reads the pin as
`policy-1.0.0-rc.2` plus this block.

```yaml
oci:
  allow_overrides: false
  trust:
    - path: nvcr.io/nvidia/skills/*
      evidence: manifest
      keys: [sha256:<SPKI fingerprint>]
      key_pem:
        - |
          -----BEGIN PUBLIC KEY-----
          ...
          -----END PUBLIC KEY-----
  status:
    on_unknown: block
```

## executables

The org ceiling for executable-primitive trust. Unifies the executable-trust
vocabulary onto one noun, `executables`, governing all five gated types: hooks,
`bin/` executables, self-defined MCP servers (`registry: false`), LSP servers,
and canvas extensions. The org layer is the ceiling on **deny** -- it can deny
and require fleet-wide, and recommend a vetted set, but personal or project
consent can never widen past an org deny.

| Field | Type | Default | Description |
|---|---|---|---|
| `deny_all` | `bool` | `false` | When `true`, blocks every executable type for every package org-wide. |
| `deny` | `list<string>` | `[]` | Canonical package strings whose executables must not deploy. **Deny is the ceiling and always wins**, and is the only side that supports `fnmatch` globs in v1, e.g. `evil/*` blocks every package under `evil/`. |
| `require` | `list<string>` | `[]` | Packages whose executables MUST be present and trusted (exact-match only in v1). A required package whose executables are untrusted hard-fails the `required-executable-untrusted` audit check in CI. `require` mandates presence + trust but does **not** grant execution -- it stays a developer-consent decision. To mandate AND auto-deploy fleet-wide, list the package in BOTH `require` and `recommend`. |
| `recommend` | `list<string>` | `[]` | Org-vetted set (exact-match only in v1): default-allowed unless locally denied. Bulk-accepted with `apm approve --recommended`. |
| `enforce` | `list<string>` | `[]` | v2 mandate tier; **accepted but INERT in v1** -- it degrades to `recommend` (no force-execute; a user deny still overrides). Writing it emits a deprecation-style warning. |

> **Glob scope (v1):** only `deny` supports glob patterns (it is the safety ceiling -- broad denial is safety-positive). `allow`, `recommend`, and `require` are exact-match only; widening the GRANT side with a wildcard has a larger blast radius and is deferred.

> **Ports:** a dependency on a non-default port has the key `host:port/owner/repo`. `deny` ignores the port, so `acme/tool` also denies `github.com:8443/acme/tool`. `allow`, `recommend`, and `require` must name the ported key.

```yaml
# apm-policy.yml
executables:
  deny_all: false
  deny: ["evil/*"]
  require: ["acme/ci"]
  recommend: ["acme/fmt"]
```

The install gate and `apm audit` resolve trust through one shared deny-wins,
first-match-wins ladder (org deny > user deny > project deny > project allow >
user allow > org recommend > default-deny). Each locked dependency records the
resolved state in the `exec_status` field of `apm.lock.yaml` (one of
`deployed`, `gated_pending_approval`, `denied`, `absent`). For the consumer-side
commands that write project and personal trust, see
[`apm approve`](../cli/approve/) and [`apm deny`](../cli/deny/).

There is no `enforce` mandate runtime or cryptographic signing in this release:
an `executables.enforce` rung is accepted in policy but fail-safe degrades to
`recommend` (allowed, still overridable by a deny). Ordinary dependency grants
remain package-scoped. Local bundle hook, MCP, LSP, and canvas grants use the exact
SHA-256 content key printed by `apm install`; changed bundle content requires a
new grant.

## bin_deploy

> **Deprecated:** `bin_deploy` is the bin-scoped predecessor of `executables`.
> It is folded into `executables.deny` (bin type only) and honored as an alias
> for one minor cycle. Prefer `executables.deny` for new policies.



A Claude marketplace or native plugin loads as one unit: APM deploys it whole, `bin/` included, and Claude Code adds the plugin's root `bin/` to the Bash tool's `PATH`. The contract is Claude-specific, so `bin/` deployment only targets Claude. Restart Claude Code (or run `/reload-plugins`) after install for new executables to be picked up.

**Security note:** deployed executables are tightened to `0o700` on POSIX systems and placed on Claude Code's `PATH`, so Claude can invoke them without further confirmation. Use this field to opt out globally or per-package in enterprise environments. The `--trust-bin` / `--no-trust-bin` flags on `apm install` give per-invocation consent: `--trust-bin` deploys `bin/` without the trust-posture warning. Because the plugin is one unit, `--no-trust-bin`, or a non-interactive install without `--trust-bin`, parks the whole plugin, not only `bin/`.

**Scope:** for the `claude` target, `bin/` stays inside the plugin APM deploys whole to `.agents/plugins/<plugin>/` (`~/.agents/plugins/` with `-g`); a denied `bin/` parks the whole plugin. See [Native plugins](../../consumer/install-plugins/#native-plugins).

**Authoring plugins that ship `bin/`:** see [Repo shapes for marketplace producers](../../producer/publish-to-a-marketplace/#choose-a-repository-shape) for the producer-side contract (directory layout, executable bit, scope and trust posture).

| Field | Type | Default | Description |
|---|---|---|---|
| `deny_all` | `bool` | `false` | When `true`, suppresses bin/ deployment for every `marketplace_plugin` package, regardless of individual `deny` entries. |
| `deny` | `list<string>` | `[]` | Package identities whose bin/ executables must not be deployed. Entries are normalized before matching, so `MyOrg/MyPlugin`, `github.com/myorg/myplugin`, and `https://github.com/myorg/myplugin.git` all match `myorg/myplugin`. |

```yaml
bin_deploy:
  # Block all bin/ deploys organisation-wide:
  deny_all: true
```

```yaml
bin_deploy:
  # Allow bin/ deploys except for one specific package:
  deny:
    - myorg/untrusted-plugin
```

## FAQ

**Does my harness's managed configuration replace APM?**

No. apm-policy.yml controls what gets installed; your harness controls what runs; they do not overlap.

## See also

- [apm policy](../cli/policy/) -- the `apm policy status` command.
- [Govern with apm-policy.yml](../../enterprise/apm-policy/) -- end-to-end rollout guide.
- [Enforce in CI](../../enterprise/enforce-in-ci/) -- wiring `apm audit --ci` into branch protection.
- [Governance deep-dive](../../enterprise/security/) -- the full enterprise control surface.
