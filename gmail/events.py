"""Gmail changes as MCP events, read from the mailbox's own history.

Gmail already keeps a per-mailbox change log (``users.history.list``) addressed
by a ``historyId``. That id is the subscription cursor: each poll asks Gmail for
what happened after it, as the subscriber, and hands back the id to ask from
next time. Nothing is stored here, and no Pub/Sub topic or ``users.watch`` has
to be created or renewed.

Two event types:

- ``gmail.message_added`` — a message entered the mailbox. Subscribing to a
  label (``INBOX`` by default) is what makes it "mail arrived".
- ``gmail.label_changed`` — labels were put on or taken off a message: read,
  archived, starred, or a user label applied by a Gmail filter. That last one
  is the general-purpose trigger: let Gmail's own filters do the matching, and
  subscribe to the label they apply.

Known gaps: Gmail keeps roughly a week of history, so an older cursor restarts
from now with ``truncated``. History records carry no timestamp, so
``gmail.label_changed`` cannot honour a client's ``max_age_ms``. One history
record is never split, so a batch can run a few events over ``max_events``.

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
    "A Gmail label ID: a system label such as INBOX, SENT, UNREAD or STARRED, "
    "or a user label's ID from list_gmail_labels."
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
    """A message entered the mailbox carrying the subscribed label: received (INBOX), sent (SENT) or saved as a draft (DRAFT)."""

    message_id: str
    thread_id: str
    label_ids: list[str] = Field(description="The message's labels when it was read")
    sender: Optional[str] = Field(description="Address in the From header, lowercased")
    sender_name: Optional[str] = Field(description="Display name in the From header")
    subject: Optional[str]
    snippet: Optional[str]
    history_id: str = Field(description="Gmail history record this came from")

    def for_subscription(
        self,
        label: Annotated[
            Optional[str],
            Field(description=_LABEL_HELP + " Null for messages under any label."),
        ] = "INBOX",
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
        # ``label`` is applied by Gmail itself (history.list labelId).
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


class GmailLabelChanged(BaseModel):
    """Labels were added to or removed from a message: marked read or unread, archived, starred, or given a user label by hand or by a Gmail filter."""

    message_id: str
    thread_id: str
    change: Literal["added", "removed"]
    changed_label_ids: list[str] = Field(description="The labels added or removed")
    label_ids: list[str] = Field(description="The message's labels after the change")
    history_id: str = Field(description="Gmail history record this came from")

    def for_subscription(
        self,
        label: Annotated[
            Optional[str],
            Field(description=_LABEL_HELP + " Null for changes to any label."),
        ] = None,
        change: Annotated[
            Optional[Literal["added", "removed"]],
            Field(description="Only additions or only removals. Null for both."),
        ] = None,
    ) -> GmailLabelChanged | None:
        if label is not None and label not in self.changed_label_ids:
            return None
        if change is not None and self.change != change:
            return None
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


def _messages_added(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [added["message"] for added in record.get("messagesAdded", [])]


def _label_changes(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"change": change, "message": entry["message"], "labels": entry["labelIds"]}
        for key, change in (("labelsAdded", "added"), ("labelsRemoved", "removed"))
        for entry in record.get(key, [])
    ]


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
    events.event("gmail.label_changed")(GmailLabelChanged)

    @events.reader(GmailMessageAdded)
    async def read_messages_added(poll: "EventPoll") -> "EventBatch":
        service = await google_service("gmail")
        if poll.cursor is None:
            return EventBatch(cursor=await _mailbox_position(service))
        read = await _read_history(
            service,
            poll,
            history_types=["messageAdded"],
            label_id=poll.arguments.get("label"),
            changes_of=_messages_added,
        )
        # Sender, subject and date cost one more request per message; skip it
        # for a subscription that neither filters on them nor receives them.
        describe = poll.arguments.get("include_content", True) or bool(
            poll.arguments.get("sender")
        )
        floor = age_floor(poll)
        out: list[Event] = []
        truncated = read.truncated
        for record_id, message in read.changes:
            detail = await _describe(service, message["id"]) if describe else {}
            timestamp = detail.get("timestamp")
            if floor and timestamp and timestamp < floor:
                truncated = True
                continue
            out.append(
                Event(
                    data={
                        "message_id": message["id"],
                        "thread_id": message.get("threadId", message["id"]),
                        "label_ids": detail.get("label_ids")
                        or message.get("labelIds", []),
                        "sender": detail.get("sender"),
                        "sender_name": detail.get("sender_name"),
                        "subject": detail.get("subject"),
                        "snippet": detail.get("snippet"),
                        "history_id": record_id,
                    },
                    event_id=f"{record_id}:{message['id']}:added",
                    timestamp=timestamp,
                )
            )
        return EventBatch(
            events=out,
            cursor=read.cursor,
            has_more=read.has_more,
            truncated=truncated,
        )

    @events.reader(GmailLabelChanged)
    async def read_label_changes(poll: "EventPoll") -> "EventBatch":
        service = await google_service("gmail")
        if poll.cursor is None:
            return EventBatch(cursor=await _mailbox_position(service))
        wanted = poll.arguments.get("change")
        read = await _read_history(
            service,
            poll,
            history_types=(
                [f"label{wanted.capitalize()}"]
                if wanted
                else ["labelAdded", "labelRemoved"]
            ),
            # Not narrowed by label upstream: history.list matches a message's
            # labels, and a message a label was just taken off no longer has it.
            label_id=None,
            changes_of=_label_changes,
        )
        out = [
            Event(
                data={
                    "message_id": change["message"]["id"],
                    "thread_id": change["message"].get(
                        "threadId", change["message"]["id"]
                    ),
                    "change": change["change"],
                    "changed_label_ids": change["labels"],
                    "label_ids": change["message"].get("labelIds", []),
                    "history_id": record_id,
                },
                event_id=f"{record_id}:{change['message']['id']}:{change['change']}",
            )
            for record_id, change in read.changes
        ]
        return EventBatch(
            events=out,
            cursor=read.cursor,
            has_more=read.has_more,
            truncated=read.truncated,
        )
