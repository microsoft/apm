"""Keep shared-directory pack publication behind one preflight owner."""

from __future__ import annotations

from scripts.architecture_linter.checks.marketplace_integration_shared import GROUP, _count_checks
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "marketplace-integrations-pack-directory"
_OWNER = "src/apm_cli/bundle/directory_exporter.py"


def _check(provider: FactsProvider) -> tuple[Violation, ...]:
    inv = frozenset(provider.inventory)
    findings = []
    for path, checks in (
        (
            _OWNER,
            (
                ("re", r"^def _publish\(", 1, "eq"),
                ("sub", "result = export_claude_plugin_bundle(", 1, "eq"),
                ("re", r"^\s+_publish\(", 1, "eq"),
                ("sub", "atomic_copy_if_unchanged(source, destination, identity)", 1, "eq"),
                ("sub", "is_link_stat(parent.lstat())", 1, "eq"),
                ("sub", "source_read_only=True", 1, "eq"),
            ),
        ),
        ("src/apm_cli/bundle/packer.py", (("sub", "export_directory_bundle(", 1, "eq"),)),
    ):
        findings.extend(
            _count_checks(
                provider,
                inv,
                RULE_ID,
                path,
                checks,
                "directory pack must stage through the plugin exporter and publish through its ownership preflight",
            )
        )
    return tuple(findings)


RULES = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(RULE_ID,),
        description="Directory pack stages existing plugin contents before shared-directory publication.",
        check=_check,
    ),
)
