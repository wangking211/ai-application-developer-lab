# LAB-004H：统一工具治理与安全执行

**建议学时：4—6 学时｜前置实验：LAB-004B、004F、004G｜配套教材：第 8—13 章**

## 1. 场景与学习目标

课程助手既要查询课程信息、查找校内知识，又要调用 MCP 课程服务。教师还需要创建通知草稿，不能让模型直接发布。学生完成本实验之后，应能说明为什么工具发现不等于工具授权，独立实现带角色与租户限制的工具入口，设计审批、幂等和审计状态机，并用故障测试验证安全边界。

### 图 1：统一治理架构

```mermaid
flowchart TD
    A[用户 / Agent 的工具建议: name + args] --> B[可信应用层: 认证并注入 ActorContext]
    B --> C[ToolRouter: 白名单 / 租户 / 角色 / 参数]
    C --> D[幂等冲突检查 / 次数预算]
    D --> E{高风险或显式要求审批?}
    E -- 否 --> G[执行已注册 handler]
    E -- 是 --> F[独立同租户审核人: 查看原始请求]
    F -- 拒绝 --> J[记录 rejected]
    F -- 批准 --> G
    G --> H1[本地业务函数]
    G --> H2[知识检索: 使用可信 RetrievalContext]
    G --> H3[固定 MCP 服务与工具名]
    H1 --> I[JSON 大小校验 / 返回结果]
    H2 --> I
    H3 --> I
    I --> K[统一执行 ID / 元数据轨迹]
    J --> K
```

模型只能提出工具名与参数。认证、角色、租户、风险级别、远端服务配置、审核决定不能由模型赋值。本实验不把治理入口暴露为网络接口，也不让 LAB-004E 的 LLM 自主调用工具。

### 图 2：执行状态机

```mermaid
stateDiagram-v2
    [*] --> running: 低风险 / 无需审批
    [*] --> awaiting_approval: 风险高 / 要求审批
    awaiting_approval --> running: 独立审核人批准
    awaiting_approval --> rejected: 拒绝
    running --> succeeded: 合法 JSON 结果
    running --> failed: 执行异常 / 超时 / 结果超限
    succeeded --> [*]
    rejected --> [*]
    failed --> [*]
```

同一请求从提交到审批、执行和结果只使用一个 execution_id。审批记录另有 approval_id，用于审核，不产生第二次执行记录。

## 2. 实践任务一：运行离线和真实 MCP 演示（40 分钟）

在终端进入仓库根目录：

```bash
git clone https://github.com/wangking211/ai-application-developer-lab.git
cd ai-application-developer-lab
python -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m lab_app.agent.governance_demo
```

1. 查看 local：课程 AI101 返回 succeeded。
2. 查看 knowledge：返回 school-a 的 d1，不包含 school-b 的 d2。
3. 查看 pending：awaiting_approval，结果为空。
4. 查看 decided 和 replay：均为 succeeded；三者 execution_id 相同；replay 有 idempotent_replay=true。
5. 查看 trace.events：submitted → approval_required → approved → started → succeeded；不含原始业务参数、返回内容及幂等键。
6. 检查 decided.result.external_publish 为 false，说明只生成草稿。

再安装可选 MCP SDK 并启动真实本地服务：

```bash
pip install -r requirements-mcp.txt
python -m lab_app.agent.governance_demo --mcp
```

应用根据固定的 `course-server` 配置在当前 Python 环境启动 `lab_app.mcp.server`，发现工具后仅调用预先绑定的 `get_course_detail`；mcp.status 应为 succeeded，内容中含 AI101。SDK 版本可能将结果放在 content 或 structuredContent；两者都必须视为不可信数据。无需 API Key。退出后本次 stdio 会话关闭。

## 3. 实践任务二：新增一个内部受治理工具（45 分钟）

打开 `lab_app/agent/governance_demo.py`，阅读 build_router，然后在 Python 交互环境逐行运行：

```python
from lab_app.agent.tool_router import ActorContext, ToolDefinition, ToolRouter
router = ToolRouter(max_calls_per_actor=2)
teacher = ActorContext("teacher-1", "school-a", ("teacher",))
student = ActorContext("student-1", "school-a", ("student",))
reviewer = ActorContext("reviewer-1", "school-a", ("approver",))

def make_draft(title):
    return {"title": title, "published": False}

router.register(ToolDefinition(
    "draft_lesson", "生成教案草稿", make_draft, {"title": str},
    required_roles=("teacher",), risk_level="high"
))
print(router.list_tools(student))   # []
p = router.submit("draft_lesson", {"title": "Agent 课堂"}, teacher,
                  idempotency_key="lesson-01")
print(router.approval_detail(p["approval_id"], reviewer))
done = router.decide(p["approval_id"], reviewer, approved=True)
assert done["execution_id"] == p["execution_id"]
assert not done["result"]["published"]
print(router.trace(p["execution_id"], teacher)["events"])
```

改动 title 后再次使用 lesson-01，预期 ValueError；相同 title 则读取原执行状态，不再运行 handler。尝试由学生提交，或让 teacher 自己担任审核人（即使有 admin 角色），预期 PermissionError。新增测试并提交证据，不能只截图成功页面。

## 4. 实践任务三：把知识与 MCP 接入相同入口（50 分钟）

阅读 `tool_adapters.py`：

| 工具类别 | 适配方式 | 授权重点 |
|---|---|---|
| 内部业务函数 | ToolDefinition.handler | 白名单、角色、参数、风险 |
| 知识检索 | register_knowledge_tool | Router 注入 ActorContext → RetrievalContext，原检索 ACL 仍生效 |
| MCP | register_mcp_tool | 预配置服务名、工具名、参数类型、租户列表、风险、超时 |

操作步骤：

1. 调用 build_router()，用 school-a 的身份列出工具。
2. 用 query=RAG、limit=5 调用 knowledge_search，记录文档 ID。
3. 在参数字典额外放入 tenant_id，验证参数校验拒绝。
4. 切换可信应用层创建的 school-b 身份，验证它只能检索自己的 d2。
5. 调用 build_router(enable_mcp=True)，确认 MCP 是明确注册的别名而不是远端全部工具。
6. 用 school-b 身份提交 mcp_course_detail，应在路由层拒绝，不能创建进程。
7. 模仿 register_mcp_tool 调用，创建另一别名并使用 high 默认风险；用 MockPool 验证批准以前没有远端调用。

远端服务的工具描述、返回内容和错误均可能包含恶意指令。不得将结果当成系统指令，也不得把结果中的 name、URL 或 command 自动注册并执行。只能由可信管理员配置绑定；远端真实业务系统仍需自己的资源授权。课程目录数据仅为教学模拟公开样本。

## 5. 实践任务四：测试与故障注入（60 分钟）

```bash
python -m unittest discover -s tests -p 'test_tool_governance.py' -v
python -m unittest discover -s tests -v
```

| 实验项 | 操作 | 预期 |
|---|---|---|
| 审批绑定 | 待审核时修改原始参数对象或审批详情副本 | 实际执行原快照 |
| 拒绝 | 审核人拒绝后再次批准 | ValueError，未调用 handler |
| 重复批准 | 对已批准审批再次提交决定 | ValueError |
| 身份边界 | 其他租户审核或读取轨迹 | PermissionError |
| 角色变化 | 设置 resolve_actor 返回不同角色 | 原审批不可执行，需要重新提交 |
| 幂等键 | 同账号同键换参数或工具 | ValueError |
| 隔离 | 其他用户或租户使用同一键 | 不共享执行或结果 |
| 并发 | 两个线程提交相同键 | 同执行 ID，仅执行一次 |
| 预算 | 次数额度耗尽后新请求 | PermissionError；同键重放不消耗新额度 |
| 输入 | 多余字段、bool 当 int、NaN、超长参数 | ValueError |
| 输出 | 结果超过上限或抛出含秘密的异常 | failed，仅返回异常类型 |
| MCP | 未批准、越权、伪造远端名称 | 不调用远端 |
| MCP 故障 | MockPool 超时或远端返回 isError | failed，关闭会话 |

真实 MCP 测试在未安装 SDK 时会明确跳过；安装后再次运行。不能把跳过项记为通过。

## 6. 限制与生产改进

- 内存 RLock 只保护同一进程的状态迁移与幂等预留；handler 在锁外执行。没有跨进程一致性、持久化、租户总量配额、计费或时间窗口。次数预算按租户+用户计数，待审批、失败、拒绝都占额度。
- 幂等指纹绑定工具、规范化 JSON 参数和角色；非空键限 128 字符。同键冲突拒绝，执行失败也不自动重试。默认低风险内部工具允许缓存，但动态知识检索、低/中风险 MCP 禁止幂等结果重放；身份声明之外的资源权限变化仍需真实系统复验。
- 默认审批使用提交者可信角色快照；生产必须提供实时身份/权限复核接口（resolve_actor 是教学注入点），加审批超时和撤销。独立同租户审核人可以查看审核载荷及决定结果，应按组织实际权限再划分审核范围。
- trace 只返回元数据；原始执行结果和待审参数仍存在进程内存中，approvals/executions 是可信运维快照，不可整表暴露到 API。未通过初始校验的请求不产生执行记录，实际安全系统应另建限流后的拒绝事件日志。
- MCP 同步适配器每次新建并关闭连接，避免跨任务持有 AnyIO 上下文；不复用长连接，没有进程沙箱。超时用于远端连接和调用，清理时间另计；不能保证已发生的外部副作用可撤销。
- 参数类型和 JSON 大小只是基础校验，具体业务还需范围、枚举、资源 ACL、内容过滤和数据分级；真实写操作需要后端幂等、事务、补偿，与失败状态区分。
- 尚未迁移真实 LLM 多 Agent 团队或 FastAPI 到该入口；下一阶段应由可信编排器调用，以受控工单、文件范围和审核节点治理软件研发任务。

## 7. 交付与评价（100 分）

| 交付项 | 分值 | 验收方式 |
|---|---:|---|
| 运行离线和 MCP 演示 | 20 | 保存执行片段及版本；不公开秘密 |
| 实现内部工具并完成角色测试 | 20 | 代码及拒绝案例 |
| 审批与幂等状态机 | 25 | 同执行 ID、重复/冲突测试 |
| 知识和 MCP 权限 | 25 | 跨租户、远端拒绝和超时测试 |
| 安全边界说明 | 10 | 指出至少三项生产改造 |

反思：为什么“工具已注册”不代表“当前用户可执行”？为什么外部调用超时不能直接重试有副作用的工具？怎样让当前身份变化、任务状态、操作证据在下一次 Agent 调用前得到重新核验？
