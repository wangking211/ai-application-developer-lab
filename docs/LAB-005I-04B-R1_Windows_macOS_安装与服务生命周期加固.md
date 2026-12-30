# LAB-005I-04B-R1：Windows / macOS 安装与服务生命周期加固

状态：实施中。R1-01 实例隔离整改已提交；R1-04 升级事务初版已提交，CI 与真实系统验收待完成。

## 1. 背景与范围

仓库当前已有 Windows PowerShell 安装/卸载脚本、macOS 安装/卸载脚本、LaunchDaemon plist、WinSW service XML 和静态测试。本任务只加固跨平台安装与服务管理，不进入 LAB-005I-05 Runtime 自动发现。

目标：多实例隔离、服务身份安全、升级事务化、回滚、卸载正确性和真实平台验收。

## 2. 已确认问题

1. Windows 所有实例共用 `C:\MindOSAgent\current`，macOS 所有实例共用 `/opt/mindos-agent/current`。单实例升级可能改变其他实例正在运行的代码版本。
2. macOS uninstall.sh 将 PLIST 初始化为空字符串，随后执行 `rm -f "$PLIST"`，没有删除目标实例 plist。
3. Windows WinSW 服务注册后，服务账户仍需人工设置；服务 XML 配置 Automatic，必须防止身份未核验时意外启动。
4. Windows Junction / macOS symlink 切换缺少一致的自动健康检查与回滚事务。
5. macOS Keychain 在 LaunchDaemon 非交互上下文的访问尚未真实验证。
6. 当前跨平台测试主要是静态文本检查，不能代替目标操作系统运行验收。

## 3. 架构约束

- 继续复用同一 Node Runtime、CLI、配置 Schema、Enrollment、状态模型和任务协议。
- 平台差异只放在 Installer、Service Adapter、Credential Adapter。
- 每个 Node 实例必须有独立的 instance id、配置、Secret、SQLite 状态、日志、Worktree 和 Git checkout。
- 版本目录只读；运行数据不得写入 release 目录。
- 多实例升级不得改变其他实例的运行版本；明确支持实例级版本绑定。
- 不复制 Node Secret，不因升级重新 Enrollment。
- 卸载默认只移除指定实例服务与程序关联，不删除配置、凭据、状态、Worktree、Git checkout。
- 不默认以 Windows LocalSystem 或 macOS root 运行 Node Worker。

## 4. Windows 整改

### 4.1 实例级运行版本

- 将当前单一 current Junction 改为实例级路径，例如 `instances/<instance>/current`，或实现等效的、经过测试的实例版本绑定。
- 每个 WinSW XML 的 executable / workingdirectory 必须绑定该实例的 release。
- 升级 node-a 不得改变 node-b 的 executable、workingdirectory 或当前版本。
- 共享 release 可以保留，但清理时必须确认无服务引用。

### 4.2 服务账户安全

- 服务注册默认 Disabled / Manual，身份核验通过前不得设为 Automatic 或启动。
- 明确拒绝 LocalSystem。
- 提供专用服务账户配置和权限检查；密码不得写入脚本参数、日志或配置文件。
- Credential Manager 的写入、读取和 Worker 运行必须使用同一 Windows 身份。
- 提供服务身份、目录 ACL、Git、Runtime 可执行文件权限诊断命令。
- 服务启动前检查 Node 已完成 Enrollment 且已通过管理员批准；否则保持停止。

### 4.3 升级事务

- 记录旧 release、当前实例绑定、服务启动类型和运行状态。
- 停止指定实例服务并确认进程退出。
- 构建新 release，执行依赖安装、compileall 和健康检查。
- 仅切换指定实例绑定；失败时恢复旧绑定和服务状态。
- SQLite、Worktree、Git checkout、配置与凭据不属于 release，不得覆盖或删除。
- 多实例共享 release 清理必须做引用检查。

### 4.4 卸载

- 仅删除目标实例 WinSW 服务注册、实例级绑定和实例专属日志（日志默认可保留，须显式选择删除）。
- 共享 release 仅在无服务引用时清理。
- 保留 ProgramData 配置、Credential Manager 凭据、状态、Worktree 和 Git checkout。
- 输出保留数据清单与服务端撤销 Node 凭据提示。

## 5. macOS 整改

### 5.1 实例级运行版本

- 使用实例级 current 路径，LaunchDaemon plist 绑定实例专属 release。
- 单实例升级不得改变其他实例运行版本。
- release 目录 root:wheel 且不可被服务用户写入；实例数据目录仅授权对应服务用户。

### 5.2 LaunchDaemon 生命周期

- 升级前 bootout 指定 Label 并确认进程退出。
- 构建并验证新 release、plist、配置和目录权限。
- 切换实例绑定后 bootstrap，执行健康检查。
- 失败时恢复旧实例绑定并重新 bootstrap；Shell EXIT trap 尽力处理切换中断。
- plist 路径必须根据 INSTANCE 确定，修复空变量删除错误。
- 不得通过宽泛匹配卸载其他实例服务。

### 5.3 Keychain

- 定义非交互式服务账户 Secret 存储策略。
- 不依赖用户登录会话中偶然解锁的普通登录 Keychain。
- 增加服务身份下的 secret-set、secret-get、check 集成验收。
- Keychain 不可访问时服务必须 fail closed，输出可诊断错误，不得降级到明文文件。

## 6. 统一安装器行为

安装命令应支持 install、upgrade、repair、uninstall、status、diagnose 等清晰操作；若分阶段实现，先完成 install/upgrade/uninstall/status/diagnose。

统一退出码、日志字段、错误码与诊断报告 Schema。日志不得包含 Node Secret、访问令牌、密码或完整凭据。

## 7. 测试要求

### 静态与单元测试
- Windows PowerShell 参数校验、路径转义、ACL、服务状态与账户策略。
- macOS ShellCheck、plist lint、实例 Label 和 plist 路径。
- 两个平台多实例路径隔离、release 引用计数、卸载保留数据。
- 升级每个失败点的回滚测试。
- 配置保留、Secret 不落盘、Enrollment 不重复测试。

### 真实系统测试
- Windows 10/11：安装、服务身份、重启、升级、回滚、卸载、多实例。
- macOS：LaunchDaemon、专用服务用户、Keychain 非交互访问、重启、升级、回滚、卸载、多实例。
- 每个平台至少两个 Node 实例，验证实例间升级和卸载隔离。
- GitHub Actions 增加 Windows runner 与 macOS runner；不能只用 Linux 模拟器替代。
- 记录 OS 版本、Python/Git 版本、测试日志、结果和失败复现步骤。

## 8. 验收门槛

- [ ] Windows / macOS 安装、卸载脚本真实执行成功。
- [ ] 服务不以 LocalSystem / root Worker 身份运行。
- [ ] 服务账户与凭据存储身份一致。
- [ ] 多实例升级、停止、卸载互不影响。
- [ ] 升级失败自动回滚且 Node 身份不变。
- [ ] 配置、Secret、SQLite、Worktree、Git checkout 均保留。
- [ ] macOS LaunchDaemon 非交互 Keychain 真实读取成功。
- [ ] Windows Credential Manager 真实读取成功。
- [ ] Windows 和 macOS CI 全部通过。
- [ ] 文档命令与实际脚本参数一致。
- [ ] 无生产可用声明，直到两类真实设备验收通过。

## 9. 建议执行顺序

1. 修复 macOS 卸载路径错误，补充回归测试。
2. 设计并实现实例级 release 绑定，先完成多实例隔离测试。
3. 加固 Windows 服务账户与服务启动门禁。
4. 实现 Windows/macOS 升级事务与自动回滚。
5. 完成状态、诊断命令和数据保留策略。
6. 增加 Windows / macOS CI。
7. 两类真实设备双实例验收。
8. 更新 LAB-005I-04B 主文档的状态和验收记录。

## 10. 交付物

- 修复后的 Windows 安装/卸载与服务配置。
- 修复后的 macOS 安装/卸载与 LaunchDaemon 配置。
- 跨平台统一安装器生命周期规范。
- 多实例隔离、升级回滚、凭据访问测试。
- Windows / macOS CI workflow。
- 真实设备验收记录与故障诊断说明。


## 11. 当前代码实施记录（2026-12-30）

已提交到 main 的代码整改：

- 修复 macOS 卸载脚本：按实例构造 LaunchDaemon plist 路径，按 plist 路径 bootout 并删除指定 plist。
- macOS 卸载时检查磁盘上仍存在的其他实例 plist，避免仅因其他实例未加载就误删共享 release。
- Windows/macOS 改为实例级 current 绑定路径，避免单实例升级直接改写另一实例的 current 指针。
- Windows 服务默认 Manual，完成 Enrollment 和服务账户核验后再由管理员启动。
- Windows 配置 ACL 缩小到当前 Node 配置文件与当前实例数据目录；实例日志目录独立。
- Windows 卸载按剩余实例目录判断共享 release 是否可清理。
- macOS 配置支持目录恢复为 root:wheel 管理，实例日志目录单独授权给对应服务用户。
- 增加 Windows/macOS GitHub Actions runner 的静态安全测试与脚本语法检查。
- 扩充跨平台静态回归测试，覆盖实例级路径、ACL、日志隔离和 macOS plist 删除。

前一阶段规范与实例隔离记录提交：`86f7d27429946394e72ca5eda2251ff48521ee40`。

### 尚未完成 / 不得提前宣称通过

- GitHub Actions 最新提交的完整运行结果仍待回收；最近运行中有 queued / in_progress 状态。
- 真实 Windows 服务账户 Log On 身份与 Credential Manager 非交互读取尚未验收。
- macOS LaunchDaemon 服务用户 Keychain 非交互读取尚未验收。
- Windows/macOS 升级事务初版已实现；完整健康检查、真实平台验证与硬故障恢复尚未验收。
- 双实例真实安装、升级、卸载隔离尚未在目标系统执行。
- 尚未达到生产可用验收标准。


## 12. R1-04 升级事务实现记录（2026-12-30）

新增升级入口：

- Windows：`deploy/agent-node/windows/upgrade.ps1`
- macOS：`deploy/agent-node/macos/upgrade.sh`

### Windows 使用

要求 PowerShell 7+。在管理员 PowerShell 中，从 Agent Node 源码仓库根目录执行：

```powershell
.\deploy\agent-node\windows\upgrade.ps1 -Source . -Instance <instance>
```

脚本行为：
- 以实例级独占文件锁防止同一实例并发升级。
- 将候选版本构建到独立 Release，执行依赖安装和 compileall。
- 保留原 Junction 目标，准备候选 Junction。
- 停止目标 WinSW 服务，切换目标实例 current。
- 原服务此前运行时才重新启动；服务无法启动或在稳定窗口内退出时，恢复旧 Junction 并重新启动旧版本。
- 不修改配置、Credential Manager、SQLite、Worktree 或 Git checkout。

**Windows 健康检查边界：** 当前脚本验证 WinSW 服务的停止/启动状态和短时稳定性；没有在管理员身份下调用 `node_cli check`，因为 Credential Manager 是按 Windows 用户隔离的。服务 Running 不等同于服务端 Node 心跳/任务领取已经恢复，升级后仍需在 MindOS 检查 Node heartbeat 和 task claim。服务账户身份的真实凭据读取仍属于目标 Windows 机器验收项。

### macOS 使用

在管理员终端中执行：

```bash
sudo ./deploy/agent-node/macos/upgrade.sh \
  --source . --instance <instance> --service-user <service-user>
```

脚本行为：
- 以实例级 lock directory 防止并发升级。
- 构建独立 Release，执行依赖安装、compileall。
- 使用指定服务用户执行候选版本 `node_cli check`；Keychain 不可访问则在停止旧服务前 fail closed。
- bootout 指定 LaunchDaemon，原子替换实例级 current symlink。
- bootstrap 新版本并检查 LaunchDaemon running 状态。
- 启动失败或稳定窗口内退出时恢复旧 symlink 并重新 bootstrap。

### 当前限制

- 这是 R1-04 的首版事务脚本，不是生产级完整升级控制面。
- Windows 目前的运行状态检查是服务级 liveness，不是 MindOS API readiness；真实 Credential Manager 读取必须在服务账户上下文中验收。
- macOS `sudo -u` 的 Keychain 预检不完全等价于 launchd 服务上下文；仍需在真实 LaunchDaemon 下验证非交互式 Keychain 访问。
- 目前回滚覆盖服务停止、版本绑定切换、服务启动/短时稳定失败；macOS 增加 EXIT trap 尽力恢复脚本中断。仍不覆盖 SIGKILL、操作系统崩溃、磁盘损坏、依赖安装进程被强制终止等硬故障。
- 候选 Release 保留用于诊断；旧 Release 不做自动垃圾回收。升级源必须是无未提交改动的 Git checkout，以确保 Release ID 可复现。Windows 升级要求 PowerShell 7+，健康检查超时参数限定 5–300 秒。
- 不会自动切换服务启动类型，不会自动 Enrollment，不会删除任何用户数据。
- 真实双实例升级、失败注入、凭据访问及 CI 最新运行结果尚未全部验收。

### 本轮代码与测试

- `deploy/agent-node/windows/upgrade.ps1`
- `deploy/agent-node/macos/upgrade.sh`
- `tests/test_cross_platform_installers.py`：新增升级回滚契约静态检查。
- `.github/workflows/python-tests.yml`：Windows Runner 解析升级 PowerShell；macOS Runner 执行升级 Shell 语法检查。

升级实现后续修复：`a39efeaa7c44e1ea77fb90a484c7aeccc3f8173b`（Windows 可复现 Release 与参数校验）、`d52fa157707929ebe01e7386527f002fbda41518`（macOS 可复现 Release 与参数校验）。
最新回归测试提交：`d9ac1de41a6dd5d39f2b11886ada052f84576742`。
CI 配置提交：`764419afa1937d246490dc67cc4d111407e56b14`。

### R1-04 验收状态

- [x] Windows 升级事务脚本已提交。
- [x] macOS 升级事务脚本已提交。
- [x] 静态回归断言已增加。
- [x] CI 已纳入两平台升级脚本语法检查。
- [ ] Windows Runner 最新提交通过。
- [ ] macOS Runner 最新提交通过。
- [ ] Windows 真实服务账户、Credential Manager 读取验收。
- [ ] macOS LaunchDaemon、Keychain 非交互读取验收。
- [ ] 双实例升级与失败回滚真实系统验收。

因此，R1-04 当前为**代码初版已实现，自动化与真实系统验收待完成**，不能标记为生产验收通过。
