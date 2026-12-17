# CLI-made signature fixtures (#6989 step 4b)

Real signatures made by the cosign and notation CLIs, not hand-built envelopes.
They pin `verify_manifest_evidence` to what the tools actually push.
`tests/unit/deps/oci/test_trust_manifest.py` loads each directory as an OCI image
layout and serves it as an in-memory registry. Nothing here touches the network.

Every directory holds the same subject, an `application/vnd.agentpackage.skill.v1`
artifact with one `skill.tar.gz` layer:

    sha256:fbe717a3b7b6e9198fa4480e91c9c3e0c5bb21927f6bc2aca96a372bfa76e973

| Directory | Signed with | Envelope | How it is found |
|---|---|---|---|
| `cosign-simplesigning/` | cosign v2.6.6, key `cosign.pub` | simple signing payload + `dev.cosignproject.cosign/signature` | legacy tag `sha256-<hex>.sig` |
| `cosign-bundle/` | cosign v3.1.7, key `cosign.pub` | sigstore bundle v0.3 with an in-toto DSSE envelope, no tlog entry | OCI 1.1 referrer (`subject`) |
| `notation-jws/` | notation v1.3.2, test CA `notation-test-root.crt` | Notary Project JWS (`notary.x509`, ES384, x5c leaf + root) | OCI 1.1 referrer (`subject`), artifact type only in `config.mediaType` |

`cosign.pub` is the ECDSA P-256 public key. Its private key was deleted after signing.
`notation-test-root.crt` is a throwaway EC P-384 root ("APM Test Root CA") valid
for 10 years from 2026-12-17. Its private key was deleted too. The leaf
("APM Test Signer", digitalSignature + codeSigning) ships in the JWS `x5c`.

## Tools

| Tool | Version | Source (sha256 checked against the release checksums) |
|---|---|---|
| cosign | v2.6.6 | github.com/sigstore/cosign release `cosign-linux-amd64` |
| cosign | v3.1.7 | github.com/sigstore/cosign release `cosign-linux-amd64` |
| notation | v1.3.2 | `notation_1.3.2_linux_amd64.tar.gz` (e1a0f060...dfe5) |
| oras | v1.5.0 | `oras_1.5.0_linux_amd64.tar.gz` (a3f9600e...6bb6) |
| registry | distribution 3.1.4 | `registry:3@sha256:5899cc96578f6bebce9d7cf8a910ced5f15b42ca5914544d2552ba8e89cfb92a` |
| openssl | 3.0.13 | test CA only |

## Regenerate

    docker run -d --name apm-oci-reg --network host registry:3
    TOOLS=/path/to/binaries ./generate.sh   # writes ./out
    cp -r out/* tests/fixtures/oci/trust/cli/

`generate.sh` holds the exact commands:

- `oras push` puts the artifact in three repositories.
- `cosign sign --key --tlog-upload=false` makes the simple-signing signature (v2) and the bundle (v3, `--new-bundle-format`).
- `notation sign --signature-format jws` signs with a local key from `signingkeys.json`.
- `oras cp -r --to-oci-layout` exports each repository.

Signatures and keys are random, so a rerun produces new bytes. Update the
fingerprints in the tests from the new `cosign.pub` and `notation-test-root.crt`.

Registry 3.1.4 has no referrers API. cosign and notation fall back to the
referrers tag schema there, and `oras cp -r` exports the referrer manifests.
