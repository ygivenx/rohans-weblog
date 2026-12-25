import re

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from blog.digest_emails import queue_digest_emails
from blog.models import Digest, FeedItem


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


@transaction.atomic
def publish_live(digest):
    """Mark a digest published and put a card on the Feed."""
    first_time = digest.status != Digest.STATUS_PUBLISHED and not digest.published_at
    if digest.status != Digest.STATUS_PUBLISHED or not digest.published_at:
        digest.status = Digest.STATUS_PUBLISHED
        digest.published_at = digest.published_at or timezone.now()
        digest.save(update_fields=["status", "published_at", "updated_date"])
    if first_time:
        queue_digest_emails(digest)
    return mirror_digest_to_feed(digest)


@transaction.atomic
def unpublish_digest(digest):
    """Return a digest to draft and remove its Feed card."""
    item = digest.mirrored_feed_item
    digest.status = Digest.STATUS_DRAFT
    digest.mirrored_feed_item = None
    digest.save(update_fields=["status", "mirrored_feed_item", "updated_date"])
    if item:
        item.delete()
