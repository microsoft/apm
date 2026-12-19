"""Read owner for ``apm.yml`` manifests: one mapping per top-level key, no anchors.

YAML loaders disagree on duplicate mapping keys: the bounded PyYAML loader
keeps the last value silently, while the ruamel round-trip loader raises a
parser-internal error. A manifest with two ``dependencies:`` blocks (a
common merge-conflict leftover) would therefore drop packages on one path
and fail with an unreadable traceback-style message on another.

OpenAPM req-mf-020(b) also requires a consumer to reject YAML anchors and
aliases (``&name`` / ``*name``) in a manifest.

Every ``apm.yml`` read routes through this module so the file is rejected with
one actionable error before any command touches the project.
"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

import yaml

_MERGE_TAG = "tag:yaml.org,2002:merge"


class InvalidManifestError(ValueError):
    """An ``apm.yml`` that every command refuses before touching the project."""


class DuplicateManifestKeyError(InvalidManifestError):
    """Raised when an ``apm.yml`` declares the same top-level key twice."""

    def __init__(self, path: Path, key: str, first_line: int, second_line: int) -> None:
        self.path = path
        self.key = key
        self.lines = (first_line, second_line)
        if first_line == second_line:
            where, remedy = f"on line {first_line}", f"Merge both '{key}' entries into one"
        else:
            where = f"(lines {first_line} and {second_line})"
            remedy = f"Merge both '{key}:' blocks into one"
        super().__init__(
            f"{path} declares the top-level key '{key}' twice {where}, so one of "
            f"them would be ignored. {remedy}, then retry."
        )


def _compose_root(text: str) -> yaml.MappingNode | None:
    """The manifest's top-level mapping node, built without expanding aliases or merge
    keys; None for malformed or over-deep YAML, which the bounded loader reports.

    The duplicate-key and bucket checks of one text share one compose, through a
    one-entry memo that, like the others, never keeps an oversized text."""
    root = _composed_roots.get(text)
    if root is _TextMemo._MISS:
        try:
            root = yaml.compose(text, Loader=yaml.SafeLoader)
        except (yaml.YAMLError, RecursionError):
            root = None
        root = root if isinstance(root, yaml.MappingNode) else None
        _composed_roots.put(text, root)
    return root


def reject_duplicate_manifest_keys(path: Path, text: str) -> None:
    """Raise :class:`DuplicateManifestKeyError` for a repeated top-level key."""
    _reject_duplicate_keys(path, _compose_root(text))


def _reject_duplicate_keys(path: Path, root: yaml.MappingNode | None) -> None:
    if root is None:
        return
    first_lines: dict[str, int] = {}
    for key_node, _value_node in root.value:
        if not isinstance(key_node, yaml.ScalarNode) or key_node.tag == _MERGE_TAG:
            continue
        line = key_node.start_mark.line + 1
        first = first_lines.get(key_node.value)
        if first is not None:
            raise DuplicateManifestKeyError(path, key_node.value, first, line)
        first_lines[key_node.value] = line


class DependencyListShapeError(InvalidManifestError):
    """Raised when ``dependencies.apm`` or ``.mcp`` is not a list (#7081).

    Such a value was skipped, so nothing in that bucket installed and nothing said
    so. A single value is never read as a one-item list: the fix is the list.
    """

    def __init__(self, path: Path, field: str, line: int, kind: str, fix: str) -> None:
        self.path = path
        self.field = field
        self.line = line
        super().__init__(
            f"{path}: '{field}' on line {line} must be a list, but it is a {kind}, so "
            f"nothing in it would install. Write it as a list: '{fix}', then retry."
        )


_LIST_SECTIONS = ("dependencies", "devDependencies")
_LIST_BUCKETS = frozenset({"mcp", "apm"})
_NULL_TAG = "tag:yaml.org,2002:null"


def _effective_items(node: yaml.MappingNode) -> list[tuple[str, yaml.ScalarNode, yaml.Node]]:
    """``(key, key node, value node)`` for each scalar key *node* holds once its ``<<``
    merges are applied: an explicit key wins, then earlier merged mappings win over
    later ones, as the loader merges them. A non-scalar key is left to the loader."""
    items: dict[str, tuple[yaml.ScalarNode, yaml.Node]] = {}
    pending = [node]
    while pending:
        mapping = pending.pop(0)
        merged: list[yaml.MappingNode] = []
        for key_node, value_node in mapping.value:
            if not isinstance(key_node, yaml.ScalarNode):
                continue
            if key_node.tag == _MERGE_TAG:
                sources = (
                    value_node.value if isinstance(value_node, yaml.SequenceNode) else [value_node]
                )
                merged.extend(source for source in sources if isinstance(source, yaml.MappingNode))
                continue
            items.setdefault(key_node.value, (key_node, value_node))
        pending[:0] = merged
    return [(key, key_node, value_node) for key, (key_node, value_node) in items.items()]


def _reject_single_value_buckets(path: Path, root: yaml.MappingNode | None) -> None:
    """Raise :class:`DependencyListShapeError` for an ``apm:`` or ``mcp:`` bucket that is
    a single value or a non-empty mapping; an empty bucket (null, ``[]`` or ``{}``)
    stays empty, as before."""
    for section, _key_node, section_node in _effective_items(root) if root is not None else ():
        if section not in _LIST_SECTIONS or not isinstance(section_node, yaml.MappingNode):
            continue
        for bucket, bucket_node, value_node in _effective_items(section_node):
            if bucket not in _LIST_BUCKETS or isinstance(value_node, yaml.SequenceNode):
                continue
            if isinstance(value_node, yaml.MappingNode) and not value_node.value:
                continue  # `{}` declares nothing, as an empty or null bucket (QL 15:46)
            if isinstance(value_node, yaml.ScalarNode):
                if value_node.tag == _NULL_TAG:
                    continue
                from ..utils.credential_rendering import redact_source_echo

                shown = redact_source_echo(value_node.value, value_node.value)
                # A quoted string: the fix keeps one string (no YAML retyping, no split).
                kind, fix = "single value", f"{bucket}: [{json.dumps(shown)}]"
            else:
                kind, fix = "mapping", f"{bucket}: [...]"
            line = bucket_node.start_mark.line + 1
            raise DependencyListShapeError(path, f"{section}.{bucket}", line, kind, fix)


class ManifestAnchorError(InvalidManifestError):
    """Raised when an ``apm.yml`` uses a YAML anchor or alias (req-mf-020(b))."""

    def __init__(self, path: Path, kind: str, name: str, line: int) -> None:
        self.path = path
        self.kind = kind
        self.line = line
        sigil = "&" if kind == "anchor" else "*"
        super().__init__(
            f"{path} uses the YAML {kind} '{sigil}{name}' on line {line}. "
            "apm.yml must not use YAML anchors (&name) or aliases (*name). "
            "Write the value out in full wherever it is used, then retry."
        )


def reject_manifest_anchors(path: Path, text: str) -> None:
    """Raise :class:`ManifestAnchorError` for the first anchor or alias in *text*.

    Scanning tokens never builds or expands the document. Malformed YAML with
    no anchor before the error is left to the bounded manifest loader.
    """
    try:
        for token in yaml.scan(text, Loader=yaml.SafeLoader):
            if isinstance(token, yaml.AnchorToken | yaml.AliasToken):
                kind = "anchor" if isinstance(token, yaml.AnchorToken) else "alias"
                raise ManifestAnchorError(path, kind, token.value, token.start_mark.line + 1)
    except (yaml.YAMLError, RecursionError):
        return


class _TextMemo:
    """A small, thread-safe LRU keyed by exact manifest text.

    One install reads each dependency's ``apm.yml`` several times (resolve,
    reachability, replay, LSP). The checks and the parse below are pure
    functions of the text (the path only names a file in error messages), so
    a text that already passed is not re-scanned; failures are never kept,
    so a bad manifest raises on every read with its own path. Texts longer
    than ``MAX_TEXT_CHARS`` are never kept, so the memo's memory stays bounded
    (at most ``limit`` small texts) whatever a manifest holds.
    """

    _MISS = object()
    MAX_TEXT_CHARS = 256 * 1024

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._entries: OrderedDict[Any, Any] = OrderedDict()
        self._lock = threading.Lock()

    @classmethod
    def _keeps(cls, key: Any) -> bool:
        text = key if isinstance(key, str) else key[-1]
        return len(text) <= cls.MAX_TEXT_CHARS

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def get(self, key: Any) -> Any:
        if not self._keeps(key):
            return self._MISS
        with self._lock:
            value = self._entries.get(key, self._MISS)
            if value is not self._MISS:
                self._entries.move_to_end(key)
            return value

    def put(self, key: Any, value: Any) -> None:
        if not self._keeps(key):
            return
        with self._lock:
            self._entries[key] = value
            while len(self._entries) > self._limit:
                self._entries.popitem(last=False)


_checked_texts = _TextMemo(256)
_composed_roots = _TextMemo(1)
_parsed_texts = _TextMemo(256)


def check_manifest_text(path: str | Path, text: str) -> str:
    """Return *text* after the checks every ``apm.yml`` read applies."""
    if _checked_texts.get(text) is _TextMemo._MISS:
        manifest_path = Path(path)
        reject_duplicate_manifest_keys(manifest_path, text)
        reject_manifest_anchors(manifest_path, text)
        _reject_single_value_buckets(manifest_path, _compose_root(text))
        _checked_texts.put(text, True)
    return text


def read_manifest_text(path: str | Path) -> str:
    """Return ``apm.yml`` text after rejecting duplicate keys, anchors and aliases.

    A manifest sealed after verification (#5838) is served from its verified bytes.
    """
    from ..utils.yaml_io import sealed_bytes

    data = sealed_bytes(path)
    if data is not None:
        return check_manifest_text(path, data.decode("utf-8"))
    return check_manifest_text(path, Path(path).read_text(encoding="utf-8"))


def load_manifest_text(path: str | Path, text: str) -> Any:
    """Load in-memory ``apm.yml`` text, such as a rewrite, with the read checks."""
    from ..utils.yaml_io import load_yaml_str

    return load_yaml_str(check_manifest_text(path, text))


def load_manifest(path: str | Path) -> Any:
    """Load ``apm.yml`` with the bounded loader; every caller gets a private copy."""
    from ..utils.yaml_io import copy_plain_tree, load_yaml_str

    text = read_manifest_text(path)
    key = (load_yaml_str, text)  # a substituted loader never reads another's parse
    parsed = _parsed_texts.get(key)
    if parsed is _TextMemo._MISS:
        parsed = load_yaml_str(text)
        _parsed_texts.put(key, parsed)
    # The checks above refused every anchor and alias, so no node is shared.
    return copy_plain_tree(parsed)


def load_manifest_roundtrip(path: str | Path) -> Any:
    """Load ``apm.yml`` for a comment-preserving rewrite."""
    from ..utils.yaml_io import load_yaml_roundtrip_str

    return load_yaml_roundtrip_str(read_manifest_text(path))
