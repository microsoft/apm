# OpenAPM Conformance Statement -- v0.1.1

Generator: gen_statement.py v2.
Spec: [docs/src/content/docs/specs/openapm-v0.1.md](docs/src/content/docs/specs/openapm-v0.1.md)

This file is generated. Do NOT edit by hand. Run
`uv run python -m tests.spec_conformance.gen_statement` to regenerate.

## Honesty contract

There is NO automated CI detector for spec-vs-behaviour drift beyond the four sets enforced by `orphan_check.py`: spec anchors, manifest entries, Appendix C rows, and `@pytest.mark.req` markers. A requirement marked `status=active` is exercised by at least one behavioral assertion: a test that exercises APM itself. A test that only asserts spec text or fixture shape is classified text/shape by `tests/spec_conformance/_test_kind.py` and is not implementation coverage; a requirement with only such tests is `status=text-only`. A requirement marked `status=skipped` carries a written waiver below; this is debt, not coverage. A requirement with `status=xfail` is asserted-but-known-broken. A requirement marked `status=partial` is exercised behaviorally but implemented only to the extent its entry under Partial conformance states.

## Conformance classes

The coverage summary counts a class as tested only through behavioral tests. The Registry class (req-rg-001) is bound to a trust-anchor invariant test in `tests/spec_conformance/test_registry_reqs.py` that hashes the committed Registry-archive fixture and compares it with the digest the paired lockfile advertises (sec.11.3.3); that test checks fixture shape, so the requirement is reported `text-only`.

## Repository case rules

Repository-coordinate segments are case-insensitive for `github.com`, GitHub Enterprise Cloud hosts ending in `.ghe.com`, and registry-sourced dependencies (including registry prefixes). The rule is a fixed function of the recorded host: `GITHUB_HOST` never changes it, so a GitHub Enterprise Server host keeps exact case. Local paths, marketplace identities, and every other host remain case-sensitive. A lockfile entry an earlier APM folded under `GITHUB_HOST` is read under its declared spelling and rewritten once. Policy `allow` and `require` matching use the same rule as repository identity (req-rs-016 clause 3; req-pl-018). Policy `deny` patterns compare repository-coordinate segments case-insensitively on every host, so a respelled dependency cannot avoid a deny (req-pl-018 clause (b) deny-only widening).

## Default host

When an `apm.yml` omits `default_host:`, APM's implementation-default host is the `GITHUB_HOST` environment variable, or `github.com` when it is unset. When `default_host:` is set, shorthand `owner/repo` dependencies in that manifest resolve against it, and canonical normalisation strips only that host when writing entries into the manifest; every other host keeps its FQDN. Each manifest (the root and every dependency's own `apm.yml`) uses its own value (req-mf-009, req-mf-019).

## GitHub-operated host class

APM uses req-sc-005 basis (c): `github.com`, every `*.ghe.com` host, and a GitHub Enterprise Server host only when the `GITHUB_HOST` environment variable names it form one host class, so the GitHub credential chain (`GITHUB_APM_PAT_<ORG>`, `GITHUB_APM_PAT`, `GITHUB_TOKEN`, `GH_TOKEN`) serves each of them. A manifest never adds a host to the class. Setting `APM_STRICT_HOST_CREDENTIALS` to `1`, `true`, `yes` or `on` (or any unrecognised value) narrows it: those environment tokens reach only the configured host (`GITHUB_HOST`, else `github.com`), and `gh auth token` and `git credential fill` run for every other host in the class without inherited GitHub token variables (req-sc-005, req-sc-013).

## Optional deployed-prompt audit

APM claims the proposed deployed-prompt-audit capability (req-pl-019, req-pl-020), subject to the pending Section 9.3 amendment process, not adopted-spec approval. APM's own Consumer deployment implementation supplies the definitions: project and user scopes follow TargetProfile deployment roots and PrimitiveMapping formats, including shared native hook settings via native_hook_config. The target-by-target locations, supported formats, prompt applicability and exclusions are published in docs/src/content/docs/reference/cli/audit.md. ContentScanner checks hidden or suspicious Unicode code points that may conceal instructions, not semantic prompt-injection detection; a clean result is not a guarantee that prompt text is safe. App SQLite state and unrelated transcripts are excluded. Detection does not grant execution, ownership or remediation authority.

## Proposed additive audit policy

APM implements the proposed audit extension to req-pl-022. Each --policy-add tightens the discovered or explicitly selected base in order. A named source that cannot load fails the audit. This extension is not adopted.

## Proposed staged-replacement recovery

APM implements the proposed staged-replacement recovery capability (req-lk-023). Section 9.3 review and public comment remain pending; this source statement does not establish specification adoption or released CLI support. The conformance oracles exercise real filesystem state with injected operation denials. Actual non-admin Windows acceptance is established separately by the native lifecycle job, not inferred from collection or portable tests.

## Consumer user-scope disclosure

- Manifest: `~/.apm/apm.yml`
- Lockfile: `~/.apm/apm.lock.yaml`
- Target capability declaration: `MCPClientAdapter.supports_user_scope (OpenAPM Target Registry v0.1 implementation profile)`

## Coverage summary

| Class | Active | Partial | Skipped | Xfail | Text-only | Unbound |
|-------|-------:|--------:|--------:|------:|----------:|--------:|
| Producer | 8 | 1 | 0 | 0 | 3 | 0 |
| Consumer | 107 | 6 | 2 | 0 | 3 | 0 |
| Registry | 0 | 0 | 0 | 0 | 1 | 0 |
| Governance | 20 | 2 | 0 | 0 | 0 | 0 |

## Per-requirement coverage

| Req ID | Keyword | Sec | Class | Status | Behavioral / tests | Oracle |
|--------|---------|----:|-------|--------|-------------------:|--------|
| [req-cf-001](docs/src/content/docs/specs/openapm-v0.1.md#req-cf-001) | MUST | 12.5 | consumer | active | 4 / 10 | - |
| [req-cf-002](docs/src/content/docs/specs/openapm-v0.1.md#req-cf-002) | MUST | 12.3 | consumer | text-only | 0 / 1 | - |
| [req-ext-001](docs/src/content/docs/specs/openapm-v0.1.md#req-ext-001) | MUST | 4.1 | consumer | active | 4 / 5 | - |
| [req-ext-002](docs/src/content/docs/specs/openapm-v0.1.md#req-ext-002) | MUST | 4.1 | producer | text-only | 0 / 1 | - |
| [req-ext-003](docs/src/content/docs/specs/openapm-v0.1.md#req-ext-003) | MUST | 4.6.2 | consumer | active | 2 / 9 | - |
| [req-lk-001](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-001) | MUST | 5.1 | consumer | active | 1 / 2 | - |
| [req-lk-002](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-002) | MUST | 5.4 | consumer | active | 1 / 2 | - |
| [req-lk-003](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-003) | MUST | 5.2 | consumer | active | 11 / 12 | - |
| [req-lk-004](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-004) | MUST | 5.4 | consumer | text-only | 0 / 1 | - |
| [req-lk-005](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-005) | MUST | 5.5 | consumer | active | 1 / 2 | - |
| [req-lk-006](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-006) | MUST | 5.5 | consumer | active | 35 / 35 | - |
| [req-lk-007](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-007) | SHOULD | 5.5 | consumer | active | 1 / 2 | - |
| [req-lk-008](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-008) | MUST | 5.6 | consumer | active | 2 / 3 | - |
| [req-lk-009](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-009) | MUST | 5.6 | consumer | active | 3 / 4 | - |
| [req-lk-010](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-010) | MUST | 5.6 | consumer | active | 1 / 2 | - |
| [req-lk-011](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-011) | MUST | 5.2 | consumer | active | 1 / 2 | - |
| [req-lk-012](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-012) | MUST | 5.2 | consumer | active | 1 / 2 | - |
| [req-lk-013](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-013) | MUST | 5.2 | consumer | active | 3 / 5 | - |
| [req-lk-014](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-014) | MUST | 5.2 | consumer | active | 2 / 3 | - |
| [req-lk-015](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-015) | MUST | 5.6.4 | consumer | active | 4 / 5 | - |
| [req-lk-016](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-016) | MUST | 5.2 | consumer | active | 8 / 14 | - |
| [req-lk-017](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-017) | MUST | 5.2 | consumer | active | 4 / 5 | - |
| [req-lk-018](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-018) | SHOULD | 5.5 | consumer | partial | 9 / 10 | - |
| [req-lk-019](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-019) | MUST | 5.2 | consumer | active | 13 / 14 | - |
| [req-lk-020](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-020) | MUST | 5.2 | consumer | active | 5 / 6 | - |
| [req-lk-021](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-021) | MUST | 5.2 | consumer | active | 8 / 8 | - |
| [req-lk-022](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-022) | MUST | 5.2 | consumer | active | 5 / 6 | - |
| [req-lk-023](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-023) | MUST | 5.2.1 | consumer | active | 1 / 7 | - |
| [req-lk-024](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-024) | MUST | 5.2 | consumer | active | 59 / 62 | - |
| [req-lk-025](docs/src/content/docs/specs/openapm-v0.1.md#req-lk-025) | MUST | 5.2 | consumer | active | 3 / 4 | - |
| [req-mf-001](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-001) | MUST | 4.1 | producer | active | 3 / 4 | - |
| [req-mf-002](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-002) | MUST | 4.1 | producer | active | 8 / 9 | - |
| [req-mf-003](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-003) | MUST | 4.1 | producer | active | 8 / 9 | - |
| [req-mf-004](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-004) | SHOULD | 4.1 | producer | active | 1 / 2 | - |
| [req-mf-005](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-005) | MUST | 4.2.1 | producer | partial | 1 / 2 | - |
| [req-mf-006](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-006) | MUST | 4.1 | consumer | active | 1 / 2 | - |
| [req-mf-007](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-007) | MUST | 4.3.1 | consumer | active | 10 / 11 | - |
| [req-mf-008](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-008) | MUST | 4.3.3 | consumer | active | 2 / 3 | - |
| [req-mf-009](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-009) | MUST | 4.3.4 | consumer | active | 9 / 10 | - |
| [req-mf-010](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-010) | MUST | 4.3.2 | consumer | active | 3 / 4 | - |
| [req-mf-011](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-011) | MUST | 4.3.2 | consumer | active | 2 / 2 | - |
| [req-mf-012](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-012) | MUST | 4.3.6 | consumer | active | 16 / 16 | - |
| [req-mf-013](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-013) | MUST | 4.5 | consumer | active | 2 / 3 | - |
| [req-mf-014](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-014) | MUST | 4.2.3 | producer | active | 1 / 2 | - |
| [req-mf-015](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-015) | MUST | 4.2.3 | producer | active | 2 / 3 | - |
| [req-mf-016](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-016) | MUST | 4.3.5 | consumer | partial | 3 / 3 | - |
| [req-mf-017](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-017) | MUST | 4.7 | producer | active | 11 / 12 | - |
| [req-mf-018](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-018) | MUST | 4.6.1 | consumer | active | 5 / 6 | - |
| [req-mf-019](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-019) | MUST | 4.2.4 | consumer | active | 1 / 2 | - |
| [req-mf-020](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-020) | MUST | 4.1 | consumer | active | 2 / 3 | - |
| [req-mf-021](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-021) | MUST | 4.8 | producer | active | 1 / 2 | - |
| [req-mf-022](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-022) | MUST | 4.3.2 | consumer | active | 2 / 2 | - |
| [req-mf-023](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-023) | MUST | 4.5 | consumer | active | 1 / 1 | - |
| [req-mf-024](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-024) | MUST | 4.3.2 | consumer | active | 1 / 1 | - |
| [req-mf-025](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-025) | MUST | 4.3.2 | consumer | active | 29 / 45 | - |
| [req-mf-026](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-026) | MUST | 4.5 | consumer | active | 3 / 3 | - |
| [req-mf-027](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-027) | MUST | 4.5 | consumer | active | 2 / 2 | - |
| [req-mf-028](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-028) | MUST | 4.2.5 | consumer | active | 2 / 2 | - |
| [req-mf-029](docs/src/content/docs/specs/openapm-v0.1.md#req-mf-029) | MUST | 4.2.5 | consumer | active | 2 / 2 | - |
| [req-na-001](docs/src/content/docs/specs/openapm-v0.1.md#req-na-001) | MUST | 8.5.11 | consumer | skipped | 0 / 1 | - |
| [req-na-002](docs/src/content/docs/specs/openapm-v0.1.md#req-na-002) | MUST | 8.5.11 | consumer | active | 3 / 3 | - |
| [req-na-003](docs/src/content/docs/specs/openapm-v0.1.md#req-na-003) | MUST | 8.5.11 | consumer | active | 2 / 2 | - |
| [req-na-004](docs/src/content/docs/specs/openapm-v0.1.md#req-na-004) | MUST | 8.5.11 | consumer | active | 13 / 13 | tests/fixtures/spec-conformance/native-activation/req-na-004.json |
| [req-na-005](docs/src/content/docs/specs/openapm-v0.1.md#req-na-005) | MUST | 8.5.11 | consumer | active | 2 / 2 | - |
| [req-na-006](docs/src/content/docs/specs/openapm-v0.1.md#req-na-006) | MUST | 8.5.11 | consumer | skipped | 0 / 1 | - |
| [req-na-007](docs/src/content/docs/specs/openapm-v0.1.md#req-na-007) | MUST | 8.5.11 | consumer | active | 2 / 2 | - |
| [req-pl-001](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-001) | MUST | 6.1 | governance | partial | 6 / 7 | - |
| [req-pl-002](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-002) | MUST | 6.2 | governance | active | 3 / 4 | - |
| [req-pl-003](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-003) | MUST | 6.4 | governance | active | 2 / 3 | - |
| [req-pl-004](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-004) | MUST | 6.4 | governance | active | 5 / 6 | - |
| [req-pl-005](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-005) | MUST | 6.5 | governance | active | 3 / 3 | - |
| [req-pl-006](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-006) | MUST | 6.4 | governance | active | 7 / 8 | - |
| [req-pl-007](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-007) | MUST | 6.3.1 | governance | active | 1 / 1 | - |
| [req-pl-008](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-008) | MUST | 6.3.1 | governance | active | 1 / 1 | - |
| [req-pl-009](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-009) | MUST | 6.6 | governance | partial | 2 / 3 | - |
| [req-pl-010](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-010) | MUST | 6.2 | governance | active | 3 / 4 | - |
| [req-pl-011](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-011) | MUST | 6.1.1 | governance | active | 1 / 2 | - |
| [req-pl-012](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-012) | MUST | 6.1.1 | governance | active | 7 / 8 | - |
| [req-pl-013](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-013) | MUST | 6.8 | governance | active | 1 / 1 | - |
| [req-pl-014](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-014) | MUST | 6.8 | governance | active | 8 / 8 | - |
| [req-pl-015](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-015) | MUST | 6.3.5 | governance | active | 1 / 1 | - |
| [req-pl-016](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-016) | MUST | 6.8 | governance | active | 1 / 1 | - |
| [req-pl-017](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-017) | MUST | 6.8 | governance | active | 1 / 1 | - |
| [req-pl-018](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-018) | MUST | 6.3.1 | governance | active | 7 / 7 | - |
| [req-pl-019](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-019) | MUST | 6.8.1 | governance | active | 14 / 14 | - |
| [req-pl-020](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-020) | MUST | 6.8.1 | governance | active | 3 / 3 | - |
| [req-pl-021](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-021) | MUST | 6.1 | governance | active | 5 / 5 | - |
| [req-pl-022](docs/src/content/docs/specs/openapm-v0.1.md#req-pl-022) | MUST | 6.1 | governance | active | 6 / 7 | - |
| [req-pr-001](docs/src/content/docs/specs/openapm-v0.1.md#req-pr-001) | MUST | 8.2 | consumer | active | 1 / 2 | - |
| [req-pr-002](docs/src/content/docs/specs/openapm-v0.1.md#req-pr-002) | MUST | 8.3 | consumer | active | 1 / 2 | - |
| [req-pr-003](docs/src/content/docs/specs/openapm-v0.1.md#req-pr-003) | MUST | 8.3 | consumer | active | 2 / 3 | - |
| [req-pr-004](docs/src/content/docs/specs/openapm-v0.1.md#req-pr-004) | MUST | 7.8 | producer | text-only | 0 / 10 | - |
| [req-pr-005](docs/src/content/docs/specs/openapm-v0.1.md#req-pr-005) | SHOULD | 7.8 | producer | text-only | 0 / 1 | - |
| [req-pr-006](docs/src/content/docs/specs/openapm-v0.1.md#req-pr-006) | MUST | 8.1 | consumer | active | 1 / 1 | - |
| [req-pr-007](docs/src/content/docs/specs/openapm-v0.1.md#req-pr-007) | MUST | 8.1 | consumer | active | 1 / 1 | - |
| [req-pr-008](docs/src/content/docs/specs/openapm-v0.1.md#req-pr-008) | MUST | 8.3.1 | consumer | active | 28 / 28 | - |
| [req-rg-001](docs/src/content/docs/specs/openapm-v0.1.md#req-rg-001) | MUST | 11.3.3 | registry | text-only | 0 / 1 | - |
| [req-rpl-001](docs/src/content/docs/specs/openapm-v0.1.md#req-rpl-001) | MUST | 4.8.1 | consumer | active | 7 / 7 | - |
| [req-rpl-002](docs/src/content/docs/specs/openapm-v0.1.md#req-rpl-002) | MUST | 4.8.1 | consumer | active | 6 / 6 | - |
| [req-rpl-003](docs/src/content/docs/specs/openapm-v0.1.md#req-rpl-003) | MUST | 4.8.1 | consumer | active | 5 / 5 | - |
| [req-rpl-004](docs/src/content/docs/specs/openapm-v0.1.md#req-rpl-004) | MUST | 4.8.1 | consumer | active | 6 / 6 | - |
| [req-rs-001](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-001) | MUST | 7.2 | consumer | partial | 11 / 12 | - |
| [req-rs-002](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-002) | MUST | 7.3 | consumer | active | 2 / 3 | - |
| [req-rs-003](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-003) | MUST | 7.3 | consumer | active | 7 / 8 | - |
| [req-rs-004](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-004) | MUST | 7.5 | consumer | active | 6 / 7 | - |
| [req-rs-005](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-005) | MUST | 7.6 | consumer | active | 2 / 3 | - |
| [req-rs-006](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-006) | MUST | 7.2 | consumer | active | 2 / 3 | - |
| [req-rs-007](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-007) | MUST | 7.3 | consumer | active | 13 / 14 | - |
| [req-rs-008](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-008) | MUST | 7.1 | consumer | active | 6 / 13 | - |
| [req-rs-009](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-009) | MUST | 7.5.1 | consumer | active | 4 / 5 | - |
| [req-rs-010](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-010) | MUST | 7.2 | consumer | active | 2 / 3 | - |
| [req-rs-011](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-011) | MUST | 7.7 | consumer | active | 3 / 4 | - |
| [req-rs-012](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-012) | MUST | 7.7 | consumer | active | 8 / 9 | - |
| [req-rs-013](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-013) | MUST | 7.2 | consumer | active | 1 / 2 | - |
| [req-rs-014](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-014) | MUST | 7.3.1 | consumer | active | 11 / 12 | - |
| [req-rs-015](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-015) | MUST | 7.5 | consumer | partial | 8 / 9 | - |
| [req-rs-016](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-016) | MUST | 7.2 | consumer | active | 18 / 18 | - |
| [req-rs-017](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-017) | MUST | 7.7 | consumer | active | 16 / 17 | - |
| [req-rs-018](docs/src/content/docs/specs/openapm-v0.1.md#req-rs-018) | MUST | 7.4.1 | consumer | active | 15 / 21 | - |
| [req-sc-001](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-001) | MUST | 10.4 | consumer | active | 1 / 2 | - |
| [req-sc-002](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-002) | MUST | 10.9 | consumer | active | 4 / 5 | - |
| [req-sc-003](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-003) | MUST | 10.3 | consumer | active | 6 / 7 | - |
| [req-sc-004](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-004) | MUST | 10.5 | consumer | text-only | 0 / 1 | - |
| [req-sc-005](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-005) | MUST | 10.3 | consumer | active | 7 / 8 | - |
| [req-sc-006](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-006) | MUST | 4.2.3 | consumer | active | 4 / 5 | - |
| [req-sc-007](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-007) | MUST | 10.3 | consumer | active | 3 / 4 | - |
| [req-sc-008](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-008) | SHOULD | 10.3 | consumer | active | 3 / 4 | - |
| [req-sc-009](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-009) | MUST | 10.13 | consumer | active | 10 / 15 | - |
| [req-sc-010](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-010) | MUST | 10.13 | consumer | active | 1 / 2 | - |
| [req-sc-011](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-011) | MUST | 10.14 | consumer | active | 2 / 3 | - |
| [req-sc-012](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-012) | MUST | 10.14 | consumer | active | 1 / 2 | - |
| [req-sc-013](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-013) | MUST | 10.3 | consumer | active | 4 / 4 | - |
| [req-sc-014](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-014) | MUST | 10.15 | consumer | active | 4 / 5 | - |
| [req-sc-015](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-015) | MUST | 10.16 | consumer | active | 7 / 8 | tests/fixtures/spec-conformance/source-plan/req-sc-015.json |
| [req-sc-016](docs/src/content/docs/specs/openapm-v0.1.md#req-sc-016) | MUST | 10.13 | consumer | active | 7 / 7 | - |
| [req-tg-001](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-001) | MUST | 8.4 | consumer | partial | 11 / 12 | - |
| [req-tg-002](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-002) | MUST | 8.5 | consumer | active | 4 / 5 | - |
| [req-tg-003](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-003) | MUST | 8.5 | consumer | active | 2 / 3 | - |
| [req-tg-004](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-004) | MUST | 4.2.1 | consumer | active | 2 / 3 | - |
| [req-tg-005](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-005) | MUST | 8.5 | consumer | active | 21 / 22 | - |
| [req-tg-006](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-006) | MUST | 8.5 | consumer | active | 3 / 3 | - |
| [req-tg-007](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-007) | MUST | 8.5 | consumer | active | 2 / 2 | - |
| [req-tg-008](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-008) | MUST | 8.5.3 | consumer | partial | 15 / 15 | - |
| [req-tg-009](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-009) | MUST | 8.5.1 | consumer | active | 3 / 3 | - |
| [req-tg-010](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-010) | MUST | 8.5.4 | consumer | active | 3 / 4 | - |
| [req-tg-011](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-011) | MUST | 8.5.5 | consumer | active | 5 / 6 | - |
| [req-tg-012](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-012) | MUST | 8.5.6 | consumer | active | 7 / 7 | - |
| [req-tg-013](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-013) | MUST | 8.5.7 | consumer | active | 6 / 8 | - |
| [req-tg-014](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-014) | MUST | 8.5.8 | consumer | active | 2 / 2 | - |
| [req-tg-015](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-015) | MUST | 8.5.1 | consumer | active | 7 / 7 | - |
| [req-tg-016](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-016) | MUST | 8.5.9 | consumer | active | 1 / 2 | - |
| [req-tg-017](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-017) | MUST | 8.5.9 | consumer | active | 2 / 3 | - |
| [req-tg-018](docs/src/content/docs/specs/openapm-v0.1.md#req-tg-018) | MUST | 8.5.10 | consumer | active | 9 / 9 | - |

## Partial conformance

### req-lk-018
- default frozen in CI when a lockfile exists; without a lockfile, resolve normally

### req-mf-005
- amendment-ahead 0.1.87: `kiro`, `grok-build` and `pi` are accepted under `target:`, which v0.1 requires rejecting; every other unregistered value is rejected

### req-mf-016
- amendment-ahead of proposed amendment 0.1.93 (#2818, editor's draft): a local path anchored on its declaring manifest is admitted even outside the project root, where the v0.1 text refuses it; unanchored user-scope input, registry-declared paths, and remote, symlink and destination escapes are refused. The CLI meets 0.1.93 clauses (e)(2) and (e)(4), the clause (e) diagnostic and exit, and the clause (h) disclosure (#6781; (e)(2) #6818); no passing cell yet evidences marketplace classification through marketplace resolution (clause (e)(3)) or frozen anchor recompute (clause (h))

### req-pl-001
- amendment-ahead 0.1.95: user-scope (-g) operations also take an operator-selected policy source, the apm config policy-source key (never APM_POLICY_SOURCE), which replaces discovery and fails closed; pinned by tests/lifecycle/security/test_user_scope_policy_source.py

### req-pl-009
- unknown keys warn and never fail parsing, except in a policy that sets schema_required: true with an accepted $schema pin, which fails closed on any unknown top-level or nested key (vendor-extension keys excepted) and is refused when $schema names a newer policy schema version than APM reads; schema_required without $schema is invalid. A malformed, foreign-kind, unknown-major or null $schema, a major-1 identity with a v prefix or without PATCH whatever its order (req-sid-002 (a)), and a published-form major-1 identity that is not published and orders at or below the newest version APM reads (req-sid-002 (b)) fail closed whether or not schema_required is set; any other well-formed pin, including major 0 and a later major-1 identity in the published form, is accepted (amendment ahead: proposed 0.1.92 and 0.1.100 in the editor's draft; pinned by tests/unit/policy/test_policy_schema_pin.py and tests/unit/policy/test_policy_schema_id_owner.py)

### req-rs-001
- breadth-first traversal in declaration order and fail-closed conflicts are implemented; a package reached through several constraints takes the release of its shallowest, then lexically first, declaration, and the install fails closed when that release misses any declared range, even when another release would satisfy them all (no intersection-pick, clause 1); resolved_by is not recorded

### req-rs-015
- deviation, held for the 1.0.0 final text (amendment 0.1.79): an entry whose dependency reference itself names a registry proxy route (an explicit Artifactory reference) is exempt from the reachability verification even without a consumer proxy configuration, where v0.1 exempts only consumer-configured proxy routes; decided on #5021 and documented by #6057, and pinned by tests/unit/deps/test_github_downloader_single_file_sha.py::TestProxyRouteResidual

### req-tg-001
- amendment-ahead 0.1.94: beside a declared or inferred team target set in a git working copy, a personal harness chosen by a saved choice, config default, home session or home folder deploys outside the lockfile; team targets still activate only by registered predicates

### req-tg-008
- amendment-ahead 0.1.87: `kiro`, `grok-build` and `pi` are accepted as canonical `targets:` tokens, which v0.1 does not register; every other unregistered token is rejected. Amendment-ahead 0.1.89 (INT R-6613): an empty `targets:` list is accepted in a project manifest (a declared empty team) and in a dependency package's manifest (no package-side restriction), where v0.1 requires rejection. A null or empty-string `targets:`, an empty singular `target:` and an empty `targets:` list in a user-scope manifest are still rejected

## Waivers

### req-cf-002
- CONFORMANCE.{md,json} not yet generated in this checkout. Run `uv run python -m tests.spec_conformance.gen_statement`.

### req-lk-018
- Publish-timestamp recording is a publisher-side SHOULD that requires registry interaction to exercise end-to-end. The schema affordance (generated_at) is asserted above; full publisher coverage requires the registry wire conformance module which is not in v0.1 scope.

### req-na-001
- The Claude user-scope route (#3290) qualifies on its human runtime witness; its conformance-statement disclosure follows that witness.

### req-na-006
- The explicit split fallback for Codex, which fails A3, is implemented in #3920; schema-bearing Agent Plugins v1 dependencies stay opaque under req-tg-011.

### req-tg-013
- #3921 activates an Agent Plugin from an intact copy deployed to .agents/plugins/<name>, verified against the lock fingerprint, instead of referencing apm_modules in place; it refuses every plugin-name collision instead of letting a direct dependency win over a transitive one, and records ownership per lock entry rather than in a ledger, so there is no owner to re-point (see test_same_plugin_name_claimants_are_refused). These req-tg-013 clauses await their spec amendment.

