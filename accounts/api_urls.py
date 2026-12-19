from django.urls import path

from . import api

urlpatterns = [
    path("login/", api.login),
    path("signup-check/", api.signup_check),
    path("register/", api.register),
    path("logout/", api.logout),
    path("me/", api.me),
    path("account/", api.delete_account),
]
