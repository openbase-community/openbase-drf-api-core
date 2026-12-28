"""What Postgres quotes when it refuses something stays out of every log."""

import io
import json
import logging
import subprocess
import sys
import time

import pytest
import structlog
from django.conf import settings
from django.db import DatabaseError, connection, transaction

from config.credentials import REMOVED
from config.database_errors import without_row_values
from config.logging import get_structlog_renderer

VALUE = "kept4me"
LINES = f'{VALUE}\nDETAIL: more of {VALUE}\n\n"quoted", {VALUE}'
TABLE = (
    "create temp table refusals "
    "(a text not null, b text not null, n int, j jsonb, d date, u text unique)"
)

# A refused statement, its values, and what the log may say about it.
REFUSALS = {
    "not null": (
        "insert into refusals (a) values (%s)",
        [LINES],
        'null value in column "b" of relation "refusals" violates not-null constraint',
    ),
    "unique": (
        "insert into refusals (a, b, u) values ('', '', %s), ('', '', %s)",
        [VALUE, VALUE],
        'duplicate key value violates unique constraint "refusals_u_key"',
    ),
    "wrong kind": (
        "insert into refusals (a, b, n) values ('', '', %s)",
        [VALUE],
        f"invalid input syntax for type integer: {REMOVED}",
    ),
    "wrong kind, several lines": (
        "insert into refusals (a, b, n) values ('', '', %s)",
        [LINES],
        f"invalid input syntax for type integer: {REMOVED}",
    ),
    "number too large": (
        "select %s::int as kept4me",
        ["98765432109876"],
        f"value {REMOVED} is out of range for type integer",
    ),
    "json": (
        "insert into refusals (a, b, j) values ('', '', %s::jsonb)",
        [f'{{"k": {VALUE}'],
        "invalid input syntax for type json",
    ),
    "statement excerpt": (
        "select nope from refusals where a = %s",
        [VALUE],
        'column "nope" does not exist',
    ),
}


def _refuse(statement, values):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(statement, values)


@pytest.fixture(params=REFUSALS)
def refusal(request, db):
    """A real refusal by Postgres, and what a log may say about it."""
    statement, values, said = REFUSALS[request.param]
    with connection.cursor() as cursor:
        cursor.execute(TABLE)
    with pytest.raises(DatabaseError) as raised:
        _refuse(statement, values)
    assert VALUE in str(raised.value)
    return raised.value, said


@pytest.fixture(params=[False, True], ids=["production", "debug"])
def log(request):
    """What the log handler of production, or of a debug server, writes."""
    # The settings' own formatter. Building a new logging configuration here
    # would reconfigure structlog for every test that runs after this one.
    formatter = settings.LOGGING["formatters"]["structlog"]
    handler = logging.StreamHandler(io.StringIO())
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processors=[
                *formatter["processors"][:-1],
                get_structlog_renderer(debug=request.param),
            ],
            foreign_pre_chain=formatter["foreign_pre_chain"],
        )
    )
    logger = logging.getLogger("a.library")
    logger.addHandler(handler)
    logger.propagate = False
    logger.setLevel(logging.INFO)
    yield handler.stream
    logger.removeHandler(handler)
    logger.propagate = True


def _wrapped(error):
    """The error as code passes it on: quoted in another one, in a group."""
    try:
        try:
            raise error
        except DatabaseError as caught:
            msg = f"could not save: {caught}"
            raise RuntimeError(msg) from caught
    except RuntimeError as outer:
        return ExceptionGroup("several", [outer, ValueError("another problem")])


LOGGERS = {
    "traceback": lambda log, error: log.error("failed", exc_info=error),
    # How a task runner reports a failed task.
    "message and traceback": lambda log, error: log.error(
        "failed: %s", error, exc_info=error
    ),
    "message only": lambda log, error: log.warning("failed: %s", error),
    "repr": lambda log, error: log.warning("failed: %r", error),
    "text as a field": lambda log, error: log.warning(
        "failed", extra={"error": str(error)}
    ),
    "error as a field": lambda log, error: log.warning(
        "failed", extra={"problem": {"errors": [error]}}
    ),
    "wrapped, in a group": lambda log, error: log.error(
        "failed", exc_info=_wrapped(error)
    ),
}


@pytest.mark.parametrize("how", LOGGERS)
def test_a_refusal_is_logged_without_the_row(log, refusal, how):
    error, said = refusal
    LOGGERS[how](logging.getLogger("a.library"), error)

    line = log.getvalue()
    assert VALUE not in line
    assert "98765432109876" not in line
    assert said in line.replace('\\"', '"')
    if "traceback" in how or "group" in how:
        assert "Traceback (most recent call last)" in line
        assert "in _refuse" in line
    if "group" in how:
        assert "The above exception was the direct cause" in line
        assert "another problem" in line


def test_the_apps_own_logger_is_covered(log, refusal):
    error, said = refusal
    try:
        raise error
    except DatabaseError:
        structlog.wrap_logger(
            logging.getLogger("a.library"),
            processors=[structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
            wrapper_class=structlog.stdlib.BoundLogger,
        ).exception("failed", error=str(error))

    line = log.getvalue()
    assert VALUE not in line
    assert said in line.replace('\\"', '"')
    assert "in _refuse" in line


def test_an_ordinary_line_is_unchanged(log):
    text = 'It said "hello".\nThe value "x" is fine, in detail: 3.'
    try:
        raise ValueError(text)
    except ValueError:
        logging.getLogger("a.library").exception(
            "It said %s", "hello", extra={"count": 3, "names": ["a", "b"]}
        )

    line = log.getvalue()
    if line.startswith("{"):
        line = json.loads(line)
        assert line["event"] == "It said hello"
        assert line["count"] == 3
        assert line["names"] == ["a", "b"]
        line = line["exception"]
    assert text in line


def test_an_error_that_quotes_a_refusal_as_text_keeps_what_follows():
    text = without_row_values(
        "Traceback\nIntegrityError: refused\n"
        f"DETAIL:  Failing row contains ({VALUE}).\n\n"
        "During handling of the above exception, another exception occurred:\n\n"
        "Traceback\nKeyError: 'k'\n"
    )

    assert VALUE not in text
    assert "During handling of the above exception" in text
    assert text.endswith("KeyError: 'k'\n")


@pytest.mark.parametrize(
    "piece",
    [
        '  File "/app/x.py", line 3, in f\n    value "a" = 1\n',
        'value "',
        "invalid input syntax for type ",
        'invalid input syntax for type integer: "a ',
        "\nDETAIL: x",
        "\n",
    ],
)
def test_a_very_long_line_does_not_hold_up_the_server(piece):
    started = time.process_time()
    without_row_values(piece * (1_000_000 // len(piece)))
    assert time.process_time() - started < 5


def test_the_web_servers_loggers_use_the_same_handler():
    # gunicorn and uvicorn install a handler of their own before the app is
    # loaded, and uvicorn logs an error no view caught with it.
    for name in ("gunicorn.error", "uvicorn.error"):
        assert settings.LOGGING["loggers"][name]["handlers"] == ["console"]
        assert settings.LOGGING["loggers"][name]["propagate"] is False


def test_an_uncaught_error_of_a_command_is_printed_without_the_row():
    script = (
        "import sys\n"
        "from config.database_errors import print_uncaught_error\n"
        "class DatabaseError(Exception): pass\n"
        "class DataError(DatabaseError): pass\n"
        "sys.excepthook = print_uncaught_error\n"
        "raise DataError(sys.argv[1])\n"
    )
    done = subprocess.run(  # noqa: S603 - runs this Python with the text above
        [
            sys.executable,
            "-c",
            script,
            f'invalid input syntax for type integer: "{LINES}"\nLINE 1: {VALUE}',
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 1
    assert "Traceback (most recent call last)" in done.stderr
    assert f"invalid input syntax for type integer: {REMOVED}" in done.stderr
    assert VALUE not in done.stderr
