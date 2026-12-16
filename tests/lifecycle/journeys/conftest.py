"""Fixtures shared by the journey modules (tests/lifecycle/journeys, #4110).

``journey_twins`` lives here, not in a test module, so every module that
replays journeys shares one publish per session: a module that imported it
would register a second session fixture and republish every twin.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from pathlib import Path

import pytest

from tests.lifecycle.journeys.twins import publish_twins

HERE = Path(__file__).parent


@pytest.fixture(scope="session")
def journey_twins(lifecycle_template, tmp_path_factory) -> Mapping[str, Path]:
    """Content twins of the upstream repositories, served by the world (once per session).

    Every ``twins_<group>.py`` beside this module plugs in by exporting
    ``publish_<group>_twins(services, root, env) -> dict[str, Path]``.
    """
    root = tmp_path_factory.mktemp("journey-twins")
    services, env = lifecycle_template.services, lifecycle_template.env
    published = dict(publish_twins(services, root / "core", env))
    for path in sorted(HERE.glob("twins_*.py")):
        group = path.stem.removeprefix("twins_")
        module = importlib.import_module(f"tests.lifecycle.journeys.{path.stem}")
        publish = getattr(module, f"publish_{group}_twins")
        added = publish(services, root / path.stem, env)
        clash = set(added) & set(published)
        assert not clash, f"{path.name} republishes {sorted(clash)}"
        published.update(added)
    return published
