"""Maintenance page backend: DB sizes, one-click compact and a manual update check."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from urllib.request import Request, urlopen

from . import __version__
from .library_service import LibraryError
from .sqlite_safety import _connect_writable, compact_database

RELEASES_URL = 'https://github.com/ThomasChung0708/dance-score-system/releases/latest'
LATEST_RELEASE_API = 'https://api.github.com/repos/ThomasChung0708/dance-score-system/releases/latest'
_VERSION = re.compile(r'v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})')


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def storage_status(database) -> dict:
    path = Path(database)
    backups = [
        item for item in (path.parent / 'backups').glob(path.stem + '.*')
        if item.is_file()
    ]
    return {
        'version': __version__,
        'database_bytes': _size(path),
        'wal_bytes': _size(Path(str(path) + '-wal')),
        'backup_count': sum(1 for item in backups if item.name.endswith('.sqlite3')),
        'backup_bytes': sum(_size(item) for item in backups),
        'releases_url': RELEASES_URL,
    }


def compact(service) -> dict:
    """Reuse compact_database (verified backup first) under the shared write lock."""
    before = storage_status(service.path)
    if not service.write_lock.acquire(blocking=False):
        raise LibraryError('正在存成績或更新歌曲庫，請等一下再按。', 409)
    try:
        try:
            backup = compact_database(service.path)
            # The no-op path skips this; a large leftover -wal file is still worth shrinking.
            with closing(_connect_writable(service.path)) as db:
                db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except (OSError, ValueError, sqlite3.Error) as error:
            raise LibraryError('整理失敗，資料沒有變：' + str(error), 409) from error
        service.invalidate_cache()
    finally:
        service.write_lock.release()
    return {'backup': backup, 'before': before, 'after': storage_status(service.path)}


def _parse(version: str):
    match = _VERSION.fullmatch(version.strip()) if isinstance(version, str) else None
    return tuple(int(part) for part in match.groups()) if match else None


def check_update(current: str = __version__, opener=urlopen) -> dict:
    """Ask GitHub for the latest release once; only called when the user clicks."""
    request = Request(
        LATEST_RELEASE_API,
        headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'DanceScore'},
    )
    try:
        with opener(request, timeout=10) as response:
            data = json.loads(response.read(65536))
        latest = data['tag_name']
    except Exception as error:
        raise LibraryError('連不到 GitHub，請確認有網路後再按一次。', 502) from error
    parsed = _parse(latest)
    if parsed is None:
        raise LibraryError('GitHub 回傳的版本號看不懂，請直接打開下載頁看看。', 502)
    return {
        'current': current,
        'latest': '.'.join(map(str, parsed)),
        'newer': parsed > _parse(current),
        'releases_url': RELEASES_URL,
    }
