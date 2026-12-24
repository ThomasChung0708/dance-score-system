"""Local HTML/JS GUI, served by Python's standard library on loopback only."""
from __future__ import annotations

import argparse
from contextlib import closing
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import secrets
import sqlite3
from urllib.parse import parse_qs, urlsplit
import webbrowser

from .app_paths import default_database
from .database import LibraryDatabase
from .game_folder import GameFolderError
from .game_sync import GameSync, pick_folder
from .library_service import LibraryError, LibraryService
from .record_events import RecordEventFeed, RecordStorageStatus
from .submissions import SubmissionService

ASSETS = Path(__file__).with_name('gui_assets')
DEFAULT_DATABASE = default_database()

PAGES = {
    '/': 'index.html',
    '/history': 'history.html',
    '/plays': 'plays.html',
    '/stats': 'stats.html',
    '/maintenance': 'maintenance.html',
}

STATIC_ASSETS = {
    '/common.js': ('common.js', 'text/javascript; charset=utf-8'),
    '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
    '/history.js': ('history.js', 'text/javascript; charset=utf-8'),
    '/history.css': ('history.css', 'text/css; charset=utf-8'),
    '/style.css': ('style.css', 'text/css; charset=utf-8'),
    '/lamps.js': ('lamps.js', 'text/javascript; charset=utf-8'),
    '/lamps.css': ('lamps.css', 'text/css; charset=utf-8'),
    '/game-sync.js': ('game-sync.js', 'text/javascript; charset=utf-8'),
    '/plays.js': ('plays.js', 'text/javascript; charset=utf-8'),
    '/stats.js': ('stats.js', 'text/javascript; charset=utf-8'),
    '/rival.js': ('rival.js', 'text/javascript; charset=utf-8'),
    '/stats.css': ('stats.css', 'text/css; charset=utf-8'),
    '/maintenance.js': ('maintenance.js', 'text/javascript; charset=utf-8'),
}


def create_server(database, port=0, monitor_directory=None, *, game_sync=True):
    path = Path(database).expanduser().resolve()
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        with LibraryDatabase(path, []):
            pass
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        columns = [r[1] for r in db.execute('PRAGMA table_info(library_roots)')]
        condition = " WHERE root_kind='filesystem'" if 'root_kind' in columns else ''
        roots = [Path(r[0]) for r in db.execute('SELECT path FROM library_roots' + condition)]
    with LibraryDatabase(path, roots) as db:
        migrations = db.migration_results
    service = LibraryService(path)
    event_feed = RecordEventFeed()
    submissions = SubmissionService(service, monitor_directory)
    storage = RecordStorageStatus(path, service, submissions, event_feed)
    game = GameSync(
        path,
        path.parent,
        write_lock=service._write_lock,
        event_feed=event_feed,
    )
    if game_sync:
        game.start()
    token = secrets.token_hex(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send_security_headers(self):
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header(
                'Content-Security-Policy',
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; img-src 'self' data: blob:; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            )

        def _response(
            self,
            status,
            data,
            content_type='application/json; charset=utf-8',
            extra_headers=None,
        ):
            if status >= 400 and self.command == 'POST' and not getattr(self, '_body_consumed', False):
                # Closing a Windows TCP socket with an unread small POST body
                # can reset it before the browser receives the 403. Discard a
                # bounded body without parsing or authorizing its contents.
                try:
                    remaining = int(self.headers.get('Content-Length', '0'))
                    if 0 < remaining <= 32768:
                        self.connection.settimeout(.25)
                        self.rfile.read(remaining)
                        self._body_consumed = True
                except (ValueError, OSError):
                    pass
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self._send_security_headers()
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            try:
                self.end_headers()
                self.wfile.write(data)
            except ConnectionError:
                # Navigation and AbortController can close a GET while its
                # response is being sent. The client is gone; do not attempt a
                # second 500 response or log this as an application failure.
                self.close_connection = True

        def _stream_file(self, file_path, content_type, filename):
            size = file_path.stat().st_size
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(size))
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
            self._send_security_headers()
            try:
                self.end_headers()
                with open(file_path, 'rb') as handle:
                    while True:
                        chunk = handle.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except ConnectionError:
                self.close_connection = True

        def _check(self, api=False):
            expected = f'127.0.0.1:{self.server.server_port}'
            if self.headers.get('Host') != expected:
                raise LibraryError('此服務僅接受本機網址。', 403)
            origin = self.headers.get('Origin')
            if origin is not None and origin != 'http://' + expected:
                raise LibraryError('不接受其他網頁的資料請求。', 403)
            if api and not secrets.compare_digest(self.headers.get('X-Dance-Token', ''), token):
                raise LibraryError('工作階段已失效，請重新開啟介面。', 403)

        def do_GET(self):
            try:
                parsed = urlsplit(self.path)
                self._check(parsed.path.startswith('/api/'))
                if parsed.path in PAGES:
                    source = (ASSETS / PAGES[parsed.path]).read_text(encoding='utf-8')
                    source = source.replace('SESSION_TOKEN', html.escape(token, quote=True))
                    return self._response(200, source.encode('utf-8'), 'text/html; charset=utf-8')
                if parsed.path in STATIC_ASSETS:
                    file, mime = STATIC_ASSETS[parsed.path]
                    return self._response(200, (ASSETS / file).read_bytes(), mime)
                args = parse_qs(parsed.query, keep_blank_values=True)

                def number(name, default=None):
                    value = args.get(name, [default])[0]
                    if value is None:
                        return None
                    try:
                        return int(value)
                    except (ValueError, TypeError):
                        raise LibraryError(name + ' 必須是整數。')

                if parsed.path == '/api/bootstrap':
                    result = service.bootstrap()
                elif parsed.path == '/api/game':
                    result = game.status()
                elif parsed.path == '/api/history':
                    result = submissions.history(
                        song_id=number('song_id'),
                        difficulty=args.get('difficulty', [None])[0],
                        player_name=args.get('player_name', [None])[0],
                        offset=number('offset', 0),
                        limit=number('limit', 60),
                        lamp=args.get('lamp', [''])[0],
                        title=args.get('title', [None])[0],
                        artist=args.get('artist', [None])[0],
                        hide_no_update=args.get('all', [''])[0] != '1',
                    )
                elif parsed.path == '/api/plays/top':
                    result = submissions.top_plays(number('limit', 30))
                elif parsed.path == '/api/stats':
                    from .stats_service import personal_stats
                    result = personal_stats(service)
                elif parsed.path == '/api/rival/catalog':
                    from .rival_service import rival_catalog
                    result = rival_catalog(service)
                elif parsed.path == '/api/export/scores.csv':
                    from .export_service import scores_csv
                    return self._response(
                        200,
                        scores_csv(service),
                        'text/csv; charset=utf-8',
                        {'Content-Disposition': 'attachment; filename="dance-scores.csv"'},
                    )
                elif parsed.path == '/api/export/scores.json':
                    from .export_service import scores_json
                    return self._response(
                        200,
                        scores_json(service),
                        'application/json; charset=utf-8',
                        {'Content-Disposition': 'attachment; filename="dance-scores.json"'},
                    )
                elif parsed.path == '/api/export/backup.sqlite3':
                    from .export_service import verified_backup_file
                    with verified_backup_file(service) as backup_path:
                        return self._stream_file(
                            backup_path,
                            'application/vnd.sqlite3',
                            'dance-library-backup.sqlite3',
                        )
                elif parsed.path == '/api/history/song-search':
                    result = submissions.song_search(
                        args.get('q', [''])[0],
                        limit=number('limit', 20),
                        song_id=number('song_id'),
                    )
                elif parsed.path == '/api/progress-history':
                    result = submissions.progress_history(
                        song_id=number('song_id'),
                        difficulty=args.get('difficulty', [None])[0],
                        offset=number('offset', 0),
                        limit=number('limit', 20),
                        order=args.get('order', ['desc'])[0],
                    )
                elif parsed.path == '/api/history/detail':
                    result = submissions.detail(number('record_id'))
                elif parsed.path == '/api/history/image':
                    return self._response(200, submissions.image(number('record_id')), 'image/png')
                elif parsed.path == '/api/packs':
                    result = service.packs(number('root_id'))
                elif parsed.path == '/api/songs':
                    result = service.songs(
                        number('root_id'),
                        query=args.get('q', [''])[0],
                        pack_id=number('pack_id'),
                        category=args.get('category', ['all'])[0],
                        order=args.get('order', ['asc'])[0],
                        offset=number('offset', 0),
                        limit=number('limit', 60),
                        lamp=args.get('lamp', [''])[0],
                        lv_min=number('lv_min'),
                        lv_max=number('lv_max'),
                    )
                elif parsed.path.startswith('/api/songs/'):
                    try:
                        song_id = int(parsed.path.removeprefix('/api/songs/'))
                    except ValueError:
                        raise LibraryError('Song ID 不正確。')
                    result = service.detail(number('root_id'), song_id)
                elif parsed.path == '/api/scan':
                    result = service.scan_status()
                elif parsed.path == '/api/recent-updates':
                    from .recent_updates import recent_updates
                    with service.open() as lib:
                        result = recent_updates(lib.connection)
                elif parsed.path == '/api/reviews/storage':
                    result = storage.status()
                elif parsed.path == '/api/maintenance':
                    from .maintenance import storage_status
                    result = storage_status(path)
                else:
                    raise LibraryError('找不到此頁面。', 404)
                self._response(200, result)
            except LibraryError as error:
                self._response(error.status, {'error': str(error)})
            except Exception:
                logging.exception('GUI request failed')
                self._response(500, {'error': '讀取失敗，請重新載入；詳細原因已顯示在啟動視窗。'})

        def do_POST(self):
            try:
                self._check(True)
                route = urlsplit(self.path).path
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                    raise LibraryError('只接受 JSON 資料。')
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                except ValueError:
                    raise LibraryError('資料長度不正確。')
                if not 0 < length <= 32768:
                    raise LibraryError('資料長度不正確。')
                self.connection.settimeout(15)
                try:
                    payload = self.rfile.read(length)
                    self._body_consumed = True
                    body = json.loads(payload)
                except (ValueError, UnicodeError):
                    raise LibraryError('JSON 資料不正確。')
                if not isinstance(body, dict):
                    raise LibraryError('資料格式不正確。')
                if route == '/api/game/settings':
                    try:
                        result = game.save_and_sync(body.get('game_dir'), body.get('character'))
                    except GameFolderError as error:
                        raise LibraryError(str(error))
                elif route == '/api/game/sync':
                    result = game.sync_now()
                elif route == '/api/game/retry-rejected':
                    try:
                        counts = game.retry_rejected()
                    except GameFolderError as error:
                        raise LibraryError(str(error))
                    result = {**counts, 'status': game.status()}
                elif route == '/api/game/rescan':
                    result = game.rescan()
                elif route == '/api/game/report':
                    result = {'text': game.report()}
                elif route == '/api/game/pick-folder':
                    try:
                        result = {'game_dir': pick_folder(game.game_dir())}
                    except GameFolderError as error:
                        raise LibraryError(str(error))
                elif route == '/api/difficulty':
                    result = service.save_difficulty(body)
                elif route == '/api/scan':
                    result = service.start_scan(body.get('root_id'))
                elif route == '/api/maintenance/compact':
                    from .maintenance import compact
                    result = compact(service)
                elif route == '/api/maintenance/check-update':
                    from .maintenance import check_update
                    result = check_update()
                elif route == '/api/maintenance/apply-update':
                    from .maintenance import apply_update
                    result = apply_update(self.server)
                else:
                    raise LibraryError('找不到此功能。', 404)
                self._response(200, result)
            except LibraryError as error:
                self._response(error.status, {'error': str(error)})
            except Exception:
                logging.exception('GUI write failed')
                self._response(
                    500,
                    {'error': '操作失敗，沒有回報儲存成功；請重新載入檢查，詳細原因見啟動視窗。'},
                )

    class Server(ThreadingHTTPServer):
        def server_close(self):
            game.close()
            super().server_close()

    server = Server(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    server.service = service
    server.submissions = submissions
    server.storage = storage
    server.event_feed = event_feed
    server.session_token = token
    server.migrations = migrations
    server.game = game
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description='熱舞 Online 歌曲資料庫 GUI（僅在本機運作）')
    parser.add_argument('--database', type=Path, default=DEFAULT_DATABASE)
    parser.add_argument('--port', type=int, default=0, help='本機連接埠；預設自動選擇')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--monitor-directory', type=Path, help='舊版結算截圖目錄；預設 data/monitor')
    args = parser.parse_args(argv)
    from .maintenance import cleanup_update_leftovers
    cleanup_update_leftovers()
    print('正在開啟歌曲資料庫，請稍候...', flush=True)
    try:
        server = create_server(args.database, args.port, args.monitor_directory)
    except (OSError, ValueError, sqlite3.Error) as error:
        print('無法啟動歌曲庫介面：' + str(error), flush=True)
        return 2
    url = f'http://127.0.0.1:{server.server_port}/'
    for migration in server.migrations:
        if migration['backup_path']:
            print('資料庫已安全遷移，備份：' + migration['backup_path'], flush=True)
    print('歌曲資料庫 GUI：' + url + '\n保持此視窗開啟；按 Ctrl+C 關閉本機服務。', flush=True)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except OSError:
            print('請手動開啟上方網址。', flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
