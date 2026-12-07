from django import template

from django.utils.safestring import mark_safe

from core.blog import post_json_ld_blocks, render_blog_body

register = template.Library()


@register.filter(name="blog_body")
def blog_body(value):
    """Render blog post body with safe markdown, subheadings, bold and bare URL links."""
    return render_blog_body(value or "")


@register.filter(name="blog_jsonld")
def blog_jsonld(post):
    """schema.org JSON-LD blocks for a published post (empty for drafts)."""
    if not post.is_published:
        return []
    return [mark_safe(block) for block in post_json_ld_blocks(post)]
