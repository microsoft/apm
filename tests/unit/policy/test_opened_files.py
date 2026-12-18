"""Content identity of an opened policy file (#6475)."""

from __future__ import annotations

import base64
import json

import pytest

from apm_cli.policy import opened_files
from apm_cli.policy._cache_verify import MAX_CACHE_FILE_BYTES
from tests.utils.local_scripted_https_proxy import (
    ScriptedRequest,
    ScriptedResponse,
    local_scripted_https_proxy,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-replay.equals_full_run")]


def test_a_policy_file_over_the_cap_is_never_replayable(tmp_path) -> None:
    """An oversized file gets no identity a later run repeats, so it is re-checked."""
    policy = tmp_path / "apm-policy.yml"
    policy.write_bytes(b"#" * (MAX_CACHE_FILE_BYTES + 1))

    assert opened_files.content_identity(policy) != opened_files.content_identity(policy)


def test_two_oversize_reads_differ_even_on_one_clock_tick(tmp_path, monkeypatch) -> None:
    """A coarse clock (Windows) must not give two oversize reads one identity."""
    policy = tmp_path / "apm-policy.yml"
    policy.write_bytes(b"#" * (MAX_CACHE_FILE_BYTES + 1))
    monkeypatch.setattr("time.time_ns", lambda: 1797371138753951400)

    assert opened_files.content_identity(policy) != opened_files.content_identity(policy)


def test_a_policy_file_at_the_cap_keeps_one_content_identity(tmp_path) -> None:
    policy = tmp_path / "apm-policy.yml"
    policy.write_bytes(b"#" * MAX_CACHE_FILE_BYTES)

    first = opened_files.content_identity(policy)

    assert first == opened_files.content_identity(policy)
    assert len(first) == 64


_ALLOW = "name: {name}\nversion: 1.0.0\nenforcement: block\n"


def _isolated_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    project = tmp_path / "project"
    project.mkdir()
    return project


def _outer_meta(project, ref: str) -> dict:
    import json

    from apm_cli.policy import discovery

    key = discovery._cache_key(ref)
    meta = discovery._get_cache_dir(project) / f"{key}.meta.json"
    return json.loads(meta.read_text(encoding="utf-8"))


def _prewarm(project, ref: str, name: str, local) -> None:
    """A fresh cache entry for *ref*, flattened from the local ancestor *local*."""
    from apm_cli.policy import discovery
    from apm_cli.policy.parser import load_policy

    discovery._write_cache(
        ref,
        load_policy(_ALLOW.format(name=name))[0],
        project,
        local_files={str(local.absolute()): opened_files.content_identity(local)},
    )


def test_a_cached_parent_carries_its_local_files_into_the_outer_cache(
    monkeypatch, tmp_path
) -> None:
    """A remote parent served flattened from cache still names its local parent (#6475)."""
    from apm_cli.policy import discovery
    from apm_cli.policy.parser import load_policy

    project = _isolated_cache(monkeypatch, tmp_path)
    local = tmp_path / "team-base.yml"
    local.write_text(_ALLOW.format(name="team"), encoding="utf-8")
    # A remote parent served from cache, flattened: it no longer names its
    # local parent, so only the cache entry's local_files do.
    parent_ref = "https://policy.example.test/base.yml"
    _prewarm(project, parent_ref, "base", local)
    leaf_ref = "https://policy.example.test/leaf.yml"
    leaf = discovery.PolicyFetchResult(
        policy=load_policy(_ALLOW.format(name="leaf") + f"extends: {parent_ref}\n")[0],
        source=f"url:{leaf_ref}",
        outcome="found",
    )

    discovery._resolve_and_persist_chain(leaf, project)

    assert str(local.absolute()) in _outer_meta(project, leaf_ref).get("local_files", {})


def test_a_cache_written_before_local_file_tracking_is_a_miss(monkeypatch, tmp_path) -> None:
    """A schema-7 entry has no local_files, so it can never vouch for them (#6475)."""
    import json

    from apm_cli.policy import discovery
    from apm_cli.policy.parser import load_policy

    project = _isolated_cache(monkeypatch, tmp_path)
    ref = "acme/.github"
    discovery._write_cache(ref, load_policy(_ALLOW.format(name="org"))[0], project)
    key = discovery._cache_key(ref)
    meta_file = discovery._get_cache_dir(project) / f"{key}.meta.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    assert discovery._read_cache_entry(ref, project) is not None
    meta["schema_version"] = "7"
    meta.pop("local_files", None)
    meta_file.write_text(json.dumps(meta), encoding="utf-8")

    assert discovery._read_cache_entry(ref, project) is None


def test_a_deleted_file_leaf_never_enforces_as_its_remote_namesake(monkeypatch, tmp_path) -> None:
    """QL #6657: ref R's file read as ./R (X), then, with the file gone, R as the remote
    repo it names (Y), must enforce Y, never the deleted file's X; restored, X. R itself,
    with the file present, is ambiguous and refused."""
    from apm_cli.policy import discovery

    project = _isolated_cache(monkeypatch, tmp_path)
    monkeypatch.chdir(project)
    (project / "base.yml").write_text(_ALLOW.format(name="base"), encoding="utf-8")
    ref = "acme/policy-repo"
    leaf = project / ref
    leaf.parent.mkdir()
    local_x = "name: local\nversion: 1.0.0\nenforcement: block\nextends: base.yml\n"
    leaf.write_text(local_x, encoding="utf-8")
    remote_y = "name: remote\nversion: 1.0.0\nenforcement: warn\n"
    route = f"/repos/{ref}/contents/apm-policy.yml"
    body = json.dumps(
        {"encoding": "base64", "content": base64.b64encode(remote_y.encode()).decode()}
    ).encode()

    def contents(request: ScriptedRequest) -> ScriptedResponse:
        if request.path != route:
            return ScriptedResponse(404)
        return ScriptedResponse(200, {"Content-Type": "application/json"}, body)

    with local_scripted_https_proxy(tmp_path / "tls", {"api.github.com": contents}) as proxy:
        for name, value in proxy.child_environment({}).items():
            monkeypatch.setenv(name, value)
        cold = discovery.discover_policy_with_chain(project, policy_override=f"./{ref}")
        ambiguous = discovery.discover_policy_with_chain(project, policy_override=ref)
        leaf.unlink()
        warm = discovery.discover_policy_with_chain(project, policy_override=ref)
        fetched = [request.path for request in proxy.requests_to("api.github.com")]
        leaf.write_text(local_x, encoding="utf-8")
        restored = discovery.discover_policy_with_chain(project, policy_override=f"./{ref}")

    assert cold.policy.enforcement == "block"
    # The bare ref with the file present reads as both; it is refused, never read.
    assert ambiguous.policy is None, ambiguous
    assert "names both a local file and a policy repository" in (ambiguous.error or "")
    assert (warm.policy.enforcement, warm.cached, fetched) == ("warn", False, [route])
    assert restored.policy.enforcement == "block"


def _contents_route(ref: str, text: str):
    route = f"/repos/{ref}/contents/apm-policy.yml"
    body = json.dumps(
        {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
    ).encode()

    def contents(request: ScriptedRequest) -> ScriptedResponse:
        if request.path != route:
            return ScriptedResponse(404)
        return ScriptedResponse(200, {"Content-Type": "application/json"}, body)

    return route, contents


def test_org_discovery_never_serves_a_file_leaf_composed_under_its_ref(
    monkeypatch, tmp_path
) -> None:
    """A present, unchanged file leaf at 'contoso/.github' with extends: is cached under its
    resolved path: org discovery for contoso then fetches the remote 'contoso/.github' and
    never serves the file's composition."""
    from unittest.mock import patch

    from apm_cli.policy import discovery

    project = _isolated_cache(monkeypatch, tmp_path)
    monkeypatch.chdir(project)
    (project / "base.yml").write_text(_ALLOW.format(name="base"), encoding="utf-8")
    leaf = project / "contoso" / ".github"
    leaf.parent.mkdir()
    leaf.write_text(
        "name: local\nversion: 1.0.0\nenforcement: block\nextends: base.yml\n", encoding="utf-8"
    )
    route, contents = _contents_route(
        "contoso/.github", "name: remote\nversion: 1.0.0\nenforcement: warn\n"
    )

    with local_scripted_https_proxy(tmp_path / "tls", {"api.github.com": contents}) as proxy:
        for name, value in proxy.child_environment({}).items():
            monkeypatch.setenv(name, value)
        local = discovery.discover_policy_with_chain(project, policy_override="./contoso/.github")
        with patch.object(
            discovery, "_git_remote_origin_url", return_value="https://github.com/contoso/app"
        ):
            org = discovery.discover_policy_with_chain(project, policy_override="org")
        fetched = [request.path for request in proxy.requests_to("api.github.com")]

    assert local.policy.enforcement == "block"
    assert leaf.is_file()
    assert (org.policy.enforcement, org.cached) == ("warn", False), org
    assert route in fetched, fetched


def test_a_policy_ref_naming_both_a_file_and_a_repo_is_refused(monkeypatch, tmp_path) -> None:
    """'contoso/.github' that is a valid repo ref and names an existing file is refused with
    one error naming both readings and the fix; './contoso/.github' reads the file."""
    from apm_cli.policy import discovery

    project = _isolated_cache(monkeypatch, tmp_path)
    monkeypatch.chdir(project)
    leaf = project / "contoso" / ".github"
    leaf.parent.mkdir()
    leaf.write_text(_ALLOW.format(name="local"), encoding="utf-8")

    refused = discovery.discover_policy(project, policy_override="contoso/.github")
    explicit = discovery.discover_policy(project, policy_override="./contoso/.github")

    assert refused.policy is None and refused.outcome == "cache_miss_fetch_fail", refused
    assert refused.error == (
        "Policy reference 'contoso/.github' names both a local file and a policy repository; "
        "prefix ./ to use the file, or remove it"
    ), refused.error
    assert explicit.policy is not None and explicit.policy.name == "local"


def test_a_cache_entry_from_the_previous_format_is_ignored(monkeypatch, tmp_path) -> None:
    """Cache format version 11 (OCI org block, #6989): an entry written under format 10 is never read."""
    from apm_cli.policy import discovery

    project = _isolated_cache(monkeypatch, tmp_path)
    assert discovery.CACHE_SCHEMA_VERSION == "11"
    policy = discovery.load_policy(_ALLOW.format(name="old"))[0]
    discovery._write_cache("contoso/.github", policy, project)
    meta_path = (
        discovery._get_cache_dir(project) / f"{discovery._cache_key('contoso/.github')}.meta.json"
    )
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["schema_version"] = "10"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    assert discovery._read_cache_entry("contoso/.github", project) is None
