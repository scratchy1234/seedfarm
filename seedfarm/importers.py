"""Capture canonical web references without making network requests."""
import csv
from html.parser import HTMLParser
from pathlib import Path

from .ledger import append_jsonl, iter_jsonl, write_lock
from .urls import canonical_url, cluster_key, seed_id, source_url


class Bookmarks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag == "a" and dict(attrs).get("href"):
            self.current = {"url": dict(attrs)["href"], "title": "", "source_lane": "bookmarks"}

    def handle_data(self, data):
        if self.current is not None:
            self.current["title"] += data

    def handle_endtag(self, tag):
        if tag == "a" and self.current is not None:
            self.rows.append(self.current)
            self.current = None


def item(ledger, url, *, title="", note="", excerpt="", tags=(), source_lane="", author=""):
    canonical = canonical_url(url)
    if isinstance(tags, str):
        tags = tags.split(",")
    if not isinstance(tags, (list, tuple)) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError("Tags must be strings")
    fields = {"title": title, "note": note, "excerpt": excerpt,
              "source_lane": source_lane or source_url(canonical), "author": author}
    if any(not isinstance(value, str) for value in fields.values()):
        raise ValueError("Bookmark fields must be strings")
    return {
        "v": 1, "captured_at": ledger.now().isoformat(), "url": url.strip(),
        "canonical_url": canonical, "cluster_key": cluster_key(canonical),
        "tags": [tag.strip() for tag in tags if tag.strip()],
        **{key: value.strip() for key, value in fields.items()},
    }


def inbox(ledger):
    return list(iter_jsonl(ledger.state / "inbox.jsonl"))


def capture_many(ledger, rows):
    with write_lock(ledger.lock_path):
        present = {row["cluster_key"] for row in inbox(ledger)}
        present.update(row["cluster_key"] for row in ledger.view().values())
        added = []
        for row in rows:
            key = row["cluster_key"]
            if key not in present:
                present.add(key)
                added.append(row)
        if added:
            append_jsonl(ledger.state / "inbox.jsonl", added)
        return added


def capture(ledger, url, **fields):
    row = item(ledger, url, **fields)
    return {"seed": seed_id(row["cluster_key"]), "created": bool(capture_many(ledger, [row]))}


def import_file(ledger, path):
    path = Path(path)
    extension = path.suffix.lower()
    if extension in {".html", ".htm"}:
        parser = Bookmarks()
        parser.feed(path.read_text(encoding="utf-8-sig"))
        parser.close()
        rows = parser.rows
    elif extension == ".jsonl":
        rows = list(iter_jsonl(path, recover_tail=False))
    elif extension == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
    elif extension == ".txt":
        rows = [{"url": line.strip()} for line in path.read_text(encoding="utf-8-sig").splitlines()
                if line.strip() and not line.lstrip().startswith("#")]
    else:
        raise ValueError("Use a bookmarks HTML, JSONL, CSV, or TXT file")

    prepared, skipped = [], 0
    for row in rows:
        try:
            if not isinstance(row, dict):
                raise ValueError("Expected a bookmark object")
            fields = {key: row[key] for key in ("title", "note", "excerpt", "tags", "source_lane", "author")
                      if row.get(key) is not None}
            prepared.append(item(ledger, row.get("url"), **fields))
        except ValueError:
            skipped += 1
    added = capture_many(ledger, prepared)
    return {"captured": len(added), "duplicates": len(prepared) - len(added), "invalid": skipped}
