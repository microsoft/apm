"""User-facing hints for gated install targets."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from apm_cli.core.remediation import EXPERIMENTAL_FLAG_DISABLED
from apm_cli.core.target_catalog import get_target_capability


class _TargetLike(Protocol):
    """Minimal resolved-target interface used by hint rendering."""

    name: str


class _LoggerLike(Protocol):
    """Minimal logger interface used by hint rendering."""

    def progress(self, message: str, *, symbol: str) -> None:
        """Render an informational progress message."""


def emit_disabled_experimental_target_hint(
    requested_target: str,
    resolved_targets: Iterable[_TargetLike],
    logger: _LoggerLike | None,
    *,
    create_config: bool = True,
) -> bool:
    """Emit the canonical enable hint when an explicit target is flag-gated."""
    if requested_target == "all":
        return False

    try:
        capability = get_target_capability(requested_target)
    except KeyError:
        return False
    if capability.experimental_flag is None:
        return False
    if any(target.name == capability.name for target in resolved_targets):
        return False

    from apm_cli.core.experimental import is_enabled

    if is_enabled(capability.experimental_flag, create_config=create_config):
        return False
    if logger is not None:
        flag = capability.experimental_flag.replace("_", "-")
        logger.progress(
            f"The '{capability.name}' target requires an experimental flag. "
            f"{EXPERIMENTAL_FLAG_DISABLED.bind(flag=flag).sentence()}",
            symbol="info",
        )
    return True


def _requested_target_names(requested: str | Iterable[str] | None) -> list[str]:
    """Split a ``--target`` value (comma string or list) into target names."""
    if not requested:
        return []
    values = [requested] if isinstance(requested, str) else list(requested)
    return [name.strip() for value in values for name in str(value).split(",") if name.strip()]


def only_disabled_experimental_targets(
    requested: str | Iterable[str] | None,
    logger: _LoggerLike | None,
    *,
    create_config: bool = True,
) -> bool:
    """Emit the enable hints and return True when every ``--target`` is a disabled experimental one.

    A request naming any other target emits nothing and returns False (#6328).
    """
    names = _requested_target_names(requested)
    if not names or not all(
        emit_disabled_experimental_target_hint(name, (), None, create_config=create_config)
        for name in names
    ):
        return False
    for name in names:
        emit_disabled_experimental_target_hint(name, (), logger, create_config=create_config)
    return True


def gate_personal_targets(ctx, requested: str | Iterable[str] | None) -> None:
    """Drop each personal harness whose experimental flag is off: the same enabled gate
    a team target passes (#6612 review, #6608 security). A harness the user did not name
    in ``--target`` (a saved default or a detected choice) gets the canonical enable hint
    here; one named in ``--target`` was already hinted by the targets phase."""
    named = set(_requested_target_names(requested))
    create_config = getattr(ctx, "create_config", True)
    kept = []
    for name in getattr(ctx, "personal_targets", ()) or ():
        if not emit_disabled_experimental_target_hint(name, (), None, create_config=create_config):
            kept.append(name)
        elif name not in named:
            emit_disabled_experimental_target_hint(
                name, (), getattr(ctx, "logger", None), create_config=create_config
            )
    ctx.personal_targets = tuple(kept)
