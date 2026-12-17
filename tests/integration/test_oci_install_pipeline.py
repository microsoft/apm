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

pytestmark = [pytest.mark.component, pytest.mark.promise("P-SPEC-oci-install-pipeline")]

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "oci" / "ngc-openfold3-nim"
DIGEST = "sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81"
NAME = "nvidia/skills/openfold3-nim"
NVIDIA_ROOT = "sha256:6f1bb875b77aea3fc878a7a3237497235c53657601375c0ef4bdcde69e843782"
SKILL_DIRS = (".agents/skills/openfold3-nim", ".claude/skills/openfold3-nim")


class FakeRegistry:
    """Loopback OCI distribution subset serving the NGC fixture by digest."""

    def __init__(self, *, tamper_layer: bool = False):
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
                m = re.match(rf"^/v2/{NAME}/(manifests|blobs|referrers)/(.+)$", path)
                if not m:
                    return self._send(404)
                kind, ref = m.groups()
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
                headers = {"Docker-Content-Digest": DIGEST if kind == "manifests" else ref}
                if kind == "manifests":
                    headers["Content-Type"] = "application/vnd.oci.image.manifest.v1+json"
                return self._send(200, store[ref], headers)

            do_HEAD = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def ref(self, tag: str = "0.1.0") -> str:
        return f"oci://127.0.0.1:{self.port}/{NAME}:{tag}@{DIGEST}"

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


def _withdraw(digest: str = DIGEST) -> None:
    """Publish a signed operator withdrawal record in the local status mirror."""
    home = get_apm_home()
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    spki = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    fp = "sha256:" + hashlib.sha256(spki).hexdigest()
    (home / "oci-trust" / "keys").mkdir(parents=True, exist_ok=True)
    (home / "oci-trust" / "keys" / fp.split(":")[1]).write_bytes(pem)
    now = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = json.dumps(
        {
            "subject": digest,
            "status": "withdrawn",
            "sequence": 3,
            "issued_at": now,
            "max_age": 3600,
            "authority": "operator",
        }
    ).encode()
    sig = key.sign(payload, ec.ECDSA(hashes.SHA256()))
    records = home / "status-records"
    records.mkdir(exist_ok=True)
    (records / f"{digest.split(':')[1]}.json").write_text(
        json.dumps(
            {
                "records": [
                    {
                        "payload": base64.b64encode(payload).decode(),
                        "signature": base64.b64encode(sig).decode(),
                        "authority": "operator",
                    }
                ]
            }
        )
    )
    config = home / "oci.yml"
    config.write_text(
        config.read_text() + f"status:\n  operator_keys: [{fp}]\n  records_dir: status-records\n"
    )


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
    assert not any("/manifests/0.1.0" in r for r in registry.requests)  # never by tag
    outcomes = json.loads((project / ".apm-local" / "oci-outcomes.json").read_text())
    assert outcomes[0]["outcome"] == "ok" and outcomes[0]["status"]["result"] == "unknown"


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

    result = _apm("install", "--frozen", "--target", "copilot,claude")

    assert result.exit_code == 0, result.output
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
        (project / ".apm-local" / "oci-receipts.jsonl").read_text().splitlines()[0]
    )
    assert (receipt["kind"], receipt["code"], receipt["digest"]) == (
        "override",
        "withdrawn",
        DIGEST,
    )
    assert receipt["why"] == "pilot: reproduce run 42"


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
