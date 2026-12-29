"""Deleting the sessions nobody can use any more.

Django leaves them in the database for good, and each holds the email address of
its sign-in."""

from importlib import import_module

from django.conf import settings
from django.utils import timezone

# Few enough that no one statement holds the database up, however many sessions
# have piled up.
PORTION = 500


def delete_expired_sessions() -> int:
    engine = import_module(settings.SESSION_ENGINE)
    expired = engine.SessionStore.get_model_class().objects.filter(
        expire_date__lt=timezone.now()
    )
    deleted = 0
    while keys := list(expired.values_list("pk", flat=True)[:PORTION]):
        # Asked again: a session can be prolonged in the meantime.
        deleted += expired.filter(pk__in=keys).delete()[0]
    return deleted
