from django.db import migrations


def seed_estate_agents(apps, schema_editor):
    BlogSection = apps.get_model("core", "BlogSection")
    BlogSection.objects.update_or_create(
        slug="estate-agents",
        defaults={
            "name": "Estate agents",
            "lede": "Viewing and valuation notes, easier said than typed.",
            "meta_description": (
                "Speak into your iPhone between appointments. Ramble turns "
                "viewing and valuation notes into readable text for the office."
            ),
            "llms_description": (
                "Viewing, valuation and vendor-call notes for UK estate agents"
            ),
        },
    )


def unseed_estate_agents(apps, schema_editor):
    BlogSection = apps.get_model("core", "BlogSection")
    BlogSection.objects.filter(slug="estate-agents").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0011_fix_broken_speech_to_text_links"),
    ]

    operations = [
        migrations.RunPython(seed_estate_agents, unseed_estate_agents),
    ]
