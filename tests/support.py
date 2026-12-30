"""Synthetic workspaces and an offline test guard."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from seedfarm import cards, delivery
from seedfarm.config import write_json
from seedfarm.importers import capture
from seedfarm.ledger import Ledger
from seedfarm.sieve import sieve


class FarmCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.at = datetime(2026, 1, 14, 12, tzinfo=timezone.utc)
        self.farm = Ledger(self.root / "farm", self.root, lambda: self.at, lambda instant: instant.date())
        self.farm.init()
        patcher = patch("urllib.request.urlopen", side_effect=AssertionError("Unexpected network request"))
        self.network = patcher.start()
        self.addCleanup(patcher.stop)
        opener = patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("Unexpected network request"))
        opener.start()
        self.addCleanup(opener.stop)

    def advance(self, **kwargs):
        self.at += timedelta(**kwargs)

    def seed(self, name="trial", **fields):
        fields.setdefault("title", "Repeatable testing benchmark on fixtures")
        fields.setdefault("source_lane", "test-lane")
        fields.setdefault("author", "github.com/example-org")
        result = capture(self.farm, "https://example.com/" + name, **fields)
        sieve(self.farm)
        return result["seed"]

    def decide(self, seed, action, **fields):
        return self.farm.apply([{"seed": seed, "action": action, **fields}], require_bindings=False)[0]

    def config(self, **overrides):
        write_json(self.farm.state / "config.json", overrides)

    def building(self, seed=None):
        seed = seed or self.seed()
        cards.plan(self.farm, seed)
        self.decide(seed, "approve")
        return seed

    def receipt(self):
        path = self.root / "report.txt"
        path.write_text("Fixture results\n", encoding="utf-8")
        return {
            "schema": delivery.SCHEMA, "destination": "report", "summary": "Fixture observations",
            "artifacts": [{"path": "report.txt", "sha256": delivery.file_digest(path)}],
            "not_run": [], "human_checks": [],
        }
