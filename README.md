<p align="center">
  <img src="https://raw.githubusercontent.com/dipseth/google_workspace_fastmcp2/main/documentation/branding/logo-512.png" alt="GoogleUnlimited — river waves under an MCP connector node" width="140"/>
</p>

# 🚀 GoogleUnlimited Google Workspace Platform

[![docs](https://img.shields.io/badge/docs-documentation-blue)](https://github.com/dipseth/google_workspace_fastmcp2/tree/main/documentation)
[![pypi](https://img.shields.io/pypi/v/google-workspace-unlimited?color=blue)](https://pypi.org/project/google-workspace-unlimited/)
[![license](https://img.shields.io/badge/license-Apache--2.0-blue)](https://github.com/dipseth/google_workspace_fastmcp2/blob/main/LICENSE)
[![privacy](https://img.shields.io/badge/privacy-policy-teal)](PRIVACY.md)
[![terms](https://img.shields.io/badge/terms-of%20service-teal)](TERMS.md)

[![google_workspace_fastmcp2 MCP server](https://glama.ai/mcp/servers/dipseth/google_workspace_fastmcp2/badges/card.svg)](https://glama.ai/mcp/servers/dipseth/google_workspace_fastmcp2)

**GoogleUnlimited** is a comprehensive MCP framework that provides seamless Google Workspace integration through an advanced middleware architecture. It enables AI assistants and MCP clients to interact with Gmail, Google Drive, Docs, Sheets, Slides, Calendar, Forms, Chat, Photos, and Contacts (People API) services using a unified, secure API.

**What sets it apart:**

- ⚡ **Code Mode by default** — instead of flooding your client with 90+ tool schemas, the server exposes 7 lightweight meta-tools; the AI discovers tools on demand and chains real API calls inside a single sandboxed `execute` block
- 🚀 **Zero-config startup** — the server runs immediately with no `.env` file; OAuth happens lazily on first use
- 🔧 **Per-session tool control** — URL-based service filtering and session-scoped enable/disable, so each connected client sees exactly the tools it needs
- 🎨 **Template & card DSL system** — Jinja2 macros and a compact card notation turn raw API data into rich emails, dashboards, and Google Chat cards
- 🧠 **Semantic memory** — every tool response is embedded into Qdrant, searchable later with natural language

## 📋 Table of Contents

- [Quick Installation Instructions](#-quick-installation-instructions)
- [Code Mode (Default)](#-code-mode-default)
- [Service Capabilities](#-service-capabilities)
- [Middleware Architecture](#-middleware-architecture)
- [Tool Management Dashboard](#️-tool-management-dashboard)
- [Gmail Draft Preview Card](#-gmail-draft-preview-card)
- [Template System](#-template-system)
- [Resource Discovery](#-resource-discovery)
- [Testing Framework](#-testing-framework)
- [Security & Authentication](#-security--authentication)

## ⚡ Quick Installation Instructions

### What is GoogleUnlimited?

GoogleUnlimited provides AI assistants with access to Google Workspace services through the Model Context Protocol (MCP). It supports **92+ tools** across **9 Google services**, enabling seamless integration between AI workflows and Google Workspace applications with revolutionary performance improvements.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dipseth/google_workspace_fastmcp2/main/documentation/branding/architecture-dark.svg">
  <img alt="Architecture: an AI assistant speaks MCP to the GoogleUnlimited server (sandboxed execute, OAuth 2.1 + PKCE, unified middleware, template DSL, semantic memory), which fans out to nine Google Workspace services" src="https://raw.githubusercontent.com/dipseth/google_workspace_fastmcp2/main/documentation/branding/architecture-light.svg">
</picture>

### 🛠️ Installation Methods

#### Method 1: Quick Install via uvx (Recommended)

The fastest way to get started - install directly from PyPI:

```json
{
  "mcpServers": {
    "google-workspace-unlimited": {
      "command": "uvx",
      "args": ["google-workspace-unlimited"],
      "disabled": false,
      "timeout": 300
    }
  }
}
```

> ⚡ **That's it!** The server runs in stdio mode by default, perfect for MCP clients like Claude Desktop, Cursor, Roo, etc. [Code Mode](#-code-mode-default) is on out of the box, so your client sees 7 lean meta-tools instead of 90+ schemas.

**Optional extras.** The base install covers every Google Workspace tool. Heavier features are opt-in, and the server logs a hint and carries on without them:

| Extra | Adds | Without it |
|---|---|---|
| `ml` | PyTorch: learned card/email slot scoring | Rule-based slot routing |
| `sampling` | LiteLLM: Venice / OpenAI-compatible sampling, cache keepalive | Native Anthropic sampling only (`ANTHROPIC_API_KEY`) |
| `payment` | x402 USDC tool gating | `PAYMENT_ENABLED=true` refuses to start |
| `observability` | Langfuse tracing | No tracing |
| `all` | Everything above | — |

Use e.g. `"args": ["google-workspace-unlimited[all]"]` to install them.

#### Method 1b: Claude Code Plugin (server + skills)

Claude Code users can install the server **and** the skills that teach Claude its card/email DSL, code mode, and Qdrant search in two commands:

```
/plugin marketplace add dipseth/google_workspace_fastmcp2
/plugin install google-workspace-unlimited@riversunlimited
```

See [plugins/google-workspace-unlimited](plugins/google-workspace-unlimited/README.md) for details.

#### Method 2: Clone and Development Setup

For development or customization:

1. **Clone and setup:**
   ```bash
   git clone https://github.com/dipseth/google_workspace_fastmcp2.git
   cd google_workspace_fastmcp2
   uv sync --all-extras
   ```

2. **Start the server:**
   ```bash
   uv run python server.py
   ```

   > The server starts immediately with **zero configuration required**. OAuth credentials are not needed at startup — authentication is handled lazily when you first interact with a Google service.

3. **Authenticate when ready:**

   When you call any Google Workspace tool, the server will prompt you to authenticate via the `start_google_auth` tool. This opens a browser-based OAuth flow. Once completed, credentials are stored locally and reused across sessions.

   To pre-configure OAuth credentials (optional), create a `.env` file:
   ```bash
   cp .env.example .env
   ```

   Then add your Google Cloud Console credentials:
   ```bash
   # Option A: Client ID + Secret
   GOOGLE_CLIENT_ID=your-client-id.apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=your-client-secret

   # Option B: Downloaded JSON credentials file
   GOOGLE_CLIENT_SECRETS_FILE=credentials.json
   ```

   > See the [Google Cloud Console setup steps](documentation/config/CONFIGURATION_GUIDE.md) for creating OAuth credentials and enabling APIs.

> 📚 **Configuration Resources:**
> - 🔧 **[Complete Configuration Guide](documentation/config/CONFIGURATION_GUIDE.md)** - Comprehensive environment variables and settings reference
> - 🤖 **[Claude.ai Integration Guide](documentation/config/claude_ai_integration_guide.md)** - Setup for Claude.ai remote MCP server usage
> - 🔒 **[HTTPS Setup Guide](documentation/config/https_setup_guide.md)** - SSL certificate configuration for secure connections
> - ⚙️ **[MCP JSON Configuration Guide](documentation/config/mcp_config_fastmcp.md)** - Standard MCP configuration for any compatible client

### 📋 Environment Variables Reference

All environment variables are **optional** — the server starts with sensible defaults and no `.env` file required. OAuth credentials are only needed when initiating a new authentication flow via `start_google_auth`.

**Google OAuth** (needed for first-time authentication):

| Variable | Default | Description |
|----------|---------|-------------|
| `GOOGLE_CLIENT_ID` | _(empty)_ | OAuth 2.0 client ID from Google Cloud Console |
| `GOOGLE_CLIENT_SECRET` | _(empty)_ | OAuth 2.0 client secret |
| `GOOGLE_CLIENT_SECRETS_FILE` | _(empty)_ | Alternative: path to downloaded OAuth JSON file |
| `OAUTH_REDIRECT_URI` | `http://localhost:8002/oauth2callback` | Must match Google Console redirect URI |

> Provide **either** `GOOGLE_CLIENT_ID` + `GOOGLE_CLIENT_SECRET` **or** `GOOGLE_CLIENT_SECRETS_FILE` before your first OAuth flow. Once authenticated, credentials are stored locally and these variables are no longer needed.

**Server:**

| Variable | Default | Description |
|----------|---------|-------------|
| `SERVER_HOST` | `localhost` | Server bind address |
| `SERVER_PORT` | `8002` | Server port |
| `ENABLE_HTTPS` | `false` | Enable HTTPS/SSL |
| `SSL_CERT_FILE` | - | Path to SSL certificate (required if HTTPS enabled) |
| `SSL_KEY_FILE` | - | Path to SSL private key (required if HTTPS enabled) |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

**Security & Sessions:**

| Variable | Default | Description |
|----------|---------|-------------|
| `CREDENTIAL_STORAGE_MODE` | `FILE_ENCRYPTED` | `FILE_ENCRYPTED`, `FILE_PLAINTEXT`, `MEMORY_ONLY` |
| `CREDENTIALS_DIR` | `./credentials` | Directory for stored credentials |
| `MCP_API_KEY` | _(empty)_ | Server API key — also used for crypto-bound credential encryption (HKDF-SHA256) and per-user key generation |
| `SESSION_TIMEOUT_MINUTES` | `60` | Session idle timeout |
| `GMAIL_ALLOW_LIST` | _(empty)_ | Comma-separated trusted email addresses |

**Tool Management:**

| Variable | Default | Description |
|----------|---------|-------------|
| `MINIMAL_TOOLS_STARTUP` | `true` | Start with only 5 protected tools enabled |
| `MINIMAL_STARTUP_SERVICES` | _(empty)_ | Comma-separated services to enable at startup (e.g., `drive,gmail`) |
| `ENABLE_CODE_MODE` | `true` | Code Mode (default) — replaces the full tool catalog with 7 meta-tools + sandboxed `execute`; set `false` for the classic catalog |
| `ENABLE_SKILLS_PROVIDER` | `false` | Generate skill documents and serve them over MCP |
| `SKILLS_DIRECTORY` | `~/.claude/skills` | Directory for generated skill documents |
| `RESPONSE_LIMIT_MAX_SIZE` | `500000` | Max tool response size in bytes (0 = disabled) |
| `RESPONSE_LIMIT_TOOLS` | _(empty)_ | Comma-separated tool names to limit (empty = all) |

**Events (experimental):**

| Variable | Default | Description |
|----------|---------|-------------|
| `ENABLE_EVENTS` | `false` | Serve Gmail, Drive, Calendar and Forms changes as [MCP events](#-events-experimental) clients can subscribe to |
| `EVENTS_POLL_INTERVAL_SECONDS` | `30` | How long clients wait between polls, and how often an open push stream or webhook subscription reads Google |
| `EVENTS_WEBHOOKS_ENABLED` | `false` | Let a client subscribe with an `https` URL the server POSTs signed events to (only on a server running with its OAuth provider) |
| `EVENTS_WEBHOOKS_ALLOW_PRIVATE` | `false` | Allow webhook URLs on private and loopback addresses (local development only) |
| `EVENTS_WEBHOOKS_CA_FILE` | _(empty)_ | Extra CA certificate to trust when POSTing webhooks, e.g. the mkcert root for a local receiver |

**Gmail Draft Preview Card:**

| Variable | Default | Description |
|----------|---------|-------------|
| `DRAFT_PREVIEW_UI_GATING` | `true` | Send a compact text summary instead of the card to clients showing no sign of MCP UI support |
| `DRAFT_PREVIEW_UI_CLIENTS` | `claude-ai,claudeai,claude-desktop` | `clientInfo.name` fragments treated as UI-capable even without the extension |
| `DRAFT_PREVIEW_INLINE_IMAGES` | `true` | Fetch remote email images and inline them as `data:` URIs so they render in the preview |

**Qdrant Vector Database:**

| Variable | Default | Description |
|----------|---------|-------------|
| `QDRANT_URL` | `http://localhost:6333` | Qdrant vector database URL |
| `QDRANT_KEY` | `NONE` | Qdrant API key (use `NONE` for no auth) |
| `QDRANT_AUTO_LAUNCH` | `true` | Auto-launch Qdrant via Docker if not reachable |
| `QDRANT_DOCKER_IMAGE` | `qdrant/qdrant:latest` | Docker image for auto-launch |
| `QDRANT_DOCKER_CONTAINER_NAME` | `mcp-qdrant` | Container name for auto-launched Qdrant |

**Other:**

| Variable | Default | Description |
|----------|---------|-------------|
| `MCP_CHAT_WEBHOOK` | _(empty)_ | Default webhook URL for Google Chat card tools |
| `FASTMCP_CLOUD` | `false` | Enable cloud deployment mode (auto-switches to `MEMORY_WITH_BACKUP` storage) |

## 🔗 Client Connections

GoogleUnlimited supports multiple connection methods. Here are the two most popular ways to get started:

### 🎯 Quick Setup Options

**Option 1: Cursor IDE** (STDIO - Community Verified ✅):
```json
{
  "mcpServers": {
    "google-workspace": {
      "command": "uv",
      "args": [
        "--directory", "/path/to/google_workspace_fastmcp2",
        "run", "python", "server.py"
      ],
      "env": {
        "GOOGLE_CLIENT_SECRETS_FILE": "/path/to/client_secrets.json",
        "MCP_TRANSPORT": "stdio"
      }
    }
  }
}
```

**Option 2: HTTP Streamable** (VS Code Roo, Claude Code, Claude Desktop, etc.):
```bash
# Start server in HTTP mode
uv run python server.py --transport http --port 8002
```

Basic single-connection config:
```json
{
  "google-workspace": {
    "type": "streamable-http",
    "url": "https://localhost:8002/mcp",
    "disabled": false
  }
}
```

**Multi-connection setup** — connect the same client (or multiple clients) to the same server with different tool sets using [URL query parameters](#-url-based-service-filtering-http-transport):

```json
{
  "google-email": {
    "type": "streamable-http",
    "url": "https://localhost:8002/mcp?service=gmail"
  },
  "google-chat": {
    "type": "streamable-http",
    "url": "https://localhost:8002/mcp?service=chat"
  },
  "google-productivity": {
    "type": "streamable-http",
    "url": "https://localhost:8002/mcp?service=drive,docs,sheets,slides"
  }
}
```

Each connection gets its own **isolated session** with only the requested service tools enabled. You can also pin a session ID with `?uuid=` to resume the same session state across reconnects:

```json
{
  "google-workspace": {
    "type": "streamable-http",
    "url": "https://localhost:8002/mcp?uuid=my-workspace&service=gmail,drive,calendar"
  }
}
```

> See [URL-Based Service Filtering](#-url-based-service-filtering-http-transport) for the full list of query parameters.

### 🤖 Claude Code & Claude Desktop

**Claude Code (CLI)** — one command, using the published PyPI package:

```bash
# Local stdio (recommended): uvx fetches and runs the server on demand
claude mcp add google-workspace -- uvx google-workspace-unlimited

# Or connect to an already-running HTTP server
claude mcp add --transport http google-workspace https://localhost:8002/mcp
```

**Claude Desktop (local dev path)** — add to `claude_desktop_config.json` (Settings → Developer → Edit Config):

```json
{
  "mcpServers": {
    "google-workspace-unlimited": {
      "command": "uvx",
      "args": ["google-workspace-unlimited"]
    }
  }
}
```

**Claude Desktop (bridge to a server you already run)** — recommended when you keep a local HTTP server up for development. Every `command` entry starts its *own* copy of the server, and Cowork / Code sessions start a second one on top of that; when startup is slow (Qdrant hydration on a cold cache runs ~12s) the client gives up first and reports `Couldn't start this server … Request timed out`. Bridging to the already-warm server connects in about a second instead:

```json
{
  "mcpServers": {
    "google-workspace-local": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://localhost:8002/mcp"],
      "env": {
        "NODE_EXTRA_CA_CERTS": "/path/to/mkcert/rootCA.pem"
      }
    }
  }
}
```

`mcp-remote` registers itself through the server's OAuth 2.1 dynamic client registration, opens a browser once, and caches the token under `~/.mcp-auth` — no API key in the config file, and rotating `MCP_API_KEY` does not break it. `NODE_EXTRA_CA_CERTS` is only needed when the server uses a self-signed certificate (Node will not trust mkcert's CA otherwise); drop it if you terminate TLS with a public certificate.

**Claude.ai / Claude Desktop (hosted connector)** — run the server behind a public HTTPS endpoint (e.g. a Cloudflare or ngrok tunnel), then add it under **Settings → Connectors → Add custom connector** with your `https://your-domain/mcp` URL. The server's OAuth 2.1 + PKCE flow handles authentication, including the `https://claude.ai/api/mcp/auth_callback` redirect. See the [Claude.ai Integration Guide](documentation/config/claude_ai_integration_guide.md) for the full walkthrough.

### 📚 Complete Connection Guide

For detailed setup instructions, troubleshooting, and configurations for all supported clients including:
- Claude Code CLI (HTTP & STDIO)
- Claude Desktop
- VS Code / Roo / GitHub Copilot
- Claude.ai with Cloudflare Tunnel
- And more...

> 🔗 **[Complete Client Connection Guide](documentation/config/MCP_CLIENT_CONNECTIONS.md)** - Comprehensive setup instructions, troubleshooting, and advanced configurations for all supported AI clients and development environments

## ⚡ Code Mode (Default)

Code Mode is GoogleUnlimited's flagship feature — and it's **on by default**. Instead of loading 90+ tool schemas upfront (expensive on tokens), your MCP client sees just **7 meta-tools**. The AI discovers tools on demand, then chains any number of real API calls inside a single sandboxed Python `execute` block.

| Meta-Tool | Purpose |
|-----------|---------|
| `tags` | Browse tools by service category (Gmail, Drive, Calendar, etc.) |
| `search` | BM25-powered keyword search across tool names and descriptions |
| `get_schema` | Get full parameter schemas for selected tools |
| `semantic_search` | Natural-language search over previously stored tool responses (Qdrant-backed) |
| `fetch_document` | Retrieve a full stored response by point ID from search results |
| `tool_activity` | Summarize recent tool usage patterns and activity |
| `execute` | Run a sandboxed Python block that chains real tool calls via `await call_tool(name, params)` |

**Why it matters:**

- 💰 **Massive token savings** — 7 schemas instead of 90+, with full schemas fetched only for the tools actually used
- 🔗 **One round-trip instead of many** — search → filter → act happens inside a single `execute` block, not a chain of client round-trips
- 🧰 **Batteries-included sandbox** — 40+ built-in helpers (`now()`, `days_ago()`, `to_json()`, `re_find()`, `gather_tools()`, …) cover dates, JSON, URLs, regex, math, and batch calls without any imports

```python
# One execute block: find a Drive file, then email its link
files = await call_tool("search_drive_files", {"query": "Q4 report"})
link = files["files"][0]["webViewLink"]
result = await call_tool("send_gmail_message", {
    "to": "manager@company.com",
    "subject": "Q4 Report",
    "body": "Here's the Q4 report: " + link,
})
return result
```

**Prefer the classic catalog?** Opt out and every tool is exposed directly to the client:

```bash
ENABLE_CODE_MODE=false   # expose the full 90+ tool catalog instead
```

> Code Mode and the classic catalog are mutually exclusive — when Code Mode is active, direct tool calls are replaced by the search + `execute` pattern. Discovery tools always see the full catalog, regardless of session-level filtering.

## 🎯 Service Capabilities

GoogleUnlimited supports **10 Google Workspace services** with **90+ specialized tools**:

| Service | Icon | Tools | Key Features | Documentation |
|---------|------|-------|--------------|---------------|
| **Gmail** | 📧 | 14 | Send, reply, labels, filters, search, allowlist, interactive draft preview card | [`api-reference/gmail/`](documentation/api-reference/gmail/) |
| **Drive** | 📁 | 9 | Upload, download, sharing, Office docs, file management | [`api-reference/drive/`](documentation/api-reference/drive/) |
| **Docs** | 📄 | 4 | Create, edit, format, batch operations | [`api-reference/docs/`](documentation/api-reference/docs/) |
| **Sheets** | 📊 | 7 | Read, write, formulas, formatting | [`api-reference/sheets/`](documentation/api-reference/sheets/) |
| **Slides** | 🎯 | 5 | Presentations, templates, export | [`api-reference/slides/`](documentation/api-reference/slides/) |
| **Calendar** | 📅 | 9 | Events, scheduling, attendees, timezones | [`api-reference/calendar/`](documentation/api-reference/calendar/) |
| **Forms** | 📝 | 8 | Creation, responses, validation, publishing | [`api-reference/forms/`](documentation/api-reference/forms/) |
| **Chat** | 💬 | 24 | Messaging, cards, spaces, webhooks, unified cards | [`api-reference/chat/`](documentation/api-reference/chat/) |
| **Photos** | 📷 | 12 | Albums, upload, search, metadata, smart search | [`api-reference/photos/`](documentation/api-reference/photos/) |
| **People** | 👤 | 4 | Name→email search (contacts + org directory), contact labels | [`people/`](people/) |

> 📚 **API Documentation Resources:**
> - 🔗 **[Complete API Reference](documentation/api-reference/)** - Comprehensive documentation for all 92+ tools across 10 services
> - 📧 **[Gmail API Guide](documentation/api-reference/gmail/)** - Email management, labels, filters, and search operations
> - 📁 **[Drive API Guide](documentation/api-reference/drive/)** - File operations, sharing, and Office document handling
> - 📊 **[Sheets API Guide](documentation/api-reference/sheets/)** - Spreadsheet data manipulation and formatting
> - 📅 **[Calendar API Guide](documentation/api-reference/calendar/)** - Event scheduling and timezone management

## 🧠 Middleware Architecture

GoogleUnlimited uses a middleware architecture that provides seamless service integration, intelligent resource management, and powerful templating capabilities.

![Middleware Architecture](mermaid-images/middleware-architecture.png)

### 🔧 Core Middleware Components

- **🏷️ TagBasedResourceMiddleware**: Intelligent resource discovery using URI patterns (`service://gmail/messages`, `user://current/email`)
- **🧠 QdrantUnifiedMiddleware**: AI-powered semantic search across all tool responses with vector embeddings
- **🎨 TemplateMiddleware**: Advanced Jinja2 template system for beautiful, structured output formatting

### ✨ Architecture Benefits

- **🔄 Unified Resource Access**: URI-based access to service data without API calls
- **🧠 Semantic Intelligence**: Natural language search across all stored responses
- **🎨 Visual Excellence**: Consistent, beautiful output formatting for optimal AI consumption
- **💰 Token Efficiency**: Template macros reduce token usage by 60-80% through structured data rendering
- **⚡ Performance**: 30x faster than traditional approaches through intelligent caching

> 📚 **Middleware Documentation Resources:**
> - 📖 **[Middleware Architecture Guide](documentation/middleware/)** - Complete middleware system documentation and implementation details
> - 🏷️ **[TagBasedResourceMiddleware](documentation/middleware/)** - URI pattern resource discovery and management
> - 🧠 **[QdrantUnifiedMiddleware](documentation/middleware/)** - AI-powered semantic search and vector embeddings
> - 🎨 **[TemplateMiddleware](documentation/middleware/)** - Advanced Jinja2 template system for output formatting
> - 🔧 **[SessionToolFilteringMiddleware](documentation/middleware/SESSION_TOOL_FILTERING_MIDDLEWARE.md)** - Per-session tool enable/disable management

### 🚀 Minimal Tools Startup

By default, GoogleUnlimited starts with **only 5 protected tools enabled** for optimal performance and security. This allows clients to enable only the tools they need.

**Protected Tools (Always Available):**
- `manage_tools` - Enable/disable tools globally or per-session
- `manage_tools_by_analytics` - Analytics-based tool management
- `health_check` - Server health and configuration status
- `start_google_auth` - Initiate OAuth authentication
- `check_drive_auth` - Verify authentication status

**Configuration:**

```bash
# Default: Start with minimal tools (only 5 protected tools)
MINIMAL_TOOLS_STARTUP=true

# Optional: Pre-enable specific services at startup
MINIMAL_STARTUP_SERVICES=drive,gmail,calendar

# Disable minimal startup (enable all 92+ tools immediately)
MINIMAL_TOOLS_STARTUP=false
```

**Enabling Tools at Runtime:**

```python
# Enable all tools globally
manage_tools(action="enable_all")

# Enable specific tools
manage_tools(action="enable", tool_names=["search_drive_files", "list_gmail_labels"])

# List all registered tools (shows enabled/disabled status)
manage_tools(action="list")
```

### 🔧 Session-Scoped Tool Management

GoogleUnlimited supports **per-session tool enable/disable** functionality, allowing different MCP clients to have different tool availability without affecting other connected clients.

**Key Features:**
- **Session Isolation**: Disable tools for one client session without affecting others
- **Non-Invasive**: Session-scoped operations never modify the global tool registry
- **Protected Tools**: Core management tools (`manage_tools`, `health_check`, etc.) always remain available
- **Middleware-Based**: Uses `SessionToolFilteringMiddleware` for protocol-level filtering

**Usage Examples:**

```python
# Disable tools for this session only (other clients unaffected)
manage_tools(action="disable", tool_names=["send_gmail_message"], scope="session")

# Disable all except specific tools for this session
manage_tools(action="disable_all_except", tool_names=["search_drive_files", "list_events"], scope="session")

# Re-enable all tools for this session
manage_tools(action="enable_all", scope="session")

# Global operations (original behavior, affects all clients)
manage_tools(action="disable", tool_names=["send_gmail_message"], scope="global")
```

**Response Structure:**

```json
{
  "success": true,
  "action": "disable_all_except",
  "scope": "session",
  "enabledCount": 94,
  "disabledCount": 0,
  "toolsAffected": ["tool1", "tool2", "..."],
  "sessionState": {
    "sessionId": "f725be09...",
    "sessionAvailable": true,
    "sessionDisabledTools": ["tool1", "tool2"],
    "sessionDisabledCount": 89
  },
  "message": "Kept 5 tools, disabled 89 tools for this session"
}
```

### 📚 Skills Provider

When enabled via `ENABLE_SKILLS_PROVIDER=true`, GoogleUnlimited generates **skill documents** from ModuleWrapper instances and serves them over MCP as `skill://` resources. They are also listed through the MCP Skills extension (`skills/list`), with Code Mode on or off. Skills provide structured knowledge that LLMs can reference for complex multi-step tasks.

**Currently supported modules:**
- `card_framework` → `gchat-cards` skill (Google Chat card DSL reference, component hierarchy, examples)

**Configuration:**
```bash
ENABLE_SKILLS_PROVIDER=true     # Enable skill generation
SKILLS_DIRECTORY=~/.claude/skills  # Output directory (default)
```

Skills are auto-regenerated on each startup and immediately available via the FastMCP skills system.

### 🖥️ Tool Management Dashboard

GoogleUnlimited includes a built-in **Tool Management Dashboard** served via the MCP Apps `ui://` resource scheme. This provides a visual interface for monitoring and managing tool availability across sessions.

![Tool Management Dashboard](documentation/tool_ui.png)

**Features:**
- **Service-grouped tool view** — tools organized by Google service (Gmail, Drive, Sheets, etc.) with counts
- **Session state visibility** — see which tools are enabled, disabled, or session-disabled at a glance
- **Filter chips** — quickly filter by service to focus on relevant tools
- **Live data** — powered by `DashboardCacheMiddleware` which caches list-tool results for instant `ui://data-dashboard` resource access

The dashboard is automatically wired to all list tools via `wire_dashboard_to_list_tools()` — no per-tool configuration needed.

### 📊 Data Dashboards & Result Cards

Under Code Mode, a list tool called inside `execute` draws a **data dashboard**
card: a searchable, sortable, paginated table. Gmail label colours render as
the chips Gmail itself draws; nested values (filter criteria, actions) flatten
to readable text.

![Gmail Labels dashboard card — filter box, sortable columns, colour chips](documentation/dashboard_card_gmail_labels.png)

**The rows never enter the model's context.** Hosts hand a tool result's
`structuredContent` to the model as well as to the renderer, so a table
embedded in the card cost ~80 tokens a row on every call — about 5k tokens for
65 labels. The card now ships as an empty shell (~375 tokens whatever the row
count) and fetches its rows itself once drawn, through a UI-only
`dashboard_rows` app tool keyed by an unguessable per-result token. The text
content the model reads is unchanged.

Every `execute` block also ends in a **result card** showing the block's own
return value — JSON printed one key per line, with a **Copy** button.

![Execute result card — pretty-printed JSON with a Copy button](documentation/execute_result_card.png)

### 📧 Gmail Draft Preview Card

`preview_gmail_draft` returns a second MCP App: an interactive card showing a
Gmail draft exactly as it will arrive, with **Send**, **Save** and **Discard**
buttons and editable To/Cc/Bcc fields backed by contact autocomplete.

![Gmail Draft Preview Card](documentation/gmail_draft_preview.png)

```python
# Draft and preview in one step — or pass a draft_id from draft_gmail_message
preview_gmail_draft(subject="Q3 numbers", body="...", to="team@example.com")
```

The card renders the real MJML/HTML body in a sandboxed iframe (no scripts —
Gmail strips those too, so a script-free preview is both safer and more
honest). Remote images are fetched and inlined as `data:` URIs, because hosts
build the iframe's `img-src` from declared CSP domains and scheme-only grants
are not honoured everywhere.

**Payload discipline.** A rendered view is not free: it travels in the tool
result's `structuredContent`, and some hosts surface that to the model as well
as to the renderer. Inlined images are therefore capped (150 KB per image,
500 KB per preview), and the server only builds the card for clients that show
some sign of being able to draw it — either they advertised the MCP Apps UI
extension, or their `clientInfo.name` matches `DRAFT_PREVIEW_UI_CLIENTS`.
Everything else gets a compact text summary, skipping the image fetch and
contact lookup entirely.

The server logs each client's identity once per session, so you can see which
way a given host was routed:

```
[ui-gating] client=claude-ai version=2.1.0 advertises_extension=False allowlisted=True -> card
```

> 📚 Full details, including the Code Mode interaction and per-flag behaviour:
> **[docs/GMAIL_DRAFT_APP.md](docs/GMAIL_DRAFT_APP.md)**

### 📡 Events (experimental)

With `ENABLE_EVENTS=true` the server implements the MCP Events extension ([SEP-3415](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/3415)): a client subscribes to an event type and is told what changed, instead of re-running searches.

| Event | Fires when | Subscription arguments |
|-------|-----------|------------------------|
| `gmail.message_added` | A message comes under a label (`INBOX` by default): it arrives carrying it, or is given it later by hand, a filter or an agent | `label` (name or ID, e.g. `Kids Medical`), `sender` (address or domain), `include_content` |
| `drive.file_changed` | A file is created, edited, renamed, moved, shared, trashed or removed (Docs, Sheets and Slides edits included) | `file_id`, `folder_id`, `mime_type` |
| `calendar.event_changed` | An event is created, updated or cancelled | `calendar_id` (`primary` by default), `status` |
| `forms.response_submitted` | A response is submitted or edited | `form_id` (required), `include_answers` |

Every read is made as the subscriber, from Google's own change history (Gmail history, the Drive change feed, Calendar sync tokens, Forms response timestamps). The server stores no events and needs no Pub/Sub topic or watch channel. Clients receive events by poll, by push stream, or, with `EVENTS_WEBHOOKS_ENABLED=true`, as signed POSTs to a URL of theirs.

```python
from fastmcp import Client
from fastmcp_events import EventsClientExtension, list_events, subscribe_events

async with Client("https://localhost:8002/mcp", auth=TOKEN, extensions=[EventsClientExtension()]) as client:
    print([event.name for event in await list_events(client)])
    # The label is the criterion: every email filed under "Kids Medical" is an event.
    async for event in subscribe_events(client, "gmail.message_added", {"label": "Kids Medical"}):
        print(event.event_id, event.data["reason"], event.data["subject"])
```

Good to know:
- Events need a client that implements the extension and a modern (2026-07-28) MCP connection. Claude clients do not subscribe to events yet; the FastMCP client, ChatGPT (webhook) and a few others do.
- An event read goes straight to Google and does not pass through the tool middleware, so privacy masking, payment gating and per-session tool toggles do not apply to it.
- Under the shared `MCP_API_KEY` a subscription reads the server's authenticated account, as a tool does when `user_google_email` is omitted. With OAuth or a per-user key it reads that user's account only.
- Webhook subscriptions are kept in memory: they are lost on restart, and clients renew them at least hourly anyway.

### 🔗 URL-Based Service Filtering (HTTP Transport)

When using HTTP/SSE transport, you can filter tools by service directly via URL query parameters - no code required:

```bash
# Enable only Gmail tools
http://localhost:8002/mcp?service=gmail

# Enable Gmail + Drive + Calendar
http://localhost:8002/mcp?service=gmail,drive,calendar

# Resume a previous session
http://localhost:8002/mcp?uuid=your-session-id

# Resume session with specific services
http://localhost:8002/mcp?uuid=abc123&service=gmail,drive

# Disable minimal startup (enable all tools)
http://localhost:8002/mcp?minimal=false
```

**Available URL Parameters:**

| Parameter | Example | Description |
|-----------|---------|-------------|
| `service` or `services` | `?service=gmail,drive` | Comma-separated list of services to enable |
| `uuid` | `?uuid=abc123` | Resume a previous session by ID |
| `minimal` | `?minimal=false` | Override minimal startup mode |

**Available Services:** `gmail`, `drive`, `calendar`, `docs`, `sheets`, `slides`, `photos`, `chat`, `forms`, `people`

> 📚 **Session Tool Management Resources:**
> - 🔧 **[SessionToolFilteringMiddleware Guide](documentation/middleware/SESSION_TOOL_FILTERING_MIDDLEWARE.md)** - Complete documentation for per-session tool management

## 🎨 Template System

GoogleUnlimited features powerful **Jinja2 template macros** that transform raw Google Workspace data into visually stunning, AI-optimized formats.

### 🎯 Available Template Macros

| Template File | Macro | Purpose | Key Features |
|---------------|-------|---------|--------------|
| **`email_card.j2`** | `render_gmail_labels_chips()` | Gmail label visualization | Interactive chips, unread counts, direct Gmail links |
| **`calendar_dashboard.j2`** | `render_calendar_dashboard()` | Calendar & events dashboard | Primary/shared calendars, upcoming events, dark theme |
| **`dynamic_macro.j2`** | `render_calendar_events_dashboard()` | Calendar events dashboard | Event cards, time/location details, clickable links, dark theme |
| **`document_templates.j2`** | `generate_report_doc()` | Professional reports | Metrics, tables, charts, company branding |
| **`colorfuL_email.j2`** | `render_beautiful_email3()` | Rich HTML emails | Multiple signatures, gradients, responsive design |

### 💡 Template Macro Examples

**Gmail Labels Visualization** - Transform label lists into beautiful interactive chips:

```jinja2
{{ render_gmail_labels_chips( service://gmail/labels , 'Label summary for: ' + user://current/email ) }}
```

**Calendar Dashboard** - Create comprehensive calendar overviews:

```jinja2
{{ render_calendar_dashboard( service://calendar/calendars, service://calendar/events, 'My Calendar Overview' ) }}
```

**Calendar Events Dashboard** - Transform calendar events into beautiful, interactive event cards:

```jinja2
{{ render_calendar_events_dashboard( service://calendar/events , 'Upcoming Events for: ' + user://current/email.email ) }}
```

![Calendar Events Dashboard Example](prompt_to_dashboard.png)

This macro creates a stunning dark-themed dashboard featuring:
- 📅 **Interactive Event Cards**: Each event is rendered as a clickable card that opens in Google Calendar
- 🕐 **Smart Time Display**: Automatically formats all-day events vs. timed events with timezone support
- 📍 **Location Integration**: Displays meeting locations and virtual meeting links
- 👥 **Attendee Information**: Shows attendee counts and participant details
- ✅ **Status Indicators**: Color-coded status (confirmed, tentative, cancelled) with visual feedback
- 📱 **Responsive Design**: Mobile-optimized layout with touch-friendly interactions
- 🎨 **Dark Theme Styling**: Professional appearance with gradient backgrounds and hover effects

**Professional Documents** - Generate reports with metrics and charts:

```jinja2
{{ generate_report_doc(
    report_title='Q4 Performance Report',
    metrics=[{'value': '$1.2M', 'label': 'Revenue', 'change': 15}],
    company_name='Your Company'
) }}
```

### 🔍 Macro Discovery & Dynamic Creation

Explore all available macros using the template resource system:

```python
# Access the template://macros resource to discover all available macros
macros = await access_resource("template://macros")
# Returns comprehensive macro information with usage examples

# Access specific macro details
macro_details = await access_resource("template://macros/render_gmail_labels_chips")
```

### 🎯 Dynamic Macro Creation

Create custom macros at runtime using the `create_template_macro` tool:

```python
# Create a new macro dynamically
await create_template_macro(
    macro_name="render_task_status_badge",
    macro_content='''
    {% macro render_task_status_badge(status, size='small') %}
    {% if status == 'completed' %}
    <span class="status-badge status-completed {{ size }}">✅ Complete</span>
    {% elif status == 'in_progress' %}
    <span class="status-badge status-in-progress {{ size }}">🔄 In Progress</span>
    {% else %}
    <span class="status-badge status-pending {{ size }}">⏳ {{ status|title }}</span>
    {% endif %}
    {% endmacro %}
    ''',
    description="Renders visual status badges for task states with appropriate icons",
    usage_example="{{ render_task_status_badge('completed', 'large') }}",
    persist_to_file=True
)

# Immediately use the newly created macro
await send_gmail_message(
    html_body="Task Status: {{ render_task_status_badge('completed', 'large') }}"
)
```

**DSL-powered macros** — dynamic macros can also embed [Google Chat card DSL notation](documentation/api-reference/chat/) to generate rich, structured cards. The DSL symbols define the card layout while Jinja2 handles dynamic content:

```jinja2
{# workspace_dashboard.j2 — a dynamic macro that outputs a Google Chat card #}
{% macro workspace_dashboard(user_email, stats=None, quick_actions=None) %}
{% set username = user_email.split('@')[0] if user_email else 'User' %}
{% set default_stats = stats or [
    {'label': 'Emails', 'value': '12 unread'},
    {'label': 'Calendar', 'value': '3 meetings today'},
    {'label': 'Tasks', 'value': '5 pending'}
] %}

§[δ×3, ℊ[ǵ×4], §[δ×2, Ƀ[ᵬ×3]]]

Welcome back, {{ username | title }}!

Your Workspace Overview:
{% for stat in default_stats %}
- {{ stat.label }}: {{ stat.value }}
{% endfor %}

Actions:
- Button: Open Gmail → https://mail.google.com
- Button: Open Calendar → https://calendar.google.com
- Button: Open Drive → https://drive.google.com
{% endmacro %}
```

The DSL line `§[δ×3, ℊ[ǵ×4], §[δ×2, Ƀ[ᵬ×3]]]` defines the card structure: a Section with 3 DecoratedText widgets, a Grid with 4 items, and a nested Section with 2 DecoratedText widgets and a ButtonList with 3 buttons. The Jinja2 template fills in the content dynamically — and because it's persisted to `templates/dynamic/`, it's immediately available to `send_dynamic_card` and other tools.

**Key Features:**
- ⚡ **Immediate Availability**: Macros are instantly available after creation
- 🎯 **Resource Integration**: Automatically available via `template://macros/macro_name`
- 💾 **Optional Persistence**: Save macros to disk for permanent availability
- 🔄 **Template Processing**: Full Jinja2 syntax validation and error handling
- 💬 **DSL Integration**: Macros can output card DSL notation for rich Google Chat cards

### 🚀 Real-World Usage

Templates can be directly used in tool calls for beautiful, structured output:

```python
# Send a beautiful email with calendar dashboard
await send_gmail_message(
    to="manager@company.com",
    subject="Weekly Schedule Update",
    html_body="{{ render_calendar_events_dashboard( service://calendar/events, 'My upcoming events') }}",
    content_type="mixed"
)

# Generate and send a professional report
await create_doc(
    title="Q4 Performance Report",
    content="{{ generate_report_doc( report_title='Quarterly Results', company_name='GoogleUnlimited' ) }}"
)
```

> 📚 **Template System Resources:**
> - 🎨 **[Template Directory](middleware/templates/)** - Complete collection of Jinja2 templates and macros
> - 💌 **[Beautiful Email Templates](middleware/templates/beautiful_email.j2)** - Rich HTML email styling and themes
> - 🏷️ **[Gmail Label Cards](middleware/templates/email_card.j2)** - Interactive label visualization with chips
> - 📅 **[Calendar Dashboard](middleware/templates/calendar_dashboard.j2)** - Event timeline and scheduling views
> - 📄 **[Document Templates](middleware/templates/document_templates.j2)** - Structured document formatting

## 🗂️ Resource Discovery

GoogleUnlimited provides a powerful **MCP resource system** that enables lightning-fast data access without API calls through intelligent URI patterns.

![Resource Discovery](mermaid-images/resource-discovery.png)

### 🎯 Resource URI Patterns

| Pattern | Purpose | Example | Returns |
|---------|---------|---------|---------|
| `user://profile/{email}` | User authentication status | `user://profile/john@gmail.com` | Profile + auth state |
| `service://{service}/lists` | Available service lists | `service://gmail/lists` | [filters, labels] |
| `service://{service}/{list_type}` | All items in list | `service://gmail/labels` | All Gmail labels |
| `service://{service}/{list_type}/{id}` | Specific item details | `service://gmail/labels/INBOX` | INBOX label details |
| `recent://{service}` | Recent items | `recent://drive` | Recent Drive files |
| `qdrant://search/{query}` | Semantic search | `qdrant://search/gmail errors` | Relevant responses |

### 🏗️ Key Resource Files

- **[`resources/user_resources.py`](resources/user_resources.py)**: Authentication, profiles, session management (1,812 lines)
- **[`resources/service_list_resources.py`](resources/service_list_resources.py)**: Service discovery through TagBasedResourceMiddleware (446 lines)
- **[`middleware/qdrant_core/resources.py`](middleware/qdrant_core/resources.py)**: AI-powered search and analytics (319 lines)

### ⚡ Lightning-Fast Access

```python
# Instant Gmail labels (no API call needed)
labels = await access_resource("service://gmail/labels")

# Current user info from session
user = await access_resource("user://current/email")

# Semantic search across all tool responses
results = await access_resource("qdrant://search/gmail errors today")

# Recent calendar events
events = await access_resource("recent://calendar")
```

> 📚 **Resource System Documentation:**
> - 🗂️ **[User Resources](resources/user_resources.py)** - Authentication, profiles, and session management (1,812 lines)
> - 🏷️ **[Service List Resources](resources/service_list_resources.py)** - Service discovery through TagBasedResourceMiddleware (446 lines)
> - 🧠 **[Qdrant Core Resources](middleware/qdrant_core/resources.py)** - AI-powered search and analytics (319 lines)
> - 📋 **[Resource Patterns Guide](documentation/middleware/)** - Complete URI pattern reference and usage examples

## 🧪 Testing Framework

GoogleUnlimited includes comprehensive testing with **client tests** that validate MCP usage exactly as an LLM would experience it, plus additional testing suites. **559 tests passing with 100% pass rate**.

### 🎯 Client Testing Focus

![Testing Framework](mermaid-images/testing-framework.png)

The **client tests** are the most important component - they provide deterministic testing of MCP operations using real resource integration and standardized patterns across all **92+ tools** and **9 Google services**. These tests validate both explicit email authentication and middleware injection patterns.

### 🚀 Quick Test Commands

```bash
# 🧪 Run all client tests (primary test suite)
uv run pytest tests/client/ -v

# 📧 Test specific service
uv run pytest tests/client/ -k "gmail" -v

# 🔐 Authentication required tests
uv run pytest tests/client/ -m "auth_required" -v
```

### 🔬 Real Resource ID Integration

The testing framework fetches **real IDs** from service resources for realistic testing:

```python
# Available fixtures for real resource testing
real_gmail_message_id      # From service://gmail/messages
real_drive_document_id     # From service://drive/items
real_calendar_event_id     # From service://calendar/events
real_photos_album_id       # From service://photos/albums
real_forms_form_id         # From service://forms/forms
real_chat_space_id         # From service://chat/spaces
```

### 🔄 CI/CD Pipeline

Automated testing and publishing via GitHub Actions:

- **CI Workflow**: Runs on every PR and push to main
  - Python 3.11 & 3.12 matrix testing
  - Linting with `ruff check` and formatting with `ruff format`
  - Full test suite execution
- **TestPyPI Publishing**: Automated package publishing for testing

> 📚 **Testing Resources:**
> - 📋 **[Client Testing Framework Guide](tests/client/TESTING_FRAMEWORK.md)** - Complete client testing documentation and patterns
> - 🧪 **[Client Tests Directory](tests/client/)** - Real resource integration tests for deterministic MCP validation
> - 🤖 **[MCP Client Integration](https://gofastmcp.com/clients/client)** - Learn more about MCP client patterns and usage
> - 🔐 **[Authentication Patterns](tests/client/)** - Email vs middleware injection validation testing

## 🔒 Security & Authentication

GoogleUnlimited implements **enterprise-grade security** with OAuth 2.1 + PKCE, advanced session management, and comprehensive audit capabilities.

![Security Architecture](mermaid-images/security-architecture.png)

### 🛡️ Authentication Flows

1. **🌐 MCP Inspector OAuth**: MCP Spec compliant with Dynamic Client Registration
2. **🖥️ Direct Server OAuth**: Web-based authentication for direct access
3. **🔧 Development JWT**: Testing mode with generated tokens
4. **📁 Enhanced File Credentials**: Persistent storage with encryption options
5. **🔑 Custom OAuth Clients**: Bring your own OAuth credentials with automatic fallback
6. **🪪 Per-User API Keys**: Individual keys generated on OAuth completion with credential isolation

### ✨ Security Features

- **🔐 OAuth 2.1 + PKCE**: Modern authentication with proof-of-key exchange (supports public clients)
- **🔑 Per-User API Keys**: Unique, revocable keys per user with hash-only storage and timing-safe lookup
- **🛡️ Credential Isolation**: Auth provenance-based access control prevents cross-user credential inheritance
- **🔗 Account Linking**: Bidirectional account linking for multi-account per-user key access
- **🔒 Crypto-Bound Encryption**: HKDF-SHA256 derived encryption keys bound to `MCP_API_KEY`
- **🔒 Session Isolation**: Multi-tenant support preventing data leaks
- **🏷️ 27+ API Scopes**: Granular permission management across all services
- **📊 Audit Logging**: Complete security event tracking with auth provenance
- **🔐 AES-256 Encryption**: Credential storage with legacy key migration support
- **🔄 Three-Tier Fallback**: Robust credential persistence across server restarts (State Map → UnifiedSession → Context Storage)
- **🧹 Sensitive Data Stripping**: Auth metadata removed from Qdrant embeddings before storage

### ⚙️ Security Configuration

```env
# 🔒 Security settings in .env
CREDENTIAL_STORAGE_MODE=FILE_ENCRYPTED
SESSION_SECRET_KEY=your-secret-key
SESSION_TIMEOUT_MINUTES=30
ENABLE_AUDIT_LOGGING=true
GMAIL_ALLOW_LIST=trusted@example.com
```

> 📚 **Security Documentation Resources:**
> - 🛡️ **[Unified OAuth Architecture](documentation/security/unified_oauth_architecture_design.md)** - Complete security architecture and authentication design
> - 🔐 **[OAuth 2.1 + PKCE Implementation](documentation/security/)** - Modern authentication with proof-of-key exchange
> - 🏠 **[Session Management Guide](documentation/security/)** - Multi-tenant support and session isolation
> - 🔒 **[Encryption & Storage](documentation/security/)** - AES-256 credential encryption and machine-specific keys
> - 📊 **[Audit Logging System](documentation/security/)** - Complete security event tracking and monitoring

---

<div align="center">

**🚀 Ready to revolutionize your Google Workspace integration?**

[📚 Documentation](documentation/) • [🔧 Configuration](documentation/config/) • [🎯 API Reference](documentation/api-reference/) • [🧪 Testing](tests/client/)

</div>