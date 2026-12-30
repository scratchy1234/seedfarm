"""End-to-end CLI commands and standalone offline demo."""
import io
import json
from contextlib import redirect_stdout

from seedfarm import cli
from seedfarm.ledger import iter_jsonl
from support import FarmCase


class CliTests(FarmCase):
    def cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(cli.main(["--state-dir", str(self.farm.state), *args]), 0)
        return json.loads(output.getvalue())

    def test_demo_full_offline_lifecycle(self):
        out = self.root / "demo"
        result = self.cli("demo", "--out", str(out))
        self.assertEqual(result["demo"], "ok")
        self.assertTrue(result["deduplicated"])
        self.assertTrue(result["readback_pending"])
        self.assertTrue(result["prior_changed"])
        self.assertEqual(result["roundup_penalty"], 5)
        self.assertEqual(result["acceptance_statuses"], ["met", "partial", "unverified"])
        self.assertEqual(result["plan_verdicts"], ["fix", "pass"])
        self.assertEqual(result["archive_categories"]["reference"], "prompt")
        self.assertEqual(set(result["outcomes"].values()),
                         {None, "cancelled", "expired", "zero_new", "filtered", "archived", "accepted"})
        self.assertEqual(result["events"]["requeue"], 1)
        self.assertEqual(set(result["states"]), {"queued", "planning", "plan_review", "building", "done", "dropped"})
        self.assertEqual(len(result["prior_change_id"]), 12)
        self.assertTrue((out / "board.html").is_file())
        self.network.assert_not_called()

    def test_pages_demo_is_byte_stable(self):
        first, second = self.root / "one.html", self.root / "two.html"
        self.cli("demo", "--pages", str(first))
        self.cli("demo", "--pages", str(second))
        self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_cli_capture_tick_dry_run_and_apply(self):
        seed = self.cli("capture", "https://example.org/notes", "--title", "Fixture workflow benchmark")["seed"]
        preview = self.cli("tick", "--dry-run")
        self.assertEqual(len(preview["s1"]), 1)
        self.assertEqual(list(iter_jsonl(self.farm.path)), [])
        self.cli("tick")
        row = self.cli("show", seed)
        self.assertEqual(row["status"], "queued")
        path = self.root / "decisions.json"
        path.write_text(json.dumps([{"seed": seed, "action": "discard", "revision": row["revision"]}]),
                        encoding="utf-8")
        self.cli("apply", str(path))
        self.assertEqual(self.cli("list")[0]["status"], "dropped")
