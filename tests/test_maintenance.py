"""Maintenance page: sizes, one-click compact, manual update check and Windows self-update."""
from contextlib import closing
from email.message import Message
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, Request, build_opener, urlopen
from urllib.response import addinfourl

from dance_results import __version__, maintenance
from dance_results.database import LibraryDatabase
from dance_results.gui import create_server
from dance_results.library_service import LibraryError
from dance_results.scanner import scan_library
from tests._dom_runtime import require_dom_runtime


class FakeResponse:
    def __init__(self, body: bytes, *, url: str = '', headers: dict[str, str] | None = None):
        self._stream = io.BytesIO(body)
        self._url = url
        self.headers = Message()
        for key, value in (headers or {}).items():
            self.headers[key] = value

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._stream.close()


def fake_opener(payload):
    def opener(request, timeout):
        opener.request = request
        if isinstance(payload, Exception):
            raise payload
        return io.BytesIO(json.dumps(payload).encode('utf-8'))
    return opener


def release_payload(
    tag: str = 'v9.0.0',
    *,
    exe_url: str = 'https://github.com/ThomasChung0708/dance-score-system/releases/download/v9.0.0/DanceScore.exe',
    sha_url: str = 'https://github.com/ThomasChung0708/dance-score-system/releases/download/v9.0.0/DanceScore.exe.sha256',
    include_sha: bool = True,
) -> dict:
    assets = [{'name': 'DanceScore.exe', 'browser_download_url': exe_url}]
    if include_sha:
        assets.append({'name': 'DanceScore.exe.sha256', 'browser_download_url': sha_url})
    return {'tag_name': tag, 'assets': assets}


def routed_opener(routes: dict[str, FakeResponse | Exception]):
    def opener(request, timeout):
        url = request.full_url
        if url not in routes:
            raise AssertionError(f'Unexpected URL requested: {url}')
        target = routes[url]
        if isinstance(target, Exception):
            raise target
        return target
    return opener


class CheckUpdateTests(unittest.TestCase):
    def test_reports_newer_same_and_older_versions(self):
        for tag, newer in (('v1.3.0', True), ('v1.2.10', True), ('v1.2.0', False), ('1.1.9', False)):
            with self.subTest(tag=tag):
                opener = fake_opener({'tag_name': tag})
                result = maintenance.check_update('1.2.0', opener=opener)
                self.assertEqual(result['newer'], newer)
                self.assertEqual(result['latest'], tag.lstrip('v'))
                self.assertEqual(result['releases_url'], maintenance.RELEASES_URL)
                self.assertEqual(result['can_auto_update'], False)
                self.assertEqual(opener.request.full_url, maintenance.LATEST_RELEASE_API)

    def test_network_and_bad_payload_errors_are_plain_messages(self):
        for payload in (URLError('offline'), {'message': 'Not Found'}, {'tag_name': 'nightly<script>'}):
            with self.subTest(payload=payload), self.assertRaises(LibraryError) as caught:
                maintenance.check_update('1.2.0', opener=fake_opener(payload))
            self.assertEqual(caught.exception.status, 502)

    def test_can_auto_update_requires_frozen_win32_newer_and_both_trusted_assets(self):
        full = release_payload('v2.0.0')
        with patch.object(maintenance, 'can_self_update', return_value=False):
            self.assertFalse(maintenance.check_update('1.3.0', opener=fake_opener(full))['can_auto_update'])
        with patch.object(maintenance, 'can_self_update', return_value=True):
            self.assertTrue(maintenance.check_update('1.3.0', opener=fake_opener(full))['can_auto_update'])
            self.assertFalse(maintenance.check_update('2.0.0', opener=fake_opener(full))['can_auto_update'])
            missing_sha = release_payload('v2.0.0', include_sha=False)
            self.assertFalse(maintenance.check_update('1.3.0', opener=fake_opener(missing_sha))['can_auto_update'])
            bad_host = release_payload('v2.0.0', exe_url='https://evil.example/DanceScore.exe')
            self.assertFalse(maintenance.check_update('1.3.0', opener=fake_opener(bad_host))['can_auto_update'])

    def test_can_self_update_and_leftover_cleanup(self):
        self.assertFalse(maintenance.can_self_update())
        with patch.object(maintenance, 'frozen', return_value=True), patch.object(sys, 'platform', 'linux'):
            self.assertFalse(maintenance.can_self_update())
        with patch.object(maintenance, 'frozen', return_value=True), patch.object(sys, 'platform', 'win32'):
            self.assertTrue(maintenance.can_self_update())

        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / 'DanceScore.exe'
            old = Path(tmp) / 'DanceScore.exe.old'
            download = Path(tmp) / 'DanceScore.exe.download'
            new = Path(tmp) / 'DanceScore.exe.new'
            for item in (exe, old, download, new):
                item.write_bytes(b'MZpayload')
            with patch.object(maintenance, 'can_self_update', return_value=True), \
                    patch.object(maintenance, '_current_exe', return_value=exe):
                with maintenance._update_lock:
                    maintenance.cleanup_update_leftovers()
                self.assertTrue(download.is_file())
                maintenance.cleanup_update_leftovers()
            self.assertTrue(exe.is_file())
            self.assertTrue(new.is_file())
            self.assertFalse(old.exists())
            self.assertFalse(download.exists())

    def test_trusted_redirect_handler_blocks_untrusted_hops_and_allows_githubusercontent(self):
        class StubHttpsHandler(HTTPSHandler):
            def __init__(self, redirect_target: str):
                super().__init__()
                self.redirect_target = redirect_target

            def https_open(self, req):
                if req.full_url == 'https://github.com/ThomasChung0708/dance-score-system/releases/download/v9.0.0/DanceScore.exe':
                    headers = Message()
                    headers['Location'] = self.redirect_target
                    return self.parent.error(
                        'https',
                        req,
                        io.BytesIO(b''),
                        302,
                        'Found',
                        headers,
                    )
                headers = Message()
                headers['Content-Length'] = '4'
                resp = addinfourl(io.BytesIO(b'MZok'), headers, req.full_url, 200)
                resp.msg = 'OK'
                return resp

        start = Request('https://github.com/ThomasChung0708/dance-score-system/releases/download/v9.0.0/DanceScore.exe')
        for bad_target in (
            'https://evil.example/DanceScore.exe',
            'http://objects.githubusercontent.com/DanceScore.exe',
            'https://github.com.evil.example/DanceScore.exe',
            'https://user:pass@github.com/DanceScore.exe',
        ):
            with self.subTest(bad_target=bad_target):
                opener = build_opener(maintenance._TrustedRedirectHandler(), StubHttpsHandler(bad_target))
                with self.assertRaises(LibraryError) as caught:
                    opener.open(start, timeout=5)
                self.assertEqual(caught.exception.status, 502)

        good_target = 'https://objects.githubusercontent.com/github-production-release-asset/DanceScore.exe'
        opener = build_opener(maintenance._TrustedRedirectHandler(), StubHttpsHandler(good_target))
        with opener.open(start, timeout=5) as response:
            self.assertEqual(response.read(), b'MZok')
            self.assertEqual(response.geturl(), good_target)

    def test_api_rate_limit_falls_back_to_releases_latest_redirect(self):
        for status_code in (403, 429):
            with self.subTest(status_code=status_code):
                exe_url = 'https://github.com/ThomasChung0708/dance-score-system/releases/download/v9.0.0/DanceScore.exe'
                sha_url = 'https://github.com/ThomasChung0708/dance-score-system/releases/download/v9.0.0/DanceScore.exe.sha256'
                redirect_headers = Message()
                redirect_headers['Location'] = (
                    'https://github.com/ThomasChung0708/dance-score-system/releases/tag/v9.0.0'
                )
                opener = routed_opener({
                    maintenance.LATEST_RELEASE_API: HTTPError(
                        maintenance.LATEST_RELEASE_API, status_code, 'Rate Limited', Message(), None,
                    ),
                    maintenance.RELEASES_URL: HTTPError(
                        maintenance.RELEASES_URL, 302, 'Found', redirect_headers, None,
                    ),
                    sha_url: FakeResponse(
                        b'',
                        url='https://release-assets.githubusercontent.com/DanceScore.exe.sha256',
                    ),
                    exe_url: FakeResponse(
                        b'',
                        url='https://release-assets.githubusercontent.com/DanceScore.exe',
                    ),
                })
                with patch.object(maintenance, 'can_self_update', return_value=True):
                    result = maintenance.check_update('1.4.0', opener=opener)
                self.assertEqual(result['latest'], '9.0.0')
                self.assertTrue(result['newer'])
                self.assertTrue(result['can_auto_update'])

    def test_releases_latest_redirect_rejects_untrusted_host_and_bad_tag(self):
        for bad_location in (
            'https://evil.example/ThomasChung0708/dance-score-system/releases/tag/v9.0.0',
            'http://github.com/ThomasChung0708/dance-score-system/releases/tag/v9.0.0',
            'https://github.com.evil.example/ThomasChung0708/dance-score-system/releases/tag/v9.0.0',
            'https://user:pass@github.com/ThomasChung0708/dance-score-system/releases/tag/v9.0.0',
            'https://github.com:8443/ThomasChung0708/dance-score-system/releases/tag/v9.0.0',
        ):
            with self.subTest(bad_location=bad_location):
                headers = Message()
                headers['Location'] = bad_location
                opener = routed_opener({
                    maintenance.LATEST_RELEASE_API: HTTPError(
                        maintenance.LATEST_RELEASE_API, 403, 'Forbidden', Message(), None,
                    ),
                    maintenance.RELEASES_URL: HTTPError(
                        maintenance.RELEASES_URL, 302, 'Found', headers, None,
                    ),
                })
                with self.assertRaises(LibraryError) as caught:
                    maintenance.check_update('1.4.0', opener=opener)
                self.assertEqual(caught.exception.status, 502)
                self.assertIn('不受信任', str(caught.exception))

        # Missing assets (404 on HEAD probe) disables auto-update cleanly without failing check_update
        exe_url = 'https://github.com/ThomasChung0708/dance-score-system/releases/download/v9.0.0/DanceScore.exe'
        sha_url = 'https://github.com/ThomasChung0708/dance-score-system/releases/download/v9.0.0/DanceScore.exe.sha256'
        headers = Message()
        headers['Location'] = 'https://github.com/ThomasChung0708/dance-score-system/releases/tag/v9.0.0'
        opener = routed_opener({
            maintenance.LATEST_RELEASE_API: HTTPError(
                maintenance.LATEST_RELEASE_API, 403, 'Forbidden', Message(), None,
            ),
            maintenance.RELEASES_URL: HTTPError(
                maintenance.RELEASES_URL, 302, 'Found', headers, None,
            ),
            sha_url: HTTPError(sha_url, 404, 'Not Found', Message(), None),
            exe_url: FakeResponse(b'', url='https://release-assets.githubusercontent.com/DanceScore.exe'),
        })
        with patch.object(maintenance, 'can_self_update', return_value=True):
            result = maintenance.check_update('1.4.0', opener=opener)
        self.assertEqual(result['latest'], '9.0.0')
        self.assertTrue(result['newer'])
        self.assertFalse(result['can_auto_update'])

    def test_ssl_error_falls_back_to_schannel_transport_for_check_update(self):
        ssl_err = URLError(ssl.SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED]'))
        calls: list[tuple[str, str, str]] = []

        def fake_schannel(url, *, method, mode, timeout, max_bytes, follow_redirects, accept=None, out_path=None):
            calls.append((url, method, mode))
            if url == maintenance.LATEST_RELEASE_API:
                raise maintenance._SchannelFetchError('http', status=403, detail='Rate limit')
            if url == maintenance.RELEASES_URL:
                return {
                    'status': 302,
                    'final_url': maintenance.RELEASES_URL,
                    'location': 'https://github.com/ThomasChung0708/dance-score-system/releases/tag/v9.0.0',
                    'content_length': 0,
                    'bytes_written': 0,
                    'body': b'',
                }
            return {
                'status': 200,
                'final_url': 'https://release-assets.githubusercontent.com/' + url.rsplit('/', 1)[-1],
                'location': None,
                'content_length': 100,
                'bytes_written': 0,
                'body': b'',
            }

        with patch.object(maintenance, 'can_self_update', return_value=True):
            result = maintenance.check_update(
                '1.4.0',
                opener=fake_opener(ssl_err),
                schannel_fetch=fake_schannel,
            )
        self.assertEqual(result['latest'], '9.0.0')
        self.assertTrue(result['newer'])
        self.assertTrue(result['can_auto_update'])
        self.assertEqual(calls[0], (maintenance.LATEST_RELEASE_API, 'GET', 'api'))
        self.assertEqual(calls[1], (maintenance.RELEASES_URL, 'HEAD', 'web'))

    def test_distinct_plain_chinese_diagnostics_when_all_transports_fail(self):
        cases = [
            (
                URLError(ssl.SSLCertVerificationError(1, 'certificate verify failed')),
                '安全憑證驗證失敗',
            ),
            (
                HTTPError(maintenance.LATEST_RELEASE_API, 403, 'Forbidden', Message(), None),
                'GitHub 查詢次數暫時滿了',
            ),
            (
                URLError(ConnectionResetError(10054, 'Connection reset by peer')),
                '防毒軟體或 Windows 防火牆',
            ),
            (
                URLError(TimeoutError('timed out')),
                '逾時',
            ),
            (
                URLError(socket.gaierror(11001, 'getaddrinfo failed')),
                '找不到 GitHub 網址',
            ),
            (
                HTTPError(maintenance.LATEST_RELEASE_API, 503, 'Service Unavailable', Message(), None),
                'GitHub 網站暫時忙碌',
            ),
        ]
        for error, expected_fragment in cases:
            with self.subTest(expected_fragment=expected_fragment):
                with self.assertRaises(LibraryError) as caught:
                    maintenance.check_update('1.4.0', opener=fake_opener(error))
                self.assertEqual(caught.exception.status, 502)
                self.assertIn(expected_fragment, str(caught.exception))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell Schannel allowlist test')
    def test_real_powershell_schannel_helper_rejects_untrusted_urls_offline(self):
        import base64

        encoded = base64.b64encode(
            maintenance.SCHANNEL_FETCH_SCRIPT.encode('utf-16-le')
        ).decode('ascii')
        for bad_url, mode in (
            ('http://github.com/ThomasChung0708/dance-score-system/releases/latest', 'web'),
            ('https://evil.example/DanceScore.exe', 'download'),
            ('https://github.com.evil.example/DanceScore.exe', 'download'),
            ('https://user:pass@github.com/DanceScore.exe', 'download'),
            ('https://github.com:8443/DanceScore.exe', 'download'),
            ('https://127.0.0.1/DanceScore.exe', 'download'),
            ('https://github.com/repos/a/b', 'api'),
        ):
            with self.subTest(bad_url=bad_url, mode=mode):
                # 1. Python pre-check rejects before spawning PowerShell
                with self.assertRaises(LibraryError) as caught:
                    maintenance._win_schannel_fetch(bad_url, method='HEAD', mode=mode, timeout=5)
                self.assertEqual(caught.exception.status, 502)
                self.assertIn('不受信任', str(caught.exception))

                # 2. PowerShell SCHANNEL_FETCH_SCRIPT itself also rejects before connecting
                env = maintenance._clean_updater_env()
                env.update({
                    'DANCE_HTTP_URL': bad_url,
                    'DANCE_HTTP_METHOD': 'HEAD',
                    'DANCE_HTTP_HOST_MODE': mode,
                    'DANCE_HTTP_TIMEOUT_MS': '5000',
                    'DANCE_HTTP_MAX_BYTES': '0',
                    'DANCE_HTTP_FOLLOW_REDIRECTS': '0',
                    'DANCE_HTTP_OUT_FILE': '',
                })
                proc = subprocess.run(
                    [
                        str(maintenance._powershell_exe()),
                        '-NoProfile',
                        '-NonInteractive',
                        '-EncodedCommand',
                        encoded,
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    env=env,
                    timeout=20,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                payload = json.loads(proc.stdout.strip().splitlines()[-1])
                self.assertFalse(payload['ok'])
                self.assertEqual(payload['kind'], 'untrusted_redirect')


class MaintenanceApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        root = self.base / 'SONG' / 'Pack' / 'Song A'
        root.mkdir(parents=True)
        (root / 'song.sm').write_text('#TITLE:Song A;', encoding='utf-8')
        self.path = self.base / 'data' / 'library.sqlite3'
        with LibraryDatabase(self.path, [self.base / 'SONG']) as library:
            library.sync(scan_library(self.base / 'SONG'))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE scan_runs SET report_json=?", ('{"songs":"' + 'x' * 2_000_000 + '"}',))
            db.commit()
        self.server = create_server(self.path, monitor_directory=self.base / 'monitor', game_sync=False)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def call(self, route, body=None, *, token=None):
        headers = {'Content-Type': 'application/json'}
        use_token = self.server.session_token if token is None else token
        if use_token:
            headers['X-Dance-Token'] = use_token
        request = Request(
            self.url + route,
            data=None if body is None else json.dumps(body).encode('utf-8'),
            headers=headers,
        )
        with urlopen(request) as response:
            return json.loads(response.read())

    def test_status_shows_single_source_version_and_sizes(self):
        status = self.call('/api/maintenance')
        self.assertEqual(status['version'], __version__)
        self.assertFalse(status['can_self_update'])
        self.assertGreater(status['database_bytes'], 2_000_000)
        self.assertEqual(status['backup_count'], 0)
        html = (Path(maintenance.__file__).with_name('gui_assets') / 'maintenance.html').read_text('utf-8')
        self.assertNotIn(__version__, html)

    def test_compact_backs_up_shrinks_and_keeps_rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            songs = db.execute('SELECT COUNT(*) FROM songs').fetchone()[0]
        result = self.call('/api/maintenance/compact', {})
        self.assertIn('.pre-compact.', result['backup'])
        self.assertTrue(Path(result['backup']).is_file())
        self.assertEqual(result['after']['backup_count'], 1)
        self.assertLess(result['after']['database_bytes'], result['before']['database_bytes'] - 1_500_000)
        self.assertEqual(result['after']['wal_bytes'], 0)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM songs').fetchone()[0], songs)
        self.assertIsNone(self.call('/api/maintenance/compact', {})['backup'])
        self.assertEqual(self.call('/api/songs?root_id=1')['total'], songs)

    def test_compact_refuses_while_a_write_is_running(self):
        with self.server.service.write_lock, self.assertRaises(HTTPError) as caught:
            self.call('/api/maintenance/compact', {})
        self.assertEqual(caught.exception.code, 409)
        caught.exception.close()

    def test_update_check_needs_token_and_only_runs_on_post(self):
        with patch.object(maintenance, 'check_update', return_value={'newer': False}) as check:
            self.call('/api/maintenance')
            check.assert_not_called()
            with self.assertRaises(HTTPError) as caught:
                urlopen(Request(self.url + '/api/maintenance/check-update', data=b'{}',
                                headers={'Content-Type': 'application/json'}))
            self.assertEqual(caught.exception.code, 403)
            caught.exception.close()
            check.assert_not_called()
            self.assertEqual(self.call('/api/maintenance/check-update', {}), {'newer': False})
            check.assert_called_once_with()

    def test_apply_update_security_and_error_gates(self):
        # Missing token -> 403
        with self.assertRaises(HTTPError) as caught:
            self.call('/api/maintenance/apply-update', {}, token='')
        self.assertEqual(caught.exception.code, 403)
        caught.exception.close()

        # Non-frozen (source mode) -> 409
        with self.assertRaises(HTTPError) as caught:
            self.call('/api/maintenance/apply-update', {})
        self.assertEqual(caught.exception.code, 409)
        caught.exception.close()

        exe_dir = self.base / 'app'
        exe_dir.mkdir()
        target_exe = exe_dir / 'DanceScore.exe'
        original_bytes = b'MZ_ORIGINAL_BINARY'
        target_exe.write_bytes(original_bytes)

        # write_lock busy -> 409
        with patch.object(maintenance, 'can_self_update', return_value=True), \
                self.server.service.write_lock, \
                self.assertRaises(LibraryError) as caught:
            maintenance.apply_update(self.server, exe_path=target_exe)
        self.assertEqual(caught.exception.status, 409)

        # _update_lock busy -> 409
        with patch.object(maintenance, 'can_self_update', return_value=True), \
                maintenance._update_lock, \
                self.assertRaises(LibraryError) as caught:
            maintenance.apply_update(self.server, exe_path=target_exe)
        self.assertEqual(caught.exception.status, 409)

        # Untrusted asset host / non-HTTPS -> 502
        for bad_url in ('http://github.com/a/b/DanceScore.exe', 'https://evil.example/DanceScore.exe'):
            payload = release_payload('v9.0.0', exe_url=bad_url)
            opener = routed_opener({
                maintenance.LATEST_RELEASE_API: FakeResponse(json.dumps(payload).encode('utf-8')),
            })
            with patch.object(maintenance, 'can_self_update', return_value=True), \
                    self.assertRaises(LibraryError) as caught:
                maintenance.apply_update(self.server, current='1.3.0', opener=opener, exe_path=target_exe)
            self.assertEqual(caught.exception.status, 502)

        # SHA-256 mismatch -> 502, .download deleted, target untouched
        good_payload = b'MZ' + (b'A' * 2048)
        wrong_sha = '0' * 64
        rel = release_payload('v9.0.0')
        exe_url = rel['assets'][0]['browser_download_url']
        sha_url = rel['assets'][1]['browser_download_url']
        opener = routed_opener({
            maintenance.LATEST_RELEASE_API: FakeResponse(json.dumps(rel).encode('utf-8')),
            sha_url: FakeResponse(f'{wrong_sha}  DanceScore.exe\n'.encode('ascii'), url=sha_url),
            exe_url: FakeResponse(
                good_payload,
                url='https://objects.githubusercontent.com/DanceScore.exe',
                headers={'Content-Length': str(len(good_payload))},
            ),
        })
        with patch.object(maintenance, 'can_self_update', return_value=True), \
                self.assertRaises(LibraryError) as caught:
            maintenance.apply_update(
                self.server, current='1.3.0', opener=opener, exe_path=target_exe, min_bytes=1024,
            )
        self.assertEqual(caught.exception.status, 502)
        self.assertFalse(target_exe.with_name('DanceScore.exe.download').exists())
        self.assertEqual(target_exe.read_bytes(), original_bytes)

        # Non-MZ payload (even with matching SHA-256) -> 502, .download deleted, target untouched
        non_mz = b'PK' + (b'B' * 2048)
        non_mz_sha = hashlib.sha256(non_mz).hexdigest()
        opener = routed_opener({
            maintenance.LATEST_RELEASE_API: FakeResponse(json.dumps(rel).encode('utf-8')),
            sha_url: FakeResponse(f'{non_mz_sha}  DanceScore.exe\n'.encode('ascii'), url=sha_url),
            exe_url: FakeResponse(
                non_mz,
                url='https://objects.githubusercontent.com/DanceScore.exe',
                headers={'Content-Length': str(len(non_mz))},
            ),
        })
        with patch.object(maintenance, 'can_self_update', return_value=True), \
                self.assertRaises(LibraryError) as caught:
            maintenance.apply_update(
                self.server, current='1.3.0', opener=opener, exe_path=target_exe, min_bytes=1024,
            )
        self.assertEqual(caught.exception.status, 502)
        self.assertFalse(target_exe.with_name('DanceScore.exe.download').exists())
        self.assertEqual(target_exe.read_bytes(), original_bytes)

        # Unwritable directory / PermissionError -> 409, target untouched
        good_sha = hashlib.sha256(good_payload).hexdigest()
        opener = routed_opener({
            maintenance.LATEST_RELEASE_API: FakeResponse(json.dumps(rel).encode('utf-8')),
            sha_url: FakeResponse(f'{good_sha}  DanceScore.exe\n'.encode('ascii'), url=sha_url),
            exe_url: FakeResponse(
                good_payload,
                url='https://objects.githubusercontent.com/DanceScore.exe',
                headers={'Content-Length': str(len(good_payload))},
            ),
        })
        real_open = Path.open

        def deny_download_open(path_obj, *args, **kwargs):
            if path_obj.name.endswith('.download'):
                raise PermissionError('Access is denied')
            return real_open(path_obj, *args, **kwargs)

        with patch.object(maintenance, 'can_self_update', return_value=True), \
                patch.object(Path, 'open', deny_download_open), \
                self.assertRaises(LibraryError) as caught:
            maintenance.apply_update(
                self.server, current='1.3.0', opener=opener, exe_path=target_exe, min_bytes=1024,
            )
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(target_exe.read_bytes(), original_bytes)

    def test_apply_update_happy_path_stages_verified_new_binary_and_schedules_restart(self):
        exe_dir = self.base / 'app-ok'
        exe_dir.mkdir()
        target_exe = exe_dir / 'DanceScore.exe'
        target_exe.write_bytes(b'MZ_OLD')
        payload = b'MZ' + (b'N' * 2048)
        digest = hashlib.sha256(payload).hexdigest()
        rel = release_payload('v9.0.0')
        exe_url = rel['assets'][0]['browser_download_url']
        sha_url = rel['assets'][1]['browser_download_url']
        opener = routed_opener({
            maintenance.LATEST_RELEASE_API: FakeResponse(json.dumps(rel).encode('utf-8')),
            sha_url: FakeResponse(f'{digest.upper()}  DanceScore.exe\n'.encode('ascii'), url=sha_url),
            exe_url: FakeResponse(
                payload,
                url='https://objects.githubusercontent.com/DanceScore.exe',
                headers={'Content-Length': str(len(payload))},
            ),
        })
        spawned = []
        scheduled = []

        def fake_spawner(exe_path, new_path, *, port, database_path):
            spawned.append((exe_path, new_path, port, database_path))

        def fake_shutdown(server):
            scheduled.append(server)

        with patch.object(maintenance, 'can_self_update', return_value=True):
            result = maintenance.apply_update(
                self.server,
                current='1.3.0',
                opener=opener,
                exe_path=target_exe,
                spawner=fake_spawner,
                shutdown_scheduler=fake_shutdown,
                min_bytes=1024,
            )
        self.assertEqual(result['status'], 'restarting')
        self.assertEqual(result['latest'], '9.0.0')
        self.assertFalse(target_exe.with_name('DanceScore.exe.download').exists())
        new_path = target_exe.with_name('DanceScore.exe.new')
        self.assertEqual(new_path.read_bytes(), payload)
        self.assertEqual(spawned, [(target_exe, new_path, self.server.server_port, self.path)])
        self.assertEqual(scheduled, [self.server])

    def test_apply_update_falls_back_on_api_403_and_completes_verified_download(self):
        exe_dir = self.base / 'app-403'
        exe_dir.mkdir()
        target_exe = exe_dir / 'DanceScore.exe'
        target_exe.write_bytes(b'MZ_OLD')
        payload = b'MZ' + (b'F' * 2048)
        digest = hashlib.sha256(payload).hexdigest()
        exe_url = 'https://github.com/ThomasChung0708/dance-score-system/releases/download/v9.0.0/DanceScore.exe'
        sha_url = 'https://github.com/ThomasChung0708/dance-score-system/releases/download/v9.0.0/DanceScore.exe.sha256'
        redirect_headers = Message()
        redirect_headers['Location'] = (
            'https://github.com/ThomasChung0708/dance-score-system/releases/tag/v9.0.0'
        )
        opener = routed_opener({
            maintenance.LATEST_RELEASE_API: HTTPError(
                maintenance.LATEST_RELEASE_API, 403, 'Rate limit exceeded', Message(), None,
            ),
            maintenance.RELEASES_URL: HTTPError(
                maintenance.RELEASES_URL, 302, 'Found', redirect_headers, None,
            ),
            sha_url: FakeResponse(f'{digest}  DanceScore.exe\n'.encode('ascii'), url=sha_url),
            exe_url: FakeResponse(
                payload,
                url='https://release-assets.githubusercontent.com/DanceScore.exe',
                headers={'Content-Length': str(len(payload))},
            ),
        })
        spawned = []
        scheduled = []

        with patch.object(maintenance, 'can_self_update', return_value=True):
            result = maintenance.apply_update(
                self.server,
                current='1.4.0',
                opener=opener,
                exe_path=target_exe,
                spawner=lambda *a, **kw: spawned.append((a, kw)),
                shutdown_scheduler=lambda srv: scheduled.append(srv),
                min_bytes=1024,
            )
        self.assertEqual(result['status'], 'restarting')
        self.assertEqual(result['latest'], '9.0.0')
        self.assertEqual(target_exe.with_name('DanceScore.exe.new').read_bytes(), payload)
        self.assertEqual(len(spawned), 1)
        self.assertEqual(scheduled, [self.server])

    def test_apply_update_falls_back_to_schannel_on_ssl_error_and_rejects_untrusted_redirect(self):
        exe_dir = self.base / 'app-schannel'
        exe_dir.mkdir()
        target_exe = exe_dir / 'DanceScore.exe'
        target_exe.write_bytes(b'MZ_OLD')
        payload = b'MZ' + (b'S' * 2048)
        digest = hashlib.sha256(payload).hexdigest()
        rel = release_payload('v9.0.0')
        exe_url = rel['assets'][0]['browser_download_url']
        sha_url = rel['assets'][1]['browser_download_url']
        ssl_err = URLError(ssl.SSLCertVerificationError(1, 'certificate verify failed'))

        def fake_schannel(url, *, method, mode, timeout, max_bytes, follow_redirects, accept=None, out_path=None):
            if url == maintenance.LATEST_RELEASE_API:
                return {
                    'status': 200,
                    'final_url': maintenance.LATEST_RELEASE_API,
                    'location': None,
                    'content_length': None,
                    'bytes_written': 0,
                    'body': json.dumps(rel).encode('utf-8'),
                }
            if url == sha_url:
                return {
                    'status': 200,
                    'final_url': 'https://release-assets.githubusercontent.com/DanceScore.exe.sha256',
                    'location': None,
                    'content_length': None,
                    'bytes_written': 0,
                    'body': f'{digest}  DanceScore.exe\n'.encode('ascii'),
                }
            if url == exe_url:
                assert out_path is not None
                out_path.write_bytes(payload)
                return {
                    'status': 200,
                    'final_url': 'https://release-assets.githubusercontent.com/DanceScore.exe',
                    'location': None,
                    'content_length': len(payload),
                    'bytes_written': len(payload),
                    'body': b'',
                }
            raise AssertionError(f'Unexpected Schannel URL: {url}')

        spawned = []
        scheduled = []
        with patch.object(maintenance, 'can_self_update', return_value=True):
            result = maintenance.apply_update(
                self.server,
                current='1.4.0',
                opener=fake_opener(ssl_err),
                exe_path=target_exe,
                spawner=lambda *a, **kw: spawned.append((a, kw)),
                shutdown_scheduler=lambda srv: scheduled.append(srv),
                min_bytes=1024,
                schannel_fetch=fake_schannel,
            )
        self.assertEqual(result['status'], 'restarting')
        self.assertEqual(target_exe.with_name('DanceScore.exe.new').read_bytes(), payload)
        self.assertEqual(len(spawned), 1)
        self.assertEqual(scheduled, [self.server])

        # Untrusted redirect returned by Schannel on exe download must fail closed and delete .download
        target_exe.with_name('DanceScore.exe.new').unlink(missing_ok=True)
        self.server._update_restarting = False

        def evil_redirect_schannel(url, *, method, mode, timeout, max_bytes, follow_redirects, accept=None, out_path=None):
            if url == exe_url:
                assert out_path is not None
                out_path.write_bytes(payload)
                return {
                    'status': 200,
                    'final_url': 'https://evil.example/DanceScore.exe',
                    'location': None,
                    'content_length': len(payload),
                    'bytes_written': len(payload),
                    'body': b'',
                }
            return fake_schannel(
                url,
                method=method,
                mode=mode,
                timeout=timeout,
                max_bytes=max_bytes,
                follow_redirects=follow_redirects,
                accept=accept,
                out_path=out_path,
            )

        with patch.object(maintenance, 'can_self_update', return_value=True), \
                self.assertRaises(LibraryError) as caught:
            maintenance.apply_update(
                self.server,
                current='1.4.0',
                opener=fake_opener(ssl_err),
                exe_path=target_exe,
                min_bytes=1024,
                schannel_fetch=evil_redirect_schannel,
            )
        self.assertEqual(caught.exception.status, 502)
        self.assertIn('不受信任', str(caught.exception))
        self.assertFalse(target_exe.with_name('DanceScore.exe.download').exists())

    def test_browser_panel_shows_diagnostic_error_and_manual_download_fallback_link(self):
        node, playwright = require_dom_runtime(self)
        diagnostic = '安全憑證驗證失敗（可能是系統憑證尚未更新或電腦時間不準），請點下方連結直接用瀏覽器打開下載頁。'
        with patch.object(maintenance, 'check_update', side_effect=LibraryError(diagnostic, 502)):
            result = subprocess.run(
                [
                    node,
                    str(Path(__file__).with_name('maintenance_dom.cjs')),
                    str(playwright),
                    self.url,
                    __version__,
                    maintenance.RELEASES_URL,
                    'check-error',
                    diagnostic,
                ],
                capture_output=True,
                text=True,
                encoding='utf8',
                timeout=90,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_browser_panel_compacts_and_shows_update_banner(self):
        node, playwright = require_dom_runtime(self)
        newer = {
            'current': __version__,
            'latest': '9.0.0',
            'newer': True,
            'can_auto_update': False,
            'releases_url': maintenance.RELEASES_URL,
        }
        with patch.object(maintenance, 'check_update', return_value=newer):
            result = subprocess.run(
                [node, str(Path(__file__).with_name('maintenance_dom.cjs')), str(playwright),
                 self.url, __version__, maintenance.RELEASES_URL],
                capture_output=True, text=True, encoding='utf8', timeout=90,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_browser_panel_auto_update_restarts_and_reloads_with_new_token(self):
        node, playwright = require_dom_runtime(self)
        newer = {
            'current': __version__,
            'latest': '9.0.0',
            'newer': True,
            'can_auto_update': True,
            'releases_url': maintenance.RELEASES_URL,
        }
        port = self.server.server_port
        restarted: list[tuple[object, threading.Thread]] = []
        version_state = {'version': __version__}

        def fake_status(database):
            data = real_status(database)
            data['version'] = version_state['version']
            data['can_self_update'] = True
            return data

        real_status = maintenance.storage_status

        def fake_apply(server):
            def do_restart():
                server.shutdown()
                self.thread.join(timeout=5)
                server.server_close()
                version_state['version'] = '9.0.0'
                new_server = create_server(
                    self.path,
                    port=port,
                    monitor_directory=self.base / 'monitor',
                    game_sync=False,
                )
                new_thread = threading.Thread(target=new_server.serve_forever, daemon=True)
                new_thread.start()
                restarted.append((new_server, new_thread))

            timer = threading.Timer(0.15, do_restart)
            timer.daemon = True
            timer.start()
            return {
                'status': 'restarting',
                'current': __version__,
                'latest': '9.0.0',
                'releases_url': maintenance.RELEASES_URL,
            }

        try:
            with patch.object(maintenance, 'storage_status', side_effect=fake_status), \
                    patch.object(maintenance, 'check_update', return_value=newer), \
                    patch.object(maintenance, 'apply_update', side_effect=fake_apply):
                result = subprocess.run(
                    [
                        node,
                        str(Path(__file__).with_name('maintenance_dom.cjs')),
                        str(playwright),
                        self.url,
                        __version__,
                        maintenance.RELEASES_URL,
                        'auto-update',
                    ],
                    capture_output=True,
                    text=True,
                    encoding='utf8',
                    timeout=90,
                )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(len(restarted), 1)
        finally:
            for new_server, new_thread in restarted:
                new_server.shutdown()
                new_thread.join(timeout=5)
                new_server.server_close()


@unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell updater swap test')
class WindowsUpdaterE2ETests(unittest.TestCase):
    def _base_python_bytes(self) -> tuple[Path, bytes]:
        base_py = Path(sys.base_prefix) / 'python.exe'
        if not base_py.is_file():
            base_py = Path(sys.executable).resolve()
        return base_py, base_py.read_bytes()

    def _python_env(self, base_py: Path) -> dict[str, str]:
        return {
            'DANCE_UPD_HEADLESS_TEST': '1',
            'PYTHONHOME': str(base_py.parent),
            'PATH': str(base_py.parent) + os.pathsep + os.environ.get('PATH', ''),
        }

    def test_powershell_swap_relaunch_and_no_socket_inheritance(self):
        base_py, py_bytes = self._base_python_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            target = work / 'DanceScore.exe'
            new_exe = work / 'DanceScore.exe.new'
            old_exe = work / 'DanceScore.exe.old'
            result_file = work / 'relaunch-result.json'
            target.write_bytes(py_bytes + b'\n#OLD_V1_MARKER\n')
            new_exe.write_bytes(py_bytes + b'\n#NEW_V2_MARKER\n')

            env = self._python_env(base_py)
            locker = subprocess.Popen(
                [str(target), '-c', 'import time; time.sleep(0.5)'],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=dict(os.environ, **env),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )

            # Hold a listening socket while spawning the updater, then close it
            # immediately (mirroring server.server_close). The relaunched binary
            # must be able to re-bind the exact same port while powershell.exe is alive.
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(('127.0.0.1', 0))
            sock.listen(1)
            port = sock.getsockname()[1]

            relaunch_code = (
                'import json, os, pathlib, socket, sys; '
                'out = pathlib.Path(sys.argv[1]); '
                'port = int(sys.argv[2]); '
                's = socket.socket(socket.AF_INET, socket.SOCK_STREAM); '
                's.bind(("127.0.0.1", port)); '
                's.listen(1); '
                's.close(); '
                'tail = pathlib.Path(sys.executable).read_bytes()[-32:].decode("ascii", "replace"); '
                'out.write_text(json.dumps({'
                '"argv": sys.argv[1:], '
                '"tail": tail, '
                '"no_pause": os.environ.get("DANCE_UPD_NO_PAUSE"), '
                '"upd_target_cleared": "DANCE_UPD_TARGET" not in os.environ'
                '}), encoding="utf-8")'
            )
            try:
                updater = maintenance._spawn_updater(
                    target,
                    new_exe,
                    port=port,
                    wait_pids=[locker.pid],
                    parent_pid=0,
                    relaunch_args=['-c', relaunch_code, str(result_file), str(port), '--no-browser'],
                    fallback_args=['-c', 'import sys; sys.exit(0)'],
                    extra_env=env,
                )
            finally:
                sock.close()

            locker.wait(timeout=15)
            rc = updater.wait(timeout=45)
            self.assertEqual(rc, 0)
            self.assertTrue(result_file.is_file(), 'Relaunched binary did not write result file')
            payload = json.loads(result_file.read_text(encoding='utf-8'))
            self.assertEqual(payload['argv'], [str(result_file), str(port), '--no-browser'])
            self.assertIn('#NEW_V2_MARKER', payload['tail'])
            self.assertEqual(payload['no_pause'], '1')
            self.assertTrue(payload['upd_target_cleared'])
            self.assertTrue(target.read_bytes().endswith(b'#NEW_V2_MARKER\n'))
            self.assertFalse(new_exe.exists())
            self.assertFalse(old_exe.exists())

    def test_powershell_rollback_when_new_is_missing(self):
        base_py, py_bytes = self._base_python_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            target = work / 'DanceScore.exe'
            missing_new = work / 'DanceScore.exe.new'
            old_exe = work / 'DanceScore.exe.old'
            target.write_bytes(py_bytes + b'\n#OLD_V1_ROLLBACK\n')

            env = self._python_env(base_py)
            locker = subprocess.Popen(
                [str(target), '-c', 'import time; time.sleep(0.3)'],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=dict(os.environ, **env),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            updater = maintenance._spawn_updater(
                target,
                missing_new,
                port=0,
                wait_pids=[locker.pid],
                parent_pid=0,
                relaunch_args=['-c', 'pass'],
                fallback_args=['-c', 'pass'],
                extra_env=env,
            )
            locker.wait(timeout=15)
            rc = updater.wait(timeout=30)
            self.assertNotEqual(rc, 0)
            self.assertTrue(target.is_file())
            self.assertTrue(target.read_bytes().endswith(b'#OLD_V1_ROLLBACK\n'))
            self.assertFalse(old_exe.exists())

    def test_powershell_fallback_relaunch_on_nonzero_exit(self):
        base_py, py_bytes = self._base_python_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            target = work / 'DanceScore.exe'
            new_exe = work / 'DanceScore.exe.new'
            fallback_file = work / 'fallback.json'
            target.write_bytes(py_bytes + b'\n#OLD_V1\n')
            new_exe.write_bytes(py_bytes + b'\n#NEW_V2\n')

            env = self._python_env(base_py)
            fallback_code = (
                'import json, os, pathlib, sys; '
                'pathlib.Path(sys.argv[1]).write_text('
                'json.dumps({"no_pause": os.environ.get("DANCE_UPD_NO_PAUSE")}), encoding="utf-8")'
            )
            updater = maintenance._spawn_updater(
                target,
                new_exe,
                port=0,
                wait_pids=[],
                parent_pid=0,
                relaunch_args=['-c', 'import sys; sys.exit(2)'],
                fallback_args=['-c', fallback_code, str(fallback_file)],
                extra_env=env,
            )
            rc = updater.wait(timeout=30)
            self.assertEqual(rc, 0)
            deadline = time.monotonic() + 10
            while not fallback_file.is_file() and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertTrue(fallback_file.is_file(), 'Fallback launch did not execute')
            data = json.loads(fallback_file.read_text(encoding='utf-8'))
            self.assertIsNone(data['no_pause'])


if __name__ == '__main__':
    unittest.main()
