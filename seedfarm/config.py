"""Configuration, clocks, and portable JSON persistence."""
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

DEFAULTS = {
    "undo_hours": 24, "max_plan_revisions": 2, "queue_days": 14,
    "expiry_warning_days": 3, "visible_queue": 20, "discard_penalty": 3,
    "roundup_penalty": 5,
    "cooldown_days": {
        "default": 14, "discard": 30, "filtered": 14, "expired": 14,
        "plan_rejected": 45, "archived": 90, "zero_new": 90, "accepted": 180,
    },
    "lane_yield": {"window": 30, "min": 8, "low": .15, "low_adjustment": -5,
                   "high": .6, "high_adjustment": 3},
    "prior": {"enabled": True, "half_life_days": 21},
    "auto_promote": {"enabled": False, "percent": 30, "min": 1, "max": 3,
                     "min_score": 50, "max_inflight": 3, "max_plan_review": 5},
    "plan_gate_required": False, "acceptance_review_required": False,
}

GOALS = {
    "schema": "seedfarm-goals.v1",
    "priorities": [{"term": "testing", "weight": 12}, {"term": "reproducible", "weight": 8}],
    "lexicons": {
        "method": {"pattern": r"\b(benchmark|measure|compare|protocol)\b", "weight": 16},
        "tool": {"pattern": r"\b(tool|library|script)\b", "weight": 8},
        "experience": {"pattern": r"\b(lessons|retrospective)\b", "weight": 6},
        "monetize": {"pattern": r"\b(pricing|revenue)\b", "weight": 6},
    },
    "topics": {"testing": r"testing|fixtures|regression", "automation": r"automation|pipeline"},
    "deny_terms": ["sponsored giveaway", "spam campaign"],
    "noise": {"rant": r"nothing works|everyone is wrong", "self_promo": r"buy my course",
              "roundup": r"annual roundup|year in review|top \d+",
              "release": r"announcing|now available|just launched",
              "mechanism": r"benchmark|measure|compare|protocol|algorithm|workflow|fixture"},
    "mechanism_hints": ["benchmark", "fixtures", "protocol", "workflow"],
    "existing": [],
}


def now():
    fixed = os.environ.get("SEEDFARM_FIXED_NOW")
    if fixed and fixed.endswith("Z"):
        raise ValueError("Clock must use a numeric UTC offset")
    result = datetime.fromisoformat(fixed) if fixed else datetime.now(timezone.utc)
    if result.utcoffset() is None:
        raise ValueError("Clock must include a UTC offset")
    return result.astimezone(timezone.utc)


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".write-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def write_json(path, value):
    atomic_write(path, (json_text(value) + "\n").encode("utf-8"))


def merge(defaults, overrides):
    if not isinstance(overrides, dict):
        raise ValueError("Configuration must be a JSON object")
    result = defaults.copy()
    for key, value in overrides.items():
        if key in defaults and isinstance(defaults[key], dict):
            value = merge(defaults[key], value)
        result[key] = value
    return result


def settings(state, name, defaults):
    path = state / (name + ".json")
    return merge(defaults, read_json(path) if path.exists() else {})


def workspace_file(workspace, filename):
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("A workspace-relative file path is required")
    relative = Path(filename)
    if relative.anchor or ".." in relative.parts:
        raise ValueError("File must be workspace-relative")
    path = (workspace / relative).resolve()
    if not path.is_relative_to(workspace.resolve()) or not path.is_file():
        raise ValueError("File must exist inside the workspace")
    return path
