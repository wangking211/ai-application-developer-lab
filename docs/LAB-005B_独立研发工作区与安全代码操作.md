# LAB-005B：独立研发工作区与安全代码操作

**前置实验：LAB-004H、LAB-005A｜建议学时：8—10 学时**

## 1. 实验目标

本实验将 AI 软件研发团队从“研发方案生成”推进到“隔离工作区中的受控代码操作”。学生将学习如何登记可信本地 Git 仓库、检查基线、创建独立 Worktree、执行受限文件读写，并通过 LAB-004H ToolRouter 对写操作进行审批。

完成后应能够：

1. 将 tenant、project、repository 与本地仓库路径建立可信映射。
2. 读取仓库 HEAD、默认分支、工作区状态及基线提交。
3. 为每个研发任务创建独立 Git Worktree 和任务分支。
4. 限制文件操作在 Worktree 内，阻止路径穿越、敏感文件访问和符号链接逃逸。
5. 通过 ToolRouter 执行只读操作，并对文件写入和工作区删除执行高风险审批。
6. 验证任务 Worktree 的变更不会直接污染源仓库工作目录。

## 2. 设计边界

```mermaid
flowchart TD
  A[可信应用注册本地仓库] --> B[Repository Baseline]
  B --> C[校验 tenant / project / repository]
  C --> D[创建独立 Worktree 与任务分支]
  D --> E[文件读取 / Git 状态]
  D --> F[文件写入请求]
  F --> G[ToolRouter 高风险审批]
  G -->|批准| H[写入当前任务 Worktree]
  G -->|拒绝| I[不执行写入]
  H --> J[变更状态与差异摘要]
  E --> J
  J --> K[后续 LAB-005C Agent 执行与 LAB-005D 测试]
```

### 当前明确不支持

- 不通过 URL 克隆远程仓库；仓库路径必须由可信应用管理员登记。
- 不执行 Shell、Python、Node、构建脚本、测试命令或任意 Git 命令。
- 不允许 Agent 直接访问源仓库工作目录。
- 不允许写入 `.git`、密钥、凭据和环境变量文件。
- 不提供自动 Commit、Push、Merge、Release 或 Deploy。
- 不自动创建不存在的父目录。
- 不将内存中的仓库注册和 Worktree 元数据当作持久化生产资产。

Git 调用使用固定命令参数列表、`shell=False`、超时与输出上限；模型不能传入任意命令参数。注册仓库路径是可信管理操作，不应暴露给 Agent 自行指定。

## 3. 运行实验

环境：Python 3.11+、Git。无需安装额外 Python 依赖。

```bash
python -m unittest discover -s tests -p 'test_workspace.py' -v
python -m unittest discover -s tests -p 'test_software_team.py' -v
python -m unittest discover -s tests -v
```

## 4. 快速开始

```python
from pathlib import Path
from lab_app.agent.workspace import WorkspaceManager

manager = WorkspaceManager("./.lab-workspaces")

# 此路径由可信应用配置，不得直接使用 Agent 提交的任意路径。
manager.register_repository(
    repository_id="course-service",
    tenant_id="tenant-a",
    project_id="project-a",
    local_path=Path("../course-service"),
    default_branch="main",
)

baseline = manager.inspect_repository(
    "course-service", tenant_id="tenant-a"
)
print(baseline)

workspace = manager.create_worktree(
    repository_id="course-service",
    tenant_id="tenant-a",
    project_id="project-a",
    task_id="add-course-archive",
)
print(workspace)

print(manager.read_file(
    workspace_id=workspace["workspace_id"],
    tenant_id="tenant-a",
    relative_path="README.md",
))
```

写入必须经过 ToolRouter，不应从 Agent handler 直接调用 `manager.write_file`：

```python
from lab_app.agent.workspace import build_workspace_tool_router
from lab_app.agent.tool_router import ActorContext

registry = {workspace["workspace_id"]: workspace}
router = build_workspace_tool_router(manager, registry)
developer = ActorContext("dev-01", "tenant-a", ("developer",))

pending = router.submit("workspace_write_file", {
    "workspace_id": workspace["workspace_id"],
    "relative_path": "src/example.py",
    "content": "print('hello')\\n",
}, developer)

# 返回 awaiting_approval 时尚未执行写入。
print(pending["status"])
```

由另一位同租户、具备 ToolRouter approver/admin 权限的审核人调用 `router.decide(..., approved=True)` 后，ToolRouter 才会执行文件写入。生产应用还应配置 `resolve_actor`，在审批时重新解析审核人的当前身份和角色。

## 5. 与 LAB-005A 的端到端衔接

`create_workspace_for_approved_delivery(...)` 是可信应用层桥接函数。它检查 LAB-005A 的审核状态、交付状态、可信 tenant 上下文，以及登记仓库的 project 归属；全部通过后才创建独立 Worktree。它不是 Agent 可直接调用的工具，不能接受 Agent 自报的 tenant/project 作为授权依据。

```python
from lab_app.agent.workspace import create_workspace_for_approved_delivery

workspace = create_workspace_for_approved_delivery(
    manager,
    approved_lab005a_result,
    repository_id="course-service",
    tenant_id=trusted_actor.tenant_id,
    task_id="implement-course-archive",
)
```

未审核、被拒绝、跨租户或项目不匹配的交付都不能创建工作区。

## 6. 关键 API

| API | 用途 |
|---|---|
| `register_repository` | 可信应用登记本地 Git 仓库 |
| `inspect_repository` | HEAD、分支、工作区状态、基线提交 |
| `create_worktree` | 创建独立任务分支与 Worktree |
| `read_file` | 受限 UTF-8 文件读取 |
| `write_file` | 受限文件写入，必须经 ToolRouter 审批 |
| `git_status` | 获取任务 Worktree 状态和 diff stat |
| `remove_worktree` | 删除隔离 Worktree 与任务分支，必须经审批 |

## 7. 安全策略

- 所有 Worktree 由服务端生成 workspace_id 和分支名。
- Worktree 必须位于管理员配置的 workspace_root 内。
- 文件路径必须是 POSIX 相对路径；拒绝绝对路径、`..`、Windows 反斜杠路径。
- 拒绝 `.git`、`.ssh`、`.aws`、`.kube`、`.env`、密钥和凭据文件。
- 拒绝符号链接文件、路径中的符号链接目录以及工作区根目录下预置的符号链接租户/项目目录。
- 单文件读写上限为 256 KiB；Git 输出上限为 128 KiB。
- Git 子进程有固定超时，禁用终端交互，不使用 Shell。
- 所有工作区读取、状态、写入和删除均需匹配可信 tenant。\n- ToolRouter 注册时将当前 workspace registry 中的 tenant 范围固化为 allowed_tenants；新增租户后必须通过可信管理流程重建/刷新 Router，避免跨租户请求先进入高风险审批队列。
- 文件写入与删除被标记为 high risk，必须通过独立 ToolRouter 审批。

**教学实现的限制：** 当前 Worktree 注册表、租户映射和 ToolRouter 审批状态保存在内存中；路径检查与文件 I/O 之间仍存在并发竞态窗口，不适合对抗恶意本机进程。生产环境应使用独立容器/OS 用户、只读挂载、原子安全文件操作、持久化授权记录、仓库级访问凭据隔离和更严格的沙箱策略。

## 8. 测试覆盖

`tests/test_workspace.py` 覆盖：

- 本地 Git 仓库基线检查与 Worktree 创建。
- 工作区文件修改不影响源仓库工作目录。
- 跨租户访问和错误项目绑定拒绝。
- 路径穿越、绝对路径、Windows 路径拒绝。
- 敏感文件与 Git 元数据访问拒绝。
- 符号链接文件、目录及预置工作区父目录逃逸拒绝。
- 文件大小与父目录限制。
- ToolRouter 写操作审批前无副作用，审批后仅修改 Worktree。
- 跨租户 ToolRouter 访问拒绝。
- Worktree 受控删除。

## 9. 下一阶段 LAB-005C

在本阶段安全工作区基础上接入 Codex / OpenCode 等真实研发 Agent：

1. Agent Node 连接与能力登记。
2. 每个 Agent Task 绑定一个 workspace_id。
3. Agent 只能在被分配的 Worktree 内工作。
4. 统一任务协议：输入文件、目标、限制、完成标准、输出证据。
5. 流式日志、超时、取消、失败重试和断点续跑。
6. Agent 只能通过 ToolRouter 获取文件和工作区能力。
7. 不向 Agent 暴露主仓库凭据，不允许 Agent 自行创建任意工作区。
8. 代码执行沙箱和测试执行权限另设审批与资源限制。

## 10. 验收标准

- [ ] 本地仓库可登记并读取基线信息。
- [ ] 不同任务生成不同 Worktree 和分支。
- [ ] Worktree 修改不影响源仓库工作目录。
- [ ] 租户和项目归属校验生效。
- [ ] 路径穿越、敏感文件、符号链接测试通过。
- [ ] 只读工具可正常调用。
- [ ] 写入在审批前不发生，审批后只作用于对应 Worktree。
- [ ] 删除 Worktree 需要独立高风险审批。
- [ ] 单项和全量自动化测试通过。
