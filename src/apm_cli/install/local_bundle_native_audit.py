"""``apm audit --ci`` on the native bundle route's registrations (#6823, #6826).

The audit reads only through the route's owners: the receipt layer
(``local_bundle_native_receipt``) for what was written and its recorded fingerprints,
and ``local_bundle_native`` for whether each registration is still admitted.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any


def audit_bundle_natives(
    deploy_root: Path, allow_provider: Callable[[], Any], *, user_scope: bool
) -> list[str]:
    """The findings: each registration its grant no longer admits (the judgement install
    retires by), each plugin copy that no longer carries the fingerprint its receipt
    recorded (the hash install deploys and retires by), and a receipt that cannot be read
    or verified. An unreadable receipt is a finding, never "none".

    cost: the receipt read twice (names and fingerprints, then admission; a small JSON
    file), plus one tree hash per registered plugin copy.
    """
    from apm_cli.install.local_bundle_native import unadmitted_bundle_natives
    from apm_cli.install.local_bundle_native_receipt import (
        BUNDLE_PLUGINS_RELATIVE,
        BundleNativeError,
        _Receipt,
    )
    from apm_cli.native_plugins.record import is_safe_plugin_name
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    if _Receipt.none_recorded():  # no receipt store: nothing registered, nothing to judge
        return []
    try:
        receipt = _Receipt.load(deploy_root, user_scope=user_scope)
        # Every name is gated before any path is built from it: never a folder outside
        # the plugins root (a "../x" or a missing name is a finding, not a join).
        unsafe = [
            f"{slug}: native plugin: unsafe name in receipt"
            for slug, record in sorted(receipt.plugins.items())
            if not isinstance(record, dict) or not is_safe_plugin_name(record.get("name"))
        ]
        if unsafe:
            return unsafe
        found = [
            f"{slug}: native plugin: {reason}"
            for slug, reason in unadmitted_bundle_natives(
                deploy_root, allow_provider, user_scope=user_scope
            )
        ]
    except BundleNativeError as exc:
        return [f"native plugins: cannot read receipt: {exc}"]
    root = Path(deploy_root).absolute() / BUNDLE_PLUGINS_RELATIVE
    for slug, record in sorted(receipt.plugins.items()):
        copy = root / record["name"]
        try:
            intact = copy.is_dir() and not copy.is_symlink()
            intact = intact and compute_native_plugin_hash(copy) == record.get("fingerprint")
        except (OSError, ValueError):  # a link inside the copy refuses as PathTraversalError
            intact = False
        if not intact:
            found.append(
                f"{slug}: native plugin: {BUNDLE_PLUGINS_RELATIVE}/{copy.name} does not "
                "match the fingerprint its receipt recorded"
            )
    return found
