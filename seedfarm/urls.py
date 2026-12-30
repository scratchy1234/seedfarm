"""Normalize web URLs and identify source clusters."""
import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING = {"ref", "fbclid", "gclid", "mc_cid", "mc_eid"}


def safe_web_url(url):
    if not isinstance(url, str):
        raise ValueError("URL must be a string")
    url = url.strip()
    if re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise ValueError("Invalid URL characters")
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname
            or parts.username is not None or parts.password is not None):
        raise ValueError("An HTTP(S) URL without credentials is required")
    _ = parts.port
    return url


def canonical_url(url):
    parts = urlsplit(safe_web_url(url))
    host = parts.hostname.lower().rstrip(".").encode("idna").decode("ascii")
    if ":" in host:
        host = "[" + host + "]"
    port = parts.port
    if port is not None and port != {"http": 80, "https": 443}[parts.scheme]:
        host += ":" + str(port)
    query = sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                   if not key.lower().startswith("utm_") and key.lower() not in TRACKING)
    return urlunsplit((parts.scheme, host, parts.path.rstrip("/"), urlencode(query), ""))


def cluster_key(url):
    parsed = urlsplit(canonical_url(url))
    host = parsed.hostname.removeprefix("www.")
    segments = parsed.path.strip("/").split("/")
    if host == "github.com" and len(segments) >= 2:
        return "github.com/" + "/".join(segments[:2]).lower().removesuffix(".git")
    if host in {"x.com", "twitter.com", "mobile.twitter.com"}:
        match = re.search(r"/status/(\d+)(?:/|$)", parsed.path)
        if match:
            return "x.com/status/" + match[1]
    if host in {"arxiv.org", "export.arxiv.org"} and segments[0] in {"abs", "pdf"}:
        paper = "/".join(segments[1:]).removesuffix(".pdf")
        if paper:
            return "arxiv.org/abs/" + re.sub(r"v\d+$", "", paper)
    authority = parsed.netloc.removeprefix("www.")
    return authority + parsed.path


def source_url(url):
    return urlsplit(canonical_url(url)).hostname


def seed_id(key):
    return "seed-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
