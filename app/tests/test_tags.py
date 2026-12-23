"""Tags sidecars (<stem>.tags.json) and the /tags API."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import main
import tags


def test_normalize_dedupes_and_trims():
    assert tags.normalize_tags(["  Music ", "music", "to   watch", ""]) == ["Music", "to watch"]
    assert tags.normalize_tags("a, b,a") == ["a", "b"]
    with pytest.raises(tags.TagError):
        tags.normalize_tags([1])
    with pytest.raises(tags.TagError):
        tags.normalize_tags(["x" * 101])


def test_apply_modes():
    assert tags.apply_mode(["a", "b"], ["c"], "set") == ["c"]
    assert tags.apply_mode(["a", "b"], ["B", "c"], "add") == ["a", "b", "c"]
    assert tags.apply_mode(["a", "b"], ["A"], "remove") == ["b"]
    with pytest.raises(tags.TagError):
        tags.apply_mode([], [], "nope")


def test_sidecar_roundtrip_and_removal(tmp_path):
    media = tmp_path / "Creator" / "dQw4w9WgXcQ.mp4"
    media.parent.mkdir()
    media.write_bytes(b"v")
    tags.write_tags(str(media), ["a", "b"])
    sidecar = tmp_path / "Creator" / "dQw4w9WgXcQ.tags.json"
    assert json.loads(sidecar.read_text())["tags"] == ["a", "b"]
    assert tags.read_tags(str(media)) == ["a", "b"]
    tags.write_tags(str(media), [])
    assert not sidecar.exists()
    assert tags.read_tags(str(media)) == []


def test_index_finds_media(tmp_path):
    (tmp_path / "C").mkdir()
    (tmp_path / "C" / "dQw4w9WgXcQ.mp4").write_bytes(b"v")
    (tmp_path / "C" / "dQw4w9WgXcQ.info.json").write_text("{}")
    tags.write_tags(str(tmp_path / "C" / "dQw4w9WgXcQ.mp4"), ["x"])
    (tmp_path / ".metube").mkdir()
    (tmp_path / ".metube" / "z.tags.json").write_text('{"tags": ["hidden"]}')
    files = tags.index([str(tmp_path)], exclude_dirs=[str(tmp_path / ".metube")])
    assert files == [{"root": str(tmp_path), "path": "C/dQw4w9WgXcQ.mp4",
                      "sidecar": "C/dQw4w9WgXcQ.tags.json", "tags": ["x"]}]


def _tags_app():
    app = web.Application(middlewares=[main.cross_origin_guard])
    app.router.add_get("/tags", main.get_tags)
    app.router.add_post("/tags", main.post_tags)
    app.router.add_get("/tags/index", main.tags_index)
    return app


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(main.config, "DOWNLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(main.config, "AUDIO_DOWNLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(main.config, "STATE_DIR", str(tmp_path / ".metube"))
    (tmp_path / "Creator").mkdir()
    (tmp_path / "Creator" / "dQw4w9WgXcQ.mp4").write_bytes(b"v")
    d = MagicMock()
    d.get_tags = MagicMock(side_effect=lambda *a, **k: [])
    d.set_tags = AsyncMock(side_effect=lambda *a, **k: [])
    monkeypatch.setattr(main, "dqueue", d)
    return tmp_path


async def test_path_tags_api(library):
    async with TestClient(TestServer(_tags_app())) as client:
        resp = await client.post("/tags", json={"paths": ["Creator/dQw4w9WgXcQ.mp4"], "tags": ["a", "b"]})
        assert (await resp.json())["status"] == "ok"
        resp = await client.post("/tags", json={"paths": ["Creator/dQw4w9WgXcQ.mp4"], "tags": ["c"], "mode": "add"})
        assert (await resp.json())["results"][0]["tags"] == ["a", "b", "c"]
        resp = await client.get("/tags", params={"path": "Creator/dQw4w9WgXcQ.mp4"})
        assert (await resp.json())["items"][0]["tags"] == ["a", "b", "c"]
        resp = await client.get("/tags/index")
        body = await resp.json()
        assert body["tags"] == {"a": 1, "b": 1, "c": 1}
        assert body["files"][0]["path"] == "Creator/dQw4w9WgXcQ.mp4"


async def test_path_tags_refuse_escape_and_missing(library):
    async with TestClient(TestServer(_tags_app())) as client:
        for bad in ("../etc/passwd", "Creator/missing.mp4", ".metube/queue"):
            resp = await client.post("/tags", json={"paths": [bad], "tags": ["a"]})
            assert (await resp.json())["results"][0]["status"] == "error", bad
        resp = await client.post("/tags", json={"paths": ["Creator/dQw4w9WgXcQ.mp4"], "tags": ["a"], "mode": "x"})
        assert resp.status == 400
        resp = await client.post("/tags", json={"tags": ["a"]})
        assert resp.status == 400
        resp = await client.post("/tags", json={"paths": ["Creator/dQw4w9WgXcQ.mp4"], "tags": ["a"]},
                                 headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
        assert resp.status == 403


async def test_queue_set_tags_writes_sidecar_and_notifies(tmp_path):
    from ytdl import DownloadQueue
    media = tmp_path / "Creator" / "dQw4w9WgXcQ.mp4"
    media.parent.mkdir()
    media.write_bytes(b"v")
    info = SimpleNamespace(filename="Creator/dQw4w9WgXcQ.mp4", status="finished",
                           download_type="video", folder="", tags=[])
    dl = SimpleNamespace(info=info)
    dq = DownloadQueue.__new__(DownloadQueue)
    dq.done = MagicMock()
    dq.done.exists = MagicMock(side_effect=lambda k: k == "u1")
    dq.done.get = MagicMock(return_value=dl)
    dq.done.put = AsyncMock()
    dq.notifier = MagicMock()
    dq.notifier.tags_updated = AsyncMock()
    dq._DownloadQueue__calc_download_path = lambda t, f: (str(tmp_path), None)
    results = await dq.set_tags(["u1", "nope"], ["x"], "set")
    assert [r["status"] for r in results] == ["ok", "error"]
    assert tags.read_tags(str(media)) == ["x"]
    assert info.tags == ["x"]
    dq.notifier.tags_updated.assert_awaited_once_with([{"id": "u1", "tags": ["x"]}])
    assert dq.get_tags(["u1"])[0]["tags"] == ["x"]
