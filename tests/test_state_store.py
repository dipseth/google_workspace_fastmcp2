"""Where the disk session-state store keeps its files."""

from types import SimpleNamespace

import pytest

from middleware.state_store import build_state_store

COLLECTION = "fastmcp_state"


@pytest.fixture
def cwd(monkeypatch, tmp_path):
    path = tmp_path / "cwd"
    path.mkdir()
    monkeypatch.chdir(path)
    return path


def _settings(tmp_path, state_dir=""):
    return SimpleNamespace(
        fastmcp_state_store="disk",
        fastmcp_state_dir=state_dir,
        credentials_dir=str(tmp_path / "credentials"),
    )


async def _put(settings, value):
    store, kind = build_state_store(settings)
    assert kind == "disk"
    await store.put(key="k", value={"v": value}, collection=COLLECTION)


async def _get(settings):
    store, _ = build_state_store(settings)
    return await store.get(key="k", collection=COLLECTION)


async def test_state_goes_under_the_credentials_dir(cwd, tmp_path):
    await _put(_settings(tmp_path), 1)
    assert list(cwd.iterdir()) == []
    assert (tmp_path / "credentials/fastmcp-state" / COLLECTION).is_dir()


async def test_state_left_in_the_working_directory_is_moved(cwd, tmp_path):
    await _put(_settings(tmp_path, state_dir="."), "old")  # what 3.7.0 did
    assert (cwd / COLLECTION).is_dir()

    assert await _get(_settings(tmp_path)) == {"v": "old"}
    assert list(cwd.iterdir()) == []


async def test_newer_state_is_not_overwritten(cwd, tmp_path):
    await _put(_settings(tmp_path), "new")
    await _put(_settings(tmp_path, state_dir="."), "old")
    assert await _get(_settings(tmp_path)) == {"v": "new"}
    assert (cwd / COLLECTION).is_dir()


async def test_an_unrelated_folder_is_left_alone(cwd, tmp_path):
    (cwd / COLLECTION).mkdir()
    build_state_store(_settings(tmp_path))
    assert (cwd / COLLECTION).is_dir()
