"""Tests for apm_cli.policy.matcher (pattern matching and allow/deny checks)."""

import unittest

import pytest

from apm_cli.models.dependency import DependencyReference
from apm_cli.policy.matcher import (
    check_dependency_allowed,
    check_mcp_allowed,
    first_matching_pattern,
    matches_pattern,
)
from apm_cli.policy.schema import DependencyPolicy, McpPolicy

pytestmark = pytest.mark.unit


class TestFirstMatchingPattern(unittest.TestCase):
    """The single glob matcher reused by deny-list and unmanaged-files checks."""

    def test_returns_first_matching_pattern(self):
        self.assertEqual(
            first_matching_pattern("contoso/evil", ("contoso/good", "contoso/*")),
            "contoso/*",
        )

    def test_returns_none_when_no_match(self):
        self.assertIsNone(first_matching_pattern("contoso/repo", ("other/*",)))

    def test_none_patterns_is_safe(self):
        self.assertIsNone(first_matching_pattern("contoso/repo", None))

    def test_empty_patterns_is_safe(self):
        self.assertIsNone(first_matching_pattern("contoso/repo", ()))

    def test_dependency_deny_uses_same_glob_semantics(self):
        # Dependency policy adds identity casing before reusing matches_pattern.
        policy = DependencyPolicy(deny=("contoso/*",))
        allowed, reason = check_dependency_allowed(
            DependencyReference.parse("contoso/evil"),
            policy,
        )
        self.assertFalse(allowed)
        self.assertIn("contoso/*", reason)
        self.assertEqual(
            first_matching_pattern("contoso/evil", policy.effective_deny),
            "contoso/*",
        )


class TestMatchesPattern(unittest.TestCase):
    """Test glob-style pattern matching."""

    def test_exact_match(self):
        self.assertTrue(matches_pattern("contoso/repo", "contoso/repo"))

    def test_exact_no_match(self):
        self.assertFalse(matches_pattern("contoso/repo", "contoso/other"))

    def test_single_wildcard_matches_segment(self):
        self.assertTrue(matches_pattern("contoso/foo", "contoso/*"))

    def test_single_wildcard_no_deeper(self):
        self.assertFalse(matches_pattern("contoso/foo/bar", "contoso/*"))

    def test_double_wildcard_matches_deep(self):
        self.assertTrue(matches_pattern("contoso/foo/bar/baz", "contoso/**"))

    def test_double_wildcard_matches_single_level(self):
        self.assertTrue(matches_pattern("contoso/foo", "contoso/**"))

    def test_host_qualified(self):
        self.assertTrue(matches_pattern("gitlab.com/org/repo", "gitlab.com/**"))

    def test_host_qualified_single_star_no_match(self):
        self.assertFalse(matches_pattern("gitlab.com/org/repo", "gitlab.com/*"))

    def test_host_qualified_single_star_match(self):
        self.assertTrue(matches_pattern("gitlab.com/org", "gitlab.com/*"))

    def test_empty_pattern_no_match(self):
        self.assertFalse(matches_pattern("contoso/repo", ""))

    def test_empty_ref_no_match(self):
        self.assertFalse(matches_pattern("", "contoso/*"))

    def test_both_empty_no_match(self):
        self.assertFalse(matches_pattern("", ""))

    def test_wildcard_in_middle(self):
        self.assertTrue(matches_pattern("contoso/foo/bar", "contoso/*/bar"))

    def test_wildcard_in_middle_no_match(self):
        self.assertFalse(matches_pattern("contoso/foo/baz/bar", "contoso/*/bar"))

    def test_double_wildcard_in_middle(self):
        self.assertTrue(matches_pattern("contoso/a/b/c/bar", "contoso/**/bar"))


class TestCheckDependencyAllowed(unittest.TestCase):
    """Test dependency allow/deny logic."""

    def test_deny_wins_over_allow(self):
        policy = DependencyPolicy(
            allow=["contoso/*"],
            deny=["contoso/evil"],
        )
        allowed, reason = check_dependency_allowed(
            DependencyReference.parse("contoso/evil"),
            policy,
        )
        self.assertFalse(allowed)
        self.assertIn("denied by pattern", reason)

    def test_empty_allow_is_deny_only(self):
        policy = DependencyPolicy(deny=["evil-corp/**"])
        allowed, reason = check_dependency_allowed(
            DependencyReference.parse("contoso/good"),
            policy,
        )
        self.assertTrue(allowed)
        self.assertEqual(reason, "")

    def test_empty_allow_deny_matches(self):
        policy = DependencyPolicy(deny=["evil-corp/**"])
        allowed, _reason = check_dependency_allowed(
            DependencyReference.parse("evil-corp/bad"),
            policy,
        )
        self.assertFalse(allowed)

    def test_allowlist_mode_ref_allowed(self):
        policy = DependencyPolicy(allow=["contoso/*"])
        allowed, reason = check_dependency_allowed(
            DependencyReference.parse("contoso/lib"),
            policy,
        )
        self.assertTrue(allowed)
        self.assertEqual(reason, "")

    def test_allowlist_mode_ref_blocked(self):
        policy = DependencyPolicy(allow=["contoso/*"])
        allowed, reason = check_dependency_allowed(
            DependencyReference.parse("other/lib"),
            policy,
        )
        self.assertFalse(allowed)
        self.assertIn("not in allowed sources", reason)

    def test_allow_entry_matches_only_its_resolved_commit(self):
        class ResolvedDependency:
            def __init__(self, reference, commit):
                self.reference = reference
                self.resolved_commit = commit

            def __getattr__(self, name):
                return getattr(self.reference, name)

        pin_a = "a" * 40
        policy = DependencyPolicy(allow=(f"contoso/lib#{pin_a}",))
        for commit, expected in ((pin_a, True), ("b" * 40, False), (None, False)):
            dependency = ResolvedDependency(DependencyReference.parse("contoso/lib"), commit)
            allowed, _reason = check_dependency_allowed(dependency, policy)
            self.assertEqual(allowed, expected)

    def test_multiple_allow_pins_accept_any_listed_commit(self):
        class ResolvedDependency:
            def __init__(self, reference, commit):
                self.reference = reference
                self.resolved_commit = commit

            def __getattr__(self, name):
                return getattr(self.reference, name)

        pin_a, pin_b = "a" * 40, "b" * 40
        policy = DependencyPolicy(allow=(f"contoso/lib#{pin_a}", f"contoso/lib#{pin_b}"))
        for commit, expected in ((pin_a, True), (pin_b, True), ("c" * 40, False)):
            dependency = ResolvedDependency(DependencyReference.parse("contoso/lib"), commit)
            allowed, _reason = check_dependency_allowed(dependency, policy)
            self.assertEqual(allowed, expected)

    def test_invalid_pin_entries_never_match(self):
        class ResolvedDependency:
            def __init__(self, reference):
                self.reference = reference
                self.resolved_commit = "a" * 40

            def __getattr__(self, name):
                return getattr(self.reference, name)

        invalid = [
            "contoso/lib#main",
            "contoso/lib#v1.2.3",
            "contoso/lib#abc1234",
            "contoso/lib#^1.2.0",
            f"contoso/*#{'a' * 40}",
        ]
        for entry in invalid:
            allowed, _reason = check_dependency_allowed(
                ResolvedDependency(DependencyReference.parse("contoso/lib")),
                DependencyPolicy(allow=(entry,)),
            )
            self.assertFalse(allowed, entry)

    def test_unpinned_allow_entry_still_matches(self):
        class ResolvedDependency:
            def __init__(self, reference):
                self.reference = reference
                self.resolved_commit = "b" * 40

            def __getattr__(self, name):
                return getattr(self.reference, name)

        allowed, _reason = check_dependency_allowed(
            ResolvedDependency(DependencyReference.parse("contoso/lib")),
            DependencyPolicy(allow=("contoso/lib",)),
        )
        self.assertTrue(allowed)

    def test_allow_pin_reads_commit_from_resolved_reference(self):
        class ResolvedDependency:
            def __init__(self, reference):
                self.reference = reference
                self.resolved_reference = type("Resolved", (), {"resolved_commit": "a" * 40})()

            def __getattr__(self, name):
                return getattr(self.reference, name)

        allowed, _reason = check_dependency_allowed(
            ResolvedDependency(DependencyReference.parse("contoso/lib")),
            DependencyPolicy(allow=(f"contoso/lib#{'a' * 40}",)),
        )
        self.assertTrue(allowed)

    def test_prefetch_allows_pinned_package_identity_until_commit_is_known(self):
        from apm_cli.policy.install_preflight import identity_policy_denial
        from apm_cli.policy.schema import ApmPolicy

        package = DependencyReference.parse("contoso/lib")
        other = DependencyReference.parse("contoso/other")
        policy = ApmPolicy(
            enforcement="block",
            dependencies=DependencyPolicy(allow=(f"contoso/lib#{'a' * 40}",)),
        )

        assert identity_policy_denial(package, policy) is None
        assert identity_policy_denial(other, policy) is not None

    def test_no_rules_everything_allowed(self):
        policy = DependencyPolicy()
        allowed, reason = check_dependency_allowed(
            DependencyReference.parse("anything/here"),
            policy,
        )
        self.assertTrue(allowed)
        self.assertEqual(reason, "")

    def test_deny_pattern_with_double_wildcard(self):
        policy = DependencyPolicy(deny=["untrusted/**"])
        allowed, _reason = check_dependency_allowed(
            DependencyReference.parse("untrusted/deep/nested"),
            policy,
        )
        self.assertFalse(allowed)

    def test_exported_string_api_remains_case_sensitive(self):
        policy = DependencyPolicy(allow=["DevExpGbb/**"])

        allowed, reason = check_dependency_allowed(
            "devexpgbb/secure-baseline",
            policy,
        )

        self.assertFalse(allowed)
        self.assertIn("not in allowed sources", reason)


class TestCheckMcpAllowed(unittest.TestCase):
    """Test MCP server allow/deny logic."""

    def test_deny_wins(self):
        policy = McpPolicy(
            allow=["trusted/*"],
            deny=["trusted/bad"],
        )
        allowed, reason = check_mcp_allowed("trusted/bad", policy)
        self.assertFalse(allowed)
        self.assertIn("denied", reason)

    def test_empty_allow_deny_only(self):
        policy = McpPolicy(deny=["bad-server"])
        allowed, reason = check_mcp_allowed("good-server", policy)  # noqa: RUF059
        self.assertTrue(allowed)

    def test_allowlist_blocks_unlisted(self):
        policy = McpPolicy(allow=["approved/*"])
        allowed, reason = check_mcp_allowed("rogue-server", policy)
        self.assertFalse(allowed)
        self.assertIn("not in allowed sources", reason)

    def test_allowlist_permits_match(self):
        policy = McpPolicy(allow=["approved/*"])
        allowed, reason = check_mcp_allowed("approved/tool", policy)  # noqa: RUF059
        self.assertTrue(allowed)

    def test_no_rules_all_allowed(self):
        policy = McpPolicy()
        allowed, reason = check_mcp_allowed("anything", policy)  # noqa: RUF059
        self.assertTrue(allowed)


if __name__ == "__main__":
    unittest.main()


_SUBPATH = "contoso/skills/skills/lint"


@pytest.mark.parametrize(
    ("rule", "allowed"),
    [
        ({"deny": ("contoso/skills",)}, False),
        ({"deny": ("contoso/*",)}, False),
        ({"deny": ("github.com/contoso/skills",)}, False),
        ({"deny": ("contoso/skills/skills/lint",)}, False),
        ({"deny": ("contoso/skills/skills/other",)}, True),
        ({"deny": ("contoso/other",)}, True),
        ({"allow": ("contoso/skills",)}, False),
        ({"allow": ("contoso/*",)}, False),
        ({"allow": ("contoso/skills/**",)}, True),
        ({"allow": ("contoso/skills/skills/other",)}, False),
    ],
    ids=[
        "deny-repo",
        "deny-owner-glob",
        "deny-host-repo",
        "deny-exact-subpath",
        "deny-other-subpath",
        "deny-other-repo",
        "allow-repo-is-exact",
        "allow-owner-glob-is-exact",
        "allow-repo-subtree",
        "allow-other-subpath",
    ],
)
def test_a_deny_matches_the_repository_of_a_subpath_package(rule, allowed, monkeypatch) -> None:
    """req-pl-018 (a): a deny matches a package at a virtual path by its full path or by
    its repository coordinate; an allow matches the full path only."""
    monkeypatch.delenv("GITHUB_HOST", raising=False)
    policy = DependencyPolicy(**rule)

    verdict, reason = check_dependency_allowed(DependencyReference.parse(_SUBPATH), policy)

    assert verdict is allowed, reason


_LEGACY = "contoso.visualstudio.com"


@pytest.mark.parametrize(
    "declared",
    [
        f"{_LEGACY}/contoso/P/R",
        f"{_LEGACY}/contoso/P/R/skills/lint",
        f"{_LEGACY}/P/_git/R",
        f"{_LEGACY}/P/_git/R/skills/lint",
    ],
    ids=["org-path", "org-path-subpath", "git-form", "git-form-subpath"],
)
@pytest.mark.parametrize(
    "deny", ["contoso/P/R", f"{_LEGACY}/contoso/P/R"], ids=["hostless", "host"]
)
@pytest.mark.parametrize("judged", ["declared", "locked"])
def test_a_deny_on_a_legacy_azure_devops_repository_matches_every_spelling(
    declared: str, deny: str, judged: str
) -> None:
    """The organization a legacy host serves is part of the identity in every spelling,
    so a deny naming the repository matches the package, declared or read from the lock
    (as a transitive dependency, install --frozen and audit --ci read it)."""
    from apm_cli.deps.lockfile import LockedDependency

    reference = DependencyReference.parse(declared)
    if judged == "locked":
        reference = LockedDependency.from_dependency_ref(
            reference, resolved_commit="a" * 40, depth=2, resolved_by=None
        ).to_dependency_ref()

    allowed, reason = check_dependency_allowed(reference, DependencyPolicy(deny=(deny,)))

    assert not allowed, (reference.get_canonical_dependency_string(), reason)


@pytest.mark.parametrize(
    "declared", [f"{_LEGACY}/zz/P/R", f"{_LEGACY}/P/R/skills/lint"], ids=["other-org", "no-org"]
)
def test_a_legacy_azure_devops_path_naming_another_organization_is_refused(declared: str) -> None:
    with pytest.raises(
        ValueError, match=r"serves the Azure DevOps organization 'contoso'"
    ) as raised:
        DependencyReference.parse(declared)

    assert f"'{_LEGACY}/contoso/<project>/<repo>[/<path>]'" in str(raised.value)
    assert f"'{_LEGACY}/<project>/_git/<repo>[/<path>]'" in str(raised.value)


@pytest.mark.parametrize(
    "declared",
    [
        f"https://{_LEGACY}/zz/P/R",
        f"https://{_LEGACY}/zz/P/R.git",
        {"git": f"https://{_LEGACY}/zz/P/R", "path": "skills/lint"},
        f"https://{_LEGACY}/zz/P/_git/R/skills/lint",
    ],
    ids=["https", "https-dot-git", "object-git-path", "https-git-subpath"],
)
def test_a_legacy_azure_devops_url_naming_another_organization_is_refused(declared) -> None:
    parse = (
        DependencyReference.parse_from_dict
        if isinstance(declared, dict)
        else DependencyReference.parse
    )

    with pytest.raises(ValueError, match=r"serves the Azure DevOps organization 'contoso'"):
        parse(declared)


@pytest.mark.parametrize(
    ("declared", "identity"),
    [
        (f"{_LEGACY}/DefaultCollection/P/R", "contoso/P/R"),
        (f"{_LEGACY}/defaultcollection/P/R/skills/lint", "contoso/P/R/skills/lint"),
        (f"https://{_LEGACY}/DefaultCollection/P/_git/R", "contoso/P/R"),
        (f"https://{_LEGACY}/DefaultCollection/P/R", "contoso/P/R"),
    ],
    ids=["shorthand", "shorthand-subpath", "url-git", "url"],
)
def test_the_legacy_default_collection_segment_names_the_hosts_organization(
    declared: str, identity: str
) -> None:
    reference = DependencyReference.parse(declared)

    assert reference.get_canonical_dependency_string() == identity
    allowed, _ = check_dependency_allowed(reference, DependencyPolicy(deny=("contoso/P/R",)))
    assert not allowed


@pytest.mark.parametrize(
    ("declared", "virtual_path"),
    [
        (f"{_LEGACY}/DefaultCollection/P/_git/R", None),
        (f"{_LEGACY}/DefaultCollection/P/_git/R/skills/lint", "skills/lint"),
        (f"https://{_LEGACY}/DefaultCollection/P/_git/R", None),
        (f"https://{_LEGACY}/DefaultCollection/P/_git/R/skills/lint", "skills/lint"),
        (f"https://{_LEGACY}/contoso/P/_git/R/skills/lint", "skills/lint"),
    ],
    ids=["shorthand", "shorthand-subpath", "url", "url-subpath", "url-organization-subpath"],
)
def test_a_default_collection_path_names_the_repository_after_git(
    declared: str, virtual_path: str | None
) -> None:
    reference = DependencyReference.parse(declared)

    assert reference.repo_url == "contoso/P/R"
    assert reference.virtual_path == virtual_path
    assert reference.to_clone_url() == f"https://{_LEGACY}/P/_git/R"
    allowed, _ = check_dependency_allowed(reference, DependencyPolicy(deny=("contoso/P/R",)))
    assert not allowed


@pytest.mark.parametrize(
    "declared",
    [
        f"{_LEGACY}/DefaultCollection/_git/R",
        f"{_LEGACY}/DefaultCollection/_git/R/skills/lint",
        f"https://{_LEGACY}/DefaultCollection/_git/R",
        f"https://{_LEGACY}/DefaultCollection/_git/R/skills/lint",
        f"{_LEGACY}/DefaultCollection/P/X/_git/R/skills/lint",
    ],
    ids=["shorthand", "shorthand-subpath", "url", "url-subpath", "two-project-segments"],
)
def test_a_legacy_path_without_one_project_before_git_is_refused(declared: str) -> None:
    """The repository is the segment after ``_git``: a path naming no project (or two)
    before it is refused, never re-read as project R and repository ``skills``."""
    with pytest.raises(ValueError, match=r"one Azure DevOps project before '_git'") as raised:
        DependencyReference.parse(declared)

    assert f"'{_LEGACY}/<project>/_git/<repo>[/<path>]'" in str(raised.value)


@pytest.mark.parametrize(
    ("repo_url", "virtual_path"),
    [("zz/P/R", None), ("zz/P/R", "skills/lint"), ("DefaultCollection/P/R", None)],
    ids=["other-org", "other-org-subpath", "default-collection"],
)
def test_an_old_legacy_lock_row_is_judged_by_the_repository_it_clones(
    repo_url: str, virtual_path: str | None
) -> None:
    """A lock row written before the organization check names the repository the
    clone reads by the host's organization; install --frozen and audit --ci judge it
    as that repository, with no reinstall."""
    from apm_cli.deps.lockfile import LockedDependency

    row = LockedDependency(
        repo_url=repo_url,
        host=_LEGACY,
        resolved_commit="a" * 40,
        depth=2,
        virtual_path=virtual_path,
        is_virtual=virtual_path is not None,
    )

    allowed, reason = check_dependency_allowed(
        row.to_dependency_ref(), DependencyPolicy(deny=("contoso/P/R",))
    )

    assert not allowed, reason
