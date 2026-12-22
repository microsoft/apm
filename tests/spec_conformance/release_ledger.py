"""Every published OpenAPM version is an immutable file set (#6299).

OpenAPM 1.0.0 Section 9.1 says each published version is an immutable file
set: its prose, its schema resources, its requirements manifest and its seed
fixtures. ``release_ledger.json`` lists each published version with the
sha256 of every member's raw bytes. ``published_schema_digests.json`` stays
the schema part of that ledger, the one list a ``$schema`` reader is checked
against (Section 9.6), so a schema member must carry the same digest in both.

Three checks hold it:

* every listed member exists and still has its recorded bytes, and
  ``.gitattributes`` keeps it LF on every checkout (raw bytes are hashed);
* a cut's members are exactly the files its own prose names: the Appendix A
  schema resources, the Section 12.6 requirements manifest and the Section
  12.4 seed fixture tree;
* the ledger is append-only against the merge base: a pull request may add a
  release, but never edit or remove one (``python -m
  tests.spec_conformance.release_ledger --base-ref origin/main``, run by the
  Spec conformance workflow with full history).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from tests.spec_conformance.published_schemas import _git
from tests.spec_conformance.published_schemas import load_ledger as load_schema_ledger

REPO_ROOT = Path(__file__).resolve().parents[2]
LEDGER = Path("tests") / "spec_conformance" / "release_ledger.json"
LEDGER_NAME = LEDGER.as_posix()
SCHEMA_DIR = "docs/public/specs/schemas/"
MANIFEST_DIR = "docs/public/specs/manifests/"
FIXTURE_DIR = "tests/fixtures/spec-conformance/"
ROLES = ("prose", "schema", "requirements-manifest", "seed-fixture")

REMEDY = (
    "A published version never changes: publish the corrected file set as a new "
    f"version and append its entry to {LEDGER_NAME}."
)

Release = dict[str, object]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_ledger(text: str) -> list[Release]:
    return json.loads(text)["releases"]


def load_ledger(root: Path = REPO_ROOT) -> list[Release]:
    return parse_ledger((root / LEDGER).read_text(encoding="utf-8"))


def _files(release: Release) -> list[dict[str, str]]:
    return list(release["files"])  # type: ignore[arg-type]


def file_violations(root: Path, releases: list[Release], schemas: dict) -> list[str]:
    """Members that are missing, changed, mis-typed, or disagree with the schema ledger."""
    violations: list[str] = []
    versions: list[str] = []
    for release in releases:
        version = str(release["version"])
        if version in versions:
            violations.append(f"{version}: listed twice in {LEDGER_NAME}.")
        versions.append(version)
        for member in _files(release):
            path, role = member["path"], member["role"]
            if role not in ROLES:
                violations.append(f"{version}: {path}: unknown role {role!r}; one of {ROLES}.")
            if not (root / path).is_file():
                violations.append(f"{version}: {path}: published member is missing. {REMEDY}")
                continue
            if digest(root / path) != member["sha256"]:
                violations.append(f"{version}: {path}: published member bytes changed. {REMEDY}")
            if role == "schema":
                listed = schemas.get(Path(path).name, {}).get("sha256")
                if listed != member["sha256"]:
                    violations.append(
                        f"{version}: {path}: digest differs from "
                        "tests/spec_conformance/published_schema_digests.json."
                    )
    return violations


def named_members(prose: str) -> dict[str, set[str]]:
    """The members a cut's prose names, by role."""
    appendix_a = prose.split("## Appendix A", 1)[1].split("\n## ", 1)[0]
    schemas = {
        SCHEMA_DIR + name
        for name in re.findall(r"\]\(/apm/specs/schemas/([a-z0-9.-]+\.schema\.json)\)", appendix_a)
    }
    section_126 = prose.split("### 12.6", 1)[1].split("\n## ", 1)[0]
    manifests = {
        MANIFEST_DIR + name
        for paragraph in section_126.split("\n\n")
        if "not part of this version's file set" not in re.sub(r"\s+", " ", paragraph)
        for name in re.findall(r"\]\(/apm/specs/manifests/([a-z0-9.-]+\.yml)\)", paragraph)
    }
    section_124 = prose.split("### 12.4", 1)[1]
    tree = section_124.split("```", 2)[1]
    fixtures: set[str] = set()
    folder = ""
    for line in tree.splitlines()[1:]:
        name = line.strip()
        if not name or name == FIXTURE_DIR:
            continue
        if name.endswith("/"):
            folder = name
        else:
            fixtures.add(FIXTURE_DIR + (folder if line.startswith("    ") else "") + name)
    return {"schema": schemas, "requirements-manifest": manifests, "seed-fixture": fixtures}


def membership_violations(root: Path, releases: list[Release]) -> list[str]:
    """Cuts whose listed members differ from the members their prose names."""
    violations: list[str] = []
    for release in releases:
        if not release.get("cut"):
            continue
        version = str(release["version"])
        members = _files(release)
        prose = [m["path"] for m in members if m["role"] == "prose"]
        if len(prose) != 1:
            violations.append(f"{version}: a cut lists exactly one prose file, found {prose}.")
            continue
        if not (root / prose[0]).is_file():
            continue  # file_violations names the missing member and its remedy
        named = named_members((root / prose[0]).read_text(encoding="utf-8"))
        for role, expected in named.items():
            listed = {m["path"] for m in members if m["role"] == role}
            for path in sorted(expected - listed):
                violations.append(
                    f"{version}: {path} ({role}) is named by its prose but not listed."
                )
            for path in sorted(listed - expected):
                violations.append(
                    f"{version}: {path} ({role}) is listed but its prose does not name it."
                )
    return violations


def eol_violations(root: Path, releases: list[Release]) -> list[str]:
    """Members a checkout may rewrite: each must resolve to ``eol=lf`` in .gitattributes."""
    paths = sorted({m["path"] for release in releases for m in _files(release)})
    listed = _git(root, "check-attr", "eol", "--", *paths)
    if listed.returncode != 0:
        return [f"git check-attr failed: {listed.stderr.strip()}"]
    return [
        f"{path}: resolves to eol={value} in .gitattributes; a published member is hashed "
        "byte for byte, so add a 'text eol=lf' rule that covers it."
        for path, _attribute, value in (line.split(": ", 2) for line in listed.stdout.splitlines())
        if value != "lf"
    ]


def ledger_regressions(base: list[Release], head: list[Release]) -> list[str]:
    """Releases of the *base* ledger that *head* removed, edited or moved.

    The base ledger must stay an unchanged prefix of the head ledger: the
    version guards read ledger order, so a release is only ever appended.
    """
    current = {str(release["version"]): (index, release) for index, release in enumerate(head)}
    regressions: list[str] = []
    for index, release in enumerate(base):
        version = str(release["version"])
        if version not in current:
            regressions.append(f"{version}: release removed from {LEDGER_NAME}. {REMEDY}")
            continue
        position, entry = current[version]
        if entry != release:
            regressions.append(f"{version}: release entry edited in {LEDGER_NAME}. {REMEDY}")
        elif position != index:
            regressions.append(
                f"{version}: release moved from position {index + 1} to {position + 1} in "
                f"{LEDGER_NAME}; a new release is appended after every published one. {REMEDY}"
            )
    return regressions


def base_ledger(root: Path, base_ref: str) -> list[Release] | None:
    """The ledger at the merge base of HEAD and *base_ref*; None before it existed."""
    merge_base = _git(root, "merge-base", "HEAD", base_ref)
    if merge_base.returncode != 0:
        raise LookupError(
            f"cannot resolve the merge base of HEAD and {base_ref!r}: "
            f"{merge_base.stderr.strip()} (fetch full history)"
        )
    shown = _git(root, "show", f"{merge_base.stdout.strip()}:{LEDGER_NAME}")
    return parse_ledger(shown.stdout) if shown.returncode == 0 else None


def check(root: Path, base_ref: str | None) -> list[str]:
    head = load_ledger(root)
    violations = file_violations(root, head, load_schema_ledger(root))
    violations += membership_violations(root, head)
    violations += eol_violations(root, head)
    if base_ref is not None:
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
    print(
        f"[+] published versions match {LEDGER_NAME}, and no release changed since {args.base_ref}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
