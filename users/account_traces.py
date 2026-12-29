"""What names a deleted account in rows that do not belong to it.

Rows that point at the user go with the user row. Two kinds only mention them:
a session holds the email address its sign-in was made with, in a column
nothing can point from, and the admin's log keeps the name of every object a
member of staff changed, which for a user is the email address.
"""

import re
from importlib import import_module

from allauth.usersessions.models import UserSession
from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q

REMOVED = "(deleted account)"
_EMAIL_ADDRESS = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


def forget_account_traces(user) -> None:
    """End the account's sessions and take its email address out of the admin's
    log. Runs with the deletion of the rows, and is undone with it."""
    _end_sessions(user)
    entries = LogEntry.objects.filter(
        Q(content_type=ContentType.objects.get_for_model(user), object_id=str(user.pk))
        | Q(object_repr__icontains=user.email)
        | Q(change_message__icontains=user.email)
    )
    for entry in entries:
        _remove_addresses(entry, {user.email.lower()})


def log_entries_naming_deleted_accounts() -> list[LogEntry]:
    """Entries about an object that is gone, named after an address no account
    has any more. For accounts deleted before ``forget_account_traces``."""
    named = [
        entry
        for entry in LogEntry.objects.filter(object_repr__contains="@").select_related(
            "content_type"
        )
        if _EMAIL_ADDRESS.search(entry.object_repr) and not _object_exists(entry)
    ]
    return [entry for entry in named if _addresses_without_account(entry)]


def remove_deleted_addresses(entry: LogEntry) -> None:
    _remove_addresses(entry, _addresses_without_account(entry))


def _end_sessions(user) -> None:
    store = import_module(settings.SESSION_ENGINE).SessionStore()
    for key in UserSession.objects.filter(user=user).values_list(
        "session_key", flat=True
    ):
        store.delete(key)


def _object_exists(entry: LogEntry) -> bool:
    model = entry.content_type.model_class() if entry.content_type else None
    if model is None or not entry.object_id:
        return False
    return model._base_manager.filter(pk=entry.object_id).exists()  # noqa: SLF001


def _addresses_without_account(entry: LogEntry) -> set[str]:
    addresses = {
        address.lower()
        for text in (entry.object_repr, entry.change_message)
        for address in _EMAIL_ADDRESS.findall(text)
    }
    accounts = get_user_model().objects
    return {
        address
        for address in addresses
        if not accounts.filter(email__iexact=address).exists()
    }


def _remove_addresses(entry: LogEntry, addresses: set[str]) -> None:
    """Whole addresses only: ann@example.com is not in joann@example.com."""

    def replace(match: re.Match) -> str:
        return REMOVED if match[0].lower() in addresses else match[0]

    entry.object_repr = _EMAIL_ADDRESS.sub(replace, entry.object_repr)[:200]
    entry.change_message = _EMAIL_ADDRESS.sub(replace, entry.change_message)
    entry.save(update_fields=["object_repr", "change_message"])
