"""Indexing (and renaming) the videos already in the download directory."""

from __future__ import annotations

import json
import os
import tempfile
from unittest.mock import AsyncMock, MagicMock

import pytest

import library
from ytdl import DownloadQueue

TEMPLATE = '%(uploader_id,uploader,channel|sconosciuto)s/%(title)s.%(id)s.%(ext)s'
VID = 'dQw4w9WgXcQ'


def _write(path, content=b'x'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = 'w' if isinstance(content, str) else 'wb'
    with open(path, mode) as fh:
        fh.write(content)


def _info(**extra):
    data = {'id': VID, 'title': 'Never Gonna', 'uploader': 'Rick Astley',
            'uploader_id': '@RickAstleyYT', 'ext': 'webm', 'duration': 213,
            'webpage_url': f'https://www.youtube.com/watch?v={VID}'}
    data.update(extra)
    return json.dumps(data)


@pytest.fixture
def root():
    with tempfile.TemporaryDirectory() as tmp:
        yield os.path.realpath(tmp)


def _files(root):
    out = []
    for dirpath, _, names in os.walk(root):
        out += [os.path.relpath(os.path.join(dirpath, n), root) for n in names]
    return sorted(out)


class TestIdFromStem:
    def test_title_dot_id(self):
        assert library.id_from_stem(f'A title. With dots.{VID}') == (VID, 'A title. With dots')

    def test_yt_dlp_brackets(self):
        assert library.id_from_stem(f'A title [{VID}]') == (VID, 'A title')

    def test_bare_id(self):
        assert library.id_from_stem(VID) == (VID, VID)

    def test_unknown(self):
        assert library.id_from_stem('holiday') == (None, 'holiday')


class TestScan:
    def test_index_only_reads_metadata_and_moves_nothing(self, root):
        _write(f'{root}/Rick Astley/{VID}.mp4')
        _write(f'{root}/Rick Astley/{VID}.info.json', _info())
        result = library.scan(root)
        assert len(result.videos) == 1
        v = result.videos[0]
        assert (v.video_id, v.title, v.duration) == (VID, 'Never Gonna', 213)
        assert v.url == f'https://www.youtube.com/watch?v={VID}'
        assert v.moves == []

    def test_skips_partials_fragments_hidden_and_excluded(self, root):
        _write(f'{root}/a/{VID}.mp4.part')
        _write(f'{root}/a/{VID}.f137.mp4')
        _write(f'{root}/a/.hidden.mp4')
        _write(f'{root}/.metube/x.mp4')
        _write(f'{root}/state/y.mp4')
        _write(f'{root}/notes.txt')
        assert library.scan(root, exclude_dirs=[f'{root}/state']).videos == []

    def test_rename_moves_video_and_every_sidecar(self, root):
        for tail in ('webm', 'info.json', 'webp', 'tags.json', 'en.vtt', 'description'):
            _write(f'{root}/Rick Astley/{VID}.{tail}', _info() if tail == 'info.json' else b'x')
        _write(f'{root}/Rick Astley/other.mp4')
        result = library.scan(root, template=TEMPLATE)
        library.apply(result, root)
        assert _files(root) == sorted(
            [f'@RickAstleyYT/Never Gonna.{VID}.{t}'
             for t in ('webm', 'info.json', 'webp', 'tags.json', 'en.vtt', 'description')]
            + ['Rick Astley/other.mp4'])
        assert result.problems == []

    def test_already_in_place_is_left_alone(self, root):
        _write(f'{root}/@RickAstleyYT/Never Gonna.{VID}.webm')
        _write(f'{root}/@RickAstleyYT/Never Gonna.{VID}.info.json', _info())
        result = library.scan(root, template=TEMPLATE)
        assert result.moves == 0 and result.problems == []

    def test_without_metadata_the_folder_stays_the_creator(self, root):
        _write(f'{root}/SomeChannel/My clip.{VID}.mp4')
        result = library.scan(root, template=TEMPLATE)
        assert result.moves == 0  # already "<folder>/<title>.<ID>.<ext>"
        result = library.scan(root, template='%(uploader_id)s/%(id)s.%(ext)s')
        library.apply(result, root)
        assert _files(root) == [f'SomeChannel/{VID}.mp4']

    def test_unknown_title_is_not_moved(self, root):
        _write(f'{root}/SomeChannel/{VID}.mp4')
        _write(f'{root}/SomeChannel/{VID}.info.json', json.dumps({'id': VID}))
        result = library.scan(root, template=TEMPLATE)
        assert len(result.videos) == 1 and result.moves == 0

    def test_no_id_and_no_metadata_is_indexed_but_not_moved(self, root):
        _write(f'{root}/holiday.mp4')
        result = library.scan(root, template=TEMPLATE)
        assert len(result.videos) == 1 and result.moves == 0
        assert result.videos[0].url == 'library:holiday.mp4'

    def test_never_overwrites(self, root):
        _write(f'{root}/old/{VID}.webm', b'old')
        _write(f'{root}/old/{VID}.info.json', _info())
        _write(f'{root}/@RickAstleyYT/Never Gonna.{VID}.webm', b'already')
        result = library.scan(root, template=TEMPLATE)
        library.apply(result, root)
        assert os.path.exists(f'{root}/old/{VID}.webm')
        assert open(f'{root}/@RickAstleyYT/Never Gonna.{VID}.webm', 'rb').read() == b'already'
        assert 'already exists' in result.problems[0]['msg']

    def test_two_files_aiming_at_one_target_only_the_first_moves(self, root):
        _write(f'{root}/a/{VID}.webm')
        _write(f'{root}/a/{VID}.info.json', _info())
        _write(f'{root}/b/{VID}.webm')
        _write(f'{root}/b/{VID}.info.json', _info())
        result = library.scan(root, template=TEMPLATE)
        assert result.moves == 2 and len(result.problems) == 1

    def test_audio_copy_travels_with_the_video(self, root):
        _write(f'{root}/x/{VID}.m4a')
        _write(f'{root}/x/{VID}.mp4')
        _write(f'{root}/x/{VID}.info.json', _info())
        result = library.scan(root, template=TEMPLATE)
        assert len(result.videos) == 1
        assert result.videos[0].path.endswith(f'Never Gonna.{VID}.mp4')
        library.apply(result, root)
        assert f'@RickAstleyYT/Never Gonna.{VID}.m4a' in _files(root)

    def test_emptied_folder_is_removed(self, root):
        _write(f'{root}/Rick Astley/{VID}.webm')
        _write(f'{root}/Rick Astley/{VID}.info.json', _info())
        library.apply(library.scan(root, template=TEMPLATE), root)
        assert not os.path.exists(f'{root}/Rick Astley')

    def test_template_escaping_the_library_is_refused(self, root):
        _write(f'{root}/a/{VID}.webm')
        _write(f'{root}/a/{VID}.info.json', _info(uploader_id='..'))
        result = library.scan(root, template='%(uploader_id)s/../../%(id)s.%(ext)s')
        assert result.moves == 0 and result.problems


@pytest.fixture
def dq(root):
    with tempfile.TemporaryDirectory() as st:
        cfg = MagicMock()
        cfg.STATE_DIR = st
        cfg.DOWNLOAD_DIR = cfg.AUDIO_DOWNLOAD_DIR = cfg.TEMP_DIR = root
        cfg.MAX_CONCURRENT_DOWNLOADS = 3
        cfg.YTDL_OPTIONS = {}
        cfg.CUSTOM_DIRS = True
        cfg.OUTPUT_TEMPLATE = TEMPLATE
        notifier = MagicMock()
        notifier.library_indexed = AsyncMock()
        yield DownloadQueue(cfg, notifier)


class TestIndexLibrary:
    async def test_adds_finished_entries_with_tags(self, dq, root):
        _write(f'{root}/c/{VID}.webm', b'12345')
        _write(f'{root}/c/{VID}.info.json', _info())
        _write(f'{root}/c/{VID}.tags.json', json.dumps({'tags': ['musica']}))
        summary = await dq.index_library()
        assert (summary['added'], summary['moved']) == (1, 0)
        info = dq.done.get(f'https://www.youtube.com/watch?v={VID}').info
        assert (info.status, info.filename, info.size, info.title) == ('finished', f'c/{VID}.webm', 5, 'Never Gonna')
        assert info.tags == ['musica']
        dq.notifier.library_indexed.assert_awaited_once()

    async def test_second_scan_adds_nothing(self, dq, root):
        _write(f'{root}/c/{VID}.webm')
        await dq.index_library()
        summary = await dq.index_library()
        assert (summary['added'], summary['updated']) == (0, 0)

    async def test_rename_updates_an_existing_entry(self, dq, root):
        _write(f'{root}/c/{VID}.webm')
        _write(f'{root}/c/{VID}.info.json', _info())
        await dq.index_library()
        summary = await dq.index_library(rename=True)
        assert (summary['added'], summary['updated'], summary['moved']) == (0, 1, 1)
        info = dq.done.get(f'https://www.youtube.com/watch?v={VID}').info
        assert info.filename == f'@RickAstleyYT/Never Gonna.{VID}.webm'
        assert os.path.exists(os.path.join(root, info.filename))

    async def test_dry_run_touches_nothing(self, dq, root):
        _write(f'{root}/c/{VID}.webm')
        _write(f'{root}/c/{VID}.info.json', _info())
        summary = await dq.index_library(rename=True, dry_run=True)
        assert summary['moves'] == [{'from': f'c/{VID}.webm', 'to': f'@RickAstleyYT/Never Gonna.{VID}.webm'}]
        assert os.path.exists(f'{root}/c/{VID}.webm') and dq.done.empty()

    async def test_state_survives_a_restart(self, dq, root):
        _write(f'{root}/c/{VID}.webm')
        await dq.index_library()
        again = DownloadQueue(dq.config, dq.notifier)
        assert again.done.exists(f'https://www.youtube.com/watch?v={VID}')

    async def test_two_copies_of_one_video_give_one_entry(self, dq, root):
        _write(f'{root}/a/{VID}.webm')
        _write(f'{root}/a/{VID}.tags.json', json.dumps({'tags': ['primo']}))
        _write(f'{root}/b/{VID}.mp4')
        summary = await dq.index_library()
        assert summary['added'] == 1
        assert dq.done.get(f'https://www.youtube.com/watch?v={VID}').info.filename == f'a/{VID}.webm'
        assert 'same video' in summary['problems'][0]['msg']

    async def test_indexed_videos_take_their_place_by_date(self, dq, root):
        _write(f'{root}/c/new.{VID}.webm')
        os.utime(f'{root}/c/new.{VID}.webm', (2_000_000_000, 2_000_000_000))
        _write(f'{root}/c/old.AAAAAAAAAAA.webm')
        os.utime(f'{root}/c/old.AAAAAAAAAAA.webm', (1_000_000_000, 1_000_000_000))
        await dq.index_library()
        assert [k.rsplit('=', 1)[1] for k, _ in dq.done.items()] == ['AAAAAAAAAAA', VID]

    async def test_wait_queues_behind_a_running_scan(self, dq, root):
        import asyncio
        _write(f'{root}/c/{VID}.webm')
        async with dq._library_lock:
            refused = await dq.index_library()
            waiting = asyncio.ensure_future(dq.index_library(wait=True))
            await asyncio.sleep(0.05)
            assert not waiting.done()
        assert refused['status'] == 'error'
        assert (await waiting)['added'] == 1

    async def test_rename_waits_for_running_downloads(self, dq, root):
        dq.active_downloads.add(object())
        summary = await dq.index_library(rename=True)
        assert summary['status'] == 'error'
