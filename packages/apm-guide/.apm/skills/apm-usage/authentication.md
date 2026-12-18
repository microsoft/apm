# Authentication

## CLI bootstrap and release lookup

CLI bootstrap/update metadata recovery is separate from package authentication. See [Public release metadata](https://microsoft.github.io/apm/getting-started/installation/#public-release-metadata) for token precedence and bounded anonymous retry, and [mirror migration](https://microsoft.github.io/apm/getting-started/installation/#enterprise-bootstrap-mirror-mode) for final-endpoint configuration.

## GitHub MCP authentication

MCP authentication is separate from repository authentication below. For a
recognized GitHub MCP server, the first nonempty variable wins:
`GITHUB_COPILOT_PAT`, `GITHUB_TOKEN`, `GITHUB_APM_PAT`, then
`GITHUB_PERSONAL_ACCESS_TOKEN`. No per-org or credential-helper fallback runs.
Runtime-capable targets write the selected variable's native reference;
literal-only targets retain their existing token behavior.

A nonempty string manifest `Authorization` value wins, regardless of header-name
casing. Registry headers alone do not disable automatic authentication.
Reinstalling the same declaration does not automatically repair existing
credentials. Follow [Repairing existing credentials](https://microsoft.github.io/apm/consumer/install-mcp-servers/#repairing-existing-credentials)
to preserve custom fields, use environment references and rotate exposed
credentials.
See [GitHub MCP token injection](https://microsoft.github.io/apm/consumer/install-mcp-servers/#token-injection-github-mcp-server).

## Getting a token

```bash
# Check for, and set up, a working credential for a host
apm auth github.com

# Also validate the credential against the host's REST API
apm auth gitlab.com --check

# Export the resolved token into the current shell
eval "$(apm auth github.com --export)"
```

`apm auth` does not register a marketplace or install anything; it only
resolves or helps you create a token for `HOST`. With `--export`, stdout is
exactly one LF-terminated `export VAR='<token>'` line with the real token;
narration goes to stderr.

## Token precedence chain

For public `github.com` HTTPS repositories, APM makes one anonymous attempt before checking any token source. The attempt removes GitHub token variables, credential-bearing HTTP headers, and credential helpers while preserving CA settings, safe URL rewrites, non-credential HTTP headers, and `credential.interactive=never`. It also inherits `http.sslBackend`, `http.sslCAInfo`, and `http.sslCAPath` from user and system Git config, so a corporate CA configured there still applies. GHE Cloud (`*.ghe.com`) and GitHub Enterprise Server Git attempts inherit the same three keys.

If the anonymous attempt still fails at TLS, `--auth-first` / `APM_GITHUB_AUTH_FIRST=1` / `apm config set github-auth-first true` skip it for exact-host `github.com` when a credential resolves (with no credential, APM still tries anonymously as a last resort) and print a one-time `[!]` warning. See [Authentication: TLS-inspecting proxy blocks the anonymous attempt](https://microsoft.github.io/apm/getting-started/authentication/#tls-inspecting-proxy-blocks-the-anonymous-attempt).

Only HTTP 401, 403, 404, or an equivalent Git authentication failure unlocks the fallback chain below. DNS, TLS, timeout, and GitHub throttle failures do not prompt for credentials. Ordinary credentials are cached per `(host, port, org)` for the process. A private `github.com` helper fallback adds the repository path to that scope, so later phases reuse it without applying that credential to another repository. APM never writes the credential into persistent cache keys or stored remote URLs.

A Git request that carries an APM-managed credential never follows a redirect to another host (`http.followRedirects=false`). A move on the same scheme, host and port (a renamed repository) is retried once at the new URL with the same credential; a move to another host fails with an `[x]` naming both hosts. A `followRedirects` setting in your own Git config (any URL scope) does not change this. Requests without a credential keep Git's default.

Individual-file API throttling can select the existing sparse-Git fallback.
A separate Git authentication challenge then unlocks the same credential chain,
including an existing `gh` login, without requiring a new PAT. The API throttle
alone never rotates credentials or retries the API with authentication. If Git
also fails, diagnostics retain both failures.

Resolving a ref to a commit works the same way: when the anonymous commits API
is throttled, APM reads the commit from `git ls-remote` (not the REST quota). If
that also fails, the command exits non-zero naming the dependency and
`APM_GITHUB_AUTH_FIRST`; it never locks a dependency without `resolved_commit`.
A 5xx, an unreadable commits-API answer, or an unreachable API falls back to one `git ls-remote` on the same host; only if that also fails does the command exit non-zero, with a remedy for the cause. A body-only 403
("secondary rate limit", "API rate limit exceeded", "abuse detection
mechanism") is a throttle on GitHub hosts, never an auth challenge. Every other
host follows the same rule: GitLab reads the commits API JSON `id` and falls back
to `git ls-remote` on a throttle, 5xx or unreachable API; generic Git, Bitbucket,
Azure DevOps and SSH remotes resolve with one `git ls-remote` per repository; a
failure exits non-zero naming the dependency. After a throttle the listing reuses
the throttled call's credential (none if it was anonymous). Artifactory routes
are the only exclusion and keep the warn-and-lock-without-commit behaviour.
On `*.ghe.com` and GitHub Enterprise Server a throttled commits API also falls
back to `git ls-remote` on the same host, reusing the credential and auth
context of the throttled call (no new resolution, `gh` or credential fill); if
that fails the command exits non-zero naming the dependency, without the
`APM_GITHUB_AUTH_FIRST` hint, which applies only to `github.com`.
`APM_GITHUB_AUTH_FIRST=1` is the supported setting for batch and CI runs, not
only for TLS-inspecting proxies.

Managed GitHub, GitLab, and Azure DevOps credentials use process-scoped
Authorization headers. They are never embedded in Git URL userinfo.

Before each dependency Git operation that uses a remote URL, APM checks the
longest matching rewrite. It rejects rewrites that embed credentials, switch to
insecure transports such as `http://` or `git://`, use remote-helper syntax
such as `ext::` or `https::`, or send a network remote to a different host. A
managed HTTPS credential cannot cross a scheme, host, or port boundary.
Same-host SSH rewrites and local mirrors remain credential-free.

If a rewrite is rejected and it should be safe, inspect the effective Git
config and matching `insteadOf` rules, then retry:

```bash
git config --show-origin --get-regexp '^url\..*\.insteadOf$'
```

Remove or replace the rule only if it is unsafe or misconfigured.

If the selected rewrite is a `file://` mirror and the clone fails, verify that
the local path exists and is readable. Fix or remove that rewrite; host
credentials cannot repair a missing local mirror.

APM snapshots the effective Git config, validates the longest matching rewrite,
and passes that fixed result to the child Git process. It drops malformed
ambient HTTP headers before it applies either an anonymous empty-header fence or
one path-scoped AuthResolver header. For effective URLs outside HTTP(S), APM
skips the `http.extraHeader` URL-match probe. Dependency clones ignore Git
templates and checkout hooks.

When fallback is required, APM checks these sources in order:

| Priority | Variable | Scope | Notes |
|----------|----------|-------|-------|
| 1 | `GITHUB_APM_PAT_{ORG}` | Per-org | Org name uppercased, hyphens to underscores |
| 2 | `GITHUB_APM_PAT` | Global | Falls back to git credential if rejected |
| 3 | `GITHUB_TOKEN` | Global | Shared with GitHub Actions |
| 4 | `GH_TOKEN` | Global | Set by `gh auth login` |
| 5 | `gh auth token --hostname <host>` | GitHub-like hosts | Active `gh auth login` account |
| 6 | `git credential fill` | Per-host | System credential manager. APM forwards `path=<owner>/<repo>` so Git Credential Manager users with `credential.useHttpPath = true` get per-URL account selection (no account-picker prompt). |
| -- | None | -- | No credential was available after an auth-shaped anonymous failure |

APM checks the active `gh` CLI account before invoking OS credential helpers. This reduces ambiguous multi-account prompts on hosts like github.com. If the `gh` CLI is not installed or no account is active, APM skips this step silently and continues to `git credential fill`.

This anonymous-first rule applies only to `github.com` HTTPS. GHE Cloud, GHES,
GitLab, SSH, local paths, and generic hosts keep their existing authentication
and transport behavior. Azure DevOps Services uses `ADO_APM_PAT`, then `az`
bearer, then path-scoped `git credential fill`. Azure DevOps Server uses
`ADO_APM_PAT` then fill.

Wherever a request is tried anonymously first (`github.com`, and GitLab
operations that start anonymously), no credential source above is consulted
until that same host challenges it: HTTP 401, a 403 that is not a rate limit,
git's "Authentication failed" / "could not read Username", or a 404 that may
hide a private repository (never on Azure DevOps). Network, TLS, timeout, proxy
and 5xx errors resolve nothing; a rate limit (403 throttle or 429) never
resolves or sends a credential; an anonymous success resolves nothing.

GHES is auth-first: every credentialed GHES request (commits API, ref
listing, validation, clone, sparse checkout, file download, cache key)
resolves the credential exactly once, up front, per repository origin,
including install-time validation of host-less shorthand (it parses to the
`GITHUB_HOST` host). The one exception is the raw `owner/repo` probe used when
a package string does not parse, which tries anonymously first and sends a
credential only on an auth challenge: a 401, or a 404 that GHES returns for a
private repository.

Every credential value APM resolves (env var, `gh auth token`, git credential
helper, Azure CLI, registry and catalog variables, URL userinfo) is masked in
console, log, `--json` and Git diagnostic output, with its URL-encoded and
Basic-auth forms. Values under 8 characters are not guaranteed to be masked, so
do not share logs that contain short passwords as-is.

For multi-account Git Credential Manager setups, see the [Multi-account Git Credential Manager](https://microsoft.github.io/apm/getting-started/authentication/#multi-account-git-credential-manager) section in the main authentication guide.

## SSH clone prerequisites

APM runs git clones non-interactively. Before using an SSH dependency, make
sure its key is already available to SSH. Unlock a passphrase-protected key
first (for example, with `ssh-add <key-file>`). In CI, load a dedicated deploy
key non-interactively or use token-backed HTTPS.

APM uses the selected transport for clone/fetch and semver tag discovery. When
`prefer-ssh` selects SSH, strict mode does not silently probe HTTPS.

## Marketplace transport

For in-repository plugins from GitLab and generic git marketplaces, an SSH
registration stays SSH when APM generates the concrete `git:` and `path:`
dependency. Existing SSH keys keep working instead of the dependency being
rewritten to HTTPS. A `github.com` marketplace registered over SSH is
pre-flighted with `git ls-remote` over SSH as well, so a private marketplace needs
only an SSH key, not a GitHub token. Named refs on an SSH dependency also
resolve through Git rather than the HTTPS commits API.

Generic marketplace HTTPS sources may use the native Git credential helper from
your Git configuration. Generic HTTP fetches suppress credential channels, HTTPS-
to-HTTP rewrites are rejected, and generic SSH stays token-free. See the
[full transport policy](https://microsoft.github.io/apm/getting-started/authentication/#generic-marketplace-git-transport).

## Private hosted marketplace catalogs

A hosted `marketplace.json` URL registered with `--name` authenticates with
its own variables. `{NAME}` is that name, uppercased, `-`/`.` -> `_`.

| Env var(s) | Sent as |
|------------|---------|
| `APM_MARKETPLACE_TOKEN_{NAME}` | `Authorization: Bearer <token>` |
| `APM_MARKETPLACE_USER_{NAME}` + `APM_MARKETPLACE_PASS_{NAME}` | `Authorization: Basic <base64(user:pass)>` |

Command output masks APM credential variable values; `*_USER_{NAME}` holds a
username and is not masked, so put a token used as a username in the
`*_TOKEN_{NAME}` or `*_PASS_{NAME}` variable.

```bash
export APM_MARKETPLACE_TOKEN_CORP=your_token
apm marketplace add https://catalog.example.com/team/marketplace.json --name corp
```

The catalog URL, query included, is recorded in `apm.lock.yaml`: put
credentials in these variables, never in the URL (APM warns on query keys
such as `token` or `sig`), and rotate any credential put in a catalog URL.

- Only `--name` binds a name to the URL; re-adding it with another URL fails
  until `apm marketplace remove NAME`. Names mapping to the same variables
  are rejected.
- Sent only within the registered origin, directory and query, checked on
  every redirect; HTTPS-to-HTTP is refused. No Git, registry or `.netrc`
  fallback, and never sent with package downloads.
- 401, 403 or a sign-in redirect: `Access to marketplace 'NAME' was denied`
  naming the variable, exit 1, never served from cache.

## GitLab hosts

`gitlab.com` is detected automatically. For self-managed GitLab, set
`GITLAB_HOST`, list multiple hosts in `APM_GITLAB_HOSTS`, or mark a single
object-form dependency with `type: gitlab`:

```yaml
- git: https://code.acme.com/platform/standards.git
  type: gitlab
```

`GITLAB_APM_PAT` and `GITLAB_TOKEN` apply only to `gitlab.com` and hosts trusted
through `GITLAB_HOST` or `APM_GITLAB_HOSTS`. `type: gitlab` selects backend/API
routing only; other hinted hosts use host-scoped `git credential fill` or
public access and do not receive global GitLab tokens. GitHub PAT variables are
not used for GitLab-class hosts.

GitLab token scopes: a fine-grained token needs Code: Download, Repository:
Read and Commit: Read on the projects or group (User: Read only for
`apm auth --check`); a classic token needs `read_repository`, plus `read_api`
for commit lookups and `--check`. On a token that cannot read `/user` (HTTP 403
`insufficient_scope` / `insufficient_granular_scope`), `apm auth --check` keeps
the credential, says repository access is not checked, and exits 0; a 401 or
any other 403 is rejected (exit 1).
See the main [authentication guide](https://microsoft.github.io/apm/getting-started/authentication/)
for the full host-class precedence rules.

## Per-org setup

Use per-org tokens when accessing packages across multiple organizations:

```bash
export GITHUB_APM_PAT_CONTOSO=ghp_token_for_contoso
export GITHUB_APM_PAT_FABRIKAM=ghp_token_for_fabrikam
```

**Naming rules:**
- Uppercase the org name
- Replace hyphens with underscores
- Example: `contoso-microsoft` -> `GITHUB_APM_PAT_CONTOSO_MICROSOFT`

## Fine-grained PAT requirements

Required permissions:
- **Metadata:** Read
- **Contents:** Read
- **Repository access:** All repos or specific repos

**Important:** The resource owner must be the **organization**, not your user
account. User-scoped fine-grained PATs cannot access org repos even if you are
a member.

For SSO-protected orgs, authorize the token under Settings > Tokens > Configure SSO.

## Azure DevOps (ADO)

Azure DevOps Services supports PAT, Azure CLI bearer, and path-scoped git
credential fill; the GitHub token chain does not apply. The recommended
approach is `az login`; explicit PATs and Git Credential Manager are also
supported. Resolution order:

1. `ADO_APM_PAT` env var if set
2. AAD bearer from `az account get-access-token` if `az` is installed and signed in
3. After an auth failure: path-scoped `git credential fill` (Git Credential
   Manager), asked for `org/project/_git/repo` and sent as HTTP Basic
   `username:password`
4. If the helper is empty or rejected: an error listing every step in order

Every ADO operation uses this chain (validation, clone, ref resolution,
`apm update` pre-flight, file downloads, org policy discovery, marketplace).
Auth failures are HTTP 401/403, a redirect to the ADO sign-in service, an
HTML sign-in page instead of the file, or a Git auth error. DNS, TLS,
timeout, and not-found errors stop the chain. ADO requests use only the
credential chosen by the chain (an unrelated `~/.netrc` entry is ignored).
For the helper credential only, APM runs `git credential approve` after
success and `git credential reject` after an HTTP 401 for it (once per
repository per run; never for 403, sign-in redirects, network or TLS errors,
`ADO_APM_PAT`, or `az` tokens; helper errors never fail the command). It sets
`GCM_INTERACTIVE=0` when `APM_NON_INTERACTIVE` or `CI` is set or stdin is not
a terminal.

```bash
# Recommended: bearer mode (no env var needed)
az login --tenant <tenant-id>
apm install dev.azure.com/org/project/_git/repo

# Alternative: PAT mode
export ADO_APM_PAT=your_ado_pat
apm install dev.azure.com/org/project/_git/repo
```

ADO paths use the 3-segment format: `org/project/repo`. Auth is always required.
`apm marketplace check` uses the PAT-to-bearer-to-fill chain. See
[Marketplace source bases](package-authoring.md#marketplace-source-bases) for
ADO marketplace URL authoring.

**Finding your tenant ID:** visit `https://dev.azure.com/{org}/_settings/organizationAad`,
or run `az login` and inspect `az account show --query tenantId -o tsv`.

If `ADO_APM_PAT` is rejected with HTTP 401/403 or a recognized Git authentication
failure, APM tries an available `az` bearer for clone, preflight, semver tag,
and marketplace ref resolution. A successful bearer retry warns:
`[!] ADO_APM_PAT was rejected for {host}; fell back to az cli bearer.`

When auth fails entirely, APM prints a targeted diagnostic (not a generic "not accessible"
message). For `apm update`, a pre-flight auth check runs before any files are
modified -- on failure you see `No files were modified`.

### On-prem Azure DevOps Server

For self-hosted Azure DevOps Server installations (not Azure DevOps Services at
`dev.azure.com`), tell APM which hostname to treat as ADO:

```bash
# Single server
export ADO_HOST=ado.corp.example.com
export ADO_APM_PAT=your_ado_pat
apm install ado.corp.example.com/DefaultCollection/project/_git/repo

# Explicit HTTPS port belongs in the dependency URL, not ADO_HOST
apm install https://ado.corp.example.com:8443/DefaultCollection/project/_git/repo

# Multiple servers
export APM_ADO_HOSTS=ado1.corp.example.com,ado2.corp.example.com
```

`ADO_HOST` registers a single on-prem host; `APM_ADO_HOSTS` accepts a
comma-separated list for environments with multiple ADO Server instances.
Values are hostnames only (no scheme, port, or path), trimmed, matched
case-insensitively, and must be valid FQDNs. Explicit HTTPS ports belong in
the dependency URL. The first path segment is the server collection.
Root-hosted collection URLs are supported; `/tfs/` or another server
base-path prefix is not currently supported.

Azure DevOps Server uses `ADO_APM_PAT` then path-scoped `git credential fill`.
The Azure CLI bearer fallback applies to Azure DevOps Services, not Server.

`GITHUB_HOST` alone classifies a custom hostname as GitHub Enterprise Server.
When `ADO_HOST` or `APM_ADO_HOSTS` also names that host, the ADO
configuration takes precedence and excludes GitHub credentials. You do not
need to unset `GITHUB_HOST`.

### ADO auth troubleshooting

Initial PAT/bearer diagnostics describe those sources, not the later helper
retry. Git credential fill runs only after an operation reports an auth failure;
DNS, TLS, and timeout errors do not trigger it.

| Symptom | Cause | Fix |
|---|---|---|
| `Azure DevOps requires authentication. You have two options` | No PAT and no az session | Install `az` from https://aka.ms/installazurecli and run `az login --tenant <tenant>`, or set `ADO_APM_PAT` |
| `ADO_APM_PAT is set, but the Azure DevOps request failed` | Stale or wrong-org PAT, no az | Rotate the PAT, run `az login --tenant <tenant>`, or store a Git Credential Manager credential |
| `ADO_APM_PAT was rejected; az cli bearer was also rejected` | PAT and az both failed | `unset ADO_APM_PAT`, run `az login --tenant <correct-tenant>`, or store a Git Credential Manager credential |
| `Azure DevOps Server requires ADO_APM_PAT or a Git credential helper` | On-prem Server, no PAT or fill | Set `ADO_APM_PAT` or store a repository credential in Git Credential Manager (`az` does not apply) |
| `Azure DevOps authentication failed. Tried in order: ...` | Every chain step failed (each step's outcome is listed) | Refresh `ADO_APM_PAT`, run `az login` on Services, or store a repository credential in Git Credential Manager |
| `Azure CLI is installed but could not get a token for Azure DevOps: <reason>` | `az` failed to issue a token (for example `AADSTS50076`, MFA required) | Run `az login` (with `--tenant` if the reason names a tenant), or set `ADO_APM_PAT` |
| On-prem host classified as GHES / GitHub credentials selected | `GITHUB_HOST` set without an ADO host configuration | Add `ADO_HOST=your-ado-server.example.com` (or list it in `APM_ADO_HOSTS`); ADO takes precedence |

## GitHub Enterprise Server (GHES)

```bash
export GITHUB_HOST=github.company.com
export GITHUB_APM_PAT_MYORG=ghp_ghes_token
apm install myorg/internal-package       # resolves to github.company.com
apm pack                                 # marketplace.json also resolves against github.company.com
```

`GITHUB_HOST` takes a host name, optionally with `:port`. Case, a leading
`https://` and a trailing slash or dot are ignored; a path, query or
credentials stop the command with an error before any host is contacted.

Mixed hosts in one command: the server's package and explicit `github.com/`
packages each keep their own host, subpath and ref. The server's entry is
written as shorthand, so keep `GITHUB_HOST` set when reinstalling:

```bash
export GITHUB_HOST=github.company.com
apm install --global \
  github.company.com/myorg/internal-skills/.agents/skills/jdk-installer#v2.1.0 \
  github.com/example/android-skills/performance/analyzer#main
```

Without `GITHUB_HOST`, a custom host is not GitHub-class: the package is
refused with a hint to set `GITHUB_HOST` (and write `github.com/` before
GitHub entries in apm.yml) or to use a `git:` + `path:` object entry. When
`GITHUB_HOST` already names another server, keep it and add the second
server's package as a `git:` + `path:` object entry; changing `GITHUB_HOST`
would re-home existing shorthand entries.

## GitLab (SaaS or self-managed)

GitLab `path:` single-file sparse fetches follow the clone transport policy:
`--ssh`, `APM_GIT_PROTOCOL`, saved `prefer-ssh`, and opt-in
`--allow-protocol-fallback` / `APM_ALLOW_PROTOCOL_FALLBACK`. In strict mode,
APM passes the selected SSH/SCP URL to Git with its user, host, port, and
requested ref intact; safe Git `insteadOf` rewrites still apply. If the
effective transport remains SSH, failure never unlocks REST, even with a
PAT available. Fix SSH or declare the HTTPS web endpoint.

Default HTTPS compatibility remains. REST requires an exhausted Git plan
and an executed effective HTTPS attempt matching the API's normalized
scheme/host/port. HTTP is not upgraded; HTTPS rewritten to SSH/local does
not qualify. Opt-in alternate protocol reuses the declared custom port and
warns, without mapping SSH aliases to web hostnames. See the
[GitLab fetch policy](https://microsoft.github.io/apm/getting-started/authentication/#gitlab-saas-and-self-managed)
and [GitLab hosts](#gitlab-hosts) for token trust.

## GHE Cloud data residency (*.ghe.com)

```bash
export GITHUB_APM_PAT_MYENTERPRISE=ghp_enterprise_token
apm install myenterprise.ghe.com/platform/standards
```

No public repos exist on `*.ghe.com` -- auth is always required.
APM calls the REST API at `https://api.<subdomain>.ghe.com` and Git at
`<subdomain>.ghe.com`; allow both through your proxy or firewall.

`GITHUB_APM_PAT` (and `GITHUB_TOKEN`, `GH_TOKEN`) is sent to `github.com`
and to any `*.ghe.com` host a dependency names. There is no per-host token;
`GITHUB_APM_PAT_{ORG}` scopes a token to one organization name on any of
these hosts. GHES joins this chain only when `GITHUB_HOST` names it.

`APM_STRICT_HOST_CREDENTIALS=1` (also `true`/`yes`/`on`; unrecognised values
turn it on with a warning) keeps those env tokens on the configured host
(`GITHUB_HOST`, else `github.com`). Other `github.com` / `*.ghe.com` hosts get
`gh auth token` and `git credential fill` run without GitHub token variables;
sign in with `gh auth login --hostname <host>` or a credential helper.

## Enterprise Managed Users (EMU)

- EMU orgs live on `github.com` (e.g., `contoso-microsoft`) or `*.ghe.com`
- Use standard PAT prefixes (`ghp_`, `github_pat_`)
- Fine-grained PATs must use the EMU org as resource owner
- EMU accounts cannot access public repos on github.com
- If mixing enterprise and public repos, use separate tokens

## Artifactory proxy (air-gapped environments)

```bash
export PROXY_REGISTRY_URL=https://artifactory.company.com/apm-remote
export PROXY_REGISTRY_TOKEN=your_bearer_token
export PROXY_REGISTRY_ONLY=1                   # optional: proxy-only mode
```

`PROXY_REGISTRY_TOKEN` is sent only to the scheme, host and port of
`PROXY_REGISTRY_URL`; explicit-FQDN dependencies on other hosts get no
proxy token. The deprecated `ARTIFACTORY_APM_TOKEN` is ignored (with one
warning) when no proxy URL is configured.

When `PROXY_REGISTRY_ONLY=1`, APM downloads every package through the proxy
and sends no probe or listing to the source host. It also refuses marketplace
catalogs the proxy cannot serve (Azure DevOps, generic git, URL, or no
`PROXY_REGISTRY_URL`) and lookups in the default MCP registry (set
`MCP_REGISTRY_URL` to a proxied registry). Two requests stay direct by design:
the org policy fetch (the governance channel; APM prints one `[i]` line naming
its origin) and an explicit `apm self-update`; the automatic update check is
skipped. APM fetches exact versions only and does not
list versions through the proxy, so semver ranges (`#^1.2.0`) and
`apm view <pkg> versions` fail with an actionable error and `apm outdated`
reports git deps as unknown. Pin the exact upstream tag (`#v1.2.3`) and commit
`apm.lock.yaml`, or install from a registry that implements the APM Registry
HTTP API.

## Registry tokens (experimental)

REST-based APM registries (behind `apm experimental enable registries`) use
a **separate** credential chain from the GitHub / ADO token chains above.
Tokens are scoped per registry name as declared in `apm.yml`'s `registries:`
block (or in `~/.apm/config.json`).

Credentials are released only when `registry.<name>.url` in
`~/.apm/config.json` matches the request destination. Configure this
user-owned URL even when a project declares the same registry. Project-only
registry declarations are anonymous, and credentials are never sent over
HTTP.
Redirects are followed only on the configured registry's origin and under
its URL path (at most 3 hops); credentials are re-sent only on those hops.

**Env-var naming:** `APM_REGISTRY_TOKEN_{NAME}` where `{NAME}` is the
registry name uppercased, with `-` and `.` mapped to `_`.

| Registry name | Env var |
|---------------|---------|
| `jf-skills` | `APM_REGISTRY_TOKEN_JF_SKILLS` |
| `corp-main` | `APM_REGISTRY_TOKEN_CORP_MAIN` |
| `corp.snapshots` | `APM_REGISTRY_TOKEN_CORP_SNAPSHOTS` |

**Auth modes:**

| Env var(s) | Sent as |
|------------|---------|
| `APM_REGISTRY_TOKEN_{NAME}` | `Authorization: Bearer <token>` |
| `APM_REGISTRY_USER_{NAME}` + `APM_REGISTRY_PASS_{NAME}` | `Authorization: Basic <base64(user:pass)>` |

Bearer wins when both forms are set.

**Token precedence (per registry, highest wins):**

1. `APM_REGISTRY_TOKEN_{NAME}` (or `APM_REGISTRY_USER_{NAME}` + `APM_REGISTRY_PASS_{NAME}`) env var
2. `registry.<name>.token` in `~/.apm/config.json` (via `apm config set`)
3. Unauthenticated -- APM sends the request anonymously first; remediation
   pointing at `APM_REGISTRY_TOKEN_<NAME>` is printed only on `401`/`403`

```bash
# Bearer token for registry "jf-skills"
apm config set registry.jf-skills.url https://registry.example.com
export APM_REGISTRY_TOKEN_JF_SKILLS=eyJ...

# Or HTTP Basic
export APM_REGISTRY_USER_JF_SKILLS=alice@example.com
export APM_REGISTRY_PASS_JF_SKILLS=secret

# Or stored in user config (never committed)
apm config set registry.jf-skills.token eyJ...
```

**Relationship to other chains:** `APM_REGISTRY_*` is a distinct prefix
from `GITHUB_APM_PAT_*`, `ADO_APM_PAT`, `PROXY_REGISTRY_*`, and
`ARTIFACTORY_APM_TOKEN`. There is no collision: registry-routed deps go
through the registry chain only; Git-routed deps continue through the
GitHub / ADO chains above. A single project with both registry and Git
deps uses both chains side-by-side.

**Sanitization trap:** distinct registry names can collapse to the same
env var (`corp-main`, `corp.main`, `Corp-Main` all sanitize to
`APM_REGISTRY_TOKEN_CORP_MAIN`). Do not declare two registries whose
names sanitize identically. Prefer hyphenated lowercase names.

Tokens MUST NOT appear in repo YAML. In `apm.yml`, a `token:` field
under a `registries:` entry is rejected at parse time (token trap). In
`apm-policy.yml`, a top-level `token:` key is not a recognized policy
field and surfaces as an "Unknown top-level policy key" warning rather
than a hard parse error -- but storing tokens there is still
unsupported and committing one would leak the secret into the repo.
Store tokens in env vars or `~/.apm/config.json` only.

## External scanner LLM keys (experimental)

When LLM-powered analysis is enabled for an external SARIF scanner (`apm
audit --external <name> --external-llm`, behind `apm experimental enable
external-scanners`), the scanner reads its own API key from your
environment -- `OPENAI_API_KEY` or `NVIDIA_INFERENCE_KEY`. APM **never
stores, prompts for, or persists** these keys; they come straight from
your shell environment and are forwarded to the scanner subprocess only
when LLM mode is active for that run, then stripped otherwise. If
`--external-llm` is set and no key is present, the scan fails closed with
an actionable error. Scanner stderr is secret-redacted before APM surfaces
it in any error or log. Do not pass keys as scanner flags (`--external-args`
rejects secret-looking flags) -- export them as env vars instead.

## Install validation chain

`apm install <package>` validates a virtual subdirectory package (`owner/repo/path#ref`) before writing it to `apm.yml`. The chain mirrors the actual clone auth path so a credential that succeeds for `git clone` is never false-rejected by the installer:

1. **Marker-file probes** -- `apm.yml`, `SKILL.md`, `plugin.json`, `.github/plugin/plugin.json`, `.claude-plugin/plugin.json`, `.cursor-plugin/plugin.json`, `README.md`. On public `github.com`, APM first checks them through `raw.githubusercontent.com` only and stops at the first hit; per-marker raw + Contents API probes run only if none is found. Fast positive signal; absence is not a failure.
2. **Contents API directory probe** -- `GET /repos/{owner}/{repo}/contents/{path}?ref={ref}`. Confirms the directory exists at the ref.
3. **`git ls-remote`** with the install auth chain (PAT header-injected, then plain HTTPS w/ credential helper, then SSH if `--ssh` or `--allow-protocol-fallback`). Confirms the ref exists.
4. **Shallow `git fetch --depth=1 --filter=tree:0` + `git ls-tree`** at the resolved ref -- the path probe that confirms the subdirectory exists at that ref. Required to close the fail-open hole where step 3 would otherwise pass any successful repo handshake.

Steps 3 and 4 only run for explicit `#ref` pins (not for unpinned default-branch deps), and only when the API steps fail. Azure DevOps tokens (PAT or AAD bearer) are injected via `http.extraheader` (`Authorization: Bearer ...`) and never embedded in the clone URL.

**Yellow signal:** when steps 1-2 fail and steps 3-4 succeed, APM emits a stderr warning -- `[!] API validation skipped for {pkg}; resolved via git credential fallback.` This is security-relevant: a scoped fine-grained PAT may have *correctly* rejected a package on the API surface and the broader git credential chain accepted it. Operators should be able to see that signal in default CI logs.

**Terminal error** when all four steps fail: `[x] all probes failed (marker-file, Contents API, git ls-remote, shallow-fetch) -- verify the path and ref exist and that your credentials have read access (run with --verbose for the full probe log)`.

```bash
# See the full probe log when validation fails
apm install --verbose owner/repo/path#v1.2.0
```

## Troubleshooting

```bash
# Diagnose the auth chain -- shows which token source is used
apm install --verbose your-org/package

# Increase git credential timeout (default 60s, max 180s)
export APM_GIT_CREDENTIAL_TIMEOUT=120
```

### Custom-port hosts and per-port credentials

Self-hosted Git instances on non-standard ports (e.g. Bitbucket Datacenter
on port 7999) are now first-class. APM sends `host=<host>:<port>` to
`git credential fill` per the [`gitcredentials(7)`](https://git-scm.com/docs/gitcredentials)
protocol; the credential cache and token resolution are also keyed by
`(host, port)` so distinct PATs on the same hostname do not collide.

Whether the helper actually returns per-port credentials depends on the
backend:

| Helper | Honors port-in-host? |
|---|---|
| git-credential-manager (GCM) | Yes |
| macOS Keychain (`osxkeychain`) | Yes (stores full `host:port` as key) |
| `libsecret` (Linux) | Yes (port in URI) |
| `gh auth git-credential` | No -- but only used for GitHub hosts, which do not use custom ports |

To verify what your helper returns for a custom-port host, use the
helper-agnostic command APM itself calls:

```sh
printf 'protocol=https\nhost=<host>:<port>\n\n' | git credential fill
```

If APM resolves the wrong credential for a custom-port host, confirm your
helper keys by `host:port`; otherwise either switch helpers or store the
credential under a fully qualified `https://<host>:<port>/` URL.

### SSH connection hangs on corporate/VPN networks

APM tries SSH when selected or cross-protocol fallback is enabled. It forces
`BatchMode=yes`, disables askpass and HTTP credential channels, and uses a
30-second connection timeout so SSH attempts fail without prompting.

To override the SSH command (e.g., custom key path), set `GIT_SSH_COMMAND`
in your environment. APM forces `BatchMode=yes` and appends
`-o ConnectTimeout=30` unless it finds `ConnectTimeout` already present.
