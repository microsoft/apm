"""Routing edge of ``transport-platform-url-path-security`` for the no-op verdict.

The no-op verdict judges linked governed paths through the same owner as the
engine's fast path (diff_apply._within), utils/path_security.py, so the two
cannot diverge (#5438). The -g link owner check (#5578, R117) rides the same
edge: path_security.user_owned_link decides every followed link, the hook
config writers route through it, and no other module defines one. ``apm deps
clean`` rides the same edge: it decides whether ``apm_modules`` is a link through
file_ops.is_link, which classifies one ``lstat`` with path_security.is_link_stat.
Registered by ``transport_auth_platform`` under the same rule id.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.transport_platform_shared import (
    _count_checks,
    _forbid_scan,
    _require_subs,
    _src_python,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

_VERDICT_INPUTS = "src/apm_cli/install/verdict_inputs.py"
_DEPS_CLI = "src/apm_cli/commands/deps/cli.py"
_FILE_OPS = "src/apm_cli/utils/file_ops.py"
_PATH_SECURITY = "src/apm_cli/utils/path_security.py"
_LINK_OWNER_DEF = re.compile(r"^\s*def \w*(?:owned|owner)_link\w*\(")


def verdict_link_routing(
    provider: FactsProvider, inv: frozenset[str], rule_id: str
) -> tuple[Violation, ...]:
    """verdict_inputs decides links through path_security and never re-implements it."""
    return (
        *_require_subs(
            provider,
            inv,
            rule_id,
            _VERDICT_INPUTS,
            ("has_symlink_component(root, root / parent)", "if is_link_stat(info):"),
            "The no-op verdict must judge links through utils/path_security.py",
        ),
        *_count_checks(
            provider,
            inv,
            rule_id,
            _VERDICT_INPUTS,
            (("sub", "S_ISLNK(", 0, "eq"), ("sub", "st_reparse_tag", 0, "eq")),
            "The no-op verdict must not re-implement the link predicate",
        ),
        *_count_checks(
            provider,
            inv,
            rule_id,
            _PATH_SECURITY,
            (
                ("re", r"^def user_owned_link\(", 1, "eq"),
                ("sub", "return user_owned_link(Path(text))", 1, "eq"),
            ),
            "followed_user_link must decide ownership through utils/path_security.user_owned_link",
        ),
        *_count_checks(
            provider,
            inv,
            rule_id,
            "src/apm_cli/integration/hook_ownership.py",
            (
                ("sub", "if owned_link_target(json_path) is None:", 2, "eq"),
                ("sub", "hold_link_site(json_path, followed=False)", 2, "eq"),
            ),
            "Hook config merge and cleanup must refuse a link -g does not follow through "
            "owned_link_target (under -g: its held site, atomic_io.hold_link_site)",
        ),
        *_forbid_scan(
            provider,
            inv,
            rule_id,
            _src_python(provider, exclude={_PATH_SECURITY}),
            _LINK_OWNER_DEF,
            "Link ownership must be decided by utils/path_security.user_owned_link",
            exempt=False,
        ),
        *deps_clean_link_routing(provider, inv, rule_id),
    )


def deps_clean_link_routing(
    provider: FactsProvider, inv: frozenset[str], rule_id: str
) -> tuple[Violation, ...]:
    """``apm deps clean`` decides a linked apm_modules through file_ops.is_link, and
    file_ops.is_link classifies through path_security.is_link_stat (#7889)."""
    return (
        *_count_checks(
            provider,
            inv,
            rule_id,
            _DEPS_CLI,
            (
                ("sub", "if is_link(str(apm_modules_path)):", 1, "eq"),
                ("sub", "apm_modules_path.is_symlink()", 0, "eq"),
            ),
            "apm deps clean must decide a linked apm_modules through utils/file_ops.is_link",
        ),
        *_count_checks(
            provider,
            inv,
            rule_id,
            _FILE_OPS,
            (("sub", "return is_link_stat(os.lstat(path))", 1, "eq"),),
            "utils/file_ops.is_link must classify through utils/path_security.is_link_stat",
        ),
    )
