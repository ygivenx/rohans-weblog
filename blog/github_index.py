"""Extract public project mentions from current and legacy GitHub AI Trending editions."""

import re
from urllib.parse import urlsplit

from django.db import transaction

PROJECT = re.compile(r"[a-z0-9-]{1,39}/[a-z0-9_.-]{1,100}")
OLD_TOPICS = {
    "Agents & MCP": "agents",
    "Agents & Workflows": "agents",
    "Inference & Model Systems": "models",
    "Evals, Retrieval & Data": "evals",
    "AI Engineering Infrastructure": "devtools",
}


def project_key(value):
    name = str(value or "").lower().strip()
    if name.startswith(("https://", "http://")):
        try:
            parsed = urlsplit(name)
        except ValueError:
            return ""
        if parsed.hostname not in {"www.github.com", "github.com"}:
            return ""
        name = "/".join(parsed.path.strip("/").split("/")[:2])
    name = name.removesuffix(".git")
    if not PROJECT.fullmatch(name) or name.split("/")[1] in {".", ".."}:
        return ""
    if name.split("/")[0] in {
        "orgs",
        "topics",
        "trending",
        "marketplace",
        "search",
        "explore",
    }:
        return ""
    return name


def mention_rows(payload, body):
    """One primary repository per story. Related links and radar lists are not features."""
    payload = payload if isinstance(payload, dict) else {}
    rows = {}
    meta = payload.get("meta") or {}
    featured = meta.get("featured_repos") if isinstance(meta, dict) else []
    for row in featured or []:
        row = row if isinstance(row, dict) else {"full_name": row}
        key = project_key(row.get("full_name"))
        if key:
            rows[key] = {
                "topic": str(row.get("topic") or "other")[:40],
                "release_tag": str(row.get("release_tag") or "")[:100],
                "event_id": str(row.get("event_id") or "")[:200],
            }
    for section in payload.get("sections") or []:
        if not isinstance(section, dict):
            continue
        heading = str(section.get("heading") or "")
        for item in section.get("items") or []:
            if not isinstance(item, dict):
                continue
            rm = item.get("repo_meta") or {}
            if not isinstance(rm, dict):
                rm = {}
            key = (
                project_key(rm.get("full_name"))
                or project_key(item.get("repo_key"))
                or project_key(item.get("url"))
                or project_key(item.get("title"))
            )
            if not key:
                continue
            record = rows.setdefault(key, {})
            record.update(
                topic=str(
                    rm.get("topic")
                    or OLD_TOPICS.get(heading)
                    or record.get("topic")
                    or "other"
                )[:40],
                role=heading[:80],
                anchor=str(item.get("anchor") or "")[:255],
                summary=str(
                    rm.get("what_changed")
                    or item.get("summary")
                    or item.get("dek")
                    or ""
                )[:400],
                release_tag=str(
                    rm.get("release_tag") or record.get("release_tag") or ""
                )[:100],
            )
    if not rows and not payload.get("sections"):
        head = re.split(
            r"(?im)^(?:##\s+(?:Also\b|On My Radar\b)|\s*\**Filtered out\b)",
            body or "",
            maxsplit=1,
        )[0]
        for url in re.findall(
            r"https?://(?:www\.)?github\.com/[\w.-]+/[\w.-]+", head, re.I
        ):
            key = project_key(url)
            if key:
                rows[key] = {"topic": "other"}
    for row in rows.values():
        if not re.fullmatch(r"[a-z0-9_-]+", row["topic"]):
            row["topic"] = "other"
    return [{"repository": key, **row} for key, row in rows.items()]


def sync_mentions(sender, instance, raw, using, update_fields, **kwargs):
    if raw or (
        update_fields
        and not {"series", "status", "body_md", "payload_json"}.intersection(
            update_fields
        )
    ):
        return
    from .models import GitHubMention

    mentions = GitHubMention.objects.using(using)
    with transaction.atomic(using=using):
        mentions.filter(digest_id=instance.pk).delete()
        if instance.status == "published" and instance.series.slug == "github-trending":
            mentions.bulk_create(
                [
                    GitHubMention(digest_id=instance.pk, **record)
                    for record in mention_rows(instance.payload_json, instance.body_md)
                ]
            )
