# LAB-005A：AI 软件研发团队与结构化交付

**建议学时：6—8 学时｜前置实验：LAB-004C、004D、004E、004H｜配套方向：AI 软件研发团队**

## 1. 实验目标

本实验把前序多 Agent、LLM Provider、受控 Planner 和 ToolRouter 能力组合成一个离线可运行的软件研发团队。学生将体验从需求到方案、测试、质量审核和人工验收的完整过程。

完成实验后，应能够：

1. 将自然语言需求整理为明确范围和可验证的验收标准。
2. 理解产品经理、架构师、开发工程师、测试工程师、质量审核员和交付经理的职责。
3. 使用依赖任务图组织多 Agent 协作。
4. 生成结构化、可追踪、带内容摘要的研发交付物。
5. 实现同租户、非本人、指定角色的人工审核关口。
6. 区分“方案通过”“允许进入下一研发阶段”和“允许合并/发布/部署”。

## 2. 本阶段架构与边界

```mermaid
flowchart TD
  A[可信应用层提交 SoftwareProjectRequest] --> B[AI 产品经理]
  B --> C[AI 软件架构师]
  C --> D[AI 开发工程师：拆分工作项]
  D --> E[AI 测试工程师：测试计划]
  E --> F[AI 质量审核员]
  F --> G[AI 交付经理]
  G --> H[结构化 Artifact 集合]
  H --> I{人工审核}
  I -->|批准| J[允许进入 LAB-005B]
  I -->|拒绝| K[退回修改]
  J -. 不代表 .-> L[代码合并 / 发布 / 部署]
```

本阶段使用 `lab_app.agent.team.AgentTeam` 与 `TeamTask` 编排固定角色；不复制实现 Agent Runtime，也不让模型决定身份、租户或审核权限。ToolRouter 仍是后续真实工具操作的唯一受治理入口。

### 本阶段明确不执行

- 不克隆或遍历用户仓库。
- 不创建或修改 Worktree，不写入用户项目文件。
- 不执行 Shell、任意脚本或测试命令。
- 不调用未配置的 MCP 服务或外部 API。
- 不自动创建 Git 分支、提交、合并、发布或部署。
- 人工批准只表示交付方案可进入下一阶段，不等于生产授权。

这些能力留给 LAB-005B 及后续阶段，并必须复用 ToolRouter 的授权、审批、幂等和执行轨迹机制。

## 3. 运行实验

在仓库根目录执行：

```bash
python -m unittest discover -s tests -p 'test_software_team.py' -v
python -m unittest discover -s tests -p 'test_agent_team.py' -v
python -m unittest discover -s tests -p 'test_tool_governance.py' -v
```

快速调用：

```python
from lab_app.agent.software_team import (
    run_software_team,
    decide_software_delivery,
)

request = {
    "project_id": "course-service",
    "tenant_id": "school-a",
    "requester_id": "product-owner-01",
    "title": "为课程服务增加归档能力",
    "goal": "支持课程归档与恢复，并记录操作者和时间。",
    "scope_in": ["课程归档", "课程恢复", "操作记录"],
    "scope_out": ["历史数据批量迁移"],
    "acceptance_criteria": [
        "归档课程默认不出现在课程列表",
        "有权限的教师可以恢复课程",
        "归档和恢复均记录操作者与时间",
    ],
    "constraints": ["兼容现有 API", "不得删除历史课程数据"],
    "repository_url": "https://github.com/example/course-service",
    "target_branch": "main",
}

result = run_software_team(request)
assert result["status"] == "succeeded"
assert result["review_gate"]["status"] == "pending"

decision = decide_software_delivery(
    result,
    {"user_id": "engineering-lead-01",
     "tenant_id": "school-a",
     "roles": ["engineering_lead"]},
    approved=True,
    comment="交付结构完整，可以进入下一阶段。",
)
print(result["artifacts"])
print(decision)
```

注意：示例身份对象仅用于离线教学。真实系统必须由认证服务构造可信 ActorContext，不能接受客户端自报身份或角色。

## 4. 六类团队角色与职责

| Agent | 主要职责 | 关键输出 |
|---|---|---|
| AI 产品经理 | 澄清目标、范围、约束和验收标准 | requirements |
| AI 软件架构师 | 分层、组件职责、接口与安全边界 | architecture |
| AI 开发工程师 | 拆解开发工作项、依赖与完成证据 | implementation_plan |
| AI 测试工程师 | 设计测试策略、用例和安全负向测试 | test_plan |
| AI 质量审核员 | 检查需求映射、测试覆盖和风险 | review_report |
| AI 交付经理 | 汇总交付物并设置发布门禁 | delivery_manifest |

开发工程师在 005A 只输出实施计划，不代表已经写入代码。后续接入 Codex/OpenCode 后，开发角色才会在隔离工作区执行具体代码任务。

## 5. 结构化交付物

每次运行生成六类 Artifact：

1. `requirements`：问题陈述、范围内/外、验收标准、约束和假设。
2. `architecture`：架构摘要、组件职责、接口待确认项和架构决策。
3. `implementation_plan`：开发工作项、依赖、编码规范和完成证据。
4. `test_plan`：测试策略、验收用例和安全负向测试。
5. `review_report`：结构检查结果、阻塞项和人工审核要求。
6. `delivery_manifest`：交付清单、当前状态及下一阶段入口。

每个 Artifact 包含 artifact_id、run_id、project_id、tenant_id、类型、状态、内容和 SHA-256 内容摘要。摘要用于后续发现内容变化；人工审核前会重新校验摘要和 Artifact 的项目归属。它不能单独作为数字签名、身份认证或完整防篡改审计证明。

## 6. 人工审核规则

`SoftwareReviewGate` 实现最小教学状态机：

```mermaid
stateDiagram-v2
  [*] --> pending
  pending --> approved: 同租户独立审核人批准
  pending --> rejected: 同租户独立审核人拒绝
  approved --> [*]
  rejected --> [*]
```

审核约束：

- 审核人必须属于同一 tenant。
- 审核人不能是提交者本人。
- 必须具备 reviewer、project_owner 或 engineering_lead 角色之一。
- 审核只允许决策一次，拒绝后不能重复批准。\n- ToolRouter 工具的 allowed_tenants 在注册时限定，跨租户请求在进入审批队列前拒绝。
- 批准只允许进入 LAB-005B，不授权合并、发布或部署。

当前状态保存在进程内存，服务重启后不会保留。生产环境必须将项目、Artifact、审核决定和审计事件持久化，并通过服务端实时校验身份和权限。

### ToolRouter 的第二道门禁

`build_software_tool_router(deliveries)` 复用 LAB-004H ToolRouter：

- `get_software_delivery_status`：同租户只读查询。
- `request_workspace_initialization`：要求 engineering_lead 角色，且研发交付已通过第一道人工审核；该动作是 high risk，必须再由独立 approver/admin 审批。
- 审批通过只生成 `initialize_isolated_workspace` 意图，不创建目录、不执行命令、不访问仓库。真正的工作区初始化由 LAB-005B 实现。

因此，第一道门禁审核研发方案，第二道门禁授权发起工作区初始化请求；两者都不能代替后续代码执行和发布审批。

## 7. 故障与安全测试

`tests/test_software_team.py` 覆盖：

- 正常研发团队运行和六类交付物生成。
- Artifact 的项目、租户归属及内容摘要。\n- Artifact 内容被篡改时拒绝审核，且不消耗审核状态。\n- ToolRouter 的高风险工作区意图需要独立审批，且跨租户查询被拒绝。
- 独立同租户审核人批准。
- 提交者自审、跨租户审核和无审核角色拒绝。
- 审核重复决策拒绝。
- 缺少验收标准、未知字段拒绝。
- 拒绝后不能进入下一阶段。
- 批准后仍不能合并、发布或部署。

执行：

```bash
python -m unittest discover -s tests -p 'test_software_team.py' -v
python -m unittest discover -s tests -v
```

## 8. 当前限制与下一阶段

005A 是离线教学实现，不是生产级研发平台：

- Agent Handler 是确定性模板，尚未调用真实 LLM 生成研发内容。
- AgentTeam 顺序执行，未实现并行调度和持久化队列。
- Artifact 和审核门禁为内存对象，尚无数据库持久化、版本历史和附件存储。
- 内容摘要不是数字签名，尚无完整的证据防篡改链。
- 尚未接入真实仓库、Worktree、文件系统沙箱、代码 Agent 和 CI。

下一阶段 LAB-005B 应按顺序完成：

1. 只读仓库基线检查：默认分支、提交 SHA、目录、依赖、测试命令和工作区状态。
2. 项目与仓库绑定：明确 tenant/project/repository/ref 的可信映射。
3. 独立 Worktree：每个研发任务隔离目录和分支，禁止直接修改主工作区。
4. 文件操作白名单：路径规范化、拒绝路径穿越、软链接逃逸和敏感文件。
5. 通过 ToolRouter 暴露受限文件读写与测试操作；高风险操作必须人工审批。
6. 生成变更清单、测试证据和可回滚记录；不自动合并。

## 9. 验收标准

- [ ] 离线运行，无需 API Key。
- [ ] 六类角色按依赖顺序执行，失败时停止下游任务。
- [ ] 六类 Artifact 完整生成并关联同一 run_id / project_id / tenant_id。
- [ ] 每个 Artifact 有内容摘要。
- [ ] 审核权限、租户隔离和禁止自审测试通过。
- [ ] 审核决策不可重复。
- [ ] 人工批准不触发合并、发布或部署。
- [ ] 单项测试和全量测试通过。
- [ ] README 与实验路线同步更新。
