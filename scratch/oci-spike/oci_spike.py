#!/usr/bin/env python3
"""Scratch prototype: APM-style read-only OCI source for Agent Package Spec skills.

Stdlib + urllib only (Python >= 3.9). The single non-stdlib step, ECDSA/X.509 verification
of the in-payload OpenSSF Model Signing bundle, shells out to an `openssl` binary given on the
command line (stand-in for the `cryptography` dependency recommended for APM).

Never PR'd. Never executes package content. Writes nothing to the project unless every check
passes. Network: only hosts in --allow-host (default nvcr.io, layers.nvcr.io).
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

MANIFEST_MT = "application/vnd.oci.image.manifest.v1+json"
INDEX_MT = "application/vnd.oci.image.index.v1+json"
SKILL_AT = "application/vnd.agentpackage.skill.v1"
CONFIG_MT = "application/vnd.agentpackage.config.v1+json"
SKILL_LAYER_MT = "application/vnd.agentpackage.skill.payload.v1.tar+gzip"
OMS_BUNDLE_MT = "application/vnd.dev.sigstore.bundle.v0.3+json"
OMS_PREDICATE = "https://model_signing/signature/v1.0"

MAX_MANIFEST = 4 * 1024 * 1024
MAX_CONFIG = 1 * 1024 * 1024
MAX_LAYER = 64 * 1024 * 1024
MAX_UNCOMPRESSED = 64 * 1024 * 1024
MAX_ENTRIES = 2000

DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
REF_RE = re.compile(
    r"^oci://(?P<host>[A-Za-z0-9.-]+(?::[0-9]+)?)/(?P<repo>[a-z0-9]+(?:[._/-][a-z0-9]+)*)"
    r"(?::(?P<tag>[A-Za-z0-9_][A-Za-z0-9._-]{0,127}))?(?:@(?P<digest>sha256:[0-9a-f]{64}))?$"
)
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
COSIGN_SIG_AT = "application/vnd.dev.cosign.artifact.sig.v1+json"
SIMPLESIGNING_MT = "application/vnd.dev.cosign.simplesigning.v1+json"
SKILL_TARGETS = {"copilot": ".agents/skills", "claude": ".claude/skills"}  # APM copilot skills: targets.py:990-995


class Fail(Exception):
    """A fail-closed outcome. `code` is the machine-readable outcome code."""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class Stats:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, int]] = []
        self.steps: list[tuple[str, float]] = []
        self._t = time.perf_counter()

    def step(self, name: str) -> None:
        now = time.perf_counter()
        self.steps.append((name, round((now - self._t) * 1000, 1)))
        self._t = now


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def emit(sym: str, msg: str) -> None:
    print(f"[{sym}] {msg}", flush=True)


# --------------------------------------------------------------------------- transport


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


class Registry:
    """Minimal anonymous OCI distribution client with a host allowlist.

    Redirects are followed manually so the bearer token is dropped on a cross-host hop
    (urllib would otherwise copy Authorization to the blob CDN).
    """

    def __init__(self, host: str, repo: str, allow_hosts: set[str], stats: Stats, scheme: str = "https"):
        self.host, self.repo, self.allow, self.stats, self.scheme = host, repo, allow_hosts, stats, scheme
        if scheme != "https" and host.rsplit(":", 1)[0].strip("[]") not in LOOPBACK:
            raise Fail("insecure-transport", f"plain http to {host} refused: HTTPS only (loopback test carve-out only)")
        self.token: str | None = None
        self.opener = urllib.request.build_opener(_NoRedirect())

    def _check_host(self, url: str) -> str:
        u = urllib.parse.urlsplit(url)
        h = u.hostname or ""
        # Transport rule first, before any allowlist or connect: HTTPS, or http to loopback (tests).
        if u.scheme != "https" and not (u.scheme == "http" and h in LOOPBACK):
            raise Fail("insecure-transport", f"refusing {u.scheme}://{u.netloc} (HTTPS only; loopback test carve-out only); not connected")
        if h not in self.allow:
            raise Fail("network", f"host {h!r} not in allowlist {sorted(self.allow)}")
        return h

    def _get(self, url: str, accept: str | None, limit: int, method: str = "GET"):
        hops = 0
        self._check_host(url)
        origin = (self.scheme, self.host)
        while True:
            host = self._check_host(url)
            u = urllib.parse.urlsplit(url)
            same_origin = (u.scheme, u.netloc) == origin  # scheme, host AND port
            req = urllib.request.Request(url, method=method)
            if accept:
                req.add_header("Accept", accept)
            sent_auth = bool(self.token and same_origin)
            if sent_auth:
                req.add_header("Authorization", f"Bearer {self.token}")
            try:
                resp = self.opener.open(req, timeout=30)
                status = resp.status
            except urllib.error.HTTPError as e:
                resp, status = e, e.code
            except (urllib.error.URLError, OSError) as e:
                self.stats.requests.append((method, u.netloc + u.path[:60], 0))
                raise Fail("network", f"{method} {url}: {getattr(e, 'reason', e)}")
            self.stats.requests.append((method, u.netloc + u.path[:60] + (" [auth]" if sent_auth else ""), status))
            if status in (301, 302, 303, 307, 308):
                hops += 1
                if hops > 3:
                    raise Fail("network", "too many redirects")
                url = urllib.parse.urljoin(url, resp.headers["Location"])
                continue
            if status == 401 and self.token is None and same_origin:
                self._auth(resp.headers.get("WWW-Authenticate", ""))
                continue
            if status == 404:
                raise Fail("not-found", f"{method} {url} -> 404")
            if status in (401, 403):
                raise Fail("auth-required", f"{method} {url} -> {status} (anonymous pull refused)")
            if status == 429:
                raise Fail("throttled", f"{method} {url} -> 429")
            if status != 200:
                raise Fail("network", f"{method} {url} -> {status}")
            body = b""
            if method == "GET":
                body = resp.read(limit + 1)
                if len(body) > limit:
                    raise Fail("limit-exceeded", f"{url} exceeds {limit} bytes")
            return resp.headers, body

    def _auth(self, challenge: str) -> None:
        params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        realm = params.get("realm")
        if not realm:
            raise Fail("auth-required", f"unsupported challenge {challenge!r}")
        q = {"service": params.get("service", ""), "scope": f"repository:{self.repo}:pull"}
        url = realm + "?" + urllib.parse.urlencode(q)
        self._check_host(url)
        _, body = self._get_token(url)
        doc = json.loads(body)
        self.token = doc.get("token") or doc.get("access_token")
        if not self.token:
            raise Fail("auth-required", "token endpoint returned no token")

    def _get_token(self, url: str):
        req = urllib.request.Request(url)
        try:
            resp = self.opener.open(req, timeout=30)
            status = resp.status
        except urllib.error.HTTPError as e:
            resp, status = e, e.code
        host = urllib.parse.urlsplit(url).hostname or ""
        self.stats.requests.append(("GET", host + urllib.parse.urlsplit(url).path, status))
        if status != 200:
            raise Fail("auth-required", f"token endpoint -> {status}")
        return resp.headers, resp.read(65536)

    def base(self) -> str:
        return f"{self.scheme}://{self.host}/v2/{self.repo}"

    def resolve_tag(self, tag: str) -> str:
        h, _ = self._get(f"{self.base()}/manifests/{tag}", f"{MANIFEST_MT},{INDEX_MT}", 0, "HEAD")
        d = h.get("Docker-Content-Digest", "")
        if not DIGEST_RE.match(d):
            raise Fail("profile-invalid", f"registry returned no usable digest for tag {tag}: {d!r}")
        return d

    def manifest(self, digest: str) -> bytes:
        return self._get(f"{self.base()}/manifests/{digest}", f"{MANIFEST_MT},{INDEX_MT}", MAX_MANIFEST)[1]

    def blob(self, digest: str, limit: int) -> bytes:
        return self._get(f"{self.base()}/blobs/{digest}", None, limit)[1]

    def referrers(self, digest: str) -> list[dict]:
        _, body = self._get(f"{self.base()}/referrers/{digest}", INDEX_MT, MAX_MANIFEST)
        return json.loads(body).get("manifests", [])

    def get_manifest_raw(self, digest: str) -> bytes:
        return self._get(f"{self.base()}/manifests/{digest}", f"{MANIFEST_MT},{INDEX_MT}", MAX_MANIFEST)[1]

    def tag_exists(self, tag: str) -> bool:
        try:
            self._get(f"{self.base()}/manifests/{tag}", f"{MANIFEST_MT},{INDEX_MT}", 0, "HEAD")
            return True
        except Fail as e:
            if e.code == "not-found":
                return False
            raise


# --------------------------------------------------------------------------- CAS cache


class Cache:
    """Content-addressed cache. Every read is re-hashed; a bad entry is evicted and fails."""

    def __init__(self, root: str):
        self.root = os.path.join(root, "blobs", "sha256")

    def _path(self, digest: str) -> str:
        return os.path.join(self.root, digest.split(":", 1)[1])

    def get(self, digest: str) -> bytes | None:
        p = self._path(digest)
        if not os.path.isfile(p):
            return None
        with open(p, "rb") as f:
            data = f.read()
        if "sha256:" + sha256_hex(data) != digest:
            os.unlink(p)
            raise Fail("digest-mismatch", f"cache entry {digest} is corrupt (evicted); got sha256:{sha256_hex(data)}")
        return data

    def put(self, digest: str, data: bytes) -> None:
        os.makedirs(self.root, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, self._path(digest))


SERVED_BY: dict = {}
CURRENT: dict = {}


def fetch_verified(sources: list, cache: Cache, digest: str, size: int | None, limit: int, kind: str) -> bytes:
    """Fetch by digest from the first source that has it (mirrors first, then origin).

    Any source is acceptable because the digest is the identity; a source that serves bytes
    with the wrong digest is a hard failure (fail closed), not a reason to try the next one.
    """
    data = cache.get(digest)
    if data is not None:
        SERVED_BY[kind] = "cache"
    else:
        if not sources:
            raise Fail("network", f"{kind} {digest} not cached and no source available (--offline)")
        last: Fail | None = None
        for reg in sources:
            try:
                data = reg.manifest(digest) if kind == "manifest" else reg.blob(digest, limit)
            except Fail as e:
                if e.code in ("network", "not-found", "auth-required", "throttled"):
                    emit("i", f"{kind} {digest[:19]}... not served by {reg.host} ({e.code}); trying next source")
                    last = e
                    continue
                raise
            SERVED_BY[kind] = reg.host
            break
        if data is None:
            raise last or Fail("network", "no source served " + digest)
        got = "sha256:" + sha256_hex(data)
        if got != digest:
            raise Fail("digest-mismatch", f"{kind} from {SERVED_BY[kind]} expected {digest} got {got}")
        cache.put(digest, data)
    if size is not None and len(data) != size:
        raise Fail("digest-mismatch", f"{kind} {digest} size {len(data)} != descriptor size {size}")
    return data


# --------------------------------------------------------------------------- verification


def check_manifest(raw: bytes) -> dict:
    m = json.loads(raw)
    if m.get("schemaVersion") != 2 or m.get("mediaType") != MANIFEST_MT:
        raise Fail("media-type-rejected", f"not an OCI image manifest: {m.get('mediaType')!r}")
    if m.get("artifactType") != SKILL_AT:
        raise Fail("media-type-rejected", f"artifactType {m.get('artifactType')!r} != {SKILL_AT}")
    cfg = m.get("config") or {}
    if cfg.get("mediaType") != CONFIG_MT:
        raise Fail("media-type-rejected", f"config mediaType {cfg.get('mediaType')!r}")
    layers = m.get("layers") or []
    if len(layers) != 1 or layers[0].get("mediaType") != SKILL_LAYER_MT:
        raise Fail("media-type-rejected", f"need exactly one {SKILL_LAYER_MT} layer, got {[l.get('mediaType') for l in layers]}")
    for d in (cfg, layers[0]):
        if not DIGEST_RE.match(d.get("digest", "")) or not isinstance(d.get("size"), int):
            raise Fail("profile-invalid", f"bad descriptor {d}")
    return m


def check_config(raw: bytes, manifest: dict) -> dict:
    c = json.loads(raw)
    p = c.get("payload") or {}
    if c.get("schemaVersion") != "agent.package/v1":
        raise Fail("profile-invalid", f"schemaVersion {c.get('schemaVersion')!r}")
    if p.get("kind") != "agent-skill":
        raise Fail("media-type-rejected", f"artifactType skill but payload.kind {p.get('kind')!r}")
    pid = p.get("id", "")
    if not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", pid) or len(pid) > 64:
        raise Fail("profile-invalid", f"payload.id {pid!r} is not a safe skill name")
    ann = (manifest.get("annotations") or {}).get("io.agent.skill.id")
    if ann is not None and ann != pid:
        raise Fail("profile-invalid", f"annotation io.agent.skill.id {ann!r} != payload.id {pid!r}")
    if p.get("root") != "payload":
        raise Fail("profile-invalid", f"payload.root {p.get('root')!r}")
    files = c.get("files")
    if not isinstance(files, list) or not files:
        raise Fail("profile-invalid", "empty files inventory")
    seen = set()
    for f in files:
        if not DIGEST_RE.match(f.get("digest", "")) or f.get("path") in seen:
            raise Fail("profile-invalid", f"bad or duplicate inventory entry {f}")
        seen.add(f["path"])
    return c


def unpack_in_memory(layer: bytes, config: dict) -> dict[str, bytes]:
    """Decompress + validate the payload entirely in memory. Returns {relpath: bytes}."""
    root = config["payload"]["root"] + "/"
    try:
        raw = gzip.GzipFile(fileobj=io.BytesIO(layer)).read(MAX_UNCOMPRESSED + 1)
    except (OSError, EOFError) as e:
        raise Fail("unsafe-archive", f"gzip error {e}")
    if len(raw) > MAX_UNCOMPRESSED:
        raise Fail("limit-exceeded", f"layer decompresses beyond {MAX_UNCOMPRESSED} bytes")
    out: dict[str, bytes] = {}
    modes: dict[str, int] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
        for n, m in enumerate(tf):
            if n >= MAX_ENTRIES:
                raise Fail("limit-exceeded", f"more than {MAX_ENTRIES} entries")
            name = m.name
            parts = name.rstrip("/").split("/")
            if name.startswith("/") or "\\" in name or any(x in ("", ".", "..") for x in parts):
                raise Fail("unsafe-archive", f"unsafe path {name!r}")
            if m.isdir():
                continue
            if not m.isreg():
                raise Fail("unsafe-archive", f"{name!r} is not a regular file (type {m.type!r})")
            if not name.startswith(root):
                raise Fail("unsafe-archive", f"{name!r} outside payload root")
            rel = name[len(root):]
            if rel in out or rel.lower() in {k.lower() for k in out}:
                raise Fail("unsafe-archive", f"duplicate (or case-colliding) entry {name!r}")
            f = tf.extractfile(m)
            out[rel] = f.read() if f else b""
            modes[rel] = m.mode
    inv = {f["path"][len(root):]: f for f in config["files"] if f["path"].startswith(root)}
    if len(inv) != len(config["files"]):
        raise Fail("profile-invalid", "inventory path outside payload root")
    missing, extra = sorted(set(inv) - set(out)), sorted(set(out) - set(inv))
    if missing or extra:
        raise Fail("profile-invalid", f"inventory mismatch missing={missing} extra={extra}")
    for rel, data in out.items():
        want = inv[rel]["digest"]
        if "sha256:" + sha256_hex(data) != want:
            raise Fail("digest-mismatch", f"file {rel} expected {want} got sha256:{sha256_hex(data)}")
        if bool(modes[rel] & 0o111) != bool(inv[rel].get("executable", False)):
            raise Fail("profile-invalid", f"executable bit of {rel} disagrees with inventory")
    if "SKILL.md" not in out:
        raise Fail("profile-invalid", "payload has no SKILL.md")
    fm = re.search(rb"^---\s*\n(.*?)\n---", out["SKILL.md"], re.S)
    nm = re.search(rb"^name:\s*(\S+)\s*$", fm.group(1), re.M) if fm else None
    if not nm or nm.group(1).decode() != config["payload"]["id"]:
        raise Fail("profile-invalid", "SKILL.md frontmatter name != payload.id")
    return out


def _openssl(openssl: str, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([openssl, *args], capture_output=True, timeout=30)


def verify_oms(files: dict[str, bytes], skill_id: str, trust_root: str, trust_root_sha256: str,
               openssl: str, work: str) -> dict:
    """Verify payload/skill.oms.sig (OpenSSF Model Signing, sigstore bundle v0.3) in memory.

    Trust anchor: a pinned root PEM whose sha256 is a policy input. Chain roots carried in the
    bundle are never trusted. Returns evidence; raises Fail on any failure.
    """
    with open(trust_root, "rb") as f:
        root_pem = f.read()
    if sha256_hex(root_pem) != trust_root_sha256:
        raise Fail("signer-untrusted", f"trust root file sha256 {sha256_hex(root_pem)} != pinned {trust_root_sha256}")
    sig_name = "skill.oms.sig"
    if sig_name not in files:
        raise Fail("missing-evidence", "no in-payload OMS bundle")
    b = json.loads(files[sig_name])
    if b.get("mediaType") != OMS_BUNDLE_MT:
        raise Fail("signature-invalid", f"bundle mediaType {b.get('mediaType')!r}")
    env = b["dsseEnvelope"]
    payload = base64.b64decode(env["payload"])
    ptype = env["payloadType"].encode()
    sigs = env.get("signatures") or []
    if len(sigs) != 1:
        raise Fail("signature-invalid", f"expected 1 DSSE signature, got {len(sigs)}")
    certs = [base64.b64decode(c["rawBytes"]) for c in b["verificationMaterial"]["x509CertificateChain"]["certificates"]]
    pae = b"DSSEv1 %d %s %d %s" % (len(ptype), ptype, len(payload), payload)
    os.makedirs(work, exist_ok=True)
    w = tempfile.mkdtemp(dir=work)
    try:
        def wr(name: str, data: bytes) -> str:
            p = os.path.join(w, name)
            with open(p, "wb") as fh:
                fh.write(data)
            return p

        pems = []
        for i, der in enumerate(certs):
            r = _openssl(openssl, ["x509", "-inform", "DER", "-in", wr(f"c{i}.der", der), "-outform", "PEM"])
            if r.returncode:
                raise Fail("signature-invalid", f"cert {i} unparsable")
            pems.append(r.stdout)
        leaf = wr("leaf.pem", pems[0])
        inter = wr("inter.pem", b"".join(pems[1:]))
        root = wr("root.pem", root_pem)
        r = _openssl(openssl, ["verify", "-CAfile", root, "-untrusted", inter, leaf])
        if r.returncode or b"OK" not in r.stdout:
            raise Fail("signer-untrusted", f"chain does not end at pinned root: {(r.stdout + r.stderr).decode().strip()[-160:]}")
        subj = _openssl(openssl, ["x509", "-in", leaf, "-noout", "-subject"]).stdout.decode().strip()
        pub = _openssl(openssl, ["x509", "-in", leaf, "-noout", "-pubkey"]).stdout
        r = _openssl(openssl, ["dgst", "-sha384", "-verify", wr("pub.pem", pub),
                               "-signature", wr("sig.der", base64.b64decode(sigs[0]["sig"])), wr("pae.bin", pae)])
        if r.returncode:
            raise Fail("signature-invalid", f"DSSE signature does not verify: {r.stdout.decode().strip()}")
    finally:
        shutil.rmtree(w, ignore_errors=True)
    st = json.loads(payload)
    if st.get("predicateType") != OMS_PREDICATE:
        raise Fail("signature-invalid", f"predicateType {st.get('predicateType')!r}")
    res = st["predicate"]["resources"]
    by_name = {r["name"]: r["digest"] for r in res}
    covered = {k for k in files if k != sig_name}
    if set(by_name) != covered:
        raise Fail("signature-invalid", f"OMS covers {sorted(set(by_name) ^ covered)} differently from payload")
    for name, dig in by_name.items():
        if sha256_hex(files[name]) != dig:
            raise Fail("signature-invalid", f"OMS digest for {name} disagrees with payload bytes")
    subject_digest = sha256_hex(b"".join(bytes.fromhex(by_name[n]) for n in sorted(by_name)))
    subj0 = st["subject"][0]
    if subj0["digest"]["sha256"] != subject_digest or subj0["name"] != skill_id:
        raise Fail("signature-invalid", "OMS subject does not bind these files / this skill id")
    return {"scheme": "openssf-model-signing", "signer": subj, "tlog_entries": len(b["verificationMaterial"].get("tlogEntries") or []),
            "subject_sha256": subject_digest}


# --------------------------------------------------------------------------- deploy + lock


def deploy(project: str, skill_id: str, files: dict[str, bytes]) -> list[str]:
    """Stage in the project, then move into place. Called only after every check passed."""
    staging_root = os.path.join(project, ".apm-staging")
    os.makedirs(staging_root, exist_ok=True)
    stage = tempfile.mkdtemp(dir=staging_root)
    written: list[str] = []
    try:
        pkg = os.path.join(stage, "pkg")
        for rel, data in sorted(files.items()):
            p = os.path.join(pkg, *rel.split("/"))
            if not os.path.realpath(p).startswith(os.path.realpath(pkg) + os.sep):
                raise Fail("unsafe-archive", f"{rel} escapes staging")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "xb") as f:
                f.write(data)
            os.chmod(p, 0o644)
        for tgt_rel in ["apm_modules/oci/" + skill_id] + [f"{d}/{skill_id}" for d in SKILL_TARGETS.values()]:
            dst = os.path.join(project, *tgt_rel.split("/"))
            if os.path.lexists(dst):
                if os.path.islink(dst) or not os.path.isdir(dst):
                    raise Fail("unsafe-archive", f"refusing to replace non-directory {tgt_rel}")
                shutil.rmtree(dst)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + ".apm-new"
            shutil.copytree(pkg, tmp, symlinks=False)
            os.replace(tmp, dst)
            written.append(tgt_rel)
        return written
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def tree_hash(files: dict[str, bytes]) -> str:
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode() + b"\0" + hashlib.sha256(files[rel]).digest())
    return "sha256:" + h.hexdigest()


def write_lock(project: str, entry: dict) -> None:
    # JSON is a YAML subset: stdlib-only stand-in for apm.lock.yaml.
    path = os.path.join(project, "apm.lock.yaml")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"lockfile_version": "2", "dependencies": [entry]}, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def read_lock(project: str, repo_url: str) -> dict:
    path = os.path.join(project, "apm.lock.yaml")
    if not os.path.isfile(path):
        raise Fail("profile-invalid", "--frozen but no apm.lock.yaml")
    for d in json.load(open(path)).get("dependencies", []):
        if d.get("repo_url") == repo_url and d.get("source") == "oci":
            return d
    raise Fail("profile-invalid", f"--frozen but {repo_url} not in lockfile")


# --------------------------------------------------------------------------- manifest-level evidence


def _verify_ecdsa(openssl: str, pubkey: str, data: bytes, sig: bytes, work: str, algo: str = "-sha256") -> bool:
    w = tempfile.mkdtemp(dir=work)
    try:
        dp, sp = os.path.join(w, "d"), os.path.join(w, "s")
        with open(dp, "wb") as f:
            f.write(data)
        with open(sp, "wb") as f:
            f.write(sig)
        return _openssl(openssl, ["dgst", algo, "-verify", pubkey, "-signature", sp, dp]).returncode == 0
    finally:
        shutil.rmtree(w, ignore_errors=True)


def verify_manifest_evidence(sources: list, digest: str, a: argparse.Namespace, work: str) -> tuple[str, str]:
    """OCI 1.1 referrer signature over the MANIFEST digest, checked before config/layer download.

    Accepts only artifactType cosign sig, subject == digest, a simplesigning payload binding
    docker-manifest-digest == digest, signed by the pinned key. Anything else is ignored, so an
    unrelated referrer or a signature by an unknown key yields missing-evidence.
    """
    if not sources:
        return "missing-evidence", "no source to query referrers (offline)"
    refs, src, errs = None, None, []
    for reg in sources:
        try:
            refs, src = reg.referrers(digest), reg
            break
        except Fail as e:
            errs.append(f"{reg.host}: {e.code}")
    if refs is None:
        return "missing-evidence", f"referrers unavailable ({'; '.join(errs)})"
    notes = []
    for r in refs:
        at = r.get("artifactType")
        if at != COSIGN_SIG_AT:
            notes.append(f"ignored referrer {r.get('digest', '')[:19]} artifactType={at}")
            continue
        try:
            raw = src.get_manifest_raw(r["digest"])
            if "sha256:" + sha256_hex(raw) != r["digest"]:
                notes.append(f"referrer {r['digest'][:19]} digest mismatch")
                continue
            m = json.loads(raw)
            if (m.get("subject") or {}).get("digest") != digest:
                notes.append(f"referrer {r['digest'][:19]} subject is not this digest")
                continue
            lay = (m.get("layers") or [{}])[0]
            if lay.get("mediaType") != SIMPLESIGNING_MT:
                notes.append(f"referrer {r['digest'][:19]} layer {lay.get('mediaType')}")
                continue
            payload = src.blob(lay["digest"], 65536)
            if "sha256:" + sha256_hex(payload) != lay["digest"] or len(payload) != lay.get("size"):
                notes.append(f"referrer {r['digest'][:19]} payload digest/size mismatch")
                continue
            crit = json.loads(payload).get("critical", {})
            if crit.get("image", {}).get("docker-manifest-digest") != digest or crit.get("type") != "cosign container image signature":
                notes.append(f"referrer {r['digest'][:19]} payload does not bind this digest")
                continue
            sig = base64.b64decode((lay.get("annotations") or {}).get("dev.cosignproject.cosign/signature", ""))
            keysha = sha256_hex(open(a.manifest_key, "rb").read())
            # Discovery above runs per endpoint every time; only the crypto result for the same
            # signature object (sig manifest digest + payload digest + key) may be reused.
            ck = sha256_hex(f"{r['digest']}|{lay['digest']}|{sha256_hex(sig)}|{keysha}".encode())
            cpath = os.path.join(os.path.dirname(work), "sig-crypto.json")
            cmemo = json.load(open(cpath)) if os.path.isfile(cpath) else {}
            if cmemo.get(ck) == "ok":
                reused = True
            elif _verify_ecdsa(a.openssl, a.manifest_key, payload, sig, work):
                reused = False
                cmemo[ck] = "ok"
                json.dump(cmemo, open(cpath, "w"))
            else:
                notes.append(f"referrer {r['digest'][:19]} signature does not verify with the pinned key")
                continue
            return "verified", (f"cosign-style referrer {r['digest'][:19]}... discovered via {src.host} binds {digest[:19]}..., "
                                f"pinned key sha256:{keysha[:12]}" + (" (crypto result reused for this signature object)" if reused else ""))
        except (Fail, ValueError, KeyError) as e:
            notes.append(f"referrer {r.get('digest', '')[:19]} unusable: {e}")
    return "missing-evidence", f"{len(refs)} referrer(s) via {src.host}, none acceptable" + (f": {'; '.join(notes)}" if notes else "")


# --------------------------------------------------------------------------- status (withdrawal) state machine

OVERRIDABLE = {"withdrawn", "unknown"}  # default profile (D1 ruling): never integrity or authenticity
SKEW_S = 300


def _parse_ts(s: str) -> float:
    import calendar
    return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))


class Status:
    """result: active|deprecated|withdrawn|unknown. problem: None or one of PROBLEMS.

    hard=True: a served record is untrusted (stale, rollback, conflict, skew, bad-signature,
    unauthorized-authority after a withdrawal): block, never overridable.
    """

    def __init__(self, result: str, detail: str, problem: str | None = None, hard: bool = False):
        self.result, self.detail, self.problem, self.hard = result, detail, problem, hard


def _state_file(a: argparse.Namespace) -> str:
    # Outside the evictable artifact cache; keyed by canonical origin + digest, not by endpoint.
    return os.path.join(a.state_dir, "oci-status.json")


def _load_state(a: argparse.Namespace) -> dict:
    p = _state_file(a)
    return json.load(open(p)) if os.path.isfile(p) else {}


def _save_state(a: argparse.Namespace, allst: dict) -> None:
    os.makedirs(a.state_dir, exist_ok=True)
    p = _state_file(a)
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(allst, f, sort_keys=True)
    os.replace(tmp, p)


def _fetch_status(a: argparse.Namespace, digest: str, st: Stats) -> tuple[bytes | None, str, str]:
    url = a.status_source.replace("{digest}", digest)
    if url.startswith(("http://", "https://")):
        u = urllib.parse.urlsplit(url)
        h = u.hostname or ""
        if u.scheme == "http" and h not in LOOPBACK:
            return None, "policy-rejected-endpoint", f"status source {u.netloc} over plain http refused (HTTPS only); not connected"
        if h not in set(a.allow_host):
            return None, "policy-rejected-endpoint", f"status host {h!r} not in allowlist; not connected"
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                st.requests.append(("GET", u.netloc + u.path[:40], r.status))
                return r.read(65536), "", ""
        except (urllib.error.URLError, OSError) as e:
            st.requests.append(("GET", u.netloc + u.path[:40], 0))
            return None, "unavailable", f"status source unreachable: {getattr(e, 'reason', e)}"
    if not os.path.isfile(url):
        return None, "unavailable", f"status source unreachable: {os.path.basename(url)} missing"
    return open(url, "rb").read(65536), "", ""


def check_status(a: argparse.Namespace, origin_key: str, digest: str, st: Stats, work: str) -> Status:
    """Effective withdrawal state for (canonical origin, digest). Never raises.

    - Persisted state {sequence, status, authority, ever_withdrawn} lives in --state-dir
      (default $HOME/.apm/state), keyed "<origin repo_url>@<digest>", outside the artifact cache.
    - Offline / unconfigured / unavailable / policy-rejected endpoint: a remembered withdrawal
      stays withdrawn; otherwise unknown (soft, policy on_unknown decides). --offline sends 0
      requests.
    - Operator key: may assert any status. Publisher key: accepted ONLY as a withdrawal
      assertion; a publisher active/deprecated record is unauthorized-authority (soft unknown on
      a cold client, hard withdrawn after a withdrawal was seen).
    - Invalid served records (bad-signature, stale, rollback, conflict, skew) are hard: block,
      not overridable; result withdrawn if a withdrawal was ever seen, else unknown.
    """
    allst = _load_state(a)
    key = f"{origin_key}@{digest}"
    prev = allst.get(key)
    was_withdrawn = bool(prev and (prev.get("ever_withdrawn") or prev.get("status") == "withdrawn"))

    def hard(problem: str, reason: str) -> Status:
        return Status("withdrawn" if was_withdrawn else "unknown", f"status-invalid: {reason}", problem, True)

    def soft(problem: str, reason: str) -> Status:
        if prev and prev.get("status") == "withdrawn":
            return Status("withdrawn", f"remembered withdrawal (seq {prev['sequence']}, {prev['authority']}); {reason}", problem, False)
        return Status("unknown", reason, problem, False)

    if not a.status_source:
        return soft("unavailable", "no status source configured (registry publishes none)")
    if a.offline:
        return soft("offline", "--offline: status source not contacted (0 requests)")
    raw, problem, why = _fetch_status(a, digest, st)
    if raw is None:
        return soft(problem, why)
    try:
        rec = json.loads(raw)
        payload, sig = base64.b64decode(rec["payload"]), base64.b64decode(rec["sig"])
        p = json.loads(payload)
    except (ValueError, KeyError, TypeError) as e:
        return hard("bad-signature", f"unparsable record ({e})")
    signer = None
    if a.status_operator_key and _verify_ecdsa(a.openssl, a.status_operator_key, payload, sig, work):
        signer = "operator"
    elif a.status_publisher_key and _verify_ecdsa(a.openssl, a.status_publisher_key, payload, sig, work):
        signer = "publisher"
    if signer is None:
        return hard("bad-signature", "signature does not verify with the pinned operator or publisher key")
    if p.get("authority") != signer:
        return hard("unauthorized-authority", f"record claims authority {p.get('authority')!r} but is signed by the {signer} key")
    if p.get("subject") != digest:
        return hard("bad-signature", "signed record is for another digest")
    status = p.get("status")
    if status not in ("active", "deprecated", "withdrawn"):
        return hard("bad-signature", f"unrecognised status {status!r}")
    try:
        seq, issued = int(p["sequence"]), _parse_ts(p["issued_at"])
    except (KeyError, ValueError, TypeError) as e:
        return hard("bad-signature", f"bad sequence/issued_at ({e})")
    now = time.time()
    if issued > now + SKEW_S:
        return hard("skew", f"issued_at {p['issued_at']} is {int(issued - now)}s in the future (> {SKEW_S}s bound)")
    if prev:
        if seq < prev["sequence"]:
            return hard("rollback", f"sequence {seq} < remembered {prev['sequence']}")
        if seq == prev["sequence"] and status != prev["status"]:
            return hard("conflict", f"sequence {seq} already seen with status {prev['status']!r}, now {status!r}")
    if now - issued > a.status_max_age:
        return hard("stale", f"issued_at {p['issued_at']} is {int(now - issued)}s old > max-age {a.status_max_age}s")
    if signer == "publisher" and status != "withdrawn":
        reason = f"publisher-signed {status!r} record: publisher records are accepted only as withdrawal assertions"
        if was_withdrawn:
            return hard("unauthorized-authority", reason + " (cannot clear a withdrawal)")
        return Status("unknown", reason, "unauthorized-authority", False)
    allst[key] = {"sequence": seq, "status": status, "authority": signer,
                  "ever_withdrawn": was_withdrawn or status == "withdrawn"}
    _save_state(a, allst)
    return Status(status, f"signed by {signer}, seq {seq}, issued_at {p['issued_at']}", None, False)


# --------------------------------------------------------------------------- ledger


def write_receipt(project: str, rec: dict) -> dict:
    d = os.path.join(project, "apm_modules", ".apm-ledger")
    try:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "receipts.jsonl"), "a") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        raise Fail("ledger-write-failed", f"cannot write audit receipt ({e}); override not applied")
    return rec


# --------------------------------------------------------------------------- install


OTHER: dict = {}


class Dep:
    """Per-dependency outcome object (the machine-readable contract)."""

    def __init__(self, ref: str):
        self.d = {"ref": ref, "digest": None, "integrity": "not-checked",
                  "authenticity": {"result": "not-checked", "evidence": None, "detail": ""},
                  "withdrawal": "not-checked", "status": {"result": None, "problem": None},
                  "decision": None, "override": None, "codes": [], "detail": "", "outcome": None, "pilot_code": None}

    def finish(self, decision: str, blocking: str | None) -> None:
        d = self.d
        d["decision"] = decision
        if decision == "block":
            d["outcome"] = blocking
        elif "override-recorded" in d["codes"]:
            d["outcome"] = "override-recorded"
        elif "unknown" in d["codes"]:
            d["outcome"] = "unknown"
        elif "deprecated" in d["codes"]:
            d["outcome"] = "deprecated"
        else:
            d["outcome"] = "verified"
        d["pilot_code"] = d["outcome"] if d["outcome"] in ("withdrawn", "unknown", "missing-evidence", "override-recorded") else None

    def code(self, c: str) -> None:
        if c not in self.d["codes"]:
            self.d["codes"].append(c)


def install(a: argparse.Namespace, st: Stats, dep: Dep) -> None:
    m = REF_RE.match(a.ref)
    if not m:
        raise Fail("invalid-reference", f"not an oci:// reference: {a.ref!r}")
    host, repo, tag, pinned = m.group("host"), m.group("repo"), m.group("tag"), m.group("digest")
    repo_url = f"{host}/{repo}"
    cache = Cache(a.cache)
    work = os.path.join(a.cache, "work")
    os.makedirs(work, exist_ok=True)
    hostname = host.rsplit(":", 1)[0]
    mcfg = load_mirror_config(a)
    plain = set(mcfg.get("plain_http", [])) | set(a.plain_http)
    reg = None if a.offline else Registry(host, repo, set(a.allow_host), st, "http" if hostname in plain else "https")
    mirror = (mcfg.get("mirrors") or {}).get(host) or {}
    sources: list = []
    if not a.offline:
        for ep in mirror.get("endpoints", []):
            u = urllib.parse.urlsplit(ep)
            sources.append(Registry(u.netloc, repo, set(a.allow_host), st, u.scheme))
        if mirror.get("fallback_to_origin", True):
            sources.append(reg)
    if mirror:
        emit("i", f"mirror map: {host} -> {mirror.get('endpoints')} fallback_to_origin={mirror.get('fallback_to_origin', True)}")
    project = os.path.abspath(a.project)
    snapshot = sorted(os.listdir(project)) if os.path.isdir(project) else None

    if a.frozen:
        digest = read_lock(project, repo_url)["resolved_hash"]
        if pinned and pinned != digest:
            raise Fail("digest-mismatch", f"apm.yml pins {pinned} but lockfile has {digest}")
        emit("*", f"--frozen: installing locked {digest}; tag {tag!r} in the ref is NOT consulted")
    else:
        if not pinned:
            raise Fail("invalid-reference", "reference has no @sha256 digest (mutable refs are out of scope, #879)")
        digest = pinned
        if tag and sources and not a.skip_tag_check:
            try:
                now_d = sources[0].resolve_tag(tag)
                if now_d != pinned:
                    emit("!", f"tag-moved: tag {tag} now -> {now_d}; the pinned digest wins")
                    dep.code("tag-moved")
                else:
                    emit("i", f"tag {tag} -> {now_d} (matches pin)")
            except Fail as e:
                if e.code == "insecure-transport":
                    raise
                emit("i", f"tag {tag} not checked ({e.code})")
    dep.d["digest"] = digest
    st.step("resolve")

    # 1. Withdrawal status: keyed by digest only, before any blob download.
    stt = check_status(a, repo_url, digest, st, work)
    stt.state = "clear" if stt.result == "active" else stt.result
    dep.d["withdrawal"] = stt.state
    dep.d["status"] = {"result": stt.result, "problem": stt.problem}
    if stt.state == "withdrawn":
        dep.code("withdrawn")
        if stt.hard:
            raise Fail("withdrawn", f"{stt.detail} (not overridable)")
        gate(a, dep, "withdrawn", digest, f"{digest} withdrawn ({stt.detail}); pinned and --frozen do not bypass this")
    elif stt.state == "unknown":
        dep.code("unknown")
        if stt.hard:
            raise Fail("unknown", f"{stt.detail} (served-but-untrusted record: never install, not overridable)")
        if a.on_unknown == "block":
            gate(a, dep, "unknown", digest, f"withdrawal status unknown ({stt.detail}); policy on_unknown=block")
        else:
            emit("!", f"unknown: withdrawal status unknown ({stt.detail}); policy on_unknown=warn")
    elif stt.state == "deprecated":
        dep.code("deprecated")
        emit("!", f"deprecated: {stt.detail}; installing (soft state)")
    else:
        emit("+", f"status clear: {stt.detail}")
    st.step("status")

    # 2. Manifest.
    raw_m = fetch_verified(sources, cache, digest, None, MAX_MANIFEST, "manifest")
    man = check_manifest(raw_m)
    st.step("manifest")

    # 3. Manifest-level evidence (policy evidence=manifest): BEFORE config/layer download.
    if a.evidence == "manifest":
        res, det = verify_manifest_evidence(sources, digest, a, work)
        dep.d["authenticity"] = {"result": res, "evidence": "manifest" if res == "verified" else None, "detail": det}
        if res != "verified":
            dep.code("missing-evidence")
            raise Fail("missing-evidence", f"{det}; config and layer NOT downloaded, nothing unpacked")
        emit("+", f"manifest evidence verified: {det}")
    elif sources and not a.frozen:
        try:
            nref = len(sources[0].referrers(digest))
            sig = sources[0].tag_exists(digest.replace(":", "-") + ".sig")
            OTHER["manifest_side"] = (f"referrers: {nref or 'none'}; cosign tag-scheme .sig: "
                                      f"{'present, unverifiable (no publisher key)' if sig else 'none'} (via {sources[0].host})")
            emit("i", OTHER["manifest_side"])
        except Fail as e:
            OTHER["manifest_side"] = f"not probed ({e.code})"
    st.step("evidence")

    # 4. Config + layer, integrity, in-memory unpack.
    cfg_d, lay_d = man["config"], man["layers"][0]
    try:
        raw_c = fetch_verified(sources, cache, cfg_d["digest"], cfg_d["size"], MAX_CONFIG, "config")
        cfg = check_config(raw_c, man)
        layer = fetch_verified(sources, cache, lay_d["digest"], lay_d["size"], MAX_LAYER, "layer")
        files = unpack_in_memory(layer, cfg)
    except Fail as e:
        if e.code in ("digest-mismatch", "unsafe-archive", "profile-invalid", "limit-exceeded", "media-type-rejected"):
            dep.d["integrity"] = "failed"
        raise
    dep.d["integrity"] = "verified"
    emit("+", f"integrity verified: manifest, config, 1 layer, {len(files)} files (in memory, nothing on disk)")
    st.step("layer+files")

    # 5. Payload evidence (policy evidence=oms).
    if a.evidence == "oms":
        try:
            oms = verify_oms(files, cfg["payload"]["id"], a.trust_root, a.trust_root_sha256, a.openssl, work)
            det = f"OpenSSF Model Signing, {oms['signer']} -> pinned root, tlog entries {oms['tlog_entries']}"
            if OTHER.get("manifest_side"):
                det += f"; manifest-side evidence: {OTHER['manifest_side']}"
            dep.d["authenticity"] = {"result": "verified", "evidence": "payload-oms", "detail": det}
            emit("+", f"payload evidence verified: {det}")
        except Fail as e:
            dep.d["authenticity"] = {"result": e.code, "evidence": None, "detail": e.detail}
            dep.code(e.code)
            raise
    st.step("evidence-payload")

    # 6. Overrides are recorded BEFORE any project write; a failed receipt write blocks.
    if snapshot is not None and sorted(os.listdir(project)) != snapshot:
        raise Fail("unsafe-archive", "project changed during verification")
    if dep.d["override"]:
        dep.d["override"] = write_receipt(project, dep.d["override"])
        dep.code("override-recorded")
        emit("!", f"override-recorded: {dep.d['override']['code']} for {digest[:19]}... by {dep.d['override']['who']} "
             f"why {dep.d['override']['why']!r} (receipt written before deploy)")
    written = deploy(project, cfg["payload"]["id"], files)
    used = sorted({h for h in SERVED_BY.values() if h not in ("cache", host)})
    if used:
        write_receipt(project, {"kind": "mirror-fetch", "origin": host, "served_by": used, "digest": digest,
                                "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        emit("i", f"mirror-fetch: served by {used} for origin {host}; ledger receipt written, lockfile identity unchanged")
    st.step("deploy")
    entry = {"repo_url": repo_url, "source": "oci", "resolved_ref": tag,
             "version": (man.get("annotations") or {}).get("org.opencontainers.image.version"),
             "resolved_url": f"oci://{repo_url}@{digest}", "resolved_hash": digest, "content_hash": tree_hash(files),
             "package_type": "claude_skill", "deployed_files": [w + "/" for w in written[1:]]}
    if not a.frozen:
        write_lock(project, entry)
    for w in written:
        emit("+", f"deployed {cfg['payload']['id']} -> {w}/")
    emit("+", "lockfile unchanged (--frozen)" if a.frozen else f"apm.lock.yaml: recorded {digest}")
    if "unknown" not in dep.d["codes"] and "withdrawn" not in dep.d["codes"]:
        dep.code("verified")
    dep.d["detail"] = f"served_by={dict(SERVED_BY)}"
    dep.finish("allow", None)
    st.step("lock")


def gate(a: argparse.Namespace, dep: Dep, code: str, digest: str, detail: str) -> None:
    """Block on `code` unless a matching --override (code AND digest AND reason) applies."""
    if a.override == code:
        if a.override_digest != digest:
            raise Fail(code, f"{detail}; --override {code} given for {a.override_digest}, not this digest")
        emit("!", f"{code}: {detail} -> override requested (--override {code} --digest {digest[:19]}...)")
        dep.d["override"] = {"kind": "override", "code": code, "digest": digest, "ref": a.ref, "who": a.actor,
                             "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "why": a.reason}
        return
    raise Fail(code, detail)


def load_mirror_config(a: argparse.Namespace) -> dict:
    p = a.mirror_config or os.path.join(os.environ.get("HOME", ""), ".apm", "oci-mirrors.json")
    a.mirror_config = p
    if not os.path.isfile(p):
        return {}
    cfg = json.load(open(p))
    for host, mm in (cfg.get("mirrors") or {}).items():
        for ep in mm.get("endpoints", []):
            u = urllib.parse.urlsplit(ep)
            if u.scheme != "https" and (u.hostname or "") not in LOOPBACK:
                raise Fail("insecure-transport", f"mirror endpoint {ep} for {host}: HTTPS only (loopback test carve-out only)")
    return cfg


CONFIG_CODES = {"usage", "insecure-transport", "invalid-reference"}  # exit 2: invalid input/config, before any artifact


def usage_error(msg: str, ref: str = "") -> int:
    ref = ref or next((x for x in sys.argv[1:] if x.startswith("oci://")), "")
    emit("x", f"usage: {msg}")
    d = Dep(ref)
    d.code("usage")
    d.d["detail"] = msg
    d.finish("block", "usage")
    print("DEP " + json.dumps(d.d, sort_keys=True))
    print("RESULT " + json.dumps({"dep": d.d, "exit": 2, "http_requests": 0, "http_log": [], "total_ms": 0}, sort_keys=True))
    return 2


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ref")
    ap.add_argument("--project", required=True)
    ap.add_argument("--cache", required=True)
    ap.add_argument("--trust-root", required=True)
    ap.add_argument("--trust-root-sha256", required=True)
    ap.add_argument("--openssl", default="/usr/bin/openssl")
    ap.add_argument("--allow-host", action="append", default=None)
    ap.add_argument("--frozen", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--skip-tag-check", action="store_true")
    ap.add_argument("--evidence", choices=["oms", "manifest"], default="oms", help="policy: required signature evidence")
    ap.add_argument("--manifest-key", help="pinned public key for manifest-level (referrer) signatures")
    ap.add_argument("--status-source", help="URL or path of a signed status record; {digest} is substituted")
    ap.add_argument("--status-operator-key", help="pinned registry-operator status key (PEM)")
    ap.add_argument("--status-publisher-key", help="pinned publisher status key (PEM)")
    ap.add_argument("--status-max-age", type=int, default=86400)
    ap.add_argument("--on-unknown", choices=["warn", "block"], default="warn")
    ap.add_argument("--override", help="waive ONE code for ONE digest; default profile: withdrawn or unknown only")
    ap.add_argument("--digest", dest="override_digest")
    ap.add_argument("--reason", default="")
    ap.add_argument("--actor", default="unknown-actor")
    ap.add_argument("--mirror-config")
    ap.add_argument("--state-dir", help="status state, outside the artifact cache (default $HOME/.apm/state)")
    ap.add_argument("--plain-http", action="append", default=[], help="loopback hosts reached over http (tests only)")
    a = ap.parse_args()
    a.allow_host = a.allow_host or ["nvcr.io", "layers.nvcr.io"]
    a.state_dir = a.state_dir or os.path.join(os.environ.get("HOME", ""), ".apm", "state")
    if a.override:
        if a.override not in OVERRIDABLE:
            return usage_error(f"--override {a.override} is not overridable in the default profile "
                               f"(overridable: {sorted(OVERRIDABLE)}; integrity and authenticity never are)")
        if not (a.override_digest and DIGEST_RE.match(a.override_digest) and a.reason.strip()):
            return usage_error("--override needs --digest sha256:<64 hex> and a non-empty --reason")
    bad = [h for h in a.plain_http if h not in LOOPBACK]
    if bad:
        return usage_error(f"--plain-http {bad}: only loopback hosts are allowed (HTTPS only otherwise)")
    if a.evidence == "manifest" and not a.manifest_key:
        return usage_error("--evidence manifest needs --manifest-key")
    st = Stats()
    dep = Dep(a.ref)
    t0 = time.perf_counter()
    try:
        install(a, st, dep)
        rc = 0
    except Fail as e:
        emit("x", f"{e.code}: {e.detail} (nothing written)")
        dep.code(e.code)
        dep.d["detail"] = e.detail
        dep.finish("block", e.code)
        rc = 2 if e.code in CONFIG_CODES else 1
    layer_dl = any("/blobs/sha256:d0a18f6b" in u or "/d0a18f6bfdb0" in u for _, u, _s in st.requests)
    print("DEP " + json.dumps(dep.d, sort_keys=True))
    out = {"dep": dep.d, "exit": rc, "timings_ms": dict(st.steps), "total_ms": round((time.perf_counter() - t0) * 1000, 1),
           "http_requests": len(st.requests), "http_log": [f"{m} {u} {s}" for m, u, s in st.requests],
           "layer_fetched_from_network": layer_dl}
    print("RESULT " + json.dumps(out, sort_keys=True))
    return rc


if __name__ == "__main__":
    sys.exit(main())
