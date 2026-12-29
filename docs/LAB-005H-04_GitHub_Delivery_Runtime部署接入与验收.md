# LAB-005H-04：GitHub Delivery Runtime 部署接入与验收

## 1. 目标与边界

本阶段把 GitHub Webhook HTTP ingress、签名验证、持久化队列、事件 Dispatcher 和后台 Worker 组合为可挂载的 FastAPI Runtime。

代码入口：
- lab_app/github_delivery_runtime.py
- install_github_delivery_runtime(app, ...)

本实验不会自动 push、merge、release 或 deploy。不要把当前 SQLite 单进程 Worker 当作多副本生产消息系统。

## 2. 服务端组装契约

服务端启动时由可信 bootstrap 显式注入：

| 参数 | 来源 | 安全要求 |
|---|---|---|
| state_store | 服务端持久化层 | 生产多副本建议 PostgreSQL |
| webhook_secret | Secret Manager | 运行时注入，不写入代码、日志或 DB |
| tenant_resolver | 仓库注册/租户授权服务 | 只允许已登记仓库映射到租户 |
| tenant_ids_provider | 租户注册服务 | 返回当前启用且允许消费 GitHub 事件的租户 |
| handlers | 服务端静态注册 | 仅注册可信函数，不允许由请求或 Agent 动态注入 |
| worker_id | 服务端运行实例 | 每个 worker 实例唯一 |

应用通过 FastAPI router lifecycle 启停后台 Worker。请勿将本实验的 GitHub Delivery Runtime 直接装入未经身份认证的公网 API；Webhook 路由是 GitHub 签名认证入口，不是通用管理 API。

## 3. GitHub App 与 Webhook 配置

### 3.1 GitHub App 最小权限

根据实际功能分别申请：
- Metadata：Read
- Contents：Read（仅需要核对仓库提交时）
- Pull requests：Read
- Commit statuses：Read
- Checks：Read
- Actions：Read（读取 workflow runs）
- Administration / Rules：仅由管理员按需授予读取 Branch Protection / Rulesets 的权限

不向 Coding Agent 暴露 App 私钥、JWT 或 Installation Token。写权限与读权限分离；本阶段不申请自动合并权限。

### 3.2 Webhook 订阅

订阅事件应与 ALLOWED_EVENTS 和已注册 Handler 一致。当前 allowlist 包含 PR、Review、Review Comment、Review Thread、Check Run、Check Suite、Status 和 Issue Comment。未实现 Handler 的事件不能伪装成已处理；Dispatcher 会进入 retry，达到上限后进入 dead letter。

Webhook URL：
    https://<your-domain>/webhooks/github

要求：
- TLS 1.2+；建议在 API Gateway 配置速率限制、来源监控和请求体上限。
- Webhook Secret 与 App Private Key 分开存储、轮换。
- 记录 GitHub Delivery ID、事件类型、仓库、处理状态和关联 trace ID；不记录完整敏感 payload。
- GitHub Webhook 可能重复、延迟或乱序；Handler 必须幂等，并以 GitHub 当前状态 reconciliation。

## 4. Handler 绑定规范

PR Handler 应由 create_pull_request_sync_handler 创建，并使用服务端可信的 ChangeManifest resolver。

Resolver 必须按 tenant + repository + PR 关联到当前有效的已审核 manifest，返回审核时的完整 40 位 Head SHA。不能直接把 webhook payload 的 head SHA 当作已审核 SHA。

当 manifest 不存在、PR 尚未关联或 resolver 暂时不可用时，Handler 应抛出可重试异常，不能 acknowledge。新 commit 到达后，Head SHA 不匹配必须重新采集测试证据、生成 manifest 并独立审核。

## 5. 单机与多副本部署

当前 Runtime 使用 SQLiteStateStore 和进程内 Worker 协调，适合教学、开发和单实例试点。

多副本部署前必须：
1. 将 webhook event store 迁移至 PostgreSQL。
2. 使用事务和行锁 / SKIP LOCKED 原子 claim，或迁移到 SQS、RabbitMQ、Redis Streams 等专用队列。
3. 将租约、重试次数、可见性超时、dead-letter 和幂等键迁移到共享存储。
4. 增加 worker 心跳、队列积压、重试率、dead-letter 告警。
5. 对 Handler 的外部副作用实施幂等键和 reconciliation。

不得仅通过增加 Uvicorn worker 数量来扩容当前 SQLite Worker。

## 6. 上线前检查清单

- [ ] GitHub App ID、Installation ID 与私钥由 Secret Manager 注入。
- [ ] Webhook Secret 与 App 私钥分离。
- [ ] GitHub App 只安装到批准的仓库。
- [ ] 仓库到租户映射来自服务端注册表。
- [ ] 租户轮询列表来自可信服务端提供者。
- [ ] 只注册已实现的业务 Handler。
- [ ] TLS、限流、请求体限制和密钥轮换已配置。
- [ ] Webhook 重放、重复、无效签名和超大 body 已验收。
- [ ] Worker 重启后可恢复队列，过期租约可重新领取。
- [ ] handler 失败可重试，超限进入 dead-letter。
- [ ] PR head SHA 漂移会阻断审批。
- [ ] Branch Protection / Required Checks 未能读取时显示 unknown 并 fail closed。
- [ ] 人工审批主体与代码作者分离。
- [ ] 未启用自动 merge / auto-merge / deploy。

## 7. 自动化验收

    python -m unittest discover -s tests -p 'test_github_webhook_api.py' -v
    python -m unittest discover -s tests -p 'test_github_webhook_queue.py' -v
    python -m unittest discover -s tests -p 'test_github_webhook_dispatcher.py' -v
    python -m unittest discover -s tests -p 'test_github_delivery_runtime.py' -v
    python -m unittest discover -s tests -p 'test_github_pr_event_handler.py' -v
    python -m unittest discover -s tests -p 'test_github_pr_policy.py' -v
    python -m unittest discover -s tests -v

Runtime 集成测试通过 FastAPI TestClient 发送 HTTP 请求，验证签名验收、入队、后台 Worker 消费、Handler 执行、acknowledge 和应用 shutdown。

## 8. 当前未完成的真实环境工作

- 在目标服务器/容器平台安装 Secret Manager 并注入 App 私钥和 Webhook Secret。
- 将本 Runtime 挂载到目标服务入口，并配置公网 HTTPS Webhook URL。
- 配置真实 tenant resolver、tenant registry 和 ChangeManifest resolver。
- 为 PR、Review、Check、Status 事件注册生产 Handler。
- 解决当前 GitHub App 读取 Branch Protection / Rulesets 的 403。
- 将 SQLite 队列升级为适合多副本的共享持久化队列。
- 配置 dead-letter 运维、告警和审计保留策略。

以上未完成项必须由实际部署环境和 GitHub App 管理员完成，不能以单元测试或 Fake Provider 结果替代。