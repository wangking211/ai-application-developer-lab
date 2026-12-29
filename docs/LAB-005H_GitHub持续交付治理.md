# LAB-005H：GitHub 持续交付治理与状态同步

**前置实验：LAB-005E 至 LAB-005G｜建议学时：6—8 学时**

## 1. 本阶段目标

从 Draft PR 创建扩展到可恢复的交付记录、PR 状态同步、独立审核、Review Thread 与 CI 状态聚合。所有 GitHub 读取操作通过最小权限 GitHub App installation context 执行；本阶段不自动 push、merge、release 或 deploy。

## 2. 已实现模块

### 2.1 SQLiteStateStore（state_store.py）
- SQLite WAL 模式。
- tenant_id + namespace + record_id 复合主键。
- tenant-scoped get/list/delete。
- JSON payload 大小上限 2 MiB。
- idempotency key 唯一约束。
- 跨 Store 实例重启后可恢复记录。
- 不保存 token、密钥或环境变量。

当前已接入 RepositoryRegistration、WorkspaceRecord、QualityEvidence、RepairProposal、修复预算计数、ChangeManifest、DeliveryReview、GitHub handoff 与 PR snapshot。各 Manager 通过可选 state_store 参数启用持久化；未注入时仍使用内存模式。生产部署还需加密存储卷、备份/恢复、迁移版本、审计日志和跨进程业务事务策略。

### 2.2 GitHubHandoffManager 持久化
可选注入 SQLiteStateStore；保存 handoff 结果，并在重启后通过 tenant + manifest idempotency key 恢复既有记录。注意：SQLite 幂等索引在外部 PR 创建之后写入，因此还不能完全消除“GitHub 创建成功、应用落库前崩溃”的重复创建窗口。生产应采用持久化的 pending 状态、外部请求关联标识与 PR reconciliation。

### 2.3 GitHubWebhookIngress（github_webhook.py）
- 校验 GitHub `X-Hub-Signature-256` 的 HMAC-SHA256 签名，使用常量时间比较。
- 限制请求体最大 1 MiB。
- 校验 `X-GitHub-Delivery` UUID 与事件 allowlist。
- 解析仓库 full_name，并通过可信 tenant_resolver 映射租户；不信任 payload 中的租户或角色字段。
- 只持久化最小事件信封、payload SHA-256 与 queued 状态，不保存完整 webhook body。
- 通过 SQLite 幂等键去重；相同 delivery ID 不同 payload 将拒绝。
- 当前仅负责验签和入队，不执行 PR 修改、代码执行或合并。

生产部署还应在 API Gateway 配置 TLS、请求速率限制、secret 轮换和来源监控；GitHub webhook 本身不保证事件按顺序到达，消费者必须按事件时间与当前 GitHub 状态进行 reconciliation。

### 2.4 GitHubAppReadProvider（github_app_provider.py）
- 使用可信服务端注入的 installation token supplier。
- REST：读取 PR、reviews、commit statuses、Actions workflow runs。
- GraphQL：分页读取 PR review threads。
- 对 token 缺失、API 非 2xx、超大响应、非法 SHA 和仓库标识进行 fail-closed 处理。
- HTTP transport 可注入，便于 Fake Provider 测试；生产默认使用标准库 HTTPS transport。
- 配套 `github_app_auth.py`：通过服务端注入的 private-key provider 生成 RS256 App JWT，并交换 installation access token。
- Token 仅在进程内缓存，临近过期自动刷新；不写入 SQLite、日志或 Agent 参数。
- 私钥必须由部署环境 Secret Manager 注入；`requirements-github.txt` 为可选认证依赖。

真实 GitHub 连接器对本仓库的 branch protection API 返回 HTTP 403（Resource not accessible by integration）。因此当前连接身份不能读取 classic branch protection；此状态必须显示 unknown，不能推断分支保护已开启或关闭。需要管理员调整 GitHub App 权限/安装授权，或由管理员提供受控的 ruleset 配置导出。不要尝试通过提高 Agent 权限绕过。

### 2.5 GitHubWebhookQueue（github_webhook_queue.py）
- 对验签后入库的事件提供持久化 claim / acknowledge / retry。
- worker lease 防止同一进程内重复领取。
- 指数退避与最大尝试次数，超限进入 dead_letter。
- worker_id 所有权校验。
- 当前是单 worker process 协调原型；多实例生产部署需 PostgreSQL 行锁或专用消息队列，不能依赖 SQLite 的进程内锁。

### 2.6 GitHub Delivery Runtime（github_delivery_runtime.py）
- 提供 `install_github_delivery_runtime(app, ...)` 组合入口，将 HTTP Router、Webhook Ingress、持久化 Queue 与 Dispatcher 组装到 FastAPI 应用。
- 应用 startup 自动启动后台 worker，shutdown 停止并回收 worker。
- 租户轮询列表由可信 `tenant_ids_provider` 注入；租户映射由可信 `tenant_resolver` 注入；业务 handler 由服务端代码显式注册。
- 不从环境请求、Webhook payload 或 Agent 输入读取 secret、租户列表或 handler。
- 当前 worker 适用于单进程教学/小规模部署；多实例生产必须迁移到 PostgreSQL 行锁或专用队列，避免 SQLite 进程内锁的协调限制。

### 2.7 FastAPI Webhook HTTP Router（github_webhook_api.py）
- 提供 `POST /webhooks/github` 路由工厂，接入已配置的 GitHubWebhookIngress。
- 从原始请求流读取 body，超过 1 MiB 立即返回 413。
- 读取 GitHub 标准签名、Delivery ID 和 Event headers。
- 无效签名返回 403，格式或事件错误返回 400，内部故障返回通用 503。
- Router 不负责创建 secret、租户映射或授权；由服务端 bootstrap 注入。

### 2.8 GitHubWebhookDispatcher（github_webhook_dispatcher.py）
- 将已验签并入队的事件交给可信应用层注入的 handler。
- 成功后 acknowledge；handler 抛错或返回 False 时进入 retry。
- 未注册的事件不会被静默确认，会进入重试并最终死信。
- 不从 webhook payload 读取租户授权或角色，不执行任意命令。
- handler 应实现自身幂等，并对事件顺序与 GitHub 当前状态做 reconciliation。

### 2.9 GitHubPullRequestSyncManager（github_sync.py）
只读同步：
- PR 状态、Draft/Merged 状态。
- Base / Head branch 与 SHA。
- Head SHA 是否仍匹配已审核 manifest。
- Review 状态（按 reviewer 最新提交记录聚合）。
- 未解决 Review Threads 数量。
- Commit Status 和 Actions Workflow Runs。
- CI 状态聚合：passed / pending / failed / unknown。
- 快照持久化，支持跨进程恢复与租户隔离。

状态规则：
- 任一失败检查优先显示 failed。
- 仍有运行中检查显示 pending。
- 全部已知检查均成功才显示 passed。
- 没有检查数据显示 unknown，绝不默认通过。
- Changes Requested 优先于 Approved。
- Head SHA 漂移时 head_matches_reviewed_manifest=false，必须重新评审。

## 3. 当前 GitHub App 连接配置

目标仓库：`wangking211/ai-application-developer-lab`。
默认分支：`main`。

GitHub App 已安装并可访问该仓库，具备 repository read/write/admin 等连接权限，且订阅 pull_request、pull_request_review、pull_request_review_comment、pull_request_review_thread、check_run、check_suite、status 等事件。

应用应进一步采用按仓库最小权限授权；不要把 App installation token 交给 Coding Agent。权限读取与写入应分别封装，PR 状态同步模块只需要只读权限。

### 2.10 PR Event Handler（github_pr_event_handler.py）
- 将已验签的 pull_request 事件交给 PR Sync Manager。
- reviewed head SHA 必须从可信 ChangeManifest resolver 获取，不能信任 webhook payload 的 head SHA 作为已审核 SHA。
- manifest 尚不可用时保留重试，不确认事件成功。

### 2.11 PR Readiness Policy（github_pr_policy.py）
- 综合 PR open/draft/merged、manifest head SHA、未解决 review threads、最新 reviewer 决策、必需审批人数与 required status checks。
- Branch protection 未能读取、必需规则缺失、必需检查未成功时一律 blocked。
- 只输出 `ready_for_human_approval` 或 `blocked`；不执行自动合并。

## 4. Provider 接口

`GitHubReadProvider` 要求可信适配器提供：
- `fetch_pr(repository, pr_number)`
- `list_reviews(repository, pr_number)`
- `list_review_threads(repository, pr_number)`
- `get_commit_status(repository, commit_sha)`
- `list_workflow_runs(repository, commit_sha)`

真实 GitHub App REST/GraphQL Provider、Installation Token provider、Webhook HTTP Router、持久化队列和可注入 Dispatcher 已有代码实现。仍需在目标部署环境完成 Secret Manager、repository->tenant resolver、真实业务 handlers 与应用路由挂载。

## 5. 测试

    python -m unittest discover -s tests -p 'test_state_store.py' -v
    python -m unittest discover -s tests -p 'test_github_sync.py' -v
    python -m unittest discover -s tests -p 'test_lab005_persistence.py' -v
    python -m unittest discover -s tests -p 'test_github_webhook.py' -v
    python -m unittest discover -s tests -p 'test_github_app_provider.py' -v
    python -m unittest discover -s tests -p 'test_github_webhook_queue.py' -v
    python -m unittest discover -s tests -p 'test_github_webhook_api.py' -v
    python -m unittest discover -s tests -p 'test_github_app_auth.py' -v
    python -m unittest discover -s tests -p 'test_github_pr_policy.py' -v
    python -m unittest discover -s tests -p 'test_github_delivery_runtime.py' -v
    python -m unittest discover -s tests -v

覆盖：
- SQLite 重启持久化、租户隔离、幂等键、更新与大小限制。
- PR 状态、Head SHA 漂移。
- 多 reviewer 状态聚合、同一 reviewer 最新决策。
- 未解决线程统计。
- CI 失败优先、运行中 pending、未知状态不通过。
- 快照跨实例恢复。

## 6. 本阶段尚未完成

- 将 Workspace、Quality、Manifest、Review 全量迁移至 SQLite / PostgreSQL。
- 在目标部署环境配置 GitHub App private key / App ID / Installation ID，并验证最小权限。
- 在目标部署环境调用 Delivery Runtime 安装函数，注入 Secret Manager、租户映射、租户注册表和真实业务 handlers；补齐告警与死信运营。部署细节见 docs/LAB-005H-04_GitHub_Delivery_Runtime部署接入与验收.md。
- 解决当前连接身份读取 Branch Protection 的 403，接入 required checks / CODEOWNERS 受控配置。
- Git push transport。
- Review thread 评论到修复任务的映射。
- PR 更新后触发测试的任务调度器。
- 人工审批后的受控 Merge。

## 7. 下一步 LAB-005H-03

1. 为已接入的 Workspace、QualityEvidence、RepairProposal、ChangeManifest、DeliveryReview 增加 schema 版本迁移和部署级备份恢复。
2. 为 SQLite schema 加 migration_version 和迁移工具。
3. 完成真实 GitHub App Token provider 的目标环境 secret manager 注入与 token refresh 验收。
4. 将 Webhook Router、Queue、Dispatcher 接入实际应用服务并部署。
5. 将 PR Event Handler 绑定到生产 ChangeManifest resolver，完成事件到 PR snapshot 的端到端验收。
6. 解决 Branch Protection 403，并核验 required checks / CODEOWNERS；无法读取时保持 unknown。
7. 增加端到端验收：PR 新 commit -> head SHA 漂移 -> 新测试证据 -> 新 manifest -> 新审核。

## 8. 生产验收原则

- 不以“没有检查结果”代表成功。
- 不以旧 head 的 Review 或 CI 结果批准新 head。
- 不把 GitHub App 管理权限交给 Agent。
- PR Review、CI、branch protection 均以 GitHub 服务端事实为准。
- Merge 必须由独立审批主体发起，且再次验证当前 head SHA 与 required checks。
