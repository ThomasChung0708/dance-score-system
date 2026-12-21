"""Game folder mode: songs and results come straight from the game, no OCR.

The game (65_remake, PlayResultLog.cs) appends one JSON line per finished song
to <DATA>/PROFILE/<character>/results.jsonl. Each line already names the exact
chart (official gn + fileId, or external packId + folder), the difficulty, the
LV, the chart's full judged count and the player's own judgments, so nothing
has to be confirmed by hand. Format: docs/GAME_RESULTS.md.

Songs are kept in step with the game too: official songs from
song_table.csv (mode K), external songs from the game's own scan cache, which
already covers every AdditionalSongFolders root and .gn song packs.

Records are written with the same columns, triggers and evidence shape as the
tool's existing automatic ('verified_auto') submissions, so bests, lamps,
progress history and Recent Update treat them like any other formal result.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, song_cache
from .achievements import empty_progress, feedback, progress_for_songs
from .record_events import RecordEventFeed
from .bests_policy import EX_POLICY
from .database import LibraryDatabase, json_text, path_key
from .game_folder import CharacterResults, GameFolder, GameFolderError, default_character, resolve
from .official_import import CATALOG_KEY, CATALOG_ROOT, MAX_CSV_BYTES, _insert_song, read_catalog
from .score_comparison import comparison
from .scoring import calculate
from .sqlite_safety import KEEP_BACKUPS, check_integrity, prune_backups, verified_backup

RESULT_VERSIONS = (1,)
DIFFICULTY_LABELS = {'easy': 'EASY', 'normal': 'NORMAL', 'hard': 'HARD'}
SLOT_LABELS = ('EASY', 'NORMAL', 'HARD')
MAX_POLICY = 'game-chart-judged-v1'
# Bump when sync_official/sync_external change what they write: every library re-syncs once.
CATALOG_SYNC_VERSION = 3
SOURCE = 'game_results_log'
REVIEW_PREFIX = 'game-log:'
SESSION_PREFIX = 'game-'
BACKUP_LABEL = 'pre-game-sync'
SOURCE_FORMATS = {1: 'osu', 2: 'sm'}
UTF8_BOM = b'\xef\xbb\xbf'
MAX_REJECTED = 50


def _song_format_fields(song_format) -> tuple[str | None, str]:
    source_format = SOURCE_FORMATS.get(song_format)
    return source_format, 'single' if source_format is not None else 'unknown'


def _normalize_line(raw: bytes) -> bytes:
    return raw.removeprefix(UTF8_BOM)


# What a skipped line shows on screen and in the report: never the player name or a path.
DETAIL_STRINGS = ('at', 'grade')
DETAIL_INTS = {
    'level': 'level', 'perfect': 'perfect', 'cool': 'cool', 'bad': 'bad', 'miss': 'miss',
    'maxCombo': 'max_combo', 'chartJudged': 'chart_judged',
}
PATH_PATTERN = re.compile(r'(?:[A-Za-z]:[\\/]|\\\\)[^\r\n\'"]*')


def line_details(raw) -> dict:
    """Song title, time, difficulty and judgements of a result line, as far as it can be read."""
    if isinstance(raw, str):
        raw = raw.encode('utf-8', 'replace')
    try:
        data = json.loads(_normalize_line(raw).decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    song = data.get('song') if isinstance(data.get('song'), dict) else {}
    details = {}
    if isinstance(song.get('title'), str) and song['title']:
        details['title'] = song['title'][:200]
    if data.get('difficulty') in DIFFICULTY_LABELS:
        details['difficulty'] = DIFFICULTY_LABELS[data['difficulty']]
    for key in DETAIL_STRINGS:
        if isinstance(data.get(key), str) and data[key]:
            details[key] = data[key][:200]
    for key, name in DETAIL_INTS.items():
        if type(data.get(key)) is int:
            details[name] = data[key]
    details['failed'] = data.get('failed') is True
    details['online'] = data.get('online') is True
    return details


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def song_folder_key(relative_folder: str, song_key: str = '') -> str:
    """Same key the SONG scanner uses; a folder holding several songs adds the song key."""
    key = path_key(Path(relative_folder))
    return key + '|' + os.path.normcase(song_key) if song_key else key


def _split_root(folder: str, roots: list[tuple[int, str]]) -> tuple[int, str] | None:
    """Longest registered root that contains folder → (root_id, relative folder)."""
    folder = os.path.normpath(folder)
    normalized = os.path.normcase(folder)
    best = None
    for root_id, root in roots:
        root = os.path.normpath(root)
        prefix = os.path.normcase(root)
        if normalized.startswith(prefix.rstrip('\\/') + os.sep) and (best is None or len(prefix) > len(best[2])):
            best = (root_id, folder[len(root):].lstrip('\\/'), prefix)
    return (best[0], best[1]) if best else None


# ---------------------------------------------------------------- catalog


def _ensure_root(db, root: str, kind: str = 'filesystem') -> int:
    key = CATALOG_ROOT if kind == 'official_catalog' else path_key(Path(root))
    db.execute(
        'INSERT INTO library_roots(path,path_key,created_at,root_kind) VALUES(?,?,?,?) '
        'ON CONFLICT(path_key) DO NOTHING',
        (root, key, utc_now(), kind),
    )
    row = db.execute('SELECT root_id,root_kind FROM library_roots WHERE path_key=?', (key,)).fetchone()
    if row['root_kind'] != kind:
        raise ValueError(f'{root} 已被登錄成另一種歌曲來源。')
    return row['root_id']


def _ensure_pack(db, root_id: int, group: str, *, game_song_root: bool = False) -> int | None:
    """game_song_root: this is the game's own SONG folder, whose 'connect' receives multiplayer downloads
    (NetSongFetcher.DefaultGroup). A 'connect' pack anywhere else is just a pack with that name."""
    if not group:
        return None
    key = path_key(Path(group))
    pack_type = 'multiplayer_download' if key == 'connect' and game_song_root else 'normal'
    db.execute(
        'INSERT INTO packs(root_id,relative_path,path_key,name,pack_type) VALUES(?,?,?,?,?) '
        'ON CONFLICT(root_id,path_key) DO UPDATE SET pack_type=excluded.pack_type',
        (root_id, group, key, group, pack_type),
    )
    return db.execute('SELECT pack_id FROM packs WHERE root_id=? AND path_key=?', (root_id, key)).fetchone()[0]


def _game_payload(title: str, details: dict) -> str:
    return json_text({'diagnostics': [], 'title_candidates': [title] if title else [], 'game_cache': details})


def _insert_custom_song(db, root_id, pack_id, relative_folder, song_key, group, title, artist, song_format, details):
    folder_name = Path(relative_folder).name or relative_folder
    source_format, format_status = _song_format_fields(song_format)
    return db.execute(
        'INSERT INTO songs(root_id,pack_id,relative_folder,folder_key,storage_group,source_type,latest_title,'
        'saved_title,latest_status,payload_json,created_at,folder_name,artist,source_format,format_status) '
        "VALUES(?,?,?,?,?,'custom',?,?,'ok',?,?,?,?,?,?)",
        (
            root_id, pack_id, relative_folder, song_folder_key(relative_folder, song_key), group or None,
            title or None, title or None, _game_payload(title, details), utc_now(), folder_name,
            artist or None, source_format, format_status,
        ),
    ).lastrowid


def _upsert_game_difficulty(db, song_id, label, level, notes, *, keep_manual=True):
    """Store LV/judged count the game reported; returns True when something changed."""
    level = level if isinstance(level, int) and level > 0 else None
    notes = notes if isinstance(notes, int) and notes > 0 else None
    row = db.execute('SELECT * FROM game_difficulties WHERE song_id=? AND difficulty=?', (song_id, label)).fetchone()
    if row is None:
        db.execute(
            'INSERT INTO game_difficulties(song_id,difficulty,game_level,total_notes,level_source,notes_source,notes_verified) '
            'VALUES(?,?,?,?,?,?,?)',
            (song_id, label, level, notes, 'game_screen' if level else None, 'game_screen' if notes else None,
             1 if notes else 0),
        )
        return True
    if keep_manual and 'manual' in (row['level_source'], row['notes_source']):
        return False
    new_level = level if level is not None else row['game_level']
    new_notes = notes if notes is not None else row['total_notes']
    if (new_level, new_notes) == (row['game_level'], row['total_notes']) and (new_notes is None or row['notes_verified']):
        return False
    db.execute(
        'UPDATE game_difficulties SET game_level=?,total_notes=?,level_source=?,notes_source=?,notes_verified=? '
        'WHERE difficulty_id=?',
        (
            new_level, new_notes,
            'game_screen' if level is not None else row['level_source'],
            'game_screen' if notes is not None else row['notes_source'],
            1 if new_notes is not None else 0,
            row['difficulty_id'],
        ),
    )
    return True


def _read_official_catalog(csv_path: Path):
    if not csv_path.is_file():
        return None
    if csv_path.stat().st_size > MAX_CSV_BYTES:
        raise ValueError('song_table.csv 超過 4 MiB。')
    return read_catalog(csv_path.read_bytes(), str(csv_path))


def sync_official(db, csv_path: Path, *, catalog=None) -> dict:
    """Follow song_table.csv as it is now: add new K songs, update changed ones in place."""
    stats = {'official_added': 0, 'official_updated': 0, 'official_difficulties_changed': 0}
    if catalog is None:
        catalog = _read_official_catalog(csv_path)
    if catalog is None:
        return stats
    root_id = _ensure_root(db, CATALOG_ROOT, 'official_catalog')
    existing = {
        row['gn']: row
        for row in db.execute('SELECT * FROM official_song_sources WHERE catalog_key=?', (CATALOG_KEY,))
    }
    import_id = None
    for row in catalog.rows:
        raw = row['raw']
        old = existing.get(raw['gn'])
        if old is None:
            if import_id is None:
                db.execute(
                    'INSERT INTO official_import_runs(catalog_key,source_name,csv_sha256,encoding,imported_at,summary_json) '
                    'VALUES(?,?,?,?,?,?) ON CONFLICT(catalog_key,csv_sha256) DO NOTHING',
                    (CATALOG_KEY, catalog.source_name, catalog.sha256, 'utf-8-sig', utc_now(), json_text(catalog.summary)),
                )
                import_id = db.execute(
                    'SELECT import_id FROM official_import_runs WHERE catalog_key=? AND csv_sha256=?',
                    (CATALOG_KEY, catalog.sha256),
                ).fetchone()[0]
            _insert_song(db, root_id, row, import_id)
            stats['official_added'] += 1
            continue
        song_id = old['song_id']
        raw_json = json_text(raw)
        row_changed = old['raw_row_json'] != raw_json or old['file_id'] != raw['fileId']
        if row_changed:
            db.execute(
                'UPDATE official_song_sources SET file_id=?,bpm_raw=?,raw_row_json=?,csv_record_number=? '
                'WHERE official_source_id=?',
                (raw['fileId'], raw['bpm'], raw_json, row['record_number'], old['official_source_id']),
            )
            db.execute(
                'UPDATE songs SET latest_title=?,saved_title=?,artist=? WHERE song_id=?',
                (raw['title'], raw['title'], raw['artist'], song_id),
            )
            stats['official_updated'] += 1
        for difficulty in row['difficulties']:
            current = db.execute(
                'SELECT * FROM game_difficulties WHERE song_id=? AND difficulty=?', (song_id, difficulty['difficulty'])
            ).fetchone()
            wanted = (difficulty['game_level'], difficulty['total_notes'])
            if current is None:
                db.execute(
                    'INSERT INTO game_difficulties(song_id,difficulty,game_level,total_notes,level_source,notes_source,notes_verified) '
                    "VALUES(?,?,?,?,'official_csv','official_csv',1)",
                    (song_id, difficulty['difficulty'], *wanted),
                )
                stats['official_difficulties_changed'] += 1
            elif row_changed and (current['game_level'], current['total_notes']) != wanted:
                # Only a changed CSV row moves the catalog; values learnt from a
                # played result stay until the CSV itself changes again.
                db.execute(
                    'UPDATE game_difficulties SET game_level=?,total_notes=?,level_source=?,notes_source=?,notes_verified=1 '
                    'WHERE difficulty_id=?',
                    (*wanted, 'official_csv', 'official_csv', current['difficulty_id']),
                )
                stats['official_difficulties_changed'] += 1
    return stats


def sync_external(db, cache: song_cache.SongCache) -> dict:
    """Every external song the game lists, one row per (folder, song key)."""
    stats = {'external_added': 0, 'external_updated': 0, 'external_difficulties_changed': 0}
    root_ids = {root: _ensure_root(db, root) for root in cache.roots}
    # The game lists its own DATA/ADDON/SONG first (ExternalSongLibrary.Roots), then the extra folders.
    game_song_root = cache.roots[0] if cache.roots else None
    packs: dict[tuple[int, str], int | None] = {}
    known: dict[int, dict[str, object]] = {}
    for root_id in set(root_ids.values()):
        known[root_id] = {
            row['folder_key']: dict(row)
            for row in db.execute(
                'SELECT song_id,folder_key,payload_json,latest_title,artist,is_present,source_format,format_status '
                'FROM songs WHERE root_id=?',
                (root_id,),
            )
        }
    for song in cache.songs:
        root_id = root_ids.get(song.root)
        if root_id is None or not song.relative_folder:
            continue
        group = song.group or Path(song.relative_folder).parts[0]
        if (root_id, group) not in packs:
            packs[(root_id, group)] = _ensure_pack(db, root_id, group, game_song_root=song.root == game_song_root)
        details = {'pack_id': song.pack_id, 'song_key': song.song_key, 'format': song.format, 'file_id': song.file_id}
        key = song_folder_key(song.relative_folder, song.song_key)
        row = known[root_id].get(key)
        source_format, format_status = _song_format_fields(song.format)
        wanted_title = song.title or None
        wanted_artist = song.artist or None
        if row is None:
            song_id = _insert_custom_song(
                db, root_id, packs[(root_id, group)], song.relative_folder, song.song_key, group,
                song.title, song.artist, song.format, details,
            )
            known[root_id][key] = {
                'song_id': song_id,
                'folder_key': key,
                'payload_json': _game_payload(song.title, details),
                'latest_title': wanted_title,
                'artist': wanted_artist,
                'is_present': 1,
                'source_format': source_format,
                'format_status': format_status,
            }
            stats['external_added'] += 1
        else:
            song_id = row['song_id']
            # Rows the old SONG scanner created keep its titles; ours follow the game.
            payload = json.loads(row['payload_json']) if row['payload_json'] else {}
            if 'game_cache' in payload:
                if (
                    (row['latest_title'], row['artist']) != (wanted_title, wanted_artist)
                    or row['is_present'] != 1
                    or (row['source_format'], row['format_status']) != (source_format, format_status)
                ):
                    db.execute(
                        'UPDATE songs SET latest_title=?,saved_title=?,artist=?,payload_json=?,'
                        'source_format=?,format_status=?,is_present=1 WHERE song_id=?',
                        (
                            wanted_title,
                            wanted_title,
                            wanted_artist,
                            _game_payload(song.title, details),
                            source_format,
                            format_status,
                            song_id,
                        ),
                    )
                    row['latest_title'] = wanted_title
                    row['artist'] = wanted_artist
                    row['source_format'] = source_format
                    row['format_status'] = format_status
                    row['is_present'] = 1
                    stats['external_updated'] += 1
            elif row['is_present'] != 1:
                db.execute('UPDATE songs SET is_present=1 WHERE song_id=?', (song_id,))
                row['is_present'] = 1
                stats['external_updated'] += 1
        for chart in song.charts:
            if 0 <= chart.slot < len(SLOT_LABELS):
                if _upsert_game_difficulty(db, song_id, SLOT_LABELS[chart.slot], chart.level, chart.notes):
                    stats['external_difficulties_changed'] += 1
    return stats


# ---------------------------------------------------------------- results


class ResultLineError(ValueError):
    """A line that can never be imported (malformed or contradictory)."""


class Unresolved(ValueError):
    """The song is not in the catalog yet; retried on the next sync."""


def parse_line(raw: bytes) -> dict:
    try:
        data = json.loads(_normalize_line(raw).decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as error:
        raise ResultLineError('不是合法的 JSON') from error
    if not isinstance(data, dict) or data.get('v') not in RESULT_VERSIONS:
        raise ResultLineError('不支援的成績格式版本：' + str(data.get('v') if isinstance(data, dict) else None))
    song = data.get('song')
    if not isinstance(song, dict) or song.get('kind') not in ('official', 'external'):
        raise ResultLineError('缺少歌曲身分')
    if data.get('difficulty') not in DIFFICULTY_LABELS:
        raise ResultLineError('難度不正確')
    for key in ('perfect', 'cool', 'bad', 'miss', 'maxCombo', 'score', 'level', 'chartJudged'):
        if type(data.get(key)) is not int or data[key] < 0:
            raise ResultLineError(key + ' 必須是非負整數')
    if not isinstance(data.get('at'), str):
        raise ResultLineError('缺少時間')
    try:
        datetime.fromisoformat(data['at'].replace('Z', '+00:00'))
    except ValueError as error:
        raise ResultLineError('時間格式不正確') from error
    return data


def _played_at(data: dict) -> str:
    return datetime.fromisoformat(data['at'].replace('Z', '+00:00')).astimezone(timezone.utc).isoformat()


class _Resolver:
    """Line → song_id. Loads the game cache only if a line needs it."""

    def __init__(self, db, folder: GameFolder | None):
        self.db = db
        self.folder = folder
        self._cache = None

    def cache(self):
        if self._cache is None and self.folder is not None and self.folder.song_cache.is_file():
            try:
                self._cache = song_cache.read(self.folder.song_cache)
            except (OSError, song_cache.CacheFormatError):
                self._cache = False
        return self._cache or None

    def official(self, song: dict) -> int:
        gn = str(song.get('gn') or '')
        row = self.db.execute(
            'SELECT song_id FROM official_song_sources WHERE catalog_key=? AND lower(gn)=lower(?)', (CATALOG_KEY, gn)
        ).fetchone()
        if row is None:
            raise Unresolved(f'官方歌 {gn} 不在 song_table.csv 裡')
        return row['song_id']

    def _roots(self):
        return [(r['root_id'], r['path']) for r in self.db.execute("SELECT root_id,path FROM library_roots WHERE root_kind='filesystem'")]

    def _by_folder(self, folder: str, song_key: str):
        split = _split_root(folder, self._roots())
        if split is None:
            return None, None
        root_id, relative = split
        row = self.db.execute(
            'SELECT song_id FROM songs WHERE root_id=? AND folder_key=?', (root_id, song_folder_key(relative, song_key))
        ).fetchone()
        return (row['song_id'] if row else None), (root_id, relative)

    def external(self, song: dict) -> int:
        folder = str(song.get('folder') or '')
        song_key = str(song.get('songKey') or '')
        song_id, location = self._by_folder(folder, song_key) if folder else (None, None)
        if song_id is not None:
            return song_id
        pack_id = str(song.get('packId') or '')
        cache = self.cache() if pack_id else None
        if cache is not None:
            # The folder may have moved since the song was played; packId does not change.
            for candidate in cache.songs:
                if candidate.pack_id == pack_id:
                    found, _ = self._by_folder(candidate.folder, candidate.song_key)
                    if found is not None:
                        return found
        if not folder:
            raise Unresolved('外部歌沒有資料夾也找不到 packId')
        if location is None:
            # A folder outside every known root: register <root>/<group>/<song>'s root.
            root = Path(os.path.normpath(folder)).parent.parent
            location = _split_root(folder, [(_ensure_root(self.db, str(root)), str(root))])
            if location is None:
                raise Unresolved('外部歌資料夾無法登錄：' + folder)
        root_id, relative = location
        group = Path(relative).parts[0] if Path(relative).parts else ''
        details = {'pack_id': pack_id, 'song_key': song_key, 'format': song.get('format'), 'from_result_line': True}
        root_path = self.db.execute('SELECT path FROM library_roots WHERE root_id=?', (root_id,)).fetchone()['path']
        cache = self.cache()
        if cache is not None and cache.roots:
            game_root = path_key(Path(root_path)) == path_key(Path(cache.roots[0]))
        else:
            game_root = [p.lower() for p in Path(root_path).parts[-2:]] == ['addon', 'song']
        return _insert_custom_song(
            self.db, root_id, _ensure_pack(self.db, root_id, group, game_song_root=game_root), relative, song_key, group,
            str(song.get('title') or ''), str(song.get('artist') or ''), song.get('format'), details,
        )


def line_identity(raw: bytes) -> tuple[str, str, str]:
    """(line sha256, review_id, session_id): the same line always maps to the same record."""
    line_sha = hashlib.sha256(_normalize_line(raw)).hexdigest()
    return line_sha, REVIEW_PREFIX + line_sha, SESSION_PREFIX + line_sha[:40]


def already_imported(db, raw: bytes) -> bool:
    _, review_id, session_id = line_identity(raw)
    return db.execute('SELECT 1 FROM play_records WHERE review_id=? OR session_id=?', (review_id, session_id)).fetchone() is not None


def import_line(db, data: dict, raw: bytes, *, source_path: str, offset: int, resolver: _Resolver) -> dict | None:
    """Insert one result line; None when it was already imported."""
    raw = _normalize_line(raw)
    line_sha, review_id, session_id = line_identity(raw)
    if already_imported(db, raw):
        return None
    song_info = data['song']
    official = song_info['kind'] == 'official'
    song_id = resolver.official(song_info) if official else resolver.external(song_info)
    label = DIFFICULTY_LABELS[data['difficulty']]
    level = data['level'] if data['level'] > 0 else 1
    chart_judged = data['chartJudged']
    failed = data.get('failed') is True
    completion = 'FAILED' if failed else 'COMPLETED'
    judged = data['perfect'] + data['cool'] + data['bad'] + data['miss']
    if chart_judged <= 0 or judged > chart_judged:
        raise ResultLineError(f'判定數 {judged} 超過整首判定數 {chart_judged}')
    if not failed and judged != chart_judged:
        raise ResultLineError(f'正常完成但判定數 {judged} ≠ 整首判定數 {chart_judged}')
    if data['maxCombo'] > data['perfect'] + data['cool']:
        raise ResultLineError('最高連擊超過 Perfect + Cool')

    _upsert_game_difficulty(db, song_id, label, level, chart_judged, keep_manual=False)
    gd = db.execute('SELECT * FROM game_difficulties WHERE song_id=? AND difficulty=?', (song_id, label)).fetchone()
    song = db.execute(
        'SELECT s.*,p.name AS pack_name FROM songs s LEFT JOIN packs p ON p.pack_id=s.pack_id WHERE s.song_id=?', (song_id,)
    ).fetchone()

    values = {
        'player_name': str(data.get('player') or ''),
        'difficulty': label,
        'game_level': level,
        'perfect': data['perfect'], 'cool': data['cool'], 'bad': data['bad'], 'miss': data['miss'],
        'max_combo': data['maxCombo'],
        'game_score': data['score'],
        'grade': str(data.get('grade') or '') or None,
        'completion_status': completion,
        'total_notes': chart_judged,
        'title': song_info.get('title'),
    }
    max_basis = {
        'verified': True, 'notes': chart_judged, 'source': SOURCE, 'policy': MAX_POLICY,
        'scope': 'game_reported_chart', 'is_official_game_max': True,
        'verification_method': 'game_results_log', 'label': '遊戲回報的整首判定數 × 2',
    }
    comp = comparison(
        db, song_id, label, judged if not failed else None,
        max_basis_notes=chart_judged, max_basis_policy=MAX_POLICY, confirmed_only=True,
    )
    comp.pop('observations', None)
    score = calculate(
        values, notes_verified=True, identity_confirmed=True, max_basis=max_basis,
        comparison_conflict=comp['ranking_paused'],
    )
    if score['errors']:
        raise ResultLineError('成績數值不合理：' + ', '.join(e['code'] for e in score['errors']))
    progress = progress_for_songs(db, [song_id])[song_id]
    previous = next((p for p in progress if p['difficulty'] == label), None) or empty_progress(label)
    lamp = score['lamp_preview']
    stamp = utc_now()
    played_at = _played_at(data)
    online = data.get('online') is True
    play_mode = 'multiplayer' if online else 'single'
    raw_text = raw.decode('utf-8')
    evidence = {
        'review_id': review_id, 'review_revision': 0, 'review': {},
        'session': {'source': SOURCE, 'played_at': played_at},
        'screenshot_sha256': line_sha,
        'screenshot_path': f'{source_path}#{offset}',
        'song': dict(song), 'difficulty': dict(gd), 'values': values, 'notes_verified': True,
        'note_sources': {
            'status': SOURCE, 'max_basis_notes': chart_judged, 'catalog_total_notes': gd['total_notes'],
            'judged_total': judged, 'note_count_difference': 0,
        },
        'note_exception': {'authorized': False},
        'max_basis_verification': max_basis,
        'comparison': comp,
        'lamp_verification': {'source': SOURCE, 'independent_game_lamp_verified': True},
        'played_at_source': SOURCE,
        'result_verification': {'confirmed': True, 'source': SOURCE},
        'automatic': {'authorized': True, 'method': SOURCE},
        'full_notes_source': SOURCE, 'notes_source': SOURCE,
        'play_mode': play_mode, 'player_row_id': None,
        'game_result': data, 'game_result_line': raw_text,
        'game_result_file': source_path, 'game_result_offset': offset,
        'warnings': [],
        'submitted_at': stamp, 'request_hash': line_sha,
        'ex_comparison_policy': EX_POLICY, 'scoring_version': 'iidx-v2-independent-max',
    }
    evidence['achievement_feedback'] = feedback(
        previous, ex_score=score['ex_score'], lamp=lamp, completion=completion,
        comparison_paused=comp['ranking_paused'], new_policy=False,
    )
    db.execute(
        'INSERT INTO play_sessions(session_id,player_name,play_mode,is_host,source_type,local_difficulty,local_game_level,'
        "host_result_level,display_song_title,display_pack_name,room_status,player_status,evidence_json) "
        "VALUES(?,?,?,?,?,?,?,NULL,?,?,'result',?,?)",
        (
            session_id, values['player_name'], play_mode,
            (1 if data.get('host') is True else 0) if online else None,
            song['source_type'], label, level,
            str(song_info.get('title') or song['latest_title'] or ''), song['pack_name'],
            'failed' if failed else 'completed',
            json_text({'source': SOURCE, 'game_result': data, 'file': source_path, 'offset': offset}),
        ),
    )
    total_notes = chart_judged if score['max_score'] is not None else None
    record = {
        'session_id': session_id, 'difficulty_id': gd['difficulty_id'], 'song_id': None, 'played_at': played_at,
        'completion_status': completion,
        'perfect': data['perfect'], 'cool': data['cool'], 'bad': data['bad'], 'miss': data['miss'],
        'ex_score': score['ex_score'], 'max_score': score['max_score'], 'max_difference': score['difference'],
        'percentage': score['percentage'], 'lamp_status': lamp,
        'total_notes': total_notes, 'notes_source': 'game_screen' if total_notes is not None else None,
        'match_status': 'confirmed', 'validation_status': 'verified' if lamp else 'pending',
        'game_level': level, 'max_combo': data['maxCombo'], 'game_score': data['score'], 'grade': values['grade'],
        'screenshot_path': evidence['screenshot_path'], 'screenshot_sha256': line_sha,
        'review_id': review_id, 'review_revision': 0, 'confirmed_at': stamp, 'confirmation_method': 'verified_auto',
        'submission_hash': line_sha, 'evidence_json': json.dumps(evidence, ensure_ascii=False),
    }
    columns = ','.join(record)
    marks = ','.join('?' for _ in record)
    record_id = db.execute('INSERT INTO play_records(' + columns + ') VALUES(' + marks + ')', tuple(record.values())).lastrowid
    return {'record_id': record_id, 'song_id': song_id, 'difficulty': label, 'lamp': lamp, 'ex_score': score['ex_score']}


def _import_with_backup(db, database: Path, backup: dict, data: dict, raw: bytes, **kwargs) -> dict | None:
    """import_line in a savepoint, with the pre-sync backup taken right before the first line that
    really writes. A pass that only skips, waits on or rejects lines copies nothing (the backup of a
    192 MB library takes about 4.5 s). The backup reads the committed file, so the first import is
    rolled back, the backup taken while nothing is changed yet, and the line imported again."""
    while True:
        db.execute('SAVEPOINT game_line')
        try:
            result = import_line(db, data, raw, **kwargs)
        except BaseException:
            db.execute('ROLLBACK TO game_line')
            db.execute('RELEASE game_line')
            raise
        if result is None or backup.get('path') is not None:
            db.execute('RELEASE game_line')
            return result
        db.execute('ROLLBACK TO game_line')
        db.execute('RELEASE game_line')
        backup['path'] = verified_backup(db, database, BACKUP_LABEL)


# ---------------------------------------------------------------- service


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    temp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=path.parent,
            prefix=path.name + '.',
            suffix='.tmp',
            delete=False,
        ) as handle:
            temp_path = handle.name
            handle.write(payload)
            handle.flush()
        os.replace(temp_path, path)
    except BaseException:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        raise


def _rejected_key(item: dict) -> tuple:
    offset = item.get('offset')
    if offset is not None:
        return (item.get('file'), offset)
    return (item.get('file'), None, item.get('reason'))


def _normalize_rejected(items) -> list[dict]:
    if not isinstance(items, list):
        return []
    normalized: list[dict] = []
    seen: set[tuple] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        key = _rejected_key(item)
        if key in seen:
            continue
        seen.add(key)
        normalized.append(dict(item))
        if len(normalized) >= MAX_REJECTED:
            break
    return normalized


def _merge_rejected(existing, incoming) -> list[dict]:
    return _normalize_rejected(list(reversed(incoming)) + _normalize_rejected(existing))


def _pending_status(pending: dict) -> list[dict]:
    items = []
    for key, item in list(pending.items())[:20]:
        file, _, offset = key.rpartition('#')
        items.append({
            'file': file, 'offset': int(offset) if offset.isdigit() else None,
            'reason': item.get('reason'), **line_details(item.get('line') or ''),
        })
    return items


def _stamp(path: Path):
    try:
        stat = path.stat()
        return [stat.st_mtime_ns, stat.st_size]
    except OSError:
        return None


def _catalog_stamps(folder: GameFolder) -> dict[str, list[int] | None]:
    return {
        'song_table': _stamp(folder.song_table),
        'song_cache': _stamp(folder.song_cache),
    }


def _catalog_failure_key(folder: GameFolder, stamps: dict[str, list[int] | None]) -> tuple:
    return (
        str(folder.game_dir),
        tuple(stamps['song_table']) if stamps['song_table'] is not None else None,
        tuple(stamps['song_cache']) if stamps['song_cache'] is not None else None,
        CATALOG_SYNC_VERSION,
    )


class GameSync:
    """Background follower of one game folder. Thread-safe status for the GUI."""

    def __init__(
        self, database: Path, data_dir: Path, *,
        write_lock: threading.Lock | None = None, interval: float = 3.0,
        event_feed: RecordEventFeed | None = None,
    ):
        self.database = Path(database)
        self.settings_path = Path(data_dir) / 'game-settings.json'
        self.state_path = Path(data_dir) / 'game-sync.json'
        self.write_lock = write_lock or threading.Lock()
        self.interval = interval
        self.event_feed = event_feed if event_feed is not None else RecordEventFeed()
        self._lock = threading.Lock()
        self._settings_lock = threading.RLock()
        self._run_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._failed_catalog: tuple[tuple, str] | None = None
        self._status = {
            'state': 'idle', 'last_sync_at': None, 'last_error': None, 'imported_total': 0,
            'last_imported': [], 'pending': [], 'rejected': self._load_persisted_rejected(),
            'catalog': None, 'characters': [], 'last_run': None,
        }

    # -- settings

    def _load_persisted_rejected(self) -> list[dict]:
        state = _read_json(self.state_path, {})
        if not isinstance(state, dict):
            return []
        game_dir = self.game_dir()
        if game_dir and state.get('game_dir') != game_dir:
            return []
        return _normalize_rejected(state.get('rejected'))

    def _settings(self) -> dict:
        with self._settings_lock:
            settings = _read_json(self.settings_path, {})
        return settings if isinstance(settings, dict) else {}

    def _settings_pair(self) -> tuple[str, str]:
        settings = self._settings()
        game_dir = settings.get('game_dir')
        character = settings.get('character')
        return (
            game_dir if isinstance(game_dir, str) else '',
            character if isinstance(character, str) else '',
        )

    def game_dir(self) -> str:
        return self._settings_pair()[0]

    def character(self) -> str:
        return self._settings_pair()[1]

    def configure(self, game_dir: str, character: str | None = None, *, wake: bool = True) -> dict:
        """Save the game folder and whose results to follow (default: the most recently played)."""
        folder = resolve(game_dir)
        characters = folder.characters()
        keys = {c.key for c in characters}
        with self._settings_lock:
            current_dir, current_char = self._settings_pair()
            if character:
                if character not in keys:
                    raise GameFolderError('這個遊戲資料夾裡沒有這個角色。')
                chosen = character
            elif current_dir == str(folder.game_dir) and current_char in keys:
                chosen = current_char
            else:
                picked = default_character(characters)
                chosen = picked.key if picked else ''
            _write_json(self.settings_path, {'game_dir': str(folder.game_dir), 'character': chosen})
        if current_dir != str(folder.game_dir):
            self._clear_catalog_failure()
        self._set(characters=self._character_list(characters, chosen))
        if wake:
            self.trigger()
        return self.status()

    def save_and_sync(self, game_dir: str, character: str | None = None) -> dict:
        """Save, run a pass, and report everything that arrived since the click: a background pass
        that happens to run first still counts, instead of the click reporting "nothing new"."""
        folder = resolve(game_dir)
        if self.game_dir() != str(folder.game_dir):
            # Another game: what was shown for the previous one no longer applies.
            self._set(imported_total=0, last_imported=[], rejected=[], pending=[], catalog=None, last_run=None)
        with self._lock:
            imported_before = self._status['imported_total']
            catalog_before = (self._status['catalog'] or {}).get('synced_at')
        self.configure(game_dir, character, wake=False)
        status = self.sync_now()
        if status.get('last_run') is not None:
            status['last_run'] = dict(
                status['last_run'],
                imported=status['imported_total'] - imported_before,
                catalog_changed=(status.get('catalog') or {}).get('synced_at') != catalog_before,
            )
        return status

    @staticmethod
    def _character_list(characters: list[CharacterResults], chosen: str) -> list[dict]:
        return [
            {'key': c.key, 'name': c.name, 'account': c.account, 'label': c.label,
             'has_results': c.path.is_file(), 'last_played': c.last_played, 'selected': c.key == chosen}
            for c in characters
        ]

    def selected_character(self, folder: GameFolder) -> CharacterResults | None:
        """The configured character; an unset or vanished choice falls back to the default and is saved."""
        characters = folder.characters()
        with self._settings_lock:
            current_dir, current_char = self._settings_pair()
            chosen = next((c for c in characters if c.key == current_char), None)
            if chosen is None:
                chosen = default_character(characters)
                if chosen is not None and (not current_dir or current_dir == str(folder.game_dir)):
                    _write_json(self.settings_path, {'game_dir': str(folder.game_dir), 'character': chosen.key})
        return chosen

    # -- thread

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name='game-sync', daemon=True)
            self._thread.start()

    def close(self, wait: float = 3) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(wait)

    def trigger(self) -> None:
        self._wake.set()

    def sync_now(self) -> dict:
        """Run one pass right away (waiting for a background pass in progress) and report it."""
        try:
            return self.run_once(retry_catalog=True)
        except Exception as error:  # shown to the user, like the background loop does
            self._set(state='error', last_error=str(error))
            return self.status()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self.game_dir():
                try:
                    self.run_once()
                except Exception as error:  # keep following; the GUI shows the reason
                    self._set(state='error', last_error=str(error))
            self._wake.wait(self.interval)
            self._wake.clear()

    def _set(self, **changes) -> None:
        with self._lock:
            self._status.update(changes)

    def _clear_catalog_failure(self) -> None:
        with self._lock:
            self._failed_catalog = None

    def _cached_catalog_error(self, key: tuple) -> str | None:
        with self._lock:
            if self._failed_catalog is not None and self._failed_catalog[0] == key:
                return self._failed_catalog[1]
        return None

    def _remember_catalog_failure(self, key: tuple, message: str) -> None:
        with self._lock:
            self._failed_catalog = (key, message)

    def status(self) -> dict:
        with self._lock:
            status = json.loads(json.dumps(self._status, ensure_ascii=False))
        status['game_dir'], status['character'] = self._settings_pair()
        selected = next((c for c in status.get('characters', []) if c.get('selected')), None)
        status['character_name'] = selected['name'] if selected else None
        status['character_label'] = selected['label'] if selected else None
        return status

    # -- one pass

    @contextmanager
    def _write(self):
        if not self.write_lock.acquire(timeout=30):
            raise RuntimeError('歌曲庫正在更新，稍後自動重試。')
        try:
            with LibraryDatabase(self.database) as library:
                db = library.connection
                db.execute('BEGIN IMMEDIATE')
                try:
                    yield db
                    check_integrity(db)
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise
        finally:
            self.write_lock.release()

    def run_once(self, *, retry_catalog: bool = False) -> dict:
        with self._run_lock:
            if retry_catalog:
                self._clear_catalog_failure()
            game_dir = self.game_dir()
            if not game_dir:
                return self.status()
            try:
                folder = resolve(game_dir)
            except GameFolderError as error:
                self._set(state='error', last_error=str(error))
                return self.status()
            state_exists = self.state_path.is_file()
            raw_state = _read_json(self.state_path, None) if state_exists else None
            before_state = (
                json.dumps(raw_state, ensure_ascii=False, sort_keys=True)
                if isinstance(raw_state, dict)
                else None
            )
            state = raw_state
            if not isinstance(state, dict) or state.get('game_dir') != str(folder.game_dir):
                state = {'game_dir': str(folder.game_dir), 'files': {}, 'catalog': {}, 'pending': {}, 'rejected': []}
            state.setdefault('files', {})
            state.setdefault('catalog', {})
            state.setdefault('pending', {})
            state['rejected'] = _normalize_rejected(state.get('rejected'))
            self._set(state='syncing', last_error=None)
            stamps = _catalog_stamps(folder)
            failure_key = _catalog_failure_key(folder, stamps)
            catalog_up_to_date = (
                stamps == state['catalog'].get('stamps')
                and bool(state['catalog'].get('stats'))
                and state['catalog'].get('version') == CATALOG_SYNC_VERSION
            )
            catalog_error = None
            if catalog_up_to_date:
                self._clear_catalog_failure()
                catalog_stats = None
            else:
                cached_error = self._cached_catalog_error(failure_key)
                if cached_error is not None:
                    catalog_stats = None
                    catalog_error = cached_error
                else:
                    try:
                        catalog_stats = self._sync_catalog(folder, state, stamps=stamps)
                        self._clear_catalog_failure()
                    except (OSError, ValueError, sqlite3.DatabaseError) as error:
                        catalog_stats = None
                        catalog_error = '歌單同步失敗：' + str(error)
                        self._remember_catalog_failure(failure_key, catalog_error)
            imported, rejected = self._sync_results(folder, state)
            state['rejected'] = _merge_rejected(state.get('rejected'), rejected)
            after_state = json.dumps(state, ensure_ascii=False, sort_keys=True)
            if not state_exists or after_state != before_state:
                _write_json(self.state_path, state)
            characters = self._character_list(folder.characters(), self.character())
            with self._lock:
                self._status['imported_total'] += len(imported)
                if imported:
                    self._status['last_imported'] = (imported + self._status['last_imported'])[:20]
                self._status['rejected'] = list(state['rejected'])
                self._status['pending'] = _pending_status(state['pending'])
                if catalog_stats is not None:
                    self._status['catalog'] = catalog_stats
                self._status['characters'] = characters
                self._status['last_run'] = {
                    'imported': len(imported), 'rejected': len(rejected), 'pending': len(state['pending']),
                    'catalog_changed': catalog_stats is not None,
                }
                self._status.update(state='watching', last_sync_at=utc_now(), last_error=catalog_error)
            return self.status()

    def _sync_catalog(self, folder: GameFolder, state: dict, *, stamps: dict | None = None) -> dict | None:
        if stamps is None:
            stamps = _catalog_stamps(folder)
        if (stamps == state['catalog'].get('stamps') and state['catalog'].get('stats')
                and state['catalog'].get('version') == CATALOG_SYNC_VERSION):
            return None
        cache = song_cache.read(folder.song_cache) if folder.song_cache.is_file() else None
        official_catalog = _read_official_catalog(folder.song_table)
        stats: dict[str, object] = {
            'official_added': 0,
            'official_updated': 0,
            'official_difficulties_changed': 0,
        }
        if official_catalog is not None or cache is not None:
            with self._write() as db:
                if official_catalog is not None:
                    stats.update(sync_official(db, folder.song_table, catalog=official_catalog))
                if cache is not None:
                    stats.update(sync_external(db, cache))
        if cache is not None:
            stats['cache_version'] = cache.version
            stats['cache_roots'] = cache.roots
        else:
            stats['cache_missing'] = str(folder.song_cache)
        stats['synced_at'] = utc_now()
        state['catalog'] = {'stamps': stamps, 'stats': stats, 'version': CATALOG_SYNC_VERSION}
        return stats

    def _sync_results(self, folder: GameFolder, state: dict):
        imported: list[dict] = []
        rejected: list[dict] = []
        work = []
        # Only the chosen character: bests and lamps are per library, not per player.
        selected = self.selected_character(folder)
        for character in [selected] if selected is not None else []:
            path = character.path
            if not path.is_file():
                continue
            key = str(path)
            entry = state['files'].get(key, {})
            offset = entry.get('offset', 0)
            size = path.stat().st_size
            if size < offset:
                offset = 0  # replaced or truncated: start over; already imported lines are skipped
            pending = {k: v for k, v in state['pending'].items() if k.rsplit('#', 1)[0] == key}
            if size == offset and not pending:
                continue
            with open(path, 'rb') as handle:  # plain open never blocks the game's appends
                handle.seek(offset)
                data = handle.read()
            end = data.rfind(b'\n')
            lines = []
            if end >= 0:
                position = offset
                for raw in data[:end + 1].split(b'\n')[:-1]:
                    lines.append((position, raw.rstrip(b'\r')))
                    position += len(raw) + 1
            work.append((key, offset + end + 1 if end >= 0 else offset, lines, pending))
        if not work:
            return imported, rejected

        backup: dict = {}
        with self._write() as db:
            batches = []
            for key, new_offset, lines, pending in work:
                retry = [(int(k.rsplit('#', 1)[1]), v['line'].encode('utf-8')) for k, v in pending.items()]
                todo = [
                    (position, normalized)
                    for position, raw in retry + lines
                    if (normalized := _normalize_line(raw)).strip()
                ]
                batches.append((key, new_offset, todo))
            resolver = _Resolver(db, folder)
            for key, new_offset, todo in batches:
                for position, raw in todo:
                    pending_key = f'{key}#{position}'
                    try:
                        data = parse_line(raw)
                        result = _import_with_backup(
                            db, self.database, backup, data, raw, source_path=key, offset=position, resolver=resolver,
                        )
                        state['pending'].pop(pending_key, None)
                        if result is not None:
                            song = data['song']
                            imported.append({
                                **result, 'title': song.get('title'), 'player': data.get('player'), 'at': data.get('at'),
                            })
                    except Unresolved as error:
                        state['pending'][pending_key] = {'line': raw.decode('utf-8', 'replace'), 'reason': str(error)}
                    except (ResultLineError, ValueError, sqlite3.IntegrityError) as error:
                        state['pending'].pop(pending_key, None)
                        rejected.append({'file': key, 'offset': position, 'reason': str(error), **line_details(raw)})
                state['files'][key] = {'offset': new_offset}
        # _write commits the entire batch before any client can see a receipt.
        for record in imported:
            self.event_feed.publish(record['record_id'])
        if backup:
            prune_backups(self.database, BACKUP_LABEL, newest=backup['path'], keep=KEEP_BACKUPS)
        return imported, rejected

    def _read_rejected_line(self, folder: GameFolder, file_str, offset) -> tuple[bytes | None, str | None]:
        if not isinstance(file_str, str) or not file_str or type(offset) is not int or offset < 0:
            return None, '紀錄位置資料不正確'
        profile_root = folder.profile_dir.resolve()
        candidate = Path(file_str)
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            return None, '找不到原本的成績紀錄檔'
        if candidate.is_symlink() or not resolved.is_file() or resolved.name != 'results.jsonl':
            return None, '紀錄檔路徑不在角色資料目錄內'
        if not resolved.is_relative_to(profile_root):
            return None, '紀錄檔路徑不在角色資料目錄內'
        try:
            if offset >= resolved.stat().st_size:
                return None, '成績紀錄檔已變短，原位置無資料'
            with open(resolved, 'rb') as handle:
                handle.seek(offset)
                raw = handle.readline()
        except OSError as error:
            return None, str(error)
        if not raw.endswith(b'\n'):
            return None, '該行紀錄尚未寫入完成'
        normalized = _normalize_line(raw.rstrip(b'\r\n'))
        if not normalized.strip():
            return None, '原位置沒有有效成績內容'
        return normalized, None

    def retry_rejected(self) -> dict:
        with self._run_lock:
            game_dir = self.game_dir()
            if not game_dir:
                return {'attempted': 0, 'imported': 0, 'unresolved': 0, 'still_rejected': 0}
            folder = resolve(game_dir)
            state = _read_json(self.state_path, {})
            if not isinstance(state, dict) or state.get('game_dir') != str(folder.game_dir):
                return {'attempted': 0, 'imported': 0, 'unresolved': 0, 'still_rejected': 0}
            state.setdefault('files', {})
            state.setdefault('catalog', {})
            state.setdefault('pending', {})
            entries = _normalize_rejected(state.get('rejected'))
            if not entries:
                return {'attempted': 0, 'imported': 0, 'unresolved': 0, 'still_rejected': 0}

            attempted = 0
            imported_count = 0
            unresolved_count = 0
            still_rejected_count = 0
            imported_records: list[dict] = []
            remaining_rejected: list[dict] = []
            readable: list[tuple[dict, bytes]] = []

            for entry in entries:
                attempted += 1
                raw, read_error = self._read_rejected_line(folder, entry.get('file'), entry.get('offset'))
                if read_error is not None:
                    remaining_rejected.append({**entry, 'reason': read_error})
                    still_rejected_count += 1
                else:
                    readable.append((entry, raw))

            backup: dict = {}
            if readable:
                with self._write() as db:
                    resolver = _Resolver(db, folder)
                    for entry, raw in readable:
                        file_str = entry['file']
                        offset = entry['offset']
                        pending_key = f'{file_str}#{offset}'
                        try:
                            data = parse_line(raw)
                            result = _import_with_backup(
                                db, self.database, backup, data, raw,
                                source_path=file_str, offset=offset, resolver=resolver,
                            )
                            state['pending'].pop(pending_key, None)
                            if result is not None:
                                song = data['song']
                                imported_records.append({
                                    **result,
                                    'title': song.get('title'),
                                    'player': data.get('player'),
                                    'at': data.get('at'),
                                })
                                imported_count += 1
                        except Unresolved as error:
                            state['pending'][pending_key] = {
                                'line': raw.decode('utf-8', 'replace'),
                                'reason': str(error),
                            }
                            unresolved_count += 1
                        except (ResultLineError, ValueError, sqlite3.IntegrityError) as error:
                            state['pending'].pop(pending_key, None)
                            remaining_rejected.append({
                                'file': file_str,
                                'offset': offset,
                                'reason': str(error),
                                **line_details(raw),
                            })
                            still_rejected_count += 1

            state['rejected'] = _normalize_rejected(remaining_rejected)
            _write_json(self.state_path, state)
            for record in imported_records:
                self.event_feed.publish(record['record_id'])
            if backup:
                prune_backups(self.database, BACKUP_LABEL, newest=backup['path'], keep=KEEP_BACKUPS)
            with self._lock:
                self._status['imported_total'] += len(imported_records)
                if imported_records:
                    self._status['last_imported'] = (imported_records + self._status['last_imported'])[:20]
                self._status['rejected'] = list(state['rejected'])
                self._status['pending'] = _pending_status(state['pending'])
            return {
                'attempted': attempted,
                'imported': imported_count,
                'unresolved': unresolved_count,
                'still_rejected': still_rejected_count,
            }

    def rescan(self) -> dict:
        """Read the chosen character's whole results.jsonl again from the first line.

        Safe to repeat: a line that is already saved is found by its hash (already_imported) and
        skipped, so this never stores a play twice. It finds lines an older version skipped
        without listing them, and fills in details for lines listed before details were kept."""
        with self._run_lock:
            state = _read_json(self.state_path, None)
            if isinstance(state, dict):
                state['files'] = {}
                state['rejected'] = []
                _write_json(self.state_path, state)
            self._set(rejected=[])
            with self._lock:
                imported_before = self._status['imported_total']
        status = self.sync_now()
        # A background pass may have done the reading first; count everything since the click.
        status['last_run'] = dict(
            status.get('last_run') or {},
            imported=status['imported_total'] - imported_before,
            rejected=len(status['rejected']),
        )
        return status

    def report(self) -> str:
        """Plain text for the maintainer: no paths, no player, character or account names."""
        status = self.status()
        private = [status.get('game_dir'), str(Path.home()), os.environ.get('USERNAME'), os.environ.get('USERPROFILE')]
        for character in status.get('characters') or []:
            private += [character.get('key'), character.get('label'), character.get('name'), character.get('account')]
        private = sorted({value for value in private if isinstance(value, str) and len(value) >= 2}, key=len, reverse=True)

        def clean(text) -> str:
            text = PATH_PATTERN.sub('<路徑>', str(text or ''))
            for value in private:
                text = re.sub(re.escape(value), '<名字>', text, flags=re.IGNORECASE)
            return text

        catalog = status.get('catalog') or {}
        lines = [
            '熱舞成績工具 遊戲同步回報（已去除路徑與名字）',
            f'版本 {__version__} · 產生於 {utc_now()}',
            f'狀態 {status.get("state")} · 最後檢查 {status.get("last_sync_at") or "—"}',
            f'這次開啟新增 {status.get("imported_total", 0)} 筆 · 等歌單 {len(status["pending"])} 筆'
            f' · 未存 {len(status["rejected"])} 筆（最多記 {MAX_REJECTED} 筆）',
            f'歌單快取版本 {catalog.get("cache_version", "—")}',
        ]
        if status.get('last_error'):
            lines.append('錯誤：' + clean(status['last_error']))
        for kind, items in (('未存', status['rejected']), ('等歌單', status['pending'])):
            for item in items:
                lines += ['', f'[{kind}] ' + describe_line(item), '  原因：' + clean(item.get('reason'))]
        return '\n'.join(lines) + '\n'


def describe_line(item: dict) -> str:
    """One readable line: where, when, which song and chart, and the judgements."""
    parts = ['位置 ' + str(item.get('offset', '—')), str(item.get('at') or '時間不明'), str(item.get('title') or '歌名不明')]
    chart = ' '.join(str(v) for v in (item.get('difficulty'), 'LV' + str(item['level']) if 'level' in item else None) if v)
    if chart:
        parts.append(chart)
    if item.get('grade'):
        parts.append(str(item['grade']))
    counts = [item.get(key) for key in ('perfect', 'cool', 'bad', 'miss')]
    if all(type(value) is int for value in counts):
        judged = f'判定 P{counts[0]} C{counts[1]} B{counts[2]} M{counts[3]} = {sum(counts)}'
        if 'chart_judged' in item:
            judged += f' / 整首 {item["chart_judged"]}'
        parts.append(judged)
    if 'max_combo' in item:
        parts.append(f'連擊 {item["max_combo"]}')
    if item.get('failed'):
        parts.append('沒過關')
    if item.get('online'):
        parts.append('連線')
    return ' · '.join(parts)


# ---------------------------------------------------------------- folder picker

PICK_SCRIPT = r'''
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = $env:DANCE_PICK_TITLE
$dialog.ShowNewFolderButton = $false
$start = $env:DANCE_PICK_START
if ($start -and (Test-Path -LiteralPath $start -PathType Container)) { $dialog.SelectedPath = $start }
if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
  [Console]::Out.Write($dialog.SelectedPath)
}
$owner.Dispose()
'''
PICK_TIMEOUT = 600
_pick_lock = threading.Lock()


def pick_folder(initial: str = '') -> str | None:
    """Windows' own folder window, opened by the tool on this computer. None when cancelled.

    PowerShell instead of tkinter: the packaged exe is built without tkinter (BuildExe.cmd), and a
    separate process keeps the dialog off the web server's threads."""
    if sys.platform != 'win32':
        raise GameFolderError('這台電腦開不了選資料夾的視窗，請直接貼上路徑。')
    if not _pick_lock.acquire(blocking=False):
        raise GameFolderError('選資料夾的視窗已經開著了，請先在那個視窗選好。')
    try:
        powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
        encoded = base64.b64encode(PICK_SCRIPT.encode('utf-16-le')).decode('ascii')
        # Text reaches the script only through environment variables, never inside the command.
        env = dict(os.environ, DANCE_PICK_TITLE='選有 dance.exe 的遊戲資料夾', DANCE_PICK_START=initial or '')
        try:
            result = subprocess.run(
                [str(powershell), '-NoProfile', '-NonInteractive', '-STA', '-EncodedCommand', encoded],
                capture_output=True, env=env, timeout=PICK_TIMEOUT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        except subprocess.TimeoutExpired as error:
            raise GameFolderError('選資料夾的視窗開太久了，請再按一次。') from error
        except OSError as error:
            raise GameFolderError('打不開選資料夾的視窗，請直接貼上路徑。') from error
        if result.returncode != 0:
            raise GameFolderError('打不開選資料夾的視窗，請直接貼上路徑。')
        return result.stdout.decode('utf-8', 'replace').strip() or None
    finally:
        _pick_lock.release()
