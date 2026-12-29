"""An app can say what would be lost with an account. Nothing goes before the
owner, or a member of staff who is on record for it, has accepted that."""

import json
from importlib.metadata import EntryPoint, EntryPoints
from io import StringIO
from unittest.mock import patch

import pytest
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from rest_framework.test import APIClient

from users import account_deletion
from users.account_deletion import (
    OBJECTIONS_ENTRY_POINT_GROUP,
    AccountDeletionBlocked,
    AccountDeletionObjected,
    delete_account,
)

pytestmark = pytest.mark.django_db

# Kept before the tests put their own in its place.
load_named_entry_points = account_deletion._load_named_entry_points  # noqa: SLF001

User = get_user_model()
DELETE_URL = "/api/users/me/delete/"
EMAIL = "leaving@example.com"
STAFF = "staff@example.com"
MONEY = "You have $3.20 left at Cards. It is lost with the account."
CONFIRMED = ("--confirm", EMAIL)


@pytest.fixture
def user():
    return User.objects.create_user(email=EMAIL)


@pytest.fixture
def staff():
    return User.objects.create_user(email=STAFF, is_staff=True)


@pytest.fixture(autouse=True)
def apps(settings, monkeypatch):
    """The apps on the server: one with money in it, one with nothing to say."""
    settings.STRIPE_SECRET_KEY = ""
    registered = {"cards": lambda _user: [MONEY], "notes": lambda _user: []}

    def named(group):
        assert group == OBJECTIONS_ENTRY_POINT_GROUP
        return tuple(registered.items())

    monkeypatch.setattr(account_deletion, "_load_entry_points", lambda _group: ())
    monkeypatch.setattr(account_deletion, "_load_named_entry_points", named)
    return registered


def an_apps_answer(_user) -> list[str]:
    return [MONEY]


def test_an_apps_registration_is_found_by_its_name():
    registered = EntryPoints(
        [
            EntryPoint("cards", f"{__name__}:an_apps_answer", group)
            for group in (OBJECTIONS_ENTRY_POINT_GROUP, "somebody.elses")
        ]
    )
    with patch.object(
        account_deletion.importlib.metadata, "entry_points", return_value=registered
    ):
        found = load_named_entry_points.__wrapped__(OBJECTIONS_ENTRY_POINT_GROUP)

    assert found == (("cards", an_apps_answer),)


def ask_as(user, **payload):
    client = APIClient()
    client.force_authenticate(user=user)
    return client.post(DELETE_URL, {"confirm": "yes", **payload}, format="json")


def run(*args) -> dict:
    out = StringIO()
    call_command("delete_account", EMAIL, *args, stdout=out)
    return json.loads(out.getvalue())


def is_there(user) -> bool:
    return User.objects.filter(pk=user.pk).exists()


def test_the_owner_reads_the_objection_and_can_accept_it(user):
    refused = ask_as(user)

    assert refused.status_code == 409
    assert refused.json() == {"detail": MONEY, "objections": [MONEY]}
    assert is_there(user)

    accepted = ask_as(user, accept_objections=refused.json()["objections"])
    assert accepted.status_code == 200
    assert not is_there(user)


def test_what_was_accepted_is_not_a_yes_to_more(user, apps):
    agreed_to = ask_as(user).json()["objections"]
    more = "You have $50.00 left at Cards. It is lost with the account."
    apps["cards"] = lambda _user: [more]

    refused = ask_as(user, accept_objections=agreed_to)

    assert refused.status_code == 409
    assert refused.json()["objections"] == [more]
    assert is_there(user)


@pytest.mark.parametrize("accepted", ["all", MONEY, {"cards": True}])
def test_only_a_list_accepts(user, accepted):
    assert ask_as(user, accept_objections=accepted).status_code == 400
    assert is_there(user)


def test_nothing_is_removed_before_the_apps_were_asked(user, monkeypatch):
    with (
        patch.object(account_deletion, "run_account_deletion_hooks") as hooks,
        pytest.raises(AccountDeletionObjected),
    ):
        delete_account(user)

    hooks.assert_not_called()


def test_an_app_that_cannot_answer_stops_the_deletion(user, apps):
    def broken(_user):
        msg = "the wallet cannot be read"
        raise RuntimeError(msg)

    apps["notes"] = broken

    with pytest.raises(RuntimeError, match="the wallet cannot be read"):
        delete_account(user, accepted=[MONEY])
    assert is_there(user)


def test_accepting_objections_does_not_lift_a_blocker(user, monkeypatch):
    monkeypatch.setattr(
        account_deletion,
        "account_deletion_blockers",
        lambda _user: ["Delete your apps first."],
    )
    with pytest.raises(AccountDeletionBlocked, match="Delete your apps first"):
        delete_account(user, accepted=[MONEY])
    assert is_there(user)


def test_the_command_prints_every_apps_answer(user):
    report = run()

    assert report["objections"] == {"cards": [MONEY], "notes": []}
    assert report["deleted"] is False
    assert is_there(user)


def test_the_command_stops_on_an_objection(user, staff):
    with pytest.raises(CommandError) as stopped:
        run(*CONFIRMED)

    assert f"cards: {MONEY}" in str(stopped.value)
    assert "No changes were made" in str(stopped.value)
    assert is_there(user)


@pytest.mark.parametrize("by", [(), ("--by", "nobody@example.com"), ("--by", EMAIL)])
def test_the_command_overrides_only_for_a_member_of_staff(user, staff, by):
    with pytest.raises(CommandError, match="has to name a member of staff"):
        run(*CONFIRMED, "--despite-objections", *by)

    assert is_there(user)
    assert not LogEntry.objects.exists()


def test_who_overrode_what_is_on_record_after_the_account_is_gone(user, staff):
    user_id = user.pk
    result = run(*CONFIRMED, "--despite-objections", "--by", STAFF)

    assert result["deleted"] is True
    assert result["objections"]["cards"] == [MONEY]
    assert not is_there(user)
    entry = LogEntry.objects.get()
    assert entry.user == staff
    assert entry.object_repr == f"Account {user_id}"
    assert entry.change_message == f"Deletion ordered despite: cards: {MONEY}"
    assert EMAIL not in entry.object_repr + entry.change_message


def test_without_objections_nothing_changes(user, apps):
    del apps["cards"]

    assert run(*CONFIRMED)["deleted"] is True
    assert not is_there(user)
    assert not LogEntry.objects.exists()
