"""Preference signal weighting, shrinkage, evolution and rollback."""
from seedfarm import cards, prior
from support import FarmCase


class PriorTests(FarmCase):
    def make_signals(self, lane, action):
        seeds = [self.seed(f"{lane}-{number}", source_lane=lane) for number in range(2)]
        for seed in seeds:
            if action == "requeue":
                self.decide(seed, "discard")
                self.decide(seed, "requeue")
            elif action == "approve":
                cards.plan(self.farm, seed)
                self.decide(seed, "approve")
            elif action == "archive":
                self.decide(seed, action, category="learning")
            else:
                self.decide(seed, action)
        return seeds

    def test_relative_weight_and_rescued_discard(self):
        for action in ("requeue", "approve", "archive", "discard"):
            self.make_signals(action, action)
        weights = prior.status(self.farm)["weights"]["channel"]
        self.assertGreater(weights["requeue"], weights["approve"])
        self.assertGreater(weights["approve"], weights["archive"])
        self.assertGreater(weights["archive"], 0)
        self.assertLess(weights["discard"], 0)
        self.assertAlmostEqual(weights["requeue"], 5 / 7, places=4)

    def test_unique_seeds_minimum_and_half_life(self):
        one = self.seed("one")
        self.decide(one, "discard")
        self.decide(one, "requeue")
        self.decide(one, "discard")
        self.decide(one, "requeue")
        self.assertEqual(prior.status(self.farm)["weights"], {})
        two = self.seed("two")
        self.decide(two, "discard")
        self.decide(two, "requeue")
        before = prior.status(self.farm)["weights"]["channel"]["test-lane"]
        self.advance(days=21)
        after = prior.status(self.farm)["weights"]["channel"]["test-lane"]
        self.assertAlmostEqual(before / 2, after, places=4)

    def test_preference_rollback_freezes_and_resume_learns(self):
        initial = prior.status(self.farm)
        self.make_signals("accepted", "approve")
        learned = prior.status(self.farm)
        self.assertNotEqual(initial["version"], learned["version"])
        self.farm.apply([{"seed": "@settings", "action": "rollback", "version": initial["version"],
                          "revision": learned["revision"]}])
        frozen = prior.status(self.farm)
        self.assertTrue(frozen["frozen"])
        self.assertEqual(frozen["weights"], initial["weights"])
        self.advance(days=21)
        self.assertEqual(prior.status(self.farm)["version"], initial["version"])
        self.farm.apply([{"seed": "@settings", "action": "resume", "revision": frozen["revision"]}])
        resumed = prior.status(self.farm)
        self.assertFalse(resumed["frozen"])
        self.assertNotEqual(resumed["version"], frozen["version"])

    def test_preserves_only_thirteen_parent_snapshots(self):
        self.make_signals("learning", "archive")
        for _ in range(17):
            prior.status(self.farm)
            self.advance(days=1)
        current = prior.status(self.farm)
        self.assertEqual(len(current["history"]), 14)
        self.assertEqual(len(list((self.farm.state / "prior" / "history").glob("*.json"))), 14)

    def test_bounded_adjustment(self):
        row = {"source_lane": "manual", "author": "a", "topic": "t", "form": "note"}
        for weight in (2, -2):
            adjustment, reasons = prior.adjustment(
                row, {kind: {value: weight} for kind, value in prior.features(row)},
            )
            self.assertEqual(adjustment, weight * 2)
            self.assertEqual(len(reasons), 4)
