"""Canonical absolute URLs for the public site (no host/scheme redirects)."""

from __future__ import annotations

from django.conf import settings


def public_base_url(request=None) -> str:
    base = getattr(settings, "PUBLIC_BASE_URL", "").strip().rstrip("/")
    if base:
        return base
    if request is not None:
        return request.build_absolute_uri("/").rstrip("/")
    return "https://yourramble.com"


def public_absolute_url(path: str, request=None) -> str:
    """Join path onto PUBLIC_BASE_URL so links land on the final https host."""
    base = public_base_url(request)
    if not path:
        return base + "/"
    if path.startswith(("http://", "https://", "mailto:")):
        return path
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{base}{path}"
