---
title: Environment variables
description: Documented public and operator-facing environment variables APM reads, with defaults, allowed values, and scope.
sidebar:
  order: 8
---

Single source of truth for documented public and operator-facing environment variables APM reads. Variables are grouped by purpose. Unless noted, scope is **process** (the running `apm` invocation and any child processes it spawns); a small number toggle behaviour for the entire shell **session**.

For CLI flags that pair with these variables, see the [reference index](./). For token policy and supply-chain guidance, see [Security model](../../enterprise/security/).

## Authentication

PAT / bearer credentials APM reads when cloning packages, calling host APIs, or wiring secrets into agent runtimes. Treat every value here as a secret: never commit, never log, never echo. See [Authentication](../../getting-started/authentication/) for the resolution chain and [Security model](../../enterprise/security/) for token scoping.

| Variable | Purpose | Default | Notes |
|---|---|---|---|
| `GITHUB_APM_PAT` | Fine-grained PAT for APM module access on GitHub-class hosts (github.com, GHE Cloud, GHES). First in the GitHub `modules` precedence chain. | unset | Highest precedence for module clones. Also re-exported into Copilot / Codex runtimes. |
| `GITHUB_APM_PAT_<ORG>` | Per-org PAT override for github.com / GHE Cloud / GHES. `<ORG>` is the org name uppercased with non-alphanumeric chars replaced by `_`. | unset | Wins over `GITHUB_APM_PAT` when the package owner matches `<ORG>`. |
| `GITHUB_TOKEN` | Standard GitHub token. Falls back when `GITHUB_APM_PAT` is unset. Also forwarded to Codex. | unset | Used by `modules`, `copilot`, and `models` purposes. |
| `GH_TOKEN` | `gh` CLI token. Last in the GitHub `modules` chain before `gh auth token` and credential helpers. | unset | Forwarded to the Copilot runtime. |
| `GITHUB_COPILOT_PAT` | First-choice token for the Copilot runtime. | unset | Only consulted by the `copilot` purpose. |
| `GITHUB_PERSONAL_ACCESS_TOKEN` | Forwarded to the Copilot runtime when present. | unset | Not part of the `modules` resolution chain. |
| `APM_STRICT_HOST_CREDENTIALS` | Set to `1` (or `true`/`yes`/`on`) to send `GITHUB_APM_PAT_<ORG>`, `GITHUB_APM_PAT`, `GITHUB_TOKEN` and `GH_TOKEN` only to the configured host (`GITHUB_HOST`, else `github.com`); other `github.com` / `*.ghe.com` hosts use `gh auth token` or a credential helper run without those variables. | unset | Unrecognised values turn strict mode on and print a warning. See [Authentication](../../getting-started/authentication/). |
| `GITHUB_HOST` | GHES / GHE Cloud hostname (e.g. `ghe.example.com`). Switches host classification, transport selection, and auth chain. | `github.com` | Process-wide; affects clone URLs and host detection. Host name, optionally with `:port`: case, a leading `https://` and a trailing slash or dot are ignored; a path, query or credentials fail the first command that needs a host. |
| `GITLAB_APM_PAT` | APM module access on GitLab SaaS or self-managed. First in the `gitlab_modules` chain. | unset | |
| `GITLAB_TOKEN` | GitLab fallback token. | unset | |
| `GITLAB_HOST` | Single self-managed GitLab hostname (e.g. `gitlab.example.com`). | unset | Recognised as GitLab-class for transport / auth. |
| `APM_GITLAB_HOSTS` | Comma-separated list of additional GitLab hostnames to classify as GitLab-class. | unset | Use when you operate multiple GitLab instances. |
| `ADO_APM_PAT` | Azure DevOps PAT for `ado_modules`. | unset | Azure DevOps Services falls back to AAD bearer via `az`, then path-scoped `git credential fill`. Azure DevOps Server uses the PAT then fill; it does not use `az`. |
| `ADO_HOST` | Single on-prem Azure DevOps Server FQDN (e.g. `ado.company.com`). Registers the host as ADO-class for auth and API routing. | unset | Hostname only: no scheme, port, or path. Takes precedence over an overlapping `GITHUB_HOST`. |
| `APM_ADO_HOSTS` | Comma-separated list of on-prem ADO Server FQDNs, all classified as ADO-class. | unset | Entries are trimmed and matched case-insensitively; use for multiple Server instances. |
| `ARTIFACTORY_APM_TOKEN` | JFrog Artifactory token for `artifactory_modules`. | unset | Deprecated alias of `PROXY_REGISTRY_TOKEN`; sent only to the `PROXY_REGISTRY_URL` (or `ARTIFACTORY_BASE_URL`) origin; ignored with a warning when no proxy URL is set. |
| `GIT_SSH_COMMAND` | Standard git SSH command override. APM reads it before composing its own SSH env. | unset | If you set it, APM preserves your value. |
| `APM_GIT_CREDENTIAL_TIMEOUT` | Seconds to wait for a `git credential fill` response; on a timeout APM stops git and the helper's whole process tree. | `60` | Integer-like string, clamped to 1-180; invalid values are ignored. |

## Transport and credential order

Controls how APM clones packages and enumerates refs on Git hosts: `APM_GIT_PROTOCOL` and `APM_ALLOW_PROTOCOL_FALLBACK` select the transport scheme, while `APM_GITHUB_AUTH_FIRST` changes credential order for exact-host `github.com` without affecting transport. These settings can also be persisted via [`apm config set`](../cli/config/) to avoid repeating flags or environment-variable exports.

| Variable | Purpose | Default | Notes |
|---|---|---|---|
| `APM_GIT_PROTOCOL` | Preferred Git protocol for cloning and ref enumeration on shorthand (`owner/repo`) dependencies. Accepted values: `ssh`, `https` (`http` is accepted as an alias for `https`). | unset | Equivalent to `--ssh` / `--https` flag. Resolution: CLI flag → env var → `prefer_ssh` in `~/.apm/config.json` (set with `apm config set prefer-ssh`) → git `insteadOf` rules → HTTPS. |
| `APM_ALLOW_PROTOCOL_FALLBACK` | Set to `1` (or `true`/`yes`/`on`) to enable the legacy cross-protocol fallback chain. When enabled, a failed clone is retried with the opposite protocol. | unset | Equivalent to `--allow-protocol-fallback`. Resolution: CLI flag → env var → `allow_protocol_fallback` in `~/.apm/config.json` (set with `apm config set allow-protocol-fallback`) → `false`. |
| `APM_GITHUB_AUTH_FIRST` | Set to `1` (or `true`/`yes`/`on`) to skip the initial anonymous HTTPS attempt for exact-host `github.com` when a credential resolves. The supported setting for batch and CI runs, where the anonymous API rate limit runs out. | unset | Equivalent to `--auth-first`. Resolution: CLI flag, then env var, then `github_auth_first` in `~/.apm/config.json` (set with `apm config set github-auth-first`), then `false`. See [Authentication](../../getting-started/authentication/#batch-and-ci-runs-hit-the-anonymous-rate-limit). |

## TLS trust

APM verifies package-management HTTPS against the operating-system trust store by default, with bundled `certifi` as the Requests fallback. See [SSL / TLS issues](../../troubleshooting/ssl-issues/) for the full troubleshooting flow.

| Variable | Purpose | Default | Notes |
|---|---|---|---|
| `REQUESTS_CA_BUNDLE` | PEM bundle replacing APM's normal Requests trust. | unset | Wins over `CURL_CA_BUNDLE`, additive trust, and OS injection. |
| `CURL_CA_BUNDLE` | Replacement PEM bundle honored by Requests. | unset | Used when `REQUESTS_CA_BUNDLE` is unset; suppresses additive trust and OS injection. |
| `APM_DISABLE_TRUSTSTORE` | Set to `1` (or `true`/`yes`/`on`) to disable OS/additive trust. | unset | Restores bundled `certifi` unless an explicit Requests/curl replacement is set. |
| `APM_EXTRA_CA_BUNDLE` | Certificate-only PEM bundle added to APM package-management HTTPS. | unset | Retains OS roots, or `certifi` roots on Requests fallback. Invalid selected input fails closed: it must be a readable, non-empty regular file, no larger than 8 MiB, containing ASCII PEM certificates and no private keys. |

Trust resolution is ordered: `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `APM_DISABLE_TRUSTSTORE`, `APM_EXTRA_CA_BUNDLE`, then the normal OS/`certifi` defaults. Higher-precedence controls suppress additive-bundle validation. Unset or blank `APM_EXTRA_CA_BUNDLE` preserves existing behavior.

The additive setting does not derive trust settings for `apm run` children or configure Git, Node, or Rust. Those retain their existing settings; see [runtime coverage](../../troubleshooting/ssl-issues/#runtime-coverage). For isolated Git attempts to GitHub hosts (`github.com`, GHE Cloud `*.ghe.com` and GitHub Enterprise Server), APM inherits your Git `http.sslBackend`, `http.sslCAInfo`, and `http.sslCAPath`; see [Authentication](../../getting-started/authentication/#tls-inspecting-proxy-blocks-the-anonymous-attempt).

## Registry (MCP and proxy)

| Variable | Purpose | Default | Notes |
|---|---|---|---|
| `MCP_REGISTRY_URL` | Override the MCP registry endpoint used by `apm mcp`, `apm install --mcp NAME`, and manifest-driven `dependencies.mcp` installs. HTTPS by default; HTTP requires `MCP_REGISTRY_ALLOW_HTTP=1`. | public registry | When set, registry commands print `Registry: <url> (from MCP_REGISTRY_URL)` and installs print `Using MCP registry: <url> (from MCP_REGISTRY_URL)`. See [`apm mcp`](../cli/mcp/). |
| `MCP_REGISTRY_ALLOW_HTTP` | Set to `1` to permit a plaintext `http://` `MCP_REGISTRY_URL` (development only). | unset | Required to opt in to HTTP; production should always use HTTPS. |
| `MCP_REGISTRY_CONNECT_TIMEOUT` | Connect timeout for registry HTTP calls, in seconds (float). | implementation default | Non-positive / non-numeric values are ignored. |
| `MCP_REGISTRY_READ_TIMEOUT` | Read timeout for registry HTTP calls, in seconds (float). | implementation default | Non-positive / non-numeric values are ignored. |
| `PROXY_REGISTRY_URL` | Enterprise package proxy base URL. See [Registry proxy](../../enterprise/registry-proxy/). | unset | When set, APM resolves package downloads through the proxy. |
| `PROXY_REGISTRY_TOKEN` | Bearer token for `PROXY_REGISTRY_URL`. | unset | Required for authenticated proxies. |
| `PROXY_REGISTRY_ALLOW_HTTP` | Set to `1` to authorize sending `PROXY_REGISTRY_TOKEN` over `http://` to a host that is not loopback or a private network address. | unset | Without it, the token is sent over `http://` only to loopback or private network hosts. Use only for a trusted internal proxy. |
| `PROXY_REGISTRY_ONLY` | Set to `1` to refuse any dependency content not served by the proxy, including marketplace catalogs and lookups in the default MCP registry. Policy fetches and `apm self-update` stay direct; the automatic update check is skipped. | unset | Air-gapped deployments. |
| `APM_REGISTRY_TOKEN_<NAME>` | Bearer token for configured package registry `<NAME>`. | unset | `<NAME>` is the registry name uppercased, with `-` and `.` replaced by `_`. |
| `APM_REGISTRY_USER_<NAME>` / `APM_REGISTRY_PASS_<NAME>` | Basic-auth credentials for configured package registry `<NAME>`. | unset | Used when a bearer token is not supplied. |
| `APM_MARKETPLACE_TOKEN_<NAME>` | Bearer token for a hosted `marketplace.json` registered with `apm marketplace add URL --name <NAME>`. | unset | `<NAME>` normalized like registry names. Sent only within the registered URL's scope; never to packages. See [Private hosted catalogs](../cli/marketplace/#private-hosted-catalogs). |
| `APM_MARKETPLACE_USER_<NAME>` / `APM_MARKETPLACE_PASS_<NAME>` | Basic-auth credentials for that hosted catalog. | unset | Used when no bearer token is set. |
| `ARTIFACTORY_BASE_URL` | Legacy alias for `PROXY_REGISTRY_URL`. | unset | Prefer `PROXY_REGISTRY_URL` in new setups. |
| `ARTIFACTORY_ONLY` | Legacy alias for `PROXY_REGISTRY_ONLY`. | unset | Prefer `PROXY_REGISTRY_ONLY`. |
| `ARTIFACTORY_MAX_ARCHIVE_MB` | Maximum archive size accepted from Artifactory, in MB. | `500` | Integer-like string. |

## Cache and filesystem

| Variable | Purpose | Default | Notes |
|---|---|---|---|
| `APM_CACHE_DIR` | Override the APM cache root. | platform default (XDG / `LOCALAPPDATA`) | Must be writable. Do not share or restore the cache across trust boundaries. See [`apm cache`](../cli/cache/). |
| `APM_NO_CACHE` | `1`/`true`/`yes` disables read and write of the cache for the current invocation. | unset | Equivalent to `--no-cache` on commands that support it. |
| `APM_TEMP_DIR` | Override the temp directory used by clone and download operations. | system default | Useful on Windows when endpoint security blocks `%TEMP%`. Resolution: env var > `temp_dir` in `~/.apm/config.json` > system default. |
| `APM_HOME` | Override the root for APM-owned user metadata and configuration. | `~/.apm` | Must be writable. Does not redirect files deployed to agent targets. |
| `APM_INSTALL_FAST_PATH` | `0`/`false`/`no`/`off` turns off the install fast paths, so a bare `apm install`, `apm install --frozen` or a repeated `apm install -g <local dirs>` always runs the full pipeline. `trace` prints one stderr line saying whether the fast path applied or why it ran the full pipeline. | unset (fast path on) | The fast path applies only when the lockfile, the caches and the live policy prove the full pipeline would produce the same files; any doubt runs the full pipeline. A repeated `apm install -g <local dirs>` (Linux, macOS) replays the previous identical run's output when nothing that run read has changed; it writes nothing. Its records live in `$APM_HOME/verdicts`; delete that directory to clear them. |
| `APM_AUDIT_RECORDS` | `0` makes the `apm audit` drift replay re-integrate every package instead of serving byte-copy packages from the records the verifying install wrote. | unset (records on) | A record serves a package only when the lockfile, the current policy and the package's own source bytes prove the same output; `apm audit --ci` prints how many packages it served. If a served destination no longer holds its served bytes, the replay is refused by name and the drift check fails. |
| `APM_NO_REFLINK` | Any non-empty value disables copy-on-write (reflink) optimisation; APM falls back to plain copies. | unset | Diagnostic / portability escape hatch. |
| `APM_COPILOT_COWORK_SKILLS_DIR` | Override the destination directory for Copilot cowork skills. | platform auto-detect | Resolution: env var > config > auto-detect. |
| `APM_COPILOT_APP_DB` | Override the path to the GitHub Copilot desktop App SQLite database used by the `copilot-app` target. | platform auto-detect | Useful for tests or non-standard Copilot installs. Resolution: env var > auto-detect. |
| `COPILOT_HOME` | Override the GitHub Copilot CLI home for user-scope detection and writes: `apm install -g` instructions, agents, hooks, MCP config (`mcp-config.json`), LSP config (`lsp-config.json`), plugin settings, and skills with `--legacy-skill-paths`. | `~/.copilot` | See [harness home variables](#harness-home-variables). Default skills stay in `~/.agents/skills/`, which Copilot CLI also reads. The Copilot desktop app (`copilot-app`) and `copilot-cowork` targets ignore it; global canvas installs are refused when it is non-default. |
| `CODEX_HOME` | Override the Codex home used for user-scope writes: `apm compile --global` (`AGENTS.md`) and `apm install -g` agents, hooks, and MCP config (`config.toml`). | `~/.codex` | See [harness home variables](#harness-home-variables). Codex skills stay in `~/.agents/skills/`. User-scope auto-detection checks the same directory (`$CODEX_HOME` when set, else `~/.codex/`). |
| `HERMES_HOME` | Override the Hermes home used by user-scope skills and MCP config. | `~/.hermes` | See [harness home variables](#harness-home-variables). Used by the explicit `hermes` target; it does not enable auto-detection. |
| `PI_CODING_AGENT_DIR` | Override the Pi config directory used by user-scope skills and prompt templates. | `~/.pi/agent` | See [harness home variables](#harness-home-variables). Pi reads the same variable. |
| `APM_BROAD_FETCH_DEPTH` | Maximum commit depth used by the bare-cache broad fetch when resolving git refs. | `50` | Integer-like string; tune for very deep histories where ref resolution misses. |
| `XDG_CONFIG_HOME` | Selects OpenCode's user root for user-scope writes: `apm install -g` skills, agents, commands, MCP and LSP config (`opencode.json`), and `apm compile --global` (`AGENTS.md`) go to `$XDG_CONFIG_HOME/opencode`. | unset (`~/.config/opencode`) | See [harness home variables](#harness-home-variables). OpenCode resolves its global config the same way. |
| `XDG_CACHE_HOME` | Standard XDG base-directory variable APM consults when `APM_CACHE_DIR` is unset (Linux / macOS). | unset | Honoured per the XDG spec. |
| `LOCALAPPDATA` | Standard Windows variable APM consults when `APM_CACHE_DIR` is unset. | OS-provided | Used to derive the default Windows cache path. |
| `CLAUDE_CONFIG_DIR` | Override the user-scope destination Claude reads for skills, agents, LSP plugin, and MCP config. | `~/.claude` | See [harness home variables](#harness-home-variables). User-scope MCP servers are managed in `$CLAUDE_CONFIG_DIR/.claude.json` (including installation and stale cleanup); when unset or blank, APM uses `~/.claude.json`. |

### Harness home variables

`COPILOT_HOME`, `CODEX_HOME`, `CLAUDE_CONFIG_DIR`, `HERMES_HOME` and
`PI_CODING_AGENT_DIR` follow one rule for user-scope (`-g`) commands:

- Unset or blank: the harness default (`~/.copilot`, `~/.codex`, `~/.claude`,
  `~/.hermes`, `~/.pi/agent`).
- Absolute path (`~` is expanded): that directory, inside or outside your home.
- Relative path: rejected with an error naming the variable. APM never resolves
  it against the current directory.
- `CLAUDE_CONFIG_DIR` and `COPILOT_HOME` naming one folder outside your home,
  with both harnesses selected: rejected before anything is written. Point them
  at different folders, or keep the shared folder inside your home.

`XDG_CONFIG_HOME` selects OpenCode's root as `$XDG_CONFIG_HOME/opencode`. As
the XDG Base Directory spec requires, it applies only when set to an absolute
path; an unset, blank or relative value keeps `~/.config/opencode`, and `~` is
not expanded.

Each value is a separate profile of the same harness. Profiles share one user
lockfile; a global install or uninstall changes files only under the selected
profile. Files written to another profile, such as `~/.copilot` before you set
`COPILOT_HOME` or `~/.config/opencode` before you set `XDG_CONFIG_HOME`, stay
in place. Run `apm install -g` again to deploy into the newly selected root.

`apm uninstall -g` removes a package from the selected profile only; while another
profile still has its files, the package stays in your user `apm.yml`. Run
`apm uninstall -g <pkg>` under each value you installed with to remove it fully.
If you installed under two custom values with APM 0.40.x or earlier, an
uninstall under the earlier value can stop for lack of deployment evidence:
run `apm install -g`, then `apm uninstall -g <pkg>`, under that value.

### `APM_HOME` path contract

`APM_HOME` is the single root for APM-owned user metadata. When it is unset or
empty, the root is `~/.apm`. When set, global commands and lifecycle processing
use the same overridden root:

| State | Path |
|---|---|
| User manifest | `$APM_HOME/apm.yml` |
| User lockfile | `$APM_HOME/apm.lock.yaml` |
| Installed package metadata and content | `$APM_HOME/apm_modules/` |
| User configuration | `$APM_HOME/config.json` |
| Marketplace registrations | `$APM_HOME/marketplaces.json` |
| Marketplace cache and version pins | `$APM_HOME/cache/marketplace/` |
| Lifecycle trust | `$APM_HOME/scripts-trust.json` |
| Lifecycle logs | `$APM_HOME/logs/` |
| Lifecycle lock and deployment receipts | `$APM_HOME/.apm-lifecycle.lock`, `$APM_HOME/deployment-receipts/` |

This applies to user-scope operations such as `apm install --global`, `apm
update --global`, `apm uninstall --global`, `apm lock --global`, `apm deps ...
--global`, `apm compile --global`, `apm marketplace`, `apm lifecycle`, and `apm
config`. `apm prune` is project-scope only. Other pages write `~/.apm` for the
default location.

A leading `~` is expanded, and a relative `APM_HOME` resolves against the
directory APM started in, so commands that change directory keep using the same
root. If that directory no longer exists, APM exits with an error; set an
absolute `APM_HOME` instead. Changing `APM_HOME` does not
move an existing `~/.apm`; copy the files yourself if you want to keep them.

These paths are outside the contract:

- The download cache follows `APM_CACHE_DIR` (see above); the update-check
  timestamp stays in the operating-system cache directory.
- Runtimes installed by `apm runtime setup` stay under `~/.apm/runtimes/`.
- `apm install --global` keeps its installation identity at `~/.apm-local/`,
  beside the deployment root, like deployed target files.
- State-changing commands also hold `~/.apm-local/.apm-lifecycle.lock`, so
  commands run with different `APM_HOME` values wait for each other instead of
  racing on the same project or target directories.

`APM_HOME` does **not** redirect target deployment. Precedence:

1. APM metadata: `APM_HOME`, then `~/.apm`.
2. Target files: the target's own home variable when it has one (for example
   `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `COPILOT_HOME`, `HERMES_HOME`, or
   `PI_CODING_AGENT_DIR`), then the
   operating-system home.

The two families never fall back to each other: a target variable does not
move APM metadata, and `APM_HOME` does not move target files.

To isolate APM metadata for a temporary global install:

```bash
export APM_HOME="$(mktemp -d)/apm"
apm install --global example-org/example-package
```

The manifest, lockfile, modules, configuration, and lifecycle state remain
under `$APM_HOME`; deployed target files still go to their normal user-scope
destinations. For complete filesystem isolation, also run with an isolated
operating-system home and/or set the selected targets' home variables.

## Policy

| Variable | Purpose | Default | Notes |
|---|---|---|---|
| `APM_POLICY_DISABLE` | Set to `1` to skip policy discovery and enforcement for **the entire shell session**. Loudly logged. | unset | Equivalent to the per-invocation `--no-policy` on commands that expose it. The only escape hatch for `apm deps update`. Refused under a [machine policy](../../enterprise/apm-policy/#set-a-machine-policy-as-an-administrator) with `required: true`. See [`apm policy`](../cli/policy/). |
| `APM_POLICY_SOURCE` | A local policy file or `https://` URL that replaces Git-remote policy discovery for project `install`, `update`, `lock`, `audit --ci` and `policy status`. No policy request is derived from the Git remote. | unset | Fails closed when the source cannot load or `policy.hash` does not match. `--no-policy` is then a usage error; `APM_POLICY_DISABLE=1` still wins. User scope (`-g`) ignores it and says so once; use `apm config set policy-source` there. See [Select a policy source instead of discovery](../../enterprise/apm-policy/#select-a-policy-source-instead-of-discovery). |
| `APM_GITLAB_POLICY_REPO` | Override the org policy project name auto-discovered on GitLab (gitlab.com and self-managed). | `apm-policy` | A single project-name segment only; no slash or leading `.` / `_`. GitLab rejects the GitHub-family candidate cascade (`.github-private`, `.github`, `.apm`, `_apm`). See [Policy Files](../../enterprise/apm-policy/#where-it-lives). |

## External scanners

These keys are consumed by a third-party SARIF scanner (e.g. SkillSpector), not
by APM itself. APM forwards them to the scanner subprocess **only** when LLM
mode is active for that run (`apm audit --external <name> --external-llm` or
`external.<name>.llm true`); otherwise they are stripped from the scanner's
environment. APM never stores them. Requires the `external-scanners`
experimental flag.

| Variable | Purpose | Default | Notes |
|---|---|---|---|
| `OPENAI_API_KEY` | API key SkillSpector uses for LLM-powered analysis. | unset | Forwarded only when LLM mode is active. If `--external-llm` is set and no key is present, the scan fails closed. |
| `NVIDIA_INFERENCE_KEY` | Alternative API key SkillSpector accepts for LLM-powered analysis. | unset | Same forwarding / fail-closed semantics as `OPENAI_API_KEY`. |

## Debugging and output

| Variable | Purpose | Default | Notes |
|---|---|---|---|
| `APM_DEBUG` | Any non-empty value enables low-level debug logging in download, file ops, and clone-cache paths. | unset | Verbose; use for troubleshooting only. |
| `APM_LOG_LEVEL` | Override the CLI logging level. | implementation default | Debugging escape hatch. |
| `APM_VERBOSE` | `1` enables verbose output for the install pipeline. APM also sets this internally when `--verbose` is passed. | unset | |
| `APM_PROGRESS` | Force the install TUI on or off: `always`/`on`/`1`/`true`/`yes` to force on; `never`/`quiet`/`off`/`0`/`false`/`no` to force off; `auto` (default) lets APM decide based on `CI`, `TERM`, and TTY. | `auto` | The CLI sets `APM_PROGRESS=quiet` when `--quiet` is passed. |
| `CI` | Standard CI marker. When truthy (`1`/`true`/`yes`), APM disables the install TUI and adjusts a few interactive defaults. | unset | Read; never written. |
| `TERM` | Standard terminal type. `""` or `dumb` disables the install TUI. | OS-provided | Read; never written. |

## Documented elsewhere

These variables are documented with the command that reads them.

| Variable | Read by | See |
|---|---|---|
| `GITHUB_URL`, `APM_REPO`, `VERSION`, `APM_RELEASE_METADATA_URL`, `APM_RELEASE_BASE_URL`, `APM_INSTALLER_BASE_URL`, `APM_PYPI_INDEX_URL`, `APM_NO_DIRECT_FALLBACK` | Installer scripts and `apm self-update` | [Installation](../../getting-started/installation/#installer-options), [`apm self-update`](../cli/self-update/#enterprise-bootstrap-mirrors) |
| `SOURCE_DATE_EPOCH` | `apm lock export` (default SBOM timestamp) and `apm pack --format agent-plugin` (`packed_at`) | [`apm lock`](../cli/lock/#export-sbom-inventory) |

## Experimental and internal

These variables exist in the codebase but are not part of the documented contract. Behaviour and naming may change without notice. Do not rely on them in production scripts.

| Variable | Purpose | Default | Notes |
|---|---|---|---|
| `APM_RESOLVE_PARALLEL` | Tunes parallelism in the dependency resolver. | implementation default | Subject to change. |
| `APM_TIERED_RESOLVER` | Set to `0`/`false`/`no`/`off` to disable the tiered git-ref resolver (per-run cache + commits API + bare `rev-parse` + legacy clone) and force every `install`/`update`/`outdated` ref resolution through the legacy shallow-clone path. Emergency rollback for #1369. | `1` (on) | Subject to change. Removal expected once the tiered stack has soaked through a release. |
| `APM_LEGACY_SKILL_PATHS` | Toggles legacy skill-path layout in integration targets. | unset | Compatibility shim; will be removed. |
| `APM_NO_SCRIPTS` | Disables all lifecycle scripts (install, update, uninstall, and compile). | unset | Internal safety/test switch; prefer executable trust policy in production. |
| `APM_NON_INTERACTIVE` | Forces non-interactive behavior. | unset | Used by automation and tests. |
| `APM_E2E_TESTS` | Marks the process as an end-to-end test run; relaxes some interactive guards. | unset | Test harness only. Do not set in normal use. |
