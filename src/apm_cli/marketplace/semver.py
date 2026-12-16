"""Semver parsing and range matching: the one range grammar APM reads.

Parses exact versions and ranges under the OpenAPM v0.1 section 7.3.1 table
for ``marketplace.yml`` constraints, marketplace ``version:``, git ``ref:``
and registry selectors alike:

* Exact: ``"1.2.3"`` / ``"=1.2.3"``
* Caret: ``"^1.2.3"``, ``"^2.0"``, ``"^1"`` (compatible with major)
* Tilde: ``"~1.2.3"``, ``"~1.4"``, ``"~1"`` (compatible with minor)
* Comparison: ``">=1.4"``, ``">1.2.3"``, ``"<=1.4"``, ``"<3"``
* Wildcard: ``"1.2.x"`` / ``"1.x"`` / ``"*"``
* AND: ``">=1.0.0 <2.0.0"`` or ``">=1.0, <2.0"``; OR: ``"^1 || ^2"``
* Hyphen: ``"1.2 - 2.3"``

Prerelease identifiers are compared per the semver 2.0.0 spec:
numeric identifiers sort before alphanumeric, and a prerelease version
always has lower precedence than the same version without a prerelease.
Build metadata is stored but ignored during comparison.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass

__all__ = [
    "RANGE_FORMS_HINT",
    "SemVer",
    "SemverRange",
    "compared_with_pin",
    "literal_version_hint",
    "looks_like_range",
    "parse_range",
    "parse_semver",
    "prerelease_allowed",
    "range_alternatives",
    "satisfies_range",
]

# ---------------------------------------------------------------------------
# Regex
# ---------------------------------------------------------------------------

# SemVer 2.0.0 grammar: ASCII digits only, and numeric identifiers
# (core parts and numeric prerelease ids) carry no leading zeros.
_NUMERIC_ID = r"(?:0|[1-9][0-9]*)"
_PRERELEASE_ID = rf"(?:{_NUMERIC_ID}|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_SEMVER_RE = re.compile(
    rf"^({_NUMERIC_ID})\.({_NUMERIC_ID})\.({_NUMERIC_ID})"
    rf"(?:-({_PRERELEASE_ID}(?:\.{_PRERELEASE_ID})*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=False)
class SemVer:
    """Parsed semantic version.

    Instances are frozen, hashable, and support all comparison operators.
    Ordering follows the semver 2.0.0 specification.
    """

    major: int
    minor: int
    patch: int
    prerelease: str  # empty string means no prerelease
    build_meta: str  # ignored in comparisons

    @property
    def is_prerelease(self) -> bool:
        """Return ``True`` when this version carries a prerelease tag."""
        return self.prerelease != ""

    def _cmp_tuple(self) -> tuple:
        """Return a tuple suitable for comparison.

        Prerelease versions have lower precedence than their release
        counterpart.  When both have prerelease identifiers, they are
        compared lexicographically by dot-separated identifier.
        """
        if not self.prerelease:
            # Release: sorts after any prerelease of same major.minor.patch
            return (self.major, self.minor, self.patch, 1, ())
        parts: list[tuple[int, int, str]] = []
        for ident in self.prerelease.split("."):
            if ident.isdigit():
                parts.append((0, int(ident), ""))
            else:
                parts.append((1, 0, ident))
        return (self.major, self.minor, self.patch, 0, tuple(parts))

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._cmp_tuple() < other._cmp_tuple()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._cmp_tuple() <= other._cmp_tuple()

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._cmp_tuple() > other._cmp_tuple()

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._cmp_tuple() >= other._cmp_tuple()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._cmp_tuple() == other._cmp_tuple()

    def __hash__(self) -> int:
        return hash(self._cmp_tuple())


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def parse_semver(text: str) -> SemVer | None:
    """Parse a semver string into a ``SemVer`` instance.

    Returns ``None`` when *text* does not match the SemVer 2.0.0 grammar
    (for example ``01.2.3``, ``1.2.3-01`` or non-ASCII digits). This is the
    one exact-version parser; callers needing an exact release reuse it.

    Examples
    --------
    >>> parse_semver("1.2.3")
    SemVer(major=1, minor=2, patch=3, prerelease='', build_meta='')
    >>> parse_semver("not-a-version") is None
    True
    """
    m = _SEMVER_RE.match(text)
    if not m:
        return None
    return SemVer(
        major=int(m.group(1)),
        minor=int(m.group(2)),
        patch=int(m.group(3)),
        prerelease=m.group(4) or "",
        build_meta=m.group(5) or "",
    )


# ---------------------------------------------------------------------------
# Range grammar (OpenAPM v0.1 section 7.3.1)
# ---------------------------------------------------------------------------

# The forms a readable range takes, for diagnostics that refuse one.
RANGE_FORMS_HINT = (
    "an exact version (2.3.1 or =2.3.1), ^2.0, ~1.4, >=1.4, >=2.0 <3, 1.5.x, *, "
    "^1 || ^2 or 1.2 - 2.3"
)

_PARTIAL_RE = re.compile(
    rf"^({_NUMERIC_ID}|[xX*])(?:\.({_NUMERIC_ID}|[xX*])(?:\.({_NUMERIC_ID}|[xX*]))?)?$"
)
_OPERATORS = (">=", "<=", ">", "<", "^", "~", "=")
_LIST_SEPARATOR_RE = re.compile(r"\s*,\s*|\s+")

# One comparator: (operator, bound), operator in >=, >, <, <=, ==.
_Comparator = tuple[str, SemVer]


@dataclass(frozen=True)
class _Partial:
    """A version with trailing parts left open (``1.4`` or ``1.x`` -> major 1, minor 4/None)."""

    major: int | None
    minor: int | None
    patch: int | None
    exact: SemVer | None  # set when all three parts and any pre-release were written


@dataclass(frozen=True)
class SemverRange:
    """A parsed range: OR-ed alternatives, each an AND of comparators."""

    alternatives: tuple[tuple[_Comparator, ...], ...]
    # Per alternative, the [major, minor, patch] tuples it names with a
    # pre-release (section 7.3.1); node-semver scopes the opt-in to that set.
    prerelease_tuples: tuple[frozenset[tuple[int, int, int]], ...]


def _bound(major: int, minor: int, patch: int, prerelease: str = "") -> SemVer:
    return SemVer(major, minor, patch, prerelease, "")


def _floor(p: _Partial) -> SemVer:
    """Lowest release a partial covers (``1.4`` -> ``1.4.0``)."""
    return p.exact or _bound(p.major or 0, p.minor or 0, p.patch or 0)


def _next_release(p: _Partial) -> SemVer:
    """Lowest release above every version a partial covers (``1.4`` -> ``1.5.0``)."""
    edge = _ceiling(p)
    return _bound(edge.major, edge.minor, edge.patch)


def _ceiling(p: _Partial) -> SemVer:
    """Exclusive upper edge below every pre-release of the next partial (``1.4`` -> ``1.5.0-0``)."""
    if p.minor is None:
        return _bound((p.major or 0) + 1, 0, 0, "0")
    if p.patch is None:
        return _bound(p.major or 0, p.minor + 1, 0, "0")
    return _bound(p.major or 0, p.minor, p.patch + 1, "0")


def _parse_partial(text: str) -> _Partial | None:
    exact = parse_semver(text)
    if exact is not None:
        return _Partial(exact.major, exact.minor, exact.patch, exact)
    m = _PARTIAL_RE.match(text)
    if not m:
        return None
    parts: list[int | None] = []
    for group in m.groups():
        if group is None or group in "xX*":
            parts.append(None)
        elif parts and parts[-1] is None:
            return None  # a number after a wildcard (1.x.3)
        else:
            parts.append(int(group))
    while len(parts) < 3:
        parts.append(None)
    return _Partial(parts[0], parts[1], parts[2], None)


def _x_range(p: _Partial) -> tuple[_Comparator, ...]:
    """``1.4`` / ``1.4.x``: every release on that tuple (a pre-release only when named)."""
    if p.exact is not None:
        return (("==", p.exact),)
    if p.major is None:
        return ()
    return ((">=", _floor(p)), ("<", _ceiling(p)))


def _caret(p: _Partial) -> tuple[_Comparator, ...]:
    low = _floor(p)
    if p.major is None:
        return ()
    if p.major > 0 or p.minor is None:
        high = _bound(p.major + 1, 0, 0, "0")
    elif p.minor > 0 or p.patch is None:
        high = _bound(0, p.minor + 1, 0, "0")
    else:
        high = _bound(0, 0, p.patch + 1, "0")
    return ((">=", low), ("<", high))


def _tilde(p: _Partial) -> tuple[_Comparator, ...]:
    if p.major is None:
        return ()
    if p.minor is None:
        return ((">=", _floor(p)), ("<", _bound(p.major + 1, 0, 0, "0")))
    return ((">=", _floor(p)), ("<", _bound(p.major, p.minor + 1, 0, "0")))


def _comparator(op: str, p: _Partial) -> tuple[_Comparator, ...] | None:
    if p.major is None:
        return () if op in (">=", "<=") else None
    if p.exact is not None:
        return ((op, p.exact),)
    if op == ">=":
        return ((">=", _floor(p)),)
    if op == ">":
        return ((">=", _next_release(p)),)
    if op == "<":
        return (("<", _bound(p.major, p.minor or 0, p.patch or 0, "0")),)
    return (("<", _ceiling(p)),)  # <=


def _parse_component(token: str) -> tuple[_Comparator, ...] | None:
    for op in _OPERATORS:
        if token.startswith(op):
            partial = _parse_partial(token[len(op) :])
            if partial is None:
                return None
            if op == "^":
                return _caret(partial)
            if op == "~":
                return _tilde(partial)
            if op == "=":
                return _x_range(partial)
            return _comparator(op, partial)
    partial = _parse_partial(token)
    if partial is None:
        return None
    # A bare partial with no operator or wildcard (``1.4``) is a literal ref, not a range.
    if partial.exact is None and not any(c in token for c in "xX*"):
        return None
    return _x_range(partial)


def _parse_hyphen(low_text: str, high_text: str) -> tuple[_Comparator, ...] | None:
    low, high = _parse_partial(low_text), _parse_partial(high_text)
    if low is None or high is None:
        return None
    comparators: list[_Comparator] = []
    if low.major is not None:
        comparators.append((">=", _floor(low)))
    if high.exact is not None:
        comparators.append(("<=", high.exact))
    elif high.major is not None:
        comparators.append(("<", _ceiling(high)))
    return tuple(comparators)


def _parse_alternative(text: str) -> tuple[_Comparator, ...] | None:
    tokens = _LIST_SEPARATOR_RE.split(text.strip())
    if not tokens or "" in tokens:
        return None
    if len(tokens) == 3 and tokens[1] == "-":
        return _parse_hyphen(tokens[0], tokens[2])
    comparators: list[_Comparator] = []
    for token in tokens:
        parsed = _parse_component(token)
        if parsed is None:
            return None
        comparators.extend(parsed)
    return tuple(comparators)


# A value written as a range: an operator prefix, ``||``, a spaced hyphen or a
# wildcard part that ends its token (``1.x``, not the literal ``1.xml``).
_RANGE_SHAPE_RE = re.compile(
    r"^(?:>=|<=|>|<|\^|~|=)|\||(?:^|\s)-(?:\s|$)|^\d+\.(?:\d+\.)?[xX*](?:\.[\dxX*]+)?(?:[\s,]|$)|^[xX*]$"
)


def looks_like_range(spec: str) -> bool:
    """Whether *spec* is written as a range, so failing :func:`parse_range` is an error.

    A literal ref (a branch, a tag, a commit SHA, a bare number) has none of
    these shapes and stays literal (#6702).
    """
    return bool(_RANGE_SHAPE_RE.search(spec.strip()))


# Too short for a commit (APM reads 7 to 40 hex digits as one): only a tag or branch.
_SHORT_BARE_NUMBER_RE = re.compile(r"^\d{1,6}$")


def literal_version_hint(ref: str) -> str:
    """The advice for a bare number no tag or branch is named (#6702), or ``""``.

    ``2`` is a literal git ref, not a version; a remote without it gets the
    range forms that select a version instead.
    """
    if not _SHORT_BARE_NUMBER_RE.match(ref or ""):
        return ""
    return (
        f" '{ref}' is read as a literal git ref (a tag or branch), not a version. "
        f"To select a version, use the range ^{ref} (>={ref}.0.0 <{int(ref) + 1}.0.0) "
        f"or ={ref}.0.0."
    )


@functools.lru_cache(maxsize=512)
def parse_range(range_spec: str) -> SemverRange | None:
    """Parse a range under the OpenAPM v0.1 section 7.3.1 table, or ``None``.

    The one range grammar: the registry gate, git ``ref:`` classification and
    every tag selector read ranges through it. Partial versions read as the
    table does (``^2.0`` is ``>=2.0.0 <3.0.0``, ``~1.4`` is ``>=1.4.0 <1.5.0``,
    ``>=1.4`` is ``>=1.4.0``); ``,`` or whitespace is AND, ``||`` is OR and
    ``a - b`` is a hyphen range. A bare partial with neither an operator nor a
    wildcard (``1.4``) is not a range, so a git ref spelled that way stays a
    literal branch or tag.
    """
    spec = range_spec.strip()
    if not spec:
        return None
    alternatives = []
    named: list[frozenset[tuple[int, int, int]]] = []
    for text in spec.split("||"):
        parsed = _parse_alternative(text)
        if parsed is None:
            return None
        alternatives.append(parsed)
        named.append(_prerelease_tuples_named(text))
    return SemverRange(tuple(alternatives), tuple(named))


def _prerelease_tuples_named(text: str) -> frozenset[tuple[int, int, int]]:
    named = set()
    for token in re.split(r"[\s,]+", text.strip()):
        operand = parse_semver(token.lstrip("<>=^~"))
        if operand is not None and operand.is_prerelease:
            named.add((operand.major, operand.minor, operand.patch))
    return frozenset(named)


_CMP = {
    ">=": lambda v, b: v >= b,
    ">": lambda v, b: v > b,
    "<=": lambda v, b: v <= b,
    "<": lambda v, b: v < b,
    "==": lambda v, b: v == b,
}


def satisfies_range(version: SemVer, range_spec: str) -> bool:
    """Check if *version* satisfies a semver range specification.

    Reads every form of the OpenAPM v0.1 section 7.3.1 table through
    :func:`parse_range`. An empty *range_spec* matches everything; a range
    :func:`parse_range` cannot read matches nothing.
    """
    if not range_spec.strip():
        return True
    parsed = parse_range(range_spec)
    if parsed is None:
        return False
    return any(
        all(_CMP[op](version, bound) for op, bound in alternative)
        for alternative in parsed.alternatives
    )


def prerelease_allowed(version: SemVer, range_spec: str) -> bool:
    """Whether *version* may be selected for *range_spec* (OpenAPM v0.1 section 7.3.1).

    A release is always eligible. A pre-release is eligible only through a
    ``||`` alternative that names a pre-release on the same ``[major, minor,
    patch]`` tuple and that the version satisfies, so an exact pre-release pin
    selects that tag, ``>=1.0.0`` never selects ``2.0.0-beta`` and
    ``* || =1.2.3-beta.1`` never selects ``1.2.3-beta.2``. The one owner for
    registry, git-tag and marketplace ``version:`` selection (#3466, #5982).
    """
    if not version.is_prerelease:
        return True
    parsed = parse_range(range_spec)
    if parsed is None:
        return False
    version_tuple = (version.major, version.minor, version.patch)
    return any(
        version_tuple in named and all(_CMP[op](version, bound) for op, bound in alternative)
        for alternative, named in zip(parsed.alternatives, parsed.prerelease_tuples, strict=True)
    )


def compared_with_pin(version: SemVer, pin: SemVer | None) -> bool:
    """Whether a tag at *version* is compared against an installed tag *pin* (#6646).

    A stable pin compares against releases only, so a newer pre-release never
    hides a newer release; a pre-release pin compares against every version in
    SemVer order. A pin that is not SemVer (``None``) keeps every tag. The
    pre-release eligibility owner for ``apm outdated`` tag pins.
    """
    return not version.is_prerelease or pin is None or pin.is_prerelease


def range_alternatives(range_spec: str) -> list[list[str]] | None:
    """The written components of each ``||`` alternative, or ``None`` when unreadable.

    A hyphen range stays one ``"a - b"`` component. Policy judges the shape a
    user declared from these, never a re-derived spelling.
    """
    if parse_range(range_spec) is None:
        return None
    result = []
    for text in range_spec.strip().split("||"):
        tokens = _LIST_SEPARATOR_RE.split(text.strip())
        if len(tokens) == 3 and tokens[1] == "-":
            tokens = [" - ".join((tokens[0], tokens[2]))]
        result.append(tokens)
    return result
