# LAB-005H-06：Worker 心跳、Dead Letter 管理与审计重放

## 1. 目标

补齐多实例交付运行时的基础运维闭环：Worker 心跳、失联识别、Dead Letter 查询、受控重放和运行状态审计。

## 2. Worker 心跳

PostgresStateStore 新增 github_worker_heartbeats 表和以下接口：
- heartbeat_worker(worker_id, instance_id, status, metadata)：upsert 心跳。
- list_worker_heartbeats(stale_after_seconds)：查询 Worker 并标记超时 running Worker 为 offline。

GitHubDeliveryRuntime 在启动、运行轮询和停止时更新心跳。每个 runtime 实例具有独立 instance_id。当前 stale 状态由查询时计算，不将 offline 当作 Worker 主动上报的状态。

## 3. Dead Letter 管理

新增接口：
- list_dead_letter_events(tenant_id, limit)：按租户查询失败事件摘要及事件信封。
- replay_dead_letter_event(tenant_id, delivery_id, approved_by)：在事务行锁内检查状态，只允许 dead_letter 事件重放。

重放会将状态恢复为 queued、attempts 归零、清空 lease 和 last_error，并记录 replayed_at / replayed_by。原始 delivery_id 不变，因此仍保持同一 webhook 的幂等身份。重放不是自动执行；必须由有权限的人工操作触发。

注意：重放操作只证明请求者身份与审计字段被传入，真实 RBAC、租户授权、审批策略和不可篡改审计日志必须由宿主应用的 replay_authorizer 与审计系统实现。不能把任意可调用函数或静态测试身份直接用于生产。

## 4. 管理 API

仅当服务端显式注入 admin_authorizer 时挂载：
- GET /admin/github-delivery/metrics
- GET /admin/github-delivery/workers
- GET /admin/github-delivery/dead-letters/{tenant_id}

仅当服务端显式注入 replay_authorizer 时挂载：
- POST /admin/github-delivery/dead-letters/{tenant_id}/{delivery_id}/replay

replay_authorizer 必须返回包含 sub 或 user_id 的已认证主体；宿主应用还必须验证主体具有该 tenant 的 delivery:replay 权限。管理 API 默认不挂载，Webhook 公网 ingress 与管理面必须隔离。

## 5. 运行与安全要求

- PostgreSQL 使用最小权限角色；只有应用服务可更新队列与 heartbeat 表。
- 生产 DSN、Webhook Secret、GitHub App 私钥由 Secret Manager 注入。
- Worker 失联检测阈值需大于心跳间隔与调度抖动。
- Dead Letter 列表应按租户隔离并分页；禁止无边界导出完整 payload。
- 重放必须有审批人、原因、时间、租户、delivery_id 和结果审计。当前实现记录审批人和时间，宿主系统仍需记录原因与审计事件。
- Handler 按至少一次投递语义实现幂等；重放可能再次触发已部分完成的业务动作。
- 生产环境建议把原始 payload 摘要与必要字段分离存储，并实施保留期限和隐私清理策略。

## 6. 自动化验收

PostgreSQL CI 测试覆盖：
- 多 Worker 同一事件只被一方领取。
- Worker 心跳 running / stopped 状态更新。
- Dead Letter 查询。
- 重放后恢复 queued、attempts 重置并记录 replayed_by。
- 非 dead_letter 事件不能重放。
- 原有 PostgreSQL 队列、租户隔离和 Runtime 测试持续通过。

    python -m unittest discover -s tests -p 'test_postgres_webhook_queue.py' -v
    python -m unittest discover -s tests -p 'test_github_delivery_runtime.py' -v
    python -m unittest discover -s tests -v

## 7. 当前边界

- 心跳目前在 Worker 轮询循环中刷新，尚未拆分独立 heartbeat task；长时间阻塞的 Handler 可能导致心跳暂时过期。后续应采用独立 heartbeat task 或租约续期机制。
- Dead Letter API 返回当前事件 envelope；生产 UI 应默认隐藏 payload 中非必要字段。
- 尚未提供 Prometheus exporter、告警通知集成、审计原因字段、双人审批和重放速率限制。
- 当前仍未在目标生产环境部署 GitHub App、Webhook、PostgreSQL 与 Secret Manager。

本阶段通过代码和 CI 集成测试不代表生产环境部署完成。