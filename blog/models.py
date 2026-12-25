from django.db import models
from django.utils.text import slugify
from django.urls import reverse
from django.utils import timezone


class Tag(models.Model):
    """Reusable tag model for all content types."""

    name = models.CharField(max_length=50, unique=True)
    slug = models.SlugField(max_length=50, unique=True, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("tag_detail", kwargs={"slug": self.slug})


class BlogPost(models.Model):
    """Blog post model with markdown content."""

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True, blank=True)
    content = models.TextField(help_text="Markdown content")
    published_date = models.DateTimeField(null=True, blank=True)
    created_date = models.DateTimeField(auto_now_add=True)
    updated_date = models.DateTimeField(auto_now=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name="blog_posts")
    is_published = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ["-published_date", "-created_date"]
        indexes = [
            models.Index(
                fields=["is_published", "-published_date"],
                name="blog_post_pub_date_idx",
            )
        ]
        verbose_name = "Blog Post"
        verbose_name_plural = "Blog Posts"

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("post_detail", kwargs={"slug": self.slug})


class TIL(models.Model):
    """Today I Learned entry model."""

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True, blank=True)
    content = models.TextField(help_text="Markdown content")
    created_date = models.DateTimeField(auto_now_add=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name="tils")

    class Meta:
        ordering = ["-created_date"]
        verbose_name = "TIL"
        verbose_name_plural = "TILs"

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("til_detail", kwargs={"slug": self.slug})


class Bookmark(models.Model):
    """Bookmark model for saving interesting links."""

    url = models.URLField()
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    created_date = models.DateTimeField(auto_now_add=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name="bookmarks")
    via_url = models.URLField(
        blank=True, null=True, help_text="URL where this was found"
    )

    class Meta:
        ordering = ["-created_date"]
        verbose_name = "Bookmark"
        verbose_name_plural = "Bookmarks"

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return self.url


class FeedItem(models.Model):
    """Feed item for microblog/tumblelog: links, notes, and code snippets."""

    @classmethod
    def public(cls):
        """Keep archived digest mirrors available in admin only."""
        return cls.objects.exclude(digest__series__is_active=False)

    CONTENT_TYPE_CHOICES = [
        ("link", "Link"),
        ("note", "Note"),
        ("code", "Code"),
    ]

    content_type = models.CharField(max_length=10, choices=CONTENT_TYPE_CHOICES)
    title = models.CharField(max_length=200, blank=True)
    slug = models.SlugField(max_length=200, unique=True, blank=True)
    url = models.URLField(blank=True, help_text="URL for link-type items")
    body = models.TextField(help_text="Markdown content")
    created_date = models.DateTimeField(auto_now_add=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name="feed_items")

    class Meta:
        ordering = ["-created_date"]
        indexes = [
            models.Index(fields=["-created_date"], name="blog_feed_created_idx"),
        ]
        verbose_name = "Feed Item"
        verbose_name_plural = "Feed Items"

    def __str__(self):
        return self.title or self.body[:50]

    def save(self, *args, **kwargs):
        if not self.slug:
            source = self.title or self.body[:50]
            base_slug = slugify(source)
            if not base_slug:
                base_slug = "feed-item"
            slug = base_slug
            n = 1
            while FeedItem.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base_slug}-{n}"
                n += 1
            self.slug = slug
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("blog:feed_detail", kwargs={"slug": self.slug})


class ProductUpdate(models.Model):
    """Normalized store for external product updates (GitHub and Gumroad)."""

    SOURCE_CHOICES = [
        ("github", "GitHub"),
        ("gumroad", "Gumroad"),
    ]
    KIND_CHOICES = [
        ("release", "Release"),
        ("product", "Product"),
    ]

    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    external_id = models.CharField(max_length=255)
    title = models.CharField(max_length=255)
    summary = models.TextField(blank=True)
    url = models.URLField()
    owner = models.CharField(max_length=100, blank=True)
    repo = models.CharField(max_length=200, blank=True)
    version = models.CharField(max_length=100, blank=True)
    price = models.CharField(max_length=50, blank=True)
    currency = models.CharField(max_length=10, blank=True)
    product_slug = models.CharField(max_length=200, blank=True)
    raw_payload = models.JSONField(default=dict, blank=True)
    published_at = models.DateTimeField(default=timezone.now)
    is_visible = models.BooleanField(default=True, db_index=True)
    click_count = models.PositiveIntegerField(default=0, editable=False)
    created_date = models.DateTimeField(auto_now_add=True)
    updated_date = models.DateTimeField(auto_now=True)
    mirrored_feed_item = models.OneToOneField(
        FeedItem,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="product_update",
    )

    class Meta:
        ordering = ["-published_at", "-created_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "external_id"], name="unique_source_external_id"
            )
        ]

    def __str__(self):
        return f"{self.get_source_display()}: {self.title}"

    @property
    def display_title(self):
        if self.source == "github":
            repo = (
                f"{self.owner}/{self.repo}" if self.owner and self.repo else self.repo
            )
            version = self.version or "release"
            if repo:
                return f"`{repo}` -> `{version}`"
            return f"GitHub release -> `{version}`"
        return self.title

    @property
    def display_summary(self):
        if self.source == "gumroad" and self.summary:
            return self.summary
        if self.source == "github" and self.summary:
            return self.summary
        return ""

    @property
    def display_meta(self):
        if self.source == "github":
            repo = (
                f"{self.owner}/{self.repo}" if self.owner and self.repo else self.repo
            )
            return f"github · {repo}" if repo else "github"
        if self.source == "gumroad":
            if self.price:
                return f"gumroad · {self.price}"
            return "gumroad"
        return self.source

    @property
    def display_cta_text(self):
        return "Buy now" if self.source == "gumroad" else "View release"


class DailyBriefing(models.Model):
    """Daily executive intelligence briefing generated by Rohan's Gemini agent."""

    title = models.CharField(max_length=255)
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    briefing_date = models.DateField(unique=True, db_index=True)
    edition_meta = models.CharField(max_length=255, blank=True)
    signal_count = models.PositiveIntegerField(default=0)
    executive_summary_md = models.TextField(
        blank=True,
        help_text="Extracted 3-bullet executive synthesis in Markdown",
    )
    metrics_json = models.JSONField(
        default=list,
        blank=True,
        help_text="Extracted headline metric cards [{value, desc}]",
    )
    sanitized_html = models.TextField(
        help_text="Sanitized full-page interactive HTML briefing"
    )
    is_published = models.BooleanField(default=True, db_index=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name="briefings")
    mirrored_feed_item = models.OneToOneField(
        FeedItem,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="daily_briefing",
    )
    created_date = models.DateTimeField(auto_now_add=True)
    updated_date = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-briefing_date", "-created_date"]
        verbose_name = "Daily Briefing"
        verbose_name_plural = "Daily Briefings"

    def __str__(self):
        return f"{self.briefing_date.isoformat()} — {self.title}"

    def save(self, *args, **kwargs):
        if not self.slug:
            if self.briefing_date:
                self.slug = self.briefing_date.isoformat()
            else:
                self.slug = slugify(self.title)[:100]
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("blog:briefing_detail", kwargs={"slug": self.slug})


class Series(models.Model):
    """A named stream of digests (e.g. weekly GitHub trending)."""

    slug = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    auto_publish = models.BooleanField(
        default=False,
        help_text="If off, submissions land as drafts and need approval in admin.",
    )
    is_active = models.BooleanField(default=True)
    created_date = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Series"
        verbose_name_plural = "Series"

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("blog:digest_series", kwargs={"series_slug": self.slug})


class AgentToken(models.Model):
    """Revocable bearer token for one agent. Only a SHA-256 hash is stored."""

    name = models.CharField(max_length=100, unique=True)
    prefix = models.CharField(max_length=12, editable=False)
    key_hash = models.CharField(max_length=64, unique=True, editable=False)
    is_active = models.BooleanField(default=True)
    last_used_at = models.DateTimeField(null=True, blank=True, editable=False)
    created_date = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.prefix}…)"


class Digest(models.Model):
    """One edition of a Series, submitted by an agent, the admin, or Gmail."""

    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_CHOICES = [(STATUS_DRAFT, "Draft"), (STATUS_PUBLISHED, "Published")]
    SOURCE_CHOICES = [("api", "API"), ("gmail", "Gmail"), ("admin", "Admin")]

    series = models.ForeignKey(Series, on_delete=models.CASCADE, related_name="digests")
    external_id = models.CharField(max_length=255)
    title = models.CharField(max_length=255)
    slug = models.SlugField(max_length=120, blank=True)
    digest_date = models.DateField(db_index=True)
    body_md = models.TextField(help_text="Markdown content")
    payload_json = models.JSONField(
        default=dict,
        blank=True,
        help_text="Structured editorial payload for magazine-grade digest rendering",
    )
    source_url = models.URLField(blank=True)
    status = models.CharField(
        max_length=12, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True
    )
    published_at = models.DateTimeField(null=True, blank=True)
    # Provenance
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default="admin")
    agent = models.ForeignKey(
        AgentToken,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="digests",
    )
    tags = models.ManyToManyField(Tag, blank=True, related_name="digests")
    mirrored_feed_item = models.OneToOneField(
        FeedItem,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="digest",
    )
    created_date = models.DateTimeField(auto_now_add=True)
    updated_date = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-digest_date", "-created_date"]
        indexes = [
            models.Index(
                fields=["series", "status", "-digest_date"],
                name="blog_digest_ser_st_dt_idx",
            )
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["series", "external_id"], name="unique_series_external_id"
            ),
            models.UniqueConstraint(
                fields=["series", "slug"], name="unique_series_slug"
            ),
        ]

    def __str__(self):
        return f"{self.series.name}: {self.title}"

    def save(self, *args, **kwargs):
        if not self.external_id:
            self.external_id = self.digest_date.isoformat()
        if not self.slug:
            base = self.digest_date.isoformat()
            slug, n = base, 2
            while (
                Digest.objects.filter(series=self.series, slug=slug)
                .exclude(pk=self.pk)
                .exists()
            ):
                slug = f"{base}-{n}"
                n += 1
            self.slug = slug
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse(
            "blog:digest_detail",
            kwargs={"series_slug": self.series.slug, "slug": self.slug},
        )


class GitHubMention(models.Model):
    """Searchable projection of a featured repository in one published edition."""

    digest = models.ForeignKey(
        Digest, on_delete=models.CASCADE, related_name="github_mentions"
    )
    repository = models.CharField(max_length=160, db_index=True)
    topic = models.CharField(max_length=40, db_index=True)
    role = models.CharField(max_length=80, blank=True)
    anchor = models.CharField(max_length=255, blank=True)
    summary = models.TextField(blank=True)
    release_tag = models.CharField(max_length=100, blank=True)
    event_id = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["digest", "repository"], name="one_github_mention_per_edition"
            )
        ]

    def get_absolute_url(self):
        url = self.digest.get_absolute_url()
        return f"{url}#{self.anchor}" if self.anchor else url


class Subscriber(models.Model):
    """Email subscriber captured from Digests, Briefings, or HackerStack Weekly."""

    email = models.EmailField(unique=True)
    source = models.CharField(max_length=40, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    wants_digests = models.BooleanField(
        default=True,
        help_text="Off for people who only asked for the Daily Briefing or Top HN.",
    )
    created_date = models.DateTimeField(auto_now_add=True)

    # Signup boxes that promise something other than digests.
    NON_DIGEST_SOURCES = ("briefings", "hackerstack_weekly")

    class Meta:
        ordering = ["-created_date"]

    def __str__(self):
        return self.email


class DigestDelivery(models.Model):
    """One digest owed to one subscriber. Unique, so nobody gets an edition twice."""

    STATUS_PENDING = "pending"
    STATUS_SENT = "sent"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_SENT, "Sent"),
        (STATUS_FAILED, "Failed"),
    ]

    digest = models.ForeignKey(
        Digest, on_delete=models.CASCADE, related_name="deliveries"
    )
    subscriber = models.ForeignKey(
        Subscriber, on_delete=models.CASCADE, related_name="deliveries"
    )
    status = models.CharField(
        max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True
    )
    error = models.CharField(max_length=300, blank=True)
    queued_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-queued_at", "-pk"]
        verbose_name_plural = "Digest deliveries"
        constraints = [
            models.UniqueConstraint(
                fields=["digest", "subscriber"], name="one_delivery_per_digest"
            )
        ]

    def __str__(self):
        return f"{self.digest} → {self.subscriber} ({self.status})"


class Sponsor(models.Model):
    """Native text-only sponsor slot managed in Django Admin."""

    PLACEMENT_ALL = "all"
    PLACEMENT_HACKERSTACK = "hackerstack"
    PLACEMENT_DIGESTS = "digests"
    PLACEMENT_CHOICES = [
        (PLACEMENT_ALL, "All placements"),
        (PLACEMENT_HACKERSTACK, "HackerStack Weekly"),
        (PLACEMENT_DIGESTS, "Digests & Briefings"),
    ]

    name = models.CharField(max_length=120)
    tagline = models.CharField(max_length=240)
    url = models.URLField()
    cta_label = models.CharField(max_length=40, default="Learn more")
    placement = models.CharField(
        max_length=20, choices=PLACEMENT_CHOICES, default=PLACEMENT_ALL, db_index=True
    )
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    click_count = models.PositiveIntegerField(default=0, editable=False)
    created_date = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_date"]

    def __str__(self):
        return f"{self.name} ({self.get_placement_display()})"

    @classmethod
    def active_for(cls, placement):
        """Return one active sponsor for the given placement (cached 5m)."""
        from django.core.cache import cache

        key = f"blog:sponsor:{placement}"
        cached = cache.get(key)
        if cached is not None:
            return cached or None

        today = timezone.localdate()
        sponsor = (
            cls.objects.filter(
                is_active=True,
                placement__in=[cls.PLACEMENT_ALL, placement],
            )
            .filter(
                models.Q(start_date__isnull=True) | models.Q(start_date__lte=today),
                models.Q(end_date__isnull=True) | models.Q(end_date__gte=today),
            )
            .first()
        )
        cache.set(key, sponsor or False, 300)
        return sponsor


class NewsletterEmail(models.Model):
    """Cached newsletter downloaded once from Gmail, with cached Jev triage scores."""

    message_id = models.CharField(max_length=255, unique=True)
    label = models.CharField(max_length=120, default="Newsletters", db_index=True)
    received_date = models.DateField(db_index=True)
    sender = models.CharField(max_length=200, blank=True)
    sender_email = models.CharField(max_length=255, blank=True, db_index=True)
    subject = models.CharField(max_length=300, blank=True)
    body = models.TextField(blank=True)
    post_url = models.CharField(max_length=500, blank=True)
    links = models.JSONField(default=list, blank=True)
    link_anchors = models.JSONField(default=dict, blank=True)
    canonical_url = models.CharField(max_length=500, blank=True, db_index=True)

    # Cached Jev System One triage
    jev_section = models.CharField(max_length=40, blank=True, db_index=True)
    jev_signal = models.FloatField(null=True, blank=True)
    jev_novelty = models.FloatField(null=True, blank=True)
    jev_depth = models.CharField(max_length=20, blank=True)
    jev_model = models.CharField(max_length=40, blank=True)
    jev_scored_at = models.DateTimeField(null=True, blank=True)

    used_in_digest = models.ForeignKey(
        Digest,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="source_emails",
    )
    fetched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_date", "-fetched_at"]

    def __str__(self):
        return f"{self.received_date} | {self.sender}: {self.subject[:60]}"


class ReferralLink(models.Model):
    """First-party /go/<slug>/ referral & affiliate redirect managed in Django Admin."""

    CATEGORY_TOOL = "tool"
    CATEGORY_INFRA = "infra"
    CATEGORY_BOOK = "book"
    CATEGORY_OTHER = "other"
    CATEGORY_CHOICES = [
        (CATEGORY_TOOL, "AI & Dev Tools"),
        (CATEGORY_INFRA, "Hosting & Infra"),
        (CATEGORY_BOOK, "Books & Courses"),
        (CATEGORY_OTHER, "Other"),
    ]

    slug = models.SlugField(
        max_length=80,
        unique=True,
        help_text="Short path at /go/<slug>/ (e.g. hostinger, cursor)",
    )
    name = models.CharField(max_length=120)
    destination_url = models.URLField(max_length=2000)
    category = models.CharField(
        max_length=20,
        choices=CATEGORY_CHOICES,
        default=CATEGORY_TOOL,
        db_index=True,
    )
    description = models.CharField(
        max_length=280,
        blank=True,
        help_text="Short note shown on /uses/ when featured.",
    )
    show_on_uses = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Display this link on the public /uses/ stack page.",
    )
    is_affiliate = models.BooleanField(
        default=True,
        help_text="Marks the link as sponsored/affiliate with disclosure.",
    )
    is_active = models.BooleanField(default=True, db_index=True)
    click_count = models.PositiveIntegerField(default=0, editable=False)
    created_date = models.DateTimeField(auto_now_add=True)
    updated_date = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["category", "name"]
        verbose_name = "Referral Link"
        verbose_name_plural = "Referral Links"

    def __str__(self):
        return f"/go/{self.slug}/ -> {self.name}"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)[:80]
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("blog:referral_click", kwargs={"slug": self.slug})


class OutboundClick(models.Model):
    """Privacy-preserving (no IP/cookie/PII) server-side outbound click ledger."""

    TARGET_REFERRAL = "referral"
    TARGET_SPONSOR = "sponsor"
    TARGET_PRODUCT = "product"
    TARGET_CHOICES = [
        (TARGET_REFERRAL, "Referral"),
        (TARGET_SPONSOR, "Sponsor"),
        (TARGET_PRODUCT, "Product"),
    ]

    target_type = models.CharField(max_length=20, choices=TARGET_CHOICES, db_index=True)
    target_key = models.CharField(max_length=200, db_index=True)
    destination_url = models.URLField(max_length=2000)
    source_path = models.CharField(max_length=300, blank=True)
    clicked_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-clicked_at"]
        indexes = [
            models.Index(
                fields=["target_type", "-clicked_at"],
                name="blog_click_type_ts_idx",
            )
        ]
        verbose_name = "Outbound Click"
        verbose_name_plural = "Outbound Clicks"

    def __str__(self):
        return (
            f"[{self.target_type}] {self.target_key} @ {self.clicked_at:%Y-%m-%d %H:%M}"
        )


class Inquiry(models.Model):
    """Advisory, architecture review, or sponsorship inquiry from /about/#work-with-me."""

    TOPIC_EVAL_AUDIT = "eval_audit"
    TOPIC_ADVISORY = "advisory"
    TOPIC_SPONSORSHIP = "sponsorship"
    TOPIC_OTHER = "other"
    TOPIC_CHOICES = [
        (TOPIC_EVAL_AUDIT, "Agentic & Eval Architecture Review"),
        (TOPIC_ADVISORY, "Production AI & Healthcare Advisory"),
        (TOPIC_SPONSORSHIP, "Site / Digest Sponsorship"),
        (TOPIC_OTHER, "Other"),
    ]

    name = models.CharField(max_length=120)
    email = models.EmailField()
    company = models.CharField(max_length=120, blank=True)
    topic = models.CharField(
        max_length=30,
        choices=TOPIC_CHOICES,
        default=TOPIC_EVAL_AUDIT,
        db_index=True,
    )
    message = models.TextField(max_length=4000)
    source_page = models.CharField(max_length=200, blank=True)
    is_reviewed = models.BooleanField(default=False, db_index=True)
    created_date = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_date"]
        verbose_name = "Inquiry"
        verbose_name_plural = "Inquiries"

    def __str__(self):
        return f"{self.name} <{self.email}> ({self.get_topic_display()})"
