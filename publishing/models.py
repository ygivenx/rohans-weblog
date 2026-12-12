from django.conf import settings
from django.db import models


class DigestRevision(models.Model):
    class State(models.TextChoices):
        PENDING = "pending"
        APPROVED = "approved"
        SUPERSEDED = "superseded"
        REJECTED = "rejected"

    digest = models.ForeignKey(
        "blog.Digest", related_name="revisions", on_delete=models.CASCADE
    )
    run = models.OneToOneField(
        "research.ResearchRun",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="revision",
    )
    snapshot = models.JSONField()
    state = models.CharField(
        max_length=16, choices=State.choices, default=State.PENDING
    )
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["digest"],
                condition=models.Q(state="pending"),
                name="one_pending_digest_revision",
            )
        ]

    def __str__(self):
        return f"{self.digest} · revision {self.pk}"


class VisualExplainer(models.Model):
    revision = models.ForeignKey(
        DigestRevision, related_name="explainers", on_delete=models.CASCADE
    )
    anchor = models.CharField(max_length=255)
    spec = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["revision", "anchor"], name="one_explainer_per_story"
            )
        ]

    def __str__(self):
        return self.anchor
