from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .api import (
    AlbumViewSet,
    NoteViewSet,
    develop_take,
    transcription_config,
    transcription_mai,
    transcription_mai_combine,
    transcription_mai_section,
    transcription_mai_session,
    transcription_stream_token,
)

router = DefaultRouter()
router.register("notes", NoteViewSet, basename="api-notes")
router.register("albums", AlbumViewSet, basename="api-albums")

urlpatterns = [
    path("transcription/config/", transcription_config, name="api-transcription-config"),
    path(
        "transcription/stream-token/",
        transcription_stream_token,
        name="api-transcription-stream-token",
    ),
    path("transcription/mai/", transcription_mai, name="api-transcription-mai"),
    path("transcription/mai/section/", transcription_mai_section, name="api-transcription-mai-section"),
    path(
        "transcription/mai/session/<uuid:recording_id>/",
        transcription_mai_session,
        name="api-transcription-mai-session",
    ),
    path("transcription/mai/combine/", transcription_mai_combine, name="api-transcription-mai-combine"),
    path("notes/develop/", develop_take, name="api-notes-develop"),
    path("", include(router.urls)),
]
