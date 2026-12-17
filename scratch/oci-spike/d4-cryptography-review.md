# D6: supply-chain review of PyCA `cryptography` for APM's OCI signature checks (decision D4)

Author: [OCI] Expert, Package Managers and APM Install. 17 Dec 2026, 23:05 CET.
Repo state: microsoft/apm main at db36bd5b (read only). Sources: PyPI JSON API (pypi.org),
OSV API (api.osv.dev), pyca/cryptography CHANGELOG.rst (GitHub), APM workflows/spec files,
and a local probe (files/d6_crypto_probe.py). Inferences are marked [inference].

## 0. Verdict (answer first)

**ADOPT, with five conditions.** Add `cryptography>=51.0.1,<52` as a runtime dependency
behind a platform marker that leaves out macOS x86_64. Import it only on the oci:// path.

1. **It works on the real artifact.** The probe verified NVIDIA's 3-certificate chain to the
   pinned root, the ECDSA P-384 DSSE signature, and a live OCSP response (delegated responder
   plus response signature), all with the public API and no shell-out. Two negatives held: a
   wrong root is rejected, and a one-byte flip gives InvalidSignature.
2. **It is the lowest-risk crypto option for Python.** PyCA maintains it; the publisher is
   cryptography-dev@python.org, and the top contributors are alex (4883 commits) and
   reaperhulk (4001). It ships a release every 1 to 2 months with a static OpenSSL refresh.
   Its abi3 wheels cover 4 of APM's 5 binary targets with one wheel per platform.
3. **The cost is bounded and paid only by OCI users.** About +10 MB uncompressed in the onedir
   binary (about +3.5 MB compressed) and about 60 ms to import when warm. Each install adds
   ~3 ms for ECDSA, ~8-36 ms for the chain and ~5 ms for OCSP verification. Nothing changes
   for non-OCI installs or for `apm --help` / `apm --version`.

**Blocking finding.** cryptography stopped publishing macOS x86_64 wheels in 49.0.0
(CHANGELOG 49.0.0: "Support for x86_64 macOS has been removed. We now only publish arm64
wheels for macOS"). APM ships `apm-darwin-x86_64` (build-release.yml:451-457,
`runs-on: macos-15-intel`). The verifier CVEs fixed in 49.0.0 (section 2) rule out pinning
48.x. Recommendation: use a platform marker; on Intel macOS, OCI signature verification fails
closed with `missing-evidence` (section 7, condition C1).

## 1. Version to pin

| item | value |
|---|---|
| Pin | `cryptography>=51.0.1,<52` in pyproject; exact `51.0.1` in uv.lock |
| Why 51.0.1 | Latest release (2026-12-04 on PyPI; changelog dated 2026-12-03). Wheels built with OpenSSL 4.1.1 (51.0.0 entry). 51.0.1 only fixes two Fernet regressions from 51.0.0. |
| Security floor | `>=50.0.0`: X.509 verification APIs became "stable and subject to our API stability policy" (50.0.0). This also includes every verifier CVE fix (49.0.0) and the PKCS#7 Bleichenbacher fix (50.0.0). |
| API floor (functional only) | 45.0: `PolicyBuilder.extension_policies` / `ExtensionPolicy`, which we need because the NVIDIA leaf has no SAN and no EKU. Client verifier and `this_update_utc` came in 43.0, `x509.verification` in 42.0, OCSP builder/parse long before that. |
| Upper bound | `<52`. Major versions carry BACKWARDS INCOMPATIBLE notes (49.0.0 removed macOS x86_64, 32-bit Windows and several type aliases). Each major bump gets a deliberate review. |
| Release cadence | 46.0.x to 51.0.1 is 14 releases between Oct 2025 and Dec 2026. Majors: 47 (Apr), 48 (May), 49 (Jun), 50 (Jul), 51 (Dec). Patch releases mostly refresh the bundled OpenSSL. |
| Maintainer | Python Cryptographic Authority (PyCA). Licence `Apache-2.0 OR BSD-3-Clause`. 7884 stars; Dependabot and pyca-boringbot run in the repo. |

## 2. CVE and advisory history (OSV, PyPI ecosystem; 42 records incl. PYSEC duplicates)

Last 3 years, deduplicated:

| published | id | fixed in | relevance to APM's use |
|---|---|---|---|
| 2026-08-03 | GHSA-jwv3-5hgf-82ww / CVE-2026-69249: duplicate self-signed intermediates cause exponential path building | 49.0.0 | **HIGH.** The intermediates come from the untrusted OMS bundle. Fixed in the pin. Also cap bundle certs at 3 (C4). |
| 2026-08-03 | GHSA-m2h6-j472-rp4c / CVE-2026-69248: wildcard DNS names escape permittedSubtrees | 49.0.0 | low: APM verifies no DNS names. Fixed in the pin. |
| 2026-08-03 | GHSA-g6cj-pr64-35w5 / CVE-2026-69247: PKCS#7 EnvelopedData Bleichenbacher oracle | 50.0.0 | none (no decryption). Fixed. |
| 2026-06-15 | GHSA-537c-gmf6-5ccf: vulnerable OpenSSL in wheels | 48.0.1 | wheel-bundled OpenSSL. Fixed. |
| 2026-04-08 | GHSA-p423-j2cm-9vmq / CVE-2026-39892: buffer overflow with non-contiguous buffers | 46.0.7 | low. Fixed. |
| 2026-03-27 | GHSA-m959-cc7f-wv43 / CVE-2026-34073: incomplete DNS name-constraint enforcement | 46.0.6 | low. Fixed. |
| 2026-02-10 | GHSA-r6ph-v2qm-q3c2 / CVE-2026-26007: missing subgroup validation, SECT curves | 46.0.5 | none (P-256/P-384 only). Fixed. |
| 2025-02-11 | GHSA-79v4-65xg-pq4g / CVE-2024-12797: vulnerable OpenSSL in wheels | 44.0.1 | fixed |
| 2024-09-03 | GHSA-h4gh-qq45-vh27: vulnerable OpenSSL in wheels | 43.0.1 | fixed |
| 2024-02 | CVE-2024-26130, CVE-2023-50782, CVE-2024-0727 (PKCS#12/RSA) | 42.0.x | none / fixed |

Pattern: about a third of the advisories are "vulnerable OpenSSL included in wheels", fixed
by a wheel rebuild. That is the main recurring cost of bundling OpenSSL statically (C3).
The two most relevant (path building, name constraints) are in the exact module we would
use, and are fixed in the pin.

## 3. Wheels for APM's ship targets

Ship targets (build-release.yml): linux x86_64 (ubuntu-24.04, :152-157), linux arm64
(ubuntu-24.04-arm, :350-355), windows x86_64 (windows-latest, :366-371), darwin x86_64
(macos-15-intel, :451-457), darwin arm64 (macos-latest, :653-655). Binary Python 3.12
(`PYTHON_VERSION: '3.12'`, :4). pyproject `requires-python >=3.11`.

| target | 51.0.1 wheel (cp311-abi3, covers 3.11+) | size | notes |
|---|---|---|---|
| linux x86_64 | manylinux_2_17 / 2_28 / 2_34 x86_64 | 4.88-4.92 MB | glibc floor: see C2 |
| linux arm64 | manylinux_2_17 / 2_28 / 2_34 aarch64 | 4.87 MB | same |
| windows x86_64 | win_amd64 | 3.97 MB | |
| darwin arm64 | macosx_11_0_arm64 | 4.03 MB | |
| **darwin x86_64** | **NONE** (universal2 dropped in 49.0.0; last in 48.0.1) | - | **blocking**: pip/uv would build from source (Rust >=1.85 + OpenSSL >=3 headers) |
| musl (not shipped) | musllinux_1_2 x86_64/aarch64 | 5.0-5.2 MB | |

- **abi3:** one cp311-abi3 wheel serves CPython 3.11 to 3.14. 51.x adds cp315-abi3.abi3t
  for 3.15 and free-threaded builds, so the pin survives a later Python bump.
- **Bundled OpenSSL:** statically linked into `_rust.abi3.so`. The local 49.0.0 wheel links
  only libiconv and libSystem (otool), and its runtime reports "OpenSSL 4.0.1 9 Jun 2026".
  51.x wheels use OpenSSL 4.1.1. Updates arrive only through new cryptography releases.
- **Interaction with APM's Linux binary:** build/apm.spec:358-379 strips `libssl.so.3` and
  `libcrypto.so.3` from the bundle (#462, #1534). Static linking means cryptography is
  unaffected, and its OpenSSL is not exposed to git subprocesses through LD_LIBRARY_PATH.
- **Glibc floor:** build-release.yml:177-184 sets `APM_MAX_GLIBC=2.28`, and
  scripts/build-binary.sh:100-125 rejects any bundled ELF needing newer glibc symbols.
  `uv sync` on ubuntu-24.04 (glibc 2.39) will pick the manylinux_2_34 wheel. [inference]
  That wheel may need GLIBC_2.3x symbols and fail the existing check (C2).
- **Users installing via pip (`apm-cli` on PyPI):** with no marker, every Intel-Mac
  `pip install apm-cli` would try to build cryptography from source and fail without Rust.
  That is a regression for all Intel-Mac pip users, including those who never use OCI. The
  marker in C1 avoids it.

## 4. Transitive dependencies and uv.lock delta

| package | version (latest) | why | licence | wheels |
|---|---|---|---|---|
| cryptography | 51.0.1 | direct | Apache-2.0 OR BSD-3-Clause | 64 files in the release |
| cffi | 2.1.1 (`cffi>=2.0.0`; `>=2.1.1` only on Python 3.15) | **runtime**, not just build. The probe failed to import `cryptography.x509` without `_cffi_backend` ("ModuleNotFoundError: No module named '_cffi_backend'", certificate_transparency.py:8). Required on every non-PyPy platform. | MIT-0 | 99 wheels incl. macOS x86_64 + arm64 |
| pycparser | 3.12 (`pycparser; implementation_name != "PyPy"`) | required by cffi (pure Python, py3-none-any). Our API surface did not load `cffi` (the Python package), only `_cffi_backend` ("cffi loaded by our surface: False"). [inference] pycparser is never imported at runtime but still ships. | BSD-3-Clause | 1 universal wheel |

- **Already in the tree?** No. `uv.lock` has 105 packages and 0 entries named cryptography,
  cffi, pycparser, pyopenssl or sigstore. Nothing in APM pulls them in transitively today.
- **uv.lock delta:** +3 packages (cryptography, cffi, pycparser), all from
  `https://pypi.org/simple` with files on files.pythonhosted.org, so
  scripts/check_uv_lock_sources.py stays green.
- **NOT RUN:** I tried `UV_NO_CONFIG=1 UV_INDEX_URL=https://pypi.org/simple uv lock` in a
  mktemp copy of pyproject+uv.lock (the real uv.lock untouched). It failed here:
  files.pythonhosted.org refuses connections from this host ("Socket is not connected"),
  while pypi.org answers 200. The delta above comes from the PyPI JSON `requires_dist` of
  each package. Run the real lock in the implementation PR's CI, or on a host with access:
  `UV_NO_CONFIG=1 uv lock && python3 scripts/check_uv_lock_sources.py`.

## 5. Licence

`Apache-2.0 OR BSD-3-Clause` (cryptography), `MIT-0` (cffi), `BSD-3-Clause` (pycparser).
All permissive and compatible with APM's MIT licence. Under the BSD option no NOTICE
propagation is required [inference]. Add the three to NOTICE / LICENSING.md, since the
repo's notice-drift workflow (`.github/workflows/notice-drift.yml`) will expect it
[inference: verify its rule].

## 6. API surface APM needs (all exercised in the probe, d6_crypto_probe.py)

| need | API | min version | probe result (cryptography 49.0.0, CPython 3.14.3 arm64) |
|---|---|---|---|
| X.509 path to the pinned root, leaf without SAN/EKU | `x509.verification.PolicyBuilder().store(Store([root])).extension_policies(ca_policy=ExtensionPolicy.webpki_defaults_ca(), ee_policy=...).build_client_verifier().verify(leaf, [ica])` | 45.0 (stable since 50.0) | OK, chain of 3 to "NVIDIA Agent Capabilities CA", 8-36 ms. Wrong root: `VerificationError ... candidates exhausted`. |
| ECDSA P-384/SHA-384 (OMS DSSE) | `leaf.public_key().verify(sig, pae, ec.ECDSA(hashes.SHA384()))` | any | OK 2.8-3.7 ms. 1 flipped byte: InvalidSignature. |
| ECDSA P-256/SHA-256 (status, manifest keys) | same with SECP256R1 | any | OK |
| OCSP request + response | `ocsp.OCSPRequestBuilder().add_certificate(leaf, ica, SHA1())`, `ocsp.load_der_ocsp_response`, `this_update_utc`/`next_update_utc` | 43.0 for `*_utc` | 1 POST to http://ocsp.ndis.nvidia.com: SUCCESSFUL, cert GOOD, this 2026-12-17T21:53Z, next 2026-12-18T21:53Z, 620 ms network |
| OCSP response authenticity | the library parses but does NOT verify the response signature. APM must check: `rc.verify_directly_issued_by(ica)`, EKU OCSP_SIGNING, `rc.public_key().verify(resp.signature, resp.tbs_response_bytes, ...)` | 40.0 | OK, delegated responder "NVIDIA OCSP Resp L2 Ext NVCARPS ICA01 Prod", 4.8 ms |

Probe caveat: it ran PyPI's 49.0.0 wheel (already installed for Homebrew Python 3.14),
because 51.0.1 cannot be downloaded from this host (files.pythonhosted.org blocked). The
API is unchanged between 49 and 51 for these calls. The changelog shows only additions and
the 50.0 "stable" marker. [inference] Timings carry over within noise.

Design note: the probe used `ExtensionPolicy.permit_all()` for the end entity. Production
should use `permit_all().require_present(x509.KeyUsage, Criticality.CRITICAL, validator)`
where the validator demands digitalSignature, and pin the expected leaf subject or
key-identifier in policy. Otherwise any certificate under the trusted root could sign.

## 7. Lazy import design

- One owner module, e.g. `src/apm_cli/deps/oci/trust.py`, with the cryptography imports
  inside its functions. It is called only from the OCI resolver, so only when the resolved
  graph contains an oci:// dependency. Nothing at module top level anywhere else.
- Guard: add `"cryptography"` and `"_cffi_backend"` to `MUST_NOT_IMPORT` in
  tests/integration/test_cli_startup_import_budget.py:38. It already enforces a must-not-import
  list for `apm --help` and `apm --version` (#4118). Add one install-path cell: a git-only
  install must not load `cryptography`.
- Measured (one process at a time, `nice -n 19`, env -i, scratch HOME; 3 runs):
  - import of {x509, x509.ocsp, x509.verification, ec, hashes, serialization}:
    623 ms cold first run, then 60 ms and 56 ms warm;
  - max RSS +6.6 to +8.3 MB (23.0 to about 31 MB);
  - whole probe including verification: about 35-39 MB max RSS.
- PyInstaller: static analysis finds imports inside functions, and the contrib hook
  `hook-cryptography.py` (pyinstaller-hooks-contrib; uv.lock pins 2025.9, latest 2026.11)
  adds `_cffi_backend`, the bindings submodules and the metadata. Lazy import does not hide
  anything from the bundle. Condition C5 is a frozen-binary smoke test.

## 8. cost

- **Binary size:** `_rust.abi3.so` is 11.4 MB unstripped and 9.6 MB after `strip -x`
  (macOS arm64, 49.0.0), plus `_cffi_backend` 0.23 MB, plus cffi/pycparser/cryptography
  Python files (about 1.9 MB of source, compiled into PYZ). Total is about +10-11 MB
  uncompressed in the onedir. gzip -9 of the .so is 3.3 MB, so about +3.5 MB in the
  compressed release asset (UPX is used on Linux and macOS arm64). [inference: Linux/Windows
  .so sizes match the wheel sizes in section 3, about 4-5 MB compressed]
- **Import:** 0 ms for any command without an oci:// dependency. About 60 ms warm and up to
  about 0.6 s cold on the first OCI install of a session.
- **Per install CPU:** path validation 8-36 ms, ECDSA 3 ms, OCSP verify 5 ms, plus
  12 file sha256 (about 2 ms, already paid today). OCSP adds 1 network request (about
  0.6 s) unless cached.

**Faster design that keeps the invariant:**
- **(a)** Persist verification results in the state dir (already outside the cache, D5),
  keyed by manifest digest + signature-object digest + trust-root sha256 + policy hash. Each
  result expires at the earliest of cert notAfter, OCSP nextUpdate (24 h) and policy max-age.
  A warm `--frozen` replay within that window then imports nothing and costs 0 ms crypto.
  It still re-hashes every file against the content-addressed inventory, so integrity is
  never skipped. A3R in run_addendum.out already shows the per-signature-object reuse.
- **(b)** Cache OCSP by (issuer key hash, serial) until nextUpdate: 1 request per day per
  signer, not per install.
- **(c)** Import the narrowest submodules only (`cryptography.x509` pulls the Rust
  extension anyway; avoid `cryptography.hazmat.primitives.serialization.pkcs12`, fernet and
  similar).

## 9. Rejected alternatives (one line each)

- **sigstore-python:** pulls cryptography plus pydantic, rfc8785, tuf, securesystemslib and
  more, and assumes Fulcio/Rekor keyless trust. NGC's OMS bundle has 0 tlog entries and a
  private CA, so we would carry the weight without using it. Revisit behind the same
  `trust.py` interface when keyless evidence appears.
- **Host `openssl` CLI:** LibreSSL 3.3.6 on macOS vs OpenSSL 3/4 elsewhere, absent on
  Windows, parsing CLI text, 5 process forks per install (about 0.25 s in the prototype), and
  trust delegated to whatever binary is first on PATH.
- **Pure-Python ECDSA + hand-rolled X.509 path validation:** path building is where the
  2026 CVEs were (exponential paths, name constraints). Re-implementing it is the riskiest
  option, and a pure-Python P-384 verify costs about 10x more CPU [inference].
- **Optional extra (`apm-cli[oci]`):** fine for pip users but not for the PyInstaller
  binary, which must either bundle it or lack OCI. The marker in C1 achieves "absent where
  impossible" without making pip users choose.
- **Pin 48.0.1 for the universal2 wheel:** ships the known path-building DoS
  (CVE-2026-69249) in the exact API we call. Rejected.

## 10. Conditions on the verdict

- **C1 Platform marker (blocking).** Declare
  `cryptography>=51.0.1,<52; sys_platform != "darwin" or platform_machine != "x86_64"`.
  When the import fails (Intel macOS, or any user who removed it), `trust.py` returns
  `missing-evidence` with detail "signature verification unavailable on this platform
  (cryptography has no macOS x86_64 wheel since 49.0.0)". The install fails closed, OCI
  dependencies with a signature policy cannot install there, and nothing else changes. CEO
  or product call, not mine: whether to keep shipping `apm-darwin-x86_64` at all. Building
  cryptography from source on the Intel runner (Rust plus Homebrew OpenSSL, which compiles
  from source on that runner per build-release.yml:486-497) is possible but adds a source
  build to the release path.
- **C2 Glibc floor.** Prove in the implementation PR's release dry run that the Linux
  binaries keep `APM_MAX_GLIBC=2.28` with cryptography bundled. If the manylinux_2_34 wheel
  trips scripts/build-binary.sh:100-125, install the manylinux_2_28 wheel explicitly in the
  build venv. The existing ELF check is the guard; do not relax it.
- **C3 Watch.** Dependabot (pip ecosystem) on pyproject plus OSV for `cryptography`, `cffi`
  and `pycparser`. Each "vulnerable OpenSSL in wheels" advisory becomes a patch-release
  trigger, the same day if the affected OpenSSL path is X.509/ECDSA/OCSP. Keep `<52`, and do
  each major bump as its own reviewed PR.
- **C4 Defensive caps on top of the library.** At most 3 certificates in an OMS chain, a
  validation time fixed to "now" (optionally the signed time in a later spec), the
  end-entity policy from section 6 (digitalSignature required, expected signer pinned), and
  OCSP responses accepted only from the issuer or a delegated responder with id-kp-OCSPSigning.
- **C5 Frozen-binary smoke test.** One release-lane cell per OS: the onedir binary verifies
  the NVIDIA chain plus an ECDSA signature offline from fixtures. That proves the
  pyinstaller-hooks-contrib hook collected `_rust` and `_cffi_backend`. Bump
  pyinstaller-hooks-contrib in the same PR if its hook lags the pinned cryptography.
- **C6 Spec and docs.** Record the trust dependency in the OpenAPM 10.12 amendment as
  informative text ("consumers MAY use any conforming X.509/ECDSA implementation") and add
  NOTICE/LICENSING entries. No apm.yml or lockfile field is involved.

## 11. Evidence index

- d6_crypto_probe.py (this dir): API probe, import/RSS timing, optional `--ocsp` (1 request).
- PyPI JSON: https://pypi.org/pypi/cryptography/json (51.0.1 files and sizes; release dates),
  https://pypi.org/pypi/cffi/json, https://pypi.org/pypi/pycparser/json.
- OSV: POST https://api.osv.dev/v1/query {"package":{"name":"cryptography","ecosystem":"PyPI"}}.
- CHANGELOG: https://github.com/pyca/cryptography/blob/main/CHANGELOG.rst (51.0.0, 50.0.0,
  49.0.0 "x86_64 macOS removed", 45.0.0 extension_policies, 43.0.0 client verifier, OCSP *_utc).
- APM: .github/workflows/build-release.yml:4,152-157,177-184,350-371,451-457,486-497,653-655;
  build/apm.spec:282-300,340-381; scripts/build-binary.sh:100-125;
  tests/integration/test_cli_startup_import_budget.py:1-38; pyproject.toml:6,10,22-40;
  uv.lock (0 crypto entries; pyinstaller 6.17.0, pyinstaller-hooks-contrib 2025.9).
