"""Version guards T2, T3, T4 and T7 of the #6299 decision, over the release ledger.

* T2: each cut's exact URLs live in the docs config: the sidebar slug of its
  prose and the ``/spec/v<version>`` redirect to it.
* T3: within a major, a later cut's schema of a kind accepts every seed
  fixture of that kind the earlier schema accepted, and still rejects every
  one it rejected; each cut's schemas accept its own positive seed fixtures.
* T4: within a major, a requirement keeps its ID, keyword and class; an ID
  that leaves a requirements manifest is retired and never comes back.
* T7: an editor's-draft amendment for a released major declares a class that
  matches its text: a patch or errata adds no requirement, a minor adds only
  new IDs and names the verdict classes it changes, and the declared count
  equals the anchors it adds.

* T8: every published cut of the current major has a version-qualified
  conformance run: the suite reads that cut's prose and requirements manifest,
  and the conformance statement attests that version.

T5 and T6 drive APM's readers in ``test_version_guards_readers.py``. The
ledger itself (T1) is ``release_ledger.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import jsonschema
import yaml
from referencing import Registry, Resource

from tests.spec_conformance.release_ledger import Release

SCHEMA_KINDS = ("manifest", "lockfile", "policy")


def major(version: str) -> int:
    return int(version.lstrip("v").split(".", 1)[0])


def cuts(releases: list[Release]) -> list[Release]:
    return [release for release in releases if release.get("cut")]


def members(release: Release, role: str) -> list[str]:
    return [m["path"] for m in release["files"] if m["role"] == role]  # type: ignore[index]


def site_slug(prose_path: str) -> str:
    """Starlight's slug for a spec page: its stem with dots removed."""
    return "specs/" + Path(prose_path).stem.replace(".", "")


def url_violations(config: str, releases: list[Release]) -> list[str]:
    """T2: a cut's exact URL is configured and its version alias points at it."""
    violations: list[str] = []
    for release in cuts(releases):
        version = str(release["version"]).lstrip("v")
        slug = site_slug(members(release, "prose")[0])
        if f"slug: '{slug}'" not in config:
            violations.append(f"{release['version']}: the docs sidebar does not link '{slug}'.")
        alias = re.search(rf"'/spec/v{re.escape(version)}':\s*'([^']*)'", config)
        if alias is None or alias.group(1) != f"/apm/{slug}/":
            found = alias.group(1) if alias else "nothing"
            violations.append(
                f"{release['version']}: '/spec/v{version}' must redirect to '/apm/{slug}/', "
                f"found {found}."
            )
    return violations


def _registry(root: Path) -> Registry:
    resources = []
    for path in sorted((root / "docs/public/specs/schemas").glob("*.schema.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        resources.append((document["$id"], Resource.from_contents(document)))
    return Registry().with_resources(resources)


def _kind_schema(root: Path, release: Release, kind: str) -> dict | None:
    for path in members(release, "schema"):
        if Path(path).name.startswith(f"{kind}-") and "source-replacements" not in path:
            return json.loads((root / path).read_text(encoding="utf-8"))
    return None


def _accepts(schema: dict, document: object, registry: Registry) -> bool:
    validator = jsonschema.Draft202012Validator(schema, registry=registry)
    return not any(validator.iter_errors(document))


def _fixtures(root: Path, release: Release, kind: str) -> dict[str, object]:
    out: dict[str, object] = {}
    for path in members(release, "seed-fixture"):
        if f"/{kind}/" in path and path.endswith((".yml", ".yaml", ".json")):
            out[path] = yaml.safe_load((root / path).read_text(encoding="utf-8"))
    return out


def schema_compat_violations(root: Path, releases: list[Release]) -> list[str]:
    """T3 over every pair of same-major cuts, plus each cut's own positives."""
    registry = _registry(root)
    violations: list[str] = []
    ordered = cuts(releases)
    for index, release in enumerate(ordered):
        for kind in SCHEMA_KINDS:
            schema = _kind_schema(root, release, kind)
            if schema is None:
                continue
            fixtures = _fixtures(root, release, kind)
            for path, document in fixtures.items():
                positive = not Path(path).name.startswith("invalid-")
                if positive and not _accepts(schema, document, registry):
                    violations.append(
                        f"{release['version']}: its {kind} schema rejects its own {path}."
                    )
            for later in ordered[index + 1 :]:
                if major(str(later["version"])) != major(str(release["version"])):
                    continue
                newer = _kind_schema(root, later, kind)
                if newer is None:
                    violations.append(
                        f"{later['version']}: no {kind} schema, but {release['version']} had one."
                    )
                    continue
                for path, document in fixtures.items():
                    before = _accepts(schema, document, registry)
                    if before != _accepts(newer, document, registry):
                        verb = "rejects" if before else "accepts"
                        violations.append(
                            f"{later['version']}: its {kind} schema {verb} {path}, which "
                            f"{release['version']} {'accepted' if before else 'rejected'}."
                        )
    return violations


def _requirements(root: Path, release: Release) -> dict[str, dict]:
    path = members(release, "requirements-manifest")[0]
    entries = yaml.safe_load((root / path).read_text(encoding="utf-8"))["requirements"]
    return {entry["id"]: entry for entry in entries}


def requirement_id_violations(root: Path, releases: list[Release]) -> list[str]:
    """T4: IDs keep keyword and class within a major; retired IDs never return."""
    violations: list[str] = []
    retired: dict[str, str] = {}
    previous: tuple[str, dict[str, dict]] | None = None
    for release in cuts(releases):
        version = str(release["version"])
        current = _requirements(root, release)
        for req in sorted(set(current) & set(retired)):
            violations.append(f"{version}: {req} was retired in {retired[req]} and is reused.")
        if previous is not None:
            before_version, before = previous
            for req in sorted(set(before) - set(current)):
                retired.setdefault(req, version)
            if major(before_version) == major(version):
                for req, entry in sorted(before.items()):
                    if req not in current:
                        violations.append(
                            f"{version}: {req} is removed within major {major(version)}."
                        )
                        continue
                    for field in ("keyword", "conformance_class"):
                        if current[req].get(field) != entry.get(field):
                            violations.append(
                                f"{version}: {req} {field} changed from {entry.get(field)!r} "
                                f"to {current[req].get(field)!r} within major {major(version)}."
                            )
        previous = (version, current)
    return violations


def amendment_rows(draft: str, heading: str) -> list[list[str]]:
    """The rows of an editor's-draft amendment table under *heading*."""
    if heading not in draft:
        return []
    blocks = draft.split(heading, 1)[1].split("\n## ", 1)[0].split("\n\n")
    table = next((block.strip() for block in blocks if block.strip().startswith("|")), "")
    rows = []
    for line in table.splitlines():
        if re.match(r"^\| \d+\.\d+(\.\d+)?-\d+ \|", line):
            rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def amendment_block(draft: str, number: str) -> str:
    match = re.search(rf"^### {re.escape(number)}\b.*$", draft, re.M)
    if match is None:
        return ""
    rest = draft[match.end() :]
    end = re.search(r"^#{2,3} ", rest, re.M)
    return rest[: end.start()] if end else rest


def amendment_class_violations(draft: str, heading: str, published: set[str]) -> list[str]:
    """T7: each amendment's declared class against the anchors its text adds."""
    violations: list[str] = []
    for cells in amendment_rows(draft, heading):
        number, declared, affected = cells[0], cells[2], cells[3]
        added = re.findall(r'<a id="(req-[a-z]+-\d+)"></a>', amendment_block(draft, number))
        count = re.search(r"\+(\d+)", affected)
        stated = int(count.group(1)) if count else 0
        word = re.match(r"[A-Za-z]+", declared)
        kind = word.group(0).lower() if word else ""
        if stated != len(added):
            violations.append(
                f"{number}: declares +{stated} statements, its text adds {len(added)}."
            )
        if kind in ("patch", "errata") and added:
            violations.append(
                f"{number}: a {kind} adds no requirement, but it adds {', '.join(added)}."
            )
        if kind == "minor":
            reused = [req for req in added if req in published]
            if reused:
                violations.append(
                    f"{number}: a minor cannot redefine published {', '.join(reused)}."
                )
            if "verdict" not in declared.lower():
                violations.append(
                    f"{number}: a minor names the verdict classes it changes (Section 9.1)."
                )
        if kind not in ("patch", "errata", "minor", "major"):
            violations.append(
                f"{number}: class {declared[:40]!r} is not patch, errata, minor or major."
            )
    return violations


def coverage_violations(
    releases: list[Release], spec_path: str, manifest_path: str, attested: str
) -> list[str]:
    """T8: each cut of the newest major is the version the suite runs and attests."""
    published = cuts(releases)
    if not published:
        return []
    current = max(major(str(release["version"])) for release in published)
    violations: list[str] = []
    for release in published:
        version = str(release["version"]).lstrip("v")
        if major(version) != current:
            continue
        runs = (
            members(release, "prose") == [spec_path]
            and members(release, "requirements-manifest") == [manifest_path]
            and attested == f"OpenAPM {version}"
        )
        if not runs:
            violations.append(
                f"{release['version']}: published in major {current}, but no version-qualified "
                f"run covers it (the suite reads {spec_path} and {manifest_path}; the "
                f"statement attests {attested!r})."
            )
    return violations
