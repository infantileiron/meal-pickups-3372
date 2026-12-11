"""收车单存储：版本化的全店窗口余量、CAS 换版与幂等预约。

每个门店有一条 closeout_live 指针指向当前生效版本。换版整体复制新名册，
失败（expected_version 不匹配）时旧版本和旧收车单原样保留。预约写在当前
版本上，同一 idempotency key 的重试读回旧响应，不会重复扣袋。
"""
from app.domain import closeout
from app.errors import BusinessError, Conflict, Missing
from app.jsoncodec import digest, dump, integer, load, object_value, text


def _slots(slots):
    if not isinstance(slots, list) or len(slots) != 2:
        raise BusinessError("slots must list exactly two arrival minutes")
    minutes = [integer(value, "slot minute", 0, 1439) for value in slots]
    if minutes[0] >= minutes[1]:
        raise BusinessError("slots must be strictly increasing")
    return minutes


def live_version(db, shop):
    row = db.execute("SELECT version FROM closeout_live WHERE shop=?", (shop,)).fetchone()
    return row["version"] if row else None


def require_live(db, shop, expected=None):
    current = live_version(db, shop)
    if current is None:
        raise Missing("No closeout roster has been published for this shop")
    if expected is not None and current != integer(expected, "expected_version", 1):
        raise Conflict("Closeout roster changed", details={"version": current})
    return current


def _roster_rows(db, version, shop):
    return [dict(row) for row in db.execute(
        "SELECT window_id AS id, shop, batch, available_at, withdraw_at, capacity, reserved "
        "FROM closeout_roster WHERE version=? AND shop=? ORDER BY window_id", (version, shop))]


def load_roster(db, shop, version=None):
    version = require_live(db, shop) if version is None else integer(version, "version", 1)
    rows = _roster_rows(db, version, shop)
    if not rows:
        raise Missing("Closeout roster version does not exist")
    return version, rows


def replace_roster(db, shop, payload, actor):
    """换版：expected_version 必须匹配当前生效版，否则整笔失败、旧版保留。"""
    body = object_value(payload, "closeout payload")
    shop = text(shop, "shop", 120)
    expected = integer(body["expected_version"], "expected_version", 0) if body.get("expected_version") is not None else 0
    current = live_version(db, shop)
    if expected != (current or 0):
        raise Conflict("Expected version is not live",
                       details={"expected": expected, "live_version": current or 0})
    windows = body.get("windows")
    if not isinstance(windows, list) or not 1 <= len(windows) <= 5000:
        raise BusinessError("Supply between 1 and 5000 windows")
    normalized = [closeout.valid_window(row) for row in windows]
    ids = [row["id"] for row in normalized]
    if len(set(ids)) != len(ids):
        raise BusinessError("window id must be unique across the roster")
    if any(row["shop"] != shop for row in normalized):
        raise BusinessError("every window must belong to the roster shop")
    slots = _slots(body.get("slots"))
    reason = text(body.get("reason", "replace"), "reason", 200)
    signature = digest([[row["id"], row["available_at"], row["withdraw_at"],
                         row["capacity"], row["reserved"]] for row in normalized] + [slots])
    version = db.execute(
        "INSERT INTO closeout_versions(shop,slots,digest,reason,actor) VALUES (?,?,?,?,?)",
        (shop, dump(slots), signature, reason, actor)).lastrowid
    db.executemany(
        "INSERT INTO closeout_roster(version,shop,window_id,batch,available_at,withdraw_at,capacity,reserved) "
        "VALUES (?,?,?,?,?,?,?,?)",
        [(version, shop, row["id"], row["batch"], row["available_at"], row["withdraw_at"],
          row["capacity"], row["reserved"]) for row in normalized])
    db.execute("INSERT INTO closeout_live(shop,version) VALUES (?,?) "
               "ON CONFLICT(shop) DO UPDATE SET version=excluded.version", (shop, version))
    return {"shop": shop, "version": version, "windows": len(normalized), "slots": slots,
            "replaced": current}


def reserve(db, shop, payload, actor, key):
    """在生效版本上为居民预约扣袋；同 key 重试幂等，绝不重复扣。"""
    body = object_value(payload, "reservation payload")
    shop = text(shop, "shop", 120)
    key = text(key, "idempotency key", 96)
    current = require_live(db, shop)
    saved = db.execute(
        "SELECT fingerprint,response FROM closeout_requests WHERE shop=? AND actor=? AND key=?",
        (shop, actor, key)).fetchone()
    fingerprint = digest(body)
    if saved is not None:
        if saved["fingerprint"] != fingerprint:
            raise Conflict("Idempotency key belongs to different content")
        return {**load(saved["response"]), "replayed": True}
    window_id = text(body.get("window_id"), "window_id", 80)
    quantity = integer(body.get("quantity"), "quantity", 1, 100_000)
    arrival = integer(body.get("arrival_minute"), "arrival_minute", 0, 1439)
    row = db.execute("SELECT * FROM closeout_roster WHERE version=? AND shop=? AND window_id=?",
                     (current, shop, window_id)).fetchone()
    if row is None:
        raise Missing("Window is not part of the live closeout roster")
    if not (row["available_at"] <= arrival < row["withdraw_at"]):
        raise BusinessError("Window has already withdrawn or is not yet available at arrival")
    if row["capacity"] - row["reserved"] < quantity:
        raise BusinessError("Not enough free bags after resident reservations")
    db.execute("UPDATE closeout_roster SET reserved=reserved+? WHERE version=? AND shop=? AND window_id=?",
               (quantity, current, shop, window_id))
    response = {"shop": shop, "version": current, "window_id": window_id,
                "quantity": quantity, "reserved_total": row["reserved"] + quantity, "replayed": False}
    db.execute("INSERT INTO closeout_requests(shop,actor,key,fingerprint,response) VALUES (?,?,?,?,?)",
               (shop, actor, key, fingerprint, dump(response)))
    return response


def closeout_sheet(db, shop):
    """按当前生效版的同一版余量，给两个时刻同时出单。"""
    version, rows = load_roster(db, shop)
    meta = db.execute("SELECT slots FROM closeout_versions WHERE version=?", (version,)).fetchone()
    sheet = closeout.build_sheet(rows, shop, load(meta["slots"]))
    return {"version": version, **sheet}


def versions(db, shop):
    return [{"version": row["version"], "reason": row["reason"], "actor": row["actor"],
             "created": row["created"], "digest": row["digest"]}
            for row in db.execute(
                "SELECT version,reason,actor,created,digest FROM closeout_versions "
                "WHERE shop=? ORDER BY version DESC LIMIT 100", (shop,))]
