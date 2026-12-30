"""Freeze review inputs and verify independently supplied review receipts."""
import unicodedata

from .config import json_text, read_json, workspace_file, write_json
from .delivery import file_digest, text
from .ledger import Conflict, digest
from .llm import UNTRUSTED, defang, optional

PLAN = "seedfarm-plan-gate.v1"
ACCEPTANCE = "seedfarm-acceptance-audit.v1"
STATUSES = {"met", "partial", "unmet", "unverified"}


def require_keys(value, keys, label):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f"Unexpected fields in {label}")


def live_bundle(row, kind):
    if kind == "plan" and row["status"] == "plan_review":
        return {"seed": row["id"], "kind": kind, "contract_digest": row["contract_digest"],
                "card": row["card"]}
    if kind == "acceptance" and row["status"] == "building" and row.get("delivery"):
        return {"seed": row["id"], "kind": kind, "contract_digest": row["contract_digest"],
                "result_digest": row["result_digest"], "requirements": row["card"]["requirements"],
                "approved_scope": row["card"]["scope"], "delivery": row["delivery"]}
    raise ValueError("Review kind does not match the seed stage")


def bundle_path(ledger, bundle):
    return ledger.state / "bundles" / f"{bundle['seed']}-{bundle['kind']}-{digest(bundle)[:12]}.json"


def verify_plan(receipt, sha):
    require_keys(receipt, ("schema", "bundle_sha256", "verdict", "findings"), "plan receipt")
    if receipt["schema"] != PLAN or receipt["bundle_sha256"] != sha:
        raise Conflict("Plan bundle fingerprint changed")
    findings = receipt["findings"]
    if (receipt["verdict"] not in {"pass", "fix"} or not isinstance(findings, list)
            or not 1 <= len(findings) <= 5):
        raise ValueError("Plan review needs pass/fix and one to five findings")
    for index, finding in enumerate(findings, 1):
        require_keys(finding, ("id", "severity", "where", "problem", "fix"), "plan finding")
        if (finding["id"] != f"F{index}" or finding["severity"] not in {"blocker", "major"}
                or not text(finding["where"], 120) or not text(finding["problem"], 300)
                or not text(finding["fix"], 300)):
            raise ValueError("Invalid plan finding")
    return receipt


def verify_spans(spans, original):
    if not isinstance(spans, list) or not spans:
        raise ValueError("Requirement spans must be a nonempty list")
    used = set()
    for span in spans:
        require_keys(span, ("start", "end", "quote"), "requirement span")
        start, end = span["start"], span["end"]
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(original):
            raise ValueError("Span is outside the requirement")
        if span["quote"] != original[start:end]:
            raise ValueError("Quote does not match the original text")
        covered = set(range(start, end))
        if used & covered:
            raise ValueError("Requirement spans overlap")
        used.update(covered)
    required = {index for index, char in enumerate(original)
                if not char.isspace() and not unicodedata.category(char).startswith("P")}
    if required - used:
        raise ValueError("Spans do not cover the full requirement")


def verify_evidence(entries, workspace):
    if not isinstance(entries, list):
        raise ValueError("Evidence must be a list")
    readable = []
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError("Invalid evidence")
        if item.get("kind") == "summary":
            require_keys(item, ("kind", "text"), "summary evidence")
            if not text(item["text"]):
                raise ValueError("Summary evidence requires text")
        elif item.get("kind") == "file":
            require_keys(item, ("kind", "path", "sha256"), "file evidence")
            if (not isinstance(item["sha256"], str) or len(item["sha256"]) != 64
                    or any(char not in "0123456789abcdef" for char in item["sha256"])):
                raise ValueError("Invalid evidence fingerprint")
            try:
                current = file_digest(workspace_file(workspace, item["path"]))
            except (OSError, ValueError):
                continue
            if current == item["sha256"]:
                readable.append(item)
        else:
            raise ValueError("Unsupported evidence kind")
    return readable


def verify_acceptance(receipt, bundle, workspace):
    require_keys(receipt, ("schema", "bundle_sha256", "requirements"), "acceptance receipt")
    if receipt["schema"] != ACCEPTANCE or receipt["bundle_sha256"] != digest(bundle):
        raise Conflict("Acceptance bundle fingerprint changed")
    requirements = receipt["requirements"]
    if not isinstance(requirements, list) or len(requirements) != len(bundle["requirements"]):
        raise ValueError("Receipt must cover each original requirement")
    result = []
    for original, item in zip(bundle["requirements"], requirements):
        require_keys(item, ("text", "spans", "status", "scope_confirmed", "evidence"), "acceptance requirement")
        if (item["text"] != original or item["status"] not in STATUSES
                or type(item["scope_confirmed"]) is not bool):
            raise ValueError("Invalid requirement status or original text")
        verify_spans(item["spans"], original)
        has_file = verify_evidence(item["evidence"], workspace)
        status = item["status"]
        if not has_file:
            status = "unverified"
        elif status == "met" and not item["scope_confirmed"]:
            status = "partial"
        result.append({**item, "status": status})
    return {**receipt, "requirements": result}


def verified(ledger, bundle, receipt):
    if bundle["kind"] == "plan":
        return verify_plan(receipt, digest(bundle))
    return verify_acceptance(receipt, bundle, ledger.workspace)


def freeze(ledger, seed, kind, *, use_llm=False, client=None):
    row = ledger.view().get(seed)
    if not row:
        raise ValueError("Unknown seed")
    bundle = live_bundle(row, kind)
    path = bundle_path(ledger, bundle)
    write_json(path, bundle)
    schema = PLAN if kind == "plan" else ACCEPTANCE
    guidance = (
        "Evaluate the frozen plan. Return schema, bundle_sha256, verdict (pass/fix), and 1–5 "
        "findings with id F1–F5, severity blocker/major, where, problem, and fix."
        if kind == "plan" else
        "Audit each original requirement in order. Return schema, bundle_sha256, and requirements. "
        "For each, return text verbatim, spans (start inclusive, end exclusive, quote exact), "
        "status, scope_confirmed, and evidence (file path and sha256 or summary text)."
    )
    payload = {"schema": schema, "bundle_sha256": digest(bundle), "bundle": bundle}
    result = {"path": str(path), "bundle_sha256": digest(bundle),
              "prompt": UNTRUSTED + " " + guidance + "\n" + json_text(defang(payload))}
    if use_llm:
        receipt, engine = optional(guidance, payload, lambda value: verified(ledger, bundle, value), client)
        result.update(receipt=receipt, engine=engine)
    return result


def submit(ledger, seed, receipt, *, by="human"):
    schema = receipt.get("schema") if isinstance(receipt, dict) else None
    kind = {PLAN: "plan", ACCEPTANCE: "acceptance"}.get(schema)
    if kind is None:
        raise ValueError("Unknown review schema")
    row = ledger.view().get(seed)
    if not row:
        raise ValueError("Unknown seed")
    bundle = live_bundle(row, kind)
    path = bundle_path(ledger, bundle)
    if not path.is_file() or read_json(path) != bundle:
        raise Conflict("Freeze the current review bundle before submitting")
    result = verified(ledger, bundle, receipt)
    return ledger.emit(seed, "review", key=digest([row["revision"], result]), by=by,
                       data={"kind": kind, "receipt": result,
                       "revision": row["revision"]})
