"""Gmail changes as MCP events, read from the mailbox's own history.

Gmail already keeps a per-mailbox change log (``users.history.list``) addressed
by a ``historyId``. That id is the subscription cursor: each poll asks Gmail for
what happened after it, as the subscriber, and hands back the id to ask from
next time. Nothing is stored here, and no Pub/Sub topic or ``users.watch`` has
to be created or renewed.

One event type, ``gmail.message_added``: a message came under a label. The
label is the criterion for what counts as an event, and it is the subscriber's
to choose, by name or by ID. ``INBOX`` (the default) makes it "mail arrived";
a user label such as "Kids Medical" makes it "mail about that". A message
comes under a label in two ways, and both are events:

- it arrives already carrying the label (``INBOX``, ``SENT``, or a user label
  put on by a Gmail filter at delivery);
- it was in the mailbox and is given the label afterwards, by hand, by a tool
  or by an agent that sorts mail.

A label being renamed, recoloured or taken off a message is not an event.

Known gaps: Gmail keeps roughly a week of history, so an older cursor restarts
from now with ``truncated``. History records carry no timestamp, so a message
labelled after it arrived is stamped with the time it was read, and a client's
``max_age_ms`` is not applied to it. One history record is never split, so a
batch can run a few events over ``max_events``. A label is looked up on every
poll (one ``labels.list``), so a subscription by name ends if the label is
renamed; one by ID does not.

    The mailbox keeps a ledger of its days;
    we only had to learn to turn the page.
    No topic to renew, no watch to raise:
    ask what came after, and remember the place.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parseaddr
from typing import TYPE_CHECKING, Annotated, Any, Callable, Literal, Optional

from googleapiclient.errors import HttpError
from pydantic import BaseModel, Field

from auth.service_helpers import execute_google_api
from tools.events_extension import (
    age_floor,
    batch_limit,
    google_service,
    upstream_error,
)

if TYPE_CHECKING:
    from fastmcp_events import EventBatch, EventPoll, EventsExtension

#: History records asked for per request to Gmail (its maximum is 500).
_HISTORY_PAGE = 500

_LABEL_HELP = (
    "The Gmail label a message must come under to be an event: a label's name "
    "as Gmail shows it ('Kids Medical', 'Family/School'; case is ignored), a "
    "system label (INBOX, SENT, STARRED, UNREAD) or a label ID from "
    "list_gmail_labels. An ID keeps working if the label is renamed. "
    "Null for every new message, whatever its labels."
)


def _sent_by(address: Optional[str], wanted: str) -> bool:
    """Whether *address* is *wanted* (an address) or at it (a domain)."""
    if not address:
        return False
    wanted = wanted.strip().lower()
    if "@" in wanted.lstrip("@"):
        return address == wanted
    return address.rpartition("@")[2] == wanted.lstrip("@")


class GmailMessageAdded(BaseModel):
    """A message came under the subscribed label (INBOX by default; any label by name or ID, such as 'Kids Medical'): it arrived carrying it, or it was already in the mailbox and was given it."""

    message_id: str
    thread_id: str
    reason: Literal["arrived", "labelled"] = Field(
        description="arrived: new to the mailbox. labelled: already there, and just given the subscribed label."
    )
    label_ids: list[str] = Field(description="The message's labels when it was read")
    sender: Optional[str] = Field(description="Address in the From header, lowercased")
    sender_name: Optional[str] = Field(description="Display name in the From header")
    subject: Optional[str]
    snippet: Optional[str]
    history_id: str = Field(description="Gmail history record this came from")

    def for_subscription(
        self,
        label: Annotated[Optional[str], Field(description=_LABEL_HELP)] = "INBOX",
        sender: Annotated[
            Optional[str],
            Field(
                description="Only messages from this address (jane@example.com) or domain (example.com)."
            ),
        ] = None,
        include_content: Annotated[
            bool,
            Field(
                description="False to leave out sender, subject and snippet and deliver IDs and labels only."
            ),
        ] = True,
    ) -> GmailMessageAdded | None:
        # ``label`` is applied by the reader, which asks Gmail for that label only.
        if sender is not None and not _sent_by(self.sender, sender):
            return None
        if not include_content:
            return self.model_copy(
                update={
                    "sender": None,
                    "sender_name": None,
                    "subject": None,
                    "snippet": None,
                }
            )
        return self


# ---------------------------------------------------------------------------
# Reading history
# ---------------------------------------------------------------------------


@dataclass
class _HistoryRead:
    """What one poll found: (history record id, change) pairs and where to resume."""

    cursor: str
    changes: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    has_more: bool = False
    truncated: bool = False


async def _mailbox_position(service: Any) -> str:
    """The mailbox's current history id: the cursor for "from now on"."""
    try:
        profile = await execute_google_api(service.users().getProfile(userId="me"))
    except HttpError as exc:
        raise upstream_error(exc, "the Gmail mailbox") from exc
    return str(profile["historyId"])


async def _read_history(
    service: Any,
    poll: "EventPoll",
    *,
    history_types: list[str],
    label_id: Optional[str],
    changes_of: Callable[[dict[str, Any]], list[dict[str, Any]]],
) -> _HistoryRead:
    """Walk Gmail's history after the poll's cursor, up to the poll's limit."""
    assert poll.cursor is not None
    limit = batch_limit(poll)
    read = _HistoryRead(cursor=poll.cursor)
    page_token: Optional[str] = None
    while True:
        request = (
            service.users()
            .history()
            .list(
                userId="me",
                startHistoryId=poll.cursor,
                historyTypes=history_types,
                labelId=label_id,
                maxResults=_HISTORY_PAGE,
                pageToken=page_token,
            )
        )
        try:
            page = await execute_google_api(request)
        except HttpError as exc:
            if exc.resp.status == 404:
                # The cursor is older than the history Gmail still keeps.
                return _HistoryRead(
                    cursor=await _mailbox_position(service), truncated=True
                )
            raise upstream_error(exc, "the Gmail mailbox history") from exc

        records = page.get("history", [])
        page_token = page.get("nextPageToken")
        for index, record in enumerate(records):
            record_id = str(record["id"])
            read.changes.extend((record_id, change) for change in changes_of(record))
            read.cursor = record_id
            more_to_read = index + 1 < len(records) or bool(page_token)
            if len(read.changes) >= limit and more_to_read:
                read.has_more = True
                return read
        if not page_token:
            # Past the last record: resume from the mailbox's position as of this read.
            read.cursor = str(page.get("historyId", read.cursor))
            return read


async def _label_id(service: Any, label: str) -> str:
    """The ID of the label a subscription names, by ID or by name.

    Gmail's own list is the only authority on what is a label, so it is asked
    every time: nothing here guesses from the shape of the string.
    """
    from fastmcp_events._constants import NOT_FOUND
    from mcp.shared.exceptions import MCPError

    try:
        listed = await execute_google_api(service.users().labels().list(userId="me"))
    except HttpError as exc:
        raise upstream_error(exc, "the Gmail labels") from exc
    labels = listed.get("labels", [])
    wanted = label.strip()
    by_id = {entry["id"] for entry in labels}
    if wanted in by_id:
        return wanted
    by_name = {entry.get("name", "").casefold(): entry["id"] for entry in labels}
    if wanted.casefold() in by_name:
        return by_name[wanted.casefold()]
    raise MCPError(
        code=NOT_FOUND,
        message=f"This mailbox has no Gmail label {label!r}. Use a label's full name "
        "(a nested one is 'Parent/Child') or its ID from list_gmail_labels.",
    )


def _coming_under(
    label_id: Optional[str],
) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    """What in a history record put a message under *label_id* (None: any new message)."""

    def changes(record: dict[str, Any]) -> list[dict[str, Any]]:
        arrived = [
            {"reason": "arrived", "message": added["message"]}
            for added in record.get("messagesAdded", [])
        ]
        # Gmail returns every label added to a message that has the subscribed
        # one; only the subscribed label being added is the event.
        labelled = [
            {"reason": "labelled", "message": entry["message"]}
            for entry in record.get("labelsAdded", [])
            if label_id in entry.get("labelIds", [])
        ]
        return arrived + labelled

    return changes


async def _describe(service: Any, message_id: str) -> dict[str, Any]:
    """A message's From, Subject, snippet, labels and date; empty if it is gone."""
    request = (
        service.users()
        .messages()
        .get(
            userId="me",
            id=message_id,
            format="metadata",
            metadataHeaders=["From", "Subject"],
        )
    )
    try:
        message = await execute_google_api(request)
    except HttpError as exc:
        if exc.resp.status == 404:
            return {}  # deleted between the history record and this read
        raise upstream_error(exc, "a Gmail message") from exc

    headers = {
        header["name"].lower(): header["value"]
        for header in message.get("payload", {}).get("headers", [])
    }
    name, address = parseaddr(headers.get("from", ""))
    received = message.get("internalDate")
    return {
        "label_ids": message.get("labelIds"),
        "sender": address.lower() or None,
        "sender_name": name or None,
        "subject": headers.get("subject"),
        "snippet": message.get("snippet"),
        "timestamp": (
            datetime.fromtimestamp(int(received) / 1000, UTC) if received else None
        ),
    }


def setup_gmail_events(events: "EventsExtension") -> None:
    """Register Gmail's event types and their readers on *events*."""
    from fastmcp_events import Event, EventBatch

    events.event("gmail.message_added")(GmailMessageAdded)

    @events.reader(GmailMessageAdded)
    async def read_messages_added(poll: "EventPoll") -> "EventBatch":
        service = await google_service("gmail")
        # Looked up before the first cursor is handed out, so subscribing to a
        # label the mailbox does not have fails at once and not silently.
        label = poll.arguments.get("label")
        label_id = await _label_id(service, label) if label else None
        if poll.cursor is None:
            return EventBatch(cursor=await _mailbox_position(service))
        read = await _read_history(
            service,
            poll,
            history_types=(
                ["messageAdded", "labelAdded"] if label_id else ["messageAdded"]
            ),
            label_id=label_id,
            changes_of=_coming_under(label_id),
        )
        # Sender, subject and date cost one more request per message; skip it
        # for a subscription that neither filters on them nor receives them.
        describe = poll.arguments.get("include_content", True) or bool(
            poll.arguments.get("sender")
        )
        floor = age_floor(poll)
        out: list[Event] = []
        truncated = read.truncated
        for record_id, change in read.changes:
            message, reason = change["message"], change["reason"]
            detail = await _describe(service, message["id"]) if describe else {}
            # A message's date is when it arrived, which says nothing about
            # when an older message was labelled: that event is left undated,
            # and the extension stamps it with the time of this read.
            timestamp = detail.get("timestamp") if reason == "arrived" else None
            if floor and timestamp and timestamp < floor:
                truncated = True
                continue
            out.append(
                Event(
                    data={
                        "message_id": message["id"],
                        "thread_id": message.get("threadId", message["id"]),
                        "reason": reason,
                        "label_ids": detail.get("label_ids")
                        or message.get("labelIds", []),
                        "sender": detail.get("sender"),
                        "sender_name": detail.get("sender_name"),
                        "subject": detail.get("subject"),
                        "snippet": detail.get("snippet"),
                        "history_id": record_id,
                    },
                    event_id=f"{record_id}:{message['id']}:{reason}",
                    timestamp=timestamp,
                )
            )
        return EventBatch(
            events=out,
            cursor=read.cursor,
            has_more=read.has_more,
            truncated=truncated,
        )
