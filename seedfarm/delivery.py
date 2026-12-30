"""Delivery receipts and optional commit provenance checks."""
import hashlib
import re
import subprocess

from .config import workspace_file
from .ledger import digest

SCHEMA = "seedfarm-delivery.v1"
DESTINATIONS = {"tool", "skill", "knowledge", "zero_new", "report"}
CHECK_FIELDS = {"question", "how_to_verify", "expected", "recommendation"}
MACHINE_COMMAND = re.compile(
    r"\x60|\b(?:run|execute|type|invoke)\s+(?:the command|command|terminal|pytest|make|npm|git|python)"
    r"|(?:^|\s)(?:git|python[0-9.]*|pytest|npm|npx|curl|wget|bash|pwsh|powershell|make|docker|node|pip)\s+[\w./-]"
    r"|(?:^|\s)(?:\$\s|>\s|\./\S+)", re.I,
)


def file_digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            hasher.update(block)
    return hasher.hexdigest()


def git(workspace, *args):
    try:
        result = subprocess.run(["git", "-C", str(workspace), *args], capture_output=True,
                                encoding="utf-8", errors="replace", timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def text(value, maximum=1000):
    return isinstance(value, str) and 1 <= len(value.strip()) <= maximum


def verify_delivery(receipt, workspace, seed=None):
    keys = {"schema", "destination", "summary", "artifacts", "not_run", "human_checks"}
    if (not isinstance(receipt, dict) or not keys <= set(receipt)
            or set(receipt) - keys - {"covered_by", "commit"}
            or receipt["schema"] != SCHEMA or receipt["destination"] not in DESTINATIONS
            or not text(receipt["summary"])):
        raise ValueError("Invalid delivery receipt")
    artifacts = receipt["artifacts"]
    if not isinstance(artifacts, list):
        raise ValueError("Artifacts must be a list")
    for item in artifacts:
        if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
            raise ValueError("Artifact requires path and sha256")
        if item["sha256"] != file_digest(workspace_file(workspace, item["path"])):
            raise ValueError("Artifact sha256 changed")
    pending = receipt["not_run"]
    if not isinstance(pending, list) or any(not text(item) for item in pending):
        raise ValueError("Explicitly list checks that were not run")
    checks = receipt["human_checks"]
    if not isinstance(checks, list) or len(checks) > 3:
        raise ValueError("At most three manual checks are allowed")
    for check in checks:
        if (not isinstance(check, dict) or set(check) != CHECK_FIELDS
                or any(not text(value) or MACHINE_COMMAND.search(value) for value in check.values())):
            raise ValueError("Manual checks must contain four plain-language fields without machine commands")
    if receipt["destination"] == "zero_new":
        workspace_file(workspace, receipt.get("covered_by"))
    elif "covered_by" in receipt:
        raise ValueError("Only zero_new uses covered_by")
    if "commit" in receipt:
        commit = receipt["commit"]
        if not isinstance(commit, str) or not re.fullmatch(r"[a-fA-F0-9]{7,64}", commit):
            raise ValueError("Commit must be a hexadecimal object ID")
        if seed is not None:
            trailers = git(workspace, "show", "-s", "--format=%(trailers:key=Seed-ID,valueonly)", commit)
            if trailers is None or seed not in trailers.splitlines():
                raise ValueError("Commit lacks a matching Seed-ID trailer")
    return receipt


def deliver(ledger, seed, receipt):
    row = ledger.view().get(seed)
    if not row or row["status"] != "building":
        raise ValueError("Delivery requires a building seed")
    verify_delivery(receipt, ledger.workspace, seed)
    fingerprint = digest(receipt)
    return ledger.emit(seed, "deliver", key=digest([row["revision"], fingerprint]), data={
        "delivery": receipt, "digest": fingerprint, "revision": row["revision"],
    })
