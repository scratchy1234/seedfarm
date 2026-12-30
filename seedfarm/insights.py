"""Weekly feedback, related bets, shadow decisions, and closure audits."""
import re
from collections import Counter
from datetime import timedelta
from itertools import combinations

from .delivery import git
from .ledger import WORK_NOTE, active_events, fold, timestamp
from .rank import NEGATIVE, POSITIVE, lane_yield_adjustments
from .sieve import contents


def loop_status(ledger, events=None, rows=None):
    events = ledger.events() if events is None else events
    rows = fold(events) if rows is None else rows
    at = ledger.now()
    today = ledger.local_date(at)
    start = today - timedelta(days=today.weekday())
    recent, notes = {}, {}
    for entry in active_events(events):
        instant = timestamp(entry["ts"])
        if instant > at:
            continue
        date = ledger.local_date(instant)
        if entry["ev"] in POSITIVE | NEGATIVE and date >= start - timedelta(days=7):
            recent[(date >= start, entry["seed"])] = entry["ev"] in NEGATIVE
        note = " ".join(entry["data"].get("note", "").split())
        if entry["by"] == "human" and note and at - instant <= timedelta(days=14):
            display, count = notes.get(note.casefold(), (note, 0))
            notes[note.casefold()] = (display, count + 1)

    def week(current):
        votes = [value for (this_week, _), value in recent.items() if this_week == current]
        return {"decisions": len(votes), "waste_rate": round(sum(votes) / len(votes), 4) if votes else None}

    lanes = lane_yield_adjustments(events, rows, at, ledger.config["lane_yield"])
    return {"this_week": week(True), "last_week": week(False), "lanes": lanes,
            "repeated_notes": [{"note": note, "count": count} for note, count in sorted(notes.values())
                               if count >= 2]}


def cluster_bets(rows, mechanism_hints):
    tokens = {}
    hints = {hint.casefold() for hint in mechanism_hints if hint}
    for row in rows.values():
        if row["status"] not in {"queued", "planning", "plan_review", "building"}:
            continue
        text = contents(row).casefold()
        words = set(re.findall(r"\w{3,}", text))
        mechanisms = {hint for hint in hints if re.search(r"(?<!\w)" + re.escape(hint) + r"(?!\w)", text)}
        tokens[row["id"]] = words | mechanisms, mechanisms
    groups = []
    for left, right in combinations(sorted(tokens), 2):
        lwords, lhints = tokens[left]
        rwords, rhints = tokens[right]
        shared = lhints & rhints
        if shared and len(lwords & rwords) / len(lwords | rwords) >= .34:
            groups.append({"seeds": [left, right], "mechanisms": sorted(shared),
                           "similarity": round(len(lwords & rwords) / len(lwords | rwords), 4)})
    return sorted(groups, key=lambda group: (-group["similarity"], group["seeds"]))


def predicted_action(row):
    from .cards import candidate_gate

    if row.get("same_source"):
        return "existing"
    if row.get("needs_readback"):
        return "hold"
    if row["score"] >= 50 and candidate_gate(row):
        return "research"
    if row["score"] < 40:
        return "discard"
    return "archive"


def summarize_envelope(events):
    pending, comparisons = {}, []
    for entry in active_events(events):
        seed, ev = entry["seed"], entry["ev"]
        if ev == "prediction":
            pending[seed] = entry["data"]["action"]
        elif (seed in pending and entry["by"] == "human"
              and ev in {"research", "archive", "existing", "discard"}):
            comparisons.append((pending.pop(seed), ev))
        elif ev in {"expire", "requeue", "research"}:
            pending.pop(seed, None)
    count = len(comparisons)
    matches = sum(predicted == actual for predicted, actual in comparisons)
    return {"compared": count, "matched": matches, "agreement": round(matches / count, 4) if count else None,
            "pending": len(pending), "predictions": dict(sorted(Counter(a for a, _ in comparisons).items()))}


def audit_closures(ledger, events=None):
    raw = git(ledger.workspace, "log", "--all", "--format=%H%x1f%cI%x1f%(trailers:key=Seed-ID,valueonly,separator=%x2c)%x1e")
    if raw is None:
        return {"skipped": "no_git"}
    commits = {}
    for line in raw.split("\x1e"):
        parts = line.strip().split("\x1f")
        if len(parts) != 3:
            continue
        commit, at, ids = parts
        for seed in ids.split(","):
            if seed.strip():
                commits.setdefault(seed.strip(), []).append((timestamp(at), commit))
    events = active_events(ledger.events() if events is None else events)
    ready, artifacts, findings = {}, set(), []
    for entry in events:
        seed, action = entry["seed"], entry["ev"]
        if action == "ready":
            ready[seed] = timestamp(entry["ts"])
        elif action == "deliver":
            delivery = entry["data"]["delivery"]
            if delivery["artifacts"] or delivery.get("covered_by") or delivery.get("commit"):
                artifacts.add(seed)
        elif action in {"archive", "existing"} and seed in ready:
            after = [sha for at, sha in commits.get(seed, []) if at >= ready[seed]]
            if after:
                findings.append({"seed": seed, "kind": "work_after_plan", "commits": sorted(after)})
        if action == "requeue":
            ready.pop(seed, None)
    for entry in events:
        seed = entry["seed"]
        if (WORK_NOTE.search(entry["data"].get("note", "")) and seed not in artifacts
                and not commits.get(seed) and not any(
                    finding["seed"] == seed and finding["kind"] == "dispatched_no_artifact" for finding in findings
                )):
            findings.append({"seed": seed, "kind": "dispatched_no_artifact"})
    return {"findings": findings}
