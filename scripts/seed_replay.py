"""Seed replay: does the NEW law or oracle catch each escaped defect at its pre-fix SHA?

Each row of ``tests/fixtures/seed_replay/seeds.json`` names one escaped defect
(a *seed*), the SHA before its fix, the SHA after it, the ref whose test tree
holds the new law/oracle cell, and that cell's pytest node id. A seed counts as
ADEQUATE only when that NEW cell, run from the oracle ref's tests against the
pre-fix ``src/``, is RED, and against the post-fix ``src/`` is GREEN. The
seed's own old regression cell never counts: it was written after the fact.

Each variant is a fresh tree: the oracle ref's checkout with ``src/`` replaced
by the variant's ``src/``, installed non-editable (the build users run) into
its own venv. Runs are serial, drop every ``GIT_*`` variable, and run as an
unprivileged user when started as root (``--user``, default ``nobody``), so
root-only file access never turns a cell green.

A row's ``status`` is ``blocking``, ``dry-run`` or ``pending-law:<A|B|C|R2|R4>``.
A pending row waits for its law: its ``cells`` and ``oracle_ref`` are filled in
by the law's owner, it is skipped unless ``--include-pending``, and it never
fails the run. A ``dry-run`` row runs an existing hand-written cell
(``carrier: legacy``): it proves the runner's mechanics, never acceptance.
``reference_cells`` name the seed's original cell, for reading only.
``oracle_ref`` defaults to ``HEAD`` (the engine branch this runs on).

    python scripts/seed_replay.py [--seeds FILE] [--only ID ...] [--include-pending]

Exit 0 when every counted seed is ADEQUATE, 1 otherwise, 2 on a setup error.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_SEEDS = REPO / "tests" / "fixtures" / "seed_replay" / "seeds.json"
_FIELDS = ("id", "summary", "seed_class", "law", "status", "pre_fix", "fix")
_STATUSES = ("blocking", "dry-run")
_LAWS = ("A", "B", "C", "R2", "R4", "oracle", "remedy")
# Kept from the caller's environment; everything else (every GIT_* variable
# included) is dropped. The CA and proxy settings let uv reach the index.
_PASSTHROUGH = (
    "PATH",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
)


@dataclass(frozen=True)
class Seed:
    id: str
    summary: str
    seed_class: str
    law: str
    status: str
    pre_fix: str
    fix: str
    cells: tuple[str, ...]
    reference_cells: tuple[str, ...] = ()
    carrier: str = "law"
    oracle_ref: str = "HEAD"
    expected_red: str = ""
    notes: str = ""

    @property
    def counted(self) -> bool:
        return self.status in _STATUSES


@dataclass(frozen=True)
class Outcome:
    seed: Seed
    pre_red: bool
    post_green: bool
    pre_line: str
    post_line: str

    @property
    def verdict(self) -> str:
        if self.pre_red and self.post_green:
            return "ADEQUATE"
        if not self.pre_red:
            return "MISSED (green before the fix)"
        return "BROKEN (red after the fix)"


def _row_problem(row: dict) -> str | None:
    missing = [name for name in _FIELDS if not str(row.get(name, "")).strip()]
    if missing:
        return f"misses {', '.join(missing)}"
    status = row["status"]
    pending = status.startswith("pending-law:") and status.split(":", 1)[1] in _LAWS
    if status not in _STATUSES and not pending:
        return f"status {status!r} is not blocking, dry-run or pending-law:<law>"
    if row["law"] not in _LAWS:
        return f"law {row['law']!r} is not one of {', '.join(_LAWS)}"
    cells = row.get("cells") or []
    if not all(isinstance(c, str) and "::" in c for c in cells):
        return "cells must list pytest node ids"
    if status in _STATUSES and not cells:
        return "a counted row needs its law/oracle cells"
    if status == "dry-run" and row.get("carrier") != "legacy":
        return "a dry-run row runs a legacy carrier cell (carrier: legacy)"
    return None


def load_seeds(path: Path) -> list[Seed]:
    """The rows of *path*: required fields set, a known status and law, unique ids."""
    rows = json.loads(path.read_text(encoding="utf-8"))["seeds"]
    seeds: list[Seed] = []
    for index, row in enumerate(rows):
        problem = _row_problem(row)
        if problem:
            raise ValueError(f"seed row {index} ({row.get('id', '?')}) {problem}")
        optional = {
            name: str(row[name])
            for name in ("oracle_ref", "expected_red", "notes", "carrier")
            if row.get(name)
        }
        fields = {name: str(row[name]) for name in _FIELDS}
        cells = tuple(row.get("cells") or ())
        reference = tuple(row.get("reference_cells") or ())
        seeds.append(Seed(**fields, cells=cells, reference_cells=reference, **optional))
    ids = [seed.id for seed in seeds]
    duplicates = sorted({seed_id for seed_id in ids if ids.count(seed_id) > 1})
    if duplicates:
        raise ValueError(f"duplicate seed ids: {', '.join(duplicates)}")
    return seeds


def scrubbed_env(home: Path) -> dict[str, str]:
    """The child environment: the pass-through allowlist, a private HOME, no GIT_*."""
    env = {name: os.environ[name] for name in _PASSTHROUGH if name in os.environ}
    env.update(
        HOME=str(home),
        UV_CACHE_DIR=str(home / "uv-cache"),
        UV_SYSTEM_CERTS="1",
        APM_E2E_TESTS="1",
        # The cells may commit; an identity that is not a GIT_* variable.
        EMAIL="seed-replay@example.invalid",
    )
    return env


def _git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(REPO), *args], check=True, capture_output=True).stdout


def _extract(ref: str, dest: Path, paths: tuple[str, ...] = ()) -> None:
    with tempfile.TemporaryFile() as archive:
        archive.write(_git("archive", "--format=tar", ref, *paths))
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            tar.extractall(dest, filter="data")


def materialize(oracle_ref: str, src_ref: str, dest: Path) -> None:
    """The oracle ref's tree with ``src/`` taken from *src_ref*, as its own git repo."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    _extract(oracle_ref, dest)
    shutil.rmtree(dest / "src")
    _extract(src_ref, dest, ("src",))
    ident = ["-c", "user.name=seed-replay", "-c", "user.email=seed-replay@example.invalid"]
    ident += ["-c", "commit.gpgsign=false"]
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    for args in (["init", "-q"], ["add", "-A"], [*ident, "commit", "-qm", "seed replay"]):
        subprocess.run(["git", "-C", str(dest), *args], check=True, capture_output=True, env=env)


def _as_user(command: list[str], user: str | None) -> list[str]:
    if user is None:
        return command
    return ["su", "-s", "/bin/sh", user, "-c", shlex.join(command)]


def run_variant(
    tree: Path, cells: tuple[str, ...], env: dict[str, str], user: str | None
) -> tuple[int, str, str]:
    """Install *tree* non-editable and run *cells* serially; (rc, first failure line, output)."""
    if user is not None:
        subprocess.run(["chown", "-R", f"{user}:", str(tree), env["HOME"]], check=True)
    sync = ["uv", "sync", "-q", "--frozen", "--extra", "dev", "--no-editable"]
    run = ["uv", "run", "--no-editable", "--extra", "dev", "python", "-m", "pytest"]
    run += ["-p", "no:cacheprovider", "-p", "no:xdist", "-q", "-rf", *cells]
    script = f"cd {shlex.quote(str(tree))} && {shlex.join(sync)} && {shlex.join(run)}"
    done = subprocess.run(
        _as_user(["sh", "-c", script], user), env=env, capture_output=True, text=True
    )
    output = done.stdout + done.stderr
    (tree.parent / f"{tree.name}.log").write_text(output, encoding="utf-8")
    line = next((x.strip() for x in output.splitlines() if x.startswith("E ")), "")
    summary = next((x.strip() for x in reversed(output.splitlines()) if x.strip()), "")
    return done.returncode, line or summary, output


def replay(seed: Seed, work: Path, user: str | None) -> Outcome:
    home = work / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = scrubbed_env(home)
    results = {}
    for phase, ref in (("pre", seed.pre_fix), ("post", seed.fix)):
        tree = work / seed.id / phase
        materialize(seed.oracle_ref, ref, tree)
        results[phase] = run_variant(tree, seed.cells, env, user)
    (pre_rc, pre_line, pre_out), (post_rc, post_line, _) = results["pre"], results["post"]
    # A collection or usage error (rc 2-5) is no red: the cell must run and fail,
    # for the reason the row names when it names one.
    pre_red = pre_rc == 1 and (not seed.expected_red or seed.expected_red in pre_out)
    return Outcome(seed, pre_red, post_rc == 0, pre_line, post_line)


def select(seeds: list[Seed], only: list[str] | None, *, include_pending: bool) -> list[Seed]:
    """The rows to replay: *only* by id, else the counted rows (plus pending with
    *include_pending*); a row whose law cell is not written yet is never run."""
    chosen = []
    for seed in seeds:
        if only and seed.id not in only:
            continue
        if not seed.cells:
            print(f"{seed.id}: NO CELL YET ({seed.status})")
        elif not only and not seed.counted and not include_pending:
            print(f"{seed.id}: SKIPPED ({seed.status})")
        else:
            chosen.append(seed)
    return chosen


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=Path, default=DEFAULT_SEEDS)
    parser.add_argument("--only", nargs="*", default=None, help="seed ids to replay")
    parser.add_argument("--work", type=Path, default=None, help="scratch directory")
    parser.add_argument("--user", default="nobody", help="unprivileged user when root")
    parser.add_argument(
        "--include-pending", action="store_true", help="also replay pending-law rows"
    )
    args = parser.parse_args(argv)
    try:
        seeds = load_seeds(args.seeds)
    except (OSError, ValueError, KeyError) as error:
        print(f"[x] {error}", file=sys.stderr)
        return 2
    seeds = select(seeds, args.only, include_pending=args.include_pending)
    user = args.user if hasattr(os, "geteuid") and os.geteuid() == 0 else None
    work = args.work or Path(tempfile.mkdtemp(prefix="seed-replay-"))
    outcomes = []
    for seed in seeds:
        started = time.monotonic()
        outcome = replay(seed, work, user)
        outcomes.append(outcome)
        print(f"{seed.id}: {outcome.verdict} [{seed.status}, {time.monotonic() - started:.0f}s]")
        print(f"    pre  {seed.pre_fix[:12]}: {outcome.pre_line}")
        print(f"    post {seed.fix[:12]}: {outcome.post_line}")
    counted = [outcome for outcome in outcomes if outcome.seed.counted]
    adequate = sum(outcome.verdict == "ADEQUATE" for outcome in counted)
    print(f"[i] {adequate}/{len(counted)} counted seeds ADEQUATE (logs under {work})")
    return 0 if adequate == len(counted) else 1


if __name__ == "__main__":
    sys.exit(main())
