# Agent skills from OCI registries: the APM pilot kit

This kit installs one agent skill from an OCI registry, by digest, into two
coding agents (GitHub Copilot and Claude Code). The skill's signature is
checked before anything reaches your project. It is APM's part of the pilot
proposed in the CNCF TOC thread "Agent Artifacts the Cloud Native Way"
([cncf/toc#2377](https://github.com/cncf/toc/issues/2377)): one skill, two
registries, two agents, and five checks that compare clients by a
machine-readable outcome code.

This is a draft. Where it will be hosted is for the CNCF group to decide.
It is not an official CNCF or Microsoft project.

## What you need

- APM, unreleased. It is built from microsoft/apm PR #6991 until it ships
  after the 1.0 release. You need Python 3.11 or later:

  ```
  pip install "git+https://github.com/microsoft/apm@danielmeppiel-oci-registries-agent-packaging"
  ```

- GitHub Copilot (VS Code or the Copilot CLI), Claude Code, or both.

## Quickstart: four commands

**1. Get the kit.**

```
git clone <this repository> pilot-kit && cd pilot-kit
```

**2. Decide whom you trust.** You do this once, for your user account, and
never inside a project. This command trusts NVIDIA's signing root for skills
published under `nvcr.io/nvidia/skills/`:

```
apm trust add 'nvcr.io/nvidia/skills/*' --evidence oms-payload \
  --root trust/nv-agent-root-cert.pem \
  --fingerprint sha256:6f1bb875b77aea3fc878a7a3237497235c53657601375c0ef4bdcde69e843782 \
  --scope user
```

It prints exactly what it now trusts:

```
[*] Added trust for nvcr.io/nvidia/skills/* (oms-payload evidence) in ~/.apm/oci.yml
    root  sha256:6f1bb875...37823  CN=NVIDIA Agent Capabilities CA,O=NVIDIA Corporation,C=US
[!] oms-payload checks a signature that travels inside the payload: ...
```

APM refuses the certificate file unless it hashes to the fingerprint you
typed. `trust/README.md` shows how to compare the fingerprint with NVIDIA's
own copy. To see your trust rules later, run `apm trust list`.

**3. Install exactly what the lockfile pins.**

```
apm install --frozen
```

```
[>] Installing dependencies from apm.yml...
[i] Targets: claude, copilot  (source: apm.yml)
  [+] nvidia/skills/openfold3-nim #sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
  |-- Skill integrated -> .agents/skills/, .claude/skills/
[*] Installed 1 APM dependency in 0.8s.
```

`apm.yml` names the skill by digest. The tag `0.1.0` is only a readable
label, and `--frozen` never reads it. The skill lands in
`.agents/skills/openfold3-nim/` (Copilot) and `.claude/skills/openfold3-nim/`
(Claude Code).

**4. Open your agent in this folder** (`claude`, or VS Code with Copilot),
and ask: *"Which skill do you have for OpenFold3 structure prediction?"*

## What to look at: `.apm-local/oci-outcomes.json`

Every `apm install` writes one JSON document that a script can read, with
one object per OCI dependency. Here is the document from step 3:

```json
{
  "dependencies": [
    {
      "decision": "allow",
      "detail": "openssf-model-signing: 11 files signed by CN=NVIDIA Agent Skills Signing 001,O=NVIDIA Corporation,C=US",
      "digest": "sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81",
      "outcome": "ok",
      "override": null,
      "pilot_code": "unknown",
      "ref": "oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81",
      "status": { "problem": "unavailable", "result": "unknown" }
    }
  ]
}
```

| Field | What it tells you |
|---|---|
| `pilot_code` | The pilot's shared vocabulary: `withdrawn`, `unknown`, `missing-evidence`, `override-recorded`, or `null` when none applies. Compare clients on this field. |
| `decision` | `allow` or `block`. A blocked install writes nothing: not to `apm_modules/`, not to any agent folder, and not to `apm.yml` or the lockfile. |
| `outcome` | APM's own, finer code, for example `ok`, `digest-mismatch`, `signer-untrusted` or `insecure-transport`. |
| `status.result`, `status.problem` | What the withdrawal status says (`active`, `deprecated`, `withdrawn` or `unknown`), and why it could not be taken at face value: `unavailable`, `offline`, `stale`, `rollback`, `conflict`, `bad-signature`, `unauthorized-authority` or `policy-rejected-endpoint`. |
| `override` | Filled in only when someone waived a `withdrawn` or `unknown` for one digest: who, when, which digest and why. |

Exit codes: `0` means every dependency was allowed, `1` means at least one
was blocked, and `2` means the input or configuration is invalid.

Here `pilot_code` is `unknown` because NGC publishes no withdrawal status for
this skill yet. With the default policy (`on_unknown: warn`) that warns but
does not block.

## About the NGC leg: the weaker, content-only profile

NGC does not yet publish a manifest signature or a referrer signature for
its skills. So the quickstart trusts `--evidence oms-payload`: the
OpenSSF Model Signing bundle that NVIDIA ships *inside* the payload. APM can
only check that signature after it downloads and decompresses the layer. It
does so in memory, before anything is written. That is weaker than a
manifest signature, which APM checks before it fetches any content.

When NGC publishes a manifest key or a referrer signature, switch the rule to
`--evidence manifest`. The blocking checks below already use manifest
signatures, made by the real cosign and Notation CLIs.

## The pilot checks, in CI

`.github/workflows/pilot.yml` runs two kinds of legs:

- **blocking**: a local registry (distribution `registry:3`) is seeded with a
  small APS skill, `skill/pilot-hello`. It is signed by the real cosign and
  notation CLIs, and there are fixtures for unsigned, withdrawn, stale, and
  copied-without-referrers (`oras cp` without `-r`). The five pilot checks
  run for each agent and are judged only on `pilot_code`, `decision`,
  `status.problem` and the exit code. Each agent also gets a **file check**:
  is `SKILL.md` in that agent's skills folder? That is a file check, not a
  test that the agent loads the skill.
- **ngc-live**: the quickstart against live nvcr.io. It never blocks, because
  it depends on a third-party registry.

Each leg uploads one JSON file per cell (`pilot-apm-<agent>` artifacts), so
another client's results can be compared cell by cell. `CHECKS.md` maps each
pilot check to its cell and its expected codes.

Run the blocking legs on your machine with docker, python3, jq, openssl and
curl installed and APM on your PATH:

```
scripts/run-local.sh
```

## Files

| Path | What it is |
|---|---|
| `apm.yml`, `apm.lock.yaml` | The quickstart project: the NGC openfold3-nim skill pinned by digest, for Copilot and Claude Code. The lockfile was written by the real APM CLI against live nvcr.io. |
| `trust/` | NVIDIA's public root certificate and how to check it. |
| `skill/pilot-hello/` | The sample skill the blocking checks build, sign and install. |
| `scripts/` | `install-tools.sh` (pinned oras, cosign, notation, checksum-verified), `seed.sh`, `checks.sh`, `ngc-live.sh`, `status_record.sh`, `run-local.sh`. |
| `CHECKS.md` | The five pilot checks: cell, expected `pilot_code`, APM detail. |

The status record format the checks use (`scripts/status_record.sh`) is APM's
provisional test format. It is offered to the CNCF group as input, not as a
standard.
