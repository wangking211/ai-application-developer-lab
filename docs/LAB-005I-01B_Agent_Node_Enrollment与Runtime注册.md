# LAB-005I-01B：Agent Node Enrollment 与 Runtime Capability Registry

状态：实现已提交，等待 PostgreSQL 集成测试验收。

## 1. 目标

建立 Agent Node 的可信注册、凭据签发、实例激活、心跳、Runtime 能力报告和管理员批准流程。Node 上报的 Runtime 与能力默认不可信，未经管理员审批不能进入调度白名单。

实现：
- lab_app/agent/postgres_agent_node_registry.py
- tests/test_postgres_agent_node_registry.py

## 2. 一次性注册

管理员调用 create_enrollment：
- enrollment code 由安全随机数生成。
- 仅返回一次明文 code，数据库只保存 SHA-256 hash。
- code 绑定 tenant、显示名称、并发上限和创建者。
- TTL 允许 60–3600 秒。
- consume_enrollment 在事务中锁定记录，验证 hash、过期、撤销和是否已消费。
- 消费成功后生成稳定 node_id 和高熵 node_secret；数据库仅保存 node_secret hash。
- 明文 node_secret 仅在首次注册响应中返回，必须由部署端安全保存。

禁止把 enrollment code 或 node_secret 写入日志、命令行参数、截图、普通配置仓库或 telemetry。

## 3. 稳定身份与运行实例

- node_id：Node 的稳定身份，跨进程重启保持不变。
- instance_id：每次 Node 进程启动生成的新标识。
- activate_instance：使用 Node 凭据激活当前 instance_id，并将并发计数归零。
- heartbeat：必须同时提供有效 node_secret 和当前 instance_id；旧实例的迟到心跳会被拒绝。
- Node 被撤销后，凭据认证失败。

实例切换不会立即清除 PostgreSQL Task Queue 中的旧 lease；旧 lease owner 由 fencing token 和租约过期恢复机制隔离。Node 接入 API（01C）必须将已认证的当前 instance_id 派生为 lease_owner_id，不能相信客户端自报值。

## 4. 心跳字段

Node heartbeat 更新：
- status、last_heartbeat_at。
- current_concurrency，不能超过管理员设置的 max_concurrency。
- agent_version、受限 metadata。

metadata 仅允许非敏感运行信息；不要传递主机目录、环境变量、token、私钥、用户数据或完整进程命令行。

## 5. Runtime 注册和批准

Node 使用 report_runtime 上报：
- runtime_id（例如 codex / opencode）。
- version。
- capabilities（例如 coding / python / test）。

上报只写入 reported_capabilities，approved 默认 false。管理员通过 approve_runtime 选择明确允许的能力集合，且必须是 Node 已报告能力的子集。

如果 Runtime 版本或能力清单发生变化，原批准自动失效，需要重新审批。调度器只能使用 approved=true 且 approved_version 与当前 version 一致的 Runtime。

Runtime 能力上报本身不能授予网络、Shell、文件系统或生产凭据权限；真实权限仍由 005C Agent 配置与 005D Sandbox policy 控制。

## 6. 撤销与审计

revoke_node 会：
- 将 Node 状态设为 disabled。
- 记录 revoked_at。
- 清零 current_concurrency。
- 撤销该 Node 所有 Runtime 的 approved 状态及批准能力。
- 写入 node registry audit。

enrollment_created、node_enrolled、node_instance_activated、runtime_approved、node_revoked 等操作写入 agent_node_registry_audit。该表是应用追加式审计记录，生产环境仍应限制数据库角色并外送到不可变审计系统。

## 7. 集成测试

```bash
python -m unittest discover -s tests -p 'test_postgres_agent_node_registry.py' -v
python -m unittest discover -s tests -p 'test_postgres_agent_task_queue.py' -v
python -m unittest discover -s tests -v
```

覆盖：
- enrollment code 单次消费、过期拒绝。
- Node secret 认证及错误凭据拒绝。
- instance_id 轮换和旧实例 fencing。
- heartbeat 并发上限。
- Runtime 默认不可信，管理员审批后才进入白名单。
- Runtime 版本变化自动撤销旧批准。
- Node 撤销后凭据失效并撤销 Runtime 批准。
- Node 列表租户隔离。

测试依赖 LAB_TEST_POSTGRES_DSN；无 DSN 时 skipped 不代表数据库集成通过。

## 8. 当前边界与下一步

本模块是 PostgreSQL Registry 和可信服务端方法，不包含 HTTP API、mTLS/JWT 接入、Node 安装程序、密钥管理器集成或 MindOS 管理界面。调用方必须由宿主应用提供管理员身份与 tenant-scoped RBAC。

下一步 LAB-005I-01C 将实现 HTTPS Node API、短期认证、长轮询领取、心跳、租约续期、取消通知、事件回传和结果提交；API 必须从已认证 Node Registry 解析 tenant/node/instance，不接受客户端指定其他租户。
