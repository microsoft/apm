"""Data model of the ``apm list`` inventory (the lens interface contract).

Every type here is a frozen dataclass built from the standard library only, so
the readers, the inventory join and the renderers can share it without
importing anything heavy. Values are observations, never verdicts about what a
harness loaded: the only evidence -> state mapping lives in
:mod:`apm_cli.lens.verdict`.

Vocabulary (closed; see the ``apm list`` JSON contract):

- ``State``: ``ok | modified | missing | orphaned | unverifiable | found``.
  ``found`` is a non-APM observation and renders as ``-`` in text.
- ``Layer``: where an item's origin claim comes from.
- ``Tier``: how much APM knows about that claim (``knows`` = APM recorded it).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Scope = Literal["project", "user", "system"]
State = Literal["ok", "modified", "missing", "orphaned", "unverifiable", "found"]
Layer = Literal[
    "apm-project",
    "apm-user",
    "apm-profile",
    "harness-plugin",
    "org-file",
    "self-reported",
    "unrecorded",
    "not-checked",
]
Tier = Literal["knows", "reads", "self-reported", "unknown"]
Owner = Literal["team", "you", "org", "none"]

Declared = Literal["yes", "no", "n/a"]
Present = Literal["yes", "no", "unknown"]
# One of: enabled, disabled, declared, absent, n/a, unknown. Kept a plain str:
# two of these words are policy-discovery outcomes, whose membership lists the
# architecture guard reserves for policy/outcome_routing.py.
Configured = str
Content = Literal["matches", "modified", "missing", "unverifiable", "not-checked"]
Order = Literal["higher", "lower", "coexist", "unknown"]
CoverageStatus = Literal[
    "read", "absent", "unreadable", "trust-unknown", "truncated", "unsupported"
]

SCOPES: tuple[Scope, ...] = ("project", "user", "system")
STATES: tuple[State, ...] = ("ok", "modified", "missing", "orphaned", "unverifiable", "found")
LAYERS: tuple[Layer, ...] = (
    "apm-project",
    "apm-user",
    "apm-profile",
    "harness-plugin",
    "org-file",
    "self-reported",
    "unrecorded",
    "not-checked",
)
APM_LAYERS: frozenset[str] = frozenset({"apm-project", "apm-user", "apm-profile"})
TIERS: tuple[Tier, ...] = ("knows", "reads", "self-reported", "unknown")
CONTENTS: tuple[Content, ...] = ("matches", "modified", "missing", "unverifiable", "not-checked")
COVERAGE_STATUSES: tuple[CoverageStatus, ...] = (
    "read",
    "absent",
    "unreadable",
    "trust-unknown",
    "truncated",
    "unsupported",
)

# Item kinds, in the fixed section order of the text view.
KINDS: tuple[str, ...] = (
    "skill",
    "agent",
    "instruction",
    "prompt",
    "command",
    "hook",
    "mcp",
    "plugin",
    "canvas",
)


@dataclass(frozen=True)
class Source:
    """Origin of one logical item.

    ``locked`` is filled only from an APM lockfile (``ref``, ``commit``,
    ``version``); frontmatter never fills it. ``self_reported`` holds values
    an item reports about itself, labelled as such. ``record_kind`` is the
    vendor's install-record word (``plugin``, ``extension``...) and ``where``
    the scope-relative root or settings file for non-APM layers.
    """

    layer: Layer
    owner: Owner
    tier: Tier
    package: str | None = None
    profile: str | None = None
    plugin_id: str | None = None
    declared_in: str | None = None
    locked: dict[str, Any] | None = None
    self_reported: dict[str, Any] | None = None
    record_kind: str | None = None
    where: str | None = None
    # A receipt-only file of a personal harness (#6608): this clone's, never the lock's.
    personal: bool = False
    # A kept personal edit whose package the lock no longer installs (#6972): yours now.
    removed: bool = False
    # Internal, never rendered: the scope of the settings entry that activated a
    # plugin install record of another scope (readers fold one into the other).
    declared_scope: Scope | None = None


@dataclass(frozen=True)
class Evidence:
    """Facts observed for one location; :func:`lens.verdict.state` judges them.

    ``content_check`` names the method (``hash``, ``entry-fingerprint``,
    ``path-only``, ``walk``), never a digest value. ``evidence_source`` is the file actually
    read. ``reason`` explains an ``unverifiable`` content result.
    """

    declared: Declared = "n/a"
    present: Present = "yes"
    configured: Configured | None = None
    content: Content = "not-checked"
    content_check: str | None = None
    evidence_source: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class HarnessRef:
    """One harness that documents reading a location.

    ``order`` and ``order_rank`` are set only under a single ``--target``;
    ``order_rank`` is 1 for the first of the observed copies.
    """

    harness: str
    detected: bool
    order: Order | None = None
    order_rank: int | None = None
    rule_url: str | None = None


@dataclass(frozen=True)
class Location:
    """One physical location of an item (deduped by absolute path + entry).

    ``harnesses`` are the readers the reader records document for this path;
    ``targets`` are the APM targets the ledger recorded for it (kept apart).
    ``content_class`` groups same-name copies by content for this run: copies
    with equal classes have the same files; None means not compared. It is a
    per-run label, never a digest, and is not part of the JSON.
    """

    path: str
    entry: str | None
    harnesses: tuple[HarnessRef, ...]
    targets: tuple[str, ...]
    evidence: Evidence
    content_class: int | None = None


@dataclass(frozen=True)
class Item:
    """One logical item. Only proven projections of one APM item collapse."""

    kind: str
    name: str
    scope: Scope
    source: Source
    state: State
    locations: tuple[Location, ...]
    description: str | None = None
    mcp: dict[str, Any] | None = None


@dataclass(frozen=True)
class CoverageCell:
    """Whether one documented source was read, for the Sources read block."""

    harness: str
    scope: Scope
    source: str
    status: CoverageStatus
    reason: str = ""
    doc_url: str = ""


@dataclass(frozen=True)
class NotVisible:
    """A documented channel APM cannot observe from local files."""

    harness: str
    channel: str
    os: tuple[str, ...]
    doc_url: str


@dataclass(frozen=True)
class Inventory:
    """The whole observation. Summary and duplicates are derived by render."""

    context: dict[str, Any]
    items: tuple[Item, ...]
    coverage: tuple[CoverageCell, ...] = field(default_factory=tuple)
    not_visible: tuple[NotVisible, ...] = field(default_factory=tuple)


__all__ = [
    "APM_LAYERS",
    "CONTENTS",
    "COVERAGE_STATUSES",
    "KINDS",
    "LAYERS",
    "SCOPES",
    "STATES",
    "TIERS",
    "Configured",
    "Content",
    "CoverageCell",
    "CoverageStatus",
    "Declared",
    "Evidence",
    "HarnessRef",
    "Inventory",
    "Item",
    "Layer",
    "Location",
    "NotVisible",
    "Order",
    "Owner",
    "Present",
    "Scope",
    "Source",
    "State",
    "Tier",
]
