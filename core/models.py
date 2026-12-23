from django.conf import settings
from django.db import models


class ErrorLog(models.Model):
    class Source(models.TextChoices):
        WEB = "web", "Web"
        APP = "app", "App"

    source = models.CharField(max_length=8, choices=Source.choices, db_index=True)
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    error_type = models.CharField(max_length=120, blank=True, default="")
    message = models.TextField()
    traceback = models.TextField(blank=True, default="")
    path = models.CharField(max_length=2048, blank=True, default="")
    method = models.CharField(max_length=10, blank=True, default="")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="error_logs",
    )
    user_agent = models.TextField(blank=True, default="")
    app_version = models.CharField(max_length=40, blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["source", "-created_at"]),
        ]

    def __str__(self):
        label = self.get_source_display()
        code = f" {self.status_code}" if self.status_code else ""
        return f"[{label}{code}] {self.error_type or 'Error'} — {self.message[:80]}"


class ModelUsageLog(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="model_usage_logs",
    )
    frame_id = models.UUIDField(null=True, blank=True, db_index=True)
    operation = models.CharField(max_length=40, db_index=True)
    model = models.CharField(max_length=60, db_index=True)
    success = models.BooleanField(default=True, db_index=True)
    audio_seconds = models.FloatField(null=True, blank=True)
    input_chars = models.PositiveIntegerField(null=True, blank=True)
    prompt_tokens = models.PositiveIntegerField(null=True, blank=True)
    completion_tokens = models.PositiveIntegerField(null=True, blank=True)
    total_tokens = models.PositiveIntegerField(null=True, blank=True)
    latency_ms = models.PositiveIntegerField(null=True, blank=True)
    app_version = models.CharField(max_length=40, blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["operation", "-created_at"]),
            models.Index(fields=["user", "-created_at"]),
        ]

    def __str__(self):
        status = "ok" if self.success else "fail"
        return f"{self.operation} ({self.model}) — {status}"


class TrafficHit(models.Model):
    """Anonymous page views, grouped so an IP is never stored.

    ``visitor_hash`` changes every day. Rows older than 90 days are removed.
    """

    day = models.DateField()
    path = models.CharField(max_length=200)
    referrer = models.CharField(max_length=255, blank=True, default="")
    visitor_hash = models.CharField(max_length=64)
    views = models.PositiveIntegerField(default=0)
    first_seen = models.DateTimeField(null=True, blank=True)
    last_seen = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["day", "path", "referrer", "visitor_hash"],
                name="traffic_hit_day_path_referrer_visitor",
            )
        ]
        indexes = [
            models.Index(fields=["day", "visitor_hash"]),
        ]

    def __str__(self):
        if not self.referrer:
            source = "Direct"
        elif self.referrer == "internal":
            source = "Internal"
        else:
            source = self.referrer
        return f"{self.day} {self.path} ({source}) ×{self.views}"


class SupportRequest(models.Model):
    class Topic(models.TextChoices):
        ACCOUNT = "account", "Account & billing"
        SYNC = "sync", "Sync or missing takes"
        TRANSCRIPTION = "transcription", "Transcription or tidying"
        BUG = "bug", "Bug or crash"
        OTHER = "other", "Something else"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="support_requests",
    )
    email = models.EmailField()
    topic = models.CharField(max_length=20, choices=Topic.choices, default=Topic.OTHER)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.email} — {self.get_topic_display()}"


META_DESCRIPTION_MAX = 155


def truncate_meta(text, limit=META_DESCRIPTION_MAX):
    """Collapse whitespace and cut at a word boundary with an ellipsis if over limit."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-—")
    return cut + "…"


class BlogSection(models.Model):
    """Named public section for posts (e.g. Celebrants at /celebrants/)."""

    slug = models.SlugField(
        max_length=32,
        unique=True,
        help_text="URL path: /slug/ and /slug/post-slug/.",
    )
    name = models.CharField(max_length=80)
    lede = models.TextField(
        blank=True,
        default="",
        help_text="Short intro under the section title on the index page.",
    )
    meta_description = models.CharField(
        max_length=155,
        blank=True,
        default="",
        help_text="Meta / Open Graph description for the section index.",
    )
    llms_description = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="One-line blurb for llms.txt. Defaults to the lede or name.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name

    @property
    def seo_description(self):
        text = (self.meta_description or self.lede or "").strip()
        if text:
            return truncate_meta(text)
        return f"{self.name} — Ramble"

    @property
    def llms_blurb(self):
        return (self.llms_description or self.lede or self.name).strip()

    def get_absolute_url(self):
        from django.urls import reverse

        if self.slug == "estate-agents":
            return reverse("notes:estate_agents")
        # Same single-segment path as main blog posts; root_slug disambiguates.
        return reverse("notes:blog_detail", kwargs={"slug": self.slug})

    def get_edit_url(self):
        from django.urls import reverse

        return reverse("notes:section_edit", kwargs={"section_slug": self.slug})


class BlogPost(models.Model):
    """Public article; only superusers can create or edit."""

    # Empty string = main Blog (/slug/). Any other value must match BlogSection.slug.
    BLOG_SECTION = ""

    title = models.CharField(
        max_length=200,
        help_text="Page title. The browser tab adds “ · Ramble” automatically.",
    )
    heading = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="H1 on the page. Leave blank to use the title.",
    )
    byline = models.CharField(
        max_length=80,
        blank=True,
        default="",
        help_text="Shown as “By …” under the H1 and in the structured data. Leave blank for “Ramble”.",
    )
    slug = models.SlugField(
        max_length=220,
        unique=True,
        help_text="URL slug (auto from title if blank).",
    )
    section = models.CharField(
        max_length=32,
        default=BLOG_SECTION,
        blank=True,
        db_index=True,
        help_text="Blank for main Blog (/slug/). Otherwise a BlogSection slug (/section/slug/).",
    )
    excerpt = models.TextField(
        blank=True,
        default="",
        help_text="Short summary for the index listing.",
    )
    meta_description = models.CharField(
        max_length=155,
        blank=True,
        default="",
        help_text="Meta / Open Graph / Twitter description. Aim ~150 characters; max 155.",
    )
    seo_notes = models.TextField(
        blank=True,
        default="",
        help_text="Private research notes (target phrases, autocomplete checks). Not shown publicly.",
    )
    body = models.TextField(
        help_text=(
            "Separate paragraphs with a blank line. ## for a subheading, ### for a smaller one. "
            "**Double asterisks** for bold. Bullets start with “- ”; numbered lists with “1. ”. "
            "FAQ: a line “Q: question” then “A: answer”. "
            "Links: [label](https://…) or paste a full URL."
        ),
    )
    is_published = models.BooleanField(default=False, db_index=True)
    published_at = models.DateTimeField(null=True, blank=True, db_index=True)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="blog_posts",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-published_at", "-created_at")

    def __str__(self):
        return self.title

    @property
    def display_heading(self):
        return (self.heading or self.title).strip()

    @property
    def byline_display(self):
        return self.byline.strip() or "Ramble"

    @property
    def seo_description(self):
        text = (self.meta_description or self.excerpt or "").strip()
        if text:
            return truncate_meta(text)
        return f"{self.title} — Ramble"

    @property
    def show_excerpt_lede(self):
        excerpt = " ".join((self.excerpt or "").split())
        if not excerpt:
            return False
        body = " ".join((self.body or "").split())
        return not body.startswith(excerpt)

    def get_section_display(self):
        if not self.section:
            return "Blog"
        cached = getattr(self, "_section_name", None)
        if cached is not None:
            return cached
        name = (
            BlogSection.objects.filter(slug=self.section)
            .values_list("name", flat=True)
            .first()
        )
        return name or self.section

    def get_absolute_url(self):
        from django.urls import reverse

        if self.section:
            return reverse(
                "notes:section_detail",
                kwargs={"section_slug": self.section, "slug": self.slug},
            )
        return reverse("notes:blog_detail", kwargs={"slug": self.slug})

    def get_edit_url(self):
        from django.urls import reverse

        if self.section:
            return reverse(
                "notes:section_edit_post",
                kwargs={"section_slug": self.section, "slug": self.slug},
            )
        return reverse("notes:blog_edit", kwargs={"slug": self.slug})

    def get_delete_url(self):
        from django.urls import reverse

        if self.section:
            return reverse(
                "notes:section_delete_post",
                kwargs={"section_slug": self.section, "slug": self.slug},
            )
        return reverse("notes:blog_delete", kwargs={"slug": self.slug})

    def get_section_index_url(self):
        from django.urls import reverse

        if self.section:
            return reverse("notes:blog_detail", kwargs={"slug": self.section})
        return reverse("notes:blog")
