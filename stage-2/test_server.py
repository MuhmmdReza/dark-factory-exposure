import unittest
import threading
import time
import urllib.request
import json
import os

from server import ExposureHandler, run, state

class TestExposureService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["EXPOSURE_DATA_FILE"] = "test_state.json"
        state.reset()
        from http.server import HTTPServer
        cls.server = HTTPServer(('127.0.0.1', 8089), ExposureHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.daemon = True
        cls.thread.start()
        time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        if os.path.exists("test_state.json"):
            os.remove("test_state.json")

    def test_health(self):
        req = urllib.request.Request("http://127.0.0.1:8089/health")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)

    def test_reset_and_releases(self):
        reset_data = {
            "feed_token": "feed-123",
            "scanner_token": "scanner-123",
            "ops_token": "ops-123",
            "teams": {"t1": {"token": "t1-token", "windows": [1, 2]}},
            "deployments": {"d1": {"team_id": "t1", "criticality": 5, "windows": [1, 2]}}
        }
        req = urllib.request.Request(
            "http://127.0.0.1:8089/_test/reset",
            data=json.dumps(reset_data).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 204)

        # Post release with ecosystem
        rel_data = {"ecosystem": "heron", "package": "libz", "version": "1.2.0", "day": 0}
        req = urllib.request.Request(
            "http://127.0.0.1:8089/releases",
            data=json.dumps(rel_data).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer feed-123", "Idempotency-Key": "key-1"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 201)

        # Yank release
        yank_data = {"ecosystem": "heron", "package": "libz", "version": "1.2.0", "day": 5}
        req = urllib.request.Request(
            "http://127.0.0.1:8089/yanks",
            data=json.dumps(yank_data).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer feed-123", "Idempotency-Key": "key-yank-1"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(body["yank"]["ecosystem"], "heron")

        # Freeze deployment
        freeze_data = {"deployment_id": "d1", "from": 12, "until": 15, "day": 10}
        req = urllib.request.Request(
            "http://127.0.0.1:8089/freezes",
            data=json.dumps(freeze_data).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer t1-token", "Idempotency-Key": "key-freeze-1"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 201)

    def test_dashboard(self):
        req = urllib.request.Request("http://127.0.0.1:8089/dashboard")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
            self.assertIn("Exposure Dashboard", html)

if __name__ == "__main__":
    unittest.main()
