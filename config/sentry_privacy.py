"""Keep sign-ins and stored rows out of error reports.

A report keeps the request that failed, because it helps find the bug, but
nothing in it that lets a reader sign in or act for the person who sent it.
The SDK attaches the request body (up to 10,000 bytes by default), the query
string and all but a few headers. The body and the query stay without the
credentials in them (``config.credentials``). Of the headers only the ones
listed here stay, so a new header that carries a credential is out until
someone adds it.

What it cannot see is content that code itself puts in an exception message
or a log line. Do not do that.
"""

import re
from urllib.parse import parse_qsl, urlencode

from config.credentials import REMOVED, without_credentials

REPORTED_REQUEST_HEADERS = frozenset(
    {"accept", "content-length", "content-type", "host", "user-agent"}
)

# Signed tokens and one-time keys travel in some paths. Public ids and UUIDs
# (36 characters) are shorter and stay, because they help find the bug.
_LONG_PATH_SEGMENT = re.compile(r"[^/?#]{41,}")

# Postgres explains a refusal with the values of the row it refused, on lines
# of their own after the message. The second form is a message that was
# rendered into JSON or a repr on its way into a log line.
_DATABASE_ROW_VALUES = re.compile(r"(?:\n|\\n)(?:DETAIL|CONTEXT):.*", re.DOTALL)

# An outgoing request's address without its query is enough to say what failed.
_OUTGOING_QUERY_KEYS = ("http.query", "http.fragment")


def remove_private_content(event):
    """Remove from an event, in place, credentials and the values of stored rows."""
    if "request" in event:
        event["request"] = _reported_request(event["request"] or {})
    transaction = event.get("transaction") or ""
    if transaction.startswith("/"):
        # The route's pattern as a rule, but the path itself when none matched.
        event["transaction"] = _LONG_PATH_SEGMENT.sub(REMOVED, transaction)

    for exception in _values(event.get("exception")):
        _remove_row_values(exception, "value")
    logentry = event.get("logentry") or {}
    for key in ("message", "formatted", "params"):
        _remove_row_values(logentry, key)

    for breadcrumb in _values(event.get("breadcrumbs")):
        _remove_row_values(breadcrumb, "message")
        _remove_outgoing_query(breadcrumb)
    for span in event.get("spans") or []:
        _remove_outgoing_query(span)
    return event


def _reported_request(request):
    reported = {}
    if request.get("method"):
        reported["method"] = request["method"]
    if request.get("url"):
        scheme, separator, rest = request["url"].partition("://")
        host, slash, path = rest.partition("/")
        path = _LONG_PATH_SEGMENT.sub(REMOVED, re.split(r"[?#]", path)[0])
        reported["url"] = f"{scheme}{separator}{host}{slash}{path}"
    if request.get("query_string"):
        reported["query_string"] = _reported_query(request["query_string"])
    if request.get("data"):
        reported["data"] = without_credentials(request["data"])
    headers = {
        name: value
        for name, value in (request.get("headers") or {}).items()
        if name.lower() in REPORTED_REQUEST_HEADERS
    }
    if headers:
        reported["headers"] = headers
    return reported


def _reported_query(query):
    if not isinstance(query, str):
        return without_credentials(query)
    pairs = parse_qsl(query, keep_blank_values=True)
    return urlencode(
        [
            (name, value)
            for pair in pairs
            for name, value in without_credentials(dict([pair])).items()
        ],
        safe="[]",
    )


def _values(interface):
    if isinstance(interface, dict):
        interface = interface.get("values")
    return [value for value in interface or [] if isinstance(value, dict)]


def _remove_row_values(holder, key):
    value = holder.get(key)
    if isinstance(value, str):
        holder[key] = _DATABASE_ROW_VALUES.sub("", value)
    elif isinstance(value, (list, tuple)):
        holder[key] = [
            _DATABASE_ROW_VALUES.sub("", item) if isinstance(item, str) else item
            for item in value
        ]


def _remove_outgoing_query(holder):
    data = holder.get("data")
    if isinstance(data, dict):
        for key in _OUTGOING_QUERY_KEYS:
            data.pop(key, None)
