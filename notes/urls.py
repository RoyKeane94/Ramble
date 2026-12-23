from django.urls import path

from core.views import (
    blog_create,
    blog_delete,
    blog_edit,
    blog_list,
    celebrants_delete,
    celebrants_detail,
    celebrants_edit,
    celebrants_list,
    root_slug,
    section_create,
    section_delete,
    section_delete_post,
    section_detail,
    section_edit,
    section_edit_post,
    section_manage_list,
    support,
)

from . import views

app_name = "notes"

urlpatterns = [
    path("", views.home, name="home"),
    path("estate-agents/", views.estate_agents, name="estate_agents"),
    path("privacy/", views.privacy, name="privacy"),
    path("terms/", views.terms, name="terms"),
    path("support/", support, name="support"),
    path("blog/", blog_list, name="blog"),
    path("blog/new/", blog_create, name="blog_create"),
    path("blog/sections/", section_manage_list, name="section_manage"),
    path("blog/sections/new/", section_create, name="section_create"),
    path(
        "blog/sections/<slug:section_slug>/edit/",
        section_edit,
        name="section_edit",
    ),
    path(
        "blog/sections/<slug:section_slug>/delete/",
        section_delete,
        name="section_delete",
    ),
    # Explicit celebrants routes keep reverse("notes:celebrants*") working.
    path("celebrants/", celebrants_list, name="celebrants"),
    path(
        "celebrants/<slug:slug>/edit/",
        celebrants_edit,
        name="celebrants_edit",
    ),
    path(
        "celebrants/<slug:slug>/delete/",
        celebrants_delete,
        name="celebrants_delete",
    ),
    path(
        "celebrants/<slug:slug>/",
        celebrants_detail,
        name="celebrants_detail",
    ),
    path("roll/", views.note_list, name="list"),
    path("library/", views.note_library, name="library"),
    path("albums/", views.album_list, name="albums"),
    path("albums/new/", views.album_create, name="album_create"),
    path("albums/<uuid:pk>/delete/", views.album_delete, name="album_delete"),
    path("notes/<uuid:pk>/", views.note_detail, name="detail"),
    path("notes/<uuid:pk>/delete/", views.note_delete, name="delete"),
    path("notes/<uuid:pk>/star/", views.note_star, name="star"),
    path("notes/<uuid:pk>/edit/", views.note_edit, name="edit"),
    path("notes/<uuid:pk>/albums/", views.note_albums, name="albums_for_note"),
    # Main-blog /<slug>/edit|delete must win over /<section>/<slug>/, otherwise
    # /hello-ramble/edit/ is parsed as section=hello-ramble, slug=edit.
    path("<slug:slug>/edit/", blog_edit, name="blog_edit"),
    path("<slug:slug>/delete/", blog_delete, name="blog_delete"),
    # Section posts: /<section>/<slug>/ and /<section>/<slug>/edit|delete/.
    path(
        "<slug:section_slug>/<slug:slug>/edit/",
        section_edit_post,
        name="section_edit_post",
    ),
    path(
        "<slug:section_slug>/<slug:slug>/delete/",
        section_delete_post,
        name="section_delete_post",
    ),
    path(
        "<slug:section_slug>/<slug:slug>/",
        section_detail,
        name="section_detail",
    ),
    # Main blog posts at /<slug>/; also resolves indexes for dynamic sections.
    path("<slug:slug>/", root_slug, name="blog_detail"),
]
