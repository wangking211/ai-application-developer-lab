# LAB-005H-07：独立心跳、租约续期、Prometheus 与保留策略

## 1. 目标

完成交付 Runtime 的基础生产可观测性：将 Worker 心跳与任务轮询解耦，长任务期间持续续租；提供 Prometheus 指标、告警回调和有边界的数据清理接口。

## 2. 独立 Worker Heartbeat

GitHubDeliveryRuntime 启动两个独立任务：
- dispatcher task：领取并执行 Webhook 事件。
- heartbeat task：周期性写入 Worker 心跳并续期该 Worker 正在处理的事件租约。

默认 heartbeat_interval_seconds=10、lease_seconds=60。配置校验要求 lease_seconds 大于 heartbeat_interval_seconds 的两倍。Heartbeat task 通过 asyncio.to_thread 执行数据库操作，不阻塞事件循环。

PostgresStateStore.renew_worker_leases(worker_id, lease_seconds) 只续期该 worker 当前 processing 状态的事件。Worker 崩溃后 heartbeat 停止，租约到期后事件可被其他 Worker 重新领取。

注意：租约续期只能降低长任务被重复领取的概率，不能提供 exactly-once。若旧 Worker 在失去租约后仍继续执行外部副作用，业务 Handler 必须实现幂等键、下游 fencing token 或 reconciliation。长时间阻塞且无法取消的线程可能在 shutdown 后继续运行，生产 Handler 应设置自身超时。

## 3. Prometheus 指标

PostgresStateStore.prometheus_metrics() 输出 Prometheus text exposition：
- github_delivery_workers{state=...}：Worker running / stopping / stopped / offline 数量。
- github_delivery_queue_events{tenant_id=...,state=...}：队列状态数量。

宿主应用显式注入 admin_authorizer 后挂载：
- GET /admin/github-delivery/metrics/prometheus

该路由使用认证依赖，不默认暴露公网。Prometheus scrape 需要由宿主应用配置 service account / bearer token，并限制网络来源。Tenant label 可能造成高基数；大型租户环境应改为按队列状态汇总或使用受控 tenant allowlist。

## 4. 告警回调

可在 install_github_delivery_runtime 注入 alert_handler(payload)。当前内置触发条件：
- dead_letter_present：租户存在 Dead Letter。
- queue_backlog_high：queued + retry 达到 100。

同一 tenant + alert_type 默认 300 秒冷却。回调应快速、幂等；推荐将消息写入外部告警队列，再由独立通知服务发送飞书、钉钉或邮件。不要在回调中同步执行耗时通知请求。回调异常只记录安全错误日志，不应阻断 Worker。

## 5. 保留策略

PostgresStateStore.cleanup_processed_events(older_than_days, limit) 只清理超过保留期限的 processed 事件，并通过批量上限与 SKIP LOCKED 避免长事务阻塞。queued、retry、processing、dead_letter 不会被该方法清理。

该方法目前是显式调用接口，不会自动定时执行。生产环境必须由受控 scheduler 调用，并先确认审计、合规和排障所需保留期限；建议先归档必要的非敏感摘要，再清理原始事件记录。删除 state_records 会通过外键级联删除关联幂等记录，因此 webhook 去重窗口也会随保留期结束。

## 6. 自动化验收

新增 PostgreSQL 集成覆盖：
- 两个 Worker 并发领取同一事件仅一方成功。
- 活跃 Worker 可续期其拥有的事件租约，其他 Worker 无法续期。
- Prometheus 输出包含 Worker 和队列指标且使用正确换行。
- 清理操作只删除超期 processed 事件，并受 limit 限制。
- Runtime 独立 heartbeat loop 周期性写心跳和续租。

    python -m unittest discover -s tests -p 'test_postgres_webhook_queue.py' -v
    python -m unittest discover -s tests -p 'test_github_delivery_runtime.py' -v
    python -m unittest discover -s tests -v

## 7. 生产部署注意事项

- GitHub Delivery Runtime 仍需在目标服务挂载，注入真实 Secret Manager、租户注册表、GitHub App 和 PostgreSQL DSN。
- 当前数据库访问为短连接模式；高并发部署前应增加连接池和连接数预算。
- Prometheus endpoint 需由宿主应用提供真实身份认证与网络访问控制。
- 告警回调当前是同步函数在线程中调用；生产建议接入独立通知队列。
- Retention 当前没有自动 scheduler；不得在没有保留策略审批时定期删除事件。
- 必须对长任务外部副作用做幂等处理；续租不是 exactly-once 保障。

CI 通过仅代表自动化测试通过，不代表生产环境配置和上线验收完成。