"""Promotion evidence, reviewable experiment cards, and planner feedback."""
import re
from datetime import timedelta

from .ledger import active_events, digest, timestamp
from .sieve import contents, defang_bootstrap

EVIDENCE_FIELDS = ("hypothesis", "next_experiment", "success", "disconfirming_signal")
CARD_FIELDS = ("seed", "plan", "fruit", "decision", "blast_radius")
EMPTY_CARD_VALUES = {"n/a", "none", "-", "tbd", "todo", "unknown", "待定", "无"}
GENERIC = re.compile(
    r"^(?:look into(?: it)?|evaluate(?: it)?|try it|see if it works|improve things|评估一下|试试看|研究一下)$",
    re.I,
)
SENSITIVE = re.compile(r"token|password|密码|api.key|secret|credential", re.I)


def concrete(value):
    return (isinstance(value, str) and len(value.strip()) >= 4
            and value.strip().casefold() not in EMPTY_CARD_VALUES
            and not GENERIC.fullmatch(value.strip().rstrip(".。!！?？")))


def has_promotion_evidence(fields):
    return all(concrete(fields.get(field)) for field in EVIDENCE_FIELDS)


def candidate_gate(fields):
    return not fields.get("needs_readback") and has_promotion_evidence(fields)


def missing_direction(card):
    return [field for field in CARD_FIELDS + EVIDENCE_FIELDS if not concrete(card.get(field))]


def check_trial(scope):
    if not isinstance(scope, dict) or set(scope) != {"time_limit", "budget_limit", "isolation", "cleanup"}:
        raise ValueError("Trial requires time_limit, budget_limit, isolation, and cleanup")
    if not all(isinstance(scope[field], str) and scope[field].strip()
               and scope[field].strip().casefold() not in EMPTY_CARD_VALUES
               for field in ("time_limit", "budget_limit")):
        raise ValueError("Trial requires explicit time and budget limits")
    if scope["isolation"] not in {"branch", "worktree", "temporary-directory"} or scope["cleanup"] != "automatic":
        raise ValueError("Trial requires supported isolation and automatic cleanup")
    return scope


def lint_card(card):
    if not isinstance(card, dict):
        raise ValueError("Card must be an object")
    allowed = set(CARD_FIELDS + EVIDENCE_FIELDS) | {"plain_" + field for field in CARD_FIELDS}
    if set(card) - allowed - {"scope", "requirements", "engine"}:
        raise ValueError("Unexpected card fields")
    missing = missing_direction(card)
    if missing:
        raise ValueError("Missing or vague card fields: " + ", ".join(missing))
    for field in CARD_FIELDS:
        value = card.get("plain_" + field)
        if not isinstance(value, str) or not value.strip() or len(value) > 400:
            raise ValueError(f"plain_{field} must be 1–400 characters")
    check_trial(card.get("scope"))
    requirements = card.get("requirements")
    if (not isinstance(requirements, list) or not requirements
            or any(not concrete(text) for text in requirements)
            or len(set(requirements)) != len(requirements)):
        raise ValueError("Card requires distinct, verbatim requirements")
    return card


def contract_digest(card):
    return digest(lint_card(card))


def draft(row):
    title = defang_bootstrap(row.get("title", "")).strip() or row["canonical_url"]
    context = defang_bootstrap(row.get("note", "")).strip()
    evidence = {
        "hypothesis": f"A repeatable check can isolate the mechanism described by {title}.",
        "next_experiment": "Record a baseline and compare the proposed mechanism on three synthetic fixtures.",
        "success": "Three fixtures record comparable baseline and trial observations.",
        "disconfirming_signal": "A fixture cannot be repeated or the trial cannot isolate the mechanism.",
    }
    evidence.update({field: row[field] for field in EVIDENCE_FIELDS if concrete(row.get(field))})
    card = {
        "seed": title if concrete(title) else f"Investigate {title}",
        "plan": evidence["next_experiment"],
        "fruit": evidence["success"] + " Fixtures define the evidence boundary.",
        "decision": "A. Run the isolated comparison. B. Keep the source for reference.",
        "blast_radius": "Use a temporary directory for up to 30 minutes and $0. Remove it automatically after review.",
        "scope": {"time_limit": "30 minutes", "budget_limit": "$0",
                  "isolation": "temporary-directory", "cleanup": "automatic"},
        "requirements": [evidence["success"], evidence["disconfirming_signal"]],
        "engine": "rule-based",
        **evidence,
    }
    card.update({"plain_" + field: card[field][:400] for field in CARD_FIELDS})
    if context:
        card["plain_seed"] = (card["seed"] + " — " + context)[:400]
    return card


def feedback_block(ledger):
    at = ledger.now()
    since = at - timedelta(days=30)
    notes, precedents = [], []
    for entry in reversed(active_events(ledger.events())):
        if not since <= timestamp(entry["ts"]) <= at:
            continue
        note = entry["data"].get("note", "")
        if entry["by"] == "human" and note and len(notes) < 8:
            safe = "\n".join(line for line in note.splitlines() if not SENSITIVE.search(line))
            safe = defang_bootstrap(safe).strip()
            if safe and safe not in notes:
                notes.append(safe)
        if entry["ev"] in {"covered", "existing"} and len(precedents) < 5:
            value = entry["data"]["covered_by"]
            if not SENSITIVE.search(value) and value not in precedents:
                precedents.append(value)
    return {"human_notes": notes, "coverage_precedents": precedents}


def plan(ledger, seed, card=None, *, use_llm=False, client=None):
    row = ledger.view().get(seed)
    if not row or row["status"] not in {"queued", "planning"}:
        raise ValueError("Seed must be queued or planning")
    if card is None:
        if row.get("needs_readback"):
            raise ValueError("Read back the source or supply a sourced card before planning")
        card = draft(row)
        if use_llm:
            from .llm import optional

            response, engine = optional(
                "Improve this experiment card. Return the same fields as the draft. "
                "Keep every requirement verbatim and enforce isolated trial limits.",
                {"excerpt": contents(row), "draft": card, "feedback": feedback_block(ledger)},
                lambda value: validate_draft(value, card["requirements"]), client,
            )
            card = {**(response or card), "engine": engine}
    fingerprint = contract_digest(card)
    revision = row["revision"]
    if row["status"] == "queued":
        revision = ledger.apply([{"seed": seed, "action": "research", "revision": revision}])[0]["id"]
    return ledger.emit(seed, "ready", key=digest([revision, fingerprint]), data={"card": card, "digest": fingerprint,
                       "revision": revision})


def validate_draft(value, requirements):
    lint_card(value)
    if value["requirements"] != requirements:
        raise ValueError("Model changed original requirements")
    return value
