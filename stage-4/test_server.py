import unittest
import threading
import time
import urllib.request
import json
import os

from server import ExposureHandler, run, state

class TestStage4Service(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["EXPOSURE_DATA_FILE"] = "test_stage4_state.json"
        state.reset()
        from http.server import HTTPServer
        cls.server = HTTPServer(('127.0.0.1', 8091), ExposureHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.daemon = True
        cls.thread.start()
        time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        if os.path.exists("test_stage4_state.json"):
            os.remove("test_stage4_state.json")

    def test_health(self):
        req = urllib.request.Request("http://127.0.0.1:8091/health")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)

    def test_amendments_and_withdrawals(self):
        reset_data = {
            "feed_token": "feed-123",
            "scanner_token": "scanner-123",
            "ops_token": "ops-123",
            "teams": {"t1": {"token": "t1-token", "windows": [1, 2]}},
            "deployments": {"d1": {"team_id": "t1", "criticality": 5, "windows": [1, 2]}}
        }
        req = urllib.request.Request(
            "http://127.0.0.1:8091/_test/reset",
            data=json.dumps(reset_data).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 204)

        # Post advisory
        adv_data = {
            "ecosystem": "plain",
            "advisory_id": "A1",
            "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75,
            "likelihood": 100,
            "day": 3
        }
        req = urllib.request.Request(
            "http://127.0.0.1:8091/advisories",
            data=json.dumps(adv_data).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer feed-123", "Idempotency-Key": "adv-1"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 201)

        # Amend advisory
        amend_data = {"day": 12, "severity": 85}
        req = urllib.request.Request(
            "http://127.0.0.1:8091/advisories/A1/amendments",
            data=json.dumps(amend_data).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer feed-123", "Idempotency-Key": "amend-1"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["advisory"]["severity"], 85)
            self.assertEqual(data["advisory"]["amended_day"], 12)

        # Withdraw advisory
        withdraw_data = {"day": 14}
        req = urllib.request.Request(
            "http://127.0.0.1:8091/advisories/A1/withdrawal",
            data=json.dumps(withdraw_data).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer feed-123", "Idempotency-Key": "withdraw-1"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["advisory"]["withdrawn_day"], 14)

if __name__ == "__main__":
    unittest.main()
