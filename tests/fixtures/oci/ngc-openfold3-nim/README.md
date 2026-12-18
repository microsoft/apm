# NGC openfold3-nim skill artifact (positive control)

Unmodified bytes of a real Agent Package Spec skill artifact, used as the
positive control for `tests/unit/deps/oci/test_profile.py`.

- Source: `oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0`, pulled anonymously
  from NVIDIA NGC on 2026-12-17.
- Manifest digest: `sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81`
- `manifest.json`: the manifest bytes (digest above).
- `config.json`: config blob `sha256:08ff535e70168f04b6f5aa081dabd9be6f756c397c225806b5a9d82eaae28f06`.
- `payload.tar.gz`: content layer `sha256:d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402`.
- Upstream: https://github.com/NVIDIA/skills (revision
  `cf5224d142509fe6dd435c0581fee216758c21f3`, per the manifest annotations).

## Licence

Published by NVIDIA Corporation. The skill declares
`license: Apache-2.0 AND CC-BY-4.0` in its `SKILL.md` frontmatter and
`skill-card.md`; the NVIDIA/skills repository is dual-licensed under
Apache-2.0 (code, `LICENSE-APACHE`) and CC-BY-4.0 (documentation and skills,
`LICENSE-CC-BY-4.0`). Both licences permit redistribution with attribution.
Attribution: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. The blobs are
redistributed unchanged so their digests still verify; no modifications were
made. Licence texts: https://www.apache.org/licenses/LICENSE-2.0 and
https://creativecommons.org/licenses/by/4.0/.

`payload-repacked.tar.gz` is a test derivative, not an NGC blob: the same
uncompressed tar as `payload.tar.gz`, re-gzipped (level 1, mtime 0). Its
files and their OMS signature are unchanged; only the layer digest differs.
It backs the re-pack case of `../../spec-conformance/oci/rewrap-cases.json`.
