# 流动天文台望远镜对焦

洄星科普车两人观测组的纯后端工作流。每站架好三脚架后先在不同镜筒温度、仰角和滤镜下做参考星扫描。按上一站刻度易跑焦，全量扫描又挤占观众时段，车队需要知道哪些测况已有邻近历史。向开场值班员交接初始对焦刻度、参考星扫描误差和必须完整扫焦的测况。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18277/healthz
curl --fail http://127.0.0.1:18277/api/workflow
```

直接访问 API 使用端口 19277，通过网关使用 18277，PostgreSQL 映射至 17777。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `field-scopes-focus-31.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-telescope-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/reference-star-scans` 定位 `field-scopes-focus-31.csv`。自有批次通过 `POST /api/reference-star-scans` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 距离加权近邻回归 指标 `focus_holdout_mae`。门槛为 ≤ 24，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18277/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-telescope-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 巡展多站断网交接

巡展借邻站参考星，原始扫描留在各站。开算时先锁定各站批次（`batch_id`、`batch_sha256`）与测况范围（`condition_range`）。在线站上报本站实扫，缺站只外带其锁定批次的测况范围，扫描不出站。

- 近邻数 `parameters.neighbors` 与测距刻度（`backend/src/domain/algorithm.py` 的 `STEP_SCALES`）在交接与合库间完全共用，二者调用同一个估计器 `src/domain/federation/estimator.py`。
- 每个待估星位先要求在线库凑够 k 个实扫近邻；再由 `partition.py` 计算各缺站范围到该星位的距离下界。只有当每个缺站的下界都不小于在线第 k 近邻距离、可证明缺站数据不会改变近邻集合时才交接，否则进入 `deferred`，等断网恢复后用原批次合并。
- 交接刻度（`focus_steps`、`preset_step`）与复扫判定（`review`）与合库逐项一致；恢复合并在 `recover` 中对账，任何不一致都会进入 `mismatch_ids` 而非静默覆盖。

| 接口 | 说明 |
|---|---|
| `POST /api/federation/handoffs` | 锁定快照并签发交接计划。必须带 `Idempotency-Key`，补报重试复用同一条记录，不重复发交接。 |
| `GET /api/federation/handoffs` | 列出交接，可用 `tour_id` 过滤、`limit`/`offset` 分页。 |
| `GET /api/federation/handoffs/{id}` | 回读锁定的各站批次/测况范围、交接与延后计划、恢复结果。 |
| `POST /api/federation/handoffs/{id}/recover` | 各站回在线后用原批次合并复算并对账；重复恢复回读既有结果。 |
| `GET /api/federation/handoffs/{id}/positions/{scan_id}/lineage` | 回读单个星位用到的站、近邻来源（来源、距离、刻度）与当时每个缺站的判定依据。 |
| `POST /api/federation/handoffs/merge-preview` | 只读合库预览，不落库、不发交接，用于核对口径。 |

计划内每个交接星位都带 `neighbors`（近邻 `scan_id`、`station_id`、`distance`、`focus_steps`）与 `missing_station_evidence`（缺站批次、测况范围、距离下界 `lower_bound_distance`、在线第 k 近邻距离 `kth_neighbor_distance` 与 `rules_out` 结论）。延后星位给出 `reason` 与 `blocking_stations`。领域逻辑见 `backend/src/domain/federation/`，测试见 `backend/tests/`。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/focus-adjustments` 发布流动天文台望远镜对焦的交接结果，主字段为 `focus_steps`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。
按 `review` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `tube_c` | -20–40 |
| `elevation_deg` | 10–89 |
| `filter_index` | 0–2 |
| `best_focus_steps` | 0–6000 |
| `observed` | 0–1 |

调优字段为 `neighbors`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
