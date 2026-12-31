from django.contrib import admin

from notes.usage import assembly_seconds_for_user

from .models import CrmContact, CrmContactType, User


@admin.register(CrmContactType)
class CrmContactTypeAdmin(admin.ModelAdmin):
    list_display = ("label", "slug", "created_at")
    search_fields = ("label", "slug")
    prepopulated_fields = {"slug": ("label",)}


@admin.register(CrmContact)
class CrmContactAdmin(admin.ModelAdmin):
    list_display = (
        "starred",
        "first_name",
        "business_name",
        "contact_type",
        "region",
        "country",
        "email",
        "phone",
        "stage",
        "outreach_email_status",
        "outreach_email_opened_at",
        "outreach_email_bounced",
        "next_follow_up_on",
        "do_not_contact",
        "source",
        "response",
        "tracking_slug",
        "updated_at",
    )
    search_fields = (
        "first_name",
        "business_name",
        "email",
        "phone",
        "tracking_slug",
        "website",
        "region",
        "country",
        "source",
        "notes",
        "response_reason",
        "outreach_email_subject",
        "outreach_email_body",
    )
    list_filter = (
        "starred",
        "stage",
        "outreach_email_status",
        "outreach_email_bounced",
        "do_not_contact",
        "last_contacted_channel",
        "response",
        "contact_type",
        "country",
        "region",
        "source",
    )
    readonly_fields = ("created_at", "updated_at")


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    ordering = ("email",)
    list_display = (
        "email",
        "minutes_used",
        "minute_cap",
        "account_active",
        "subscription_status",
        "apple_subscription_status",
        "is_staff",
        "is_active",
        "date_joined",
    )
    search_fields = (
        "email",
        "stripe_customer_id",
        "stripe_subscription_id",
        "apple_original_transaction_id",
    )
    list_filter = (
        "account_active",
        "is_staff",
        "is_active",
        "is_superuser",
        "subscription_status",
    )
    readonly_fields = (
        "date_joined",
        "last_login",
        "mcp_token_prefix",
        "mcp_token_created_at",
        "take_ready_webhook_saved_at",
        "check_in_email_scheduled_at",
        "stripe_customer_id",
        "stripe_subscription_id",
        "apple_original_transaction_id",
        "apple_product_id",
        "apple_expires_at",
    )
    filter_horizontal = ("groups", "user_permissions")

    @admin.display(description="Minutes used (month)")
    def minutes_used(self, obj):
        return f"{assembly_seconds_for_user(obj) / 60:.1f}"
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Allowance", {"fields": ("minute_cap", "billed_seconds")}),
        (
            "Billing",
            {
                "fields": (
                    "account_active",
                    "subscription_status",
                    "stripe_customer_id",
                    "stripe_subscription_id",
                    "apple_subscription_status",
                    "apple_original_transaction_id",
                    "apple_product_id",
                    "apple_expires_at",
                )
            },
        ),
        ("Ramble MCP", {"fields": ("mcp_token_prefix", "mcp_token_created_at")}),
        (
            "Take-ready webhook",
            {
                "fields": (
                    "take_ready_webhook_url",
                    "take_ready_webhook_key",
                    "take_ready_webhook_saved_at",
                )
            },
        ),
        ("Permissions", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        (
            "Dates",
            {"fields": ("last_login", "date_joined", "check_in_email_scheduled_at")},
        ),
    )
