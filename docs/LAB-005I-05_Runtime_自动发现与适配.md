# LAB-005I-05：Codex / OpenCode Runtime 自动发现

状态：已实现只读 Runtime 发现与版本探测；不自动安装、不自动登录、不自动执行任务，也不自动修改 Node 配置。

## 1. 命令

```bash
python -m lab_app.agent.node_cli discover
python -m lab_app.agent.node_cli discover --runtime codex
python -m lab_app.agent.node_cli discover --runtime opencode
```

发现过程：
1. 只检查管理员允许列表中的 `codex`、`opencode` 可执行文件。
2. 使用 PATH 查找实际 executable。
3. 使用无交互、限时的 `--version` 探测版本。
4. 输出 executable、version 和状态。
5. 对缺失、超时、执行失败分别报告，不阻断 Node 服务。

## 2. 安全边界

- Discovery 不是 Runtime 安装器。
- 不执行模型任务、不创建 Worktree、不调用外部工具。
- 不尝试读取、导出或复制开发者个人 OAuth 文件。
- 探测进程不继承父进程环境变量，只传入最小 PATH、NO_COLOR 和 GIT_TERMINAL_PROMPT。
- 只允许固定 Runtime ID，不接受用户传入任意命令。
- 发现到可执行文件不代表该服务账户已经完成认证。
- 版本探测成功不代表该 Runtime 的 CLI 参数、权限、模型配置和输出协议已适配。

## 3. 配置流程

先执行 discover 并保存结果，管理员确认：
- executable 路径属于预期安装位置。
- Runtime 版本符合组织批准版本。
- 认证方式适合无人值守服务账户。
- argv_template 与该版本 CLI 文档匹配。
- Worktree 访问范围和网络权限符合任务要求。

随后在 Node JSON 中显式配置 `runtime_id`、`runtime_version`、`coding_agent.executable` 和 `coding_agent.argv_template`。不要根据模型输出动态拼接可执行文件或命令行参数。

当前 CodingAgentRunner 已使用 shell=False、固定可执行文件、管理员配置的 argv template、固定 Worktree cwd、最小环境和输出/超时限制。Discovery 只负责发现和报告，不会覆盖这些安全控制。

## 4. 下一步 Runtime Adapter

下一阶段应分别为 Codex 与 OpenCode 建立版本化 Adapter：
- 官方 CLI 版本识别。
- 受支持的命令参数模板。
- 非交互式认证检测。
- JSON/事件输出解析。
- 中断与超时处理。
- 工具权限和网络权限基线。
- 兼容性测试矩阵。

在 Adapter 完成之前，不能将某个 Runtime 的发现状态标记为“可执行任务”；必须先通过真实 CLI smoke test 和最小任务验收。
