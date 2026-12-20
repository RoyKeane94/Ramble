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
    if status == "grace":
        deadline = user.apple_grace_expires_at
    elif status in {"active", "trialing"}:
        deadline = user.apple_expires_at
    else:
        return False
    return deadline is not None and deadline > timezone.now()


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


def expire_apple_access():
    """Expire stale access even when the device stays offline and no webhook arrives."""
    from django.contrib.auth import get_user_model
    from django.db.models import Q

    now = timezone.now()
    valid = (Q(apple_subscription_status__in=["active", "trialing"], apple_expires_at__gt=now)
             | Q(apple_subscription_status="grace", apple_grace_expires_at__gt=now))
    return (get_user_model().objects.filter(account_active=True)
            .exclude(apple_original_transaction_id="")
            .exclude(subscription_status__in=STRIPE_ACTIVE_STATUSES)
            .exclude(valid).update(account_active=False))


def refresh_account_active(user, *, save=True) -> bool:
    active = entitled(user)
    if user.account_active != active:
        user.account_active = active
        if save:
            user.save(update_fields=["account_active"])
    return active
