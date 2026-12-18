---
title: Install from OCI registries
description: Install skills and plugins from an OCI registry by digest, verify their signatures before anything is written, and replay them from a mirror.
---

Use this page when your organisation already distributes artifacts through an
OCI registry (ACR, ECR, GAR, GHCR, Artifactory, Harbor, Quay, Zot or NGC) and
you want agent skills and plugins to come from there too. APM reads Agent
Package Specification artifacts (`application/vnd.agentpackage.skill.v1` and
`.plugin.v1`). It installs them into every agent your project targets and pins
each one by digest in `apm.lock.yaml`.

APM only reads from registries. Publish with [ORAS](https://oras.land) or your
registry's own tools.

## Trust a publisher, once

APM installs nothing from OCI unless a trust rule covers the repository. Rules
live in your user policy, never in the project, so a cloned repository cannot
trust a new key by itself. In a rule's path, `*` stays within one `/` segment
and `**` crosses segments:

```bash frame="terminal"
apm trust add "registry.example.com/team/*" --evidence manifest --key publisher-cosign.pub --scope user
apm trust list
```

`--evidence manifest` (the default) requires a cosign or Notation signature
over the artifact's manifest. APM checks it before downloading any content.

Some publishers sign only the files inside the payload; NVIDIA's NGC skills,
for example, carry an OpenSSF Model Signing signature. To accept that weaker,
content-only evidence for one registry path, pin the publisher's root by
fingerprint:

```bash frame="terminal"
apm trust add "nvcr.io/nvidia/skills/*" --evidence oms-payload \
  --root nv-agent-root-cert.pem --fingerprint sha256:6f1bb875b77aea3fc878a7a3237497235c53657601375c0ef4bdcde69e843782
```

APM prints what that rule does and does not authenticate. The ledger records
every install made under it.

Your organization can also pin publishers for everyone in the `oci:` block of
its apm-policy. Those rules apply alongside yours and are checked first. The
org can also forbid content-only evidence or overrides; see
[oci policy](../../reference/policy-schema/#oci).

## Add a dependency

Write the reference with its digest. The tag is only a readable label:

```yaml
dependencies:
  apm:
    - oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
```

A reference without `@sha256:` is refused. Get the digest with
`oras resolve <ref>` or from your registry's UI. Write it as a plain string:
a `git:` field holding `oci://` is refused. One registry and repository
(`:443` is the same as no port) may appear with one digest only; two digests
exit `2`.

```bash frame="terminal"
apm install
```

If the signature is missing, a byte is wrong, or the signer is not trusted,
the install stops and nothing is written.

A skill lands in a folder named after its package id (the `name` in its
`SKILL.md`), for example `.agents/skills/openfold3-nim/` and
`.claude/skills/openfold3-nim/`, whatever the repository is called.

## Private registries

APM pulls anonymously first. When the registry asks for credentials, APM uses
your Docker login: `docker login <registry>` or a credential helper configured
in `~/.docker/config.json` (`DOCKER_CONFIG` is honoured). Each registry is
looked up once per install, and a mirror uses its own login. A login goes only
to its own registry: never to a download host the registry redirects to, nor to
a token service that such a host names. A missing or refused login fails with
`auth-required`.

## Replay in CI, and use a mirror

`apm install --frozen` fetches each OCI dependency by its locked digest and
never reads the tag. Verified bytes are cached by digest (see
[`apm cache`](../../reference/cli/cache/)), so a repeat install downloads
nothing, and `apm install --frozen --offline` replays from the cache with no
network request: the signature is verified again and status reads `unknown`
(`offline`). To pull through an internal mirror, add it to
`$APM_HOME/oci.yml`; the project and its lockfile do not change:

```yaml
mirrors:
  nvcr.io: [https://mirror.example.com]
fallback_to_origin: false
```

APM looks for the signature again at the mirror. A copy that lost its
signature (for example, `oras cp` without `-r`) is refused.

## Withdrawn versions

When a status source is configured, a digest reported as withdrawn is
refused, even when pinned and under `--frozen`. Status is checked on every
install. The source is configured under `status:` in `oci.yml`:

```yaml
status:
  on_unknown: warn                  # or: block
  operator_keys: [sha256:...]       # SPKI fingerprints of keys in oci-trust/keys/
  publisher_keys: [sha256:...]      # a publisher may withdraw, never clear
  sources:
    - match: "nvcr.io/nvidia/**"    # * stays in one segment, ** crosses /
      url: "https://status.example.com/v1/{digest}"
  records_dir: status-records       # optional local mirror, used when no source matches
```

APM fetches the URL without credentials, over HTTPS (plain HTTP only on
loopback). A source URL that breaks this rule blocks the install; no override
lifts it. A record that is rolled back, conflicting, badly signed, or signed
by an authority not entitled to its state blocks with `status-invalid`; no
override lifts that either. When no current record can be had (the source is
down, or the record is past its signed expiry), APM reports `unknown`, never
clear, and `on_unknown: warn | block` decides what happens next.

A withdrawal also follows the content: under an `oms-payload` trust rule, a
withdrawn payload layer digest is refused under any manifest, repository or
tag that carries it. APM does not consult OCSP during install yet, so it makes
no claim about certificate revocation.

APM remembers a withdrawal once its signature verifies, even when that install
is refused, so a later outage or a replayed older "clear" record cannot hide
it. Other status is remembered only by an install that succeeds. A remembered
withdrawal is cleared by a newer record signed by an operator key. If one was
recorded by mistake and no such record is coming, delete its file, then
install again (for a payload withdrawal, hash
`payload/any-repository@sha256:<layer digest>` instead):

```bash frame="terminal"
printf '%s' 'nvcr.io/nvidia/skills/openfold3-nim@sha256:...' | shasum -a 256
rm "$APM_HOME/oci-status/<that hash>.json"   # APM_HOME defaults to ~/.apm
```

A corrupted or partial status file reads as absent, never as clear: the
remembered withdrawal is lost until the next fresh record from the source.

`$APM_HOME/oci-trust-cache/oci-trust-cache.json` only speeds up signature
checks; deleting it is always safe.

To reproduce an incident with a withdrawn version, override that one digest:

```bash frame="terminal"
apm install --override withdrawn --digest sha256:... --reason "reproduce run 42"
```

APM records who, when, which digest and why in
`.apm-local/audit-receipts.jsonl`, before installing; if that write fails,
nothing is installed. `apm audit` lists these receipts. The override never goes
into `apm.yml` or the lockfile.

## Outcome codes

A refused install writes nothing to the project. Each refused OCI dependency
is named on its `[x]` line with a stable token, for scripts and CI:

```text
outcome=withdrawn digest=sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
```

For the full report, refused or not, ask for it with `-o`:
`apm install -o oci-report.json`. A successful install also keeps it in
`.apm-local/oci-outcomes.json`. One entry per OCI dependency:

```json
{"dependencies": [{"ref": "oci://...", "digest": "sha256:...", "outcome": "ok",
  "pilot_code": "unknown", "decision": "allow",
  "status": {"result": "unknown", "problem": "unavailable"},
  "override": null, "detail": "..."}]}
```

`apm install --verbose` also prints each entry as one `oci-outcome` line. The
`pilot_code` uses the vocabulary of the CNCF pilot proposed in
[cncf/toc#2377](https://github.com/cncf/toc/issues/2377): `withdrawn`,
`unknown`, `missing-evidence` or `override-recorded`. `apm install` exits `0`
when everything is allowed, `1` when anything is blocked, and `2` on invalid
input.
