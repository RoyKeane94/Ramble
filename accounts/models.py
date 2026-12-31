import hashlib
import re
import secrets
import uuid

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.contrib.auth.hashers import make_password
from django.db import models
from django.utils import timezone

MCP_TOKEN_PREFIX = "rmbl_"


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError("Email is required")
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True")
        return self._create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    email = models.EmailField(unique=True)
    is_staff = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    # Product entitlement (recording). Separate from Django auth `is_active`.
    account_active = models.BooleanField(
        default=True,
        help_text="False after the Stripe or Apple subscription ends; user can still sign in.",
    )
    date_joined = models.DateTimeField(auto_now_add=True)
    minute_cap = models.PositiveIntegerField(
        default=600,
        help_text="Recording allowance per calendar month, in minutes.",
    )
    billed_seconds = models.FloatField(
        default=0,
        help_text="Lifetime AssemblyAI audio total (audit); monthly allowance uses usage logs.",
    )
    mcp_token_hash = models.CharField(max_length=64, blank=True, default="", db_index=True)
    mcp_token_prefix = models.CharField(max_length=12, blank=True, default="")
    mcp_token_created_at = models.DateTimeField(null=True, blank=True)
    # Grok Bot routine webhook — set via /mcp/grok save_take_ready_webhook or Settings.
    take_ready_webhook_url = models.URLField(max_length=500, blank=True, default="")
    take_ready_webhook_key = models.CharField(max_length=200, blank=True, default="")
    take_ready_webhook_saved_at = models.DateTimeField(null=True, blank=True)
    stripe_customer_id = models.CharField(max_length=255, blank=True, default="", db_index=True)
    stripe_subscription_id = models.CharField(max_length=255, blank=True, default="", db_index=True)
    subscription_status = models.CharField(max_length=32, blank=True, default="")
    apple_original_transaction_id = models.CharField(
        max_length=64, blank=True, default="", db_index=True
    )
    apple_auto_renew = models.BooleanField(null=True)
    apple_grace_expires_at = models.DateTimeField(null=True, blank=True)
    apple_product_id = models.CharField(max_length=128, blank=True, default="")
    apple_expires_at = models.DateTimeField(null=True, blank=True)
    apple_subscription_status = models.CharField(max_length=32, blank=True, default="")
    check_in_email_scheduled_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the day-3 check-in email was queued with Resend.",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["apple_original_transaction_id"],
                condition=~models.Q(apple_original_transaction_id=""),
                name="unique_apple_subscription_owner",
            )
        ]

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    def __str__(self):
        return self.email

    @property
    def has_mcp_token(self):
        return bool(self.mcp_token_hash)

    @property
    def has_take_ready_webhook(self):
        return bool(self.take_ready_webhook_url.strip() and self.take_ready_webhook_key.strip())

    def save_take_ready_webhook(self, url, key):
        self.take_ready_webhook_url = (url or "").strip()
        self.take_ready_webhook_key = (key or "").strip()
        self.take_ready_webhook_saved_at = timezone.now()
        self.save(
            update_fields=[
                "take_ready_webhook_url",
                "take_ready_webhook_key",
                "take_ready_webhook_saved_at",
            ]
        )

    def clear_take_ready_webhook(self):
        self.take_ready_webhook_url = ""
        self.take_ready_webhook_key = ""
        self.take_ready_webhook_saved_at = None
        self.save(
            update_fields=[
                "take_ready_webhook_url",
                "take_ready_webhook_key",
                "take_ready_webhook_saved_at",
            ]
        )

    def issue_mcp_token(self):
        raw = MCP_TOKEN_PREFIX + secrets.token_urlsafe(32)
        self.mcp_token_hash = hash_mcp_token(raw)
        self.mcp_token_prefix = raw[:12]
        self.mcp_token_created_at = timezone.now()
        self.save(update_fields=["mcp_token_hash", "mcp_token_prefix", "mcp_token_created_at"])
        return raw

    @classmethod
    def get_by_mcp_token(cls, raw):
        token = (raw or "").strip()
        if not token:
            return None
        return (
            cls.objects.filter(
                mcp_token_hash=hash_mcp_token(token),
                is_active=True,
            )
            .exclude(mcp_token_hash="")
            .first()
        )


def hash_mcp_token(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class PendingSignup(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(db_index=True)
    password_hash = models.CharField(max_length=128)
    stripe_checkout_session_id = models.CharField(max_length=255, blank=True, default="", db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return self.email

    @classmethod
    def create_for_credentials(cls, email, password):
        email = UserManager.normalize_email(email)
        cls.objects.filter(email__iexact=email, completed_at__isnull=True).delete()
        return cls.objects.create(
            email=email,
            password_hash=make_password(password),
        )


class ProcessedStripeEvent(models.Model):
    """Idempotency ledger for Stripe webhook deliveries."""

    event_id = models.CharField(max_length=255, unique=True)
    event_type = models.CharField(max_length=128)
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-processed_at",)

    def __str__(self):
        return f"{self.event_type}:{self.event_id}"


class ProcessedAppleNotification(models.Model):
    """Idempotency ledger for App Store Server Notifications."""

    notification_uuid = models.CharField(max_length=64, unique=True)
    notification_type = models.CharField(max_length=64, blank=True, default="")
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-processed_at",)

    def __str__(self):
        return f"{self.notification_type}:{self.notification_uuid}"


class CrmContactType(models.Model):
    """Named CRM contact category (e.g. Celebrant, Estate agent)."""

    slug = models.SlugField(max_length=32, unique=True)
    label = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("label", "slug")

    def __str__(self):
        return self.label


def crm_contact_type_choices():
    if not CrmContactType.objects.exists():
        CrmContactType.objects.get_or_create(
            slug="celebrant",
            defaults={"label": "Celebrant"},
        )
    return list(CrmContactType.objects.values_list("slug", "label"))


def crm_contact_type_label_map():
    return dict(crm_contact_type_choices())


def crm_contact_type_slugs():
    return {slug for slug, _label in crm_contact_type_choices()}


def ensure_crm_contact_type(label):
    from django.utils.text import slugify

    label = (label or "").strip()
    if not label:
        raise ValueError("Type name is required.")
    slug = slugify(label)[:32]
    if not slug:
        raise ValueError("Type name must include letters or numbers.")
    contact_type, created = CrmContactType.objects.get_or_create(
        slug=slug,
        defaults={"label": label[:120]},
    )
    if not created and contact_type.label != label[:120]:
        contact_type.label = label[:120]
        contact_type.save(update_fields=["label"])
    return contact_type


class CrmContact(models.Model):
    """Outreach lead for the superuser-only mini CRM."""

    class Response(models.TextChoices):
        SIGNED_UP = "signed_up", "Signed up"
        DECLINED = "declined", "Declined"
        REVISIT = "revisit", "Revisit"

    class Stage(models.TextChoices):
        NOT_CONTACTED = "not_contacted", "Not contacted"
        EMAILED = "emailed", "Emailed"
        CALLED = "called", "Called"
        FOLLOW_UP_SENT = "follow_up_sent", "Follow-up sent"
        REPLIED = "replied", "Replied"
        SIGNED_UP = "signed_up", "Signed up"
        NOT_INTERESTED = "not_interested", "Not interested"

    class ContactChannel(models.TextChoices):
        EMAIL = "email", "Email"
        CALL = "call", "Call"

    class OutreachEmailStatus(models.TextChoices):
        DRAFT = "draft", "Draft"
        APPROVED = "approved", "Approved"

    first_name = models.CharField(max_length=120, blank=True, default="")
    business_name = models.CharField(max_length=255, blank=True, default="")
    contact_type = models.CharField(
        "type",
        max_length=32,
        blank=True,
        default="",
        db_index=True,
    )
    region = models.CharField(max_length=120, blank=True, default="")
    country = models.CharField(max_length=120, blank=True, default="")
    website = models.CharField(max_length=500, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    phone = models.CharField(max_length=40, blank=True, default="")
    email_source = models.CharField(max_length=255, blank=True, default="")
    source = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Where we found them (e.g. The Celebrant Directory, UKSOC, Google Maps).",
    )
    personalisation_detail = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    stage = models.CharField(
        max_length=32,
        choices=Stage.choices,
        default=Stage.NOT_CONTACTED,
    )
    last_contacted_on = models.DateField(null=True, blank=True)
    last_contacted_channel = models.CharField(
        max_length=16,
        choices=ContactChannel.choices,
        blank=True,
        default="",
    )
    next_follow_up_on = models.DateField(null=True, blank=True)
    do_not_contact = models.BooleanField(default=False)
    starred = models.BooleanField(default=False, db_index=True)
    response = models.CharField(
        max_length=20,
        choices=Response.choices,
        blank=True,
        default="",
    )
    response_reason = models.TextField("reason", blank=True, default="")
    outreach_email_subject = models.CharField(max_length=255, blank=True, default="")
    outreach_email_body = models.TextField(blank=True, default="")
    outreach_email_status = models.CharField(
        max_length=16,
        choices=OutreachEmailStatus.choices,
        blank=True,
        default="",
        db_index=True,
    )
    outreach_email_open_started_at = models.DateTimeField(null=True, blank=True)
    outreach_email_opened_at = models.DateTimeField(null=True, blank=True, db_index=True)
    outreach_email_bounced = models.BooleanField(default=False, db_index=True)
    tracking_slug = models.SlugField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("business_name", "first_name", "id")

    def __str__(self):
        label = self.business_name or self.first_name or self.email or self.tracking_slug
        return label

    @property
    def tracking_url(self):
        from django.conf import settings

        base = (
            getattr(settings, "TRACKING_BASE_URL", None)
            or getattr(settings, "PUBLIC_BASE_URL", "")
        ).rstrip("/")
        if not base or not self.tracking_slug:
            return ""
        return f"{base}/signup/?ref={self.tracking_slug}"

    @property
    def outreach_email_opened(self):
        return self.outreach_email_opened_at is not None

    def ensure_tracking_url_in_body(self):
        """Append or rewrite the tracking URL in the outreach email body."""
        url = self.tracking_url
        if not url or not self.tracking_slug:
            return False
        body = self.outreach_email_body or ""
        pattern = re.compile(
            rf"https?://[^\s<>\"']+/\?ref={re.escape(self.tracking_slug)}"
        )
        if pattern.search(body):
            rewritten = pattern.sub(url, body)
            if rewritten == body:
                return False
            self.outreach_email_body = rewritten
            return True
        if url in body:
            return False
        self.outreach_email_body = f"{body.rstrip()}\n\n{url}\n".lstrip("\n")
        return True
