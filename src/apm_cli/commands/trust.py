"""``apm trust``: pin who may sign OCI dependencies (#6989).

Trust anchors live in user scope (``$APM_HOME/oci.yml`` plus one material file
per fingerprint). A project's apm.yml never adds one.
"""

from __future__ import annotations

import sys
from pathlib import Path

import click

from ..install.locking import serialized_lifecycle
from ..utils.console import _rich_echo, _rich_error, _rich_info, _rich_success, _rich_warning

_OMS_WARNING = (
    "oms-payload checks a signature that travels inside the payload: it can only be "
    "verified after the layer is downloaded and decompressed (in memory, nothing is "
    "written first). Prefer --evidence manifest when the publisher signs the manifest."
)


@click.group(help="Pin the keys and roots that may sign OCI (oci://) dependencies.")
def trust() -> None:
    """Manage OCI trust anchors."""


@trust.command(
    "add", help="Trust signatures for artifacts whose registry/repository matches PATH_GLOB."
)
@click.argument("path_glob")
@click.option(
    "--evidence",
    type=click.Choice(["manifest", "oms-payload"]),
    required=True,
    help="manifest: a signature over the manifest digest; oms-payload: the in-payload OMS bundle.",
)
@click.option(
    "--key",
    "keys",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="PEM public key of a signer (cosign, sigstore bundle).",
)
@click.option(
    "--root",
    "roots",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Root CA certificate (PEM or DER) for Notation and OMS signers; needs --fingerprint.",
)
@click.option(
    "--fingerprint",
    "fingerprints",
    multiple=True,
    metavar="SHA256",
    help="Expected SHA-256 fingerprint of each --root, in order.",
)
@click.option(
    "--signer-subject",
    "signer_subjects",
    multiple=True,
    metavar="RFC4514",
    help="Accept only these leaf certificate subjects (optional).",
)
@click.option(
    "--scope",
    type=click.Choice(["user"]),
    default="user",
    show_default=True,
    help="Where the anchor is stored (org policy anchors: planned).",
)
@serialized_lifecycle
def add(path_glob, evidence, keys, roots, fingerprints, signer_subjects, scope) -> None:
    from ..deps.oci.config import add_trust
    from ..deps.oci.outcomes import OciError, OciOutcome
    from ..deps.oci.trust import CryptoUnavailable

    del scope  # only user scope exists today
    if not keys and not roots:
        raise click.UsageError("give at least one --key or --root")
    if len(fingerprints) != len(roots):
        raise click.UsageError("every --root needs its --fingerprint (same order)")
    try:
        added = add_trust(
            path_glob,
            evidence,
            key_files=[p.read_bytes() for p in keys],
            roots=[(p.read_bytes(), fp) for p, fp in zip(roots, fingerprints, strict=True)],
            signer_subjects=list(signer_subjects) or None,
        )
    except CryptoUnavailable as exc:
        _rich_error(exc.evidence().detail, symbol="error")
        sys.exit(1)
    except OciError as exc:
        _rich_error(f"{exc.outcome.value}: {exc.detail}", symbol="error")
        sys.exit(2 if exc.outcome is OciOutcome.INVALID_REFERENCE else 1)
    verb = "Replaced" if added.replaced else "Added"
    _rich_success(
        f"{verb} trust for {path_glob} ({evidence} evidence) in {added.config_file}",
        symbol="success",
    )
    for fp in added.rule.keys:
        _rich_echo(f"    key   {fp}")
    for fp, subject in zip(added.rule.roots, added.root_subjects, strict=True):
        _rich_echo(f"    root  {fp}  {subject}")
    for subject in added.rule.signer_subjects or ():
        _rich_echo(f"    only signer  {subject}")
    if evidence == "oms-payload":
        _rich_warning(_OMS_WARNING, symbol="warning")


@trust.command("list", help="Show the OCI trust anchors in effect.")
def list_cmd() -> None:
    from ..deps.oci.config import config_path, load_user_config, trust_rules
    from ..deps.oci.outcomes import OciError

    try:
        rules = trust_rules(load_user_config())
    except OciError as exc:
        _rich_error(f"{exc.outcome.value}: {exc.detail}", symbol="error")
        sys.exit(2)
    if not rules:
        _rich_info(f"No OCI trust anchors configured in {config_path()}.", symbol="info")
        return
    _rich_info(f"OCI trust anchors (user scope, {config_path()}):", symbol="info")
    for rule in rules:
        _rich_echo(f"  {rule.path_glob}  evidence={rule.evidence}")
        for fp in rule.keys:
            _rich_echo(f"    key   {fp}")
        for fp in rule.roots:
            _rich_echo(f"    root  {fp}")
        for subject in rule.signer_subjects or ():
            _rich_echo(f"    only signer  {subject}")
