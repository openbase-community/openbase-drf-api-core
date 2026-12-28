"""Keep what people send out of error reports.

An error report is for finding a bug, not for reading someone's data. The SDK
attaches request bodies (up to 10,000 bytes by default), query strings and all
but a few headers, so a report could hold a prompt, a recording, a document or
a working sign-in. ``init_sentry`` turns bodies off at the source; this module
lists the little a report may say about a request and removes the rest, so a
new header or a new SDK default stays out until someone adds it here.

What it cannot see is content that code itself puts in an exception message
or a log line. Do not do that.
"""

import re

REPORTED_REQUEST_HEADERS = frozenset(
    {"accept", "content-length", "content-type", "host", "user-agent"}
)

REMOVED = "[removed]"

# Signed tokens and one-time keys travel in some paths. Public ids and UUIDs
# (36 characters) are shorter and stay, because they help find the bug.
_LONG_PATH_SEGMENT = re.compile(r"[^/?#]{41,}")

# Postgres explains a refusal with the values of the row it refused, on lines
# of their own after the message. The second form is a message that was
# rendered into JSON or a repr on its way into a log line.
_DATABASE_ROW_VALUES = re.compile(r"(?:\n|\\n)(?:DETAIL|CONTEXT):.*", re.DOTALL)

# An outgoing request's address without its query is enough to say what failed.
_OUTGOING_QUERY_KEYS = ("http.query", "http.fragment")


def remove_user_content(event):
    """Remove from an event, in place, whatever a person sent or stored."""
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
    headers = {
        name: value
        for name, value in (request.get("headers") or {}).items()
        if name.lower() in REPORTED_REQUEST_HEADERS
    }
    if headers:
        reported["headers"] = headers
    return reported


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
