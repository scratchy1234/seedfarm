"""Reproducible, offline synthetic workflow."""
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from . import board, cards, delivery, prior, review
from .archive import export_archive
from .config import GOALS, merge, write_json
from .importers import capture
from .insights import predicted_action
from .ledger import Ledger, digest
from .sieve import sieve

SEEDS = [
    ("trial", "https://github.com/example-org/fixture-benchmark", "Reproducible fixture benchmark",
     "Compare baseline and trial output for three testing fixtures.", "code"),
    ("resume", "https://github.com/example-org/test-lane", "Testing protocol for repeatable fixtures",
     "Measure a reproducible fixture baseline before changing the pipeline.", "code"),
    ("reference", "https://example.org/prompt-catalog", "Prompt workflow for book notes",
     "Compare a small prompt protocol against an existing workflow.", "reference"),
    ("noise", "https://example.org/ad", "Sponsored giveaway campaign", "", "feed"),
    ("launch", "https://example.org/product", "Announcing a new dashboard today", "", "feed"),
    ("roundup", "https://example.org/roundup", "Annual roundup of reproducible testing benchmarks",
     "Compare testing workflows using synthetic fixtures.", "reference"),
    ("link", "https://example.org/read-later", "", "", "reference"),
    ("known", "https://example.org/existing", "Existing fixture runbook", "Check reuse before planning.", "docs"),
    ("expire", "https://example.com/expiry", "Testing on fixtures with a blank baseline",
     "Measure a subset before expanding the fixture suite.", "feed"),
    ("cancel", "https://example.com/cancelled", "Protocol for grouping a test pipeline",
     "Compare potential changes against an established baseline.", "docs"),
    ("planning", "https://example.com/planning", "Reusable workflow for testing fixture output",
     "Measure differences in the same fixtures and benchmark.", "code"),
    ("review", "https://example.com/review", "Testing benchmark on reproducible fixture inputs",
     "Compare baseline and reusable validation checks with synthetic fixtures.", "code"),
    ("building", "https://example.org/comparison", "Compare a fixture test against the baseline",
     "Measure one alternate fixture with the established testing workflow.", "reference"),
]


def receipts(ledger, seed, verdict):
    bundle = review.freeze(ledger, seed, "plan")
    problem = "Baseline sample has no fixed input" if verdict == "fix" else "No open major findings"
    review.submit(ledger, seed, {"schema": review.PLAN, "bundle_sha256": bundle["bundle_sha256"],
                               "verdict": verdict, "findings": [
        {"id": "F1", "severity": "major", "where": "Fixture selection", "problem": problem,
         "fix": "Pin three input fixtures" if verdict == "fix" else "Retain the pinned fixture list"},
    ]})


def generate(directory, pages=None):
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("Demo output must be a new or empty directory")
    day = 5

    def clock():
        return datetime(2026, 1, day, 12, tzinfo=timezone.utc)

    ledger = Ledger(root, root, clock, local_date=lambda instant: instant.date())
    ledger.init()
    (root / "reference.md").write_text("Existing fixture runbook.\n", encoding="utf-8")
    write_json(root / "goals.json", merge(GOALS, {"existing": [
        {"path": "reference.md", "cluster_keys": ["example.org/existing"], "keywords": []},
    ]}))
    write_json(root / "config.json", {"plan_gate_required": True})
    ids = {}

    def add(name):
        _, url, title, note, lane = next(row for row in SEEDS if row[0] == name)
        ids[name] = capture(ledger, url, title=title, note=note, source_lane=lane,
                            author="github.com/example-org" if lane == "code" else "")["seed"]

    def decide(name, action, **fields):
        return ledger.apply([{"seed": ids[name], "action": action, **fields}], require_bindings=False)[0]

    add("expire")
    sieve(ledger)
    day = 12
    for name, *_ in SEEDS:
        if name != "expire":
            add(name)
    duplicate = not capture(ledger, SEEDS[0][1] + "?utm_source=sample")["created"]
    sieved = sieve(ledger)
    for name in ("trial", "resume", "reference"):
        row = ledger.view()[ids[name]]
        ledger.emit(row["id"], "prediction", key="demo-shadow", data={"action": predicted_action(row)})
    decide("resume", "discard", note="Need a baseline before retaining this idea.")
    initial_prior = prior.status(ledger)["change_id"]
    decide("resume", "requeue", note="The baseline is now described.")
    seed = ids["trial"]
    cards.plan(ledger, seed)
    receipts(ledger, seed, "fix")
    decide("trial", "revise", note="Pin three sample fixtures to make the comparison repeatable.")
    revised = cards.draft(ledger.view()[seed])
    revised["plan"] = revised["plain_plan"] = "Compare baseline and trial on fixtures A, B, and C."
    revised["requirements"] = [
        "Record baseline results for three fixtures.",
        "Confirm the same input scope.",
        "Record the follow-up performance result.",
    ]
    cards.plan(ledger, seed, revised)
    receipts(ledger, seed, "pass")
    decide("trial", "approve")
    day = 14
    output = root / "trial.txt"
    output.write_text("Fixture A: 1\nFixture B: 2\nFixture C: 3\n", encoding="utf-8", newline="\n")
    artifact = {"path": "trial.txt", "sha256": delivery.file_digest(output)}
    delivery.deliver(ledger, seed, {
        "schema": delivery.SCHEMA, "destination": "report", "summary": "Recorded three fixture observations.",
        "artifacts": [artifact], "not_run": ["Follow-up performance comparison"],
        "human_checks": [{"question": "Are all three fixture rows present?", "how_to_verify": "Read the result file",
                          "expected": "One result per fixture", "recommendation": "Retain the comparison"}],
    })
    bundle = review.freeze(ledger, seed, "acceptance")
    requirements = []
    for index, original in enumerate(revised["requirements"]):
        evidence = [{"kind": "file", **artifact}] if index < 2 else [{"kind": "summary", "text": "Planned follow-up"}]
        requirements.append({"text": original, "spans": [{"start": 0, "end": len(original), "quote": original}],
                             "status": "met", "scope_confirmed": index != 1, "evidence": evidence})
    accepted_review = review.submit(ledger, seed, {"schema": review.ACCEPTANCE,
                                      "bundle_sha256": bundle["bundle_sha256"], "requirements": requirements})
    decide("trial", "accept", note="Accept the baseline record and retain the pending follow-up.")
    decide("reference", "archive", category="prompt", note="Retain the prompt workflow as a reference.")
    decide("cancel", "research")
    decide("cancel", "cancel", note="Fixture overlap removed the need for a second trial.")
    cards.plan(ledger, ids["review"])
    cards.plan(ledger, ids["building"])
    receipts(ledger, ids["building"], "pass")
    decide("building", "approve")
    delivery.deliver(ledger, ids["building"], {
        "schema": delivery.SCHEMA, "destination": "report", "summary": "Baseline captured for comparison.",
        "artifacts": [artifact], "not_run": ["Alternate fixture comparison"], "human_checks": [],
    })
    day = 20
    decide("planning", "research")
    ledger.emit(ids["expire"], "expire", key="demo-expiry")
    preferences = prior.status(ledger)
    export_archive(ledger)
    capture(ledger, "https://example.com/inbox", title="Fixture notes awaiting the sieve")
    path = board.render(ledger, pages, static=True, audit=False)
    outcomes = ledger.view()
    return {
        "demo": "ok", "board": str(path), "deduplicated": duplicate, "sieve": sieved,
        "states": dict(Counter(row["status"] for row in outcomes.values())),
        "outcomes": {name: outcomes[seed_id_value].get("outcome") for name, seed_id_value in ids.items()},
        "events": dict(Counter(entry["ev"] for entry in ledger.events())),
        "plan_verdicts": ["fix", "pass"],
        "acceptance_statuses": [item["status"] for item in accepted_review["data"]["receipt"]["requirements"]],
        "archive_categories": {"reference": outcomes[ids["reference"]]["category"]},
        "readback_pending": outcomes[ids["link"]]["needs_readback"],
        "roundup_penalty": ledger.config["roundup_penalty"],
        "prior_change_id": preferences["change_id"], "prior_changed": initial_prior != preferences["change_id"],
        "ledger_digest": digest(ledger.events()),
    }


def demo(out=None, pages=None):
    if out is not None:
        return generate(out, pages)
    if pages is None:
        return generate(".seedfarm")
    with TemporaryDirectory() as directory:
        return generate(directory, pages)
