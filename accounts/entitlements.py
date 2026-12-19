from django.utils import timezone

STRIPE_ACTIVE_STATUSES = {"active", "trialing", "past_due"}
APPLE_INACTIVE_STATUSES = {"revoked", "refunded", "expired"}


def stripe_entitled(user) -> bool:
    status = (getattr(user, "subscription_status", "") or "").strip()
    return status in STRIPE_ACTIVE_STATUSES


def apple_entitled(user) -> bool:
    original_id = (getattr(user, "apple_original_transaction_id", "") or "").strip()
    if not original_id:
        return False
    status = (getattr(user, "apple_subscription_status", "") or "").strip()
    if status in APPLE_INACTIVE_STATUSES:
        return False
    if status in {"grace", "billing_retry"}:
        return True
    expires_at = getattr(user, "apple_expires_at", None)
    if expires_at is None:
        return status in {"active", "trialing"}
    return expires_at > timezone.now()


def has_billing_record(user) -> bool:
    return bool(
        (getattr(user, "stripe_customer_id", "") or "").strip()
        or (getattr(user, "stripe_subscription_id", "") or "").strip()
        or (getattr(user, "subscription_status", "") or "").strip()
        or (getattr(user, "apple_original_transaction_id", "") or "").strip()
    )


def entitled(user) -> bool:
    if stripe_entitled(user) or apple_entitled(user):
        return True
    # Accounts created before billing existed stay usable until a billing record appears.
    return bool(getattr(user, "account_active", False)) and not has_billing_record(user)


def refresh_account_active(user, *, save=True) -> bool:
    active = entitled(user)
    if user.account_active != active:
        user.account_active = active
        if save:
            user.save(update_fields=["account_active"])
    return active
