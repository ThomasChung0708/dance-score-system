"""Full-site audit regression: static routes and disconnected HTTP clients."""
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from urllib.request import urlopen

from dance_results.database import LibraryDatabase
from dance_results.gui import create_server


EXPECTED_SECURITY_HEADERS = {
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    'Referrer-Policy': 'no-referrer',
    'Content-Security-Policy': (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; img-src 'self' data: blob:; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
}

HTML_ROUTES = {
    '/': 'text/html; charset=utf-8',
    '/monitor': 'text/html; charset=utf-8',
    '/reviews': 'text/html; charset=utf-8',
    '/history': 'text/html; charset=utf-8',
    '/plays': 'text/html; charset=utf-8',
    '/stats': 'text/html; charset=utf-8',
}

STATIC_ASSET_ROUTES = {
    '/app.js': 'text/javascript; charset=utf-8',
    '/style.css': 'text/css; charset=utf-8',
    '/lamps.js': 'text/javascript; charset=utf-8',
    '/lamps.css': 'text/css; charset=utf-8',
    '/reviews.js': 'text/javascript; charset=utf-8',
    '/reviews.css': 'text/css; charset=utf-8',
    '/history.js': 'text/javascript; charset=utf-8',
    '/history.css': 'text/css; charset=utf-8',
    '/monitor.js': 'text/javascript; charset=utf-8',
    '/source-choice.js': 'text/javascript; charset=utf-8',
    '/player-settings.js': 'text/javascript; charset=utf-8',
    '/game-sync.js': 'text/javascript; charset=utf-8',
    '/plays.js': 'text/javascript; charset=utf-8',
    '/stats.js': 'text/javascript; charset=utf-8',
    '/stats.css': 'text/css; charset=utf-8',
}


class PageLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.paths.add(urlsplit(dict(attrs).get('href') or '').path)


class PageAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.path = self.base / 'library.sqlite3'
        with LibraryDatabase(self.path, []):
            pass

    def tearDown(self):
        self.temp.cleanup()

    def handler(self):
        server = create_server(self.path, monitor_directory=self.base/'monitor')
        self.addCleanup(server.server_close)
        handler = server.RequestHandlerClass.__new__(server.RequestHandlerClass)
        handler.server = server
        handler.command = 'GET'
        handler.headers = {'Host': f'127.0.0.1:{server.server_port}'}
        handler.path = '/style.css'
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = BytesIO()
        handler.close_connection = False
        return handler

    def test_disconnected_response_body_closes_connection(self):
        handler = self.handler()
        handler.wfile = Mock()
        handler.wfile.write.side_effect = BrokenPipeError('peer left')
        handler._response(200, b'body', 'text/plain')
        self.assertTrue(handler.close_connection)
        handler.send_response.assert_called_once_with(200)

    def test_disconnected_response_headers_close_connection(self):
        handler = self.handler()
        handler.end_headers.side_effect = ConnectionAbortedError('navigation cancelled')
        handler._response(200, b'body')
        self.assertTrue(handler.close_connection)
        self.assertEqual(handler.wfile.getvalue(), b'')

    def test_cancelled_static_get_does_not_log_or_send_second_500(self):
        handler = self.handler()
        handler.wfile = Mock()
        handler.wfile.write.side_effect = ConnectionResetError('peer reset')
        with patch('dance_results.gui.logging.exception') as log:
            handler.do_GET()
        log.assert_not_called()
        handler.send_response.assert_called_once_with(200)
        self.assertTrue(handler.close_connection)

    def test_unrelated_io_error_is_not_silenced(self):
        handler = self.handler()
        handler.wfile = Mock()
        handler.wfile.write.side_effect = OSError('unrelated I/O failure')
        with self.assertRaisesRegex(OSError, 'unrelated'):
            handler._response(200, b'body')

    def test_all_html_and_static_routes_return_expected_mime(self):
        server = create_server(self.path, monitor_directory=self.base/'monitor')
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            routes = {**HTML_ROUTES, **STATIC_ASSET_ROUTES}
            self.assertEqual(len(HTML_ROUTES), 6)
            self.assertEqual(len(STATIC_ASSET_ROUTES), 15)
            for route, content_type in routes.items():
                with self.subTest(route=route), urlopen(
                    f'http://127.0.0.1:{server.server_port}{route}'
                ) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers.get('Content-Type'), content_type)
                    for header, expected in EXPECTED_SECURITY_HEADERS.items():
                        self.assertEqual(response.headers.get(header), expected)
                    self.assertGreater(len(response.read()), 0)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_ocr_routes_served_but_unlinked_from_library_and_history(self):
        server = create_server(
            self.path, monitor_directory=self.base/'monitor', game_sync=False,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            public_routes = ('/', '/history', '/plays', '/stats')
            hidden_routes = {'/monitor', '/reviews'}
            for route in (*public_routes, *sorted(hidden_routes)):
                with self.subTest(route=route), urlopen(
                    f'http://127.0.0.1:{server.server_port}{route}'
                ) as response:
                    self.assertEqual(response.status, 200)
                    markup = response.read().decode('utf-8')
                    if route in public_routes:
                        links = PageLinks()
                        links.feed(markup)
                        self.assertFalse(links.paths & hidden_routes)
                        self.assertTrue(set(public_routes).issubset(links.paths))
                    if route == '/history':
                        self.assertNotIn('/game-sync.js', markup)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
