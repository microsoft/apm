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
    """QL #6657: ref R read first as a local file (X), then, with the file gone, as the
    remote repo it names (Y), must enforce Y, never the deleted file's X; restored, X."""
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
        cold = discovery.discover_policy_with_chain(project, policy_override=ref)
        leaf.unlink()
        warm = discovery.discover_policy_with_chain(project, policy_override=ref)
        fetched = [request.path for request in proxy.requests_to("api.github.com")]
        leaf.write_text(local_x, encoding="utf-8")
        restored = discovery.discover_policy_with_chain(project, policy_override=ref)

    assert cold.policy.enforcement == "block"
    assert (warm.policy.enforcement, warm.cached, fetched) == ("warn", False, [route])
    assert restored.policy.enforcement == "block"
