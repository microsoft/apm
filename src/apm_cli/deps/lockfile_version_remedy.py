"""Name the remedy for a lockfile version this APM cannot read (#4233, #5549, req-lk-004).

The only remedy is an APM that reads that format: moving the lockfile aside
and regenerating it would discard what the newer APM recorded.
"""

from __future__ import annotations

import re
from pathlib import Path

_VERSION = re.compile(r"Unsupported lockfile version (.+?);")


def with_version_remedy(exc: Exception, path: Path) -> Exception:
    """Return *exc* naming its remedy for *path*: upgrade APM.

    Any other lockfile error, or one that already names its remedies, is
    returned unchanged. The new error carries ``version`` and the structured
    ``remediations`` for machine-readable reports.
    """
    from ..core import remediation
    from .lockfile import UnsupportedLockfileVersionError

    if not isinstance(exc, UnsupportedLockfileVersionError) or getattr(exc, "remediations", ()):
        return exc
    match = _VERSION.search(str(exc))
    version = match.group(1) if match else "'unknown'"
    upgrade = remediation.LOCKFILE_VERSION_UPGRADE_APM.bind(version=version)
    error = type(exc)(f"{exc}. {upgrade.sentence()}")
    error.version = version.strip("'")
    error.remediations = (upgrade,)
    error.__cause__ = exc
    return error
