# LAB-005I-01C：HTTPS Agent Node API 与任务执行协议

状态：API 与 FastAPI 合同测试已提交，等待完整 CI 验收。

## 1. 目标

将 01A PostgreSQL Agent Task Queue 和 01B Node Registry 暴露为受认证的 Node 接入 API。Node 的 tenant_id、node_id、当前 instance_id 和 Runtime 授权均由服务端 Registry 派生；请求体不能选择其他租户或冒充其他 Node。

实现：
- lab_app/agent/agent_node_api.py
- tests/test_agent_node_api.py

挂载方式：

```python
from fastapi import FastAPI
from lab_app.agent.postgres_state_store import PostgresStateStore
from lab_app.agent.postgres_agent_task_queue import PostgresAgentTaskQueue
from lab_app.agent.postgres_agent_node_registry import PostgresAgentNodeRegistry
from lab_app.agent.agent_node_api import install_agent_node_api

app = FastAPI()
store = PostgresStateStore(POSTGRES_DSN)
queue = PostgresAgentTaskQueue(store)
registry = PostgresAgentNodeRegistry(store)

install_agent_node_api(
    app, registry=registry, task_queue=queue,
    admin_authorizer=trusted_tenant_admin_dependency,
)
```

admin_authorizer 必须由宿主应用注入真实 SSO/OIDC/JWT 与角色校验，不能使用恒真依赖。

## 2. 身份认证

Node 请求使用：
- `Authorization: Bearer <node_secret>`
- `X-Agent-Node-ID: <node_id>`

node_secret 只在首次 enrollment 成功时返回。服务端只存 SHA-256 hash。API 在认证依赖中校验 secret，并从 Registry 读取 tenant_id、当前 instance_id、状态和并发上限。敏感 token 不写日志、不放 URL、不放任务 payload。

Node enrollment 使用一次性短 TTL code：
- POST /api/agent-nodes/enroll
- POST /api/admin/agent-nodes/enrollments（仅在注入 admin_authorizer 时挂载）

首次注册返回 node_id 和一次性 node_secret。管理员创建 enrollment 时必须具备目标 tenant 的管理权限；平台管理员需由可信 principal 显式声明 is_platform_admin。

## 3. Node 管理 API

- POST /api/agent-nodes/instance/activate：进程启动时激活新 instance_id。
- POST /api/agent-nodes/heartbeat：心跳、Agent 版本和非敏感 metadata。
- POST /api/agent-nodes/runtimes/report：报告已安装 Runtime 的版本和能力。

instance_id 必须与当前 Registry 状态匹配。旧进程重启后产生的迟到请求会被拒绝。

Node 上报 Runtime 不代表获得执行权限。Runtime 必须由管理员通过 Registry 的 approve_runtime 审批；版本或能力变化会撤销旧审批。

## 4. 任务协议

### 领取
POST /api/agent-nodes/tasks/claim

请求包含 instance_id、单个 runtime_id 和 wait_seconds（0–20 秒）。一次只申请一个 Runtime，避免把 Codex 与 OpenCode 的能力集合错误合并。服务端检查 Runtime 已审批及批准版本有效，然后原子预留 Node 并发槽位，调用 01A claim_next。

任务租约 owner 由服务端派生为 `node_id:instance_id`，不接受客户端传入 tenant_id、node_id 或 lease_owner_id。

### 执行
- POST /api/agent-nodes/tasks/{task_id}/workspace
- POST /api/agent-nodes/tasks/{task_id}/start
- POST /api/agent-nodes/tasks/{task_id}/renew
- GET /api/agent-nodes/tasks/{task_id}?instance_id=...&fencing_token=...
- POST /api/agent-nodes/tasks/{task_id}/events
- POST /api/agent-nodes/tasks/{task_id}/complete
- POST /api/agent-nodes/tasks/{task_id}/fail
- POST /api/agent-nodes/tasks/{task_id}/cancelled

Node 领取 coding/test task 后，先在本地 WorkspaceManager 中创建 Worktree，再调用 workspace API 绑定 workspace_id；Server 只保存 workspace_id，不接收本机文件系统路径。队列再次校验 tenant、Node、lease owner、token 与租约有效期。coding/test task 未绑定 workspace 前不能 start。依赖任务的本地 Worktree 与 affinity_node_id 由父任务完成时传递，保证测试任务回到创建该 Worktree 的 Node 执行。完成、失败或取消确认后释放并发槽位。

GET task 仅允许当前 Node、当前 instance 和当前 fencing token 读取其任务状态及 payload，Node 可用它轮询 cancel_requested。

## 5. 并发与心跳

并发槽位由 Registry 的 reserve_slot / release_slot 原子更新，不允许心跳请求体直接覆盖 current_concurrency。heartbeat 仅刷新在线状态、时间和非敏感 metadata。

当前槽位是服务端计数；Node 崩溃或响应丢失时，计数可能短暂滞留。Node 重启 activate_instance 会清零计数，任务租约由 01A 回收。后续运维协调器还需按有效任务租约重建槽位计数，避免长期漂移。

## 6. 错误处理

- 401：缺少 Bearer 凭据。
- 403：Node 凭据、tenant、instance、Runtime 审批或租约不匹配。
- 404：任务不存在或不属于当前租户。
- 422：参数格式、长度、范围或业务校验失败。
- 429：Node 并发槽位已满。

服务端不能把数据库异常、token、密钥或内部 DSN 写进响应。

## 7. 测试

```bash
python -m unittest discover -s tests -p 'test_agent_node_api.py' -v
python -m unittest discover -s tests -p 'test_postgres_agent_node_registry.py' -v
python -m unittest discover -s tests -p 'test_postgres_agent_task_queue.py' -v
python -m unittest discover -s tests -v
```

覆盖 Node 身份认证、tenant 由 Registry 派生、Runtime 审批门禁、并发槽位释放、租户范围的管理员 enrollment 和 API 基本任务流。PostgreSQL 集成测试仍依赖 LAB_TEST_POSTGRES_DSN。

## 8. 安全与部署边界

本阶段实现 Bearer Node credential 的应用层认证，不代表已部署 mTLS、设备证书、Secret Manager、WAF、速率限制或公网防护。生产环境必须：
- 全链路 TLS；Node credential 通过系统 Secret Store 保存。
- 使用短期凭据轮换、撤销和安全恢复流程。
- 对 enrollment、heartbeat、claim、event 和结果提交做速率/体积限制。
- 在网关和应用层限制来源与访问频率。
- 通过宿主应用 admin_authorizer 实施 tenant-scoped RBAC。
- 任务日志和 payload 脱敏，原始日志放受控对象存储。
- 对 Node 崩溃、长轮询超时、响应丢失和并发槽位漂移做恢复演练。

当前为 FastAPI 路由模块，不包含独立 Node 安装程序、mTLS、WebSocket 流式传输、管理 UI 或生产环境部署。

## 9. 下一阶段

LAB-005I-01D：SoftwareRun Planner 与 DAG 调度，将 005A 的结构化 Artifact 生成持久化任务图，并实现依赖失败传播、节点能力/负载选择、任务预算、阶段状态和人工暂停/恢复。
