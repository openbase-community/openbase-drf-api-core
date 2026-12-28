#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""

import os
import sys

# Load .env file
try:
    from dotenv import load_dotenv

    # Load .env file from the web directory
    load_dotenv()
except ImportError:
    pass  # python-dotenv not installed


def main():
    """Run administrative tasks."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    try:
        from django.core.management import execute_from_command_line  # noqa: PLC0415
    except ImportError as exc:
        msg = (
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        )
        raise ImportError(
            msg,
        ) from exc
    if not sys.stderr.isatty():
        # Nobody is at a terminal, so an uncaught error ends up in stored logs.
        from config.database_errors import print_uncaught_error  # noqa: PLC0415

        sys.excepthook = print_uncaught_error
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
