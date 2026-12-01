"""Utility functions for the blog app."""

from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import bleach
import markdown
from bleach.css_sanitizer import CSSSanitizer
from django.conf import settings

# Pagination constants
POSTS_PER_PAGE = 10
TILS_PER_PAGE = 20
BOOKMARKS_PER_PAGE = 20
FEED_PER_PAGE = 20

# Allowed HTML tags for sanitized markdown output
ALLOWED_TAGS = [
    "p",
    "br",
    "hr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "ul",
    "ol",
    "li",
    "a",
    "strong",
    "em",
    "code",
    "pre",
    "blockquote",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
    "div",
    "span",
    "img",
    "sup",
    "sub",
    "del",
    "ins",
    "details",
    "summary",
]

ALLOWED_ATTRIBUTES = {
    "a": ["href", "title", "rel"],
    "img": ["src", "alt", "title", "width", "height"],
    "code": ["class", "style"],
    "pre": ["class", "style"],
    "blockquote": ["class"],
    "div": ["class", "style"],
    "details": ["open"],
    "span": ["class", "style"],
    "th": ["align"],
    "td": ["align"],
}

_MARKDOWN_EXTENSIONS = [
    "extra",
    "toc",
    "pymdownx.highlight",
    "pymdownx.superfences",
]

_MARKDOWN_EXTENSION_CONFIGS = {
    "pymdownx.highlight": {
        "css_class": "codehilite",
        "use_pygments": True,
        "guess_lang": True,
        "noclasses": True,
        "pygments_style": "monokai",
    },
    "pymdownx.superfences": {},
}

_CSS_SANITIZER = CSSSanitizer(
    allowed_css_properties=[
        "color",
        "background",
        "background-color",
        "font-weight",
        "font-style",
        "line-height",
    ]
)

_BLEACH_CLEANER = bleach.Cleaner(
    tags=ALLOWED_TAGS,
    attributes=ALLOWED_ATTRIBUTES,
    css_sanitizer=_CSS_SANITIZER,
    strip=True,
)


@lru_cache(maxsize=512)
def _render_markdown_cached(content: str) -> str:
    html = markdown.markdown(
        content,
        extensions=_MARKDOWN_EXTENSIONS,
        extension_configs=_MARKDOWN_EXTENSION_CONFIGS,
    )
    return _BLEACH_CLEANER.clean(html)


def render_markdown(content: str) -> str:
    """Convert markdown content to sanitized HTML, cached by content string."""
    if not content:
        return ""
    return _render_markdown_cached(content)


_INTERNAL_HOSTS = frozenset(
    {"rohansweblog.com", "www.rohansweblog.com", "localhost", "127.0.0.1"}
)
_EXISTING_REF_KEYS = frozenset({"ref", "utm_source", "via"})
_BOT_UA_TOKENS = (
    "bot",
    "crawler",
    "spider",
    "slurp",
    "bingpreview",
    "facebookexternalhit",
    "twitterbot",
    "linkedinbot",
    "whatsapp",
    "telegrambot",
    "discordbot",
    "curl/",
    "wget/",
    "python-requests",
    "python-urllib",
    "httpx",
    "go-http-client",
    "headlesschrome",
    "lighthouse",
    "ahrefs",
    "semrush",
    "mj12bot",
    "dotbot",
    "petalbot",
    "bytespider",
)


def add_ref_param(url: str, ref: str | None = None) -> str:
    """Append ?ref=rohansweblog.com to external HTTP(S) URLs unless already attributed."""
    if not url or not isinstance(url, str):
        return url or ""
    raw = url.strip()
    if not raw:
        return ""

    ref_value = (
        ref if ref is not None else getattr(settings, "SITE_REF_NAME", "")
    ).strip()
    if not ref_value:
        return raw

    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw

    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return raw

    host = parts.hostname.lower()
    if host in _INTERNAL_HOSTS or host.endswith(".rohansweblog.com"):
        return raw

    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    if any(k.lower() in _EXISTING_REF_KEYS for k, _ in query_pairs):
        return raw

    query_pairs.append(("ref", ref_value))
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            urlencode(query_pairs, doseq=True),
            parts.fragment,
        )
    )


def is_bot_request(request) -> bool:
    """Heuristic check to avoid counting known crawlers/scrapers in click counters."""
    if request.method == "HEAD":
        return True
    ua = (request.META.get("HTTP_USER_AGENT") or "").strip().lower()
    if not ua:
        return False
    return any(token in ua for token in _BOT_UA_TOKENS)


def extract_internal_path(request) -> str:
    """Extract a sanitized internal path (no host/query PII) from ?src= or Referer."""
    src = (request.GET.get("src") or "").strip()
    if src.startswith("/") and not src.startswith("//"):
        return urlsplit(src).path[:300]

    referer = (request.META.get("HTTP_REFERER") or "").strip()
    if not referer:
        return ""
    try:
        parts = urlsplit(referer)
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    req_host = (request.get_host().split(":")[0] if request else "").lower()
    if host and (host == req_host or host in _INTERNAL_HOSTS):
        return parts.path[:300]
    return ""
