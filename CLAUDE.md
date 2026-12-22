# CLAUDE.md

## Release / deployment pattern

- **A release is a version bump merged to `main`.** [.github/workflows/publish.yml](.github/workflows/publish.yml) runs on every push to `main` and publishes to PyPI **only if** `version` in `pyproject.toml` differs from the previous commit (`HEAD~1`). You never push a tag to trigger a release.
- **The same workflow then tags and releases.** After the PyPI upload it pushes an annotated tag `vX.Y.Z` and creates a GitHub Release with generated notes. If one of those steps fails, PyPI already has the version, so don't re-run the job (`uv publish` would fail on the existing files). Finish by hand instead: `git tag -a vX.Y.Z <merge-sha> -m vX.Y.Z && git push upstream vX.Y.Z`, then `gh release create vX.Y.Z --title vX.Y.Z --generate-notes --verify-tag`. This happened for 3.5.0, when GitHub rejected the tag push with a server error.
- **Every PR that should ship must bump the version** in *both* places, kept in sync:
  - `pyproject.toml` → `version = "X.Y.Z"`
  - `uv.lock` → the `google-workspace-unlimited` package entry's `version`
- Title the release PR / merge commit **`Release X.Y.Z — <summary>`** (see git history for examples).
- Semver-ish: patch for fixes, minor for new tools/features or behavior-default changes.
- Downstream consumers: PyPI (`uvx google-workspace-unlimited`) and Glama's Docker build (clones this repo and runs `uv sync`). The wheel must include all runtime packages — check `[tool.hatch.build.targets.wheel]` when adding a new top-level package dir (a missing `lifespans/` broke 2.4.x on PyPI).

### Glama hosted deploy (admin build spec)

- `cmdArguments` must use `uv run --no-sync` — plain `uv run` rebuilds the package on every container start (~33s), blowing Glama's ~35s health-check timeout and marking the server "unhealthy" (503s on every request).
- `buildSteps`: `uv sync --compile-bytecode`, then `uv run --no-sync python -c 'import server' || true` to warm imports at build time (~12s cold start, measured).
- Set `QDRANT_AUTO_LAUNCH=false` in hosted env vars (default `true` tries to launch Qdrant via Docker, which doesn't exist in the container).

## Learned model artifacts

- Checkpoints ship via `MODEL_ARTIFACT_URI` (JSON map `{"gchat": gs://…, "email": gs://…}`); servers download them at startup into `credentials/model_cache/<domain>/`.
- **A cached artifact is never re-checked against the bucket** — the checksum only compares the local file with its own registry entry. After re-publishing, delete `credentials/model_cache/<domain>/best_model_unified.pt` (or the deployment's `MODEL_ARTIFACT_CACHE_DIR` copy) on any host that already has it; fresh containers pick it up automatically.
- Before overwriting a published checkpoint, copy it aside in the bucket (e.g. `best_model_unified.pre-<change>-<date>.pt`).
- Offline/local runs: point slot assignment at a file with `UNIFIED_TRN_CHECKPOINT_<DOMAIN>=…` (artifact paths take precedence when present).
- The email checkpoint carries `placement_head` (learned item→block placement); build it with `research/trm/email/build_placement_head.py` (research is gitignored and never imported by production).

## FastMCP pin

- FastMCP is pinned exactly (`fastmcp[...]==4.2.11`); it pins `fastmcp-slim` and `fastmcp-tasks` to the same version itself. Don't release with a prerelease pin: uv and uvx accept a prerelease only for a package the installer names, so 3.5.0 and 3.6.0 (pinned to `4.2.0a4`) could not be resolved from PyPI and a plain `uvx google-workspace-unlimited` fell back to 3.4.0. Naming the split packages in our own `dependencies` only helped `uv sync` inside this repo.
- `execute` in [tools/code_mode.py](tools/code_mode.py) replaces FastMCP's own, so upstream Code Mode changes never arrive by upgrading. On each bump, diff `fastmcp/experimental/transforms/code_mode.py` between the two versions and port what applies, then run `tests/test_code_mode.py`.
- Skills are served by `GeneratedSkillsProvider` ([skills/skills_provider.py](skills/skills_provider.py)), which reads only the folders the server generated. They are listed through the MCP Skills extension (`skills/list`) and readable as `skill://` resources, with Code Mode on or off (before FastMCP 4.2.2 a server with transforms listed none).

## Events

- Off unless `ENABLE_EVENTS=true`. [tools/events_extension.py](tools/events_extension.py) registers FastMCP's events extension (SEP-3415, `fastmcp-events`, experimental upstream) and each service declares its event types in its own `events.py` (`gmail/`, `drive/`, `gcalendar/`, `forms/`).
- Every event type is served by a **reader**, never `emit()`: a poll reads Google's own history from the client's cursor, as the subscriber (Gmail `historyId`, Drive change page token, Calendar sync token, Forms `lastSubmittedTime`). Keep it that way. `for_subscription` only sees arguments the client chose, not who is asking, so an emitted event in a shared log could be read by any subscriber.
- Gmail has one event type, `gmail.message_added`, and a label (name or ID) is its criterion: a message that arrives carrying the label, or is given it later, is the event ("all Kids Medical mail"). A label being renamed, recoloured or removed is deliberately not an event; don't add a label-change type.
- `acting_email()` in [auth/user_state.py](auth/user_state.py) is the identity rule, shared by events (`subscriber_email()`), stored history and credentials: a token that names a user reads that user only; tokenless deploys and the shared `MCP_API_KEY` read the server's account; a token without an email is refused.
- Raise `Forbidden` / `NotFound` only for answers that will not change on retry, because they end the subscription. Rate limits (403 with a quota reason, 429, 5xx) must pass through unchanged.
- Webhook delivery polls a reader with `max_events=1`, so a reader must page correctly at one event.
- Events need a modern MCP connection; a `mode="legacy"` client cannot list or subscribe. Test with the FastMCP client (`tests/test_workspace_events.py`); Claude clients do not implement events yet (checked 2026-12-06).

## Stored history

- Requests read tool history only through `search_manager.for_user(email)`, a `HistoryReader` ([middleware/qdrant_core/history.py](middleware/qdrant_core/history.py)) that cannot exist without a user. Never call the manager's underscore methods from a tool or resource; `server_totals()` is for the server's own counts.
- For "is this the operator?" ask `is_operator()`, not `principal_email() is None`: a GitHub token can name someone and have no email.
- A tool whose user said no returns `cancelled: true`, which keeps [middleware/tool_outcome.py](middleware/tool_outcome.py) from reporting it as an error.

## Python version

- `requires-python = ">=3.11,<3.13"`; `.python-version` pins **3.12**. Keep the pin — Glama auto-detects the Docker Python version from it and previously picked an incompatible 3.14 when the file was absent.

## Pre-push checks

- Run **both** `ruff check .` and `ruff format --check .` — CI gates them separately.
- **Plugin skills are generated, never hand-edited.** `plugins/google-workspace-unlimited/skills/` is produced by `uv run python scripts/generate_plugin_skills.py` from the same ModuleWrapper introspection the server uses at startup; CI fails if the committed copies drift (`--check`). After changing card/email/qdrant models, skill generators, or `skills/skills_provider.py`, regenerate and commit.
- Production code must never import from `research/`; TRM inference definitions live in `adapters/`.
