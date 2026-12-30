"""Queue ordering, source yield, and bounded auto-promotion."""
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from .cards import candidate_gate
from .ledger import active_events, timestamp
from .prior import adjustment, status

POSITIVE = {"approve", "archive", "existing", "accept", "covered"}
NEGATIVE = {"discard", "filter", "expire", "reject", "cancel"}


def lane_yield_adjustments(events, rows, at, config):
    window = at - timedelta(days=config["window"])
    votes = {}
    for entry in active_events(events):
        seed = entry["seed"]
        if (seed in rows and window <= timestamp(entry["ts"]) <= at
                and entry["ev"] in POSITIVE | NEGATIVE):
            votes[seed] = entry["ev"] in POSITIVE
    totals = defaultdict(list)
    for seed, positive in votes.items():
        totals[rows[seed]["source_lane"]].append(positive)
    result = {}
    for lane, votes in sorted(totals.items()):
        ratio = sum(votes) / len(votes)
        amount = 0
        if len(votes) >= config["min"]:
            if ratio < config["low"]:
                amount = config["low_adjustment"]
            elif ratio > config["high"]:
                amount = config["high_adjustment"]
        result[lane] = {"samples": len(votes), "rate": round(ratio, 4), "adjustment": amount}
    return result


def ranked(ledger, events=None, rows=None, preferences=None):
    from .ledger import fold

    events = ledger.events() if events is None else events
    rows = fold(events) if rows is None else rows
    config, at = ledger.config, ledger.now()
    preferences = status(ledger, events, rows) if preferences is None else preferences
    lanes = lane_yield_adjustments(events, rows, at, config["lane_yield"])
    discarded = Counter(rows[entry["seed"]]["topic"] for entry in active_events(events)
                        if entry["ev"] == "discard" and entry["seed"] in rows
                        and at - timedelta(days=7) <= timestamp(entry["ts"]) <= at)
    result = []
    for row in rows.values():
        if row["status"] != "queued":
            continue
        preference, reasons = adjustment(row, preferences["weights"])
        lane = lanes.get(row["source_lane"], {}).get("adjustment", 0)
        penalty = discarded[row["topic"]] * config["discard_penalty"]
        roundup = config["roundup_penalty"] if row.get("roundup") else 0
        remaining = config["queue_days"] - (ledger.local_date(at) - ledger.local_date(timestamp(row["queued_at"]))).days
        result.append({**row, "rank": round(row["score"] + preference + lane - penalty - roundup, 4),
                       "rank_parts": {"score": row["score"], "preference": preference,
                                      "preference_reasons": reasons, "lane": lane,
                                      "discard_penalty": penalty, "roundup_penalty": roundup},
                       "remaining_days": remaining, "expiry_warning": remaining <= config["expiry_warning_days"]})
    return sorted(result, key=lambda row: (-row["rank"], row["queued_at"], row["id"]))


def half_up_quota(size, percent, minimum, maximum):
    if size <= 0:
        return 0
    raw = int((Decimal(size) * Decimal(str(percent)) / 100).quantize(1, rounding=ROUND_HALF_UP))
    return min(size, maximum, max(minimum, raw))


def auto_promote_candidates(ledger, ordered=None, rows=None):
    config = ledger.config["auto_promote"]
    if not config["enabled"] or (ledger.state / "PAUSED").exists():
        return []
    rows = ledger.view() if rows is None else rows
    counts = Counter(row["status"] for row in rows.values())
    if counts["plan_review"] >= config["max_plan_review"]:
        return []
    slots = config["max_inflight"] - counts["planning"] - counts["building"]
    if slots <= 0:
        return []
    ordered = ranked(ledger) if ordered is None else ordered
    eligible = [row for row in ordered if row["score"] >= config["min_score"]
                and row["remaining_days"] > 0 and candidate_gate(row)]
    quota = min(slots, config["max_plan_review"] - counts["plan_review"],
                half_up_quota(len(eligible), config["percent"], config["min"], config["max"]))
    picked = {}
    for row in eligible:
        if len(picked) >= quota:
            break
        picked.setdefault(row["topic"], row)
    return list(picked.values())
