"""Explicit, bounded source readback for queued seeds."""
import ipaddress
import socket
import time
from html.parser import HTMLParser
from urllib import request
from urllib.parse import urlsplit

from .sieve import defang_bootstrap, score
from .urls import safe_web_url

MAX_BYTES = 64 * 1024
MAX_CHARS = 3000
TIMEOUT = 10


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style", "template"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(url):
    parts = urlsplit(safe_web_url(url))
    port = parts.port or (443 if parts.scheme == "https" else 80)
    addresses = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("Readback requires a public address")
    req = request.Request(url, headers={"Accept": "text/html,text/plain"})
    opener = request.build_opener(NoRedirect())
    start = time.monotonic()
    with opener.open(req, timeout=TIMEOUT) as stream:
        content_type = stream.headers.get_content_type()
        if content_type not in {"text/html", "text/plain"}:
            raise ValueError("Readback requires HTML or plain text")
        chunks, remaining = [], MAX_BYTES
        while remaining and time.monotonic() - start < TIMEOUT:
            chunk = stream.read1(min(remaining, 8192))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if time.monotonic() - start >= TIMEOUT:
            raise TimeoutError("Source readback timed out")
        charset = stream.headers.get_content_charset() or "utf-8"
        try:
            body = b"".join(chunks).decode(charset, errors="replace")
        except LookupError:
            body = b"".join(chunks).decode("utf-8", errors="replace")
    if content_type == "text/html":
        reader = VisibleText()
        reader.feed(body)
        body = " ".join(reader.parts)
    return body


def hydrate(ledger, seed, fetcher=None):
    row = ledger.view().get(seed)
    if not row or row["status"] != "queued":
        raise ValueError("Hydrate requires a queued seed")
    text = (fetcher or fetch)(safe_web_url(row["canonical_url"]))
    excerpt = defang_bootstrap(text[:MAX_BYTES])
    excerpt = " ".join(excerpt.split())[:MAX_CHARS]
    if not excerpt:
        raise ValueError("Source returned no usable text")
    fields = {"excerpt": excerpt}
    fields.update(score({**row, **fields}, ledger.goals))
    return ledger.emit(seed, "enrich", data={"fields": fields, "revision": row["revision"]})
