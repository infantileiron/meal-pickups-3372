import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app.domain.closeout_contracts import EXPECTED_SHEET, SLOTS, TOTAL_WINDOWS, WEST_STREET, west_street_payload
from app.errors import BusinessError, Conflict, Forbidden
from tests.support import EDITOR, PUBLISHER, VIEWER, CatalogCase


class CloseoutSheetTests(CatalogCase):
    def test_seed_publishes_1200_windows_and_sheet_uses_store_wide_totals(self):
        result = self.catalog.seed_closeout()
        self.assertTrue(result["created"])
        self.assertEqual(result["version"], 1)
        # 再次播种是幂等的，不会造第二版
        self.assertFalse(self.catalog.seed_closeout()["created"])
        sheet = self.catalog.closeout_sheet(VIEWER, WEST_STREET)
        self.assertEqual(sheet["version"], 1)
        for slot in sheet["slots"]:
            expected = EXPECTED_SHEET[slot["arrival"]]
            self.assertEqual(slot["loadable_bags"], expected["loadable_bags"])
            self.assertEqual(slot["expiring_within_10_min"], expected["expiring_within_10_min"])
        # 全店 1200 窗口中只有晚间窗口会被计入，白天 1164 个一律排除
        self.assertEqual(sum(slot["windows_counted"] for slot in sheet["slots"]), 26 + 34)

    def test_partial_window_lookups_under_count_but_store_scan_does_not(self):
        self.catalog.seed_closeout()
        with self.catalog.store.transaction() as db:
            # 店员若只扫某一批次的部分窗口，就会复现“只数得出 8 袋”的错误口径
            partial = db.execute(
                "SELECT COUNT(*) AS n FROM closeout_roster "
                "WHERE version=1 AND shop=? AND available_at<=1200 AND 1200<withdraw_at "
                "AND window_id GLOB 'WS-EVENING-W0[1-8]'", (WEST_STREET,)).fetchone()["n"]
            self.assertEqual(partial, 8)  # 只命中 8 个窗口的朴素查询
        sheet = self.catalog.closeout_sheet(VIEWER, WEST_STREET)
        self.assertEqual(sheet["slots"][0]["loadable_bags"], 26)  # 正式收车单仍是全店口径

    def test_keyword_gate_and_viewer_access(self):
        self.catalog.seed_closeout()
        with self.assertRaises(BusinessError):
            self.catalog.closeout_sheet(VIEWER, WEST_STREET, keyword="面包")
        self.assertEqual(self.catalog.closeout_sheet(VIEWER, WEST_STREET, " 收车 ")["shop"], WEST_STREET)

    def test_search_requires_closeout_seed(self):
        from app.errors import Missing
        with self.assertRaises(Missing):
            self.catalog.closeout_sheet(VIEWER)


class CloseoutReservationTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.catalog.seed_closeout()
        self.payload = {"window_id": "WS-EVENING-W01", "quantity": 1, "arrival_minute": 1200}

    def test_reservation_reduces_loadable_bags_on_both_slots_of_same_version(self):
        before = self.catalog.closeout_sheet(VIEWER)
        result = self.catalog.closeout_reserve(EDITOR, WEST_STREET, self.payload, "ticket-A")
        self.assertFalse(result["replayed"])
        after = self.catalog.closeout_sheet(VIEWER)
        self.assertEqual(after["version"], before["version"])  # 预约不换版，同版余量
        self.assertEqual(after["slots"][0]["loadable_bags"], 25)
        self.assertEqual(after["slots"][1]["loadable_bags"], 33)

    def test_same_key_retry_is_idempotent_and_never_double_charges(self):
        first = self.catalog.closeout_reserve(EDITOR, WEST_STREET, self.payload, "ticket-A")
        second = self.catalog.closeout_reserve(EDITOR, WEST_STREET, self.payload, "ticket-A")
        self.assertTrue(second["replayed"])
        self.assertEqual(second["reserved_total"], first["reserved_total"])
        sheet = self.catalog.closeout_sheet(VIEWER)
        self.assertEqual(sheet["slots"][0]["loadable_bags"], 25)
        # 同一 key 换内容必须被拒绝
        with self.assertRaises(Conflict):
            self.catalog.closeout_reserve(EDITOR, WEST_STREET, {**self.payload, "quantity": 2}, "ticket-A")

    def test_concurrent_retries_share_one_reservation(self):
        workers = 4
        gate = Barrier(workers)

        def retry(_):
            gate.wait(timeout=5)
            return self.catalog.closeout_reserve(EDITOR, WEST_STREET, self.payload, "ticket-race")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(retry, range(workers)))
        self.assertEqual(len({row["reserved_total"] for row in results}), 1)
        self.assertEqual(sum(1 for row in results if not row["replayed"]), 1)
        self.assertEqual(self.catalog.closeout_sheet(VIEWER)["slots"][0]["loadable_bags"], 25)

    def test_reservation_respects_window_lifecycle_and_capacity(self):
        gone = {"window_id": "WS-EARLY-A-W01", "quantity": 1, "arrival_minute": 1212}
        with self.assertRaises(BusinessError):  # 1212 时该窗口已撤，不能补预约
            self.catalog.closeout_reserve(EDITOR, WEST_STREET, gone, "late")
        with self.assertRaises(BusinessError):  # 单窗口只有一袋
            self.catalog.closeout_reserve(EDITOR, WEST_STREET,
                                          {**self.payload, "quantity": 9}, "too-many")

    def test_viewer_cannot_reserve(self):
        with self.assertRaises(Forbidden):
            self.catalog.closeout_reserve(VIEWER, WEST_STREET, self.payload, "ticket-X")


class CloseoutVersionTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.catalog.seed_closeout()

    def test_failed_swap_keeps_the_old_sheet_intact(self):
        payload = west_street_payload("adjustment")
        payload["expected_version"] = 99  # 与生效版不符
        with self.assertRaises(Conflict):
            self.catalog.closeout_replace(PUBLISHER, WEST_STREET, payload)
        sheet = self.catalog.closeout_sheet(VIEWER)
        self.assertEqual(sheet["version"], 1)
        self.assertEqual(sheet["slots"][1]["loadable_bags"], 34)
        versions = self.catalog.closeout_versions(PUBLISHER)
        self.assertEqual(len(versions["versions"]), 1)

    def test_successful_swap_publishes_new_quantities_and_later_queries_use_it(self):
        roster = west_street_payload("bake-more")
        for window in roster["windows"]:
            if window["batch"] == "WS-LATE":
                window["capacity"] = 2  # 10 个晚班窗口各多一袋
        old = self.catalog.closeout_sheet(VIEWER)["version"]
        result = self.catalog.closeout_replace(PUBLISHER, WEST_STREET, {**roster, "expected_version": old})
        self.assertEqual(result["version"], 2)
        sheet = self.catalog.closeout_sheet(VIEWER)
        self.assertEqual(sheet["version"], 2)
        self.assertEqual(sheet["slots"][0]["loadable_bags"], 26)
        self.assertEqual(sheet["slots"][1]["loadable_bags"], 44)  # 34 + 10

    def test_editor_cannot_publish_a_swap(self):
        with self.assertRaises(Forbidden):
            self.catalog.closeout_replace(EDITOR, WEST_STREET, west_street_payload())

    def test_roster_size_is_always_1200_windows(self):
        self.assertEqual(len(west_street_payload()["windows"]), TOTAL_WINDOWS)
        self.assertEqual(SLOTS, [1200, 1212])


class CloseoutPerformanceTests(CatalogCase):
    def test_80_concurrent_lookups_keep_76th_fastest_under_60ms(self):
        self.catalog.seed_closeout()
        workers = 4
        total = 80
        gate = Barrier(workers)

        def lookup(_):
            gate.wait(timeout=5)
            started = time.perf_counter()
            sheet = self.catalog.closeout_sheet(VIEWER)
            elapsed = (time.perf_counter() - started) * 1000
            return elapsed, sheet["slots"][0]["loadable_bags"]

        with ThreadPoolExecutor(max_workers=workers) as pool:
            timings, bags = zip(*list(pool.map(lookup, range(total))))
        ordered = sorted(timings)
        # 第 76 张（按用时从短到长，1-based）不超过 60 毫秒
        self.assertLessEqual(ordered[75], 60.0)
        self.assertEqual(set(bags), {26})
