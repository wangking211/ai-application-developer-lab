# LAB-005I-04B：Windows 与 macOS Agent Node 安装

状态：Windows PowerShell 安装/卸载脚本、macOS 安装/卸载脚本已提交。目标系统实际运行、服务账户权限、Keyring 非交互访问仍须按设备验收。

## 1. Windows

### 要求

- Windows 10/11 或 Windows Server。
- Python 3.11+、Git。
- 管理员 PowerShell。
- 由管理员从官方渠道获取并校验签名的 WinSW 可执行文件；本仓库不分发第三方二进制。
- 专用 Windows 服务账户。该账户必须与 Node/Runtime 凭据写入 Windows Credential Manager 时使用的账户一致。

### 安装

在仓库根目录运行：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\deploy\agent-node\windows\install.ps1 `
  -Source $PWD `
  -Config C:\staging\node.json `
  -Instance node-a `
  -ServiceAccount '.\mindos-agent' `
  -WinSW C:\tools\winsw\winsw.exe
```

脚本会创建版本目录、venv、安装依赖、运行 compileall、保留已有配置、建立 current Junction，并注册 WinSW 服务。若未传入 WinSW，则只安装应用，不注册服务。

安装后必须在 Windows Services 中将服务 Log On 身份设置为 `-ServiceAccount` 对应账户。脚本不会要求或保存服务账户密码，也不会将服务设为 LocalSystem。检查服务账户对 ProgramData 配置/数据目录、Git checkout、Worktree 和 Runtime 可执行文件的权限。

以服务账户登录或使用受控的 RunAs 会话，完成 enrollment 和 Runtime 凭据写入：

```powershell
C:\MindOSAgent\current\venv\Scripts\python.exe -m lab_app.agent.node_cli enroll --config "$env:ProgramData\MindOSAgent\node-a.json"
C:\MindOSAgent\current\venv\Scripts\python.exe -m lab_app.agent.node_cli check --config "$env:ProgramData\MindOSAgent\node-a.json"
```

管理员批准 Node 后再启动对应服务。服务注册后不会在未 Enrollment 时自动启动。

### 升级

使用新版本源码再次运行 install.ps1，传入相同 Root、Instance、Config 和 ServiceAccount。安装器保留已有 JSON 和 ProgramData 数据，应用按版本目录部署。升级会停止服务后切换 current Junction；Junction 切换不是原子操作，因此必须在维护窗口进行。若新版本启动异常，人工将 current Junction 指回上一版本再启动。

### 卸载

```powershell
.\deploy\agent-node\windows\uninstall.ps1 -Instance node-a
```

卸载脚本移除指定服务和应用版本；若仍有其他 Node 服务，则保留共享应用版本。默认保留 ProgramData 配置、Credential Manager 凭据、状态数据、Worktree 和 Git checkout。

## 2. macOS

### 要求

- macOS，Python 3.11+、Git。
- 管理员权限。
- 预先创建专用服务账户，并确定该账户的 Keychain 使用和解锁策略。
- 服务账户可访问配置、工作目录、仓库及 Runtime。
- OS Keyring 的 macOS Keychain 必须能在 LaunchDaemon 非交互上下文访问。普通登录 Keychain 可能锁定；未完成验证前不要启用自动启动。

### 安装

```bash
sudo bash deploy/agent-node/macos/install.sh \
  --source "$PWD" \
  --config /path/to/node-a.json \
  --instance node-a \
  --service-user mindos-agent
```

默认只安装并生成 LaunchDaemon plist，不自动启动。确认服务用户能访问 Keychain 后，可加 `--start`。以同一服务账户执行 enrollment、secret-set 和 check。配置保存在 `/Library/Application Support/MindOSAgent/node-a.json`，已有配置不会覆盖；配置目录归服务账户管理，以便 CLI 写入 enrollment 元数据。

macOS 安装器按 commit 建立版本目录，并切换 `/opt/mindos-agent/current`。升级前先停止对应 LaunchDaemon，并备份 SQLite 状态与 Worktree。符号链接切换及 launchd reload 需要在维护窗口执行。

### 卸载

```bash
sudo bash deploy/agent-node/macos/uninstall.sh --instance node-a
```

默认移除指定 LaunchDaemon plist 和应用版本（若无其他 Agent Node 实例），保留配置、Keychain 凭据、Node 状态、Worktree 与 Git checkout。销毁 Node 前应先在 MindOS 管理端撤销凭据。

## 3. 多实例与数据保护

- 不同实例使用不同 instance 名称、配置文件和远端 Node 身份。
- 同一主机共享应用 release 目录，但不共享 Node Secret、SQLite 状态或 Worktree。
- 卸载某个实例时，若检测到其他实例，保留共享应用版本。
- 不要把一个 Node 的 Keyring/Keychain 条目复制到另一台机器。
- Windows Junction 切换不是原子操作；macOS launchd 的 Keychain 解锁能力与实际服务账户有关。
- 当前脚本尚未在真实 Windows/macOS runner 上执行 CI；目标系统部署验收通过前不得标记生产可用。

## 4. 验收清单

- [ ] Windows PowerShell 脚本执行策略、Python、Git 和 WinSW 校验通过。
- [ ] Windows 服务以专用账户运行，Credential Manager 读取正常。
- [ ] Windows Node 重启后身份、SQLite 和 Worktree 保留。
- [ ] macOS LaunchDaemon 以专用用户运行。
- [ ] macOS Keychain 在无交互启动时可读取 Node Secret。
- [ ] 两个平台升级不会覆盖已有配置或重新 Enrollment。
- [ ] 卸载单个实例不会破坏其他实例的共享运行版本。
- [ ] Codex/OpenCode 在服务账户下完成真实任务并回传结果。
