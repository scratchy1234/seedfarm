"""Ledger replay, recoverability, and atomic decisions."""
from concurrent.futures import ThreadPoolExecutor

from seedfarm import cards
from seedfarm.ledger import Conflict, event, fold, iter_jsonl
from support import FarmCase


class LedgerTests(FarmCase):
    def test_invalid_transition(self):
        seed = self.seed()
        with self.assertRaisesRegex(ValueError, "Illegal transition"):
            self.decide(seed, "approve")

    def test_idempotency_in_write_and_replay(self):
        seed = self.seed()
        entry = event(seed, "discard", "one", by="human", at=self.at)
        self.assertIsNotNone(self.farm.record(entry))
        self.assertIsNone(self.farm.record(entry))
        self.assertEqual(fold([*self.farm.events(), entry]), self.farm.view())

    def test_recovers_partial_tail_on_write(self):
        seed = self.seed()
        with self.farm.path.open("ab") as stream:
            stream.write(b'{"v":1,"oops')
        self.assertEqual(self.farm.view()[seed]["status"], "queued")
        self.decide(seed, "discard")
        self.assertEqual(len(list(iter_jsonl(self.farm.path, recover_tail=False))), 2)

    def test_reports_corruption_in_the_middle(self):
        self.seed()
        with self.farm.path.open("ab") as stream:
            stream.write(b'bad\n{}')
        with self.assertRaisesRegex(ValueError, "line 2"):
            self.farm.events()

    def test_stale_revision(self):
        seed = self.seed()
        revision = self.farm.view()[seed]["revision"]
        self.decide(seed, "research")
        with self.assertRaises(Conflict):
            self.decide(seed, "cancel", revision=revision)

    def test_stale_contract(self):
        seed = self.seed()
        cards.plan(self.farm, seed)
        with self.assertRaisesRegex(Conflict, "fingerprint"):
            self.decide(seed, "approve", digest="old")

    def test_batch_requires_revision_and_contract(self):
        seed = self.seed()
        cards.plan(self.farm, seed)
        revision = self.farm.view()[seed]["revision"]
        with self.assertRaisesRegex(ValueError, "revision"):
            self.farm.apply([{"seed": seed, "action": "approve"}])
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            self.farm.apply([{"seed": seed, "action": "approve", "revision": revision}])

    def test_batch_conflict_leaves_bytes_unchanged(self):
        first, second = self.seed("first"), self.seed("second")
        before = self.farm.path.read_bytes()
        with self.assertRaises(Conflict):
            self.farm.apply([
                {"seed": first, "action": "discard", "revision": self.farm.view()[first]["revision"]},
                {"seed": second, "action": "discard", "revision": "stale"},
            ])
        self.assertEqual(before, self.farm.path.read_bytes())

    def test_concurrent_writers_commit_one_decision_per_revision(self):
        seed = self.seed()
        revision = self.farm.view()[seed]["revision"]

        def discard(_):
            try:
                self.decide(seed, "discard", revision=revision)
            except Conflict:
                return False
            return True

        with ThreadPoolExecutor(max_workers=4) as workers:
            self.assertEqual(sum(workers.map(discard, range(4))), 1)
        self.assertEqual(len(self.farm.events()), 2)

    def test_undo_latest_human_action(self):
        seed = self.seed()
        original = self.farm.view()[seed]["revision"]
        self.decide(seed, "discard")
        undone = self.decide(seed, "undo")
        row = self.farm.view()[seed]
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["revision"], undone["id"])
        self.assertNotEqual(row["revision"], original)
        with self.assertRaisesRegex(ValueError, "latest human"):
            self.decide(seed, "undo")

    def test_undo_rejects_system_action_and_aged_decision(self):
        first, second = self.seed("first"), self.seed("second")
        self.farm.emit(first, "research")
        with self.assertRaisesRegex(ValueError, "latest human"):
            self.decide(first, "undo")
        self.decide(second, "discard")
        self.advance(hours=24, seconds=1)
        with self.assertRaisesRegex(ValueError, "undo window"):
            self.decide(second, "undo")

    def test_requeue_clears_cooldown_and_is_human_only(self):
        seed = self.seed()
        self.decide(seed, "discard")
        row = self.farm.view()[seed]
        self.assertTrue(self.farm.in_cooldown(row))
        fields = {key: row[key] for key in ("cluster_key", "source_lane", "topic")}
        with self.assertRaisesRegex(ValueError, "cooling down"):
            self.farm.emit("seed-123456789abc", "intake", data={"fields": fields})
        with self.assertRaisesRegex(ValueError, "human"):
            self.farm.emit(seed, "requeue")
        self.decide(seed, "requeue")
        self.assertIsNone(self.farm.view()[seed]["cooldown_until"])

    def test_work_note_cannot_close_without_delivery(self):
        seed = self.seed()
        with self.assertRaisesRegex(ValueError, "delivery workflow"):
            self.decide(seed, "archive", category="learning", note="Dispatched work on Tuesday")

    def test_revision_limit_blocks_review(self):
        self.config(max_plan_revisions=1)
        seed = self.seed()
        cards.plan(self.farm, seed)
        self.decide(seed, "revise", note="Add a baseline.")
        cards.plan(self.farm, seed)
        self.assertEqual(self.decide(seed, "revise", note="Try again.")["ev"], "blocked")
        with self.assertRaisesRegex(ValueError, "passing review"):
            self.decide(seed, "approve")
