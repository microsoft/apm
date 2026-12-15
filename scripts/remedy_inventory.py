"""Inventory every remedy the APM CLI prints and the journey step that runs it (#6277).

Lane 3 of the release proof (docs/src/content/docs/contributing/release-proof-design.md):
every ``apm ...`` command the CLI prints, whatever words lead it ("Run",
"Execute with:", "Review:", "Approve them:", ``[>]`` advice), is a row of
``tests/quality/remedy_inventory.json``. The rows come from an AST walk of
``src/apm_cli/``, never from the wording around a command:

- the remediation catalog (``core/remediation.py``, ``_entry(...)``): one row per
  catalog id, with every site that renders it (``LOCKFILE_MISSING.clause()``);
- every other string constant, f-string and ``.format()`` template, which
  covers the arguments of the console helpers (``_rich_*``, ``CommandLogger``,
  ``DiagnosticCollector``) after Rich markup is stripped;
- argv lists that start with ``"apm"`` (``shlex.join(["apm", "run", ...])``).

A row is mapped when it names the journey step that executes it
(``"J13:3"``, see ``hint`` / ``remediate`` / ``diagnose`` in
tests/lifecycle/journeys/test_journeys.py) and the outcome that step asserts,
or a ``known`` entry citing an issue. The count of unmapped rows is a
shrink-only ratchet (``unmapped_ceiling``): it may only fall, at the base ref
too, so a new unmapped remedy fails closed.

    python scripts/remedy_inventory.py --check [--base-ref REF]
    python scripts/remedy_inventory.py --write
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "apm_cli"
INVENTORY = ROOT / "tests" / "quality" / "remedy_inventory.json"
JOURNEYS = ROOT / "tests" / "lifecycle" / "journeys"
CATALOG_MODULE = "core/remediation.py"
SCHEMA = 1
_MAPPING_KEYS = ("step", "outcome", "known")
_RICH_TAG = re.compile(
    r"\[/?(?:bold|dim|italic|underline|strike|reverse|blink|link(?:=[^\]]*)?|"
    r"(?:bright_)?(?:red|green|yellow|blue|cyan|magenta|white|black)|"
    r"(?:bold|dim|italic) [a-z_ ]+|code|muted|info|warning|error|success)\]"
)
_COMMAND = re.compile(r"(?<![\w./-])apm (?P<name>[a-z][a-z-]*)(?P<rest>[^'\"`|\n]*)")
_STOP = re.compile(
    r" (?:to|or|and|for|if|when|then|first|again|instead|with your)\b|[,;]| \(|\. |: |  "
)
# "apm pack does not follow ...": the product named in prose, not a command.
_PROSE = re.compile(
    r" (?:does|did|would|will|is|are|was|can|cannot|could|has|have|needs|should|must|"
    r"only|never|always|now|already|also|itself|reads|writes|uses|keeps|treats)\b"
)
_TRAILING = re.compile(r"[ .:)]+$")
_PLACEHOLDER = re.compile(r"\{[^{}]*\}|<[A-Za-z][\w-]*>")
_STEP = re.compile(r"(?P<journey>[A-Z]\d+):(?P<n>\d+)")
_ISSUE = re.compile(r"#\d+")


def command_names() -> frozenset[str]:
    """Top-level command names of the shipped CLI group."""
    from apm_cli.cli import cli

    return frozenset(cli.commands)


# -- the AST walk ------------------------------------------------------------


def _expr(node: ast.AST) -> str:
    text = ast.unparse(node)
    simple = isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)) and len(text) <= 40
    return text if simple else "..."


def _template(node: ast.AST) -> str | None:
    """The text a node renders, with ``{expr}`` for each interpolated value."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            str(part.value) if isinstance(part, ast.Constant) else "{" + _expr(part.value) + "}"
            for part in node.values
        )
    if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
        first = node.elts[0]
        if not (isinstance(first, ast.Constant) and first.value == "apm"):
            return None
        words = []
        for element in node.elts:
            if isinstance(element, ast.Constant) and isinstance(element.value, str):
                words.append(element.value)
            elif isinstance(element, ast.Starred):
                words.append("{*" + _expr(element.value) + "}")
            else:
                words.append("{" + _expr(element) + "}")
        return " ".join(words)
    return None


def commands_in(template: str, names: frozenset[str]) -> list[str]:
    """Every ``apm <command> ...`` the template prints, Rich markup stripped."""
    # A closing tag ends a styled command: "[bold]apm install[/bold] refused".
    text = _RICH_TAG.sub(lambda tag: "\n" if tag.group(0)[1] == "/" else "", template)
    found = []
    position = 0
    # Resume after each command, never after its greedy tail: "apm init, then
    # add lifecycle: with apm lifecycle init" prints two commands.
    while match := _COMMAND.search(text, position):
        position = match.end("name")
        if match.group("name") not in names or _PROSE.match(match.group("rest")):
            continue
        rest = _TRAILING.sub("", _STOP.split(match.group("rest"), maxsplit=1)[0])
        position = match.start("rest") + len(rest)
        found.append(f"apm {match.group('name')}{rest}")
    return found


class _Walker(ast.NodeVisitor):
    """Collect (qualname, template) for every rendered string of one module."""

    def __init__(self) -> None:
        self.scope: list[str] = []
        self.templates: list[tuple[str, str]] = []
        self.names: list[tuple[str, str]] = []  # (qualname, referenced module-level name)

    @property
    def qualname(self) -> str:
        return ".".join(self.scope) or "<module>"

    def _scoped(self, node: ast.AST) -> None:
        self.scope.append(node.name)  # type: ignore[attr-defined]
        body = node.body  # type: ignore[attr-defined]
        # A docstring is documentation, never output.
        start = int(bool(body) and _is_string_statement(body[0]))
        for child in ast.iter_child_nodes(node):
            if child in body[:start]:
                continue
            self.visit(child)
        self.scope.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scoped

    def visit_Module(self, node: ast.Module) -> None:
        start = int(bool(node.body) and _is_string_statement(node.body[0]))
        for child in node.body[start:]:
            self.visit(child)

    def visit_Call(self, node: ast.Call) -> None:
        # The catalog's own entries are catalog rows, not emit sites.
        if isinstance(node.func, ast.Name) and node.func.id == "_entry":
            for keyword in node.keywords:
                self.visit(keyword.value)
            return
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        self.names.append((self.qualname, node.id))

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.names.append((self.qualname, node.attr))
        self.generic_visit(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self.templates.append((self.qualname, _template(node) or ""))
        for part in node.values:
            if isinstance(part, ast.FormattedValue):
                self.visit(part.value)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            self.templates.append((self.qualname, node.value))

    def visit_List(self, node: ast.List) -> None:
        template = _template(node)
        if template is not None:
            self.templates.append((self.qualname, template))
        self.generic_visit(node)

    visit_Tuple = visit_List  # type: ignore[assignment]


def _is_string_statement(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _catalog(tree: ast.Module) -> dict[str, list[tuple[str, str]]]:
    """Module constant name -> (catalog id, command) of every ``_entry(...)`` it holds.

    A constant may hold one entry or several (a dict of entries keyed by
    command, as ``HOME_MANIFEST_USER_SCOPE``); a site that renders the
    constant renders any of them.
    """
    entries: dict[str, list[tuple[str, str]]] = {}
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        value = getattr(node, "value", None)
        if not targets or value is None:
            continue
        held = []
        for call in ast.walk(value):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
                continue
            if call.func.id == "_entry" and len(call.args) >= 2:
                ident, command = (_template(arg) for arg in call.args[:2])
                if ident and command:
                    held.append((ident, command))
        for target in targets:
            if isinstance(target, ast.Name) and held:
                entries[target.id] = held
    return entries


def _modules(src: Path) -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(src.rglob("*.py")):
        relative = path.relative_to(src.parents[1]).as_posix()
        yield relative, ast.parse(path.read_text(encoding="utf-8"), filename=relative)


def scan(src: Path = SRC, names: frozenset[str] | None = None) -> tuple[list[dict], list[str]]:
    """Every distinct emit site of a remedy under *src*, and the catalog ids nothing renders.

    A row is one ``site | command`` pair: catalog ids that share a command at
    one render site (``refuse_refused_hook_cleanup`` renders four
    ``apm uninstall {packages}`` ids) are one row, so mapping one printed
    command maps one row.
    """
    names = names if names is not None else command_names()
    modules = list(_modules(src))
    catalog_path = f"{src.parent.name}/{src.name}/{CATALOG_MODULE}"
    catalog = next((_catalog(tree) for path, tree in modules if path == catalog_path), {})
    rows: dict[str, dict] = {}
    rendered: set[str] = set()
    for path, tree in modules:
        walker = _Walker()
        walker.visit(tree)
        for qualname, template in walker.templates:
            for command in commands_in(template, names):
                _add(rows, f"{path}::{qualname}", command)
        for qualname, name in walker.names:
            if name not in catalog or (path == catalog_path and qualname == "<module>"):
                continue  # the catalog's own definitions are not render sites
            for ident, command in catalog[name]:
                rendered.add(ident)
                _add(rows, f"{path}::{qualname}", command)["catalog"].add(ident)
    for row in rows.values():
        row["catalog"] = sorted(row["catalog"])
        if not row["catalog"]:
            del row["catalog"]
    unrendered = sorted({ident for held in catalog.values() for ident, _ in held} - rendered)
    return [rows[key] for key in sorted(rows)], unrendered


def collect(src: Path = SRC, names: frozenset[str] | None = None) -> list[dict]:
    """Every remedy row under *src* (``src/apm_cli``), sorted by id."""
    return scan(src, names)[0]


def _add(rows: dict[str, dict], site: str, command: str) -> dict:
    ident = f"{site} | {command}"
    return rows.setdefault(
        ident,
        {
            "id": ident,
            "command": command,
            "placeholders": sorted(set(_PLACEHOLDER.findall(command))),
            "catalog": set(),
        },
    )


# -- the check ---------------------------------------------------------------


def load(path: Path = INVENTORY) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def unmapped(rows: Iterable[Mapping]) -> list[str]:
    return [row["id"] for row in rows if not row.get("step") and not row.get("known")]


def merge(generated: list[dict], recorded: Mapping, unrendered: list[str] | None = None) -> dict:
    """The inventory to write: fresh rows, the recorded mapping kept, the ceiling only lowered."""
    mapping = {row["id"]: row for row in recorded.get("rows", ())}
    rows = []
    for row in generated:
        kept = {
            key: mapping[row["id"]][key]
            for key in _MAPPING_KEYS
            if mapping.get(row["id"], {}).get(key)
        }
        rows.append({**row, **kept})
    count = len(unmapped(rows))
    ceiling = recorded.get("unmapped_ceiling")
    return {
        "schema": SCHEMA,
        "unmapped_ceiling": count if ceiling is None else min(int(ceiling), count),
        "unrendered_catalog": unrendered or [],
        "rows": rows,
    }


def _journey_steps() -> dict[str, dict]:
    import yaml

    steps = {}
    for path in sorted(JOURNEYS.glob("*/*.yaml")):
        journey = yaml.safe_load(path.read_text(encoding="ascii"))
        for step in journey.get("steps") or ():
            steps[f"{journey['id']}:{step['n']}"] = step
    return steps


def step_advice(step: Mapping) -> list[tuple[str, bool]]:
    """(advice, durable) for each printed advice a journey step executes as printed.

    *durable* is whether the step asserts the advice's outcome on durable state:
    a ``remediate`` advice with an ``outcome``, a ``hint`` step with
    ``file_lines``, ``files`` or a hint ``outcome``, and a ``diagnose`` advice (O8b snapshots every
    durable root and asserts the advice writes nothing).
    """
    advice = [
        (str(a["advice"]), asserts_outcome(a.get("outcome")))
        for a in step.get("remediate") or ()
        if "advice" in a
    ]
    if step.get("diagnose"):
        advice.append((str(step["diagnose"]["advice"]), True))
    if step.get("hint"):
        hint = step["hint"]
        file_lines = any(lines for lines in (step.get("file_lines") or {}).values())
        durable = bool(file_lines or step.get("files") or asserts_outcome(hint.get("outcome")))
        advice.append((str(hint["advice"]), durable))
    return advice


def asserts_outcome(outcome: Mapping | None) -> bool:
    """Whether an ``outcome`` checks anything: ``{lacks: {}}`` asserts nothing."""
    outcome = outcome or {}
    lines = [
        line
        for key in ("has", "lacks")
        for values in (outcome.get(key) or {}).values()
        for line in values or ()
    ]
    return bool(lines or outcome.get("absent"))


def _pattern(command: str) -> re.Pattern[str]:
    parts = _PLACEHOLDER.split(command)
    return re.compile(".*?".join(re.escape(part) for part in parts))


def check(
    recorded: Mapping,
    generated: list[dict],
    steps: Mapping[str, Mapping] | None = None,
    base: Mapping | None = None,
    unrendered: list[str] | None = None,
) -> list[str]:
    """Problems of the committed inventory (empty when it holds)."""
    problems = []
    if unrendered is not None and unrendered != recorded.get("unrendered_catalog", []):
        problems.append("unrendered_catalog drifted from the catalog's render sites (run --write)")
    rows = recorded.get("rows", [])
    fresh = {row["id"]: row for row in generated}
    have = {row["id"]: {k: v for k, v in row.items() if k not in _MAPPING_KEYS} for row in rows}
    for ident in sorted(fresh.keys() - have.keys()):
        problems.append(f"new remedy not in the inventory: {ident} (run --write, then map it)")
    for ident in sorted(have.keys() - fresh.keys()):
        problems.append(f"inventory row no longer emitted: {ident} (run --write)")
    for ident in sorted(fresh.keys() & have.keys()):
        if fresh[ident] != have[ident]:
            problems.append(f"inventory row drifted: {ident} (run --write)")
    steps = steps if steps is not None else _journey_steps()
    for row in rows:
        problems += [f"{row['id']}: {p}" for p in _mapping_problems(row, steps)]
    count = len(unmapped(rows))
    ceiling = recorded.get("unmapped_ceiling")
    if not isinstance(ceiling, int):
        problems.append("unmapped_ceiling must be an integer")
    elif count > ceiling:
        problems.append(
            f"{count} unmapped remedies exceed the ratchet ({ceiling}): map each new remedy "
            "to the journey step that executes it"
        )
    elif count < ceiling:
        problems.append(f"ratchet: lower unmapped_ceiling from {ceiling} to {count} (run --write)")
    if base is not None and isinstance(ceiling, int):
        base_ceiling = base.get("unmapped_ceiling")
        if isinstance(base_ceiling, int) and ceiling > base_ceiling:
            problems.append(
                f"unmapped_ceiling grew from {base_ceiling} to {ceiling} at the base ref"
            )
    return problems


def _mapping_problems(row: Mapping, steps: Mapping[str, Mapping]) -> list[str]:
    step_id, known = row.get("step"), row.get("known")
    if known and not _ISSUE.fullmatch(str(known)):
        return [f"known {known!r} must cite an issue '#<n>'"]
    if not step_id:
        return []
    if not _STEP.fullmatch(str(step_id)):
        return [f"step {step_id!r} must be '<journey>:<n>'"]
    if not row.get("outcome"):
        return ["a mapped remedy states the outcome its step asserts"]
    step = steps.get(step_id)
    if step is None:
        return [f"step {step_id} does not exist"]
    pattern = _pattern(row["command"])
    matched = [durable for advice, durable in step_advice(step) if pattern.fullmatch(advice)]
    if not matched:
        return [f"step {step_id} executes no advice matching {row['command']!r}"]
    if not any(matched):
        return [f"step {step_id} asserts no durable outcome of {row['command']!r}"]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    parser.add_argument("--base-ref", help="git ref whose unmapped_ceiling may not be exceeded")
    args = parser.parse_args(argv)
    generated, unrendered = scan()
    recorded = load() if INVENTORY.exists() else {}
    if args.write:
        merged = merge(generated, recorded, unrendered)
        INVENTORY.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
        print(f"[+] {len(merged['rows'])} remedies, {len(unmapped(merged['rows']))} unmapped")
        return 0
    base = None
    if args.base_ref:
        from ratchet_baseline import BaselineError, load_baseline_at_ref

        try:
            base = load_baseline_at_ref(ROOT, INVENTORY, args.base_ref, label="remedy inventory")
        except BaselineError as error:
            print(f"[x] {error}", file=sys.stderr)
            return 1
    problems = check(recorded, generated, base=base, unrendered=unrendered)
    for problem in problems:
        print(f"[x] {problem}", file=sys.stderr)
    if not problems:
        print(
            f"[+] {len(generated)} remedies, {len(unmapped(recorded['rows']))} unmapped (ratchet)"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
