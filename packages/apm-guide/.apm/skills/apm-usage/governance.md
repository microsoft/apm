# Governance and Policy

## Policy file location

- **Org-level:** hosted in a repo, fetched via `--policy org` or `--policy URL`
- **Repo-level:** a repo `apm-policy.yml` is not auto-discovered. For CI audit,
  `--policy ./apm-policy.yml` replaces discovery; `--policy-add ./apm-policy.yml`
  tightens the discovered or explicitly selected base. Repeat `--policy-add` in
  order. Each named source must load. Do not combine additions with `--no-policy`.
- **Local override:** `--policy ./path/to/apm-policy.yml`. A local policy file is passed as `./path`; a bare `owner/repo` or `host/path` is a repository reference.
- **Selected source:** `APM_POLICY_SOURCE=<local file | https:// URL>` replaces
  Git-remote discovery for project `install`, `update`, `audit --ci` and
  `policy status` (no policy request derived from the Git remote; `extends: org`
  is refused; in a local file, `extends: ./org.yml` resolves next to that file).
  It fails closed on a missing, malformed or unreachable source or
  a `policy.hash` mismatch, never falling back to discovery or a stale cache.
  `install`/`update --policy` still tighten on top; `audit --ci --policy-add`
  layers on it; `audit --ci --policy` replaces it and names both; `--no-policy`
  is a usage error (use `APM_POLICY_DISABLE=1`). User scope ignores it and
  says so once per `-g` command.
- **User-scope source:** `apm config set policy-source <local file | https:// URL>`
  is the policy `install -g`, `update -g` and `uninstall -g` enforce, with the same
  fail-closed and cache rules; `apm policy status -g` shows it; `apm config unset
  policy-source` removes it.

Discovery starts from the project's git remote. `apm install -g` (user scope) has
no git remote, so without the `policy-source` key user-scope installs, updates and
uninstalls are not governed by org policy (including lifecycle
`executables.deny_all`). The machine (admin) policy below still applies to them
with no opt-in, including lifecycle `executables.deny_all`.

- **Machine (admin) policy:** `/etc/apm/policy.yml` (Linux),
  `/Library/Application Support/apm/policy.yml` (macOS) or
  `%ProgramData%\apm\policy.yml` (Windows) applies at user and project scope,
  beneath every other source (they only tighten it). APM refuses a linked file
  or one writable by a non-administrator, and one it cannot read, parse or
  validate (or whose local `extends:` parent is missing). `extends:` may name
  only a local file (URLs and `owner/repo`/`org` shorthand are refused before
  any fetch). `required: true` refuses `--no-policy` and `APM_POLICY_DISABLE=1`. Recovery is
  administrator-only: edit or remove the file; `apm policy status` prints its path.
  The discovered org policy, `--policy` and the user-scope source compose on top
  of it and can only tighten it; `apm policy status` lists every layer (`Layers`).
- **Client roots outside the project:** `unmanaged_files` judges a client root
  an environment variable places outside the project (for example `CODEX_HOME`)
  by its absolute path, in `directories`, `exclude` and the lockfile alike.

Do not embed credentials in direct policy URLs. APM omits URL userinfo, query
strings, and fragments from policy cache metadata and diagnostics; prefer
repository references with the normal host authentication chain. Exception: a
selected raw URL (`APM_POLICY_SOURCE` or the user `policy-source` key) must be
a file or `https://` URL and receives no ambient credentials, so its 401 or
403 remedy is an explicit credential in that URL, sent only to that host and
stripped from cache metadata and diagnostics; explicit flag sources can use a
forge reference instead.

## User config trust boundary

`$APM_HOME/config.json` (default `~/.apm/config.json`) is user-scoped state, not org policy. Keep durable config
additive and narrow: `apm config` may persist non-secret defaults such as
install targets, transport preferences, and self-update installer preferences
(`self-update.channel`, `self-update.install-dir`). Do not use self-update
config for credentials, registry tokens, mirror URLs, commands, or installer
arguments. Tokens stay on the auth path; bootstrap mirror URLs stay
environment-only so redirecting binary downloads remains invocation-scoped.

## Policy schema overview

Unknown top-level keys, and unknown keys inside a known block, are reported as warnings. Known fields with the wrong
native YAML type are rejected; for example, `cache` must be a mapping and
`dependencies.allow` must be a list.

`$schema` (optional) pins the published policy schema the file targets. This
APM reads policy major 0 (`policy-v0.1`, any 0.1.x revision; the revision `policy-v0.1.92.schema.json` documents both fields) and policy major 1 (`policy-1.0.0-rc.2`, published ids only). With no `$schema`,
`policy-v0.1` or `policy-1.0.0-rc.2`, the policy is enforced exactly as without the pin. A later version of a known
major (`policy-v0.2`, `policy-1.1.0`) is enforced under the newest rules this APM reads, and every command that enforces policy warns once, naming a published schema to pin instead. Any
other major, an unpublished major-1 id (`policy-1.0.0-rc.1`), a major-1 id with a `v` prefix or without PATCH,
or a value outside the schema identity grammar, gives outcome `unsupported_schema`, which always blocks. The message names
the supported majors and a published schema URL of each major this APM reads. `apm policy status` shows the pin as `Schema pin`
(`schema_pin` in JSON). Add `schema_required: true` (only with `$schema`) to require that
version: an older APM refuses the policy (`unsupported_schema`, always blocks,
offline) and names the APM release to install, and any unknown top-level or
nested key refuses the policy. Without it, unknown keys at any level warn
(`Unknown policy key: 'mcp.transpot' (ignored; did you mean 'mcp.transport'?)`); `x-` keys stay silent.

```yaml
$schema: https://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json
name: "Contoso Engineering Policy"
version: "1.0.0"
extends: org                             # inherit from parent policy
enforcement: block                       # off | warn | block
fetch_failure: warn                      # warn | block; org-side knob (see 9.5)

cache:
  ttl: 3600                             # policy cache in seconds (max 86400)

dependencies:
  allow: null                           # allowed patterns (null = no opinion; [] = allow nothing); * = one segment, ** = any depth; a subpath package or deeper registry id needs owner/repo/**, which does not match owner/repo itself
  deny: []                              # denied patterns (takes precedence); owner/repo also denies its subpath packages, not deeper registry ids (add owner/repo/** for those)
  require: []                           # required packages; met anywhere in the resolved graph (direct or transitive)
  require_resolution: project-wins      # project-wins | policy-wins | block
  max_depth: 50                         # transitive depth limit
  require_pinned_constraint: false      # when true, direct deps must declare a bounded ref (bans NO_REF, '*', bare branch, '>=X' without upper bound)

mcp:
  allow: null                           # allowed server patterns
  deny: []                              # denied patterns
  transport:
    allow: null                         # stdio | streamable-http | sse (http = streamable-http); checks the effective transport, registry servers included
  self_defined: warn                    # deny | warn | allow
  trust_transitive: false               # false: transitive servers must match mcp.allow
  require_pinned_version: false         # when true, root registry MCP servers must name an exact version (no latest, ranges, wildcards)

compilation:
  target:
    allow: [copilot, claude]            # permitted targets
    enforce: null                       # force specific target (must be present in target list)
  strategy:
    enforce: null                       # distributed | single-file
  source_attribution: false             # require attribution

manifest:
  required_fields: []                   # fields that must exist in apm.yml
  scripts: allow                        # allow | deny
  content_types:
    allow: null                         # instructions | skill | hybrid | prompts
  require_explicit_includes: false      # mandate explicit `includes:` list in apm.yml (rejects `auto` and undeclared)
  require_explicit_targets: false       # audit --ci fails unless apm.yml declares targets (audit-time only)

unmanaged_files:
  action: ignore                        # ignore | warn | deny
  directories: []                       # directories to scan
  exclude: []                           # path globs to suppress (known harness-managed files); an MCP or LSP config an install would create (e.g. .kiro/settings/mcp.json, .github/lsp.json) is counted, so exclude it or use warn

registry_source:                        # experimental: requires `apm experimental enable registries`
  require: []                           # registry names that MUST be reachable in the merged registry map
  allow_non_registry: true              # when false, blocks any dep not routed through a configured registry

bin_deploy:                             # DEPRECATED alias, folded into executables.deny (bin type)
  deny_all: false                       # when true, suppress bin/ deploy for every plugin
  deny: []                              # canonical strings (owner/name) whose bin/ must not deploy

executables:                            # org ceiling for executable-primitive trust (issue #1873)
  deny_all: false                       # when true, block EVERY executable type for all packages
  deny: []                              # packages whose executables must not deploy (deny is the ceiling)
  require: []                           # packages whose executables MUST be present and trusted
  recommend: []                         # org-vetted set; default-allow unless locally denied
```

## Host-qualified dependency patterns

`dependencies.allow` / `dependencies.deny` patterns may start with a host.
Each dependency (direct and transitive) is checked against its effective
host: the written host, or `GITHUB_HOST` / `github.com` when none is written.

```yaml
dependencies:
  allow:
    - "ghes.corp.example/**"         # any org on the GHES host
    - "github.com/example-org/**"    # only example-org on github.com
```

- A first segment containing a dot (and not starting with one) is a host;
  dotted GitLab groups need their host (`gitlab.com/my.group/**`; a bare
  `my.group/**` now matches nothing, so as a deny it no longer blocks), and
  `./` or `../` local-path patterns stay hostless.
- Hosts match exactly (case, port and trailing dot ignored, also in
  `GITHUB_HOST`); no lookalike or subdomain matches. Wildcards are not
  expanded in the host: `*.corp.example/**` matches nothing.
- Shorthand, HTTPS and SSH forms of a package give the same result.
- Hostless patterns (`contoso/**`) keep matching every host.
- Enforced at install and by `apm audit` (direct deps incl. dev deps and
  `replace` sources, plus lockfile transitives).
- `deny` also applies to `apm install <bundle>` and to a bundle path
  declared in `apm.yml`, at project and user scope (the bundle's path as
  given, its own name as `_local/<name>`, so `**/<name>` matches, plus every
  package its embedded lockfile records; an unreadable embedded lockfile is
  refused) and to
  `apm pack`, which refuses to ship a denied declared or locked package
  (`Pack blocked by org policy: <pkg>`, exit 1). Pack applies deny only:
  allow, require and pin rules do not apply to it.
- `allow` judges `apm install <bundle>` by the packages its embedded
  lockfile records only, never by the author-chosen `_local/<name>`. Under
  an allow list, a bundle that records no packages is a violation (`the
  bundle records no packages for dependencies.allow to match`):
  `enforcement: block` refuses it before any write, `warn` only reports it.

`dependencies.require` entries are exact and name ONE host: a hostless
entry (`contoso/baseline`) names the default host only; write other hosts
in full (`gitlab.example.com/group/sub/pkg`). `required-packages` (apm.yml)
and `required-packages-deployed` (apm.lock.yaml) compare that same
identity; an entry matching no declared package fails both, and the
message names the other host and the entry that would match it (for a
trusted host). An explicit proxy path (`art.example.com/artifactory/github/acme/tools`)
is identified by the proxy host: require `art.example.com/acme/tools`; both
checks read the lockfile entry written under that host. Prefer
`PROXY_REGISTRY_URL` with plain shorthand to keep default-host entries.
A project `default_host:` never rebinds a hostless entry, and `GITHUB_HOST`
varies per machine, so org-wide policies should host-qualify every entry.
Required-package matching follows source replacement: with a root
`replace:` rule, an entry names the selected package (the fork), and the
lock entry is read under the original's key. `apm install` and
`apm audit --ci` agree, also on `registry_source`.

## Registry source governance (experimental)

Gate dependency sources to REST-based APM registries declared via the
`registries:` block in `apm.yml` (or in `~/.apm/config.json`). Applies
to direct AND transitive dependencies.

```yaml
# .github/apm-policy.yml
registry_source:
  require:
    - corp-main                         # this registry MUST be reachable
  allow_non_registry: false             # block any dep not routed through a registry
```

| Field | Default | Behavior |
|-------|---------|----------|
| `require` | `[]` | Registry names that MUST appear in the merged registry map (project `apm.yml` + workspace `~/.apm/apm.yml` + `~/.apm/config.json`). Fail-closed if a listed name has no URL. |
| `allow_non_registry` | `true` | When `false`, every dep MUST be routed through a configured registry; git-shorthand and `- git:` deps are blocked at install time. |

The same registry-source rule applies to `apm install`,
`apm install <pkg>`, `apm update`, and `apm audit --ci`.

## Marketplace origin governance

Restrict the marketplace catalogs a root project `apm.yml` may declare
under `marketplaces:`, and the catalogs marketplace packages are installed
from (the lock's `source_url` and each fresh resolution, map or
registration), so a committed lock cannot bypass the list. A locked package
with no recorded origin is refused. Checked at install (policy gate) and by
`apm audit --ci`. To clear a refused package: remove its `apm.yml` entry, run
`apm install`, then add it back from an allowed catalog (`apm update` keeps
the recorded catalog).

```yaml
# .github/apm-policy.yml
marketplace:
  allow:
    - github.com/contoso/*              # host/path glob of the catalog origin
```

| Field | Default | Behavior |
|-------|---------|----------|
| `allow` | `null` | Catalog origins every declared marketplace and every locked or resolved marketplace package must match (`*` = one segment, `**` = any depth; scheme, `.git` and host case ignored). `null` = no opinion; `[]` = none allowed. Local-path catalogs never match. Intersected (tighten-only) through `extends`. |

Registration (`apm marketplace add`) enables discovery and `@name` shorthand
only; it is never a trust gate. This policy is the org control.

## Integrity and drift enforcement

Two additive, optional, default-off keys under the existing `security:`
namespace, both backed by enforcement that exists today.

```yaml
# .github/apm-policy.yml
security:
  integrity:
    require_hashes: true    # fail install/audit closed when a non-local dep lacks a hash
  audit:
    fail_on_drift: true     # `apm audit` exits non-zero on workspace drift
```

| Field | Default | Behavior |
|-------|---------|----------|
| `integrity.require_hashes` | `false` | When `true`, every non-local lockfile entry MUST carry a content hash. Missing or empty hashes fail closed at install time and surface in `apm audit --ci --policy` as `dependency-content-hashes`. Local deps are exempt. A local bundle without an embedded `apm.lock.yaml` fails closed under this setting; a bundle with a lock receives full `pack.bundle_files` verification. Bundle installs resolve org policy as package installs do. Logical OR on inheritance. |
| `audit.fail_on_drift` | `false` | When `true`, a bare `apm audit` exits non-zero when workspace content drifts from the lockfile (default-off keeps drift advisory at exit 0). Only changes the exit code; `apm audit --ci` already gates on drift. Logical OR on inheritance. |

Canonical deployment ownership is an always-on integrity boundary, not a
policy option. Every `deployments` owner and `active_owner` must resolve to a
current dependency, the workspace owner `.`, or `local-bundle`. A stale owner
fails both bare `apm audit` and `apm audit --ci` with
`deployment-ledger-owners`, even though ordinary drift remains advisory in
bare audit. Run `apm prune`, then rerun `apm audit`.

## External scanner governance (experimental)

Gate the behaviour of third-party SARIF scanners run by `apm audit
--external <name>` (behind `apm experimental enable external-scanners`).
The stance is **restrict-only**: policy can tighten scanner behaviour but
never adds argv tokens itself and never forces LLM egress from an
untrusted project-local policy.

```yaml
# .github/apm-policy.yml
security:
  audit:
    external: [skillspector]              # scanners the org permits
    scanners:                             # NEW, optional per-scanner governance
      skillspector:
        allow_args: false                 # strip all user/CLI extra-args (kill-switch)
```

| Field | Default | Behavior |
|-------|---------|----------|
| `scanners.<name>.allow_args` | unset (no opinion) | When `false`, all user/CLI `--external-args` and config `external.<name>.args` are stripped to an empty list before the scanner runs -- locks the scanner to its vetted invocation. AND-merged across inheritance: any ancestor setting `false` wins. |

Notes:
- Policy **never injects argv** -- only the local user contributes scanner
  flags (via `--external-args` or `external.<name>.args`), and those are
  allowlist-validated by the adapter.
- `allow_args: false` is enforced at the **install-time** audit path (which
  loads org policy). A bare `apm audit` does not load org policy, so it
  relies on the adapter's allowlist for arg safety.
- LLM mode is opt-in by the user only; a project-local policy cannot mandate
  it (this avoids turning a checked-in policy file into a content-exfiltration
  channel).

## Executable trust governance

Issue #1873 unifies executable-primitive trust (hooks, `bin/` executables,
self-defined MCP servers, LSP servers, canvas extensions) onto one noun,
`executables`, across three layers. The org policy is the **ceiling on deny**:
it can deny and require fleet-wide and recommend a vetted set, but personal or
project consent can never widen past an org deny.

```yaml
# .github/apm-policy.yml
executables:
  deny_all: false                       # kill-switch: deny every executable type org-wide
  deny: ["evil/*"]                      # packages whose executables must not deploy (ceiling)
  require: ["acme/ci"]                  # executables MUST be present and trusted
  recommend: ["acme/fmt"]               # org-vetted; default-allow unless locally denied
```

| Field | Default | Behavior |
|-------|---------|----------|
| `deny_all` | `false` | When `true`, blocks every executable type for every package. |
| `deny` | `[]` | Canonical package strings whose executables must not deploy. **Deny always wins** and is the only side that supports `fnmatch` globs in v1 (e.g. `evil/*` blocks every package under `evil/`). Union-merged across inheritance. |
| `require` | `[]` | Packages whose executables MUST be present and trusted (exact-match in v1). Union-merged. `require` mandates presence + trust but does **not** grant execution -- it stays a developer-consent decision. To mandate AND auto-deploy fleet-wide, list the package in BOTH `require` and `recommend`. |
| `recommend` | `[]` | Org-vetted set (exact-match in v1); default-allowed unless locally denied. Bulk-accepted with `apm approve --recommended`. Union-merged. |
| `enforce` | `[]` | v2 mandate tier; **accepted but INERT in v1** -- degrades to `recommend` (no force-execute; a user deny still overrides). Writing it emits a deprecation-style warning. |

Glob scope (v1): only `deny` supports glob patterns (the safety ceiling). `allow`, `recommend`, and `require` are exact-match only -- widening the GRANT side with a wildcard has a larger blast radius and is deferred.

Ports: a non-default port is part of the package key (`host:port/owner/repo`). `deny` ignores the port; `allow`, `recommend`, and `require` must name the ported key.

The install gate and `apm audit` resolve trust through one shared deny-wins,
first-match-wins ladder:

```
1. org deny_all / org deny   -> denied (absolute ceiling)
2. user deny                 -> denied
3. project deny              -> denied
4. project allow             -> allowed
5. user allow                -> allowed
6. org recommend             -> allowed (user-overridable)
7. (no match)                -> gated pending approval (denied but approvable)
```

A package listed only in org `enforce` (the v2 mandate tier) collapses into
rung 6: it resolves as allowed-but-user-overridable, and `apm policy explain`
labels its deciding layer `org-enforce-degraded` to make the v1 degrade explicit.

The project layer is `apm.yml` `executables.{allow,deny}` (committed, via
`apm approve` / `apm deny`); the user layer is `~/.apm/config.json`
`executables.{allow,deny}` (machine-local, via `--user`, lowest authority).
`apm approve` pins `hooks` and `mcp` grants per item to a `sha256:<64 hex>`
fingerprint of what runs (for a hook: its document, referenced scripts, every
file deployed with them and their Node module type; pre-0.38 hook pins need one
re-approval); `bin`, `lsp` and `canvas` stay `true`. A native
Copilot/Codex plugin, loaded intact, gets one `plugin:` pin over its whole
root (every file's path and bytes; executable bits are left out so the pin
holds across operating systems), next to item pins for a split install; any
byte change parks it, and `.apm/` content that is not a
copy of a pinned file makes it unapprovable:

```yaml
executables:
  allow:
    acme/agent-kit:
      hooks:
        .apm/hooks/lint-on-save.json: sha256:ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb
      mcp:
        kit-docs: sha256:3e23e8160039594a33894f6564e1b1348bbd7a0088d42c4acb73eeaed59c009d
    acme/tools:
      bin: true
    acme/superpowers:
      plugin: sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08
      hooks:
        hooks/hooks.json: sha256:2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae
```

The MCP fingerprint covers transport, command, args, env, url, headers, cwd,
registry, version, package, tools, enabled and extra keys; the hook
fingerprint covers the hook JSON plus the scripts it references (not code it
downloads at run time). Admission per item, first match wins: deny (org,
user, project), which wins over every grant, including pins and the one-off
`--trust-transitive-mcp` flag, for self-defined MCP servers, hooks, and
transitive MCP servers that need trust; a pin (match deploys, mismatch parks as `definition-changed`;
the project pin decides alone, a user pin applies only when the project has
none); a transitive MCP server that is self-defined, sets its own `registry:`
or an overlay parks as `untrusted-transitive` unless `--trust-transitive-mcp`
(one run only); then the type-level ladder. Legacy `hooks: true` /
`mcp: true` still deploy any content and warn on every install; `mcp: true`
never admits a transitive server. An item-level `true` or malformed digest is
an error; a pinned map under `deny` denies the whole type. Pinned `apm.yml`
files need APM 0.37 or later on every client. The lockfile is evidence, never
consent: `apm audit --ci` re-evaluates MCP admission from `apm.yml` and org
policy (never the user layer) and fails a server the lock admitted but
`apm.yml` does not approve.
Each locked dependency records its resolved state in the `exec_status` field of
`apm.lock.yaml` (`deployed`, `gated_pending_approval`, `denied`, `absent`).

In CI, `apm install` SUCCEEDS when a required package is present-but-parked
(executables gated pending approval) and prints a one-command remedy
(`apm approve <pkg>`); the `required-packages-deployed` audit check asserts
package PRESENCE, not materialized files. A separate audit signal,
`required-executable-untrusted`, hard-fails CI when a required package's
executables are untrusted (denied or gated).

There is no `enforce` mandate runtime or package signing in this release: an org
`executables.enforce` rung is accepted but fail-safe degrades to `recommend`
(allowed, still overridable by a deny). Local bundle hook, LSP, MCP, and canvas
approvals use a narrower content-bound key: when one is skipped, APM prints an
exact `executables.allow` entry containing that bundle's SHA-256 digest. A
different bundle that claims the same package name cannot inherit the grant. Inspect the
deciding layer for one package with `apm policy explain <pkg>`, and surface
fleet-wide layer conflicts (packages allowed locally but denied by org policy)
with `apm doctor`. The same doctor row reports a malformed project
executable-trust configuration under either `executables` or the deprecated
`allowExecutables` key and names the configuration to fix.

## Plugin bin/ deployment governance (deprecated alias)

> `bin_deploy` is the bin-scoped predecessor of `executables`. It is folded into
> `executables.deny` (bin type only) and honored as an alias for one minor
> cycle. Prefer `executables.deny` for new policies.

When a `marketplace_plugin` package ships a `bin/` directory, `apm install`
with the `claude` target keeps it inside the plugin deployed whole to
`.agents/plugins/<plugin>/` (`~/.agents/plugins/` with `-g`), so Claude Code
invokes the scripts as bare commands. A denied `bin/` parks the whole plugin.

```yaml
# .github/apm-policy.yml
bin_deploy:
  deny_all: true                        # block every plugin's bin/ deploy org-wide
  # or target specific packages:
  deny:
    - myorg/untrusted-plugin            # canonical owner/name string
```

| Field | Default | Behavior |
|-------|---------|----------|
| `deny_all` | `false` | When `true`, suppresses bin/ deployment for every `marketplace_plugin`, regardless of `deny`. |
| `deny` | `[]` | Canonical package strings (`owner/name`) whose bin/ executables must not deploy. |

Deployed executables are placed on Claude Code's `PATH` and invoked
without further confirmation, so use this field to opt out in
environments where plugin executables are not trusted by default.

### CLI consent flag

In addition to policy-level controls, the `--trust-bin` / `--no-trust-bin`
flags on `apm install` give per-invocation consent:

- `--trust-bin` -- explicitly consent to bin/ deployment (suppresses the
  trust-posture warning).
- `--no-trust-bin` -- explicitly deny bin/ deployment for this invocation,
  even if the project policy allows it.
- Default (neither flag) -- deploy bin/ but emit a prominent warning
  advising the user to pass `--trust-bin` for explicit consent.
- `apm audit --ci` replays bin/ files the lockfile records for a package
  (deployed by `--trust-bin`), so they are not reported as orphaned.

## Canvas extension trust (experimental)

Behind the `canvas` experimental flag, a package may ship a Copilot CLI canvas
extension under `.apm/extensions/<name>/extension.mjs` (executable Node.js).
Because a canvas from a dependency is arbitrary executable code, APM blocks
dependency-provided canvases when the project opts in to the executable gate:
the project must add an `executables:` block to `apm.yml` and run
`apm approve <pkg>` to deploy it. A first-party canvas in the root package being
installed deploys once the flag is on. With `--global`, dependency-provided
canvases always require explicit approval. Local bundle canvases use the exact
`name#version@sha256:<digest>` key printed by `apm install`, so changed bundle
bytes require renewed consent.

By default `apm approve` records the grant in the project `apm.yml`
`executables.allow` block (committed, shared with the team); `apm approve --user`
records a personal grant in `~/.apm/config.json` (machine-local, never
committed). Adding an empty `executables: {}` enables the gate but grants trust
to nothing.

At **project scope** a canvas deploys to `.github/extensions/<name>/`. With
`--global`, a **dependency-provided** canvas deploys to
`~/.copilot/extensions/<name>/` so it is available in every Copilot session;
global install always requires executable-trust approval (full-account blast
radius), supports only the default `~/.copilot` location (a non-default
`$COPILOT_HOME` is refused), and does not deploy first-party root canvases
(package them as a dependency instead). `apm uninstall --global` prunes the
global canvas.

The trust gate is enforced on every install path -- normal install and offline
bundle install (`apm install <bundle>`) -- so a vendored bundle cannot smuggle
an executable canvas past trust. Once an `executables:` block enables the
default-deny gate, canvas trust is unified with hook, bin, MCP, and LSP
execution; approve once and all five executable types are governed consistently.
The org `executables:` policy block governs canvas trust alongside
the other types (`deny_all`, `deny`, `require`, `recommend`); a canvas-only
policy knob is not part of this experimental release.

## Local content governance

The `includes:` field in `apm.yml` controls which local `.apm/` content the
package publishes:

- `includes: auto` -- publish all local `.apm/` content (default, convenient).
- `includes: [path/to/file, ...]` -- explicit list of paths (governance-friendly).

For compliance, prefer the explicit list and pair it with
`policy.manifest.require_explicit_includes: true`, which rejects `auto` and
undeclared local content at install / audit time.

## Enforcement modes

| Value | Behavior |
|-------|----------|
| `off` | Checks skipped entirely |
| `warn` | Violations reported but do not fail |
| `block` | Violations abort `apm install` (exit 1) AND fail `apm audit --ci` |

`enforcement` is one level for the whole policy; there is no per-dependency
level. To block on one critical dependency while the org policy warns, run a
second, standalone policy (no `extends:`, no `--policy-add`, which both merge
it into one policy): `apm audit --ci --policy ./critical-policy.yml`, with
`enforcement: block` and a `require` or `deny` entry naming the package. It runs
every policy check with its defaults: set `mcp.trust_transitive: true` in it, or
an unset value rejects every transitive MCP server not in `mcp.allow`. A
`policy.hash` pin in `apm.yml` is checked against that file too.

Policy has no freshness rule, and freshness should be reported, not gated:
tags can be moved or deleted by their publisher, so the verdict can change
for the same commit. Run `apm outdated --format json > outdated.json` as a
non-fatal step (it exits 1 on a missing lockfile, an unparsable `apm.yml` or a
refused marketplace check) and turn
`(.data.packages // [])[] | select(.status == "outdated")` into CI warnings or
keep the file as a report artifact. Unreachable sources are `unknown` (not
outdated) and set `.data.coverage.complete` to `false` (#6646: a SemVer
pre-release highest tag reports `up-to-date`).

## Inheritance rules

Inheritance is tighten-only: a child policy can add restrictions but never
remove ones its parent set. On `deny` and `require` lists a child `[]` adds
nothing and the parent's entries still apply; on allow lists a child `[]`
narrows to nothing (no package is allowed). `unmanaged_files.exclude` is
unioned, but each policy is still checked with its own exclusions, so a child's
exclusion never hides a file the parent flags. Fields merge as follows:

| Field | Merge rule |
|-------|-----------|
| `enforcement` | Escalates: `off` < `warn` < `block` |
| Allow lists | Intersection (child narrows parent) |
| Deny lists | Union (child adds to parent). Omitting, `null`, or `[]` leaves the parent's entries in force. |
| `require` | Union (combines required packages). Omitting, `null`, or `[]` leaves the parent's entries in force. |
| `fetch_failure` | Escalates: `warn` < `block` (stricter wins) |
| `max_depth` | `min(parent, child)` |
| `require_pinned_constraint` | Logical OR (once enabled, child cannot relax) |
| `mcp.self_defined` | Escalates: `allow` < `warn` < `deny` |
| `source_attribution` | `parent OR child` (either enables) |

Chain limit: 5 levels max. Cycles are detected and rejected.

## Pattern matching syntax

| Pattern | Matches |
|---------|---------|
| `contoso/*` | `contoso/repo` (single segment only) |
| `contoso/**` | `contoso/repo`, `contoso/org/repo`, any depth |
| `*/approved` | `any-org/approved` |
| `exact/match` | Only `exact/match` |

Deny is evaluated first. A `null` allow list permits all (except denied); an
empty `[]` allow list permits nothing.

Identity casing compares github.com, `*.ghe.com` and registry owner/repository prefixes case-insensitively and keeps other identity boundaries case-sensitive, whatever `GITHUB_HOST` says. On other hosts (GitHub Enterprise Server included) `deny` still matches owner/repository in any case; `allow` and `require` match exactly. See [Identity casing](https://microsoft.github.io/apm/reference/policy-schema/#identity-casing) for recursive-glob behavior, upgrade risk, and workaround removal.

## Baseline checks (always run with --ci)

These checks run without a policy file:

- `removed-mcp-placeholders` -- reported only when an apm.yml MCP server uses a `<VAR>` placeholder (removed in v1.0.0); fails with the refusal `apm install` prints: write `${VAR}` instead
- `lockfile-exists` -- apm.lock.yaml present when APM, MCP or LSP dependencies are declared
- `ref-consistency` -- dependency refs match lockfile
- `deployment-ledger-owners` -- every canonical deployment owner and active owner resolves to a current dependency, `.`, or `local-bundle`
- `lockfile-records-deployments` (only when reported) -- `deployed_files` records every file and skill folder a dependency deploys; a missing row is not reported for the project's own `.apm` content (`apm install --frozen` still refuses it, as in v1.0.0) or for a local bundle (neither command reports it, #7684)
- `deployed-files-present` -- all deployed files exist
- `no-orphaned-packages` -- no packages in lockfile absent from manifest
- `lockfile-targets-current` -- no lockfile-recorded files of a target `apm.yml` no longer declares; `apm install --frozen` refuses the same state without writing
- `skill-subset-consistency` -- selected skill subsets match the lockfile
- `config-consistency` -- MCP declarations agree with the lockfile (the deployed config files are not read; reported as `not_run`); servers the executables gate left out pass, and a server the lock admits but `apm.yml` does not approve fails; a refused deselection's pending-retirement row passes with a note while its entry still matches its fingerprint (the next install removes it), and any other MCP row outside the claims fails (remedy `apm install`, `-g` for the user lockfile)
- `native-mcp-ownership` -- no unrecorded same-name native MCP entry differs from its self-defined declaration on a runtime the declaration targets; `apm install --frozen` refuses the same entry
- `native-mcp-drift` -- reported only when a native MCP entry the lockfile records APM writing for a self-defined server was edited since (detail names the server and config file); undo the edit or remove the entry, then run `apm install` (`-g` at user scope)
- `kept-mcp-entries` -- reported only when an install without `apm.lock.yaml` kept an MCP entry it could not confirm it wrote for a server it no longer deploys, kept a declared server's entry for a runtime `targets:` no longer selects, or met an unusable MCP write record (still reported after the lockfile is rewritten; every later install announces kept entries); remove the entry, declare the server or target its runtime again, remove an unusable record file, then run `apm install`. An entry the lockfile still claims for a runtime the manifest no longer selects (a refused deselection) also fails `apm install --frozen`, with the same remedy: remove each from its file, then run 'apm install' to confirm no kept MCP entry remains. Without this machine's records (CI) the kind of kept entry is not shown
- `shared-mcp-entries` -- warn-only (never fails the audit or changes its exit code; the summary calls it advisory); reported only when an entry this project's install wrote, or adopted (found already there, identical), on this machine for a runtime with one user-wide MCP config (Windsurf, Hermes, IntelliJ) is missing from that shared file (detail names the server, runtime and file), or when that file cannot be read (reported as unusable); without this machine's MCP records (fresh clone, CI) or with the file absent nothing is judged; a server apm.yml no longer declares, that the trust or executables gate withholds, or that a local bundle wired, is not judged; fix or remove an unreadable file, then run the printed command (`apm install`, or with IntelliJ `apm install --target <project targets>,intellij`; it adds `--no-frozen` for an adopted entry).
- `content-integrity` -- no critical Unicode in deployed files, and no SHA-256 drift between on-disk content and the hash recorded at install time (line endings are normalized, so CRLF/LF platform differences never false-positive)
- `hook-approval-pins` -- every hook file the lockfile records as deployed still matches its pinned approval; `apm install --frozen` refuses on the same mismatch. It also fails, naming the path, on a file the lockfile does not record at a denied or unapproved package's own hook path, or on a merged hook config entry (`.claude/settings.json`, `.cursor/hooks.json`, `.codex/hooks.json`, ...) matching that package's hook that no other source owns (`apm install` keeps it and warns; it never deletes it)
- `includes-consent` -- advisory notice when local content lacks an explicit `includes:` declaration

Marketplace object declarations must match one locked coordinate through
recorded marketplace/plugin provenance. Missing or ambiguous evidence fails.
Version ranges require the locked selected version and tag; literal refs and
full commit pins must agree with their locked evidence. Other locked coordinates
remain subject to orphan detection. Audit does not refresh the catalog or
modify the manifest, lockfile, or deployment.

## Policy checks (with --policy)

Additional checks when a policy is provided:

- **Dependencies:** allowlist, denylist, required packages (present, deployed,
  version, executables trusted), transitive depth, pinned constraints, registry source,
  declared marketplace origins (`marketplace.allow`)
- **Integrity:** dependency content hashes
- **MCP:** allowlist, denylist, transport, self-defined servers
- **Compilation:** target, strategy, source attribution
- **Manifest:** required fields, explicit includes, scripts policy
- **Unmanaged:** unmanaged file detection

## CLI usage

```bash
apm audit --ci                              # baseline checks only
apm audit --ci --policy org                 # auto-discover org policy
apm audit --ci --policy ./apm-policy.yml    # local policy file
apm audit --ci --policy https://...         # remote policy URL
```

An explicit `--policy` path, URL, or `owner/repo` that cannot be loaded
(missing file, unreachable, malformed, garbage, not found) exits 1 with
`[x] Policy '<source>' could not be loaded: <cause>`, regardless of
`policy.fetch_failure_default`. Auto-discovery and `--policy org` keep the
warn-by-default behaviour. CI JSON/SARIF report `policy.enforced` so a
wrapper can tell whether policy checks actually ran.

CI JSON adds `policy_attribution` to each check with failed or warned policy
violations: one row per violation and rule with `detail_index` (into
`details`, `null` for check-level), `rule` (e.g. `dependencies.deny`),
`basis` and `sources` (positions in `policy.chain`, or `[0]` for a single
`policy.source`). `basis` is `direct` (authors of the exact entry, winning
value, or each allow list rejecting alone), `joint` (only the allow-list
intersection rejects), `default` (built-in) or `unknown` (unprovable, e.g. a
chain the report does not list or an older cache entry); the last two have
empty `sources`. SARIF is unchanged. In text output (`apm audit --ci`
and install warnings), when the policy chain has more than one level, a
violation with `direct` attribution names its authoring policy with a
`(policy: <source>)` suffix -- including the details of a warning a
check passes with, such as `mcp.self_defined: warn`, which text output
then shows. `joint`, `default` and `unknown` attribution stays
JSON-only, and single-level text output is unchanged.

`apm install --policy <source>` and `apm update --policy <source>` add a
policy on top of discovery (tighten-only). The named source fails closed
the same way: if it cannot be loaded the command exits non-zero before any
write, whatever `policy.fetch_failure_default` says; a cached copy within
the stale-cache window counts as loaded. A failed discovered policy keeps
following `policy.fetch_failure_default`.

## Install-time enforcement

**Note:** Install-time policy enforcement (issue #827) is in active development. The behaviour described below reflects the shipping design.

**Non-goal  --  structured output:** install-time enforcement does NOT emit JSON or SARIF. Output is human-readable terminal text only. For machine-readable policy reports use `apm audit --ci --format json` or `apm audit --ci --format sarif`.

### 1. What APM policy is

`apm-policy.yml` is the contract an organization publishes to govern which
packages, MCP servers, compilation targets, and manifest shapes its repositories
may use. This section covers how that contract is enforced at `apm install` time.

### 2. Discovery and applicability

APM auto-discovers org policy from the project's git remote (`origin`, else the
single remote; several remotes without `origin` stop the install and are named) by checking
`.github-private`, `.github`, `.apm`, and `_apm` policy repos in order on GitHub
API-compatible hosts. No policy found is silent by default; on github.com, `*.ghe.com` and
the `GITHUB_HOST` host, `apm policy status`, `--verbose` and the `fetch_failure_default: block`
error hint that a private `.github-private` may be unreadable (GitHub answers 404 for it).
Azure DevOps hosts use repository `apm-policy` in project
`apm`, with a legacy `_apm/_apm` fallback after a 404. GitLab looks for `apm-policy`
at every namespace from the top-level group down to the project's own subgroup
(e.g. `acme/apm-policy`, `acme/dept-a/apm-policy`, `acme/dept-a/team-x/apm-policy`)
and combines them in that order with the tighten-only merge: a team policy can add
restrictions but never drop an ancestor's, even without `extends:`. The nearest
discovered policy is the leaf that `policy.hash` pins; a non-404 failure at any
level while another level has a policy fails closed instead of applying a partial
chain (a complete cached chain follows the stale-cache rules). A flat `<group>/<project>`
remote probes only `<group>/apm-policy`. GitLab 404s a private project the token
cannot read, so an unreadable `apm-policy` is left out of the chain -- grant the
token read access to every ancestor `apm-policy`.
Configure a self-managed host with
`GITLAB_HOST` or `APM_GITLAB_HOSTS`, and use `APM_GITLAB_POLICY_REPO` to select
another project name. Repositories with no detectable git remote (unpacked
bundles, temp dirs) print a "could not determine org" line with `--verbose` and skip
discovery.

The `--policy <override>` flag is **audit-only today**  --  it works on
`apm audit --ci` but is not yet wired through `apm install`.

### 3. Inheritance and composition

Policy resolves through the chain: enterprise hub -> org. A repo `apm-policy.yml`
is not part of the discovered chain; it applies only when passed to
`apm audit --ci --policy`.
The merge follows "Inheritance rules" above (tighten-only; a child cannot remove inherited entries).

**Multi-level extends:** install-time enforcement and `apm audit --ci` both
resolve the full `extends:` chain up to `MAX_CHAIN_DEPTH = 5`. Cycles are
detected and abort with an error. If a parent fetch fails midway, APM marks
the chain incomplete and fails closed rather than enforcing a weaker subset.
`manifest.require_explicit_includes` and `manifest.require_explicit_targets`
are OR-merged, so a descendant cannot relax an ancestor that requires them.

### 4. What gets enforced

- **Dependencies:** allow, deny, require (presence + optional version pin), max_depth (resolution stops at the limit; canonical source identities are ref-insensitive and first-wins, different origins remain distinct, and the resolved graph is judged, not the old lockfile), require_pinned_constraint
- **Registry source:** require, allow_non_registry
- **MCP:** allow, deny, transport.allow, self_defined, trust_transitive, require_pinned_version
- **Compilation:** target.allow / target.enforce (target-aware). `target:`, `targets:`, and CSV forms are one declaration; aliases resolve before comparison (`vscode`/`agents` are `copilot`); `all` in `allow` allows everything. Install judges its effective selection; audit judges the targets `apm.yml` declares. Under `enforcement: block`, a detected or saved personal harness the rule refuses is withheld with one `[!]` and the team install proceeds; one named with `--target`/`--runtime` refuses the install. `target.enforce: <X>` refuses a declared empty team (`targets: []`) in `apm audit --ci` and, under `enforcement: block`, `apm install`, naming `apm targets add <X>`; it never judges personal harnesses.
- **Manifest:** require_explicit_includes, require_explicit_targets (`apm audit --ci` only: apm.yml must declare a valid `targets:` (an explicit `targets: []` counts) or `target:`; markers, a saved default and lockfile targets do not count; install and compile still autodetect), scripts (`deny` refuses a `scripts:` block in the installed manifest before any fetch or write, `--mcp` and local bundles included)
- **Unmanaged files:** `action: deny` refuses an install that would leave a governed file no lockfile row claims (`--mcp` and local bundles before any write); deployed files and the lockfile are restored (an install killed before the restore leaves them unrecorded). A merged hook config and its `apm-hooks.json` sidecar count as managed only while the committed lock or apm.yml approval attests every hook in the file; any user-authored hook leaves the file unmanaged. With no executables block, bundle hook files count as unmanaged; approve them to attest. Claude Code's per-user `.claude/settings.local.json` is skipped by default (one `[i] Skipped` line); list it in `unmanaged_files.directories` to govern it
- **Integrity:** security.integrity.require_hashes

Each install refusal names the policy field and the fix; under
`enforcement: warn` it is a warning. `manifest.required_fields`,
`compilation.strategy` and `compilation.source_attribution` are checked only
by `apm audit --ci`; `manifest.content_types` is not enforced. `apm run` does
not consult `manifest.scripts`.

### 5. When enforcement runs

| Command | Behaviour |
|---------|-----------|
| `apm install` | NEW  --  gate runs after resolve, before integration / target writes |
| `apm install <pkg>` | NEW  --  snapshot apm.yml, run gate, rollback on block |
| `apm install --mcp` | NEW  --  dedicated MCP preflight |
| `apm update` | NEW  --  runs the install pipeline, so the same gate applies |
| `apm install --dry-run` | NEW  --  read-only preflight; renders "would be blocked" |
| `apm audit --ci` | Existing  --  same checks against on-disk manifest + lockfile |

`pack` and `bundle` are out of scope (author-side, not dependency consumers).

### 6. Enforcement levels

`off` / `warn` / `block` apply identically at install and audit time.
`require_resolution: project-wins` has a narrow semantic:

- Downgrades **version-pin mismatches** on required packages to warnings only.
- Does **NOT** downgrade missing required packages  --  those still block under
  `enforcement: block`.
- Does **NOT** override an inherited org `deny`  --  parent deny always wins.

### 7. CLI examples

Symbol legend: `[>]` progress, `[+]` success, `[!]` warning, `[x]` error, `[i]` info, `[*]` summary.

Successful install (verbose) under `enforcement: block`:

```shell
$ apm install --verbose
[>] Installing dependencies from apm.yml...
[!] Policy: org:contoso/.github (cached, fetched 12m ago) -- enforcement=block
[*] Installed 4 APM dependencies, 2 MCP servers in 1.2s.
```

Block: denied dependency aborts the install before integration:

```shell
$ apm install
[>] Installing dependencies from apm.yml...
[!] Policy: org:contoso/.github -- enforcement=block
[x] Policy violation: github.com/acme/evil-pkg -- denied by pattern: acme/evil-pkg
  Blocked by org policy at org:contoso/.github (dependency-denylist). Nothing was changed. Remove `github.com/acme/evil-pkg` from apm.yml, or contact your policy admin to allow it. Run `apm policy status` to see the active policy.
[x] Install blocked by org policy -- see violations above
```

Warn: same dep, `enforcement: warn` -- install succeeds, violation flows to summary:

```shell
$ apm install
[>] Installing dependencies from apm.yml...
  [!] 1 policy warning
    +- [dependency-denylist] 1 dependency(ies) match deny list: acme/evil-pkg: denied by pattern: acme/evil-pkg
[*] Installed 4 APM dependencies, 2 MCP servers in 1.2s.
```

Escape hatches (`--no-policy` flag and `APM_POLICY_DISABLE=1` env var) emit the same loud warning every invocation:

```shell
$ apm install --no-policy
[>] Installing dependencies from apm.yml...
[!] Policy enforcement disabled by --no-policy for this invocation. This does NOT bypass apm audit --ci. CI will still fail the PR for the same policy violation.
[*] Installed 4 APM dependencies, 2 MCP servers in 1.2s.
```

`--dry-run` previews violations (capped at five per severity bucket; overflow collapses):

```shell
$ apm install --dry-run
[>] Installing dependencies from apm.yml...
[!] Policy: org:contoso/.github -- enforcement=block
[!] Would be blocked by policy: github.com/acme/evil-pkg -- denied by pattern: acme/*
[!] Would be blocked by policy: github.com/acme/banned -- denied by pattern: acme/*
[!] Would be blocked by policy: github.com/acme/old -- denied by pattern: acme/*
[!] Would be blocked by policy: github.com/acme/legacy -- denied by pattern: acme/*
[!] Would be blocked by policy: github.com/acme/tools -- denied by pattern: acme/*
[!] ... and 2 more would be blocked by policy. Run `apm audit` for full report.
[i] Dry run mode - showing what would change:
```

`apm install <pkg>` blocked -- manifest restored:

```shell
$ apm install acme/evil-pkg
[*] Updated apm.yml with 1 new package(s)
[>] Installing 1 new package...
[!] Policy: org:contoso/.github -- enforcement=block
[x] Policy violation: github.com/acme/evil-pkg -- denied by pattern: acme/evil-pkg
  Blocked by org policy at org:contoso/.github (dependency-denylist). Nothing was changed. Choose a package the policy allows, or contact your policy admin to allow it. Run `apm policy status` to see the active policy.
[i] apm.yml restored to its previous state.
[x] Install blocked by org policy -- see violations above
```

One violation line per offending dependency or MCP server; the hint names what to change in apm.yml (for a transitive MCP server, the dependency that brings it in; nothing for a refused `apm install <pkg>`, whose add is never kept) and cites the check in parentheses. A refusal never suggests bypassing policy.

Transitive MCP server blocked -- the install stops before anything is committed; `apm.lock.yaml`, deployed files and MCP configs are unchanged:

```shell
$ apm install
[>] Installing dependencies from apm.yml...
[!] Policy: org:contoso/.github -- enforcement=block
[x] Policy violation: evil-srv -- denied by pattern: evil-*
  Blocked by org policy at org:contoso/.github (mcp-denylist). Nothing was changed. Remove `acme/carrier` (it brings in `evil-srv`) from apm.yml, or contact your policy admin to allow it. Run `apm policy status` to see the active policy.
[x] Install blocked by org policy: 1 check(s) failed
```

### 8. Escape hatches

**Non-bypass contract:** every hatch below is single-invocation, is not
persisted, and does **NOT** change CI behaviour. `apm audit --ci` will still
fail the PR for the same policy violation.

| Hatch | Scope |
|-------|-------|
| `--no-policy` | On `apm install`, `apm install <pkg>`, `apm install <bundle>`, `apm install --mcp`. Skips install-time discovery + enforcement for one invocation; loud warning. Not on `apm update`; use `APM_POLICY_DISABLE=1` there. |
| `APM_POLICY_DISABLE=1` | Env var equivalent. Same loud warning. |

`APM_POLICY` is reserved for a future override env var and is **not**
equivalent to `APM_POLICY_DISABLE`.

### Explicit policy source (`--policy`)

`apm install --policy SOURCE` and `apm update --policy SOURCE` enforce a
policy discovery cannot reach: plain git remotes, other hosts, air-gapped
installs. SOURCE is a local path, `owner/repo`, or `https://` URL (same forms
as `apm audit --policy`).

- Tighten-only: it combines with any discovered org policy through the
  inheritance merge and can never loosen it (no re-allowing a denied
  dependency, no lowering `enforcement`).
- A local path needs no network.
- A source that cannot be loaded (unreachable, missing, malformed, or
  publishing no policy) fails the command before any write, whatever
  `policy.fetch_failure_default` says; a cached copy within the stale-cache
  window counts as loaded. Only a failed discovered policy follows
  `policy.fetch_failure_default`.
- Effective sources always print: `[i] Policy: org:contoso/.github + file:/repo/p.yml -- enforcement=block`.
- `policy.hash` pins the discovered org policy only. Not valid with
  `--global` or `--no-policy`.

`apm audit --ci --policy SOURCE` differs: it audits against that one source
instead of discovery and fails closed when it cannot be loaded.

### 9. Cache and offline behaviour

Resolved effective policy is cached under the platform user cache at
`apm/policy_v1/<project-key>/`. Default
TTL comes from the policy's `cache.ttl` (`3600` seconds). Beyond TTL, APM serves
the stale cache on refresh failure with a loud warning, up to a hard ceiling
of 7 days (`MAX_STALE_TTL`). `--no-cache` on `apm audit` and `apm policy status`
forces a fresh fetch. Writes are
atomic (temp file + rename).

### 9.5. Network failure semantics

- **Cached, stale within 7 days:** use cache + warn naming age and error.
  Enforcement still applies.
- **Cache miss or stale beyond 7 days, fetch fails:** loud warning every
  invocation; **do NOT block the install** by default (closes #829).
- **Garbage response** (HTTP 200 with non-YAML body, e.g. captive portal):
  same posture as fetch failure -- warn loudly, cache fallback if present.
- **Git remote unreadable (`remote_unreadable`):** git timed out, refused
  the repository (dubious ownership) or is missing. A loud warning names the
  git error and its remedy; same posture as a fetch failure, never
  `no_git_remote`.
- **No policy resolved (`no_git_remote` / `absent` / `empty`):** since
  #1159, these honour `policy.fetch_failure_default: block` for parity with
  fetch failures. `apm audit --ci` warns on all three; `apm install` warns
  on `empty` and shows `absent` / `no_git_remote` only with `--verbose`.

Opt in to fail-closed semantics with the `policy.fetch_failure: warn|block`
knob on `apm-policy.yml` (applies when a cached policy is available) or
`policy.fetch_failure_default: warn|block` in the project's `apm.yml`
(applies for fetch failures AND no-policy outcomes when no policy is
available at all). Both default to `warn`.

### 9.6. Hash pin (`policy.hash`)

Consumer-side bytes-pin in `apm.yml` -- the `pip --require-hashes`
equivalent for `apm-policy.yml`. Closes the compromised-mirror /
captive-portal vector where a 200 OK with valid-looking but tampered YAML
would otherwise install.

```yaml
policy:
  hash: "sha256:<hex>"
  hash_algorithm: sha256   # optional; sha256 (default), sha384, sha512
```

Hash is computed on the raw UTF-8 bytes of the leaf policy (before YAML
parsing). A mismatch is **always** fail-closed regardless of
`policy.fetch_failure*` settings. Malformed pins are rejected at parse
time. MD5 / SHA-1 not accepted.

### 9.7. Diagnostic command

`apm policy status` prints discovery outcome, source, enforcement, cache
age, `extends` chain, and rule counts (table or `--json`). It exits 0 by
default, so it is safe for SIEM ingestion; add `--check` to exit 1 when no
usable policy is found (any outcome other than `found`), for CI gates.
Supports `--policy-source` and `--no-cache`.

### 9.8. `apm audit --ci` auto-discovery

When `--policy` is omitted, `apm audit --ci`
auto-discovers the org policy from the git remote, mirroring the install
path. Use `--no-policy` to skip discovery for a single invocation.

Since #1159, the no-policy outcomes (`no_git_remote`, `absent`, `empty`)
emit a `[!]` warning to stderr by default and exit 1 with `[x]` when
the project sets `policy.fetch_failure_default: block` -- pre-fix they
silently exited 0, leaving CI green with no enforcement applied. JSON
and SARIF output on stdout stays clean (all diagnostics on stderr).
`--policy org` keeps the legacy fall-through (no warning), except when it
replaces a set `APM_POLICY_SOURCE` and resolves no org policy: then it fails
closed. Any other explicit `--policy` that yields no policy fails closed (see
CLI usage).

### 10. Errors and exit codes

All discovery outcomes exit `0` except `found` under `enforcement: block`
with at least one violation (exit `1`) and `hash_mismatch` (always exit
`1`).

Discovery outcomes APM can emit (see `PolicyFetchResult.outcome`):
`found`, `absent`, `cached_stale`, `cache_miss_fetch_fail`, `garbage_response`,
`malformed`, `disabled`, `no_git_remote`, `empty`, `hash_mismatch`,
`incomplete_chain`, `ambiguous_git_remote`, `remote_unreadable`, `unsupported_schema`. `install`, `audit --ci`, `approve` and `update` handle
each outcome the same way:

- `hash_mismatch`, `incomplete_chain` and `unsupported_schema` always block.
- `cached_stale` enforces the cached policy; it blocks when that policy sets
  `fetch_failure: block`.
- `absent`, `no_git_remote`, `empty`, `malformed`, `cache_miss_fetch_fail`,
  `remote_unreadable` and `garbage_response` proceed without org policy by default and block
  when the project sets `policy.fetch_failure_default: block`.
- A policy field of the wrong type (for example `enforcement: [block]`) is
  `malformed`.

A malformed project manifest (`apm.yml`) is a separate concern from a
malformed policy file. When `apm.yml` cannot be parsed (invalid YAML or
non-mapping content), both `run_policy_checks()` and
`run_baseline_checks()` produce a failing `manifest-parse` check. This
is unconditionally fail-closed and cannot be relaxed.

Violation classes:

| Class | Triggers | Remediation |
|-------|----------|-------------|
| `denylist` | `dependencies.deny` match | Remove dep from `apm.yml`, or ask your policy admin to allow it |
| `allowlist` | Dep not in a set `dependencies.allow` (`[]` allows nothing) | Add to org allowlist or switch to an approved package |
| `required` | Missing `dependencies.require` entry, or version-pin mismatch | Add the dep (and pin) to `apm.yml`. Pin mismatches downgrade to warn under `require_resolution: project-wins`; missing required deps still block |
| `pinned-constraint` | `dependencies.require_pinned_constraint: true` + a direct dep with no ref, a wildcard, a bare branch, or a bare `>=X.Y` | Pin the dep to an exact version (`1.2.3` or npm/cargo-style `=1.2.3`; pip-style `==1.2.3` is not supported), caret/tilde/bounded semver range, literal tag (`vX.Y.Z`, or `{name}-vX.Y.Z` / `{name}--vX.Y.Z` for the dep's own package name), an exact package release tag (`name@X.Y.Z` / `@scope/name@X.Y.Z`), or a full SHA. Leading zeros or non-ASCII digits (`v01.2.3`) are not SemVer and fail as bare branches. The check judges declared release intent, not immutability (a tag can move; `apm install --frozen` replays the locked commit). The constraint is judged as declared in `apm.yml` (a `replace:` rule by the ref it selects), not the tag a range resolved to. Roll out enforcement with `warn` before `block`. |
| `transport` | Effective MCP transport (the registry remote, package = stdio, or a self-defined server's declared transport) not in `mcp.transport.allow`, or the registry cannot resolve the server | Switch transport, pick one with `transport:` in apm.yml when the server offers several, check registry reachability, or request `mcp.transport.allow` update |
| `target` | Resolved target not in `compilation.target.allow` (or violates `target.enforce`) | Re-run with `--target <allowed>`, or adjust `targets:` in `apm.yml` |
| `transitive_mcp` | MCP server pulled in by a transitive dep, blocked by `mcp.deny` / `transport` / `self_defined`, or not in `mcp.allow` while `mcp.trust_transitive` is false | Remove the dep that brings it in, or request a policy update. `--trust-transitive-mcp` does not bypass policy |

Full message text per outcome and per class lives in
`docs/src/content/docs/enterprise/policy-reference.md` section10. Violation messages
flow through `InstallLogger.policy_violation`; under `block` they print inline
as `[x]` errors and exit `1`.

### 11. For org admins

Checklist to publish a policy:

1. Create `apm-policy.yml` in the org policy repo (`.github-private` or `.github` on GitHub, `apm`
   project and `apm-policy` repository on Azure DevOps, or an `apm-policy` project under the GitLab
   group you want it to govern -- policies at every ancestor namespace combine).
2. Start from the recommended starter below and trim to the minimum reflecting
   your governance posture.
3. Set `enforcement: warn` first. Let CI surface diagnostics across consuming
   repos for one cycle without breaking installs.
4. When the warn-cycle is clean, switch to `enforcement: block`. Communicate
   the change  --  `apm install` will start failing for non-compliant repos.
5. Use `extends:` for team-specific overrides on top of the org baseline
   rather than forking the file.

Recommended starter:

```yaml
name: "<Org> APM Policy"
version: "0.1.0"
enforcement: warn

dependencies:
  allow:
    - "<org>/**"
  max_depth: 5

mcp:
  self_defined: warn

manifest:
  required_fields: [version, description]
```
