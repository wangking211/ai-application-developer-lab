# LAB-005C：真实 AI 编程 Agent 接入与受控执行

**前置实验：LAB-005A、LAB-005B｜建议学时：8—10 学时**

## 1. 实验目标

将 Codex、OpenCode 等外部编程 Agent 接入已有的研发工作区与 ToolRouter 治理体系。重点不是让模型任意执行命令，而是让可信应用为已审核的研发任务分配固定 Agent、固定 Worktree 和受控执行参数。

本阶段交付：
- 外部 Agent 命令配置与注册。
- Agent 执行时绑定 tenant、workspace、agent_id。
- 子进程在指定 Worktree 目录启动。
- 输出流采集、大小限制、超时、取消和执行记录。
- 通过 ToolRouter 对真实 Agent 启动执行独立审批。
- 离线 Python mock 进程测试，不依赖真实 Codex/OpenCode 登录。

## 2. 架构与信任边界

```mermaid
flowchart TD
  A[LAB-005A Approved Delivery] --> B[LAB-005B Workspace Assignment]
  B --> C[Trusted Agent Registry]
  C --> D[ToolRouter High-Risk Approval]
  D -->|Approved| E[CodingAgentRunner]
  D -->|Rejected| X[No Process Started]
  E --> F[Configured Executable + Fixed Args]
  F --> G[Assigned Worktree CWD]
  G --> H[Output / Exit / Timeout / Cancel]
  H --> I[Execution Record]
  I --> J[Human Review of Diff]
  J --> K[LAB-005D Test & Evidence]
```

信任边界：
- Agent ID、可执行程序、参数模板、环境变量、超时和输出限制均由管理员配置。
- LLM 只能提供 prompt；不能选择 executable、argv、workspace 路径或 tenant。
- 工作区由 LAB-005B 的可信应用流程创建并绑定。
- Agent 启动被视为高风险操作，必须经过 ToolRouter 独立审批。租户范围在工具注册时预先限定，跨租户请求不能生成待审批记录。
- Agent 执行结果不能自动合并、推送、发布或部署。

## 3. 当前实现

核心文件：`lab_app/agent/coding_agent.py`

### Agent 配置

`AgentCommandConfig` 使用可信管理员配置的 executable 和 argv_template。模板仅允许 `{workspace}` 与 `{prompt}` 两个占位符。必须明确传入 prompt，禁止从模型输出动态拼接额外参数。

```python
import sys
from lab_app.agent.coding_agent import AgentCommandConfig

offline_agent = AgentCommandConfig(
    agent_id="python-demo",
    executable=sys.executable,
    argv_template=("-c", "import sys; print(sys.argv[1])", "{prompt}"),
    timeout_seconds=30,
    max_output_bytes=8192,
)
```

该示例只用于测试运行器，不是编程 Agent。Codex / OpenCode 的实际 CLI 参数会随版本变化，管理员应先在目标机器验证所安装版本的非交互模式、工作目录参数、沙箱参数及输出模式，再把固定参数写入配置；不能让 LLM 生成这些参数。

### 执行与流式输出

```python
from lab_app.agent.coding_agent import CodingAgentRunner

runner = CodingAgentRunner(workspace_manager, [offline_agent])
result = runner.run(
    agent_id="python-demo",
    workspace_id=assigned_workspace_id,
    tenant_id=trusted_tenant_id,
    prompt="请在当前工作区实现已审核的任务，并说明修改内容。",
    on_output=lambda chunk: print(chunk, end=""),
)
print(result["status"], result["exit_code"])
```

真实应用不应让用户或模型直接调用 `runner.run`；应使用 `build_coding_agent_tool_router` 注册的高风险工具，由 ToolRouter 完成角色检查、审批与执行。

## 4. ToolRouter 审批

`build_coding_agent_tool_router(runner, workspace_registry)` 注册：
- `coding_agent_execute`：engineering_lead 角色可提交；high risk；必须由同租户独立 approver/admin 审批。
- workspace 必须存在于可信 workspace registry，且 tenant 匹配。Router 注册时将 registry 的租户范围固化为 allowed_tenants，在请求进入审批队列前完成租户级拒绝；新增租户后必须通过可信管理流程刷新 Router。
- 审批之前不创建子进程。
- 审批后 runner 只使用已登记的 Agent 配置和绑定的 Worktree。

审批记录与执行记录当前仍由 ToolRouter / runner 保存在内存中。服务重启后的任务恢复、持久化日志和分布式锁不在本实验范围。

## 5. 进程治理

- 使用 argv 数组和 `shell=False`，不调用 shell。
- 子进程 cwd 固定为被分配 Worktree。
- 不继承父进程全部环境变量；只提供最小运行环境和管理员显式配置的 extra_env。
- 不向 Agent 自动暴露宿主机 API Key、云凭据或 Git 主仓库凭据。
- 输出限制默认不超过 512 KiB；prompt 限制 64 KiB。
- 执行超时最多 1 小时；超时或取消时终止进程/进程组。
- 记录 execution_id、tenant、workspace、agent、状态、开始/结束时间、退出码和有界输出。
- 不支持 Agent 自行选择工具、启动第二个未登记 Agent 或创建工作区。

**重要安全说明：** 设置 cwd 为 Worktree 并不等于操作系统沙箱。当前运行器不是容器隔离，也不能阻止进程通过绝对路径、网络、子进程或系统权限访问 Worktree 以外的资源。生产环境必须在独立容器/虚拟机/OS 用户下运行，挂载范围仅包括任务 Worktree 和明确允许的工具目录，并设置网络策略、CPU/内存/PID/磁盘配额、只读系统目录和凭据代理。不要在共享宿主机上把本实验运行器直接当成安全边界。

## 6. 测试

```bash
python -m unittest discover -s tests -p 'test_coding_agent.py' -v
python -m unittest discover -s tests -p 'test_workspace.py' -v
python -m unittest discover -s tests -v
```

测试覆盖：
- 子进程在指定 Worktree 中运行。
- 流式输出采集。
- 未登记 Agent 和跨租户工作区拒绝。
- 无输出进程仍能按时超时。
- 输出超限时终止进程。
- ToolRouter 审批前不启动 Agent，审批后才启动。
- 跨租户 Agent 执行请求拒绝。

## 7. 下一阶段 LAB-005D

1. 容器化 Agent Sandbox：独立 OS 身份、文件系统挂载、网络策略和资源配额。
2. Codex / OpenCode 版本探测与适配器契约测试。
3. Agent Node 心跳、能力登记和任务租约。
4. 持久化任务队列、运行状态、事件日志和断点恢复。
5. 多 Agent 并发调度：任务依赖、Worktree 独占锁和资源预算。
6. 测试 Agent 在受限容器中运行测试命令并输出测试证据。
7. Diff 审核、人工批准、独立合并门禁。

## 8. 验收标准

- [ ] Agent 只能从管理员注册表中选择。
- [ ] 每次执行都绑定一个已分配 Worktree。
- [ ] prompt 不能注入 executable、工作目录或 argv 参数。
- [ ] 启动前必须经过独立高风险审批。
- [ ] 输出流、超时、取消和输出大小限制有效。
- [ ] 跨租户执行请求被拒绝。
- [ ] 自动化测试通过。
- [ ] 明确记录尚未具备 OS 级沙箱隔离，不能误用于生产环境。
