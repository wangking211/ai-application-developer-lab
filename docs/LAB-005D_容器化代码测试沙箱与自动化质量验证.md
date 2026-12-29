# LAB-005D：容器化代码测试沙箱与自动化质量验证

**前置实验：LAB-005A、005B、005C｜建议学时：6—8 学时**

## 1. 实验目标

让研发团队能够在隔离容器中运行管理员批准的测试配置，获取可追踪的测试结果，并把失败信息交还研发流程。

本阶段不是通用命令执行器。Agent 只能选择已登记的 test profile，不能提交 shell 命令、容器镜像、挂载路径、环境变量或 Docker 参数。

## 2. 安全执行架构

    Assigned Worktree
       -> Agent requests test profile ID
       -> ToolRouter high-risk approval
       -> ContainerTestRunner
       -> Digest-pinned image
       -> No network / read-only root
       -> Drop capabilities / no-new-privileges
       -> Resource limits / bounded output
       -> Test result + output + exit code
       -> Quality review / repair task

## 3. 固定测试配置

TestProfile 由管理员在服务端注册，必须使用 SHA-256 digest 固定镜像：

    from lab_app.agent.sandbox import TestProfile

    profile = TestProfile(
        profile_id="python-unit",
        image="registry.example.com/python-test@sha256:<64-hex-digest>",
        argv=("python", "-m", "unittest", "discover", "-s", "tests"),
        timeout_seconds=600,
        memory_limit="1g",
        cpu_limit="2",
        pids_limit=128,
    )

镜像需提前通过可信供应链拉取和扫描；运行时使用 --pull=never，避免容器引擎隐式联网拉取。测试命令由管理员审核并固定，Agent 只能请求 profile_id。

## 4. 运行方式

    from lab_app.agent.sandbox import ContainerTestRunner

    runner = ContainerTestRunner(
        workspace_manager,
        [profile],
        engine="docker",  # 或管理员安装并验证的 rootless podman
    )
    result = runner.run(
        profile_id="python-unit",
        workspace_id=assigned_workspace_id,
        tenant_id=trusted_tenant_id,
    )
    print(result["status"], result["exit_code"])
    print(result["output"])

真实执行应通过 build_sandbox_test_tool_router 暴露的 sandbox_run_test_profile 工具，并由同租户独立审批人批准后启动。该工具仅允许已登记 tenant 范围，跨租户请求在审批排队前拒绝。

## 5. 默认容器约束

运行器固定注入以下约束：

- --network=none：容器无网络。
- --pull=never：不在任务执行时拉取镜像。
- --read-only：容器根文件系统只读。
- --cap-drop=ALL：移除 Linux capabilities。
- --security-opt=no-new-privileges：禁止提权。
- --pids-limit、--memory、--cpus：限制进程、内存和 CPU。
- /tmp 使用有容量限制的 noexec/nosuid tmpfs。
- 只将对应 Worktree 挂载到 /workspace。
- 不挂载 Docker socket、宿主机 home、SSH 目录或云凭据。
- 输出限制 512 KiB，运行超时最多 1 小时。

## 6. 重要生产安全限制

容器参数不是完整的生产安全证明。生产环境必须：

1. 使用 rootless Podman 或 rootless Docker；禁止让不可信 Agent 连接宿主机 rootful Docker socket。
2. 使用受控、扫描过的镜像，并固定 digest。
3. 为容器引擎配置 seccomp、AppArmor/SELinux、用户命名空间和磁盘配额。
4. 只挂载当前任务 Worktree；不得挂载仓库主目录、宿主机凭据或共享目录。
5. 对 Worktree 进行敏感文件扫描，禁止将真实密钥、生产数据和环境变量文件放入任务上下文。
6. 评估 Worktree 中 Git 元数据与远程地址的暴露。当前 LAB-005B Worktree 的 Git 元数据可能引用宿主机公共 Git 目录；容器只挂载 Worktree 时，容器内不保证 Git 操作可用。不得为方便而直接挂载整个主仓库或宿主机 .git 目录。
7. 对容器运行时、镜像供应链和主机内核进行安全维护。

当前代码是教学级容器启动器，不是经过安全认证的沙箱。rootless 容器引擎、宿主机策略和供应链配置必须由部署环境实际落实，不能仅凭本模块的参数就宣称已达到生产隔离。

## 7. 测试

无需 Docker/Podman 即可运行单元测试；测试使用 fake container executable 检查命令参数和超时逻辑：

    python -m unittest discover -s tests -p 'test_sandbox.py' -v
    python -m unittest discover -s tests -v

覆盖：
- 镜像必须 digest 固定。
- 网络关闭、根文件系统只读、capability 清空、提权保护和资源限制参数。
- 只允许运行登记的 profile。
- 任务 Worktree 和租户校验。
- 审批前不启动容器。
- 跨租户请求不进入审批队列。
- 超时终止容器引擎进程。

## 8. 下一阶段 LAB-005E

- 测试证据标准化：JUnit XML、覆盖率、静态扫描和依赖风险。
- 失败分类与 Agent 修复任务生成。
- 修复次数、测试预算和循环停止条件。
- Diff 与测试证据关联。
- 人工审核后才允许合并到目标分支。
- 持久化运行记录、Artifact 和审计日志。
