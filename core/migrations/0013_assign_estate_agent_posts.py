from django.db import migrations

ESTATE_SECTION_SLUG = "estate-agents"
ESTATE_HUB_DRAFT_SLUG = "estate-agents"

# Published and draft estate guides. Draft 23 keeps slug estate-agents and
# stays unpublished so it does not replace the /estate-agents/ landing page.
ESTATE_POST_SLUGS = (
    "dictation-for-estate-agents",
    "estate-agent-notes-app-for-iphone",
    "how-to-write-viewing-feedback-for-vendors",
    "follow-up-after-a-viewing",
    "block-viewing-notes",
    "second-viewing-notes",
    "saturday-viewings-recap",
    "applicant-registration-notes",
    "what-to-get-down-after-a-valuation",
    "price-reduction-conversation-notes",
    "property-particulars-walk-round-notes",
    "canvassing-follow-up-notes",
    "new-instruction-notes",
    "empty-property-visit-notes",
    "offer-negotiation-call-notes",
    "sales-progression-call-notes",
    "negotiator-handover-notes",
    "sale-fell-through-notes",
    "survey-renegotiation-notes",
    "lettings-viewing-notes",
    "landlord-update-call-notes",
    "mid-term-inspection-notes",
    "check-out-walk-round-notes",
    "tenant-notice-call-notes",
    "end-of-day-crm-write-up",
)


def assign_estate_posts(apps, schema_editor):
    BlogSection = apps.get_model("core", "BlogSection")
    BlogPost = apps.get_model("core", "BlogPost")
    BlogSection.objects.get_or_create(
        slug=ESTATE_SECTION_SLUG,
        defaults={
            "name": "Estate agents",
            "lede": "Viewing and valuation notes, easier said than typed.",
            "meta_description": (
                "Speak into your iPhone after viewings, valuations and vendor calls. "
                "Open readable notes on your computer back at the office."
            ),
            "llms_description": (
                "Viewing, valuation and vendor-call notes for UK estate agents"
            ),
        },
    )
    BlogPost.objects.filter(slug__in=ESTATE_POST_SLUGS).exclude(
        slug=ESTATE_HUB_DRAFT_SLUG
    ).update(section=ESTATE_SECTION_SLUG)
    BlogPost.objects.filter(slug=ESTATE_HUB_DRAFT_SLUG).update(section="")


def unassign_estate_posts(apps, schema_editor):
    BlogPost = apps.get_model("core", "BlogPost")
    BlogPost.objects.filter(
        slug__in=ESTATE_POST_SLUGS,
        section=ESTATE_SECTION_SLUG,
    ).update(section="")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0012_estate_agents_section"),
    ]

    operations = [
        migrations.RunPython(assign_estate_posts, unassign_estate_posts),
    ]
