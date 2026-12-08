"""
Single intake pipeline for agent-submitted content.

Every channel (HTTP API, Gmail draft, Django admin) funnels through
``submit_digest``. Agents never publish directly: items land as drafts unless
the target Series has ``auto_publish`` turned on.
"""

import base64
import email
import email.header
import email.utils
import hashlib
import html as html_lib
import imaplib
import ipaddress
import json
import logging
import math
import random
import re
import secrets
import socket
import time
from datetime import date, datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from .briefings import _unwrap_gmail_redirect
from .models import AgentToken, Digest, FeedItem, Series, Tag

logger = logging.getLogger(__name__)

MAX_BODY_CHARS = 200_000
MAX_TITLE_CHARS = 255
MAX_TAGS = 10
DEFAULT_SERIES_SLUG = "morning-digest"

DISALLOWED_HTML_RE = re.compile(
    r"<\s*/?\s*(?:div|span|style|script|iframe|table|tr|td|th|font|center|section|article|header|footer|html|head|body|link|meta)\b"
    r"|\bstyle\s*=",
    re.IGNORECASE,
)
MARKDOWN_H1_RE = re.compile(r"^#\s+\S", re.MULTILINE)

INTAKE_JSON_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "MorningDigestPayload",
    "description": (
        "Strict structured payload for Stevens, Muse, and Gemini to submit "
        "Morning Digests rendered natively in rohansweblog.com's editorial style."
    ),
    "type": "object",
    "required": ["title", "date", "sections"],
    "additionalProperties": False,
    "properties": {
        "series": {
            "type": "string",
            "default": DEFAULT_SERIES_SLUG,
            "description": "Target series slug (defaults to 'morning-digest').",
        },
        "title": {
            "type": "string",
            "minLength": 3,
            "maxLength": 120,
            "description": "Concise editorial headline (no emojis, no H1 prefix).",
        },
        "date": {
            "type": "string",
            "pattern": r"^\d{4}-\d{2}-\d{2}$",
            "description": "Edition date in YYYY-MM-DD format.",
        },
        "external_id": {
            "type": "string",
            "maxLength": 255,
            "description": "Optional idempotency key (defaults to date).",
        },
        "lede": {
            "type": "string",
            "maxLength": 600,
            "description": "1-3 sentence executive summary shown at the top.",
        },
        "tags": {
            "type": "array",
            "maxItems": MAX_TAGS,
            "items": {"type": "string", "minLength": 1, "maxLength": 40},
        },
        "tickers": {
            "type": "array",
            "maxItems": 20,
            "items": {
                "type": "object",
                "required": ["name", "value"],
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 24},
                    "value": {"type": "string", "minLength": 1, "maxLength": 32},
                    "change": {"type": "string", "maxLength": 24},
                },
            },
        },
        "sections": {
            "type": "array",
            "minItems": 1,
            "maxItems": 10,
            "items": {
                "type": "object",
                "required": ["heading", "items"],
                "additionalProperties": False,
                "properties": {
                    "heading": {"type": "string", "minLength": 2, "maxLength": 80},
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 12,
                        "items": {
                            "type": "object",
                            "required": ["title", "summary"],
                            "additionalProperties": False,
                            "properties": {
                                "title": {
                                    "type": "string",
                                    "minLength": 2,
                                    "maxLength": 160,
                                },
                                "url": {
                                    "type": "string",
                                    "pattern": r"^https?://",
                                },
                                "summary": {
                                    "type": "string",
                                    "minLength": 10,
                                    "maxLength": 1200,
                                },
                                "why_it_matters": {
                                    "type": "string",
                                    "maxLength": 500,
                                },
                                "deep_dive": {
                                    "type": "string",
                                    "maxLength": 2500,
                                },
                            },
                        },
                    },
                },
            },
        },
        "source_url": {
            "type": "string",
            "pattern": r"^https?://",
        },
    },
}

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
GMAIL_REDIRECT_RE = re.compile(
    r'https?://(?:www\.)?google\.com/url\?q=([^&"\'\s<>)]+)'
    r"(?:(?:&amp;|&)(?:sa|source|ust|usg|ved)=[A-Za-z0-9_.\-]*)*",
    re.IGNORECASE,
)
PRIVATE_URL_RES = (
    re.compile(r"https?://mail\.google\.com/[^\s\"'<>)]*", re.IGNORECASE),
    re.compile(r"https?://(?:www\.)?readwise\.io/review/[^\s\"'<>)]*", re.IGNORECASE),
    re.compile(
        r"https?://(?:www\.)?substack\.com/redirect/[^\s\"'<>)]*",
        re.IGNORECASE,
    ),
    re.compile(
        r"https?://[^\s\"'<>)]*[?&](?:authuser|token|unsubscribe|session_id|ck_subscriber_id)=[^\s\"'<>)]*",
        re.IGNORECASE,
    ),
)

_CLEAN_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "ref",
    "source",
    "mc_cid",
    "mc_eid",
    "fbclid",
    "gclid",
    "msclkid",
    "s",
    "si",
    "r",
    "j",
    "token",
    "ck_subscriber_id",
    "publication_id",
    "post_id",
    "isFreemail",
    "isfreemail",
    "triedRedirect",
    "triedredirect",
    "triedredirect",
    "utm_reader",
    "_bhlid",
    "jwt",
    "sid",
}

_JUNK_URL_HOSTS = (
    "substackcdn.com",
    "bucketeer-",
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "cdn.mcauto-images",
    "gallery.mailchimp.com",
    "images.beehiiv.com",
    "media.beehiiv.com",
    "ci3.googleusercontent.com",
    "lh3.googleusercontent.com",
    "refer.tldr.tech",
    "advertise.tldr.tech",
)

_JUNK_URL_SUBSTRINGS = (
    "/unsubscribe",
    "unsubscribe=",
    "/manage-subscription",
    "/manage_subscription",
    "/email-preferences",
    "/preferences",
    "/app-link",
    "/sign-in",
    "/account",
    "/subscribe?",
    "/subscribe/",
    "/upgrade",
    "substack.com/app",
    "substack.com/profile",
    "substack.com/chat",
    "substack.com/@",
    "twitter.com/intent/",
    "x.com/intent/",
    "facebook.com/sharer",
    "linkedin.com/share",
    "action=share",
    "action=like",
    "action=comment",
    "action=restack",
    "/pixel",
    "/open?",
    "/o.gif",
    "/wf/open",
)

_TRACKER_HOST_HINTS = (
    "substack.com",
    "open.substack.com",
    "tracking.tldrnewsletter.com",
    "links.tldrnewsletter.com",
    "link.mail.beehiiv.com",
    "links.morningbrew.com",
    "mandrillapp.com",
    "sendgrid.net",
    "list-manage.com",
    "convertkit-mail",
    "customeriomail.com",
    "hubspotlinks.com",
    "click.convertkit",
    "clicks.aweber.com",
    "email.mg.",
    "r.mail.",
    "click.",
    "clicks.",
    "track.",
    "links.",
    "link.",
    "go.",
    "t.co",
    "bit.ly",
    "buff.ly",
)


def _decode_substack_redirect_v2(url):
    """Decode https://substack.com/redirect/2/<base64json> offline without an HTTP call."""
    if not url or "substack.com/redirect/2/" not in url.lower():
        return ""
    parts = urlsplit(url.strip())
    seg = parts.path.split("/redirect/2/", 1)[-1].split("/", 1)[0]
    if not seg:
        return ""
    # Payload may be token.sig or raw base64url JSON {"e": "https://..."}
    b64 = seg.split(".", 1)[0]
    pad = "=" * ((4 - len(b64) % 4) % 4)
    try:
        decoded = base64.urlsafe_b64decode((b64 + pad).encode("ascii"))
        data = json.loads(decoded.decode("utf-8"))
        target = (data.get("e") or "").strip()
        if target.startswith(("http://", "https://")):
            return target
    except Exception:
        return ""
    return ""


def is_junk_newsletter_url(url):
    """Return True if a URL is newsletter chrome, tracking pixel, share button, or CDN image."""
    if not url or not url.startswith(("http://", "https://")):
        return True
    decoded = _decode_substack_redirect_v2(url)
    if decoded:
        url = decoded
    low = url.lower()
    if any(tok in low for tok in _JUNK_URL_SUBSTRINGS):
        return True
    parts = urlsplit(low)
    host = parts.netloc
    if any(h in host for h in _JUNK_URL_HOSTS):
        return True
    if parts.path.rstrip("/") in ("/subscribe", "/signup", "/advertise", "/refer"):
        return True
    if parts.path.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico")):
        return True
    if host in ("mail.google.com", "readwise.io") and (
        "/mail/" in parts.path or "/review/" in parts.path
    ):
        return True
    return False


def is_tracking_redirect_url(url):
    """Return True if a URL is a newsletter click-tracker or redirect wrapper."""
    if not url or not url.startswith(("http://", "https://")):
        return False
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    path = parts.path.lower()
    if host.endswith("substack.com") and (
        path.startswith("/redirect/") or path.startswith("/app-link/")
    ):
        return True
    if any(
        host == h or host.endswith("." + h) or host.startswith(h)
        for h in _TRACKER_HOST_HINTS
        if h != "substack.com"
    ):
        return True
    return False


def clean_public_url(url):
    """Strip tracking/subscriber query parameters and fragments while preserving canonical path."""
    if not url or not url.startswith(("http://", "https://")):
        return ""
    parts = urlsplit(url.strip())
    if not parts.netloc:
        return ""
    clean_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in _CLEAN_TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc,
            parts.path or "/",
            urlencode(clean_query),
            "",
        )
    )


def _host_is_public(hostname):
    """SSRF guard: ensure hostname resolves only to public unicast IP addresses."""
    if not hostname:
        return False
    low = hostname.lower().strip("[]")
    if low in ("localhost", "localhost.localdomain") or low.endswith(
        (".local", ".internal")
    ):
        return False
    try:
        infos = socket.getaddrinfo(low, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        ip_str = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return False
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return False
    return True


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def unwrap_tracking_url(url, *, timeout=6, max_hops=5):
    """
    Safely resolve newsletter click-tracker redirects (e.g. substack.com/redirect/...)
    to their clean canonical public article URL without leaking subscriber JWTs.

    Returns "" if a tracking URL contains subscriber-identifying tokens and fails to
    resolve to a clean public destination.
    """
    raw = (url or "").strip()
    if not raw.startswith(("http://", "https://")):
        return ""
    decoded_v2 = _decode_substack_redirect_v2(raw)
    if decoded_v2:
        raw = decoded_v2
    if not is_tracking_redirect_url(raw):
        cleaned = clean_public_url(raw)
        return "" if is_junk_newsletter_url(cleaned) else cleaned

    opener = build_opener(_NoRedirectHandler())
    current = raw
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (compatible; RohansWeblogDigest/1.0; +https://rohansweblog.com)"
        ),
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    }

    for _ in range(max_hops):
        parts = urlsplit(current)
        if parts.scheme not in ("http", "https") or not _host_is_public(parts.hostname):
            return ""
        location = ""
        for method in ("HEAD", "GET"):
            req = Request(current, headers=headers, method=method)
            try:
                with opener.open(req, timeout=timeout) as resp:
                    location = resp.headers.get("Location", "")
                    break
            except HTTPError as exc:
                if exc.code in (301, 302, 303, 307, 308):
                    location = exc.headers.get("Location", "")
                    break
                if method == "HEAD" and exc.code in (400, 403, 405, 501):
                    continue
                location = ""
                break
            except (URLError, TimeoutError, OSError):
                location = ""
                break
        if not location:
            break
        next_url = urljoin(current, location.strip())
        if next_url == current:
            break
        current = next_url
        if not is_tracking_redirect_url(current):
            break

    if is_tracking_redirect_url(current):
        # Never leak subscriber-identifying redirect wrappers (like substack.com/redirect?j=...)
        return ""
    cleaned = clean_public_url(current)
    return "" if is_junk_newsletter_url(cleaned) else cleaned


class IntakeError(ValueError):
    """Raised for invalid submissions; message is safe to return to the caller."""


# --- tokens ---------------------------------------------------------------


def hash_key(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def create_agent_token(name):
    """Create a token and return (AgentToken, plaintext_key). Key is shown once."""
    key = "wlg_" + secrets.token_urlsafe(32)
    token = AgentToken.objects.create(name=name, prefix=key[:8], key_hash=hash_key(key))
    return token, key


def authenticate_token(key):
    """Return the active AgentToken for a plaintext key, or None."""
    if not key:
        return None
    token = AgentToken.objects.filter(key_hash=hash_key(key), is_active=True).first()
    if token:
        AgentToken.objects.filter(pk=token.pk).update(last_used_at=timezone.now())
    return token


# --- checks ---------------------------------------------------------------


def clean_body(text):
    """Strip Gmail redirect wrappers, private links and email addresses."""
    cleaned = GMAIL_REDIRECT_RE.sub(_unwrap_gmail_redirect, text or "")
    for pattern in PRIVATE_URL_RES:
        cleaned = pattern.sub("", cleaned)
    return EMAIL_RE.sub("", cleaned).strip()


def _reject_disallowed_html(text, field_name):
    match = DISALLOWED_HTML_RE.search(text or "")
    if match:
        raise IntakeError(
            f"'{field_name}' must not contain raw HTML/inline styles "
            f"(found '{match.group(0).strip()}'); submit plain text or structured 'sections'"
        )


def validate_markdown_body(body):
    """Enforce clean editorial Markdown (no raw layout HTML or duplicate H1)."""
    _reject_disallowed_html(body, "body")
    if MARKDOWN_H1_RE.search(body or ""):
        raise IntakeError(
            "'body' must not contain '# H1' headings (the page renders 'title' as H1; use '##' for sections)"
        )


def _strip_md_control(text):
    return str(text or "").strip().replace("\r\n", "\n")


def _strip_plain_emphasis(text):
    """Strip accidental Markdown emphasis wrappers (*...* or _..._) from plain-text metadata fields."""
    s = _strip_md_control(text)
    if len(s) >= 2 and (
        (s.startswith("*") and s.endswith("*") and not s.startswith("**"))
        or (s.startswith("_") and s.endswith("_") and not s.startswith("__"))
    ):
        s = s[1:-1].strip()
    return s


_EMOJI_RE = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0000fe00-\U0000fe0f\U0000200d]+",
    flags=re.UNICODE,
)


def _strip_emojis(text):
    return re.sub(r"\s{2,}", " ", _EMOJI_RE.sub("", text or "")).strip()


_SECTION_THEME_MAP = {
    "ai": "ai",
    "artificial intelligence": "ai",
    "finance": "finance",
    "markets": "finance",
    "economics": "finance",
    "politics": "politics",
    "policy": "politics",
    "self-help": "self-help",
    "self help": "self-help",
    "self_help": "self-help",
    "personal growth": "self-help",
    "craft": "self-help",
    "science": "science",
    "science note": "science",
    "health": "science",
    "agents & workflows": "ai",
    "models & inference": "science",
    "evals, data & infra": "finance",
    "developer tools & systems": "self-help",
    "agents & mcp": "ai",
    "inference & model systems": "science",
    "evals, retrieval & data": "finance",
    "ai engineering infrastructure": "self-help",
}


def _section_theme_key(heading):
    low = (heading or "").strip().lower()
    if low in _SECTION_THEME_MAP:
        return _SECTION_THEME_MAP[low]
    for k, v in _SECTION_THEME_MAP.items():
        if k in low:
            return v
    return "default"


def _normalize_chart(chart, field_prefix):
    if not isinstance(chart, dict):
        return None
    raw_bars = chart.get("bars")
    if not isinstance(raw_bars, list) or len(raw_bars) < 2:
        return None
    title = _strip_md_control(chart.get("title", ""))
    subtitle = _strip_md_control(chart.get("subtitle", ""))
    source = _strip_md_control(chart.get("source", ""))
    if not title:
        return None
    _reject_disallowed_html(f"{title} {subtitle} {source}", f"{field_prefix}.chart")

    cleaned_bars = []
    max_val = 0.0
    for b_idx, bar in enumerate(raw_bars[:6]):
        if not isinstance(bar, dict):
            continue
        label = _strip_md_control(bar.get("label", ""))
        display = _strip_md_control(bar.get("display", ""))
        try:
            value = float(bar.get("value"))
        except (TypeError, ValueError):
            continue
        if not label or not math.isfinite(value) or value < 0:
            continue
        _reject_disallowed_html(
            f"{label} {display}", f"{field_prefix}.chart.bars[{b_idx}]"
        )
        max_val = max(max_val, value)
        cleaned_bars.append(
            {
                "label": label,
                "value": value,
                "display": display or f"{value:g}",
                "highlight": bool(bar.get("highlight")),
            }
        )
    if len(cleaned_bars) < 2 or max_val <= 0:
        return None
    for b in cleaned_bars:
        b["pct"] = round(max(4.0, min(100.0, (b["value"] / max_val) * 100.0)), 1)
    return {
        "title": title,
        "subtitle": subtitle,
        "source": source,
        "bars": cleaned_bars,
    }


def _normalize_sources(raw_sources, field_prefix):
    if not isinstance(raw_sources, list):
        return []
    out = []
    seen = set()
    for idx, src in enumerate(raw_sources[:6]):
        if not isinstance(src, dict):
            continue
        name = _strip_md_control(src.get("name", ""))
        if not name:
            continue
        _reject_disallowed_html(name, f"{field_prefix}.sources[{idx}].name")
        url = _strip_md_control(src.get("url", ""))
        if url:
            if not re.match(r"^https?://", url, re.IGNORECASE):
                url = ""
            elif is_tracking_redirect_url(url) or is_junk_newsletter_url(url):
                url = ""
            else:
                url = clean_public_url(url)
        key = (name.lower(), url)
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "url": url})
    return out


_VALID_LICENSE_CLASSES = {
    "permissive",
    "weak_copyleft",
    "strong_copyleft",
    "custom",
    "unknown",
}


def _normalize_repo_meta(raw_meta, field_prefix):
    """Validate and preserve optional GitHub Weekly `repo_meta` practitioner metadata."""
    if not isinstance(raw_meta, dict) or not raw_meta:
        return None

    def _clean_str(key, max_len=360):
        val = _strip_md_control(raw_meta.get(key, ""))
        if not val:
            return ""
        _reject_disallowed_html(val, f"{field_prefix}.repo_meta.{key}")
        return val[:max_len]

    def _clean_int(key, default=0):
        val = raw_meta.get(key, default)
        if isinstance(val, bool):
            return default
        try:
            n = int(val)
        except (TypeError, ValueError):
            return default
        return max(0, n)

    def _clean_float(key, default=0.0):
        val = raw_meta.get(key, default)
        if isinstance(val, bool):
            return default
        try:
            num = float(val)
        except (TypeError, ValueError):
            return default
        if not math.isfinite(num) or num < 0:
            return default
        return round(num, 1)

    lic_class = _clean_str("license_class", 32).lower()
    if lic_class not in _VALID_LICENSE_CLASSES:
        lic_class = "unknown"

    evidence_pills = []
    if isinstance(raw_meta.get("evidence_pills"), list):
        for idx, pill in enumerate(raw_meta["evidence_pills"][:5]):
            pt = _strip_md_control(pill)
            if pt:
                _reject_disallowed_html(
                    pt, f"{field_prefix}.repo_meta.evidence_pills[{idx}]"
                )
                evidence_pills.append(pt[:60])

    quick_try = []
    if isinstance(raw_meta.get("quick_try"), list):
        for idx, cmd in enumerate(raw_meta["quick_try"][:2]):
            ct = _strip_md_control(cmd).replace("\n", " ").strip()
            if ct:
                _reject_disallowed_html(
                    ct, f"{field_prefix}.repo_meta.quick_try[{idx}]"
                )
                quick_try.append(ct[:200])

    discussions = []
    if isinstance(raw_meta.get("discussions"), list):
        for idx, disc in enumerate(raw_meta["discussions"][:2]):
            if not isinstance(disc, dict):
                continue
            d_source = _strip_md_control(disc.get("source", ""))[:40]
            d_title = _strip_md_control(disc.get("title", ""))[:180]
            d_date = _strip_md_control(disc.get("date", ""))[:20]
            d_url = _strip_md_control(disc.get("url", ""))
            _reject_disallowed_html(
                f"{d_source} {d_title} {d_date}",
                f"{field_prefix}.repo_meta.discussions[{idx}]",
            )
            if d_url:
                if (
                    not re.match(r"^https?://", d_url, re.IGNORECASE)
                    or is_tracking_redirect_url(d_url)
                    or is_junk_newsletter_url(d_url)
                ):
                    d_url = ""
                else:
                    d_url = clean_public_url(d_url)
            if not d_source or not d_url:
                continue
            try:
                pts = max(0, int(disc.get("points") or 0))
            except (TypeError, ValueError):
                pts = 0
            try:
                cmts = max(0, int(disc.get("comments") or 0))
            except (TypeError, ValueError):
                cmts = 0
            discussions.append(
                {
                    "source": d_source,
                    "title": d_title,
                    "url": d_url,
                    "date": d_date,
                    "points": pts,
                    "comments": cmts,
                    "in_window": bool(disc.get("in_window")),
                }
            )

    hs_url = _clean_str("hackerstack_url", 240)
    if hs_url and not hs_url.startswith("/hackerstack/"):
        hs_url = ""

    return {
        "full_name": _clean_str("full_name", 160),
        "stars": _clean_int("stars"),
        "forks": _clean_int("forks"),
        "avg_stars_per_day": _clean_float("avg_stars_per_day"),
        "age_days": _clean_int("age_days"),
        "language": _clean_str("language", 60),
        "license_spdx": _clean_str("license_spdx", 60),
        "license_class": lic_class,
        "license_label": _clean_str("license_label", 90),
        "release_tag": _clean_str("release_tag", 80),
        "release_date": _clean_str("release_date", 20),
        "pushed_date": _clean_str("pushed_date", 20),
        "discovery_reason": _clean_str("discovery_reason", 40),
        "is_watchlist": bool(raw_meta.get("is_watchlist")),
        "substance_kind": _clean_str("substance_kind", 32),
        "evidence_pills": evidence_pills,
        "requirements": _clean_str("requirements", 240),
        "what_changed": _clean_str("what_changed", 360),
        "stack_fit": _clean_str("stack_fit", 240),
        "adopt_when": _clean_str("adopt_when", 360),
        "skip_caveat": _clean_str("skip_caveat", 360),
        "incumbent_comparison": _clean_str("incumbent_comparison", 360),
        "quick_try": quick_try,
        "discussions": discussions,
        "hackerstack_url": hs_url,
    }


def normalize_structured_payload(
    sections,
    *,
    edition_headline="",
    edition_number=None,
    lede="",
    tickers=None,
    ticker_label="",
    top_stories=None,
    through_line="",
    also_in_inbox=None,
    also_eyebrow="",
    also_heading="",
    also_cta="",
    meta=None,
):
    """Validate and normalize a structured Morning Digest payload for both Markdown & magazine rendering."""
    if not isinstance(sections, list) or not sections:
        raise IntakeError("'sections' must be a non-empty list")

    headline_text = _strip_md_control(edition_headline)
    if headline_text:
        _reject_disallowed_html(headline_text, "edition_headline")

    lede_text = _strip_md_control(lede)
    if lede_text:
        _reject_disallowed_html(lede_text, "lede")

    ticker_lbl = _strip_md_control(ticker_label)
    if ticker_lbl:
        _reject_disallowed_html(ticker_lbl, "ticker_label")

    norm_tickers = []
    if tickers:
        if not isinstance(tickers, list):
            raise IntakeError("'tickers' must be a list")
        for idx, tick in enumerate(tickers[:20]):
            if (
                not isinstance(tick, dict)
                or not tick.get("name")
                or not tick.get("value")
            ):
                raise IntakeError(f"tickers[{idx}] requires 'name' and 'value'")
            name = _strip_md_control(tick["name"])
            val = _strip_md_control(tick["value"])
            chg = _strip_md_control(tick.get("change", ""))
            _reject_disallowed_html(f"{name} {val} {chg}", f"tickers[{idx}]")
            direction = ""
            if chg.startswith("+"):
                direction = "up"
            elif chg.startswith(("-", "\u2212")):
                direction = "down"
            norm_tickers.append(
                {"name": name, "value": val, "change": chg, "direction": direction}
            )

    norm_sections = []
    story_lookup = {}
    all_items_flat = []
    used_anchors = set()

    for s_idx, section in enumerate(sections):
        if not isinstance(section, dict) or not section.get("heading"):
            raise IntakeError(f"sections[{s_idx}] requires 'heading'")
        heading = _strip_plain_emphasis(section["heading"]).lstrip("#").strip()
        _reject_disallowed_html(heading, f"sections[{s_idx}].heading")
        sec_dek = _strip_plain_emphasis(
            section.get("dek") or section.get("section_dek", "")
        )
        if sec_dek:
            _reject_disallowed_html(sec_dek, f"sections[{s_idx}].dek")
        sec_items = section.get("items")
        if not isinstance(sec_items, list) or not sec_items:
            raise IntakeError(f"sections[{s_idx}].items must be a non-empty list")

        sec_slug = slugify(heading) or f"section-{s_idx + 1}"
        theme = _section_theme_key(heading)
        norm_items = []

        for i_idx, item in enumerate(sec_items):
            prefix = f"sections[{s_idx}].items[{i_idx}]"
            if not isinstance(item, dict) or not item.get("title"):
                raise IntakeError(f"{prefix} requires 'title'")
            title = _strip_md_control(item["title"])
            _reject_disallowed_html(title, f"{prefix}.title")

            url = _strip_md_control(item.get("url", ""))
            if url and not re.match(r"^https?://", url, re.IGNORECASE):
                raise IntakeError(f"{prefix}.url must be http(s)")
            if url and (is_tracking_redirect_url(url) or is_junk_newsletter_url(url)):
                url = ""
            elif url:
                url = clean_public_url(url)

            raw_paras = item.get("paragraphs")
            paragraphs = []
            if isinstance(raw_paras, list):
                for p_idx, p in enumerate(raw_paras):
                    pt = _strip_md_control(p)
                    if pt:
                        _reject_disallowed_html(pt, f"{prefix}.paragraphs[{p_idx}]")
                        paragraphs.append(pt)
            summary = _strip_md_control(item.get("summary", ""))
            if summary:
                _reject_disallowed_html(summary, f"{prefix}.summary")
                if not paragraphs:
                    paragraphs = [
                        p.strip() for p in re.split(r"\n{2,}", summary) if p.strip()
                    ]
            if not paragraphs:
                raise IntakeError(f"{prefix} requires 'summary' or 'paragraphs'")
            if not summary:
                summary = "\n\n".join(paragraphs)

            kicker = _strip_plain_emphasis(item.get("kicker", ""))
            if kicker:
                _reject_disallowed_html(kicker, f"{prefix}.kicker")

            dek = _strip_plain_emphasis(item.get("dek", ""))
            if dek:
                _reject_disallowed_html(dek, f"{prefix}.dek")

            depth = _strip_md_control(item.get("depth", "")).lower()
            if depth not in ("feature", "brief"):
                depth = (
                    "feature"
                    if (dek or len(paragraphs) > 1 or item.get("deep_dive"))
                    else "brief"
                )

            why = _strip_md_control(item.get("why_it_matters", ""))
            if why:
                _reject_disallowed_html(why, f"{prefix}.why_it_matters")

            deep = _strip_md_control(item.get("deep_dive", ""))
            if deep:
                _reject_disallowed_html(deep, f"{prefix}.deep_dive")
            deep_paragraphs = [
                p.strip() for p in re.split(r"\n{2,}", deep) if p.strip()
            ]

            pull_quote = None
            raw_pq = item.get("pull_quote")
            if isinstance(raw_pq, dict):
                pq_text = _strip_md_control(raw_pq.get("text", "")).strip(
                    '"\u201c\u201d'
                )
                pq_attr = _strip_md_control(raw_pq.get("attribution", ""))
                if pq_text:
                    _reject_disallowed_html(
                        f"{pq_text} {pq_attr}", f"{prefix}.pull_quote"
                    )
                    pull_quote = {"text": pq_text, "attribution": pq_attr}

            sources = _normalize_sources(item.get("sources"), prefix)
            if not url and sources:
                url = next((s["url"] for s in sources if s.get("url")), "")

            chart = _normalize_chart(item.get("chart"), prefix)
            repo_meta = _normalize_repo_meta(item.get("repo_meta"), prefix)

            base_anchor = (
                slugify(f"{sec_slug}-{title[:48]}") or f"story-{s_idx}-{i_idx}"
            )
            anchor = base_anchor
            n = 2
            while anchor in used_anchors:
                anchor = f"{base_anchor}-{n}"
                n += 1
            used_anchors.add(anchor)

            entry = {
                "anchor": anchor,
                "kicker": kicker,
                "depth": depth,
                "is_lead": bool(item.get("is_lead")),
                "title": title,
                "dek": dek,
                "url": url,
                "summary": summary,
                "paragraphs": paragraphs,
                "pull_quote": pull_quote,
                "why_it_matters": why,
                "deep_dive": deep,
                "deep_paragraphs": deep_paragraphs,
                "sources": sources,
                "chart": chart,
                "section_heading": heading,
                "section_theme": theme,
            }
            if repo_meta is not None:
                entry["repo_meta"] = repo_meta
            norm_items.append(entry)
            story_lookup[title.lower()] = entry
            all_items_flat.append(entry)

        norm_sections.append(
            {
                "number": f"{s_idx + 1:02d}",
                "slug": sec_slug,
                "heading": heading,
                "dek": sec_dek,
                "theme": theme,
                "items": norm_items,
            }
        )

    # Normalize top_stories jump cards (or auto-derive top 3 across distinct sections)
    norm_top = []
    if isinstance(top_stories, list):
        for idx, card in enumerate(top_stories[:3]):
            if not isinstance(card, dict) or not card.get("title"):
                continue
            ctitle = _strip_md_control(card["title"])
            cblurb = _strip_md_control(card.get("blurb", ""))
            csec = _strip_md_control(card.get("section", ""))
            _reject_disallowed_html(f"{ctitle} {cblurb} {csec}", f"top_stories[{idx}]")
            matched = story_lookup.get(ctitle.lower())
            if not matched:
                # Best fuzzy fallback by section or substring
                for candidate in all_items_flat:
                    if (
                        ctitle.lower() in candidate["title"].lower()
                        or candidate["title"].lower() in ctitle.lower()
                    ):
                        matched = candidate
                        break
            if not matched and csec:
                for candidate in all_items_flat:
                    if candidate["section_heading"].lower() == csec.lower():
                        matched = candidate
                        break
            norm_top.append(
                {
                    "section": csec or (matched["section_heading"] if matched else ""),
                    "theme": (
                        matched["section_theme"]
                        if matched
                        else _section_theme_key(csec)
                    ),
                    "title": ctitle,
                    "blurb": cblurb,
                    "anchor": matched["anchor"] if matched else "",
                }
            )

    if not norm_top and len(all_items_flat) >= 3:
        seen_secs = set()
        picks = []
        for entry in all_items_flat:
            if entry["section_heading"] not in seen_secs:
                picks.append(entry)
                seen_secs.add(entry["section_heading"])
            if len(picks) == 3:
                break
        if len(picks) < 3:
            for entry in all_items_flat:
                if entry not in picks:
                    picks.append(entry)
                if len(picks) == 3:
                    break
        for entry in picks:
            blurb = entry["dek"] or (entry["paragraphs"][0].split(". ")[0] + ".")
            norm_top.append(
                {
                    "section": entry["section_heading"],
                    "theme": entry["section_theme"],
                    "title": entry["title"],
                    "blurb": blurb[:160],
                    "anchor": entry["anchor"],
                }
            )

    tl_text = _strip_md_control(through_line)
    if tl_text:
        _reject_disallowed_html(tl_text, "through_line")

    also_eyebrow_text = _strip_md_control(also_eyebrow)
    if also_eyebrow_text:
        _reject_disallowed_html(also_eyebrow_text, "also_eyebrow")

    also_heading_text = _strip_md_control(also_heading)
    if also_heading_text:
        _reject_disallowed_html(also_heading_text, "also_heading")

    also_cta_text = _strip_md_control(also_cta)
    if also_cta_text:
        _reject_disallowed_html(also_cta_text, "also_cta")

    norm_meta = dict(meta) if isinstance(meta, dict) else {}
    if "triaged_label" in norm_meta:
        triaged_lbl = _strip_md_control(norm_meta.get("triaged_label", ""))
        if triaged_lbl:
            _reject_disallowed_html(triaged_lbl, "meta.triaged_label")
            norm_meta["triaged_label"] = triaged_lbl
        else:
            norm_meta.pop("triaged_label", None)

    norm_inbox = []
    if isinstance(also_in_inbox, list):
        for idx, row in enumerate(also_in_inbox[:12]):
            if not isinstance(row, dict) or not row.get("title"):
                continue
            sender = _strip_emojis(_strip_md_control(row.get("sender", "")))
            ititle = _strip_emojis(_strip_md_control(row["title"]))
            iurl = _strip_md_control(row.get("url", ""))
            _reject_disallowed_html(f"{sender} {ititle}", f"also_in_inbox[{idx}]")
            if iurl and (
                not re.match(r"^https?://", iurl, re.IGNORECASE)
                or is_tracking_redirect_url(iurl)
                or is_junk_newsletter_url(iurl)
            ):
                iurl = ""
            elif iurl:
                iurl = clean_public_url(iurl)
            norm_inbox.append({"sender": sender, "title": ititle, "url": iurl})

    result = {
        "schema_version": 2,
        "edition_headline": headline_text,
        "edition_number": edition_number,
        "lede": lede_text,
        "ticker_label": ticker_lbl,
        "tickers": norm_tickers,
        "top_stories": norm_top,
        "sections": norm_sections,
        "through_line": tl_text,
        "also_in_inbox": norm_inbox,
        "meta": norm_meta,
    }
    if also_eyebrow_text:
        result["also_eyebrow"] = also_eyebrow_text
    if also_heading_text:
        result["also_heading"] = also_heading_text
    if also_cta_text:
        result["also_cta"] = also_cta_text
    return result


def structured_payload_to_markdown(payload):
    """Deterministically compile a normalized structured payload into canonical Markdown."""
    parts = []
    if payload.get("edition_headline"):
        parts.append(f"**{payload['edition_headline']}**")
        parts.append("")
    if payload.get("lede"):
        parts.append(payload["lede"])
        parts.append("")

    tickers = payload.get("tickers") or []
    if tickers:
        label = payload.get("ticker_label") or "Markets"
        cells = [
            f"**{t['name']}** {t['value']}"
            + (f" ({t['change']})" if t.get("change") else "")
            for t in tickers
        ]
        parts.append(f"**Ticker ({label}):** " + " · ".join(cells))
        parts.append("")

    for s_idx, section in enumerate(payload.get("sections") or []):
        if s_idx > 0:
            parts.append("---")
            parts.append("")
        parts.append(f"## {section['heading']}")
        parts.append("")
        if section.get("dek"):
            parts.append(f"*{section['dek']}*")
            parts.append("")

        for item in section.get("items") or []:
            title = item["title"]
            url = item.get("url") or ""
            parts.append(f"### [{title}]({url})" if url else f"### {title}")
            parts.append("")
            rm = item.get("repo_meta")
            if isinstance(rm, dict) and rm:
                pill_bits = []
                if rm.get("stars"):
                    pill_bits.append(f"{rm['stars']:,} stars")
                if rm.get("language"):
                    pill_bits.append(rm["language"])
                if rm.get("license_label"):
                    pill_bits.append(f"License: {rm['license_label']}")
                if rm.get("release_tag"):
                    rel_bit = rm["release_tag"]
                    if rm.get("release_date"):
                        rel_bit = f"{rel_bit} ({rm['release_date']})"
                    pill_bits.append(f"Release: {rel_bit}")
                elif rm.get("pushed_date"):
                    pill_bits.append(f"Pushed: {rm['pushed_date']}")
                if pill_bits:
                    parts.append("`" + " · ".join(pill_bits) + "`")
                    parts.append("")
                decision_lines = []
                if rm.get("what_changed"):
                    decision_lines.append(f"- **What changed:** {rm['what_changed']}")
                if rm.get("stack_fit"):
                    decision_lines.append(f"- **Stack fit:** {rm['stack_fit']}")
                if rm.get("adopt_when"):
                    decision_lines.append(f"- **Adopt when:** {rm['adopt_when']}")
                if rm.get("skip_caveat"):
                    decision_lines.append(f"- **Skip / caveat:** {rm['skip_caveat']}")
                if rm.get("incumbent_comparison"):
                    decision_lines.append(
                        f"- **Vs. incumbents:** {rm['incumbent_comparison']}"
                    )
                if decision_lines:
                    parts.extend(decision_lines)
                    parts.append("")
                if rm.get("quick_try"):
                    parts.append("```bash")
                    for cmd in rm["quick_try"]:
                        parts.append(cmd)
                    parts.append("```")
                    parts.append("")
                if rm.get("discussions"):
                    disc_bits = [
                        f"[{d['source']} ({d['date']}, {d['points']} pts, {d['comments']} comments)]({d['url']})"
                        for d in rm["discussions"]
                        if d.get("url")
                    ]
                    if disc_bits:
                        parts.append(
                            "*Community discussions: " + " · ".join(disc_bits) + "*"
                        )
                        parts.append("")
            if item.get("dek"):
                parts.append(f"*{item['dek']}*")
                parts.append("")
            for para in item.get("paragraphs") or []:
                parts.append(para)
                parts.append("")
            pq = item.get("pull_quote")
            if pq and pq.get("text"):
                cite = f" — {pq['attribution']}" if pq.get("attribution") else ""
                parts.append(f'> "{pq["text"]}"{cite}')
                parts.append("")
            if item.get("why_it_matters"):
                parts.append(f"> **Why it matters:** {item['why_it_matters']}")
                parts.append("")
            if item.get("sources"):
                src_bits = [
                    f"[{s['name']}]({s['url']})" if s.get("url") else s["name"]
                    for s in item["sources"]
                ]
                parts.append("*Source: " + " · ".join(src_bits) + "*")
                parts.append("")
            if item.get("deep_dive"):
                parts.append("<details>")
                parts.append("<summary>Go deeper</summary>")
                parts.append("")
                parts.append(item["deep_dive"])
                parts.append("</details>")
                parts.append("")

    if payload.get("also_in_inbox"):
        also_heading = payload.get("also_heading") or "Also in this morning's inbox"
        parts.append("---")
        parts.append("")
        parts.append(f"## {also_heading}")
        parts.append("")
        for row in payload["also_in_inbox"]:
            label = f"**{row['sender']}** — " if row.get("sender") else ""
            if row.get("url"):
                parts.append(f"- {label}[{row['title']}]({row['url']})")
            else:
                parts.append(f"- {label}{row['title']}")
        parts.append("")

    if payload.get("through_line"):
        parts.append("---")
        parts.append("")
        parts.append("## The through-line")
        parts.append("")
        parts.append(payload["through_line"])
        parts.append("")

    return "\n".join(parts).strip()


def sections_to_markdown(
    sections,
    *,
    lede="",
    tickers=None,
    edition_headline="",
    ticker_label="",
    through_line="",
    also_in_inbox=None,
    also_eyebrow="",
    also_heading="",
    also_cta="",
):
    """Deterministically compile structured sections/tickers/lede into canonical Markdown."""
    normalized = normalize_structured_payload(
        sections,
        edition_headline=edition_headline,
        lede=lede,
        tickers=tickers,
        ticker_label=ticker_label,
        through_line=through_line,
        also_in_inbox=also_in_inbox,
        also_eyebrow=also_eyebrow,
        also_heading=also_heading,
        also_cta=also_cta,
    )
    return structured_payload_to_markdown(normalized)


def items_to_markdown(items):
    """Turn [{title, url, summary}] into a markdown list."""
    lines = []
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict) or not item.get("title"):
            raise IntakeError(f"items[{i - 1}] needs a 'title'")
        title = str(item["title"]).strip()
        url = str(item.get("url") or "").strip()
        if url and not re.match(r"^https?://", url, re.IGNORECASE):
            raise IntakeError(f"items[{i - 1}].url must be http(s)")
        heading = f"[{title}]({url})" if url else title
        lines.append(f"{i}. **{heading}**")
        summary = str(item.get("summary") or "").strip()
        if summary:
            lines.append(f"   {summary}")
        lines.append("")
    return "\n".join(lines)


def _parse_date(value):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        raise IntakeError("'date' must be YYYY-MM-DD")


# --- pipeline -------------------------------------------------------------


@transaction.atomic
def submit_digest(
    *,
    series=DEFAULT_SERIES_SLUG,
    title,
    digest_date,
    body="",
    items=None,
    sections=None,
    edition_headline="",
    edition_number=None,
    lede="",
    tickers=None,
    ticker_label="",
    top_stories=None,
    through_line="",
    also_in_inbox=None,
    also_eyebrow="",
    also_heading="",
    also_cta="",
    meta=None,
    external_id="",
    tags=None,
    source_url="",
    source="api",
    agent=None,
    strict=False,
):
    """
    Validate, clean and upsert a Digest. Returns (digest, created).

    Resubmitting the same (series, external_id) updates the existing item and
    never silently re-publishes something that was a draft.
    """
    if isinstance(series, str):
        series_slug = series.strip() or DEFAULT_SERIES_SLUG
        series_obj = Series.objects.filter(slug=series_slug, is_active=True).first()
        if not series_obj:
            raise IntakeError(f"unknown or inactive series '{series_slug}'")
    else:
        series_obj = series

    title = (title or "").strip()
    if not title:
        raise IntakeError("'title' is required")
    if len(title) > MAX_TITLE_CHARS:
        raise IntakeError(f"'title' exceeds {MAX_TITLE_CHARS} characters")

    parsed_date = _parse_date(digest_date)

    structured_payload = {}
    if sections is not None:
        structured_payload = normalize_structured_payload(
            sections,
            edition_headline=edition_headline,
            edition_number=edition_number,
            lede=lede,
            tickers=tickers,
            ticker_label=ticker_label,
            top_stories=top_stories,
            through_line=through_line,
            also_in_inbox=also_in_inbox,
            also_eyebrow=also_eyebrow,
            also_heading=also_heading,
            also_cta=also_cta,
            meta=meta,
        )
        body = structured_payload_to_markdown(structured_payload)
    else:
        if strict and body:
            validate_markdown_body(body)
        if items:
            if not isinstance(items, list):
                raise IntakeError("'items' must be a list")
            body = (body + "\n\n" if body else "") + items_to_markdown(items)
    if not (body or "").strip():
        raise IntakeError("provide 'sections', 'body', or 'items'")
    if len(body) > MAX_BODY_CHARS:
        raise IntakeError(f"content exceeds {MAX_BODY_CHARS} characters")

    if source_url and not re.match(r"^https?://", source_url, re.IGNORECASE):
        raise IntakeError("'source_url' must be http(s)")

    tag_list = [t.strip() for t in (tags or []) if str(t).strip()][:MAX_TAGS]
    external_id = (external_id or parsed_date.isoformat())[:255]
    body = clean_body(body)
    title = clean_body(title)[:MAX_TITLE_CHARS]

    digest = Digest.objects.filter(series=series_obj, external_id=external_id).first()
    created = digest is None
    if created:
        digest = Digest(series=series_obj, external_id=external_id)
    digest.title = title
    digest.digest_date = parsed_date
    digest.body_md = body
    digest.payload_json = structured_payload
    digest.source_url = source_url
    digest.source = source
    digest.agent = agent
    digest.save()

    resolved_tags = []
    seen_tag_slugs = set()
    for n in [series_obj.slug, *tag_list]:
        clean_name = str(n).strip()[:50]
        tag_slug = slugify(clean_name)[:50]
        if not tag_slug or tag_slug in seen_tag_slugs:
            continue
        seen_tag_slugs.add(tag_slug)
        tag_obj = (
            Tag.objects.filter(slug=tag_slug).first()
            or Tag.objects.filter(name__iexact=clean_name).first()
        )
        if tag_obj is None:
            tag_obj, _ = Tag.objects.get_or_create(
                slug=tag_slug, defaults={"name": clean_name}
            )
        resolved_tags.append(tag_obj)
    digest.tags.set(resolved_tags)

    if series_obj.auto_publish and (
        created or digest.status == Digest.STATUS_PUBLISHED
    ):
        publish_digest(digest)
    elif digest.status == Digest.STATUS_PUBLISHED:
        mirror_digest_to_feed(digest)  # keep the feed card in sync with edits
    return digest, created


def _excerpt(md, limit=300):
    text = re.sub(r"[#*_`>\[\]]|\(https?://[^)]*\)", "", md)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def mirror_digest_to_feed(digest):
    """Create or update the Feed card for a published digest."""
    if digest.status != Digest.STATUS_PUBLISHED:
        return None
    url = reverse(
        "blog:digest_detail",
        kwargs={"series_slug": digest.series.slug, "slug": digest.slug},
    )
    payload = digest.payload_json if isinstance(digest.payload_json, dict) else {}
    headline = (payload.get("edition_headline") or "").strip()
    lede = (payload.get("lede") or "").strip()
    if headline and lede:
        excerpt = f"**{headline}** — {lede}"
    elif lede:
        excerpt = lede
    else:
        excerpt = _excerpt(digest.body_md)
    body = f"{excerpt}\n\n[Read the full digest →]({url})"
    title = f"{digest.series.name}: {digest.title}"[:200]
    item = digest.mirrored_feed_item
    if item:
        item.title, item.url, item.body, item.content_type = title, url, body, "link"
        item.save()
    else:
        item = FeedItem.objects.create(
            content_type="link", title=title, url=url, body=body
        )
        digest.mirrored_feed_item = item
        digest.save(update_fields=["mirrored_feed_item", "updated_date"])
    item.tags.set(digest.tags.all())
    return item


def publish_digest(digest):
    """Mark a digest published and put a card on the Feed."""
    if digest.status != Digest.STATUS_PUBLISHED or not digest.published_at:
        digest.status = Digest.STATUS_PUBLISHED
        digest.published_at = digest.published_at or timezone.now()
        digest.save(update_fields=["status", "published_at", "updated_date"])
    return mirror_digest_to_feed(digest)


def unpublish_digest(digest):
    """Return a digest to draft and remove its Feed card."""
    item = digest.mirrored_feed_item
    digest.status = Digest.STATUS_DRAFT
    digest.mirrored_feed_item = None
    digest.save(update_fields=["status", "mirrored_feed_item", "updated_date"])
    if item:
        item.delete()


# --- Gmail adapter --------------------------------------------------------

DIGEST_SUBJECT_RE = re.compile(r"\[Digest:\s*([a-z0-9-]+)\]\s*(.*)", re.IGNORECASE)
HEADER_LINE_RE = re.compile(r"^(date|id|url|tags):\s*(.*)$", re.IGNORECASE)


def _plain_text_body(msg):
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_type() == "text/plain":
            payload = part.get_payload(decode=True)
            if payload:
                return payload.decode(part.get_content_charset() or "utf-8", "replace")
    return ""


def parse_digest_email(msg):
    """Return submit_digest kwargs parsed from a '[Digest:slug] Title' draft."""
    subject = str(
        email.header.make_header(email.header.decode_header(msg["Subject"] or ""))
    )
    match = DIGEST_SUBJECT_RE.search(subject)
    if not match:
        return None
    body_lines = _plain_text_body(msg).replace("\r\n", "\n").split("\n")
    meta = {}
    while body_lines and (m := HEADER_LINE_RE.match(body_lines[0].strip())):
        meta[m.group(1).lower()] = m.group(2).strip()
        body_lines.pop(0)
    when = meta.get("date")
    if not when:
        parsed = email.utils.parsedate_to_datetime(msg["Date"]) if msg["Date"] else None
        when = (parsed or timezone.now()).date().isoformat()
    return {
        "series": match.group(1).lower(),
        "title": match.group(2).strip(),
        "digest_date": when,
        "body": "\n".join(body_lines).strip(),
        "external_id": meta.get("id", ""),
        "source_url": meta.get("url", ""),
        "tags": [t.strip() for t in meta.get("tags", "").split(",") if t.strip()],
    }


def sync_digests_from_gmail():
    """
    Pull '[Digest:<series>] Title' drafts from [Gmail]/Drafts only (never INBOX),
    submit them through the same pipeline, and delete drafts that were accepted.
    Rejected drafts are left in place so the problem can be inspected.
    """
    user = getattr(settings, "GMAIL_USER", "").strip()
    password = getattr(settings, "GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    if not user or not password:
        return {"submitted": 0, "rejected": 0, "checked": False}

    submitted = rejected = 0
    imap = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    try:
        imap.login(user, password)
        if imap.select('"[Gmail]/Drafts"')[0] == "OK":
            status, data = imap.search(None, '(SUBJECT "[Digest:")')
            for msg_id in (
                data[0].split() if status == "OK" and data and data[0] else []
            ):
                fetched, msg_data = imap.fetch(msg_id, "(RFC822)")
                raw = next(
                    (
                        i[1]
                        for i in msg_data or []
                        if isinstance(i, tuple) and len(i) >= 2
                    ),
                    None,
                )
                if fetched != "OK" or not raw:
                    continue
                msg = email.message_from_bytes(raw)
                sender = email.utils.parseaddr(msg.get("From", ""))[1].lower()
                if sender and sender != user.lower():
                    logger.warning("Skipping digest draft from %s", sender)
                    continue
                try:
                    kwargs = parse_digest_email(msg)
                    if not kwargs:
                        continue
                    submit_digest(source="gmail", **kwargs)
                except IntakeError as exc:
                    rejected += 1
                    logger.warning("Rejected digest draft: %s", exc)
                    continue
                submitted += 1
                imap.store(msg_id, "+FLAGS", "\\Deleted")
            imap.expunge()
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return {"submitted": submitted, "rejected": rejected, "checked": True}


# --- Gmail newsletter label reader ----------------------------------------

_STYLE_SCRIPT_RE = re.compile(
    r"<(?:style|script|head|title)[^>]*>.*?</(?:style|script|head|title)>",
    re.IGNORECASE | re.DOTALL,
)
_BLOCK_TAG_RE = re.compile(
    r"</?(?:p|div|br|li|tr|h[1-6]|blockquote|section|article|hr)[^>]*>",
    re.IGNORECASE,
)
_ANCHOR_RE = re.compile(
    r'<a\s+[^>]*href=["\'](https?://[^"\']+)["\'][^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_URL_RE = re.compile(r"https?://[^\s<>)\"']+")
_BOILERPLATE_LINE_RE = re.compile(
    r"^(?:"
    r"forwarded this email\??.*|"
    r"subscribe here for more.*|"
    r"view (?:this post )?(?:on the web|in (?:your )?browser).*|"
    r"read in app.*|"
    r"listen to this post.*|"
    r"open in app.*|"
    r"trouble viewing this email.*|"
    r"unsubscribe.*|"
    r"manage (?:your )?subscription.*|"
    r"share\s*$|like\s*$|comment\s*$|restack\s*$"
    r")$",
    re.IGNORECASE,
)


def strip_newsletter_boilerplate(text):
    """Remove repetitive Substack/email header & footer lines so classifiers see real prose."""
    lines = (text or "").splitlines()
    out = []
    for ln in lines:
        s = ln.strip()
        if s and _BOILERPLATE_LINE_RE.match(s):
            continue
        if s or (out and out[-1]):
            out.append(s)
    return "\n".join(out).strip()


def _retry_with_backoff(fn, *, max_attempts=5, base_delay=1.0, label="operation"):
    """Run fn() with exponential backoff + jitter on transient network/IMAP errors."""
    last_exc = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except (imaplib.IMAP4.error, OSError, TimeoutError) as exc:
            last_exc = exc
            if attempt >= max_attempts:
                break
            delay = base_delay * (2 ** (attempt - 1)) + random.uniform(0.1, 0.6)
            logger.warning(
                "%s failed (attempt %d/%d): %s; retrying in %.1fs",
                label,
                attempt,
                max_attempts,
                exc,
                delay,
            )
            time.sleep(delay)
    raise last_exc


def _decode_header_value(raw_val):
    if not raw_val:
        return ""
    return str(email.header.make_header(email.header.decode_header(raw_val))).strip()


def _html_body(msg):
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if payload:
                return payload.decode(part.get_content_charset() or "utf-8", "replace")
    return ""


def _html_to_clean_text(raw_html):
    """Convert newsletter HTML (e.g. Substack) into clean plain text."""
    text = _STYLE_SCRIPT_RE.sub("", raw_html or "")
    text = _ANCHOR_RE.sub(
        lambda m: f"{_ANY_TAG_RE.sub('', m.group(2)).strip()} ({m.group(1)})",
        text,
    )
    text = _BLOCK_TAG_RE.sub("\n", text)
    text = _ANY_TAG_RE.sub("", text)
    text = html_lib.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    # Collapse excessive blank lines
    out = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip()


def _sender_allowed(sender_email, allowlist):
    if not allowlist:
        return True
    addr = (sender_email or "").lower()
    domain = addr.split("@", 1)[1] if "@" in addr else ""
    for rule in allowlist:
        rule = rule.lstrip("@").lower()
        if addr == rule or domain == rule or domain.endswith(f".{rule}"):
            return True
    return False


_LIST_POST_URL_RE = re.compile(r"<(https?://[^>]+)>", re.IGNORECASE)
_PLAIN_WEB_URL_RE = re.compile(
    r"(?:view\s+(?:this\s+post\s+)?(?:on\s+the\s+web|online|in\s+(?:your\s+)?browser)|read\s+online)"
    r"[^\n]{0,40}?(https?://[^\s<>)\"']+)",
    re.IGNORECASE,
)
_CHROME_ANCHOR_RE = re.compile(
    r"^(?:"
    r"subscribe(?:\s+here|\s+now)?|sign\s*up|upgrade(?:\s+to\s+paid)?|"
    r"unsubscribe|manage\s+(?:your\s+)?subscription|preferences|"
    r"read\s+in\s+app|open\s+in\s+app|get\s+the\s+app|download\s+the\s+app|"
    r"share|like|comment|restack|forward|advertise|sponsor(?:\s+us)?|"
    r"refer\s+a\s+friend|listen\s+(?:now|to\s+this\s+post)|start\s+writing"
    r")$",
    re.IGNORECASE,
)
_WEB_VERSION_ANCHOR_RE = re.compile(
    r"^(?:view\s+(?:this\s+post\s+)?(?:on\s+the\s+web|online|in\s+(?:your\s+)?browser)|"
    r"read\s+(?:online|on\s+the\s+web|in\s+browser|full\s+story)|web\s+version)$",
    re.IGNORECASE,
)


def _extract_list_post_url(msg):
    """Extract canonical web post URL from RFC 2369 List-Post header (e.g. Substack)."""
    raw = (msg.get("List-Post") or "").strip()
    if not raw:
        return ""
    for match in _LIST_POST_URL_RE.findall(raw):
        cleaned = clean_public_url(match.strip())
        if cleaned and not is_junk_newsletter_url(cleaned):
            return cleaned
    return ""


def _extract_html_links_and_web_url(html_src, subject=""):
    """
    Parse HTML anchors to capture (web_version_url, anchor_map {url: label}).
    Skips newsletter chrome buttons and decodes Substack redirect/2 offline.
    """
    if not html_src:
        return "", {}
    norm_subj = re.sub(r"[^a-z0-9]+", " ", (subject or "").lower()).strip()
    web_url = ""
    anchors = {}
    for raw_href, inner in _ANCHOR_RE.findall(html_src):
        href = html_lib.unescape(raw_href).strip().rstrip(".,;:)]}")
        href = GMAIL_REDIRECT_RE.sub(_unwrap_gmail_redirect, href)
        decoded_v2 = _decode_substack_redirect_v2(href)
        if decoded_v2:
            href = decoded_v2
        label = _ANY_TAG_RE.sub("", inner or "")
        label = re.sub(r"\s+", " ", html_lib.unescape(label)).strip()

        if _WEB_VERSION_ANCHOR_RE.match(label):
            cand = href if is_tracking_redirect_url(href) else clean_public_url(href)
            if cand and not is_junk_newsletter_url(cand) and not web_url:
                web_url = cand
            continue

        if _CHROME_ANCHOR_RE.match(label):
            continue
        if is_junk_newsletter_url(href):
            continue

        norm_url = href if is_tracking_redirect_url(href) else clean_public_url(href)
        if not norm_url:
            continue

        # Subject-matching anchor is a strong signal for the post's own web edition
        if not web_url and norm_subj and len(norm_subj) >= 12 and label:
            norm_lbl = re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()
            if norm_lbl and (norm_lbl in norm_subj or norm_subj in norm_lbl):
                web_url = norm_url

        if norm_url not in anchors:
            anchors[norm_url] = label[:140]
        elif not anchors[norm_url] and label:
            anchors[norm_url] = label[:140]

    return web_url, anchors


def parse_newsletter_email(msg):
    """Extract clean structured content, canonical post_url, and labeled cited links from a newsletter email."""
    subject = _decode_header_value(msg.get("Subject", ""))
    sender_name, sender_email = email.utils.parseaddr(msg.get("From", ""))
    sender_name = _decode_header_value(sender_name) or sender_email
    parsed_dt = (
        email.utils.parsedate_to_datetime(msg["Date"]) if msg.get("Date") else None
    )
    when = (parsed_dt or timezone.now()).date().isoformat()

    plain = _plain_text_body(msg).strip()
    html_src = _html_body(msg)
    if len(plain) < 120 and html_src:
        plain = _html_to_clean_text(html_src)

    # 1. Determine the newsletter's OWN canonical web post URL (strict priority)
    post_url = _extract_list_post_url(msg)
    unwrapped_plain = GMAIL_REDIRECT_RE.sub(_unwrap_gmail_redirect, plain)
    if not post_url:
        m_web = _PLAIN_WEB_URL_RE.search(unwrapped_plain[:600])
        if m_web:
            cand = m_web.group(1).rstrip(".,;:)]}")
            decoded_v2 = _decode_substack_redirect_v2(cand)
            if decoded_v2:
                cand = decoded_v2
            cand = cand if is_tracking_redirect_url(cand) else clean_public_url(cand)
            if cand and not is_junk_newsletter_url(cand):
                post_url = cand

    # 2. Always parse HTML anchors so link labels and HTML-only links are preserved
    html_web_url, html_anchors = _extract_html_links_and_web_url(html_src, subject)
    if not post_url and html_web_url:
        post_url = html_web_url

    # 3. Combine HTML anchor links (preserving label & reading order) with any plain-text links
    link_anchors = {}
    cited_links = []
    seen = set()
    post_norm = post_url.rstrip("/") if post_url else ""

    def _add_link(u, label=""):
        u_clean = u.rstrip(".,;:)]}")
        decoded_v2 = _decode_substack_redirect_v2(u_clean)
        if decoded_v2:
            u_clean = decoded_v2
        if is_junk_newsletter_url(u_clean):
            return
        norm = (
            u_clean if is_tracking_redirect_url(u_clean) else clean_public_url(u_clean)
        )
        if not norm:
            return
        if post_norm and norm.rstrip("/") == post_norm:
            return
        if norm not in seen:
            seen.add(norm)
            cited_links.append(norm)
        if label and (norm not in link_anchors or not link_anchors[norm]):
            link_anchors[norm] = label[:140]

    for u, lbl in html_anchors.items():
        _add_link(u, lbl)
    for u in _URL_RE.findall(unwrapped_plain):
        _add_link(u, "")

    links = cited_links[:35]
    trimmed_anchors = {u: link_anchors[u] for u in links if link_anchors.get(u)}

    cleaned = strip_newsletter_boilerplate(clean_body(plain))
    msg_id = (msg.get("Message-ID") or "").strip() or hashlib.sha256(
        f"{sender_email}:{subject}:{when}".encode("utf-8")
    ).hexdigest()[:16]

    return {
        "id": msg_id,
        "date": when,
        "sender": sender_name,
        "sender_email": sender_email.lower(),
        "subject": clean_body(subject) or "(No subject)",
        "body": cleaned[:40_000],
        "post_url": post_url[:500],
        "links": links,
        "link_anchors": trimmed_anchors,
    }


def _extract_message_id(header_bytes):
    if not header_bytes:
        return ""
    msg = email.message_from_bytes(header_bytes)
    return (msg.get("Message-ID") or "").strip()


def fetch_newsletters_from_gmail(
    *,
    label=None,
    since_days=2,
    unseen_only=False,
    limit=25,
    mark_seen=False,
    skip_message_ids=None,
):
    """
    Read recent newsletters from a dedicated Gmail label (never raw INBOX) with
    exponential backoff + jitter. Read-only by default.

    When ``skip_message_ids`` is provided, fetches only the tiny Message-ID header
    first and skips downloading full RFC822 bodies for already-cached emails.
    """
    user = getattr(settings, "GMAIL_USER", "").strip()
    password = getattr(settings, "GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    target_label = (
        label or getattr(settings, "GMAIL_NEWSLETTER_LABEL", "Newsletters")
    ).strip()
    allowlist = getattr(settings, "GMAIL_NEWSLETTER_ALLOWED_SENDERS", [])
    skip_ids = set(skip_message_ids or ())

    if not user or not password:
        return {"checked": False, "label": target_label, "newsletters": []}

    since_str = (
        timezone.now().date() - timedelta(days=max(0, int(since_days)))
    ).strftime("%d-%b-%Y")
    criteria = f'(SINCE "{since_str}"' + (" UNSEEN)" if unseen_only else ")")

    def _run_imap_session():
        newsletters = []
        skipped_cached = 0
        imap = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=30)
        try:
            imap.login(user, password)
            quoted_label = f'"{target_label}"'
            if imap.select(quoted_label, readonly=not mark_seen)[0] != "OK":
                logger.warning("Gmail label %s not found", target_label)
                return {
                    "checked": True,
                    "label": target_label,
                    "error": f"label '{target_label}' not found",
                    "newsletters": [],
                    "skipped_cached": 0,
                }
            status, data = imap.search(None, criteria)
            msg_ids = data[0].split() if status == "OK" and data and data[0] else []
            for msg_id in reversed(msg_ids[-max(1, int(limit)) :]):
                if skip_ids:
                    h_status, h_data = imap.fetch(
                        msg_id, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])"
                    )
                    h_raw = next(
                        (
                            i[1]
                            for i in h_data or []
                            if isinstance(i, tuple) and len(i) >= 2
                        ),
                        None,
                    )
                    if h_status == "OK" and _extract_message_id(h_raw) in skip_ids:
                        skipped_cached += 1
                        continue
                fetched, msg_data = imap.fetch(msg_id, "(RFC822)")
                raw = next(
                    (
                        i[1]
                        for i in msg_data or []
                        if isinstance(i, tuple) and len(i) >= 2
                    ),
                    None,
                )
                if fetched != "OK" or not raw:
                    continue
                msg = email.message_from_bytes(raw)
                parsed = parse_newsletter_email(msg)
                if parsed["id"] in skip_ids:
                    skipped_cached += 1
                    continue
                if not _sender_allowed(parsed["sender_email"], allowlist):
                    continue
                if not parsed["body"]:
                    continue
                newsletters.append(parsed)
                if mark_seen:
                    imap.store(msg_id, "+FLAGS", "\\Seen")
        finally:
            try:
                imap.logout()
            except Exception:
                pass
        return {
            "checked": True,
            "label": target_label,
            "newsletters": newsletters,
            "skipped_cached": skipped_cached,
        }

    return _retry_with_backoff(_run_imap_session, label="Gmail IMAP newsletter fetch")
