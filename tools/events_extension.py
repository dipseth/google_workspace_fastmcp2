"""Registering the events extension (SEP-3415) and what every event reader shares.

Tools answer when a client asks. Events answer "what changed since I last
looked?", so a client can follow a mailbox, a Drive, a calendar or a form
without re-running searches. Each event type here is served by a *reader*: on
every poll it reads Google's own change history from the client's cursor, as
the subscriber. The server keeps no log, no Pub/Sub topic and no watch to
renew, and one user's events can never reach another, because the read is made
with the subscriber's own credentials.

The service packages declare their event types (``gmail/events.py``,
``drive/events.py``, ``gcalendar/events.py``, ``forms/events.py``). This module
holds what they have in common: turning the extension on, working out whose
Google account a subscription reads, and translating Google's errors into the
ones that end a subscription.

    A tool is a question; this is the reply
    to one nobody asked yet: "what went by?"
    Four readers needed one place to agree
    on who is asking, and what "no" should be.
"""

from __future__ import annotations

import logging
import ssl
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Optional

from fastmcp import FastMCP

if TYPE_CHECKING:
    from fastmcp_events import EventPoll, EventsExtension
    from googleapiclient.errors import HttpError

logger = logging.getLogger(__name__)

#: Events returned by one poll when the client sets no ``max_events``. A larger
#: backlog is paged: the batch says ``has_more`` and the client polls again.
DEFAULT_BATCH = 100

#: Google answers 403 both for "you may not" and for "slow down". Only the
#: first should end a subscription.
_QUOTA_REASONS = frozenset(
    {
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "quotaExceeded",
        "dailyLimitExceeded",
    }
)


def _trusting(ca_file: str) -> Optional[ssl.SSLContext]:
    """The usual public CAs plus *ca_file*, or None for the sender's default."""
    if not ca_file:
        return None
    import certifi

    context = ssl.create_default_context(cafile=certifi.where())
    context.load_verify_locations(cafile=ca_file)
    return context


def ensure_events_extension(
    mcp: FastMCP, settings: Any, *, authenticated: bool
) -> Optional["EventsExtension"]:
    """Add the events extension to *mcp* when ``ENABLE_EVENTS`` is on.

    Returns the extension so event types can be registered on it, or None when
    events are off or ``fastmcp-events`` is not installed. Webhook delivery is
    added only on a server with an auth provider: a webhook subscription
    belongs to whoever made it, and without a token there is nobody to own it.
    """
    if not getattr(settings, "enable_events", False):
        return None
    try:
        from fastmcp_events import EventsExtension, WebhookDelivery
    except ImportError as exc:
        logger.warning(f"fastmcp-events not installed; events are off: {exc}")
        return None

    webhooks = None
    if getattr(settings, "events_webhooks_enabled", False):
        if authenticated:
            webhooks = WebhookDelivery(
                allow_private_addresses=bool(
                    getattr(settings, "events_webhooks_allow_private", False)
                ),
                ssl_context=_trusting(getattr(settings, "events_webhooks_ca_file", "")),
            )
        else:
            logger.warning(
                "EVENTS_WEBHOOKS_ENABLED needs an auth provider; "
                "serving events by poll and push only"
            )

    events = EventsExtension(
        poll_interval_ms=int(getattr(settings, "events_poll_interval_seconds", 30))
        * 1000,
        webhooks=webhooks,
    )
    mcp.add_extension(events)
    return events


def setup_workspace_events(
    mcp: FastMCP, settings: Any, *, authenticated: bool
) -> Optional["EventsExtension"]:
    """Turn events on and register every service's event types."""
    events = ensure_events_extension(mcp, settings, authenticated=authenticated)
    if events is None:
        return None

    from drive.events import setup_drive_events
    from forms.events import setup_forms_events
    from gcalendar.events import setup_calendar_events
    from gmail.events import setup_gmail_events

    setup_gmail_events(events)
    setup_drive_events(events)
    setup_calendar_events(events)
    setup_forms_events(events)
    return events


# ---------------------------------------------------------------------------
# Who a subscription reads as
# ---------------------------------------------------------------------------


async def subscriber_email() -> str:
    """The Google account the current subscription reads.

    A token that names a user reads that user's account and no other; there is
    no ``user_google_email`` argument to subscribe with. Where the wire carries
    no per-user identity (a tokenless stdio or legacy deploy, or the shared
    ``MCP_API_KEY``) the subscription reads the server's authenticated account,
    which is what a tool does there when ``user_google_email`` is left out.

    A token that names *someone* but carries no email (a GitHub-only principal)
    is refused: falling back to the server's account would hand that caller a
    mailbox that is not theirs.
    """
    from fastmcp_events._constants import FORBIDDEN
    from mcp.shared.exceptions import MCPError

    from auth.context import get_user_email_context
    from auth.user_state import is_shared_key, principal_email, principal_id

    email = principal_email()
    if email:
        return email
    if principal_id() is None or is_shared_key():
        email = await get_user_email_context()
        if email:
            return email.lower().strip()
    raise MCPError(
        code=FORBIDDEN,
        message="This subscription has no Google account to read. Authenticate with Google first.",
    )


async def google_service(service_type: str) -> Any:
    """A Google API client for *service_type*, acting as the subscriber."""
    from fastmcp_events._constants import FORBIDDEN
    from mcp.shared.exceptions import MCPError

    from auth.service_helpers import get_service

    email = await subscriber_email()
    try:
        return await get_service(service_type, email)
    except MCPError:
        raise
    except Exception as exc:
        logger.info(f"events: no {service_type} service for subscriber: {exc}")
        raise MCPError(
            code=FORBIDDEN,
            message=f"No usable Google credentials for {service_type}. "
            "Authenticate with Google, granting access to it, and subscribe again.",
        ) from exc


# ---------------------------------------------------------------------------
# What Google's answers mean for a subscription
# ---------------------------------------------------------------------------


def _reasons(exc: "HttpError") -> set[str]:
    details = getattr(exc, "error_details", None)
    if not isinstance(details, list):
        return set()
    return {d["reason"] for d in details if isinstance(d, dict) and d.get("reason")}


def upstream_error(exc: "HttpError", what: str) -> Exception:
    """The error a reader should raise for a failed Google call.

    ``Forbidden`` and ``NotFound`` end a subscription, so they are kept for
    the answers that will not change on a retry: no access, or no such thing.
    Everything else, rate limits included, is returned unchanged, which the
    extension reports to the client and then reads again on the next interval.
    """
    from fastmcp_events._constants import FORBIDDEN, NOT_FOUND
    from mcp.shared.exceptions import MCPError

    status = exc.resp.status
    if status == 404:
        return MCPError(code=NOT_FOUND, message=f"{what} was not found.")
    if status == 401 or (status == 403 and not (_reasons(exc) & _QUOTA_REASONS)):
        return MCPError(
            code=FORBIDDEN,
            message=f"Google refused access to {what}. "
            "Re-authenticate, granting access to it, and subscribe again.",
        )
    return exc


# ---------------------------------------------------------------------------
# Paging and age limits, which a reader applies itself
# ---------------------------------------------------------------------------


def batch_limit(poll: "EventPoll") -> int:
    """How many events this poll may return."""
    return poll.max_events if poll.max_events else DEFAULT_BATCH


def age_floor(poll: "EventPoll") -> Optional[datetime]:
    """The oldest moment the client still wants events from, if it set one."""
    if poll.max_age_ms is None:
        return None
    return datetime.now(UTC) - timedelta(milliseconds=poll.max_age_ms)


def parse_time(value: Optional[str]) -> Optional[datetime]:
    """An RFC 3339 timestamp from a Google API as an aware datetime."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
