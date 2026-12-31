"""Shared CRM list filtering and ordering (web /crm/ and Grok MCP)."""

from datetime import timedelta

from django.db.models import Case, F, IntegerField, When
from django.utils import timezone

from .models import CrmContact

CRM_LAST_CONTACTED_CHOICES = (
    ("never", "Never contacted"),
    ("7d", "Last 7 days"),
    ("30d", "Last 30 days"),
    ("90d", "Last 90 days"),
    ("older", "Over 90 days ago"),
)

CRM_CALL_CHOICES = (
    ("called", "Called"),
    ("not_called", "Not called"),
)

CRM_OPENED_CHOICES = (
    ("opened", "Opened"),
    ("not_opened", "Not opened"),
)

CRM_BOUNCED_CHOICES = (
    ("bounced", "Bounced"),
    ("not_bounced", "Not bounced"),
)

CRM_RESPONSE_CHOICES = (("none", "No response"), *CrmContact.Response.choices)

CRM_SORT_CHOICES = (
    ("name", "Name A–Z"),
    ("last_contacted_desc", "Last contacted · newest"),
    ("last_contacted_asc", "Last contacted · oldest"),
    ("follow_up", "Next follow-up"),
    ("stage", "Stage"),
    ("newest", "Recently added"),
)
CRM_SORT_DEFAULT = "name"


def crm_queryset(
    contact_type="",
    stage="",
    last_contacted="",
    call="",
    opened="",
    bounced="",
    response="",
    sort=CRM_SORT_DEFAULT,
):
    contacts = CrmContact.objects.all()
    if contact_type:
        contacts = contacts.filter(contact_type=contact_type)
    if stage:
        contacts = contacts.filter(stage=stage)
    if last_contacted == "never":
        contacts = contacts.filter(last_contacted_on__isnull=True)
    elif last_contacted in {"7d", "30d", "90d"}:
        days = int(last_contacted[:-1])
        since = timezone.localdate() - timedelta(days=days)
        contacts = contacts.filter(last_contacted_on__gte=since)
    elif last_contacted == "older":
        cutoff = timezone.localdate() - timedelta(days=90)
        contacts = contacts.filter(last_contacted_on__lt=cutoff)
    if call == "called":
        contacts = contacts.filter(
            last_contacted_channel=CrmContact.ContactChannel.CALL
        )
    elif call == "not_called":
        contacts = contacts.exclude(
            last_contacted_channel=CrmContact.ContactChannel.CALL
        )
    if opened == "opened":
        contacts = contacts.filter(outreach_email_opened_at__isnull=False)
    elif opened == "not_opened":
        contacts = contacts.filter(outreach_email_opened_at__isnull=True)
    if bounced == "bounced":
        contacts = contacts.filter(outreach_email_bounced=True)
    elif bounced == "not_bounced":
        contacts = contacts.filter(outreach_email_bounced=False)
    if response == "none":
        contacts = contacts.filter(response="")
    elif response:
        contacts = contacts.filter(response=response)

    name_order = ("-starred", "business_name", "first_name", "id")
    if sort == "last_contacted_desc":
        return contacts.order_by(
            "-starred",
            F("last_contacted_on").desc(nulls_last=True),
            "business_name",
            "first_name",
            "id",
        )
    if sort == "last_contacted_asc":
        return contacts.order_by(
            "-starred",
            F("last_contacted_on").asc(nulls_last=True),
            "business_name",
            "first_name",
            "id",
        )
    if sort == "follow_up":
        return contacts.order_by(
            "-starred",
            F("next_follow_up_on").asc(nulls_last=True),
            "business_name",
            "first_name",
            "id",
        )
    if sort == "stage":
        stage_rank = Case(
            *[
                When(stage=value, then=index)
                for index, (value, _label) in enumerate(CrmContact.Stage.choices)
            ],
            default=len(CrmContact.Stage.choices),
            output_field=IntegerField(),
        )
        return contacts.annotate(_stage_rank=stage_rank).order_by(
            "-starred",
            "_stage_rank",
            "business_name",
            "first_name",
            "id",
        )
    if sort == "newest":
        return contacts.order_by("-starred", "-created_at", "-id")
    return contacts.order_by(*name_order)