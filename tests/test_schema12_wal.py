from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from dance_results import bests_policy
from dance_results.database import APPLICATION_ID, LibraryDatabase, SCHEMA
from dance_results.library_service import LibraryError, LibraryService
from dance_results.migrations import migrate_v1
from dance_results.migrations_v3 import migrate_v2
from dance_results.migrations_v4 import migrate_v3
from dance_results.migrations_v5 import migrate_v4
from dance_results.migrations_v6 import migrate_v5
from dance_results.migrations_v7 import migrate_v6
from dance_results.migrations_v8 import migrate_v7
from dance_results.migrations_v9 import migrate_v8
from dance_results.migrations_v10 import migrate_v9
from dance_results.migrations_v11 import migrate_v10
from dance_results.sqlite_safety import (
    audit,
    check_integrity,
    open_readonly_connection,
    verified_backup,
)


SHA64_A = 'a' * 64
SHA64_B = 'b' * 64


def _build_schema10_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript(
            'BEGIN IMMEDIATE;\n'
            + SCHEMA
            + f'\nPRAGMA application_id={APPLICATION_ID};\nPRAGMA user_version=1;\nCOMMIT;'
        )
        for migrate in (
            migrate_v1,
            migrate_v2,
            migrate_v3,
            migrate_v4,
            migrate_v5,
            migrate_v6,
            migrate_v7,
            migrate_v8,
            migrate_v9,
        ):
            migrate(db, path, new_database=True)


def _build_schema11_db(path: Path) -> None:
    _build_schema10_db(path)
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        migrate_v10(db, path, new_database=True)


class _PlanRecordingConnection(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.bests_plans: list[str] = []
        self.created_song_index = False
        self.fail_on_bests_after_index = False

    def execute(self, sql, *args):
        normalized = ' '.join(sql.split())
        if 'CREATE INDEX' in normalized and 'records_song_index' in normalized:
            self.created_song_index = True
        if normalized.startswith('SELECT * FROM difficulty_bests'):
            if self.fail_on_bests_after_index and self.created_song_index:
                raise RuntimeError('injected failure after CREATE INDEX')
            plan = ' '.join(
                str(r[3])
                for r in super().execute('EXPLAIN QUERY PLAN ' + sql).fetchall()
            )
            self.bests_plans.append(plan)
        return super().execute(sql, *args)


def _seed_catalog(db: sqlite3.Connection) -> dict[str, int]:
    db.execute(
        "INSERT INTO library_roots(root_id,path,path_key,created_at,root_kind) "
        "VALUES(1,'official://dance_online/K','official://dance_online/k','2026-01-01T00:00:00Z','official_catalog')"
    )
    db.execute(
        "INSERT INTO library_roots(root_id,path,path_key,created_at,root_kind) "
        "VALUES(2,'C:/Game/SONG','c:/game/song','2026-01-01T00:00:00Z','filesystem')"
    )
    db.execute(
        "INSERT INTO packs(pack_id,root_id,relative_path,path_key,name,pack_type) "
        "VALUES(10,2,'CustomPack','custompack','CustomPack','normal')"
    )
    db.execute(
        "INSERT INTO songs(song_id,root_id,pack_id,relative_folder,folder_key,source_type,"
        "latest_title,saved_title,latest_status,payload_json,is_present,created_at,folder_name,format_status) "
        "VALUES(100,1,NULL,'official/1','official/1','official','Official Song','Official Song','ok','{}',1,'2026-01-01T00:00:00Z','1','unknown')"
    )
    db.execute(
        "INSERT INTO songs(song_id,root_id,pack_id,relative_folder,folder_key,source_type,"
        "latest_title,saved_title,latest_status,payload_json,is_present,created_at,folder_name,format_status) "
        "VALUES(200,2,10,'CustomPack/Charted','custompack/charted','custom','Charted Custom','Charted Custom','ok','{}',1,'2026-01-01T00:00:00Z','Charted','single')"
    )
    db.execute(
        "INSERT INTO songs(song_id,root_id,pack_id,relative_folder,folder_key,source_type,"
        "latest_title,saved_title,latest_status,payload_json,is_present,created_at,folder_name,format_status) "
        "VALUES(300,2,10,'CustomPack/Chartless','custompack/chartless','custom','Chartless Custom','Chartless Custom','ok','{}',1,'2026-01-01T00:00:00Z','Chartless','single')"
    )
    db.execute(
        "INSERT INTO game_difficulties(difficulty_id,song_id,difficulty,game_level,total_notes,notes_source,notes_verified,level_source) "
        "VALUES(1001,100,'HARD',15,100,'official_csv',1,'official_csv')"
    )
    db.execute(
        "INSERT INTO game_difficulties(difficulty_id,song_id,difficulty,game_level,total_notes,notes_source,notes_verified,level_source) "
        "VALUES(2001,200,'HARD',12,100,'manual',1,'manual')"
    )
    db.execute(
        "INSERT INTO game_difficulties(difficulty_id,song_id,difficulty,game_level,total_notes,notes_source,notes_verified,level_source) "
        "VALUES(2002,200,'NORMAL',8,NULL,NULL,0,'manual')"
    )
    db.execute(
        "INSERT INTO game_difficulties(difficulty_id,song_id,difficulty,game_level,total_notes,notes_source,notes_verified,level_source) "
        "VALUES(2003,200,'EASY',4,NULL,NULL,0,'manual')"
    )
    db.commit()
    return {
        'official_song_id': 100,
        'custom_song_id': 200,
        'chartless_song_id': 300,
        'official_hard_id': 1001,
        'custom_hard_id': 2001,
        'custom_normal_id': 2002,
        'custom_easy_id': 2003,
    }


def _make_formal_record(
    session_id: str,
    *,
    song_id_for_evidence: int,
    root_id_for_evidence: int,
    relative_folder_for_evidence: str,
    difficulty: str,
    difficulty_id: int | None,
    record_song_id: int | None = None,
    completion_status: str = 'COMPLETED',
    perfect: int = 80,
    cool: int = 10,
    bad: int = 5,
    miss: int = 5,
    ex_score: int | None = None,
    total_notes: int | None = 100,
    max_score: int | None = 200,
    percentage: float | None = None,
    max_difference: int | None = None,
    lamp_status: str | None = 'CLEAR',
    validation_status: str = 'verified',
    match_status: str = 'confirmed',
    game_level: int | None = 12,
    max_combo: int | None = 85,
    game_score: int | None = 900000,
    confirmation_method: str | None = 'manual_review',
    review_revision: int | None = 1,
    scoring_version: str | None = 'custom-judged-v1',
    comparison_eligible: int | None = 1,
    automatic_authorized: int | None = None,
    catalog_total_notes: int | None = 100,
    note_count_difference: int | None = 0,
    note_exception: dict | None = None,
    achievement_feedback: dict | None = None,
    evidence_overrides: dict | None = None,
    played_at: str = '2026-02-01T12:00:00Z',
) -> tuple[dict, dict]:
    if ex_score is None:
        ex_score = 2 * perfect + cool
    if max_score is not None and percentage is None:
        percentage = 100.0 * ex_score / max_score
    if max_score is not None and max_difference is None:
        max_difference = max_score - ex_score
    judged_total = perfect + cool + bad + miss
    review_id = f'rev-{session_id}'
    sub_hash = hashlib.sha256(session_id.encode('utf-8')).hexdigest()

    evidence: dict = {
        'scoring_version': scoring_version,
        'screenshot_sha256': SHA64_A,
        'song': {
            'song_id': song_id_for_evidence,
            'root_id': root_id_for_evidence,
            'relative_folder': relative_folder_for_evidence,
        },
        'values': {
            'difficulty': difficulty,
            'perfect': perfect,
            'cool': cool,
            'bad': bad,
            'miss': miss,
        },
        'result_verification': {'confirmed': 1},
        'comparison': {'eligible': comparison_eligible},
        'note_sources': {
            'judged_total': judged_total,
            'catalog_total_notes': catalog_total_notes,
            'note_count_difference': note_count_difference,
        },
        'lamp_verification': {'source': 'system_result_judgments'},
        'max_basis_verification': {
            'verified': 1 if max_score is not None else 0,
            'policy': scoring_version,
            'is_official_game_max': 0 if scoring_version == 'custom-judged-v1' else 1,
            'source': (
                'completed_result_judged_total'
                if scoring_version == 'custom-judged-v1'
                else 'official_catalog'
            ),
        },
    }
    if max_score is not None and total_notes is not None:
        evidence['note_sources']['max_basis_notes'] = total_notes
    if automatic_authorized is not None:
        evidence['automatic'] = {'authorized': automatic_authorized}
    if note_exception is not None:
        evidence['note_exception'] = note_exception
    if achievement_feedback is not None:
        evidence['achievement_feedback'] = achievement_feedback
    if evidence_overrides:
        evidence.update(evidence_overrides)

    session = {
        'session_id': session_id,
        'player_name': 'Tester',
        'play_mode': 'single',
        'room_status': 'result',
        'player_status': 'failed' if completion_status == 'FAILED' else 'completed',
    }
    record = {
        'session_id': session_id,
        'song_id': record_song_id,
        'difficulty_id': difficulty_id,
        'played_at': played_at,
        'completion_status': completion_status,
        'perfect': perfect,
        'cool': cool,
        'bad': bad,
        'miss': miss,
        'ex_score': ex_score,
        'max_score': max_score,
        'percentage': percentage,
        'lamp_status': lamp_status,
        'total_notes': total_notes,
        'notes_source': 'completed_judgment_sum' if total_notes is not None else None,
        'match_status': match_status,
        'validation_status': validation_status,
        'evidence_json': json.dumps(evidence, ensure_ascii=False, sort_keys=True),
        'game_level': game_level,
        'max_combo': max_combo,
        'game_score': game_score,
        'max_difference': max_difference,
        'grade': 'A',
        'screenshot_path': 'result.png',
        'screenshot_sha256': SHA64_A,
        'review_id': review_id,
        'review_revision': review_revision,
        'confirmed_at': played_at,
        'confirmation_method': confirmation_method,
        'submission_hash': sub_hash,
    }
    return session, record


def _insert_session_and_record(db: sqlite3.Connection, session: dict, record: dict) -> None:
    db.execute(
        'INSERT INTO play_sessions(session_id,player_name,play_mode,room_status,player_status) '
        'VALUES(:session_id,:player_name,:play_mode,:room_status,:player_status)',
        session,
    )
    cols = ','.join(record.keys())
    params = ','.join(':' + k for k in record.keys())
    db.execute(f'INSERT INTO play_records({cols}) VALUES({params})', record)


class WalAndReadonlyConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.db_path = self.base / 'library.sqlite3'

    def test_writable_library_database_enables_wal_and_busy_timeout(self):
        with LibraryDatabase(self.db_path) as lib:
            self.assertEqual(
                lib.connection.execute('PRAGMA journal_mode').fetchone()[0].lower(),
                'wal',
            )
            self.assertEqual(
                lib.connection.execute('PRAGMA busy_timeout').fetchone()[0],
                10000,
            )
            self.assertEqual(
                lib.connection.execute('PRAGMA user_version').fetchone()[0],
                12,
            )

    def test_open_readonly_connection_enforces_mode_ro_query_only_and_busy_timeout(self):
        from dance_results.database import open_readonly_connection

        with LibraryDatabase(self.db_path):
            pass

        with closing(open_readonly_connection(self.db_path)) as conn:
            self.assertEqual(conn.execute('PRAGMA busy_timeout').fetchone()[0], 10000)
            self.assertEqual(conn.execute('PRAGMA query_only').fetchone()[0], 1)
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 12)
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute(
                    "INSERT INTO library_roots(path,path_key,created_at) VALUES('x','x','now')"
                )

        with closing(open_readonly_connection(self.db_path, timeout=2.5)) as conn:
            self.assertEqual(conn.execute('PRAGMA busy_timeout').fetchone()[0], 2500)
            self.assertEqual(conn.execute('PRAGMA query_only').fetchone()[0], 1)

    def test_readonly_library_database_reads_concurrently_during_writer_transaction(self):
        with LibraryDatabase(self.db_path) as writer:
            _seed_catalog(writer.connection)
            writer.connection.execute('BEGIN IMMEDIATE')
            try:
                writer.connection.execute(
                    "UPDATE songs SET latest_title='Uncommitted' WHERE song_id=200"
                )
                with LibraryDatabase(self.db_path, read_only=True) as reader:
                    self.assertEqual(
                        reader.connection.execute('PRAGMA query_only').fetchone()[0],
                        1,
                    )
                    self.assertEqual(
                        reader.connection.execute('PRAGMA busy_timeout').fetchone()[0],
                        10000,
                    )
                    title = reader.connection.execute(
                        'SELECT latest_title FROM songs WHERE song_id=200'
                    ).fetchone()[0]
                    self.assertEqual(title, 'Charted Custom')
                    with self.assertRaises(sqlite3.OperationalError):
                        reader.connection.execute(
                            "UPDATE songs SET latest_title='Blocked' WHERE song_id=200"
                        )
            finally:
                writer.connection.rollback()

    def test_verified_backup_under_wal_preserves_uncheckpointed_wal_frames(self):
        with LibraryDatabase(self.db_path) as lib:
            db = lib.connection
            _seed_catalog(db)
            wal_file = Path(str(self.db_path) + '-wal')
            self.assertTrue(wal_file.exists())
            self.assertGreater(wal_file.stat().st_size, 0)
            db.execute('BEGIN IMMEDIATE')
            try:
                backup_path = Path(verified_backup(db, self.db_path, 'pre-submit'))
            finally:
                db.rollback()
            self.assertTrue(backup_path.is_file())
            with closing(sqlite3.connect(backup_path)) as backup:
                check_integrity(backup)
                self.assertEqual(audit(backup), audit(db))
                self.assertEqual(
                    backup.execute('PRAGMA user_version').fetchone()[0],
                    12,
                )
                self.assertEqual(
                    backup.execute('PRAGMA journal_mode').fetchone()[0].lower(),
                    'delete',
                )
            self.assertFalse(Path(str(backup_path) + '-wal').exists())
            self.assertFalse(Path(str(backup_path) + '-shm').exists())

    def test_unsupported_database_is_rejected_without_switching_to_wal(self):
        foreign = self.base / 'foreign.sqlite3'
        with closing(sqlite3.connect(foreign)) as db:
            db.execute('CREATE TABLE other(id INTEGER PRIMARY KEY)')
            db.commit()
        with self.assertRaises(ValueError):
            LibraryDatabase(foreign)
        with closing(sqlite3.connect(foreign)) as db:
            self.assertEqual(
                db.execute('PRAGMA journal_mode').fetchone()[0].lower(),
                'delete',
            )

    def test_delete_mode_db_skips_wal_when_folder_forbids_file_creation(self):
        with LibraryDatabase(self.db_path) as lib:
            _seed_catalog(lib.connection)
            lib.connection.execute('PRAGMA journal_mode=DELETE')
        self.assertEqual(self.db_path.read_bytes()[18], 1)

        with patch(
            'dance_results.database.os.open',
            side_effect=PermissionError('Access is denied'),
        ):
            with LibraryDatabase(self.db_path) as lib:
                self.assertEqual(
                    lib.connection.execute('PRAGMA journal_mode').fetchone()[0].lower(),
                    'delete',
                )
                title = lib.connection.execute(
                    'SELECT latest_title FROM songs WHERE song_id=100'
                ).fetchone()[0]
                self.assertEqual(title, 'Official Song')

        self.assertEqual(self.db_path.read_bytes()[18], 1)
        with LibraryDatabase(self.db_path, read_only=True) as reader:
            self.assertEqual(
                reader.connection.execute(
                    'SELECT latest_title FROM songs WHERE song_id=100'
                ).fetchone()[0],
                'Official Song',
            )
        with closing(open_readonly_connection(self.db_path)) as conn:
            self.assertEqual(
                conn.execute('SELECT latest_title FROM songs WHERE song_id=100').fetchone()[0],
                'Official Song',
            )

    def test_existing_db_unable_to_open_raises_chinese_wal_diagnostic(self):
        with LibraryDatabase(self.db_path) as lib:
            _seed_catalog(lib.connection)
        resolved_str = str(self.db_path.resolve())
        raw_error = sqlite3.OperationalError('unable to open database file')

        with patch('dance_results.sqlite_safety.sqlite3.connect', side_effect=raw_error):
            for label, opener in (
                ('open_readonly_connection', lambda: open_readonly_connection(self.db_path)),
                ('LibraryDatabase(read_only=True)', lambda: LibraryDatabase(self.db_path, read_only=True)),
            ):
                with self.subTest(case=label):
                    with self.assertRaises(sqlite3.OperationalError) as raised:
                        opener()
                    msg = str(raised.exception)
                    self.assertIn('無法開啟資料庫', msg)
                    self.assertIn('WAL', msg)
                    self.assertIn('-wal/-shm', msg)
                    self.assertIn(resolved_str, msg)
                    self.assertIn('unable to open database file', msg)
                    self.assertEqual(msg.count('無法開啟資料庫'), 1)
                    self.assertIs(raised.exception.__cause__, raw_error)

        with patch('dance_results.database.sqlite3.connect', side_effect=raw_error):
            with self.assertRaises(sqlite3.OperationalError) as raised:
                LibraryDatabase(self.db_path, read_only=False)
            msg = str(raised.exception)
            self.assertIn('無法開啟資料庫', msg)
            self.assertIn('WAL', msg)
            self.assertIn('-wal/-shm', msg)
            self.assertIn(resolved_str, msg)
            self.assertIn('unable to open database file', msg)
            self.assertIs(raised.exception.__cause__, raw_error)

        missing = self.base / 'missing.sqlite3'
        with self.assertRaises(sqlite3.OperationalError) as raised:
            open_readonly_connection(missing)
        self.assertNotIn('無法開啟資料庫', str(raised.exception))

    def test_non_creatable_folder_acl_keeps_delete_db_openable_and_explains_wal_failure(self):
        restricted = self.base / 'restricted'
        restricted.mkdir()
        wal_db = restricted / 'wal_library.sqlite3'
        delete_db = restricted / 'delete_library.sqlite3'

        with LibraryDatabase(wal_db) as lib:
            _seed_catalog(lib.connection)
        with LibraryDatabase(delete_db) as lib:
            _seed_catalog(lib.connection)
            lib.connection.execute('PRAGMA journal_mode=DELETE')

        self.assertEqual(wal_db.read_bytes()[18], 2)
        self.assertEqual(delete_db.read_bytes()[18], 1)

        if os.name == 'nt':
            who = subprocess.run(
                ['whoami'],
                capture_output=True,
                text=True,
                check=False,
            )
            principal = who.stdout.strip() or os.environ.get('USERNAME', '')
            if not principal:
                self.skipTest('Cannot determine Windows user principal for icacls test')

            def restore_acl() -> None:
                subprocess.run(
                    ['icacls', str(restricted), '/remove:d', principal],
                    capture_output=True,
                    check=False,
                )

            self.addCleanup(restore_acl)
            deny = subprocess.run(
                ['icacls', str(restricted), '/deny', f'{principal}:(WD,AD)'],
                capture_output=True,
                text=True,
                check=False,
            )
            if deny.returncode != 0:
                self.skipTest(f'icacls deny unsupported in this environment: {deny.stderr}')
        else:
            original_mode = restricted.stat().st_mode

            def restore_acl() -> None:
                try:
                    os.chmod(restricted, original_mode)
                except OSError:
                    pass

            self.addCleanup(restore_acl)
            os.chmod(restricted, 0o555)

        try:
            probe = restricted / 'acl_check.tmp'
            try:
                probe.write_text('x', encoding='utf-8')
            except PermissionError:
                pass
            else:
                probe.unlink(missing_ok=True)
                self.skipTest('Folder permission restriction did not block file creation')

            with LibraryDatabase(delete_db, read_only=False) as lib:
                self.assertEqual(
                    lib.connection.execute('PRAGMA journal_mode').fetchone()[0].lower(),
                    'delete',
                )
                self.assertEqual(
                    lib.connection.execute(
                        'SELECT latest_title FROM songs WHERE song_id=100'
                    ).fetchone()[0],
                    'Official Song',
                )
            self.assertEqual(delete_db.read_bytes()[18], 1)

            with LibraryDatabase(delete_db, read_only=True) as reader:
                self.assertEqual(
                    reader.connection.execute(
                        'SELECT latest_title FROM songs WHERE song_id=100'
                    ).fetchone()[0],
                    'Official Song',
                )
            with closing(open_readonly_connection(delete_db)) as conn:
                self.assertEqual(
                    conn.execute(
                        'SELECT latest_title FROM songs WHERE song_id=100'
                    ).fetchone()[0],
                    'Official Song',
                )

            wal_resolved = str(wal_db.resolve())
            for label, opener in (
                ('open_readonly_connection', lambda: open_readonly_connection(wal_db)),
                ('LibraryDatabase(read_only=True)', lambda: LibraryDatabase(wal_db, read_only=True)),
                ('LibraryDatabase(read_only=False)', lambda: LibraryDatabase(wal_db, read_only=False)),
            ):
                with self.subTest(wal_open=label):
                    with self.assertRaises(sqlite3.OperationalError) as raised:
                        opener()
                    msg = str(raised.exception)
                    self.assertIn('無法開啟資料庫', msg)
                    self.assertIn('WAL', msg)
                    self.assertIn('-wal/-shm', msg)
                    self.assertIn(wal_resolved, msg)
                    self.assertIn('unable to open database file', msg)
                    self.assertEqual(msg.count('無法開啟資料庫'), 1)
                    self.assertIsInstance(raised.exception.__cause__, sqlite3.OperationalError)
        finally:
            restore_acl()


class LibraryServiceInterfaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = Path(self.temp.name) / 'library.sqlite3'
        with LibraryDatabase(self.db_path) as lib:
            _seed_catalog(lib.connection)
        self.service = LibraryService(self.db_path)

    def test_public_write_lock_matches_internal_lock_and_blocks_writers(self):
        self.assertIs(self.service.write_lock, self.service._write_lock)
        self.assertTrue(self.service.write_lock.acquire(blocking=False))
        try:
            with self.assertRaises(LibraryError) as raised:
                self.service.save_difficulty(
                    {
                        'root_id': 2,
                        'song_id': 200,
                        'difficulty': 'HARD',
                        'exists': True,
                        'song_folder': 'CustomPack/Charted',
                        'token': 'unused',
                        'game_level': 12,
                        'total_notes': 100,
                    }
                )
            self.assertEqual(raised.exception.status, 409)
        finally:
            self.service.write_lock.release()

    def test_invalidate_cache_clears_cached_catalog(self):
        first = self.service._catalog(None)
        self.assertEqual(len(first), 3)
        self.assertIn(None, self.service._cache)
        self.service.invalidate_cache()
        self.assertEqual(self.service._cache, {})

    def test_stamp_is_stable_across_readonly_open_on_closed_wal_db(self):
        wal_path = Path(str(self.db_path) + '-wal')
        self.assertFalse(wal_path.exists())
        before = self.service._stamp()
        self.service._catalog(None)
        after = self.service._stamp()
        self.assertEqual(before, after)


class BestsPolicyAliasHelperTests(unittest.TestCase):
    def test_alias_helpers_preserve_module_constants_and_parameterize_aliases(self):
        self.assertEqual(bests_policy.ELIGIBLE, bests_policy.eligible_sql('r'))
        self.assertEqual(bests_policy.VERIFIED_EX, bests_policy.verified_ex_sql('r'))
        self.assertEqual(bests_policy.SCORE_ELIGIBLE, bests_policy.score_eligible_sql('r'))
        self.assertEqual(bests_policy.LAMP_ELIGIBLE, bests_policy.lamp_eligible_sql('r'))
        self.assertEqual(bests_policy.NO_VERIFIED, bests_policy.no_verified_sql('r', 'cr'))

        cr_sql = bests_policy.verified_ex_sql('cr')
        self.assertIn('cr.review_id IS NOT NULL', cr_sql)
        self.assertIn('identity_chart.difficulty_id=cr.difficulty_id', cr_sql)
        self.assertIn("identity_song.source_type='custom'", cr_sql)
        self.assertNotIn(' r.', cr_sql)
        self.assertNotIn('(r.', cr_sql)

        with self.assertRaises(ValueError):
            bests_policy.verified_ex_sql('r; DROP TABLE songs')


class Schema12MigrationAndEquivalenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def _populate_representative_records(self, db: sqlite3.Connection) -> None:
        ids = _seed_catalog(db)

        s1, r1 = _make_formal_record(
            'off-clear',
            song_id_for_evidence=ids['official_song_id'],
            root_id_for_evidence=1,
            relative_folder_for_evidence='official/1',
            difficulty='HARD',
            difficulty_id=ids['official_hard_id'],
            completion_status='COMPLETED',
            perfect=70,
            cool=20,
            bad=5,
            miss=5,
            total_notes=100,
            max_score=200,
            lamp_status='CLEAR',
            game_level=15,
            max_combo=70,
            scoring_version='iidx-v2-independent-max',
            played_at='2026-02-01T10:00:00Z',
        )
        _insert_session_and_record(db, s1, r1)

        s2, r2 = _make_formal_record(
            'off-failed-high-ex',
            song_id_for_evidence=ids['official_song_id'],
            root_id_for_evidence=1,
            relative_folder_for_evidence='official/1',
            difficulty='HARD',
            difficulty_id=ids['official_hard_id'],
            completion_status='FAILED',
            perfect=85,
            cool=5,
            bad=0,
            miss=10,
            total_notes=None,
            max_score=None,
            lamp_status='FAILED',
            game_level=15,
            max_combo=85,
            scoring_version='iidx-v2-independent-max',
            played_at='2026-02-01T11:00:00Z',
        )
        _insert_session_and_record(db, s2, r2)

        db.execute(
            "INSERT INTO play_sessions(session_id,player_name,play_mode,room_status,player_status) "
            "VALUES('legacy-hard','Tester','single','result','completed')"
        )
        db.execute(
            "INSERT INTO play_records(session_id,difficulty_id,played_at,completion_status,"
            "perfect,cool,bad,miss,ex_score,lamp_status,match_status,validation_status,evidence_json) "
            "VALUES('legacy-hard',2001,'2026-01-01T00:00:00Z','COMPLETED',100,0,0,0,200,'ACP','confirmed','verified','{}')"
        )
        s3, r3 = _make_formal_record(
            'cust-hard-1',
            song_id_for_evidence=ids['custom_song_id'],
            root_id_for_evidence=2,
            relative_folder_for_evidence='CustomPack/Charted',
            difficulty='HARD',
            difficulty_id=ids['custom_hard_id'],
            completion_status='COMPLETED',
            perfect=80,
            cool=10,
            bad=5,
            miss=5,
            total_notes=100,
            max_score=200,
            lamp_status='CLEAR',
            game_level=12,
            max_combo=85,
            scoring_version='custom-judged-v1',
            played_at='2026-02-01T12:00:00Z',
        )
        _insert_session_and_record(db, s3, r3)

        s4, r4 = _make_formal_record(
            'cust-hard-2',
            song_id_for_evidence=ids['custom_song_id'],
            root_id_for_evidence=2,
            relative_folder_for_evidence='CustomPack/Charted',
            difficulty='HARD',
            difficulty_id=ids['custom_hard_id'],
            completion_status='COMPLETED',
            perfect=90,
            cool=10,
            bad=0,
            miss=0,
            total_notes=100,
            max_score=200,
            lamp_status='AC',
            game_level=12,
            max_combo=100,
            scoring_version='custom-judged-v1',
            played_at='2026-02-01T12:05:00Z',
        )
        _insert_session_and_record(db, s4, r4)

        s5, r5 = _make_formal_record(
            'cust-normal-1',
            song_id_for_evidence=ids['custom_song_id'],
            root_id_for_evidence=2,
            relative_folder_for_evidence='CustomPack/Charted',
            difficulty='NORMAL',
            difficulty_id=ids['custom_normal_id'],
            completion_status='COMPLETED',
            perfect=60,
            cool=20,
            bad=10,
            miss=10,
            total_notes=100,
            max_score=200,
            lamp_status='CLEAR',
            game_level=8,
            max_combo=60,
            scoring_version='custom-judged-v1',
            catalog_total_notes=None,
            played_at='2026-02-01T13:00:00Z',
        )
        _insert_session_and_record(db, s5, r5)

        s6, r6 = _make_formal_record(
            'cust-normal-conflict',
            song_id_for_evidence=ids['custom_song_id'],
            root_id_for_evidence=2,
            relative_folder_for_evidence='CustomPack/Charted',
            difficulty='NORMAL',
            difficulty_id=ids['custom_normal_id'],
            completion_status='COMPLETED',
            perfect=95,
            cool=5,
            bad=1,
            miss=1,
            total_notes=102,
            max_score=204,
            lamp_status=None,
            validation_status='pending',
            game_level=8,
            max_combo=95,
            scoring_version='custom-judged-v1',
            comparison_eligible=0,
            catalog_total_notes=None,
            played_at='2026-02-01T13:05:00Z',
        )
        _insert_session_and_record(db, s6, r6)

        db.execute(
            "INSERT INTO play_sessions(session_id,player_name,play_mode,room_status,player_status) "
            "VALUES('legacy-easy','Tester','single','result','completed')"
        )
        db.execute(
            "INSERT INTO play_records(session_id,difficulty_id,played_at,completion_status,"
            "perfect,cool,bad,miss,ex_score,lamp_status,match_status,validation_status,evidence_json) "
            "VALUES('legacy-easy',2003,'2026-01-01T00:00:00Z','COMPLETED',50,10,0,0,110,'AC','confirmed','verified','{}')"
        )

        s7, r7 = _make_formal_record(
            'chartless-clear',
            song_id_for_evidence=ids['chartless_song_id'],
            root_id_for_evidence=2,
            relative_folder_for_evidence='CustomPack/Chartless',
            difficulty='HARD',
            difficulty_id=None,
            record_song_id=ids['chartless_song_id'],
            completion_status='COMPLETED',
            perfect=70,
            cool=10,
            bad=10,
            miss=10,
            total_notes=100,
            max_score=200,
            lamp_status='CLEAR',
            game_level=14,
            max_combo=70,
            scoring_version='custom-judged-v1',
            catalog_total_notes=None,
            played_at='2026-02-01T14:00:00Z',
        )
        _insert_session_and_record(db, s7, r7)

        s8, r8 = _make_formal_record(
            'chartless-failed-ex',
            song_id_for_evidence=ids['chartless_song_id'],
            root_id_for_evidence=2,
            relative_folder_for_evidence='CustomPack/Chartless',
            difficulty='HARD',
            difficulty_id=None,
            record_song_id=ids['chartless_song_id'],
            completion_status='FAILED',
            perfect=88,
            cool=4,
            bad=0,
            miss=8,
            total_notes=None,
            max_score=None,
            lamp_status='FAILED',
            game_level=14,
            max_combo=88,
            scoring_version='iidx-v2-independent-max',
            catalog_total_notes=None,
            played_at='2026-02-01T14:05:00Z',
        )
        _insert_session_and_record(db, s8, r8)
        db.commit()

    def test_schema11_to_12_migration_creates_index_backup_and_preserves_bests(self):
        db_path = self.base / 'upgrade.sqlite3'
        _build_schema11_db(db_path)
        with closing(sqlite3.connect(db_path)) as db:
            db.execute('PRAGMA foreign_keys=ON')
            self._populate_representative_records(db)
            before = audit(db)
            before_bests = [
                tuple(r)
                for r in db.execute(
                    'SELECT * FROM difficulty_bests ORDER BY song_id, difficulty, difficulty_id'
                )
            ]

        with LibraryDatabase(db_path) as lib:
            db = lib.connection
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 12)
            self.assertEqual(len(lib.migration_results), 1)
            result = lib.migration_results[0]
            self.assertEqual(result['from_version'], 11)
            self.assertEqual(result['to_version'], 12)
            self.assertEqual(result['before'], before)
            self.assertEqual(result['after'], before)
            after_all = audit(db)
            self.assertEqual(
                {k: v for k, v in after_all.items() if k != 'schema_migrations'},
                {k: v for k, v in before.items() if k != 'schema_migrations'},
            )
            self.assertEqual(
                after_all['schema_migrations']['count'],
                before['schema_migrations']['count'] + 1,
            )
            after_bests = [
                tuple(r)
                for r in db.execute(
                    'SELECT * FROM difficulty_bests ORDER BY song_id, difficulty, difficulty_id'
                )
            ]
            self.assertEqual(after_bests, before_bests)

            idx_cols = [
                r[2] for r in db.execute("PRAGMA index_info('records_song_index')").fetchall()
            ]
            self.assertEqual(idx_cols, ['song_id'])
            plan = ' '.join(
                str(r[3])
                for r in db.execute(
                    'EXPLAIN QUERY PLAN SELECT record_id FROM play_records WHERE song_id=300'
                ).fetchall()
            )
            self.assertIn('records_song_index', plan)

            with closing(sqlite3.connect(result['backup_path'])) as backup:
                self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0], 11)
                self.assertEqual(audit(backup), before)

    def test_schema12_failed_migration_rolls_back_cleanly(self):
        from dance_results.migrations_v12 import migrate_v11

        db_path = self.base / 'rollback.sqlite3'
        _build_schema11_db(db_path)
        with closing(sqlite3.connect(db_path)) as db:
            db.execute('PRAGMA foreign_keys=ON')
            self._populate_representative_records(db)
            before = audit(db)
            schema_before = db.execute(
                'SELECT type,name,sql FROM sqlite_master ORDER BY type,name'
            ).fetchall()
            with patch(
                'dance_results.migrations_v12.check_integrity',
                side_effect=[None, RuntimeError('injected v12 failure')],
            ):
                with self.assertRaisesRegex(RuntimeError, 'injected v12 failure'):
                    migrate_v11(db, db_path)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 11)
            self.assertEqual(audit(db), before)
            self.assertEqual(
                db.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name').fetchall(),
                schema_before,
            )

    def test_schema11_and_schema12_view_and_trigger_behavioral_equivalence(self):
        from dance_results.migrations_v12 import migrate_v11

        v11_path = self.base / 'v11.sqlite3'
        v12_path = self.base / 'v12.sqlite3'
        _build_schema11_db(v11_path)
        _build_schema11_db(v12_path)
        with closing(sqlite3.connect(v11_path)) as db11, closing(sqlite3.connect(v12_path)) as db12:
            db11.execute('PRAGMA foreign_keys=ON')
            db12.execute('PRAGMA foreign_keys=ON')
            self._populate_representative_records(db11)
            self._populate_representative_records(db12)
            migrate_v11(db12, v12_path, new_database=True)

            bests_query = 'SELECT * FROM difficulty_bests ORDER BY song_id, difficulty, difficulty_id'
            self.assertEqual(
                db11.execute(bests_query).fetchall(),
                db12.execute(bests_query).fetchall(),
            )
            by_key = {
                (r[1], r[2]): (r[0], r[3], r[4])
                for r in db12.execute(bests_query).fetchall()
            }
            self.assertEqual(by_key[(100, 'HARD')], (1001, 175, 'CLEAR'))
            self.assertEqual(by_key[(200, 'HARD')], (2001, 190, 'AC'))
            self.assertEqual(by_key[(200, 'NORMAL')], (2002, 140, 'CLEAR'))
            self.assertEqual(by_key[(200, 'EASY')], (2003, 110, 'AC'))
            self.assertEqual(by_key[(300, 'HARD')], (None, 180, 'CLEAR'))

            vectors = [
                (
                    'valid_auto_custom',
                    True,
                    _make_formal_record(
                        'vec-auto-ok',
                        song_id_for_evidence=200,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Charted',
                        difficulty='HARD',
                        difficulty_id=2001,
                        perfect=95,
                        cool=5,
                        bad=0,
                        miss=0,
                        total_notes=100,
                        max_score=200,
                        lamp_status='AC',
                        game_level=12,
                        max_combo=100,
                        confirmation_method='verified_auto',
                        review_revision=0,
                        automatic_authorized=1,
                        scoring_version='custom-judged-v1',
                    ),
                ),
                (
                    'invalid_auto_unauth',
                    False,
                    _make_formal_record(
                        'vec-auto-bad',
                        song_id_for_evidence=200,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Charted',
                        difficulty='HARD',
                        difficulty_id=2001,
                        perfect=95,
                        cool=5,
                        bad=0,
                        miss=0,
                        total_notes=100,
                        max_score=200,
                        lamp_status='AC',
                        game_level=12,
                        max_combo=100,
                        confirmation_method='verified_auto',
                        review_revision=0,
                        automatic_authorized=0,
                        scoring_version='custom-judged-v1',
                    ),
                ),
                (
                    'invalid_missing_binding',
                    False,
                    _make_formal_record(
                        'vec-no-bind',
                        song_id_for_evidence=300,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Chartless',
                        difficulty='HARD',
                        difficulty_id=None,
                        record_song_id=None,
                        catalog_total_notes=None,
                    ),
                ),
                (
                    'invalid_song_id_official',
                    False,
                    _make_formal_record(
                        'vec-off-songid',
                        song_id_for_evidence=100,
                        root_id_for_evidence=1,
                        relative_folder_for_evidence='official/1',
                        difficulty='NORMAL',
                        difficulty_id=None,
                        record_song_id=100,
                        game_level=10,
                        catalog_total_notes=None,
                    ),
                ),
                (
                    'invalid_both_ids',
                    False,
                    _make_formal_record(
                        'vec-both-ids',
                        song_id_for_evidence=200,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Charted',
                        difficulty='HARD',
                        difficulty_id=2001,
                        record_song_id=200,
                    ),
                ),
                (
                    'invalid_song_id_existing_chart',
                    False,
                    _make_formal_record(
                        'vec-songid-exists',
                        song_id_for_evidence=200,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Charted',
                        difficulty='HARD',
                        difficulty_id=None,
                        record_song_id=200,
                        catalog_total_notes=None,
                    ),
                ),
                (
                    'invalid_custom_failed',
                    False,
                    _make_formal_record(
                        'vec-custom-fail',
                        song_id_for_evidence=200,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Charted',
                        difficulty='HARD',
                        difficulty_id=2001,
                        completion_status='FAILED',
                        perfect=50,
                        cool=10,
                        bad=0,
                        miss=40,
                        total_notes=None,
                        max_score=None,
                        lamp_status='FAILED',
                        max_combo=50,
                        scoring_version='custom-judged-v1',
                    ),
                ),
                (
                    'invalid_chartless_conflict_eligible',
                    False,
                    _make_formal_record(
                        'vec-chartless-conflict',
                        song_id_for_evidence=300,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Chartless',
                        difficulty='HARD',
                        difficulty_id=None,
                        record_song_id=300,
                        perfect=80,
                        cool=10,
                        bad=5,
                        miss=10,
                        total_notes=105,
                        max_score=210,
                        lamp_status='CLEAR',
                        game_level=14,
                        max_combo=80,
                        scoring_version='custom-judged-v1',
                        comparison_eligible=1,
                        catalog_total_notes=None,
                    ),
                ),
                (
                    'valid_chartless_conflict_paused',
                    True,
                    _make_formal_record(
                        'vec-chartless-conflict-ok',
                        song_id_for_evidence=300,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Chartless',
                        difficulty='HARD',
                        difficulty_id=None,
                        record_song_id=300,
                        perfect=80,
                        cool=10,
                        bad=5,
                        miss=10,
                        total_notes=105,
                        max_score=210,
                        lamp_status=None,
                        validation_status='pending',
                        game_level=14,
                        max_combo=80,
                        scoring_version='custom-judged-v1',
                        comparison_eligible=0,
                        catalog_total_notes=None,
                    ),
                ),
                (
                    'invalid_ineligible_new_score',
                    False,
                    _make_formal_record(
                        'vec-inelig-fb',
                        song_id_for_evidence=200,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Charted',
                        difficulty='NORMAL',
                        difficulty_id=2002,
                        perfect=95,
                        cool=5,
                        bad=1,
                        miss=1,
                        total_notes=102,
                        max_score=204,
                        lamp_status=None,
                        validation_status='pending',
                        game_level=8,
                        max_combo=95,
                        scoring_version='custom-judged-v1',
                        comparison_eligible=0,
                        catalog_total_notes=None,
                        achievement_feedback={'new_score': 1, 'new_lamp': 0},
                    ),
                ),
                (
                    'invalid_max_combo',
                    False,
                    _make_formal_record(
                        'vec-bad-combo',
                        song_id_for_evidence=200,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Charted',
                        difficulty='HARD',
                        difficulty_id=2001,
                        perfect=70,
                        cool=10,
                        bad=10,
                        miss=10,
                        total_notes=100,
                        max_score=200,
                        lamp_status='CLEAR',
                        game_level=12,
                        max_combo=81,
                        scoring_version='custom-judged-v1',
                    ),
                ),
                (
                    'invalid_game_level_mismatch',
                    False,
                    _make_formal_record(
                        'vec-bad-level',
                        song_id_for_evidence=200,
                        root_id_for_evidence=2,
                        relative_folder_for_evidence='CustomPack/Charted',
                        difficulty='HARD',
                        difficulty_id=2001,
                        game_level=99,
                    ),
                ),
                (
                    'invalid_note_diff_no_exception',
                    False,
                    _make_formal_record(
                        'vec-note-diff',
                        song_id_for_evidence=100,
                        root_id_for_evidence=1,
                        relative_folder_for_evidence='official/1',
                        difficulty='HARD',
                        difficulty_id=1001,
                        game_level=15,
                        scoring_version='iidx-v2-independent-max',
                        note_count_difference=2,
                    ),
                ),
            ]

            for label, expected_ok, (session, record) in vectors:
                with self.subTest(vector=label):
                    outcomes = []
                    for db in (db11, db12):
                        try:
                            db.execute('BEGIN')
                            _insert_session_and_record(db, session, record)
                            db.commit()
                            outcomes.append((True, None))
                        except sqlite3.IntegrityError:
                            db.rollback()
                            outcomes.append((False, 'IntegrityError'))
                    self.assertEqual(outcomes[0], outcomes[1])
                    self.assertEqual(outcomes[0][0], expected_ok)

            for label, bad_update in (
                ('update_missing_binding', "UPDATE play_records SET review_id='rev-upd-1', difficulty_id=NULL, song_id=NULL WHERE session_id='legacy-easy'"),
                ('update_bad_combo', "UPDATE play_records SET review_id='rev-upd-2', max_combo=999 WHERE session_id='legacy-easy'"),
            ):
                with self.subTest(update=label):
                    outcomes = []
                    for db in (db11, db12):
                        try:
                            db.execute('BEGIN')
                            db.execute(bad_update)
                            db.commit()
                            outcomes.append(True)
                        except sqlite3.IntegrityError:
                            db.rollback()
                            outcomes.append(False)
                    self.assertEqual(outcomes, [False, False])

            self.assertEqual(
                db11.execute(bests_query).fetchall(),
                db12.execute(bests_query).fetchall(),
            )

    def test_migrate_v11_uses_records_song_index_for_all_bests_queries_and_backups_v11(self):
        from dance_results.migrations_v12 import migrate_v11

        db_path = self.base / 'v11-plan.sqlite3'
        _build_schema11_db(db_path)
        with closing(sqlite3.connect(db_path, factory=_PlanRecordingConnection)) as db:
            db.execute('PRAGMA foreign_keys=ON')
            self._populate_representative_records(db)
            result = migrate_v11(db, db_path)

            self.assertGreaterEqual(len(db.bests_plans), 2)
            for idx, plan in enumerate(db.bests_plans):
                with self.subTest(bests_query_index=idx):
                    self.assertIn('records_song_index', plan)

            with closing(sqlite3.connect(result['backup_path'])) as backup:
                self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0], 11)
                backup_indexes = {
                    r[0]
                    for r in backup.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    ).fetchall()
                }
                self.assertNotIn('records_song_index', backup_indexes)

    def test_migrate_v11_failure_after_create_index_rolls_back_without_index(self):
        from dance_results.migrations_v12 import migrate_v11

        db_path = self.base / 'v11-rollback-after-index.sqlite3'
        _build_schema11_db(db_path)
        with closing(sqlite3.connect(db_path, factory=_PlanRecordingConnection)) as db:
            db.execute('PRAGMA foreign_keys=ON')
            self._populate_representative_records(db)
            before = audit(db)
            schema_before = db.execute(
                'SELECT type,name,sql FROM sqlite_master ORDER BY type,name'
            ).fetchall()
            db.fail_on_bests_after_index = True
            with self.assertRaisesRegex(RuntimeError, 'injected failure after CREATE INDEX'):
                migrate_v11(db, db_path)

            self.assertTrue(db.created_song_index)
            self.assertEqual(len(db.bests_plans), 0)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 11)
            check_integrity(db)
            self.assertEqual(audit(db), before)
            self.assertEqual(
                db.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name').fetchall(),
                schema_before,
            )
            indexes = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            self.assertNotIn('records_song_index', indexes)

    def test_migrate_v10_uses_temp_song_index_for_post_rebuild_bests_and_drops_it(self):
        db_path = self.base / 'v10-plan.sqlite3'
        _build_schema10_db(db_path)
        with closing(sqlite3.connect(db_path, factory=_PlanRecordingConnection)) as db:
            db.execute('PRAGMA foreign_keys=ON')
            _seed_catalog(db)
            db.execute(
                "INSERT INTO play_sessions(session_id,player_name,play_mode,room_status,player_status) "
                "VALUES('v10-rec','Tester','single','result','completed')"
            )
            db.execute(
                "INSERT INTO play_records(session_id,difficulty_id,played_at,completion_status,"
                "perfect,cool,bad,miss,ex_score,lamp_status,match_status,validation_status,evidence_json) "
                "VALUES('v10-rec',1001,'2026-01-01T00:00:00Z','COMPLETED',90,5,3,2,185,'CLEAR','confirmed','verified','{}')"
            )
            db.commit()

            migrate_v10(db, db_path, new_database=True)

            self.assertEqual(len(db.bests_plans), 2)
            self.assertIn('_migrate_v11_temp_song_index', db.bests_plans[1])
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 11)
            check_integrity(db)
            indexes = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            self.assertNotIn('_migrate_v11_temp_song_index', indexes)


if __name__ == '__main__':
    unittest.main()
