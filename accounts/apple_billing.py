import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone
from functools import lru_cache
from pathlib import Path

import jwt
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from .emails import schedule_check_in_email_for_user, send_welcome_email
from .entitlements import refresh_account_active
from .models import ProcessedAppleNotification

log = logging.getLogger("ramble.apple")

User = get_user_model()

CERT_DIR = Path(__file__).resolve().parent / "apple_certs"
CERT_FILES = (
    "AppleIncRootCertificate.cer",
    "AppleComputerRootCertificate.cer",
    "AppleRootCA-G2.cer",
    "AppleRootCA-G3.cer",
)

INACTIVE_NOTIFICATIONS = {
    "EXPIRED": "expired",
    "GRACE_PERIOD_EXPIRED": "expired",
    "REFUND": "refunded",
    "REVOKE": "revoked",
}


class AppleBillingError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@dataclass
class AppleTransaction:
    original_transaction_id: str
    product_id: str
    bundle_id: str
    expires_at: datetime | None
    revocation_date: datetime | None
    offer_type: int | None
    environment: str
    store_status: str = ""
    auto_renew: bool | None = None
    grace_expires_at: datetime | None = None


def apple_product_id() -> str:
    return (
        getattr(settings, "APPLE_PRODUCT_ID", "com.rambleapp.app.monthly") or ""
    ).strip() or "com.rambleapp.app.monthly"


def apple_bundle_id() -> str:
    return (
        getattr(settings, "APPLE_BUNDLE_ID", "com.rambleapp.app") or ""
    ).strip() or "com.rambleapp.app"


def apple_app_id() -> int:
    raw = str(getattr(settings, "APPLE_APP_ID", "6810091886") or "6810091886").strip()
    return int(raw)


def _apple_private_key() -> bytes:
    inline = (getattr(settings, "APPLE_PRIVATE_KEY", "") or "").strip()
    if inline:
        return inline.replace("\\n", "\n").encode("utf-8")
    path = (getattr(settings, "APPLE_PRIVATE_KEY_PATH", "") or "").strip()
    if path:
        key_path = Path(path).expanduser()
        if key_path.exists():
            return key_path.read_bytes()
    return b""


def apple_api_configured() -> bool:
    return bool(
        (getattr(settings, "APPLE_ISSUER_ID", "") or "").strip()
        and (getattr(settings, "APPLE_KEY_ID", "") or "").strip()
        and _apple_private_key()
    )


def _api_client_for(environment_name: str):
    from appstoreserverlibrary.api_client import AppStoreServerAPIClient
    from appstoreserverlibrary.models.Environment import Environment

    name = (environment_name or "").strip()
    environment = Environment.SANDBOX if name == "Sandbox" else Environment.PRODUCTION
    return AppStoreServerAPIClient(
        _apple_private_key(),
        getattr(settings, "APPLE_KEY_ID", "").strip(),
        getattr(settings, "APPLE_ISSUER_ID", "").strip(),
        apple_bundle_id(),
        environment,
    )


def _read_renewal(info, signed):
    if not signed:
        return
    renewal = _verifier_for(info.environment).verify_and_decode_renewal_info(signed)
    if renewal.originalTransactionId != info.original_transaction_id:
        raise AppleBillingError("Subscription details do not match.")
    if renewal.rawAutoRenewStatus in (0, 1):
        info.auto_renew = bool(renewal.rawAutoRenewStatus)
    info.grace_expires_at = _ms_to_datetime(renewal.gracePeriodExpiresDate)


def refresh_from_app_store(transaction_info: AppleTransaction) -> AppleTransaction:
    """Ask Apple for the current subscription state when the server API key is configured."""
    if not apple_api_configured():
        return transaction_info
    if transaction_info.environment in {"Xcode", "LocalTesting"}:
        return transaction_info

    try:
        response = _api_client_for(transaction_info.environment).get_all_subscription_statuses(
            transaction_info.original_transaction_id
        )
    except Exception:
        log.exception(
            "Apple subscription status lookup failed original=%s",
            transaction_info.original_transaction_id,
        )
        return transaction_info

    from appstoreserverlibrary.models.Status import Status

    matched = None
    for group in getattr(response, "data", None) or []:
        for item in getattr(group, "lastTransactions", None) or []:
            if str(getattr(item, "originalTransactionId", "") or "") == transaction_info.original_transaction_id:
                matched = item
                break
        if matched is not None:
            break
    if matched is None:
        return transaction_info

    signed_transaction = getattr(matched, "signedTransactionInfo", None)
    if signed_transaction:
        latest = verify_signed_transaction(signed_transaction)
        if latest.original_transaction_id != transaction_info.original_transaction_id:
            raise AppleBillingError("Subscription details do not match.")
        latest.auto_renew = transaction_info.auto_renew
        transaction_info = latest
    _read_renewal(transaction_info, getattr(matched, "signedRenewalInfo", None))

    status = getattr(matched, "status", None)
    if status == Status.EXPIRED:
        transaction_info.store_status = "expired"
        transaction_info.expires_at = transaction_info.expires_at or timezone.now()
        if transaction_info.expires_at > timezone.now():
            transaction_info.expires_at = timezone.now()
    elif status == Status.REVOKED:
        transaction_info.store_status = "revoked"
        transaction_info.revocation_date = transaction_info.revocation_date or timezone.now()
    elif status == Status.BILLING_GRACE_PERIOD:
        transaction_info.store_status = "grace"
    elif status == Status.BILLING_RETRY:
        transaction_info.store_status = "billing_retry"
    elif status == Status.ACTIVE:
        transaction_info.store_status = "trialing" if transaction_info.offer_type == 1 else "active"
    return transaction_info


@lru_cache(maxsize=1)
def _root_certificates() -> list[bytes]:
    certs = []
    for name in CERT_FILES:
        path = CERT_DIR / name
        if path.exists():
            certs.append(path.read_bytes())
    if not certs:
        raise AppleBillingError("Apple billing is not configured.", status=503)
    return certs


def _ms_to_datetime(value) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        millis = int(value)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(millis / 1000, tz=dt_timezone.utc)


def _peek_environment(signed_value: str) -> str:
    try:
        payload = jwt.decode(signed_value, options={"verify_signature": False})
    except Exception as exc:
        raise AppleBillingError("We couldn't verify that purchase.") from exc
    environment = (payload.get("environment") or "").strip()
    if environment:
        return environment
    data = payload.get("data") or {}
    if isinstance(data, dict):
        return (data.get("environment") or "").strip()
    return ""


def _verifier_for(environment_name: str):
    from appstoreserverlibrary.models.Environment import Environment
    from appstoreserverlibrary.signed_data_verifier import SignedDataVerifier

    name = (environment_name or "").strip()
    if name == "Xcode":
        if not getattr(settings, "DEBUG", False):
            raise AppleBillingError("We couldn't verify that purchase.")
        environment = Environment.XCODE
        app_apple_id = None
    elif name == "Sandbox":
        environment = Environment.SANDBOX
        app_apple_id = None
    else:
        environment = Environment.PRODUCTION
        app_apple_id = apple_app_id()

    enable_online_checks = not getattr(settings, "DEBUG", False)
    return SignedDataVerifier(
        _root_certificates(),
        enable_online_checks,
        environment,
        apple_bundle_id(),
        app_apple_id,
    )


def _decode_with_fallback(decode, signed_value: str):
    peeked = _peek_environment(signed_value)
    candidates = [peeked] if peeked else ["Production", "Sandbox"]
    if getattr(settings, "DEBUG", False) and "Xcode" not in candidates:
        candidates.append("Xcode")

    last_error = None
    for environment_name in candidates:
        try:
            return decode(_verifier_for(environment_name), signed_value)
        except AppleBillingError:
            raise
        except Exception as exc:
            last_error = exc
            continue
    log.info("Apple signed data verification failed: %s", last_error)
    raise AppleBillingError("We couldn't verify that purchase.")


def verify_signed_transaction(signed_transaction: str) -> AppleTransaction:
    signed_transaction = (signed_transaction or "").strip()
    if not signed_transaction:
        raise AppleBillingError("Missing Apple transaction.")

    decoded = _decode_with_fallback(
        lambda verifier, value: verifier.verify_and_decode_signed_transaction(value),
        signed_transaction,
    )
    original_id = str(getattr(decoded, "originalTransactionId", "") or "").strip()
    product_id = str(getattr(decoded, "productId", "") or "").strip()
    bundle_id = str(getattr(decoded, "bundleId", "") or "").strip()
    if not original_id or not product_id:
        raise AppleBillingError("We couldn't verify that purchase.")
    if bundle_id and bundle_id != apple_bundle_id():
        raise AppleBillingError("We couldn't verify that purchase.")
    if product_id != apple_product_id():
        raise AppleBillingError("That App Store product is not recognised.")

    offer_type = getattr(decoded, "offerType", None)
    raw_offer = getattr(offer_type, "value", offer_type)
    environment = getattr(decoded, "environment", None)
    environment_name = getattr(environment, "value", environment) or ""

    return AppleTransaction(
        original_transaction_id=original_id,
        product_id=product_id,
        bundle_id=bundle_id or apple_bundle_id(),
        expires_at=_ms_to_datetime(getattr(decoded, "expiresDate", None)),
        revocation_date=_ms_to_datetime(getattr(decoded, "revocationDate", None)),
        offer_type=int(raw_offer) if raw_offer not in (None, "") else None,
        environment=str(environment_name),
    )


def verify_signed_notification(signed_payload: str):
    signed_payload = (signed_payload or "").strip()
    if not signed_payload:
        raise AppleBillingError("Missing Apple notification.")
    return _decode_with_fallback(
        lambda verifier, value: verifier.verify_and_decode_notification(value),
        signed_payload,
    )


def _status_for_transaction(transaction: AppleTransaction, *, notification_type="") -> str:
    if transaction.revocation_date is not None:
        return "revoked"
    if transaction.store_status:
        return transaction.store_status
    if notification_type in INACTIVE_NOTIFICATIONS:
        return INACTIVE_NOTIFICATIONS[notification_type]
    if notification_type == "DID_FAIL_TO_RENEW":
        if transaction.grace_expires_at and transaction.grace_expires_at > timezone.now():
            return "grace"
        return "billing_retry"
    if transaction.expires_at and transaction.expires_at <= timezone.now():
        return "expired"
    if transaction.offer_type == 1:
        return "trialing"
    return "active"


def _user_for_original_transaction(original_transaction_id: str):
    original_transaction_id = (original_transaction_id or "").strip()
    if not original_transaction_id:
        return None
    return User.objects.select_for_update().filter(apple_original_transaction_id=original_transaction_id).first()


def apply_apple_transaction(user, transaction_info: AppleTransaction, *, notification_type=""):
    status = _status_for_transaction(transaction_info, notification_type=notification_type)
    was_active = bool(user.account_active)
    same = user.apple_original_transaction_id == transaction_info.original_transaction_id
    if same and not notification_type and not transaction_info.store_status:
        # Replaying the last purchase cannot undo a later refund or billing failure.
        if user.apple_expires_at and (not transaction_info.expires_at or
                                      transaction_info.expires_at <= user.apple_expires_at):
            if not transaction_info.revocation_date:
                refresh_account_active(user)
                return user
    if not same or transaction_info.auto_renew is not None:
        user.apple_auto_renew = transaction_info.auto_renew
    user.apple_grace_expires_at = transaction_info.grace_expires_at if status == "grace" else None
    user.apple_original_transaction_id = transaction_info.original_transaction_id
    user.apple_product_id = transaction_info.product_id
    user.apple_expires_at = transaction_info.expires_at
    user.apple_subscription_status = status
    user.save(
        update_fields=[
            "apple_original_transaction_id",
            "apple_product_id",
            "apple_auto_renew",
            "apple_grace_expires_at",
            "apple_expires_at",
            "apple_subscription_status",
        ]
    )
    refresh_account_active(user)
    user.refresh_from_db()
    if user.account_active and not was_active:
        send_welcome_email(email=user.email)
        schedule_check_in_email_for_user(user)
    return user


@transaction.atomic
def create_account_after_apple_payment(*, email: str, password: str, signed_transaction: str):
    """Create the Ramble account only after Apple has confirmed a valid subscription."""
    transaction_info = refresh_from_app_store(verify_signed_transaction(signed_transaction))
    status = _status_for_transaction(transaction_info)
    if (status not in {"active", "trialing"} or not transaction_info.expires_at
            or transaction_info.expires_at <= timezone.now()):
        raise AppleBillingError("That Apple subscription is no longer active.")

    existing_purchase = (
        User.objects.select_for_update()
        .filter(apple_original_transaction_id=transaction_info.original_transaction_id)
        .first()
    )
    if existing_purchase is not None:
        raise AppleBillingError(
            "This Apple subscription is already attached to another Ramble account."
        )
    if User.objects.select_for_update().filter(email__iexact=email).exists():
        raise AppleBillingError("An account with this email already exists.")

    user = User.objects.create_user(email=email, password=password, account_active=False)
    return apply_apple_transaction(user, transaction_info)


@transaction.atomic
def attach_transaction_to_user(user, signed_transaction: str):
    transaction_info = refresh_from_app_store(verify_signed_transaction(signed_transaction))
    existing = (
        User.objects.select_for_update()
        .filter(apple_original_transaction_id=transaction_info.original_transaction_id)
        .exclude(pk=user.pk)
        .first()
    )
    if existing is not None:
        raise AppleBillingError(
            "This Apple subscription is already attached to another Ramble account."
        )
    locked = User.objects.select_for_update().get(pk=user.pk)
    return apply_apple_transaction(locked, transaction_info)


@transaction.atomic
def handle_apple_notification(signed_payload: str) -> None:
    payload = verify_signed_notification(signed_payload)
    notification_uuid = str(getattr(payload, "notificationUUID", "") or "").strip()
    notification_type = str(
        getattr(getattr(payload, "notificationType", None), "value", None)
        or getattr(payload, "rawNotificationType", "")
        or getattr(payload, "notificationType", "")
        or ""
    ).strip()

    if notification_uuid and ProcessedAppleNotification.objects.filter(
        notification_uuid=notification_uuid
    ).exists():
        return

    if notification_type != "TEST":
        data = getattr(payload, "data", None)
        signed_transaction = getattr(data, "signedTransactionInfo", None) if data else None
        if signed_transaction:
            transaction_info = verify_signed_transaction(signed_transaction)
            _read_renewal(transaction_info, getattr(data, "signedRenewalInfo", None))
            if notification_type == "DID_CHANGE_RENEWAL_STATUS":
                subtype = getattr(payload, "subtype", None)
                subtype = getattr(subtype, "value", subtype) or getattr(payload, "rawSubtype", "")
                if subtype in {"AUTO_RENEW_ENABLED", "AUTO_RENEW_DISABLED"}:
                    transaction_info.auto_renew = subtype == "AUTO_RENEW_ENABLED"
            transaction_info = refresh_from_app_store(transaction_info)
            user = _user_for_original_transaction(transaction_info.original_transaction_id)
            if user is None:
                log.info(
                    "Apple notification with no matching user type=%s original=%s",
                    notification_type,
                    transaction_info.original_transaction_id,
                )
            elif notification_type == "DID_CHANGE_RENEWAL_STATUS" and not transaction_info.store_status:
                # Turning renewal off doesn't revoke a paid period or restore a refund.
                if transaction_info.auto_renew is not None:
                    user.apple_auto_renew = transaction_info.auto_renew
                    user.save(update_fields=["apple_auto_renew"])
                refresh_account_active(user)
            else:
                apply_apple_transaction(
                    user, transaction_info, notification_type=notification_type
                )
        else:
            log.info("Apple notification missing transaction type=%s", notification_type)

    if notification_uuid:
        ProcessedAppleNotification.objects.get_or_create(
            notification_uuid=notification_uuid,
            defaults={"notification_type": notification_type},
        )


def notification_payload_from_request(request) -> str:
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppleBillingError("Invalid payload") from exc
    return (body.get("signedPayload") or "").strip()
