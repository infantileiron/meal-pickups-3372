from unittest import TestCase

from app.domain.closeout import build_sheet, choose_slot, slot_totals, valid_window
from app.domain.closeout_contracts import EXPECTED_SHEET, SLOTS, TOTAL_WINDOWS, west_street_roster


def window(identity, start, end, capacity=1, reserved=0, shop="west-street", batch="B"):
    return {"id": identity, "shop": shop, "batch": batch, "available_at": start,
            "withdraw_at": end, "capacity": capacity, "reserved": reserved}


class SlotTotalsTests(TestCase):
    def setUp(self):
        # 一批货拆到多个窗口不应改变汇总：4 袋拆成 1+1+2
        self.windows = [
            window("W1", 1200, 1210),                    # 20:00 可装，20:10 撤
            window("W2", 1200, 1210),
            window("W3", 1200, 1230, capacity=2),       # 20:00 可装，20:30 撤
            window("W4", 1212, 1235, capacity=3),       # 20:12 烤好
            window("G1", 900, 1140),                    # 白天批次，晚上已撤
        ]

    def test_aggregate_all_shop_windows_for_both_slots(self):
        at_eight = slot_totals(self.windows, "west-street", 1200)
        self.assertEqual(at_eight["loadable_bags"], 4)      # 2+2，W4 未烤好，G1 已撤
        self.assertEqual(at_eight["expiring_within_10_min"], 2)
        at_twelve = slot_totals(self.windows, "west-street", 1212)
        self.assertEqual(at_twelve["loadable_bags"], 5)     # W3 的 2 + W4 的 3
        self.assertEqual(at_twelve["expiring_within_10_min"], 0)

    def test_withdrawn_at_or_before_arrival_is_never_counted(self):
        # 撤摊正点那一分钟到，W1/W2 已不算可装
        self.assertEqual(slot_totals(self.windows, "west-street", 1210)["loadable_bags"], 2)
        self.assertEqual(slot_totals(self.windows, "west-street", 1230)["loadable_bags"], 3)

    def test_exactly_ten_minutes_counts_as_expiring(self):
        rows = [window("EXACT", 1200, 1222), window("LATER", 1200, 1223)]
        totals = slot_totals(rows, "west-street", 1212)
        self.assertEqual(totals["loadable_bags"], 2)
        self.assertEqual(totals["expiring_within_10_min"], 1)  # 1222 恰好十分钟

    def test_resident_reservations_are_set_aside_first(self):
        rows = [window("RES", 1200, 1230, capacity=10, reserved=4)]
        totals = slot_totals(rows, "west-street", 1200)
        self.assertEqual(totals["loadable_bags"], 6)
        self.assertEqual(totals["expiring_within_10_min"], 0)
        rows[0]["reserved"] = 10
        self.assertEqual(slot_totals(rows, "west-street", 1200)["loadable_bags"], 0)

    def test_other_shops_are_ignored(self):
        rows = [window("OWN", 1200, 1230, shop="west-street"),
                window("FOREIGN", 1200, 1230, shop="east-street")]
        self.assertEqual(slot_totals(rows, "west-street", 1200)["loadable_bags"], 1)

    def test_validation_rejects_bad_windows(self):
        with self.assertRaises(ValueError):
            valid_window(window("BAD", 1230, 1200))
        with self.assertRaises(ValueError):
            valid_window(window("BAD", 1200, 1230, capacity=2, reserved=3))


class RecommendationTests(TestCase):
    def test_more_bags_wins_even_if_two_bags_are_abandoned(self):
        roster = west_street_roster()
        self.assertEqual(len(roster), TOTAL_WINDOWS)
        sheet = build_sheet(roster, "west-street", SLOTS)
        for slot in sheet["slots"]:
            expected = EXPECTED_SHEET[slot["arrival"]]
            self.assertEqual(slot["loadable_bags"], expected["loadable_bags"])
            self.assertEqual(slot["expiring_within_10_min"], expected["expiring_within_10_min"])
        pick = sheet["recommendation"]
        self.assertEqual(pick["arrival"], 1212)
        self.assertEqual(pick["loadable_bags"], 34)
        self.assertIn("多 8 袋", pick["reason"])
        self.assertIn("2 袋", pick["reason"])  # 明确交代救不下的那 2 袋

    def test_earlier_slot_wins_a_tie(self):
        evaluated = [
            {"arrival": 1200, "label": "20:00", "loadable_bags": 30, "expiring_within_10_min": 2},
            {"arrival": 1212, "label": "20:12", "loadable_bags": 30, "expiring_within_10_min": 0},
        ]
        self.assertEqual(choose_slot(evaluated)["arrival"], 1200)

    def test_splitting_a_batch_across_windows_never_moves_the_totals(self):
        compact = [window("ONE", 1200, 1230, capacity=24)]
        split = [window(f"S{i}", 1200, 1230) for i in range(24)]
        keys = ("loadable_bags", "expiring_within_10_min")
        for arrival in SLOTS:
            compact_totals = slot_totals(compact, "west-street", arrival)
            split_totals = slot_totals(split, "west-street", arrival)
            self.assertEqual({key: compact_totals[key] for key in keys},
                             {key: split_totals[key] for key in keys})
