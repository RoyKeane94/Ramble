from django.contrib import admin

from .models import BlogPost, BlogSection, ErrorLog, ModelUsageLog, SupportRequest, TrafficHit


@admin.register(BlogSection)
class BlogSectionAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "updated_at")
    search_fields = ("name", "slug", "lede", "meta_description")
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ("created_at", "updated_at")


@admin.register(BlogPost)
class BlogPostAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "section",
        "slug",
        "is_published",
        "published_at",
        "author",
        "updated_at",
    )
    list_filter = ("is_published", "section")
    search_fields = ("title", "slug", "excerpt", "meta_description", "seo_notes", "body")
    prepopulated_fields = {"slug": ("title",)}
    readonly_fields = ("created_at", "updated_at")
    date_hierarchy = "published_at"
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "title",
                    "heading",
                    "byline",
                    "slug",
                    "section",
                    "excerpt",
                    "body",
                    "is_published",
                    "published_at",
                    "author",
                )
            },
        ),
        (
            "SEO",
            {
                "fields": ("meta_description", "seo_notes"),
                "description": (
                    "Meta description feeds meta / Open Graph / Twitter. "
                    "Canonical, og:type article, og:locale en_GB, and the default "
                    "og-image are applied automatically. Language is en-GB."
                ),
            },
        ),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )


@admin.register(ErrorLog)
class ErrorLogAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "source",
        "status_code",
        "error_type",
        "message_preview",
        "user",
        "path_preview",
    )
    list_filter = ("source", "status_code", "error_type")
    search_fields = ("message", "path", "error_type", "user__email", "traceback")
    readonly_fields = (
        "source",
        "status_code",
        "error_type",
        "message",
        "traceback",
        "path",
        "method",
        "user",
        "user_agent",
        "app_version",
        "metadata",
        "created_at",
    )
    date_hierarchy = "created_at"

    @admin.display(description="Message")
    def message_preview(self, obj):
        return obj.message[:120]

    @admin.display(description="Path")
    def path_preview(self, obj):
        return obj.path[:80]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ModelUsageLog)
class ModelUsageLogAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "operation",
        "model",
        "success",
        "user",
        "frame_id",
        "audio_seconds",
        "total_tokens",
        "latency_ms",
    )
    list_filter = ("operation", "model", "success")
    search_fields = ("operation", "model", "user__email", "frame_id")
    readonly_fields = (
        "user",
        "frame_id",
        "operation",
        "model",
        "success",
        "audio_seconds",
        "input_chars",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "latency_ms",
        "app_version",
        "metadata",
        "created_at",
    )
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(TrafficHit)
class TrafficHitAdmin(admin.ModelAdmin):
    list_display = ("day", "path", "referrer", "views", "first_seen", "last_seen")
    list_filter = ("day",)
    search_fields = ("path", "referrer")
    readonly_fields = (
        "day",
        "path",
        "referrer",
        "visitor_hash",
        "views",
        "first_seen",
        "last_seen",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(SupportRequest)
class SupportRequestAdmin(admin.ModelAdmin):
    list_display = ("created_at", "email", "topic", "user", "message_preview")
    list_filter = ("topic",)
    search_fields = ("email", "message", "user__email")
    readonly_fields = ("user", "email", "topic", "message", "created_at")
    date_hierarchy = "created_at"

    @admin.display(description="Message")
    def message_preview(self, obj):
        return obj.message[:120]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
