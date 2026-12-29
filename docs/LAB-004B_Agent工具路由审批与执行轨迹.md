# LAB-004B：Agent Tool Router、审批与执行轨迹

## 目标
让 Agent 能发现和请求工具，但工具执行由服务端策略控制；模型不能自行授予权限。

## 架构
```text
Agent Planner
    | tool name + arguments (untrusted)
Tool Router
    |-- Registry / Schema Validation
    |-- Actor & Tenant Authorization
    |-- Risk Policy
    |-- Approval Queue
    |-- Idempotency
    |-- Execution Trace / Audit
    v
Allowlisted Tool Handler
```

## 本阶段实现
- ToolDefinition：工具名称、描述、参数类型、角色要求和风险等级。
- ToolRouter：工具注册、参数校验、角色授权、风险分级、调用路由。
- ApprovalRequest：高风险或需审批工具进入待审批状态。
- 幂等键：教学版内存去重，避免同一租户重复执行相同请求键。
- Execution Trace：记录执行状态、时间、结果摘要/错误类型及审批关联。
- Trace ACL：仅发起人或同租户 admin/auditor 可查看。

## 运行测试
```bash
python -m unittest tests.test_tool_router -v
```

## 学生实验
1. 注册一个只读工具，设置 low 风险，观察直接执行轨迹。
2. 注册一个写操作草稿工具，设置 high 风险，观察 awaiting_approval。
3. 使用 approver/admin 角色审批，确认审批前 handler 未执行。
4. 尝试跨租户审批、普通用户审批和越权查看轨迹。
5. 重复提交相同 idempotency_key，验证不会重复执行。
6. 增加工具执行超时、重试策略和结构化审计事件。
7. 将内存审批和轨迹替换为数据库持久化，模拟服务重启恢复。

## 验收标准
- 未注册工具不可调用；参数缺失或多余均拒绝。
- 未授权角色不能调用工具。
- high 风险或 requires_approval 工具在审批前不执行 handler。
- 审批仅允许同租户 admin/approver。
- 幂等键在同租户范围内重复提交不会重复调用 handler。
- 跨租户不可读取审批与执行轨迹。
- 写操作默认只创建草稿或请求，不产生真实外部副作用。

## 重要限制
这是教学用内存实现：重启后审批、幂等键和执行轨迹都会丢失；不具备分布式锁或事务保证。审批记录当前不保存完整可信角色快照，因此本实现限制审批门控工具不能同时要求额外角色。生产实现必须由认证系统注入 actor context，将审批、执行、幂等键和审计写入事务数据库，采用 outbox/队列处理长任务，并在执行时重新校验资源级授权。
