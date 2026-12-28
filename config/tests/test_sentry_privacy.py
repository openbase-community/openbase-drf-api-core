import asyncio
import json
import logging

import pytest
import sentry_sdk
from django.conf import settings
from django.core.handlers.asgi import ASGIHandler
from django.http import JsonResponse
from django.test import override_settings
from django.urls import path
from sentry_sdk.transport import Transport

from config.sentry import init_sentry
from config.sentry_privacy import REMOVED, remove_user_content

BODY = "what the person wrote"
QUERY = "what-the-person-searched"
SECRETS = {
    "authorization": "Bearer secret-authorization",
    "cookie": "sessionid=secret-cookie",
    "x-session-token": "secret-session-token",
    "x-csrftoken": "secret-csrf",
    "x-some-new-header": "secret-new-header",
}
SIGNED_TOKEN = "eyJpdGVtIjoiODc2MyIsInVzZXIiOjJ9:1xhvpJ:3vX8XjQu_Vj06zfYGijcR3TIvKRtjFo"  # noqa: S105 - signs nothing
ROW_REFUSED = (
    'null value in column "b" of relation "t" violates not-null constraint\n'
    f"DETAIL:  Failing row contains ({BODY}, null)."
)


class ReadsBodyThenBreaksError(Exception):
    pass


async def _breaks(request, token=""):
    # The body has been read, so the SDK could copy it from the request.
    assert BODY.encode() in request.body
    logging.getLogger("config").warning("about to break")
    msg = "it broke"
    raise ReadsBodyThenBreaksError(msg)


async def _refused_by_the_database(request):
    raise ReadsBodyThenBreaksError(ROW_REFUSED)


async def _works(request):
    return JsonResponse({"length": len(request.body)})


urlpatterns = [
    path("breaks/", _breaks),
    path("breaks/<str:token>/", _breaks),
    path("refused/", _refused_by_the_database),
    path("works/", _works),
]


@pytest.fixture
def reports():
    """What production's error reporting would send, by event type."""
    sent = {"event": [], "transaction": []}

    class KeepReports(Transport):
        def capture_envelope(self, envelope):
            for item in envelope.items:
                if item.type in sent:
                    sent[item.type].append(item.payload.json)

    before = sentry_sdk.get_global_scope().client
    with sentry_sdk.isolation_scope():
        init_sentry(
            dsn="https://key@sentry.invalid/1",
            traces_sample_rate=1.0,
            transport=KeepReports,
        )
        yield sent
        sentry_sdk.get_client().close()
        sentry_sdk.get_global_scope().set_client(before)


def _post(request_path, body, content_type):
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        if not messages:
            # The client stays connected and sends nothing more.
            await asyncio.Future()
        return messages.pop()

    async def send(message):
        pass

    scope = {
        "type": "http",
        "http_version": "1.1",
        "scheme": "https",
        "path": request_path,
        "method": "POST",
        "headers": [
            (b"host", b"testserver"),
            (b"user-agent", b"a-client/1.0"),
            (b"content-type", content_type.encode()),
            (b"content-length", str(len(body)).encode()),
            *((name.encode(), value.encode()) for name, value in SECRETS.items()),
        ],
        "query_string": f"q={QUERY}".encode(),
        "server": ("testserver", 443),
        "client": ("203.0.113.9", 50000),
    }
    with override_settings(
        ROOT_URLCONF=__name__,
        MIDDLEWARE=[],
        ALLOWED_HOSTS=["testserver"],
        FORCE_SCRIPT_NAME=None,
    ):
        asyncio.run(asyncio.wait_for(ASGIHandler()(scope, receive, send), 10))


def _without_source_lines(event):
    """The event less its stack frames, which quote this file's own code."""
    event = json.loads(json.dumps(event))
    for exception in (event.get("exception") or {}).get("values", []):
        exception.pop("stacktrace", None)
    return json.dumps(event)


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (json.dumps({"content": BODY}).encode(), "application/json"),
        (f"content={BODY}".encode(), "application/x-www-form-urlencoded"),
        (BODY.encode(), "text/plain"),
        (b"RIFF" + BODY.encode(), "audio/wav"),
    ],
)
def test_a_report_about_a_request_holds_nothing_the_person_sent(
    reports, body, content_type
):
    _post("/breaks/", body, content_type)

    (event,) = reports["event"]
    # It still says what broke and where.
    assert event["exception"]["values"][0]["type"] == "ReadsBodyThenBreaksError"
    assert event["transaction"] == "/breaks/"
    assert event["request"] == {
        "method": "POST",
        "url": "https://testserver/breaks/",
        "headers": {
            "host": "testserver",
            "user-agent": "a-client/1.0",
            "content-type": content_type,
            "content-length": str(len(body)),
        },
    }
    text = _without_source_lines(event)
    for private in (BODY, QUERY, "203.0.113.9", *SECRETS.values()):
        assert private not in text


def test_a_performance_trace_holds_nothing_the_person_sent(reports):
    _post("/works/", json.dumps({"content": BODY}).encode(), "application/json")

    assert reports["event"] == []
    (trace,) = reports["transaction"]
    assert set(trace["request"]) == {"method", "url", "headers"}
    text = json.dumps(trace)
    for private in (BODY, QUERY, *SECRETS.values()):
        assert private not in text


def test_a_signed_token_in_the_path_is_masked(reports):
    _post(f"/breaks/{SIGNED_TOKEN}/", BODY.encode(), "text/plain")

    (event,) = reports["event"]
    assert event["request"]["url"] == f"https://testserver/breaks/{REMOVED}/"
    assert SIGNED_TOKEN not in _without_source_lines(event)


def test_a_database_refusal_does_not_quote_the_row(reports):
    _post("/refused/", b"{}", "application/json")

    (event,) = reports["event"]
    assert event["exception"]["values"][0]["value"] == (
        'null value in column "b" of relation "t" violates not-null constraint'
    )
    assert BODY not in _without_source_lines(event)


def test_a_logged_database_refusal_does_not_quote_the_row(reports):
    # How a task runner reports a failed task.
    error = ReadsBodyThenBreaksError(ROW_REFUSED)
    logging.getLogger("config").warning("first try failed: %s", error)
    logging.getLogger("config").error("task failed: %s", error, exc_info=error)

    (event,) = reports["event"]
    assert "violates not-null constraint" in event["logentry"]["formatted"]
    assert BODY not in _without_source_lines(event)


# The first message is one that only the error's class gives away.
@pytest.mark.parametrize(
    "message", ["time zone", "invalid input syntax for type integer:"]
)
def test_a_refused_value_in_the_message_itself_is_not_quoted(reports, message):
    class DatabaseError(Exception):
        pass

    class DataError(DatabaseError):
        pass

    error = DataError(f"{message} \"{BODY}\"\nLINE 1: select '{BODY}'")
    logging.getLogger("config").error("failed: %s", error, exc_info=error)

    (event,) = reports["event"]
    assert event["exception"]["values"][0]["value"] == f"{message} {REMOVED}"
    assert BODY not in _without_source_lines(event)


def test_ids_and_task_names_stay_because_they_help_find_the_bug():
    uuid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    event = remove_user_content(
        {
            "transaction": "some_app.a_long_module_name.tasks.send_a_long_named_thing",
            "request": {"method": "GET", "url": f"https://h/items/{uuid}/?q={QUERY}"},
        }
    )

    assert event == {
        "transaction": "some_app.a_long_module_name.tasks.send_a_long_named_thing",
        "request": {"method": "GET", "url": f"https://h/items/{uuid}/"},
    }


def test_an_unmatched_path_is_masked_in_the_transaction_name_too():
    event = remove_user_content({"transaction": f"/missing/{SIGNED_TOKEN}/x"})

    assert event["transaction"] == f"/missing/{REMOVED}/x"


def test_an_outgoing_requests_query_is_removed():
    data = {"url": "https://api.example/v1", "http.query": QUERY, "http.fragment": "f"}
    event = remove_user_content(
        {
            "breadcrumbs": {"values": [{"type": "http", "data": dict(data)}]},
            "spans": [{"op": "http.client", "data": dict(data)}],
        }
    )

    kept = {"url": "https://api.example/v1"}
    assert event["breadcrumbs"]["values"][0]["data"] == kept
    assert event["spans"][0]["data"] == kept


def test_an_event_without_a_request_is_left_alone():
    event = {"exception": {"values": [{"type": "ValueError", "value": "no"}]}}

    assert remove_user_content(event) == {
        "exception": {"values": [{"type": "ValueError", "value": "no"}]}
    }


def test_settings_start_reporting_through_init_sentry():
    # The options tested here are production's only if settings use them.
    source = (settings.BASE_DIR / "config" / "settings.py").read_text()

    assert "init_sentry(" in source
    assert "sentry_sdk.init(" not in source
