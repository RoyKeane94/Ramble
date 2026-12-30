import json
import logging
from datetime import timedelta
from urllib.parse import urlencode

import segno
from django.conf import settings as django_settings
from django.contrib.auth import login, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import (
    LoginView,
    LogoutView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Case, F, IntegerField, When
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from rest_framework.authtoken.models import Token

from core.traffic import normalize_period, traffic_report
from notes.models import Note
from notes.usage import usage_for_user

from .forms import (
    CrmContactForm,
    CrmOutreachEmailForm,
    EmailAuthenticationForm,
    RamblePasswordResetForm,
    SignupForm,
    StyledPasswordChangeForm,
    StyledSetPasswordForm,
    TakeReadyWebhookForm,
)
from .formats import format_day_ordinal
from .kpi import format_duration, user_kpis
from .models import (
    CrmContact,
    PendingSignup,
    crm_contact_type_choices,
    crm_contact_type_label_map,
    ensure_crm_contact_type,
)
from .apple_billing import (
    AppleBillingError,
    handle_apple_notification,
    notification_payload_from_request,
)
from .stripe_billing import (
    SUBSCRIPTION_AMOUNT_GBP,
    StripeNotConfigured,
    construct_webhook_event,
    create_billing_portal_session,
    create_checkout_session,
    fulfill_checkout_session,
    handle_webhook_event,
    publishable_key,
    refresh_user_subscription,
    retrieve_checkout_session,
)

log = logging.getLogger("ramble.stripe")
auth_log = logging.getLogger("ramble.auth")

PASSWORD_RESET_WINDOW_SECONDS = 60 * 60
PASSWORD_RESET_EMAIL_LIMIT = 3
PASSWORD_RESET_IP_LIMIT = 10


class RambleLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = EmailAuthenticationForm
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["app_store_url"] = getattr(
            django_settings,
            "APP_STORE_URL",
            "https://apps.apple.com/gb/app/ramble-talk-to-text-notes/id6810091886",
        )
        return context


class RambleLogoutView(LogoutView):
    next_page = reverse_lazy("login")


def _client_ip(request):
    forwarded = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    return (request.META.get("REMOTE_ADDR") or "").strip() or "unknown"


def _cache_count(key):
    try:
        return int(cache.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def password_reset_rate_limited(request, email):
    email_key = f"pwreset:email:{(email or '').strip().lower()}"
    ip_key = f"pwreset:ip:{_client_ip(request)}"
    email_count = _cache_count(email_key)
    ip_count = _cache_count(ip_key)
    if email_count >= PASSWORD_RESET_EMAIL_LIMIT or ip_count >= PASSWORD_RESET_IP_LIMIT:
        return True
    cache.set(email_key, email_count + 1, PASSWORD_RESET_WINDOW_SECONDS)
    cache.set(ip_key, ip_count + 1, PASSWORD_RESET_WINDOW_SECONDS)
    return False


class RamblePasswordResetView(PasswordResetView):
    template_name = "accounts/password_reset.html"
    email_template_name = "emails/password_reset.txt"
    html_email_template_name = "emails/password_reset.html"
    subject_template_name = "emails/password_reset_subject.txt"
    form_class = RamblePasswordResetForm
    success_url = reverse_lazy("password_reset_done")

    def form_valid(self, form):
        email = form.cleaned_data["email"]
        if password_reset_rate_limited(self.request, email):
            auth_log.warning("Password reset rate limited")
            return redirect(self.get_success_url())
        return super().form_valid(form)


class RamblePasswordResetDoneView(PasswordResetDoneView):
    template_name = "accounts/password_reset_done.html"


class RamblePasswordResetConfirmView(PasswordResetConfirmView):
    template_name = "accounts/password_reset_confirm.html"
    form_class = StyledSetPasswordForm
    success_url = reverse_lazy("password_reset_complete")

    def form_valid(self, form):
        response = super().form_valid(form)
        Token.objects.filter(user=form.user).delete()
        return response


class RamblePasswordResetCompleteView(PasswordResetCompleteView):
    template_name = "accounts/password_reset_complete.html"


def signup(request):
    if request.user.is_authenticated:
        # Keep ?ref= so CRM open-tracking still runs after the signed-in redirect.
        ref = (request.GET.get("ref") or "").strip()
        if ref:
            return redirect(f"{reverse(django_settings.LOGIN_REDIRECT_URL)}?{urlencode({'ref': ref})}")
        return redirect(django_settings.LOGIN_REDIRECT_URL)

    form = SignupForm()
    error = ""
    checkout = None

    if request.method == "POST":
        form = SignupForm(request.POST)
        if form.is_valid():
            pending = PendingSignup.create_for_credentials(
                form.cleaned_data["email"],
                form.cleaned_data["password1"],
            )
            # Append the Stripe placeholder after build_absolute_uri so braces stay unencoded.
            return_url = (
                request.build_absolute_uri(reverse("signup_success"))
                + "?session_id={CHECKOUT_SESSION_ID}"
            )
            try:
                pk = publishable_key()
                session = create_checkout_session(
                    pending=pending,
                    return_url=return_url,
                )
            except StripeNotConfigured:
                pending.delete()
                error = "Payments are not available right now. Please try again later."
            except Exception:
                log.exception("Failed to create Stripe checkout session")
                pending.delete()
                error = "Could not start checkout. Please try again."
            else:
                pending.stripe_checkout_session_id = session.id
                pending.save(update_fields=["stripe_checkout_session_id"])
                checkout = {
                    "publishable_key": pk,
                    "client_secret": session.client_secret,
                    "email": pending.email,
                }

    return render(
        request,
        "accounts/signup.html",
        {
            "form": form,
            "error": error,
            "checkout": checkout,
            "price_label": f"£{SUBSCRIPTION_AMOUNT_GBP}",
            "app_store_url": getattr(
                django_settings,
                "APP_STORE_URL",
                "https://apps.apple.com/gb/app/ramble-talk-to-text-notes/id6810091886",
            ),
        },
    )


def signup_success(request):
    session_id = (request.GET.get("session_id") or "").strip()
    if not session_id:
        return redirect("signup")

    try:
        session = retrieve_checkout_session(session_id)
        user = fulfill_checkout_session(session)
    except StripeNotConfigured:
        return render(
            request,
            "accounts/signup_result.html",
            {
                "title": "Almost there",
                "message": "Payment succeeded, but account setup is delayed. Please contact support if you cannot sign in.",
            },
            status=503,
        )
    except Exception:
        log.exception("Signup success fulfillment failed session=%s", session_id)
        return render(
            request,
            "accounts/signup_result.html",
            {
                "title": "Almost there",
                "message": "Payment went through. We’re finishing your account — try signing in in a moment.",
            },
            status=503,
        )

    if user is None:
        return render(
            request,
            "accounts/signup_result.html",
            {
                "title": "Payment pending",
                "message": "Stripe has not confirmed payment yet. If you were charged, try signing in shortly.",
            },
        )

    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    return render(
        request,
        "accounts/signup_welcome.html",
        _app_store_context(email=user.email),
    )


def _app_store_context(*, email=""):
    app_store_url = getattr(
        django_settings,
        "APP_STORE_URL",
        "https://apps.apple.com/gb/app/ramble-talk-to-text-notes/id6810091886",
    )
    qr = segno.make(app_store_url, error="m")
    return {
        "app_store_url": app_store_url,
        "app_store_qr": qr.svg_data_uri(scale=5, border=1),
        "account_email": email,
    }


def signup_cancel(request):
    return render(
        request,
        "accounts/signup_result.html",
        {
            "title": "Checkout cancelled",
            "message": "No account was created. You can start again whenever you’re ready.",
            "show_retry": True,
        },
    )


@csrf_exempt
@require_POST
def stripe_webhook(request):
    signature = request.META.get("HTTP_STRIPE_SIGNATURE", "")
    try:
        event = construct_webhook_event(request.body, signature)
    except StripeNotConfigured:
        return HttpResponse(status=503)
    except Exception as exc:
        log.warning("Stripe webhook rejected: %s", exc)
        return HttpResponseBadRequest("Invalid payload")

    try:
        handle_webhook_event(event)
    except Exception:
        log.exception("Stripe webhook handler failed type=%s", getattr(event, "type", None))
        return HttpResponse(status=500)

    return HttpResponse(status=200)


@csrf_exempt
@require_POST
def apple_notification(request):
    try:
        signed_payload = notification_payload_from_request(request)
        handle_apple_notification(signed_payload)
    except AppleBillingError as exc:
        log.warning("Apple notification rejected: %s", exc)
        return HttpResponseBadRequest("Invalid payload")
    except Exception:
        log.exception("Apple notification handler failed")
        return HttpResponse(status=500)
    return HttpResponse(status=200)


@login_required
@require_POST
def billing_portal(request):
    customer_id = (request.user.stripe_customer_id or "").strip()
    if not customer_id:
        return redirect("settings")

    return_url = request.build_absolute_uri(reverse("settings"))
    try:
        session = create_billing_portal_session(
            customer_id=customer_id,
            return_url=return_url,
        )
    except StripeNotConfigured:
        log.warning("Billing portal unavailable — Stripe not configured")
        return redirect("settings")
    except Exception:
        log.exception("Failed to create billing portal session user=%s", request.user.email)
        return redirect("settings")
    return redirect(session.url, permanent=False)


@login_required
def settings(request):
    mcp_token_plain = None
    webhook_form = TakeReadyWebhookForm()
    webhook_saved = False
    webhook_cleared = False
    show_webhook_form = False

    if request.method == "POST":
        intent = request.POST.get("intent")
        if intent == "mcp_token":
            mcp_token_plain = request.user.issue_mcp_token()
        elif intent == "take_ready_webhook":
            show_webhook_form = True
            webhook_form = TakeReadyWebhookForm(request.POST)
            if webhook_form.is_valid():
                request.user.save_take_ready_webhook(
                    webhook_form.cleaned_data["url"],
                    webhook_form.cleaned_data["key"],
                )
                webhook_saved = True
                webhook_form = TakeReadyWebhookForm()
                show_webhook_form = False
        elif intent == "clear_take_ready_webhook":
            request.user.clear_take_ready_webhook()
            webhook_cleared = True
            show_webhook_form = True
        elif intent == "edit_take_ready_webhook":
            show_webhook_form = True
    elif (request.user.stripe_customer_id or "").strip():
        # Portal returns here; sync so cancel shows up even if webhooks are delayed.
        refresh_user_subscription(request.user)

    if not request.user.has_take_ready_webhook:
        show_webhook_form = True

    notes = Note.objects.filter(user=request.user)
    latest = notes.order_by("-updated_at").first()
    mcp_url = request.build_absolute_uri("/mcp").rstrip("/")
    grok_mcp_url = request.build_absolute_uri("/mcp/grok").rstrip("/")
    return render(
        request,
        "accounts/settings.html",
        {
            "note_count": notes.count(),
            "last_synced": latest.updated_at if latest else None,
            "minute_usage": usage_for_user(request.user),
            "mcp_url": mcp_url,
            "grok_mcp_url": grok_mcp_url,
            "mcp_token_plain": mcp_token_plain,
            "can_manage_billing": bool((request.user.stripe_customer_id or "").strip()),
            "apple_billed": bool((request.user.apple_original_transaction_id or "").strip()),
            "subscription_status": (request.user.subscription_status or "").strip(),
            "account_active": bool(request.user.account_active),
            "webhook_form": webhook_form,
            "webhook_saved": webhook_saved,
            "webhook_cleared": webhook_cleared,
            "show_webhook_form": show_webhook_form,
        },
    )


@login_required
def change_password(request):
    password_form = StyledPasswordChangeForm(request.user)
    password_saved = False

    if request.method == "POST":
        password_form = StyledPasswordChangeForm(request.user, request.POST)
        if password_form.is_valid():
            user = password_form.save()
            update_session_auth_hash(request, user)
            password_saved = True
            password_form = StyledPasswordChangeForm(request.user)

    return render(
        request,
        "accounts/change_password.html",
        {
            "password_form": password_form,
            "password_saved": password_saved,
        },
    )


@login_required
def kpi_dashboard(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    period = normalize_period(request.GET.get("period"))
    view = request.GET.get("view", "table").strip().lower()
    if view not in {"table", "graph"}:
        view = "table"
    traffic = traffic_report(period=period)
    traffic["view"] = view
    rows = [
        {
            "email": row.email,
            "date_joined": row.date_joined,
            "take_count": row.take_count,
            "signup_to_first": format_duration(row.signup_to_first),
            "first_to_second": format_duration(row.first_to_second),
            "last_take_at": row.last_take_at,
            "days_since_last": row.days_since_last,
            "active_days": row.active_days,
            "current_streak": row.current_streak,
        }
        for row in user_kpis()
    ]
    return render(
        request,
        "accounts/kpi.html",
        {
            "kpi_rows": rows,
            "traffic": traffic,
            "nav_section": "kpi",
        },
    )


CRM_PAGE_SIZE = 50
CRM_OPEN_CONFIRM_SECONDS = 3


def _require_superuser(request):
    if not request.user.is_superuser:
        raise PermissionDenied


def _crm_open_request_ignored(request):
    purpose = (
        request.META.get("HTTP_SEC_PURPOSE", "")
        or request.META.get("HTTP_PURPOSE", "")
    ).lower()
    if purpose == "prefetch":
        return True
    from core.traffic import _is_bot

    return _is_bot(request.META.get("HTTP_USER_AGENT", ""))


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

CRM_SORT_CHOICES = (
    ("name", "Name A–Z"),
    ("last_contacted_desc", "Last contacted · newest"),
    ("last_contacted_asc", "Last contacted · oldest"),
    ("follow_up", "Next follow-up"),
    ("stage", "Stage"),
    ("newest", "Recently added"),
)
CRM_SORT_DEFAULT = "name"


def _crm_choice_filter(request, param, choices):
    value = (request.GET.get(param) or request.POST.get(param) or "").strip()
    allowed = {choice for choice, _label in choices}
    if value and value not in allowed:
        return ""
    return value


def _crm_type_filter(request):
    return _crm_choice_filter(request, "type", crm_contact_type_choices())


def _crm_stage_filter(request):
    return _crm_choice_filter(request, "stage", CrmContact.Stage.choices)


def _crm_last_contacted_filter(request):
    return _crm_choice_filter(request, "last_contacted", CRM_LAST_CONTACTED_CHOICES)


def _crm_call_filter(request):
    return _crm_choice_filter(request, "call", CRM_CALL_CHOICES)


def _crm_opened_filter(request):
    return _crm_choice_filter(request, "opened", CRM_OPENED_CHOICES)


def _crm_sort(request):
    value = (request.GET.get("sort") or request.POST.get("sort") or "").strip()
    allowed = {choice for choice, _label in CRM_SORT_CHOICES}
    if value in allowed:
        return value
    return CRM_SORT_DEFAULT


def _crm_filters(request):
    return {
        "contact_type": _crm_type_filter(request),
        "stage": _crm_stage_filter(request),
        "last_contacted": _crm_last_contacted_filter(request),
        "call": _crm_call_filter(request),
        "opened": _crm_opened_filter(request),
        "sort": _crm_sort(request),
    }


def _crm_filter_params(
    contact_type="",
    stage="",
    last_contacted="",
    call="",
    opened="",
    sort=CRM_SORT_DEFAULT,
):
    params = {}
    if contact_type:
        params["type"] = contact_type
    if stage:
        params["stage"] = stage
    if last_contacted:
        params["last_contacted"] = last_contacted
    if call:
        params["call"] = call
    if opened:
        params["opened"] = opened
    if sort and sort != CRM_SORT_DEFAULT:
        params["sort"] = sort
    return params


def _crm_list_url(
    page=None,
    contact_type="",
    stage="",
    last_contacted="",
    call="",
    opened="",
    sort=CRM_SORT_DEFAULT,
):
    url = reverse("crm")
    params = _crm_filter_params(
        contact_type=contact_type,
        stage=stage,
        last_contacted=last_contacted,
        call=call,
        opened=opened,
        sort=sort,
    )
    try:
        number = int(page)
    except (TypeError, ValueError):
        number = 1
    if number > 1:
        params["page"] = number
    if not params:
        return url
    return f"{url}?{urlencode(params)}"


def _crm_queryset(
    contact_type="",
    stage="",
    last_contacted="",
    call="",
    opened="",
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


def _crm_page(request, queryset):
    return Paginator(queryset, CRM_PAGE_SIZE).get_page(request.GET.get("page"))


def _crm_list_context(request, *, form, editing=None, crm_modal_open=False):
    filters = _crm_filters(request)
    page_obj = _crm_page(request, _crm_queryset(**filters))
    filter_query = urlencode(_crm_filter_params(**filters))
    return {
        "contacts": page_obj.object_list,
        "page_obj": page_obj,
        "form": form,
        "nav_section": "crm",
        "editing": editing,
        "crm_modal_open": crm_modal_open,
        "crm_return_page": page_obj.number,
        "crm_type_filter": filters["contact_type"],
        "crm_type_choices": crm_contact_type_choices(),
        "crm_type_labels": crm_contact_type_label_map(),
        "crm_stage_filter": filters["stage"],
        "crm_stage_choices": CrmContact.Stage.choices,
        "crm_last_contacted_filter": filters["last_contacted"],
        "crm_last_contacted_choices": CRM_LAST_CONTACTED_CHOICES,
        "crm_call_filter": filters["call"],
        "crm_call_choices": CRM_CALL_CHOICES,
        "crm_opened_filter": filters["opened"],
        "crm_opened_choices": CRM_OPENED_CHOICES,
        "crm_sort": filters["sort"],
        "crm_sort_choices": CRM_SORT_CHOICES,
        "crm_filter_query": filter_query,
        "crm_return_url": _crm_list_url(page=page_obj.number, **filters),
    }


@login_required
@require_POST
def crm_type_create(request):
    """Create a new CRM contact type (superuser JSON API)."""
    _require_superuser(request)
    label = (request.POST.get("label") or "").strip()
    if not label:
        return JsonResponse({"ok": False, "error": "Enter a type name."}, status=400)
    if len(label) > 120:
        return JsonResponse(
            {"ok": False, "error": "Type name is too long (120 characters max)."},
            status=400,
        )
    try:
        contact_type = ensure_crm_contact_type(label)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse(
        {"ok": True, "slug": contact_type.slug, "label": contact_type.label}
    )


@login_required
def crm_list(request):
    _require_superuser(request)
    form = CrmContactForm()
    if request.method == "POST":
        form = CrmContactForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect(_crm_list_url(**_crm_filters(request)))
    return render(
        request,
        "accounts/crm.html",
        _crm_list_context(
            request,
            form=form,
            editing=None,
            crm_modal_open=bool(form.errors),
        ),
    )


@login_required
def crm_edit(request, pk):
    _require_superuser(request)
    contact = get_object_or_404(CrmContact, pk=pk)
    form = CrmContactForm(instance=contact)
    page = request.GET.get("page") or request.POST.get("page")
    filters = _crm_filters(request)
    if request.method == "POST":
        form = CrmContactForm(request.POST, instance=contact)
        if form.is_valid():
            form.save()
            return redirect(_crm_list_url(page=page, **filters))
    return render(
        request,
        "accounts/crm.html",
        _crm_list_context(
            request,
            form=form,
            editing=contact,
            crm_modal_open=True,
        ),
    )


@login_required
@require_POST
def crm_delete(request, pk):
    _require_superuser(request)
    contact = get_object_or_404(CrmContact, pk=pk)
    contact.delete()
    return redirect(
        _crm_list_url(
            page=request.POST.get("page") or request.GET.get("page"),
            **_crm_filters(request),
        )
    )


def _crm_return_from_request(request):
    return _crm_list_url(
        page=request.POST.get("page") or request.GET.get("page"),
        **_crm_filters(request),
    )


CRM_INLINE_FIELDS = frozenset(
    {
        "region",
        "country",
        "notes",
        "contact_type",
    }
)


def _clean_crm_inline_value(contact, field, value):
    form = CrmContactForm(instance=contact)
    django_field = form.fields[field]
    cleaned = django_field.clean(value)
    cleaner = getattr(form, f"clean_{field}", None)
    if cleaner is not None:
        form.cleaned_data = {field: cleaned}
        cleaned = cleaner()
    return cleaned


@login_required
@require_POST
def crm_log_call(request, pk):
    """Mark a contact as called today (mobile quick action)."""
    _require_superuser(request)
    contact = get_object_or_404(CrmContact, pk=pk)
    today = timezone.localdate()
    contact.last_contacted_on = today
    contact.last_contacted_channel = CrmContact.ContactChannel.CALL
    if contact.stage in {
        "",
        CrmContact.Stage.NOT_CONTACTED,
        CrmContact.Stage.EMAILED,
    }:
        contact.stage = CrmContact.Stage.CALLED
    contact.save(
        update_fields=[
            "last_contacted_on",
            "last_contacted_channel",
            "stage",
            "updated_at",
        ]
    )
    wants_json = "application/json" in (request.headers.get("Accept") or "")
    if wants_json:
        return JsonResponse(
            {
                "ok": True,
                "last_contacted_on": today.isoformat(),
                "last_contacted_label": format_day_ordinal(today),
                "channel": contact.last_contacted_channel,
                "channel_label": contact.get_last_contacted_channel_display(),
                "stage": contact.stage,
                "stage_label": contact.get_stage_display(),
            }
        )
    return redirect(_crm_return_from_request(request))


@login_required
@require_POST
def crm_toggle_star(request, pk):
    """Toggle whether a contact is starred."""
    _require_superuser(request)
    contact = get_object_or_404(CrmContact, pk=pk)
    contact.starred = not contact.starred
    contact.save(update_fields=["starred", "updated_at"])
    wants_json = "application/json" in (request.headers.get("Accept") or "")
    if wants_json:
        return JsonResponse({"ok": True, "starred": contact.starred})
    return redirect(_crm_return_from_request(request))


@login_required
@require_POST
def crm_field_update(request, pk):
    """Save a single CRM table cell via click-to-edit."""
    _require_superuser(request)
    contact = get_object_or_404(CrmContact, pk=pk)
    try:
        payload = json.loads(request.body.decode() or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)
    field = (payload.get("field") or "").strip()
    if field not in CRM_INLINE_FIELDS:
        return JsonResponse({"ok": False, "error": "Unknown field"}, status=400)
    raw = payload.get("value", "")
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raw = str(raw)
    try:
        cleaned = _clean_crm_inline_value(contact, field, raw)
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message or "Invalid value"}, status=400)
    setattr(contact, field, cleaned)
    contact.save(update_fields=[field, "updated_at"])
    payload = {"ok": True, "field": field, "value": cleaned}
    if field == "contact_type" and cleaned:
        payload["label"] = crm_contact_type_label_map().get(cleaned, cleaned)
    return JsonResponse(payload)


def _save_outreach_email(contact, *, subject, body, status):
    contact.outreach_email_subject = subject
    contact.outreach_email_body = body
    contact.outreach_email_status = status
    contact.ensure_tracking_url_in_body()
    contact.save(
        update_fields=[
            "outreach_email_subject",
            "outreach_email_body",
            "outreach_email_status",
            "updated_at",
        ]
    )


@login_required
@require_POST
def crm_email_save(request, pk):
    _require_superuser(request)
    contact = get_object_or_404(CrmContact, pk=pk)
    form = CrmOutreachEmailForm(request.POST)
    if not form.is_valid():
        return redirect(_crm_return_from_request(request))
    _save_outreach_email(
        contact,
        subject=form.cleaned_data["outreach_email_subject"],
        body=form.cleaned_data["outreach_email_body"],
        status=CrmContact.OutreachEmailStatus.DRAFT,
    )
    return redirect(_crm_return_from_request(request))


@login_required
@require_POST
def crm_email_approve(request, pk):
    _require_superuser(request)
    contact = get_object_or_404(CrmContact, pk=pk)
    form = CrmOutreachEmailForm(request.POST)
    if form.is_valid():
        subject = form.cleaned_data["outreach_email_subject"]
        body = form.cleaned_data["outreach_email_body"]
    else:
        subject = contact.outreach_email_subject
        body = contact.outreach_email_body
    if not (subject or body):
        return redirect(_crm_return_from_request(request))
    _save_outreach_email(
        contact,
        subject=subject,
        body=body,
        status=CrmContact.OutreachEmailStatus.APPROVED,
    )
    return redirect(_crm_return_from_request(request))


@csrf_exempt
@require_POST
def crm_tracking_open_start(request, slug):
    """Begin a CRM email open timer for ?ref=<slug> visits."""
    if _crm_open_request_ignored(request):
        return HttpResponse(status=204)
    contact = CrmContact.objects.filter(tracking_slug=slug).first()
    if contact is None:
        return HttpResponse(status=204)
    if contact.outreach_email_opened_at:
        return JsonResponse({"status": "opened"})
    if contact.outreach_email_open_started_at is None:
        contact.outreach_email_open_started_at = timezone.now()
        contact.save(update_fields=["outreach_email_open_started_at", "updated_at"])
    return JsonResponse({"status": "started"})


@csrf_exempt
@require_POST
def crm_tracking_open_confirm(request, slug):
    """Confirm a CRM email open after the visitor has stayed ~3 seconds."""
    if _crm_open_request_ignored(request):
        return HttpResponse(status=204)
    contact = CrmContact.objects.filter(tracking_slug=slug).first()
    if contact is None:
        return HttpResponse(status=204)
    if contact.outreach_email_opened_at:
        return JsonResponse({"status": "opened"})
    now = timezone.now()
    started = contact.outreach_email_open_started_at
    if started is None:
        # Confirm arrived before start finished — begin the timer and ask to retry.
        contact.outreach_email_open_started_at = now
        contact.save(update_fields=["outreach_email_open_started_at", "updated_at"])
        return JsonResponse(
            {
                "status": "too_soon",
                "retry_after_ms": CRM_OPEN_CONFIRM_SECONDS * 1000,
            },
            status=409,
        )
    elapsed = now - started
    needed = timedelta(seconds=CRM_OPEN_CONFIRM_SECONDS)
    if elapsed < needed:
        remaining_ms = int((needed - elapsed).total_seconds() * 1000)
        return JsonResponse(
            {
                "status": "too_soon",
                "retry_after_ms": max(remaining_ms, 250),
            },
            status=409,
        )
    contact.outreach_email_opened_at = now
    contact.save(update_fields=["outreach_email_opened_at", "updated_at"])
    return JsonResponse({"status": "opened"})
