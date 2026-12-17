"""Generate the OpenAPM v0.1 conformance statement.

Reads:
  - build/conformance-coverage.json (written by conftest at collection)
  - docs/.../openapm-v0.1.requirements.yml (manifest)
  - test source files (for waiver/assertion extraction via ast)

Writes:
  - CONFORMANCE.json (canonical, sorted, ASCII-only)
  - CONFORMANCE.md (human-readable, deterministic)

The two files live at repo root like a lockfile so contributors trip
over them. CI gates them with `git diff --exit-code`.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections import defaultdict

from tests.spec_conformance._manifest import (
    ALLOWED_CLASSES,
    COVERAGE_PATH,
    REPO_ROOT,
    SPEC_PATH,
    load_requirements,
)
from tests.spec_conformance._test_kind import BEHAVIORAL

STATUSES = ("active", "partial", "skipped", "xfail", "text-only", "unbound")

CONFORMANCE_JSON = REPO_ROOT / "CONFORMANCE.json"
CONFORMANCE_MD = REPO_ROOT / "CONFORMANCE.md"

SPEC_VERSION = "v0.1.1"
GENERATOR = "gen_statement.py v2"
USER_SCOPE_DISCLOSURE = {
    "manifest_location": "~/.apm/apm.yml",
    "lockfile_location": "~/.apm/apm.lock.yaml",
    "target_capability_declaration": (
        "MCPClientAdapter.supports_user_scope (OpenAPM Target Registry v0.1 implementation profile)"
    ),
}
DEPLOYED_PROMPT_AUDIT = (
    "APM claims the proposed deployed-prompt-audit capability (req-pl-019, req-pl-020), "
    "subject to the pending Section 9.3 amendment process, not adopted-spec approval. "
    "APM's own Consumer deployment implementation supplies the definitions: "
    "project and user scopes follow TargetProfile deployment roots and PrimitiveMapping "
    "formats, including shared native hook settings via native_hook_config. "
    "The target-by-target locations, supported formats, prompt applicability and exclusions "
    "are published in docs/src/content/docs/reference/cli/audit.md. "
    "ContentScanner checks hidden or suspicious Unicode code points that may conceal "
    "instructions, not semantic prompt-injection detection; a clean result is not a "
    "guarantee that prompt text is safe. App SQLite state and unrelated transcripts are "
    "excluded. Detection does not grant execution, ownership or remediation authority."
)
ADDITIVE_AUDIT_POLICY = (
    "APM implements the proposed audit extension to req-pl-022. Each --policy-add "
    "tightens the discovered or explicitly selected base in order. A named source "
    "that cannot load fails the audit. This extension is not adopted."
)
STAGED_REPLACEMENT_RECOVERY = (
    "APM implements the proposed staged-replacement recovery capability (req-lk-023). "
    "Section 9.3 review and public comment remain pending; this source statement "
    "does not establish specification adoption or released CLI support. "
    "The conformance oracles exercise real filesystem state with injected operation "
    "denials. Actual non-admin Windows acceptance is established separately by the "
    "native lifecycle job, not inferred from collection or portable tests."
)


# Requirements APM implements only in part. An otherwise active requirement
# is reported `partial` with this scope statement.
PARTIAL_CONFORMANCE = {
    "req-pl-001": (
        "amendment-ahead 0.1.95: user-scope (-g) operations also take an operator-selected "
        "policy source, the apm config policy-source key (never APM_POLICY_SOURCE), which "
        "replaces discovery and fails closed; pinned by "
        "tests/lifecycle/security/test_user_scope_policy_source.py"
    ),
    "req-rs-001": (
        "breadth-first traversal in declaration order and fail-closed conflicts are implemented; "
        "a package reached through several constraints takes the release of its shallowest, "
        "then lexically first, declaration, and the install fails closed when that release "
        "misses any declared range, even when another release would satisfy them all "
        "(no intersection-pick, clause 1); resolved_by is not recorded"
    ),
    "req-lk-018": (
        "default frozen in CI when a lockfile exists; without a lockfile, resolve normally"
    ),
    # R-AHEAD: the shipped trusted-local behaviour runs ahead of the v0.1 text (#2818).
    "req-mf-016": (
        "amendment-ahead of proposed amendment 0.1.93 (#2818, editor's draft): a local path "
        "anchored on its declaring manifest is admitted even outside the project root, where "
        "the v0.1 text refuses it; unanchored user-scope input, registry-declared paths, and "
        "remote, symlink and destination escapes are refused. The CLI meets 0.1.93 clauses "
        "(e)(2) and (e)(4), the clause (e) diagnostic and exit, and the clause (h) disclosure "
        "(#6781; (e)(2) #6818); no passing cell yet evidences marketplace classification "
        "through marketplace resolution (clause (e)(3)) or frozen anchor recompute (clause (h))"
    ),
    "req-pl-009": (
        "unknown keys warn and never fail parsing, except in a policy that sets "
        "schema_required: true with an accepted $schema pin, which fails closed on any "
        "unknown top-level or nested key (vendor-extension keys excepted) and is refused "
        "when $schema names a newer policy schema version than APM reads; schema_required "
        "without $schema is invalid. A malformed, foreign-kind, unknown-major or null "
        "$schema, a major-1 identity with a v prefix or without PATCH whatever its order "
        "(req-sid-002 (a)), and a published-form major-1 identity that is not published and "
        "orders at or below the newest version APM reads (req-sid-002 (b)) fail closed "
        "whether or not schema_required is set; any other well-formed pin, including major 0 "
        "and a later major-1 identity in the published form, is accepted (amendment ahead: "
        "proposed 0.1.92 and 0.1.100 in the editor's draft; pinned by "
        "tests/unit/policy/test_policy_schema_pin.py and "
        "tests/unit/policy/test_policy_schema_id_owner.py)"
    ),
    "req-rs-015": (
        "deviation, held for the 1.0.0 final text (amendment 0.1.79): an entry whose dependency "
        "reference itself names a registry proxy route (an explicit Artifactory reference) is "
        "exempt from the reachability verification even without a consumer proxy configuration, "
        "where v0.1 exempts only consumer-configured proxy routes; decided on #5021 and "
        "documented by #6057, and pinned by tests/unit/deps/"
        "test_github_downloader_single_file_sha.py::TestProxyRouteResidual"
    ),
    # Amendment-ahead (ruling R-AHEAD): APM ships proposed 0.1.87, 0.1.89 and 0.1.94
    # before adoption.
    "req-mf-005": (
        "amendment-ahead 0.1.87: `kiro`, `grok-build` and `pi` are accepted under `target:`, "
        "which v0.1 requires rejecting; every other unregistered value is rejected"
    ),
    "req-tg-008": (
        "amendment-ahead 0.1.87: `kiro`, `grok-build` and `pi` are accepted as canonical "
        "`targets:` tokens, which v0.1 does not register; every other unregistered token is "
        "rejected. Amendment-ahead 0.1.89 (INT R-6613): an empty `targets:` list is accepted "
        "in a project manifest (a declared empty team) and in a dependency package's manifest "
        "(no package-side restriction), where v0.1 requires rejection. A null or empty-string "
        "`targets:`, an empty singular `target:` and an empty `targets:` list in a user-scope "
        "manifest are still rejected"
    ),
    "req-tg-001": (
        "amendment-ahead 0.1.94: beside a declared or inferred team target set in a git working "
        "copy, a personal harness chosen by a saved choice, config default, home session or home "
        "folder deploys outside the lockfile; team targets still activate only by registered "
        "predicates"
    ),
}


def _ensure_coverage() -> dict[str, list[dict[str, str]]]:
    if not COVERAGE_PATH.exists():
        res = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "tests",
                "--collect-only",
                "-q",
                "-p",
                "no:randomly",
                "--no-header",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if not COVERAGE_PATH.exists():
            sys.stderr.write(res.stderr)
            raise SystemExit(2)
    with COVERAGE_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def _extract_waivers() -> dict[str, list[str]]:
    """Walk test files for `waive("...")` calls and bind them to req ids.

    Uses ast (not regex) so we are robust to formatting.
    """
    waivers: dict[str, list[str]] = defaultdict(list)
    suite_dir = REPO_ROOT / "tests" / "spec_conformance"
    for py in sorted(suite_dir.glob("test_*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            req_ids = []
            for deco in node.decorator_list:
                if (
                    isinstance(deco, ast.Call)
                    and isinstance(deco.func, ast.Attribute)
                    and deco.func.attr == "req"
                ):
                    for a in deco.args:
                        if isinstance(a, ast.Constant) and isinstance(a.value, str):
                            req_ids.append(a.value)
            if not req_ids:
                continue
            for stmt in ast.walk(node):
                if (
                    isinstance(stmt, ast.Call)
                    and isinstance(stmt.func, ast.Name)
                    and stmt.func.id == "waive"
                    and stmt.args
                    and isinstance(stmt.args[0], ast.Constant)
                    and isinstance(stmt.args[0].value, str)
                ):
                    reason = stmt.args[0].value.strip()
                    for rid in req_ids:
                        if reason not in waivers[rid]:
                            waivers[rid].append(reason)
    return waivers


def _aggregate_status(rows: list[dict[str, str]]) -> str:
    """Aggregate only behavioral rows; text/shape tests are not implementation coverage."""
    if not rows:
        return "unbound"
    behavioral = [r for r in rows if r.get("kind") == BEHAVIORAL]
    if behavioral:
        rows = behavioral
    elif any(r["status"] == "active" for r in rows):
        return "text-only"
    statuses = {r["status"] for r in rows}
    if "active" in statuses:
        # A red (xfail) cell beside a green one is partial conformance, never active.
        return "partial" if "xfail" in statuses else "active"
    if "xfail" in statuses:
        return "xfail"
    return "skipped"


def build_json() -> dict:
    coverage = _ensure_coverage()
    waivers = _extract_waivers()
    reqs = load_requirements()
    entries = []
    for r in sorted(reqs, key=lambda x: x.id):
        rows = sorted(coverage.get(r.id, []), key=lambda x: x["test_nodeid"])
        entry = {
            "id": r.id,
            "keyword": r.keyword,
            "section": r.section,
            "conformance_class": r.conformance_class,
            "status": _aggregate_status(rows),
            "tests": [row["test_nodeid"] for row in rows],
            "test_count": len(rows),
            "behavioral_tests": [
                row["test_nodeid"] for row in rows if row.get("kind") == BEHAVIORAL
            ],
        }
        if r.fixture is not None:
            entry["fixture"] = r.fixture
        if r.oracle is not None:
            entry["oracle"] = r.oracle
        if r.id in waivers:
            entry["waivers"] = sorted(waivers[r.id])
        if entry["status"] in ("active", "partial") and r.id in PARTIAL_CONFORMANCE:
            entry["status"] = "partial"
            entry["partial"] = PARTIAL_CONFORMANCE[r.id]
        entries.append(entry)
    by_class = {c: defaultdict(int) for c in ALLOWED_CLASSES}
    for e in entries:
        by_class[e["conformance_class"]][e["status"]] += 1
    summary = {c: {k: by_class[c].get(k, 0) for k in STATUSES} for c in ALLOWED_CLASSES}
    return {
        "spec_version": SPEC_VERSION,
        "generator": GENERATOR,
        "total_requirements": len(entries),
        "summary_by_class": summary,
        "consumer_user_scope": USER_SCOPE_DISCLOSURE,
        "optional_features": {
            "additive-audit-policy": ADDITIVE_AUDIT_POLICY,
            "deployed-prompt-audit": DEPLOYED_PROMPT_AUDIT,
            "staged-replacement-recovery": STAGED_REPLACEMENT_RECOVERY,
        },
        "requirements": entries,
    }


def _md_class_summary(summary: dict) -> str:
    lines = []
    lines.append("| Class | Active | Partial | Skipped | Xfail | Text-only | Unbound |")
    lines.append("|-------|-------:|--------:|--------:|------:|----------:|--------:|")
    for c in ALLOWED_CLASSES:
        s = summary[c]
        lines.append(
            f"| {c.capitalize()} | {s['active']} | {s['partial']} | {s['skipped']} "
            f"| {s['xfail']} | {s['text-only']} | {s['unbound']} |"
        )
    return "\n".join(lines)


def build_md(doc: dict) -> str:
    preamble = (
        f"# OpenAPM Conformance Statement -- {SPEC_VERSION}\n\n"
        f"Generator: {GENERATOR}.\n"
        "Spec: [docs/src/content/docs/specs/openapm-v0.1.md]"
        "(docs/src/content/docs/specs/openapm-v0.1.md)\n\n"
        "This file is generated. Do NOT edit by hand. Run\n"
        "`uv run python -m tests.spec_conformance.gen_statement` to regenerate.\n\n"
        "## Honesty contract\n\n"
        "There is NO automated CI detector for spec-vs-behaviour drift "
        "beyond the four sets enforced by `orphan_check.py`: spec anchors, "
        "manifest entries, Appendix C rows, and `@pytest.mark.req` markers. "
        "A requirement marked `status=active` is exercised by at least one "
        "behavioral assertion: a test that exercises APM itself. A test that "
        "only asserts spec text or fixture shape is classified text/shape by "
        "`tests/spec_conformance/_test_kind.py` and is not implementation "
        "coverage; a requirement with only such tests is `status=text-only`. "
        "A requirement marked `status=skipped` carries a written "
        "waiver below; this is debt, not coverage. A requirement with "
        "`status=xfail` is asserted-but-known-broken. A requirement marked "
        "`status=partial` is exercised behaviorally but implemented only to "
        "the extent its entry under Partial conformance states.\n\n"
        "## Conformance classes\n\n"
        "The coverage summary counts a class as tested only through "
        "behavioral tests. The Registry class (req-rg-001) is bound to a "
        "trust-anchor invariant test in "
        "`tests/spec_conformance/test_registry_reqs.py` that hashes the "
        "committed Registry-archive fixture and compares it with the digest "
        "the paired lockfile advertises (sec.11.3.3); that test checks "
        "fixture shape, so the requirement is reported `text-only`.\n\n"
        "## Repository case rules\n\n"
        "Repository-coordinate segments are case-insensitive for "
        "`github.com`, GitHub Enterprise Cloud hosts ending in `.ghe.com`, "
        "and registry-sourced dependencies (including registry prefixes). "
        "The rule is a fixed function of the recorded host: `GITHUB_HOST` never "
        "changes it, so a GitHub Enterprise Server host keeps exact case. "
        "Local paths, marketplace identities, and every other host remain "
        "case-sensitive. A lockfile entry an earlier APM folded under "
        "`GITHUB_HOST` is read under its declared spelling and rewritten once. "
        "Policy `allow` and `require` matching use the same rule as repository "
        "identity (req-rs-016 clause 3; req-pl-018). Policy `deny` patterns "
        "compare repository-coordinate segments case-insensitively on every host, "
        "so a respelled dependency cannot avoid a deny (req-pl-018 clause (b) "
        "deny-only widening).\n\n"
        "## Default host\n\n"
        "When an `apm.yml` omits `default_host:`, APM's implementation-default "
        "host is the `GITHUB_HOST` environment variable, or `github.com` when "
        "it is unset. When `default_host:` is set, shorthand `owner/repo` "
        "dependencies in that manifest resolve against it, and canonical "
        "normalisation strips only that host when writing entries into the "
        "manifest; every other host keeps its FQDN. Each manifest (the root "
        "and every dependency's own `apm.yml`) uses its own value "
        "(req-mf-009, req-mf-019).\n\n"
        "## GitHub-operated host class\n\n"
        "APM uses req-sc-005 basis (c): `github.com`, every `*.ghe.com` host, "
        "and a GitHub Enterprise Server host only when the `GITHUB_HOST` "
        "environment variable names it form one host class, so the GitHub "
        "credential chain (`GITHUB_APM_PAT_<ORG>`, `GITHUB_APM_PAT`, "
        "`GITHUB_TOKEN`, `GH_TOKEN`) serves each of them. A manifest never "
        "adds a host to the class. Setting `APM_STRICT_HOST_CREDENTIALS` to "
        "`1`, `true`, `yes` or `on` (or any unrecognised value) narrows it: "
        "those environment tokens reach only the configured host "
        "(`GITHUB_HOST`, else `github.com`), and `gh auth token` and "
        "`git credential fill` run for every other host in the class "
        "without inherited GitHub token variables (req-sc-005, req-sc-013).\n\n"
        "## Optional deployed-prompt audit\n\n"
        f"{doc['optional_features']['deployed-prompt-audit']}\n\n"
        "## Proposed additive audit policy\n\n"
        f"{doc['optional_features']['additive-audit-policy']}\n\n"
        "## Proposed staged-replacement recovery\n\n"
        f"{doc['optional_features']['staged-replacement-recovery']}\n\n"
    )
    summary_section = (
        "## Coverage summary\n\n" + _md_class_summary(doc["summary_by_class"]) + "\n\n"
    )
    user_scope = doc["consumer_user_scope"]
    scope_section = (
        "## Consumer user-scope disclosure\n\n"
        f"- Manifest: `{user_scope['manifest_location']}`\n"
        f"- Lockfile: `{user_scope['lockfile_location']}`\n"
        "- Target capability declaration: "
        f"`{user_scope['target_capability_declaration']}`\n\n"
    )
    rows = [
        "## Per-requirement coverage\n",
        "| Req ID | Keyword | Sec | Class | Status | Behavioral / tests | Oracle |",
        "|--------|---------|----:|-------|--------|-------------------:|--------|",
    ]
    for e in doc["requirements"]:
        rows.append(
            f"| [{e['id']}](docs/src/content/docs/specs/openapm-v0.1.md#{e['id']}) "
            f"| {e['keyword']} | {e['section']} | {e['conformance_class']} "
            f"| {e['status']} | {len(e['behavioral_tests'])} / {e['test_count']} "
            f"| {e.get('oracle', '-')} |"
        )
    table = "\n".join(rows) + "\n\n"
    waivers_section = ["## Waivers\n"]
    for e in doc["requirements"]:
        if "waivers" in e:
            waivers_section.append(f"### {e['id']}")
            for w in e["waivers"]:
                waivers_section.append(f"- {w}")
            waivers_section.append("")
    waivers_md = "\n".join(waivers_section) + "\n"
    partial_section = ["## Partial conformance\n"]
    for e in doc["requirements"]:
        if "partial" in e:
            partial_section.extend([f"### {e['id']}", f"- {e['partial']}", ""])
    partial_md = "\n".join(partial_section) + "\n"
    return preamble + scope_section + summary_section + table + partial_md + waivers_md


def _is_ascii(text: str) -> bool:
    return all(ord(c) == 0x09 or ord(c) == 0x0A or 0x20 <= ord(c) <= 0x7E for c in text)


def write_outputs() -> None:
    doc = build_json()
    json_text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    md_text = build_md(doc)
    if not _is_ascii(json_text):
        raise SystemExit("gen_statement: JSON contains non-ASCII bytes")
    if not _is_ascii(md_text):
        raise SystemExit("gen_statement: MD contains non-ASCII bytes")
    CONFORMANCE_JSON.write_text(json_text, encoding="ascii", newline="\n")
    CONFORMANCE_MD.write_text(md_text, encoding="ascii", newline="\n")
    print(f"[+] wrote {CONFORMANCE_JSON.name} and {CONFORMANCE_MD.name}")


def main() -> int:
    # F11 honesty: refuse to generate if spec anchors disagree with the
    # manifest. The orphan_check is the canonical gate, so we run it.
    res = subprocess.run(
        [sys.executable, "-m", "tests.spec_conformance.orphan_check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        sys.stderr.write(res.stderr)
        sys.stderr.write(
            "\n[x] gen_statement refuses to write while orphan_check fails. "
            "Fix the 4-way bind first.\n"
        )
        return 1
    sanity = SPEC_PATH.read_text(encoding="utf-8").count('<a id="req-')
    if sanity == 0:
        sys.stderr.write("[x] spec has zero req anchors; aborting\n")
        return 1
    write_outputs()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
