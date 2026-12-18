"""Tests for DependencyTree node lookup with pinned references (#1846)."""

from __future__ import annotations

import pytest

from apm_cli.deps.dependency_graph import DependencyNode, DependencyTree
from apm_cli.models.apm_package import APMPackage, DependencyReference

pytestmark = pytest.mark.unit


def _make_node(repo_url: str, reference: str | None = None, depth: int = 1, parent=None):
    dep_ref = DependencyReference(repo_url=repo_url, reference=reference)
    pkg = APMPackage(name=repo_url.split("/")[-1], version="0.0.0")
    return DependencyNode(package=pkg, dependency_ref=dep_ref, depth=depth, parent=parent)


class TestDependencyTreeGetNode:
    """get_node() must find nodes regardless of whether they have a pinned ref."""

    def test_get_node_without_reference(self):
        root = APMPackage(name="root", version="1.0.0")
        tree = DependencyTree(root_package=root)

        node = _make_node("owner/repo")
        tree.add_node(node)

        assert tree.get_node("owner/repo") is node

    def test_get_node_with_pinned_reference(self):
        """Nodes stored with get_id() = 'repo#sha' must be found by unique_key = 'repo'."""
        root = APMPackage(name="root", version="1.0.0")
        tree = DependencyTree(root_package=root)

        node = _make_node("prisma/skills", reference="0b8e83cddde30b3e028fb4e0f6770948c6160e08")
        tree.add_node(node)

        # get_id() includes the reference
        assert node.get_id() == "prisma/skills#0b8e83cddde30b3e028fb4e0f6770948c6160e08"
        # get_node() should still find it by unique_key (without reference)
        assert tree.get_node("prisma/skills") is node

    def test_get_node_transitive_with_parent(self):
        """Transitive dep with ref: parent is accessible via get_node() lookup."""
        root = APMPackage(name="root", version="1.0.0")
        tree = DependencyTree(root_package=root)

        parent_node = _make_node("_local/agent-config", depth=1)
        tree.add_node(parent_node)

        child_node = _make_node(
            "prisma/skills",
            reference="0b8e83cddde30b3e028fb4e0f6770948c6160e08",
            depth=2,
            parent=parent_node,
        )
        tree.add_node(child_node)

        found = tree.get_node("prisma/skills")
        assert found is not None
        assert found.parent is parent_node
        assert found.parent.dependency_ref.repo_url == "_local/agent-config"

    def test_get_node_preserves_first_ref_for_same_unique_key(self):
        """The unique-key index follows the graph's first-wins conflict policy."""
        root = APMPackage(name="root", version="1.0.0")
        tree = DependencyTree(root_package=root)

        first_node = _make_node("owner/repo", reference="1111111")
        second_node = _make_node("owner/repo", reference="2222222")
        tree.add_node(first_node)
        tree.add_node(second_node)

        assert tree.get_node("owner/repo") is first_node


class TestClaimMarketplaceSource:
    """Two root marketplace declarations may not share one Git source (#6406)."""

    @staticmethod
    def _declared(marketplace: str) -> DependencyReference:
        return DependencyReference.parse_from_dict({"name": "review", "marketplace": marketplace})

    def test_a_second_label_for_one_source_is_refused_by_name(self):
        tree = DependencyTree(root_package=APMPackage(name="root", version="1.0.0"))
        source = DependencyReference.parse("git.example.invalid/acme/skills")

        assert tree.claim_marketplace_source(self._declared("acme"), source) is source
        assert tree.claim_marketplace_source(self._declared("mirror"), source) is None

        assert tree.shared_marketplace_source is True
        assert tree.declaration_errors == [
            "review@acme and review@mirror resolve to the same Git source "
            "git.example.invalid/acme/skills; apm.lock.yaml records one marketplace per "
            "Git source, so the project could not be updated. Keep one of them in apm.yml, "
            "then run 'apm install' to record the one you keep in apm.lock.yaml, then run "
            "'apm update'."
        ]

    def test_distinct_sources_and_a_repeated_label_are_not_this_rule(self):
        tree = DependencyTree(root_package=APMPackage(name="root", version="1.0.0"))
        one = DependencyReference.parse("git.example.invalid/acme/skills")
        other = DependencyReference.parse("git.example.invalid/acme/other")

        assert tree.claim_marketplace_source(self._declared("acme"), one) is one
        assert tree.claim_marketplace_source(self._declared("mirror"), other) is other
        assert tree.claim_marketplace_source(self._declared("acme"), one) is one
        assert tree.claim_marketplace_source(self._declared("acme"), None) is None
        assert tree.declaration_errors == []
        assert tree.shared_marketplace_source is False

    def test_a_repeated_declaration_in_another_letter_case_is_not_this_rule(self):
        tree = DependencyTree(root_package=APMPackage(name="root", version="1.0.0"))
        source = DependencyReference.parse("git.example.invalid/acme/skills")
        recased = DependencyReference.parse_from_dict({"name": "Review", "marketplace": "ACME"})

        assert tree.claim_marketplace_source(self._declared("acme"), source) is source
        assert tree.claim_marketplace_source(recased, source) is source
        assert tree.declaration_errors == []
        assert tree.shared_marketplace_source is False
