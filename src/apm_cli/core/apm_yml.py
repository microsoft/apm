"""Schema parser for the targets/target field in apm.yml (#1154).

Rules:
  - 'targets: [a, b]'  -> ['a', 'b']   (canonical, plural)
  - 'target: a'        -> ['a']         (singular sugar)
  - 'target: "a,b"'    -> ['a', 'b']   (CSV sugar)
  - 'target: [a, b]'   -> ['a', 'b']   (list sugar under singular key, #1188)
  - both present       -> raise ConflictingTargetsError
  - neither present    -> []            (empty = auto-detect upstream)

Validates each token against CANONICAL_TARGETS.
"""

from __future__ import annotations

from apm_cli.core.errors import (
    ConflictingTargetsError,
    EmptyTargetsListError,
    UnknownTargetError,
    render_conflicting_schema_error,
    render_unknown_target_error,
)
from apm_cli.core.target_catalog import (
    TargetCapability,
    canonical_target_token,
    get_target_capability,
    is_vendor_target_id,
    manifest_target_names,
)

# Canonical target names accepted by APM.
CANONICAL_TARGETS: frozenset[str] = manifest_target_names()

# --- Legacy 'all' migration bridge (#2271) ---------------------------------
# 'all' predates the canonical catalog (#1154): manifests published before
# 0.25.0 could legally declare `targets: [all]`, meaning "no restriction".
# The catalog keeps 'all' flag-only by design, but already-published tags
# cannot be re-validated, so the parser folds the token to the
# field-omitted behavior (fall through to --target / auto-detect) and warns
# once per process. Hard rejection returns after a deprecation window.

_legacy_all_warned: bool = False
_LEGACY_ALL_TARGET_NAME = "all"
_EMPTY_TARGETS_MESSAGE = (
    "'targets:' in apm.yml is empty\n"
    "\n"
    "Name at least one target, or write 'targets: []' if the team commits no\n"
    "harness files.\n"
    "\n"
    "Fix with one of:\n"
    "\n"
    "  apm targets                            # see all supported harnesses\n"
    "  apm install <pkg> --target claude\n"
    "  apm init\n"
    "\n"
    "Or update apm.yml:\n"
    "\n"
    "  targets:\n"
    "    - claude"
)


def _reset_legacy_all_warning() -> None:
    """Test hook: re-arm the once-per-process legacy 'all' warning."""
    global _legacy_all_warned
    _legacy_all_warned = False


def _fold_legacy_all(tokens: list[str]) -> tuple[list[str], bool]:
    """Split the legacy 'all' token out of *tokens*.

    Returns ``(remaining_tokens, folded)`` where *folded* is True when the
    token was present. Callers validate the remainder first and only then
    emit the warning via :func:`_warn_legacy_all_once`, so a manifest that
    still hard-fails on a sibling token does not consume the warning latch.
    """
    if _LEGACY_ALL_TARGET_NAME not in tokens:
        return tokens, False
    return [t for t in tokens if t != _LEGACY_ALL_TARGET_NAME], True


def _warn_legacy_all_once() -> None:
    """Emit the legacy 'all' deprecation warning at most once per process.

    Dependency graphs can contain many affected manifests; one warning is
    enough. The unlocked check-then-set is a benign race: a concurrent
    parse can at worst duplicate the warning, never suppress it.
    """
    global _legacy_all_warned
    if _legacy_all_warned:
        return
    _legacy_all_warned = True
    from apm_cli.core.deprecations import deprecation_message
    from apm_cli.utils.console import _rich_warning

    _rich_warning(deprecation_message("manifest-targets-all"), symbol="warning")


def _enabled_experimental_target(token: str, capability: TargetCapability | None) -> bool:
    """Whether *token* names an experimental target whose flag is enabled.

    ``--target`` accepts such a target and gates it on the same flag, so the
    manifest accepts it too (#5815); a disabled one stays an unknown target.
    """
    if capability is None or capability.mcp_only or capability.experimental_flag is None:
        return False
    if token != capability.name:
        return False
    from apm_cli.core.experimental import is_enabled

    return is_enabled(capability.experimental_flag, create_config=False)


def is_manifest_target(name: str) -> bool:
    """Whether *name* (a canonical target name) can be declared in ``apm.yml``.

    The stable manifest targets, plus an experimental target while its flag
    is enabled. The one answer for parsing and for manifest reconciliation.
    """
    try:
        capability = get_target_capability(name)
    except KeyError:
        return False
    return name in CANONICAL_TARGETS or _enabled_experimental_target(name, capability)


def _validate_canonical(tokens: list[str]) -> None:
    """Validate every token is in CANONICAL_TARGETS. Raises UnknownTargetError.

    An experimental target is valid only while its flag is enabled.
    """
    for token in tokens:
        if is_vendor_target_id(token):
            continue
        try:
            capability = get_target_capability(token)
        except KeyError:
            capability = None
        if _enabled_experimental_target(token, capability):
            continue
        if (
            token not in CANONICAL_TARGETS
            or capability is None
            or capability.experimental_flag is not None
            or capability.mcp_only
        ):
            raise UnknownTargetError(render_unknown_target_error(token, sorted(CANONICAL_TARGETS)))


def _validate_and_fold_legacy_all(tokens: list[str]) -> list[str]:
    """Validate tokens and fold legacy 'all' to the omitted-field behavior.

    Deprecated aliases (``vscode``) are canonicalised to the target they
    select and deduplicated; the consumer manifest's warning is emitted by
    the declaration owner (``models/manifest_targets.py``).
    """
    tokens = list(dict.fromkeys(canonical_target_token(token) for token in tokens))
    tokens, folded = _fold_legacy_all(tokens)
    _validate_canonical(tokens)
    if folded:
        _warn_legacy_all_once()
        return []
    return tokens


def declares_empty_team(yaml_data: dict) -> bool:
    """Whether apm.yml declares ``targets: []``: the team commits no harness files."""
    raw = yaml_data.get("targets")
    return isinstance(raw, list) and len(raw) == 0 and "target" not in yaml_data


def parse_targets_field(
    yaml_data: dict,
    *,
    allow_empty_singular: bool = True,
) -> list[str]:
    """Parse targets/target from raw apm.yml data dict.

    Returns a canonical list of target names. Empty list means neither
    key was present (caller should fall through to auto-detect) or
    ``targets: []`` declares a team that commits no harness files
    (OpenAPM req-mf-030); :func:`declares_empty_team` tells them apart. Existing
    consumers retain the historical empty-singular fallback by default;
    authoritative readers can set ``allow_empty_singular=False`` to fail
    closed instead.
    """
    has_targets = "targets" in yaml_data
    has_target = "target" in yaml_data

    # Mutex check
    if has_targets and has_target:
        raise ConflictingTargetsError(render_conflicting_schema_error())

    if has_targets:
        raw = yaml_data["targets"]
        if isinstance(raw, list) and len(raw) == 0:
            return []
        if raw is None:
            raise EmptyTargetsListError(_EMPTY_TARGETS_MESSAGE)
        if not isinstance(raw, list):
            # Single value under targets: key, treat as one-element list
            raw = [str(raw)]
        tokens = [str(t).strip() for t in raw if str(t).strip()]
        if not tokens:
            raise EmptyTargetsListError(_EMPTY_TARGETS_MESSAGE)
        return _validate_and_fold_legacy_all(tokens)

    if has_target:
        raw = yaml_data["target"]
        if raw is None:
            if allow_empty_singular:
                return []
            raise EmptyTargetsListError(_EMPTY_TARGETS_MESSAGE)
        if isinstance(raw, list):
            # YAML list sugar: 'target: [claude, copilot]' or block list.
            # Empty list under singular key falls through to auto-detect
            # (consistent with 'target:' with no value).
            tokens = [str(t).strip() for t in raw if str(t).strip()]
            if not tokens:
                if allow_empty_singular:
                    return []
                raise EmptyTargetsListError(_EMPTY_TARGETS_MESSAGE)
            return _validate_and_fold_legacy_all(tokens)
        raw_str = str(raw).strip()
        if not raw_str:
            if allow_empty_singular:
                return []
            raise EmptyTargetsListError(_EMPTY_TARGETS_MESSAGE)
        # CSV sugar: "claude,copilot" -> ['claude', 'copilot']
        tokens = [t.strip() for t in raw_str.split(",") if t.strip()]
        if not tokens and not allow_empty_singular:
            raise EmptyTargetsListError(_EMPTY_TARGETS_MESSAGE)
        return _validate_and_fold_legacy_all(tokens)

    # Neither key present
    return []
