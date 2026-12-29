"""Delete one account at its owner's request made outside the product.

Someone who cannot sign in (or would rather write) asks by email; an operator
confirms the request with them and runs this. It is the same deletion the
``users/me/delete/`` endpoint performs, blockers and objections included. An
objection, such as money left in an app, can be overridden here; who did it is
on record in the admin's log. A blocker cannot.
"""

import json

from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.management import BaseCommand, CommandError

from users.account_deletion import (
    account_deletion_blockers,
    account_deletion_objections,
    delete_account,
)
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
                "command reports the account it found, what blocks deletion and "
                "what each app objects."
            ),
        )
        parser.add_argument(
            "--despite-objections",
            action="store_true",
            help="Delete although an app objects. Needs --by.",
        )
        parser.add_argument(
            "--by",
            metavar="STAFF_EMAIL",
            help="The member of staff who decided it, for the record.",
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
                        "objections": account_deletion_objections(user),
                    }
                )
            )
            return
        if normalize_email(confirm) != email:
            msg = "--confirm does not match the email address. No changes were made."
            raise CommandError(msg)

        user_id = user.id
        objections = account_deletion_objections(user)
        accepted = self._accept(user, objections, options)
        removed = delete_account(user, accepted=accepted)
        self.stdout.write(
            json.dumps(
                {
                    "email": email,
                    "user_id": user_id,
                    "deleted": True,
                    "objections": objections,
                    "removed": removed,
                }
            )
        )

    def _accept(self, user, objections: dict[str, list[str]], options) -> list[str]:
        """The objections to go ahead despite, on record before anything goes."""
        said = [f"{app}: {text}" for app, texts in objections.items() for text in texts]
        if not said:
            return []
        if not options["despite_objections"]:
            msg = (
                f"An app objects. No changes were made.\n  {'\n  '.join(said)}\n"
                "To delete the account all the same, add: "
                "--despite-objections --by STAFF_EMAIL"
            )
            raise CommandError(msg)
        by = normalize_email(options["by"] or "")
        staff = get_user_model().objects.filter(email__iexact=by, is_staff=True).first()
        if staff is None:
            msg = "--by has to name a member of staff. No changes were made."
            raise CommandError(msg)
        LogEntry.objects.create(
            user=staff,
            content_type=ContentType.objects.get_for_model(user),
            object_id=str(user.pk),
            object_repr=f"Account {user.pk}",
            action_flag=DELETION,
            change_message=f"Deletion ordered despite: {' | '.join(said)}",
        )
        return [text for texts in objections.values() for text in texts]
