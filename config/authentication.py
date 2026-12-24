from allauth.account.internal.userkit import str_to_user_id
from allauth.headless.contrib.rest_framework import (
    authentication as allauth_authentication,
)
from django.contrib.auth import get_user_model
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import AuthenticationFailed


def active_access_token_user(payload: dict):
    """The active user a validated access-token payload names, or None.

    allauth's ``validate_access_token`` returns the user as a lazy object that
    raises ``DoesNotExist`` on first access when the account has been deleted,
    so callers load the user from the token's ``sub`` claim instead.
    """
    user = get_user_model().objects.filter(pk=str_to_user_id(payload["sub"])).first()
    if user is None or not user.is_active:
        return None
    return user


class JWTTokenAuthentication(allauth_authentication.JWTTokenAuthentication):
    """allauth's JWT bearer authentication, refusing tokens whose user was
    deleted or deactivated with DRF's usual 401 instead of a 500 on first use
    of ``request.user``."""

    def authenticate_credentials(self, key: str):
        _lazy_user, payload = super().authenticate_credentials(key)
        user = active_access_token_user(payload)
        if user is None:
            raise AuthenticationFailed(_("User inactive or deleted."))
        return user, payload
