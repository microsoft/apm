"""Hosted catalog URLs that name their catalog file, and their display (#5950).

The routing decision lives in one classifier: an explicit HTTPS URL whose
final path segment ends in ``marketplace.json`` is a hosted catalog; a
shorthand or any other URL stays git. A catalog URL prints without its query,
which can carry a credential; the lockfile keeps it as written.
"""

from __future__ import annotations

import pytest

from apm_cli.commands.export_patch import _patch_header
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.marketplace.errors import MarketplaceOriginConflictError
from apm_cli.marketplace.models import MarketplaceSource
from apm_cli.marketplace.registration import parse_registration_source
from apm_cli.marketplace.source_identity import marketplace_origin

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-OWN-marketplace-source-admission",
        "P-OWN-marketplace-catalog-origin",
        "P-OWN-credential-value-rendering",
    ),
]

_JFROG = "https://h.example.com/artifactory/api/agentplugins/snap/claude-marketplace.json"


@pytest.mark.parametrize(
    ("source", "hosted"),
    [
        (_JFROG, True),
        ("https://h.example.com/x/marketplace.json", True),
        ("https://github.com/o/claude-marketplace.json", True),
        ("https://github.com/o/claude-marketplace.json.git", False),
        ("https://github.com/o/r.git", False),
        ("o/claude-marketplace.json", False),
        ("https://h.example.com/x/catalog.json", False),
        ("https://h.example.com/x/Marketplace.JSON", False),
    ],
)
def test_only_an_explicit_url_naming_a_marketplace_json_file_is_hosted(source, hosted):
    assert parse_registration_source(source).is_direct_url is hosted


def test_a_hosted_url_records_the_full_url_as_its_origin():
    parsed = parse_registration_source(f"{_JFROG}?tenant=a")
    source = MarketplaceSource(name="jfrog", url=parsed.url, ref=parsed.ref, path="")
    assert (source.kind, source.ref) == ("url", "")
    assert marketplace_origin(source) == f"{_JFROG}?tenant=a"


def test_a_url_with_userinfo_stays_rejected():
    with pytest.raises(ValueError, match="must not include userinfo"):
        parse_registration_source("https://u:p@h.example.com/x/claude-marketplace.json")


def test_origin_conflict_names_no_query_and_offers_no_masked_command():
    locked = "https://h.example.com/x/marketplace.json?token=S1"
    current = "https://h.example.com/y/marketplace.json?token=S2"
    message = str(MarketplaceOriginConflictError("team", "plugin", locked, current))
    assert "S1" not in message
    assert "S2" not in message
    assert message.count("https://h.example.com/x/marketplace.json") == 1
    assert "https://h.example.com/y/marketplace.json" in message
    assert "apm marketplace add https://" not in message
    assert "the original URL, query included" in message


def test_origin_conflict_keeps_the_runnable_remedy_for_a_plain_url():
    locked = "https://h.example.com/x/marketplace.json"
    message = str(MarketplaceOriginConflictError("team", "plugin", locked, locked + "x"))
    assert f"apm marketplace add {locked}" in message


def test_patch_headers_print_source_and_base_urls_without_their_query():
    dep = LockedDependency(
        repo_url="org/pkg",
        source="registry",
        version="1.0.0",
        source_url="https://h.example.com/x/marketplace.json?token=S1",
        resolved_url="https://reg.example/pkg-1.0.0.tgz?X-Amz-Signature=S2&tenant=a",
    )
    header = _patch_header("org/pkg", dep)
    assert "S1" not in header
    assert "S2" not in header
    assert "# source: https://h.example.com/x/marketplace.json\n" in header
    assert "# base: version 1.0.0 (https://reg.example/pkg-1.0.0.tgz)\n" in header


def test_an_export_from_an_existing_lockfile_prints_no_query(tmp_path):
    lock = tmp_path / "apm.lock.yaml"
    lock.write_text(
        "lockfile_version: '2'\ndependencies:\n"
        "- repo_url: org/pkg\n  source: registry\n  version: 1.0.0\n"
        "  source_url: https://h.example.com/x/marketplace.json?token=S1\n"
        "  resolved_url: https://reg.example/pkg-1.0.0.tgz?sig=S2\n"
        "deployments: []\n",
        encoding="utf-8",
    )
    dep = LockFile.read(lock).dependencies["org/pkg"]
    header = _patch_header("org/pkg", dep)
    assert "S1" not in header
    assert "S2" not in header
    assert "token=S1" in lock.read_text(encoding="utf-8")
