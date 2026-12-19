"""Thin rule catalog for marketplace/integration architecture checks.

Owns no check-function bodies of its own: composes the cohesive
check-family modules (tag/version, catalog/contract, component/admission,
package/registration, bundle/audit) in their original registration order.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.marketplace_bundle_and_audit import (
    COLLECTORS as _BUNDLE_AUDIT_COLLECTORS,
)
from scripts.architecture_linter.checks.marketplace_bundle_and_audit import (
    RULES as _BUNDLE_AUDIT_RULES,
)
from scripts.architecture_linter.checks.marketplace_catalog_and_contract import (
    COLLECTORS as _CATALOG_CONTRACT_COLLECTORS,
)
from scripts.architecture_linter.checks.marketplace_catalog_and_contract import (
    RULES as _CATALOG_CONTRACT_RULES,
)
from scripts.architecture_linter.checks.marketplace_catalog_freshness import (
    RULES as _CATALOG_FRESHNESS_RULES,
)
from scripts.architecture_linter.checks.marketplace_codex_offline_launch import (
    RULES as _CODEX_OFFLINE_LAUNCH_RULES,
)
from scripts.architecture_linter.checks.marketplace_component_and_admission import (
    COLLECTORS as _COMPONENT_ADMISSION_COLLECTORS,
)
from scripts.architecture_linter.checks.marketplace_component_and_admission import (
    RULES as _COMPONENT_ADMISSION_RULES,
)
from scripts.architecture_linter.checks.marketplace_dependency_confusion import (
    RULES as _DEPENDENCY_CONFUSION_RULES,
)
from scripts.architecture_linter.checks.marketplace_locked_evidence import (
    RULES as _LOCKED_EVIDENCE_RULES,
)
from scripts.architecture_linter.checks.marketplace_pack_credential_files import (
    RULES as _PACK_CREDENTIAL_FILE_RULES,
)
from scripts.architecture_linter.checks.marketplace_pack_directory import (
    RULES as _PACK_DIRECTORY_RULES,
)
from scripts.architecture_linter.checks.marketplace_pack_lock_check import (
    RULES as _PACK_LOCK_CHECK_RULES,
)
from scripts.architecture_linter.checks.marketplace_pack_plugin_manifests import (
    RULES as _PACK_PLUGIN_MANIFEST_RULES,
)
from scripts.architecture_linter.checks.marketplace_package_and_registration import (
    COLLECTORS as _PACKAGE_REGISTRATION_COLLECTORS,
)
from scripts.architecture_linter.checks.marketplace_package_and_registration import (
    RULES as _PACKAGE_REGISTRATION_RULES,
)
from scripts.architecture_linter.checks.marketplace_project_map import (
    RULES as _PROJECT_MAP_RULES,
)
from scripts.architecture_linter.checks.marketplace_ref_pin_commit import (
    RULES as _REF_PIN_COMMIT_RULES,
)
from scripts.architecture_linter.checks.marketplace_tag_and_version import (
    COLLECTORS as _TAG_VERSION_COLLECTORS,
)
from scripts.architecture_linter.checks.marketplace_tag_and_version import (
    RULES as _TAG_VERSION_RULES,
)

RULES = (
    _TAG_VERSION_RULES
    + _CATALOG_CONTRACT_RULES
    + _COMPONENT_ADMISSION_RULES
    + _PACKAGE_REGISTRATION_RULES
    + _BUNDLE_AUDIT_RULES
    + _LOCKED_EVIDENCE_RULES
    + _CATALOG_FRESHNESS_RULES
    + _PACK_PLUGIN_MANIFEST_RULES
    + _DEPENDENCY_CONFUSION_RULES
    + _PACK_CREDENTIAL_FILE_RULES
    + _PACK_DIRECTORY_RULES
    + _PACK_LOCK_CHECK_RULES
    + _REF_PIN_COMMIT_RULES
    + _CODEX_OFFLINE_LAUNCH_RULES
    + _PROJECT_MAP_RULES
)
COLLECTORS = (
    _TAG_VERSION_COLLECTORS
    + _CATALOG_CONTRACT_COLLECTORS
    + _COMPONENT_ADMISSION_COLLECTORS
    + _PACKAGE_REGISTRATION_COLLECTORS
    + _BUNDLE_AUDIT_COLLECTORS
)

__all__ = ["COLLECTORS", "RULES"]
