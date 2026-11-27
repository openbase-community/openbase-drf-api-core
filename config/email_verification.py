from allauth.account.models import EmailAddress


def user_has_verified_email(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    return EmailAddress.objects.filter(user=user, verified=True).exists()


def provider_verified_emails(sociallogin) -> set[str]:
    """Addresses the social provider itself asserted as verified for this login."""
    return {
        address.email.lower()
        for address in sociallogin.email_addresses
        if address.verified and address.email
    }


def social_login_proves_user_email(sociallogin) -> bool:
    """Whether the provider vouched for the exact address the user is stored under."""
    email = (getattr(sociallogin.user, "email", "") or "").strip().lower()
    return bool(email) and email in provider_verified_emails(sociallogin)


def ensure_user_email_verified(user) -> None:
    if not user or not user.is_authenticated:
        return
    email = (getattr(user, "email", "") or "").strip()
    if not email:
        return
    email_address, _created = EmailAddress.objects.update_or_create(
        user=user,
        email=email,
        defaults={
            "verified": True,
            "primary": True,
        },
    )
    EmailAddress.objects.filter(user=user, primary=True).exclude(
        pk=email_address.pk
    ).update(primary=False)
