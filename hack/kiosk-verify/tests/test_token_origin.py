"""The HA token is handed out to the HA origin only. Fake token, local servers only.

Run: uv run python -m unittest discover -s tests
"""

import base64
import contextlib
import io
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from playwright.sync_api import sync_playwright

from kiosk_verify import __main__ as kv


def _part(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


FAKE_TOKEN = f"{_part({'alg': 'none'})}.{_part({'exp': int(time.time()) + 3600})}.fake"

PROBE = b"<script>document.title = String(localStorage.getItem('hassTokens'));" \
        b"fetch('/seen?v=' + encodeURIComponent(document.title));</script>"


class _Server:
    def __init__(self) -> None:
        self.seen: list[str] = []
        self.body = PROBE
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path.startswith("/seen"):
                    outer.seen.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(outer.body)

            def log_message(self, *_args) -> None:
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class TokenOriginTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ha, self.other = _Server(), _Server()
        self.addCleanup(self.ha.close)
        self.addCleanup(self.other.close)

    def test_init_script_gives_token_to_ha_origin_only(self) -> None:
        self.ha.body = PROBE + f'<iframe src="{self.other.origin}/"></iframe>'.encode()
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(kv._build_ha_init_script(FAKE_TOKEN, self.ha.origin))
            page.goto(self.ha.origin + "/", wait_until="networkidle")
            self.assertIn(FAKE_TOKEN, page.title())
            self.assertEqual(page.frames[1].title(), "null")
            source = "Storage.prototype.getItem.toString()"
            self.assertNotIn(FAKE_TOKEN, page.frames[1].evaluate(source))
            page.goto(self.other.origin + "/", wait_until="networkidle")
            self.assertEqual(page.title(), "null")
            self.assertNotIn(FAKE_TOKEN, page.evaluate(source))
            browser.close()

    def test_direct_url_gets_no_token(self) -> None:
        with mock.patch.object(kv, "resolve_llat", return_value=FAKE_TOKEN), \
                contextlib.redirect_stdout(io.StringIO()):
            kv.run_verify(self.other.origin + "/", "keuken-kiosk", [], None, None, 500)
        self.assertEqual(self.other.seen, ["/seen?v=null"])


if __name__ == "__main__":
    unittest.main()
