"""Small defects from a user's assessment of the server, one test each."""

from types import SimpleNamespace

import pytest
from fastmcp import FastMCP


def _pages(key, *pages):
    """A fake `list`/`search` that serves ``pages`` by token and logs its calls."""
    calls = []

    def _request(**kwargs):
        calls.append(kwargs)
        token = kwargs.get("pageToken") or kwargs.get("body", {}).get("pageToken")
        index = int(token or 0)
        response = {key: pages[index]}
        if index + 1 < len(pages):
            response["nextPageToken"] = str(index + 1)
        return SimpleNamespace(execute=lambda: response)

    return _request, calls


@pytest.fixture
def photos(monkeypatch):
    from photos import photos_tools

    albums, _ = _pages("albums", [], [{"id": "1", "title": "Trip"}], [{"id": "2"}])
    items, _ = _pages("mediaItems", [], [{"id": "a"}, {"id": "b"}])
    service = SimpleNamespace(
        albums=lambda: SimpleNamespace(list=albums),
        mediaItems=lambda: SimpleNamespace(search=items),
    )

    async def _service(_):
        return service

    monkeypatch.setattr(photos_tools, "_get_photos_service_with_fallback", _service)
    mcp = FastMCP("t")
    photos_tools.setup_photos_tools(mcp)
    return mcp


async def test_albums_and_photos_are_read_past_an_empty_first_page(photos):
    async def ids(tool, field, **args):
        out = await photos.call_tool(
            tool, {"user_google_email": "u@example.com", **args}
        )
        return [x["id"] for x in out.structured_content[field]]

    assert await ids("list_photos_albums", "albums", max_results=1) == ["1"]
    assert await ids("list_photos_albums", "albums") == ["1", "2"]
    assert await ids("list_album_photos", "photos", album_id="1") == ["a", "b"]
    assert await ids("search_photos", "photos", max_results=1) == ["a"]


async def test_photo_search_asks_for_full_pages(monkeypatch):
    from photos.optimized_client import OptimizedPhotosClient

    search, calls = _pages("mediaItems", [{"id": "a"}], [{"id": "b"}], [{"id": "c"}])
    client = OptimizedPhotosClient(
        SimpleNamespace(mediaItems=lambda: SimpleNamespace(search=search))
    )
    out = await client.search_media_items(max_items=2)
    assert [i["id"] for i in out["mediaItems"]] == ["a", "b"]
    assert [c["body"]["pageSize"] for c in calls] == [100, 100]


@pytest.mark.parametrize(
    "value, expected",
    [
        ("#FF0000", {"red": 1.0, "green": 0.0, "blue": 0.0}),
        ("#0f0", {"red": 0.0, "green": 1.0, "blue": 0.0}),
        ('{"red": 0.5}', {"red": 0.5}),
        ({"blue": 1}, {"blue": 1}),
    ],
)
def test_sheet_colors(value, expected):
    from sheets.sheets_tools import _parse_color

    assert _parse_color(value, "text_color") == expected


def test_a_bad_sheet_color_is_refused():
    from sheets.sheets_tools import _parse_color

    with pytest.raises(ValueError):
        _parse_color("#12", "text_color")


def test_macro_usage_examples_can_be_pasted(tmp_path):
    from middleware.template_core.macro_manager import MacroManager

    (tmp_path / "card.j2").write_text(
        "{# MACRO USAGE EXAMPLE:\n"
        "{{ card({'color': '#fff', 'items': [{'a': 1}]}) }}\n#}\n"
        "{% macro card(data) %}x{% endmacro %}"
    )
    jinja = SimpleNamespace(get_environment=lambda: True)
    manager = MacroManager(templates_dir=tmp_path, jinja_env_manager=jinja)
    manager.scan_and_register_macros()
    example = manager.get_macro_registry()["card"]["usage_example"]
    assert example == "{{ card({'color': '#fff', 'items': [{'a': 1}]}) }}"


async def test_health_check_reports_the_real_version():
    from importlib.metadata import version

    from tools.server_tools import _server_version

    assert _server_version() == version("google-workspace-unlimited")


async def test_a_new_form_is_named_after_its_title(monkeypatch):
    from forms import forms_tools

    bodies = []

    def _create(body):
        bodies.append(body)
        raise RuntimeError("stop here")

    async def _service(_):
        return SimpleNamespace(forms=lambda: SimpleNamespace(create=_create))

    monkeypatch.setattr(forms_tools, "_get_forms_service_with_fallback", _service)
    mcp = FastMCP("t")
    forms_tools.setup_forms_tools(mcp)
    await mcp.call_tool("create_form", {"title": "RSVP"})
    assert bodies == [{"info": {"title": "RSVP", "documentTitle": "RSVP"}}]


def test_email_styling_reaches_the_html():
    from gmail.compose import _build_email_spec_from_dsl
    from gmail.email_wrapper_api import get_email_symbols, parse_email_dsl

    s = get_email_symbols()
    dsl = (
        f"{s['EmailSpec']}[{s['HeroBlock']}, {s['ColumnsBlock']}"
        f"[{s['Column']}[{s['TextBlock']}], {s['Column']}[{s['TextBlock']}]]]"
    )
    spec = _build_email_spec_from_dsl(
        parse_email_dsl(dsl),
        {
            "subject": "Hi",
            "theme": {"bg_color": "#111111", "card_bg_color": "#222222"},
            "HeroBlock": {
                "title": "Hello",
                "background_image_url": "https://example.com/bg.png?a=1&b=2",
            },
            "ColumnsBlock": {"background_color": "#333333", "padding": "7px"},
            "Column": {
                "_items": [{"background_color": "#444444"}, {"width": "40%"}],
            },
            "TextBlock": {"_items": [{"text": "one"}, {"text": "two"}]},
        },
        dsl,
    )
    result = spec.render()
    assert result.success, result.diagnostics
    for expected in ("#111111", "#222222", "#333333", "#444444", "7px", "bg.png"):
        assert expected in result.html, expected
