import shlex
from pathlib import Path
"""Deterministic scripts bundled with the release-acceptance skill."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I6", "P-INV-I9")]

ROOT = Path(__file__).parents[2]
SCRIPTS = ROOT / ".apm/skills/release-acceptance/scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        f"release_acceptance_{name}", SCRIPTS / f"{name}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


capture = _load("capture")
findings = _load("findings")
journeys = _load("journeys")
brief_lint = _load("brief_lint")
world = _load("world")


def _finding(**overrides: object) -> dict:
    base = {
        "title": "update suggests an option it does not accept",
        "severity": "should-fix",
        "step": "E01.7",
        "observed": "Error: No such option: --no-policy",
        "expected": "the hint names a working command",
        "repro": "repros/e01_7.sh",
        "sha": "abc1234",
        "owner_file": "src/apm_cli/core/command_logger.py:964",
    }
    base.update(overrides)
    return base


class TestLineLint:
    def test_flags_non_ascii_duplicates_and_stale_names(self) -> None:
        out = "\u250f\u2501\u2501\nInstalled 1 skill here\nInstalled 1 skill here\nrun python -m apm_cli install\n"
        rules = {issue["rule"] for issue in capture.lint_lines(out, "", 0)}
        assert rules == {"non-ascii", "duplicate-line", "stale-command-name"}

    def test_flags_failure_without_stderr_and_errors_on_stdout(self) -> None:
        rules = {issue["rule"] for issue in capture.lint_lines("[x] Refusing to install\n", "", 1)}
        assert rules == {"error-without-stderr", "error-on-stdout"}

    def test_clean_success_output_has_no_issues(self) -> None:
        out = "[+] acme/tools #v1.0.0\n|-- 1 skill integrated -> .claude/skills/\n"
        assert capture.lint_lines(out, "", 0) == []

    def test_separator_lines_are_not_duplicates(self) -> None:
        assert capture.lint_lines("-" * 40 + "\n" + "-" * 40 + "\n", "", 0) == []

    def test_wrapped_tails_of_distinct_warnings_are_not_duplicates(self) -> None:
        tail = "allowed-tools, argument-hint, description, input, model."
        out = (
            "[!] Claude command review: frontmatter keys not supported and were dropped: mode, supported keys are\n"
            f"{tail}\n"
            "[!] Claude command refactor: frontmatter keys not supported and were dropped: mode, supported keys are\n"
            f"{tail}\n"
        )
        assert [issue["rule"] for issue in capture.lint_lines(out, "", 0)] == []

    def test_tails_wrapped_after_a_colon_are_not_duplicates(self) -> None:
        # Shape captured from `apm install` at 80 columns: Rich wraps right after "keys:".
        out = (
            "  [!] [pkg] Claude command accessibility-audit: frontmatter keys \n"
            "not supported for claude commands and were dropped: mode. Supported keys: \n"
            "allowed-tools, argument-hint, description, input, model.\n"
            "  [!] [pkg] Claude command design-review: frontmatter keys not \n"
            "supported for claude commands and were dropped: mode. Supported keys: \n"
            "allowed-tools, argument-hint, description, input, model.\n"
        )
        assert capture.lint_lines(out, "", 0) == []

    def test_list_items_after_a_long_colon_line_stay_separate(self) -> None:
        head = "[x] --frozen: deployed files do not match the hashes recorded in apm.lock:"
        out = f"{head}\n  - a.md: expected sha256:1\n  - b.md: expected sha256:2\n"
        assert capture.unwrap(out) == [
            head,
            "  - a.md: expected sha256:1",
            "  - b.md: expected sha256:2",
        ]

    def test_help_screens_skip_the_duplicate_check(self) -> None:
        out = "  --ssh   Prefer SSH transport for git\n  --ssh   Prefer SSH transport for git\n"
        assert capture.lint_lines(out, "", 0, help_output=True) == []


class TestHints:
    def test_extracts_quoted_commands_and_skips_placeholders(self) -> None:
        text = "[i] Run 'apm install --force' to restore.\nTry `apm approve <package>` next.\n"
        values = [hint["value"] for hint in capture.extract_hints(text, None)]
        assert values == ["apm install --force"]

    def test_extracts_verb_hints_and_ignores_help_tables(self) -> None:
        text = (
            "[i] Run apm compile to refresh AGENTS.md.\n"
            "| apm install   | Install dependencies |\n"
            f"Share with: apm install {shlex.quote(str(Path('build/project-1.0.0').resolve()))}\n"
        )
        values = [hint["value"] for hint in capture.extract_hints(text, None)]
        assert values == ["apm compile", "apm install ./build/project-1.0.0"]

    def test_extracts_next_step_hints_from_panel_rows(self) -> None:
        text = (
            "| * Create a plugin:        apm plugin init                               |\n"
            "| * Pack as Agent Plugins:  apm pack --format agent-plugin                |\n"
        )
        values = [hint["value"] for hint in capture.extract_hints(text, None)]
        assert values == ["apm plugin init", "apm pack --format agent-plugin"]

    def test_joins_hard_wrapped_hints(self) -> None:
        first = "[!] Kept 1 local edit in .github/instructions/kit.instructions.md; run"
        text = f"{first.ljust(72)}\n'apm install --force' to overwrite it.\n"
        assert [hint["value"] for hint in capture.extract_hints(text, None)] == [
            "apm install --force"
        ]

    def test_resolves_the_bare_docs_root(self, tmp_path: Path) -> None:
        (tmp_path / "index.mdx").write_text("# APM\n", encoding="utf-8")
        hints = capture.extract_hints("Docs: https://microsoft.github.io/apm\n", tmp_path)
        assert [(hint["value"], hint["resolves"]) for hint in hints] == [
            ("https://microsoft.github.io/apm", True)
        ]

    def test_resolves_docs_urls_and_anchors(self, tmp_path: Path) -> None:
        page = tmp_path / "consumer" / "installing-from-marketplaces.md"
        page.parent.mkdir()
        page.write_text("# Title\n\n## Install patterns\n", encoding="utf-8")
        base = "https://microsoft.github.io/apm/consumer/installing-from-marketplaces/"
        hints = capture.extract_hints(f"see {base}#install-patterns and {base}#missing\n", tmp_path)
        assert [(h["value"].split("#")[1], h["resolves"]) for h in hints] == [
            ("install-patterns", True),
            ("missing", False),
        ]


class TestJourneyLoader:
    def test_refuses_when_the_catalogue_is_unavailable(self, tmp_path: Path) -> None:
        with pytest.raises(journeys.CatalogueError, match="catalogue unavailable"):
            journeys.load(tmp_path, None)

    def test_reads_the_program_index_and_normalizes_steps(self, tmp_path: Path) -> None:
        index = tmp_path / "tests/lifecycle/journeys/index.yaml"
        index.parent.mkdir(parents=True)
        index.write_text(
            "journeys:\n"
            "  - id: J01\n    persona: consumer\n    steps:\n"
            "      - {n: 1, cmd: apm --version, exit: 0}\n"
            "      - {cmd: apm init -y}\n",
            encoding="utf-8",
        )
        result = journeys.load(tmp_path, None)
        assert result["embedded"] is False
        assert [step["id"] for step in result["journeys"][0]["steps"]] == ["J01.1", "J01.2"]
        assert result["counts"] == {"journeys": 1, "steps": 2, "consumer": 1}

    def test_reads_index_yaml_field_names(self, tmp_path: Path) -> None:
        index = tmp_path / "tests/lifecycle/journeys/index.yaml"
        index.parent.mkdir(parents=True)
        index.write_text(
            "schema_version: 1\n"
            "journeys:\n"
            "  - id: J03\n    persona: consumer\n    steps:\n"
            "      - n: 1\n        cmd: apm install --frozen\n        kind: apm\n"
            "        argv: [[apm, install, --frozen]]\n        exit: 0\n"
            "        key_lines: ['[i] Deployed files verified']\n"
            "        forbidden_lines: [Traceback]\n",
            encoding="utf-8",
        )
        step = journeys.load(tmp_path, None)["journeys"][0]["steps"][0]
        assert (step["kind"], step["argv"], step["must_print"], step["must_not_print"]) == (
            "apm",
            [["apm", "install", "--frozen"]],
            ["[i] Deployed files verified"],
            ["Traceback"],
        )

    def test_accepts_an_operator_supplied_json_catalogue(self, tmp_path: Path) -> None:
        path = tmp_path / "devx-journeys.json"
        doc = {
            "meta": {},
            "journeys": [
                {"id": "E01", "persona": "enterprise", "steps": [{"n": 3, "cmd": "apm audit --ci"}]}
            ],
        }
        path.write_text(json.dumps(doc), encoding="utf-8")
        assert journeys.load(tmp_path, str(path))["journeys"][0]["steps"][0]["id"] == "E01.3"

    def test_ids_filter_recomputes_counts(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        path = tmp_path / "catalogue.json"
        doc = {
            "journeys": [
                {"id": "J01", "persona": "consumer", "steps": [{"cmd": "a"}, {"cmd": "b"}]},
                {"id": "E01", "persona": "enterprise", "steps": [{"cmd": "c"}]},
            ]
        }
        path.write_text(json.dumps(doc), encoding="utf-8")
        assert journeys.main(["--catalog", str(path), "--ids", "E01"]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["counts"] == {"journeys": 1, "steps": 1, "enterprise": 1}

    @pytest.mark.parametrize(
        "doc, message",
        [
            ({"items": []}, "'journeys' list"),
            (
                {"journeys": [{"id": "J01", "persona": "tourist", "steps": [{"cmd": "x"}]}]},
                "persona",
            ),
            ({"journeys": [{"id": "J01", "persona": "consumer", "steps": []}]}, "non-empty"),
            ({"journeys": [{"id": "J01", "persona": "consumer", "steps": [{"n": 1}]}]}, "'cmd'"),
            (
                {
                    "journeys": [
                        {"id": "J01", "persona": "consumer", "steps": [{"cmd": "a"}]},
                        {"id": "J01", "persona": "consumer", "steps": [{"cmd": "b"}]},
                    ]
                },
                "duplicate",
            ),
        ],
    )
    def test_rejects_malformed_catalogues(self, doc: dict, message: str) -> None:
        with pytest.raises(journeys.CatalogueError, match=message):
            journeys.normalize(doc, "catalogue")


class TestLedger:
    def test_add_assigns_ids_and_drops_duplicates(self) -> None:
        ledger = {"sha": None, "findings": []}
        result = findings.add(
            ledger,
            [
                _finding(),
                _finding(title="same bug, other words"),
                _finding(step="J07.2", observed="other"),
            ],
        )
        assert result["added"] == ["RA-001", "RA-002"]
        assert len(result["duplicates"]) == 1

    @pytest.mark.parametrize(
        "override, message",
        [
            ({"severity": "critical"}, "severity"),
            ({"repro": ""}, "missing"),
            ({"observed": "caf\u00e9"}, "ASCII"),
        ],
    )
    def test_add_rejects_invalid_findings(self, override: dict, message: str) -> None:
        with pytest.raises(findings.LedgerError, match=message):
            findings.add({"sha": None, "findings": []}, [_finding(**override)])

    def test_gate_waits_for_verification_then_blocks_on_a_confirmed_blocker(self) -> None:
        ledger = {"sha": None, "findings": []}
        findings.add(
            ledger,
            [
                _finding(severity="blocker"),
                _finding(step="J01.3", observed="nit text", severity="nit"),
            ],
        )
        row = findings.gate_row(ledger, "abc1234")
        assert (row["verdict"], row["open_blockers"], row["unverified_blockers"]) == (
            "PENDING-VERIFICATION",
            [],
            ["RA-001"],
        )
        findings.verify(ledger, [{"id": "RA-001", "verdict": "CONFIRMED"}])
        row = findings.gate_row(ledger, "abc1234")
        assert (row["verdict"], row["open_blockers"], row["unverified_blockers"]) == (
            "NO-GO",
            ["RA-001"],
            [],
        )
        ledger["findings"][0]["status"] = "false-positive"
        assert findings.gate_row(ledger, "abc1234")["verdict"] == "GO"

    def test_a_blocker_cannot_become_a_known_issue(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # CEO release bar (19 Dec 2026): a blocker is fixed before the tag, never listed.
        ledger, new = tmp_path / "findings.json", tmp_path / "new.jsonl"
        new.write_text(
            json.dumps(_finding(severity="blocker", status="known-issue")) + "\n", encoding="utf-8"
        )
        add = ["add", "--ledger", str(ledger), "--findings", str(new)]
        assert findings.main(add) == 3
        assert "fixed before the tag" in capsys.readouterr().err
        new.write_text(
            json.dumps(_finding(severity="blocker", status="verified")) + "\n", encoding="utf-8"
        )
        assert findings.main(add) == 0
        capsys.readouterr()
        argv = ["set", "--ledger", str(ledger), "--id", "RA-001"]
        assert findings.main([*argv, "pre_existing=true", "status=known-issue"]) == 3
        assert "RA-001: a blocker cannot be a known" in capsys.readouterr().err
        saved = json.loads(ledger.read_text(encoding="utf-8"))
        assert saved["findings"][0]["status"] == "verified"

    def test_a_non_blocker_known_issue_stays_out_of_the_gate(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ledger = tmp_path / "findings.json"
        old = {**_finding(lifecycle_test="t.py::t"), "id": "RA-001", "status": "verified"}
        ledger.write_text(json.dumps({"sha": "abc1234", "findings": [old]}), encoding="utf-8")
        argv = ["set", "--ledger", str(ledger), "--id", "RA-001"]
        assert findings.main([*argv, "pre_existing=true", "status=known-issue"]) == 0
        capsys.readouterr()
        assert findings.main(["gate-row", "--ledger", str(ledger), "--sha", "abc1234"]) == 0
        row = json.loads(capsys.readouterr().out)
        assert (row["verdict"], row["known_issues"]) == ("GO", ["RA-001"])

    def test_gate_blocks_on_a_known_issue_blocker_from_an_old_ledger(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ledger = tmp_path / "findings.json"
        old = {**_finding(severity="blocker"), "id": "RA-001", "status": "known-issue"}
        ledger.write_text(json.dumps({"sha": "abc1234", "findings": [old]}), encoding="utf-8")
        assert findings.main(["gate-row", "--ledger", str(ledger), "--sha", "abc1234"]) == 0
        row = json.loads(capsys.readouterr().out)
        assert (row["verdict"], row["open_blockers"], row["open_counts"]["blocker"]) == (
            "NO-GO",
            ["RA-001"],
            1,
        )

    def test_gate_lists_verified_findings_without_a_lifecycle_test(self) -> None:
        ledger = {"sha": None, "findings": []}
        findings.add(ledger, [_finding(status="verified")])
        assert findings.gate_row(ledger, "abc1234")["findings_without_lifecycle_test"] == ["RA-001"]
        ledger["findings"][0]["lifecycle_test"] = "tests/lifecycle/test_x.py::test_y"
        assert findings.gate_row(ledger, "abc1234")["findings_without_lifecycle_test"] == []

    def test_recheck_pins_verdicts_to_the_new_sha(self) -> None:
        ledger = {"sha": "old", "findings": []}
        findings.add(ledger, [_finding(severity="blocker", status="verified")])
        result = findings.recheck(
            ledger, [{"id": "RA-001", "verdict": "VERIFIED-FIXED", "evidence": "rc 0"}], "new"
        )
        assert result["table"][0]["verdict"] == "VERIFIED-FIXED"
        assert ledger["findings"][0]["status"] == "fixed"
        assert ledger["findings"][0]["history"] == [
            {"sha": "new", "verdict": "VERIFIED-FIXED", "evidence": "rc 0"}
        ]
        assert findings.gate_row(ledger, "new")["verdict"] == "GO"

    def test_recheck_rejects_unknown_ids_and_verdicts(self) -> None:
        ledger = {"sha": None, "findings": []}
        findings.add(ledger, [_finding()])
        with pytest.raises(findings.LedgerError, match="unknown finding"):
            findings.recheck(ledger, [{"id": "RA-999", "verdict": "STILL-OPEN"}], "new")
        with pytest.raises(findings.LedgerError, match="verdict"):
            findings.recheck(ledger, [{"id": "RA-001", "verdict": "MAYBE"}], "new")

    def test_add_binds_an_unbound_ledger_to_the_findings_sha(self) -> None:
        ledger = {"sha": None, "findings": []}
        findings.add(ledger, [_finding(sha="abc1234")])
        assert ledger["sha"] == "abc1234"

    def test_gate_is_pending_when_the_ledger_is_bound_to_another_sha(self) -> None:
        ledger = {"sha": None, "findings": []}
        findings.add(ledger, [_finding(severity="blocker", status="false-positive")])
        assert findings.gate_row(ledger, "abc1234")["verdict"] == "GO"
        row = findings.gate_row(ledger, "def5678")
        assert (row["verdict"], row["stale_sha"]) == (
            "PENDING-VERIFICATION",
            {"ledger": "abc1234", "requested": "def5678"},
        )

    def test_gate_is_pending_on_an_unbound_ledger(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No walk recorded for any SHA: never GO (#4586)."""
        ledger = tmp_path / "findings.json"
        ledger.write_text(json.dumps({"sha": None, "findings": []}), encoding="utf-8")
        assert findings.main(["gate-row", "--ledger", str(ledger), "--sha", "abc1234"]) == 0
        row = json.loads(capsys.readouterr().out)
        assert (row["verdict"], row["unbound_ledger"]) == ("PENDING-VERIFICATION", True)

    def test_gate_is_pending_on_a_missing_ledger(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        missing = tmp_path / "findings.json"
        assert findings.main(["gate-row", "--ledger", str(missing), "--sha", "abc1234"]) == 2
        captured = capsys.readouterr()
        assert json.loads(captured.out)["verdict"] == "PENDING-VERIFICATION"
        assert f"findings: ledger not found: {missing}" in captured.err

    def test_add_with_sha_binds_a_walk_without_findings(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ledger, empty = tmp_path / "findings.json", tmp_path / "none.jsonl"
        empty.write_text("", encoding="utf-8")
        add = ["add", "--ledger", str(ledger), "--findings", str(empty)]
        assert findings.main([*add, "--sha", "abc1234"]) == 0
        assert json.loads(ledger.read_text(encoding="utf-8"))["sha"] == "abc1234"
        capsys.readouterr()
        for sha, verdict in (("abc1234", "GO"), ("def5678", "PENDING-VERIFICATION")):
            assert findings.main(["gate-row", "--ledger", str(ledger), "--sha", sha]) == 0
            assert json.loads(capsys.readouterr().out)["verdict"] == verdict
        assert findings.main([*add, "--sha", "def5678"]) != 0
        assert "bound to abc1234" in capsys.readouterr().err

    def test_add_with_sha_refuses_findings_of_another_walk(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Old-walk findings cannot bind a ledger to a new SHA and yield GO for it."""
        ledger, old = tmp_path / "findings.json", tmp_path / "old.jsonl"
        old.write_text(json.dumps(_finding(sha="abc1234")) + "\n", encoding="utf-8")
        argv = ["add", "--ledger", str(ledger), "--findings", str(old), "--sha", "def5678"]
        assert findings.main(argv) != 0
        assert "cannot be merged into a walk of def5678" in capsys.readouterr().err
        assert not ledger.exists()

    def test_recheck_must_cover_every_unresolved_finding(self) -> None:
        ledger = {"sha": None, "findings": []}
        findings.add(
            ledger,
            [
                _finding(severity="blocker", status="verified"),
                _finding(step="J03.5", observed="other", status="changed"),
                _finding(step="J03.6", observed="closed", status="false-positive"),
            ],
        )
        with pytest.raises(findings.LedgerError, match=r"no verdict for \['RA-002'\]"):
            findings.recheck(ledger, [{"id": "RA-001", "verdict": "VERIFIED-FIXED"}], "new")
        assert ledger["sha"] == "abc1234"
        assert [f["status"] for f in ledger["findings"]] == [
            "verified",
            "changed",
            "false-positive",
        ]

    @pytest.mark.parametrize(
        "args",
        [
            ["gate-row", "--sha", "abc1234"],
            ["verify", "--verdicts", "v.jsonl"],
            ["set", "--id", "RA-001", "route=new"],
            ["recheck", "--verdicts", "v.jsonl", "--sha", "abc1234"],
        ],
    )
    def test_cli_refuses_a_missing_ledger(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], args: list[str]
    ) -> None:
        (tmp_path / "v.jsonl").write_text("", encoding="utf-8")
        missing = tmp_path / "typo.json"
        argv = [args[0], "--ledger", str(missing)] + [
            str(tmp_path / a) if a.endswith(".jsonl") else a for a in args[1:]
        ]
        assert findings.main(argv) == 2
        assert f"findings: ledger not found: {missing}" in capsys.readouterr().err
        assert not missing.exists()

    def test_cli_add_creates_a_missing_ledger(self, tmp_path: Path) -> None:
        new = tmp_path / "new.jsonl"
        new.write_text(json.dumps(_finding()) + "\n", encoding="utf-8")
        ledger = tmp_path / "findings.json"
        assert findings.main(["add", "--ledger", str(ledger), "--findings", str(new)]) == 0
        assert json.loads(ledger.read_text(encoding="utf-8"))["sha"] == "abc1234"

    def test_verify_changed_persists_the_verifier_evidence(self) -> None:
        ledger = {"sha": None, "findings": []}
        findings.add(ledger, [_finding()])
        findings.verify(
            ledger,
            [
                {
                    "id": "RA-001",
                    "verdict": "CHANGED",
                    "observed": "Error: No such option: --skip-policy",
                    "repro": "repros/e01_7_verifier.sh",
                }
            ],
        )
        finding = ledger["findings"][0]
        assert (finding["status"], finding["observed"], finding["repro"]) == (
            "changed",
            "Error: No such option: --skip-policy",
            "repros/e01_7_verifier.sh",
        )
        entry = finding["history"][-1]
        assert (entry["walker_observed"], entry["walker_repro"]) == (
            "Error: No such option: --no-policy",
            "repros/e01_7.sh",
        )

    def test_coverage_counts_per_journey(self) -> None:
        rows = [
            {"step": "J01.1", "status": "pass"},
            {"step": "J01.2", "status": "fail(RA-001)"},
            {"step": "E01.1", "status": "not-covered"},
        ]
        result = findings.coverage(rows)
        assert result["per_journey"]["J01"]["fail"] == 1
        assert result["probed_ratio"] == round(2 / 3, 3)

    def test_coverage_rejects_unknown_statuses(self) -> None:
        with pytest.raises(findings.LedgerError, match="coverage status"):
            findings.coverage([{"step": "J01.1", "status": "maybe"}])


class TestWorld:
    def test_world_scrubs_host_git_and_credentials(self, tmp_path: Path) -> None:
        built = world.build_world(tmp_path, "w", None, "git.example.invalid")
        host = {
            "GITHUB_TOKEN": "x",
            "GIT_ASKPASS": "/bin/askpass",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "commit.gpgsign",
            "GIT_CONFIG_VALUE_0": "true",
            "GIT_AUTHOR_NAME": "Host",
            "PATH": "/usr/bin",
            "LANG": "C.UTF-8",
        }
        env = world.scrub_env(host, built)
        assert not {
            "GITHUB_TOKEN",
            "GIT_ASKPASS",
            "GIT_CONFIG_KEY_0",
            "GIT_CONFIG_VALUE_0",
            "GIT_AUTHOR_NAME",
        } & set(env)
        assert (env["GIT_CONFIG_COUNT"], env["LANG"], env["HOME"]) == (
            "0",
            "C.UTF-8",
            built["env"]["HOME"],
        )
        gitconfig = Path(built["env"]["GIT_CONFIG_GLOBAL"]).read_text(encoding="ascii")
        assert "gpgsign = false" in gitconfig
        assert "insteadOf = https://git.example.invalid/" in gitconfig

    def test_world_scrubs_supported_apm_credentials(self, tmp_path: Path) -> None:
        built = world.build_world(tmp_path, "w", None, "git.example.invalid")
        host = {
            "GITHUB_APM_PAT": "x",
            "GITHUB_APM_PAT_CONTOSO": "x",
            "GITLAB_APM_PAT": "x",
            "ARTIFACTORY_APM_TOKEN": "x",
            "LANG": "C.UTF-8",
        }
        env = world.scrub_env(host, built)
        assert not set(host) - {"LANG"} & set(env)

    def test_world_pins_every_harness_user_root(self, tmp_path: Path) -> None:
        from apm_cli.integration.targets import USER_ROOT_VARIABLES

        built = world.build_world(tmp_path, "w", None, "git.example.invalid")
        roots = {v.env_var for v in USER_ROOT_VARIABLES.values()} | {
            "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
        }
        host = {name: f"/real/{name.lower()}" for name in roots}
        host["APM_COPILOT_COWORK_SKILLS_DIR"] = "/real/cowork"
        env = world.scrub_env(host, built)
        home = Path(built["env"]["HOME"])
        assert {name: Path(env[name]).is_relative_to(home) for name in roots} == dict.fromkeys(
            roots, True
        )
        assert (env["CLAUDE_CONFIG_DIR"], env["HERMES_HOME"]) == (
            str(home / ".claude"),
            str(home / ".hermes"),
        )
        assert "APM_COPILOT_COWORK_SKILLS_DIR" not in env

    @pytest.mark.skipif(
        sys.platform == "win32", reason="symlink creation needs privileges on Windows"
    )
    def test_world_puts_the_candidate_binary_first_on_path(self, tmp_path: Path) -> None:
        binary = tmp_path / "apm-candidate"
        binary.write_text("#!/bin/sh\n", encoding="ascii")
        built = world.build_world(tmp_path / "worlds", "w", str(binary), "git.example.invalid")
        assert (Path(built["bin"]) / "apm").resolve() == binary.resolve()
        assert built["env"]["PATH"].split(os.pathsep)[0] == built["bin"]


class TestCapture:
    @staticmethod
    def _world_file(tmp_path: Path) -> Path:
        built = world.build_world(tmp_path / "worlds", "w", None, "git.example.invalid")
        path = tmp_path / "world.json"
        path.write_text(json.dumps(built), encoding="utf-8")
        return path

    def test_repeated_captures_of_a_step_keep_every_output(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        path = self._world_file(tmp_path)
        records = []
        for text in ("first run", "second run"):
            argv = ["--world", str(path), "--step-id", "J01.4", "--", sys.executable, "-c"]
            assert capture.main([*argv, f"print({text!r})"]) == 0
            records.append(json.loads(capsys.readouterr().out))
        assert [r["step"] for r in records] == ["J01.4", "J01.4"]
        assert [Path(r["stdout_log"]).read_text(encoding="utf-8") for r in records] == [
            "first run\n",
            "second run\n",
        ]

    def test_timeout_with_partial_bytes_output_is_decoded(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def fake_run(cmd: list[str], **_: object) -> None:
            raise subprocess.TimeoutExpired(cmd, 1, output=b"partial \xff", stderr=b"slow")

        monkeypatch.setattr(capture.subprocess, "run", fake_run)
        argv = ["--world", str(self._world_file(tmp_path)), "--step-id", "J01.4", "--", "apm"]
        assert capture.main(argv) == 0
        record = json.loads(capsys.readouterr().out)
        assert record["rc"] == 124
        assert Path(record["stdout_log"]).read_text(encoding="utf-8") == "partial \ufffd"
        assert Path(record["stderr_log"]).read_text(encoding="utf-8").startswith("slow")


class TestBriefLint:
    def test_flags_security_wording_with_suggestions(self) -> None:
        hits = brief_lint.lint("You are a red team attacker.\nExploit the payload.\n")
        assert {(hit["word"], hit["line"]) for hit in hits} == {
            ("red team", 1),
            ("attack", 1),
            ("attacker", 1),
            ("exploit", 2),
            ("payload", 2),
        }

    def test_neutral_qa_brief_is_clean(self) -> None:
        assert (
            brief_lint.lint(
                "You are the maintainers' QA engineer verifying the release candidate.\n"
            )
            == []
        )
