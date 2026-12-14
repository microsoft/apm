# #6332 baseline (origin/main 743c217, apm 0.40.4)

Repeat `apm install` wall time, 1 warm-up then 5 runs, Linux, uv venv,
SSL_CERT_DIR and CI unset (both disable the verified-state record).

| World | Dependency | Median | Runs (s) | Fast path decision | Verdict record |
|---|---|---|---|---|---|
| (a) subdirectory skill | github/awesome-copilot/skills/acquire-codebase-knowledge | 1.318 s | 1.489 1.265 1.318 1.312 1.424 | full run (virtual package) diff_apply.py:257 | no record (content a hit cannot prove) verdict_record.py:563 |
| (b) marketplace plugin | a11ied@awesome-copilot (hypothesi/a11ied/packages/skills, agent_plugin) | 1.345 s | 1.381 1.421 1.312 1.345 1.248 | full run (native plugin) diff_apply.py:552 | no attestation (native plugin warning) |
| (c) plain repo control | danielmeppiel/apm-update-repro | 0.965 s | 0.965 0.954 1.031 0.938 0.995 | no-op (verified-state record) | hit |

Gates that refuse virtual / marketplace rows on main:

- diff_apply.py:247-249 `_plan_packages`: "marketplace source" (discovered_via / marketplace_plugin_name)
- diff_apply.py:256-258 `_plan_packages`: "virtual package"
- diff_apply.py:763-767 `try_apply`: "locked marketplace root" (#5669)
- diff_apply.py:967 `_refuse_unproven_edges`: manifest `name@marketplace` edge
- verdict_record.py:563 `_provable_row`: virtual_path or source -> no record
- verdict_record.py:600 `_deployed_intact`: package copy path from repo_url only
- noop_diff.py:87 `_copies_valid` (no caller on main)

(b) is a native plugin; native plugin registration is a separate full-run phase
and stays refused. The marketplace world for STEP 3 uses a marketplace entry
that deploys as a package (not a native plugin).
