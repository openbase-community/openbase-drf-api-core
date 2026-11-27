from allauth.account.signals import user_signed_up
from allauth.socialaccount.signals import (
    social_account_added,
    social_account_updated,
)

from config.email_verification import (
    ensure_user_email_verified,
    social_login_proves_user_email,
)


def _verify_social_login_email(sociallogin) -> None:
    """Mark the user's email verified when the social provider vouched for it.

    allauth does not always flip ``EmailAddress.verified`` on its own for a
    provider-verified sign-in, notably on email-authentication auto-connect,
    where the social login is attached to a pre-existing local account whose
    ``EmailAddress`` is still unverified. Without this the user would be sent
    through email verification, or held behind ``RequireVerifiedEmailMiddleware``
    (a 403 ``email_not_verified``), for an address the provider already proved.

    Only the provider's own assertion counts: the address must be the exact one
    the user is stored under and the provider must have reported it as
    verified. Anything else (an unverified provider address, an address typed
    into the signup form, a different address than the account's) stays
    unverified and goes through allauth's normal email verification.
    """
    if sociallogin is None:
        return
    if social_login_proves_user_email(sociallogin):
        ensure_user_email_verified(sociallogin.user)


def _on_user_signed_up(sender, request, user, **kwargs) -> None:
    # Fresh social signups do not emit ``social_account_added`` (that fires only
    # on explicit connect), but they do pass the ``sociallogin`` through here.
    _verify_social_login_email(kwargs.get("sociallogin"))


def _on_social_account_added(sender, request, sociallogin, **kwargs) -> None:
    _verify_social_login_email(sociallogin)


def _on_social_account_updated(sender, request, sociallogin, **kwargs) -> None:
    # Fires on subsequent logins when provider data refreshes; this heals
    # provider-verified accounts created before this safeguard existed.
    _verify_social_login_email(sociallogin)


def register_receivers() -> None:
    user_signed_up.connect(
        _on_user_signed_up, dispatch_uid="users.verify_social_email_on_signup"
    )
    social_account_added.connect(
        _on_social_account_added, dispatch_uid="users.verify_social_email_on_add"
    )
    social_account_updated.connect(
        _on_social_account_updated, dispatch_uid="users.verify_social_email_on_update"
    )
