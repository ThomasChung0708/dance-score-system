"""OCR review-submission pipeline tests (split from shared test modules for R2)."""
import copy
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import test_result_review as fixture
from dance_results.gui import create_server
from dance_results.library_service import LibraryError, LibraryService
from dance_results.monitor_tracking import atomic_json
from dance_results.result_ocr import parse_result
from dance_results.result_review import ResultReviews
from dance_results.score_comparison import comparison
from dance_results.sqlite_safety import audit, check_integrity
from dance_results.submissions import SubmissionService


class SubmissionTests(unittest.TestCase):
    setUp = fixture.ReviewPersistenceTests.setUp
    tearDown = fixture.ReviewPersistenceTests.tearDown
    body = fixture.ReviewPersistenceTests.body

    def store(self):
        return SubmissionService(LibraryService(self.db), self.service)

    def approved(self, **changes):
        body = self.body(**changes)
        saved = self.service.save(body)
        body.update(revision=saved['revision'], play_mode='single')
        return body

    def commit(self, body, store=None):
        store = store or self.store()
        preview = store.prepare(body)
        self.assertTrue(preview['can_submit'], preview.get('issues'))
        return store.submit(
            {**body, 'submission_token': preview['submission_token'], 'submit_acknowledge': True}
        )

    def clone_session(self):
        was_automatic = bool(getattr(self, 'row', {}).get('ocr', {}).get('temporal_validation'))
        sid = str(uuid4())
        session = copy.deepcopy(self.session)
        session['session_id'] = sid
        folder = self.output / 'sessions' / sid
        folder.mkdir(parents=True)
        shutil.copyfile(self.output / 'sessions' / self.sid / 'result.png', folder / 'result.png')
        self.sid = sid
        self.session = session
        ocr = self.ocr
        if was_automatic:
            from test_phase5c import attach_auto_frames

            prepared = attach_auto_frames(self, dict(ocr=copy.deepcopy(ocr)), persist_review=False)
            ocr = prepared['ocr']
        atomic_json(folder / 'session.json', session)
        self.row = self.service.ingest(session, ocr)

    def test_completed_submission_backup_snapshot_core_and_history(self):
        body = self.approved()
        result = self.commit(body)
        record = result['record']
        self.assertEqual(record['ex_score'], 21)
        self.assertEqual(record['max_score'], 22)
        self.assertEqual(record['max_difference'], 1)
        self.assertEqual(record['lamp_status'], 'AC')
        self.assertEqual(record['game_level'], 17)
        self.assertEqual(record['max_combo'], 11)
        self.assertEqual(record['review_id'], self.row['review_id'])
        self.assertEqual(record['confirmation_method'], 'manual_review')
        self.assertEqual(record['evidence']['review']['ocr'], self.ocr)
        self.assertTrue(Path(result['backup_path']).exists())
        with closing(sqlite3.connect(result['backup_path'])) as backup:
            self.assertEqual(backup.execute('SELECT count(*) FROM play_records').fetchone()[0], 0)
        self.assertEqual(self.store().history()['total'], 1)
        self.assertEqual(self.store().image(record['record_id']), self.service.image(self.sid))

    def test_same_review_retries_after_restart_return_same_record(self):
        body = self.approved()
        store = self.store()
        prepared = store.prepare(body)
        request = {
            **body,
            'submission_token': prepared['submission_token'],
            'submit_acknowledge': True,
        }
        first = store.submit(request)
        again = self.store().submit(request)
        self.assertEqual(first['record']['record_id'], again['record']['record_id'])
        self.assertTrue(again['idempotent'])
        self.assertEqual(self.store().history()['total'], 1)
        self.assertEqual(len(list((self.base / 'backups').glob('*.pre-submit.*'))), 1)

    def test_pre_submit_backups_keep_only_the_newest_ten(self):
        created = []
        for index in range(12):
            if index:
                self.clone_session()
            result = self.commit(self.approved())
            self.assertFalse(result['idempotent'])
            newest = Path(result['backup_path'])
            self.assertTrue(newest.exists())
            created.append(newest)
        remaining = set((self.base / 'backups').glob('*.pre-submit.*.sqlite3'))
        self.assertEqual(set(created[-10:]), remaining)
        self.assertEqual(12, self.store().history()['total'])

    def test_unlink_error_is_logged_without_failing_committed_submit(self):
        directory = self.base / 'backups'
        directory.mkdir(exist_ok=True)
        old = []
        for index in range(12):
            path = directory / (
                f'{self.db.stem}.pre-submit.20000101T000000{index:06d}Z.1234abcd.sqlite3'
            )
            path.touch()
            old.append(path)
        unlink = Path.unlink

        def refuse_locked(path, *args, **kwargs):
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(1, db.execute('SELECT count(*) FROM play_records').fetchone()[0])
            if path == old[0]:
                raise ValueError('backup unlink failed')
            return unlink(path, *args, **kwargs)

        body = self.approved()
        with patch.object(Path, 'unlink', refuse_locked):
            with self.assertLogs('dance_results.sqlite_safety', level='WARNING') as logs:
                result = self.commit(body)
        self.assertFalse(result['idempotent'])
        self.assertTrue(Path(result['backup_path']).exists())
        self.assertEqual(1, self.store().history()['total'])
        self.assertIn(str(old[0]), '\n'.join(logs.output))
        self.assertTrue(old[0].exists())
        self.assertFalse(old[1].exists())
        self.assertFalse(old[2].exists())
        self.assertEqual(11, len(list(directory.glob('*.pre-submit.*.sqlite3'))))

    def test_directory_error_is_logged_without_failing_committed_submit(self):
        directory = self.base / 'backups'
        directory.mkdir(exist_ok=True)
        before = {path: path.read_bytes() for path in directory.iterdir()}
        body = self.approved()

        def refuse_backups(path):
            self.assertEqual(directory, path)
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(1, db.execute('SELECT count(*) FROM play_records').fetchone()[0])
            raise TypeError('backup directory scan failed')

        with patch.object(Path, 'iterdir', refuse_backups):
            with self.assertLogs('dance_results.sqlite_safety', level='WARNING') as logs:
                result = self.commit(body)
        self.assertFalse(result['idempotent'])
        self.assertEqual(1, self.store().history()['total'])
        self.assertIn('backup directory scan failed', '\n'.join(logs.output))
        self.assertTrue(Path(result['backup_path']).exists())
        self.assertEqual(set(before) | {Path(result['backup_path'])}, set(directory.iterdir()))
        for path, contents in before.items():
            self.assertEqual(contents, path.read_bytes())

    def test_concurrent_services_use_sqlite_unique_session_and_review(self):
        body = self.approved()
        preview = self.store().prepare(body)
        request = {
            **body,
            'submission_token': preview['submission_token'],
            'submit_acknowledge': True,
        }
        results = []
        errors = []

        def work():
            try:
                independent = SubmissionService(
                    LibraryService(self.db),
                    ResultReviews(self.db, self.output, scoring_policy='independent-max-v2'),
                )
                results.append(independent.submit(copy.deepcopy(request)))
            except Exception as error:
                errors.append(error)

        threads = [threading.Thread(target=work) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 3)
        self.assertEqual(len({r['record']['record_id'] for r in results}), 1)
        self.assertEqual(sum(r['idempotent'] for r in results), 2)

    def test_same_score_same_image_different_sessions_are_separate(self):
        first = self.commit(self.approved())['record']
        self.clone_session()
        second = self.commit(self.approved())['record']
        self.assertNotEqual(first['record_id'], second['record_id'])
        self.assertEqual(first['screenshot_sha256'], second['screenshot_sha256'])
        self.assertEqual(self.store().history()['total'], 2)

    def test_changed_submission_never_overwrites_existing_record(self):
        body = self.approved()
        first = self.commit(body)['record']
        changed = {**body, 'values': fixture.values(perfect=9, cool=2), 'submit_acknowledge': True}
        with self.assertRaises(LibraryError):
            self.store().submit(changed)
        self.assertEqual(self.store().detail(first['record_id'])['ex_score'], 21)

    def test_missing_cool_unknown_status_or_unsaved_correction_blocked(self):
        body = self.approved()
        for changes in ({'cool': None}, {'completion_status': None}, {'perfect': 9, 'cool': 2}):
            preview = self.store().prepare({**body, 'values': fixture.values(**changes)})
            self.assertFalse(preview['can_submit'])
        self.assertEqual(self.store().history()['total'], 0)

    def test_only_saved_human_confirmation_can_submit(self):
        body = self.body(play_mode='single')
        self.assertFalse(self.store().prepare(body)['can_submit'])
        self.service.save({**body, 'confirm': False})
        self.assertFalse(self.store().prepare({**body, 'revision': 1})['can_submit'])

    def test_completed_unknown_or_mismatched_full_notes_cannot_submit(self):
        body = self.approved(values=fixture.values(total_notes=None), notes_verified=False)
        preview = self.store().prepare(body)
        self.assertTrue(preview['can_submit'])
        self.assertIsNone(preview['summary']['score']['max_score'])
        with self.assertRaises(LibraryError):
            self.service.save(self.body(revision=1, values=fixture.values(total_notes=12)))

    def test_failed_unknown_full_notes_stores_null_max_and_valid_ex_best(self):
        v = fixture.values(
            perfect=585,
            cool=32,
            bad=2,
            miss=45,
            max_combo=238,
            game_score=35575,
            grade='F',
            game_level=38,
            total_notes=None,
            completion_status='FAILED',
        )
        body = self.approved(values=v, notes_verified=False)
        record = self.commit(body)['record']
        self.assertEqual(record['ex_score'], 1202)
        self.assertEqual(record['lamp_status'], 'FAILED')
        for key in ('total_notes', 'max_score', 'max_difference', 'percentage'):
            self.assertIsNone(record[key])
        best = self.store().history(song_id=1)['bests'][0]
        self.assertEqual(best['highest_ex_score'], 1202)
        self.assertEqual(best['best_clear_lamp'], 'FAILED')

    def test_best_ex_and_lamp_are_independent_and_verified_failed_improves_score(self):
        self.commit(self.approved(values=fixture.values(perfect=8, cool=0, bad=3, max_combo=8)))
        self.clone_session()
        self.commit(self.approved(values=fixture.values(perfect=2, cool=9, max_combo=11)))
        self.clone_session()
        self.commit(
            self.approved(
                values=fixture.values(
                    perfect=10,
                    cool=0,
                    miss=1,
                    max_combo=10,
                    completion_status='FAILED',
                )
            )
        )
        best = self.store().history(song_id=1)['bests'][0]
        self.assertEqual(best['highest_ex_score'], 20)
        self.assertEqual(best['best_clear_lamp'], 'AC')
        self.assertEqual(self.store().history()['total'], 3)

    def test_difficulties_and_same_title_song_ids_stay_independent(self):
        self.commit(self.approved())
        self.clone_session()
        self.commit(self.approved(values=fixture.values(difficulty='EASY')))
        self.clone_session()
        song = self.service.candidates('JOINT')['candidates'][1]
        self.commit(
            self.approved(
                song_id=song['song_id'],
                root_id=song['root_id'],
                relative_path=song['relative_path'],
            )
        )
        self.assertEqual(self.store().history(song_id=1)['total'], 2)
        self.assertEqual(self.store().history(song_id=1, difficulty='EASY')['total'], 1)
        self.assertEqual(self.store().history(song_id=song['song_id'])['total'], 1)

    def test_official_k_submission_preserves_identity_and_does_not_invent_difficulty(self):
        import test_official_import as official_fixture
        from dance_results.official_import import import_catalog, read_catalog

        row = official_fixture.raw_row(
            title='JOINT',
            lvEasy='0',
            notesEasy='0',
            lvNormal='0',
            notesNormal='0',
            lvHard='17',
            notesHard='11',
        )
        import_catalog(
            self.db,
            read_catalog(official_fixture.csv_bytes([row]), 'official-test.csv'),
        )
        song = self.service.candidates('JOINT', 'official')['candidates'][0]
        record = self.commit(
            self.approved(
                song_id=song['song_id'],
                root_id=song['root_id'],
                relative_path=song['relative_path'],
            )
        )['record']
        self.assertEqual(record['source_type'], 'official')
        self.assertEqual(record['song_id'], song['song_id'])
        self.assertIsNone(record['pack_name'])
        self.assertEqual(record['evidence']['full_notes_source'], 'official_csv')
        self.assertEqual(self.store().history(song_id=1)['total'], 0)
        self.clone_session()
        with self.assertRaises(LibraryError):
            self.approved(
                song_id=song['song_id'],
                root_id=song['root_id'],
                relative_path=song['relative_path'],
                values=fixture.values(difficulty='EASY'),
            )

    def test_multiplayer_second_row_only_and_host_cannot_be_saved_under_own_name(self):
        rows = fixture.result_tokens()
        rows = [dict(t, text='HOST') if t['text'] == 'TC' else t for t in rows]
        rows += [
            fixture.token('TC', 185, 318),
            fixture.token('10', 368, 318),
            fixture.token('9', 480, 318),
            fixture.token('2', 556, 318),
            fixture.token('0', 635, 318),
            fixture.token('0', 713, 318),
            fixture.token('850', 888, 318),
            fixture.token('A+', 980, 318),
        ]
        ocr = parse_result(rows, 'Nobody')
        ocr['tokens'] = rows
        (self.output / 'sessions' / self.sid / 'result-review.json').unlink()
        self.service.ingest(self.session, ocr)
        body = self.approved(
            values={
                **fixture.values(perfect=9, cool=2, max_combo=10, game_score=850),
                'player_name': 'TC',
            },
            player_row_id='row-1',
        )
        body['play_mode'] = 'multiplayer'
        record = self.commit(body)['record']
        self.assertEqual(record['player_name'], 'TC')
        self.assertEqual(record['perfect'], 9)
        self.assertEqual(record['evidence']['player_row_id'], 'row-1')
        self.assertEqual(record['play_mode'], 'multiplayer')
        self.clone_session()
        (self.output / 'sessions' / self.sid / 'result-review.json').unlink()
        self.service.ingest(self.session, ocr)
        wrong = self.approved(
            values={**fixture.values(), 'player_name': 'TC'},
            player_row_id='row-0',
        )
        wrong['play_mode'] = 'multiplayer'
        preview = self.store().prepare(wrong)
        self.assertFalse(preview['can_submit'])
        self.assertIn('player_row_name_conflict', {i['code'] for i in preview['issues']})

    def test_catalog_metadata_change_after_preview_rejected(self):
        body = self.approved()
        store = self.store()
        preview = store.prepare(body)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute(
                "INSERT INTO game_difficulties(song_id,difficulty,game_level,level_source) "
                "VALUES(1,'HARD',99,'manual')"
            )
            db.commit()
        with self.assertRaises(LibraryError):
            store.submit(
                {**body, 'submission_token': preview['submission_token'], 'submit_acknowledge': True}
            )
        self.assertEqual(store.history()['total'], 0)

    def test_modified_image_or_session_blocks_submit(self):
        body = self.approved()
        store = self.store()
        preview = store.prepare(body)
        path = self.output / 'sessions' / self.sid / 'session.json'
        session = json.loads(path.read_text(encoding='utf8'))
        session['started_at'] = '2026-10-23T01:00:00+00:00'
        atomic_json(path, session)
        self.assertFalse(store.prepare(body)['can_submit'])
        with self.assertRaises(LibraryError):
            store.submit(
                {**body, 'submission_token': preview['submission_token'], 'submit_acknowledge': True}
            )
        with (path.parent / 'result.png').open('ab') as f:
            f.write(b'changed')
        with self.assertRaises(LibraryError):
            store.prepare(body)

    def test_transaction_failure_rolls_back_session_difficulty_and_record(self):
        body = self.approved()
        store = self.store()
        prepared = store.prepare(body)
        with closing(sqlite3.connect(self.db)) as db:
            before = audit(db)
        for checkpoint in ('after_difficulty', 'after_session', 'after_record', 'before_commit'):
            def fail(name, target=checkpoint):
                if name == target:
                    raise RuntimeError('injected ' + target)

            with patch.object(store, '_checkpoint', side_effect=fail):
                with self.assertRaises(RuntimeError):
                    store.submit(
                        {
                            **body,
                            'submission_token': prepared['submission_token'],
                            'submit_acknowledge': True,
                        }
                    )
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(audit(db), before)
                check_integrity(db)
        self.assertEqual(self.commit(body)['record']['record_id'], 1)

    def test_backup_failure_does_not_write_anything(self):
        body = self.approved()
        store = self.store()
        prepared = store.prepare(body)
        with closing(sqlite3.connect(self.db)) as db:
            before = audit(db)
        with patch('dance_results.submissions.verified_backup', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                store.submit(
                    {
                        **body,
                        'submission_token': prepared['submission_token'],
                        'submit_acknowledge': True,
                    }
                )
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(audit(db), before)

    def test_database_guards_formal_record_immutability(self):
        record = self.commit(self.approved())['record']
        with closing(sqlite3.connect(self.db)) as db:
            for sql in ('UPDATE play_records SET perfect=0', 'DELETE FROM play_records'):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
                db.rollback()
        self.assertEqual(self.store().detail(record['record_id'])['perfect'], 10)

    def test_database_unique_review_also_blocks_another_session(self):
        record = self.commit(self.approved())['record']
        with closing(sqlite3.connect(self.db)) as db:
            db.row_factory = sqlite3.Row
            db.execute(
                "INSERT INTO play_sessions(session_id,player_name,play_mode,room_status,player_status) "
                "VALUES('different-session','TC','single','result','completed')"
            )
            source = dict(
                db.execute(
                    'SELECT * FROM play_records WHERE record_id=?', (record['record_id'],)
                ).fetchone()
            )
            source.pop('record_id')
            source['session_id'] = 'different-session'
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'review_id'):
                db.execute(
                    'INSERT INTO play_records('
                    + ','.join(source)
                    + ') VALUES('
                    + ','.join('?' for _ in source)
                    + ')',
                    tuple(source.values()),
                )
            db.rollback()
        self.assertEqual(self.store().history()['total'], 1)

    def test_missing_source_image_preserves_readable_history(self):
        record = self.commit(self.approved())['record']
        (self.output / 'sessions' / self.sid / 'result.png').unlink()
        self.assertEqual(self.store().detail(record['record_id'])['ex_score'], 21)
        with self.assertRaises(LibraryError):
            self.store().image(record['record_id'])

    def test_http_confirmation_auth_history_restart_and_duplicate_submit(self):
        body = self.approved()
        server = create_server(self.db, monitor_directory=self.output)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        headers = {
            'X-Dance-Token': server.session_token,
            'Content-Type': 'application/json',
        }

        def post(path, data):
            return json.load(
                urlopen(Request(base + path, data=json.dumps(data).encode(), headers=headers))
            )

        try:
            self.assertIn('歷史成績', urlopen(base + '/history').read().decode())
            preview = post('/api/reviews/submission-preview', body)
            request = {
                **body,
                'submission_token': preview['submission_token'],
                'submit_acknowledge': True,
            }
            with self.assertRaises(HTTPError):
                urlopen(
                    Request(
                        base + '/api/reviews/submit',
                        data=json.dumps(request).encode(),
                        headers={'Content-Type': 'application/json'},
                    )
                )
            saved = post('/api/reviews/submit', request)
            again = post('/api/reviews/submit', request)
            self.assertEqual(saved['record']['record_id'], again['record']['record_id'])
            history = json.load(urlopen(Request(base + '/api/history', headers=headers)))
            self.assertEqual(history['total'], 1)
            image_req = Request(
                base + '/api/history/image?record_id=' + str(saved['record']['record_id']),
                headers={'X-Dance-Token': server.session_token},
            )
            with urlopen(image_req) as response:
                self.assertEqual(response.read(), self.service.image(self.sid))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)
        restored = SubmissionService(
            LibraryService(self.db),
            ResultReviews(self.db, self.output, scoring_policy='independent-max-v2'),
        )
        self.assertEqual(restored.history()['total'], 1)


class CustomMaxOcrSubmissionTests(unittest.TestCase):
    tearDown = fixture.ReviewPersistenceTests.tearDown
    body = fixture.ReviewPersistenceTests.body
    store = SubmissionTests.store
    commit = SubmissionTests.commit
    clone_session = SubmissionTests.clone_session
    def auto_store(self):
        import test_phase5c as auto_fixture

        return auto_fixture.Phase5CTests.auto_store(self)

    def setUp(self):
        fixture.ReviewPersistenceTests.setUp(self)
        self.service.scoring_policy = 'custom-judged-v1'
        self.base_selection = copy.deepcopy(self.session['selection'])
        self.session['selection'] = None
        self.sync_session()

    def official_auto(self):
        import test_phase5c as auto_fixture

        self.session['selection'] = copy.deepcopy(self.base_selection)
        return auto_fixture.Phase5CTests.official_auto(self)

    def sync_session(self):
        folder, row = self.service._read(self.sid)
        row['locked_session'] = copy.deepcopy(self.session)
        atomic_json(folder / 'session.json', self.session)
        atomic_json(folder / 'result-review.json', row)

    def approved(self, **values):
        b = self.body(max_basis={}, values=fixture.values(**values))
        if self.session.get('song_id') != 1:
            with self.store().library.open() as lib:
                song = lib.connection.execute(
                    'SELECT * FROM songs WHERE song_id=?', (self.session['song_id'],)
                ).fetchone()
                b.update(
                    song_id=song['song_id'],
                    root_id=song['root_id'],
                    relative_path=song['relative_folder'],
                )
        saved = self.service.save(b)
        b.update(revision=saved['revision'], play_mode='single')
        return b

    def test_low_confidence_remains_pending_until_manual_confirmation(self):
        folder, row = self.service._read(self.sid)
        row['ocr']['fields']['cool']['confidence'] = 0.4
        atomic_json(folder / 'result-review.json', row)
        b = self.body(max_basis={})
        p = self.service.preview(b)
        self.assertIn('cool', p['ocr_fields_requiring_review'])
        self.assertIsNone(p['lamp_preview'])
        r = self.commit(self.approved())['record']
        self.assertEqual(r['lamp_status'], 'AC')
        self.assertEqual(r['evidence']['review']['ocr']['fields']['cool']['confidence'], 0.4)

    def test_null_judgment_never_becomes_zero(self):
        b = self.body(max_basis={}, values=fixture.values(cool=None))
        p = self.service.preview(b)
        self.assertFalse(p['can_confirm'])
        self.assertIsNone(p['max_score'])

    def test_same_session_idempotency_and_failed_transaction_rollback(self):
        b = self.approved()
        store = self.store()
        p = store.prepare(b)
        request = {
            **b,
            'submit_acknowledge': True,
            'submission_token': p['submission_token'],
        }
        with closing(sqlite3.connect(self.db)) as db:
            before = audit(db)
        with patch.object(
            store,
            '_checkpoint',
            side_effect=lambda name: (_ for _ in ()).throw(RuntimeError('rollback'))
            if name == 'after_record'
            else None,
        ):
            with self.assertRaises(RuntimeError):
                store.submit(request)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(audit(db), before)
        first = store.submit(request)
        second = store.submit(request)
        self.assertEqual(first['record']['record_id'], second['record']['record_id'])
        self.assertTrue(second['idempotent'])

    def test_trusted_automatic_result_uses_custom_max_without_proof(self):
        self.official_auto()
        r = self.auto_store().submit_verified(self.sid)['record']
        self.assertEqual(r['max_score'], 22)
        self.assertEqual(r['lamp_status'], 'AC')
        self.assertEqual(r['confirmation_method'], 'verified_auto')

    def test_screen_selection_difference_automatic_remains_conservative(self):
        self.official_auto()
        folder, row = self.service._read(self.sid)
        row['ocr']['fields']['bad']['value'] = 1
        for pr in row['ocr']['player_rows']:
            if pr['name'] == 'TC':
                pr['fields']['bad']['value'] = 1
        atomic_json(folder / 'result-review.json', row)
        with self.assertRaisesRegex(LibraryError, 'automatic_temporal_field_conflict'):
            self.auto_store().submit_verified(self.sid)

    def test_cross_session_conflict_blocks_automatic_even_if_catalog_matches(self):
        self.official_auto()
        with closing(sqlite3.connect(self.db)) as db:
            db.row_factory = sqlite3.Row
            self.assertFalse(comparison(db, 1, 'HARD', 11)['ranking_paused'])
        saved = self.approved()
        self.commit(saved)
        self.clone_session()
        self.session['selection'] = None
        self.sync_session()
        self.commit(self.approved(perfect=12, cool=0, max_combo=12, total_notes=11))
        self.clone_session()
        self.official_auto()
        with self.assertRaisesRegex(LibraryError, 'cross_session_basis_conflict'):
            self.auto_store().submit_verified(self.sid)


if __name__ == '__main__':
    unittest.main()
