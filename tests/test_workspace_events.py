"""Workspace events, subscribed to with a FastMCP client against a fake Google.

Each test stands up the events extension on a bare ``FastMCP``, connects a
client in memory, and polls the way a real subscriber does: once with no
cursor to learn the position, then again from it. Google is a recorder that
answers ``service.users().history().list(...)`` style chains, so the tests
also see exactly which upstream query a subscription's arguments produced.

    No client that we use can hear these yet,
    so here a small one listens in their stead:
    it asks, it keeps its place, it does not forget,
    and proves the page was turned, not just re-read.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Callable

import httplib2
import pytest
from fastmcp import Client, FastMCP
from fastmcp_events import EventsClientExtension, list_events, poll_events_mcp
from fastmcp_events._constants import FORBIDDEN, NOT_FOUND
from googleapiclient.errors import HttpError
from mcp.shared.exceptions import MCPError

from tools import events_extension
from tools.events_extension import (
    ensure_events_extension,
    setup_workspace_events,
    subscriber_email,
)

SETTINGS = SimpleNamespace(
    enable_events=True,
    events_poll_interval_seconds=30,
    events_webhooks_enabled=False,
    events_webhooks_allow_private=False,
)


def http_error(status: int, reason: str | None = None) -> HttpError:
    errors = [{"reason": reason}] if reason else []
    body = json.dumps({"error": {"message": "nope", "errors": errors}})
    return HttpError(httplib2.Response({"status": status}), body.encode())


class FakeGoogle:
    """A Google API client whose methods are answered by ``handlers``.

    ``handlers`` maps a dotted path (``"users.history.list"``) to a function of
    the call's keyword arguments. It returns the response, or raises.
    """

    def __init__(self, handlers: dict[str, Callable[..., Any]]):
        self.handlers = handlers
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        return _Path(self, (name,))

    def asked(self, path: str) -> list[dict[str, Any]]:
        return [kwargs for called, kwargs in self.calls if called == path]


class _Path:
    def __init__(self, google: FakeGoogle, path: tuple[str, ...]):
        self._google, self._path = google, path

    def __getattr__(self, name: str) -> Any:
        return _Path(self._google, (*self._path, name))

    def __call__(self, **kwargs: Any) -> Any:
        path = ".".join(self._path)
        handler = self._google.handlers.get(path)
        if handler is None:
            return self  # a resource accessor such as users() or history()
        google = self._google

        class Request:
            def execute(self, num_retries: int = 0) -> Any:
                google.calls.append((path, kwargs))
                return handler(**kwargs)

        return Request()


@pytest.fixture
def serve(monkeypatch):
    """Serve events over *google* and return a connected-client factory."""

    def _serve(google: FakeGoogle, mode: str = "auto") -> Client:
        async def as_user() -> str:
            return "user@example.com"

        async def get_service(service_type: str, user_email: str) -> FakeGoogle:
            assert user_email == "user@example.com"
            return google

        monkeypatch.setattr(events_extension, "subscriber_email", as_user)
        monkeypatch.setattr("auth.service_helpers.get_service", get_service)
        mcp = FastMCP("events-test")
        assert setup_workspace_events(mcp, SETTINGS, authenticated=False) is not None
        return Client(mcp, mode=mode, extensions=[EventsClientExtension()])

    return _serve


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_events_are_off_unless_enabled():
    off = SimpleNamespace(enable_events=False)

    assert ensure_events_extension(FastMCP("t"), off, authenticated=True) is None


async def test_a_handshake_era_connection_cannot_subscribe(serve):
    # Events are negotiated per request (MCP 2026-07-28); a client that
    # connects with the older initialize handshake is told so, client-side.
    async with serve(FakeGoogle({}), "legacy") as client:
        with pytest.raises(RuntimeError, match="modern MCP connection"):
            await list_events(client)


async def test_every_service_lists_its_event_types(serve):
    async with serve(FakeGoogle({})) as client:
        offered = {event.name: event for event in await list_events(client)}

    assert set(offered) == {
        "gmail.message_added",
        "drive.file_changed",
        "calendar.event_changed",
        "forms.response_submitted",
    }
    for event in offered.values():
        assert {"poll", "push"} <= set(event.delivery)
        assert event.description
    # Subscription arguments come from for_subscription's signature.
    added = offered["gmail.message_added"].input_schema["properties"]
    assert added["label"]["default"] == "INBOX"
    assert offered["forms.response_submitted"].input_schema["required"] == ["form_id"]


async def test_webhooks_need_an_authenticated_server(serve, monkeypatch):
    monkeypatch.setattr(SETTINGS, "events_webhooks_enabled", True)

    async with serve(FakeGoogle({})) as client:
        offered = await list_events(client)

    assert all("webhook" not in event.delivery for event in offered)


def test_webhook_deliveries_can_trust_an_extra_ca():
    import ssl

    import certifi

    assert events_extension._trusting("") is None
    assert isinstance(events_extension._trusting(certifi.where()), ssl.SSLContext)


# ---------------------------------------------------------------------------
# Who a subscription reads as
# ---------------------------------------------------------------------------


def _identity(monkeypatch, *, email=None, principal=None, shared=False, server=None):
    async def server_account():
        return server

    monkeypatch.setattr("auth.user_state.principal_email", lambda: email)
    monkeypatch.setattr("auth.user_state.principal_id", lambda: principal)
    monkeypatch.setattr("auth.user_state.is_shared_key", lambda: shared)
    monkeypatch.setattr("auth.context.get_user_email_context", server_account)


async def test_a_token_that_names_a_user_reads_that_user(monkeypatch):
    _identity(monkeypatch, email="me@example.com", server="other@example.com")

    assert await subscriber_email() == "me@example.com"


@pytest.mark.parametrize(
    "principal, shared",
    [(None, False), ("apikey:shared", True)],
    ids=["no token", "shared key"],
)
async def test_without_a_per_user_identity_the_server_account_is_read(
    monkeypatch, principal, shared
):
    _identity(monkeypatch, principal=principal, shared=shared, server="Me@Example.com")

    assert await subscriber_email() == "me@example.com"


async def test_a_token_without_an_email_never_reads_the_server_account(monkeypatch):
    _identity(monkeypatch, principal="sub:github-123", server="owner@example.com")

    with pytest.raises(MCPError) as refused:
        await subscriber_email()

    assert refused.value.code == FORBIDDEN


# ---------------------------------------------------------------------------
# Gmail
# ---------------------------------------------------------------------------


def _mailbox(history: dict[str, Any], *, messages: dict[str, dict] | None = None):
    def get_message(userId, id, format, metadataHeaders):
        if id not in (messages or {}):
            raise http_error(404)
        return messages[id]

    return FakeGoogle(
        {
            "users.getProfile": lambda userId: {"historyId": "900"},
            "users.labels.list": lambda userId: _LABELS,
            "users.history.list": lambda **kwargs: history,
            "users.messages.get": get_message,
        }
    )


_LABELS = {
    "labels": [
        {"id": "INBOX", "name": "INBOX", "type": "system"},
        {"id": "STARRED", "name": "STARRED", "type": "system"},
        {"id": "Label_7", "name": "Kids Medical", "type": "user"},
    ]
}


_INVOICE = {
    "labelIds": ["INBOX", "UNREAD"],
    "snippet": "Your invoice is attached",
    "internalDate": "1796529600000",
    "payload": {
        "headers": [
            {"name": "From", "value": "Billing Team <Billing@Example.com>"},
            {"name": "Subject", "value": "Invoice 42"},
        ]
    },
}
_ADDED = {
    "historyId": "120",
    "history": [
        {"id": "101", "messagesAdded": [{"message": {"id": "m1", "threadId": "t1"}}]},
        {"id": "105", "messagesAdded": [{"message": {"id": "m2", "threadId": "t2"}}]},
    ],
}


async def test_subscribing_to_mail_starts_from_the_mailbox_position(serve):
    google = _mailbox(_ADDED)

    async with serve(google) as client:
        first = await poll_events_mcp(client, "gmail.message_added")

    assert (first.events, first.cursor) == ([], "900")
    assert google.asked("users.history.list") == []


async def test_new_mail_is_read_from_history_after_the_cursor(serve):
    google = _mailbox(_ADDED, messages={"m1": _INVOICE})

    async with serve(google) as client:
        batch = await poll_events_mcp(client, "gmail.message_added", cursor="100")

    (asked,) = google.asked("users.history.list")
    assert asked["startHistoryId"] == "100"
    assert asked["historyTypes"] == ["messageAdded", "labelAdded"]
    assert asked["labelId"] == "INBOX"  # the label is Gmail's filter to apply
    assert batch.cursor == "120" and not batch.has_more
    invoice, gone = batch.events
    assert invoice.event_id == "101:m1:arrived"
    assert invoice.data["reason"] == "arrived"
    assert invoice.data["sender"] == "billing@example.com"
    assert invoice.data["sender_name"] == "Billing Team"
    assert invoice.data["subject"] == "Invoice 42"
    assert invoice.data["label_ids"] == ["INBOX", "UNREAD"]
    # m2 was deleted before it could be described: still an event, without content.
    assert gone.data["message_id"] == "m2" and gone.data["sender"] is None


@pytest.mark.parametrize(
    "sender, delivered",
    [("billing@example.com", 1), ("example.com", 1), ("@other.org", 0)],
)
async def test_mail_can_be_narrowed_to_a_sender_or_domain(serve, sender, delivered):
    google = _mailbox(_ADDED, messages={"m1": _INVOICE})

    async with serve(google) as client:
        batch = await poll_events_mcp(
            client, "gmail.message_added", {"sender": sender}, cursor="100"
        )

    assert len(batch.events) == delivered
    assert batch.cursor == "120"  # a skipped event still moves the cursor


async def test_mail_without_content_costs_no_extra_requests(serve):
    google = _mailbox(_ADDED, messages={"m1": _INVOICE})

    async with serve(google) as client:
        batch = await poll_events_mcp(
            client,
            "gmail.message_added",
            {"include_content": False, "label": None},
            cursor="100",
        )

    assert google.asked("users.messages.get") == []
    # No label to come under: new messages only, and no label to look up.
    (asked,) = google.asked("users.history.list")
    assert (asked["labelId"], asked["historyTypes"]) == (None, ["messageAdded"])
    assert google.asked("users.labels.list") == []
    assert [event.data["subject"] for event in batch.events] == [None, None]


async def test_a_mail_backlog_is_paged_at_a_history_record(serve):
    google = _mailbox(_ADDED)

    async with serve(google) as client:
        batch = await poll_events_mcp(
            client, "gmail.message_added", cursor="100", max_events=1
        )

    assert [event.data["message_id"] for event in batch.events] == ["m1"]
    assert batch.has_more and batch.cursor == "101"


async def test_a_cursor_gmail_has_forgotten_restarts_and_says_so(serve):
    def forgotten(**kwargs):
        raise http_error(404)

    google = _mailbox(_ADDED)
    google.handlers["users.history.list"] = forgotten

    async with serve(google) as client:
        batch = await poll_events_mcp(client, "gmail.message_added", cursor="1")

    assert batch.truncated and batch.events == [] and batch.cursor == "900"


# Label_7 is "Kids Medical". m3 arrives with it (a Gmail filter put it on); m1
# was already in the mailbox, is starred, and is then filed under it by hand.
_FILED_M1 = {"id": "m1", "threadId": "t1", "labelIds": ["Label_7", "STARRED"]}
_FILED = {
    "historyId": "210",
    "history": [
        {
            "id": "201",
            "messagesAdded": [
                {"message": {"id": "m3", "threadId": "t3", "labelIds": ["Label_7"]}}
            ],
        },
        {
            "id": "204",
            "labelsAdded": [{"message": _FILED_M1, "labelIds": ["STARRED"]}],
            "labelsRemoved": [{"message": _FILED_M1, "labelIds": ["UNREAD"]}],
        },
        {"id": "205", "labelsAdded": [{"message": _FILED_M1, "labelIds": ["Label_7"]}]},
    ],
}


@pytest.mark.parametrize("label", ["Kids Medical", "kids medical", "Label_7"])
async def test_a_label_is_the_criterion_by_name_or_by_id(serve, label):
    google = _mailbox(_FILED, messages={"m1": _INVOICE})

    async with serve(google) as client:
        first = await poll_events_mcp(client, "gmail.message_added", {"label": label})
        batch = await poll_events_mcp(
            client, "gmail.message_added", {"label": label}, cursor=first.cursor
        )

    (asked,) = google.asked("users.history.list")
    assert asked["labelId"] == "Label_7"
    assert asked["historyTypes"] == ["messageAdded", "labelAdded"]
    # Arriving with the label and being given it later are both events; the
    # star and the read mark on a message that has the label are not.
    assert [event.event_id for event in batch.events] == [
        "201:m3:arrived",
        "205:m1:labelled",
    ]
    filed = batch.events[1]
    assert filed.data["reason"] == "labelled"
    assert filed.data["subject"] == "Invoice 42"
    assert filed.data["label_ids"] == ["INBOX", "UNREAD"]


async def test_an_old_message_newly_labelled_is_not_too_old(serve):
    # A message's date is its arrival, so max_age_ms drops old arrivals (m3)
    # but cannot be held against a message that was labelled just now (m1).
    google = _mailbox(_FILED, messages={"m1": _INVOICE, "m3": _INVOICE})

    async with serve(google) as client:
        batch = await poll_events_mcp(
            client,
            "gmail.message_added",
            {"label": "Kids Medical"},
            cursor="200",
            max_age_ms=60_000,
        )

    assert [event.event_id for event in batch.events] == ["205:m1:labelled"]
    # Undated by the reader, so the extension stamps it with the time of the read.
    assert batch.events[0].timestamp > "2026-12-10"
    assert batch.truncated


async def test_a_label_the_mailbox_does_not_have_ends_the_subscription(serve):
    google = _mailbox(_FILED)

    async with serve(google) as client:
        with pytest.raises(MCPError) as missing:
            await poll_events_mcp(client, "gmail.message_added", {"label": "Dental"})

    assert missing.value.code == NOT_FOUND
    assert google.asked("users.getProfile") == []  # no cursor was handed out


# ---------------------------------------------------------------------------
# Drive
# ---------------------------------------------------------------------------


def _sheet(file_id: str, folder: str) -> dict[str, Any]:
    return {
        "changeType": "file",
        "time": "2026-12-06T10:00:00.000Z",
        "fileId": file_id,
        "file": {
            "id": file_id,
            "name": "Budget",
            "mimeType": "application/vnd.google-apps.spreadsheet",
            "parents": [folder],
            "lastModifyingUser": {"emailAddress": "ana@example.com"},
        },
    }


_CHANGES = {
    "newStartPageToken": "58",
    "changes": [
        _sheet("f1", "folderA"),
        _sheet("f2", "folderB"),
        {
            "changeType": "file",
            "time": "2026-12-06T10:05:00.000Z",
            "fileId": "f3",
            "removed": True,
        },
        {"changeType": "drive", "time": "2026-12-06T10:06:00.000Z", "driveId": "d1"},
    ],
}


def _drive(page: dict[str, Any]) -> FakeGoogle:
    return FakeGoogle(
        {
            "changes.getStartPageToken": lambda **kwargs: {"startPageToken": "50"},
            "changes.list": lambda **kwargs: page,
        }
    )


async def test_drive_changes_follow_the_page_token(serve):
    google = _drive(_CHANGES)

    async with serve(google) as client:
        first = await poll_events_mcp(client, "drive.file_changed")
        batch = await poll_events_mcp(client, "drive.file_changed", cursor=first.cursor)

    assert (first.events, first.cursor) == ([], "50")
    assert google.asked("changes.list")[0]["pageToken"] == "50"
    assert [e.data["file_id"] for e in batch.events] == ["f1", "f2", "f3"]
    assert batch.events[0].data["modified_by"] == "ana@example.com"
    assert batch.events[2].data["removed"] and batch.events[2].data["name"] is None
    assert batch.cursor == "58" and not batch.has_more


async def test_drive_changes_can_be_narrowed_to_a_folder_or_file(serve):
    google = _drive({**_CHANGES, "nextPageToken": "51"})

    async with serve(google) as client:
        in_folder = await poll_events_mcp(
            client, "drive.file_changed", {"folder_id": "folderA"}, cursor="50"
        )
        one_file = await poll_events_mcp(
            client, "drive.file_changed", {"file_id": "f3"}, cursor="50"
        )

    assert [e.data["file_id"] for e in in_folder.events] == ["f1"]
    assert [e.data["removed"] for e in one_file.events] == [True]
    # More pages of changes: resume at the next page, and say there is more.
    assert in_folder.cursor == "51" and in_folder.has_more


# ---------------------------------------------------------------------------
# Calendar
# ---------------------------------------------------------------------------


def _calendar(sync_page: Callable[..., dict[str, Any]]) -> FakeGoogle:
    full_list = iter([{"nextPageToken": "p2"}, {"nextSyncToken": "S1"}])

    def list_events_(**kwargs):
        if "syncToken" in kwargs and kwargs["syncToken"]:
            return sync_page(**kwargs)
        return next(full_list)

    return FakeGoogle({"events.list": list_events_})


def _standup(**kwargs) -> dict[str, Any]:
    return {
        "nextSyncToken": "S2",
        "items": [
            {
                "id": "e1",
                "etag": '"111"',
                "status": "confirmed",
                "summary": "Standup",
                "start": {"dateTime": "2026-12-07T09:00:00Z"},
                "end": {"dateTime": "2026-12-07T09:15:00Z"},
                "updated": "2026-12-06T10:00:00.000Z",
                "organizer": {"email": "ana@example.com"},
            },
            {"id": "e2", "etag": '"112"', "status": "cancelled"},
        ],
    }


async def test_calendar_changes_follow_the_sync_token(serve):
    google = _calendar(_standup)

    async with serve(google) as client:
        first = await poll_events_mcp(
            client, "calendar.event_changed", {"calendar_id": "team@example.com"}
        )
        batch = await poll_events_mcp(
            client,
            "calendar.event_changed",
            {"calendar_id": "team@example.com"},
            cursor=first.cursor,
        )

    # Subscribing walked the whole calendar for its token, fetching tokens only.
    walk, _, sync = google.asked("events.list")
    assert walk["fields"] == "nextPageToken,nextSyncToken"
    assert json.loads(first.cursor) == {"sync": "S1"}
    assert sync["calendarId"] == "team@example.com" and sync["syncToken"] == "S1"
    standup, cancelled = batch.events
    assert standup.data["start"] == "2026-12-07T09:00:00Z"
    assert standup.event_id == "team@example.com:e1:111"
    assert cancelled.data["status"] == "cancelled" and cancelled.data["summary"] is None
    assert json.loads(batch.cursor) == {"sync": "S2"}


async def test_a_long_calendar_sync_resumes_mid_page_and_filters_by_status(serve):
    def first_of_two(**kwargs):
        return {**_standup(), "nextSyncToken": None, "nextPageToken": "P9"}

    google = _calendar(first_of_two)

    async with serve(google) as client:
        batch = await poll_events_mcp(
            client,
            "calendar.event_changed",
            {"status": "cancelled"},
            cursor=json.dumps({"sync": "S1"}),
        )

    assert [e.data["event_id"] for e in batch.events] == ["e2"]
    assert batch.has_more and json.loads(batch.cursor) == {"sync": "S1", "page": "P9"}


async def test_an_expired_calendar_token_restarts_and_says_so(serve):
    def expired(**kwargs):
        raise http_error(410)

    google = _calendar(expired)

    async with serve(google) as client:
        batch = await poll_events_mcp(
            client, "calendar.event_changed", cursor=json.dumps({"sync": "old"})
        )

    assert batch.truncated and batch.events == []
    assert json.loads(batch.cursor) == {"sync": "S1"}


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------


def _response(response_id: str, submitted: str) -> dict[str, Any]:
    return {
        "responseId": response_id,
        "createTime": "2026-12-06T09:00:00Z",
        "lastSubmittedTime": submitted,
        "respondentEmail": "ana@example.com",
        "answers": {"q1": {"textAnswers": {"answers": [{"value": "Yes"}]}}},
    }


def _form(responses: list[dict[str, Any]]) -> FakeGoogle:
    return FakeGoogle({"forms.responses.list": lambda **kw: {"responses": responses}})


async def test_form_responses_are_listed_after_the_last_one_seen(serve):
    # Out of order, and differing in fractional digits, as Forms returns them.
    google = _form(
        [
            _response("r2", "2026-12-06T10:00:01.5Z"),
            _response("r1", "2026-12-06T10:00:01Z"),
        ]
    )
    since = "2026-12-06T09:00:00.000000Z"

    async with serve(google) as client:
        batch = await poll_events_mcp(
            client, "forms.response_submitted", {"form_id": "F1"}, cursor=since
        )
        with_answers = await poll_events_mcp(
            client,
            "forms.response_submitted",
            {"form_id": "F1", "include_answers": True},
            cursor=since,
        )

    asked = google.asked("forms.responses.list")[0]
    assert asked["formId"] == "F1" and asked["filter"] == f"timestamp > {since}"
    assert [e.data["response_id"] for e in batch.events] == ["r1", "r2"]
    assert batch.cursor == "2026-12-06T10:00:01.5Z"
    assert batch.events[0].data["answers"] is None
    assert with_answers.events[0].data["answers"] == {"q1": ["Yes"]}


async def test_a_form_backlog_is_never_cut_between_simultaneous_responses(serve):
    same = "2026-12-06T10:00:01Z"
    google = _form(
        [
            _response("r1", same),
            _response("r2", same),
            _response("r3", "2026-12-06T10:00:02Z"),
        ]
    )

    async with serve(google) as client:
        batch = await poll_events_mcp(
            client,
            "forms.response_submitted",
            {"form_id": "F1"},
            cursor="2026-12-06T09:00:00Z",
            max_events=1,
        )

    assert [e.data["response_id"] for e in batch.events] == ["r1", "r2"]
    assert batch.has_more and batch.cursor == same


async def test_subscribing_to_a_form_proves_access_first(serve):
    def refused(**kwargs):
        raise http_error(403, "forbidden")

    google = FakeGoogle({"forms.responses.list": refused})

    async with serve(google) as client:
        with pytest.raises(MCPError) as error:
            await poll_events_mcp(client, "forms.response_submitted", {"form_id": "F1"})

    assert error.value.code == FORBIDDEN


# ---------------------------------------------------------------------------
# What Google's errors do to a subscription
# ---------------------------------------------------------------------------


async def test_a_missing_calendar_ends_the_subscription(serve):
    def missing(**kwargs):
        raise http_error(404)

    async with serve(FakeGoogle({"events.list": missing})) as client:
        with pytest.raises(MCPError) as error:
            await poll_events_mcp(
                client, "calendar.event_changed", {"calendar_id": "nope"}
            )

    assert error.value.code == NOT_FOUND


async def test_a_rate_limit_does_not_end_the_subscription(serve):
    def slow_down(**kwargs):
        raise http_error(403, "userRateLimitExceeded")

    google = _drive(_CHANGES)
    google.handlers["changes.list"] = slow_down

    async with serve(google) as client:
        with pytest.raises(MCPError) as error:
            await poll_events_mcp(client, "drive.file_changed", cursor="50")

    # Forbidden and NotFound terminate an open stream; anything else is retried.
    assert error.value.code not in (FORBIDDEN, NOT_FOUND)
