"""User tags for library files, kept in a sidecar next to the media file.

``<creator>/<ID>.mp4`` gets ``<creator>/<ID>.tags.json``::

    {"version": 1, "tags": ["music", "to watch"], "updated": "2026-12-23T10:00:00+00:00"}

The sidecar is the source of truth: anything (the web UI, the mobile app, a
script, a file manager) can read or change it, and MeTube re-reads it when
asked for a file's tags.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone

log = logging.getLogger('tags')

SUFFIX = '.tags.json'
MAX_TAGS = 200
MAX_TAG_LENGTH = 100
MODES = ('set', 'add', 'remove')


class TagError(ValueError):
    pass


def normalize_tags(value) -> list[str]:
    """A clean, de-duplicated (case-insensitively), order-preserving tag list."""
    if value is None:
        return []
    if isinstance(value, str):
        value = value.split(',')
    if not isinstance(value, (list, tuple)):
        raise TagError('tags must be a list of strings')
    seen: set[str] = set()
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise TagError('tags must be a list of strings')
        tag = ' '.join(item.split())
        if not tag:
            continue
        if len(tag) > MAX_TAG_LENGTH:
            raise TagError(f'tag "{tag[:20]}…" is longer than {MAX_TAG_LENGTH} characters')
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(tag)
    if len(out) > MAX_TAGS:
        raise TagError(f'at most {MAX_TAGS} tags per file')
    return out


def apply_mode(current: list[str], tags: list[str], mode: str) -> list[str]:
    if mode == 'set':
        return list(tags)
    if mode == 'add':
        return normalize_tags(list(current) + list(tags))
    if mode == 'remove':
        drop = {t.casefold() for t in tags}
        return [t for t in current if t.casefold() not in drop]
    raise TagError(f'mode must be one of {", ".join(MODES)}')


def sidecar_path(media_path: str) -> str:
    directory, name = os.path.split(media_path)
    stem = name.rsplit('.', 1)[0] if '.' in name else name
    return os.path.join(directory, stem + SUFFIX)


def read_tags(media_path: str) -> list[str]:
    path = sidecar_path(media_path)
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning('could not read tags from "%s": %r', path, exc)
        return []
    raw = data.get('tags') if isinstance(data, dict) else data
    try:
        return normalize_tags(raw)
    except TagError:
        return []


def write_tags(media_path: str, tags: list[str]) -> None:
    """Write (or, for an empty list, remove) the sidecar atomically."""
    path = sidecar_path(media_path)
    if not tags:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    payload = {
        'version': 1,
        'tags': tags,
        'updated': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }
    directory = os.path.dirname(path) or '.'
    fd, tmp = tempfile.mkstemp(dir=directory, prefix='.tags-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write('\n')
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def media_for_sidecar(sidecar: str) -> str | None:
    """The media file a ``<stem>.tags.json`` belongs to, if one is there."""
    directory, name = os.path.split(sidecar)
    stem = name[:-len(SUFFIX)]
    try:
        siblings = sorted(os.listdir(directory or '.'))
    except OSError:
        return None
    for sibling in siblings:
        if sibling.startswith(stem + '.') and sibling.count('.') == stem.count('.') + 1:
            ext = sibling.rsplit('.', 1)[1].lower()
            if ext not in ('json', 'description', 'webp', 'jpg', 'jpeg', 'png', 'part', 'tmp',
                           'vtt', 'srt', 'ass', 'lrc', 'ttml'):
                return os.path.join(directory, sibling)
    return None


def index(roots, *, exclude_dirs=()) -> list[dict]:
    """Every tags sidecar under *roots*: ``[{root, path, sidecar, tags}]``."""
    excluded = {os.path.realpath(d) for d in exclude_dirs if d}
    results = []
    seen_roots = set()
    for root in roots:
        real_root = os.path.realpath(root)
        if real_root in seen_roots:
            continue
        seen_roots.add(real_root)
        for dirpath, dirnames, filenames in os.walk(real_root):
            dirnames[:] = [
                d for d in dirnames
                if not d.startswith('.') and os.path.realpath(os.path.join(dirpath, d)) not in excluded
            ]
            for name in filenames:
                if not name.endswith(SUFFIX):
                    continue
                sidecar = os.path.join(dirpath, name)
                media = media_for_sidecar(sidecar)
                tags = read_tags(media or sidecar[:-len(SUFFIX)] + '.x')
                results.append({
                    'root': root,
                    'path': os.path.relpath(media, real_root) if media else None,
                    'sidecar': os.path.relpath(sidecar, real_root),
                    'tags': tags,
                })
    return results
