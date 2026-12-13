import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from retrieval_audit import evaluate


class RetrievalAuditTests(unittest.TestCase):
    def setUp(self):
        self.truth = [{
            "slice_id": "slice", "match_id": "match", "source_sha256": "a" * 64,
            "coverage": "continuous_before_proposals", "start": 0, "end": 62,
            "rallies": [{"start": i * 10 + 1, "end": i * 10 + 7, "truth": label}
                        for i, label in enumerate(("target_play", "not_target_play",
                                                  "target_play", "unknown",
                                                  "not_target_play", "not_target_play"))],
        }]
        self.runs = [{"slice_id": "slice", "source_sha256": "a" * 64, "proposals": [
            self.proposal("correct", 1, 7),
            self.proposal("teammate", 11, 17, "reject"),
        ]}]

    @staticmethod
    def proposal(ident, start, end, decision="candidate_for_review", verdict="target_confirmed"):
        return {"id": ident, "start": start, "end": end, "decision": decision,
                "watched_verdict": verdict if decision == "candidate_for_review" else None}

    def test_missing_positive_stays_in_denominator(self):
        r = evaluate(self.truth, self.runs)
        self.assertEqual(r["conditional_gate_recall"], 1)
        self.assertEqual(r["proposal_recall"], .5)
        self.assertEqual(r["end_to_end_recall"], .5)
        self.assertEqual(r["totals"]["never_proposed"], 1)
        self.assertEqual(r["totals"]["unknown"], 1)

    def test_truncated_duplicate_wrong_player_and_multirally_not_extra_successes(self):
        self.runs[0]["proposals"].extend([
            self.proposal("duplicate", 0, 8),
            self.proposal("wrong", 12, 17, verdict="wrong_player"),
            self.proposal("partial", 21, 26),
            self.proposal("multiple", 20, 38),
        ])
        r = evaluate(self.truth, self.runs)
        self.assertEqual(r["end_to_end_recall"], .5)
        self.assertEqual(r["unique_verified_preview_yield"], .2)
        self.assertEqual(r["totals"]["duplicate_verified_previews"], 1)
        self.assertEqual(r["totals"]["promoted_wrong_player"], 1)
        self.assertEqual(r["totals"]["promoted_incomplete_or_multiple_rallies"], 3)
        self.assertEqual(r["totals"]["only_partial_or_multi_rally_proposals"], 1)

    def test_proposed_then_held_is_not_a_retrieval_miss(self):
        self.runs[0]["proposals"].append(self.proposal("held", 21, 27, "hold"))
        r = evaluate(self.truth, self.runs)
        self.assertEqual(r["proposal_recall"], 1)
        self.assertEqual(r["conditional_gate_recall"], .5)
        self.assertEqual(r["totals"]["held_or_rejected_by_gate"], 1)
        self.assertNotIn("never_proposed", r["totals"])

    def test_empty_list_counts_misses_missing_list_refused(self):
        self.runs[0]["proposals"].clear()
        self.assertEqual(evaluate(self.truth, self.runs)["totals"]["never_proposed"], 2)
        with self.assertRaisesRegex(ValueError, "Missing proposal list"):
            evaluate(self.truth, [])

    def test_duplicate_source_and_reencoded_match_refused(self):
        for patch in ({"match_id": "other"}, {"source_sha256": "b" * 64}):
            other = dict(self.truth[0], slice_id="other", **patch)
            with self.assertRaisesRegex(ValueError, "one source per match"):
                evaluate(self.truth + [other], self.runs)

    def test_missing_preview_review_and_bad_coverage_refused(self):
        rs = copy.deepcopy(self.runs)
        rs[0]["proposals"][0].pop("watched_verdict")
        with self.assertRaisesRegex(ValueError, "watch each"):
            evaluate(self.truth, rs)
        self.truth[0]["coverage"] = "handpicked"
        with self.assertRaisesRegex(ValueError, "continuous slice"):
            evaluate(self.truth, self.runs)

    def test_cli_rejects_changed_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            a, b, out = [Path(folder) / x for x in ("truth.json", "runs.json", "out.json")]
            a.write_text(json.dumps(self.truth))
            b.write_text(json.dumps(self.runs))
            d = hashlib.sha256(a.read_bytes()).hexdigest()
            cmd = [sys.executable, str(Path(__file__).with_name("retrieval_audit.py")),
                   str(a), str(b), "--frozen-sha256", d, "--out", str(out)]
            subprocess.run(cmd, check=True, capture_output=True)
            self.assertEqual(json.loads(out.read_text())["end_to_end_recall"], .5)
            out.unlink()
            a.write_text(a.read_text() + "\n")
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("changed since it was frozen", result.stderr)
            self.assertFalse(out.exists())
