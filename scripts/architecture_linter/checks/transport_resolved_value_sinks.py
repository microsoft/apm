"""Resolved credential values reach output only through one sink owner (#6768).

``transport-platform-resolved-value-sinks``: every output sink renders through
``credential_rendering.mask_resolved_values`` (the console helpers, the JSON
document, captured Git diagnostics, ``redact_secrets`` behind the logging
filter, and the process output stream that ``cli.main`` installs on
``sys.stdout``/``sys.stderr`` before anything runs), and only
``credential_rendering`` reaches the registry's ``mask_registered``.

``transport-platform-unmasked-output-owner``: the one output that is not masked
is a command's intentional stdout (``apm auth <host> --export``), written by
``utils/console.emit_intentional_stdout`` straight to fd 1. Closed world over
``src/apm_cli``: no other function writes fd 1 or fd 2 directly
(``os.write(1|2, ...)``, ``os.write(sys.stdout.fileno(), ...)``) or uses
``sys.__stdout__``/``sys.__stderr__``, so nothing else can print around the sink owner.

``transport-platform-resolved-value-registration``: every credential
resolution point calls ``register_secret`` with the value it resolved.

``transport-platform-inherited-stdio-children``: a child process whose stdout
or stderr is inherited writes past the process output stream. Closed world over
``src/apm_cli``: every ``subprocess.run``/``Popen``/``call``/``check_call``
captures both streams (``capture_output=True`` or ``stdout=`` and ``stderr=``),
and so does every ``run_git_text`` caller, except the interactive children
listed in ``_INHERITED_STDIO`` (the self-update installer, ``apm run`` scripts
and runtimes, runtime setup scripts). Those receive credentials only through
the user's environment and send them as headers; they never take one in argv
or a URL from APM.

``transport-platform-direct-output-sites``: a direct ``print``,
``click.echo``/``click.secho`` or ``sys.stdout``/``sys.stderr`` write outside
``utils/console.py`` bypasses the console helpers. A shrink-only, per-file
baseline in ``.apm/architecture/direct-output-baseline.json`` holds the sites
not yet migrated: a file over its count fails, and a file under its count fails
until the baseline is lowered. The process output stream masks these sites
(``cli.main`` installs it first, under the install record's tee); the ratchet
moves them onto the helpers.

Regenerate the baseline with
``python -m scripts.architecture_linter.checks.transport_resolved_value_sinks --write-baseline``.
"""

from __future__ import annotations

import ast
import json
import sys
from collections.abc import Iterable
from pathlib import Path

from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.checks.transport_platform_shared import GROUP
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Rule, Violation

SINK_RULE_ID = "transport-platform-resolved-value-sinks"
REGISTRATION_RULE_ID = "transport-platform-resolved-value-registration"
DIRECT_OUTPUT_RULE_ID = "transport-platform-direct-output-sites"
INHERITED_STDIO_RULE_ID = "transport-platform-inherited-stdio-children"
UNMASKED_OUTPUT_RULE_ID = "transport-platform-unmasked-output-owner"
_OWNER = "src/apm_cli/utils/credential_rendering.py"
_REGISTRY = "src/apm_cli/utils/secret_registry.py"
_CONSOLE = "src/apm_cli/utils/console.py"
_AUTH = "src/apm_cli/core/auth.py"
_UNMASKED_OWNER = (_CONSOLE, "emit_intentional_stdout")
BASELINE_PATH = ".apm/architecture/direct-output-baseline.json"

# (path, function qualname, the call it must make).
_SINKS = (
    # The process output stream: every direct print/echo site writes through it.
    ("src/apm_cli/cli.py", "main", "mask_process_output"),
    (_CONSOLE, "_mask_resolved", "mask_resolved_values"),
    (_CONSOLE, "_rich_echo", "_mask_resolved"),
    (_CONSOLE, "_rich_panel", "_mask_resolved"),
    ("src/apm_cli/core/json_envelope.py", "emit", "mask_json_leaves"),
    (_OWNER, "mask_json_leaves", "_mask_all"),
    (_OWNER, "_mask_all", "mask_resolved_values"),
    # Captured script output persisted to ~/.apm/logs/scripts.log.
    ("src/apm_cli/core/script_executors.py", "_redact_secrets", "redact_secrets"),
    ("src/apm_cli/utils/git_env.py", "redact_git_diagnostic", "mask_diagnostic_userinfo"),
    (_OWNER, "mask_diagnostic_userinfo", "mask_resolved_values"),
    (_OWNER, "redact_secrets", "mask_resolved_values"),
    (_OWNER, "_MaskingStream._mask", "mask_resolved_values"),
    (_OWNER, "mask_resolved_values", "mask_registered"),
)
# Interactive children that keep the terminal (path, function qualname).
_INHERITED_STDIO = frozenset(
    {
        ("src/apm_cli/commands/self_update.py", "self_update"),
        ("src/apm_cli/core/script_runner.py", "ScriptRunner._execute_script_command"),
        ("src/apm_cli/core/script_runner.py", "ScriptRunner._execute_runtime_command"),
        ("src/apm_cli/runtime/manager.py", "RuntimeManager.run_embedded_script"),
        # The text-mode Git wrapper: its callers are checked instead.
        ("src/apm_cli/utils/git_env.py", "run_git_text"),
    }
)
_SPAWNS = frozenset({"run", "Popen", "call", "check_call"})
_REGISTRATIONS = (
    ("src/apm_cli/core/token_manager.py", "GitHubTokenManager.get_token_for_purpose"),
    ("src/apm_cli/core/token_manager.py", "GitHubTokenManager._get_available_tokens"),
    ("src/apm_cli/core/token_manager.py", "GitHubTokenManager.resolve_git_helper_credential"),
    (
        "src/apm_cli/core/token_manager.py",
        "GitHubTokenManager.resolve_git_helper_credential",
        "register_userinfo",
    ),
    ("src/apm_cli/core/token_manager.py", "GitHubTokenManager.resolve_credential_from_gh_cli"),
    (_OWNER, "RegistersResolvedCredential.__post_init__"),
    ("src/apm_cli/core/azure_cli.py", "AzureCliBearerProvider.get_bearer_token"),
    ("src/apm_cli/core/catalog_credentials.py", "resolve_catalog_credential"),
    ("src/apm_cli/core/catalog_credentials.py", "resolve_catalog_credential", "register_userinfo"),
    ("src/apm_cli/core/auth.py", "AuthResolver.resolve_github_mcp_token"),
    ("src/apm_cli/deps/registry_proxy.py", "RegistryConfig.from_env"),
    ("src/apm_cli/deps/registry/auth.py", "resolve_registry_token"),
    ("src/apm_cli/deps/registry/auth.py", "resolve_registry_basic", "register_userinfo"),
    ("src/apm_cli/utils/http_credentials.py", "split_url_credentials", "register_userinfo"),
)


def _functions(tree: ast.AST) -> dict[str, ast.AST]:
    """Every function in *tree* by dotted qualname (``Class.method``)."""
    found: dict[str, ast.AST] = {}

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                found[f"{prefix}{child.name}"] = child
                walk(child, f"{prefix}{child.name}.")

    walk(tree, "")
    return found


def _called(function: ast.AST, name: str) -> bool:
    for node in ast.walk(function):
        if isinstance(node, ast.Call):
            func = node.func
            callee = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if callee == name:
                return True
    return False


def _parsed(provider: FactsProvider, path: str, rule_id: str, findings: list[Violation]):
    facts, failures = checked_facts(provider, path, rule_id, require_python=True)
    findings.extend(failures)
    return None if failures else ast.parse(source_text(facts), filename=path)


def _require_calls(
    provider: FactsProvider, rule_id: str, table: Iterable[tuple[str, str, str]], why: str
) -> list[Violation]:
    findings: list[Violation] = []
    trees: dict[str, ast.AST | None] = {}
    for path, qualname, callee in table:
        if path not in trees:
            trees[path] = _parsed(provider, path, rule_id, findings)
        tree = trees[path]
        if tree is None:
            continue
        function = _functions(tree).get(qualname)
        if function is None:
            findings.append(violation(rule_id, path, f"{qualname} is gone; {why}"))
        elif not _called(function, callee):
            findings.append(
                violation(
                    rule_id, path, f"{qualname} must call {callee}; {why}", line=function.lineno
                )
            )
    return findings


def _check_sinks(provider: FactsProvider) -> tuple[Violation, ...]:
    findings = _require_calls(
        provider,
        SINK_RULE_ID,
        _SINKS,
        "every output sink masks resolved credential values through "
        "credential_rendering.mask_resolved_values",
    )
    for path in python_paths(provider, under="src/apm_cli/"):
        if path in (_OWNER, _REGISTRY):
            continue
        facts, failures = checked_facts(provider, path, SINK_RULE_ID, require_python=True)
        findings.extend(failures)
        if failures or "mask_registered" not in source_text(facts):
            continue
        findings.append(
            violation(
                SINK_RULE_ID,
                path,
                "only utils/credential_rendering.py reaches the registry's mask_registered; "
                "render through mask_resolved_values",
            )
        )
    return tuple(findings)


def _raw_stream_write(node: ast.AST) -> bool:
    """``os.write(1|2, ...)``, ``os.write(sys.std*.fileno(), ...)`` or ``sys.__std*__``."""
    if isinstance(node, ast.Attribute) and node.attr in ("__stdout__", "__stderr__"):
        return isinstance(node.value, ast.Name) and node.value.id == "sys"
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "write"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "os"
        and node.args
    ):
        return False
    target = node.args[0]
    if isinstance(target, ast.Constant):
        return target.value in (1, 2)
    return (
        isinstance(target, ast.Call)
        and isinstance(target.func, ast.Attribute)
        and target.func.attr == "fileno"
        and isinstance(target.func.value, ast.Attribute)
        and target.func.value.attr in ("stdout", "stderr")
    )


def _check_unmasked_output(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    owner_path, owner_name = _UNMASKED_OWNER
    owner_writes = False
    owner_unreadable = False
    for path in python_paths(provider, under="src/apm_cli/"):
        facts, failures = checked_facts(
            provider, path, UNMASKED_OUTPUT_RULE_ID, require_python=True
        )
        findings.extend(failures)
        if failures:
            owner_unreadable = owner_unreadable or path == owner_path
            continue
        text = source_text(facts)
        if "os.write" not in text and "sys.__std" not in text:
            continue
        tree = ast.parse(text, filename=path)
        owner = _functions(tree).get(owner_name) if path == owner_path else None
        exempt = {id(node) for node in ast.walk(owner)} if owner is not None else set()
        for node in ast.walk(tree):
            if not _raw_stream_write(node):
                continue
            if id(node) in exempt:
                owner_writes = True
                continue
            findings.append(
                violation(
                    UNMASKED_OUTPUT_RULE_ID,
                    path,
                    "writes stdout/stderr directly, around the output sink owner; only "
                    "utils/console.emit_intentional_stdout may (apm auth --export)",
                    line=node.lineno,
                )
            )
    if not owner_writes and not owner_unreadable:  # an unreadable owner is reported once
        findings.append(
            violation(
                UNMASKED_OUTPUT_RULE_ID,
                owner_path,
                f"{owner_name} must write the intentional stdout itself (os.write on fd 1)",
            )
        )
    return tuple(findings)


def _check_registration(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    auth = _parsed(provider, _AUTH, REGISTRATION_RULE_ID, findings)
    if auth is not None and not any(
        isinstance(node, ast.ClassDef)
        and node.name == "AuthContext"
        and any(getattr(base, "id", None) == "RegistersResolvedCredential" for base in node.bases)
        for node in ast.walk(auth)
    ):
        findings.append(
            violation(
                REGISTRATION_RULE_ID,
                _AUTH,
                "AuthContext must derive from credential_rendering.RegistersResolvedCredential, "
                "so every resolved context registers its value",
            )
        )
    return tuple(findings) + tuple(
        _require_calls(
            provider,
            REGISTRATION_RULE_ID,
            (
                (path, qualname, callee)
                for path, qualname, *rest in _REGISTRATIONS
                for callee in (rest or ["register_secret"])
            ),
            "a credential resolution point registers the value it resolved "
            "(utils/secret_registry.register_secret)",
        )
    )


def _inherits(destination: ast.AST) -> bool:
    """``None`` or the parent's own ``sys.stdout``/``sys.stderr`` (or ``__std*__``):
    the child writes straight to the terminal, past the output sink."""
    if isinstance(destination, ast.Constant) and destination.value is None:
        return True
    return (
        isinstance(destination, ast.Attribute)
        and isinstance(destination.value, ast.Name)
        and destination.value.id == "sys"
        and destination.attr in ("stdout", "stderr", "__stdout__", "__stderr__")
    )


def _captures(call: ast.Call) -> bool:
    words = {k.arg: k.value for k in call.keywords if k.arg}
    capture = words.get("capture_output")
    if isinstance(capture, ast.Constant) and capture.value is True:
        return True
    return all(name in words and not _inherits(words[name]) for name in ("stdout", "stderr"))


def _inherited_stdio_calls(tree: ast.AST) -> list[tuple[str, int]]:
    """(enclosing function qualname, line) of each spawn that inherits a stream."""
    found: list[tuple[str, int]] = []
    for qualname, function in _functions(tree).items():
        for node in ast.walk(function):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            spawn = (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "subprocess"
                and func.attr in _SPAWNS
            )
            git_text = getattr(func, "attr", getattr(func, "id", None)) == "run_git_text"
            if (spawn or git_text) and not _captures(node):
                found.append((qualname, node.lineno))
    return found


def _check_inherited_stdio(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    for path in python_paths(provider, under="src/apm_cli/"):
        facts, failures = checked_facts(
            provider, path, INHERITED_STDIO_RULE_ID, require_python=True
        )
        findings.extend(failures)
        if failures:
            continue
        text = source_text(facts)
        if "subprocess" not in text and "run_git_text" not in text:
            continue
        enclosing: dict[int, list[str]] = {}
        for qualname, line in _inherited_stdio_calls(ast.parse(text, filename=path)):
            enclosing.setdefault(line, []).append(qualname)
        for line, qualnames in sorted(enclosing.items()):
            if any((path, q) in _INHERITED_STDIO for name in qualnames for q in _prefixes(name)):
                continue
            findings.append(
                violation(
                    INHERITED_STDIO_RULE_ID,
                    path,
                    f"{max(qualnames, key=len)} spawns a child that inherits stdout/stderr, "
                    "past the output sink owner; capture both streams (capture_output=True)",
                    line=line,
                )
            )
    return tuple(findings)


def _prefixes(qualname: str) -> list[str]:
    parts = qualname.split(".")
    return [".".join(parts[:i]) for i in range(len(parts), 0, -1)]


def direct_output_lines(tree: ast.AST) -> list[int]:
    """Lines of direct ``print``, ``click.echo``/``secho`` and ``sys.std*.write`` calls."""
    lines: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "print":
            lines.append(node.lineno)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.value.id == "click" and func.attr in ("echo", "secho"):
                lines.append(node.lineno)
        elif (
            isinstance(func, ast.Attribute)
            and func.attr == "write"
            and isinstance(func.value, ast.Attribute)
            and isinstance(func.value.value, ast.Name)
            and func.value.value.id == "sys"
            and func.value.attr in ("stdout", "stderr")
        ):
            lines.append(node.lineno)
    return sorted(lines)


def _baseline(provider: FactsProvider) -> tuple[dict[str, int] | None, list[Violation]]:
    facts, failures = checked_facts(provider, BASELINE_PATH, DIRECT_OUTPUT_RULE_ID)
    if failures:
        return None, list(failures)
    try:
        payload = json.loads("\n".join(facts.lines))
        files = payload["files"]
        if payload.get("version") != 1 or not isinstance(files, dict):
            raise ValueError("expected {'version': 1, 'files': {path: count}}")
        return {str(path): int(count) for path, count in files.items()}, []
    except (ValueError, KeyError, TypeError) as exc:
        return None, [
            violation(DIRECT_OUTPUT_RULE_ID, BASELINE_PATH, f"unreadable baseline: {exc}")
        ]


def _check_direct_output(provider: FactsProvider) -> tuple[Violation, ...]:
    baseline, findings = _baseline(provider)
    if baseline is None:
        return tuple(findings)
    seen: set[str] = set()
    for path in python_paths(provider, under="src/apm_cli/"):
        if path == _CONSOLE:
            continue
        tree = _parsed(provider, path, DIRECT_OUTPUT_RULE_ID, findings)
        if tree is None:
            continue
        lines = direct_output_lines(tree)
        allowed = baseline.get(path, 0)
        seen.add(path)
        if len(lines) > allowed:
            findings.extend(
                violation(
                    DIRECT_OUTPUT_RULE_ID,
                    path,
                    "direct output bypasses the console helpers (utils/console.py); "
                    f"use _rich_echo and its siblings ({len(lines)} in this file, "
                    f"baseline {allowed})",
                    line=line,
                )
                for line in lines
            )
        elif len(lines) < allowed:
            findings.append(
                violation(
                    DIRECT_OUTPUT_RULE_ID,
                    BASELINE_PATH,
                    f"{path} has {len(lines)} direct output site(s) but the baseline "
                    f"allows {allowed}: lower the baseline (shrink-only)",
                )
            )
    findings.extend(
        violation(DIRECT_OUTPUT_RULE_ID, BASELINE_PATH, f"baseline names a file with no sites: {p}")
        for p, count in sorted(baseline.items())
        if p not in seen and count
    )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=SINK_RULE_ID,
        group=GROUP,
        guard_ids=(SINK_RULE_ID,),
        description=(
            "Every output sink (console helpers, JSON document, Git diagnostics, "
            "redact_secrets, process output stream) masks resolved credential values "
            "through credential_rendering.mask_resolved_values; only that owner reaches "
            "mask_registered."
        ),
        check=_check_sinks,
    ),
    Rule(
        id=REGISTRATION_RULE_ID,
        group=GROUP,
        guard_ids=(REGISTRATION_RULE_ID,),
        description=(
            "Every credential resolution point registers the value it resolved with "
            "utils/secret_registry.register_secret."
        ),
        check=_check_registration,
    ),
    Rule(
        id=UNMASKED_OUTPUT_RULE_ID,
        group=GROUP,
        guard_ids=(UNMASKED_OUTPUT_RULE_ID,),
        description=(
            "The one unmasked output is utils/console.emit_intentional_stdout (apm auth "
            "--export); nothing else writes fd 1/2 or sys.__std*__ directly."
        ),
        check=_check_unmasked_output,
    ),
    Rule(
        id=INHERITED_STDIO_RULE_ID,
        group=GROUP,
        guard_ids=(INHERITED_STDIO_RULE_ID,),
        description=(
            "Every child process captures stdout and stderr, except the listed interactive "
            "children (self-update installer, apm run scripts and runtimes, runtime setup)."
        ),
        check=_check_inherited_stdio,
    ),
    Rule(
        id=DIRECT_OUTPUT_RULE_ID,
        group=GROUP,
        guard_ids=(DIRECT_OUTPUT_RULE_ID,),
        description=(
            "Direct print/click.echo/sys.std*.write sites outside utils/console.py stay "
            "within a shrink-only per-file baseline."
        ),
        check=_check_direct_output,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES", "direct_output_lines"]


def _write_baseline(root: Path) -> None:
    files: dict[str, int] = {}
    for path in sorted((root / "src" / "apm_cli").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel == _CONSOLE:
            continue
        count = len(direct_output_lines(ast.parse(path.read_text(encoding="utf-8"))))
        if count:
            files[rel] = count
    payload = {"version": 1, "files": files}
    (root / BASELINE_PATH).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:] == ["--write-baseline"]:
        _write_baseline(Path.cwd())
    else:
        sys.exit("usage: --write-baseline")
