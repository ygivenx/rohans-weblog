"""Tests for the posts, TIL and digests RSS feeds."""

import datetime
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from blog.models import TIL, BlogPost, Digest, Series
from blog.testing import TEST_STORAGES


@override_settings(STORAGES=TEST_STORAGES)
class RssFeedTests(TestCase):
    def _channel(self, name):
        response = self.client.get(reverse(f"blog:{name}"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/rss+xml; charset=utf-8")
        root = ET.fromstring(response.content)
        self.assertEqual(root.tag, "rss")
        return root.find("channel")

    def _titles(self, name):
        return [i.findtext("title") for i in self._channel(name).findall("item")]

    def _digest(self, series, title, **kwargs):
        kwargs.setdefault("status", Digest.STATUS_PUBLISHED)
        kwargs.setdefault("digest_date", datetime.date(2026, 12, 1))
        return Digest.objects.create(
            series=series, title=title, external_id=title, body_md="Body", **kwargs
        )

    def test_empty_feeds_are_valid(self):
        for name in ("post_rss", "til_rss", "digest_rss"):
            with self.subTest(name=name):
                self.assertEqual(self._titles(name), [])

    def test_post_feed_has_only_published_posts_newest_first(self):
        now = timezone.now()
        for title, days, published in (
            ("Older", 2, True),
            ("Newer", 1, True),
            ("Draft", 0, False),
        ):
            BlogPost.objects.create(
                title=title,
                content="Text",
                published_date=now - datetime.timedelta(days=days),
                is_published=published,
            )
        self.assertEqual(self._titles("post_rss"), ["Newer", "Older"])

    def test_post_item_fields(self):
        published = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
        BlogPost.objects.create(
            title="Tom & Jerry <3",
            slug="tom",
            content='**Bold** [about](/about/)\n\n`href="/raw"`',
            published_date=published,
            is_published=True,
        )
        item = self._channel("post_rss").find("item")
        self.assertEqual(item.findtext("title"), "Tom & Jerry <3")
        self.assertEqual(item.findtext("link"), "http://testserver/posts/tom/")
        self.assertEqual(item.findtext("guid"), "http://testserver/posts/tom/")
        self.assertEqual(parsedate_to_datetime(item.findtext("pubDate")), published)
        description = item.findtext("description")
        self.assertIn("<strong>Bold</strong>", description)
        self.assertIn('href="http://testserver/about/"', description)
        self.assertIn('href="/raw"', description)

    def test_post_without_published_date_uses_created_date(self):
        post = BlogPost.objects.create(title="Undated", content="x", is_published=True)
        item = self._channel("post_rss").find("item")
        self.assertEqual(
            parsedate_to_datetime(item.findtext("pubDate")),
            post.created_date.replace(microsecond=0),
        )

    def test_control_characters_do_not_break_the_xml(self):
        TIL.objects.create(title="Bell\x07", slug="bell", content="Form\x0cfeed")
        self.assertEqual(self._titles("til_rss"), ["Bell"])

    def test_til_feed_lists_entries_and_is_capped(self):
        for n in range(22):
            TIL.objects.create(title=f"TIL {n}", content="Text")
        items = self._channel("til_rss").findall("item")
        self.assertEqual(len(items), 20)
        self.assertEqual(items[0].findtext("title"), "TIL 21")
        self.assertEqual(items[0].findtext("link"), "http://testserver/til/til-21/")

    def test_digest_feed_excludes_drafts_and_inactive_series(self):
        active = Series.objects.create(slug="feed-active", name="Active")
        retired = Series.objects.create(
            slug="feed-retired", name="Retired", is_active=False
        )
        self._digest(active, "Public")
        self._digest(
            active,
            "Plain title",
            digest_date=datetime.date(2026, 12, 2),
            payload_json={"edition_headline": "Headline"},
        )
        self._digest(active, "Draft", status=Digest.STATUS_DRAFT)
        self._digest(retired, "Retired")

        self.assertEqual(self._titles("digest_rss"), ["Headline", "Public"])
        item = self._channel("digest_rss").find("item")
        self.assertEqual(
            item.findtext("link"), "http://testserver/digests/feed-active/2026-12-02/"
        )
        self.assertEqual(item.findtext("category"), "Active")

    def test_feeds_are_discoverable(self):
        home = self.client.get(reverse("blog:index"))
        for page, feed in (
            ("post_list", "post_rss"),
            ("til_list", "til_rss"),
            ("digest_index", "digest_rss"),
        ):
            url = reverse(f"blog:{feed}")
            with self.subTest(feed=feed):
                self.assertContains(
                    home, f'type="application/rss+xml" title="{self._label(feed)}"'
                )
                self.assertContains(
                    self.client.get(reverse(f"blog:{page}")),
                    f'<a href="{url}">RSS feed</a>',
                    html=True,
                )

    @staticmethod
    def _label(feed):
        return {
            "post_rss": "Writing",
            "til_rss": "Today I Learned",
            "digest_rss": "Digests",
        }[feed]
