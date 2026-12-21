"""compact_database and restore_backup on disposable databases only."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest

from dance_results.database import LibraryDatabase
from dance_results.scanner import scan_library
from dance_results.sqlite_safety import (
    COMPACT_REPORT_BYTES,
    _compact_columns,
    audit,
    compact_database,
    open_readonly_connection,
    restore_backup,
)


def snapshot(path, columns=None):
    with closing(open_readonly_connection(path)) as db:
        return audit(db, columns(db) if columns else None)


class CompactAndRestoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / 'SONG'
        self.add_song('Song A')
        self.path = self.base / 'data' / 'library.sqlite3'
        self.backups = self.path.parent / 'backups'
        self.sync()

    def add_song(self, name):
        folder = self.root / 'Pack' / name
        folder.mkdir(parents=True)
        (folder / 'song.sm').write_text(f'#TITLE:{name};', encoding='utf-8')

    def sync(self):
        with LibraryDatabase(self.path, [self.root]) as library:
            library.sync(scan_library(self.root))

    def bloat(self):
        """Simulate scan reports written before the compact summary existed."""
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                'UPDATE scan_runs SET report_json=? WHERE scan_id=(SELECT MIN(scan_id) FROM scan_runs)',
                ('{"songs":"' + 'x' * 200_000 + '"}',),
            )
            db.commit()

    def backup_files(self):
        return sorted(self.backups.glob('*.sqlite3')) if self.backups.exists() else []

    def test_compact_drops_bloat_keeps_rows_and_second_run_is_noop(self):
        self.sync()
        self.bloat()
        before = snapshot(self.path, _compact_columns)
        size_before = self.path.stat().st_size

        backup = compact_database(self.path)

        self.assertEqual([Path(backup)], self.backup_files())
        self.assertIn('.pre-compact.', backup)
        self.assertEqual(snapshot(self.path, _compact_columns), before)
        self.assertEqual(before['scan_runs']['count'], 2)
        with closing(sqlite3.connect(self.path)) as db:
            sizes = [row[0] for row in db.execute('SELECT length(report_json) FROM scan_runs ORDER BY scan_id')]
            self.assertEqual(db.execute('PRAGMA freelist_count').fetchone()[0], 0)
        self.assertEqual(sizes[0], 2)
        self.assertLess(sizes[1], COMPACT_REPORT_BYTES)
        self.assertLess(self.path.stat().st_size, size_before)
        # The backup still holds the bloated report.
        with closing(open_readonly_connection(backup)) as old:
            self.assertGreater(old.execute('SELECT MAX(length(report_json)) FROM scan_runs').fetchone()[0], 200_000)

        self.assertIsNone(compact_database(self.path))
        self.assertEqual([Path(backup)], self.backup_files())

    def test_compact_on_compact_database_creates_no_backup(self):
        self.assertIsNone(compact_database(self.path))
        self.assertEqual([], self.backup_files())

    def test_compact_rejects_missing_database(self):
        with self.assertRaises(ValueError):
            compact_database(self.base / 'missing.sqlite3')

    def test_restore_replaces_target_and_keeps_pre_restore_backup(self):
        saved = self.base / 'saved.sqlite3'
        shutil.copy2(self.path, saved)
        expected = snapshot(saved)
        self.add_song('Song B')
        self.sync()
        changed = snapshot(self.path)
        self.assertNotEqual(changed, expected)

        previous = restore_backup(saved, self.path)

        self.assertEqual(snapshot(self.path), expected)
        self.assertIn('.pre-restore.', previous)
        self.assertEqual(snapshot(previous), changed)
        self.assertFalse(self.path.with_name(self.path.name + '.restoring').exists())
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')

    def test_restore_into_missing_target(self):
        target = self.base / 'fresh' / 'library.sqlite3'
        target.parent.mkdir()
        self.assertIsNone(restore_backup(self.path, target))
        self.assertEqual(snapshot(target), snapshot(self.path))

    def test_restore_does_not_replay_an_orphan_wal(self):
        """A crash can leave library.sqlite3-wal behind with no database beside it."""
        other = self.base / 'other.sqlite3'
        shutil.copy2(self.path, other)
        stale = self.base / 'stale-wal'
        with closing(sqlite3.connect(other)) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA wal_autocheckpoint=0')
            db.execute("UPDATE songs SET saved_title='from stale wal'")
            db.commit()
            shutil.copy2(str(other) + '-wal', stale)
        target = self.base / 'crashed' / 'library.sqlite3'
        target.parent.mkdir()
        shutil.copy2(stale, str(target) + '-wal')
        self.assertGreater(Path(str(target) + '-wal').stat().st_size, 0)

        self.assertIsNone(restore_backup(self.path, target))

        self.assertEqual(snapshot(target), snapshot(self.path))
        with closing(sqlite3.connect(target)) as db:
            titles = {row[0] for row in db.execute('SELECT saved_title FROM songs')}
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')
        self.assertNotIn('from stale wal', titles)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows refuses to delete open -shm files')
    def test_restore_refuses_while_target_is_open(self):
        saved = self.base / 'saved.sqlite3'
        shutil.copy2(self.path, saved)
        self.add_song('Song B')
        self.sync()
        expected = snapshot(self.path)
        with closing(sqlite3.connect(self.path)) as live:
            live.execute('SELECT COUNT(*) FROM songs').fetchone()
            with self.assertRaisesRegex(ValueError, '其他程式'):
                restore_backup(saved, self.path)
        self.assertEqual(snapshot(self.path), expected)
        self.assertFalse(self.path.with_name(self.path.name + '.restoring').exists())

    def test_restore_rejects_bad_candidates_without_touching_target(self):
        expected = snapshot(self.path)
        foreign = self.base / 'foreign.sqlite3'
        with closing(sqlite3.connect(foreign)) as db:
            db.execute('CREATE TABLE t(x)')
            db.commit()
        future = self.base / 'future.sqlite3'
        shutil.copy2(self.path, future)
        with closing(sqlite3.connect(future)) as db:
            db.execute('PRAGMA user_version=99')
        for candidate in (self.base / 'missing.sqlite3', self.path, foreign, future):
            with self.subTest(candidate=candidate.name), self.assertRaises(ValueError):
                restore_backup(candidate, self.path)
        self.assertEqual(snapshot(self.path), expected)
        self.assertEqual([], self.backup_files())


if __name__ == '__main__':
    unittest.main()
