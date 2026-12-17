"""D6 probe: exercise the exact cryptography API surface APM needs, measure import/RSS. Scratch."""
import resource, sys, time, base64, urllib.request
SP = "/Users/danielmeppiel/.copilot/session-state/d401721e-d1da-438d-8de4-3f69d2675754/files/spike/"
def rss():  # macOS ru_maxrss is bytes
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)
r0 = rss(); t0 = time.perf_counter()
from cryptography import x509
from cryptography.x509 import ocsp
from cryptography.x509.verification import PolicyBuilder, Store, ExtensionPolicy
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.exceptions import InvalidSignature
import cryptography
t1 = time.perf_counter(); r1 = rss()
print(f"cryptography {cryptography.__version__}; python {sys.version.split()[0]}")
print(f"IMPORT ms={1000*(t1-t0):.1f} maxrss_before_MB={r0:.1f} maxrss_after_MB={r1:.1f} delta_MB={r1-r0:.1f}")
print("cffi loaded by our surface:", "cffi" in sys.modules, "| _cffi_backend:", "_cffi_backend" in sys.modules)
from cryptography.hazmat.backends.openssl.backend import backend
print("OpenSSL in wheel:", backend.openssl_version_text())
ld = lambda n: x509.load_pem_x509_certificate(open(SP + n, "rb").read())
leaf, ica, root = ld("chain0.pem"), ld("chain1.pem"), ld("nv-agent-root-cert.pem")
# 1. X.509 path validation to the pinned root (leaf has no SAN and no EKU: needs custom EE policy).
t = time.perf_counter()
ee = ExtensionPolicy.permit_all()
ca = ExtensionPolicy.webpki_defaults_ca()
v = PolicyBuilder().store(Store([root])).extension_policies(ca_policy=ca, ee_policy=ee).build_client_verifier()
chain = v.verify(leaf, [ica]).chain
print(f"PATH ok len={len(chain)} subjects={[c.subject.rfc4514_string()[:45] for c in chain]} ms={1000*(time.perf_counter()-t):.2f}")
# negative: wrong root
try:
    k = ec.generate_private_key(ec.SECP384R1()); n = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Evil-CA")])
    import datetime as dt
    evil = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key()).serial_number(1)
            .not_valid_before(dt.datetime(2026, 1, 1)).not_valid_after(dt.datetime(2028, 1, 1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .sign(k, hashes.SHA384()))
    PolicyBuilder().store(Store([evil])).extension_policies(ca_policy=ca, ee_policy=ee).build_client_verifier().verify(leaf, [ica])
    print("PATH-NEG FAILED: accepted evil root")
except Exception as e:
    print("PATH-NEG ok:", type(e).__name__, str(e)[:90])
# 2. ECDSA P-384/SHA-384 over the DSSE PAE.
pae, sig = open(SP + "pae.bin", "rb").read(), open(SP + "dsse.sig", "rb").read()
t = time.perf_counter()
leaf.public_key().verify(sig, pae, ec.ECDSA(hashes.SHA384()))
print(f"ECDSA P-384 ok curve={leaf.public_key().curve.name} ms={1000*(time.perf_counter()-t):.2f}")
try:
    leaf.public_key().verify(sig, pae[:-1] + b"X", ec.ECDSA(hashes.SHA384())); print("ECDSA-NEG FAILED")
except InvalidSignature:
    print("ECDSA-NEG ok: InvalidSignature on 1 flipped byte")
# 2b. P-256 (status/manifest keys)
k2 = ec.generate_private_key(ec.SECP256R1()); s2 = k2.sign(b"x", ec.ECDSA(hashes.SHA256())); k2.public_key().verify(s2, b"x", ec.ECDSA(hashes.SHA256()))
print("ECDSA P-256 ok")
# 3. OCSP: build request, 1 POST, parse, verify delegated responder + response signature ourselves.
if "--ocsp" in sys.argv:
    req = ocsp.OCSPRequestBuilder().add_certificate(leaf, ica, hashes.SHA1()).build().public_bytes(serialization.Encoding.DER)
    url = leaf.extensions.get_extension_for_class(x509.AuthorityInformationAccess).value[0].access_location.value
    t = time.perf_counter()
    r = urllib.request.urlopen(urllib.request.Request(url, data=req, headers={"Content-Type": "application/ocsp-request"}), timeout=10)
    resp = ocsp.load_der_ocsp_response(r.read()); net = 1000 * (time.perf_counter() - t)
    t = time.perf_counter()
    rc = resp.certificates[0]
    rc.verify_directly_issued_by(ica)
    eku = rc.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert x509.ExtendedKeyUsageOID.OCSP_SIGNING in eku
    rc.public_key().verify(resp.signature, resp.tbs_response_bytes, ec.ECDSA(resp.signature_hash_algorithm))
    print(f"OCSP url={url} status={resp.response_status.name} cert_status={resp.certificate_status.name} "
          f"this={resp.this_update_utc:%Y-%m-%dT%H:%MZ} next={resp.next_update_utc:%Y-%m-%dT%H:%MZ} "
          f"responder={rc.subject.rfc4514_string()[:60]} sig+delegation verified net_ms={net:.0f} verify_ms={1000*(time.perf_counter()-t):.2f}")
print(f"TOTAL maxrss_MB={rss():.1f}")
