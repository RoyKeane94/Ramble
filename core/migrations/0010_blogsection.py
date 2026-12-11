from django.db import migrations, models


def seed_celebrants(apps, schema_editor):
    BlogSection = apps.get_model("core", "BlogSection")
    BlogSection.objects.update_or_create(
        slug="celebrants",
        defaults={
            "name": "Celebrants",
            "lede": "Talk the ceremony through while it is fresh. Always your words.",
            "meta_description": (
                "Talk the ceremony through after the family meeting. Ramble tidies "
                "what you say into words you can read any time. Always your words."
            ),
            "llms_description": "Articles for funeral and wedding celebrants",
        },
    )


def unseed_celebrants(apps, schema_editor):
    BlogSection = apps.get_model("core", "BlogSection")
    BlogSection.objects.filter(slug="celebrants").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0009_blogpost_body_help_lists"),
    ]

    operations = [
        migrations.CreateModel(
            name="BlogSection",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "slug",
                    models.SlugField(
                        help_text="URL path: /slug/ and /slug/post-slug/.",
                        max_length=32,
                        unique=True,
                    ),
                ),
                ("name", models.CharField(max_length=80)),
                (
                    "lede",
                    models.TextField(
                        blank=True,
                        default="",
                        help_text="Short intro under the section title on the index page.",
                    ),
                ),
                (
                    "meta_description",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Meta / Open Graph description for the section index.",
                        max_length=155,
                    ),
                ),
                (
                    "llms_description",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="One-line blurb for llms.txt. Defaults to the lede or name.",
                        max_length=200,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ("name",),
            },
        ),
        migrations.AlterField(
            model_name="blogpost",
            name="section",
            field=models.CharField(
                blank=True,
                db_index=True,
                default="",
                help_text=(
                    "Blank for main Blog (/slug/). Otherwise a BlogSection slug "
                    "(/section/slug/)."
                ),
                max_length=32,
            ),
        ),
        migrations.RunPython(seed_celebrants, unseed_celebrants),
    ]
