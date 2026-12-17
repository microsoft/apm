# NGC openfold3-nim skill payload (positive control for OMS verification)

`layer.tar.gz` is the unmodified payload layer of the public OCI artifact

    nvcr.io/nvidia/skills/openfold3-nim:0.1.0
    manifest  sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
    layer     sha256:d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402

pulled anonymously from NVIDIA NGC on 17 Dec 2026. The file's sha256 must stay
equal to the layer digest above; any edit breaks the test on purpose.

Origin and licence: the files come from https://github.com/NVIDIA/skills
(revision cf5224d142509fe6dd435c0581fee216758c21f3), Copyright NVIDIA
Corporation, licensed under Apache-2.0 (code) and CC-BY-4.0 (documentation),
as declared in the repository (`LICENSE-APACHE`, `LICENSE-CC-BY-4.0`) and in the
skill's `SKILL.md` front matter (`license: Apache-2.0 AND CC-BY-4.0`). They are
redistributed here unmodified, as a test fixture, with this attribution.

`payload/skill.oms.sig` inside the layer is NVIDIA's OpenSSF Model Signing
bundle. Its chain ends at "NVIDIA Agent Capabilities CA", whose DER sha256 is
`sha256:6f1bb875b77aea3fc878a7a3237497235c53657601375c0ef4bdcde69e843782`
(the same certificate as `nv-agent-root-cert.pem` in NVIDIA/skills). The signer
leaf is valid from 2026-04-01 to 2028-04-22; tests pin the validation time.
