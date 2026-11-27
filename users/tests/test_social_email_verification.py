import pytest
from allauth.account.models import EmailAddress
from allauth.account.signals import user_signed_up
from allauth.socialaccount.models import SocialAccount, SocialLogin
from allauth.socialaccount.signals import (
    social_account_added,
    social_account_updated,
)
from django.contrib.auth import get_user_model
from django.core.management import call_command

from config.email_verification import user_has_verified_email

pytestmark = pytest.mark.django_db


def _social_login(user, *, provider="google", uid="uid-123", provider_emails=None):
    """A social login whose provider reported ``provider_emails``.

    ``provider_emails`` maps address to the provider's verified flag and
    defaults to the provider vouching for the user's own address.
    """
    if provider_emails is None:
        provider_emails = {user.email: True}
    return SocialLogin(
        user=user,
        account=SocialAccount(provider=provider, uid=uid, user=user),
        email_addresses=[
            EmailAddress(email=email, verified=verified, primary=True)
            for email, verified in provider_emails.items()
        ],
    )


def test_social_account_added_verifies_unverified_email():
    """Auto-connect gap: a social login attached to a pre-existing account with
    an unverified email must end up verified, not trapped behind the gate."""
    User = get_user_model()
    user = User.objects.create_user(email="yueyue@gmail.com", password="pw")
    EmailAddress.objects.create(
        user=user, email="yueyue@gmail.com", verified=False, primary=True
    )
    assert user_has_verified_email(user) is False

    social_account_added.send(
        sender=SocialLogin, request=None, sociallogin=_social_login(user)
    )

    assert user_has_verified_email(user) is True
    assert EmailAddress.objects.get(user=user, email="yueyue@gmail.com").verified


def test_user_signed_up_with_sociallogin_verifies_email():
    """Fresh social signup (no EmailAddress yet) gets a verified primary one."""
    User = get_user_model()
    user = User.objects.create_user(email="newgoogle@gmail.com", password="pw")

    user_signed_up.send(
        sender=User,
        request=None,
        user=user,
        sociallogin=_social_login(user, uid="uid-signup"),
    )

    email_address = EmailAddress.objects.get(user=user, email="newgoogle@gmail.com")
    assert email_address.verified is True
    assert email_address.primary is True


def test_social_account_updated_heals_existing_account():
    """Repeat logins refresh provider data and heal accounts created before the
    safeguard existed."""
    User = get_user_model()
    user = User.objects.create_user(email="returning@gmail.com", password="pw")
    EmailAddress.objects.create(
        user=user, email="returning@gmail.com", verified=False, primary=True
    )

    social_account_updated.send(
        sender=SocialLogin, request=None, sociallogin=_social_login(user)
    )

    assert user_has_verified_email(user) is True


@pytest.mark.parametrize(
    "provider_emails",
    [
        pytest.param({"claimed@example.com": False}, id="provider-unverified"),
        pytest.param({}, id="typed-into-signup-form"),
        pytest.param({"other@example.com": True}, id="provider-verified-other"),
    ],
)
@pytest.mark.parametrize(
    "signal", [user_signed_up, social_account_added, social_account_updated]
)
def test_social_login_does_not_verify_an_address_the_provider_did_not_prove(
    signal, provider_emails
):
    User = get_user_model()
    user = User.objects.create_user(email="claimed@example.com")
    EmailAddress.objects.create(
        user=user, email="claimed@example.com", verified=False, primary=True
    )
    sociallogin = _social_login(
        user, provider="github", provider_emails=provider_emails
    )

    if signal is user_signed_up:
        signal.send(sender=User, request=None, user=user, sociallogin=sociallogin)
    else:
        signal.send(sender=SocialLogin, request=None, sociallogin=sociallogin)

    assert user_has_verified_email(user) is False


def test_social_login_matches_the_proven_address_case_insensitively():
    User = get_user_model()
    user = User.objects.create_user(email="mixed@example.com")

    social_account_added.send(
        sender=SocialLogin,
        request=None,
        sociallogin=_social_login(user, provider_emails={"Mixed@Example.com": True}),
    )

    assert user_has_verified_email(user) is True


def test_plain_email_signup_is_not_auto_verified():
    """Guardrail: a non-social user_signed_up (no sociallogin) must NOT be
    silently verified, preserving mandatory email verification for password
    signups."""
    User = get_user_model()
    user = User.objects.create_user(email="passworduser@example.com", password="pw")
    EmailAddress.objects.create(
        user=user, email="passworduser@example.com", verified=False, primary=True
    )

    user_signed_up.send(sender=User, request=None, user=user)

    assert user_has_verified_email(user) is False


def test_verify_social_account_emails_command_heals_trapped_user():
    User = get_user_model()
    user = User.objects.create_user(email="trapped@gmail.com", password="pw")
    SocialAccount.objects.create(
        user=user,
        provider="google",
        uid="cmd-uid",
        extra_data={"email": "trapped@gmail.com", "email_verified": True},
    )
    EmailAddress.objects.create(
        user=user, email="trapped@gmail.com", verified=False, primary=True
    )

    call_command("verify_social_account_emails", email="trapped@gmail.com")

    assert user_has_verified_email(user) is True


@pytest.mark.parametrize(
    "extra_data",
    [
        pytest.param({"login": "octo"}, id="provider-stores-no-email"),
        pytest.param(
            {"email": "unproven@example.com", "email_verified": False},
            id="provider-unverified",
        ),
        pytest.param(
            {"email": "other@example.com", "email_verified": True},
            id="provider-verified-other",
        ),
    ],
)
def test_verify_social_account_emails_command_skips_unproven_address(extra_data):
    User = get_user_model()
    user = User.objects.create_user(email="unproven@example.com")
    SocialAccount.objects.create(
        user=user, provider="github", uid="cmd-uid-2", extra_data=extra_data
    )
    EmailAddress.objects.create(
        user=user, email="unproven@example.com", verified=False, primary=True
    )

    call_command("verify_social_account_emails")

    assert user_has_verified_email(user) is False
