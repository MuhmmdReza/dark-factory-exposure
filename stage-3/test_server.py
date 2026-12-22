import unittest
import threading
import time
import urllib.request
import json
import os

from server import ExposureHandler, run, state

class TestStage3Service(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["EXPOSURE_DATA_FILE"] = "test_stage3_state.json"
        state.reset()
        from http.server import HTTPServer
        cls.server = HTTPServer(('127.0.0.1', 8090), ExposureHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.daemon = True
        cls.thread.start()
        time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        if os.path.exists("test_stage3_state.json"):
            os.remove("test_stage3_state.json")

    def test_health(self):
        req = urllib.request.Request("http://127.0.0.1:8090/health")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)

    def test_release_with_requires(self):
        reset_data = {
            "feed_token": "feed-123",
            "scanner_token": "scanner-123",
            "ops_token": "ops-123",
            "teams": {"t1": {"token": "t1-token", "windows": [1, 2]}},
            "deployments": {"d1": {"team_id": "t1", "criticality": 5, "windows": [1, 2]}}
        }
        req = urllib.request.Request(
            "http://127.0.0.1:8090/_test/reset",
            data=json.dumps(reset_data).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 204)

        rel_data = {
            "ecosystem": "wren",
            "package": "app",
            "version": "2.1.0",
            "day": 3,
            "requires": [{"package": "libz", "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}]
        }
        req = urllib.request.Request(
            "http://127.0.0.1:8090/releases",
            data=json.dumps(rel_data).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer feed-123", "Idempotency-Key": "req-1"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 201)

    def test_summary_as_of(self):
        req = urllib.request.Request("http://127.0.0.1:8090/summary?as_of=0", headers={"Authorization": "Bearer ops-123"})
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["day"], 0)

if __name__ == "__main__":
    unittest.main()
