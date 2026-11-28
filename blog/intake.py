"""
Single intake pipeline for agent-submitted content.

Every channel (HTTP API, Gmail draft, Django admin) funnels through
``submit_digest``. Agents never publish directly: items land as drafts unless
the target Series has ``auto_publish`` turned on.
"""

import email
import email.header
import email.utils
import hashlib
import html as html_lib
import imaplib
import logging
import random
import re
import secrets
import time
from datetime import date, datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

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
        r"https?://[^\s\"'<>)]*[?&](?:authuser|token|unsubscribe|session_id)=[^\s\"'<>)]*",
        re.IGNORECASE,
    ),
)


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


def sections_to_markdown(sections, *, lede="", tickers=None):
    """Deterministically compile structured sections/tickers/lede into canonical Markdown."""
    if not isinstance(sections, list) or not sections:
        raise IntakeError("'sections' must be a non-empty list")

    parts = []
    lede_text = _strip_md_control(lede)
    if lede_text:
        _reject_disallowed_html(lede_text, "lede")
        parts.append(lede_text)
        parts.append("")

    if tickers:
        if not isinstance(tickers, list):
            raise IntakeError("'tickers' must be a list")
        ticker_cells = []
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
            ticker_cells.append(f"**{name}** {val}" + (f" ({chg})" if chg else ""))
        if ticker_cells:
            parts.append(" · ".join(ticker_cells))
            parts.append("")

    for s_idx, section in enumerate(sections):
        if not isinstance(section, dict) or not section.get("heading"):
            raise IntakeError(f"sections[{s_idx}] requires 'heading'")
        heading = _strip_md_control(section["heading"]).lstrip("#").strip()
        _reject_disallowed_html(heading, f"sections[{s_idx}].heading")
        sec_items = section.get("items")
        if not isinstance(sec_items, list) or not sec_items:
            raise IntakeError(f"sections[{s_idx}].items must be a non-empty list")

        if s_idx > 0:
            parts.append("---")
            parts.append("")
        parts.append(f"## {heading}")
        parts.append("")

        for i_idx, item in enumerate(sec_items):
            if not isinstance(item, dict) or not item.get("title"):
                raise IntakeError(f"sections[{s_idx}].items[{i_idx}] requires 'title'")
            title = _strip_md_control(item["title"])
            _reject_disallowed_html(title, f"sections[{s_idx}].items[{i_idx}].title")
            url = _strip_md_control(item.get("url", ""))
            if url and not re.match(r"^https?://", url, re.IGNORECASE):
                raise IntakeError(
                    f"sections[{s_idx}].items[{i_idx}].url must be http(s)"
                )
            summary = _strip_md_control(item.get("summary", ""))
            if not summary:
                raise IntakeError(
                    f"sections[{s_idx}].items[{i_idx}] requires 'summary'"
                )
            _reject_disallowed_html(
                summary, f"sections[{s_idx}].items[{i_idx}].summary"
            )

            parts.append(f"### [{title}]({url})" if url else f"### {title}")
            parts.append("")
            parts.append(summary)
            parts.append("")

            why = _strip_md_control(item.get("why_it_matters", ""))
            if why:
                _reject_disallowed_html(
                    why, f"sections[{s_idx}].items[{i_idx}].why_it_matters"
                )
                parts.append(f"> **Why it matters:** {why}")
                parts.append("")

            deep = _strip_md_control(item.get("deep_dive", ""))
            if deep:
                _reject_disallowed_html(
                    deep, f"sections[{s_idx}].items[{i_idx}].deep_dive"
                )
                parts.append("<details>")
                parts.append("<summary>Go deeper</summary>")
                parts.append("")
                parts.append(deep)
                parts.append("</details>")
                parts.append("")

    return "\n".join(parts).strip()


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
    lede="",
    tickers=None,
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

    if sections is not None:
        body = sections_to_markdown(sections, lede=lede, tickers=tickers)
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
    digest.source_url = source_url
    digest.source = source
    digest.agent = agent
    digest.save()

    names = list(dict.fromkeys([series_obj.slug, *tag_list]))
    digest.tags.set([Tag.objects.get_or_create(name=n)[0] for n in names])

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
    body = f"{_excerpt(digest.body_md)}\n\n[Read the full digest →]({url})"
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


def parse_newsletter_email(msg):
    """Extract clean structured content from a newsletter email."""
    subject = _decode_header_value(msg.get("Subject", ""))
    sender_name, sender_email = email.utils.parseaddr(msg.get("From", ""))
    sender_name = _decode_header_value(sender_name) or sender_email
    parsed_dt = (
        email.utils.parsedate_to_datetime(msg["Date"]) if msg.get("Date") else None
    )
    when = (parsed_dt or timezone.now()).date().isoformat()

    plain = _plain_text_body(msg).strip()
    if len(plain) < 120:
        html_src = _html_body(msg)
        if html_src:
            plain = _html_to_clean_text(html_src)

    cleaned = strip_newsletter_boilerplate(clean_body(plain))
    links = list(dict.fromkeys(_URL_RE.findall(cleaned)))[:25]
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
        "links": links,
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
        imap = imaplib.IMAP4_SSL("imap.gmail.com", 993)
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
