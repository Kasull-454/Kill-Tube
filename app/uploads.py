"""Manual upload of files and folders into the download directory.

Every uploaded file is placed following the library layout
``<content creator>/<video ID>.<ext>``:

* A file named ``<creator>.<ID>.<ext>`` (for example
  ``MrBeast.dQw4w9WgXcQ.mp4`` or ``MrBeast.dQw4w9WgXcQ.info.json``) is moved to
  ``<creator>/<ID>.<ext>``, wherever it sat inside the uploaded folder.
* A file already laid out as ``.../<creator>/<ID>.<ext>`` (an existing library
  being re-uploaded) keeps its last folder: ``<creator>/<ID>.<ext>``.
* Anything else keeps the relative path it was uploaded with.

Sidecars travel with their video because they share the same name prefix.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
from dataclasses import dataclass

log = logging.getLogger('uploads')

# A YouTube video ID: 11 characters from the URL-safe base64 alphabet.
_YOUTUBE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{11}$')
# A generic video ID, used when no YouTube-shaped token is found.
_GENERIC_ID_RE = re.compile(r'^[A-Za-z0-9_-]+$')
# Tokens that are part of a multi-part extension, never a video ID, even when
# they happen to be 11 characters long ("description").
_EXTENSION_WORDS = frozenset({'tags', 'description', 'info', 'live_chat', 'thumbnail', 'metadata'})
# Characters that cannot appear in a path component on Windows (or anywhere).
_INVALID_COMPONENT_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Extensions a library file can end in. The loose "<creator>.<ID>" match
# (non-YouTube IDs) is only trusted for these, so "report.final.pdf" stays put.
_LIBRARY_EXTENSIONS = frozenset({
    'mp4', 'mkv', 'webm', 'mov', 'avi', 'flv', 'm4v', 'ts', '3gp',
    'mp3', 'm4a', 'opus', 'ogg', 'oga', 'flac', 'wav', 'aac', 'alac', 'wma',
    'json', 'jpg', 'jpeg', 'png', 'webp', 'gif', 'description', 'txt', 'nfo',
    'vtt', 'srt', 'ass', 'ssa', 'lrc', 'ttml', 'srv1', 'srv2', 'srv3', 'json3', 'xml',
})
# Desktop clutter a folder upload drags along.
_JUNK_NAMES = frozenset({'thumbs.db', 'desktop.ini'})

PART_SUFFIX = '.metube-upload'


class UploadPathError(ValueError):
    """The uploaded path cannot be placed safely."""


@dataclass(frozen=True)
class ParsedName:
    creator: str
    video_id: str
    ext: str

    @property
    def relpath(self) -> str:
        return f'{self.creator}/{self.video_id}.{self.ext}'


def _clean_component(value: str) -> str:
    value = _INVALID_COMPONENT_CHARS.sub('_', value).strip().rstrip('.')
    if value in ('', '.', '..'):
        raise UploadPathError(f'invalid path component "{value}"')
    return value


def parse_creator_id(basename: str) -> ParsedName | None:
    """Split ``<creator>.<ID>.<ext>`` into its parts, or None if it does not fit.

    The creator may itself contain dots ("Mr.Beast"), so the ID is looked for
    from the right as an 11-character YouTube-shaped token; failing that the
    first dot separates creator and ID.
    """
    if basename.startswith('.'):
        return None
    parts = basename.split('.')
    if len(parts) < 3 or not all(parts):
        return None

    # Candidate positions: never the first token (the creator) nor the last
    # (the extension).
    for i in range(len(parts) - 2, 0, -1):
        token = parts[i]
        if token.lower() in _EXTENSION_WORDS:
            continue
        if _YOUTUBE_ID_RE.match(token):
            return _build(parts[:i], token, parts[i + 1:])

    if (_GENERIC_ID_RE.match(parts[1]) and parts[1].lower() not in _EXTENSION_WORDS
            and parts[-1].lower() in _LIBRARY_EXTENSIONS):
        return _build(parts[:1], parts[1], parts[2:])
    return None


def _build(creator_parts, video_id, ext_parts) -> ParsedName | None:
    try:
        creator = _clean_component('.'.join(creator_parts))
    except UploadPathError:
        return None
    return ParsedName(creator=creator, video_id=video_id, ext='.'.join(ext_parts))


def is_junk(relpath: str) -> bool:
    name = relpath.replace('\\', '/').rsplit('/', 1)[-1]
    return name.startswith('.') or name.lower() in _JUNK_NAMES


def plan_destination(relpath: str) -> tuple[str, bool]:
    """Where an uploaded file goes, relative to the download directory.

    Returns ``(destination, sorted)`` where *sorted* is True when the
    creator/ID layout was recognised. Raises UploadPathError for a path that
    cannot be placed safely.
    """
    raw = [p for p in relpath.replace('\\', '/').split('/') if p not in ('', '.')]
    if not raw:
        raise UploadPathError('empty file name')
    if '..' in raw:
        raise UploadPathError('path traversal is not allowed')
    basename = raw[-1]

    parsed = parse_creator_id(basename)
    if parsed is not None:
        return parsed.relpath, True

    components = [_clean_component(p) for p in raw]
    # Already in library layout: <creator>/<ID>.<ext>
    if len(components) >= 2:
        stem = components[-1].split('.', 1)[0]
        if '.' in components[-1] and _YOUTUBE_ID_RE.match(stem):
            return f'{components[-2]}/{components[-1]}', True
    return '/'.join(components), False


def _is_within(real_base: str, real_target: str) -> bool:
    try:
        return os.path.commonpath([real_base, real_target]) == real_base
    except ValueError:
        return False


def resolve_target(base_dir: str, destination: str, *, forbidden_dir: str | None = None) -> str:
    """The absolute path for *destination*, checked to stay inside *base_dir*."""
    real_base = os.path.realpath(base_dir)
    target = os.path.realpath(os.path.join(real_base, destination))
    if not _is_within(real_base, target) or target == real_base:
        raise UploadPathError('destination resolves outside the download directory')
    if forbidden_dir:
        real_forbidden = os.path.realpath(forbidden_dir)
        # STATE_DIR inside the download dir (the Docker layout) must not be
        # writable through an upload. When it *is* the download dir, only its
        # own top-level files are MeTube's.
        if real_forbidden != real_base and _is_within(real_forbidden, target):
            raise UploadPathError("destination is inside MeTube's state directory")
    return target


class UploadTooLarge(Exception):
    pass


async def save_field(field, target: str, *, max_size: int = 0, overwrite: bool = False, on_bytes=None) -> int:
    """Stream a multipart *field* to *target* atomically. Returns the byte count.

    Written to a temporary sibling first and renamed into place, so a broken
    upload never leaves a truncated video behind.
    """
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = f'{target}.{secrets.token_hex(4)}{PART_SUFFIX}'
    size = 0
    try:
        with open(tmp, 'wb') as fh:
            while True:
                chunk = await field.read_chunk(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if on_bytes is not None:
                    on_bytes(len(chunk))
                if max_size and size > max_size:
                    raise UploadTooLarge()
                fh.write(chunk)
        if overwrite:
            os.replace(tmp, target)
        else:
            # link + unlink is an exclusive create: never clobbers a file that
            # appeared while this one was uploading.
            try:
                os.link(tmp, target)
            except FileExistsError:
                raise
            except OSError:
                # Filesystems without hard links (some SMB/FUSE mounts).
                if os.path.exists(target):
                    raise FileExistsError(target)
                os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return size


async def handle_upload(reader, base_dir: str, *, state_dir: str | None = None, max_size: int = 0, progress=None) -> list[dict]:
    """Consume a multipart upload and place each file.

    Expected fields, in order: an optional ``overwrite`` ("true"/"false"),
    then for each file an optional ``path`` field (its relative path inside
    the uploaded folder) followed by the ``files`` field itself. Without a
    ``path`` the part's own filename is used.
    """
    results: list[dict] = []
    overwrite = False
    pending_path: str | None = None
    while True:
        field = await reader.next()
        if field is None:
            break
        if field.name == 'overwrite':
            overwrite = (await field.text()).strip().lower() in ('1', 'true', 'on', 'yes')
            continue
        if field.name == 'path':
            pending_path = (await field.text()).strip()
            continue
        if field.name != 'files':
            await field.release()
            continue

        source = pending_path or field.filename or ''
        pending_path = None
        if progress is not None:
            progress.file_started(source)
        result = {'source': source}
        results.append(result)
        if is_junk(source):
            await field.release()
            result.update(status='skipped', msg='system file')
            continue
        try:
            destination, was_sorted = plan_destination(source)
            target = resolve_target(base_dir, destination, forbidden_dir=state_dir)
        except UploadPathError as exc:
            await field.release()
            result.update(status='error', msg=str(exc))
            continue
        result.update(destination=destination, sorted=was_sorted)
        if os.path.exists(target) and not overwrite:
            await field.release()
            result.update(status='exists', msg='a file with this name already exists')
            continue
        try:
            size = await save_field(field, target, max_size=max_size, overwrite=overwrite,
                                    on_bytes=progress.received if progress is not None else None)
        except UploadTooLarge:
            await field.release()
            result.update(status='error', msg='file too large')
            continue
        except FileExistsError:
            result.update(status='exists', msg='a file with this name already exists')
            continue
        except OSError as exc:
            log.warning('upload of "%s" failed: %r', source, exc)
            result.update(status='error', msg=f'could not write file: {exc.strerror or exc}')
            continue
        log.info('Uploaded "%s" -> "%s" (%d bytes)', source, destination, size)
        result.update(status='ok', size=size)
    return results


class UploadProgress:
    """One upload in flight, as every client sees it.

    The server, not the page, keeps it: an upload from the Android app or
    another browser tab shows up in every open page. *notify* is called
    with the public record at most every *interval* seconds while bytes
    arrive, and once more by :meth:`finish`.
    """

    def __init__(self, total: int | None, notify, *, interval: float = 0.5, clock=None):
        import time
        self._clock = clock or time.monotonic
        self.id = secrets.token_hex(6)
        self.total = total if total and total > 0 else None
        self.bytes_received = 0
        self.files = 0
        self.first_name = ''
        self.started = self._clock()
        self._notify = notify
        self._interval = interval
        self._last = None
        self.done = False

    @property
    def title(self) -> str:
        name = self.first_name.replace('\\', '/').rsplit('/', 1)[-1]
        return name if self.files <= 1 else f'{self.files} files: {name}, …'

    def public(self) -> dict:
        elapsed = max(self._clock() - self.started, 1e-6)
        speed = self.bytes_received / elapsed if self.bytes_received else None
        percent = min(100, int(100 * self.bytes_received / self.total)) if self.total else None
        eta = (self.total - self.bytes_received) / speed if speed and self.total and self.bytes_received < self.total else None
        return {
            'id': self.id, 'title': self.title, 'files': self.files,
            'received': self.bytes_received, 'total': self.total, 'percent': percent,
            'speed': speed, 'eta': eta, 'done': self.done,
        }

    def file_started(self, name: str) -> None:
        self.files += 1
        if not self.first_name:
            self.first_name = name
        self._maybe_notify(force=True)

    def received(self, n: int) -> None:
        """*n* more bytes arrived (save_field calls it for each chunk)."""
        self.bytes_received += n
        self._maybe_notify()

    def finish(self) -> None:
        self.done = True
        self._notify(self.public())

    def _maybe_notify(self, force: bool = False) -> None:
        now = self._clock()
        if force or self._last is None or now - self._last >= self._interval:
            self._last = now
            self._notify(self.public())
