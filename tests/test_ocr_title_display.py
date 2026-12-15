"""OCR monitor and /reviews title fallback tests (split from test_title_display for R2)."""
from contextlib import closing
import copy
import sqlite3
import unittest

import test_ocr_submission_flow as submissions_fixture
import test_result_review as fixture
import test_reviews_dom as dom_fixture
from dance_results.database import LibraryDatabase
from dance_results.monitor import Monitor
from dance_results.monitor_tracking import Tracker, atomic_json
from dance_results.ocr_matching import ReadOnlyCatalog
from dance_results.scanner import scan_library


class OcrTitleDisplayTests(unittest.TestCase):
    tearDown = fixture.ReviewPersistenceTests.tearDown
    body = fixture.ReviewPersistenceTests.body
    store = submissions_fixture.SubmissionTests.store
    approved = submissions_fixture.SubmissionTests.approved
    commit = submissions_fixture.SubmissionTests.commit
    clone_session = submissions_fixture.SubmissionTests.clone_session
    run_browser = dom_fixture.ReviewDOMTests.run_browser

    def setUp(self):
        fixture.ReviewPersistenceTests.setUp(self)
        folder = self.base / 'SONG' / 'Pack A' / 'Folder A'
        (folder / 'song.sm').write_text(
            '#TITLE:Watch Out Pt.2;#SUBTITLE:beatmania IIDX 18 Resort Anthem;',
            encoding='utf8',
        )
        (folder / 'song.dwi').write_text('#TITLE:32.watch out pt.2;', encoding='utf8')
        self.scan = scan_library(self.base / 'SONG')
        with LibraryDatabase(self.db) as lib:
            lib.sync(self.scan)
            lib.connection.execute(
                'UPDATE songs SET saved_title=NULL,latest_title=NULL WHERE song_id=1'
            )
            lib.connection.commit()
        self.session['selection']['fields']['title']['value'] = 'Watch Out Pt.2'
        self.ocr['fields']['title']['value'] = 'Watch Out Pt.2'
        self.reingest()

    def reingest(self):
        folder = self.output / 'sessions' / self.sid
        atomic_json(folder / 'session.json', self.session)
        (folder / 'result-review.json').unlink(missing_ok=True)
        self.row = self.service.ingest(self.session, self.ocr)

    def test_monitor_public_fallback_does_not_modify_tracker_or_matching(self):
        monitor = Monitor(self.db, self.output)
        monitor.tracker = Tracker(self.output)
        monitor.tracker.session = copy.deepcopy(self.session)
        monitor.tracker.session['selection']['fields']['title']['value'] = None
        before = monitor.tracker.snapshot()
        status = monitor.status()
        self.assertEqual(status['tracking']['session']['display_song_title'], 'Watch Out Pt.2')
        self.assertEqual(monitor.tracker.snapshot(), before)
        catalog = ReadOnlyCatalog(self.db)
        try:
            self.assertIsNone(catalog.songs[1]['latest_title'])
            self.assertNotIn('Watch Out Pt.2 beatmania IIDX 18 Resort Anthem', catalog.index)
        finally:
            catalog.close()

    def test_bound_pending_list_can_fall_back_but_unbound_review_stays_unbound(self):
        self.session['selection']['fields']['title']['value'] = None
        self.ocr['fields']['title']['value'] = None
        self.reingest()
        self.assertEqual(self.service.list()['results'][0]['title'], 'Watch Out Pt.2')
        self.session['song_id'] = None
        self.reingest()
        self.assertIsNone(self.service.list()['results'][0]['title'])
        self.assertIsNone(self.service.detail(self.sid)['preview']['selected_song'])

    def configure_server(self, server):
        server.monitor.tracker = Tracker(self.output)
        server.monitor.tracker.state = 'PLAYING'
        session = copy.deepcopy(self.session)
        session['song_id'] = 1
        session['selection']['fields']['title']['value'] = None
        server.monitor.tracker.session = session

    def test_rendered_bound_pending_uses_derived_catalog_title(self):
        self.run_browser('title-bound')

    def test_rendered_history_home_recent_monitor_and_unbound_pending(self):
        self.commit(self.approved())
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('UPDATE play_sessions SET display_song_title=NULL')
            db.commit()
        self.clone_session()
        self.session['song_id'] = None
        self.session['selection']['fields']['title']['value'] = None
        self.ocr['fields']['title']['value'] = None
        self.reingest()
        self.run_browser('title-fallback')


if __name__ == '__main__':
    unittest.main()
