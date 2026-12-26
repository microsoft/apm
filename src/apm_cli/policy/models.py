"""Data models for CI/policy audit checks.

Provides :class:`CheckResult` and :class:`CIAuditResult` used by both
baseline checks (``ci_checks``) and policy checks (``policy_checks``).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.core.remediation import Remediation
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.policy.attribution import RuleHit
    from apm_cli.security.content_scanner import ScanFinding
    from apm_cli.security.file_scanner import CoverageEntry

# Check name -> most relevant artifact for SARIF locations.
_CHECK_ARTIFACT_MAP: dict[str, str] = {
    "generated-marking": ".gitattributes",
    "lockfile-exists": "apm.lock.yaml",
    "ref-consistency": "apm.lock.yaml",
    "deployment-ledger-owners": "apm.lock.yaml",
    "lockfile-mirror-consistent": "apm.lock.yaml",
    "deployed-files-present": "apm.lock.yaml",
    "no-orphaned-packages": "apm.lock.yaml",
    "lockfile-targets-current": "apm.lock.yaml",
    "config-consistency": "apm.lock.yaml",
    "content-integrity": "apm.lock.yaml",
    "dependency-allowlist": "apm.yml",
    "dependency-denylist": "apm.yml",
    "required-packages": "apm.yml",
    "required-packages-deployed": "apm.lock.yaml",
    "required-executable-untrusted": "apm.lock.yaml",
    "required-package-version": "apm.lock.yaml",
    "transitive-depth": "apm.lock.yaml",
    "mcp-allowlist": "apm.yml",
    "mcp-denylist": "apm.yml",
    "mcp-transport": "apm.yml",
    "mcp-registry": "apm.lock.yaml",
    "mcp-self-defined": "apm.yml",
    "mcp-pinned-version": "apm.yml",
    "mcp-trust-transitive": "apm.yml",
    "compilation-target": "apm.yml",
    "compilation-strategy": "apm.yml",
    "source-attribution": "apm.yml",
    "required-manifest-fields": "apm.yml",
    "explicit-targets": "apm.yml",
    "scripts-policy": "apm.yml",
    "unmanaged-files": "apm.yml",
    "manifest-parse": "apm.yml",
    "manifest-missing": "apm.yml",
    "removed-mcp-placeholders": "apm.yml",
}


# ── Result data classes ───────────────────────────────────────────


class PolicyRemedy(StrEnum):
    """The apm.yml edit a policy violation hint may suggest.

    The single vocabulary for install remediation hints: producers
    (``policy_checks``) pick a member and the install logger branches on
    members only. ``None`` (or anything outside this enum) means no apm.yml
    edit applies.
    """

    REMOVE = "remove"
    ADD = "add"
    PIN = "pin"
    # The reason already names its own next step (a check's ``next_step``, #6968).
    DECLARE = "declare"


@dataclass(frozen=True)
class PolicySubject:
    """One offending dependency or MCP server named by a policy check.

    ``remedy`` selects the apm.yml edit the install hint suggests:
    :attr:`PolicyRemedy.REMOVE` (the subject is declared and must go),
    :attr:`PolicyRemedy.ADD` (a required subject is missing),
    :attr:`PolicyRemedy.PIN` (the declared ref must be bounded), or ``None``
    (no apm.yml edit applies; ``reason`` carries the remediation). ``declared_by`` is the lock key of
    the direct apm.yml dependency that brings in a transitive MCP server
    (never a package display name), so the hint points at an entry the user
    can actually remove.
    """

    ref: str
    reason: str
    remedy: PolicyRemedy | None = PolicyRemedy.REMOVE
    declared_by: str | None = None


@dataclass(frozen=True)
class LocalBundleSubjects:
    """What a local bundle presents to org dependency policy (#4646).

    ``names`` are the bundle itself as ``_local/<name>``. The bundle author
    chooses that name, so it meets ``dependencies.deny`` only and never
    satisfies ``dependencies.allow``. ``packages`` are the packages the
    bundle's embedded lockfile records; they meet both lists, matched as a
    remote dependency is. Under an allow list a bundle with no ``packages``
    is refused: nothing in it can be matched against the list.
    """

    names: tuple[DependencyReference, ...]
    packages: tuple[DependencyReference, ...]


# Checks whose violation names an org policy field rather than a dependency
# (#4826): the field a violation line cites, and the edit that clears it.
POLICY_FIELD_FIXES: dict[str, tuple[str, str]] = {
    "scripts-policy": (
        "manifest.scripts: deny",
        "Remove the scripts: block from apm.yml, or ask your policy admin to allow scripts.",
    ),
    "unmanaged-files": (
        "unmanaged_files.action: deny",
        "Move or delete each listed file, or ask your policy admin to exclude it.",
    ),
    "transitive-depth": (
        "dependencies.max_depth",
        "Reduce the dependency nesting, or ask your policy admin to raise dependencies.max_depth.",
    ),
}


@dataclass(frozen=True)
class NotRun:
    """A part of what a check's name suggests that the check did not examine (#7358).

    Audit names it instead of claiming it: text prints one ``not run`` line and
    ``-f json`` lists it under the check's ``not_run``, never as passed.
    """

    subject: str
    reason: str

    def to_json(self) -> dict[str, str]:
        return {"subject": self.subject, "reason": self.reason}

    def line(self, name: str) -> str:
        """The one ``not run`` line text and SARIF print for this part of *name*."""
        return f"{name}: not run -- {self.subject}: {self.reason}"

    @classmethod
    def stop(cls, after: str, *, needs_lockfile: bool = False) -> NotRun:
        """The report-level part a stop leaves unexamined: every check after *after*."""
        reason = (
            f"{after} failed, and the remaining checks need a valid lockfile"
            if needs_lockfile
            else f"the audit stopped after {after} failed; run with --no-fail-fast to run them"
        )
        return cls("checks after the first failure", reason)


# The drift replay a cold install cache skipped (#7358).
DRIFT_REPLAY_SKIPPED = NotRun(
    "drift replay", "the install cache is not populated, so no drift was examined"
)


@dataclass
class CheckResult:
    """Result of a single CI check."""

    name: str  # e.g., "lockfile-exists"
    passed: bool
    message: str  # human-readable description
    details: list[str] = field(default_factory=list)  # individual violations
    coverage: tuple[CoverageEntry, ...] = ()
    content_findings: tuple[ScanFinding, ...] = ()
    # Structured per-dependency / per-MCP-server violations. Not serialized:
    # ``details`` stays the report contract for ``apm audit``.
    subjects: tuple[PolicySubject, ...] = ()
    # A violation downgraded to pass by ``enforcement: warn``; text output
    # still names its subjects (#3994). JSON adds ``"warned": true`` and counts it
    # in ``summary.warned`` (#6305); ``passed`` keeps its gate meaning.
    warned: bool = False
    # A WARN-level check that never fails (#3207 generated-marking): SARIF
    # reports it at level "warning"; JSON marks it warned like any warned check.
    # shared-mcp-entries is one too: it only ever warns, under any policy (#6473).
    advisory: bool = False
    # Structured advice that clears this failure, first one primary; serialized
    # by ``apm audit --format json`` as ``remediation`` and ``remediations``.
    remediations: tuple[Remediation, ...] = ()
    # One rendered catalog sentence that clears this failure, for checks whose
    # ``message`` does not already carry its remedy: text output prints it after
    # the details and SARIF appends it once, to the check's last result (#4570).
    next_step: str = ""
    # Informational lines text output prints whatever the verdict (#5472).
    # Not serialized: structured formats keep stdout machine-readable.
    notes: tuple[str, ...] = ()
    # False keeps a passing warned check out of SARIF: its owner rules it is no
    # SARIF result (stale-render, #6382).
    sarif_reportable: bool = True
    # The rule behind each violation, for ``apm audit --ci`` JSON
    # ``policy_attribution`` (#6000). Not serialized by ``to_json`` itself.
    rule_hits: tuple[RuleHit, ...] = ()
    # The policy a refusal names when it is not the selected source: the parent
    # floor that denies (#7091). Not serialized.
    rule_source: str | None = None
    # What this check did not examine (#7358); serialized as ``not_run``.
    not_run: tuple[NotRun, ...] = ()

    def violation_subjects(self) -> tuple[PolicySubject, ...]:
        """Return one :class:`PolicySubject` per violation to report.

        The single owner for turning a check into per-subject violation
        lines (install gate and install preflight). Checks that name
        dependencies or MCP servers populate ``subjects``; any other check
        yields one entry keyed by the check name (its category) with no
        apm.yml edit suggested.
        """
        field_fix = POLICY_FIELD_FIXES.get(self.name)
        if (
            self.name == "unmanaged-files"
            and self.passed
            and field_fix is not None
            and any(h.entry == "warn" for h in self.rule_hits)
        ):
            field_fix = ("unmanaged_files.action: warn", field_fix[1])
        if self.subjects:
            if field_fix is None:
                return self.subjects
            return tuple(
                replace(s, reason=f"{s.reason} ({field_fix[0]}). {field_fix[1]}")
                for s in self.subjects
            )
        reason = self.message
        if self.details:
            reason = f"{self.message}: {', '.join(self.details[:5])}"
        remedy = None
        if self.next_step:  # the install gate names the remedy audit prints (#6968)
            reason, remedy = _sentences(reason, self.next_step), PolicyRemedy.DECLARE
        if field_fix is None:
            return (PolicySubject(ref=self.name, reason=reason, remedy=remedy),)
        return (
            PolicySubject(ref=field_fix[0], reason=_sentences(reason, field_fix[1]), remedy=remedy),
        )


def _sentences(text: str, tail: str) -> str:
    """*text* then *tail* as the next sentence: a period only when *text* has no end mark."""
    return f"{text} {tail}" if text.endswith((".", "?", "!")) else f"{text}. {tail}"


def _advisory_sarif_result(check: CheckResult, text: str | None = None) -> dict:
    """One warning-level SARIF result for an advisory or warned check, on its artifact.

    The rule identity and artifact are the ones the check reports when it fails.
    """
    return {
        "ruleId": check.name,
        "level": "warning",
        "message": {"text": check.message if text is None else text},
        "locations": [
            {
                "physicalLocation": {
                    "artifactLocation": {
                        "uri": _CHECK_ARTIFACT_MAP.get(check.name, "apm.lock.yaml"),
                    },
                },
            }
        ],
    }


def _not_run_notifications(result: CIAuditResult) -> list[dict]:
    """One note-level tool execution notification per part the audit did not run (#7358).

    Not a ``results`` entry: a part that never runs would raise a standing alert.
    """
    parts = [(_REPORT_ID, gap) for gap in result.not_run]
    parts += [(check.name, gap) for check in result.checks for gap in check.not_run]
    return [
        {
            "level": "note",
            "message": {"text": gap.line(name)},
            "descriptor": {"id": name},
        }
        for name, gap in parts
    ]


# The name a report-level not-run part is printed and notified under (#7358).
_REPORT_ID = "audit"


def _coverage_incomplete(checks: list[CheckResult]) -> bool:
    """Whether any check's primitive coverage is incomplete: one predicate for JSON
    ``complete`` and SARIF ``executionSuccessful``."""
    return any(entry.status == "incomplete" for check in checks for entry in check.coverage)


def _sarif_rules(checks: list[CheckResult]) -> list[dict]:
    """One rule descriptor per reported check name, in first-report order.

    A check may report several results under one id (an unreadable config and a
    missing entry, #6472); SARIF rule ids are unique, so the first describes it.
    """
    rules: dict[str, dict] = {}
    for check in checks:
        if (not check.passed or check.advisory) and check.name not in rules:
            rules[check.name] = {"id": check.name, "shortDescription": {"text": check.message}}
    return list(rules.values())


@dataclass
class CIAuditResult:
    """Aggregate result of all CI checks."""

    checks: list[CheckResult] = field(default_factory=list)
    # Parts of the audit no check ran, such as the checks a fail-fast stop skipped
    # (#7358); never a check, so total, passed and failed keep their meaning.
    not_run: list[NotRun] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    def stopped(
        self, check: CheckResult | None, fail_fast: bool, *, needs_lockfile: bool = False
    ) -> bool:
        """Whether the audit stops after *check*; a stop records the checks it skips as
        one report-level not-run part (#7358), never as a check."""
        if check is None or check.passed or not fail_fast:
            return False
        self.not_run.append(NotRun.stop(check.name, needs_lockfile=needs_lockfile))
        return True

    @property
    def complete(self) -> bool:
        """Whether the audit examined all it covers: no not-run part, of the report or of
        a check (#7358), and no incomplete primitive coverage."""
        return not (
            self.not_run
            or any(check.not_run for check in self.checks)
            or _coverage_incomplete(self.checks)
        )

    @property
    def failed_checks(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed]

    def to_json(self) -> dict:
        """Serialize to JSON-compatible dict."""
        from apm_cli.security.audit_report import finding_to_json
        from apm_cli.utils.json_output import JSON_SCHEMA_VERSION

        return {
            "schema_version": JSON_SCHEMA_VERSION,
            "passed": self.passed,
            # False when any check reports a part it did not run (#7358), or primitive
            # coverage is incomplete (SARIF's executionSuccessful says the same).
            "complete": self.complete,
            **({"not_run": [item.to_json() for item in self.not_run]} if self.not_run else {}),
            "checks": [
                {
                    "name": c.name,
                    "passed": c.passed,
                    "message": c.message,
                    "details": c.details,
                    **({"warned": True} if c.warned else {}),
                    **({"not_run": [item.to_json() for item in c.not_run]} if c.not_run else {}),
                    **(
                        {"content_findings": [finding_to_json(f) for f in c.content_findings]}
                        if c.content_findings
                        else {}
                    ),
                    **(
                        {"primitive_coverage": [asdict(entry) for entry in c.coverage]}
                        if c.coverage
                        else {}
                    ),
                    **(
                        {
                            "remediation": c.remediations[0].to_json(),
                            "remediations": [item.to_json() for item in c.remediations],
                        }
                        if c.remediations
                        else {}
                    ),
                }
                for c in self.checks
            ],
            "summary": {
                "total": len(self.checks),
                "passed": sum(1 for c in self.checks if c.passed),
                "failed": sum(1 for c in self.checks if not c.passed),
                "warned": sum(1 for c in self.checks if c.warned),
                "not_run": len(self.not_run) + sum(len(c.not_run) for c in self.checks),
            },
        }

    def to_sarif(self) -> dict:
        """Serialize to SARIF v2.1.0 format for GitHub Code Scanning.

        Failed and advisory checks always appear, and each check passed under
        ``enforcement: warn`` adds one ``warning``-level result (#6463). The
        verdict and exit code do not depend on it.
        """
        from apm_cli.security.audit_report import finding_to_sarif

        try:
            from importlib.metadata import version as pkg_version

            tool_version = pkg_version("apm-cli")
        except Exception:
            tool_version = "0.0.0"

        results = []
        for check in self.checks:
            if check.advisory or (check.warned and check.passed and check.sarif_reportable):
                # The details name what the warning is about (runtime, file, server).
                details = "; ".join(check.details)
                text = f"{check.message}: {details}" if details else check.message
                results.append(_advisory_sarif_result(check, text))
            elif not check.passed:
                artifact = _CHECK_ARTIFACT_MAP.get(check.name, "apm.lock.yaml")
                content_details = {
                    f"unicode: {finding.location}" for finding in check.content_findings
                }
                results.extend(
                    {**finding_to_sarif(finding), "ruleId": check.name}
                    for finding in check.content_findings
                )
                details = [
                    detail
                    for detail in check.details or [check.message]
                    if detail not in content_details
                ]
                for index, detail in enumerate(details):
                    # The remedy names every selector: emit it once per check, on
                    # the last result, so the report grows linearly (#4570).
                    last = index == len(details) - 1
                    text = f"{detail}. {check.next_step}" if check.next_step and last else detail
                    results.append(
                        {
                            "ruleId": check.name,
                            "level": "error",
                            "message": {"text": text},
                            "locations": [
                                {
                                    "physicalLocation": {
                                        "artifactLocation": {
                                            "uri": artifact,
                                        },
                                    },
                                }
                            ],
                        }
                    )
        return {
            "$schema": (
                "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/"
                "main/sarif-2.1/schema/sarif-schema-2.1.0.json"
            ),
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "apm-audit",
                            "version": tool_version,
                            "informationUri": "https://github.com/microsoft/apm",
                            "rules": _sarif_rules(self.checks),
                        },
                    },
                    "results": results,
                    "invocations": [
                        {
                            "executionSuccessful": not _coverage_incomplete(self.checks),
                            **(
                                {"toolExecutionNotifications": notifications}
                                if (notifications := _not_run_notifications(self))
                                else {}
                            ),
                            "properties": {
                                "primitiveCoverage": [
                                    asdict(entry)
                                    for check in self.checks
                                    for entry in check.coverage
                                ],
                            },
                        }
                    ],
                }
            ],
        }
