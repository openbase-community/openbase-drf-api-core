"""A JWT access token that outlives its user is refused, never a 500.

allauth's stock ``JWTTokenAuthentication`` hands DRF a lazy user that raises
``DoesNotExist`` on first access, so a still-unexpired token of a deleted
account turned into an HTTP 500 (and a Sentry event) instead of being refused
like any other bad token.

The default authentication classes list ``SessionAuthentication`` first, which
sends no ``WWW-Authenticate`` challenge, so DRF answers every failed
authentication on these endpoints, a malformed token included, with 403 rather
than 401. Views whose first class is the JWT one answer 401.
"""

import pytest
from allauth.headless.tokens.strategies.jwt import internal
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    HASH_SESSION_KEY,
    SESSION_KEY,
    get_user_model,
)
from django.contrib.sessions.backends.db import SessionStore
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.test import APIClient

from config.authentication import JWTTokenAuthentication, active_access_token_user

pytestmark = pytest.mark.django_db

PROFILE_URL = "/api/users/me/"
DELETE_URL = "/api/users/me/delete/"


@pytest.fixture
def user():
    return get_user_model().objects.create_user(
        email="deleted-user-401@example.com",
        password="irrelevant-1234",  # noqa: S106
    )


@pytest.fixture
def access_token(user):
    store = SessionStore()
    store[SESSION_KEY] = str(user.pk)
    store[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    store[HASH_SESSION_KEY] = user.get_session_auth_hash()
    store.save()
    return internal.create_access_token(user, store, {})


def bearer_client(token: str) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


def test_valid_token_authenticates_a_loaded_user(user, access_token):
    authenticated_user, payload = JWTTokenAuthentication().authenticate_credentials(
        access_token
    )

    assert type(authenticated_user) is get_user_model()
    assert authenticated_user.pk == user.pk
    assert payload["sub"] == str(user.pk)


def test_deleted_user_token_is_refused_after_account_deletion(access_token):
    client = bearer_client(access_token)

    deleted = client.post(DELETE_URL, {"confirm": "yes"}, format="json")
    assert deleted.status_code == 200

    response = client.get(PROFILE_URL)

    assert response.status_code == 403
    assert response.json() == {"detail": "User inactive or deleted."}


def test_inactive_user_token_is_refused(user, access_token):
    user.is_active = False
    user.save(update_fields=["is_active"])

    response = bearer_client(access_token).get(PROFILE_URL)

    assert response.status_code == 403
    assert response.json() == {"detail": "User inactive or deleted."}


def test_invalid_token_response_is_unchanged():
    response = bearer_client("not-a-jwt").get(PROFILE_URL)

    assert response.status_code == 403
    assert response.json() == {"detail": "Invalid token."}


def test_deleted_user_raises_authentication_failed(user, access_token):
    user.delete()

    with pytest.raises(AuthenticationFailed):
        JWTTokenAuthentication().authenticate_credentials(access_token)


def test_active_access_token_user_skips_deleted_and_inactive_users(user):
    payload = {"sub": str(user.pk)}
    assert active_access_token_user(payload) == user

    user.is_active = False
    user.save(update_fields=["is_active"])
    assert active_access_token_user(payload) is None

    user.delete()
    assert active_access_token_user(payload) is None
