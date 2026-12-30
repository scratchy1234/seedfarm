"""Deterministic S1 scoring and optional model-assisted enrichment."""
import re

from .config import workspace_file
from .importers import inbox
from .urls import seed_id

PRIOR_MAX = 70
BOOTSTRAP = re.compile(
    r"(?:paste|give|send|copy|feed)\s+.{0,100}?(?:your|an?)\s+(?:ai\s+)?agent"
    r"|(?:把|将).{0,70}?(?:贴|发|交|复制|喂).{0,30}?(?:agent|助手|智能体)", re.I,
)
WEB_LINK = re.compile(r"https?://[^\s<>()]+", re.I)


def defang_bootstrap(text):
    lines = []
    for line in text.splitlines():
        if BOOTSTRAP.search(line):
            line = WEB_LINK.sub("[link removed]", line)
            line = BOOTSTRAP.sub("[instruction removed]", line)
        lines.append(line)
    return "\n".join(lines)


def contents(row):
    return "\n".join(row.get(field, "") for field in ("title", "note", "excerpt")).strip()


def matches(pattern, text):
    return bool(pattern and re.search(pattern, text, re.I))


def covered_by(row, goals, workspace):
    text = contents(row).casefold()
    for known in goals["existing"]:
        if (row["cluster_key"] in known.get("cluster_keys", [])
                or any(term and term.casefold() in text for term in known.get("keywords", []))):
            try:
                workspace_file(workspace, known["path"])
            except ValueError:
                continue
            return known["path"]
    return None


def score(row, goals):
    text = defang_bootstrap(contents(row))
    corpus = text + " " + " ".join(row.get("tags", []))
    noise = goals["noise"]
    topic = next((label for label, pattern in sorted(goals["topics"].items())
                  if matches(pattern, corpus)), "general")
    form = "link"
    base = {"topic": topic, "form": form, "engine": "rule-based",
            "roundup": matches(noise.get("roundup"), text), "needs_readback": False}
    if any(term and term.casefold() in corpus.casefold() for term in goals["deny_terms"]):
        return {**base, "score": 15, "filtered": True, "reason": "Blocked term"}
    for name, reason in (("rant", "Rant"), ("self_promo", "Self-promotion")):
        if matches(noise.get(name), text):
            return {**base, "score": 15, "filtered": True, "reason": reason}
    if not WEB_LINK.sub("", text).strip():
        return {**base, "score": 45, "filtered": False, "needs_readback": True,
                "reason": "Source needs readback"}
    if matches(noise.get("release"), text) and not matches(noise.get("mechanism"), text):
        return {**base, "score": 20, "filtered": True, "reason": "Release without a reusable mechanism"}
    if len(text) < 16:
        return {**base, "score": 20, "filtered": True, "reason": "Too little context"}

    matched = [(label, rule["weight"]) for label, rule in sorted(goals["lexicons"].items())
               if matches(rule["pattern"], corpus)]
    priority = [rule for rule in goals["priorities"] if rule["term"].casefold() in corpus.casefold()]
    score_value = 35 + sum(weight for _, weight in matched) + sum(rule["weight"] for rule in priority)
    form = max(matched, key=lambda match: match[1])[0] if matched else "note"
    return {**base, "form": form, "score": max(0, min(PRIOR_MAX, score_value)), "filtered": False,
            "reason": ", ".join([name for name, _ in matched] + [rule["term"] for rule in priority])
            or "Captured context"}


def model_score(value):
    if (set(value) != {"score", "reason", "hypothesis", "next_experiment", "success", "disconfirming_signal"}
            or type(value["score"]) is not int or not 0 <= value["score"] <= 100
            or any(not isinstance(text, str) or not 1 <= len(text.strip()) <= 400
                   for name, text in value.items() if name != "score")):
        raise ValueError("Invalid model scoring result")
    return value


def pending(ledger, rows=None):
    rows = ledger.view() if rows is None else rows
    seen = {row["cluster_key"] for row in rows.values()}
    return [row for row in inbox(ledger) if row["cluster_key"] not in seen]


def sieve(ledger, *, use_llm=False, client=None):
    from .llm import optional

    result = {"queued": 0, "filter": 0, "covered": 0, "duplicates": 0, "needs_readback": 0}
    rows = ledger.view()
    goals = ledger.goals
    for raw in pending(ledger, rows):
        fields = {**raw, **score(raw, goals)}
        fields["same_source"] = next((row["id"] for row in rows.values()
                                      if row["source_lane"] == raw["source_lane"]
                                      and row.get("author") and row["author"] == raw["author"]
                                      and row["status"] == "queued"), None)
        existing = covered_by(raw, goals, ledger.workspace)
        if existing:
            action = "covered"
        elif fields["filtered"]:
            action = "filter"
        else:
            action = "intake"
            if use_llm and not fields["needs_readback"]:
                response, engine = optional(
                    "Score goal fit from 0 to 100. Return score, reason, hypothesis, next_experiment, "
                    "success, and disconfirming_signal.", {"excerpt": contents(raw)}, model_score, client,
                )
                fields.update(engine=engine)
                if response is not None:
                    fields.update(response)
        data = {"fields": fields}
        if existing:
            data["covered_by"] = existing
        seed = seed_id(raw["cluster_key"])
        if ledger.emit(seed, action, key="first-intake", data=data):
            result["queued" if action == "intake" else action] += 1
            result["needs_readback"] += int(fields["needs_readback"])
            rows[seed] = {"id": seed, "source_lane": fields["source_lane"],
                          "author": fields["author"], "status": "queued" if action == "intake" else action}
        else:
            result["duplicates"] += 1
    return result
