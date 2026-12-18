"""Cell kit of the OCI source lifecycle cells (#6989).

Each cell drives the real CLI (``tests/lifecycle/driver.py``) against a
:class:`~tests.lifecycle.world.oci_registry.OciRegistry` on loopback and keeps
an OWNER TWIN: the same scenario run in-process through
``apm_cli.deps.oci.install.fetch_verified`` (the owner of every OCI verdict,
never patched) with the same registries, trust rule, mirrors, status source
and overrides. The twin's verdict is the expected outcome, so the cells pin
the CLI to the owner and the harness proves today that it reproduces the
scenario (the twin passes) while the CLI does not exist yet (the cell fails).

Oracles on every CLI step: the global output hook (I6 ASCII and valid JSON,
I8 exit contract, I9 no noise); ``ArtifactSnapshotSet`` before and after with
the exact project write set (``assert_nothing_written``: a refused install
writes nothing, not apm_modules/, not a harness folder, not apm.yml, not the
lockfile; I7); I1 lock rows against the deployed files; the registry request
log as the egress oracle (no config or layer request before a refusal).

CLI CONTRACT (ruled by the OCI VP on 17 Dec 2026, as built at 2d6dbe40 (step5b);
re-key the constants and builders in the CONTRACT block below, nowhere else):

- ``apm trust add <origin glob> --evidence manifest --key <pem> --scope user``
  (src/apm_cli/commands/trust.py) appends a ``trust:`` rule to ``$APM_HOME/oci.yml``
  and stores the key under ``$APM_HOME/oci-trust/keys/<hex>``;
- ``apm install -o <FILE>`` writes ONE JSON document per run to FILE, refused or
  not: ``{"dependencies": [...]}``, one object per dependency with ``ref``,
  ``digest``, ``outcome``, ``pilot_code``, ``decision``, ``status: {result,
  problem}``, ``override: {code, digest, reason, who, when} | null`` and
  ``detail``; the kit asks for :data:`REPORT_FILE` and clears it before each run.
  A committed install also writes ``<project>/.apm-local/oci-outcomes.json``; a
  refused one writes NOTHING (Law C, QL carve-out G) and names each refused
  dependency on its ``[x]`` line as ``outcome=<code> digest=sha256:<hex>``;
- override receipts are lines of ``<project>/.apm-local/audit-receipts.jsonl``
  (``kind``, ``code``, ``digest``, ``who``, ``when``, ``why``), fsync'd before
  the payload is materialized;
- exit 0 allow, 1 block, 2 invalid input or configuration
  (``outcomes.CONFIGURATION_OUTCOMES``);
- ``$APM_HOME/oci.yml`` (src/apm_cli/deps/oci/config.py): ``mirrors:
  {<registry>: [<endpoint>, ...]}``, top-level ``fallback_to_origin``, ``status:
  {on_unknown, operator_keys, publisher_keys, records_dir, sources: [{match,
  url}]}``; status key PEMs live under ``oci-trust/keys/<hex>`` too. Status
  records are DER ECDSA signatures (the curve's hash, SHA-256 for P-256) over
  the payload bytes (status.py test format). The first source whose ``match``
  glob covers ``registry/repository`` wins; ``{digest}`` expands to
  ``sha256:<hex>``; a non-https, non-loopback URL is ``policy-rejected-endpoint``
  (hard), unreachable is ``unavailable`` (soft), 404 is no record (soft).
  :data:`STATUS_VIA` ``records_dir`` (the file mirror) remains for air-gapped cells;
- ``--frozen``, ``--offline`` (no OCI or status request; without a blob cache an
  offline install blocks with ``network``, a remembered withdrawal first) and
  ``--override <code> --digest <d> --reason <r>``;
- registry credentials come from ``DockerConfigCredentials`` (``DOCKER_CONFIG``);
- the lock row: ``source: oci``, ``resolved_hash`` the manifest digest,
  ``resolved_url`` ``OciReference.resolved_url()``; a lock holding it declares
  lockfile_version 5, which an earlier APM does not read.
"""

from __future__ import annotations

import json
import shutil
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from apm_cli.deps.oci.install import OciSettings, Override, fetch_verified
from apm_cli.deps.oci.outcomes import CONFIGURATION_OUTCOMES, OciError, OciOutcome
from apm_cli.deps.oci.reference import OciReference, parse_oci_reference
from apm_cli.deps.oci.status import (
    JsonStatusSource,
    StatusEndpointRejected,
    StatusPolicy,
    StatusStore,
    StatusUnavailable,
    check_status,
)
from apm_cli.deps.oci.trust import TrustRule, sha256_fingerprint
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import changed_paths
from tests.lifecycle.world import World
from tests.lifecycle.world.oci_registry import (
    CLI_SIGNED,
    NGC_REPOSITORY,
    NGC_SKILL,
    NGC_TAG,
    Artifact,
    BlobHost,
    OciRegistry,
    Signer,
)
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet

# --------------------------------------------------------------------------- CONTRACT

INSTALL = ("install",)
FROZEN = "--frozen"
OFFLINE = "--offline"
OCI_SETTINGS_FILE = "oci.yml"
TRUST_MATERIAL = "oci-trust"
LOCAL_STATE = ".apm-local"
OUTCOMES_FILE = f"{LOCAL_STATE}/oci-outcomes.json"
# The requested outcome report (``-o``): the only outcome file a refusal writes (Law C G).
REPORT_FILE = "oci-report.json"
RECEIPTS_FILE = f"{LOCAL_STATE}/audit-receipts.jsonl"
STATUS_RECORDS_DIR = "status-records"
# How the CLI reads status: "url" (status.sources, step5b) or "records_dir" (file mirror).
STATUS_VIA = "url"
LOCK_SOURCE = "oci"
# What an APM without the OCI source reads (src/apm_cli/deps/lockfile.py
# SUPPORTED_LOCKFILE_VERSIONS before #6989): an OCI lock must declare another.
PRE_OCI_LOCKFILE_VERSIONS = frozenset({"1", "2", "3", "4"})
# The two agents of the pilot: .agents/skills (copilot) and .claude/skills.
TARGETS = ("copilot", "claude")


def trust_argv(glob: str, anchor: Anchor) -> list[str]:
    return ["trust", "add", glob, "--evidence", "manifest", *anchor.argv(), "--scope", "user"]


@dataclass(frozen=True)
class Anchor:
    """What ``apm trust add`` pins for a registry: a public key, or a root CA."""

    path: Path
    fingerprint: str
    root: bool = False

    @classmethod
    def key(cls, path: Path) -> Anchor:
        from cryptography.hazmat.primitives import serialization

        der = serialization.load_pem_public_key(path.read_bytes()).public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return cls(path, sha256_fingerprint(der))

    @classmethod
    def root_ca(cls, path: Path) -> Anchor:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        cert = x509.load_pem_x509_certificate(path.read_bytes())
        return cls(path, sha256_fingerprint(cert.public_bytes(serialization.Encoding.DER)), True)

    def argv(self) -> list[str]:
        if self.root:
            return ["--root", str(self.path), "--fingerprint", self.fingerprint]
        return ["--key", str(self.path)]

    def rule(self, glob: str) -> TrustRule:
        if self.root:
            return TrustRule(glob, "manifest", roots=(self.fingerprint,))
        return TrustRule(glob, "manifest", keys=(self.fingerprint,))

    def material(self) -> tuple[dict[str, bytes], tuple[bytes, ...]]:
        """``(public_keys, anchor_certs)`` as ``OciSettings`` takes them."""
        if not self.root:
            return {self.fingerprint: self.path.read_bytes()}, ()
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        cert = x509.load_pem_x509_certificate(self.path.read_bytes())
        return {}, (cert.public_bytes(serialization.Encoding.DER),)


# The real CLI signatures (tests/fixtures/oci/trust/cli): layout -> its trust anchor.
CLI_SCHEMES = {
    "cosign-simplesigning": "cosign.pub",
    "cosign-bundle": "cosign.pub",
    "notation-jws": "notation-test-root.crt",
}


def cli_anchor(scheme: str) -> Anchor:
    path = CLI_SIGNED / CLI_SCHEMES[scheme]
    return Anchor.root_ca(path) if path.suffix == ".crt" else Anchor.key(path)


def override_argv(code: str, digest: str, reason: str) -> list[str]:
    return ["--override", code, "--digest", digest, "--reason", reason]


def oci_settings_document(cell: OciCell, current: Mapping) -> dict:
    """*current* oci.yml (trust rules from ``apm trust add``) with the cell's settings."""
    document = {k: v for k, v in current.items() if k not in ("mirrors", "status")}
    document["fallback_to_origin"] = cell.fallback
    if cell.mirrors:
        document["mirrors"] = {registry: list(eps) for registry, eps in cell.mirrors.items()}
    status: dict = {
        "on_unknown": cell.on_unknown,
        "operator_keys": [cell.operator.fingerprint],
        "publisher_keys": [cell.publisher.fingerprint],
    }
    if cell.status_registry is not None:
        status["sources"] = [{"match": "**", "url": cell.status_url}]
        if STATUS_VIA == "records_dir":
            status["records_dir"] = STATUS_RECORDS_DIR
    document["status"] = status
    return document


def dependency_entries(text: str) -> list[dict]:
    """The per-dependency objects of one ``oci-outcomes.json`` document."""
    try:
        document = json.loads(text)
    except ValueError:
        return []
    if isinstance(document, dict):
        items = document.get("dependencies")
        if items is None:
            items = [document] if "pilot_code" in document else []
    else:
        items = document
    return [item for item in items or () if isinstance(item, dict)]


def receipts(project: Path) -> list[dict]:
    path = project / RECEIPTS_FILE
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


# --------------------------------------------------------------------------- verdicts


@dataclass(frozen=True)
class Verdict:
    """What the owner decided (or what the CLI reported) for one dependency."""

    outcome: str
    pilot_code: str | None
    problem: str | None = None

    @property
    def allowed(self) -> bool:
        return self.outcome in (OciOutcome.OK.value, OciOutcome.OVERRIDE_RECORDED.value)

    @property
    def exit_code(self) -> int:
        if self.allowed:
            return 0
        return 2 if OciOutcome(self.outcome) in CONFIGURATION_OUTCOMES else 1


@dataclass
class OciRun:
    """One CLI install and its per-dependency JSON."""

    result: CommandResult
    entries: list[dict]

    def entry(self, digest: str) -> dict | None:
        for item in self.entries:
            text = " ".join(str(item.get(k, "")) for k in ("digest", "ref", "resolved_url"))
            if digest in text:
                return item
        return None

    def evidence(self) -> str:
        out = " ".join(f"{self.result.stdout}\n{self.result.stderr}".split())
        return f"exit {self.result.returncode}; output: {out[:600]}"


# --------------------------------------------------------------------------- the cell


@dataclass
class OciCell:
    world: World
    origin: OciRegistry
    publisher: Signer
    operator: Signer
    artifact: Artifact
    keys_dir: Path
    owner_store: StatusStore
    servers: list = field(default_factory=list)
    mirrors: dict[str, list[str]] = field(default_factory=dict)
    fallback: bool = True
    status_registry: OciRegistry | None = None
    on_unknown: str = "warn"
    # A status URL other than the status registry's own (for transport cells).
    status_url_override: str | None = None
    trusted: list[tuple[OciRegistry, Anchor]] = field(default_factory=list)
    declared: OciReference | None = None
    trust_results: list[CommandResult] = field(default_factory=list)
    # Registry authority -> (user, secret), as the CLI reads them from DOCKER_CONFIG.
    credentials: dict[str, tuple[str, str]] = field(default_factory=dict)
    _pending_trust: list[tuple[OciRegistry, Anchor]] = field(default_factory=list)

    # -- servers --------------------------------------------------------------

    def registry(self, name: str, *, referrers_api: bool = True) -> OciRegistry:
        server = OciRegistry(name, referrers_api=referrers_api)
        self.allow(server)
        return server

    def blob_host(self, registry: OciRegistry) -> BlobHost:
        server = BlobHost(registry)
        self.allow(server)
        return server

    def allow(self, server) -> None:
        """Let the CLI child reach *server* through the loopback network guard."""
        self.servers.append(server)
        ports = [p for p in self.world.env.get("APM_TEST_LOOPBACK_PORTS", "").split(",") if p]
        self.world.env["APM_TEST_LOOPBACK_PORTS"] = ",".join([*ports, str(server.port)])

    def close(self) -> None:
        for server in self.servers:
            server.close()

    def reset_logs(self) -> None:
        for server in self.servers:
            server.reset_log()

    # -- content ---------------------------------------------------------------

    def publish(
        self,
        registry: OciRegistry,
        artifact: Artifact | None = None,
        *,
        signer: Signer | None = None,
        tag: str | None = NGC_TAG,
        forged: bool = False,
    ) -> Artifact:
        """Push *artifact* (default the NGC skill), signed by *signer* unless None."""
        artifact = artifact or self.artifact
        registry.push(NGC_REPOSITORY, artifact, tag=tag)
        if signer is not None:
            reference = f"{registry.authority}/{NGC_REPOSITORY}"
            referrer = signer.cosign_referrer(artifact, reference, forged=forged)
            registry.push(NGC_REPOSITORY, referrer)
        return artifact

    def spec(self, registry: OciRegistry | None = None, digest: str | None = None) -> str:
        registry = registry or self.origin
        return f"oci://{registry.authority}/{NGC_REPOSITORY}:{NGC_TAG}@{digest or self.artifact.digest}"

    # -- user and project configuration (CLI) ----------------------------------

    def key_path(self, signer: Signer) -> Path:
        return signer.write_public_key(self.keys_dir)

    @staticmethod
    def trust_glob(registry: OciRegistry) -> str:
        return f"{registry.authority}/nvidia/skills/*"

    def trust(self, registry: OciRegistry | None = None, anchor: Anchor | None = None) -> None:
        """Trust *anchor* (default: the publisher key) for *registry*'s skills (the owner
        twin at once, the CLI's ``apm trust add`` before the next install)."""
        registry = registry or self.origin
        anchor = anchor or Anchor.key(self.key_path(self.publisher))
        self.trusted.append((registry, anchor))
        self._pending_trust.append((registry, anchor))

    def _run_pending_trust(self) -> None:
        while self._pending_trust:
            registry, anchor = self._pending_trust.pop(0)
            argv = trust_argv(self.trust_glob(registry), anchor)
            result = driver.run(self.world, argv)
            self.trust_results.append(result)
            assert result.returncode == 0, (
                f"CONTRACT: apm {' '.join(argv)} must record the trust rule: {_evidence(result)}"
            )

    def declare(self, spec: str | None = None) -> OciReference:
        spec = spec or self.spec()
        manifest = self.world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["targets"] = list(TARGETS)
        data.setdefault("dependencies", {})["apm"] = [spec]
        manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        self.declared = parse_oci_reference(spec)
        return self.declared

    def configure(
        self,
        *,
        mirrors: Mapping[str, Sequence[str]] | None = None,
        fallback: bool | None = None,
        status: OciRegistry | None | bool = False,
        on_unknown: str | None = None,
    ) -> None:
        """Merge the cell's settings into ``$APM_HOME/oci.yml``; ``status=None`` drops the source."""
        if mirrors is not None:
            self.mirrors = {k: list(v) for k, v in mirrors.items()}
        if fallback is not None:
            self.fallback = fallback
        if status is not False:
            self.status_registry = status
        if on_unknown is not None:
            self.on_unknown = on_unknown
        for signer in (self.publisher, self.operator):
            material = self.world.apm_home / TRUST_MATERIAL / "keys"
            material.mkdir(parents=True, exist_ok=True)
            (material / signer.fingerprint.split(":", 1)[1]).write_bytes(signer.public_pem)
        path = self.world.apm_home / OCI_SETTINGS_FILE
        current = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
        document = oci_settings_document(self, current or {})
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="ascii")

    def _sync_status_records(self) -> None:
        """Mirror the served status into ``records_dir`` (an outage is a missing file)."""
        if STATUS_VIA != "records_dir":
            return
        root = self.world.apm_home / STATUS_RECORDS_DIR
        if root.exists():
            shutil.rmtree(root)
        registry = self.status_registry
        digest = self.declared.digest if self.declared else None
        body = registry.status_body(digest) if registry is not None and digest else None
        if body is not None:
            root.mkdir(parents=True)
            (root / f"{digest.split(':', 1)[1]}.json").write_bytes(body)

    # -- CLI and owner -----------------------------------------------------------

    def install(self, *flags: str, preload: str | None = None, report: bool = True) -> OciRun:
        """Run ``apm install``; with *report*, ask for the outcome report (``-o``)."""
        self._run_pending_trust()
        self._sync_status_records()
        outcomes = self.world.project / REPORT_FILE
        outcomes.unlink(missing_ok=True)
        self.reset_logs()
        asked = ("-o", REPORT_FILE) if report else ()
        result = driver.run(self.world, [*INSTALL, *flags, *asked], preload=preload)
        text = outcomes.read_text(encoding="utf-8") if outcomes.is_file() else ""
        return OciRun(result, dependency_entries(text))

    def owner(
        self,
        *,
        overrides: Iterable[Override] = (),
        offline: bool = False,
        reference: OciReference | None = None,
    ) -> Verdict:
        """The owner's verdict for the declared dependency, in-process, same harness state."""
        reference = reference or self.declared
        settings = OciSettings(
            trust_rules=[anchor.rule(self.trust_glob(r)) for r, anchor in self.trusted],
            public_keys={
                fp: pem for _r, anchor in self.trusted for fp, pem in anchor.material()[0].items()
            },
            anchor_certs=tuple(der for _r, a in self.trusted for der in a.material()[1]),
            status_source=self._status_source(),
            status_store=self.owner_store,
            status_policy=StatusPolicy(self.on_unknown),
            status_verify=self._verify_status,
            mirrors={k: tuple(v) for k, v in self.mirrors.items()},
            fallback_to_origin=self.fallback,
            overrides=tuple(overrides),
            offline=offline,
            credentials=_StaticCredentials(self.credentials),
        )
        problem = None
        self.owner_store.discard_pending()
        if settings.trust_rules:
            from datetime import UTC, datetime

            decision = check_status(
                settings.status_source,
                reference.origin,
                reference.digest,
                store=self.owner_store,
                now=datetime.now(UTC),
                policy=settings.status_policy,
                verify=self._verify_status,
                offline=offline,
            )
            problem = decision.problem.value if decision.problem else None
        try:
            fetched = fetch_verified(reference, settings)
        except OciError as exc:
            verdict = Verdict(exc.outcome.value, exc.pilot_code, problem)
        else:
            if fetched.override is not None:
                verdict = Verdict(OciOutcome.OVERRIDE_RECORDED.value, "override-recorded", problem)
            else:
                verdict = Verdict(OciOutcome.OK.value, fetched.status.pilot_code, problem)
        # Like the CLI (Law C, QL G): good status records persist only when the install commits.
        if verdict.allowed:
            self.owner_store.commit()
        else:
            self.owner_store.discard_pending()
        self.reset_logs()
        return verdict

    @property
    def status_url(self) -> str:
        return self.status_url_override or self.status_registry.status_url_template

    def _status_source(self) -> JsonStatusSource | None:
        registry = self.status_registry
        if registry is None:
            return None

        def fetch(_origin: str, digest: str) -> bytes | None:
            url = self.status_url.format(digest=digest)
            parts = urllib.parse.urlsplit(url)
            if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
                raise StatusEndpointRejected(f"{url}: HTTPS only")
            try:
                with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310 - loopback
                    return response.read()
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return None
                raise StatusUnavailable(f"HTTP {exc.code}") from None
            except OSError as exc:
                raise StatusUnavailable(str(exc)) from None

        return JsonStatusSource(fetch)

    def _verify_status(self, authority: str, payload: bytes, signature: bytes) -> bool:
        signer = {"publisher": self.publisher, "operator": self.operator}.get(authority)
        return signer is not None and signer.verify(payload, signature)

    # -- observation ----------------------------------------------------------------

    def snapshot(self) -> ArtifactSnapshotSet:
        return ArtifactSnapshotSet.capture({"project": self.world.project, "home": self.world.home})

    def lock_rows(self) -> list[dict]:
        path = self.world.project / "apm.lock.yaml"
        if not path.is_file():
            return []
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        rows = data.get("dependencies") or []
        return [row for row in rows if isinstance(row, dict)]

    def lock_version(self) -> str | None:
        path = self.world.project / "apm.lock.yaml"
        if not path.is_file():
            return None
        return str((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("lockfile_version"))

    def wipe_outputs(self) -> None:
        """A clean CI checkout: apm.yml and apm.lock.yaml only (outputs gitignored)."""
        for relative in ("apm_modules", *skill_roots()):
            target = self.world.project / relative
            if target.exists():
                shutil.rmtree(target)


class _StaticCredentials:
    def __init__(self, pairs: Mapping[str, tuple[str, str]]) -> None:
        self._pairs = dict(pairs)

    def get(self, registry: str) -> tuple[str, str] | None:
        return self._pairs.get(registry)


def skill_roots() -> tuple[str, ...]:
    """Project-relative skill folders of TARGETS, from KNOWN_TARGETS (never hardcoded)."""
    roots = []
    for name in TARGETS:
        target = KNOWN_TARGETS[name]
        skills = target.primitives["skills"]
        base = skills.deploy_root or target.root_dir
        roots.append(f"{base}/{skills.subdir}")
    return tuple(dict.fromkeys(roots))


def second_client(cell: OciCell, world: World, tmp: Path) -> OciCell:
    """Another machine: *cell*'s apm.yml and lockfile, the same trust and status
    source, the same registries, and none of its local state (no override)."""
    twin = OciCell(
        world=world,
        origin=cell.origin,
        publisher=cell.publisher,
        operator=cell.operator,
        artifact=cell.artifact,
        keys_dir=tmp / "keys",
        owner_store=StatusStore(tmp / "owner-status"),
        credentials=dict(cell.credentials),
    )
    for server in cell.servers:
        twin.allow(server)
    for name in ("apm.yml", "apm.lock.yaml"):
        source = cell.world.project / name
        if source.is_file():
            (world.project / name).write_bytes(source.read_bytes())
    twin.declared = cell.declared
    for registry, anchor in cell.trusted:
        twin.trust(registry, anchor)
    twin.configure(mirrors=cell.mirrors, fallback=cell.fallback, status=cell.status_registry)
    return twin


def start(world: World, tmp: Path, *, referrers_api: bool = True, signed: bool = True) -> OciCell:
    """An origin registry serving the NGC skill (signed by the publisher) at tag 0.1.0."""
    origin = OciRegistry("origin", referrers_api=referrers_api)
    cell = OciCell(
        world=world,
        origin=origin,
        publisher=Signer("publisher"),
        operator=Signer("operator"),
        artifact=Artifact.ngc(),
        keys_dir=tmp / "keys",
        owner_store=StatusStore(tmp / "owner-status"),
    )
    cell.allow(origin)
    cell.publish(origin, signer=cell.publisher if signed else None)
    return cell


# --------------------------------------------------------------------------- oracles


def _evidence(result: CommandResult) -> str:
    out = " ".join(f"{result.stdout}\n{result.stderr}".split())
    return f"exit {result.returncode}; output: {out[:600]}"


def reported(run: OciRun, digest: str) -> Verdict | None:
    entry = run.entry(digest)
    if entry is None:
        return None
    status = entry.get("status") if isinstance(entry.get("status"), dict) else {}
    return Verdict(str(entry.get("outcome")), entry.get("pilot_code"), status.get("problem"))


def refusal_token(outcome: str, digest: str) -> str:
    """The stable token a refused dependency's ``[x]`` line carries (CNCF pilot reads it)."""
    return f"outcome={outcome} digest={digest}"


def assert_verdict(run: OciRun, expected: Verdict, digest: str, *, problem: bool = False) -> None:
    """The CLI's per-dependency JSON and exit code say what the owner decided."""
    got = reported(run, digest)
    assert got is not None, (
        f"CONTRACT: {REPORT_FILE} (-o) reports no object for {digest[:19]} "
        f"(owner says {expected}); {run.evidence()}"
    )
    assert got.pilot_code == expected.pilot_code, (got, expected, run.evidence())
    if not expected.allowed:
        assert got.outcome == expected.outcome, (got, expected, run.evidence())
        token = refusal_token(expected.outcome, digest)
        assert token in run.result.stdout + run.result.stderr, (
            f"CONTRACT: the [x] line names {token}; {run.evidence()}"
        )
    if problem:
        assert got.problem == expected.problem, (got, expected, run.evidence())
    assert run.result.returncode == expected.exit_code, (got, expected, run.evidence())


def project_changes(before: ArtifactSnapshotSet, after: ArtifactSnapshotSet) -> list[str]:
    """Durable project paths changed between two snapshots (bookkeeping excluded)."""
    return sorted(
        p
        for p in changed_paths(before, after)
        if p.startswith("project:")
        and p
        not in (
            "project:.gitattributes",
            f"project:{LOCAL_STATE}",
            f"project:{OUTCOMES_FILE}",
            f"project:{REPORT_FILE}",
        )
    )


def home_harness_changes(before: ArtifactSnapshotSet, after: ArtifactSnapshotSet) -> list[str]:
    """Writes into a personal harness folder (a project install never crosses scopes, I5)."""
    folders = sorted({f"home:{t.root_dir}/" for t in KNOWN_TARGETS.values() if t.root_dir})
    return sorted(p for p in changed_paths(before, after) if any(p.startswith(f) for f in folders))


def assert_nothing_written(
    cell: OciCell,
    run: OciRun,
    before: ArtifactSnapshotSet,
    expected: Verdict,
    *,
    problem: bool = False,
) -> None:
    """A refused install writes nothing: no apm_modules/, harness folder, apm.yml or lock (I7)."""
    assert_verdict(run, expected, cell.declared.digest, problem=problem)
    after = cell.snapshot()
    assert project_changes(before, after) == [], (project_changes(before, after), run.evidence())
    assert home_harness_changes(before, after) == [], run.evidence()


def cached_digests(cell: OciCell) -> set[str]:
    """``sha256:<hex>`` of every blob in the world's OCI blob cache (``oci_v1``)."""
    root = (cell.world.cache_root or Path(cell.world.env.get("APM_CACHE_DIR", ""))) / "oci_v1"
    if not root.is_dir():
        return set()
    return {f"sha256:{p.name}" for p in root.glob("*/*") if p.is_file() and len(p.name) == 64}


def assert_no_content_fetched(cell: OciCell, artifact: Artifact | None = None) -> None:
    """No registry served the config or a layer (refused before any content blob)."""
    digests = (artifact or cell.artifact).content_digests
    fetched = {
        getattr(server, "name", "blob-host"): server.blob_requests(digests)
        for server in cell.servers
        if isinstance(server, OciRegistry)
    }
    assert not any(fetched.values()), fetched


def assert_deployed(
    cell: OciCell, run: OciRun, before: ArtifactSnapshotSet, expected: Verdict
) -> None:
    """Every harness folder holds the payload; the lock records the digest (I1)."""
    reference = cell.declared
    assert_verdict(run, expected, reference.digest)
    payload = cell.artifact.payload_files()
    for root in skill_roots():
        folder = cell.world.project / root / NGC_SKILL
        found = {
            p.relative_to(folder).as_posix(): p.read_bytes()
            for p in folder.rglob("*")
            if p.is_file()
        }
        missing = sorted(set(payload) - set(found))
        wrong = sorted(k for k in set(payload) & set(found) if payload[k] != found[k])
        assert not missing and not wrong, (root, missing, wrong)
    rows = [row for row in cell.lock_rows() if row.get("source") == LOCK_SOURCE]
    assert len(rows) == 1, (cell.lock_rows(), run.evidence())
    row = rows[0]
    assert row.get("resolved_hash") == reference.digest, row
    assert row.get("resolved_url") == reference.resolved_url(), row
    version = cell.lock_version()
    assert version not in PRE_OCI_LOCKFILE_VERSIONS, f"lockfile_version {version!r}"
    deployed = set(row.get("deployed_files") or ())
    on_disk = {f"{root}/{NGC_SKILL}/{name}" for root in skill_roots() for name in payload}
    # I1: the lock names what is on disk, and every named path exists.
    assert all((cell.world.project / p.rstrip("/")).exists() for p in deployed), deployed
    assert all(
        any(path == d.rstrip("/") or path.startswith(d.rstrip("/") + "/") for d in deployed)
        for path in on_disk
    ), (sorted(deployed), sorted(on_disk))
    # The install's file writes: lock, apm_modules, both harness folders, and APM's
    # own bookkeeping (.gitignore naming apm_modules/, .apm-local/ install state).
    allowed = (
        "project:apm.lock.yaml",
        "project:apm_modules/",
        "project:.gitignore",
        f"project:{LOCAL_STATE}/",
        *(f"project:{r}/{NGC_SKILL}/" for r in skill_roots()),
    )
    extra = [
        p
        for p in project_changes(before, cell.snapshot())
        if not p.startswith(allowed) and not (cell.world.project / p[len("project:") :]).is_dir()
    ]
    assert extra == [], extra


def assert_token_stayed_at_origin(origin: OciRegistry, other: BlobHost, token: str) -> None:
    """The bearer token reached the registry origin and nothing else did (egress log)."""
    assert any(r.authorization == f"Bearer {token}" for r in origin.requests), "no token used"
    assert other.requests, "the redirect target served nothing"
    leaked = [r.path for r in other.requests if r.authorization is not None]
    assert leaked == [], leaked
    basic = [r.path for r in origin.requests if (r.authorization or "").startswith("Basic")]
    assert all(path.startswith("/token") for path in basic), basic


def assert_override_recorded(cell: OciCell, run: OciRun, code: str, reason: str) -> None:
    """One receipt (who, when, digest, why) fsync'd before activation; reported in the JSON."""
    digest = cell.declared.digest
    found = [r for r in receipts(cell.world.project) if r.get("kind") == "override"]
    assert len(found) == 1, (found, run.evidence())
    receipt = found[0]
    assert (receipt.get("code"), receipt.get("digest"), receipt.get("why")) == (
        code,
        digest,
        reason,
    ), receipt
    assert receipt.get("who") and receipt.get("when"), receipt
    written = (cell.world.project / RECEIPTS_FILE).stat().st_mtime_ns
    for root in skill_roots():
        skill = cell.world.project / root / NGC_SKILL / "SKILL.md"
        assert written <= skill.stat().st_mtime_ns, f"receipt written after {skill}"
    for name in ("apm.yml", "apm.lock.yaml"):
        assert reason not in (cell.world.project / name).read_text(encoding="utf-8"), name
    override = (run.entry(digest) or {}).get("override") or {}
    assert (override.get("code"), override.get("digest"), override.get("reason")) == (
        code,
        digest,
        reason,
    ), f"CONTRACT: {REPORT_FILE} override for {digest[:19]}: {override}"
    assert override.get("who") and override.get("when"), override
