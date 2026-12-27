"""G path bundle-frozen: the CI probe right after a local bundle deny (#7605).

Arrange as ``bundle-install``, on the bundle of p-pack (hook, LSP and canvas,
no MCP server): install it, approve this exact bundle and install it again.
Then deny only the hooks of its content key and, before any plain install, run
``apm audit --ci`` and ``apm install --frozen``: both refuse with the bundle
hook verdict (I3) and the refused ``--frozen`` keeps the world (I7). Then
reinstall the bundle.

Only the hooks are denied, on a bundle with no MCP server: a denied LSP or MCP
server refuses first through another check and hides the bundle hook check.
"""

from __future__ import annotations

from tests.lifecycle.security.gate_paths import PathSpec
from tests.lifecycle.security.gate_paths.bundle_install import PATH as _BUNDLE

PATH = PathSpec(
    "bundle-frozen",
    key_suffix=_BUNDLE.key_suffix,
    arrange=_BUNDLE.arrange,
    act=({"pair": ["apm audit --ci", "apm install --frozen"]}, "apm install {key}"),
    announce=r"local bundle\(s\) have hooks the current executables trust does not admit",
    pair_announces=True,
    change_steps={
        "local-deny": lambda key, kind: [{"edit": "bundle-deny", "pkg": key, "kinds": ["hooks"]}]
    },
)
