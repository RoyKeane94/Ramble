"""Estate-agent landing page guides and structured data."""

from __future__ import annotations

import json

from core.blog import homepage_structured_data
from core.models import BlogPost
from core.public_urls import public_absolute_url

ESTATE_SECTION_SLUG = "estate-agents"

# Known estate slugs, used to group the hub and to assign posts to the
# Estate agents section. Unpublished drafts stay off the public hub.
# Draft 23 keeps slug estate-agents and stays unpublished so /estate-agents/
# remains the landing page.
ESTATE_HUB_DRAFT_SLUG = "estate-agents"

ESTATE_OVERVIEW_GUIDES = (
    ("dictation-for-estate-agents", "Dictation for estate agents"),
    ("estate-agent-notes-app-for-iphone", "Estate agent notes app for iPhone"),
)

ESTATE_GUIDE_CLUSTERS = (
    (
        "Viewings and feedback",
        (
            (
                "how-to-write-viewing-feedback-for-vendors",
                "How to write viewing feedback for vendors",
            ),
            ("follow-up-after-a-viewing", "Follow up after a viewing"),
            ("block-viewing-notes", "Block viewing notes"),
            ("second-viewing-notes", "Second viewing notes"),
            ("saturday-viewings-recap", "Saturday viewings recap"),
            ("applicant-registration-notes", "Applicant registration notes"),
        ),
    ),
    (
        "Valuations and instructions",
        (
            (
                "what-to-get-down-after-a-valuation",
                "What to get down after a valuation",
            ),
            (
                "price-reduction-conversation-notes",
                "Price reduction conversation notes",
            ),
            (
                "property-particulars-walk-round-notes",
                "Walk-round notes for property particulars",
            ),
            ("canvassing-follow-up-notes", "Canvassing follow-up notes"),
            ("new-instruction-notes", "New instruction notes"),
            ("empty-property-visit-notes", "Empty property visit notes"),
        ),
    ),
    (
        "Offers and sales progression",
        (
            ("offer-negotiation-call-notes", "Offer and negotiation call notes"),
            ("sales-progression-call-notes", "Sales progression call notes"),
            ("negotiator-handover-notes", "Handover notes between negotiators"),
            ("sale-fell-through-notes", "Notes after a sale falls through"),
            ("survey-renegotiation-notes", "Survey renegotiation notes"),
        ),
    ),
    (
        "Lettings and end-of-day CRM",
        (
            ("lettings-viewing-notes", "Lettings viewing notes"),
            ("landlord-update-call-notes", "Landlord update call notes"),
            ("mid-term-inspection-notes", "Mid-term inspection notes"),
            (
                "check-out-walk-round-notes",
                "Check-in and check-out walk-round notes",
            ),
            ("tenant-notice-call-notes", "Tenant notice call notes"),
            ("end-of-day-crm-write-up", "End-of-day CRM write-up"),
        ),
    ),
)

ESTATE_FAQS = (
    (
        "Do I need to record the viewing?",
        "No. Afterwards, open Ramble and say what you want to remember.",
    ),
    (
        "Will Ramble rewrite what I say?",
        "Ramble removes fillers and false starts and adds punctuation. "
        "It keeps your wording and the detail you include. Check important "
        "names, dates and figures before using a note.",
    ),
    (
        "Can I access my notes on my computer?",
        "Yes. Sign in at yourramble.com/login/ with the email and password "
        "you use on your iPhone. Once a note has synced, you can read, edit "
        "or copy it on either device.",
    ),
    (
        "Can I use it with my CRM?",
        "Open your note on your computer and copy the relevant text into your CRM.",
    ),
    (
        "How do I get started?",
        "Create your account on the website, download the iPhone app and "
        "sign in with the same account.",
    ),
    (
        "How much does it cost?",
        "The website offers a 7-day free trial, then £9.99 a month. Cancel "
        "anytime. The standard allowance is 600 transcription minutes per "
        "calendar month.",
    ),
)


def _guide_slugs():
    slugs = [slug for slug, _title in ESTATE_OVERVIEW_GUIDES]
    for _label, items in ESTATE_GUIDE_CLUSTERS:
        slugs.extend(slug for slug, _title in items)
    return slugs


def estate_section_post_slugs():
    """Slugs that belong in the Estate agents section."""
    return [slug for slug in _guide_slugs() if slug != ESTATE_HUB_DRAFT_SLUG]


def _published_estate_posts():
    """Published posts in the Estate agents section, plus catalog posts not yet assigned."""
    published = BlogPost.objects.filter(
        is_published=True,
        published_at__isnull=False,
    )
    posts = list(published.filter(section=ESTATE_SECTION_SLUG))
    seen = {post.slug for post in posts}
    # Until the section assignment lands, keep showing the live catalog posts
    # that still sit on the main blog.
    posts.extend(
        published.filter(
            section=BlogPost.BLOG_SECTION,
            slug__in=estate_section_post_slugs(),
        ).exclude(slug__in=seen)
    )
    return posts


def _published_posts_by_slug():
    return {post.slug: post for post in _published_estate_posts()}


def _guide_link(post, fallback_title):
    return {
        "title": post.display_heading or fallback_title,
        "url": post.get_absolute_url(),
    }


def estate_guide_groups():
    """Published estate guides, grouped for the /estate-agents/ hub."""
    published = _published_posts_by_slug()
    used = set()
    overview = []
    for slug, title in ESTATE_OVERVIEW_GUIDES:
        post = published.get(slug)
        if post:
            overview.append(_guide_link(post, title))
            used.add(slug)

    clusters = []
    for label, items in ESTATE_GUIDE_CLUSTERS:
        links = []
        for slug, title in items:
            post = published.get(slug)
            if post:
                links.append(_guide_link(post, title))
                used.add(slug)
        if links:
            clusters.append({"label": label, "links": links})

    extras = [
        _guide_link(post, post.display_heading)
        for post in published.values()
        if post.slug not in used
    ]
    if extras:
        overview.extend(extras)
    return {"overview": overview, "clusters": clusters}


def _json_for_script(data: dict) -> str:
    text = json.dumps(data, ensure_ascii=False)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def estate_json_ld_blocks(*, app_store_url: str = "") -> list[str]:
    """Homepage Organization/WebSite/app markup, with the web trial as the offer URL."""
    signup = public_absolute_url("/signup/")
    blocks = []
    for block in homepage_structured_data(app_store_url=app_store_url):
        item = dict(block)
        if item.get("@type") == "SoftwareApplication":
            offers = dict(item.get("offers") or {})
            offers["url"] = signup
            item["offers"] = offers
        blocks.append(_json_for_script(item))
    return blocks


def estate_faq_json_ld() -> str:
    return _json_for_script(
        {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": question,
                    "acceptedAnswer": {"@type": "Answer", "text": answer},
                }
                for question, answer in ESTATE_FAQS
            ],
        }
    )
