import email.message
import hashlib
import hmac
import json
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from blog.briefings import (
    ingest_briefing_html,
    sanitize_briefing_html,
    sync_briefing_from_gmail,
)
from blog.models import DailyBriefing, FeedItem, ProductUpdate
from blog.product_updates import sync_gumroad_products
from blog.testing import TEST_STORAGES


def _github_sig(secret, body_bytes):
    digest = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


@override_settings(
    GITHUB_WEBHOOK_SECRET="test-secret",
    GITHUB_OWNER="acme",
    PRODUCTS_FEED_MIRROR=True,
    STORAGES=TEST_STORAGES,
)
class GitHubWebhookTests(TestCase):
    def _payload(self):
        return {
            "action": "published",
            "repository": {
                "name": "ml-platform",
                "owner": {"login": "acme"},
                "html_url": "https://github.com/acme/ml-platform",
            },
            "release": {
                "id": 12345,
                "name": "v1.2.3",
                "tag_name": "v1.2.3",
                "body": "Fixes and improvements.",
                "html_url": "https://github.com/acme/ml-platform/releases/tag/v1.2.3",
                "published_at": "2026-03-08T20:00:00Z",
            },
        }

    def test_github_webhook_creates_product_update_and_feed_item(self):
        payload = self._payload()
        body = json.dumps(payload).encode("utf-8")
        response = self.client.post(
            reverse("blog:github_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_GITHUB_EVENT="release",
            HTTP_X_HUB_SIGNATURE_256=_github_sig("test-secret", body),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(ProductUpdate.objects.count(), 1)
        self.assertEqual(FeedItem.objects.count(), 1)

        update = ProductUpdate.objects.get()
        self.assertEqual(update.source, "github")
        self.assertEqual(update.repo, "ml-platform")
        self.assertIsNotNone(update.mirrored_feed_item)

    def test_github_webhook_is_idempotent_for_same_release(self):
        payload = self._payload()
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "content_type": "application/json",
            "HTTP_X_GITHUB_EVENT": "release",
            "HTTP_X_HUB_SIGNATURE_256": _github_sig("test-secret", body),
        }

        self.client.post(reverse("blog:github_webhook"), data=body, **headers)
        self.client.post(reverse("blog:github_webhook"), data=body, **headers)

        self.assertEqual(ProductUpdate.objects.count(), 1)
        self.assertEqual(FeedItem.objects.count(), 1)

    def test_github_webhook_rejects_bad_signature(self):
        payload = self._payload()
        body = json.dumps(payload).encode("utf-8")
        response = self.client.post(
            reverse("blog:github_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_GITHUB_EVENT="release",
            HTTP_X_HUB_SIGNATURE_256="sha256=bad",
        )
        self.assertEqual(response.status_code, 403)


@override_settings(
    GUMROAD_ACCESS_TOKEN="gum-token",
    PRODUCTS_FEED_MIRROR=True,
    STORAGES=TEST_STORAGES,
)
class GumroadSyncTests(TestCase):
    @patch("blog.product_updates._fetch_gumroad_products")
    def test_sync_gumroad_products_creates_updates_and_feed_items(self, mock_fetch):
        mock_fetch.return_value = [
            {
                "id": "prod_1",
                "name": "Clinical Trial AI Starter",
                "description": "Templates and workflows for AI-enabled clinical trial ops.",
                "short_url": "https://gum.co/ctaistarter",
                "currency": "usd",
                "price": 4900,
                "published": True,
                "published_at": "2026-03-01T10:00:00Z",
            }
        ]

        stats = sync_gumroad_products()

        self.assertEqual(stats["created"], 1)
        self.assertEqual(ProductUpdate.objects.count(), 1)
        self.assertEqual(FeedItem.objects.count(), 1)
        update = ProductUpdate.objects.get()
        self.assertEqual(update.source, "gumroad")
        self.assertIn("USD", update.price)

    @patch("blog.product_updates._fetch_gumroad_products")
    def test_sync_command_runs(self, mock_fetch):
        mock_fetch.return_value = []
        call_command("sync_gumroad_products")
        self.assertEqual(ProductUpdate.objects.count(), 0)


@override_settings(STORAGES=TEST_STORAGES)
class ProductsPageTests(TestCase):
    def test_products_page_renders(self):
        ProductUpdate.objects.create(
            source="github",
            kind="release",
            external_id="r1",
            title="v0.1.0",
            summary="First release",
            url="https://github.com/acme/repo/releases/tag/v0.1.0",
            owner="acme",
            repo="repo",
            version="v0.1.0",
        )
        ProductUpdate.objects.create(
            source="gumroad",
            kind="product",
            external_id="g1",
            title="AI Health Toolkit",
            summary="A practical toolkit",
            url="https://gum.co/toolkit",
            price="USD 49.00",
        )

        response = self.client.get(reverse("blog:products_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "GitHub Releases")
        self.assertContains(response, "Gumroad Products")


SAMPLE_BRIEFING_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<title>Daily Intelligence Briefing • October 31, 2026</title>
<style>body { color: #111; }</style>
</head>
<body>
<header class="masthead">
<div class="masthead-meta">
<span>The Daily Intelligence Desk</span>
<span>Vol. XLIV • No. 304</span>
<span>Saturday, October 31, 2026</span>
</div>
</header>
<div class="signal-grid" id="execSummaryGrid">
<div class="signal-item">
<div class="signal-label">Genie 4 World Model</div>
<div class="signal-text">Google debuts Genie 4 and boots orbital TPUs.</div>
</div>
</div>
<div class="metric-strip">
<div class="metric-card accent-blue">
<div class="metric-value">92% vs. 21.3%</div>
<div class="metric-desc">API gross margin vs sub break-even</div>
</div>
</div>
<article class="briefing-card" id="card-1" data-section-name="Priority 1">
<div>
<span class="card-source-badge" title="lspace@mail.beehiiv.com">AINews</span>
<button type="button" class="card-listen-btn" data-listen-card="card-1">🔊 Listen</button>
<h3 class="card-headline">Anthropic Launches Claude Ultra</h3>
<p class="card-synthesis">Synthesis text.</p>
<div class="why-matters-box"><span class="why-matters-text">Unit economics matter.</span></div>
</div>
<div class="card-footer">
<a href="https://www.google.com/url?q=https://readwise.io/review/rohan9/123&amp;source=gmail" class="card-link">Read →</a>
<a href="https://mail.google.com/mail/?authuser=rohanmyself@gmail.com#all/thread-f:123" class="card-gmail-link">✉️ Email ↗</a>
</div>
</article>
<script>https://www.google.com/url?q=http://card.id&source=gmail = "card-1";</script>
<table>
<tbody>
<tr>
<td class="ledger-num">1</td>
<td><span class="ledger-pub-name">AINews</span><span class="ledger-sender-email">lspace@mail.beehiiv.com</span></td>
<td class="ledger-subject-cell"><a href="https://mail.google.com/mail/?authuser=rohanmyself@gmail.com#all/thread-f:123" target="_blank" rel="noopener noreferrer" class="ledger-link">Headline 1</a></td>
<td><a href="https://mail.google.com/mail/?authuser=rohanmyself@gmail.com#all/thread-f:123" class="ledger-verify-btn">View Email ↗</a> | <a href="https://x.com/claudeai/status/1" class="ledger-verify-btn">Web ↗</a></td>
</tr>
</tbody>
</table>
<footer class="footer">
<div class="footer-title">The Daily Intelligence Desk</div>
<p class="footer-text">Original footer text.</p>
<p class="footer-copy">Volume XLIV • Edition 302 • Sammamish, Washington • Saturday, October 31, 2026</p>
</footer>
</body>
</html>"""


@override_settings(
    GMAIL_USER="rohanmyself@gmail.com",
    GMAIL_APP_PASSWORD="app-password-16ch",
    BRIEFINGS_FEED_MIRROR=True,
    STORAGES=TEST_STORAGES,
)
class DailyBriefingTests(TestCase):
    def test_ingest_strips_emails_and_replaces_location(self):
        briefing, created = ingest_briefing_html(SAMPLE_BRIEFING_HTML)
        self.assertTrue(created)
        self.assertEqual(briefing.slug, "2026-10-31")
        self.assertEqual(briefing.signal_count, 1)
        self.assertNotIn("rohanmyself", briefing.sanitized_html)
        self.assertNotIn("mail.google.com", briefing.sanitized_html)
        self.assertNotIn("google.com/url", briefing.sanitized_html)
        self.assertNotIn("readwise.io/review", briefing.sanitized_html)
        self.assertIn('card.id = "card-1";', briefing.sanitized_html)
        self.assertNotIn("lspace@mail.beehiiv.com", briefing.sanitized_html)
        self.assertNotIn("Sammamish", briefing.sanitized_html)
        self.assertIn("Generated with ❤️ from Seattle, WA", briefing.sanitized_html)
        self.assertIn("card-share-btn", briefing.sanitized_html)
        self.assertIsNotNone(briefing.mirrored_feed_item)

        feed_resp = self.client.get(reverse("blog:index"))
        self.assertEqual(feed_resp.status_code, 200)
        self.assertNotContains(feed_resp, briefing.title)

    def test_sanitizer_keeps_code_after_gmail_redirect(self):
        raw = (
            "<script>const el = document.getElementById("
            "http://www.google.com/url?q=http://c.id&amp;sa=D&amp;source=editors&amp;usg=AOvVaw1-x_y);\n"
            "if (el) {}</script>"
        )
        out = sanitize_briefing_html(raw)
        self.assertIn("getElementById(c.id);", out)

    @patch("blog.briefings.imaplib.IMAP4_SSL")
    def test_sync_briefing_from_gmail_and_routes(self, mock_imap_cls):
        msg = email.message.EmailMessage()
        msg["Subject"] = "BRIEFING_AUTO_PUBLISH"
        msg["From"] = "rohanmyself@gmail.com"
        msg["To"] = "rohanmyself@gmail.com"
        msg.set_content(f"```html\n{SAMPLE_BRIEFING_HTML}\n```")
        raw_bytes = msg.as_bytes()

        mock_imap = MagicMock()
        mock_imap_cls.return_value = mock_imap
        mock_imap.select.return_value = ("OK", [b"1"])
        mock_imap.search.return_value = ("OK", [b"1"])
        mock_imap.fetch.return_value = ("OK", [(b"1 (RFC822)", raw_bytes)])

        stats = sync_briefing_from_gmail()
        self.assertEqual(stats["created"], 1)
        self.assertEqual(DailyBriefing.objects.count(), 1)
        mock_imap.select.assert_called_once_with('"[Gmail]/Drafts"')
        mock_imap.store.assert_called_once_with(b"1", "+FLAGS", "\\Deleted")

        list_resp = self.client.get(reverse("blog:briefing_list"))
        self.assertEqual(list_resp.status_code, 200)
        self.assertContains(list_resp, "Daily Intelligence Briefing")
        self.assertContains(list_resp, "Generated with ❤️ from Seattle, WA")
        self.assertContains(
            list_resp,
            'sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox"',
        )
        self.assertNotContains(list_resp, "allow-same-origin")

        archive_resp = self.client.get(reverse("blog:briefing_archive"))
        self.assertEqual(archive_resp.status_code, 200)
        self.assertContains(archive_resp, "Daily Intelligence Briefing")

        latest_resp = self.client.get(reverse("blog:briefing_latest"))
        self.assertEqual(latest_resp.status_code, 200)
        self.assertContains(latest_resp, "Generated with ❤️ from Seattle, WA")

        rss_resp = self.client.get(reverse("blog:briefing_rss"))
        self.assertEqual(rss_resp.status_code, 200)
        self.assertIn("application/rss+xml", rss_resp["Content-Type"])

    @patch("blog.briefings.imaplib.IMAP4_SSL")
    def test_sync_briefing_wraps_gmail_sanitized_html_fragment(self, mock_imap_cls):
        fragment = """
        <div>
            <div>
                <span>Vol. IV · No. 323 · Pacific Northwest Edition</span>
                <span>Thursday, November 19, 2026</span>
                <span>Sammamish, WA</span>
            </div>
            <h1>The Morning Intelligence Briefing</h1>
            <p>Curated summary of key ideas across AI, markets, systems, and global affairs.</p>
            <div>
                <div>All Sections (2)</div>
                <div>Theme: Light/Dark</div>
            </div>
            <div>
                <h2>Top Signal Today</h2>
                <ul>
                    <li><strong>Record $81.3B IPO:</strong> Anthropic priced at $83 per share.</li>
                    <li><strong>Gemini 4 Neon:</strong> Google DeepMind shipped Gemini 4 Neon.</li>
                </ul>
            </div>
            <h2>1. AI &amp; Frontier Tech</h2>
            <div>
                <h3>Gemini 4 Neon Launches</h3>
                <p>Detailed analysis of <a href="https://www.google.com/url?q=https://blog.google/ai&amp;source=gmail">Gemini 4 Neon</a> and agentic benchmarks across frontier evaluations.</p>
            </div>
            <h2>2. Markets &amp; Investing</h2>
            <div>
                <h3>Anthropic IPO Pricing</h3>
                <p>Anthropic raised $81.3B at $83 per share, setting a new global IPO record amid hyperscaler capex expansion.</p>
            </div>
        </div>
        """
        msg = email.message.EmailMessage()
        msg["Subject"] = "BRIEFING_AUTO_PUBLISH"
        msg["From"] = "rohanmyself@gmail.com"
        msg["To"] = "rohanmyself@gmail.com"
        msg["Date"] = "Thu, 19 Nov 2026 09:00:58 -0600"
        msg.add_alternative(fragment, subtype="html")
        raw_bytes = msg.as_bytes()

        mock_imap = MagicMock()
        mock_imap_cls.return_value = mock_imap
        mock_imap.select.return_value = ("OK", [b"1"])
        mock_imap.search.return_value = ("OK", [b"102"])
        mock_imap.fetch.return_value = ("OK", [(b"102 (RFC822)", raw_bytes)])

        stats = sync_briefing_from_gmail()
        self.assertEqual(stats["created"], 1)
        briefing = DailyBriefing.objects.get(slug="2026-11-19")
        self.assertEqual(briefing.signal_count, 2)
        self.assertIn("The Morning Intelligence Briefing", briefing.title)
        self.assertIn("Vol. IV · No. 323", briefing.edition_meta)
        self.assertIn("Record \\$81.3B IPO", briefing.executive_summary_md)
        self.assertIn("<!DOCTYPE html>", briefing.sanitized_html)
        self.assertIn("<style>", briefing.sanitized_html)
        self.assertIn("<script>", briefing.sanitized_html)
        self.assertIn('id="fb-pills"', briefing.sanitized_html)
        self.assertIn('href="https://blog.google/ai"', briefing.sanitized_html)
        self.assertNotIn("google.com/url", briefing.sanitized_html)
        self.assertNotIn("Sammamish", briefing.sanitized_html)
        self.assertIn("Generated with ❤️ from Seattle, WA", briefing.sanitized_html)

    @patch("blog.briefings.imaplib.IMAP4_SSL")
    def test_sync_briefing_extracts_html_attachment(self, mock_imap_cls):
        msg = email.message.EmailMessage()
        msg["Subject"] = "BRIEFING_AUTO_PUBLISH"
        msg["From"] = "rohanmyself@gmail.com"
        msg["To"] = "rohanmyself@gmail.com"
        msg.set_content("Attached briefing HTML.")
        msg.add_attachment(
            SAMPLE_BRIEFING_HTML.encode("utf-8"),
            maintype="text",
            subtype="html",
            filename="2026-10-31-briefing.html",
        )
        raw_bytes = msg.as_bytes()

        mock_imap = MagicMock()
        mock_imap_cls.return_value = mock_imap
        mock_imap.select.return_value = ("OK", [b"1"])
        mock_imap.search.return_value = ("OK", [b"103"])
        mock_imap.fetch.return_value = ("OK", [(b"103 (RFC822)", raw_bytes)])

        stats = sync_briefing_from_gmail()
        self.assertEqual(stats["created"], 1)
        self.assertTrue(DailyBriefing.objects.filter(slug="2026-10-31").exists())


@override_settings(STORAGES=TEST_STORAGES)
class MonetizationTests(TestCase):
    def test_subscribe_json_and_honeypot(self):
        resp = self.client.post(
            reverse("blog:subscribe"),
            {"email": "Reader@Example.com", "source": "digests"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        from .models import Subscriber

        self.assertTrue(
            Subscriber.objects.filter(
                email="reader@example.com", source="digests"
            ).exists()
        )

        # Invalid email returns 400
        bad = self.client.post(
            reverse("blog:subscribe"),
            {"email": "not-an-email"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(bad.status_code, 400)

        # Honeypot silently succeeds without creating a subscriber
        bot = self.client.post(
            reverse("blog:subscribe"),
            {"email": "bot@spam.example", "website": "https://spam.example"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(bot.status_code, 200)
        self.assertFalse(Subscriber.objects.filter(email="bot@spam.example").exists())

    def test_sponsor_slot_and_click_tracking(self):
        from .models import Sponsor

        sponsor = Sponsor.objects.create(
            name="Acme AI",
            tagline="Fast evals for production agents.",
            url="https://acme.example",
            cta_label="Try Acme",
            placement=Sponsor.PLACEMENT_DIGESTS,
            is_active=True,
        )
        resp = self.client.get(reverse("blog:digest_index"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Acme AI")
        self.assertContains(resp, "Fast evals for production agents.")

        click = self.client.get(reverse("blog:sponsor_click", args=[sponsor.pk]))
        self.assertEqual(click.status_code, 302)
        self.assertEqual(click["Location"], "https://acme.example?ref=rohansweblog.com")
        sponsor.refresh_from_db()
        self.assertEqual(sponsor.click_count, 1)

    def test_contextual_product_callout_on_post_detail(self):
        from .models import BlogPost

        ProductUpdate.objects.create(
            source="gumroad",
            kind="product",
            external_id="gum-1",
            title="Agent Eval Playbook",
            summary="Practical evaluation loops for LLM systems.",
            url="https://gumroad.example/playbook",
            price="$29",
            is_visible=True,
        )
        post = BlogPost.objects.create(
            title="Shipping reliable agents",
            slug="shipping-reliable-agents",
            content="Hello world.",
            is_published=True,
        )
        resp = self.client.get(reverse("blog:post_detail", args=[post.slug]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Agent Eval Playbook")
        self.assertContains(resp, "Get it on Gumroad")

    @override_settings(GUMROAD_WEBHOOK_TOKEN="secret-tok")
    @patch("blog.views.sync_gumroad_products")
    def test_gumroad_webhook_accepts_query_token(self, mock_sync):
        mock_sync.return_value = {"created": 1, "updated": 0, "total": 1}
        url = reverse("blog:gumroad_webhook")

        forbidden = self.client.post(f"{url}?token=wrong")
        self.assertEqual(forbidden.status_code, 403)

        ok = self.client.post(f"{url}?token=secret-tok", {"sale_id": "123"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["created"], 1)
        mock_sync.assert_called_once()

    def test_gumroad_summary_strips_html_embeds(self):
        from .product_updates import _gumroad_summary

        raw = (
            '<div class="tiptap__raw" data-title="FreeWispr 1.3.0">'
            '<div><iframe src="https://youtube.com/embed/abc"></iframe></div></div>'
            "<p>Fast local voice dictation &amp; transcription for macOS.</p>"
        )
        self.assertEqual(
            _gumroad_summary({"description": raw}),
            "Fast local voice dictation & transcription for macOS.",
        )

    def test_intake_schema_and_structured_morning_digest_enforcement(self):
        from .intake import create_agent_token
        from .models import Digest, Series

        schema_resp = self.client.get(reverse("blog:intake_schema_api"))
        self.assertEqual(schema_resp.status_code, 200)
        schema = schema_resp.json()
        self.assertEqual(schema["title"], "MorningDigestPayload")
        self.assertEqual(schema["properties"]["series"]["default"], "morning-digest")

        Series.objects.create(
            name="Morning Digest", slug="morning-digest", auto_publish=True
        )
        _, key = create_agent_token("stevens")
        headers = {"HTTP_AUTHORIZATION": f"Bearer {key}"}

        # Raw HTML in freeform body is rejected with HTTP 400
        bad_html = self.client.post(
            reverse("blog:intake_api"),
            data=json.dumps(
                {
                    "title": "Bad HTML",
                    "date": "2026-11-28",
                    "body": '<div style="color:red">nope</div>',
                }
            ),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(bad_html.status_code, 400)
        self.assertIn("raw HTML", bad_html.json()["error"])

        # Duplicate H1 in freeform body is rejected with HTTP 400
        bad_h1 = self.client.post(
            reverse("blog:intake_api"),
            data=json.dumps(
                {
                    "title": "Bad H1",
                    "date": "2026-11-28",
                    "body": "# Duplicate Title\n\nBody text.",
                }
            ),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(bad_h1.status_code, 400)

        # Structured sections payload defaults to morning-digest and compiles cleanly
        good = self.client.post(
            reverse("blog:intake_api"),
            data=json.dumps(
                {
                    "title": "Frontier Systems & Eval Loops",
                    "date": "2026-11-28",
                    "lede": "Two crisp sentences framing today's signals.",
                    "tags": ["ai", "systems"],
                    "tickers": [{"name": "NVDA", "value": "142.10", "change": "+1.8%"}],
                    "sections": [
                        {
                            "heading": "Model Releases",
                            "items": [
                                {
                                    "title": "New Eval Benchmark",
                                    "url": "https://example.com/eval",
                                    "summary": "A concise summary of the release.",
                                    "why_it_matters": "Raises the bar for agent reliability.",
                                    "deep_dive": "Methodology details go here.",
                                }
                            ],
                        }
                    ],
                }
            ),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(good.status_code, 201)
        data = good.json()
        self.assertEqual(data["series"], "morning-digest")
        # External agents can never publish directly, even when auto_publish=True
        self.assertEqual(data["status"], "draft")
        self.assertEqual(data["revision_state"], "pending")
        self.assertIsNone(data["url"])
        digest = Digest.objects.get(pk=data["id"])
        self.assertIn("## Model Releases", digest.body_md)
        self.assertIn(
            "### [New Eval Benchmark](https://example.com/eval)", digest.body_md
        )
        self.assertIn("> **Why it matters:** Raises the bar", digest.body_md)
        self.assertIn("<details>", digest.body_md)

        # Still hidden from public /digests/ until approved/published
        pre_pub = self.client.get(reverse("blog:digest_index"))
        self.assertNotContains(pre_pub, "Morning Digest")

        from .intake import publish_digest

        publish_digest(digest)

        # Unified /digests/ page lists Morning Digest without duplicate Daily Intelligence Briefing
        index_resp = self.client.get(reverse("blog:digest_index"))
        self.assertEqual(index_resp.status_code, 200)
        self.assertContains(index_resp, "Morning Digest")
        self.assertNotContains(index_resp, "Daily Intelligence Briefing")

    @patch("blog.views.fetch_newsletters_from_gmail")
    def test_newsletter_email_parser_and_api(self, mock_fetch):
        import email as py_email

        from .intake import create_agent_token, parse_newsletter_email

        raw_msg = py_email.message_from_string(
            "From: Stratechery <ben@stratechery.example>\r\n"
            "Subject: AI Infrastructure Economics\r\n"
            "Date: Fri, 27 Nov 2026 08:00:00 -0800\r\n"
            "MIME-Version: 1.0\r\n"
            "Content-Type: text/html; charset=utf-8\r\n\r\n"
            "<html><head><style>body{color:red}</style></head><body>"
            "<h1>AI Infrastructure</h1>"
            "<p>Read the <a href='https://example.com/essay'>full essay</a>.</p>"
            "</body></html>"
        )
        parsed = parse_newsletter_email(raw_msg)
        self.assertEqual(parsed["subject"], "AI Infrastructure Economics")
        self.assertEqual(parsed["sender"], "Stratechery")
        self.assertIn("full essay", parsed["body"])
        self.assertNotIn("color:red", parsed["body"])
        self.assertIn("https://example.com/essay", parsed["links"])

        # Endpoint requires valid AgentToken
        unauth = self.client.get(reverse("blog:newsletters_api"))
        self.assertEqual(unauth.status_code, 401)

        _, key = create_agent_token("muse")
        mock_fetch.return_value = {
            "checked": True,
            "label": "Newsletters",
            "newsletters": [parsed],
        }
        authed = self.client.get(
            reverse("blog:newsletters_api") + "?days=1&unseen=1",
            HTTP_AUTHORIZATION=f"Bearer {key}",
        )
        self.assertEqual(authed.status_code, 200)
        self.assertEqual(len(authed.json()["newsletters"]), 1)
        mock_fetch.assert_called_once_with(
            label=None, since_days=1, unseen_only=True, limit=20
        )

    @patch("blog.morning_digest.synthesize_with_openai")
    @patch("blog.morning_digest._http_post_json_with_backoff")
    @patch("blog.morning_digest.fetch_newsletters_from_gmail")
    def test_morning_digest_jev_triage_dedupe_and_grounding(
        self, mock_fetch, mock_jev, mock_openai
    ):
        from datetime import timedelta

        from django.utils import timezone

        from rohans_weblog.jev import JEV_MODEL

        from .models import Digest, NewsletterEmail, Series
        from .morning_digest import (
            enforce_grounded_urls,
            prepare_story_text,
            run_morning_digest_pipeline,
        )

        today_date = timezone.now().date()
        today_iso = today_date.isoformat()
        tomorrow_iso = (today_date + timedelta(days=1)).isoformat()

        Series.objects.create(
            name="Morning Digest", slug="morning-digest", auto_publish=False
        )

        # Two newsletters link the same canonical URL (with different utm params) + one low-signal ad
        mock_fetch.return_value = {
            "checked": True,
            "label": "Newsletters",
            "newsletters": [
                {
                    "id": "m1",
                    "date": today_iso,
                    "sender": "Interconnects",
                    "sender_email": "n@interconnects.ai",
                    "subject": "RLVR Scaling Laws",
                    "body": "Detailed technical breakdown of RLVR scaling.",
                    "links": ["https://example.com/rlvr?utm_source=a"],
                },
                {
                    "id": "m2",
                    "date": today_iso,
                    "sender": "Import AI",
                    "sender_email": "n@importai.net",
                    "subject": "RLVR Scaling Laws recap",
                    "body": "Second newsletter covering the same RLVR paper.",
                    "links": ["https://www.example.com/rlvr/?ref=b"],
                },
                {
                    "id": "m3",
                    "date": today_iso,
                    "sender": "Promo Co",
                    "sender_email": "ads@promo.example",
                    "subject": "50% off webinar!",
                    "body": "Buy our webinar ticket today.",
                    "links": ["https://promo.example/buy"],
                },
            ],
        }

        def fake_jev(endpoint, payload, **kwargs):
            self.assertEqual(payload["model"], JEV_MODEL)
            promo = "Promo" in payload["state"]["sender"]
            return {
                "answers": {
                    "signal": {"noul": 0.12 if promo else 0.92},
                    "novelty": {"noul": 0.1 if promo else 0.88},
                    "section": {"choice": "finance" if promo else "ai"},
                    "depth": {"choice": "brief" if promo else "feature"},
                }
            }

        mock_jev.side_effect = fake_jev
        mock_openai.return_value = {
            "title": "RLVR Scaling & Verification Gains",
            "lede": "New empirical work shows verifier quality drives post-training scaling.",
            "tags": ["ai", "rl"],
            "sections": [
                {
                    "heading": "AI",
                    "items": [
                        {
                            "title": "RLVR Scaling Laws",
                            "url": "https://example.com/rlvr?utm_source=a",
                            "summary": "Empirical scaling curves for verifiable rewards.",
                            "why_it_matters": "Shifts focus toward verifier design.",
                            "deep_dive": "",
                        }
                    ],
                }
            ],
            "through_line": "Verification quality is replacing brute-force scale.",
        }

        with patch.dict("os.environ", {"JEV_API_KEY": "jev-test-key"}):
            result = run_morning_digest_pipeline(since_days=1, digest_date=today_iso)

        self.assertEqual(result["status"], "submitted")
        from research.models import ResearchRun

        run = ResearchRun.objects.get(pk=result["run_id"])
        self.assertEqual(run.revision.pk, result["revision_id"])
        self.assertEqual(run.findings.filter(selected=True).count(), 1)
        self.assertNotIn("body", run.findings.first().evidence)
        self.assertEqual(
            run.findings.get(selected=True).evidence["jev_model"], JEV_MODEL
        )
        self.assertEqual(NewsletterEmail.objects.filter(jev_model=JEV_MODEL).count(), 2)
        self.assertEqual(result["sync"]["created"], 3)
        self.assertEqual(result["candidates"], 2)  # m1 + m2 merged into 1
        self.assertEqual(result["selected"], 1)  # promo filtered out by Jev
        self.assertTrue(result["jev_used"])
        self.assertEqual(result["jev_called"], 2)
        digest = Digest.objects.get(pk=result["digest_id"])
        self.assertEqual(digest.status, Digest.STATUS_DRAFT)
        self.assertEqual(
            digest.title,
            f"Morning Digest \u2014 {today_date.strftime('%B')} {today_date.day}, {today_date.year}",
        )
        self.assertIn("## AI", digest.body_md)
        self.assertIn("## The through-line", digest.body_md)

        # A model upgrade does not automatically spend requests on cached scores.
        NewsletterEmail.objects.filter(jev_model=JEV_MODEL).update(
            jev_model="jev-1.14.0"
        )
        mock_jev.reset_mock()
        with patch.dict("os.environ", {"JEV_API_KEY": "jev-test-key"}):
            res2 = run_morning_digest_pipeline(
                since_days=1, digest_date=tomorrow_iso, sync_gmail=False, dry_run=True
            )
            rerun = run_morning_digest_pipeline(digest_date=today_iso, sync_gmail=False)
        self.assertEqual(res2["jev_called"], 0)
        mock_jev.assert_not_called()
        cached_run = ResearchRun.objects.get(pk=rerun["run_id"])
        self.assertEqual(
            cached_run.findings.get(selected=True).evidence["jev_model"], "jev-1.14.0"
        )

        # URL grounding strips hallucinated URLs
        grounded = enforce_grounded_urls(
            {
                "sections": [
                    {
                        "heading": "Test",
                        "items": [
                            {
                                "title": "Hallucinated",
                                "url": "https://evil.example/fake",
                            }
                        ],
                    }
                ]
            },
            ["https://example.com/rlvr?utm_source=a"],
        )
        self.assertEqual(grounded["sections"][0]["items"][0]["url"], "")

        # Long essays keep opening + structural highlights + closing conclusion
        long_essay = (
            " ".join(["intro"] * 900)
            + "\n## Key Finding 42%\n"
            + " ".join(["middle"] * 1500)
            + "\n"
            + " ".join(["conclusion"] * 600)
        )
        prepared = prepare_story_text(long_essay, max_words=2500)
        self.assertIn("intro", prepared)
        self.assertIn("## Key Finding 42%", prepared)
        self.assertIn("conclusion", prepared)

    def test_weekly_art_gallery_rotation_and_assets_exist(self):
        from pathlib import Path
        from .art_gallery import ARTWORK_CATALOG, get_featured_artwork

        static_root = Path(__file__).resolve().parent / "static"
        for item in ARTWORK_CATALOG:
            self.assertTrue(item["artist"])
            self.assertTrue(item["title"])
            self.assertTrue(item["year"])
            self.assertTrue(item["collection"])
            self.assertTrue(
                (static_root / item["static_path"]).exists(),
                f"Missing plate file: {item['static_path']}",
            )

        w1 = get_featured_artwork("2026-11-28")
        self.assertEqual(w1["artist"], "Gustav Klimt")
        self.assertIn("Church in Cassone", w1["title"])
        self.assertEqual(w1["week_in_residency"], 1)

        w2 = get_featured_artwork("2026-12-05")
        self.assertEqual(w2["artist"], "Gustav Klimt")
        self.assertIn("The Kiss", w2["title"])
        self.assertEqual(w2["week_in_residency"], 2)

        w5 = get_featured_artwork("2026-12-26")
        self.assertEqual(w5["artist"], "Claude Monet")
        self.assertEqual(w5["week_in_residency"], 1)

    def test_tracking_url_sanitization_and_editorial_depth_budget(self):
        from .intake import (
            clean_body,
            clean_public_url,
            is_junk_newsletter_url,
            is_tracking_redirect_url,
        )
        from .morning_digest import (
            Candidate,
            OPENAI_DIGEST_SCHEMA,
            enforce_grounded_urls,
            select_candidates_with_runner_ups,
        )

        # OpenAI strict JSON schema invariant: every object has additionalProperties=False and all props required
        def check_strict(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(node.get("additionalProperties"), False)
                    props = set((node.get("properties") or {}).keys())
                    req = set(node.get("required") or [])
                    self.assertEqual(props, req)
                for v in node.values():
                    check_strict(v)
            elif isinstance(node, list):
                for v in node:
                    check_strict(v)

        check_strict(OPENAI_DIGEST_SCHEMA)

        sub_redir = "https://substack.com/redirect/abc-123?j=eyJ1IjoiMW5pcjkifQ.sig"
        self.assertTrue(is_tracking_redirect_url(sub_redir))
        self.assertNotIn("substack.com/redirect", clean_body(f"Read {sub_redir} now"))
        self.assertTrue(is_junk_newsletter_url("https://example.com/unsubscribe?id=1"))
        self.assertEqual(
            clean_public_url("https://example.com/p/essay?utm_source=x&j=secret&id=42"),
            "https://example.com/p/essay?id=42",
        )

        # Grounding guard strips tracking redirects even if mistakenly passed in allowed_urls
        payload = {
            "sections": [
                {
                    "heading": "AI",
                    "items": [
                        {
                            "title": "Test",
                            "url": sub_redir,
                            "sources": [
                                {"name": "Substack", "url": sub_redir},
                                {"name": "Clean", "url": "https://example.com/post"},
                            ],
                        }
                    ],
                }
            ]
        }
        grounded = enforce_grounded_urls(
            payload, [sub_redir, "https://example.com/post"]
        )
        item = grounded["sections"][0]["items"][0]
        self.assertEqual(item["url"], "")
        self.assertEqual(item["sources"][0]["url"], "")
        self.assertEqual(item["sources"][1]["url"], "https://example.com/post")

        # Feature budget caps features <= 4 across sections and populates runner-ups
        cands = []
        sections = [
            "ai",
            "ai",
            "ai",
            "finance",
            "finance",
            "politics",
            "politics",
            "science",
            "science",
            "self_help",
            "ai",
            "finance",
        ]
        for i, sec in enumerate(sections):
            cands.append(
                Candidate(
                    id=f"c{i}",
                    date="2026-11-28",
                    sender=f"Pub {i}",
                    sender_email=f"p{i}@example.com",
                    subject=f"Story {i}",
                    body="Substantive content",
                    links=[f"https://example.com/story-{i}"],
                    p_signal=0.95 - i * 0.01,
                    p_novelty=0.90 - i * 0.01,
                    section=sec,
                    depth="feature",
                )
            )
        selected, runner_ups = select_candidates_with_runner_ups(cands, max_items=9)
        self.assertEqual(len(selected), 9)
        self.assertTrue(len(runner_ups) >= 1)
        features = [c for c in selected if c.depth == "feature"]
        briefs = [c for c in selected if c.depth == "brief"]
        self.assertLessEqual(len(features), 4)
        self.assertGreaterEqual(len(briefs), 5)
        self.assertEqual(sum(1 for c in selected if c.is_lead), 1)
        self.assertIn("self_help", {c.section for c in selected})

    def test_self_help_section_is_reserved_and_not_starved_by_news_beats(self):
        from .intake import _section_theme_key
        from .morning_digest import (
            Candidate,
            _build_synthesis_messages,
            select_candidates_with_runner_ups,
        )

        # 10 high-scoring breaking-news stories across AI/Finance/Politics/Science
        # plus 1 thoughtful Self-help essay (0.58 signal, 0.50 novelty) and 1 promo (0.28)
        cands = []
        news_sections = [
            "ai",
            "ai",
            "ai",
            "finance",
            "finance",
            "finance",
            "politics",
            "politics",
            "science",
            "science",
        ]
        for i, sec in enumerate(news_sections):
            cands.append(
                Candidate(
                    id=f"news-{i}",
                    date="2026-12-02",
                    sender=f"News {i}",
                    sender_email=f"news{i}@example.com",
                    subject=f"Breaking {sec} #{i}",
                    body="Breaking update with numbers.",
                    links=[f"https://example.com/news-{i}"],
                    p_signal=0.95 - i * 0.01,
                    p_novelty=0.92 - i * 0.01,
                    section=sec,
                )
            )
        good_self_help = Candidate(
            id="sh-good",
            date="2026-12-02",
            sender="Daybreak Health",
            sender_email="hello@daybreak.example",
            subject="Why brain fog shows up with normal labs",
            body="Evidence-based clinical breakdown for everyday health.",
            links=["https://daybreak.example/brain-fog"],
            p_signal=0.58,
            p_novelty=0.50,
            section="self_help",
        )
        promo_self_help = Candidate(
            id="sh-promo",
            date="2026-12-02",
            sender="Course Guru",
            sender_email="sales@guru.example",
            subject="Last chance 50% off productivity bootcamp!",
            body="Buy now before midnight.",
            links=["https://guru.example/sale"],
            p_signal=0.28,
            p_novelty=0.15,
            section="self_help",
        )
        cands.extend([good_self_help, promo_self_help])

        selected, _ = select_candidates_with_runner_ups(cands, max_items=9)
        selected_ids = {c.id for c in selected}
        self.assertEqual(len(selected), 9)
        self.assertIn("sh-good", selected_ids)
        self.assertNotIn("sh-promo", selected_ids)
        self.assertEqual(
            {c.section for c in selected},
            {"ai", "finance", "politics", "self_help", "science"},
        )

        # Synthesis prompt keeps Self-help explicit and theme mapping covers all variants
        msgs = _build_synthesis_messages(selected, "2026-12-02")
        self.assertIn("SELF-HELP SECTION", msgs[0]["content"])
        self.assertIn('"section_heading": "Self-help"', msgs[1]["content"])
        self.assertEqual(_section_theme_key("Self-help"), "self-help")
        self.assertEqual(_section_theme_key("self_help"), "self-help")
        self.assertEqual(_section_theme_key("Personal growth"), "self-help")

    def test_magazine_digest_renders_klimt_plate_charts_and_edition_continuity(self):
        from datetime import date

        from .intake import submit_digest
        from .models import Digest, Series
        from .morning_digest import next_edition_number

        series = Series.objects.create(
            name="Morning Digest", slug="morning-digest", auto_publish=True
        )
        # Seed Nov 27 as Edition No. 58 in body_md to verify sequential continuity -> 59
        Digest.objects.create(
            series=series,
            external_id="2026-11-27",
            title="Morning Digest — November 27, 2026",
            digest_date=date(2026, 11, 27),
            body_md="# Morning Digest — November 27, 2026 (Edition No. 58)\n\nBody.",
            status=Digest.STATUS_PUBLISHED,
        )
        self.assertEqual(next_edition_number("morning-digest", "2026-11-28"), 59)

        digest, created = submit_digest(
            series=series,
            title="Morning Digest — November 28, 2026",
            digest_date="2026-11-28",
            edition_headline="Trainium3 Challenges Nvidia on Margin and Lean Checks Riemann",
            edition_number=59,
            lede="Inference economics are shifting from peak FLOPs to margin per token.",
            ticker_label="Markets — Fri Nov 27 close",
            tickers=[
                {"name": "S&P 500", "value": "7,297.49", "change": "+1.6%"},
                {"name": "10-Year", "value": "4.94%", "change": "+2.4bp"},
            ],
            tags=["ai", "semiconductors"],
            sections=[
                {
                    "heading": "AI",
                    "dek": "Margin per token beats peak FLOPs.",
                    "items": [
                        {
                            "kicker": "The Lead · Inference Economics",
                            "depth": "feature",
                            "is_lead": True,
                            "title": "Trainium3 Makes Its Case on Margin, Not Peak Compute",
                            "dek": "AWS's custom silicon leads GB300 on gross margin in agent replays.",
                            "url": "https://inferencex.semianalysis.com/infx/inference/glm-5-3",
                            "paragraphs": [
                                "SemiAnalysis replayed coding-agent sessions at 135 tokens per second per user.",
                                "Trainium3 with vLLM delivered a 73.5% gross margin against 53% for GB300.",
                            ],
                            "pull_quote": {
                                "text": "Bandwidth per dollar beat raw FP4 FLOPs.",
                                "attribution": "SemiAnalysis",
                            },
                            "why_it_matters": "Inference buyers care about cost per usable token, not peak specs.",
                            "deep_dive": "Prefill latency remains compute-bound, while decode tracks HBM bandwidth.",
                            "sources": [
                                {
                                    "name": "SemiAnalysis",
                                    "url": "https://inferencex.semianalysis.com/infx/inference/glm-5-3",
                                }
                            ],
                            "chart": {
                                "title": "Gross margin at 135 tok/s per user",
                                "subtitle": "Coding-agent replay under 60% fleet utilization",
                                "source": "SemiAnalysis",
                                "bars": [
                                    {
                                        "label": "Trainium3 (vLLM)",
                                        "value": 73.5,
                                        "display": "73.5%",
                                        "highlight": True,
                                    },
                                    {
                                        "label": "GB300 (SGLang)",
                                        "value": 53.0,
                                        "display": "53.0%",
                                        "highlight": False,
                                    },
                                ],
                            },
                        },
                        {
                            "kicker": "Model Watch",
                            "depth": "brief",
                            "title": "Inkling 2 Mini Quants Fit in 8 GB",
                            "url": "https://kaitchup.substack.com/p/inkling-2-mini",
                            "paragraphs": [
                                "Chimachima Q2_K_XS logged mean KLD of 0.0367 across 192 long-context samples."
                            ],
                            "why_it_matters": "Agent reliability is now the deciding bar for 2-bit quants.",
                            "sources": [
                                {
                                    "name": "The Kaitchup",
                                    "url": "https://kaitchup.substack.com/p/inkling-2-mini",
                                }
                            ],
                        },
                    ],
                }
            ],
            also_in_inbox=[
                {
                    "sender": "Stratechery",
                    "title": "AI Chips and Margins",
                    "url": "https://stratechery.com/2026/ai-chips/",
                }
            ],
            through_line="From 73.5% Trainium3 margins to 8 GB quants, efficiency beats brute scale.",
            source="gmail",
            strict=True,
        )
        self.assertTrue(created)
        self.assertEqual(digest.payload_json["edition_number"], 59)

        resp = self.client.get(digest.get_absolute_url())
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp, "Trainium3 Challenges Nvidia on Margin and Lean Checks Riemann"
        )
        self.assertContains(resp, "Edition No. 59")
        self.assertContains(resp, "Gustav Klimt")
        self.assertContains(resp, "Church in Cassone (Landscape with Cypresses)")
        self.assertContains(resp, "Plate of the Week")
        self.assertContains(resp, "Gross margin at 135 tok/s per user")
        self.assertContains(resp, "SemiAnalysis")
        self.assertContains(resp, "Also in this morning")
        self.assertContains(resp, "The through-line")
        self.assertNotContains(resp, "substack.com/redirect")

        # Archive listing displays edition_headline
        series_resp = self.client.get(series.get_absolute_url())
        self.assertEqual(series_resp.status_code, 200)
        self.assertContains(
            series_resp, "Trainium3 Challenges Nvidia on Margin and Lean Checks Riemann"
        )

    def test_newsletter_post_url_html_anchors_and_outlet_mismatch_guard(self):
        import base64
        import email as py_email

        from .intake import parse_newsletter_email
        from .morning_digest import (
            Candidate,
            _build_also_in_inbox,
            enforce_grounded_urls,
        )

        # Substack redirect/2 encoding a /subscribe URL should be dropped as junk
        sub_b64 = base64.urlsafe_b64encode(
            b'{"e":"https://www.noahpinion.blog/subscribe?utm_source=email"}'
        ).decode()
        raw_msg = py_email.message_from_string(
            "From: Noahpinion <noahpinion@substack.com>\r\n"
            "Subject: The coming age of sodium-ion batteries\r\n"
            "Date: Fri, 27 Nov 2026 08:00:00 -0800\r\n"
            "List-Post: <https://www.noahpinion.blog/p/the-coming-age-of-sodium-ion-batteries>\r\n"
            "MIME-Version: 1.0\r\n"
            'Content-Type: multipart/alternative; boundary="bnd"\r\n\r\n'
            "--bnd\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n\r\n"
            "View this post on the web at https://www.noahpinion.blog/p/the-coming-age-of-sodium-ion-batteries\r\n\r\n"
            + (
                "Substantive analysis of grid storage economics and sodium-ion cells. "
                * 6
            )
            + "\r\n--bnd\r\n"
            "Content-Type: text/html; charset=utf-8\r\n\r\n"
            f"<html><body><a href='https://substack.com/redirect/2/{sub_b64}'>Subscribe</a>"
            "<p>See <a href='https://earthenergylog.com/articles/lfp-vs-sodium-ion-2026?utm_source=x'>"
            "Earth Energy Log cost breakdown</a>.</p></body></html>\r\n"
            "--bnd--\r\n"
        )
        parsed = parse_newsletter_email(raw_msg)
        self.assertEqual(
            parsed["post_url"],
            "https://www.noahpinion.blog/p/the-coming-age-of-sodium-ion-batteries",
        )
        # HTML cited link extracted with anchor label even though text/plain >= 120 chars
        self.assertIn(
            "https://earthenergylog.com/articles/lfp-vs-sodium-ion-2026",
            parsed["links"],
        )
        self.assertEqual(
            parsed["link_anchors"][
                "https://earthenergylog.com/articles/lfp-vs-sodium-ion-2026"
            ],
            "Earth Energy Log cost breakdown",
        )
        # Subscribe redirect/2 dropped
        self.assertFalse(any("subscribe" in u for u in parsed["links"]))

        # Inbox rows use ONLY post_url, never random body citations
        inbox_rows = _build_also_in_inbox(
            [
                Candidate(
                    id="r1",
                    date="2026-11-28",
                    sender="Dwarkesh Patel",
                    sender_email="d@dwarkesh.com",
                    subject="Daniel Kokotajlo & Ege Erdil",
                    body="...",
                    post_url="https://www.dwarkesh.com/p/daniel-kokotajlo-ege-erdil",
                    links=["https://www.dwarkesh.com/p/unrelated-old-episode"],
                ),
                Candidate(
                    id="r2",
                    date="2026-11-28",
                    sender="Chartsarefun",
                    sender_email="a@chartsarefun.com",
                    subject="Weekend Chart Patterns",
                    body="...",
                    post_url="",
                    links=["https://www.bbc.com/news/articles/unrelated"],
                ),
            ]
        )
        self.assertEqual(
            inbox_rows[0]["url"],
            "https://www.dwarkesh.com/p/daniel-kokotajlo-ege-erdil",
        )
        self.assertEqual(inbox_rows[1]["url"], "")

        # Outlet mismatch guard clears wrong-domain links on major outlets
        checked = enforce_grounded_urls(
            {
                "sections": [
                    {
                        "heading": "Science",
                        "items": [
                            {
                                "title": "Pig kidney milestone",
                                "url": "https://www.notboring.co/p/weekly-dose-of-optimism-221",
                                "sources": [
                                    {
                                        "name": "Not Boring",
                                        "url": "https://www.notboring.co/p/weekly-dose-of-optimism-221",
                                    },
                                    {
                                        "name": "The New York Times",
                                        "url": "https://www.notboring.co/p/weekly-dose-of-optimism-221",
                                    },
                                    {
                                        "name": "Reuters",
                                        "url": "https://www.reuters.com/business/test/",
                                    },
                                ],
                            }
                        ],
                    }
                ]
            },
            [
                "https://www.notboring.co/p/weekly-dose-of-optimism-221",
                "https://www.reuters.com/business/test/",
            ],
        )
        srcs = checked["sections"][0]["items"][0]["sources"]
        self.assertEqual(
            srcs[0]["url"],
            "https://www.notboring.co/p/weekly-dose-of-optimism-221",
        )
        self.assertEqual(srcs[1]["url"], "")  # NYT cannot link to notboring.co
        self.assertEqual(srcs[2]["url"], "https://www.reuters.com/business/test/")

    def test_morning_digest_scheduler_never_skips_day_on_subsecond_wakeup(self):
        from datetime import datetime, timezone as dt_timezone

        from blog.management.commands.run_morning_digest_scheduler import (
            MAX_SLEEP_SECONDS,
            _seconds_until_next_run,
        )

        # Just before 14:00:00 UTC -> wakes past 14:00:05 UTC, never sleeps 24h
        just_before = datetime(2026, 11, 30, 13, 59, 59, 800000, tzinfo=dt_timezone.utc)
        wait_before = _seconds_until_next_run(14, now=just_before, already_exists=False)
        self.assertGreaterEqual(wait_before, 6)
        self.assertLessEqual(wait_before, 10)

        # Just past 14:00:00 UTC when today's digest still does not exist -> short retry, never 24h
        just_after = datetime(2026, 11, 30, 14, 0, 0, 50000, tzinfo=dt_timezone.utc)
        wait_missing = _seconds_until_next_run(14, now=just_after, already_exists=False)
        self.assertEqual(wait_missing, 60)

        # Already published today -> caps sleep at heartbeat interval
        wait_done = _seconds_until_next_run(14, now=just_after, already_exists=True)
        self.assertEqual(wait_done, MAX_SLEEP_SECONDS)


@override_settings(STORAGES=TEST_STORAGES)
class StaffAuthCheckTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        User = get_user_model()
        self.regular_user = User.objects.create_user(
            username="reader", password="password123"
        )
        self.staff_only_user = User.objects.create_user(
            username="editor", password="password123", is_staff=True
        )
        self.inactive_superuser = User.objects.create_superuser(
            username="retired-admin",
            email="retired@example.com",
            password="password123",
            is_active=False,
        )
        self.superuser = User.objects.create_superuser(
            username="owner",
            email="owner@example.com",
            password="password123",
        )

    def test_anonymous_user_gets_401(self):
        resp = self.client.get(reverse("staff_auth_check"))
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp["Cache-Control"], "no-store")

    def test_regular_and_staff_non_superuser_get_401(self):
        self.client.force_login(self.regular_user)
        resp = self.client.get(reverse("staff_auth_check"))
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp["Cache-Control"], "no-store")

        self.client.force_login(self.staff_only_user)
        resp = self.client.get(reverse("staff_auth_check"))
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp["Cache-Control"], "no-store")

    def test_inactive_superuser_gets_401(self):
        self.client.force_login(self.inactive_superuser)
        resp = self.client.get(reverse("staff_auth_check"))
        self.assertEqual(resp.status_code, 401)

    def test_active_superuser_gets_204(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("staff_auth_check"))
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp["Cache-Control"], "no-store")

    def test_post_method_not_allowed(self):
        self.client.force_login(self.superuser)
        resp = self.client.post(reverse("staff_auth_check"))
        self.assertEqual(resp.status_code, 405)


class DaguDagConfigTests(TestCase):
    EXPECTED_DAGS = (
        "morning-digest.yaml",
        "github-weekly-roundup.yaml",
        "healthcare-ai-digest.yaml",
        "hackerstack-daily.yaml",
        "sync-gumroad.yaml",
        "sync-briefing-email.yaml",
        "postgres-backup.yaml",
        "send-digest-emails.yaml",
    )

    def test_all_expected_dags_are_well_formed(self):
        import yaml
        from django.conf import settings
        from hackerstack.daily import STEP_NAMES

        dags_dir = settings.BASE_DIR / "dags"
        self.assertTrue(dags_dir.is_dir())

        for filename in self.EXPECTED_DAGS:
            path = dags_dir / filename
            self.assertTrue(path.is_file(), f"Missing DAG file: {filename}")
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)
            self.assertTrue(data.get("schedule"), f"Missing schedule in {filename}")
            self.assertEqual(data.get("working_dir"), "/app")
            self.assertEqual(data.get("max_active_runs"), 1)
            self.assertTrue(data.get("catchup_window"))
            self.assertTrue(data.get("env"), f"Missing explicit env in {filename}")
            secrets = data.get("secrets") or []
            self.assertTrue(secrets, f"Missing explicit secrets in {filename}")
            for secret in secrets:
                self.assertEqual(secret.get("provider"), "env")
                self.assertTrue(secret.get("name") and secret.get("key"))
            steps = data.get("steps") or []
            self.assertTrue(steps, f"No steps defined in {filename}")
            for step in steps:
                self.assertIn("run", step, f"Step missing 'run' in {filename}: {step}")
                self.assertNotIn(
                    "command",
                    step,
                    f"Step uses deprecated 'command' key in {filename}: {step}",
                )

        hs = yaml.safe_load(
            (dags_dir / "hackerstack-daily.yaml").read_text(encoding="utf-8")
        )
        step_names = [s["name"] for s in hs["steps"]]
        for expected_step in STEP_NAMES:
            self.assertIn(expected_step, step_names)

    def test_morning_digest_verify_step_matches_digest_model(self):
        from datetime import date
        import yaml
        from django.conf import settings
        from blog.models import Digest, Series

        series, _ = Series.objects.get_or_create(
            slug="morning-digest", defaults={"name": "Morning Digest"}
        )
        d = Digest.objects.create(
            series=series,
            external_id="2026-12-01",
            title="Test Edition",
            digest_date=date(2026, 12, 1),
            body_md="body",
            payload_json={"edition_number": 62},
            status=Digest.STATUS_PUBLISHED,
        )
        md = yaml.safe_load(
            (settings.BASE_DIR / "dags" / "morning-digest.yaml").read_text(
                encoding="utf-8"
            )
        )
        verify_step = next(s for s in md["steps"] if s["name"] == "verify")
        self.assertIn("digest_date", verify_step["run"])
        self.assertIn("get_absolute_url", verify_step["run"])

        hc = yaml.safe_load(
            (settings.BASE_DIR / "dags" / "healthcare-ai-digest.yaml").read_text(
                encoding="utf-8"
            )
        )
        hc_gen = next(s for s in hc["steps"] if s["name"] == "generate")
        hc_verify = next(s for s in hc["steps"] if s["name"] == "verify")
        self.assertIn("generate_medical_digest", hc_gen["run"])
        self.assertIn("verify_medical_digest_edition", hc_verify["run"])
        self.assertNotIn("issue_number", verify_step["run"])
        self.assertNotIn("is_published", verify_step["run"])
        self.assertEqual(d.payload_json["edition_number"], 62)
        self.assertEqual(d.status, Digest.STATUS_PUBLISHED)


@override_settings(STORAGES=TEST_STORAGES)
class AnalyticsAndReferralTests(TestCase):
    def test_referrer_policy_header_and_add_ref_param(self):
        from blog.utils import add_ref_param

        resp = self.client.get(reverse("blog:about"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Referrer-Policy"], "strict-origin-when-cross-origin")

        self.assertEqual(
            add_ref_param("https://example.com/tools?a=1#top"),
            "https://example.com/tools?a=1&ref=rohansweblog.com#top",
        )
        # Preserve existing attribution parameters
        self.assertEqual(
            add_ref_param("https://example.com/?ref=custom"),
            "https://example.com/?ref=custom",
        )
        self.assertEqual(
            add_ref_param("https://example.com/?utm_source=partner"),
            "https://example.com/?utm_source=partner",
        )
        # Skip internal and non-HTTP URLs
        self.assertEqual(
            add_ref_param("https://rohansweblog.com/posts/"),
            "https://rohansweblog.com/posts/",
        )
        self.assertEqual(add_ref_param("/about/"), "/about/")
        self.assertEqual(
            add_ref_param("mailto:hi@example.com"), "mailto:hi@example.com"
        )

    @override_settings(DEBUG=False, ANALYTICS_WEBSITE_ID="site-uuid-123")
    def test_umami_script_rendered_in_prod_when_configured(self):
        resp = self.client.get(reverse("blog:about"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            'src="/m/s.js" data-host-url="/m" data-website-id="site-uuid-123"',
        )

    @override_settings(DEBUG=True, ANALYTICS_WEBSITE_ID="site-uuid-123")
    def test_umami_script_omitted_in_debug_mode(self):
        resp = self.client.get(reverse("blog:about"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "/m/s.js")

    def test_referral_link_redirect_ledger_and_bot_filtering(self):
        from blog.models import OutboundClick, ReferralLink

        link = ReferralLink.objects.create(
            slug="hostinger",
            name="Hostinger",
            destination_url="https://hostinger.example/promo?ref=rohan9",
            category=ReferralLink.CATEGORY_INFRA,
            description="KVM 2 VPS running this blog.",
            show_on_uses=True,
            is_affiliate=True,
            is_active=True,
        )

        # Human click increments counter and writes click ledger without clobbering ?ref=
        resp = self.client.get(
            reverse("blog:referral_click", args=[link.slug]),
            HTTP_USER_AGENT="Mozilla/5.0",
            HTTP_REFERER="https://rohansweblog.com/uses/",
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "https://hostinger.example/promo?ref=rohan9")
        self.assertEqual(resp["Cache-Control"], "no-store")
        link.refresh_from_db()
        self.assertEqual(link.click_count, 1)
        click = OutboundClick.objects.get(target_type=OutboundClick.TARGET_REFERRAL)
        self.assertEqual(click.target_key, "hostinger")
        self.assertEqual(click.source_path, "/uses/")

        # Bot request still redirects but does not inflate counts
        bot_resp = self.client.get(
            reverse("blog:referral_click", args=[link.slug]),
            HTTP_USER_AGENT="Mozilla/5.0 (compatible; Googlebot/2.1)",
        )
        self.assertEqual(bot_resp.status_code, 302)
        link.refresh_from_db()
        self.assertEqual(link.click_count, 1)
        self.assertEqual(OutboundClick.objects.count(), 1)

        # Inactive link returns 404
        link.is_active = False
        link.save()
        self.assertEqual(
            self.client.get(
                reverse("blog:referral_click", args=[link.slug])
            ).status_code,
            404,
        )

    def test_product_click_tracking(self):
        from blog.models import OutboundClick

        product = ProductUpdate.objects.create(
            source="gumroad",
            kind="product",
            external_id="gum-track-1",
            title="Eval Kit",
            url="https://gumroad.example/eval-kit",
            price="$19",
            is_visible=True,
        )
        resp = self.client.get(
            reverse("blog:product_click", args=[product.pk]),
            HTTP_USER_AGENT="Mozilla/5.0",
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"], "https://gumroad.example/eval-kit?ref=rohansweblog.com"
        )
        product.refresh_from_db()
        self.assertEqual(product.click_count, 1)
        self.assertEqual(
            OutboundClick.objects.filter(
                target_type=OutboundClick.TARGET_PRODUCT
            ).count(),
            1,
        )

    def test_uses_and_sponsor_pages(self):
        from blog.models import ReferralLink

        ReferralLink.objects.create(
            slug="cursor",
            name="Cursor",
            destination_url="https://cursor.example",
            category=ReferralLink.CATEGORY_TOOL,
            description="AI code editor.",
            show_on_uses=True,
            is_affiliate=True,
            is_active=True,
        )
        uses_resp = self.client.get(reverse("blog:uses"))
        self.assertEqual(uses_resp.status_code, 200)
        self.assertContains(uses_resp, "Cursor")
        self.assertContains(uses_resp, "/go/cursor/")
        self.assertContains(uses_resp, "Disclosure:")
        self.assertNotContains(uses_resp, "noreferrer")

        sponsor_resp = self.client.get(reverse("blog:sponsor_page"))
        self.assertEqual(sponsor_resp.status_code, 200)
        self.assertContains(sponsor_resp, "HackerStack Weekly")
        self.assertContains(sponsor_resp, "?topic=sponsorship#work-with-me")

    @override_settings(CAL_BOOKING_URL="https://cal.com/rohan/intro")
    def test_work_with_me_inquiry_and_booking_link(self):
        from blog.models import Inquiry

        about_resp = self.client.get(f"{reverse('blog:about')}?topic=sponsorship")
        self.assertEqual(about_resp.status_code, 200)
        self.assertContains(about_resp, "https://cal.com/rohan/intro")
        self.assertContains(about_resp, 'value="sponsorship" selected')
        self.assertNotContains(about_resp, "noreferrer")

        # Honeypot silently succeeds without writing to DB
        hp = self.client.post(
            reverse("blog:inquire"),
            {
                "name": "Spam Bot",
                "email": "bot@spam.example",
                "message": "Buy cheap links right now!",
                "website": "http://spam.example",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(hp.status_code, 200)
        self.assertTrue(hp.json()["ok"])
        self.assertEqual(Inquiry.objects.count(), 0)

        # Validation error on short message
        bad = self.client.post(
            reverse("blog:inquire"),
            {"name": "Alex", "email": "alex@acme.example", "message": "hi"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(bad.json()["ok"])

        # Valid inquiry persists
        ok = self.client.post(
            reverse("blog:inquire"),
            {
                "name": "Alex",
                "email": "alex@acme.example",
                "company": "Acme Health",
                "topic": Inquiry.TOPIC_EVAL_AUDIT,
                "message": "We want an audit of our clinical RAG eval harness.",
                "source_page": "/about/",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["ok"])
        inq = Inquiry.objects.get()
        self.assertEqual(inq.email, "alex@acme.example")
        self.assertEqual(inq.company, "Acme Health")
        self.assertEqual(inq.topic, Inquiry.TOPIC_EVAL_AUDIT)

    def test_docker_compose_and_nginx_umami_wiring(self):
        import yaml
        from django.conf import settings

        compose = yaml.safe_load(
            (settings.BASE_DIR / "docker-compose.yml").read_text(encoding="utf-8")
        )
        self.assertIn("umami-db-init", compose["services"])
        self.assertIn("umami", compose["services"])
        self.assertNotIn("umami_db", compose["services"])
        umami_svc = compose["services"]["umami"]
        umami_env = umami_svc["environment"]
        self.assertNotIn("BASE_PATH", umami_env)
        self.assertIn("PGPASSWORD", umami_env)
        self.assertIn("encodeURIComponent", " ".join(umami_svc["command"]))

        nginx_conf = (settings.BASE_DIR / "nginx.conf").read_text(encoding="utf-8")
        self.assertIn("resolver 127.0.0.11", nginx_conf)
        self.assertNotIn("upstream umami", nginx_conf)
        self.assertIn("location = /m/s.js", nginx_conf)
        self.assertIn("location = /m/api/send", nginx_conf)
        self.assertIn("server_name stats.rohansweblog.com;", nginx_conf)
