"""Marketplace audit and install read a github source path the same way (#5635 I3).

Pure-function parity: audit's manifest fetch path and install's resolution go
through one validator, so an accepted path fetches the same ``<subdir>/apm.yml``
install deploys, and a refused one carries install's exact refusal message.
"""

from unittest.mock import patch

import pytest

from apm_cli.marketplace.audit import FetchStatus, fetch_plugin_apm_yml
from apm_cli.marketplace.models import MarketplacePlugin, MarketplaceSource
from apm_cli.marketplace.resolver import resolve_plugin_source

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-marketplace-source-admission")]

_AGREEMENT = {
    "path": {"path": "packages/tool"},
    "collapsed": {"path": "packages//tool"},
    "slashes": {"path": "/packages/tool/"},
    "legacy-subdir": {"subdir": "packages/tool"},
    "subdir-before-path": {"subdir": "packages/tool", "path": "ignored"},
    "root": {},
    "dot-dot": {"path": "packages/../../x"},
    "percent-dot": {"path": "packages/%2e%2e/x"},
    "nul": {"path": "packages/\x00tool"},
    "blank": {"path": ""},
    "spaces": {"path": "   "},
    "zero": {"path": 0},
    "empty-list": {"subdir": []},
}


@pytest.mark.parametrize("fields", _AGREEMENT.values(), ids=_AGREEMENT.keys())
def test_audit_and_install_agree_on_the_source_path(fields):
    """#5635 I3: audit reads a github source path through install's one validator."""
    plugin = MarketplacePlugin(
        name="tool", source={"type": "github", "repo": "acme/mono", "ref": "abc", **fields}
    )
    try:
        installed = resolve_plugin_source(plugin)
    except ValueError as exc:
        installed, refusal = None, str(exc)
    fetched: list[str] = []

    def _fetch(host, owner, name, path, ref, auth_resolver=None, port=None):
        fetched.append(path)
        return b"name: tool\nversion: 1.0.0\n"

    with patch("apm_cli.marketplace.audit.fetch_raw", side_effect=_fetch):
        status, _data, detail = fetch_plugin_apm_yml(
            plugin, MarketplaceSource(name="mk", owner="acme", repo="marketplace")
        )

    if installed is None:
        assert (status, fetched) == (FetchStatus.UNSUPPORTED_SOURCE, []), detail
        assert detail == refusal
        assert "Plugin 'tool' has an invalid" in detail
    else:
        subdir = installed.split("#")[0].removeprefix("acme/mono").strip("/")
        assert status == FetchStatus.OK, detail
        assert fetched == [f"{subdir}/apm.yml" if subdir else "apm.yml"]
