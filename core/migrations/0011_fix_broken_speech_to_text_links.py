from django.db import migrations

OLD_PATH = "/speech-to-text-that-keeps-your-words/"
NEW_PATH = "/speech-to-text-for-writers/"
OLD_URLS = (
    f"https://yourramble.com{OLD_PATH}",
    f"https://www.yourramble.com{OLD_PATH}",
    f"http://yourramble.com{OLD_PATH}",
    f"http://www.yourramble.com{OLD_PATH}",
    OLD_PATH,
)
NEW_URL = f"https://yourramble.com{NEW_PATH}"


def _rewrite(body: str) -> str:
    updated = body or ""
    for old in OLD_URLS:
        replacement = NEW_URL if old.startswith("http") else NEW_PATH
        updated = updated.replace(old, replacement)
    return updated.replace("/speech-to-text-that-keeps-your-words)", f"{NEW_PATH})")


def fix_broken_links(apps, schema_editor):
    BlogPost = apps.get_model("core", "BlogPost")
    for post in BlogPost.objects.all().iterator():
        body = post.body or ""
        updated = _rewrite(body)
        if updated != body:
            post.body = updated
            post.save(update_fields=["body"])


def unfix_broken_links(apps, schema_editor):
    BlogPost = apps.get_model("core", "BlogPost")
    for post in BlogPost.objects.all().iterator():
        body = post.body or ""
        updated = body.replace(NEW_URL, OLD_URLS[0]).replace(NEW_PATH, OLD_PATH)
        if updated != body:
            post.body = updated
            post.save(update_fields=["body"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0010_blogsection"),
    ]

    operations = [
        migrations.RunPython(fix_broken_links, unfix_broken_links),
    ]
