import http.client
import json
import subprocess
import sys
from threading import Thread

from app.access import Actor
from app.http_api import create_server
from tests.support import CatalogCase, VIEWER

VIEW_TOKEN = "fixture-viewer-is-local-only-001"
EDIT_TOKEN = "fixture-editor-is-local-only-002"
PUBLISH_TOKEN = "fixture-publisher-is-local-only-003"


class CloseoutHttpTests(CatalogCase):
    def setUp(self):
        super().setUp()
        tokens = {VIEW_TOKEN: VIEWER, EDIT_TOKEN: Actor("http-editor", "editor"),
                  PUBLISH_TOKEN: Actor("http-publisher", "publisher")}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.catalog.seed_closeout()

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, verb, path, token=None, body=None, key=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            client.request(verb, path, json.dumps(body) if body is not None else None, headers)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_closeout_sheet_endpoint_and_keyword_gate(self):
        status, body = self.request("GET", "/v1/closeout?keyword=%E6%94%B6%E8%BD%A6", VIEW_TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(body["recommendation"]["arrival"], 1212)
        self.assertEqual([slot["loadable_bags"] for slot in body["slots"]], [26, 34])
        status, body = self.request("GET", "/v1/closeout?keyword=other", VIEW_TOKEN)
        self.assertEqual(status, 400)
        self.assertEqual(self.request("GET", "/v1/closeout", None)[0], 401)

    def test_reserve_requires_key_and_retries_are_idempotent(self):
        reservation = {"shop": "west-street",
                       "reservation": {"window_id": "WS-LATE-W01", "quantity": 1, "arrival_minute": 1212}}
        # 没有 Idempotency-Key 会被拒绝
        status, _ = self.request("POST", "/v1/closeout/reserve", EDIT_TOKEN, reservation)
        self.assertEqual(status, 400)
        status, first = self.request("POST", "/v1/closeout/reserve", EDIT_TOKEN, reservation, key="res-1")
        self.assertEqual(status, 200)
        status, second = self.request("POST", "/v1/closeout/reserve", EDIT_TOKEN, reservation, key="res-1")
        self.assertEqual(status, 200)
        self.assertTrue(second["replayed"])
        self.assertEqual(second["reserved_total"], first["reserved_total"])
        # viewer 无权预约
        self.assertEqual(self.request("POST", "/v1/closeout/reserve", VIEW_TOKEN, reservation, key="res-2")[0], 403)

    def test_swap_role_gate_and_failed_swap_keeps_old_version(self):
        roster = {"shop": "west-street", "roster": {"expected_version": 99, "slots": [1200, 1212], "windows": []}}
        self.assertEqual(self.request("POST", "/v1/closeout/replace", EDIT_TOKEN, roster)[0], 403)
        status, body = self.request("POST", "/v1/closeout/replace", PUBLISH_TOKEN, roster)
        self.assertEqual(status, 409)
        self.assertEqual(body["details"]["live_version"], 1)
        status, body = self.request("GET", "/v1/closeout/versions", PUBLISH_TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(len(body["versions"]), 1)


class CloseoutCliTests(CatalogCase):
    def run_cli(self, *args, input_json=None):
        return subprocess.run([sys.executable, "-m", "app", "--db", str(self.database), *args],
                              input=json.dumps(input_json) if input_json is not None else None,
                              capture_output=True, text=True, timeout=10)

    def test_cli_closeout_flow(self):
        self.assertEqual(json.loads(self.run_cli("closeout-seed").stdout)["version"], 1)
        sheet = json.loads(self.run_cli("--role", "viewer", "closeout").stdout)
        self.assertEqual(sheet["recommendation"]["arrival"], 1212)
        self.assertEqual(sheet["slots"][0]["expiring_within_10_min"], 2)
        reserve = {"window_id": "WS-EVENING-W02", "quantity": 1, "arrival_minute": 1200}
        done = self.run_cli("closeout-reserve", "-", "--key", "cli-res", input_json=reserve)
        self.assertEqual(done.returncode, 0, done.stderr)
        again = self.run_cli("closeout-reserve", "-", "--key", "cli-res", input_json=reserve)
        self.assertTrue(json.loads(again.stdout)["replayed"])
        sheet = json.loads(self.run_cli("--role", "viewer", "closeout").stdout)
        self.assertEqual(sheet["slots"][0]["loadable_bags"], 25)
