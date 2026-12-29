"""Rows that only mention a deleted account do not go on naming it."""

from importlib import import_module
from unittest.mock import patch

import pytest
from allauth.account.models import EmailAddress
from allauth.usersessions.models import UserSession
from django.conf import settings
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.contrib.sites.models import Site
from rest_framework.test import APIClient

from users import account_deletion
from users.account_deletion import AccountDeletionBlocked, delete_account
from users.account_traces import (
    REMOVED,
    log_entries_naming_deleted_accounts,
    remove_deleted_addresses,
)

pytestmark = pytest.mark.django_db

User = get_user_model()
EMAIL = "ann@example.com"
PASSWORD = "correct horse battery"  # noqa: S105 - of an account that never exists


@pytest.fixture(autouse=True)
def no_stripe_or_apps(settings, monkeypatch):
    settings.STRIPE_SECRET_KEY = ""
    monkeypatch.setattr(account_deletion, "_load_entry_points", lambda _group: ())


@pytest.fixture(autouse=True)
def site(settings):
    settings.ALLOWED_HOSTS = ["testserver"]
    Site.objects.update_or_create(domain="testserver", defaults={"name": "Test"})


def account(email):
    user = User.objects.create_user(email=email, password=PASSWORD)
    EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
    return user


def sign_in(email):
    response = APIClient().post(
        "/_allauth/app/v1/auth/login",
        {"email": email, "password": PASSWORD},
        format="json",
    )
    assert response.status_code == 200, response.content


def emails_in_sessions():
    store = import_module(settings.SESSION_ENGINE).SessionStore
    return [
        str(store(key).load())
        for key in Session.objects.values_list("session_key", flat=True)
    ]


def logged(staff, target, name, *, change_message="", action=CHANGE):
    return LogEntry.objects.create(
        user=staff,
        content_type=ContentType.objects.get_for_model(target),
        object_id=str(target.pk),
        object_repr=name,
        action_flag=action,
        change_message=change_message,
    )


def test_a_deleted_accounts_sessions_go_and_other_peoples_stay():
    user = account(EMAIL)
    other = account("joann@example.com")
    for email in (EMAIL, EMAIL, other.email):
        sign_in(email)
    # What makes this necessary: the address is in the session itself.
    assert sum(f"'{EMAIL}'" in session for session in emails_in_sessions()) == 2

    delete_account(user)

    assert not any(f"'{EMAIL}'" in session for session in emails_in_sessions())
    assert UserSession.objects.get().user == other
    assert Session.objects.count() == 1


def test_the_admins_log_forgets_the_address_and_nothing_else():
    staff = account("staff@example.com")
    user = account(EMAIL)
    other = account("joann@example.com")
    entries = {
        "old address": logged(staff, user, "Ann@Example.com"),
        "token": logged(staff, other, f"Token for {EMAIL}", action=ADDITION),
        "message": logged(
            staff,
            other,
            other.email,
            change_message=f'[{{"added": {{"object": "{EMAIL}"}}}}]',
        ),
    }

    delete_account(user)

    for entry in entries.values():
        entry.refresh_from_db()
    assert entries["old address"].object_repr == REMOVED
    assert entries["token"].object_repr == f"Token for {REMOVED}"
    # joann is not ann.
    assert entries["message"].object_repr == other.email
    assert entries["message"].change_message == (
        f'[{{"added": {{"object": "{REMOVED}"}}}}]'
    )
    assert entries["message"].user == staff


def test_an_account_that_stays_keeps_its_sessions_and_its_name_in_the_log():
    staff = account("staff@example.com")
    user = account(EMAIL)
    sign_in(EMAIL)
    entry = logged(staff, user, EMAIL)

    with (
        patch.object(
            account_deletion.connection,
            "check_constraints",
            side_effect=account_deletion.IntegrityError,
        ),
        pytest.raises(AccountDeletionBlocked),
    ):
        delete_account(user)

    entry.refresh_from_db()
    assert entry.object_repr == EMAIL
    assert any(EMAIL in session for session in emails_in_sessions())


def test_entries_about_accounts_deleted_earlier_are_found_and_only_those():
    staff = account("staff@example.com")
    gone = account("gone@example.com")
    alive = account(EMAIL)
    about_gone = logged(staff, gone, gone.email)
    logged(staff, alive, alive.email)
    removed_token = logged(staff, gone, f"Token for {EMAIL}")
    gone.delete()

    found = log_entries_naming_deleted_accounts()

    # The token is gone too, but the account it names is still there.
    assert [entry.pk for entry in found] == [about_gone.pk]
    remove_deleted_addresses(found[0])
    about_gone.refresh_from_db()
    removed_token.refresh_from_db()
    assert about_gone.object_repr == REMOVED
    assert removed_token.object_repr == f"Token for {EMAIL}"
    assert log_entries_naming_deleted_accounts() == []
