"""Manual upload sorting into <creator>/<ID>.<ext>, and download sidecars."""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

import main
import uploads
from ytdl import _apply_sidecar_options, _sidecar_paths


@pytest.mark.parametrize("name, expected", [
    ("MrBeast.dQw4w9WgXcQ.mp4", "MrBeast/dQw4w9WgXcQ.mp4"),
    ("MrBeast.dQw4w9WgXcQ.info.json", "MrBeast/dQw4w9WgXcQ.info.json"),
    ("MrBeast.dQw4w9WgXcQ.en.vtt", "MrBeast/dQw4w9WgXcQ.en.vtt"),
    ("MrBeast.dQw4w9WgXcQ.description", "MrBeast/dQw4w9WgXcQ.description"),
    ("Mr.Beast.dQw4w9WgXcQ.webm", "Mr.Beast/dQw4w9WgXcQ.webm"),
    ("Some Channel.a-b_c1234567.mkv", "Some Channel/a-b_c1234567.mkv"),
    # Non-YouTube ID, accepted for library extensions only.
    ("vimeouser.123456789.mp4", "vimeouser/123456789.mp4"),
])
def test_parse_sorts_creator_id(name, expected):
    dest, was_sorted = uploads.plan_destination(name)
    assert (dest, was_sorted) == (expected, True)


@pytest.mark.parametrize("name", [
    "My Video.mp4", "report.final.pdf", ".hidden.dQw4w9WgXcQ.mp4", "noext",
])
def test_parse_leaves_other_names(name):
    assert uploads.parse_creator_id(name) is None


def test_folder_upload_sorts_by_name_regardless_of_folder():
    assert uploads.plan_destination("Archive/old/Creator.dQw4w9WgXcQ.mp4") == ("Creator/dQw4w9WgXcQ.mp4", True)


def test_existing_library_layout_keeps_creator_folder():
    assert uploads.plan_destination("backup/Creator/dQw4w9WgXcQ.mp4") == ("Creator/dQw4w9WgXcQ.mp4", True)


def test_unrecognised_folder_upload_keeps_relative_path():
    assert uploads.plan_destination("Holidays/day 1.mp4") == ("Holidays/day 1.mp4", False)


@pytest.mark.parametrize("name", ["../etc/passwd", "a/../../x.mp4", "", "/"])
def test_traversal_and_empty_rejected(name):
    with pytest.raises(uploads.UploadPathError):
        uploads.plan_destination(name)


def test_resolve_target_refuses_state_dir(tmp_path):
    state = tmp_path / ".metube"
    state.mkdir()
    with pytest.raises(uploads.UploadPathError):
        uploads.resolve_target(str(tmp_path), ".metube/queue", forbidden_dir=str(state))


def test_resolve_target_refuses_symlink_escape(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    base = tmp_path / "dl"
    base.mkdir()
    (base / "link").symlink_to(outside)
    with pytest.raises(uploads.UploadPathError):
        uploads.resolve_target(str(base), "link/x.mp4")


def _upload_app(base, **kwargs):
    async def handler(request):
        results = await uploads.handle_upload(await request.multipart(), str(base), **kwargs)
        return web.json_response(results)
    app = web.Application()
    app.router.add_post("/upload", handler)
    return app


def _form(*files, overwrite=False):
    form = FormData()
    if overwrite:
        form.add_field("overwrite", "true")
    for path, content in files:
        form.add_field("path", path)
        form.add_field("files", content, filename=path.rsplit("/", 1)[-1])
    return form


async def test_handle_upload_writes_sorted_files(tmp_path):
    async with TestClient(TestServer(_upload_app(tmp_path))) as client:
        resp = await client.post("/upload", data=_form(
            ("Creator.dQw4w9WgXcQ.mp4", b"video"),
            ("folder/Creator.dQw4w9WgXcQ.info.json", b"{}"),
            ("folder/.DS_Store", b"junk"),
        ))
        results = await resp.json()
    assert [r["status"] for r in results] == ["ok", "ok", "skipped"]
    assert (tmp_path / "Creator" / "dQw4w9WgXcQ.mp4").read_bytes() == b"video"
    assert (tmp_path / "Creator" / "dQw4w9WgXcQ.info.json").read_bytes() == b"{}"
    assert not any(p.name.endswith(uploads.PART_SUFFIX) for p in tmp_path.rglob("*"))


async def test_handle_upload_does_not_overwrite_unless_asked(tmp_path):
    (tmp_path / "Creator").mkdir()
    (tmp_path / "Creator" / "dQw4w9WgXcQ.mp4").write_bytes(b"old")
    async with TestClient(TestServer(_upload_app(tmp_path))) as client:
        resp = await client.post("/upload", data=_form(("Creator.dQw4w9WgXcQ.mp4", b"new")))
        assert (await resp.json())[0]["status"] == "exists"
        assert (tmp_path / "Creator" / "dQw4w9WgXcQ.mp4").read_bytes() == b"old"
        resp = await client.post("/upload", data=_form(("Creator.dQw4w9WgXcQ.mp4", b"new"), overwrite=True))
        assert (await resp.json())[0]["status"] == "ok"
    assert (tmp_path / "Creator" / "dQw4w9WgXcQ.mp4").read_bytes() == b"new"


async def test_handle_upload_enforces_max_size(tmp_path):
    async with TestClient(TestServer(_upload_app(tmp_path, max_size=3))) as client:
        resp = await client.post("/upload", data=_form(("Creator.dQw4w9WgXcQ.mp4", b"toolong")))
        assert (await resp.json())[0]["status"] == "error"
    assert not (tmp_path / "Creator" / "dQw4w9WgXcQ.mp4").exists()
    assert not any(p.name.endswith(uploads.PART_SUFFIX) for p in tmp_path.rglob("*"))


async def test_upload_route(tmp_path, monkeypatch):
    monkeypatch.setattr(main.config, "DOWNLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(main.config, "STATE_DIR", str(tmp_path / ".metube"))
    app = web.Application(middlewares=[main.cross_origin_guard])
    app.router.add_post("/upload", main.upload_files)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/upload", data=_form(("Creator.dQw4w9WgXcQ.mp4", b"v")))
        body = await resp.json(content_type=None)
        assert resp.status == 200 and body["status"] == "ok" and body["saved"] == 1
        monkeypatch.setattr(main.config, "UPLOAD_ENABLED", False)
        resp = await client.post("/upload", data=_form(("Creator.dQw4w9WgXcQ.mp4", b"v")))
        assert resp.status == 403
        monkeypatch.setattr(main.config, "UPLOAD_ENABLED", True)
        cross_site = await client.post(
            "/upload", data=_form(("Creator.dQw4w9WgXcQ.webm", b"v")),
            headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
        assert cross_site.status == 403
    assert not (tmp_path / "Creator" / "dQw4w9WgXcQ.webm").exists()
    assert (tmp_path / "Creator" / "dQw4w9WgXcQ.mp4").exists()


def test_default_templates_use_creator_and_id():
    for key in ("OUTPUT_TEMPLATE", "OUTPUT_TEMPLATE_PLAYLIST", "OUTPUT_TEMPLATE_CHANNEL"):
        assert main.Config._DEFAULTS[key] == "%(uploader,channel,uploader_id|Unknown)s/%(id)s.%(ext)s"


def test_sidecar_options_respect_user_values():
    opts = {"writethumbnail": False}
    _apply_sidecar_options(opts, ["infojson", "thumbnail"], "video")
    assert opts == {"writethumbnail": False, "writeinfojson": True}
    thumb_only = {}
    _apply_sidecar_options(thumb_only, ["infojson"], "thumbnail")
    assert thumb_only == {}


def test_sidecar_paths_spare_shared_sidecars(tmp_path):
    video = tmp_path / "ID123456789.mp4"
    for name in ("ID123456789.mp4", "ID123456789.info.json", "ID123456789.webp"):
        (tmp_path / name).write_bytes(b"x")
    assert sorted(os.path.basename(p) for p in _sidecar_paths(str(video))) == [
        "ID123456789.info.json", "ID123456789.webp"]
    (tmp_path / "ID123456789.mp3").write_bytes(b"x")
    assert _sidecar_paths(str(video)) == []


class _Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_upload_progress_reports_title_percent_speed_and_throttles():
    clock, seen = _Clock(), []
    p = uploads.UploadProgress(1000, seen.append, interval=0.5, clock=clock)
    p.file_started("dir/Creator.dQw4w9WgXcQ.mp4")
    assert seen[-1]["title"] == "Creator.dQw4w9WgXcQ.mp4" and seen[-1]["files"] == 1
    clock.t += 1
    p.received(250)
    assert seen[-1]["percent"] == 25.0 and seen[-1]["speed"] == 250.0 and seen[-1]["eta"] == 3.0
    count = len(seen)
    clock.t += 0.1
    p.received(250)
    assert len(seen) == count  # throttled
    p.file_started("second.mp4")
    assert seen[-1]["title"] == "2 files: Creator.dQw4w9WgXcQ.mp4, …"
    p.finish()
    assert seen[-1]["done"] is True


def test_upload_progress_without_a_length_has_no_percent():
    seen = []
    p = uploads.UploadProgress(None, seen.append)
    p.file_started("a.mp4")
    p.received(10)
    assert seen[-1]["percent"] is None and seen[-1]["eta"] is None


async def test_upload_route_broadcasts_progress_to_every_page(tmp_path, monkeypatch):
    monkeypatch.setattr(main.config, "DOWNLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(main.config, "STATE_DIR", str(tmp_path / ".metube"))
    events = []

    async def emit(event, data, **kwargs):
        events.append((event, json.loads(data)))

    monkeypatch.setattr(main.sio, "emit", emit)
    app = web.Application()
    app.router.add_post("/upload", main.upload_files)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/upload", data=_form(("Creator.dQw4w9WgXcQ.mp4", b"v" * 4096)))
        assert resp.status == 200
        await asyncio.sleep(0.05)
    names = [e for e, _ in events if e.startswith("upload")]
    assert names[0] == "upload_progress" and names[-1] == "upload_done"
    assert events[-1][1]["title"] == "Creator.dQw4w9WgXcQ.mp4"
    assert main._active_uploads == {}
