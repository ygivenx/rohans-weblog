import smtplib
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core import mail
from django.core.mail.backends.locmem import EmailBackend
from django.core.management import CommandError, call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from blog.digest_emails import unsubscribe_token
from blog.intake import publish_digest, submit_digest, unpublish_digest
from blog.models import Digest, DigestDelivery, Series, Subscriber
from blog.testing import TEST_STORAGES


@override_settings(
    STORAGES=TEST_STORAGES,
    DIGEST_EMAILS_ENABLED=True,
    DIGEST_FROM_EMAIL="Weblog <digests@example.com>",
    EMAIL_HOST="smtp.example.com",
    SITE_URL="https://weblog.example",
)
class DigestEmailTests(TestCase):
    def setUp(self):
        self.series, _ = Series.objects.get_or_create(
            slug="test-digest", defaults={"name": "Test Digest"}
        )
        Series.objects.filter(pk=self.series.pk).update(auto_publish=True)
        self.reader = Subscriber.objects.create(email="reader@example.com")

    def submit(self, **kwargs):
        kwargs = {
            "series": "test-digest",
            "title": "Edition one",
            "digest_date": timezone.localdate().isoformat(),
            "body": "Hello **readers**, see [the archive](/digests/).",
            **kwargs,
        }
        return submit_digest(**kwargs)[0]

    def send(self, **kwargs):
        out = StringIO()
        call_command("send_digest_emails", stdout=out, **kwargs)
        return out.getvalue()

    def unsubscribe_url(self, subscriber=None):
        token = unsubscribe_token(subscriber or self.reader)
        return reverse("blog:unsubscribe", args=[token])

    def test_published_digest_is_emailed_once(self):
        digest = self.submit()
        self.assertIn("1 sent", self.send())
        message = mail.outbox[0]
        self.assertEqual(message.to, ["reader@example.com"])
        self.assertEqual(message.subject, "Test Digest: Edition one")
        self.assertEqual(message.from_email, "Weblog <digests@example.com>")
        html = message.alternatives[0].content
        unsubscribe = "https://weblog.example" + self.unsubscribe_url()
        for body in (message.body, html):
            self.assertIn("https://weblog.example" + digest.get_absolute_url(), body)
            self.assertIn(unsubscribe, body)
        self.assertIn("<strong>readers</strong>", html)
        self.assertIn('href="https://weblog.example/digests/"', html)
        self.assertEqual(message.extra_headers["List-Unsubscribe"], f"<{unsubscribe}>")
        self.assertEqual(
            message.extra_headers["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click"
        )

        self.submit(title="Corrected edition")
        digest.refresh_from_db()
        unpublish_digest(digest)
        publish_digest(digest)
        self.send()
        self.assertEqual(len(mail.outbox), 1)

    def test_draft_is_emailed_only_after_it_is_published(self):
        Series.objects.filter(pk=self.series.pk).update(auto_publish=False)
        digest = self.submit()
        self.send()
        self.assertEqual(mail.outbox, [])
        publish_digest(Digest.objects.get(pk=digest.pk))
        self.send()
        self.assertEqual(len(mail.outbox), 1)

    def test_only_digest_subscribers_are_emailed(self):
        Subscriber.objects.create(email="gone@example.com", is_active=False)
        Subscriber.objects.create(email="hn@example.com", wants_digests=False)
        self.submit()
        self.send()
        self.assertEqual([m.to for m in mail.outbox], [["reader@example.com"]])

    def test_unsubscribing_after_publication_stops_the_queued_email(self):
        self.submit()
        self.client.post(self.unsubscribe_url())
        self.send()
        self.assertEqual(mail.outbox, [])

    def test_unpublished_digest_is_held_back(self):
        unpublish_digest(self.submit())
        self.send()
        self.assertEqual(mail.outbox, [])

    def test_old_editions_and_stale_queue_are_not_emailed(self):
        old = timezone.localdate() - timedelta(days=15)
        self.submit(digest_date=old.isoformat())
        self.assertFalse(DigestDelivery.objects.exists())
        self.submit()
        DigestDelivery.objects.update(queued_at=timezone.now() - timedelta(days=4))
        self.send()
        self.assertEqual(mail.outbox, [])

    @override_settings(DIGEST_EMAILS_ENABLED=False)
    def test_nothing_is_queued_or_sent_while_disabled(self):
        self.submit()
        self.assertFalse(DigestDelivery.objects.exists())
        self.assertIn("off", self.send())
        self.assertEqual(mail.outbox, [])

    @override_settings(EMAIL_HOST="")
    def test_missing_provider_keeps_the_queue(self):
        self.submit()
        with self.assertRaises(CommandError):
            self.send()
        self.assertEqual(DigestDelivery.objects.get().status, "pending")

    def test_refused_address_does_not_block_other_subscribers(self):
        Subscriber.objects.create(email="second@example.com")
        self.submit()
        original = EmailBackend.send_messages

        def refuse_reader(backend, messages):
            if messages[0].to == ["reader@example.com"]:
                raise smtplib.SMTPRecipientsRefused(
                    {"reader@example.com": (550, b"No such user")}
                )
            return original(backend, messages)

        with patch.object(EmailBackend, "send_messages", refuse_reader):
            self.assertIn("1 sent, 1 failed", self.send())
        self.assertEqual(self.reader.deliveries.get().status, "failed")
        self.assertEqual(mail.outbox[0].to, ["second@example.com"])

    def test_provider_failure_resumes_on_the_next_run(self):
        self.submit()
        with patch.object(
            EmailBackend,
            "send_messages",
            side_effect=smtplib.SMTPDataError(450, b"Daily limit reached"),
        ):
            with self.assertRaises(CommandError):
                self.send()
        self.assertEqual(DigestDelivery.objects.get().status, "pending")
        self.send()
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(DIGEST_EMAILS_ENABLED=False)
    def test_test_email_goes_to_one_subscribed_address(self):
        Subscriber.objects.create(email="owner@example.com")
        self.submit()
        self.send(test_to="Owner@example.com")
        self.assertEqual([m.to for m in mail.outbox], [["owner@example.com"]])
        with self.assertRaises(CommandError):
            self.send(test_to="stranger@example.com")

    def test_go_deeper_text_is_formatted_in_the_email(self):
        self.submit(
            body="<details>\n<summary>Go deeper</summary>\n\nA **bold** point.\n</details>"
        )
        self.send()
        html = mail.outbox[0].alternatives[0].content
        self.assertNotIn("<details>", html)
        self.assertIn("<strong>Go deeper</strong>", html)
        self.assertIn("<strong>bold</strong>", html)

    def test_unsubscribe_page_asks_first_then_unsubscribes(self):
        url = self.unsubscribe_url()
        page = self.client.get(url)
        self.assertContains(page, "Unsubscribe from emails?")
        self.reader.refresh_from_db()
        self.assertTrue(self.reader.is_active)
        # Mail apps post without cookies or a CSRF token.
        response = Client(enforce_csrf_checks=True).post(
            url, {"List-Unsubscribe": "One-Click"}
        )
        self.assertContains(response, "unsubscribed")
        self.reader.refresh_from_db()
        self.assertFalse(self.reader.is_active)
        self.assertContains(self.client.get(url), "unsubscribed")

    def test_tampered_unsubscribe_link_is_rejected(self):
        other = Subscriber.objects.create(email="other@example.com")
        signature = unsubscribe_token(self.reader).split(":")[1]
        url = reverse("blog:unsubscribe", args=[f"{other.pk}:{signature}"])
        self.assertEqual(self.client.post(url).status_code, 404)
        other.refresh_from_db()
        self.assertTrue(other.is_active)

    @override_settings(DEBUG=False, ANALYTICS_WEBSITE_ID="site-id")
    def test_personal_link_is_not_sent_to_analytics(self):
        self.assertContains(self.client.get(reverse("blog:about")), "site-id")
        self.assertNotContains(self.client.get(self.unsubscribe_url()), "site-id")

    def test_signup_box_decides_who_gets_digests(self):
        def subscribe(source):
            self.client.post(
                reverse("blog:subscribe"),
                {"email": "new@example.com", "source": source},
            )
            return Subscriber.objects.get(email="new@example.com")

        self.assertFalse(subscribe("hackerstack_weekly").wants_digests)
        self.assertTrue(subscribe("digests").wants_digests)
        self.assertTrue(subscribe("briefings").wants_digests)
        Subscriber.objects.update(is_active=False)
        returning = subscribe("briefings")
        self.assertTrue(returning.is_active)
        self.assertFalse(returning.wants_digests)
