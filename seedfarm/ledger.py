"""Append-only event ledger, deterministic replay, and human decision guards."""
import hashlib
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import DEFAULTS, GOALS, atomic_write, json_text, now, settings, workspace_file, write_json

TRANSITIONS = {
    "intake": ({None}, "queued"), "filter": ({None}, "dropped"), "covered": ({None}, "done"),
    "research": ({"queued"}, "planning"), "discard": ({"queued"}, "dropped"),
    "expire": ({"queued"}, "dropped"), "archive": ({"queued", "plan_review"}, "done"),
    "existing": ({"queued", "plan_review"}, "done"), "ready": ({"planning"}, "plan_review"),
    "revise": ({"plan_review"}, "planning"), "reject": ({"plan_review"}, "dropped"),
    "approve": ({"plan_review"}, "building"), "deliver": ({"building"}, "building"),
    "accept": ({"building"}, "done"), "return": ({"building"}, "planning"),
    "cancel": ({"planning", "plan_review", "building"}, "dropped"),
    "requeue": ({"done", "dropped"}, "queued"),
}
LOCAL_EVENTS = {"research", "archive", "existing", "discard", "revise", "reject", "approve", "requeue"}
DECISIONS = LOCAL_EVENTS | {"accept", "return", "cancel", "undo"}
OUTCOMES = {"filter": "filtered", "covered": "zero_new", "discard": "discard", "expire": "expired",
            "archive": "archived", "existing": "zero_new", "reject": "plan_rejected",
            "accept": "accepted", "cancel": "cancelled"}
ACTORS = {"human", "system", "llm"}
AUXILIARY = {"undo", "enrich", "preference", "review", "archive_suggest", "blocked", "prediction"}
WORK_NOTE = re.compile(
    r"\b(?:dispatch(?:ed)?|assign(?:ed)?|ran the trial|run the trial)\b|派单|实测", re.I,
)


class Conflict(ValueError):
    """The submitted decision is tied to an obsolete snapshot."""


def timestamp(value):
    if not isinstance(value, str) or value.endswith("Z"):
        raise ValueError("Timestamp requires a numeric offset")
    return datetime.fromisoformat(value)


def digest(value):
    return hashlib.sha256(json_text(value).encode("utf-8")).hexdigest()


def event(seed, ev, key, *, by="system", data=None, at=None):
    parts = f"{seed}|{ev}|{key}".encode("utf-8")
    return {"v": 1, "id": hashlib.sha1(parts).hexdigest(), "ts": (at or now()).isoformat(),
            "seed": seed, "ev": ev, "by": by, "data": {} if data is None else data}


def validate(entry):
    if not isinstance(entry, dict) or set(entry) != {"v", "id", "ts", "seed", "ev", "by", "data"}:
        raise ValueError("Invalid event schema")
    if (entry["v"] != 1 or not re.fullmatch(r"[0-9a-f]{40}", entry["id"])
            or not (re.fullmatch(r"seed-[0-9a-f]{12}", entry["seed"]) or entry["seed"] == "@settings")
            or entry["ev"] not in TRANSITIONS.keys() | AUXILIARY
            or (entry["ev"] == "preference") != (entry["seed"] == "@settings")
            or entry["by"] not in ACTORS or not isinstance(entry["data"], dict)
            or timestamp(entry["ts"]).utcoffset() != timedelta(0) or not entry["ts"].endswith("+00:00")):
        raise ValueError("Invalid event values")


def _jsonl(path, recover_tail=True):
    raw = path.read_bytes() if path.exists() else b""
    rows, valid = [], 0
    lines = raw.splitlines(keepends=True)
    for index, line in enumerate(lines):
        try:
            rows.append(json.loads(line.decode("utf-8")))
        except (UnicodeError, ValueError) as exc:
            if recover_tail and index == len(lines) - 1 and not line.endswith(b"\n"):
                break
            raise ValueError(f"Invalid JSONL at line {index + 1}") from exc
        valid += len(line)
    return rows, raw[:valid]


def iter_jsonl(path, recover_tail=True):
    yield from _jsonl(Path(path), recover_tail)[0]


def append_jsonl(path, rows):
    _, prefix = _jsonl(path)
    if prefix and not prefix.endswith(b"\n"):
        prefix += b"\n"
    suffix = "".join(json_text(row) + "\n" for row in rows).encode("utf-8")
    atomic_write(path, prefix + suffix)


@contextmanager
def write_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + 10
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Ledger lock timed out") from None
                    time.sleep(.025)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def unique_events(events):
    seen = set()
    for entry in events:
        validate(entry)
        if entry["id"] not in seen:
            seen.add(entry["id"])
            yield entry


def active_events(events):
    events = list(unique_events(events))
    removed = {entry["data"]["target"] for entry in events if entry["ev"] == "undo"}
    return [entry for entry in events if entry["id"] not in removed and entry["ev"] != "undo"]


def fold(events):
    events = list(unique_events(events))
    active = {entry["id"] for entry in active_events(events)}
    states = {}
    for entry in events:
        seed, ev, data, ts = (entry[key] for key in ("seed", "ev", "data", "ts"))
        if seed == "@settings":
            continue
        if ev == "undo":
            row = states[seed]
            row.update(revision=entry["id"], updated_at=ts)
            row["history"].append(entry)
            continue
        if entry["id"] not in active:
            continue
        row = states.setdefault(seed, {"id": seed, "status": None, "plan_revisions": 0, "history": []})
        if ev in TRANSITIONS:
            allowed, target = TRANSITIONS[ev]
            if row["status"] not in allowed:
                raise ValueError(f"Illegal transition {row['status']} → {ev}")
            row["status"] = target
        if ev in {"intake", "filter", "covered", "enrich"}:
            row.update(data["fields"])
        if ev in {"intake", "requeue"}:
            row.update(queued_at=ts, outcome=None, cooldown_until=None)
            row.pop("prediction", None)
        if ev in {"research", "return", "revise", "requeue"}:
            for field in ("card", "contract_digest", "delivery", "result_digest",
                          "plan_review", "acceptance_review", "blocked", "covered_by", "category",
                          "ready_at", "approved_at", "closed_at"):
                row.pop(field, None)
        if ev == "requeue":
            row["plan_revisions"] = 0
        if ev == "revise":
            row["plan_revisions"] += 1
        if ev == "ready":
            row.update(card=data["card"], contract_digest=data["digest"], ready_at=ts)
        if ev == "approve":
            row["approved_at"] = ts
        if ev == "deliver":
            row.pop("acceptance_review", None)
            row.update(delivery=data["delivery"], result_digest=data["digest"])
        if ev == "review":
            row[data["kind"] + "_review"] = data["receipt"]
        if ev == "archive_suggest":
            row["archive_suggestion"] = data["suggestion"]
        if ev == "prediction":
            row["prediction"] = data["action"]
        if ev == "blocked":
            row["blocked"] = True
        if ev in OUTCOMES:
            row.update(outcome=OUTCOMES[ev], closed_at=ts, cooldown_until=data["cooldown_until"])
            for field in ("covered_by", "category"):
                if field in data:
                    row[field] = data[field]
        if data.get("note"):
            row["last_note"] = data["note"]
        row.update(revision=entry["id"], updated_at=ts)
        row["history"].append(entry)
    return states


def undoable(row, at, hours):
    last = row["history"][-1]
    return (last["ev"] in LOCAL_EVENTS and last["by"] == "human"
            and timedelta(0) <= at - timestamp(last["ts"]) <= timedelta(hours=hours))


class Ledger:
    def __init__(self, state=".seedfarm", workspace=".", clock=now, local_date=None):
        self.state = Path(state)
        self.workspace = Path(workspace).resolve()
        self.clock = clock
        self.local_date = local_date or (lambda instant: instant.astimezone().date())
        self.path = self.state / "seeds.jsonl"
        self.lock_path = self.state / "seeds.lock"

    @property
    def config(self):
        return settings(self.state, "config", DEFAULTS)

    @property
    def goals(self):
        result = settings(self.state, "goals", GOALS)
        if result["schema"] != GOALS["schema"]:
            raise ValueError("Unsupported goals schema")
        return result

    def now(self):
        return self.clock().astimezone(timezone.utc)

    def init(self):
        with write_lock(self.lock_path):
            for name, value in (("config.json", DEFAULTS), ("goals.json", GOALS)):
                path = self.state / name
                if not path.exists():
                    write_json(path, value)
            for name in ("inbox.jsonl", "seeds.jsonl"):
                (self.state / name).touch(exist_ok=True)

    def events(self):
        return list(unique_events(iter_jsonl(self.path)))

    def view(self):
        return fold(self.events())

    def _prepare(self, entry, rows):
        ev, seed, data = entry["ev"], entry["seed"], entry["data"]
        row = rows.get(seed)
        at = timestamp(entry["ts"])
        config = self.config
        if "revision" in data and (row is None or data["revision"] != row["revision"]):
            raise Conflict("Stale revision. Refresh the seed and try again.")
        if ev in TRANSITIONS:
            previous, _ = TRANSITIONS[ev]
            if (row["status"] if row else None) not in previous:
                raise ValueError(f"Illegal transition for {seed}: {ev}")
        if ev in DECISIONS and entry["by"] != "human" and not (ev == "research" and entry["by"] == "system"):
            raise ValueError("A human decision is required")
        if ev in {"filter", "covered", "intake"}:
            key = data["fields"]["cluster_key"]
            if any(other.get("cluster_key") == key
                   and (not other.get("outcome") or self.in_cooldown(other, at)) for other in rows.values()):
                raise ValueError("Cluster already active or cooling down")
        if ev in {"archive", "existing", "covered"}:
            if WORK_NOTE.search(data.get("note", "")):
                raise ValueError("Work notes require the delivery workflow")
            if ev == "archive":
                from .archive import CATEGORIES

                if data.get("category") not in CATEGORIES:
                    raise ValueError("Choose an archive category")
            else:
                workspace_file(self.workspace, data.get("covered_by"))
        if ev == "ready":
            from .cards import contract_digest, lint_card

            lint_card(data["card"])
            if contract_digest(data["card"]) != data.get("digest"):
                raise Conflict("The card fingerprint changed")
        if ev in {"approve", "accept"}:
            field = {"approve": "contract_digest", "accept": "result_digest"}[ev]
            if not row.get(field) or data.get("digest") != row[field]:
                raise Conflict("The decision fingerprint changed")
            if ev == "accept":
                from .delivery import verify_delivery

                if len(data.get("note", "").strip()) < 4:
                    raise ValueError("Acceptance requires a note of at least four characters")
                verify_delivery(row["delivery"], self.workspace, seed)
                if config["acceptance_review_required"]:
                    from .review import live_bundle, verify_acceptance

                    receipt = row.get("acceptance_review")
                    if not receipt or any(item["status"] != "met" for item in verify_acceptance(
                        receipt, live_bundle(row, "acceptance"), self.workspace
                    )["requirements"]):
                        raise ValueError("A verified acceptance audit is required")
            if ev == "approve" and (row.get("blocked") or (
                config["plan_gate_required"] and row.get("plan_review", {}).get("verdict") != "pass"
            )):
                raise ValueError("The plan needs a passing review")
        if ev == "deliver":
            from .delivery import verify_delivery

            if digest(verify_delivery(data["delivery"], self.workspace, seed)) != data.get("digest"):
                raise Conflict("The delivery fingerprint changed")
        if ev == "undo":
            if not row or not undoable(row, at, config["undo_hours"]):
                raise ValueError("Only the latest human action within the undo window can be undone")
            if data.get("target") != row["history"][-1]["id"]:
                raise Conflict("Undo target changed")
        if ev in OUTCOMES:
            duration = config["cooldown_days"].get(OUTCOMES[ev], config["cooldown_days"]["default"])
            data["cooldown_until"] = (self.local_date(at) + timedelta(days=duration)).isoformat()
        if ev == "revise":
            if not data.get("note", "").strip():
                raise ValueError("Revision requires a note")
            if row["plan_revisions"] >= config["max_plan_revisions"]:
                entry["ev"] = "blocked"
        if ev in {"enrich", "review", "archive_suggest", "prediction", "blocked"} and row is None:
            raise ValueError("Unknown seed")

    def in_cooldown(self, row, at=None):
        end = row.get("cooldown_until")
        return bool(end and self.local_date(at or self.now()).isoformat() < end)

    def _stage(self, entry, events):
        entry = deepcopy(entry)
        validate(entry)
        if any(item["id"] == entry["id"] for item in events):
            return None
        self._prepare(entry, fold(events))
        fold([*events, entry])
        events.append(entry)
        return entry

    def record(self, entry):
        with write_lock(self.lock_path):
            staged = self._stage(entry, self.events())
            if staged:
                append_jsonl(self.path, [staged])
            return staged

    def emit(self, seed, ev, *, by="system", data=None, key=None):
        return self.record(event(seed, ev, key or uuid.uuid4().hex, by=by, data=data, at=self.now()))

    def apply(self, decisions, *, require_bindings=True):
        if not isinstance(decisions, list) or not decisions:
            raise ValueError("Expected a nonempty array of decisions")
        with write_lock(self.lock_path):
            events = self.events()
            staged = []
            for decision in decisions:
                if not isinstance(decision, dict) or set(decision) - {
                    "seed", "action", "revision", "digest", "note", "category", "covered_by", "version"
                }:
                    raise ValueError("Invalid decision fields")
                data = decision.copy()
                seed, action = data.pop("seed", None), data.pop("action", None)
                for field in ("seed", "action", "revision", "digest", "note", "category", "covered_by", "version"):
                    value = seed if field == "seed" else action if field == "action" else data.get(field)
                    if value is not None and not isinstance(value, str):
                        raise ValueError(f"{field} must be text")
                rows = fold(events)
                if action in {"rollback", "resume"} and seed == "@settings":
                    from .prior import preference_decision

                    entry = preference_decision(self, events, action, data, require_bindings)
                else:
                    if action not in DECISIONS or seed not in rows:
                        raise ValueError("Unknown seed or decision")
                    row = rows[seed]
                    if require_bindings and not data.get("revision"):
                        raise ValueError("Decision requires a revision")
                    data.setdefault("revision", row["revision"])
                    if action in {"approve", "accept"}:
                        field = "contract_digest" if action == "approve" else "result_digest"
                        if require_bindings and not data.get("digest"):
                            raise ValueError("Decision requires a fingerprint")
                        data.setdefault("digest", row.get(field))
                    if action == "undo":
                        data["target"] = row["history"][-1]["id"]
                    key = digest({"action": action, **data})
                    entry = event(seed, action, key, by="human", data=data, at=self.now())
                if any(item["id"] == entry["id"] for item in events):
                    raise Conflict("Decision already applied. Refresh the snapshot.")
                staged.append(self._stage(entry, events))
            append_jsonl(self.path, staged)
            return staged
