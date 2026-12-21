"""Render blog body text: safe links, subheadings, bold, lists, Q&A and structured data."""

from __future__ import annotations

import html
import json
import re

from django.templatetags.static import static
from django.utils.safestring import mark_safe

from .public_urls import public_absolute_url

# [label](https://example.com) or [label](/relative/path)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
# Bare http(s) URLs; trailing punctuation (including a closing ** for bold) is left outside the link.
_BARE_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_TRAILING_PUNCT = ".,;:)]}\"'*"
# **bold** on a single line.
_BOLD_RE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
# Whole-line block markers. A single "#" is reserved for the page H1.
_HEADING_RE = re.compile(r"^(#{2,3})[ \t]+(\S.*)$")
_BULLET_RE = re.compile(r"^-[ \t]+(\S.*)$")
_NUMBERED_RE = re.compile(r"^(\d{1,3})\.[ \t]+(\S.*)$")
# FAQ: "Q: question" then "A: answer" (the A: is optional on continuation lines).
_QUESTION_RE = re.compile(r"^Q:[ \t]*(\S.*)$")
_ANSWER_RE = re.compile(r"^A:[ \t]*(.*)$")
_TAG_RE = re.compile(r"<[^>]+>")


def _allowed_href(url: str) -> str | None:
    url = (url or "").strip()
    if not url:
        return None
    lower = url.lower()
    if lower.startswith(("http://", "https://", "mailto:")):
        return url
    # Same-site paths only (no protocol-relative //evil.com).
    # Expand to the canonical https host so crawlers skip redirect hops.
    if url.startswith("/") and not url.startswith("//"):
        return public_absolute_url(url)
    return None


def _inline_html(raw: str) -> str:
    """Escape the body, then add links and bold. Line breaks are kept for block parsing."""
    text = raw or ""
    tokens: list[str] = []

    def stash(snippet: str) -> str:
        tokens.append(snippet)
        return f"\x00{len(tokens) - 1}\x00"

    def link_html(label: str, href: str) -> str:
        return (
            f'<a class="text-link blog-link" href="{html.escape(href, quote=True)}" '
            f'rel="noopener noreferrer">{html.escape(label)}</a>'
        )

    def replace_md(match: re.Match[str]) -> str:
        label, url = match.group(1), match.group(2)
        href = _allowed_href(url)
        if not href:
            return match.group(0)
        return stash(link_html(label, href))

    text = _MD_LINK_RE.sub(replace_md, text)

    def replace_bare(match: re.Match[str]) -> str:
        url = match.group(0)
        trailing = ""
        while url and url[-1] in _TRAILING_PUNCT:
            trailing = url[-1] + trailing
            url = url[:-1]
        href = _allowed_href(url)
        if not href:
            return match.group(0)
        return stash(link_html(url, href)) + trailing

    text = _BARE_URL_RE.sub(replace_bare, text)
    text = html.escape(text)
    text = _BOLD_RE.sub(r"<strong>\1</strong>", text)
    for index, snippet in enumerate(tokens):
        text = text.replace(f"\x00{index}\x00", snippet)
    return text.replace("\r\n", "\n")


def _parse_blocks(text: str) -> list[dict]:
    """Split the inline-formatted body into paragraphs, headings, lists and FAQ blocks."""
    blocks: list[dict] = []
    paragraph: list[str] = []
    bullet_list: dict | None = None
    faq: dict | None = None

    def close_paragraph():
        if paragraph:
            blocks.append({"type": "p", "lines": list(paragraph)})
            paragraph.clear()

    def close_list():
        nonlocal bullet_list
        if bullet_list is not None:
            blocks.append(bullet_list)
            bullet_list = None

    def close_faq():
        nonlocal faq
        faq = None

    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            close_paragraph()
            close_list()
            close_faq()
            continue

        heading = _HEADING_RE.match(line)
        if heading:
            close_paragraph()
            close_list()
            close_faq()
            blocks.append(
                {"type": "h", "level": len(heading.group(1)), "html": heading.group(2)}
            )
            continue

        question = _QUESTION_RE.match(line)
        if question:
            close_paragraph()
            close_list()
            if faq is None:
                faq = {"type": "faq", "items": []}
                blocks.append(faq)
            faq["items"].append({"q": question.group(1), "a": []})
            continue

        bullet = _BULLET_RE.match(line)
        numbered = None if bullet else _NUMBERED_RE.match(line)
        if bullet or numbered:
            close_paragraph()
            close_faq()
            kind = "ul" if bullet else "ol"
            if bullet_list is None or bullet_list["type"] != kind:
                close_list()
                start = int(numbered.group(1)) if numbered else 1
                bullet_list = {"type": kind, "start": start, "items": []}
            bullet_list["items"].append(bullet.group(1) if bullet else numbered.group(2))
            continue

        if faq is not None and faq["items"]:
            answer = _ANSWER_RE.match(line)
            faq["items"][-1]["a"].append(answer.group(1).strip() if answer else line)
            continue

        close_list()
        paragraph.append(raw_line)

    close_paragraph()
    close_list()
    close_faq()
    return blocks


def _render_blocks(blocks: list[dict]) -> str:
    parts: list[str] = []
    for block in blocks:
        kind = block["type"]
        if kind == "p":
            parts.append("<p>" + "<br>".join(block["lines"]) + "</p>")
        elif kind == "h":
            level = block["level"]
            parts.append(f"<h{level}>{block['html']}</h{level}>")
        elif kind == "ul":
            items = "".join(f"<li>{item}</li>" for item in block["items"])
            parts.append(f"<ul>{items}</ul>")
        elif kind == "ol":
            open_tag = "<ol>" if block["start"] == 1 else f'<ol start="{block["start"]}">'
            items = "".join(f"<li>{item}</li>" for item in block["items"])
            parts.append(f"{open_tag}{items}</ol>")
        elif kind == "faq":
            inner: list[str] = []
            for item in block["items"]:
                inner.append(f"<h3>{item['q']}</h3>")
                answer = [line for line in item["a"] if line]
                if answer:
                    inner.append("<p>" + "<br>".join(answer) + "</p>")
            parts.append('<div class="blog-faq">' + "".join(inner) + "</div>")
    return "\n".join(parts)


def render_blog_body(raw: str) -> str:
    """Render a post body to safe HTML.

    Supported: paragraphs (blank line between), line breaks, ``##``/``###``
    subheadings, ``**bold**``, ``- `` bullets, ``1. `` numbered lists,
    ``Q:``/``A:`` FAQ items, ``[label](url)`` links and bare URLs.
    """
    return mark_safe(_render_blocks(_parse_blocks(_inline_html(raw))))


def _plain(fragment: str) -> str:
    return html.unescape(_TAG_RE.sub("", fragment)).strip()


def faq_entries(body: str) -> list[dict]:
    """schema.org Question entries for every FAQ item that has an answer."""
    entries: list[dict] = []
    for block in _parse_blocks(_inline_html(body)):
        if block["type"] != "faq":
            continue
        for item in block["items"]:
            question = _plain(item["q"])
            answer = " ".join(
                text for text in (_plain(line) for line in item["a"] if line) if text
            )
            if question and answer:
                entries.append(
                    {
                        "@type": "Question",
                        "name": question,
                        "acceptedAnswer": {"@type": "Answer", "text": answer},
                    }
                )
    return entries


def post_structured_data(post) -> dict:
    """schema.org BlogPosting for a post."""
    url = public_absolute_url(post.get_absolute_url())
    image = public_absolute_url(static("img/og-image.png"))
    if post.byline.strip():
        author = {"@type": "Person", "name": post.byline.strip()}
    else:
        author = {"@type": "Organization", "name": "Ramble", "url": public_absolute_url("/")}
    data = {
        "@context": "https://schema.org",
        "@type": "BlogPosting",
        "headline": post.display_heading[:110],
        "description": post.seo_description,
        "url": url,
        "mainEntityOfPage": {"@type": "WebPage", "@id": url},
        "inLanguage": "en-GB",
        "image": image,
        "author": author,
        "publisher": {
            "@type": "Organization",
            "name": "Ramble",
            "url": public_absolute_url("/"),
        },
    }
    if post.published_at:
        data["datePublished"] = post.published_at.isoformat()
    if post.updated_at:
        data["dateModified"] = post.updated_at.isoformat()
    return data


def homepage_structured_data(*, app_store_url: str = "") -> list[dict]:
    """schema.org Organization, WebSite and SoftwareApplication for the homepage."""
    from django.conf import settings

    home = public_absolute_url("/")
    logo = public_absolute_url(static("img/og-image.png"))
    store = (app_store_url or getattr(settings, "APP_STORE_URL", "") or "").strip()
    description = (
        "Speak into your iPhone. Ramble turns what you say into readable notes, "
        "ready to use on your phone or computer."
    )
    organization = {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": "Ramble",
        "url": home,
        "logo": logo,
        "description": description,
    }
    if store:
        organization["sameAs"] = [store]
    website = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": "Ramble",
        "url": home,
        "description": description,
        "inLanguage": "en-GB",
        "publisher": {"@type": "Organization", "name": "Ramble", "url": home},
    }
    blocks = [organization, website]
    if store:
        blocks.append(
            {
                "@context": "https://schema.org",
                "@type": "SoftwareApplication",
                "name": "Ramble",
                "applicationCategory": "UtilitiesApplication",
                "operatingSystem": "iOS",
                "url": home,
                "description": description,
                "offers": {
                    "@type": "Offer",
                    "price": "9.99",
                    "priceCurrency": "GBP",
                    "url": store,
                },
                "downloadUrl": store,
            }
        )
    return blocks


def _json_for_script(data: dict) -> str:
    """JSON safe to place inside a <script type="application/ld+json"> tag."""
    text = json.dumps(data, ensure_ascii=False)
    # Stop the JSON from closing the script tag or starting HTML.
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def post_json_ld_blocks(post) -> list[str]:
    """One JSON-LD string per block: BlogPosting, plus FAQPage when the post has Q&A."""
    blocks = [_json_for_script(post_structured_data(post))]
    entries = faq_entries(post.body)
    if entries:
        blocks.append(
            _json_for_script(
                {
                    "@context": "https://schema.org",
                    "@type": "FAQPage",
                    "mainEntity": entries,
                }
            )
        )
    return blocks


def homepage_json_ld_blocks(*, app_store_url: str = "") -> list[str]:
    """JSON-LD strings for the homepage Organization, WebSite and app markup."""
    return [
        _json_for_script(block)
        for block in homepage_structured_data(app_store_url=app_store_url)
    ]


_BROKEN_SPEECH_PATH = "/speech-to-text-that-keeps-your-words/"
_LIVE_SPEECH_PATH = "/speech-to-text-for-writers/"
_BROKEN_SPEECH_URLS = (
    f"https://yourramble.com{_BROKEN_SPEECH_PATH}",
    f"https://www.yourramble.com{_BROKEN_SPEECH_PATH}",
    f"http://yourramble.com{_BROKEN_SPEECH_PATH}",
    f"http://www.yourramble.com{_BROKEN_SPEECH_PATH}",
    _BROKEN_SPEECH_PATH,
)
_LIVE_SPEECH_URL = f"https://yourramble.com{_LIVE_SPEECH_PATH}"


def rewrite_broken_speech_to_text_links(body: str) -> str:
    """Point retired /speech-to-text-that-keeps-your-words/ links at the live writers post."""
    updated = body or ""
    for old in _BROKEN_SPEECH_URLS:
        replacement = _LIVE_SPEECH_URL if old.startswith("http") else _LIVE_SPEECH_PATH
        updated = updated.replace(old, replacement)
    return updated.replace(
        "/speech-to-text-that-keeps-your-words)",
        f"{_LIVE_SPEECH_PATH})",
    )
