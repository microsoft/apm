#!/usr/bin/env python3
"""Build and validate the #6279 per-release budget assets.

``build`` merges each population's ``ci_bench report --budget`` result into
``perf-budget-<tag>.json`` and ``.md`` (``-rerun`` for the one rerun).
``validate`` is the upload job's gate. It runs before ``gh release upload``
and fails closed on:

- a file name other than the two expected names;
- a file over the size cap;
- any non-ASCII byte;
- anything that looks like a credential;
- a JSON key outside the schema;
- a tag other than the release tag.

Usage::

    python scripts/perf/release_budget_asset.py build --tag v0.42.0 --previous 0.41.0 \
        --attempt 1 --run-id 123 --results results/ --out asset/
    python scripts/perf/release_budget_asset.py validate --tag v0.42.0 --attempt 1 asset/
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SCHEMA = "apm-perf-budget/1"
MAX_BYTES = 512 * 1024
POPULATION_RE = re.compile(r"^(linux|macos)-(pypi|binary)$")
# Every judged run covers all four; a missing one is VOID and visible, never dropped.
REQUIRED_POPULATIONS = ("linux-binary", "linux-pypi", "macos-binary", "macos-pypi")
MISSING = "VOID: no judged result (the measurement failed; see the run log)"
TAG_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+([a-z0-9.+-]*)?$")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+([a-z0-9.+-]*)?$")
TOP_KEYS = {"schema", "tag", "previous", "attempt", "run_id", "populations"}
POPULATION_KEYS = {"exit", "instrument", "release", "budget"}
# Credential shapes: a hit fails the upload, whatever the context.
TOKEN_RE = re.compile(
    r"gh[opsur]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|pypi-[A-Za-z0-9_-]{20,}"
    r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|(?i:bearer\s+[A-Za-z0-9._~+/=-]{20,})"
)


class AssetError(ValueError):
    """An asset the upload job must refuse."""


def names(tag: str, attempt: int) -> tuple[str, str]:
    stem = f"perf-budget-{tag}" + ("-rerun" if attempt == 2 else "")
    return f"{stem}.json", f"{stem}.md"


def _missing() -> dict:
    return {"exit": 1, "instrument": None, "release": None, "budget": {"missing": MISSING}}


def build(
    tag: str, previous: str, attempt: int, run_id: str, results: Path, out: Path
) -> list[str]:
    """One JSON and one markdown asset from ``<results>/perf-budget-result-<pop>/``.

    Every required population is in the asset; one without a judged result is
    VOID with MISSING. Returns the populations that had no judged result.
    """
    populations, sections, missing = {}, [], []
    for population in REQUIRED_POPULATIONS:
        directory = results / f"perf-budget-result-{population}"
        if not (directory / "result.json").is_file() or not (directory / "exit-code").is_file():
            populations[population] = _missing()
            sections.append(f"## {population} (VOID)\n\n{MISSING}\n")
            missing.append(population)
            continue
        report = json.loads((directory / "result.json").read_text(encoding="utf-8"))
        meta = report.get("meta", {})
        code = int((directory / "exit-code").read_text(encoding="utf-8").strip())
        populations[population] = {
            "exit": code,
            "instrument": meta.get("instrument"),
            "release": meta.get("release"),
            "budget": meta.get("budget"),
        }
        summary = (directory / "summary.md").read_text(encoding="utf-8")
        sections.append(f"## {population} (exit {code})\n\n{summary}")
    document = {
        "schema": SCHEMA,
        "tag": tag,
        "previous": previous,
        "attempt": attempt,
        "run_id": run_id,
        "populations": populations,
    }
    json_name, md_name = names(tag, attempt)
    out.mkdir(parents=True, exist_ok=True)
    (out / json_name).write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    header = (
        f"# Performance budget: {tag} vs {previous} (attempt {attempt})\n\n"
        "A red check is a budget gap, not a failed release.\n\n"
    )
    (out / md_name).write_text(header + "\n".join(sections), encoding="utf-8")
    return missing


def _scan(name: str, data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise AssetError(f"{name}: {len(data)} bytes > {MAX_BYTES}")
    if any(byte > 0x7E or (byte < 0x20 and byte not in (0x09, 0x0A, 0x0D)) for byte in data):
        raise AssetError(f"{name}: not printable ASCII")
    text = data.decode("ascii")
    if TOKEN_RE.search(text):
        raise AssetError(f"{name}: contains a credential-shaped string")
    return text


def _strings(value: object):
    """Every decoded string in a JSON value: dict keys, values and list items."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value


def _scan_decoded(name: str, document: object) -> None:
    """The raw-byte scan misses JSON escapes (``\\u0067hp_``): check what they decode to."""
    for text in _strings(document):
        if any(not (0x20 <= ord(ch) <= 0x7E or ch in "\t\n\r") for ch in text):
            raise AssetError(f"{name}: a decoded string is not printable ASCII")
        if TOKEN_RE.search(text):
            raise AssetError(f"{name}: a decoded string contains a credential-shaped string")


def _check_document(document: object, tag: str, attempt: int) -> None:
    if not isinstance(document, dict) or set(document) != TOP_KEYS:
        raise AssetError(f"top-level keys must be exactly {sorted(TOP_KEYS)}")
    if document["schema"] != SCHEMA or document["tag"] != tag or not TAG_RE.match(tag):
        raise AssetError(f"schema or tag mismatch: {document['schema']} {document['tag']}")
    if document["attempt"] != attempt or not VERSION_RE.match(str(document["previous"])):
        raise AssetError("attempt or previous version mismatch")
    if not str(document["run_id"]).isdigit():
        raise AssetError("run_id must be digits")
    populations = document["populations"]
    if not isinstance(populations, dict) or set(populations) != set(REQUIRED_POPULATIONS):
        raise AssetError(f"populations must be exactly {', '.join(REQUIRED_POPULATIONS)}")
    for key, value in populations.items():
        if not POPULATION_RE.match(key) or not isinstance(value, dict):
            raise AssetError(f"unknown population {key!r}")
        if set(value) != POPULATION_KEYS or not isinstance(value["exit"], int):
            raise AssetError(f"{key}: keys must be exactly {sorted(POPULATION_KEYS)}")


def validate(directory: Path, tag: str, attempt: int) -> list[Path]:
    """The two asset paths, or AssetError for anything the upload must refuse."""
    expected = set(names(tag, attempt))
    found = {p.name for p in directory.iterdir()}
    if found != expected:
        raise AssetError(f"files must be exactly {sorted(expected)}, found {sorted(found)}")
    json_name, md_name = names(tag, attempt)
    document = json.loads(_scan(json_name, (directory / json_name).read_bytes()))
    _scan_decoded(json_name, document)
    _check_document(document, tag, attempt)
    _scan(md_name, (directory / md_name).read_bytes())
    return [directory / json_name, directory / md_name]


def pending(files: list[Path], published: Path) -> list[Path]:
    """The validated *files* still to upload; a published one is final.

    A re-run of a failed upload job sends only the missing file. A file already
    published must match byte for byte: it is never replaced.
    """
    todo = []
    for path in files:
        existing = published / path.name
        if not existing.is_file():
            todo.append(path)
        elif existing.read_bytes() != path.read_bytes():
            raise AssetError(f"{path.name} is already published with other content: never replaced")
    return todo


def published_by(json_path: Path, run_id: str) -> bool:
    """Whether the validated asset at *json_path* was built by workflow run *run_id*.

    A retried upload job of the same run finds its own files already attached;
    the run id inside them proves they are this run's, not another run's.
    """
    document = json.loads(json_path.read_text(encoding="utf-8"))
    return str(document.get("run_id")) == str(run_id) and str(run_id).isdigit()


# -- the one rerun: refuse before benchmarking, carry settled populations -----------


def preflight(
    tag: str,
    attempt: int,
    assets: set[str],
    previous: str,
    prior_run_id: str = "",
    attempt1: dict | None = None,
) -> str:
    """The baseline to bench against, or AssetError before any benchmark runs.

    A published attempt is final: its assets are never replaced. The one rerun
    needs the release's attempt-1 asset, written by *prior_run_id* for this tag,
    with a rerunnable cell, and it keeps attempt 1's baseline.
    """
    if not TAG_RE.match(tag):
        raise AssetError(f"refusing tag {tag!r}")
    published = sorted(set(names(tag, attempt)) & assets)
    if published:
        raise AssetError(f"attempt {attempt} is final: {', '.join(published)} already published")
    if attempt == 1:
        return previous
    if set(names(tag, 1)) - assets or attempt1 is None:
        raise AssetError(f"no published attempt-1 asset for {tag}: nothing to rerun")
    _check_document(attempt1, tag, 1)
    if str(attempt1["run_id"]) != prior_run_id:
        raise AssetError(
            f"prior_run_id {prior_run_id} is not the run that published attempt 1 "
            f"({attempt1['run_id']})"
        )
    if previous and previous != attempt1["previous"]:
        raise AssetError(f"the rerun keeps attempt 1's baseline {attempt1['previous']}")
    if not any((p.get("budget") or {}).get("rerun") for p in attempt1["populations"].values()):
        raise AssetError("no cell of attempt 1 is INCONCLUSIVE: a rerun is refused")
    return attempt1["previous"]


def carry(attempt1: dict, population: str, out: Path, prior: Path) -> str:
    """How the rerun judges *population*: "rerun" (writes *prior*) or "carry".

    A population with no rerunnable cell keeps its attempt-1 result unchanged in
    *out*; only populations with a rerunnable cell are judged again, against it.
    """
    earlier = attempt1["populations"].get(population)
    if earlier is None:
        return "fresh"
    if (earlier.get("budget") or {}).get("rerun"):
        prior.write_text(json.dumps({"meta": {"budget": earlier["budget"]}}), encoding="utf-8")
        return "rerun"
    out.mkdir(parents=True, exist_ok=True)
    meta = {key: earlier[key] for key in ("instrument", "release", "budget")}
    (out / "result.json").write_text(json.dumps({"meta": meta}), encoding="utf-8")
    (out / "exit-code").write_text(f"{earlier['exit']}\n", encoding="utf-8")
    (out / "summary.md").write_text(
        f"Carried forward unchanged from attempt 1 (run {attempt1['run_id']}): no cell to rerun.\n",
        encoding="utf-8",
    )
    return "carry"


# -- the #6272 scorecard row (criterion 8) -------------------------------------------

SCORECARD_MARKER = "<!-- apm-perf-budget-scorecard:v1 -->"
_SCORECARD_HEAD = (
    f"{SCORECARD_MARKER}\n"
    "### Criterion 8: release performance budget (#6279)\n\n"
    "Paired CPU p50 new/previous per gated cell, with T and the verdict. "
    "Red is a budget gap, not a failed release. Method: "
    "https://microsoft.github.io/apm/reference/performance-budget/\n\n"
    "| release | attempt | verdict | cells | run |\n"
    "|---|---|---|---|---|\n"
)
_ROW_RE = re.compile(r"^\| (v[0-9][^ |]*) vs [0-9][^ |]* \| ([12]) \|")


_MD_ESCAPES = {"\\": "\\\\", "|": "\\|", "[": "\\[", "]": "\\]", "`": "\\`", "*": "\\*", "_": "\\_"}


def _md(text: object) -> str:
    """*text* as inert table-cell text: one line, no pipes, links, HTML or emphasis."""
    value = " ".join(str(text).split()).replace("&", "&amp;")
    value = value.replace("<", "&lt;").replace(">", "&gt;")
    return "".join(_MD_ESCAPES.get(ch, ch) for ch in value)


def _population_verdict(population: dict) -> str:
    if (population.get("budget") or {}).get("missing"):
        return "VOID (no judged result)"
    cells = (population.get("budget") or {}).get("cells") or []
    verdicts = {c.get("verdict") for c in cells}
    if not cells:
        return "VOID"
    for verdict in ("FAIL", "VOID"):
        if verdict in verdicts:
            return verdict
    # The report's exit is the measurement's own verdict: a failed sample, an oracle
    # mismatch or too few samples exit 1 while every cell may still read PASS.
    if population.get("exit") not in (0, 3):
        return f"VOID (report exit {population.get('exit')})"
    if (population.get("budget") or {}).get("rerun"):
        return "INCONCLUSIVE (rerun due)"
    return "PASS" if verdicts <= {"PASS", "REPORTED"} else "INCONCLUSIVE"


def _cell_text(cell: dict) -> str:
    p50 = "-" if cell.get("p50") is None else f"{cell['p50']:.3f}"
    t = "no T" if cell.get("t") is None else f"T {cell['t']:.0%}"
    journey = str(cell.get("cell", "?")).split("/")[1:2] or ["?"]
    return f"{journey[0]} {p50} ({t}) {cell.get('verdict')}"


def scorecard_row(document: dict, run_url: str) -> str:
    """One table row for a validated asset document."""
    verdicts, cells = [], []
    for name in REQUIRED_POPULATIONS:
        population = document["populations"].get(name) or _missing()
        verdicts.append(_md(f"{name} {_population_verdict(population)}"))
        gated = [
            _md(_cell_text(c))
            for c in (population.get("budget") or {}).get("cells") or []
            if c.get("verdict") != "REPORTED"
        ]
        cells.append(f"{_md(name)}: {'; '.join(gated) or '-'}")
    return (
        f"| {document['tag']} vs {document['previous']} | {document['attempt']} "
        f"| {'; '.join(verdicts)} | {'<br>'.join(cells)} | [{document['run_id']}]({run_url}) |"
    )


def scorecard(existing: str, document: dict, run_url: str) -> str:
    """The comment body: *existing*'s rows with this tag and attempt's row upserted."""
    rows = {}
    for line in existing.splitlines() if existing.startswith(SCORECARD_MARKER) else []:
        if match := _ROW_RE.match(line):
            rows[(match.group(1), match.group(2))] = line
    rows[(document["tag"], str(document["attempt"]))] = scorecard_row(document, run_url)

    def order(key: tuple[str, str]) -> tuple:
        version = re.findall(r"[0-9]+", key[0])[:3]
        return (*(-int(x) for x in version), key[1])

    return _SCORECARD_HEAD + "\n".join(rows[k] for k in sorted(rows, key=order)) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="release_budget_asset.py")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build")
    v = sub.add_parser("validate")
    for p in (b, v):
        p.add_argument("--tag", required=True)
        p.add_argument("--attempt", type=int, choices=(1, 2), required=True)
    b.add_argument("--previous", required=True)
    b.add_argument("--run-id", required=True)
    b.add_argument("--results", required=True)
    b.add_argument("--out", required=True)
    v.add_argument("directory")
    f = sub.add_parser("preflight", help="the baseline, or refuse before benchmarking")
    f.add_argument("--tag", required=True)
    f.add_argument("--attempt", type=int, choices=(1, 2), required=True)
    f.add_argument("--assets", required=True, help="file: the release's asset names")
    f.add_argument("--previous", default="")
    f.add_argument("--prior-run-id", default="")
    f.add_argument("--attempt1", default=None, help="the release's attempt-1 JSON")
    c = sub.add_parser("carry", help="rerun or carry forward one population")
    c.add_argument("--population", required=True)
    c.add_argument("--attempt1", required=True)
    c.add_argument("--out", required=True)
    c.add_argument("--prior", required=True)
    o = sub.add_parser("published-by", help="exit 0 when the asset JSON was built by --run-id")
    o.add_argument("--run-id", required=True)
    o.add_argument("json_path")
    u = sub.add_parser("pending", help="the validated files a (re-run) upload still sends")
    u.add_argument("--published", required=True, help="dir with this release's copies")
    u.add_argument("files", nargs="+")
    sc = sub.add_parser("scorecard", help="the #6272 comment body with this run's row upserted")
    sc.add_argument("--tag", required=True)
    sc.add_argument("--attempt", type=int, choices=(1, 2), required=True)
    sc.add_argument("--run-url", required=True)
    sc.add_argument("--existing", required=True, help="file with the current comment body")
    sc.add_argument("directory")
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            missing = build(
                args.tag, args.previous, args.attempt, args.run_id, Path(args.results),
                Path(args.out),
            )  # fmt: skip
            print(f"complete={'false' if missing else 'true'}")
        elif args.command == "preflight":
            assets = set(Path(args.assets).read_text(encoding="utf-8").split())
            attempt1 = (
                json.loads(Path(args.attempt1).read_text(encoding="utf-8"))
                if args.attempt1
                else None
            )
            print(
                preflight(
                    args.tag, args.attempt, assets, args.previous, args.prior_run_id, attempt1
                )
            )
        elif args.command == "carry":
            attempt1 = json.loads(Path(args.attempt1).read_text(encoding="utf-8"))
            print(carry(attempt1, args.population, Path(args.out), Path(args.prior)))
        elif args.command == "published-by":
            return 0 if published_by(Path(args.json_path), args.run_id) else 1
        elif args.command == "pending":
            for path in pending([Path(f) for f in args.files], Path(args.published)):
                print(path)
        elif args.command == "scorecard":
            if not re.fullmatch(
                r"https://github\.com/[\w.-]+/[\w.-]+/actions/runs/[0-9]+", args.run_url
            ):
                raise AssetError(f"refusing run URL {args.run_url!r}")
            json_path = validate(Path(args.directory), args.tag, args.attempt)[0]
            document = json.loads(json_path.read_text(encoding="utf-8"))
            existing = Path(args.existing).read_text(encoding="utf-8")
            body = scorecard(existing, document, args.run_url)
            _scan("scorecard", body.encode("ascii"))
            sys.stdout.write(body)
        else:
            for path in validate(Path(args.directory), args.tag, args.attempt):
                print(path)
    except (AssetError, OSError, ValueError, KeyError) as exc:
        print(f"[x] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
