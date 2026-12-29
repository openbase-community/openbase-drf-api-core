"""An account is not deleted in the admin, where Stripe and the account's servers
would be forgotten. A message from the contact form is."""

import pytest
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.test import Client
from django.urls import reverse

from contact.models import ContactSubmission

pytestmark = pytest.mark.django_db

User = get_user_model()
EMAIL = "customer@example.com"


@pytest.fixture
def admin_pages(settings):
    settings.ALLOWED_HOSTS = ["testserver"]
    Site.objects.update_or_create(domain="testserver", defaults={"name": "Test"})
    client = Client()
    client.force_login(
        User.objects.create_superuser(email="staff@example.com", password=None),
        backend="django.contrib.auth.backends.ModelBackend",
    )
    return client


@pytest.fixture
def customer():
    return User.objects.create_user(email=EMAIL)


def test_the_admin_names_the_command_and_offers_no_way_to_delete(admin_pages, customer):
    change = reverse("admin:users_user_change", args=[customer.pk])
    delete = reverse("admin:users_user_delete", args=[customer.pk])

    page = admin_pages.get(change)

    assert page.status_code == 200
    assert f"manage.py delete_account {EMAIL}" in page.content.decode()
    assert delete not in page.content.decode()
    assert admin_pages.post(delete, {"post": "yes"}).status_code == 403
    assert User.objects.filter(pk=customer.pk).exists()


def test_the_list_of_users_offers_no_way_to_delete(admin_pages, customer):
    users = reverse("admin:users_user_changelist")

    assert "delete_selected" not in admin_pages.get(users).content.decode()
    admin_pages.post(
        users,
        {"action": "delete_selected", "_selected_action": [customer.pk], "post": "yes"},
    )

    assert User.objects.filter(pk=customer.pk).exists()


def test_code_can_still_delete_a_user(customer):
    """The admin alone is closed: apps delete users of their own in code."""
    customer.delete()

    assert not User.objects.filter(email=EMAIL).exists()


def test_a_user_can_still_be_made_and_changed(admin_pages, customer):
    change = reverse("admin:users_user_change", args=[customer.pk])
    assert admin_pages.get(reverse("admin:users_user_add")).status_code == 200

    fields = {"email": EMAIL, "first_name": "New", "last_name": "", "phone_number": ""}
    response = admin_pages.post(change, {**fields, "is_active": "on"})

    assert response.status_code == 302, response.context["errors"]
    customer.refresh_from_db()
    assert customer.first_name == "New"


def test_a_contact_message_can_be_deleted_without_a_trace_of_the_sender(admin_pages):
    message = ContactSubmission.objects.create(email=EMAIL, name="Ann", message="Hi")
    messages = reverse("admin:contact_contactsubmission_changelist")
    assert EMAIL in admin_pages.get(messages, {"q": EMAIL}).content.decode()

    response = admin_pages.post(
        reverse("admin:contact_contactsubmission_delete", args=[message.pk]),
        {"post": "yes"},
    )

    assert response.status_code == 302
    assert not ContactSubmission.objects.exists()
    entry = LogEntry.objects.get(action_flag=DELETION)
    assert EMAIL not in f"{entry.object_repr} {entry.change_message}"
