"""Preview or send the password-retirement notice.

Nothing sends this notice automatically: no migration or deploy step mails
accounts. Run without arguments to check who would receive it (a dry run), and
with ``--send`` to mail them. ``--send`` mails every matching account each time
it runs, so do not use it on a deployment whose accounts were already told.
"""

import json

from django.contrib.auth import get_user_model
from django.core.management import BaseCommand

from users.password_retirement import send_password_retirement_notices


class Command(BaseCommand):
    help = (
        "Mail the password-retirement notice to every active account with a "
        "usable password. Without --send this only reports how many would get it."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--send",
            action="store_true",
            help="Actually send the notices (default: dry run, counts only).",
        )

    def handle(self, *args, **options):
        result = send_password_retirement_notices(
            get_user_model(), dry_run=not options["send"]
        )
        self.stdout.write(json.dumps(result.as_dict()))
