"""``apm doctor`` command implementation."""

from __future__ import annotations

import subprocess
from pathlib import Path

from apm_cli.core.remediation import (
    MARKETPLACE_CONFIG_LEGACY,
)
from apm_cli.core.scope import manifest_file

from ...core.command_logger import CommandLogger
from ...marketplace.errors import MarketplaceYmlError
from ...marketplace.git_stderr import translate_git_stderr
from ...marketplace.migration import ConfigSource, detect_config_source
from ...marketplace.output_profiles import known_output_names
from ...marketplace.yml_schema import (
    load_marketplace_from_apm_yml,
    load_marketplace_yml,
)
from ...utils.diagnostics import printable_ascii_text
from ...utils.git_env import get_git_executable
from . import (
    _DoctorCheck,
    _find_duplicate_names,
    _render_doctor_table,
)


def _executable_trust_drift_check(
    project_root: Path, logger: CommandLogger | None = None
) -> _DoctorCheck | None:
    """Fleet-level executable-trust drift probe for ``apm doctor``.

    Flags packages whose project/user *allow* is overridden by the org
    *deny* ceiling -- a governance conflict an admin should reconcile. Best
    effort and informational: policy-discovery failures degrade to ``None`` so
    doctor never hangs or hard-fails. Invalid project executable configuration
    is reported so the operator can repair ``apm.yml``. Points the operator at
    ``apm policy explain <pkg>`` for per-package detail.
    """
    apm_path = manifest_file(project_root)
    if not apm_path.is_file():
        return None
    try:
        from ...security.executables import (
            LAYER_ORG_DENY,
            LAYER_ORG_DENY_ALL,
            LAYER_PROJECT_ALLOW,
            LAYER_USER_ALLOW,
            build_exec_trust_context,
            parse_project_executables,
        )
        from ...security.trust import package_type_verdicts
        from ...utils.yaml_io import load_yaml
        from ..approve import load_org_policy, scan_installed_executable_packages

        data = load_yaml(apm_path)
        project_data = data if isinstance(data, dict) else {}
        policy = load_org_policy(project_root, logger=logger)
    except Exception:
        return None

    try:
        parse_project_executables(project_data)
    except ValueError as exc:
        error_detail = printable_ascii_text(str(exc))
        config_key = (
            "allowExecutables" if error_detail.startswith("allowExecutables") else "executables"
        )
        return _DoctorCheck(
            name="executable trust",
            passed=False,
            detail=f"Invalid executables block: {error_detail}. Fix '{config_key}' in apm.yml.",
            informational=True,
        )

    try:
        ctx = build_exec_trust_context(
            policy=policy,
            project_data=project_data,
        )
    except Exception:
        return None

    if not ctx.gate_enabled:
        return _DoctorCheck(
            name="executable trust",
            passed=True,
            detail="Gate disabled (no executables: block in apm.yml)",
            informational=True,
        )

    org_deny_layers = (LAYER_ORG_DENY_ALL, LAYER_ORG_DENY)
    allow_layers = (LAYER_PROJECT_ALLOW, LAYER_USER_ALLOW)
    conflicts: list[str] = []
    try:
        for decl in scan_installed_executable_packages(apm_path):
            if not getattr(decl, "has_executables", False):
                continue
            verdicts = package_type_verdicts(
                ctx,
                (decl.package_key, decl.package_key.split("#", 1)[0]),
                Path(decl.install_path) if decl.install_path else None,
                decl.exec_types,
            )
            if any(
                verdict.layer in org_deny_layers
                and any(layer in verdict.shadowed for layer in allow_layers)
                for verdict in verdicts.values()
            ):
                conflicts.append(decl.package_name)
    except Exception:
        return None

    if not conflicts:
        return _DoctorCheck(
            name="executable trust",
            passed=True,
            detail="No executable-trust layer conflicts",
            informational=True,
        )
    first = conflicts[0]
    return _DoctorCheck(
        name="executable trust",
        passed=False,
        detail=(
            f"{len(conflicts)} package(s) allowed locally but denied by org policy "
            f"(e.g. {first}). Run 'apm policy explain {first}' for detail."
        ),
        informational=True,
    )


def collect_doctor_checks(
    verbose: bool, *, logger_name: str = "doctor"
) -> tuple[list[_DoctorCheck], int]:
    """Run all doctor diagnostic checks and return ``(checks, exit_code)``."""
    logger = CommandLogger(logger_name, verbose=verbose)
    checks = []

    # Check 1: git on PATH
    git_ok = False
    git_detail = ""
    try:
        result = subprocess.run(
            [get_git_executable(), "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            git_ok = True
            git_detail = result.stdout.strip()
        else:
            git_detail = "git returned non-zero exit code"
    except FileNotFoundError:
        git_detail = "git not found on PATH"
    except subprocess.TimeoutExpired:
        git_detail = "git --version timed out"
    except (subprocess.SubprocessError, OSError) as exc:
        git_detail = str(exc)[:60]

    checks.append(
        _DoctorCheck(
            name="git",
            passed=git_ok,
            detail=git_detail,
        )
    )

    # Check 2: network reachability
    net_ok = False
    net_detail = ""
    try:
        from ...utils.git_env import git_remote_refs

        result = git_remote_refs(
            "https://github.com/git/git.git",
            "HEAD",
            timeout=5,
        )
        if result.returncode == 0:
            net_ok = True
            net_detail = "github.com reachable"
        else:
            translated = translate_git_stderr(
                result.stderr,
                exit_code=result.returncode,
                operation="ls-remote",
                remote="github.com",
            )
            net_detail = translated.hint[:80]
    except subprocess.TimeoutExpired:
        net_detail = "Network check timed out (5s)"
    except FileNotFoundError:
        net_detail = "git not found; cannot test network"
    except ValueError as exc:
        net_detail = str(exc)
    except (subprocess.SubprocessError, OSError) as exc:
        from ...utils.git_env import git_subprocess_error_text

        net_detail = git_subprocess_error_text(exc)[:60]

    checks.append(
        _DoctorCheck(
            name="network",
            passed=net_ok,
            detail=net_detail,
        )
    )

    # Check 3: auth tokens (delegate to AuthResolver for full coverage)
    try:
        from ...core.auth import AuthResolver

        resolver = AuthResolver()
        # Try to get a token for github.com as a representative check
        token = resolver.resolve("github.com").token
        has_token = bool(token)
    except Exception:
        has_token = False
    auth_detail = "Token detected" if has_token else "No token; unauthenticated rate limits apply"
    checks.append(
        _DoctorCheck(
            name="auth",
            passed=True,  # informational; never fails
            detail=auth_detail,
            informational=True,
        )
    )

    # Check 4: marketplace config presence + parsability
    project_root = Path.cwd()
    apm_path = manifest_file(project_root)
    legacy_path = project_root / "marketplace.yml"
    yml_obj = None
    config_passed = True
    config_detail = ""

    try:
        source = detect_config_source(project_root)
        if source == ConfigSource.APM_YML:
            try:
                yml_obj = load_marketplace_from_apm_yml(apm_path)
                config_detail = "apm.yml 'marketplace:' block found and valid"
            except MarketplaceYmlError as exc:
                config_passed = False
                config_detail = f"apm.yml marketplace block has errors: {str(exc)[:60]}"
        elif source == ConfigSource.LEGACY_YML:
            try:
                yml_obj = load_marketplace_yml(legacy_path)
                config_detail = (
                    f"marketplace.yml found (legacy). {MARKETPLACE_CONFIG_LEGACY.sentence()}"
                )
            except MarketplaceYmlError as exc:
                config_passed = False
                config_detail = f"marketplace.yml has errors: {str(exc)[:60]}"
        else:
            config_detail = "No marketplace authoring config in current directory"
    except MarketplaceYmlError as exc:
        config_passed = False
        config_detail = str(exc)[:120]

    checks.append(
        _DoctorCheck(
            name="marketplace config",
            passed=config_passed,
            detail=config_detail,
            informational=True,
        )
    )

    # Check 5: format coverage (informational; only when config is present)
    if yml_obj is not None:
        configured = frozenset(getattr(yml_obj, "outputs", ()) or ())
        supported = known_output_names()
        missing = sorted(supported - configured)
        configured_sorted = sorted(configured)
        if not missing:
            fc_detail = f"Publishing for all known formats: {', '.join(configured_sorted)}."
            fc_passed = True
        else:
            fc_detail = (
                f"Configured: {', '.join(configured_sorted) or '(none)'}. "
                f"Also supported: {', '.join(missing)}. "
                f"Add e.g. '{missing[0]}: {{}}' under 'marketplace.outputs' "
                "in apm.yml to publish for more consumers."
            )
            fc_passed = True  # informational; never fails
        checks.append(
            _DoctorCheck(
                name="format coverage",
                passed=fc_passed,
                detail=fc_detail,
                informational=True,
            )
        )

    # Check 6: duplicate package names (defence-in-depth)
    if yml_obj is not None:
        dup_detail = _find_duplicate_names(yml_obj)
        if dup_detail:
            checks.append(
                _DoctorCheck(
                    name="duplicate names",
                    passed=False,
                    detail=dup_detail,
                    informational=True,
                )
            )
        else:
            checks.append(
                _DoctorCheck(
                    name="duplicate names",
                    passed=True,
                    detail="No duplicate package names",
                    informational=True,
                )
            )

    # Check 7: version alignment (informational; only when config is present)
    if yml_obj is not None and hasattr(yml_obj, "versioning"):
        from ...marketplace.version_check import check_version_alignment

        va_report = check_version_alignment(yml_obj, Path.cwd())
        total = len(va_report.packages)
        aligned = sum(1 for p in va_report.packages if p.ok)
        if total == 0:
            va_detail = f"strategy={va_report.strategy}, no local packages to align"
            va_passed = True
        elif va_report.ok:
            va_detail = f"strategy={va_report.strategy}, {aligned}/{total} packages aligned"
            va_passed = True
        else:
            misaligned = [p.path for p in va_report.packages if not p.ok]
            misaligned_count = len(misaligned)
            va_detail = (
                f"strategy={va_report.strategy}, "
                f"{misaligned_count}/{total} packages misaligned: "
                f"{misaligned[0]}"
            )
            va_passed = False
        checks.append(
            _DoctorCheck(
                name="version alignment",
                passed=va_passed,
                detail=va_detail,
                informational=True,
            )
        )

    drift_check = _executable_trust_drift_check(Path.cwd(), logger=logger)
    if drift_check is not None:
        checks.append(drift_check)

    # Exit: 0 if checks 1-2 pass; config checks are informational
    critical_checks = [c for c in checks if not c.informational]
    exit_code = 1 if any(not c.passed for c in critical_checks) else 0
    return checks, exit_code


def build_doctor_report(checks: list[_DoctorCheck], *, exit_code: int) -> dict:
    """Build the ``apm doctor --format json`` document using the shared envelope."""
    from ...core.json_envelope import report, safe_text

    ok = exit_code == 0
    data = {
        "passed": ok,
        "checks": [
            {
                "name": safe_text(check.name) or "",
                "passed": bool(check.passed),
                "critical": not bool(check.informational),
                "detail": safe_text(check.detail) or "",
            }
            for check in checks
        ],
    }
    return report("doctor", ok=ok, data=data, schema_version=1)


def run_doctor(verbose: bool, *, logger_name: str = "doctor") -> int:
    """Execute the doctor diagnostics and return an exit code.

    Called by the top-level ``apm doctor`` command.
    Returns ``0`` if all critical checks pass, ``1`` otherwise.
    """
    checks, exit_code = collect_doctor_checks(verbose, logger_name=logger_name)
    logger = CommandLogger(logger_name, verbose=verbose)
    _render_doctor_table(logger, checks)
    return exit_code
