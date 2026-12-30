"""Release fixtures contain only synthetic public examples."""
import re
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from seedfarm.demo import SEEDS

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = (
    r"\." + r"state[/\\]", r"\b" + "LE" + r"O\b", "LE" + "O_", "MONO" + "REPO",
    r"\bLI" + r"N-\d+", "multi" + "ca", r"@g" + r"mail\.com",
    r"[A-Za-z]:[/\\]Us" + r"ers[/\\]", r"/Us" + r"ers/", r"t" + r"s\.net",
    r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b",
    r"\bs" + r"k-[A-Za-z0-9_-]{16,}", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
)


class PrivacyTests(unittest.TestCase):
    def test_exportable_text_excludes_private_identifiers(self):
        files = sorted(path for folder in ("seedfarm", "docs", "tests", "examples", ".github")
                       for path in (ROOT / folder).rglob("*")
                       if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc")
        files.extend(ROOT / name for name in ("README.md", "PROMOTION_PROTOCOL.md", "pyproject.toml"))
        files.extend(path for name in ("LICENSE", ".gitignore")
                     if (path := ROOT / name).is_file())
        for path in files:
            value = path.read_text(encoding="utf-8")
            for pattern in PATTERNS:
                with self.subTest(file=path.relative_to(ROOT), pattern=pattern):
                    self.assertIsNone(re.search(pattern, value, re.I))

    def test_demo_domains_are_reserved_or_synthetic(self):
        page = (ROOT / "docs" / "board.html").read_text(encoding="utf-8")
        urls = [url for _, url, *_ in SEEDS]
        urls.extend(re.findall(r'https?://[^"\\\s<>]+', page))
        self.assertTrue(urls)
        for url in urls:
            parsed = urlsplit(url)
            self.assertIn(parsed.hostname, {"example.com", "example.org", "github.com"})
            if parsed.hostname == "github.com":
                self.assertTrue(parsed.path.startswith("/example-org/"))
