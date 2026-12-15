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


def build(tag: str, previous: str, attempt: int, run_id: str, results: Path, out: Path) -> None:
    """One JSON and one markdown asset from ``<results>/perf-budget-result-<pop>/``."""
    populations, sections = {}, []
    for directory in sorted(p for p in results.iterdir() if p.is_dir()):
        population = directory.name.removeprefix("perf-budget-result-")
        if not POPULATION_RE.match(population):
            continue
        if not (directory / "result.json").is_file() or not (directory / "exit-code").is_file():
            sections.append(f"## {population}\n\nNo judged result: see the run log.\n")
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


def _scan(name: str, data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise AssetError(f"{name}: {len(data)} bytes > {MAX_BYTES}")
    if any(byte > 0x7E or (byte < 0x20 and byte not in (0x09, 0x0A, 0x0D)) for byte in data):
        raise AssetError(f"{name}: not printable ASCII")
    text = data.decode("ascii")
    if TOKEN_RE.search(text):
        raise AssetError(f"{name}: contains a credential-shaped string")
    return text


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
    if not isinstance(populations, dict) or not populations:
        raise AssetError("populations must be a non-empty object")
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
    _check_document(
        json.loads(_scan(json_name, (directory / json_name).read_bytes())), tag, attempt
    )
    _scan(md_name, (directory / md_name).read_bytes())
    return [directory / json_name, directory / md_name]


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
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            build(
                args.tag, args.previous, args.attempt, args.run_id, Path(args.results),
                Path(args.out),
            )  # fmt: skip
        else:
            for path in validate(Path(args.directory), args.tag, args.attempt):
                print(path)
    except (AssetError, OSError, ValueError, KeyError) as exc:
        print(f"[x] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
