"""Authentication middleware for session management and service injection."""

import base64
import json
import os
import secrets
from datetime import datetime
from enum import Enum
from pathlib import Path

from fastmcp.server.dependencies import get_context
from fastmcp.server.middleware import Middleware, MiddlewareContext
from google.oauth2.credentials import Credentials
from typing_extensions import Any, Dict, Optional

# Try to import GoogleProvider - it might not be available
try:
    from fastmcp.server.auth.providers.google import GoogleProvider

    GOOGLE_PROVIDER_AVAILABLE = True
except ImportError:
    GoogleProvider = None
    GOOGLE_PROVIDER_AVAILABLE = False

from config.enhanced_logging import redact_email, setup_logger
from config.settings import settings

from .context import (
    _get_pending_service_requests,
    _set_injected_service,
    _set_service_error,
    cleanup_expired_sessions,
    set_user_email_context,
)
from .dual_auth_bridge import get_dual_auth_bridge
from .service_manager import GoogleServiceError, get_google_service
from .types import AuthProvenance, SessionKey, is_me_alias

logger = setup_logger()


# Protocol eras negotiated by clients so far (FastMCP 4 serves handshake-era and
# sessionless 2026-07-28 connections side by side). Logged once per version so
# we learn which era Claude.ai / Claude Desktop actually use.
_SEEN_PROTOCOL_VERSIONS: set[str] = set()


def _note_protocol_version(context: Any) -> None:
    try:
        fctx = getattr(context, "fastmcp_context", None)
        rc = getattr(fctx, "request_context", None) if fctx is not None else None
        version = getattr(rc, "protocol_version", None)
    except Exception:
        version = None
    if version and version not in _SEEN_PROTOCOL_VERSIONS:
        _SEEN_PROTOCOL_VERSIONS.add(version)
        logger.info(f"🧭 Client negotiated MCP protocol version {version}")


class CredentialStorageMode(Enum):
    """Credential storage modes."""

    FILE_PLAINTEXT = "file_plaintext"  # Current: JSON files (backward compatible)
    FILE_ENCRYPTED = "file_encrypted"  # New: Encrypted JSON files
    MEMORY_ONLY = "memory_only"  # New: In-memory only (no persistence)
    MEMORY_WITH_BACKUP = "memory_with_backup"  # New: Memory + encrypted backup


class AuthMiddleware(Middleware):
    """Enhanced middleware for secure credential management, session context, service injection, and FastMCP GoogleProvider integration."""

    def __init__(
        self,
        storage_mode: CredentialStorageMode = CredentialStorageMode.FILE_ENCRYPTED,
        encryption_key: Optional[str] = None,
        google_provider: Optional["GoogleProvider"] = None,
        github_provider=None,
    ):
        """
        Initialize AuthMiddleware with configurable credential storage and GoogleProvider integration.

        Args:
            storage_mode: How to store credentials (file_plaintext, file_encrypted, memory_only, memory_with_backup)
            encryption_key: Custom encryption key (auto-generated if not provided for encrypted modes)
            google_provider: FastMCP 2.12.0 GoogleProvider instance for unified authentication
            github_provider: SSOGitHubProvider instance for GitHub OAuth session enrichment
        """
        self._last_cleanup = datetime.now()
        self._cleanup_interval_minutes = 30
        self._service_injection_enabled = True

        # Credential storage configuration
        self._storage_mode = storage_mode
        # tool name -> does its schema accept user_google_email. Schemas are
        # fixed at registration, so one lookup per tool for the process life.
        self._accepts_email_cache: dict[str, bool] = {}
        self._memory_credentials: Dict[str, Credentials] = {}
        self._encryption_key = encryption_key

        # GoogleProvider integration for unified authentication
        self._google_provider = google_provider
        self._github_provider = github_provider
        self._unified_auth_enabled = bool(
            google_provider and settings.enable_unified_auth
        )

        # Service selection configuration
        self._enable_service_selection = True

        # Initialize dual auth bridge
        self._dual_auth_bridge = get_dual_auth_bridge()

        # PHASE 1 FIX: Instance-level session tracking (independent of FastMCP context)
        import threading

        self._active_sessions: Dict[int, str] = {}  # request_id -> session_id
        self._session_lock = threading.Lock()
        # Last client record written per principal (bucket segment -> record
        # without its timestamp), so the bucket is written once per client
        # change rather than once per request.
        self._client_records: Dict[str, dict] = {}

        # Initialize encryption if needed
        if storage_mode in [
            CredentialStorageMode.FILE_ENCRYPTED,
            CredentialStorageMode.MEMORY_WITH_BACKUP,
        ]:
            self._setup_encryption()

        logger.debug(
            f"🔐 AuthMiddleware initialized with storage mode: {storage_mode.value}"
        )

        if self._unified_auth_enabled:
            logger.debug(
                "✅ Unified authentication enabled (FastMCP GoogleProvider integration)"
            )
            logger.debug("🔄 GoogleProvider ↔ Legacy Tool Bridge active")
            logger.debug("🌉 Dual Auth Bridge initialized for multi-account support")
        else:
            logger.debug(
                "⭕ Unified authentication disabled (no GoogleProvider or enable_unified_auth=False)"
            )

        # Log security recommendations
        if storage_mode == CredentialStorageMode.FILE_PLAINTEXT:
            logger.warning(
                "⚠️ Using plaintext file storage - consider upgrading to FILE_ENCRYPTED for production"
            )

    def _get_request_id(self, context: MiddlewareContext) -> int:
        """
        Get a unique identifier for this request.

        PHASE 1 FIX: Use Python's id() function on the context object itself
        to create a stable request identifier without relying on FastMCP context.
        """
        return id(context)

    def _get_or_create_session(self, request_id: int) -> str:
        """
        Resolve the session id for this request.

        SECURITY/CORRECTNESS (Group A / C1): the session id is keyed to FastMCP's
        stable per-connection transport session id (``ctx.session_id``). The old
        implementation fell back to ``list_sessions()[-1]`` — the globally
        most-recent session — which collapsed distinct concurrent connections
        onto ONE session, letting identity / credential-ownership state bleed
        between different users. We must NEVER adopt another connection's session.
        """
        import uuid

        from .context import get_session_context_sync

        # Check if we already resolved a session for this request object.
        with self._session_lock:
            if request_id in self._active_sessions:
                session_id = self._active_sessions[request_id]
                logger.debug(
                    f"♻️ Reusing session for request {request_id}: {session_id}"
                )
                return session_id

        # Prefer the native transport session id — stable and per-connection.
        session_id = get_session_context_sync()
        if session_id:
            logger.debug(f"🔗 Using native transport session id: {session_id[:8]}...")
        else:
            # Native id not available yet (very early request phase). Mint a
            # fresh per-request id — do NOT adopt another connection's session.
            session_id = str(uuid.uuid4())
            logger.debug(
                f"🆕 Generated new session ID (native unavailable): {session_id}"
            )

        # Track this session for this request
        with self._session_lock:
            self._active_sessions[request_id] = session_id

        return session_id

    # Only component requests carry session semantics. FastMCP 4 routes every
    # inbound message through middleware (including cancelled/unroutable ones),
    # so anything else passes straight through without session bookkeeping.
    # `server/discover` (the 2026-07-28 opener) is deliberately not listed:
    # under that protocol every request is its own session, so a discover-only
    # session would be one identity-less, state-less store entry per connect.
    # The client is recorded on the first component request instead.
    _SESSION_SCOPED_METHOD_PREFIXES = (
        "initialize",
        "tools/",
        "resources/",
        "prompts/",
        "completion/",
    )

    async def on_request(self, context: MiddlewareContext, call_next):
        """
        Handle incoming requests and set session context.

        PHASE 1 FIX: Uses instance-level session tracking instead of FastMCP context.
        This avoids "Context is not available" errors during early request phases.
        """
        method = getattr(context, "method", None) or ""
        if not method.startswith(self._SESSION_SCOPED_METHOD_PREFIXES):
            return await call_next(context)
        _note_protocol_version(context)

        # PHASE 1 FIX: Get request ID and session without accessing FastMCP context
        request_id = self._get_request_id(context)
        session_id = self._get_or_create_session(request_id)

        logger.debug(f"🔍 Request {request_id} using session: {session_id}")

        # Under MCP 2026-07-28 there is no `initialize` at all: every request
        # is self-contained and carries clientInfo/capabilities in its `_meta`,
        # from which the SDK synthesizes the connection. So the first component
        # request — `tools/list` for a connect-and-idle client — is the earliest
        # (and, for a session that never calls a tool, the only) point the
        # client can be recorded.
        await self._record_client_if_visible()

        # Periodic cleanup of expired sessions
        now = datetime.now()
        if (now - self._last_cleanup).total_seconds() > (
            self._cleanup_interval_minutes * 60
        ):
            try:
                cleanup_expired_sessions(settings.session_timeout_minutes)
                self._last_cleanup = now
                logger.debug("Performed periodic session cleanup")
            except Exception as e:
                logger.error(f"Error during session cleanup: {e}")

        try:
            result = await call_next(context)
            return result
        except Exception as e:
            logger.error(f"Error in request processing: {e}")
            raise
        finally:
            # PHASE 1 FIX: Clean up request-session mapping after request completes
            with self._session_lock:
                self._active_sessions.pop(request_id, None)
            logger.debug(
                f"🧹 Cleaned up request {request_id} (session preserved in store)"
            )

    async def on_initialize(self, context: MiddlewareContext, call_next):
        """Record the client from a legacy ``initialize`` handshake.

        Pre-2026-07-28 clients open with ``initialize``; the SDK commits
        ``session.client_params`` only after this whole chain returns, so
        ``on_request`` cannot see the handshake on that first request and the
        record is read from the request message itself here. Runs after
        ``call_next`` so it carries the *negotiated* protocol version, not the
        one the client asked for. 2026-07-28 clients never send this at all
        and are recorded by ``on_request`` instead. Bookkeeping only: nothing
        here can fail the handshake.
        """
        result = await call_next(context)
        try:
            from .context import get_session_context_sync, store_session_data

            session_id = get_session_context_sync()
            if not session_id:
                with self._session_lock:
                    session_id = self._active_sessions.get(
                        self._get_request_id(context)
                    )
            if not session_id:
                return result

            mcp_client_id, mcp_client_name = self._capture_mcp_client_identity()
            if mcp_client_id:
                store_session_data(session_id, SessionKey.MCP_CLIENT_ID, mcp_client_id)
                if mcp_client_name:
                    store_session_data(
                        session_id, SessionKey.MCP_CLIENT_NAME, mcp_client_name
                    )

            params = getattr(getattr(context, "message", None), "params", None)
            record = None
            if params is not None:
                from tools.client_capabilities import client_record_from_handshake

                record = client_record_from_handshake(
                    params, getattr(result, "protocol_version", None)
                )
            rec = await self._record_client(record, mcp_client_name) or {}
            logger.info(
                "🤝 Client connected: %s %s (oauth_client=%s era=%s elicit=%s "
                "tasks=%s ui=%s) session=%s...",
                rec.get("name") or "(unnamed)",
                rec.get("version") or "",
                rec.get("oauth_client_name") or "-",
                rec.get("protocol_version") or "?",
                "+".join(rec.get("elicitation") or []) or "none",
                rec.get("tasks"),
                rec.get("ui_extension"),
                session_id[:8],
            )
        except Exception as exc:
            logger.debug(f"Could not record client at initialize: {exc}")
        return result

    async def on_call_tool(self, context: MiddlewareContext, call_next):
        """
        Handle tool execution with session context, service injection, and unified GoogleProvider authentication.

        PHASE 1 FIX: Uses instance-level session tracking for reliable session management.

        This method implements the unified OAuth architecture by:
        1. Extracting user context from GoogleProvider if available
        2. Auto-injecting user_google_email into tool calls
        3. Bridging credentials between authentication systems
        4. Providing seamless tool execution

        Args:
            context: MiddlewareContext containing tool call information
            call_next: Function to continue the middleware chain
        """
        from .context import (
            get_session_context_sync,
            get_session_data,
            store_session_data,
        )

        tool_name = context.message.name
        logger.debug(f"Processing tool call: {tool_name}")
        _note_protocol_version(context)

        request_id = self._get_request_id(context)

        # Group A / C1: credential + identity decisions must key off the stable
        # native transport session id, which IS available at tool-call time.
        # (on_request may have cached an early-phase uuid before the native id
        # existed; do not reuse that for credential isolation.)
        session_id = get_session_context_sync()
        if session_id:
            with self._session_lock:
                self._active_sessions[request_id] = session_id
        else:
            with self._session_lock:
                session_id = self._active_sessions.get(request_id)
            if not session_id:
                # Fallback: create session if on_request didn't run
                session_id = self._get_or_create_session(request_id)
                logger.debug(
                    f"⚠️ Created session in on_call_tool for {tool_name}: {session_id}"
                )
        logger.debug(f"✅ Using session for tool {tool_name}: {session_id}")

        # FastMCP Pattern: FIRST try JWT token (following FastMCP examples)
        user_email = None
        # Track which extraction path won — mirrors on_read_resource for parity.
        # Stored as SessionKey.IDENTITY_SOURCE so user://current/identity can
        # surface "jwt" vs "session" vs "oauth_file" for dual-auth diagnostics.
        _identity_source: Optional[str] = None
        logger.debug(f"🔍 Starting user extraction for tool {tool_name}")

        # Detect auth provenance (api_key vs oauth) and store in session
        auth_provenance = self._detect_auth_provenance()
        if auth_provenance and session_id:
            store_session_data(session_id, SessionKey.AUTH_PROVENANCE, auth_provenance)

        # Capture MCP client identity (DCR/CIMD client_id + client_name)
        mcp_client_id, mcp_client_name = self._capture_mcp_client_identity()
        if mcp_client_id and session_id:
            store_session_data(session_id, SessionKey.MCP_CLIENT_ID, mcp_client_id)
            if mcp_client_name:
                store_session_data(
                    session_id, SessionKey.MCP_CLIENT_NAME, mcp_client_name
                )

        # Fallback for a session whose handshake on_initialize did not see
        # (a predecessor process, a client that skipped it). No-op once
        # recorded, so the initialize-time record always wins.
        await self._record_client(oauth_client_name=mcp_client_name)

        # JWT AUTH: Primary authentication method following FastMCP pattern
        user_email = self._extract_user_from_jwt_token()
        if user_email:
            _identity_source = "jwt"
            logger.debug(
                f"🎫 Extracted user from JWT token for tool {tool_name}: {user_email}"
            )
            # Register as primary account in dual auth bridge
            self._dual_auth_bridge.set_primary_account(user_email)
            # Store in session for future use
            if session_id:
                store_session_data(session_id, SessionKey.USER_EMAIL, user_email)
            # Set context immediately
            await set_user_email_context(user_email)
            # Auto-inject into tool arguments if missing
            await self._auto_inject_email_parameter(context, user_email)
        else:
            logger.debug(f"No JWT token authentication found for tool {tool_name}")

        # GITHUB AUTH: Extract user identity from GitHub OAuth token claims
        if not user_email and auth_provenance == AuthProvenance.GITHUB_OAUTH:
            user_email = self._extract_user_from_github_token(session_id)
            if user_email:
                _identity_source = "github_oauth"
                logger.debug(
                    f"🐙 Extracted GitHub user for tool {tool_name}: {user_email}"
                )
                if session_id:
                    store_session_data(session_id, SessionKey.USER_EMAIL, user_email)
                await set_user_email_context(user_email)
                await self._auto_inject_email_parameter(context, user_email)

        # UNIFIED AUTH: Secondary - try GoogleProvider if configured
        if not user_email and self._unified_auth_enabled:
            user_email = await self._extract_user_from_google_provider()
            if user_email:
                _identity_source = "google_provider"
                logger.debug(
                    f"🔑 Extracted user from GoogleProvider for tool {tool_name}: {user_email}"
                )
                # Store in session for future use
                if session_id:
                    store_session_data(session_id, SessionKey.USER_EMAIL, user_email)
                # Set context immediately
                await set_user_email_context(user_email)
                # Auto-inject into tool arguments if missing
                await self._auto_inject_email_parameter(context, user_email)
            else:
                logger.debug(
                    f"No GoogleProvider authentication found for tool {tool_name}"
                )

        # LEGACY AUTH: Fallback to session data (OAuth authenticated)
        if not user_email and session_id:
            user_email = get_session_data(session_id, SessionKey.USER_EMAIL)
            if user_email:
                _identity_source = "session"
                logger.debug(
                    f"✅ Retrieved user email from session storage for tool {tool_name}: {user_email}"
                )
                # Also set it in context for immediate use
                await set_user_email_context(user_email)
                # Auto-inject into tool arguments
                await self._auto_inject_email_parameter(context, user_email)
            else:
                logger.debug(
                    f"⚠️ No user email in session storage for session {session_id}"
                )

        # OAUTH FILE FALLBACK: Check for stored OAuth authentication data
        # Skip for API key / per-user key sessions — they must not inherit another user's identity
        if not user_email and auth_provenance not in (
            AuthProvenance.API_KEY,
            AuthProvenance.USER_API_KEY,
        ):
            user_email = self._load_oauth_authentication_data()
            if user_email:
                _identity_source = "oauth_file"
                logger.debug(
                    f"✅ Retrieved user email from OAuth authentication file for tool {tool_name}: {user_email}"
                )
                # Register as secondary account in dual auth bridge
                self._dual_auth_bridge.add_secondary_account(user_email)
                # Store in session for future use
                if session_id:
                    store_session_data(session_id, SessionKey.USER_EMAIL, user_email)
                # Set context immediately
                await set_user_email_context(user_email)
                # Auto-inject into tool arguments if missing
                await self._auto_inject_email_parameter(context, user_email)
            else:
                logger.debug(f"No OAuth authentication file found for tool {tool_name}")

        # LEGACY AUTH: Fallback to tool arguments
        if not user_email:
            user_email = self._extract_user_email(context)
            if user_email:
                logger.debug(
                    f"🔍 DEBUG: Extracted user email from tool arguments for tool {tool_name}: {user_email}"
                )
                # Check if this is a known account or register as secondary
                if not (
                    self._dual_auth_bridge.is_primary_account(user_email)
                    or self._dual_auth_bridge.is_secondary_account(user_email)
                ):
                    self._dual_auth_bridge.add_secondary_account(user_email)
                # Store it in session for future use
                if session_id and tool_name == "start_google_auth":
                    # Store as unverified requested email — NOT as session identity
                    store_session_data(
                        session_id, SessionKey.REQUESTED_EMAIL, user_email
                    )
                    logger.debug(
                        f"📝 Stored LLM-guessed email as REQUESTED_EMAIL (not identity): {user_email}"
                    )
                elif session_id:
                    store_session_data(session_id, SessionKey.USER_EMAIL, user_email)
            if user_email:
                _identity_source = "tool_args"
            else:
                logger.debug(
                    f"🔍 DEBUG: No user email found in tool arguments for tool {tool_name}"
                )

        # Persist which extraction path resolved the identity — read back by
        # user://current/identity to expose jwt/session/oauth_file/tool_args.
        if _identity_source and session_id:
            store_session_data(session_id, SessionKey.IDENTITY_SOURCE, _identity_source)

        # CREDENTIAL CROSS-CHECK: If per-user API key resolves to an email
        # with no credentials on disk, fall back to .oauth_authentication.json
        if user_email and auth_provenance == AuthProvenance.USER_API_KEY:
            try:
                _safe = user_email.replace("@", "_at_").replace(".", "_")
                _creds_dir = Path(settings.credentials_dir)
                _has_creds = (_creds_dir / f"{_safe}_credentials.json").exists() or (
                    _creds_dir / f"{_safe}_credentials.enc"
                ).exists()
                if not _has_creds:
                    _oauth_email = self._load_oauth_authentication_data()
                    if _oauth_email and _oauth_email.lower() != user_email.lower():
                        logger.warning(
                            f"API key bound to {user_email} but no credentials found. "
                            f"Falling back to OAuth email {_oauth_email}."
                        )
                        user_email = _oauth_email
                        if session_id:
                            store_session_data(
                                session_id, SessionKey.USER_EMAIL, user_email
                            )
                        await set_user_email_context(user_email)
                        await self._auto_inject_email_parameter(context, user_email)
            except Exception as e:
                logger.debug(f"Credential cross-check failed: {e}")

        # Emit notifications/resources/updated for user://current/* only when
        # the identity we're *notifying about* changes. `IDENTITY_NOTIFIED`
        # records the last email we emitted for on this session, so steady
        # state is zero emits and a stray identity oscillation within one
        # session still only fires once per actual change.
        last_notified = (
            get_session_data(session_id, SessionKey.IDENTITY_NOTIFIED)
            if session_id
            else None
        )
        if (user_email or None) != (last_notified or None):
            # NOTE: emit fires before the credential-isolation block below.
            # If isolation later rejects this call, the client will receive an
            # identity notification for a session it can't use.  This is
            # intentional — the identity *did* resolve in session storage, so
            # the client re-reading user://current/identity will see accurate
            # state; the failed tool call is an orthogonal error.
            await self._notify_identity_changed(
                context,
                previous_email=last_notified,
                new_email=user_email,
            )
            if session_id:
                # Store None (not "") so the dedup key is cleanly absent for
                # unauthenticated states rather than holding a falsy sentinel.
                store_session_data(session_id, SessionKey.IDENTITY_NOTIFIED, user_email)

        # CREDENTIAL ISOLATION: Shared API key sessions can only use credentials
        # they created via start_google_auth in this session.
        # Ownership is tracked per-session (not global) to prevent cross-session leakage.
        if auth_provenance == AuthProvenance.API_KEY:
            # CodeMode meta-tools (tags, search, get_schema, execute) are transport
            # wrappers — they don't access Google credentials directly, so exempt
            # them from credential isolation.  The *inner* tool calls they dispatch
            # will go through on_call_tool again with the real tool_name.
            if tool_name in self._CODE_MODE_TOOLS:
                logger.debug(
                    f"🔓 Skipping credential isolation for CodeMode meta-tool: {tool_name}"
                )
            else:
                # Shared API key has no email claim — check tool arguments for target email
                tool_args = getattr(context.message, "arguments", {}) or {}
                target_email = (
                    (tool_args.get("user_google_email") or "").lower().strip()
                )

                # Also check the resolved user_email (from session data or fallback)
                effective_email = target_email or (user_email or "").lower().strip()

                if effective_email:
                    # Load per-session owned accounts from session storage
                    owned_raw = (
                        get_session_data(session_id, SessionKey.API_KEY_OWNED_ACCOUNTS)
                        if session_id
                        else None
                    )
                    owned_accounts = set(owned_raw) if owned_raw else set()

                    if tool_name == "start_google_auth":
                        # Register this email as owned by THIS session
                        owned_accounts.add(effective_email)
                        if session_id:
                            store_session_data(
                                session_id,
                                SessionKey.API_KEY_OWNED_ACCOUNTS,
                                list(owned_accounts),
                            )
                        logger.info(
                            f"🔑 Registered API key owned account (session-scoped): {redact_email(effective_email)}"
                        )
                    elif effective_email not in owned_accounts:
                        # Auto-register if credentials exist on disk for this
                        # email — supports multi-account sessions where the same
                        # API key user has encrypted envelopes for multiple
                        # Google accounts.
                        _auto_registered = False
                        try:
                            _safe = effective_email.replace("@", "_at_").replace(
                                ".", "_"
                            )
                            _creds_dir = Path(settings.credentials_dir)
                            if (_creds_dir / f"{_safe}_credentials.json").exists() or (
                                _creds_dir / f"{_safe}_credentials.enc"
                            ).exists():
                                owned_accounts.add(effective_email)
                                if session_id:
                                    store_session_data(
                                        session_id,
                                        SessionKey.API_KEY_OWNED_ACCOUNTS,
                                        list(owned_accounts),
                                    )
                                logger.info(
                                    f"🔑 Auto-registered {effective_email} "
                                    f"(credentials exist on disk)"
                                )
                                _auto_registered = True
                        except Exception as e:
                            logger.debug(f"Credential existence check failed: {e}")

                        if not _auto_registered:
                            from .audit import log_security_event

                            log_security_event(
                                "api_key_credential_access_blocked",
                                user_email=effective_email,
                                details={
                                    "tool_name": tool_name,
                                    "session_id": session_id,
                                    "reason": "API key session attempted to use credentials it did not create",
                                },
                            )
                            raise ValueError(
                                f"API key sessions can only access credentials they created. "
                                f"No credentials found for {effective_email} in this API key session.\n\n"
                                f"Run `start_google_auth` with your email to create credentials."
                            )

        # SEED SESSION_AUTHED_EMAILS: Ensure the session's authenticated email
        # (from OAuth, JWT, API key, etc.) is recorded so that subsequent
        # start_google_auth calls for OTHER emails can discover it and link.
        # Skip for start_google_auth — its email is an LLM guess, not verified.
        if session_id and user_email and tool_name != "start_google_auth":
            _existing_authed = set(
                get_session_data(session_id, SessionKey.SESSION_AUTHED_EMAILS) or []
            )
            _norm_email = user_email.lower().strip()
            if _norm_email not in _existing_authed:
                _existing_authed.add(_norm_email)
                store_session_data(
                    session_id,
                    SessionKey.SESSION_AUTHED_EMAILS,
                    sorted(_existing_authed),
                )
                logger.debug(
                    f"🔗 Seeded SESSION_AUTHED_EMAILS with {_norm_email} "
                    f"(now {len(_existing_authed)} email(s))"
                )

        # SESSION-LEVEL ACCOUNT LINKING: When start_google_auth is called for
        # a new email, create pending links to ALL previously-authenticated
        # emails in this session.  This works for every auth type (OAuth,
        # API key, per-user key) — not just per-user key sessions.
        if tool_name == "start_google_auth" and session_id:
            from auth.user_api_keys import request_link

            tool_args = getattr(context.message, "arguments", {}) or {}
            target_email = (tool_args.get("user_google_email") or "").lower().strip()

            if target_email:
                # Load previously authenticated emails in this session
                prev_raw = (
                    get_session_data(session_id, SessionKey.SESSION_AUTHED_EMAILS) or []
                )
                prev_emails = set(prev_raw)

                # Determine link method and enforce time window for API key sessions.
                # API key sessions can only create links within 30 minutes of
                # key creation; after that, OAuth is required.
                if auth_provenance == AuthProvenance.OAUTH:
                    _link_method = "oauth"
                    _link_allowed = True
                elif auth_provenance == AuthProvenance.USER_API_KEY:
                    _link_method = "api_key"
                    from auth.user_api_keys import is_key_within_link_window

                    _link_allowed = is_key_within_link_window(user_email or "")
                    if not _link_allowed:
                        logger.warning(
                            f"🔗 API key link window expired for {user_email} → {target_email}. "
                            f"OAuth required to establish new links."
                        )
                else:
                    _link_method = "session"
                    _link_allowed = True

                # Queue pending links to every prior email in this session
                for prev in prev_emails:
                    if prev != target_email and _link_allowed:
                        request_link(prev, target_email, method=_link_method)
                        logger.info(
                            f"🔗 {_link_method} link: {redact_email(prev)} → {redact_email(target_email)} "
                            f"(deferred until OAuth completes)"
                        )

                # Record this email in the session's authenticated set
                prev_emails.add(target_email)
                store_session_data(
                    session_id, SessionKey.SESSION_AUTHED_EMAILS, sorted(prev_emails)
                )

        # PER-USER API KEY: can access bound email + linked accounts.
        if auth_provenance == AuthProvenance.USER_API_KEY:
            from auth.user_api_keys import get_accessible_emails

            # Stash the bearer token in session for per-user credential decryption.
            # The token IS the per-user API key — needed to derive the Fernet key
            # for encrypted credential files (split-key model).
            try:
                from fastmcp.server.dependencies import get_access_token as _gat

                _at = _gat()
                if _at and hasattr(_at, "token") and session_id:
                    store_session_data(
                        session_id, SessionKey.PER_USER_ENCRYPTION_KEY, _at.token
                    )
            except Exception:
                pass

            key_email = user_email  # From JWT claims (always the key-bound email)

            # Check tool arguments for a different target email
            tool_args = getattr(context.message, "arguments", {}) or {}
            target_email = tool_args.get("user_google_email", "")
            if target_email:
                target_email = target_email.lower().strip()

            if (
                tool_name != "start_google_auth"
                and target_email
                and key_email
                and target_email != key_email.lower()
            ):
                # Accessing a different account — check if linked
                accessible = get_accessible_emails(key_email)
                if target_email not in {e.lower() for e in accessible}:
                    from .audit import log_security_event

                    log_security_event(
                        "user_api_key_access_blocked",
                        user_email=target_email,
                        details={
                            "tool_name": tool_name,
                            "key_email": key_email,
                            "accessible_emails": sorted(accessible),
                            "reason": "Per-user key attempted to access unlinked account",
                        },
                    )
                    raise ValueError(
                        f"Your API key ({key_email}) does not have access to {target_email}.\n"
                        f"Accessible accounts: {', '.join(sorted(accessible))}\n\n"
                        f"Run `start_google_auth` with {target_email} to link it to your key."
                    )

        # Set user email context if found
        if user_email:
            await set_user_email_context(user_email)
            logger.debug(
                f"🔍 DEBUG: Set user email context for tool {tool_name}: {user_email}"
            )

            # Bridge credentials if needed (GoogleProvider → Legacy)
            if self._unified_auth_enabled:
                await self._bridge_credentials_if_needed(user_email)
        else:
            logger.debug(f"🔍 DEBUG: No user email available for tool {tool_name}")

        # Handle service injection if enabled
        if self._service_injection_enabled:
            await self._inject_services(tool_name, user_email)

        try:
            result = await call_next(context)
            logger.debug(f"Tool {tool_name} executed successfully")
            return result
        except Exception as e:
            logger.error(f"Error executing tool {tool_name}: {e}")
            raise

    async def on_read_resource(self, context: MiddlewareContext, call_next):
        """
        Handle resource access with session context and unified GoogleProvider authentication.

        PHASE 1 FIX: Uses instance-level session tracking for reliable session management.

        This method implements the unified OAuth architecture for resource access by:
        1. Extracting user context from GoogleProvider if available
        2. Setting user email context for resource authentication
        3. Bridging credentials between authentication systems
        4. Ensuring resources work immediately after OAuth authentication

        Args:
            context: MiddlewareContext containing resource access information
            call_next: Function to continue the middleware chain
        """
        from .context import get_session_data, store_session_data

        resource_uri = str(context.message.uri) if context.message.uri else "unknown"
        logger.debug(f"Processing resource access: {resource_uri}")

        # PHASE 1 FIX: Get session from instance tracking (reliable and context-independent)
        request_id = self._get_request_id(context)

        with self._session_lock:
            session_id = self._active_sessions.get(request_id)

        if not session_id:
            # Fallback: create session if needed (shouldn't happen normally)
            session_id = self._get_or_create_session(request_id)
            logger.debug(
                f"⚠️ Created session in on_read_resource for {resource_uri}: {session_id}"
            )
        else:
            logger.debug(f"✅ Using session for resource {resource_uri}: {session_id}")

        # FastMCP Pattern: FIRST try JWT token (following FastMCP examples)
        user_email = None
        # Track which extraction path won so we can record it as IDENTITY_SOURCE
        # after the chain — makes dual-auth (client-side OAuth vs
        # server-side start_google_auth) distinguishable on the resource read.
        _identity_source: Optional[str] = None
        logger.debug(f"🔍 Starting user extraction for resource {resource_uri}")

        # Detect auth provenance and store in session so clients inspecting
        # `user://current/identity` on resource-only sessions can see whether
        # the client is api-key vs oauth — previously only recorded during
        # tool calls, which left resource-only sessions reporting null.
        auth_provenance = self._detect_auth_provenance()
        if auth_provenance and session_id:
            store_session_data(session_id, SessionKey.AUTH_PROVENANCE, auth_provenance)

        # Capture MCP client identity (DCR/CIMD client_id + client_name)
        mcp_client_id, mcp_client_name = self._capture_mcp_client_identity()
        if mcp_client_id and session_id:
            store_session_data(session_id, SessionKey.MCP_CLIENT_ID, mcp_client_id)
            if mcp_client_name:
                store_session_data(
                    session_id, SessionKey.MCP_CLIENT_NAME, mcp_client_name
                )

        # Fallback for a session whose handshake on_initialize did not see
        # (a predecessor process, a client that skipped it). No-op once
        # recorded, so the initialize-time record always wins.
        await self._record_client(oauth_client_name=mcp_client_name)

        # JWT AUTH: Primary authentication method following FastMCP pattern
        user_email = self._extract_user_from_jwt_token()
        if user_email:
            _identity_source = "jwt"
            logger.debug(
                f"🎫 Extracted user from JWT token for resource {resource_uri}: {redact_email(user_email)}"
            )
            # Store in session for future use
            if session_id:
                store_session_data(session_id, SessionKey.USER_EMAIL, user_email)
            # Set context immediately
            await set_user_email_context(user_email)
        else:
            logger.debug(
                f"No JWT token authentication found for resource {resource_uri}"
            )

        # UNIFIED AUTH: Secondary - try GoogleProvider if configured
        if not user_email and self._unified_auth_enabled:
            user_email = await self._extract_user_from_google_provider()
            if user_email:
                _identity_source = "google_provider"
                logger.debug(
                    f"🔑 Extracted user from GoogleProvider for resource {resource_uri}: {redact_email(user_email)}"
                )
                # Store in session for future use
                if session_id:
                    store_session_data(session_id, SessionKey.USER_EMAIL, user_email)
                # Set context immediately
                await set_user_email_context(user_email)
            else:
                logger.debug(
                    f"No GoogleProvider authentication found for resource {resource_uri}"
                )

        # LEGACY AUTH: Fallback to session data (OAuth authenticated)
        if not user_email and session_id:
            user_email = get_session_data(session_id, SessionKey.USER_EMAIL)
            if user_email:
                _identity_source = "session"
                logger.debug(
                    f"✅ Retrieved user email from session storage for resource {resource_uri}: {redact_email(user_email)}"
                )
                # Also set it in context for immediate use
                await set_user_email_context(user_email)
            else:
                logger.debug(
                    f"⚠️ No user email in session storage for session {session_id}"
                )

        # OAUTH FILE FALLBACK: Check for stored OAuth authentication data
        # Skip for API key / per-user key sessions — they must not inherit another user's identity
        auth_provenance = (
            get_session_data(session_id, SessionKey.AUTH_PROVENANCE)
            if session_id
            else None
        )
        if not user_email and auth_provenance not in (
            AuthProvenance.API_KEY,
            AuthProvenance.USER_API_KEY,
        ):
            user_email = self._load_oauth_authentication_data()
            if user_email:
                _identity_source = "oauth_file"
                logger.debug(
                    f"✅ Retrieved user email from OAuth authentication file for resource {resource_uri}: {redact_email(user_email)}"
                )
                # Store in session for future use
                if session_id:
                    store_session_data(session_id, SessionKey.USER_EMAIL, user_email)
                # Set context immediately
                await set_user_email_context(user_email)
            else:
                logger.debug(
                    f"No OAuth authentication file found for resource {resource_uri}"
                )

        # Record which path won — exposed via user://current/identity
        if _identity_source and session_id:
            store_session_data(session_id, SessionKey.IDENTITY_SOURCE, _identity_source)

        # Set user email context if found
        if user_email:
            await set_user_email_context(user_email)
            logger.debug(
                f"🔍 DEBUG: Set user email context for resource {resource_uri}: {user_email}"
            )

            # Bridge credentials if needed (GoogleProvider → Legacy)
            if self._unified_auth_enabled:
                await self._bridge_credentials_if_needed(user_email)
        else:
            logger.debug(
                f"🔍 DEBUG: No user email available for resource {resource_uri}"
            )

        try:
            result = await call_next(context)
            logger.debug(f"Resource {resource_uri} accessed successfully")
            return result
        except Exception as e:
            logger.error(f"Error accessing resource {resource_uri}: {e}")
            raise

    def _extract_user_email(self, context: MiddlewareContext) -> str:
        """
        Extract user email from tool arguments.

        Common parameter names: user_email, user_google_email, email
        """
        try:
            # Get arguments from the message
            if context.message.arguments:
                args = context.message.arguments

                # Try common user email parameter names
                for param_name in [
                    "user_email",
                    "user_google_email",
                    "email",
                    "google_email",
                ]:
                    if param_name in args and args[param_name]:
                        return args[param_name]

            logger.debug("No user email found in tool arguments")
            return None

        except Exception as e:
            logger.warning(f"Error extracting user email from tool arguments: {e}")
            return None

    async def _inject_services(self, tool_name: str, user_email: str):
        """
        Inject requested Google services into the context using secure credential loading.

        Args:
            tool_name: Name of the tool being executed
            user_email: User's email address for service authentication
        """
        if not user_email:
            logger.debug(
                f"No user email available for service injection in tool: {tool_name}"
            )
            return

        # Get pending service requests
        pending_requests = await _get_pending_service_requests()

        if not pending_requests:
            logger.debug(f"No pending service requests for tool: {tool_name}")
            return

        logger.debug(
            f"🔧 Injecting {len(pending_requests)} Google services for tool: {tool_name} (storage: {self._storage_mode.value})"
        )

        # Fulfill each service request
        for service_key, service_data in pending_requests.items():
            try:
                service_type = service_data["service_type"]
                scopes = service_data["scopes"]
                version = service_data["version"]
                cache_enabled = service_data["cache_enabled"]

                logger.debug(
                    f"Creating {service_type} service for {redact_email(user_email)}"
                )

                # Create the Google service using the new credential management
                service = await get_google_service(
                    user_email=user_email,
                    service_type=service_type,
                    scopes=scopes,
                    version=version,
                    cache_enabled=cache_enabled,
                )

                # Inject the service into context
                await _set_injected_service(service_key, service)

                logger.debug(
                    f"✅ Successfully injected {service_type} service "
                    f"for {user_email} in tool {tool_name}"
                )

            except GoogleServiceError as e:
                error_msg = (
                    f"Failed to create {service_data['service_type']} service: {str(e)}"
                )
                logger.error(f"❌ Service injection error for {tool_name}: {error_msg}")
                await _set_service_error(service_key, error_msg)

            except Exception as e:
                error_msg = f"Unexpected error creating {service_data['service_type']} service: {str(e)}"
                logger.error(f"❌ Service injection error for {tool_name}: {error_msg}")
                await _set_service_error(service_key, error_msg)

    def enable_service_injection(self, enabled: bool = True):
        """Enable or disable automatic service injection."""
        self._service_injection_enabled = enabled
        logger.debug(f"Service injection {'enabled' if enabled else 'disabled'}")

    @staticmethod
    def _derive_fernet_key(secret: str) -> bytes:
        """Derive a Fernet-compatible key from a secret string using HKDF.

        Uses HKDF-SHA256 to derive a 32-byte key from the secret, then
        base64url-encodes it for Fernet compatibility.

        Args:
            secret: The secret to derive from (e.g., MCP_API_KEY).

        Returns:
            Base64url-encoded 32-byte key suitable for Fernet.
        """
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"mcp-google-workspace-v1",
            info=b"credential-encryption",
        )
        return base64.urlsafe_b64encode(hkdf.derive(secret.encode()))

    def _get_server_secret(self) -> bytes:
        """Return the server-side secret used as HKDF salt for per-user encryption.

        This is the `.auth_encryption_key` file content.  If the file doesn't
        exist yet (fresh install), one is generated.  The secret never leaves
        the server, ensuring that per-user API keys alone cannot decrypt
        credential files.
        """
        key_path = Path(settings.credentials_dir) / ".auth_encryption_key"
        if key_path.exists():
            with open(key_path, "rb") as f:
                return f.read()
        # Generate and persist a new server secret
        from cryptography.fernet import Fernet

        key_bytes = Fernet.generate_key()
        key_path.parent.mkdir(parents=True, exist_ok=True)
        with open(key_path, "wb") as f:
            f.write(key_bytes)
        try:
            key_path.chmod(0o600)
        except OSError:
            logger.warning(
                "Could not set restrictive permissions on server secret "
                f"(.auth_encryption_key) — file may be world-readable"
            )
        return key_bytes

    def derive_per_user_fernet_key(self, per_user_key: str) -> bytes:
        """Derive a Fernet key from a per-user API key + server secret.

        Split-key model: decryption requires BOTH the per-user key (held by
        the user, shown once) AND the server secret (on disk, never exposed).
        Neither half alone is sufficient.

        Args:
            per_user_key: The plaintext per-user API key (bearer token).

        Returns:
            Base64url-encoded 32-byte Fernet key.
        """
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        server_secret = self._get_server_secret()
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=server_secret,
            info=b"per-user-credential-encryption-v1",
        )
        return base64.urlsafe_b64encode(hkdf.derive(per_user_key.encode()))

    def _derive_oauth_recipient_key(self, google_sub: str, password: str = "") -> str:
        """Derive a deterministic recipient key for OAuth identity-based decryption.

        Uses Google's immutable account ID (``sub``) as the identity component.
        This is non-public — an attacker cannot derive it from just the email
        address; they'd need to actually complete OAuth for the Google account.

        When a ``password`` is provided it is mixed into the derivation,
        requiring the OAuth session to also know the passphrase.

        Security model: requires the server secret (on disk, 0600) AND the
        Google ``sub`` (only obtainable via OAuth) AND the optional password.

        Args:
            google_sub: Google's immutable numeric account ID (from ``sub`` claim).
            password: Optional passphrase set by the credential owner.

        Returns:
            A deterministic string key that can be passed to derive_per_user_fernet_key.
        """
        import hashlib

        server_secret = self._get_server_secret()
        material = (
            server_secret + b":oauth-identity-recipient-v2:" + google_sub.encode()
        )
        if password:
            material += b":" + password.encode()
        return hashlib.sha256(material).hexdigest()

    def _resolve_oauth_recipient_key(
        self,
        google_sub: Optional[str],
        normalized_email: str,
        password: str = "",
    ) -> Optional[str]:
        """Derive the OAuth recipient key for an email, respecting linkage prefs.

        The password is passed in from the caller (form submission or session),
        never read from disk.

        Returns None if cross-OAuth is disabled or google_sub is unavailable.
        """
        if not google_sub:
            return None
        try:
            from auth.user_api_keys import get_oauth_linkage

            linkage = get_oauth_linkage(normalized_email)
            if not linkage.get("enabled", True):
                return None
            return self._derive_oauth_recipient_key(google_sub, password=password)
        except Exception:
            return self._derive_oauth_recipient_key(google_sub, password=password)

    def _resolve_oauth_recipient_key_for_load(
        self,
        google_sub: Optional[str],
        normalized_email: str,
        session_password: str = "",
    ) -> list:
        """Build list of OAuth recipient keys to try during decryption.

        Tries session-provided password first, then no-password fallback.
        """
        if not google_sub:
            return []
        keys = []
        if session_password:
            keys.append(
                self._derive_oauth_recipient_key(google_sub, password=session_password)
            )
        # Always try without password (covers default no-password envelopes)
        keys.append(self._derive_oauth_recipient_key(google_sub))
        return keys

    def _try_decrypt_with_keys(
        self,
        path: Path,
        per_user_key: Optional[str],
        google_sub: Optional[str],
        normalized_email: str,
    ) -> Optional[Credentials]:
        """Try decrypting a credential file with all available keys.

        Priority: per-user key → OAuth recipient (with session password) → OAuth (no password).
        """
        keys_to_try = []
        if per_user_key:
            keys_to_try.append(per_user_key)

        if google_sub:
            # Get passphrase from current session first; fall back to scan
            # to avoid cross-session leakage in multi-user scenarios.
            session_password = ""
            try:
                from .context import (
                    get_session_context_sync,
                    get_session_data,
                    list_sessions,
                )

                current_sid = get_session_context_sync()
                if current_sid:
                    session_password = (
                        get_session_data(current_sid, SessionKey.OAUTH_LINKAGE_PASSWORD)
                        or ""
                    )
                if not session_password:
                    # Fallback for contexts without FastMCP session (e.g. OAuth callback)
                    for sid in reversed(list_sessions()):
                        pwd = get_session_data(sid, SessionKey.OAUTH_LINKAGE_PASSWORD)
                        if pwd:
                            session_password = pwd
                            break
            except Exception:
                pass
            keys_to_try.extend(
                self._resolve_oauth_recipient_key_for_load(
                    google_sub, normalized_email, session_password
                )
            )

        for key in keys_to_try:
            try:
                creds = self._load_encrypted_file(path, key)
                if creds:
                    return creds
            except Exception:
                continue
        return None

    def _save_encrypted_with_recipients(
        self,
        path: Path,
        credentials: Credentials,
        per_user_key: Optional[str],
        additional_keys: Optional[list],
        oauth_recipient_key: Optional[str],
        normalized_email: str,
    ) -> None:
        """Save credentials with per-user + OAuth recipients, with proper fallbacks.

        On re-auth without per_user_key, reuses the existing envelope's CEK so
        that all existing recipient wrapped CEKs remain valid. New credential
        data is re-encrypted with the same CEK, and any new recipients (e.g.
        updated OAuth key) are added.
        """
        if per_user_key:
            # Fresh encryption with per-user key as primary recipient
            all_additional = list(additional_keys or [])
            if oauth_recipient_key:
                all_additional.append(oauth_recipient_key)
            self._save_per_user_encrypted(
                path,
                credentials,
                per_user_key,
                additional_keys=all_additional if all_additional else None,
            )
            logger.info(
                f"🔐 Saved per-user encrypted credentials for {redact_email(normalized_email)}"
                + (" (+OAuth recipient)" if oauth_recipient_key else "")
            )
        elif oauth_recipient_key and path.exists():
            # Re-auth without per_user_key: reuse existing CEK to preserve
            # all recipient access (per-user key, linked accounts, etc.)
            reused = self._reauth_reuse_cek(
                path,
                credentials,
                oauth_recipient_key,
                additional_keys,
                normalized_email,
            )
            if not reused:
                # Fallback: fresh envelope with only OAuth recipient
                self._save_per_user_encrypted(
                    path,
                    credentials,
                    oauth_recipient_key,
                    additional_keys=additional_keys,
                )
                logger.info(
                    f"🔐 Saved OAuth-only encrypted credentials for {redact_email(normalized_email)}"
                )
        elif oauth_recipient_key:
            # First auth with only OAuth recipient (no existing envelope)
            self._save_per_user_encrypted(
                path,
                credentials,
                oauth_recipient_key,
                additional_keys=additional_keys,
            )
            logger.info(
                f"🔐 Saved OAuth-recipient encrypted credentials for {normalized_email}"
            )
        else:
            # No per-user key or OAuth recipient — use server-keyed envelope
            # so the file is always in standard envelope format (v2 JSON)
            self._save_server_keyed_envelope(path, credentials, normalized_email)

    def _reauth_reuse_cek(
        self,
        path: Path,
        credentials: Credentials,
        oauth_recipient_key: str,
        additional_keys: Optional[list],
        normalized_email: str,
    ) -> bool:
        """Re-encrypt credentials reusing the existing envelope's CEK.

        This preserves all existing recipients (per-user key, linked accounts)
        without needing their plaintext keys. The existing CEK is recovered
        using any available recipient key (OAuth or per-user), then the new
        credential data is encrypted with the same CEK. All wrapped CEKs
        remain valid.

        Returns True if successful, False if fallback is needed.
        """
        from cryptography.fernet import Fernet

        try:
            old_envelope = json.loads(path.read_text())
            if old_envelope.get("v") != 2 or "recipients" not in old_envelope:
                return False

            # Try to recover the old CEK using any available key
            cek = None
            # Try OAuth recipient key first (we always have this)
            oauth_kid = self._key_id(oauth_recipient_key)
            for try_key in [oauth_recipient_key] + (additional_keys or []):
                try_kid = self._key_id(try_key)
                wrapped_cek_b64 = old_envelope["recipients"].get(try_kid)
                if wrapped_cek_b64:
                    wrapper_fernet = Fernet(self.derive_per_user_fernet_key(try_key))
                    wrapped_cek = base64.urlsafe_b64decode(wrapped_cek_b64.encode())
                    cek = wrapper_fernet.decrypt(wrapped_cek)
                    break

            if not cek:
                logger.debug(
                    f"Could not recover CEK from existing envelope for {normalized_email}"
                )
                return False

            # Re-encrypt new credential data with the same CEK
            creds_data = {
                "token": credentials.token,
                "refresh_token": credentials.refresh_token,
                "token_uri": credentials.token_uri,
                "client_id": credentials.client_id,
                "client_secret": credentials.client_secret,
                "scopes": credentials.scopes,
                "expiry": credentials.expiry.isoformat()
                if credentials.expiry
                else None,
                "encrypted_at": datetime.now().isoformat(),
            }
            encrypted_creds = Fernet(cek).encrypt(json.dumps(creds_data).encode())

            # Keep all existing recipients, add new ones if not present
            recipients = dict(old_envelope["recipients"])
            for new_key in [oauth_recipient_key] + (additional_keys or []):
                new_kid = self._key_id(new_key)
                if new_kid not in recipients:
                    wrapper_fernet = Fernet(self.derive_per_user_fernet_key(new_key))
                    wrapped_cek = wrapper_fernet.encrypt(cek)
                    recipients[new_kid] = base64.urlsafe_b64encode(wrapped_cek).decode()

            # Build updated envelope
            envelope = {
                "v": 2,
                "enc": "per_user",
                "recipients": recipients,
                "data": base64.urlsafe_b64encode(encrypted_creds).decode(),
            }
            envelope["hmac"] = self._compute_envelope_hmac(envelope)

            with open(path, "w") as f:
                json.dump(envelope, f)

            self._zero_bytes(cek)

            logger.info(
                f"🔐 Re-auth: reused CEK for {normalized_email}, "
                f"{len(recipients)} recipient(s) preserved"
            )
            return True

        except Exception as e:
            logger.warning(
                f"CEK reuse failed for {redact_email(normalized_email)}: {e}"
            )
            return False

    def _setup_encryption(self):
        """Setup encryption for secure credential storage.

        Key derivation priority:
        1. Explicit ``encryption_key`` parameter (base64-encoded)
        2. Derived from ``MCP_API_KEY`` env var via HKDF — crypto-binds
           credential files to the API secret so they are undecryptable
           without it.
        3. Auto-generated random server key stored in ``.auth_encryption_key``
           (fallback when no API key is configured).

        When switching from server key → MCP_API_KEY derivation, the old
        server key is kept as ``_legacy_fernet`` so existing credential
        files can still be decrypted (and transparently re-encrypted on
        next save).
        """
        try:
            if self._encryption_key:
                # Use provided key
                key_bytes = base64.urlsafe_b64decode(self._encryption_key.encode())
                self._key_source = "explicit"
            else:
                # Priority: MCP_API_KEY derivation > auto-generated server key
                mcp_api_key = os.getenv("MCP_API_KEY", "")
                if mcp_api_key:
                    key_bytes = self._derive_fernet_key(mcp_api_key)
                    self._key_source = "mcp_api_key"
                    logger.info(
                        "🔐 Encryption key derived from MCP_API_KEY (crypto-bound)"
                    )
                else:
                    # Fallback: auto-generated random server key
                    key_path = Path(settings.credentials_dir) / ".auth_encryption_key"

                    if key_path.exists():
                        with open(key_path, "rb") as f:
                            key_bytes = f.read()
                    else:
                        # Generate new key
                        key_bytes = base64.urlsafe_b64encode(secrets.token_bytes(32))
                        key_path.parent.mkdir(parents=True, exist_ok=True)

                        with open(key_path, "wb") as f:
                            f.write(key_bytes)

                        # Set restrictive permissions
                        try:
                            key_path.chmod(0o600)
                        except (OSError, AttributeError):
                            logger.warning(
                                "Could not set restrictive permissions on encryption key"
                            )
                    self._key_source = "server_key"

            # Import here to avoid dependency issues if cryptography not installed
            from cryptography.fernet import Fernet

            self._fernet = Fernet(key_bytes)

            # Migration: keep legacy server key for decrypting old credentials
            # when we've switched to MCP_API_KEY-derived encryption.
            if self._key_source == "mcp_api_key":
                legacy_path = Path(settings.credentials_dir) / ".auth_encryption_key"
                if legacy_path.exists():
                    try:
                        with open(legacy_path, "rb") as f:
                            legacy_key = f.read()
                        self._legacy_fernet = Fernet(legacy_key)
                        logger.debug(
                            "🔄 Legacy server key loaded for credential migration"
                        )
                    except Exception:
                        pass

            logger.debug("✅ Encryption initialized for secure credential storage")

        except ImportError:
            logger.error(
                "❌ cryptography package required for encrypted storage. Install with: pip install cryptography"
            )
            logger.debug("🔄 Falling back to plaintext storage...")
            self._storage_mode = CredentialStorageMode.FILE_PLAINTEXT
        except Exception as e:
            logger.error(f"❌ Failed to setup encryption: {e}")
            logger.debug("🔄 Falling back to plaintext storage...")
            self._storage_mode = CredentialStorageMode.FILE_PLAINTEXT

    def _encrypt_credentials(self, credentials: Credentials) -> str:
        """Encrypt credentials for secure storage."""
        if not hasattr(self, "_fernet"):
            raise RuntimeError("Encryption not initialized")

        creds_data = {
            "token": credentials.token,
            "refresh_token": credentials.refresh_token,
            "token_uri": credentials.token_uri,
            "client_id": credentials.client_id,
            "client_secret": credentials.client_secret,
            "scopes": credentials.scopes,
            "expiry": credentials.expiry.isoformat() if credentials.expiry else None,
            "encrypted_at": datetime.now().isoformat(),
            "storage_mode": self._storage_mode.value,
        }

        json_data = json.dumps(creds_data).encode()
        encrypted_data = self._fernet.encrypt(json_data)
        return base64.urlsafe_b64encode(encrypted_data).decode()

    def _decrypt_credentials(self, encrypted_data: str) -> Credentials:
        """Decrypt and reconstruct credentials.

        Tries the primary Fernet key first.  If that fails and a legacy
        server key exists (migration from random key → MCP_API_KEY-derived
        key), retries with the legacy key so existing credential files are
        not orphaned.
        """
        if not hasattr(self, "_fernet"):
            raise RuntimeError("Encryption not initialized")

        try:
            encrypted_bytes = base64.urlsafe_b64decode(encrypted_data.encode())

            try:
                decrypted_data = self._fernet.decrypt(encrypted_bytes)
            except Exception:
                # Migration fallback: try legacy server key
                if hasattr(self, "_legacy_fernet"):
                    logger.info(
                        "🔄 Primary key failed — decrypting with legacy server key "
                        "(credentials will be re-encrypted with derived key on next save)"
                    )
                    decrypted_data = self._legacy_fernet.decrypt(encrypted_bytes)
                else:
                    raise

            creds_data = json.loads(decrypted_data.decode())

            credentials = Credentials(
                token=creds_data["token"],
                refresh_token=creds_data["refresh_token"],
                token_uri=creds_data.get(
                    "token_uri", "https://oauth2.googleapis.com/token"
                ),
                client_id=creds_data["client_id"],
                client_secret=creds_data["client_secret"],
                scopes=creds_data.get("scopes", settings.drive_scopes),
            )

            if creds_data.get("expiry"):
                expiry = datetime.fromisoformat(creds_data["expiry"])
                # Keep timezone-naive to match Google's Credentials.expired property
                # which uses datetime.utcnow() internally
                if expiry.tzinfo is not None:
                    # Convert timezone-aware to naive UTC
                    expiry = expiry.replace(tzinfo=None)
                credentials.expiry = expiry

            return credentials

        except Exception as e:
            logger.error(f"Failed to decrypt credentials: {e}")
            raise

    @staticmethod
    def _memory_key(normalized_email: str, token_group: str) -> str:
        """In-memory credential cache key, namespaced by token group.

        The default (Workspace) group keeps the bare email key for backward
        compatibility; separate-auth groups get an explicit suffix.
        """
        from .google_auth import DEFAULT_TOKEN_GROUP

        if not token_group or token_group == DEFAULT_TOKEN_GROUP:
            return normalized_email
        return f"{normalized_email}::{token_group}"

    def save_credentials(
        self,
        user_email: str,
        credentials: Credentials,
        per_user_key: Optional[str] = None,
        additional_keys: Optional[list] = None,
        google_sub: Optional[str] = None,
        oauth_linkage_password: str = "",
        token_group: str = "workspace",
    ) -> None:
        """
        Save credentials using the configured storage mode.

        When ``per_user_key`` is provided the credential file is encrypted
        with a split-key derived from the per-user API key + server secret.
        This makes the file undecryptable without the user presenting their
        bearer token at runtime.

        Args:
            user_email: User's email address (will be normalized to lowercase)
            credentials: Google OAuth credentials
            per_user_key: Optional plaintext per-user API key for per-user encryption
            additional_keys: Optional list of additional per-user keys to add as
                recipients (for linked accounts)
            google_sub: Optional Google account ID (sub claim) for OAuth recipient
            oauth_linkage_password: Passphrase for OAuth recipient key derivation
                (in-memory only, never persisted)
            token_group: Credential slot ("workspace" default, or a
                separate-auth group like "photos" stored in its own
                subdirectory so it never overwrites the Workspace token)
        """
        # Import normalization function
        from .google_auth import (
            _normalize_email,
            get_token_group_credentials_dir,
        )

        normalized_email = _normalize_email(user_email)
        group_dir = get_token_group_credentials_dir(token_group)

        logger.debug(
            f"💾 Saving credentials for {normalized_email} using "
            f"{self._storage_mode.value} (token group: {token_group})"
        )

        if self._storage_mode == CredentialStorageMode.MEMORY_ONLY:
            # Store only in memory with normalized email
            self._memory_credentials[
                self._memory_key(normalized_email, token_group)
            ] = credentials
            logger.debug(f"Stored credentials in memory for {normalized_email}")

        elif self._storage_mode == CredentialStorageMode.FILE_PLAINTEXT:
            # Backward compatibility - use existing file-based storage (handles normalization)
            from .google_auth import _save_credentials

            _save_credentials(normalized_email, credentials, token_group=token_group)

        elif self._storage_mode == CredentialStorageMode.FILE_ENCRYPTED:
            # Encrypted file storage with normalized email
            safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
            creds_path = group_dir / f"{safe_email}_credentials.enc"
            creds_path.parent.mkdir(parents=True, exist_ok=True)

            oauth_recipient_key = self._resolve_oauth_recipient_key(
                google_sub, normalized_email, password=oauth_linkage_password
            )
            self._save_encrypted_with_recipients(
                creds_path,
                credentials,
                per_user_key,
                additional_keys,
                oauth_recipient_key,
                normalized_email,
            )

            # Set restrictive permissions
            try:
                creds_path.chmod(0o600)
            except (OSError, AttributeError):
                logger.warning(
                    "Could not set restrictive permissions on credential file"
                )

        elif self._storage_mode == CredentialStorageMode.MEMORY_WITH_BACKUP:
            # Store in memory + encrypted backup with normalized email
            self._memory_credentials[
                self._memory_key(normalized_email, token_group)
            ] = credentials

            # Also save encrypted backup
            safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
            backup_path = group_dir / f"{safe_email}_backup.enc"
            backup_path.parent.mkdir(parents=True, exist_ok=True)

            oauth_recipient_key = self._resolve_oauth_recipient_key(
                google_sub, normalized_email, password=oauth_linkage_password
            )
            self._save_encrypted_with_recipients(
                backup_path,
                credentials,
                per_user_key,
                additional_keys,
                oauth_recipient_key,
                normalized_email,
            )

            try:
                backup_path.chmod(0o600)
            except (OSError, AttributeError):
                pass

    @staticmethod
    def _key_id(per_user_key: str) -> str:
        """Deterministic identifier for a per-user key (full SHA-256 hex digest).

        Used as the key in the ``recipients`` dict so we can look up the
        correct wrapped CEK without trying every entry.
        """
        import hashlib

        return hashlib.sha256(per_user_key.encode()).hexdigest()

    def _compute_envelope_hmac(self, envelope: dict) -> str:
        """Compute HMAC-SHA256 over the envelope (excluding the hmac field itself).

        Keyed with the server secret to detect tampering, recipient removal,
        and downgrade attacks.
        """
        import hashlib
        import hmac as _hmac

        # Build a canonical representation excluding the hmac field
        hmac_input = {k: v for k, v in envelope.items() if k != "hmac"}
        payload = json.dumps(hmac_input, sort_keys=True).encode()
        server_secret = self._get_server_secret()
        return _hmac.new(server_secret, payload, hashlib.sha256).hexdigest()

    def _verify_envelope_hmac(self, envelope: dict) -> bool:
        """Verify the envelope's HMAC. Returns True if valid or if no HMAC present (legacy)."""
        import hmac as _hmac

        stored_hmac = envelope.get("hmac")
        if not stored_hmac:
            return True  # Legacy envelope without HMAC — allow for backward compat
        expected = self._compute_envelope_hmac(envelope)
        return _hmac.compare_digest(stored_hmac, expected)

    @staticmethod
    def _zero_bytes(b: bytes) -> None:
        """Best-effort zeroing of a bytes object in CPython.

        This is not guaranteed by Python but raises the bar against memory
        inspection attacks on long-running server processes.
        """
        try:
            import ctypes

            ctypes.memset(id(b) + bytes.__basicsize__ - 1, 0, len(b))
        except Exception:
            pass  # Non-CPython or restricted environment

    def _save_server_keyed_envelope(
        self,
        path: Path,
        credentials: Credentials,
        normalized_email: str,
    ) -> None:
        """Encrypt credentials with a random CEK wrapped by the server Fernet key.

        Produces a standard v2 JSON envelope with ``"enc": "server"`` so that
        all credential files use the same envelope format — no more raw base64
        legacy blobs.  The server Fernet key is the sole recipient.

        Envelope format::

            {
              "v": 2,
              "enc": "server",
              "recipients": {"server": "<CEK wrapped with server Fernet>"},
              "data": "<credentials encrypted with CEK>",
              "hmac": "<HMAC-SHA256>"
            }
        """
        from cryptography.fernet import Fernet

        # 1. Generate random Content Encryption Key (CEK)
        cek = Fernet.generate_key()

        try:
            # 2. Encrypt credentials with CEK
            creds_data = {
                "token": credentials.token,
                "refresh_token": credentials.refresh_token,
                "token_uri": credentials.token_uri,
                "client_id": credentials.client_id,
                "client_secret": credentials.client_secret,
                "scopes": credentials.scopes,
                "expiry": credentials.expiry.isoformat()
                if credentials.expiry
                else None,
                "encrypted_at": datetime.now().isoformat(),
            }
            cek_fernet = Fernet(cek)
            encrypted_creds = cek_fernet.encrypt(json.dumps(creds_data).encode())

            # 3. Wrap CEK with the server Fernet key
            wrapped_cek = self._fernet.encrypt(cek)

            # 4. Build envelope with integrity HMAC
            envelope = {
                "v": 2,
                "enc": "server",
                "recipients": {
                    "server": base64.urlsafe_b64encode(wrapped_cek).decode(),
                },
                "data": base64.urlsafe_b64encode(encrypted_creds).decode(),
                "token_expiry": credentials.expiry.isoformat()
                if credentials.expiry
                else None,
            }
            envelope["hmac"] = self._compute_envelope_hmac(envelope)

            with open(path, "w") as f:
                json.dump(envelope, f)
        finally:
            # Best-effort zeroing of CEK in memory
            self._zero_bytes(cek)

        logger.info(
            f"🔐 Saved server-keyed envelope for {redact_email(normalized_email)}"
        )

    def _save_per_user_encrypted(
        self,
        path: Path,
        credentials: Credentials,
        per_user_key: str,
        additional_keys: Optional[list] = None,
    ) -> None:
        """Encrypt credentials with a random CEK and wrap for each authorized user.

        Multi-recipient envelope format::

            {
              "v": 2,
              "enc": "per_user",
              "recipients": {
                "<key_id_A>": "<CEK wrapped for A>",
                "<key_id_B>": "<CEK wrapped for B>"
              },
              "data": "<credentials encrypted with CEK>"
            }

        Args:
            path: Where to write the envelope.
            credentials: Google API credentials to encrypt.
            per_user_key: The primary owner's plaintext per-user API key.
            additional_keys: Optional list of additional plaintext per-user keys
                that should also be able to decrypt (linked accounts).
        """
        from cryptography.fernet import Fernet

        # 1. Generate random Content Encryption Key (CEK)
        cek = Fernet.generate_key()  # 32-byte URL-safe base64

        try:
            # 2. Encrypt credentials with CEK
            creds_data = {
                "token": credentials.token,
                "refresh_token": credentials.refresh_token,
                "token_uri": credentials.token_uri,
                "client_id": credentials.client_id,
                "client_secret": credentials.client_secret,
                "scopes": credentials.scopes,
                "expiry": credentials.expiry.isoformat()
                if credentials.expiry
                else None,
                "encrypted_at": datetime.now().isoformat(),
            }
            cek_fernet = Fernet(cek)
            encrypted_creds = cek_fernet.encrypt(json.dumps(creds_data).encode())

            # 3. Wrap CEK for each authorized user
            recipients = {}
            all_keys = [per_user_key] + (additional_keys or [])
            for key in all_keys:
                kid = self._key_id(key)
                wrapper_fernet_key = self.derive_per_user_fernet_key(key)
                wrapper = Fernet(wrapper_fernet_key)
                wrapped_cek = wrapper.encrypt(cek)
                recipients[kid] = base64.urlsafe_b64encode(wrapped_cek).decode()

            # 4. Build envelope with integrity HMAC
            envelope = {
                "v": 2,
                "enc": "per_user",
                "recipients": recipients,
                "data": base64.urlsafe_b64encode(encrypted_creds).decode(),
                "token_expiry": credentials.expiry.isoformat()
                if credentials.expiry
                else None,
            }
            envelope["hmac"] = self._compute_envelope_hmac(envelope)

            with open(path, "w") as f:
                json.dump(envelope, f)
        finally:
            # Best-effort zeroing of CEK in memory
            self._zero_bytes(cek)

        logger.debug(
            f"🔐 Wrote multi-recipient envelope to {path.name} "
            f"({len(recipients)} recipient(s))"
        )

    def _load_per_user_encrypted(
        self, envelope: dict, per_user_key: str
    ) -> Credentials:
        """Decrypt a per-user encrypted credential envelope.

        Supports both legacy single-recipient (no ``recipients`` key) and
        multi-recipient (with ``recipients`` dict) formats.
        """
        from cryptography.fernet import Fernet

        # Verify envelope integrity before processing
        if not self._verify_envelope_hmac(envelope):
            raise ValueError("Envelope HMAC verification failed — possible tampering")

        fernet_key = self.derive_per_user_fernet_key(per_user_key)
        cek = None

        try:
            if "recipients" in envelope:
                # Multi-recipient: unwrap CEK first, then decrypt credentials
                kid = self._key_id(per_user_key)
                wrapped_cek_b64 = envelope["recipients"].get(kid)
                if not wrapped_cek_b64:
                    raise ValueError(
                        f"No recipient entry for this key. "
                        f"{len(envelope['recipients'])} recipient(s) in envelope."
                    )
                wrapped_cek = base64.urlsafe_b64decode(wrapped_cek_b64.encode())
                cek = Fernet(fernet_key).decrypt(wrapped_cek)
                # CEK is itself a Fernet key — use it to decrypt credentials
                encrypted_creds = base64.urlsafe_b64decode(envelope["data"].encode())
                decrypted_data = Fernet(cek).decrypt(encrypted_creds)
            else:
                # Legacy single-recipient: per-user key encrypts credentials directly
                encrypted_bytes = base64.urlsafe_b64decode(envelope["data"].encode())
                decrypted_data = Fernet(fernet_key).decrypt(encrypted_bytes)
        finally:
            if cek:
                self._zero_bytes(cek)

        creds_data = json.loads(decrypted_data.decode())

        credentials = Credentials(
            token=creds_data["token"],
            refresh_token=creds_data["refresh_token"],
            token_uri=creds_data.get(
                "token_uri", "https://oauth2.googleapis.com/token"
            ),
            client_id=creds_data["client_id"],
            client_secret=creds_data["client_secret"],
            scopes=creds_data.get("scopes", settings.drive_scopes),
        )

        if creds_data.get("expiry"):
            expiry = datetime.fromisoformat(creds_data["expiry"])
            if expiry.tzinfo is not None:
                expiry = expiry.replace(tzinfo=None)
            credentials.expiry = expiry

        return credentials

    def _load_server_keyed_envelope(self, envelope: dict) -> Credentials:
        """Decrypt a server-keyed credential envelope (``"enc": "server"``).

        Unwraps the CEK using the server Fernet key, then decrypts the
        credential data with the CEK.
        """
        from cryptography.fernet import Fernet

        # Verify envelope integrity
        if not self._verify_envelope_hmac(envelope):
            raise ValueError("Envelope HMAC verification failed — possible tampering")

        wrapped_cek_b64 = envelope["recipients"]["server"]
        wrapped_cek = base64.urlsafe_b64decode(wrapped_cek_b64.encode())
        cek = None

        try:
            # Unwrap CEK with server Fernet key (try primary, then legacy)
            try:
                cek = self._fernet.decrypt(wrapped_cek)
            except Exception:
                if hasattr(self, "_legacy_fernet"):
                    logger.info(
                        "🔄 Primary key failed — unwrapping CEK with legacy server key"
                    )
                    cek = self._legacy_fernet.decrypt(wrapped_cek)
                else:
                    raise

            # Decrypt credentials with CEK
            encrypted_creds = base64.urlsafe_b64decode(envelope["data"].encode())
            decrypted_data = Fernet(cek).decrypt(encrypted_creds)
        finally:
            if cek:
                self._zero_bytes(cek)

        creds_data = json.loads(decrypted_data.decode())

        credentials = Credentials(
            token=creds_data["token"],
            refresh_token=creds_data["refresh_token"],
            token_uri=creds_data.get(
                "token_uri", "https://oauth2.googleapis.com/token"
            ),
            client_id=creds_data["client_id"],
            client_secret=creds_data["client_secret"],
            scopes=creds_data.get("scopes", settings.drive_scopes),
        )

        if creds_data.get("expiry"):
            expiry = datetime.fromisoformat(creds_data["expiry"])
            if expiry.tzinfo is not None:
                expiry = expiry.replace(tzinfo=None)
            credentials.expiry = expiry

        return credentials

    def add_recipient_to_encrypted_file(
        self, path: Path, existing_key: str, new_key: str
    ) -> bool:
        """Add a new recipient to an existing multi-recipient envelope.

        Uses file locking to prevent TOCTOU races when concurrent sessions
        modify the same envelope. Verifies envelope HMAC before processing
        and recomputes it after modification.

        Args:
            path: Path to the ``.enc`` credential file.
            existing_key: Plaintext per-user key that can already decrypt.
            new_key: Plaintext per-user key to add as a new recipient.

        Returns:
            True if the recipient was added, False on failure.
        """
        import fcntl

        from cryptography.fernet import Fernet

        if not path.exists():
            logger.warning(f"Cannot add recipient — file not found: {path}")
            return False

        cek = None
        try:
            with open(path, "r+") as f:
                # Exclusive lock to prevent concurrent read-modify-write races
                fcntl.flock(f, fcntl.LOCK_EX)
                try:
                    envelope = json.load(f)

                    if (
                        not isinstance(envelope, dict)
                        or envelope.get("enc") != "per_user"
                    ):
                        logger.warning(f"Not a per-user envelope: {path}")
                        return False

                    if "recipients" not in envelope:
                        logger.warning(
                            f"Legacy single-recipient envelope — cannot add recipient: {path}. "
                            f"Re-encrypt with multi-recipient format first."
                        )
                        return False

                    # Verify envelope integrity
                    if not self._verify_envelope_hmac(envelope):
                        logger.error(f"Envelope HMAC verification failed: {path.name}")
                        return False

                    new_kid = self._key_id(new_key)
                    if new_kid in envelope["recipients"]:
                        logger.debug(f"Recipient already in envelope {path.name}")
                        return True

                    # Unwrap CEK with existing key
                    existing_kid = self._key_id(existing_key)
                    wrapped_cek_b64 = envelope["recipients"].get(existing_kid)
                    if not wrapped_cek_b64:
                        logger.error(
                            f"Cannot unwrap CEK — existing key not in recipients of {path.name}"
                        )
                        return False

                    existing_fernet_key = self.derive_per_user_fernet_key(existing_key)
                    wrapped_cek = base64.urlsafe_b64decode(wrapped_cek_b64.encode())
                    cek = Fernet(existing_fernet_key).decrypt(wrapped_cek)

                    # Wrap CEK for new recipient
                    new_fernet_key = self.derive_per_user_fernet_key(new_key)
                    new_wrapped_cek = Fernet(new_fernet_key).encrypt(cek)
                    envelope["recipients"][new_kid] = base64.urlsafe_b64encode(
                        new_wrapped_cek
                    ).decode()

                    # Recompute HMAC over updated envelope
                    envelope["hmac"] = self._compute_envelope_hmac(envelope)

                    # Write back atomically within the lock
                    f.seek(0)
                    f.truncate()
                    json.dump(envelope, f)

                    logger.info(
                        f"🔐 Added recipient to {path.name} "
                        f"(now {len(envelope['recipients'])} recipient(s))"
                    )
                    return True
                finally:
                    fcntl.flock(f, fcntl.LOCK_UN)

        except Exception as e:
            logger.error(f"Failed to add recipient to {path.name}: {e}")
            return False
        finally:
            if cek:
                self._zero_bytes(cek)

    def load_credentials(
        self,
        user_email: str,
        per_user_key: Optional[str] = None,
        google_sub: Optional[str] = None,
        token_group: str = "workspace",
    ) -> Optional[Credentials]:
        """
        Load credentials using the configured storage mode.

        For per-user encrypted files, ``per_user_key`` (the bearer token)
        is required to derive the decryption key.  Falls back to the OAuth
        identity recipient key (derived from ``google_sub`` + server secret)
        when no per-user key is available.

        Args:
            user_email: User's email address (will be normalized to lowercase)
            per_user_key: Plaintext per-user API key (bearer token) for per-user decryption
            google_sub: Google account ID for OAuth recipient key derivation
            token_group: Credential slot to load from ("workspace" default,
                or a separate-auth group like "photos")

        Returns:
            Credentials if found and decryptable, None otherwise
        """
        # Import normalization function
        from .google_auth import (
            _normalize_email,
            get_token_group_credentials_dir,
        )

        normalized_email = _normalize_email(user_email)
        group_dir = get_token_group_credentials_dir(token_group)
        memory_key = self._memory_key(normalized_email, token_group)

        if self._storage_mode == CredentialStorageMode.MEMORY_ONLY:
            return self._memory_credentials.get(memory_key)

        elif self._storage_mode == CredentialStorageMode.MEMORY_WITH_BACKUP:
            # Try memory first with normalized email
            if memory_key in self._memory_credentials:
                return self._memory_credentials[memory_key]

            # Fall back to encrypted backup
            safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
            backup_path = group_dir / f"{safe_email}_backup.enc"

            if backup_path.exists():
                creds = self._try_decrypt_with_keys(
                    backup_path, per_user_key, google_sub, normalized_email
                )
                if creds:
                    return creds

            return None

        elif self._storage_mode == CredentialStorageMode.FILE_ENCRYPTED:
            safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
            creds_path = group_dir / f"{safe_email}_credentials.enc"

            if not creds_path.exists():
                return None

            creds = self._try_decrypt_with_keys(
                creds_path, per_user_key, google_sub, normalized_email
            )
            if creds:
                return creds

            logger.warning(
                f"Could not decrypt credentials for {normalized_email} "
                f"with any available key"
            )
            return None

        elif self._storage_mode == CredentialStorageMode.FILE_PLAINTEXT:
            # Backward compatibility - use existing file-based storage (handles normalization)
            from .google_auth import _load_credentials

            return _load_credentials(normalized_email, token_group)

        return None

    # ── Chat service account envelope (per-user encrypted) ──────────

    def save_chat_service_account(
        self,
        user_email: str,
        sa_json_str: str,
        per_user_key: Optional[str] = None,
        additional_keys: Optional[list] = None,
        google_sub: Optional[str] = None,
        oauth_linkage_password: str = "",
    ) -> None:
        """Encrypt and save a Chat service account JSON key as a separate envelope.

        Uses the same CEK/multi-recipient pattern as OAuth credentials,
        stored in ``{safe_email}_chat_sa.enc``.  The SA JSON is never
        logged or written in plaintext.
        """
        from cryptography.fernet import Fernet

        from .google_auth import _normalize_email

        normalized_email = _normalize_email(user_email)
        safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
        sa_path = Path(settings.credentials_dir) / f"{safe_email}_chat_sa.enc"
        sa_path.parent.mkdir(parents=True, exist_ok=True)

        oauth_recipient_key = self._resolve_oauth_recipient_key(
            google_sub, normalized_email, password=oauth_linkage_password
        )

        # Collect all recipient keys
        all_keys = []
        if per_user_key:
            all_keys.append(per_user_key)
        if additional_keys:
            all_keys.extend(additional_keys)
        if oauth_recipient_key:
            all_keys.append(oauth_recipient_key)

        if not all_keys:
            # Fallback to server-level encryption
            encrypted_sa = self._fernet.encrypt(sa_json_str.encode())
            with open(sa_path, "w") as f:
                f.write(base64.urlsafe_b64encode(encrypted_sa).decode())
            logger.info(
                f"Saved server-encrypted Chat SA for {redact_email(normalized_email)}"
            )
        else:
            cek = Fernet.generate_key()
            try:
                cek_fernet = Fernet(cek)
                encrypted_data = cek_fernet.encrypt(sa_json_str.encode())

                recipients = {}
                for key in all_keys:
                    kid = self._key_id(key)
                    wrapper_fernet_key = self.derive_per_user_fernet_key(key)
                    wrapper = Fernet(wrapper_fernet_key)
                    wrapped_cek = wrapper.encrypt(cek)
                    recipients[kid] = base64.urlsafe_b64encode(wrapped_cek).decode()

                envelope = {
                    "v": 2,
                    "enc": "per_user",
                    "type": "chat_service_account",
                    "recipients": recipients,
                    "data": base64.urlsafe_b64encode(encrypted_data).decode(),
                }
                envelope["hmac"] = self._compute_envelope_hmac(envelope)

                with open(sa_path, "w") as f:
                    json.dump(envelope, f)
            finally:
                self._zero_bytes(cek)

            logger.info(
                f"🔐 Saved per-user encrypted Chat SA for {normalized_email} "
                f"({len(recipients)} recipient(s))"
            )

        try:
            sa_path.chmod(0o600)
        except (OSError, AttributeError):
            pass

    def load_chat_service_account(
        self,
        user_email: str,
        per_user_key: Optional[str] = None,
        google_sub: Optional[str] = None,
        oauth_linkage_password: str = "",
    ) -> Optional[Dict]:
        """Load and decrypt a per-user Chat service account JSON.

        Returns the parsed SA JSON dict, or None if not found/undecryptable.
        """
        from cryptography.fernet import Fernet

        from .google_auth import _normalize_email

        normalized_email = _normalize_email(user_email)
        safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
        sa_path = Path(settings.credentials_dir) / f"{safe_email}_chat_sa.enc"

        if not sa_path.exists():
            return None

        try:
            with open(sa_path) as f:
                raw = f.read()

            # Try JSON envelope (v2 per-user format)
            try:
                envelope = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                # Legacy server-encrypted (raw base64 Fernet)
                encrypted_bytes = base64.urlsafe_b64decode(raw.encode())
                decrypted = self._fernet.decrypt(encrypted_bytes)
                return json.loads(decrypted.decode())

            if not isinstance(envelope, dict) or envelope.get("enc") != "per_user":
                return None

            if not self._verify_envelope_hmac(envelope):
                logger.error(f"Chat SA envelope HMAC failed: {sa_path.name}")
                return None

            # Build list of keys to try
            keys_to_try = []
            if per_user_key:
                keys_to_try.append(per_user_key)

            oauth_key = self._resolve_oauth_recipient_key(
                google_sub, normalized_email, password=oauth_linkage_password
            )
            if oauth_key:
                keys_to_try.append(oauth_key)

            for key in keys_to_try:
                kid = self._key_id(key)
                wrapped_cek_b64 = envelope.get("recipients", {}).get(kid)
                if not wrapped_cek_b64:
                    continue

                cek = None
                try:
                    fernet_key = self.derive_per_user_fernet_key(key)
                    wrapped_cek = base64.urlsafe_b64decode(wrapped_cek_b64.encode())
                    cek = Fernet(fernet_key).decrypt(wrapped_cek)
                    encrypted_data = base64.urlsafe_b64decode(envelope["data"].encode())
                    decrypted = Fernet(cek).decrypt(encrypted_data)
                    return json.loads(decrypted.decode())
                except Exception:
                    continue
                finally:
                    if cek:
                        self._zero_bytes(cek)

            logger.debug(
                f"Could not decrypt Chat SA for {normalized_email} with any key"
            )
            return None

        except Exception as e:
            logger.warning(
                f"Failed to load Chat SA for {redact_email(normalized_email)}: {e}"
            )
            return None

    # ── Sampling configuration envelope (per-user encrypted) ─────────

    def save_sampling_config(
        self,
        user_email: str,
        config_dict: dict,
        per_user_key: Optional[str] = None,
        additional_keys: Optional[list] = None,
        google_sub: Optional[str] = None,
        oauth_linkage_password: str = "",
    ) -> None:
        """Encrypt and save per-user sampling configuration as a separate envelope.

        Uses the same CEK/multi-recipient pattern as Chat service accounts,
        stored in ``{safe_email}_sampling_config.enc``.
        """
        from cryptography.fernet import Fernet

        from .google_auth import _normalize_email

        normalized_email = _normalize_email(user_email)
        safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
        cfg_path = Path(settings.credentials_dir) / f"{safe_email}_sampling_config.enc"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)

        config_json = json.dumps(config_dict)

        oauth_recipient_key = self._resolve_oauth_recipient_key(
            google_sub, normalized_email, password=oauth_linkage_password
        )

        # Collect all recipient keys
        all_keys = []
        if per_user_key:
            all_keys.append(per_user_key)
        if additional_keys:
            all_keys.extend(additional_keys)
        if oauth_recipient_key:
            all_keys.append(oauth_recipient_key)

        if not all_keys:
            # Fallback to server-level encryption
            encrypted = self._fernet.encrypt(config_json.encode())
            with open(cfg_path, "w") as f:
                f.write(base64.urlsafe_b64encode(encrypted).decode())
            logger.info(
                f"Saved server-encrypted sampling config for {normalized_email}"
            )
        else:
            cek = Fernet.generate_key()
            try:
                cek_fernet = Fernet(cek)
                encrypted_data = cek_fernet.encrypt(config_json.encode())

                recipients = {}
                for key in all_keys:
                    kid = self._key_id(key)
                    wrapper_fernet_key = self.derive_per_user_fernet_key(key)
                    wrapper = Fernet(wrapper_fernet_key)
                    wrapped_cek = wrapper.encrypt(cek)
                    recipients[kid] = base64.urlsafe_b64encode(wrapped_cek).decode()

                envelope = {
                    "v": 2,
                    "enc": "per_user",
                    "type": "sampling_config",
                    "recipients": recipients,
                    "data": base64.urlsafe_b64encode(encrypted_data).decode(),
                }
                envelope["hmac"] = self._compute_envelope_hmac(envelope)

                with open(cfg_path, "w") as f:
                    json.dump(envelope, f)
            finally:
                self._zero_bytes(cek)

            logger.info(
                f"Saved per-user encrypted sampling config for {normalized_email} "
                f"({len(recipients)} recipient(s))"
            )

        try:
            cfg_path.chmod(0o600)
        except (OSError, AttributeError):
            pass

    def load_sampling_config(
        self,
        user_email: str,
        per_user_key: Optional[str] = None,
        google_sub: Optional[str] = None,
        oauth_linkage_password: str = "",
    ) -> Optional[Dict]:
        """Load and decrypt per-user sampling configuration.

        Returns the parsed config dict, or None if not found/undecryptable.
        """
        from cryptography.fernet import Fernet

        from .google_auth import _normalize_email

        normalized_email = _normalize_email(user_email)
        safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
        cfg_path = Path(settings.credentials_dir) / f"{safe_email}_sampling_config.enc"

        if not cfg_path.exists():
            return None

        try:
            with open(cfg_path) as f:
                raw = f.read()

            # Try JSON envelope (v2 per-user format)
            try:
                envelope = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                # Legacy server-encrypted (raw base64 Fernet)
                encrypted_bytes = base64.urlsafe_b64decode(raw.encode())
                decrypted = self._fernet.decrypt(encrypted_bytes)
                return json.loads(decrypted.decode())

            if not isinstance(envelope, dict) or envelope.get("enc") != "per_user":
                return None

            if not self._verify_envelope_hmac(envelope):
                logger.error(f"Sampling config envelope HMAC failed: {cfg_path.name}")
                return None

            # Build list of keys to try
            keys_to_try = []
            if per_user_key:
                keys_to_try.append(per_user_key)

            oauth_key = self._resolve_oauth_recipient_key(
                google_sub, normalized_email, password=oauth_linkage_password
            )
            if oauth_key:
                keys_to_try.append(oauth_key)

            for key in keys_to_try:
                kid = self._key_id(key)
                wrapped_cek_b64 = envelope.get("recipients", {}).get(kid)
                if not wrapped_cek_b64:
                    continue

                cek = None
                try:
                    fernet_key = self.derive_per_user_fernet_key(key)
                    wrapped_cek = base64.urlsafe_b64decode(wrapped_cek_b64.encode())
                    cek = Fernet(fernet_key).decrypt(wrapped_cek)
                    encrypted_data = base64.urlsafe_b64decode(envelope["data"].encode())
                    decrypted = Fernet(cek).decrypt(encrypted_data)
                    return json.loads(decrypted.decode())
                except Exception:
                    continue
                finally:
                    if cek:
                        self._zero_bytes(cek)

            logger.debug(
                f"Could not decrypt sampling config for {normalized_email} with any key"
            )
            return None

        except Exception as e:
            logger.warning(
                f"Failed to load sampling config for {normalized_email}: {e}"
            )
            return None

    def delete_sampling_config(self, user_email: str) -> bool:
        """Delete the encrypted sampling configuration file for a user.

        Returns True if a file was deleted, False if none existed.
        """
        from .google_auth import _normalize_email

        normalized_email = _normalize_email(user_email)
        safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
        cfg_path = Path(settings.credentials_dir) / f"{safe_email}_sampling_config.enc"

        if cfg_path.exists():
            cfg_path.unlink()
            logger.info(f"Deleted sampling config for {redact_email(normalized_email)}")
            return True
        return False

    def _load_encrypted_file(
        self, path: Path, per_user_key: Optional[str] = None
    ) -> Optional[Credentials]:
        """Load and decrypt a credential file, handling per-user, server-keyed, and legacy formats.

        Detection:
        - JSON with ``{"v": 2, "enc": "per_user"}`` → per-user split-key decryption
        - JSON with ``{"v": 2, "enc": "server"}`` → server-keyed envelope decryption
        - Raw base64 string → server-wide Fernet decryption (legacy)
        """
        with open(path, "r") as f:
            raw = f.read()

        # Try JSON envelope first (v2 format)
        try:
            envelope = json.loads(raw)
            if isinstance(envelope, dict):
                enc_type = envelope.get("enc")
                if enc_type == "per_user":
                    if not per_user_key:
                        logger.warning(
                            f"🔐 Per-user encrypted file requires bearer token to decrypt: {path.name}"
                        )
                        return None
                    return self._load_per_user_encrypted(envelope, per_user_key)
                elif enc_type == "server":
                    return self._load_server_keyed_envelope(envelope)
        except (json.JSONDecodeError, ValueError):
            pass  # Not JSON — treat as legacy raw base64

        # Legacy: server-wide encrypted (raw base64 Fernet)
        return self._decrypt_credentials(raw)

    def get_storage_mode(self) -> CredentialStorageMode:
        """Get the current credential storage mode."""
        return self._storage_mode

    def get_credential_summary(self) -> Dict[str, Any]:
        """Get summary of stored credentials for debugging."""
        summary = {
            "storage_mode": self._storage_mode.value,
            "memory_credentials": list(self._memory_credentials.keys()),
            "file_credentials": [],
        }

        # Check file-based credentials
        try:
            creds_dir = Path(settings.credentials_dir)
            if creds_dir.exists():
                for pattern in [
                    "*_credentials.json",
                    "*_credentials.enc",
                    "*_backup.enc",
                ]:
                    for file_path in creds_dir.glob(pattern):
                        safe_email = file_path.stem.replace("_credentials", "").replace(
                            "_backup", ""
                        )
                        email = safe_email.replace("_at_", "@").replace("_", ".")
                        summary["file_credentials"].append(
                            {
                                "email": email,
                                "file": file_path.name,
                                "encrypted": file_path.suffix == ".enc",
                            }
                        )
        except Exception as e:
            summary["file_error"] = str(e)

        return summary

    def get_envelope_inventory(self, user_email: str) -> list[dict]:
        """Scan credentials directory for all .enc files matching a user.

        Returns metadata-only dicts for each file (no decryption).
        """
        import os
        from datetime import datetime, timezone
        from pathlib import Path

        from .google_auth import _normalize_email

        normalized_email = _normalize_email(user_email)
        safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
        creds_dir = Path(settings.credentials_dir)

        if not creds_dir.exists():
            return []

        # Map suffix → (file_type, label)
        type_map = {
            "_credentials.enc": ("credentials", "Google OAuth Credentials"),
            "_chat_sa.enc": ("chat_sa", "Chat Service Account"),
            "_sampling_config.enc": ("sampling_config", "LLM Sampling Config"),
            "_backup.enc": ("backup", "Credential Backup"),
        }

        candidates: list[tuple] = [
            (creds_dir / f"{safe_email}{suffix}", file_type, label)
            for suffix, (file_type, label) in type_map.items()
        ]

        # Separate-auth token group envelopes (e.g. photos) live in their own
        # subdirectories — include them so the inventory covers every slot.
        group_root = creds_dir / "token_groups"
        if group_root.is_dir():
            for group_dir in sorted(p for p in group_root.iterdir() if p.is_dir()):
                group = group_dir.name
                candidates.append(
                    (
                        group_dir / f"{safe_email}_credentials.enc",
                        "credentials",
                        f"Google OAuth Credentials ({group} token group)",
                    )
                )
                candidates.append(
                    (
                        group_dir / f"{safe_email}_backup.enc",
                        "backup",
                        f"Credential Backup ({group} token group)",
                    )
                )

        inventory = []
        for path, file_type, label in candidates:
            if not path.exists():
                continue
            entry: dict = {
                "file_type": file_type,
                "label": label,
                "filename": path.name,
                "version": None,
                "enc_type": None,
                "recipient_count": 0,
                "has_hmac": False,
                "token_expiry": None,
                "last_modified": datetime.fromtimestamp(
                    os.path.getmtime(path), tz=timezone.utc
                ).isoformat(),
                "file_size": path.stat().st_size,
            }
            try:
                import json as _json

                raw = path.read_text()
                envelope = _json.loads(raw)
                if isinstance(envelope, dict):
                    entry["version"] = envelope.get("v")
                    entry["enc_type"] = envelope.get("enc")
                    entry["recipient_count"] = len(envelope.get("recipients", {}))
                    entry["has_hmac"] = "hmac" in envelope
                    entry["token_expiry"] = envelope.get("token_expiry")
            except (json.JSONDecodeError, ValueError):
                # Legacy format: raw base64 Fernet-encrypted blob
                entry["version"] = "legacy"
                entry["enc_type"] = "server_fernet"
                entry["recipient_count"] = 1
                entry["has_hmac"] = False
            inventory.append(entry)
        return inventory

    def delete_credential_file(self, user_email: str) -> bool:
        """Delete the encrypted credentials file for a user.

        Returns True if a file was deleted, False if none existed.
        """
        from .google_auth import _normalize_email

        normalized_email = _normalize_email(user_email)
        safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
        cred_path = Path(settings.credentials_dir) / f"{safe_email}_credentials.enc"

        # Also remove any separate-auth token group credentials (e.g. photos)
        # so revoking a user revokes every slot, not just the Workspace one.
        deleted_group_files = False
        group_root = Path(settings.credentials_dir) / "token_groups"
        if group_root.is_dir():
            for group_file in group_root.glob(f"*/{safe_email}_credentials.*"):
                group_file.unlink()
                deleted_group_files = True
            for group_file in group_root.glob(f"*/{safe_email}_backup.enc"):
                group_file.unlink()
                deleted_group_files = True
        # Purge namespaced memory cache entries for all token groups
        for key in [
            k
            for k in self._memory_credentials
            if k == normalized_email or k.startswith(f"{normalized_email}::")
        ]:
            self._memory_credentials.pop(key, None)

        if cred_path.exists():
            cred_path.unlink()
            logger.info(f"Deleted credential file for {redact_email(normalized_email)}")
            return True
        return deleted_group_files

    def delete_chat_service_account(self, user_email: str) -> bool:
        """Delete the encrypted chat service account file for a user.

        Returns True if a file was deleted, False if none existed.
        """
        from .google_auth import _normalize_email

        normalized_email = _normalize_email(user_email)
        safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
        sa_path = Path(settings.credentials_dir) / f"{safe_email}_chat_sa.enc"

        if sa_path.exists():
            sa_path.unlink()
            logger.info(
                f"Deleted chat service account for {redact_email(normalized_email)}"
            )
            return True
        return False

    def delete_backup_file(self, user_email: str) -> bool:
        """Delete the encrypted backup file for a user.

        Returns True if a file was deleted, False if none existed.
        """
        from .google_auth import _normalize_email

        normalized_email = _normalize_email(user_email)
        safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
        bak_path = Path(settings.credentials_dir) / f"{safe_email}_backup.enc"

        if bak_path.exists():
            bak_path.unlink()
            logger.info(f"Deleted backup file for {redact_email(normalized_email)}")
            return True
        return False

    def is_service_injection_enabled(self) -> bool:
        """Check if service injection is enabled."""
        return self._service_injection_enabled

    def get_user_credential_status(self, user_email: str) -> Optional[Dict[str, Any]]:
        """How one user's Workspace credentials are stored, without decrypting them.

        Returns:
            The fields of ``CredentialInfo`` in snake_case, or None when nothing
            is stored for the user.
        """
        from datetime import datetime, timezone

        from .google_auth import DEFAULT_TOKEN_GROUP, _normalize_email

        normalized_email = _normalize_email(user_email)
        safe_email = normalized_email.replace("@", "_at_").replace(".", "_")
        creds_dir = Path(settings.credentials_dir)

        # The file the current mode reads comes first; the others are leftovers
        # from an earlier mode.
        names = {
            CredentialStorageMode.FILE_PLAINTEXT: f"{safe_email}_credentials.json",
            CredentialStorageMode.FILE_ENCRYPTED: f"{safe_email}_credentials.enc",
            CredentialStorageMode.MEMORY_WITH_BACKUP: f"{safe_email}_backup.enc",
        }
        current = names.pop(self._storage_mode, None)
        candidates = ([current] if current else []) + list(names.values())
        path = next(
            (creds_dir / name for name in candidates if (creds_dir / name).exists()),
            None,
        )
        in_memory = (
            self._memory_key(normalized_email, DEFAULT_TOKEN_GROUP)
            in self._memory_credentials
        )
        if path is None and not in_memory:
            return None

        stat = path.stat() if path else None
        return {
            "storage_mode": self._storage_mode.value,
            "file_path": str(path) if path else None,
            "file_exists": path is not None,
            "in_memory": in_memory,
            "is_encrypted": path is not None and path.suffix == ".enc",
            "last_modified": (
                datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
                if stat
                else None
            ),
            "file_size": stat.st_size if stat else None,
        }

    def migrate_credentials(self, target_mode: CredentialStorageMode) -> Dict[str, str]:
        """
        Migrate every user's credentials to a different storage mode.

        The mode belongs to the server, not to a user. It changes only when every
        user's credentials were carried over: switching with some left behind
        would sign those users out.

        Args:
            target_mode: Target storage mode to migrate to

        Returns:
            Dictionary with migration results per user
        """
        results = {}

        # Get current credentials
        current_summary = self.get_credential_summary()

        # Find all users with credentials
        all_users = set()

        # Add users from memory
        all_users.update(current_summary.get("memory_credentials", []))

        # Add users from files
        for file_info in current_summary.get("file_credentials", []):
            all_users.add(file_info["email"])

        logger.debug(f"🔄 Migrating {len(all_users)} users to {target_mode.value}")

        # Migrate each user
        for user_email in all_users:
            try:
                # Load credentials using current mode
                credentials = self.load_credentials(user_email)

                if credentials:
                    # Temporarily switch to target mode
                    old_mode = self._storage_mode
                    self._storage_mode = target_mode
                    try:
                        self.save_credentials(user_email, credentials)
                    finally:
                        # Restore original mode for next user
                        self._storage_mode = old_mode

                    results[user_email] = f"✅ Migrated to {target_mode.value}"
                else:
                    results[user_email] = "⚠️ No credentials found"

            except Exception as e:
                results[user_email] = f"❌ Migration failed: {str(e)}"
                logger.error(
                    f"Failed to migrate credentials for {redact_email(user_email)}: {e}"
                )

        if not all(result.startswith("✅") for result in results.values()):
            logger.error(
                f"Credential migration incomplete; staying in {self._storage_mode.value}"
            )
            return results

        # Update to target mode
        self._storage_mode = target_mode
        logger.debug(f"✅ Migration completed. New storage mode: {target_mode.value}")

        return results

    async def _extract_user_from_google_provider(self) -> Optional[str]:
        """
        Extract user email from FastMCP 2.12.0 GoogleProvider token context.

        This implements the unified OAuth architecture by extracting authenticated
        user information from GoogleProvider without requiring manual email parameters.

        Returns:
            User email address if authenticated via GoogleProvider, None otherwise
        """
        if not self._google_provider:
            return None

        try:
            # Get current FastMCP context
            ctx = get_context()

            # Method 1: Check for GoogleProvider authentication token
            # The exact API may vary based on FastMCP 2.12.0 implementation
            token_info = getattr(ctx, "_auth_token", None)
            if token_info:
                # Extract email from token claims
                claims = getattr(token_info, "claims", {})
                user_email = claims.get("email")

                if user_email:
                    logger.debug(
                        f"📧 Found user email in GoogleProvider token claims: {user_email}"
                    )
                    return user_email

            # Method 2: Check FastMCP context state for user info
            # This might be set by GoogleProvider after authentication
            user_email = await ctx.get_state("authenticated_user_email")
            if user_email:
                logger.debug(
                    f"📧 Found user email in GoogleProvider context state: {user_email}"
                )
                return user_email

            # Method 3: Alternative - Check if GoogleProvider has current user info
            if hasattr(self._google_provider, "get_current_user"):
                try:
                    current_user = await self._google_provider.get_current_user()
                    if current_user and hasattr(current_user, "email"):
                        logger.debug(
                            f"📧 Found user email via GoogleProvider.get_current_user: {current_user.email}"
                        )
                        return current_user.email
                except Exception as e:
                    logger.debug(f"Could not get current user from GoogleProvider: {e}")

            return None

        except Exception as e:
            # No valid token - this means we need to authenticate
            logger.debug(
                f"🔍 GoogleProvider: No valid token ({e}), service selection needed"
            )

            # Store indication that service selection is needed
            self._set_service_selection_needed(True)

            return None

    async def _bridge_credentials_if_needed(self, user_email: str) -> None:
        """
        Bridge GoogleProvider credentials to legacy credential system if needed.

        This ensures that tools expecting legacy credentials can still work
        with GoogleProvider authentication. This is a key part of the unified
        OAuth architecture that maintains backward compatibility.

        When the user has identity-only auth (GoogleProvider) but no API credentials,
        this is detected and logged — the user will get a clear "scope upgrade"
        message when they try to use a Google API tool.

        Args:
            user_email: User's email address
        """
        try:
            # Check if user already has valid legacy credentials
            from .google_auth import get_valid_credentials

            existing_credentials = get_valid_credentials(user_email)
            if existing_credentials and not existing_credentials.expired:
                logger.debug(
                    f"✅ User {user_email} has valid API credentials, no bridging needed"
                )
                return

            # Check if this is an identity-only user (GoogleProvider without API creds)
            if self._dual_auth_bridge.needs_scope_upgrade(user_email):
                logger.info(
                    f"🔑 User {user_email} authenticated via GoogleProvider (identity-only). "
                    f"API tools will prompt for scope upgrade via start_google_auth."
                )
                return

            # If no valid legacy credentials, try to bridge from GoogleProvider
            if settings.credential_migration:
                logger.debug(
                    f"🔄 Bridging GoogleProvider credentials to legacy system for {redact_email(user_email)}"
                )

                # Use dual auth bridge for credential bridging
                bridged_credentials = self._dual_auth_bridge.bridge_credentials(
                    user_email, "memory"
                )
                if bridged_credentials:
                    logger.debug(
                        f"✅ Successfully bridged credentials for {redact_email(user_email)}"
                    )
                else:
                    logger.debug(
                        f"⚠️ Could not bridge credentials for {redact_email(user_email)}"
                    )

        except Exception as e:
            logger.warning(
                f"⚠️ Could not bridge credentials for {redact_email(user_email)}: {e}"
            )

    # CodeMode meta-tools use strict Pydantic schemas — skip user_google_email injection.
    # Actual tool names: tags, search, get_schema, execute
    _CODE_MODE_TOOLS = frozenset({"tags", "search", "get_schema", "execute"})

    # Resources that reflect active-account identity — clients can `resources/subscribe`
    # to any of these and will get `notifications/resources/updated` on account change.
    _IDENTITY_RESOURCE_URIS = (
        "user://current/identity",
        "user://current/email",
        "user://current/profile",
    )

    async def _notify_identity_changed(
        self,
        context: MiddlewareContext,
        previous_email: Optional[str],
        new_email: Optional[str],
    ) -> None:
        """Fire notifications/resources/updated for user://current/* on identity change.

        Notifications only flow inside an active MCP request context, so this is a
        best-effort emit — failures are logged at debug level and never block the
        tool call. Emits one notification per identity-sensitive resource URI so
        clients subscribed to any of them will re-read.
        """
        try:
            from mcp.types import (
                ResourceUpdatedNotification,
                ResourceUpdatedNotificationParams,
            )

            fmcp_ctx = getattr(context, "fastmcp_context", None)
            if fmcp_ctx is None:
                logger.debug(
                    "Skipping identity-changed notifications: no fastmcp_context"
                )
                return

            for uri in self._IDENTITY_RESOURCE_URIS:
                await fmcp_ctx.send_notification(
                    ResourceUpdatedNotification(
                        params=ResourceUpdatedNotificationParams(uri=uri)
                    )
                )

            logger.info(
                "📡 Identity changed %s -> %s; sent resources/updated for %d URIs",
                redact_email(previous_email) if previous_email else "None",
                redact_email(new_email) if new_email else "None",
                len(self._IDENTITY_RESOURCE_URIS),
            )
        except Exception as e:
            logger.debug(f"Failed to send identity-changed notifications: {e}")

    async def _tool_accepts_email(
        self, context: MiddlewareContext, tool_name: str
    ) -> bool:
        """Whether *tool_name* declares ``user_google_email``.

        Injecting the parameter into a tool that does not declare it makes
        Pydantic reject the call outright ("Unexpected keyword argument"),
        which silently makes every no-argument tool unreachable — the
        ``_CODE_MODE_TOOLS`` list below is that same bug, patched by name.

        Returns True when the schema cannot be read, so a lookup failure
        preserves the existing behaviour rather than stripping the parameter
        from the many tools that need it.
        """
        cached = self._accepts_email_cache.get(tool_name)
        if cached is not None:
            return cached

        accepts = True
        try:
            fastmcp_context = getattr(context, "fastmcp_context", None)
            server = getattr(fastmcp_context, "fastmcp", None)
            if server is not None:
                tool = await server.get_tool(tool_name)
                if tool is None:
                    # An MCP App's backend tool reaches the wire as
                    # ``<hash>_<local_name>``; get_tool() does not resolve
                    # that form, and a None here used to fall through to the
                    # "cannot read schema" default — injecting the email into
                    # a tool that never declared it, and killing every
                    # UI-initiated call to it with "Unexpected keyword
                    # argument". Resolve it the way the dispatcher does.
                    from fastmcp.server.providers.addressing import (
                        parse_hashed_backend_name,
                    )

                    hashed = parse_hashed_backend_name(tool_name)
                    if hashed is not None:
                        tool = await server.get_tool_by_hash(*hashed)
                schema = getattr(tool, "parameters", None) or {}
                properties = schema.get("properties")
                if isinstance(properties, dict):
                    accepts = "user_google_email" in properties or bool(
                        schema.get("additionalProperties")
                    )
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug(f"Could not read schema for {tool_name}: {exc}")

        self._accepts_email_cache[tool_name] = accepts
        return accepts

    async def _auto_inject_email_parameter(
        self, context: MiddlewareContext, user_email: str
    ) -> None:
        """
        Automatically inject user_google_email parameter into tool calls.

        CRITICAL FIX: Properly resolve "me"/"myself" to OAuth file email instead of "unknown".
        When user_email is None, try to load from OAuth authentication file before giving up.
        This prevents unnecessary re-authentication across different clients.

        Args:
            context: The middleware context containing the tool call
            user_email: User's email address to inject (can be None)
        """
        try:
            # Skip injection for CodeMode meta-tools (strict Pydantic schemas)
            if context.message.name in self._CODE_MODE_TOOLS:
                return

            # ...and for anything else whose schema has no such parameter.
            if not await self._tool_accepts_email(context, context.message.name):
                logger.debug(
                    f"Skipping user_google_email injection: {context.message.name} "
                    "does not declare it"
                )
                return

            # Standard FastMCP pattern: arguments are in context.message.arguments
            args = context.message.arguments
            if not isinstance(args, dict):
                logger.debug(f"Arguments is not a dict: {type(args)}")
                return

            # Check current value
            current_value = args.get("user_google_email")

            # CRITICAL FIX: Resolve 'me'/'myself'/None to OAuth email BEFORE injection
            final_email = user_email

            if is_me_alias(current_value) or user_email is None or not user_email:
                # Skip OAuth file fallback for API key sessions
                from .context import get_session_data

                request_id = self._get_request_id(context)
                with self._session_lock:
                    _sid = self._active_sessions.get(request_id)
                _provenance = (
                    get_session_data(_sid, SessionKey.AUTH_PROVENANCE) if _sid else None
                )

                # For per-user API key sessions, check if bound email has credentials
                if _provenance == AuthProvenance.USER_API_KEY and final_email:
                    try:
                        _safe = final_email.replace("@", "_at_").replace(".", "_")
                        _creds_dir = Path(settings.credentials_dir)
                        _has_creds = (
                            _creds_dir / f"{_safe}_credentials.json"
                        ).exists() or (_creds_dir / f"{_safe}_credentials.enc").exists()
                        if not _has_creds:
                            _fallback = self._load_oauth_authentication_data()
                            if _fallback and _fallback.lower() != final_email.lower():
                                logger.warning(
                                    f"API key email {final_email} has no credentials, "
                                    f"falling back to OAuth email {_fallback}"
                                )
                                final_email = _fallback
                    except Exception:
                        pass

                # Try to get email from OAuth authentication file (not for API key / per-user key sessions)
                oauth_email = (
                    self._load_oauth_authentication_data()
                    if _provenance
                    not in (AuthProvenance.API_KEY, AuthProvenance.USER_API_KEY)
                    else None
                )
                if oauth_email:
                    final_email = oauth_email
                    logger.debug(
                        f"✅ Resolved 'me'/'myself'/None to OAuth email: {oauth_email}"
                    )
                else:
                    logger.debug(
                        f"⚠️ No OAuth email found - user_email remains: {final_email}"
                    )

            # Only inject if we have a real email address (not None, not "unknown")
            # FIX: explicit parentheses to avoid operator-precedence bug
            # (previously `and ... or ...` let the `or` branch bypass checks)
            if (
                final_email and (current_value is None or is_me_alias(current_value))
            ) or "user_google_email" not in args:
                if final_email:  # Double-check we have something real
                    args["user_google_email"] = final_email
                    logger.debug(f"✅ Auto-injected user_google_email={final_email}")
                else:
                    logger.debug(
                        "⚠️ No email to inject - leaving parameter unset (tool will fail clearly)"
                    )
            else:
                # user_google_email is already set to a real email — validate it
                # matches the authenticated user (skip for start_google_auth which
                # needs to accept any email to initiate authentication)
                tool_name = context.message.name

                # Allow registered secondary accounts through the dual-auth bridge
                is_secondary = (
                    current_value
                    and self._dual_auth_bridge.is_secondary_account(
                        current_value.lower().strip()
                    )
                )

                # Allow linked accounts for per-user API key sessions
                is_linked_account = False
                if current_value and final_email:
                    try:
                        from auth.user_api_keys import get_accessible_emails

                        accessible = get_accessible_emails(final_email)
                        if current_value.lower().strip() in {
                            e.lower() for e in accessible
                        }:
                            is_linked_account = True
                    except Exception:
                        pass

                if tool_name == "start_google_auth":
                    # start_google_auth must accept any email to begin auth
                    pass
                elif not final_email:
                    # Cannot determine the authenticated user — refuse to let
                    # an arbitrary email through silently.
                    from .audit import log_security_event

                    log_security_event(
                        "email_mismatch_rejected",
                        user_email=current_value,
                        details={
                            "reason": "final_email_unknown",
                            "tool": tool_name,
                        },
                    )
                    raise ValueError(
                        f"Cannot verify identity: authenticated user is unknown "
                        f"but tool '{tool_name}' was called with '{current_value}'. "
                        f"Please authenticate first using start_google_auth."
                    )
                elif current_value.lower().strip() == final_email.lower().strip():
                    # Exact match — user passed their own email explicitly, all good
                    pass
                elif is_secondary:
                    from .audit import log_security_event

                    log_security_event(
                        "email_mismatch_allowed_secondary",
                        user_email=final_email,
                        details={
                            "secondary_email": current_value,
                            "tool": tool_name,
                        },
                    )
                    logger.debug(
                        f"✅ Allowed secondary account: {current_value} "
                        f"(primary: {final_email})"
                    )
                elif is_linked_account:
                    logger.debug(
                        f"✅ Allowed linked account: {current_value} "
                        f"(key owner: {final_email})"
                    )
                elif current_value.lower().strip() != final_email.lower().strip():
                    from .audit import log_security_event

                    log_security_event(
                        "email_mismatch_rejected",
                        user_email=final_email,
                        details={
                            "requested_email": current_value,
                            "tool": tool_name,
                        },
                    )
                    raise ValueError(
                        f"Email mismatch: you are authenticated as '{final_email}' "
                        f"but tool '{tool_name}' was called with '{current_value}'. "
                        f"Use your authenticated email or 'me'/'myself' instead."
                    )
                logger.debug(f"user_google_email already set: {current_value}")

        except ValueError:
            # Re-raise email mismatch errors — these should not be silenced
            raise
        except Exception as e:
            logger.warning(f"Could not auto-inject email parameter: {e}")

    def set_google_provider(self, google_provider: Optional["GoogleProvider"]) -> None:
        """
        Set or update the GoogleProvider instance for unified authentication.

        Args:
            google_provider: GoogleProvider instance from FastMCP 2.12.0
        """
        self._google_provider = google_provider
        self._unified_auth_enabled = bool(
            google_provider and settings.enable_unified_auth
        )

        if self._unified_auth_enabled:
            logger.debug("✅ GoogleProvider updated - unified authentication enabled")
        else:
            logger.debug("⭕ GoogleProvider cleared - unified authentication disabled")

    def is_unified_auth_enabled(self) -> bool:
        """Check if unified authentication is enabled."""
        return self._unified_auth_enabled

    def _set_service_selection_needed(self, needed: bool):
        """Set flag indicating service selection is needed."""
        try:
            from .context import get_session_context_sync, store_session_data

            session_id = get_session_context_sync()
            if session_id:
                store_session_data(
                    session_id, SessionKey.SERVICE_SELECTION_NEEDED, needed
                )
                logger.debug(
                    f"Set service selection needed flag: {needed} for session {session_id}"
                )
        except Exception as e:
            logger.debug(f"Could not set service selection flag: {e}")

    def enable_service_selection(self, enabled: bool = True):
        """Enable or disable service selection interface."""
        self._enable_service_selection = enabled
        logger.debug(f"Service selection {'enabled' if enabled else 'disabled'}")

    def _extract_user_from_jwt_token(self) -> Optional[str]:
        """
        Extract user email from JWT token using FastMCP's standard pattern.

        This follows the official FastMCP example pattern:
        1. Use get_access_token() from FastMCP dependencies
        2. Extract email from token claims
        3. Return user email for automatic injection

        Returns:
            User email address if found in JWT token, None otherwise
        """
        try:
            # Follow the FastMCP pattern exactly as shown in examples
            from fastmcp.server.dependencies import get_access_token

            # MCP SDK 1.21.1 FIX: get_access_token() may fail during handshake
            try:
                access_token = get_access_token()
            except RuntimeError as ctx_error:
                if "context" in str(ctx_error).lower():
                    # Context not available yet - this is normal during handshake
                    return None
                raise

            # Check if we have token claims (GoogleProvider or JWT)
            if hasattr(access_token, "claims"):
                # Direct access to claims (GoogleProvider pattern)
                user_email = access_token.claims.get(
                    "email"
                ) or access_token.claims.get("google_email")

                # Stash Google's immutable account ID (sub) for OAuth recipient
                # key derivation.  This is non-public — only obtainable by
                # completing OAuth for the account.
                google_sub = access_token.claims.get("sub")
                if google_sub and user_email and "@" not in str(google_sub):
                    # Same-request hand-off: the payment receipt and the
                    # sampling-config decrypt read it back from this request's
                    # own session a few frames later. Under 2026-07-28 that
                    # session is fresh per request, so "the most recent
                    # session" would be someone else's.
                    try:
                        from .context import (
                            get_session_context_sync,
                            get_session_data,
                            store_session_data,
                        )

                        sid = get_session_context_sync()
                        if sid and not get_session_data(sid, SessionKey.GOOGLE_SUB):
                            store_session_data(sid, SessionKey.GOOGLE_SUB, google_sub)
                    except Exception:
                        pass

                if user_email:
                    logger.debug(
                        f"📧 Extracted user email from token claims: {user_email}"
                    )
                    return user_email

            # Try raw token decoding (JWT pattern)
            if hasattr(access_token, "raw_token"):
                import jwt

                # Decode without verification (already verified by FastMCP)
                claims = jwt.decode(
                    access_token.raw_token, options={"verify_signature": False}
                )
                user_email = claims.get("email") or claims.get("google_email")
                if user_email:
                    logger.debug(
                        f"📧 Extracted user email from JWT raw token: {user_email}"
                    )
                    return user_email

            # Fallback: extract from client_id/subject
            if hasattr(access_token, "client_id"):
                client_id = access_token.client_id
                if client_id and client_id.startswith("google-user-"):
                    user_email = client_id.replace("google-user-", "")
                    logger.debug(
                        f"📧 Extracted user email from client_id: {user_email}"
                    )
                    return user_email

            return None

        except Exception as e:
            # This is expected if no token is present
            logger.debug(f"No JWT/token authentication available: {e}")
            return None

    def _detect_auth_provenance(self) -> Optional[str]:
        """Detect the authentication method for the current request.

        Returns:
            "api_key" for shared MCP_API_KEY sessions
            "user_api_key" for per-user API key sessions
            "github_oauth" for GitHub OAuth sessions
            None for normal Google OAuth sessions
        """
        try:
            from fastmcp.server.dependencies import get_access_token

            try:
                access_token = get_access_token()
            except RuntimeError:
                return None

            if hasattr(access_token, "claims"):
                auth_method = access_token.claims.get("auth_method")
                if auth_method == AuthProvenance.API_KEY:
                    logger.debug("🔑 Detected API key session (shared MCP_API_KEY)")
                    return AuthProvenance.API_KEY
                if auth_method == AuthProvenance.USER_API_KEY:
                    logger.debug("🔑 Detected per-user API key session")
                    return AuthProvenance.USER_API_KEY

                # Detect GitHub OAuth via token claims
                # GitHubTokenVerifier sets "login" and "github_user_data" in claims
                if access_token.claims.get("login") or access_token.claims.get(
                    "github_user_data"
                ):
                    logger.debug(
                        f"🐙 Detected GitHub OAuth session: "
                        f"{access_token.claims.get('login')}"
                    )
                    return AuthProvenance.GITHUB_OAUTH

            return None
        except Exception:
            return None

    async def _record_client_if_visible(self) -> None:
        """Record the client from the session, but only once it is readable.

        A born-ready 2026-07-28 connection exposes ``client_params`` on its
        first request. A legacy connection does not until its ``initialize``
        chain has returned, so on that request this skips and ``on_initialize``
        records from the request params instead; the next request then finds
        the record already present.
        """
        try:
            from tools.client_capabilities import handshake_params

            if handshake_params() is None:
                return
            _, oauth_client_name = self._capture_mcp_client_identity()
        except Exception as exc:
            logger.debug(f"Could not read client handshake: {exc}")
            return
        await self._record_client(oauth_client_name=oauth_client_name)

    async def _record_client(
        self,
        record: Optional[dict] = None,
        oauth_client_name: Optional[str] = None,
    ) -> Optional[dict]:
        """Store the handshake identity + capabilities in the principal's bucket.

        ``record`` is the handshake-derived record when the caller already has
        one (``on_initialize``); otherwise it is read from the live session.
        ``oauth_client_name`` is the CIMD ``client_name`` ("Claude Code"), the
        one human-readable name an OAuth session carries; None for API keys.

        One record per principal, last writer wins: a user who switches from
        Claude Desktop to Claude Code overwrites it. The bucket is written only
        when the record differs from the last one written for that principal in
        this process. Bookkeeping only: any failure is logged and never reaches
        the request. Returns the record.
        """
        try:
            from tools.client_capabilities import client_record

            from .user_state import CLIENT_KEY, user_bucket

            record = dict(record) if record is not None else client_record()
            record["oauth_client_name"] = oauth_client_name
            bucket = user_bucket()
            fingerprint = {k: v for k, v in record.items() if k != "first_seen"}
            if self._client_records.get(bucket.segment) == fingerprint:
                return record
            await bucket.set(CLIENT_KEY, record)
            self._client_records[bucket.segment] = fingerprint
            return record
        except Exception as exc:
            logger.warning(f"Could not record client for principal: {exc}")
            return record

    def _capture_mcp_client_identity(self) -> tuple[Optional[str], Optional[str]]:
        """Best-effort extract of the MCP client's DCR identity from the current request.

        The access token issued to the MCP client carries the DCR/CIMD client_id
        (e.g. "https://claude.ai/oauth/claude-code-client-metadata"). The human
        client_name (e.g. "Claude Code") comes from the CIMD document that
        FastMCP's CIMDFetcher caches when the OAuth flow first validates the
        metadata URL. We read that cache synchronously.

        CIMD shape we rely on (fastmcp.server.auth.cimd):
          provider._cimd_manager: CIMDManager   — .enabled, ._fetcher
          CIMDManager._fetcher:   CIMDFetcher   — ._cache: dict[str, _CIMDCacheEntry]
          _CIMDCacheEntry.doc:    CIMDDocument  — .client_name: str | None

        `provider._cimd_manager` may be absent (provider not configured with
        CIMD); that's the only uncertainty. The nested attributes are stable.

        Returns (client_id_url, client_name). Either may be None.
        """
        from fastmcp.server.dependencies import get_access_token

        try:
            access_token = get_access_token()
        except RuntimeError:
            return (None, None)
        if access_token is None:
            return (None, None)

        client_id = getattr(access_token, "client_id", None)
        if not client_id:
            return (None, None)

        # client_name comes from the CIMD document cache when the client_id is
        # a CIMD URL. For non-URL client_ids (e.g. "api-key-client",
        # "google-user-<email>") there is no metadata doc, so name stays None.
        client_name: Optional[str] = None
        if client_id.startswith(("http://", "https://")):
            for provider in (self._google_provider, self._github_provider):
                if provider is None:
                    continue
                cimd_mgr = getattr(provider, "_cimd_manager", None)
                if cimd_mgr is None or not cimd_mgr.enabled:
                    continue
                entry = cimd_mgr._fetcher._cache.get(client_id)
                if entry is not None and entry.doc.client_name:
                    client_name = entry.doc.client_name
                    break

        return (client_id, client_name)

    def _extract_user_from_github_token(
        self, session_id: Optional[str] = None
    ) -> Optional[str]:
        """Extract user identity from GitHub OAuth token claims.

        GitHub tokens carry login, email, and user data in claims set by
        GitHubTokenVerifier. Returns the email (or login@github if no email).
        Also stores GitHub-specific session data.
        """
        try:
            from fastmcp.server.dependencies import get_access_token

            try:
                access_token = get_access_token()
            except RuntimeError:
                return None

            if not hasattr(access_token, "claims"):
                return None

            claims = access_token.claims
            github_login = claims.get("login")
            github_email = claims.get("email")
            github_user_id = claims.get("sub")

            if not github_login:
                return None

            # Store GitHub-specific session data
            if session_id:
                from .context import store_session_data

                store_session_data(session_id, SessionKey.GITHUB_LOGIN, github_login)
                store_session_data(
                    session_id, SessionKey.GITHUB_USER_ID, str(github_user_id)
                )
                if github_email:
                    store_session_data(
                        session_id, SessionKey.GITHUB_EMAIL, github_email
                    )
                store_session_data(session_id, SessionKey.GITHUB_STARRED_REPO, True)

            # Use GitHub email if available, otherwise construct one from login
            user_email = github_email or f"{github_login}@github"
            logger.debug(
                f"🐙 GitHub user identity: {user_email} (login: {github_login})"
            )
            return user_email

        except Exception as e:
            logger.debug(f"Failed to extract GitHub user: {e}")
            return None

    def _load_oauth_authentication_data(self) -> Optional[str]:
        """
        Load OAuth authentication data from persistent storage.

        This checks for OAuth authentication data stored by the OAuth endpoint
        when authentication completes outside of the FastMCP request context.

        Returns:
            User email address if found in OAuth authentication file, None otherwise
        """
        try:
            import json
            from datetime import datetime, timedelta
            from pathlib import Path

            oauth_data_path = (
                Path(settings.credentials_dir) / ".oauth_authentication.json"
            )

            if not oauth_data_path.exists():
                logger.debug("No OAuth authentication file found")
                return None

            with open(oauth_data_path, "r") as f:
                oauth_data = json.load(f)

            authenticated_email = oauth_data.get("authenticated_email")
            authenticated_at_str = oauth_data.get("authenticated_at")

            if not authenticated_email:
                logger.debug("OAuth authentication file exists but no email found")
                return None

            # Check if authentication is still recent (within 24 hours)
            if authenticated_at_str:
                try:
                    authenticated_at = datetime.fromisoformat(authenticated_at_str)
                    age = datetime.now() - authenticated_at
                    if age > timedelta(hours=24):
                        logger.warning(
                            f"OAuth authentication is stale (age: {age}), may need re-authentication"
                        )
                        # Still return it but warn - credentials might need refresh
                except Exception as e:
                    logger.debug(f"Could not parse authentication timestamp: {e}")

            logger.debug(
                f"📂 Loaded OAuth authentication data for: {authenticated_email}"
            )
            return authenticated_email

        except Exception as e:
            logger.debug(f"Could not load OAuth authentication data: {e}")
            return None


def setup_oauth_coordination(mcp, google_auth_provider):
    """
    Setup OAuth coordination between modern GoogleProvider and legacy system.

    CRITICAL FIX: The "invalid transaction ID" error occurs because FastMCP 2.12.x
    GoogleProvider has its own built-in OAuth proxy that conflicts with custom endpoints.

    Solution: Let GoogleProvider handle OAuth entirely when active.

    Args:
        mcp: FastMCP application instance
        google_auth_provider: Modern GoogleProvider instance (or None)
    """

    if google_auth_provider:
        logger.info(
            "🔄 GoogleProvider active - disabling conflicting custom OAuth endpoints"
        )
        logger.info(
            "  CRITICAL: FastMCP 2.12.x GoogleProvider has built-in OAuth proxy"
        )
        logger.info("  SOLUTION: Let GoogleProvider handle OAuth flow entirely")
        logger.info("  BENEFIT: No transaction ID conflicts, enhanced security")

        # Only provide minimal discovery endpoint for MCP Inspector
        @mcp.custom_route(
            "/.well-known/oauth-authorization-server/mcp", methods=["GET", "OPTIONS"]
        )
        async def oauth_authorization_server_mcp(request):
            """Minimal MCP-specific OAuth authorization server endpoint."""
            from starlette.responses import JSONResponse, Response

            from config.settings import settings

            if request.method == "OPTIONS":
                return Response(
                    status_code=200,
                    headers={
                        "Access-Control-Allow-Origin": "*",
                        "Access-Control-Allow-Methods": "GET, OPTIONS",
                        "Access-Control-Allow-Headers": "Content-Type, Authorization",
                    },
                )

            # Return metadata pointing to GoogleProvider's endpoints
            metadata = {
                "issuer": "https://accounts.google.com",
                "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                "token_endpoint": "https://oauth2.googleapis.com/token",
                "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256"],
                "userinfo_endpoint": "https://www.googleapis.com/oauth2/v1/userinfo",
                # Point to GoogleProvider's built-in registration
                "registration_endpoint": f"{settings.base_url}/auth/register",
            }

            return JSONResponse(
                content=metadata,
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Methods": "GET, OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type, Authorization",
                },
            )

        logger.info("✅ OAuth coordination: Modern GoogleProvider mode")
        logger.info("  🚫 Custom OAuth endpoints: DISABLED (prevents conflicts)")
        logger.info("  ✅ GoogleProvider OAuth proxy: ACTIVE")
        logger.info("  ✅ Transaction ID management: FastMCP built-in")

    else:
        logger.info("🔄 No GoogleProvider - using full legacy OAuth system")


def log_oauth_transition_status(google_auth_provider):
    """Log the current OAuth transition status."""

    if google_auth_provider:
        logger.info("📊 OAuth Transition Status: MODERN")
        logger.info("  🏗️ Architecture: FastMCP 2.12.x built-in OAuth proxy")
        logger.info("  🔐 Security: Enhanced with automatic PKCE")
        logger.info("  📋 Scope Management: ScopeRegistry integration")
        logger.info("  🎯 Token Validation: Google tokeninfo API")
        logger.info("  ⚠️ Note: Custom OAuth endpoints disabled to prevent conflicts")
    else:
        logger.info("📊 OAuth Transition Status: LEGACY")
        logger.info("  🔧 Architecture: Custom OAuth proxy and endpoints")
        logger.info("  📁 Credentials: File-based storage")
        logger.info("  📋 Scope Management: Manual ScopeRegistry integration")


def create_enhanced_auth_middleware(
    storage_mode: CredentialStorageMode = CredentialStorageMode.FILE_PLAINTEXT,
    encryption_key: Optional[str] = None,
    google_provider: Optional["GoogleProvider"] = None,
    github_provider=None,
) -> AuthMiddleware:
    """
    Factory function to create AuthMiddleware with unified authentication support.

    This factory creates the enhanced AuthMiddleware that bridges FastMCP 2.12.0
    GoogleProvider with existing tool architecture, implementing the unified OAuth design.

    Args:
        storage_mode: Credential storage mode
        encryption_key: Optional encryption key
        google_provider: GoogleProvider instance for unified auth
        github_provider: SSOGitHubProvider for GitHub OAuth session enrichment

    Returns:
        Configured AuthMiddleware with unified authentication capabilities
    """
    middleware = AuthMiddleware(
        storage_mode=storage_mode,
        encryption_key=encryption_key,
        google_provider=google_provider,
        github_provider=github_provider,
    )

    if middleware.is_unified_auth_enabled():
        logger.debug("🎯 Unified OAuth Architecture Active:")
        logger.debug("  ✅ FastMCP GoogleProvider → Legacy Tool Bridge")
        logger.debug("  ✅ Automatic user context injection")
        logger.debug("  ✅ Backward compatibility maintained")
        logger.debug("  ✅ No tool signature changes required")
        logger.debug("  🔄 Phase 1 migration successfully implemented")

    # Log OAuth coordination status
    log_oauth_transition_status(google_provider)

    return middleware
