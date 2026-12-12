from django.db import models
from django.utils import timezone


class ResearchSource(models.Model):
    """One identity across runs. Evidence as observed belongs to the finding."""

    kind = models.CharField(max_length=32)
    identifier = models.CharField(max_length=255)
    title = models.TextField()
    url = models.URLField(max_length=2048, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "identifier"], name="unique_research_source"
            )
        ]

    def __str__(self):
        return f"{self.kind} · {self.title[:100]}"


class ResearchRun(models.Model):
    pipeline = models.SlugField(max_length=80, db_index=True)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True)
    status = models.CharField(max_length=32, default="running")
    options = models.JSONField(default=dict)
    metrics = models.JSONField(default=dict)
    error_type = models.CharField(max_length=128, blank=True)
    cost_usd = models.DecimalField(
        max_digits=12, decimal_places=6, null=True, blank=True
    )

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.pipeline} #{self.pk} · {self.status}"


class ResearchFinding(models.Model):
    run = models.ForeignKey(
        ResearchRun, on_delete=models.CASCADE, related_name="findings"
    )
    source = models.ForeignKey(
        ResearchSource, on_delete=models.PROTECT, related_name="findings"
    )
    title = models.TextField()
    url = models.URLField(max_length=2048, blank=True)
    evidence = models.JSONField(default=dict)
    score = models.FloatField(default=0)
    selected = models.BooleanField(default=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["run", "source"], name="unique_run_source")
        ]

    def __str__(self):
        return self.title[:100]
