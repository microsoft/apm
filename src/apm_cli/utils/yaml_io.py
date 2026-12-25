"""Cross-platform YAML I/O with guaranteed UTF-8 encoding.

All YAML file operations in apm_cli should use these helpers to ensure
consistent encoding (UTF-8) and formatting (unicode, block style, key
order preserved).  This prevents silent mojibake on Windows where the
default file encoding is cp1252, not UTF-8.

Public API::

    load_yaml(path)                 -- read a .yml/.yaml file -> dict | None
    dump_yaml(data, path)           -- write dict -> .yml/.yaml file
    load_yaml_roundtrip(path)       -- read YAML while preserving comments
    dump_yaml_roundtrip(data, path) -- write round-trip YAML data
    yaml_roundtrip_for(path, data)  -- render it as *path*'s next text (keeps a BOM)
    yaml_to_str(data)               -- serialize dict -> YAML string
"""

import copy
import sys
import threading
from collections.abc import Callable, Iterable
from io import StringIO
from pathlib import Path
from typing import Any, NoReturn

import yaml
from frontmatter.default_handlers import YAMLHandler as _FrontmatterYAMLHandler

# Shared defaults matching existing codebase convention.
_DUMP_DEFAULTS: dict[str, Any] = dict(
    default_flow_style=False,
    sort_keys=False,
    allow_unicode=True,
)


class _NoAliasSafeDumper(yaml.SafeDumper):
    """SafeDumper that writes a repeated object out in full instead of ``&id001``.

    PyYAML anchors any object that appears twice in the data. APM refuses
    YAML anchors and aliases in apm.yml (OpenAPM req-mf-020(b)), so no file
    APM writes may contain one.
    """

    def ignore_aliases(self, data: Any) -> bool:
        return True


class _QuotedStringDumper(_NoAliasSafeDumper):
    """Writes every string value quoted; mapping keys stay plain.

    PyYAML resolves plain scalars by YAML 1.1 rules, so it writes ``1e3`` and
    ``0o17`` unquoted: to PyYAML they are strings. A YAML 1.2 core-schema
    reader such as js-yaml reads them as numbers. Quoting every string value
    keeps it a string for both.
    """

    def represent_str(self, data: str) -> yaml.ScalarNode:
        return self.represent_scalar("tag:yaml.org,2002:str", data, style="'")

    def represent_mapping(self, tag: str, mapping: Any, flow_style: Any = None) -> yaml.MappingNode:
        node = super().represent_mapping(tag, mapping, flow_style)
        for key, _value in node.value:
            if isinstance(key, yaml.ScalarNode):
                key.style = None
        return node


_QuotedStringDumper.add_representer(str, _QuotedStringDumper.represent_str)


class _BoundedSafeLoader(yaml.SafeLoader):
    """SafeLoader that bounds YAML merge-key (``<<``) expansion.

    PyYAML resolves merge keys EAGERLY in ``flatten_mapping``. A linear-size
    document that chains aliased merges (``<<: [*a, *a]`` once per level)
    doubles the merged value-list at each level, driving that resolution to
    O(2^N) work, so a sub-kilobyte ``apm.yml`` can hang the parser for minutes
    -- a CPU DoS reachable at PARSE time, before any post-parse structural
    guard (``_is_fingerprint_safe``) can run, and before the trust gate, so an
    untrusted clone could wedge ``apm install``.

    The stock ``flatten_mapping`` calls itself only O(N) times (it mutates
    each node in place, so a re-referenced alias is cheap on the second
    visit); the cost lives in the ``merge.extend`` copies whose CUMULATIVE
    volume grows like 2^N. So we reimplement ``flatten_mapping`` -- mirroring
    PyYAML 6.x exactly -- and bound (a) the cumulative count of merged entries
    and (b) the merge-recursion depth. A hostile manifest then raises a
    ``yaml.YAMLError`` (which every ``load_yaml`` caller already treats as
    fail-closed) within a small fixed budget instead of hanging. Both budgets
    are orders of magnitude above any legitimate hand-written config, so real
    ``<<`` merges still resolve correctly.

    A sibling vector needs no ``<<`` at all: a PURE-ALIAS billion-laughs graph
    (``lN: &lN [*l(N-1), *l(N-1)]``) is only O(N) shared-reference objects, so
    ``flatten_mapping`` and the merge budget never see it, yet it expands to
    O(2^N) when any consumer materializes the value (``str()``, deepcopy,
    re-serialize). ``construct_document`` therefore first walks the composed
    node graph with a memoized expansion-weight budget (``_guard_expansion``)
    and fails the document closed before construction -- protecting every
    ``load_yaml`` consumer uniformly, including the non-trust
    ``apm lifecycle validate`` / ``test`` paths that never run
    ``_is_fingerprint_safe``.

    **Two-budget strategy (fix for issue #2389):** ``_guard_expansion`` now
    pre-scans for aliases via ``_has_aliases`` before computing expansion
    weights. Anchor-free documents (no shared node objects in the composed
    graph) cannot amplify -- their weight scales linearly with input size -- so the
    tight expansion budget is skipped entirely for them. Only documents that
    contain aliases are subjected to the 5M weight cap. The merge-entry and
    depth guards are orthogonal and unaffected.
    """

    _MAX_MERGE_ENTRIES = 100_000
    _MAX_FLATTEN_DEPTH = 200
    _MAX_EXPANSION_WEIGHT = 5_000_000
    _EXPANSION_INPROGRESS = -1

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._merge_entries = 0
        self._flatten_depth = 0

    def _raise_expansion(self, node: Any) -> None:
        raise yaml.constructor.ConstructorError(
            "while constructing a node",
            getattr(node, "start_mark", None),
            "YAML alias/anchor expansion exceeded the safe budget "
            "(possible billion-laughs expansion bomb)",
            getattr(node, "start_mark", None),
        )

    @staticmethod
    def _has_aliases(root: yaml.nodes.Node) -> bool:
        """Return True if the composed node graph contains any shared nodes.

        PyYAML represents every ``*alias`` reference as a pointer to the same
        node object.  If any node's ``id()`` is encountered more than once
        during a full graph traversal the document contains aliases (or a
        self-referential cycle), meaning alias-expansion amplification is
        possible.  Anchor-free documents are pure trees whose node objects are
        never shared, so this returns False for them.

        The traversal is iterative (no Python recursion) so it is safe for
        deeply nested anchor-free documents that would otherwise hit the
        default 1000-frame recursion limit.  It uses two sets:

        * ``active`` -- node IDs currently on the active DFS path (pre-order
          entered, post-order not yet exited).  A hit here means a back-edge
          (cycle / self-referential anchor).
        * ``seen`` -- node IDs fully visited from a previous DFS path.  A hit
          here means a cross-edge (classic alias reachable from two parents).

        Both cases indicate shared nodes; we return True immediately.
        """
        seen: set[int] = set()
        active: set[int] = set()
        # Work stack entries: (node, entering).
        #   entering=True  -> first visit; check for alias, push exit + children.
        #   entering=False -> post-visit; move node from active to seen.
        work: list[tuple[yaml.nodes.Node, bool]] = [(root, True)]
        while work:
            node, entering = work.pop()
            nid = id(node)
            if entering:
                if nid in active or nid in seen:
                    return True
                active.add(nid)
                # Schedule post-visit before children so it fires after them.
                work.append((node, False))
                if isinstance(node, yaml.nodes.MappingNode):
                    # Push in reverse so leftmost key is processed first.
                    for key_node, value_node in reversed(node.value):
                        work.append((value_node, True))
                        work.append((key_node, True))
                elif isinstance(node, yaml.nodes.SequenceNode):
                    for child in reversed(node.value):
                        work.append((child, True))
            else:
                active.discard(nid)
                seen.add(nid)
        return False

    def _guard_expansion(self, root: Any) -> None:
        # Two-budget alias-expansion guard (issue #2389):
        #
        # Anchor-free documents (no shared node objects in the composed graph)
        # cannot produce alias-expansion amplification -- their total weight
        # scales linearly with literal input size (O(N)).  Applying the tight 5M cap to
        # them produces false-positive rejections of legitimate large lockfiles
        # (APM's own generated output).  We therefore pre-scan with
        # _has_aliases: if the graph is alias-free, return immediately.
        #
        # Only alias-containing documents proceed to the full weight check:
        # PyYAML shares one node object across every ``*alias`` reference, so
        # a pure-alias billion-laughs graph (``lN: &lN [*l(N-1), *l(N-1)]``)
        # is only O(N) objects yet expands to O(2^N) the moment any consumer
        # materializes it (``str()``, deepcopy, re-serialize).  It carries no
        # ``<<`` so the merge-entry budget never engages, and non-trust
        # consumers (``apm lifecycle validate`` / ``test``) never run the
        # post-parse ``_is_fingerprint_safe`` guard -- so without this the
        # bomb wedges them.  We compute a memoized per-node expansion weight
        # (shared nodes are walked once but summed per occurrence by each
        # parent) and fail closed as a ``yaml.YAMLError`` the instant the
        # running total crosses the budget.  A self-referential anchor
        # (``a: &a [*a]``) is detected as aliases-present by _has_aliases and
        # then caught by the in-progress sentinel below.
        #
        # Leaf weight is BYTE-AWARE, not a flat 1: PyYAML's representer reports
        # ``ignore_aliases() == True`` for ``str`` / ``int`` / ``float`` /
        # ``bytes`` / ``bool``, so on the dump side (``dump_yaml`` /
        # ``yaml_to_str``) a shared scalar is NOT re-anchored -- its full text
        # is re-emitted once PER alias occurrence.  A single ~50KB anchored
        # scalar aliased tens of thousands of times therefore composes as only
        # O(N) nodes (passing a node-count guard) yet re-serializes to ~GBs and
        # hangs/OOMs the emitter -- reachable pre-trust on the
        # ``apm install`` / ``apm uninstall`` apm.yml round-trip.  Charging
        # each scalar occurrence its emitted byte length makes the budget model
        # the real dump-amplification cost, so the bomb fails closed at parse
        # while a single large scalar (referenced a handful of times) still
        # resolves.
        if not self._has_aliases(root):
            # Anchor-free document: literal tree, no amplification possible.
            return

        weights: dict[int, int] = {}

        def weight(node: Any) -> int:
            nid = id(node)
            cached = weights.get(nid)
            if cached is not None:
                if cached == self._EXPANSION_INPROGRESS:
                    self._raise_expansion(node)
                return cached
            weights[nid] = self._EXPANSION_INPROGRESS
            if isinstance(node, yaml.nodes.MappingNode):
                total = 1
                for key_node, value_node in node.value:
                    total += weight(key_node) + weight(value_node)
                    if total > self._MAX_EXPANSION_WEIGHT:
                        self._raise_expansion(node)
            elif isinstance(node, yaml.nodes.SequenceNode):
                total = 1
                for child in node.value:
                    total += weight(child)
                    if total > self._MAX_EXPANSION_WEIGHT:
                        self._raise_expansion(node)
            else:
                total = self._leaf_byte_cost(node)
                if total > self._MAX_EXPANSION_WEIGHT:
                    self._raise_expansion(node)
            weights[nid] = total
            return total

        weight(root)

    @staticmethod
    def _leaf_byte_cost(node: Any) -> int:
        # Emitted-size proxy for a scalar leaf: the length of its source text.
        # ScalarNode.value is the raw scalar string PyYAML will re-emit, so a
        # huge int written as a long decimal / hex literal, or a multi-KB
        # block scalar, is charged its true re-serialization cost. Floor at 1
        # so an empty scalar still counts as one node.
        value = getattr(node, "value", "")
        try:
            return max(1, len(value))
        except TypeError:
            return 1

    def construct_document(self, node: Any) -> Any:
        # Fail closed on an alias/anchor expansion bomb before the stock
        # constructor materializes the shared-reference graph.
        self._guard_expansion(node)
        return super().construct_document(node)

    def _merge_budget_guard(self, node: Any) -> None:
        if (
            self._merge_entries > self._MAX_MERGE_ENTRIES
            or self._flatten_depth > self._MAX_FLATTEN_DEPTH
        ):
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                getattr(node, "start_mark", None),
                "YAML merge-key expansion exceeded the safe budget "
                "(possible merge-key expansion bomb)",
                getattr(node, "start_mark", None),
            )

    def flatten_mapping(self, node: Any) -> Any:
        # Faithful reimplementation of PyYAML 6.x
        # ``SafeConstructor.flatten_mapping`` with a cumulative merged-entry
        # budget + depth guard woven into the recursion. Keep the control flow
        # identical to upstream so legitimate merges resolve identically.
        self._flatten_depth += 1
        try:
            self._merge_budget_guard(node)
            merge = []
            index = 0
            while index < len(node.value):
                key_node, value_node = node.value[index]
                if key_node.tag == "tag:yaml.org,2002:merge":
                    del node.value[index]
                    if isinstance(value_node, yaml.nodes.MappingNode):
                        self.flatten_mapping(value_node)
                        merge.extend(value_node.value)
                    elif isinstance(value_node, yaml.nodes.SequenceNode):
                        submerge = []
                        for subnode in value_node.value:
                            if not isinstance(subnode, yaml.nodes.MappingNode):
                                raise yaml.constructor.ConstructorError(
                                    "while constructing a mapping",
                                    node.start_mark,
                                    f"expected a mapping for merging, but found {subnode.id}",
                                    subnode.start_mark,
                                )
                            self.flatten_mapping(subnode)
                            submerge.append(subnode.value)
                        submerge.reverse()
                        for value in submerge:
                            merge.extend(value)
                    else:
                        raise yaml.constructor.ConstructorError(
                            "while constructing a mapping",
                            node.start_mark,
                            "expected a mapping or list of mappings for "
                            f"merging, but found {value_node.id}",
                            value_node.start_mark,
                        )
                    self._merge_entries += len(merge)
                    self._merge_budget_guard(node)
                elif key_node.tag == "tag:yaml.org,2002:value":
                    key_node.tag = "tag:yaml.org,2002:str"
                    index += 1
                else:
                    index += 1
            if merge:
                node.value = merge + node.value
        finally:
            self._flatten_depth -= 1


if getattr(yaml, "__with_libyaml__", False):
    from yaml.cyaml import CParser as _CParser

    _Composer = yaml.composer.Composer

    class _BoundedCSafeLoader(_CParser, _BoundedSafeLoader):  # type: ignore[misc]
        """libyaml scans and parses; Python composes and the bounded constructor builds.

        Only libyaml's scanner and parser run in C: both are iterative (an
        explicit state stack), so no input can recurse the C stack. The
        node graph is composed by PyYAML's own Python ``Composer`` over the C
        events -- libyaml's recursive C composer is never called -- so deep
        nesting fails closed with ``RecursionError``, normalized by
        ``_bounded_load`` exactly as in the pure loader. Construction is
        ``_BoundedSafeLoader``'s: the alias-weight guard runs on the composed
        graph before anything is built, then the merge budgets.
        """

        def __init__(self, stream: Any) -> None:
            _CParser.__init__(self, stream)
            _Composer.__init__(self)
            yaml.constructor.SafeConstructor.__init__(self)
            yaml.resolver.Resolver.__init__(self)
            self._merge_entries = 0
            self._flatten_depth = 0

        # The Python composer, not CParser's C one (whose recursion is in C).
        check_node = _Composer.check_node
        get_node = _Composer.get_node
        get_single_node = _Composer.get_single_node
        compose_document = _Composer.compose_document
        compose_node = _Composer.compose_node
        compose_scalar_node = _Composer.compose_scalar_node
        compose_sequence_node = _Composer.compose_sequence_node
        compose_mapping_node = _Composer.compose_mapping_node

else:  # pragma: no cover - PyYAML built without libyaml
    _BoundedCSafeLoader = _BoundedSafeLoader  # type: ignore[misc]

# A lockfile larger than this is refused before parsing (fail closed).
_MAX_MACHINE_YAML_CHARS = 64 * 1024 * 1024


def _bounded_load(stream: Any, loader: type = _BoundedSafeLoader) -> Any:
    """Parse *stream* with the merge-bounded SafeLoader, failing closed.

    Centralizes the round-16 bounded-loader entrypoint AND normalizes the
    non-``YAMLError`` failure modes the bounded loader can still surface into a
    ``yaml.YAMLError`` so every caller's fail-closed ``except yaml.YAMLError``
    catches them as one class:

    * a huge decimal-int scalar (``bignum: <6000 digits>``) reaches CPython's
      ``int()`` and raises ``ValueError`` past ``sys.int_max_str_digits``;
    * a deeply-nested document raises ``RecursionError`` during construction;
    * a ``!!bool`` tag on a non-boolean scalar raises ``KeyError`` in its
      constructor.

    Without this, those escape the integrators' ``except yaml.YAMLError``
    wrappers and abort a whole ``apm audit`` drift replay (one hostile
    ``.prompt.md`` -> whole-run DoS) instead of the intended per-file skip.
    """
    try:
        return yaml.load(stream, Loader=loader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError:
        raise
    except (ValueError, RecursionError, KeyError) as exc:
        raise yaml.YAMLError(f"bounded YAML parse failed: {type(exc).__name__}: {exc}") from exc


def sealed_bytes(path: str | Path) -> bytes | None:
    """The verified bytes sealed for *path* this command (#5838), else None.

    Only install seals images, and it imports the seal registry to do so; a
    command that never loaded the registry has nothing sealed, so read-only
    commands such as ``apm list`` never import it.
    """
    from .sealed_probe import loaded_sealed_files

    journal = sys.modules.get("apm_cli.install.manifest_journal")
    staged = None if journal is None else journal.staged_manifest_bytes(path)
    if staged is not None:  # an apm.yml install staged for its commit point (#6383)
        return staged
    registry = loaded_sealed_files()
    return None if registry is None else registry.sealed(path)


def read_served_text(path: str | Path) -> str:
    """``Path(path).read_text(encoding="utf-8")``, as this command serves it (:func:`sealed_bytes`)."""
    served = sealed_bytes(path)
    if served is None:
        return Path(path).read_text(encoding="utf-8")
    return served.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")  # as read_text


def load_yaml(path: str | Path) -> dict[str, Any] | None:
    """Load a YAML file with explicit UTF-8 encoding.

    Returns parsed data or ``None`` for empty files.
    Raises ``FileNotFoundError`` or ``yaml.YAMLError`` on failure.

    Uses a merge-bounded SafeLoader so a hostile manifest cannot wedge the
    parser via an eager ``<<`` merge-key expansion (see ``_BoundedSafeLoader``);
    the bomb -- and a huge-int / deep-nest scalar -- fails closed as a
    ``yaml.YAMLError`` (see ``_bounded_load``) instead of hanging or escaping.
    """
    verified = sealed_bytes(path)  # a sealed image's verified bytes, never the file (#5838)
    if verified is not None:
        return _bounded_load(verified.decode("utf-8"))
    with open(path, encoding="utf-8") as fh:
        return _bounded_load(fh)


def load_yaml_str(text: str) -> dict[str, Any] | None:
    """Load YAML from an in-memory string with the bounded SafeLoader.

    The string-input twin of :func:`load_yaml`, for callers that already hold
    the YAML text rather than a path: a lockfile body (``LockFile.from_yaml``),
    a local bundle's ``apm.lock.yaml``, packed bundle metadata, or an installed
    package's ``.md`` frontmatter. Routing those through ``_BoundedSafeLoader``
    (instead of stock ``yaml.safe_load``) means a hostile string cannot wedge
    the parser via an eager ``<<`` merge-key expansion; the bomb fails closed as
    a ``yaml.YAMLError`` instead of hanging the caller in an uncatchable
    ``O(2^N)`` construction loop.

    Returns parsed data or ``None`` for empty input. Raises ``yaml.YAMLError``
    on malformed, over-budget, huge-int, or deeply-nested input.
    """
    return _bounded_load(text)


def copy_plain_tree(node: Any) -> Any:
    """Copy a parsed YAML tree of dicts and lists; scalars are immutable.

    Equal to ``copy.deepcopy`` only for a tree that shares no node, i.e. text
    without YAML anchors or aliases; other leaves fall back to deepcopy.
    """
    if isinstance(node, dict):
        return {key: copy_plain_tree(value) for key, value in node.items()}
    if isinstance(node, list):
        return [copy_plain_tree(value) for value in node]
    if node is None or isinstance(node, (str, int, float, bool)):
        return node
    return copy.deepcopy(node)


def machine_yaml_admits(text: str) -> bool:
    """Whether *text* is within the machine-YAML budget: the one admission gate
    shared by ``load_machine_yaml_str`` and anything that seeds its parse."""
    return len(text) <= _MAX_MACHINE_YAML_CHARS


def load_machine_yaml_str(text: str) -> dict[str, Any] | None:
    """``load_yaml_str`` with scanning and parsing in libyaml, for hot read paths.

    Same composer, bounded constructor and fail-closed errors; only scanning
    and parsing run in C (pure Python when libyaml is absent). Called by
    ``deps/lockfile_container.parse_lockfile_text`` (guarded) and by the
    ``apm list`` inventory readers (``lens/readers/sources.py``), which read
    many small agent config files.
    """
    if not machine_yaml_admits(text):
        raise yaml.YAMLError(
            f"YAML document of {len(text)} characters exceeds the {_MAX_MACHINE_YAML_CHARS} "
            "character budget"
        )
    return _bounded_load(text, _BoundedCSafeLoader)


_TOP_LEVEL_LIMIT = 4


class NonScalarValue(str):
    """A top-level value that is a sequence or mapping, as its source text (#5549)."""


_top_level_values: dict[str, dict[str, list[str | None]] | None] = {}
_top_level_lock = threading.Lock()


def top_level_scalar_values(text: str, key: str) -> list[str | None] | None:
    """Every top-level *key* occurrence's scalar text (see :func:`top_level_scalars`)."""
    values = top_level_scalars(text)
    return None if values is None else values.get(key, [])


def top_level_scalars(text: str) -> dict[str, list[str | None]] | None:
    """Memoized :func:`_top_level_scalars`: a pure function of *text*."""
    with _top_level_lock:
        if text in _top_level_values:
            values = _top_level_values[text]
            return None if values is None else {k: list(v) for k, v in values.items()}
    values = _top_level_scalars(text)
    with _top_level_lock:
        _top_level_values[text] = values
        while len(_top_level_values) > _TOP_LEVEL_LIMIT:
            _top_level_values.pop(next(iter(_top_level_values)))
    return None if values is None else {k: list(v) for k, v in values.items()}


def _top_level_scalars(text: str) -> dict[str, list[str | None]] | None:
    """Return every top-level scalar key's value texts, in document order, in one pass.

    Works on the composed node graph (no object construction, so no merge-key
    expansion) and therefore sees duplicate keys that a loader would silently
    collapse, in block or flow style. A ``null`` value is ``None``; a sequence
    or mapping is a :class:`NonScalarValue` holding its source text. Returns ``None`` when the text is not parseable YAML or the
    top-level mapping uses a ``<<`` merge key (its effective keys are only
    known after construction), and ``{}`` when the document is not a mapping.
    """
    node = None
    if "\t" not in text and machine_yaml_admits(text):
        # libyaml scans and parses, the Python composer builds the node graph
        # (#4939), as every lockfile read has since #5361. On text both scanners
        # accept the graph is identical; text only libyaml accepts is read as the
        # lockfile reader reads it. Tab text and anything libyaml cannot compose
        # take the pure parser below.
        try:
            node = yaml.compose(text, Loader=_BoundedCSafeLoader)
        except (yaml.YAMLError, ValueError, RecursionError):
            node = None
    if node is None:
        try:
            node = yaml.compose(text, Loader=_BoundedSafeLoader)
        except (yaml.YAMLError, ValueError, RecursionError):
            return None
    if not isinstance(node, yaml.MappingNode):
        return {}
    values: dict[str, list[str | None]] = {}
    for key_node, value_node in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge":
            return None
        if isinstance(key_node, yaml.ScalarNode):
            values.setdefault(key_node.value, []).append(_scalar_text(value_node, text))
    return values


def _scalar_text(node: Any, text: str) -> str | None:
    if not isinstance(node, yaml.ScalarNode):
        return NonScalarValue(text[node.start_mark.index : node.end_mark.index])
    return None if node.tag == "tag:yaml.org,2002:null" else node.value


def _roundtrip_yaml() -> Any:
    """Return a configured ruamel.yaml round-trip parser."""
    from ruamel.yaml import YAML
    from ruamel.yaml.constructor import ConstructorError

    def reject_python_tag(_constructor: Any, tag_suffix: str, node: Any) -> NoReturn:
        raise ConstructorError(
            None,
            None,
            f"forbidden Python YAML tag: {tag_suffix}",
            node.start_mark,
        )

    rt = YAML(typ="rt")
    # Write repeated objects in full: apm.yml may not contain anchors (req-mf-020(b)).
    rt.representer.ignore_aliases = lambda _data: True
    # Class-level constructor registration is intentional: every round-trip
    # YAML instance in this process should reject unsafe Python tags.
    rt.Constructor.add_multi_constructor("tag:yaml.org,2002:python/", reject_python_tag)
    rt.preserve_quotes = True
    rt.indent(mapping=2, sequence=4, offset=2)
    # Never fold a long scalar: a pinned fingerprint must stay on its key's line.
    rt.width = 4096
    return rt


def _raise_as_pyyaml_error(exc: Exception) -> NoReturn:
    """Normalize ruamel parser failures to the yaml.YAMLError family."""
    from ruamel.yaml import YAMLError as RuamelYAMLError

    if isinstance(exc, RuamelYAMLError):
        raise yaml.YAMLError(f"YAML parse failed: {exc}") from exc
    raise exc


def load_yaml_roundtrip(path: str | Path) -> Any:
    """Load YAML while preserving comments and formatting metadata.

    The document is first parsed by the bounded PyYAML loader so the manifest
    update paths keep the same alias and merge-key safety budget as
    :func:`load_yaml`. The original text is then parsed with ruamel.yaml
    round-trip mode so callers can mutate the returned object and write it back
    without stripping comments.
    """
    verified = sealed_bytes(path)  # a sealed image's verified bytes, never the file (#5838)
    text = verified.decode("utf-8") if verified is not None else None
    return load_yaml_roundtrip_str(
        text if text is not None else Path(path).read_text(encoding="utf-8")
    )


def load_yaml_roundtrip_str(text: str) -> Any:
    """String-input twin of :func:`load_yaml_roundtrip` for callers holding the text."""
    _bounded_load(text)
    try:
        return _roundtrip_yaml().load(text)
    except Exception as exc:
        _raise_as_pyyaml_error(exc)


def dump_yaml_roundtrip(data: Any, path: str | Path) -> None:
    """Write ruamel round-trip YAML data with explicit UTF-8 encoding.

    Deterministic LF line endings (apm#2624): the project-file rewrite
    paths that use this (install / uninstall / package-resolution
    rewriting ``apm.yml``) previously wrote platform-native newlines, so
    on Windows the file flip-flopped between CRLF and LF depending on
    which command last touched it, churning git diffs. Windows files
    already in the CRLF domain incur a one-time line-ending-only diff on
    their next rewrite.

    Published atomically (#5699): the text is staged beside the file and
    renamed over it, so a crash mid-write leaves the previous bytes, never a
    torn manifest. A linked file is written at its referent and the link kept.
    """
    import os

    from .atomic_io import atomic_write_text, umask_file_mode

    text = yaml_roundtrip_for(path, data)
    target = Path(path)
    if target.is_symlink():
        target = Path(os.path.realpath(target))
    atomic_write_text(target, text, new_file_mode=umask_file_mode(target))


_UTF8_BOM = b"\xef\xbb\xbf"


def yaml_roundtrip_for(path: str | Path, data: Any) -> str:
    """Round-trip YAML *data* rendered as the next text of the file at *path*.

    A leading UTF-8 byte order mark is the user's, not part of the document:
    loading drops it and :func:`yaml_roundtrip_to_str` never writes one. Every
    rewrite of an existing file therefore re-emits the BOM that file carries
    now, and a file without one never gains it. A missing, unreadable or
    non-regular file (a FIFO is never waited on) has no BOM to keep.
    """
    from .path_security import open_regular_file

    text = yaml_roundtrip_to_str(data)
    try:
        with open_regular_file(Path(path), follow_links=True) as handle:
            keep = handle.read(len(_UTF8_BOM)) == _UTF8_BOM
    except OSError:
        keep = False
    return "\ufeff" + text if keep and not text.startswith("\ufeff") else text


def drop_sequence_items(
    mapping: Any, key: Any, keep: Callable[[Any], bool], append: Iterable[Any] = ()
) -> None:
    """Delete the items of the round-trip sequence ``mapping[key]`` that *keep* rejects,
    never their comments, then append *append*.

    ruamel stores the text after an item (its end-of-line note and the full-line
    comments that follow) on that item, so deleting it would delete user text. Each
    dropped item's comment moves to the kept item before it, else after the last item
    when every item was replaced, else after the key's value; a sequence still empty after *append* is written ``[]`` so that comment
    follows it, and one that is not keeps its style.
    """
    from ruamel.yaml.error import CommentMark
    from ruamel.yaml.tokens import CommentToken

    sequence = mapping[key]
    moved: dict[int, list[str]] = {}
    tails: dict[int, list[str]] = {}
    previous = -1
    kept = [keep(item) for item in sequence]
    for index, keeps in enumerate(kept):
        if keeps:
            previous = index
            continue
        slot = sequence.ca.items.get(index)
        if slot and slot[0] is not None and slot[0].value:
            moved.setdefault(previous, []).append(slot[0].value)
        trailing = _mapping_item_trailing_lines(sequence[index])
        if trailing:
            tails.setdefault(previous, []).append(trailing)
    for index in reversed(range(len(sequence))):
        if not kept[index]:
            del sequence[index]  # ruamel drops and re-indexes the item comments
    _place_mapping_tails(sequence, kept, tails, moved)
    sequence.extend(append)
    if not sequence:
        sequence.fa.set_flow_style()
    for origin, comments in moved.items():
        if origin >= 0:
            slots, at, position = sequence.ca.items, sum(kept[:origin]), 0
        elif sequence and not any(kept):  # every item replaced: it follows the new last one
            slots, at, position = sequence.ca.items, len(sequence) - 1, 0
        else:
            slots, at, position = mapping.ca.items, key, 2
        slot = slots.setdefault(at, [None, None, None, None])
        existing = slot[position]
        text = existing.value if existing is not None else ""
        for comment in comments:
            # A comment that opens with a line break follows a line that is already
            # ended once *text* holds a comment; an end-of-line note becomes a line.
            text += comment[1:] if text and comment.startswith("\n") else comment
        mark = existing.start_mark if existing is not None else CommentMark(0)
        slot[position] = CommentToken(text, mark)  # the kept note keeps its column


def _mapping_item_trailing_lines(item: Any) -> str:
    """The full-line comments ruamel stores on a block-mapping item's last key.

    They follow the item in the file (user text between entries), unlike the
    end-of-line note before the first line break, which is the entry's own.
    """
    comments = getattr(getattr(item, "ca", None), "items", None)
    if not isinstance(comments, dict) or not len(item):
        return ""
    slot = comments.get(list(item.keys())[-1])
    token = slot[2] if slot and len(slot) > 2 else None
    value = getattr(token, "value", "") or ""
    trailing = value.split("\n", 1)[1] if "\n" in value else ""
    return trailing if trailing.strip() else ""


def _place_mapping_tails(
    sequence: Any, kept: list[bool], tails: dict[int, list[str]], moved: dict[int, list[str]]
) -> None:
    """Re-home dropped mapping items' trailing lines (#6993): after the kept mapping
    before them, else before the first kept item, else after the key's value."""
    from ruamel.yaml.error import CommentMark
    from ruamel.yaml.tokens import CommentToken

    for origin, lines in tails.items():
        text = "".join(lines)
        target = sequence[sum(kept[:origin])] if origin >= 0 else None
        if target is not None and getattr(target, "ca", None) is not None and len(target):
            last = list(target.keys())[-1]
            slot = target.ca.items.setdefault(last, [None, None, None, None])
            existing = slot[2]
            value = existing.value if existing is not None else "\n"
            mark = existing.start_mark if existing is not None else CommentMark(0)
            slot[2] = CommentToken(value + text, mark)
        elif origin < 0 and len(sequence):
            slot = sequence.ca.items.setdefault(0, [None, None])
            if slot[1] is None:
                slot[1] = []
            slot[1].append(CommentToken(text, CommentMark(0)))
        else:
            moved.setdefault(-1, []).append("\n" + text)


def yaml_roundtrip_to_str(data: Any) -> str:
    """Serialize comment-preserving YAML for callers using atomic writes."""
    stream = StringIO()
    try:
        _roundtrip_yaml().dump(data, stream)
    except Exception as exc:
        _raise_as_pyyaml_error(exc)
    return stream.getvalue()


class _BoundedYAMLHandler(_FrontmatterYAMLHandler):
    """python-frontmatter YAML handler bound to ``_BoundedSafeLoader``.

    The stock ``YAMLHandler.load`` defaults to ``yaml.SafeLoader``, which has
    no merge / alias / expansion budget. Every ``frontmatter.load`` call in
    apm_cli (the primitive parsers, the install + audit-replay integrators,
    skill validation, the packer) reads an UNTRUSTED installed package's
    ``.md`` frontmatter, so a sub-kilobyte merge-key or pure-alias
    billion-laughs bomb in that frontmatter wedges the parser in an
    uncatchable ``O(2^N)`` construction loop -- a CPU DoS the integrators'
    ``except`` clauses cannot preempt because the loop holds the GIL and never
    yields. ``load_yaml`` / ``load_yaml_str`` already route their callers
    through ``_BoundedSafeLoader``; this handler closes the SAME class for the
    ``python-frontmatter`` entrypoint so the bomb fails closed as a
    ``yaml.YAMLError`` within the fixed budget instead of hanging
    ``apm install`` / ``apm audit``.
    """

    def detect(self, text: str) -> bool:
        """Strip one leading UTF-8 BOM before detecting front matter."""
        return super().detect(text.removeprefix("\ufeff"))

    def split(self, text: str) -> tuple[str, str]:
        """Strip one leading UTF-8 BOM before locating the front matter."""
        return super().split(text.removeprefix("\ufeff"))

    def load(self, fm: str, **kwargs: Any) -> Any:
        kwargs["Loader"] = _BoundedSafeLoader
        try:
            return yaml.load(fm, **kwargs)  # noqa: S506 - SafeLoader subclass
        except yaml.YAMLError:
            raise
        except (ValueError, RecursionError, KeyError) as exc:
            raise yaml.YAMLError(
                f"bounded frontmatter parse failed: {type(exc).__name__}: {exc}"
            ) from exc


_BOUNDED_FRONTMATTER_HANDLER = _BoundedYAMLHandler()


# Keyword arguments of ``frontmatter.Post(content, handler, **metadata)``.
_RESERVED_FRONTMATTER_KEYS = ("content", "handler")


def _reserved_keys(text: str) -> str:
    """Name the frontmatter keys that collide with Post's arguments, or ``""``."""
    metadata, _body = _BOUNDED_FRONTMATTER_HANDLER.split(text)
    data = _BOUNDED_FRONTMATTER_HANDLER.load(metadata)
    present = data if isinstance(data, dict) else {}
    return ", ".join(repr(key) for key in _RESERVED_FRONTMATTER_KEYS if key in present)


def _located_problem(exc: yaml.MarkedYAMLError) -> str:
    """One line naming where the frontmatter breaks and why (#5216)."""
    # The context mark is where the broken construct starts; the problem mark
    # may only be where the parser gave up (often the end of the block).
    mark = exc.context_mark or exc.problem_mark
    problem = ", ".join(part for part in (exc.context, exc.problem) if part) or "malformed YAML"
    if mark is None:
        return f"malformed frontmatter: {problem}"
    return f"frontmatter line {mark.line + 1}, column {mark.column + 1}: {problem}"


def _non_string_keys(text: str) -> str:
    """Name the non-string keys of *text*'s frontmatter, or ``""`` when it has none."""
    metadata, _body = _BOUNDED_FRONTMATTER_HANDLER.split(text)
    data = _BOUNDED_FRONTMATTER_HANDLER.load(metadata)
    keys = [
        _key_label(k) for k in (data if isinstance(data, dict) else {}) if not isinstance(k, str)
    ]
    return ", ".join(keys)


def _key_label(key: Any) -> str:
    """Name one repository-controlled key safely: printable ASCII, never a failing render."""
    from apm_cli.utils.diagnostics import printable_ascii_text

    try:
        text = repr(key)
    except ValueError:  # an int past Python's digit limit
        return f"<{type(key).__name__}>"
    return printable_ascii_text(text) if len(text) <= 40 else f"<{type(key).__name__}>"


def read_frontmatter_block(path: Path, *, prefix_bytes: int = 4096) -> str:
    """Return *path*'s BOM-stripped frontmatter block, through its closing fence.

    Only a *prefix_bytes* prefix is read, unless the fence is still open at
    its end; then the whole file is. Bytes after the closing fence are never
    decoded strictly. A file without frontmatter yields ``""``. Raises
    ``OSError`` when the file cannot be read or is not a regular file (a FIFO
    or a link is never read) and ``UnicodeError`` when the block is not UTF-8.
    """
    from .path_security import open_regular_file

    boundary = _BOUNDED_FRONTMATTER_HANDLER.FM_BOUNDARY
    # Never a FIFO, device or final link: a packed name cannot block or redirect the read.
    with open_regular_file(Path(path)) as handle:
        data = handle.read(prefix_bytes)
        complete = len(data) < prefix_bytes
        while True:
            text = data.decode("utf-8", errors="surrogateescape").removeprefix("\ufeff")
            if not boundary.match(text):
                return ""
            fences = boundary.finditer(text)
            next(fences)
            closing = next(fences, None)
            if complete or (closing is not None and closing.end() < len(text)):
                break
            data += handle.read()
            complete = True
    block = text[: closing.end()] if closing is not None else text
    block.encode("utf-8")  # an undecodable block raises UnicodeEncodeError
    return block


_MERGE_TAG = "tag:yaml.org,2002:merge"
# Hard ceiling on mapping nodes resolved per file: a hostile header gives up, not stalls.
_FRONTMATTER_SCALAR_NODE_BUDGET = 100_000


def _own_scalar(node: yaml.MappingNode, key: str) -> tuple[bool, str | None, list[Any]]:
    """(*key* is explicit, its scalar text, the ``<<``-merged mappings in order)."""
    merged: list[Any] = []
    for name, value in node.value:
        if not isinstance(name, yaml.ScalarNode):
            continue
        if name.tag == _MERGE_TAG:
            items = value.value if isinstance(value, yaml.SequenceNode) else [value]
            merged.extend(item for item in items if isinstance(item, yaml.MappingNode))
        elif name.value == key:
            return True, value.value if isinstance(value, yaml.ScalarNode) else None, []
    return False, None, merged


def _mapping_scalar_text(
    root: yaml.MappingNode, key: str, memo: dict[int, str | None], budget: list[int]
) -> str | None:
    """*key*'s unresolved scalar text in *root*: an explicit key wins over ``<<`` merges.

    Merged mappings are read in order (the first that has *key* wins), as
    YAML merge keys resolve. Each mapping is resolved once per file, post-order
    with an explicit stack: *memo* holds every resolved node's answer, a node
    still on the current path (an anchor cycle) counts as no answer, and
    *budget* caps the mappings resolved (``ValueError`` once exhausted).
    """
    on_path: set[int] = set()
    stack: list[list[Any]] = [[root, None, 0]]
    while stack:
        frame = stack[-1]
        node = frame[0]
        if id(node) in memo:
            stack.pop()
            continue
        if frame[1] is None:
            budget[0] -= 1
            if budget[0] < 0:
                raise ValueError("frontmatter merge graph exceeds the node budget")
            explicit, text, merged = _own_scalar(node, key)
            if explicit:
                memo[id(node)] = text
                stack.pop()
                continue
            on_path.add(id(node))
            frame[1] = merged
        pending = None
        while frame[2] < len(frame[1]):
            child = frame[1][frame[2]]
            if id(child) in memo:
                if memo[id(child)] is not None:
                    break
                frame[2] += 1
            elif id(child) in on_path:
                frame[2] += 1
            else:
                pending = child
                break
        if pending is not None:
            stack.append([pending, None, 0])
            continue
        done = frame[2] < len(frame[1])
        memo[id(node)] = memo[id(frame[1][frame[2]])] if done else None
        on_path.discard(id(node))
        stack.pop()
    return memo.get(id(root))


def frontmatter_value_spans(text: str, keys: Iterable[str]) -> list[tuple[int, int, str]]:
    """Source ranges and decoded scalars of retained fields, excluding YAML comments."""
    normalized = text.lstrip("\ufeff")
    if not _BOUNDED_FRONTMATTER_HANDLER.detect(normalized):
        return []
    try:
        document, _ = _BOUNDED_FRONTMATTER_HANDLER.split(normalized)
        loader = _BoundedSafeLoader(document)
        try:
            node = loader.get_single_node()
            if not isinstance(node, yaml.MappingNode):
                return []
            loader.flatten_mapping(node)
        finally:
            loader.dispose()
    except (yaml.YAMLError, ValueError, IndexError, RecursionError):
        return []
    start = text.index(document)
    values = {k.value: v for k, v in node.value if isinstance(k, yaml.ScalarNode)}
    pending = [values[key] for key in keys if key in values]
    spans = []
    seen = set()
    while pending:
        value = pending.pop()
        if value in seen:  # An anchor may be shared or recursive.
            continue
        seen.add(value)
        if isinstance(value, yaml.ScalarNode):
            spans.append(
                (start + value.start_mark.index, start + value.end_mark.index, value.value)
            )
        elif isinstance(value, yaml.SequenceNode):
            pending.extend(value.value)
        elif isinstance(value, yaml.MappingNode):
            pending.extend(child for _, child in value.value)
    return sorted(spans)


def frontmatter_scalar_texts(path: Path, key: str) -> list[str]:
    """Every *key* value's scalar text in Markdown file *path*'s frontmatter, unresolved.

    The block comes from :func:`read_frontmatter_block` (BOM, fence and
    regular-file rules stay there). Reads the top-level mapping, or each
    mapping in a top-level sequence, including ``<<`` merge keys. The bounded
    composer builds nodes without constructing values, so YAML 1.1
    resolution never applies: an unquoted ``off`` stays ``"off"``, as a YAML
    1.2 reader such as Gemini CLI's js-yaml reads it. A file without readable
    frontmatter yields ``[]``.
    """
    try:
        block = read_frontmatter_block(path)
        if not block:
            return []
        document, _ = _BOUNDED_FRONTMATTER_HANDLER.split(block)
        node = yaml.compose(document, Loader=_BoundedSafeLoader)
        if isinstance(node, yaml.MappingNode):
            mappings = [node]
        elif isinstance(node, yaml.SequenceNode):
            mappings = [item for item in node.value if isinstance(item, yaml.MappingNode)]
        else:
            mappings = []
        memo: dict[int, str | None] = {}
        budget = [_FRONTMATTER_SCALAR_NODE_BUDGET]
        found = [_mapping_scalar_text(mapping, key, memo, budget) for mapping in mappings]
    except (OSError, UnicodeError, yaml.YAMLError, ValueError, IndexError, RecursionError):
        return []
    return [value for value in found if value is not None]


def loads_frontmatter(text: str, *, preserve_body: bool = False, from_path: bool = False) -> Any:
    """Parse Markdown text through the bounded handler.

    ``preserve_body`` retains body whitespace after consuming the delimiter's
    first line break. Integrators use it when target conversion must not alter
    the authored body.
    """
    import frontmatter

    if from_path:
        # Match load_frontmatter's utf-8-sig path decoding for already-read UTF-8 text.
        text = text.removeprefix("\ufeff")
    text = text.removeprefix("\ufeff")
    if not _BOUNDED_FRONTMATTER_HANDLER.detect(text):
        return frontmatter.Post(text)

    try:
        _BOUNDED_FRONTMATTER_HANDLER.split(text)
        post = frontmatter.loads(text, handler=_BOUNDED_FRONTMATTER_HANDLER)
    except yaml.MarkedYAMLError as exc:
        raise yaml.YAMLError(_located_problem(exc)) from exc
    except yaml.YAMLError:
        raise
    except TypeError as exc:
        # Post(content, handler, **metadata) refuses a non-string key such as ``1:``
        # (#4922, #5028) and a key named content or handler (#5224); any other
        # TypeError is not a frontmatter fault and surfaces unchanged.
        keys = _non_string_keys(text)
        if keys:
            raise yaml.YAMLError(f"non-string frontmatter key(s): {keys}") from exc
        keys = _reserved_keys(text)
        if not keys:
            raise
        raise yaml.YAMLError(f"reserved frontmatter key(s): {keys}") from exc
    except (IndexError, ValueError) as exc:
        raise yaml.YAMLError(f"malformed frontmatter delimiters: {exc}") from exc
    if preserve_body:
        # The handler's delimiter regex consumes following whitespace too.
        # Keep that authored whitespace, starting after the closing fence line.
        normalized = text.removeprefix("\ufeff")
        boundaries = _BOUNDED_FRONTMATTER_HANDLER.FM_BOUNDARY.finditer(normalized)
        next(boundaries)
        closing = next(boundaries)
        line_break = normalized.find("\n", closing.start())
        post.content = normalized[line_break + 1 :] if line_break != -1 else ""
    return post


def load_frontmatter(fd: Any, encoding: str = "utf-8-sig") -> Any:
    """Parse Markdown front matter with the bounded YAML loader.

    Drop-in for ``frontmatter.load(fd)``: accepts a path string or an open
    file object and splits the ``---``-fenced YAML front matter, but parses
    that block with ``_BoundedSafeLoader`` (see ``_BoundedYAMLHandler``) so an
    untrusted installed package's hostile ``.md`` front matter cannot hang the
    parser via an eager ``<<`` merge or a pure-alias expansion bomb. Returns
    the same ``frontmatter.Post`` (``.metadata`` / ``.content``) as the stock
    call; raises ``yaml.YAMLError`` on malformed or over-budget front matter,
    which every existing caller already treats as fail-closed.

    ``utf-8-sig`` strips a leading BOM from path inputs, while the bounded
    handler strips it from already-open streams. A BOM'd instruction file
    (written by PowerShell's ``Out-File``, ``>``, or Notepad) therefore cannot
    hide the ``---`` fence and silently drop its ``applyTo`` scope (apm#2683).
    """
    text = ""
    if isinstance(fd, (str, Path)):
        from apm_cli.utils.sealed_probe import verified_bytes

        verified = verified_bytes(fd)
        if verified is None:
            text = Path(fd).read_text(encoding=encoding)
        else:  # a sealed member's verified bytes (#5838), newlines as read_text reads them
            text = verified.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
    elif hasattr(fd, "read"):
        text = fd.read()
        if isinstance(text, bytes):
            text = text.decode(encoding)
    else:
        text = str(fd)

    return loads_frontmatter(text)


def dump_yaml(
    data: Any,
    path: str | Path,
    *,
    sort_keys: bool = False,
) -> None:
    """Write data to a YAML file with UTF-8 encoding and unicode support.

    Serializes to a string FIRST, then opens the destination file. A
    representer or value error (for example an integer whose decimal form
    exceeds CPython's ``int_max_str_digits`` limit -- reachable via a hex or
    octal literal that ``safe_load`` materialised without a digit cap) is
    therefore raised BEFORE the file is opened, so an unserialisable payload
    can never truncate the existing file to zero bytes.

    The file is written with deterministic LF line endings (via
    :func:`apm_cli.utils.atomic_io.write_text_lf`, the codebase's single
    LF-write policy). Several callers rewrite ``apm.yml`` INSIDE an
    installed package tree that
    :func:`apm_cli.utils.content_hash.compute_package_hash` hashes raw
    (``stamp_plugin_version``, the persistent-cache version stamp), so a
    platform-native write would make ``content_hash`` -- and therefore the
    lockfile -- diverge between Windows and POSIX (apm#2619, same class as
    apm#1952/apm#2187).
    """
    from .atomic_io import write_text_lf

    text = yaml_to_str(data, sort_keys=sort_keys)
    write_text_lf(Path(path), text)


def yaml_to_str(data: Any, *, sort_keys: bool = False, quote_strings: bool = False) -> str:
    """Serialize data to a YAML string with unicode support.

    Use instead of bare ``yaml.dump()`` when building YAML content
    for later file writes or string returns. ``quote_strings`` writes every
    string value quoted, for files a YAML 1.2 reader such as js-yaml loads:
    it reads plain ``1e3`` or ``0o17`` as a number.
    """
    if quote_strings:
        return yaml.dump(
            data, Dumper=_QuotedStringDumper, **{**_DUMP_DEFAULTS, "sort_keys": sort_keys}
        )
    return yaml.dump(data, Dumper=_NoAliasSafeDumper, **{**_DUMP_DEFAULTS, "sort_keys": sort_keys})


if yaml.__with_libyaml__:

    class _NoAliasCSafeDumper(yaml.CSafeDumper):
        """libyaml's emitter with ``_NoAliasSafeDumper``'s no-alias rule."""

        def ignore_aliases(self, data: Any) -> bool:
            return True

else:  # pragma: no cover - PyYAML built without libyaml
    _NoAliasCSafeDumper = _NoAliasSafeDumper  # type: ignore[misc]


# Scalars both emitters write identically: printable ASCII that is short or
# has no space to fold at (hashes, URLs, paths). Keys stay short too: past
# ~123 chars the Python emitter writes ``? key`` where libyaml keeps
# ``key:``. A document holding anything else keeps the Python emitter.
_EMITTER_SAFE_MAX = 64


def _emitter_agnostic(value: Any) -> bool:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if not (item.isascii() and item.isprintable()):
                return False
            if len(item) > _EMITTER_SAFE_MAX and " " in item:
                return False
        elif isinstance(item, dict):
            for key in item:
                if isinstance(key, str) and len(key) > _EMITTER_SAFE_MAX:
                    return False
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif not (item is None or isinstance(item, (bool, int, float))):
            return False
    return True


def machine_yaml_to_str(data: Any) -> str:
    """:func:`yaml_to_str` for APM-written machine documents (``apm.lock.yaml``).

    Emitted by libyaml when every scalar is one both emitters write the same
    way, so the bytes equal :func:`yaml_to_str`'s on every host (a
    differential over every lockfile fixture and fuzzed documents guards it).
    """
    dumper = _NoAliasCSafeDumper if _emitter_agnostic(data) else _NoAliasSafeDumper
    return yaml.dump(data, Dumper=dumper, **_DUMP_DEFAULTS)


def write_yaml_text_atomic(
    path: str | Path,
    content: str,
    *,
    tmp_suffix: str = ".tmp",
    newline: str = "\n",
) -> None:
    """Atomically replace a YAML file with already-rendered text.

    The canonical atomic writer creates the replacement beside the target
    before moving it into place. If the write or replace fails, the original
    file remains untouched. Its deterministic LF policy keeps the on-disk
    bytes identical on every OS; ``newline="\r\n"`` instead keeps a user's
    CRLF file in CRLF when an edit rewrites it in place.
    """
    from .atomic_io import atomic_write_text

    target = Path(path)
    if newline == "\r\n":
        content = content.replace("\r\n", "\n").replace("\n", "\r\n")
    atomic_write_text(
        target,
        content,
        temp_prefix=f".{target.name}.",
        temp_suffix=tmp_suffix,
        normalize_line_endings=newline != "\r\n",
    )
