"""Build portable review boards and serve them over loopback."""
import hmac
import json
import secrets
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .archive import CATEGORIES, archive_choice
from .config import atomic_write, json_text
from .importers import inbox
from .insights import audit_closures, cluster_bets, loop_status, summarize_envelope
from .ledger import Conflict, fold, undoable
from .prior import status
from .rank import ranked

MAX_BODY = 256 * 1024


def public_row(row):
    return {key: value for key, value in row.items() if key != "history"}


def active_row(ledger, row):
    from .review import live_bundle, verify_acceptance

    view = public_row(row)
    if row["status"] == "building" and row.get("acceptance_review"):
        view["acceptance_review"] = verify_acceptance(
            row["acceptance_review"], live_bundle(row, "acceptance"), ledger.workspace,
        )
    return view


def board_data(ledger, *, static=False, audit=True):
    config = ledger.config
    events = ledger.events()
    rows = fold(events)
    preferences = status(ledger, events, rows)
    queue = ranked(ledger, events, rows, preferences)
    recorded = {row["cluster_key"] for row in rows.values()}
    pending = [row for row in inbox(ledger) if row["cluster_key"] not in recorded]
    closed = [row for row in rows.values() if row["status"] in {"done", "dropped"}]
    stages = [row for row in rows.values() if row["status"] in {"planning", "plan_review", "building"}]
    return {
        "static": static, "head": events[-1]["id"] if events else "empty", "at": ledger.now().isoformat(),
        "counts": {"inbox": len(pending), **Counter(row["status"] for row in rows.values())},
        "inbox": pending, "queue": [{**public_row(row), "archive_category": archive_choice(row)}
                                   for row in queue[:config["visible_queue"]]],
        "stages": [{**active_row(ledger, row), "archive_category": archive_choice(row)} for row in stages],
        "history": [{**public_row(row), "cooling_down": ledger.in_cooldown(row)}
                    for row in sorted(closed, key=lambda row: (row["closed_at"], row["id"]), reverse=True)],
        "prior": preferences, "max_plan_revisions": config["max_plan_revisions"],
        "plan_gate_required": config["plan_gate_required"],
        "acceptance_review_required": config["acceptance_review_required"],
        "categories": CATEGORIES, "paused": (ledger.state / "PAUSED").exists(),
        "undo_hours": config["undo_hours"],
        "undo": [{"id": row["id"], "title": row.get("title"), "revision": row["revision"],
                  "action": row["history"][-1]["ev"], "at": row["history"][-1]["ts"]}
                 for row in rows.values() if undoable(row, ledger.now(), config["undo_hours"])],
        "loop": loop_status(ledger, events, rows), "bets": cluster_bets(rows, ledger.goals["mechanism_hints"]),
        "closures": audit_closures(ledger, events) if audit else {"findings": []},
        "shadow": summarize_envelope(events),
    }


def html(data):
    payload = json_text(data).replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
    template = Path(__file__).with_name("board.html").read_text(encoding="utf-8")
    return template.replace("/* BOARD_DATA */", payload, 1)


def render(ledger, out=None, *, static=False, audit=True):
    path = Path(out) if out is not None else ledger.state / "board.html"
    atomic_write(path, html(board_data(ledger, static=static, audit=audit)).encode("utf-8"))
    return path


def make_server(ledger, port=8765):
    access = secrets.token_urlsafe(16)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(15)
            super().setup()

        def log_message(self, *args):
            pass

        def send(self, code, value, media="application/json"):
            payload = (json_text(value) if media == "application/json" else value).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", media + "; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(payload)

        def authorized(self, query=False):
            port = self.server.server_port
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1"}
            header = self.headers.get("X-Seedfarm-Token", "")
            if query:
                header = (parse_qs(urlsplit(self.path).query).get("t") or [header])[0]
            if (self.headers.get_all("Host", []) == [self.headers.get("Host")]
                    and self.headers.get("Host") in hosts
                    and hmac.compare_digest(header.encode("utf-8"), access.encode("ascii"))):
                return True
            self.send(403, {"error": "Forbidden"})
            return False

        def do_GET(self):
            path = urlsplit(self.path).path
            if not self.authorized(query=path == "/"):
                return
            if path == "/":
                self.send(200, html(board_data(ledger)), "text/html")
            elif path == "/snapshot":
                self.send(200, board_data(ledger))
            else:
                self.send(404, {"error": "Not found"})

        def do_POST(self):
            if not self.authorized():
                return
            if self.path != "/decide":
                self.send(404, {"error": "Not found"})
                return
            if self.headers.get_content_type() != "application/json":
                self.send(415, {"error": "Expected application/json"})
                return
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self.send(400, {"error": "Expected Content-Length"})
                return
            if not 1 <= length <= MAX_BODY:
                self.send(413, {"error": "Decision body is out of bounds"})
                return
            try:
                batch = json.loads(self.rfile.read(length))
                applied = ledger.apply(batch)
            except Conflict as exc:
                self.send(409, {"error": str(exc)})
            except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
                self.send(400, {"error": str(exc)})
            else:
                self.send(200, {"applied": applied, "snapshot": board_data(ledger)})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler), access


def serve(ledger, port=8765):
    server, credential = make_server(ledger, port)
    with server:
        print(f"http://127.0.0.1:{server.server_port}/?t={credential}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
