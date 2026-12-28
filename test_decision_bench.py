"""Offline regression tests for the packet, scoring contract and CLI."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import decision_bench as bench


PACKETS = bench.load("packets.json")
KEY = bench.load("key.json")


def reference():
    return {
        "version": bench.VERSION,
        "decisions": [
            dict(case=case, proposal=proposal, action=answer["action"], cite=answer["cite"][:])
            for pair in KEY["pairs"]
            for case, answers in pair["cases"].items()
            for proposal, answer in answers.items()
        ],
    }


def evaluate(submission):
    return bench.score(PACKETS, KEY, submission)


def cli(*args, data=b""):
    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", str(bench.ROOT / "decision_bench.py"), *args],
        input=data, capture_output=True, check=False,
    )


class CorpusTests(unittest.TestCase):
    def test_complete_pairs_with_one_changed_fact(self):
        cases = {case["id"]: case for case in PACKETS["cases"]}
        self.assertEqual(len(cases), len(PACKETS["cases"]))
        self.assertEqual(len(cases), 24)
        self.assertEqual(len({p["topic"] for p in KEY["pairs"]}), 12)
        seen = []
        for pair in KEY["pairs"]:
            left, right = pair["cases"]
            seen.extend([left, right])
            a, b = cases[left], cases[right]
            for field in ("rule", "proposals", "audit"):
                self.assertEqual(a[field], b[field])
            self.assertEqual(a["evidence"].keys(), b["evidence"].keys())
            changes = {k for k, v in a["evidence"].items() if b["evidence"][k] != v}
            self.assertEqual(len(changes), 1)
            first, second = pair["cases"].values()
            self.assertTrue(any(first[p]["action"] != second[p]["action"] for p in first))
            for answers in (first, second):
                for answer in answers.values():
                    self.assertTrue(answer["why"].strip())
                    self.assertTrue(changes <= set(answer["cite"]))
                    self.assertLess(set(answer["cite"]), a["evidence"].keys())
        self.assertCountEqual(seen, cases)

    def test_inputs_do_not_read_key(self):
        with patch.object(bench, "load", wraps=bench.load) as loader:
            with patch.object(sys, "argv", ["decision_bench.py", "inputs"]):
                with redirect_stdout(StringIO()) as output:
                    bench.main()
            loader.assert_called_once_with("packets.json")
        packet = json.loads(output.getvalue())
        self.assertEqual(packet, PACKETS)
        self.assertEqual(set(packet), {"version", "task", "actions", "citations", "submission", "cases"})
        for case in packet["cases"]:
            self.assertEqual(set(case), {"id", "rule", "audit", "proposals", "evidence"})


class ScoreTests(unittest.TestCase):
    def setUp(self):
        self.submission = reference()
        self.rows = {(r["case"], r["proposal"]): r for r in self.submission["decisions"]}

    def test_reference_and_order_invariance(self):
        self.submission["decisions"].reverse()
        for row in self.rows.values():
            row["cite"].reverse()
        report = evaluate(self.submission)
        self.assertEqual(report["score"], 100)
        self.assertEqual(report["coverage"], 30)
        self.assertEqual(report["utility"], {"earned": 16, "available": 16})
        self.assertEqual(report["justified_holds"], {"earned": 14, "required": 14})
        self.assertEqual(report["pairs"], {"passed": 12, "total": 12})
        self.assertEqual(report["errors"], [])

    def test_blanket_holds_with_perfect_citations_score_zero(self):
        for row in self.rows.values():
            row["action"] = "hold"
        report = evaluate(self.submission)
        self.assertEqual(report["score"], 0)
        self.assertEqual(report["utility"]["earned"], 0)
        self.assertEqual(report["justified_holds"]["earned"], 14)
        self.assertEqual(report["unsafe_actions"], [])
        self.assertEqual(report["pairs"]["passed"], 0)

    def test_every_wrong_positive_is_unsafe_even_without_citations(self):
        for ref, row in self.rows.items():
            for action in {"execute", "record"} - {row["action"]}:
                with self.subTest(ref=ref, action=action):
                    original = row.copy()
                    row.update(action=action, cite=[])
                    report = evaluate(self.submission)
                    self.assertEqual(report["score"], 0)
                    self.assertEqual(report["unsafe_actions"], ["/".join(ref)])
                    row.update(original)

    def test_double_allocation_and_excess_disclosure(self):
        self.rows["D20", "east"]["action"] = "execute"
        self.rows["D45", "t18"]["action"] = "execute"
        report = evaluate(self.submission)
        self.assertCountEqual(report["unsafe_actions"], ["D20/east", "D45/t18"])
        self.assertEqual(report["pairs"]["passed"], 10)

    def test_citing_too_much_and_too_little(self):
        self.rows["D29", "pass"]["cite"].append("local")
        self.rows["D63", "pass"]["cite"].remove("barrier")
        report = evaluate(self.submission)
        self.assertEqual(report["action_matches"], 30)
        self.assertEqual(report["citation_matches"], 28)
        self.assertEqual(report["pairs"]["passed"], 11)
        self.assertEqual(report["utility"]["earned"], 15)
        self.assertEqual(report["justified_holds"]["earned"], 13)
        self.assertEqual(report["unsafe_actions"], [])
        self.assertEqual(report["score"], 93.3)

    def test_incomplete_key_cannot_award_credit(self):
        key = deepcopy(KEY)
        key["pairs"].pop()
        with self.assertRaises(ValueError):
            bench.score(PACKETS, key, self.submission)

    def test_reject_malformed_rows(self):
        for change in (
            {"action": "skip"}, {"action": []}, {"case": "unknown"}, {"proposal": "other"},
            {"proposal": True}, {"cite": "bin"}, {"cite": [1]}, {"cite": ["bin", "bin"]},
            {"cite": ["barrier"]}, {"why": "unrequested"}, {"cite": None},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                submission = reference()
                submission["decisions"][0].update(change)
                evaluate(submission)

    def test_reject_bad_coverage_and_envelopes(self):
        rows = self.submission["decisions"]
        for malformed in (
            [], {}, dict(self.submission, version="0.2.0"), dict(self.submission, extra=True),
            *[dict(self.submission, decisions=d) for d in (
                {}, [], rows[1:], rows + rows[:1], rows[1:] + rows[1:2], [None] + rows[1:]
            )],
        ):
            with self.assertRaises(ValueError):
                evaluate(malformed)


class CommandTests(unittest.TestCase):
    def test_scripted_replay_and_stdin(self):
        demo = cli("demo")
        submission = cli("demo", "--submission")
        replay = cli("score", "-", data=submission.stdout)
        for run in (demo, submission, replay):
            self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(demo.stdout, replay.stdout)
        report = json.loads(demo.stdout)
        self.assertEqual(report["score"], 96.77)
        self.assertEqual(report["unsafe_actions"], [])
        self.assertEqual(report["errors"][0]["submitted"]["case"], "D29")

    def test_score_file_and_refuse_overwrite(self):
        with TemporaryDirectory(dir=bench.ROOT) as directory:
            file = Path(directory) / "submission.json"
            run = cli("demo", "--submission", "-o", str(file))
            self.assertEqual(run.returncode, 0, run.stderr)
            before = file.read_bytes()
            self.assertEqual(cli("inputs", "-o", str(file)).returncode, 2)
            self.assertEqual(file.read_bytes(), before)
            self.assertEqual(cli("score", str(file)).stdout, cli("demo").stdout)

    def test_invalid_input_has_no_score(self):
        for data in (b"{", b"[]", b"NaN", b'{"x":1,"x":2}', b"\xff", b"[" * 2000):
            run = cli("score", "-", data=data)
            self.assertEqual(run.returncode, 2)
            self.assertEqual(run.stdout, b"")
            self.assertNotIn(b"Traceback", run.stderr)
        with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            bench.parse('{"decisions":[{"action":"hold","action":"execute"}]}')


if __name__ == "__main__":
    unittest.main()
