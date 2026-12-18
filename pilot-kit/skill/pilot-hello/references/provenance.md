# Provenance

The pilot kit builds this skill as an Agent Package Spec (APS) artifact,
pushes it to a local OCI registry and signs the manifest with cosign and
Notation. A client installs it by digest, never by tag.
