"""Calendar changes as MCP events, read with Calendar's own sync tokens.

Calendar's incremental sync (``events.list`` with a ``syncToken``) returns the
events created, updated or cancelled since the token was issued, and a new
token. That token is the subscription cursor, so a poll is exactly the
incremental sync Google designed, made as the subscriber. No watch channel,
no public webhook address, nothing to renew.

One event type, ``calendar.event_changed``, per calendar (``primary`` unless
the subscription names another). A cancelled event arrives with its ID and
``status: "cancelled"`` and little else, which is all Calendar says about it.

Subscribing costs one walk through the calendar to obtain the first token
(token fields only, 2,500 events per request). A token Calendar has expired
restarts from now with ``truncated``.

    The calendar already knows what is new
    for anyone who brings its token back.
    So we became a client that stays true:
    bring the token, take the changes, keep the track.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Annotated, Any, Literal, Optional

from googleapiclient.errors import HttpError
from pydantic import BaseModel, Field

from auth.service_helpers import execute_google_api
from tools.events_extension import (
    age_floor,
    batch_limit,
    google_service,
    parse_time,
    upstream_error,
)

if TYPE_CHECKING:
    from fastmcp_events import EventBatch, EventPoll, EventsExtension

#: Calendar returns at most this many events per request.
_MAX_PAGE = 2500


class CalendarEventChanged(BaseModel):
    """An event on a calendar was created, updated or cancelled."""

    calendar_id: str
    event_id: str
    status: Optional[str] = Field(description="confirmed, tentative or cancelled")
    summary: Optional[str]
    start: Optional[str] = Field(description="Start time, or date for an all-day event")
    end: Optional[str] = Field(description="End time, or date for an all-day event")
    updated: Optional[str]
    organizer: Optional[str] = Field(description="Organizer's email")
    html_link: Optional[str]
    event_type: Optional[str] = Field(
        description="default, focusTime, outOfOffice, workingLocation, birthday or fromGmail"
    )

    def for_subscription(
        self,
        calendar_id: Annotated[
            str,
            Field(
                description="The calendar to follow: 'primary' or a calendar ID from list_calendars."
            ),
        ] = "primary",
        status: Annotated[
            Optional[Literal["confirmed", "tentative", "cancelled"]],
            Field(description="Only events in this state, e.g. cancelled."),
        ] = None,
    ) -> CalendarEventChanged | None:
        # ``calendar_id`` chooses what the reader reads.
        if status is not None and self.status != status:
            return None
        return self


# ---------------------------------------------------------------------------
# The cursor: a sync token, plus a page token while a long sync is being paged
# ---------------------------------------------------------------------------


def _cursor(sync_token: str, page_token: Optional[str] = None) -> str:
    position = {"sync": sync_token}
    if page_token:
        position["page"] = page_token
    return json.dumps(position, separators=(",", ":"))


def _position(cursor: str) -> tuple[str, Optional[str]]:
    from mcp.shared.exceptions import MCPError
    from mcp.types import INVALID_PARAMS

    try:
        position = json.loads(cursor)
        return position["sync"], position.get("page")
    except (ValueError, TypeError, KeyError):
        raise MCPError(
            code=INVALID_PARAMS,
            message="Unrecognised cursor for calendar.event_changed; subscribe again without one.",
        ) from None


async def _first_sync_token(service: Any, calendar_id: str) -> str:
    """The token for "from now on": the one Calendar gives at the end of a full list."""
    page_token: Optional[str] = None
    while True:
        page = await execute_google_api(
            service.events().list(
                calendarId=calendar_id,
                maxResults=_MAX_PAGE,
                fields="nextPageToken,nextSyncToken",
                pageToken=page_token,
            )
        )
        if page.get("nextSyncToken"):
            return page["nextSyncToken"]
        page_token = page.get("nextPageToken")
        if not page_token:
            raise RuntimeError(f"Calendar gave no sync token for {calendar_id}")


def _when(moment: Optional[dict[str, Any]]) -> Optional[str]:
    moment = moment or {}
    return moment.get("dateTime") or moment.get("date")


def setup_calendar_events(events: "EventsExtension") -> None:
    """Register Calendar's event type and its reader on *events*."""
    from fastmcp_events import Event, EventBatch

    events.event("calendar.event_changed")(CalendarEventChanged)

    @events.reader(CalendarEventChanged)
    async def read_event_changes(poll: "EventPoll") -> "EventBatch":
        calendar_id = poll.arguments.get("calendar_id") or "primary"
        what = f"calendar {calendar_id}"
        service = await google_service("calendar")
        try:
            if poll.cursor is None:
                return EventBatch(
                    cursor=_cursor(await _first_sync_token(service, calendar_id))
                )
            sync_token, page_token = _position(poll.cursor)
            try:
                page = await execute_google_api(
                    service.events().list(
                        calendarId=calendar_id,
                        syncToken=sync_token,
                        pageToken=page_token,
                        maxResults=min(batch_limit(poll), _MAX_PAGE),
                    )
                )
            except HttpError as exc:
                if exc.resp.status != 410:
                    raise
                # Calendar expired the token: changes since it are unknowable.
                return EventBatch(
                    cursor=_cursor(await _first_sync_token(service, calendar_id)),
                    truncated=True,
                )
        except HttpError as exc:
            raise upstream_error(exc, what) from exc

        floor = age_floor(poll)
        out: list[Event] = []
        truncated = False
        for item in page.get("items", []):
            updated = parse_time(item.get("updated"))
            if floor and updated and updated < floor:
                truncated = True
                continue
            version = (item.get("etag") or item.get("updated") or "").strip('"')
            out.append(
                Event(
                    data={
                        "calendar_id": calendar_id,
                        "event_id": item["id"],
                        "status": item.get("status"),
                        "summary": item.get("summary"),
                        "start": _when(item.get("start")),
                        "end": _when(item.get("end")),
                        "updated": item.get("updated"),
                        "organizer": (item.get("organizer") or {}).get("email"),
                        "html_link": item.get("htmlLink"),
                        "event_type": item.get("eventType"),
                    },
                    event_id=f"{calendar_id}:{item['id']}:{version}",
                    timestamp=updated,
                )
            )
        next_page = page.get("nextPageToken")
        if next_page:
            cursor = _cursor(sync_token, next_page)
        else:
            cursor = _cursor(page.get("nextSyncToken") or sync_token)
        return EventBatch(
            events=out, cursor=cursor, has_more=bool(next_page), truncated=truncated
        )
