"""Google says of the address itself whether it is verified, and only that counts.

A Google account may carry an address its owner never proved. Taken as proven, it opened
the account of whoever has that address here. Each case is sent through every address of
the server's that turns an answer of Google's into a sign-in: the web's redirect, the
token the phone apps send, and Google's own button (One Tap).
"""

from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp
from allauth.socialaccount.providers.google import views as google_views
from allauth.socialaccount.providers.oauth2.client import OAuth2Client
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.contrib.sites.models import Site
from django.core import mail
from django.test import Client

from config.email_verification import user_has_verified_email
from sites.models import SiteAttributes
from users import account_deletion

pytestmark = pytest.mark.django_db

ADDRESS = "somebody@example.com"
CLAIMS = {
    "verified": {"email_verified": True},
    "unverified": {"email_verified": False},
    "unsaid": {},
}
NOT_VERIFIED = [CLAIMS["unverified"], CLAIMS["unsaid"]]
CALLBACK = "http://testserver/account/provider/callback"


@pytest.fixture(autouse=True)
def google(settings):
    settings.ACCOUNT_EMAIL_VERIFICATION = "mandatory"
    settings.SOCIALACCOUNT_EMAIL_VERIFICATION = "mandatory"
    settings.ACCOUNT_RATE_LIMITS = False
    site = Site.objects.get_current()
    SiteAttributes.objects.update_or_create(
        site=site, defaults={"from_email": "team@example.com"}
    )
    app = SocialApp.objects.create(
        provider="google", name="Google", client_id="google-id", secret="made-up"
    )
    app.sites.add(site)


def by_redirect(browser: Client):
    asked = browser.post(
        "/_allauth/browser/v1/auth/provider/redirect",
        {"provider": "google", "process": "login", "callback_url": CALLBACK},
    )
    state = parse_qs(urlsplit(asked["Location"]).query)["state"][0]
    return browser.get(
        "/accounts/google/login/callback/", {"code": "made-up", "state": state}
    )


def by_app_token(browser: Client):
    token = {"client_id": "google-id", "id_token": "made-up"}
    return browser.post(
        "/_allauth/app/v1/auth/provider/token",
        {"provider": "google", "process": "login", "token": token},
        content_type="application/json",
    )


def by_one_tap(browser: Client):
    browser.cookies["g_csrf_token"] = "same"
    return browser.post(
        "/accounts/google/login/token/",
        {"credential": "made-up", "g_csrf_token": "same"},
    )


WAYS = {"redirect": by_redirect, "app token": by_app_token, "one tap": by_one_tap}


@pytest.fixture(params=WAYS)
def sign_in(request, monkeypatch):
    """Sign in with a Google account that says this of itself: the answer, and who is
    signed in after it."""

    def go(claims: dict, *, sub: str = "google-1", email: str = ADDRESS):
        said = {"sub": sub, "email": email, **claims}
        monkeypatch.setattr(
            google_views, "_verify_and_decode", lambda *args, **kwargs: said
        )
        monkeypatch.setattr(
            OAuth2Client,
            "get_access_token",
            lambda *args, **kwargs: {"access_token": "made-up", "id_token": "made-up"},
        )
        browser = Client()
        answer = WAYS[request.param](browser)
        assert answer.status_code < 500, answer.content
        if request.param == "app token":
            told = answer.json()
            signed_in = told.get("meta", {}).get("is_authenticated") is True
            user = told["data"]["user"]["id"] if signed_in else None
        else:
            user = browser.session.get("_auth_user_id")
        return answer, user and get_user_model().objects.get(pk=user)

    go.way = request.param
    return go


def account(*, verified: bool = True, linked_as: str = "", password: str | None = None):
    user = get_user_model().objects.create_user(email=ADDRESS, password=password)
    EmailAddress.objects.create(
        user=user, email=ADDRESS, verified=verified, primary=True
    )
    if linked_as:
        SocialAccount.objects.create(user=user, provider="google", uid=linked_as)
    return user


@pytest.mark.parametrize("claims", NOT_VERIFIED, ids=["unverified", "unsaid"])
def test_an_unverified_address_opens_nobodys_account(sign_in, claims):
    owner = account(password="the owner's own")

    _, user = sign_in(claims)

    assert user is None
    assert not SocialAccount.objects.exists()
    # Nor is anything of the owner's changed: a sign-in by address empties the password
    # of an account whose address was not proven.
    owner.refresh_from_db()
    assert owner.check_password("the owner's own")
    assert get_user_model().objects.count() == 1


@pytest.mark.parametrize("claims", NOT_VERIFIED, ids=["unverified", "unsaid"])
def test_an_unverified_address_proves_no_account_that_waits_for_its_owner(
    sign_in, claims
):
    waiting = account(verified=False, password="chosen at sign-up")

    _, user = sign_in(claims)

    assert user is None and not SocialAccount.objects.exists()
    assert not user_has_verified_email(waiting)
    waiting.refresh_from_db()
    assert waiting.check_password("chosen at sign-up")


@pytest.mark.parametrize("claims", NOT_VERIFIED, ids=["unverified", "unsaid"])
def test_somebody_new_with_an_unverified_address_is_told_and_gets_no_account(
    sign_in, claims
):
    answer, user = sign_in(claims)

    assert user is None
    assert not get_user_model().objects.exists()
    assert not EmailAddress.objects.exists() and not SocialAccount.objects.exists()
    # No mail goes to an address that may be somebody else's.
    assert mail.outbox == []
    if sign_in.way == "redirect":
        assert answer.status_code == 302
        to = urlsplit(answer["Location"])
        assert f"{to.scheme}://{to.netloc}{to.path}" == CALLBACK
        assert parse_qs(to.query)["error"] == ["provider_email_unverified"]
    elif sign_in.way == "app token":
        assert answer.status_code == 400
        (error,) = answer.json()["errors"]
        assert error["code"] == "provider_email_unverified"
        assert "no verified email address" in error["message"]
    else:
        assert b"third-party account" in answer.content.lower()


def test_a_verified_address_opens_its_owners_account_as_before(sign_in):
    owner = account(password="the owner's own")

    _, user = sign_in(CLAIMS["verified"])

    assert user == owner
    assert SocialAccount.objects.get(provider="google", uid="google-1").user == owner
    owner.refresh_from_db()
    assert owner.check_password("the owner's own")


def test_somebody_new_with_a_verified_address_signs_up_as_before(sign_in):
    _, user = sign_in(CLAIMS["verified"])

    assert user is not None and user.email == ADDRESS
    address = EmailAddress.objects.get(user=user)
    assert (address.email, address.verified) == (ADDRESS, True)
    assert SocialAccount.objects.get(user=user).uid == "google-1"
    assert mail.outbox == []


@pytest.mark.parametrize("claims", CLAIMS.values(), ids=CLAIMS)
def test_an_account_that_is_linked_already_goes_on_whatever_google_says(
    sign_in, claims
):
    owner = account(linked_as="google-1")

    _, user = sign_in(claims)

    assert user == owner and SocialAccount.objects.count() == 1


def test_a_linked_account_with_an_unproven_address_is_asked_to_prove_it(sign_in):
    """Left over from before addresses were asked about: not signed in, and sent the
    platform's own code to the address."""
    owner = account(verified=False, linked_as="google-1")

    _, user = sign_in(CLAIMS["unverified"])

    assert user is None and not user_has_verified_email(owner)
    assert [each.to for each in mail.outbox] == [[ADDRESS]]


def in_sessions(text: str) -> int:
    return sum(text in str(row.get_decoded()) for row in Session.objects.all())


@pytest.fixture
def deletes_accounts(settings, monkeypatch):
    settings.STRIPE_SECRET_KEY = ""
    monkeypatch.setattr(account_deletion, "_load_entry_points", lambda _group: ())


def test_the_google_account_number_goes_with_the_account(sign_in, deletes_accounts):
    _, user = sign_in(CLAIMS["verified"])
    _, other = sign_in(CLAIMS["verified"], sub="google-11", email="other@example.com")
    assert in_sessions("'google-1'") == 1

    account_deletion.delete_account(user)

    assert in_sessions("'google-1'") == in_sessions(ADDRESS) == 0
    assert in_sessions("'google-11'") == 1
    assert get_user_model().objects.get() == other


def test_a_sign_in_that_was_never_finished_goes_with_the_account_of_that_address(
    sign_in, deletes_accounts
):
    """Google vouches for an address that an account holds without proof and with
    another social account: neither joined nor signed in, and the session, which is
    nobody's, keeps the address."""
    holder = account(verified=False, linked_as="google-2")
    _, user = sign_in(CLAIMS["verified"])
    assert user is None
    assert in_sessions(ADDRESS) == 1

    account_deletion.delete_account(holder)

    assert in_sessions(ADDRESS) == in_sessions("'google-1'") == 0
