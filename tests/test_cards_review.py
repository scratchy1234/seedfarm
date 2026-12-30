"""Card linting and receipt validation against frozen inputs."""
from copy import deepcopy

from seedfarm import cards, review
from seedfarm.ledger import Conflict, digest
from support import FarmCase


class ReviewTests(FarmCase):
    def plan_receipt(self, sha="a" * 64):
        return {"schema": review.PLAN, "bundle_sha256": sha, "verdict": "pass", "findings": [
            {"id": "F1", "severity": "major", "where": "Inputs", "problem": "None observed",
             "fix": "Retain the fixed fixture set"},
        ]}

    def acceptance(self, evidence=None):
        original = "Record one baseline."
        bundle = {"kind": "acceptance", "requirements": [original]}
        receipt = {"schema": review.ACCEPTANCE, "bundle_sha256": digest(bundle), "requirements": [
            {"text": original, "spans": [{"start": 0, "end": len(original), "quote": original}],
             "scope_confirmed": True, "status": "met", "evidence": evidence or []},
        ]}
        return bundle, receipt

    def test_vague_evidence_and_plain_length(self):
        seed = self.seed()
        row = self.farm.view()[seed]
        card = cards.draft(row)
        self.assertTrue(cards.candidate_gate(card))
        for value in ("TBD", "look into", "评估一下"):
            self.assertFalse(cards.candidate_gate({**card, "hypothesis": value}))
        card["plain_seed"] = "a" * 401
        with self.assertRaisesRegex(ValueError, "plain_seed"):
            cards.lint_card(card)

    def test_trial_scope(self):
        seed = self.seed()
        scope = cards.draft(self.farm.view()[seed])["scope"]
        self.assertEqual(cards.check_trial(scope), scope)
        for field, value in (("time_limit", ""), ("budget_limit", None),
                             ("isolation", "production"), ("cleanup", "manual")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                cards.check_trial({**scope, field: value})

    def test_model_must_preserve_verbatim_requirements(self):
        seed = self.seed()

        def changed(prompt, payload):
            self.assertIn("untrusted", prompt)
            return {**payload["draft"], "requirements": ["Different requirement"]}

        cards.plan(self.farm, seed, use_llm=True, client=changed)
        self.assertEqual(self.farm.view()[seed]["card"]["engine"], "rule-based(llm_failed:ValueError)")

    def test_feedback_redacts_sensitive_lines_and_limits_notes(self):
        for index in range(10):
            seed = self.seed(f"note-{index}")
            self.decide(seed, "discard", note=f"Feedback {index}\npassword: private placeholder")
        feedback = cards.feedback_block(self.farm)
        self.assertEqual(len(feedback["human_notes"]), 8)
        self.assertNotIn("password", str(feedback))
        self.assertEqual(feedback["human_notes"][0], "Feedback 9")

    def test_plan_strict_schema_sha_and_finding_bound(self):
        valid = self.plan_receipt()
        self.assertEqual(review.verify_plan(valid, "a" * 64), valid)
        with self.assertRaises(Conflict):
            review.verify_plan(valid, "b" * 64)
        with self.assertRaises(ValueError):
            review.verify_plan({**valid, "unexpected": True}, "a" * 64)
        with self.assertRaises(ValueError):
            review.verify_plan({**valid, "findings": [
                {**valid["findings"][0], "id": f"F{index}"} for index in range(1, 7)
            ]}, "a" * 64)

    def test_frozen_plan_receipt_controls_approval(self):
        self.config(plan_gate_required=True)
        seed = self.seed()
        cards.plan(self.farm, seed)
        with self.assertRaisesRegex(ValueError, "passing review"):
            self.decide(seed, "approve")
        bundle = review.freeze(self.farm, seed, "plan")
        review.submit(self.farm, seed, self.plan_receipt(bundle["bundle_sha256"]))
        self.assertEqual(self.decide(seed, "approve")["ev"], "approve")

    def test_plan_receipt_from_previous_card_is_stale(self):
        seed = self.seed()
        cards.plan(self.farm, seed)
        original = review.freeze(self.farm, seed, "plan")
        self.decide(seed, "revise", note="Pin the fixture inputs.")
        card = cards.draft(self.farm.view()[seed])
        card["plain_plan"] = "Run only the pinned sample."
        cards.plan(self.farm, seed, card)
        review.freeze(self.farm, seed, "plan")
        with self.assertRaises(Conflict):
            review.submit(self.farm, seed, self.plan_receipt(original["bundle_sha256"]))

    def test_spans_must_cover_without_overlap_and_match_quotes(self):
        bundle, receipt = self.acceptance()
        original = bundle["requirements"][0]
        variants = (
            [{"start": 0, "end": 3, "quote": "Rec"}],
            [{"start": 0, "end": len(original), "quote": original}, {"start": 0, "end": 3, "quote": "Rec"}],
            [{"start": 0, "end": len(original), "quote": original.upper()}],
        )
        for spans in variants:
            with self.subTest(spans=spans), self.assertRaises(ValueError):
                broken = deepcopy(receipt)
                broken["requirements"][0]["spans"] = spans
                review.verify_acceptance(broken, bundle, self.root)

    def test_missing_evidence_is_unverified(self):
        bundle, receipt = self.acceptance()
        result = review.verify_acceptance(receipt, bundle, self.root)
        self.assertEqual(result["requirements"][0]["status"], "unverified")

    def test_summary_alone_is_unverified(self):
        bundle, receipt = self.acceptance([{"kind": "summary", "text": "Delivery description"}])
        self.assertEqual(review.verify_acceptance(receipt, bundle, self.root)["requirements"][0]["status"],
                         "unverified")

    def test_unconfirmed_scope_downgrades_met_to_partial(self):
        evidence = {"kind": "file", **self.receipt()["artifacts"][0]}
        bundle, receipt = self.acceptance([evidence])
        receipt["requirements"][0]["scope_confirmed"] = False
        self.assertEqual(review.verify_acceptance(receipt, bundle, self.root)["requirements"][0]["status"],
                         "partial")

    def test_changed_file_downgrades_previously_met_evidence(self):
        evidence = {"kind": "file", **self.receipt()["artifacts"][0]}
        bundle, receipt = self.acceptance([evidence])
        self.assertEqual(review.verify_acceptance(receipt, bundle, self.root)["requirements"][0]["status"], "met")
        (self.root / evidence["path"]).write_text("Changed", encoding="utf-8")
        self.assertEqual(review.verify_acceptance(receipt, bundle, self.root)["requirements"][0]["status"],
                         "unverified")
