"""Query batching ceilings, semantic parity, chunking, and PlayerSettings hardening."""
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from dance_results.achievements import best_lamps_for_songs, feedback, progress_for_songs, song_result_progress
from dance_results.bests_policy import EX_POLICY
from dance_results.database import LibraryDatabase
from dance_results.gui import create_server
from dance_results.library_service import LibraryService
from dance_results.player_settings import PlayerSettings
from dance_results.submissions import SubmissionService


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


def _sha(tag):
    return hashlib.sha256(tag.encode('utf-8')).hexdigest()


def _insert_formal_record(
    db, *, session_id, song, gd, difficulty, perfect, cool, bad, miss,
    completion='COMPLETED', played_at='2026-11-17T12:00:00+00:00',
    confirmed_at='2026-11-17T12:00:05+00:00', player_name='TC',
    scoring_version='iidx-v2-independent-max', notes=None,
    comparison_eligible=True, previous_progress=None,
):
    judged = perfect + cool + bad + miss
    ex_score = 2 * perfect + cool
    max_combo = perfect + cool
    if completion == 'FAILED':
        lamp = 'FAILED'
    elif not comparison_eligible:
        lamp = None
    elif bad == 0 and miss == 0 and cool == 0:
        lamp = 'ACP'
    elif bad == 0 and miss == 0:
        lamp = 'AC'
    else:
        lamp = 'CLEAR'

    if scoring_version == 'custom-judged-v1':
        basis_notes = judged if completion == 'COMPLETED' and judged > 0 else None
        max_basis = {
            'verified': basis_notes is not None,
            'notes': basis_notes,
            'source': 'completed_result_judged_total' if basis_notes else None,
            'policy': 'custom-judged-v1',
            'scope': 'this_session_and_review_only',
            'is_official_game_max': False,
        }
        lamp_source = 'system_result_judgments'
        notes_source = 'completed_judgment_sum' if basis_notes else None
    else:
        basis_notes = notes if notes is not None else (gd['total_notes'] if gd else None)
        max_basis = {
            'verified': basis_notes is not None,
            'notes': basis_notes,
            'source': 'game_results_log' if basis_notes else None,
            'policy': 'game-reported-v1',
            'scope': 'game_reported_chart',
            'is_official_game_max': True,
        }
        lamp_source = 'game_results_log'
        notes_source = 'game_screen' if basis_notes else None

    max_score = 2 * basis_notes if basis_notes is not None else None
    max_difference = (max_score - ex_score) if max_score is not None else None
    percentage = (100.0 * ex_score / max_score) if max_score else None
    level = gd['game_level'] if gd and gd['game_level'] is not None else 12
    sha = _sha('img:' + session_id)
    sub_hash = _sha('sub:' + session_id)
    review_id = 'rev:' + session_id
    values = {
        'player_name': player_name,
        'difficulty': difficulty,
        'game_level': level,
        'perfect': perfect,
        'cool': cool,
        'bad': bad,
        'miss': miss,
        'max_combo': max_combo,
        'game_score': ex_score * 10,
        'grade': 'F' if completion == 'FAILED' else 'A+',
        'completion_status': completion,
        'total_notes': basis_notes,
        'title': song['latest_title'],
    }
    if previous_progress is None:
        previous_progress = {
            'best_ex_score': None,
            'best_lamp': 'UNPLAYED',
            'record_count': 0,
            'completed_count': 0,
        }
    fb = feedback(
        previous_progress,
        ex_score=ex_score,
        lamp=lamp,
        completion=completion,
        comparison_paused=not comparison_eligible,
        new_policy=scoring_version == 'custom-judged-v1',
    )
    evidence = {
        'review_id': review_id,
        'review_revision': 1,
        'review': {
            'identity_confirmation': {'source': 'explicit_user_review'},
            'draft': {'identity_reviewed': True, 'player_verified': True},
        },
        'session': {'played_at': played_at},
        'screenshot_sha256': sha,
        'screenshot_path': f'C:/tmp/{session_id}.png',
        'song': dict(song),
        'difficulty': dict(gd) if gd else None,
        'values': values,
        'notes_verified': basis_notes is not None,
        'note_sources': {
            'status': 'verified',
            'max_basis_notes': basis_notes,
            'catalog_total_notes': gd['total_notes'] if gd else None,
            'judged_total': judged,
            'note_count_difference': 0,
        },
        'note_exception': {'authorized': False},
        'max_basis_verification': max_basis,
        'comparison': {'eligible': comparison_eligible, 'ranking_paused': not comparison_eligible},
        'lamp_verification': {'source': lamp_source, 'independent_game_lamp_verified': False},
        'played_at_source': 'game_results_log',
        'result_verification': {'confirmed': True, 'source': 'explicit_human_review'},
        'automatic': {'authorized': False, 'method': None},
        'full_notes_source': notes_source,
        'notes_source': notes_source,
        'play_mode': 'single',
        'player_row_id': None,
        'warnings': [],
        'submitted_at': confirmed_at,
        'request_hash': sub_hash,
        'ex_comparison_policy': EX_POLICY,
        'scoring_version': scoring_version,
        'achievement_feedback': fb,
    }
    db.execute(
        'INSERT INTO play_sessions(session_id,player_name,play_mode,source_type,'
        'local_difficulty,local_game_level,display_song_title,room_status,player_status,evidence_json) '
        "VALUES(?,?,'single',?,?,?,?,'result',?,?)",
        (
            session_id, player_name, song['source_type'], difficulty, level,
            song['latest_title'], 'failed' if completion == 'FAILED' else 'completed', '{}',
        ),
    )
    record_id = db.execute(
        'INSERT INTO play_records('
        'session_id,song_id,difficulty_id,played_at,completion_status,'
        'perfect,cool,bad,miss,ex_score,max_score,max_difference,percentage,'
        'lamp_status,total_notes,notes_source,match_status,validation_status,'
        'game_level,max_combo,game_score,grade,screenshot_path,screenshot_sha256,'
        'review_id,review_revision,confirmed_at,confirmation_method,submission_hash,evidence_json'
        ') VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (
            session_id,
            None if gd else song['song_id'],
            gd['difficulty_id'] if gd else None,
            played_at,
            completion,
            perfect, cool, bad, miss, ex_score, max_score, max_difference, percentage,
            lamp, basis_notes, notes_source, 'confirmed',
            'verified' if lamp is not None else 'pending',
            level, max_combo, ex_score * 10, values['grade'],
            evidence['screenshot_path'], sha, review_id, 1, confirmed_at,
            'manual_review', sub_hash, json.dumps(evidence, ensure_ascii=False),
        ),
    ).lastrowid
    return record_id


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
                # 1) First CLEAR on HARD (DOUBLE_UPDATE)
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                    perfect=550, cool=30, bad=10, miss=10,
                    played_at=f'2026-11-17T{idx // 60:02d}:{idx % 60:02d}:00+00:00',
                    previous_progress={'best_ex_score': None, 'best_lamp': 'UNPLAYED', 'record_count': 0, 'completed_count': 0},
                )
                expected_visible += 1
                # 2) Verified FAILED with higher EX on HARD (SCORE_UPDATE)
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                    perfect=580, cool=5, bad=5, miss=10, completion='FAILED',
                    played_at=f'2026-11-17T{idx // 60:02d}:{idx % 60:02d}:10+00:00',
                    previous_progress={'best_ex_score': 1130, 'best_lamp': 'CLEAR', 'record_count': 1, 'completed_count': 1},
                )
                expected_visible += 1
                # 3) Tie / NO_UPDATE on HARD (filtered out when hide_no_update=True)
                record_seq += 1
                _insert_formal_record(
                    db, session_id=f's-{record_seq:04d}', song=song, gd=hard, difficulty='HARD',
                    perfect=550, cool=30, bad=10, miss=10,
                    played_at=f'2026-11-17T{idx // 60:02d}:{idx % 60:02d}:20+00:00',
                    previous_progress={'best_ex_score': 1165, 'best_lamp': 'CLEAR', 'record_count': 2, 'completed_count': 1},
                )
                # 4) AC on NORMAL (DOUBLE_UPDATE)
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
                    # Legacy-only chart (no verified records) + 3 records on EASY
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
                    # Conflict chart: two different judged totals on HARD -> comparison_paused=True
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
                        played_at='2026-11-17T11:01:00+00:00',
                        comparison_eligible=False,
                        previous_progress={'best_ex_score': 980, 'best_lamp': 'AC', 'record_count': 1, 'completed_count': 1},
                    )
                    # Plus 2 EASY records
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
                    # Standard custom song with tie-break records on HARD + EASY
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
                # Chartless custom song (songs 51..60): 4 records on HARD/NORMAL with difficulty_id=None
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

            # Official song: FAILED higher EX beats CLEAR EX while preserving CLEAR lamp.
            song1 = {p['difficulty']: p for p in batched[self.meta['song_ids'][0]]}
            self.assertEqual(song1['HARD']['best_ex_score'], 1165)
            self.assertEqual(song1['HARD']['best_lamp'], 'CLEAR')
            self.assertEqual(song1['HARD']['best_score_record']['completion_status'], 'FAILED')
            self.assertEqual(song1['HARD']['best_lamp_record']['lamp_status'], 'CLEAR')
            self.assertEqual(song1['EASY']['best_lamp'], 'UNPLAYED')
            self.assertEqual(song1['EASY']['record_count'], 0)

            # Song 31: legacy-only HARD chart.
            song31 = {p['difficulty']: p for p in batched[self.meta['song_ids'][30]]}
            self.assertEqual(song31['HARD']['best_ex_score'], 920)
            self.assertEqual(song31['HARD']['best_lamp'], 'CLEAR')
            self.assertEqual(song31['HARD']['comparison_scope'], 'legacy_unclassified')

            # Song 32: comparison conflict pauses ranking and clears display.
            song32 = {p['difficulty']: p for p in batched[self.meta['song_ids'][31]]}
            self.assertTrue(song32['HARD']['comparison_paused'])
            self.assertIsNone(song32['HARD']['best_score_record']['display'])

            # Song 33: tie-break picks earliest AC record for best_lamp_record_id.
            song33 = {p['difficulty']: p for p in batched[self.meta['song_ids'][32]]}
            self.assertEqual(song33['HARD']['best_lamp'], 'ACP')
            self.assertEqual(song33['HARD']['best_ex_score'], 1000)

            # Song 51: chartless custom song matches song_result_progress directly.
            sid51 = self.meta['song_ids'][50]
            song51 = {p['difficulty']: p for p in batched[sid51]}
            for label in ('EASY', 'NORMAL', 'HARD'):
                self.assertEqual(song51[label], song_result_progress(db, sid51, label))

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


class PlayerSettingsHardeningTests(unittest.TestCase):
    def test_corrupt_empty_and_malformed_player_settings_return_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            missing = PlayerSettings(base / 'missing.json')
            self.assertEqual(missing.get(), 'TC')

            bad_payloads = [
                b'',
                b'   \n',
                b'{not valid json',
                b'\xff\xfe\x00\x01',
                b'[]',
                b'"TC"',
                b'123',
                b'null',
                b'true',
                b'{}',
                b'{"player_name": 123}',
                b'{"player_name": null}',
                b'{"player_name": []}',
                b'{"player_name": ""}',
                b'{"player_name": "   "}',
                json.dumps({'player_name': 'x' * 65}).encode('utf-8'),
            ]
            for index, raw in enumerate(bad_payloads):
                with self.subTest(index=index, raw=raw[:32]):
                    path = base / f'bad-{index}.json'
                    path.write_bytes(raw)
                    self.assertEqual(PlayerSettings(path).get(), 'TC')

            dir_path = base / 'as-dir.json'
            dir_path.mkdir()
            self.assertEqual(PlayerSettings(dir_path).get(), 'TC')

            valid_path = base / 'valid.json'
            valid_path.write_text(json.dumps({'player_name': ' Friend☆ '}), encoding='utf-8')
            self.assertEqual(PlayerSettings(valid_path).get(), 'Friend☆')

    def test_http_pages_do_not_500_when_player_settings_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            db_path = base / 'library.sqlite3'
            with LibraryDatabase(db_path, []):
                pass
            settings_path = db_path.parent / 'player-settings.json'
            server = create_server(db_path, monitor_directory=base / 'monitor', game_sync=False)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f'http://127.0.0.1:{server.server_port}'
            try:
                for label, payload in [
                    ('empty', b''),
                    ('corrupt', b'{broken'),
                    ('non_object', b'["nope"]'),
                    ('bad_type', b'{"player_name": 42}'),
                ]:
                    with self.subTest(case=label):
                        settings_path.write_bytes(payload)
                        for route in ('/', '/history', '/plays'):
                            with urlopen(url + route) as response:
                                self.assertEqual(response.status, 200)
                                body = response.read().decode('utf-8')
                                self.assertNotIn('SESSION_TOKEN', body)
                                self.assertNotIn('PLAYER_NAME_SETTING', body)
                        req = Request(
                            url + '/api/player-settings',
                            headers={'X-Dance-Token': server.session_token},
                        )
                        with urlopen(req) as response:
                            self.assertEqual(response.status, 200)
                            self.assertEqual(json.load(response), {'player_name': 'TC'})
            finally:
                server.shutdown()
                server.server_close()
                thread.join(3)


if __name__ == '__main__':
    unittest.main()
