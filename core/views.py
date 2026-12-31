from datetime import datetime, timedelta, timezone

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.views.decorators.http import require_POST

from .error_pages import render_error_page
from .forms import BlogPostForm, BlogSectionForm, SupportRequestForm
from .logging import log_web_error
from .models import BlogPost, BlogSection
from .public_urls import public_absolute_url

BLOG_PAGE_SIZE = 10

# Browsers/bots probe these at the site root; don't spam ErrorLog when they 404.
_NOISE_404_PATHS = frozenset(
    {
        "/favicon.ico",
        "/favicon.png",
        "/apple-touch-icon.png",
        "/apple-touch-icon-precomposed.png",
    }
)


def _require_superuser(request):
    if not request.user.is_superuser:
        raise PermissionDenied


def _log_and_render(request, *, template, status_code, message, exception):
    log_web_error(
        request=request,
        message=message,
        status_code=status_code,
        error_type=type(exception).__name__,
        exc=exception,
    )
    return render_error_page(request, template, status_code=status_code)


def page_not_found(request, exception):
    if request.path in _NOISE_404_PATHS:
        return render_error_page(request, "errors/404.html", status_code=404)
    return _log_and_render(
        request,
        template="errors/404.html",
        status_code=404,
        message=str(exception) or "Page not found",
        exception=exception,
    )


def favicon_ico(_request):
    return redirect(static("img/favicon.ico"), permanent=True)


def favicon_png(_request):
    return redirect(static("img/favicon-32.png"), permanent=True)


def permission_denied(request, exception):
    return _log_and_render(
        request,
        template="errors/403.html",
        status_code=403,
        message=str(exception) or "Permission denied",
        exception=exception,
    )


def bad_request(request, exception):
    return _log_and_render(
        request,
        template="errors/400.html",
        status_code=400,
        message=str(exception) or "Bad request",
        exception=exception,
    )


def server_error(request):
    exc = getattr(request, "ramble_uncaught_exception", None)
    if exc is not None:
        log_web_error(
            request=request,
            message=str(exc) or type(exc).__name__,
            status_code=500,
            exc=exc,
        )
    else:
        log_web_error(
            request=request,
            message="Internal server error",
            status_code=500,
        )
    return render_error_page(request, "errors/500.html", status_code=500)


def robots_txt(request):
    # Keep Disallow paths generic — never advertise the real ADMIN_URL.
    public_allows = [
        "Allow: /",
        "Allow: /llms.txt",
        "Allow: /sitemap.xml",
        "Allow: /privacy/",
        "Allow: /terms/",
        "Allow: /support/",
        "Allow: /blog/",
        "Allow: /estate-agents/",
        *[
            f"Allow: /{slug}/"
            for slug in BlogSection.objects.values_list("slug", flat=True)
            if slug != "estate-agents"
        ],
        "Allow: /signup/",
        "Allow: /login/",
    ]
    private_disallows = [
        "Disallow: /admin/",
        "Disallow: /mcp",
        "Disallow: /mcp/",
        "Disallow: /mcp/grok",
        "Disallow: /mcp/grok/",
        "Disallow: /oauth/",
        "Disallow: /api/",
        "Disallow: /healthz",
        "Disallow: /roll/",
        "Disallow: /library/",
        "Disallow: /albums/",
        "Disallow: /notes/",
        "Disallow: /settings/",
        "Disallow: /crm/",
        "Disallow: /kpi/",
        "Disallow: /blog/new/",
        "Disallow: /blog/sections/",
        "Disallow: /t/",
        "Disallow: /logout/",
        "Disallow: /forgot-password/",
        "Disallow: /signup/success/",
        "Disallow: /signup/cancel/",
    ]
    # Training / extended-use tokens only — search bots (OAI-SearchBot, PerplexityBot, …)
    # inherit User-agent: * and may index public pages. These groups may read llms.txt
    # and legal pages only, matching our no-training commitment in /privacy/.
    training_agents = [
        "GPTBot",
        "ClaudeBot",
        "Google-Extended",
        "Applebot-Extended",
        "CCBot",
        "Meta-ExternalAgent",
    ]

    training_allows = [
        "Disallow: /",
        "Allow: /llms.txt",
        "Allow: /privacy/",
        "Allow: /terms/",
    ]
    lines = [
        "# Ramble (yourramble.com)",
        "# Public product, blog, privacy and terms pages are crawlable.",
        "# Account, note, API and admin paths are not.",
        "# LLMs: use /llms.txt for product and data summary; /privacy/ and /terms/ for legal text.",
        "# Search bots (not listed below) may crawl public marketing pages via User-agent: *.",
        "",
        "User-agent: *",
        *public_allows,
        *private_disallows,
        "",
        "# AI training / extended-use tokens — llms.txt and legal pages only",
    ]
    for agent in training_agents:
        lines.extend(
            [
                "",
                f"User-agent: {agent}",
                *training_allows,
            ]
        )
    lines.extend(
        [
            "",
            f"Sitemap: {public_absolute_url('/sitemap.xml', request)}",
        ]
    )
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")


def sitemap_xml(request):
    """Public marketing URLs for classic search crawlers."""
    # lastmod = date the page content last really changed (W3C Datetime / YYYY-MM-DD).
    pages = [
        ("/", "2026-12-20"),
        ("/estate-agents/", "2026-12-23"),
        ("/signup/", "2026-11-09"),
        ("/privacy/", "2026-12-31"),
        ("/terms/", "2026-12-31"),
        ("/support/", "2026-10-06"),
        ("/blog/", "2026-11-24"),
    ]
    published = list(
        BlogPost.objects.filter(is_published=True).exclude(published_at=None)
    )
    section_slugs = {
        slug
        for slug in BlogSection.objects.values_list("slug", flat=True)
    }
    for section_slug in sorted(section_slugs):
        if section_slug == "estate-agents":
            continue
        section_posts = [p for p in published if p.section == section_slug]
        if not section_posts:
            continue
        lastmod = max(
            (post.updated_at or post.published_at).date().isoformat()
            for post in section_posts
        )
        pages.append((f"/{section_slug}/", lastmod))
    url_entries = []
    for path, lastmod in pages:
        loc = public_absolute_url(path, request)
        url_entries.append(
            "  <url>\n"
            f"    <loc>{loc}</loc>\n"
            f"    <lastmod>{lastmod}</lastmod>\n"
            "  </url>"
        )
    for post in published:
        lastmod = (post.updated_at or post.published_at).date().isoformat()
        loc = public_absolute_url(post.get_absolute_url(), request)
        url_entries.append(
            "  <url>\n"
            f"    <loc>{loc}</loc>\n"
            f"    <lastmod>{lastmod}</lastmod>\n"
            "  </url>"
        )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(url_entries)
        + "\n</urlset>\n"
    )
    return HttpResponse(body, content_type="application/xml; charset=utf-8")


def llms_txt(request):
    """LLM-oriented site map following https://llmstxt.org/"""
    response = render(
        request,
        "llms.txt",
        {
            "home": public_absolute_url("/", request),
            "app_store": getattr(
                settings,
                "APP_STORE_URL",
                "https://apps.apple.com/gb/app/ramble-talk-to-text-notes/id6810091886",
            ),
        },
        content_type="text/plain; charset=utf-8",
    )

    # Keep new publications discoverable without duplicating curated links.
    curated = response.content.decode()

    def append_link(item, title, description):
        url = public_absolute_url(item.get_absolute_url(), request)
        if f"]({url})" not in curated:
            response.write(f"- [{title}]({url}): {description}\n")

    posts = BlogPost.objects.filter(is_published=True, published_at__isnull=False)
    for post in posts.filter(section=BlogPost.BLOG_SECTION):
        append_link(post, post.display_heading, post.seo_description)
    for section in BlogSection.objects.order_by("name"):
        section_posts = posts.filter(section=section.slug)
        if section_posts:
            append_link(section, section.name, section.llms_blurb)
            for post in section_posts:
                append_link(post, post.display_heading, post.seo_description)
    return response


def security_txt(request):
    expires = (datetime.now(timezone.utc) + timedelta(days=364)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    body = (
        f"Contact: {public_absolute_url('/support/', request)}\n"
        f"Expires: {expires}\n"
        f"Preferred-Languages: en\n"
        f"Canonical: {public_absolute_url('/.well-known/security.txt', request)}\n"
        f"Policy: {public_absolute_url('/privacy/', request)}\n"
    )
    return HttpResponse(body, content_type="text/plain; charset=utf-8")


def support(request):
    if request.method == "POST":
        form = SupportRequestForm(request.POST)
        if form.is_valid():
            support_request = form.save(commit=False)
            if request.user.is_authenticated:
                support_request.user = request.user
            support_request.save()
            messages.success(
                request,
                "Thanks — we received your message and will reply by email.",
            )
            return redirect("notes:support")
    else:
        initial = {}
        if request.user.is_authenticated:
            initial["email"] = request.user.email
        form = SupportRequestForm(initial=initial)

    return render(request, "pages/support.html", {"form": form})


def _posts_for_section(section):
    return BlogPost.objects.filter(is_published=True, section=section)


def _drafts_for_section(request, section):
    if request.user.is_authenticated and request.user.is_superuser:
        return list(BlogPost.objects.filter(is_published=False, section=section))
    return []


def _attach_section_labels(posts):
    """Avoid N+1 when the editor list shows section names."""
    posts = list(posts)
    slugs = {post.section for post in posts if post.section}
    if not slugs:
        return posts
    names = dict(
        BlogSection.objects.filter(slug__in=slugs).values_list("slug", "name")
    )
    for post in posts:
        if post.section:
            post._section_name = names.get(post.section, post.section)
    return posts


def audience_sections(*, exclude_slug=""):
    """Public sections that have at least one published post."""
    slugs = (
        BlogPost.objects.filter(is_published=True)
        .exclude(section="")
        .values_list("section", flat=True)
        .distinct()
    )
    qs = BlogSection.objects.filter(slug__in=slugs).order_by("name")
    if exclude_slug:
        qs = qs.exclude(slug=exclude_slug)
    return list(qs)


def _paginate_posts(request, queryset):
    page_obj = Paginator(queryset, BLOG_PAGE_SIZE).get_page(request.GET.get("page"))
    return page_obj, _attach_section_labels(page_obj.object_list)


def blog_list(request):
    # Blog index lists every published post (main blog + section articles).
    is_editor = request.user.is_authenticated and request.user.is_superuser
    page_obj, posts = _paginate_posts(
        request, BlogPost.objects.filter(is_published=True)
    )
    drafts = (
        _attach_section_labels(BlogPost.objects.filter(is_published=False))
        if is_editor
        else []
    )
    return render(
        request,
        "pages/blog_list.html",
        {
            "posts": posts,
            "page_obj": page_obj,
            "drafts": drafts,
            "nav_section": "blog",
            "show_section_labels": True,
            "audience_sections": audience_sections(),
        },
    )


def section_list(request, section_slug):
    section = get_object_or_404(BlogSection, slug=section_slug)
    page_obj, posts = _paginate_posts(request, _posts_for_section(section.slug))
    return render(
        request,
        "pages/section_list.html",
        {
            "blog_section": section,
            "posts": posts,
            "page_obj": page_obj,
            "drafts": _drafts_for_section(request, section.slug),
            "nav_section": "blog",
            "audience_sections": audience_sections(exclude_slug=section.slug),
        },
    )


# Keep the old celebrants name for reverse() / bookmarks.
def celebrants_list(request):
    return section_list(request, "celebrants")


def _article_detail(request, slug, *, section):
    post = get_object_or_404(BlogPost, slug=slug, section=section)
    if not post.is_published:
        if not (request.user.is_authenticated and request.user.is_superuser):
            raise Http404()
    section_obj = None
    if post.section:
        section_obj = BlogSection.objects.filter(slug=post.section).first()
        if section_obj:
            post._section_name = section_obj.name
    return render(
        request,
        "pages/blog_detail.html",
        {
            "post": post,
            "blog_section": section_obj,
            "nav_section": "blog",
        },
    )


def root_slug(request, slug):
    """Single path segment: a section index, or a main-blog post."""
    if BlogSection.objects.filter(slug=slug).exists():
        return section_list(request, slug)
    moved = (
        BlogPost.objects.filter(slug=slug)
        .exclude(section=BlogPost.BLOG_SECTION)
        .first()
    )
    if moved and (
        moved.is_published
        or (request.user.is_authenticated and request.user.is_superuser)
    ):
        return redirect(moved.get_absolute_url(), permanent=True)
    return _article_detail(request, slug, section=BlogPost.BLOG_SECTION)


def blog_detail(request, slug):
    return _article_detail(request, slug, section=BlogPost.BLOG_SECTION)


def section_detail(request, section_slug, slug):
    get_object_or_404(BlogSection, slug=section_slug)
    return _article_detail(request, slug, section=section_slug)


def celebrants_detail(request, slug):
    return section_detail(request, "celebrants", slug)


def _is_draft_save(request):
    return request.POST.get("save_draft") == "1"


@login_required
def blog_create(request):
    _require_superuser(request)
    initial = {}
    default_section = (request.GET.get("section") or "").strip()
    if default_section and BlogSection.objects.filter(slug=default_section).exists():
        initial["section"] = default_section
    form = BlogPostForm(initial=initial)
    if request.method == "POST":
        as_draft = _is_draft_save(request)
        form = BlogPostForm(request.POST, as_draft=as_draft)
        if form.is_valid():
            post = form.save(commit=False)
            post.author = request.user
            post.save()
            if as_draft:
                messages.success(request, "Draft saved.")
                return redirect(post.get_edit_url())
            messages.success(request, "Post saved.")
            return redirect(post.get_absolute_url())
    return render(
        request,
        "pages/blog_edit.html",
        {
            "form": form,
            "editing": None,
            "nav_section": "blog",
        },
    )


def _article_edit(request, slug, *, section):
    _require_superuser(request)
    post = get_object_or_404(BlogPost, slug=slug, section=section)
    form = BlogPostForm(instance=post)
    if request.method == "POST":
        # Saving as a draft never unpublishes a live post.
        as_draft = _is_draft_save(request) and not post.is_published
        form = BlogPostForm(request.POST, instance=post, as_draft=as_draft)
        if form.is_valid():
            post = form.save()
            if as_draft:
                messages.success(request, "Draft saved.")
                return redirect(post.get_edit_url())
            messages.success(request, "Post updated.")
            return redirect(post.get_absolute_url())
    return render(
        request,
        "pages/blog_edit.html",
        {
            "form": form,
            "editing": post,
            "nav_section": "blog",
        },
    )


@login_required
def blog_edit(request, slug):
    return _article_edit(request, slug, section=BlogPost.BLOG_SECTION)


@login_required
def section_edit_post(request, section_slug, slug):
    get_object_or_404(BlogSection, slug=section_slug)
    return _article_edit(request, slug, section=section_slug)


@login_required
def celebrants_edit(request, slug):
    return section_edit_post(request, "celebrants", slug)


def _article_delete(request, slug, *, section, list_redirect):
    _require_superuser(request)
    post = get_object_or_404(BlogPost, slug=slug, section=section)
    post.delete()
    messages.success(request, "Post deleted.")
    return redirect(list_redirect)


@login_required
@require_POST
def blog_delete(request, slug):
    return _article_delete(
        request, slug, section=BlogPost.BLOG_SECTION, list_redirect="notes:blog"
    )


@login_required
@require_POST
def section_delete_post(request, section_slug, slug):
    get_object_or_404(BlogSection, slug=section_slug)
    return _article_delete(
        request,
        slug,
        section=section_slug,
        list_redirect=f"/{section_slug}/",
    )


@login_required
@require_POST
def celebrants_delete(request, slug):
    return _article_delete(
        request,
        slug,
        section="celebrants",
        list_redirect="notes:celebrants",
    )


@login_required
def section_manage_list(request):
    _require_superuser(request)
    sections = list(BlogSection.objects.order_by("name"))
    counts = {
        row["section"]: row["n"]
        for row in BlogPost.objects.exclude(section="")
        .values("section")
        .annotate(n=Count("id"))
    }
    for section in sections:
        section.post_count = counts.get(section.slug, 0)
    return render(
        request,
        "pages/section_manage_list.html",
        {
            "sections": sections,
            "nav_section": "blog",
        },
    )


@login_required
def section_create(request):
    _require_superuser(request)
    form = BlogSectionForm()
    if request.method == "POST":
        form = BlogSectionForm(request.POST)
        if form.is_valid():
            section = form.save()
            messages.success(request, f"Section “{section.name}” created.")
            return redirect("notes:section_manage")
    return render(
        request,
        "pages/section_edit.html",
        {
            "form": form,
            "editing": None,
            "nav_section": "blog",
        },
    )


@login_required
def section_edit(request, section_slug):
    _require_superuser(request)
    section = get_object_or_404(BlogSection, slug=section_slug)
    old_slug = section.slug
    form = BlogSectionForm(instance=section)
    if request.method == "POST":
        form = BlogSectionForm(request.POST, instance=section)
        if form.is_valid():
            section = form.save()
            if section.slug != old_slug:
                BlogPost.objects.filter(section=old_slug).update(section=section.slug)
            messages.success(request, f"Section “{section.name}” updated.")
            return redirect("notes:section_manage")
    return render(
        request,
        "pages/section_edit.html",
        {
            "form": form,
            "editing": section,
            "nav_section": "blog",
        },
    )


@login_required
@require_POST
def section_delete(request, section_slug):
    _require_superuser(request)
    section = get_object_or_404(BlogSection, slug=section_slug)
    if BlogPost.objects.filter(section=section.slug).exists():
        messages.error(
            request,
            f"Move or delete posts in “{section.name}” before deleting the section.",
        )
        return redirect("notes:section_manage")
    name = section.name
    section.delete()
    messages.success(request, f"Section “{name}” deleted.")
    return redirect("notes:section_manage")
