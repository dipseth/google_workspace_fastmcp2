"""Application configuration using Pydantic Settings."""

import logging
import os
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing_extensions import List, Literal, Optional

from config.enhanced_logging import setup_logger

logger = setup_logger()
from urllib.parse import urlparse

# Lazy import for compatibility shim to avoid circular imports
_COMPATIBILITY_AVAILABLE = None  # Will be checked lazily


class Settings(BaseSettings):
    """Application configuration using Pydantic Settings"""

    # OAuth Configuration (either use JSON file OR individual credentials)
    google_client_secrets_file: str = ""  # Path to client_secret.json file
    google_client_id: str = ""
    google_client_secret: str = ""
    oauth_redirect_uri: str = "http://localhost:8002/oauth2callback"

    # Server Configuration
    server_port: int = 8002
    server_host: str = "localhost"
    server_name: str = "Google Drive Upload Server"

    # HTTPS/SSL Configuration
    # Default to False for Docker compatibility - explicitly enable via .env when needed
    enable_https: bool = False
    ssl_cert_file: str = ""  # Path to SSL certificate (e.g., "./localhost+2.pem")
    ssl_key_file: str = ""  # Path to SSL private key (e.g., "./localhost+2-key.pem")
    ssl_ca_file: str = ""  # Optional CA file for client certificate verification

    # Storage Configuration
    credentials_dir: str = str(Path(__file__).parent.parent / "credentials")
    credential_storage_mode: str = "FILE_ENCRYPTED"
    chat_service_account_file: str = ""

    # Attachment download temp directory (for signed URL mode)
    attachment_temp_dir: str = "/tmp/gw-mcp-attachments"
    # Largest file download_drive_file will fetch (signed URL / save_dir modes)
    drive_download_max_size_mb: int = 100

    # Drive upload — client filesystem mode
    # When False (default), `path` is interpreted as the server's local
    # filesystem — suitable for stdio and any deployment where the client
    # and server share a filesystem (the common case).
    # When True, `upload_to_drive` treats `path` as a path on the *client's*
    # filesystem and orchestrates client→server→Drive transport via an
    # HMAC-signed PUT URL (see drive/upload_staging.py and
    # tools/drive_upload_endpoints.py). Enable this on remote/hosted
    # deployments where clients and the server are on different machines.
    drive_upload_client_fs: bool = False
    # Embed each rendered EmailSpec in the HTML as an invisible comment so a
    # sent/drafted email can later be saved as a re-parametrisable template
    # (manage_email_templates action="save" with draft_id/message_id).
    gmail_embed_email_spec: bool = True
    # Where client-filesystem uploads are staged between the PUT and the
    # finalize call. Running more than one replica: point this at a volume
    # every replica mounts, or set drive_upload_staging_uri. Replicas must also
    # share .auth_encryption_key (see drive/upload_staging.py).
    drive_upload_temp_dir: str = "/tmp/gw-mcp-drive-uploads"
    # Optional gs://bucket/prefix to stage in Cloud Storage instead (needs
    # google-cloud-storage). drive_upload_temp_dir then only holds in-flight PUTs.
    drive_upload_staging_uri: str = ""
    drive_upload_max_size_mb: int = 100
    drive_upload_ttl_seconds: int = 900

    @property
    def is_cloud_deployment(self) -> bool:
        """Detect if running in FastMCP Cloud."""
        return os.getenv("FASTMCP_CLOUD", "false").lower() in ("true", "1", "yes", "on")

    # Qdrant Configuration
    qdrant_url: str = "http://localhost:6333"
    qdrant_key: str = "NONE"
    qdrant_host: Optional[str] = None  # Will be set from qdrant_url
    qdrant_port: Optional[int] = None  # Will be set from qdrant_url
    qdrant_api_key: Optional[str] = None  # Will be set from qdrant_key
    qdrant_prefer_grpc: bool = (
        True  # Use gRPC to avoid SSL certificate issues with cloud Qdrant
    )

    # Primary Qdrant collection for MCP tool responses / analytics
    tool_collection: str = Field(
        default="mcp_tool_responses",
        description="Primary Qdrant collection for MCP tool responses and analytics",
        json_schema_extra={"env": "TOOL_COLLECTION"},
    )

    # Qdrant Docker Auto-Launch Configuration
    # When enabled, automatically launches Qdrant via Docker if not reachable
    qdrant_auto_launch: bool = Field(
        default=True,
        description="Automatically launch Qdrant via Docker if not reachable (local URLs only)",
        json_schema_extra={"env": "QDRANT_AUTO_LAUNCH"},
    )
    qdrant_docker_image: str = Field(
        default="qdrant/qdrant:latest",
        description="Docker image for Qdrant container",
        json_schema_extra={"env": "QDRANT_DOCKER_IMAGE"},
    )
    qdrant_docker_container_name: str = Field(
        default="mcp-qdrant",
        description="Name for the Qdrant Docker container",
        json_schema_extra={"env": "QDRANT_DOCKER_CONTAINER_NAME"},
    )
    qdrant_docker_grpc_port: int = Field(
        default=6334,
        description="gRPC port to expose for Qdrant container",
        json_schema_extra={"env": "QDRANT_DOCKER_GRPC_PORT"},
    )
    qdrant_docker_data_dir: str = Field(
        default="",
        description="Persistent data directory for Qdrant. If empty, uses credentials_dir/qdrant_data",
        json_schema_extra={"env": "QDRANT_DOCKER_DATA_DIR"},
    )
    qdrant_docker_startup_timeout: int = Field(
        default=30,
        description="Seconds to wait for Qdrant container to become ready",
        json_schema_extra={"env": "QDRANT_DOCKER_STARTUP_TIMEOUT"},
    )
    qdrant_docker_stop_on_exit: bool = Field(
        default=False,
        description="Stop Qdrant container when MCP server exits (only if we started it)",
        json_schema_extra={"env": "QDRANT_DOCKER_STOP_ON_EXIT"},
    )

    # Logging
    log_level: str = "INFO"

    # Security
    session_timeout_minutes: int = 60

    # Gmail Allow List Configuration
    gmail_allow_list: str = ""  # Comma-separated list of email addresses

    # Gmail Elicitation Configuration (for MCP client compatibility)
    gmail_enable_elicitation: bool = True  # Enable elicitation for untrusted recipients
    gmail_elicitation_fallback: str = (
        "block"  # What to do if elicitation fails: "block", "allow", "draft"
    )

    # Qdrant Tool Response Collection Cache Configuration
    mcp_tool_responses_collection_cache_days: int = 5  # Default to 14 days retention

    # Sampling Tools Configuration
    sampling_tools: bool = False  # Enable sampling middleware tools (default: False)
    sampling_validation_enabled: bool = Field(
        default=True,
        description="Enable per-tool validation agents for semantic input validation via sampling",
        json_schema_extra={"env": "SAMPLING_VALIDATION_ENABLED"},
    )
    anthropic_api_key: Optional[str] = None  # For sampling fallback handler

    # LiteLLM Sampling Configuration
    litellm_model: str = Field(
        default="openai/zai-org-glm-4.6",
        description="LiteLLM model identifier (provider/model format, e.g. 'openai/zai-org-glm-4.6' for Venice AI, 'anthropic/claude-sonnet-4-6')",
        json_schema_extra={"env": "LITELLM_MODEL"},
    )
    litellm_api_key: Optional[str] = Field(
        default=None,
        description="API key for the LiteLLM provider. Falls back to VENICE_INFERENCE_KEY or provider-specific env vars.",
        json_schema_extra={"env": "LITELLM_API_KEY"},
    )
    litellm_api_base: Optional[str] = Field(
        default=None,
        description="Custom API base URL for OpenAI-compatible providers (e.g. 'https://api.venice.ai/api/v1')",
        json_schema_extra={"env": "LITELLM_API_BASE"},
    )
    venice_inference_key: Optional[str] = Field(
        default=None,
        description="Venice AI API key (used as LiteLLM api_key when model targets Venice)",
        json_schema_extra={"env": "VENICE_INFERENCE_KEY"},
    )
    sampling_provider: str = Field(
        default="auto",
        description="Sampling provider: 'auto' (LiteLLM if configured, else Anthropic), 'litellm', or 'anthropic'",
        json_schema_extra={"env": "SAMPLING_PROVIDER"},
    )
    sampling_allow_header_override: bool = Field(
        default=False,
        description=(
            "Honor X-Sampling-Model / X-Sampling-Api-Base / X-Sampling-Api-Key request "
            "headers as a per-request LLM override for server-side sampling. Used by the "
            "cross-model evals harness (FastMCP 4 has no client-fulfilled sampling)."
        ),
        json_schema_extra={"env": "SAMPLING_ALLOW_HEADER_OVERRIDE"},
    )

    # MCP List Page Size Configuration
    # Controls pagination of tools/resources/prompts listing responses.
    # Set to 0 or None to disable pagination (return all items in one response).
    # IMPORTANT: If this value is smaller than the number of enabled tools for a
    # session, clients that don't handle MCP pagination will miss tools on later pages.
    list_page_size: int = Field(
        default=0,
        description="Page size for MCP list operations (tools, resources, prompts). 0 = no pagination.",
        json_schema_extra={"env": "LIST_PAGE_SIZE"},
    )

    # Minimal Tools Startup Configuration
    # When enabled, server starts with only essential tools (protected infra tools)
    # Clients can enable tools as needed, and their state persists across reconnects
    minimal_tools_startup: bool = Field(
        default=False,
        description="Start server with minimal tools enabled. New sessions get bare minimum, reconnecting sessions restore their previous tool state.",
        json_schema_extra={"env": "MINIMAL_TOOLS_STARTUP"},
    )

    # Session tool state persistence file location
    session_tool_state_file: str = Field(
        default="",
        description="Path to JSON file for persisting session tool states across server restarts. If empty, uses credentials_dir/session_tool_states.json",
        json_schema_extra={"env": "SESSION_TOOL_STATE_FILE"},
    )

    # Default enabled services for minimal startup mode
    # Comma-separated list of service names from ScopeRegistry (e.g., "drive,gmail,calendar")
    # When minimal_tools_startup is enabled, tools for these services will be enabled by default
    # If empty, only protected infrastructure tools are enabled
    minimal_startup_services: str = Field(
        default="",
        description="Comma-separated list of services to enable by default in minimal startup mode (e.g., 'drive,gmail'). Empty = only protected tools.",
        json_schema_extra={"env": "MINIMAL_STARTUP_SERVICES"},
    )

    # Centralized Embedding Service Configuration
    embedding_minilm_model: str = Field(
        default="sentence-transformers/all-MiniLM-L6-v2",
        description="MiniLM model for dense 384-dim embeddings",
        json_schema_extra={"env": "EMBEDDING_MINILM_MODEL"},
    )
    embedding_colbert_model: str = Field(
        default="colbert-ir/colbertv2.0",
        description="ColBERT model for multi-vector 128-dim embeddings",
        json_schema_extra={"env": "EMBEDDING_COLBERT_MODEL"},
    )
    embedding_bge_model: str = Field(
        default="BAAI/bge-small-en-v1.5",
        description="BGE-small model for icon search embeddings",
        json_schema_extra={"env": "EMBEDDING_BGE_MODEL"},
    )
    embedding_eager_load: str = Field(
        default="",
        description="Comma-separated embedding slots to preload on startup (e.g. 'minilm,colbert')",
        json_schema_extra={"env": "EMBEDDING_EAGER_LOAD"},
    )

    # ColBERT Embedding Configuration (Development/Testing)
    colbert_embedding_dev: bool = Field(
        default=False,
        description="Enable ColBERT multi-vector embeddings initialization on startup for development/testing",
        json_schema_extra={"env": "COLBERT_EMBEDDING_DEV"},
    )

    # Gmail draft preview card
    # Remote email images are fetched and inlined as data: URIs because hosts
    # build the app iframe's img-src from declared CSP domains and scheme-only
    # grants ("https:") are not honoured everywhere. The cost is payload: the
    # base64 rides in the tool result's structuredContent, and some hosts also
    # surface that to the model. Disable if preview payload size matters more
    # than seeing remote images.
    draft_preview_inline_images: bool = Field(
        default=True,
        description="Fetch and inline remote images in the Gmail draft preview card",
        json_schema_extra={"env": "DRAFT_PREVIEW_INLINE_IMAGES"},
    )

    # Downgrade app cards to plain results for clients that cannot draw them,
    # saving the whole view payload. A client qualifies by advertising the MCP
    # Apps UI extension (io.modelcontextprotocol/ui) *or* by matching
    # draft_preview_ui_clients below — because "did not advertise" is not the
    # same as "cannot render": some hosts draw MCP UI without declaring the
    # extension. Set false to send cards to every client unconditionally.
    draft_preview_ui_gating: bool = Field(
        default=True,
        description="Return plain results instead of app cards to clients with no sign of MCP UI support",
        json_schema_extra={"env": "DRAFT_PREVIEW_UI_GATING"},
    )

    # Clients known to render MCP UI without advertising the extension, matched
    # case-insensitively as substrings of clientInfo.name from the initialize
    # handshake. A heuristic — a client may send any name it likes — but this
    # decides payload size, not access, so a wrong guess costs tokens only.
    # The server logs each client's reported name once per session; check the
    # log for "[ui-gating] client=" to see what a host actually calls itself.
    draft_preview_ui_clients: str = Field(
        default="claude-ai,claudeai,claude-desktop",
        description="Comma-separated clientInfo.name fragments treated as MCP UI capable",
        json_schema_extra={"env": "DRAFT_PREVIEW_UI_CLIENTS"},
    )

    # Skills Provider Configuration
    # When enabled, generates skill documents from ModuleWrapper and serves via FastMCP
    enable_skills_provider: bool = Field(
        default=False,
        description="Generate skill documents and serve them over MCP",
        json_schema_extra={"env": "ENABLE_SKILLS_PROVIDER"},
    )
    skills_directory: str = Field(
        default="",
        description="Directory for skill documents. If empty, uses ~/.claude/skills",
        json_schema_extra={"env": "SKILLS_DIRECTORY"},
    )
    skills_auto_regenerate: bool = Field(
        default=True,
        description="Regenerate skill documents on startup",
        json_schema_extra={"env": "SKILLS_AUTO_REGENERATE"},
    )

    # Google Chat Card Collection Configuration
    # Collection uses three named vectors:
    #   - components: Identity (Name + Type + Path + Docstring)
    #   - inputs: Values (defaults, enums, instance_params)
    #   - relationships: Graph (parent-child connections)
    card_collection: str = Field(
        default="mcp_gchat_cards",
        description="Qdrant collection for Google Chat card components, templates, and feedback patterns",
        json_schema_extra={"env": "CARD_COLLECTION"},
    )

    # Component Relationship Collection Configuration
    relationship_collection: str = Field(
        default="mcp_component_relationships",
        description="Qdrant collection for card component relationships (parent→child paths)",
        json_schema_extra={"env": "RELATIONSHIP_COLLECTION"},
    )

    # Google Chat Default Webhook URL
    # When set, this becomes the default webhook for all card tools (send_dynamic_card, etc.)
    # Useful for development/testing when you always want to send to the same space
    mcp_chat_webhook: str = Field(
        default="",
        description="Default Google Chat webhook URL for card tools. When set, card tools use this as the default webhook_url parameter.",
        json_schema_extra={"env": "MCP_CHAT_WEBHOOK"},
    )

    # Phase 1 OAuth Migration Feature Flags
    enable_unified_auth: bool = True
    legacy_compat_mode: bool = True
    credential_migration: bool = True
    service_caching: bool = True
    enhanced_logging: bool = True

    # Security Configuration
    auth_security_level: str = Field(
        default="standard",
        description="Authentication security level: 'standard', 'high', or 'custom'",
        json_schema_extra={"env": "AUTH_SECURITY_LEVEL"},
    )

    # Calendar Configuration
    default_timezone: str = Field(
        default="UTC",
        description="Default IANA timezone for calendar events when no timezone is specified (e.g., 'America/Chicago')",
        json_schema_extra={"env": "DEFAULT_TIMEZONE"},
    )

    # Template Configuration
    jinja_template_strict_mode: bool = Field(
        default=True,
        description="When enabled, template processing errors will cause tool execution to fail instead of just logging the error",
        json_schema_extra={"env": "JINJA_TEMPLATE_STRICT_MODE"},
    )

    # Code Mode Configuration
    # Enabled by default: replaces the full tool catalog with BM25 search + sandboxed execution
    # LLMs discover tools via search instead of loading all schemas upfront
    # Set ENABLE_CODE_MODE=false to expose the classic full tool catalog instead
    enable_code_mode: bool = Field(
        default=True,
        description="Enable CodeMode transform for BM25 tool discovery (default). Set false for the classic full tool catalog.",
        json_schema_extra={"env": "ENABLE_CODE_MODE"},
    )

    # App Providers (FastMCP 3.2+)
    # When enabled, registers Approval and Choice providers for interactive UIs
    enable_app_providers: bool = Field(
        default=False,
        description="Enable FastMCP App providers (Approval, Choice)",
        json_schema_extra={"env": "ENABLE_APP_PROVIDERS"},
    )

    # Events (SEP-3415, io.modelcontextprotocol/events). Off by default: the
    # fastmcp-events API is experimental, and an event read goes straight to
    # Google as the subscriber, past the tool middleware (privacy masking,
    # payment gating, per-session tool toggles).
    enable_events: bool = Field(
        default=False,
        description="Serve Gmail, Drive, Calendar and Forms changes as MCP events clients can subscribe to",
        json_schema_extra={"env": "ENABLE_EVENTS"},
    )
    events_poll_interval_seconds: int = Field(
        default=30,
        ge=5,
        description="How long clients are told to wait between polls; also how often an open push stream or webhook subscription reads Google",
        json_schema_extra={"env": "EVENTS_POLL_INTERVAL_SECONDS"},
    )
    events_webhooks_enabled: bool = Field(
        default=False,
        description="Let a client subscribe with an https URL the server POSTs signed events to. Needs an auth provider.",
        json_schema_extra={"env": "EVENTS_WEBHOOKS_ENABLED"},
    )
    events_webhooks_allow_private: bool = Field(
        default=False,
        description="Allow webhook URLs on private and loopback addresses (local development only)",
        json_schema_extra={"env": "EVENTS_WEBHOOKS_ALLOW_PRIVATE"},
    )
    events_webhooks_ca_file: str = Field(
        default="",
        description="Extra CA certificate to trust when POSTing webhooks, e.g. the mkcert root for a local receiver",
        json_schema_extra={"env": "EVENTS_WEBHOOKS_CA_FILE"},
    )

    # Multi-Dimensional Search (Horizon 1 — RIC-TRM)
    # When enabled, callers use search_hybrid_multidim (multiplicative cross-dim scoring)
    # instead of search_hybrid (RRF rank fusion). POC validated: +9.5% Top-1 accuracy.
    enable_multidim_search: bool = Field(
        default=False,
        description="Use multi-dimensional scoring instead of RRF for hybrid search",
        json_schema_extra={"env": "ENABLE_MULTIDIM_SEARCH"},
    )

    search_mode: str = Field(
        default="rrf",
        description="Search scoring mode: 'rrf' (legacy), 'multidim' (multiplicative), 'learned' (trained MLP), 'recursive' (iterative refinement)",
        json_schema_extra={"env": "SEARCH_MODE"},
    )

    # Card-builder slot assignment: how much say the learned model gets over
    # where content lands. "always" pins an item whenever its current pool has
    # unmet DSL demand (legacy — the model is then never consulted).
    # "confidence" lets UnifiedTRN release an item when it prefers a different,
    # still-demanded pool. See gchat/card_builder/slot_assignment.py.
    slot_pin_mode: str = Field(
        default="always",
        description="Slot assignment pinning: 'always' (legacy) or 'confidence' (model may reroute)",
        json_schema_extra={"env": "SLOT_PIN_MODE"},
    )

    # NOTE: pool_head is not calibrated (label_smoothing=0.1 caps max-prob near
    # 0.92), so this behaves as an on/off switch rather than a tuning dial.
    slot_reroute_confidence: float = Field(
        default=0.70,
        description="Min model confidence to move an item out of its current pool",
        json_schema_extra={"env": "SLOT_REROUTE_CONFIDENCE"},
    )

    # Shadow A/B scoring — runs all 3 search modes on every query, logs comparison
    search_shadow_scoring: bool = Field(
        default=False,
        description="Enable shadow A/B scoring: run all search modes and log comparison metrics",
        json_schema_extra={"env": "SEARCH_SHADOW_SCORING"},
    )

    # Recursive refinement settings (H3 bridge)
    recursive_max_cycles: int = Field(
        default=3,
        description="Max refinement cycles for recursive search mode",
        json_schema_extra={"env": "RECURSIVE_MAX_CYCLES"},
    )
    recursive_halt_margin: float = Field(
        default=0.5,
        description="Score margin between #1 and #2 to stop recursion early",
        json_schema_extra={"env": "RECURSIVE_HALT_MARGIN"},
    )
    recursive_alpha_init: float = Field(
        default=0.7,
        description="Initial query blend weight for recursive refinement (alpha * original + (1-alpha) * top-K mean)",
        json_schema_extra={"env": "RECURSIVE_ALPHA_INIT"},
    )

    # Dual-Head Scorer Configuration
    dual_head_form_weight: float = Field(
        default=0.6,
        description="Form vs content weight for dual-head scorer (1.0 = pure form, 0.0 = pure content)",
        json_schema_extra={"env": "DUAL_HEAD_FORM_WEIGHT"},
    )
    recursive_alpha_decay: float = Field(
        default=0.1,
        description="Per-cycle alpha decay for recursive dual-head search (shifts from form to content)",
        json_schema_extra={"env": "RECURSIVE_ALPHA_DECAY"},
    )
    recursive_content_pool_size: int = Field(
        default=10,
        description="Candidate pool size for content RecommendQuery in recursive search",
        json_schema_extra={"env": "RECURSIVE_CONTENT_POOL_SIZE"},
    )

    # Model Artifact Management
    # Multi-provider model artifact download + local cache with py-key-value-aio registry
    model_artifact_enabled: bool = Field(
        default=False,
        description="Enable cloud model artifact download on startup",
        json_schema_extra={"env": "MODEL_ARTIFACT_ENABLED"},
    )
    model_artifact_uri: str = Field(
        default="",
        description=(
            "JSON mapping of domain->artifact URI, or single URI for all domains. "
            "Supports gs://, s3://, az://, https:// schemes. "
            'Example: \'{"gchat": "gs://my-bucket/trm/best_model_unified.pt"}\'. '
            "Only map a domain you have actually trained a model for: a checkpoint "
            "carries its domain's pool vocabulary and component mapping, so pointing "
            "two domains at the same file makes one of them score confident nonsense. "
            "Unmapped domains now resolve to no model rather than borrowing another "
            "domain's — see tests/module/test_checkpoint_domain_resolution.py."
        ),
        json_schema_extra={"env": "MODEL_ARTIFACT_URI"},
    )
    model_artifact_cache_dir: str = Field(
        default="",
        description="Local directory for cached model artifacts. If empty, uses credentials_dir/model_cache",
        json_schema_extra={"env": "MODEL_ARTIFACT_CACHE_DIR"},
    )
    model_artifact_registry_backend: str = Field(
        default="file",
        description="Registry backend for artifact metadata: 'memory', 'file', or 'redis'",
        json_schema_extra={"env": "MODEL_ARTIFACT_REGISTRY_BACKEND"},
    )
    model_artifact_checksum_verify: bool = Field(
        default=True,
        description="Verify SHA-256 checksum of downloaded artifacts against registry",
        json_schema_extra={"env": "MODEL_ARTIFACT_CHECKSUM_VERIFY"},
    )

    # Response Limiting Configuration
    response_limit_max_size: int = Field(
        default=500_000,
        description="Maximum tool response size in bytes before truncation (0 = disabled). Default 500KB.",
        json_schema_extra={"env": "RESPONSE_LIMIT_MAX_SIZE"},
    )
    response_limit_tools: str = Field(
        default="",
        description="Comma-separated tool names to limit. Empty = all tools.",
        json_schema_extra={"env": "RESPONSE_LIMIT_TOOLS"},
    )

    # Privacy Mode Configuration
    privacy_mode: str = Field(
        default="disabled",
        description="Privacy mode: 'disabled', 'auto' (field heuristics + value patterns), or 'strict' (encrypt all strings)",
        json_schema_extra={"env": "PRIVACY_MODE"},
    )
    privacy_field_patterns: str = Field(
        default="",
        description="Comma-separated additional field names to treat as PII",
        json_schema_extra={"env": "PRIVACY_FIELD_PATTERNS"},
    )
    privacy_exclude_tools: str = Field(
        default="manage_tools,check_drive_auth,get_server_info,set_privacy_mode",
        description="Comma-separated tool names to exclude from privacy processing",
        json_schema_extra={"env": "PRIVACY_EXCLUDE_TOOLS"},
    )

    # X402 Payment Protocol Configuration
    payment_enabled: bool = Field(
        default=False,
        description="Enable x402 payment protocol for tool access gating",
        json_schema_extra={"env": "PAYMENT_ENABLED"},
    )
    payment_recipient_wallet: str = Field(
        default="",
        description="Wallet address to receive USDC payments",
        json_schema_extra={"env": "PAYMENT_RECIPIENT_WALLET"},
    )
    payment_usdc_amount: str = Field(
        default="0.01",
        description="Required USDC payment amount",
        json_schema_extra={"env": "PAYMENT_USDC_AMOUNT"},
    )
    payment_chain_id: int = Field(
        default=84532,
        description="Blockchain chain ID (derived from payment_network for backward compat)",
        json_schema_extra={"env": "PAYMENT_CHAIN_ID"},
    )
    payment_network: str = Field(
        default="eip155:84532",
        description="CAIP-2 network identifier (Base Sepolia default = testnet-safe)",
        json_schema_extra={"env": "PAYMENT_NETWORK"},
    )
    payment_facilitator_url: str = Field(
        default="https://x402.org/facilitator",
        description="x402 facilitator service URL for payment verification/settlement",
        json_schema_extra={"env": "PAYMENT_FACILITATOR_URL"},
    )
    payment_scheme: str = Field(
        default="exact",
        description="x402 payment scheme (exact = EIP-3009 signature-based)",
        json_schema_extra={"env": "PAYMENT_SCHEME"},
    )
    payment_rpc_url: str = Field(
        default="",
        description="RPC URL for on-chain verification (legacy, kept for backward compat)",
        json_schema_extra={"env": "PAYMENT_RPC_URL"},
    )
    payment_verification_url: str = Field(
        default="",
        description="External verification service URL (legacy, kept for backward compat)",
        json_schema_extra={"env": "PAYMENT_VERIFICATION_URL"},
    )
    payment_session_ttl_minutes: int = Field(
        default=60,
        description="Minutes a payment verification remains valid",
        json_schema_extra={"env": "PAYMENT_SESSION_TTL_MINUTES"},
    )
    payment_gated_tools: str = Field(
        default="",
        description="Comma-separated tool names to gate. Empty = all tools.",
        json_schema_extra={"env": "PAYMENT_GATED_TOOLS"},
    )
    payment_free_for_oauth: bool = Field(
        default=True,
        description="OAuth and per-user API key sessions bypass payment",
        json_schema_extra={"env": "PAYMENT_FREE_FOR_OAUTH"},
    )
    receipt_collection: str = Field(
        default="mcp_payment_receipts",
        description="Qdrant collection for payment receipt storage",
        json_schema_extra={"env": "RECEIPT_COLLECTION"},
    )

    # Payment Flow UX Configuration
    payment_auto_open_browser: bool = Field(
        default=True,
        description="Automatically open browser payment page on 402 Payment Required",
        json_schema_extra={"env": "PAYMENT_AUTO_OPEN_BROWSER"},
    )
    payment_send_email: bool = Field(
        default=False,
        description="Send payment request email on 402 Payment Required",
        json_schema_extra={"env": "PAYMENT_SEND_EMAIL"},
    )
    payment_poll_timeout_seconds: int = Field(
        default=300,
        description="Max seconds to wait for browser/email payment completion",
        json_schema_extra={"env": "PAYMENT_POLL_TIMEOUT_SECONDS"},
    )
    payment_poll_interval_seconds: int = Field(
        default=2,
        description="Seconds between payment completion polls",
        json_schema_extra={"env": "PAYMENT_POLL_INTERVAL_SECONDS"},
    )
    payment_token_ttl_seconds: int = Field(
        default=900,
        description="TTL for HMAC-signed payment tokens (default: 15 minutes)",
        json_schema_extra={"env": "PAYMENT_TOKEN_TTL_SECONDS"},
    )

    # Cost Tracking Rates (USD)
    sampling_input_token_rate: float = Field(
        default=0.000003,
        description="Cost per input token in USD (default: Claude Sonnet rate)",
        json_schema_extra={"env": "SAMPLING_INPUT_TOKEN_RATE"},
    )
    sampling_output_token_rate: float = Field(
        default=0.000015,
        description="Cost per output token in USD (default: Claude Sonnet rate)",
        json_schema_extra={"env": "SAMPLING_OUTPUT_TOKEN_RATE"},
    )
    sampling_default_model: str = Field(
        default="claude-sonnet-4-6",
        description="Default model identifier for cost tracking",
        json_schema_extra={"env": "SAMPLING_DEFAULT_MODEL"},
    )
    qdrant_cost_per_upsert: float = Field(
        default=0.0001,
        description="Estimated USD cost per Qdrant upsert operation",
        json_schema_extra={"env": "QDRANT_COST_PER_UPSERT"},
    )
    qdrant_cost_per_search: float = Field(
        default=0.00005,
        description="Estimated USD cost per Qdrant search operation",
        json_schema_extra={"env": "QDRANT_COST_PER_SEARCH"},
    )

    # Redis Cloud Configuration
    redis_io_url_string: Optional[str] = Field(
        default=None,
        description="Redis Cloud connection URL (redis://user:pass@host:port). Used for response caching and dashboard cache offloading.",
        json_schema_extra={"env": "REDIS_IO_URL_STRING"},
    )

    # FastMCP session state store — backs ctx.set_state and the per-principal
    # user buckets (auth/user_state.py). "auto" picks redis when
    # REDIS_IO_URL_STRING is set, otherwise a file-tree store on disk.
    fastmcp_state_store: Literal["auto", "redis", "disk", "memory"] = Field(
        default="auto",
        description="Backend for FastMCP session state: auto | redis | disk | memory. auto = redis when REDIS_IO_URL_STRING is set, else disk.",
        json_schema_extra={"env": "FASTMCP_STATE_STORE"},
    )
    fastmcp_state_dir: str = Field(
        default="",
        description="Directory for the disk state store. If empty, uses credentials_dir/fastmcp-state",
        json_schema_extra={"env": "FASTMCP_STATE_DIR"},
    )

    # Sampling Cache Configuration
    sampling_cache_enabled: bool = Field(
        default=False,
        description="Enable Qdrant semantic response cache for sampling calls",
        json_schema_extra={"env": "SAMPLING_CACHE_ENABLED"},
    )
    sampling_cache_collection: str = Field(
        default="mcp_sampling_cache",
        description="Qdrant collection for semantic sampling cache",
        json_schema_extra={"env": "SAMPLING_CACHE_COLLECTION"},
    )
    sampling_cache_similarity_threshold: float = Field(
        default=0.85,
        description="Similarity threshold for cache hits (0.0-1.0). Higher = stricter matching.",
        json_schema_extra={"env": "SAMPLING_CACHE_SIMILARITY_THRESHOLD"},
    )
    sampling_cache_fastembed_model: str = Field(
        default="sentence-transformers/all-MiniLM-L6-v2",
        description="FastEmbed model for semantic cache embeddings",
        json_schema_extra={"env": "SAMPLING_CACHE_FASTEMBED_MODEL"},
    )

    # Prompt Cache Keepalive Configuration
    cache_keepalive_enabled: bool = Field(
        default=False,
        description="Enable periodic keepalive to keep Anthropic prompt cache warm",
        json_schema_extra={"env": "CACHE_KEEPALIVE_ENABLED"},
    )
    cache_keepalive_interval_seconds: int = Field(
        default=2700,
        description="Seconds between keepalive calls per module (45 min default; cache may go cold between calls)",
        json_schema_extra={"env": "CACHE_KEEPALIVE_INTERVAL_SECONDS"},
    )
    cache_keepalive_jitter_seconds: int = Field(
        default=300,
        description="Jitter range (+/-) around keepalive interval (default 300 = 40-50 min range)",
        json_schema_extra={"env": "CACHE_KEEPALIVE_JITTER_SECONDS"},
    )
    cache_keepalive_modules: str = Field(
        default="gchat,email,qdrant,execute",
        description="Comma-separated module names to keep warm",
        json_schema_extra={"env": "CACHE_KEEPALIVE_MODULES"},
    )
    cache_keepalive_mode: str = Field(
        default="explore",
        description="'ping' (minimal output) or 'explore' (generate DSL variations)",
        json_schema_extra={"env": "CACHE_KEEPALIVE_MODE"},
    )
    cache_keepalive_max_tokens: int = Field(
        default=100,
        description="Max output tokens for keepalive calls",
        json_schema_extra={"env": "CACHE_KEEPALIVE_MAX_TOKENS"},
    )
    cache_keepalive_index_results: bool = Field(
        default=True,
        description="Index exploration results into Qdrant",
        json_schema_extra={"env": "CACHE_KEEPALIVE_INDEX_RESULTS"},
    )

    # Sampling Cost Persistence
    sampling_cost_persistence_file: str = Field(
        default="data/sampling_costs.json",
        description="JSON file for persistent sampling cost tracking (empty to disable)",
        json_schema_extra={"env": "SAMPLING_COST_PERSISTENCE_FILE"},
    )

    # Sampling Monthly Budget
    sampling_monthly_budget_usd: float = Field(
        default=0.0,
        description="Monthly sampling budget in USD. 0 = unlimited. When exceeded, sampling calls are skipped.",
        json_schema_extra={"env": "SAMPLING_MONTHLY_BUDGET_USD"},
    )

    # Reactive Cache Keepalive
    cache_keepalive_reactive: bool = Field(
        default=True,
        description="Reactive mode: only keep cache warm after real sampling activity (ignores continuous loop)",
        json_schema_extra={"env": "CACHE_KEEPALIVE_REACTIVE"},
    )
    cache_keepalive_idle_timeout_seconds: int = Field(
        default=3600,
        description="Stop keepalive after this many seconds of no real sampling activity (default 1 hour)",
        json_schema_extra={"env": "CACHE_KEEPALIVE_IDLE_TIMEOUT_SECONDS"},
    )

    # Argument Recovery
    sampling_argument_recovery_enabled: bool = Field(
        default=True,
        description="Enable LLM-assisted argument recovery on Pydantic ValidationError",
        json_schema_extra={"env": "SAMPLING_ARGUMENT_RECOVERY_ENABLED"},
    )

    # Langfuse Observability Configuration
    langfuse_public_key: str = Field(
        default="",
        description="Langfuse public key for LLM observability",
        json_schema_extra={"env": "LANGFUSE_PUBLIC_KEY"},
    )
    langfuse_secret_key: str = Field(
        default="",
        description="Langfuse secret key for LLM observability",
        json_schema_extra={"env": "LANGFUSE_SECRET_KEY"},
    )
    langfuse_host: str = Field(
        default="https://us.cloud.langfuse.com",
        description="Langfuse host URL",
        validation_alias=AliasChoices("LANGFUSE_HOST", "LANGFUSE_BASE_URL"),
        json_schema_extra={"env": "LANGFUSE_HOST"},
    )

    @property
    def langfuse_enabled(self) -> bool:
        """Check if Langfuse credentials are configured."""
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    # FastMCP 2.12.0 GoogleProvider Configuration
    fastmcp_server_auth: str = ""
    fastmcp_server_auth_google_client_id: str = ""
    fastmcp_server_auth_google_client_secret: str = ""
    fastmcp_server_auth_google_base_url: str = ""

    # GitHub OAuth Configuration (for alpha access via repo star gating)
    github_oauth_client_id: str = ""
    github_oauth_client_secret: str = ""
    github_oauth_required_scopes: str = "user:email"  # Comma-separated GitHub scopes
    github_oauth_gating_repo: str = (
        ""  # owner/repo to check for star (e.g. "myorg/myrepo")
    )

    # Alpha Access Control
    alpha_mode: bool = False  # Enable alpha access gating
    alpha_google_email_allowlist: str = (
        ""  # Comma-separated emails allowed via Google OAuth
    )
    alpha_github_require_star: bool = (
        True  # Require GitHub users to star the gating repo
    )

    # Legacy OAuth scopes - maintained for backward compatibility
    # These are now managed through the centralized scope registry
    # Least-privilege set, kept in sync with the registry's
    # oauth_comprehensive group: full scopes only — no redundant readonly/
    # send/compose/labels variants (the full scope covers them at the API
    # level, and Google's OAuth verification flags redundant pairs).
    _fallback_drive_scopes: list[str] = [
        # Base OAuth scopes for user identification
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/userinfo.profile",
        "openid",
        # Google Drive
        "https://www.googleapis.com/auth/drive",
        # Google Docs
        "https://www.googleapis.com/auth/documents",
        # Gmail (modify covers read/send/compose/labels)
        "https://www.googleapis.com/auth/gmail.modify",
        # Gmail Settings scopes (CRITICAL for filters/forwarding)
        "https://www.googleapis.com/auth/gmail.settings.basic",
        "https://www.googleapis.com/auth/gmail.settings.sharing",
        # Google Chat
        "https://www.googleapis.com/auth/chat.messages",
        "https://www.googleapis.com/auth/chat.spaces",
        "https://www.googleapis.com/auth/chat.memberships",
        # Google Sheets
        "https://www.googleapis.com/auth/spreadsheets",
        # Google Forms (no full scope covers responses — responses.readonly stays)
        "https://www.googleapis.com/auth/forms.body",
        "https://www.googleapis.com/auth/forms.responses.readonly",
        # Google Slides
        "https://www.googleapis.com/auth/presentations",
        # Calendar
        "https://www.googleapis.com/auth/calendar",
        # People/Contacts (no full scope covers directory — directory.readonly stays)
        "https://www.googleapis.com/auth/contacts",
        "https://www.googleapis.com/auth/directory.readonly",
        # Google Photos Library API scopes intentionally excluded:
        # Google rejects authorization requests that combine photoslibrary
        # scopes with Drive scopes (400 invalid_request), and the broad
        # photoslibrary / photoslibrary.readonly / photoslibrary.sharing
        # scopes were retired after March 31, 2025. Photos must be
        # authorized via its own OAuth flow (selected_services=["photos"]).
    ]

    @property
    def drive_scopes(self) -> list[str]:
        """
        Get OAuth scopes for Google services.

        This property uses the centralized scope registry as the single source of truth,
        ensuring consistency across the application and avoiding problematic scopes.

        Returns:
            List of OAuth scope URLs from oauth_comprehensive group
        """
        try:
            # Use the scope registry directly as single source of truth
            from auth.scope_registry import ScopeRegistry

            scopes = ScopeRegistry.resolve_scope_group("oauth_comprehensive")
            logging.debug(
                f"SCOPE_DEBUG: Retrieved {len(scopes)} scopes from oauth_comprehensive group"
            )

            # Verify no problematic scopes are included. Any photoslibrary
            # scope is problematic here: this combined bundle includes Drive
            # scopes, and Google rejects requests mixing Photos and Drive
            # scopes (400 invalid_request).
            problematic_patterns = [
                "photoslibrary",
                "cloud-platform",
                "cloudfunctions",
                "pubsub",
                "iam",
            ]
            problematic_scopes = [
                scope
                for scope in scopes
                if any(bad in scope for bad in problematic_patterns)
                or scope in ScopeRegistry.RETIRED_SCOPES
            ]

            if problematic_scopes:
                logging.error(
                    f"SCOPE_DEBUG: Found {len(problematic_scopes)} problematic scopes in oauth_comprehensive"
                )
                for scope in problematic_scopes:
                    logging.error(f"SCOPE_DEBUG: Problematic scope: {scope}")
            else:
                logging.debug(
                    "SCOPE_DEBUG: No problematic scopes found - using clean oauth_comprehensive group"
                )

            # Check if Gmail settings scopes are included
            gmail_settings_basic = (
                "https://www.googleapis.com/auth/gmail.settings.basic"
            )
            gmail_settings_sharing = (
                "https://www.googleapis.com/auth/gmail.settings.sharing"
            )
            has_settings_basic = gmail_settings_basic in scopes
            has_settings_sharing = gmail_settings_sharing in scopes
            logging.debug(
                f"SCOPE_DEBUG: Gmail settings.basic included: {has_settings_basic}"
            )
            logging.debug(
                f"SCOPE_DEBUG: Gmail settings.sharing included: {has_settings_sharing}"
            )

            return scopes

        except Exception as e:
            logging.error(
                f"SCOPE_DEBUG: Error getting scopes from registry, using minimal fallback: {e}"
            )
            # Use a minimal fallback that excludes problematic scopes
            minimal_scopes = [
                "https://www.googleapis.com/auth/userinfo.email",
                "https://www.googleapis.com/auth/userinfo.profile",
                "openid",
                "https://www.googleapis.com/auth/drive",
                "https://www.googleapis.com/auth/gmail.readonly",
                "https://www.googleapis.com/auth/gmail.send",
                "https://www.googleapis.com/auth/calendar",
                "https://www.googleapis.com/auth/documents",
                "https://www.googleapis.com/auth/spreadsheets",
                "https://www.googleapis.com/auth/presentations",
            ]
            logging.warning(
                f"SCOPE_DEBUG: Using minimal fallback with {len(minimal_scopes)} scopes"
            )
            return minimal_scopes
            return self._fallback_drive_scopes

    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).parent.parent / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # Ignore extra fields like TEST_EMAIL_ADDRESS
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        # DEBUG: Log environment variable loading
        import os

        env_qdrant_url = os.getenv("QDRANT_URL")
        env_qdrant_key = os.getenv("QDRANT_KEY")
        logging.debug(
            f"🔧 SETTINGS DEBUG - Environment variables: QDRANT_URL='{env_qdrant_url}', QDRANT_KEY={'***' if env_qdrant_key else 'None'}"
        )
        logging.debug(
            f"🔧 SETTINGS DEBUG - Settings fields: qdrant_url='{self.qdrant_url}', qdrant_key={'***' if self.qdrant_key and self.qdrant_key != 'NONE' else 'None'}"
        )

        # DEBUG: Log FastMCP GoogleProvider environment variable loading
        env_fastmcp_auth = os.getenv("FASTMCP_SERVER_AUTH")
        env_fastmcp_client_id = os.getenv("FASTMCP_SERVER_AUTH_GOOGLE_CLIENT_ID")
        env_fastmcp_client_secret = os.getenv(
            "FASTMCP_SERVER_AUTH_GOOGLE_CLIENT_SECRET"
        )
        env_fastmcp_base_url = os.getenv("FASTMCP_SERVER_AUTH_GOOGLE_BASE_URL")
        logging.debug("🔧 FASTMCP DEBUG - Environment variables:")
        logging.debug(f"🔧   FASTMCP_SERVER_AUTH='{env_fastmcp_auth}'")
        logging.debug(
            f"🔧   FASTMCP_SERVER_AUTH_GOOGLE_CLIENT_ID={'***' if env_fastmcp_client_id else 'None'}"
        )
        logging.debug(
            f"🔧   FASTMCP_SERVER_AUTH_GOOGLE_CLIENT_SECRET={'***' if env_fastmcp_client_secret else 'None'}"
        )
        logging.debug(
            f"🔧   FASTMCP_SERVER_AUTH_GOOGLE_BASE_URL='{env_fastmcp_base_url}'"
        )
        logging.debug("🔧 FASTMCP DEBUG - Settings fields:")
        logging.debug(f"🔧   fastmcp_server_auth='{self.fastmcp_server_auth}'")
        logging.debug(
            f"🔧   fastmcp_server_auth_google_client_id={'***' if self.fastmcp_server_auth_google_client_id else 'None'}"
        )
        logging.debug(
            f"🔧   fastmcp_server_auth_google_client_secret={'***' if self.fastmcp_server_auth_google_client_secret else 'None'}"
        )
        logging.debug(
            f"🔧   fastmcp_server_auth_google_base_url='{self.fastmcp_server_auth_google_base_url}'"
        )

        # Cloud-aware configuration
        if self.is_cloud_deployment:
            # Use cloud-optimized settings
            self.credentials_dir = os.getenv("CREDENTIALS_DIR", "/tmp/credentials")
            if (
                not self.credential_storage_mode
                or self.credential_storage_mode == "FILE_ENCRYPTED"
            ):
                self.credential_storage_mode = os.getenv(
                    "CREDENTIAL_STORAGE_MODE", "MEMORY_WITH_BACKUP"
                )
            logging.debug(
                f"☁️ Cloud deployment detected - using credentials_dir='{self.credentials_dir}', storage_mode='{self.credential_storage_mode}'"
            )
        else:
            # Use environment variable override if provided, otherwise keep current value
            self.credentials_dir = os.getenv("CREDENTIALS_DIR", self.credentials_dir)
            self.credential_storage_mode = os.getenv(
                "CREDENTIAL_STORAGE_MODE", self.credential_storage_mode
            )

        # Ensure credentials directory exists
        Path(self.credentials_dir).mkdir(parents=True, exist_ok=True)

        # Parse Qdrant URL to get host and port
        parsed_url = urlparse(self.qdrant_url)
        self.qdrant_host = parsed_url.hostname or "localhost"
        self.qdrant_port = parsed_url.port or 6333
        # If QDRANT_KEY is "NONE" or empty, treat as no authentication
        self.qdrant_api_key = (
            None if self.qdrant_key in ["NONE", "", None] else self.qdrant_key
        )

        # DEBUG: Log final parsed values
        logging.debug(
            f"🔧 SETTINGS DEBUG - Parsed values: host='{self.qdrant_host}', port={self.qdrant_port}, api_key={'***' if self.qdrant_api_key else 'None'}"
        )

    @property
    def session_tool_state_path(self) -> Path:
        """Get the path for session tool state persistence file."""
        if self.session_tool_state_file:
            return Path(self.session_tool_state_file)
        return Path(self.credentials_dir) / "session_tool_states.json"

    @property
    def skills_directory_path(self) -> Path:
        """Get the path for skill documents directory."""
        if self.skills_directory:
            return Path(self.skills_directory).expanduser().resolve()
        return Path.home() / ".claude" / "skills"

    def get_minimal_startup_services(self) -> List[str]:
        """
        Parse and return the list of services enabled by default in minimal startup mode.

        Returns:
            List[str]: List of service names (e.g., ['drive', 'gmail']).
                       Returns empty list if not configured.
        """
        if (
            not self.minimal_startup_services
            or self.minimal_startup_services.strip() == ""
        ):
            return []

        # Parse comma-separated list, strip whitespace, filter empty strings
        services = [
            service.strip().lower()
            for service in self.minimal_startup_services.split(",")
            if service.strip()
        ]

        # Validate against ScopeRegistry services
        try:
            from auth.scope_registry import ScopeRegistry

            valid_services = ScopeRegistry.get_all_services()
            validated = [s for s in services if s in valid_services]

            invalid = [s for s in services if s not in valid_services]
            if invalid:
                logging.warning(
                    f"Invalid services in MINIMAL_STARTUP_SERVICES: {invalid}. "
                    f"Valid services: {valid_services}"
                )

            return validated
        except ImportError:
            # ScopeRegistry not available - return as-is
            return services

    def get_gmail_allow_list(self) -> List[str]:
        """
        Parse and return the Gmail allow list from the configuration.

        Returns:
            List[str]: List of email addresses in the allow list.
                       Returns empty list if not configured or empty.
        """
        if not self.gmail_allow_list or self.gmail_allow_list.strip() == "":
            return []

        # Parse comma-separated list, strip whitespace, filter empty strings
        emails = [
            email.strip().lower()
            for email in self.gmail_allow_list.split(",")
            if email.strip()
        ]

        # Log the parsed allow list for debugging (without exposing full emails)
        if emails:
            masked_emails = [
                f"{email[:3]}...{email[-10:]}" if len(email) > 13 else email
                for email in emails
            ]
            logging.debug(
                f"Gmail allow list contains {len(emails)} email(s): {masked_emails}"
            )

        return emails

    def is_oauth_configured(self) -> bool:
        """Check if OAuth credentials are properly configured."""
        # Check if JSON file is provided and exists
        if self.google_client_secrets_file:
            return Path(self.google_client_secrets_file).exists()

        # Fallback to individual credentials
        return bool(self.google_client_id and self.google_client_secret)

    def validate_oauth_config(self) -> None:
        """Validate that OAuth configuration is complete."""
        if not self.is_oauth_configured():
            if self.google_client_secrets_file:
                raise ValueError(
                    f"OAuth client secrets file not found: {self.google_client_secrets_file}. "
                    "Please check the path to your Google OAuth JSON file."
                )
            else:
                raise ValueError(
                    "OAuth configuration is incomplete. Please either:\n"
                    "1. Set GOOGLE_CLIENT_SECRETS_FILE environment variable to point to your OAuth JSON file, OR\n"
                    "2. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET environment variables"
                )

    def get_oauth_client_config(self) -> dict:
        """Get OAuth client configuration from JSON file or environment variables."""
        if self.google_client_secrets_file:
            secrets_path = Path(self.google_client_secrets_file)
            if not secrets_path.exists():
                # Log the full path for debugging
                logging.error(
                    f"OAuth client secrets file not found at: {secrets_path.absolute()}"
                )
                raise FileNotFoundError(
                    f"OAuth client secrets file not found: {self.google_client_secrets_file}"
                )

            import json

            try:
                with open(secrets_path, "r") as f:
                    config = json.load(f)
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON in OAuth client secrets file: {e}")
            except Exception as e:
                raise ValueError(f"Error reading OAuth client secrets file: {e}")

            # Extract from Google OAuth JSON format
            if "web" in config:
                web_config = config["web"]
                return {
                    "client_id": web_config.get("client_id"),
                    "client_secret": web_config.get("client_secret"),
                    "auth_uri": web_config.get(
                        "auth_uri", "https://accounts.google.com/o/oauth2/auth"
                    ),
                    "token_uri": web_config.get(
                        "token_uri", "https://oauth2.googleapis.com/token"
                    ),
                    "redirect_uris": web_config.get(
                        "redirect_uris", [self.dynamic_oauth_redirect_uri]
                    ),
                }
            elif "installed" in config:
                installed_config = config["installed"]
                return {
                    "client_id": installed_config.get("client_id"),
                    "client_secret": installed_config.get("client_secret"),
                    "auth_uri": installed_config.get(
                        "auth_uri", "https://accounts.google.com/o/oauth2/auth"
                    ),
                    "token_uri": installed_config.get(
                        "token_uri", "https://oauth2.googleapis.com/token"
                    ),
                    "redirect_uris": installed_config.get(
                        "redirect_uris", [self.dynamic_oauth_redirect_uri]
                    ),
                }
            else:
                raise ValueError(
                    "OAuth client secrets JSON must contain either 'web' or 'installed' configuration"
                )

        # Fallback to environment variables
        if not self.google_client_id or not self.google_client_secret:
            raise ValueError(
                "OAuth configuration incomplete: Please set either GOOGLE_CLIENT_SECRETS_FILE or both GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET"
            )

        return {
            "client_id": self.google_client_id,
            "client_secret": self.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [self.dynamic_oauth_redirect_uri],
        }

    def get_credentials_path(self, user_email: str) -> Path:
        """Get the path to store credentials for a specific user."""
        creds_dir = Path(self.credentials_dir)
        creds_dir.mkdir(exist_ok=True)
        return creds_dir / f"{user_email}_credentials.json"

    @property
    def protocol(self) -> str:
        """Get the protocol (http or https) based on SSL configuration."""
        return "https" if self.enable_https else "http"

    @property
    def feedback_base_url(self) -> str:
        """Get the base URL for feedback webhook callbacks.

        Uses FEEDBACK_BASE_URL env var if set, otherwise falls back to base_url.
        Useful when BASE_URL points to a proxy that doesn't forward /card-feedback.
        """
        explicit = os.getenv("FEEDBACK_BASE_URL")
        if explicit:
            return explicit
        return self.base_url

    @property
    def payment_base_url(self) -> str:
        """Get the base URL for payment flow pages (/pay, /api/payment-complete).

        Uses PAYMENT_BASE_URL env var if set, otherwise falls back to base_url.
        Same pattern as feedback_base_url.
        """
        explicit = os.getenv("PAYMENT_BASE_URL")
        if explicit:
            return explicit
        return self.base_url

    @property
    def base_url(self) -> str:
        """Get the base URL for the server."""
        # For OAuth flows, always use localhost if OAUTH_REDIRECT_URI points to localhost
        # This is needed because FastMCP Cloud only hosts the MCP endpoint, not OAuth endpoints
        env_oauth_uri = os.getenv("OAUTH_REDIRECT_URI", self.oauth_redirect_uri)
        if env_oauth_uri and "localhost" in env_oauth_uri:
            # In cloud deployment, use HTTPS for client-facing URLs even if enable_https=false
            # (CloudFlare handles HTTPS, but clients need HTTPS URLs)
            protocol = "https" if self.is_cloud_deployment else self.protocol
            # Extract port from OAuth redirect URI for consistency
            if ":8002" in env_oauth_uri:
                return f"{protocol}://localhost:8002"
            elif ":8000" in env_oauth_uri:
                return f"{protocol}://localhost:8000"
            else:
                return f"{protocol}://localhost:{self.server_port}"

        # Check if we have an explicit BASE_URL environment variable for cloud MCP endpoint
        explicit_base_url = os.getenv("BASE_URL")
        if explicit_base_url:
            return explicit_base_url

        # In cloud deployment, use HTTPS for client-facing URLs even if enable_https=false
        protocol = "https" if self.is_cloud_deployment else self.protocol
        return f"{protocol}://{self.server_host}:{self.server_port}"

    @property
    def dynamic_oauth_redirect_uri(self) -> str:
        """Get the OAuth redirect URI that dynamically switches between HTTP and HTTPS."""
        # Always use explicit OAUTH_REDIRECT_URI if it's been set via environment variable
        env_oauth_uri = os.getenv("OAUTH_REDIRECT_URI")
        if env_oauth_uri:
            # CRITICAL FIX: Automatically adjust protocol to match server configuration
            if self.enable_https and env_oauth_uri.startswith("http://localhost"):
                # Convert HTTP to HTTPS for localhost when HTTPS is enabled
                https_uri = env_oauth_uri.replace(
                    "http://localhost", "https://localhost"
                )
                logging.debug(
                    f"🔧 PROTOCOL FIX: Converted OAuth redirect URI from HTTP to HTTPS: {env_oauth_uri} → {https_uri}"
                )
                return https_uri
            elif not self.enable_https and env_oauth_uri.startswith(
                "https://localhost"
            ):
                # Convert HTTPS to HTTP for localhost when HTTPS is disabled
                http_uri = env_oauth_uri.replace(
                    "https://localhost", "http://localhost"
                )
                logging.debug(
                    f"🔧 PROTOCOL FIX: Converted OAuth redirect URI from HTTPS to HTTP: {env_oauth_uri} → {http_uri}"
                )
                return http_uri
            else:
                # Use as-is for non-localhost or already correct protocol
                return env_oauth_uri
        # Otherwise, use the configured value or construct from base_url
        if self.oauth_redirect_uri:
            return self.oauth_redirect_uri
        return f"{self.base_url}/oauth2callback"

    def get_uvicorn_ssl_config(self) -> Optional[dict]:
        """Get uvicorn SSL configuration for FastMCP if HTTPS is enabled."""
        if self.is_cloud_deployment:
            # FastMCP Cloud handles SSL automatically
            logging.debug("☁️ Cloud deployment detected - SSL handled by FastMCP Cloud")
            return None

        if not self.enable_https:
            return None

        # Return uvicorn-compatible SSL configuration for local deployment
        uvicorn_config = {
            "ssl_keyfile": self.ssl_key_file,
            "ssl_certfile": self.ssl_cert_file,
        }

        if self.ssl_ca_file:
            uvicorn_config["ssl_ca_certs"] = self.ssl_ca_file

        return uvicorn_config

    def validate_ssl_config(self) -> None:
        """Validate that SSL certificate files exist if HTTPS is enabled."""
        if not self.enable_https:
            return

        cert_path = Path(self.ssl_cert_file)
        key_path = Path(self.ssl_key_file)

        if not cert_path.exists():
            raise ValueError(f"SSL certificate file not found: {self.ssl_cert_file}")

        if not key_path.exists():
            raise ValueError(f"SSL private key file not found: {self.ssl_key_file}")

        if self.ssl_ca_file:
            ca_path = Path(self.ssl_ca_file)
            if not ca_path.exists():
                raise ValueError(f"SSL CA file not found: {self.ssl_ca_file}")


# Global settings instance
settings = Settings()
