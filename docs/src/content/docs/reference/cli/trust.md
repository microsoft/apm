---
title: apm trust
description: Pin the keys and roots that may sign OCI (oci://) dependencies.
sidebar:
  order: 26
---

## Synopsis

```bash
apm trust add PATH_GLOB --evidence manifest|oms-payload (--key FILE | --root FILE --fingerprint SHA256)... [--signer-subject RFC4514]... [--scope user]
apm trust list
```

## Description

Pilot (#6989, APM client testing for cncf/toc#2377). An `oci://` dependency
installs only when a trust rule covers its `host[:port]/repository` and its
signature verifies against what the rule pins. A rule's path is a pattern:
`*` stays within one `/` segment, `**` crosses segments, and every other
character is literal. Rules live in user scope
(`$APM_HOME/oci.yml`); a project's `apm.yml` never adds one.

`apm trust add` prints exactly what it trusts. A `--root` is refused unless its
DER SHA-256 equals the `--fingerprint` you give, so a swapped file is never
trusted. Adding a rule for an existing pattern replaces it.

| Evidence | What is verified | When |
|---|---|---|
| `manifest` | a signature over the manifest digest: cosign simple signing or a keyed sigstore bundle with a pinned `--key`, or a Notation JWS chained to a pinned `--root` | before the config or layer is downloaded |
| `oms-payload` | the OpenSSF Model Signing bundle inside the payload, chained to a pinned `--root` | after download, in memory, before anything is written |

`oms-payload` is the weaker profile: the payload must be downloaded and
decompressed before its signature can be checked. `add` warns about it.

## Options

| Flag | Description |
|---|---|
| `--evidence manifest\|oms-payload` | Which signature the rule requires. Required. |
| `--key FILE` | PEM public key of a signer. Repeatable. |
| `--root FILE` | Root CA certificate (PEM or DER). Repeatable; each needs a `--fingerprint`. |
| `--fingerprint SHA256` | Expected SHA-256 of each `--root`, in the same order. |
| `--signer-subject RFC4514` | Accept only these leaf certificate subjects. Repeatable. |
| `--scope user` | Where the rule is stored (default and only value today). |

## Example

```bash
apm trust add 'nvcr.io/nvidia/skills/*' --evidence oms-payload \
  --root nv-agent-root-cert.pem \
  --fingerprint sha256:6f1bb875b77aea3fc878a7a3237497235c53657601375c0ef4bdcde69e843782
apm install   # apm.yml: - oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@sha256:00a7cce1...
```

See [`apm install --override`](../install/) for waiving a withdrawn status.
