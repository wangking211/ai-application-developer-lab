# AI Application Developer Lab

与《AI 应用开发工程师基础》第1—15章配套的教学实验仓库，持续建设 AI 应用开发的可运行课程、代码与综合项目。

> 本仓库是教学起点和实验脚手架，不是生产级平台。默认使用 Mock Provider 与本地模拟数据；真实模型、Embedding、向量数据库、MCP SDK 和云部署均作为可选扩展。

## 环境要求
- Python 3.11+
- Git
- 推荐 VS Code / Cursor / OpenCode

## 快速开始
```bash
python -m venv .venv
source .venv/bin/activate
python -m unittest discover -s tests -v
python demos/run_all.py
```

## LAB-002 FastAPI 综合实战
```bash
pip install -r requirements.txt
uvicorn lab_app.api:app --reload --host 127.0.0.1 --port 8000
```
默认仅用于本机教学演示，不能直接暴露公网。

## LAB-003 知识工程
- 可选真实 Embedding / Chroma：`pip install -r requirements-retrieval.txt`
- 可选 PDF / DOCX 解析：`pip install -r requirements-ingestion.txt`
- HashEmbedding 仅为接口教学替身，不是语义模型。

## LAB-003C 持久化知识流水线
```python
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.sqlite_store import SQLiteVectorStore
from lab_app.retrieval.pipeline import KnowledgePipeline
pipeline = KnowledgePipeline(HashEmbedding(), SQLiteVectorStore("./data/knowledge.db"))
result = pipeline.ingest("lesson.md", tenant_id="school-a", document_id="lesson-01", version="1")
pipeline.delete("lesson-01", "1", result["chunk_count"])
```
SQLiteVectorStore 是单机教学实现，不适合大规模生产。

## LAB-003D 检索评测
```bash
python -m unittest discover -s tests -p 'test_retrieval_evaluation.py' -v
```
提供 query-level HitRate@K 和 MRR 教学评测；不是完整的标准 Recall@K/nDCG 评测套件。

## LAB-004A MCP Server / Client
```bash
pip install -r requirements-mcp.txt
python -m lab_app.mcp.client_demo
```
客户端会启动本地 stdio MCP Server，列出工具并调用只读课程搜索。报名工具只生成待审核请求，不执行真实报名或收费。

## LAB-004B Agent Tool Router
```bash
python -m unittest discover -s tests -p 'test_tool_router.py' -v
```
提供白名单工具注册、参数校验、角色授权、风险分级、审批、幂等和执行轨迹。审批与轨迹目前仅保存在内存中，属于教学原型。

## LAB-004C Multi-Agent Team
```bash
python -m unittest discover -s tests -p 'test_agent_team.py' -v
python -c "from lab_app.agent.team_demo import run_demo; r=run_demo(); print(r.status); print(r.outputs.get('report'))"
```
提供确定性 Agent 团队、依赖任务图、共享上下文、重试和执行轨迹。当前不包含 LLM 自主规划、并行调度或持久化队列。

## LAB-004D LLM Provider 与受控 Planner
离线模式无需密钥，使用 `MockChatModel`。真实兼容服务配置环境变量 `AI_BASE_URL`、`AI_API_KEY`、`AI_MODEL`，然后调用 `build_chat_model("openai-compatible")`。详细见 `docs/LAB-004D_真实模型接入与受控规划.md`。
```bash
python -m unittest discover -s tests -p 'test_llm_planner.py' -v
```

## LAB-004E LLM-backed Multi-Agent Research Team
离线测试无需 API Key：
```bash
python -m unittest discover -s tests -p 'test_llm_team.py' -v
```
真实模型配置 AI_BASE_URL、AI_API_KEY、AI_MODEL 后，使用 `run_llm_research` 执行受控多 Agent 流程。知识上下文由调用方传入；Agent 不直接执行工具或外部副作用。详见 `docs/LAB-004E_真实模型多Agent端到端实战.md`。

## LAB-004F RAG + Multi-Agent Knowledge Team
离线测试：
```bash
python -m unittest discover -s tests -p 'test_agent_knowledge_retriever.py' -v
python -m unittest discover -s tests -p 'test_grounded_research.py' -v
```
将 ACL 过滤后的检索证据注入 LLM 多 Agent 团队，输出 Evidence Manifest。当前为教学适配器，详见 `docs/LAB-004F_RAG与多Agent知识增强.md`。

## LAB-004G MCP Registry 与 Client Pool
安装可选 MCP SDK：
```bash
pip install -r requirements-mcp.txt
python -m unittest discover -s tests -p 'test_mcp_registry.py' -v
```
提供管理员配置的 MCP Server 注册、命令白名单、工作目录限制、异步 stdio 连接池、工具发现和显式调用门槛。工具发现不等于授权；生产调用必须接入 ToolRouter。详见 `docs/LAB-004G_MCP注册发现与客户端连接池.md`。

## LAB-004H 统一工具治理与安全执行
```bash
python -m lab_app.agent.governance_demo
python -m unittest discover -s tests -p 'test_tool_governance.py' -v
# 可选：真实本地 MCP
pip install -r requirements-mcp.txt
python -m lab_app.agent.governance_demo --mcp
```
统一治理本地业务工具、ACL 知识检索和固定 MCP 绑定，补齐独立审批、单一执行 ID、用户级幂等冲突检查、次数预算、输入输出上限和元数据轨迹。详见 `docs/LAB-004H_统一工具治理与安全执行.md`。当前仍为进程内教学实现，未接入真实 LLM Team 或公网 API。

## 目录
- `chapters/ch01` ... `chapters/ch15`：章节实验指导
- `common/`：基础工具、工作流与评测
- `lab_app/`：Provider、RAG、工具治理、FastAPI、retrieval、MCP 和 Agent 子模块
- `demos/`：可运行演示
- `tests/`：自动化测试
- `docs/`：实验规范、教师指南、评分量规及 LAB 实验指导

## 实验路线
- LAB-001：Python 工程基础与 AI 应用核心概念
- LAB-002：模型适配、RAG、工具治理与 API 服务
- LAB-003：Embedding、向量存储、混合检索和知识权限
- LAB-003B：文档导入、切分、版本与删除生命周期
- LAB-003C：SQLite 持久化知识流水线
- LAB-003D：检索质量评测与验收
- LAB-004A：MCP Server / Client 与安全工具调用
- LAB-004B：Agent Tool Router、审批与执行轨迹
- LAB-004C：多 Agent 协作与任务编排
- LAB-004D：真实模型适配与受控任务规划
- LAB-004E：真实模型多 Agent 端到端执行
- LAB-004F：RAG 与多 Agent 知识增强
- LAB-004G：MCP 注册发现与客户端连接池
- LAB-004H：统一工具治理与安全执行

## 安全边界
1. 模型输出不是身份、授权或业务规则的依据。
2. 身份与租户上下文必须由可信服务端认证层提供，不能信任客户端自报 tenant_id。
3. 工具参数和 MCP 调用内容均是不可信输入，必须服务端校验。
4. 写操作必须独立授权、人工确认、幂等和审计；本示例不执行真实外部副作用。
5. 不允许通过工具执行任意 shell、eval、任意文件路径读写或未受控网络请求。
6. 审批、幂等键、执行轨迹和多 Agent 任务状态当前为内存教学实现，不能作为生产审计记录。
7. 禁止提交 `.env`、访问令牌、真实个人数据或生产数据导出。
8. 生产部署前必须补齐认证、授权、租户隔离、传输安全、限流、监控和安全评审。

## 版本
- V1.0：15 章实验目录、标准库演示和教学规范。
- V1.1：LAB-002 Provider、证据优先 RAG、工具白名单/审批和 FastAPI。
- V1.2：LAB-003 Embedding、向量存储、混合检索和权限过滤。
- V1.3：LAB-003B 文档导入与生命周期教学实现。
- V1.4：LAB-003C SQLite 持久化知识流水线。
- V1.5：LAB-003D 检索评测。
- V1.6：LAB-004A MCP Server / Client 与安全工具调用。
- V1.7：LAB-004B Agent Tool Router、风险审批、幂等和执行轨迹。
- V1.8：LAB-004C 多 Agent 任务编排、重试与协作轨迹。
- V1.9：LAB-004D LLM Provider 适配与受控 Planner。
- V2.0：LAB-004E LLM-backed 多 Agent 研究团队与端到端 trace。
- V2.1：LAB-004F ACL-aware RAG 检索、证据清单与 Agent 团队集成。
- V2.2：LAB-004G MCP Server 注册、工具发现与异步客户端连接池。
- V2.3：LAB-004H 统一工具治理、知识 / MCP 适配、安全执行与回归验证。

## LAB-005A AI 软件研发团队
离线运行六类软件研发 Agent，生成需求、架构、开发计划、测试计划、质量审核和交付清单，并通过独立人工审核关口决定是否进入下一研发阶段。当前不访问仓库、不修改文件、不执行命令，也不授权合并、发布或部署。详见 `docs/LAB-005A_AI软件研发团队与结构化交付.md`。

```bash
python -m unittest discover -s tests -p 'test_software_team.py' -v
```

## 实验路线（续）
- LAB-005A：AI 软件研发团队、结构化 Artifact 与人工审核（离线教学实现）

## LAB-005B 独立研发工作区与安全代码操作
使用本地可信仓库登记、基线检查、独立 Git Worktree、路径安全校验和 ToolRouter 审批控制文件写入。当前不克隆远程仓库、不执行 Shell/项目脚本、不自动提交/合并/发布/部署。详见 `docs/LAB-005B_独立研发工作区与安全代码操作.md`。

```bash
python -m unittest discover -s tests -p 'test_workspace.py' -v
```

- LAB-005B：独立研发工作区、Git Worktree 与受治理文件操作（本地教学实现）

## LAB-005C 真实 AI 编程 Agent 接入与受控执行
提供管理员配置的外部 Agent 子进程运行器，执行绑定指定 Worktree，支持输出采集、超时、取消和输出限制；Agent 启动通过 ToolRouter 高风险审批。当前尚非 OS 级沙箱，不可作为生产隔离边界。Codex/OpenCode CLI 参数必须按安装版本由管理员验证并固定配置。详见 `docs/LAB-005C_真实AI编程Agent接入与受控执行.md`。

```bash
python -m unittest discover -s tests -p 'test_coding_agent.py' -v
```

- LAB-005C：真实 AI 编程 Agent 接入与受控执行（教学运行器，需外部沙箱才能用于生产）

## LAB-005D 容器化代码测试沙箱
使用管理员登记的 digest-pinned test profile，在受限容器中执行测试；默认关闭网络、只读根文件系统、移除 capabilities、限制资源，并通过 ToolRouter 高风险审批。当前为教学级容器启动器，生产部署必须使用 rootless runtime 并落实宿主机沙箱策略。详见 `docs/LAB-005D_容器化代码测试沙箱与自动化质量验证.md`。

```bash
python -m unittest discover -s tests -p 'test_sandbox.py' -v
```

- LAB-005D：容器化代码测试沙箱与自动化质量验证（受控测试 profile）

## LAB-005E 测试证据分析与有界自动修复规划
解析 JUnit / Cobertura 证据、执行质量门禁、分类失败并生成有预算上限的修复提案。提案不直接执行代码修改；修复仍需 LAB-005C 审批，测试仍需 LAB-005D 审批。当前诊断使用确定性规则，证据与预算为内存教学实现。详见 `docs/LAB-005E_测试证据分析与有界自动修复规划.md`。

```bash
python -m unittest discover -s tests -p 'test_quality.py' -v
```

- LAB-005E：测试证据分析、质量门禁与有界自动修复规划

## LAB-005F Git 变更集与独立交付审核
生成 Worktree 变更清单、Diff SHA-256、未跟踪文件哈希，并将质量证据与独立审核记录关联。作者不能批准自己的变更；质量门禁不通过不能批准。当前只读，不执行 add/commit/push/PR/merge/release；记录仍为内存教学实现。详见 `docs/LAB-005F_Git变更集与独立交付审核.md`。

```bash
python -m unittest discover -s tests -p 'test_git_delivery.py' -v
```

- LAB-005F：Git 变更集、交付清单与独立代码审核

## LAB-005G GitHub PR 受控交付
为已审核的 LAB-005F manifest 提供 GitHub Draft PR handoff 契约。创建前校验租户、仓库、质量证据、独立审核、远端 head SHA 与 base/head 比较；只创建 Draft PR，不 push/merge/release/deploy。当前使用注入式 GitProvider，测试采用 FakeProvider，尚未接入真实 GitHub App OAuth、push transport 或 webhook。详见 `docs/LAB-005G_GitHub_PR受控交付.md`。

```bash
python -m unittest discover -s tests -p 'test_github_handoff.py' -v
```

- LAB-005G：GitHub PR 受控交付

## LAB-005H GitHub 持续交付治理（阶段一）
新增 tenant-scoped SQLiteStateStore（WAL、复合主键、幂等键、重启恢复），已接入 RepositoryRegistration、WorkspaceRecord、QualityEvidence、RepairProposal、修复预算、ChangeManifest、DeliveryReview、GitHub Handoff 与只读 PR/Review/Review Thread/CI 快照持久化。新增 GitHub App RS256 JWT 与 Installation Token 自动交换/内存缓存、REST/GraphQL 只读 Provider、PR Review/Thread/CI 查询、Webhook HMAC-SHA256 验签与 FastAPI 路由、租户映射、delivery ID 去重、持久化重试队列、Dispatcher，以及 fail-closed PR readiness policy。新增可组合的 GitHub Delivery Runtime：将 FastAPI Webhook、持久化队列、事件 Dispatcher 和后台 Worker 接入独立应用，并由应用生命周期自动启动/停止 worker；生产部署仍需注入 Secret Manager、可信租户注册表、租户映射和真实业务 handlers。当前 branch protection API 对本连接返回 403，必须保持 unknown。详见 `docs/LAB-005H_GitHub持续交付治理.md` 与 `docs/LAB-005H-04_GitHub_Delivery_Runtime部署接入与验收.md`。

```bash
python -m unittest discover -s tests -p 'test_state_store.py' -v
python -m unittest discover -s tests -p 'test_github_sync.py' -v
```

- LAB-005H：GitHub 持续交付治理与状态同步


## LAB-005H-05 PostgreSQL 多实例队列与交付可观测性

可选安装 PostgreSQL 驱动：
```bash
pip install -r requirements-github.txt
```

PostgreSQL 后端：
- `lab_app.agent.postgres_state_store.PostgresStateStore`
- `lab_app.agent.postgres_state_store.PostgresGitHubWebhookQueue`
- 使用 `SELECT ... FOR UPDATE SKIP LOCKED` 原子领取，支持多个 Worker 进程安全竞争。
- Runtime 自动选择 PostgreSQL 原子队列；SQLite 继续用于本地单进程教学。
- `GitHubDeliveryRuntime.metrics_snapshot()` 提供租户队列指标；HTTP 指标端点只有在服务端显式注入 `admin_authorizer` 后才挂载。

PostgreSQL 集成测试由 GitHub Actions PostgreSQL 16 服务容器执行。手动运行：
```bash
LAB_TEST_POSTGRES_DSN='postgresql://lab:password@localhost:5432/lab_test' python -m unittest discover -s tests -p 'test_postgres_webhook_queue.py' -v
```

详见 `docs/LAB-005H-05_PostgreSQL多实例队列与交付可观测性.md`。当前指标是受保护的 JSON 快照，不是 Prometheus exporter；跨实例 heartbeat、dead-letter 管理与生产连接池仍需后续实现。


## LAB-005H-06 Worker 心跳与 Dead Letter 运维

PostgreSQL 后端新增：
- Worker heartbeat upsert 与 stale worker 识别。
- 租户隔离的 Dead Letter 查询。
- 仅允许 dead_letter 状态的事件通过显式人工操作重放；记录 replayed_at / replayed_by。
- Runtime 在启动、轮询和停止时更新 Worker 心跳。
- 管理 API 仅在显式注入 admin_authorizer 时挂载；重放 API 需要独立 replay_authorizer。

新增管理路由：
- `GET /admin/github-delivery/workers`
- `GET /admin/github-delivery/dead-letters/{tenant_id}`
- `POST /admin/github-delivery/dead-letters/{tenant_id}/{delivery_id}/replay`

生产环境必须由宿主应用实现 tenant-scoped RBAC、审批策略和不可篡改审计；不能将测试依赖或静态身份用于生产。当前 heartbeat 在 worker 轮询循环内刷新，长时间阻塞 handler 的独立心跳续期仍是后续改进项。

详见 `docs/LAB-005H-06_Worker心跳与DeadLetter运维.md`。


## LAB-005H-07 独立心跳、租约续期与 Prometheus

- Runtime 将 dispatcher 与 heartbeat 拆分为独立 asyncio task。
- Heartbeat 周期性写入 Worker 状态，并通过 PostgreSQL 更新该 Worker 正在处理事件的 lease_until，避免正常长任务因固定租约过期被重复领取。
- PostgreSQL 提供 Prometheus text exposition：Worker 状态与租户队列状态。
- 仅在注入 admin_authorizer 后挂载 `GET /admin/github-delivery/metrics/prometheus`。
- 可注入 alert_handler；内置 Dead Letter 与队列积压阈值告警，并有冷却时间。
- 提供批量受限的 processed 事件保留清理接口；默认不自动调度，需由经批准的 scheduler 调用。

默认 heartbeat 10 秒、lease 60 秒；租约必须大于心跳间隔两倍。租约续期不等于 exactly-once，业务 handler 仍需实现幂等和下游 fencing/reconciliation。

详见 `docs/LAB-005H-07_独立心跳Prometheus与保留策略.md`。


## LAB-005H-08 交付管理与安全治理

- 管理 API 增加租户级 fail-closed 授权：普通管理员仅访问 principal 授权的 tenant，平台管理员需显式声明 `is_platform_admin=true`。
- Dead Letter 重放必须提交 8–1000 字符原因，重放状态变更与审计事件在同一 PostgreSQL 事务提交。
- 新增 `github_delivery_audit` 表和租户级审计查询接口。
- Dead Letter API 只返回运维摘要字段，不返回完整 Webhook payload。
- 新增 Grafana 仪表盘：`observability/grafana/github-delivery-overview.json`。
- 新增 Prometheus 安全抓取配置示例：`observability/prometheus/github-delivery-scrape.example.yml`。
- 新增说明：`docs/LAB-005H-08_交付管理与安全治理.md`。

管理 API 依赖宿主应用注入真实 SSO/OIDC 身份验证与 tenant-scoped RBAC。审计表为应用追加式记录，生产环境还应配置数据库权限与外部不可变审计归档。本阶段没有交付独立 Web 管理前端。


## LAB-005I-01 真实研发团队 Agent Node 试点规划

LAB-005H 交付治理基础已完成。下一阶段转入双 Agent Node 真实试点，规划文档：
`docs/LAB-005I-01_真实研发团队AgentNode调度与试点.md`。

核心方向：
- PostgreSQL 独立 Agent Task Queue（不复用 GitHub Webhook Queue）。
- Node enrollment、Runtime capability registry、心跳和并发预算。
- HTTPS 长轮询、任务租约续期、lease fencing 和执行事件协议。
- 将 LAB-005A 结构化 Artifact 转换为持久化 DAG 任务。
- 两个 Node 上 Codex/OpenCode 多窗口并行研发，独立 Worktree 和 Sandbox。
- 故障注入、断点恢复、测试证据和 Draft PR 端到端验收。

首期拆分为 005I-01A 至 005I-01E；先完成任务队列和节点注册，再接入真实 Agent Runtime。


### LAB-005I-01A：PostgreSQL Agent Task Queue

实现独立于 GitHub Webhook 的 Agent 研发任务队列：
- `lab_app/agent/postgres_agent_task_queue.py`
- `tests/test_postgres_agent_task_queue.py`
- `docs/LAB-005I-01A_PostgreSQL_Agent_Task_Queue.md`

支持原子领取、租约续期、Fencing Token、依赖门禁、重试退避、取消确认、租约回收、幂等执行事件和租户隔离。Node 身份注册与 HTTP 接入尚未包含，分别由 01B/01C 实现。


### LAB-005I-01B：Agent Node Registry

新增 `lab_app/agent/postgres_agent_node_registry.py` 与 `tests/test_postgres_agent_node_registry.py`：
- 一次性 enrollment code（仅存 hash）和短时有效注册。
- 稳定 node_id、单次签发的高熵 node_secret、进程级 instance_id。
- Node 心跳、并发上限和实例切换 fencing。
- Agent Runtime 版本/能力上报，默认不可信。
- 管理员批准能力白名单；版本或能力变化自动撤销旧批准。
- Node 撤销与 Registry 审计。

设计说明：`docs/LAB-005I-01B_Agent_Node_Enrollment与Runtime注册.md`。HTTPS Node API 和长轮询由 01C 实现。


### LAB-005I-01C：HTTPS Agent Node API

新增 `lab_app/agent/agent_node_api.py` 和 `tests/test_agent_node_api.py`：
- Bearer Node credential + X-Agent-Node-ID 身份认证。
- tenant/node/instance 从 Registry 派生，禁止请求体选择身份。
- 一次性 enrollment、实例激活、心跳和 Runtime 报告。
- 单 Runtime 能力审批后领取任务，避免跨 Runtime 能力混合。
- 长轮询领取、租约续期、状态读取、执行事件、完成/失败/取消确认。
- 服务端并发槽位原子预留，心跳不能覆盖槽位计数。

说明：`docs/LAB-005I-01C_HTTPS_Agent_Node_API与任务协议.md`。当前尚未包含 mTLS、Node 安装器、WebSocket、管理 UI 和生产网关配置。


### LAB-005I-01D：SoftwareRun Planner 与 DAG 调度

新增 `lab_app/agent/postgres_software_run_planner.py` 与 `tests/test_postgres_software_run_planner.py`：
- 持久化 LAB-005A SoftwareRun 与六类 Artifact。
- 独立计划审批、Artifact SHA-256 完整性验证。
- 计划批准后按开发工作项/测试用例构建 DAG。
- 每个 coding task 创建独立 Worktree，对应测试任务复用该工作区。
- 任务批次先暂存，Worktree 全部就绪后原子激活。
- 失败依赖递归传播，任务完成后进入独立代码变更审核门禁。

文档：`docs/LAB-005I-01D_SoftwareRun_Planner与DAG调度.md`。本阶段不自动合并、发布或部署。


**Distributed Worktree boundary:** Server only validates the trusted repository registration and schedules tasks. Each Agent Node creates its own local Worktree after claim, then binds the workspace_id through the fenced Node API before starting coding/test tasks. Dependent test tasks inherit the parent coding task's workspace and Node affinity; no shared filesystem is required.


### LAB-005I-01E：双 Agent Node E2E 协议验收

新增 `tests/test_agent_node_two_node_e2e.py`，使用真实 PostgreSQL、Node Registry、Task Queue、Planner 和 FastAPI API 验证双 Node 的独立领取、租户/Node 隔离、本地 Worktree 绑定、测试任务 Node affinity 和 SoftwareRun 状态闭环。

**重要边界：** 当前 E2E 使用 FakeWorkspaceManager，不代表已在两台真实机器部署，也没有实际运行 Codex/OpenCode CLI。下一阶段 LAB-005I-02 将实现 Node Runtime Agent、真实 CLI 适配、续租/取消、Sandbox 和两台设备部署验收。

文档：`docs/LAB-005I-01E_双AgentNode端到端协议验收.md`。


### LAB-005I-02：Agent Node Runtime Worker

新增 `lab_app/agent/agent_node_worker.py`：
- HTTPS Agent Node API client（urllib，TLS 校验）。
- Node 激活、Runtime 报告、心跳和长轮询。
- Node-local Worktree 创建/恢复及 workspace 绑定。
- CodingAgentRunner / ContainerTestRunner 适配。
- 执行事件回传、自动续租、取消检测。
- API 失联时停止写回旧租约并退避重试。

Sandbox runner 增加 cancel_event 和输出回调。文档：`docs/LAB-005I-02_Agent_Node_Runtime_Worker.md`。

当前是可嵌入 Python 服务的 Worker 库，不是已打包的系统服务安装器；真实两台设备、真实 Codex/OpenCode CLI 与 rootless 容器部署仍需单独验收。


### LAB-005I-03：跨平台 Agent Node 安装与运维

新增：
- `lab_app/agent/node_cli.py`：一次性 enrollment、OS Keyring 凭据管理、配置检查、Worker 前台启动。
- `deploy/agent-node/node.example.json`：无密钥配置模板。
- Linux systemd、Windows WinSW、macOS launchd 服务模板。
- Runtime secret 从 OS Keyring 显式注入子进程环境，避免写入 JSON 配置。
- `tests/test_node_cli.py`：CLI 配置测试。

安装与运维说明：`docs/LAB-005I-03_Agent_Node_安装与运维.md`。

**部署边界：** 当前已提交跨平台 CLI 和服务模板，尚未声称真实 Windows/macOS/Linux 设备部署完成。目标机器仍需验证 Keyring 后端、Runtime CLI 参数/认证、容器引擎与服务权限。


**Node preflight / doctor:** `python -m lab_app.agent.node_cli check --config <node.json>` now validates the local credential backend, registered Git repositories/default branches, Runtime executable configuration and workspace-root write access. It warns when a repository checkout contains uncommitted changes.


### LAB-005I-04：Linux Agent Node 安装与升级

- `deploy/agent-node/linux/install.sh`：幂等安装/升级，按 Git commit 建立版本目录，原子切换 current。
- `deploy/agent-node/linux/uninstall.sh`：安全卸载服务与应用版本，默认保留配置、Keyring、SQLite 状态、Worktree。
- `tests/test_node_installer.py`：验证安装器不覆盖 Node 配置、不删除工作数据。
- `docs/LAB-005I-04_Linux_Node_安装升级与卸载.md`：安装、Enrollment、升级、回滚与卸载步骤。

Linux headless systemd 的 OS Keyring/Secret Service 必须先在目标发行版验证；安装器不会降级到明文凭据存储。Windows/macOS 自动安装脚本仍在后续跨平台阶段。


### LAB-005I-04B：Windows / macOS 安装适配

- Windows：`deploy/agent-node/windows/install.ps1`、`uninstall.ps1`，支持版本目录、Junction、WinSW 服务注册和保留 ProgramData/凭据。
- macOS：`deploy/agent-node/macos/install.sh`、`uninstall.sh`，支持版本目录、launchd plist、服务账户和保留 Keychain/工作数据。
- 文档：`docs/LAB-005I-04B_Windows_macOS_Node_安装与卸载.md`。
- 静态安全测试：`tests/test_cross_platform_installers.py`。
- CI 增加 macOS shell 脚本语法检查。

Windows/macOS 目标系统仍需真实部署验收；WinSW 二进制由管理员从官方渠道获取并校验。macOS LaunchDaemon Keychain 非交互访问须先验证。


### LAB-005I-05：Codex / OpenCode Runtime 发现

- `python -m lab_app.agent.node_cli discover`：只读探测 Codex、OpenCode CLI 路径和版本。
- `--runtime codex|opencode` 可单独检查。
- 不自动安装、不自动登录、不修改配置、不执行任务。
- 实现：`lab_app/agent/runtime_discovery.py`；测试：`tests/test_runtime_discovery.py`。
- 说明：`docs/LAB-005I-05_Runtime_自动发现与适配.md`。

后续继续建设版本化 Runtime Adapter 和真实 CLI smoke tests。


### LAB-005I-03B-03B2H1：Release Candidate & Provenance Manifest

- `lab_app/agent/software_release.py`：从已合并的 SoftwareRun 创建不可变 Release Candidate。
- GitHub Actions 只读查询验证构建 Run 的 repository、run ID、completed/success 和 merge commit SHA。
- Artifact Manifest 固定制品 URI、SHA-256、大小和 media type；SBOM 支持 SPDX JSON / CycloneDX JSON。
- Semantic Versioning、`v{version}` tag、版本唯一性、原子幂等与 tenant-scoped 查询。
- 管理 API：`POST /api/admin/software-runs/{run_id}/release-candidates`、`GET /api/admin/release-candidates/{candidate_id}`。
- 运行时复用独立 Read App，不给 Agent Node 发布或部署凭据。

说明：H1 只验证制品清单声明和构建来源，不下载制品重新计算摘要，也不发布 GitHub Release。制品字节校验、SBOM/安全策略与独立发布审批由 H2 完成，GitHub Release/tag 发布由 H3 完成。

详见 `docs/LAB-005I-03B-03B2H1_Release_Candidate与Provenance_Manifest.md`。


### LAB-005I-03B-03B2H2：制品验证与独立发布审批

- `lab_app/agent/software_release_governance.py`：验证 Artifact/SBOM 实际摘要与大小、SBOM 结构和安全/许可证策略。
- 每次验证写入独立不可变记录；失败记录保留，重试创建新 verification_id。
- 独立 `release_approver` 审批，必须不同于 SoftwareRun requester、code reviewer 和 merge approver。
- 审批绑定 candidate fingerprint 和 passed verification，原子幂等，不可覆盖。
- Host runtime 通过 artifact_verifier、sbom_validator、release_policy_evaluator 三个可信适配器注入；未配置时接口 fail-closed 返回 503。
- API：`POST /api/admin/release-candidates/{id}/verify`、`GET /api/admin/release-verifications/{id}`、`POST /api/admin/release-candidates/{id}/approve`。

详见 `docs/LAB-005I-03B-03B2H2_Artifact_Verification与Independent_Release_Approval.md`。本阶段不发布 GitHub Release、不部署。


### LAB-005I-03B-03B2H3：GitHub Release 发布与恢复设计

已完成 H3 设计：使用独立 Release App 创建并核验 Git tag / GitHub Release；tag 必须指向精确 merge commit；发布操作先持久化幂等声明；超时后先进行只读 reconciliation，不移动或覆盖已有 tag。Release App 与 Merge App 分权，H3 不包含部署。

设计文档：`docs/LAB-005I-03B-03B2H3_GitHub_Release_Publishing与Reconciliation.md`。实现拆分为 H3A Provider、H3B 发布服务、H3C 恢复机制、H3D 管理 API/UI。


### LAB-005I-03B-03B2H3A：GitHub Release App Provider

- 新增 `GitHubAppReleaseProvider`：只允许创建 lightweight tag 和 GitHub Release；读取 tag/release 用于核验。
- 使用独立 Release App installation token supplier，与 Read App / Merge App 严格分离。
- tag 创建必须绑定完整 merge commit SHA；校验 GitHub 返回的 ref、object type 和 SHA。
- Release 创建校验 tag、release ID、draft/prerelease 和 canonical URL；不上传二进制资产、不部署。
- runtime 可选注入 Release App，兼容未配置 Release App 的既有环境；不向 Agent Node 暴露凭据。
- 详见 `docs/LAB-005I-03B-03B2H3A_GitHub_Release_App_Provider.md`。


### LAB-005I-03B-03B2H3B：GitHub Release 发布编排

- 新增 `SoftwareReleasePublisher`，仅允许具有 `release_publisher` 权限的独立人员发布已完成 H2 验证和审批的候选版本。
- 发布操作先持久化幂等声明，再创建/核对 Git Tag 和 GitHub Release。
- Tag 必须是 lightweight tag，并精确指向已审批的 merge commit SHA；已有 Tag 不一致时拒绝移动。
- 超时后先读取 GitHub 远端状态进行 reconciliation，不盲目重复创建。
- 发布过程采用 append-only operation/event 记录，保存 tag-verified、release-verified、published 或冲突证据。
- 新增 API：`POST /api/admin/release-candidates/{candidate_id}/publish`、`GET /api/admin/release-publications/{operation_id}`。
- Release Publisher 仅在独立 Release App 与完整 H2 governance adapters 均配置后启用。
- 详见 `docs/LAB-005I-03B-03B2H3B_Durable_GitHub_Release_Publication.md`。


### LAB-005I-03B-03B2H3C：发布状态核对与恢复

- 新增 `SoftwareReleaseReconciliationService`，只读核对持久化发布操作与 GitHub 远端 Tag/Release。
- 状态区分：tag_missing、release_missing、blocked、published、drifted。
- 当 GitHub 已完成发布但本地完成回执丢失时，根据远端证据恢复发布回执，不重复创建资源。
- 已发布资源发生丢失或变化时标记 drifted，不自动重建、不移动 Tag。
- 新增 API：`POST /api/admin/release-publications/{operation_id}/reconcile`、`GET /api/admin/release-reconciliations/{reconciliation_id}`。
- 详见 `docs/LAB-005I-03B-03B2H3C_Publication_Reconciliation.md`。


### LAB-005I-03B-03B2H3B-02：Release Publication Hardening（进行中）

- H3B-02A：Publisher 独立读取并核验 Approval 引用的 H2 Verification，要求 verification_id、tenant、candidate、fingerprint 与 passed 状态完全匹配。
- H3B-02B：GitHub Release 创建/读取后再次核验 Tag ref、lightweight commit object 与 merge SHA；Release URL 使用严格 canonical host/path 校验。
- H3B-02C：发布查询根据已持久化的不可变阶段事件派生当前状态。
- H3B-02D：SQLite/PostgreSQL 增加 tenant-scoped fenced lease；发布过程在每次 GitHub Provider 调用前续租，租约丢失时 fail-closed；保留单调递增 fencing token。
- H3B-02E：GitHub Provider 异常分类为 needs-reconciliation / provider-rejected；只记录安全错误元数据；测试创建请求响应丢失后的远端核对恢复。
- H3B-02F：扩展 Publisher 身份、角色、租户成员关系、平台管理员和职责分离权限回归测试。
- H3B-02G：增加 PostgreSQL 独立 StateStore 实例并发争抢、过期租约接管和旧 owner fencing 集成测试。
- H3B-02H：补充 Fake Provider 的 422/429、传输失败、创建响应丢失、Tag 漂移等故障矩阵；真实 Release App E2E 仍需专用测试凭据与人工批准。
- H3B-03A：在 GitHub Actions 增加独立发布硬化验收 Job，分别运行 Publisher、SQLite 和 PostgreSQL 定向测试。
- CI 配置 workflow_dispatch；手动触发需工作流文件先存在默认分支，合并前应依赖 PR pull_request 事件验收。
- H3B-03A/03B：新增生产化验收 Runbook，明确最小权限 GitHub App、专用测试仓库、真实发布验证步骤、负向用例和签字证据。
- H3B-03B-01：新增专用 GitHub Release App 最小权限配置规范；实现 AllowlistedGitHubAppReleaseProvider，拒绝非白名单仓库并补充 Provider 边界测试，纳入专项 CI。
- 测试已增加验证记录不匹配、Tag 漂移、伪造 GitHub URL 和阶段状态场景。
- 真实非生产 GitHub Release App E2E：需配置专用最小权限凭据和受控测试仓库后验收。

文档：`docs/LAB-005I-03B-03B2H3B-02_Release_Publication_Hardening.md`。当前代码已推送至功能分支，尚未宣称测试通过；需在 CI/本地运行完整测试后再合并。
