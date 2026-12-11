"""收车单领域规则：跨窗口余量汇总、撤摊倒计时与到站时刻取舍。

时间一律用当日绝对分钟数（0–1440）。每个窗口只持有同一批次面包，
同一批货拆到几个窗口都不影响汇总结果，因为本模块始终对全店所有窗口求和，
而不是只数查询命中的那一部分窗口。
"""

DAY_MINUTES = 1440
COUNTDOWN_MINUTES = 10
WINDOW_ID = __import__("re").compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")


def _minute(value, name):
    if type(value) is not int or not 0 <= value < DAY_MINUTES:
        raise ValueError(f"{name} must be a same-day minute in 0..1439")
    return value


def _capacity(value):
    if type(value) is not int or not 0 <= value <= 100_000:
        raise ValueError("capacity must be a non-negative integer")
    return value


def _reserved(value, capacity):
    if type(value) is not int or not 0 <= value <= capacity:
        raise ValueError("reserved must stay within the window capacity")
    return value


def valid_window(row):
    """校验并归一化一个窗口记录，预约给居民的份数在此登记后先留出。"""
    if not isinstance(row, dict):
        raise ValueError("window must be an object")
    identity = row.get("id")
    if not isinstance(identity, str) or not WINDOW_ID.fullmatch(identity):
        raise ValueError("invalid window id")
    shop = row.get("shop")
    if not isinstance(shop, str) or not 1 <= len(shop.strip()) <= 120:
        raise ValueError("invalid window shop")
    batch = row.get("batch")
    if not isinstance(batch, str) or not 1 <= len(batch.strip()) <= 120:
        raise ValueError("invalid bread batch")
    available_at = _minute(row.get("available_at"), "available_at")
    withdraw_at = _minute(row.get("withdraw_at"), "withdraw_at")
    if not available_at < withdraw_at:
        raise ValueError("withdraw_at must be later than available_at")
    capacity = _capacity(row.get("capacity"))
    reserved = _reserved(row.get("reserved", 0), capacity)
    return {"id": identity, "shop": shop.strip(), "batch": batch.strip(),
            "available_at": available_at, "withdraw_at": withdraw_at,
            "capacity": capacity, "reserved": reserved}


def free_bags(window):
    return window["capacity"] - window["reserved"]


def is_loadable(window, arrival):
    """到站这一刻还能装：已开袋且尚未撤摊。撤摊正点的那一分钟已不算。"""
    return (window["available_at"] <= arrival < window["withdraw_at"]
            and free_bags(window) > 0)


def slot_totals(windows, shop, arrival):
    """全店口径的到站汇总：可装袋数 + 到站后十分钟内（含恰好十分钟）撤摊的袋数。

    预约给居民的份额在 free_bags 里已先留出；拿走/撤摊时间已经过了的窗口
    （withdraw_at <= arrival）直接排除，不再算进来。
    """
    arrival = _minute(arrival, "arrival")
    loadable = 0
    expiring = 0
    counted_windows = 0
    for row in windows:
        if row["shop"] != shop or not is_loadable(row, arrival):
            continue
        free = free_bags(row)
        loadable += free
        counted_windows += 1
        if arrival < row["withdraw_at"] <= arrival + COUNTDOWN_MINUTES:
            expiring += free
    return {"arrival": arrival, "loadable_bags": loadable,
            "expiring_within_10_min": expiring, "windows_counted": counted_windows}


def _reason(chosen, alternative):
    gain = chosen["loadable_bags"] - alternative["loadable_bags"]
    if gain > 0:
        reason = (f"{chosen['label']}到站全店可装 {chosen['loadable_bags']} 袋，"
                  f"比{alternative['label']}多 {gain} 袋，按“多装”优先选此时刻。")
    elif gain < 0:
        reason = (f"{chosen['label']}到站全店可装 {chosen['loadable_bags']} 袋，"
                  f"比{alternative['label']}少 {-gain} 袋，但十分钟内要撤摊的袋数更少。")
    else:
        reason = f"两个时刻都只能装 {chosen['loadable_bags']} 袋，选更早到站降低变数。"
    if alternative["expiring_within_10_min"] and chosen["arrival"] > alternative["arrival"]:
        reason += (f"代价：{alternative['label']}后十分钟内要撤的 "
                   f"{alternative['expiring_within_10_min']} 袋会先撤摊、救不下来；"
                   f"用这 {alternative['expiring_within_10_min']} 袋换多装的 {gain} 袋。")
    if chosen["expiring_within_10_min"]:
        reason += (f"到站后先装 {chosen['expiring_within_10_min']} 袋临撤面包"
                   "（十分钟内撤摊，含恰好十分钟）。")
    else:
        reason += "本时刻到站后十分钟内没有撤摊压力。"
    return reason


def choose_slot(evaluated):
    """在两个时刻之间定取舍。

    排序键：先比全店可装袋数（店长的首要目标是多装），平手时选更早到站，
    再用十分钟内撤摊袋数作说明。返回推荐项与另一选项的完整对照。
    """
    if not isinstance(evaluated, list) or len(evaluated) != 2:
        raise ValueError("a closeout sheet evaluates exactly two arrival slots")
    ordered = sorted(evaluated, key=lambda item: (-item["loadable_bags"], item["arrival"]))
    chosen, alternative = ordered
    return {"arrival": chosen["arrival"], "label": chosen["label"],
            "loadable_bags": chosen["loadable_bags"],
            "expiring_within_10_min": chosen["expiring_within_10_min"],
            "reason": _reason(chosen, alternative)}


def build_sheet(windows, shop, slots, keyword="收车"):
    """生成司机搜“收车”看到的收车单：两个时刻各自全店袋数 + 推荐到站时间。"""
    windows = [valid_window(row) for row in windows]
    if len({row["id"] for row in windows}) != len(windows):
        raise ValueError("window id must be unique")
    if not isinstance(slots, list) or len(slots) != 2 or slots[0] >= slots[1]:
        raise ValueError("slots must be two strictly increasing arrival minutes")
    evaluated = []
    for arrival in slots:
        item = slot_totals(windows, shop, arrival)
        item["label"] = f"{arrival // 60:02d}:{arrival % 60:02d}"
        evaluated.append(item)
    recommendation = choose_slot(evaluated)
    return {"keyword": keyword, "shop": shop, "slots": evaluated,
            "recommendation": recommendation,
            "rules": {"reservation": "预约给居民的袋数已先留出，不计入可装袋数",
                      "withdrawn": "撤摊正点及以后不再计入可装袋数",
                      "countdown": "撤摊时间落在(到站, 到站+10]区间内的可装袋计入临撤袋数",
                      "scope": "始终汇总全店所有窗口，拆窗口不改变两项袋数"}}
