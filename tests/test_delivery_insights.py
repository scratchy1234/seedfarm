"""Delivery, related bets, archive routing, and closure auditing."""
from unittest.mock import patch

from seedfarm import archive, cards, delivery, insights, review
from seedfarm.ledger import Conflict, digest
from support import FarmCase


class DeliveryInsightsTests(FarmCase):
    def test_zero_new_requires_real_coverage_file(self):
        receipt = {**self.receipt(), "destination": "zero_new", "covered_by": "missing.md"}
        with self.assertRaisesRegex(ValueError, "File must exist"):
            delivery.verify_delivery(receipt, self.root)
        (self.root / "coverage.md").write_text("Equivalent result", encoding="utf-8")
        self.assertEqual(delivery.verify_delivery({**receipt, "covered_by": "coverage.md"}, self.root)
                         ["destination"], "zero_new")

    def test_human_checks_must_be_bounded_and_verbal(self):
        check = {"question": "Is the button visible?", "how_to_verify": "Open the board",
                 "expected": "A visible button", "recommendation": "Check keyboard focus too"}
        receipt = self.receipt()
        with self.assertRaisesRegex(ValueError, "At most three"):
            delivery.verify_delivery({**receipt, "human_checks": [check] * 4}, self.root)
        with self.assertRaisesRegex(ValueError, "machine commands"):
            delivery.verify_delivery({**receipt, "human_checks": [
                {**check, "how_to_verify": "Run python inspect.py"},
            ]}, self.root)

    def test_explicit_not_run_required(self):
        receipt = self.receipt()
        del receipt["not_run"]
        with self.assertRaises(ValueError):
            delivery.verify_delivery(receipt, self.root)

    def test_result_fingerprint_and_acceptance_note(self):
        seed = self.building()
        first = delivery.deliver(self.farm, seed, self.receipt())["data"]["digest"]
        delivery.deliver(self.farm, seed, {**self.receipt(), "summary": "Updated report"})
        with self.assertRaises(Conflict):
            self.decide(seed, "accept", digest=first, note="Read and verified.")
        with self.assertRaisesRegex(ValueError, "four characters"):
            self.decide(seed, "accept", note="ok")
        self.assertEqual(self.decide(seed, "accept", note="Read and verified.")["ev"], "accept")

    def test_required_acceptance_audit_rereads_independent_evidence(self):
        self.config(acceptance_review_required=True)
        seed = self.building()
        receipt = self.receipt()
        delivery.deliver(self.farm, seed, receipt)
        with self.assertRaisesRegex(ValueError, "verified acceptance"):
            self.decide(seed, "accept", note="Waiting for the audit.")
        extra = self.root / "independent.txt"
        extra.write_text("Independent verification", encoding="utf-8")
        evidence = {"kind": "file", "path": extra.name, "sha256": delivery.file_digest(extra)}
        bundle = review.freeze(self.farm, seed, "acceptance")
        submitted = {
            "schema": review.ACCEPTANCE, "bundle_sha256": bundle["bundle_sha256"],
            "requirements": [{"text": text, "spans": [{"start": 0, "end": len(text), "quote": text}],
                              "status": "met", "scope_confirmed": True, "evidence": [evidence]}
                             for text in self.farm.view()[seed]["card"]["requirements"]],
        }
        review.submit(self.farm, seed, submitted)
        extra.write_text("Changed verification", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "verified acceptance"):
            self.decide(seed, "accept", note="Check evidence again.")

    def test_loop_notes_and_shadow_envelope(self):
        first, second = self.seed("first"), self.seed("second")
        self.farm.emit(first, "prediction", data={"action": "discard"})
        self.decide(first, "discard", note="Needs a baseline")
        self.decide(second, "discard", note="Needs a baseline")
        status = insights.loop_status(self.farm)
        self.assertEqual(status["this_week"]["waste_rate"], 1)
        self.assertEqual(status["repeated_notes"], [{"note": "Needs a baseline", "count": 2}])
        self.assertEqual(insights.summarize_envelope(self.farm.events())["agreement"], 1)

    def test_bets_require_a_shared_mechanism(self):
        for index in (1, 2):
            self.seed(str(index), title="Reproducible testing benchmark for synthetic fixtures")
        self.seed("other", title="Independent report on orchard samples")
        result = insights.cluster_bets(self.farm.view(), self.farm.goals["mechanism_hints"])
        self.assertEqual(len(result), 1)
        self.assertIn("benchmark", result[0]["mechanisms"])

    def test_closure_audit_handles_missing_git_and_dispatch(self):
        seed = self.seed()
        self.decide(seed, "research", note="Dispatched trial preparation")
        with patch("seedfarm.insights.git", return_value=None):
            self.assertEqual(insights.audit_closures(self.farm), {"skipped": "no_git"})
        with patch("seedfarm.insights.git", return_value=""):
            self.assertEqual(insights.audit_closures(self.farm)["findings"],
                             [{"seed": seed, "kind": "dispatched_no_artifact"}])

    def test_closure_audit_reports_commit_after_plan(self):
        seed = self.seed()
        cards.plan(self.farm, seed)
        self.decide(seed, "archive", category="silent")
        log = "a" * 40 + "\x1f" + self.at.isoformat() + "\x1f" + seed + "\x1e"
        with patch("seedfarm.insights.git", return_value=log):
            self.assertEqual(insights.audit_closures(self.farm)["findings"][0]["kind"], "work_after_plan")

    def test_archive_suggestion_is_bound_and_exported(self):
        seed = self.seed(note="Exact quote for a reusable prompt")
        row = self.farm.view()[seed]
        good = {"category": "prompt", "evidence": "Exact quote", "reason": "Repeatable prompt",
                "confident": True, "input_digest": digest(archive.archive_input(row))}
        self.assertTrue(archive.valid_suggestion(row, good))
        self.assertFalse(archive.valid_suggestion(row, {**good, "evidence": "exact quote"}))
        self.assertFalse(archive.valid_suggestion({**row, "note": "Changed note"}, good))
        self.decide(seed, "archive", category="prompt")
        archive.export_archive(self.farm)
        self.assertIn("Exact quote", (self.farm.state / "archive" / "prompt.md").read_text(encoding="utf-8"))
