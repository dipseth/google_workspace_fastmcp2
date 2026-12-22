"""A tool that failed is reported, recorded and counted as failed."""

import asyncio
import base64
import gzip
import json
from types import SimpleNamespace

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from middleware.qdrant_core.storage import read_stored_record, record_failed
from middleware.tool_outcome import ToolOutcomeMiddleware, failure_message


@pytest.mark.parametrize(
    "answer, expected",
    [
        ({"success": False, "error": "no access"}, "no access"),
        ({"success": False, "message": "nothing sent"}, "nothing sent"),
        ({"events": [], "count": 0, "error": "404"}, "404"),
        ({"status": "error", "message": "denied"}, "denied"),
        ({"success": False, "error": "User declined", "cancelled": True}, None),
        ({"result": "❌ Drive API error: 404"}, "❌ Drive API error: 404"),
        ('{"success": false, "error": "x"}', "x"),
        ([{"type": "text", "text": '{"events": [], "error": "404"}'}], "404"),
        # Not failures
        ({"success": True, "error": "a warning"}, None),
        ({"events": [{"id": "1"}], "error": "page 2 failed"}, None),
        ({"authenticated": False, "error": None}, None),
        ({"success": False, "successfulMoves": 2, "failedMoves": 1}, None),
        ({"success": False, "eventsCreated": [{"id": "1"}]}, None),
        ("Subject: ❌ is in the text, not in front", None),
        ({"status": "confirmed"}, None),
        (None, None),
    ],
)
def test_failure_message(answer, expected):
    assert failure_message(answer) == expected


@pytest.fixture
def server():
    mcp = FastMCP("t")
    mcp.add_middleware(ToolOutcomeMiddleware())

    @mcp.tool
    def soft_failure() -> dict:
        return {"success": False, "error": "no access", "hint": "ask the owner"}

    @mcp.tool
    def text_failure() -> str:
        return "❌ Drive API error: 404"

    @mcp.tool
    def works() -> dict:
        return {"success": True, "error": None}

    return mcp


async def test_client_sees_an_error_and_keeps_the_details(server):
    async with Client(server) as client:
        out = await client.call_tool("soft_failure", {}, raise_on_error=False)
        assert out.is_error
        assert out.structured_content["hint"] == "ask the owner"
        assert (
            await client.call_tool("text_failure", {}, raise_on_error=False)
        ).is_error
        assert not (await client.call_tool("works", {})).is_error


async def test_code_mode_block_stops_at_a_failed_call(server):
    from tools.code_mode import setup_code_mode

    setup_code_mode(server)

    async def run(client, code):
        return await client.call_tool("execute", {"code": code}, raise_on_error=False)

    async with Client(server) as client:
        out = await run(client, "return await call_tool('soft_failure', {})")
        assert out.is_error
        assert "no access" in out.content[0].text
        assert "ask the owner" in out.content[0].text

        out = await run(
            client,
            "try:\n    await call_tool('text_failure', {})\n"
            "except Exception as e:\n    return 'carried on: ' + str(e)",
        )
        assert not out.is_error
        assert out.content[0].text.startswith("carried on: ")


def _gz(record):
    return (
        "base64:"
        + base64.b64encode(gzip.compress(json.dumps(record).encode())).decode()
    )


FAILED = {"response": [{"type": "text", "text": '{"success": false, "error": "x"}'}]}


@pytest.mark.parametrize(
    "payload",
    [
        {"response_data": FAILED, "data": None},
        {"compressed": True, "compressed_data": _gz(FAILED), "data": None},
        {"data": json.dumps(FAILED)},
        {"response_data": {"response": "fine"}, "is_error": True},
    ],
)
def test_failures_are_found_in_every_stored_format(payload):
    assert record_failed(payload, read_stored_record(payload))


def test_the_stored_flag_wins_and_junk_is_not_a_failure():
    assert not record_failed({"is_error": False}, FAILED)
    for junk in ({}, {"compressed": True, "compressed_data": "base64:AAAA"}):
        assert read_stored_record(junk) is None
        assert not record_failed(junk, None)


async def test_a_raised_error_is_recorded(monkeypatch):
    from middleware.qdrant_middleware import QdrantUnifiedMiddleware

    stored = []

    async def _store(**kwargs):
        stored.append(kwargs)

    tasks = []
    middleware = SimpleNamespace(
        client_manager=SimpleNamespace(
            is_initialized=True, is_available=True, _track_task=tasks.append
        ),
        storage_manager=SimpleNamespace(_store_response_with_params=_store),
        _tool_relationship_graph=None,
    )
    middleware._record_call = QdrantUnifiedMiddleware._record_call.__get__(middleware)
    context = SimpleNamespace(message=SimpleNamespace(name="boom", arguments={}))

    async def _fails(_):
        raise ToolError("quota exceeded")

    with pytest.raises(ToolError):
        await QdrantUnifiedMiddleware.on_call_tool(middleware, context, _fails)
    await asyncio.gather(*tasks)
    assert [(s["is_error"], s["response"]) for s in stored] == [
        (True, {"error": "quota exceeded"})
    ]
