"""Small cached reader for the public Al Jazeera Arabic sports section.

Only article metadata and short excerpts are returned; every item links back
 to the publisher. No third-party API credentials are used by this module.
"""
from html.parser import HTMLParser
import logging
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

from local_time import yemen_now

SOURCE_URL = "https://www.aljazeera.net/sport"
SOURCE_HOST = "www.aljazeera.net"
CACHE_TTL_SECONDS = 10 * 60
MAX_RESPONSE_BYTES = 1_500_000
MAX_ITEMS = 24
logger = logging.getLogger("MarzouqiFlix")
_cache_lock = threading.Lock()
_cache = {"at": 0.0, "payload": None}


class _ArticleParser(HTMLParser):
    """Extract headline cards from article elements without running page scripts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []
        self.current = None
        self.capture_tag = None
        self.capture_field = None
        self.capture_depth = 0
        self.capture_parts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "article" and self.current is None:
            self.current = {"title": "", "description": "", "url": "", "image_url": "", "published_at": ""}
            return
        if self.current is None:
            return
        if self.capture_tag == tag:
            self.capture_depth += 1
        if tag == "a" and not self.current["url"]:
            href = attrs.get("href", "")
            absolute = _publisher_url(href)
            if absolute and "/sport/" in urlsplit(absolute).path:
                self.current["url"] = absolute
        if tag == "img" and not self.current["image_url"]:
            image = attrs.get("data-src") or attrs.get("data-lazy-src") or attrs.get("src") or ""
            absolute_image = _publisher_url(image)
            if absolute_image:
                self.current["image_url"] = absolute_image
        if tag == "time" and not self.current["published_at"]:
            self.current["published_at"] = (attrs.get("datetime") or attrs.get("data-date") or "").strip()
        if tag in {"h1", "h2", "h3", "h4"} and not self.current["title"] and self.capture_tag is None:
            self.capture_tag, self.capture_field, self.capture_depth = tag, "title", 1
            self.capture_parts = []
        elif tag == "p" and not self.current["description"] and self.capture_tag is None:
            self.capture_tag, self.capture_field, self.capture_depth = tag, "description", 1
            self.capture_parts = []

    def handle_endtag(self, tag):
        if self.current is None:
            return
        if self.capture_tag == tag:
            self.capture_depth -= 1
            if self.capture_depth <= 0:
                value = " ".join(" ".join(self.capture_parts).split())
                if self.capture_field == "title" and value:
                    self.current["title"] = value
                elif self.capture_field == "description" and value:
                    self.current["description"] = value
                self.capture_tag = self.capture_field = None
                self.capture_depth = 0
                self.capture_parts = []
        if tag == "article":
            self._finish_article()

    def handle_data(self, data):
        if self.current is not None and self.capture_tag:
            self.capture_parts.append(data)

    def _finish_article(self):
        if self.current and self.capture_tag:
            value = " ".join(" ".join(self.capture_parts).split())
            if self.capture_field == "title" and value:
                self.current["title"] = value
            elif self.capture_field == "description" and value:
                self.current["description"] = value
        item = self.current or {}
        if item.get("title") and item.get("url"):
            item["title"] = item["title"][:240]
            item["description"] = item.get("description", "")[:420]
            item["category"] = _category_for(item["title"], item["description"])
            if not any(existing["url"] == item["url"] for existing in self.items):
                self.items.append(item)
        self.current = None
        self.capture_tag = self.capture_field = None
        self.capture_depth = 0
        self.capture_parts = []


def _publisher_url(value):
    value = str(value or "").strip()
    if not value:
        return ""
    absolute = urljoin(SOURCE_URL.rstrip("/") + "/", value)
    parts = urlsplit(absolute)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (host == SOURCE_HOST or host.endswith(".aljazeera.net")):
        return ""
    return absolute


def _category_for(title, description):
    text = f"{title} {description}".lower()
    other = ("تنس", "كرة السلة", "كرة اليد", "سباحة", "فورمولا", "ملاكمة", "غولف", "ألعاب قوى", "أولمبي")
    arab = ("مصر", "المصري", "الأهلي", "الزمالك", "المغرب", "الجزائر", "تونس", "السعودية", "قطر", "الإمارات", "عربي")
    if any(word in text for word in other):
        return "رياضات أخرى"
    if any(word in text for word in arab):
        return "الكرة العربية"
    return "كرة القدم"


def _copy_payload(payload, stale=False):
    result = dict(payload or {})
    result["items"] = [dict(item) for item in (payload or {}).get("items", [])]
    result["stale"] = bool(stale)
    return result


def get_sports_news(force_refresh=False):
    """Return a cached Arabic sports-news payload and HTTP status for Flask."""
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get("payload")
        if cached and not force_refresh and now - _cache["at"] < CACHE_TTL_SECONDS:
            return _copy_payload(cached), 200
        try:
            request = Request(SOURCE_URL, headers={
                "Accept": "text/html,application/xhtml+xml",
                "User-Agent": "Mozilla/5.0 (compatible; MarzouqiFlix/1.0; +https://www.aljazeera.net/sport)",
            })
            with urlopen(request, timeout=15) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("sports news source response exceeded the size limit")
            page = raw.decode("utf-8", errors="replace")
            parser = _ArticleParser()
            parser.feed(page)
            parser.close()
            if parser.current:
                parser._finish_article()
            items = parser.items[:MAX_ITEMS]
            if not items:
                raise ValueError("sports news source returned no article cards")
            payload = {
                "source": "الجزيرة نت – رياضة",
                "source_url": SOURCE_URL,
                "updated_at": yemen_now().isoformat(timespec="seconds"),
                "items": items,
                "stale": False,
            }
            _cache.update({"at": time.monotonic(), "payload": payload})
            return _copy_payload(payload), 200
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeError, ValueError) as error:
            logger.warning("Sports news source unavailable (%s)", type(error).__name__)
            if cached:
                return _copy_payload(cached, stale=True), 200
            return {
                "error": "تعذر جلب الأخبار الرياضية من المصدر حالياً.",
                "source": "الجزيرة نت – رياضة",
                "source_url": SOURCE_URL,
                "updated_at": None,
                "items": [],
                "stale": False,
            }, 502
