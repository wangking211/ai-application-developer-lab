# LAB-005I-04：Linux Agent Node 安装、升级与卸载

状态：Linux 安装/升级脚本和安全卸载脚本已提交；需在目标发行版验证真实 systemd、Keyring 与 Runtime 环境。

## 1. 设计约束

- 应用按 Git commit SHA 安装到独立版本目录：`/opt/mindos-agent/releases/<release>`。
- `/opt/mindos-agent/current` 是原子切换的当前版本符号链接。
- 配置保存在 `/etc/mindos-agent/<instance>.json`，已有配置永不覆盖。
- SQLite 状态、Worktree 和 Node 工作数据保存在 `/var/lib/mindos-agent`。
- Node secret 仍只保存在 OS Keyring；安装器不接触、不导出、不复制密钥。
- 已 Enrollment 的 Node 升级后复用原 Node 身份；未 Enrollment 的 Node 只安装，不启动服务。
- 卸载默认只删除服务和应用版本，不删除配置、凭据、状态数据库或 Worktree。

## 2. 系统要求

- 支持 systemd 的 Linux 发行版。
- Python 3.11+、Git、systemd、flock、tar。
- 能访问 Python package index 或组织内部镜像。
- 管理员已准备不含密钥的 Node JSON 配置。
- 需要运行真实任务时，预先安装并批准 Codex/OpenCode CLI。
- 若启用 Sandbox，另行安装经批准的容器引擎和受控镜像。

**Headless Keyring 提醒：** Linux 的 Python Keyring 必须连接可用的安全 Secret Service 后端。普通 systemd system service 默认没有桌面 DBus session；安装脚本不会悄悄退回明文文件后端。部署前必须为专用服务账户配置并验证可非交互访问的 Secret Service，或者完成组织批准的 Linux 凭据后端适配。不要把个人桌面用户的 Keyring 凭据复制给服务账户。

## 3. 首次安装

在已检出的仓库根目录执行：

```bash
sudo bash deploy/agent-node/linux/install.sh \
  --source "$PWD" \
  --config /path/to/node-a.json \
  --instance node-a
```

脚本执行：
1. 校验配置结构、源码目录和 systemd 模板。
2. 创建 `mindos-agent` 专用系统账户。
3. 创建配置、数据和版本目录。
4. 首次安装时复制配置；若配置已存在则保留，不覆盖。
5. 创建独立 Python venv 并安装 requirements。
6. 执行 Python compileall 检查。
7. 原子切换 current symlink。
8. 安装 systemd unit。
9. 未 Enrollment 时保持服务停止；已有 Node 身份时才启用并重启。

安装器不会替用户生成或猜测 tenant_id、repository_id、Runtime 参数或 enrollment code。

## 4. Enrollment 与首次启动

先确认专用服务账户可以访问安全 Keyring 后端，再以同一账户执行交互式 Enrollment：

```bash
sudo -u mindos-agent /opt/mindos-agent/current/venv/bin/python \
  -m lab_app.agent.node_cli enroll \
  --config /etc/mindos-agent/node-a.json
```

Enrollment 后检查：

```bash
sudo -u mindos-agent /opt/mindos-agent/current/venv/bin/python \
  -m lab_app.agent.node_cli check \
  --config /etc/mindos-agent/node-a.json
```

管理员批准 Node 与 Runtime 后，启动服务：

```bash
sudo systemctl enable --now mindos-agent-node@node-a
sudo systemctl status mindos-agent-node@node-a
sudo journalctl -u mindos-agent-node@node-a -f
```

若 `check` 报告仓库不干净，先人工处理未提交变更；Worktree 从 committed HEAD 创建，不会隐式复制未提交文件。

## 5. 升级

升级前建议暂停接收新任务，等待当前任务完成或由管理员按任务恢复规范处理。备份状态库：

```bash
sudo systemctl stop mindos-agent-node@node-a
sudo cp -a /var/lib/mindos-agent/node-state.sqlite3 \
  /var/lib/mindos-agent/node-state.sqlite3.backup.$(date -u +%Y%m%d%H%M%S)
```

在新代码 checkout 根目录重复执行安装命令：

```bash
sudo bash deploy/agent-node/linux/install.sh \
  --source "$PWD" \
  --config /path/to/node-a.json \
  --instance node-a
```

若配置中已有 node_id/instance_id，安装器会尝试重启服务。新版本启动失败时尝试切回上一版本符号链接。安装器保留当前版本和前一版本，清理更旧的应用版本；不会删除配置、Keyring、SQLite、Worktree 或 Git checkout。

**版本回滚：** 先停止服务，将 `/opt/mindos-agent/current` 指回 `/opt/mindos-agent/releases/<previous-release>`，再启动服务。回滚前需确认数据库 schema 与旧版本兼容；若 schema 已发生不兼容迁移，不得盲目回滚。

## 6. 卸载

```bash
sudo bash deploy/agent-node/linux/uninstall.sh --instance node-a
```

默认保留：
- `/etc/mindos-agent/node-a.json`
- OS Keyring 中 Node secret 和 Runtime secrets
- `/var/lib/mindos-agent` 下的状态数据库与 Worktree
- 已注册的本地 Git checkout

如需彻底销毁 Node，先由 MindOS 管理员撤销 Node 凭据，再按数据保留政策人工删除配置、Keyring 条目和本地工作数据。卸载脚本不会替管理员撤销远端 Node，也不会自动删除本地凭据。

## 7. systemd 权限

当前 unit 模板的 `ReadWritePaths` 默认包含 `/etc/mindos-agent`、`/var/lib/mindos-agent` 与 `/srv/git`。配置目录由 root 管理、mindos-agent 组可写，以允许 Enrollment 保存非敏感 Node 元数据。若 Node JSON 中的 `workspace_root`、`state_db` 或 Git checkout 位于其他路径，管理员必须逐项评估并调整 ReadWritePaths。不要为了消除权限错误而将整个文件系统或用户 home 设为可写。

服务账户应为低权限账户。不要将 Docker socket、SSH 私钥、个人 home、生产密钥目录加入可写路径。

## 8. 当前不自动化的部分

- Linux Secret Service 的 headless systemd 集成：按发行版和组织安全规范配置后再验收。
- Windows WinSW 服务安装脚本和 macOS launchd 安装脚本：后续跨平台安装器阶段完成。
- Codex/OpenCode 各版本 argv 与非交互式认证：必须在真实目标版本上验证，不能依赖模板默认值。
- 真实设备升级、故障回滚、任务运行期间重启：需在测试节点进行演练后才能标记生产可用。
