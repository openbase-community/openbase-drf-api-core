"""No limit may be counted by an address the caller made up."""

import pytest
from allauth.account.adapter import get_adapter
from allauth.core import context
from django.contrib.sites.models import Site
from django.core.exceptions import PermissionDenied

from config import app_sites
from config.app_sites import AppSite
from contact.throttles import ContactSubmissionThrottle
from sites.models import SiteAttributes

PROXY = "10.0.0.1"
VISITOR = "203.0.113.9"
MADE_UP = "198.51.100.{}"
AUTH = "/_allauth/app/v1/auth/"


@pytest.fixture(autouse=True)
def own_cache(settings, request):
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": request.node.name,
        }
    }


@pytest.mark.parametrize(
    ("forwarded", "address"),
    [
        (VISITOR, VISITOR),
        (f"{MADE_UP.format(1)}, {VISITOR}", VISITOR),
        (f"not an address,{VISITOR}", VISITOR),
        (f"{MADE_UP.format(1)}, 2001:DB8::1", "2001:db8::1"),
        (None, PROXY),
    ],
)
def test_the_address_is_the_one_the_proxy_wrote(rf, forwarded, address):
    headers = {} if forwarded is None else {"x-forwarded-for": forwarded}
    request = rf.get("/", headers=headers, REMOTE_ADDR=PROXY)

    assert get_adapter().get_client_ip(request) == address
    assert ContactSubmissionThrottle().get_ident(request).lower() == address


def test_a_last_entry_that_is_no_address_is_refused(rf):
    request = rf.get("/", headers={"x-forwarded-for": f"{VISITOR}, nonsense"})

    with pytest.raises(PermissionDenied):
        get_adapter().get_client_ip(request)


def test_an_app_that_vouches_for_its_visitor_still_wins(rf, monkeypatch):
    site = AppSite(client_ip="192.0.2.77")
    monkeypatch.setattr(app_sites, "_hooks", lambda: [lambda _request: site])
    request = rf.get(
        "/", headers={"x-forwarded-for": f"{MADE_UP.format(1)}, {VISITOR}"}
    )

    with context.request_context(request):
        assert get_adapter().get_client_ip(request) == "192.0.2.77"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("action", "path", "body"),
    [
        ("signup", "signup", {}),
        ("login", "login", {}),
        ("reset_password", "password/request", {"email": "nobody@example.com"}),
    ],
)
def test_a_new_made_up_address_each_time_does_not_get_around_a_limit(
    client, settings, action, path, body
):
    settings.ACCOUNT_RATE_LIMITS = {action: "3/m/ip"}
    site, _ = Site.objects.update_or_create(
        domain="testserver", defaults={"name": "Test"}
    )
    SiteAttributes.objects.update_or_create(
        site=site, defaults={"from_email": "team@example.com"}
    )
    settings.SITE_ID = site.id

    def ask(number, visitor):
        return client.post(
            AUTH + path,
            data=body,
            content_type="application/json",
            headers={"x-forwarded-for": f"{MADE_UP.format(number)}, {visitor}"},
        ).status_code

    answers = [ask(number, VISITOR) for number in range(1, 6)]
    assert 429 not in answers[:3]
    assert answers[3:] == [429, 429]
    assert ask(6, "203.0.113.10") != 429
