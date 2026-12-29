"""What names a deleted account in rows that do not belong to it.

Rows that point at the user go with the user row. Two kinds only mention them:
a session holds the email address or the number at Google its sign-in was made
with, in a column nothing can point from, and the admin's log keeps the name of every object a
member of staff changed, which for a user is the email address.
"""

import re
from importlib import import_module
from typing import TYPE_CHECKING

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q

if TYPE_CHECKING:
    from collections.abc import Iterator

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
    """Delete every session that is the account's or names it.

    Its own are not all there is: a sign-in that was begun and never finished is
    nobody's, and holds the address or the number at Google it was begun with. So
    each session still valid is read, once the expired ones are gone.
    """
    emails = {user.email.lower()} | {
        email.lower()
        for email in EmailAddress.objects.filter(user=user).values_list(
            "email", flat=True
        )
    }
    uids = set(SocialAccount.objects.filter(user=user).values_list("uid", flat=True))
    session_model = import_module(
        settings.SESSION_ENGINE
    ).SessionStore.get_model_class()
    named = []
    for session in session_model.objects.iterator():
        data = session.get_decoded()
        # Taken out: another account's number may be equal to this one's at GitHub.
        if data.pop(SESSION_KEY, None) == str(user.pk) or any(
            text in uids or _names(text, emails) for text in _texts(data)
        ):
            named.append(session.pk)
    session_model.objects.filter(pk__in=named).delete()


def _texts(value) -> Iterator[str]:
    """Every text in a session, however deep."""
    if isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item)
    elif isinstance(value, str):
        yield value


def _names(text: str, emails: set[str]) -> bool:
    return "@" in text and any(
        address.lower() in emails for address in _EMAIL_ADDRESS.findall(text)
    )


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
