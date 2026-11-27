"""End-to-end social sign-in flows, from the provider's answer to the session.

Each test hands allauth the payload a provider would return and runs the real
login pipeline, so the adapter, the signal receivers and the email-verification
stage are exercised together.
"""

from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest
from allauth.account.models import EmailAddress
from allauth.core import context
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.forms import SignupForm
from allauth.socialaccount.helpers import complete_social_login
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.contrib.sites.models import Site
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import override_settings

from config.email_verification import user_has_verified_email
from sites.models import SiteAttributes

pytestmark = pytest.mark.django_db

VICTIM = "victim@example.com"


@pytest.fixture(autouse=True)
def social_apps():
    site = Site.objects.get_current()
    SiteAttributes.objects.update_or_create(
        site=site, defaults={"from_email": "team@example.com"}
    )
    for provider in ("github", "google"):
        app = SocialApp.objects.create(
            provider=provider, name=provider, client_id=f"{provider}-id", secret="x"
        )
        app.sites.add(site)


@pytest.fixture
def request_factory(rf):
    def build():
        request = rf.get("/accounts/provider/login/callback/")
        SessionMiddleware(lambda _request: None).process_request(request)
        request.session.save()
        MessageMiddleware(lambda _request: None).process_request(request)
        request.user = AnonymousUser()
        request.allauth = SimpleNamespace()
        return request

    return build


def _sign_in(request, provider_id, payload, *, state=None):
    with context.request_context(request):
        provider = get_adapter().get_provider(request, provider_id)
        sociallogin = provider.sociallogin_from_response(request, payload)
        sociallogin.state = {"process": "login", **(state or {})}
        return complete_social_login(request, sociallogin)


def _github(uid, emails, *, public_email=None):
    return {"id": uid, "login": f"user{uid}", "email": public_email, "emails": emails}


def _google(uid, email):
    return {"sub": uid, "email": email, "email_verified": True}


def _signed_in_user(request):
    user_id = request.session.get("_auth_user_id")
    return get_user_model().objects.get(pk=user_id) if user_id else None


def test_github_signup_with_unverified_email_creates_no_account(request_factory):
    request = request_factory()

    response = _sign_in(
        request,
        "github",
        _github(1, [{"email": VICTIM, "primary": True, "verified": False}]),
    )

    assert b"third-party account" in response.content
    assert _signed_in_user(request) is None
    assert not get_user_model().objects.filter(email=VICTIM).exists()
    assert not EmailAddress.objects.filter(email=VICTIM).exists()
    assert not SocialAccount.objects.exists()


def test_signup_without_a_provider_email_creates_no_account(request_factory):
    request = request_factory()

    _sign_in(request, "github", _github(2, []))

    assert _signed_in_user(request) is None
    assert not get_user_model().objects.exists()
    assert not SocialAccount.objects.exists()
    assert "socialaccount_sociallogin" not in request.session


def test_headless_signup_with_unverified_email_reports_an_error_code(request_factory):
    request = request_factory()

    response = _sign_in(
        request,
        "github",
        _github(3, [{"email": VICTIM, "primary": True, "verified": False}]),
        state={"headless": True, "next": "https://app.example.com/callback"},
    )

    assert response.status_code == 302
    query = parse_qs(urlparse(response["Location"]).query)
    assert query["error"] == ["provider_email_unverified"]
    assert not get_user_model().objects.exists()


def test_token_signup_with_unverified_email_raises_a_validation_error(request_factory):
    """The provider-token endpoint answers a ValidationError with its own 400."""
    request = request_factory()
    request.allauth.headless = SimpleNamespace(client="app")

    with pytest.raises(ValidationError) as raised:
        _sign_in(
            request,
            "github",
            _github(8, [{"email": VICTIM, "primary": True, "verified": False}]),
        )

    assert raised.value.code == "provider_email_unverified"
    assert not get_user_model().objects.exists()


def test_google_signup_is_verified_and_signed_in_without_email(request_factory):
    request = request_factory()

    _sign_in(request, "google", _google("g-1", "new@gmail.com"))

    user = _signed_in_user(request)
    assert user is not None
    assert user.email == "new@gmail.com"
    address = EmailAddress.objects.get(user=user)
    assert address.verified is True
    assert address.primary is True
    assert mail.outbox == []


def test_github_signup_keeps_only_provider_verified_addresses(request_factory):
    request = request_factory()

    _sign_in(
        request,
        "github",
        _github(
            4,
            [
                {"email": "octo@example.com", "primary": True, "verified": True},
                {"email": VICTIM, "primary": False, "verified": False},
            ],
            public_email=VICTIM,
        ),
    )

    user = _signed_in_user(request)
    assert user is not None
    assert user.email == "octo@example.com"
    assert list(EmailAddress.objects.values_list("email", "verified")) == [
        ("octo@example.com", True)
    ]
    assert mail.outbox == []


def test_google_sign_in_joins_an_unverified_password_account(request_factory):
    """A password signup that never verified must still be reachable by its
    owner through a provider that proves the address, without a verification
    step, and the password set before the proof is discarded."""
    user = get_user_model().objects.create_user(email="owner@gmail.com", password="pw")
    EmailAddress.objects.create(
        user=user, email="owner@gmail.com", verified=False, primary=True
    )
    request = request_factory()

    _sign_in(request, "google", _google("g-2", "owner@gmail.com"))

    assert _signed_in_user(request) == user
    assert user_has_verified_email(user) is True
    user.refresh_from_db()
    assert user.has_usable_password() is False
    assert SocialAccount.objects.filter(user=user, provider="google").exists()
    assert mail.outbox == []


def test_sign_in_never_joins_an_unproven_account_that_has_a_social_account(
    request_factory,
):
    squatter = get_user_model().objects.create_user(email=VICTIM)
    EmailAddress.objects.create(
        user=squatter, email=VICTIM, verified=False, primary=True
    )
    SocialAccount.objects.create(user=squatter, provider="github", uid="5")
    request = request_factory()

    _sign_in(request, "google", _google("g-3", VICTIM))

    assert _signed_in_user(request) is None
    assert user_has_verified_email(squatter) is False
    assert not SocialAccount.objects.filter(provider="google").exists()


def test_repeat_google_sign_in_heals_an_unverified_account(request_factory):
    user = get_user_model().objects.create_user(email="returning@gmail.com")
    EmailAddress.objects.create(
        user=user, email="returning@gmail.com", verified=False, primary=True
    )
    SocialAccount.objects.create(user=user, provider="google", uid="g-4")
    request = request_factory()

    _sign_in(request, "google", _google("g-4", "returning@gmail.com"))

    assert _signed_in_user(request) == user
    assert user_has_verified_email(user) is True
    assert mail.outbox == []


@override_settings(
    ACCOUNT_EMAIL_VERIFICATION="mandatory", SOCIALACCOUNT_EMAIL_VERIFICATION="mandatory"
)
def test_repeat_sign_in_without_provider_proof_gets_a_verification_email(
    request_factory,
):
    """An existing account the provider does not vouch for is not verified by
    signing in; it is sent allauth's verification email instead of being
    signed in to a session every API call rejects."""
    # allauth rate-limits verification mail per address in the shared cache.
    email = f"legacy-{uuid4().hex}@example.com"
    user = get_user_model().objects.create_user(email=email)
    EmailAddress.objects.create(user=user, email=email, verified=False, primary=True)
    SocialAccount.objects.create(user=user, provider="github", uid="6")
    request = request_factory()

    _sign_in(
        request,
        "github",
        _github(6, [{"email": email, "primary": True, "verified": False}]),
    )

    assert _signed_in_user(request) is None
    assert user_has_verified_email(user) is False
    assert [message.to for message in mail.outbox] == [[email]]


def test_signup_form_cannot_claim_an_address_the_provider_did_not_verify(
    request_factory,
):
    request = request_factory()
    with context.request_context(request):
        provider = get_adapter().get_provider(request, "github")
        sociallogin = provider.sociallogin_from_response(
            request,
            _github(
                7, [{"email": "octo@example.com", "primary": True, "verified": True}]
            ),
        )
        form = SignupForm(data={"email": VICTIM}, sociallogin=sociallogin)
        assert form.is_valid(), form.errors

        with pytest.raises(PermissionDenied):
            get_adapter().save_user(request, sociallogin, form=form)

    assert not get_user_model().objects.exists()
