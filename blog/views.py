import os
import re
import uuid
import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.validators import validate_email
from django.db.models import F
from django.http import (
    Http404,
    HttpResponse,
    JsonResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
)
from django.shortcuts import render, get_object_or_404, redirect
from django.core.paginator import Paginator
from django.urls import reverse
from django.utils.feedgenerator import Rss201rev2Feed
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import get_valid_filename
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from .art_gallery import get_featured_artwork
from .digest_emails import subscriber_from_token
from .github_archive import link_stories
from .intake import (
    DEFAULT_SERIES_SLUG,
    INTAKE_JSON_SCHEMA,
    IntakeError,
    authenticate_token,
    fetch_newsletters_from_gmail,
    submit_digest,
)
from .models import (
    BlogPost,
    TIL,
    Bookmark,
    FeedItem,
    Inquiry,
    OutboundClick,
    Tag,
    ProductUpdate,
    ReferralLink,
    DailyBriefing,
    Digest,
    Series,
    Sponsor,
    Subscriber,
)
from .product_updates import (
    verify_github_signature,
    upsert_github_release,
    sync_gumroad_products,
)
from .search import search_content
from .utils import (
    add_ref_param,
    extract_internal_path,
    is_bot_request,
    render_markdown,
    POSTS_PER_PAGE,
    TILS_PER_PAGE,
    BOOKMARKS_PER_PAGE,
    FEED_PER_PAGE,
)


def post_list(request):
    """List all published blog posts (paginated)."""
    posts = (
        BlogPost.objects.filter(is_published=True)
        .prefetch_related("tags")
        .order_by("-published_date", "-created_date")
    )

    paginator = Paginator(posts, POSTS_PER_PAGE)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(
        request,
        "blog/index.html",
        {
            "page_obj": page_obj,
        },
    )


def _featured_product(tags=None):
    """Return a visible Gumroad product matching any tag name, or the latest one."""
    products = cache.get("blog:gumroad_products")
    if products is None:
        products = list(
            ProductUpdate.objects.filter(source="gumroad", is_visible=True).order_by(
                "-published_at", "-created_date"
            )
        )
        cache.set("blog:gumroad_products", products, 300)
    if not products:
        return None
    if tags:
        tag_terms = [t.name.lower() for t in tags if t.name]
        for product in products:
            haystack = f"{product.title} {product.summary}".lower()
            if any(term in haystack for term in tag_terms):
                return product
    return products[0]


def post_detail(request, slug):
    """Display a single blog post."""
    post = get_object_or_404(
        BlogPost.objects.prefetch_related("tags"), slug=slug, is_published=True
    )
    post.content_html = render_markdown(post.content)

    return render(
        request,
        "blog/post_detail.html",
        {
            "post": post,
            "featured_product": _featured_product(post.tags.all()),
        },
    )


def til_list(request):
    """List all TIL entries (paginated)."""
    tils = TIL.objects.prefetch_related("tags").order_by("-created_date")

    paginator = Paginator(tils, TILS_PER_PAGE)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(
        request,
        "blog/til_list.html",
        {
            "page_obj": page_obj,
        },
    )


def til_detail(request, slug):
    """Display a single TIL entry."""
    til = get_object_or_404(TIL.objects.prefetch_related("tags"), slug=slug)
    til.content_html = render_markdown(til.content)

    return render(
        request,
        "blog/til_detail.html",
        {
            "til": til,
            "featured_product": _featured_product(til.tags.all()),
        },
    )


def bookmarks_list(request):
    """List all bookmarks (paginated)."""
    bookmarks = Bookmark.objects.prefetch_related("tags").order_by("-created_date")

    paginator = Paginator(bookmarks, BOOKMARKS_PER_PAGE)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(
        request,
        "blog/bookmarks_list.html",
        {
            "page_obj": page_obj,
        },
    )


def search(request):
    """Full-text search across all content types with optional tag filtering."""
    query = request.GET.get("q", "").strip()[:500]  # Limit query length
    tag_slug = request.GET.get("tag", "").strip()

    tag = None
    if tag_slug:
        try:
            from .models import Tag

            tag = Tag.objects.get(slug=tag_slug)
        except Tag.DoesNotExist:
            tag_slug = None

    if query or tag_slug:
        results = search_content(query, tag_slug=tag_slug if tag_slug else None)
    else:
        results = {
            "posts": BlogPost.objects.none(),
            "tils": TIL.objects.none(),
            "bookmarks": Bookmark.objects.none(),
            "feed_items": FeedItem.objects.none(),
            "briefings": DailyBriefing.objects.none(),
        }

    return render(
        request,
        "blog/search.html",
        {
            "query": query,
            "tag": tag,
            "tag_slug": tag_slug,
            "results": results,
            "has_results": any(results.values()),
        },
    )


def feed_list(request):
    """List feed items (excluding daily briefings), paginated and grouped by month."""
    from itertools import groupby

    qs = (
        FeedItem.public()
        .filter(daily_briefing__isnull=True)
        .prefetch_related("tags")
        .order_by("-created_date")
    )
    paginator = Paginator(qs, FEED_PER_PAGE)
    page_obj = paginator.get_page(request.GET.get("page"))

    items = list(page_obj.object_list)
    for item in items:
        item.body_html = render_markdown(item.body)

    grouped = []
    for key, group in groupby(items, key=lambda x: x.created_date.strftime("%Y-%m")):
        items_list = list(group)
        grouped.append(
            {
                "month_key": key,
                "month_label": items_list[0].created_date.strftime("%B %Y"),
                "items": items_list,
            }
        )

    return render(
        request,
        "blog/feed_list.html",
        {
            "grouped": grouped,
            "page_obj": page_obj,
        },
    )


def feed_detail(request, slug):
    """Display a single feed item."""
    item = get_object_or_404(FeedItem.public(), slug=slug)
    item.body_html = render_markdown(item.body)

    return render(
        request,
        "blog/feed_detail.html",
        {
            "item": item,
        },
    )


def tag_detail(request, slug):
    """Show all content with a given tag."""
    tag = get_object_or_404(Tag, slug=slug)

    posts = (
        BlogPost.objects.filter(is_published=True, tags=tag)
        .prefetch_related("tags")
        .order_by("-published_date", "-created_date")
    )
    tils = (
        TIL.objects.filter(tags=tag).prefetch_related("tags").order_by("-created_date")
    )
    feed_items = (
        FeedItem.public()
        .filter(tags=tag, daily_briefing__isnull=True)
        .prefetch_related("tags")
        .order_by("-created_date")
    )

    for item in feed_items:
        item.body_html = render_markdown(item.body)

    briefings = (
        DailyBriefing.objects.filter(is_published=True, tags=tag)
        .defer("sanitized_html")
        .prefetch_related("tags")
        .order_by("-briefing_date", "-created_date")
    )

    return render(
        request,
        "blog/tag_detail.html",
        {
            "tag": tag,
            "posts": posts,
            "tils": tils,
            "feed_items": feed_items,
            "briefings": briefings,
        },
    )


def about(request):
    """Display the about page."""
    valid_topics = {key for key, _ in Inquiry.TOPIC_CHOICES}
    selected_topic = request.GET.get("topic", "").strip()
    if selected_topic not in valid_topics:
        selected_topic = Inquiry.TOPIC_EVAL_AUDIT
    return render(
        request,
        "blog/about.html",
        {
            "inquiry_topics": Inquiry.TOPIC_CHOICES,
            "selected_topic": selected_topic,
        },
    )


def products_list(request):
    """Display product updates from GitHub releases and Gumroad products."""
    updates = list(
        ProductUpdate.objects.filter(is_visible=True).order_by(
            "-published_at", "-created_date"
        )
    )
    github_updates = [u for u in updates if u.source == "github"]
    gumroad_updates = [u for u in updates if u.source == "gumroad"]

    return render(
        request,
        "blog/products_list.html",
        {
            "github_updates": github_updates,
            "gumroad_updates": gumroad_updates,
            "updates": updates,
        },
    )


def briefing_archive(request):
    """Display the Daily Intelligence Briefings archive list view."""
    briefings = list(
        DailyBriefing.objects.filter(is_published=True)
        .defer("sanitized_html")
        .prefetch_related("tags")
        .order_by("-briefing_date", "-created_date")
    )
    for briefing in briefings:
        briefing.summary_html = render_markdown(briefing.executive_summary_md)

    latest_briefing = briefings[0] if briefings else None
    archive_briefings = briefings[1:] if len(briefings) > 1 else []

    return render(
        request,
        "blog/briefing_list.html",
        {
            "latest_briefing": latest_briefing,
            "archive_briefings": archive_briefings,
            "briefings": briefings,
            "sponsor": Sponsor.active_for(Sponsor.PLACEMENT_DIGESTS),
        },
    )


def _render_briefing_response(request, briefing):
    """
    Render the Daily Intelligence Briefing inside an isolated sandboxed iframe
    (opaque origin, zero cookie/admin access) wrapped with the site navigation ribbon.
    """
    all_editions = list(
        DailyBriefing.objects.filter(is_published=True)
        .only("slug", "briefing_date", "signal_count")
        .order_by("-briefing_date", "-created_date")[:60]
    )
    return render(
        request,
        "blog/briefing_viewer.html",
        {
            "briefing": briefing,
            "all_editions": all_editions,
        },
    )


def briefing_list(request):
    """Render the latest full interactive briefing directly at /briefings/."""
    return briefing_latest(request)


def briefing_latest(request):
    """Always-on permanent route (/briefing/ and /briefings/) rendering the latest published briefing."""
    briefing = (
        DailyBriefing.objects.filter(is_published=True)
        .order_by("-briefing_date", "-created_date")
        .first()
    )
    if not briefing:
        return briefing_archive(request)
    return _render_briefing_response(request, briefing)


def briefing_detail(request, slug):
    """Render a specific Daily Intelligence Briefing by date slug."""
    briefing = get_object_or_404(DailyBriefing, slug=slug, is_published=True)
    return _render_briefing_response(request, briefing)


# XML 1.0 forbids these characters, and feedgenerator raises if it meets one.
_XML_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")
_ROOT_RELATIVE_URL_RE = re.compile(r'(<(?:a|img)\b[^>]*?\s(?:href|src)=")/(?!/)')


def _feed_html(request, content):
    """Render markdown for a feed reader, where root-relative URLs would break."""
    root = request.build_absolute_uri("/")
    return _ROOT_RELATIVE_URL_RE.sub(
        lambda match: match.group(1) + root, render_markdown(content)
    )


def _rss_response(request, *, title, path, description, items):
    """Build an RSS 2.0 response. Each item needs title, url, description, pubdate."""
    feed = Rss201rev2Feed(
        title=title,
        link=request.build_absolute_uri(path),
        description=description,
        language="en-us",
    )
    for item in items:
        item_url = request.build_absolute_uri(item["url"])
        feed.add_item(
            title=_XML_CONTROL_CHARS_RE.sub("", item["title"]),
            link=item_url,
            description=_XML_CONTROL_CHARS_RE.sub("", item["description"]),
            unique_id=item_url,
            pubdate=item["pubdate"],
            categories=item.get("categories", ()),
        )
    response = HttpResponse(
        feed.writeString("utf-8"), content_type="application/rss+xml; charset=utf-8"
    )
    response["Cache-Control"] = "public, max-age=300"
    return response


def briefing_rss(request):
    """RSS 2.0 feed of published Daily Intelligence Briefings."""
    briefings = (
        DailyBriefing.objects.filter(is_published=True)
        .defer("sanitized_html")
        .order_by("-briefing_date", "-created_date")[:FEED_PER_PAGE]
    )
    return _rss_response(
        request,
        title="Rohan Singh's Daily Intelligence Briefing",
        path=reverse("blog:briefing_list"),
        description="Autonomous daily synthesis of frontier AI, markets, systems, and global intelligence — Generated with ❤️ from Seattle, WA.",
        items=[
            {
                "title": b.title,
                "url": b.get_absolute_url(),
                "description": _feed_html(request, b.executive_summary_md),
                "pubdate": b.created_date,
            }
            for b in briefings
        ],
    )


def post_rss(request):
    """RSS 2.0 feed of published blog posts."""
    posts = BlogPost.objects.filter(is_published=True).order_by(
        "-published_date", "-created_date"
    )[:FEED_PER_PAGE]
    return _rss_response(
        request,
        title="Rohan Singh's Weblog: Writing",
        path=reverse("blog:post_list"),
        description="Blog posts on AI, software, and field notes.",
        items=[
            {
                "title": post.title,
                "url": reverse("blog:post_detail", args=[post.slug]),
                "description": _feed_html(request, post.content),
                "pubdate": post.published_date or post.created_date,
            }
            for post in posts
        ],
    )


def til_rss(request):
    """RSS 2.0 feed of TIL entries. TILs have no draft state, so all are public."""
    tils = TIL.objects.order_by("-created_date")[:FEED_PER_PAGE]
    return _rss_response(
        request,
        title="Rohan Singh's Weblog: Today I Learned",
        path=reverse("blog:til_list"),
        description="Short notes on things I learned.",
        items=[
            {
                "title": til.title,
                "url": reverse("blog:til_detail", args=[til.slug]),
                "description": _feed_html(request, til.content),
                "pubdate": til.created_date,
            }
            for til in tils
        ],
    )


def digest_rss(request):
    """RSS 2.0 feed of published digests across all active series."""
    digests = (
        Digest.objects.filter(status=Digest.STATUS_PUBLISHED, series__is_active=True)
        .select_related("series")
        .order_by("-digest_date", "-created_date")[:FEED_PER_PAGE]
    )
    items = []
    for digest in digests:
        payload = digest.payload_json if isinstance(digest.payload_json, dict) else {}
        items.append(
            {
                "title": payload.get("edition_headline") or digest.title,
                "url": digest.get_absolute_url(),
                "description": _feed_html(request, digest.body_md),
                "pubdate": digest.published_at or digest.created_date,
                "categories": [digest.series.name],
            }
        )
    return _rss_response(
        request,
        title="Rohan Singh's Weblog: Digests",
        path=reverse("blog:digest_index"),
        description="Recurring roundups, compiled by my agents and reviewed before they go up.",
        items=items,
    )


@csrf_exempt
@require_POST
def github_webhook(request):
    """Ingest GitHub release webhooks."""
    secret = settings.GITHUB_WEBHOOK_SECRET
    signature = request.headers.get("X-Hub-Signature-256", "")
    if not verify_github_signature(request.body, signature, secret):
        return HttpResponseForbidden("Invalid signature")

    event = request.headers.get("X-GitHub-Event", "")
    if event != "release":
        return JsonResponse({"status": "ignored", "reason": "unsupported event"})

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except json.JSONDecodeError:
        return HttpResponseBadRequest("Invalid JSON payload")

    if payload.get("action") != "published":
        return JsonResponse({"status": "ignored", "reason": "action not published"})

    owner = ((payload.get("repository") or {}).get("owner") or {}).get("login", "")
    expected_owner = settings.GITHUB_OWNER
    if expected_owner and owner.lower() != expected_owner.lower():
        return JsonResponse({"status": "ignored", "reason": "owner mismatch"})

    obj, created = upsert_github_release(payload)
    if not obj:
        return JsonResponse({"status": "ignored", "reason": "invalid release payload"})

    return JsonResponse(
        {
            "status": "ok",
            "created": created,
            "source": obj.source,
            "kind": obj.kind,
            "external_id": obj.external_id,
        }
    )


@csrf_exempt
@require_POST
def gumroad_webhook(request):
    """
    Receive Gumroad webhooks and trigger product catalog sync.

    Gumroad payloads vary by event type; for this app we refresh catalog
    via API so listed products remain source-of-truth.
    """
    expected_token = settings.GUMROAD_WEBHOOK_TOKEN
    provided = (
        request.GET.get("token")
        or request.POST.get("token")
        or request.POST.get("password")
        or request.headers.get("X-Gumroad-Token", "")
    )
    if expected_token and provided != expected_token:
        return HttpResponseForbidden("Invalid Gumroad token")

    stats = sync_gumroad_products()
    return JsonResponse({"status": "ok", **stats})


@login_required
@require_POST
def martor_local_uploader(request):
    """Upload markdown images to local MEDIA storage for admin users."""
    image = request.FILES.get("markdown-image-upload")
    if not image:
        return JsonResponse({"status": 400, "error": "No image uploaded."}, status=400)

    if not image.content_type.startswith("image/"):
        return JsonResponse({"status": 400, "error": "Invalid file type."}, status=400)

    max_size = 10 * 1024 * 1024
    if image.size > max_size:
        return JsonResponse(
            {"status": 400, "error": "Image exceeds 10MB limit."}, status=400
        )

    base_name = get_valid_filename(os.path.basename(image.name))
    upload_name = f"{uuid.uuid4().hex}_{base_name}"
    relative_path = os.path.join("uploads", "editor", upload_name)
    saved_path = default_storage.save(relative_path, image)
    public_url = settings.MEDIA_URL + saved_path

    return JsonResponse(
        {"status": 200, "link": public_url, "name": os.path.basename(saved_path)}
    )


# --- Digests & agent intake ---------------------------------------------------

INTAKE_MAX_REQUEST_BYTES = 512 * 1024


def intake_schema_api(request):
    """GET /api/intake/schema/ - machine-readable JSON Schema for agent submissions."""
    return JsonResponse(INTAKE_JSON_SCHEMA)


def newsletters_api(request):
    """GET /api/newsletters/ - authenticated agents read recent Gmail-labeled newsletters."""
    header = request.headers.get("Authorization", "")
    key = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not authenticate_token(key):
        return JsonResponse(
            {"ok": False, "error": "invalid or missing token"}, status=401
        )

    try:
        days = max(0, min(14, int(request.GET.get("days", "2"))))
        limit = max(1, min(50, int(request.GET.get("limit", "20"))))
    except ValueError:
        return JsonResponse(
            {"ok": False, "error": "'days' and 'limit' must be integers"}, status=400
        )

    unseen_only = request.GET.get("unseen", "").lower() in ("1", "true", "yes")
    label = (request.GET.get("label") or "").strip() or None
    result = fetch_newsletters_from_gmail(
        label=label, since_days=days, unseen_only=unseen_only, limit=limit
    )
    return JsonResponse({"ok": True, **result})


@csrf_exempt
@require_POST
def intake_api(request):
    """POST /api/intake/ - external agents submit drafts for review; never auto-publish."""
    header = request.headers.get("Authorization", "")
    key = header[7:].strip() if header.lower().startswith("bearer ") else ""
    agent = authenticate_token(key)
    if not agent:
        return JsonResponse(
            {"ok": False, "error": "invalid or missing token"}, status=401
        )

    if len(request.body) > INTAKE_MAX_REQUEST_BYTES:
        return JsonResponse({"ok": False, "error": "request too large"}, status=413)
    try:
        payload = json.loads(request.body or b"{}")
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        return JsonResponse(
            {"ok": False, "error": "body must be a JSON object"}, status=400
        )

    try:
        digest, created = submit_digest(
            series=payload.get("series") or DEFAULT_SERIES_SLUG,
            title=payload.get("title", ""),
            digest_date=payload.get("date", ""),
            body=payload.get("body", "") or "",
            items=payload.get("items"),
            sections=payload.get("sections"),
            edition_headline=payload.get("edition_headline", "") or "",
            lede=payload.get("lede", "") or "",
            tickers=payload.get("tickers"),
            ticker_label=payload.get("ticker_label", "") or "",
            top_stories=payload.get("top_stories"),
            through_line=payload.get("through_line", "") or "",
            also_in_inbox=payload.get("also_in_inbox"),
            also_eyebrow=payload.get("also_eyebrow", "") or "",
            also_heading=payload.get("also_heading", "") or "",
            also_cta=payload.get("also_cta", "") or "",
            external_id=str(payload.get("external_id", "") or ""),
            tags=payload.get("tags") or [],
            source_url=payload.get("source_url", "") or "",
            source="api",
            agent=agent,
            strict=True,
            require_review=True,
        )
    except IntakeError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    return JsonResponse(
        {
            "ok": True,
            "id": digest.pk,
            "created": created,
            "revision_id": digest.submitted_revision.pk,
            "revision_state": digest.submitted_revision.state,
            "status": digest.status,
            "series": digest.series.slug,
            "external_id": digest.external_id,
            "url": digest.get_absolute_url() if digest.status == "published" else None,
        },
        status=201 if created else 200,
    )


def digest_index(request):
    """Landing page for the Digests section (unified around Morning Digest)."""
    latest_by_series = {}
    published_digests = (
        Digest.objects.filter(status=Digest.STATUS_PUBLISHED, series__is_active=True)
        .select_related("series")
        .only(
            "id",
            "series_id",
            "digest_date",
            "created_date",
            "series__name",
            "series__slug",
            "series__description",
        )
        .order_by("-digest_date", "-created_date")
    )
    for digest in published_digests:
        if digest.series_id not in latest_by_series:
            latest_by_series[digest.series_id] = digest

    series_list = sorted(
        ({"series": d.series, "latest": d} for d in latest_by_series.values()),
        key=lambda entry: entry["series"].name.lower(),
    )
    return render(
        request,
        "blog/digest_index.html",
        {
            "series_list": series_list,
            "sponsor": Sponsor.active_for(Sponsor.PLACEMENT_DIGESTS),
        },
    )


def digest_series(request, series_slug):
    """List published digests in one series."""
    series = get_object_or_404(Series, slug=series_slug, is_active=True)
    digests = series.digests.filter(status=Digest.STATUS_PUBLISHED).prefetch_related(
        "tags"
    )
    page_obj = Paginator(digests, TILS_PER_PAGE).get_page(request.GET.get("page"))
    return render(
        request, "blog/digest_series.html", {"series": series, "page_obj": page_obj}
    )


def digest_detail(request, series_slug, slug):
    """Show one published digest, rendered in the site's magazine editorial style."""
    digest = get_object_or_404(
        Digest.objects.select_related("series").prefetch_related("tags"),
        series__slug=series_slug,
        series__is_active=True,
        slug=slug,
        status=Digest.STATUS_PUBLISHED,
    )
    payload = (
        digest.payload_json
        if isinstance(digest.payload_json, dict) and digest.payload_json.get("sections")
        else None
    )
    if payload and series_slug == "github-trending":
        link_stories(digest, payload)
    artwork = (
        get_featured_artwork(digest.digest_date)
        if digest.series.slug == DEFAULT_SERIES_SLUG
        else None
    )
    return render(
        request,
        "blog/digest_detail.html",
        {
            "digest": digest,
            "payload": payload,
            "artwork": artwork,
            "content_html": "" if payload else render_markdown(digest.body_md),
            "sponsor": Sponsor.active_for(Sponsor.PLACEMENT_DIGESTS),
            "featured_product": _featured_product(digest.tags.all()),
        },
    )


@require_POST
def subscribe(request):
    """Capture an email subscriber (supports JSON fetch and standard POST)."""
    wants_json = "application/json" in request.headers.get("Accept", "")
    # Honeypot: silently succeed for bots filling hidden field
    if request.POST.get("website", "").strip():
        if wants_json:
            return JsonResponse({"ok": True, "message": "You're subscribed."})
        return redirect(request.META.get("HTTP_REFERER") or "/")

    email = request.POST.get("email", "").strip().lower()
    source = request.POST.get("source", "").strip()[:40]
    next_url = request.POST.get("next", "").strip()
    if not next_url or not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = "/"

    try:
        validate_email(email)
    except ValidationError:
        if wants_json:
            return JsonResponse(
                {"ok": False, "error": "Please enter a valid email address."},
                status=400,
            )
        sep = "&" if "?" in next_url else "?"
        return redirect(f"{next_url}{sep}subscribe_error=invalid")

    wants_digests = source not in Subscriber.NON_DIGEST_SOURCES
    sub, created = Subscriber.objects.get_or_create(
        email=email,
        defaults={
            "source": source,
            "is_active": True,
            "wants_digests": wants_digests,
        },
    )
    if not created:
        # Signing up again after unsubscribing starts over with the box they used.
        sub.wants_digests = wants_digests or (sub.is_active and sub.wants_digests)
        sub.is_active = True
        sub.save(update_fields=["is_active", "wants_digests"])

    if wants_json:
        return JsonResponse({"ok": True, "message": "You're subscribed."})
    sep = "&" if "?" in next_url else "?"
    return redirect(f"{next_url}{sep}subscribed=1")


@csrf_exempt  # Mail apps POST here directly (RFC 8058); the signed token is the proof.
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def unsubscribe(request, token):
    """Ask on GET, unsubscribe on POST, so link scanners cannot unsubscribe anyone."""
    subscriber = subscriber_from_token(token)
    if not subscriber:
        raise Http404("Unknown unsubscribe link")
    if request.method == "POST" and subscriber.is_active:
        subscriber.is_active = False
        subscriber.save(update_fields=["is_active"])
    return render(
        request,
        "blog/unsubscribe.html",
        # Blank analytics ID keeps the personal link out of the page-view logs.
        {"subscriber": subscriber, "analytics_website_id": ""},
    )


def _record_outbound_click(request, target_type: str, target_key: str, dest_url: str):
    """Persist a privacy-preserving click event for non-bot requests."""
    OutboundClick.objects.create(
        target_type=target_type,
        target_key=target_key[:200],
        destination_url=dest_url[:2000],
        source_path=extract_internal_path(request),
    )


def sponsor_click(request, pk):
    """Increment sponsor click counter and redirect to sponsor destination."""
    sponsor = get_object_or_404(Sponsor, pk=pk, is_active=True)
    dest = add_ref_param(sponsor.url)
    if not is_bot_request(request):
        Sponsor.objects.filter(pk=sponsor.pk).update(click_count=F("click_count") + 1)
        _record_outbound_click(
            request,
            OutboundClick.TARGET_SPONSOR,
            f"{sponsor.pk}:{sponsor.name}",
            dest,
        )
    response = redirect(dest)
    response["Cache-Control"] = "no-store"
    return response


def product_click(request, pk):
    """Increment product click counter and redirect to Gumroad/GitHub destination."""
    product = get_object_or_404(ProductUpdate, pk=pk, is_visible=True)
    dest = add_ref_param(product.url)
    if not is_bot_request(request):
        ProductUpdate.objects.filter(pk=product.pk).update(
            click_count=F("click_count") + 1
        )
        _record_outbound_click(
            request,
            OutboundClick.TARGET_PRODUCT,
            f"{product.pk}:{product.title}",
            dest,
        )
    response = redirect(dest)
    response["Cache-Control"] = "no-store"
    return response


def referral_click(request, slug):
    """First-party /go/<slug>/ referral redirect with click ledger."""
    link = get_object_or_404(ReferralLink, slug=slug, is_active=True)
    dest = add_ref_param(link.destination_url)
    if not is_bot_request(request):
        ReferralLink.objects.filter(pk=link.pk).update(click_count=F("click_count") + 1)
        _record_outbound_click(
            request,
            OutboundClick.TARGET_REFERRAL,
            link.slug,
            dest,
        )
    response = redirect(dest)
    response["Cache-Control"] = "no-store"
    return response


def uses_page(request):
    """Public /uses/ stack & tools page backed by featured ReferralLinks."""
    links = list(
        ReferralLink.objects.filter(is_active=True, show_on_uses=True).order_by(
            "category", "name"
        )
    )
    grouped = []
    by_cat = {}
    for link in links:
        by_cat.setdefault(link.category, []).append(link)
    for key, label in ReferralLink.CATEGORY_CHOICES:
        if key in by_cat:
            grouped.append({"label": label, "links": by_cat[key]})
    has_affiliates = any(link.is_affiliate for link in links)
    return render(
        request,
        "blog/uses.html",
        {
            "groups": grouped,
            "has_affiliates": has_affiliates,
        },
    )


def sponsor_page(request):
    """Lightweight media kit & sponsorship overview page."""
    stats = cache.get("blog:sponsor_page_stats")
    if stats is None:
        from hackerstack.models import Resource

        stats = {
            "post_count": BlogPost.objects.filter(is_published=True).count(),
            "digest_count": Digest.objects.filter(
                status=Digest.STATUS_PUBLISHED, series__is_active=True
            ).count(),
            "hackerstack_count": Resource.objects.filter(is_active=True).count(),
            "subscriber_count": Subscriber.objects.filter(is_active=True).count(),
        }
        cache.set("blog:sponsor_page_stats", stats, 300)
    return render(request, "blog/sponsor.html", {"stats": stats})


@require_POST
def inquire(request):
    """Capture a work-with-me or sponsorship inquiry (JSON or standard POST)."""
    wants_json = "application/json" in request.headers.get("Accept", "")

    # Honeypot: silently succeed for bots filling hidden field
    if request.POST.get("website", "").strip():
        if wants_json:
            return JsonResponse(
                {"ok": True, "message": "Thanks — I'll get back to you soon."}
            )
        return redirect("/about/?inquired=1#work-with-me")

    name = request.POST.get("name", "").strip()[:120]
    email = request.POST.get("email", "").strip().lower()
    company = request.POST.get("company", "").strip()[:120]
    topic = request.POST.get("topic", "").strip()
    message = request.POST.get("message", "").strip()[:4000]
    source_page = request.POST.get("source_page", "").strip()[:200]

    valid_topics = {key for key, _ in Inquiry.TOPIC_CHOICES}
    if topic not in valid_topics:
        topic = Inquiry.TOPIC_OTHER

    error_msg = None
    if not name:
        error_msg = "Please enter your name."
    else:
        try:
            validate_email(email)
        except ValidationError:
            error_msg = "Please enter a valid email address."
    if not error_msg and len(message) < 10:
        error_msg = "Please share a short note about what you're working on."

    if error_msg:
        if wants_json:
            return JsonResponse({"ok": False, "error": error_msg}, status=400)
        return redirect("/about/?inquiry_error=1#work-with-me")

    Inquiry.objects.create(
        name=name,
        email=email,
        company=company,
        topic=topic,
        message=message,
        source_page=source_page or extract_internal_path(request),
    )

    if wants_json:
        return JsonResponse(
            {
                "ok": True,
                "message": "Got it — thanks for reaching out. I'll reply by email.",
            }
        )
    return redirect("/about/?inquired=1#work-with-me")


@require_http_methods(["GET", "HEAD"])
def staff_auth_check(request):
    """Internal nginx auth_request endpoint gating /jobs/ behind Django superuser login."""
    user = getattr(request, "user", None)
    if user and user.is_authenticated and user.is_active and user.is_superuser:
        response = HttpResponse(status=204)
    else:
        response = HttpResponse(status=401)
    response["Cache-Control"] = "no-store"
    return response
