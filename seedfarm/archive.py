"""Archive classification suggestions and portable Markdown exports."""
from .config import atomic_write
from .ledger import digest
from .llm import optional
from .sieve import contents

CATEGORIES = ("learning", "prompt", "inspire", "silent", "unclassified")


def archive_input(row):
    return {"excerpt": contents(row), "url": row["canonical_url"]}


def valid_suggestion(row, suggestion):
    if not isinstance(suggestion, dict) or set(suggestion) != {
        "category", "evidence", "reason", "confident", "input_digest"
    }:
        return False
    source = archive_input(row)
    quote, reason = suggestion["evidence"], suggestion["reason"]
    return (suggestion["category"] in CATEGORIES and suggestion["confident"] is True
            and isinstance(quote, str) and 8 <= len(quote) <= 400 and quote in source["excerpt"]
            and isinstance(reason, str) and 4 <= len(reason.strip()) <= 240
            and suggestion["input_digest"] == digest(source))


def archive_choice(row):
    suggestion = row.get("archive_suggestion")
    return suggestion["category"] if valid_suggestion(row, suggestion) else "unclassified"


def suggest(ledger, seed, *, client=None):
    row = ledger.view().get(seed)
    if not row:
        raise ValueError("Unknown seed")
    source = archive_input(row)

    def validate(value):
        suggestion = {**value, "input_digest": digest(source)}
        if not valid_suggestion(row, suggestion):
            raise ValueError("Invalid archive suggestion")
        return suggestion

    result, engine = optional(
        "Suggest a category (learning, prompt, inspire, silent, unclassified). Return category, "
        "evidence as a verbatim excerpt, reason, and confident as a boolean.", source, validate, client,
    )
    if result is not None:
        ledger.emit(seed, "archive_suggest", by="llm",
                    data={"suggestion": result, "revision": row["revision"]})
    return {"suggestion": result, "engine": engine}


def markdown_text(value):
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("[", r"\[").replace("]", r"\]").replace("\n", " "))


def export_archive(ledger):
    rows = ledger.view()
    root = ledger.state / "archive"
    artifacts = []
    for category in CATEGORIES:
        lines = [f"# {category.title()}", ""]
        for row in sorted(rows.values(), key=lambda row: (row["updated_at"], row["id"])):
            if row.get("outcome") != "archived" or row.get("category") != category:
                continue
            title = markdown_text(row.get("title") or row["id"])
            note = markdown_text(row.get("last_note") or row.get("note") or "")
            url = row["canonical_url"].replace("<", "%3C").replace(">", "%3E")
            lines.extend([f"## {title}", "", f"- Source: <{url}>",
                          f"- Archived: {row['closed_at']}", "", note, ""])
        path = root / (category + ".md")
        atomic_write(path, "\n".join(lines).encode("utf-8"))
        artifacts.append(str(path))
    return artifacts
