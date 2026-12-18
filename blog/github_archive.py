"""Reader-facing history, derived exclusively from live GitHub AI Trending editions."""

from django.core.paginator import Paginator
from django.db.models import Count, Max
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse

from research.github_editorial import TOPICS
from .github_index import project_key
from .models import Digest, GitHubMention, Series

LABELS = {**TOPICS, "other": "Other projects"}


def live_mentions():
    return GitHubMention.objects.filter(
        digest__status=Digest.STATUS_PUBLISHED,
        digest__series__is_active=True,
        digest__series__slug="github-trending",
    )


def project_url(key):
    return reverse("blog:github_project", args=key.split("/"))


def link_stories(digest, payload):
    """Link to the closest earlier appearance with one lookup for the edition."""
    items = [
        item for section in payload.get("sections", []) for item in section["items"]
    ]
    projects = {}
    for item in items:
        meta = item.get("repo_meta") or {}
        key = (
            project_key(meta.get("full_name"))
            or project_key(item.get("url"))
            or project_key(item.get("title"))
        )
        if key:
            projects[key] = item
            item["project_url"] = project_url(key)
            topic = meta.get("topic")
            if topic in LABELS:
                item["topic_url"] = reverse("blog:github_topic", args=[topic])
    previous = (
        live_mentions()
        .filter(repository__in=projects, digest__digest_date__lt=digest.digest_date)
        .select_related("digest__series")
        .only(
            "repository",
            "anchor",
            "digest__slug",
            "digest__series__slug",
            "digest__digest_date",
        )
        .order_by("-digest__digest_date", "-pk")
    )
    for mention in previous:
        projects[mention.repository].setdefault("previous_mention", mention)


def archive(request, mode, owner="", project="", topic=""):
    series = get_object_or_404(Series, slug="github-trending", is_active=True)
    mentions = live_mentions()
    context = {"series": series, "mode": mode}
    if mode == "projects":
        query = request.GET.get("q", "").strip()[:160]
        if query:
            mentions = mentions.filter(repository__icontains=query)
        rows = (
            mentions.values("repository")
            .annotate(total=Count("id"), latest=Max("digest__digest_date"))
            .order_by("-latest", "repository")
        )
        context["query"] = query
        context["heading"] = "Projects"
    elif mode == "topics":
        rows = (
            mentions.values("topic")
            .annotate(
                total=Count("repository", distinct=True),
                latest=Max("digest__digest_date"),
            )
            .order_by("-total", "topic")
        )
        context["heading"] = "Topics"
    else:
        if mode == "project":
            key = project_key(f"{owner}/{project}")
            mentions = mentions.filter(repository=key)
            context.update(heading=key, repository_url=f"https://github.com/{key}")
        else:
            mentions = mentions.filter(topic=topic)
            context["heading"] = LABELS.get(topic, "Other projects")
        rows = (
            mentions.select_related("digest__series")
            .defer("digest__body_md", "digest__payload_json")
            .order_by("-digest__digest_date", "repository")
        )
    page = Paginator(rows, 24).get_page(request.GET.get("page"))
    if not page and mode in ("project", "topic"):
        raise Http404
    for row in page:
        if mode == "projects":
            row.update(label=row["repository"], url=project_url(row["repository"]))
        elif mode == "topics":
            row.update(
                label=LABELS.get(row["topic"], "Other projects"),
                url=reverse("blog:github_topic", args=[row["topic"]]),
            )
        else:
            row.project_url = project_url(row.repository)
            row.topic_name = LABELS.get(row.topic, "Other projects")
    return render(request, "blog/github_archive.html", {**context, "page_obj": page})
