# LAB-005H-05：PostgreSQL 多实例队列与交付可观测性

## 1. 目标

将 GitHub Webhook 事件从单进程 SQLite 队列升级为可被多个 Worker 进程安全消费的 PostgreSQL 队列，并提供受保护的租户级队列指标。

新增模块：
- lab_app/agent/postgres_state_store.py：PostgresStateStore 与 PostgresGitHubWebhookQueue。
- tests/test_postgres_webhook_queue.py：真实 PostgreSQL 并发领取集成测试。
- GitHubDeliveryRuntime.metrics_snapshot()：租户队列状态快照。
- GET /admin/github-delivery/metrics：仅在服务端注入 admin_authorizer 后挂载。

## 2. 数据存储

PostgresStateStore 与 SQLiteStateStore 保持相同的基础接口：put/get/list/delete/get_by_idempotency_key。PostgreSQL 使用 JSONB 保存 payload，并以租户、namespace、record_id 复合主键隔离数据。

幂等记录使用独立唯一约束。冲突时必须确认幂等键仍绑定到同一个 record_id；不能静默接受冲突。

## 3. 多 Worker 原子领取

PostgresGitHubWebhookQueue 使用事务与 SELECT ... FOR UPDATE SKIP LOCKED 领取事件：
1. 只选择当前租户的 queued/retry 到期事件，或 lease 已过期的 processing 事件。
2. 对选中记录加行锁；其他 Worker 跳过该行。
3. 同一事务内增加 attempts、设置 worker_id 和 lease_until。
4. Worker 完成后必须由相同租户和 worker_id acknowledge 或 retry。
5. 超过 max_attempts 的事件进入 dead_letter。

队列语义为至少一次投递。业务 Handler 仍必须按 delivery_id 或业务资源键实现幂等，不能依赖队列实现 exactly-once。

## 4. Runtime 选择

GitHubDeliveryRuntime 根据注入的 state_store 能力选择 Queue：
- SQLiteStateStore：原 GitHubWebhookQueue，仅适用于本地开发、单实例教学。
- PostgresStateStore：PostgresGitHubWebhookQueue，使用 PostgreSQL 原子领取，可运行多进程 Worker。

PostgreSQL 连接通过服务端 bootstrap 注入 DSN 创建 PostgresStateStore。DSN 必须来自 Secret Manager / 安全配置，不允许写入仓库、日志或用户请求。

## 5. 可观测性

metrics_snapshot() 返回 worker_running 与各租户队列计数。PostgreSQL 指标包含 queued、retry、processing、dead_letter、processed 和 oldest_pending_seconds。

管理指标路由默认不挂载。只有服务端显式传入 admin_authorizer 依赖时，才注册 GET /admin/github-delivery/metrics。该依赖必须验证管理员身份与交付管理权限；不要传入无认证的空函数。

建议后续接入 Prometheus / OpenTelemetry，指标至少包括：
- webhook_received_total / webhook_duplicate_total / webhook_rejected_total
- queue_depth{status} / queue_oldest_pending_seconds
- webhook_handler_duration_seconds / webhook_handler_failures_total
- webhook_retry_total / webhook_dead_letter_total
- worker_running / worker_last_heartbeat_timestamp

不得把 repository secret、App Token、Webhook payload 原文或个人信息写入 metrics labels。

## 6. 安装与本地验证

安装 PostgreSQL 驱动：

    pip install -r requirements-github.txt

设置连接字符串：

    export DATABASE_URL='postgresql://...'

初始化：

    from lab_app.agent.postgres_state_store import PostgresStateStore
    store = PostgresStateStore(DATABASE_URL)

接入 Runtime 时，将该 store 传入 install_github_delivery_runtime。实际应用应从 Secret Manager 读取 DSN，并为连接配置 TLS、连接池、最小数据库权限与备份策略。

## 7. 自动化集成测试

GitHub Actions test job 使用 PostgreSQL 16 服务容器，并设置 LAB_TEST_POSTGRES_DSN。测试覆盖：
- 两个并发 Worker 只能有一个领取同一事件。
- acknowledge 后状态和租户指标正确。
- retry 达到预算后进入 dead_letter。
- 租户隔离与幂等记录。
- Runtime metrics endpoint 必须显式注入管理员依赖。

本地运行：

    LAB_TEST_POSTGRES_DSN='postgresql://lab:password@localhost:5432/lab_test' python -m unittest discover -s tests -p 'test_postgres_webhook_queue.py' -v
    python -m unittest discover -s tests -p 'test_github_delivery_runtime.py' -v

## 8. 生产限制与后续任务

- 当前连接通过 psycopg 单连接/短事务方式实现；高并发生产部署应增加连接池、连接数预算与超时配置。
- SQLite 和 PostgreSQL 使用不同数据库结构；切换后需通过明确的数据迁移工具迁移历史事件，不能直接复用 SQLite 文件。
- 当前 metrics 是受保护的 JSON 快照，不是 Prometheus exporter，也没有长期时序存储。
- 当前 worker_running 是本进程视角；跨实例 Worker 心跳和失联检测仍需独立 heartbeat 表/服务。
- 需增加 dead-letter 管理、按权限重放、清理保留策略、审计日志和告警。
- 生产环境应使用 TLS PostgreSQL、最小权限数据库角色、备份恢复演练与连接池。

不得把本阶段的单元测试或 PostgreSQL CI 容器等同于生产环境部署验收。