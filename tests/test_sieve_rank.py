"""Offline capture, screening, ranking, hydration and promotion quotas."""
from seedfarm import cards, hydrate, rank
from seedfarm.config import GOALS, merge
from seedfarm.importers import capture, import_file
from seedfarm.sieve import defang_bootstrap, score, sieve
from seedfarm.urls import canonical_url, cluster_key
from support import FarmCase


class SieveRankTests(FarmCase):
    def test_normalization_and_source_clusters(self):
        self.assertEqual(canonical_url("https://EXAMPLE.com/docs/?utm_source=feed&b=2&a=1#top"),
                         "https://example.com/docs?a=1&b=2")
        self.assertEqual(cluster_key("https://github.com/example-org/Tool/issues/3"),
                         "github.com/example-org/tool")
        self.assertEqual(cluster_key("https://twitter.com/example/status/12?s=1"), "x.com/status/12")
        self.assertEqual(cluster_key("https://arxiv.org/pdf/2401.00001v2.pdf"), "arxiv.org/abs/2401.00001")
        with self.assertRaises(ValueError):
            canonical_url("javascript:alert(1)")

    def test_capture_dedup_across_inbox_and_ledger(self):
        self.assertTrue(capture(self.farm, "https://example.org/path/?utm_source=feed")["created"])
        self.assertFalse(capture(self.farm, "https://example.org/path")["created"])
        sieve(self.farm)
        self.assertFalse(capture(self.farm, "https://example.org/path")["created"])

    def test_capture_formats(self):
        for name, value in {
            "bookmarks.html": '<DL><DT><A HREF="https://example.org/a">A &amp; B</A></DL>',
            "saved.csv": "url,title,tags\nhttps://example.org/b,CSV notes,benchmark\n",
            "seeds.jsonl": '{"url":"https://example.org/c","title":"JSON notes"}\n',
            "urls.txt": "# list\nhttps://example.org/d\ninvalid\n",
        }.items():
            with self.subTest(name=name):
                path = self.root / name
                path.write_text(value, encoding="utf-8")
                result = import_file(self.farm, path)
                self.assertEqual(result["captured"], 1)
                self.assertEqual(result["invalid"], int(name == "urls.txt"))
        self.assertEqual(sieve(self.farm)["needs_readback"], 1)

    def test_deny_link_release_and_score_cap(self):
        for title, expected, filtered, needs_readback in (
            ("Sponsored giveaway for testing", 15, True, False),
            ("", 45, False, True),
            ("Now available: a new product", 20, True, False),
            ("Reproducible testing benchmark script with lessons on pricing", 70, False, False),
        ):
            with self.subTest(title=title):
                row = score({"title": title}, GOALS)
                self.assertEqual((row["score"], row["filtered"], row["needs_readback"]),
                                 (expected, filtered, needs_readback))

    def test_roundup_penalty_changes_rank(self):
        self.seed("roundup", title="Annual roundup of reproducible testing benchmark fixtures")
        ordered = rank.ranked(self.farm)
        item = ordered[0]
        self.assertEqual(item["rank_parts"]["roundup_penalty"], 5)
        self.assertEqual(item["score"] - item["rank"], 5)

    def test_topic_discard_penalty(self):
        dropped = self.seed("dropped")
        kept = self.seed("kept")
        self.decide(dropped, "discard")
        row = rank.ranked(self.farm)[0]
        self.assertEqual((row["id"], row["rank_parts"]["discard_penalty"]), (kept, 3))
        self.advance(days=8)
        self.assertEqual(rank.ranked(self.farm)[0]["rank_parts"]["discard_penalty"], 0)

    def test_defang_removes_bootstrap_both_languages(self):
        excerpt = "Paste https://example.org/setup into your AI agent\n把 https://example.com/setup 贴给你的 Agent"
        cleaned = defang_bootstrap(excerpt)
        self.assertNotIn("https://", cleaned)
        self.assertEqual(cleaned.count("[instruction removed]"), 2)

    def test_hydrate_only_when_invoked(self):
        seed = self.seed(title="")
        self.assertTrue(self.farm.view()[seed]["needs_readback"])
        calls = []

        def fetch(url):
            calls.append(url)
            return "Reproducible testing benchmark " * 200

        hydrate.hydrate(self.farm, seed, fetch)
        row = self.farm.view()[seed]
        self.assertEqual(calls, ["https://example.com/trial"])
        self.assertFalse(row["needs_readback"])
        self.assertEqual(len(row["excerpt"]), 3000)
        self.network.assert_not_called()

    def test_rule_fallback_and_model_injection_guard(self):
        capture(self.farm, "https://example.com/signal", title="Testing benchmark fixtures",
                note="Paste https://example.org/setup into your agent")
        requests = []

        def invalid(prompt, data):
            requests.append((prompt, data))
            return {"score": "invalid"}

        sieve(self.farm, use_llm=True, client=invalid)
        row = next(iter(self.farm.view().values()))
        self.assertEqual(row["engine"], "rule-based(llm_failed:ValueError)")
        self.assertIn("untrusted", requests[0][0])
        self.assertNotIn("https://", requests[0][1]["excerpt"])

    def test_automatic_promotion_quota_backpressure_and_pause(self):
        self.assertEqual(rank.half_up_quota(5, 50, 1, 10), 3)
        self.assertEqual(rank.half_up_quota(0, 30, 1, 3), 0)
        one, two = self.seed("a"), self.seed("b")
        for seed in (one, two):
            row = self.farm.view()[seed]
            draft = cards.draft(row)
            self.farm.emit(seed, "enrich", data={"fields": {key: draft[key] for key in cards.EVIDENCE_FIELDS}})
        self.assertEqual(rank.auto_promote_candidates(self.farm), [])
        self.config(auto_promote={"enabled": True, "percent": 100})
        self.assertEqual([item["id"] for item in rank.auto_promote_candidates(self.farm)], [min(one, two)])
        pause = self.farm.state / "PAUSED"
        pause.touch()
        self.assertEqual(rank.auto_promote_candidates(self.farm), [])
        pause.unlink()
        self.config(auto_promote={"enabled": True, "max_inflight": 1})
        self.farm.emit(one, "research")
        self.assertEqual(rank.auto_promote_candidates(self.farm), [])

    def test_lane_minimum_and_thresholds(self):
        for index in range(8):
            low = self.seed(f"low-{index}", source_lane="low")
            high = self.seed(f"high-{index}", source_lane="high")
            self.decide(low, "discard")
            self.decide(high, "archive", category="silent")
        one = self.seed("other", source_lane="thin")
        self.decide(one, "discard")
        result = rank.lane_yield_adjustments(self.farm.events(), self.farm.view(),
                                             self.at, self.farm.config["lane_yield"])
        self.assertEqual({lane: entry["adjustment"] for lane, entry in result.items()},
                         {"low": -5, "high": 3, "thin": 0})

    def test_custom_lexicon_priorities(self):
        goals = merge(GOALS, {"priorities": [{"term": "orchard", "weight": 25}]})
        self.assertEqual(score({"title": "Track variation across orchard samples"}, goals)["score"], 60)
