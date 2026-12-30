# LAB-005I-01A：PostgreSQL Agent Task Queue

状态：实现已提交，等待 PostgreSQL 集成测试验收。

## 目标

为 MindOS 软件研发团队建立独立于 GitHub Webhook 的 Agent 任务队列。控制面使用 PostgreSQL，支持多 Node 原子领取、租约、Fencing Token、任务依赖、失败重试、取消、超时回收及执行事件幂等。

实现：
- lab_app/agent/postgres_agent_task_queue.py
- tests/test_postgres_agent_task_queue.py

## 数据模型

- agent_tasks：任务主体、租户/项目/run、状态、预算、租约、结果。
- agent_task_dependencies：任务依赖边。
- agent_execution_events：执行事件和幂等序号。

与 github_webhook_events 完全分离，仅共享 PostgreSQL 连接基础设施。

## 任务状态

queued -> claimed -> running -> succeeded
running -> retry_wait -> claimed
running -> dead_letter（达到最大尝试次数）
queued/retry_wait -> cancelled
claimed/running -> cancel_requested -> cancelled
租约过期 -> retry_wait 或 dead_letter；取消请求租约过期 -> cancelled。

## 核心调用

```python
from lab_app.agent.postgres_state_store import PostgresStateStore
from lab_app.agent.postgres_agent_task_queue import PostgresAgentTaskQueue

store = PostgresStateStore(POSTGRES_DSN)
queue = PostgresAgentTaskQueue(store)

task = queue.enqueue(
    tenant_id="tenant-a", project_id="project-1", run_id="run-001",
    task_type="coding", payload={"instruction": "Implement approved task"},
    required_capabilities=["coding", "python"],
    agent_runtime_id="codex", max_attempts=3,
    idempotency_key="run-001-coding-01")

claimed = queue.claim_next(
    tenant_id="tenant-a", node_id="node-a",
    lease_owner_id="node-a-instance-123",
    capabilities=["coding", "python"],
    agent_runtime_ids=["codex", "opencode"], lease_seconds=60)
```

Node API 必须从已验证的 Node identity 派生 tenant_id、node_id 和 lease_owner_id，不得信任请求体自报身份。上面是队列接口示例，不是可直接暴露给公网的 API。

## 原子领取与 Fencing

领取使用 PostgreSQL 事务及 FOR UPDATE SKIP LOCKED。每次领取递增 fencing_token。开始、续租、完成、失败、取消确认和新增执行事件都要求 tenant_id、task_id、node_id、lease_owner_id、fencing_token。旧租约或旧 token 的迟到请求会被拒绝。

## 依赖任务

enqueue 只允许引用同租户已存在的依赖。claim_next 仅领取所有依赖均 succeeded 的任务。依赖失败的后继任务当前保持不可领取；LAB-005I-01D Planner 负责依赖失败传播和阻塞任务处理。

## 重试、取消与事件

- max_attempts：1–20；默认指数退避，最大 900 秒。
- recover_expired_leases：按租户批量回收过期租约。
- 运行中取消先设置 cancel_requested，Node 停止进程后 acknowledge_cancel。
- 执行事件按 task_id + execution_id + sequence 唯一；相同内容重传幂等，不同内容冲突拒绝。
- 事件要求当前有效租约证明；大日志应放对象存储，事件仅保存有界结构化内容和引用。

队列无法保证外部副作用 exactly-once，任务处理器仍需业务幂等。

## 测试

```bash
python -m unittest discover -s tests -p 'test_postgres_agent_task_queue.py' -v
python -m unittest discover -s tests -p 'test_postgres_webhook_queue.py' -v
python -m unittest discover -s tests -v
```

测试依赖 LAB_TEST_POSTGRES_DSN。没有 DSN 时测试会 skipped，不能将 skipped 误报为 PostgreSQL 集成通过。

## 当前边界与下一步

本模块提供持久化队列，不含 Node 注册、身份认证、HTTP API、长轮询、调度器进程或管理 UI。下一步 LAB-005I-01B 实现一次性 enrollment code、稳定 node_id、instance_id、心跳、Runtime 版本/能力登记及管理员审批；01C 再提供受认证的 HTTPS 任务协议。

当前初始化使用 CREATE TABLE IF NOT EXISTS，适合本实验迭代；生产环境需由独立 migration 工具管理 schema 版本。
