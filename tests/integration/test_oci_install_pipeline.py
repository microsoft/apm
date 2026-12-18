"""`apm install` of an oci:// skill, end to end in-process (#6989 steps 5-7).

The committed NGC openfold3-nim artifact (tests/fixtures/oci/ngc-openfold3-nim:
manifest, config and payload bytes exactly as NGC serves them) is served by an
in-process loopback registry. The trust anchor is NVIDIA's root taken from the
artifact's own OMS bundle and pinned with `apm trust add --fingerprint`.
"""

from __future__ import annotations

import base64
import datetime as dt
import gzip
import hashlib
import io
import json
import re
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from click.testing import CliRunner
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from apm_cli.cli import cli
from apm_cli.core.scope import get_apm_home
from apm_cli.models.apm_package import clear_apm_yml_cache

pytestmark = [pytest.mark.component, pytest.mark.promise("P-SPEC-oci-install-pipeline")]

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "oci" / "ngc-openfold3-nim"
DIGEST = "sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81"
NAME = "nvidia/skills/openfold3-nim"
NVIDIA_ROOT = "sha256:6f1bb875b77aea3fc878a7a3237497235c53657601375c0ef4bdcde69e843782"
SKILL_DIRS = (".agents/skills/openfold3-nim", ".claude/skills/openfold3-nim")


class FakeRegistry:
    """Loopback OCI distribution subset serving the NGC fixture by digest."""

    def __init__(self, *, tamper_layer: bool = False, basic: str | None = None, name: str = NAME):
        manifest = (FIXTURE / "manifest.json").read_bytes()
        layer = bytearray((FIXTURE / "payload.tar.gz").read_bytes())
        if tamper_layer:
            layer[5000] ^= 0x01
        self.blobs = {
            "sha256:" + hashlib.sha256((FIXTURE / "config.json").read_bytes()).hexdigest(): (
                FIXTURE / "config.json"
            ).read_bytes(),
            "sha256:d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402": bytes(layer),
        }
        self.manifests = {DIGEST: manifest, "0.1.0": manifest}
        self.requests: list[str] = []
        self.basic = basic  # when set, every /v2/<name>/ read needs this Authorization
        self.name = name
        self.tag_digests: dict[str, str] = {}  # a moved tag answers HEAD with another digest
        self.authorized = 0
        registry = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, body=b"", headers=None):
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def do_GET(self):
                registry.requests.append(f"{self.command} {self.path}")
                path = self.path.split("?")[0]
                if path == "/v2/":
                    return self._send(200, b"{}")
                m = re.match(rf"^/v2/{registry.name}/(manifests|blobs|referrers)/(.+)$", path)
                if not m:
                    return self._send(404)
                kind, ref = m.groups()
                if registry.basic is not None:
                    if self.headers.get("Authorization") != registry.basic:
                        return self._send(401, b"", {"WWW-Authenticate": 'Basic realm="fake"'})
                    registry.authorized += 1
                if kind == "referrers":
                    index = {
                        "schemaVersion": 2,
                        "mediaType": "application/vnd.oci.image.index.v1+json",
                        "manifests": [],
                    }
                    return self._send(
                        200,
                        json.dumps(index).encode(),
                        {"Content-Type": "application/vnd.oci.image.index.v1+json"},
                    )
                store = registry.manifests if kind == "manifests" else registry.blobs
                if ref not in store:
                    return self._send(404)
                served = registry.tag_digests.get(ref, DIGEST)
                headers = {"Docker-Content-Digest": served if kind == "manifests" else ref}
                if kind == "manifests":
                    headers["Content-Type"] = "application/vnd.oci.image.manifest.v1+json"
                return self._send(200, store[ref], headers)

            do_HEAD = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def ref(self, tag: str = "0.1.0") -> str:
        return f"oci://127.0.0.1:{self.port}/{self.name}:{tag}@{DIGEST}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def registry():
    reg = FakeRegistry()
    yield reg
    reg.close()


def _nvidia_root(tmp_path: Path) -> Path:
    raw = gzip.decompress((FIXTURE / "payload.tar.gz").read_bytes())
    with tarfile.open(fileobj=io.BytesIO(raw)) as tf:
        bundle = json.load(tf.extractfile("payload/skill.oms.sig"))
    root = base64.b64decode(
        bundle["verificationMaterial"]["x509CertificateChain"]["certificates"][-1]["rawBytes"]
    )
    path = tmp_path / "nv-agent-root.der"
    path.write_bytes(root)
    return path


def _project(tmp_path: Path, ref: str, monkeypatch) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text(
        f"name: demo\nversion: 0.1.0\ndependencies:\n  apm:\n    - {ref}\n", encoding="utf-8"
    )
    monkeypatch.chdir(project)
    return project


def _apm(*args: str):
    return CliRunner().invoke(cli, list(args), catch_exceptions=False)


def _trust(tmp_path: Path, glob: str = "127.0.0.1:*/nvidia/skills/*"):
    return _apm(
        "trust",
        "add",
        glob,
        "--evidence",
        "oms-payload",
        "--root",
        str(_nvidia_root(tmp_path)),
        "--fingerprint",
        NVIDIA_ROOT,
    )


def _operator_key() -> tuple[ec.EllipticCurvePrivateKey, str]:
    """A P-256 operator status key, pinned under $APM_HOME/oci-trust/keys by fingerprint."""
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key()
    pem = public.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    spki = public.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    fp = "sha256:" + hashlib.sha256(spki).hexdigest()
    keys = get_apm_home() / "oci-trust" / "keys"
    keys.mkdir(parents=True, exist_ok=True)
    (keys / fp.split(":")[1]).write_bytes(pem)
    return key, fp


def _envelope(key: ec.EllipticCurvePrivateKey, status: str, digest: str = DIGEST) -> bytes:
    """One signed record: ECDSA P-256 / SHA-256, DER signature over the payload bytes."""
    now = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = json.dumps(
        {
            "subject": digest,
            "status": status,
            "sequence": 3,
            "issued_at": now,
            "max_age": 3600,
            "authority": "operator",
        }
    ).encode()
    sig = key.sign(payload, ec.ECDSA(hashes.SHA256()))
    record = {
        "payload": base64.b64encode(payload).decode(),
        "signature": base64.b64encode(sig).decode(),
        "authority": "operator",
    }
    return json.dumps({"records": [record]}).encode()


def _status_config(text: str) -> None:
    config = get_apm_home() / "oci.yml"
    config.write_text(config.read_text() + text)


def _withdraw(digest: str = DIGEST) -> None:
    """Publish a signed operator withdrawal record in the local status mirror."""
    key, fp = _operator_key()
    records = get_apm_home() / "status-records"
    records.mkdir(exist_ok=True)
    (records / f"{digest.split(':')[1]}.json").write_bytes(_envelope(key, "withdrawn", digest))
    _status_config(f"status:\n  operator_keys: [{fp}]\n  records_dir: status-records\n")


class StatusServer:
    """Loopback HTTP status source: one envelope for every digest, or (a mapping)
    one per digest, 404 for the others."""

    def __init__(self, body: bytes | dict[str, bytes]):
        self.requests: list[str] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                server.requests.append(self.path)
                digest = self.path.rsplit("/", 1)[-1]
                served = body if isinstance(body, bytes) else body.get(digest)
                if served is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(served)))
                self.end_headers()
                self.wfile.write(served)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/status/{{digest}}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _closed_port() -> int:
    probe = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = probe.server_address[1]
    probe.server_close()
    return port


def _outcomes(project: Path) -> list[dict]:
    return json.loads((project / ".apm-local" / "oci-outcomes.json").read_text())["dependencies"]


REPORT = "oci-report.json"  # a refused install writes its outcomes only here (-o, Law C G)


def _report(project: Path) -> list[dict]:
    return json.loads((project / REPORT).read_text())["dependencies"]


def test_trust_add_prints_what_it_trusts_and_warns_for_oms_payload(tmp_path):
    result = _trust(tmp_path)

    assert result.exit_code == 0, result.output
    assert "Added trust for 127.0.0.1:*/nvidia/skills/* (oms-payload evidence)" in result.output
    assert f"root  {NVIDIA_ROOT}  CN=NVIDIA Agent Capabilities CA" in result.output
    assert "only be verified after the layer is downloaded" in result.output
    listed = _apm("trust", "list")
    assert "evidence=oms-payload" in listed.output and NVIDIA_ROOT in listed.output


def test_trust_add_refuses_a_root_with_another_fingerprint(tmp_path):
    result = _apm(
        "trust",
        "add",
        "x/*",
        "--evidence",
        "oms-payload",
        "--root",
        str(_nvidia_root(tmp_path)),
        "--fingerprint",
        "sha256:" + "1" * 64,
    )

    assert result.exit_code == 1
    assert "signer-untrusted" in result.output and "not the expected" in result.output
    assert not (get_apm_home() / "oci.yml").exists()


def test_install_verifies_and_deploys_the_ngc_skill_into_both_harnesses(
    tmp_path, monkeypatch, registry
):
    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)

    result = _apm("install", "--target", "copilot,claude", "--verbose")

    assert result.exit_code == 0, result.output
    for d in SKILL_DIRS:
        assert (
            (project / d / "SKILL.md")
            .read_text(encoding="utf-8")
            .startswith("---\nname: openfold3-nim")
        )
    lock = (project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "source: oci" in lock
    assert f"resolved_hash: {DIGEST}" in lock
    assert f"resolved_url: oci://127.0.0.1:{registry.port}/{NAME}@{DIGEST}" in lock
    assert '"pilot_code": null' in result.output or '"outcome": "ok"' in result.output
    assert "cache-pin" not in result.output  # B8: the digest is the pin, not a commit
    assert not any("/manifests/0.1.0" in r for r in registry.requests)  # never by tag
    (entry,) = _outcomes(project)
    assert (entry["outcome"], entry["pilot_code"], entry["decision"]) == ("ok", "unknown", "allow")
    assert (entry["digest"], entry["status"]["result"], entry["override"]) == (
        DIGEST,
        "unknown",
        None,
    )


def test_frozen_reinstall_replays_the_locked_digest_even_when_the_tag_label_moves(
    tmp_path, monkeypatch, registry
):
    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)
    assert _apm("install", "--target", "copilot,claude").exit_code == 0
    lock_before = (project / "apm.lock.yaml").read_bytes()
    (project / "apm.yml").write_text(
        (project / "apm.yml").read_text().replace(":0.1.0@", ":9.9.9@")
    )
    registry.requests.clear()

    warm = _apm("install", "--frozen", "--target", "copilot,claude")

    assert warm.exit_code == 0, warm.output
    assert registry.requests == []  # the verified bytes come from the blob cache
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cold-cache"))
    cold = _apm("install", "--frozen", "--target", "copilot,claude")

    assert cold.exit_code == 0, cold.output
    assert (project / "apm.lock.yaml").read_bytes() == lock_before
    assert any(f"/manifests/{DIGEST}" in r for r in registry.requests)
    assert not any("/manifests/9.9.9" in r or "/manifests/0.1.0" in r for r in registry.requests)


def test_tampered_layer_fails_closed_with_nothing_deployed(tmp_path, monkeypatch):
    bad = FakeRegistry(tamper_layer=True)
    try:
        assert _trust(tmp_path).exit_code == 0
        project = _project(tmp_path, bad.ref(), monkeypatch)

        result = _apm("install", "--target", "copilot,claude")
    finally:
        bad.close()

    assert result.exit_code == 1
    assert "digest-mismatch" in result.output
    assert not any((project / d).exists() for d in SKILL_DIRS)
    assert not (project / "apm.lock.yaml").exists()


def test_withdrawn_digest_blocks_and_only_a_recorded_override_installs(
    tmp_path, monkeypatch, registry
):
    assert _trust(tmp_path).exit_code == 0
    _withdraw()
    project = _project(tmp_path, registry.ref(), monkeypatch)
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("[user]\n\tname = Pilot Reviewer\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    for name in ("USER", "USERNAME", "LOGNAME"):
        monkeypatch.delenv(name, raising=False)

    blocked = _apm("install", "--target", "copilot,claude")

    assert blocked.exit_code == 1
    assert "withdrawn:" in blocked.output
    assert not any((project / d).exists() for d in SKILL_DIRS)
    assert registry.requests == []  # a withdrawn digest costs no download

    allowed = _apm(
        "install",
        "--target",
        "copilot,claude",
        "--override",
        "withdrawn",
        "--digest",
        DIGEST,
        "--reason",
        "pilot: reproduce run 42",
    )

    assert allowed.exit_code == 0, allowed.output
    assert all((project / d / "SKILL.md").exists() for d in SKILL_DIRS)
    receipt = json.loads(
        (project / ".apm-local" / "audit-receipts.jsonl").read_text().splitlines()[0]
    )
    assert (receipt["kind"], receipt["code"], receipt["digest"]) == (
        "override",
        "withdrawn",
        DIGEST,
    )
    assert receipt["why"] == "pilot: reproduce run 42"
    # B9: git user, then OS user; always labelled self-reported.
    assert (receipt["who"], receipt["who_source"], receipt["identity"]) == (
        "Pilot Reviewer",
        "git-user",
        "self-reported",
    )
    audit = _apm("audit")
    assert f"override withdrawn {DIGEST}" in audit.output
    assert "pilot: reproduce run 42" in audit.output


def test_override_without_digest_and_reason_is_a_usage_error(tmp_path, monkeypatch, registry):
    _project(tmp_path, registry.ref(), monkeypatch)

    result = _apm("install", "--override", "withdrawn")

    assert result.exit_code == 2
    assert "--override needs --digest" in result.output


def test_frozen_reinstall_of_a_now_withdrawn_digest_fails_closed(tmp_path, monkeypatch, registry):
    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)
    assert _apm("install", "--target", "copilot,claude").exit_code == 0
    lock_before = (project / "apm.lock.yaml").read_bytes()
    _withdraw()
    registry.requests.clear()

    result = _apm("install", "--frozen", "--target", "copilot,claude")

    assert result.exit_code == 1
    assert "withdrawn:" in result.output
    assert registry.requests == []
    assert (project / "apm.lock.yaml").read_bytes() == lock_before


def test_http_status_source_serving_a_withdrawal_blocks_before_any_download(
    tmp_path, monkeypatch, registry
):
    assert _trust(tmp_path).exit_code == 0
    key, fp = _operator_key()
    status = StatusServer(_envelope(key, "withdrawn"))
    _status_config(
        f"status:\n  operator_keys: [{fp}]\n  sources:\n"
        f"    - match: '127.0.0.1:*/nvidia/skills/*'\n      url: '{status.url}'\n"
    )
    project = _project(tmp_path, registry.ref(), monkeypatch)
    try:
        result = _apm("install", "--target", "copilot,claude", "-o", REPORT)
    finally:
        status.close()

    assert result.exit_code == 1
    assert "withdrawn:" in result.output
    assert f"outcome=withdrawn digest={DIGEST}" in result.output  # the pilot's stable token
    assert status.requests == [f"/status/{DIGEST}"]
    assert registry.requests == []
    assert not any((project / d).exists() for d in SKILL_DIRS)
    assert not (project / ".apm-local").exists()  # Law C: a refusal writes no outcome file
    (entry,) = _report(project)
    assert (entry["outcome"], entry["pilot_code"], entry["decision"]) == (
        "withdrawn",
        "withdrawn",
        "block",
    )
    assert entry["status"] == {"result": "withdrawn", "problem": None}


def test_unreachable_status_source_is_unknown_and_on_unknown_decides(
    tmp_path, monkeypatch, registry
):
    assert _trust(tmp_path).exit_code == 0
    url = f"http://127.0.0.1:{_closed_port()}/status/{{digest}}"
    source = f"  sources:\n    - match: '127.0.0.1:*/nvidia/skills/*'\n      url: '{url}'\n"
    config = get_apm_home() / "oci.yml"
    trusted = config.read_text()
    config.write_text(trusted + "status:\n  on_unknown: warn\n" + source)
    project = _project(tmp_path, registry.ref(), monkeypatch)

    warned = _apm("install", "--target", "copilot,claude")

    assert warned.exit_code == 0, warned.output
    assert all((project / d / "SKILL.md").exists() for d in SKILL_DIRS)
    (entry,) = _outcomes(project)
    assert (entry["outcome"], entry["pilot_code"], entry["decision"]) == ("ok", "unknown", "allow")
    assert entry["status"] == {"result": "unknown", "problem": "unavailable"}

    config.write_text(trusted + "status:\n  on_unknown: block\n" + source)
    committed = (project / ".apm-local" / "oci-outcomes.json").read_bytes()
    blocked = _apm("install", "--target", "copilot,claude", "-o", REPORT)

    assert blocked.exit_code == 1
    assert "unknown:" in blocked.output
    assert f"outcome=unknown digest={DIGEST}" in blocked.output
    assert (project / ".apm-local" / "oci-outcomes.json").read_bytes() == committed
    (entry,) = _report(project)
    assert (entry["pilot_code"], entry["decision"]) == ("unknown", "block")


@pytest.mark.promise("P-SPEC-oci-status-bad-record-blocks")
def test_status_endpoint_refused_by_policy_is_a_hard_block_no_override_lifts(
    tmp_path, monkeypatch, registry
):
    assert _trust(tmp_path).exit_code == 0
    _status_config(
        "status:\n  on_unknown: warn\n  sources:\n"
        "    - match: '**'\n      url: 'http://status.example.invalid/{digest}'\n"
    )
    project = _project(tmp_path, registry.ref(), monkeypatch)

    result = _apm(
        "install",
        "--target",
        "copilot,claude",
        "--override",
        "unknown",
        "--digest",
        DIGEST,
        "--reason",
        "try to lift a forbidden endpoint",
        "-o",
        REPORT,
    )

    assert result.exit_code == 1
    assert "unknown:" in result.output
    assert registry.requests == []
    assert not any((project / d).exists() for d in SKILL_DIRS)
    assert not (project / ".apm-local").exists()
    (entry,) = _report(project)
    assert (entry["pilot_code"], entry["decision"], entry["override"]) == ("unknown", "block", None)
    assert entry["status"] == {"result": "unknown", "problem": "policy-rejected-endpoint"}


def test_registry_credentials_come_from_the_docker_config(tmp_path, monkeypatch):
    secret = "Basic " + base64.b64encode(b"robot:s3cret").decode()
    registry = FakeRegistry(basic=secret)
    docker = tmp_path / "docker"
    docker.mkdir()
    authority = f"127.0.0.1:{registry.port}"
    auths = {"auths": {authority: {"auth": base64.b64encode(b"robot:s3cret").decode()}}}
    (docker / "config.json").write_text(json.dumps(auths))
    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)
    try:
        monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path / "nowhere"))
        refused = _apm("install", "--target", "copilot,claude", "-o", REPORT)
        (entry,) = _report(project)
        monkeypatch.setenv("DOCKER_CONFIG", str(docker))
        allowed = _apm("install", "--target", "copilot,claude")
    finally:
        registry.close()

    assert refused.exit_code == 1
    assert "auth-required:" in refused.output
    assert "s3cret" not in refused.output
    assert (entry["outcome"], entry["decision"]) == ("auth-required", "block")
    assert allowed.exit_code == 0, allowed.output
    assert registry.authorized > 0
    assert all((project / d / "SKILL.md").exists() for d in SKILL_DIRS)


def test_offline_install_makes_no_request_and_reports_status_offline(
    tmp_path, monkeypatch, registry
):
    assert _trust(tmp_path).exit_code == 0
    key, fp = _operator_key()
    status = StatusServer(_envelope(key, "active"))
    _status_config(
        f"status:\n  operator_keys: [{fp}]\n  sources:\n"
        f"    - match: '127.0.0.1:*/nvidia/skills/*'\n      url: '{status.url}'\n"
    )
    project = _project(tmp_path, registry.ref(), monkeypatch)
    try:
        result = _apm("install", "--target", "copilot,claude", "--offline", "-o", REPORT)
    finally:
        status.close()

    assert (status.requests, registry.requests) == ([], [])
    assert result.exit_code == 1  # nothing cached yet: an offline OCI fetch cannot succeed
    assert not any((project / d).exists() for d in SKILL_DIRS)
    (entry,) = _report(project)
    assert entry["status"] == {"result": "unknown", "problem": "offline"}
    assert entry["decision"] == "block"


@pytest.mark.promise("P-SPEC-oci-install-pipeline")
def test_override_whose_receipt_cannot_be_written_installs_nothing(tmp_path, monkeypatch, registry):
    assert _trust(tmp_path).exit_code == 0
    _withdraw()
    project = _project(tmp_path, registry.ref(), monkeypatch)
    (project / ".apm-local" / "audit-receipts.jsonl").mkdir(parents=True)  # unwritable receipt

    result = _apm(
        "install",
        "--target",
        "copilot,claude",
        "--override",
        "withdrawn",
        "--digest",
        DIGEST,
        "--reason",
        "receipt must land first",
    )

    assert result.exit_code == 1
    assert "cannot write its audit receipt" in result.output
    assert f"outcome=withdrawn digest={DIGEST}" in result.output
    assert not any((project / d).exists() for d in SKILL_DIRS)
    assert not (project / ".apm-local" / "oci-outcomes.json").exists()


def test_invalid_oci_settings_exit_2_before_any_fetch(tmp_path, monkeypatch, registry):
    assert _trust(tmp_path).exit_code == 0
    _status_config("status:\n  on_unknown: maybe\n")
    project = _project(tmp_path, registry.ref(), monkeypatch)

    result = _apm("install", "--target", "copilot,claude")

    assert result.exit_code == 2
    assert "on_unknown" in result.output
    assert registry.requests == []
    assert not (project / ".apm-local" / "oci-outcomes.json").exists()


def test_invalid_oci_settings_do_not_affect_a_project_without_oci_dependencies(
    tmp_path, monkeypatch
):
    (get_apm_home()).mkdir(parents=True, exist_ok=True)
    (get_apm_home() / "oci.yml").write_text("status:\n  on_unknown: maybe\n")
    project = tmp_path / "plain"
    project.mkdir()
    (project / "apm.yml").write_text("name: plain\nversion: 0.1.0\n", encoding="utf-8")
    monkeypatch.chdir(project)

    result = _apm("install", "--target", "copilot")

    assert result.exit_code == 0, result.output


LAYER = "sha256:d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402"


def _cache_entry(digest: str) -> Path:
    from apm_cli.cache.paths import get_cache_root

    hexd = digest.split(":", 1)[1]
    return get_cache_root() / "oci_v1" / hexd[:2] / hexd


@pytest.mark.promise("P-SPEC-oci-blob-cache")
def test_offline_frozen_replay_of_a_verified_digest_installs_from_the_cache(
    tmp_path, monkeypatch, registry
):
    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)
    assert _apm("install", "--target", "copilot,claude").exit_code == 0
    lock_before = (project / "apm.lock.yaml").read_bytes()
    for d in SKILL_DIRS:
        (project / d / "SKILL.md").unlink()
    registry.requests.clear()

    result = _apm("install", "--frozen", "--offline", "--target", "copilot,claude")

    assert result.exit_code == 0, result.output
    assert registry.requests == []
    assert all((project / d / "SKILL.md").exists() for d in SKILL_DIRS)
    assert (project / "apm.lock.yaml").read_bytes() == lock_before
    (entry,) = _outcomes(project)
    assert (entry["outcome"], entry["pilot_code"]) == ("ok", "unknown")
    assert entry["status"] == {"result": "unknown", "problem": "offline"}


@pytest.mark.promise("P-SPEC-oci-blob-cache")
def test_a_tampered_cache_entry_is_refetched_online_and_refused_offline(
    tmp_path, monkeypatch, registry
):
    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)
    assert _apm("install", "--target", "copilot,claude").exit_code == 0
    entry = _cache_entry(LAYER)
    data = bytearray(entry.read_bytes())
    data[5000] ^= 0x01
    entry.write_bytes(bytes(data))
    for d in SKILL_DIRS:
        (project / d / "SKILL.md").unlink()
    registry.requests.clear()

    offline = _apm("install", "--frozen", "--offline", "--target", "copilot,claude")

    assert offline.exit_code == 1
    assert registry.requests == []
    assert not any((project / d / "SKILL.md").exists() for d in SKILL_DIRS)
    assert not entry.exists()  # the damaged entry was evicted on read

    online = _apm("install", "--frozen", "--target", "copilot,claude")

    assert online.exit_code == 0, online.output
    assert registry.requests == [f"GET /v2/{NAME}/blobs/{LAYER}"]
    assert all((project / d / "SKILL.md").exists() for d in SKILL_DIRS)
    assert entry.exists()


@pytest.mark.promise("P-SPEC-oci-blob-cache")
def test_an_artifact_that_fails_verification_never_enters_the_cache(tmp_path, monkeypatch):
    tampered = FakeRegistry(tamper_layer=True)
    try:
        assert _trust(tmp_path).exit_code == 0
        _project(tmp_path, tampered.ref(), monkeypatch)
        result = _apm("install", "--target", "copilot,claude")
    finally:
        tampered.close()

    assert result.exit_code == 1
    assert not _cache_entry(DIGEST).exists()
    assert not _cache_entry(LAYER).exists()


def test_skill_folders_are_named_after_payload_id_not_the_repository(tmp_path, monkeypatch):
    """B6: APS 8.2, payload.id names the install folder; the repository name does not."""
    renamed = FakeRegistry(name="nvidia/skills/pilot-hello")
    try:
        assert _trust(tmp_path).exit_code == 0
        project = _project(tmp_path, renamed.ref(), monkeypatch)
        installed = _apm("install", "--target", "copilot,claude")
        lock = (project / "apm.lock.yaml").read_text(encoding="utf-8")
        removed = _apm("uninstall", renamed.ref())
    finally:
        renamed.close()

    assert installed.exit_code == 0, installed.output
    assert ".agents/skills/openfold3-nim/SKILL.md" in lock
    assert ".claude/skills/openfold3-nim/SKILL.md" in lock
    assert ".agents/skills/pilot-hello" not in lock and ".claude/skills/pilot-hello" not in lock
    assert removed.exit_code == 0, removed.output
    assert not any((project / d).exists() for d in SKILL_DIRS)
    assert not (project / ".agents" / "skills" / "pilot-hello").exists()


def _outdated() -> dict:
    return json.loads(CliRunner().invoke(cli, ["outdated", "--format", "json"]).stdout)


@pytest.mark.promise("P-SPEC-oci-install-pipeline")
def test_outdated_compares_an_oci_row_only_through_its_tag_label(tmp_path, monkeypatch, registry):
    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)
    assert _apm("install", "--target", "copilot,claude").exit_code == 0
    registry.requests.clear()

    same = _outdated()
    registry.tag_digests["0.1.0"] = "sha256:" + "b" * 64
    moved = _outdated()
    (project / "apm.yml").write_text(
        (project / "apm.yml").read_text().replace(":0.1.0@", "@"), encoding="utf-8"
    )
    clear_apm_yml_cache()  # a hand edit inside one process; the CLI reads apm.yml per process
    untagged = _outdated()

    (row,) = same["data"]["packages"]
    assert (row["status"], row["basis"]) == ("up-to-date", "digest")
    (row,) = moved["data"]["packages"]
    assert row["status"] == "outdated"
    assert row["latest"].startswith("0.1.0 sha256:bbbb")
    (row,) = untagged["data"]["packages"]
    assert row["status"] == "not-comparable"
    assert all(r.startswith("HEAD ") and "/manifests/0.1.0" in r for r in registry.requests)
    assert len(registry.requests) == 2  # one HEAD per tagged check; nothing downloaded


PLUGIN_TYPE = "application/vnd.agentpackage.plugin.v1"
PLUGIN_LAYER = "application/vnd.agentpackage.plugin.payload.v1.tar+gzip"


def _kind(value):
    return lambda m, c: c["payload"].update(kind=value)


def _plugin_wrapper(m, c):
    m["artifactType"] = PLUGIN_TYPE
    m["layers"][0]["mediaType"] = PLUGIN_LAYER


# (case, manifest/config mutation, outcome) for the identical OMS-signed layer.
TAMPERS = [
    # F12 [A]: content-only evidence binds nothing in the manifest or the config.
    (
        "t1-aws-kind-and-permissions",
        lambda m, c: (_kind("agent-plugin")(m, c), c.update(permissions={"network": "*"})),
        "missing-evidence",
    ),
    ("extra-config-field", lambda m, c: c.update(permissions={"network": "*"}), "missing-evidence"),
    ("config-kind-swap", _kind("agent-plugin"), "missing-evidence"),
    ("artifact-type-swap-to-plugin-profile", _plugin_wrapper, "missing-evidence"),
    (
        "executable-bit-claimed",
        lambda m, c: c["files"][0].update(executable=True),
        "missing-evidence",
    ),
    # F12 [B]: any evidence class, the triple must name exactly one known profile.
    (
        "t2-aws-placeholder-artifact-type",
        lambda m, c: m.update(artifactType="application/vnd.placeholder.skill.v1"),
        "media-type-rejected",
    ),
    (
        "artifact-type-only-swap",
        lambda m, c: m.update(artifactType=PLUGIN_TYPE),
        "media-type-rejected",
    ),
]


@pytest.mark.promise("P-SPEC-oci-aps-package-config", "P-SPEC-oci-aps-media-profile")
@pytest.mark.parametrize(("case", "mutate", "outcome"), TAMPERS, ids=[t[0] for t in TAMPERS])
def test_a_tampered_manifest_around_the_identical_signed_payload_is_refused(
    tmp_path, monkeypatch, registry, case, mutate, outcome
):
    """cncf/toc#2377 (AWS report) and spec round 1 F12: the manifest or config is
    rewritten, the OMS-signed layer is byte-identical; an oms-payload rule refuses it."""
    manifest = json.loads((FIXTURE / "manifest.json").read_bytes())
    config = json.loads((FIXTURE / "config.json").read_bytes())
    mutate(manifest, config)
    config_bytes = json.dumps(config).encode()
    config_digest = "sha256:" + hashlib.sha256(config_bytes).hexdigest()
    registry.blobs[config_digest] = config_bytes
    manifest["config"].update(digest=config_digest, size=len(config_bytes))
    manifest_bytes = json.dumps(manifest).encode()
    tampered = "sha256:" + hashlib.sha256(manifest_bytes).hexdigest()
    registry.manifests[tampered] = manifest_bytes
    assert _trust(tmp_path).exit_code == 0
    ref = f"oci://127.0.0.1:{registry.port}/{NAME}:0.1.0@{tampered}"
    project = _project(tmp_path, ref, monkeypatch)

    result = _apm("install", "--target", "copilot,claude", "-o", REPORT)

    assert result.exit_code == 1, result.output
    assert f"outcome={outcome} digest={tampered}" in result.output
    assert not any((project / d).exists() for d in SKILL_DIRS)
    (entry,) = _report(project)
    assert (entry["outcome"], entry["decision"]) == (outcome, "block")


def _rewrap(registry) -> str:
    """The same config and signed payload layer under a new manifest (new digest)."""
    manifest = json.loads((FIXTURE / "manifest.json").read_bytes())
    manifest["annotations"]["org.opencontainers.image.title"] = "rewrapped"
    raw = json.dumps(manifest).encode()
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    registry.manifests[digest] = raw
    return digest


# The OMS subject over the fixture's signed files: the signed content digest (req-oci-016).
SIGNED = "sha256:01f6bc18bd29ff0fbd2f992710ea9d149f86d5da9c4be79bf05bd6b243132782"


def _repack(registry) -> tuple[str, str]:
    """The same signed files re-gzipped into a new layer under a new manifest."""
    layer = gzip.compress(gzip.decompress((FIXTURE / "payload.tar.gz").read_bytes()), 1, mtime=0)
    layer_digest = "sha256:" + hashlib.sha256(layer).hexdigest()
    registry.blobs[layer_digest] = layer
    manifest = json.loads((FIXTURE / "manifest.json").read_bytes())
    manifest["layers"][0].update(digest=layer_digest, size=len(layer))
    raw = json.dumps(manifest).encode()
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    registry.manifests[digest] = raw
    return digest, layer_digest


@pytest.mark.promise("P-SPEC-oci-withdrawal-remembered")
@pytest.mark.parametrize("frozen", [False, True], ids=["install", "frozen-replay"])
def test_a_re_packed_withdrawn_payload_is_refused_by_its_signed_content_digest(
    tmp_path, monkeypatch, registry, frozen
):
    """Spec round 2 F36: re-gzipping the signed files changes the layer, never the subject."""
    assert _trust(tmp_path).exit_code == 0
    key, fp = _operator_key()
    bodies: dict[str, bytes] = {}
    status = StatusServer(bodies)
    _status_config(
        f"status:\n  operator_keys: [{fp}]\n  sources:\n"
        f"    - match: '127.0.0.1:*/nvidia/skills/*'\n      url: '{status.url}'\n"
    )
    repacked, layer = _repack(registry)
    project = _project(
        tmp_path, f"oci://127.0.0.1:{registry.port}/{NAME}:9.9.9@{repacked}", monkeypatch
    )
    try:
        first = _apm("install", "--target", "copilot,claude")
        locked = _lock(project)["dependencies"][0]["evidence"]
        bodies[SIGNED] = _envelope(key, "withdrawn", SIGNED)
        registry.requests.clear()
        if frozen:
            monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cold-cache"))
        before = (project / "apm.lock.yaml").read_bytes()
        argv = ("install", "--frozen") if frozen else ("install",)
        refused = _apm(*argv, "--target", "copilot,claude", "-o", REPORT)
    finally:
        status.close()
    memory = [json.loads(p.read_text()) for p in (get_apm_home() / "oci-status").glob("*.json")]

    assert layer != LAYER and first.exit_code == 0, first.output
    assert refused.exit_code == 1, refused.output
    assert f"outcome=withdrawn digest={repacked}" in refused.output
    assert locked == {
        "class": "content-only",
        "signed_content_digest": SIGNED,
        "payload_digests": [layer],
    }
    assert (project / "apm.lock.yaml").read_bytes() == before
    assert any(m["digest"] == SIGNED and m["status"] == "withdrawn" for m in memory), memory
    if frozen:  # decided from the lock's signed content digest before any registry request
        assert registry.requests == []


@pytest.mark.promise("P-SPEC-oci-withdrawal-remembered")
def test_a_withdrawn_payload_is_refused_under_any_new_manifest_and_remembered(
    tmp_path, monkeypatch, registry
):
    """Spec F13: content-only evidence keys withdrawal on the signed payload layer too."""
    assert _trust(tmp_path).exit_code == 0
    key, fp = _operator_key()
    status = StatusServer({LAYER: _envelope(key, "withdrawn", LAYER)})
    config = get_apm_home() / "oci.yml"
    trusted = config.read_text()
    config.write_text(
        trusted + f"status:\n  operator_keys: [{fp}]\n  sources:\n"
        f"    - match: '127.0.0.1:*/nvidia/skills/*'\n      url: '{status.url}'\n"
    )
    rewrapped = _rewrap(registry)
    project = _project(
        tmp_path, f"oci://127.0.0.1:{registry.port}/{NAME}:9.9.9@{rewrapped}", monkeypatch
    )
    try:
        refused = _apm("install", "--target", "copilot,claude", "-o", REPORT)
    finally:
        status.close()  # the source is gone: only memory can answer now
    memory = [json.loads(p.read_text()) for p in (get_apm_home() / "oci-status").glob("*.json")]
    clear_apm_yml_cache()
    (project / "apm.yml").write_text(
        (project / "apm.yml").read_text().replace(f":9.9.9@{rewrapped}", f":0.1.0@{DIGEST}")
    )
    remembered = _apm("install", "--target", "copilot,claude", "-o", REPORT)

    assert refused.exit_code == 1, refused.output
    assert f"outcome=withdrawn digest={rewrapped}" in refused.output
    assert any(m["digest"] == LAYER and m["status"] == "withdrawn" for m in memory), memory
    assert remembered.exit_code == 1, remembered.output
    assert f"outcome=withdrawn digest={DIGEST}" in remembered.output
    assert not any(LAYER in r for r in registry.requests)  # refused before the payload
    assert not any((project / d).exists() for d in SKILL_DIRS)


def test_an_override_naming_the_withdrawn_payload_digest_installs(tmp_path, monkeypatch, registry):
    assert _trust(tmp_path).exit_code == 0
    key, fp = _operator_key()
    status = StatusServer({LAYER: _envelope(key, "withdrawn", LAYER)})
    _status_config(
        f"status:\n  operator_keys: [{fp}]\n  sources:\n"
        f"    - match: '127.0.0.1:*/nvidia/skills/*'\n      url: '{status.url}'\n"
    )
    project = _project(tmp_path, registry.ref(), monkeypatch)
    try:
        result = _apm(
            "install",
            "--target",
            "copilot,claude",
            "--override",
            "withdrawn",
            "--digest",
            LAYER,
            "--reason",
            "payload incident replay",
        )
    finally:
        status.close()

    assert result.exit_code == 0, result.output
    assert all((project / d / "SKILL.md").exists() for d in SKILL_DIRS)
    (entry,) = _outcomes(project)
    assert entry["outcome"] == "override-recorded"


def _lock(project: Path) -> dict:
    import yaml

    return yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))


@pytest.mark.promise("P-SPEC-oci-lockfile-version-gate")
def test_the_lock_records_content_only_evidence_and_frozen_refuses_a_downgrade(
    tmp_path, monkeypatch, registry
):
    """Spec F11: evidence is recorded; a frozen replay never accepts a weaker class."""
    import yaml

    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)
    assert _apm("install", "--target", "copilot,claude").exit_code == 0
    (row,) = _lock(project)["dependencies"]
    lock = _lock(project)
    lock["dependencies"][0]["evidence"] = {"class": "manifest-signature"}
    (project / "apm.lock.yaml").write_text(yaml.safe_dump(lock, sort_keys=False))

    result = _apm("install", "--frozen", "--target", "copilot,claude", "-o", REPORT)

    evidence = row["evidence"]
    assert set(evidence) == {"class", "payload_digests", "signed_content_digest"}
    assert (evidence["class"], evidence["payload_digests"]) == ("content-only", [LAYER])
    assert evidence["signed_content_digest"].startswith("sha256:")
    assert result.exit_code == 1, result.output
    assert f"outcome=missing-evidence digest={DIGEST}" in result.output
    (entry,) = _report(project)
    assert "the lockfile recorded manifest-signature" in entry["detail"]


@pytest.mark.promise("P-SPEC-oci-withdrawal-remembered")
def test_frozen_replay_checks_the_recorded_payload_digest_before_any_fetch(
    tmp_path, monkeypatch, registry
):
    """Spec F13: a frozen replay reads payload_digests from the lock (F11)."""
    assert _trust(tmp_path).exit_code == 0
    _project(tmp_path, registry.ref(), monkeypatch)
    assert _apm("install", "--target", "copilot,claude").exit_code == 0
    key, fp = _operator_key()
    status = StatusServer({LAYER: _envelope(key, "withdrawn", LAYER)})
    _status_config(
        f"status:\n  operator_keys: [{fp}]\n  sources:\n"
        f"    - match: '127.0.0.1:*/nvidia/skills/*'\n      url: '{status.url}'\n"
    )
    registry.requests.clear()
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cold-cache"))  # no cached payload
    try:
        result = _apm("install", "--frozen", "--target", "copilot,claude")
    finally:
        status.close()

    assert result.exit_code == 1, result.output
    assert f"outcome=withdrawn digest={DIGEST}" in result.output
    assert registry.requests == []  # decided from the lock and the status source alone
    assert f"/status/{LAYER}" in status.requests


@pytest.mark.promise("P-SPEC-oci-lockfile-version-gate")
def test_uninstalling_the_last_oci_dependency_writes_lockfile_version_4(
    tmp_path, monkeypatch, registry
):
    """Spec F8: "5" while an oci entry exists, "4" again once none remains."""
    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)
    assert _apm("install", "--target", "copilot,claude").exit_code == 0
    installed = _lock(project)["lockfile_version"]
    clear_apm_yml_cache()

    removed = _apm("uninstall", registry.ref())

    assert installed == "5"
    assert removed.exit_code == 0, removed.output
    assert _lock(project)["lockfile_version"] == "4"
    assert _schema_errors("lockfile-v0.1.68.schema.json", _lock(project)) == []  # a 1.0 reader


def _schema_errors(name: str, doc: object) -> list[str]:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    from tests.spec_conformance._helpers import load_schema

    names = ("lockfile-v0.1.46.schema.json", "lockfile-v0.1.68.schema.json", name)
    schemas = [load_schema(n) for n in names]
    registry = Registry().with_resources((s["$id"], Resource.from_contents(s)) for s in schemas)
    validator = Draft202012Validator(schemas[-1], registry=registry)
    return [error.message for error in validator.iter_errors(doc)]


@pytest.mark.promise("P-SPEC-oci-schema-resources")
def test_the_written_oci_row_is_the_amendment_entry_shape(tmp_path, monkeypatch, registry):
    """Spec F9/F10: host, port and repository identity; no commit or content hash; oci-v1 valid."""
    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)

    result = _apm("install", "--target", "copilot,claude")

    assert result.exit_code == 0, result.output
    lock = _lock(project)
    (row,) = lock["dependencies"]
    assert (row["host"], row["port"], row["repo_url"]) == ("127.0.0.1", registry.port, NAME)
    assert row["resolved_url"] == f"oci://127.0.0.1:{registry.port}/{NAME}@{DIGEST}"
    assert row["resolved_hash"] == DIGEST
    assert "content_hash" not in row and "resolved_commit" not in row
    assert _schema_errors("lockfile-oci-v1.schema.json", lock) == []
    assert _schema_errors("lockfile-v0.1.68.schema.json", lock) != []  # "5" is new to 1.0


@pytest.mark.promise("P-SPEC-oci-source-digest-identity")
def test_one_identity_declared_with_two_digests_fails_closed(tmp_path, monkeypatch, registry):
    """Spec F9 (req-oci-004): one identity, two digests is a conflict, never a silent pick."""
    assert _trust(tmp_path).exit_code == 0
    other = registry.ref().replace(DIGEST, "sha256:" + "b" * 64)
    project = _project(tmp_path, registry.ref(), monkeypatch)
    manifest = project / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + f"    - {other}\n", encoding="utf-8")

    result = _apm("install", "--target", "copilot,claude")

    assert result.exit_code == 2, result.output
    assert f"with 2 digests ({DIGEST}, {'sha256:' + 'b' * 64})" in " ".join(result.output.split())
    assert not (project / "apm.lock.yaml").exists()
    assert not (project / ".claude").exists()


@pytest.mark.promise("P-SPEC-oci-source-digest-identity")
def test_a_git_and_an_oci_declaration_of_one_identity_fail_closed(tmp_path, monkeypatch):
    """Spec round 2 F37 (req-oci-004): one identity never spans two sources."""
    assert _trust(tmp_path, "codeberg.org/acme/*").exit_code == 0
    oci = f"oci://codeberg.org/acme/skill@{DIGEST}"
    project = _project(tmp_path, oci, monkeypatch)
    manifest = project / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "    - codeberg.org/acme/skill\n")
    lock = project / "apm.lock.yaml"
    lock.write_bytes(b'lockfile_version: "4"\ndependencies: []\n')
    before = sorted(p.relative_to(project).as_posix() for p in project.rglob("*"))

    result = _apm("install", "--target", "copilot,claude")

    out = " ".join(result.output.split())
    assert result.exit_code == 2, result.output
    assert f"as codeberg.org/acme/skill and as {oci}" in out
    assert lock.read_bytes() == b'lockfile_version: "4"\ndependencies: []\n'
    assert sorted(p.relative_to(project).as_posix() for p in project.rglob("*")) == before


def _drifted(tmp_path, monkeypatch, registry) -> tuple[Path, str, bytes]:
    """Install DIGEST, then declare a re-wrapped digest in apm.yml (lock still says DIGEST)."""
    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)
    assert _apm("install", "--target", "copilot,claude").exit_code == 0
    rewrapped = _rewrap(registry)
    manifest = project / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace(DIGEST, rewrapped))
    clear_apm_yml_cache()
    registry.requests.clear()
    return project, rewrapped, (project / "apm.lock.yaml").read_bytes()


@pytest.mark.promise("P-SPEC-oci-install-pipeline")
def test_a_new_declared_digest_is_drift_a_plain_install_fetches_and_relocks(
    tmp_path, monkeypatch, registry
):
    """Spec round 2 F38: a non-frozen install fetches the declared digest and rewrites."""
    project, rewrapped, _before = _drifted(tmp_path, monkeypatch, registry)

    result = _apm("install", "--target", "copilot,claude")

    (row,) = _lock(project)["dependencies"]
    assert result.exit_code == 0, result.output
    assert (row["resolved_hash"], row["resolved_url"].rsplit("@", 1)[1]) == (rewrapped, rewrapped)
    assert f"#{rewrapped}" in result.output and f"#{DIGEST}" not in result.output
    assert any(f"/manifests/{rewrapped}" in r for r in registry.requests)


@pytest.mark.promise("P-SPEC-oci-install-pipeline")
def test_a_new_declared_digest_under_frozen_fails_before_any_write(tmp_path, monkeypatch, registry):
    project, _rewrapped, before = _drifted(tmp_path, monkeypatch, registry)

    result = _apm("install", "--frozen", "--target", "copilot,claude")

    assert result.exit_code == 1, result.output
    assert (project / "apm.lock.yaml").read_bytes() == before
    assert registry.requests == []


@pytest.mark.promise("P-SPEC-oci-install-pipeline")
def test_audit_reports_a_declared_digest_that_differs_from_the_lock(
    tmp_path, monkeypatch, registry
):
    _project_dir, _rewrapped, _before = _drifted(tmp_path, monkeypatch, registry)

    result = _apm("audit", "--ci")

    assert result.exit_code != 0, result.output


@pytest.mark.promise("P-SPEC-oci-install-pipeline")
@pytest.mark.parametrize("frozen", [False, True], ids=["install", "frozen"])
@pytest.mark.parametrize("field", ["resolved_hash", "host"])
def test_a_self_inconsistent_oci_lock_entry_is_refused_before_any_request(
    tmp_path, monkeypatch, registry, frozen, field
):
    """Spec round 2 F38 (req-oci-005): the lock entry must agree with its own resolved_url."""
    import yaml

    assert _trust(tmp_path).exit_code == 0
    project = _project(tmp_path, registry.ref(), monkeypatch)
    assert _apm("install", "--target", "copilot,claude").exit_code == 0
    lock = _lock(project)
    lock["dependencies"][0][field] = "sha256:" + "b" * 64 if field == "resolved_hash" else "evil.io"
    (project / "apm.lock.yaml").write_text(yaml.safe_dump(lock, sort_keys=False))
    before = (project / "apm.lock.yaml").read_bytes()
    registry.requests.clear()

    argv = ("install", "--frozen") if frozen else ("install",)
    result = _apm(*argv, "--target", "copilot,claude")

    assert result.exit_code == 1, result.output
    assert "differ" in result.output and "resolved_url" in result.output
    assert registry.requests == []
    assert (project / "apm.lock.yaml").read_bytes() == before


REWRAP_CASES = json.loads(
    (FIXTURE.parents[1] / "spec-conformance" / "oci" / "rewrap-cases.json").read_text()
)["cases"]


@pytest.mark.promise("P-SPEC-oci-withdrawal-remembered", "P-SPEC-oci-aps-package-config")
@pytest.mark.parametrize("case", REWRAP_CASES, ids=[c["id"] for c in REWRAP_CASES])
def test_every_spec_rewrap_case_gets_its_expected_outcome(tmp_path, monkeypatch, registry, case):
    """Spec round 2 F52: tests/fixtures/spec-conformance/oci/rewrap-cases.json, as served."""
    config = json.dumps(case["config"]).encode()
    manifest = json.dumps(case["manifest"]).encode()
    layer = (FIXTURE.parents[1] / case["layer_blob"]).read_bytes()
    registry.blobs["sha256:" + hashlib.sha256(config).hexdigest()] = config
    registry.blobs[case["layer_digests"][0]] = layer
    registry.manifests[case["manifest_digest"]] = manifest
    assert _trust(tmp_path).exit_code == 0
    key, fp = _operator_key()
    status = StatusServer({d: _envelope(key, "withdrawn", d) for d in case["status_withdrawn"]})
    _status_config(
        f"status:\n  operator_keys: [{fp}]\n  sources:\n"
        f"    - match: '127.0.0.1:*/nvidia/skills/*'\n      url: '{status.url}'\n"
    )
    ref = f"oci://127.0.0.1:{registry.port}/{NAME}:0.1.0@{case['manifest_digest']}"
    project = _project(tmp_path, ref, monkeypatch)
    try:
        result = _apm("install", "--target", "copilot,claude", "-o", REPORT)
    finally:
        status.close()

    outcome = case["expected_outcome"]
    assert "sha256:" + hashlib.sha256(manifest).hexdigest() == case["manifest_digest"]
    assert "sha256:" + hashlib.sha256(layer).hexdigest() == case["layer_digests"][0]
    assert result.exit_code == 1, result.output
    assert f"outcome={outcome} digest={case['manifest_digest']}" in result.output
    assert not any((project / d).exists() for d in SKILL_DIRS)
    assert case["evidence_class"] == "content-only" and case["spec_anchor"].startswith("req-oci-")
