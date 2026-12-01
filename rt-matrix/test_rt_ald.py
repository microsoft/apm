"""Alias-widening drop rows only (head-only CI)."""

import pytest
from test_rt_al import test_AL_alias_markers_never_adopt_user_twin as _cell


@pytest.mark.parametrize("op", ["drop_hooks", "drop_then_install", "drop_then_uninstall", "reinstall"])
@pytest.mark.parametrize("form", ["canon_plus_leaf", "leaf_plus_canon", "canon_only_control"])
@pytest.mark.parametrize("kind", ["remote", "local"])
def test_ALD(tmp_path, kind, form, op):
    _cell(tmp_path, kind, form, op)
