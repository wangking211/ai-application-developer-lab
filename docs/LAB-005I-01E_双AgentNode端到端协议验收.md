# LAB-005I-01E：双 Agent Node 端到端协议验收

状态：PostgreSQL-backed E2E 自动化测试已提交，等待 CI 验收。

## 1. 目标

验证 01A Queue、01B Node Registry、01C HTTPS API、01D SoftwareRun Planner 在两个独立 Node 身份下的端到端协作：
- 两个 Node 分别注册并取得独立凭据。
- 分别报告并获批 Codex / OpenCode Runtime。
- 从同一 SoftwareRun 领取不同 coding tasks。
- 各自创建本地 Worktree 并通过 Fencing API 绑定。
- 测试任务继承 coding task 的 workspace_id 和 Node affinity。
- 质量审核任务等待全部测试完成。
- 跨 Node 访问对方正在执行的任务被拒绝。
- 最终 SoftwareRun 进入 awaiting_change_review。

实现：
- tests/test_agent_node_two_node_e2e.py

## 2. 关键分布式边界

**Server 不创建远程 Node 的本地 Worktree。**

- Server 维护仓库授权、SoftwareRun、DAG、任务队列和 Node 身份。
- Node 在本机注册 repository_id 对应的受控 checkout。
- Node 领取 coding task 后，在本机创建 Worktree。
- Node 调用 POST /api/agent-nodes/tasks/{task_id}/workspace 绑定 workspace_id。
- coding/test task 只有在绑定 workspace 后才能 start。
- workspace_id 只是 Node 本地工作区的 opaque identifier，Server 不接收本机绝对路径。

### 依赖任务的 Node affinity

coding task 成功后，队列将其 workspace_id 与 affinity_node_id 传给直接依赖的 coding/test task：
- 后继任务只能由同一 node_id 领取。
- Node 进程重启后 instance_id 可变化，但同一 node_id 可继续使用持久化的本地工作区。
- 不同 Node 的独立 coding tasks 使用独立 Worktree。
- coding/test task 最多允许一个 workspace predecessor；多父依赖需要后续引入 patch/artifact merge 工作流，不允许静默拼接多个本地工作区。

这样可以避免 Node A 创建的路径被错误地交给 Node B 使用。

## 3. E2E 测试场景

测试通过真实 PostgreSQL、真实 Registry、Task Queue、Planner 和 FastAPI TestClient 执行协议；Node 本地 Worktree provisioner 使用 FakeWorkspaceManager 模拟，不执行真实 Git CLI 或 Codex/OpenCode 二进制。

步骤：
1. 注册 Node A / Node B，分别取得不同 node_secret。
2. Node A 报告 Codex 1.0.0；Node B 报告 OpenCode 1.0.0。
3. 管理员批准 coding/test/review 能力。
4. 创建 SoftwareRun，独立 reviewer 批准计划。
5. Planner 创建 coding/test/review DAG。
6. Node A 和 Node B 各领取一个独立 coding task。
7. 验证 Node B 无权读取 Node A 的活动任务。
8. 两个 Node 分别创建并绑定本地 workspace，启动并完成 coding task。
9. 测试任务分别继承各自父任务的 workspace_id 和 node affinity。
10. 两个 Node 完成各自测试任务。
11. 质量审核任务在所有测试成功后领取并完成。
12. SoftwareRun 进入 awaiting_change_review；两个 Node 并发计数归零。

## 4. 测试命令

```bash
python -m unittest discover -s tests -p 'test_agent_node_two_node_e2e.py' -v
python -m unittest discover -s tests -p 'test_postgres_agent_task_queue.py' -v
python -m unittest discover -s tests -p 'test_postgres_software_run_planner.py' -v
python -m unittest discover -s tests -v
```

必须配置 LAB_TEST_POSTGRES_DSN。无 DSN 时 skipped 不等于 E2E 通过。

## 5. 本阶段验收边界

当前 E2E 是双 Node 身份与 API/队列协议集成测试，不是两台真实机器部署：
- 未实际启动远程 Node daemon。
- 未实际执行 Codex CLI 或 OpenCode CLI。
- Worktree 使用 FakeWorkspaceManager，不代表已验证真实 Git Worktree 的跨机器恢复。
- 未接入生产 Secret Manager、mTLS、节点证书或网络 ACL。
- 未执行真实项目的代码修改、Sandbox 测试或 Draft PR。

## 6. 下一阶段：LAB-005I-02 真实 Node Runtime Agent

在两台实际设备/虚拟机分别部署 Node Runtime：
1. Node enrollment CLI 与 Secret Store。
2. HTTPS API client、长轮询、heartbeat、lease renewal。
3. 本机 repository checkout 注册与 Worktree 生命周期。
4. CodingAgentRunner 适配已批准 Codex/OpenCode CLI。
5. ContainerTestRunner 适配固定 digest 测试镜像。
6. 执行期间持续续租、轮询取消、输出事件回传。
7. Node 崩溃、断网、重启、磁盘清理和任务恢复演练。
8. 真实仓库完成一条端到端研发任务，生成测试证据与 Draft PR。

生产试点前仍需安全评审与部署验收；不能将本阶段的 Fake Node E2E 描述为真实双机已上线。
