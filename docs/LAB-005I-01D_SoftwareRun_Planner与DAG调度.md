# LAB-005I-01D：SoftwareRun Planner 与 DAG 调度

状态：实现与 PostgreSQL 集成测试已提交，等待最终 CI 验收。

## 1. 目标

把 LAB-005A 的结构化软件研发方案转成可持久化 SoftwareRun 与 Artifact，并在独立人工批准后，基于 LAB-005B WorkspaceManager 创建隔离 Worktree，再把开发、测试和质量审核任务组成 DAG，交由 01A Queue 和 01C Node API 调度。

实现：
- lab_app/agent/postgres_software_run_planner.py
- tests/test_postgres_software_run_planner.py
- PostgresAgentTaskQueue.enqueue_batch / assign_workspace / activate_run_tasks

## 2. SoftwareRun 生命周期

```mermaid
stateDiagram-v2
  [*] --> awaiting_plan_review
  awaiting_plan_review --> approved_for_workspace: independent plan approval
  awaiting_plan_review --> rejected: reviewer rejects
  approved_for_workspace --> queued: Worktrees created and DAG activated
  queued --> running
  running --> queued: retry_wait only
  running --> awaiting_change_review: all tasks succeeded
  queued --> failed: dependency or workspace failure
  running --> failed: dead letter / terminal failure
  queued --> cancelled
```

计划审批和代码变更审批是两个不同门禁：
1. 计划审批：确认需求、架构、实施工作项和测试计划，之后才允许创建 Worktree。
2. 变更审批：代码和测试完成后，进入 LAB-005F Diff/Change Manifest 审核，批准后才进入 Draft PR。

任何一个门禁都不自动授权 merge、release 或 deployment。

## 3. 持久化模型

- software_runs：租户、项目、请求、状态、计划审核门禁、交付清单和调度映射。
- software_artifacts：需求、架构、开发计划、测试计划、质量报告和交付清单，保存 content_sha256。
- agent_tasks：由 01A 队列管理。
- agent_task_dependencies：由 01A 队列管理。
- workspace_records：由 005B WorkspaceManager 管理。

所有查询都必须带 tenant_id。审批前会重新计算每个 Artifact 的 SHA-256；任何内容被篡改都会阻止批准。

## 4. 计划创建与审批

```python
planner = PostgresSoftwareRunPlanner(store, queue, workspace_manager)
run = planner.create_run({
    "project_id": "project-1",
    "tenant_id": "tenant-a",
    "requester_id": "user-1",
    "title": "Build service",
    "goal": "Deliver a tested service",
    "scope_in": ["API", "Tests"],
    "acceptance_criteria": ["API returns expected response"],
    "repository_url": "https://github.com/org/repo",
    "target_branch": "main",
})
```

create_run 调用 LAB-005A 固定 Agent Team 生成六类 Artifact，并将状态设为 awaiting_plan_review。它不创建工作区，也不启动 Node 任务。

独立 reviewer 必须属于相同 tenant，不能是 requester，并具备 reviewer / project_owner / engineering_lead 角色：

```python
approved = planner.approve_plan(
    tenant_id="tenant-a",
    run_id=run["run_id"],
    reviewer={
        "user_id": "reviewer-2",
        "tenant_id": "tenant-a",
        "roles": ["engineering_lead"],
    },
    approved=True,
    comment="Plan reviewed",
)
```

## 5. DAG 生成与 Worktree

schedule_approved_run 要求：
- SoftwareRun 已处于 approved_for_workspace。
- repository_id 在可信仓库注册表中。
- 仓库 tenant 和 project 与 SoftwareRun 一致。
- 使用已审核的 target_branch。

这里的 WorkspaceManager 仅用于服务端验证仓库登记和项目归属，不创建 Worktree。Planner 将 repository_id、target_branch 和任务内容写入任务 payload。执行节点必须在本地预先注册同一个 repository_id，并在领取任务后创建 Worktree。

Planner 将开发工作项映射为 coding task，将测试用例映射为 test task，并生成最终 quality-review task：
- coding task 之间按 work_item.depends_on 建立依赖。
- 每个 test task 依赖对应 coding task。
- quality-review task 依赖全部 test task（无测试任务时依赖 coding tasks）。
- coding task 使用 coding capability；test 使用 test；quality-review 使用 review。

任务领取后，执行 Node 在本机为 coding task 创建独立 Worktree，并通过带租约与 Fencing Token 的 API 将 workspace_id 绑定到任务，再启动 Agent。对应 test task 在 coding 成功后自动继承该 workspace_id 和 affinity_node_id，只能由同一 Node 领取，从而复用本机 Worktree。不同独立 coding task 不共享可写目录。

任务批次在 SoftwareRun 和 Artifact 持久化后统一激活。Node 领取 coding task 后创建本地工作区；在 workspace_id 成功绑定前，coding/test task 不允许进入 running 状态。

若 Node 本地 Worktree 创建失败，Node 应将任务标记失败并按重试策略处理；不可把本机路径上传给 Server。

## 6. 进度与失败传播

refresh_run_status：
- 将依赖 failed / dead_letter / cancelled 的后继 queued/retry_wait 任务递归标记为 failed。
- 任意任务 terminal failure 时，SoftwareRun 进入 failed。
- 有 claimed/running/cancel_requested 时进入 running。
- 所有任务 succeeded 后进入 awaiting_change_review。
- 不会自动批准代码变更或创建 PR。

任务预算与重试由 01A 控制；Node 执行由 01C 控制。

## 7. 测试

```bash
python -m unittest discover -s tests -p 'test_postgres_software_run_planner.py' -v
python -m unittest discover -s tests -p 'test_postgres_agent_task_queue.py' -v
python -m unittest discover -s tests -v
```

覆盖：
- 计划和六类 Artifact 持久化。
- 计划批准前禁止调度。
- 自我审批和跨租户审批拒绝。
- Artifact 哈希篡改阻断审批。
- 开发、测试、质量审核 DAG 生成。
- 独立 Worktree 分配和测试工作区复用。
- 任务完成后状态进入 awaiting_change_review。
- 失败依赖递归传播并使 SoftwareRun 失败。

测试依赖 LAB_TEST_POSTGRES_DSN；无 DSN 时 skipped 不能视为 PostgreSQL 集成通过。

## 8. 当前边界

- LAB-005A 的团队产物仍由当前固定 Python Handler 生成；本模块不声称它们已由真实 LLM Agent 生成。
- 任务调度与状态持久化已具备；真实 Codex/OpenCode 执行仍依赖 Node 部署、Runtime 审批和 Sandbox 环境。
- WorkspaceManager 的仓库注册必须由可信管理员在 Server 与每个执行 Node 分别完成；同一 repository_id 必须映射到各自受控的本地 checkout。
- 本模块不自动 merge、release 或 deploy。
- 当前是教学/试点实现，生产迁移仍需正式 schema migration、数据库权限和恢复演练。

## 9. 下一步

LAB-005I-01E：双 Agent Node 端到端试点。用两个真实 Node 注册、批准 Codex/OpenCode Runtime，跑通一条真实需求从计划审批、Worktree、开发、Sandbox 测试、质量审核到 Draft PR 的闭环，并注入 Node 掉线、租约过期、重复事件和任务取消故障。
