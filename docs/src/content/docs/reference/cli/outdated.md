---
title: apm outdated
description: Check locked dependencies for newer versions
sidebar:
  order: 8
---

Compare locked dependencies against their remotes. Read-only: does not modify `apm.yml`, the lockfile, `apm_modules/`, or deployed files. Legacy `apm.lock` files are read in place, without migration.

## Synopsis

```bash
apm outdated [OPTIONS]
```

## Description

`apm outdated` reads the lockfile and queries each authenticated upstream to
detect staleness. It does not report locally cached refs as current upstream
state:

- **Plain tag-pinned deps** (e.g. `v1.2.3` or `1.2.3`): semver compare against the latest matching remote tag. A stable pin compares against the latest stable tag, so pre-release tags such as `v2.0.0-beta.1` are skipped. A pre-release pin (e.g. `v1.0.0-rc.1`) compares against all tags in SemVer order, so `v1.0.0-rc.2` and `v1.0.0` are both newer. Patterned tags follow the same rule, and `--format json` reports the same comparison.
- **Patterned tag-pinned deps** (e.g. `my-pkg_v1.2.3`, `my-pkg--v1.2.3`, or `my-pkg-v1.2.3`): semver compare against the latest tag matching the package-specific pattern inferred from the locked ref. For virtual subdirectory packages (installed via `path:` in `apm.yml`), `{name}` is derived from the final path segment, so a dep with `path: packages/my-pkg` resolves tags like `my-pkg_v1.2.3`.
- **Full-SHA revision-pinned deps**: compare the pinned SHA against the commit behind the latest annotated semver tag. Branches and lightweight tags are ignored.
- **Branch-pinned deps** (e.g. `main`): compare the locked commit SHA against the remote branch tip.
- **Default-branch deps** (no ref): compare against `main`/`master` tip.
- **Marketplace deps**: compare the installed ref against the marketplace entry's current `source.ref`.
- **Registry deps** (experimental `registries` feature): `Current` is the locked version; `Latest` is the highest published parseable semver, including prereleases under existing registry ordering and build precedence. `Wanted` is the highest version satisfying the manifest constraint, using the same matching as `apm install`, so it is a pre-release only when the constraint names one on the same `major.minor.patch`. Constraints come from the root or installed packages' `apm.yml` files.

Common monorepo layouts are detected automatically for `outdated` reporting. Set an explicit marketplace `tag_pattern` when your producer uses a different layout than the built-in patterns.

Local dependencies and Artifactory-hosted deps are skipped.

[`apm update`](../update/) applies constraint-respecting updates, not outside-constraint releases.

## Options

| Option | Description |
|---|---|
| `-g, --global` | Check user-scope dependencies under `$APM_HOME` (default `~/.apm`) instead of the current project. |
| `-v, --verbose` | List up to 10 newer Git tags or matching registry versions within the constraint; lockfile-only registry rows list newer versions. |
| `-j, --parallel-checks N` | Max concurrent remote checks. Default `4`. `0` forces sequential. |
| `-f, --format [text\|json]` | Output format. Default `text`. `json` writes one versioned document to stdout; see [JSON output](#json-output). |

## Examples

Check project dependencies:

```bash
apm outdated
```

### Registry reporting

`Wanted` appears only when registry comparison rows exist. Mixed Git rows show
`-` in that column; Git-only columns remain unchanged. There is no package
filter.

Example rows with registry `corp` configured as the default:

| Package | Current | Wanted | Latest | Status | Source |
|---|---|---|---|---|---|
| org/pkg | 1.7.0 | 1.7.0 | 1.8.0 | outdated | registry: corp (outside constraint) |
| org/lockfile-only | 1.0.0 | - | 1.1.0 | outdated | registry: corp (lockfile) |
| acme/agent-skills | v1.2.0 | - | v1.4.1 | outdated | git tags |
| acme/deploy-helpers | stable | - | - | unknown | registry (pinned ref) |

The first row uses an exact `1.7.0` or `=1.7.0` constraint. `apm update`
keeps it at `1.7.0`. To select `1.8.0` explicitly with the same configured
registry:

```bash
apm install 'org/pkg#1.8.0'
```

Alternatively, edit the existing selector in `apm.yml`, preserving its registry
declaration, then run `apm install`.

### Other checks

Check user-scope dependencies installed under `$APM_HOME` (default `~/.apm`):

```bash
apm outdated --global
```

Full-SHA pins use the annotated-tag update rules described in [`apm update`](../update/).

An `oci://` dependency is pinned by its digest. It is compared only when its
`apm.yml` line carries a tag label (`oci://reg/repo:<tag>@sha256:...`): APM
asks the registry (one `HEAD`, mirrors first) which digest the tag names now
and reports `outdated` when it differs. A line without a tag is
`not-comparable`. Nothing is downloaded; a new digest is verified only when
you install it.

Show available tags for outdated packages:

```bash
apm outdated --verbose
```

### Monorepo subdirectory packages

Monorepo dependency installed via `path:`:

```yaml
# apm.yml
- git: https://github.com/org/monorepo.git
  path: packages/my-pkg
  ref: my-pkg_v1.0.0
```

`apm.lock.yaml` records the resolved commit SHA at lock time; the tag ref drives
`outdated` detection only and is not the integrity pin.

With a newer tag `my-pkg_v1.1.0` on the remote, `apm outdated` reports it as outdated.

Use 8 parallel checks for large dependency sets:

```bash
apm outdated -j 8
```

### Status values

| Status | Meaning |
|---|---|
| `up-to-date` | Locked ref matches the current state from the authoritative remote. |
| `outdated` | A newer tag, branch tip SHA, or published registry version is available, even outside the manifest constraint. |
| `origin-conflict` | A marketplace dep's alias now names a different catalog than the one `apm.lock.yaml` recorded (`source_url`). It is not compared against the new catalog; the error names both origins. |
| `unknown` | The remote cannot be queried or the ref cannot be resolved. Registry deps also remain unknown when no published version matches the constraint, even if `Latest` is available. Cached Git refs are not reported as current. |

Registry `Source` values:

| Source pattern | Meaning |
|---|---|
| `registry: NAME` | Registry check with a manifest constraint; no outside-constraint release identified. |
| `registry: NAME (outside constraint)` | Published `Latest` fails the manifest constraint; `Wanted` stays within it, or is `-` if no version matches. |
| `registry: NAME (lockfile)` | No known manifest constraint; compare against the highest published semver, with `Wanted` shown as `-`. |
| `registry (pinned ref)` | Literal non-semver selector (e.g. `main`, `stable`, `v1.4.2`); remains `unknown`, with no inferred upgrade. |
| `registry (no version selector)` | Manifest dep has no `#<version>` selector; `apm install` rejects it. |
| `registry (invalid manifest range)` | Manifest carries a malformed semver range (e.g. `^1.0` missing patch); `apm install` rejects it. |

## JSON output

`apm outdated --format json` writes exactly one JSON document to stdout for
every handled outcome, including an empty lockfile and handled failures.
Progress, notices and warnings go to stderr; the document contains no ANSI
escapes and only ASCII. It uses the same envelope as `apm list -f json`:

```json
{
  "schema_version": 1,
  "command": "outdated",
  "apm_version": "0.41.0",
  "ok": true,
  "data": {
    "scope": "project",
    "coverage": {"locked": 2, "compared": 1, "not_compared": 1, "complete": false},
    "summary": {"outdated": 1, "up-to-date": 0, "unknown": 0, "not-comparable": 0,
                "skipped": 1, "origin-conflict": 0, "access-denied": 0},
    "packages": [
      {
        "package": "acme/agent-skills",
        "lock_key": "acme/agent-skills",
        "status": "outdated",
        "basis": "tag",
        "current": "v1.2.0",
        "wanted": null,
        "latest": "v1.4.1",
        "locked": {"version": "1.2.0", "ref": "v1.2.0", "commit": "<40-hex sha>"},
        "source": "git tags",
        "outside_constraint": false,
        "replacement": false,
        "available_tags": [],
        "reason": null
      }
    ]
  }
}
```

| Field | Meaning |
|---|---|
| `data.scope` | `project`, or `user` with `--global`. One scope per document. |
| `package` / `lock_key` | The identity shown in the table, and the canonical `apm.lock.yaml` key. They differ for marketplace rows (`plugin@marketplace`). |
| `status` | A [status value](#status-values), or `skipped` for local and Artifactory dependencies, which are never compared. |
| `basis` | What `current`/`latest` compare: `tag`, `branch` (branch name vs tip SHA), `commit` (full-SHA pin vs annotated tag), `version` (registry semver), `marketplace`, `local` or `digest` (an `oci://` tag label vs its locked digest); `null` when unknown. |
| `current` / `wanted` / `latest` | The table cells; `null` where the table shows `-` or `(none)`. `wanted` is set only for registry rows. |
| `locked` | The exact lockfile pin: package `version`, `ref` and `commit` kept apart. |
| `coverage` | `compared` counts `up-to-date` and `outdated` rows; `complete` is `false` whenever any dependency is unknown, skipped, not comparable or failed. |
| `reason` | Why a row was skipped or failed (`local-source`, `artifactory-proxy`, or a sanitized error). |
| `errors` | Present when `ok` is `false`: a list of `code` and `message`. |

Every text value is reduced to printable ASCII; URL credentials, query strings
and absolute local paths are removed. A failure before any dependency is read
(no lockfile, unreadable `apm.yml`) is a document with `ok: false`, no `data`
and one `errors` entry such as `lockfile-not-found` or `manifest-invalid`.
Click usage errors (an unknown option) still print plain text to stderr with
exit code `2`, before a report can be built.

Report outdated dependencies and incomplete checks in CI without failing the job.
Tags can be moved or deleted by their publisher, so the result can change for the same
commit; report it rather than gate on it (see
[Gate pull requests](../../../enterprise/enforce-in-ci/#report-outdated-dependencies)):

```bash
apm outdated -f json > outdated.json || echo "apm outdated exited $?"
jq -r '(.data.packages // [])[] | select(.status == "outdated") | "outdated: \(.package) \(.current) -> \(.latest)"' outdated.json || true
jq -r 'select((.data.coverage.complete // false) | not) | "incomplete check"' outdated.json || true
```

## Exit codes

Exit codes are the same in text and JSON mode.

| Code | Condition |
|---|---|
| `0` | Check completed, including outdated, unknown or skipped dependencies. Use `coverage.complete` in JSON to detect partial checks. |
| `1` | No lockfile found in the selected scope, `apm.yml` could not be parsed, or a marketplace row failed closed (`origin-conflict` or `access-denied`). |
| `2` | Invalid command-line usage. |

## Related

- [`apm update`](../update/) -- re-resolve outdated deps and rewrite the lockfile after confirmation.
- [`apm view`](../view/) -- inspect a single package's metadata or available versions.
- [`apm audit`](../audit/) -- security scan over installed primitives, suitable for CI gating.
- [Registries guide](../../registries/) -- declare registries, publish flat archives, and consume registry-sourced deps.
