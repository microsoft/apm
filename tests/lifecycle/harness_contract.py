"""Harness conformance contract: the promises every target is measured against.

A promise is behaviour any harness target owes, stated once. Whether it applies
to a target is a pure function of registry data, ``applies(promise, profile,
scope)``, with three verdicts: APPLIES, NOT_APPLICABLE (naming the field read)
and UNKNOWN. A predicate never compares a target name; the harness-literal guard
in ``tests/quality/test_harness_conformance.py`` scans this module for one.

A promise may cover one scope only (``scopes``), for every target alike, when
its command has no other scope; such a restriction cites ``scope_source``.

Every APPLIES cell becomes one generated obligation ``<promise>|<target>|<scope>``
(``harness_obligations``), wired into the promise engine through
``tests/lifecycle/obligation_space.py``. ``tests/quality/harness_conformance.json``
records each cell as ``required`` (a receipted lifecycle witness) or ``baseline``
(no witness yet, owned by an issue). Adding a target to ``KNOWN_TARGETS`` adds
its cells; removing it removes them, through data alone.

Promise status:

- ``live``: cells are generated and ratcheted.
- ``pending-witness``: the promise text is published; cells are not generated
  into committed artifacts until its witness lands.
- ``retired``: the id is reserved and never reused.

Source: the harness conformance contract (#3616); promises cite the CLI docs
under ``docs/src/content/docs/`` and the journey index
``tests/lifecycle/journeys/index.yaml``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

PROJECT = "project"
USER = "user"
SCOPES = (PROJECT, USER)
LANE = "harness"
STRENGTH = "e2e"

LIVE = "live"
PENDING_WITNESS = "pending-witness"
RETIRED = "retired"


class Verdict(Enum):
    APPLIES = "APPLIES"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNKNOWN = "UNKNOWN"


Result = tuple[Verdict, str]
Predicate = Callable[[Any, str], Result]

_OK: Result = (Verdict.APPLIES, "")

# Registry sources a predicate may read besides profile fields. Each is keyed
# by the capability, never by a literal target name.
REGISTRY_MCP_ADAPTER = "registry:mcp-adapter"
REGISTRY_USER_ROOT_VARIABLE = "registry:user-root-variable"
REGISTRY_NATIVE_PLUGIN_HARNESS = "registry:native-plugin-harness"
REGISTRY_AGENT_PLUGIN_HOST = "registry:agent-plugin-host"
REGISTRY_PACK_FORMAT = "registry:pack-format"


def _na(reason: str) -> Result:
    return (Verdict.NOT_APPLICABLE, reason)


def predicate(*fields: str) -> Callable[[Predicate], Predicate]:
    """Declare the registry fields a predicate reads (the field-coverage guard uses it)."""

    def decorate(function: Predicate) -> Predicate:
        function.fields = tuple(fields)  # type: ignore[attr-defined]
        return function

    return decorate


# -- registry readers ---------------------------------------------------------


def _scope_primitives(profile: Any, scope: str) -> frozenset[str]:
    if scope == PROJECT:
        return frozenset(profile.primitives)
    # Pure data: resolvers that probe the environment are not consulted.
    if not profile.user_supported:
        return frozenset()
    return frozenset(profile.primitives) - frozenset(profile.unsupported_user_primitives or ())


def _mcp_adapter(profile: Any) -> Any:
    from apm_cli.factory import ClientFactory

    return ClientFactory.adapter_class(profile.capability.name)


def _native_plugin_harness(profile: Any) -> bool:
    return bool(profile.native_plugin_settings)


def _native_plugin_owner_agrees(profile: Any) -> bool:
    from apm_cli.native_plugins.scopes import HARNESSES

    return (profile.capability.name in HARNESSES) == _native_plugin_harness(profile)


def _agent_plugin_host(profile: Any) -> bool:
    return bool(profile.hosts_agent_plugins)


def _agent_plugin_owner_agrees(profile: Any) -> bool:
    from apm_cli.copilot_plugins.capability import resolve_native_registration_capability

    admitted = resolve_native_registration_capability((profile.capability.name,)).supported
    return admitted == _agent_plugin_host(profile)


def _pack_format(profile: Any) -> bool:
    from apm_cli.marketplace.output_profiles import MARKETPLACE_OUTPUTS

    return profile.capability.name in MARKETPLACE_OUTPUTS


def _skills_root(profile: Any) -> str | None:
    mapping = profile.primitives.get("skills")
    if mapping is None:
        return None
    return f"{mapping.deploy_root or profile.root_dir}/{mapping.subdir}"


# -- predicates ---------------------------------------------------------------

_PRIMITIVE_FIELDS = (
    "primitives",
    "user_supported",
    "unsupported_user_primitives",
    "user_primitive_overrides",
    "user_root_dir",
    "user_root_resolver",
    "user_scope",
)


@predicate(*_PRIMITIVE_FIELDS)
def any_primitive(profile: Any, scope: str) -> Result:
    if _scope_primitives(profile, scope):
        return _OK
    return _na(f"no primitive at {scope} scope (primitives/user_supported)")


def has_primitive(kind: str) -> Predicate:
    @predicate(*_PRIMITIVE_FIELDS)
    def check(profile: Any, scope: str) -> Result:
        if kind in _scope_primitives(profile, scope):
            return _OK
        return _na(f"primitives lacks {kind} at {scope} scope")

    return check


def project_only(inner: Predicate) -> Predicate:
    @predicate(*inner.fields)  # type: ignore[attr-defined]
    def check(profile: Any, scope: str) -> Result:
        if scope != PROJECT:
            return _na("the command is project-scope only")
        return inner(profile, scope)

    return check


@predicate(*_PRIMITIVE_FIELDS)
def any_command_primitive(profile: Any, scope: str) -> Result:
    from apm_cli.integration.primitive_carriers import PRIMITIVE_CARRIERS

    prims = _scope_primitives(profile, scope)
    if prims & set(PRIMITIVE_CARRIERS["prompts"]):
        return _OK
    return _na("primitives lacks commands and prompts")


_COMMAND_INPUT_FORMS = frozenset({"named", "positional", ""})


@predicate(*_PRIMITIVE_FIELDS, "capability.command_inputs")
def native_command_format(profile: Any, scope: str) -> Result:
    """Commands deploy natively, ``${input:name}`` in the placeholder form the
    target expands, or kept with one warning (#6935)."""
    form = profile.capability.command_inputs
    if form not in _COMMAND_INPUT_FORMS:
        return (Verdict.UNKNOWN, f"capability.command_inputs {form!r} is no placeholder form")
    return any_command_primitive(profile, scope)


@predicate("detect_by_dir", "auto_create", "capability.detection")
def detected_by_root(profile: Any, scope: str) -> Result:
    if scope != PROJECT:
        return _na("detection is project-scope")
    detection = profile.capability.detection
    signals = bool(detection and detection.detection_signals)
    if signals != bool(profile.detect_by_dir):
        return (Verdict.UNKNOWN, "detect_by_dir and capability.detection signals disagree")
    return _OK if signals else _na("no detection signal (capability.detection)")


@predicate("capability.in_all")
def in_all(profile: Any, scope: str) -> Result:
    return _OK if profile.capability.in_all else _na("capability.in_all is False")


@predicate("capability.experimental_flag")
def gated(profile: Any, scope: str) -> Result:
    return _OK if profile.capability.experimental_flag else _na("no experimental_flag")


@predicate("capability.compile_family", "user_supported", "include_scoped_in_user_root_context")
def compiles(profile: Any, scope: str) -> Result:
    if profile.capability.compile_family is None:
        return _na("capability.compile_family is None")
    if scope == USER and not profile.user_supported:
        return _na("user_supported is False")
    return _OK


@predicate("personal_instruction_file")
def personal_instructions(profile: Any, scope: str) -> Result:
    if scope != PROJECT:
        return _na("personal instructions are project-scope")
    if not profile.personal_instruction_file:
        return _na("no personal_instruction_file")
    return _OK


@predicate(REGISTRY_MCP_ADAPTER, "mcp_json")
def mcp_adapter(profile: Any, scope: str) -> Result:
    adapter = _mcp_adapter(profile)
    if adapter is None:
        return _na("no MCP adapter declared")
    if scope == USER and not getattr(adapter, "supports_user_scope", False):
        return _na("the MCP adapter has no user scope")
    return _OK


@predicate(REGISTRY_MCP_ADAPTER, *_PRIMITIVE_FIELDS)
def no_mcp_adapter(profile: Any, scope: str) -> Result:
    if _mcp_adapter(profile) is not None:
        return _na("an MCP adapter is declared")
    return any_primitive(profile, scope)


@predicate(REGISTRY_MCP_ADAPTER)
def mcp_refuses_a_transport(profile: Any, scope: str) -> Result:
    verdict = mcp_adapter(profile, scope)
    if verdict[0] is not Verdict.APPLIES:
        return verdict
    from apm_cli.adapters.client._remote_shapes import UNSUPPORTED

    shape = getattr(_mcp_adapter(profile), "remote_shape", None)
    if shape is None:
        return (Verdict.UNKNOWN, "the MCP adapter declares no remote shape")
    if any(value is UNSUPPORTED for value in shape.url_keys.values()):
        return _OK
    return _na("the remote shape supports every transport")


@predicate("root_dir", "pack_prefixes", "governance_dirs")
def governed_root(profile: Any, scope: str) -> Result:
    if scope != PROJECT:
        return _na("governed roots are project-scope")
    if profile.governance_dirs:
        return _OK
    return _OK if profile.primitives and profile.root_dir.startswith(".") else _na("no static root")


@predicate("pack_prefixes", "pack_cross_map")
def packs(profile: Any, scope: str) -> Result:
    if scope != PROJECT:
        return _na("pack is project-scope")
    if not profile.pack_prefixes:
        mapped = "maps foreign bundle paths only" if profile.pack_cross_map else "no pack_cross_map"
        return _na(f"pack_prefixes is empty; {mapped}")
    if not profile.pack_cross_map:
        return (Verdict.UNKNOWN, "pack_prefixes without a pack_cross_map")
    return _OK


@predicate("user_supported")
def listed(profile: Any, scope: str) -> Result:
    if scope == USER and not profile.user_supported:
        return _na("user_supported is False")
    return _OK


@predicate("capability.explicit_only", "capability.experimental_flag", "capability.meta_target")
def initialisable(profile: Any, scope: str) -> Result:
    if scope != PROJECT:
        return _na("init is project-scope")
    capability = profile.capability
    if capability.explicit_only or capability.experimental_flag or capability.meta_target:
        return _na("explicit_only, experimental or meta target")
    return _OK


@predicate(*_PRIMITIVE_FIELDS)
def user_scope_primitive(profile: Any, scope: str) -> Result:
    if scope != USER:
        return _na("user-scope promise")
    return any_primitive(profile, scope)


@predicate("user_supported", "user_root_resolver", REGISTRY_USER_ROOT_VARIABLE)
def user_links(profile: Any, scope: str) -> Result:
    if scope != USER:
        return _na("user-scope promise")
    if not profile.user_supported:
        return _na("user_supported is False")
    from apm_cli.integration.targets import USER_ROOT_VARIABLES

    if profile.user_root_resolver is None and profile.capability.name not in USER_ROOT_VARIABLES:
        return _na("no user root resolver or root variable")
    return _OK


@predicate("trust_hint")
def trust_hint(profile: Any, scope: str) -> Result:
    if scope != PROJECT:
        return _na("the trust hint is project-scope")
    return _OK if getattr(profile, "trust_hint", None) else _na("trust_hint is unset")


@predicate("native_plugin_settings", REGISTRY_NATIVE_PLUGIN_HARNESS)
def native_plugin_harness(profile: Any, scope: str) -> Result:
    if not _native_plugin_owner_agrees(profile):
        return (Verdict.UNKNOWN, "native_plugin_settings and the native plugin owner disagree")
    return _OK if _native_plugin_harness(profile) else _na("native_plugin_settings is unset")


@predicate("hosts_agent_plugins", REGISTRY_AGENT_PLUGIN_HOST)
def agent_plugin_host(profile: Any, scope: str) -> Result:
    if not _agent_plugin_owner_agrees(profile):
        return (Verdict.UNKNOWN, "hosts_agent_plugins and the admission owner disagree")
    return _OK if _agent_plugin_host(profile) else _na("hosts_agent_plugins is False")


@predicate("hosts_agent_plugins", REGISTRY_AGENT_PLUGIN_HOST, *_PRIMITIVE_FIELDS)
def agent_plugin_refused(profile: Any, scope: str) -> Result:
    if _agent_plugin_host(profile):
        return _na("an Agent Plugins host")
    return any_primitive(profile, scope)


@predicate("native_plugin_settings", REGISTRY_NATIVE_PLUGIN_HARNESS, *_PRIMITIVE_FIELDS)
def split_plugin(profile: Any, scope: str) -> Result:
    if scope == PROJECT and _native_plugin_harness(profile):
        return _na("a native plugin harness at project scope")
    return any_primitive(profile, scope)


def _shares_root_with_a_native_harness(profile: Any, registry: Mapping[str, Any]) -> bool:
    root = _skills_root(profile)
    return root is not None and any(
        other is not profile and _native_plugin_harness(other) and _skills_root(other) == root
        for other in registry.values()
    )


@predicate("native_plugin_settings", REGISTRY_NATIVE_PLUGIN_HARNESS, *_PRIMITIVE_FIELDS)
def split_overlap(profile: Any, scope: str) -> Result:
    if scope != PROJECT or _native_plugin_harness(profile):
        return _na("not a split target at project scope")
    from apm_cli.integration.targets import KNOWN_TARGETS

    if _shares_root_with_a_native_harness(profile, KNOWN_TARGETS):
        return _OK
    return _na("its skills root is not shared with a native plugin harness")


@predicate(
    "hosts_agent_plugins",
    "native_plugin_settings",
    REGISTRY_AGENT_PLUGIN_HOST,
    REGISTRY_NATIVE_PLUGIN_HARNESS,
)
def plugin_route(profile: Any, scope: str) -> Result:
    if _agent_plugin_host(profile) or _native_plugin_harness(profile):
        return _OK
    return _na("no plugin route")


def uncarried_kinds(profile: Any, scope: str) -> tuple[str, ...]:
    """The package primitive kinds *profile* cannot carry at *scope*, sorted.

    The carry-equivalence owner decides (integration.primitive_carriers); this
    only narrows the profile's primitives to *scope* first.
    """
    from apm_cli.integration.primitive_carriers import PRIMITIVE_CARRIERS, uncarried_primitives

    keep = _scope_primitives(profile, scope)
    scoped = dataclasses.replace(
        profile, primitives={k: v for k, v in profile.primitives.items() if k in keep}
    )
    return uncarried_primitives(scoped, PRIMITIVE_CARRIERS)


@predicate(
    "primitives", "user_supported", "unsupported_user_primitives", "capability.compile_family"
)
def partial_primitives(profile: Any, scope: str) -> Result:
    if scope == USER and not profile.user_supported:
        return _na("user_supported is False")
    if uncarried_kinds(profile, scope):
        return _OK
    return _na("carries every package primitive kind (integration.primitive_carriers)")


@predicate(REGISTRY_PACK_FORMAT)
def pack_format(profile: Any, scope: str) -> Result:
    return _OK if _pack_format(profile) else _na("no pack format")


# -- promises -----------------------------------------------------------------


@dataclass(frozen=True)
class Promise:
    id: str
    commands: str
    text: str
    applies_when: Predicate | None
    source: str
    oracle: str
    status: str = LIVE
    # An open issue that owns a feature the promise measures; a cell of such a
    # promise may be exempt from a harness zero baseline (see ``exemption_allowed``).
    feature_issue: str | None = None
    # Scopes the promise itself covers, for every target alike. A restriction is a
    # property of the command, never of a harness, so it must cite its source.
    scopes: tuple[str, ...] = SCOPES
    scope_source: str = ""

    def __post_init__(self) -> None:
        unknown = set(self.scopes) - set(SCOPES)
        if unknown or not self.scopes:
            raise ValueError(f"{self.id}: scopes {self.scopes!r} must be a subset of {SCOPES}")
        if set(self.scopes) != set(SCOPES) and not self.scope_source.strip():
            raise ValueError(f"{self.id}: a scope restriction needs a scope_source citation")

    @property
    def fields(self) -> tuple[str, ...]:
        return tuple(getattr(self.applies_when, "fields", ()))


_CLI = "docs/src/content/docs/reference/cli"

PROMISES: tuple[Promise, ...] = (
    Promise(
        "HC-DETECT-01",
        "targets, install",
        "A project carrying the target's detection signal reports the target as active, and one without it reports it inactive.",
        detected_by_root,
        f"{_CLI}/targets.md; J09",
        "apm targets --json active flag; install writes under the root",
    ),
    Promise(
        "HC-ALL-01",
        "install, update, compile",
        "--target all includes the target.",
        in_all,
        f"{_CLI}/install.md; J01",
        "lock deployed_files include the target's paths",
    ),
    Promise(
        "HC-GATE-01",
        "install, update, compile",
        "An experimental target is refused until its flag is enabled, and nothing is written.",
        gated,
        f"{_CLI}/experimental.md",
        "exit != 0; no file under the root",
    ),
    Promise(
        "HC-DEPLOY-01.skills",
        "install",
        "Each skill deploys to the target's skills path at the scope and is recorded in the lock.",
        has_primitive("skills"),
        f"{_CLI}/install.md; J04, J10",
        "SKILL.md under the skills root; lock deployed_files",
    ),
    Promise(
        "HC-DEPLOY-01.commands",
        "install",
        "Each command or prompt deploys in the target's native format and path.",
        native_command_format,
        f"{_CLI}/install.md",
        "file path and frontmatter; lock row",
    ),
    Promise(
        "HC-DEPLOY-01.agents",
        "install",
        "Each agent deploys in the target's native agent format and path.",
        has_primitive("agents"),
        f"{_CLI}/install.md",
        "file path and format; lock row",
    ),
    Promise(
        "HC-DEPLOY-01.instructions",
        "install",
        "Each instruction deploys in the target's native rules format.",
        has_primitive("instructions"),
        f"{_CLI}/install.md",
        "file path and frontmatter; lock row",
    ),
    Promise(
        "HC-DEPLOY-01.hooks",
        "install, uninstall",
        "Hooks merge into the target's hook config behind executable approval, and uninstall removes only APM's entries.",
        has_primitive("hooks"),
        f"{_CLI}/install.md; {_CLI}/approve.md; E02",
        "hook entries; user entries preserved",
    ),
    Promise(
        "HC-DEPLOY-02",
        "install",
        "A second install with nothing changed writes nothing.",
        any_primitive,
        f"{_CLI}/install.md; J01",
        "empty filesystem delta; lock bytes unchanged",
    ),
    Promise(
        "HC-UPDATE-01",
        "update",
        "Update replaces deployed content with the new version and leaves no stale file.",
        any_primitive,
        f"{_CLI}/update.md; J07",
        "bytes changed; no stale path; lock row updated",
    ),
    Promise(
        "HC-UNINSTALL-01",
        "uninstall",
        "Uninstall removes every file the package deployed for the target and its lock rows, and nothing else.",
        any_primitive,
        f"{_CLI}/uninstall.md; J08",
        "removed set equals recorded set; foreign files intact",
    ),
    Promise(
        "HC-PRUNE-01",
        "prune",
        "Prune removes target files of packages absent from the resolved graph and keeps the rest.",
        project_only(any_primitive),
        f"{_CLI}/prune.md; J08",
        "orphans absent; lock rows gone",
    ),
    Promise(
        "HC-LOCK-01",
        "lock, install --frozen",
        "The lock records every deployed target file, and --frozen reproduces exactly the locked set without rewriting a file.",
        any_primitive,
        f"{_CLI}/install.md; J02, J03",
        "tree digest equal on a fresh clone",
    ),
    Promise(
        "HC-ISOLATE-01",
        "install, update, uninstall",
        "Operating on the target never creates, edits or deletes another target's root.",
        any_primitive,
        f"{_CLI}/install.md; J09",
        "other roots byte-identical",
    ),
    Promise(
        "HC-TARGETCHANGE-01",
        "install",
        "Adding or removing the target from the project's targets deploys or retires only its files.",
        project_only(any_primitive),
        "docs/src/content/docs/consumer/choose-harnesses.mdx; J09",
        "files and lock rows of the target only",
    ),
    Promise(
        "HC-COMPILE-01",
        "compile",
        "Compile emits the target's compile-family context file at the scope.",
        compiles,
        f"{_CLI}/compile.md; P01, J09",
        "context file with compiled sections",
    ),
    Promise(
        "HC-COMPILE-02",
        "compile",
        "For a developer whose team does not declare the target, compile writes the team's instructions into an APM-marked section of the target's personal instruction file, kept out of git, and never into a team file.",
        personal_instructions,
        "docs/src/content/docs/consumer/choose-harnesses.mdx; #6672",
        "the section in the personal file; its exclude line; team files byte-identical",
        status=PENDING_WITNESS,
        scopes=(PROJECT,),
        scope_source="#6672: personal instructions belong to one checkout",
    ),
    Promise(
        "HC-USER-01",
        "install -g, update -g, uninstall -g",
        "User-scope commands deploy under the target's user root, honour its root variable when declared, and never touch the project.",
        user_scope_primitive,
        "docs/src/content/docs/reference/environment-variables.md; J10",
        "files under the user root; project unchanged",
    ),
    Promise(
        "HC-MCP-01",
        "install --mcp, uninstall",
        "MCP servers are written to the target's MCP config at each supported scope; user-owned servers are preserved; uninstall removes only APM-owned servers.",
        mcp_adapter,
        f"{_CLI}/mcp.md; J06, J10",
        "config entries present or absent; user entries preserved",
    ),
    Promise(
        "HC-MCP-02",
        "install --mcp",
        "A target with no MCP support names the skipped servers and writes no MCP file for it.",
        no_mcp_adapter,
        f"{_CLI}/mcp.md",
        "one diagnostic naming the server; no MCP file",
    ),
    Promise(
        "HC-MCP-03",
        "install --mcp",
        "A malformed MCP config file is refused and left byte-identical.",
        mcp_adapter,
        f"{_CLI}/mcp.md",
        "file bytes unchanged; diagnostic",
    ),
    Promise(
        "HC-MCP-04",
        "install --mcp",
        "A remote transport the target cannot load is skipped with one visible warning and not claimed.",
        mcp_refuses_a_transport,
        f"{_CLI}/mcp.md",
        "no entry; one [!] line; no lock claim",
    ),
    Promise(
        "HC-MCP-05",
        "install --mcp, install -g",
        "An MCP env or header value is written in the target's documented reference form; no value read from the host environment is written to a config the target can reference by name; a dependency-declared value with the target's exec prefix is refused by name.",
        mcp_adapter,
        f"{_CLI}/mcp.md",
        "sentinel absent from every written file; refusal names server and key; root literal byte-identical",
        status=PENDING_WITNESS,
    ),
    Promise(
        "HC-AUDIT-01",
        "audit, audit --ci",
        "Audit reports drift of deployed target files, and the printed remediation restores a clean result.",
        project_only(any_primitive),
        f"{_CLI}/audit.md; J03",
        "exit 1 then 0 after remediation",
    ),
    Promise(
        "HC-AUDIT-02",
        "audit",
        "Audit scans every registered primitive surface of the target for hidden Unicode.",
        any_primitive,
        f"{_CLI}/audit.md; J12",
        "finding for a planted file on each surface",
    ),
    Promise(
        "HC-POLICY-01",
        "install, audit --ci, policy",
        "Files under the target's project root are governed: unmanaged files are surfaced and the verdict record covers the root.",
        governed_root,
        f"{_CLI}/policy.md; E01",
        "verdict inputs include the root",
    ),
    Promise(
        "HC-PACK-01",
        "pack, install <bundle>",
        "A packed bundle carries the target's deployed files, and a bundle install deploys them back for the target.",
        packs,
        f"{_CLI}/pack.md; P02, J11",
        "bundle members; deployed tree after bundle install",
    ),
    Promise(
        "HC-INVENTORY-01",
        "deps list, deps tree",
        "deps attributes deployed files to the target.",
        any_primitive,
        f"{_CLI}/deps.md; J14",
        "rows name the target",
    ),
    Promise(
        "HC-TARGETS-01",
        "targets",
        "apm targets lists the target with its status and project deploy directory.",
        listed,
        f"{_CLI}/targets.md; J09",
        "--json row status and deploy_dir equal the profile root",
        scopes=(PROJECT,),
        scope_source=f"{_CLI}/targets.md: apm targets resolves the current project; no -g form",
    ),
    Promise(
        "HC-INIT-01",
        "init",
        "init --target records the target in apm.yml, and the interactive picker offers it.",
        initialisable,
        f"{_CLI}/init.md; J01, J15",
        "apm.yml targets; picker choices",
    ),
    Promise(
        "HC-DOCTOR-01",
        "doctor",
        "Doctor lists each harness that has a pack format and says qualified only with a matching load receipt, otherwise packed, not qualified.",
        pack_format,
        "#3297; docs/src/content/docs/reference/cli/doctor.md",
        "doctor format-coverage row per harness and scope equals the receipt set",
        feature_issue="#3297",
    ),
    Promise(
        "HC-TRUST-01",
        "install",
        "Where the harness gates project resources behind its own trust, install prints one hint and never writes the harness's trust state.",
        trust_hint,
        f"{_CLI}/install.md",
        "one [i] line; harness trust state untouched",
    ),
    Promise(
        "HC-LINK-01",
        "install -g, update -g, uninstall -g, prune",
        "User-scope commands write and remove through user-owned links under a harness root only, refuse a foreign link by name, and delete nothing at an unverified target.",
        user_links,
        "docs/src/content/docs/reference/environment-variables.md",
        "deleted outside the deploy root is empty; refusal names the link",
        status=PENDING_WITNESS,
    ),
    Promise(
        "HC-PLUGIN-01.host",
        "install",
        "An Agent Plugins dependency is activated natively on a host target.",
        agent_plugin_host,
        "docs/src/content/docs/consumer/install-plugins.md",
        "settings keys; lock native_plugin",
    ),
    Promise(
        "HC-PLUGIN-01.refuse",
        "install",
        "An Agent Plugins dependency is skipped on any other target with one diagnostic naming it, never silently.",
        agent_plugin_refused,
        "docs/src/content/docs/consumer/install-plugins.md",
        "no file; one diagnostic",
    ),
    Promise(
        "HC-PLUGIN-01.dryrun",
        "install --dry-run",
        "install --dry-run reports the same per-dependency decision for an Agent Plugins dependency the target skips, beside an ordinary dependency, and changes no file.",
        agent_plugin_refused,
        "docs/src/content/docs/specs/openapm-v0.1.md#req-tg-011",
        "plugin reported skipped; ordinary dep reported install; snapshot unchanged",
    ),
    Promise(
        "HC-PLUGIN-02",
        "install, uninstall",
        "A Claude-format plugin is natively activated through the target's documented settings keys.",
        native_plugin_harness,
        "docs/src/content/docs/consumer/install-plugins.md",
        "settings keys; plugin root; lock native_plugin",
    ),
    Promise(
        "HC-PLUGIN-03",
        "install",
        "A Claude-format plugin is split into the target's primitives when the target has no native route.",
        split_plugin,
        "docs/src/content/docs/consumer/install-plugins.md",
        "primitive files; diagnostic",
    ),
    Promise(
        "HC-PLUGIN-03.overlap",
        "install",
        "When the target's skills root is shared with a native plugin harness that loads the same plugin, the plugin's skills are not deployed twice into that root.",
        split_overlap,
        "docs/src/content/docs/consumer/install-plugins.md",
        "one copy of each skill under the shared root",
    ),
    Promise(
        "HC-PLUGIN-04",
        "install",
        "A target is a native plugin host or plugin-settings writer only when a vendor doc cited in its registry entry documents that route.",
        plugin_route,
        "docs/src/content/docs/consumer/install-plugins.md",
        "registry citation present for every flagged entry",
        status=PENDING_WITNESS,
    ),
    Promise(
        "HC-UNSUP-01",
        "install",
        "A package primitive the target cannot carry is reported, never silently dropped.",
        partial_primitives,
        f"{_CLI}/install.md",
        "[!] line naming the primitive; no file",
    ),
)

# Reserved ids; never reused.
RETIRED_IDS: Mapping[str, str] = {}

# Fields that only affect display or identity; no promise needs to read them.
IRRELEVANT_FIELDS: Mapping[str, str] = {
    "capability": "container of the capability fields",
    "capability.name": "identity",
    "capability.aliases": "identity",
    "capability.description": "display",
    "capability.primitive_profile": "identity: the key mapping a capability to its profile",
    "hooks_config_display": "display",
    "resolved_deploy_root": "identity: the scoped copy of root_dir",
    "scope_invariant_resolver": "identity: resolver bookkeeping",
}

# Fields that change written files or the lock and still need a predicate. The
# set may only shrink: the guard pins it exactly.
PREDICATE_PENDING_FIELDS: Mapping[str, str] = {
    "generated_files": "owned generated files",
    "user_hook_home_reference": "user hooks and home references",
    "external_locator_encoder": "lock locator round-trip",
    "external_locator_decoder": "lock locator round-trip",
    "lockfile_uri_schemes": "lock locator round-trip",
    "capability.mcp_only": "MCP-only targets",
    "capability.commands": "commands that accept the target",
    "capability.runtimes": "runtime binding of the target",
    "capability.accepts_agent_skills_packages": "Agent Skills package admission",
}


# Profile fields a predicate reads that a pending registry change adds; until
# then the predicate answers NOT_APPLICABLE for every target.
FORWARD_FIELDS: frozenset[str] = frozenset()


def promises(*, status: str | None = None) -> tuple[Promise, ...]:
    return tuple(p for p in PROMISES if status is None or p.status == status)


def promise(promise_id: str) -> Promise:
    for item in PROMISES:
        if item.id == promise_id:
            return item
    raise KeyError(promise_id)


def applies(item: Promise, profile: Any, scope: str) -> Result:
    """The three-state applicability verdict of *item* for *profile* at *scope*."""
    if item.applies_when is None:
        return (Verdict.UNKNOWN, "no predicate")
    if scope not in item.scopes:
        return _na(f"promise covers {', '.join(item.scopes)} scope only ({item.scope_source})")
    try:
        return item.applies_when(profile, scope)
    except Exception as exc:  # a predicate that cannot read its data is UNKNOWN
        return (Verdict.UNKNOWN, f"{type(exc).__name__}: {exc}")


def _registry(registry: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if registry is not None:
        return registry
    from apm_cli.integration.targets import KNOWN_TARGETS

    return KNOWN_TARGETS


def cell_id(promise_id: str, target: str, scope: str) -> str:
    return f"{promise_id}|{target}|{scope}"


def verdicts(registry: Mapping[str, Any] | None = None) -> dict[str, Result]:
    """Every live promise x target x scope verdict, keyed by cell id."""
    out: dict[str, Result] = {}
    for item in promises(status=LIVE):
        for name, profile in sorted(_registry(registry).items()):
            for scope in SCOPES:
                out[cell_id(item.id, name, scope)] = applies(item, profile, scope)
    return out


def harness_obligations(registry: Mapping[str, Any] | None = None) -> dict[str, tuple[str, str]]:
    """Every APPLIES cell of a live promise -> (required strength, lane)."""
    return {
        key: (STRENGTH, LANE)
        for key, (verdict, _) in verdicts(registry).items()
        if verdict is Verdict.APPLIES
    }


def applicable(promise_id: str, scope: str | None = None) -> list[tuple[str, str]]:
    """(target, scope) pairs a promise applies to; the only source of suite parameters."""
    item = promise(promise_id)
    return [
        (name, s)
        for name, profile in sorted(_registry(None).items())
        for s in SCOPES
        if (scope is None or s == scope) and applies(item, profile, s)[0] is Verdict.APPLIES
    ]


def profile_fields(registry: Mapping[str, Any] | None = None) -> frozenset[str]:
    """Every TargetProfile and capability field name, capability fields prefixed."""
    profile = next(iter(_registry(registry).values()))
    names = {f.name for f in dataclasses.fields(profile)}
    names |= {f"capability.{f.name}" for f in dataclasses.fields(profile.capability)}
    return frozenset(names)


def claimed_fields() -> frozenset[str]:
    return frozenset(field for item in PROMISES for field in item.fields)


def unclaimed_fields(registry: Mapping[str, Any] | None = None) -> list[str]:
    """Profile fields no predicate reads and no exemption list names."""
    covered = claimed_fields() | set(IRRELEVANT_FIELDS) | set(PREDICATE_PENDING_FIELDS)
    return sorted(profile_fields(registry) - covered)


def exemption_allowed(promise_id: str, baseline: Iterable[str], cells: Iterable[str]) -> bool:
    """A cell may be exempt from a harness zero baseline only as a feature gap.

    Both must hold: the promise measures a feature owned by an open issue
    (``feature_issue``), and every applicable cell of the promise is in the
    baseline, so the gap belongs to the feature, not to one harness.
    """
    item = promise(promise_id)
    if item.feature_issue is None:
        return False
    prefix = f"{promise_id}|"
    own = {cell for cell in cells if cell.startswith(prefix)}
    return bool(own) and own <= set(baseline)


# -- apm list (HC-LIST-*, #5754) ------------------------------------------------
#
# One appended block: the per-harness promises of ``apm list`` (test plan
# ``list-test-plan.md`` section 1.2, QL-signed with C1-C6). Every id stays
# ``pending-witness`` until its witness in
# ``tests/lifecycle/scenarios/test_list_conformance.py`` lands with a red at the
# parent and a red under its mutation in ``tests/lifecycle/mutations/list.yaml``.
# Reader promises read the per-harness reader record (#3616), keyed like
# ``KNOWN_TARGETS``; a target without a record is UNKNOWN, never skipped.

REGISTRY_READER = "registry:reader-record"
_LIST_DOC = f"{_CLI}/list.md"
_LIST_REPORT = "#5745 design report"


def _reader_record(profile: Any) -> Any:
    from apm_cli.lens.readers.records import READERS

    record = READERS.get(profile.capability.name)
    if record is None:
        raise LookupError("no reader record for the target")
    return record


def _reader_sources(profile: Any, scope: str, kinds: frozenset[str]) -> tuple[Any, ...]:
    return tuple(
        source
        for source in _reader_record(profile).sources
        if source.scope == scope and source.kind in kinds
    )


# Reader-record fields (ruled: they join the field-coverage guard through
# ``profile_fields``). A promise that reads a source claims the fields that
# decide what the scan reads there; citations are classified below.
_SOURCE_SCAN_FIELDS = tuple(
    f"reader.sources.{name}"
    for name in (
        "scope",
        "kind",
        "path_template",
        "format",
        "keys",
        "suffixes",
        "depth",
        "walk_up",
        "anchor",
        "trust_gate",
        "tier",
        "os",
        "record_kind",
        "exclude",
        "root_owned",
        "max_bytes",
    )
)
_READER_SOURCE_FIELDS = (REGISTRY_READER, "reader.sources", *_SOURCE_SCAN_FIELDS)
_SKILL_KINDS = frozenset({"skills"})
_CONFIG_KINDS = frozenset({"settings", "mcp"})
# Order rules name the item kind (singular), sources the directory kind.
_ORDER_SKILL_KINDS = frozenset({"skill"})


@predicate(*_READER_SOURCE_FIELDS)
def reads_skills(profile: Any, scope: str) -> Result:
    if _reader_sources(profile, scope, _SKILL_KINDS):
        return _OK
    return _na(f"the reader record documents no skills source at {scope} scope")


@predicate(*_READER_SOURCE_FIELDS)
def reads_config(profile: Any, scope: str) -> Result:
    if _reader_sources(profile, scope, _CONFIG_KINDS):
        return _OK
    return _na(f"the reader record documents no settings or MCP file at {scope} scope")


@predicate(
    REGISTRY_READER, "reader.unobservable", "reader.unobservable.channel", "reader.unobservable.os"
)
def has_unobservable(profile: Any, scope: str) -> Result:
    return _OK if _reader_record(profile).unobservable else _na("no unobservable channel")


@predicate(
    REGISTRY_READER,
    "reader.order_rules",
    "reader.order_rules.kind",
    "reader.order_rules.rule",
    "reader.order_rules.ranking",
    "reader.order_rules.ties",
)
def orders_skills(profile: Any, scope: str) -> Result:
    if any(rule.kind in _ORDER_SKILL_KINDS for rule in _reader_record(profile).order_rules):
        return _OK
    return _na("the reader record documents no skills ORDER rule")


@predicate(
    REGISTRY_READER,
    "reader.sources",
    "reader.sources.scope",
    "reader.never_scan",
    "reader.is_harness",
    *_PRIMITIVE_FIELDS,
)
def undocumented_reader(profile: Any, scope: str) -> Result:
    if any(source.scope == scope for source in _reader_record(profile).sources):
        return _na(f"the reader record documents a source at {scope} scope")
    return any_primitive(profile, scope)


def _external_locators(profile: Any) -> bool:
    return bool(profile.external_locator_encoder or profile.lockfile_uri_schemes)


def file_located(inner: Predicate) -> Predicate:
    """*inner*, for a target whose deployments are files; external locators are HC-LIST-16."""

    @predicate("external_locator_encoder", "lockfile_uri_schemes", *inner.fields)  # type: ignore[attr-defined]
    def check(profile: Any, scope: str) -> Result:
        if _external_locators(profile):
            return _na("deploys through an external locator (lockfile_uri_schemes): HC-LIST-16")
        return inner(profile, scope)

    return check


@predicate("external_locator_encoder", "lockfile_uri_schemes", *_PRIMITIVE_FIELDS)
def external_located(profile: Any, scope: str) -> Result:
    if not _external_locators(profile):
        return _na("deploys files only")
    return any_primitive(profile, scope)


LIST_PROMISES: tuple[Promise, ...] = (
    Promise(
        "HC-LIST-01",
        "list",
        "Every APM-deployed item for the target at the scope is listed once, as apm <package> with state ok, at the paths the ledger recorded.",
        file_located(any_primitive),
        f"{_LIST_DOC}; {_LIST_REPORT} 3.1, 3.6",
        "json_equal @apm_locations == ledger records; @items states ok; snapshot delta empty",
    ),
    Promise(
        "HC-LIST-02",
        "list",
        "State follows the edit: an edited recorded file is modified, a deleted one missing, an extra file in an APM folder modified, and move-aside plus install ok again.",
        file_located(any_primitive),
        f"{_LIST_DOC}; {_LIST_REPORT} 2.3, 3.6",
        "json_equal @items per transition-table step",
    ),
    Promise(
        "HC-LIST-03",
        "list",
        "Each location names the target among its harnesses iff the target's reader record lists that path; a path shared by several targets is one location.",
        reads_skills,
        f"{_LIST_DOC}; {_LIST_REPORT} 3.1, 3.2, 3.7",
        "json_equal @harnesses == reader-record projection; one location per physical path",
    ),
    Promise(
        "HC-LIST-03.targets",
        "list",
        "Each APM location names the targets the ledger recorded for it, kept separate from its harnesses.",
        file_located(any_primitive),
        f"{_LIST_DOC}; {_LIST_REPORT} 9.1",
        "json_equal @targets == ledger targets per path",
    ),
    Promise(
        "HC-LIST-04",
        "list",
        "A skill placed by hand in each documented reader path of the target is listed as unrecorded and found, and never claimed by APM.",
        reads_skills,
        f"{_LIST_DOC}; {_LIST_REPORT} 3.2",
        "json_equal @foreign_locations layer unrecorded, owner none, state found; lock unchanged",
    ),
    Promise(
        "HC-LIST-05",
        "list",
        "A documented settings or MCP file that is absent is coverage absent; a malformed one is unreadable with one [!] line, and every other row is still listed.",
        reads_config,
        f"{_LIST_DOC}; {_LIST_REPORT} 3.4",
        "json_equal @coverage status; rows_equal stderr exact line; other rows equal the control world",
    ),
    Promise(
        "HC-LIST-06",
        "list",
        "An APM-installed MCP server is listed with its path, entry and content_check entry-fingerprint, and no command, argument, env, header or URL-path value appears at any verbosity.",
        mcp_adapter,
        f"{_LIST_DOC}; {_LIST_REPORT} 3.6",
        "json_equal location entry and content_check; canaries absent from stdout, stderr and JSON",
    ),
    Promise(
        "HC-LIST-07",
        "list -g",
        "apm list -g lists the target's user-scope items under its user root, honours the root variable when declared, and shows no project item.",
        file_located(any_primitive),
        f"{_LIST_DOC}; {_LIST_REPORT} 2.2; HC-USER-01",
        "json_equal @apm_locations all under the resolved user root; no project path",
        scopes=(USER,),
        scope_source=f"{_LIST_DOC}: -g reads user and system scope only ({_LIST_REPORT} 2.2)",
    ),
    Promise(
        "HC-LIST-08",
        "list -t",
        "apm list -t <target> shows exactly the items at locations the target writes or reads, and no other target's root.",
        file_located(any_primitive),
        f"{_LIST_DOC}; {_LIST_REPORT} 2.1",
        "json_equal @locations == the target's projection; other roots untouched",
    ),
    Promise(
        "HC-LIST-09",
        "list",
        "The not-visible line and not_visible[] name exactly the reader record's unobservable channels for the detected harnesses on the running OS.",
        has_unobservable,
        f"{_LIST_DOC}; {_LIST_REPORT} 3.4",
        "json_equal @not_visible == registry projection for the OS; rows_equal footer last line exact",
    ),
    Promise(
        "HC-LIST-10",
        "list -t",
        "Under a single -t, same-name copies get ORDER from the target's dated rule; with no rule, a tie or an unreadable tier ORDER is unknown, and order_rank is set only where the rule ranks the copies.",
        orders_skills,
        f"{_LIST_DOC}; {_LIST_REPORT} 3.2",
        "json_equal @order per copy vs the rule fixture",
    ),
    Promise(
        "HC-LIST-11",
        "list",
        "A plugin APM activated natively is listed as a plugin row whose configured state comes from the settings file it names; components are counted only when the plugin root enumerates them.",
        plugin_route,
        f"{_LIST_DOC}; {_LIST_REPORT} 3.1",
        "json_equal configured and evidence_source of the plugin location",
        status=PENDING_WITNESS,
    ),
    Promise(
        "HC-LIST-12",
        "list",
        "Items a personal profile deployed in this checkout are listed as personal:<name> from the checkout's record, and list never opens a saved profile definition under <APM_HOME>/profiles/<NAME>.yml.",
        project_only(file_located(has_primitive("skills"))),
        f"{_LIST_DOC}; {_LIST_REPORT} 3.2; #5745 promises 7-12; #6389",
        "json_equal @items with source personal:<name>; open probe records no open under <APM_HOME>/profiles with the definition present, deleted or unreadable",
    ),
    Promise(
        "HC-LIST-13",
        "list",
        "On a fresh clone with the lock and ledger committed and no deployed file, every APM item is listed as missing with its recorded targets, and nothing is fetched.",
        file_located(any_primitive),
        f"{_LIST_DOC}; {_LIST_REPORT} 4 S3",
        "json_equal @items all missing; zero egress; snapshot delta empty",
    ),
    Promise(
        "HC-LIST-14",
        "install, list",
        "After the target is removed from the project's targets and install runs, list shows no APM location for the target.",
        file_located(any_primitive),
        f"{_LIST_DOC}; HC-TARGETCHANGE-01",
        "json_equal @apm_locations has none under the target's roots; other targets unchanged",
    ),
    Promise(
        "HC-LIST-15",
        "list",
        "A target whose reader record documents no source at the scope still has its APM items listed from the ledger with no harness, is named once as not read, and nothing APM did not record is listed from its roots.",
        file_located(undocumented_reader),
        f"{_LIST_DOC}; {_LIST_REPORT} 3.4, 3.7",
        "json_equal @apm_locations == ledger; @harnesses empty; rows_equal footer exact Not read clause",
    ),
)

LIST_PROMISES = (
    *LIST_PROMISES,
    Promise(
        "HC-LIST-16",
        "list",
        "An item APM deployed through an external locator is listed once from the ledger, with the locator as its location and its recorded target, and nothing outside the ledger is read for it.",
        external_located,
        f"{_LIST_DOC}; {_LIST_REPORT} 3.7 (copilot-app, copilot-cowork rows)",
        "json_equal locations == ledger locators; no store opened",
        status=PENDING_WITNESS,
    ),
)

PROMISES = PROMISES + LIST_PROMISES


_READER_CLASSES: Mapping[str, str] = {
    "reader": "ReaderRecord",
    "reader.sources": "ReaderSource",
    "reader.order_rules": "OrderRule",
    "reader.unobservable": "Unobservable",
}


def reader_fields() -> frozenset[str]:
    """Every reader-record field, prefixed like the record path a predicate reads."""
    from apm_cli.lens.readers import records

    return frozenset(
        f"{prefix}.{field.name}"
        for prefix, name in _READER_CLASSES.items()
        for field in dataclasses.fields(getattr(records, name))
    )


_registry_profile_fields = profile_fields


def profile_fields(registry: Mapping[str, Any] | None = None) -> frozenset[str]:
    """Every TargetProfile and capability field, plus every reader-record field."""
    return _registry_profile_fields(registry) | reader_fields()


IRRELEVANT_FIELDS = {
    **IRRELEVANT_FIELDS,
    "reader.target": "identity: the registry key the record joins on",
    "reader.doc_checked": "citation date",
    "reader.companions": (
        "display: other readers the skill read-overlap note names (#7225); never "
        "scanned, never changes a written file or the lock"
    ),
    "reader.sources.doc_url": "citation",
    "reader.sources.doc_checked": "citation date",
    "reader.order_rules.doc_url": "citation (rule_url in the JSON)",
    "reader.order_rules.doc_checked": "citation date",
    "reader.order_rules.text": "display: the rule sentence in -v",
    "reader.unobservable.doc_url": "citation (doc_url in the JSON)",
}
