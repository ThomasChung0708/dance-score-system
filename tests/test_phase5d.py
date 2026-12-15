"""Recent My Best updates from immutable committed evidence, without OCR fixtures."""
from pathlib import Path
import tempfile
import unittest

from dance_results.database import LibraryDatabase, SCHEMA_VERSION
from dance_results.recent_updates import recent_updates
from dance_results.scanner import scan_library
from tests._legacy_records import LegacyCatalogFixture
from tests.test_game_sync import GameFixture, official_line


class RecentTests(LegacyCatalogFixture, unittest.TestCase):
    scoring_policy = 'custom-judged-v1'

    def recent(self):
        with self.store().library.open() as lib:
            return recent_updates(lib.connection)

    def save_score(self, p, c, b=0, m=0, difficulty='HARD', **kwargs):
        return self.seed_record(
            perfect=p,
            cool=c,
            bad=b,
            miss=m,
            max_combo=p + c,
            total_notes=p + c + b + m,
            difficulty=difficulty,
            **kwargs,
        )

    def test_first_best_and_strict_new_score_not_equal_or_lower(self):
        self.save_score(500, 500)
        row = self.recent()['updates'][0]
        self.assertEqual(
            (row['update_type'], row['previous_best_ex'], row['new_best_ex']),
            ('FIRST BEST', None, 1500),
        )
        second = self.save_score(600, 400)
        row = self.recent()['updates'][0]
        self.assertEqual(
            (row['record_id'], row['update_type'], row['improvement']),
            (second['record_id'], 'NEW SCORE', 100),
        )
        self.save_score(600, 400)
        self.save_score(400, 600)
        self.assertEqual(self.recent()['updates'][0]['record_id'], second['record_id'])

    def test_ac_to_acp_updates_acp_to_ac_does_not(self):
        self.save_score(990, 10)
        acp = self.save_score(1000, 0)
        self.assertEqual(acp['lamp_status'], 'ACP')
        self.assertEqual(self.recent()['updates'][0]['improvement'], 10)
        self.save_score(990, 10)
        self.assertEqual(self.recent()['updates'][0]['record_id'], acp['record_id'])

    def test_zero_formal_best_is_distinct_from_no_record(self):
        self.assertEqual(self.recent()['updates'], [])
        self.save_score(0, 0, 1000)
        self.assertEqual(self.recent()['updates'][0]['update_type'], 'FIRST BEST')
        self.save_score(0, 1, 999)
        r = self.recent()['updates'][0]
        self.assertEqual((r['previous_best_ex'], r['improvement']), (0, 1))

    def test_lamp_only_update_does_not_replace_score_update(self):
        first = self.save_score(810, 180, 10)
        ac = self.save_score(700, 300)
        self.assertTrue(ac['achievement_feedback']['new_lamp'])
        self.assertFalse(ac['achievement_feedback']['new_score'])
        self.assertEqual(self.recent()['updates'][0]['record_id'], first['record_id'])

    def test_pending_scan_do_not_make_recent_but_valid_failed_score_does(self):
        self.assertEqual(self.recent()['updates'], [])
        self.seed_record(
            perfect=10,
            cool=1,
            bad=0,
            miss=0,
            max_combo=11,
            total_notes=None,
            notes_verified=False,
            completion_status='FAILED',
        )
        self.assertEqual(self.recent()['updates'][0]['lamp_status'], 'FAILED')
        with self.store().library.open() as lib:
            self.assertEqual(
                lib.connection.execute('PRAGMA user_version').fetchone()[0],
                SCHEMA_VERSION,
            )

    def test_cross_session_conflict_suppresses_uncomparable_chart(self):
        self.save_score(1005, 10)
        self.seed_record(
            perfect=1013,
            cool=0,
            bad=0,
            miss=0,
            max_combo=1013,
            total_notes=1015,
        )
        self.assertEqual(self.recent()['updates'], [])

    def test_difficulties_are_separate_single_rows(self):
        self.save_score(500, 500)
        self.save_score(500, 500, difficulty='NORMAL')
        rows = self.recent()['updates']
        self.assertEqual(len(rows), 2)
        self.assertEqual({r['difficulty'] for r in rows}, {'HARD', 'NORMAL'})

    def test_known_max_policies_with_confirmed_same_ex_formula_bridge_safely(self):
        self.seed_record(
            scoring_policy='independent-max-v2',
            perfect=500,
            cool=500,
            bad=0,
            miss=0,
            max_combo=1000,
            total_notes=None,
            notes_verified=False,
        )
        r = self.save_score(600, 400, scoring_policy='custom-judged-v1')
        self.assertTrue(r['achievement_feedback']['new_score'])
        self.assertEqual(self.recent()['updates'][0]['improvement'], 100)

    def test_repeated_submit_and_repeated_query_preserve_recent(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = GameFixture(Path(tmp).resolve())
            line = official_line()
            game.append(line)
            game.sync.run_once()
            with game.db() as db:
                before = recent_updates(db)
            self.assertEqual(len(before['updates']), 1)
            game.append(line)
            game.sync.run_once()
            with game.db() as db:
                self.assertEqual(before, recent_updates(db))
                self.assertEqual(len(game.records()), 1)

    def test_latest_30_distinct_same_title_song_ids_and_played_at_order(self):
        root = self.base / 'SONG'
        for i in range(35):
            d = root / 'Same Title Pack' / str(i)
            d.mkdir(parents=True)
            (d / 'a.sm').write_text('#TITLE:JOINT;', encoding='utf8')
        with LibraryDatabase(self.db) as lib:
            lib.sync(scan_library(root))
            ids = [
                r[0]
                for r in lib.connection.execute(
                    "SELECT song_id FROM songs WHERE relative_folder LIKE 'Same Title Pack%' ORDER BY song_id"
                )
            ]
        for i, sid in enumerate(ids):
            self.save_score(
                10,
                1,
                song_id=sid,
                played_at=f'2026-10-22T00:{i:02d}:00+00:00',
            )
        rows = self.recent()['updates']
        self.assertEqual(len(rows), 30)
        self.assertEqual(len({r['song_id'] for r in rows}), 30)
        self.assertEqual(rows[0]['song_id'], ids[-1])
        self.assertEqual(rows[-1]['song_id'], ids[5])
        # Late submission of an old play sorts by played_at, never confirmed_at.
        self.save_score(
            10,
            1,
            song_id=1,
            played_at='2026-10-22T00:01:00+00:00',
        )
        self.assertEqual(self.recent()['updates'][0]['song_id'], ids[-1])


if __name__ == '__main__':
    unittest.main()
