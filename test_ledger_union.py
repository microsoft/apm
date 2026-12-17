"""Fixture tests for ledger_union.py (stdlib unittest: python3 -m unittest test_ledger_union)."""

from __future__ import annotations

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import ledger_union as lu

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"


def _ledger(**fields: object) -> dict:
    row = {
        "issue": 1,
        "pr": [10],
        "summary": "s",
        "regression_tests": ["t::a", "t::b"],
        "negative_control": "n",
    }
    row.update(fields)
    return row


class _Files:
    def __init__(self, test: unittest.TestCase) -> None:
        self.dir = Path(tempfile.mkdtemp())
        test.addCleanup(shutil.rmtree, self.dir, True)

    def write(self, name: str, value: object) -> str:
        path = self.dir / name
        path.write_text(lu.dump(value), encoding="ascii")
        return str(path)

    def run(self, base: object, ours: object, theirs: object, *flags: str):
        b = "-" if base is None else self.write("base.json", base)
        o, t = self.write("ours.json", ours), self.write("theirs.json", theirs)
        out = self.dir / "out.json"
        if out.exists():
            out.unlink()
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = lu.main([b, o, t, str(out), *flags])
        return code, stdout.getvalue(), out


class ReproducesDeclaredResolutions(unittest.TestCase):
    """F2's 1bf7b5bb and 3016c7ce and C2's 938d56a9, byte for byte (see fixtures/*/SOURCE.txt)."""

    def test_each_resolution_is_reproduced_byte_for_byte(self) -> None:
        for case in ("1bf7b5bb", "3016c7ce", "938d56a9"):
            with self.subTest(case=case):
                d = FIXTURES / case
                scratch = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, scratch, True)
                out = scratch / "out.json"
                code = lu.main([str(d / "base.json"), str(d / "ours.json"), str(d / "theirs.json"), str(out)])
                self.assertEqual(code, 0)
                self.assertEqual(out.read_bytes(), (d / "expected.json").read_bytes())

    def test_strict_scalars_names_the_one_sided_scalar_changes(self) -> None:
        d = FIXTURES / "3016c7ce"
        stdout = io.StringIO()
        scratch = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, scratch, True)
        out = scratch / "out.json"
        with redirect_stdout(stdout):
            code = lu.main([str(d / "base.json"), str(d / "ours.json"), str(d / "theirs.json"), str(out), "--strict-scalars"])
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        paths = sorted(line.split()[1] for line in stdout.getvalue().splitlines())
        self.assertEqual(paths, ["$.negative_control", "$.why_missed"])


class UnionRules(unittest.TestCase):
    def setUp(self) -> None:
        self.files = _Files(self)

    def merged(self, code: int, out: Path) -> dict:
        self.assertEqual(code, 0)
        return json.loads(out.read_text(encoding="ascii"))

    def test_add_only_keeps_ours_order_then_appends_theirs(self) -> None:
        base = _ledger()
        ours = _ledger(regression_tests=["t::a", "t::b", "t::o1"])
        theirs = _ledger(regression_tests=["t::a", "t::b", "t::m1", "t::m2"])
        code, _, out = self.files.run(base, ours, theirs)
        self.assertEqual(self.merged(code, out)["regression_tests"], ["t::a", "t::b", "t::o1", "t::m1", "t::m2"])

    def test_a_row_both_sides_added_appears_once(self) -> None:
        base = _ledger()
        both = _ledger(regression_tests=["t::a", "t::b", "t::new"], pr=[10, 11])
        code, _, out = self.files.run(base, both, both)
        merged = self.merged(code, out)
        self.assertEqual(merged["regression_tests"], ["t::a", "t::b", "t::new"])
        self.assertEqual(merged["pr"], [10, 11])

    def test_a_scalar_both_sides_changed_differently_fails(self) -> None:
        code, stdout, out = self.files.run(_ledger(), _ledger(summary="ours"), _ledger(summary="theirs"))
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertEqual(stdout, 'CONFLICT $.summary base="s" ours="ours" theirs="theirs"\n')

    def test_a_tip_removal_stays_removed(self) -> None:
        base = _ledger()
        ours = _ledger(regression_tests=["t::b"])
        theirs = _ledger(regression_tests=["t::a", "t::b", "t::m"])
        code, _, out = self.files.run(base, ours, theirs)
        self.assertEqual(self.merged(code, out)["regression_tests"], ["t::b", "t::m"])

    def test_a_member_removal_of_a_row_the_tip_keeps_fails(self) -> None:
        base = _ledger()
        ours = _ledger(regression_tests=["t::a", "t::b", "t::o"])
        theirs = _ledger(regression_tests=["t::b"])
        code, stdout, out = self.files.run(base, ours, theirs)
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertEqual(stdout, 'CONFLICT $.regression_tests["t::a"] base="t::a" ours="t::a" theirs=<absent>\n')

    def test_a_member_removing_a_field_the_tip_has_fails(self) -> None:
        theirs = _ledger()
        del theirs["negative_control"]
        code, stdout, _ = self.files.run(_ledger(), _ledger(), theirs)
        self.assertEqual(code, 1)
        self.assertIn("CONFLICT $.negative_control ", stdout)

    def test_an_untouched_non_canonical_ledger_round_trips_byte_identical(self) -> None:
        raw = (FIXTURES / "noncanonical-6305.json").read_bytes()
        self.assertNotEqual(lu.dump(json.loads(raw)).encode("ascii"), raw)
        path = self.files.dir / "same.json"
        path.write_bytes(raw)
        out = self.files.dir / "out.json"
        self.assertEqual(lu.main([str(path), str(path), str(path), str(out)]), 0)
        self.assertEqual(out.read_bytes(), raw)

    def test_the_union_is_deterministic_and_idempotent(self) -> None:
        d = FIXTURES / "938d56a9"
        first = self.files.dir / "first.json"
        again = self.files.dir / "again.json"
        args = [str(d / "base.json"), str(d / "ours.json"), str(d / "theirs.json")]
        self.assertEqual(lu.main([*args, str(first)]), 0)
        self.assertEqual(lu.main([*args, str(again)]), 0)
        self.assertEqual(first.read_bytes(), again.read_bytes())
        # Merging the result with either side again changes nothing.
        third = self.files.dir / "third.json"
        self.assertEqual(lu.main([args[0], str(first), args[2], str(third)]), 0)
        self.assertEqual(third.read_bytes(), first.read_bytes())

    def test_an_add_add_without_a_base_unions_both(self) -> None:
        code, _, out = self.files.run(None, _ledger(pr=[10]), _ledger(pr=[10, 12]))
        self.assertEqual(self.merged(code, out)["pr"], [10, 12])

    def test_a_bad_invocation_or_unparsable_input_exits_2(self) -> None:
        self.assertEqual(lu.main(["only", "two"]), 2)
        bad = self.files.dir / "bad.json"
        bad.write_text("{", encoding="ascii")
        good = self.files.write("good.json", _ledger())
        self.assertEqual(lu.main(["-", str(bad), good, str(self.files.dir / "o.json")]), 2)


if __name__ == "__main__":
    unittest.main()


def _owners(*rows: dict) -> dict:
    return {"version": 1, "owners": list(rows)}


def _row(rid: str = "r", **fields: object) -> dict:
    row = {"id": rid, "decision": "d", "owner": "o", "selectors": ["a.py", "b.py"], "guards": ["g"]}
    row.update(fields)
    return row


class OwnersMode(unittest.TestCase):
    """--owners: three-way removals honoured, rows matched by id (OPS, QL condition f)."""

    def run_owners(self, base, ours, theirs):
        merged, conflicts = lu.union(base, ours, theirs, owners=True)
        return merged, conflicts

    def test_a_selector_the_member_drops_stays_dropped(self) -> None:
        merged, conflicts = self.run_owners(
            _owners(_row()), _owners(_row()), _owners(_row(selectors=["a.py"]))
        )
        self.assertEqual(conflicts, [])
        self.assertEqual(merged["owners"][0]["selectors"], ["a.py"])

    def test_a_row_one_side_removed_and_the_other_edited_fails(self) -> None:
        """Delete/modify fails back to the owner (QL): a silent keep could resurrect
        a stale owner row for code that moved."""
        edited = _owners(_row(selectors=["a.py", "b.py", "c.py"]))
        files = _Files(self)
        for ours, theirs, shown in (
            (_owners(), edited, "ours=<absent>"),
            (edited, _owners(), "theirs=<absent>"),
        ):
            code, stdout, out = files.run(_owners(_row()), ours, theirs, "--owners")
            self.assertEqual(code, 1)
            self.assertFalse(out.exists())
            self.assertTrue(stdout.startswith("CONFLICT $.owners[r] "), stdout)
            self.assertIn(shown, stdout)
        merged, conflicts = self.run_owners(_owners(_row()), _owners(), _owners(_row()))
        self.assertEqual(conflicts, [])
        self.assertEqual(merged["owners"], [])  # removed and untouched: stays removed

    def test_additions_on_both_sides_dedupe_in_ours_order(self) -> None:
        merged, conflicts = self.run_owners(
            _owners(_row()),
            _owners(_row(selectors=["a.py", "b.py", "x.py"]), _row("new")),
            _owners(_row(selectors=["a.py", "y.py", "b.py", "x.py"]), _row("new")),
        )
        self.assertEqual(conflicts, [])
        self.assertEqual(merged["owners"][0]["selectors"], ["a.py", "b.py", "x.py", "y.py"])
        self.assertEqual([r["id"] for r in merged["owners"]], ["r", "new"])

    def test_an_owner_sentence_both_sides_changed_fails(self) -> None:
        files = _Files(self)
        code, stdout, out = files.run(
            _owners(_row()), _owners(_row(owner="ours")), _owners(_row(owner="theirs")), "--owners"
        )
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertTrue(stdout.startswith("CONFLICT $.owners[r].owner "), stdout)

    def test_the_6635_owners_merge_matches_its_declared_resolution_but_the_owner(self) -> None:
        """Real case (fixtures/owners-6635/SOURCE.txt): the one field both sides changed,
        the owner sentence, fails; every other field unions as the approved c9303851."""
        d = FIXTURES / "owners-6635"
        load = lambda name: json.loads((d / name).read_text(encoding="utf-8"))  # noqa: E731
        base, ours, theirs, resolved = (
            load(n) for n in ("base.json", "ours.json", "theirs.json", "c9303851.json")
        )
        merged, conflicts = lu.union(base, ours, theirs, owners=True)

        self.assertEqual(
            [c.split(" base=")[0] for c in conflicts],
            ["CONFLICT $.owners[deployment-provenance-state].owner"],
        )
        rows = {r["id"]: r for r in merged["owners"]}
        ref = {r["id"]: r for r in resolved["owners"]}
        mine = {r["id"]: r for r in ours["owners"]}
        row = "deployment-provenance-state"
        self.assertEqual(set(rows[row]["selectors"]), set(ref[row]["selectors"]))
        self.assertEqual(rows[row]["guards"], mine[row]["guards"])
        self.assertEqual([i for i in mine if i != row and rows[i] != mine[i]], [])

    def test_an_unchanged_owners_file_round_trips_and_a_change_rewrites_only_its_row(self) -> None:
        raw = (FIXTURES / "owners-6635" / "ours.json").read_bytes()
        ours = json.loads(raw)
        self.assertEqual(lu.render_owners(ours, raw), raw)
        changed = json.loads(raw)
        changed["owners"][0]["guards"] = [*changed["owners"][0]["guards"], "extra-guard"]
        out = lu.render_owners(changed, raw).decode("utf-8")
        self.assertEqual(json.loads(out), changed)
        first_id = ours["owners"][0]["id"]
        rest = raw.decode("utf-8").split(f'"id": "{first_id}"', 1)[1].split("\n    },\n", 1)[1]
        self.assertTrue(out.endswith(rest), "rows after the changed one keep their bytes")
