"""Query batching ceilings, semantic parity, and IN-clause chunking."""
from pathlib import Path
import re
import sqlite3
import tempfile
from contextlib import closing
import unittest
from unittest.mock import patch

from dance_results.achievements import best_lamps_for_songs, progress_for_songs
from dance_results.database import LibraryDatabase
from dance_results.library_service import LibraryService
from dance_results.submissions import SubmissionService
from tests._legacy_records import insert_legacy_record


class SqlCounter:
    def __init__(self):
        self.statements = []

    def __enter__(self):
        real_connect = sqlite3.connect
        statements = self.statements

        def tracked_connect(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn

        self._patch = patch('sqlite3.connect', side_effect=tracked_connect)
        self._patch.start()
        return self

    def __exit__(self, *args):
        self._patch.stop()


def _insert_formal_record(
    db, *, session_id, song, gd, difficulty, perfect, cool, bad, miss,
    completion='COMPLETED', played_at='2026-11-17T12:00:00+00:00',
    confirmed_at='2026-11-17T12:00:05+00:00', player_name='TC',
    scoring_version='iidx-v2-independent-max', notes=None,
    comparison_eligible=True, previous_progress=None,
):
    scoring_policy = (
        'custom-judged-v1'
        if scoring_version == 'custom-judged-v1'
        else 'independent-max-v2'
    )
    resolved_notes = notes
    if resolved_notes is None:
        resolved_notes = gd['total_notes'] if gd is not None else None
    comp_override = {
        'policy': 'custom-judged-v1',
        'status': 'consistent' if comparison_eligible else 'conflict',
        'eligible': comparison_eligible,
        'ranking_paused': not comparison_eligible,
    }
    return insert_legacy_record(
        db,
        song_id=song['song_id'],
        difficulty=difficulty,
        perfect=perfect,
        cool=cool,
        bad=bad,
        miss=miss,
        max_combo=perfect + cool,
        game_score=(2 * perfect + cool) * 10,
        grade='F' if completion == 'FAILED' else 'A+',
        completion_status=completion,
        game_level=gd['game_level'] if gd and gd['game_level'] is not None else 12,
        total_notes=resolved_notes,
        notes_verified=resolved_notes is not None or scoring_policy == 'custom-judged-v1',
        scoring_policy=scoring_policy,
        player_name=player_name,
        played_at=played_at,
        confirmed_at=confirmed_at,
        session_id=session_id,
        review_id='rev:' + session_id,
        previous_progress=previous_progress,
        comparison_override=comp_override,
        return_record=False,
    )


def build_perf_fixture(db_path):
    """Build a 60-song / 240-record database covering official, custom, chartless, legacy, failed-EX, ties, and conflicts."""
    with LibraryDatabase(db_path, []) as opened:
        db = opened.connection
        db.execute('BEGIN IMMEDIATE')
        official_root = db.execute(
            "INSERT INTO library_roots(path,path_key,created_at,root_kind) "
            "VALUES('official:k','official:k','2026-11-01T00:00:00Z','official_catalog')"
        ).lastrowid
        custom_root = db.execute(
            "INSERT INTO library_roots(path,path_key,created_at,root_kind) "
            "VALUES('C:/Songs','c:/songs','2026-11-01T00:00:00Z','filesystem')"
        ).lastrowid
        pack_id = db.execute(
            "INSERT INTO packs(root_id,relative_path,path_key,name,pack_type) "
            "VALUES(?,'PackA','packa','PackA','normal')",
            (custom_root,),
        ).lastrowid
        scan_id = db.execute(
            "INSERT INTO scan_runs(root_id,started_at,finished_at,scopes_json,complete,report_json) "
            "VALUES(?,'2026-11-01T00:00:00Z','2026-11-01T00:01:00Z','[]',1,'{}')",
            (custom_root,),
        ).lastrowid

        songs = []
        charts = {}
        for index in range(1, 61):
            is_official = index <= 30
            is_chartless = index > 50
            root_id = official_root if is_official else custom_root
            source_type = 'official' if is_official else 'custom'
            folder = f'Official/Song{index:03d}' if is_official else f'PackA/Song{index:03d}'
            title = f'Perf Song {index:03d}'
            song_id = db.execute(
                'INSERT INTO songs(root_id,pack_id,relative_folder,folder_key,source_type,'
                'latest_title,saved_title,latest_status,payload_json,is_present,last_seen_scan_id,created_at,artist) '
                "VALUES(?,?,?,?,?,?,?,'ok','{\"diagnostics\":[]}',1,?,'2026-11-01T00:00:00Z',?)",
                (
                    root_id, None if is_official else pack_id, folder, folder.lower(),
                    source_type, title, title, scan_id, f'Artist {index:02d}',
                ),
            ).lastrowid
            song_row = dict(db.execute('SELECT * FROM songs WHERE song_id=?', (song_id,)).fetchone())
            songs.append(song_row)
            charts[song_id] = {}
            if is_official:
                diff_specs = [('EASY', 5, 200), ('NORMAL', 10, 400), ('HARD', 16, 600)]
            elif not is_chartless:
                diff_specs = [('EASY', 6, 200), ('HARD', 15, 500)]
            else:
                diff_specs = []
            for label, level, total_notes in diff_specs:
                did = db.execute(
                    'INSERT INTO game_difficulties(song_id,difficulty,game_level,total_notes,'
                    "notes_source,notes_verified,level_source) VALUES(?,?,?,?,'official_csv',1,'official_csv')",
                    (song_id, label, level, total_notes),
                ).lastrowid
                charts[song_id][label] = dict(
                    db.execute('SELECT * FROM game_difficulties WHERE difficulty_id=?', (did,)).fetchone()
                )

        record_seq = 0
        expected_visible = 0
        for idx, song in enumerate(songs, start=1):
            sid = song['song_id']
            if idx <= 30:
                hard = charts[sid]['HARD']
                normal = charts[sid]['NORMAL']
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                    perfect=550, cool=30, bad=10, miss=10,
                    played_at=f'2026-11-17T{idx // 60:02d}:{idx % 60:02d}:00+00:00',
                    previous_progress={'best_ex_score': None, 'best_lamp': 'UNPLAYED', 'record_count': 0, 'completed_count': 0},
                )
                expected_visible += 1
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                    perfect=580, cool=5, bad=5, miss=10, completion='FAILED',
                    played_at=f'2026-11-17T{idx // 60:02d}:{idx % 60:02d}:10+00:00',
                    previous_progress={'best_ex_score': 1130, 'best_lamp': 'CLEAR', 'record_count': 1, 'completed_count': 1},
                )
                expected_visible += 1
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                    perfect=550, cool=30, bad=10, miss=10,
                    played_at=f'2026-11-17T{idx // 60:02d}:{idx % 60:02d}:20+00:00',
                    previous_progress={'best_ex_score': 1165, 'best_lamp': 'CLEAR', 'record_count': 2, 'completed_count': 1},
                )
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=normal, difficulty='NORMAL',
                    perfect=390, cool=10, bad=0, miss=0,
                    played_at=f'2026-11-17T{idx // 60:02d}:{idx % 60:02d}:30+00:00',
                    previous_progress={'best_ex_score': None, 'best_lamp': 'UNPLAYED', 'record_count': 0, 'completed_count': 0},
                )
                expected_visible += 1
            elif idx <= 50:
                hard = charts[sid]['HARD']
                easy = charts[sid]['EASY']
                if idx == 31:
                    record_seq += 1
                    db.execute(
                        'INSERT INTO play_sessions(session_id,player_name,play_mode,room_status,player_status,local_difficulty,display_song_title) '
                        "VALUES(?,'TC','single','result','completed','HARD',?)",
                        (f's-{record_seq:04d}', song['latest_title']),
                    )
                    db.execute(
                        'INSERT INTO play_records(session_id,difficulty_id,played_at,completion_status,'
                        'perfect,cool,bad,miss,ex_score,lamp_status,match_status,validation_status) '
                        "VALUES(?,?,'2026-11-17T10:00:00+00:00','COMPLETED',450,20,10,20,920,'CLEAR','confirmed','verified')",
                        (f's-{record_seq:04d}', hard['difficulty_id']),
                    )
                    expected_visible += 1
                    for step, (p, c, b, m, prev) in enumerate([
                        (180, 10, 5, 5, {'best_ex_score': None, 'best_lamp': 'UNPLAYED', 'record_count': 0, 'completed_count': 0}),
                        (190, 10, 0, 0, {'best_ex_score': 370, 'best_lamp': 'CLEAR', 'record_count': 1, 'completed_count': 1}),
                        (190, 10, 0, 0, {'best_ex_score': 390, 'best_lamp': 'AC', 'record_count': 2, 'completed_count': 2}),
                    ], start=1):
                        record_seq += 1
                        _insert_formal_record(
                            db, session_id=f's-{record_seq:04d}', song=song, gd=easy, difficulty='EASY',
                            perfect=p, cool=c, bad=b, miss=m,
                            played_at=f'2026-11-17T10:0{step}:00+00:00',
                            previous_progress=prev,
                        )
                        if step < 3:
                            expected_visible += 1
                elif idx == 32:
                    record_seq += 1
                    _insert_formal_record(
                        db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                        perfect=480, cool=20, bad=0, miss=0,
                        played_at='2026-11-17T11:00:00+00:00',
                        previous_progress={'best_ex_score': None, 'best_lamp': 'UNPLAYED', 'record_count': 0, 'completed_count': 0},
                    )
                    expected_visible += 1
                    record_seq += 1
                    _insert_formal_record(
                        db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                        perfect=470, cool=20, bad=0, miss=0,
                        scoring_version='custom-judged-v1',
                        played_at='2026-11-17T11:01:00+00:00',
                        comparison_eligible=False,
                        previous_progress={'best_ex_score': 980, 'best_lamp': 'AC', 'record_count': 1, 'completed_count': 1},
                    )
                    for step, (p, c, prev) in enumerate([
                        (195, 5, {'best_ex_score': None, 'best_lamp': 'UNPLAYED', 'record_count': 0, 'completed_count': 0}),
                        (200, 0, {'best_ex_score': 395, 'best_lamp': 'AC', 'record_count': 1, 'completed_count': 1}),
                    ], start=1):
                        record_seq += 1
                        _insert_formal_record(
                            db, session_id=f's-{record_seq:04d}', song=song, gd=easy, difficulty='EASY',
                            perfect=p, cool=c, bad=0, miss=0,
                            played_at=f'2026-11-17T11:0{step + 2}:00+00:00',
                            previous_progress=prev,
                        )
                        expected_visible += 1
                else:
                    record_seq += 1
                    _insert_formal_record(
                        db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                        perfect=480, cool=20, bad=0, miss=0,
                        played_at=f'2026-11-17T13:{idx:02d}:00+00:00',
                        previous_progress={'best_ex_score': None, 'best_lamp': 'UNPLAYED', 'record_count': 0, 'completed_count': 0},
                    )
                    expected_visible += 1
                    record_seq += 1
                    _insert_formal_record(
                        db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                        perfect=480, cool=20, bad=0, miss=0,
                        played_at=f'2026-11-17T13:{idx:02d}:10+00:00',
                        previous_progress={'best_ex_score': 980, 'best_lamp': 'AC', 'record_count': 1, 'completed_count': 1},
                    )
                    record_seq += 1
                    _insert_formal_record(
                        db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                        perfect=500, cool=0, bad=0, miss=0,
                        played_at=f'2026-11-17T13:{idx:02d}:20+00:00',
                        previous_progress={'best_ex_score': 980, 'best_lamp': 'AC', 'record_count': 2, 'completed_count': 2},
                    )
                    expected_visible += 1
                    record_seq += 1
                    _insert_formal_record(
                        db, session_id=f's-{record_seq:04d}', song=song, gd=easy, difficulty='EASY',
                        perfect=180, cool=10, bad=5, miss=5,
                        played_at=f'2026-11-17T13:{idx:02d}:30+00:00',
                        previous_progress={'best_ex_score': None, 'best_lamp': 'UNPLAYED', 'record_count': 0, 'completed_count': 0},
                    )
                    expected_visible += 1
            else:
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=None, difficulty='HARD',
                    perfect=280, cool=20, bad=0, miss=0,
                    scoring_version='custom-judged-v1',
                    played_at=f'2026-11-17T15:{idx - 50:02d}:00+00:00',
                    previous_progress={'best_ex_score': None, 'best_lamp': 'UNPLAYED', 'record_count': 0, 'completed_count': 0},
                )
                expected_visible += 1
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=None, difficulty='HARD',
                    perfect=280, cool=20, bad=0, miss=0,
                    scoring_version='custom-judged-v1',
                    played_at=f'2026-11-17T15:{idx - 50:02d}:10+00:00',
                    previous_progress={'best_ex_score': 580, 'best_lamp': 'AC', 'record_count': 1, 'completed_count': 1},
                )
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=None, difficulty='HARD',
                    perfect=300, cool=0, bad=0, miss=0,
                    scoring_version='custom-judged-v1',
                    played_at=f'2026-11-17T15:{idx - 50:02d}:20+00:00',
                    previous_progress={'best_ex_score': 580, 'best_lamp': 'AC', 'record_count': 2, 'completed_count': 2},
                )
                expected_visible += 1
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=None, difficulty='NORMAL',
                    perfect=190, cool=10, bad=0, miss=0,
                    scoring_version='custom-judged-v1',
                    played_at=f'2026-11-17T15:{idx - 50:02d}:30+00:00',
                    previous_progress={'best_ex_score': None, 'best_lamp': 'UNPLAYED', 'record_count': 0, 'completed_count': 0},
                )
                expected_visible += 1

        db.commit()
    return {
        'song_ids': [s['song_id'] for s in songs],
        'total_records': record_seq,
        'expected_visible': expected_visible,
    }


class QueryPerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls._temp.name)
        cls.db_path = cls.base / 'library.sqlite3'
        cls.meta = build_perf_fixture(cls.db_path)

    @classmethod
    def tearDownClass(cls):
        cls._temp.cleanup()

    def test_catalog_cache_survives_play_records_but_not_catalog_edits(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'library.sqlite3'
            with closing(sqlite3.connect(self.db_path)) as source, closing(sqlite3.connect(path)) as copy:
                source.backup(copy)
            LibraryDatabase(path).connection.close()
            service = LibraryService(path)

            def insert_play_record(db):
                session = 'cache-test-' + str(db.execute('SELECT COUNT(*) FROM play_sessions').fetchone()[0])
                session_columns = [r[1] for r in db.execute('PRAGMA table_info(play_sessions)') if r[1] != 'session_id']
                record_columns = [
                    r[1] for r in db.execute('PRAGMA table_info(play_records)')
                    if r[1] not in ('record_id', 'session_id', 'review_id')
                ]
                first = db.execute('SELECT session_id FROM play_records ORDER BY record_id LIMIT 1').fetchone()[0]
                db.execute(
                    'INSERT INTO play_sessions(session_id,' + ','.join(session_columns) + ') SELECT ?,'
                    + ','.join(session_columns) + ' FROM play_sessions WHERE session_id=?',
                    (session, first),
                )
                db.execute(
                    'INSERT INTO play_records(session_id,' + ','.join(record_columns) + ') SELECT ?,'
                    + ','.join(record_columns) + ' FROM play_records WHERE session_id=?',
                    (session, first),
                )

            first = service._catalog(None)
            self.assertIs(service._catalog(None), first)
            stamp = service._stamp()
            with closing(sqlite3.connect(path)) as db:
                insert_play_record(db)
                db.commit()
            self.assertNotEqual(service._stamp(), stamp)
            self.assertIs(service._catalog(None), first)

            song_id = first[0]['song_id']
            with closing(sqlite3.connect(path)) as db:
                db.execute("UPDATE songs SET saved_title='Cache Edited' WHERE song_id=?", (song_id,))
                db.commit()
            edited = service._catalog(None)
            self.assertIsNot(edited, first)
            self.assertEqual(
                next(r for r in edited if r['song_id'] == song_id)['display_title'], 'Cache Edited',
            )

            with closing(sqlite3.connect(path)) as db:
                db.execute(
                    "INSERT INTO game_difficulties(song_id,difficulty) SELECT song_id,'EASY' FROM songs "
                    'WHERE song_id NOT IN (SELECT song_id FROM game_difficulties WHERE difficulty=\'EASY\') LIMIT 1'
                )
                self.assertEqual(db.total_changes, 1)
                db.commit()
            self.assertIsNot(service._catalog(None), edited)

    def test_songs_page_sql_ceiling(self):
        service = LibraryService(self.db_path)
        with SqlCounter() as cold_counter:
            page = service.songs(None, limit=60)
        self.assertEqual(page['total'], 60)
        self.assertEqual(len(page['songs']), 60)
        self.assertLessEqual(
            len(cold_counter.statements),
            30,
            f'Expected <= 30 SQL statements for cold LibraryService.songs(None, limit=60), got {len(cold_counter.statements)}',
        )
        with SqlCounter() as warm_counter:
            warm_page = service.songs(None, limit=60)
        self.assertEqual(warm_page, page)
        self.assertLessEqual(
            len(warm_counter.statements),
            30,
            f'Expected <= 30 SQL statements for warm LibraryService.songs(None, limit=60), got {len(warm_counter.statements)}',
        )

    def test_history_hide_no_update_sql_ceiling(self):
        submissions = SubmissionService(LibraryService(self.db_path), None)
        with SqlCounter() as counter:
            result = submissions.history(limit=60, hide_no_update=True)
        self.assertEqual(result['total'], self.meta['expected_visible'])
        self.assertEqual(len(result['records']), 60)
        for record in result['records']:
            self.assertNotEqual(record['update_summary']['kind'], 'NO_UPDATE')
        self.assertLessEqual(
            len(counter.statements),
            30,
            f'Expected <= 30 SQL statements for SubmissionService.history(limit=60, hide_no_update=True), got {len(counter.statements)}',
        )

    def test_progress_for_songs_batch_matches_single_song_semantics(self):
        with LibraryDatabase(self.db_path, read_only=True) as opened:
            db = opened.connection
            batched = progress_for_songs(db, self.meta['song_ids'])
            for sid in self.meta['song_ids']:
                single = progress_for_songs(db, [sid])[sid]
                self.assertEqual(batched[sid], single, f'Mismatch for song_id={sid}')

            song1 = {p['difficulty']: p for p in batched[self.meta['song_ids'][0]]}
            self.assertEqual(song1['HARD']['best_ex_score'], 1165)
            self.assertEqual(song1['HARD']['best_lamp'], 'CLEAR')
            self.assertEqual(song1['HARD']['best_score_record']['completion_status'], 'FAILED')
            self.assertEqual(song1['HARD']['best_lamp_record']['lamp_status'], 'CLEAR')
            self.assertEqual(song1['EASY']['best_lamp'], 'UNPLAYED')
            self.assertEqual(song1['EASY']['record_count'], 0)

            song31 = {p['difficulty']: p for p in batched[self.meta['song_ids'][30]]}
            self.assertEqual(song31['HARD']['best_ex_score'], 920)
            self.assertEqual(song31['HARD']['best_lamp'], 'CLEAR')
            self.assertEqual(song31['HARD']['comparison_scope'], 'legacy_unclassified')

            song32 = {p['difficulty']: p for p in batched[self.meta['song_ids'][31]]}
            self.assertTrue(song32['HARD']['comparison_paused'])
            self.assertIsNone(song32['HARD']['best_score_record']['display'])

            song33 = {p['difficulty']: p for p in batched[self.meta['song_ids'][32]]}
            self.assertEqual(song33['HARD']['best_lamp'], 'ACP')
            self.assertEqual(song33['HARD']['best_ex_score'], 1000)

            sid51 = self.meta['song_ids'][50]
            song51 = {p['difficulty']: p for p in batched[sid51]}
            self.assertIsNone(song51['EASY']['difficulty_id'])
            self.assertEqual(song51['EASY']['best_lamp'], 'UNPLAYED')
            self.assertIsNone(song51['EASY']['best_ex_score'])
            self.assertEqual(song51['EASY']['record_count'], 0)
            self.assertEqual(song51['EASY']['completed_count'], 0)

            self.assertIsNone(song51['NORMAL']['difficulty_id'])
            self.assertEqual(song51['NORMAL']['best_lamp'], 'AC')
            self.assertEqual(song51['NORMAL']['best_ex_score'], 390)
            self.assertEqual(song51['NORMAL']['record_count'], 1)
            self.assertEqual(song51['NORMAL']['completed_count'], 1)
            self.assertFalse(song51['NORMAL']['comparison_paused'])
            self.assertEqual(song51['NORMAL']['comparison_basis_notes'], 200)
            self.assertEqual(
                song51['NORMAL']['best_lamp_record_id'],
                song51['NORMAL']['best_lamp_record']['record_id'],
            )
            self.assertEqual(song51['NORMAL']['last_update']['kind'], 'DOUBLE_UPDATE')

            self.assertIsNone(song51['HARD']['difficulty_id'])
            self.assertEqual(song51['HARD']['best_lamp'], 'ACP')
            self.assertEqual(song51['HARD']['best_ex_score'], 600)
            self.assertEqual(song51['HARD']['record_count'], 3)
            self.assertEqual(song51['HARD']['completed_count'], 3)
            self.assertFalse(song51['HARD']['comparison_paused'])
            self.assertEqual(song51['HARD']['comparison_basis_notes'], 300)
            self.assertEqual(song51['HARD']['latest_record']['ex_score'], 600)
            self.assertEqual(song51['HARD']['best_score_record']['ex_score'], 600)
            self.assertEqual(song51['HARD']['best_lamp_record']['lamp_status'], 'ACP')
            self.assertEqual(song51['HARD']['last_update']['kind'], 'DOUBLE_UPDATE')

    def test_history_batch_matches_detail_and_filters(self):
        submissions = SubmissionService(LibraryService(self.db_path), None)
        hidden = submissions.history(limit=60, hide_no_update=True)
        raw = submissions.history(limit=60, hide_no_update=False)
        self.assertEqual(raw['total'], self.meta['total_records'])
        self.assertEqual(hidden['total'], self.meta['expected_visible'])
        for record in hidden['records'][:10]:
            detail = submissions.detail(record['record_id'])
            detail.pop('evidence', None)
            self.assertEqual(record, detail)

    def test_large_song_list_chunking_avoids_sqlite_variable_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            large_db = Path(tmp) / 'large.sqlite3'
            with LibraryDatabase(large_db, []) as opened:
                db = opened.connection
                db.execute('BEGIN IMMEDIATE')
                root_id = db.execute(
                    "INSERT INTO library_roots(path,path_key,created_at,root_kind) "
                    "VALUES('C:/Big','c:/big','2026-11-01T00:00:00Z','filesystem')"
                ).lastrowid
                scan_id = db.execute(
                    "INSERT INTO scan_runs(root_id,started_at,finished_at,scopes_json,complete,report_json) "
                    "VALUES(?,'2026-11-01T00:00:00Z','2026-11-01T00:01:00Z','[]',1,'{}')",
                    (root_id,),
                ).lastrowid
                song_ids = []
                for idx in range(1, 1205):
                    sid = db.execute(
                        'INSERT INTO songs(root_id,relative_folder,folder_key,source_type,'
                        "latest_title,saved_title,latest_status,payload_json,is_present,last_seen_scan_id,created_at) "
                        "VALUES(?,?,?,'custom',?,?,'ok','{\"diagnostics\":[]}',1,?,'2026-11-01T00:00:00Z')",
                        (root_id, f'Song{idx:04d}', f'song{idx:04d}', f'Big {idx:04d}', f'Big {idx:04d}', scan_id),
                    ).lastrowid
                    song_ids.append(sid)
                    db.execute(
                        "INSERT INTO game_difficulties(song_id,difficulty,game_level,total_notes,notes_source,notes_verified,level_source) "
                        "VALUES(?,'HARD',12,300,'manual',1,'manual')",
                        (sid,),
                    )
                db.commit()

            with LibraryDatabase(large_db, read_only=True) as opened:
                db = opened.connection
                statements = []
                db.set_trace_callback(statements.append)
                progress = progress_for_songs(db, song_ids)
                lamps = best_lamps_for_songs(db, song_ids)
                self.assertEqual(len(progress), len(song_ids))
                self.assertEqual(len(lamps), len(song_ids))
                max_in_items = max(
                    (
                        len(group.split(','))
                        for sql in statements
                        for group in re.findall(r'\bIN\s*\(([^)]*)\)', sql)
                        if group.strip()
                    ),
                    default=0,
                )
                self.assertLessEqual(
                    max_in_items,
                    400,
                    f'Expected chunked IN clauses with <= 400 items, got {max_in_items}',
                )


if __name__ == '__main__':
    unittest.main()
