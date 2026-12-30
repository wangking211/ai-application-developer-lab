# LAB-005I-01：真实软件研发团队试点——Agent Node 注册、任务队列与多节点调度

**前置阶段：LAB-005A 至 LAB-005H｜阶段性质：试点基础设施设计与开发任务包**

## 1. 目标与试点范围

将 LAB-005A 的结构化研发交付、LAB-005B 的隔离工作区、LAB-005C 的真实 Coding Agent、LAB-005D 的容器化测试、LAB-005E 的质量证据、LAB-005F 的变更审核、LAB-005G 的 Draft PR 与 LAB-005H 的 GitHub Webhook 交付运行时串成一个可观测的研发闭环。

试点必须支持：
- 一个 MindOS 软件研发团队项目。
- 两个独立 Agent Node。
- 每个 Node 可登记多个已安装的 Agent Runtime（如 Codex、OpenCode）。
- 多个 IDE/Agent 会话并行，但每个会话必须绑定独立 execution_id、workspace_id 和 lease owner。
- 服务端统一派发任务，Node 主动领取任务并回报执行事件。
- 任务失败可重试、取消、超时回收和断点续跑。
- Agent 输出、代码变更、测试证据、审核记录和 PR 通过同一 run_id 关联。
- 任何合并、发布、部署仍由独立审批门禁控制。

本阶段不允许把 Agent Node 作为拥有平台数据库或 GitHub 管理凭据的可信管理员；Node 是受限执行端，Server 是身份、授权、调度和审计的权威端。

## 2. 目标架构

```mermaid
flowchart TB
  M[MindOS Software Team Pack] --> API[Software Delivery API]
  API --> PLAN[Project / Run / Step Planner]
  PLAN --> Q[(PostgreSQL Agent Task Queue)]
  Q --> N1[Agent Node A]
  Q --> N2[Agent Node B]
  N1 --> C1[Codex Runtime]
  N1 --> O1[OpenCode Runtime]
  N2 --> C2[Codex Runtime]
  N2 --> O2[OpenCode Runtime]
  C1 --> W1[Isolated Worktree + Sandbox]
  O1 --> W1
  C2 --> W2[Isolated Worktree + Sandbox]
  O2 --> W2
  W1 --> E[Execution Events / Logs]
  W2 --> E
  E --> R[Quality Evidence + Review]
  R --> G[GitHub Draft PR / Human Gate]
  G --> H[LAB-005H Delivery Runtime]
```

### 信任边界

- Server 负责认证、tenant/project/repository 绑定、任务授权、节点登记、Agent 白名单、任务租约和审计。
- Agent Node 只获得短时、单任务、最小权限的执行凭据；不得持有平台管理员 token、长期 GitHub PAT 或跨租户数据库凭据。
- Agent Runtime 的 executable、固定参数、模型 Provider、工具权限和沙箱配置来自管理员注册表，不接受模型动态指定。
- Node 只执行 Server 下发的已批准任务，不得自行领取其他租户任务。
- Webhook 只负责 GitHub 事件通知，不得与 Agent Task Queue 混为一个队列。

## 3. 核心领域对象

### AgentNode
- node_id、tenant_scope、display_name、status。
- capabilities：如 coding、test、browser、design；服务端登记并审核。
- agent_runtimes：已安装 Agent 的 id、版本、可用能力和状态。
- max_concurrency、current_concurrency。
- last_heartbeat_at、registered_at、agent_version、os_arch。
- metadata 仅允许非敏感运行信息；不得包含 token、环境变量值或主机个人目录。

### SoftwareRun
- run_id、tenant_id、project_id、repository_id、request_id。
- status：draft / planned / queued / running / awaiting_review / succeeded / failed / cancelled。
- created_by、created_at、updated_at、current_stage、policy_snapshot_id。

### AgentTask
- task_id、run_id、tenant_id、project_id、workspace_id。
- task_type、agent_runtime_id、required_capabilities。
- status：queued / claimed / running / retry_wait / succeeded / failed / cancelled / dead_letter。
- priority、attempts、max_attempts、available_at。
- assigned_node_id、lease_owner_id、lease_until。
- input_artifact_refs、output_artifact_refs、idempotency_key。
- created_at、started_at、finished_at、last_error_code。

### ExecutionEvent
- event_id、tenant_id、run_id、task_id、node_id、execution_id。
- sequence、event_type、occurred_at、payload_digest。
- payload 仅存有界、脱敏、结构化事件；日志大文本另存对象存储，不直接塞入 PostgreSQL JSONB。

## 4. 调度协议

### 4.1 Node 注册
1. 管理员在 MindOS 中创建 Node enrollment。
2. Server 生成一次性、短 TTL、单次使用 enrollment code。
3. Node 使用 enrollment code 建立 mTLS 或设备绑定认证。
4. Server 验证后签发短期 Node identity；刷新凭据可撤销。
5. Node 报告已安装 Agent Runtime 及版本；Server 根据管理员策略批准能力。
6. 节点重连必须保留稳定 node_id，但每次进程启动生成新的 instance_id。

禁止在日志、命令行参数或普通配置文件中保存 enrollment secret。Node enrollment 不得仅依赖可猜测的共享静态 token。

### 4.2 任务派发
- Node 通过认证 API 长轮询或 WebSocket 请求任务；首期优先实现 HTTPS 长轮询，避免引入不必要的消息中间件。
- Server 在事务内使用 `FOR UPDATE SKIP LOCKED` 领取任务。
- 必须同时校验 tenant、Node 状态、能力匹配、并发预算、Agent Runtime 白名单和任务依赖状态。
- 领取后生成 lease_owner_id，设置 lease_until，增加 attempts，并写入 claim event。
- Node 只有携带正确 lease_owner_id 才能续租、上报执行状态或完成任务。
- lease 过期后任务进入可重新领取状态；旧 owner 的迟到回报必须被 fencing token 拒绝。

### 4.3 执行与事件
- Node 每次执行生成新的 execution_id。
- 事件按 task_id + execution_id + sequence 去重。
- Server 校验事件属于当前租户、当前任务、当前 Node 和当前 lease owner。
- 事件内容限制大小、类型和速率；日志脱敏后写入对象存储。
- 任务结果必须引用 Artifact，不允许只靠 Agent 自述“完成”作为验收证据。

### 4.4 重试与取消
- 重试采用指数退避并设定 max_attempts、总执行预算和总墙钟时间预算。
- 用户取消后 Server 将任务标记 cancel_requested；Node 在安全边界停止子进程/容器并确认取消。
- Node 离线或租约过期时，Server 回收任务；重复执行由 workspace fencing 与业务幂等保证。
- 达到重试预算进入 dead_letter，必须经授权人工重放并记录 reason。

## 5. 多 Agent 与工作区隔离

- 每个可写 Agent execution 必须绑定独立 Worktree；同一个 Worktree 同一时间最多一个写入型 execution。
- 同一任务中的只读分析可并行，但写入型任务按依赖图串行或使用不同 Worktree。
- 多窗口 OpenCode/Codex 不等于共享一个可写目录；每个窗口必须有独立 execution_id 和工作区。
- Agent 之间通过 Artifact、patch/diff 和结构化任务结果协作，不直接共享任意文件系统。
- Node 可同时安装 Codex 与 OpenCode，但 Server 派发时必须指定 agent_runtime_id，禁止 Node 自行替换运行时。
- 任何工具或网络能力必须由任务策略明确授予，默认关闭外网与生产凭据访问。

## 6. 端到端试点流程

1. 项目管理员创建 SoftwareRun 并绑定仓库、目标分支和验收标准。
2. AI 产品经理生成 requirements Artifact。
3. AI 架构师生成 architecture Artifact。
4. AI 技术负责人拆分依赖任务 DAG。
5. Server 按能力、负载和租户策略将任务分配到 Node A / Node B。
6. Codex / OpenCode 在独立 Worktree 执行开发任务。
7. 测试任务进入固定镜像 Sandbox，生成测试证据。
8. 质量 Agent 评审测试结果和 Diff，最多允许有限轮自动修复。
9. LAB-005F 生成 Change Manifest 并由独立人员审核。
10. LAB-005G 创建 Draft PR。
11. LAB-005H 接收 PR Webhook，更新状态和审计。
12. 只有人工审批通过并满足 Required Checks 后，才允许后续受控合并；本试点默认仍不自动 merge/deploy。

## 7. 首期实施拆分

### LAB-005I-01A：领域模型与 PostgreSQL Agent Task Queue
- 新建 node registry、software runs、agent tasks、execution events 表。
- 建立租户复合索引、幂等键唯一约束、事件 sequence 唯一约束。
- 实现任务入队、依赖校验、原子领取、租约续期、fencing、完成、失败、取消和死信。
- PostgreSQL 并发集成测试覆盖两个 Node 抢同一任务、租约过期回收、旧 owner 回报拒绝。

### LAB-005I-01B：Node Enrollment 与 Runtime Capability Registry
- 一次性 enrollment code、过期、撤销、重复使用拒绝。
- Node 稳定身份与启动 instance_id 分离。
- Agent Runtime 注册、版本、能力和管理员审批。
- Node 心跳、在线/离线状态和最大并发。

### LAB-005I-01C：HTTPS 长轮询与执行事件协议
- Node 认证、任务领取、续租、事件回传、结果提交。
- 请求签名/短期 JWT 或 mTLS；防重放 nonce 和时间窗口。
- 流式日志通过事件通道或对象存储引用传输，不无限增长数据库记录。
- 全部接口实施速率限制、大小限制和 tenant scope。

### LAB-005I-01D：SoftwareRun Planner 与 DAG 调度
- 将 005A 的六类 Artifact 变为可持久化任务图。
- 任务依赖、失败传播、可重试策略和阶段状态。
- 读任务并行、写任务 Worktree 排他。
- 资源预算、节点选择和人工暂停/恢复。

### LAB-005I-01E：双 Node 端到端验收
- 两台隔离 Agent Node。
- 每台至少接入一个经过批准的 Codex/OpenCode Runtime。
- 同时执行两个互不冲突的研发任务。
- 注入 Node 断网、进程崩溃、租约过期、重复事件、任务取消和 Agent 超时。
- 验证任务恢复、审计链、Artifact、测试证据和 Draft PR 关联。
- 不启用自动合并、生产部署或长期凭据下发。

## 8. 关键验收指标

- 任何任务都不能跨 tenant 领取或回报。
- 同一任务在同一时刻最多一个有效 lease owner。
- 旧 lease owner 的回报必须被 fencing 拒绝。
- 同一 event sequence 重复提交不会重复产生状态副作用。
- Node offline 后在租约和恢复策略规定的时间内回收任务。
- 任务重试次数、并发数、执行时间和输出大小都有上限。
- 取消任务最终进入 cancelled 或明确的 cancel_failed 状态，不得假报成功。
- 所有执行、审批、重放和交付操作都可按 tenant/project/run/task 查询审计。
- 双 Node 并发与故障注入集成测试通过。

## 9. 本阶段不做的事情

- 不自研 Codex/OpenCode Harness，不复制上游 Agent 内部执行逻辑。
- 不引入 Kubernetes、Kafka、RabbitMQ 等复杂基础设施作为首期前提。
- 不允许 Agent Node 直接访问 MindOS 生产数据库。
- 不允许共享主仓库工作目录供多个 Agent 写入。
- 不开放自动合并、自动发布、自动部署。
- 不把 GitHub Webhook 队列复用成 Agent Task Queue。

## 10. 实施原则

优先用 PostgreSQL 做任务队列与持久化控制面，HTTPS 长轮询做 Node 接入，已有 LAB-005B/005C/005D/005F 模块做执行与质量能力。先跑通两个 Node 的一条真实研发链路，再决定是否引入更复杂的消息总线或编排平台。
