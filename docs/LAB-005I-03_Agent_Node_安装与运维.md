# LAB-005I-03：跨平台 Agent Node 安装与运行

状态：CLI、OS Keyring 接入和三平台服务模板已提交；真实设备安装仍需部署验收。

## 1. 组件

- `lab_app/agent/node_cli.py`：配置加载、一次性 enrollment、OS 凭据存储、运行前检查和 Worker 启动。
- `deploy/agent-node/node.example.json`：不包含任何密钥的配置模板。
- `deploy/agent-node/systemd/mindos-agent-node@.service`：Linux systemd 模板。
- `deploy/agent-node/windows/mindos-agent-node.xml`：Windows WinSW 服务包装模板。
- `deploy/agent-node/macos/com.mizhike.mindos-agent-node.plist`：macOS launchd 模板。
- `tests/test_node_cli.py`：配置与敏感信息持久化测试。

核心 Worker 仍是跨平台 Python 组件。当前服务模板是部署样板，不代表已在目标设备安装或启动。

## 2. 安装 Python 环境

建议使用 Python 3.11+、Git，以及管理员批准的 Agent CLI。

Linux 示例：

```bash
sudo useradd --system --create-home --home-dir /var/lib/mindos-agent mindos-agent
sudo mkdir -p /opt/mindos-agent/app /etc/mindos-agent /var/lib/mindos-agent /srv/git
sudo chown -R mindos-agent:mindos-agent /var/lib/mindos-agent
python3.11 -m venv /opt/mindos-agent/venv
cd /opt/mindos-agent/app
# 将仓库部署到此目录，然后：
/opt/mindos-agent/venv/bin/pip install -r requirements.txt
```

生产环境应固定依赖版本并使用受控制品，不建议直接从浮动分支更新生产 Node。

## 3. 配置和本机仓库

复制模板到系统配置目录，按真实设备修改 server URL、tenant、runtime、工作区目录、数据库目录和本地 Git checkout：

```bash
cp deploy/agent-node/node.example.json /etc/mindos-agent/node-a.json
chmod 600 /etc/mindos-agent/node-a.json
```

配置说明：
- `server_url` 必须使用 HTTPS。
- `tenant_id` 必须与管理员创建的 enrollment code 所属租户一致。
- `repositories[].repository_id` 必须与服务端授权的 repository_id 一致。
- `repositories[].local_path` 是 Node 本机已有的 Git checkout，不会由 Server 传输绝对路径。
- `coding_agent.argv_template` 必须根据本机已安装 CLI 版本核验；不能直接假设 Codex 与 OpenCode 参数一致。
- capabilities 只声明该 Worker 已配置并准备好执行的能力。没有 Sandbox 时不要声明 test；当前 CLI 尚未集成 review_handler，因此不能声明 review。CLI 会对此 fail closed。
- 测试 Runtime 必须另外配置 Sandbox、digest 固定的镜像和批准的固定 argv。
- 配置文件禁止存储 node_secret、API key、OAuth token 或其他凭据。

## 4. Enrollment 与凭据

先安装可用的 OS Keyring 后端。CLI 在消耗一次性 enrollment code 前会检查 Keyring 是否可用：

```bash
/opt/mindos-agent/venv/bin/python -m lab_app.agent.node_cli enroll --config /etc/mindos-agent/node-a.json
```

输入一次性 enrollment code 时不会回显。Node secret 只保存到 OS Credential Store，不写入 JSON 配置。

Linux 推荐 Secret Service / GNOME Keyring 等可用的 OS 凭据服务，并确保 systemd 服务运行用户能访问其 Secret Service。无安全后端时 CLI fail closed，不会退回明文文件存储。

Windows 使用系统 Credential Manager 后端；macOS 使用 Keychain。运行服务的账户必须与保存凭据的账户一致，或使用组织批准的凭据共享方式。

Runtime API Key 可以单独写入 OS Keyring：

```bash
python -m lab_app.agent.node_cli secret-set --account codex-openai-api-key
```

在 JSON 的 `coding_agent.secret_env` 中配置环境变量到 Keyring account 的映射，例如：

```json
{
  "secret_env": {
    "OPENAI_API_KEY": "codex-openai-api-key"
  }
}
```

这里的 JSON 片段放在 `coding_agent` 对象内部。运行时才从 Keyring 读取并注入 Agent 子进程环境；不打印、不写入配置、不传给 Server。对于依赖交互式 OAuth 登录的 CLI，必须先确认其服务账户登录与凭据恢复方式；不要复制开发者个人 home 目录中的认证文件到 Worktree。

## 5. 运行前检查与前台启动

```bash
python -m lab_app.agent.node_cli check --config /etc/mindos-agent/node-a.json
python -m lab_app.agent.node_cli run --config /etc/mindos-agent/node-a.json
```

先以前台方式启动并观察。check 命令会检查 OS Keyring 凭据、配置、Git checkout、默认分支、Runtime 可执行文件和 Worktree root 写权限；若 checkout 存在未提交变更，会给出警告，因为 Worktree 从已提交 HEAD 创建，不会自动带入本地未提交内容。
- Node heartbeat 正常。
- Runtime 报告并由管理员批准。
- Node 领取任务后能创建本机 Worktree。
- workspace_id 绑定成功后才启动任务。
- Coding Agent 输出事件回传。
- 任务完成或失败状态正确写回。

## 6. Linux systemd

将模板复制到 `/etc/systemd/system/`，确认 User、Group、WorkingDirectory、Python 路径、配置文件名和 ReadWritePaths 与设备实际目录一致：

```bash
sudo cp deploy/agent-node/systemd/mindos-agent-node@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mindos-agent-node@node-a
sudo systemctl status mindos-agent-node@node-a
journalctl -u mindos-agent-node@node-a -f
```

systemd 模板使用严格文件系统隔离。必须将本机 Git checkout 根目录和 Node 数据目录明确加入 ReadWritePaths；不要扩大到整个 home 或系统根目录。Secret Service 需能在该服务账户上下文中访问，否则应使用组织批准的 systemd credential/secret backend 适配，不得降级为明文文件。

## 7. Windows Service

使用管理员批准并固定版本的 WinSW，将 `deploy/agent-node/windows/mindos-agent-node.xml` 与 WinSW 可执行文件放在服务目录。修改 Python、应用目录和配置路径后，按 WinSW 文档安装/启动服务。服务登录账户应具备：
- 访问 Windows Credential Manager 中 Node secret 的权限。
- 读取配置文件的权限。
- 访问已注册 Git checkout 和 Worktree root 的权限。
- 访问 Docker Desktop/Podman 的受控权限（若启用 Sandbox）。

不要使用 LocalSystem 作为默认运行身份；使用专用低权限服务账户。WinSW 二进制由部署管理员从官方来源单独获取并校验签名，本仓库不打包第三方二进制。

## 8. macOS launchd

将 plist 安装到合适的 LaunchDaemon/LaunchAgent 目录，并按服务运行账户调整 Python、应用、配置、日志与工作目录。Keychain ACL 必须允许服务账户非交互访问凭据；否则应改用组织批准的 secret backend。部署前先验证前台运行和 keychain 解锁策略。

## 9. 安全与运维约束

- 每台机器独立 node_id、node_secret、instance_id、本地 SQLite 状态库与 Worktree root。
- Node secret 只保存在 OS Keyring；泄露时由管理员撤销 Node 并重新 enrollment。
- Node 不接收任意 shell 命令；Runtime executable、argv 模板、测试镜像和测试参数必须由管理员配置。
- Codex/OpenCode CLI 认证不得继承不受控的宿主机环境变量；需要的 API Key 通过 OS Keyring 的显式 secret_env 映射注入。
- Worker 以专用低权限账户运行；容器优先 rootless、网络关闭、只读根文件系统、资源限额。
- 不挂载 Docker socket、SSH 私钥、宿主机 home 或生产密钥目录到测试容器。
- 更新前备份 Node SQLite 状态和 Worktree；不要清理仍有活动任务或未审核变更的 Worktree。
- Node 离线或永久下线时，不得把它的 workspace_id 直接分配给另一 Node；需先做受控迁移或重新 checkout/patch 导入。

## 10. 测试

```bash
python -m unittest discover -s tests -p 'test_node_cli.py' -v
python -m unittest discover -s tests -p 'test_agent_node_worker.py' -v
python -m unittest discover -s tests -v
```

CI 只能验证 Python 测试和 Linux 模板的静态内容；Windows Service、macOS launchd、Linux Secret Service、真实 Codex/OpenCode 认证与双机网络连通性必须在目标 OS 上进行人工部署验收。

## 11. 真实设备验收清单

- [ ] 两台设备安装 Git、Python 和指定 Runtime。
- [ ] 两台设备分别 enrollment，凭据进入各自 OS Credential Store。
- [ ] Server 管理员批准两台设备的 Runtime 和 capabilities。
- [ ] 两台设备各注册一个真实本地仓库 checkout。
- [ ] 两个 Node Worker 以服务方式启动并持续 heartbeat。
- [ ] 两个节点领取独立任务并生成不同的本地 Worktree。
- [ ] 测试任务回到原 Node 运行。
- [ ] 断网、Worker 重启、lease 过期和取消任务演练通过。
- [ ] 真实 CLI 完成一条研发任务并产生测试证据。
- [ ] 变更进入人工审核，不自动 push、merge 或部署。
