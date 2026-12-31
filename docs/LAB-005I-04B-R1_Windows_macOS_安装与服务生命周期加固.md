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


## 13. R1-04A：升级失败保护与验证加固（2026-12-30）

本节替代第 12 节中有关共享 release 复用、macOS 预检以及升级锁的初版描述。

### 本轮实现

- 上一轮 CI run 52666367610 的 Linux、Windows、macOS 静态测试因跨行注释断言失败；MCP 集成通过。替换为针对可执行代码（排除注释）的断言，并增加事务级动态测试。
- Windows 与 macOS 的 install/upgrade/uninstall 使用同一安装根的生命周期锁（Windows 文件锁，macOS /var/run 目录锁）。已安装服务不再通过重跑 install 重新注册，应使用 upgrade。
- 升级从已确认的 Git commit 做 archive，不复制工作目录内未跟踪/被忽略的文件。每次创建独立、不可复用的候选 release（完整 commit SHA + 唯一后缀），避免覆盖已有版本；依赖仍需按照 requirements 安装，故不宣称完全可复现的二进制构建。
- 旧版及候选 release 不自动删除；卸载不再自动清理共享 release。已有不完整安装目录不覆盖。磁盘回收单独实施引用检查。
- macOS 在停止服务前准备旧绑定与候选 symlink，使用 os.replace 原子替换 symlink。启动失败、健康检查失败和停止后异常进入恢复路径；回滚不能确认停止时保留旧绑定和恢复证据。移除 root 向服务用户可写日志路径 tee 的行为。
- macOS 核对现有 plist 的 Label、UserName、WorkingDirectory、Python executable，拒绝 root 用户；在候选目录、指定用户下只执行配置读取与模块导入，不再执行可能修改运行数据库的 node_cli check。此步骤不证明 Keychain 读取。
- Windows 使用独立 Junction 事务函数，停止失败后尝试恢复服务，候选启动/稳定失败时停止候选后恢复旧 Junction。停止、恢复或启动失败明确报 ROLLBACK INCOMPLETE。保留 current.failed 供诊断。
- 原先停止的实例仅切换绑定，不自动启动；服务 liveness 不代表实际任务 readiness。
- 增加 7 个 POSIX symlink 动态用例及 7 个 Windows Junction 动态场景。服务停止/启动/健康检查使用替身回调，文件系统绑定、双实例和数据保留是真实操作；不是 Windows SCM、WinSW、macOS launchd 或 Keychain 真机验收。

### 恢复与维护界限

1. 遇到 current.rollback、current.next 或 current.failed 时，保护证据并停止后续安装、升级、卸载；不要盲删。
2. 若脚本被 SIGKILL、机器掉电，或 macOS 有遗留的 lifecycle lock，先确认没有其他生命周期操作，再在维护窗口核对服务状态、实例 current 指向、旧 release 与日志。当前没有跨机器崩溃自恢复日志或 repair 命令。
3. 如果回滚失败，保持已知状态，先停止目标服务并确认进程退出；管理员验证旧绑定与旧 release 完整性后人工恢复，按原运行状态重启。其他实例不得停止；不要删除配置、凭据或数据库。
4. Windows 仅升级脚本要求 PowerShell 7+；使用同一最新版的三种生命周期脚本，旧脚本不遵守新锁。安装根必须由管理员控制且普通服务账户不可写程序目录。完整 ACL 审计、Windows 服务身份门禁及凭据策略仍待后续实现。
5. macOS 锁覆盖本机默认安装路径；目前不自动清理旧版本或锁，避免有引用的 release 被删。
6. 真实服务实例升级前暂停任务分发并确认没有执行中的任务；当前尚未实现服务端 drain/lease 协议。服务恢复后需在 MindOS 核对节点身份、心跳、任务领取与完成回执，不能仅依赖进程运行状态。

### R1-04A 验收记录与后续

本地可执行：`python -m unittest discover -s tests -p 'test_cross_platform_installers.py' -v`、`python -m unittest discover -s tests -p 'test_macos_upgrade_transaction.py' -v`、各 macOS 脚本 `bash -n`。Windows CI 运行 `tests/test_windows_upgrade_transaction.ps1`，macOS CI 运行 POSIX 动态测试，同时保留脚本解析。

- [x] 本地 7 个静态契约测试通过。
- [x] 本地 Linux/POSIX 7 个动态 symlink 测试通过（真实文件系统，模拟服务操作）。
- [x] 本地 macOS Bash 文件语法检查通过。
- [ ] 新提交 GitHub Actions 四个作业全部通过；以 CI 页面为准。
- [ ] Windows Windows Credential Manager 在实际 WinSW Log On 身份中非交互读取（不得打印 secret）。
- [ ] macOS Keychain 在实际 LaunchDaemon 上下文读取（不得打印 secret）。
- [ ] 两台目标 OS 各安装 A/B 两实例，验证独立身份、数据库、日志、工作区；升级 A 后 B 保持原版本与任务能力；注入 A 启动失败后恢复旧版本，并验证原身份和任务回执；卸载 A 后 B 仍正常。
- [ ] 记录实际 OS、Python、Git、WinSW、服务账户类别、旧/新 release、脱敏证据，及未通过的用例。
- [ ] R1-05 status/diagnose 与服务身份/凭据验收。

当前只达到代码和本地文件系统回归验证，不宣称完成生产验收。


## 14. R1-04B-01：只读状态诊断、原生凭据策略与服务进程证据（2026-12-30）

R1-04A CI run 52670899877：Linux 292 项（通过 291、跳过 1）、Windows 七个 Junction 动态场景、MCP 集成全部成功；macOS 作业最终 cancelled，不能记为通过。

### 14.1 本轮代码

- `node_credentials.py`：Windows 强制 WinVaultKeyring (Credential Manager)，macOS 强制 macOS Keyring。禁止通过环境配置或备用 backend 降级；Linux 保留原有配置 keyring 行为。凭据读写异常脱敏。
- `node_cli run`：在构建 Worker 和读取凭据前拒绝 Windows SYSTEM、LocalService、NetworkService、macOS root，以及无法确认的 Windows/macOS 进程身份。使用实际 token SID / 有效 UID 检查，不读取环境变量用户名。非内置身份不代表无管理员权限，仍需专用服务账户及目录权限审计。
- `node_diagnostics.py`：新 `node_cli diagnose` 读取本地配置结构、身份指纹、路径存在性/权限、Runtime 可执行文件与可选凭据。不会初始化 Worktree 或 SQLite、注册仓库、Enrollment、调用服务端或执行 Runtime；现有 `node_cli check` 仍会构建 Worker，不适合运行中的无副作用诊断。
- `windows/status.ps1`、`macos/status.sh`：查看实际安装路径、current 绑定、release marker、服务注册与身份、恢复证据及生命周期锁。状态为快照，不持有排他锁，不修改任何配置或服务。失败的 launchctl 查询只能报告未加载或不可用，不是服务已停止的证明。
- Worker 成功构建（包括 Node Secret、配置的 Runtime Secret 读取）后，从启动进程 stdout 输出 `agent_node_startup_local_evidence`：PID、实际 UID/SID、身份指纹、凭据策略与加载成功字段。不得把该事件单独当成 MindOS 服务端就绪。
- 诊断不打印 secret、Runtime 凭据账户名、原配置内容、异常中可能包含的秘密或原始 launchctl/WinSW 配置。身份指纹是 Node ID + instance ID 的 SHA-256，而非凭据摘要。
- 新增新旧路径、故障证据、凭据策略和脱敏回归测试；Windows Runner 独立使用唯一随机临时账户做原生 Credential Manager 写入、读取、删除验证，不使用 MindOS 的正式凭据，也不是 WinSW Log On 会话测试。

### 14.2 验收命令

请从可信的当前 Git checkout 执行状态脚本。示例实例 a，服务账户替换为现场实际账户：

Windows 管理员 PowerShell 7：

```powershell
.\deploy\agent-node\windows\status.ps1 -Instance a -ExpectedServiceAccount '.\MindOSNodeA'
```

macOS 管理员终端：

```bash
sudo ./deploy/agent-node/macos/status.sh --instance a --expected-service-user mindosnodea
```

只读诊断（已安装 release 的 Python，工作目录为该实例 current；以实际服务账户运行）：

```bash
python -m lab_app.agent.node_cli diagnose --config /absolute/path/to/node.json
python -m lab_app.agent.node_cli diagnose --config /absolute/path/to/node.json --credentials
```

Windows 将 Python 替换成 current\venv\Scripts\python.exe，config 换成 ProgramData 的该实例 JSON。默认不访问 OS 凭据，显式 --credentials 才尝试读取；若 Keychain 需要交互、实际服务账户不具备访问权限或凭据缺失，诊断不能视为通过。不要在生产维护窗口外解锁或迁移 Keychain。

CLI 返回 0 代表报告检查项通过，2 代表至少一个检查失败。status 的 installation_checks_passed 仅代表本地安装/注册检查；diagnose 的 local_checks_passed 仅代表被执行的局部检查。credential_probe=not_requested / not_checked 不等于凭据成功；server_readiness 始终 not_checked。not_initialized 表示路径尚未创建、父路径看似可写，不代表数据库存在或已通过真实写入、完整性检查。os.access 不是 Windows ACL 完整证明。

### 14.3 真实双实例验收记录模板

在 Windows 10/11 或 Server、macOS 各准备两个已授权测试实例。禁止直接在生产实例注入故障。安装前从批准来源准备 WinSW；配置不同 Node ID、instance ID、state_db、workspace_root 和服务账户。使用 MindOS 一次性 Enrollment 代码，牢记不要提交配置原文、日志原文或凭据。

| 步骤 | A 实例证据 | B 实例证据 | 验收 |
|---|---|---|---|
| 安装但不启动 | 状态 JSON、注册身份 | 状态 JSON、注册身份 | 身份与路径不同，均无 recovery artifacts |
| 以服务身份启动 | 新 PID 和 startup evidence | 新 PID 和 startup evidence | 非内置 SID / 非 root UID；凭据 resolution passed |
| 绑定真实进程 | Windows 通过 WinSW wrapper PID 和 Worker 子进程关联；macOS 同 launchd PID | 同 A | 事件必须来自本次服务启动，而非管理员 CLI；对比注册 SID/UID |
| 服务端验收 | Node 心跳、Runtime、任务领取与完成回执 | 同 A | 身份指纹与服务端记录对应 |
| 暂停 A 任务分发，升级 A | 前后 release 和相同身份指纹、状态、回执 | 版本/进程状态/任务回执 | A 版本变化，B 保持 |
| A 启动故障注入（测试环境） | 原 release 回滚、恢复证据、服务端回执 | 同前 | A 恢复旧身份/任务能力，B 未受影响 |
| 卸载 A | 注册移除、保留配置及工作数据 | 服务及 release 仍在 | 禁止自动共享 release 清理 |

所有待机/启动/故障操作需在测试设备和维护窗口执行，不上传敏感数据。若存在 current.rollback / current.next / current.failed 或未确定生命周期锁，不自动删除、替换或启动；先确定原版本与服务状态并人工核验。当前没有持久化升级事务日志，因此本阶段仅报告异常恢复证据，不增加盲目 apply 的 repair 操作。

### 14.4 兼容性与验收边界

- 原先使用非原生或其他用户 keyring 的 Windows/macOS 节点可能无法读取现有凭据；升级前在实际服务身份和原生 backend 下核验。如需迁移，由管理员按安全凭据迁移流程处理，禁止打印 secret 或未经撤销重新 Enrollment。
- 启动身份门禁仅拒绝列出的内置 Windows 身份和 macOS root，不自动验证普通账户所属管理员组、完整 ACL、服务登录类型或实际启动权限。
- macOS Keychain 非交互 session 的实际可用性不能由 sudo -u、CI 进程或服务注册信息推断。
- 扫描恢复证据不是持久化事务恢复；下一阶段需要 upgrade journal、明确恢复决策和服务端 drain/lease 门禁。
- 新增测试及 CI 结果以新提交的 Actions 日志为准。真机双实例与服务端心跳/任务交付验收尚未完成，不得标记生产通过。

## 15. R1-04B-02A：服务端维护与任务排空门禁（2026-12-30）

### 15.1 上轮自动化收口

重新运行 macOS Runner 后发现系统 Bash 3.2 的 EXIT trap 在函数返回后无法读取 local 变量，实际启动失败、停止异常回滚不能完成。已改用 subshell 作用域变量（不影响调用者），并在 GitHub Actions run 52708917792 四个作业全部通过（包含 macOS 上真实 symlink、模拟服务控制的失败回归，以及 Windows 原生 Credential Manager 临时凭据验证）。这仍不是实际 WinSW / LaunchDaemon 真机服务验收。

### 15.2 维护协议

PostgreSQL agent_nodes 增加 maintenance_id、maintenance_requested_at、maintenance_requested_by。旧数据库通过 ADD COLUMN IF NOT EXISTS 增量升级；默认不进入维护。维护标志与 online/heartbeat 状态分离。

| 阶段 | 操作 | 门禁行为 |
|---|---|---|
| 请求维护 | 授权管理员按 tenant_id + node_id + instance_id 请求 | 创建 32 位维护 generation ID；重复请求返回当前 ID |
| 排空 | 节点持续 heartbeat / renew / complete / fail / cancelled | 原有任务可结束；禁止新 slot reservation |
| Claim 竞争控制 | 真实 PostgreSQL Agent Node API 路径 | 在任务 claim 事务内对注册表行 FOR SHARE 并再次核对 gate、instance 与 reserved slot；maintenance UPDATE 与 claim 串行化 |
| 已排空 | reserved_slots=0 且 active_tasks=0 且 maintenance_active=true | 才返回 drained=true |
| 维护中重启 | 原 instance_id 重启且 reserved_slots=0 | 不清除 maintenance ID，不重新开放 claim |
| 恢复运行 | 管理员带精确 maintenance_id 申请 resume | 仅当前 generation 且 drained 时解除；不自动恢复 |

已领取任务可以启动、续租、流式输出和提交回执；在途轮询发现维护请求后释放其 reservation。租约过期本身不能证明本地任务已结束，未回收任务继续计入 active_tasks，已回收但 reservation 残留仍阻止排空。当前不会自动修改残留 slot 或强制取消任务；需另做有进程证据的安全 reconciliation。正常状态下同一 instance 的重复 activate 不再重置 slot 数，避免已有预约被清零。

### 15.3 API 与 CLI

需宿主应用配置可信 admin_authorizer。维护/恢复端点与现有登记入口采用同一平台管理员/租户管理员授权边界。未挂载 admin_authorizer 时不提供管理端点。Node bearer 仅可查询自己的当前 instance。

- POST /api/admin/agent-nodes/{node_id}/maintenance，body: tenant_id、instance_id。
- GET /api/admin/agent-nodes/{node_id}/maintenance，query: tenant_id、instance_id。
- POST /api/admin/agent-nodes/{node_id}/maintenance/resume，body: tenant_id、instance_id、maintenance_id。
- GET /api/agent-nodes/maintenance?instance_id=...，现有 Node bearer/header。

Node CLI（以持有原生凭据的服务身份，从可信 checkout 或新版 release 执行）：

```bash
python -m lab_app.agent.node_cli maintenance-status --config /absolute/path/to/node.json
python -m lab_app.agent.node_cli maintenance-status --config /absolute/path/to/node.json --maintenance-id <generation>
```

带 generation 参数时，只有返回的身份和 generation 精确匹配且 drained=true 才 exit 0；缺失、过期、不可用、未排空以及契约不一致均 exit 2。CLI 仅读取 Node credential 及向服务端查询，不初始化数据库/Worktree、不发送心跳、不输出 secret。未带 generation 时 exit 0 仅代表查询成功。

### 15.4 升级入口门禁

1. 部署含本协议的服务端（所有副本先升级，旧 API 副本不能参与任务派发）。管理员发起维护，等待状态 drained=true，保留 generation；不要并发 resume。
2. Windows：已有运行服务必须显式给定 `-MaintenanceId <generation> -DrainConfirmedByOperator`，由操作者在实际服务账户下核验上述 CLI/可信管理 API 的同一 generation 再执行。管理员进程无法代表 WinSW 用户访问 Credential Manager，所以此参数是**人工确认而非密码学证明**，不虚构自动校验。
3. macOS：已有 loaded 服务必须给定 `--maintenance-id <generation>`；脚本在停止前从候选 release、指定服务账户环境调用真实服务端 Node CLI 检查；失败则不停止旧服务。sudo -u 仍不代表 LaunchDaemon 的 Keychain session。
4. 已停止节点的升级不会停止/自动启动服务；如已登记，操作者仍应按维护协议检查未结束任务再执行，以避免旧租约/工作状态风险。
5. 升级后核对实际服务进程 startup evidence、相同身份、版本和服务端心跳。在管理 API 中明确 resume 当前 generation，之后再进行任务领取验收。任一失败都保持 gate，不自动恢复领取。
6. 卸载门禁、机器签名的本地 drain 证据、持久化 upgrade journal、断电重启恢复、跨服务主机控制器仍待下一增量。维护 gate 是服务端持久状态，不是本地升级事务日志；不能阻止管理员另行手动停止服务，也不能保证子进程退出。

### 15.5 验收新增

- API 契约：租户与 instance scope、旧 generation 拒绝、在途 poll 碰到 gate 释放、维护时完成/renew、活跃任务时禁止 resume。
- PostgreSQL registry：gate 与 slot reservation 互斥、重启和 heartbeat 不清除 gate 或 slot、重复请求幂等、新旧 generation fencing。
- PostgreSQL 两节点 E2E：A 领取任务后进入维护、不能再 claim、B 独立领取/完成、A 续租/完成、同 identity 重启、旧 gate 仍存在、resume 后正常领取；真实任务 claim 事务也拒绝维护中的预留 admission。验证过期租约不能产生虚假 drained。
- CLI 契约：只查询、不启动 Worker、错误 generation 与错误响应拒绝、输出脱敏。
- 真实服务升级/排空需在 WinSW 和 LaunchDaemon 的测试设备上进一步执行；待 CI 完整输出，不宣称生产完成。

## 16. R1-04B-02B-01：持久化 Upgrade Journal 与只读恢复决策（2026-12-30）

### 16.1 事务日志与边界

Windows/macOS 升级入口在候选 release 构建完成、运行实例维护门禁检查完成且未停止服务时，以现有全局生命周期锁保护，在 `instances/<实例>/upgrade.pending.json` 创建事务。仅存 schema/version、transaction ID、实例名、前后 release ID、原服务运行状态、维护 generation、阶段及 UTC 时间；不存配置、凭据、原始服务日志和绝对绑定路径。安装根目录、脚本及 Python 必须来自管理员控制的可信位置（Windows ACL / macOS 权限验收仍需真实主机）。

| 阶段 | 持久化时点 |
|---|---|
| prepared | 创建任何候选/回滚绑定之前 |
| stop_intent / stopped | 选定服务停止前 / 回调返回后 |
| switch_intent / switched | 绑定改名前 / 改名完成且 current 指向候选 release 后 |
| start_intent / verified | 恢复原运行状态前 / 运行实例通过 liveness 回调且绑定核对后；原本停止的实例不启动 |
| committed | 核对候选 current 后、删除临时备份之前 |
| rollback_intent / rolled_back | 回退动作前 / 原绑定和原服务状态恢复后、清理临时绑定之前 |

每次状态更新通过同目录临时文件、flush、fsync 和原子 replace 写入；POSIX 另外 fsync 目录元数据。Windows Python 无可移植目录 fsync，本轮不宣称物理断电下的完整文件系统/NTFS junction 持久性。release 目录与服务操作不是单个原子事务。提交/回滚后的清理完成才将日志移动至 `upgrade-history/<transaction-id>.json`；已归档记录保留，卸载仍保留历史。异常过程中，如日志写入或归档失败，保持 pending/可见的恢复证据，禁止继续执行不具备日志前置条件的回滚。Windows 失败候选的 current.failed 仍保留并阻塞后续生命周期操作。

新增日志存在即阻塞 install/uninstall/upgrade，包括损坏日志、无 current.rollback 等单独存在日志的情况。status 只报告 upgrade_journal_pending 和 recovery_required，不读取或输出未验证的日志内容。

### 16.2 异常状态恢复检查

从可信 checkout 运行 stdlib 工具（不是从可疑 current 路径运行）：

```powershell
python deploy/agent-node/upgrade_journal.py --root C:\MindOSAgent --instance node-a repair
```

```bash
python3 deploy/agent-node/upgrade_journal.py --root /opt/mindos-agent --instance node-a repair
```

repair 当前仅提供只读快照（不申请锁、不调用系统服务、不修改链接、不清除日志、不 resume server）。退出 0 仅表示指定实例没有 pending 或已知临时恢复绑定；2 表示有待处理证据或校验错误。输出不可视为证明服务已停止或允许 apply；同时操作生命周期时快照可能过时。工具严格核对 schema、事务 ID、阶段顺序、instance、release ID、完成标记、真实 release 根目录、POSIX symlink 或 Windows junction、实际四种绑定。无法验证时只返回通用错误，不输出任意文件内容。旧版本无 journal 的临时绑定仍需人工核验。

| decision | 恢复指引 |
|---|---|
| no_pending_journal | 无待处理日志/临时绑定；不代表服务健康 |
| legacy_artifacts_manual_review | 无可信事务日志，保留旧恢复证据 |
| verify_old_service_and_review_cleanup | current 仍指向旧 release，核实服务与日志阶段 |
| rollback_candidate_after_verified_stop | 有匹配原 release 的 rollback 绑定；先证明候选服务及任务进程彻底停止，再制定回退 |
| terminal_cleanup_review | terminal 日志与 current 对应，仍需核对进程、临时绑定与维护 gate |
| binding_mismatch_manual_review / ambiguous_manual_review | 绑定不一致或恢复路径不明确，保留现场，不执行自动操作 |

如 macOS 强制终止留下目录锁，禁止依据日志 PID/时间直接删除锁；需要独立确认生命周期操作已停止。切勿自动删除 current.failed、清零残余 slot、重启 Worker 或解除维护 gate。后续 02B-02 将实现有锁复核、严格停止证据、明确授权、可重复的 repair apply 协议；实际 WinSW/LaunchDaemon 凭据、双实例服务、断电及进程树验收仍未完成。

### 16.3 验收

- 跨平台 stdlib 测试覆盖正常归档、第二次事务、错 transaction、越级阶段、缺失 release 完成标记、错 instance / 路径穿越、遗留绑定、Windows 两次改名间 current 缺失、写入异常、异常绑定。
- POSIX 真实 symlink 事务测试覆盖回滚及 **SIGKILL**：在 switched 已持久化且尚未启动时杀掉整个测试进程组，再以独立 CLI 得到恢复决策；验证 pending、rollback、其他实例及数据不变，重试被阻止。服务回调是模拟的，不是真实 launchd。
- Windows NTFS fixture 使用实际 Junction 和相同 Python journal，验证成功/停止/失败回退与回滚失败记录；需 CI Windows Runner 确认。
- 既有 CI run 52710061817：Linux、Windows、MCP 成功，macOS 作业 cancelled，无测试断言失败证据。本轮通过新提交重新执行；结果以新 run 为准。

## 17. R1-04B-02B-02A：显式授权的离线 Repair Apply

### 17.1 执行边界

新增 `deploy/agent-node/repair_upgrade.py`（Python 3.11+，标准库）。只对指定 instance、精确 transaction_id 和原记录 maintenance_id 执行离线绑定修复，且必须显式带 `--confirm-quiesced`。该参数是管理员承担的操作确认，不是服务端自动凭证或进程树证明。

1. 从可信管理员 checkout 运行原只读 `upgrade_journal.py ... repair`，核对事务与绑定；由管理员在可信管理 API 检查维护 generation 未被替换、任务与子进程静止。无历史 generation 时也必须确认服务端任务安全。不要清零 slot、撤销 gate 或强制回收未退出工作进程。
2. 管理员在维护窗口独立停止、禁用**该实例**服务，并确认 WinSW/launchd 的 Worker、Agent 执行子进程与本地任务进程树均已退出。Repair 本身不会调用停止/禁用操作，也不会终止进程。
3. Windows 需 elevated；检查 SCM 与 CIM 都显示 Stopped，CIM PID=0、Disabled，SCM StartType=Disabled，且注册 WinSW 路径与 XML 的 id/executable/workingdirectory 对应该实例。原生 Win32 CreateFileW share=0 使用同一个 lifecycle.lock，与 PowerShell FileShare.None 互斥。macOS 仅 root、默认安装根；要求目标 plist 真实且 root 所有、非组/其他可写，匹配 label/current；launchctl print-disabled 明确返回该服务 disabled/true、system 域查询成功，且 print 该服务返回预期的 113 和精确未找到消息。未知 launchctl 输出、系统域不可用、权限错误、无注册、仍 loaded 均拒绝，不把普通错误码视为已停机。此诊断格式受 OS 版本影响，真机未验收。
4. macOS 沿用全局 mkdir 生命周期锁；若 SIGKILL 留下锁目录，必须先独立证明之前生命周期操作已结束，才由管理员按既有流程处理空锁；Repair 不自动删除既有锁。
5. 执行前及每次绑定变更、日志提交、清理和归档前重复检查 service manager；查询失败即中止、保留恢复证据。管理员需要保持禁用/停止和 server gate，禁止外部并发 start/enable/改动绑定。注册状态不能证明脱离服务管理器的子进程完全退出，确认仍由管理员承担。

Windows（按实际 journal 替换示例值）：

```powershell
python deploy/agent-node/repair_upgrade.py --root C:\MindOSAgent --instance node-a --transaction-id <transaction-id> --maintenance-id <maintenance-id> --confirm-quiesced
```

macOS：

```bash
sudo python3 deploy/agent-node/repair_upgrade.py --root /opt/mindos-agent --instance node-a --transaction-id <transaction-id> --maintenance-id <maintenance-id> --confirm-quiesced
```

如果 journal 内 maintenance_id 为 null，省略该参数。如果只读 planner 返回旧版本无 journal 的 recovery artifacts，则禁止凭猜测 apply；Windows 正常回滚的归档 `rolled_back` 记录是例外：在无 pending、无 rollback/next、current 对应旧 release、current.failed 精确匹配该历史 candidate 时，允许指定该归档 transaction 清理失败链接。历史记录保留；旧 release、失败 candidate release 和业务数据均不删除。

### 17.2 状态决定与幂等恢复

- 未提交的事务：先写 `repair_intent`，将已切换的候选 current 移到 current.failed，再用精确匹配 old_release 的 current.rollback 恢复 current；如果 current 已经是 old，则不再次改名。两次改名之间崩溃，下一次根据 missing current + old rollback 修复。旧绑定缺失、非预期链接、普通目录、早于 switch_intent 的不合规切换均拒绝。
- 确认旧绑定后写 `repair_binding_restored`；与既有 rolled_back 区分，不宣称原运行状态已恢复。已 committed 的事务保留 candidate，不盲目回退。
- 终态持久化后才删除经过 journal 绑定校验的临时 junction/symlink；只删除链接，不递归目录或删除 release。逐步检查停机状态。归档失败保留 pending，允许原 transaction 重试；已归档且绑定吻合的再次调用不重复切换。
- exit 0 表示离线修复/既有终态校验完成；2 表示拒绝或未完成。返回 current_release/phase/transaction_id，明确脚本未启动/启用服务、未解除 server gate。修复完成后服务继续禁用、停止；后续由管理员按原服务启动设置恢复、核对真实 UID/SID、凭据、心跳和任务状态，再明确 resume。禁止把离线绑定修复结果作为运行健康或生产验收。

### 17.3 测试与后续

跨平台 fixture 验证真实 NTFS Junction/POSIX Symlink 绑定移动、Windows 两次改名间缺失 current、故障后恢复、终态归档、历史失败链接清理、错误 transaction/generation、未知/普通目录、服务 probe 失效、归档失败重试、双实例和 data/release 保留。Windows runner 增加 CreateFileW 与 PowerShell 原生锁冲突及未注册服务拒绝验证；macOS probe 输出分支使用模拟命令响应。真实已注册 WinSW/LaunchDaemon 的停机与 disabled 正向验证、进程树隔离、物理断电测试未完成。

下一增量：残留 slot/lease 只读对账与进程/任务身份的 fencing 证据，再设计有明确前提的 reconciliation；不可用简单 set concurrency=0 替代安全对账。保留此前要求的 Windows 实际服务身份下 drain 证据与真实双实例试点。

## 18. R1-04B-02B-02B-01：远程租约隔离与残留槽位只读对账

### 18.1 为什么先隔离再对账

现有 API 的预约计数与任务领取/结束分别提交：在 reserve 成功而 claim 未完成、任务已完成而 release 尚未提交时，进程/请求异常可留下残余计数。租约过期只能说明旧 fencing token 无法继续正常提交，不代表 Coding Agent 或其子进程已经停止；自动让其他 Node 重领可能重复写入或者产生外部副作用。因此本阶段不自动清零、不自动重新派发已登记远程节点的过期任务，也不以 heartbeat 超时作为执行退出证据。优先安全，异常任务可能持续阻塞，直至后续授权对账/人工事件处置。

- agent_tasks 增量新增可空 lease_instance_id；新 Agent Node API admission claim 记录登记 instance，核对 lease_owner_id 与 node_id:instance_id 精确对应。原记录未迁移为虚假的 instance。
- 背景 recover_expired_leases 排除 lease_instance_id 非空的远程分配；同时排除 tenant_id + assigned_node_id 匹配任何 registry Node 的旧记录（包括 revoked）。即使尚未进入维护亦不自动将这些任务重排队、自动确认取消或 dead letter。旧 worker 仍会因租约超时而被拒绝续租/提交；原分配、fencing token、worktree 和预约计数保留。
- 纯 queue-only、未登记 worker 的旧超时恢复机制保持兼容；过滤在 LIMIT 前执行，隔离任务不会堵住其他可回收工作。新 admission 持久标记即使登记表不再存在，仍不会自动回收。
- 已登记 Node 不能以没有 admitted_instance_id 的 queue-only claim 路径绕过 admission。
- activate_instance 在登记行锁内核对不存在残余预约/活跃分配后才允许切换 instance；维护中只允许同一 instance 且真正无活跃分配/预约时重启登记。end_maintenance 同样在登记行锁内同时核对任务表和预约计数，防止 API 先前快照或非 API 调用绕过任务状态检查。登记行锁与 admitted claim 的 FOR SHARE 互斥。未初始化 task queue 的独立 registry 部署兼容。

### 18.2 管理员对账 API（只读）

`GET /api/admin/agent-nodes/{node_id}/maintenance/reconciliation?tenant_id=...&instance_id=...&maintenance_id=...&limit=100`

仅在配置可信 admin_authorizer 时挂载；同 tenant 管理员或平台管理员才可访问，且必须带精确当前 maintenance generation。实例缺失 404、范围拒绝 403、代次不匹配 409、limit 1..200。Node bearer 不授予此管理员权限。

所有统计与样本使用同一 PostgreSQL statement/MVCC snapshot（observed_at），不存在将两个时间点的计数硬拼成自动 release 指令。包括 reserved_slots、active_tasks、current_instance_tasks、foreign_owner_tasks、expired/unexpired/missing_leases、legacy_assignments、unaccounted_reservations、current_tasks_without_reservations。详情仅包含 task_id/status/fencing_token/lease_until/attempts/max_attempts/owner_matches_instance/instance_recorded/lease_state，不输出任务 payload、凭据、原始 owner、路径；超过 limit 时 details_truncated=true，统计仍完整。优先列缺失/过期租约。process_exit_verified=false、release_authorized=false 与 read_only=true 是固定约束。

| decision | 含义 |
|---|---|
| maintenance_required | 尚未维护（内部快照；公开接口要求当前代次） |
| assignment_inconsistency_manual_review | 非当前 instance 所有、缺少租约或任务数超过预约；保留现场 |
| expired_lease_quarantined | 过期任务仍保持分配，不能根据超时自动重跑 |
| wait_for_active_tasks | 已领取任务仍可正常续租、结束；等待 |
| residual_reservations_manual_review | 当前无活跃任务但预约仍存在，不证明可以安全清零 |
| drained | 当前快照中维护已激活、无任务或预约；不代表独立的 OS 进程树证明 |

unaccounted_reservations 是数量差值（可能包含在途 poll 或残余预约），不是可直接清理的槽位 ID 或数量。对账不修改队列、登记、维护状态，不恢复领取。滚动更新前需协调所有 API/Worker/后台 lease recovery 副本一致升级；旧副本的恢复逻辑仍可能重派远程任务。此前已被旧版本重派的任务无法靠本次迁移追溯实际进程状态。

### 18.3 验收与下一增量

真实 PostgreSQL 两节点 E2E 检查过期远程任务隔离（含旧记录）、其他 legacy 任务仍可恢复、limit 截断不影响统计、错误代次/实例拒绝、跨 Node 独立运行、剩余预约只读识别、历史计数漂移下不可 resume/activate；HTTP 合约测试验证管理员授权及界限。当前未实现异常任务安全释放或新的预约唯一 token。下一阶段需改造预约为可追踪的持久事务（claim 与 slot 同事务，任务终态与 slot release 同事务），并为隔离任务设计管理员授权、实际执行进程终止证据、精确 task/fencing token 及代次核对的处置协议。禁止仅根据 lease timeout、报告差值或人工清零重派。

## 19. R1-04B-02B-02B-02：持久化预约与原子领取/终态释放

### 19.1 数据与事务

新增 agent_task_reservations 表：reservation_id、tenant_id、node_id、instance_id、task_id、fencing_token、created_at、released_at、release_reason；task_id + fencing_token 唯一，同一 task 仅允许一条 held 记录。agent_tasks 新增可空 reservation_id，关联本次 attempt；retry 时使用新 ID、新 fencing token，历史账本保留。数据库通过 IF NOT EXISTS 增量初始化，不凭空填充历史预约记录。

- 新 Agent Node HTTP claim 不再在查询前调用 registry.reserve_slot，不再在空轮询 finally 释放计数。队列事务以 registry 行 FOR UPDATE -> task 行 FOR UPDATE SKIP LOCKED 的顺序，核验当前 instance、gate、容量及持久预约一致性；有任务时同事务写 task lease / reservation / counter +1。空轮询不创建槽位；满载 429，账本不一致 409。
- complete/fail/cancelled 三种任务终态（包括 retry_wait/dead_letter）在同一个 node -> task 锁序内核对登记 identity、任务 owner、fencing token、租约期限与预约记录，更新任务、精确释放本次预约、counter -1；任意步骤失败完整回滚。API 不再额外调用 registry.release_slot。相同或旧 token 的终态重试不会多释放，也不消耗其他新任务的预约；仍以既有 lease 所有权拒绝重复终态请求，而不是伪造成功回执。
- 当前 legacy 活跃任务无 reservation_id 时，只有其有效 lease owner 精确匹配登记当前 instance、计数覆盖所有活跃任务且存在未跟踪预约时，允许在正常终态事务消耗一个 legacy 计数，不构造虚假历史 reservation。已过期、缺少匹配或计数漂移的 legacy 任务仍隔离。
- 纯 queue-only worker 保留原队列语义。远程过期任务、已登记 Node 以及持有未释放 ledger 的任务不会被背景自动重排队；即使异常将 task 标为 queued，也不会再次领取有 held ledger 的同一 task。
- heartbeat 不再覆盖服务器管理计数（兼容接收并验证旧 current_concurrency 参数，但只更新 heartbeat/metadata/version）；撤销节点禁止凭证却保留计数与任务/账本证据。registry.reserve_slot/release_slot 仅保留内部旧兼容方法，不用于新 HTTP；有 managed held ledger 时拒绝任何无标识计数递减，没有 held 时也不能低于活跃任务数。

### 19.2 对账与部署约束

对账报告在同一 MVCC 快照中新增 held_reservations、matched_reservations、ledger_mismatch、untracked_assignments、untracked_reserved_slots；每条 sample 可查看 reservation_id 及 reservation_matches，不泄露任务 payload/凭据/原 owner。未匹配/孤立的 held ledger 或计数不足时拒绝新领取并保持人工核查；maintenance status 同一快照返回 held_reservations，drained 必须同时满足 active_tasks=reserved_slots=held_reservations=0。resume 与 activate 在 registry 锁内再次检查，不因计数被错误清零而绕过 held ledger。CLI 验证新增字段；兼容旧服务缺省字段为 0，但旧服务不能代表本阶段验收。

迁移前必须协调暂停节点 admission、停旧版 API/后台 lease recovery 实例，再启动统一版本及 schema；禁止新旧 API 混合运行（旧版二段式 release 无 ledger 防护，不能让其连接新版生产库）。本次没有自动释放历史残余或过期远程预约、没有实际进程退出证明；若存在隔离任务，继续保持维护 gate。不要手工清零或删除 ledger。

### 19.3 测试

新增真实 PostgreSQL 两节点 E2E：注入 claim 与 ledger/counter 写入后的异常、终态/ledger/counter 写入后的异常，验证各自整体回滚；六并发竞争两个槽位、空 poll 不占用槽位；retry 与 cancel 分别释放精确 ID、旧 token 不能释放新 ID；legacy 正常终态不影响 tracked slot；孤立 held 即使 task 状态和计数漂移也不能 resume。API 合约验收取消分段式 reserve/release、429/409、维护竞争；CLI 校验 held 非零阻止 drained。实际远程执行进程树证据及隔离任务的授权处置仍为下一阶段。

## 20. R1-04B-02B-02B-03A：过期远程任务管理员授权终态处置

### 20.1 原则及操作责任

远程任务超时依旧隔离。新增人工事件处置接口，**不提供 force、自动重跑、批量清零或自动解除维护**。这是由可信管理员提交的停机证据声明，并非服务端通过 OS 验证的进程终止证明。

1. 先将受影响 Node 置于 maintenance 并保留 generation。确认没有旧版 API/后台回收程序连接此库。
2. 在真实主机上禁用且停止服务/自动重启机制；核对实例、所有执行进程及其后代、脱离服务管理器的进程、在途请求均已退出或完全静止。仅有服务管理器 stopped、heartbeat 超时、PID 不存在、租约过期均不足。如无法确认则不要处置。
3. 检查并保全工作树、外部写入/副作用、凭据及事件证据；将实际取证记录存放于受控事件系统，使用不含敏感内容的事件编号引用。禁止通过接口上传日志、命令、路径、令牌或 URL。管理员对三项声明负责。
4. 获取当前 reconciliation 快照，逐条核对 task_id、reservation_id、fencing_token、status、lease_until。未管理的历史预约、孤立 ledger、计数漂移等另行调查；不得伪造记录或删除账本。

### 20.2 API 与数据契约

`POST /api/admin/agent-nodes/{node_id}/maintenance/reconciliation/tasks/{task_id}/resolve`

只在可信 admin_authorizer 配置时开放；租户管理员或平台管理员按现有权限授权，actor 从认证 principal 提取。Node bearer 不授权。请求示例（所有标识与时间均须替换为实际值；operation_id 由操作者生成新的随机 UUID hex）：

```json
{
  "tenant_id": "tenant-a",
  "instance_id": "instance-a",
  "maintenance_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "operation_id": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "reservation_id": "cccccccccccccccccccccccccccccccc",
  "fencing_token": 7,
  "expected_status": "running",
  "expected_lease_until": "2026-12-30T12:00:00.000000+00:00",
  "evidence_ref": "INC-20261230-001",
  "confirm_service_disabled_and_stopped": true,
  "confirm_all_execution_processes_quiesced": true,
  "confirm_side_effects_reviewed": true
}
```

- 精确要求当前 tenant/node/instance/maintenance、active task、owner、fence、持久 reservation、观测状态和带时区的租约时刻一致；在 node -> task 行锁内用数据库实际时钟及服务端时钟确认已过期，校验账本及预约计数与活跃任务的匹配。旧快照、正常活跃租约、错误代次/身份、未跟踪历史分配或计数漂移拒绝（409）；跨租户权限 403；缺失资源 404；无效格式/不完整或未确认的声明 422。
- claimed/running -> dead_letter；cancel_requested -> cancelled。保留任务的原 assigned_node_id、workspace、attempt/fence 和 reservation 身份；清除有效 lease owner/until，不触发依赖任务，也不重排队。仅释放该次 attempt 的 reservation（release_reason=operator_resolved_expired_lease）和一个计数。
- 在同一事务内提交任务终态、ledger release、counter 递减及 agent_task_recovery_decisions 审计记录；审计保存 actor、三项声明、事件编号、原快照、结果和决策时间。tenant_id + operation_id 唯一，task_id + fencing_token 唯一。同一 actor、相同请求再次提交返回原始历史回执（replayed=true），不会二次释放；改变参数/actor、已处置 attempt 换操作 ID 均拒绝。无部分提交。
- 回执明确 operator_attested=true、process_exit_verified=false、reservation_released=true、requeued=false、maintenance_resumed=false；历史回执不是实时 drain 状态。只读 reconciliation 仍为 read_only=true / release_authorized=false。
- 全部任务处置后，重新核对 reserved_slots、active_tasks、held_reservations 均为零，再由管理员按本手册确认服务身份、健康状态及副作用处理结果、明确独立 resume。没有自动重启、自动恢复领取或自动重试。

### 20.3 验收与剩余边界

真实 PostgreSQL 两节点 E2E：精确 terminal disposition/账本/审计，其他预约保持原值，旧 lease 无法提交，重复操作及不同 actor 拒绝，过期及状态快照核对，取消请求独立处置，审计 insert 后故障整体回滚，并发同操作仅执行一次，历史残余和无追踪分配仍拒绝。HTTP 合约检查无 admin 路由、跨租户、额外属性（包括 requeue 和伪造 actor）、严格声明格式。

暂不提供 OS 自动证明、进程级 execution_id 与 reservation 绑定、受控进程树容器、强制停止、legacy 残余释放、实际 WinSW/LaunchDaemon 断电验证。下一增量 03B 补充 worker 执行身份绑定及独立进程退出证据，之后再设计严格 fencing 的历史残余处理。禁止新旧版本并行运行；本接口依赖 02B-02 账本。

## 21. R1-04B-02B-02B-03B-01：任务执行身份与根进程观测

### 21.1 领取及持久化身份

- 新 HTTP claim 请求必须明确 `execution_protocol: 1`；旧 worker 无版本字段直接 422，不占用预约。新 server 为每次登记节点领取生成随机 execution_id（32 位 UUID hex），与 reservation_id、task_id、tenant/node/instance、fencing_token 同事务写入 agent_tasks 与 agent_task_reservations；每个执行 ID 在持久预约表中全局唯一，重试生成不同 ID，历史账本不可覆盖。纯 queue-only worker 保留原协议；迁移前已领取但未绑定的 legacy task 可使用原有效租约完成，不能通过新协议产生无绑定的远程任务。
- workspace/start/renew/get/complete/fail/cancelled/events 对新绑定任务全部要求本次 execution_id，持任务行锁核验当前 lease、fencing 和准确 held ledger。缺失/错误执行 ID 或过期 lease 403，账本与任务绑定不一致 409。start 同事务写入 execution_started_at（server 已接受 start，非实际 OS spawn）。
- 事件持久化附带 fencing_token 和原 lease owner（不向客户端回显 owner）；新事件必须拥有当前 lease/execution，重复事件须匹配原 fence/owner/content 才能读取原回执，旧 attempt 的 exact replay 不修改队列，换用新 fence 或改变内容拒绝。旧 schema 无事件身份记录时，重放必须重新验证当前有效租约。
- reconciliation schema_version=2 样本增加 execution_id、execution_started_at，不返回原始过程日志，ledger mismatch 也检查执行 ID；无预约的 orphan execution binding 保持隔离。后台超时恢复不会重排含执行 ID 的远程记录。

### 21.2 Worker 与执行记录

新 worker 校验 claim 返回的执行 ID 和预约 ID，先 renew 确认 claimed 状态才进行本地工作树变更；所有请求传递 server ID，CodingAgentRunner.execution_id 与 ContainerTestRunner.test_id 复用该 ID，单个 runner 实例内拒绝重复 ID 启动。真实 Popen 后报告 process_root_spawned（kind、根 PID），观察到 Popen.poll 返回时报告 process_root_exited（退出码、process_tree_verified=false），未观察到时报告 process_root_exit_unobserved。事件使用同一执行 ID/sequence/fence 持久化到 server；通信失效不能声称已记录或进程已退出。未启动前取消不伪造 spawn/exit。coding runner 异常时尽力终止根进程/既有进程组，sandbox 输出 drain 限时。

异常超时、输出超限、运行中取消、未观察到根退出、runner 抛异常或终态提交响应不确定时，worker 不发送新的 fail/retry/cancelled 作为补偿，不删除 worktree，停止续约及当前 worker 的后续轮询；服务端维持预约（若正常终态事务实际上已提交，则以持久状态为准）。下一步由管理员按第20节查看隔离任务。正常返回且 root exit 观察成功的常规任务仍按现有完成或失败流程处理；未启动时已取消可直接确认取消。review 为进程内处理，不伪造子进程事件。

### 21.3 边界与验证

这不是 Job Object/cgroup/进程树收容方案。root PID 是节点报告的观测值，不是防 PID 复用证据；容器 CLI 退出也不代表容器退出。服务重启后仍可能重新使用 instance，需后续 boot/process identity fencing 和独立持久本地 journal；当前停止轮询仅限制当前 worker 进程，不声称阻止服务管理器重启。因此 process_exit_verified 恒 false，管理员处置仍需外部完整停机证据；不自动释放历史残余计数。

部署要求：先完整停止旧 API、后台回收和旧 worker，协调 gate 和 schema，再统一升级；禁止混用。新增真实 PostgreSQL E2E 检查 claim ID 与 ledger、全部错误身份操作拒绝、start 持久化、事件 exact replay、retry 独立 ID、篡改 ledger 绑定阻止 renew；本地真实 Python 子进程验证 root spawn/exit 和重复 ID 拒绝，容器 CLI 测试仅以 subprocess fixture 验证边界，不是真实容器验收。下一增量 03B-02：跨平台根进程/子进程身份、本地持久 journal、服务重启 fencing 及实际 Job Object / POSIX 收容验证。

## 22. R1-04B-02B-02B-03B-02A：本地执行日志、互斥启动及重启隔离

### 22.1 持久化与准入

- CLI 构建的 Agent Node 在原 state_db 同一持久数据目录使用 `<state_db>.execution-journal.sqlite3` 与稳定 `.lock` 文件；SQLite FULL 同步事务，按 tenant/node 绑定数据库，按 instance/随机 worker session 区分每次运行。POSIX 使用 flock，Windows 使用非阻塞字节范围锁；worker 从 initialize 前到轮询结束持有锁。锁释放（包括进程崩溃）不删除日志。需使用本机受保护持久磁盘，权限由管理员配置；不可将目录同步/迁移/复制给其他节点，不可删除/替换 lock 或 DB。日志非防恶意管理员篡改的安全边界。
- 每次 claim 发出前持久化 claim_pending（含随机 operation_id）；只有收到明确空结果才关闭为 no_task。丢失或格式不合法响应、SQLite 写入失败、进程退出均保持待处置记录，即使尚不知道 task_id。已确认的空轮询仅保留最近100条，不无限增长；真实执行记录不自动删除。
- 领取后、操作工作树前验证服务器完整 tenant/node/instance/owner、状态、reservation_id、execution_id 和 fence；记录 claimed -> workspace_intent -> start_intent -> runner_intent。实际 Popen 根进程观测在远程事件请求之前落盘（PID、退出码、kind），不存任务 payload、输出、凭据、env 或工作树路径。终态请求前写入 terminal_pending；只有响应精确匹配 task/reservation/execution/fence、动作许可的状态时才写 settled；正常 coding/test 提交还要求本地已记录根进程退出观测。服务器可能已提交而客户端未确认，此时仍保持本地待处置，不能盲目重试或补发 fail。
- 启动时任何未结记录（含不同 instance）阻止 worker 激活与领取；同目录并发进程也拒绝。CLI check 额外显示 pending 数和警告。服务端 activate_instance 在 registry 锁内即使同一 instance、未进入维护，也拒绝存在 active task、slot 或 held ledger 的启动，避免旧版缺日志节点/复制配置绕开已有分配。正常已运行 worker 的续租、终态不依赖再次 activate。
- 该机制防止本地重启丢失待处置记录；不声明能阻止复制 credential 到另一目录/机器、旧版本程序绕过或服务管理器自动重启。编程库单独调用 AgentNodeWorker 可不注入日志，仅供测试/专用集成，真实 CLI 总是注入。服务器未进入维护但无待处理分配时仍可以启动注册实例。

### 22.2 检查与明确处置流程

以下命令以同一服务配置执行；status 不调用凭据/服务端，不创建数据库，不读取任务正文或输出：

```bash
python -m lab_app.agent.node_cli execution-journal-status --config node.json
python -m lab_app.agent.node_cli execution-journal-status --config node.json --operation-id <operation-id>
```

状态退出 0 表示日志已初始化且无 pending；2 表示未初始化、存在 pending 或读取失败。不代表没有正在运行的 worker 或已验证进程树退出。发生 claim_pending/runner_intent/terminal_pending 等异常时：

1. 禁用并停止实际服务与自动重启，确认所有执行进程、后代、容器和在途请求完全静止，检查工作树及外部副作用。禁止仅根据本地 PID、根退出、服务 stopped 或租约超时作判断。
2. 管理员在服务器开启 maintenance，按第20节独立处理异常任务；读取同一 maintenance_id 的实时结果，确保 active_tasks=reserved_slots=held_reservations=0。若服务器已正常提交但响应丢失，仍需获取明确 drained 状态。历史残余/损坏记录由事件处置流程调查。
3. 在保持同一维护代次和真实停机的条件下，用同一配置及能够读取 Node 凭据的授权服务身份明确关闭一个本地 operation（不修改服务器）：

```bash
python -m lab_app.agent.node_cli execution-journal-resolve --config node.json \
  --operation-id <operation-id> --maintenance-id <maintenance-id> \
  --evidence-ref INC-20261231-001 --confirm-service-disabled-and-stopped \
  --confirm-all-processes-quiesced --confirm-side-effects-reviewed
```

处置要求存在日志、精确 operation/instance、三项真实声明与不含秘密的事件编号、获取同一配置对应节点的现代 held ledger 字段及精确 drained maintenance；同时持有执行锁。实际检查与本地 SQLite 提交并非跨服务器分布式事务，因此管理员必须维持 gate，禁止他人并发 resume。关闭状态 operator_closed，保留原身份、事件历史、maintenance_id、evidence_ref；相同历史回执可重放，不再次关闭或修改服务器。返回 process_tree_verified=false、server_mutated=false、maintenance_resumed=false。对损坏日志不自动初始化、不清零、不删文件、不自动强杀进程。恢复前先重新检查日志、服务真实身份/凭据/健康与服务器维护状态，然后由管理员独立恢复启动和授权 resume。

### 22.3 测试与后续边界

真实 SQLite + 子进程测试模拟持锁时并发拒绝、强制杀死 worker 后日志仍在且重启拒绝；精确终态回执、无进程树假证明、错误代次/缺 ledger/未确认副作用/跨 instance/损坏 DB 均保持阻塞；CLI 只读、不调用凭据、显式处置必须读取服务器现代 ledger；worker 领取响应丢失或身份不匹配不执行也不补发终态；真实 PostgreSQL 同 instance 重启必须待预约结束。Windows/macOS CI 增加真实跨进程锁与 Python 根进程观测测试。

本增量未实现 Windows Job Object、不支持自动收容已逃逸的 POSIX 子进程，也未证明容器 CLI 对应容器退出、磁盘物理断电 durability 或同账号恶意代码无法篡改数据。下一增量 03B-02B：Windows Job Object（从创建阶段无竞态收容）与 POSIX 受控进程组、子进程退出及超时清理的真实平台验证；随后再补容器实例隔离、重启证据与服务实机测试。本次升级要求旧版 worker/后台/服务协调停机、维护 gate 及原持久目录保留，禁止混合版本并行运行。

## 23. LAB-005I-04B-R1-04B-02B-02B-03B-02B：本地进程收容与安全退出

- Coding Agent 与 Container CLI 统一采用 process_scope。Windows 原生 EXE 使用
  `CREATE_SUSPENDED → AssignProcessToJobObject → ResumeThread`，匿名 Job 设置
  KILL_ON_JOB_CLOSE，不开启 breakaway；Job 分配失败不启动载荷，不回退为裸进程。
  支持的是管理员解析出的原生 EXE，CMD/BAT 包装器暂不支持，需配置可信原生入口。
- Linux/macOS 使用独立进程组。waitid WNOWAIT 或 kqueue 观察未回收的根进程，
  在 PID 锚点仍存在时完成组信号和固定系统 ps 成员观测，再回收根进程。
  终止包含有界 TERM/KILL、等待和输出排空。非零退出、正常退出、超时、取消、
  输出上限均适用。输出队列有限，长行按块读取，不因残留进程持有管道无限等待。
- 根退出事件新增 containment_kind、contained_scope_empty_observed、
  scope_had_residual_processes、output_stream_closed。既有 SQLite history 存储
  白名单收容证据事件，无需变更 schema。正常提交需确有 clean_scope_observed；
  残留或不确定证据阻断 complete/fail，保留 reservation；不得据此自动释放异常任务。
- 安全边界：process_tree_verified 始终为 false；POSIX 的 ps 是组成员快照，
  不能证明逃逸到其他 session/PGID 的进程，也不保证 worker 被强杀后组被清理。
  Windows Job 不等同完整机器级沙箱；权限、外部服务、文件及网络副作用仍需外部限制。
  Docker CLI 进程清空不等于 daemon 内容器停止，container_exit_verified=false。
  真实 daemon 容器 ID/标签、停止/删除/inspect 证据、孤儿回收与外部服务核验留待后续。
- 跨平台 CI 使用真实 Python 根进程与子进程验证正常根退出残留、取消、超时；
  Windows 额外验证另一个进程拥有 Job 时被强制终止，Job 关闭阻止后续载荷副作用。
  真实 Codex/OpenCode 安装入口与生产服务账户上的验证仍需独立环境。

## 24. LAB-005I-04B-R1-04B-02B-02B-03B-02C：Docker 容器独立生命周期与孤儿恢复

- 上一阶段 03B-02B 修正版 e84ff48 已通过 Linux/PostgreSQL、Windows、macOS、MCP 四项 CI。
- Test runner 不再直接 `docker run --rm`。受信管理员配置生成固定 create 参数，
  保留 digest pin、禁止拉取、network=none、read-only、cap-drop、pids/cpu/memory 等约束，
  显式 restart=no；先记 create intent，再 create、inspect、start --attach。
- 名称由 tenant hash + execution_id 派生；labels 包含管理标志、租户 hash、完整 execution_id。
  创建响应必须是完整 64 位十六进制 ID，且 inspect 的 Name、ID、labels、created 状态一致。
  每个控制步骤重新核验 daemon ID 指纹；使用独立空 Docker config，禁止继承外部 context/host/凭据。
  信任本地 daemon 管理员；daemon 查询与变更不是跨 API 调用原子事务。
- CLI root/进程收容退出不是 container exit：独立 inspect 必须确认 inactive/exited，
  daemon ExitCode 等于 CLI exit code，且没有 OOM/error；正常流程按完整 ID 非强制 rm --volumes，
  再用成功的 ps 查询验证 ID 与名称均不存在。仅清理该容器关联的匿名卷，不承诺卷级审计。
  超时、取消、残留、状态异常时尝试按同一完整 ID stop，再 inspect 后删除；
  cleanup 成功仍不允许异常任务自动释放、重试或标记成功。任何身份冲突/响应不明确阻断。
- SQLite 无 schema 变化，history 记录 create intent、已核验 ID、inactive 证据、removed 证据。
  正常 test complete/fail 同时要求 clean CLI scope、匹配退出码及已核验正常 container removal。
- `python -m lab_app.agent.node_cli execution-container-status --config <config> --operation-id <id>`
  按唯一日志 attempt 在原 daemon 上只读检测孤儿，未返回完整 create ID 则只按精确名称
  定位并核验完整 ID/labels，不停止或删除。状态未知不可作为释放授权。
  `execution-journal-resolve` 对已留 container create intent 的任务还要求同 daemon
  实时 absence 观测，与 drained maintenance generation、服务停用与副作用人工审查共同生效。
  该观测是时间点证据，不证明未来不会发生延迟 create；处理丢失请求时管理员必须确认 daemon/
  相关控制请求已静止。无历史 intent 的旧版本任务仍遵循原人工审查流程。
- 新增真实 Ubuntu Docker CI：准备 Alpine 实际 RepoDigest 后运行正常/非零退出、
  超时清理、owner 强杀后孤儿查询。其他平台跑无 daemon 故障注入；不宣称 Windows/macOS
  Docker Desktop、特殊远程 context、实际 Codex/OpenCode 工作进程、生产服务账户已通过上线验收。

- 首轮真实 Docker CI 揭示原有 `--mount ...,rw` 非法参数：去掉独立 rw 字段（bind 默认读写），
  保持根文件系统 read-only；真实测试同时检查工作区写入。控制命令 stdout 严格解析，
  stderr 不混入机器可读证据；CI 专用固定夹具允许显示参数拒绝原因。

- 真实工作区标记读写测试揭示 capability-drop 下默认容器 root 无法访问服务账户 0700 工作区。
  POSIX 执行使用服务账户实际有效 UID:GID（不 chmod、不恢复 DAC 权限）；适用直接映射宿主 UID 的
  daemon，userns-remap、Docker Desktop/Windows 权限映射仍需实机验证和受控配置。

## 25. LAB-005I-04B-R1-04B-02B-02B-03B-03A：Codex/OpenCode 原生入口、版本绑定及真实 CLI 冒烟

- 03B-02C 容器生命周期已通过 Linux/PostgreSQL、Windows、macOS、MCP、真实 Docker 五项 CI（9d93746）。
- Runtime 解析支持受信的原生程序；标准 Windows npm `codex.cmd`/`opencode.cmd` 只用于定位
  相邻的受支持 npm 包 manifest（@openai/codex、opencode-ai、@opencode/cli）。不读取/执行包装器、
  不调用 cmd.exe/PowerShell、不把 prompt 拼成 shell 命令。验证 package name、version、bin，
  脚本由解析后的原生 Node 执行、二进制直接执行；任意 .bat/.ps1、非预期 shim、逃逸 package root
  均拒绝。管理员仍需保护安装根、PATH、解释器、依赖和运行身份。
- `python -m lab_app.agent.node_cli discover --runtime all`：仅发现并探测已安装入口。
  `python -m lab_app.agent.node_cli runtime-probe --config node.json`：按指定配置探测，
  不读 OS keyring、不向模型/服务器发送请求，返回版本一致性。diag 仍保持非执行式。
- 已配置节点启动必须使用真实 CLI 语义版本（例如 0.77.0），不能继续使用任意占位 1.0。
  在启动和每次任务启动前，于独立临时 HOME 和 CWD 内无凭据执行有界 --version，
  仅接受干净 scope 退出及可识别版本，npm package version 与实际输出必须匹配；
  节点报告经过验证的版本，既有版本变化触发重新审批的规则仍适用。
  启动记录直接调用的 executable/entry/manifest 的 SHA-256；运行前拒绝路径或内容漂移。
  不是签名校验、全部依赖校验或原子防替换证明。
- coding_agent 配置可指定 `npm_package_root`（管理员处理特殊安装位置）和 `node_executable`。
  缺省 argv_template：Codex exec --json --sandbox workspace-write -- {prompt}；
  OpenCode run --format json -- {prompt}。显式模板必须使用对应 exec/run 和末尾两个独立参数
  --、{prompt}。不自动启用任意运行参数、不在 shell 中展开模型输入。现有模板须按此迁移。
  Windows 超长 argv 在 spawn 前拒绝；prompt 仍作为 argv 传递，不能放入凭据。
- 正常任务默认 HOME、XDG、临时目录在 Git worktree 外，结束后清除；明确管理员配置的运行
  目录/密钥例外。secret_env 精确值在本地输出和流式事件中跨 chunk 遮蔽；不能保证编码、
  变形、部分值或外部日志的全面脱敏。禁止 NODE_OPTIONS/NODE_PATH 等加载器注入。
- 跨平台测试包含真实 Node shim、恶意字符 prompt 的独立 argv、版本失配、manifest 越界、
  入口变更、输出遮蔽。新增实际 npm 发行版固定版本 smoke（Codex 0.77.0、OpenCode 1.15.4）
  在 Linux/Windows/macOS 运行 --version 和 exec/run --help。固定版本只是 CI 试验样本，
  不是生产版本建议；不使用模型凭据、不发生付费模型请求。真实生成→测试→审核→提交及 MindOS
  联调另行在获授权的真实服务账户/模型环境验证。
