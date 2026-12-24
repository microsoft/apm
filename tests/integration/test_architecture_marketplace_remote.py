"""Executable mutations protect the marketplace-to-transport owner seam."""

from pathlib import Path

import pytest

from scripts.architecture_linter.runner import run_selected_rules

pytestmark = pytest.mark.component
ROOT = Path(__file__).resolve().parents[2]
RULE = "transport-platform-marketplace-package-remote"
RESOLVER = "src/apm_cli/marketplace/resolver.py"
VERSION = "src/apm_cli/marketplace/version_resolver.py"
VALIDATION = "src/apm_cli/install/validation.py"
GIT_REFS = "src/apm_cli/deps/git_reference_resolver.py"
BARE_CACHE = "src/apm_cli/deps/bare_cache.py"
GIT_ENV = "src/apm_cli/utils/git_env.py"


def test_marketplace_remote_owner_is_compliant() -> None:
    """The registered rule accepts the real consumer."""
    report = run_selected_rules(ROOT, (RULE,))
    assert not report.failures
    assert not report.violations


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (RESOLVER, "return dep_ref", "return DependencyReference.parse(source.url)"),
        (
            RESOLVER,
            "dependency = DependencyReference.parse_from_dict(entry)",
            "dependency = DependencyReference.parse('github.com/wrong/package')",
        ),
        (
            RESOLVER,
            'return _gitlab_in_marketplace_dependency_reference(source, in_repo_path or "", ref)',
            "return DependencyReference.parse('github.com/wrong/catalog')",
        ),
        (RESOLVER, "initial_transport_scheme(lookup)", "'https'"),
        (RESOLVER, 'access["port"] = lookup.port', 'access["port"] = source.port'),
        (
            RESOLVER,
            "lambda: _package_version_remote(",
            "lambda: DependencyReference.parse(source.url) or _package_version_remote(",
        ),
        (
            RESOLVER,
            "lookup.repo_url, **_package_remote_access(lookup, auth_resolver)",
            "source.repo, **_package_remote_access(lookup, auth_resolver)",
        ),
        (
            VERSION,
            'resolver_kwargs["transport_scheme"] = transport_scheme',
            'resolver_kwargs["transport_scheme"] = "https"',
        ),
        (VERSION, 'resolver_kwargs["ssh_user"] = ssh_user', 'resolver_kwargs["ssh_user"] = "git"'),
        (RESOLVER, "dep_ref = lookup", "dep_ref = None"),
        (
            RESOLVER,
            "return DependencyReference.parse(canonical)",
            "return DependencyReference.parse(source.url)",
        ),
        (RESOLVER, 'elif source_type in {"github", "git-subdir", "gitlab"}:', "elif False:"),
        (
            VALIDATION,
            'initial_transport_scheme(dep_ref, protocol_pref) == "ssh"',
            '(getattr(dep_ref, "explicit_scheme", None) or "") == "ssh"',
        ),
        (
            GIT_REFS,
            'if initial_transport_scheme(dep_ref, host._protocol_pref) == "ssh":',
            "if False:",
        ),
        (
            BARE_CACHE,
            "git_resolve_commit(target, ref, env=env, bare=True)",
            "git_resolve_commit(target, 'HEAD', env=env, bare=True)",
        ),
        (
            BARE_CACHE,
            "git_resolve_commit(target, ref, env=env, bare=True)",
            "git_resolve_commit(target, ref, env=env)",
        ),
        (
            GIT_ENV,
            '"--git-dir" if bare else "-C"',
            '"-C"',
        ),
    ],
    ids=[
        "catalog-instead-of-package",
        "invalid-locator-fallback",
        "catalog-local",
        "scheme-owner",
        "foreign-port",
        "pin-commit-callback-catalog-redirect",
        "pin-commit-lookup-package-remote",
        "scheme-forwarding",
        "ssh-user-forwarding",
        "lookup-return-handoff",
        "bare-source-authority",
        "explicit-source-validation",
        "validation-probe-scheme-owner",
        "commit-api-scheme-owner",
        "bare-fallback-ref-verification",
        "bare-fallback-explicit-location",
        "bare-utility-explicit-location",
    ],
)
def test_marketplace_remote_owner_rejects_mutation(path: str, old: str, new: str) -> None:
    """A bypass cannot be hidden by retaining the correct expression in a comment."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert old in source
    mutated = source.replace(old, new, 1) + f"\n# Original owner edge: {old}\n"
    report = run_selected_rules(ROOT, (RULE,), source_overrides={path: mutated})
    assert not report.failures
    assert {finding.rule_id for finding in report.violations} == {RULE}
