"""Score export (CSV / JSON) and verified SQLite backup streaming."""
from __future__ import annotations

from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import shutil
import tempfile

from .library_service import LibraryError
from .play_counts import DIFFICULTY, JOINS, SONG_ID
from .songs import catalog_display_title, record_display_artist, record_display_title
from .sqlite_safety import verified_backup

FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')
CSV_COLUMNS = (
    'record_id',
    'played_at',
    'song_id',
    'title',
    'artist',
    'source_type',
    'pack_name',
    'relative_folder',
    'difficulty',
    'game_level',
    'player_name',
    'play_mode',
    'completion_status',
    'lamp_status',
    'ex_score',
    'max_score',
    'max_difference',
    'percentage',
    'perfect',
    'cool',
    'bad',
    'miss',
    'max_combo',
    'game_score',
    'grade',
    'total_notes',
    'confirmed_at',
    'confirmation_method',
)


def csv_safe_cell(value):
    if value is None:
        return ''
    if isinstance(value, str):
        stripped = value.lstrip(' ')
        if value.startswith(FORMULA_PREFIXES) or stripped.startswith(FORMULA_PREFIXES):
            return "'" + value
        return value
    return value


def export_records(service) -> list[dict]:
    records: list[dict] = []
    with service.open() as library:
        db = library.connection
        songs = {
            row['song_id']: dict(row)
            for row in db.execute(
                'SELECT s.*, p.name AS pack_name, '
                "json_extract(s.payload_json, '$.game_cache.pack_id') AS external_pack_id "
                'FROM songs s LEFT JOIN packs p ON p.pack_id = s.pack_id'
            )
        }
        official_gns = {
            row['song_id']: row['gn']
            for row in db.execute(
                'SELECT song_id, gn FROM official_song_sources '
                "WHERE gn IS NOT NULL AND gn != ''"
            )
        }
        record_pack_ids: dict[int, str] = {}
        for row in db.execute(
            'SELECT ' + SONG_ID + ' AS song_id, '
            "json_extract(r.evidence_json, '$.game_result.song.packId') AS pack_id"
            + JOINS
            + " WHERE json_extract(r.evidence_json, '$.game_result.song.packId') IS NOT NULL "
            "AND json_extract(r.evidence_json, '$.game_result.song.packId') != '' "
            'ORDER BY r.record_id DESC'
        ):
            if row['song_id'] is not None and row['song_id'] not in record_pack_ids:
                record_pack_ids[row['song_id']] = str(row['pack_id'])
        source_artists: dict[int, list[str]] = {}
        for row in db.execute(
            "SELECT song_id, COALESCE(NULLIF(saved_artist, ''), json_extract(payload_json, '$.artist')) AS artist "
            'FROM song_sources ORDER BY source_id'
        ):
            if row['artist']:
                source_artists.setdefault(row['song_id'], []).append(row['artist'])

        title_cache: dict[int, str] = {}
        for row in db.execute(
            'SELECT r.record_id, r.played_at, r.completion_status, r.lamp_status, '
            'r.ex_score, r.max_score, r.max_difference, r.percentage, '
            'r.perfect, r.cool, r.bad, r.miss, r.max_combo, r.game_score, '
            'r.grade, r.total_notes, r.game_level, r.confirmed_at, '
            'r.confirmation_method, r.evidence_json, '
            'p.player_name, p.play_mode, p.display_song_title, p.source_type AS session_source_type, '
            + SONG_ID + ' AS bound_song_id, '
            + DIFFICULTY + ' AS difficulty'
            + JOINS
            + ' ORDER BY julianday(r.played_at) DESC, r.record_id DESC'
        ):
            evidence = json.loads(row['evidence_json'])
            snapshot = evidence.get('song') or {}
            game_song = (evidence.get('game_result') or {}).get('song') or {}
            sid = row['bound_song_id'] if row['bound_song_id'] in songs else None
            if sid is not None:
                song = songs[sid]
                if sid not in title_cache:
                    title_cache[sid] = catalog_display_title(db, song)
                title = title_cache[sid]
                artists = source_artists.get(sid, []) if song['source_type'] != 'official' else []
                artist = ' / '.join(dict.fromkeys(artists)) or song.get('artist') or record_display_artist(evidence)
                source_type = song.get('source_type') or snapshot.get('source_type') or row['session_source_type']
                pack_name = song.get('pack_name') or snapshot.get('pack_name')
                relative_folder = song.get('relative_folder') or snapshot.get('relative_folder')
                official_gn = (
                    official_gns.get(sid)
                    or game_song.get('gn')
                    or snapshot.get('gn')
                    or ''
                ) if source_type == 'official' else ''
                external_pack_id = (
                    song.get('external_pack_id')
                    or game_song.get('packId')
                    or record_pack_ids.get(sid)
                    or ''
                ) if source_type != 'official' else ''
            else:
                title = record_display_title(db, evidence, None, row['display_song_title'])
                artist = record_display_artist(evidence)
                source_type = snapshot.get('source_type') or row['session_source_type']
                pack_name = snapshot.get('pack_name')
                relative_folder = snapshot.get('relative_folder')
                official_gn = (
                    game_song.get('gn') or snapshot.get('gn') or ''
                ) if source_type == 'official' else ''
                external_pack_id = (
                    game_song.get('packId') or ''
                ) if source_type != 'official' else ''

            records.append({
                'record_id': row['record_id'],
                'played_at': row['played_at'],
                'song_id': sid,
                'title': title,
                'artist': artist or '',
                'source_type': source_type or '',
                'official_gn': str(official_gn) if official_gn else '',
                'external_pack_id': str(external_pack_id) if external_pack_id else '',
                'pack_name': pack_name or '',
                'relative_folder': relative_folder or '',
                'difficulty': row['difficulty'] or '',
                'game_level': row['game_level'],
                'player_name': row['player_name'] or '',
                'play_mode': row['play_mode'] or '',
                'completion_status': row['completion_status'] or '',
                'lamp_status': row['lamp_status'] or '',
                'ex_score': row['ex_score'],
                'max_score': row['max_score'],
                'max_difference': row['max_difference'],
                'percentage': row['percentage'],
                'perfect': row['perfect'],
                'cool': row['cool'],
                'bad': row['bad'],
                'miss': row['miss'],
                'max_combo': row['max_combo'],
                'game_score': row['game_score'],
                'grade': row['grade'] or '',
                'total_notes': row['total_notes'],
                'confirmed_at': row['confirmed_at'] or '',
                'confirmation_method': row['confirmation_method'] or '',
            })
    return records


def scores_csv(service) -> bytes:
    records = export_records(service)
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer, lineterminator='\r\n')
    writer.writerow(CSV_COLUMNS)
    for record in records:
        writer.writerow([csv_safe_cell(record.get(column)) for column in CSV_COLUMNS])
    return ('\ufeff' + buffer.getvalue()).encode('utf-8')


def scores_json(service) -> bytes:
    records = export_records(service)
    payload = {
        'exported_at': datetime.now(timezone.utc).isoformat(),
        'record_count': len(records),
        'records': records,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')


@contextmanager
def verified_backup_file(service):
    if not service.path.is_file():
        with service.open():
            pass
    if not service._write_lock.acquire(timeout=15):
        raise LibraryError('資料庫正在更新，請稍後再下載備份。', 409)
    temp_dir = Path(tempfile.mkdtemp(prefix='dance-export-'))
    backup_source: Path | None = None
    try:
        try:
            with service.open(False) as library:
                db = library.connection
                db.execute('BEGIN IMMEDIATE')
                try:
                    backup_source = Path(verified_backup(db, service.path, 'export'))
                finally:
                    if db.in_transaction:
                        db.rollback()
        finally:
            service._write_lock.release()
        staged = temp_dir / 'dance-library-backup.sqlite3'
        shutil.move(str(backup_source), str(staged))
        backup_source = None
        yield staged
    finally:
        if backup_source is not None:
            backup_source.unlink(missing_ok=True)
        shutil.rmtree(temp_dir, ignore_errors=True)
