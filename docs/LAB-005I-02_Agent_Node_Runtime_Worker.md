# LAB-005I-02：Agent Node Runtime Worker

状态：Worker 与 HTTPS API Client 已提交，等待 CI 验收。当前为可嵌入 Python 服务的执行组件，不是已打包的 Windows/Linux 安装程序。

## 1. 目标

将 01C Node API 与现有 LAB-005B WorkspaceManager、005C CodingAgentRunner、005D ContainerTestRunner 连接起来，使 Agent Node 能够：
- 注册/激活进程实例。
- 报告已安装的 Agent Runtime。
- 长轮询领取一个 Runtime 的任务。
- 在本机创建或恢复 Worktree。
- 在启动任务前绑定 workspace_id。
- 执行 coding/test/review handler。
- 流式回传有界执行事件。
- 长任务自动续租和刷新心跳。
- 轮询 cancel_requested 并停止执行。
- 完成、失败或确认取消。

实现：
- lab_app/agent/agent_node_worker.py
- tests/test_agent_node_worker.py
- ContainerTestRunner 增加 cancel_event 与 on_output 支持。

## 2. 安装与本机目录

每个 Node 都应有独立的本地工作目录和持久化状态：
- 一个管理员批准的本地 Git checkout。
- 一个仅该 Node 可写的 Worktree root。
- 本地 WorkspaceManager 元数据存储（建议 SQLite + 持久化磁盘）。
- 已安装并由管理员登记的 Codex/OpenCode CLI。
- 经扫描并 digest 固定的测试镜像。
- Node Secret Store。

Node 不需要连接 MindOS 的业务数据库，也不能读取其他 Node 的本地目录。

## 3. 注册与身份

通过一次性 enrollment code 注册：

```python
from lab_app.agent.agent_node_worker import AgentNodeApiClient

registration = AgentNodeApiClient.enroll(
    base_url="https://mindos.example.com",
    enrollment_code=ONE_TIME_ENROLLMENT_CODE,
    instance_id="node-a-boot-<random>",
    os_arch="linux-x86_64",
)
node_id = registration["node"]["node_id"]
node_secret = registration["node_secret"]  # 只返回一次
```

必须立即把 node_secret 写入 OS Secret Store / 企业密钥管理器；不要写入源码、普通 .env 文件、shell history、日志或容器镜像。Node Secret 泄露后应由管理员撤销 Node 并重新 enrollment。

AgentNodeApiClient 只允许 HTTPS；HTTP 仅允许明确的 loopback 地址用于本机测试。TLS 证书验证使用 Python 默认安全配置，不提供关闭验证选项。

## 4. 本机 WorkspaceManager

每台 Node 都需要把相同的 repository_id 注册到自己的本地 checkout：

```python
from lab_app.agent.workspace import WorkspaceManager
from lab_app.agent.state_store import SQLiteStateStore

local_state = SQLiteStateStore("/var/lib/mindos-agent/node-state.sqlite3")
workspace_manager = WorkspaceManager(
    "/var/lib/mindos-agent/worktrees",
    state_store=local_state,
)
workspace_manager.register_repository(
    repository_id="repo-pilot",
    tenant_id="tenant-a",
    project_id="project-1",
    local_path="/srv/git/pilot-repository",
    default_branch="main",
)
```

Server 只下发 repository_id、target_branch 和任务内容；Node 在本机创建 Worktree。workspace_id 是不透明标识，本机绝对路径不会上传 Server。

依赖任务由队列设置 affinity_node_id 和继承 workspace_id，保证 test task 回到创建该 Worktree 的 Node。Node 重启后，WorkspaceManager 必须从持久化元数据恢复工作区。

## 5. 注册 Runtime 与执行配置

```python
from lab_app.agent.coding_agent import AgentCommandConfig, CodingAgentRunner
from lab_app.agent.sandbox import ContainerTestRunner, TestProfile

coding_runner = CodingAgentRunner(
    workspace_manager,
    [AgentCommandConfig(
        agent_id="codex",
        executable="/usr/local/bin/codex",
        argv_template=ADMIN_VERIFIED_CODEX_ARGV_TEMPLATE,
        timeout_seconds=1800,
        max_output_bytes=512 * 1024,
    )],
)

test_runner = ContainerTestRunner(
    workspace_manager,
    [TestProfile(
        profile_id="python-unit",
        image="registry.example.com/python-test@sha256:<64-hex-digest>",
        argv=("python", "-m", "unittest", "discover", "-s", "tests"),
        timeout_seconds=600,
    )],
    engine="/usr/bin/podman",
)
```

CLI 参数模板必须针对目标 Codex/OpenCode 版本在隔离环境中验证，固定 executable 和 argv，不允许模型选择 shell 命令或修改运行参数。上面是配置结构示例，不代表所有 CLI 版本都支持相同参数。

Runtime 报告后默认为未批准状态；管理员必须在服务端批准 Runtime 版本和 capabilities。Node 自己报告 capabilities 不会自动获得权限。

## 6. Worker 启动

```python
import threading
from lab_app.agent.agent_node_worker import AgentNodeApiClient, AgentNodeWorker

api = AgentNodeApiClient(
    base_url="https://mindos.example.com",
    node_id=NODE_ID_FROM_SECRET_STORE,
    node_secret=NODE_SECRET_FROM_SECRET_STORE,
)

worker = AgentNodeWorker(
    api_client=api,
    node_id=NODE_ID,
    instance_id=FRESH_RANDOM_INSTANCE_ID,
    tenant_id="tenant-a",
    runtime_id="codex",
    runtime_version="1.0.0",
    capabilities=["coding", "test", "review"],
    workspace_manager=workspace_manager,
    coding_runner=coding_runner,
    sandbox_runner=test_runner,
    test_profile_id="python-unit",
    review_handler=ADMIN_APPROVED_REVIEW_HANDLER,
    lease_seconds=60,
)

stop = threading.Event()
worker.run_forever(stop)
```

同一 Node 安装多个 Runtime 时，可以为每个 Runtime 创建独立 worker 实例/进程，但它们必须共享同一个 node_id、node_secret 和当前 instance_id。由一个 Node Supervisor 首先调用 activate_instance；后续 Runtime Worker 设置 activate_on_initialize=False，避免互相轮换 instance_id。每次 claim 只指定一个 runtime_id。每个任务拥有独立 execution_id 和租约 fencing token。

review_handler 必须由管理员配置为受控审核逻辑；没有审核处理器时，review task 会失败，不会假报成功。

## 7. 执行过程

- coding：本地 Worktree -> 绑定 workspace -> CodingAgentRunner -> output events -> complete/fail。
- test：复用父 coding task 的 Node-local Worktree -> ContainerTestRunner -> output events -> complete/fail。
- review：调用注入的 review_handler，不默认执行 Shell 或任意 Agent。
- 每隔 lease_seconds/3 自动续租并刷新 Node heartbeat。
- 轮询 cancel_requested；CodingAgentRunner 和 ContainerTestRunner 收到 cancel_event 后终止进程。
- 续租或事件回传失败时，Worker 停止本地执行并不再写回旧租约；Server 通过 lease recovery 收敛任务。
- 如果任务已有 Node-local workspace，失败重试和租约回收会保留 affinity_node_id，要求同一 node_id（可重启后的新 instance_id）继续使用该本地 Worktree；不能把本机 workspace_id 交给其他 Node。若 Node 永久下线，需执行受控的 Worktree/patch 迁移流程后再重新分配。
- 失败结果只上传错误类型和有界错误说明，不上传完整环境变量、密钥或本机路径。

## 8. 运行与运维注意事项

当前 Worker 是库级执行组件，尚未提供：
- CLI 命令、systemd unit、Windows Service 或 macOS launchd 配置。
- 自动下载/升级 Codex/OpenCode 的安装器。
- Secret Manager 的厂商适配器。
- Node 端本地日志轮转、磁盘配额和自动清理策略。
- 实际两台机器的部署验收。

部署时应以专用低权限 OS 用户运行 Worker；Node 本机只挂载该租户授权仓库和任务 Worktree；容器引擎使用 rootless 模式；禁止挂载 Docker socket、SSH 私钥、生产密钥和宿主机 home。

## 9. 测试

```bash
python -m unittest discover -s tests -p 'test_agent_node_worker.py' -v
python -m unittest discover -s tests -p 'test_sandbox.py' -v
python -m unittest discover -s tests -p 'test_agent_node_two_node_e2e.py' -v
python -m unittest discover -s tests -v
```

Unit tests 使用 Fake API/Runner 验证 Worker 流程；PostgreSQL E2E 使用真实服务端和 Fake Node-local Worktree。只有在两台实际设备上运行真实 Codex/OpenCode CLI 和 rootless Sandbox，并完成一条真实仓库研发任务，才算真实 Node 试点验收。
