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

    python scripts/seed_replay.py [--seeds FILE] [--only ID ...] [--work DIR]

Exit 0 when every selected seed is ADEQUATE, 1 otherwise, 2 on a setup error.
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
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_SEEDS = REPO / "tests" / "fixtures" / "seed_replay" / "seeds.json"
_FIELDS = ("id", "summary", "pre_fix", "post_fix", "oracle_ref", "cell")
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
    pre_fix: str
    post_fix: str
    oracle_ref: str
    cell: str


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


def load_seeds(path: Path) -> list[Seed]:
    """The rows of *path*; every field is a non-empty string and ids are unique."""
    rows = json.loads(path.read_text(encoding="utf-8"))["seeds"]
    seeds: list[Seed] = []
    for index, row in enumerate(rows):
        missing = [name for name in _FIELDS if not str(row.get(name, "")).strip()]
        if missing:
            raise ValueError(f"seed row {index} misses {', '.join(missing)}")
        if "::" not in row["cell"]:
            raise ValueError(f"seed {row['id']}: cell must be a pytest node id")
        seeds.append(Seed(**{name: str(row[name]) for name in _FIELDS}))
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


def run_variant(tree: Path, cell: str, env: dict[str, str], user: str | None) -> tuple[int, str]:
    """Install *tree* non-editable and run *cell* serially; (rc, first failure line)."""
    if user is not None:
        subprocess.run(["chown", "-R", f"{user}:", str(tree), env["HOME"]], check=True)
    sync = ["uv", "sync", "-q", "--frozen", "--extra", "dev", "--no-editable"]
    run = ["uv", "run", "--no-editable", "--extra", "dev", "python", "-m", "pytest"]
    run += ["-p", "no:cacheprovider", "-p", "no:xdist", "-q", "-rf", cell]
    script = f"cd {shlex.quote(str(tree))} && {shlex.join(sync)} && {shlex.join(run)}"
    done = subprocess.run(
        _as_user(["sh", "-c", script], user), env=env, capture_output=True, text=True
    )
    output = done.stdout + done.stderr
    (tree.parent / f"{tree.name}.log").write_text(output, encoding="utf-8")
    line = next((x.strip() for x in output.splitlines() if x.startswith("E ")), "")
    summary = next((x.strip() for x in reversed(output.splitlines()) if x.strip()), "")
    return done.returncode, line or summary


def replay(seed: Seed, work: Path, user: str | None) -> Outcome:
    home = work / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = scrubbed_env(home)
    results = {}
    for phase, ref in (("pre", seed.pre_fix), ("post", seed.post_fix)):
        tree = work / seed.id / phase
        materialize(seed.oracle_ref, ref, tree)
        results[phase] = run_variant(tree, seed.cell, env, user)
    (pre_rc, pre_line), (post_rc, post_line) = results["pre"], results["post"]
    # A collection or usage error (rc 2-5) is no red: the cell must run and fail.
    return Outcome(seed, pre_rc == 1, post_rc == 0, pre_line, post_line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=Path, default=DEFAULT_SEEDS)
    parser.add_argument("--only", nargs="*", default=None, help="seed ids to replay")
    parser.add_argument("--work", type=Path, default=None, help="scratch directory")
    parser.add_argument("--user", default="nobody", help="unprivileged user when root")
    args = parser.parse_args(argv)
    try:
        seeds = load_seeds(args.seeds)
    except (OSError, ValueError, KeyError) as error:
        print(f"[x] {error}", file=sys.stderr)
        return 2
    if args.only:
        seeds = [seed for seed in seeds if seed.id in set(args.only)]
    user = args.user if hasattr(os, "geteuid") and os.geteuid() == 0 else None
    work = args.work or Path(tempfile.mkdtemp(prefix="seed-replay-"))
    outcomes = [replay(seed, work, user) for seed in seeds]
    for outcome in outcomes:
        print(f"{outcome.seed.id}: {outcome.verdict}")
        print(f"    pre  {outcome.seed.pre_fix[:12]}: {outcome.pre_line}")
        print(f"    post {outcome.seed.post_fix[:12]}: {outcome.post_line}")
    adequate = sum(outcome.verdict == "ADEQUATE" for outcome in outcomes)
    print(f"[i] {adequate}/{len(outcomes)} seeds ADEQUATE (logs under {work})")
    return 0 if adequate == len(outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
