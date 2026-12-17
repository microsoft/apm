# APM x OCI: code map, prior art, UX proposal (Deliverable 1)

Author: [OCI] Expert, Package Managers and APM Install. 17 Dec 2026, 21:50 CET; rev 2 22:00 CET
(C.4-C.7 rewritten per VP rulings: pilot codes verbatim, fail-closed withdrawal, mirrors);
rev 3 22:15 CET: section D (D4 rulings) SUPERSEDES the parts of C.4, C.5, C.6 marked below.
Evidence of record: run_final.out (sha256 in run_final.sha256). Older run_*.out are superseded.
Repo state: microsoft/apm main at db36bd5b (worktree danielmeppiel-ideal-couscous, read only).
Live artifact: nvcr.io/nvidia/skills/openfold3-nim:0.1.0 ->
sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81 (pulled anonymously 21:36).
Inferences are marked [inference]. Everything else is read from code, spec or the wire.

## 0. Answer first

1. An OCI source plugs into APM at five seams that already exist for the experimental
   registry source: parse (reference.py), resolve (a sibling of deps/registry/resolver.py),
   verify-before-extract (deps/registry/extractor.py + utils/archive.py guards), lock
   (resolved_url + resolved_hash), replay (install/phases/resolve.py locked branch).
   Integrators are source-agnostic: nothing per harness changes.
2. The digest fits WITHOUT a new lockfile field: `resolved_hash: sha256:<manifest digest>`
   and `resolved_url: oci://host/repo@sha256:...`, the pair req-lk-003 already mandates for
   registry entries. The only lockfile spec text is a new VALUE for `source` (`oci`) and a
   sentence that, for oci entries, resolved_hash is the manifest digest (not archive bytes).
   No new apm.yml key either if we use the string form `oci://...:tag@sha256:...`.
3. What IS new spec surface (unavoidable for #879): signature verification (spec 1.1 calls it
   a v0.2 non-goal, :95-97, and 10.12 reserves it, :5002), a trust-root policy input
   (6.3), withdrawal (7.9 reserved, :3213), outcome codes (none today). These are
   governance/security text, not lockfile/manifest fields.
4. APM has NO crypto dependency today (pyproject.toml:22-40 dependencies; no cryptography,
   sigstore or ecdsa anywhere in uv.lock). Recommendation in section A.10: `cryptography`,
   imported lazily only on the OCI path.

## A. APM code map (file:line)

### A.1 Dependency reference parsing (apm.yml)
- src/apm_cli/models/apm_package.py:612-631 `APMPackage._parse_dependency_dict`: every
  `dependencies.apm` entry goes through `DependencyReference.parse` / `parse_from_dict`.
- src/apm_cli/models/dependency/reference.py:1665 `DependencyReference.parse` (string form).
  Order today: control chars + `screen_source` (:1711), local path first (:1714), then
  URL/host/shorthand. PLUG: an `oci://` prefix branch right after the local-path branch,
  before any git host parsing. Deterministic from the string alone, so req-rs-008 holds.
- reference.py:719 `parse_from_dict` (object form); registry discriminator at :809-818
  (`registry:`/`id:` keys, mutually exclusive with `git:`) delegating to
  models/dependency/registry_entry.py:57-108. PLUG (only if an object form is wanted):
  an `oci:` discriminator with the same mutual-exclusion rule. Recommend NOT adding it in the
  pilot (new manifest keys = spec 4.3 change).
- reference.py:133-144 `source` / `registry_name` fields: `source` already discriminates
  resolvers (None/"git", "registry", "local"). PLUG: `source="oci"`.
- models/apm_package.py:314-360 default-registry routing turns unscoped entries into
  `source="registry"`; oci:// entries must be excluded explicitly.

### A.2 Resolution (ref -> immutable identity)
- deps/apm_resolver.py:351-390 `APMDependencyResolver.resolve_dependencies`: orchestrates
  resolution + download callbacks; dispatch point for a new resolver.
- Git: deps/git_reference_resolver.py:1402-1567, deps/tiered_ref_resolver.py:542-673
  (ref -> 40-hex commit).
- Registry (the template to copy): deps/registry/resolver.py:267-314 (version select),
  :351-374 (download + verify), :485-503 (builds `RegistryResolution(resolved_url,
  resolved_hash="sha256:<hex>")` and `ResolvedReference(ref_type=TAG, resolved_commit=None)`).
  PLUG: deps/oci/resolver.py with the same return shape. OCI resolution = HEAD/GET
  /v2/<name>/manifests/<tag> -> Docker-Content-Digest, then a mandatory check that the
  digest equals the one written in apm.yml (#879: no mutable refs without a digest).
- Experimental gate: deps/registry/feature_gate.py:5-8,21-25,39-49 (`apm experimental enable
  registries`). [inference] An OCI pilot would reuse this gate pattern ("oci" flag), but the
  org rule "no dark launches" means the flag must not ENABLE unproven code in a release.

### A.3 Download / staging / unpack
- deps/registry/extractor.py:103-122 `verify_sha256`, :126-172 `extract_tarball` /
  `extract_zip`: hash checked BEFORE extraction (req-lk-013).
- utils/archive.py:109 `open_tar_gz` + :70-104 bounded decompression stream (max
  uncompressed), :131 `_bounded_members`, :210 `_check_archive_member`, :270-293
  duplicate-member claim, :295 `_archive_member_target`, :397 `safe_extract_tar`,
  :453 `_link_refusal`, :532 `staged_directory` (atomic staging). These already implement
  spec req-sc-002 (traversal, absolute, links refused, fail closed) and req-sc-004 limits.
  PLUG: reuse unchanged for the single payload layer; strip the `payload/` root
  (APS config `payload.root`).
- deps/download_strategies.py:390-522 (Artifactory zip path) is precedent for a non-git
  transport using the same guards.
- HTTP: APM uses `requests` + `truststore` (pyproject.toml). Auth outcomes are already typed:
  core/auth_outcome.py:96-106 `AuthOutcomeKind` (ok, auth_required, credential_rejected,
  not_found, throttled, network, tls, other). PLUG: OCI bearer-token dance
  (WWW-Authenticate -> /token, anonymous first) maps onto these kinds.

### A.4 Integrity verification
- Registry: archive sha256 vs selected/locked hash before extract
  (deps/registry/resolver.py:371-374, :443-457).
- Git: `content_hash` tree hash (deps/lockfile.py:380-385; spec req-lk-015).
- PLUG for OCI, in order: manifest bytes == digest; config/layer descriptor digest AND size
  before use; layer decompressed in memory under limits; every regular file == config
  `files[].digest` (APS 12 steps 8-10); signature check; only then write to staging.
  Then `content_hash` computed as for git entries (req-lk-015), so audit/drift work unchanged.

### A.5 Lockfile
- deps/lockfile.py:354-406 `LockedDependency`. All identity fields are `str | None`:
  resolved_commit, resolved_ref, version, source, content_hash, source_url, source_digest,
  resolved_url, resolved_hash. No 40-hex validator in the model (deps agent read), but spec
  5.2 defines `resolved_commit` as 40-hex SHA-1 (spec :1138): do not put a digest there.
- deps/lockfile.py:860-940: registry entries record source="registry", version and
  resolved_ref = version, resolved_url, resolved_hash.
- deps/lockfile_fields.py:49-111 `DEPENDENCY_FIELDS` registry (compat classes;
  resolved_url/resolved_hash at :102-103).
- FIT, without a new field (recommended):

```yaml
- repo_url: nvcr.io/nvidia/skills/openfold3-nim     # identity (registry/repository)
  source: oci                                        # NEW VALUE of an existing field
  resolved_ref: 0.1.0                                # tag as written by the user (advisory)
  version: 0.1.0                                     # org.opencontainers.image.version (advisory)
  resolved_url: oci://nvcr.io/nvidia/skills/openfold3-nim@sha256:00a7cce1...6a81
  resolved_hash: sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
  content_hash: sha256:<tree hash, req-lk-015 stream>
  package_type: claude_skill                         # existing enum, models/validation.py:28
  deployed_files: [...]
  deployed_file_hashes: {...}
```

  `resolved_hash` = the manifest digest. A manifest digest transitively binds config and
  layer (APS 13), so it is a stronger anchor than an archive hash. Mirrors APS section 14
  inventory (requestedRef -> resolved_ref, resolvedRef -> resolved_url, digest ->
  resolved_hash, projectedTo -> deployed_files). The only gap vs APS 14 is the
  `verification` block (integrity/policy results): keep it OUT of the lockfile; put it in the
  deployment ledger (A.8) or recompute it.
- Rejected alternatives: `source: registry` (collides with the APM registry HTTP resolver
  dispatch and req-rs-009 URL semantics); `x-oci-*` vendor keys (req-ext-001, :302; legal
  but a first-party feature hiding in vendor space); `attestations` (reserved for v0.2,
  spec :1165, :5007; the right home LATER for signature evidence, not in the pilot).

### A.6 --frozen replay
- install/ci_frozen.py:14-26 and install/service.py:88-105, :297-342: explicit
  --frozen/--no-frozen wins; CI + lockfile implies frozen; frozen suppresses lock writes.
- install/phases/resolve.py:535-566 (registry locked branch): requires resolved_url +
  resolved_hash + version, calls `download_from_lockfile` (deps/registry/resolver.py:434-457)
  which fetches the locked URL and verifies the locked hash before extraction.
  :649-692 git locked branch (locked commit unless manifest ref changed).
- PLUG: same branch for source == "oci": fetch by `resolved_hash` digest, never by tag, so a
  moved tag is irrelevant (0 tag lookups). If apm.yml's digest != lockfile digest -> drift
  (drift.py `detect_ref_change`), fail under --frozen.

### A.7 Integrators (per harness): no change
- integration/skill_integrator.py:1594-1660 `SkillIntegrator.integrate_package_skill`
  takes `package_info.install_path` only: source-agnostic. :614-621 target skill roots.
- integration/targets.py KNOWN_TARGETS: claude :914 (`.claude/skills/`), codex :950
  (`.agents/skills/`), copilot :980 with skills `deploy_root=".agents"` at :990-995
  (NOTE: APM deploys Copilot skills to `.agents/skills/`, not `.github/skills/`), cursor
  :1086, gemini :1138, opencode :1314, agent-skills :842, plus 12 more. New harnesses are
  target profiles, not new code paths. An OCI skill lands in every target for free.
- install/helpers/security_scan.py:13-48 `_pre_deploy_security_scan` (hidden-unicode scan
  before project writes) and install/services.py:311: applies to OCI content unchanged.

### A.8 Policy, audit, approve
- policy/parser.py:898-926 load; policy/schema.py:29-47 `DependencyPolicy` (allow/deny/
  require, depth, pinned constraints); :148-160 `RegistrySourcePolicy` (required registries,
  allow non-registry sources); :162-180 marketplace origin patterns.
- policy/install_preflight.py:346-356 `prefetch_identity_policy` (pre-fetch identity
  allow/deny) and :324-328, :358-384 full checks on resolved data.
  PLUG: (1) OCI host/repository allowlist = existing identity allow/deny on `repo_url`
  (`nvcr.io/nvidia/skills/*`), zero schema change; (2) trust roots + signature requirement +
  withdrawal stance = NEW policy keys under 6.3 (spec text, unavoidable).
- commands/audit.py:1921-1930 (`--format` text/json/sarif/markdown at :1819-1829; JSON error
  envelope with `code`/`message` at :935-947); install/audit_replay.py:100-110;
  install/diff_apply_audit.py:15-65.
- commands/approve.py:134-176 approvals store, :265-276 approve, :363-370 deny: scoped to
  EXECUTABLE primitive trust (spec 10.13); do not overload it for source overrides.
- core/deployment_ledger.py:417-435 receipts (owner/hash), :923-956 bundle receipts +
  trusted baselines. PLUG for "local override with an audit record": a ledger receipt
  {digest, outcome code overridden, who (git user), when, reason} written by
  `apm install --allow <code> --reason "..."` (C.5), surfaced by `apm audit`. No
  lockfile or apm.yml field. [inference: needs a ledger record kind, internal schema only]

### A.9 Outcome / exit codes today
- No install outcome-code enum. utils/diagnostics.py:23-52 categories (collision,
  overwrite, warning, error, security, policy, auth, drift, info) and :80-90 collector;
  install/errors.py:522-550 `PolicyViolationError`; exit codes are 0/1 (audit has a 3 path,
  commands/audit.py:1273, :1343-1355, :1751). AuthOutcomeKind (A.3) is the only typed
  outcome set. PLUG: a closed `OciOutcome` enum (section C.4) rendered in the [x] line and
  in `--format json`; keep exit code 1 for every failure (npm/cargo/uv practice).

### A.10 Crypto for signature verification (VP question)
APM ships as a PyInstaller binary (pyproject `build` extra) as well as a wheel, so an
"optional extra" is not optional for binary users: the binary either bundles it or lacks
OCI verification.

| Option | Supply-chain / UX cost | Verdict |
|---|---|---|
| `cryptography` (PyCA), lazy import on OCI path only | +1 direct dep (+cffi/pycparser on some platforms [inference]), bundles OpenSSL, ~4-7 MB per-platform wheel [inference], frequent security releases to track; mature, audited, already in most Python stacks; has X.509 path validation (`cryptography.x509.verification`, >=42) | RECOMMENDED |
| `sigstore` (sigstore-python) | pulls cryptography + pydantic + several more; brings Rekor/Fulcio keyless for free; heavy for a CLI | later, behind the same interface, when keyless/tlog evidence appears |
| shell out to host `openssl` | zero deps, but LibreSSL on macOS vs OpenSSL 3 elsewhere, absent on Windows, output parsing; trust shifts to the host binary | prototype only |
| shell out to cosign / notation / `model_signing` | ecosystem-native, user-installed; APM must locate/pin the binary; "verifier missing" becomes a common outcome | optional external-verifier hook, not the default |
| pure-Python ECDSA + hand-rolled X.509 path validation | chain validation is where bugs live (EKU, validity, constraints) | reject |

cost: one ECDSA P-384 verify + 3-cert chain ~1-3 ms CPU [inference]; 0 extra HTTP requests
(OMS bundle is inside the layer already downloaded); import ~30-60 ms paid only when an oci
dependency is present [inference]. Faster design keeping the invariant: cache the verified
manifest digest -> verification result in the digest-addressed cache, so --frozen replay
from a warm cache re-hashes files (cheap) but skips nothing security-relevant: the cache entry
is keyed by digest and is itself content-verified.

### A.11 OpenAPM spec sections needing text (docs/src/content/docs/specs/openapm-v0.1.md)
- 1.1 Goals and non-goals :64-116, esp. :95-97 (signature verification is a v0.2 non-goal):
  must change if #879's "signature verified before unpacking" is normative.
- 4.3.1 String form grammar :546-560 (`url-scheme`): add an `oci-form`
  (`"oci://" registry "/" repository [":" tag] "@" digest`).
- 5.2 Per-entry fields :1120-1166: `source` row gains `oci`; `resolved_url` (:1154) and
  `resolved_hash` (:1155) rows gain the oci meaning; req-lk-003 (:1167-1168) gains "for every
  oci-sourced entry record resolved_url and resolved_hash (manifest digest)"; req-lk-013
  (:1228-1233) gains the OCI form (manifest + descriptors + files verified before any write).
- 5.5 Drift and integrity model :1637.
- 6.3 Policy field reference :2019 and 6.8 Integrity controls :2390: trust roots, require
  signature, withdrawal stance, override allowed.
- 7.1 Reference kinds :2546-2571: a sixth kind `oci` (req-rs-008 ordering).
- 7.5 Lockfile replay semantics :2938: replay by digest.
- 7.9 Version withdrawal (reserved for v0.2) :3213-3221: already sketches `yanked`,
  `refuse_yanked: block | warn | off`; OCI status referrer is the natural first instance.
- 10.9 Archive path traversal :4938 (req-sc-002) applies as is; 10.10 hash algorithm :4954;
  10.12 Publisher provenance and attestations :5002-5014 (reserved; the OCI pilot is its
  first concrete surface).
- conformance.md and tests/fixtures/spec-conformance/: new fixtures for the oci kind.

## B. Prior art (concise)

| Tool | Pin + replay | Integrity | Signature before unpack | Withdrawal | Offline / mirror |
|---|---|---|---|---|---|
| pip / uv | uv.lock pins version + per-file `hash`; `uv sync --locked` (fail if stale) / `--frozen` (use as is) [1]; pip `--require-hashes` [2]; PEP 751 pylock.toml hashes [3] | sha256 of each wheel/sdist checked before install | none client-side by default; PEP 740 index-hosted attestations (sigstore) exist, verified by tooling, not by pip at install [4] | PEP 592 yank: ignored for fresh resolution, still installable when pinned exactly `==` [5]; PEP 792 project status markers (active/archived/quarantined/deprecated) [6] | `--find-links`, `--index-url` mirrors, `uv` cache, `--offline` |
| npm | package-lock.json `resolved` + `integrity` (SRI sha512) [7]; `npm ci` fails on lock/manifest mismatch [8] | SRI checked on tarball before extract | `npm audit signatures` verifies registry signatures + sigstore provenance, but AFTER install [9] | `npm deprecate` (warn, still installs) [10]; unpublish limited to 72 h / no dependents [11] | registry mirrors (`registry=`), offline cache `--offline` |
| cargo | Cargo.lock `checksum` (sha256 of .crate); `--locked`, `--frozen` = locked + offline [12] | checksum before unpack | none in cargo | `cargo yank`: not selected for new resolution, still fetchable when locked [13] | source replacement, `cargo vendor` [14] |
| helm | `helm pull/install oci://reg/repo --version`; digest refs supported in recent Helm 3.x [inference: confirm minor] [15]; Chart.lock `digest` hashes the dependency list, NOT chart content [16] | OCI blob digests via oras-go | `--verify` checks the PGP .prov file before install (keyring) [17] | none (tags can be deleted/overwritten) | `helm pull` to .tgz, OCI mirrors |
| ORAS / cosign / notation | `oras pull reg/repo@sha256:...`; `oras discover` lists referrers [18] | every blob digest verified | ORAS does not verify signatures; cosign `verify --key` / keyless identity [19], notation trust policy + trust store [20], both run BEFORE pull in Kyverno/admission flows [21] | none in OCI; deleting a tag does not revoke a digest; signer-key revocation via OCSP/CRL (notation) or short-lived certs (sigstore); TUF gives freeze/rollback protection via expiring signed metadata [22] | OCI image layout on disk [23], `oras cp -r --to-oci-layout`, containerd hosts.toml mirrors [24] |

Lessons for APM:
- Every mature PM separates "selection" (tag/version, may move, may be yanked) from
  "identity" (hash in lock). APM already does (git ref vs resolved_commit). OCI: tag vs
  manifest digest. Replay never consults the selector (cargo --frozen, npm ci, uv --frozen).
- Integrity before unpack is universal; SIGNATURE before unpack is rare in language PMs
  (npm verifies after; pip/cargo not at all). Helm --verify and admission controllers are
  the precedent. #879 is stricter than npm: good, and cheap (C.5).
- Withdrawal semantics converge: withdrawn = refuse for fresh resolution, warn (or policy
  block) for locked replay (PEP 592, cargo yank, OpenAPM 7.9 sketch). Nobody deletes.
- Signatures that travel INSIDE the payload (NVIDIA's OMS bundle) survive `oras cp` and
  air-gapped mirrors; referrer/tag-scheme signatures may not [inference from VP H1 F4].

Sources: [1] https://docs.astral.sh/uv/concepts/projects/sync/ [2]
https://pip.pypa.io/en/stable/topics/secure-installs/ [3] https://peps.python.org/pep-0751/
[4] https://peps.python.org/pep-0740/ [5] https://peps.python.org/pep-0592/ [6]
https://peps.python.org/pep-0792/ [7] https://docs.npmjs.com/cli/configuring-npm/package-lock-json
[8] https://docs.npmjs.com/cli/commands/npm-ci [9]
https://docs.npmjs.com/cli/commands/npm-audit#audit-signatures [10]
https://docs.npmjs.com/cli/commands/npm-deprecate [11] https://docs.npmjs.com/policies/unpublish
[12] https://doc.rust-lang.org/cargo/commands/cargo-build.html (Manifest Options) [13]
https://doc.rust-lang.org/cargo/commands/cargo-yank.html [14]
https://doc.rust-lang.org/cargo/reference/source-replacement.html [15]
https://helm.sh/docs/topics/registries/ [16] https://helm.sh/docs/helm/helm_dependency/ [17]
https://helm.sh/docs/topics/provenance/ [18] https://oras.land/docs/ [19]
https://docs.sigstore.dev/cosign/verifying/verify/ [20]
https://notaryproject.dev/docs/user-guides/how-to/configure-trust-policy/ [21]
https://kyverno.io/docs/writing-policies/verify-images/ [22] https://theupdateframework.io/
[23] https://github.com/opencontainers/image-spec/blob/main/image-layout.md [24]
https://github.com/containerd/containerd/blob/main/docs/hosts.md ; OCI referrers API:
https://github.com/opencontainers/distribution-spec/blob/main/spec.md#listing-referrers ;
NVIDIA APS: https://github.com/NVIDIA/agent-package-spec spec/agent-package.md sections 6, 12-14
(HEAD 69787257, 2026-10-05).

## C. APM UX proposal

### C.1 apm.yml (string form only; no new key)
```yaml
dependencies:
  apm:
    - oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
```
Same shape as docker/helm/ORAS references and APS `resolvedRef`. The tag is a human label;
the digest is the identity; if both are present the digest wins and the tag is only checked
(warning if the tag now points elsewhere, see C.4 `tag-moved`; mirrors: C.7). A reference without a digest
is rejected in apm.yml (#879 out of scope: mutable refs).

### C.2 Adding it (CLI resolves the tag once, writes the pinned form)
```
$ apm install oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0
[*] Resolving oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0
[i] Tag 0.1.0 -> sha256:00a7cce1...6a81 (anonymous pull)
[+] Digest verified: manifest, config, 1 layer, 12 files
[+] Signature verified: OpenSSF Model Signing, signer "NVIDIA Agent Skills Signing 001",
    root "NVIDIA Agent Capabilities CA" (trusted by policy)
[!] unknown: withdrawal status unknown (registry publishes no status for this digest); policy on_unknown=warn
[+] Deployed skill openfold3-nim -> .agents/skills/openfold3-nim, .claude/skills/openfold3-nim
[+] apm.yml: added oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@sha256:00a7cce1...6a81
[+] apm.lock.yaml: recorded sha256:00a7cce1...6a81
```

### C.3 Replay
```
$ apm install --frozen
[*] Replaying 1 locked dependency by digest (no tag lookups)
[+] openfold3-nim sha256:00a7cce1...6a81 from cache, 12 files verified, signature verified
[+] 0 network requests
```

### C.4 Outcome codes, severity, exit codes (rev 2, 22:00: VP rulings applied)
> SUPERSEDED IN PART by D.3 (JSON shape) and D.4 (status-invalid mapping). The code list
> and exit table below still hold.
The five cncf/toc#2377 pilot codes are used VERBATIM (issuecomment-7816997544): `verified`,
`withdrawn`, `unknown`, `missing-evidence`, `override-recorded`. APM-specific codes cover the
rest. Every dependency emits ONE JSON object `{"code","severity","digest","ref"}` (`--format
json`), plus the [x]/[!]/[+] line.

| code | pilot? | meaning | severity (default policy) |
|---|---|---|---|
| verified | yes | digest + files + signature + status clear | ok |
| withdrawn | yes | signed status record says withdrawn; pinned and --frozen do NOT bypass | block |
| unknown | yes | no trustworthy status: source unreachable / none published (soft) or a record that is stale, rolled back, badly signed or for another digest (hard) | soft: policy `on_unknown: warn` (default) or `block`; hard: block always |
| missing-evidence | yes | no verifiable signature evidence the policy accepts; `signature-unverifiable` (e.g. keyed cosign .sig without a published key) maps here | block (if policy requires signatures) |
| override-recorded | yes | a local `--allow <code> --reason` waived one code; ledger receipt written | warn |
| deprecated | no | signed status says deprecated (soft state) | warn |
| tag-moved | no | tag now points elsewhere than the pinned digest; digest wins | warn |
| digest-mismatch | no | any manifest/config/layer/file bytes or size != expected (cache, origin or mirror) | block |
| media-type-rejected / profile-invalid / unsafe-archive / limit-exceeded | no | APS profile, inventory, archive safety, resource limits | block |
| signature-invalid / signer-untrusted | no | evidence present but fails crypto / chain not to a policy trust root | block |
| not-found / auth-required / network / throttled / tls | no | transport (AuthOutcomeKind, core/auth_outcome.py:96-106) | block |

Exit codes (proposal; npm/cargo/uv all use 1 for "install failed"):

| exit | when |
|---|---|
| 0 | every dependency `ok` or `warn` (policy-warn exits 0) |
| 1 | at least one dependency `block` (nothing written for the whole install) |
| 2 | usage / manifest syntax error before any resolution (click convention) |

The per-dependency `code` is the contract for tooling; the exit code only says "blocked or
not", so CI gates read the JSON, not the exit code, to tell `withdrawn` from `digest-mismatch`.

### C.5 Local override (gap 2)
> SUPERSEDED by D.2: flag is `--override <code> --digest <d> --reason`; only `withdrawn` and
> genuine (soft) `unknown` are overridable; missing-evidence and signer-untrusted are NOT;
> the receipt is written BEFORE deploy and a failed write blocks.
`apm install --allow <code> --reason "<text>"` waives exactly one of {withdrawn, unknown,
missing-evidence, signer-untrusted} for the digests in this install; never digest-mismatch,
unsafe-archive or any integrity code. It writes a ledger receipt `{kind: override, code,
digest, ref, who, when, why}` (A.8, core/deployment_ledger.py), readable by `apm audit`; the
outcome is `override-recorded`. A second client without the override still fails closed
(prototype C4). Org policy can forbid overrides.

### C.6 Withdrawal (gap 1) (rev 2: VP ruling, thread pilot check 1)
> SUPERSEDED IN PART by D.4: persisted effective state, conflict and skew rules, operator vs
> publisher authority, and status-invalid -> withdrawn|unknown, non-overridable.
- Semantics are NOT PEP 592 / cargo yank. A `withdrawn` digest fails closed even when pinned,
  `--frozen` included. `deprecated` is the soft state (warn, install). Only `--allow withdrawn
  --reason` proceeds, and it leaves a ledger receipt.
- Record: signed, digest-keyed `{subject, status: active|deprecated|withdrawn, sequence,
  issued_at}`, served as an OCI referrer of the digest (type to be agreed in the thread) or by a
  policy-named status endpoint. Signed by a STATUS authority (registry operator) pinned in
  policy, distinct from the publisher root, so a compromised publisher key cannot clear its
  own withdrawal (Eshaan, 7814177255).
- Freshness: `issued_at` older than policy max-age (default 24 h) -> `unknown` (hard).
  Rollback: the client keeps a per-digest high-water `sequence` in its cache; a lower sequence
  -> `withdrawn` if the high-water status was withdrawn, else `unknown` (hard). Hard unknown
  never installs (pilot check 5).
- Unreachable / none published -> `unknown` (soft), policy `on_unknown: warn|block` decides
  (pilot check 2). On the live NGC artifact today the outcome is `unknown` (nothing published).
- Status is checked FIRST, keyed by digest only: a withdrawn digest costs 0 blob downloads.
- OpenAPM home: 7.9 (reserved, :3213) already sketches `refuse_yanked: block|warn|off`; the
  pilot replaces the yank semantics with the fail-closed one above.

### C.7 Mirrors and second registries (rev 2, prototype S8)
- Identity = `resolved_hash` (manifest digest). `repo_url` / `resolved_url` = the canonical
  origin written in apm.yml (provenance of the first resolution). Mirrors are TRANSPORT config:
  a user/policy mirror map `{origin_host: {endpoints: [...], fallback_to_origin: bool}}`
  (same model as containerd hosts.toml, cargo source replacement, npm registry=), never an
  apm.yml or lockfile edit. A `--frozen` replay through a mirror leaves apm.lock.yaml
  byte-identical (S8(b)); each mirror use writes a ledger receipt `{kind: mirror-fetch,
  origin, served_by, digest, when}`.
- Any source is acceptable because the digest is the identity; a source that serves bytes
  with the wrong digest is a hard `digest-mismatch` (fail closed), not a reason to try the
  next source (S8(b-neg)). Unreachable mirrors fall through to the next source / origin when
  `fallback_to_origin: true` (S8(b-fallback)).
- Installing from a different registry by WRITING it in apm.yml (S8(a)) is a different
  dependency ref with the same content: same resolved_hash and content_hash, different
  repo_url. APM can detect that duplicate by resolved_hash. Signatures that travel inside the
  payload (OMS) survive the copy; the cosign tag-scheme .sig does not (S8(a): "none").

cost (prototype, measured 17 Dec, nice -n 19 on a shared host): cold NGC install 10 requests
(~23 KB), minimum 6 (skip tag HEAD when pinned, preemptive token, skip .sig probe unless
policy names a cosign key); warm --frozen 0 requests; status check 1 request (0 when a fresh
record is cached); a withdrawn digest blocks after 0 blob downloads. Mirror fallback in the
prototype retries a dead mirror per blob (3 x connect); faster: mark a source dead for the
rest of the run.

## D. D4 rulings (rev 3, 22:15 CET) -- supersede C.4/C.5/C.6 where marked

### D.1 Evidence policy: manifest-level vs payload
- `evidence: manifest` (policy): accept only an OCI 1.1 referrer of artifactType
  `application/vnd.dev.cosign.artifact.sig.v1+json` whose `subject` is the digest, whose
  simplesigning payload binds `docker-manifest-digest` = the digest, signed by a pinned key.
  Checked right after the manifest and BEFORE config/layer download (run_final M1 http_log:
  referrers -> sig manifest -> sig payload -> config -> layer). Anything else (other
  artifactType, unknown key, no referrers) -> `missing-evidence`, zero blob downloads (M2, P2, C3).
- `evidence: oms` (payload): OpenSSF Model Signing bundle inside the layer, verified in memory
  before any write (the only evidence NGC ships today).
- Promotion: a copy that follows referrers (`oras cp -r`) keeps manifest evidence (P1
  verified via the promoted registry with the origin stopped); a copy without -r loses it (P2
  missing-evidence). Payload evidence survives both (S8A).

### D.2 Overrides
`--override <code> --digest <sha256> --reason <text>`; default profile overridable set =
{withdrawn, genuine unknown}. missing-evidence, signer-untrusted and every integrity code are
NOT overridable (usage error, exit 2: O1, O2). The override applies only to the named digest
(O4). The receipt `{kind, code, digest, ref, who, when, why}` is fsync'd to the ledger BEFORE
deploy; if it cannot be written the install blocks with `ledger-write-failed` and nothing
is deployed (O3).

### D.3 Per-dependency JSON (one object per dependency)
`{ref, digest, integrity: verified|failed|not-checked, authenticity: {result, evidence:
manifest|payload-oms|null, detail}, withdrawal: clear|deprecated|withdrawn|unknown|not-checked,
decision: allow|block, override: receipt|null, codes: [...], detail}`. Exit: 0 allow
(including warn), 1 block, 2 usage. HTTPS only; plain http only for loopback (tests): a
non-loopback `--plain-http` is a usage error (T1), a non-loopback http mirror is
`insecure-transport` (T2).

### D.4 Withdrawal state machine
Persisted per digest in the client cache: `{sequence, status, authority, ever_withdrawn}`.
1. Source unconfigured or unavailable: if the persisted status is withdrawn -> `withdrawn`
   (remembered; W1, W1U), overridable as a genuine withdrawal (W1O); else `unknown` (soft,
   policy on_unknown decides: C2B/C2W).
2. Record invalid -> `status-invalid: <reason>` in detail; code `withdrawn` if a withdrawal
   was ever seen for this digest, else `unknown`; decision block; NOT overridable (C5O).
   Invalid = bad signature, claimed authority != signing key, other subject, unknown status,
   future issued_at > 5 min (W3), rollback (sequence below persisted: C5B), same-sequence
   conflict (W2), stale (issued_at older than max-age: C5A).
3. Authority split: two pinned keys. Operator may set any status; publisher may withdraw or
   deprecate but can never clear a withdrawal (W4 rejected); only an operator record with a
   higher sequence clears it (W4C -> verified, clear).
4. Status is evaluated first, keyed by digest: a blocked digest costs 0 blob downloads.
- Signer revocation (D4.7a "remembered signer revocation"): NOT modeled in the prototype
  [gap]. Q1 shows the NGC leaf has a live OCSP responder (cert status good, response
  signature verified, delegated responder "NVIDIA OCSP Resp L2 Ext NVCARPS ICA01 Prod",
  thisUpdate/nextUpdate 24 h apart): a client could persist a `revoked` result the same way.

cost (run_final): status check 0-1 request; manifest evidence +3 requests (referrers, sig
manifest, sig payload), all before the 2 data blobs; OCSP 1 request (~0.4 s), cacheable until
nextUpdate (24 h); payload evidence 0 requests.

## E. D5 rulings (rev 4, 22:20 CET) -- supersede D.3 exit/JSON and D.4 where stated
Evidence: run_addendum.out, sha256 152c3429a484f8d8845143fffcef608a907ba0358586bef08682d95179aa0f75
(run_final.out untouched, still 9116477b...). Prototype sha256 89e3545e... printed inside.
- JSON adds `outcome` (single decisive code), `pilot_code` (withdrawn|unknown|missing-evidence|
  override-recorded|null) and `status: {result: active|deprecated|withdrawn|unknown, problem:
  null|unavailable|offline|stale|rollback|conflict|skew|bad-signature|unauthorized-authority|
  policy-rejected-endpoint}`; `codes` keeps the full list.
- Publisher-signed status records are accepted ONLY as withdrawal assertions. A publisher
  active/deprecated record is `unknown` / unauthorized-authority (soft on a cold client: A1;
  hard withdrawn once a withdrawal was seen: run_final W4). Never "clear".
- Bad signature (A2) is hard: block, `--override unknown` still blocks (A2O).
- Status state lives in `$HOME/.apm/state/oci-status.json` (policy/config dir), keyed
  `<canonical origin repo_url>@<digest>`, outside the evictable artifact cache: a withdrawal
  survives a cache wipe, an origin outage and a mirror replay (A4).
- Evidence discovery is per endpoint on every install; only the crypto result for the same
  signature object (sig manifest digest + payload digest + signature + key) is reused (A3
  missing-evidence on a warm client via a mirror without referrers; A3R verified via a mirror
  with referrers, "crypto result reused").
- `--offline` means 0 requests, including the status source: problem offline (A6).
- Transport: every hop (including redirects and token realms) must be HTTPS, or http to
  loopback for tests; violations are refused before connecting (A5a: 307 to
  http://example.invalid, not connected). Bearer tokens are sent only when scheme, host AND
  port equal the registry origin (A5b: same host, other port -> 0 requests with Authorization
  at the redirect target, server-side audit).
- Exit rule (supersedes the C.4 table): 0 allow (incl. warn), 1 artifact or policy block,
  2 invalid input or configuration (usage, invalid reference, insecure-transport incl. an
  insecure endpoint config or redirect: A5a, A7).
