"""Deleting an account removes what it holds outside the database first, and
the rows last, so a failure part-way leaves an account that can be deleted
again."""

import json
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import stripe
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory

from payment.models import Account, Subscription
from payment.views import StripeWebhookView
from users import account_deletion
from users.account_deletion import AccountDeletionBlocked, delete_account

pytestmark = pytest.mark.django_db

User = get_user_model()
DELETE_URL = "/api/users/me/delete/"
STRIPE_DELETE = "users.account_deletion.stripe.Customer.delete"


@pytest.fixture(autouse=True)
def stripe_configured(settings):
    settings.STRIPE_SECRET_KEY = "sk_test_account_deletion"  # noqa: S105


@pytest.fixture
def user():
    return User.objects.create_user(email="leaving@example.com")


@pytest.fixture
def app_entry_points(monkeypatch):
    """Stand in for the blockers and hooks app packages register."""
    registered = {
        account_deletion.BLOCKERS_ENTRY_POINT_GROUP: [],
        account_deletion.HOOKS_ENTRY_POINT_GROUP: [],
    }
    monkeypatch.setattr(
        account_deletion, "_load_entry_points", lambda group: tuple(registered[group])
    )
    return SimpleNamespace(
        blockers=registered[account_deletion.BLOCKERS_ENTRY_POINT_GROUP],
        hooks=registered[account_deletion.HOOKS_ENTRY_POINT_GROUP],
    )


def stripe_subscription(user, *, active=True) -> Subscription:
    return Subscription.objects.create(
        account=Account.objects.get(user_owner=user),
        subscription_type="prod_pro",
        expiration_date=timezone.now() + timedelta(days=30 if active else -1),
        platform_data={"id": "sub_leaving", "status": "active"},
    )


def test_hooks_run_then_the_stripe_customer_goes_then_the_rows(user, app_entry_points):
    customer_id = Account.objects.get(user_owner=user).customer_id
    stripe_subscription(user)
    order = []

    def hook(hook_user):
        assert User.objects.filter(pk=hook_user.pk).exists()
        order.append("hook")
        return {"servers_removed": 2}

    def delete_customer(deleted_customer_id):
        assert User.objects.filter(pk=user.pk).exists()
        order.append(("stripe", deleted_customer_id))

    app_entry_points.hooks.append(hook)
    with patch(STRIPE_DELETE, side_effect=delete_customer):
        removed = delete_account(user)

    assert order == ["hook", ("stripe", customer_id)]
    assert removed == {"servers_removed": 2, "stripe_customers_deleted": 1}
    assert not User.objects.filter(email="leaving@example.com").exists()
    assert not Account.objects.filter(customer_id=customer_id).exists()
    assert not Subscription.objects.exists()


def test_a_blocker_stops_the_deletion_before_anything_is_removed(
    user, app_entry_points
):
    hook_calls = []
    app_entry_points.blockers.append(lambda _user: ["Delete your apps first."])
    app_entry_points.blockers.append(lambda _user: [])
    app_entry_points.hooks.append(lambda _user: hook_calls.append(1) or {})

    with (
        patch(STRIPE_DELETE) as delete_customer,
        pytest.raises(AccountDeletionBlocked) as blocked,
    ):
        delete_account(user)

    assert str(blocked.value.detail) == "Delete your apps first."
    assert hook_calls == []
    delete_customer.assert_not_called()
    assert User.objects.filter(pk=user.pk).exists()


def test_a_failing_hook_leaves_the_account_and_its_stripe_customer(
    user, app_entry_points
):
    def hook(_user):
        msg = "control server unavailable"
        raise RuntimeError(msg)

    app_entry_points.hooks.append(hook)
    with (
        patch(STRIPE_DELETE) as delete_customer,
        pytest.raises(RuntimeError, match="control server unavailable"),
    ):
        delete_account(user)

    delete_customer.assert_not_called()
    assert User.objects.filter(pk=user.pk).exists()
    assert Account.objects.get(user_owner=user).customer_id


def test_a_customer_already_gone_at_stripe_does_not_stop_the_deletion(
    user, app_entry_points
):
    gone = stripe.error.InvalidRequestError(
        "No such customer", "id", code="resource_missing"
    )
    with patch(STRIPE_DELETE, side_effect=gone):
        removed = delete_account(user)

    assert removed == {"stripe_customers_deleted": 1}
    assert not User.objects.filter(pk=user.pk).exists()


def test_any_other_stripe_failure_leaves_the_account_as_it_was(user, app_entry_points):
    customer_id = Account.objects.get(user_owner=user).customer_id
    subscription = stripe_subscription(user)
    refused = stripe.error.InvalidRequestError("Bad request", "id", code="bad_request")

    with (
        patch(STRIPE_DELETE, side_effect=refused),
        pytest.raises(stripe.error.InvalidRequestError),
    ):
        delete_account(user)

    assert User.objects.filter(pk=user.pk).exists()
    assert Account.objects.get(user_owner=user).customer_id == customer_id
    subscription.refresh_from_db()
    assert subscription.is_active()


def test_stripe_is_left_alone_where_it_is_not_configured(
    user, app_entry_points, settings
):
    settings.STRIPE_SECRET_KEY = ""
    with patch(STRIPE_DELETE) as delete_customer:
        removed = delete_account(user)

    delete_customer.assert_not_called()
    assert removed == {"stripe_customers_deleted": 0}
    assert not User.objects.filter(pk=user.pk).exists()


def test_an_account_whose_rows_outlive_its_stripe_customer_is_a_free_one(
    user, app_entry_points
):
    """The last step failing must not leave a paid account pointing at a
    customer that is gone."""
    subscription = stripe_subscription(user)
    manual_grant_user = User.objects.create_user(email="granted@example.com")
    manual_grant = Subscription.objects.create(
        account=Account.objects.get(user_owner=manual_grant_user),
        subscription_type="field-test",
        expiration_date=timezone.now() + timedelta(days=30),
        platform_data={"provider": "field-test", "manual_grant": True},
    )

    with (
        patch(STRIPE_DELETE),
        patch.object(User, "delete", side_effect=RuntimeError("rows stay")),
    ):
        with pytest.raises(RuntimeError, match="rows stay"):
            delete_account(user)
        with pytest.raises(RuntimeError, match="rows stay"):
            delete_account(manual_grant_user)

    subscription.refresh_from_db()
    assert not subscription.is_active()
    assert Account.objects.get(user_owner=user).customer_id == ""
    # Not billed through Stripe, so deleting the customer ends nothing.
    manual_grant.refresh_from_db()
    assert manual_grant.is_active()


def test_the_endpoint_deletes_the_account(user, app_entry_points):
    client = APIClient()
    client.force_authenticate(user=user)

    with patch(STRIPE_DELETE) as delete_customer:
        response = client.post(DELETE_URL, {"confirm": "yes"}, format="json")

    assert response.status_code == 200
    assert response.json() == {"message": "Account deleted successfully."}
    delete_customer.assert_called_once()
    assert not User.objects.filter(pk=user.pk).exists()


@pytest.mark.parametrize("payload", [{}, {"confirm": "no"}])
def test_the_endpoint_refuses_without_confirmation(user, app_entry_points, payload):
    client = APIClient()
    client.force_authenticate(user=user)

    with patch(STRIPE_DELETE) as delete_customer:
        response = client.post(DELETE_URL, payload, format="json")

    assert response.status_code == 400
    delete_customer.assert_not_called()
    assert User.objects.filter(pk=user.pk).exists()


def test_the_endpoint_says_why_a_deletion_is_blocked(user, app_entry_points):
    app_entry_points.blockers.append(lambda _user: ["Delete your apps first."])
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post(DELETE_URL, {"confirm": "yes"}, format="json")

    assert response.status_code == 409
    assert response.json() == {"detail": "Delete your apps first."}
    assert User.objects.filter(pk=user.pk).exists()


def run_command(*args) -> dict:
    out = StringIO()
    call_command("delete_account", *args, stdout=out)
    return json.loads(out.getvalue().strip())


def test_the_operator_command_only_reports_without_confirmation(user, app_entry_points):
    app_entry_points.blockers.append(lambda _user: ["Delete your apps first."])

    with patch(STRIPE_DELETE) as delete_customer:
        result = run_command("Leaving@Example.com")

    assert result == {
        "email": "leaving@example.com",
        "user_id": user.pk,
        "deleted": False,
        "blockers": ["Delete your apps first."],
    }
    delete_customer.assert_not_called()
    assert User.objects.filter(pk=user.pk).exists()


def test_the_operator_command_deletes_when_the_address_is_given_twice(
    user, app_entry_points
):
    app_entry_points.hooks.append(lambda _user: {"servers_removed": 1})

    with patch(STRIPE_DELETE):
        result = run_command("leaving@example.com", "--confirm", "leaving@example.com")

    assert result == {
        "email": "leaving@example.com",
        "user_id": user.pk,
        "deleted": True,
        "removed": {"servers_removed": 1, "stripe_customers_deleted": 1},
    }
    assert not User.objects.filter(pk=user.pk).exists()


def test_the_operator_command_refuses_a_mismatched_confirmation(user, app_entry_points):
    with (
        patch(STRIPE_DELETE) as delete_customer,
        pytest.raises(CommandError, match="does not match"),
    ):
        run_command("leaving@example.com", "--confirm", "leavign@example.com")

    delete_customer.assert_not_called()
    assert User.objects.filter(pk=user.pk).exists()


def test_the_operator_command_refuses_unknown_and_staff_accounts(app_entry_points):
    staff = User.objects.create_user(email="staff@example.com", is_staff=True)

    with pytest.raises(CommandError, match="No account"):
        run_command("nobody@example.com", "--confirm", "nobody@example.com")
    with pytest.raises(CommandError, match="staff or superuser"):
        run_command("staff@example.com", "--confirm", "staff@example.com")

    assert User.objects.filter(pk=staff.pk).exists()


def webhook_response(event_type: str, subscription_status: str):
    event = SimpleNamespace(
        id="evt_after_deletion",
        created=100,
        type=event_type,
        data=SimpleNamespace(
            object={
                "id": "sub_leaving",
                "customer": "cus_of_a_deleted_account",
                "status": subscription_status,
            }
        ),
    )
    request = APIRequestFactory().post(
        "/api/stripe-webhook/", data=b"{}", content_type="application/json"
    )
    with (
        patch("payment.views.stripe.Webhook.construct_event", return_value=event),
        patch("payment.views.notify_analytics_event"),
        patch("payment.views.run_subscription_cancellation_hooks") as hooks,
    ):
        response = StripeWebhookView.as_view()(request)
    hooks.assert_not_called()
    return response


def test_stripe_reporting_the_ended_subscription_of_a_deleted_account_is_accepted():
    assert (
        webhook_response("customer.subscription.deleted", "canceled").status_code == 200
    )
    assert (
        webhook_response("customer.subscription.updated", "canceled").status_code == 200
    )


def test_a_live_subscription_for_an_unknown_customer_is_still_refused():
    assert (
        webhook_response("customer.subscription.updated", "active").status_code == 400
    )
