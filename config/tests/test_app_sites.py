from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.account.adapter import get_adapter
from allauth.core import context
from allauth.socialaccount.models import SocialApp
from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.test import Client

from config import app_sites
from config.app_sites import AppSite

pytestmark = pytest.mark.django_db

PUBLIC = "https://app.example.com"
REDIRECT = "/_allauth/browser/v1/auth/provider/redirect"


@pytest.fixture
def app_site(monkeypatch, settings):
    """Makes one app answer for the hostname `own.test`; `testserver` is another's."""
    settings.ALLOWED_HOSTS = ["own.test", "testserver"]
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    }

    def answer(site):
        monkeypatch.setattr(
            app_sites,
            "_hooks",
            lambda: [
                lambda request: None,
                lambda request: site if request.get_host() == "own.test" else None,
            ],
        )

    return answer


@pytest.fixture
def google(settings):
    settings.SITE_ID = 1
    app = SocialApp.objects.create(
        provider="google", name="Google", client_id="client", secret="made-up"
    )
    app.sites.add(Site.objects.get_or_create(id=1, defaults={"domain": "own.test"})[0])


def _go_to_google(host, callback):
    return Client(headers={"host": host}).post(
        REDIRECT,
        {"provider": "google", "process": "login", "callback_url": callback},
        secure=True,
    )


def test_without_an_app_that_asks_nothing_changes(rf):
    assert app_sites._hooks() == []
    request = rf.get("/", headers={"host": "testserver"}, REMOTE_ADDR="192.0.2.1")
    assert app_sites.get_app_site(request) is None
    assert get_adapter().get_client_ip(request) == "192.0.2.1"


def test_links_are_made_with_the_address_browsers_see(rf, app_site):
    app_site(AppSite(public_origin=PUBLIC))
    seen = {}

    def view(request):
        for location in (None, "/a?b=c", "https://elsewhere.test/x"):
            seen[location] = request.build_absolute_uri(location)
        seen["host"] = request.get_host()

    app_sites.AppSiteMiddleware(view)(rf.get("/here", headers={"host": "own.test"}))
    assert seen == {
        None: f"{PUBLIC}/here",
        "/a?b=c": f"{PUBLIC}/a?b=c",
        "https://elsewhere.test/x": "https://elsewhere.test/x",
        "host": "own.test",
    }
    app_sites.AppSiteMiddleware(view)(rf.get("/here", headers={"host": "testserver"}))
    assert seen["/a?b=c"] == "http://testserver/a?b=c"


def test_a_provider_sends_people_back_to_the_public_address(google, app_site):
    app_site(AppSite(public_origin=PUBLIC, provider_sign_in_only=True))
    answer = _go_to_google("own.test", f"{PUBLIC}/account/provider/callback")
    to = urlsplit(answer["Location"])
    assert (answer.status_code, to.netloc) == (302, "accounts.google.com")
    assert parse_qs(to.query)["redirect_uri"] == [
        f"{PUBLIC}/accounts/google/login/callback/"
    ]
    # Back on the site afterwards, and nowhere else: neither to a stranger's page nor,
    # for another app, to this one's.
    for host, callback in (
        ("own.test", "https://evil.test/"),
        ("testserver", f"{PUBLIC}/account/provider/callback"),
    ):
        refused = _go_to_google(host, callback)
        assert "accounts.google.com" not in refused.get("Location", "")


def test_limits_count_the_visitor_the_proxy_names(rf, app_site):
    app_site(AppSite(client_ip="203.0.113.9"))
    ours = rf.get("/", headers={"host": "own.test"}, REMOTE_ADDR="192.0.2.1")
    other = rf.get("/", headers={"host": "testserver"}, REMOTE_ADDR="192.0.2.1")
    with context.request_context(ours):
        assert get_adapter().get_client_ip(ours) == "203.0.113.9"
    assert get_adapter().get_client_ip(other) == "192.0.2.1"


@pytest.mark.parametrize(
    "path",
    [
        "/_allauth/browser/v1/auth/login",
        "/_allauth/app/v1/auth/login",
        "/_allauth/browser/v1/auth/signup",
        "/_allauth/browser/v1/auth/code/request",
        "/_allauth/browser/v1/auth/code/confirm",
        "/_allauth/browser/v1/auth/password/request",
        "/_allauth/browser/v1/auth/password/reset",
        "/_allauth/browser/v1/auth/email/verify",
        "/_allauth/browser/v1/auth/reauthenticate",
        "/_allauth/browser/v1/account/password/change",
        "/_allauth/browser/v1/account/email",
        "/accounts/login/",
        "/accounts/login/code/confirm/",
        "/accounts/signup/",
        "/accounts/password/reset/",
        "/accounts/3rdparty/signup/",
    ],
)
def test_a_site_with_provider_sign_in_only_refuses_every_other_way(app_site, path):
    app_site(AppSite(provider_sign_in_only=True))
    for method in ("get", "post"):
        answer = getattr(Client(headers={"host": "own.test"}), method)(
            path, {}, content_type="application/json"
        )
        assert answer.status_code == 403
        assert answer.json()["errors"][0]["code"] == "provider_sign_in_only"
        other = getattr(Client(), method)(path, {}, content_type="application/json")
        assert b"provider_sign_in_only" not in other.content


@pytest.mark.parametrize(
    "path",
    [
        "/_allauth/browser/v1/config",
        "/_allauth/browser/v1/auth/session",
        "/accounts/google/login/callback/",
        "/accounts/3rdparty/login/error/",
        "/api/csrf/",
    ],
)
def test_what_provider_sign_in_needs_stays_open(google, app_site, path):
    app_site(AppSite(provider_sign_in_only=True))
    answer = Client(headers={"host": "own.test"}).get(path)
    assert b"provider_sign_in_only" not in answer.content


def test_signing_in_makes_no_customer_at_stripe_where_the_app_says_so(
    rf, app_site, settings, monkeypatch
):
    settings.STRIPE_SECRET_KEY = "sk_test_made_up"
    made = []

    def create(**sent):
        made.append(sent["email"])
        return SimpleNamespace(id=f"cus_{len(made)}")

    monkeypatch.setattr("users.models.stripe.Customer.create", create)
    users = get_user_model().objects

    def sign_up(email, host):
        with context.request_context(rf.get("/", headers={"host": host})):
            return users.create_user(email=email)

    app_site(AppSite(provider_sign_in_only=True))
    sign_up("as-today@example.com", "own.test")
    app_site(AppSite(customer_at_sign_in=False))
    ours = sign_up("ours@example.com", "own.test")
    sign_up("another-app@example.com", "testserver")
    users.create_user(email="no-request@example.com")
    assert made == [
        "as-today@example.com",
        "another-app@example.com",
        "no-request@example.com",
    ]

    # The account is there, and has a customer as soon as something asks to pay with it.
    ours = users.get(pk=ours.pk)
    assert ours.account.customer_id == ""
    with context.request_context(rf.get("/", headers={"host": "own.test"})):
        assert ours.get_account().customer_id == "cus_4"
    assert made[-1] == "ours@example.com"


def test_signing_in_to_another_app_later_makes_the_customer(
    rf, app_site, settings, monkeypatch
):
    settings.STRIPE_SECRET_KEY = "sk_test_made_up"
    monkeypatch.setattr(
        "users.models.stripe.Customer.create",
        lambda **sent: SimpleNamespace(id="cus_later"),
    )
    app_site(AppSite(customer_at_sign_in=False))
    with context.request_context(rf.get("/", headers={"host": "own.test"})):
        user = get_user_model().objects.create_user(email="both@example.com")
    assert user.account.customer_id == ""
    with context.request_context(rf.get("/", headers={"host": "testserver"})):
        user.save(update_fields=["last_login"])
    assert user.account.customer_id == "cus_later"
