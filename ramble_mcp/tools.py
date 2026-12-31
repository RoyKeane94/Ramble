import inspect
import json
from datetime import datetime, time, timedelta
from urllib.parse import urlparse
from uuid import UUID

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from accounts.forms import CrmContactForm
from accounts.crm_list import (
    CRM_BOUNCED_CHOICES,
    CRM_CALL_CHOICES,
    CRM_RESPONSE_CHOICES,
    CRM_LAST_CONTACTED_CHOICES,
    CRM_OPENED_CHOICES,
    CRM_SORT_CHOICES,
    CRM_SORT_DEFAULT,
    crm_queryset,
)
from accounts.models import (
    CrmContact,
    crm_contact_type_choices,
    crm_contact_type_label_map,
    ensure_crm_contact_type,
)
from core.forms import BlogPostForm
from core.models import BlogPost, BlogSection
from core.public_urls import public_absolute_url
from notes.models import Album, Note
from notes.search import text_search_q

DEFAULT_LIMIT = 20
MAX_LIMIT = 50
CRM_DEFAULT_LIMIT = 50
CRM_MAX_LIMIT = 100
CRM_BULK_MAX = 500
CRM_BULK_EMAIL_MAX = 50
CRM_EMAIL_FOLLOW_UP_DAYS_DEFAULT = 7
CRM_EMAIL_STAGE_NO_REGRESS = frozenset(
    {
        CrmContact.Stage.REPLIED,
        CrmContact.Stage.SIGNED_UP,
    }
)
PREVIEW_CHARS = 240
STARRED_ALBUM_NAMES = {"starred", "favourites", "favorites"}
CRM_FIELDS = (
    "first_name",
    "business_name",
    "contact_type",
    "region",
    "country",
    "website",
    "email",
    "phone",
    "email_source",
    "source",
    "personalisation_detail",
    "notes",
    "stage",
    "last_contacted_on",
    "last_contacted_channel",
    "next_follow_up_on",
    "do_not_contact",
    "outreach_email_bounced",
    "response",
    "response_reason",
    "tracking_slug",
)
CRM_STAGE_VALUES = {value for value, _label in CrmContact.Stage.choices}
CRM_CHANNEL_VALUES = {value for value, _label in CrmContact.ContactChannel.choices}
def _crm_type_values():
    from accounts.models import crm_contact_type_slugs

    return crm_contact_type_slugs()
CRM_EMAIL_STATUS_VALUES = {
    value for value, _label in CrmContact.OutreachEmailStatus.choices
}
CRM_PATCH_FIELDS = frozenset(
    {
        "first_name",
        "business_name",
        "contact_type",
        "contact_type_label",
        "region",
        "country",
        "website",
        "email",
        "phone",
        "email_source",
        "source",
        "personalisation_detail",
        "notes",
        "stage",
        "last_contacted_on",
        "last_contacted_channel",
        "next_follow_up_on",
        "do_not_contact",
        "outreach_email_bounced",
        "response",
        "response_reason",
        "outreach_email_subject",
        "outreach_email_body",
        "outreach_email_status",
        "tracking_slug",
        "new_tracking_slug",
        "starred",
    }
)
CRM_TOOL_NAMES = frozenset(
    {
        "get_crm_schema",
        "list_crm_contact_types",
        "create_crm_contact_type",
        "list_crm_contacts",
        "get_crm_contact",
        "create_crm_contact",
        "update_crm_contact",
        "delete_crm_contact",
        "bulk_delete_crm_contacts",
        "bulk_update_crm_contacts",
        "log_crm_call",
        "log_crm_email",
        "log_crm_email_sent",
        "bulk_log_crm_emails",
    }
)
BLOG_FIELDS = (
    "title",
    "heading",
    "byline",
    "slug",
    "section",
    "excerpt",
    "meta_description",
    "seo_notes",
    "body",
)
BLOG_TOOL_NAMES = frozenset(
    {
        "list_blog_drafts",
        "get_blog_draft",
        "create_blog_draft",
        "update_blog_draft",
        "publish_blog_post",
        "unpublish_blog_post",
        "delete_blog_post",
    }
)
WEBHOOK_TOOL_NAMES = frozenset(
    {
        "save_take_ready_webhook",
        "clear_take_ready_webhook",
        "get_take_ready_webhook_status",
    }
)


class ToolError(Exception):
    pass


def search_takes(
    user,
    query="",
    album="",
    starred=None,
    since="",
    until="",
    updated_since="",
    limit=DEFAULT_LIMIT,
):
    """Search takes by words, album, starred, and date range."""
    notes = _base_notes(user)
    query = (query or "").strip()
    if query:
        notes = notes.filter(text_search_q(query))
    notes = _apply_album(notes, user, album)
    notes = _apply_starred(notes, starred)
    notes = _apply_created_range(notes, since, until)
    notes = _apply_updated_since(notes, updated_since)
    rows = list(notes[:_clamp_limit(limit)])
    return {
        "count": len(rows),
        "takes": [_summarize(note) for note in rows],
    }


def list_recent_takes(user, since="", until="", updated_since="", limit=DEFAULT_LIMIT):
    """List recent takes, newest first, with an optional date filter."""
    notes = _apply_created_range(_base_notes(user), since, until)
    notes = _apply_updated_since(notes, updated_since)
    rows = list(notes[:_clamp_limit(limit)])
    return {
        "count": len(rows),
        "takes": [_summarize(note) for note in rows],
    }


def get_take(user, take_id):
    """Get one take with its full text, date, length, album and star."""
    note = _get_note(user, take_id)
    data = _summarize(note)
    data["text"] = note.display_text
    data.pop("preview", None)
    return data


def list_albums(user):
    """List albums with take counts."""
    albums = list(Album.objects.filter(user=user).prefetch_related("notes"))
    return {
        "starred_count": Note.objects.filter(user=user, is_starred=True).count(),
        "albums": [
            {
                "id": str(album.id),
                "name": album.name,
                "take_count": album.take_count,
                "updated_at": _iso(album.last_updated),
            }
            for album in albums
        ],
    }


def update_take(user, take_id, album="", starred=None):
    """Move a take to an album and/or star or unstar it."""
    note = _get_note(user, take_id)
    changed = []
    album_changed = False
    album_name = (album or "").strip()
    if album_name:
        target = _resolve_album(user, album_name)
        if not target.notes.filter(pk=note.pk).exists():
            target.notes.add(note)
            album_changed = True
            changed.append(f"added to album {target.name!r}")
        else:
            changed.append(f"already in album {target.name!r}")
    saved_star = False
    if starred is not None:
        flag = _as_bool(starred, "starred")
        if note.is_starred != flag:
            note.is_starred = flag
            note.save(update_fields=["is_starred", "updated_at"])
            saved_star = True
            changed.append("starred" if flag else "unstarred")
        else:
            changed.append("already starred" if flag else "already unstarred")
    if album_changed and not saved_star:
        note.touch()
    if not changed:
        raise ToolError("Pass album (id or name) and/or starred true/false.")
    note.refresh_from_db()
    result = _summarize(note)
    result["changed"] = changed
    return result


def create_album(user, name):
    """Create an album."""
    title = (name or "").strip()
    if not title:
        raise ToolError("Album name is required.")
    album = Album.create_for_user(user, title)
    return {
        "id": str(album.id),
        "name": album.name,
        "take_count": 0,
        "updated_at": _iso(album.created_at),
    }


def webhook_allowed(surface="claude"):
    """Take-ready webhook tools live on the Grok Bot MCP surface only."""
    return surface == "grok"


def crm_allowed(user, auth_method="oauth", surface="claude"):
    """CRM is superuser-only on the Grok Bot MCP token path, not Claude."""
    return bool(
        user
        and user.is_superuser
        and auth_method == "mcp_token"
        and surface == "grok"
    )


def blog_allowed(user, auth_method="oauth", surface="claude"):
    """Blog drafting is superuser-only on the Grok Bot MCP token path."""
    return crm_allowed(user, auth_method=auth_method, surface=surface)


BLOG_LIST_STATUSES = frozenset({"draft", "published", "all"})


def list_blog_drafts(user, query="", section=None, status="draft"):
    """List blog posts (draft, published, or all), most recently edited first."""
    del user  # access checked by call_tool
    status_value = (status or "draft").strip().lower()
    if status_value not in BLOG_LIST_STATUSES:
        raise ToolError("status must be one of: draft, published, all.")
    posts = BlogPost.objects.all().order_by("-updated_at")
    if status_value == "draft":
        posts = posts.filter(is_published=False)
    elif status_value == "published":
        posts = posts.filter(is_published=True)
    if section is not None and section != "":
        posts = posts.filter(section=_blog_section(section))
    q = (query or "").strip()
    if q:
        from django.db.models import Q

        posts = posts.filter(
            Q(title__icontains=q)
            | Q(heading__icontains=q)
            | Q(slug__icontains=q)
            | Q(body__icontains=q)
        )
    rows = list(posts[:CRM_MAX_LIMIT])
    serialized = [_serialize_blog_post(post, include_body=False) for post in rows]
    return {
        "count": len(serialized),
        "status": status_value,
        "posts": serialized,
        "drafts": serialized,
    }


def get_blog_draft(user, slug="", post_id=None):
    """Get one blog post (draft or published) with its full body."""
    del user
    return _serialize_blog_post(_get_blog_post(slug, post_id))


def create_blog_draft(
    user,
    title="",
    body="",
    heading="",
    byline="",
    slug="",
    section="",
    excerpt="",
    meta_description="",
    seo_notes="",
):
    """Create a blog post as an unpublished draft (use publish_blog_post to go live)."""
    form = BlogPostForm(
        {
            "title": title or "",
            "body": body or "",
            "heading": heading or "",
            "byline": byline or "",
            "slug": slug or "",
            "section": _blog_section(section),
            "excerpt": excerpt or "",
            "meta_description": meta_description or "",
            "seo_notes": seo_notes or "",
        },
        as_draft=True,
    )
    if not form.is_valid():
        raise ToolError(_blog_form_error(form))
    post = form.save(commit=False)
    post.author = user
    post.is_published = False
    post.published_at = None
    post.save()
    return _serialize_blog_post(post)


def update_blog_draft(
    user,
    slug="",
    post_id=None,
    title=None,
    body=None,
    heading=None,
    byline=None,
    section=None,
    excerpt=None,
    meta_description=None,
    seo_notes=None,
    new_slug=None,
):
    """Update an existing draft or published post. Omit a field to leave it unchanged."""
    del user
    post = _get_blog_post(slug, post_id)
    data = {field: getattr(post, field) for field in BLOG_FIELDS}
    data["is_published"] = post.is_published
    updates = {
        "title": title,
        "body": body,
        "heading": heading,
        "byline": byline,
        "section": _blog_section(section) if section is not None else None,
        "excerpt": excerpt,
        "meta_description": meta_description,
        "seo_notes": seo_notes,
        "slug": new_slug,
    }
    for key, value in updates.items():
        if value is not None:
            data[key] = value
    form = BlogPostForm(data, instance=post, as_draft=not post.is_published)
    if not form.is_valid():
        raise ToolError(_blog_form_error(form))
    return _serialize_blog_post(form.save())


def publish_blog_post(user, slug="", post_id=None):
    """Publish a draft (requires body text). No-op if already published."""
    del user
    post = _get_blog_post(slug, post_id)
    if post.is_published:
        return _serialize_blog_post(post)
    data = {field: getattr(post, field) for field in BLOG_FIELDS}
    data["is_published"] = True
    form = BlogPostForm(data, instance=post, as_draft=False)
    if not form.is_valid():
        raise ToolError(_blog_form_error(form))
    return _serialize_blog_post(form.save())


def unpublish_blog_post(user, slug="", post_id=None):
    """Return a published post to draft. No-op if already a draft."""
    del user
    post = _get_blog_post(slug, post_id)
    if not post.is_published:
        return _serialize_blog_post(post)
    post.is_published = False
    post.save(update_fields=["is_published", "updated_at"])
    return _serialize_blog_post(post)


def delete_blog_post(user, slug="", post_id=None):
    """Permanently delete a blog post by slug or post_id."""
    del user
    post = _get_blog_post(slug, post_id)
    payload = _serialize_blog_post(post)
    post.delete()
    return {"deleted": True, "post": payload}


def get_crm_schema(user):
    """Field names, allowed values, and list filters for the Ramble CRM (same as /crm/)."""
    del user
    types = [
        {"slug": slug, "label": label} for slug, label in crm_contact_type_choices()
    ]
    return {
        "hint": (
            "Use create_crm_contact / update_crm_contact for full records. "
            "On update, pass only keys to change, or a fields object with many keys at once. "
            "Empty strings clear optional text and date fields. "
            "Use contact_type (slug) or contact_type_label to create a type on the fly. "
            "log_crm_call / log_crm_email record calls and sends (exact body; no /signup/ rewrite). "
            "bulk_update_crm_contacts: contact_ids, tracking_slugs, or filters + source; dry_run "
            f"first. update_crm_contact: append_notes. Max bulk update {CRM_BULK_MAX}."
        ),
        "contact_fields": sorted(set(CRM_FIELDS) | {"starred"}),
        "outreach_email_fields": [
            "outreach_email_subject",
            "outreach_email_body",
            "outreach_email_status",
        ],
        "read_only_fields": [
            "id",
            "contact_type_label",
            "stage_label",
            "tracking_url",
            "outreach_email_opened",
            "outreach_email_opened_at",
            "created_at",
            "updated_at",
        ],
        "contact_types": types,
        "stage_values": [
            {"value": value, "label": label} for value, label in CrmContact.Stage.choices
        ],
        "response_values": [
            {"value": value, "label": label} for value, label in CrmContact.Response.choices
        ],
        "last_contacted_channel_values": [
            {"value": value, "label": label}
            for value, label in CrmContact.ContactChannel.choices
        ],
        "outreach_email_status_values": [
            {"value": value, "label": label}
            for value, label in CrmContact.OutreachEmailStatus.choices
        ],
        "list_filters": {
            "source": "Exact match on the source field.",
            "min_contact_id": "Inclusive minimum contact id.",
            "max_contact_id": "Inclusive maximum contact id.",
            "last_contacted": [value for value, _label in CRM_LAST_CONTACTED_CHOICES],
            "call": [value for value, _label in CRM_CALL_CHOICES],
            "opened": [value for value, _label in CRM_OPENED_CHOICES],
            "bounced": [value for value, _label in CRM_BOUNCED_CHOICES],
            "response": [value for value, _label in CRM_RESPONSE_CHOICES],
            "sort": [value for value, _label in CRM_SORT_CHOICES],
            "sort_default": CRM_SORT_DEFAULT,
        },
        "patch_fields": sorted(CRM_PATCH_FIELDS),
    }


def list_crm_contact_types(user):
    """List CRM contact type slugs and labels (same types as /crm/)."""
    del user
    return {
        "types": [
            {"slug": slug, "label": label} for slug, label in crm_contact_type_choices()
        ]
    }


def create_crm_contact_type(user, label=""):
    """Create a CRM contact type by display name; returns slug and label."""
    del user
    cleaned = (label or "").strip()
    if not cleaned:
        raise ToolError("label is required.")
    if len(cleaned) > 120:
        raise ToolError("label is too long (120 characters max).")
    try:
        contact_type = ensure_crm_contact_type(cleaned)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return {"slug": contact_type.slug, "label": contact_type.label}


def list_crm_contacts(
    user,
    query="",
    limit=CRM_DEFAULT_LIMIT,
    offset=0,
    contact_type="",
    stage="",
    follow_up_due_by="",
    do_not_contact=None,
    outreach_email_status="",
    last_contacted="",
    call="",
    opened="",
    bounced="",
    response="",
    sort="",
    starred=None,
    source="",
    min_contact_id=None,
    max_contact_id=None,
):
    """List outreach CRM contacts, optionally filtered and paged."""
    del user  # access checked by call_tool
    type_value = (contact_type or "").strip()
    if type_value:
        type_values = _crm_type_values()
        if type_value not in type_values:
            raise ToolError(
                "contact_type must be one of: "
                + ", ".join(sorted(type_values))
                + " (or use create_crm_contact_type)."
            )
    stage_value = (stage or "").strip()
    if stage_value and stage_value not in CRM_STAGE_VALUES:
        raise ToolError(
            "stage must be one of: " + ", ".join(sorted(CRM_STAGE_VALUES)) + "."
        )
    last_contacted_value = _crm_list_filter(
        last_contacted, "last_contacted", CRM_LAST_CONTACTED_CHOICES
    )
    call_value = _crm_list_filter(call, "call", CRM_CALL_CHOICES)
    opened_value = _crm_list_filter(opened, "opened", CRM_OPENED_CHOICES)
    bounced_value = _crm_list_filter(bounced, "bounced", CRM_BOUNCED_CHOICES)
    response_value = _crm_list_filter(response, "response", CRM_RESPONSE_CHOICES)
    sort_value = _crm_list_sort(sort)

    contacts = _crm_contacts_matching_filters(
        query=query,
        contact_type=type_value,
        stage=stage_value,
        follow_up_due_by=follow_up_due_by,
        do_not_contact=do_not_contact,
        outreach_email_status=outreach_email_status,
        last_contacted=last_contacted_value,
        call=call_value,
        opened=opened_value,
        bounced=bounced_value,
        response=response_value,
        sort=sort_value,
        starred=starred,
        source=source,
        min_contact_id=min_contact_id,
        max_contact_id=max_contact_id,
    )
    capped = _clamp_crm_limit(limit)
    start = _clamp_offset(offset)
    total = contacts.count()
    rows = list(contacts[start : start + capped])
    return {
        "contacts": [_serialize_crm_contact(row) for row in rows],
        "count": len(rows),
        "total": total,
        "limit": capped,
        "offset": start,
        "has_more": start + len(rows) < total,
        "sort": sort_value,
    }


def get_crm_contact(user, contact_id=None, tracking_slug=""):
    """Get one CRM contact by id or tracking_slug."""
    del user
    return _serialize_crm_contact(_get_crm_contact(contact_id, tracking_slug))


def create_crm_contact(
    user,
    first_name="",
    business_name="",
    contact_type="",
    contact_type_label="",
    region="",
    country="",
    website="",
    email="",
    phone="",
    email_source="",
    source="",
    personalisation_detail="",
    notes="",
    stage="",
    last_contacted_on="",
    last_contacted_channel="",
    next_follow_up_on="",
    do_not_contact=False,
    outreach_email_bounced=False,
    response="",
    response_reason="",
    outreach_email_subject="",
    outreach_email_body="",
    outreach_email_status="",
    tracking_slug="",
    starred=None,
    fields=None,
):
    """Create a CRM outreach contact (same fields as /crm/)."""
    del user
    patch = _crm_merged_patch(
        fields,
        first_name=first_name,
        business_name=business_name,
        contact_type=contact_type,
        contact_type_label=contact_type_label,
        region=region,
        country=country,
        website=website,
        email=email,
        phone=phone,
        email_source=email_source,
        source=source,
        personalisation_detail=personalisation_detail,
        notes=notes,
        stage=stage,
        last_contacted_on=last_contacted_on,
        last_contacted_channel=last_contacted_channel,
        next_follow_up_on=next_follow_up_on,
        do_not_contact=do_not_contact,
        outreach_email_bounced=outreach_email_bounced,
        response=response,
        response_reason=response_reason,
        outreach_email_subject=outreach_email_subject,
        outreach_email_body=outreach_email_body,
        outreach_email_status=outreach_email_status,
        tracking_slug=tracking_slug,
        starred=starred,
    )
    form_data, outreach, starred_value = _crm_patch_to_form_data(patch)
    if not form_data.get("stage"):
        form_data["stage"] = CrmContact.Stage.NOT_CONTACTED
    form = CrmContactForm(form_data)
    if not form.is_valid():
        raise ToolError(_crm_form_error(form))
    contact = form.save()
    if starred_value is not None:
        contact.starred = _as_bool(starred_value, "starred")
        contact.save(update_fields=["starred", "updated_at"])
    if outreach:
        _apply_outreach_email(
            contact,
            subject=outreach.get("outreach_email_subject"),
            body=outreach.get("outreach_email_body"),
            status=outreach.get("outreach_email_status"),
        )
    return _serialize_crm_contact(contact)


def update_crm_contact(
    user,
    contact_id=None,
    tracking_slug="",
    fields=None,
    first_name=None,
    business_name=None,
    contact_type=None,
    contact_type_label=None,
    region=None,
    country=None,
    website=None,
    email=None,
    phone=None,
    email_source=None,
    source=None,
    personalisation_detail=None,
    notes=None,
    stage=None,
    last_contacted_on=None,
    last_contacted_channel=None,
    next_follow_up_on=None,
    do_not_contact=None,
    outreach_email_bounced=None,
    response=None,
    response_reason=None,
    outreach_email_subject=None,
    outreach_email_body=None,
    outreach_email_status=None,
    new_tracking_slug=None,
    starred=None,
    notes_append="",
    append_notes="",
):
    """Update fields on an existing CRM contact. Omit a field to leave it unchanged."""
    del user
    notes_append = _crm_coalesce_notes_append(append_notes, notes_append)
    contact = _get_crm_contact(contact_id, tracking_slug)
    patch = _crm_merged_patch(
        fields,
        first_name=first_name,
        business_name=business_name,
        contact_type=contact_type,
        contact_type_label=contact_type_label,
        region=region,
        country=country,
        website=website,
        email=email,
        phone=phone,
        email_source=email_source,
        source=source,
        personalisation_detail=personalisation_detail,
        notes=notes,
        stage=stage,
        last_contacted_on=last_contacted_on,
        last_contacted_channel=last_contacted_channel,
        next_follow_up_on=next_follow_up_on,
        do_not_contact=do_not_contact,
        outreach_email_bounced=outreach_email_bounced,
        response=response,
        response_reason=response_reason,
        outreach_email_subject=outreach_email_subject,
        outreach_email_body=outreach_email_body,
        outreach_email_status=outreach_email_status,
        new_tracking_slug=new_tracking_slug,
        starred=starred,
    )
    return _serialize_crm_contact(
        _crm_apply_patch_to_contact(contact, patch, notes_append=notes_append)
    )


def bulk_update_crm_contacts(
    user,
    fields=None,
    contact_ids=None,
    tracking_slugs=None,
    query="",
    contact_type="",
    stage="",
    follow_up_due_by="",
    do_not_contact=None,
    outreach_email_status="",
    last_contacted="",
    call="",
    opened="",
    bounced="",
    response="",
    sort="",
    starred=None,
    source="",
    min_contact_id=None,
    max_contact_id=None,
    notes_append="",
    append_notes="",
    max_updates=CRM_BULK_MAX,
    dry_run=False,
):
    """Apply the same field patch to many contacts (ids, slugs, or list-style filters)."""
    del user
    dry_run = _as_bool(dry_run, "dry_run") if dry_run not in (None, "") else False
    notes_append = _crm_coalesce_notes_append(append_notes, notes_append)
    if fields is None or not isinstance(fields, dict) or not fields:
        raise ToolError("fields must be a non-empty object.")
    patch = _crm_merged_patch(fields)
    contacts, resolve_failed = _crm_bulk_target_contacts(
        contact_ids=contact_ids,
        tracking_slugs=tracking_slugs,
        query=query,
        contact_type=contact_type,
        stage=stage,
        follow_up_due_by=follow_up_due_by,
        do_not_contact=do_not_contact,
        outreach_email_status=outreach_email_status,
        last_contacted=last_contacted,
        call=call,
        opened=opened,
        bounced=bounced,
        response=response,
        sort=sort,
        starred=starred,
        source=source,
        min_contact_id=min_contact_id,
        max_contact_id=max_contact_id,
    )
    cap = _clamp_bulk_max(max_updates)
    matched_count = len(contacts) + len(resolve_failed)
    if len(contacts) > cap and not dry_run:
        raise ToolError(
            f"Matched {len(contacts)} contacts; max bulk update is {cap}. "
            "Narrow filters, pass contact_ids, raise max_updates, or dry_run=true first."
        )
    would_skip = [row.id for row in contacts if row.do_not_contact]
    would_update = [row.id for row in contacts if not row.do_not_contact]
    if dry_run:
        return {
            "dry_run": True,
            "matched_count": matched_count,
            "would_update_count": len(would_update),
            "skipped_count": len(would_skip),
            "failed_count": len(resolve_failed),
            "failed": resolve_failed,
            "contact_ids": would_update[:100],
            "skipped_ids": would_skip[:100],
            "truncated": len(would_update) > 100 or len(would_skip) > 100,
        }
    if not contacts and not resolve_failed:
        raise ToolError("No contacts matched.")
    updated_ids = []
    skipped_ids = []
    failed = list(resolve_failed)
    sample = []
    for contact in contacts:
        if contact.do_not_contact:
            skipped_ids.append(contact.id)
            continue
        try:
            _crm_apply_patch_to_contact(
                contact, dict(patch), notes_append=notes_append
            )
        except ToolError as exc:
            failed.append({"contact_id": contact.id, "error": str(exc)})
            continue
        updated_ids.append(contact.id)
        if len(sample) < 5:
            sample.append(_serialize_crm_contact(contact))
    return {
        "dry_run": False,
        "matched_count": matched_count,
        "updated_count": len(updated_ids),
        "skipped_count": len(skipped_ids),
        "failed_count": len(failed),
        "updated_ids": updated_ids,
        "skipped_ids": skipped_ids,
        "failed": failed,
        "sample_contacts": sample,
    }


def delete_crm_contact(user, contact_id=None, tracking_slug=""):
    """Delete a CRM contact by id or tracking_slug."""
    del user
    contact = _get_crm_contact(contact_id, tracking_slug)
    payload = _serialize_crm_contact(contact)
    contact.delete()
    return {"deleted": True, "contact": payload}


def bulk_delete_crm_contacts(user, contact_ids=None, tracking_slugs=None):
    """Delete several CRM contacts by id and/or tracking_slug."""
    del user
    ids = contact_ids if contact_ids is not None else []
    slugs = tracking_slugs if tracking_slugs is not None else []
    if not ids and not slugs:
        raise ToolError("Pass contact_ids and/or tracking_slugs.")
    if not isinstance(ids, list):
        raise ToolError("contact_ids must be an array of integers.")
    if not isinstance(slugs, list):
        raise ToolError("tracking_slugs must be an array of strings.")
    pks = set()
    for raw in ids:
        try:
            pks.add(int(raw))
        except (TypeError, ValueError) as exc:
            raise ToolError("contact_ids must contain integers only.") from exc
    for raw in slugs:
        slug = (raw or "").strip()
        if not slug:
            continue
        pk = (
            CrmContact.objects.filter(tracking_slug=slug)
            .values_list("pk", flat=True)
            .first()
        )
        if pk is None:
            raise ToolError(f"No CRM contact with tracking_slug {slug!r}.")
        pks.add(pk)
    if not pks:
        raise ToolError("No contacts to delete.")
    contacts = list(CrmContact.objects.filter(pk__in=pks))
    payload = [_serialize_crm_contact(row) for row in contacts]
    CrmContact.objects.filter(pk__in=pks).delete()
    return {"deleted_count": len(payload), "contacts": payload}


def log_crm_call(user, contact_id=None, tracking_slug="", notes_append=""):
    """Mark a contact as called today (same as CRM Log call). Optionally append to notes."""
    del user
    contact = _get_crm_contact(contact_id, tracking_slug)
    today = timezone.localdate()
    contact.last_contacted_on = today
    contact.last_contacted_channel = CrmContact.ContactChannel.CALL
    if contact.stage in {
        "",
        CrmContact.Stage.NOT_CONTACTED,
        CrmContact.Stage.EMAILED,
    }:
        contact.stage = CrmContact.Stage.CALLED
    update_fields = [
        "last_contacted_on",
        "last_contacted_channel",
        "stage",
        "updated_at",
    ]
    extra = (notes_append or "").strip()
    if extra:
        existing = (contact.notes or "").strip()
        contact.notes = f"{existing}\n\n{extra}".strip() if existing else extra
        update_fields.append("notes")
    contact.save(update_fields=update_fields)
    return _serialize_crm_contact(contact)


def log_crm_email(
    user,
    contact_id=None,
    tracking_slug="",
    subject="",
    body="",
    sent_at="",
    message_id="",
    follow_up_days=CRM_EMAIL_FOLLOW_UP_DAYS_DEFAULT,
):
    """Record outreach email sent (exact body; no /signup/ link rewrite)."""
    del user
    contact = _get_crm_contact(contact_id, tracking_slug)
    return _serialize_crm_contact(
        _apply_log_crm_email(
            contact,
            subject=subject,
            body=body,
            sent_at=sent_at,
            message_id=message_id,
            follow_up_days=follow_up_days,
        )
    )


def log_crm_email_sent(user, **kwargs):
    """Backward-compatible alias for log_crm_email."""
    return log_crm_email(user, **kwargs)


def bulk_log_crm_emails(user, emails=None):
    """Log several sent outreach emails in one call (e.g. a batch of ~20)."""
    del user
    if emails is None or not isinstance(emails, list) or not emails:
        raise ToolError("emails must be a non-empty array of send records.")
    if len(emails) > CRM_BULK_EMAIL_MAX:
        raise ToolError(
            f"At most {CRM_BULK_EMAIL_MAX} emails per call (got {len(emails)})."
        )
    updated_ids = []
    skipped_ids = []
    failed = []
    sample = []
    for index, entry in enumerate(emails):
        if not isinstance(entry, dict):
            failed.append({"index": index, "error": "Each email entry must be an object."})
            continue
        try:
            contact = _get_crm_contact(
                entry.get("contact_id"),
                entry.get("tracking_slug") or "",
            )
        except ToolError as exc:
            failed.append({"index": index, "error": str(exc)})
            continue
        if contact.do_not_contact:
            skipped_ids.append(contact.id)
            continue
        try:
            _apply_log_crm_email(
                contact,
                subject=entry.get("subject") or "",
                body=entry.get("body") or "",
                sent_at=entry.get("sent_at") or "",
                message_id=entry.get("message_id") or "",
                follow_up_days=entry.get("follow_up_days", CRM_EMAIL_FOLLOW_UP_DAYS_DEFAULT),
            )
        except ToolError as exc:
            failed.append({"contact_id": contact.id, "index": index, "error": str(exc)})
            continue
        updated_ids.append(contact.id)
        if len(sample) < 5:
            sample.append(_serialize_crm_contact(contact))
    return {
        "updated_count": len(updated_ids),
        "skipped_count": len(skipped_ids),
        "failed_count": len(failed),
        "updated_ids": updated_ids,
        "skipped_ids": skipped_ids,
        "failed": failed,
        "sample_contacts": sample,
    }


def save_take_ready_webhook(user, url, key):
    """Store this account's Grok Bot webhook so Ramble can ping on new takes."""
    cleaned_url = (url or "").strip()
    cleaned_key = (key or "").strip()
    if not cleaned_url or not cleaned_key:
        raise ToolError("Both url and key are required.")
    parsed = urlparse(cleaned_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ToolError("url must be an https webhook URL.")
    if len(cleaned_url) > 500:
        raise ToolError("url is too long.")
    if len(cleaned_key) > 200:
        raise ToolError("key is too long.")
    user.save_take_ready_webhook(cleaned_url, cleaned_key)
    return {
        "configured": True,
        "saved_at": _iso(user.take_ready_webhook_saved_at),
        "hint": (
            "Ramble will POST {event: take.ready, take_id} once when a take first becomes ready. "
            "On that ping, call get_take with take_id (or list_recent_takes) over MCP."
        ),
    }


def clear_take_ready_webhook(user):
    """Remove the stored take-ready webhook for this account."""
    user.clear_take_ready_webhook()
    return {"configured": False}


def get_take_ready_webhook_status(user):
    """Whether a take-ready webhook is configured (does not return the key)."""
    return {
        "configured": user.has_take_ready_webhook,
        "saved_at": _iso(user.take_ready_webhook_saved_at)
        if user.take_ready_webhook_saved_at
        else None,
        "url_host": urlparse(user.take_ready_webhook_url).netloc
        if user.has_take_ready_webhook
        else None,
    }


def call_tool(user, name, arguments, auth_method="oauth", surface="claude"):
    args = arguments or {}
    if not isinstance(args, dict):
        raise ToolError("Tool arguments must be an object.")
    handlers = {
        "search_takes": search_takes,
        "list_recent_takes": list_recent_takes,
        "get_take": get_take,
        "list_albums": list_albums,
        "update_take": update_take,
        "create_album": create_album,
        "save_take_ready_webhook": save_take_ready_webhook,
        "clear_take_ready_webhook": clear_take_ready_webhook,
        "get_take_ready_webhook_status": get_take_ready_webhook_status,
        "get_crm_schema": get_crm_schema,
        "list_crm_contact_types": list_crm_contact_types,
        "create_crm_contact_type": create_crm_contact_type,
        "list_crm_contacts": list_crm_contacts,
        "get_crm_contact": get_crm_contact,
        "create_crm_contact": create_crm_contact,
        "update_crm_contact": update_crm_contact,
        "delete_crm_contact": delete_crm_contact,
        "bulk_delete_crm_contacts": bulk_delete_crm_contacts,
        "bulk_update_crm_contacts": bulk_update_crm_contacts,
        "log_crm_call": log_crm_call,
        "log_crm_email": log_crm_email,
        "log_crm_email_sent": log_crm_email_sent,
        "bulk_log_crm_emails": bulk_log_crm_emails,
        "list_blog_drafts": list_blog_drafts,
        "get_blog_draft": get_blog_draft,
        "create_blog_draft": create_blog_draft,
        "update_blog_draft": update_blog_draft,
        "publish_blog_post": publish_blog_post,
        "unpublish_blog_post": unpublish_blog_post,
        "delete_blog_post": delete_blog_post,
    }
    handler = handlers.get(name)
    if handler is None:
        raise ToolError(f"Unknown tool {name!r}. Use tools/list to see the Ramble tools.")
    if name in WEBHOOK_TOOL_NAMES and not webhook_allowed(surface):
        raise ToolError(
            "Webhook tools are only available on the Grok Bot MCP URL (/mcp/grok)."
        )
    if name in CRM_TOOL_NAMES and not crm_allowed(
        user, auth_method=auth_method, surface=surface
    ):
        raise ToolError(
            "CRM tools are only available to superusers via the Grok Bot MCP token at /mcp/grok."
        )
    if name in BLOG_TOOL_NAMES and not blog_allowed(
        user, auth_method=auth_method, surface=surface
    ):
        raise ToolError(
            "Blog draft tools are only available to superusers via the Grok Bot MCP token at /mcp/grok."
        )
    return handler(user, **_kwargs_for(handler, args))


def tool_definitions(user=None, auth_method="oauth", surface="claude"):
    tools = [
        {
            "name": "search_takes",
            "description": (
                "Search the user's takes by words, album, starred, and date range. "
                "Use this for questions like 'what did I say about pricing last week?'. "
                "Returns compact previews — call get_take for full text. "
                "Pass updated_since to pick up only takes that changed after a timestamp."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Words to match in the take text.",
                    },
                    "album": {
                        "type": "string",
                        "description": "Album id or name. Use starred/favourites for favourites.",
                    },
                    "starred": {
                        "type": "boolean",
                        "description": "If true, only starred takes. If false, only unstarred.",
                    },
                    "since": {
                        "type": "string",
                        "description": "Earliest created date, YYYY-MM-DD or ISO timestamp.",
                    },
                    "until": {
                        "type": "string",
                        "description": "Latest created date, YYYY-MM-DD or ISO timestamp.",
                    },
                    "updated_since": {
                        "type": "string",
                        "description": "Only takes whose updated timestamp is on or after this.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max takes to return (default 20, max 50).",
                    },
                },
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "list_recent_takes",
            "description": (
                "List recent takes, newest first. Optional since/until created-date filter. "
                "This is what a daily or weekly digest should call. "
                "Pass updated_since to sync only what is new. "
                "Returns previews — call get_take for full text."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "since": {
                        "type": "string",
                        "description": "Earliest created date, YYYY-MM-DD or ISO timestamp.",
                    },
                    "until": {
                        "type": "string",
                        "description": "Latest created date, YYYY-MM-DD or ISO timestamp.",
                    },
                    "updated_since": {
                        "type": "string",
                        "description": "Only takes whose updated timestamp is on or after this.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max takes to return (default 20, max 50).",
                    },
                },
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "get_take",
            "description": (
                "Get one take by id, with full text, created and updated timestamps, "
                "length, albums, and whether it is starred."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "take_id": {
                        "type": "string",
                        "description": "The take's stable id from search or list_recent_takes.",
                    }
                },
                "required": ["take_id"],
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "list_albums",
            "description": "List the user's albums with take counts, plus how many takes are starred.",
            "inputSchema": {"type": "object", "properties": {}},
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "update_take",
            "description": (
                "File a take without using the web app: add it to an album and/or star or unstar it. "
                "Takes can belong to more than one album; this adds membership, it does not remove others. "
                "Pass album (id or name) and/or starred true/false. You can do both in one call."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "take_id": {
                        "type": "string",
                        "description": "The take's stable id.",
                    },
                    "album": {
                        "type": "string",
                        "description": "Album id or name to add the take to.",
                    },
                    "starred": {
                        "type": "boolean",
                        "description": "True to star, false to unstar.",
                    },
                },
                "required": ["take_id"],
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": False,
            },
        },
        {
            "name": "create_album",
            "description": "Create a new album. Returns its id so you can move takes into it.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Album name."}
                },
                "required": ["name"],
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": False,
                "destructiveHint": False,
            },
        },
    ]
    if webhook_allowed(surface):
        tools.extend(_webhook_tool_definitions())
    if crm_allowed(user, auth_method=auth_method, surface=surface):
        tools.extend(_crm_tool_definitions())
    if blog_allowed(user, auth_method=auth_method, surface=surface):
        tools.extend(_blog_tool_definitions())
    return tools


def _blog_section_values():
    return {BlogPost.BLOG_SECTION, *BlogSection.objects.values_list("slug", flat=True)}


def _blog_tool_definitions():
    section_enum = sorted(_blog_section_values())
    known = ", ".join(repr(v) for v in section_enum) or "''"
    section_desc = (
        "Section slug: empty string for the main Blog (published at /slug/), "
        f"or a BlogSection slug such as 'celebrants' (published at /section/slug/). "
        f"Known values: {known}."
    )
    id_props = {
        "slug": {"type": "string", "description": "The draft's URL slug."},
        "post_id": {"type": "integer", "description": "The draft's id."},
    }
    content_props = {
        "title": {
            "type": "string",
            "description": "Browser tab / Open Graph title (the site appends · Ramble).",
        },
        "heading": {
            "type": "string",
            "description": "H1 on the page. Leave blank to use the title.",
        },
        "byline": {
            "type": "string",
            "description": "Author name shown as 'By …'. Leave blank for 'Ramble'.",
        },
        "section": {"type": "string", "description": section_desc, "enum": section_enum},
        "excerpt": {"type": "string", "description": "Short summary for the index listing."},
        "meta_description": {
            "type": "string",
            "description": "Meta / Open Graph description. Aim for ~150 characters, max 155.",
        },
        "seo_notes": {
            "type": "string",
            "description": "Private research notes (target phrases etc). Never shown publicly.",
        },
        "body": {
            "type": "string",
            "description": (
                "Plain text with markdown-style formatting only. Separate paragraphs with a blank line. "
                "Start a line with '## ' for a subheading or '### ' for a smaller one. "
                "Use **double asterisks** for bold. Bullet lists: lines starting '- '. "
                "Numbered lists: lines starting '1. ', '2. '. "
                "FAQ items: a line 'Q: question' followed by an 'A: answer' line (add a blank line between items). "
                "Links: [label](https://…) or paste a full URL. "
                "Do not use HTML or a single '#' heading (the H1 comes from heading/title)."
            ),
        },
    }
    return [
        {
            "name": "list_blog_drafts",
            "description": (
                "List blog posts (most recently edited first), without bodies. "
                "Default status is draft; use published or all to include live posts. "
                "Optional query matches title, heading, slug and body."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional search text."},
                    "section": {
                        "type": "string",
                        "description": "Filter to one section.",
                        "enum": section_enum,
                    },
                    "status": {
                        "type": "string",
                        "description": "Which posts to return (default draft).",
                        "enum": sorted(BLOG_LIST_STATUSES),
                    },
                },
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "get_blog_draft",
            "description": (
                "Get one blog post (draft or published) with its full body, by slug or post_id."
            ),
            "inputSchema": {"type": "object", "properties": id_props},
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "create_blog_draft",
            "description": (
                "Save a new blog post as a draft. Use publish_blog_post when it is ready to go live. "
                "Requires a title. The slug is derived from the title if omitted."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    **content_props,
                    "slug": {
                        "type": "string",
                        "description": "URL slug. Auto-derived from the title if omitted.",
                    },
                },
                "required": ["title"],
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": False,
                "destructiveHint": False,
            },
        },
        {
            "name": "update_blog_draft",
            "description": (
                "Update an existing blog post (draft or published), identified by slug or post_id. "
                "Pass only the fields to change; pass an empty string to clear an optional field. "
                "Use publish_blog_post or unpublish_blog_post to change visibility."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    **id_props,
                    **content_props,
                    "new_slug": {"type": "string", "description": "Rename the draft's slug."},
                },
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": False,
            },
        },
        {
            "name": "publish_blog_post",
            "description": (
                "Publish a draft so it is public. Requires non-empty body text (same rules as the "
                "web editor). Identify the post by slug or post_id."
            ),
            "inputSchema": {"type": "object", "properties": id_props},
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": False,
            },
        },
        {
            "name": "unpublish_blog_post",
            "description": (
                "Return a published post to draft (stays in the database). "
                "Identify the post by slug or post_id."
            ),
            "inputSchema": {"type": "object", "properties": id_props},
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": False,
            },
        },
        {
            "name": "delete_blog_post",
            "description": "Permanently delete a blog post by slug or post_id.",
            "inputSchema": {"type": "object", "properties": id_props},
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": True,
            },
        },
    ]


def _webhook_tool_definitions():
    return [
        {
            "name": "save_take_ready_webhook",
            "description": (
                "Register this account's Grok Bot routine webhook so Ramble can send one wake-up "
                "signal when a new take becomes ready. Create a webhook-triggered routine first, "
                "then pass its POST url and Bearer key. Ramble never sends transcript text — only "
                "{event: take.ready, take_id}; pull the take with get_take over MCP."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "HTTPS POST URL from the routine's Webhook section.",
                    },
                    "key": {
                        "type": "string",
                        "description": "Bearer key from the routine's Webhook section (not the full header).",
                    },
                },
                "required": ["url", "key"],
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": False,
            },
        },
        {
            "name": "clear_take_ready_webhook",
            "description": "Remove the stored take-ready webhook so Ramble stops pinging on new takes.",
            "inputSchema": {"type": "object", "properties": {}},
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": True,
            },
        },
        {
            "name": "get_take_ready_webhook_status",
            "description": (
                "Check whether a take-ready webhook is configured for this account. "
                "Does not return the secret key."
            ),
            "inputSchema": {"type": "object", "properties": {}},
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
    ]


def _crm_tool_definitions():
    stage_enum = sorted(CRM_STAGE_VALUES)
    channel_enum = ["", *sorted(CRM_CHANNEL_VALUES)]
    contact_props = {
        "first_name": {"type": "string"},
        "business_name": {"type": "string"},
        "contact_type": {
            "type": "string",
            "description": (
                "Contact type slug from list_crm_contact_types. "
                "Or use contact_type_label to create one."
            ),
        },
        "contact_type_label": {
            "type": "string",
            "description": "Display name for a new or existing contact type (creates type if needed).",
        },
        "region": {"type": "string"},
        "country": {"type": "string"},
        "website": {"type": "string"},
        "email": {"type": "string"},
        "phone": {"type": "string", "description": "Phone number for outreach calls."},
        "email_source": {"type": "string"},
        "source": {
            "type": "string",
            "description": "Where we found them (e.g. The Celebrant Directory, UKSOC, Google Maps).",
        },
        "personalisation_detail": {"type": "string"},
        "notes": {
            "type": "string",
            "description": "Free-text log for call outcomes and anything they said.",
        },
        "stage": {
            "type": "string",
            "description": "Outreach pipeline stage.",
            "enum": stage_enum,
        },
        "last_contacted_on": {
            "type": "string",
            "description": "Date last contacted, YYYY-MM-DD.",
        },
        "last_contacted_channel": {
            "type": "string",
            "description": "Channel of last contact: email or call.",
            "enum": channel_enum,
        },
        "next_follow_up_on": {
            "type": "string",
            "description": "Next follow-up date, YYYY-MM-DD.",
        },
        "do_not_contact": {
            "type": "boolean",
            "description": "True if they asked to be left alone.",
        },
        "outreach_email_bounced": {
            "type": "boolean",
            "description": "True if the outreach email address bounced.",
        },
        "starred": {
            "type": "boolean",
            "description": "Star this contact in the CRM list.",
        },
        "fields": {
            "type": "object",
            "description": (
                "Optional map of many fields to set in one call (same keys as individual "
                "parameters). Top-level parameters override keys in fields."
            ),
            "additionalProperties": True,
        },
        "response": {
            "type": "string",
            "description": "End result: signed_up, declined, revisit, or empty.",
            "enum": ["", "signed_up", "declined", "revisit"],
        },
        "response_reason": {
            "type": "string",
            "description": "Optional reason for the response.",
        },
        "outreach_email_subject": {
            "type": "string",
            "description": "Subject line for the outreach email draft.",
        },
        "outreach_email_body": {
            "type": "string",
            "description": (
                "Body of the outreach email draft. "
                "The contact tracking_url (?ref=<slug>) is auto-appended if missing."
            ),
        },
        "outreach_email_status": {
            "type": "string",
            "description": "Outreach email status: draft, approved, or empty. Writing subject/body defaults to draft.",
            "enum": ["", *sorted(CRM_EMAIL_STATUS_VALUES)],
        },
        "tracking_slug": {
            "type": "string",
            "description": "Unique tracking slug. Auto-derived from name/email if omitted on create.",
        },
    }
    id_props = {
        "contact_id": {"type": "integer", "description": "CRM contact id."},
        "tracking_slug": {"type": "string", "description": "Unique tracking slug."},
    }
    update_props = {
        **id_props,
        **{key: value for key, value in contact_props.items() if key != "tracking_slug"},
        "new_tracking_slug": {
            "type": "string",
            "description": "New unique tracking slug (optional).",
        },
    }
    list_filter_props = {
        "last_contacted": {
            "type": "string",
            "enum": [value for value, _label in CRM_LAST_CONTACTED_CHOICES],
        },
        "call": {
            "type": "string",
            "enum": [value for value, _label in CRM_CALL_CHOICES],
        },
        "opened": {
            "type": "string",
            "enum": [value for value, _label in CRM_OPENED_CHOICES],
        },
        "bounced": {
            "type": "string",
            "enum": [value for value, _label in CRM_BOUNCED_CHOICES],
        },
        "response": {
            "type": "string",
            "enum": [value for value, _label in CRM_RESPONSE_CHOICES],
        },
        "sort": {
            "type": "string",
            "description": f"Sort order (default {CRM_SORT_DEFAULT}).",
            "enum": [value for value, _label in CRM_SORT_CHOICES],
        },
        "starred": {
            "type": "boolean",
            "description": "When set, only starred or only unstarred contacts.",
        },
    }
    return [
        {
            "name": "get_crm_schema",
            "description": (
                "Reference for Ramble CRM fields, allowed values, and list filters. "
                "Call this before bulk edits."
            ),
            "inputSchema": {"type": "object", "properties": {}},
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "list_crm_contact_types",
            "description": "List CRM contact type slugs and labels.",
            "inputSchema": {"type": "object", "properties": {}},
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "create_crm_contact_type",
            "description": "Create a new CRM contact type from a display name.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "label": {
                        "type": "string",
                        "description": "Display name (e.g. Estate agent).",
                    }
                },
                "required": ["label"],
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": False,
            },
        },
        {
            "name": "list_crm_contacts",
            "description": (
                "List Ramble CRM outreach contacts (same as /crm/). "
                "Optional query matches name, business, email, phone, source, notes, stage, and slug. "
                "Filters match the /crm/ dashboard plus exact source and min/max contact id. "
                "Use offset/limit to page. "
                "Pass follow_up_due_by (YYYY-MM-DD) for contacts due a follow-up on or before that date."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional search text."},
                    "source": {
                        "type": "string",
                        "description": "Exact match on the source field.",
                    },
                    "min_contact_id": {"type": "integer"},
                    "max_contact_id": {"type": "integer"},
                    "contact_type": {
                        "type": "string",
                        "description": "Filter to one contact type slug.",
                    },
                    "stage": {
                        "type": "string",
                        "description": "Filter to one pipeline stage.",
                        "enum": stage_enum,
                    },
                    "follow_up_due_by": {
                        "type": "string",
                        "description": "Only contacts with next_follow_up_on on or before this YYYY-MM-DD.",
                    },
                    "do_not_contact": {
                        "type": "boolean",
                        "description": "Filter by do-not-contact flag.",
                    },
                    "outreach_email_status": {
                        "type": "string",
                        "description": "Filter by outreach email status.",
                        "enum": sorted(CRM_EMAIL_STATUS_VALUES),
                    },
                    **list_filter_props,
                    "limit": {
                        "type": "integer",
                        "description": (
                            f"Max rows per page (default {CRM_DEFAULT_LIMIT}, max {CRM_MAX_LIMIT})."
                        ),
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Rows to skip for paging (default 0).",
                    },
                },
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "get_crm_contact",
            "description": "Get one CRM contact by contact_id or tracking_slug.",
            "inputSchema": {
                "type": "object",
                "properties": id_props,
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "create_crm_contact",
            "description": (
                "Create a CRM outreach contact. Provide at least a name, business, or email so a "
                "tracking slug can be derived if omitted. Pass many fields at once via fields."
            ),
            "inputSchema": {
                "type": "object",
                "properties": contact_props,
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": False,
                "destructiveHint": False,
            },
        },
        {
            "name": "update_crm_contact",
            "description": (
                "Update a CRM contact. Identify with contact_id or tracking_slug. "
                "Pass only fields to change, or a fields object with many keys. "
                "Use notes_append to add a line without replacing notes. "
                "Use new_tracking_slug to rename the slug. "
                "Pass empty strings for optional text/date fields to clear them."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    **update_props,
                    "fields": contact_props["fields"],
                    "notes_append": {
                        "type": "string",
                        "description": "Text appended to notes (does not replace notes).",
                    },
                    "append_notes": {
                        "type": "string",
                        "description": "Alias for notes_append.",
                    },
                },
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": False,
            },
        },
        {
            "name": "delete_crm_contact",
            "description": "Delete a CRM contact by contact_id or tracking_slug.",
            "inputSchema": {
                "type": "object",
                "properties": id_props,
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": True,
            },
        },
        {
            "name": "bulk_delete_crm_contacts",
            "description": "Delete multiple CRM contacts by id and/or tracking_slug.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "contact_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "CRM contact ids to delete.",
                    },
                    "tracking_slugs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Tracking slugs to delete.",
                    },
                },
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": True,
            },
        },
        {
            "name": "log_crm_call",
            "description": (
                "Mark a contact as called today, set last channel to call, and bump stage "
                "like the CRM Log call button. Optionally append text to notes."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    **id_props,
                    "notes_append": {
                        "type": "string",
                        "description": "Optional text appended to notes.",
                    },
                },
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": False,
                "destructiveHint": False,
            },
        },
        {
            "name": "log_crm_email",
            "description": (
                "Record outreach email sent: last contacted (default today), email channel, "
                "stage emailed (never downgrades replied/signed_up), follow-up from follow_up_days "
                f"(default {CRM_EMAIL_FOLLOW_UP_DAYS_DEFAULT}), subject/body stored exactly, "
                "status approved. Adds a timestamped notes line (optional message_id). "
                "Does not rewrite the body with the /signup/?ref= link."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    **id_props,
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                    "sent_at": {
                        "type": "string",
                        "description": "When sent: YYYY-MM-DD or ISO datetime (default now).",
                    },
                    "message_id": {
                        "type": "string",
                        "description": "Optional provider id (e.g. Zoho message id) for the notes line.",
                    },
                    "follow_up_days": {
                        "type": "integer",
                        "description": f"Days after sent_at for next_follow_up_on (default {CRM_EMAIL_FOLLOW_UP_DAYS_DEFAULT}; 0 clears).",
                    },
                },
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": False,
                "destructiveHint": False,
            },
        },
        {
            "name": "bulk_log_crm_emails",
            "description": (
                f"Log up to {CRM_BULK_EMAIL_MAX} sent emails in one call. Each entry uses the same "
                "fields as log_crm_email (contact_id or tracking_slug plus subject, body, etc.)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "emails": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                **id_props,
                                "subject": {"type": "string"},
                                "body": {"type": "string"},
                                "sent_at": {"type": "string"},
                                "message_id": {"type": "string"},
                                "follow_up_days": {"type": "integer"},
                            },
                        },
                    }
                },
                "required": ["emails"],
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": False,
                "destructiveHint": False,
            },
        },
        {
            "name": "bulk_update_crm_contacts",
            "description": (
                "Apply the same field patch to many contacts. Pass contact_ids and/or "
                "tracking_slugs, or list_crm_contacts filters (including source and id range). "
                f"Use dry_run=true to see match counts first. Max {CRM_BULK_MAX} updates per call. "
                "Skips do-not-contact contacts; per-row validation failures are listed in failed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "fields": contact_props["fields"],
                    "dry_run": {
                        "type": "boolean",
                        "description": "If true, only return match counts and sample ids.",
                    },
                    "contact_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "Update these ids (with tracking_slugs, ignores filters).",
                    },
                    "tracking_slugs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Update these slugs (with contact_ids, ignores filters).",
                    },
                    "notes_append": {"type": "string"},
                    "append_notes": {"type": "string", "description": "Alias for notes_append."},
                    "max_updates": {
                        "type": "integer",
                        "description": f"Safety cap (default {CRM_BULK_MAX}, max {CRM_BULK_MAX}).",
                    },
                    "query": {"type": "string"},
                    "source": {
                        "type": "string",
                        "description": "Exact source field match (e.g. Guild of Property Professionals).",
                    },
                    "min_contact_id": {"type": "integer"},
                    "max_contact_id": {"type": "integer"},
                    "contact_type": {"type": "string"},
                    "stage": {"type": "string", "enum": stage_enum},
                    "follow_up_due_by": {"type": "string"},
                    "do_not_contact": {"type": "boolean"},
                    "outreach_email_status": {
                        "type": "string",
                        "enum": sorted(CRM_EMAIL_STATUS_VALUES),
                    },
                    **list_filter_props,
                },
                "required": ["fields"],
            },
            "annotations": {
                "readOnlyHint": False,
                "idempotentHint": True,
                "destructiveHint": False,
            },
        },
    ]


def _kwargs_for(handler, args):
    accepted = {
        name
        for name in inspect.signature(handler).parameters
        if name != "user"
    }
    kwargs = {}
    for key, value in args.items():
        if key in accepted:
            kwargs[key] = value
    if "take_id" in accepted and "take_id" not in kwargs and args.get("id"):
        kwargs["take_id"] = args["id"]
    if "append_notes" in args and "append_notes" in accepted:
        if args.get("append_notes") not in (None, "") and not kwargs.get("append_notes"):
            kwargs["append_notes"] = args["append_notes"]
    return kwargs


def _base_notes(user):
    return Note.objects.filter(user=user).prefetch_related("albums")


def _get_note(user, take_id):
    if not take_id:
        raise ToolError("take_id is required.")
    try:
        pk = UUID(str(take_id).strip())
    except (AttributeError, TypeError, ValueError) as exc:
        raise ToolError("take_id must be a UUID.") from exc
    note = _base_notes(user).filter(id=pk).first()
    if note is None:
        raise ToolError(f"No take with id {take_id}.")
    return note


def _apply_album(notes, user, album):
    name = (album or "").strip()
    if not name:
        return notes
    if name.lower() in STARRED_ALBUM_NAMES:
        return notes.filter(is_starred=True)
    try:
        pk = UUID(name)
    except ValueError:
        matches = list(Album.objects.filter(user=user, name__iexact=name))
        if not matches:
            raise ToolError(f"No album named {name!r}. Use list_albums to see names.")
        return notes.filter(albums__in=matches).distinct()
    found = Album.objects.filter(user=user, id=pk).first()
    if found is None:
        raise ToolError(f"No album with id {name}.")
    return notes.filter(albums=found).distinct()


def _resolve_album(user, album):
    name = album.strip()
    if name.lower() in STARRED_ALBUM_NAMES:
        raise ToolError("Favourites is not an album. Pass starred true to star a take.")
    try:
        pk = UUID(name)
    except ValueError:
        matches = list(Album.objects.filter(user=user, name__iexact=name))
        if not matches:
            raise ToolError(f"No album named {name!r}. Use list_albums, or create_album first.")
        if len(matches) > 1:
            raise ToolError(
                f"Several albums named {name!r}. Pass an album id from list_albums instead."
            )
        return matches[0]
    found = Album.objects.filter(user=user, id=pk).first()
    if found is None:
        raise ToolError(f"No album with id {name}.")
    return found


def _apply_starred(notes, starred):
    if starred is None or starred == "":
        return notes
    return notes.filter(is_starred=_as_bool(starred, "starred"))


def _apply_created_range(notes, since, until):
    start = _parse_datetime(since, "since")
    if start is not None:
        notes = notes.filter(created_at__gte=start)
    finish = _parse_until(until)
    if finish is not None:
        moment, exclusive = finish
        if exclusive:
            notes = notes.filter(created_at__lt=moment)
        else:
            notes = notes.filter(created_at__lte=moment)
    return notes


def _apply_updated_since(notes, updated_since):
    start = _parse_datetime(updated_since, "updated_since")
    if start is None:
        return notes
    return notes.filter(updated_at__gte=start)


def _parse_datetime(value, field):
    text = (value or "").strip()
    if not text:
        return None
    dt = parse_datetime(text)
    if dt is not None:
        if timezone.is_naive(dt):
            dt = timezone.make_aware(dt, timezone.get_current_timezone())
        return dt
    day = parse_date(text)
    if day is None:
        raise ToolError(
            f"{field} must be YYYY-MM-DD or an ISO timestamp, not {text!r}."
        )
    tz = timezone.get_current_timezone()
    return timezone.make_aware(datetime.combine(day, time.min), tz)


def _parse_until(value):
    text = (value or "").strip()
    if not text:
        return None
    dt = parse_datetime(text)
    if dt is not None:
        if timezone.is_naive(dt):
            dt = timezone.make_aware(dt, timezone.get_current_timezone())
        return dt, False
    day = parse_date(text)
    if day is None:
        raise ToolError(
            f"until must be YYYY-MM-DD or an ISO timestamp, not {text!r}."
        )
    tz = timezone.get_current_timezone()
    nxt = timezone.make_aware(datetime.combine(day + timedelta(days=1), time.min), tz)
    return nxt, True


def _as_bool(value, field):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
    raise ToolError(f"{field} must be true or false.")


def _clamp_limit(value):
    if value is None or value == "":
        return DEFAULT_LIMIT
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError("limit must be a number.") from exc
    return max(1, min(number, MAX_LIMIT))


CRM_OUTREACH_PATCH_KEYS = (
    "outreach_email_subject",
    "outreach_email_body",
    "outreach_email_status",
)


def _crm_validate_patch_keys(keys):
    bad = set(keys) - CRM_PATCH_FIELDS
    if bad:
        raise ToolError(
            "Unknown CRM field(s): "
            + ", ".join(sorted(bad))
            + ". Call get_crm_schema for allowed keys."
        )


def _resolve_crm_contact_type_slug(contact_type="", contact_type_label=""):
    label = (contact_type_label or "").strip()
    if label:
        return ensure_crm_contact_type(label).slug
    return (contact_type or "").strip()


def _crm_merged_patch(fields, **explicit):
    if fields is not None and not isinstance(fields, dict):
        raise ToolError("fields must be an object.")
    patch = dict(fields or {})
    for key, value in explicit.items():
        if value is not None:
            patch[key] = value
    _crm_validate_patch_keys(patch.keys())
    return patch


def _crm_patch_to_form_data(patch, base=None, partial=False):
    patch = dict(patch)
    type_label = patch.pop("contact_type_label", None)
    if type_label is not None:
        patch["contact_type"] = _resolve_crm_contact_type_slug(
            patch.get("contact_type", ""), type_label
        )
    elif patch.get("contact_type"):
        patch["contact_type"] = _resolve_crm_contact_type_slug(patch["contact_type"], "")

    starred_val = patch.pop("starred", None)
    outreach = {}
    for key in CRM_OUTREACH_PATCH_KEYS:
        if key in patch:
            outreach[key] = patch.pop(key)

    new_slug = patch.pop("new_tracking_slug", None)
    if new_slug is not None:
        patch["tracking_slug"] = new_slug

    if base is not None:
        data = dict(base)
    else:
        data = {field: "" for field in CRM_FIELDS}
        data["do_not_contact"] = False
        data["outreach_email_bounced"] = False

    for key, value in patch.items():
        if key in CRM_FIELDS:
            data[key] = value

    for date_field in ("last_contacted_on", "next_follow_up_on"):
        if date_field not in data:
            continue
        value = data[date_field]
        if value is None:
            data[date_field] = ""
        elif hasattr(value, "isoformat"):
            data[date_field] = value.isoformat()

    if "do_not_contact" in data:
        value = data["do_not_contact"]
        if value is None:
            data["do_not_contact"] = False
        else:
            data["do_not_contact"] = _as_bool(value, "do_not_contact")
    elif not partial and base is None:
        data["do_not_contact"] = False

    if "outreach_email_bounced" in data:
        value = data["outreach_email_bounced"]
        if value is None:
            data["outreach_email_bounced"] = False
        else:
            data["outreach_email_bounced"] = _as_bool(value, "outreach_email_bounced")
    elif not partial and base is None:
        data["outreach_email_bounced"] = False

    return data, outreach, starred_val


def _crm_list_filter(value, param, choices):
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    allowed = {choice for choice, _label in choices}
    if cleaned not in allowed:
        raise ToolError(
            f"{param} must be one of: " + ", ".join(sorted(allowed)) + "."
        )
    return cleaned


def _crm_list_sort(value):
    allowed = {choice for choice, _label in CRM_SORT_CHOICES}
    sort = (value or "").strip() or CRM_SORT_DEFAULT
    if sort not in allowed:
        raise ToolError(
            "sort must be one of: " + ", ".join(sorted(allowed)) + "."
        )
    return sort


def _clamp_crm_limit(value):
    if value is None or value == "":
        return CRM_DEFAULT_LIMIT
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError("limit must be a number.") from exc
    return max(1, min(number, CRM_MAX_LIMIT))


def _clamp_bulk_max(value):
    if value in (None, ""):
        return CRM_BULK_MAX
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError("max_updates must be an integer.") from exc
    return max(1, min(number, CRM_BULK_MAX))


def _clamp_offset(value):
    if value is None or value == "":
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError("offset must be a number.") from exc
    if number < 0:
        raise ToolError("offset must be 0 or greater.")
    return number


def _parse_date_only(value, field):
    text = (value or "").strip() if isinstance(value, str) else value
    if text in (None, ""):
        return None
    if hasattr(text, "isoformat") and not isinstance(text, str):
        return text
    day = parse_date(str(text).strip())
    if day is None:
        raise ToolError(f"{field} must be YYYY-MM-DD, not {text!r}.")
    return day


def _summarize(note):
    if note.is_processing:
        status = "developing"
    elif note.transcription_failed:
        status = "failed"
    else:
        status = "ready"
    preview = note.list_preview_text.replace("\n", " ").strip()
    if len(preview) > PREVIEW_CHARS:
        preview = preview[: PREVIEW_CHARS - 1].rstrip() + "…"
    return {
        "id": str(note.id),
        "created_at": _iso(note.created_at),
        "updated_at": _iso(note.updated_at),
        "duration_seconds": round(float(note.duration or 0), 1),
        "starred": note.is_starred,
        "albums": [
            {"id": str(album.id), "name": album.name}
            for album in note.membership_albums
        ],
        "status": status,
        "preview": preview,
    }


def _iso(value):
    if value is None:
        return None
    local = timezone.localtime(value) if timezone.is_aware(value) else value
    return local.isoformat()


def _get_crm_contact(contact_id=None, tracking_slug=""):
    slug = (tracking_slug or "").strip()
    if contact_id not in (None, ""):
        try:
            pk = int(contact_id)
        except (TypeError, ValueError) as exc:
            raise ToolError("contact_id must be an integer.") from exc
        contact = CrmContact.objects.filter(pk=pk).first()
        if contact is None:
            raise ToolError(f"No CRM contact with id {pk}.")
        return contact
    if slug:
        contact = CrmContact.objects.filter(tracking_slug=slug).first()
        if contact is None:
            raise ToolError(f"No CRM contact with tracking_slug {slug!r}.")
        return contact
    raise ToolError("Pass contact_id or tracking_slug.")


def _serialize_crm_contact(contact):
    type_labels = crm_contact_type_label_map()
    return {
        "id": contact.id,
        "first_name": contact.first_name,
        "business_name": contact.business_name,
        "contact_type": contact.contact_type,
        "contact_type_label": (
            type_labels.get(contact.contact_type, contact.contact_type)
            if contact.contact_type
            else ""
        ),
        "region": contact.region,
        "country": contact.country,
        "website": contact.website,
        "email": contact.email,
        "phone": contact.phone,
        "email_source": contact.email_source,
        "source": contact.source,
        "personalisation_detail": contact.personalisation_detail,
        "notes": contact.notes,
        "stage": contact.stage,
        "stage_label": contact.get_stage_display() if contact.stage else "",
        "last_contacted_on": contact.last_contacted_on.isoformat()
        if contact.last_contacted_on
        else None,
        "last_contacted_channel": contact.last_contacted_channel,
        "last_contacted_channel_label": (
            contact.get_last_contacted_channel_display()
            if contact.last_contacted_channel
            else ""
        ),
        "next_follow_up_on": contact.next_follow_up_on.isoformat()
        if contact.next_follow_up_on
        else None,
        "do_not_contact": contact.do_not_contact,
        "outreach_email_bounced": contact.outreach_email_bounced,
        "starred": contact.starred,
        "response": contact.response,
        "response_label": contact.get_response_display() if contact.response else "",
        "response_reason": contact.response_reason,
        "outreach_email_subject": contact.outreach_email_subject,
        "outreach_email_body": contact.outreach_email_body,
        "outreach_email_status": contact.outreach_email_status,
        "outreach_email_status_label": (
            contact.get_outreach_email_status_display()
            if contact.outreach_email_status
            else ""
        ),
        "outreach_email_opened": contact.outreach_email_opened,
        "outreach_email_opened_at": _iso(contact.outreach_email_opened_at),
        "tracking_slug": contact.tracking_slug,
        "tracking_url": contact.tracking_url,
        "created_at": _iso(contact.created_at),
        "updated_at": _iso(contact.updated_at),
    }


def _blog_section(value):
    section = str(value or "").strip().lower()
    allowed = _blog_section_values()
    if section not in allowed:
        raise ToolError(
            "section must be one of: "
            + ", ".join(repr(v) for v in sorted(allowed))
            + " (empty string is the main Blog). Create new sections in the web editor."
        )
    return section


def _get_blog_post(slug="", post_id=None):
    slug = (slug or "").strip()
    if post_id not in (None, ""):
        try:
            pk = int(post_id)
        except (TypeError, ValueError) as exc:
            raise ToolError("post_id must be an integer.") from exc
        post = BlogPost.objects.filter(pk=pk).first()
        if post is None:
            raise ToolError(f"No blog post with id {pk}.")
    elif slug:
        post = BlogPost.objects.filter(slug=slug).first()
        if post is None:
            raise ToolError(f"No blog post with slug {slug!r}.")
    else:
        raise ToolError("Pass slug or post_id.")
    return post


def _serialize_blog_post(post, include_body=True):
    data = {
        "id": post.id,
        "status": "published" if post.is_published else "draft",
        "title": post.title,
        "heading": post.heading,
        "byline": post.byline,
        "slug": post.slug,
        "section": post.section,
        "section_label": post.get_section_display(),
        "excerpt": post.excerpt,
        "meta_description": post.meta_description,
        "seo_notes": post.seo_notes,
        "word_count": len(post.body.split()),
        "preview_url": public_absolute_url(post.get_absolute_url()),
        "edit_url": public_absolute_url(post.get_edit_url()),
        "published_at": _iso(post.published_at) if post.published_at else None,
        "created_at": _iso(post.created_at),
        "updated_at": _iso(post.updated_at),
    }
    if include_body:
        data["body"] = post.body
    return data


def _blog_form_error(form):
    parts = []
    for field, errors in form.errors.items():
        label = "post" if field == "__all__" else field
        parts.append(f"{label}: {'; '.join(errors)}")
    return "; ".join(parts) or "Invalid blog draft."


def _crm_form_error(form):
    parts = []
    for field, errors in form.errors.items():
        label = "contact" if field == "__all__" else field
        parts.append(f"{label}: {'; '.join(errors)}")
    return "; ".join(parts) or "Invalid CRM contact."


def _crm_coalesce_notes_append(append_notes="", notes_append=""):
    first = (append_notes or "").strip() if append_notes is not None else ""
    second = (notes_append or "").strip() if notes_append is not None else ""
    if first and second:
        return f"{first}\n{second}"
    return first or second


def _crm_append_notes(contact, text):
    extra = (text or "").strip()
    if not extra:
        return False
    existing = (contact.notes or "").strip()
    contact.notes = f"{existing}\n\n{extra}".strip() if existing else extra
    return True


def _crm_parse_sent_at(value):
    if value in (None, ""):
        now = timezone.now()
        return now, timezone.localdate()
    raw = str(value).strip()
    parsed = parse_datetime(raw)
    if parsed is not None:
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
        return parsed, timezone.localtime(parsed).date()
    day = parse_date(raw)
    if day is not None:
        when = timezone.make_aware(
            datetime.combine(day, time.min),
            timezone.get_current_timezone(),
        )
        return when, day
    raise ToolError("sent_at must be YYYY-MM-DD or an ISO datetime.")


def _crm_email_log_note_line(sent_at, message_id=""):
    when = timezone.localtime(sent_at) if timezone.is_aware(sent_at) else sent_at
    stamp = when.strftime("%Y-%m-%d %H:%M:%S")
    mid = (message_id or "").strip()
    suffix = f" ({mid})" if mid else ""
    return f"{stamp}: outreach email sent{suffix}."


def _crm_clamp_follow_up_days(value):
    if value in (None, ""):
        return CRM_EMAIL_FOLLOW_UP_DAYS_DEFAULT
    try:
        days = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError("follow_up_days must be an integer.") from exc
    return max(0, min(days, 366))


def _crm_set_stage_emailed(contact):
    if contact.stage in CRM_EMAIL_STAGE_NO_REGRESS:
        return
    contact.stage = CrmContact.Stage.EMAILED


def _apply_log_crm_email(
    contact,
    *,
    subject="",
    body="",
    sent_at="",
    message_id="",
    follow_up_days=CRM_EMAIL_FOLLOW_UP_DAYS_DEFAULT,
):
    sent_dt, sent_date = _crm_parse_sent_at(sent_at)
    days = _crm_clamp_follow_up_days(follow_up_days)
    contact.last_contacted_on = sent_date
    contact.last_contacted_channel = CrmContact.ContactChannel.EMAIL
    _crm_set_stage_emailed(contact)
    contact.next_follow_up_on = (
        sent_date + timedelta(days=days) if days else None
    )
    contact.outreach_email_subject = (subject or "").strip()
    contact.outreach_email_body = (body or "").strip()
    contact.outreach_email_status = CrmContact.OutreachEmailStatus.APPROVED
    _crm_append_notes(contact, _crm_email_log_note_line(sent_dt, message_id))
    contact.save(
        update_fields=[
            "last_contacted_on",
            "last_contacted_channel",
            "stage",
            "next_follow_up_on",
            "outreach_email_subject",
            "outreach_email_body",
            "outreach_email_status",
            "notes",
            "updated_at",
        ]
    )
    return contact


def _crm_has_bulk_narrowing_filter(
    query="",
    contact_type="",
    stage="",
    follow_up_due_by="",
    outreach_email_status="",
    last_contacted="",
    call="",
    opened="",
    bounced="",
    response="",
    starred=None,
    source="",
    min_contact_id=None,
    max_contact_id=None,
):
    if (query or "").strip():
        return True
    if (contact_type or "").strip() or (stage or "").strip():
        return True
    if (source or "").strip():
        return True
    if (follow_up_due_by or "").strip() or (outreach_email_status or "").strip():
        return True
    if (
        (last_contacted or "").strip()
        or (call or "").strip()
        or (opened or "").strip()
        or (bounced or "").strip()
        or (response or "").strip()
    ):
        return True
    if starred is not None and starred != "":
        return True
    if min_contact_id not in (None, "") or max_contact_id not in (None, ""):
        return True
    return False


def _crm_bulk_target_contacts(
    contact_ids=None,
    tracking_slugs=None,
    query="",
    contact_type="",
    stage="",
    follow_up_due_by="",
    do_not_contact=None,
    outreach_email_status="",
    last_contacted="",
    call="",
    opened="",
    bounced="",
    response="",
    sort="",
    starred=None,
    source="",
    min_contact_id=None,
    max_contact_id=None,
):
    failed = []
    ids = contact_ids if contact_ids is not None else []
    slugs = tracking_slugs if tracking_slugs is not None else []
    use_ids = bool(ids) or bool(slugs)
    if use_ids:
        if ids and not isinstance(ids, list):
            raise ToolError("contact_ids must be an array of integers.")
        if slugs and not isinstance(slugs, list):
            raise ToolError("tracking_slugs must be an array of strings.")
        pks = set()
        for raw in ids:
            try:
                pks.add(int(raw))
            except (TypeError, ValueError) as exc:
                raise ToolError("contact_ids must contain integers only.") from exc
        for raw in slugs:
            slug = (raw or "").strip()
            if not slug:
                continue
            pk = (
                CrmContact.objects.filter(tracking_slug=slug)
                .values_list("pk", flat=True)
                .first()
            )
            if pk is None:
                failed.append({"tracking_slug": slug, "error": f"No CRM contact with tracking_slug {slug!r}."})
            else:
                pks.add(pk)
        if ids:
            id_list = [int(raw) for raw in ids]
            found_ids = set(
                CrmContact.objects.filter(pk__in=id_list).values_list("pk", flat=True)
            )
            for pk in id_list:
                if pk not in found_ids:
                    failed.append(
                        {"contact_id": pk, "error": f"No CRM contact with id {pk}."}
                    )
        contacts = list(CrmContact.objects.filter(pk__in=pks).order_by("id"))
        return contacts, failed
    if not _crm_has_bulk_narrowing_filter(
        query=query,
        contact_type=contact_type,
        stage=stage,
        follow_up_due_by=follow_up_due_by,
        outreach_email_status=outreach_email_status,
        last_contacted=last_contacted,
        call=call,
        opened=opened,
        bounced=bounced,
        response=response,
        starred=starred,
        source=source,
        min_contact_id=min_contact_id,
        max_contact_id=max_contact_id,
    ):
        raise ToolError(
            "Pass contact_ids, tracking_slugs, or at least one filter (e.g. source, query, contact_type, id range)."
        )
    contacts = list(
        _crm_contacts_matching_filters(
            query=query,
            contact_type=contact_type,
            stage=stage,
            follow_up_due_by=follow_up_due_by,
            do_not_contact=do_not_contact,
            outreach_email_status=outreach_email_status,
            last_contacted=last_contacted,
            call=call,
            opened=opened,
            bounced=bounced,
            response=response,
            sort=sort,
            starred=starred,
            source=source,
            min_contact_id=min_contact_id,
            max_contact_id=max_contact_id,
        )
    )
    return contacts, failed


def _crm_apply_patch_to_contact(contact, patch, notes_append="", embed_tracking=True):
    data = {field: getattr(contact, field) for field in CRM_FIELDS}
    form_data, outreach, starred_value = _crm_patch_to_form_data(
        patch, base=data, partial=True
    )
    form = CrmContactForm(form_data, instance=contact)
    if not form.is_valid():
        raise ToolError(_crm_form_error(form))
    contact = form.save()
    update_fields = []
    if starred_value is not None:
        contact.starred = _as_bool(starred_value, "starred")
        update_fields.append("starred")
    if _crm_append_notes(contact, notes_append):
        update_fields.append("notes")
    if update_fields:
        update_fields.append("updated_at")
        contact.save(update_fields=sorted(set(update_fields)))
    if outreach:
        _apply_outreach_email(
            contact,
            subject=outreach.get("outreach_email_subject"),
            body=outreach.get("outreach_email_body"),
            status=outreach.get("outreach_email_status"),
            embed_tracking=embed_tracking,
        )
    return contact


def _crm_contacts_matching_filters(
    query="",
    contact_type="",
    stage="",
    follow_up_due_by="",
    do_not_contact=None,
    outreach_email_status="",
    last_contacted="",
    call="",
    opened="",
    bounced="",
    response="",
    sort="",
    starred=None,
    source="",
    min_contact_id=None,
    max_contact_id=None,
):
    from django.db.models import Q

    type_value = (contact_type or "").strip()
    stage_value = (stage or "").strip()
    if stage_value and stage_value not in CRM_STAGE_VALUES:
        raise ToolError(
            "stage must be one of: " + ", ".join(sorted(CRM_STAGE_VALUES)) + "."
        )
    last_contacted_value = _crm_list_filter(
        last_contacted, "last_contacted", CRM_LAST_CONTACTED_CHOICES
    )
    call_value = _crm_list_filter(call, "call", CRM_CALL_CHOICES)
    opened_value = _crm_list_filter(opened, "opened", CRM_OPENED_CHOICES)
    bounced_value = _crm_list_filter(bounced, "bounced", CRM_BOUNCED_CHOICES)
    response_value = _crm_list_filter(response, "response", CRM_RESPONSE_CHOICES)
    sort_value = _crm_list_sort(sort)

    contacts = crm_queryset(
        contact_type=type_value,
        stage=stage_value,
        last_contacted=last_contacted_value,
        call=call_value,
        opened=opened_value,
        bounced=bounced_value,
        response=response_value,
        sort=sort_value,
    )
    q = (query or "").strip()
    if q:
        contacts = contacts.filter(
            Q(first_name__icontains=q)
            | Q(business_name__icontains=q)
            | Q(contact_type__icontains=q)
            | Q(region__icontains=q)
            | Q(country__icontains=q)
            | Q(website__icontains=q)
            | Q(email__icontains=q)
            | Q(phone__icontains=q)
            | Q(email_source__icontains=q)
            | Q(source__icontains=q)
            | Q(personalisation_detail__icontains=q)
            | Q(notes__icontains=q)
            | Q(stage__icontains=q)
            | Q(response__icontains=q)
            | Q(response_reason__icontains=q)
            | Q(outreach_email_subject__icontains=q)
            | Q(outreach_email_body__icontains=q)
            | Q(tracking_slug__icontains=q)
        )
    due_by = _parse_date_only(follow_up_due_by, "follow_up_due_by")
    if due_by is not None:
        contacts = contacts.filter(
            next_follow_up_on__isnull=False,
            next_follow_up_on__lte=due_by,
        )
    if do_not_contact is not None and do_not_contact != "":
        contacts = contacts.filter(do_not_contact=_as_bool(do_not_contact, "do_not_contact"))
    if starred is not None and starred != "":
        contacts = contacts.filter(starred=_as_bool(starred, "starred"))
    email_status = (outreach_email_status or "").strip()
    if email_status:
        if email_status not in CRM_EMAIL_STATUS_VALUES:
            raise ToolError(
                "outreach_email_status must be one of: "
                + ", ".join(sorted(CRM_EMAIL_STATUS_VALUES))
                + "."
            )
        contacts = contacts.filter(outreach_email_status=email_status)
    source_value = (source or "").strip()
    if source_value:
        contacts = contacts.filter(source=source_value)
    min_id = _crm_optional_int(min_contact_id, "min_contact_id")
    max_id = _crm_optional_int(max_contact_id, "max_contact_id")
    if min_id is not None:
        contacts = contacts.filter(pk__gte=min_id)
    if max_id is not None:
        contacts = contacts.filter(pk__lte=max_id)
    if min_id is not None and max_id is not None and min_id > max_id:
        raise ToolError("min_contact_id cannot be greater than max_contact_id.")
    return contacts


def _crm_optional_int(value, param):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{param} must be an integer.") from exc


def _apply_outreach_email(
    contact, subject=None, body=None, status=None, embed_tracking=True
):
    update_fields = []
    if subject is not None:
        contact.outreach_email_subject = (subject or "").strip()
        update_fields.append("outreach_email_subject")
    if body is not None:
        contact.outreach_email_body = (body or "").strip()
        update_fields.append("outreach_email_body")
    if status is not None:
        cleaned = (status or "").strip()
        if cleaned and cleaned not in CRM_EMAIL_STATUS_VALUES:
            raise ToolError(
                "outreach_email_status must be one of: "
                + ", ".join(sorted(CRM_EMAIL_STATUS_VALUES))
                + "."
            )
        contact.outreach_email_status = cleaned
        update_fields.append("outreach_email_status")
    elif subject is not None or body is not None:
        if contact.outreach_email_subject or contact.outreach_email_body:
            contact.outreach_email_status = CrmContact.OutreachEmailStatus.DRAFT
        else:
            contact.outreach_email_status = ""
        update_fields.append("outreach_email_status")
    if embed_tracking and contact.ensure_tracking_url_in_body():
        if "outreach_email_body" not in update_fields:
            update_fields.append("outreach_email_body")
    if not update_fields:
        return contact
    update_fields.append("updated_at")
    contact.save(update_fields=sorted(set(update_fields)))
    return contact


def as_tool_result(data, is_error=False):
    if is_error:
        text = data if isinstance(data, str) else json.dumps(data, default=str)
        payload = {"error": text} if isinstance(data, str) else data
    else:
        payload = data
        text = json.dumps(data, indent=2, default=str)
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": payload,
        "isError": is_error,
    }
