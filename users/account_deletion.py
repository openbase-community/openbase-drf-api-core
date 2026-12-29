"""The one way an account is deleted.

Every path that removes a user goes through ``delete_account``: the
``users/me/delete/`` endpoint, the operator ``delete_account`` command (for
requests made by email) and field-test teardown. What the account holds outside
the database goes first, so a failure part-way leaves an account that can
simply be deleted again.

The Stripe customer is the exception, because deleting it ends the plan at once
and cannot be undone. The rows are deleted and the database confirms that they
can go, then the customer is deleted, and only then are the rows committed. So
an account that stays keeps its plan, whichever of the two fails.

The user is deleted through the ORM, so an app's ``pre_delete`` and
``post_delete`` receivers run. They run inside that transaction and before
Stripe is asked, which may still undo it: what a receiver does outside the
database belongs in ``transaction.on_commit``.

api-core must stay reusable across projects, so it cannot import consuming
apps to remove their resources. App packages contribute through three
entry-point groups:

    [project.entry-points."api_core.account_deletion_blockers"]
    my_app = "my_package.account_deletion:account_deletion_blockers"

    [project.entry-points."api_core.account_deletion_objections"]
    my_app = "my_package.account_deletion:account_deletion_objections"

    [project.entry-points."api_core.account_deletion_hooks"]
    my_app = "my_package.account_deletion:on_account_deletion"

A blocker receives the user and returns the reasons, written for the user, why
the account cannot be deleted yet (an empty list when there are none). It
changes nothing. Every blocker runs before anything is removed.

An objection is for what a person may decide to lose, such as prepaid money. It
has the form of a blocker: whole sentences for the user, with no address or name
in them ("You have $3.20 left at My App. It is lost with the account."). The
deletion stops until each sentence has been accepted, word for word, by the
owner or by staff: if the amount has changed since, it stops again. An app that
cannot answer raises, which stops the deletion as well.

A hook receives the user, removes what the app holds for them outside the
database (servers, network identities, third-party records) and returns a
mapping of counter names to counts, used for logging only. Hooks must be
idempotent: a failure propagates, nothing after it runs, the user row is still
there, and the next attempt runs every hook again.
"""

import functools
import importlib.metadata
from typing import TYPE_CHECKING

import stripe
import structlog
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError, RestrictedError
from rest_framework import status
from rest_framework.exceptions import APIException

from payment.models import Account
from users.account_traces import forget_account_traces
from users.expired_sessions import delete_expired_sessions
from users.models import stripe_is_configured

if TYPE_CHECKING:
    from collections.abc import Collection

logger = structlog.get_logger(__name__)

BLOCKERS_ENTRY_POINT_GROUP = "api_core.account_deletion_blockers"
OBJECTIONS_ENTRY_POINT_GROUP = "api_core.account_deletion_objections"
HOOKS_ENTRY_POINT_GROUP = "api_core.account_deletion_hooks"


class AccountDeletionBlocked(APIException):
    """The account holds something its owner has to remove first."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = "This account cannot be deleted yet."
    default_code = "account_deletion_blocked"


class AccountDeletionObjected(AccountDeletionBlocked):
    """An app names something that would be lost. The answer has the sentences
    as text and as a list, to be sent back once the owner has agreed."""

    default_code = "account_deletion_objected"

    def __init__(self, objections: list[str]):
        super().__init__(
            detail={"detail": " ".join(objections), "objections": objections}
        )


class AccountDeletionUnavailable(APIException):
    """Billing could not be closed, so the account was kept."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = (
        "Your account was not deleted, because its billing could not be closed just "
        "now. Your plan is unchanged. Please try again in a few minutes."
    )
    default_code = "account_deletion_unavailable"


_ROWS_STAY = (
    "Your account was not deleted, because something in it has to be removed first, "
    "for example an app that is still deployed. Your plan is unchanged."
)


@functools.cache
def _load_entry_points(group: str) -> tuple:
    return tuple(
        entry_point.load()
        for entry_point in importlib.metadata.entry_points().select(group=group)
    )


def account_deletion_blockers(user) -> list[str]:
    reasons: list[str] = []
    for blocker in _load_entry_points(BLOCKERS_ENTRY_POINT_GROUP):
        reasons.extend(blocker(user))
    return reasons


@functools.cache
def _load_named_entry_points(group: str) -> tuple:
    return tuple(
        (entry_point.name, entry_point.load())
        for entry_point in importlib.metadata.entry_points().select(group=group)
    )


def account_deletion_objections(user) -> dict[str, list[str]]:
    """What each app that was asked says would be lost, by the app's name. An
    app with nothing to say is in it with an empty list."""
    answers: dict[str, list[str]] = {}
    for app, objections in _load_named_entry_points(OBJECTIONS_ENTRY_POINT_GROUP):
        answers.setdefault(app, []).extend(objections(user))
    return answers


def run_account_deletion_hooks(user) -> dict[str, int]:
    result: dict[str, int] = {}
    for hook in _load_entry_points(HOOKS_ENTRY_POINT_GROUP):
        result.update(hook(user))
    return result


def _delete_stripe_customer(customer_id: str) -> int:
    """Delete a Stripe customer; returns how many were deleted.

    That cancels its subscriptions immediately and removes its saved cards.
    Stripe keeps its own record of past payments.
    """
    if not customer_id or not stripe_is_configured():
        return 0
    try:
        stripe.Customer.delete(customer_id)
    except stripe.error.InvalidRequestError as exc:
        # Already gone at Stripe (an earlier attempt got this far): done.
        if exc.code != "resource_missing":
            raise
    return 1


def _delete_rows(user_id: int) -> None:
    """Delete the account's rows and have the database check everything that
    refers to them now: some references are otherwise checked only at commit."""
    user = get_user_model().objects.get(pk=user_id)
    forget_account_traces(user)
    user.delete()
    connection.check_constraints()


def delete_account(user, *, accepted: Collection[str] = ()) -> dict[str, int]:
    """Delete ``user`` and everything the account holds; returns what was
    removed outside the database (for logging and operator output).
    ``accepted`` are the objections somebody has agreed to."""
    reasons = account_deletion_blockers(user)
    if reasons:
        raise AccountDeletionBlocked(detail=" ".join(reasons))
    objections = [
        objection
        for answer in account_deletion_objections(user).values()
        for objection in answer
    ]
    if any(objection not in accepted for objection in objections):
        raise AccountDeletionObjected(objections)
    result = run_account_deletion_hooks(user)
    # Which account an expired session was of is no longer on record once that
    # account has signed in again, so they all go.
    delete_expired_sessions()
    user_id = user.pk
    try:
        with transaction.atomic():
            account = Account.objects.filter(user_owner=user).first()
            customer_id = account.customer_id if account else ""
            _delete_rows(user_id)
            result["stripe_customers_deleted"] = _delete_stripe_customer(customer_id)
    except (ProtectedError, RestrictedError, IntegrityError) as exc:
        logger.exception("account_deletion_rows_stay", user_id=user_id)
        raise AccountDeletionBlocked(detail=_ROWS_STAY) from exc
    except stripe.error.StripeError as exc:
        logger.exception("account_deletion_stripe_failed", user_id=user_id)
        raise AccountDeletionUnavailable from exc
    logger.info("account_deleted", user_id=user_id, **result)
    return result
