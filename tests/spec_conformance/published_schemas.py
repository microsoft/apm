"""Published OpenAPM schema resources never change their bytes (#6299).

"Citing this specification" in openapm-v0.1.md says toolchains pin each
schema by its embedded ``$id`` and that schema files are byte-immortal there.
Appendix A records the precedent: a corrected contract ships as a new
resource with a distinct ``$id``, and earlier resources keep their IDs and
bytes. ``scripts/check_schema_ids.py`` only compares the source with the docs
build, so nothing caught an in-place edit until this guard.

``published_schema_digests.json`` is the schema part of the release ledger:
every resource under ``docs/public/specs/schemas/`` with its ``$id`` and the
sha256 of its raw bytes. ``.gitattributes`` checks these files out with LF on
every platform, so a checkout never changes their bytes, and a CRLF blob
committed past that rule fails like any other byte change. Two checks hold it:

* the files match the ledger: a listed resource that changes, loses its
  ``$id`` or disappears fails, and so does an unlisted resource or a ``$id``
  two files share (``tests/spec_conformance/test_published_schema_bytes.py``);
* the ledger is append-only against the merge base: an entry that a pull
  request edits or removes fails, so a file and its digest cannot be changed
  together (``python -m tests.spec_conformance.published_schemas --base-ref
  origin/main``, run by the Spec conformance workflow with full history).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = Path("docs") / "public" / "specs" / "schemas"
LEDGER = Path("tests") / "spec_conformance" / "published_schema_digests.json"
LEDGER_NAME = LEDGER.as_posix()

REMEDY = (
    "Publish a new versioned resource instead: copy the schema to a new file whose "
    "name and $id carry a new version, select it in Appendix A of the specification, "
    f"and add its entry to {LEDGER_NAME}. Never edit, rename or delete a published "
    "schema."
)

Ledger = dict[str, dict[str, str]]
ID_PREFIX = "https://microsoft.github.io/apm/specs/schemas/"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def schema_id(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8")).get("$id")


def ledger_entry(path: Path) -> str:
    """The ledger entry for *path*, as the JSON a contributor pastes in."""
    return json.dumps({path.name: {"$id": schema_id(path), "sha256": digest(path)}})


def parse_ledger(text: str) -> Ledger:
    return json.loads(text)["schemas"]


def load_ledger(root: Path = REPO_ROOT) -> Ledger:
    return parse_ledger((root / LEDGER).read_text(encoding="utf-8"))


def ledger_identity_violations(published: Ledger) -> list[str]:
    """Ledger entries whose ``$id`` does not name their own file."""
    return [
        f"{name}: ledger $id {entry['$id']!r} must be {ID_PREFIX + name!r}."
        for name, entry in sorted(published.items())
        if entry["$id"] != ID_PREFIX + name
    ]


def schema_violations(schema_dir: Path, published: Ledger) -> list[str]:
    """Every way the resources in *schema_dir* depart from *published*."""
    violations = ledger_identity_violations(published)
    for name, expected in sorted(published.items()):
        path = schema_dir / name
        if not path.is_file():
            violations.append(f"{name}: published schema is missing. {REMEDY}")
            continue
        if digest(path) != expected["sha256"]:
            violations.append(f"{name}: published schema bytes changed. {REMEDY}")
        if schema_id(path) != expected["$id"]:
            violations.append(f"{name}: $id changed from {expected['$id']!r}. {REMEDY}")
    owners: dict[object, list[str]] = {}
    for path in sorted(entry for entry in schema_dir.iterdir() if entry.is_file()):
        if not path.name.endswith(".schema.json"):
            violations.append(
                f"{path.name}: unsupported resource name; every file under "
                f"{SCHEMA_DIR.as_posix()}/ is a published schema named <name>.schema.json "
                f"and listed in {LEDGER_NAME}."
            )
            continue
        owners.setdefault(schema_id(path), []).append(path.name)
        if path.name not in published:
            violations.append(
                f"{path.name}: schema is not listed in {LEDGER_NAME}. A new resource is "
                f"published when it merges; add this entry: {ledger_entry(path)}"
            )
    violations += [
        f"$id {sid!r} is shared by {', '.join(names)}. Each resource needs its own $id."
        for sid, names in sorted(owners.items(), key=lambda item: str(item[0]))
        if len(names) > 1
    ]
    return violations


def unaccepted_manifest_ids(published: Ledger) -> list[str]:
    """Published manifest resources whose ``$id`` this APM refuses in ``$schema`` (#6625)."""
    from apm_cli.models.manifest_contract import (
        UnsupportedManifestContractError,
        negotiate_manifest_contract,
    )

    refused: list[str] = []
    for name, entry in sorted(published.items()):
        if not name.startswith("manifest-"):
            continue
        try:
            negotiate_manifest_contract({"$schema": entry["$id"]})
        except UnsupportedManifestContractError:
            refused.append(
                f"{name}: this APM refuses the published manifest $id {entry['$id']!r}. "
                "Register it in src/apm_cli/models/manifest_contract.py in the release "
                "that publishes it."
            )
    return refused


def ledger_regressions(base: Ledger, head: Ledger) -> list[str]:
    """Entries of the *base* ledger that *head* removed or edited."""
    regressions: list[str] = []
    for name, entry in sorted(base.items()):
        if name not in head:
            regressions.append(f"{name}: ledger entry removed from {LEDGER_NAME}. {REMEDY}")
        elif head[name] != entry:
            regressions.append(
                f"{name}: ledger entry edited in {LEDGER_NAME} (was {json.dumps(entry)}). {REMEDY}"
            )
    return regressions


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
    )


def base_ledger(root: Path, base_ref: str) -> Ledger | None:
    """The ledger at the merge base of HEAD and *base_ref*; None before it existed.

    Raises ``LookupError`` when the merge base cannot be resolved, so a
    shallow checkout fails closed instead of passing.
    """
    merge_base = _git(root, "merge-base", "HEAD", base_ref)
    if merge_base.returncode != 0:
        raise LookupError(
            f"cannot resolve the merge base of HEAD and {base_ref!r}: "
            f"{merge_base.stderr.strip()} (fetch full history)"
        )
    shown = _git(root, "show", f"{merge_base.stdout.strip()}:{LEDGER_NAME}")
    return parse_ledger(shown.stdout) if shown.returncode == 0 else None


def check(root: Path, base_ref: str) -> list[str]:
    """All violations at *root*, including ledger edits since the merge base."""
    head = load_ledger(root)
    violations = schema_violations(root / SCHEMA_DIR, head) + unaccepted_manifest_ids(head)
    base = base_ledger(root, base_ref)
    if base is not None:
        violations += ledger_regressions(base, head)
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-ref", required=True, help="ref to diff the ledger against")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root to check")
    args = parser.parse_args(argv)
    try:
        violations = check(args.root, args.base_ref)
    except LookupError as error:
        print(f"[x] {error}", file=sys.stderr)
        return 2
    for violation in violations:
        print(f"[x] {violation}", file=sys.stderr)
    if violations:
        return 1
    print(f"[+] published schemas match {LEDGER_NAME}, and no entry changed since {args.base_ref}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
