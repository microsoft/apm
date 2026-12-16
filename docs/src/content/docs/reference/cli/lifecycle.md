---
title: apm lifecycle
description: Inspect, test, and scaffold lifecycle scripts for install/update/uninstall/compile events.
sidebar:
  order: 22
---

Lifecycle scripts fire custom actions (shell commands, HTTPS webhooks) at key
moments during `apm install`, `apm update`, `apm uninstall`, and `apm compile`. This command
group provides all tooling to discover, validate, test, scaffold, and manage
trust for lifecycle script files.

Project-source scripts (`apm.yml` `lifecycle:`) are **skipped by default** until
explicitly trusted, preventing arbitrary command execution on clone.

For the full conceptual guide, schema reference, and security model, see
[Lifecycle Scripts](../../../enterprise/control-executables/#lifecycle-scripts).

## Synopsis

```bash
apm lifecycle
apm lifecycle init [--force]
apm lifecycle validate
apm lifecycle test [EVENT] [--verbose] [--execute]
apm lifecycle trust
apm lifecycle untrust
```

## Subcommands

### `apm lifecycle` (list)

List all lifecycle scripts discovered from policy, user, and project sources.
There is no separate `list` subcommand; the group command lists by default.

```bash
apm lifecycle
```

Output columns: event name, script type (`command` or `http`), target (command
string or URL), and source (`policy`, `user`, or `project`).

Returns an informational message when no scripts are discovered.

### `apm lifecycle init`

Scaffold a starter `lifecycle:` block into the existing `apm.yml` manifest.

```bash
apm lifecycle init            # injects lifecycle: into apm.yml
apm lifecycle init --force    # overwrite an existing lifecycle: block
```

| Flag | Description |
|---|---|
| `--force` | Overwrite an existing `lifecycle:` block. |

`lifecycle init` and other state-mutating APM commands share one per-user
cross-process lock. A concurrent command waits up to 120 seconds, then reports
which lock is busy and asks you to retry after the active operation finishes.

### `apm lifecycle validate`

Validate all discovered script files (project/user `apm.yml`, admin `*.json`) for schema errors.

```bash
apm lifecycle validate
```

Checks across all three discovery sources (policy, user, project). Reports:

- Missing or unsupported `version` field (admin JSON only)
- Missing `scripts` object (admin JSON only)
- Unknown lifecycle event names
- Unknown script types
- Missing `bash`/`command`/`run` for command scripts
- Missing or non-HTTPS `url` for HTTP scripts
- Embedded credentials in URLs

Exits `1` if any errors are found.

### `apm lifecycle test`

Fire a synthetic lifecycle event through all discovered scripts. Dry-run by
default: shows which scripts would run without executing them. Pass `--execute`
to actually run them. `--execute` goes through the same gate as install:
`APM_NO_SCRIPTS`, org `executables.deny_all` and project script trust, so run
`apm lifecycle trust` first for project scripts.

```bash
apm lifecycle test                        # dry-run post-install (default event)
apm lifecycle test post-update            # dry-run a specific event
apm lifecycle test post-install --execute # actually run post-install scripts
apm lifecycle test pre-install -v         # verbose dry-run
```

| Flag | Description |
|---|---|
| `--execute` | Actually run the scripts. Default is a non-executing dry-run. |
| `--verbose`, `-v` | Show detailed output per script. |

Supported events: `pre-install`, `post-install`, `pre-update`, `post-update`,
`pre-uninstall`, `post-uninstall`, `pre-compile`. Default: `post-install`.

During `apm update`, `pre-update` and then `pre-install` fire only after the
update is approved (yes or `--yes`), once each, before anything is applied; a
declined or refused run fires neither. An approved update fires `pre-update`,
`pre-install`, `post-install`, `post-update`, in that order. `apm install` is
unchanged: `pre-install` fires before dependencies are resolved.

Note: `apm lifecycle test` bypasses the project-script trust gate -- it is an
explicit developer inspection tool for their own repository.

Script output is written to `$APM_HOME/logs/scripts.log` (default
`~/.apm/logs/scripts.log`).

### `apm lifecycle trust`

Trust the project `apm.yml` `lifecycle:` block so its scripts run during
`apm install`, `apm update`, `apm uninstall`, and `apm compile`.

```bash
apm lifecycle trust
```

Trust is bound to the canonical `lifecycle:` subtree (SHA-256). Editing
other `apm.yml` keys does not revoke trust; editing `lifecycle:` does.

Trust records are stored at `$APM_HOME/scripts-trust.json` (default
`~/.apm/scripts-trust.json`). To audit or reset trust manually, edit or delete
that file.

### `apm lifecycle untrust`

Revoke trust for the `apm.yml` `lifecycle:` block. Project scripts will stop
running on the next install, update, uninstall, or compile.

```bash
apm lifecycle untrust
```

Both `trust` and `untrust` wait for another running APM command to finish.
Run from a lifecycle script, they fail at once with exit code `1` and change
nothing: the command running that script holds the lock until the script ends.
Run them again after it finishes.

## Environment variables

| Variable | Effect |
|---|---|
| `APM_NO_SCRIPTS=1` | Disable all lifecycle scripts for one invocation. Useful in CI and untrusted clone environments. |
| `APM_HOME` | Override the shared root for user `apm.yml`, global package metadata, configuration, lifecycle trust, and lifecycle logs. It does not redirect target deployment. See the [authoritative path contract](../../environment-variables/#apm_home-path-contract). |

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success. |
| `1` | Error (validation failures, unreadable script file, could not record trust, `trust` or `untrust` run from a running lifecycle script). |

## Security notes

- Project scripts are skipped until explicitly trusted (`apm lifecycle trust`).
- Org policy `executables.deny_all: true` suppresses all lifecycle scripts, as
  does an org policy outcome that would stop `apm install` or a policy that
  cannot be resolved.
- Set `APM_NO_SCRIPTS=1` for a per-run disable without touching policy.
- HTTP script URLs must use `https://`.
- Credential-pattern environment variables (TOKEN, SECRET, PAT, KEY, etc.) are
  blocked from HTTP header expansion unless listed in `allowedEnvVars`.

See [Lifecycle Scripts - Security](../../../enterprise/control-executables/#lifecycle-scripts)
and [Security model](../../../enterprise/security/) for the full security model.
