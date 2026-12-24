"""Run the Codex-marked integration tests and require a result for each case."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

_NODE_ID_PROPERTY = "apm_codex_node_id"


class _Collection:
    def __init__(self) -> None:
        self.node_ids: set[str] = set()

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        for item in session.items:
            self.node_ids.add(item.nodeid)
            item.user_properties.append((_NODE_ID_PROPERTY, item.nodeid))


def main() -> int:
    collection = _Collection()
    with TemporaryDirectory(prefix="apm-codex-results-") as directory:
        report = Path(directory) / "junit.xml"
        exit_code = pytest.main(
            [
                "-v",
                "--color=no",
                "-p",
                "no:cacheprovider",
                "-o",
                "xfail_strict=true",
                "--junitxml",
                str(report),
                "-m",
                "requires_runtime_codex",
                "tests/integration",
            ],
            plugins=[collection],
        )
        outcomes: dict[str, str] = {}
        try:
            # The report is written by this pytest invocation in a private directory.
            for case in ET.parse(report).findall(".//testcase"):  # noqa: S314
                # Pytest also reports skips while importing unselected modules.
                prop = case.find(f"./properties/property[@name='{_NODE_ID_PROPERTY}']")
                if prop is None:
                    continue
                node_id = prop.attrib["value"]
                # A failing call and a failing teardown can produce two JUnit
                # entries for one node. Count it once, with failure taking priority.
                if case.find("failure") is not None or case.find("error") is not None:
                    outcomes[node_id] = "failed"
                elif case.find("skipped") is not None:
                    if outcomes.get(node_id) != "failed":
                        outcomes[node_id] = "skipped"
                elif node_id in outcomes:
                    print(f"[x] Duplicate result for {node_id}")
                    outcomes[node_id] = "failed"
                else:
                    outcomes[node_id] = "passed"
        except (OSError, ET.ParseError) as error:
            print(f"[x] Could not read the Codex test report: {error}")

    skipped = sum(result == "skipped" for result in outcomes.values())
    failed = sum(result == "failed" for result in outcomes.values())
    passed = len(outcomes) - skipped - failed
    collected = len(collection.node_ids)
    print(
        f"[i] Codex integration tests: collected={collected}, "
        f"passed={passed}, failed={failed}, skipped={skipped}"
    )
    if not collected or outcomes.keys() != collection.node_ids or skipped:
        print("[x] Expected a pass or fail result for every selected Codex integration test.")
        return 1
    return int(exit_code or bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
