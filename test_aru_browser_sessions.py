import hashlib
import importlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient


class BrowserSessions(unittest.TestCase):
    def test_basic_login_persists_without_sending_the_password_again(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "INBOX_PATH": "/aru-backup", "STATE_DIRECTORY": tmp,
            "INBOX_DIGEST": hashlib.sha256(b"example-password").hexdigest(),
        }):
            import aru_inbox
            import aru_portal
            importlib.reload(aru_inbox)
            importlib.reload(aru_portal)
            portal = "/aru-backup/archive/"
            check = "/_internal/aru-web-session"
            auth = ("aru", "example-password")
            with TestClient(aru_portal.app, base_url="https://example.org") as client:
                self.assertEqual(client.get(portal).status_code, 401)
                self.assertEqual(client.get(portal, auth=auth).headers.get_list("set-cookie"), [])
                login = client.get(portal, auth=auth, headers={"Accept": "text/html"})
                cookies = login.headers.get_list("set-cookie")
                self.assertEqual(len(cookies), 2)
                for cookie, scope in zip(cookies, ("/aru-backup", "/__serein")):
                    self.assertIn("Path=" + scope + ";", cookie)
                    self.assertIn("Max-Age=2592000; Secure; HttpOnly; SameSite=Lax", cookie)
                self.assertEqual(client.get(portal).status_code, 200)
                self.assertEqual(client.get(portal, auth=("aru", "wrong")).status_code, 401)
                self.assertEqual(client.get(check).status_code, 401)  # Cookie paths exclude this URL.
                handoff = {"Cookie": cookies[1].split(";", 1)[0]}
                self.assertEqual(client.get(check, headers=handoff).status_code, 204)
                self.assertEqual(client.get(check, headers={"Cookie": handoff["Cookie"] + "x"}).status_code, 401)
                self.assertEqual(client.get(check, auth=auth, headers={"Accept": "text/html"}).status_code, 204)
            # A new browser process can continue with the saved cookie only.
            with TestClient(aru_portal.app, base_url="https://example.org") as fresh:
                self.assertEqual(fresh.get(portal, headers=handoff).status_code, 200)
                with patch.object(aru_portal, "PASSWORD_DIGEST", "0" * 64):
                    self.assertEqual(fresh.get(portal, headers=handoff).status_code, 401)
                with patch("aru_browser_sessions.time.time", return_value=2**32):
                    self.assertEqual(fresh.get(portal, headers=handoff).status_code, 401)
            with TestClient(aru_portal.app) as plain:
                self.assertEqual(plain.get(portal, headers=handoff).status_code, 401)
                self.assertFalse(plain.get(portal, auth=auth, headers={"Accept": "text/html"}).headers.get("set-cookie"))
            raw = (Path(tmp) / "browser-sessions.sqlite").read_bytes()
            self.assertNotIn(handoff["Cookie"].split("=", 1)[1].encode(), raw)
            self.assertNotIn(b"example-password", raw)
