"""Verified SQLite backups and projections used by independent import transactions."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


KEEP_BACKUPS = 10
PRUNABLE_BACKUP_LABELS = frozenset({'pre-game-sync', 'pre-submit'})
BUSY_TIMEOUT_MS = 10000
logger = logging.getLogger(__name__)


def format_wal_open_error(
    path: Path,
    exc: sqlite3.OperationalError,
) -> sqlite3.OperationalError | None:
    message = str(exc)
    if (
        'unable to open database file' in message.lower()
        and '無法開啟資料庫' not in message
        and path.exists()
    ):
        return sqlite3.OperationalError(
            f'無法開啟資料庫（WAL 模式需要資料庫所在資料夾具備建立 -wal/-shm 檔案的權限）：{path} ({message})'
        )
    return None


def open_readonly_connection(
    path: Path | str,
    timeout: float = 10.0,
) -> sqlite3.Connection:
    resolved = Path(path).expanduser().resolve()
    try:
        connection = sqlite3.connect(
            f'{resolved.as_uri()}?mode=ro',
            uri=True,
            timeout=timeout,
        )
    except sqlite3.OperationalError as exc:
        diagnostic = format_wal_open_error(resolved, exc)
        if diagnostic is not None:
            raise diagnostic from exc
        raise
    try:
        busy_ms = max(0, int(round(timeout * 1000)))
        connection.execute(f'PRAGMA busy_timeout={busy_ms}')
        connection.execute('PRAGMA query_only=ON')
        connection.execute('PRAGMA user_version').fetchone()
    except sqlite3.OperationalError as exc:
        connection.close()
        diagnostic = format_wal_open_error(resolved, exc)
        if diagnostic is not None:
            raise diagnostic from exc
        raise
    except BaseException:
        connection.close()
        raise
    return connection


def prune_backups(
    database: Path,
    label: str,
    *,
    newest: str | Path,
    keep: int = KEEP_BACKUPS,
) -> None:
    """Best-effort retention for one label, after the caller's transaction commits.

    Filename order follows verified_backup's UTC stamps. Explicitly reserve a
    slot for the new backup even if the system clock has moved backwards.
    Never traverse a redirected backups directory or delete linked files.
    """
    try:
        if label not in PRUNABLE_BACKUP_LABELS:
            return
        directory = database.parent.resolve() / 'backups'
        if directory.resolve() != directory:
            logger.warning('Refusing to prune redirected backup directory: %s', directory)
            return
        newest = Path(newest).absolute()
        if newest.parent.resolve() != directory:
            return
        pattern = re.compile(
            rf'{re.escape(database.stem)}\.{re.escape(label)}\.'
            r'[0-9]{8}T[0-9]{12}Z\.[0-9a-f]{8}\.sqlite3'
        )
        if not pattern.fullmatch(newest.name):
            return
        backups = []
        for candidate in directory.iterdir():
            if not pattern.fullmatch(candidate.name):
                continue
            try:
                if stat.S_ISREG(candidate.lstat().st_mode) and candidate.resolve() == candidate:
                    backups.append(candidate)
            except (OSError, RuntimeError):
                logger.warning('Could not inspect backup: %s', candidate, exc_info=True)
        newest = directory / newest.name
        if newest not in backups:
            return
        older = sorted(candidate for candidate in backups if candidate != newest)
        retained = max(1, keep) - 1
        obsolete = older[:-retained] if retained else older
        for old in obsolete:
            try:
                old.unlink()
            except Exception:
                logger.warning('Could not delete old backup: %s', old, exc_info=True)
    except Exception:
        logger.warning('Could not prune %s backups for %s', label, database, exc_info=True)


def quoted(value):
    return '"'+value.replace('"','""')+'"'


def projection(db):
    names=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name:[r[1] for r in db.execute('PRAGMA table_info('+quoted(name)+')')] for name in names}


def audit(db, columns=None, limits=None):
    result={}
    for name, fields in (columns or projection(db)).items():
        digest=hashlib.sha256();count=0
        condition=' WHERE rowid<=?' if limits is not None and name in limits else ''
        parameters=(limits[name],) if condition else ()
        for row in db.execute('SELECT '+','.join(map(quoted,fields))+' FROM '+quoted(name)+condition+' ORDER BY 1',parameters):
            values=[{'blob':hashlib.sha256(v).hexdigest(),'size':len(v)} if isinstance(v,bytes) else v for v in row]
            digest.update(json.dumps(values,ensure_ascii=False,separators=(',',':')).encode('utf-8')+b'\n');count+=1
        result[name]={'count':count,'sha256':digest.hexdigest()}
    return result


def row_limits(db):
    result={}
    for name in projection(db):
        try:result[name]=db.execute('SELECT COALESCE(MAX(rowid),0) FROM '+quoted(name)).fetchone()[0]
        except sqlite3.OperationalError:pass  # WITHOUT ROWID tables are audited in full.
    return result


def check_integrity(db):
    if [r[0] for r in db.execute('PRAGMA quick_check')]!=['ok'] or db.execute('PRAGMA foreign_key_check').fetchall():
        raise ValueError('SQLite 完整性或外鍵檢查失敗。')


def verified_backup(db,path,label):
    """Caller must hold BEGIN IMMEDIATE; backup from a separate read-only source."""
    if not db.in_transaction:raise ValueError('備份前必須取得寫入交易鎖。')
    check_integrity(db);before=audit(db)
    directory=path.parent/'backups';directory.mkdir(parents=True,exist_ok=True)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    target=directory/f'{path.stem}.{label}.{stamp}.{uuid4().hex[:8]}.sqlite3'
    created = False
    try:
        with closing(open_readonly_connection(path)) as source:
            target.touch(exist_ok=False)
            created = True
            with closing(sqlite3.connect(target, timeout=10.0)) as backup:
                backup.execute(f'PRAGMA busy_timeout={BUSY_TIMEOUT_MS}')
                source.backup(backup)
                backup.execute('PRAGMA journal_mode=DELETE')
                check_integrity(backup)
                if audit(backup)!=before or backup.execute('PRAGMA user_version').fetchone()[0]!=db.execute('PRAGMA user_version').fetchone()[0]:
                    raise ValueError('SQLite 備份稽核失敗，未繼續寫入。')
    except BaseException:
        if created:
            for suffix in ('', '-journal', '-wal', '-shm'):
                failed = Path(str(target) + suffix)
                try:
                    failed.unlink(missing_ok=True)
                except Exception:
                    logger.warning('Could not delete failed backup: %s', failed, exc_info=True)
        raise
    return str(target)


COMPACT_REPORT_BYTES = 4096


def _connect_writable(path):
    db = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
    db.execute(f'PRAGMA busy_timeout={BUSY_TIMEOUT_MS}')
    db.execute('PRAGMA foreign_keys=ON')
    return db


def _compact_columns(db):
    """Everything compact_database must keep: all rows, all columns but report_json."""
    columns = projection(db)
    columns['scan_runs'] = [name for name in columns['scan_runs'] if name != 'report_json']
    return columns


def compact_database(db_path):
    """Drop legacy full scan reports and VACUUM; a no-op when already compact.

    Returns the pre-compact backup path, or None when nothing needed changing.
    """
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f'找不到資料庫：{path}')
    with closing(_connect_writable(path)) as db:
        check_integrity(db)
        bloated = db.execute(
            'SELECT COUNT(*) FROM scan_runs WHERE length(CAST(report_json AS BLOB))>?',
            (COMPACT_REPORT_BYTES,),
        ).fetchone()[0]
        if not bloated and not db.execute('PRAGMA freelist_count').fetchone()[0]:
            return None
        db.execute('BEGIN IMMEDIATE')
        try:
            backup = verified_backup(db, path, 'pre-compact')
            columns = _compact_columns(db)
            expected = audit(db, columns)
            # Rows stay: play_records and others reference scan_id ON DELETE RESTRICT.
            db.execute(
                "UPDATE scan_runs SET report_json='{}' WHERE length(CAST(report_json AS BLOB))>?",
                (COMPACT_REPORT_BYTES,),
            )
            db.execute('COMMIT')
        except BaseException:
            if db.in_transaction:
                db.execute('ROLLBACK')
            raise
        db.execute('VACUUM')
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        check_integrity(db)
        if audit(db, columns) != expected:
            raise ValueError(f'壓縮後稽核不一致；請用備份還原：{backup}')
    return backup


def _remove_sidecars(path):
    # -shm first: a live connection holds it, so Windows refuses before the -wal is touched.
    for suffix in ('-shm', '-wal', '-journal'):
        Path(str(path) + suffix).unlink(missing_ok=True)


def restore_backup(backup_path, target_db_path):
    """Replace target_db_path with a verified copy of backup_path.

    Returns the pre-restore backup of the old target, or None if there was none.
    """
    from .database import APPLICATION_ID, LibraryDatabase
    from .migrations import SCHEMA_VERSION

    source = Path(backup_path).expanduser().resolve()
    target = Path(target_db_path).expanduser().resolve()
    if not source.is_file():
        raise ValueError(f'找不到備份檔：{source}')
    if source == target:
        raise ValueError('備份檔與目標資料庫是同一個檔案。')
    with closing(open_readonly_connection(source)) as candidate:
        app_id = candidate.execute('PRAGMA application_id').fetchone()[0]
        version = candidate.execute('PRAGMA user_version').fetchone()[0]
        if app_id != APPLICATION_ID or not 1 <= version <= SCHEMA_VERSION:
            raise ValueError('備份檔不是本程式支援的資料庫版本。')
        check_integrity(candidate)
        expected = audit(candidate)

    restoring = target.with_name(target.name + '.restoring')
    restoring.unlink(missing_ok=True)
    _remove_sidecars(restoring)
    previous = None
    if target.exists():
        try:
            with closing(_connect_writable(target)) as db:
                db.execute('BEGIN IMMEDIATE')
                try:
                    previous = verified_backup(db, target, 'pre-restore')
                finally:
                    db.execute('ROLLBACK')
        except (sqlite3.DatabaseError, ValueError):
            # Unreadable or damaged target: keep its raw bytes instead of a verified copy.
            logger.warning('Keeping a raw copy of unreadable database: %s', target, exc_info=True)
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            raw = target.parent / 'backups' / f'{target.stem}.pre-restore-raw.{stamp}.{uuid4().hex[:8]}.sqlite3'
            raw.parent.mkdir(parents=True, exist_ok=True)
            for suffix in ('', '-wal'):
                if Path(str(target) + suffix).exists():
                    shutil.copy2(str(target) + suffix, str(raw) + suffix)
            previous = str(raw)
    try:
        with closing(open_readonly_connection(source)) as candidate, closing(sqlite3.connect(restoring)) as copy:
            candidate.backup(copy)
            copy.execute('PRAGMA journal_mode=DELETE')
            check_integrity(copy)
            if audit(copy) != expected:
                raise ValueError('還原副本稽核失敗，目標資料庫未變更。')
        try:
            _remove_sidecars(target)
        except PermissionError as exc:
            raise ValueError('資料庫正被其他程式使用（例如歌曲庫視窗），請先關閉後再還原。') from exc
        os.replace(restoring, target)
    except BaseException:
        restoring.unlink(missing_ok=True)
        _remove_sidecars(restoring)
        raise
    LibraryDatabase(target).connection.close()
    return previous
