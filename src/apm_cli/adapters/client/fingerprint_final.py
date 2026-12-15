"""The final entry-fingerprint methods every MCP client adapter inherits (#5911).

One owner, ``install/mcp/fingerprint.py``, decides what a written entry's
fingerprint covers; no adapter may redefine these methods.
"""

from __future__ import annotations

_FINAL_METHODS = ("managed_fingerprint", "proves_managed_fingerprint")


class FinalFingerprint:
    """Mixin: ``managed_fingerprint`` and ``proves_managed_fingerprint`` are final."""

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        for final in _FINAL_METHODS:
            if final in cls.__dict__:
                raise TypeError(f"{cls.__name__} cannot override the final method {final}()")

    def managed_fingerprint(self, native: dict) -> str:
        """Fingerprint recorded for *native*."""
        from ...install.mcp.fingerprint import managed_fingerprint_of

        return managed_fingerprint_of(self, self.managed_server_config(native))

    def proves_managed_fingerprint(self, native: dict, recorded: object) -> bool:
        """Whether *recorded* proves APM wrote *native* as it stands."""
        from ...install.mcp.fingerprint import proves_managed_fingerprint

        return proves_managed_fingerprint(self, self.managed_server_config(native), recorded)
