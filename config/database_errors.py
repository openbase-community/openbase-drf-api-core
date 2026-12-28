"""Say what a database refused without quoting the row it refused.

Postgres explains a refusal with the values involved, in three places:

* on lines of their own after the message (``DETAIL``, ``CONTEXT``, ``QUERY``),
* in an excerpt of the statement (``LINE 1: ...``),
* for a value of the wrong kind, in the message itself
  (``invalid input syntax for type integer: "the value"``).

Those values are what somebody stored, so they do not belong in a log line or
an error report. The message, the names of the column, table and constraint,
and the traceback stay, because they are what finds the bug.

Every place an error leaves the process uses this module: the log formatter
(``config.logging``), error reports (``config.sentry_privacy``) and the
traceback of a management command (``manage.py``).
"""

import re
import sys
import traceback

from config.credentials import REMOVED

# A line break, as it is or as it looks in a repr or in JSON.
_BREAK = r"(?:\n|\\n)"

# A rendered traceback can go on after the text of an error; what follows is
# not part of the error and stays.
_END_OF_ERROR = (
    rf"(?={_BREAK}[ |]*{_BREAK}[ |]*"
    r"(?:The above exception was the direct cause|During handling of the above)"
    r"|\n[ |]*\+-|\Z)"
)

_EXPLANATION = re.compile(
    rf"{_BREAK}[ |]*(?:LINE \d+|DETAIL|QUERY|CONTEXT):.*?{_END_OF_ERROR}", re.DOTALL
)

# The messages that quote a value. Other messages quote the names of columns
# and tables, which are worth keeping. Every repetition here is bounded or runs
# to its match, so the time stays proportional to the length of the line.
_QUOTED_VALUE = re.compile(
    r"(?P<before>invalid input syntax for type [^:\n\\]{1,100}: "
    r"|invalid input value for enum [^:\n\\]{1,200}: "
    r"|value out of range: "
    r"|malformed \w{1,30} literal: )"
    rf"\\?\".*?(?:\\?\"(?=[')\]}}]*,?(?:{_BREAK}|\Z))|{_END_OF_ERROR})",
    re.DOTALL,
)
_QUOTED_NUMBER = re.compile(r"\bvalue \\?\"[^\"\n]*\"(?= is out of range)")

_START_OF_EXPLANATION = re.compile(r"\n(?:LINE \d+|DETAIL|HINT|QUERY|CONTEXT):")


def without_row_values(value, error=None):
    """Return ``value``, a text or a structure of texts, without row values.

    ``error`` is the exception the text is about, when there is one. It says
    exactly which words are the database's, whatever the values look like.
    """
    return _clean(value, _replacements(error))


def print_uncaught_error(error_type, error, error_traceback):
    """A ``sys.excepthook`` that prints the usual traceback without row values."""
    text = "".join(traceback.format_exception(error_type, error, error_traceback))
    sys.stderr.write(without_row_values(text, error))


def _clean(value, replacements):
    if isinstance(value, BaseException):
        # Loggers render an exception given as a field with repr().
        return _clean(repr(value), [*replacements, *_replacements(value)])
    if isinstance(value, str):
        for pattern, message in replacements:
            value = pattern.sub(lambda _, message=message: message, value)
        value = _EXPLANATION.sub("", value)
        value = _QUOTED_VALUE.sub(rf"\g<before>{REMOVED}", value)
        return _QUOTED_NUMBER.sub(f"value {REMOVED}", value)
    if isinstance(value, dict):
        return {key: _clean(item, replacements) for key, item in value.items()}
    if type(value) in (list, tuple):
        return type(value)(_clean(item, replacements) for item in value)
    return value


def _replacements(error):
    """Pairs of what each database error in the chain says and may say."""
    replacements = []
    for database_error in _database_errors(error):
        text = str(database_error)
        message = _message(database_error, text)
        if message == text:
            continue
        # Inside an exception group every line of the text is indented.
        lines = r"\n[ |]*".join(re.escape(line) for line in text.split("\n"))
        in_repr = re.escape(repr(text)[1:-1])
        replacements.append((re.compile(f"{lines}|{in_repr}"), message))
    return replacements


def _message(error, text):
    message = _START_OF_EXPLANATION.split(text, maxsplit=1)[0]
    if _is_a(error, "DataError"):
        message = re.sub(r'"(?:.*"|.*)', REMOVED, message, count=1, flags=re.DOTALL)
    return message


def _database_errors(error):
    found, seen, waiting = [], set(), [error]
    while waiting:
        error = waiting.pop()
        if error is None or id(error) in seen:
            continue
        seen.add(id(error))
        if _is_a(error, "DatabaseError"):
            found.append(error)
        waiting += [error.__cause__, error.__context__]
        if isinstance(error, BaseExceptionGroup):
            waiting += error.exceptions
    return found


def _is_a(error, name):
    # Django's and the driver's own classes carry the names PEP 249 gives them.
    return any(kind.__name__ == name for kind in type(error).__mro__)
