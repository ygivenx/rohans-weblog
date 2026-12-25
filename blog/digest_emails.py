"""Queue published digests for subscribers and send them over SMTP."""

import re
import smtplib
from datetime import timedelta

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from .models import Digest, DigestDelivery, Subscriber
from .utils import render_markdown

_signer = signing.Signer(salt="blog.unsubscribe")

# Publishing an old edition late should not email it as if it were new.
MAX_DIGEST_AGE = timedelta(days=14)
# After a long outage or pause, skip stale editions instead of sending a pile.
MAX_QUEUE_AGE = timedelta(days=3)


class DigestEmailError(RuntimeError):
    """Sending cannot continue. Unsent deliveries stay queued."""


def unsubscribe_token(subscriber):
    return _signer.sign(subscriber.pk)


def subscriber_from_token(token):
    try:
        pk = _signer.unsign(token)
    except signing.BadSignature:
        return None
    return Subscriber.objects.filter(pk=pk).first()


def queue_digest_emails(digest):
    """Queue one delivery per digest subscriber. Safe to call more than once."""
    if (
        not settings.DIGEST_EMAILS_ENABLED
        or not digest.series.is_active
        or digest.digest_date < timezone.localdate() - MAX_DIGEST_AGE
    ):
        return
    subscribers = Subscriber.objects.filter(is_active=True, wants_digests=True)
    DigestDelivery.objects.bulk_create(
        [DigestDelivery(digest=digest, subscriber=sub) for sub in subscribers],
        ignore_conflicts=True,
        batch_size=500,
    )


def _email_markdown(digest):
    """Mail apps do not fold <details>, so show that text under a bold label."""
    text = re.sub(r"<summary>(.*?)</summary>", r"**\1**", digest.body_md)
    return re.sub(r"</?details>", "", text)


def build_digest_email(digest, subscriber, connection=None):
    payload = digest.payload_json if isinstance(digest.payload_json, dict) else {}
    unsubscribe_url = settings.SITE_URL + reverse(
        "blog:unsubscribe", args=[unsubscribe_token(subscriber)]
    )
    body_md = _email_markdown(digest)
    # Mail apps cannot resolve site-relative links.
    body_html = re.sub(
        r'\b(href|src)="/(?!/)',
        rf'\1="{settings.SITE_URL}/',
        render_markdown(body_md),
    )
    context = {
        "digest": digest,
        "digest_url": settings.SITE_URL + digest.get_absolute_url(),
        "unsubscribe_url": unsubscribe_url,
        "body_html": body_html,
        "body_text": body_md,
    }
    headline = payload.get("edition_headline") or digest.title
    message = EmailMultiAlternatives(
        subject=" ".join(f"{digest.series.name}: {headline}".split()),
        body=render_to_string("blog/email/digest.txt", context),
        from_email=settings.DIGEST_FROM_EMAIL,
        to=[subscriber.email],
        connection=connection,
        headers={
            "List-Unsubscribe": f"<{unsubscribe_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    message.attach_alternative(
        render_to_string("blog/email/digest.html", context), "text/html"
    )
    return message


def _open_connection():
    if not settings.DIGEST_FROM_EMAIL or not settings.EMAIL_HOST:
        raise DigestEmailError("Set EMAIL_HOST and DIGEST_FROM_EMAIL first")
    connection = get_connection()
    try:
        connection.open()
    except (smtplib.SMTPException, OSError) as exc:
        raise DigestEmailError(f"Could not connect to the mail server: {exc}") from exc
    return connection


def _pending():
    return DigestDelivery.objects.filter(
        status=DigestDelivery.STATUS_PENDING,
        queued_at__gte=timezone.now() - MAX_QUEUE_AGE,
        digest__status=Digest.STATUS_PUBLISHED,
        digest__series__is_active=True,
        subscriber__is_active=True,
        subscriber__wants_digests=True,
    )


def _deliver(pk, connection):
    """Send one delivery while holding its row, so parallel runs cannot repeat it."""
    with transaction.atomic():
        delivery = (
            _pending()
            .select_for_update(skip_locked=True, of=("self",))
            .select_related("digest__series", "subscriber")
            .filter(pk=pk)
            .first()
        )
        if not delivery:
            return None
        try:
            build_digest_email(
                delivery.digest, delivery.subscriber, connection=connection
            ).send()
        except smtplib.SMTPRecipientsRefused as exc:
            codes = [code for code, _ in exc.recipients.values()]
            delivery.error = f"Address refused by mail server: {codes}"[:300]
            if codes and all(code >= 500 for code in codes):
                delivery.status = DigestDelivery.STATUS_FAILED
        except (smtplib.SMTPNotSupportedError, ValueError) as exc:
            # This one message cannot be sent; it must not block the queue.
            delivery.status = DigestDelivery.STATUS_FAILED
            delivery.error = str(exc)[:300]
        else:
            delivery.status = DigestDelivery.STATUS_SENT
            delivery.sent_at = timezone.now()
            delivery.error = ""
        delivery.save(update_fields=["status", "error", "sent_at"])
        return delivery.status


def send_pending_digest_emails():
    """Send everything queued. Returns counts by resulting status."""
    counts = {status: 0 for status, _ in DigestDelivery.STATUS_CHOICES}
    pks = list(_pending().order_by("queued_at", "pk").values_list("pk", flat=True))
    if not pks:
        return counts
    connection = _open_connection()
    try:
        for pk in pks:
            status = _deliver(pk, connection)
            if status:
                counts[status] += 1
    except (smtplib.SMTPException, OSError) as exc:
        # Quota, credentials or network: stop here, and the next run resumes.
        raise DigestEmailError(
            f"Stopped after {counts['sent']} sent; the rest stay queued: {exc}"
        ) from exc
    finally:
        connection.close()
    return counts


def send_test_email(address):
    """Send the latest published digest to one subscriber, outside the queue."""
    subscriber = Subscriber.objects.filter(email=address.strip().lower()).first()
    if not subscriber:
        raise DigestEmailError("The test address must be subscribed on the site first")
    digest = (
        Digest.objects.filter(status=Digest.STATUS_PUBLISHED, series__is_active=True)
        .select_related("series")
        .order_by("-published_at")
        .first()
    )
    if not digest:
        raise DigestEmailError("There is no published digest to send")
    connection = _open_connection()
    try:
        build_digest_email(digest, subscriber, connection=connection).send()
    except (smtplib.SMTPException, OSError) as exc:
        raise DigestEmailError(f"Test email failed: {exc}") from exc
    finally:
        connection.close()
    return digest
