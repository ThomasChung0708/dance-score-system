"""Phase 5A shared scoring, history reads, DB guards, and Schema 6 migrations."""
from contextlib import closing
from functools import partial
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from dance_results.database import LibraryDatabase, SCHEMA_VERSION
from dance_results.library_service import LibraryError, LibraryService
from dance_results.migrations_v6 import migrate_v5
from dance_results.official_import import import_catalog, read_catalog
from dance_results.scoring import calculate as _calculate, percentage_display
from dance_results.sqlite_safety import audit, check_integrity
from dance_results.submissions import SubmissionService
from tests._legacy_records import (
    DEFAULT_PNG,
    LegacyCatalogFixture,
    result_values,
    setup_v5_migration_db,
    teardown_v5_migration_db,
)
from tests.test_game_sync import GameFixture, csv_bytes, k_row, official_line

calculate = partial(_calculate, max_basis={})


class ScoringCoreTests(unittest.TestCase):
    def test_integer_score_and_display_boundaries_with_decimal_half_up(self):
        for p, c, b, expected in [
            (1995, 5, 0, 'MAX -5'),
            (1850, 150, 0, 'MAX -150'),
            (1849, 151, 0, '96.23%'),
        ]:
            v = result_values(perfect=p, cool=c, bad=b, miss=0, max_combo=2000, total_notes=2000)
            score = calculate(
                v,
                notes_verified=True,
                identity_confirmed=True,
                max_basis=dict(notes=v['total_notes'], verified=True),
            )
            self.assertEqual(score['display'], expected)
            self.assertIs(type(score['ex_score']), int)
            self.assertIs(type(score['difference']), int)
        self.assertEqual(score['percentage'], 96.225)

    def test_unknown_zero_negative_and_bool_never_generate_percentage(self):
        for total in (None, 0, -1, True):
            score = calculate(
                result_values(total_notes=total),
                notes_verified=True,
                identity_confirmed=True,
            )
            self.assertIsNone(score['max_score'])
            self.assertIsNone(score['percentage'])
        self.assertIsNone(percentage_display(0, 0))
        self.assertIsNone(
            calculate(
                result_values(cool=None),
                notes_verified=True,
                identity_confirmed=True,
            )['ex_score']
        )

    def test_acp_ac_clear_failed_require_verified_completion(self):
        for changes, expected in [
            ({'perfect': 11, 'cool': 0}, 'ACP'),
            ({}, 'AC'),
            ({'perfect': 9, 'bad': 1, 'max_combo': 10}, 'CLEAR'),
            ({'completion_status': 'FAILED'}, 'FAILED'),
        ]:
            self.assertEqual(
                calculate(
                    result_values(**changes),
                    notes_verified=True,
                    identity_confirmed=True,
                    max_basis=dict(notes=11, verified=True),
                )['lamp_preview'],
                expected,
            )
        for changes in (
            {'completion_status': None},
            {
                'perfect': 0,
                'cool': 0,
                'bad': 0,
                'miss': 0,
                'max_combo': 0,
                'total_notes': None,
            },
        ):
            self.assertIsNone(
                calculate(
                    result_values(**changes),
                    notes_verified=False,
                    identity_confirmed=True,
                )['lamp_preview']
            )


class HistoryReadAndGuardTests(LegacyCatalogFixture, unittest.TestCase):
    def test_legacy_record_history_detail_and_image_read(self):
        record = self.seed_record()
        self.assertEqual(record['ex_score'], 21)
        self.assertEqual(record['max_score'], 22)
        self.assertEqual(record['max_difference'], 1)
        self.assertEqual(record['lamp_status'], 'AC')
        self.assertEqual(record['game_level'], 17)
        self.assertEqual(record['max_combo'], 11)
        self.assertEqual(record['confirmation_method'], 'manual_review')
        self.assertTrue(record['review_id'])
        self.assertEqual(self.store().history()['total'], 1)
        self.assertEqual(self.store().image(record['record_id']), DEFAULT_PNG)

    def test_same_score_same_image_different_sessions_are_separate(self):
        first = self.seed_record()
        second = self.seed_record()
        self.assertNotEqual(first['record_id'], second['record_id'])
        self.assertEqual(first['screenshot_sha256'], second['screenshot_sha256'])
        self.assertEqual(self.store().history()['total'], 2)

    def test_failed_unknown_full_notes_stores_null_max_and_valid_ex_best(self):
        record = self.seed_record(
            perfect=585,
            cool=32,
            bad=2,
            miss=45,
            max_combo=238,
            game_score=35575,
            grade='F',
            game_level=38,
            total_notes=None,
            notes_verified=False,
            completion_status='FAILED',
        )
        self.assertEqual(record['ex_score'], 1202)
        self.assertEqual(record['lamp_status'], 'FAILED')
        for key in ('total_notes', 'max_score', 'max_difference', 'percentage'):
            self.assertIsNone(record[key])
        best = self.store().history(song_id=1)['bests'][0]
        self.assertEqual(best['highest_ex_score'], 1202)
        self.assertEqual(best['best_clear_lamp'], 'FAILED')

    def test_best_ex_and_lamp_are_independent_and_verified_failed_improves_score(self):
        self.seed_record(perfect=8, cool=0, bad=3, max_combo=8)
        self.seed_record(perfect=2, cool=9, max_combo=11)
        self.seed_record(
            perfect=10,
            cool=0,
            miss=1,
            max_combo=10,
            total_notes=None,
            notes_verified=False,
            completion_status='FAILED',
        )
        best = self.store().history(song_id=1)['bests'][0]
        self.assertEqual(best['highest_ex_score'], 20)
        self.assertEqual(best['best_clear_lamp'], 'AC')
        self.assertEqual(self.store().history()['total'], 3)

    def test_difficulties_and_same_title_song_ids_stay_independent(self):
        self.seed_record(song_id=1, difficulty='HARD')
        self.seed_record(song_id=1, difficulty='EASY')
        self.seed_record(song_id=2, difficulty='HARD')
        self.assertEqual(self.store().history(song_id=1)['total'], 2)
        self.assertEqual(self.store().history(song_id=1, difficulty='EASY')['total'], 1)
        self.assertEqual(self.store().history(song_id=2)['total'], 1)

    def test_official_k_record_preserves_identity_and_official_source(self):
        row = k_row(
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
            read_catalog(csv_bytes([row]), 'official-test.csv'),
        )
        with closing(sqlite3.connect(self.db)) as db:
            official_id = db.execute(
                "SELECT song_id FROM songs WHERE source_type='official'"
            ).fetchone()[0]
        record = self.seed_record(song_id=official_id, difficulty='HARD')
        self.assertEqual(record['source_type'], 'official')
        self.assertEqual(record['song_id'], official_id)
        self.assertIsNone(record['pack_name'])
        self.assertEqual(record['evidence']['full_notes_source'], 'official_csv')
        self.assertEqual(self.store().history(song_id=1)['total'], 0)

    def test_multiplayer_record_preserves_player_name_and_play_mode(self):
        record = self.seed_record(
            perfect=9,
            cool=2,
            max_combo=10,
            game_score=850,
            play_mode='multiplayer',
            player_name='TC',
        )
        self.assertEqual(record['player_name'], 'TC')
        self.assertEqual(record['perfect'], 9)
        self.assertEqual(record['evidence']['player_row_id'], 'row-1')
        self.assertEqual(record['play_mode'], 'multiplayer')

    def test_database_guards_formal_record_immutability(self):
        record = self.seed_record()
        with closing(sqlite3.connect(self.db)) as db:
            for sql in ('UPDATE play_records SET perfect=0', 'DELETE FROM play_records'):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
                db.rollback()
        self.assertEqual(self.store().detail(record['record_id'])['perfect'], 10)

    def test_database_unique_review_also_blocks_another_session(self):
        record = self.seed_record()
        with closing(sqlite3.connect(self.db)) as db:
            db.row_factory = sqlite3.Row
            db.execute(
                "INSERT INTO play_sessions(session_id,player_name,play_mode,room_status,player_status) "
                "VALUES('different-session','TC','single','result','completed')"
            )
            source = dict(
                db.execute(
                    'SELECT * FROM play_records WHERE record_id=?',
                    (record['record_id'],),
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
        record = self.seed_record()
        Path(record['screenshot_path']).unlink()
        self.assertEqual(self.store().detail(record['record_id'])['ex_score'], 21)
        with self.assertRaises(LibraryError):
            self.store().image(record['record_id'])

    def test_game_sync_record_image_returns_404_with_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = GameFixture(Path(tmp).resolve())
            game.append(official_line())
            game.sync.run_once()
            record_id = game.records()[0]['record_id']
            store = SubmissionService(LibraryService(game.database), None)
            with self.assertRaises(LibraryError) as caught:
                store.image(record_id)
            self.assertEqual(caught.exception.status, 404)
            self.assertIn('results.jsonl', str(caught.exception))


class SubmissionMigrationTests(unittest.TestCase):
    def setUp(self):
        setup_v5_migration_db(self)

    def tearDown(self):
        teardown_v5_migration_db(self)

    def test_schema6_preserves_nonempty_history_external_fks_views_and_backup(self):
        with LibraryDatabase(self.path) as library:
            db = library.connection
            migration = library.migration_results[0]
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(
                audit(db, self.columns)['play_records'],
                self.before['play_records'],
            )
            self.assertEqual(
                db.execute('SELECT * FROM user_difficulties WHERE difficulty_id=301').fetchone()[0],
                301,
            )
            self.assertEqual(
                db.execute('SELECT difficulty_id FROM extra_history').fetchone()[0],
                301,
            )
            self.assertEqual(migration['before'], migration['after'])
            check_integrity(db)
        with closing(sqlite3.connect(migration['backup_path'])) as backup:
            self.assertEqual(audit(backup), self.before)
            self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0], 5)

    def test_late_migration_failure_rolls_back_all_added_columns_and_indexes(self):
        with closing(sqlite3.connect(self.path)) as db:
            with patch(
                'dance_results.migrations_v6.check_integrity',
                side_effect=[None, RuntimeError('injected migration failure')],
            ):
                with self.assertRaises(RuntimeError):
                    migrate_v5(db, self.path)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 5)
            self.assertNotIn(
                'review_id',
                [r[1] for r in db.execute('PRAGMA table_info(play_records)')],
            )
            self.assertEqual(audit(db), self.before)


if __name__ == '__main__':
    unittest.main()
