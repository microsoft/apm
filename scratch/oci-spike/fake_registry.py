#!/usr/bin/env python3
"""Throwaway local OCI registry (distribution-spec subset) + stdlib pusher. Scratch only.

serve: python3 fake_registry.py serve --root DIR --port N   (binds 127.0.0.1 only, no auth)
push:  python3 fake_registry.py push --cache CACHE --manifest sha256:... --to http://127.0.0.1:N/<name> [--tag T]
       Copies manifest + config + layers from a content-addressed cache BY DIGEST (blobs via
       POST/PUT monolithic upload, manifest via PUT). Does NOT copy cosign `sha256-<hex>.sig`
       tags: simulates `oras cp -r`, which follows referrers, not the cosign tag scheme.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import base64
import subprocess
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NAME = r"(?P<name>[a-z0-9]+(?:[._/-][a-z0-9]+)*)"
DIG = re.compile(r"^sha256:[0-9a-f]{64}$")


def make_handler(root: str, port: int = 0, require_token: bool = False, redirect_blobs_to: str | None = None):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _audit(self):
            sys.stderr.write(f"req {self.command} {self.path.split('?')[0][:90]} auth={'yes' if self.headers.get('Authorization') else 'no'}\n")

        def _need_token(self, head):
            if not require_token or self.path.startswith("/token") or self.path == "/v2/":
                return False
            if self.headers.get("Authorization") == "Bearer faketoken":
                return False
            self._send(401, b'{"errors":[{"code":"UNAUTHORIZED"}]}',
                       {"WWW-Authenticate": f'Bearer realm="http://127.0.0.1:{port}/token",service="fake-registry"'}, head)
            return True

        def log_message(self, fmt, *args):
            sys.stderr.write("registry: " + (fmt % args) + "\n")

        def _send(self, code, body=b"", headers=None, head=False):
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head and body:
                self.wfile.write(body)

        def _blob_path(self, d):
            return os.path.join(root, "blobs", d.split(":")[1])

        def _route(self, head=False):
            self._audit()
            p = self.path.split("?")[0]
            if p == "/token":
                return self._send(200, b'{"token":"faketoken"}', {"Content-Type": "application/json"}, head)
            if self._need_token(head):
                return
            if p == "/v2/":
                return self._send(200, b"{}", {"Content-Type": "application/json"}, head)
            m = re.match(rf"^/v2/{NAME}/manifests/(?P<ref>[^/]+)$", p)
            if m:
                ref = m.group("ref")
                d = ref if DIG.match(ref) else _read(os.path.join(root, "tags", m.group("name"), ref))
                if not d or not os.path.isfile(self._blob_path(d)):
                    return self._send(404, b'{"errors":[{"code":"MANIFEST_UNKNOWN"}]}', {}, head)
                body = open(self._blob_path(d), "rb").read()
                mt = json.loads(body).get("mediaType", "application/vnd.oci.image.manifest.v1+json")
                return self._send(200, body, {"Content-Type": mt, "Docker-Content-Digest": d}, head)
            m = re.match(rf"^/v2/{NAME}/blobs/(?P<d>sha256:[0-9a-f]{{64}})$", p)
            if m and redirect_blobs_to:
                return self._send(307, b"", {"Location": f"{redirect_blobs_to}/v2/{m.group('name')}/blobs/{m.group('d')}"}, head)
            if m:
                bp = self._blob_path(m.group("d"))
                if not os.path.isfile(bp):
                    return self._send(404, b'{"errors":[{"code":"BLOB_UNKNOWN"}]}', {}, head)
                return self._send(200, open(bp, "rb").read(), {"Docker-Content-Digest": m.group("d")}, head)
            m = re.match(rf"^/v2/{NAME}/referrers/(?P<d>sha256:[0-9a-f]{{64}})$", p)
            if m:
                q = dict(x.split("=", 1) for x in self.path.partition("?")[2].split("&") if "=" in x)
                want_at = urllib.parse.unquote(q["artifactType"]) if "artifactType" in q else None
                out = []
                for d in os.listdir(os.path.join(root, "manifests-of", m.group("name"))) if os.path.isdir(os.path.join(root, "manifests-of", m.group("name"))) else []:
                    man = json.loads(open(self._blob_path("sha256:" + d), "rb").read())
                    if (man.get("subject") or {}).get("digest") == m.group("d") and (want_at is None or man.get("artifactType") == want_at):
                        out.append({"mediaType": man["mediaType"], "digest": "sha256:" + d, "artifactType": man.get("artifactType")})
                body = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json", "manifests": out}).encode()
                return self._send(200, body, {"Content-Type": "application/vnd.oci.image.index.v1+json"}, head)
            m = re.match(rf"^/v2/{NAME}/tags/list$", p)
            if m:
                td = os.path.join(root, "tags", m.group("name"))
                tags = sorted(os.listdir(td)) if os.path.isdir(td) else []
                return self._send(200, json.dumps({"name": m.group("name"), "tags": tags}).encode(), {"Content-Type": "application/json"}, head)
            return self._send(404, b"", {}, head)

        def do_GET(self):
            self._route()

        def do_HEAD(self):
            self._route(head=True)

        def do_POST(self):
            m = re.match(rf"^/v2/{NAME}/blobs/uploads/$", self.path)
            if not m:
                return self._send(404)
            u = uuid.uuid4().hex
            return self._send(202, b"", {"Location": f"/v2/{m.group('name')}/blobs/uploads/{u}"})

        def do_PUT(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            p, _, q = self.path.partition("?")
            m = re.match(rf"^/v2/{NAME}/blobs/uploads/[0-9a-f]+$", p)
            if m:
                d = dict(x.split("=", 1) for x in q.split("&") if "=" in x).get("digest", "").replace("%3A", ":")
                if "sha256:" + hashlib.sha256(body).hexdigest() != d:
                    return self._send(400, b'{"errors":[{"code":"DIGEST_INVALID"}]}')
                _write(self._blob_path(d), body)
                return self._send(201, b"", {"Docker-Content-Digest": d, "Location": f"/v2/{m.group('name')}/blobs/{d}"})
            m = re.match(rf"^/v2/{NAME}/manifests/(?P<ref>[^/]+)$", p)
            if m:
                d = "sha256:" + hashlib.sha256(body).hexdigest()
                ref = m.group("ref")
                if DIG.match(ref) and ref != d:
                    return self._send(400, b'{"errors":[{"code":"DIGEST_INVALID"}]}')
                man = json.loads(body)
                for desc in [man.get("config")] + man.get("layers", []):
                    if desc and not os.path.isfile(self._blob_path(desc["digest"])):
                        return self._send(400, b'{"errors":[{"code":"MANIFEST_BLOB_UNKNOWN"}]}')
                _write(self._blob_path(d), body)
                _write(os.path.join(root, "manifests-of", m.group("name"), d.split(":")[1]), b"")
                if not DIG.match(ref):
                    _write(os.path.join(root, "tags", m.group("name"), ref), d.encode())
                return self._send(201, b"", {"Docker-Content-Digest": d})
            return self._send(404)

    return H


def _read(p):
    return open(p).read().strip() if os.path.isfile(p) else None


def _write(p, data):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)


def push(cache: str, manifest_digest: str, to: str, tag: str | None) -> int:
    blobs = os.path.join(cache, "blobs", "sha256")

    def blob(d):
        data = open(os.path.join(blobs, d.split(":")[1]), "rb").read()
        assert "sha256:" + hashlib.sha256(data).hexdigest() == d, f"cache corrupt for {d}"
        return data

    n = 0
    man_raw = blob(manifest_digest)
    man = json.loads(man_raw)
    base = to.rstrip("/")
    host, name = re.match(r"^(https?://[^/]+)/(.+)$", base).groups()
    for desc in [man["config"]] + man["layers"]:
        r = urllib.request.urlopen(urllib.request.Request(f"{host}/v2/{name}/blobs/uploads/", method="POST"))
        n += 1
        loc = r.headers["Location"]
        req = urllib.request.Request(f"{host}{loc}?digest={desc['digest']}", data=blob(desc["digest"]), method="PUT")
        req.add_header("Content-Type", "application/octet-stream")
        print(f"  PUT blob {desc['digest'][:19]}... -> {urllib.request.urlopen(req).status}")
        n += 1
    for ref in [manifest_digest] + ([tag] if tag else []):
        req = urllib.request.Request(f"{host}/v2/{name}/manifests/{ref}", data=man_raw, method="PUT")
        req.add_header("Content-Type", man["mediaType"])
        r = urllib.request.urlopen(req)
        n += 1
        print(f"  PUT manifest {ref[:19]} -> {r.status} {r.headers['Docker-Content-Digest'][:19]}...")
    print(f"  pushed {n} requests; cosign tag {manifest_digest.replace(':', '-')}.sig NOT copied")
    return 0


MANIFEST_MT = "application/vnd.oci.image.manifest.v1+json"
EMPTY_MT = "application/vnd.oci.empty.v1+json"
COSIGN_SIG_AT = "application/vnd.dev.cosign.artifact.sig.v1+json"
SIMPLESIGNING_MT = "application/vnd.dev.cosign.simplesigning.v1+json"


def _split(url):
    return re.match(r"^(https?://[^/]+)/(.+)$", url.rstrip("/")).groups()


def _put_blob(host, name, data):
    d = "sha256:" + hashlib.sha256(data).hexdigest()
    loc = urllib.request.urlopen(urllib.request.Request(f"{host}/v2/{name}/blobs/uploads/", method="POST")).headers["Location"]
    req = urllib.request.Request(f"{host}{loc}?digest={d}", data=data, method="PUT")
    req.add_header("Content-Type", "application/octet-stream")
    urllib.request.urlopen(req)
    return d


def _put_manifest(host, name, ref, raw, mt):
    req = urllib.request.Request(f"{host}/v2/{name}/manifests/{ref}", data=raw, method="PUT")
    req.add_header("Content-Type", mt)
    return urllib.request.urlopen(req).headers["Docker-Content-Digest"]


def _get(url, accept=None):
    req = urllib.request.Request(url)
    if accept:
        req.add_header("Accept", accept)
    return urllib.request.urlopen(req).read()


def sign(to, subject, key, docker_ref, artifact_type, openssl):
    """Push a cosign-style signature as an OCI 1.1 referrer (subject = the signed manifest)."""
    host, name = _split(to)
    subj_raw = _get(f"{host}/v2/{name}/manifests/{subject}", MANIFEST_MT)
    payload = json.dumps({"critical": {"identity": {"docker-reference": docker_ref},
                                       "image": {"docker-manifest-digest": subject},
                                       "type": "cosign container image signature"}, "optional": None},
                         separators=(",", ":")).encode()
    sig = subprocess.run([openssl, "dgst", "-sha256", "-sign", key], input=payload, capture_output=True, check=True).stdout
    cfg_d = _put_blob(host, name, b"{}")
    pay_d = _put_blob(host, name, payload)
    man = {"schemaVersion": 2, "mediaType": MANIFEST_MT, "artifactType": artifact_type,
           "config": {"mediaType": EMPTY_MT, "digest": cfg_d, "size": 2},
           "layers": [{"mediaType": SIMPLESIGNING_MT, "digest": pay_d, "size": len(payload),
                       "annotations": {"dev.cosignproject.cosign/signature": base64.b64encode(sig).decode()}}],
           "subject": {"mediaType": MANIFEST_MT, "digest": subject, "size": len(subj_raw)}}
    raw = json.dumps(man, separators=(",", ":")).encode()
    d = _put_manifest(host, name, "sha256:" + hashlib.sha256(raw).hexdigest(), raw, MANIFEST_MT)
    print(f"  referrer {d[:19]}... artifactType={artifact_type} subject={subject[:19]}... key={os.path.basename(key)}")
    return 0


def _copy_one(src, dst, digest, tag=None):
    sh, sn = _split(src)
    dh, dn = _split(dst)
    raw = _get(f"{sh}/v2/{sn}/manifests/{digest}", MANIFEST_MT)
    assert "sha256:" + hashlib.sha256(raw).hexdigest() == digest
    man = json.loads(raw)
    for desc in [man["config"]] + man.get("layers", []):
        data = _get(f"{sh}/v2/{sn}/blobs/{desc['digest']}")
        assert "sha256:" + hashlib.sha256(data).hexdigest() == desc["digest"]
        _put_blob(dh, dn, data)
    for ref in [digest] + ([tag] if tag else []):
        _put_manifest(dh, dn, ref, raw, man["mediaType"])
    return man


def copy(src, dst, digest, tag, referrers):
    """Copy by digest. --referrers follows the OCI referrers API (like `oras cp -r`)."""
    _copy_one(src, dst, digest, tag)
    n = 0
    if referrers:
        sh, sn = _split(src)
        idx = json.loads(_get(f"{sh}/v2/{sn}/referrers/{digest}", "application/vnd.oci.image.index.v1+json"))
        for r in idx.get("manifests", []):
            _copy_one(src, dst, r["digest"])
            n += 1
    print(f"  copied {digest[:19]}... {src} -> {dst} referrers_copied={n} ({'-r' if referrers else 'no -r'})")
    return 0


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("serve")
    s.add_argument("--root", required=True)
    s.add_argument("--port", type=int, required=True)
    s.add_argument("--require-token", action="store_true", help="GET/HEAD need Bearer faketoken (realm /token)")
    s.add_argument("--redirect-blobs-to", help="307 every blob GET to <base>/v2/<name>/blobs/<digest>")
    p = sp.add_parser("push")
    p.add_argument("--cache", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--tag")
    g = sp.add_parser("sign")
    g.add_argument("--to", required=True)
    g.add_argument("--subject", required=True)
    g.add_argument("--key", required=True)
    g.add_argument("--docker-ref", required=True)
    g.add_argument("--artifact-type", default=COSIGN_SIG_AT)
    g.add_argument("--openssl", default="/usr/bin/openssl")
    c = sp.add_parser("copy")
    c.add_argument("--from", dest="src", required=True)
    c.add_argument("--to", required=True)
    c.add_argument("--digest", required=True)
    c.add_argument("--tag")
    c.add_argument("--referrers", action="store_true")
    a = ap.parse_args()
    if a.cmd == "sign":
        sys.exit(sign(a.to, a.subject, a.key, a.docker_ref, a.artifact_type, a.openssl))
    if a.cmd == "copy":
        sys.exit(copy(a.src, a.to, a.digest, a.tag, a.referrers))
    if a.cmd == "serve":
        srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(a.root, a.port, a.require_token, a.redirect_blobs_to))
        print(f"registry listening on 127.0.0.1:{a.port}", flush=True)
        srv.serve_forever()
    else:
        sys.exit(push(a.cache, a.manifest, a.to, a.tag))


if __name__ == "__main__":
    main()
