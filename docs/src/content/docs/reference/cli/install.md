---
title: apm install
description: Install dependencies and deploy primitives to detected targets.
sidebar:
  order: 2
---

## Synopsis

```bash
apm install [PACKAGE_REF...] [OPTIONS]
```

## Description

`apm install` resolves the dependencies declared in `apm.yml`, downloads them (with transitive resolution and a content-addressed cache), runs the built-in security scan, and deploys the resulting primitives plus the project's own `.apm/` content into every harness target it detects. It writes `apm.lock.yaml` so the next install on any machine reproduces the same files.

With no arguments it installs everything from `apm.yml`. With one or more `PACKAGE_REF` arguments it adds those packages to `apm.yml` (creating one if needed) and installs only what was added, plus any declared local-path dependency that `apm.lock.yaml` does not record yet. `apm install --mcp NAME` is the dedicated path for adding an MCP server entry.

Repeating an existing positional package without requesting a change reports
`already in apm.yml`, not `updated ref in apm.yml`. It preserves the existing
declaration and does not rewrite an otherwise unchanged manifest. Changed refs
and explicit skill additions or resets still update the declaration.
Explicit transport or resolver changes are not no-ops: an HTTPS request can
replace an HTTP declaration, and a Git-qualified marketplace source can replace
a shorthand routed through the default registry.

Installing named packages leaves other packages' lock entries untouched, but
reconciles each named package's own transitive dependencies: a dependency the
package no longer declares, and that no other installed package still needs, is
removed from `apm.lock.yaml`, `apm_modules/` and its deployed files. A dependency
still reached through another declared package is kept. This applies at project
and user (`-g`) scope.

MCP servers follow the same rule. A named install configures only the servers
the named packages and their dependencies declare. A server declared in the
root `apm.yml` that is not yet configured waits for a plain `apm install`; one
already recorded in `apm.lock.yaml` is neither removed nor reconfigured. Org
policy judges the same set: a denied root server that waits does not block
the named install, and `--dry-run` reports the same verdict.
Policy still covers every installed dependency: if one you did not name
brings a denied server, the named install fails, names that dependency, and
suggests removing it from `apm.yml` or asking your policy admin to allow it.

`PACKAGE_REF` accepts: shorthand (`owner/repo`), HTTPS or SSH Git URLs, FQDN shorthand (`host/owner/repo`), local paths (`./path`, `/abs/path`, `~/path`), packed bundles (`./bundle.zip`, `./bundle.tar.gz`), and marketplace refs (`NAME@MARKETPLACE[#ref]`).

Local paths may select a directory package or one `.agent.md`,
`.instructions.md`, or `.prompt.md` file, such as
`apm install ./ai/agents/xyz.agent.md`. Single-file installs copy only the selected
file; use a directory package with `apm.yml` for companion assets. Missing paths,
unsupported file kinds, unreadable sources, and invalid primitive content fail
with distinct diagnostics. File symlinks and global project-relative paths are
not admitted.

:::caution
`http://` dependencies are refused unless you pass `--allow-insecure` (direct) or `--allow-insecure-host HOSTNAME` (transitive).
:::

## Options

### Common

| Flag | Default | Description |
|---|---|---|
| `--update` | off | Re-resolve dependencies to the latest version or Git ref allowed by `apm.yml` and rewrite `apm.lock.yaml`. Mutable Git refs must resolve against upstream; APM does not fall back to stale refs from the local bare Git cache. Mutually exclusive with `--frozen`. For interactive use with a confirmation prompt, use [`apm update`](../update/) instead. |
| `--frozen` / `--no-frozen` | off; on in CI with a lockfile | Require `apm.lock.yaml`, replay its pins, and never rewrite it. Refuse declaration and local-source drift; verify unavailable package MCP evidence after hydration, before deployment. Fail if any deployed file differs from its locked hash, both before deployment (for every primitive type) and after it, or an APM-managed entry in a merged hook config was edited (restore or remove that entry, keeping the file, then run `apm install`, or `apm install -g`). See **Frozen mode** and **Cold frozen restoration** below for validation timing and recorded-file checks. Not a network freshness check. Mutually exclusive with `--update`, positional package additions, and `--mcp`. When `CI` is set to anything other than empty, `0` or `false` (any case) and the scope's `apm.lock.yaml` exists, plain `apm install` runs as `--frozen`; without a lockfile it resolves and writes one. `--no-frozen`, `--update`, `--refresh`, positional packages and `--mcp` stay non-frozen. There, every plain `apm install` a command prints as a next step names `--no-frozen` (keeping `-g` or `--root`), so it runs as printed. |
| `--dry-run` | off | [Preview without writing](#preview-without-writing); contacts dependency sources like an install. Positional packages and ref changes are validated and previewed without changing an existing `apm.yml`. Without an `apm.yml`, bootstrap plans against a temporary manifest and prints `Would create apm.yml`; global bootstrap also leaves the APM home (`$APM_HOME`, default `~/.apm`) uncreated. `-g --mcp` writes no user manifest, lockfile, or runtime configuration. |
| `--force` | off | Overwrite locally-authored files on collision **and** bypass the security scan's critical-finding block. Does **not** suppress general install errors (any reported error still exits `1`, matching npm / pip / cargo) or select ref freshness. Add `--update` or `--refresh` to resolve mutable refs upstream; [`apm update`](../update/) does so with or without `--force`. Use only after independent verification. |
| `--verbose`, `-v` | off | Show per-file paths and full error context in the diagnostic summary. |
| `--dev` | off | Add new packages to `devDependencies`. Dev deps install locally but are excluded from `apm pack` output. A package already in `dependencies` moves to `devDependencies`; without `--dev`, a package already in `devDependencies` stays there (npm semantics), so one package is never declared twice. |

Local-source verification is APM's frozen-install safety behavior, not a new
lockfile format or an OpenAPM conformance requirement. Legacy bare SHA-256
digests remain readable without rewriting the lock. A missing digest requires
a normal install to establish the baseline; cross-implementation local-source
hash portability is not guaranteed.

### Deploy location

| Flag | Default | Description |
|---|---|---|
| `--root DIR` | `$PWD` | Redirect every write -- `apm_modules/`, `apm.lock.yaml`, `.gitignore`, and integrated harness files -- under `DIR`, while `apm.yml`, `.apm/`, and local-path dependencies still resolve from the current working directory. Mirrors `pip install --target` / `npm install --prefix`. `DIR` is created if missing (except under `--dry-run`, which refuses to create it); an install that fails removes the directories it created if they are still empty. Not valid with `--global` (user scope), which exits `2`. |

`apm install --root DIR --frozen` checks `DIR/apm.lock.yaml` against the
source manifest. A source-side lockfile is not a substitute for a missing or
stale deployment lock. To create or repair it, rerun the same install command
without `--frozen`, keeping `--root DIR`. User-scope frozen installs likewise
use the user installation's lockfile; retain `--global` when retrying.

### Target selection

| Flag | Default | Description |
|---|---|---|
| `--target`, `-t VALUE` | auto-detect | Force deployment targets. Comma-separated or repeated for multiple (`-t claude,cursor` or `-t claude -t cursor`). Values: `copilot`, `claude`, `grok-build`, `cursor`, `opencode`, `codex`, `gemini`, `antigravity`, `windsurf`, `kiro`, `pi`, `intellij`, `agent-skills`, `hermes`, `grok-bot`, `all`; experimental `copilot-cowork`, `copilot-app`, `openclaw`, and `grok-cloud` (skills only) are also accepted when enabled. Aliases: `agy` for `antigravity`; `vscode` is a deprecated alias of `copilot` and warns. `--target agents` was removed in v1.0.0: use `copilot` (`.github/`) or `agent-skills` (`.agents/skills/`). Hermes and grok-bot are stable but explicit-only. IntelliJ-specific integration is MCP-only and writes JetBrains Copilot's user-scope MCP config; package file primitives use the Copilot profile. `all` excludes `agent-skills`, `antigravity`, `grok-bot`, `hermes`, `intellij`, and all experimental targets; combine them explicitly to add them, for example `all,hermes`. Explicit MCP target lists are exact: `intellij,claude` writes only those two MCP configs. In a Git checkout, a listed harness outside the project's team (declared in `targets:`, or inferred when `targets:` is absent) gets no project MCP config, and one `[i]` line names it (run `apm targets add <name>` to add it); outside Git every listed harness is configured. See the precedence note below. With nothing to detect, install exits `2` with a teaching message. |
| `--runtime VALUE` | unset | Legacy alias for `--target` (single value only). Still accepted; prefer `--target`. Judged exactly like `--target`, including the team/personal split. |
| `--exclude VALUE` | unset | Skip one runtime from the resolved MCP/LSP target set (explicit selection, manifest, saved config, or auto-detection). |
| `--only apm\|mcp` | both | Install only APM packages or MCP/LSP service dependencies. Use `--only=apm` to skip service configuration and `--only=mcp` to select MCP and LSP services only. |
| `-g`, `--global` | off | Install to user scope under the APM home (`$APM_HOME`, default `~/.apm`) instead of the current project. `apm install -g --mcp NAME` creates or updates `$APM_HOME/apm.yml`, then deploys only to global-capable runtimes, such as Copilot CLI, Claude Code, Cursor, OpenCode, Codex CLI, Gemini CLI, Antigravity CLI, Hermes, Kiro, Windsurf, and JetBrains Copilot. `APM_HOME` does not move target files; see the [`APM_HOME` path contract](../../environment-variables/#apm_home-path-contract). Mixed selections skip workspace-only targets with a warning. A selection with no global-capable target exits `2` before changing the user manifest, lockfile, or runtime configuration. |
| `--legacy-skill-paths` | off | Deploy skills to per-client paths (`.cursor/skills/`, `.github/skills/`, ...) instead of the converged `.agents/skills/`. Later `apm audit --ci` and `apm uninstall` keep the layout recorded in the lockfile; pass the flag again to [`apm update`](../update/). Env: `APM_LEGACY_SKILL_PATHS=1`. |

Git discovery can fail during both project and user-scope (`--global`)
installs. If Git works in your terminal but `apm doctor` reports
`git not found on PATH` or `apm install` reports
`not accessible or doesn't exist`, see
[Git discovery troubleshooting](../../../troubleshooting/install-failures/#git-works-in-the-terminal-but-apm-cannot-find-it)
to check whether executable discovery is the cause.

File primitives resolve targets in this order: `--target`, manifest
`targets:`, the saved `apm config set target ...` (deprecated), then, in a
git checkout, the team inferred from `apm.lock.yaml` and git-tracked harness
folders, then auto-detection. MCP resolves
`--runtime` / `--target`, then manifest targets, saved config, then
auto-detection only when `apm.yml` declares no targets.

Native plugins (Claude plugins targeting `claude`, or `copilot` at project
scope, and Agent Plugins targeting `copilot`) are copied intact to
`.agents/plugins/<plugin>/` (`~/.agents/plugins/` with `--global`) and declared
in `.claude/settings.json` and `.github/copilot/settings.json`
(`~/.claude/settings.json` and `~/.copilot/settings.json` with `--global`).
Commit `.agents/plugins/`, those settings files and `apm.lock.yaml` so a fresh
clone loads the plugins without APM. APM never runs the `claude` or `copilot`
CLI. A plugin is enabled only when its executables are approved; otherwise it
is parked with a warning naming the next step, without loose-file fallback. If
an earlier install deployed that dependency's files loose for the same harness
(for example `~/.claude/skills/<skill>/`), a parked replacement keeps them as they
were, names them in a `Kept` warning, and the install exits 0. They are not
updated until the plugin is admitted, and `apm audit --ci` still checks their
recorded hashes. See
[Native plugins](../../../consumer/install-plugins/#native-plugins).

### Policy and trust

| Flag | Default | Description |
|---|---|---|
| `--no-policy` | off | Skip org policy enforcement for this invocation. Loudly logged. Does not bypass `apm audit --ci`. Env: `APM_POLICY_DISABLE=1`. With `APM_POLICY_SOURCE` set, a usage error (exit 2). |
| `--policy SOURCE` | none | Also enforce this policy: a local path, `owner/repo`, or `https://` URL (same forms as `apm audit --policy`). A local policy file is passed as `./path`; a bare `owner/repo` or `host/path` is a repository reference. It combines with any auto-discovered org policy and can only add constraints. Use it on remotes auto-discovery cannot reach (plain git) and in air-gapped installs (a local path needs no network). A source that cannot be loaded (unreachable, missing, malformed, or publishing no policy) fails the command before anything is written, whatever `policy.fetch_failure_default` says; a cached copy within the stale-cache window counts as loaded. Not valid with `--global` or `--no-policy`. See [Enforce a policy discovery cannot reach](../../../enterprise/apm-policy/#enforce-a-policy-discovery-cannot-reach). |
| `--audit <off\|warn\|block>` | (config/policy) | Run a content audit over the files this install deploys. `warn` records findings in the summary; `block` halts the install on critical findings and restores the files it deployed to their previous bytes. Overrides your `audit-on-install` config but cannot relax an org policy floor. Requires the `external-scanners` experimental flag. |
| `--no-audit` | off | Disable the install-time audit for this invocation (equivalent to `--audit off`). Cannot relax an org policy `block` floor. |
| `--trust-transitive-mcp` | off | Deploy, for this run only, MCP servers from transitive packages that are self-defined or set their own `registry:` URL or `env`, `headers`, `args`, `url`, `command`, `cwd` or extra keys, including a pinned one whose definition changed. Install warns that consent is not saved: the next install without the flag removes them. To keep one, run [`apm approve`](../approve/#pinned-approvals) on its package and commit `apm.yml`. The flag never writes `apm.yml` and does not bypass the executables gate or org policy. |
| `--trust-bin` / `--no-trust-bin` | (warn) | Per-invocation consent for marketplace-plugin `bin/` executable deployment (user scope with the Claude target only; other installs never deploy `bin/`). `--trust-bin` explicitly approves deployment and suppresses the trust-posture warning. `--no-trust-bin` skips `bin/` deployment even when policy permits it. Default (neither flag): deploys `bin/` and emits a warning. In non-interactive contexts (piped output or `--frozen`), the default is equivalent to `--no-trust-bin`. The `allowExecutables` policy gate always takes precedence; `--trust-bin` cannot override a policy-level deny. For persistent per-package trust, use [`apm approve`](../approve/). |
| `--accept-ref-change` | off | Accept a marketplace plugin whose ref changed since APM pinned it, for this install. It accepts every changed pin in this install; review the printed lines. Without it the install refuses (exit 1) and names both refs. Use it only after the publisher confirms the move, for example when a package you add brings the plugin. A catalog SHA that the pinned tag points to is accepted without the flag when APM can read the tag's commit; if it cannot (offline, no access), the install refuses. |
| `--allow-insecure` | off | Permit direct `http://` (non-TLS) dependencies. |
| `--allow-insecure-host HOSTNAME` | unset | Permit transitive `http://` dependencies from `HOSTNAME`. Repeatable. |

### Cache and network

| Flag | Default | Description |
|---|---|---|
| `--parallel-downloads N` | `4` | Max concurrent package downloads. `0` disables parallelism. |
| `--refresh` | off | Re-resolve dependency refs against upstream and bypass cached content. Unlike `--update`, which may reuse content at a freshly resolved SHA, `--refresh` fetches it again. Marketplace catalogs used by the install are revalidated once per run; if one cannot be verified the install fails without changes instead of using the cached catalog. |
| `--ssh` | off | Prefer SSH transport for shorthand (`owner/repo`) deps. Mutually exclusive with `--https`. |
| `--https` | off | Prefer HTTPS transport for shorthand deps. Mutually exclusive with `--ssh`. |
| `--allow-protocol-fallback` | off | Restore the legacy permissive HTTPS<->SSH fallback chain. Env: `APM_ALLOW_PROTOCOL_FALLBACK=1`. |
| `--auth-first` | off | Skip the initial anonymous HTTPS attempt for exact-host `github.com` when a credential resolves (no credential: anonymous last resort). Env: `APM_GITHUB_AUTH_FIRST=1`. |

Transport env vars: `APM_GIT_PROTOCOL` (`ssh` or `https`) sets the default initial transport for shorthand deps; `APM_ALLOW_PROTOCOL_FALLBACK=1` mirrors `--allow-protocol-fallback`. Credential-order env var: `APM_GITHUB_AUTH_FIRST=1` mirrors `--auth-first` (not a transport selector -- see [Authentication: TLS-inspecting proxy blocks the anonymous attempt](../../../getting-started/authentication/#tls-inspecting-proxy-blocks-the-anonymous-attempt)).

### Skill subset

| Flag | Default | Description |
|---|---|---|
| `--skill NAME` | all | Install only named skills from a dependency that exposes selectable skills. `NAME` is a skill's folder name, its path in the package (for example `skills/review`), or the `name` in its SKILL.md frontmatter, as `npx skills add` matches it. A frontmatter name ignores ASCII case (non-ASCII names match exactly); folder names and paths match exactly. A name two skills share, or two names that differ only in case, fails, names both paths and asks for the path. In a skills repository without `apm.yml`, an internal skill (`metadata.internal: true`) installs only when named. Applies to both git-longhand and registry-longhand (`id:`/`registry:`) dependencies. Repeatable. The filter narrows only the packages named on the command line; their dependencies keep the skills their parents declared. For plugin manifests, `NAME` may be the skill name or manifest path, such as `skills/productivity/grill-me`. A CLI name that matches no declared skill is an install error; the diagnostic lists the available names. A non-empty persisted `skills:` selection matching no available skill also fails before any of that dependency's primitives are written, preserving its previously deployed files and ownership/hash records. The selection is persisted to `apm.yml` and `apm.lock.yaml` only after a successful CLI match. `--skill` is additive across separate installs: a later `apm install <bundle> --skill X` adds `X` to the existing pin (union) rather than replacing it -- previously deployed skills are never silently removed. Use `--skill '*'` to reset to the full bundle; to drop a single skill, edit the `skills:` list in `apm.yml` and re-run `apm install`. |
| `--as ALIAS` | bundle id | Override the log/display label for a local-bundle install. Only valid with a single local-bundle `PACKAGE_REF`. |

#### Skill-filter outcomes

An invalid name passed directly with `--skill` is an
install error. A non-empty persisted `skills:` selection matching no available
source skill also fails with a nonzero exit, even if all source skills have
disappeared. The error names the dependency, requested skills, and available
skills (or states that none are available). Previous skill files and their
ownership/hash records are preserved, including across repeated failures;
local edits are not accepted as a new integrity baseline.

Correct `skills:` in `apm.yml`, then run `apm install` again. A valid narrower
selection removes unselected managed skills normally; removing the dependency
still cleans up its managed files, subject to the usual user-edit protections.

### MCP server entry (use only with `--mcp`)

| Flag | Default | Description |
|---|---|---|
| `--mcp NAME` | unset | Add an MCP server entry to `apm.yml` and install it. Pair with the flags below or pass an executable after `--`. |
| `--transport stdio\|http\|sse\|streamable-http` | inferred | Inferred from `--url` or the post-`--` argv when omitted. |
| `--url URL` | unset | Endpoint for `http`, `sse`, or `streamable-http` transports. Scheme must be `http` or `https`. Codex requires HTTPS for non-loopback endpoints; plain HTTP is accepted only for literal loopback endpoints such as `localhost`, `ip6-localhost`, `127.0.0.0/8`, or `::1`. |
| `--env KEY=VALUE` | unset | Environment variable for stdio MCP servers. Repeatable. |
| `--header KEY=VALUE` | unset | HTTP header for remote MCP servers. Repeatable. Requires `--url`. |
| `--mcp-version VER` | unset | Pin a registry MCP entry to a specific version. |
| `--registry URL` | resolved | Custom MCP registry URL for resolving `--mcp NAME`. Persisted to `apm.yml`. Resolution order: this flag, `MCP_REGISTRY_URL`, `apm config set mcp-registry-url`, then the public default. Not valid with `--url` or a stdio command. |

## Behavior

- **Changed config files are named.** A merged hook line names the config and
  its changed `apm-hooks.json` sidecar (`1 hook(s) integrated -> .claude/settings.json,
  .claude/apm-hooks.json`). A local bundle for Copilot lists the hook folder
  and the changed sidecar (`1 hook(s) integrated -> .github/hooks/, .github/apm-hooks.json`).
  If only the sidecar changes, `hook state updated` names it. An unchanged
  bundle reinstall omits both paths from the hook summary. Each MCP server
  line names the config file it wrote (`+- wrote: .cursor/mcp.json (Cursor)`).
- **Hook entries are never written twice.** When a merged hook config already
  holds an entry identical to a package's hook, and APM has no record of
  writing it, install leaves that entry alone, does not own it, and names it
  with one `[i] Kept` line. This happens when you wrote the entry yourself, or
  when `apm-hooks.json` is missing, for example in a clone that does not commit
  it. To let APM manage the hook, remove the entry and run `apm install` again.
  An entry that runs a script APM deployed for that package is adopted instead,
  if `apm-hooks.json` records nothing for the package.
- **An unreadable `apm-hooks.json` stops the install.** APM cannot tell its own
  entries from yours without it, so install changes nothing in that config and
  exits 1. Fix or remove the file, then run `apm install` again.
- **Unmanaged skill conflicts fail by default.** A differing user-owned file
  at any selected skill destination refuses the complete selected deployment
  plan before native writes, success-shaped manifest/lock updates, or cleanup.
  This replaces warning-only success that could leave Claude and the shared
  Copilot/Codex root with different skills. The error names the skill,
  dependency, source file, local path, and affected targets. Rename the local
  skill, or edit an existing `skills:`/`targets:` selection to exclude the
  conflict. A skill allow-list does not automatically include future skills.
  A pre-existing skill directory that holds no files or symlinks at any depth
  is not a conflict: install deploys into it and records the deployment.
  Matching names or shared directories alone are not conflicts; identical
  files and exact managed paths retain their existing handling. Preparation
  may populate caches; refusal does not delete an older partial installation
  or promise rollback for later races, scripts, or unrelated failures.
  `--force` remains explicitly destructive and also bypasses the critical
  security-scan block; it is not the routine remedy.

- **Stale-file cleanup.** `Cleaned N stale deployed files for DEPENDENCY:` names
  the affected dependency, then lists each removed path (a skill directory once,
  with a trailing `/`). Cleanup removes deployed files; a local dependency's
  source directory is not cleaned.

- **Historical missing-file claims.** Normal `apm install` retires an obsolete
  dependency file claim and its hash when the file is already absent and
  complete source discovery and successful skill deployment prove it is no
  longer shipped within a current source-backed skill. This also repairs older
  locks with `legacy` target records or no deployment ledger, without a lock
  reset or uninstall/reinstall.
  Other owners, unprocessed targets and incomplete deployments remain protected.
  Missing bytes, a saved hash or a directory prefix alone are not proof;
  unresolved claims still appear in audit. Still-present content with unclear
  ownership is not deleted or adopted by this repair. Audit is read-only;
  `--frozen` neither repairs these claims nor accepts changed local sources.
  After ordinary repair, unchanged frozen replay remains supported.

- **Immutable dependency conflicts.** Install fails when two paths require
  different immutable commits for one package identity, showing both paths and
  requested refs as ordered `owner/repo@ref -> owner/repo@ref` chains.
  Equivalent tag/SHA spellings remain valid. Unchanged locked refs reuse their
  recorded commits without ref discovery. `--frozen` also
  checks transitive immutable requirements against locked commits as package
  manifests become available; a cold cache may need parent-package downloads
  before a conflict is discoverable. Short SHA pins must match the recorded
  full commit's prefix. Align the root/parent refs and run a normal
  install to regenerate the lockfile. See
  [Manage dependencies](../../../consumer/install-packages/).

- **Auto-bootstrap.** `apm install <pkg>` with no `apm.yml` creates a minimal one. Its name comes from the current directory (or home directory for global installs) and falls back to `my-project` if that derived name is invalid. The bootstrapped manifest has no `author` field; the local Git identity is not recorded (use `apm init` to set one). `apm install --dry-run <pkg>` validates through a temporary manifest when `apm.yml` is absent and writes nothing. With `-g` it does the same for `$APM_HOME/apm.yml` (`~/.apm/apm.yml` by default), reports the real user manifest path, and leaves the APM home uncreated. If the manifest already exists, dry-run reads it in place without writing changes. Bare `apm install` with no `apm.yml` exits with a hint to run `apm init` or `apm install <org/repo>`. Bare `apm install -g` with no user manifest also exits `1`: it names the missing `$APM_HOME/apm.yml` (`~/.apm/apm.yml` by default), suggests `apm install -g <org/repo>` to create it with that package, and deploys nothing. `apm install -g --mcp NAME --target ...` with no user manifest records the selected targets in the new manifest; `intellij` is an IDE, not a target, so it is refused before anything is written; create `~/.apm/apm.yml` first (it needs only `name:` and `version:`) and rerun.
- **Target persistence on bootstrap.** When `--target` maps to recognized manifest targets, those target(s) are persisted to the new manifest's `targets:` field so a later bare `apm update` redeploys to the same targets without re-specifying `--target`. For absent manifests, `apm install --dry-run --target ... <pkg>` (with or without `-g`) previews that target field but does not write it. `--target intellij` names an IDE, not a target, so bootstrapping a new `apm.yml` (or `~/.apm/apm.yml` with `-g`) with it exits `1` before anything is written, including in mixed lists such as `claude,intellij`; use `copilot` for GitHub Copilot in JetBrains IDEs, or create `apm.yml` first to deploy JetBrains MCP config.
- **Package target narrowing.** A package `targets:` list narrows the active targets. Packages declaring `agent-skills` are also accepted by the `grok-bot` target. With an explicit `--target`, the install fails only when no dependency has a compatible target, or when a package named on the command line and its whole subtree have none; other filtered dependencies warn. For targets from `apm.yml`, config, or auto-detect, filtering only warns.
- **Primitives a target cannot carry.** When a package ships agents, prompts, instructions or hooks that a target has no place for, install prints one `[!]` line per target and package naming those kinds, for example `pi target does not support these primitives; my-pkg (agents, hooks) will not deploy them`. Prompts count as carried where the target has commands, and instructions where it compiles a context file (`apm compile`). Nothing is written for those kinds, and the install still exits 0.
- **Grok Bot installs.** For a live Grok Bot, use `apm install --target grok-bot --global`. Grok Bot reads skills from `~/agent-data/workflows/`; a project-scope install only lands in `./agent-data/workflows/` under the current folder.
- **One effective target.** Package primitives, MCP servers, and LSP servers consume one target decision per invocation: `--target` > `apm.yml targets:` > `apm config set target ...` (deprecated) > (git checkout) the inferred team > auto-detect. A saved target therefore applies to `apm install`, `apm install --mcp`, and later `apm update` runs without another flag.
- **Narrowed MCP cleanup.** An install narrowed with `--target` keeps a skipped runtime's MCP entry while the server is still declared and admitted there and the manifest still selects that runtime. Undeclared servers, and servers whose `targets:` exclude the runtime, are still removed.
- **Claude LSP discovery.** Project installs write the APM-managed plugin at
  `.claude/skills/apm-lsp/.claude-plugin/plugin.json`; global installs write
  `~/.claude.json`. Existing project-root `.lsp.json` files are preserved for
  manual review because they may contain user-owned entries. See
  [Install LSP servers](../../../consumer/install-mcp-servers/#lsp-servers).
- **Required service writes fail loudly.** If MCP or LSP work is declared but no target can be resolved, install exits non-zero before changing the manifest, package deployment, or native service config. A native MCP/LSP config write failure also exits non-zero with the failed target and a permissions/path next step. A successful direct `--mcp` add never reports `Install interrupted`.
- **Direct registry lookup fails closed.** Registry-form MCP entries (`apm install --mcp NAME` with no `--url` and no post-`--` command) resolve one unique registry identity before writing the manifest or user config. An unreachable registry, missing identity, or ambiguous bare server name exits non-zero without changing state. A no-match error names the searched registry and how to choose another; APM never switches registries on its own. See [Choosing an MCP registry](../../../consumer/install-mcp-servers/#choosing-an-mcp-registry).
- **Diff-aware.** Packages whose ref or version changed in `apm.yml` are re-downloaded automatically, as are `apm_modules/` copies that no longer match the commit or content recorded in `apm.lock.yaml`. MCP servers with matching config are skipped; unchanged APM-managed connections can be updated when their declaration changes.
- **MCP connection collisions.** On Claude, Codex and every JSON-config target (Copilot, Cursor, Gemini, Kiro, OpenCode, Windsurf, Antigravity), a differing connection with the same name is preserved unless its native configuration still matches the recorded APM baseline. Install identifies the conflicting target and exits nonzero before writing anything, so no file, MCP config or lockfile changes. Three cases are still found at the MCP write, which keeps the successful writes to other targets recorded: a registry server whose configuration needs environment or runtime values APM would prompt for, a `--frozen` install of a server the lockfile records, and a lockfile from APM 0.36 or earlier that records Copilot or VS Code servers. An identical foreign entry is not adopted; it needs no write, so install and `--frozen` pass and leave it unowned (on Codex, the user's `enabled` switch is not part of the comparison). Neither `--force` nor `--frozen` takes over a user connection. Removal also preserves entries with a differing or unverifiable baseline. Windsurf has no workspace MCP config, so even a project install writes `~/.codeium/windsurf/mcp_config.json`; install output names that file on add and removal. See [MCP conflict recovery](../../../consumer/install-mcp-servers/#resolve-a-connection-name-conflict).
- **Claude Code profiles.** For user-scope MCP installs, an absolute `CLAUDE_CONFIG_DIR` selects that profile's `.claude.json` for both installation and stale-server cleanup. Removing an APM-managed server in the selected profile preserves other profiles and user-owned entries. Cleanup refuses symlinked config files or profile directories; replace the link with a regular file or directory before retrying. Skills, agents, and other deployed files follow the same rule: profiles share one user lockfile, and a global install removes stale files only under the selected `CLAUDE_CONFIG_DIR` (or `~/.claude`), leaving files deployed to other profiles in place. Files of a profile you no longer install into stay on disk and in the lockfile; remove them manually. `apm uninstall -g` follows the same rule; see [Harness profiles](../uninstall/#harness-profiles).
- **Copilot CLI profiles.** For user-scope installs, an absolute `COPILOT_HOME` selects the Copilot CLI profile for instructions, agents, hooks, `mcp-config.json`, `lsp-config.json` and plugin settings. Skills stay in `~/.agents/skills/` unless you pass `--legacy-skill-paths`. Profiles share one user lockfile and stale cleanup stays inside the selected profile, as for Claude Code. `CODEX_HOME` and `HERMES_HOME` follow the same rule, and a relative value for any of them fails; see [harness home variables](../../environment-variables/#harness-home-variables).
- **Failed or interrupted installs.** The first time an install is about to
  write, replace or remove a target file, it keeps that file's previous bytes
  (or notes that it did not exist) under `~/.apm/install-snapshots/`; files it
  never touches are not copied. If the install fails, or is interrupted with
  Ctrl-C or SIGTERM, before `apm.lock.yaml` is written, it puts every written
  file back, removes the directories it created and left empty, keeps
  `apm.lock.yaml` unchanged and prints
  `Deployed files restored to their previous state.` A failed MCP or LSP
  configuration write or a refused `--frozen` install restores them the same
  way. An MCP connection collision found before any write changes nothing;
  one found at the MCP write keeps the deployed files the lockfile records. A killed process (SIGKILL, power loss)
  cannot restore itself: the next `apm install` in that project (including
  `--mcp` and local-bundle installs) restores every file first and prints `Restored N deployed path(s) left by an interrupted
  install.` It restores only bytes that `apm.lock.yaml` records for the path.
  A process killed after `apm.lock.yaml` was written keeps the install: the
  next install recognizes that lockfile and restores nothing. If the lockfile
  changed in any other way since the kill, the install stops, restores nothing
  and names the next step. A killed
  `apm install <package>` that changed `apm.yml` before anything was locked
  stops every other command that reads the project (`apm compile`, `apm list`,
  a `--dry-run`, ...) with exit 1 and the `apm install <package>` to rerun;
  `apm audit` reports its findings plus that advice and exits non-zero
  (`apm audit --strip` stops without writing). The next install puts `apm.yml`
  back first. An install that is still running never stops a reader. A
  package argument that carries a credential as URL userinfo, an scp-style user,
  a query value, a token or a credential keyword with a value (also
  percent-encoded, with surrounding spaces, or scheme-relative) is recorded,
  and printed in the retry an interrupted install shows, as `<your-package>`, so
  type the package you gave in its place. An existing record is retired when
  that project's next install replays it.
  `apm install` refuses `<your-package>` before any write.
  A shared config file the lockfile does not record (hook settings such as
  `.claude/settings.json`, the `apm-hooks.json` sidecar, an MCP config file) is
  restored only when it still holds exactly what the interrupted install wrote
  and this machine's record of APM's config file writes confirms those bytes.
  It never removes or replaces a file that changed after the interrupted
  install (for example one you wrote there): it keeps that file and names it
  in a warning. A directory a killed removal left half-deleted is restored
  whole, unless you changed it.
  If the kept copies do not match the lockfile, it restores nothing; if a file
  cannot be restored, it restores the others. Either way it names each path,
  keeps the copies under `~/.apm/install-snapshots/retained-*` and exits 1.
  Review the listed paths against those copies, remove the kept journal
  directory it names (the printed `rm -r` command, or `Remove-Item -Recurse`
  on Windows), then run the command again.
  A shared config file this machine's records cannot confirm is not restored
  either: its copy is kept and reported for you to restore by hand.
  A journal left by an earlier apm version, which did not record permissions,
  is not replayed: the next install keeps it under
  `~/.apm/install-snapshots/retained-*`, names that directory and exits 1; its
  `journal.jsonl` lists the paths to restore or remove by hand. A
  restored file never gets permissions wider than it has at replay time, and
  a file that carries a POSIX ACL is kept and reported.
- **Transactional replacement.** `--update` and `--refresh` download package
  replacements to isolated staging paths and validate them before publication.
  Failed downloads or validation leave the previous package active. Failed
  activation attempts restoration and exits non-zero without changing the
  lockfile. If the OS also denies restoration, APM reports both failures and
  retains recovery data; the prior package may no longer be active.
  Follow [Windows recovery guidance](../../../troubleshooting/install-failures/#windows-file-locks-and-incomplete-recovery)
  before retrying.
  If updating harness settings for native plugins fails, the settings files and
  deployed plugin roots are left as they were and the previous lockfile is
  restored. Registration success is not runtime proof. See
  [Native plugins](../../../consumer/install-plugins/#native-plugins).
- **Git-hook isolation.** Dependency Git operations ignore repository-locating
  hook variables, preserving the caller's branch and HEAD. APM allows safe URL
  rewrites but rejects credentials, insecure transports including `http://` and
  `git://`, remote-helper syntax such as `ext::` and `https::`, and cross-host
  network targets for every host class. Credentials are resolved per
  `(host, port, org)`; private `github.com` helper fallback also uses the
  repository path. Managed and anonymous HTTPS auth is scoped to the effective
  repository URL. See
  [Git URL rewrite safety](../../../getting-started/authentication/#git-url-rewrite-safety).
- **Instruction frontmatter preflight.** Malformed YAML always rejects the
  package before any of its primitives are deployed. Critical hidden characters
  decoded from metadata also prevent installation by default; `--force`
  overrides only that critical finding. Warning-level findings do not prevent
  installation. See [Author primitives](../../../producer/write-primitives/)
  for fence and UTF-8 BOM syntax.
- **MCP-only lock state.** A normal project install creates or updates `apm.lock.yaml` when `apm.yml` declares only MCP dependencies, records the resolved MCP configs and targets, and migrates a legacy `apm.lock` first. Repeating the same install leaves the lockfile and target configs byte-identical. If initial lock creation fails, install exits nonzero and warns with writable-directory and rerun guidance.
- **MCP cleanup without a lockfile.** Install records each MCP entry it writes on this machine (`$APM_HOME/deployment-receipts/mcp/`, bound to the checkout like the deployment receipts), including entries a local bundle wires, one record per runtime config file (each `COPILOT_HOME` profile has its own). When `apm.lock.yaml` is missing, install uses that record to remove an entry APM wrote for a server it no longer deploys, provided the entry is unchanged and sits in the config the current environment selects; another profile's config is never touched. An entry it has no record of stays, even one identical to a declaration. An entry it cannot confirm (edited since, or an unusable record) stays too: every later install (including `apm install <bundle>`, `apm install --mcp NAME` and `apm mcp install NAME`) prints `Kept MCP server '<name>' in <config>` and `apm audit --ci` fails with [`kept-mcp-entries`](../../baseline-checks/#kept-mcp-entries) until you remove the entry or declare the server again. An entry of a server still declared, for a runtime `targets:` in `apm.yml` no longer selects, is never removed: install prints `Kept MCP server '<name>' in <config>: APM no longer deploys it for <runtime>` and it is reported the same way until you remove it or target that runtime again. An unusable evidence file met here (unreadable, unsafe or bound to another checkout) keeps every entry, is reported by that install, and stays reported by `apm audit --ci`, also after the lockfile is rewritten, until you remove that file. With a lockfile, MCP cleanup is unchanged.
- **Lockfile replay and Git ref freshness.** Plain and `--frozen` installs reuse the locked commit for matching Git dependencies, declared refs and host providers across the resolved graph, without checking whether upstream branches moved. A mutable ref without a matching lock entry resolves upstream instead of reusing a stale bare-cache ref, even if another package or sibling path is locked. In contrast, `apm install --update`, `apm install --refresh`, [`apm update`](../update/) with or without `--force`, [`apm lock --update`](../lock/), and [`apm outdated`](../outdated/) establish mutable Git refs from upstream. APM picks up upstream changes to a transitive package's `apm.yml` only when you regenerate the graph -- run `apm update`, `apm install --update` or `apm lock --update`. A normal install re-reads local-path dependencies, so edits to their `apm.yml` apply in the same run; a targeted `apm install PACKAGE` or `apm update PACKAGE` re-reads only the selected packages and their dependencies, so an unrelated local package mid-edit neither blocks it nor changes the lock; `--frozen` instead fails on changed local content (see **Frozen mode**). See the [lockfile specification](../../lockfile-spec/) for the replay contract.
- **Semver ranges on git deps.** `ref:` accepts semver ranges (`^1.2.0`, `~1.4`, `>=2.0 <3`, `1.5.x`) for git-source deps, including positional virtual-subdirectory references. APM runs `git ls-remote` against the dep, picks the highest tag matching the range, and pins the resolved tag plus commit SHA, version, and original constraint in `apm.lock.yaml`. Subsequent installs replay the lockfile without network; use `--update` (or change the manifest constraint) to re-resolve. See [manage dependencies](../../../consumer/install-packages/#pin-a-semver-range) for the supported syntax.
- **No-op nudge.** When the lockfile is already satisfied and nothing needs deploying, install prints `[i] Run 'apm update' to check for newer versions.` so you know the silent success was not a missed refresh.
- **Conflicted lockfiles.** A lockfile containing unresolved Git merge conflict markers exits `1` for required readers and names the file; the conflicted bytes are never rewritten. Preview retains its warning and exit `0`. See [manual conflict repair](../../../troubleshooting/install-failures/#merge-conflict-markers-in-the-lockfile).
- **Dependency versions after checkout.** Manifest-derived versions describe the acquired package, not an older copy in `apm_modules/`. The first ordinary install after switching branches records the current version; a second install is not needed to correct it. These values are inventory metadata, not frozen replay pins. Registry and Git-semver versions retain their resolver-selected meaning, which can differ from the package manifest or tag spelling.
- **Skill bytes after checkout.** APM records successful rendered skill writes
  locally, separately from the lockfile. After a branch switch, an unchanged
  prior deployment can update even if modules and cache were removed. Edited
  files remain protected, including edits matching an older package version.
  The ignored `.apm-local/` installation identity and
  `$APM_HOME/deployment-receipts/` (default `~/.apm/deployment-receipts/`) are
  local state, not files to commit or share. The identity lives in the project
  root, or your home directory for `--global`.
  On Linux and macOS, a receipt stays valid when a reboot or remount changes
  only the root's device number; the inode, path, installation identity and
  recorded creation time must still match. A recreated root (another inode,
  for example a container from a rebuilt image) keeps its receipt only when
  every file the receipt records is still a regular file under the root with
  the recorded bytes, and every MCP entry it records still matches, in each
  profile it spans (for example each `COPILOT_HOME`), read in that tool's own
  config format; otherwise it is rejected, naming the receipt.
  In containers, persist the home directory together with `~/.apm` and
  `~/.apm-local`, or remove the receipt the error names and rerun.
  Configured external skill roots use the same ownership and receipt checks.
  Switching targets that share a skill path refreshes valid same-writer evidence
  through a guarded copy, even when the source bytes are unchanged.
  A receipt vouches only for bytes APM wrote under the current lock, or for
  bytes still on disk. A new worktree has no receipts. A receipt also
  remembers the last few versions this installation wrote to each file, for
  the same owner and lockfile claims; deployed bytes that equal one of them
  are recognized, so after switching branches and back without reinstalling,
  a source edit installs directly. Bytes written under a different owner or
  claims, or by another checkout, do not count, and this history never
  authorizes deleting a file. Missing evidence, including
  installations predating these receipts, does not authorize overwriting
  existing files. The one exception: a skill directory recorded in the
  lockfile whose files each match either what this install would write
  (after link rewriting) or their own valid receipt is kept and receipts are
  recorded. This covers a fresh clone, a new worktree, a branch switch, and
  files restored by `git checkout` or `git stash`. Install, including
  `apm update`, also replaces such a skill when its files match what the
  currently locked version renders, fetched from its locked commit.
  Lockfile hashes are never that proof. Files that install leaves in place
  keep their lockfile entries and are never cleaned up as stale.
  When no evidence covers a locally edited skill, install refuses without
  changing anything. The message names the deployed skill directory: move it
  aside (or delete it if it holds no edits), then run `apm install`. That
  rewrites only that skill; edited files elsewhere are kept.
  Invalid evidence fails explicitly.
- **Edited managed files.** Install replaces an existing instruction, agent, prompt, command or rule file that differs from what it renders only with the same evidence: a local deployment receipt, or bytes equal to what the locked version renders. Lockfile hashes are never that proof. Without evidence (for example a fresh clone, or a project last installed by an APM that recorded no receipts) install refuses before writing anything: it names every such file, leaves every deployed file and `apm.lock.yaml` unchanged, and exits `1`. Move the file aside and rerun `apm install` to restore it, or run `apm export-patch` to keep the edit as an upstream patch (project scope). Install never suggests `--force` here: it would also deploy despite critical security findings. A project last installed by an APM before 0.37 upgrades automatically: its lockfile hash proves a file APM wrote when the file still holds those bytes and git tracks it unchanged, so install re-renders it once and records receipts. An edited file is kept and named; install exits `1` only when the package brings new content for it. `apm install --frozen` verifies such a project without rewriting it. Kiro hook files, and Copilot hook files at user scope (`apm install -g`), are checked before anything is written too: an edit that blocks new content in one of them makes install name the file, leave every other deployed file and `apm.lock.yaml` unchanged, and exit `1`. Other hook files, copied hook scripts and canvas extension files follow the same evidence rule as install writes them: an unproven file, or an edit that blocks new content, is kept and named, the other files are written and recorded, the kept file keeps its previous lockfile entry, and install exits `1`; an edit with nothing new to deploy is kept and named, and install exits `0`. A canvas extension with a kept file is left whole, so a half-updated extension never runs. An APM-managed LSP server entry is judged on its own against the entry APM renders from the locked config: an edited entry is kept and named the same way (remove the entry and rerun `apm install` to restore it), and other servers and keys in the file are still updated or kept as they are. An edit that blocks a server update holds that server at its locked config on every target, including one the new config cannot reach (for example OpenCode for a server moved to a socket transport), so no target loses its entry. Hook entries merged into shared settings files, MCP servers and `bin/` executables are not covered. `--force` still overwrites.
  Creating this state requires filesystem hard-link support. State-write failures
  fail the install, which restores the files it wrote.
  Audit and dry-run never establish this authority. Frozen install may record
  successful local writes but still preserves manifest and lockfile bytes.
- **Frozen mode.** With `--frozen`, install replays the locked graph and **never writes `apm.lock.yaml`**. Missing lockfiles (unless `apm.yml` declares no APM, MCP or LSP dependency; then `--frozen` is a no-op, as `apm audit --ci` passes) or direct dependencies, changed refs, full commit pins, host providers, HTTP/HTTPS transport, and available MCP declaration mismatches fail before the pipeline. This includes transport changes under an unchanged semver range. Add-style invocations (`apm install PACKAGE` and `apm install --mcp NAME`) are rejected because they mutate `apm.yml`. Orphan package lock entries do not fail manifest matching: a package the lockfile lists but `apm.yml` no longer declares keeps its deployed files, `apm_modules/` checkout and lock rows, so disk and lockfile stay consistent. Install prints one info line naming those packages; run `apm install` without `--frozen` to remove their files and lock rows (`apm prune` then removes the checkout). Local-content verification ignores unused local entries, but MCP preflight can still reject unavailable local sources. Selected direct and transitive local-path dependencies are checked against their locked content hash before lifecycle or deployment: the hash covers the validated local-copy image, including dereferenced in-package symlinks, before integration transforms it. A missing entry or legacy lock without that hash requires a normal `apm install` to establish a baseline. Dependency MCP servers pass the same [admission](../approve/#pinned-approvals) as a normal install: approved servers pass, a gate-parked server passes only with matching `mcp_omissions` evidence, and a server the lockfile admits without approval in `apm.yml` fails as `not approved in apm.yml` (or `the executables gate now parks it (denied)` after `apm deny`). See [`config-consistency`](../../baseline-checks/#config-consistency) for the full manifest rule. Pinned hook approvals are checked the same way before anything deploys: a hook file the lockfile records as deployed whose pin no longer matches fails, as [`hook-approval-pins`](../../baseline-checks/#hook-approval-pins) fails `apm audit --ci`. Use normal install to establish or intentionally repair lock state.
- **Cold frozen restoration.** A fresh checkout using a package-installing mode can restore supported locked remote packages, including whole plugins, without an ordinary-install-first workaround. Missing package bytes are not proof that their MCP declarations were removed. When the lock identifies an unavailable source unambiguously, APM downloads its pinned content and checks the actual restored declarations before deployment or native MCP configuration changes. Changed or removed declarations, ambiguous/shared origin evidence, invalid materialized shapes, missing local sources, and insufficient lock evidence still fail. A deferred MCP verification failure preserves previous native MCP configuration and user-owned settings; downloads/cache fills may already have happened. This is not rollback of arbitrary lifecycle scripts or every frozen failure.
  Inactive package lock entries without MCP declarations do not require hydration. This does not exempt active packages whose source evidence is still unavailable, or skip newly added declarations when the locked MCP set is empty.
  `--only=mcp` does not hydrate package sources, so it refuses unavailable MCP evidence rather than deferring it. Use the full `apm install --frozen` command to restore those sources. Root MCP precedence, transitive trust and native-plugin MCP ownership remain unchanged. Frozen replay does not refresh a discovery catalog or follow its latest selection: a locked marketplace entry replays without the catalog or its registration, and an unlocked one fails. The exception is a package whose MCP or LSP servers the lock records but which has no `apm_modules/` copy; it reads the catalog for those server definitions only, and fails if the catalog now selects a different commit than the lock (run `apm update` for it). The lockfile does not contain package bytes: an uncached runner still needs access and any required credentials for the pinned source.
- **Frozen mode fails rather than rewriting.** Before the pipeline, `--frozen` compares every deployed file with its `deployed_file_hashes` value and exits `1` on a mismatch, without deploying anything. An edited instruction, agent, command or skill fails the same way, so install cannot quietly restore one edit and keep another. The tip names the restore: delete the listed files, rerun `apm install`, and commit the result. If `apm.yml` dropped a target whose files `apm.lock.yaml` still records, `--frozen` exits `1` before the pipeline with no writes, naming the target and its files; run `apm install` without `--frozen` to retire the target, then commit `apm.lock.yaml`. `apm audit --ci` fails the same state (`lockfile-targets-current`). A receipted file no package in `apm.lock.yaml` claims any more (for example after a pull dropped its package) also exits `1`, naming `orphaned: <path>` and deleting nothing, once every collision and overwrite check has passed; `apm audit --ci` reports the same files. Run `apm install` without `--frozen` to remove them. After the pipeline, `--frozen` runs four more checks and exits `1` if any fails:
  - **Unrecorded files.** The install deployed files that the committed `apm.lock.yaml` does not record. A file with no lockfile row has no recorded hash, so `content-integrity` would skip both its hash comparison and its hidden-Unicode scan. Before refusing, `--frozen` removes the unrecorded files it wrote, so the project matches the lockfile again. A file it cannot prove it wrote (no deployment receipt) is kept and named. A file whose `deployed_files` row is missing fails the same way even when its `deployed_file_hashes` row survives, on the fast no-op path too (a local bundle's file excepted, #7684); run `apm install --no-frozen`, with the same `-g` or `--root` you used, to record it, then commit `apm.lock.yaml`.
  - **Missing files.** A file `apm.lock.yaml` records is no longer on disk, for example a hook removed because `apm deny` or a removed approval now gates its package. The error names each file; a file the executables gate retired reads `<path>: retired because <source>`, where the source is `org policy denies <package>`, `<package> is denied locally` or `<package> is no longer approved locally`. This is the same check `apm audit --ci` runs (gitignored paths are skipped). Deny still wins: the hook stays removed, and a second `--frozen` run changes nothing more and fails the same way. `apm install --dry-run` lists such retirements under "Executables that would be retired" without removing anything. Run `apm install` without `--frozen` and commit `apm.lock.yaml`.
  - **Stale executables decision.** A package's recorded `exec_status` is no longer the executables gate's decision, for example after `apm deny` or an org policy that now denies executables. This also covers targets with a shared config such as Claude `settings.json`, where no recorded file goes missing. The error names the package with its recorded and current status. `apm audit --ci` runs the same check (`exec-status-current`), and `apm update` uses the same staleness test. Deny still wins: the hooks stay removed. Run `apm install` without `--frozen` and commit `apm.lock.yaml`.
  - **Hash drift.** A deployed file's on-disk bytes differ from its `deployed_file_hashes` value. The error names each path with its expected and observed hash. This is the same check `apm audit --ci` runs, so `apm install --frozen && apm audit --ci` gives one answer. It catches an APM upgrade that renders a locked file differently. One exception: a file whose bytes equal, after line-ending normalization only, what a known retired APM renderer produces from this lock's inputs (for example a Copilot hook file APM 0.39.x wrote as nested groups) is stale but valid. The install keeps it, writes nothing, prints one `[i]` line naming the release that retired that shape and `apm install --no-frozen` to adopt the current shape, then commit, and exits `0`. Edited, tampered, unknown-shape and lock-mismatched files still fail.

  After hash drift, the deployed files are already on disk; only the lockfile write is withheld. To recover, run `apm install` without `--frozen`, then commit the deployed files and the updated `apm.lock.yaml`. Export local edits you want to keep with `apm export-patch` first. The unrecorded-files check is one-directional and matches the tolerance above: claims the install would *drop* (a `--target` filter, `--only`) do not fail, and a removed dependency's claims are kept rather than dropped (see **Frozen mode**). `generated_at` and `apm_version` are excluded, so a newer CLI reading an older lockfile is not a rewrite.
- **Frozen native-service targets.** The no-write boundary includes late MCP/LSP integration and MCP-only installs: `apm.yml` and `apm.lock.yaml` keep their exact bytes, including legacy timestamps. Frozen mode replays recorded target/server ownership, not an unrecorded personal deployment. If Copilot and Claude own a server but IntelliJ does not, `apm install --frozen --target copilot,claude,intellij` exits `1`, names the missing target/server claim, and leaves native MCP/LSP configs and user entries unchanged. A registry server the lock records but never claimed for Codex or Antigravity (because that harness refuses its transport, for example SSE) is looked up in its declared registry before any write and skipped with a warning; if the harness can load it after all, the install fails the same way. Run the same command without `--frozen`, keeping the intended `--target`, `--only`, `--root DIR` or `--global` options, to record that ownership; commit the lockfile, then replay frozen. `--only mcp` does not hydrate package sources, even without `--frozen`. Restore the package sources and declarations matching the lock using `apm install` without `--only mcp` in the same deployment store (retain `--root DIR` or `--global`, if used) before retrying. Reordered, repeated and narrower selections remain valid. Source acquisition may precede this check; this is not a general rollback guarantee for package deployment or lifecycle scripts.
  Late MCP checks use the complete resolved package graph, not just the packages selected for installation.
- **Local `.apm/` deployment.** After dependencies are integrated, primitives in the project's own `.apm/` directory are deployed to the same targets. Local files win on collision. A project skill with the same name as a dependency's skill shadows it: the dependency's copy of that skill is not deployed, and `apm.lock.yaml` records the path under the project, so `--frozen` and installs from committed files replay it. Skipped with `--only mcp`. At `--global` the source root is `$HOME`, so `~/.apm/` primitives deploy to user-scope targets and are recorded in `$APM_HOME/apm.lock.yaml`: a later `apm install -g` updates them when you edit the source, and still skips a file APM did not deploy.
- **User-scope skill paths.** Global skill installation reads the lockfile from the APM user home (`$APM_HOME`, default `~/.apm/`), separate from the skill deployment root. `HOME` or `APM_HOME` directory symlink aliases work without extra flags; package-descendant symlinks remain rejected.
- **Dotfiles-managed links (`-g`).** At user scope, a symlink you own at or below a harness root (a linked `~/.claude` or `~/.cursor`, a linked `skills/` directory, or a linked `~/.claude/settings.json`), or your Claude config `~/.claude.json` (or `$CLAUDE_CONFIG_DIR/.claude.json`) is written through: files land in the link's target, the link stays a link, and the lockfile records the path you configured (`.claude/...`). Removing APM's MCP servers or hook entries rewrites the target the same way. A link that resolves nowhere (dangling or a loop), to a FIFO or device, or that lies outside those locations is refused and named, with the fix: make the link, its target and the target's folder yours, keep the link under a harness root pointing outside APM's and any package's files, or replace it with a regular file. Every `-g` write through a link, an in-place one included, lands in the file APM checked or is refused. `apm.yml` is written in place through a link (the link is kept); `apm.lock.yaml` and receipts refuse a link at any scope. Project scope, including a project rooted at your home directory, keeps refusing every linked config or directory. Explicit dependency `alias:` placement is separate; unrelated user files remain protected.
- **Hook config shared by a home-rooted project and `-g`.** A project rooted at your home directory and user scope both merge hooks into `~/.claude/settings.json`. Each scope owns its own entries: install, update, uninstall and prune in one scope change only that scope's entries, and the file is never deleted while the other scope still records a package. When both scopes install the same package, each keeps its own copy of its hooks; an inline hook copy that both scopes render alike is removed only when no scope still ships that exact event, matcher and command. If the other scope's `apm.lock.yaml` cannot be read, `apm install` and `apm update` exit 1 and change nothing, but only when the run would write the shared file (one of its targets, or a target its own lockfile records).
- **Shared skill assets.** When dependencies at different depths ship a skill
  with the same name, the shallower declaration wins: a package you declare in
  `apm.yml` is deployed in every skill folder over a transitive one, and the
  deeper copy is not written (one warning per skill names the kept and
  skipped packages; `--verbose` lists each skipped copy). When dependencies at the
  same depth ship a skill with the same name, the first declared one wins
  (manifest order, direct dependencies first, transitive ones in lockfile
  order, which sorts by depth and then repository URL, so a marketplace
  dependency keeps its manifest position): it owns the skill's `SKILL.md` and
  every file both ship, in every skill folder, and the others still deploy
  their own unique files. The first install that changes a
  project's winner prints one line naming the skill, the new winner and the
  replaced package; a repeat install prints none. Skills whose own names
  differ but deploy under one name (`Review` and `review`) follow the same
  rule; the install that brings them together prints one warning naming both
  packages and both names, so you can rename one. Reinstalling one package
  preserves the other's unique assets. This applies to project and
  global installs, including shared `.agents/skills/` destinations. Ownership
  and hashes record successfully deployed files, not unrelated destination files.
  Overwrite warnings name the previous owner when known and suggest removing
  one package to avoid the overlap.
  Edited or untracked files remain protected; `--force` permits overwriting
  matching files, not deleting an entire shared directory. Ordinary install
  reconciles changed sources and ownership; `--frozen` keeps the recorded owner
  of overlapping files instead of restoring a relinquished claim.
  An unreadable or missing expected source directory fails installation rather
  than treating an incomplete scan as a successful replacement.
- **Same-name agents, prompts and instructions.** When two dependencies ship
  one that deploys to the same file, the same rule decides on every install:
  the shallower declaration wins, and at the same depth the first declared
  one wins. The other packages' copies are not written, and `apm.lock.yaml`
  records the file under the winner only. Install prints one warning per
  deployed path with the number of packages, the kept one and the skipped ones;
  `--verbose` lists each skipped copy and the rename that would deploy both.
- **Missing context files.** When deploying a file, install warns once per
  link to a missing `.context.md` or `.memory.md` file, even across multiple
  targets. The warning names the source file and missing path without changing
  the link or exit code. Links with a query or fragment use the asset lookup.
  Reusing or restoring a cached Git deployment can skip this check.
- **User-scope root context hint.** Compilation stays explicit. After `apm install -g`, targets with native user-scope instruction files pick up global instructions during install. Targets whose user-scope instruction surface is a root context file require [`apm compile --global`](../compile/#global-compilation); install prints a one-line `[i]` hint and writes no root context file.
- **OpenCode user scope.** `apm install -g --target opencode` deploys skills to
  `~/.agents/skills/`, which OpenCode reads. Run `apm compile -g` to refresh
  `~/.config/opencode/AGENTS.md`, including scoped instruction sections.
  When `XDG_CONFIG_HOME` is an absolute path, that file goes under
  `$XDG_CONFIG_HOME/opencode/` instead, as OpenCode reads it.
- **Skills a harness reads twice.** When a selected harness reads the same
  skill from two folders `apm install -g` wrote, install prints one `[i]` line
  naming the harness and the folders. See
  [User-scope skill folders](../../targets-matrix/#user-scope-skill-folders).
- **Project-scope root context hint.** After `apm install`, targets that require [post-install instruction compilation](../../targets-matrix/#post-install-instruction-compilation) print a one-line `[i]` hint when dependency instructions require `apm compile`. The hint names only the root context files that compile will update.
- **Local edit hint.** Before re-syncing a project install, `apm install` compares the managed files of the remote dependencies being installed with the hashes recorded at deployment. When some were edited locally, it prints one `[i]` hint that this install may overwrite them; run [`apm export-patch`](../export-patch/) before the next install to keep such edits as upstream patches. The install still proceeds. `--dry-run`, global installs, and `apm lock` skip the check.
- **Stale-file cleanup.** Files a still-present package previously deployed but no longer produces, and files of removed dependencies, are removed only with evidence that APM deployed their current bytes: a local deployment receipt, or byte equality with what the locked package version renders (fetched from its locked commit when needed). Lockfile hashes alone are never that evidence. Edited files, and files with no evidence, are kept with a warning naming them; delete them manually if no longer needed. When the evidence disproves the claim instead (no receipt names the file, the locked render runs without it, and the file still matches the hash its lock row records), the file is still kept but leaves the package's `apm.lock.yaml` entry, named once with `Dropped lock claim for <path>: APM did not write it; the file is kept.` A removed dependency's hook entries merged into a shared config such as Claude `settings.json` are retired as `apm uninstall` retires them, and so are a still-declared package's entries once it ships no hook file for that target, or drops an event it shipped before; entries APM did not write, or ones you edited, stay. When APM cannot prove an entry is its own (you edited it, or the `apm-hooks.json` ownership record beside the config is missing or unreadable), it keeps the entry and prints one `[!]` line per entry naming the config file, the package's former hook it matches and its current command, with a next step. The entry stays recorded, so each install names it again until you remove it or restore the deployed one. When `apm-hooks.json` is missing or unreadable, one `[!]` line names the config file instead and keeps all its entries. A reinstall or update adopts such an entry instead of duplicating it only when it is byte-identical to the entry the package writes there and runs a script the package's lockfile entry claims. The package's scripts those entries run stay deployed, so each install names the file again until you resolve it. When a package still ships a hook whose entry you edited, install and update leave your entry as is, write the deployed entry beside it, and name yours once per run until you remove it. Keeping a stale item never changes the exit code: install still exits 0. A merged hook config that is not a regular file (a FIFO, socket or device, or at `-g` a link to one) is never read: install refuses it by name and exits non-zero. The same checks apply to project-local `.apm/` output with recorded concrete target ownership, including after renames, deletions, or target removal; [ambiguous legacy rows](../../lockfile-spec/#unattributed-rows) remain untouched. Shared `.agents/skills/` files stay while another package or target claims them, including a declared target skipped by `--target`. When a removed dependency's skill directory also holds your own files, install deletes APM's files, keeps the directory with yours, and drops the dependency from `apm.lock.yaml`; `apm deps list` then reports it as orphaned and `apm prune` removes its `apm_modules/` copy, as for any removed dependency. When a pull drops a package from both `apm.yml` and `apm.lock.yaml`, a successful install of the whole manifest also removes the files this machine's deployment receipt lists that no lock entry claims, if they still hold the bytes APM wrote; an edited file is kept with a warning. Hooks and extensions of a package still in `apm.lock.yaml`, and files of the project itself or a local bundle, are left to their own cleanup. This holds when the last dependency is removed too. Only the targets the install deploys are cleaned, so a target excluded by `--target` or missing from `targets:` keeps its files, a hook script a merged hook config still runs stays, and files under a skills folder reached through a symbolic link (for example a linked `~/.claude/skills`) are kept. Installs of named packages, `--skill`, `--only`, `--frozen`, `--dry-run`, `apm lock`, failed installs and installs that start without `apm.lock.yaml` keep them; with no dependency declared, install names them so you can delete them. `apm uninstall` of the last dependency keeps an empty `apm.lock.yaml`, so a teammate's next install still cleans up.
  Narrowing one dependency's `targets:` also reconciles its removed targets
  within the current install scope, even when the consumer still enables those
  targets. Successfully removed files lose their file/hash/ledger claims;
  edited files and targets skipped by `--target` retain protective records.
- **Interrupted-install recovery.** After a successful install, APM removes inactive resolution backup directories left by interrupted lock-aware runs. Active install backups and entries that do not match APM's staging name format are preserved. Lockless backups from older APM versions are retained because they may belong to a running install; inactive orphaned activity-lock files are reported for manual cleanup. Stop other APM installs, rerun with `--verbose`, then manually delete the reported paths.
- **Enterprise marketplace gate.** When installing from a `*.ghe.com` marketplace, bare cross-repo `repo:` fields (e.g. `repo: owner/repo`) are refused before any network request runs, preventing dependency-confusion attacks. Host-qualify the field to proceed: `repo: corp.ghe.com/owner/repo` for an enterprise dep, or `repo: github.com/owner/repo` for a declared cross-host dep. A bare field is admitted only when `GITHUB_HOST` is the marketplace host; an `apm.yml` `default_host:` does not admit it.
- **Security scan.** After target, subset, and executable authorization, APM scans
  exactly the source files it can deploy for hidden Unicode, tag-character, and
  bidi-override patterns. Critical findings block the package and make install
  exit `1`; fix the reported files in the package source and reinstall. Use
  `--force` only after reviewing the findings. A FIFO, socket or device in an
  installed package copy under `apm_modules/` is never read or deployed. When
  install re-checks an unchanged copy, it names the file and exits `1` without
  changing the project; remove it, then run `apm install` again.
- **Diagnostic summary.** Output is grouped at the end (collisions, replacements, warnings, errors) instead of inline. Use `--verbose` to expand individual file paths.
- **Malformed hook events.** A deployed hook config (for example `.claude/settings.json`) whose event is not a list of entries, such as `"PreToolUse": null`, is left as written. When a package must merge hooks into that event, install fails naming the file and the event; fix or remove the event, then run `apm install` again.
- **Removed or deselected MCP servers.** APM deletes a runtime's MCP entry only when it matches what the lockfile records APM wrote. An entry you edited afterwards (an added header, a changed type) is kept byte for byte, and install exits `1` with "Preserved MCP connection(s)". A registry server installed by APM 0.25 to 0.34 has no such record: on most runtimes its first removal keeps the entry, warns that it is still configured, exits `0` and stops tracking it, so delete it by hand if you no longer want it. Claude Code, Codex and project-scope Copilot refuse it instead. Running `apm install` once while the server is still declared records the baseline.
- **Unparseable hook and MCP configs.** A hook or MCP config you own that is not valid JSON (or TOML for Codex `config.toml`), such as one with a trailing comma or cut off mid-file, is never rewritten. Install names the file and the parse position and leaves its bytes unchanged. When it needs to merge hooks or MCP servers into that file, it exits 1 (v0.39.2 overwrote a merged hook config instead); when hook cleanup only retires entries APM no longer ships, it prints one warning and exits 0; removing a stale MCP server from such a file still exits 1. Fix or remove the file, then re-run. A config whose top level is not an object, such as `[]`, is refused the same way. Comments (JSONC) count as parse errors, except in JetBrains `mcp.json`, which APM reads as JSONC. A leading UTF-8 byte order mark is valid and kept.
- **Unresolved hook roots.** A hook command that leaves a supported `${PLUGIN_ROOT}` alias unresolved emits a warning naming the package and a concrete repair. Balance quotes around the complete package-relative path, keep it inside the package, then run `apm install` again. See [Hooks and commands](../../../producer/write-primitives/#hooks-and-commands) for accepted quoting forms.
- **Hook scripts outside the package.** A hook entry whose script path resolves outside the package root is not deployed to any target. This covers `${PLUGIN_ROOT}/../x.py`, `./../../x.py` or `../x.py`, a path through a link that leaves the package, and an absolute, drive-letter or home (`~/`, `$HOME/`) script. A script path is a plugin-root or `./` reference, the first operand of an interpreter (`python3 /opt/x.py`, `node22 ...`, also behind `env`, `sudo`, `nohup`, `nice`, `timeout` or `uv run`), or a program that names a script file (`/opt/x.sh`). Each `&&`, `||`, `;`, `|` and newline segment is checked. Data arguments, `/usr/bin/env` and redirections (`> /tmp/log`) are not script paths. An entry whose script path cannot be verified is refused the same way: command substitution (`$(...)`, backticks), here-documents, `eval`, `source` or `.`, escaped or unbalanced quotes, subshells, brace groups or script blocks, background jobs, `env -S`, inline `ruby -e`/`perl -e` code, and unknown wrapper options. `npx`, `bunx`, `pnpm dlx` and `yarn dlx` running a registry package deploy; running a path, that path is checked. Install warns once per entry, naming the package, the path or construct, and the event, and deploys the package's other entries. Keep the script inside the package and spell its path plainly, then run `apm install` again. A script whose name contains `$` or a backtick is rendered single-quoted as an interpreter operand (`bash '<path>'`) on Copilot, Cursor, Gemini and Windsurf, whose hook shells (bash, POSIX sh, PowerShell) keep it literal. Claude rejects such a path; Codex, Kiro, Antigravity, user-scope installs and a script run directly as the program skip the entry with a warning.
- **Declared plugin components.** Every path explicitly listed under a recognized plugin manifest's `agents`, `skills`, `commands`, or `hooks` field must resolve inside that plugin root. A missing or escaping path fails before deployment and lockfile commit; remove the declaration or add the component, then reinstall. Omitted fields and empty lists remain valid.
- **Default registry routing.** When a default registry is configured (project `registries.default` in `apm.yml` or `registry.<name>.default true` in `$APM_HOME/config.json`), unscoped `owner/repo#ref` shorthand deps passed to `apm install` route to the registry instead of GitHub. A `#<version>` selector is required for a package `apm.yml` does not declare yet; omitting it exits `1`. A declared package uses its declared version and source. The selector may be a semver range (`^1.0.0`), an exact version (`1.2.3`), or a non-semver label (`main`, `stable`, `v1.4.2`) -- the registry exact-matches non-semver selectors against its published version list. GitHub probe is skipped for these deps; use the `git:` URL form in `apm.yml` to force the GitHub path (e.g., `- git: https://github.com/owner/repo.git`).

## Examples

### Install everything from apm.yml

```bash
apm install
```

### Install (and add) a specific package

```bash
apm install microsoft/apm-sample-package
apm install https://gitlab.com/acme/coding-standards.git
apm install code-review@acme-plugins#v2.0.0
```

### Install only an MCP server

```bash
# Stdio server via post-`--` argv
apm install --mcp filesystem -- npx -y @modelcontextprotocol/server-filesystem /workspace

# Registry entry
apm install --mcp io.github.github/github-mcp-server

# Remote HTTP server
apm install --mcp my-api --url https://mcp.example.com --header "Authorization=Bearer ${API_TOKEN}"
```

### Pick targets explicitly

```bash
apm install --target claude,cursor
apm install --target all,agent-skills
apm install --exclude codex
```

### Install in CI (no interactive prompts, no policy escape)

```bash
# Fail fast on any drift; never bypass policy in CI.
apm install --parallel-downloads 8
```

For a CI workflow that also gates on `apm audit --ci`, see [Enforce in CI](../../../enterprise/enforce-in-ci/).

### Preview without writing

```bash
apm install --dry-run
apm install microsoft/apm-sample-package --dry-run
apm install -g microsoft/apm-sample-package --dry-run
```

`--dry-run` runs the install pipeline itself and stops before its first write.
It contacts dependency sources like an install (resolution downloads go to the
shared cache and to staging that is rolled back), then applies the same org
policy and MCP checks, so the preview reports what the install would decide,
including `Would be blocked by policy` for a transitive MCP server. It writes
nothing to the project, `apm.lock.yaml`, deployed targets or user
configuration. An unreachable source, missing or unreadable metadata, or a
failed `--frozen` pin check marks the preview incomplete and suppresses
orphan-removal predictions; the exit code stays `0`. A removed dependency's
file the real cleanup would keep (edited, or with no deployment evidence) is
named once in a `[!] Would keep <path>: ...` line, worded as the real run's
`Kept` line, instead of listed for removal; the preview still exits `0`, as the
real install does. Merged hook entries a package stopped shipping are listed
under `Would retire N hook entries that <package> no longer ships:`, with the
real run's lines, for every package whose source is on disk (a local path, or
a locked release already in `apm_modules/`). A package whose new release is
not in `apm_modules/` yet is named once with `Run 'apm install' ...`; the
preview fetches no package content for it. Stale-file integration cleanup and
same-name skill winners are not previewed.

### Redirect writes to a scratch directory

```bash
# Resolve apm.yml + local deps from this directory, but write
# apm_modules/, apm.lock.yaml, and harness files under /tmp/apm-out.
apm install --root /tmp/apm-out --target copilot

# The source tree stays clean; the deploy root holds every artifact.
ls /tmp/apm-out          # apm_modules/  apm.lock.yaml  .github/  .gitignore
```

### Install a local bundle produced by `apm pack`

```bash
apm install ./build/my-bundle
apm install ./my-bundle.zip --as custom-name
apm install ./my-bundle --target opencode
```

Bundle files are copied into each target's layout, except agents for Codex:
those are rendered to TOML in `.codex/agents/` (with `-g`, `~/.codex/agents/`
or `$CODEX_HOME/agents/`), and the lockfile records the rendered hash. An agent
without a description gets one from its leading Markdown heading, else its
name. An agent that cannot be rendered, or whose name or body is empty (Codex
rejects those), is skipped with a warning.

A target you select (`--target`, or `targets:` in `apm.yml`) whose root folder
does not exist yet gets it, as a package install does: with `-g`, `~/.codex`
(or a missing `$CODEX_HOME`), `~/.cursor`, `~/.gemini` or `~/.kiro` is created
and the bundle's approved hooks are written there. `--dry-run` lists those files.

Flags for the dependency resolver, such as `--skill`, `--update` or `--runtime`,
do not apply to a bundle. The install exits `2`, changes nothing and names the
same command without them. To install only some skills, declare the package in
`apm.yml` with a `skills:` selection.

:::note[Claude bundles only]
This imperative route deploys Claude plugin bundles (the default `apm pack`
output). The bundle's `hooks.json` and `hooks/` scripts are registered through
the same hook merge a source install uses, once the exact bundle key printed by
`apm install` is approved in `executables.allow`; until then they are skipped
with one warning. Every later `apm install` (including `--frozen`), `apm update`
and `apm prune` re-checks that exact key against current approvals and org
policy and retires those `hooks.json` entries and `hooks/` scripts when it no
longer holds, in every hook target of the scope, including one the bundle was
installed into with `--target`; `apm audit --ci` reports them first. A bundle Markdown file, such
as a command `.md` or a `SKILL.md`, whose frontmatter declares `hooks` (in any
case), or that is not readable UTF-8 text, waits for the same approval: it is skipped and named until the key is
approved. The approval is recorded in `apm-bundle-markdown-hooks.json` at the
target root (commit it with the deployed files). When it is later revoked or
denied, or no record names a deployed file, the next `apm install`, `apm update`
or `apm prune` retires the file (one you edited, or without a lockfile hash, is
kept and named); `apm audit --ci` does not report them yet. Canvas extensions a
bundle deploys (with the `canvas` experimental flag) follow the same approval, re-check and retirement; a reinstall retires
the extensions the new bundle content no longer ships. Retiring one bundle's
extensions never removes another bundle's or anything outside the target's
extensions directory, and an extension you edited is kept.
Org policy `dependencies.deny` applies to the bundle's package
name (as `_local/<name>`, also when the bundle path is declared in `apm.yml`),
to the bundle path as given, and to every package its `apm.lock.yaml` records: a
denied bundle is refused before any file is written. `dependencies.allow`
judges the bundle only by the packages its `apm.lock.yaml` records, never by its
name; under an allow list, a bundle that records no packages is a violation.
With `enforcement: block` a violating bundle is refused before any file is
written; `warn` reports it and installs. A bundle whose
`apm.lock.yaml` cannot be read is refused; repack it with `apm pack`.
`apm uninstall <bundle>` (or the bundle name) removes the bundle's deployed
hooks, their scripts and lockfile claims; its other files stay. A
portable Agent Plugins v1 package installs declaratively instead:
declare it in `apm.yml` and run `apm install --target copilot`, which deploys
it whole to `.agents/plugins/` without locating or executing Copilot. Stable
Copilot CLI 1.0.81 or newer is required to load it. See
[Native plugins](../../../consumer/install-plugins/#native-plugins).
:::

### Install only a subset of skills from a bundle

```bash
apm install owner/skill-bundle --skill review
apm install owner/skill-bundle --skill refactor   # adds refactor; review is kept (union)
apm install owner/skill-bundle --skill '*'         # reset to all skills
```

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Successful install or `--dry-run` preview. A preview does not certify real install success. For Agent Plugins v1 packages, a mixed install still succeeds when target exclusion skips one package but at least one other package deploys. |
| `1` | Install failure: security scan blocked a critical finding, auth error, manifest or required MCP/LSP config write error, dependency resolution error, Agent Plugins v1 target exclusion left no package deployed on a non-dry-run install, `--frozen` with a missing lockfile, a direct dependency absent from `apm.lock.yaml`, a refused `path:` that a remote package declares (nothing is committed), or an install that deploys files `apm.lock.yaml` does not record, any reported install error (the diagnostic summary closes with `Installation failed with N error(s)`), or unhandled exception. `--force` does **not** suppress general install errors. The diagnostic summary names the cause. |
| `2` | Usage error: no deployment target detectable (no `--target`, no `target(s):` in `apm.yml`, no default target configured via `apm config set target <value>`, and no harness signal in the project), `--ssh` and `--https` both passed, `--frozen` and `--update` both passed, `--root` combined with `--global`, or a Click flag conflict. |

## Notes

- **`--force` is dual-purpose.** It overwrites locally-authored files on collision **and** disables the critical-finding block from the built-in security scan. It does **not** suppress general install errors -- any error reported in the diagnostic summary still exits `1` (matches `npm` / `pip` / `cargo`). It does **not** refresh remote refs -- for routine ref updates, run [`apm update`](../update/). To remediate a blocked package, fix the reported source files and reinstall; `apm audit --strip` only remediates files that are already deployed. See [Drift and secure by default](../../../enterprise/drift-detection/).
- **Agent Plugin target exclusion is fail-loud on non-dry-run total no-ops.** Agent Plugins v1 packages register natively only with the effective `copilot` target today. If every selected target excludes native registration and no other package deploys, a non-dry-run install exits `1` and prints a skill-subpath recovery command such as `apm install kunchenguid/lavish-axi/skills/lavish#main --target codex`. Keep refs after the skill path to install a plain skill bundle, or select `--target copilot` for native registration. Mixed installs that deploy at least one other package still exit `0`. `--dry-run` reports the same decision: it lists the excluded package as `-> skip`, prints the same recovery diagnostic once, and counts only the packages it would install. It still exits `0` and does not certify that a real install will succeed.
- **Declared marketplaces are reconciled first.** With `-g`, `apm install` first applies the user manifest's `marketplaces:` list: it registers missing entries, updates changed ones and removes the ones it added that are no longer listed, leaving `apm marketplace add` registrations untouched. An invalid entry or a failed fetch exits `1` and removes nothing; `--dry-run` previews the changes without fetching or writing. See [Declare marketplaces in your user manifest](../../../consumer/installing-from-marketplaces/#declare-marketplaces-in-your-user-manifest).
- **Target contraction is reconciled.** A narrowed `targets:` in `apm.yml` is reconciled on the next non-dry-run install: deployed files, lockfile ownership, and merge-hook config/sidecar entries for the dropped target are cleaned up, even when no dependency itself changed. A package's own `target:` / `targets:` declaration applies an additional restriction within that effective set. See [Hooks and commands](../../../producer/write-primitives/#hooks-and-commands) for the full intersection and merge-hook config/sidecar details. `apm lock` may refresh the lockfile rows, but it never deletes deployed files from disk.
- **Claude target prompt rewrite.** When deploying to `.claude/commands/`, prompt files with an `input:` front-matter key are rewritten to Claude's `arguments:` shape and `${input:name}` placeholders become `$name`. Argument names must match `^[A-Za-z][\w-]{0,63}$`; rejected names are dropped with a warning.
- **OpenCode command inputs.** For `.opencode/commands/`, `${input:name}` becomes positional `$1..$n` in `input:` order, with no `arguments:` key. A body that also uses native `$1` or `$ARGUMENTS`, and a command target with no argument placeholders, keep the text with a warning.
- **MCP env-var passthrough.** Copilot CLI and Kiro translate `${env:VAR}` to `${VAR}` in their MCP configs. `<VAR>` in `apm.yml` was removed in v1.0.0: install fails before any write and names the `${VAR}` fix; a dependency's such server is held back with one warning. Kiro writes `.kiro/settings/mcp.json` and `~/.kiro/settings/mcp.json` with `0o600` permissions. JetBrains Copilot preserves env references as `${env:VAR}` in `github-copilot/intellij/mcp.json`. Plaintext secrets are never written to disk for these runtime-resolved targets; legacy targets resolve placeholders at install time.
- **MCP config formatting.** When APM updates an existing `.mcp.json`, `.github/mcp.json`, `~/.claude.json` or JetBrains `mcp.json`, it keeps the file's indentation, final newline, line endings, leading byte order mark and non-ASCII text; other layout, such as inline arrays, is normalized. Only APM's entries are added, changed or removed. New or single-line files use 2-space indentation.

### Install from a private registry (experimental)

Enable the feature, configure the registry (in `apm.yml` and/or
`$APM_HOME/config.json`), and run install normally. APM resolves registry-sourced
deps alongside git deps:

```bash
apm experimental enable registries

# Option A: apm.yml has a registries: block and registry-routed deps
apm install

# Option B: workstation config only (no registries: block in apm.yml)
apm config set registry.corp-main.url https://artifactory.corp.example.com/apm
apm config set registry.corp-main.token eyJ...
apm config set registry.corp-main.default true
apm install

# In CI: use env var for the token, never commit it
APM_REGISTRY_TOKEN_CORP_MAIN=eyJ... apm install --frozen
```

See [Registries](../../registries/) for the full setup guide.

## Related

- [`apm update`](../update/) -- refresh dependencies in `apm.yml` to their latest matching versions or refs, with a consent gate.
- [CLI upgrades](../../../consumer/update-and-refresh/#update-the-apm-cli-binary) -- use your package manager, or `apm self-update` for standalone installs.
- [`apm prune`](../prune/) -- remove orphaned packages and stale files.
- [Registries](../../registries/) -- end-to-end guide for registry-sourced dependencies.
- [`apm audit`](../audit/) -- explicit security reporting and remediation after install.
- [`apm targets`](../targets/) -- print which harnesses APM detects in the current directory.
- [Install packages (consumer guide)](../../../consumer/install-packages/) -- task-oriented walkthrough.
- [Manifest schema](../../manifest-schema/) -- field reference for `apm.yml`.
- [Lockfile spec](../../lockfile-spec/) -- field reference for `apm.lock.yaml`.
