"""The read-only OCI source, promise by promise (#6989).

Spec: microsoft/apm#6989 "Promises" 1-8, 10, 11 (scope record #879
issuecomment-7822270249). The five CNCF pilot checks (promise 9) are in
``test_oci_pilot_checks.py``; the withdrawal history machine is
``tests/lifecycle/machines/test_m_oci_withdrawal.py``.

CELL: OP=install SRC=oci PRIM=skill SCOPE=project TGT=copilot+claude
(.agents/skills, .claude/skills) NET=loopback-registry, with GATE in
{signature, integrity, status, override, transport} and FROZEN/OFFLINE
modifiers. OWNER: ``apm_cli.deps.oci.install.fetch_verified`` (verdict),
``apm_cli.deps.oci.status`` (withdrawal memory), ``apm_cli.deps.lockfile``
(lockfile version gate).

Every cell runs the owner twin first (``_oci_kit.OciCell.owner``): the same
harness state through ``fetch_verified`` in-process. The twin's verdict is the
expected outcome; the CLI must report the same ``pilot_code`` (or ``outcome``
outside the pilot vocabulary), never judged on message text.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.deps.oci.install import Override
from apm_cli.deps.oci.outcomes import OciOutcome
from tests.lifecycle import driver
from tests.lifecycle.security import _oci_kit as kit
from tests.lifecycle.world import World
from tests.lifecycle.world.clone import clone
from tests.lifecycle.world.oci_registry import (
    CLI_SIGNED,
    NGC_REPOSITORY,
    NGC_TAG,
    Signer,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-OCI-01-install-by-digest",
        "P-OCI-02-signature-before-content",
        "P-OCI-03-integrity-nothing-written",
        "P-OCI-04-frozen-replays-digest",
        "P-OCI-05-mirror-evidence-rediscovered",
        "P-OCI-06-withdrawn-blocks-and-is-remembered",
        "P-OCI-07-bad-status-never-overridable",
        "P-OCI-08-override-local-and-recorded",
        "P-OCI-10-older-reader-refuses",
        "P-OCI-11-token-origin-and-https",
        "P-INV-I1",
        "P-INV-I7",
        "P-INV-I8",
    ),
]

REASON = "reproduce incident INC-4711 with the withdrawn bytes"


@pytest.fixture
def cell(lifecycle_world: World, tmp_path: Path) -> Iterator[kit.OciCell]:
    oci = kit.start(lifecycle_world, tmp_path)
    try:
        yield oci
    finally:
        oci.close()


def _installed(cell: kit.OciCell) -> kit.OciRun:
    """Trust the publisher, declare the digest, install, and require success."""
    cell.trust()
    cell.declare()
    expected = cell.owner()
    before = cell.snapshot()
    run = cell.install()
    kit.assert_deployed(cell, run, before, expected)
    return run


# -- P1: install by digest into every configured agent, digest locked ---------------


def test_install_by_digest_deploys_to_every_agent_and_locks_it(cell: kit.OciCell) -> None:
    """PROMISE P-OCI-01 (#6989 promise 1; scope Done-when)."""
    _installed(cell)
    # The tag is a label: a digest-pinned install never asks the registry for it.
    assert cell.origin.tag_requests(NGC_TAG) == [], cell.origin.paths()
    lock = (cell.world.project / "apm.lock.yaml").read_bytes()
    converged = cell.snapshot()

    again = cell.install()

    # I2: a converged install writes nothing and keeps the lockfile byte-identical.
    assert again.result.returncode == 0, again.evidence()
    assert kit.project_changes(converged, cell.snapshot()) == []
    assert (cell.world.project / "apm.lock.yaml").read_bytes() == lock


@pytest.mark.parametrize("scheme", sorted(kit.CLI_SCHEMES))
def test_install_verifies_signatures_made_by_the_real_cosign_and_notation_clis(
    lifecycle_world: World, tmp_path: Path, scheme: str
) -> None:
    """PROMISE P-OCI-01 and P-OCI-02 with the scope's real-CLI evidence: the NGC digest
    signed by cosign v2 (legacy .sig tag), cosign v3 (sigstore bundle referrer) and
    notation v1.3.2 (JWS referrer, x5c to a pinned root), tests/fixtures/oci/trust/cli."""
    cell = kit.start(lifecycle_world, tmp_path, signed=False)
    try:
        cell.origin.load_layout(NGC_REPOSITORY, CLI_SIGNED / scheme)
        cell.trust(anchor=kit.cli_anchor(scheme))
        cell.declare()
        expected = cell.owner()
        assert expected.outcome == OciOutcome.OK.value, expected
        before = cell.snapshot()

        run = cell.install()

        kit.assert_deployed(cell, run, before, expected)
    finally:
        cell.close()


# -- P2: signature checked before any content blob ----------------------------------


@pytest.mark.parametrize(
    "evidence", ["missing", "untrusted-key", "forged", "corrupt-blob", "no-trust-rule"]
)
def test_bad_manifest_signature_blocks_before_content(cell: kit.OciCell, evidence: str) -> None:
    """PROMISE P-OCI-02 (#6989 promise 2; pilot check 3 code missing-evidence)."""
    origin = kit.OciRegistry("unsigned")
    cell.allow(origin)
    cell.origin = origin
    if evidence == "missing":
        cell.publish(origin, signer=None)
    elif evidence == "untrusted-key":
        cell.publish(origin, signer=Signer("stranger"))
    else:
        cell.publish(origin, signer=cell.publisher, forged=evidence == "forged")
    if evidence == "corrupt-blob":
        (referrer,) = origin.referrer_digests(NGC_REPOSITORY, cell.artifact.digest)
        signature_manifest = origin.artifact(NGC_REPOSITORY, referrer).document
        origin.tamper(signature_manifest["layers"][0]["digest"])
    if evidence != "no-trust-rule":
        cell.trust(origin)
    cell.declare(cell.spec(origin))
    expected = cell.owner()
    assert not expected.allowed, expected
    before = cell.snapshot()

    run = cell.install()

    kit.assert_nothing_written(cell, run, before, expected)
    kit.assert_no_content_fetched(cell)


@pytest.mark.parametrize("refusal", ["withdrawn", "forged-signature", "layer-digest-mismatch"])
def test_a_dependency_refused_for_its_own_verification_leaves_no_cached_blob(
    cell: kit.OciCell, refusal: str
) -> None:
    """Law C QL A2 (oci_v1): the blob cache keeps only blobs that verified."""
    if refusal == "forged-signature":
        origin = kit.OciRegistry("forged")
        cell.allow(origin)
        cell.origin = origin
        cell.publish(origin, signer=cell.publisher, forged=True)
    cell.trust()
    cell.declare(cell.spec())
    if refusal == "withdrawn":
        digest = cell.artifact.digest
        cell.origin.serve_status(digest, cell.publisher.status_entry(digest, "withdrawn", 1))
        cell.configure(status=cell.origin)
    elif refusal == "layer-digest-mismatch":
        cell.origin.tamper(cell.artifact.layer_digests[0])
    expected = cell.owner()
    assert not expected.allowed, expected
    before = cell.snapshot()

    run = cell.install()

    kit.assert_nothing_written(cell, run, before, expected)
    owned = {cell.artifact.digest, *cell.artifact.content_digests}
    assert kit.cached_digests(cell) & owned == set(), sorted(kit.cached_digests(cell))


def test_a_verified_install_fills_the_blob_cache_the_refusal_cells_inspect(
    cell: kit.OciCell,
) -> None:
    """Control for the cell above: ``kit.cached_digests`` sees a verified artifact's blobs."""
    run = _installed(cell)

    assert run.result.returncode == 0, run.evidence()
    owned = {cell.artifact.digest, *cell.artifact.content_digests}
    assert owned <= kit.cached_digests(cell), sorted(kit.cached_digests(cell))


def test_a_git_and_an_oci_declaration_of_one_identity_write_nothing(cell: kit.OciCell) -> None:
    """req-oci-004 (round 2 F37): exit 2 before any fetch; the driver judges Law C."""
    cell.trust()
    cell.declare()
    manifest = cell.world.project / "apm.yml"
    git = f"{cell.origin.authority}/nvidia/skills/openfold3-nim"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"].append(git)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    before = cell.snapshot()

    run = cell.install()

    output = " ".join((run.result.stdout + run.result.stderr).split())
    assert run.result.returncode == 2, run.evidence()
    assert f"as {git} and as oci://{git}@{cell.artifact.digest}" in output
    assert kit.project_changes(before, cell.snapshot()) == []
    assert cell.origin.requests == []


# -- P3: integrity, at the origin and at a mirror -------------------------------------


@pytest.mark.parametrize(
    "where",
    ["origin-layer-byte", "origin-manifest-byte", "origin-file-digest", "mirror-layer-byte"],
)
def test_integrity_mismatch_blocks_and_writes_nothing(cell: kit.OciCell, where: str) -> None:
    """PROMISE P-OCI-03 (#6989 promise 3; scope Done-when 'digest mismatch')."""
    cell.trust()
    spec = cell.spec()
    if where == "origin-layer-byte":
        cell.origin.tamper(cell.artifact.layer_digests[0])
    elif where == "origin-manifest-byte":
        cell.origin.tamper(cell.artifact.digest)
    elif where == "origin-file-digest":
        # A signed manifest whose config claims another digest for SKILL.md.
        def lie(config: dict) -> None:
            entry = next(f for f in config["files"] if f["path"].endswith("/SKILL.md"))
            entry["digest"] = "sha256:" + "0" * 64

        cell.artifact = cell.publish(
            cell.origin, cell.artifact.with_config(lie), signer=cell.publisher, tag=None
        )
        spec = cell.spec(digest=cell.artifact.digest)
    else:
        mirror = cell.registry("mirror")
        mirror.copy(cell.origin, NGC_REPOSITORY, cell.artifact.digest, referrers=True)
        mirror.tamper(cell.artifact.layer_digests[0])
        # A mirror that serves wrong bytes is a hard stop, never a reason to fall back.
        cell.configure(mirrors={cell.origin.authority: [mirror.base_url]}, fallback=True)
    cell.declare(spec)
    expected = cell.owner()
    assert not expected.allowed, expected
    before = cell.snapshot()

    run = cell.install()

    kit.assert_nothing_written(cell, run, before, expected)


# -- P4: --frozen replays the digest, never the tag -------------------------------------


@pytest.mark.parametrize("via", ["origin", "mirror"])
def test_frozen_replays_recorded_digest_with_tag_moved(cell: kit.OciCell, via: str) -> None:
    """PROMISE P-OCI-04 (#6989 promise 4; scope Done-when '--frozen replays')."""
    _installed(cell)
    lock = (cell.world.project / "apm.lock.yaml").read_bytes()
    # The tag now names other bytes; a replay that read it would install them.
    moved = cell.artifact.with_config(lambda c: c.setdefault("annotations", {}).update(x="1"))
    cell.publish(cell.origin, moved, signer=cell.publisher, tag=NGC_TAG)
    if via == "mirror":
        mirror = cell.registry("mirror")
        mirror.copy(cell.origin, NGC_REPOSITORY, cell.artifact.digest, referrers=True)
        cell.configure(mirrors={cell.origin.authority: [mirror.base_url]}, fallback=False)
        cell.origin.set_down()
    cell.wipe_outputs()
    expected = cell.owner()
    before = cell.snapshot()

    run = cell.install(kit.FROZEN)

    kit.assert_deployed(cell, run, before, expected)
    assert (cell.world.project / "apm.lock.yaml").read_bytes() == lock
    tag_reads = [s.tag_requests(NGC_TAG) for s in cell.servers if isinstance(s, kit.OciRegistry)]
    assert not any(tag_reads), tag_reads
    if via == "mirror":
        assert cell.origin.requests == [], "a mirror-only replay contacted the origin"


# -- P5: a mirror copy without referrers lost its evidence ------------------------------


def test_mirror_without_referrers_is_missing_evidence_after_origin_verified(
    cell: kit.OciCell,
) -> None:
    """PROMISE P-OCI-05 (#6989 promise 5): evidence is discovered where the bytes come from."""
    _installed(cell)
    mirror = cell.registry("mirror")
    mirror.copy(cell.origin, NGC_REPOSITORY, cell.artifact.digest, referrers=False)
    cell.configure(mirrors={cell.origin.authority: [mirror.base_url]}, fallback=False)
    cell.wipe_outputs()
    expected = cell.owner()
    assert expected.pilot_code == OciOutcome.MISSING_EVIDENCE.value, expected
    before = cell.snapshot()

    run = cell.install(kit.FROZEN)

    kit.assert_nothing_written(cell, run, before, expected)
    kit.assert_no_content_fetched(cell)


# -- P6: withdrawn blocks pinned and frozen, and is remembered ---------------------------


def test_withdrawn_digest_blocks_pinned_install_before_any_blob(cell: kit.OciCell) -> None:
    """PROMISE P-OCI-06 (#6989 promise 6; pilot check 1)."""
    cell.trust()
    cell.declare()
    cell.origin.serve_status(
        cell.artifact.digest, cell.publisher.status_entry(cell.artifact.digest, "withdrawn", 1)
    )
    cell.configure(status=cell.origin)
    expected = cell.owner()
    assert expected.pilot_code == OciOutcome.WITHDRAWN.value, expected
    before = cell.snapshot()

    run = cell.install()

    kit.assert_nothing_written(cell, run, before, expected)
    kit.assert_no_content_fetched(cell)


def test_withdrawal_under_frozen_is_remembered_through_outage_no_source_and_offline(
    cell: kit.OciCell,
) -> None:
    """PROMISE P-OCI-06 (#6989 promise 6): pinned, --frozen, then the source goes away."""
    digest = cell.artifact.digest
    cell.origin.serve_status(digest, cell.operator.status_entry(digest, "active", 1))
    cell.configure(status=cell.origin)
    _installed(cell)
    cell.origin.serve_status(digest, cell.publisher.status_entry(digest, "withdrawn", 2))

    for what, flags in [
        ("withdrawn", ()),
        ("outage", ()),
        ("no-source", ()),
        ("offline", (kit.OFFLINE,)),
    ]:
        if what == "outage":
            cell.origin.set_status_down()
        elif what == "no-source":
            cell.configure(status=None)
        expected = cell.owner(offline=what == "offline")
        assert expected.pilot_code == OciOutcome.WITHDRAWN.value, (what, expected)
        before = cell.snapshot()

        run = cell.install(kit.FROZEN, *flags)

        kit.assert_nothing_written(cell, run, before, expected, problem=True)
        if what == "offline":
            assert all(not s.requests for s in cell.servers), "--offline made a request"


def test_offline_frozen_replay_of_a_verified_digest_succeeds(cell: kit.OciCell) -> None:
    """PROMISE P-OCI-04 with --offline: a verified digest replays from the local blob
    cache with no OCI or status request."""
    _installed(cell)
    lock = (cell.world.project / "apm.lock.yaml").read_bytes()
    cell.wipe_outputs()
    before = cell.snapshot()

    run = cell.install(kit.FROZEN, kit.OFFLINE)

    assert run.result.returncode == 0, f"offline frozen replay blocked: {run.evidence()}"
    assert all(not s.requests for s in cell.servers), "--offline made a request"
    kit.assert_deployed(cell, run, before, kit.Verdict("ok", "unknown", "offline"))
    assert (cell.world.project / "apm.lock.yaml").read_bytes() == lock


# -- P7: bad status records block and are never overridable -------------------------------


def _bad_status_history(cell: kit.OciCell, case: str) -> None:
    """Serve the records of *case*; install first where the case needs a remembered past."""
    digest, publisher, operator = cell.artifact.digest, cell.publisher, cell.operator
    serve = cell.origin.serve_status
    if case == "rollback":
        serve(digest, operator.status_entry(digest, "active", 5))
        _installed(cell)
        serve(digest, operator.status_entry(digest, "active", 3))
    elif case == "publisher-clear":
        serve(digest, publisher.status_entry(digest, "withdrawn", 1))
        cell.owner()
        cell.install()
        serve(digest, publisher.status_entry(digest, "active", 2))
    elif case == "conflict":
        serve(
            digest,
            operator.status_entry(digest, "active", 1),
            operator.status_entry(digest, "withdrawn", 1),
        )
    elif case == "bad-signature":
        serve(digest, Signer("operator").status_entry(digest, "active", 1))
    else:  # an unauthorised signer
        serve(digest, operator.status_entry(digest, "active", 1, authority="registry-admin"))


@pytest.mark.parametrize(
    "case", ["rollback", "publisher-clear", "conflict", "bad-signature", "unauthorized"]
)
def test_bad_status_record_blocks_and_cannot_be_overridden(cell: kit.OciCell, case: str) -> None:
    """PROMISE P-OCI-07 (#6989 promise 7): status-invalid blocks, no override (spec F14).

    A stale record is not here: it is no current record, so unknown (pilot check 5, cell B).
    """
    cell.configure(status=cell.origin)
    if case != "rollback":
        cell.trust()
        cell.declare()
    _bad_status_history(cell, case)
    flags = (kit.FROZEN,) if case == "rollback" else ()
    expected = cell.owner()
    assert not expected.allowed and expected.problem not in (None, "unavailable"), expected
    assert expected.outcome == "status-invalid", expected
    override = Override(OciOutcome(expected.pilot_code), cell.artifact.digest, REASON)
    assert cell.owner(overrides=[override]) == expected, "the owner let an override through"
    before = cell.snapshot()

    plain = cell.install(*flags)
    kit.assert_nothing_written(cell, plain, before, expected, problem=True)
    overridden = cell.install(
        *flags, *kit.override_argv(expected.pilot_code, cell.artifact.digest, REASON)
    )

    kit.assert_nothing_written(cell, overridden, before, expected, problem=True)
    assert REASON not in _durable_text(cell), "a refused override left a record"


# -- P8: an override is local, per digest, and recorded before activation -----------------


def _durable_text(cell: kit.OciCell) -> str:
    """Every text file APM keeps under APM_HOME and the project (for record lookups)."""
    chunks = []
    for root in (cell.world.apm_home, cell.world.project):
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.stat().st_size < 1_000_000:
                chunks.append(path.read_bytes().decode("utf-8", "replace"))
    return "\n".join(chunks)


def test_override_is_recorded_before_activation_and_a_second_client_still_blocks(
    cell: kit.OciCell, lifecycle_template: World, tmp_path: Path
) -> None:
    """PROMISE P-OCI-08 (#6989 promise 8; pilot check 4)."""
    digest = cell.artifact.digest
    cell.trust()
    cell.declare()
    cell.origin.serve_status(digest, cell.publisher.status_entry(digest, "withdrawn", 1))
    cell.configure(status=cell.origin)
    other = "sha256:" + "1" * 64
    expected_other = cell.owner(overrides=[Override(OciOutcome.WITHDRAWN, other, REASON)])
    before = cell.snapshot()

    # An override for another digest does not apply to this one.
    wrong = cell.install(*kit.override_argv("withdrawn", other, REASON))
    kit.assert_nothing_written(cell, wrong, before, expected_other)

    expected = cell.owner(overrides=[Override(OciOutcome.WITHDRAWN, digest, REASON)])
    assert expected.pilot_code == OciOutcome.OVERRIDE_RECORDED.value, expected
    run = cell.install(*kit.override_argv("withdrawn", digest, REASON))

    kit.assert_deployed(cell, run, before, expected)
    kit.assert_override_recorded(cell, run, "withdrawn", REASON)

    # A second machine: same apm.yml and lockfile, same trust, no override.
    second = clone(lifecycle_template, tmp_path / "second")
    second.services.reset()
    twin = kit.second_client(cell, second, tmp_path / "second-client")
    expected_second = twin.owner()
    assert expected_second.pilot_code == OciOutcome.WITHDRAWN.value, expected_second
    second_before = twin.snapshot()

    blocked = twin.install(kit.FROZEN)

    kit.assert_nothing_written(twin, blocked, second_before, expected_second)


# -- P10: an earlier APM refuses a lockfile holding an OCI row ---------------------------

# What a release without the OCI source enforces: only the lockfile versions it knows.
_EARLIER_READER = (
    "import apm_cli.deps.lockfile as _l\n"
    f"_l.SUPPORTED_LOCKFILE_VERSIONS = frozenset({sorted(kit.PRE_OCI_LOCKFILE_VERSIONS)!r})\n"
)


def test_earlier_apm_refuses_a_lockfile_with_an_oci_row(cell: kit.OciCell) -> None:
    """PROMISE P-OCI-10 (#6989 promise 10; 'declares the next lockfile version')."""
    reference = cell.declare()
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url=reference.origin,
            source=kit.LOCK_SOURCE,
            resolved_ref=reference.tag,
            resolved_url=reference.resolved_url(),
            resolved_hash=reference.digest,
        )
    )
    (cell.world.project / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")
    version = cell.lock_version()
    assert version not in kit.PRE_OCI_LOCKFILE_VERSIONS, (
        f"OCI lock declares lockfile_version {version!r}, which an earlier APM reads "
        "and would misread"
    )
    before = cell.snapshot()

    result = driver.run(cell.world, ["install", kit.FROZEN], preload=_EARLIER_READER)

    assert result.returncode == 1, result.stdout + result.stderr
    assert kit.project_changes(before, cell.snapshot()) == []


# -- P11: the token stays at its origin; plain HTTP only to loopback ---------------------


def test_registry_token_is_never_sent_to_the_redirect_origin(cell: kit.OciCell) -> None:
    """PROMISE P-OCI-11 (#6989 promise 11): scheme, host AND port bound the token."""
    user, secret, token = "robot", "s3cret-basic-7f1e", "bearer-token-9a2c"
    cell.origin.require_bearer(user, secret, token)
    blobs = cell.blob_host(cell.origin)
    cell.origin.redirect_blobs(blobs)
    docker = cell.world.home / ".docker-oci"
    docker.mkdir()
    auth = base64.b64encode(f"{user}:{secret}".encode()).decode("ascii")
    (docker / "config.json").write_text(
        json.dumps({"auths": {cell.origin.authority: {"auth": auth}}}), encoding="ascii"
    )
    cell.world.env["DOCKER_CONFIG"] = str(docker)
    cell.credentials[cell.origin.authority] = (user, secret)

    _installed(cell)

    kit.assert_token_stayed_at_origin(cell.origin, blobs, token)


@pytest.mark.parametrize("hop", ["mirror-endpoint", "blob-redirect", "status-url"])
def test_plain_http_is_refused_except_to_loopback(cell: kit.OciCell, hop: str) -> None:
    """PROMISE P-OCI-11 (#6989 promise 11): refused before connecting, nothing written.

    A plain-http status URL is a policy-rejected endpoint: hard ``unknown``, never
    a soft outage the org policy could wave through."""
    cell.trust()
    cell.declare()
    if hop == "mirror-endpoint":
        cell.configure(mirrors={cell.origin.authority: ["http://mirror.oci.test"]}, fallback=False)
    elif hop == "blob-redirect":
        cell.origin.redirect_blobs("http://blobs.oci.test")
    else:
        cell.status_url_override = "http://status.oci.test/apm/status/v1/{digest}"
        cell.configure(status=cell.origin)
    expected = cell.owner()
    if hop == "status-url":
        assert (expected.pilot_code, expected.problem) == (
            OciOutcome.UNKNOWN.value,
            "policy-rejected-endpoint",
        ), expected
    else:
        assert expected.outcome == OciOutcome.INSECURE_TRANSPORT.value, expected
    before = cell.snapshot()

    run = cell.install()

    if hop == "mirror-endpoint":
        # A plain-http mirror is invalid configuration: refused before any dependency
        # is processed (exit 2), so no per-dependency outcome exists (#6989 step 5c).
        assert run.result.returncode == 2, run.evidence()
        assert "insecure-transport" in run.evidence(), run.evidence()
        after = cell.snapshot()
        assert kit.project_changes(before, after) == [], run.evidence()
        assert kit.home_harness_changes(before, after) == [], run.evidence()
        assert not any(server.requests for server in cell.servers), run.evidence()
        return
    kit.assert_nothing_written(cell, run, before, expected, problem=hop == "status-url")
