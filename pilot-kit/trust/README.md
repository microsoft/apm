# Trust anchors used by the quickstart

`nv-agent-root-cert.pem` is NVIDIA's public "NVIDIA Agent Capabilities CA"
certificate, copied unchanged from
https://github.com/NVIDIA/skills/blob/cf5224d142509fe6dd435c0581fee216758c21f3/nv-agent-root-cert.pem
(Apache-2.0, Copyright NVIDIA Corporation).

Its SHA-256 fingerprint (over the DER bytes) is

    sha256:6f1bb875b77aea3fc878a7a3237497235c53657601375c0ef4bdcde69e843782

`apm trust add` refuses the file unless it hashes to the fingerprint you type,
so a swapped file is never trusted. Check the fingerprint against NVIDIA's
copy yourself before you run the command:

    curl -sL https://raw.githubusercontent.com/NVIDIA/skills/cf5224d142509fe6dd435c0581fee216758c21f3/nv-agent-root-cert.pem \
      | openssl x509 -outform DER | sha256sum
