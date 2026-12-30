"""Explainable, versioned preference weights learned from human feedback."""
from math import fsum

from .config import read_json, write_json
from .ledger import Conflict, active_events, append_jsonl, digest, event, iter_jsonl, timestamp, write_lock

SIGNALS = {"requeue": 2.5, "approve": 2.0, "archive": 1.5, "discard": -1.0}
LEARNING_CATEGORIES = {"learning", "prompt", "inspire"}
FEATURES = {"channel": "source_lane", "author": "author", "topic": "topic", "form": "form"}


def features(row):
    return [(kind, row[field]) for kind, field in FEATURES.items() if row.get(field)]


def learn(events, rows, at, half_life=21):
    signals = {}
    for entry in active_events(events):
        action, seed = entry["ev"], entry["seed"]
        if entry["by"] != "human" or action not in SIGNALS or seed not in rows:
            continue
        if action == "archive" and entry["data"].get("category") not in LEARNING_CATEGORIES:
            continue
        history = signals.setdefault(seed, [])
        if action == "requeue" and history and history[-1]["ev"] == "discard":
            history.pop()
        history.append(entry)
    grouped = {}
    for seed, history in signals.items():
        if not history:
            continue
        impact = fsum(SIGNALS[entry["ev"]] * 2 ** (
            -max(0, (at.date() - timestamp(entry["ts"]).date()).days) / half_life
        ) for entry in history)
        for kind, value in features(rows[seed]):
            grouped.setdefault(kind, {}).setdefault(value, []).append(impact)
    return {kind: {value: round(fsum(samples) / (len(samples) + 5), 4)
                   for value, samples in vals.items() if len(samples) >= 2}
            for kind, vals in grouped.items() if any(len(samples) >= 2 for samples in vals.values())}


def adjustment(row, weights):
    reasons = [{"kind": kind, "value": value, "adjustment": weights.get(kind, {}).get(value, 0)}
               for kind, value in features(row)]
    reasons = [reason for reason in reasons if reason["adjustment"]]
    return round(max(-4, min(4, fsum(reason["adjustment"] for reason in reasons))), 4), reasons


def status(ledger, events=None, rows=None):
    from .ledger import fold

    with write_lock(ledger.lock_path):
        current = ledger.events()
        if events != current or rows is None:
            rows = fold(current)
        events = current
        root = ledger.state / "prior"
        latest = next((entry for entry in reversed(events) if entry["ev"] == "preference"), None)
        frozen = bool(latest and latest["data"]["action"] == "rollback")
        config = ledger.config["prior"]
        path = root / "weights.json"
        previous = read_json(path) if path.exists() else None
        if frozen:
            version = latest["data"]["version"]
            weights = read_json(root / "history" / (version + ".json"))["weights"]
        else:
            weights = learn(events, rows, ledger.now(), config["half_life_days"]) if config["enabled"] else {}
        version = digest(weights)[:12]
        log_path = root / "changelog.jsonl"
        if previous is None or (previous["version"], previous["frozen"]) != (version, frozen):
            snapshot = {"version": version, "weights": weights}
            write_json(root / "history" / (version + ".json"), snapshot)
            change = {
                "id": digest([events[-1]["id"] if events else "", version, frozen,
                              previous["change_id"] if previous else ""])[:12],
                "version": version, "at": ledger.now().isoformat(), "frozen": frozen,
                "operation": "rollback" if frozen else "learn",
            }
            if previous and previous["frozen"] and not frozen:
                change["operation"] = "resume"
            if not any(entry["id"] == change["id"] for entry in iter_jsonl(log_path)):
                append_jsonl(log_path, [change])
            previous = {**snapshot, "frozen": frozen, "change_id": change["id"]}
            write_json(path, previous)

        history = []
        for change in reversed(list(iter_jsonl(log_path))):
            if change["version"] not in history:
                history.append(change["version"])
        history = history[:14]
        for old in (root / "history").glob("*.json"):
            if old.stem not in history:
                old.unlink()
        return {**previous, "history": history, "revision": events[-1]["id"] if events else "empty",
                "changes": list(iter_jsonl(log_path))[-14:]}


def preference_decision(ledger, events, action, data, require_bindings):
    head = events[-1]["id"] if events else "empty"
    if require_bindings and not data.get("revision"):
        raise ValueError("Preference decision requires a revision")
    if data.get("revision", head) != head:
        raise Conflict("Stale preference revision")
    latest = next((entry for entry in reversed(events) if entry["ev"] == "preference"), None)
    if action == "rollback":
        version = data.get("version", "")
        if (len(version) != 12 or any(char not in "0123456789abcdef" for char in version)
                or not (ledger.state / "prior" / "history" / (version + ".json")).is_file()):
            raise ValueError("Unknown preference version")
    elif not latest or latest["data"]["action"] != "rollback":
        raise ValueError("Preferences are already learning")
    return event("@settings", "preference", digest([head, action, data.get("version")]),
                 by="human", data={"action": action, "version": data.get("version")}, at=ledger.now())
