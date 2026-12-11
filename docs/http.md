# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |
| GET | /v1/closeout | shop（默认 west-street）与 keyword，司机须传 keyword=收车 |
| GET | /v1/closeout/versions | shop，查看收车名册换版历史（editor 起） |
| POST | /v1/closeout/reserve | shop 与 reservation{window_id,quantity,arrival_minute}，居民预约扣袋（editor 起，需 Idempotency-Key） |
| POST | /v1/closeout/replace | shop 与 roster{expected_version,slots,windows}，CAS 换版（publisher） |

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。

## 西街收车单口径

司机搜“收车”（`GET /v1/closeout?keyword=收车`）看到一张收车单，包含两个候选到站时刻各自的全店可装袋数、
到站后十分钟内（含恰好十分钟）撤摊的袋数，以及推荐到站时间和取舍理由。

- 汇总始终扫描该店当前生效版的全部窗口；同一批面包拆到几个窗口都不改变两项袋数。
  只查询部分窗口会得到偏小的错误口径（例如 24 袋拆开后只数得出 8 袋），系统不采用这种算法。
- 预约给居民的份数先留出，不计入可装袋数；撤摊正点及以后（`withdraw_at <= 到站分钟`）不再计入。
- 两个时刻按同一版余量出单。居民预约走 `/v1/closeout/reserve`，在生效版上扣袋，不产生新版本，
  同一 Idempotency-Key 的并发重试共享一次扣减。
- 换版走 `/v1/closeout/replace`：`expected_version` 必须等于当前生效版，否则整笔 409 失败、
  旧版收车单原样保留；换版成功后再查收车单即按新余量派车。
- 西街名册固定 1200 个窗口：晚间 36 袋拆到 36 个窗口（20:00 的 2+24 袋、20:12 新烤的 10 袋），
  其余 1164 个白天窗口在 20:00 前已撤摊，晚间收车不计入。
