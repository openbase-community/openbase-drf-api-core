"""Delete one account at its owner's request made outside the product.

Someone who cannot sign in (or would rather write) asks by email; an operator
confirms the request with them and runs this. It is the same deletion the
``users/me/delete/`` endpoint performs, blockers included.
"""

import json

from django.contrib.auth import get_user_model
from django.core.management import BaseCommand, CommandError

from users.account_deletion import account_deletion_blockers, delete_account
from users.field_test_accounts import normalize_email


class Command(BaseCommand):
    help = (
        "Delete the account with this email address, with everything it holds "
        "inside and outside the database. The address is given twice so a typo "
        "cannot delete somebody else. Staff and superuser accounts are refused."
    )

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument(
            "--confirm",
            metavar="EMAIL",
            help=(
                "The same address again. Without it nothing is deleted: the "
                "command reports the account it found and what blocks deletion."
            ),
        )

    def handle(self, *args, **options):
        email = normalize_email(options["email"])
        user = get_user_model().objects.filter(email__iexact=email).first()
        if user is None:
            msg = f"No account with email {email}. No changes were made."
            raise CommandError(msg)
        if user.is_staff or user.is_superuser:
            msg = (
                "Refusing to delete a staff or superuser account. No changes were made."
            )
            raise CommandError(msg)

        confirm = options["confirm"]
        if confirm is None:
            self.stdout.write(
                json.dumps(
                    {
                        "email": user.email,
                        "user_id": user.id,
                        "deleted": False,
                        "blockers": account_deletion_blockers(user),
                    }
                )
            )
            return
        if normalize_email(confirm) != email:
            msg = "--confirm does not match the email address. No changes were made."
            raise CommandError(msg)

        user_id = user.id
        removed = delete_account(user)
        self.stdout.write(
            json.dumps(
                {
                    "email": email,
                    "user_id": user_id,
                    "deleted": True,
                    "removed": removed,
                }
            )
        )
