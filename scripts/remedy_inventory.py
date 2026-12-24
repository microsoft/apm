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
tests/lifecycle/journeys/test_journeys.py) and the outcome that step asserts.
A ``known`` entry maps nothing: ``check`` refuses it, since no issue-state owner
reads it (#6342), so a row is mapped only by a step. The count of unmapped rows is a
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
# Catalog entries the owner imports and re-exports (its move-only parts).
CATALOG_PARTS = (
    "core/remediation_install_policy.py",
    "core/remediation_lockfile_state.py",
)
SCHEMA = 1
_MAPPING_KEYS = ("step", "outcome", "known")
_RICH_TAG = re.compile(
    r"\[/?(?:bold|dim|italic|underline|strike|reverse|blink|link(?:=[^\]]*)?|"
    r"(?:bright_)?(?:red|green|yellow|blue|cyan|magenta|white|black)|"
    r"(?:bold|dim|italic) [a-z_ ]+|code|muted|info|warning|error|success)\]"
)
# The command word: a subcommand, a root option ("apm --version") or an
# interpolated name ("apm {verb}"), which must resolve through RESOLUTIONS.
_COMMAND = re.compile(
    r"(?<![\w./-])apm (?P<name>--?[a-z][\w-]*|[a-z][\w-]*|\{[^{}]*\})"
    r"(?P<glue>(?:\{[^{}]*\})*)"  # f"apm uninstall{scope} ...": a value glued to the word
)
# One argument after the command: a shell-quoted string or a bare word. A
# quote right after the command word (no space) closes a quoted command.
_TOKEN = re.compile(r"""(?P<space>[ \t]+)(?P<word>"[^"\n]*"|'[^'\n]*'|[^\s'"`|]+)""")
_STOP_WORDS = frozenset(
    {"to", "or", "and", "for", "if", "when", "then", "first", "again", "instead"}
)
# "apm pack does not follow ...": the product named in prose, not a command.
_PROSE = frozenset(
    {
        "does", "did", "would", "will", "is", "are", "was", "can", "cannot", "could",
        "has", "have", "needs", "should", "must", "only", "never", "always", "now",
        "already", "also", "itself", "reads", "writes", "uses", "keeps", "treats", "failed", "produced", "but",
    }
)  # fmt: skip
_END = ",;.:)"
# "'apm config set target' is deprecated": the quoted command names the deprecated
# surface, never advice (QL, #6612). Only a quoted command immediately followed by
# " is deprecated" is skipped; "'apm x' (is deprecated in 2.0)" still counts.
_DEPRECATED_SURFACE = re.compile(r"'(?P<command>apm [^'\n]*)' is deprecated\b")
_SHELL = frozenset({"&&", "||", ";", "|", ">", ">>"})
# {value}, <user-value>, and a logging substitution (%s, %(name)s, %d, %r);
# an escaped %% is a literal percent, never a slot (#6462).
_LOGGING_SLOT = re.compile(r"(?<!%)%(?:\(\w+\))?[sdr]")
_PLACEHOLDER = re.compile(r"\{[^{}]*\}|<[A-Za-z][\w./,-]*>|(?<!%)%(?:\(\w+\))?[sdr]")
# Interpolated command words the AST cannot read, resolved by reading the code.
# Each entry is checked: an unresolved "apm {...}" fails the scan, and an entry
# no template uses any more is stale.
RESOLUTIONS: Mapping[tuple[str, str], tuple[str, ...]] = {
    # verb == "approve" returns approve_command(...) first; only deny reaches the f-string.
    ("src/apm_cli/commands/approve.py::_trust_command", "{verb}"): ("deny",),
    # record["command"] is validated against _COMMANDS = ("install", "update").
    ("src/apm_cli/install/manifest_journal.py::_interrupted", "{record['command']}"): (
        "install",
        "update",
    ),
}
# Words after "apm" that are no command, read in the code: prose that names the
# product or a value. An unknown word fails the scan (a broken remedy such as
# "apm runs review" must not pass) unless listed here; an unused entry is stale.
NOT_COMMANDS: Mapping[tuple[str, str], str] = {
    ("src/apm_cli/commands/compile/watcher.py::_watch_mode", "directory"): "the apm directory",
    ("src/apm_cli/commands/pack.py::_render_bundle_result", "to"): "--format apm to share",
    ("src/apm_cli/core/remediation.py::_entry", "command"): "must run an apm command",
    ("src/apm_cli/install/diff_apply.py::try_apply", "version"): "another apm version",
    ("src/apm_cli/install/helpers/gitattributes.py::<module>", "generated"): "apm generated files",
    ("src/apm_cli/install/retired_renders.py::frozen_scope", "older"): "an apm older than",
    (
        "src/apm_cli/integration/config_file_provenance.py::_Store._merge_shard",
        "changed",
    ): "another apm changed the record",
    (
        "src/apm_cli/integration/config_file_provenance.py::_plan_write",
        "to",
    ): "the other apm to finish",
    (
        "src/apm_cli/utils/executable_exclusion.py::ProjectShadowedExecutableError.__init__",
        "from",
    ): "launch apm from outside it",
}
# Rows whose command is named in prose that never tells the user to run it,
# keyed by the exact row id and read in the code; an unused entry is stale (#6617).
# Pinned at one entry (test_remedy_inventory): any change needs a QL naming.
NOT_ADVICE: Mapping[str, str] = {
    "src/apm_cli/commands/_update_json.py::_resolve_scope | apm self-update --check": (
        "--check forwards to 'apm self-update --check' in text mode only (says what it refuses)"
    ),
}
_STEP = re.compile(r"(?P<journey>[A-Z]\d+):(?P<n>\d+)")


def command_names() -> frozenset[str]:
    """Top-level command names and root options (``--version``) of the shipped CLI group."""
    from apm_cli.cli import cli

    options = {opt for param in cli.params for opt in param.opts}
    helps = (cli.context_settings or {}).get("help_option_names") or ["--help"]
    return frozenset({*cli.commands, *options, *helps})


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
        # An argv holds only strings: ("apm", None, "linkmaterialization") is a key.
        if any(isinstance(e, ast.Constant) and not isinstance(e.value, str) for e in node.elts):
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


def commands_in(
    template: str, names: frozenset[str], unknown: list[str] | None = None
) -> list[str]:
    """Every ``apm <command> ...`` the template prints, Rich markup stripped.

    A word after ``apm`` that is no command and no prose word goes to *unknown*
    (``apm runs review``): the scan fails on it unless NOT_COMMANDS names it.
    """
    # A closing tag ends a styled command: "[bold]apm install[/bold] refused".
    text = _RICH_TAG.sub(lambda tag: "\n" if tag.group(0)[1] == "/" else "", template)
    found = []
    position = 0
    deprecated = {m.start("command") for m in _DEPRECATED_SURFACE.finditer(text)}
    # Resume after each command, never after its tail: "apm init, then add
    # lifecycle: with apm lifecycle init" prints two commands.
    while match := _COMMAND.search(text, position):
        name = match.group("name")
        position = match.end()
        if match.start() in deprecated:
            continue
        if name[0] != "{" and name not in names:
            if unknown is not None and name not in _PROSE:
                unknown.append(name)
            continue
        words, position, prose = _arguments(text, position)
        if not prose:
            found.append(" ".join(["apm", name + match.group("glue"), *words]))
    return found


def _arguments(text: str, position: int) -> tuple[list[str], int, bool]:
    """The arguments after a command word, up to prose, punctuation or a stop word."""
    words: list[str] = []
    while token := _TOKEN.match(text, position):
        word, space = token.group("word"), token.group("space")
        if len(space) > 1 or word in _STOP_WORDS or word in _SHELL or word[0] in "(#":
            break  # "  |  Approve:", " to restore", " (replace ...)", " # comment", " && ..."
        if not words and word.rstrip(_END) in _PROSE:
            return [], token.end(), True
        if word[0] not in "\"'" and word[-1] in _END:
            stripped = word.rstrip(_END)
            if stripped:
                words.append(stripped)
            return words, token.start("word") + len(stripped), False
        words.append(word)
        position = token.end()
    return words, position, False


class _Walker(ast.NodeVisitor):
    """Collect (qualname, template) for every rendered string of one module."""

    def __init__(self) -> None:
        self.scope: list[str] = []
        self.templates: list[tuple[str, str]] = []
        self.names: list[tuple[str, str]] = []  # (qualname, referenced module-level name)
        # An argv list later grown by append/extend/+=: its tail, by list node.
        self.tails: dict[int, str] = {}

    @property
    def qualname(self) -> str:
        return ".".join(self.scope) or "<module>"

    def _scoped(self, node: ast.AST) -> None:
        self.tails.update(_argv_tails(node))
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
        # The catalog's own entries, their before/then steps included, are
        # recorded at each site that renders them, not where they are defined.
        if isinstance(node.func, ast.Name) and node.func.id == "_entry":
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
            tail = self.tails.get(id(node))
            self.templates.append((self.qualname, f"{template} {tail}" if tail else template))
        self.generic_visit(node)

    visit_Tuple = visit_List  # type: ignore[assignment]


def _argv_tails(scope: ast.AST) -> dict[int, str]:
    """Each ``x = ["apm", ...]`` in *scope* that is later grown, with its tail placeholder.

    ``args.append("--yes")``, ``args.extend(...)`` and ``args += [...]`` print
    more words after the literal list. The tail is one placeholder naming them
    in source order (``{+project_name+--yes+*options}``, one token), so the row
    matches a printed command with them and drifts when any of them changes.
    """
    lists: dict[str, ast.AST] = {}
    grown: dict[str, list[str]] = {}
    nodes = [n for n in ast.walk(scope) if hasattr(n, "lineno")]
    for node in sorted(nodes, key=lambda n: (n.lineno, n.col_offset)):
        if isinstance(node, ast.Assign) and _template(node.value) is not None:
            if isinstance(node.value, ast.List):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        lists[target.id] = node.value
        added: tuple[str, list[ast.AST]] | None = None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            if isinstance(owner, ast.Name) and node.func.attr in ("append", "extend", "insert"):
                values = node.args[-1:] if node.func.attr != "extend" else node.args[:1]
                spread = node.func.attr == "extend"
                added = (owner.id, [_spread(v) if spread else v for v in values])
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            if isinstance(node.op, ast.Add):
                added = (node.target.id, [_spread(node.value)])
        if added:
            grown.setdefault(added[0], []).extend(_word(v) for v in added[1])
    return {
        id(lists[name]): "{+" + "+".join(words) + "}"
        for name, words in grown.items()
        if name in lists
    }


def _spread(node: ast.AST) -> ast.AST:
    """The elements an ``extend``/``+=`` adds: a literal's own words, else ``*...``."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return ast.Tuple(elts=list(node.elts), ctx=ast.Load())
    return ast.Starred(value=node, ctx=ast.Load())


def _word(node: ast.AST) -> str:
    if isinstance(node, ast.Tuple):
        return "+".join(_word(element) for element in node.elts)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Starred):
        return "*" + _word(node.value)
    text = _expr(node)
    return text if text != "..." else "..."


def _is_string_statement(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _catalog(
    tree: ast.Module, names: frozenset[str], unknown: list[tuple[str, str]] | None = None
) -> dict[str, list[tuple[str, str]]]:
    """Module constant name -> (catalog id, command) of every ``_entry(...)`` it holds.

    A constant may hold one entry or several (a dict of entries keyed by
    command, as ``HOME_MANIFEST_USER_SCOPE``); a site that renders the
    constant renders any of them. An entry renders its command and every
    command in its ``before`` and ``then`` steps ("then run 'apm install'").
    An unknown command word, in the command or a step, goes to *unknown* as
    (catalog id, word).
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
                    words: list[str] = []
                    commands_in(command, names, words)  # the command word itself is checked
                    if unknown is not None:
                        unknown += [(ident, word) for word in words]
                    held.append((ident, command))
                    for keyword in call.keywords:
                        step = (
                            _template(keyword.value) if keyword.arg in ("before", "then") else None
                        )
                        words = []
                        held += [(ident, extra) for extra in commands_in(step or "", names, words)]
                        if unknown is not None:
                            unknown += [(ident, word) for word in words]
        for target in targets:
            if isinstance(target, ast.Name) and held:
                entries[target.id] = held
    return entries


def _modules(src: Path) -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(src.rglob("*.py")):
        relative = path.relative_to(src.parents[1]).as_posix()
        yield relative, ast.parse(path.read_text(encoding="utf-8"), filename=relative)


def scan(
    src: Path = SRC,
    names: frozenset[str] | None = None,
    resolutions: Mapping[tuple[str, str], tuple[str, ...]] = RESOLUTIONS,
) -> tuple[list[dict], list[str], list[str]]:
    """Every distinct emit site of a remedy under *src*, and the catalog ids nothing renders.

    A row is one ``site | command`` pair: catalog ids that share a command at
    one render site (``refuse_refused_hook_cleanup`` renders four
    ``apm uninstall {packages}`` ids) are one row, so mapping one printed
    command maps one row. The third value lists every problem with an
    interpolated command word: unresolved (``apm {name}`` with no
    RESOLUTIONS entry) or a stale RESOLUTIONS entry.
    """
    names = names if names is not None else command_names()
    modules = list(_modules(src))
    catalog_path = f"{src.parent.name}/{src.name}/{CATALOG_MODULE}"
    # Entries keep the owner's path as their key: a part is the owner, split for length.
    catalog_paths = {catalog_path} | {f"{src.parent.name}/{src.name}/{p}" for p in CATALOG_PARTS}
    steps_unknown: list[tuple[str, str]] = []
    catalog: dict[str, list[tuple[str, str]]] = {}
    for path, tree in modules:
        if path in catalog_paths:
            catalog.update(_catalog(tree, names, steps_unknown))
    rows: dict[str, dict] = {}
    rendered: set[str] = set()
    unresolved: list[str] = []
    used: set[tuple[str, str]] = set()
    prose: set[tuple[str, str]] = set()
    for ident, word in steps_unknown:  # a catalog before/then step (#6417 review)
        if (f"{catalog_path}::{ident}", word) in NOT_COMMANDS:
            prose.add((f"{catalog_path}::{ident}", word))
        else:
            unresolved.append(f"unknown command word in {catalog_path}::{ident}: 'apm {word}'")
    for path, tree in modules:
        walker = _Walker()
        walker.visit(tree)
        for qualname, template in walker.templates:
            site = f"{path}::{qualname}"
            unknown: list[str] = []
            for command in commands_in(template, names, unknown):
                word = command.split(" ", 2)[1]
                if word[0] != "{":
                    _add(rows, site, command)
                elif (site, word) in resolutions:
                    used.add((site, word))
                    for value in resolutions[(site, word)]:
                        _add(rows, site, command.replace(word, value, 1))
                else:
                    unresolved.append(f"unresolved command word in {site}: {command!r}")
            for word in unknown:
                if (site, word) in NOT_COMMANDS:
                    prose.add((site, word))
                else:
                    unresolved.append(f"unknown command word in {site}: 'apm {word}'")
        for qualname, name in walker.names:
            if name not in catalog or (path in catalog_paths and qualname == "<module>"):
                continue  # the catalog's own definitions are not render sites
            for ident, command in catalog[name]:
                rendered.add(ident)
                word = command.split(" ", 2)[1]
                if word[0] != "{":
                    _add(rows, f"{path}::{qualname}", command)["catalog"].add(ident)
                    continue
                # An interpolated catalog command word resolves like a template's (#6417).
                key = (f"{catalog_path}::{ident}", word)
                if key not in resolutions:
                    unresolved.append(f"unresolved command word in {key[0]}: {command!r}")
                    continue
                used.add(key)
                for value in resolutions[key]:
                    site = f"{path}::{qualname}"
                    _add(rows, site, command.replace(word, value, 1))["catalog"].add(ident)
    if src == SRC:  # NOT_ADVICE describes the shipped source tree only
        unresolved += [
            f"stale NOT_ADVICE entry {key!r}" for key in sorted(set(NOT_ADVICE) - set(rows))
        ]
        rows = {key: row for key, row in rows.items() if key not in NOT_ADVICE}
    for row in rows.values():
        row["catalog"] = sorted(row["catalog"])
        if not row["catalog"]:
            del row["catalog"]
    unrendered = sorted({ident for held in catalog.values() for ident, _ in held} - rendered)
    unresolved += [f"stale resolution {key!r}" for key in sorted(set(resolutions) - used)]
    if src == SRC:  # NOT_COMMANDS describes the shipped source tree only
        unresolved += [
            f"stale NOT_COMMANDS entry {key!r}" for key in sorted(set(NOT_COMMANDS) - prose)
        ]
    return [rows[key] for key in sorted(rows)], unrendered, sorted(set(unresolved))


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
    return [row["id"] for row in rows if not row.get("step")]


def merge(
    generated: list[dict],
    recorded: Mapping,
    unrendered: list[str] | None = None,
    *,
    raise_ceiling: str | None = None,
) -> dict:
    """The inventory to write: fresh rows, the recorded mapping kept, the ceiling only lowered.

    *raise_ceiling* (a reason) sets the ceiling to the unmapped count and records
    the raise in ``ceiling_history``; the base-ref check still refuses growth
    once the inventory is on the base branch.
    """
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
    history = list(recorded.get("ceiling_history") or ())
    if raise_ceiling:
        history.append({"from": ceiling, "to": count, "reason": raise_ceiling})
        ceiling = None
    return {
        "schema": SCHEMA,
        "unmapped_ceiling": count if ceiling is None else min(int(ceiling), count),
        "ceiling_history": history,
        "unrendered_catalog": unrendered or [],
        "rows": rows,
    }


def _journey_steps() -> dict[str, dict]:
    """Every journey step, with the runner's facts about it.

    ``_oracles`` is the step's oracle set from the one owner the runner uses,
    ``tests/lifecycle/journeys/effective.py`` :func:`effective_oracles`;
    ``_in_place`` is true when a later step applies its ``remediate``
    (``remediate_from``).
    """
    import yaml

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from tests.lifecycle.journeys.effective import effective_oracles

    index = yaml.safe_load((JOURNEYS / "index.yaml").read_text(encoding="ascii"))
    oracles = {
        f"{journey['id']}:{spec['n']}": effective_oracles(journey, spec)
        for journey in index["journeys"]
        for spec in journey["steps"]
    }
    steps = {}
    for path in sorted(JOURNEYS.glob("*/*.yaml")):
        journey = yaml.safe_load(path.read_text(encoding="ascii"))
        sources = {step.get("remediate_from") for step in journey.get("steps") or ()}
        for step in journey.get("steps") or ():
            key = f"{journey['id']}:{step['n']}"
            steps[key] = {
                **step,
                "_oracles": oracles.get(key, frozenset()),
                "_in_place": step["n"] in sources,
            }
    return steps


def step_advice(step: Mapping) -> list[tuple[str, bool]]:
    """(advice, durable) for each printed advice the runner executes as printed.

    The runner's rules (tests/lifecycle/journeys/test_journeys.py,
    ``_step_oracles``): ``remediate`` runs on a red step whose index oracles
    include O8a, or in place for a later ``remediate_from``; ``diagnose`` runs
    on a red step with O8b; a ``hint`` always runs. Advice that never runs is
    not listed. *durable* is whether a check that runs asserts its outcome on
    durable state: a remediate ``outcome``; for a hint, ``file_lines`` (KEY,
    every step), ``files`` only when O9 is selected, or a hint ``outcome``;
    for diagnose, O8b's snapshot of every durable root.
    """
    oracles = step.get("_oracles") or frozenset()
    red = _apm_failed(step)
    advice = []
    if (red and "O8a" in oracles) or step.get("_in_place"):
        advice += [
            (str(a["advice"]), asserts_outcome(a.get("outcome")))
            for a in step.get("remediate") or ()
            if "advice" in a
        ]
    if step.get("diagnose") and red and "O8b" in oracles:
        advice.append((str(step["diagnose"]["advice"]), True))
    if step.get("hint"):
        hint = step["hint"]
        file_lines = any(lines for lines in (step.get("file_lines") or {}).values())
        files = bool(step.get("files")) and "O9" in oracles
        durable = bool(file_lines or files or asserts_outcome(hint.get("outcome")))
        advice.append((str(hint["advice"]), durable))
    return advice


def _apm_failed(step: Mapping) -> bool:
    """The runner's red step: an ``apm`` command, not a shell line, exits non-zero."""
    runs = [str(line) for line in step.get("run") or ()]
    codes = _exit_codes(step)
    codes = codes * len(runs) if len(codes) == 1 else codes
    return any(
        code and line.split()[:1] == ["apm"] for line, code in zip(runs, codes, strict=False)
    )


def _exit_codes(step: Mapping) -> list[int]:
    codes = step.get("exit", 0)
    return [int(code) for code in (codes if isinstance(codes, list) else [codes])]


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
    if _LOGGING_SLOT.search(command):  # a logging template prints %% as one %
        parts = [part.replace("%%", "%") for part in parts]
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
    if known:
        # No issue-state owner reads these yet, so "#0" or a closed issue would
        # exempt a remedy forever: map the row to the step that executes it.
        return [f"known {known!r} exempts no remedy: map it to a journey step"]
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
    parser.add_argument(
        "--raise-ceiling",
        metavar="REASON",
        help="with --write: set the ceiling to the unmapped count and record why (a one-off)",
    )
    args = parser.parse_args(argv)
    generated, unrendered, unresolved = scan()
    recorded = load() if INVENTORY.exists() else {}
    if args.write:
        merged = merge(generated, recorded, unrendered, raise_ceiling=args.raise_ceiling)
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
    problems = [*unresolved, *check(recorded, generated, base=base, unrendered=unrendered)]
    for problem in problems:
        print(f"[x] {problem}", file=sys.stderr)
    if not problems:
        print(
            f"[+] {len(generated)} remedies, {len(unmapped(recorded['rows']))} unmapped (ratchet)"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
