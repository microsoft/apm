# Prune generated-graph seed 628739199 on main 743c2170

Verdict: RED on microsoft/apm 743c2170736225e626225f2b04869e7342b3a547 (v0.40.4).
Inherited main defect, not introduced by 4c017b2d.

## Seed pin (local-only, not committed)

The test has no seed env var. The last chunk ([7]) draws one
SystemRandom run seed. Local scratch edit (reverted after the runs):

    -        run_seed = random.SystemRandom().randrange(1_000_000, 2**31)
    +        run_seed = int(os.environ.get("QL_RUN_SEED") or random.SystemRandom().randrange(1_000_000, 2**31))

## Command

    uv sync --extra dev
    QL_RUN_SEED=628739199 uv run --extra dev pytest \
      "tests/integration/test_prune_generated_local_graphs.py::test_prune_never_deletes_a_declared_package_on_generated_graphs[7]" \
      -p no:cacheprovider -s -q -p no:randomly

The test drives the CLI in-process (click CliRunner); no apm binary needed.

## Result (4 runs: 1 + 3 determinism, all identical)

    generated-graph run seed: 628739199
    seeds: 27, install refused: 0, root removed: 10/10, converged: 25, rows compared: 107/108
    AssertionError: 1 failing seed(s):
    seed 628739199: install --no-frozen after prune changed ["p7: {'repo_url': '_local/p7', 'depth': 3, 'is_dev': None, 'resolved_by': '_local/p3', 'declaring_parent': 'local:vendor/p3', 'local_path': '../../vendor/p7', 'anchored_local_path': 'vendor/p7'} -> {'repo_url': '_local/p7', 'depth': 2, 'is_dev': None, 'resolved_by': '_local/p6', 'declaring_parent': './vendor/p6', 'local_path': '../../vendor/p7', 'anchored_local_path': 'vendor/p7'}"]
    1 failed in 17.68s / 13.88s / 12.77s / 13.02s

Only seed 628739199 fails; the 26 fixed seeds in chunk 7 (175..199, 1057546234) pass.
Matches CI run 49379779721 job 151976239227 on 4c017b2d exactly.
