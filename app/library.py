"""Index videos that are already in the download directory.

A library built before Kill-Tube (or filled by hand) has files the completed
list knows nothing about. The scan walks the download directory, reads each
video's ``.info.json`` when there is one, and describes every video so the
queue can add it as a finished download.

With *rename* on, each video and its sidecars (``.info.json``, thumbnail,
``.tags.json``, subtitles...) are moved to the path the output template gives
for that video, the same path a fresh download would get. Files already in
place are left alone, so a second scan changes nothing. A target that already
exists is never overwritten: that video stays where it is and is reported.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field

log = logging.getLogger('library')

VIDEO_EXTENSIONS = frozenset({
    'mp4', 'mkv', 'webm', 'mov', 'avi', 'flv', 'm4v', 'ts', '3gp', 'wmv', 'mpg', 'mpeg',
})
AUDIO_EXTENSIONS = frozenset({
    'mp3', 'm4a', 'opus', 'ogg', 'oga', 'flac', 'wav', 'aac', 'alac', 'wma',
})
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS

# What can follow "<stem>." in a sidecar's name.
_SIDECAR_TAILS = frozenset({
    'info.json', 'tags.json', 'description', 'webp', 'jpg', 'jpeg', 'png',
    'live_chat.json', 'nfo', 'annotations.xml',
})
_SUBTITLE_TAIL_RE = re.compile(
    r'^(?:[A-Za-z0-9_-]+\.)?(?:vtt|srt|ass|ssa|lrc|ttml|json3|srv[123])$')
# Leftovers of an unfinished or unmerged download, never a library video.
_PARTIAL_SUFFIXES = ('.part', '.ytdl', '.temp', '.metube-upload')
_FORMAT_FRAGMENT_RE = re.compile(r'\.f\d+$')
_YOUTUBE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{11}$')
# yt-dlp's own default naming: "Title [ID]".
_BRACKET_ID_RE = re.compile(r'^(?P<title>.*?)\s*\[(?P<id>[A-Za-z0-9_-]{11})\]$')


@dataclass
class LibraryVideo:
    """One video found by the scan, after its planned move."""
    path: str                    # absolute path once the moves are applied
    old_path: str                # absolute path before
    video_id: str | None
    title: str
    url: str
    duration: float | None = None
    moves: list[tuple[str, str]] = field(default_factory=list)
    # Other media files of the same video (an audio copy next to the video).
    companions: list[str] = field(default_factory=list)

    @property
    def ext(self) -> str:
        return self.path.rsplit('.', 1)[-1].lower()


@dataclass
class ScanResult:
    videos: list[LibraryVideo] = field(default_factory=list)
    problems: list[dict] = field(default_factory=list)

    @property
    def moves(self) -> int:
        return sum(len(v.moves) for v in self.videos)


def _is_within(base: str, target: str) -> bool:
    try:
        return os.path.commonpath([base, target]) == base
    except ValueError:
        return False


def _split_media(name: str) -> tuple[str, str] | None:
    """``(stem, ext)`` of a library media file name, or None."""
    if name.startswith('.') or name.endswith(_PARTIAL_SUFFIXES) or '.' not in name:
        return None
    stem, ext = name.rsplit('.', 1)
    if ext.lower() not in MEDIA_EXTENSIONS or not stem or _FORMAT_FRAGMENT_RE.search(stem):
        return None
    return stem, ext


def is_sidecar_tail(tail: str) -> bool:
    return tail.lower() in _SIDECAR_TAILS or bool(_SUBTITLE_TAIL_RE.match(tail))


def id_from_stem(stem: str) -> tuple[str | None, str]:
    """Guess ``(video ID, title)`` from a file name without metadata.

    Understands "Title.ID", "Title [ID]" and a bare "ID".
    """
    match = _BRACKET_ID_RE.match(stem)
    if match:
        return match.group('id'), match.group('title') or match.group('id')
    if _YOUTUBE_ID_RE.match(stem):
        return stem, stem
    if '.' in stem:
        title, last = stem.rsplit('.', 1)
        if _YOUTUBE_ID_RE.match(last) and title:
            return last, title
    return None, stem


def _read_info(path: str) -> dict | None:
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _source_url(info: dict | None, video_id: str | None, relpath: str) -> str:
    """The completed list keys downloads by URL; a video without one gets a
    stable key of its own."""
    if info:
        for key in ('webpage_url', 'original_url', 'url'):
            value = info.get(key)
            if isinstance(value, str) and value.startswith(('http://', 'https://')):
                return value
    if video_id and _YOUTUBE_ID_RE.match(video_id):
        return f'https://www.youtube.com/watch?v={video_id}'
    return f'library:{relpath}'


class Renamer:
    """Computes where the output template puts a video."""

    def __init__(self, template: str, ytdl_params: dict | None = None):
        import yt_dlp

        params = {
            key: value for key, value in (ytdl_params or {}).items()
            if key in ('restrictfilenames', 'windowsfilenames', 'trim_file_name')
        }
        params.update(quiet=True, no_warnings=True, outtmpl={'default': template})
        self._ydl = yt_dlp.YoutubeDL(params)

    def relpath(self, info: dict) -> str | None:
        try:
            name = self._ydl.prepare_filename(info)
        except Exception as exc:  # a broken info.json must not stop the scan
            log.warning('cannot apply the output template to "%s": %r', info.get('id'), exc)
            return None
        if not name or os.path.isabs(name):
            return None
        return os.path.normpath(name)


def _template_info(info: dict | None, video_id: str | None, title: str,
                   folder: str | None, ext: str) -> dict | None:
    if info:
        data = dict(info)
    elif video_id:
        # No metadata: the folder the file sits in is the best guess for the
        # creator, so a template keyed on any creator field keeps it there.
        data = {'id': video_id, 'title': title}
        if folder:
            data.update(uploader=folder, uploader_id=folder, channel=folder)
    else:
        return None
    data['ext'] = ext
    # Fields a past download recorded about its own file, which would
    # otherwise leak into the template ("%(filepath)s", "%(_filename)s").
    for key in ('filepath', '_filename', 'filename', 'requested_downloads'):
        data.pop(key, None)
    return data


def scan(root: str, *, template: str | None = None, ytdl_params: dict | None = None,
         exclude_dirs=()) -> ScanResult:
    """Find every video under *root*; with *template*, plan its moves.

    Nothing is written: :func:`apply` performs the planned moves.
    """
    real_root = os.path.realpath(root)
    excluded = {os.path.realpath(d) for d in exclude_dirs if d}
    excluded.discard(real_root)
    renamer = Renamer(template, ytdl_params) if template else None
    result = ScanResult()
    claimed: set[str] = set()

    for dirpath, dirnames, filenames in os.walk(real_root):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith('.') and os.path.join(dirpath, d) not in excluded)
        files = set(filenames)
        groups: dict[str, list[str]] = {}
        for name in sorted(filenames):
            parts = _split_media(name)
            if parts:
                groups.setdefault(parts[0], []).append(name)

        folder = None if dirpath == real_root else os.path.basename(dirpath)
        for stem, media_names in groups.items():
            # The video file leads the group; an audio copy rides along.
            media_names.sort(key=lambda n: (n.rsplit('.', 1)[1].lower() not in VIDEO_EXTENSIONS, n))
            lead = media_names[0]
            ext = lead.rsplit('.', 1)[1]
            old_path = os.path.join(dirpath, lead)
            relpath = os.path.relpath(old_path, real_root)

            info = _read_info(os.path.join(dirpath, stem + '.info.json'))
            guessed_id, guessed_title = id_from_stem(stem)
            video_id = (str(info['id']) if info and info.get('id') else guessed_id)
            title = (str(info['title']) if info and info.get('title') else guessed_title)
            duration = info.get('duration') if info else None
            video = LibraryVideo(
                path=old_path, old_path=old_path, video_id=video_id, title=title,
                url=_source_url(info, video_id, relpath),
                duration=duration if isinstance(duration, (int, float)) else None,
                companions=[os.path.join(dirpath, n) for n in media_names[1:]],
            )
            result.videos.append(video)
            if renamer is None:
                continue
            if not (info and info.get('title')) and title == video_id:
                # Only the ID is known: "%(title)s" would repeat it.
                continue

            data = _template_info(info, video_id, title, folder, ext)
            target_rel = renamer.relpath(data) if data else None
            if target_rel is None:
                if data is not None:
                    result.problems.append({'path': relpath, 'msg': 'the output template gives no file name'})
                continue
            target = os.path.join(real_root, target_rel)
            if not _is_within(real_root, os.path.normpath(target)) \
                    or any(_is_within(e, target) for e in excluded):
                result.problems.append({'path': relpath, 'msg': 'the output template points outside the library'})
                continue
            if target == old_path:
                continue
            if not target.endswith('.' + ext):
                result.problems.append({'path': relpath, 'msg': 'the output template changes the extension'})
                continue
            new_stem = target[:-(len(ext) + 1)]
            old_stem = os.path.join(dirpath, stem)

            moves = []
            for name in sorted(files):
                if not name.startswith(stem + '.'):
                    continue
                tail = name[len(stem) + 1:]
                if name in media_names or is_sidecar_tail(tail):
                    moves.append((old_stem + '.' + tail, new_stem + '.' + tail))
            blocked = [dst for _, dst in moves if os.path.lexists(dst) or dst in claimed]
            if blocked:
                result.problems.append({
                    'path': relpath,
                    'msg': f'not moved: "{os.path.relpath(blocked[0], real_root)}" already exists',
                })
                continue
            claimed.update(dst for _, dst in moves)
            video.moves = moves
            video.path = target
            video.companions = [new_stem + '.' + n.rsplit('.', 1)[1] for n in media_names[1:]]
    return result


def apply(result: ScanResult, root: str) -> None:
    """Perform the planned moves, never overwriting a file.

    A video whose move fails is put back where it was and reported.
    """
    real_root = os.path.realpath(root)
    emptied: set[str] = set()
    for video in result.videos:
        if not video.moves:
            continue
        done: list[tuple[str, str]] = []
        try:
            for src, dst in video.moves:
                if os.path.lexists(dst):
                    raise FileExistsError(dst)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.rename(src, dst)
                done.append((src, dst))
        except OSError as exc:
            for src, dst in reversed(done):
                try:
                    os.rename(dst, src)
                except OSError:
                    log.error('could not move "%s" back to "%s"', dst, src)
            result.problems.append({
                'path': os.path.relpath(video.old_path, real_root),
                'msg': f'not moved: {exc.strerror or exc}',
            })
            video.path = video.old_path
            video.companions = [src for src, _ in video.moves
                                if src != video.old_path and _split_media(os.path.basename(src))]
            video.moves = []
            continue
        log.info('Library: "%s" -> "%s"', os.path.relpath(video.old_path, real_root),
                 os.path.relpath(video.path, real_root))
        emptied.add(os.path.dirname(video.old_path))
    # Folders the moves left empty (a creator folder renamed by the template).
    for directory in sorted(emptied, key=len, reverse=True):
        while directory != real_root and _is_within(real_root, directory):
            try:
                os.rmdir(directory)
            except OSError:
                break
            directory = os.path.dirname(directory)
