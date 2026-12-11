"""西街面包房收车场景的固定口径与 1200 窗口名册。

晚间批次（题目口径，每窗口一袋，窗口数 == 袋数）：
- WS-EARLY-A：20:00 可装、20:10 撤摊，2 袋（2 个窗口）
- WS-EVENING：20:00 可装、20:30 撤摊，24 袋（24 个窗口）
- WS-LATE：20:12 烤好、20:35 撤摊，10 袋（10 个窗口）

另外 1164 个窗口是白天批次，20:00 前已撤摊，晚上收车时一律不计入；
它们的存在保证汇总必须扫全店 1200 个窗口，而不是只数查询命中的那几个。
"""

WEST_STREET = "west-street"
# 20:00 == 1200，20:12 == 1212，撤摊点 1210 / 1230 / 1235
SLOTS = [1200, 1212]

EVENING_BATCHES = (
    {"batch": "WS-EARLY-A", "bags": 2, "available_at": 1200, "withdraw_at": 1210},
    {"batch": "WS-EVENING", "bags": 24, "available_at": 1200, "withdraw_at": 1230},
    {"batch": "WS-LATE", "bags": 10, "available_at": 1212, "withdraw_at": 1235},
)
DAYTIME_WINDOWS = 1164
TOTAL_WINDOWS = DAYTIME_WINDOWS + sum(item["bags"] for item in EVENING_BATCHES)  # 1200


def west_street_roster():
    """返回 1200 个窗口；晚间 36 袋拆到 36 个窗口，每窗口恰好一袋。"""
    windows = []
    for entry in EVENING_BATCHES:
        for index in range(entry["bags"]):
            windows.append({"id": f"{entry['batch']}-W{index + 1:02d}", "shop": WEST_STREET,
                            "batch": entry["batch"], "available_at": entry["available_at"],
                            "withdraw_at": entry["withdraw_at"], "capacity": 1, "reserved": 0})
    for index in range(DAYTIME_WINDOWS):
        windows.append({"id": f"WS-DAY-W{index + 1:04d}", "shop": WEST_STREET,
                        "batch": "WS-DAYTIME", "available_at": 540,
                        "withdraw_at": 1140, "capacity": 1, "reserved": 0})
    assert len(windows) == TOTAL_WINDOWS
    return windows


def west_street_payload(reason="seed"):
    return {"expected_version": 0, "reason": reason, "slots": SLOTS,
            "windows": west_street_roster()}


# 期望的收车单口径，供测试与司机端报告共同引用。
EXPECTED_SHEET = {
    1200: {"loadable_bags": 26, "expiring_within_10_min": 2},
    1212: {"loadable_bags": 34, "expiring_within_10_min": 0},
}
