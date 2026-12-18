---
title: apm config
description: Read and write APM CLI configuration
sidebar:
  order: 10
---

Read and write APM CLI configuration stored in `$APM_HOME/config.json`
(default `~/.apm/config.json`).

## Synopsis

```bash
apm config                       # show current configuration
apm config get [KEY]             # read a key, or print the user config summary
apm config list                  # alias for get with no key
apm config set KEY VALUE         # write a key
apm config unset KEY             # remove a key
```

## Description

`apm config` manages the user-level CLI configuration file at `$APM_HOME/config.json` (default `~/.apm/config.json`). It is independent of `apm.yml`, which describes a project. With no subcommand, `apm config` prints a table that combines:

- **Project** values from `apm.yml` in the current directory (when present): name, version, entrypoint, MCP dependency count, and compilation settings.
- **Global** values from `$APM_HOME/config.json`: CLI version, `temp-dir`, and any other set keys.

Use `get`/`set`/`unset` to manipulate individual keys. Boolean values accept `true`, `false`, `yes`, `no`, `1`, or `0`.

## Subcommands

### `apm config`

Show the merged project + global configuration as a table. Falls back to plain text if `rich` is unavailable.

### `apm config get [KEY]`

Print the value of `KEY`. With no argument, prints the user config summary: effective values for core user-settable keys. Noise-reduction defaults and unset optional values -- such as the stable self-update channel, unset self-update install directory, and disabled transport preferences -- are omitted until configured.

### `apm config list`

Alias for `apm config get` with no argument; produces the same user config summary. With the `registries` flag enabled, the summary also lists each configured `registry.<name>` entry.

Credential values are never printed. A stored token shows as `******** (set)` (or `Not set`), URLs are shown without embedded `user:password@` credentials and with query values masked, and values of credential flags such as `--api-key` show as `[REDACTED]`. There is no flag to reveal a stored token; read `$APM_HOME/config.json` directly if you need it.

:::note
Familiar with `npm config list` or `git config --list`? `apm config list` is the equivalent.
:::

### `apm config set KEY VALUE`

Write `KEY` to `$APM_HOME/config.json`. Validates the value before writing:

- `temp-dir` must be an existing, writable directory. The path is expanded (`~`) and stored absolute.
- `target` must be a valid install target token (or comma-separated list), using the same validator as `apm install --target`.
- `self-update.channel` must be `stable` or `prerelease`.
- `self-update.install-dir` is optional on Unix. When set, it is expanded and stored absolute, then passed as `APM_INSTALL_DIR` when the environment variable is absent. It must match the existing launcher; leaving it unset preserves the detected installation. Windows behavior is unchanged.
- `copilot-cowork-skills-dir` must be absolute after expansion; the directory itself does not need to exist.
- `policy-source` must be an `https://` URL or a local policy file; a file path is stored absolute.
- `mcp-registry-url` must be an `http://` or `https://` URL with a valid host. Embedded credentials, invalid ports, query strings, fragments, and other schemes are rejected. A persisted `http://` endpoint needs no `MCP_REGISTRY_ALLOW_HTTP=1` opt-in.
- Boolean keys reject anything outside the accepted truthy/falsy strings.

### `apm config unset KEY`

Remove `KEY` from `$APM_HOME/config.json`. No-op if the key is not set. Supported unset keys: `target`, `self-update.channel`, `self-update.install-dir`, `temp-dir`, `copilot-cowork-skills-dir`, `prefer-ssh`, `allow-protocol-fallback`, `github-auth-first`, `audit-on-install`, `external.<name>.{llm,args}`, `mcp-registry-url`, `policy-source`, and `registry.<name>.{url,token,default}`. After unsetting a key the effective value falls back to the environment variable, then the built-in default. Other boolean keys are reset by `set`-ing them to their default.

## Configuration keys

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `target` | target token | unset | Default target for package, MCP, and LSP phases of `apm install` and `apm update` when `--target` and `apm.yml target(s)` are absent. Uses the same parser as `apm install --target` (single or comma-separated). Setting it is deprecated (one warning); use `apm targets add`. In a project whose `apm.yml` declares `targets:`, it is your personal default: a harness outside the team set gets the team's files for you only, and `apm.lock.yaml` never changes. |
| `self-update.channel` | enum | `stable` | Default release channel for `apm self-update`: `stable` selects the latest stable release; `prerelease` selects the newest non-draft prerelease. Both pass the selected release to the installer as one normalized `VERSION`. `APM_SELF_UPDATE_CHANNEL` overrides config. |
| `self-update.install-dir` | path | unset | Optional launcher preference; `APM_INSTALL_DIR` overrides it. On Unix, a set value must match the existing launcher and unset preserves it; neither migrates. Windows uses the installer destination/default. |
| `temp-dir` | path | system temp | Directory used for clone and download operations. Useful when the OS temp directory is locked down (for example, corporate Windows endpoints rejecting `%TEMP%` with `[WinError 5]`). |
| `allow-protocol-fallback` | boolean | `false` | Enable the legacy cross-protocol fallback chain. When true, APM retries a failed clone with the opposite protocol (SSH -> HTTPS or HTTPS -> SSH). Equivalent to `--allow-protocol-fallback` or `APM_ALLOW_PROTOCOL_FALLBACK=1`. |
| `prefer-ssh` | boolean | `false` | Prefer SSH transport for shorthand (`owner/repo`) dependencies. Equivalent to `--ssh` or `APM_GIT_PROTOCOL=ssh`. |
| `github-auth-first` | boolean | `false` | Skip the initial anonymous HTTPS attempt for exact-host `github.com` when a credential resolves. Equivalent to `--auth-first` or `APM_GITHUB_AUTH_FIRST=1`. See [Authentication](../../../getting-started/authentication/#tls-inspecting-proxy-blocks-the-anonymous-attempt). |
| `copilot-cowork-skills-dir` | absolute path | auto-detected | Override the resolved Cowork OneDrive skills directory. Requires the `copilot-cowork` experimental flag for `set`. |
| `audit-on-install` | enum | `off` | Default content-audit mode for `apm install`: `off` / `warn` / `block`. `warn` records findings in the install summary; `block` halts on critical findings. Overridable per-install with `--audit` / `--no-audit`; an org policy `security.audit.on_install` floor can raise it. Requires the `external-scanners` experimental flag for `set`. |
| `external.<name>.llm` | boolean | unset | Opt a SARIF scanner into LLM-powered analysis (`<name>` validated against supported scanners). SkillSpector default is offline. LLM mode makes outbound API calls and needs `OPENAI_API_KEY` or `NVIDIA_INFERENCE_KEY`. Overridable per-run with `--external-llm` / `--no-external-llm`. Requires the `external-scanners` experimental flag. |
| `external.<name>.args` | string | unset | Extra scanner CLI flags, stored shlex-split as a list (e.g. `"--model gpt-4o"`). A value starting with `-` needs `--` first: `apm config set -- external.<name>.args "--model gpt-4o"`. Allowlist-validated per adapter at run time. Overridable per-run with `--external-args`. Requires the `external-scanners` experimental flag. |
| `mcp-registry-url` | URL | GitHub MCP Registry | Persist a private MCP registry endpoint. Accepts `http://` or `https://` URLs. Provides a persistent fallback below `MCP_REGISTRY_URL` and above the built-in default, and applies to every registry lookup: `apm mcp list`, `apm mcp search`, `apm mcp show`, `apm install --mcp NAME`, and the `dependencies.mcp` entries `apm install` reads from `apm.yml`. |
| `policy-source` | file path or `https://` URL | unset | The org policy `apm install -g`, `update -g` and `uninstall -g` enforce. Fails closed when it cannot load. Project commands ignore it (they use `APM_POLICY_SOURCE`). See [Govern user-scope installs](../../../enterprise/govern-every-machine/#govern-user-scope-installs). |
| `registry.<name>.url` | URL | unset | Base URL for registry `<name>`. Requires `registries` experimental flag. |
| `registry.<name>.token` | string | unset | Bearer token for registry `<name>`. Stored in `$APM_HOME/config.json`; never in repo-tracked files. Requires `registries` experimental flag. |
| `registry.<name>.default` | boolean | `false` | Mark `<name>` as the user-scoped default registry. Only one registry may be default at a time; setting `true` clears any previous default. Requires `registries` experimental flag. |

### Deprecated keys

`auto-integrate` has no effect: no command reads it. `apm config get` and `apm config set` still accept it, so existing scripts keep working, but print a deprecation warning; `set` stores the value and reports `Stored auto-integrate=<value> (no effect)` instead of a success line. It is not listed in the config summary and will be removed in a future release.

### Resolution order

`temp-dir` and `copilot-cowork-skills-dir` are resolved at runtime as:

1. Environment variable (`APM_TEMP_DIR`, `APM_COPILOT_COWORK_SKILLS_DIR`)
2. Value in `$APM_HOME/config.json`
3. Built-in default (system temp / platform auto-detection)

`mcp-registry-url` follows a four-layer precedence chain (CLI flag wins):

1. `--registry <url>` flag on `apm mcp install` / `apm install --mcp` (used immediately and persisted on the dependency in `apm.yml`)
2. `MCP_REGISTRY_URL` environment variable
3. `mcp-registry-url` value in `$APM_HOME/config.json`
4. Built-in default, the curated GitHub MCP Registry

A per-dependency `registry:` URL in `apm.yml` overrides the chain for that entry
only. Plaintext `http://` needs `MCP_REGISTRY_ALLOW_HTTP=1` when it arrives from
the environment or from `apm.yml`; a URL you persisted with `apm config set`
needs no opt-in, since setting it is already the explicit choice.

`allow-protocol-fallback` and `prefer-ssh` (transport selection) follow the layered precedence:

1. CLI flag (`--allow-protocol-fallback`, `--ssh`) -- highest priority
2. Environment variable (`APM_ALLOW_PROTOCOL_FALLBACK=1`, `APM_GIT_PROTOCOL=ssh`)
3. Value in `$APM_HOME/config.json` (`apm config set ...`)
4. Built-in default (`false` / no preference)

`github-auth-first` follows the same layered shape, but it is a credential-order
setting, not a transport selector -- see [`apm install`'s `--auth-first`](../install/#cache-and-network):

1. CLI flag (`--auth-first`) -- highest priority
2. Environment variable (`APM_GITHUB_AUTH_FIRST=1`)
3. Value in `$APM_HOME/config.json` (`apm config set github-auth-first true`)
4. Built-in default (`false`: anonymous-first for exact-host `github.com`)

Registry tokens are resolved as:

1. `APM_REGISTRY_TOKEN_<NAME>` environment variable (uppercase name, `-`/`.` -> `_`)
2. `registry.<name>.token` in `$APM_HOME/config.json`
3. Unauthenticated (APM surfaces a remediation hint on 401/403)

Registry URLs are merged at install time (highest wins):

1. `apm-policy.yml`
2. Project `apm.yml` `registries:` block
3. User workspace `$APM_HOME/apm.yml`
4. `registry.<name>.url` in `$APM_HOME/config.json`

Default registry selection (highest wins):

1. `registries.default` in project `apm.yml`
2. The registry entry in `$APM_HOME/config.json` with `"default": true` (set via `registry.<name>.default true`)

`apm self-update` installer inputs resolve as:

1. Explicit `VERSION` pins the release.
2. Otherwise, `APM_SELF_UPDATE_CHANNEL` overrides persisted `self-update.channel`; `stable` applies when neither is set.
3. The selected stable or prerelease release becomes the normalized installer `VERSION` and, for GitHub/GHES downloads, the raw-script tag.
4. `APM_INSTALLER_BASE_URL` remains authoritative when set; APM appends only the platform script name.
5. `APM_INSTALL_DIR` overrides persisted `self-update.install-dir`. On Unix, either value must match the detected launcher; if neither is set, APM preserves it. Windows uses its installer destination/default. Neither setting migrates a Unix install; see [ownership and migration](../../../getting-started/installation/#unix-install-ownership-and-migration).

Self-update config intentionally does **not** persist credentials, registry tokens, mirror URLs, commands, or installer arguments. Credentials continue through the existing auth path; mirror URLs remain invocation-scoped environment variables.

## Examples

Show everything:

```bash
apm config
```

Persist a default install target (deprecated: it prints one warning and still
works; use `apm targets add <harness> --local` for just you, or
`apm targets add <harness>` for the team):

```bash
apm config set target claude   # set the default once
apm config get target          # claude
apm install                    # no --target needed: deploys to claude
apm config unset target        # clear it (back to auto-detection)
```

Changing this default does not retarget an existing installation during audit.
Audit uses current manifest targets or recorded deployment identities; see
[`apm audit`](../audit/).

On Unix, leaving `self-update.install-dir` unset already preserves the detected launcher. Optionally persist a matching directory for an existing installation:

```bash
apm config set self-update.channel prerelease
apm config set self-update.install-dir ~/.local/bin
apm self-update
apm config unset self-update.channel
apm config unset self-update.install-dir
```

Persist SSH transport preference (no more `--ssh` on every install):

```bash
apm config set prefer-ssh true
apm config get prefer-ssh
# Remove the persisted preference:
apm config unset prefer-ssh
```

Persist cross-protocol fallback (useful when migrating from SSH to HTTPS or vice versa):

```bash
apm config set allow-protocol-fallback true
apm config get allow-protocol-fallback
```

Persist the github.com auth-first opt-out:

```bash
apm config set github-auth-first true
apm config get github-auth-first
# Remove the persisted preference:
apm config unset github-auth-first
```

Pin a writable temp directory on Windows:

```bash
apm config set temp-dir C:\apm-temp
apm config get temp-dir
```

Use the env var instead of persisting a value:

```bash
export APM_TEMP_DIR=/var/tmp/apm-work
apm install
```

Override the Cowork skills directory (experimental):

```bash
apm experimental enable copilot-cowork
apm config set copilot-cowork-skills-dir ~/Library/CloudStorage/OneDrive-Contoso/Cowork/skills
apm config unset copilot-cowork-skills-dir
```

Persist a private MCP registry URL (no more exporting the env var every session):

```bash
apm config set mcp-registry-url https://mcp.internal.example.com
apm config get mcp-registry-url
# Remove the persisted URL (falls back to MCP_REGISTRY_URL env, then the default GitHub MCP Registry):
apm config unset mcp-registry-url
```

Configure a private registry (experimental):

```bash
apm experimental enable registries
apm config set registry.corp-main.url https://artifactory.corp.example.com/artifactory/api/apm/corp-main-local
apm config set registry.corp-main.token eyJ...
apm config set registry.corp-main.default true
apm config get registry.corp-main.url
apm config get registry.corp-main.token    # registry.corp-main.token: ******** (set)
apm config get registry.corp-main.default
apm config unset registry.corp-main.token
```

With URL, token, and default set in `config.json`, a project can omit the top-level `registries:` block from `apm.yml` and still route shorthand deps through `corp-main`. See [Registries](../../registries/).

Configure an external scanner (experimental):

```bash
apm experimental enable external-scanners
apm config set external.skillspector.llm true
apm config set -- external.skillspector.args "--model gpt-4o"   # -- ends option parsing
apm config get external.skillspector.llm
apm config unset external.skillspector.args
```

See [External scanners](../../../integrations/external-scanners/).

## Configuration file

- **Location:** `$APM_HOME/config.json` (default `~/.apm/config.json`)
- **Format:** JSON object, one entry per stored key.
- **Created on first read** with `{"default_client": "copilot"}`. Hand-editing is supported but `apm config set` is preferred -- it validates input and normalizes paths.

Internal JSON keys use snake_case (`install_target`, `self_update_channel`, `self_update_install_dir`, `temp_dir`, `allow_protocol_fallback`, `prefer_ssh`, `github_auth_first`, `copilot_cowork_skills_dir`, `policy_source`); CLI keys use kebab-case or dotted namespaces (the CLI `target` key is stored as `install_target`). The CLI translates between the two.

## Related

- [`apm install`](../install/) -- consumes `target`, `temp-dir`, and `allow-protocol-fallback` / `prefer-ssh` / `github-auth-first`.
- [`apm self-update`](../self-update/) -- consumes `self-update.channel` and `self-update.install-dir`.
- [`apm experimental`](../experimental/) -- gates `copilot-cowork-skills-dir` and `registry.*` keys.
- [Environment variables](../../environment-variables/) -- `APM_ALLOW_PROTOCOL_FALLBACK` and `APM_GIT_PROTOCOL` are the env-var equivalents of the transport keys; `APM_GITHUB_AUTH_FIRST` is the env-var equivalent of the credential-order `github-auth-first` key.
- [Registries](../../registries/) -- full private registry setup guide.
