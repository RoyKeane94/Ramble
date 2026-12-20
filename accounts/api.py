from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.password_validation import validate_password
from django.db import IntegrityError
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from notes.usage import usage_for_user
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework import status

from . import apple_billing
from .apple_billing import (
    AppleBillingError,
    attach_transaction_to_user,
    create_account_after_apple_payment,
)
from .lockout import LOCKOUT_MESSAGE

User = get_user_model()


def _token_payload(user):
    token, _ = Token.objects.get_or_create(user=user)
    payload = {"token": token.key, "email": user.email}
    payload.update(usage_for_user(user))
    return payload


@api_view(["POST"])
@permission_classes([AllowAny])
def login(request):
    email = (request.data.get("email") or "").strip()
    password = request.data.get("password") or ""
    # Use the Django request so django-axes can flag lockouts for middleware/handlers.
    django_request = getattr(request, "_request", request)
    user = authenticate(django_request, username=email, password=password)
    if getattr(django_request, "axes_locked_out", False):
        return Response({"detail": LOCKOUT_MESSAGE}, status=status.HTTP_429_TOO_MANY_REQUESTS)
    if user is None:
        return Response({"detail": "Invalid email or password."}, status=status.HTTP_400_BAD_REQUEST)
    return Response(_token_payload(user))


def _validated_signup_credentials(request, *, registration=False):
    email = (request.data.get("email") or "").strip()
    password = request.data.get("password") or ""
    if not email or not password:
        return None, None, Response(
            {"detail": "Email and password are required."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    try:
        validate_email(email)
    except ValidationError:
        return None, None, Response(
            {"detail": "Enter a valid email address."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    email = User.objects.normalize_email(email)
    if not registration and User.objects.filter(email__iexact=email).exists():
        return None, None, Response(
            {"detail": "An account with this email already exists."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    try:
        validate_password(password)
    except ValidationError as exc:
        return None, None, Response(
            {"detail": " ".join(exc.messages)},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return email, password, None


@api_view(["POST"])
@permission_classes([AllowAny])
def signup_check(request):
    """Validate iPhone signup details without creating an account."""
    email, _password, error = _validated_signup_credentials(request)
    if error is not None:
        return error
    return Response({"email": email, "available": True})


@api_view(["POST"])
@permission_classes([AllowAny])
def register(request):
    """Create a Ramble account after Apple confirms a trial or paid subscription."""
    email, password, error = _validated_signup_credentials(request, registration=True)
    if error is not None:
        return error
    signed_transaction = (request.data.get("signed_transaction") or "").strip()
    if not signed_transaction:
        return Response(
            {"detail": "Start the free trial to create your account."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    try:
        existing = User.objects.filter(email__iexact=email).first()
        if existing:
            info = apple_billing.verify_signed_transaction(signed_transaction)
            if existing.apple_original_transaction_id == info.original_transaction_id:
                user = authenticate(request._request, username=existing.email, password=password)
                if user and user.pk == existing.pk:
                    return Response(_token_payload(user))
            raise AppleBillingError("This account already exists. Please sign in.")
        user = create_account_after_apple_payment(
            email=email,
            password=password,
            signed_transaction=signed_transaction,
        )
    except IntegrityError:
        return Response({"detail": "Account or subscription already registered. Please sign in."},
                        status=status.HTTP_409_CONFLICT)
    except AppleBillingError as exc:
        return Response({"detail": str(exc)}, status=exc.status)
    return Response(_token_payload(user), status=status.HTTP_201_CREATED)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def verify_apple(request):
    signed_transaction = (request.data.get("signed_transaction") or "").strip()
    try:
        user = attach_transaction_to_user(request.user, signed_transaction)
    except IntegrityError:
        return Response({"detail": "Account or subscription already registered. Please sign in."},
                        status=status.HTTP_409_CONFLICT)
    except AppleBillingError as exc:
        return Response({"detail": str(exc)}, status=exc.status)
    payload = {"email": user.email}
    payload.update(usage_for_user(user))
    return Response(payload)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def logout(request):
    Token.objects.filter(user=request.user).delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def me(request):
    payload = {"email": request.user.email}
    payload.update(usage_for_user(request.user))
    return Response(payload)


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def delete_account(request):
    user = request.user
    Token.objects.filter(user=user).delete()
    user.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)
