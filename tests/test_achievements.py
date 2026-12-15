"""Phase 5B: achievement rules, real GameSync transactions, and HTTP contracts."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from dance_results.achievements import empty_progress, feedback, record_summary
from dance_results.game_sync import GameSync
from dance_results.gui import create_server
from dance_results.library_service import LibraryService
from dance_results.sqlite_safety import audit
from dance_results.submissions import SubmissionService
from tests.test_game_sync import GameFixture, official_line


class AchievementRulesTests(unittest.TestCase):
    def test_unplayed_first_clear_has_score_and_lamp_events(self):
        f = feedback(empty_progress('HARD'), ex_score=160, lamp='CLEAR', completion='COMPLETED')
        self.assertEqual(f['primary'], 'FIRST CLEAR')
        self.assertTrue(
            f['new_score'] and f['new_lamp'] and f['first_record'] and f['first_clear']
        )

    def test_acp_takes_precedence_over_simultaneous_new_score(self):
        p = empty_progress('HARD')
        p.update(best_lamp='AC', best_ex_score=100, record_count=2, completed_count=2)
        f = feedback(p, ex_score=110, lamp='ACP', completion='COMPLETED')
        self.assertEqual(f['primary'], 'FIRST ACP')
        self.assertEqual(f['score_delta'], 10)
        self.assertEqual(f['events'], ['FIRST_ACP', 'NEW_SCORE', 'NEW_LAMP'])

    def test_failed_can_improve_score_without_faking_clear(self):
        f = feedback(empty_progress('HARD'), ex_score=200, lamp='FAILED', completion='FAILED')
        self.assertEqual(f['tone'], 'SCORE')
        self.assertTrue(f['new_score'] and f['new_lamp'])
        self.assertEqual(f['best_lamp'], 'FAILED')
        self.assertEqual(f['best_ex_score'], 200)

    def test_equal_or_worse_record_is_saved_not_new(self):
        p = empty_progress('HARD')
        p.update(best_lamp='ACP', best_ex_score=100, record_count=2, completed_count=2)
        for ex, lamp in [(100, 'ACP'), (90, 'CLEAR'), (99, 'AC')]:
            f = feedback(p, ex_score=ex, lamp=lamp, completion='COMPLETED')
            self.assertEqual(f['events'], ['SAVED'])
            self.assertEqual(f['best_lamp'], 'ACP')

    def test_legacy_record_without_feedback_does_not_invent_new(self):
        r = record_summary(dict(record_id=1, ex_score=21, max_score=22, feedback_json=None))
        self.assertIsNone(r['feedback'])
        self.assertIsNone(r['display'])
        self.assertEqual(r['max_status'], 'legacy_basis_unreviewed')

    def test_score_only_update_preserves_better_lamp(self):
        p = empty_progress('HARD')
        p.update(best_lamp='AC', best_ex_score=160, record_count=2, completed_count=2)
        f = feedback(p, ex_score=180, lamp='CLEAR', completion='COMPLETED')
        self.assertEqual(f['primary'], 'NEW SCORE')
        self.assertEqual(f['score_delta'], 20)
        self.assertEqual(f['events'], ['NEW_SCORE'])
        self.assertEqual(f['best_lamp'], 'AC')


class AchievementSubmissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.fixture = GameFixture(self.base)
        self.fixture.write_cache(
            [
                (
                    0,
                    '\\Pack A\\Folder A',
                    'Pack A',
                    [
                        {
                            'key': '',
                            'title': 'JOINT',
                            'artist': 'Artist',
                            'pack_id': 'sha256:joint-a',
                            'charts': [(1, 12, 11), (2, 17, 11)],
                        },
                    ],
                ),
                (
                    0,
                    '\\Pack A\\Folder B',
                    'Pack A',
                    [
                        {
                            'key': '',
                            'title': 'JOINT',
                            'artist': 'Artist',
                            'pack_id': 'sha256:joint-b',
                            'charts': [(1, 12, 11), (2, 17, 11)],
                        },
                    ],
                ),
            ]
        )
        self.fixture.sync.run_once()
        self.db = self.fixture.database
        self.service = LibraryService(self.db)
        self.store = SubmissionService(self.service, None)
        with self.fixture.db() as db:
            rows = db.execute(
                "SELECT song_id, root_id, relative_folder FROM songs "
                "WHERE latest_title='JOINT' ORDER BY relative_folder"
            ).fetchall()
        self.song_a = dict(rows[0])
        self.song_b = dict(rows[1])
        self._seq = 0

    def _joint_line(self, *, folder_name='Folder A', pack_id='sha256:joint-a', **changes):
        self._seq += 1
        folder = self.fixture.songs_root / 'Pack A' / folder_name
        song = {
            'kind': 'external',
            'title': 'JOINT',
            'artist': 'Artist',
            'packId': pack_id,
            'folder': str(folder),
            'songKey': '',
            'chart': str(folder / 'song.sm'),
            'chartIndex': 0,
            'format': 2,
        }
        line = official_line(
            at=f'2026-11-17T12:{self._seq // 60:02d}:{self._seq % 60:02d}Z',
            song=song,
            difficulty='hard',
            level=17,
            chartJudged=11,
            perfect=10,
            cool=1,
            bad=0,
            miss=0,
            maxCombo=11,
            score=900,
            grade='A+',
            failed=False,
            online=False,
            host=True,
            mode=0,
            players=1,
        )
        line.update(changes)
        return line

    def sync_play(self, **changes):
        line = self._joint_line(**changes)
        self.fixture.append(line)
        self.fixture.sync.run_once()
        record_id = self.fixture.records()[-1]['record_id']
        return self.store.detail(record_id), line

    def test_clear_ac_acp_transitions_and_independent_best_records(self):
        clear, _ = self.sync_play(perfect=8, cool=0, bad=3, miss=0, maxCombo=8)
        self.assertEqual(clear['achievement_feedback']['old_best_lamp'], 'UNPLAYED')
        ac, _ = self.sync_play(perfect=2, cool=9, bad=0, miss=0, maxCombo=11)
        f = ac['achievement_feedback']
        self.assertEqual(f['old_best_lamp'], 'CLEAR')
        self.assertTrue(f['new_lamp'])
        self.assertFalse(f['new_score'])
        detail = LibraryService(self.db).detail(self.song_a['root_id'], self.song_a['song_id'])
        hard = next(p for p in detail['progress'] if p['difficulty'] == 'HARD')
        self.assertEqual(hard['best_score_record']['record_id'], clear['record_id'])
        self.assertEqual(hard['best_lamp_record_id'], ac['record_id'])
        acp, _ = self.sync_play(perfect=11, cool=0, bad=0, miss=0, maxCombo=11)
        f = acp['achievement_feedback']
        self.assertEqual(f['old_best_lamp'], 'AC')
        self.assertEqual(f['primary'], 'FIRST ACP')
        self.assertEqual(f['score_delta'], 6)
        self.assertTrue(f['new_lamp'] and f['new_score'])

    def test_failed_higher_ex_replaces_score_only(self):
        self.sync_play(perfect=8, cool=0, bad=3, miss=0, maxCombo=8)
        failed, _ = self.sync_play(
            perfect=10, cool=0, bad=0, miss=1, maxCombo=10, failed=True
        )
        f = failed['achievement_feedback']
        self.assertEqual(f['events'], ['NEW_SCORE'])
        self.assertEqual((f['best_ex_score'], f['best_lamp']), (20, 'CLEAR'))
        p = next(
            p
            for p in LibraryService(self.db).detail(
                self.song_a['root_id'], self.song_a['song_id']
            )['progress']
            if p['difficulty'] == 'HARD'
        )
        self.assertEqual(p['best_score_record']['record_id'], failed['record_id'])
        self.assertEqual(p['latest_record']['record_id'], failed['record_id'])

    def test_higher_clear_score_and_better_ac_lamp_have_different_record_ids(self):
        ac, _ = self.sync_play(perfect=2, cool=9, bad=0, miss=0, maxCombo=11)
        clear, _ = self.sync_play(perfect=9, cool=0, bad=2, miss=0, maxCombo=9)
        self.assertEqual(clear['achievement_feedback']['events'], ['NEW_SCORE'])
        p = next(
            p
            for p in LibraryService(self.db).detail(
                self.song_a['root_id'], self.song_a['song_id']
            )['progress']
            if p['difficulty'] == 'HARD'
        )
        self.assertEqual(p['best_score_record']['record_id'], clear['record_id'])
        self.assertEqual(p['best_lamp_record_id'], ac['record_id'])

    def test_first_failed_then_first_clear(self):
        self.sync_play(perfect=5, cool=1, bad=0, miss=2, maxCombo=6, failed=True)
        r, _ = self.sync_play(perfect=8, cool=0, bad=3, miss=0, maxCombo=8)
        f = r['achievement_feedback']
        self.assertFalse(f['first_record'])
        self.assertTrue(f['first_clear'])
        self.assertEqual(f['old_best_lamp'], 'FAILED')
        self.assertEqual(f['best_lamp'], 'CLEAR')

    def test_equal_score_after_acp_only_saved(self):
        self.sync_play(perfect=11, cool=0, bad=0, miss=0, maxCombo=11)
        r, _ = self.sync_play(perfect=11, cool=0, bad=0, miss=0, maxCombo=11)
        self.assertEqual(r['achievement_feedback']['events'], ['SAVED'])

    def test_retry_retains_original_feedback_even_after_later_play(self):
        r, first_line = self.sync_play()
        self.sync_play(perfect=11, cool=0, bad=0, miss=0, maxCombo=11)
        self.fixture.append(first_line)
        self.fixture.sync.run_once()
        retried = self.store.detail(r['record_id'])
        self.assertEqual(retried['achievement_feedback'], r['achievement_feedback'])
        self.assertEqual(self.store.history()['total'], 2)

    def test_list_detail_and_restarted_service_agree(self):
        r, _ = self.sync_play()
        service = LibraryService(self.db)
        listed = next(
            s
            for s in service.songs(self.song_a['root_id'])['songs']
            if s['song_id'] == self.song_a['song_id']
        )
        self.assertEqual(
            listed['progress'],
            service.detail(self.song_a['root_id'], self.song_a['song_id'])['progress'],
        )
        fresh = LibraryService(self.db).detail(self.song_a['root_id'], self.song_a['song_id'])
        hard = next(p for p in fresh['progress'] if p['difficulty'] == 'HARD')
        self.assertEqual(hard['best_lamp'], 'AC')
        self.assertEqual(hard['best_ex_score'], 21)
        self.assertEqual(hard['latest_record']['feedback'], r['achievement_feedback'])
        self.assertTrue(hard['recently_updated'])
        for p in fresh['progress']:
            if p['difficulty'] != 'HARD':
                self.assertEqual(p['best_lamp'], 'UNPLAYED')

    def test_namesakes_and_different_difficulties_do_not_share_lamps(self):
        self.sync_play()
        self.sync_play(
            folder_name='Folder B',
            pack_id='sha256:joint-b',
            perfect=11,
            cool=0,
            bad=0,
            miss=0,
            maxCombo=11,
        )
        self.sync_play(
            difficulty='normal',
            level=12,
            perfect=8,
            cool=0,
            bad=3,
            miss=0,
            maxCombo=8,
        )
        service = LibraryService(self.db)
        one = {
            p['difficulty']: p
            for p in service.detail(self.song_a['root_id'], self.song_a['song_id'])['progress']
        }
        two = {
            p['difficulty']: p
            for p in service.detail(self.song_b['root_id'], self.song_b['song_id'])['progress']
        }
        self.assertEqual(
            (one['HARD']['best_lamp'], one['NORMAL']['best_lamp'], two['HARD']['best_lamp']),
            ('AC', 'CLEAR', 'ACP'),
        )
        self.assertEqual(two['NORMAL']['best_lamp'], 'UNPLAYED')

    def test_unsubmitted_pending_confirmation_is_unplayed(self):
        # A rejected game-log line (judgment sum mismatch) never enters play_records.
        self.fixture.append(
            self._joint_line(perfect=9, cool=0, bad=0, miss=0, maxCombo=9)
        )
        self.fixture.sync.run_once()
        detail = LibraryService(self.db).detail(self.song_a['root_id'], self.song_a['song_id'])
        self.assertTrue(all(p['best_lamp'] == 'UNPLAYED' for p in detail['progress']))

    def test_rollback_does_not_save_or_announce_achievement(self):
        self.fixture.append(self._joint_line())
        with closing(sqlite3.connect(self.db)) as db:
            before = audit(db)
        with patch(
            'dance_results.game_sync.check_integrity',
            side_effect=RuntimeError('test rollback'),
        ):
            with self.assertRaisesRegex(RuntimeError, 'test rollback'):
                self.fixture.sync.run_once()
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(audit(db), before)
        self.fixture.sync.run_once()
        r = self.store.detail(self.fixture.records()[-1]['record_id'])
        self.assertTrue(r['achievement_feedback']['first_record'])

    def test_concurrent_equal_upgrades_have_one_new_score_and_one_new_lamp(self):
        self.sync_play()
        self.fixture.append(
            self._joint_line(perfect=11, cool=0, bad=0, miss=0, maxCombo=11),
            self._joint_line(perfect=11, cool=0, bad=0, miss=0, maxCombo=11),
        )
        write_lock = threading.Lock()
        errors = []

        def run_sync():
            try:
                sync = GameSync(self.db, self.db.parent, write_lock=write_lock)
                sync.run_once()
            except Exception as error:
                errors.append(error)

        workers = [threading.Thread(target=run_sync) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(10)
        self.assertEqual(errors, [])
        records = [self.store.detail(row['record_id']) for row in self.fixture.records()]
        upgrades = records[1:]
        self.assertEqual(len(upgrades), 2)
        self.assertEqual(sum(r['achievement_feedback']['new_score'] for r in upgrades), 1)
        self.assertEqual(sum(r['achievement_feedback']['new_lamp'] for r in upgrades), 1)

    def test_http_assets_progress_and_reduced_motion_contract(self):
        self.sync_play()
        server = create_server(
            self.db, monitor_directory=self.base / 'monitor', game_sync=False
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'

        def get(path):
            with urlopen(
                Request(base + path, headers={'X-Dance-Token': server.session_token})
            ) as response:
                return response.read()

        try:
            for page in ['/', '/history']:
                markup = get(page).decode('utf8')
                self.assertIn('/lamps.js', markup)
                self.assertIn('/lamps.css', markup)
            css = get('/lamps.css').decode('utf8')
            js = get('/lamps.js').decode('utf8')
            self.assertIn('prefers-reduced-motion:reduce', css)
            self.assertIn('data-reduced-motion', css)
            self.assertIn('idempotent||seen.has(key)', js)
            self.assertNotIn('http', css)
            root_id = self.song_a['root_id']
            song_id = self.song_a['song_id']
            listing = json.loads(get(f'/api/songs?root_id={root_id}'))
            detail = json.loads(get(f'/api/songs/{song_id}?root_id={root_id}'))
            self.assertEqual(
                next(s for s in listing['songs'] if s['song_id'] == song_id)['progress'],
                detail['progress'],
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)


if __name__ == '__main__':
    unittest.main()
