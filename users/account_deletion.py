"""The one way an account is deleted.

Every path that removes a user goes through ``delete_account``: the
``users/me/delete/`` endpoint, the operator ``delete_account`` command (for
requests made by email) and field-test teardown. Deleting the database rows is
the last step, not the only one: what the account holds outside the database
goes first, so a failure part-way leaves an account that can simply be deleted
again.

api-core must stay reusable across projects, so it cannot import consuming
apps to remove their resources. App packages contribute through two
entry-point groups:

    [project.entry-points."api_core.account_deletion_blockers"]
    my_app = "my_package.account_deletion:account_deletion_blockers"

    [project.entry-points."api_core.account_deletion_hooks"]
    my_app = "my_package.account_deletion:on_account_deletion"

A blocker receives the user and returns the reasons, written for the user, why
the account cannot be deleted yet (an empty list when there are none). It
changes nothing. Every blocker runs before anything is removed.

A hook receives the user, removes what the app holds for them outside the
database (servers, network identities, third-party records) and returns a
mapping of counter names to counts, used for logging only. Hooks must be
idempotent: a failure propagates, nothing after it runs, the user row is still
there, and the next attempt runs every hook again.
"""

import functools
import importlib.metadata

import stripe
import structlog
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException

from payment.models import Account, Subscription
from users.models import stripe_is_configured

logger = structlog.get_logger(__name__)

BLOCKERS_ENTRY_POINT_GROUP = "api_core.account_deletion_blockers"
HOOKS_ENTRY_POINT_GROUP = "api_core.account_deletion_hooks"


class AccountDeletionBlocked(APIException):
    """The account holds something its owner has to remove first."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = "This account cannot be deleted yet."
    default_code = "account_deletion_blocked"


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


def run_account_deletion_hooks(user) -> dict[str, int]:
    result: dict[str, int] = {}
    for hook in _load_entry_points(HOOKS_ENTRY_POINT_GROUP):
        result.update(hook(user))
    return result


def close_stripe_customer(user) -> int:
    """Delete the user's Stripe customer; returns how many were deleted.

    Deleting a customer at Stripe cancels its subscriptions immediately and
    removes its saved cards. Stripe keeps its own record of past payments.
    The local rows are brought in line straight away, so an account whose
    deletion fails after this step is a free account with no customer (one is
    made again when it next needs one), not a paid one pointing at a customer
    that is gone.
    """
    account = Account.objects.filter(user_owner=user).exclude(customer_id="").first()
    if account is None or not stripe_is_configured():
        return 0
    try:
        stripe.Customer.delete(account.customer_id)
    except stripe.error.InvalidRequestError as exc:
        # Already gone at Stripe (an earlier attempt got this far): done.
        if exc.code != "resource_missing":
            raise
    subscription = Subscription.objects.filter(account=account).first()
    if (
        subscription is not None
        and subscription.is_stripe_billed
        and subscription.is_active()
    ):
        subscription.expiration_date = timezone.now()
        subscription.save(update_fields=["expiration_date"])
    account.customer_id = ""
    account.save(update_fields=["customer_id"])
    return 1


def delete_account(user) -> dict[str, int]:
    """Delete ``user`` and everything the account holds; returns what was
    removed outside the database (for logging and operator output)."""
    reasons = account_deletion_blockers(user)
    if reasons:
        raise AccountDeletionBlocked(detail=" ".join(reasons))
    result = run_account_deletion_hooks(user)
    result["stripe_customers_deleted"] = close_stripe_customer(user)
    user_id = user.pk
    user.delete()
    logger.info("account_deleted", user_id=user_id, **result)
    return result
