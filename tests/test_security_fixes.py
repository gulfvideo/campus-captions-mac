"""Regression tests for the December 2026 security audit fixes.

One check per fix, each the smallest thing that fails if the fix is undone.
"""

from __future__ import annotations

import http.server
import json
import os
import stat
import sys
import tempfile
import threading
import tomllib
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from launcher import probe  # noqa: E402
from relay import config  # noqa: E402
from relay import hub as hub_module  # noqa: E402
from relay import youtube  # noqa: E402

try:
    from fastapi.testclient import TestClient
    from relay import server
except (ImportError, RuntimeError):
    TestClient = None


class CaptureOptionAllowListTests(unittest.TestCase):
    def test_only_known_options_survive(self):
        from capture.options import clean_backend_options
        kept = clean_backend_options({
            "mock_script": "/Users/op/.ssh/id_ed25519",
            "whisper_model_dir": "/tmp/x",
            "whisper_compute_type": "int8",
            "whisper_interim_interval": 1.0,
            "whisper_silence_commit": 99,      # out of range
            "locale": "en-US",
        })
        self.assertEqual(kept, {"whisper_compute_type": "int8",
                                "whisper_interim_interval": 1.0,
                                "locale": "en-US"})
        self.assertEqual(clean_backend_options("not a dict"), {})


class ConfigWriterTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "event.toml"

    def test_line_separators_and_surrogates_refused(self):
        for bad in ("a b", "a b", "a\x85b", "a\ud800b", "a\nb"):
            self.assertTrue(config.has_control_chars(bad), repr(bad))
        self.assertFalse(config.has_control_chars("Chapel été 中文"))

    def test_line_separator_cannot_add_toml_lines(self):
        title = "X [youtube] url='http://10.0.0.9/x' #"
        config.save_section(self.path, "[event]", {"title": title})
        config.save_section(self.path, "[event]", {"state": "live"})   # a later save
        with self.path.open("rb") as fh:
            data = tomllib.load(fh)
        self.assertEqual(data["event"]["title"], title)
        self.assertNotIn("youtube", data)

    def test_failed_write_keeps_old_file(self):
        self.path.write_text('[event]\ntitle = "kept"\n', encoding="utf-8")
        with self.assertRaises(UnicodeEncodeError):
            config.write_private(self.path, "bad \ud800")
        self.assertIn("kept", self.path.read_text(encoding="utf-8"))
        self.assertEqual([p.name for p in Path(self.dir.name).iterdir()], ["event.toml"])

    def test_existing_loose_file_becomes_owner_only(self):
        self.path.write_text("", encoding="utf-8")
        os.chmod(self.path, 0o644)
        config.write_private(self.path, "x\n")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)


class ProbeTests(unittest.TestCase):
    """A listener must prove it holds the token before the token is sent."""

    def serve(self, answer):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                body = json.dumps(answer(self.path, self.server.server_port)).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        return httpd.server_port, seen

    def test_impostor_never_receives_the_token(self):
        port, seen = self.serve(lambda path, _port: {"proof": "nope", "session_id": "x", "relay": {}})
        self.assertFalse(probe.is_our_relay(port, "secret"))
        with self.assertRaises(OSError):
            probe.status(port, "secret")
        self.assertTrue(seen and all(auth is None for _path, auth in seen))

    def test_real_relay_is_recognised(self):
        def answer(path, port):
            if path.startswith("/api/hello"):
                nonce = path.split("nonce=", 1)[1]
                return {"proof": probe.proof("secret", nonce, port)}
            return {"session_id": "s", "relay": {}}
        port, seen = self.serve(answer)
        self.assertEqual(probe.status(port, "secret")["session_id"], "s")
        self.assertEqual(seen[-1][1], "Bearer secret")

    def test_proof_forwarded_from_another_port_fails(self):
        # A squatter relaying the nonce to the real relay gets a proof bound
        # to the real relay's port, not the one it is squatting.
        port, _ = self.serve(lambda path, p: {"proof": probe.proof(
            "secret", path.split("nonce=", 1)[1], p + 1)})
        self.assertFalse(probe.is_our_relay(port, "secret"))


class YouTubeTests(unittest.TestCase):
    def test_url_upgraded_to_https_and_checked(self):
        self.assertEqual(youtube.https_url("http://upload.youtube.com/closedcaption?cid=abc"),
                         "https://upload.youtube.com/closedcaption?cid=abc")
        for bad in ("http://10.0.0.9/x", "https://user@upload.youtube.com/x",
                    "https://upload.youtube.com:8443/x", "ftp://upload.youtube.com/x"):
            self.assertEqual(youtube.https_url(bad), "", bad)
        self.assertEqual(youtube.YouTubeCaptionPusher("http://10.0.0.9/x").url, "")

    def test_redirects_refused(self):
        request = urllib.request.Request("https://upload.youtube.com/x")
        with self.assertRaises(urllib.error.HTTPError):
            youtube._NoRedirect().redirect_request(request, None, 302, "Found", {},
                                                   "https://evil.example/")


class HubTests(unittest.TestCase):
    def test_lone_surrogate_dropped_from_captions(self):
        self.assertEqual(hub_module.clean_text("a\ud800b"), "ab")


@unittest.skipIf(TestClient is None, "httpx not installed")
class RelayEndpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for target in ("save_env_var",):
            patch = mock.patch.object(config, target, lambda *a, **k: None)
            patch.start()
            self.addCleanup(patch.stop)
        self.cfg = config.RelayConfig(source_token="s", operator_token="op",
                                      remote_token="rk", public_hostname="captions.example.org",
                                      port=8123)
        self.cfg.config_path = Path(tmp.name) / "event.toml"
        self.app = server.create_app(self.cfg)
        self.local = TestClient(self.app, base_url="http://127.0.0.1:8123")

    def test_hello_proves_token_and_port(self):
        nonce = "0123456789abcdef"
        answer = self.local.get(f"/api/hello?nonce={nonce}").json()["proof"]
        self.assertEqual(answer, probe.proof("op", nonce, 8123))
        public = TestClient(self.app, base_url="https://captions.example.org")
        self.assertEqual(public.get(f"/api/hello?nonce={nonce}").status_code, 404)

    def test_remote_reset_survives_reload(self):
        with mock.patch.dict(os.environ, {"CAPTIONS_REMOTE_TOKEN": "rk"}):
            r = self.local.post("/api/remote/reset", headers={"Authorization": "Bearer op"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(os.environ["CAPTIONS_REMOTE_TOKEN"], self.cfg.remote_token)
            self.assertNotEqual(self.cfg.remote_token, "rk")

    def test_event_title_with_line_separator_refused(self):
        headers = {"Authorization": "Bearer op", "Content-Type": "application/json"}
        # Raw JSON escapes, as an attacker would send them: a lone surrogate
        # cannot be encoded by the client library itself.
        for bad in ('"X\\u2028[youtube]"', '"X\\ud800"'):
            r = self.local.post("/api/event", headers=headers,
                                content='{"title": %s}' % bad)
            self.assertEqual(r.status_code, 400, bad)


if __name__ == "__main__":
    unittest.main()
