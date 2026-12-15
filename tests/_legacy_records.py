"""Trigger-validated legacy OCR record seeding for shared-behavior tests.

Seeds historical play_sessions and play_records rows directly via SQLite with
all schema CHECK constraints and triggers active, without importing any OCR
product or test modules.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
from types import SimpleNamespace
from uuid import uuid4
import zlib

from dance_results.achievements import empty_progress, feedback, progress_for_songs
from dance_results.bests_policy import EX_POLICY
from dance_results.database import LibraryDatabase
from dance_results.library_service import LibraryService
from dance_results.migrations_v3 import migrate_v2
from dance_results.migrations_v4 import migrate_v3
from dance_results.migrations_v5 import migrate_v4
from dance_results.scanner import scan_library
from dance_results.score_comparison import completed_basis, comparison
from dance_results.scoring import calculate
from dance_results.songs import catalog_display_title, evidence_titles
from dance_results.sqlite_safety import audit, projection
from dance_results.submissions import SubmissionService

_UNSET = object()

DEFAULT_SONGS = (
    ('Folder A', 'JOINT'),
    ('Folder B', 'JOINT'),
    ('多語言', '中文 日本語 English☆'),
)


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', crc)


def make_png(tag: bytes = b'') -> bytes:
    """Build a valid 1x1 RGB PNG in pure stdlib (no Pillow dependency)."""
    ihdr = struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b'\x00\x80\x80\x80')
    chunks = [
        b'\x89PNG\r\n\x1a\n',
        _png_chunk(b'IHDR', ihdr),
        _png_chunk(b'IDAT', idat),
    ]
    if tag:
        chunks.append(_png_chunk(b'tEXt', b'Comment\x00' + tag))
    chunks.append(_png_chunk(b'IEND', b''))
    return b''.join(chunks)


DEFAULT_PNG = make_png()


def sha256_hex(data: bytes | str) -> str:
    raw = data.encode('utf-8') if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def write_session_png(
    monitor_dir: Path,
    session_id: str,
    *,
    png_bytes: bytes | None = None,
) -> tuple[Path, str]:
    folder = Path(monitor_dir) / 'sessions' / session_id
    folder.mkdir(parents=True, exist_ok=True)
    path = (folder / 'result.png').resolve()
    payload = DEFAULT_PNG if png_bytes is None else png_bytes
    path.write_bytes(payload)
    return path, sha256_hex(payload)


def result_values(**changes):
    """Default judged result values matching legacy review test fixtures."""
    values = {
        'perfect': 10,
        'cool': 1,
        'bad': 0,
        'miss': 0,
        'max_combo': 11,
        'game_score': 900,
        'grade': 'A+',
        'completion_status': 'COMPLETED',
        'game_level': 17,
        'total_notes': 11,
        'difficulty': 'HARD',
    }
    values.update(changes)
    return values


def make_submission_service(
    db_path: Path,
    monitor_dir: Path | None = None,
) -> SubmissionService:
    reviews = (
        SimpleNamespace(directory=Path(monitor_dir))
        if monitor_dir is not None
        else None
    )
    return SubmissionService(LibraryService(db_path), reviews)


def create_catalog(
    base: Path,
    songs: tuple[tuple[str, str], ...] = DEFAULT_SONGS,
) -> tuple[Path, Path, Path]:
    """Create a disposable scanned library + empty monitor directory."""
    db_path = base / 'library.sqlite3'
    root = base / 'SONG'
    for folder_name, title in songs:
        directory = root / 'Pack A' / folder_name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'song.sm').write_text('#TITLE:' + title + ';', encoding='utf-8')
    with LibraryDatabase(db_path) as lib:
        lib.sync(scan_library(root))
    monitor_dir = base / 'monitor'
    monitor_dir.mkdir(parents=True, exist_ok=True)
    return db_path, root, monitor_dir


def setup_v5_migration_db(case) -> None:
    """Build a populated Schema 5 SQLite database without importing test_gui."""
    from tests import test_connect_final as connect_fixture

    connect_fixture.ConnectFinalTests.setUp(case)
    with closing(sqlite3.connect(case.path)) as db:
        migrate_v2(db, case.path, new_database=True)
        db.execute(
            'CREATE TABLE extra_history('
            'id INTEGER PRIMARY KEY,'
            'difficulty_id INTEGER REFERENCES game_difficulties(difficulty_id))'
        )
        db.execute('INSERT INTO extra_history VALUES(501,301)')
        db.execute('CREATE INDEX user_level_index ON game_difficulties(game_level)')
        db.execute(
            'CREATE VIEW user_difficulties AS '
            'SELECT difficulty_id FROM game_difficulties'
        )
        db.commit()
        migrate_v3(db, case.path, new_database=True)
        migrate_v4(db, case.path, new_database=True)
        case.columns = projection(db)
        case.before = audit(db)


def teardown_v5_migration_db(case) -> None:
    from tests import test_connect_final as connect_fixture

    connect_fixture.ConnectFinalTests.tearDown(case)


def _insert_into_connection(
    db: sqlite3.Connection,
    *,
    song_id: int = 1,
    difficulty: str = 'HARD',
    perfect: int = 10,
    cool: int = 1,
    bad: int = 0,
    miss: int = 0,
    max_combo: int | None = None,
    game_score: int = 900,
    grade: str = 'A+',
    completion_status: str = 'COMPLETED',
    game_level: int | None = _UNSET,
    total_notes: int | None = _UNSET,
    scoring_policy: str = 'independent-max-v2',
    confirmation_method: str = 'manual_review',
    play_mode: str = 'single',
    player_name: str = 'TC',
    played_at: str = '2026-10-22T00:01:36+00:00',
    confirmed_at: str = '2026-10-22T00:02:00+00:00',
    session_id: str | None = None,
    review_id: str | None = None,
    review_revision: int | None = None,
    monitor_dir: Path | None = None,
    png_bytes: bytes | None = None,
    screenshot_path: str | None = None,
    screenshot_sha256: str | None = None,
    notes_verified: bool | None = None,
    note_exception: bool = False,
    full_notes_source: str | None = _UNSET,
    ocr_title: str | None = _UNSET,
    selection_title: str | None = _UNSET,
    display_song_title: str | None = _UNSET,
    previous_progress: dict | None = None,
    comparison_override: dict | None = None,
    evidence_overrides: dict | None = None,
    return_record: bool = True,
):
    song_row = db.execute(
        'SELECT s.*, p.name AS pack_name '
        'FROM songs s LEFT JOIN packs p ON p.pack_id=s.pack_id '
        'WHERE s.song_id=?',
        (song_id,),
    ).fetchone()
    if song_row is None:
        raise ValueError(f'Unknown song_id={song_id}')
    song = dict(song_row)

    gd_row = db.execute(
        'SELECT * FROM game_difficulties WHERE song_id=? AND difficulty=?',
        (song_id, difficulty),
    ).fetchone()
    gd = dict(gd_row) if gd_row is not None else None
    gd_id = gd['difficulty_id'] if gd is not None else None
    if song['source_type'] == 'official' and gd is None:
        raise ValueError(
            f'Official song {song_id} has no game_difficulties row for {difficulty}'
        )

    judged = perfect + cool + bad + miss
    if max_combo is None:
        max_combo = perfect + cool
    if game_level is _UNSET:
        if gd is not None and gd['game_level'] is not None:
            game_level = gd['game_level']
        else:
            game_level = 17

    if total_notes is _UNSET:
        if completion_status == 'FAILED':
            total_notes = None
        elif gd is not None and gd['notes_verified'] and gd['total_notes'] is not None:
            total_notes = gd['total_notes']
        else:
            total_notes = judged if judged > 0 else None

    if notes_verified is None:
        notes_verified = total_notes is not None

    values = {
        'perfect': perfect,
        'cool': cool,
        'bad': bad,
        'miss': miss,
        'max_combo': max_combo,
        'game_score': game_score,
        'grade': grade,
        'completion_status': completion_status,
        'game_level': game_level,
        'total_notes': total_notes if notes_verified else None,
        'difficulty': difficulty,
        'player_name': player_name,
        'duration_seconds': 96,
    }

    if scoring_policy == 'custom-judged-v1':
        if completion_status == 'COMPLETED' and judged > 0:
            max_basis = completed_basis(values, True)
            max_basis['context'] = None
        else:
            max_basis = {
                'verified': False,
                'notes': None,
                'source': None,
                'scope': 'this_session_and_review_only',
                'is_official_game_max': False,
            }
    else:
        if notes_verified and isinstance(total_notes, int) and total_notes > 0:
            max_basis = {
                'verified': True,
                'notes': total_notes,
                'source': 'independent',
                'scope': 'this_session_and_review_only',
                'verification_method': 'explicit_independent_max_review',
                'catalog_agreement_is_not_proof': True,
            }
        else:
            max_basis = {
                'verified': False,
                'notes': None,
                'source': None,
                'scope': 'this_session_and_review_only',
            }

    if comparison_override is not None:
        comp = dict(comparison_override)
    else:
        comp = comparison(
            db,
            song_id,
            difficulty,
            judged if completion_status == 'COMPLETED' else None,
            max_basis_notes=max_basis['notes'] if max_basis.get('verified') else None,
            max_basis_policy=max_basis.get('policy'),
        )

    is_custom_completed = (
        scoring_policy == 'custom-judged-v1'
        and completion_status == 'COMPLETED'
        and judged > 0
    )
    score = calculate(
        values,
        notes_verified=bool(notes_verified),
        identity_confirmed=True,
        note_exception=bool(note_exception),
        max_basis=max_basis,
        comparison_conflict=bool(comp['ranking_paused']),
    )

    if score['errors']:
        raise ValueError(f'Invalid legacy score values: {score["errors"]}')

    scoring_version = (
        'custom-judged-v1'
        if is_custom_completed and score.get('max_policy') == 'custom-judged-v1'
        else 'iidx-v2-independent-max'
    )

    if previous_progress is None:
        progress_list = progress_for_songs(db, [song_id])[song_id]
        previous = next(
            (p for p in progress_list if p['difficulty'] == difficulty),
            None,
        )
        if previous is None:
            previous = empty_progress(difficulty)
    else:
        previous = previous_progress

    fb = feedback(
        previous,
        ex_score=score['ex_score'],
        lamp=score['lamp_preview'],
        completion=completion_status,
        comparison_paused=bool(comp['ranking_paused']),
        new_policy=scoring_version == 'custom-judged-v1',
    )

    sid = session_id or str(uuid4())
    rid = review_id or str(uuid4())
    if confirmation_method == 'verified_auto':
        rev = 0 if review_revision is None else review_revision
        automatic = {
            'authorized': True,
            'method': 'revalidated_session_ocr_catalog',
        }
        result_verification = {'confirmed': True, 'source': 'verified_ocr'}
    else:
        if note_exception:
            confirmation_method = 'manual_note_exception'
        rev = 1 if review_revision is None else review_revision
        automatic = {'authorized': False, 'method': None}
        result_verification = {'confirmed': True, 'source': 'explicit_human_review'}

    if monitor_dir is not None and screenshot_path is None:
        png_path, computed_sha = write_session_png(
            monitor_dir, sid, png_bytes=png_bytes
        )
        resolved_path = str(png_path)
        resolved_sha = screenshot_sha256 or computed_sha
    else:
        resolved_path = screenshot_path or f'C:/legacy-monitor/sessions/{sid}/result.png'
        resolved_sha = screenshot_sha256 or sha256_hex(f'img:{sid}')

    sub_hash = sha256_hex(f'sub:{sid}:{rid}:{rev}')

    if gd is not None and gd['notes_verified'] and gd['total_notes'] is not None:
        catalog_total_notes = gd['total_notes']
    elif notes_verified and isinstance(total_notes, int):
        catalog_total_notes = total_notes
    else:
        catalog_total_notes = None

    if completion_status == 'COMPLETED':
        if is_custom_completed:
            note_diff = 0
        elif isinstance(total_notes, int):
            note_diff = judged - total_notes
        else:
            note_diff = None
    else:
        note_diff = None

    if note_exception:
        note_exception_dict = {
            'authorized': True,
            'source': 'manual',
            'scope': 'this_session_and_review_only',
            'difference': note_diff,
            'counting_rule_verified': False,
            'lamp_pending': False,
            'review': {
                'judgments': True,
                'identity': True,
                'source_confirmed': True,
                'difference': True,
                'note': 'legacy test note exception',
            },
        }
        note_status = 'count_discrepancy_pending'
    else:
        note_exception_dict = {
            'authorized': False,
            'source': None,
            'scope': 'this_session_and_review_only',
            'difference': note_diff if note_diff is not None else 0,
            'counting_rule_verified': False,
            'lamp_pending': False,
            'review': {},
        }
        note_status = (
            'failed_partial_judgments'
            if completion_status == 'FAILED'
            else 'consistent'
        )

    note_sources = {
        'status': note_status,
        'max_basis_notes': score['max_basis_notes'],
        'catalog_total_notes': catalog_total_notes,
        'database_total_notes': gd['total_notes'] if gd else None,
        'judged_total': judged,
        'note_count_difference': note_diff,
        'max_basis_verification': max_basis,
    }

    if scoring_version == 'custom-judged-v1':
        db_notes_source = 'completed_judgment_sum'
    elif score['max_score'] is not None:
        db_notes_source = 'game_screen'
    else:
        db_notes_source = None

    if full_notes_source is _UNSET:
        if gd is not None and gd['notes_verified'] and gd['notes_source']:
            resolved_full_notes_source = gd['notes_source']
        elif db_notes_source is not None:
            resolved_full_notes_source = 'manual_game_screen'
        else:
            resolved_full_notes_source = None
    else:
        resolved_full_notes_source = full_notes_source

    default_title = song.get('saved_title') or song.get('latest_title')
    resolved_ocr_title = default_title if ocr_title is _UNSET else ocr_title
    resolved_sel_title = default_title if selection_title is _UNSET else selection_title

    selection_block = (
        {
            'fields': {
                'title': {'value': resolved_sel_title, 'confidence': 0.99},
                'difficulty': {'value': difficulty, 'confidence': 0.99},
                'game_level': {'value': game_level, 'confidence': 0.99},
            },
        }
        if resolved_sel_title is not None
        else None
    )
    session_payload = {
        'session_id': sid,
        'status': 'pending_result',
        'started_at': played_at,
        'ended_at': played_at,
        'song_id': song_id,
        'matching_status': 'confirmed_manual',
        'result': {'state': 'RESULT', 'screenshot': 'result.png'},
        'selection': selection_block,
    }
    review_payload = {
        'schema_version': 1,
        'review_id': rid,
        'session_id': sid,
        'screenshot_sha256': resolved_sha,
        'revision': rev,
        'status': 'confirmed_manual' if rev > 0 else 'pending_review',
        'locked_session': session_payload,
        'ocr': {
            'fields': {
                'title': {'value': resolved_ocr_title, 'confidence': 0.99},
                'game_level': {'value': game_level, 'confidence': 0.99},
            },
            'local_player_status': 'CONFIRMED',
            'multiplayer': play_mode == 'multiplayer',
        },
        'draft': {
            'values': values,
            'song_id': song_id,
            'notes_verified': bool(notes_verified),
            'player_verified': True,
            'identity_reviewed': True,
        },
        'identity_confirmation': {
            'source': 'explicit_user_review',
            'confirmed_at': confirmed_at,
            'song_id': song_id,
        },
    }

    evidence = {
        'review_id': rid,
        'review_revision': rev,
        'review': review_payload,
        'session': session_payload,
        'screenshot_sha256': resolved_sha,
        'screenshot_path': resolved_path,
        'song': song,
        'difficulty': gd,
        'values': values,
        'notes_verified': bool(notes_verified),
        'note_sources': note_sources,
        'note_exception': note_exception_dict,
        'max_basis_verification': max_basis,
        'comparison': comp,
        'lamp_verification': {
            'source': (
                'system_result_judgments'
                if completion_status == 'COMPLETED'
                else 'game_over_evidence'
            ),
            'independent_game_lamp_verified': False,
        },
        'played_at_source': 'session.ended_at',
        'result_verification': result_verification,
        'automatic': automatic,
        'full_notes_source': resolved_full_notes_source,
        'notes_source': resolved_full_notes_source,
        'play_mode': play_mode,
        'player_row_id': 'row-1' if play_mode == 'multiplayer' else 'row-0',
        'warnings': [],
        'submitted_at': confirmed_at,
        'request_hash': sub_hash,
        'ex_comparison_policy': EX_POLICY,
        'scoring_version': scoring_version,
        'achievement_feedback': fb,
    }
    if evidence_overrides:
        evidence.update(evidence_overrides)

    if display_song_title is _UNSET:
        resolved_display_title = catalog_display_title(
            db, song, observed_titles=evidence_titles(evidence)
        )
    else:
        resolved_display_title = display_song_title

    db.execute(
        'INSERT INTO play_sessions('
        'session_id,player_name,play_mode,source_type,local_difficulty,'
        'local_game_level,host_result_level,display_song_title,display_pack_name,'
        'room_status,player_status,evidence_json'
        ") VALUES(?,?,?,?,?,?,?,?,?,'result',?,?)",
        (
            sid,
            player_name,
            play_mode,
            song['source_type'],
            difficulty,
            game_level,
            game_level if play_mode == 'multiplayer' else None,
            resolved_display_title,
            song.get('pack_name'),
            'failed' if completion_status == 'FAILED' else 'completed',
            json.dumps(
                {
                    'original_session': session_payload,
                    'review_id': rid,
                    'player_row_id': evidence['player_row_id'],
                },
                ensure_ascii=False,
            ),
        ),
    )

    record_cols = {
        'session_id': sid,
        'difficulty_id': gd_id,
        'song_id': song_id if gd_id is None else None,
        'played_at': played_at,
        'completion_status': completion_status,
        'perfect': perfect,
        'cool': cool,
        'bad': bad,
        'miss': miss,
        'ex_score': score['ex_score'],
        'max_score': score['max_score'],
        'max_difference': score['difference'],
        'percentage': score['percentage'],
        'lamp_status': score['lamp_preview'],
        'total_notes': score['max_basis_notes'],
        'notes_source': db_notes_source,
        'match_status': 'confirmed',
        'validation_status': 'pending' if score['lamp_preview'] is None else 'verified',
        'game_level': game_level,
        'max_combo': max_combo,
        'game_score': game_score,
        'grade': grade,
        'screenshot_path': resolved_path,
        'screenshot_sha256': resolved_sha,
        'review_id': rid,
        'review_revision': rev,
        'confirmed_at': confirmed_at,
        'confirmation_method': confirmation_method,
        'submission_hash': sub_hash,
        'evidence_json': json.dumps(evidence, ensure_ascii=False),
    }
    cols_sql = ','.join(record_cols)
    marks_sql = ','.join('?' for _ in record_cols)
    record_id = db.execute(
        f'INSERT INTO play_records({cols_sql}) VALUES({marks_sql})',
        tuple(record_cols.values()),
    ).lastrowid

    if return_record:
        return SubmissionService._record(db, record_id)
    return record_id


def insert_legacy_record(db_or_path: sqlite3.Connection | Path, **kwargs):
    """Insert a trigger-validated legacy OCR play_record and return its receipt."""
    if isinstance(db_or_path, sqlite3.Connection):
        return _insert_into_connection(db_or_path, **kwargs)
    with LibraryDatabase(Path(db_or_path)) as lib:
        result = _insert_into_connection(lib.connection, **kwargs)
        lib.connection.commit()
        return result


class LegacyCatalogFixture:
    """Reusable disposable catalog + legacy record helper for shared tests."""

    scoring_policy = 'independent-max-v2'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.db, self.root, self.output = create_catalog(self.base)
        self._seq = 0
        self.played_at = '2026-10-22T00:01:36+00:00'

    def tearDown(self):
        self.temp.cleanup()

    def store(self) -> SubmissionService:
        return make_submission_service(self.db, self.output)

    def seed_record(self, **kwargs):
        self._seq += 1
        kwargs.setdefault('scoring_policy', self.scoring_policy)
        kwargs.setdefault('monitor_dir', self.output)
        kwargs.setdefault('played_at', self.played_at)
        kwargs.setdefault(
            'confirmed_at',
            f'2026-10-22T01:{self._seq // 60:02d}:{self._seq % 60:02d}+00:00',
        )
        return insert_legacy_record(self.db, **kwargs)
