"""Reader records: one cited, data-only record per registry target (plus pi)."""

from __future__ import annotations

import re
from urllib.parse import urlparse

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.lens.readers.records import (
    ABSORB_KEYS,
    DOC_CHECKED,
    ITEM_KIND,
    MCP_KEYS,
    PROVENANCE_KEYSETS,
    READERS,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-COMPAT-harness-conformance")]

_SETTINGS_FORMATS = {"json", "jsonc", "toml", "yaml"}


def _all_sources():
    return [(record.target, source) for record in READERS.values() for source in record.sources]


def test_every_registry_target_has_a_reader_record() -> None:
    missing = sorted(set(KNOWN_TARGETS) - set(READERS))
    assert missing == []


def test_reader_only_harnesses_are_records_too() -> None:
    reader_only = sorted(set(READERS) - set(KNOWN_TARGETS))
    # pi reads before its target lands (#5771); nothing else is reader-only.
    assert reader_only in ([], ["pi"])
    assert "pi" in READERS


@pytest.mark.parametrize(("target", "source"), _all_sources())
def test_every_source_is_cited_and_dated(target: str, source) -> None:
    parsed = urlparse(source.doc_url)
    assert parsed.scheme == "https", (target, source.path_template)
    assert parsed.hostname, (target, source.path_template)
    assert source.doc_checked == DOC_CHECKED
    assert ".." not in source.path_template.split("/")
    assert source.kind in ITEM_KIND


@pytest.mark.parametrize(("target", "source"), _all_sources())
def test_path_template_matches_its_scope(target: str, source) -> None:
    template = source.path_template
    if source.scope == "project":
        assert not template.startswith(("/", "~", "$", "%")), (target, template)
    elif source.scope == "user":
        assert template.startswith(("~/", "${")), (target, template)
        assert source.os == ("linux", "macos", "windows")
    else:
        assert re.match(r"^(/|%[A-Za-z]+%/|\$\{[A-Z_]+:-/)", template), (target, template)
        assert set(source.os) <= {"linux", "macos", "windows"} and source.os


@pytest.mark.parametrize(("target", "source"), _all_sources())
def test_settings_keys_obey_the_absorb_rule(target: str, source) -> None:
    if source.format in _SETTINGS_FORMATS:
        assert set(source.keys) <= ABSORB_KEYS | MCP_KEYS, (target, source.path_template)
    else:
        assert source.keys == (), (target, source.path_template)


def test_record_sources_name_their_record_kind() -> None:
    for target, source in _all_sources():
        needs_kind = source.format in ("plugin-json", "record-dirs")
        assert bool(source.record_kind) == needs_kind, (target, source.path_template)


def test_order_rules_rank_only_tiers_the_record_reads() -> None:
    for record in READERS.values():
        tiers = {source.order_tier for source in record.sources}
        for rule in record.order_rules:
            assert rule.text, record.target
            assert urlparse(rule.doc_url).scheme == "https"
            if rule.rule == "ranked":
                assert set(rule.ranking) <= tiers, (record.target, rule.kind, rule.ranking)
            else:
                assert rule.ranking == ()


def test_records_without_sources_still_name_what_apm_cannot_see() -> None:
    for record in READERS.values():
        if record.is_harness and not record.sources:
            assert record.unobservable, record.target
            assert record.order_rules == ()


def test_ruled_never_scan_paths_have_no_source_row() -> None:
    for record in READERS.values():
        for blocked in record.never_scan:
            for other in READERS.values():
                for source in other.sources:
                    assert not source.path_template.startswith(blocked), (record.target, blocked)
                    assert not blocked.startswith(source.path_template + "/"), (
                        record.target,
                        blocked,
                    )


def test_unobservable_channels_carry_an_os_and_a_citation() -> None:
    for record in READERS.values():
        for channel in record.unobservable:
            assert channel.os and set(channel.os) <= {"linux", "macos", "windows"}
            assert urlparse(channel.doc_url).scheme == "https"
            assert channel.channel.isascii()


def test_provenance_key_sets_are_cited() -> None:
    for keyset in PROVENANCE_KEYSETS:
        assert urlparse(keyset.doc_url).hostname == "github.com"
        assert keyset.id_key in keyset.keys
        re.compile(keyset.id_pattern)
