"""Drive changes as MCP events, read from the user's own change feed.

Drive keeps one ordered feed of everything that changed for a user
(``changes.list``), addressed by a page token. That token is the subscription
cursor: a poll reads one page after it, as the subscriber, and returns the
token for the next page. Docs, Sheets and Slides have no change feed of their
own, so an edit to any of them arrives here as a change to the file.

One event type, ``drive.file_changed``. Drive's feed says *that* a file changed
and what it looks like now, not *what* about it changed, so there is one event
rather than a guess at "edited" versus "renamed" versus "shared". A subscription
narrows it by file, parent folder or MIME type.

Known gap: a removed file arrives with no metadata, so a subscription that
filters by folder or MIME type does not hear about removals; filter by
``file_id`` to follow one file to its end.

    Docs, Sheets and Slides have no bells of their own;
    their edits ring in Drive, and Drive alone.
    One feed, one token, one event to send:
    "this file is different now" - you ask how, friend.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Optional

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

#: Drive returns at most this many changes per request.
_MAX_PAGE = 1000

_CHANGE_FIELDS = (
    "nextPageToken,newStartPageToken,"
    "changes(changeType,time,removed,fileId,"
    "file(id,name,mimeType,trashed,parents,modifiedTime,"
    "lastModifyingUser(emailAddress),webViewLink))"
)


class DriveFileChanged(BaseModel):
    """A file or folder the user can see was created, edited, renamed, moved, shared, trashed or removed. Edits to Docs, Sheets and Slides arrive as this event."""

    file_id: str
    removed: bool = Field(
        description="True when the file was deleted or access to it was lost; its metadata fields are then null"
    )
    name: Optional[str]
    mime_type: Optional[str]
    trashed: bool
    parents: list[str] = Field(description="IDs of the folders that contain the file")
    modified_time: Optional[str]
    modified_by: Optional[str] = Field(
        description="Email of the last person to modify it"
    )
    web_view_link: Optional[str]
    change_time: str = Field(description="When Drive recorded the change")

    def for_subscription(
        self,
        file_id: Annotated[
            Optional[str], Field(description="Only changes to this file or folder.")
        ] = None,
        folder_id: Annotated[
            Optional[str],
            Field(description="Only changes to files directly inside this folder."),
        ] = None,
        mime_type: Annotated[
            Optional[str],
            Field(
                description="Only files of this MIME type, e.g. application/vnd.google-apps.spreadsheet."
            ),
        ] = None,
    ) -> DriveFileChanged | None:
        if file_id is not None and self.file_id != file_id:
            return None
        if folder_id is not None and folder_id not in self.parents:
            return None
        if mime_type is not None and self.mime_type != mime_type:
            return None
        return self


def _event_data(change: dict[str, Any]) -> dict[str, Any]:
    file = change.get("file") or {}
    return {
        "file_id": change["fileId"],
        "removed": bool(change.get("removed")),
        "name": file.get("name"),
        "mime_type": file.get("mimeType"),
        "trashed": bool(file.get("trashed")),
        "parents": file.get("parents", []),
        "modified_time": file.get("modifiedTime"),
        "modified_by": (file.get("lastModifyingUser") or {}).get("emailAddress"),
        "web_view_link": file.get("webViewLink"),
        "change_time": change["time"],
    }


def setup_drive_events(events: "EventsExtension") -> None:
    """Register Drive's event type and its reader on *events*."""
    from fastmcp_events import Event, EventBatch

    events.event("drive.file_changed")(DriveFileChanged)

    @events.reader(DriveFileChanged)
    async def read_file_changes(poll: "EventPoll") -> "EventBatch":
        service = await google_service("drive")
        changes = service.changes()
        try:
            if poll.cursor is None:
                start = await execute_google_api(
                    changes.getStartPageToken(supportsAllDrives=True)
                )
                return EventBatch(cursor=start["startPageToken"])
            page = await execute_google_api(
                changes.list(
                    pageToken=poll.cursor,
                    pageSize=min(batch_limit(poll), _MAX_PAGE),
                    fields=_CHANGE_FIELDS,
                    includeRemoved=True,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                    spaces="drive",
                )
            )
        except HttpError as exc:
            raise upstream_error(exc, "the Drive change feed") from exc

        floor = age_floor(poll)
        out: list[Event] = []
        truncated = False
        for change in page.get("changes", []):
            if change.get("changeType") != "file" or not change.get("fileId"):
                continue  # a shared drive itself changed, not a file in it
            changed_at = parse_time(change.get("time"))
            if floor and changed_at and changed_at < floor:
                truncated = True
                continue
            out.append(
                Event(
                    data=_event_data(change),
                    event_id=f"{change['fileId']}@{change['time']}",
                    timestamp=changed_at,
                )
            )
        # A page ends with the token for the next page, or, on the last page,
        # the token to start from once more has changed. Both resume the feed.
        next_page = page.get("nextPageToken")
        return EventBatch(
            events=out,
            cursor=next_page or page.get("newStartPageToken") or poll.cursor,
            has_more=bool(next_page),
            truncated=truncated,
        )
