from django.urls import path, re_path
from django.views.generic import RedirectView
from . import github_archive, views

app_name = "blog"

urlpatterns = [
    path("", views.feed_list, name="index"),
    path("digests/", views.digest_index, name="digest_index"),
    path("digests/rss/", views.digest_rss, name="digest_rss"),
    # Weekly was a separate archive. Its dates do not match the numbered editions.
    re_path(
        r"^digests/github-weekly/projects/.*$",
        RedirectView.as_view(
            pattern_name="blog:github_projects", permanent=True, query_string=True
        ),
    ),
    re_path(
        r"^digests/github-weekly/topics/.*$",
        RedirectView.as_view(pattern_name="blog:github_topics", permanent=True),
    ),
    re_path(
        r"^digests/github-weekly/(?:[-\w]+/)?$",
        RedirectView.as_view(url="/digests/github-trending/", permanent=True),
    ),
    path(
        "digests/github-trending/projects/",
        github_archive.archive,
        {"mode": "projects"},
        name="github_projects",
    ),
    path(
        "digests/github-trending/projects/<str:owner>/<str:project>/",
        github_archive.archive,
        {"mode": "project"},
        name="github_project",
    ),
    path(
        "digests/github-trending/topics/",
        github_archive.archive,
        {"mode": "topics"},
        name="github_topics",
    ),
    path(
        "digests/github-trending/topics/<slug:topic>/",
        github_archive.archive,
        {"mode": "topic"},
        name="github_topic",
    ),
    path("digests/<slug:series_slug>/", views.digest_series, name="digest_series"),
    path(
        "digests/<slug:series_slug>/<slug:slug>/",
        views.digest_detail,
        name="digest_detail",
    ),
    path("api/intake/", views.intake_api, name="intake_api"),
    path("api/intake/schema/", views.intake_schema_api, name="intake_schema_api"),
    path("api/newsletters/", views.newsletters_api, name="newsletters_api"),
    path("briefing/", views.briefing_latest, name="briefing_latest"),
    path("briefings/", views.briefing_list, name="briefing_list"),
    path("briefings/archive/", views.briefing_archive, name="briefing_archive"),
    path("briefings/rss/", views.briefing_rss, name="briefing_rss"),
    path("briefings/<slug:slug>/", views.briefing_detail, name="briefing_detail"),
    path("products/", views.products_list, name="products_list"),
    path("posts/", views.post_list, name="post_list"),
    path("posts/rss/", views.post_rss, name="post_rss"),
    path("posts/<slug:slug>/", views.post_detail, name="post_detail"),
    path("til/", views.til_list, name="til_list"),
    path("til/rss/", views.til_rss, name="til_rss"),
    path("til/<slug:slug>/", views.til_detail, name="til_detail"),
    path("feed/<slug:slug>/", views.feed_detail, name="feed_detail"),
    path("tags/<slug:slug>/", views.tag_detail, name="tag_detail"),
    path("search/", views.search, name="search"),
    path("about/", views.about, name="about"),
    path("uses/", views.uses_page, name="uses"),
    path("sponsor/", views.sponsor_page, name="sponsor_page"),
    path("subscribe/", views.subscribe, name="subscribe"),
    path("unsubscribe/<str:token>/", views.unsubscribe, name="unsubscribe"),
    path("inquire/", views.inquire, name="inquire"),
    path("go/sponsor/<int:pk>/", views.sponsor_click, name="sponsor_click"),
    path("go/product/<int:pk>/", views.product_click, name="product_click"),
    path("go/<slug:slug>/", views.referral_click, name="referral_click"),
    path("webhooks/github/", views.github_webhook, name="github_webhook"),
    path("webhooks/gumroad/", views.gumroad_webhook, name="gumroad_webhook"),
]
