"""What a hosted app package says about requests to its own hostname.

A deployment may serve many apps, each on a hostname of its own. Most need nothing
here. A package that does names a function in its ``pyproject.toml``::

    [project.entry-points."api_core.app_sites"]
    my_app = "my_api.sites:app_site"

It takes a request and returns an :class:`AppSite`, or ``None`` for every request that
is not to that package's own hostname. Without such a package nothing changes.
"""

import functools
import importlib.metadata
import re
from typing import NamedTuple

from django.http import JsonResponse

ENTRY_POINT_GROUP = "api_core.app_sites"


class AppSite(NamedTuple):
    # Where browsers see the app when a proxy of its own stands in front of this server
    # under another name: "https://app.example.com". Absolute links, and the address a
    # social provider sends people back to, are then made with it. Say it only for a
    # request that proved it came through that proxy, for example by a shared secret.
    public_origin: str | None = None
    # The visitor's address as that proxy states it, for limits counted by address.
    # Under the same condition.
    client_ip: str | None = None
    # People sign in to this app through a social provider and in no other way.
    provider_sign_in_only: bool = False
    # Whoever signs in becomes a customer at Stripe, with their address, before they pay
    # anything. Off: not by signing in to this app. Whatever has to do with payments still
    # makes the customer when it first needs one, as does signing in to another app.
    customer_at_sign_in: bool = True


# What signing in through a provider needs. On a site with ``provider_sign_in_only``
# everything else of allauth's, headless or classic, is refused.
_PROVIDER_SIGN_IN_PATHS = re.compile(
    r"^/_allauth/(?:browser|app)/v1/"
    r"(?:config|auth/sessions?|auth/provider/(?:redirect|token|signup)|account/providers|tokens/refresh)$"
    r"|^/accounts/(?:logout|3rdparty/login/(?:cancelled|error)|(?!login/)[\w-]+/login(?:/token|/callback)?)/$"
)


@functools.cache
def _hooks():
    return [
        entry_point.load()
        for entry_point in importlib.metadata.entry_points().select(
            group=ENTRY_POINT_GROUP
        )
    ]


def get_app_site(request) -> AppSite | None:
    """The answer of the app this request belongs to, asked once a request."""
    if request is None:
        return None
    if not hasattr(request, "_app_site"):
        request._app_site = next(
            (site for hook in _hooks() if (site := hook(request)) is not None), None
        )
    return request._app_site


class AppSiteMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        # Now and not at the first request: with a package that cannot be imported a new
        # server does not start, where it would answer every app's requests with an error.
        _hooks()

    def __call__(self, request):
        site = get_app_site(request)
        if site is None:
            return self.get_response(request)
        if (
            site.provider_sign_in_only
            and request.path.startswith(("/_allauth/", "/accounts/"))
            and not _PROVIDER_SIGN_IN_PATHS.match(request.path)
        ):
            return JsonResponse(
                {
                    "status": 403,
                    "errors": [
                        {
                            "code": "provider_sign_in_only",
                            "message": "This site has no passwords or sign-in codes. "
                            "Please sign in with one of the providers it offers.",
                        }
                    ],
                },
                status=403,
            )
        if site.public_origin:
            self._make_links_public(request, site.public_origin.rstrip("/"))
        return self.get_response(request)

    @staticmethod
    def _make_links_public(request, public_origin):
        build = request.build_absolute_uri
        own_origin = f"{request.scheme}://{request.get_host()}"

        def build_absolute_uri(location=None):
            uri = build(location)
            if uri == own_origin or uri.startswith(f"{own_origin}/"):
                return public_origin + uri[len(own_origin) :]
            return uri

        request.build_absolute_uri = build_absolute_uri
