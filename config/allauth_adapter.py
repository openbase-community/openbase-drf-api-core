from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.models import EmailAddress
from allauth.account.utils import filter_users_by_email, user_display, user_email
from allauth.core import context
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.headless.adapter import DefaultHeadlessAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.helpers import render_authentication_error
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.providers.base import AuthError, AuthProcess
from django.core.exceptions import PermissionDenied
from django.utils.http import url_has_allowed_host_and_scheme

from config.app_sites import get_app_site
from config.client_address import client_address
from config.email import get_request_from_email
from config.email_verification import (
    provider_verified_emails,
    user_has_verified_email,
)


class AccountAdapter(DefaultAccountAdapter):
    def get_from_email(self) -> str:
        return get_request_from_email(context.request)

    def get_client_ip(self, request) -> str:
        site = get_app_site(request)
        if site and site.client_ip:
            return site.client_ip
        # allauth itself would take the first address of the forwarding chain, or
        # in later versions the proxy's own.
        return client_address(request)

    def is_safe_url(self, url) -> bool:
        site = get_app_site(context.request)
        if (
            site
            and site.public_origin
            and url_has_allowed_host_and_scheme(
                url,
                allowed_hosts={urlsplit(site.public_origin).netloc},
                require_https=site.public_origin.startswith("https://"),
            )
        ):
            return True
        return super().is_safe_url(url)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    """Lets a social sign-in create or reach an account only through an address
    the provider itself reported as verified.

    A social account linked to a local account under an unproven address stays
    linked after the address is later proven by its real owner, so no account
    may be created, and no existing one joined, on such an address.
    """

    error_messages = {
        **DefaultSocialAccountAdapter.error_messages,
        "provider_email_unverified": (
            "Your %s account has no verified email address. Verify your email"
            " with %s, or sign up with your email address instead."
        ),
    }

    def pre_social_login(self, request, sociallogin):
        process = sociallogin.state.get("process")
        if sociallogin.is_existing or process in {
            AuthProcess.CONNECT,
            AuthProcess.REDIRECT,
        }:
            return
        # A signup: keep only what the provider vouched for, so the new account
        # never stores a claim on an address its owner did not prove.
        verified = [a for a in sociallogin.email_addresses if a.verified]
        if not verified:
            self._refuse_unverified_signup(request, sociallogin)
        sociallogin.email_addresses = verified
        current = (user_email(sociallogin.user) or "").lower()
        if current not in provider_verified_emails(sociallogin):
            user_email(sociallogin.user, verified[0].email)

    def can_authenticate_by_email(self, login, email):
        if not super().can_authenticate_by_email(login, email):
            return False
        # allauth also matches accounts holding only an unverified claim on the
        # address and wipes their password before joining them. A social
        # account linked to such an account would survive that, so those
        # accounts are never joined.
        unproven = [
            user
            for user in filter_users_by_email(email, prefer_verified=True)
            if not EmailAddress.objects.filter(
                user=user, email__iexact=email, verified=True
            ).exists()
        ]
        return not SocialAccount.objects.filter(user__in=unproven).exists()

    def save_user(self, request, sociallogin, form=None):
        if form is not None:
            typed = (form.cleaned_data.get("email") or "").strip().lower()
            if typed not in provider_verified_emails(sociallogin):
                raise PermissionDenied
        return super().save_user(request, sociallogin, form=form)

    def _refuse_unverified_signup(self, request, sociallogin):
        provider = sociallogin.provider
        error = self.validation_error(
            "provider_email_unverified", provider.name, provider.name
        )
        # Headless callers (the redirect flow and the provider-token endpoint)
        # turn a ValidationError into their own error response.
        if sociallogin.is_headless or hasattr(
            getattr(request, "allauth", None), "headless"
        ):
            raise error
        raise ImmediateHttpResponse(
            render_authentication_error(
                request, provider, error=AuthError.DENIED, exception=error
            )
        )


@dataclass
class UserDataclass:
    id: int
    email: str
    first_name: str
    last_name: str
    display: str
    email_verified: bool


class HeadlessAdapter(DefaultHeadlessAdapter):
    def get_user_dataclass(self):
        return UserDataclass

    def user_as_dataclass(self, user):
        return UserDataclass(
            id=user.id,
            email=user.email,
            first_name=user.first_name,
            last_name=user.last_name,
            display=user_display(user),
            email_verified=user_has_verified_email(user),
        )

    def serialize_user(self, user) -> dict[str, Any]:
        """
        From allauth docs: Do not override this method if you would like your customized user payloads
        to be reflected in the (dynamically rendered) OpenAPI specification. In that
        case, override ``get_user_dataclass()`` and ``user_as_dataclass`` instead.
        """
        return {
            "id": user.id,
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "display": user_display(user),
            "has_usable_password": user.has_usable_password(),
            "email_verified": user_has_verified_email(user),
        }
