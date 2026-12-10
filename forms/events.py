"""Form responses as MCP events, read from the form's own response list.

A form's responses can be listed "submitted after this moment"
(``forms.responses.list`` with a ``timestamp >`` filter). The submission time of
the last response delivered is therefore the subscription cursor: a poll lists
what was submitted after it, as the subscriber. No Pub/Sub topic and no
seven-day watch to renew.

One event type, ``forms.response_submitted``, for the form the subscription
names. Editing a response already submitted moves its submission time, so the
edit arrives as a new event for the same ``response_id``. Answers are left out
unless the subscription asks for them.

Known gaps: the first cursor is this server's clock, not Google's, so a
response submitted within the clocks' difference of subscribing can be missed
or delivered once. Changes to the form's questions have no history to read and
are not an event here.

    A form sits quiet till somebody replies;
    its list of answers can be asked "since when?"
    So keep the time the last one met our eyes,
    and ask the form for later ones again.
"""

from __future__ import annotations

from datetime import UTC, datetime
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


class FormResponseSubmitted(BaseModel):
    """Someone submitted a response to a form, or edited one they had already submitted."""

    form_id: str
    response_id: str
    submitted_at: str = Field(description="When this submission or edit was made")
    created_at: Optional[str] = Field(description="When the response was first made")
    respondent_email: Optional[str] = Field(
        description="Set only when the form collects email addresses"
    )
    answers: Optional[dict[str, list[str]]] = Field(
        description="Question ID to the text answers given; null unless the subscription asked for answers"
    )

    def for_subscription(
        self,
        form_id: Annotated[
            str,
            Field(
                description="The form to follow: its ID, from the form's URL or list_forms."
            ),
        ],
        include_answers: Annotated[
            bool, Field(description="True to receive what was answered.")
        ] = False,
    ) -> FormResponseSubmitted | None:
        # ``form_id`` chooses what the reader reads.
        if not include_answers:
            return self.model_copy(update={"answers": None})
        return self


def _zulu(moment: datetime) -> str:
    """*moment* in the RFC 3339 "Zulu" form the Forms filter takes."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _answers(response: dict[str, Any]) -> dict[str, list[str]]:
    return {
        question_id: [
            given.get("value", "")
            for given in (answer.get("textAnswers") or {}).get("answers", [])
        ]
        for question_id, answer in (response.get("answers") or {}).items()
    }


async def _submitted_after(service: Any, form_id: str, moment: str) -> list[dict]:
    """Every response to *form_id* submitted after *moment*, oldest first."""
    found: list[dict] = []
    page_token: Optional[str] = None
    while True:
        page = await execute_google_api(
            service.forms()
            .responses()
            .list(formId=form_id, filter=f"timestamp > {moment}", pageToken=page_token)
        )
        found.extend(page.get("responses", []))
        page_token = page.get("nextPageToken")
        if not page_token:
            break
    # Sorted by the parsed time: the strings differ in fractional digits.
    found.sort(key=lambda response: parse_time(response["lastSubmittedTime"]))
    return found


def setup_forms_events(events: "EventsExtension") -> None:
    """Register Forms' event type and its reader on *events*."""
    from fastmcp_events import Event, EventBatch
    from mcp.shared.exceptions import MCPError
    from mcp.types import INVALID_PARAMS

    events.event("forms.response_submitted")(FormResponseSubmitted)

    @events.reader(FormResponseSubmitted)
    async def read_responses(poll: "EventPoll") -> "EventBatch":
        form_id = poll.arguments["form_id"]
        subscribing = poll.cursor is None
        moment = _zulu(datetime.now(UTC)) if subscribing else poll.cursor
        if parse_time(moment) is None:
            raise MCPError(
                code=INVALID_PARAMS,
                message="Unrecognised cursor for forms.response_submitted; subscribe again without one.",
            )
        service = await google_service("forms")
        try:
            # On subscribing this lists nothing, and proves the subscriber may
            # read this form's responses before a cursor is handed out.
            found = await _submitted_after(service, form_id, moment)
        except HttpError as exc:
            raise upstream_error(exc, f"form {form_id}") from exc
        if subscribing:
            return EventBatch(cursor=moment)

        # Cut at the limit, but never between two responses submitted at the
        # same instant: the cursor could not tell them apart afterwards.
        cut = min(batch_limit(poll), len(found))
        while 0 < cut < len(found) and (
            found[cut]["lastSubmittedTime"] == found[cut - 1]["lastSubmittedTime"]
        ):
            cut += 1

        floor = age_floor(poll)
        out: list[Event] = []
        truncated = False
        for response in found[:cut]:
            submitted = response["lastSubmittedTime"]
            submitted_at = parse_time(submitted)
            if floor and submitted_at and submitted_at < floor:
                truncated = True
                continue
            out.append(
                Event(
                    data={
                        "form_id": form_id,
                        "response_id": response["responseId"],
                        "submitted_at": submitted,
                        "created_at": response.get("createTime"),
                        "respondent_email": response.get("respondentEmail"),
                        "answers": _answers(response),
                    },
                    event_id=f"{response['responseId']}@{submitted}",
                    timestamp=submitted_at,
                )
            )
        return EventBatch(
            events=out,
            cursor=found[cut - 1]["lastSubmittedTime"] if cut else moment,
            has_more=cut < len(found),
            truncated=truncated,
        )
