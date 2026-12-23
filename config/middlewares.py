import asyncio

from asgiref.sync import (
    iscoroutinefunction,
    sync_to_async,
)
from django.conf import settings
from django.contrib import admin
from django.contrib.sites.models import SITE_CACHE, Site
from django.contrib.sites.shortcuts import get_current_site
from django.http import HttpResponse
from django.http import JsonResponse
from django.urls import Resolver404, resolve
from django.utils.decorators import sync_and_async_middleware

from config.email_verification import (
    ensure_user_email_verified,
    user_has_verified_email,
)


class RequireVerifiedEmailMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            request.path.startswith("/api/")
            and not self._is_exempt_path(request.path)
            and user
            and user.is_authenticated
            and not user.is_staff
            and not user_has_verified_email(user)
            and not self._is_for_a_view_with_own_accounts(request)
        ):
            if settings.REQUIRE_VERIFIED_EMAIL_AUTO_VERIFY_AUTHENTICATED:
                ensure_user_email_verified(user)
                return self.get_response(request)
            return JsonResponse(
                {
                    "code": "email_not_verified",
                    "detail": settings.REQUIRE_VERIFIED_EMAIL_MESSAGE,
                },
                status=403,
            )
        return self.get_response(request)

    def _is_for_a_view_with_own_accounts(self, request) -> bool:
        """Whether the view signs people in by itself and never reads ``request.user``.

        An app package may keep accounts of its own beside the shared ones. A shared
        session that the browser happens to send along then says nothing about the
        caller, and must not stop the request before the view has looked at its own
        credentials. Such a view (what its URL pattern calls) carries the attribute
        ``uses_own_accounts``: ``True``, or a callable without arguments that says
        whether it does at the moment. Never set it on a view that reads
        ``request.user``. Views without it are held to the shared rule, as ever.
        """
        try:
            view = resolve(
                request.path_info, getattr(request, "urlconf", None)
            ).func
        except Resolver404:
            return False
        own = getattr(view, "uses_own_accounts", False)
        return bool(own() if callable(own) else own)

    def _is_exempt_path(self, path: str) -> bool:
        return any(
            path.startswith(prefix)
            for prefix in settings.REQUIRE_VERIFIED_EMAIL_EXEMPT_PATH_PREFIXES
        )


def _set_admin_headers(site):
    if site is not None:
        admin.site.site_header = f"{site.name} Admin"
        admin.site.site_title = f"{site.name} Admin"


def _is_admin_path(path: str) -> bool:
    admin_suffix = f"-{settings.ADMIN_SUFFIX}" if not settings.DEBUG else ""
    admin_prefix = f"/admin{admin_suffix}/"
    return path == admin_prefix.removesuffix("/") or path.startswith(admin_prefix)


def _get_admin_site(request):
    host = request.get_host()
    if host in SITE_CACHE:
        return SITE_CACHE[host]

    try:
        return get_current_site(request)
    except Site.DoesNotExist:
        return None


@sync_and_async_middleware
def admin_name_middleware(get_response):
    if iscoroutinefunction(get_response):

        async def async_impl(request):
            try:
                if _is_admin_path(request.path):
                    site = await sync_to_async(_get_admin_site)(request)
                    _set_admin_headers(site)
                response = await get_response(request)
                return response
            except asyncio.CancelledError:
                return HttpResponse(status=499)

        return async_impl

    def sync_impl(request):
        if _is_admin_path(request.path):
            site = _get_admin_site(request)
            _set_admin_headers(site)
        response = get_response(request)
        return response

    return sync_impl


class AllowIframeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        # Only apply for localhost
        if request.get_host().startswith("localhost"):
            response.headers["X-Frame-Options"] = "ALLOWALL"

        return response
