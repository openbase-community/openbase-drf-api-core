"""Deleting an account removes what it holds outside the database first, so a
failure part-way leaves an account that can be deleted again. Stripe comes
last, once the database has confirmed that the rows can go, so an account that
stays keeps its plan."""

import json
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import stripe
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db import connection, models, transaction
from django.db.models.signals import pre_delete
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory

from payment.models import Account, Subscription
from payment.views import StripeWebhookView
from users import account_deletion
from users.account_deletion import (
    AccountDeletionBlocked,
    AccountDeletionUnavailable,
    delete_account,
)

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


def test_hooks_run_then_the_rows_go_then_the_stripe_customer(user, app_entry_points):
    customer_id = Account.objects.get(user_owner=user).customer_id
    stripe_subscription(user)
    order = []

    def hook(hook_user):
        assert User.objects.filter(pk=hook_user.pk).exists()
        order.append("hook")
        return {"servers_removed": 2}

    def delete_customer(deleted_customer_id):
        # Deleted and checked, but not committed yet.
        assert not User.objects.filter(pk=user.pk).exists()
        assert connection.in_atomic_block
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


@pytest.mark.parametrize(
    "refused",
    [
        stripe.error.InvalidRequestError("Bad request", "id", code="bad_request"),
        stripe.error.PermissionError("The key may not delete customers"),
        stripe.error.APIConnectionError("Stripe does not answer"),
    ],
)
def test_any_other_stripe_failure_leaves_the_account_as_it_was(
    user, app_entry_points, refused
):
    customer_id = Account.objects.get(user_owner=user).customer_id
    subscription = stripe_subscription(user)
    client = APIClient()
    client.force_authenticate(user=user)

    with patch(STRIPE_DELETE, side_effect=refused):
        response = client.post(DELETE_URL, {"confirm": "yes"}, format="json")

    assert response.status_code == 503
    assert "Your plan is unchanged" in response.json()["detail"]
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


@pytest.fixture
def leaving_app():
    """An app that cleans up after a user when Django says the row goes: it
    changes a row of its own at once, and its storage once that is committed."""
    seen = SimpleNamespace(users=[], cleared=[])
    kept = Account.objects.get(
        user_owner=User.objects.create_user(email="k@example.com")
    )

    def clean_up(sender, instance, **_kwargs):
        assert User.objects.filter(pk=instance.pk).exists()
        seen.users.append(instance.pk)
        Account.objects.filter(pk=kept.pk).update(customer_id="changed by the app")
        transaction.on_commit(lambda pk=instance.pk: seen.cleared.append(pk))

    def app_row_changed():
        kept.refresh_from_db()
        return kept.customer_id == "changed by the app"

    seen.app_row_changed = app_row_changed
    pre_delete.connect(clean_up, sender=User)
    yield seen
    pre_delete.disconnect(clean_up, sender=User)


def test_an_apps_pre_delete_receiver_is_called(
    user, app_entry_points, leaving_app, django_capture_on_commit_callbacks
):
    user_id = user.pk
    with (
        django_capture_on_commit_callbacks(execute=True),
        patch(STRIPE_DELETE),
    ):
        delete_account(user)

    assert leaving_app.users == [user_id]
    assert leaving_app.app_row_changed()
    assert leaving_app.cleared == [user_id]


def test_what_a_receiver_did_is_undone_when_stripe_keeps_the_account(
    user, app_entry_points, leaving_app, django_capture_on_commit_callbacks
):
    refused = stripe.error.APIConnectionError("Stripe does not answer")
    with (
        django_capture_on_commit_callbacks(execute=True),
        patch(STRIPE_DELETE, side_effect=refused),
        pytest.raises(AccountDeletionUnavailable),
    ):
        delete_account(user)

    assert leaving_app.users == [user.pk]
    assert not leaving_app.app_row_changed()
    assert leaving_app.cleared == []


def protect_the_account_row(monkeypatch):
    """A related row that refuses to go, as an app's own model may have."""
    field = Subscription._meta.get_field("account")  # noqa: SLF001
    monkeypatch.setattr(field.remote_field, "on_delete", models.PROTECT)


def refer_to_the_user_until_commit(user):
    """A row of a table this code does not know, whose reference Postgres
    checks only at commit, like every foreign key Django makes."""
    with connection.cursor() as cursor:
        cursor.execute(
            "create table left_behind (user_id bigint references users_user "
            "deferrable initially deferred)"
        )
        cursor.execute("insert into left_behind values (%s)", [user.pk])


@pytest.mark.parametrize("reference", ["protected row", "checked at commit"])
def test_rows_that_cannot_go_leave_the_plan_and_never_reach_stripe(
    user, app_entry_points, monkeypatch, reference
):
    customer_id = Account.objects.get(user_owner=user).customer_id
    subscription = stripe_subscription(user)
    if reference == "protected row":
        protect_the_account_row(monkeypatch)
    else:
        refer_to_the_user_until_commit(user)
    client = APIClient()
    client.force_authenticate(user=user)

    with patch(STRIPE_DELETE) as delete_customer:
        response = client.post(DELETE_URL, {"confirm": "yes"}, format="json")

    delete_customer.assert_not_called()
    assert response.status_code == 409
    assert "has to be removed first" in response.json()["detail"]
    assert User.objects.filter(pk=user.pk).exists()
    assert Account.objects.get(user_owner=user).customer_id == customer_id
    subscription.refresh_from_db()
    assert subscription.is_active()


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
        "objections": {},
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
        "objections": {},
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
