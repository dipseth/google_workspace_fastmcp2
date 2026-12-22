"""Stored tool history is readable only by the user it belongs to.

Runs the real managers against an in-memory Qdrant holding two users' points.
"""

import base64
import gzip
import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from fastmcp import FastMCP
from qdrant_client import QdrantClient, models

from middleware.qdrant_core import tools as qdrant_tools
from middleware.qdrant_core.config import QdrantConfig
from middleware.qdrant_core.resource_handler import QdrantResourceHandler
from middleware.qdrant_core.search import QdrantSearchManager
from middleware.qdrant_core.storage import read_stored_record
from middleware.qdrant_core.tenant import (
    TenantRequiredError,
    resolve_history_user,
)

ALICE = "alice@example.com"
BOB = "bob@example.com"
SECRET = "bob-private-mail-body"
COLLECTION = "mcp_tool_responses"
FOREIGN = "another_projects_collection"


def _point(owner: str, body: str) -> models.PointStruct:
    now = datetime.now(timezone.utc).isoformat()
    return models.PointStruct(
        id=str(uuid.uuid4()),
        vector=[1.0, 0.0],
        payload={
            "tool_name": "get_gmail_message_content",
            "service": "gmail",
            "user_email": owner,
            "user_id": owner,
            "timestamp": now,
            "session_id": "s",
            "payload_type": "tool_response",
            "compressed": False,
            "data": None,
            "response_data": {
                "tool_name": "get_gmail_message_content",
                "arguments": {},
                "response": {"body": body},
                "timestamp": now,
                "user_email": owner,
                "payload_type": "tool_response",
            },
        },
    )


@pytest.fixture
def env(monkeypatch):
    client = QdrantClient(":memory:")
    for name in (COLLECTION, FOREIGN):
        client.create_collection(
            name,
            vectors_config=models.VectorParams(size=2, distance=models.Distance.DOT),
        )
    alice, bob = _point(ALICE, "alice-mail"), _point(BOB, SECRET)
    client.upsert(COLLECTION, [alice, bob])
    client.upsert(FOREIGN, [_point(ALICE, "elsewhere")])

    manager = MagicMock()
    manager.client = client
    manager.config = QdrantConfig(collection_name=COLLECTION)
    manager.is_initialized = manager.is_available = True
    manager.initialize = AsyncMock()
    manager.embedder.embed = lambda texts: [np.array([1.0, 0.0]) for _ in texts]
    manager.parse_tool_response_payload = lambda payload: dict(payload)
    manager.discovered_url = "memory"

    who = SimpleNamespace(email=ALICE)

    async def _context_email():
        return who.email

    monkeypatch.setattr("auth.context.get_user_email_context", _context_email)
    search = QdrantSearchManager(manager)
    return SimpleNamespace(
        manager=manager,
        search=search,
        resources=QdrantResourceHandler(manager, search),
        alice_id=alice.id,
        bob_id=bob.id,
        who=who,
    )


# -- manager layer -----------------------------------------------------------


@pytest.mark.parametrize(
    "query", ["mail body", "", "   ", "tool:get_gmail_message_content"]
)
async def test_search_returns_only_own_points(env, query):
    """A blank query used to skip the filter."""
    results = await env.search.for_user(ALICE).search(query)
    assert [r["id"] for r in results] == [env.alice_id]


async def test_id_lookup_of_someone_elses_point_is_empty(env):
    assert await env.search.for_user(ALICE).search(f"id:{env.bob_id}") == []


async def test_get_response_by_id_checks_the_owner(env):
    assert await env.search.for_user(ALICE).get(env.bob_id) is None
    own = await env.search.for_user(ALICE).get(env.alice_id)
    assert own["response"] == {"body": "alice-mail"}


async def test_batch_fetch_drops_other_users_points(env):
    got = await env.search.for_user(ALICE).get_many([env.alice_id, env.bob_id])
    assert set(got) == {env.alice_id}


async def test_analytics_covers_one_user_unless_told_otherwise(env):
    mine = await env.search.for_user(ALICE).analytics(group_by="user_email")
    assert set(mine["groups"]) == {ALICE}
    everyone = await env.search.server_totals()
    assert everyone["total_responses"] == 2


async def test_analytics_counts_failed_calls(env):
    failed = _point(ALICE, "")
    failed.payload["response_data"]["response"] = {"success": False, "error": "no"}
    env.manager.client.upsert(COLLECTION, [failed])
    mine = await env.search.for_user(ALICE).analytics()
    assert mine["groups"]["get_gmail_message_content"]["has_errors"] == 1
    assert mine["summary"]["total_errors"] == 1
    assert mine["summary"]["total_unique_tools"] == 1
    assert mine["date_range"]["earliest"] <= mine["date_range"]["latest"]


async def test_recent_responses_show_what_was_stored(env):
    out = await env.resources._handle_collection_responses(
        "u", COLLECTION, env.search.for_user(ALICE)
    )
    assert [r.response_data["response"] for r in out.responses] == [
        {"body": "alice-mail"}
    ]


@pytest.mark.parametrize("missing", [None, "", "unknown"])
def test_there_is_no_reader_without_a_user(env, missing):
    with pytest.raises(TenantRequiredError):
        env.search.for_user(missing)


async def test_the_owner_is_matched_whatever_the_case(env):
    assert await env.search.for_user("Alice@Example.com").search("mail")


@pytest.mark.parametrize(
    "payload",
    [
        {"response_data": {"a": 1}},
        {"data": '{"a": 1}'},
        {"compressed": True, "compressed_data": gzip.compress(b'{"a": 1}')},
        {
            "compressed": True,
            "compressed_data": "base64:"
            + base64.b64encode(gzip.compress(b'{"a": 1}')).decode(),
        },
        {"compressed": True, "compressed_data": "!", "data": '{"a": 1}'},
    ],
)
def test_every_stored_format_is_read(payload):
    assert read_stored_record(payload) == {"a": 1}


def test_an_unreadable_record_is_none():
    assert read_stored_record({"data": "{broken"}) is None
    assert read_stored_record({}) is None


# -- tools -------------------------------------------------------------------


@pytest.fixture
def mcp(env, monkeypatch):
    # Only used for the DSL grammar in a tool description; building it loads the
    # embedding model.
    def _no_wrapper():
        raise RuntimeError("not needed here")

    monkeypatch.setattr(
        "middleware.qdrant_core.qdrant_models_wrapper.get_qdrant_models_wrapper",
        _no_wrapper,
    )
    server = FastMCP("t")
    qdrant_tools.setup_enhanced_qdrant_tools(
        server, SimpleNamespace(client_manager=env.manager, search_manager=env.search)
    )
    return server


@pytest.mark.parametrize(
    "tool,args",
    [
        ("fetch", {"point_id": "BOB"}),
        ("fetch", {"point_id": "ALICE", "point_ids": ["BOB"]}),
        ("get_response_details", {"point_id": "BOB"}),
        ("get_tool_analytics", {"group_by": "user_email"}),
        ("get_tool_analytics", {"summary_only": False}),
        ("search_tool_history", {"query": "mail"}),
        ("search_tool_history", {"query": "mail", "user_email": BOB}),
        ("qdrant_search", {"query": "mail"}),
        ("qdrant_search", {"query": ""}),
        ("qdrant_search", {"query": "overview"}),
    ],
)
async def test_tools_never_show_another_users_history(env, mcp, tool, args):
    ids = {"BOB": env.bob_id, "ALICE": env.alice_id}
    args = {
        k: [ids.get(x, x) for x in v]
        if isinstance(v, list)
        else ids.get(v, v)
        if isinstance(v, str)
        else v
        for k, v in args.items()
    }
    args["user_google_email"] = ALICE
    out = str((await mcp.call_tool(tool, args)).content)
    assert SECRET not in out
    assert "failed" not in out.lower() and "signed-in" not in out
    if args.get("point_id") != env.bob_id and args.get("user_email") != BOB:
        assert env.bob_id not in out


async def test_search_refuses_other_projects_collections(env, mcp):
    out = await mcp.call_tool(
        "qdrant_search",
        {"query": "x", "collection": FOREIGN, "user_google_email": ALICE},
    )
    assert "Unknown collection" in str(out.content)


@pytest.mark.parametrize(
    "query,found",
    [
        ("gmail messages", True),
        ("service:gmail last week", True),
        ("service:gmail", True),
        ("drive files", False),
    ],
)
async def test_a_service_in_the_query_filters_by_service(env, mcp, query, found):
    out = await mcp.call_tool(
        "qdrant_search", {"query": query, "user_google_email": ALICE}
    )
    assert (env.alice_id in str(out.content)) is found


# -- identity ----------------------------------------------------------------


async def test_a_token_naming_a_user_wins_over_the_argument(monkeypatch):
    monkeypatch.setattr("auth.user_state.principal_email", lambda: ALICE)
    assert await resolve_history_user(BOB) == ALICE


async def test_a_token_without_an_email_is_refused(env, monkeypatch):
    monkeypatch.setattr("auth.user_state.principal_email", lambda: None)
    monkeypatch.setattr("auth.user_state.principal_id", lambda: "sub:github")
    with pytest.raises(TenantRequiredError):
        await resolve_history_user(BOB)


# -- resources ---------------------------------------------------------------


def _dump(result) -> str:
    return json.dumps(
        result if isinstance(result, dict) else result.model_dump(), default=str
    )


@pytest.mark.parametrize(
    "uri",
    [
        "qdrant://cache",
        f"qdrant://collection/{COLLECTION}/responses/recent",
        f"qdrant://collection/{COLLECTION}/ALICE",
        f"qdrant://collection/{COLLECTION}/BOB",
        f"qdrant://search/{COLLECTION}/mail",
        "qdrant://search/mail",
    ],
)
async def test_resources_show_only_own_history(env, uri):
    uri = uri.replace("ALICE", env.alice_id).replace("BOB", env.bob_id)
    out = _dump(await env.resources.handle_qdrant_resource(uri))
    assert SECRET not in out and BOB not in out
    if env.bob_id in uri:
        assert '"point_exists": false' in out
    else:
        assert env.alice_id in out

    env.who.email = None
    refused = _dump(await env.resources.handle_qdrant_resource(uri))
    assert "signed-in" in refused and env.alice_id not in refused.replace(uri, "")


async def test_collections_list_hides_other_projects(env):
    for uri in ("collections/list", f"collection/{COLLECTION}/info"):
        out = _dump(await env.resources.handle_qdrant_resource(f"qdrant://{uri}"))
        assert COLLECTION in out and FOREIGN not in out
    out = _dump(
        await env.resources.handle_qdrant_resource(f"qdrant://collection/{FOREIGN}/x")
    )
    assert "not found" in out and "elsewhere" not in out
